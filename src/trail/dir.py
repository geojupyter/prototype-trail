from __future__ import annotations

from collections.abc import Collection, Iterable, Iterator, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, ClassVar

from trail.asset import DirAsset
from trail.entry import Entry, EntryCollection
from trail.event import AddDirEvent, RemoveDirEvent
from trail.ontrail import Scopes
from trail.rule import Rule

if TYPE_CHECKING:
    from trail.trail import Trail


@dataclass(kw_only=True, eq=False, repr=False)
class Dir(Entry):
    # ai: review docstring
    """
    A directory named by `.ontrail`.

    The log holds its ID and its history. Whether it is a root, and its scopes, are taken from
    `.ontrail` each time the rules change. A root takes the root scopes at any depth beneath it.
    Its own scopes are shown relative to it.

    >>> trail: Trail
    >>> project: Path
    >>> trail.dirs[project / 'data']
    Dir
        id: 3a654b91eb2047b3a2718d7f1d6a03e1
        path: /tmp/tmpp_bl05lq/data
        ...
    """
    # a Dir is always a directory, as a directory asset is
    is_directory: ClassVar[bool] = True
    root: bool = False
    scopes: Scopes = field(default_factory=Scopes)

    if TYPE_CHECKING:
        _parent: Dirs = field(init=False, repr=False)

    def details(self) -> Iterator[tuple[str, object]]:
        # ai: review docstring
        """
        Yield the id, the path, whether the Dir is a root and its scopes relative to it.
        """
        yield from super().details()
        yield 'root', self.root
        yield 'scopes', list(self.scopes.relative)

    @property
    def is_recursive(self) -> bool:
        # ai: review docstring
        """
        Whether anything below the directory's own files may be tracked through it.

        A root is recursive, and so is a Dir with a scope such as `./**/*.tif`.

        >>> self.is_recursive
        False
        """
        return (
            self.root
            or self.scopes.is_recursive
        )

    def decide(self, path: Path) -> str | None:
        # ai: review docstring
        """
        Return the line of the Dir's own scopes that decides a path below it, or None.

        Case is ignored.

        >>> project: Path
        >>> self.decide(project / 'data' / 'B.PNG')
        'data/*.png'
        """
        return self.scopes.decide(path.relative_to(self.path).as_posix())


def build(
        lines: Iterable[str],
        project: Path,
        excluded: Collection[Path] = (),
) -> tuple[dict[Path, Dir], Scopes]:
    # ai: review docstring
    """
    Return the directories the rules of `.ontrail` name, and the root scopes.

    These are left out:

    - Lines that do not parse.
    - Directories in `excluded`.
    - Dirassets.
    - Directories inside a dirasset or an excluded directory. A dirasset's contents are never
      walked.

    Args:
        lines:
            The rules of `.ontrail`.
        project:
            The directory that relative rules resolve against.
        excluded:
            Directories that get no Dir. `Dirs.refresh` passes the paths of directory assets.

    Returns:
        A new Dir for each directory, by path, in the order the rules first name them. The second
        item holds the root scopes among the lines.

    >>> project: Path
    >>> build(['./', '*.csv', 'data/*.png'], project)[1]
    Scopes (1)
        *.csv
    """
    # in the order .ontrail first names each directory, so reprs and walks are stable
    order: dict[Path, None] = {}
    roots: set[Path] = set()
    scoped: dict[Path, list[str]] = {}
    patterns: dict[Path, list[str]] = {}
    unanchored: list[str] = []
    for line in lines:
        try:
            base, pattern = Rule(line).parse(project)
        except ValueError:
            continue
        if base is None:
            unanchored.append(line)
            continue
        lineage = (base, *base.parents)
        inside = any(
            path in excluded
            or DirAsset.is_match(path)
            for path in lineage
        )
        if inside:
            continue
        order[base] = None
        if pattern:
            scoped.setdefault(base, []).append(line)
            patterns.setdefault(base, []).append(pattern)
        else:
            roots.add(base)
    dirs: dict[Path, Dir] = {}
    for path in order:
        own = Scopes(scoped.get(path, ()), patterns.get(path, ()))
        dirs[path] = Dir(path=path, root=path in roots, scopes=own)
    # a root scope's pattern is its line
    scopes = Scopes(unanchored, unanchored)
    return dirs, scopes


def match(
        path: Path,
        dirs: Mapping[Path, Dir],
        scopes: Scopes,
) -> str | None:
    # ai: review docstring
    """
    Return the rule of `.ontrail` that decides a path, or None.

    The dir scopes of the path's parents are checked first, deepest first, as git ranks nested
    .gitignore files. If none decides, the root scopes are checked beneath the nearest root.

    Args:
        path:
            The path to decide.
        dirs:
            The Dirs by path.
        scopes:
            The root scopes.

    >>> trail: Trail
    >>> project: Path
    >>> dirs = trail.dirs.path2entry
    >>> scopes = trail.dirs.scopes
    >>> match(project / 'data' / 'a.png', dirs, scopes)
    'data/*.png'
    """
    root = None
    for parent in path.parents:
        directory = dirs.get(parent)
        if directory is None:
            continue
        line = directory.decide(path)
        if line is not None:
            return line
        if (
            directory.root
            and root is None
        ):
            root = parent
    if root is None:
        return None
    return scopes.decide(path.relative_to(root).as_posix())


class Dirs(EntryCollection[Dir]):
    # ai: review docstring
    """
    The directories `.ontrail` names, by id and by path, and the root scopes.

    The root scopes apply beneath every root. A subfolder of a root that no rule names has no Dir
    of its own, since its ancestor covers it. This is not the set of watched directories.
    `refresh` keeps the Dirs in line with `.ontrail` and logs each Dir that comes or goes.

    >>> trail: Trail
    >>> trail.dirs
    Dirs (2)
        0. Dir
            id: 04e15251538241309989553fb4672653
            ...
    """

    _parent: Trail
    entry_type = Dir

    def __init__(self, parent: Trail | None = None) -> None:
        # ai: review docstring
        """
        Start with no Dirs and no root scopes.

        `refresh` takes them from `.ontrail`.
        """
        EntryCollection.__init__(self, parent)
        self.scopes = Scopes()

    def __repr__(self) -> str:
        # ai: review docstring
        """List each Dir with its position."""
        lines = [f'{type(self).__name__} ({len(self)})']
        for position, directory in enumerate(self):
            head, *body = repr(directory).splitlines()
            lines.append(f'    {position}. {head}')
            lines.extend(
                f'    {line}'
                for line in body
            )
        return '\n'.join(lines)

    def clear(self) -> None:
        # ai: review docstring
        """
        Refuse, since the Dirs come from `.ontrail`.

        `trail.ontrail.remove` removes one.

        Raises:
            TypeError:
                Always.
        """
        msg = 'Dirs come from .ontrail, so a Dir goes when its rules are removed from .ontrail'
        raise TypeError(msg)

    def refresh(self) -> None:
        # ai: review docstring
        """
        Bring the live Dirs in line with `.ontrail`.

        - A directory that a rule newly names gets a Dir, logged as an AddDirEvent.
        - A Dir that no line names is removed and logged as a RemoveDirEvent.
        - A Dir that stays keeps its ID and takes its root and scopes from the rules.

        Directory assets are never Dirs.
        """
        trail = self._trail
        ontrail = trail.ontrail
        excluded = {
            asset.path
            for asset in trail.assets
            if asset.is_directory
        }
        built, self.scopes = build(ontrail, ontrail.project, excluded)
        for directory in self:
            if directory.path not in built:
                self._remove(directory)
        for path, fresh in built.items():
            current = self.path2entry.get(path)
            if current is None:
                fresh._parent = self
                self._add(fresh)
            else:
                current.root = fresh.root
                current.scopes = fresh.scopes

    def relog(self) -> None:
        # ai: review docstring
        """
        Log each live Dir again, keeping its ID.

        `Events.clear` calls it, since the emptied log no longer holds the events that added the
        Dirs.
        """
        for directory in self:
            self._add(directory)

    def _add(self, directory: Dir) -> None:
        """Hold a Dir and log an AddDirEvent for it."""
        trail = self._trail
        event = AddDirEvent(
            path=str(directory.path),
            rule=self._rule(directory.path),
        )
        event.entry = directory
        event.apply(trail)
        trail.events.append(event)

    def _remove(self, directory: Dir) -> None:
        """Let go of a Dir and log a RemoveDirEvent for it."""
        trail = self._trail
        event = RemoveDirEvent(path=str(directory.path))
        event.apply(trail)
        trail.events.append(event)

    def _rule(self, path: Path) -> str | None:
        # ai: review docstring
        """Return the first rule of `.ontrail` that names a directory, or None."""
        ontrail = self._trail.ontrail
        project = ontrail.project
        for line in ontrail:
            try:
                base, _ = Rule(line).parse(project)
            except ValueError:
                continue
            if base == path:
                return line
        return None

    def match(self, path: Path) -> str | None:
        # ai: review docstring
        """
        Return the rule of `.ontrail` that decides a path, or None if none does.

        See `match`.

        >>> project: Path
        >>> self.match(project / 'data' / 'b.png')
        'data/*.png'
        """
        return match(path, self.path2entry, self.scopes)

    def tracks(self, path: Path) -> bool:
        # ai: review docstring
        """
        Whether `.ontrail` says to track the path.

        It does if a rule other than an exclusion decides it.

        >>> project: Path
        >>> self.tracks(project / 'notes.md')
        False
        """
        line = self.match(path)
        return (
            line is not None
            and not line.startswith('!')
        )
