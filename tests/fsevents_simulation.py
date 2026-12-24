"""
A stand-in for macOS's FSEvents, to run the tests of Trail's macOS observer on Linux.

    python -m pytest -p tests.fsevents_simulation

It takes the place of `_watchdog_fsevents`, the extension through which watchdog reads FSEvents, and
makes every session use the observer of `trail.macos`. The changes are read with inotify, and told
the way FSEvents tells them:

- An event names a path and the inode number of an item. It has the flags of all that happened to
  the two before.
- A file counts as modified once a program that wrote to it closes it.
- A rename is two events, one for each path.
- The events come in batches. A batch names the same path and inode number once.

`pytest --help` lists the options that make it less kind, under "FSEvents simulation". It shows what
Trail makes of events as documented. It cannot show what a real Mac does.
"""
from __future__ import annotations

import errno
import os
import random
import shutil
import stat
import sys
import tempfile
import threading
import time
from collections import deque
from collections.abc import Callable, Iterator
from enum import IntFlag
from pathlib import Path
from types import ModuleType
from typing import NamedTuple

import pytest
from watchdog.events import FileSystemEvent, FileSystemEventHandler
from watchdog.observers.inotify import InotifyObserver

from trail.macos.states import fold

# how the names of the folders start that `Daemon.wait_until_all_is_posted` makes. No stream is
# told of them
MARKER = '.fsevents-drain-'
# the folder all tests work in, which the daemon watches
ROOT = pytest.StashKey[str]()


class Flag(IntFlag):
    """What FSEvents can say about an item, with Apple's values."""

    MUST_SCAN_SUBDIRS = 0x1
    USER_DROPPED = 0x2
    KERNEL_DROPPED = 0x4
    EVENT_IDS_WRAPPED = 0x8
    HISTORY_DONE = 0x10
    ROOT_CHANGED = 0x20
    MOUNT = 0x40
    UNMOUNT = 0x80
    CREATED = 0x100
    REMOVED = 0x200
    INODE_META_MOD = 0x400
    RENAMED = 0x800
    MODIFIED = 0x1000
    FINDER_INFO_MOD = 0x2000
    CHANGE_OWNER = 0x4000
    XATTR_MOD = 0x8000
    IS_FILE = 0x10000
    IS_DIR = 0x20000
    IS_SYMLINK = 0x40000
    OWN_EVENT = 0x80000
    IS_HARDLINK = 0x100000
    IS_LAST_HARDLINK = 0x200000
    CLONED = 0x400000


# the attributes of an event in watchdog's extension, and the flags they stand for
ATTRIBUTE2FLAG = {
    'is_coalesced': Flag(0),
    'must_scan_subdirs': Flag.MUST_SCAN_SUBDIRS,
    'is_user_dropped': Flag.USER_DROPPED,
    'is_kernel_dropped': Flag.KERNEL_DROPPED,
    'is_event_ids_wrapped': Flag.EVENT_IDS_WRAPPED,
    'is_history_done': Flag.HISTORY_DONE,
    'is_root_changed': Flag.ROOT_CHANGED,
    'is_mount': Flag.MOUNT,
    'is_unmount': Flag.UNMOUNT,
    'is_created': Flag.CREATED,
    'is_removed': Flag.REMOVED,
    'is_inode_meta_mod': Flag.INODE_META_MOD,
    'is_renamed': Flag.RENAMED,
    'is_modified': Flag.MODIFIED,
    'is_item_finder_info_modified': Flag.FINDER_INFO_MOD,
    'is_owner_change': Flag.CHANGE_OWNER,
    'is_xattr_mod': Flag.XATTR_MOD,
    'is_file': Flag.IS_FILE,
    'is_directory': Flag.IS_DIR,
    'is_symlink': Flag.IS_SYMLINK,
    'is_own_event': Flag.OWN_EVENT,
    'is_hardlink': Flag.IS_HARDLINK,
    'is_last_hardlink': Flag.IS_LAST_HARDLINK,
    'is_cloned': Flag.CLONED,
}


class NativeEvent:
    """One event as watchdog's extension gives it to watchdog's own emitter."""

    def __init__(
            self,
            path: str,
            inode: int | None,
            flags: int,
            event_id: int,
    ) -> None:
        self.path = path
        self.inode = inode
        self.flags = flags
        self.event_id = event_id

    def __getattr__(self, name: str) -> bool:
        flag = ATTRIBUTE2FLAG.get(name)
        if flag is None:
            raise AttributeError(name)
        is_set = bool(self.flags & flag)
        return is_set

    def __repr__(self) -> str:
        out = f'NativeEvent({self.path!r}, {self.inode}, {Flag(self.flags)!r})'
        return out


class Item(NamedTuple):
    """What an event names: a path, and the inode number of what was there, if it is known."""

    path: str
    inode: int | None


class Options(NamedTuple):
    """How unkind the stand-in is. `pytest_addoption` describes each option."""

    delay: float
    replay: float
    is_replaced_inode: bool
    shuffle: int | None
    trace: Path | None

    @classmethod
    def from_command_line(cls, config: pytest.Config) -> Options:
        """Return the options given on the command line."""
        out = cls(
            delay=config.getoption('--fsevents-delay'),
            replay=config.getoption('--fsevents-replay'),
            is_replaced_inode=config.getoption('--fsevents-replaced-inode'),
            shuffle=config.getoption('--fsevents-shuffle'),
            trace=config.getoption('--fsevents-trace'),
        )
        return out


class Stream:
    """An FSEventStream. It gives what the daemon posts at and below its path to a callback."""

    def __init__(
            self,
            paths: list[str],
            latency: float = 0.01,
    ) -> None:
        [self.path] = paths
        self.latency = latency
        self.condition = threading.Condition()
        # the flags of each item in the next batch
        self.pending: dict[Item, int] = {}
        self.is_stopped = False

    def covers(self, path: str) -> bool:
        """Whether the stream reports what happens at a path."""
        is_covered = (
            path == self.path
            or path.startswith(self.path + os.sep)
        )
        return is_covered

    def add_to_next_batch(
            self,
            item: Item,
            flags: int,
    ) -> None:
        """Add an event to the next batch."""
        with self.condition:
            self.pending[item] = self.pending.get(item, 0) | flags
            self.condition.notify()

    def run(
            self,
            callback: Callable[[list[str], list[int | None], list[int], list[int]], None],
            started: Callable[[], None] | None = None,
    ) -> None:
        """Deliver batches to the callback until `stop`. `started` is called before the first."""
        daemon = Daemon.instance
        daemon.wait_until_all_is_posted()
        daemon.add_stream(self)
        if started is not None:
            started()
        delivered = 0.0
        try:
            while True:
                with self.condition:
                    self.condition.wait_for(lambda: self.pending or self.is_stopped)
                    if self.is_stopped:
                        return
                # the first event after a quiet time comes at once, and the later ones are batched
                remaining = delivered + self.latency - time.monotonic()
                if remaining > 0:
                    time.sleep(remaining)
                with self.condition:
                    batch, self.pending = daemon.batch_and_remainder(self.pending)
                delivered = time.monotonic()
                daemon.trace_batch(self, batch)
                callback(
                    [item.path for item in batch],
                    [item.inode for item in batch],
                    list(batch.values()),
                    [daemon.next_id() for _ in batch],
                )
        finally:
            daemon.remove_stream(self)

    def stop(self) -> None:
        """End `run`."""
        with self.condition:
            self.is_stopped = True
            self.condition.notify()


class Daemon(FileSystemEventHandler):
    """The stand-in for `fseventsd`, the process that tells every stream what happened."""

    instance: Daemon

    def __init__(
            self,
            root: str,
            options: Options,
    ) -> None:
        self.root = root
        self.options = options
        self.random = random.Random(options.shuffle)
        self.lock = threading.RLock()
        self.streams: set[Stream] = set()
        # the flags of an item add up and are never cleared
        self.flags: dict[Item, int] = {}
        # the inode number last seen at each path
        self.inodes: dict[str, int] = {}
        # the files that were written since they were last closed
        self.written: set[str] = set()
        # what was posted lately, with its time, for the option `--fsevents-replay`
        self.recent: deque[tuple[float, Item, int]] = deque(maxlen=4096)
        self.last_id = 0
        # the number given to an item whose inode nobody knows any more. It counts down
        self.lost = 0
        self.markers = 0
        self.waiting: dict[str, threading.Event] = {}
        self.trace = None
        if options.trace is not None:
            self.trace = options.trace.open('a', encoding='utf-8')
        # what inotify reported and is not posted yet, with the time to post it
        self.queue: deque[tuple[float, FileSystemEvent]] = deque()
        self.arrived = threading.Condition()
        self.observer = InotifyObserver()
        self.observer.schedule(self, root, recursive=True)
        self.observer.start()
        threading.Thread(target=self.post_queued_events, daemon=True, name='fseventsd').start()

    def wait_until_all_is_posted(self) -> None:
        """Wait until every change made so far is posted. A new stream is not told of them."""
        with self.lock:
            self.markers += 1
            path = os.path.join(self.root, f'{MARKER}{self.markers}')
            seen = threading.Event()
            self.waiting[path] = seen
        os.mkdir(path)
        seen.wait(5)
        os.rmdir(path)

    def add_stream(self, stream: Stream) -> None:
        """Post events to a stream from now on, and those of the last `replay` seconds."""
        with self.lock:
            start = time.monotonic() - self.options.replay
            for posted, item, flags in self.recent:
                if (
                    posted >= start
                    and stream.covers(item.path)
                ):
                    stream.add_to_next_batch(item, flags)
            self.streams.add(stream)

    def remove_stream(self, stream: Stream) -> None:
        """Stop posting events to a stream."""
        with self.lock:
            self.streams.discard(stream)

    def batch_and_remainder(
            self,
            pending: dict[Item, int],
    ) -> tuple[dict[Item, int], dict[Item, int]]:
        """Return the batch to deliver now and the events left for the next one, if shuffled."""
        batch = list(pending.items())
        kept = []
        if (
            self.options.shuffle is not None
            and len(batch) > 1
        ):
            self.random.shuffle(batch)
            if self.random.random() < 0.5:
                middle = len(batch) // 2
                kept = batch[middle:]
                batch = batch[:middle]
        return dict(batch), dict(kept)

    def next_id(self) -> int:
        """Return the ID of the next event."""
        self.last_id += 1
        return self.last_id

    def next_lost_inode(self) -> int:
        """Return a number for an item whose inode nobody knows any more."""
        self.lost -= 1
        return self.lost

    def trace_batch(
            self,
            stream: Stream,
            batch: dict[Item, int],
    ) -> None:
        """Write a batch to the file of `--fsevents-trace`, below the test that got it."""
        if self.trace is None:
            return
        test = os.environ.get('PYTEST_CURRENT_TEST', '')
        lines = [f'{time.monotonic():.4f} {test} {stream.path}\n']
        for item, flags in batch.items():
            lines.append(f'    {item.path} {item.inode} {Flag(flags)!r}\n')
        self.trace.writelines(lines)
        self.trace.flush()

    def on_any_event(self, event: FileSystemEvent) -> None:
        """Queue one inotify event for `post_queued_events`."""
        due = time.monotonic() + self.options.delay
        with self.arrived:
            self.queue.append((due, event))
            self.arrived.notify_all()

    def post_queued_events(self) -> None:
        """Post what macOS would post for each inotify event, in order. This never returns."""
        while True:
            with self.arrived:
                self.arrived.wait_for(lambda: self.queue)
                due, event = self.queue.popleft()
            remaining = due - time.monotonic()
            if remaining > 0:
                time.sleep(remaining)
            with self.lock:
                self.post_inotify_event(event)

    def post_to_streams(
            self,
            path: str,
            inode: int,
            flags: int,
    ) -> None:
        """Add flags to those of an item, and tell every stream that covers its path."""
        item = Item(path, inode)
        flags |= self.flags.get(item, 0)
        self.flags[item] = flags
        self.recent.append((time.monotonic(), item, flags))
        for stream in self.streams:
            if stream.covers(path):
                stream.add_to_next_batch(item, flags)

    def post_root_change(self, path: str) -> None:
        """Tell every stream whose folder is at or below a path that the folder is gone from it."""
        for stream in self.streams:
            if (
                stream.path == path
                or stream.path.startswith(path + os.sep)
            ):
                stream.add_to_next_batch(Item(stream.path, None), Flag.ROOT_CHANGED)

    def current_path_of_item_gone_from(self, path: str) -> str | None:
        """Return where an item that is gone from a path is now, or None if it was deleted."""
        # macOS knows the inode number of an item whatever happens to the item next. inotify does
        # not tell it. The later events are searched for a rename of the item, or of a folder above
        deadline = time.monotonic() + 0.1
        while True:
            with self.arrived:
                later = [event for _, event in self.queue]
            current = path
            for event in later:
                source = os.fsdecode(event.src_path)
                if (
                    source != current
                    and not current.startswith(source + os.sep)
                ):
                    continue
                if event.event_type == 'deleted':
                    return None
                if (
                    event.event_type == 'moved'
                    and not event.is_synthetic
                ):
                    current = os.fsdecode(event.dest_path) + current[len(source):]
            if (
                current != path
                and os.path.lexists(current)
            ):
                return current
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return None
            with self.arrived:
                if len(self.queue) == len(later):
                    self.arrived.wait(remaining)

    def inode_and_kind_of_new_item(self, path: str) -> tuple[int, Flag]:
        """Return the inode number of the item that was made at a path, and the flag of its kind."""
        try:
            metadata = os.lstat(path)
        except OSError:
            current = self.current_path_of_item_gone_from(path)
            if current is not None:
                return self.inode_and_kind_of_new_item(current)
            return self.next_lost_inode(), Flag.IS_FILE
        if stat.S_ISDIR(metadata.st_mode):
            kind = Flag.IS_DIR
        elif stat.S_ISLNK(metadata.st_mode):
            kind = Flag.IS_SYMLINK
        else:
            kind = Flag.IS_FILE
            if metadata.st_nlink > 1:
                kind |= Flag.IS_HARDLINK
        return metadata.st_ino, kind

    def known_inode(self, path: str) -> int:
        """Return the inode number of the item at a path, and remember it."""
        inode = self.inodes.get(path)
        if inode is None:
            inode, _ = self.inode_and_kind_of_new_item(path)
            self.inodes[path] = inode
        return inode

    def post_inotify_event(self, event: FileSystemEvent) -> None:
        """Post what macOS posts for one inotify event."""
        path = os.fsdecode(event.src_path)
        if (
            path == self.root
            and event.event_type != 'moved'
        ):
            return
        if os.path.basename(path).startswith(MARKER):
            seen = self.waiting.pop(path, None)
            if seen is not None:
                seen.set()
            return
        kind = Flag.IS_FILE
        if event.is_directory:
            kind = Flag.IS_DIR
        if event.event_type == 'created':
            self.post_creation(path)
        elif event.event_type == 'deleted':
            self.post_deletion(path, kind)
        elif (
            event.event_type == 'moved'
            and not event.is_synthetic
        ):
            self.post_rename(path, os.fsdecode(event.dest_path), kind)
        elif event.event_type == 'attrib':
            self.post_to_streams(path, self.known_inode(path), Flag.INODE_META_MOD | kind)
        elif (
            event.event_type == 'modified'
            and not event.is_directory
        ):
            self.written.add(path)
        elif (
            event.event_type == 'closed'
            and path in self.written
        ):
            self.written.discard(path)
            self.post_to_streams(path, self.known_inode(path), Flag.MODIFIED | kind)

    def post_creation(self, path: str) -> None:
        """Post that an item was made."""
        inode, kind = self.inode_and_kind_of_new_item(path)
        self.inodes[path] = inode
        flags = Flag.CREATED | kind
        if (
            kind == Flag.IS_FILE
            and self.was_written_before_inotify_watched(path)
        ):
            flags |= Flag.MODIFIED
        self.post_to_streams(path, inode, flags)

    def was_written_before_inotify_watched(self, path: str) -> bool:
        """Whether a new file was written before inotify watched the new folder it is in."""
        try:
            size = os.lstat(path).st_size
        except OSError:
            return False
        if (
            size == 0
            or path in self.written
        ):
            return False
        # inotify then reported no open. That of any other new file comes right after its creation
        with self.arrived:
            was_opened_later = self.arrived.wait_for(
                lambda: any(
                    event.event_type == 'opened'
                    and os.fsdecode(event.src_path) == path
                    for _, event in self.queue
                ),
                timeout=0.05,
            )
        was_written = not was_opened_later
        return was_written

    def post_deletion(
            self,
            path: str,
            kind: Flag,
    ) -> None:
        """Post that an item was deleted."""
        inode = self.inodes.pop(path, None)
        try:
            current = os.lstat(path).st_ino
        except OSError:
            current = None
        if (
            inode is None
            or inode == current
        ):
            # Linux gave the inode number to what was made at the path next. macOS would not
            if inode is not None:
                self.inodes[path] = inode
            inode = self.next_lost_inode()
        self.written.discard(path)
        self.post_to_streams(path, inode, Flag.REMOVED | kind)
        if kind & Flag.IS_DIR:
            self.post_root_change(path)

    def post_rename(
            self,
            source: str,
            destination: str,
            kind: Flag,
    ) -> None:
        """Post the two events of a rename."""
        inode = self.inodes.pop(source, None)
        if inode is None:
            inode, _ = self.inode_and_kind_of_new_item(destination)
        replaced = self.inodes.get(destination)
        self.inodes[destination] = inode
        below = source + os.sep
        for path in list(self.inodes):
            if path.startswith(below):
                self.inodes[destination + path[len(source):]] = self.inodes.pop(path)
        self.post_to_streams(source, inode, Flag.RENAMED | kind)
        named = inode
        if (
            self.options.is_replaced_inode
            and replaced is not None
        ):
            named = replaced
        self.post_to_streams(destination, named, Flag.RENAMED | kind)
        if source in self.written:
            self.written.discard(source)
            self.written.add(destination)
        if kind & Flag.IS_DIR:
            self.post_root_change(source)


def path_on_disk(path: str | Path) -> str:
    """Return the path of a directory as its folders list it. macOS has a system call for this."""
    if not os.path.isdir(path):
        raise FileNotFoundError(errno.ENOENT, os.strerror(errno.ENOENT), str(path))
    out = os.sep
    for name in Path(os.path.realpath(path)).parts[1:]:
        names = os.listdir(out)
        if name not in names:
            [name] = [
                other
                for other in names
                if fold(other) == fold(name)
            ]
        out = os.path.join(out, name)
    return out


class MacSystem:
    """Stands in for the module `sys` in the test modules, and says that the platform is macOS."""

    platform = 'darwin'

    def __getattr__(self, name: str) -> object:
        out = getattr(sys, name)
        return out


def pytest_addoption(parser: pytest.Parser) -> None:
    """Add the options that make the stand-in less kind."""
    group = parser.getgroup('FSEvents simulation')
    group.addoption(
        '--fsevents-delay',
        type=float,
        default=0.0,
        metavar='SECONDS',
        help='deliver every event this much later',
    )
    group.addoption(
        '--fsevents-shuffle',
        type=int,
        metavar='SEED',
        help='shuffle every batch, and hold half of some batches back for the next one',
    )
    group.addoption(
        '--fsevents-replaced-inode',
        action='store_true',
        help='where a file was renamed onto another, name the one that was replaced',
    )
    group.addoption(
        '--fsevents-replay',
        type=float,
        default=0.0,
        metavar='SECONDS',
        help='also tell a new watch what happened in the last seconds before it',
    )
    group.addoption(
        '--fsevents-trace',
        type=Path,
        metavar='FILE',
        help='write every batch to a file',
    )
    group.addoption(
        '--fsevents-observer',
        choices=('trail', 'watchdog'),
        default='trail',
        help="use Trail's observer for macOS, or watchdog's own",
    )


@pytest.hookimpl(tryfirst=True)
def pytest_configure(config: pytest.Config) -> None:
    """Put all temporary folders where the daemon watches, and make sessions use the stand-in."""
    if sys.platform != 'linux':
        raise pytest.UsageError('the FSEvents simulation reads changes with inotify, on Linux')
    root = os.path.realpath(tempfile.mkdtemp(prefix='fsevents-'))
    config.stash[ROOT] = root
    config.option.basetemp = os.path.join(root, 'pytest')
    os.environ['TMPDIR'] = root
    tempfile.tempdir = root
    Daemon.instance = Daemon(root, Options.from_command_line(config))
    extension = ModuleType('_watchdog_fsevents')
    extension.NativeEvent = NativeEvent
    extension.Stream = Stream
    sys.modules['_watchdog_fsevents'] = extension

    import trail.macos.observer
    import trail.watchdog

    if config.getoption('--fsevents-observer') == 'watchdog':
        from watchdog.observers.fsevents import FSEventsObserver as Observer
    else:
        from trail.macos.observer import MacObserver as Observer
    trail.macos.observer._path_on_disk = path_on_disk
    trail.watchdog.observer_for = lambda session: Observer()


def pytest_unconfigure(config: pytest.Config) -> None:
    """Remove the temporary folder."""
    root = config.stash.get(ROOT, None)
    if root is not None:
        shutil.rmtree(root, ignore_errors=True)


def pytest_collection_modifyitems(items: list[pytest.Item]) -> None:
    """Skip what is skipped on macOS, and let the tests find that they run there."""
    system = MacSystem()
    for item in items:
        module = item.getparent(pytest.Module).obj
        if getattr(module, 'sys', None) is sys:
            module.sys = system
        for mark in skips_on_macos(item):
            item.add_marker(mark)


def skips_on_macos(item: pytest.Item) -> Iterator[pytest.MarkDecorator]:
    """Yield a skip for each mark of a test that says that only inotify reports what it needs."""
    for mark in item.iter_markers('skipif'):
        reason = mark.kwargs.get('reason', '')
        if reason.startswith('only inotify'):
            yield pytest.mark.skip(reason=reason)
