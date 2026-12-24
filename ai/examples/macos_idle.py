"""Print how long a change takes to be reported after a stream had nothing to report for a while."""
from __future__ import annotations

import multiprocessing
import os
import shutil
import sys
import tempfile
import time
from pathlib import Path
from typing import NamedTuple

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from macos_probe import Probe

IDLE = (0.5, 2, 5, 10, 20, 40)
PROCESSES = 8
ROUNDS = 3


class Sample(NamedTuple):
    """One write to a file, followed by a new time for a folder next to it."""

    idle: float
    # seconds that the write itself took
    writing: float
    # seconds from the close to the event of the write, and from the mark to its event
    delay: float
    mark_delay: float
    # whether the event of the folder came in an earlier batch than the one of the file
    is_mark_first: bool


def samples_of_one_process(root: str, index: int, results: multiprocessing.Queue) -> None:
    """Watch a folder, and write a file in it after each time of rest."""
    folder = Path(root, str(index))
    marks = folder / 'marks'
    marks.mkdir(parents=True)
    file = folder / 'data.csv'
    file.write_text('old\n')
    time.sleep(1 + index * 0.7)
    out = []
    with Probe(folder) as probe:
        for number in range(ROUNDS):
            for idle in IDLE:
                time.sleep(idle)
                first = len(probe.events)
                start = time.monotonic()
                file.write_text('x' * (number + 1) + f'{idle}\n')
                closed = time.monotonic()
                os.utime(marks)
                marked = time.monotonic()
                seen = {}
                while time.monotonic() - closed < 5 and len(seen) < 2:
                    for event in probe.events[first:]:
                        name = os.path.basename(event.path)
                        if name in ('data.csv', 'marks'):
                            seen.setdefault(name, event)
                    time.sleep(0.0005)
                if len(seen) < 2:
                    results.put(f'process {index}: after {idle} s only {sorted(seen)} came')
                    continue
                written = seen['data.csv']
                mark = seen['marks']
                out.append(Sample(idle, closed - start, written.at - closed, mark.at - marked, mark.batch < written.batch))
    results.put(out)


def main() -> None:
    """Collect the samples of all processes and print them by time of rest."""
    sys.stdout.reconfigure(line_buffering=True)
    parent = sys.argv[1] if len(sys.argv) > 1 else None
    root = os.path.realpath(tempfile.mkdtemp(prefix='macos-idle-', dir=parent))
    results: multiprocessing.Queue = multiprocessing.Queue()
    workers = [
        multiprocessing.Process(target=samples_of_one_process, args=(root, index, results))
        for index in range(PROCESSES)
    ]
    try:
        for worker in workers:
            worker.start()
        samples: list[Sample] = []
        ended = 0
        while ended < PROCESSES:
            result = results.get(timeout=400)
            if isinstance(result, str):
                print(result)
                continue
            samples += result
            ended += 1
        print(f'load {os.getloadavg()}, {os.cpu_count()} processors')
        for idle in IDLE:
            chosen = [sample for sample in samples if sample.idle == idle]
            delays = sorted(sample.delay * 1000 for sample in chosen)
            marks = sorted(sample.mark_delay * 1000 for sample in chosen)
            writing = max(sample.writing for sample in chosen) * 1000
            middle = len(delays) // 2
            print(
                f'{idle:5} s of rest: {len(chosen)} writes, median {delays[middle]:.0f} ms, '
                f'longest {[round(delay) for delay in delays[-4:]]} ms, '
                f'over 250 ms: {sum(delay > 250 for delay in delays)}. '
                f'Mark: median {marks[middle]:.0f} ms, longest {marks[-1]:.0f} ms, '
                f'before the write: {sum(sample.is_mark_first for sample in chosen)}. '
                f'Longest write itself {writing:.0f} ms'
            )
    finally:
        for worker in workers:
            worker.kill()
        shutil.rmtree(root, ignore_errors=True)


if __name__ == '__main__':
    main()
