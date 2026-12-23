from __future__ import annotations

import hashlib
from collections.abc import Iterator
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING

from prompt_toolkit.formatted_text import StyleAndTextTuples

from trail import fmt
from trail.cli.node import Node
from trail.cli.theme import EMBLEM_GLYPHS, INDENT, VERB_STYLES
from trail.details import Detailed
from trail.event import (
    AddAssetEvent,
    AddDirEvent,
    Event,
    RemoveAssetEvent,
    RemoveDirEvent,
    WatchdogEvent,
)
from trail.jupyter.event import JupyterEvent

if TYPE_CHECKING:
    from trail.cli.console import Console


class Renderer(Node):
    # ai: review docstring
    """
    The formatter of the Trail's events, assets and Dirs as feed rows.

    Wording choices such as an event's verb are presentation only. The Renderer holds no state.
    The feed tracks the current date itself.
    """

    _parent: Console
    # glyphs on each side of the welcome
    emblem_length = 3

    @property
    def root(self) -> Path:
        """The project root. Paths under it are shown relative to it."""
        return self._console.root

    @staticmethod
    def day_row(
        local: datetime,
        pattern: str,
    ) -> StyleAndTextTuples:
        # ai: review docstring
        """
        Return the date row printed when events cross into a new day.

        Args:
            local:
                The local time whose date is shown.
            pattern:
                A `strftime` format.

        Thursday 01 October 2026
        """
        return [("class:day", f"{local:{pattern}}")]

    def record(
        self,
        item: Detailed,
        position: int,
    ) -> list[StyleAndTextTuples]:
        # ai: review docstring
        """
        Return the rows for an event or asset: a heading, then one line per field of `details`.

        An event with an entry also gets a line for the entry's id.

        0. Asset
            id: 9b0c596b228d425bbefdce16a82fe3dd
            path: a.txt
            st_size: 12 B
        """
        out = [self.heading(item, position)]
        out.extend(
            self.parameter(name, value)
            for name, value in self.parameters(item)
        )
        return out

    def render(
        self,
        event: Event,
        position: int,
    ) -> list[StyleAndTextTuples]:
        # ai: review docstring
        """Return the rows the feed prints for an event. Same as `record`."""
        return self.record(event, position)

    def heading(
        self,
        item: Detailed,
        position: int,
    ) -> StyleAndTextTuples:
        # ai: review docstring
        """
        Return the record's position and class name.

        An event's class name is coloured by its verb.

        4. WatchdogEvent
        """
        out: StyleAndTextTuples = [
            ("class:position", f"{position}. "),
            (self.style(item), type(item).__name__),
        ]
        return out

    def style(self, item: Detailed) -> str:
        # ai: review docstring
        """
        Return the style class for a heading.

        Events are coloured by their verb, or `class:event` if the verb has no style. Assets and
        Dirs use `class:kind`.
        """
        if isinstance(item, Event):
            return VERB_STYLES.get(self.verb(item), "class:event")
        return "class:kind"

    def parameters(self, item: Detailed) -> Iterator[tuple[str, str]]:
        # ai: review docstring
        """
        Yield each field's name and display value.

        Empty lists, such as a Dir without scopes, are left out. For an event, the id of the asset
        or the Dir it was recorded against comes last.
        """
        for name, value in item.details():
            # an empty list, such as a Dir without scopes, is left out
            if value == []:
                continue
            yield name, self.value(name, value)
        # the repr leaves the resource out, but the stored record keeps it, and that id is the
        # identity the whole project turns on, so the feed states it last
        entry = getattr(item, "entry", None)
        if entry is None:
            return
        yield "entry", fmt.bare(entry.id)

    def parameter(
        self,
        name: str,
        value: str,
    ) -> StyleAndTextTuples:
        return [
            ("class:parameter", f"{INDENT}{name}: "),
            ("", value),
        ]

    def value(
        self,
        name: str,
        value: object,
    ) -> str:
        # ai: review docstring
        """
        Return a field value as text.

        Path fields go through `display`. Other values use `fmt.flat`. A list is shown on one line.
        """
        if name.endswith("path"):
            value = self.display(value)
        return fmt.flat(value)

    def emblem(self) -> list[str]:
        # ai: review docstring
        """
        Return `emblem_length` glyphs chosen by the Trail id.

        A Trail always gets the same glyphs in the same order. Two Trails can share an emblem, but
        this is unlikely.

        >>> self._trail.id
        '1ff756ca11b54b3994c7b26bbda99c0a'
        >>> self.emblem()
        ['🍃', '🍄', '🌲']
        """
        # the builtin hash is salted per process, so it would pick new glyphs every session
        digest = hashlib.sha256(self._trail.id.encode()).digest()
        return [
            EMBLEM_GLYPHS[byte % len(EMBLEM_GLYPHS)]
            for byte in digest[:self.emblem_length]
        ]

    def welcome(self, returning: bool) -> StyleAndTextTuples:
        # ai: review docstring
        """
        Return the welcome row printed at the top of the banner.

        The emblem is on the left and its mirror image is on the right.

        Args:
            returning:
                Whether to welcome the user back.

        🍃🍄🌲 Welcome back to Trail! 🌲🍄🍃
        """
        emblem = self.emblem()
        if returning:
            text = "Welcome back to Trail!"
        else:
            text = "Welcome to Trail!"
        left = "".join(emblem)
        right = "".join(reversed(emblem))
        return [
            ("", f"{left} "),
            ("class:welcome", text),
            ("", f" {right}"),
        ]

    def header(self) -> StyleAndTextTuples:
        # ai: review docstring
        """
        Return the header row above the command bar.

        It is redrawn on every refresh. It shows:

        - The Trail id and the project root.
        - `(nodir)` if nothing is saved to disk.
        - The asset, Dir and event counts.
        - The number of open dirasset accesses, if there are any.
        - Whether the watchdog is running.
        - The number of subscribed Jupyter servers, while the Jupyter session is active.

         trail #1ff756ca11b54b3994c7b26bbda99c0a  ~/project  assets 2  dirs 1  events 14  watching
        """
        trail = self._trail
        session = trail.watchdog.session
        if session.is_active:
            state = "watching"
        else:
            state = "idle"
        accesses = ""
        if session:
            count = session.accesses.open
            if count:
                accesses = f"  accesses {count}"
        row: StyleAndTextTuples = [
            ("class:header.name", " trail "),
            ("class:header.id", f"#{trail.id}  "),
            ("", self.home(self.root)),
        ]
        if trail.dir is None:
            row.append(("class:header.mode", "  (nodir)"))
        counts = (
            f"  assets {len(trail.assets)}"
            f"  dirs {len(trail.dirs)}"
            f"  events {len(trail.events)}"
            f"{accesses}"
            f"  {state}"
        )
        jupyter = trail.__dict__.get('jupyter')
        if (
            jupyter is not None
            and jupyter.session.is_active
        ):
            servers = jupyter.session.servers
            subscribed = sum(
                server.state == 'subscribed'
                for server in servers.values()
            )
            expected = sum(
                server.state in ('connecting', 'subscribed', 'retrying', 'refused', 'error')
                for server in servers.values()
            )
            counts += f'  jupyter {subscribed}/{expected}'
        row.append(("class:header.counts", counts))
        return row

    def display(
        self,
        path: str | Path,
        directory: bool = False,
    ) -> str:
        # ai: review docstring
        """
        Return a path as the console shows it.

        Paths under the root are relative to it. Other paths are unchanged.

        Args:
            path:
                The path to show.
            directory:
                Whether to add a trailing slash.

        >>> self.display('/home/user/project/a.csv')
        'a.csv'
        >>> self.display('/home/user/Downloads/asset.txt')
        '/home/user/Downloads/asset.txt'
        """
        path = Path(path)
        try:
            text = str(path.relative_to(self.root))
        except ValueError:
            text = str(path)
        if directory:
            text += "/"
        return text

    @staticmethod
    def verb(event: Event) -> str:
        # ai: review docstring
        """
        Return the verb for an event.

        The verb sets the heading colour.

        - AddAssetEvent is `tracked`, or `discovered` if a rule of `.ontrail` took the asset.
        - RemoveAssetEvent is `untracked`.
        - AddDirEvent is `watched`.
        - RemoveDirEvent is `unwatched`.
        - WatchdogEvent uses its `event_type`. This includes an access to a dirasset.
        - JupyterEvent uses its `verb`, or `event` if it has none.
        - Any other event is named after its class.
        """
        if isinstance(event, AddAssetEvent):
            if event.rule is not None:
                return "discovered"
            return "tracked"
        if isinstance(event, RemoveAssetEvent):
            return "untracked"
        if isinstance(event, AddDirEvent):
            return "watched"
        if isinstance(event, RemoveDirEvent):
            return "unwatched"
        if isinstance(event, WatchdogEvent):
            out = event.event_type or "event"
            return out
        if isinstance(event, JupyterEvent):
            out = (
                event.verb
                or 'event'
            )
            return out
        out = (
            type(event).__name__
            .removesuffix("Event")
            .lower()
        )
        return out

    @staticmethod
    def home(path: Path) -> str:
        # ai: review docstring
        """
        Return the path with the home directory shortened to `~`.

        Paths outside the home directory are returned unchanged.

        >>> Renderer.home(Path('/home/user/project'))
        '~/project'
        """
        try:
            return f"~/{path.relative_to(Path.home())}"
        except (RuntimeError, ValueError):
            return str(path)
