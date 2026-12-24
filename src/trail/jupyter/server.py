from __future__ import annotations

import asyncio
import json
import ssl
from collections import Counter
from collections.abc import Iterator, Mapping
from dataclasses import dataclass, field
from functools import cached_property
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING, Literal
from urllib.parse import urlsplit, urlunsplit

import psutil
from jupyter_core.paths import jupyter_runtime_dir
from tornado.httpclient import HTTPClientError, HTTPRequest
from tornado.websocket import websocket_connect

from trail import fmt
from trail.details import Detailed
from trail.jupyter.message import Message, Messages, SkipReason

if TYPE_CHECKING:
    from tornado.websocket import WebSocketClientConnection

    from trail.asset import Asset
    from trail.jupyter.session import JupyterSession

# connection state of a server's event feed
State = Literal[
    # found but not subscribed, often because the server is not eligible
    'available',
    # opening the feed connection
    'connecting',
    # connected and receiving messages
    'subscribed',
    # connection failed or closed, waiting to reconnect
    'retrying',
    # server rejected the token, a redirect or TLS verification failed
    'refused',
    # server has no event feed
    'unsupported',
    # an unexpected error ended the subscription
    'error',
    # closed by disconnect
    'disconnected',
    # runtime file or process is gone, or the session ended
    'stopped',
]


def normalize_url(url: str) -> str:
    # ai: review docstring
    """
    Normalize an HTTP(S) URL for use as a server key.

    Returns:
        The URL, with its path ending in one slash.

    Raises:
        ValueError:
            `url` is not an HTTP(S) URL with a host, or has credentials, a query or a fragment.
    """
    parts = urlsplit(url)
    if (
        parts.scheme not in ('http', 'https')
        or not parts.hostname
        or parts.username is not None
        or parts.password is not None
        or parts.query
        or parts.fragment
    ):
        raise ValueError('Use an HTTP(S) server URL without credentials, query or fragment')
    out = urlunsplit((parts.scheme, parts.netloc, parts.path.rstrip('/') + '/', '', ''))
    return out


class Secret:
    """A token that is hidden in reprs and cannot be pickled."""

    __slots__ = ('value',)

    def __init__(self, value: str) -> None:
        """Hold a token for authenticating requests."""
        # token text, or empty if the server needs none
        self.value = value

    def __repr__(self) -> str:
        """Display a placeholder that hides the token."""
        return '<secret>'

    def __reduce__(self) -> None:
        """Raise TypeError to prevent the token from being pickled."""
        raise TypeError('Tokens cannot be pickled')


@dataclass(frozen=True, slots=True, kw_only=True)
class JSON:
    # ai: review docstring
    """Connection details of a Jupyter server, from its runtime file or `connect`."""

    # normalized base URL of the server
    url: str
    # absolute folder the server serves files from
    root: Path
    # token for authenticating requests
    token: Secret = field(repr=False, compare=False)
    # runtime file the details came from, or None for a server added with connect
    path: Path | None = None
    # process id of the server, from the runtime file
    pid: int | None = None
    # modification time of the runtime file, in seconds since the epoch
    mtime: float = 0.0
    # whether the server is protected by a password
    is_password_protected: bool = False

    def __post_init__(self) -> None:
        # ai: review docstring
        """
        Normalize the URL and resolve the server root.

        Raises:
            ValueError:
                `url` is not a valid HTTP(S) server URL.
        """
        object.__setattr__(self, 'url', normalize_url(self.url))
        root = (
            Path(self.root)
            .expanduser()
            .resolve()
        )
        object.__setattr__(self, 'root', root)

    @property
    def is_running(self) -> bool:
        # ai: review docstring
        """
        Whether the server process is alive.

        Always True for a server added with `connect`. False if:

        - the runtime file has no valid PID
        - the process has exited, is a zombie or cannot be inspected
        - the PID was reused by a process started after the runtime file was written
        """
        if self.path is None:
            return True
        if (
            self.pid is None
            or self.pid <= 0
        ):
            return False
        try:
            process = psutil.Process(self.pid)
            is_running = (
                process.is_running()
                and process.status() != psutil.STATUS_ZOMBIE
                and process.create_time() <= self.mtime + 1
            )
        except psutil.Error:
            return False
        return is_running


class JSONs(Mapping[Path, JSON]):
    """The runtime files of the Jupyter servers on this machine, by path."""

    def __init__(self, directory: Path | None = None) -> None:
        """Use the given directory or Jupyter's default runtime directory."""
        if directory is None:
            directory = Path(jupyter_runtime_dir())
        # folder that holds the runtime files
        self.directory = directory
        # details read from each runtime file, by path
        self.data: dict[Path, JSON] = {}
        # modification time in nanoseconds and size in bytes of each file read
        self._file_signatures: dict[Path, tuple[int, int]] = {}

    def __getitem__(self, key: Path) -> JSON:
        """Look up a runtime file by its path."""
        out = self.data[key]
        return out

    def __iter__(self) -> Iterator[Path]:
        """Iterate over runtime file paths."""
        out = iter(sorted(self.data))
        return out

    def __len__(self) -> int:
        """Count the runtime files."""
        out = len(self.data)
        return out

    def refresh(self) -> None:
        """Refresh changed runtime files and remove entries for missing files."""
        paths = set(self.directory.glob('jpserver-*.json'))
        for path in self._file_signatures.keys() - paths:
            del self._file_signatures[path]
            self.data.pop(path, None)
        for path in paths:
            try:
                stat = path.stat()
                signature = (stat.st_mtime_ns, stat.st_size)
                if self._file_signatures.get(path) == signature:
                    continue
                self.data.pop(path, None)
                self._file_signatures.pop(path, None)
                text = path.read_text(encoding='utf-8')
                self._file_signatures[path] = signature
                data = json.loads(text)
                if (
                    not isinstance(data, dict)
                    or data.get('sock')
                ):
                    # todo: decide whether jupyter server websockets are worth supporting?
                    #   Currently unimplemented because it might double the code length for an unlikeley use case?
                    continue
                root = data['root_dir']
                token = data.get('token', '')
                pid = data.get('pid')
                if (
                    not isinstance(root, str)
                    or not Path(root).is_absolute()
                    or not isinstance(token, str)
                    or type(pid) is not int
                ):
                    # todo: we should also warn?
                    continue
                self.data[path] = JSON(
                    path=path,
                    url=data['url'],
                    root=Path(root),
                    token=Secret(token),
                    pid=pid,
                    mtime=stat.st_mtime,
                    is_password_protected=bool(data.get('password', False)),
                )
            except OSError:
                self._file_signatures.pop(path, None)
                self.data.pop(path, None)
            except (ValueError, KeyError, TypeError):
                continue

    def __repr__(self) -> str:
        """List runtime files with their server URLs and roots."""
        lines = [f'{type(self).__name__} ({len(self)})']
        lines.extend(
            f'    {path}: {info.url} {info.root}'
            for path, info in self.items()
        )
        out = '\n'.join(lines)
        return out


@dataclass(slots=True)
class Counts:
    """Message counts of one server's feed."""

    # messages received
    received: int = 0
    # messages recorded as events
    recorded: int = 0
    # skipped messages, by reason
    skipped: Counter[SkipReason] = field(default_factory=Counter)
    # messages with schemas Trail does not handle, by schema id
    other: Counter[str] = field(default_factory=Counter)


@dataclass(eq=False, kw_only=True, repr=False)
class Server(Detailed):
    """One Jupyter server and the state of its event feed subscription."""

    # collection that holds this server
    servers: Servers = field(repr=False)
    # order in which the session found the server, starting at 1
    number: int
    # connection details the server was found with
    json: JSON
    # connection state of the feed
    state: State = 'available'
    # reason for the latest state, or empty
    last_error: str = ''
    # message counts of the feed
    counts: Counts = field(default_factory=Counts)
    # asset of each open map copy, by feed subject. A subject is that copy's client ID
    subject2asset: dict[str, Asset] = field(default_factory=dict, repr=False)
    # task that runs subscribe, or None
    task: asyncio.Task[None] | None = field(default=None, repr=False)
    # open feed connection, or None
    socket: WebSocketClientConnection | None = field(default=None, repr=False)
    # seconds to wait before the first reconnect
    backoff: float = 0.5
    # longest wait between reconnects, in seconds
    ceiling: float = 30.0

    @cached_property
    def messages(self) -> Messages:
        """The latest messages from the server's feed."""
        out = Messages()
        return out

    @property
    def is_running(self) -> bool:
        """Whether discovery considers the server process live."""
        out = self.json.is_running
        return out

    @property
    def is_stopped(self) -> bool:
        """Whether the runtime file or process is gone."""
        path = self.json.path
        out = (
            path is not None
            and (
                not path.exists()
                or not self.is_running
            )
        )
        return out

    def headers(self) -> dict[str, str]:
        """Return request headers with authorization when a token is available."""
        out = {}
        if self.json.token.value:
            out['Authorization'] = f'token {self.json.token.value}'
        return out

    @property
    def endpoint(self) -> str:
        # ai: review docstring
        """The websocket URL of the event feed."""
        parts = urlsplit(self.json.url)
        if parts.scheme == 'https':
            scheme = 'wss'
        else:
            scheme = 'ws'
        out = urlunsplit((scheme, parts.netloc, parts.path + 'api/events/subscribe', '', ''))
        return out

    def local_path(self, document_path: str) -> Path | None:
        # ai: review docstring
        """
        Resolve a server path below the server root.

        Returns:
            None if `document_path` is absolute or contains `..`, a backslash, a colon or a NUL
            character. Otherwise the resolved path. Symlinks are followed even if they lead outside
            the root.
        """
        path = PurePosixPath(document_path)
        if (
            path.is_absolute()
            or '..' in path.parts
            or '\\' in document_path
            or ':' in document_path
            or '\x00' in document_path
        ):
            return None
        out = (self.json.root / Path(*path.parts)).resolve()
        return out

    def fail(
            self,
            state: State,
            reason: str = '',
    ) -> None:
        # ai: review docstring
        """
        Set the state and reason, and send a notice.

        Does nothing if neither changes.
        """
        if (
            state == self.state
            and reason == self.last_error
        ):
            return
        self.state = state
        self.last_error = reason
        self.servers.session._parent.notice(f'jupyter: #{self.number} {state} {reason}'.rstrip())

    def close(
            self,
            state: State = 'disconnected',
            reason: str = '',
    ) -> None:
        """Close the feed and set the state."""
        if self.socket is not None:
            self.socket.close()
            self.socket = None
        if (
            self.task is not None
            and not self.task.done()
            and not self.task.get_loop().is_closed()
        ):
            self.task.cancel()
        self.fail(state, reason)

    async def subscribe(self) -> None:
        """Record feed messages as events and retry when the connection drops."""
        session = self.servers.session
        delay = self.backoff
        while (
            session.is_active
            and not self.is_stopped
        ):
            self.fail('connecting')
            socket = None
            try:
                request = HTTPRequest(
                    self.endpoint,
                    headers=self.headers(),
                    follow_redirects=False,
                    connect_timeout=10,
                )
                socket = await websocket_connect(
                    request,
                    ping_interval=20,
                    ping_timeout=20,
                    max_message_size=64 * 1024 * 1024,
                )
                self.socket = socket
                self.fail('subscribed')
                delay = self.backoff
                while True:
                    text = await socket.read_message()
                    if text is None:
                        break
                    try:
                        message = Message.from_text(self, text)
                        if message is not None:
                            message.record()
                    except Exception as error:  # noqa: BLE001
                        self.counts.skipped[SkipReason.RECORD_ERROR] += 1
                        # exception text can contain payloads or credentials from a callback.
                        session._parent.notice(f'jupyter: #{self.number} {type(error).__name__}')
            except asyncio.CancelledError:
                raise
            except HTTPClientError as error:
                if error.code in (401, 403):
                    self.fail('refused', f'HTTP {error.code}')
                    return
                if error.code == 404:
                    self.fail('unsupported', 'HTTP 404')
                    return
                if 300 <= error.code < 400:
                    self.fail('refused', 'redirect refused')
                    return
                self.fail('retrying', f'HTTP {error.code}')
            except ssl.SSLError:
                self.fail('refused', 'TLS verification failed')
                return
            except (OSError, TimeoutError):
                self.fail('retrying', 'connection failed')
            except Exception as error:  # noqa: BLE001
                self.fail('error', type(error).__name__)
                return
            finally:
                if socket is not None:
                    socket.close()
                if self.socket is socket:
                    self.socket = None
            if self.is_stopped:
                break
            self.fail('retrying', 'connection closed')
            await asyncio.sleep(delay)
            delay = min(delay * 2, self.ceiling)
        self.fail('stopped')

    def details(self) -> Iterator[tuple[str, object]]:
        """Report server status and counts without exposing the token."""
        yield 'number', self.number
        yield 'state', self.state
        yield 'url', self.json.url
        yield 'root', self.json.root
        yield 'counts', self.counts
        if self.last_error:
            yield 'last_error', self.last_error
class Servers(Mapping[str, Server]):
    """The Jupyter servers of one session, by normalized URL."""

    def __init__(self, session: JupyterSession) -> None:
        """Keep the servers discovered or added during one session."""
        # session that owns the servers
        self.session = session
        # each server, by normalized URL
        self.data: dict[str, Server] = {}
        # number given to the latest server
        self.number = 0

    def __getitem__(self, url: str) -> Server:
        # ai: review docstring
        """
        Find the server whose normalized URL matches `url`.

        Raises:
            KeyError:
                No server has this URL.
            ValueError:
                `url` is not a valid HTTP(S) server URL.
        """
        out = self.data[normalize_url(url)]
        return out

    def __iter__(self) -> Iterator[str]:
        """Iterate over normalized server URLs."""
        out = iter(self.data)
        return out

    def __len__(self) -> int:
        """Count the known servers."""
        out = len(self.data)
        return out

    def refresh(self) -> None:
        """Refresh server discovery and subscribe to eligible feeds."""
        def freshness(info: JSON) -> tuple[bool, float]:
            """Order running servers and newer files last."""
            out = (info.is_running, info.mtime)
            return out

        jupyter = self.session._parent
        jupyter.jsons.refresh()
        found = {
            info.url: info
            for info in sorted(jupyter.jsons.values(), key=freshness)
        }
        found.update(jupyter.manual)
        for url, server in self.data.items():
            if url not in found:
                server.close('stopped')
        for url, info in found.items():
            server = self.data.get(url)
            changed = (
                server is not None
                and (
                    server.json != info
                    or server.json.token.value != info.token.value
                )
            )
            if (
                server is None
                or changed
            ):
                if server is not None:
                    server.close('stopped')
                self.number += 1
                server = Server(servers=self, number=self.number, json=info)
                self.data[url] = server
            if url in jupyter.disconnected:
                server.close()
            elif server.is_stopped:
                server.close('stopped')
            elif (
                info.is_password_protected
                and not info.token.value
            ):
                server.fail('available', 'A token is required for password-protected servers')
            elif (
                url not in jupyter.manual
                and not jupyter.overlaps(info.root)
            ):
                server.close('available', 'outside this project')
            elif (
                self.session.is_active
                and server.state in ('available', 'stopped')
            ):
                server.fail('connecting')
                coroutine = server.subscribe()
                server.task = asyncio.create_task(coroutine, name=f'jupyter-{server.number}')

    def __repr__(self) -> str:
        """Show the known servers and their connection states."""
        out = fmt.items(type(self).__name__, self.values())
        return out
