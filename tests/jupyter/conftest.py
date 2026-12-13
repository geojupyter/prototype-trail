from __future__ import annotations

import json
from pathlib import Path

import pytest

from trail import Trail
from trail.jupyter.message import Message
from trail.jupyter.server import JSON, Secret, Server
from trail.watchdog import WatchdogSession

MAP_SCHEMA = 'https://schema.jupytergis.org/events/test/v1'


def map_message(
        verb: str = 'opened',
        path: str | None = 'map.jGIS',
        subject: str = '42',
        **extra: object,
) -> str:
    payload = dict(
        schema_id=MAP_SCHEMA,
        subject=subject,
        verb=verb,
        object={'document_path': path},
        **extra,
    )
    out = json.dumps(payload)
    return out


def receive(
        server: Server,
        text: str,
        at: float | None = None,
) -> Message | None:
    message = Message.from_text(server, text, at=at)
    if message is not None:
        message.record()
    return message


@pytest.fixture
def trail(
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
) -> Trail:
    monkeypatch.setattr(WatchdogSession, 'reconcile', lambda self: None)
    (tmp_path / '.ontrail').write_text('./\n*.jgis\n', encoding='utf-8')
    (tmp_path / 'map.jGIS').write_text('{}', encoding='utf-8')
    out = Trail(tmp_path)
    return out


@pytest.fixture
def server(trail: Trail) -> Server:
    info = JSON(
        url='http://localhost:8888/',
        root=trail.dir.parent,
        token=Secret('test-token'),
    )
    out = Server(servers=trail.jupyter.session.servers, number=1, json=info)
    return out
