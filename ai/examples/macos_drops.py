"""Print what FSEvents says once it had to drop events, and whether Trail finds what was lost."""
from __future__ import annotations

import asyncio
import multiprocessing
import os
import shutil
import sys
import tempfile
import threading
import time
import warnings
from collections import Counter
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from macos_probe import FLAGS, Probe

WRITERS = 4
FILES = int(sys.argv[2]) if len(sys.argv) > 2 else 25_000


def write_files(folder: str, count: int) -> None:
    """Write many small files, a thousand in each folder."""
    for number in range(count):
        below = os.path.join(folder, str(number // 1000))
        if number % 1000 == 0:
            os.makedirs(below, exist_ok=True)
        with open(os.path.join(below, str(number)), 'wb') as file:
            file.write(b'x')


def burst(folder: Path) -> float:
    """Write files from several processes at once, and return the seconds it took."""
    start = time.monotonic()
    workers = []
    for index in range(WRITERS):
        below = folder / f'writer-{index}'
        below.mkdir(parents=True)
        worker = multiprocessing.Process(target=write_files, args=(str(below), FILES))
        worker.start()
        workers.append(worker)
    for worker in workers:
        worker.join()
    return time.monotonic() - start


def names(flags: int) -> str:
    """Return Apple's names of the flags."""
    return '|'.join(name for bit, name in FLAGS.items() if flags & bit)


class SlowProbe(Probe):
    """A probe that takes no further batch until it is let go."""

    def __init__(self, folder: Path, is_slow: bool) -> None:
        super().__init__(folder)
        self.go = threading.Event()
        if not is_slow:
            self.go.set()

    def receive(self, paths, inodes, flags, ids) -> None:
        """Keep a batch, and wait."""
        super().receive(paths, inodes, flags, ids)
        self.go.wait(120)


def show_raw(folder: Path, is_slow: bool) -> None:
    """Print what a stream says during a burst, with a reader that keeps up or one that does not."""
    folder.mkdir()
    with SlowProbe(folder, is_slow) as probe:
        seconds = burst(folder / 'burst')
        (folder / 'after.csv').write_text('after\n', encoding='utf-8')
        probe.go.set()
        quiet = time.monotonic()
        count = 0
        while time.monotonic() - quiet < 3 and time.monotonic() - quiet < 60:
            if len(probe.events) != count:
                count = len(probe.events)
                quiet = time.monotonic()
            time.sleep(0.1)
        events = list(probe.events)
    files = {event.path for event in events if event.flags & 0x10000}
    print(f'\n{WRITERS * FILES} files in {seconds:.1f} s, slow reader: {is_slow}')
    print(f'  {len(events)} events in {probe.batches} batches name {len(files)} files')
    print('  after.csv was reported:', any(event.path.endswith('after.csv') for event in events))
    special = [event for event in events if event.flags & 0x3f or event.inode is None]
    print(f'  {len(special)} events are not about an item:')
    kinds = Counter(names(event.flags) for event in special)
    print('   ', dict(kinds))
    for event in special[:12]:
        print(f'    {os.path.relpath(event.path, folder)!r} {event.inode} {names(event.flags)}')


async def show_trail(folder: Path) -> None:
    """Print what Trail logs of three changes among events that were dropped."""
    from trail import Trail
    from trail.macos import observer

    folder.mkdir()
    (folder / '.ontrail').write_text('./\n*.csv\n', encoding='utf-8')
    for name in ('written', 'renamed', 'deleted'):
        (folder / f'{name}.csv').write_text('old\n', encoding='utf-8')
    await asyncio.sleep(1)
    go = threading.Event()
    seen: Counter[str] = Counter()
    emit = observer._MacEmitter.events_callback

    def slow_callback(self, paths, inodes, flags, ids) -> None:
        """Pass a batch on, and wait."""
        for path, flag in zip(paths, flags, strict=True):
            if flag & 0x3f:
                seen[f'{os.path.relpath(path, folder)} {names(flag)}'] += 1
        emit(self, paths, inodes, flags, ids)
        go.wait(120)

    observer._MacEmitter.events_callback = slow_callback
    trail = Trail(folder)
    async with trail.watchdog.session:
        before = len(trail.events)
        await asyncio.to_thread(burst, folder / 'burst')
        (folder / 'written.csv').write_text('new and longer\n', encoding='utf-8')
        (folder / 'renamed.csv').rename(folder / 'moved.csv')
        (folder / 'deleted.csv').unlink()
        (folder / 'made.csv').write_text('made\n', encoding='utf-8')
        start = time.monotonic()
        go.set()
        while time.monotonic() - start < 40:
            await asyncio.sleep(0.5)
            paths = {str(asset.path.name) for asset in trail.assets}
            if 'made.csv' in paths:
                break
        print(f'\nTrail: made.csv was registered {time.monotonic() - start:.1f} s after the reader went on')
        await asyncio.sleep(5)
    print('  special events:', dict(seen.most_common(8)))
    print('  assets:', sorted(asset.path.name for asset in trail.assets))
    for event in list(trail.events)[before:][:20]:
        print('  ', type(event).__name__, getattr(event, 'event_type', ''), os.path.basename(getattr(event, 'src_path', '') or ''), os.path.basename(getattr(event, 'dest_path', '') or ''))


def main() -> None:
    """Run each part in a folder of its own."""
    sys.stdout.reconfigure(line_buffering=True)
    warnings.simplefilter('always')
    parent = sys.argv[1] if len(sys.argv) > 1 else None
    root = Path(os.path.realpath(tempfile.mkdtemp(prefix='macos-drops-', dir=parent)))
    try:
        show_raw(root / 'fast', is_slow=False)
        show_raw(root / 'slow', is_slow=True)
        asyncio.run(show_trail(root / 'project'))
    finally:
        shutil.rmtree(root, ignore_errors=True)


if __name__ == '__main__':
    main()
