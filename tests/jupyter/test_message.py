from __future__ import annotations

import asyncio
import json
from datetime import UTC, datetime
from pathlib import Path

import pytest

from trail import Trail
from trail.asset import Asset
from trail.cli.render import Renderer
from trail.event import AddAssetEvent, FileAccessEvent
from trail.jupyter.layer import LayerEvent, LayerV1Event, SourceV1Event
from trail.jupyter.message import Message
from trail.jupyter.notebook import ContentsServiceV1Event
from trail.jupyter.page import DocumentV1Event, ModeV1Event
from trail.jupyter.server import JSON, Secret, Server

from .conftest import (
    MAP_SCHEMA,
    document_event_json,
    layer_event_json,
    map_event_json,
    mode_event_json,
    receive_and_record,
    source_event_json,
    source_reference_dict,
    wait_until,
)


def test_focus_records_immediately_and_orders_each_page(
        trail: Trail,
        server: Server,
) -> None:
    for sequence, verb in [(3, 'activated'), (1, 'activated'), (2, 'deactivated')]:
        message = receive_and_record(
            server,
            document_event_json(verb, frontend_id='page-1', focus_seq=sequence),
        )
        assert message.event is not None
        assert isinstance(message.event, DocumentV1Event)
    receive_and_record(server, document_event_json('activated', frontend_id='page-2', focus_seq=1))
    events = trail.jupyter.focus(server=server.json.url, frontend_id='page-1')
    assert [
        event.focus_seq
        for event in events
    ] == [1, 2, 3]
    reopened = Trail(trail.dir)
    replayed = reopened.jupyter.focus(server=server.json.url, frontend_id='page-1')
    assert replayed.ids == events.ids
    assert server.counts.recorded == 4


def test_only_stream_retries_are_deduplicated(
        trail: Trail,
        server: Server,
) -> None:
    text = map_event_json('opened', stream='stream-a', seq=1)
    first = receive_and_record(server, text)
    duplicate = receive_and_record(server, text)
    text = map_event_json('opened', subject='99', stream='stream-b', seq=1)
    other_view = receive_and_record(server, text)
    assert first.event is not None
    assert other_view.event is not None
    assert duplicate.skip_reason == 'duplicate delivery'
    legacy = map_event_json('opened')
    assert receive_and_record(server, legacy).event is not None
    assert receive_and_record(server, legacy).event is not None
    assert server.counts.recorded == 4


@pytest.mark.parametrize('path', [None, '', 'unsaved_project', 'maps/unsaved_project'])
def test_unsaved_focus_is_not_attributed(
        path: str | None,
        trail: Trail,
        server: Server,
) -> None:
    message = receive_and_record(server, document_event_json('activated', path))
    assert message.skip_reason == 'unsaved'
    assert server.counts.skipped['unsaved'] == 1
    assert not server.messages


@pytest.mark.parametrize('path', ['../map.jGIS', '/map.jGIS', 'drive:map.jGIS', 'a/../../map.jGIS'])
def test_paths_outside_server_root_are_rejected(
        path: str,
        trail: Trail,
        server: Server,
) -> None:
    message = receive_and_record(server, map_event_json(path=path))
    assert message.skip_reason == 'outside root'
    assert message not in server.messages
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
    message = receive_and_record(server, map_event_json(path='other.jGIS'))
    assert message.skip_reason == 'outside project'
    assert server.counts.skipped['outside project'] == 1
    assert not server.messages


def test_missing_and_offtrailed_maps_are_skipped(
        trail: Trail,
        server: Server,
) -> None:
    missing = receive_and_record(server, map_event_json(path='missing.jGIS'))
    assert missing.skip_reason == 'file missing'
    path = trail.dir.parent / 'map.jGIS'
    trail.offtrail(path)
    removed = receive_and_record(server, map_event_json())
    assert removed.skip_reason == 'offtrailed'
    hidden = trail.dir.parent / '.hidden.jGIS'
    hidden.write_text('{}', encoding='utf-8')
    ignored = receive_and_record(server, map_event_json(path=hidden.name))
    assert ignored.skip_reason == 'offtrailed'


def test_new_matching_map_is_registered_before_its_event(
        trail: Trail,
        server: Server,
) -> None:
    path = trail.dir.parent / 'new.jGIS'
    path.write_text('{}', encoding='utf-8')
    message = receive_and_record(server, map_event_json(path=path.name))
    assert isinstance(trail.events.select[-2], AddAssetEvent)
    event = trail.events[message.event.id]
    assert event.entry is trail.assets[path]
    assert event.path == str(path)


def test_subject_follows_a_renamed_asset_and_not_a_replacement(
        trail: Trail,
        server: Server,
) -> None:
    path = trail.dir.parent / 'map.jGIS'
    moved = path.with_name('renamed.jGIS')

    async def run() -> None:
        async with trail.watchdog.session:
            first = receive_and_record(server, map_event_json(path=path.name))
            asset = first.event.entry
            path.rename(moved)
            await wait_until(lambda: asset.path == moved)
            path.write_text('{}', encoding='utf-8')
            await wait_until(lambda: path in trail.assets)
            updated = receive_and_record(server, map_event_json('activated', path=path.name))
            assert updated.event.entry is asset
            assert updated.path == str(moved)
            assert trail.assets[path] is not asset
            removed = receive_and_record(server, map_event_json('closed', path=path.name))
            assert removed.event.entry is asset

    asyncio.run(run())


def test_folder_rename_resolves_stale_paths_from_logged_moves(
        trail: Trail,
        server: Server,
) -> None:
    root = trail.dir.parent
    before = root / 'before'
    after = root / 'after'
    before.mkdir()
    (before / 'map.jGIS').write_text('{}', encoding='utf-8')

    async def run() -> None:
        async with trail.watchdog.session:
            first = receive_and_record(server, map_event_json(path='before/map.jGIS'))
            asset = first.event.entry
            before.rename(after)
            await wait_until(lambda: asset.path == after / 'map.jGIS')
            result = receive_and_record(
                server,
                map_event_json(path='before/map.jGIS', subject='99'),
            )
            assert result.event is not None
            assert result.path == str(after / 'map.jGIS')
            assert result.event.entry is asset

    asyncio.run(run())


def test_stale_path_follows_the_latest_logged_move(
        trail: Trail,
        server: Server,
) -> None:
    root = trail.dir.parent
    path = root / 'map.jGIS'
    first = root / 'first.jGIS'
    second = root / 'second.jGIS'

    async def write_map_then_rename_it(destination: Path) -> None:
        """Write a new map at `path`, wait until it is tracked, then rename it and wait for that."""
        path.write_text('{}', encoding='utf-8')
        await wait_until(lambda: path in trail.assets)
        asset = trail.assets[path]
        path.rename(destination)
        await wait_until(lambda: asset.path == destination)

    async def run() -> None:
        async with trail.watchdog.session:
            await write_map_then_rename_it(first)
            await write_map_then_rename_it(second)
            result = receive_and_record(server, map_event_json(path=path.name, subject='99'))
            assert result.path == str(second)
            assert result.event.entry is trail.assets[second]
            unknown = receive_and_record(server, map_event_json(path='unknown.jGIS'))
            assert unknown.skip_reason == 'file missing'

    asyncio.run(run())


def test_symlink_inside_server_can_resolve_into_project(
        trail: Trail,
        server: Server,
        tmp_path: Path,
) -> None:
    root = tmp_path / 'served'
    root.mkdir()
    (root / 'link.jGIS').symlink_to(tmp_path / 'map.jGIS')
    server.json = JSON(url=server.json.url, root=root, token=Secret('token'))
    result = receive_and_record(server, map_event_json(path='link.jGIS'))
    assert result.event is not None
    assert result.path == str(tmp_path / 'map.jGIS')


def test_unknown_and_bad_messages_do_not_end_the_feed(
        trail: Trail,
        server: Server,
) -> None:
    for text in ('broken', '[]', '{}', '{"schema_id": null}'):
        assert Message.from_text(server, text) is None
    payload = {
        'schema_id': 'https://other.invalid/v1',
        'action': 'anything',
    }
    assert Message.from_text(server, json.dumps(payload)) is None
    assert server.counts.other[payload['schema_id']] == 1
    payload = {
        'schema_id': MAP_SCHEMA,
        'verb': 'added',
        'object': [],
    }
    invalid = receive_and_record(server, json.dumps(payload))
    assert invalid.skip_reason == 'invalid payload'
    assert receive_and_record(server, map_event_json()).event is not None


def test_messages_are_bounded_and_keep_arrival_numbers(
        trail: Trail,
        server: Server,
) -> None:
    server.messages.limit = 2
    for _ in range(4):
        receive_and_record(server, map_event_json())
    assert [
        message.number
        for message in server.messages
    ] == [3, 4]
    assert len(trail.events.select('cls=JupyterEvent')) == 4


def test_layer_payload_including_filters_is_preserved(
        trail: Trail,
        server: Server,
) -> None:
    payload = {
        'schema_id': LayerV1Event.schema,
        'subject': '42',
        'verb': 'updated',
        'object': {
            'document_path': 'map.jGIS',
            'layer_id': 'L1',
            'old': {'filters': {}},
            'new': {'filters': {'logicalOp': 'all', 'appliedFilters': [{
                'feature': 'speed',
                'value': 20,
            }]}},
        },
    }
    message = receive_and_record(server, json.dumps(payload))
    event = message.event
    assert isinstance(event, LayerV1Event)
    assert event.data['object'] == payload['object']


def test_layers_link_a_tracked_resource(
        trail: Trail,
        server: Server,
) -> None:
    root = trail.dir.parent
    (root / 'data').mkdir()
    data = root / 'data' / 'crossings.geojson'
    data.write_text('{}', encoding='utf-8')
    [asset] = trail.assets.add({data: None})
    (root / 'maps').mkdir()
    (root / 'maps' / 'city.jGIS').write_text('{}', encoding='utf-8')
    shared = source_reference_dict('data/crossings.geojson', '../data/crossings.geojson')
    events = []
    for layer_id in ('L1', 'L2'):
        text = layer_event_json(path='maps/city.jGIS', layer_id=layer_id, local=True, source=shared)
        message = receive_and_record(server, text)
        assert isinstance(message.event, LayerEvent)
        events.append(message.event)
    for event in events:
        assert event.entry is not None
        assert event.entry.path == root / 'maps' / 'city.jGIS'
        assert event.source is not None
        assert event.source.asset is asset
        assert event.source.path == str(data)
        rows = dict(event.details())
        assert rows['source'] == 'GeoJSONSource'
        assert rows['source.path'] == str(data)
        assert rows['source.asset'] == asset.id
    ids = [
        event.id
        for event in events
    ]
    assert trail.events.select(f'source.asset={asset.id}').ids == ids
    reopened = Trail(trail.dir)
    for event in events:
        rebuilt = reopened.events[event.id]
        assert isinstance(rebuilt, LayerEvent)
        assert rebuilt.source is not None
        assert rebuilt.source.asset is reopened.assets[asset.id]
        assert rebuilt.to_record() == event.to_record()


def test_source_update_links_old_and_new(
        trail: Trail,
        server: Server,
) -> None:
    root = trail.dir.parent
    old = root / 'old.geojson'
    new = root / 'new.geojson'
    for path in (old, new):
        path.write_text('{}', encoding='utf-8')
    [old_asset] = trail.assets.add({old: None})
    text = source_event_json(
        'updated',
        local=False,
        old=source_reference_dict('old.geojson'),
        new=source_reference_dict('new.geojson'),
    )
    message = receive_and_record(server, text)
    event = message.event
    assert isinstance(event, SourceV1Event)
    assert event.is_local is False
    assert event.new.path == str(new)
    assert event.new.asset is None
    assert event.old.asset is old_asset
    rows = dict(event.details())
    assert rows['old'] == 'GeoJSONSource'
    assert rows['old.path'] == str(old)
    assert rows['new'] == 'GeoJSONSource'
    assert rows['new.asset'] == 'untracked'
    assert rows['old.asset'] == old_asset.id
    assert Renderer.verb(event) == 'updated'
    removed: Message = receive_and_record(
        server,
        source_event_json('removed', old=source_reference_dict('old.geojson')),
    )
    event = removed.event
    assert isinstance(event, SourceV1Event)
    assert event.old.asset is old_asset
    assert event.new is None


def test_source_follows_a_known_rename(
        trail: Trail,
        server: Server,
) -> None:
    root = trail.dir.parent
    before = root / 'before.geojson'
    before.write_text('{}', encoding='utf-8')
    [asset] = trail.assets.add({before: None})
    moved = root / 'moved.geojson'

    async def run() -> None:
        async with trail.watchdog.session:
            before.rename(moved)
            await wait_until(lambda: asset.path == moved)
            text = layer_event_json(source=source_reference_dict('before.geojson'))
            message = receive_and_record(server, text)
            assert isinstance(message.event, LayerEvent)
            assert message.event.source is not None
            assert message.event.source.asset is asset

    asyncio.run(run())


@pytest.mark.parametrize(
    'value',
    [
        {'id': 'S1', 'type': 'RasterSource', 'urls': ['https://tile.org/{z}/{x}/{y}.png']},
        {'id': 'S1', 'type': 'GeoJSONSource', 'inline': {'field': 'data', 'size': 12}},
        source_reference_dict('../outside.geojson'),
        source_reference_dict('/etc/passwd'),
        {'id': 'S1', 'type': 'GeoJSONSource', 'path': 'x.geojson'},
        'not a reference',
        None,
    ],
)
def test_unlinked_references_are_still_recorded(
        value: object,
        trail: Trail,
        server: Server,
) -> None:
    message = receive_and_record(server, layer_event_json(source=value))
    assert isinstance(message.event, LayerEvent)
    assert message.event.source is None
    rows = dict(message.event.details())
    assert 'source.path' not in rows


def test_untracked_file_outside_the_project_is_not_linked(
        tmp_path_factory: pytest.TempPathFactory,
        trail: Trail,
        server: Server,
) -> None:
    outside = tmp_path_factory.mktemp('server')
    (outside / 'x.geojson').write_text('{}', encoding='utf-8')
    project = trail.dir.parent
    root = project.parent
    server.json = JSON(url=server.json.url, root=root, token=Secret('token'))
    source = source_reference_dict(str(outside.relative_to(root) / 'x.geojson'))
    message = receive_and_record(
        server,
        layer_event_json(path=f'{project.name}/map.jGIS', source=source),
    )
    assert isinstance(message.event, LayerEvent)
    assert message.event.source is None
    assert dict(message.event.details())['source'] == f"GeoJSONSource {source['path']}"
    assert not outside.is_relative_to(project)


def test_untracked_file_inside_the_project_is_shown_untracked(
        trail: Trail,
        server: Server,
) -> None:
    (trail.dir.parent / 'loose.geojson').write_text('{}', encoding='utf-8')
    message = receive_and_record(
        server,
        layer_event_json(source=source_reference_dict('loose.geojson')),
    )
    event = message.event
    assert isinstance(event, LayerEvent)
    assert event.source is not None
    assert event.source.path == str(trail.dir.parent / 'loose.geojson')
    assert event.source.asset is None
    assert dict(event.details())['source.asset'] == 'untracked'
    assert 'loose.geojson' not in {
        asset.path.name
        for asset in trail.assets
    }


def test_created_map_is_recorded_as_created(
        trail: Trail,
        server: Server,
) -> None:
    message = receive_and_record(server, document_event_json('created'))
    event = message.event
    assert isinstance(event, DocumentV1Event)
    assert Renderer.verb(event) == 'created'
    assert not event.is_focus
    assert trail.events.select('verb=created').ids == [event.id]
    receive_and_record(server, document_event_json('activated', frontend_id='page-1', focus_seq=1))
    focus = trail.jupyter.focus(server=server.json.url, frontend_id='page-1')
    assert event.id not in focus.ids


def test_created_map_is_discovered_by_the_preset(
        trail: Trail,
        server: Server,
) -> None:
    created = trail.dir.parent / 'untitled.jGIS'
    created.write_text('{}', encoding='utf-8')
    message = receive_and_record(server, document_event_json('created', 'untitled.jGIS'))
    assert message.event is not None
    asset: Asset = trail.assets[created]
    assert message.event.entry is asset
    added: AddAssetEvent = trail.events.select('cls=AddAssetEvent').select[-1]
    assert added.rule == '*.jgis'
    assert trail.events.ids.index(added.id) < trail.events.ids.index(message.event.id)


def test_mode_and_focus_share_page_order(
        trail: Trail,
        server: Server,
) -> None:
    page = {'frontend_id': 'page-1'}
    arrivals = [
        mode_event_json('panning', 'identifying', focus_seq=4, **page),
        document_event_json('activated', focus_seq=1, **page),
        mode_event_json('identifying', 'panning', focus_seq=2, **page),
        document_event_json('deactivated', focus_seq=3, **page),
        mode_event_json('marking', 'panning', focus_seq=1, frontend_id='page-2'),
    ]
    for text in arrivals:
        assert receive_and_record(server, text).event is not None
    events = trail.jupyter.focus(server=server.json.url, frontend_id='page-1')
    assert [
        (type(event), event.focus_seq)
        for event in events
    ] == [
        (DocumentV1Event, 1),
        (ModeV1Event, 2),
        (DocumentV1Event, 3),
        (ModeV1Event, 4),
    ]
    reopened = Trail(trail.dir)
    replayed = reopened.jupyter.focus(server=server.json.url, frontend_id='page-1')
    assert replayed.ids == events.ids


def contents_save_event_json(path: str = 'map.jGIS') -> str:
    """The JSON text of the contents service event for a save of `path`."""
    payload = {
        'schema_id': ContentsServiceV1Event.schema,
        'action': 'save',
        'path': path,
    }
    out = json.dumps(payload)
    return out


def build_map_file_access_event(
        trail: Trail,
        event_type: str,
        started: float,
        ended: float,
) -> FileAccessEvent:
    """A FileAccessEvent of `map.jGIS` from `started` to `ended`. It is not logged."""
    path = trail.dir.parent / 'map.jGIS'
    event = FileAccessEvent(
        src_path=str(path),
        event_type=event_type,
        timestamp=datetime.fromtimestamp(ended, UTC),
        started=datetime.fromtimestamp(started, UTC),
    )
    event.entry = trail.assets[path]
    return event


def test_saves_of_one_file_are_one_run(
        trail: Trail,
        server: Server,
) -> None:
    session = trail.jupyter.session
    messages = [
        receive_and_record(server, contents_save_event_json(), at=at)
        for at in (1000, 1001, 1020)
    ]
    event = messages[0].event
    assert isinstance(event, ContentsServiceV1Event)
    assert all(message.event is event for message in messages)
    assert len(trail.events.select('cls=ContentsServiceV1Event')) == 0
    late: Message = receive_and_record(
        server,
        contents_save_event_json(),
        at=1020 + session.run_gap + 1,
    )
    [first] = trail.events.select('cls=ContentsServiceV1Event')
    assert first.saves == 3
    assert first.started.timestamp() == 1000
    assert first.timestamp.timestamp() == 1020
    assert {message.event.id for message in messages} == {first.id}
    assert late.event.saves == 1
    session.close_runs()
    assert [event.saves for event in trail.events.select('cls=ContentsServiceV1Event')] == [3, 1]
    assert server.counts.recorded == 2
    rows = dict(first.details())
    assert rows['verb'] == 'saved'
    assert rows['saves'] == 3
    reopened = Trail(trail.dir)
    assert reopened.events[first.id].to_record() == first.to_record()


def test_a_file_session_a_save_explains_joins_its_run(
        trail: Trail,
        server: Server,
) -> None:
    session = trail.jupyter.session
    receive_and_record(server, contents_save_event_json(), at=1000)
    assert session.claim(build_map_file_access_event(trail, 'modified', 999.998, 1000.002))
    # a read back by the room a moment later belongs to the same save
    assert session.claim(build_map_file_access_event(trail, 'opened', 1000.1, 1000.1))
    # another program's write five seconds later stays its own record
    assert not session.claim(build_map_file_access_event(trail, 'modified', 1005, 1005.1))
    # a creation is never folded into a save
    assert not session.claim(build_map_file_access_event(trail, 'created', 999.9, 1000))
    session.close_runs()
    [run] = trail.events.select('cls=ContentsServiceV1Event')
    assert run.writes == 2


def test_the_watchdog_offers_file_sessions_to_save_runs(
        trail: Trail,
        server: Server,
) -> None:
    trail.watchdog.observers.append(trail.jupyter.session.claim)
    receive_and_record(server, contents_save_event_json(), at=1000)
    session = trail.watchdog.session
    session.prepare(asyncio.new_event_loop())
    path = str(trail.dir.parent / 'map.jGIS')
    for offset, event_type in [(0, 'opened'), (0.001, 'modified'), (0.002, 'closed')]:
        session._add_fold(path, event_type, 1000 + offset)
    session._add_fold(path, 'opened', 1050)
    session._add_fold(path, 'modified', 1050.1)
    session._end_folds()
    session.loop.close()
    trail.jupyter.session.close_runs()
    folded = trail.events.select('cls=FileAccessEvent')
    assert [event.timestamp.timestamp() for event in folded] == [pytest.approx(1050.1)]
    [run] = trail.events.select('cls=ContentsServiceV1Event')
    assert run.writes == 1


def test_a_run_of_an_untracked_file_is_dropped(
        trail: Trail,
        server: Server,
) -> None:
    session = trail.jupyter.session
    message = receive_and_record(server, contents_save_event_json(), at=1000)
    trail.offtrail(trail.dir.parent / 'map.jGIS')
    session.close_runs()
    assert len(trail.events.select('cls=ContentsServiceV1Event')) == 0
    assert message.skip_reason == 'offtrailed'
    assert message.event is None
    assert server.counts.skipped['offtrailed'] == 1
