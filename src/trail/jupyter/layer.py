from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, ClassVar

from trail import fmt
from trail.event import Event
from trail.jupyter.event import JupyterEvent
from trail.jupyter.symbology import SymbologyDiff

if TYPE_CHECKING:
    from trail.asset import Asset
    from trail.entry import Entry
    from trail.jupyter.message import Message
    from trail.trail import Trail


@dataclass(frozen=True, slots=True, kw_only=True)
class Source:
    # ai: review docstring
    """
    The data file Trail found for a map source when the event was recorded.

    The source itself is described by the event's payload.
    """

    # stored because the server that resolved the path may be gone on replay
    # absolute path of the data file when the event was recorded
    path: str
    # asset of the data file, or None if it is untracked
    asset: Asset | None = None

    @classmethod
    def from_message(
            cls,
            message: Message,
            key: str,
    ) -> Source | None:
        # ai: review docstring
        """
        Find the data file of the map source at `message.data['object'][key]`.

        The server that sent the message resolves the path.

        Returns:
            None if the source names no file, a path that `Server.local_path` rejects, or an
            untracked file outside the project. Otherwise the Source. Its asset is None if the file
            is untracked.
        """
        value = message.data['object'].get(key)
        if not isinstance(value, dict):
            return None
        # path relative to the server, e.g. `data/crossings.geojson`
        resolved_path = value.get('resolved_path')
        if (
            not isinstance(resolved_path, str)
            or not resolved_path
        ):
            return None
        server = message.server
        session = server.servers.session
        trail = session._trail
        path = server.local_path(resolved_path)
        if path is None:
            return None
        if not path.exists():
            moved = trail.events.moved_from(path)
            if moved is not None:
                path = moved.path
        asset = trail.assets.get(path)
        if (
            asset is None
            and not session._parent.is_inside(path.parent)
        ):
            return None
        out = cls(path=str(path), asset=asset)
        return out

    @classmethod
    def from_record(
            cls,
            trail: Trail,
            /,
            **record: object,
    ) -> Source:
        # ai: review docstring
        """
        Rebuild a Source from its record in the event log.

        The asset is looked up by id.

        Raises:
            KeyError:
                The recorded asset is not in `trail.assets`.
        """
        asset = record['asset']
        if asset is not None:
            record['asset'] = trail.assets[asset]
        out = cls(**record)
        return out

    def to_record(self) -> dict[str, object]:
        # ai: review docstring
        """
        Return the Source as one value of an event record.

        The asset is held by its id.
        """
        asset = None
        if self.asset is not None:
            asset = self.asset.id
        out = dict(
            path=self.path,
            asset=asset,
        )
        return out

    @classmethod
    def details_for(
            cls,
            name: str,
            source: Source | None,
            value: object,
    ) -> Iterator[tuple[str, object]]:
        # ai: review docstring
        """
        Yield the rows for a source reference and the data file Trail found for it.

        Args:
            name:
                Name of the event field that holds the source, such as `source`.
            source:
                The data file, or None if Trail found none.
            value:
                The source reference in the map payload.

        Yields:
            A summary row named `name`, then rows for the data file's path and asset. Data file
            rows are named by their path from the event, such as `source.asset`. An untracked
            file's asset row says `untracked`. If Trail found no data file, the path as written in
            the payload follows the summary.
        """
        summary = _summary(value)
        if summary is not None:
            if (
                source is None
                and isinstance(value, dict)
                and isinstance(value.get('path'), str)
            ):
                summary = f"{summary} {value['path']}"
            yield name, summary
        if source is None:
            return
        yield f'{name}.path', source.path
        if source.asset is None:
            yield f'{name}.asset', 'untracked'
        else:
            yield f'{name}.asset', source.asset.id


@dataclass(kw_only=True, slots=True, repr=False)
class LayerEvent(JupyterEvent):
    # ai: review docstring
    """A layer added, updated or removed in a map."""

    selectable: ClassVar[tuple[str, ...]] = (
        'verb', 'layer_id', 'layer', 'is_local', 'has_filter_change',
    )

    # data file Trail found for the layer's source, or None if it found none
    source: Source | None = field(default=None, repr=False)

    @classmethod
    def from_message(
            cls,
            message: Message,
            /,
            **fields: object,
    ) -> JupyterEvent:
        # ai: review docstring
        """Build the event for a message, with the data file of its map source."""
        fields['source'] = Source.from_message(message, 'source')
        # slots=True replaces the class that zero-argument super() captures
        out = super(LayerEvent, cls).from_message(message, **fields)
        return out

    @classmethod
    def from_record(
            cls,
            /,
            trail: Trail,
            resolved_entry: Entry | None = None,
            **record: object,
    ) -> Event:
        # ai: review docstring
        """Rebuild an event from one record of the log, with its source."""
        source = record.get('source')
        if source is not None:
            record['source'] = Source.from_record(trail, **source)
        # a call through a base class would dispatch back here by the record's class name
        out = super(LayerEvent, cls).from_record(trail, resolved_entry, **record)
        return out

    def to_record(self) -> dict:
        # ai: review docstring
        """Return the event as one record of the log, with its source as a dict."""
        out = JupyterEvent.to_record(self)
        if self.source is not None:
            out['source'] = self.source.to_record()
        return out

    @property
    def layer_id(self) -> str | None:
        # ai: review docstring
        """The layer ID in the map document, or None if the message omits it."""
        out = (
            self.data
            .get('object', {})
            .get('layer_id')
        )
        return out

    @property
    def layer(self) -> str | None:
        # ai: review docstring
        """The layer name after the change, or before it for a removal."""
        obj = self.data.get('object', {})
        if self.verb == 'removed':
            value = obj.get('old', {})
        else:
            value = obj.get('new', {})
        out = value.get('name')
        return out

    @property
    def symbology(self) -> SymbologyDiff | None:
        # ai: review docstring
        """
        The style change of an update.

        None for other actions, or if neither version of the layer has a `symbologyState`.
        """
        if self.verb != 'updated':
            return None
        obj = self.data.get('object', {})
        old = (
            obj
            .get('old', {})
            .get('parameters', {})
            .get('symbologyState')
        )
        new = (
            obj
            .get('new', {})
            .get('parameters', {})
            .get('symbologyState')
        )
        if (
            old is None
            and new is None
        ):
            return None
        out = SymbologyDiff(old, new)
        return out

    @property
    def changes(self) -> list[str]:
        # ai: review docstring
        """
        A phrase for each field an update changed, apart from symbology and source.

        Empty for other actions.
        """
        if self.verb != 'updated':
            return []
        obj = self.data.get('object', {})
        old = obj.get('old', {})
        new = obj.get('new', {})
        out = _field_changes(old, new, skip=('parameters',))
        out += _field_changes(
            old.get('parameters', {}),
            new.get('parameters', {}),
            skip=('symbologyState', 'source'),
        )
        return out

    @property
    def has_filter_change(self) -> bool:
        # ai: review docstring
        """Whether an update changed a filter."""
        diff = self.symbology
        has_change = (
            diff is not None
            and diff.has_filter_change
        )
        return has_change

    def details(self) -> Iterator[tuple[str, object]]:
        # ai: review docstring
        """Include the layer identity and data source when known."""
        yield from JupyterEvent.details(self)
        if self.layer_id is not None:
            yield 'layer_id', self.layer_id
        if self.layer is not None:
            yield 'layer', self.layer
        # a slots dataclass has no cached_property, so the comparison is built once here
        diff = self.symbology
        if diff is not None:
            for change in (*diff.predicates, *diff.combinators):
                yield change.label, change.text
            if diff.has_other_changes:
                yield 'symbology', 'other changes'
        for change in self.changes:
            yield 'change', change
        value = (
            self.data
            .get('object', {})
            .get('source')
        )
        yield from Source.details_for('source', self.source, value)
        # todo: drop replicas reported by other views once locality is trusted


# types shown by value
PLAIN = (str, int, float, bool, type(None))


def _plain(value: object) -> str:
    # ai: review docstring
    """Render a field value for the change summary, with quotes around strings."""
    if isinstance(value, str):
        out = repr(value)
    else:
        out = str(value)
    return out


def _field_changes(
        old: dict[str, Any],
        new: dict[str, Any],
        skip: tuple[str, ...] = (),
) -> list[str]:
    # ai: review docstring
    """
    Return one phrase per field that differs between two versions of a layer.

    Returns:
        `name` and `visible` come first, then the other fields by name. A plain value gives the
        old and new values, or says set or removed. A nested value only says changed.
    """

    def order(name: str) -> tuple[bool, str]:
        out = (name not in ('name', 'visible'), name)
        return out

    names = sorted({*old, *new} - {*skip}, key=order)
    out = []
    for name in names:
        before = old.get(name)
        after = new.get(name)
        if before == after:
            continue
        if (
            not isinstance(before, PLAIN)
            or not isinstance(after, PLAIN)
        ):
            out.append(f'{name} changed')
        elif name not in old:
            out.append(f'{name} set to {_plain(after)}')
        elif name not in new:
            out.append(f'{name} removed')
        else:
            out.append(f'{name} {_plain(before)} → {_plain(after)}')
    return out


def _summary(value: object) -> str | None:
    # ai: review docstring
    """
    Describe a source reference from a map payload.

    Returns:
        The type, then any tables, urls and inline data. None if the reference has no type.
    """
    if (
        not isinstance(value, dict)
        or not isinstance(value.get('type'), str)
    ):
        return None
    reference = value

    def texts(name: str) -> list[str]:
        items = reference.get(name)
        if not isinstance(items, list):
            return []
        out = [
            item
            for item in items
            if isinstance(item, str)
        ]
        return out

    parts = [value['type']]
    tables = texts('tables')
    if tables:
        joined = ', '.join(tables)
        parts.append(f'({joined})')
    parts.extend(texts('urls'))
    inline = value.get('inline')
    if (
        isinstance(inline, dict)
        and isinstance(inline.get('field'), str)
        and type(inline.get('size')) is int
    ):
        size = fmt.st_size(inline['size'])
        parts.append(f"inline {inline['field']} {size}")
    out = ' '.join(parts)
    return out


@dataclass(kw_only=True, slots=True, repr=False)
class LayerV1Event(LayerEvent):
    schema: ClassVar[str] = 'https://schema.jupytergis.org/events/layer/v1'


@dataclass(kw_only=True, slots=True, repr=False)
class SourceEvent(JupyterEvent):
    # ai: review docstring
    """
    A source added, updated or removed in a map.

    A source is the data a layer reads.
    """

    selectable: ClassVar[tuple[str, ...]] = ('verb', 'source_id', 'is_local')

    # data file Trail found for the source before the change, or None if it found none
    old: Source | None = field(default=None, repr=False)
    # data file Trail found for the source after the change, or None if it found none
    new: Source | None = field(default=None, repr=False)

    @classmethod
    def from_message(
            cls,
            message: Message,
            /,
            **fields: object,
    ) -> JupyterEvent:
        # ai: review docstring
        """Build the event for a message, with the data files of its old and new references."""
        for name in ('old', 'new'):
            fields[name] = Source.from_message(message, name)
        # slots=True replaces the class that zero-argument super() captures
        out = super(SourceEvent, cls).from_message(message, **fields)
        return out

    @classmethod
    def from_record(
            cls,
            /,
            trail: Trail,
            resolved_entry: Entry | None = None,
            **record: object,
    ) -> Event:
        # ai: review docstring
        """Rebuild an event from one record of the log, with its sources."""
        for name in ('old', 'new'):
            source = record.get(name)
            if source is not None:
                record[name] = Source.from_record(trail, **source)
        # a call through a base class would dispatch back here by the record's class name
        out = super(SourceEvent, cls).from_record(trail, resolved_entry, **record)
        return out

    def to_record(self) -> dict:
        # ai: review docstring
        """Return the event as one record of the log, with its sources as dicts."""
        out = JupyterEvent.to_record(self)
        for name in ('old', 'new'):
            source = getattr(self, name)
            if source is not None:
                out[name] = source.to_record()
        return out

    @property
    def source_id(self) -> str | None:
        # ai: review docstring
        """The source ID in the map document, or None if the message omits it."""
        out = (
            self.data
            .get('object', {})
            .get('source_id')
        )
        return out

    def details(self) -> Iterator[tuple[str, object]]:
        # ai: review docstring
        """Include the source ID and the sources before and after the change."""
        yield from JupyterEvent.details(self)
        if self.source_id is not None:
            yield 'source_id', self.source_id
        obj = self.data.get('object', {})
        yield from Source.details_for('old', self.old, obj.get('old'))
        yield from Source.details_for('new', self.new, obj.get('new'))


@dataclass(kw_only=True, slots=True, repr=False)
class SourceV1Event(SourceEvent):
    schema: ClassVar[str] = 'https://schema.jupytergis.org/events/source/v1'
