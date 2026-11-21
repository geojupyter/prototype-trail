from __future__ import annotations

import json
from collections import OrderedDict
from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import UTC, datetime
from enum import StrEnum
from pathlib import PurePosixPath
from typing import TYPE_CHECKING, Any, Literal

from trail import fmt
from trail.asset import Asset
from trail.details import Detailed
from trail.jupyter.event import JupyterEvent
from trail.jupyter.notebook import ContentsServiceV1Event

if TYPE_CHECKING:
    from trail.jupyter.server import Server

# schema id prefix of JupyterGIS messages
PREFIX = 'https://schema.jupytergis.org/events/'
# schema id of the message that names the cell of an execute request
NOTEBOOK = f'{PREFIX}notebook/v1'


class SkipReason(StrEnum):
    # ai: review docstring
    """A reason counted in `Counts.skipped`, such as why a feed message was skipped."""

    # message text is not a JSON object with a schema id
    INVALID_MESSAGE = 'invalid message'
    # payload lacks a field or has a field of the wrong type
    INVALID_PAYLOAD = 'invalid payload'
    # map has not been saved to a file
    UNSAVED = 'unsaved'
    # path escapes the server root
    OUTSIDE_ROOT = 'outside root'
    # file is not in a folder the project tracks
    OUTSIDE_PROJECT = 'outside project'
    # file is offtrailed, ignored, Trail metadata or no longer tracked
    OFFTRAILED = 'offtrailed'
    # file does not exist
    FILE_MISSING = 'file missing'
    # message repeats a delivery that was already recorded
    DUPLICATE_DELIVERY = 'duplicate delivery'
    # contents service message is not a save of a tracked file
    UNTRACKED_CONTENTS = 'untracked contents'
    # recording raised an error
    RECORD_ERROR = 'record error'
    # kernel connection failed or dropped
    KERNEL_CONNECTION = 'kernel connection'


@dataclass(kw_only=True, slots=True, repr=False)
class Message(Detailed):
    """One message from a server's feed, with what became of it."""

    # arrival number on the server, unchanged when older messages drop
    number: int
    # arrival time
    timestamp: datetime
    # server that sent the message
    server: Server = field(repr=False)
    # schema id of the payload
    schema: str
    # the payload without its schema id
    data: dict[str, Any] = field(repr=False)
    # absolute path of the file named by the message
    path: str = ''
    # why it was skipped, or empty if it was not
    skip_reason: SkipReason | Literal[''] = ''
    # tracked asset of the map file, or None
    asset: Asset | None = field(default=None, repr=False)
    # event it became part of, or None
    event: JupyterEvent | None = None

    @classmethod
    def from_text(
            cls,
            server: Server,
            text: str,
            *,
            at: float | None = None,
    ) -> Message | None:
        # ai: review docstring
        """
        Parse one feed message and count it on the server.

        Args:
            server:
                Server that sent the message.
            text:
                JSON text of the message.
            at:
                Arrival time in seconds since the epoch. None means now.

        Returns:
            None if the text is not a JSON object with a schema id, or if the schema is not a
            JupyterGIS or contents service one. Otherwise the message.
        """
        server.counts.received += 1
        try:
            payload = json.loads(text)
            if not isinstance(payload, dict):
                raise TypeError
            schema = payload.pop('schema_id')
            if not isinstance(schema, str):
                raise TypeError
        except (ValueError, TypeError, KeyError):
            server.counts.skipped[SkipReason.INVALID_MESSAGE] += 1
            return None
        if (
                not schema.startswith(PREFIX)
                and schema != ContentsServiceV1Event.schema
        ):
            server.counts.other[schema] += 1
            return None
        if at is None:
            timestamp = datetime.now(UTC)
        else:
            timestamp = datetime.fromtimestamp(at, UTC)
        out = cls(
            number=server.counts.received,
            timestamp=timestamp,
            server=server,
            schema=schema,
            data=payload,
        )
        return out

    def details(self) -> Iterator[tuple[str, object]]:
        """Yield message details without the raw payload."""
        names = (
            'number', 'timestamp', 'server', 'schema', 'path',
            'skip_reason', 'event',
        )
        for name in names:
            value = getattr(self, name)
            if isinstance(value, datetime):
                value = fmt.clock(value)
            elif isinstance(value, JupyterEvent):
                value = value.id
            elif name == 'server':
                value = self.server.json.url
            if (
                    value is not None
                    and value != ''
            ):
                yield name, value

    def record(self) -> None:
        # ai: review docstring
        """
        Handle the message by its schema, or skip it with a reason.

        - A notebook message names the cell of a kernel execution.
        - Any other JupyterGIS message is recorded as an event.
        - A contents service save joins a run of saves.

        Counts a skip on the server. Keeps the message in `server.messages` unless it is unsaved,
        outside the server root or the project, or untracked contents. Passes a kept message to
        `Jupyter.on_message`.
        """
        server = self.server
        try:
            if self.schema == NOTEBOOK:
                # the page's request names the cell of a kernel's execution
                server.servers.session.kernels.request(server, self)
            elif self.schema.startswith(PREFIX):
                self._record()
            else:
                self._observe()
        except (ValueError, TypeError, KeyError, AttributeError):
            self.skip_reason = SkipReason.INVALID_PAYLOAD
        if self.skip_reason:
            server.counts.skipped[self.skip_reason] += 1
        if self.skip_reason in (
                SkipReason.OUTSIDE_PROJECT,
                SkipReason.OUTSIDE_ROOT,
                SkipReason.UNSAVED,
                SkipReason.UNTRACKED_CONTENTS,
        ):
            return
        server.messages.append(self)
        server.servers.session._parent.message(self)

    def _record(self) -> None:
        # ai: review docstring
        """
        Find the map file and its tracked asset, then record the event.

        Writes the file to `path` and the asset to `asset`. Skips the message if the file cannot be
        used or the delivery was already recorded.

        Raises:
            TypeError:
                The payload has no string `verb` or no `object` dict.
            ValueError:
                `document_path` is neither a string nor null, or `subject` is not a string.
            KeyError:
                The payload's `object` has no `document_path`.
        """
        server = self.server
        session = server.servers.session
        jupyter = session._parent
        trail = session._trail
        data = self.data
        if (
                not isinstance(data.get('verb'), str)
                or not isinstance(data.get('object'), dict)
        ):
            raise TypeError('Expected a verb and object')
        document_path = data['object']['document_path']
        if (
                document_path is not None
                and not isinstance(document_path, str)
        ):
            raise ValueError('Expected a document path or null')
        subject = data.get('subject')
        if (
'subject' in data
                and not isinstance(subject, str)
        ):
            raise ValueError('Expected a subject string')

        # an unsaved map belongs to no project, even if the server root is the home directory
        if (
                not document_path
                or PurePosixPath(document_path).name == 'unsaved_project'
        ):
            self.skip_reason = SkipReason.UNSAVED
            return
        path = server.local_path(document_path)
        if path is None:
            self.skip_reason = SkipReason.OUTSIDE_ROOT
            return
        self.path = str(path)
        asset = server.subject2asset.get(subject)
        # todo: replace subject links when room IDs are available
        if (
                asset is not None
                and trail.assets.id2entry.get(asset.id) is not asset
        ):
            self.skip_reason = SkipReason.OFFTRAILED
            return
        if (
                asset is None
                and not path.exists()
        ):
            asset = trail.events.moved_from(path)
        if asset is None:
            asset = trail.assets.get(path)
        else:
            path = asset.path
        if asset is not None:
            self.path = str(asset.path)
        if (
                path in trail.entries.untracked
                or trail.entries.is_metadata(path)
                or (
                        asset is None
                        and trail.offtrail.ignores(path)
                )
        ):
            self.skip_reason = SkipReason.OFFTRAILED
            return
        if (
                asset is None
                and not jupyter.is_inside(path.parent)
        ):
            self.skip_reason = SkipReason.OUTSIDE_PROJECT
            return
        if not path.is_file():
            self.skip_reason = SkipReason.FILE_MISSING
            return
        if asset is None:
            trail.assets.scan(path)
            asset = trail.assets.get(path)
        if asset is not None:
            self.path = str(asset.path)
            if subject:
                server.subject2asset[subject] = asset
        self.asset = asset

        # only stream identity identifies a retried delivery across views
        messages = server.messages
        stream = data.get('stream')
        seq = data.get('seq')
        delivery = None
        if (
                isinstance(stream, str)
                and stream
                and type(seq) is int
                and seq >= 0
        ):
            delivery = (stream, seq)
            if delivery in messages.deliveries:
                self.skip_reason = SkipReason.DUPLICATE_DELIVERY
                return
        event_cls = JupyterEvent.registry.get(self.schema, JupyterEvent)
        event = event_cls.from_message(self)
        # activation and deactivation are recorded without save confirmation
        # todo: add burst and save handling for non-focus events separately
        event.apply(trail)
        self.event = event
        server.counts.recorded += 1
        if delivery is not None:
            messages.deliveries[delivery] = None
            while len(messages.deliveries) > messages.delivery_limit:
                messages.deliveries.popitem(last=False)

    def _observe(self) -> None:
        # ai: review docstring
        """
        Add a contents service save of a tracked file to its run, and skip anything else.

        Raises:
            TypeError:
                The message has no string `path`.
        """
        server = self.server
        trail = server.servers.session._trail
        data = self.data
        document_path = data.get('path')
        if not isinstance(document_path, str):
            raise TypeError('Expected a contents path')
        path = server.local_path(document_path)
        if path is None:
            self.skip_reason = SkipReason.OUTSIDE_ROOT
            return
        asset = trail.assets.get(path)
        if (
                data.get('action') != 'save'
                or asset is None
        ):
            self.skip_reason = SkipReason.UNTRACKED_CONTENTS
            return
        self.path = str(path)
        self._save(asset)

    def _save(self, asset: Asset) -> None:
        # ai: review docstring
        """
        Add a save to the open run of a tracked file.

        A gap longer than `run_gap` closes the open run and starts a new one.
        """
        server = self.server
        session = server.servers.session
        at = self.timestamp.timestamp()
        run = session.runs.get(asset.path)
        if (
                run is not None
                and at - run.saves[-1] > session.run_gap
        ):
            session._close_run(asset.path)
            run = None
        if run is None:
            event = ContentsServiceV1Event(
                data=self.data,
                server=server.json.url,
                path=self.path,
                timestamp=self.timestamp,
                started=self.timestamp,
                saves=0,
            )
            event.entry = asset
            run = _Run(
                event=event,
                server=server,
                saves=[],
                messages=[],
            )
            session.runs[asset.path] = run
        run.saves.append(at)
        run.messages.append(self)
        run.event.saves += 1
        run.event.timestamp = self.timestamp
        self.event = run.event


class Messages(list[Message]):
    # ai: review docstring
    """The latest messages from one server's feed, oldest first, kept in memory."""

    # most messages kept
    limit = 1000
    # most recorded deliveries remembered
    delivery_limit = 10000

    def __init__(self) -> None:
        # ai: review docstring
        """Start with no messages and no delivery history."""
        super().__init__()
        # stream and sequence number of recorded messages, oldest first
        self.deliveries: OrderedDict[tuple[str, int], None] = OrderedDict()

    def append(self, message: Message) -> None:
        # ai: review docstring
        """Keep a message, dropping the oldest beyond the limit."""
        super().append(message)
        excess = len(self) - self.limit
        if excess > 0:
            del self[:excess]

    def __repr__(self) -> str:
        # ai: review docstring
        """Show each message and what became of it."""
        out = fmt.items(type(self).__name__, self)
        return out


@dataclass(slots=True, kw_only=True, eq=False)
class _Run:
    # ai: review docstring
    """The saves of one tracked file, logged as one event when the run closes."""

    # the event the run becomes
    event: ContentsServiceV1Event
    # the server that reported the saves
    server: Server
    # epoch seconds of each save
    saves: list[float]
    # the message of each save, skipped if the run is dropped
    messages: list[Message]
