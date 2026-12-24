"""
Print what FSEvents says about a series of file changes on this Mac.

    python -m pip install "watchdog>=7.1"
    python macos_probe.py [folder]

The changes are made in a new folder inside the given one, which is the temporary folder by default.
The new folder is deleted at the end. The disk matters, so give a folder where projects are kept.
Trail does not have to be installed. The plan `ai/plan/12-23-1-macos-support.md` lists the questions
this answers.
"""
from __future__ import annotations

import ctypes
import fcntl
import mmap
import os
import platform
import shutil
import statistics
import subprocess
import sys
import tempfile
import threading
import time
import unicodedata
from collections.abc import Callable
from importlib.metadata import version
from pathlib import Path
from typing import NamedTuple, Self

import _watchdog_fsevents as fsevents

FLAGS = {
    0x1: 'MustScanSubDirs',
    0x2: 'UserDropped',
    0x4: 'KernelDropped',
    0x8: 'EventIdsWrapped',
    0x10: 'HistoryDone',
    0x20: 'RootChanged',
    0x40: 'Mount',
    0x80: 'Unmount',
    0x100: 'Created',
    0x200: 'Removed',
    0x400: 'InodeMetaMod',
    0x800: 'Renamed',
    0x1000: 'Modified',
    0x2000: 'FinderInfoMod',
    0x4000: 'ChangeOwner',
    0x8000: 'XattrMod',
    0x10000: 'IsFile',
    0x20000: 'IsDir',
    0x40000: 'IsSymlink',
    0x80000: 'OwnEvent',
    0x100000: 'IsHardlink',
    0x200000: 'IsLastHardlink',
    0x400000: 'Cloned',
}
MODIFIED = 0x1000
DROPPED = 0x1 | 0x2 | 0x4
# tells `renamex_np` to swap the two names
RENAME_SWAP = 0x2


class Event(NamedTuple):
    """One event, with the time it arrived and the number of the batch it came in."""

    at: float
    batch: int
    path: str
    inode: int | None
    flags: int

    def names(self) -> str:
        """Return Apple's names of the flags."""
        out = '|'.join(
            name
            for bit, name in FLAGS.items()
            if self.flags & bit
        )
        return out


class Probe:
    """A stream of one folder, and the events it gave."""

    def __init__(self, folder: Path) -> None:
        self.folder = folder
        self.events: list[Event] = []
        self.batches = 0
        self.stream = fsevents.Stream([str(folder)], latency=0.01)

    def __enter__(self) -> Self:
        started = threading.Event()
        arguments = (self.receive, started.set)
        self.thread = threading.Thread(target=self.stream.run, args=arguments, daemon=True)
        self.thread.start()
        started.wait(5)
        return self

    def __exit__(self, *exception: object) -> None:
        self.stream.stop()
        self.thread.join(5)

    def receive(
            self,
            paths: list[str],
            inodes: list[int | None],
            flags: list[int],
            ids: list[int],
    ) -> None:
        """Keep the events of one batch."""
        at = time.monotonic()
        self.batches += 1
        for path, inode, flag in zip(paths, inodes, flags, strict=True):
            event = Event(at=at, batch=self.batches, path=path, inode=inode, flags=flag)
            self.events.append(event)

    def show(
            self,
            title: str,
            change: Callable[[], object],
            wait: float = 0.6,
    ) -> None:
        """Make a change and print the events of the time after it."""
        first = len(self.events)
        start = time.monotonic()
        change()
        time.sleep(wait)
        print(f'\n{title}')
        for event in self.events[first:]:
            # backslashes tell a composed letter from a decomposed one
            name = ascii(os.path.relpath(event.path, self.folder))
            delay = (event.at - start) * 1000
            print(f'  {delay:6.1f} ms  batch {event.batch}  {name}  {event.inode}  {event.names()}')
        if len(self.events) == first:
            print('  nothing')


def show_disk(folder: Path) -> None:
    """Print the macOS version, the disk of a folder and whether names differ by case."""
    print(f'macOS {platform.mac_ver()[0]} on {platform.machine()}')
    print(f'Python {platform.python_version()}, watchdog {version("watchdog")}')
    subprocess.run(['df', str(folder)], check=False)
    (folder / 'Case').touch()
    print('names differ by case:', not (folder / 'case').exists())
    (folder / 'Case').unlink()


def show_writes(folder: Path) -> None:
    """Show when a write is reported."""
    file = folder / 'data.csv'
    with Probe(folder) as probe:
        probe.show('An empty file is made', file.touch)
        probe.show('It is written', lambda: file.write_text('one\n', encoding='utf-8'))
        handle = file.open('a', encoding='utf-8')

        def write_and_sync() -> None:
            """Write to the open file, and make sure that it reaches the disk."""
            handle.write('two\n')
            handle.flush()
            os.fsync(handle.fileno())

        probe.show('It is written and synced, but not closed (expected: nothing)', write_and_sync)
        probe.show('It is closed', handle.close)

        def write_through_a_map() -> None:
            """Change the first byte of the file in memory."""
            with file.open('r+b') as opened, mmap.mmap(opened.fileno(), 0) as mapped:
                mapped[0] = ord('O')
                mapped.flush()

        probe.show('It is written through a memory map', write_through_a_map)
        probe.show('Its permissions change', lambda: file.chmod(0o600))
        probe.show('It is written again', lambda: file.write_text('three\n', encoding='utf-8'))


def swap_names(
        one: Path,
        other: Path,
) -> None:
    """Let two files swap their names in one step."""
    library = ctypes.CDLL(None, use_errno=True)
    if library.renamex_np(os.fsencode(one), os.fsencode(other), RENAME_SWAP):
        number = ctypes.get_errno()
        print(f'  the names could not be swapped: {os.strerror(number)}')


def show_renames(folder: Path) -> None:
    """Show which paths and inode numbers a rename names."""
    file = folder / 'old.csv'
    file.write_text('old\n', encoding='utf-8')
    staged = folder / 'staged.csv'
    staged.write_text('staged\n', encoding='utf-8')
    raw = folder / 'raw'
    raw.mkdir()
    (raw / 'inside.csv').write_text('inside\n', encoding='utf-8')
    time.sleep(1)
    with Probe(folder) as probe:
        before = file.stat().st_ctime_ns
        probe.show('A file is renamed', lambda: file.rename(folder / 'new.csv'))
        after = (folder / 'new.csv').stat().st_ctime_ns
        print('  the rename changed its ctime:', before != after)
        target = folder / 'new.csv'
        print(f'\n  staged.csv is {staged.stat().st_ino}, new.csv is {target.stat().st_ino}')
        probe.show('staged.csv is renamed onto new.csv', lambda: staged.replace(target))
        staged.write_text('staged again\n', encoding='utf-8')
        time.sleep(1)
        print(f'\n  staged.csv is {staged.stat().st_ino}, new.csv is {target.stat().st_ino}')
        probe.show('staged.csv and new.csv swap their names', lambda: swap_names(staged, target))
        probe.show('A folder with a file in it is renamed', lambda: raw.rename(folder / 'clean'))
        probe.show('It is deleted', lambda: shutil.rmtree(folder / 'clean'))


def show_cases(folder: Path) -> None:
    """Show how a name is spelled that a program types in another case than the one on the disk."""
    raw = folder / 'raw'
    raw.mkdir()
    file = raw / 'data.csv'
    file.write_text('one\n', encoding='utf-8')
    typed = raw / 'DATA.csv'
    if not typed.exists():
        print('\nNames differ by case on this disk, so nothing is shown')
        return
    time.sleep(1)
    with Probe(raw) as probe:
        probe.show(
            'data.csv is written as DATA.csv',
            lambda: typed.write_text('longer\n', encoding='utf-8'),
        )
        probe.show('data.csv becomes Data.csv', lambda: file.rename(raw / 'Data.csv'))
        print('  the folder lists:', os.listdir(raw))
        probe.show('Data.csv is renamed as DATA.csv', lambda: typed.rename(raw / 'other.csv'))
        probe.show('other.csv is deleted as OTHER.csv', lambda: (raw / 'OTHER.csv').unlink())
    other = folder / 'RAW'
    descriptor = os.open(other, os.O_RDONLY)
    on_disk = fcntl.fcntl(descriptor, fcntl.F_GETPATH, bytes(1024))
    os.close(descriptor)
    print(f'\n  RAW is opened, and F_GETPATH says {on_disk.rstrip(bytes(1))!r}')
    with Probe(other) as probe:
        probe.show(
            'The folder raw is watched as RAW, and a file is written in it',
            lambda: file.write_text('one\n', encoding='utf-8'),
        )


def show_unicode_names(folder: Path) -> None:
    """Show how a name with an accent is spelled."""
    composed = folder / unicodedata.normalize('NFC', 'données.csv')
    decomposed = folder / unicodedata.normalize('NFD', 'données.csv')
    with Probe(folder) as probe:
        probe.show('A composed name is made', lambda: composed.write_text('a\n', encoding='utf-8'))
        print('  the folder lists:', [ascii(name) for name in os.listdir(folder)])
        if decomposed.exists():
            probe.show(
                'It is written as the decomposed name',
                lambda: decomposed.write_text('longer\n', encoding='utf-8'),
            )
            probe.show('It is renamed to the decomposed name', lambda: composed.rename(decomposed))
            print('  the folder lists:', [ascii(name) for name in os.listdir(folder)])


def show_links(folder: Path) -> None:
    """Show what is said of hard links and clones."""
    file = folder / 'data.csv'
    file.write_text('one\n', encoding='utf-8')
    link = folder / 'link.csv'
    clone = ('cp', '-c', str(file), str(folder / 'clone.csv'))
    time.sleep(1)
    with Probe(folder) as probe:
        probe.show('A hard link is made', lambda: link.hardlink_to(file))
        probe.show(
            'The file is written through it',
            lambda: link.write_text('two\n', encoding='utf-8'),
        )
        probe.show('The file is cloned', lambda: subprocess.run(clone, check=False))


def show_marker(folder: Path) -> None:
    """Show whether setting a folder's own mtime again can mark the end of all earlier events."""
    with Probe(folder) as probe:
        metadata = folder.stat()
        times = (metadata.st_atime_ns, metadata.st_mtime_ns)

        def write_and_mark() -> None:
            """Write a file, and then set the folder's times to what they were."""
            (folder / 'last.csv').write_text('last\n', encoding='utf-8')
            os.utime(folder, ns=times)

        probe.show('A file is written, and the times of the folder are set again', write_and_mark)


def show_delays(folder: Path) -> None:
    """Print how long a write takes to be reported."""
    delays = []
    with Probe(folder) as probe:
        for number in range(50):
            first = len(probe.events)
            (folder / f'{number}.csv').write_text('a\n', encoding='utf-8')
            closed = time.monotonic()
            while (
                len(probe.events) == first
                and time.monotonic() - closed < 2
            ):
                time.sleep(0.0005)
            if len(probe.events) > first:
                delays.append((probe.events[first].at - closed) * 1000)
            time.sleep(0.05)
    print(f'\nDelay of {len(delays)} of 50 writes, in ms')
    if delays:
        median = statistics.median(delays)
        print(f'  shortest {min(delays):.1f}, median {median:.1f}, longest {max(delays):.1f}')


def show_history(folder: Path) -> None:
    """Print which changes from before its start a new stream still reports."""
    print('\nChanges from before a stream started that it reports')
    for wait in (0, 0.02, 0.1, 0.5, 2):
        inside = folder / f'waited-{wait}'
        inside.mkdir()
        (inside / 'a.csv').write_text('a\n', encoding='utf-8')
        time.sleep(wait)
        with Probe(inside) as probe:
            time.sleep(0.6)
            names = [
                f'{os.path.relpath(event.path, inside)} {event.names()}'
                for event in probe.events
            ]
        print(f'  {wait} s before: {names}')


def show_order(folder: Path) -> None:
    """Print whether renames are told in order and in one batch."""
    with Probe(folder) as probe:
        for number in range(200):
            old = folder / f'{number}.old'
            old.write_text('a\n', encoding='utf-8')
            old.rename(folder / f'{number}.new')
        time.sleep(1)
        path2event = {event.path: event for event in probe.events}
    split = 0
    reversed_ = 0
    for number in range(200):
        old = path2event.get(str(folder / f'{number}.old'))
        new = path2event.get(str(folder / f'{number}.new'))
        if (
            old is None
            or new is None
        ):
            continue
        split += old.batch != new.batch
        reversed_ += probe.events.index(old) > probe.events.index(new)
    print('\n200 files are written and renamed at once')
    print(f'  {probe.batches} batches. Paths of one rename in two batches: {split}')
    print(f'  Renames whose new path came first: {reversed_}')


def show_burst(folder: Path) -> None:
    """Print whether events of a burst of small files are dropped."""
    count = 20_000
    with Probe(folder) as probe:
        start = time.monotonic()
        for number in range(count):
            with open(folder / str(number), 'wb') as file:
                file.write(b'x')
        written = time.monotonic()
        while probe.events and time.monotonic() - probe.events[-1].at < 2:
            time.sleep(0.1)
        time.sleep(1)
    dropped = [
        f'{os.path.relpath(event.path, folder)} {event.names()}'
        for event in probe.events
        if event.flags & DROPPED
    ]
    modified = {
        event.path
        for event in probe.events
        if event.flags & MODIFIED
    }
    print(f'\n{count} files are written in {written - start:.1f} s')
    print(f'  files reported as modified: {len(modified)}')
    print(f'  events that say others were dropped: {dropped[:5]} ({len(dropped)} in all)')


def show_old_file(folder: Path) -> None:
    """Show whether a write is still told with what happened to the file long before."""
    file = folder / 'data.csv'
    age = time.time() - file.stat().st_mtime
    with Probe(folder) as probe:
        probe.show(
            f'A file that was made {age:.0f} s ago is written',
            lambda: file.write_text('longer\n', encoding='utf-8'),
        )


def main() -> None:
    """Run every probe in a folder of its own."""
    # keeps the output of `df` and `cp` in its place if this is written to a file
    sys.stdout.reconfigure(line_buffering=True)
    parent = tempfile.gettempdir()
    if len(sys.argv) > 1:
        parent = sys.argv[1]
    root = Path(os.path.realpath(tempfile.mkdtemp(prefix='macos-probe-', dir=parent)))
    probes = (
        show_disk,
        show_writes,
        show_renames,
        show_cases,
        show_unicode_names,
        show_links,
        show_marker,
        show_delays,
        show_history,
        show_order,
        show_burst,
    )
    old = root / 'old'
    old.mkdir()
    (old / 'data.csv').write_text('old\n', encoding='utf-8')
    try:
        for probe in probes:
            folder = root / probe.__name__
            folder.mkdir()
            time.sleep(1)
            probe(folder)
        show_old_file(old)
    finally:
        shutil.rmtree(root, ignore_errors=True)


if __name__ == '__main__':
    main()
