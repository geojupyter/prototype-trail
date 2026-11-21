from __future__ import annotations

import os
import re
import warnings
from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from stat import S_ISDIR, S_ISREG
from typing import TYPE_CHECKING, ClassVar, Final, Self

from trail import fmt
from trail.entry import Entry, EntryCollection
from trail.util import PathLike

if TYPE_CHECKING:
    from trail.trail import Trail
    from trail.watchdog import Access

# a directory tracked with `ontrail DIR` holds everything in it
EVERYTHING: Final = r'.*'


@dataclass(kw_only=True, eq=False, repr=False)
class Asset(Entry):
    # ai: review docstring
    """
    A file tracked by a Trail.

    >>> trail: Trail
    >>> trail.assets.select[0]
    Asset
        id: 9d167ab8f5f64f3f8ac72f3132c70ad1
        path: /tmp/tmpp_bl05lq/new.csv
        ...
    """
    selectable: ClassVar[tuple[str, ...]] = (
        *Entry.selectable,
        'st_size',
        'st_mtime',
    )

    is_directory: bool = field(default=False, repr=False)

    if TYPE_CHECKING:
        _parent: Assets = field(init=False, repr=False)

    def details(self) -> Iterator[tuple[str, object]]:
        # ai: review docstring
        """
        Yield the fields a repr shows.

        Size and mtime are read from the filesystem. A directory asset also shows how many files it
        holds.
        """
        yield from super().details()
        # stat'd on access rather than stored, so a resource that has gone says so rather than
        # raising out of a repr
        try:
            count, size, mtime = self.fingerprint
        except OSError:
            if self.is_directory:
                yield 'files', fmt.MISSING
            yield 'st_size', fmt.MISSING
            yield 'st_mtime', fmt.MISSING
            return
        if self.is_directory:
            yield 'files', count
        yield 'st_size', fmt.st_size(size)
        yield 'st_mtime', fmt.mtime(mtime)

    @classmethod
    def from_path(
            cls,
            path: PathLike,
            trail: Trail | None = None,
    ) -> Asset:
        # ai: review docstring
        """
        Return a new asset for an existing file or directory.

        The asset is not added to `trail.assets`.

        - A class whose `is_directory` matches the path makes it as itself.
        - `Asset.from_path` makes a DirAsset for a directory.

        Raises:
            FileNotFoundError:
                The path does not exist.
            ValueError:
                The path is Trail metadata of `trail`, is not a regular file or directory, or is a
                file and `cls` makes directory assets.

        >>> trail: Trail
        >>> project: Path
        >>> Asset.from_path(project / 'cube.zarr', trail=trail)
        DirAsset
            id: 4e260dc608f64dbca950835a8981ca5d
            path: /tmp/tmpp_bl05lq/cube.zarr
            ...
        """
        path = Path(path).expanduser().resolve()
        metadata = path.stat()

        if (
            trail is not None
            and trail.entries.is_metadata(path)
        ):
            raise ValueError(f"Cannot track Trail metadata: {path}")

        if S_ISDIR(metadata.st_mode):
            is_directory = True
        elif S_ISREG(metadata.st_mode):
            is_directory = False
        else:
            raise ValueError(f"Not a regular file or directory: {path}")
        if cls.is_directory == is_directory:
            type_ = cls
        elif is_directory:
            type_ = DirAsset
        else:
            raise ValueError(f"Not a directory: {path}")
        out = type_(path=path)
        out._trail = trail
        if trail is not None:
            out._parent = trail.assets
        return out

    @property
    def fingerprint(self) -> tuple[int, int, float]:
        # ai: review docstring
        """
        The file count, the total size in bytes and the newest mtime.

        A file counts itself. A directory asset counts every file inside it, at any depth. Its
        newest mtime also covers the directory and its subfolders. Symlinks inside it are skipped.
        The value is computed on access, not on every event.

        Raises:
            OSError:
                The asset cannot be read, for example because it is gone.

        >>> self.fingerprint
        (1, 17, 1791009577.8193233)
        """
        metadata = self.path.stat()
        if not self.is_directory:
            return 1, metadata.st_size, metadata.st_mtime
        count = 0
        size = 0
        newest = metadata.st_mtime
        pending = [self.path]
        while pending:
            with os.scandir(pending.pop()) as entries:
                for entry in entries:
                    if entry.is_symlink():
                        continue
                    stat = entry.stat()
                    newest = max(newest, stat.st_mtime)
                    if entry.is_dir():
                        pending.append(Path(entry.path))
                    else:
                        count += 1
                        size += stat.st_size
        return count, size, newest

    # No: fingerprint is not intuititive enoguh of a name. Let's use stat() instead.

    @property
    def st_size(self) -> int:
        """Size of the asset, in bytes. A directory asset sums the files inside it."""
        return self.fingerprint[1]

    @property
    def st_mtime(self) -> float:
        # ai: review docstring
        """
        Modification time in seconds since the epoch.

        A directory asset takes the newest mtime among itself and the files and folders inside it.
        """
        return self.fingerprint[2]

    def _unregister(self) -> None:
        # ai: review docstring
        """Log the asset's open file session or dirasset access, then remove it."""
        collection = self._parent
        if (
            collection is not None
            and collection.id2entry.get(self.id) is self
        ):
            self._trail.watchdog.session.flush(self)
        super()._unregister()

    def move(self, destination: PathLike) -> Self:
        # ai: review docstring
        """
        Repoint a tracked asset at `destination`.

        The asset keeps its ID and its position in the collection. Another asset at `destination` is
        removed from the collection.

        Raises:
            ValueError:
                `destination` is Trail metadata.
        """
        collection = self._parent
        path = (
            Path(destination)
            .expanduser()
            .resolve()
        )
        if path == self.path:
            return self
        trail = self._trail
        if trail.entries.is_metadata(path):
            raise ValueError(f"Cannot track Trail metadata: {path}")
        previous = self.path
        self.path = path
        # a path holds one asset
        occupant = collection.path2entry.get(path)
        if (
            occupant is not None
            and occupant is not self
        ):
            occupant._unregister()
        collection.repath(self, previous)
        return self


@dataclass(kw_only=True, eq=False, repr=False)
class DirAsset(Asset):
    # ai: review docstring
    """
    A directory tracked as one dataset.

    Examples are a zarr store, a file geodatabase and a Sentinel product. Scans never walk its
    contents. Files inside it whose names match `children` are part of it. Their events are
    counted into its access.
    """
    # the names of the files that are part of a dirasset, by the dirasset's suffix. A name is
    # matched whole, ignoring case. Anything else inside, such as a temporary or lock file, is not
    # part of it
    suffix2children: ClassVar[dict[str, str]] = {
        '.zarr': r'\d+(?:\.\d+)*|zarr\.json|\.z(?:array|attrs|group|metadata)',
        '.n5': r'\d+|attributes\.json',
        '.gdb': (
            r'a[0-9a-f]{8}(?:\.(?!_compress\.)[^.]+)?'
            r'\.(?:gdbtable|gdbtablx|gdbindexes|spx|atx|freelist|horizon)'
            r'|gdb|timestamps'
        ),
        '.safe': r'.+(?<!\.aux)\.(?:jp2|xml|safe|tiff?|gml|html?|xsd|png|jpe?g|kml|json)',
    }

    is_directory: bool = field(default=True, repr=False)
    # the root's (st_dev, st_ino), to follow a move the watchdog reports as a creation
    inode: tuple[int, int] | None = field(default=None, init=False, repr=False)

    @classmethod
    def is_match(cls, path: Path) -> bool:
        """
        Whether a directory holds one dataset, judged by its suffix.

        >>> DirAsset.is_match(Path('cube.zarr'))
        True
        """
        out = path.suffix.lower() in cls.suffix2children
        return out

    def _register(self) -> Self:
        # ai: review docstring
        """
        Hold the dirasset in its collection and take its root's inode.

        The registration is not logged.
        """
        super()._register()
        self._take_inode()
        return self

    def move(self, destination: PathLike) -> Self:
        # ai: review docstring
        """
        Repoint the dirasset at `destination`, keeping its ID, and take its root's inode.

        Raises:
            ValueError:
                `destination` is Trail metadata.
        """
        super().move(destination)
        self._take_inode()
        return self

    def _take_inode(self) -> None:
        """Take the inode of the root, or None while it is missing."""
        try:
            metadata = self.path.stat()
        except OSError:
            self.inode = None
            return
        self.inode = (metadata.st_dev, metadata.st_ino)

    @property
    def children(self) -> str:
        # ai: review docstring
        """
        The pattern that matches the names of files in the dirasset.

        A directory whose suffix is not in `suffix2children`, such as one tracked with
        `ontrail DIR`, holds everything in it.

        >>> self.children
        '\\d+(?:\\.\\d+)*|zarr\\.json|\\.z(?:array|attrs|group|metadata)'
        """
        out = self.suffix2children.get(self.path.suffix.lower(), EVERYTHING)
        return out

    @property
    def access(self) -> Access | None:
        # ai: review docstring
        """
        The open access of the dirasset, or None while the session is not started.

        An empty one is made if none is open. An empty access is never logged. A closed access stops
        changing. Read this again to get the current one.
        """
        session = self._trail.watchdog.session
        if not session:
            return None
        return session.accesses[self.id]


def walk(
        walks: Mapping[Path, bool],
        descends: Callable[[Path], bool],
) -> Iterator[Path]:
    # ai: review docstring
    """
    Yield the files in each directory of `walks`.

    A dirasset is yielded as a candidate and never entered. Symlinks are skipped.

    Args:
        walks:
            Maps each directory to whether its subfolders are walked too.
        descends:
            Says whether a subfolder may be entered.
    """
    # shallowest first, so a directory inside one walked recursively is walked once, as part
    # of it
    ordered = sorted(
        walks,
        key=lambda root: len(root.parts),
    )
    kept: list[Path] = []
    for root in ordered:
        covered = any(
            walks[ancestor]
            and root.is_relative_to(ancestor)
            for ancestor in kept
        )
        if not covered:
            kept.append(root)
    for root in kept:
        if not root.is_dir():
            continue
        if not walks[root]:
            with os.scandir(root) as entries:
                for entry in entries:
                    path = Path(entry.path)
                    if entry.is_symlink():
                        continue
                    if (
                        entry.is_file()
                        or DirAsset.is_match(path)
                    ):
                        yield path
            continue
        for directory, dirnames, filenames in os.walk(root):
            parent = Path(directory)
            descended = []
            for name in dirnames:
                path = parent / name
                if DirAsset.is_match(path):
                    if not path.is_symlink():
                        yield path
                elif descends(path):
                    descended.append(name)
            # pruned in place so that os.walk does not descend
            dirnames[:] = descended
            for name in filenames:
                path = parent / name
                if not path.is_symlink():
                    yield path


class Assets(EntryCollection[Asset]):
    # ai: review docstring
    """
    A collection of Asset objects tracked by a Trail, in the order they were tracked.

    >>> trail: Trail
    >>> trail.assets
    Assets (2)
        0. Asset
            id: 9d167ab8f5f64f3f8ac72f3132c70ad1
            ...
    """

    entry_type = Asset

    def add(self, requested: Mapping[Path, str | None]) -> list[Asset]:
        # ai: review docstring
        """
        Track each path as an asset.

        A path that is already tracked keeps its asset. After anything new is tracked, the
        watchdog's session is reconciled. This watches a new dirasset and hands its root to the
        handler.

        Args:
            requested:
                Maps each path to the `.ontrail` rule that took it, or None.

        Returns:
            The assets, in the order of `requested`.

        Raises:
            ValueError:
                A path is Trail metadata, holds the Trail's own directory or is part of a dirasset.
                Also a new path that is not a regular file or directory.
            FileNotFoundError:
                A new path does not exist.
        """
        from trail.event import AddAssetEvent

        trail = self._trail
        assets = trail.assets
        made = dict[Path, Asset]()
        for path in requested:
            if trail.entries.is_metadata(path):
                raise ValueError(f"Cannot track Trail metadata: {path}")
            # each event logged would count toward it, and so would logging that event
            if (
                trail.dir is not None
                and trail.dir.is_relative_to(path)
            ):
                raise ValueError(f"Cannot track {path} whole, since it holds {trail.dir}")
            holder = assets.holder(path)
            if holder is not None:
                raise ValueError(f"Cannot track {path}, since it is part of {holder}")
            if path not in assets:
                made[path] = Asset.from_path(path, trail=trail)
        tracked = []
        for path, rule in requested.items():
            asset = assets.get(path)
            if asset is None:
                fresh = made[path]
                if isinstance(fresh, DirAsset):
                    assets._absorb(fresh)
                event = AddAssetEvent(path=str(path), rule=rule)
                asset = event.apply(trail)
                trail.events.append(event)
                # a directory asset is never a Dir, so a Dir at its path goes
                if asset.is_directory:
                    trail.dirs.refresh()
            tracked.append(asset)
        if made:
            trail.watchdog.session.reconcile()
        return tracked

    def _absorb(self, dirasset: DirAsset) -> None:
        # ai: review docstring
        """
        Untrack the assets inside a directory that is about to be tracked whole.

        Only assets whose names match its children are untracked. They become part of the directory.
        A warning says how many, such as "tracking table whole untracks 1 asset inside it".
        """
        root = dirasset.path
        pattern = re.compile(dirasset.children, re.IGNORECASE)
        inside = [
            asset.path
            for asset in self
            if asset.path != root
            and asset.path.is_relative_to(root)
            and pattern.fullmatch(asset.name)
        ]
        if not inside:
            return
        count = fmt.plural(len(inside), 'asset')
        warnings.warn(
            f"tracking {dirasset.name} whole untracks {count} inside it",
            stacklevel=4,
        )
        self._trail.offtrail(*inside)

    def clear(self) -> None:
        # ai: review docstring
        """
        Untrack everything the collection holds.

        The removals are recorded like any other. A replay of the log does not bring the assets
        back.
        """
        paths = tuple(
            asset.path
            for asset in self
        )
        if not paths:
            return
        self._trail.offtrail(*paths)

    def scan(self, *paths: PathLike) -> tuple[Asset, ...]:
        # ai: review docstring
        """
        Track the files that `.ontrail` takes and the Trail does not track yet.

        A recursive Dir is walked at any depth. Any other Dir is walked for its own files only.

        Args:
            *paths:
                A file or dirasset is checked alone. Any other directory is walked. A symlink is
                skipped. With no paths, every Dir is walked.

        Returns:
            The assets newly tracked.

        >>> project: Path
        >>> self.scan(project / 'later.csv')
        (Asset
            id: 9290baf4fb794a31a94122068108c497
            path: /tmp/tmpp_bl05lq/later.csv
            ...
        """
        trail = self._trail
        dirs = trail.dirs
        if not dirs:
            return ()
        candidates: list[Path] = []
        walks: dict[Path, bool] = {}
        if paths:
            for path in paths:
                path = Path(path).expanduser()
                # resolving would put the target in place of the link
                if path.is_symlink():
                    continue
                path = path.resolve()
                if (
                    path.is_dir()
                    and not DirAsset.is_match(path)
                ):
                    walks.update(self._reach(path))
                else:
                    candidates.append(path)
        else:
            for directory in dirs:
                walks[directory.path] = directory.is_recursive
        entries = trail.entries
        walked = walk(walks, entries.is_walkable)
        candidates.extend(walked)
        taken = {
            path: dirs.match(path)
            for path in dict.fromkeys(candidates)
            if entries.is_trackable(path)
        }
        if not taken:
            return ()
        out = tuple(self.add(taken))
        return out

    def _reach(self, path: Path) -> dict[Path, bool]:
        # ai: review docstring
        """
        Return the directories a scan of `path` walks.

        Returns:
            Maps each directory to whether its walk is recursive. The walk of `path` is recursive if
            a recursive Dir covers it. The Dirs below `path` are included.

        >>> project: Path
        >>> self._reach(project / 'data')
        {PosixPath('/tmp/tmpp_bl05lq/data'): True}
        """
        dirs = self._trail.dirs
        path2dir = dirs.path2entry
        recursive = any(
            path2dir[parent].is_recursive
            for parent in (path, *path.parents)
            if parent in path2dir
        )
        # a Dir below the path is walked as deep as it reaches
        below = {
            directory.path: directory.is_recursive
            for directory in dirs
            if directory.path != path
            and directory.path.is_relative_to(path)
        }
        return {path: recursive} | below

    def holder(self, path: Path) -> Path | None:
        # ai: review docstring
        """
        Return the root of the dirasset that contains `path`, or None.

        Only the nearest dirasset above the path is checked. It contains the path if the path's name
        matches its children. A directory with a dirasset suffix counts even if it is not tracked.

        >>> project: Path
        >>> self.holder(project / 'raw.zarr' / '0.0')
        PosixPath('/tmp/tmpp_bl05lq/raw.zarr')
        >>> self.holder(project / 'raw.zarr' / 'notes.md')
        """
        path2entry = self.path2entry
        for parent in path.parents:
            asset = path2entry.get(parent)
            if isinstance(asset, DirAsset):
                pattern = asset.children
            elif DirAsset.is_match(parent):
                pattern = DirAsset.suffix2children[parent.suffix.lower()]
            else:
                continue
            if re.fullmatch(pattern, path.name, re.IGNORECASE):
                return parent
            return None
        return None

    def is_child(self, path: Path) -> bool:
        # ai: review docstring
        """
        Whether the path is part of a dirasset.

        `holder` returns that dirasset's root.
        """
        out = self.holder(path) is not None
        return out
