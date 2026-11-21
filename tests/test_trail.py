from __future__ import annotations

import asyncio
import json
import sys
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory

import pytest

from trail import Trail
from trail.asset import Asset, DirAsset
from trail.checkpoint import Checkpoint
from trail.cli.render import Renderer
from trail.event import (
    AddAssetEvent,
    AddDirEvent,
    DirectoryAccessEvent,
    Event,
    InitTrailEvent,
    RemoveAssetEvent,
    RemoveDirEvent,
    WatchdogEvent,
)

# no watchdog backend other than inotify reports a file being opened
needs_opens = pytest.mark.skipif(sys.platform != 'linux', reason='only inotify reports opens')


class TestTrail:
    @staticmethod
    @contextmanager
    def folder_with_dataset_csv() -> Iterator[Path]:
        """Yield a temporary folder that holds `dataset.csv`."""
        with TemporaryDirectory() as temporary:
            root = Path(temporary).resolve()
            csv = root / "dataset.csv"
            csv.write_text("name,value\nexample,42\n", encoding="utf-8")
            yield root

    @staticmethod
    def collection_as_list[V](collection: Iterable[V]) -> list[V]:
        """The events or assets of `collection` as a list."""
        return list(collection)

    @staticmethod
    def write_ontrail_rules(
            root: Path,
            *rules: str,
    ) -> None:
        """Write an `.ontrail` with the given rules, one per line."""
        text = ''.join(
            f'{rule}\n'
            for rule in rules
        )
        (root / '.ontrail').write_text(text, encoding='utf-8')

    @staticmethod
    def first_opened_event_after(
            trail: Trail,
            csv: Path,
            previous: int,
    ) -> WatchdogEvent | None:
        """The first `opened` watchdog event of `csv` after `previous`, or None."""
        # the callers poll until this is not None
        return next((
            event
            for event in trail.events.select[previous:]
            if isinstance(event, WatchdogEvent)
               and event.get.event_type == "opened"
               and event.get.src_path == str(csv)
        ), None)

    @needs_opens
    def test_pathless_track_and_open(self) -> None:
        async def run() -> None:
            with self.folder_with_dataset_csv() as root:
                csv = root / "dataset.csv"
                trail = Trail()
                entry: Asset = trail.ontrail(csv)
                addition: AddAssetEvent = trail.events.select[0]
                assert isinstance(addition, AddAssetEvent)
                assert addition.entry is entry
                assert trail.watchdog.session.observer.is_alive()
                previous = len(trail.events)
                with csv.open(encoding="utf-8") as stream:
                    assert stream.read() == "name,value\nexample,42\n"
                async with asyncio.timeout(5):
                    while (
                            opened := self.first_opened_event_after(trail, csv, previous)
                    ) is None:
                        await asyncio.sleep(0.01)
                await trail.watchdog.session.stop()
                assert opened.entry is entry
                assert trail.dir is None
                assert trail.events.jsonl.path is None
                assert list(root.iterdir()) == [csv]

        asyncio.run(run())

    @needs_opens
    def test_passive_instantiation_observes_without_a_context(self) -> None:
        async def run() -> None:
            with self.folder_with_dataset_csv() as root:
                csv = root / "dataset.csv"
                trail = Trail()
                entry: Asset = trail.ontrail(csv)
                assert trail.watchdog.session.is_active
                assert trail.watchdog.session.observer.is_alive()
                previous = len(trail.events)
                with csv.open(encoding="utf-8") as stream:
                    assert stream.read() == "name,value\nexample,42\n"
                async with asyncio.timeout(5):
                    while (opened := self.first_opened_event_after(trail, csv, previous)) is None:
                        await asyncio.sleep(0.01)
                await trail.watchdog.session.stop()
                assert opened.entry is entry
                assert not trail.watchdog.session.is_active

        asyncio.run(run())

    @needs_opens
    def test_passive_instantiation_is_dormant_without_a_loop(self) -> None:
        with self.folder_with_dataset_csv() as root:
            csv = root / 'dataset.csv'
            trail = Trail()
            entry: Asset = trail.ontrail(csv)
            assert not trail.watchdog.session.start()
            assert not trail.watchdog.session.is_active
            assert root in trail.watchdog.desired()

            async def run() -> None:
                # the dormant membership becomes a live watch once a loop exists
                assert trail.watchdog.session.start()
                assert trail.watchdog.session.observer.is_alive()
                previous = len(trail.events)
                with csv.open(encoding='utf-8') as stream:
                    assert stream.read() == 'name,value\nexample,42\n'
                async with asyncio.timeout(5):
                    while (
                            opened := self.first_opened_event_after(trail, csv, previous)
                    ) is None:
                        await asyncio.sleep(0.01)
                await trail.watchdog.session.stop()
                assert opened.entry is entry

            asyncio.run(run())

    @needs_opens
    def test_the_session_context_starts_and_stops_a_run(self) -> None:
        with self.folder_with_dataset_csv() as root:
            csv = root / 'dataset.csv'
            trail = Trail()
            entry: Asset = trail.ontrail(csv)
            assert not trail.watchdog.session.is_active

            async def run() -> None:
                async with trail.watchdog.session:
                    assert trail.watchdog.session.is_active
                    observer = trail.watchdog.session.observer
                    assert observer.is_alive()
                    assert root in trail.watchdog.session.watches
                    previous = len(trail.events)
                    with csv.open(encoding='utf-8') as stream:
                        assert stream.read() == 'name,value\nexample,42\n'
                    async with asyncio.timeout(5):
                        while (
                                opened := self.first_opened_event_after(trail, csv, previous)
                        ) is None:
                            await asyncio.sleep(0.01)

                assert opened.entry is entry
                # the run is torn down, and the next one schedules what is desired again
                assert not trail.watchdog.session.is_active
                assert not observer.is_alive()
                assert not trail.watchdog.session
                assert root in trail.watchdog.desired()

                # native observers cannot restart, so a second context builds a new one
                async with trail.watchdog.session:
                    assert trail.watchdog.session.is_active
                    assert trail.watchdog.session.observer is not observer
                    assert trail.watchdog.session.observer.is_alive()
                    assert root in trail.watchdog.session.watches
                assert not trail.watchdog.session.is_active

            asyncio.run(run())

    def test_the_session_context_adopts_an_active_run(self) -> None:
        async def run() -> None:
            with self.folder_with_dataset_csv() as root:
                csv = root / 'dataset.csv'
                trail = Trail()
                trail.ontrail(csv)
                assert trail.watchdog.session.is_active
                observer = trail.watchdog.session.observer

                # entering the context must adopt the active run, not start a second one
                async with trail.watchdog.session:
                    assert trail.watchdog.session.observer is observer
                    assert trail.watchdog.session.is_active

                assert not trail.watchdog.session.is_active
                assert not observer.is_alive()

        asyncio.run(run())

    @needs_opens
    def test_persistent_track_open_and_new_session(self) -> None:
        async def run() -> None:
            with self.folder_with_dataset_csv() as root:
                csv = root / "dataset.csv"
                trail = Trail(root)
                entry: Asset = trail.ontrail(csv)
                previous = len(trail.events)
                with csv.open(encoding="utf-8") as stream:
                    assert stream.read() == "name,value\nexample,42\n"
                async with asyncio.timeout(5):
                    while (
                            opened := self.first_opened_event_after(trail, csv, previous)
                    ) is None:
                        await asyncio.sleep(0.01)
                # quiet this trail so the reloaded ones are the only writers
                await trail.watchdog.session.stop()
                assert opened.entry is entry
                records = [
                    event.to_record()
                    for event in trail.events
                ]
                stored = [
                    json.loads(line)
                    for line in trail.events.jsonl.path.read_text(
                        encoding="utf-8"
                    ).splitlines()
                ]
                assert stored == records
                process = await asyncio.create_subprocess_exec(
                    sys.executable,
                    "-c",
                    "import json, sys; from trail import Trail; "
                    "trail = Trail(sys.argv[1]); "
                    'print(json.dumps({"id": trail.id, '
                    '"events": [event.to_record() for event in trail.events], '
                    '"entry_id": trail.assets[sys.argv[2]].id}))',
                    str(root),
                    str(csv),
                    stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.PIPE,
                )
                stdout, stderr = await asyncio.wait_for(
                    process.communicate(),
                    timeout=5,
                )
                assert process.returncode == 0, stderr.decode()
                snapshot = json.loads(stdout)
                assert snapshot["id"] == trail.id
                assert snapshot["events"] == records
                assert snapshot["entry_id"] == entry.id
                restored = Trail(root)
                assert restored.id == trail.id
                assert [
                           event.to_record()
                           for event in restored.events
                       ] == records
                restored_entry: Asset = restored.assets[csv]
                assert restored_entry.id == entry.id
                # the first event adds the project directory's Dir
                assert all(
                    event.entry is restored_entry
                    for event in restored.events.select[1:]
                )
                previous = len(restored.events)
                with csv.open(encoding="utf-8") as stream:
                    assert stream.read() == "name,value\nexample,42\n"
                async with asyncio.timeout(5):
                    while (
                            reopened := self.first_opened_event_after(restored, csv, previous)
                    ) is None:
                        await asyncio.sleep(0.01)
                await restored.watchdog.session.stop()
                assert reopened.entry is restored_entry
                previous_ids = {
                    record["id"]
                    for record in records
                }
                assert reopened.id not in previous_ids
                third = Trail(root)
                assert reopened.id in third.events
                await third.watchdog.session.stop()

        asyncio.run(run())

    @needs_opens
    def test_untracked_file_stays_untracked_after_new_session(self) -> None:
        async def run() -> None:
            with self.folder_with_dataset_csv() as root:
                csv = root / 'dataset.csv'
                other_csv = root / 'other.csv'
                other_csv.write_text('name,value\nother,7\n', encoding='utf-8')
                # the reopened Trail rescans for csv files, which must not bring this one back
                trail = Trail(root)
                entry: Asset = trail.ontrail(csv)
                other_entry: Asset = trail.ontrail(other_csv)
                trail.offtrail(csv)
                await trail.watchdog.session.stop()
                restored = Trail(root)
                assert csv not in restored.assets
                removal: RemoveAssetEvent = restored.events.select[-1]
                assert isinstance(removal, RemoveAssetEvent)
                assert removal.entry.id == entry.id
                previous = len(restored.events)

                with csv.open(encoding='utf-8') as stream:
                    assert stream.read() == 'name,value\nexample,42\n'
                with other_csv.open(encoding='utf-8') as stream:
                    assert stream.read() == 'name,value\nother,7\n'
                async with asyncio.timeout(5):
                    while (
                            opened := self.first_opened_event_after(restored, other_csv, previous)
                    ) is None:
                        await asyncio.sleep(0.01)
                await restored.watchdog.session.stop()

                assert opened.entry.id == other_entry.id
                assert csv not in restored.assets
                assert self.collection_as_list(restored.events.select[previous:]) == [opened]
                reloaded = Trail(root)
                assert csv not in reloaded.assets
                await reloaded.watchdog.session.stop()

        asyncio.run(run())

    def test_a_new_trail_writes_its_project_directory_rule(self) -> None:
        with self.folder_with_dataset_csv() as root:
            trail = Trail(root)
            assert trail.ontrail[0] == './'
            assert trail.dirs[root].root
            assert root / 'dataset.csv' in trail.assets
            # the project directory is a Dir, not an asset, and it is the first thing logged
            assert root not in trail.assets
            addition: AddDirEvent = trail.events.select[0]
            assert isinstance(addition, AddDirEvent)
            assert addition.entry is trail.dirs[root]
            assert addition.rule == './'
            # removing it is logged, and is not retroactive
            with pytest.warns(UserWarning, match="leaves 1 asset tracked; offtrail removes it"):
                assert trail.ontrail.remove('./') == ['./']
            removal: RemoveDirEvent = trail.events.select[-1]
            assert isinstance(removal, RemoveDirEvent)
            assert removal.entry is addition.entry
            assert root / 'dataset.csv' in trail.assets
            reloaded = Trail(root)
            assert root not in reloaded.dirs
            assert len(reloaded.events) == len(trail.events)

    def test_a_trail_without_rules_watches_nothing(self) -> None:
        with self.folder_with_dataset_csv() as root:
            trail = Trail(root, ontrail=None)
            assert not (root / '.ontrail').exists()
            assert not trail.dirs
            assert not trail.assets
            assert not trail.watchdog.desired()

    def test_a_subdirectory_opens_the_enclosing_trail(self) -> None:
        with self.folder_with_dataset_csv() as root:
            trail = Trail(root)
            nested = root / 'a' / 'b'
            nested.mkdir(parents=True)
            opened = Trail(nested)
            assert opened.dir == root / '.trail'
            assert opened.id == trail.id
            assert not (nested / '.trail').exists()

    def test_the_nearest_trail_wins(self) -> None:
        with self.folder_with_dataset_csv() as root:
            inner = root / 'inner'
            inner.mkdir()
            Trail(root)
            Trail(inner / '.trail')
            nested = inner / 'deeper'
            nested.mkdir()
            assert Trail(nested).dir == inner / '.trail'

    def test_the_search_stops_at_a_ceiling_directory(self) -> None:
        with (
            self.folder_with_dataset_csv() as root,
            pytest.MonkeyPatch.context() as monkeypatch,
        ):
            Trail(root)
            ceiling = root / 'ceiling'
            nested = ceiling / 'project'
            nested.mkdir(parents=True)
            monkeypatch.setenv('TRAIL_CEILING_DIRECTORIES', str(ceiling))
            assert Trail(nested).dir == nested / '.trail'
            # the starting directory is searched even when it is a ceiling
            assert Trail(ceiling / '.trail').dir == ceiling / '.trail'
            assert Trail(ceiling).dir == ceiling / '.trail'

    def test_track_untrack_and_retrack_history_can_be_restored(self) -> None:
        with self.folder_with_dataset_csv() as root:
            csv = root / 'dataset.csv'
            trail = Trail(root)
            original_entry: Asset = trail.ontrail(csv)
            trail.offtrail(csv)
            current_entry: Asset = trail.ontrail(csv)
            assert current_entry.id != original_entry.id
            history = trail.events.jsonl.path.read_bytes()
            csv.unlink()

            restored = Trail(root)
            # the first event adds the project directory's Dir
            addition: AddAssetEvent = restored.events.select[1]
            removal: RemoveAssetEvent = restored.events.select[2]
            readdition: AddAssetEvent = restored.events.select[3]
            assert isinstance(addition, AddAssetEvent)
            assert isinstance(removal, RemoveAssetEvent)
            assert isinstance(readdition, AddAssetEvent)
            # the first was taken by the preset, the second tracked by hand
            assert addition.rule == '*.csv'
            assert readdition.rule is None
            assert addition.entry is removal.entry
            assert addition.entry.id == original_entry.id
            assert readdition.entry is restored.assets[csv]
            assert readdition.entry.id == current_entry.id
            assert restored.events.jsonl.path.read_bytes() == history

    @needs_opens
    def test_deleted_csv_history_can_be_restored(self) -> None:
        async def run() -> None:
            # open a workspace
            with self.folder_with_dataset_csv() as root:
                # track the dataset.csv inside th workspace
                csv = root / "dataset.csv"
                trail = Trail(root)
                entry: Asset = trail.ontrail(csv)
                previous = len(trail.events)
                with csv.open(encoding="utf-8") as stream:
                    assert stream.read() == "name,value\nexample,42\n"
                async with asyncio.timeout(5):
                    while self.first_opened_event_after(trail, csv, previous) is None:
                        await asyncio.sleep(0.01)
                # the deletion below must not be recorded
                await trail.watchdog.session.stop()
                records = [
                    event.to_record()
                    for event in trail.events
                ]
                csv.unlink()
                restored = Trail(root)
                assert restored.assets[csv].id == entry.id
                assert [
                           event.to_record()
                           for event in restored.events
                       ] == records
                await restored.watchdog.session.stop()

        asyncio.run(run())

    def test_select_slicing_after_tracking_changes(self) -> None:
        with self.folder_with_dataset_csv() as root:
            csv = root / 'dataset.csv'
            other_csv = root / 'other.csv'
            other_csv.write_text('name,value\nother,7\n', encoding='utf-8')
            trail = Trail()
            positions = trail.events.select
            assert self.collection_as_list(positions[:]) == []
            trail.ontrail(csv)
            first: AddAssetEvent = positions[-1]
            trail.ontrail(other_csv)
            second: AddAssetEvent = positions[-1]
            trail.offtrail(csv)
            third: RemoveAssetEvent = positions[-1]
            trail.ontrail(csv)
            fourth: AddAssetEvent = positions[-1]

            assert positions[0] is first
            assert positions[-1] is fourth
            assert self.collection_as_list(positions[:]) == [first, second, third, fourth]
            assert self.collection_as_list(positions[1:3]) == [second, third]
            assert self.collection_as_list(positions[:-1]) == [first, second, third]
            assert self.collection_as_list(positions[::2]) == [first, third]
            assert self.collection_as_list(positions[::-1]) == [fourth, third, second, first]
            assert self.collection_as_list(positions[10:]) == []
            assert len(positions[:]) == len(trail.events)
            assert trail.events.ids == [first.id, second.id, third.id, fourth.id]
            assert trail.events[first.id] is positions[0]
            assert isinstance(third, RemoveAssetEvent)

            trail.ontrail(csv)
            assert self.collection_as_list(positions[:]) == [first, second, third, fourth]
            trail.offtrail(other_csv)
            assert len(positions[:]) == 5
            assert isinstance(positions[-1], RemoveAssetEvent)
            assert positions[-1].entry is second.entry
            assert trail.events.ids[-1] == positions[-1].id

            try:
                positions[10]
            except IndexError:
                pass
            else:
                raise AssertionError('out-of-range positions must raise IndexError')

            try:
                positions[::0]
            except ValueError:
                pass
            else:
                raise AssertionError('zero slice steps must raise ValueError')

    def test_ontrail_and_offtrail_return_assets_or_lists(self) -> None:
        with self.folder_with_dataset_csv() as root:
            csv = root / 'dataset.csv'
            other_csv = root / 'other.csv'
            other_csv.write_text('name,value\nother,7\n', encoding='utf-8')
            missing_csv = root / 'missing.csv'
            trail = Trail()

            assert trail.ontrail() == []
            assert trail.offtrail() == []
            assert trail.offtrail(missing_csv) == []
            first: Asset = trail.ontrail(csv)
            assert first is trail.assets[csv]
            assert trail.ontrail(csv) is first
            assert len(trail.events) == 1
            assert trail.ontrail(csv, csv) == [first]
            assert len(trail.events) == 1

            added: list[Asset] = trail.ontrail(other_csv, csv, other_csv)
            second: Asset = trail.assets[other_csv]
            assert isinstance(added, list)
            assert added == [second, first]
            assert len(trail.events) == 2
            assert trail.offtrail(csv) is first
            assert trail.offtrail(csv) == []
            assert len(trail.events) == 3
            assert trail.offtrail(missing_csv, other_csv) == [second]
            assert len(trail.assets) == 0

            readded: list[Asset] = trail.ontrail(csv, other_csv)
            assert isinstance(readded, list)
            assert readded == [trail.assets[csv], trail.assets[other_csv]]
            removed = trail.offtrail(other_csv, csv, other_csv)
            assert isinstance(removed, list)
            assert isinstance(removed, list)
            assert removed == readded[::-1]
            assert len(trail.assets) == 0

    @needs_opens
    def test_select_survives_file_changes_and_reload(self) -> None:
        async def run() -> None:
            with self.folder_with_dataset_csv() as root:
                csv = root / 'dataset.csv'
                trail = Trail(root)
                entry: Asset = trail.ontrail(csv)
                previous = len(trail.events)
                with csv.open(encoding='utf-8') as stream:
                    assert stream.read() == 'name,value\nexample,42\n'
                async with asyncio.timeout(5):
                    while self.first_opened_event_after(trail, csv, previous) is None:
                        await asyncio.sleep(0.01)
                previous = len(trail.events)
                csv.write_text('name,value\nexample,43\n', encoding='utf-8')
                async with asyncio.timeout(5):
                    while not any(
                            event.event_type == 'modified'
                            and event.src_path == str(csv)
                            for event in trail.events.select[previous:]
                    ):
                        await asyncio.sleep(0.01)
                previous = len(trail.events)
                csv.unlink()
                async with asyncio.timeout(5):
                    while not any(
                            event.event_type == 'deleted'
                            and event.src_path == str(csv)
                            for event in trail.events.select[previous:]
                    ):
                        await asyncio.sleep(0.01)
                await trail.watchdog.session.stop()

                assert trail.events.select[-1].event_type == 'deleted'
                # the first event adds the project directory's Dir
                assert all(
                    event.entry is entry
                    for event in trail.events.select[1:]
                )
                history = trail.events.jsonl.path.read_bytes()
                expected_ids = trail.events.ids.copy()
                restored = Trail(root)
                assert restored.events.ids == expected_ids
                assert restored.events.select[0].id == expected_ids[0]
                assert restored.events.select[-1].id == expected_ids[-1]
                assert [
                           event.id
                           for event in restored.events.select[::-1]
                       ] == expected_ids[::-1]
                assert restored.assets[csv].id == entry.id
                restored.events.jsonl.read()
                assert restored.events.ids == expected_ids
                assert restored.events.jsonl.path.read_bytes() == history
                await restored.watchdog.session.stop()

        asyncio.run(run())

    def test_asset_positions_follow_tracking_changes(self) -> None:
        with self.folder_with_dataset_csv() as root:
            csv = root / 'dataset.csv'
            other_csv = root / 'other.csv'
            other_csv.write_text('name,value\nother,7\n', encoding='utf-8')
            directory = root / 'subdirectory'
            directory.mkdir()
            trail = Trail()
            assets = trail.assets.select
            first: Asset = trail.ontrail(csv)
            second: Asset = trail.ontrail(other_csv)
            tracked_directory = trail.ontrail(directory)
            assert isinstance(tracked_directory, DirAsset)

            assert tracked_directory.is_directory
            assert not first.is_directory
            assert self.collection_as_list(assets[:]) == [first, second, tracked_directory]
            assert self.collection_as_list(assets[::-1]) == [tracked_directory, second, first]
            assert trail.assets.ids == [first.id, second.id, tracked_directory.id]
            assert trail.assets[first.id] is assets[0]
            assert trail.assets[csv] is assets[0]
            assert trail.ontrail(csv) is first
            assert self.collection_as_list(assets[:]) == [first, second, tracked_directory]

            trail.offtrail(csv)
            assert self.collection_as_list(assets[:]) == [second, tracked_directory]
            readded: Asset = trail.ontrail(csv)
            assert readded.id != first.id
            # files and directories are interleaved in the order they were tracked
            assert self.collection_as_list(assets[:]) == [second, tracked_directory, readded]
            assert trail.assets.ids == [second.id, tracked_directory.id, readded.id]
            trail.offtrail(other_csv, csv, directory)
            assert self.collection_as_list(assets[:]) == []
            assert trail.assets.ids == []

    def test_assets_follow_a_directory_move(self) -> None:
        with self.folder_with_dataset_csv() as root:
            csv = root / 'dataset.csv'
            folder = root / 'folder'
            inner = folder / 'inner.csv'
            folder.mkdir()
            inner.write_text('name,value\ninner,1\n', encoding='utf-8')
            trail = Trail(root, ontrail=None)
            tracked: list[Asset] = trail.ontrail(inner, csv)

            renamed = root / 'renamed'

            async def run() -> None:
                async with trail.watchdog.session:
                    folder.rename(renamed)
                    async with asyncio.timeout(5):
                        while tracked[0].path == inner:
                            await asyncio.sleep(0.01)

            asyncio.run(run())

            assert self.collection_as_list(trail.assets) == tracked
            assert trail.assets[renamed / 'inner.csv'] is tracked[0]
            assert tracked[0].path == renamed / 'inner.csv'
            assert inner not in trail.assets
            # each repath is logged, so the move survives a reload
            restored = Trail(root)
            assert restored.assets.ids == trail.assets.ids
            assert restored.assets[renamed / 'inner.csv'].id == tracked[0].id

    def test_a_path_holds_one_asset_whichever_its_kind(self) -> None:
        with self.folder_with_dataset_csv() as root:
            path = root / 'subdirectory'
            path.mkdir()
            trail = Trail()
            directory = trail.ontrail(path)
            assert isinstance(directory, DirAsset)
            assert directory.is_directory
            path.rmdir()
            path.write_text('name,value\nnow,1\n', encoding='utf-8')
            events: list[Event] = list(trail.events)
            asset = Asset.from_path(path, trail=trail)
            asset._register()

            assert not asset.is_directory
            assert trail.assets[path] is asset
            assert self.collection_as_list(trail.assets) == [asset]
            assert trail.assets.get(directory.id) is None
            assert path not in trail.entries.untracked
            assert list(trail.events) == events

    def test_discovered_assets_survive_reload(self) -> None:
        async def run() -> None:
            with self.folder_with_dataset_csv() as root:
                self.write_ontrail_rules(root, './', '*.tsv')
                trail = Trail(root)
                tsv = root / 'discovered.tsv'
                directory = root / 'discovered_directory'
                nested = directory / 'nested.tsv'
                tsv.write_text('name,value\nother,7\n', encoding='utf-8')
                directory.mkdir()
                nested.write_text('name,value\nnested,8\n', encoding='utf-8')
                async with asyncio.timeout(5):
                    while (
                            tsv not in trail.assets
                            or nested not in trail.assets
                    ):
                        await asyncio.sleep(0.01)
                # the removals below must not be recorded
                await trail.watchdog.session.stop()

                file_entry: Asset = trail.assets[tsv]
                nested_entry: Asset = trail.assets[nested]
                # a new file is registered when its write session ends, after the new folder's scan
                assert self.collection_as_list(trail.assets) == [nested_entry, file_entry]
                # a new subfolder of a root is watched, but it is not a Dir
                assert list(trail.dirs.path2entry) == [root]
                assert trail.watchdog.covers(directory)
                rules = [
                    event.rule
                    for event in trail.events
                    if isinstance(event, AddAssetEvent)
                ]
                assert rules == ['*.tsv', '*.tsv']
                nested.unlink()
                tsv.unlink()
                directory.rmdir()
                history = trail.events.jsonl.path.read_bytes()
                restored = Trail(root)
                assert restored.assets.ids == trail.assets.ids
                assert restored.assets.select[0] is restored.assets[nested]
                assert restored.assets.select[0].id == nested_entry.id
                assert restored.assets.select[-1].id == file_entry.id
                assert restored.events.jsonl.path.read_bytes() == history
                restored.offtrail(tsv, nested)
                assert restored.assets.ids == []
                reloaded = Trail(root)
                assert self.collection_as_list(reloaded.assets) == []
                await restored.watchdog.session.stop()
                await reloaded.watchdog.session.stop()

        asyncio.run(run())

    def test_hex_ids_support_lookup_and_persistence(self) -> None:
        with self.folder_with_dataset_csv() as root:
            csv = root / 'dataset.csv'
            folder = root / 'folder'
            folder.mkdir()
            trail = Trail(root)
            entry: Asset = trail.ontrail(csv)
            directory = trail.ontrail(folder)
            assert isinstance(directory, DirAsset)
            checkpoint = Checkpoint(events=self.collection_as_list(trail.events))
            identifiers = [
                trail.id,
                entry.id,
                directory.id,
                checkpoint.id,
                *trail.events.ids,
            ]
            for identifier in identifiers:
                assert isinstance(identifier, str)
                assert len(identifier) == 32
                assert set(identifier) <= set('0123456789abcdef')

            assert trail.assets[entry.id] is entry
            assert trail.assets[directory.id] is directory
            assert trail.assets[entry.id] is trail.assets[str(csv)]
            assert trail.assets[directory.id] is trail.assets[folder]
            assert entry.id in trail.assets
            assert directory.id in trail.assets
            assert trail.assets[[entry.id, directory.id]] == (entry, directory)
            checkpoint_record = checkpoint.to_record()
            assert checkpoint_record['events'] == trail.events.ids
            restored_checkpoint = Checkpoint.from_record(**checkpoint_record)
            assert restored_checkpoint.to_record() == checkpoint_record

            restored = Trail(root)
            assert restored.id == trail.id
            assert restored.assets[entry.id].path == csv
            assert restored.assets[directory.id].path == folder
            assert restored.assets[directory.id].is_directory
            assert restored.events.ids == trail.events.ids

    def test_legacy_integer_ids_are_normalized_on_reload(self) -> None:
        with self.folder_with_dataset_csv() as root:
            csv = root / 'dataset.csv'
            # without rules, the asset's event is the only one
            trail = Trail(root, ontrail=None)
            entry: Asset = trail.ontrail(csv)
            event: AddAssetEvent = trail.events.select[0]
            legacy_metadata = {'id': int(trail.id, 16)}
            trail.json.path.write_text(json.dumps(legacy_metadata), encoding='utf-8')
            legacy_event = event.to_record()
            legacy_event['id'] = int(event.id, 16)
            legacy_event['entry'] = int(entry.id, 16)
            trail.events.jsonl.path.write_text(
                json.dumps(legacy_event) + '\n',
                encoding='utf-8',
            )

            restored = Trail(root)
            assert restored.id == trail.id
            assert restored.assets.ids == [entry.id]
            assert restored.events.ids == [event.id]
            assert restored.assets[entry.id] is restored.assets.select[0]
            assert restored.events[event.id].entry is restored.assets[entry.id]
            restored.offtrail(csv)
            reloaded = Trail(root)
            assert reloaded.id == trail.id
            assert csv not in reloaded.assets
            assert reloaded.events.ids == restored.events.ids

    @needs_opens
    def test_folder_auto_tracks_created_files_and_nested_subdirectories(self) -> None:
        async def run() -> None:
            with self.folder_with_dataset_csv() as root:
                self.write_ontrail_rules(root, '*.csv')
                trail = Trail(root)
                folder = root / 'folder'
                folder.mkdir()
                assert trail.ontrail.add('folder') == ['folder/']

                new_file = folder / 'new.csv'
                new_file.write_text('name,value\nnew,1\n', encoding='utf-8')
                async with asyncio.timeout(5):
                    while new_file not in trail.assets:
                        await asyncio.sleep(0.01)
                new_file_entry: Asset = trail.assets[new_file]

                previous = len(trail.events)
                with new_file.open(encoding='utf-8') as stream:
                    assert stream.read() == 'name,value\nnew,1\n'
                async with asyncio.timeout(5):
                    while (
                            opened := self.first_opened_event_after(trail, new_file, previous)
                    ) is None:
                        await asyncio.sleep(0.01)
                assert opened.entry is new_file_entry

                subdirectory = folder / 'nested'
                subdirectory.mkdir()
                nested_file = subdirectory / 'nested.csv'
                nested_file.write_text('name,value\nnested,2\n', encoding='utf-8')
                async with asyncio.timeout(5):
                    while nested_file not in trail.assets:
                        await asyncio.sleep(0.01)
                nested_file_entry: Asset = trail.assets[nested_file]
                await trail.watchdog.session.stop()

                # the dataset.csv beside the folder is outside every root
                assert root / 'dataset.csv' not in trail.assets
                assert new_file_entry.path == new_file
                assert nested_file_entry.path == nested_file
                # the new subfolder is watched, but gets no Dir
                assert list(trail.dirs.path2entry) == [folder]
                assert trail.watchdog.covers(subdirectory)

        asyncio.run(run())

    def test_renamed_file_keeps_its_resource_id(self) -> None:
        async def run() -> None:
            with self.folder_with_dataset_csv() as root:
                csv = root / 'dataset.csv'
                trail = Trail(root)
                entry: Asset = trail.ontrail(csv)
                identifier = entry.id
                renamed = root / 'renamed.csv'
                previous = len(trail.events)
                csv.rename(renamed)
                async with asyncio.timeout(5):
                    while not any(
                            event.event_type == 'moved'
                            and event.dest_path == str(renamed)
                            for event in trail.events.select[previous:]
                    ):
                        await asyncio.sleep(0.01)
                await trail.watchdog.session.stop()

                assert trail.assets[renamed] is entry
                assert entry.id == identifier
                assert entry.path == renamed
                assert csv not in trail.assets
                assert trail.assets.ids == [identifier]

                restored = Trail(root)
                assert restored.assets.ids == [identifier]
                assert restored.assets[renamed].id == identifier
                assert csv not in restored.assets
                await restored.watchdog.session.stop()

        asyncio.run(run())

    def test_renamed_folder_repaths_its_contents(self) -> None:
        async def run() -> None:
            with self.folder_with_dataset_csv() as root:
                self.write_ontrail_rules(root, './', '*.csv')
                folder = root / 'folder'
                nested = folder / 'nested'
                nested.mkdir(parents=True)
                inner = nested / 'inner.csv'
                inner.write_text('name,value\ninner,1\n', encoding='utf-8')
                trail = Trail(root)
                assert trail.watchdog.session.start()
                inner_entry: Asset = trail.assets[inner]
                identifiers = trail.assets.ids.copy()

                renamed = root / 'renamed'
                moved = renamed / 'nested' / 'inner.csv'
                folder.rename(renamed)
                async with asyncio.timeout(5):
                    while moved not in trail.assets:
                        await asyncio.sleep(0.01)
                await trail.watchdog.session.stop()

                assert trail.assets[moved] is inner_entry
                assert inner not in trail.assets
                assert trail.assets.ids == identifiers
                assert trail.watchdog.covers(renamed / 'nested')
                assert not trail.watchdog.covers(nested)

                restored = Trail(root)
                assert restored.assets.ids == identifiers
                assert restored.assets[moved].id == inner_entry.id
                await restored.watchdog.session.stop()

        asyncio.run(run())

    def test_a_container_is_tracked_whole(self) -> None:
        async def run() -> None:
            with self.folder_with_dataset_csv() as root:
                self.write_ontrail_rules(root, './', '*.zarr', '*.json')
                cube = root / 'cube.zarr'
                (cube / 'band').mkdir(parents=True)
                (cube / 'zarr.json').write_text('{}', encoding='utf-8')
                (cube / 'band' / '0').write_bytes(b'abc')
                trail = Trail(root)
                asset = trail.assets[cube]
                assert isinstance(asset, DirAsset)
                assert asset.is_directory
                assert asset.fingerprint[:2] == (2, 5)
                # its inside is never walked, whatever the rules say
                assert cube / 'zarr.json' not in trail.assets
                addition: AddAssetEvent = trail.events.select[1]
                assert addition.rule == '*.zarr'
                assert addition.st_size == 5
                # the project's recursive watch sees inside it
                assert trail.watchdog.covers(cube)
                assert trail.watchdog.covers(cube / 'band')

                trail.watchdog.session.idle_gap = 0.1
                trail.watchdog.session.debounce = 0
                assert trail.watchdog.session.start()
                previous = len(trail.events)
                (cube / 'zarr.json').write_text('{"a": 1}', encoding='utf-8')
                (cube / '1').write_bytes(b'd')
                (cube / 'band' / '1').write_bytes(b'e')
                async with asyncio.timeout(5):
                    while not trail.events.select[previous:]:
                        await asyncio.sleep(0.01)
                await trail.watchdog.session.stop()
                # the writes inside are recorded as one access to the container, not file by file
                [access] = self.collection_as_list(trail.events.select[previous:])
                assert isinstance(access, DirectoryAccessEvent)
                assert access.entry is asset
                assert access.src_path == str(cube)
                assert access.event_type == 'modified'
                assert access.count['modified'] > 0
                assert access.started <= access.timestamp
                assert cube / '1' not in trail.assets

                restored = Trail(root)
                assert restored.assets[cube].id == asset.id
                assert restored.assets[cube].is_directory
                await restored.watchdog.session.stop()

        asyncio.run(run())

    def test_a_tracked_directory_is_an_asset(self) -> None:
        with self.folder_with_dataset_csv() as root:
            self.write_ontrail_rules(root, './', '*.csv', '*.parquet')
            table = root / 'table'
            partition = table / 'year=2026'
            partition.mkdir(parents=True)
            (partition / 'part-0.parquet').write_bytes(b'x')
            (partition / 'part-0.csv').write_text('a\n', encoding='utf-8')
            trail = Trail(root)
            assert partition / 'part-0.parquet' in trail.assets
            absorbed = 'tracking table whole untracks 2 assets inside it'
            with pytest.warns(UserWarning, match=absorbed):
                hive = trail.ontrail(table)
            assert isinstance(hive, DirAsset)
            assert hive.is_directory
            assert trail.events.select[-1].rule is None
            # files already tracked inside are part of it now, and nothing new inside is walked
            assert partition / 'part-0.parquet' not in trail.assets
            assert partition / 'part-0.csv' not in trail.assets
            (partition / 'part-1.parquet').write_bytes(b'y')
            assert trail.assets.scan() == ()
            assert table not in trail.dirs

if __name__ == "__main__":
    if sys.platform != "linux":
        raise SystemExit("file opening requires Linux inotify")

    test_object = TestTrail()
    tests = [
        ("test_pathless_track_and_open", "pathless trail tracks an opened CSV"),
        (
            'test_passive_instantiation_observes_without_a_context',
            'passive instantiation observes without a context',
        ),
        (
            'test_passive_instantiation_is_dormant_without_a_loop',
            'passive instantiation stays dormant without a loop',
        ),
        (
            'test_the_session_context_starts_and_stops_a_run',
            'the session context starts and stops a run',
        ),
        (
            'test_the_session_context_adopts_an_active_run',
            'the session context adopts an active run',
        ),
        (
            "test_persistent_track_open_and_new_session",
            "persistent trail survives new sessions",
        ),
        (
            "test_untracked_file_stays_untracked_after_new_session",
            "untracked files stay untracked",
        ),
        (
            "test_deleted_csv_history_can_be_restored",
            "deleted CSV history is restored",
        ),
        (
            "test_track_untrack_and_retrack_history_can_be_restored",
            "tracking changes replay with stable entry identities",
        ),
        (
            'test_select_slicing_after_tracking_changes',
            'positional slicing follows real tracking changes',
        ),
        (
            'test_select_survives_file_changes_and_reload',
            'positional indexing survives real file changes and reload',
        ),
        (
            'test_ontrail_and_offtrail_return_assets_or_lists',
            'single paths return assets and multiple paths return lists',
        ),
        (
            'test_asset_positions_follow_tracking_changes',
            'asset positions follow tracking changes',
        ),
        (
            'test_assets_follow_a_directory_move',
            'assets follow a directory move without losing their places',
        ),
        (
            'test_a_path_holds_one_asset_whichever_its_kind',
            'a path holds one asset whichever its kind',
        ),
        (
            'test_discovered_assets_survive_reload',
            'discovered assets retain positions and identities after reload',
        ),
        (
            'test_hex_ids_support_lookup_and_persistence',
            'hexadecimal IDs support lookup and persistence',
        ),
        (
            'test_legacy_integer_ids_are_normalized_on_reload',
            'legacy integer IDs normalize to hexadecimal strings on reload',
        ),
        (
            'test_folder_auto_tracks_created_files_and_nested_subdirectories',
            'folders auto-track created files and nested subdirectories',
        ),
        (
            'test_renamed_file_keeps_its_resource_id',
            'renamed files keep their resource ID across a reload',
        ),
        (
            'test_renamed_folder_repaths_its_contents',
            'renamed folders repath their tracked contents',
        ),
        (
            'test_a_container_is_tracked_whole',
            'a container is tracked whole',
        ),
        (
            'test_a_tracked_directory_is_an_asset',
            'a tracked directory is an asset',
        ),
        (
            'test_the_search_stops_at_a_ceiling_directory',
            'test_the_search_stops_at_a_ceiling_directory'
        )
    ]

    for method_name, description in tests:
        getattr(test_object, method_name)()
        print(f"  ✓ {description}")


@pytest.mark.init_record
class TestInitialized:
    def test_a_new_project_logs_initialized_first(self, tmp_path: Path) -> None:
        root = tmp_path.resolve()
        (root / '.ontrail').write_text('# mine\n./\n*.csv\n', encoding='utf-8')
        (root / 'a.csv').write_text('a\n', encoding='utf-8')
        trail = Trail(root)
        first, *rest = trail.events
        assert isinstance(first, InitTrailEvent)
        assert first.entry is None
        assert first.trail_id == trail.id
        assert first.root == str(root)
        assert first.ontrail == ['./', '*.csv']
        assert first.offtrail == ['.*']
        assert [type(event) for event in rest] == [AddDirEvent, AddAssetEvent]
        assert Renderer.verb(first) == 'initialized'

    def test_reopening_keeps_one_initialized(self, tmp_path: Path) -> None:
        trail = Trail(tmp_path)
        [initialized] = trail.events.select('cls=InitTrailEvent')
        reopened = Trail(tmp_path)
        assert reopened.events.select('cls=InitTrailEvent').ids == [initialized.id]
        assert reopened.events[initialized.id].to_record() == initialized.to_record()

    def test_a_trail_without_a_directory_logs_nothing(self) -> None:
        trail = Trail()
        assert len(trail.events.select('cls=InitTrailEvent')) == 0
        assert trail.events.jsonl.path is None
