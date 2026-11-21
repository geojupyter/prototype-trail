from __future__ import annotations

import asyncio
import json
from bisect import bisect_left
from collections.abc import AsyncIterator, Iterable, Iterator
from contextlib import suppress
from dataclasses import dataclass, field, fields
from datetime import UTC, datetime
from functools import cached_property
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import TYPE_CHECKING, ClassVar, Final, Self
from uuid import uuid4

from trail import fmt
from trail.asset import Asset, DirAsset
from trail.collection import Collection
from trail.details import Detailed
from trail.node import Node
from trail.util import normalize_id

if TYPE_CHECKING:
    from trail.dir import Dir
    from trail.entry import Entry
    from trail.trail import Trail


EVENT_TYPES: Final = frozenset({"created", "modified", "deleted", "moved", "opened"})
# the event types an access counts, in the order a repr lists them
OPS: Final = ("opened", "created", "modified", "moved", "deleted")


class Get:
    # ai: review docstring
    """
    Attribute access that does not raise.

    For an event that has no `path`:

    - `event.path` raises AttributeError.
    - `getattr(event, 'path', None)` returns None, but is verbose and takes a string literal.
    - `event.get.path` returns None, with concise attribute access.
    """
    __slots__ = ("_parent",)

    def __init__(self, parent: Event) -> None:
        self._parent = parent

    def __getattr__(self, name: str) -> object | None:
        # ai: review docstring
        """
        Return the event's attribute, or None if the event has no such field.

        >>> trail: Trail
        >>> trail.events.select[2].get.rule
        '*.csv'
        >>> trail.events.select[2].get.event_type
        """
        return getattr(self._parent, name, None)


@dataclass(kw_only=True, slots=True, repr=False)
class Event(Detailed):
    classes: ClassVar[dict[str, type[Event]]] = {}
    # an event shows on one line, as Name(a=b, ...)
    layout: ClassVar[str] = 'inline'

    entry: Entry | None = field(default=None, init=False, repr=False)
    id: str = field(default_factory=lambda: uuid4().hex, repr=True)
    timestamp: datetime = field(default_factory=lambda: datetime.now(UTC))
    is_accepted: bool = field(default=False, repr=False)

    def __post_init__(self) -> None:
        self.id = normalize_id(self.id)

    def details(self) -> Iterator[tuple[str, object]]:
        # ai: review docstring
        """Yield the fields a repr shows. Every datetime is shown as a clock time."""
        for event_field in fields(self):
            if not event_field.repr:
                continue
            value = getattr(self, event_field.name)
            if isinstance(value, datetime):
                value = fmt.clock(value)
            if value is None or value == "":
                continue
            # the baseline is stored as the stat reported it; the units are put back here
            if event_field.name == "st_size":
                value = fmt.st_size(value)
            elif event_field.name == "st_mtime":
                value = fmt.mtime(value)
            yield event_field.name, value

    @property
    def get(self) -> Self | Get:
        return Get(self)

    def apply(
        self,
        trail: Trail,
        *,
        replay: bool = False,
    ) -> Entry | None:
        # ai: review docstring
        """
        Append the event unless replaying, and return its entry.

        Returns:
            The asset or Dir of the event, or None if it has no entry.
        """
        if not replay:
            trail.events.append(self)
        return self.entry

    def __init_subclass__(cls, **kwargs) -> None:
        # slots=True replaces the class captured by zero-argument super()
        super(Event, cls).__init_subclass__(**kwargs)
        known = cls.classes.get(cls.__name__)
        if known is not None and not (
            known.__module__ == cls.__module__
            and (
                known.__qualname__ == cls.__qualname__
                or (
                    '__slots__' in cls.__dict__
                    and '__dataclass_fields__' in cls.__dict__
                    and cls.__dict__['__dataclass_fields__']
                    is known.__dict__.get('__dataclass_fields__')
                )
            )
        ):
            raise TypeError(f"{cls.__name__} is already an event class in {known.__module__}")
        cls.classes[cls.__name__] = cls

    @classmethod
    def from_record(
            cls,
            /,
            trail: Trail,
            resolved_entry: Entry | None = None,
            **record,
    ) -> Event:
        # ai: review docstring
        """
        Rebuild an event from one record of the log.

        Args:
            trail:
                The Trail the log belongs to.
            resolved_entry:
                The entry the record names. With None, it is looked up among the assets and Dirs by
                the record's entry id.
            **record:
                The fields of the record, as `to_record` writes them.

        Raises:
            ValueError:
                The record's event class is unknown, or `resolved_entry` has another id.
            KeyError:
                No asset or Dir has the record's entry id.
        """
        name = record["cls"]
        if name != cls.__name__:
            event_cls = cls.classes.get(name)
            if event_cls is None:
                raise ValueError(f"Unknown event class: {name!r}")
            out = event_cls.from_record(trail=trail, resolved_entry=resolved_entry, **record)
            return out

        record.pop("cls")
        identifier = record.pop("entry")
        record.pop('entry_type', None)
        record["timestamp"] = datetime.fromisoformat(record["timestamp"])
        deferred = {
            field.name: record.pop(field.name)
            for field in fields(cls)
            if not field.init and field.name in record
        }
        event = cls(**record)
        for name, value in deferred.items():
            setattr(event, name, value)

        if identifier is None:
            return event
        entry_id = normalize_id(identifier)
        if resolved_entry is None:
            resolved_entry = trail.entries[entry_id]
        elif resolved_entry.id != entry_id:
            raise ValueError(f"Entry ID does not match event record: {entry_id}")
        event.entry = resolved_entry

        return event

    def to_record(self) -> dict:
        # ai: review docstring
        """
        Return the event as one record of the log.

        The entry is held by its id, and every datetime in ISO format. The entry's type lets a
        replay rebuild the entry after it was removed.
        """
        out = {}
        for event_field in fields(self):
            name = event_field.name
            if name == "entry":
                continue
            value = getattr(self, name)
            if isinstance(value, datetime):
                value = value.isoformat()
            out[name] = value
        out["cls"] = type(self).__name__
        if self.entry is None:
            out["entry"] = None
        else:
            out["entry"] = self.entry.id
            out['entry_type'] = type(self.entry).__name__
        return out


@dataclass(kw_only=True, slots=True, repr=False)
class AddAssetEvent(Event):
    # ai: review docstring
    """
    A resource being tracked.

    The size and mtime recorded here are the baseline for later comparison with the filesystem.
    They are sampled once and not refreshed on replay. `rule` is the line of `.ontrail` that took
    the resource, or None if it was tracked explicitly.

    >>> trail: Trail
    >>> trail.events.select[2:3]
    Events (1)
        0. AddAssetEvent
            id: f9b785f599e641ad8781eb615898eeef
            ...
    """

    path: str
    rule: str | None = None
    st_size: int | None = field(default=None, init=False)
    st_mtime: float | None = field(default=None, init=False)
    is_directory: bool = field(default=False, init=False, repr=False)
    entry: Asset | None = field(default=None, init=False, repr=False)

    def apply(
        self,
        trail: Trail,
        *,
        replay: bool = False,
    ) -> Asset:
        # ai: review docstring
        """
        Track the asset at `path` and return it.

        Unless this is a replay, its size and mtime are recorded as the baseline. The path leaves
        `trail.entries.untracked`.

        Raises:
            FileNotFoundError:
                The path is not tracked yet and does not exist.
            ValueError:
                The path is Trail metadata, or is not a regular file or directory.
        """
        if replay:
            asset = self.entry
        else:
            asset = trail.assets.get(self.path)
        if asset is None:
            asset = Asset.from_path(self.path, trail=trail)
        self.entry = asset

        asset._register()
        self.is_directory = asset.is_directory
        if not replay:
            self._stat(asset)
        trail.entries.untracked.discard(asset.path)
        return asset

    def _stat(self, asset: Asset) -> None:
        # ai: review docstring
        """
        Record the size and mtime of the asset.

        A directory asset records the totals of its fingerprint. A resource that vanished before it
        was tracked records neither, and tracking does not fail.
        """
        try:
            _, size, mtime = asset.fingerprint
        except OSError:
            return
        self.st_size = size
        self.st_mtime = mtime


@dataclass(kw_only=True, slots=True, repr=False)
class InitTrailEvent(Event):
    # ai: review docstring
    """
    The start of a project.

    It is logged once, when Trail first writes the project's `.trail`, before the first scan. It
    holds the rules the project started with, without comments. It has no entry, and a replay
    changes nothing.

    - `trail_id` is the Trail's id, which `project.json` also holds.
    - `root` is the project directory.
    - `ontrail` and `offtrail` are the lines of `.ontrail` and `.offtrail`.
    """

    trail_id: str
    root: str
    ontrail: list[str] = field(default_factory=list)
    offtrail: list[str] = field(default_factory=list)

    def apply(
        self,
        trail: Trail,
        *,
        replay: bool = False,
    ) -> None:
        # ai: review docstring
        """Log project initialization once. Replaying it has no side effects."""
        if not replay:
            trail.events.append(self)


@dataclass(kw_only=True, slots=True, repr=False)
class RemoveAssetEvent(Event):
    # ai: review docstring
    """
    An asset being untracked.

    Its path is added to `trail.entries.untracked`. `.ontrail` does not take it again.

    >>> trail: Trail
    >>> trail.events.select[-1:]
    Events (1)
        0. RemoveAssetEvent
            id: 730d5f59b035476e85cc1848e9b0f984
            ...
    """

    path: str
    entry: Asset | None = field(default=None, init=False, repr=False)

    def apply(
        self,
        trail: Trail,
        *,
        replay: bool = False,
    ) -> Asset | None:
        # ai: review docstring
        """
        Untrack the asset at `path` and return it.

        Returns:
            The asset, or None if nothing is tracked there.
        """
        if replay:
            asset = self.entry
        else:
            asset = trail.assets.get(self.path)
        if asset is None:
            return None
        self.entry = asset
        asset._unregister()
        trail.entries.untracked.add(asset.path)
        return asset


@dataclass(kw_only=True, slots=True, repr=False)
class AddDirEvent(Event):
    # ai: review docstring
    """
    A directory becoming a Dir, since a rule of `.ontrail` names it.

    `rule` is the first rule that names it. The Dir's root and scopes are not logged, since
    `.ontrail` holds them.

    >>> trail: Trail
    >>> trail.events.select[:1]
    Events (1)
        0. AddDirEvent
            id: 8e6ec01dffaa4fb9871f91f882164169
            ...
    """

    path: str
    rule: str | None = None
    entry: Dir | None = field(default=None, init=False, repr=False)

    def apply(
        self,
        trail: Trail,
        *,
        replay: bool = False,
    ) -> Dir:
        # ai: review docstring
        """
        Hold the Dir in `trail.dirs` and return it.

        The Dir is made before the event, by `Dirs.refresh` or by the replay of the log.

        Raises:
            ValueError:
                The event has no Dir set.
        """
        directory = self.entry
        if directory is None:
            raise ValueError("An AddDirEvent is applied with its Dir already set")
        directory._register()
        return directory


@dataclass(kw_only=True, slots=True, repr=False)
class RemoveDirEvent(Event):
    # ai: review docstring
    """
    A Dir that no rule of `.ontrail` names any more.

    Its ID stays in the log, with its history.

    >>> trail: Trail
    >>> trail.ontrail.remove('raw/')
    ['raw/']
    >>> trail.events.select[-1:]
    Events (1)
        0. RemoveDirEvent
            id: cf4ed22269d046fdb6bdd96dae49580a
            ...
    """

    path: str
    entry: Dir | None = field(default=None, init=False, repr=False)

    def apply(
        self,
        trail: Trail,
        *,
        replay: bool = False,
    ) -> Dir | None:
        # ai: review docstring
        """
        Let go of the Dir at `path` and return it.

        Returns:
            The Dir, or None if there is none.
        """
        if replay:
            directory = self.entry
        else:
            directory = trail.dirs.get(self.path)
        if directory is None:
            return None
        self.entry = directory
        directory._unregister()
        return directory


@dataclass(kw_only=True, slots=True, repr=False)
class WatchdogEvent(Event):
    # ai: review docstring
    """
    A filesystem event on a tracked asset, or on a Dir's own directory.

    Events on other paths are not recorded. The watchdog decides whether such a path should be
    tracked.

    >>> trail: Trail
    >>> trail.events.select[-1:]
    Events (1)
        0. WatchdogEvent
            id: b1bf61c7ad8e418f973329e3201f9ea4
            ...
    """

    src_path: str
    dest_path: str = ""
    event_type: str = ""
    is_directory: bool = field(default=False, repr=False)
    is_synthetic: bool = field(default=False, repr=False)
    entry: Entry | None = field(default=None, init=False, repr=False)

    @property
    def path(self) -> str:
        # ai: review docstring
        """The same as `src_path`. It lets `path` select any event's file."""
        out = self.src_path
        return out

    def apply(
        self,
        trail: Trail,
        *,
        replay: bool = False,
    ) -> Entry | None:
        # ai: review docstring
        """
        Apply the event to the asset or the Dir it is about, log it and return that entry.

        A move repaths an asset. A Dir keeps its path, since its rule in `.ontrail` still names it.
        On replay, the event is not logged again. The move or creation is applied to the asset the
        record names, and nothing is applied to a Dir.

        Returns:
            The entry, or None for an event about anything else.

        Raises:
            ValueError:
                A replayed event has no entry.
        """
        if replay:
            entry = self.entry
            if entry is None:
                raise ValueError("Cannot replay a watchdog event without an entry")
            if isinstance(entry, Asset):
                if self.event_type == "moved" and self.dest_path:
                    entry.move(self.dest_path)
                elif self.event_type == "created":
                    entry._register()
            return entry

        if self.event_type not in EVENT_TYPES:
            return None
        source = Path(self.src_path).expanduser().resolve()
        destination = None
        if self.event_type == "moved" and self.dest_path:
            destination = Path(self.dest_path).expanduser().resolve()
        for path in (source, destination):
            if path is None:
                continue
            if (
                path in trail.entries.untracked
                or trail.entries.is_metadata(path)
            ):
                return None
        entry = self._find(trail, source, destination)
        if entry is None:
            return None
        self.src_path = str(source)
        if destination is not None:
            self.dest_path = str(destination)
        if isinstance(entry, Asset):
            if destination is None:
                if self.event_type == "created":
                    entry._register()
            elif entry.path != destination:
                entry.move(destination)
        self.entry = entry
        trail.events.append(self)
        return entry

    def _find(
        self,
        trail: Trail,
        source: Path,
        destination: Path | None,
    ) -> Entry | None:
        # ai: review docstring
        """
        Return the entry the event is about, or None.

        That is the asset at its source or destination, or the Dir there for a directory event. An
        entry of the wrong kind, such as a file for a directory event, is skipped.
        """
        collections = [trail.assets]
        if self.is_directory:
            collections.append(trail.dirs)
        for collection in collections:
            for path in (source, destination):
                if path is None:
                    continue
                entry = collection.get(path)
                if (
                    entry is not None
                    and entry.is_directory == self.is_directory
                ):
                    return entry
        return None


@dataclass(kw_only=True, slots=True, repr=False)
class DirectoryAccessEvent(WatchdogEvent):
    # ai: review docstring
    """
    One access to a dirasset.

    It covers what happened inside the dirasset from `started` to `timestamp`, the time of its
    last event. It is inferred from many filesystem events and is always synthetic.

    - `count` holds the events of each type that were counted for the dirasset's children. It
      counts the events the watchdog delivered, not the files read or written.
    - `event_type` is `opened` if only opens were counted, and `modified` otherwise.

    >>> trail: Trail
    >>> trail.events.select[-1:]
    Events (1)
        0. DirectoryAccessEvent
            id: 213069170ab24755b733578c438c0a93
            ...
    """

    started: datetime
    is_directory: bool = field(default=True, init=False, repr=False)
    is_synthetic: bool = field(default=True, init=False, repr=False)
    count: dict[str, int] = field(default_factory=dict)
    entry: DirAsset | None = field(default=None, init=False, repr=False)

    def __post_init__(self) -> None:
        WatchdogEvent.__post_init__(self)
        # a replay passes the start as the log holds it
        if isinstance(self.started, str):
            self.started = datetime.fromisoformat(self.started)

    def details(self) -> Iterator[tuple[str, object]]:
        # ai: review docstring
        """
        Yield the fields a repr shows, with the counts on one line and zeros left out.
        """
        for name, value in WatchdogEvent.details(self):
            if name == "count":
                value = ", ".join(
                    f"{op} {value[op]}"
                    for op in OPS
                    if value.get(op)
                )
            yield name, value

    def apply(
        self,
        trail: Trail,
        *,
        replay: bool = False,
    ) -> DirAsset | None:
        # ai: review docstring
        """
        Log the access and return its dirasset.

        An access changes nothing about the dirasset. A replay only returns it.
        """
        if not replay:
            trail.events.append(self)
        return self.entry


@dataclass(kw_only=True, slots=True, repr=False)
class FileAccessEvent(WatchdogEvent):
    # ai: review docstring
    """
    One session of a file, folded into one record.

    A session holds the events from the file's first notification until the writer closed it and
    the file stayed quiet. Without a close, it ends after a longer quiet time. A move, a
    deletion, an untrack or the end of the run ends it at once.

    - `started` is the first event.
    - `timestamp` is the last creation, write, write close or replacement, or `started` if there
      was none. A read that follows does not move it.
    - `st_size` and `st_mtime` are the file's when the session ended, or None if it was gone.

    `event_type` is one of these:

    - `created` if the file was created.
    - `modified` if it was written, or replaced by a rename onto its path.
    - `opened` if it was only read, or opened for writing and left unchanged.

    The number of notifications is not kept, since the kernel merges them.
    """

    started: datetime
    is_synthetic: bool = field(default=True, init=False, repr=False)
    st_size: int | None = None
    st_mtime: float | None = None
    entry: Asset | None = field(default=None, init=False, repr=False)

    def __post_init__(self) -> None:
        # ai: review docstring
        """Restore the start timestamp when replaying a stored file session."""
        WatchdogEvent.__post_init__(self)
        # a replay passes the start as the log holds it
        if isinstance(self.started, str):
            self.started = datetime.fromisoformat(self.started)

    def apply(
        self,
        trail: Trail,
        *,
        replay: bool = False,
    ) -> Asset | None:
        # ai: review docstring
        """
        Log the session and return its asset.

        A created file is registered again, as a created WatchdogEvent registers it. On replay, the
        session is not logged again.

        Raises:
            ValueError:
                A replayed event has no entry.
        """
        if replay:
            return WatchdogEvent.apply(self, trail, replay=True)
        if (
            self.event_type == "created"
            and self.entry is not None
        ):
            self.entry._register()
        trail.events.append(self)
        return self.entry


class JSONL(Node):
    _parent: Events

    def __repr__(self) -> str:
        return fmt.asset(type(self).__name__, self.path)

    @property
    def path(self) -> Path | None:
        trail = self._trail
        # only the trail's own log is kept on disk; a selection out of it stands alone, so that
        # changing one cannot rewrite the log with only what was selected
        if self._parent is not trail.events:
            return None
        if trail.dir:
            return trail.dir / "events.jsonl"
        else:
            return None

    def read(self) -> None:
        # ai: review docstring
        """
        Replay the log file into the Trail.

        Each entry is made from the first record about it, and every record is then applied in
        order.

        Raises:
            ValueError:
                A line is not JSON, names an unknown event class or repeats an event id.
        """
        path = self.path
        trail = self._trail
        if path is None or not path.exists():
            return
        loaded: dict[str, Event] = {}
        seen: dict[str, Entry] = {}
        with path.open(encoding="utf-8") as file:
            for line in file:
                if not line.strip():
                    continue
                record = json.loads(line)
                identifier = record["entry"]
                entry = None
                if identifier is not None:
                    entry_id = normalize_id(identifier)
                    entry = seen.get(entry_id)
                    if entry is None:
                        entry = trail.entries.get(entry_id)
                        if entry is None:
                            entry = self.record2entry(record, entry_id)
                            entry._register()
                        seen[entry_id] = entry
                event = Event.from_record(trail=trail, resolved_entry=entry, **record)
                if event.id in loaded:
                    raise ValueError(f"Duplicate event ID in {path}: {event.id}")
                loaded[event.id] = event

                event.apply(trail, replay=True)
        self._parent.data.clear()
        self._parent.data.update(loaded)
        self._parent.ids[:] = loaded
        self._parent.positions.clear()
        for identifier in loaded:
            self._parent.positions[identifier] = self._parent.sequence
            self._parent.sequence += 1

    def record2entry(
        self,
        record: dict,
        identifier: str,
    ) -> Entry:
        # ai: review docstring
        """
        Return an entry for the first surviving record about its id.

        - A record of a Dir, such as an AddDirEvent or a RemoveDirEvent, makes a Dir.
        - A record about any other directory makes a DirAsset.
        - Any other record makes an Asset.
        """
        from trail.dir import Dir

        trail = self._trail
        # a watchdog record keeps watchdog's name for its path
        if "src_path" in record:
            path = Path(record["src_path"])
        else:
            path = Path(record["path"])
        if (
            record.get('entry_type') == 'Dir'
            or record['cls'] in (AddDirEvent.__name__, RemoveDirEvent.__name__)
        ):
            entry = Dir(path=path, id=identifier)
            entry._parent = trail.dirs
            return entry
        if (
            record.get('entry_type') == 'DirAsset'
            or record.get('is_directory', False)
        ):
            entry = DirAsset(path=path, id=identifier)
        else:
            entry = Asset(path=path, id=identifier)
        entry._parent = trail.assets
        return entry

    def write(self) -> None:
        path = self.path
        if path is None:
            return
        text = "".join(
            json.dumps(event.to_record(), ensure_ascii=False) + "\n"
            for event in self._parent
        )
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary = None
        try:
            with NamedTemporaryFile(
                mode='w',
                encoding='utf-8',
                dir=path.parent,
                delete=False,
            ) as file:
                temporary = Path(file.name)
                file.write(text)
            temporary.replace(path)
        finally:
            if temporary is not None:
                temporary.unlink(missing_ok=True)

    def append(self, events: Iterable[Event]) -> None:
        path = self.path
        if path is None:
            return
        text = "".join(
            json.dumps(event.to_record(), ensure_ascii=False) + "\n"
            for event in events
        )
        if not text:
            return
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a+b") as file:
            if file.tell():
                file.seek(-1, 2)
                if file.read(1) != b"\n":
                    file.write(b"\n")
            file.write(text.encode("utf-8"))


class Watch(Node):
    # ai: review docstring
    """
    A wait for the events the Trail records next, without polling.

    It suspends a consumer until the Trail records something. Each iteration has its own waiter
    and its own cursor into the log. Several consumers can watch at once without consuming each
    other's events.
    """

    _parent: Events

    @cached_property
    def waiters(self) -> dict[asyncio.Event, asyncio.AbstractEventLoop]:
        # ai: review docstring
        """
        The flag of each live iteration, mapped to the loop the iteration runs on.

        The flag is raised when the log is appended to.
        """
        return {}

    def notify(self) -> None:
        # ai: review docstring
        """
        Wake every iteration to drain what was just appended.

        Each flag is set on its own loop, directly from that loop or through `call_soon_threadsafe`
        from any other thread. A closed loop is skipped. Nothing raises.
        """
        try:
            current = asyncio.get_running_loop()
        except RuntimeError:
            current = None
        for waiter, loop in tuple(self.waiters.items()):
            if loop is current:
                waiter.set()
            elif not loop.is_closed():
                # the loop may close between the check and the call
                with suppress(RuntimeError):
                    loop.call_soon_threadsafe(waiter.set)

    def __call__(
        self,
        timeout: float | None = None,
    ) -> AsyncIterator[Event]:
        # ai: review docstring
        """
        Yield each event appended after this call.

        It suspends until the next event arrives and does not poll. The cursor is taken here, not
        when iteration begins. A watcher made before the action that triggers the event cannot miss
        it, however long the loop takes to reach the `async for`. A `for ... else` tells the awaited
        event from the deadline.

        Args:
            timeout:
                Iteration ends this many seconds after it begins. With None, it never ends on its
                own.

        Examples:
            watching = trail.events.watch(timeout=5)
            asset.path.read_bytes()
            async for event in watching:
                if isinstance(event, WatchdogEvent):
                    break
            else:
                raise TimeoutError
        """
        events = self._parent
        position = events.sequence
        if events.ids:
            position = events.positions[events.ids[-1]] + 1
        out = self.iterate(position, timeout)
        return out

    async def iterate(
        self,
        position: int,
        timeout: float | None,
    ) -> AsyncIterator[Event]:
        # ai: review docstring
        """
        Yield each event from sequence number `position`, waiting for new ones.

        After the backlog, it waits for `notify` to set this iteration's waiter.

        - The waiter is held in `waiters` while the iteration runs, and removed when it ends.
        - The waiter is cleared before the backlog is drained. An event appended during a yield sets
          it again. The event is not missed.
        - Sequence numbers increase even when events are removed.

        Args:
            position:
                The sequence number of the first event to yield.
            timeout:
                Iteration ends this many seconds after it starts. With None, it never ends on its
                own.
        """
        events = self._parent
        loop = asyncio.get_running_loop()
        if timeout is None:
            deadline = None
        else:
            deadline = loop.time() + timeout
        waiter = asyncio.Event()
        self.waiters[waiter] = loop
        try:
            while True:
                # cleared before the backlog is drained, so an arrival during a yield is not lost
                waiter.clear()
                index = bisect_left(events.ids, position, key=events.positions.__getitem__)
                while index < len(events.ids):
                    identifier = events.ids[index]
                    event = events.data[identifier]
                    position = events.positions[identifier] + 1
                    yield event
                    index = bisect_left(events.ids, position, key=events.positions.__getitem__)
                if deadline is None:
                    remaining = None
                else:
                    remaining = deadline - loop.time()
                    if remaining <= 0:
                        return
                try:
                    await asyncio.wait_for(waiter.wait(), remaining)
                except TimeoutError:
                    return
        finally:
            self.waiters.pop(waiter, None)

    def __repr__(self) -> str:
        # ai: review docstring
        """
        Show how many iterations are waiting on the log.

        >>> trail: Trail
        >>> trail.events.watch
        Watch
            waiters: 1
        """
        lines = [
            type(self).__name__,
            f"    waiters: {len(self.waiters)!r}",
        ]
        return "\n".join(lines)


class Events(Collection[str, Event]):
    # ai: review docstring
    """
    The events that have occurred in a Trail, in the order they were logged.

    >>> trail: Trail
    >>> trail.events.select[1:3]
    Events (2)
        0. AddDirEvent
            id: 55d70cabf19f44b286114704794b1805
            ...
    """
    _parent: Trail

    def __init__(self, parent: Trail | None = None) -> None:
        super().__init__(parent)
        self.sequence = 0

    @cached_property
    def positions(self) -> dict[str, int]:
        out = {
            identifier: position
            for position, identifier in enumerate(self.ids, start=self.sequence)
        }
        self.sequence += len(self.ids)
        return out

    @property
    def types(self) -> list[type[Event]]:
        # ai: review docstring
        """
        Every registered event class.

        The `events` listing in the console offers their fields as `field=` completions. This reads
        `Event.classes`, not `__subclasses__`. A slots dataclass leaves its class from before the
        slots behind as a second subclass.
        """
        return list(Event.classes.values())

    @cached_property
    def jsonl(self) -> JSONL:
        return JSONL(self)

    @cached_property
    def watch(self) -> Watch:
        # ai: review docstring
        """
        The wait for events yet to be recorded, used in place of polling the collection.
        """
        return Watch(self)

    def extend(self, events: Iterable[Event]) -> None:
        # ai: review docstring
        """
        Record `events` together.

        A burst of them costs the log one write, not one each.

        Raises:
            TypeError:
                An item is not an Event.
        """
        positions = self.positions
        batch: dict[str, Event] = {}
        for event in events:
            if not isinstance(event, Event):
                raise TypeError(f"Expected Event, got {type(event).__name__}")
            batch[event.id] = event
        replacing = any(
            identifier in self.data
            for identifier in batch
        )
        if not replacing:
            self.jsonl.append(batch.values())
        appended = [
            identifier
            for identifier in batch
            if identifier not in self.data
        ]
        self.ids.extend(appended)
        for identifier in appended:
            positions[identifier] = self.sequence
            self.sequence += 1
        self.data.update(batch)
        if replacing:
            self.jsonl.write()
        if appended:
            self.watch.notify()

    def __setitem__(
        self,
        key: str,
        value: Event,
    ) -> None:
        if not isinstance(value, Event):
            raise TypeError(f"Expected Event, got {type(value).__name__}")
        positions = self.positions
        if key in self.data:
            self.data[key] = value
            self.jsonl.write()
        else:
            self.jsonl.append([value])
            self.data[key] = value
            self.ids.append(key)
            positions[key] = self.sequence
            self.sequence += 1
            self.watch.notify()

    def __delitem__(self, key: str) -> None:
        del self.data[key]
        self.ids.remove(key)
        self.positions.pop(key, None)
        self.jsonl.write()

    def moved_from(self, path: Path) -> Asset | None:
        # ai: review docstring
        """
        Return the tracked asset most recently moved away from a path, or None.

        Moves are read from the log, newest first. Only the newest move from the path counts. The
        asset's path already follows any later moves.
        """
        assets = self._parent.assets
        src_path = str(path)
        for identifier in reversed(self.ids):
            event = self.data[identifier]
            if (
                not isinstance(event, WatchdogEvent)
                or event.event_type != "moved"
                or event.src_path != src_path
            ):
                continue
            asset = event.entry
            if (
                isinstance(asset, Asset)
                and assets.id2entry.get(asset.id) is asset
            ):
                return asset
            return None
        return None

    def finalize(
        self,
        accepted: Iterable[str],
        declined: Iterable[str],
    ) -> None:
        accepted = set(accepted)
        declined = set(declined)
        if accepted & declined:
            raise ValueError('An event cannot be both accepted and declined')
        previous = {
            identifier: self.data[identifier].is_accepted
            for identifier in accepted
        }
        for identifier in declined:
            if identifier not in self.data:
                raise KeyError(identifier)
        records = self.data.copy()
        identifiers = self.ids[:]
        for identifier in accepted:
            self.data[identifier].is_accepted = True
        for identifier in declined:
            del self.data[identifier]
        self.ids[:] = [
            identifier
            for identifier in identifiers
            if identifier not in declined
        ]
        try:
            self.jsonl.write()
        except BaseException:
            for identifier, value in previous.items():
                self.data[identifier].is_accepted = value
            self.data.clear()
            self.data.update(records)
            self.ids[:] = identifiers
            raise
        for identifier in declined:
            self.positions.pop(identifier, None)
        self.watch.notify()

    def clear(self) -> None:
        # ai: review docstring
        """
        Empty the log.

        Open dirasset accesses are dropped, not logged. Each Dir named in `.ontrail` is logged again
        with its ID. Calling this on a selection only empties the selection.
        """
        trail = self._trail
        session = trail.watchdog.session
        if (
            self is trail.events
            and session
        ):
            session.accesses.drop()
        super().clear()
        self.positions.clear()
        self.jsonl.write()
        if self is trail.events:
            trail.dirs.relog()
