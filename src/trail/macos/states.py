from __future__ import annotations

import os
import stat
import threading
import unicodedata
from collections import UserDict
from collections.abc import Iterable
from pathlib import Path
from typing import NamedTuple, Self


class State(NamedTuple):
    # ai: review docstring
    """
    What a path holds: which item, and how its last write left it.

    - `device` and `inode` tell one item from another. `device` is None if the path was gone before
      Trail looked.
    - `is_link` says whether the item is a symlink, or a file with other hard links.
    - `size` is None if the path was gone before Trail looked, and no write to it was reported.
    - `mtime` is in nanoseconds. In `States`, None means that the last write is not reported yet.
    """

    device: int | None
    inode: int
    is_directory: bool
    is_link: bool = False
    size: int | None = None
    mtime: int | None = None

    @classmethod
    def of(cls, path: str) -> Self | None:
        # ai: review docstring
        """
        Return what a path holds now, or None if it holds nothing.

        Raises:
            OSError:
                The path cannot be looked up, for example because access is denied.
        """
        try:
            metadata = os.lstat(path)
        except (FileNotFoundError, NotADirectoryError):
            return None
        is_directory = stat.S_ISDIR(metadata.st_mode)
        is_link = stat.S_ISLNK(metadata.st_mode)
        if not is_directory:
            is_link |= metadata.st_nlink > 1
        out = cls(
            device=metadata.st_dev,
            inode=metadata.st_ino,
            is_directory=is_directory,
            is_link=is_link,
            size=metadata.st_size,
            mtime=metadata.st_mtime_ns,
        )
        return out

    def is_same_item(self, other: State) -> bool:
        # ai: review docstring
        """Whether both are the same item, whatever was written to it between them."""
        is_same = (
            self.inode == other.inode
            and (
                self.device == other.device
                or self.device is None
                or other.device is None
            )
        )
        return is_same

    def is_same_write(self, other: State) -> bool:
        # ai: review docstring
        """Whether the size and the mtime are the same in both."""
        is_same = (
            self.size == other.size
            and self.mtime == other.mtime
        )
        return is_same


class Move(NamedTuple):
    # ai: review docstring
    """The old and the new path of an item that moved."""

    source: str
    destination: str


class States(UserDict[str, State]):
    # ai: review docstring
    """
    What each path held when Trail last looked.

    - The paths Trail tracks and the folders above them are pinned. Their states are kept.
    - The state of any other path is kept until `limit` others came after it.
    - A path is kept as Trail spells it. See `spelled`.
    """

    # how many states of paths that are not pinned are kept
    limit = 4096

    def __init__(self) -> None:
        super().__init__()
        # held while the loop pins paths and while the observer thread compares them
        self.lock = threading.Lock()
        self.pinned: frozenset[str] = frozenset()
        # the paths that hold each inode number, in the order they were seen
        self.inode2paths: dict[int, dict[str, None]] = {}
        # the paths that are not pinned, oldest first
        self.unpinned: dict[str, None] = {}
        # each path by its folded form
        self.folded: dict[str, str] = {}

    def __setitem__(
            self,
            path: str,
            state: State,
    ) -> None:
        if path in self.data:
            del self[path]
        self.data[path] = state
        self.folded[fold(path)] = path
        paths = self.inode2paths.setdefault(state.inode, {})
        paths[path] = None
        if path in self.pinned:
            return
        self.unpinned[path] = None
        if len(self.unpinned) > self.limit:
            oldest = next(iter(self.unpinned))
            del self[oldest]

    def __delitem__(self, path: str) -> None:
        state = self.data.pop(path)
        paths = self.inode2paths[state.inode]
        del paths[path]
        if not paths:
            del self.inode2paths[state.inode]
        self.unpinned.pop(path, None)
        folded = fold(path)
        if self.folded.get(folded) == path:
            del self.folded[folded]

    def pin(self, paths: Iterable[Path]) -> None:
        # ai: review docstring
        """
        Pin these paths and the folders above them, in place of the ones pinned before.

        Only a path that was not pinned before is looked at. One that was may have changed since.
        The event that says so is still to come, and has to be compared with the old state.

        A path that was known in another spelling takes this one, with the paths inside it.
        """
        pinned: set[str] = set()
        for path in paths:
            level = str(path)
            while level not in pinned:
                pinned.add(level)
                level = os.path.dirname(level)
        with self.lock:
            previous = self.pinned
            self.pinned = frozenset(pinned)
            for path in previous - pinned:
                state = self.data.get(path)
                if state is not None:
                    self[path] = state
            for path in pinned - previous:
                known = self.spelled(path)
                state = self.data.get(known)
                if state is None:
                    state = look(path)
                elif (
                    known != path
                    and known not in pinned
                ):
                    self.move(Move(source=known, destination=path))
                if state is not None:
                    self[path] = state

    def spelled(self, path: str) -> str:
        # ai: review docstring
        """
        Return a path as it is spelled here, or unchanged if it is not known.

        By default, macOS does not tell names apart that differ only in case or in how an accented
        letter is encoded. FSEvents gives the name on disk after a write. After a deletion or a
        rename, it gives the name the program used. Trail may track the path in a third spelling.
        """
        if path in self.data:
            return path
        folder, name = os.path.split(path)
        if folder != path:
            path = os.path.join(self.spelled(folder), name)
        known = self.folded.get(fold(path))
        if (
            known is None
            or known == path
        ):
            return path
        # the volume may tell the two apart. They are then two items, or one of them is missing
        state = look(known)
        other = look(path)
        if (
            state is None
            or other is None
        ):
            is_same = state is other
        else:
            is_same = state.is_same_item(other)
        if not is_same:
            return path
        return known

    def within(self, path: str) -> list[str]:
        # ai: review docstring
        """Return a known path and, if it is a folder, the known paths inside it."""
        if not self.data[path].is_directory:
            return [path]
        below = path.rstrip(os.sep) + os.sep
        out = [
            known
            for known in self.data
            if known == path
            or known.startswith(below)
        ]
        return out

    def forget(self, path: str) -> None:
        # ai: review docstring
        """Drop the state of a known path and, if it is a folder, of the paths inside it."""
        for known in self.within(path):
            del self[known]

    def move(self, move: Move) -> None:
        # ai: review docstring
        """
        Put the state of a known path under its new one, with the paths inside it.

        A pinned path is pinned at its new place too, until the loop pins again.
        """
        moved: dict[str, State] = {}
        pinned: set[str] = set()
        for known in self.within(move.source):
            path = move.destination + known[len(move.source):]
            moved[path] = self.data[known]
            if known in self.pinned:
                pinned.add(path)
        self.forget(move.source)
        if move.destination in self.data:
            self.forget(move.destination)
        self.pinned |= pinned
        self.update(moved)


def fold(path: str) -> str:
    # ai: review docstring
    """Return a path in a form that is equal for all spellings macOS does not tell apart."""
    if path.isascii():
        out = path.lower()
        return out
    out = unicodedata.normalize('NFD', path).casefold()
    out = unicodedata.normalize('NFD', out)
    return out


def is_on_disk(path: str) -> bool:
    # ai: review docstring
    """
    Whether a folder lists a name exactly as it is spelled in this path.

    A path can be looked up in any case on macOS, so a lookup does not tell.
    """
    folder, name = os.path.split(path)
    try:
        is_listed = name in os.listdir(folder)
    except OSError:
        return False
    return is_listed


def look(path: str) -> State | None:
    # ai: review docstring
    """Return what a path holds now, or None if it holds nothing or cannot be looked up."""
    try:
        out = State.of(path)
    except OSError:
        return None
    return out
