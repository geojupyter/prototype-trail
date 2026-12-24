from __future__ import annotations

import shlex
from collections.abc import Iterator, Sequence
from glob import iglob
from pathlib import Path
from typing import TYPE_CHECKING, Any, ClassVar, Self

from pathspec import PathSpec
from prompt_toolkit.completion import CompleteEvent, Completer, Completion
from prompt_toolkit.document import Document

from trail.cli.node import Node
from trail.collection import attributes
from trail.rule import MAGIC
from trail.select import SLICE, Select, Selectable

if TYPE_CHECKING:
    from trail.asset import Asset, Assets
    from trail.cli.commands import Commands
    from trail.cli.console import Console
    from trail.dir import Dirs
    from trail.event import Events

# what confirms an action that discards the record rather than adding to it
FORCE = ("-f", "--force")
# the action that empties a listing in place of listing it, when it is the first word
CLEAR = "clear"


class Command(Node):
    # ai: review docstring
    """
    A command in the command bar.

    Each subclass with a `name` registers itself in `classes`. Dispatch, `help` and completion
    read from `classes`. A new command needs only its class.
    """

    _parent: Commands
    classes: ClassVar[dict[str, type[Command]]] = {}
    name: ClassVar[str] = ""
    aliases: ClassVar[tuple[str, ...]] = ()
    usage: ClassVar[str] = ""
    summary: ClassVar[str] = ""

    def __init_subclass__(cls, **kwargs) -> None:
        super().__init_subclass__(**kwargs)
        if cls.name:
            cls.classes[cls.name] = cls

    def __repr__(self) -> str:
        return f"{type(self).__name__}({self.name!r})"

    def __call__(self, arguments: Sequence[str]) -> None:
        """Run the command with its arguments."""
        raise NotImplementedError

    def submit(self, text: str) -> None:
        # ai: review docstring
        """
        Split `text` as a shell would, then run the command with the arguments.

        Listings override this to read the text unsplit. Unbalanced quotes print an error to the
        feed, and the command does not run.

        Args:
            text:
                The text after the command name.
        """
        try:
            arguments = shlex.split(text)
        except ValueError as error:
            self._feed.error(f"unbalanced quotes: {error}")
            return
        self(arguments)

    def complete(
        self,
        document: Document,
        complete_event: CompleteEvent,
    ) -> Iterator[Completion]:
        # ai: review docstring
        """Yield completions for the command's arguments. The default yields none."""
        return iter(())

    def display(
        self,
        path: str | Path,
        directory: bool = False,
    ) -> str:
        # ai: review docstring
        """
        Return a path as the console shows it.

        Same as `Renderer.display`.

        Args:
            path:
                The path to show.
            directory:
                Whether to add a trailing slash.
        """
        return self._renderer.display(path, directory)

    def word(self, document: Document) -> str:
        # ai: review docstring
        """Return the word before the cursor, the argument being completed."""
        return document.get_word_before_cursor(WORD=True)

    def offer(self, word: str) -> Iterator[Completion]:
        # ai: review docstring
        """Yield completions from the tracked paths, not the filesystem."""
        for asset in self._trail.assets:
            display = self.display(asset.path, asset.is_directory)
            if display.startswith(word):
                yield Completion(display, start_position=-len(word))

    def asset(self, token: str) -> Asset | None:
        # ai: review docstring
        """
        Return the tracked asset that an argument names.

        Args:
            token:
                An id or a path. A leading `#` forces it to be read as an id, even if a file has
                that name.

        Returns:
            The asset, or None if no tracked asset matches.
        """
        assets = self._trail.assets
        if token.startswith("#"):
            return assets.id2entry.get(token[1:])
        found = assets.get(token)
        if found is not None:
            return found
        expanded = Path(token).expanduser()
        path = self.absolute(expanded)
        return assets.get(path)

    def paths(
        self,
        arguments: Sequence[str],
        tracked: bool = False,
    ) -> list[Path]:
        # ai: review docstring
        """
        Resolve a command's arguments against the project root.

        A token with glob characters is matched against the filesystem, or against the tracked
        paths if `tracked` is True. A glob that matches nothing prints an error to the feed.

        Args:
            arguments:
                Paths or glob patterns.
            tracked:
                Whether globs match the tracked paths. A glob can then name deleted files.

        Returns:
            The paths in argument order, each once.
        """
        selected: dict[Path, None] = {}
        for token in arguments:
            expanded = Path(token).expanduser()
            if not MAGIC.search(token):
                selected[self.absolute(expanded)] = None
                continue
            if tracked:
                matches = self.tracked(expanded)
            else:
                found = iglob(
                    str(expanded),
                    root_dir=self._console.root,
                    recursive=True,
                )
                matches = sorted(
                    self.absolute(Path(match))
                    for match in found
                )
            if not matches:
                self._feed.error(f"no matches: {token}")
            for match in matches:
                selected[match] = None
        return list(selected)

    def tracked(self, pattern: Path) -> list[Path]:
        # ai: review docstring
        """
        Return the tracked paths that match a glob, sorted.

        The glob is read as `.ontrail` reads one. `*` does not cross a `/`, and `**` does.
        """
        spec = PathSpec.from_lines("gitignore", [self.absolute(pattern).as_posix()])
        out = sorted(
            asset.path
            for asset in self._trail.assets
            if spec.match_file(asset.path.as_posix())
        )
        return out

    def confirmed(
        self,
        arguments: Sequence[str],
        command: str,
        subject: str,
    ) -> bool:
        # ai: review docstring
        """
        Whether a destructive command may go ahead.

        Without `-f` or `--force`, print what would be discarded and return False. Any other
        argument prints the usage and returns False.

        Args:
            arguments:
                The command's arguments.
            command:
                The command as shown in the usage and the confirmation hint.
            subject:
                A description of what would be discarded, printed with the hint.
        """
        unexpected = [
            token
            for token in arguments
            if token not in FORCE
        ]
        if unexpected:
            self._feed.error(f"usage: {command} [-f]")
            return False
        if not arguments:
            self._feed.info(f"{subject}; '{command} -f' to confirm")
            return False
        return True

    def absolute(self, path: Path) -> Path:
        # ai: review docstring
        """Return the path resolved against the project root."""
        if not path.is_absolute():
            path = self._console.root / path
        return path.resolve()


class Query[T: Selectable[Any], V](Select[T, V]):
    # ai: review docstring
    """
    The Select that parses listing expressions.

    Path values are read against the project root. A path copied from a printed record can be
    pasted back as it is.
    """

    _parent: T

    def __init__(
        self,
        parent: T,
        root: Path,
    ) -> None:
        Select.__init__(self, parent)
        self.root = root

    def within(self, collection: T) -> Self:
        # ai: review docstring
        """Return a Query over another collection with the same root."""
        return type(self)(collection, self.root)

    def comparison(self, item: str) -> T:
        # ai: review docstring
        """
        Select the records that match one comparison.

        Values of fields ending in `path` are resolved against the project root. Fields under
        `data.` are left as typed.
        """
        match = self.parse(item)
        field = match["field"]
        value = match["value"]
        if (
            not field.endswith("path")
            or field.startswith("data.")
            or not value
        ):
            return super().comparison(item)
        # read against the project root, the way the console words a path, rather than against
        # the working directory; resolved once here rather than once for every record
        path = self.root / Path(value).expanduser()
        return self.where(field, match["operator"], str(path.resolve()))


class Listing(Command):
    # ai: review docstring
    """
    A command that lists one of the Trail's collections.

    Records are printed the same way the feed prints events. A subclass defines `collection`.
    `Query` parses the text after the command name. A listing accepts the same expressions as
    `events.select(...)`:

        events                                    the last `default` records
        events :5    -5:    2:7                   a slice, counted the way Python counts
        events path=a.csv -5:                 the last five of that file's records
        events path=a.csv or path=b.csv   either file's records
        events cls=WatchdogEvent not event_type=opened

    Paths are read against the project root. Without a slice, only the last `default` matches are
    shown.
    """

    # records shown when the expression does not say how many
    default = 20

    @property
    def collection(self) -> Assets | Dirs | Events:
        # ai: review docstring
        """The collection this command lists."""
        raise NotImplementedError

    @property
    def fields(self) -> tuple[str, ...]:
        # ai: review docstring
        """The fields offered as completions, from the collection's record classes."""
        return attributes(self.collection.types)

    def complete(
        self,
        document: Document,
        complete_event: CompleteEvent,
    ) -> Iterator[Completion]:
        # ai: review docstring
        """Complete `clear` as the first word, and field names as `field=` terms."""
        word = self.word(document)
        if "=" in word:
            return
        tokens = document.text_before_cursor.split()
        first = len(tokens) <= 1
        first |= len(tokens) == 2 and bool(word)
        # offered only where it is the action, and not where it would be a term
        if first and CLEAR.startswith(word):
            yield Completion(CLEAR, start_position=-len(word))
        # a term that opens a group is completed past its parentheses
        stem = word.lstrip("(")
        for name in self.fields:
            if name.startswith(stem):
                yield Completion(f"{name}=", start_position=-len(stem))

    def submit(self, text: str) -> None:
        # ai: review docstring
        """
        Print the selected records, or clear the collection.

        Args:
            text:
                The text after the command name. A first word of `clear` clears the collection.
                Any other text is a selection expression.

        > assets
        assets (1 of 1)
        0. Asset
            id: 25699925cd634e51b7c3541aebd5c5f2
        """
        # taken unsplit, since once the console's split has dropped the quotes, the parentheses
        # of a quoted path can no longer be told from the ones grouping terms
        words = text.split()
        if (
            words
            and words[0] == CLEAR
        ):
            self.discard(words[1:])
            return
        collection = self.collection
        query = Query(collection, self._console.root)
        try:
            selection = query(text)
        except (TypeError, ValueError) as error:
            self._feed.error(f"{self.name}: {error}")
            return
        sliced = any(
            SLICE.fullmatch(token)
            for token in Select.lex(text)
        )
        if not sliced:
            selection = selection.select[-self.default:]
        if not selection:
            self._feed.info(f"{self.name}: nothing matched")
            return
        self._feed.info(f"{self.name} ({len(selection)} of {len(collection)})")
        # the position the whole collection gives a record rather than its place among what
        # matched, since that is the number it is addressed by
        positions = {
            key: position
            for position, key in enumerate(collection.ids)
        }
        renderer = self._renderer
        for key in selection.ids:
            rows = renderer.record(selection.data[key], positions[key])
            self._feed.extend(rows)

    def discard(self, arguments: Sequence[str]) -> None:
        # ai: review docstring
        """Clear the listed collection, once `-f` confirms it."""
        collection = self.collection
        total = len(collection)
        if not total:
            self._feed.info(f"{self.name}: already empty")
            return
        subject = f"{self.name}: this clears {total}"
        if not self.confirmed(arguments, f"{self.name} {CLEAR}", subject):
            return
        collection.clear()
        self._feed.info(f"{self.name}: cleared {total}")


class CommandCompleter(Completer):
    # ai: review docstring
    """
    The completer of the command bar.

    The first word completes to a command name. The rest of the line goes to that command's
    `complete`.
    """

    def __init__(self, console: Console) -> None:
        self.console = console

    def get_completions(
        self,
        document: Document,
        complete_event: CompleteEvent,
    ) -> Iterator[Completion]:
        head = document.text_before_cursor.lstrip()
        if " " not in head:
            for name in self.console.commands:
                if name.startswith(head):
                    yield Completion(name, start_position=-len(head))
            return
        command = self.console.commands.find(head.split(" ", 1)[0])
        if command is None:
            return
        yield from command.complete(document, complete_event)
