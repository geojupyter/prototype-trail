from __future__ import annotations

import warnings
from collections.abc import Callable
from functools import cached_property
from pathlib import Path
from typing import TYPE_CHECKING

from trail.jupyter.page import DocumentEvent, ModeEvent, PageEvent
from trail.jupyter.server import JSON, JSONs, Secret, normalize_url
from trail.jupyter.session import JupyterSession
from trail.node import Node

if TYPE_CHECKING:
    from trail.event import Events
    from trail.jupyter.message import Message
    from trail.trail import Trail


class Jupyter(Node):
    # ai: review docstring
    """
    Discovery of Jupyter servers and configuration of the session that listens to them.
    """

    # called with status text, such as a server's state change
    on_notice: Callable[[str], None] | None = None
    # called with each message a server keeps
    on_message: Callable[[Message], None] | None = None

    def __init__(self, parent: Trail) -> None:
        """Create the session owned by this instance."""
        super().__init__(parent)
        # session that listens to the servers
        self._session = JupyterSession(self)

    @property
    def session(self) -> JupyterSession:
        """The current session, whether or not it has started."""
        return self._session

    @session.deleter
    def session(self) -> None:
        """Close the current session and replace it with a fresh one."""
        self._session.close()
        self._session = JupyterSession(self)

    @cached_property
    def jsons(self) -> JSONs:
        """Runtime files of the servers on this machine."""
        out = JSONs()
        return out

    @cached_property
    def manual(self) -> dict[str, JSON]:
        # ai: review docstring
        """Servers added with `connect`, by URL."""
        out = {}
        return out

    @cached_property
    def disconnected(self) -> set[str]:
        """URLs excluded from automatic reconnection."""
        out = set()
        return out

    def connect(
            self,
            *,
            url: str,
            token: str,
            root: str | Path,
    ) -> None:
        # ai: review docstring
        """
        Add a server that Trail cannot find itself, such as one in a container.

        Args:
            url:
                Server's base URL, including any base path.
            token:
                Server's authentication token. Pass an empty string if no token is needed.
            root:
                Server's document root as seen by Trail. Trail resolves relative document paths
                against it.

        Raises:
            ValueError:
                `url` is not an HTTP(S) URL, or has credentials, a query or a fragment.
        """
        info = JSON(url=url, token=Secret(token), root=Path(root))
        self.manual[info.url] = info
        self.disconnected.discard(info.url)
        server = self.session.servers.data.get(info.url)
        if server is not None:
            server.close('available')
        self.session.servers.refresh()

    def disconnect(self, url: str) -> None:
        # ai: review docstring
        """
        Stop listening to a server.

        Raises:
            ValueError:
                `url` is not a valid HTTP(S) server URL.
        """
        url = normalize_url(url)
        self.disconnected.add(url)
        server = self.session.servers.data.get(url)
        if server is not None:
            server.close()

    def overlaps(self, root: Path) -> bool:
        # ai: review docstring
        """Whether a server rooted at `root` can name a file that Trail tracks."""
        out = any(
            root == entry.path
            or entry.path.is_relative_to(root)
            or (
                entry.is_recursive
                and root.is_relative_to(entry.path)
            )
            for entry in self._trail.dirs
        )
        if not out:
            out = any(
                asset.path.is_relative_to(root)
                for asset in self._trail.assets
            )
        return out

    def is_inside(self, folder: Path) -> bool:
        # ai: review docstring
        """Whether files in `folder` belong to the project."""
        out = any(
            folder == entry.path
            or (
                entry.is_recursive
                and folder.is_relative_to(entry.path)
            )
            for entry in self._trail.dirs
        )
        return out

    def focus(
            self,
            *,
            server: str,
            frontend_id: str,
    ) -> Events:
        # ai: review docstring
        """
        Return the focus and tool events of one browser page, in the order the page sent them.

        Args:
            server:
                Base URL of the server that reported the events.
            frontend_id:
                ID of the browser page.

        Returns:
            Events without a sequence number come last, ordered by time.

        Raises:
            ValueError:
                `server` is not a valid HTTP(S) server URL.
        """
        url = normalize_url(server)
        events = [
            event
            for event in self._trail.events
            if (
                (
                    isinstance(event, ModeEvent)
                    or (
                        isinstance(event, DocumentEvent)
                        and event.is_focus
                    )
                )
                and event.server == url
                and event.frontend_id == frontend_id
            )
        ]

        def order(event: PageEvent) -> tuple[bool, int, object]:
            sequence = event.focus_seq
            if type(sequence) is int:
                out = (False, sequence, event.timestamp)
            else:
                out = (True, 0, event.timestamp)
            return out

        # page order can differ from arrival order across document streams
        events.sort(key=order)
        keys = [
            event.id
            for event in events
        ]
        out = self._trail.events.select.subset(keys)
        return out

    def notice(self, text: str) -> None:
        # ai: review docstring
        """Pass status text to `on_notice`. A failing callback only warns."""
        if self.on_notice is not None:
            try:
                self.on_notice(text)
            except Exception:  # noqa: BLE001
                warnings.warn('Jupyter notice callback failed', stacklevel=2)

    def message(self, message: Message) -> None:
        # ai: review docstring
        """Pass a kept message to `on_message`. A failing callback only warns."""
        if self.on_message is not None:
            try:
                self.on_message(message)
            except Exception:  # noqa: BLE001
                warnings.warn('Jupyter message callback failed', stacklevel=2)

    def __repr__(self) -> str:
        """Show the servers known to the current session."""
        out = repr(self.session.servers)
        return out
