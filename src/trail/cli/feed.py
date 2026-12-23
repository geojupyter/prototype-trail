from __future__ import annotations

from collections.abc import Iterable
from datetime import date
from functools import cached_property
from typing import Final

from prompt_toolkit.formatted_text import FormattedText, StyleAndTextTuples
from prompt_toolkit.shortcuts import print_formatted_text

from trail.cli.command import Query
from trail.cli.node import Node
from trail.cli.theme import PROMPT, STYLE
from trail.event import Event

# what `extend` replaces in a row's text: a newline with a space, a tab with four spaces
FLAT: Final = str.maketrans({"\n": " ", "\t": "    "})


class Feed(Node):
    # ai: review docstring
    """
    The console's scrollback.

    Rows arrive already rendered, are printed once and are never redrawn. Only the last `limit`
    rows are kept in `rows`. This bounds memory.
    """

    # rows retained before the head of the feed is discarded
    limit = 2000
    # the date of the last row written, so a change of day is announced once
    day: date | None = None
    # how that change is announced
    day_format = "%A %d %B %Y"
    expression = ""

    @cached_property
    def rows(self) -> list[StyleAndTextTuples]:
        # ai: review docstring
        """The rows printed so far, at most `limit` of them."""
        return []

    def write(
        self,
        events: Iterable[Event],
        start: int = 0,
    ) -> None:
        # ai: review docstring
        """
        Print `events`, with a date row whenever the day changes.

        Events that the filter in `expression` excludes are skipped.

        Args:
            events:
                The events, in log order.
            start:
                The position of the first event in the log. Records are numbered from it, and each
                shows its position in the log, not in this batch.

        Thursday 01 October 2026
        0. AddAssetEvent
            id: 7960adcac6b04dbb98cf1ed8562f7d6f
        """
        selected = None
        if self.expression:
            query = Query(self._trail.events, self._console.root)
            try:
                selected = query(self.expression)
            except (TypeError, ValueError) as error:
                self.error(f"feed: {error}")
                return
        rows: list[StyleAndTextTuples] = []
        for position, event in enumerate(events, start):
            if selected is not None and event.id not in selected:
                continue
            local = event.timestamp.astimezone()
            if local.date() != self.day:
                self.day = local.date()
                rows.append(self._renderer.day_row(local, self.day_format))
            try:
                rows.extend(self._renderer.render(event, position))
            except Exception:  # noqa: BLE001
                rows.append([('class:error', f'Could not render event {event.id}')])
        self.extend(rows)

    def extend(self, rows: Iterable[StyleAndTextTuples]) -> None:
        # ai: review docstring
        """
        Print `rows` and keep them, dropping the oldest past `limit`.

        Each row stays on one line: newlines become spaces. Tabs become four spaces.
        """
        appended = []
        for row in rows:
            flattened = [
                (style, text.translate(FLAT))
                for style, text, *_ in row
            ]
            appended.append(flattened)
        if not appended:
            return
        self.rows.extend(appended)
        overflow = len(self.rows) - self.limit
        if overflow > 0:
            del self.rows[:overflow]
        self.show(appended)

    def show(self, rows: list[StyleAndTextTuples]) -> None:
        """Print the rows as ordinary terminal output, in a single write."""
        # one write for the whole batch, since the bar below is erased and redrawn around
        # every write: a burst of events then costs one redraw rather than one per line
        fragments: StyleAndTextTuples = []
        for index, row in enumerate(rows):
            if index:
                fragments.append(("", "\n"))
            fragments.extend(row)
        print_formatted_text(FormattedText(fragments), style=STYLE)

    def append(self, row: StyleAndTextTuples) -> None:
        self.extend([row])

    def echo(self, text: str) -> None:
        """Print a submitted command line with its prompt."""
        self.append([("class:echo.prompt", PROMPT), ("class:echo", text)])

    def blank(self) -> None:
        self.append([])

    def info(self, text: str) -> None:
        self.append([("class:info", text)])

    def error(self, text: str) -> None:
        self.append([("class:error", text)])

    def clear(self) -> None:
        # ai: review docstring
        """
        Forget the printed rows and the current date.

        The next event then gets a date row.
        """
        self.rows.clear()
        self.day = None
