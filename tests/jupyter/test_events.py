from __future__ import annotations

import json
from dataclasses import dataclass
from typing import ClassVar

import pytest

from trail import Trail
from trail.cli.command import Query
from trail.event import Event
from trail.jupyter.event import JupyterEvent
from trail.jupyter.server import Server

from .conftest import MAP_SCHEMA, map_message


def test_null_entry_and_unknown_schema_survive_replay(
        trail: Trail,
        server: Server,
) -> None:
    path = trail.dir.parent / 'untracked.txt'
    path.write_text('{}', encoding='utf-8')
    data = json.loads(map_message(path=path.name))
    data['schema_id'] = 'https://schema.jupytergis.org/events/future/v7'
    message = trail.jupyter.session.consumer.text_to_message(server, json.dumps(data))
    event = trail.events[message.event.id]
    assert type(event) is JupyterEvent
    assert event.schema == data['schema_id']
    assert event.entry is None
    assert event.src_path == str(path)
    reopened = Trail(trail.dir)
    assert reopened.events[event.id].to_record() == event.to_record()
    assert reopened.events[event.id].entry is None


def test_payload_is_copied_and_selectable(trail: Trail) -> None:
    payload = {
        'verb': 'updated',
        'object': {
            'document_path': 'maps/city.jGIS',
            'new': {
                'visible': False,
                'parameters': {'circle-fill-color': '#dc8add', 'opacity': 0.35},
            },
        },
    }
    event = JupyterEvent(schema=MAP_SCHEMA, data=payload)
    event.apply(trail)
    payload['object']['new']['visible'] = True
    assert event.data['object']['new']['visible'] is False
    selection = trail.events.select(
        'cls=JupyterEvent data.object.new.visible=false '
        'data.object.new.parameters.opacity<0.5 '
        'data.object.new.parameters.circle-fill-color=#dc8add'
    )
    assert list(selection) == [event]


def test_jupyter_record_rebuilds_the_asset_after_log_clear(
        trail: Trail,
        server: Server,
) -> None:
    asset = trail.assets[trail.dir.parent / 'map.jGIS']
    trail.events.clear()
    message = trail.jupyter.session.consumer.text_to_message(server, map_message())
    reopened = Trail(trail.dir)
    event = reopened.events[message.event.id]
    assert event.entry.id == asset.id
    assert reopened.assets[asset.id] is event.entry


def test_registered_names_cannot_be_replaced() -> None:
    with pytest.raises(TypeError, match='already an event class'):
        type('JupyterEvent', (Event,), {'__module__': 'another.module'})

    @dataclass(kw_only=True, slots=True, repr=False)
    class TestSchemaEvent(JupyterEvent):
        """An event class registered for the map schema."""

        # schema URI the class registers for
        schema: ClassVar[str] = MAP_SCHEMA

    try:
        with pytest.raises(TypeError, match='already registered'):
            type('ConflictingSchemaEvent', (JupyterEvent,), {'schema': MAP_SCHEMA})
        assert JupyterEvent.registry[MAP_SCHEMA] is TestSchemaEvent
    finally:
        JupyterEvent.registry.pop(MAP_SCHEMA)
        Event.classes.pop('TestSchemaEvent')

    @dataclass(kw_only=True, slots=True, repr=False)
    class SlotsTestEvent(Event):
        """An event class made with slots."""

    assert Event.classes['SlotsTestEvent'] is SlotsTestEvent
    Event.classes.pop('SlotsTestEvent')


def test_query_preserves_payload_paths_and_resolves_entry_paths(
        trail: Trail,
        server: Server,
) -> None:
    message = trail.jupyter.session.consumer.text_to_message(server, map_message())
    query = Query(trail.events, trail.dir.parent)
    assert query('data.object.document_path=map.jGIS').ids == [message.event.id]
    assert query('cls=JupyterEvent entry.path=map.jGIS').ids == [message.event.id]
