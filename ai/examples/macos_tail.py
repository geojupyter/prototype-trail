"""Print the longest delays of a change after a rest, with many streams at once."""
from __future__ import annotations

import multiprocessing
import os
import shutil
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from macos_probe import Probe

PROCESSES = 20
RESTS = (30, 15, 60, 30)
LONGEST = 15


def samples_of_one_process(root: str, index: int, results: multiprocessing.Queue) -> None:
    """Rest, write a file, set a mark, and measure when both are reported."""
    folder = Path(root, str(index))
    marks = folder / 'marks'
    marks.mkdir(parents=True)
    time.sleep(index * 0.23)
    out = []
    with Probe(folder) as probe:
        for number, rest in enumerate(RESTS):
            time.sleep(rest)
            first = len(probe.events)
            (folder / f'{number}.csv').write_text('new\n')
            os.utime(marks)
            marked = time.monotonic()
            seen = {}
            while time.monotonic() - marked < LONGEST and len(seen) < 2:
                for event in probe.events[first:]:
                    name = os.path.basename(event.path)
                    if name in ('marks', f'{number}.csv'):
                        seen.setdefault(name, event)
                time.sleep(0.001)
            if len(seen) < 2:
                results.put(f'after {rest} s of rest, only {sorted(seen)} came within {LONGEST} s')
                continue
            change = seen[f'{number}.csv']
            mark = seen['marks']
            out.append((rest, (change.at - marked) * 1000, (mark.at - change.at) * 1000))
    results.put(out)


def main() -> None:
    """Collect the samples of all processes and print them by time of rest."""
    sys.stdout.reconfigure(line_buffering=True)
    root = os.path.realpath(tempfile.mkdtemp(prefix='macos-tail-', dir=sys.argv[1] if len(sys.argv) > 1 else None))
    results: multiprocessing.Queue = multiprocessing.Queue()
    workers = [
        multiprocessing.Process(target=samples_of_one_process, args=(root, index, results))
        for index in range(PROCESSES)
    ]
    try:
        for worker in workers:
            worker.start()
        samples = []
        ended = 0
        while ended < PROCESSES:
            result = results.get(timeout=300)
            if isinstance(result, str):
                print(result)
                continue
            samples += result
            ended += 1
        for rest in sorted(set(RESTS)):
            delays = sorted(round(sample[1]) for sample in samples if sample[0] == rest)
            behind = [sample[2] for sample in samples if sample[0] == rest]
            print(f'{rest} s of rest: {len(delays)} writes, median {delays[len(delays) // 2]} ms, longest {delays[-12:]} ms. The mark came {min(behind):.0f} to {max(behind):.0f} ms after the write')
    finally:
        for worker in workers:
            worker.kill()
        shutil.rmtree(root, ignore_errors=True)


if __name__ == '__main__':
    main()
