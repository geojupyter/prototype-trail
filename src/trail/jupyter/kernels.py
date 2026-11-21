from __future__ import annotations

import asyncio
import json
from collections import OrderedDict
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any
from urllib.parse import urlsplit, urlunsplit
from uuid import uuid4

from tornado.httpclient import AsyncHTTPClient, HTTPRequest
from tornado.websocket import websocket_connect

from trail.jupyter.message import SkipReason
from trail.jupyter.notebook import ExecutionEvent, KernelSessionEvent
from trail.node import Node

if TYPE_CHECKING:
    from tornado.websocket import WebSocketClientConnection

    from trail.asset import Asset
    from trail.jupyter.message import Message
    from trail.jupyter.server import Server
    from trail.jupyter.session import JupyterSession

# message types that carry output
OUTPUTS = ('stream', 'display_data', 'execute_result', 'update_display_data')


def _moment(header: dict[str, Any]) -> datetime:
    # ai: review docstring
    """Return the time of a kernel message, or now if it has no readable date."""
    # the kernel stamps each message. A message without a stamp is dated when it arrives
    value = header.get('date')
    if isinstance(value, str):
        try:
            out = datetime.fromisoformat(value)
        except ValueError:
            pass
        else:
            if out.tzinfo is None:
                out = out.replace(tzinfo=UTC)
            return out
    out = datetime.now(UTC)
    return out


def _history_request(identifier: str) -> str:
    # ai: review docstring
    """
    Return the text of a request for the inputs of the kernel's current session.

    Args:
        identifier:
            Message ID of the request. The reply names it as its parent.
    """
    # the inputs of the kernel's current session, as typed
    header = {
        'msg_id': identifier,
        'msg_type': 'history_request',
        'session': uuid4().hex,
        'username': 'trail',
        'version': '5.3',
        'date': datetime.now(UTC).isoformat(),
    }
    message = {
        'header': header,
        'parent_header': {},
        'metadata': {},
        'content': {
            'output': False,
            'raw': True,
            'hist_access_type': 'range',
            'session': 0,
            'start': 1,
            'stop': None,
        },
        'channel': 'shell',
    }
    out = json.dumps(message)
    return out


@dataclass(frozen=True, slots=True, kw_only=True)
class _Request:
    # ai: review docstring
    """What a page said about one execute request."""

    # kernel the request went to
    kernel_id: str
    # notebook or console that sent it, or None
    document_path: str | None = None
    # cell that sent it, or None
    cell_id: str | None = None


@dataclass(slots=True, kw_only=True, eq=False)
class _Execution:
    # ai: review docstring
    """One execution a kernel is running, built from its messages."""

    # execute request id
    request_id: str
    # when the kernel went busy
    started: datetime
    # the code that ran
    code: str = ''
    # the kernel's execution number
    execution_count: int | None = None
    # when the code arrived
    submitted: datetime | None = None
    # output messages counted by kind
    outputs: dict[str, int] = field(default_factory=dict)
    # the error, or None
    error: dict[str, str] | None = None
    # the started event, once logged
    event: ExecutionEvent | None = None
    # pending call that logs the started event
    timer: asyncio.TimerHandle | None = None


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
    # running executions, by request id
    executions: dict[str, _Execution] = field(default_factory=dict)
    # the id of Trail's own history request, whose reply lists the inputs Trail missed
    history: str = ''
    # task listening to the channels
    task: asyncio.Task[None] | None = None
    # open channels connection
    socket: WebSocketClientConnection | None = None


class Kernels(Node):
    # ai: review docstring
    """
    The kernels that a Jupyter session follows.

    Logs their executions and sessions.
    """

    _parent: JupyterSession
    # seconds a websocket waits before it connects again
    backoff = 2.0
    # seconds a started record waits for the page to name its cell
    wait = 0.5
    # most requests kept
    request_limit = 10000

    def __init__(self, parent: JupyterSession) -> None:
        # ai: review docstring
        """Track kernels and polling tasks for a Jupyter session."""
        super().__init__(parent)
        # kernels by server url and kernel id
        self.data: dict[tuple[str, str], _Kernel] = {}
        # session fetch task, by server url
        self.polls: dict[str, asyncio.Task[None]] = {}
        # page requests by id, oldest first
        self.requests: OrderedDict[str, _Request] = OrderedDict()

    def request(
            self,
            server: Server,
            record: Message,
    ) -> None:
        # ai: review docstring
        """
        Read a message in which a page names the cell and notebook of an execute request.

        Logs the `started` event of the execution if it was waiting for this message.

        Raises:
            TypeError:
                The message has no `object` with a string `request_id` and `kernel_id`.
        """
        obj = record.data.get('object')
        if not isinstance(obj, dict):
            raise TypeError('Expected an object')
        request_id = obj.get('request_id')
        kernel_id = obj.get('kernel_id')
        if (
            not isinstance(request_id, str)
            or not isinstance(kernel_id, str)
        ):
            raise TypeError('Expected a request and a kernel id')
        document_path = obj.get('document_path')
        if not isinstance(document_path, str):
            document_path = None
        cell_id = obj.get('cell_id')
        if not isinstance(cell_id, str):
            cell_id = None
        self.requests[request_id] = _Request(
            kernel_id=kernel_id,
            document_path=document_path,
            cell_id=cell_id,
        )
        while len(self.requests) > self.request_limit:
            self.requests.popitem(last=False)
        record.path = (
            document_path
            or ''
        )
        kernel = self.data.get((server.json.url, kernel_id))
        if kernel is None:
            return
        execution = kernel.executions.get(request_id)
        if (
            execution is not None
            and execution.submitted is not None
        ):
            self._start(kernel, execution)
    # no: The checks are unnecessary. We only get strings or None. We only receive messages fro Jupyter
    #   You can simplify this and just use explicit getitem or get() or optiona lfields.
    # no: start() is misleading; let's do `get_start()` instead.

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
                # ask for the inputs that ran before Trail was listening
                kernel.history = uuid4().hex
                socket.write_message(_history_request(kernel.history))
                while True:
                    text = await socket.read_message()
                    if text is None:
                        break
                    # a binary frame carries buffers, such as a widget's, and no execution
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
    ) -> ExecutionEvent | None:
        # ai: review docstring
        """
        Read one kernel message.

        Returns:
            The `started`, `completed` or `errored` event that the message logged, or None.
        """
        try:
            message = json.loads(text)
        except ValueError:
            return None
        if not isinstance(message, dict):
            return None
        header = (
            message.get('header')
            or {}
        )
        parent = (
            message.get('parent_header')
            or {}
        )
        if (
            message.get('channel') == 'shell'
            and header.get('msg_type') == 'history_reply'
            and kernel.history
            and parent.get('msg_id') == kernel.history
        ):
            kernel.history = ''
            self._recover(kernel, message)
            return None
        if message.get('channel') != 'iopub':
            return None
        session = header.get('session')
        if (
            isinstance(session, str)
            and session != kernel.session
        ):
            if kernel.session:
                for path in kernel.documents:
                    self._log_session(kernel, 'restarted', path)
                kernel.executions.clear()
            kernel.session = session
        if parent.get('msg_type') != 'execute_request':
            return None
        request_id = parent.get('msg_id')
        if not isinstance(request_id, str):
            return None
        kind = header.get('msg_type')
        content = (
            message.get('content')
            or {}
        )
        at = _moment(header)
        execution = kernel.executions.get(request_id)
        if execution is None:
            # an execution whose start was missed is not logged
            if (
                kind != 'status'
                or content.get('execution_state') != 'busy'
            ):
                return None
            execution = _Execution(request_id=request_id, started=at)
            kernel.executions[request_id] = execution
            return None
        if kind == 'execute_input':
            execution.code = str(content.get('code', ''))
            count = content.get('execution_count')
            if type(count) is int:
                execution.execution_count = count
            execution.submitted = at
            if request_id in self.requests:
                out = self._start(kernel, execution)
                return out
            # the page's message about the request may still be on its way
            try:
                loop = asyncio.get_running_loop()
            except RuntimeError:
                out = self._start(kernel, execution)
                return out
            execution.timer = loop.call_later(self.wait, self._start, kernel, execution)
            return None
        if kind in OUTPUTS:
            execution.outputs[kind] = execution.outputs.get(kind, 0) + 1
            return None
        if kind == 'error':
            execution.error = {
                'ename': str(content.get('ename', '')),
                'evalue': str(content.get('evalue', '')),
            }
            return None
        if (
            kind == 'status'
            and content.get('execution_state') == 'idle'
        ):
            del kernel.executions[request_id]
            if execution.submitted is None:
                return None
            self._start(kernel, execution)
            if execution.error is None:
                verb = 'completed'
            else:
                verb = 'errored'
            out = self._log(kernel, execution, verb, at)
            return out
        return None

    def _recover(
            self,
            kernel: _Kernel,
            reply: dict[str, Any],
    ) -> list[ExecutionEvent]:
        # ai: review docstring
        """
        Log the inputs a kernel ran while Trail was not listening.

        Skips inputs that are already logged or still running.

        Returns:
            The `recovered` events that were logged.
        """
        # history keeps no time, outcome, notebook or cell. The kernel's current documents are
        # kept as context, but they do not show which one ran an input
        session = (
            reply.get('header')
            or {}
        ).get('session')
        entries = (
            (
                reply.get('content')
                or {}
            ).get('history')
            or []
        )
        if not isinstance(session, str):
            return []
        logged = {
            event.execution_count
            for event in self._trail.events
            if isinstance(event, ExecutionEvent)
            and event.data.get('kernel_session') == session
        }
        running = {
            execution.execution_count
            for execution in kernel.executions.values()
        }
        recovered = []
        for entry in entries:
            if (
                not isinstance(entry, list)
                or len(entry) < 3
                or type(entry[1]) is not int
            ):
                continue
            count = entry[1]
            if (
                count in logged
                or count in running
            ):
                continue
            data = {
                'verb': 'recovered',
                'kernel_id': kernel.id,
                'kernel_session': session,
                'request_id': None,
                'execution_count': count,
                'code': str(entry[2]),
                'paths': list(kernel.paths),
                'cell_id': None,
            }
            event = ExecutionEvent(
                data=data,
                server=kernel.server.json.url,
            )
            event.apply(self._trail)
            recovered.append(event)
        return recovered

    def _start(
            self,
            kernel: _Kernel,
            execution: _Execution,
    ) -> ExecutionEvent | None:
        # ai: review docstring
        """
        Log the `started` event of an execution, once.

        Returns:
            The event, or None if it was logged before or the code has not arrived.
        """
        if execution.timer is not None:
            execution.timer.cancel()
            execution.timer = None
        if (
            execution.event is not None
            or execution.submitted is None
        ):
            return None
        out = self._log(kernel, execution, 'started', execution.submitted)
        execution.event = out
        return out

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

    def _log(
            self,
            kernel: _Kernel,
            execution: _Execution,
            verb: str,
            at: datetime,
    ) -> ExecutionEvent:
        # ai: review docstring
        """Log an execution event at the given time."""
        # the page that sent the request names its document, even on a kernel shared by several
        request = self.requests.get(execution.request_id)
        if (
            request is not None
            and request.document_path
        ):
            local_path, asset = self._resolve(kernel, request.document_path)
        else:
            local_path, asset = self._resolve(kernel)
        data: dict[str, Any] = {
            'verb': verb,
            'kernel_id': kernel.id,
            'kernel_session': kernel.session,
            'request_id': execution.request_id,
            'execution_count': execution.execution_count,
            'code': execution.code,
            'paths': list(kernel.paths),
            'started_at': execution.started.isoformat(),
        }
        if request is not None:
            data['cell_id'] = request.cell_id
            data['document_path'] = request.document_path
        if verb != 'started':
            data['ended_at'] = at.isoformat()
            data['outputs'] = dict(execution.outputs)
            data['error'] = execution.error
            if execution.event is not None:
                data['started_id'] = execution.event.id
        event = ExecutionEvent(
            data=data,
            server=kernel.server.json.url,
            path=local_path,
            timestamp=at,
        )
        event.entry = asset
        event.apply(self._trail)
        return event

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
        for execution in kernel.executions.values():
            if execution.timer is not None:
                execution.timer.cancel()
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
