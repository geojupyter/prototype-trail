from __future__ import annotations

import asyncio
import atexit
import errno
import os
import re
import threading
import time
import warnings
import weakref
from collections import UserDict, deque
from collections.abc import Callable, Mapping
from contextlib import suppress
from dataclasses import dataclass, field
from datetime import UTC, datetime
from functools import cached_property, partial
from pathlib import Path
from typing import TYPE_CHECKING, Final, NamedTuple

from watchdog.events import (
    DirCreatedEvent,
    DirDeletedEvent,
    DirMovedEvent,
    FileClosedEvent,
    FileClosedNoWriteEvent,
    FileCreatedEvent,
    FileDeletedEvent,
    FileModifiedEvent,
    FileMovedEvent,
    FileOpenedEvent,
    FileSystemEvent,
    FileSystemEventHandler,
)

from trail import fmt
from trail.asset import Asset, DirAsset
from trail.event import OPS, DirectoryAccessEvent, FileAccessEvent, WatchdogEvent
from trail.node import Node
from trail.observer import catch_up, is_behind, observer_for, pin
from trail.offtrail import decide as offtrail_decision
from trail.session import Session

if TYPE_CHECKING:
    from watchdog.observers.api import BaseObserver, ObservedWatch

    from trail.trail import Trail


class Watchdog(Node):
    # ai: review docstring
    """
    The filesystem watcher of a Trail.

    It picks the directories that `session` watches from the Trail's Dirs and assets:

    - Every Dir and every dirasset is watched recursively.
    - The parent of each Dir and asset is watched alone.

    The handler skips directories `.offtrail` ignores unless an explicitly watched path needs
    them.

    >>> trail: Trail
    >>> trail.watchdog
    Watchdog
        running: True
        watches: [
            ...
    """

    # Trail that owns the watchdog
    _parent: Trail
    # directories listed by __repr__ before the remainder is summarized
    repr_limit = 10

    def __init__(self, parent: Trail) -> None:
        """Create the session owned by this instance."""
        super().__init__(parent)
        # session that watches the directories
        self._session = WatchdogSession(self)

    @property
    def session(self) -> WatchdogSession:
        """The current session, whether or not it has started."""
        return self._session

    @session.deleter
    def session(self) -> None:
        """Close the current session and replace it with a fresh one."""
        self._session.close()
        self._session = WatchdogSession(self)

    @cached_property
    def observers(self) -> list[Callable[[FileAccessEvent], bool]]:
        # ai: review docstring
        """
        Callables offered each file session before it is logged.

        One that returns True takes the session and records it itself, such as a run of Jupyter
        saves of the same file. The session is then not logged here.
        """
        out = []
        return out

    def __repr__(self) -> str:
        # ai: review docstring
        """
        Show whether the session is active, and its watches.

        While the session is not started, the watches are those the next run will place.
        """
        session = self.session
        if session:
            directories = list(session.watches)
        else:
            directories = sorted(self.desired())
        lines = [
            type(self).__name__,
            f'    running: {self.session.is_active!r}',
        ]
        shown = (
            str(directory)
            for directory in directories[:self.repr_limit]
        )
        rendered = fmt.bracketed('watches', shown, len(directories))
        lines.extend(rendered)
        return '\n'.join(lines)

    def wanted(self) -> dict[Path, bool]:
        # ai: review docstring
        """
        Return every directory that would be watched, before `desired` leaves any out.

        Returns:
            Each directory, mapped to whether its watch is recursive.
        """
        trail = self._trail
        out: dict[Path, bool] = {}
        for directory in trail.dirs:
            out[directory.path] = True
        for asset in trail.assets:
            if asset.is_directory:
                out[asset.path] = True
        dir_parents = [
            directory.path.parent
            for directory in trail.dirs
        ]
        asset_parents = [
            asset.directory
            for asset in trail.assets
        ]
        for parent in (*dir_parents, *asset_parents):
            out.setdefault(parent, False)
        return out

    def desired(self) -> dict[Path, bool]:
        # ai: review docstring
        """
        Return the directories to watch.

        - Every Dir and every dirasset is watched recursively.
        - The parent of each Dir and of each asset is watched alone, to see the Dir or asset renamed
          or deleted.
        - A directory inside a recursive watch gets no watch of its own. The recursive watch already
          sees it.
        - Trail metadata and missing directories are left out.

        Returns:
            Each directory, mapped to whether its watch is recursive.

        >>> self.desired()
        {PosixPath('/tmp/tmpp_bl05lq'): True, PosixPath('/tmp'): False}
        """
        trail = self._trail
        wanted = self.wanted()
        roots = {
            path
            for path, recursive in wanted.items()
            if recursive
        }
        return {
            path: recursive
            for path, recursive in wanted.items()
            if not any(
                parent in roots
                for parent in path.parents
            )
               and not trail.entries.is_metadata(path)
               and path.is_dir()
        }

    def covers(self, directory: Path) -> bool:
        # ai: review docstring
        """
        Whether a directory is watched, directly or through a recursive watch above it.

        While the session is not started, it answers for the watches the next run will place. It is
        False for a path that is not a directory.

        >>> project: Path
        >>> self.covers(project / 'data')
        True
        """
        if not directory.is_dir():
            return False
        session = self.session
        if session:
            watches = session.watches
        else:
            watches = self.desired()
        if directory in watches:
            return True
        return any(
            watches.get(parent, False)
            for parent in directory.parents
        )


# queued by stop() after everything else
STOP: Final = object()
# what a warning adds when a watch fails on a limit of the kernel's
LIMITS: Final = {
    errno.ENOSPC: '; raise fs.inotify.max_user_watches',
    errno.EMFILE: '; raise fs.inotify.max_user_instances',
}
EVENT_FILTER: Final = [
    FileCreatedEvent,
    FileModifiedEvent,
    FileDeletedEvent,
    FileMovedEvent,
    FileOpenedEvent,
    # a close tells when the writer is done, and whether an open was a read or a write
    FileClosedEvent,
    FileClosedNoWriteEvent,
    DirCreatedEvent,
    DirDeletedEvent,
    DirMovedEvent,
]
# the file events folded into a session. A move or a deletion stays one event
FOLDED: Final = frozenset({'created', 'modified', 'opened', 'closed', 'closed_no_write'})
CLOSES: Final = frozenset({'closed', 'closed_no_write'})
# the files that make one shapefile with its .shp, by suffix
SHAPEFILE_PARTS: Final = ('.shx', '.dbf', '.prj', '.cpg', '.qix', '.sbn', '.sbx')


def enclosing(
        path: str,
        roots: Mapping[str, object],
) -> str | None:
    # ai: review docstring
    """
    Return the nearest root among `roots` that a path is strictly inside of, or None.
    """
    end = len(path)
    # a walk up the parents as strings, which is cheaper than os.path.dirname
    while True:
        end = path.rfind(os.sep, 0, end)
        if end <= 0:
            return None
        parent = path[:end]
        if parent in roots:
            return parent


class Arrival(NamedTuple):
    # ai: review docstring
    """A watchdog event and the epoch time the observer thread received it."""

    at: float
    event: FileSystemEvent


@dataclass(slots=True, eq=False)
class Access:
    # ai: review docstring
    """
    The open access of one dirasset.

    It holds how many events of each type were counted, and when the first and last events came.
    Concurrent readers and writers share it.
    """

    asset: str
    count: dict[str, int] = field(default_factory=lambda: dict.fromkeys(OPS, 0))
    # epoch seconds of the first and the last event, which become `started` and `timestamp`
    started: float | None = None
    ended: float | None = None
    # monotonic seconds of the last event, which the idle gap is measured from
    seen: float | None = None

    def add(
            self,
            op: str,
            at: float,
            seen: float,
    ) -> None:
        # ai: review docstring
        """
        Count one event.

        Args:
            op:
                The event type, one of `OPS`.
            at:
                Wall-clock time of the event, in epoch seconds.
            seen:
                Monotonic time of the event, in seconds. The idle gap is measured from it.
        """
        if self.started is None:
            self.started = at
        self.ended = at
        self.seen = seen
        self.count[op] += 1

    def to_event(self, asset: DirAsset) -> DirectoryAccessEvent:
        # ai: review docstring
        """
        Return the event that logs the access, for the dirasset at its current path.

        The event type is `opened` if only opens were counted, and `modified` otherwise.
        """
        is_read = all(
            count == 0
            for op, count in self.count.items()
            if op != 'opened'
        )
        if is_read:
            event_type = 'opened'
        else:
            event_type = 'modified'
        event = DirectoryAccessEvent(
            src_path=str(asset.path),
            event_type=event_type,
            timestamp=datetime.fromtimestamp(self.ended, UTC),
            started=datetime.fromtimestamp(self.started, UTC),
            count=dict(self.count),
        )
        event.entry = asset
        return event


@dataclass(slots=True, eq=False)
class _Fold:
    # ai: review docstring
    """
    The open session of one file path: its events folded until the writer is done.

    Times are epoch seconds of the events' arrival.

    - `started` is the first event.
    - `ended` is the last creation, write, write close or replacement. A read does not move it.
    - `last` is the last event of any kind. The deadline is measured from it.
    - `is_closed` says whether nothing is known to hold the file open. A file created or replaced
      without an open, as by a rename from outside the watched folders, is closed. So is a file
      whose last open was followed by a close.
    """

    path: str
    started: float
    ended: float
    last: float
    is_created: bool = False
    is_written: bool = False
    is_close_written: bool = False
    is_closed: bool = False

    def add(
            self,
            event_type: str,
            at: float,
    ) -> None:
        # ai: review docstring
        """
        Fold one event in.

        Args:
            event_type:
                A watchdog event type, or `replaced` for a rename onto the path. A replacement ends
                a write.
            at:
                Arrival time of the event, in epoch seconds.
        """
        self.last = at
        if event_type == 'created':
            self.is_created = True
            # a creation holds nothing open. A writer's open follows it at once
            self.is_closed = True
        elif event_type == 'opened':
            self.is_closed = False
        elif event_type == 'modified':
            self.is_written = True
        elif event_type == 'closed':
            self.is_close_written = True
            self.is_closed = True
        elif event_type == 'closed_no_write':
            self.is_closed = True
        elif event_type == 'replaced':
            self.is_written = True
            self.is_closed = True
        if event_type not in ('opened', 'closed_no_write'):
            self.ended = at

    def deadline(
            self,
            settle: float,
            quiet: float,
    ) -> float:
        # ai: review docstring
        """
        Return the epoch time the session ends if nothing else arrives.

        Args:
            settle:
                Seconds after `last` if the file is closed.
            quiet:
                Seconds after `last` if the file may be held open.
        """
        if self.is_closed:
            out = self.last + settle
        else:
            out = self.last + quiet
        return out

    def event_type(self, is_changed: bool) -> str:
        # ai: review docstring
        """
        Return the folded event's type.

        Args:
            is_changed:
                Whether the size or mtime differs from the last recorded ones. It decides a session
                whose only sign of writing is a write close.

        Returns:
            `created`, `modified` or `opened`.
        """
        if self.is_created:
            return 'created'
        if (
            self.is_written
            or (
                self.is_close_written
                and is_changed
            )
        ):
            return 'modified'
        return 'opened'


class Accesses(UserDict[str, Access]):
    # ai: review docstring
    """
    The open access of each dirasset, by asset id.

    The observer thread counts into it and the loop closes it. Every change holds the session's
    lock. Reading a dirasset with no open access makes an empty one. An empty access is never
    logged.
    """

    def __init__(self, session: WatchdogSession) -> None:
        super().__init__()
        self.session = session

    def __missing__(self, asset: str) -> Access:
        with self.session.lock:
            access = Access(asset=asset)
            return self.data.setdefault(asset, access)

    def count(
            self,
            asset: str,
            op: str,
            at: float,
            seen: float,
    ) -> None:
        # ai: review docstring
        """
        Count one event of a dirasset.

        An event more than `idle_gap` seconds after the last event of the access closes the access
        and opens the next one.

        Args:
            asset:
                ID of the dirasset.
            op:
                The event type, one of `OPS`.
            at:
                Wall-clock time of the event, in epoch seconds.
            seen:
                Monotonic time of the event, in seconds. The idle gap is measured from it.
        """
        session = self.session
        with session.lock:
            access = self[asset]
            if (
                access.seen is not None
                and seen - access.seen > session.idle_gap
            ):
                self.close(asset)
                access = self[asset]
            if access.seen is None:
                # the consumer's next deadline depends on this access
                session.wake()
            access.add(op, at, seen)

    def close(
            self,
            asset: str | None = None,
            before: float | None = None,
    ) -> None:
        # ai: review docstring
        """
        Queue open accesses, for the loop to log each once.

        With no argument, every access is selected. A selected empty access is dropped.

        Args:
            asset:
                ID of the one dirasset whose access is selected. `before` is then ignored.
            before:
                Selects the accesses last seen at or before this monotonic time.
        """
        session = self.session
        with session.lock:
            if asset is not None:
                identifiers = [asset]
            else:
                identifiers = [
                    identifier
                    for identifier, access in self.data.items()
                    if before is None
                    or (
                        access.seen is not None
                        and access.seen <= before
                    )
                ]
            for identifier in identifiers:
                access = self.data.pop(identifier, None)
                if (
                    access is not None
                    and access.seen is not None
                ):
                    session.put(access)

    @property
    def open(self) -> int:
        # ai: review docstring
        """
        The number of open accesses.

        The empty accesses that reads make are not counted.
        """
        with self.session.lock:
            return sum(
                1
                for access in self.data.values()
                if access.seen is not None
            )

    def deadline(self) -> float | None:
        # ai: review docstring
        """
        Return the monotonic time the quietest open access goes idle, or None if none is open.
        """
        session = self.session
        with session.lock:
            seen = [
                access.seen
                for access in self.data.values()
                if access.seen is not None
            ]
        if not seen:
            return None
        return min(seen) + session.idle_gap

    def close_within(self, path: str) -> None:
        # ai: review docstring
        """Close every dirasset access at or below a path being deleted or moved."""
        below = path + os.sep
        for root, (asset, _) in self.session.roots.items():
            if (
                root == path
                or root.startswith(below)
            ):
                self.close(asset)

    def drop(self) -> None:
        """Forget every access, open or queued, without logging it."""
        session = self.session
        with session.lock:
            self.data.clear()
            kept = [
                item
                for item in session.queue
                if not isinstance(item, Access)
            ]
            session.queue.clear()
            session.queue.extend(kept)


class Watches(UserDict[Path, bool]):
    # ai: review docstring
    """
    The directories the session watches, each mapped to whether its watch is recursive.

    Setting a directory schedules its watch. Deleting it unschedules the watch.
    """

    def __init__(self, session: WatchdogSession) -> None:
        super().__init__()
        self.session = session
        self.handles: dict[Path, ObservedWatch] = {}

    def __setitem__(
            self,
            directory: Path,
            recursive: bool,
    ) -> None:
        if self.data.get(directory) == recursive:
            return
        if directory in self.data:
            del self[directory]
        session = self.session
        handle = session.observer.schedule(
            session.handler,
            str(directory),
            recursive=recursive,
            event_filter=EVENT_FILTER,
        )
        self.handles[directory] = handle
        self.data[directory] = recursive

    def __delitem__(self, directory: Path) -> None:
        handle = self.handles.pop(directory)
        del self.data[directory]
        # the emitter stopped itself if its directory was deleted
        with suppress(KeyError):
            self.session.observer.unschedule(handle)

    def match(self, desired: Mapping[Path, bool]) -> None:
        # ai: review docstring
        """
        Make the watches the ones `desired` names.

        A watch that `desired` no longer names, or names with a different recursion, is removed. A
        watch that cannot be placed, such as one on a directory that just vanished, is skipped with
        a warning.
        """
        for path, recursive in tuple(self.items()):
            if desired.get(path) != recursive:
                del self[path]
        for path, recursive in desired.items():
            if path in self:
                continue
            try:
                self[path] = recursive
            except OSError as error:
                warnings.warn(f"{path} is not watched: {error}{LIMITS.get(error.errno, '')}")


class Handler(FileSystemEventHandler):
    # ai: review docstring
    """
    The handler of watchdog's events, run on the observer thread.

    It queues each event for the loop, counts it into a dirasset's access, or drops it. It never
    touches the Trail.
    """

    def __init__(self, session: WatchdogSession) -> None:
        self.session = session

    def on_any_event(self, event: FileSystemEvent) -> None:
        # ai: review docstring
        """
        Handle one event.

        An exception is queued for the loop. The loop raises it as a warning.
        """
        # one exception would kill watchdog's only dispatcher thread, which serves every watch
        try:
            self.handle(event)
        except Exception as error:  # noqa: BLE001
            self.session.put(error)

    def handle(self, event: FileSystemEvent) -> None:
        # ai: review docstring
        """
        Queue the event with its arrival time, unless it is counted into a dirasset's access.

        A deleted or moved directory first closes the accesses of the dirassets at or below it.

        These events are dropped:

        - The synthetic move that watchdog reports for each file below a renamed folder. The
          folder's own move repaths them.
        - An event below an ignored directory that no watched directory sits at or below. A move is
          dropped only if this holds for both of its paths.
        """
        session = self.session
        seen = time.monotonic()
        session.last = seen
        if (
            event.is_synthetic
            and event.event_type == 'moved'
        ):
            return
        # watchdog types its paths as bytes | str. Every watch is scheduled with a str path, so
        # fsdecode returns each path unchanged
        source = os.fsdecode(event.src_path)
        destination = os.fsdecode(event.dest_path)
        if (
            self.is_ignored_directory(source, event.is_directory)
            and (
                not destination
                or self.is_ignored_directory(destination, event.is_directory)
            )
        ):
            return
        if (
            event.is_directory
            and event.event_type in ('deleted', 'moved')
            and session.enclosing(source) is None
        ):
            # queued ahead of the event that ends it, however far behind the loop is
            session.accesses.close_within(source)
        at = time.time()
        if self.count(event, source, destination, at, seen):
            return
        arrival = Arrival(at=at, event=event)
        session.put(arrival)

    def count(
            self,
            event: FileSystemEvent,
            source: str,
            destination: str,
            at: float,
            seen: float,
    ) -> bool:
        # ai: review docstring
        """
        Count an event inside a dirasset into its access.

        - A file whose name matches the dirasset's children counts as its own event type, if that
          type is in `OPS`.
        - A rename onto a child name counts as `modified`. This is how temporary files land. A
          rename from outside every dirasset is also queued, since it may move a tracked asset.
        - A rename between two child names of one dirasset counts as `moved`.
        - A rename away from a child name counts as `deleted`.
        - A folder moved counts once as `moved`. It is also queued if one end is outside every
          dirasset.
        - A folder that was modified lost events. It is queued, so the session warns about it. Any
          other folder event inside is dropped, since the file events say the same.
        - A file that is not a child is queued like any other.

        Args:
            event:
                The watchdog event.
            source:
                Its source path.
            destination:
                Its destination path, or an empty string.
            at:
                Wall-clock time it arrived, in epoch seconds.
            seen:
                Monotonic time it arrived, in seconds.

        Returns:
            True if nothing of the event is left to queue.
        """
        session = self.session
        # read once, since the loop may publish new roots meanwhile
        roots = session.roots
        if not roots:
            return False
        source_root = enclosing(source, roots)
        destination_root = None
        if destination:
            destination_root = enclosing(destination, roots)
        if (
            source_root is None
            and destination_root is None
        ):
            return False
        accesses = session.accesses
        if event.event_type != 'moved':
            if event.is_directory:
                is_counted = event.event_type != 'modified'
                return is_counted
            if not self.is_child(roots[source_root], source):
                return False
            # an access closes after it goes quiet, so a dirasset has no use for closes. An open
            # that no program made is not counted either
            if (
                event.event_type in OPS
                and not (
                    event.event_type == 'opened'
                    and event.is_synthetic
                )
            ):
                accesses.count(roots[source_root][0], event.event_type, at, seen)
            return True
        if event.is_directory:
            for root in dict.fromkeys((source_root, destination_root)):
                if root is not None:
                    accesses.count(roots[root][0], 'moved', at, seen)
            # an end outside every dirasset is an ordinary folder
            return (
                source_root is not None
                and destination_root is not None
            )
        is_source_child = (
            source_root is not None
            and self.is_child(roots[source_root], source)
        )
        is_destination_child = (
            destination_root is not None
            and self.is_child(roots[destination_root], destination)
        )
        if (
            is_source_child
            and is_destination_child
            and source_root == destination_root
        ):
            accesses.count(roots[source_root][0], 'moved', at, seen)
            return True
        if is_source_child:
            accesses.count(roots[source_root][0], 'deleted', at, seen)
        if is_destination_child:
            accesses.count(roots[destination_root][0], 'modified', at, seen)
        # a file moved from outside every dirasset may be a tracked asset that has to follow
        return (
            source_root is not None
            and is_destination_child
        )

    @staticmethod
    def is_child(
            root: tuple[str, re.Pattern[str]],
            path: str,
    ) -> bool:
        # ai: review docstring
        """
        Whether a path's name matches the children of a dirasset.

        Args:
            root:
                The id of the dirasset and the pattern of its children.
            path:
                The path to check. Only its name is matched.
        """
        _, children = root
        name = os.path.basename(path)
        return children.fullmatch(name) is not None

    def is_ignored_directory(
            self,
            path: str,
            is_directory: bool,
    ) -> bool:
        # ai: review docstring
        """
        Whether the path's directory is ignored by the published `.offtrail` rules.

        For a file, this is its parent directory. Watched paths and their parents are kept. Events
        inside directory assets are kept for their accesses.
        """
        session = self.session
        decide = session.ignore_rule
        if decide is None:
            return False
        if session.enclosing(path) is not None:
            return False
        directory = Path(path)
        if not is_directory:
            directory = directory.parent
        rule = decide(directory, True)
        if (
            rule is None
            or rule.startswith('!')
        ):
            return False
        out = not any(
            watched.is_relative_to(directory)
            for watched in session.protected
        )
        return out


class WatchdogSession(Session):
    # ai: review docstring
    """
    The watching of one Watchdog.

    Each run, from `start` to `stop`, gets new state:

    - An observer and its watches.
    - The queue the observer thread fills.
    - The consumer task that empties the queue on the loop.

    `prepare` sets that state, and none of it exists before. The consumer applies what the run
    delivers to the Trail. Only `Handler` runs on the observer thread. It never touches the Trail.

    `is_active` says whether the run's consumer is alive.

    The `async with` context is optional. `start` already runs when an asset is tracked under a
    running asyncio loop. Use the context to drain the queue at a known point, not whenever the
    consumer happens to run. Stage changes after they appear in the log or after leaving the
    context.
    """

    _parent: Watchdog
    # seconds the consumer lets a burst of events grow before it consumes them
    debounce = 0.1
    # seconds without an event after which an access to a dirasset closes and is logged
    idle_gap = 30.0
    # seconds stop() waits after the last event, since watchdog holds a move out of a watch for
    # half a second to pair it
    settle = 0.55
    # seconds a file's session waits after a close, so an indexer's read folds into the write
    fold_settle = 1.0
    # seconds without an event after which a file's session ends without a close, as on platforms
    # that report no closes, or while a writer holds the file open
    fold_quiet = 10.0

    # the state of a run, set by prepare()
    loop: asyncio.AbstractEventLoop
    # guards the queue, the accesses and is_wake_pending, and nothing slow
    lock: threading.RLock
    queue: deque[object]
    is_wake_pending: bool
    # set by stop(), after which nothing may start a new run until it ends
    is_closing: bool
    woken: asyncio.Event
    handler: Handler
    observer: BaseObserver
    watches: Watches
    # monotonic seconds of the last event the observer thread received
    last: float
    # the watched paths and the ignore rules, published by the loop
    protected: frozenset[Path]
    ignore_rule: Callable[[Path, bool], str | None] | None
    # the root of each dirasset, with its id and its children, published by the loop
    roots: dict[str, tuple[str, re.Pattern[str]]]
    accesses: Accesses
    # the open session of each file path, kept by the consumer on the loop
    folds: dict[str, _Fold]
    # the last size and mtime recorded for each file asset, by id
    stats: dict[str, tuple[int | None, float | None]]
    consumer: asyncio.Task[None] | None
    # registered with atexit while the run is open
    hook: Callable[[], None] | None

    @property
    def is_active(self) -> bool:
        # ai: review docstring
        """Whether a consumer task is alive to drain the queue."""
        if not self:
            return False
        consumer = self.consumer
        out = (
                consumer is not None
                and not consumer.done()
        )
        return out

    def prepare(self, loop: asyncio.AbstractEventLoop) -> None:
        # ai: review docstring
        """
        Set the state of a new run on `loop`.

        No thread or task is started. `open` starts them.
        """
        self.loop = loop
        self.lock = threading.RLock()
        self.queue = deque()
        self.is_wake_pending = False
        self.is_closing = False
        self.woken = asyncio.Event()
        self.handler = Handler(self)
        self.observer = observer_for(self)
        self.watches = Watches(self)
        self.last = 0.0
        self.protected = frozenset()
        self.ignore_rule = None
        self.roots = {}
        self.accesses = Accesses(self)
        self.folds = {}
        self.stats = {}
        self.consumer = None
        self.pid = os.getpid()
        self.hook = None
        self.is_started = True

    def open(self) -> None:
        """Start the consumer task and the observer thread of a prepared run."""
        # an interpreter that exits without stop() still logs the accesses the run holds
        reference = weakref.ref(self)
        self.hook = partial(_exit, reference)
        atexit.register(self.hook)
        coroutine = self.run()
        self.consumer = self.loop.create_task(coroutine, name='watchdog-consumer')
        # started before the first watch, so a directory that vanished fails only its own
        self.observer.start()

    def start(self) -> bool:
        # ai: review docstring
        """
        Start a run on the running loop, and place the watches `desired` names.

        Under a running loop, as in a notebook cell, a Trail begins watching when an asset is
        tracked.

        - An active session is left as it is.
        - Nothing is started while the session is closing, if no asyncio loop is running, or if
          another process holds the Trail's lock. Without a loop, nothing is watched until the
          session is started on one.
        - A run whose consumer has ended is closed first.

        Returns:
            Whether the session is active afterward.

        Raises:
            Exception:
                The consumer of the previous run ended with it. The next call starts a new run.
        """
        if self:
            if self.is_closing:
                return False
            if self.is_active:
                return True
            consumer = self.consumer
            self.close()
            if (
                    consumer is not None
                    and not consumer.cancelled()
            ):
                failure = consumer.exception()
                if failure is not None:
                    raise failure
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return False
        if not self._trail.lock.acquire(self):
            return False
        try:
            self.prepare(loop)
            self.open()
            self.place_watches()
        except BaseException:
            self.close()
            self._trail.lock.release(self)
            raise
        return True

    def reconcile(self) -> None:
        # ai: review docstring
        """
        Make the watches the ones `desired` names.

        An active session places them now. An inactive one is started if there is something to
        watch, and starting places them. Nothing is done while the session is closing.
        """
        if (
                self
                and self.is_closing
        ):
            return
        if self.is_active:
            self.place_watches()
            return
        if self._parent.desired():
            self.start()

    def place_watches(self) -> None:
        # ai: review docstring
        """Publish what the handler reads, then match the watches to `desired`."""
        self.publish()
        desired = self._parent.desired()
        self.watches.match(desired)

    def publish(self) -> None:
        # ai: review docstring
        """
        Set what the handler reads on the observer thread.

        - `roots` maps the root of each dirasset to its id and its children.
        - `protected` holds the watched directories and parents of tracked assets.
        - `ignore_rule` decides ignored directories from the `.offtrail` rules and the Dir paths.

        Each value is replaced whole, never changed in place. The observer is also told the paths of
        the Dirs and assets.
        """
        self.roots = {
            str(asset.path): (asset.id, re.compile(asset.children, re.IGNORECASE))
            for asset in self._trail.assets
            if isinstance(asset, DirAsset)
        }
        self.protected = frozenset(self._parent.wanted())
        offtrail = self._trail.offtrail
        self.ignore_rule = partial(
            offtrail_decision,
            rules=tuple(offtrail),
            project=offtrail.project,
            roots=frozenset(self._trail.dirs.path2entry),
        )
        paths = (
            entry.path
            for entry in self._trail.entries
        )
        pin(self.observer, paths)

    async def stop(self) -> None:
        # ai: review docstring
        """
        Stop the run and log what it holds.

        It waits until the last changes have arrived and watchdog has delivered what it read, stops
        the observer, then lets the consumer drain the queue. A run that is not active, or that runs
        on another loop, is closed without waiting.
        """
        if not self:
            return
        consumer = self.consumer
        if (
                consumer is None
                or consumer.done()
                or self.loop is not asyncio.get_running_loop()
        ):
            self.close()
            return
        self.is_closing = True
        # a change made just before the call may still be on its way
        await catch_up(self.observer, self._trail.dir)
        # bounded, since a steady stream of events would otherwise hold it open
        deadline = time.monotonic() + self.settle + 1
        while True:
            now = time.monotonic()
            remaining = min(
                self.last + self.settle - now,
                deadline - now,
            )
            if remaining <= 0:
                break
            await asyncio.sleep(remaining)
        observer = self.observer
        deadline = time.monotonic() + 1
        # what the observer already read is dispatched to the handler before it stops
        while (
                observer.is_alive()
                and is_behind(observer)
                and time.monotonic() < deadline
        ):
            await asyncio.sleep(0.01)
        await asyncio.to_thread(self.halt)
        self.accesses.close()
        self.put(STOP)
        try:
            await consumer
        finally:
            self.close()

    def close(self) -> None:
        # ai: review docstring
        """
        End the run, whether or not its loop still runs.

        The threads are halted and the consumer is cancelled. `record_open` then logs what the run
        still holds. A run whose consumer has ended keeps counting until it is halted. Nothing is
        done if no run has started in this process.
        """
        if not self:
            return
        if self.hook is not None:
            atexit.unregister(self.hook)
        self.halt()
        consumer = self.consumer
        if (
                consumer is not None
                and not consumer.done()
        ):
            # the loop the consumer runs on may have closed
            with suppress(RuntimeError):
                consumer.cancel()
        try:
            self.record_open()
        finally:
            self.is_started = False
            self._trail.lock.release(self)

    async def run(self) -> None:
        # ai: review docstring
        """
        Consume what the run queues until STOP, and close accesses that have gone quiet.

        Each wakeup carries a burst of events. The debounce lets the burst grow before it is
        consumed. Accesses still open when the task ends early are logged on the way out. A run
        cancelled by its loop is closed. This ends its threads and releases the Trail's lock.
        """
        accesses = self.accesses
        woken = self.woken
        try:
            while True:
                timeouts = []
                deadline = accesses.deadline()
                if deadline is not None:
                    timeouts.append(deadline - time.monotonic())
                now = time.time()
                timeouts.extend(
                    fold.deadline(self.fold_settle, self.fold_quiet) - now
                    for fold in self.folds.values()
                )
                timeout = None
                if timeouts:
                    timeout = max(0.0, min(timeouts))
                with suppress(TimeoutError):
                    await asyncio.wait_for(woken.wait(), timeout)
                woken.clear()
                # stop() queues everything watchdog read before STOP, so there is no burst to
                # wait for
                if (
                        self.debounce
                        and not self.is_closing
                ):
                    await asyncio.sleep(self.debounce)
                accesses.close(before=time.monotonic() - self.idle_gap)
                # a failure in one burst is reported, and the next burst is still consumed
                try:
                    is_stopped = self.consume()
                except Exception as error:  # noqa: BLE001
                    warnings.warn(f"the watchdog consumer failed: {error!r}", stacklevel=2)
                    continue
                if is_stopped:
                    return
        except asyncio.CancelledError:
            # asyncio.run cancels the consumer of a script that never stops. A consumer
            # cancelled after a later run started leaves that run alone
            if self.consumer is asyncio.current_task():
                self.close()
            raise
        finally:
            if self.consumer is asyncio.current_task():
                self.record_open()

    def consume(self) -> bool:
        # ai: review docstring
        """
        Apply what the run queued, one item at a time.

        A closed access is logged. An arrival is applied to the Trail. An exception from the
        observer thread is raised as a warning. An event about a watched directory that arrives
        twice in one call is applied once.

        Items are taken one at a time. A `flush` reached from here then still finds every access
        queued after the current item.

        Returns:
            True at STOP. False once the queue is empty.
        """
        trail = self._trail
        moved = False
        # a watched directory is reported by its own watch and by its parent's, so the same
        # event about it can arrive twice
        seen: set[tuple[str, str, str]] = set()
        stopped = False
        while True:
            item = self.pop()
            if item is None:
                break
            if item is STOP:
                stopped = True
                break
            if isinstance(item, Access):
                self.record(item)
                continue
            if isinstance(item, Exception):
                warnings.warn(f"the watchdog handler failed: {item!r}", stacklevel=2)
                continue
            event = self.arrival2event(item)
            if event.is_directory:
                key = (event.event_type, event.src_path, event.dest_path)
                if key not in seen:
                    seen.add(key)
                    self.apply_directory(event)
                continue
            if self._fold(event, item.at):
                continue
            entry = event.apply(trail)
            if entry is not None:
                moved |= event.event_type == "moved"
                continue
            # a file appearing that is not tracked is tracked if .ontrail takes it
            if event.event_type in ("created", "moved"):
                # the file may already be gone by the time the event is applied
                with suppress(FileNotFoundError):
                    trail.assets.scan(event.dest_path or event.src_path)
        # a file moved into a directory not yet watched needs that directory watched
        if moved:
            self.reconcile()
        self._end_folds(time.time())
        return stopped

    def _fold(
            self,
            event: WatchdogEvent,
            at: float,
    ) -> bool:
        # ai: review docstring
        """
        Fold a file event into its path's session.

        - A move or a deletion ends the sessions of its paths first. They are then logged before it.
        - A rename from an untracked path onto a tracked file is folded as a replacement of the
          file. The file did not move. Its content was replaced.
        - A creation, open, write or close of an untracked shapefile part is folded into the session
          of its `.shp`. So is a rename of such a part into place. See `_shapefile`.
        - Any other event on a tracked file is folded, as is a creation. The session of a new file
          decides whether `.ontrail` takes it when it ends.
        - A creation of Trail metadata, or of a path in `trail.entries.untracked`, is dropped.
        - Any other event on an untracked file that no session holds is dropped.

        Returns:
            True if nothing of the event is left to apply.
        """
        trail = self._trail
        event_type = event.event_type
        source = Path(event.src_path).resolve()
        if event_type in ('moved', 'deleted'):
            self.end_fold(str(source))
            if (
                event_type != 'moved'
                or not event.dest_path
            ):
                return False
            destination = Path(event.dest_path).resolve()
            self.end_fold(str(destination))
            replaced = trail.assets.get(destination)
            if (
                trail.assets.get(source) is None
                and replaced is not None
                and not replaced.is_directory
            ):
                self._add_fold(str(destination), 'replaced', at)
                return True
            # a part renamed into place rewrites its shapefile
            shapefile = self._shapefile(destination)
            if (
                trail.assets.get(source) is None
                and shapefile is not None
            ):
                self._add_fold(str(shapefile), 'replaced', at)
                return True
            return False
        if event_type not in FOLDED:
            return False
        # a part's events belong to the session of its .shp
        shapefile = self._shapefile(source)
        if shapefile is not None:
            if event_type == 'created':
                event_type = 'modified'
            self._add_fold(str(shapefile), event_type, at)
            return True
        path = str(source)
        if path not in self.folds:
            if (
                source in trail.entries.untracked
                or trail.entries.is_metadata(source)
            ):
                return True
            asset = trail.assets.get(source)
            if (
                asset is None
                and event_type != 'created'
            ):
                return True
            if (
                asset is not None
                and asset.is_directory
            ):
                return False
        self._add_fold(path, event_type, at)
        return True

    def _shapefile(self, path: Path) -> Path | None:
        # ai: review docstring
        """
        Return the `.shp` whose session an untracked shapefile part belongs to, or None.

        The `.shp` is a tracked one, or one whose session is open, as while a new shapefile is
        written. Any other path gets None.
        """
        if (
            self._trail.assets.get(path) is not None
            or path.suffix.lower() not in SHAPEFILE_PARTS
        ):
            return None
        # the part's stem matches its .shp in any case
        shp = path.with_suffix('.shp')
        upper = path.with_suffix('.SHP')
        if (
            not shp.exists()
            and upper.exists()
        ):
            shp = upper
        if (
            self._trail.assets.get(shp) is not None
            or str(shp) in self.folds
        ):
            return shp
        return None

    def _add_fold(
            self,
            path: str,
            event_type: str,
            at: float,
    ) -> None:
        # ai: review docstring
        """
        Fold one event into the path's session.

        An event past the session's deadline ends that session first and starts a new one.
        """
        fold = self.folds.get(path)
        if (
            fold is not None
            and at > fold.deadline(self.fold_settle, self.fold_quiet)
        ):
            self.end_fold(path)
            fold = None
        if fold is None:
            fold = _Fold(path=path, started=at, ended=at, last=at)
            self.folds[path] = fold
        fold.add(event_type, at)

    def _end_folds(self, now: float | None = None) -> None:
        # ai: review docstring
        """
        End the file sessions whose deadline has passed at `now`, or all if `now` is None.
        """
        due = [
            path
            for path, fold in self.folds.items()
            if now is None
            or fold.deadline(self.fold_settle, self.fold_quiet) <= now
        ]
        for path in due:
            self.end_fold(path)

    def end_fold(self, path: str) -> FileAccessEvent | None:
        # ai: review docstring
        """
        End the session of a path and log it as one `FileAccessEvent`.

        A created file that is not tracked is scanned first. `.ontrail` then decides on the finished
        file, and its registration comes before the session in the log. A session that an observer
        claims is not logged here.

        Returns:
            The event, also if an observer claimed it. None if the path has no session, or its file
            is not tracked or is a directory asset.
        """
        fold = self.folds.pop(path, None)
        if fold is None:
            return None
        trail = self._trail
        source = Path(path)
        asset = trail.assets.get(source)
        if asset is None:
            if not fold.is_created:
                return None
            with suppress(FileNotFoundError):
                trail.assets.scan(source)
            asset = trail.assets.get(source)
            if asset is None:
                return None
        if asset.is_directory:
            return None
        try:
            metadata = source.stat()
            st_size = metadata.st_size
            st_mtime = metadata.st_mtime
        except OSError:
            st_size = None
            st_mtime = None
        is_changed = (st_size, st_mtime) != self._last_stat(asset)
        event = FileAccessEvent(
            src_path=path,
            event_type=fold.event_type(is_changed),
            timestamp=datetime.fromtimestamp(fold.ended, UTC),
            started=datetime.fromtimestamp(fold.started, UTC),
            st_size=st_size,
            st_mtime=st_mtime,
        )
        event.entry = asset
        self.stats[asset.id] = (st_size, st_mtime)
        for observer in self._parent.observers:
            if observer(event):
                return event
        event.apply(trail)
        return event

    def _last_stat(self, asset: Asset) -> tuple[int | None, float | None] | None:
        # ai: review docstring
        """Return the size and mtime last recorded for a file asset, or None."""
        stat = self.stats.get(asset.id)
        if stat is not None:
            return stat
        events = self._trail.events
        for key in reversed(events.ids):
            event = events.data[key]
            if (
                event.entry is not asset
                or getattr(event, 'st_size', None) is None
            ):
                continue
            out = (event.st_size, event.st_mtime)
            return out
        return None

    def record(self, access: Access) -> DirectoryAccessEvent | None:
        # ai: review docstring
        """
        Log a closed access as one `DirectoryAccessEvent`.

        Returns:
            The event, or None if the dirasset is no longer tracked. The access is then dropped.
        """
        trail = self._trail
        asset = trail.assets.id2entry.get(access.asset)
        if not isinstance(asset, DirAsset):
            return None
        event = access.to_event(asset)
        event.apply(trail)
        return event

    def flush(self, asset: Asset) -> None:
        # ai: review docstring
        """
        Log what the run holds for an asset ahead of its deletion, move or untrack.

        For a dirasset, these are the accesses that are open or still queued. Nothing is done if the
        session is not started.
        """
        if not self:
            return
        self.end_fold(str(asset.path))
        for access in self.take(asset.id):
            self.record(access)

    def record_open(self) -> None:
        # ai: review docstring
        """
        Log every file session and access the run still holds.

        The file sessions are logged first, one at a time. The accesses, open or queued, are then
        logged with one write. Nothing else the run holds is consumed.
        """
        trail = self._trail
        self._end_folds()
        events = []
        for access in self.take():
            asset = trail.assets.id2entry.get(access.asset)
            if isinstance(asset, DirAsset):
                events.append(access.to_event(asset))
        if events:
            trail.events.extend(events)

    @staticmethod
    def arrival2event(arrival: Arrival) -> WatchdogEvent:
        # ai: review docstring
        """Return the record of a watchdog event, stamped with the time it arrived."""
        event = arrival.event
        return WatchdogEvent(
            src_path=os.fsdecode(event.src_path),
            dest_path=os.fsdecode(event.dest_path),
            event_type=event.event_type,
            is_directory=event.is_directory,
            is_synthetic=event.is_synthetic,
            timestamp=datetime.fromtimestamp(arrival.at, UTC),
        )

    def apply_directory(self, event: WatchdogEvent) -> None:
        # ai: review docstring
        """
        Apply a directory event.

        The event is logged only if the directory is a Dir or a directory asset.

        - A created directory that is a tracked dirasset moved from another watch is applied as that
          move. The dirasset's access at the old path is logged first.
        - A modified directory is one whose events were lost. It is scanned for new files, unless
          it is inside a dirasset. Nothing is logged.
        - The watches are reconciled afterward. A watched directory may have come or gone.
        - A creation or a move then scans the new path.
        - A move also repaths the assets that were under the old path.

        The handler closed the accesses that a deletion or a move ends when it saw the event. They
        are logged before the event. An access opened after the event is left open.
        """
        trail = self._trail
        source = Path(event.src_path).resolve()
        if event.event_type == "modified":
            message = f"{source} changed faster than Trail could read. Changes were lost"
            warnings.warn(message, stacklevel=2)
            if self.enclosing(str(source)) is None:
                with suppress(FileNotFoundError, NotADirectoryError):
                    trail.assets.scan(source)
            return
        if event.event_type == "created":
            returned = self.returned(source)
            if returned is not None:
                self.flush(returned)
                event = WatchdogEvent(
                    src_path=str(returned.path),
                    dest_path=str(source),
                    event_type="moved",
                    is_directory=True,
                    is_synthetic=True,
                    timestamp=event.timestamp,
                )
                source = returned.path
        event.apply(trail)
        if event.event_type == "deleted":
            self.reconcile()
            return
        if (
                event.event_type == "moved"
                and event.dest_path
        ):
            destination = Path(event.dest_path).resolve()
            if not trail.entries.is_metadata(source):
                trail._moved(source, destination)
        elif event.event_type == "created":
            destination = source
        else:
            return
        self.reconcile()
        if trail.entries.is_metadata(destination):
            return
        # files written before the watch was placed never produce an event, so they are scanned
        with suppress(FileNotFoundError, NotADirectoryError):
            trail.assets.scan(destination)

    def returned(self, path: Path) -> DirAsset | None:
        # ai: review docstring
        """
        Return the tracked dirasset that moved to `path` from another watch, or None.

        watchdog reports such a move as a creation here and, half a second later, a deletion there.
        The dirasset is matched by its root's inode.
        """
        trail = self._trail
        if path in trail.assets:
            return None
        try:
            metadata = path.stat()
        except OSError:
            return None
        inode = (metadata.st_dev, metadata.st_ino)
        for asset in trail.assets:
            if (
                    isinstance(asset, DirAsset)
                    and asset.inode == inode
                    and asset.path != path
            ):
                return asset
        return None

    def put(self, item: object) -> None:
        # ai: review docstring
        """Queue an arrival, closed access, exception or STOP, and wake the consumer."""
        with self.lock:
            self.queue.append(item)
            self.wake()

    def pop(self) -> object | None:
        # ai: review docstring
        """
        Return the oldest queued item, or None if the queue is empty.

        The pending wakeup is cleared only when the queue is found empty. This way no item waits
        without a wakeup.
        """
        with self.lock:
            if self.queue:
                return self.queue.popleft()
            self.is_wake_pending = False
            return None

    def wake(self) -> None:
        """Wake the consumer once per burst. The caller holds the lock."""
        if self.is_wake_pending:
            return
        self.is_wake_pending = True
        # the loop may close while the observer thread still delivers
        with suppress(RuntimeError):
            self.loop.call_soon_threadsafe(self.woken.set)

    def enclosing(self, path: str) -> str | None:
        # ai: review docstring
        """Return the root of the dirasset a path is strictly inside of, or None."""
        return enclosing(path, self.roots)

    def take(self, asset: str | None = None) -> list[Access]:
        # ai: review docstring
        """
        Close open accesses and remove the closed accesses from the queue.

        Args:
            asset:
                ID of the one dirasset whose accesses are taken. None takes those of every dirasset.

        Returns:
            The accesses removed, oldest first.
        """
        with self.lock:
            self.accesses.close(asset)
            taken = [
                item
                for item in self.queue
                if isinstance(item, Access)
                   and (
                           asset is None
                           or item.asset == asset
                   )
            ]
            if taken:
                identities = {
                    id(item)
                    for item in taken
                }
                kept = [
                    item
                    for item in self.queue
                    if id(item) not in identities
                ]
                self.queue.clear()
                self.queue.extend(kept)
        return taken

    def halt(self) -> None:
        # ai: review docstring
        """
        Stop the observer and join its threads.

        It is safe to call twice, and from a loop that has ended.

        Raises:
            RuntimeError:
                The observer thread is still alive after the join.
        """
        self.is_closing = True
        observer = self.observer
        observer.stop()
        if (
                observer.is_alive()
                and observer is not threading.current_thread()
        ):
            observer.join(5)
        if observer.is_alive():
            raise RuntimeError(f"Failed to stop observer {observer}")


def _exit(reference: weakref.ref[WatchdogSession]) -> None:
    # ai: review docstring
    """
    Log what a session still holds when the interpreter exits without `stop()`.

    A forked child logs nothing. It inherits the session but none of its threads.
    """
    session = reference()
    if (
            session is None
            or not session
    ):
        return
    session.record_open()
