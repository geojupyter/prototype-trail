from __future__ import annotations

import json
from pathlib import Path

import pytest

from trail import Trail
from trail.event import AddAssetEvent, WatchdogEvent
from trail.jupyter.server import JSON, Secret, Server

from .conftest import MAP_SCHEMA, map_message


def test_only_stream_retries_are_deduplicated(
        trail: Trail,
        server: Server,
) -> None:
    consumer = trail.jupyter.session.consumer
    text = map_message('opened', stream='stream-a', seq=1)
    first = consumer.text_to_message(server, text)
    duplicate = consumer.text_to_message(server, text)
    text = map_message('opened', subject='99', stream='stream-b', seq=1)
    other_view = consumer.text_to_message(server, text)
    assert first.outcome == other_view.outcome == 'recorded'
    assert duplicate.reason == 'duplicate delivery'
    legacy = map_message('opened')
    assert consumer.text_to_message(server, legacy).outcome == 'recorded'
    assert consumer.text_to_message(server, legacy).outcome == 'recorded'
    assert server.counts.recorded == 4


@pytest.mark.parametrize('path', ['../map.jGIS', '/map.jGIS', 'drive:map.jGIS', 'a/../../map.jGIS'])
def test_paths_outside_server_root_are_rejected(
        path: str,
        trail: Trail,
        server: Server,
) -> None:
    assert trail.jupyter.session.consumer.text_to_message(server, map_message(path=path)) is None
    assert server.counts.skipped['outside root'] == 1


def test_home_root_does_not_attribute_another_project(
        trail: Trail,
        server: Server,
        tmp_path: Path,
) -> None:
    home = tmp_path / 'home'
    home.mkdir()
    (home / 'other.jGIS').write_text('{}', encoding='utf-8')
    server.json = JSON(url=server.json.url, root=home, token=Secret('token'))
    with pytest.warns(UserWarning, match='leaves 1 asset tracked'):
        trail.ontrail.remove('./')
    trail.ontrail.add('project/')
    assert trail.jupyter.session.consumer.text_to_message(server, map_message(path='other.jGIS')) is None
    assert server.counts.skipped['outside project'] == 1
    assert not trail.jupyter.session.messages


def test_missing_and_offtrailed_maps_are_skipped(
        trail: Trail,
        server: Server,
) -> None:
    consumer = trail.jupyter.session.consumer
    missing = consumer.text_to_message(server, map_message(path='missing.jGIS'))
    assert missing.reason == 'file missing'
    path = trail.dir.parent / 'map.jGIS'
    trail.offtrail(path)
    removed = consumer.text_to_message(server, map_message())
    assert removed.reason == 'offtrailed'
    hidden = trail.dir.parent / '.hidden.jGIS'
    hidden.write_text('{}', encoding='utf-8')
    ignored = consumer.text_to_message(server, map_message(path=hidden.name))
    assert ignored.reason == 'offtrailed'


def test_new_matching_map_is_registered_before_its_event(
        trail: Trail,
        server: Server,
) -> None:
    path = trail.dir.parent / 'new.jGIS'
    path.write_text('{}', encoding='utf-8')
    message = trail.jupyter.session.consumer.text_to_message(server, map_message(path=path.name))
    assert isinstance(trail.events.select[-2], AddAssetEvent)
    event = trail.events[message.event.id]
    assert event.entry is trail.assets[path]
    assert event.src_path == str(path)


def test_subject_follows_a_renamed_asset_and_not_a_replacement(
        trail: Trail,
        server: Server,
) -> None:
    consumer = trail.jupyter.session.consumer
    path = trail.dir.parent / 'map.jGIS'
    first = consumer.text_to_message(server, map_message())
    # no: keep implicit path/name in map_message() wherever any path will do, but here, `map.jGIS` specifically is important
    asset = first.event.entry
    moved = path.with_name('renamed.jGIS')
    path.rename(moved)
    event = WatchdogEvent(src_path=str(path), dest_path=str(moved), event_type='moved')
    event.apply(trail)
    path.write_text('{}', encoding='utf-8')
    trail.assets.scan(path)
    updated = consumer.text_to_message(server, map_message('activated'))
    assert updated.event.entry is asset
    assert updated.src_path == str(moved)
    assert trail.assets[path] is not asset
    removed = consumer.text_to_message(server, map_message('closed'))
    assert removed.event.entry is asset


def test_folder_rename_resolves_stale_paths_from_logged_moves(
        trail: Trail,
        server: Server,
) -> None:
    root = trail.dir.parent
    before = root / 'before'
    after = root / 'after'
    before.mkdir()
    (before / 'map.jGIS').write_text('{}', encoding='utf-8')
    consumer = trail.jupyter.session.consumer
    first = consumer.text_to_message(server, map_message(path='before/map.jGIS'))
    asset = first.event.entry
    before.rename(after)
    trail._moved(before, after)
    result = consumer.text_to_message(server, map_message(path='before/map.jGIS', subject='99'))
    assert result.outcome == 'recorded'
    assert result.src_path == str(after / 'map.jGIS')
    assert result.event.entry is asset


def test_stale_path_follows_the_latest_logged_move(
        trail: Trail,
        server: Server,
) -> None:
    root = trail.dir.parent
    path = root / 'map.jGIS'
    first = root / 'first.jGIS'
    second = root / 'second.jGIS'
    for destination in (first, second):
        path.write_text('{}', encoding='utf-8')
        trail.assets.scan(path)
        path.rename(destination)
        WatchdogEvent(src_path=str(path), dest_path=str(destination), event_type='moved').apply(trail)
    consumer = trail.jupyter.session.consumer
    result = consumer.text_to_message(server, map_message(subject='99'))
    assert result.src_path == str(second)
    assert result.event.entry is trail.assets[second]
    assert consumer.text_to_message(server, map_message(path='unknown.jGIS')).reason == 'file missing'


def test_symlink_inside_server_can_resolve_into_project(
        trail: Trail,
        server: Server,
        tmp_path: Path,
) -> None:
    root = tmp_path / 'served'
    root.mkdir()
    (root / 'link.jGIS').symlink_to(tmp_path / 'map.jGIS')
    server.json = JSON(url=server.json.url, root=root, token=Secret('token'))
    result = trail.jupyter.session.consumer.text_to_message(server, map_message(path='link.jGIS'))
    assert result.outcome == 'recorded'
    assert result.src_path == str(tmp_path / 'map.jGIS')


def test_unknown_and_bad_messages_do_not_end_the_feed(
        trail: Trail,
        server: Server,
) -> None:
    consumer = trail.jupyter.session.consumer
    for text in ('broken', '[]', '{}', '{"schema_id": null}'):
        assert consumer.text_to_message(server, text) is None
    payload = {
        'schema_id': 'https://other.invalid/v1',
        'action': 'anything',
    }
    assert consumer.text_to_message(server, json.dumps(payload)) is None
    assert server.counts.other[payload['schema_id']] == 1
    payload = {
        'schema_id': MAP_SCHEMA,
        'verb': 'added',
        'object': [],
    }
    invalid = consumer.text_to_message(server, json.dumps(payload))
    assert invalid.reason == 'invalid payload'
    assert consumer.text_to_message(server, map_message()).outcome == 'recorded'


def test_messages_are_bounded_and_keep_arrival_numbers(
        trail: Trail,
        server: Server,
) -> None:
    session = trail.jupyter.session
    session.messages.limit = 2
    for _ in range(4):
        session.consumer.text_to_message(server, map_message())
    assert [
        message.number
        for message in session.messages
    ] == [3, 4]
    assert len(trail.events.select('cls=JupyterEvent')) == 4
