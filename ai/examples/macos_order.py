"""Print whether a mark (new times of a folder) is ever reported before an earlier change."""
from __future__ import annotations

import ctypes
import mmap
import multiprocessing
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from macos_probe import Probe

ROUNDS = 25
OLD = 'old\n' * 1000


def new_file(folder: Path, name: str) -> Path:
    path = folder / f'{name}.csv'
    path.write_text(OLD)
    return path


def rewrite(folder: Path, name: str) -> Path:
    path = folder / f'{name}-old.csv'
    path.write_text('new\n')
    return path


def append(folder: Path, name: str) -> Path:
    path = folder / f'{name}-old.csv'
    with path.open('a') as file:
        file.write('new\n')
    return path


def write_through_map(folder: Path, name: str) -> Path:
    path = folder / f'{name}-old.csv'
    with path.open('r+b') as file, mmap.mmap(file.fileno(), 0) as mapped:
        mapped[0] = ord('O')
    return path


def write_through_map_and_flush(folder: Path, name: str) -> Path:
    path = folder / f'{name}-old.csv'
    with path.open('r+b') as file, mmap.mmap(file.fileno(), 0) as mapped:
        mapped[0] = ord('O')
        mapped.flush()
    return path


def write_through_map_after_close(folder: Path, name: str) -> Path:
    path = folder / f'{name}-old.csv'
    with path.open('r+b') as file:
        mapped = mmap.mmap(file.fileno(), 0)
    mapped[0] = ord('O')
    mapped.close()
    return path


def rename(folder: Path, name: str) -> Path:
    path = folder / f'{name}-new.csv'
    (folder / f'{name}-old.csv').rename(path)
    return path


def delete(folder: Path, name: str) -> Path:
    path = folder / f'{name}-old.csv'
    path.unlink()
    return path


def make_folder(folder: Path, name: str) -> Path:
    path = folder / f'{name}-folder'
    path.mkdir()
    return path


def link(folder: Path, name: str) -> Path:
    path = folder / f'{name}-link.csv'
    path.hardlink_to(folder / f'{name}-old.csv')
    return path


def symlink(folder: Path, name: str) -> Path:
    path = folder / f'{name}-symlink.csv'
    path.symlink_to(folder / f'{name}-old.csv')
    return path


def clone(folder: Path, name: str) -> Path:
    path = folder / f'{name}-clone.csv'
    library = ctypes.CDLL(None, use_errno=True)
    library.clonefile(os.fsencode(folder / f'{name}-old.csv'), os.fsencode(path), 0)
    return path


def child(folder: Path, name: str) -> Path:
    path = folder / f'{name}-child.csv'
    subprocess.run(['cp', str(folder / f'{name}-old.csv'), str(path)], check=True)
    return path


def database(folder: Path, name: str) -> Path:
    path = folder / f'{name}.gpkg'
    connection = sqlite3.connect(path)
    connection.execute('create table t (a)')
    connection.execute('insert into t values (1)')
    connection.commit()
    connection.close()
    return path


def big_file(folder: Path, name: str) -> Path:
    path = folder / f'{name}.tif'
    path.write_bytes(bytes(30_000_000))
    return path


def many_files(folder: Path, name: str) -> Path:
    inside = folder / f'{name}-many'
    inside.mkdir()
    for number in range(100):
        path = inside / f'{number}.csv'
        path.write_text('new\n')
    return path


CHANGES = [
    new_file, rewrite, append, write_through_map, write_through_map_and_flush, write_through_map_after_close,
    rename, delete, make_folder, link, symlink, clone, child, database, big_file, many_files,
]


def samples(root: str, index: int, results: multiprocessing.Queue) -> None:
    """Make one kind of change again and again, each time followed by a mark."""
    change = CHANGES[index]
    folder = Path(root, change.__name__)
    marks = folder / 'marks'
    marks.mkdir(parents=True)
    out = []
    missing = 0
    with Probe(folder) as probe:
        for number in range(ROUNDS):
            old = folder / f'{number}-old.csv'
            old.write_text(OLD)
            time.sleep(0.15)
            first = len(probe.events)
            path = os.path.realpath(folder) + os.sep
            start = time.monotonic()
            changed = change(folder, str(number))
            os.utime(marks)
            marked = time.monotonic()
            path += os.path.relpath(changed, folder)
            seen = {}
            while time.monotonic() - marked < 1.5 and len(seen) < 2:
                for event in probe.events[first:]:
                    if event.path == path:
                        # the last one counts for a file, since it is the one of its close
                        seen['change'] = event
                    elif event.path.endswith('/marks'):
                        seen.setdefault('mark', event)
                time.sleep(0.0005)
            time.sleep(0.15)
            for event in probe.events[first:]:
                if event.path == path:
                    seen['change'] = event
            if len(seen) < 2:
                missing += 1
                continue
            out.append(((marked - start) * 1000, seen['mark'].batch < seen['change'].batch, (seen['change'].at - seen['mark'].at) * 1000, (seen['mark'].at - marked) * 1000))
    early = [sample for sample in out if sample[1]]
    line = f'{change.__name__:32} {len(out):3} times, mark reported first: {len(early):3}'
    if early:
        line += f', change later by up to {max(sample[2] for sample in early):.1f} ms'
    if out:
        line += f'. Mark after {sorted(sample[3] for sample in out)[len(out) // 2]:.1f} ms, at most {max(sample[3] for sample in out):.1f} ms. Change took up to {max(sample[0] for sample in out):.0f} ms'
    if missing:
        line += f'. Not reported: {missing}'
    results.put(line)


def two_streams(root: str, index: int, results: multiprocessing.Queue) -> None:
    """Write in one watched folder and set the mark in another one of the same process."""
    data = Path(root, f'data-{index}')
    marks = Path(root, f'marks-{index}')
    for folder in (data, marks):
        folder.mkdir()
    out = []
    time.sleep(index * 0.5)
    with Probe(data) as probe, Probe(marks) as other:
        for number, rest in enumerate((0.5, 0.5, 0.5, 20, 0.5, 20)):
            time.sleep(rest)
            first = len(probe.events)
            other_first = len(other.events)
            (data / f'{number}.csv').write_text('new\n')
            os.utime(marks)
            marked = time.monotonic()
            while time.monotonic() - marked < 3 and (len(probe.events) == first or len(other.events) == other_first):
                time.sleep(0.0005)
            if len(probe.events) == first or len(other.events) == other_first:
                results.put(f'two streams: after {rest} s one of them said nothing')
                continue
            out.append((rest, (probe.events[first].at - marked) * 1000, (other.events[other_first].at - marked) * 1000))
    results.put(out)


def main() -> None:
    """Run the kinds of changes side by side, then the pairs of streams."""
    sys.stdout.reconfigure(line_buffering=True)
    parent = sys.argv[1] if len(sys.argv) > 1 else None
    root = os.path.realpath(tempfile.mkdtemp(prefix='macos-order-', dir=parent))
    results: multiprocessing.Queue = multiprocessing.Queue()
    try:
        for start in range(0, len(CHANGES), 4):
            chosen = range(start, min(start + 4, len(CHANGES)))
            workers = [multiprocessing.Process(target=samples, args=(root, index, results)) for index in chosen]
            for worker in workers:
                worker.start()
            for worker in workers:
                worker.join(120)
                if worker.is_alive():
                    worker.kill()
            while not results.empty():
                print(results.get())
                time.sleep(0.05)
        workers = [multiprocessing.Process(target=two_streams, args=(root, index, results)) for index in range(8)]
        for worker in workers:
            worker.start()
        pairs = []
        for _ in workers:
            result = results.get(timeout=120)
            if isinstance(result, str):
                print(result)
                continue
            pairs += result
        for rest in (0.5, 20):
            chosen = [pair for pair in pairs if pair[0] == rest]
            late = sorted(change - mark for _, change, mark in chosen)
            print(
                f'two streams, {rest} s of rest: {len(chosen)} times. The change came {late[0]:.1f} to {late[-1]:.1f} ms after the mark '
                f'(median {late[len(late) // 2]:.1f}). Longest delay of a change {max(pair[1] for pair in chosen):.0f} ms, of a mark {max(pair[2] for pair in chosen):.0f} ms'
            )
    finally:
        shutil.rmtree(root, ignore_errors=True)


if __name__ == '__main__':
    main()
