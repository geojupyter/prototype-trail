"""Print how long changes take to be reported, on an idle machine and on a busy one."""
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


def burn() -> None:
    """Keep one processor busy."""
    while True:
        sum(range(100_000))


def write_all_the_time(folder: str) -> None:
    """Keep the disk and `fseventsd` busy with small files."""
    number = 0
    while True:
        path = os.path.join(folder, str(number % 5000))
        with open(path, 'wb') as file:
            file.write(os.urandom(2000))
        number += 1
        # about a thousand files a second from two processes
        time.sleep(0.002)


def measure(folder: Path, label: str, count: int = 150) -> None:
    """Print the delays of writes, renames and deletions, each from its end to its event."""
    delays: dict[str, list[float]] = {'write': [], 'rename': [], 'delete': []}
    missed = 0
    with Probe(folder) as probe:
        for number in range(count):
            old = folder / f'{label}-{number}.csv'
            new = folder / f'{label}-{number}.new'
            changes = (
                ('write', lambda: old.write_text('a\n', encoding='utf-8'), old),
                ('rename', lambda: old.rename(new), new),
                ('delete', new.unlink, new),
            )
            for kind, change, path in changes:
                first = len(probe.events)
                change()
                done = time.monotonic()
                while time.monotonic() - done < 3:
                    hits = [event.at for event in probe.events[first:] if event.path == str(path)]
                    if hits:
                        delays[kind].append((hits[0] - done) * 1000)
                        break
                    time.sleep(0.0005)
                else:
                    missed += 1
                time.sleep(0.01)
    print(f'\n{label}: {missed} changes were not reported within 3 s')
    for kind, values in delays.items():
        values.sort()
        if values:
            at = [values[min(len(values) - 1, int(len(values) * share))] for share in (0, .5, .95, .99, 1)]
            print(f'  {kind:7}' + ', '.join(
                f'{name} {value:.1f} ms'
                for name, value in zip(('shortest', 'median', '95 %', '99 %', 'longest'), at)
            ))


def main() -> None:
    """Measure with and without load."""
    sys.stdout.reconfigure(line_buffering=True)
    root = Path(os.path.realpath(tempfile.mkdtemp(prefix='macos-delays-', dir=sys.argv[1] if len(sys.argv) > 1 else None)))
    processors = os.cpu_count() or 1
    print(f'{processors} processors')
    workers = []
    try:
        for label in ('idle', 'busy processors', 'busy disk too'):
            folder = root / label.replace(' ', '-')
            folder.mkdir()
            if label == 'busy processors':
                workers += [multiprocessing.Process(target=burn, daemon=True) for _ in range(processors * 2)]
                for worker in workers:
                    worker.start()
            elif label == 'busy disk too':
                for index in range(2):
                    noise = root / f'noise-{index}'
                    noise.mkdir()
                    worker = multiprocessing.Process(target=write_all_the_time, args=(str(noise),), daemon=True)
                    worker.start()
                    workers.append(worker)
            time.sleep(1)
            measure(folder, label)
    finally:
        for worker in workers:
            worker.kill()
            worker.join()
        shutil.rmtree(root, ignore_errors=True)


if __name__ == '__main__':
    main()
