from __future__ import annotations

from collections.abc import Sequence
from functools import cached_property
from importlib.resources.abc import Traversable
from pathlib import Path
from typing import Final

from prompt_toolkit import print_formatted_text
from prompt_toolkit.application import Application, get_app
from prompt_toolkit.buffer import Buffer
from prompt_toolkit.filters import Condition, has_completions
from prompt_toolkit.formatted_text import FormattedText, StyleAndTextTuples
from prompt_toolkit.key_binding import KeyBindings, merge_key_bindings
from prompt_toolkit.key_binding.key_processor import KeyPressEvent
from prompt_toolkit.keys import Keys
from prompt_toolkit.layout import (
    BufferControl,
    CompletionsMenu,
    ConditionalContainer,
    Dimension,
    Float,
    FloatContainer,
    FormattedTextControl,
    HSplit,
    Layout,
    VSplit,
    Window,
)
from prompt_toolkit.layout.processors import BeforeInput

from trail import fmt
from trail.cli.console import Console
from trail.cli.render import Renderer
from trail.cli.rule_completion import Paths
from trail.cli.theme import STYLE
from trail.ontrail import PRESETS, OnTrail
from trail.rule import Rule
from trail.trail import Trail

__all__ = [
    "Paths",
    "Picker",
    "init",
    "offer",
]

WEBSITE: Final = "https://geojupyter.github.io/trail"
DEFAULT_PRESET: Final = "default"


def say(
        text: str,
        style: str = "",
) -> None:
    """Print one line of the walkthrough in a `STYLE` class."""
    print_formatted_text(FormattedText([(style, text)]), style=STYLE)


def hint(*lines: str) -> None:
    """
    Print each line as a dim bullet under a question.

      - You can always edit the `.ontrail` text file afterward.
    """
    for line in lines:
        say(f"  - {line}", "class:info")


def tabbing() -> KeyBindings:
    # ai: review docstring
    """
    Return key bindings that make <TAB> accept a completion instead of cycling.

    <TAB> accepts the highlighted completion, or the first one. Accepting a directory then
    completes its contents, like a shell.
    """
    bindings = KeyBindings()

    @bindings.add("tab", filter=has_completions)
    def _take(event: KeyPressEvent) -> None:
        buffer = event.current_buffer
        state = buffer.complete_state
        completion = state.current_completion
        if completion is None:
            completion = state.completions[0]
        buffer.apply_completion(completion)
        if completion.text.endswith("/"):
            buffer.start_completion(select_first=False)

    return bindings


class Picker:
    # ai: review docstring
    """
    The picker of the preset that a new `.ontrail` starts from.

    The presets are listed on the left, with a preview of the selected one on the right. Typing a
    path previews a file of the user's own instead. A file longer than the preview is cut off.

    - <UP> and <DOWN> move through the list.
    - <ENTER> chooses the previewed file.
    - <ESCAPE> chooses none.
    """

    # terminal rows left to the question and its hints above the picker
    margin = 14

    def __init__(
        self,
        options: Sequence[tuple[str, Traversable]],
        root: Path,
    ) -> None:
        self.options = options
        self.root = root
        self.index = 0
        self.error = ""

    @cached_property
    def buffer(self) -> Buffer:
        # ai: review docstring
        """The path input below the list. Editing it clears any error."""
        completer = Paths(
            expanduser=True,
            get_paths=lambda: [str(self.root)],
        )
        return Buffer(
            completer=completer,
            multiline=False,
            on_text_changed=self._changed,
        )

    def _changed(self, buffer: Buffer) -> None:
        self.error = ""

    @property
    def typed(self) -> str:
        return self.buffer.text.strip()

    @property
    def custom(self) -> Path | None:
        # ai: review docstring
        """
        The file of rules at the typed path, or None if there is none.

        A directory means the `.ontrail` file inside it.
        """
        try:
            path = (self.root / Path(self.typed).expanduser()).resolve()
            if path.is_dir():
                path = path / ".ontrail"
            if path.is_file():
                return path
        except (RuntimeError, ValueError):
            pass
        return None

    @property
    def source(self) -> Traversable | None:
        # ai: review docstring
        """
        The file to preview, or None if there is none.

        This is the file at the typed path if a path is typed, otherwise the selected file in the
        list.
        """
        if self.typed:
            return self.custom
        if not self.options:
            return None
        return self.options[self.index][1]

    def scroll(self, step: int) -> None:
        """Move the list selection by `step`."""
        # the first press after typing gives the listing back rather than moving through it
        if self.buffer.text:
            self.buffer.text = ""
            return
        self.index = max(0, min(len(self.options) - 1, self.index + step))

    def accept(self) -> tuple[str, list[str]] | None:
        # ai: review docstring
        """
        Return the label and lines of the previewed file.

        The label is the preset name, or the path of a typed file.

        Returns:
            The label and lines, or None if there is no file or it cannot be read. Returning None
            also sets `error`.
        """
        source = self.source
        if source is None:
            if self.typed:
                self.error = f"no file at {self.typed}"
            else:
                self.error = "type a path, or press <ESCAPE> to go without"
            return None
        try:
            lines = source.read_text(encoding="utf-8").splitlines()
        except (OSError, UnicodeDecodeError) as error:
            self.error = str(error)
            return None
        if self.typed:
            label = Renderer.home(Path(str(source)))
        else:
            label = self.options[self.index][0]
        return label, lines

    def style(self, line: str) -> str:
        # ai: review docstring
        """
        Return the style for one line of a file of rules.

        Comments and blank lines are `info`, invalid lines are `error`, and rules are `kind`.
        """
        stripped = line.strip()
        if (
            not stripped
            or stripped.startswith("#")
        ):
            return "class:info"
        if Rule(stripped).kind(self.root) == "invalid":
            return "class:error"
        return "class:kind"

    def _listing(self) -> StyleAndTextTuples:
        # ai: review docstring
        """
        Return the list of presets with the selected one highlighted.

        The highlight is hidden while a path is typed.
        """
        out: StyleAndTextTuples = []
        for index, (label, _) in enumerate(self.options):
            if index:
                out.append(("", "\n"))
            if (
                index == self.index
                and not self.typed
            ):
                # scrolls the window to the cursor once there are more files than rows
                out.append(("[SetCursorPosition]", ""))
                out.append(("class:selected-option", f"  > {label}"))
            else:
                out.append(("", f"    {label}"))
        return out

    def _content(self) -> list[tuple[str, str]]:
        # ai: review docstring
        """
        Return the previewed file as (style, text) rows.

        Returns:
            One row per line, or a single message row if the file is missing, empty, or cannot be
            read.
        """
        source = self.source
        if source is None:
            return [("class:info", "no file at this path")]
        try:
            lines = source.read_text(encoding="utf-8").splitlines()
        except (OSError, UnicodeDecodeError) as error:
            return [("class:error", str(error))]
        if not lines:
            return [("class:info", "empty")]
        out = [
            (self.style(line), line)
            for line in lines
        ]
        return out

    def _preview(self) -> StyleAndTextTuples:
        # ai: review docstring
        """
        Return as much of the top of the file as fits.

        A longer file ends with a count of the lines cut off.
        """
        rows = self._content()
        viewport = self.viewport
        if len(rows) > viewport:
            hidden = len(rows) - viewport + 1
            shown = rows[:viewport - 1]
            shown.append(("class:info", f"… {hidden} more lines"))
        else:
            shown = rows
        # padded to the viewport, so that the rule down the side runs the full height
        shown.extend(
            ("", "")
            for _ in range(viewport - len(shown))
        )
        out: StyleAndTextTuples = []
        for index, (style, text) in enumerate(shown):
            if index:
                out.append(("", "\n"))
            out.append(("class:info", " │ "))
            out.append((style, text))
        return out

    @cached_property
    def depth(self) -> int:
        # ai: review docstring
        """The line count of the longest bundled file, or the file count if larger."""
        out = len(self.options)
        for _, source in self.options:
            try:
                count = len(source.read_text(encoding="utf-8").splitlines())
            except (OSError, UnicodeDecodeError):
                continue
            out = max(out, count)
        return out

    @property
    def viewport(self) -> int:
        # ai: review docstring
        """
        The height of the list and the preview.

        It fits the longest file to keep the picker from resizing while moving through the list. It
        never exceeds the terminal rows left below the question.
        """
        longest = max(self.depth, len(self._content()))
        rows = get_app().output.get_size().rows
        return max(1, min(longest, rows - self.margin))

    @cached_property
    def layout(self) -> Layout:
        # ai: review docstring
        """
        The layout of the picker.

        The list and the preview sit side by side, with the path input and any error below them. The
        completion menu floats at the cursor.
        """
        labels = [
            len(label)
            for label, _ in self.options
        ]
        width = max(labels, default=0)
        # an inline application is handed every row below the cursor; neither of these may
        # take more than its content, or the picker fills the terminal
        listing = Window(
            FormattedTextControl(self._listing),
            width=width + 4,
            height=lambda: Dimension(max=self.viewport),
            dont_extend_height=True,
        )
        preview = Window(
            FormattedTextControl(self._preview),
            height=lambda: Dimension(max=self.viewport),
            wrap_lines=False,
            dont_extend_height=True,
        )
        body = VSplit([listing, preview])
        prompt = BeforeInput("  path: ", style="class:info")
        control = BufferControl(self.buffer, input_processors=[prompt])
        field = Window(control, height=1)
        message = Window(
            FormattedTextControl(lambda: [("class:error", f"  {self.error}")]),
            height=1,
        )
        error = ConditionalContainer(
            message,
            filter=Condition(lambda: bool(self.error)),
        )
        menu = Float(
            xcursor=True,
            ycursor=True,
            content=CompletionsMenu(max_height=8, scroll_offset=1),
        )
        container = FloatContainer(
            HSplit([body, field, error]),
            floats=[menu],
        )
        return Layout(container, focused_element=field)

    @cached_property
    def bindings(self) -> KeyBindings:
        # ai: review docstring
        """
        The key bindings of the picker.

        While the completion menu is open, <ENTER> keeps the completion and <ESCAPE> reverts it.
        Ctrl-C aborts `init`. So does Ctrl-D when the path input is empty.
        """
        bindings = KeyBindings()
        idle = ~has_completions
        empty = Condition(lambda: not self.buffer.text)

        @bindings.add("up", filter=idle)
        def _up(event: KeyPressEvent) -> None:
            self.scroll(-1)

        @bindings.add("down", filter=idle)
        def _down(event: KeyPressEvent) -> None:
            self.scroll(1)

        # a completion under the cursor already stands in the buffer; enter keeps it
        @bindings.add("enter", filter=has_completions)
        def _keep(event: KeyPressEvent) -> None:
            event.current_buffer.complete_state = None

        # and escape takes it back, rather than turning every preset down
        @bindings.add("escape", filter=has_completions, eager=True)
        def _revert(event: KeyPressEvent) -> None:
            event.current_buffer.cancel_completion()

        @bindings.add("enter", filter=idle)
        def _accept(event: KeyPressEvent) -> None:
            chosen = self.accept()
            if chosen is not None:
                event.app.exit(result=chosen)

        @bindings.add("escape", filter=idle, eager=True)
        def _reject(event: KeyPressEvent) -> None:
            event.app.exit(result=None)

        @bindings.add("c-c")
        def _interrupt(event: KeyPressEvent) -> None:
            event.app.exit(exception=KeyboardInterrupt, style="class:aborting")

        @bindings.add("c-d", filter=empty)
        def _end(event: KeyPressEvent) -> None:
            event.app.exit(exception=EOFError, style="class:aborting")

        @bindings.add(Keys.BracketedPaste)
        def _paste(event: KeyPressEvent) -> None:
            event.current_buffer.insert_text(Console.pasted(event.data))

        return bindings

    @cached_property
    def application(self) -> Application[tuple[str, list[str]] | None]:
        # ai: review docstring
        """
        The Application of the picker.

        It is erased when it exits. Only the line `init` prints about the choice remains.

          rules from ~/Downloads/geospatial.txt
        """
        return Application(
            layout=self.layout,
            key_bindings=merge_key_bindings([self.bindings, tabbing()]),
            style=STYLE,
            erase_when_done=True,
        )

    def run(self) -> tuple[str, list[str]] | None:
        # ai: review docstring
        """
        Run the picker.

        Returns:
            The label and lines of the chosen file, or None if every preset was turned down.

        Raises:
            KeyboardInterrupt:
                Ctrl-C was pressed.
            EOFError:
                Ctrl-D was pressed while the path input was empty.
        """
        return self.application.run()


def offer() -> list[tuple[str, Traversable]]:
    # ai: review docstring
    """Return the presets for the picker, with the default first."""
    names = sorted(
        OnTrail.available(),
        key=lambda name: (name != DEFAULT_PRESET, name),
    )
    out: list[tuple[str, Traversable]] = [
        (name, PRESETS / f"{name}.txt")
        for name in names
    ]
    return out


def startup(trail: Trail) -> None:
    # ai: review docstring
    """
    Do nothing, as a placeholder for running `trail` in the background on login.

    It is not asked about or implemented yet.
    """


def init(root: Path) -> Trail:
    # ai: review docstring
    """
    Walk the user through starting a Trail, or re-initializing one.

    Nothing is written until every question is answered. An interrupt leaves the project
    untouched. Re-initializing rewrites `.ontrail` and tracks what the new rules take.
    `.offtrail`, the log and everything already tracked are kept.

    Args:
        root:
            The project directory. If it is inside a Trail, that Trail is re-initialized.
            Relative paths that the user types are read from it.

    Raises:
        KeyboardInterrupt:
            Ctrl-C was pressed.
        EOFError:
            Ctrl-D was pressed while the path input was empty.

    Trail started in ~/project 🌲
      ontrail: ./ *.csv *.txt *.json
      offtrail: .*
      tracked: 2 assets in 1 dir
    """
    existing = Trail.locate(root)
    if existing is None:
        home = root
    else:
        home = existing.parent

    say("")
    say("🌲 Welcome to Trail! 🌳", "bold")
    say("")
    say("Trail leaves breadcrumbs along your data journey: the interactions git never sees,")
    say("such as opening a dataset, viewing it on a map, or carrying it between tools, so you")
    say("can retrace your project's steps.")
    say(f"Read more at {WEBSITE}", "class:info")
    say("")
    say("🎒 Let's start a Trail! 🥾", "bold")
    if existing is not None:
        say(f"Re-initializing the Trail at {Renderer.home(home)}", "class:info")
    say("")

    path = home / ".ontrail"
    say(".ontrail says which folders to check and which files to automatically track in them. 🪧", "bold")
    hint(
        "A line ending in `/` is a folder to track.",
        "A line with an extension like `*.csv` tracks those files in the tracked folders.",
        "A combination e.g. `data/*.png` tracks extensions under specific folders.",
        "A line starting with `!` e.g. `!requirements.txt` excludes that pattern from tracking.",
        "A line with `./` tracks the project directory itself.",
    )
    say("")
    say(".offtrail excludes paths from automatic tracking before .ontrail is checked. 🚧", "bold")
    hint(
        "It starts with `.*`, which skips dotfiles and hidden folders such as `.git`.",
        "Its lines are written as in .ontrail, and win over it.",
        "A line starting with `!` e.g. `!.env` hands a path back to .ontrail.",
    )
    say("")
    say("Let's pick a preset for .ontrail to start from 🪨:", "bold")
    hint(
        "<UP> and <DOWN> to browse presets.",
        "<ENTER> to choose one.",
        "Enter a path to start from a file of your own.",
        "<ESCAPE> to start with no rules.",
    )
    say("")
    picker = Picker(offer(), root)
    chosen = picker.run()
    if chosen is None:
        lines = []
        say("  no rules", "class:kind")
    else:
        lines = chosen[1]
        say(f"  rules from {chosen[0]}", "class:kind")
    imported = picker.custom not in (None, path)
    say("")

    # `trail` on startup is asked here once `startup` is implemented

    text = "".join(
        f"{line}\n"
        for line in lines
    )
    path.write_text(text, encoding="utf-8")
    # opening the Trail scans for what the rules take; naming .trail itself opens the
    # directory chosen, even nested in another Trail
    trail = Trail(home / ".trail", ontrail=None)
    # the anchored lines of a file from elsewhere were written for the project it came from,
    # so the warnings name each one
    trail.ontrail.imported = imported

    say(f"Trail started in {Renderer.home(home)} 🌲", "bold")
    say(f"  ontrail: {' '.join(trail.ontrail) or 'none'}", "class:info")
    say(f"  offtrail: {' '.join(trail.offtrail) or 'none'}", "class:info")
    assets = fmt.plural(len(trail.assets), "asset")
    dirs = fmt.plural(len(trail.dirs), "dir")
    say(f"  tracked: {assets} in {dirs}", "class:info")
    for warning in (*trail.ontrail.warnings, *trail.offtrail.warnings):
        say(f"  {warning}", "class:error")
    say(f"Edit .ontrail and .offtrail in {Renderer.home(home)} to change the rules.")
    say("")
    return trail
