from __future__ import annotations

import asyncio
import json
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any
from urllib.parse import urlsplit, urlunsplit
from uuid import uuid4

from tornado.httpclient import AsyncHTTPClient, HTTPRequest
from tornado.websocket import websocket_connect

from trail.jupyter.message import SkipReason
from trail.jupyter.notebook import KernelSessionEvent
from trail.node import Node

if TYPE_CHECKING:
    from tornado.websocket import WebSocketClientConnection

    from trail.asset import Asset
    from trail.jupyter.server import Server
    from trail.jupyter.session import JupyterSession

@dataclass(slots=True, kw_only=True, eq=False)
class _Kernel:
    # ai: review docstring
    """One kernel of a server."""

    # the server running the kernel
    server: Server
    # kernel id
    id: str
    # kernel spec name
    name: str = ''
    # the notebooks and consoles the server says use this kernel
    paths: tuple[str, ...] = ()
    # the paths that name a file, which attaching and detaching are logged for. JupyterLab starts
    # a new notebook's kernel under a placeholder name before the file exists
    documents: tuple[str, ...] = ()
    # the kernel process's message session, which changes when the kernel restarts
    session: str = ''
    # task listening to the channels
    task: asyncio.Task[None] | None = None
    # open channels connection
    socket: WebSocketClientConnection | None = None


class Kernels(Node):
    # ai: review docstring
    """The kernels that a Jupyter session follows. Logs their sessions."""

    _parent: JupyterSession
    # seconds a websocket waits before it connects again
    backoff = 2.0

    def __init__(self, parent: JupyterSession) -> None:
        # ai: review docstring
        """Track kernels and polling tasks for a Jupyter session."""
        super().__init__(parent)
        # kernels by server url and kernel id
        self.data: dict[tuple[str, str], _Kernel] = {}
        # session fetch task, by server url
        self.polls: dict[str, asyncio.Task[None]] = {}

    def refresh(self) -> None:
        # ai: review docstring
        """Fetch the sessions of each subscribed server."""
        for url, server in self._parent.servers.items():
            poll = self.polls.get(url)
            if (
                server.state != 'subscribed'
                or (
                    poll is not None
                    and not poll.done()
                )
            ):
                continue
            coroutine = self._poll(server)
            self.polls[url] = asyncio.create_task(coroutine, name=f'jupyter-sessions-{server.number}')

    async def _poll(self, server: Server) -> None:
        # ai: review docstring
        """Fetch a server's sessions and update the kernels."""
        url = f'{server.json.url}api/sessions'
        request = HTTPRequest(
            url,
            headers=server.headers(),
            follow_redirects=False,
            request_timeout=10,
        )
        try:
            response = await AsyncHTTPClient().fetch(request)
            sessions = json.loads(response.body)
        except Exception:  # noqa: BLE001
            return
        self._update(server, sessions)

    def _update(
            self,
            server: Server,
            sessions: list[dict[str, Any]],
    ) -> None:
        # ai: review docstring
        """
        Match the kernels to the server's sessions, logging notebooks that attach or detach.
        """
        found: dict[str, _Kernel] = {}
        paths: dict[str, list[str]] = {}
        for session in sessions:
            kernel = (
                session.get('kernel')
                or {}
            )
            identifier = kernel.get('id')
            path = session.get('path')
            if (
                not isinstance(identifier, str)
                or not isinstance(path, str)
            ):
                continue
            paths.setdefault(identifier, []).append(path)
            key = (server.json.url, identifier)
            known = self.data.get(key)
            if known is None:
                # an earlier run of Trail may have logged the kernel's sessions already
                known = _Kernel(
                    server=server,
                    id=identifier,
                    name=str(kernel.get('name', '')),
                    documents=self._logged_documents(server, identifier),
                )
            found[identifier] = known
        for identifier, kernel in found.items():
            current = tuple(sorted(paths[identifier]))
            documents = tuple(
                path
                for path in current
                if path in kernel.documents
                or self._is_document(server, path)
            )
            for path in documents:
                if path not in kernel.documents:
                    self._log_session(kernel, 'attached', path)
            for path in kernel.documents:
                if path not in documents:
                    self._log_session(kernel, 'detached', path)
            kernel.paths = current
            kernel.documents = documents
            key = (server.json.url, identifier)
            if key not in self.data:
                self.data[key] = kernel
                self._connect(kernel)
        for key, kernel in list(self.data.items()):
            if (
                key[0] == server.json.url
                and key[1] not in found
            ):
                for path in kernel.documents:
                    self._log_session(kernel, 'detached', path)
                self._drop(key)

    def _logged_documents(
            self,
            server: Server,
            identifier: str,
    ) -> tuple[str, ...]:
        # ai: review docstring
        """
        Return the paths whose last logged session event for a kernel is not a detach.
        """
        verbs: dict[str, str] = {}
        for event in self._trail.events:
            if (
                isinstance(event, KernelSessionEvent)
                and event.server == server.json.url
                and event.kernel_id == identifier
                and event.server_path is not None
            ):
                verbs[event.server_path] = event.verb
        attached = [
            path
            for path, verb in verbs.items()
            if verb != 'detached'
        ]
        out = tuple(sorted(attached))
        return out

    @staticmethod
    def _is_document(
            server: Server,
            path: str,
    ) -> bool:
        # ai: review docstring
        """Whether the path names a file under the server root."""
        located = server.local_path(path)
        is_file = (
            located is not None
            and located.is_file()
        )
        return is_file

    def _connect(self, kernel: _Kernel) -> None:
        # ai: review docstring
        """Start listening to a kernel."""
        coroutine = self._listen(kernel)
        kernel.task = asyncio.create_task(coroutine, name=f'jupyter-kernel-{kernel.id[:8]}')

    async def _listen(self, kernel: _Kernel) -> None:
        # ai: review docstring
        """Listen to a kernel's channels, reconnecting after a drop."""
        server = kernel.server
        parts = urlsplit(server.json.url)
        if parts.scheme == 'https':
            scheme = 'wss'
        else:
            scheme = 'ws'
        path = f'{parts.path}api/kernels/{kernel.id}/channels'
        query = f'session_id={uuid4().hex}'
        url = urlunsplit((scheme, parts.netloc, path, query, ''))
        while self.data.get((server.json.url, kernel.id)) is kernel:
            socket = None
            try:
                request = HTTPRequest(
                    url,
                    headers=server.headers(),
                    follow_redirects=False,
                    connect_timeout=10,
                )
                socket = await websocket_connect(request, max_message_size=64 * 1024 * 1024)
                kernel.socket = socket
                while True:
                    text = await socket.read_message()
                    if text is None:
                        break
                    if isinstance(text, str):
                        self._receive(kernel, text)
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001
                server.counts.skipped[SkipReason.KERNEL_CONNECTION] += 1
            finally:
                if socket is not None:
                    socket.close()
                kernel.socket = None
            await asyncio.sleep(self.backoff)

    def _receive(
            self,
            kernel: _Kernel,
            text: str,
    ) -> None:
        # ai: review docstring
        """Detect a kernel restart from its IOPub messages."""
        try:
            message = json.loads(text)
        except ValueError:
            return
        if not isinstance(message, dict):
            return
        header = (
            message.get('header')
            or {}
        )
        if message.get('channel') != 'iopub':
            return
        session = header.get('session')
        if (
            isinstance(session, str)
            and session != kernel.session
        ):
            if kernel.session:
                for path in kernel.documents:
                    self._log_session(kernel, 'restarted', path)
            kernel.session = session

    def _resolve(
            self,
            kernel: _Kernel,
            path: str | None = None,
    ) -> tuple[str, Asset | None]:
        # ai: review docstring
        """
        Return the absolute path and asset of the notebook a record is about.

        A file in the project that is not tracked yet is scanned.

        Args:
            kernel:
                Kernel the record is about.
            path:
                Notebook path relative to the server root. None uses the kernel's document, if that
                document is its only session.

        Returns:
            `('', None)` if the notebook is unknown or `Server.local_path` rejects the path. The
            asset is None if the file is not tracked.
        """
        if path is None:
            # a kernel names its document only when that document is its one session
            if (
                len(kernel.paths) != 1
                or len(kernel.documents) != 1
            ):
                return '', None
            path = kernel.documents[0]
        located = kernel.server.local_path(path)
        if located is None:
            return '', None
        trail = self._trail
        asset = trail.assets.get(located)
        if (
            asset is None
            and located.is_file()
            and self._parent._parent.is_inside(located.parent)
        ):
            trail.assets.scan(located)
            asset = trail.assets.get(located)
        out = (str(located), asset)
        return out

    def _log_session(
            self,
            kernel: _Kernel,
            verb: str,
            path: str,
    ) -> KernelSessionEvent:
        # ai: review docstring
        """Log a kernel session event."""
        local_path, asset = self._resolve(kernel, path)
        data = {
            'verb': verb,
            'kernel_id': kernel.id,
            'kernel_name': kernel.name,
            'kernel_session': kernel.session,
            'path': path,
        }
        event = KernelSessionEvent(
            data=data,
            server=kernel.server.json.url,
            path=local_path,
        )
        event.entry = asset
        event.apply(self._trail)
        return event

    def _drop(self, key: tuple[str, str]) -> None:
        # ai: review docstring
        """Stop following a kernel."""
        kernel = self.data.pop(key, None)
        if kernel is None:
            return
        if kernel.socket is not None:
            kernel.socket.close()
        if (
            kernel.task is not None
            and not kernel.task.done()
            and not kernel.task.get_loop().is_closed()
        ):
            kernel.task.cancel()

    def close(self) -> None:
        # ai: review docstring
        """Drop every kernel."""
        for key in list(self.data):
            self._drop(key)
        for poll in self.polls.values():
            if (
                not poll.done()
                and not poll.get_loop().is_closed()
            ):
                poll.cancel()
        self.polls.clear()
