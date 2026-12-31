from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest

from trail import Trail
from trail.asset import Asset
from trail.event import AddAssetEvent
from trail.jupyter.event import JupyterEvent
from trail.jupyter.message import Message
from trail.jupyter.server import JSON, Secret, Server

from .conftest import MAP_SCHEMA, map_event_json, receive_and_record, wait_until


def test_only_stream_retries_are_deduplicated(
        trail: Trail,
        server: Server,
) -> None:
    text = map_event_json('opened', stream='stream-a', seq=1)
    first: Message | None = receive_and_record(server, text)
    duplicate: Message | None = receive_and_record(server, text)
    text = map_event_json('opened', subject='99', stream='stream-b', seq=1)
    other_view: Message | None = receive_and_record(server, text)
    assert first.event is not None
    assert other_view.event is not None
    assert duplicate.skip_reason == 'duplicate delivery'
    legacy = map_event_json('opened')
    assert receive_and_record(server, legacy).event is not None
    assert receive_and_record(server, legacy).event is not None
    assert server.counts.recorded == 4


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
    missing: Message | None = receive_and_record(server, map_event_json(path='missing.jGIS'))
    assert missing.skip_reason == 'file missing'
    path = trail.dir.parent / 'map.jGIS'
    trail.offtrail(path)
    removed: Message | None = receive_and_record(server, map_event_json())
    assert removed.skip_reason == 'offtrailed'
    path = trail.dir.parent / '.offtrailed.jGIS'
    path.write_text('{}', encoding='utf-8')
    offtrailed: Message | None = receive_and_record(server, map_event_json(path=path.name))
    assert offtrailed.skip_reason == 'offtrailed'


def test_new_matching_map_is_registered_before_its_event(
        trail: Trail,
        server: Server,
) -> None:
    path = trail.dir.parent / 'new.jGIS'
    path.write_text('{}', encoding='utf-8')
    message = receive_and_record(server, map_event_json(path=path.name))
    assert isinstance(trail.events.select[-2], AddAssetEvent)
    event = trail.events[message.event.id]
    assert isinstance(event, JupyterEvent)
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
            first: Message | None = receive_and_record(server, map_event_json(path=path.name))
            asset = first.event.entry
            assert isinstance(asset, Asset)
            path.rename(moved)
            await wait_until(lambda: asset.path == moved)
            path.write_text('{}', encoding='utf-8')
            await wait_until(lambda: path in trail.assets)
            updated: Message | None = receive_and_record(
                server,
                map_event_json('activated', path=path.name),
            )
            assert updated.event.entry is asset
            assert updated.path == str(moved)
            assert trail.assets[path] is not asset
            other: Message | None = receive_and_record(
                server,
                map_event_json(path=path.name, subject='99'),
            )
            assert other.event.entry is trail.assets[path]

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
            first: Message | None = receive_and_record(
                server,
                map_event_json(path='before/map.jGIS'),
            )
            asset = first.event.entry
            assert isinstance(asset, Asset)
            before.rename(after)
            await wait_until(lambda: asset.path == after / 'map.jGIS')
            result: Message | None = receive_and_record(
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
        """Write `path`, wait until tracked, rename it, and wait for the move."""
        path.write_text('{}', encoding='utf-8')
        await wait_until(lambda: path in trail.assets)
        asset: Asset = trail.assets[path]
        path.rename(destination)
        await wait_until(lambda: asset.path == destination)

    async def run() -> None:
        async with trail.watchdog.session:
            await write_map_then_rename_it(first)
            await write_map_then_rename_it(second)
            result: Message | None = receive_and_record(
                server,
                map_event_json(path=path.name, subject='99'),
            )
            assert result.path == str(second)
            assert result.event.entry is trail.assets[second]
            unknown: Message | None = receive_and_record(
                server,
                map_event_json(path='unknown.jGIS'),
            )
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
    result: Message | None = receive_and_record(server, map_event_json(path='link.jGIS'))
    assert result.event is not None
    assert result.path == str(tmp_path / 'map.jGIS')


def test_unknown_and_bad_messages_do_not_end_the_feed(
        trail: Trail,
        server: Server,
) -> None:
    for text in ('broken', '[]', '{}', '{"schema_id": null}'):
        assert receive_and_record(server, text) is None
    payload = {
        'schema_id': 'https://other.invalid/v1',
        'action': 'anything',
    }
    assert receive_and_record(server, json.dumps(payload)) is None
    assert server.counts.other[payload['schema_id']] == 1
    payload = {
        'schema_id': MAP_SCHEMA,
        'verb': 'added',
        'object': [],
    }
    invalid: Message | None = receive_and_record(server, json.dumps(payload))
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
