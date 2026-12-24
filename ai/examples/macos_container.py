"""Write in a tracked container right after a session starts, and print the FSEvents batches and the accesses."""
from __future__ import annotations

import asyncio
import os
import shutil
import sys
import tempfile
import time
from pathlib import Path

NAMES = {
    0x100: 'Created', 0x200: 'Removed', 0x400: 'InodeMetaMod', 0x800: 'Renamed', 0x1000: 'Modified',
    0x8000: 'XattrMod', 0x10000: 'IsFile', 0x20000: 'IsDir', 0x80000: 'OwnEvent',
}
lines: list[tuple[float, str]] = []


def trace_batches(root: Path) -> None:
    """Note every FSEvents batch."""
    from trail.macos import observer

    emit = observer._MacEmitter.events_callback

    def events_callback(self, paths, inodes, flags, ids) -> None:
        """Note a batch and pass it on."""
        at = time.time()
        for path, flag, number in zip(paths, flags, ids, strict=True):
            path = os.path.relpath(os.fsdecode(path), root)
            if path.startswith(('.trail/', '..')):
                continue
            names = '|'.join(name for bit, name in NAMES.items() if flag & bit)
            lines.append((at, f'batch  {path}  {names}  {number}'))
        emit(self, paths, inodes, flags, ids)

    observer._MacEmitter.events_callback = events_callback
    return emit


async def one_run(root: Path, rest: float) -> int:
    """Return how many accesses are logged for three writes in a container."""
    from trail import Trail
    from trail.event import DirectoryAccessEvent

    (root / '.ontrail').write_text('./\n*.zarr\n*.json\n')
    cube = root / 'cube.zarr'
    (cube / 'band').mkdir(parents=True)
    (cube / 'zarr.json').write_text('{}')
    (cube / 'band' / '0').write_bytes(b'abc')
    made = time.time()
    await asyncio.sleep(rest)
    trail = Trail(root)
    session = trail.watchdog.session
    session.idle_gap = 0.1
    session.debounce = 0
    session.start()
    start = time.time()
    previous = len(trail.events)
    (cube / 'zarr.json').write_text('{"a": 1}')
    (cube / '1').write_bytes(b'd')
    (cube / 'band' / '1').write_bytes(b'e')
    written = time.time()
    while not trail.events.select[previous:]:
        await asyncio.sleep(0.01)
    lines.append((time.time(), 'the first access is logged'))
    await session.stop()
    lines.append((time.time(), 'stopped'))
    accesses = [event for event in trail.events.select[previous:] if isinstance(event, DirectoryAccessEvent)]
    for access in accesses:
        count = {name: number for name, number in access.count.items() if number}
        lines.append((access.started.timestamp(), f'ACCESS starts {count}'))
    lines.append((made, 'the container is made'))
    lines.append((start, 'the session is started'))
    lines.append((written, 'the three files are written'))
    if len(accesses) != 1 or '-v' in sys.argv:
        for at, line in sorted(lines):
            print(f'{1000 * (at - written):8.1f} ms  {line}')
        print()
    return len(accesses)


def main() -> None:
    """Repeat it in a folder."""
    import trail
    from trail.macos import observer

    sys.stdout.reconfigure(line_buffering=True)
    folder = sys.argv[1]
    print(f'{trail.__file__} in {folder}')
    original = observer._MacEmitter.events_callback
    for rest in (0, 2):
        counts = []
        for _ in range(int(sys.argv[2])):
            root = Path(os.path.realpath(tempfile.mkdtemp(prefix='macos-container-', dir=folder)))
            observer._MacEmitter.events_callback = original
            trace_batches(root)
            lines.clear()
            counts.append(asyncio.run(one_run(root, rest)))
            shutil.rmtree(root, ignore_errors=True)
        print(f'{rest} s between making the container and the start: accesses per run {counts}')


if __name__ == '__main__':
    main()
