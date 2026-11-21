from __future__ import annotations

import asyncio
import json
from collections.abc import Callable
from pathlib import Path

import pytest

from trail import Trail
from trail.jupyter.layer import LayerV1Event, SourceV1Event
from trail.jupyter.message import Message
from trail.jupyter.page import DocumentV1Event, ModeV1Event
from trail.jupyter.server import JSON, Secret, Server

MAP_SCHEMA = 'https://schema.jupytergis.org/events/test/v1'


def map_event_json(
        verb: str = 'opened',
        path: str | None = 'map.jGIS',
        subject: str = '42',
        **extra: object,
) -> str:
    """The JSON text of an event about a map with the schema `events/test/v1`."""
    payload = dict(
        schema_id=MAP_SCHEMA,
        subject=subject,
        verb=verb,
        object={'document_path': path},
        **extra,
    )
    out = json.dumps(payload)
    return out


def receive_and_record(
        server: Server,
        text: str,
        at: float | None = None,
) -> Message:
    """Parse `text` as a message from `server`. Record it unless it parses to None."""
    message = Message.from_text(server, text, at=at)
    assert message is not None
    message.record()
    return message


async def wait_until(predicate: Callable[[], bool]) -> None:
    """Wait until `predicate()` is true. Raise TimeoutError after 5 seconds."""
    async with asyncio.timeout(5):
        while not predicate():
            await asyncio.sleep(0.01)


def document_event_json(
        verb: str = 'opened',
        path: str | None = 'map.jGIS',
        subject: str = '42',
        **extra: object,
) -> str:
    """The JSON text of a document event, such as `opened` or `closed`."""
    payload = dict(
        schema_id=DocumentV1Event.schema,
        subject=subject,
        verb=verb,
        object={'document_path': path},
        **extra,
    )
    out = json.dumps(payload)
    return out


def layer_event_json(
        verb: str = 'added',
        path: str | None = 'map.jGIS',
        subject: str = '42',
        **extra: object,
) -> str:
    """A layer event's JSON. `layer_id`, `old`, `new` and `source` go in `object`."""
    obj = {
        'document_path': path,
        'layer_id': extra.pop('layer_id', 'L1'),
    }
    for name in ('old', 'new', 'source'):
        if name in extra:
            obj[name] = extra.pop(name)
    payload = dict(
        schema_id=LayerV1Event.schema,
        subject=subject,
        verb=verb,
        object=obj,
        **extra,
    )
    out = json.dumps(payload)
    return out


def source_event_json(
        verb: str = 'updated',
        path: str | None = 'map.jGIS',
        subject: str = '42',
        **extra: object,
) -> str:
    """The JSON text of a source event. `source_id`, `old` and `new` go in `object`."""
    obj = {
        'document_path': path,
        'source_id': extra.pop('source_id', 'S1'),
    }
    for name in ('old', 'new'):
        if name in extra:
            obj[name] = extra.pop(name)
    payload = dict(
        schema_id=SourceV1Event.schema,
        subject=subject,
        verb=verb,
        object=obj,
        **extra,
    )
    out = json.dumps(payload)
    return out


def mode_event_json(
        mode: str = 'identifying',
        previous: str = 'panning',
        path: str | None = 'map.jGIS',
        **extra: object,
) -> str:
    """The JSON text of a change of the map's tool mode."""
    payload = dict(
        schema_id=ModeV1Event.schema,
        subject='42',
        verb='changed',
        object={
            'document_path': path,
            'mode': mode,
            'previous': previous,
        },
        **extra,
    )
    out = json.dumps(payload)
    return out


def source_reference_dict(
        resolved_path: str | None = 'data/crossings.geojson',
        path: str | None = None,
        **extra: object,
) -> dict[str, object]:
    """A source reference of a layer event. `path` defaults to `resolved_path`."""
    if path is None:
        path = resolved_path
    out = dict(
        id=extra.pop('id', 'S1'),
        type=extra.pop('type', 'GeoJSONSource'),
        path=path,
        resolved_path=resolved_path,
        **extra,
    )
    return out


@pytest.fixture
def trail(tmp_path: Path) -> Trail:
    """A Trail on `tmp_path` that holds `map.jGIS` and tracks `*.jgis`."""
    (tmp_path / '.ontrail').write_text('./\n*.jgis\n', encoding='utf-8')
    (tmp_path / 'map.jGIS').write_text('{}', encoding='utf-8')
    out = Trail(tmp_path)
    return out


@pytest.fixture
def server(trail: Trail) -> Server:
    """A Server rooted at the project folder. Nothing listens on its URL."""
    info = JSON(
        url='http://localhost:8888/',
        root=trail.dir.parent,
        token=Secret('test-token'),
    )
    out = Server(servers=trail.jupyter.session.servers, number=1, json=info)
    return out
