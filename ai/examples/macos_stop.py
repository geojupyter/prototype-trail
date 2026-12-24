"""Print how often a session logs a change that is made after a rest and right before it stops."""
from __future__ import annotations

import asyncio
import multiprocessing
import os
import shutil
import sys
import tempfile
import time
from pathlib import Path

PROCESSES = 12
RESTS = (0.5, 20, 20)


async def one_session(folder: Path, rest: float) -> tuple[bool, float]:
    """Track a file, rest, delete it and stop. Return whether the deletion was logged, and the time of the stop."""
    from trail import Trail
    from trail.event import WatchdogEvent

    data = folder / 'data.csv'
    data.write_text('old\n')
    trail = Trail(folder, ontrail=None)
    trail.ontrail(data)
    await asyncio.sleep(rest)
    data.unlink()
    start = time.monotonic()
    await trail.watchdog.session.stop()
    seconds = time.monotonic() - start
    is_logged = any(
        isinstance(event, WatchdogEvent) and event.event_type == 'deleted'
        for event in trail.events
    )
    return is_logged, seconds


def sessions(root: str, index: int, results: multiprocessing.Queue) -> None:
    """Run one session after another."""
    time.sleep(index * 0.4)
    for number, rest in enumerate(RESTS):
        folder = Path(root, f'{index}-{number}')
        folder.mkdir()
        results.put((rest, *asyncio.run(one_session(folder, rest))))


def main() -> None:
    """Collect the sessions of all processes."""
    import trail

    sys.stdout.reconfigure(line_buffering=True)
    print(trail.__file__)
    root = os.path.realpath(tempfile.mkdtemp(prefix='macos-stop-', dir=sys.argv[1] if len(sys.argv) > 1 else None))
    results: multiprocessing.Queue = multiprocessing.Queue()
    workers = [multiprocessing.Process(target=sessions, args=(root, index, results)) for index in range(PROCESSES)]
    try:
        for worker in workers:
            worker.start()
        samples = [results.get(timeout=200) for _ in range(PROCESSES * len(RESTS))]
        for rest in sorted(set(RESTS)):
            chosen = [sample for sample in samples if sample[0] == rest]
            logged = sum(sample[1] for sample in chosen)
            stops = sorted(sample[2] for sample in chosen)
            print(f'{rest:4} s of rest: {logged} of {len(chosen)} deletions logged. A stop took {stops[0]:.2f} to {stops[-1]:.2f} s')
    finally:
        for worker in workers:
            worker.kill()
        shutil.rmtree(root, ignore_errors=True)


if __name__ == '__main__':
    main()
