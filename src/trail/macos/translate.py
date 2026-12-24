from __future__ import annotations

import os
import time
from collections.abc import Iterable, Iterator
from contextlib import suppress
from enum import IntFlag
from functools import reduce
from operator import or_
from typing import NamedTuple

from watchdog.events import (
    DirCreatedEvent,
    DirDeletedEvent,
    DirModifiedEvent,
    DirMovedEvent,
    FileClosedEvent,
    FileCreatedEvent,
    FileDeletedEvent,
    FileModifiedEvent,
    FileMovedEvent,
    FileOpenedEvent,
    FileSystemEvent,
    generate_sub_created_events,
)

from trail.macos.states import Move, State, States, is_on_disk, look


class Flag(IntFlag):
    # ai: review docstring
    """
    What FSEvents says happened to a path, with Apple's values.

    FSEvents repeats the flags it gave for the same item shortly before. On GitHub's Macs, a file
    that was created 15 s ago and is written now is reported as created and modified.
    """

    # events were dropped. Anything in the folder may have changed
    MUST_SCAN = 0x1
    CREATED = 0x100
    REMOVED = 0x200
    # the times of the item were set
    TIMES = 0x400
    # the item was renamed to the path or away from it
    RENAMED = 0x800
    # a program that wrote to the file closed it
    MODIFIED = 0x1000
    IS_DIRECTORY = 0x20000
    # the item was copied from another one and shares its data
    CLONED = 0x400000


class Native(NamedTuple):
    # ai: review docstring
    """
    One event as FSEvents gives it.

    `inode` is the inode number of the item, or None if the event names no item.
    """

    path: str
    inode: int | None
    flags: int


class _Batch:
    # ai: review docstring
    """
    The events FSEvents gives in one call, by path, and what each path holds now.

    - `flags` has the flags of each item named at a path, by inode number.
    - `states` has what each path holds, or None if it is gone. A path that cannot be looked up is
      left out.
    - `arrived` has the path each item is at now, by inode number.
    - `whole` lists the folders that came with everything in them. FSEvents names only the folder.
    """

    def __init__(self, natives: Iterable[Native]) -> None:
        self.flags: dict[str, dict[int | None, int]] = {}
        self.states: dict[str, State | None] = {}
        self.arrived: dict[int, str] = {}
        self.whole: list[str] = []
        for native in natives:
            flags = self.flags.setdefault(native.path, {})
            flags[native.inode] = flags.get(native.inode, 0) | native.flags
        for path in self.flags:
            try:
                state = State.of(path)
            except OSError:
                continue
            self.states[path] = state
            if state is not None:
                self.arrived[state.inode] = path

    def about(
            self,
            path: str,
            state: State,
    ) -> int:
        # ai: review docstring
        """
        Return the flags of an item at a path.

        They are the flags of all items named there if the item is not one of them.
        """
        flags = self.flags[path]
        if state.inode in flags:
            out = flags[state.inode]
        else:
            out = reduce(or_, flags.values())
        return out

    def inner_first(self) -> list[str]:
        # ai: review docstring
        """Return the paths, each before the folders it is in."""
        out = sorted(self.states, key=_depth, reverse=True)
        return out

    def present(self) -> dict[str, State]:
        # ai: review docstring
        """
        Return the state of each path that holds something.

        Outer folders come before inner ones, and files come last. A folder that moved is then known
        before the files that moved with it are looked at.
        """
        files = {}
        folders = {}
        for path, state in self.states.items():
            if state is None:
                continue
            if state.is_directory:
                folders[path] = state
            else:
                files[path] = state
        out = {
            path: folders[path]
            for path in sorted(folders, key=_depth)
        }
        out |= files
        return out


class _Growing(NamedTuple):
    # ai: review docstring
    """
    A new file whose writer has not closed it yet, as it was at the last look.

    `changed` is the monotonic time at which it was last seen to change. `due` is the time of the
    next look.
    """

    state: State
    changed: float
    due: float


class Translator:
    # ai: review docstring
    """
    Turns what FSEvents says about paths into the watchdog events that tell what happened.

    An FSEvents event is a hint. It names a path and lists all that has happened there, in no
    order. The two paths of a rename are two events, and can come in two batches. So each path is
    looked at and compared with its state in `states`:

    - A path that holds the same item was modified if its size or mtime changed.
    - An item moved if it is at a new path and its old path is gone.
    - A path that is gone, and was not deleted, is held for `hold` seconds. If the item does not
      show up elsewhere in that time, it is reported as deleted.
    - A new file that is still being written is looked at every `interval` seconds. FSEvents says
      nothing of it until it is closed.
    - The flags decide what is reported for a path with no state.
    """

    # seconds an item that vanished has to show up elsewhere. watchdog gives a rename on Linux the
    # same time
    hold = 0.5
    # seconds between two looks at a new file that is still being written
    interval = 2.0
    # seconds without a change after which such a file is looked at no longer. A session of the file
    # ends after the same time
    quiet = 10.0

    def __init__(self) -> None:
        self.states = States()
        # the monotonic time at which each path that vanished counts as deleted
        self.held: dict[str, float] = {}
        self.growing: dict[str, _Growing] = {}

    def translate(
            self,
            natives: Iterable[Native],
            is_recursive: bool = True,
    ) -> list[FileSystemEvent]:
        # ai: review docstring
        """
        Return the watchdog events that tell what one batch of FSEvents changed.

        - What left a path is reported before what is at a path now. If a folder was deleted and
          made again, the deletion of its old files is then reported first.
        - If events of a folder were dropped, what is known in it is compared again. A folder that
          is watched recursively is then reported as modified, since new files in it are not known.

        Args:
            natives:
                The events of the batch.
            is_recursive:
                Whether the watch that gave them is recursive.
        """
        # the new spelling of each known path that was renamed to another case
        respelled: dict[str, str] = {}
        with self.states.lock:
            natives = [
                self._spell(native, respelled)
                for native in natives
            ]
        lost = [
            native.path
            for native in natives
            if native.flags & Flag.MUST_SCAN
        ]
        for folder in lost:
            natives.extend(self._recall(folder, is_recursive))
        batch = _Batch(natives)
        out: list[FileSystemEvent] = []
        with self.states.lock:
            for path in batch.inner_first():
                out.extend(self._leave(path, batch))
            for path, state in batch.present().items():
                out.extend(self._compare(path, state, batch))
            for known, path in respelled.items():
                if known in self.states:
                    out.extend(self._move(known, path, batch))
            # a path is held no longer if it holds something again, or if its item was found
            self.held = {
                path: deadline
                for path, deadline in self.held.items()
                if path in self.states
                and batch.states.get(path) is None
            }
        for folder in batch.whole:
            out.extend(generate_sub_created_events(folder))
        # new files next to a project or an asset do not matter to Trail
        if is_recursive:
            for folder in lost:
                out.append(DirModifiedEvent(folder, is_synthetic=True))
        return out

    def expire(self) -> list[FileSystemEvent]:
        # ai: review docstring
        """
        Return the events that are due without FSEvents saying anything.

        - A path that has been held for `hold` seconds is reported as deleted.
        - A new file that changed since the last look is reported as modified.
        """
        now = time.monotonic()
        due = sorted(
            path
            for path, deadline in self.held.items()
            if deadline <= now
        )
        growing = [
            path
            for path, file in self.growing.items()
            if file.due <= now
        ]
        out: list[FileSystemEvent] = []
        with self.states.lock:
            for path in growing:
                out.extend(self._grow(path, now))
            for path in due:
                del self.held[path]
                # a folder sorts before what was in it, which is forgotten with it
                known = self.states.get(path)
                if known is None:
                    continue
                with suppress(OSError):
                    if State.of(path) is None:
                        self.states.forget(path)
                        out.append(_deleted(path, known))
        return out

    def remaining(self) -> float | None:
        # ai: review docstring
        """Return the seconds until `expire` has something to do, or None if it has nothing."""
        deadlines = [
            *self.held.values(),
            *(file.due for file in self.growing.values()),
        ]
        if not deadlines:
            return None
        out = max(0.0, min(deadlines) - time.monotonic())
        return out

    def _spell(
            self,
            native: Native,
            respelled: dict[str, str],
    ) -> Native:
        # ai: review docstring
        """
        Return an event with its path as Trail spells it.

        If the item was renamed and only its spelling changed, the known path is put into
        `respelled` with the new one.
        """
        known = self.states.spelled(native.path)
        if (
            known != native.path
            and native.flags & Flag.RENAMED
            and is_on_disk(native.path)
        ):
            path = os.path.join(os.path.dirname(known), os.path.basename(native.path))
            if path != known:
                respelled[known] = path
        out = native._replace(path=known)
        return out

    def _recall(
            self,
            folder: str,
            is_recursive: bool,
    ) -> Iterator[Native]:
        # ai: review docstring
        """
        Yield an event for each known path in a folder whose events were dropped.

        If one of them holds something else now, its item is looked for in the folder. For a watch
        that is not recursive, this covers only what is directly in the folder. The parent of a
        project can be a home folder, and what is in the project has a watch of its own.
        """
        below = folder.rstrip(os.sep) + os.sep
        with self.states.lock:
            known = {
                path: state
                for path, state in self.states.items()
                if path == folder
                or (
                    path.startswith(below)
                    and (
                        is_recursive
                        or os.path.dirname(path) == folder
                    )
                )
            }
        inodes = set()
        for path, state in known.items():
            yield Native(path=path, inode=state.inode, flags=Flag.MODIFIED)
            holder = look(path)
            if (
                holder is None
                or not holder.is_same_item(state)
            ):
                inodes.add(state.inode)
        if not inodes:
            return
        for parent, folders, files in os.walk(folder):
            for name in (*folders, *files):
                path = os.path.join(parent, name)
                state = look(path)
                if (
                    path not in known
                    and state is not None
                    and state.inode in inodes
                ):
                    yield Native(path=path, inode=state.inode, flags=0)
            if not is_recursive:
                return

    def _leave(
            self,
            path: str,
            batch: _Batch,
    ) -> Iterator[FileSystemEvent]:
        # ai: review docstring
        """
        Report the items that are no longer at a path.

        - A known item is reported as deleted, or its path is held. See `_lose`.
        - A file with no state is reported as deleted. A folder is not, since Trail tracks nothing
          in it.
        - Any other item with no state is given the one its event tells, and its path is held. The
          two paths of its rename then find each other.
        """
        state = batch.states[path]
        known = self.states.get(path)
        if known is not None:
            if (
                state is None
                or not state.is_same_item(known)
            ):
                yield from self._lose(path, batch)
            return
        for inode, flags in batch.flags[path].items():
            if (
                inode is None
                or (
                    state is not None
                    and state.inode == inode
                )
                # the item is known at the path it went to
                or inode in self.states.inode2paths
            ):
                continue
            is_directory = bool(flags & Flag.IS_DIRECTORY)
            if flags & Flag.REMOVED:
                if not is_directory:
                    yield FileDeletedEvent(path)
            elif state is None:
                known = State(device=None, inode=inode, is_directory=is_directory)
                if flags & Flag.MODIFIED:
                    # the write is reported when the item shows up
                    known = known._replace(size=0)
                self.states[path] = known
                self.held[path] = time.monotonic() + self.hold

    def _lose(
            self,
            path: str,
            batch: _Batch,
    ) -> Iterator[FileSystemEvent]:
        # ai: review docstring
        """
        Report that the item known at a path was deleted, or hold the path if it vanished.

        A tracked file is not reported as deleted if another one was renamed onto it. Many programs
        save a file that way.
        """
        state = batch.states[path]
        known = self.states[path]
        flags = batch.about(path, known)
        if not flags & Flag.REMOVED:
            if state is None:
                self.held.setdefault(path, time.monotonic() + self.hold)
            return
        if (
            state is not None
            and not state.is_directory
            and not known.is_directory
            and path in self.states.pinned
            and batch.about(path, state) & Flag.RENAMED
        ):
            return
        if (
            known.mtime is None
            and flags & Flag.MODIFIED
            and not known.is_directory
        ):
            yield from self._write(path, known)
        # what was in a deleted folder is reported on its own
        del self.states[path]
        yield _deleted(path, known)

    def _compare(
            self,
            path: str,
            state: State,
            batch: _Batch,
    ) -> Iterator[FileSystemEvent]:
        # ai: review docstring
        """Report what is new about a path, given what it holds now."""
        known = self.states.get(path)
        if (
            known is not None
            and known.is_same_item(state)
        ):
            if (
                batch.about(path, state) & Flag.MODIFIED
                and not state.is_directory
                and not known.is_same_write(state)
            ):
                yield from self._write(path, state)
            elif known.size is None:
                # the item came back to the path it left before it was looked at
                self.states[path] = state
            return
        flags = batch.about(path, state)
        if (
            state.inode not in batch.flags[path]
            and flags & Flag.REMOVED
            and not flags & Flag.RENAMED
        ):
            # only the end of the item before it is known yet. Its own event is still to come
            return
        if (
            known is not None
            and (
                known.is_directory
                or state.is_directory
            )
        ):
            yield from self._vacate(path, batch)
        source = self._source(path, state)
        if source is not None:
            yield from self._move(source, path, batch)
        elif (
            path in self.states
            and path in self.states.pinned
        ):
            # a program saved the tracked file by putting a new one in its place
            yield from self._write(path, state)
        else:
            yield from self._appear(path, state, batch)

    def _write(
            self,
            path: str,
            state: State,
    ) -> Iterator[FileSystemEvent]:
        # ai: review docstring
        """Report a file as written and closed, and keep its state."""
        self.states[path] = state
        self.growing.pop(path, None)
        yield FileModifiedEvent(path)
        yield FileClosedEvent(path)

    def _grow(
            self,
            path: str,
            now: float,
    ) -> Iterator[FileSystemEvent]:
        # ai: review docstring
        """
        Report a new file as modified if it changed since the last look, and plan the next one.

        A long write then stays one session of the file, as on Linux. The file is left alone once it
        is gone or was quiet for `quiet` seconds.
        """
        file = self.growing.pop(path)
        state = look(path)
        if (
            state is None
            or path not in self.states
            or not state.is_same_item(file.state)
        ):
            return
        if not state.is_same_write(file.state):
            self.growing[path] = _Growing(state=state, changed=now, due=now + self.interval)
            yield FileModifiedEvent(path, is_synthetic=True)
        elif now - file.changed < self.quiet:
            self.growing[path] = file._replace(due=now + self.interval)

    def _vacate(
            self,
            path: str,
            batch: _Batch,
    ) -> Iterator[FileSystemEvent]:
        # ai: review docstring
        """
        Report that the item known at a path moved or was deleted, since another one is there now.

        It is used if either of the two is a folder. A folder keeps its identity when it moves, even
        if another one took its place at once.
        """
        known = self.states[path]
        destination = batch.arrived.get(known.inode)
        if (
            destination is not None
            and destination not in self.states
        ):
            yield from self._move(path, destination, batch)
            return
        self.states.forget(path)
        yield _deleted(path, known)

    def _source(
            self,
            path: str,
            state: State,
    ) -> str | None:
        # ai: review docstring
        """
        Return the known path that an item left to come to `path`, or None.

        The old path of a file has to be gone. If it holds another file, a program moved the old
        file aside to save a new one, and the old path keeps its identity.
        """
        for source in self.states.inode2paths.get(state.inode, {}):
            if not self.states[source].is_same_item(state):
                continue
            try:
                holder = State.of(source)
            except OSError:
                continue
            if (
                holder is None
                or (
                    state.is_directory
                    and not holder.is_same_item(state)
                )
            ):
                return source
        return None

    def _move(
            self,
            source: str,
            path: str,
            batch: _Batch,
    ) -> Iterator[FileSystemEvent]:
        # ai: review docstring
        """
        Report that a known item moved from `source` to `path`.

        - If it moved with a folder above it, the folder's move is reported.
        - A known file that was written just before it moved is first reported as written at its old
          path. A file that FSEvents names at its new path was written there. It is compared later.
        """
        while source != path:
            move = self._outermost(source, path)
            top = self.states[move.source]
            for old in self.states.within(move.source):
                new = move.destination + old[len(move.source):]
                known = self.states[old]
                state = look(new)
                if (
                    state is None
                    or state.is_directory
                    or not state.is_same_item(known)
                ):
                    continue
                if (
                    known.size is None
                    or known.is_same_write(state)
                ):
                    self.states[old] = state
                elif (
                    new == path
                    or new not in batch.flags
                ):
                    yield from self._write(old, state)
            self.states.move(move)
            yield _moved(move, top)
            source = move.destination + source[len(move.source):]

    def _outermost(
            self,
            source: str,
            path: str,
    ) -> Move:
        # ai: review docstring
        """
        Return the move of the outermost folder that took an item from `source` to `path`.

        It is the move of the item itself if no folder above it moved.
        """
        while True:
            above = os.path.dirname(source)
            target = os.path.dirname(path)
            known = self.states.get(above)
            state = look(target)
            if (
                above == target
                or known is None
                or state is None
                or not state.is_same_item(known)
            ):
                break
            source = above
            path = target
        out = Move(source=source, destination=path)
        return out

    def _appear(
            self,
            path: str,
            state: State,
            batch: _Batch,
    ) -> Iterator[FileSystemEvent]:
        # ai: review docstring
        """
        Report an item that came from no known path, going by its flags.

        - An item that is neither new nor renamed was there before. A write to it is reported.
        - A new file whose write is not closed yet is reported as opened. FSEvents does not report
          opens, so the event is synthetic.
        - A folder that was renamed or copied to the path is reported with all that is in it.
        """
        flags = batch.about(path, state)
        self.states[path] = state
        if not flags & (Flag.CREATED | Flag.RENAMED):
            if (
                flags & Flag.MODIFIED
                and not state.is_directory
            ):
                yield from self._write(path, state)
            return
        yield _created(path, state)
        # no program is still writing an item that was renamed, copied or linked
        is_whole = bool(flags & (Flag.RENAMED | Flag.CLONED))
        if state.is_directory:
            if is_whole:
                batch.whole.append(path)
        elif flags & Flag.MODIFIED:
            yield from self._write(path, state)
        elif (
            not is_whole
            and not state.is_link
        ):
            self.states[path] = state._replace(mtime=None)
            now = time.monotonic()
            self.growing[path] = _Growing(state=state, changed=now, due=now + self.interval)
            yield FileOpenedEvent(path, is_synthetic=True)


def _depth(path: str) -> int:
    # ai: review docstring
    """Count the folders above a path."""
    out = path.count(os.sep)
    return out


def _created(
        path: str,
        state: State,
) -> FileSystemEvent:
    # ai: review docstring
    """Return the event for an item that was created at a path."""
    if state.is_directory:
        out = DirCreatedEvent(path)
    else:
        out = FileCreatedEvent(path)
    return out


def _deleted(
        path: str,
        state: State,
) -> FileSystemEvent:
    # ai: review docstring
    """Return the event for an item that was deleted from a path."""
    if state.is_directory:
        out = DirDeletedEvent(path)
    else:
        out = FileDeletedEvent(path)
    return out


def _moved(
        move: Move,
        state: State,
) -> FileSystemEvent:
    # ai: review docstring
    """Return the event for an item that moved."""
    if state.is_directory:
        out = DirMovedEvent(move.source, move.destination)
    else:
        out = FileMovedEvent(move.source, move.destination)
    return out
