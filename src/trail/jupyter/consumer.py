from __future__ import annotations

import json
from collections import OrderedDict
from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import UTC, datetime
from enum import StrEnum
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING, Any, Literal
from uuid import uuid4

from trail import fmt
from trail.asset import Asset
from trail.collection import Collection
from trail.event import WatchdogEvent
from trail.jupyter.event import JupyterEvent
from trail.jupyter.server import Reason
from trail.node import Node

if TYPE_CHECKING:
    from trail.jupyter.server import Server
    from trail.jupyter.session import JupyterSession

PREFIX = 'https://schema.jupytergis.org/events/'


class Outcome(StrEnum):
    """How the consumer handled a feed message."""

    # not handled yet
    PENDING = 'pending'
    # recorded as an event
    RECORDED = 'recorded'
    # not used, and the reason says why
    SKIPPED = 'skipped'


@dataclass(kw_only=True, slots=True, repr=False)
class Message:
    """One message from a server's feed, with what became of it."""

    # arrival number, unchanged when older messages drop
    number: int
    # arrival time
    timestamp: datetime
    # url of the sending server
    server: str
    # schema id of the payload
    schema: str
    # the payload without its schema id
    data: dict[str, Any] = field(repr=False)
    # key in Messages
    id: str = field(default_factory=lambda: uuid4().hex)
    # absolute path of the file named by the message
    src_path: str = ''
    # what became of it
    outcome: Outcome = Outcome.PENDING
    # why it was skipped
    reason: Reason | Literal[''] = ''
    # event it became
    event: JupyterEvent | None = None

    def _repr_items(self) -> Iterator[tuple[str, object]]:
        """Yield message details without the raw payload."""
        names = (
            'number', 'timestamp', 'server', 'schema', 'src_path',
            'outcome', 'reason', 'event',
        )
        for name in names:
            value = getattr(self, name)
            if isinstance(value, datetime):
                value = fmt.clock(value)
            elif isinstance(value, JupyterEvent):
                value = value.id
            if (
                    value is not None
                    and value != ''
            ):
                yield name, value

    def __repr__(self) -> str:
        """Show the message details and its processing outcome."""
        out = fmt.items(type(self).__name__, [self])
        return out

    def skip(self, reason: Reason) -> None:
        """Mark the message as skipped for a reason."""
        self.outcome = Outcome.SKIPPED
        self.reason = reason


class Messages(Collection[str, Message]):
    """The latest messages the consumer received, kept in memory."""

    # most messages kept
    limit = 1000

    @property
    def types(self) -> list[type[Message]]:
        """The record type accepted by the collection."""
        out = [Message]
        return out

    def __setitem__(
            self,
            key: str,
            value: Message,
    ) -> None:
        """Hold a message, dropping the oldest beyond the limit."""
        if key not in self.data:
            self.ids.append(key)
        self.data[key] = value
        while len(self.ids) > self.limit:
            del self.data[self.ids.pop(0)]

    def __delitem__(self, key: str) -> None:
        """Remove the message and its key from the arrival order."""
        del self.data[key]
        self.ids.remove(key)


class Consumer(Node):
    """Turn feed messages into events and retain their processing outcomes."""

    # session that owns the consumer
    _parent: JupyterSession
    # most recorded deliveries remembered
    delivery_limit = 10000

    def __init__(self, parent: JupyterSession) -> None:
        """Keep message counts and delivery history for one session."""
        super().__init__(parent)
        # messages received, used to number them
        self.number = 0
        # server URL, stream and sequence number of recorded messages, oldest first
        self.deliveries: OrderedDict[tuple[str, str, int], None] = OrderedDict()

    def text_to_message(
            self,
            server: Server,
            text: str,
            *,
            at: float | None = None,
    ) -> Message | None:
        """Route one feed message. Return the retained message, if any."""
        server.counts.received += 1
        self.number += 1
        try:
            payload = json.loads(text)
            if not isinstance(payload, dict):
                raise TypeError
            schema = payload.pop('schema_id')
            if not isinstance(schema, str):
                raise TypeError
        except (ValueError, TypeError, KeyError):
            server.counts.skipped[Reason.INVALID_MESSAGE] += 1
            return None
        if not schema.startswith(PREFIX):
            server.counts.other[schema] += 1
            return None
        if at is None:
            timestamp = datetime.now(UTC)
        else:
            timestamp = datetime.fromtimestamp(at, UTC)
        message = Message(
            number=self.number,
            timestamp=timestamp,
            server=server.json.url,
            schema=schema,
            data=payload,
        )
        try:
            self._record_message(server, message)
        except (ValueError, TypeError, KeyError, AttributeError):
            message.skip(Reason.INVALID_PAYLOAD)
        if (
                message.outcome == Outcome.SKIPPED
                and message.reason
        ):
            server.counts.skipped[message.reason] += 1
        if message.reason in (
                Reason.OUTSIDE_PROJECT,
                Reason.OUTSIDE_ROOT,
                Reason.UNSAVED,
        ):
            return None
        self._parent.messages.append(message)
        self._parent._parent.message(message)
        return message

    def _record_message(
            self,
            server: Server,
            message: Message,
    ) -> None:
        """Record a JupyterGIS message as an event, or skip it with a reason."""
        data = message.data
        if (
                not isinstance(data.get('verb'), str)
                or not isinstance(data.get('object'), dict)
        ):
            raise TypeError('Expected a verb and object')
        obj = data['object']
        document_path = obj['document_path']
        if (
                document_path is not None
                and not isinstance(document_path, str)
        ):
            raise ValueError('Expected a document path or null')
        if (
                'subject' in data
                and not isinstance(data['subject'], str)
        ):
            raise ValueError('Expected a subject string')
        asset = self._message_to_asset(server, message)
        if message.outcome == Outcome.SKIPPED:
            return
        # trail: delivery - only stream identity identifies a retried delivery across views.
        stream = data.get('stream')
        seq = data.get('seq')
        delivery = None
        if (
                isinstance(stream, str)
                and stream
                and type(seq) is int
                and seq >= 0
        ):
            delivery = (server.json.url, stream, seq)
            if delivery in self.deliveries:
                message.skip(Reason.DUPLICATE_DELIVERY)
                return
        event_cls = JupyterEvent.registry.get(message.schema)
        fields = dict(
            data=data,
            server=message.server,
            src_path=message.src_path,
            timestamp=message.timestamp
        )
        if event_cls is None:
            event = JupyterEvent(schema=message.schema, **fields)
        else:
            event = event_cls(**fields)
        event.entry = asset
        # trail-todo: delivery - add burst and save handling for non-focus events separately.
        event.apply(self._trail)
        message.event = event
        message.outcome = Outcome.RECORDED
        server.counts.recorded += 1
        if delivery is not None:
            self.deliveries[delivery] = None
            while len(self.deliveries) > self.delivery_limit:
                self.deliveries.popitem(last=False)

    def _message_to_asset(
            self,
            server: Server,
            message: Message,
    ) -> Asset | None:
        """
        Find the map file of a message and its tracked asset, or None. Writes the file to
        `message.src_path`. Skips the message if the file cannot be used.
        """
        trail = self._trail
        data = message.data
        document_path = data['object']['document_path']
        # trail: focus - an unsaved map has no project association, even on a home-root server.
        if (
                not document_path
                or PurePosixPath(document_path).name == 'unsaved_project'
        ):
            message.skip(Reason.UNSAVED)
            return None
        path = server.locate(document_path)
        if path is None:
            message.skip(Reason.OUTSIDE_ROOT)
            return None
        message.src_path = str(path)
        subject = data.get('subject')
        asset = server.subjects.get(subject)
        # trail-todo: document-identity - replace subject links when room IDs are available.
        if (
                asset is not None
                and trail.assets.id2entry.get(asset.id) is not asset
        ):
            message.skip(Reason.OFFTRAILED)
            return None
        if (
                asset is None
                and not path.exists()
        ):
            asset = self._moved(path)
        if asset is None:
            asset = trail.assets.get(path)
        else:
            path = asset.path
        if asset is not None:
            message.src_path = str(asset.path)
        if (
                path in trail.entries.untracked
                or trail.entries.is_metadata(path)
                or (
                        asset is None
                        and trail.offtrail.ignores(path)
                )
        ):
            message.skip(Reason.OFFTRAILED)
            return None
        if (
                asset is None
                and not self._parent._parent.is_inside(path.parent)
        ):
            message.skip(Reason.OUTSIDE_PROJECT)
            return None
        if not path.is_file():
            message.skip(Reason.FILE_MISSING)
            return None
        if asset is None:
            trail.assets.scan(path)
            asset = trail.assets.get(path)
        if asset is None:
            return None
        message.src_path = str(asset.path)
        if subject:
            server.subjects[subject] = asset
        return asset

    def _moved(self, path: Path) -> Asset | None:
        """
        Return the tracked asset most recently moved away from a path, or None. Moves are read
        from the log, newest first. The asset's path already follows any later moves.
        """
        trail = self._trail
        events = trail.events
        src_path = str(path)
        for identifier in reversed(events.ids):
            event = events[identifier]
            if (
                    not isinstance(event, WatchdogEvent)
                    or event.event_type != 'moved'
                    or event.src_path != src_path
            ):
                continue
            asset = event.entry
            if (
                    isinstance(asset, Asset)
                    and trail.assets.id2entry.get(asset.id) is asset
            ):
                return asset
            return None
        return None
