from __future__ import annotations

import asyncio
import io
import json
import sys
import threading
import time
import warnings
from collections.abc import AsyncIterator, Callable, Iterable, Iterator
from contextlib import ExitStack, asynccontextmanager, contextmanager, redirect_stdout
from datetime import UTC, datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory

import pytest
from prompt_toolkit.application import create_app_session
from prompt_toolkit.input import create_pipe_input
from prompt_toolkit.output import DummyOutput
from watchdog.events import DirModifiedEvent, FileCreatedEvent, FileOpenedEvent

from trail import Trail, fmt
from trail.asset import DirAsset
from trail.cli.console import Console
from trail.event import OPS, DirectoryAccessEvent, Event, RemoveAssetEvent, WatchdogEvent
from trail.watchdog import WatchdogSession

from .playground import Playground, ZarrV3

# no watchdog backend other than inotify reports a file being opened
needs_opens = pytest.mark.skipif(sys.platform != 'linux', reason='only inotify reports opens')
# the temporary name zarr writes a key to before renaming it into place
PARTIAL = '.0123456789abcdef0123456789abcdef.partial'


class LoopThatIgnoresWakeups:
    """Stands in for the loop a session wakes."""

    def call_soon_threadsafe(
            self,
            callback: Callable[..., object],
            *args: object,
    ) -> None:
        """Ignore the wakeup. The tests call `consume` themselves."""


class TestDirectoryAccessEvent:
    """One access to a dirasset, as the log, a reload and the feed hold it."""

    @staticmethod
    @contextmanager
    def trail_with_tracked_zarr_cube() -> Iterator[tuple[Trail, DirAsset]]:
        """Yield a temporary Trail and the dirasset it tracks, `cube.zarr`."""
        with TemporaryDirectory() as temporary:
            root = Path(temporary).resolve()
            cube = root / 'cube.zarr'
            cube.mkdir()
            (cube / 'zarr.json').write_text('{}', encoding='utf-8')
            trail = Trail(root, ontrail=None)
            asset = trail.ontrail(cube)
            assert isinstance(asset, DirAsset)
            yield trail, asset

    @staticmethod
    def build_unlogged_access_event(asset: DirAsset) -> DirectoryAccessEvent:
        """Build an event for one open and 72 writes over 242 ms. It is not logged."""
        ended = datetime.now(UTC)
        count = dict.fromkeys(OPS, 0)
        count['opened'] = 1
        count['modified'] = 72
        event = DirectoryAccessEvent(
            src_path=str(asset.path),
            event_type='modified',
            timestamp=ended,
            started=ended - timedelta(milliseconds=242),
            count=count,
        )
        event.entry = asset
        return event

    def test_an_access_survives_a_reload(self) -> None:
        with self.trail_with_tracked_zarr_cube() as (trail, asset):
            event: DirectoryAccessEvent = self.build_unlogged_access_event(asset)
            assert event.apply(trail) is asset
            restored = Trail(trail.dir)
            replayed = restored.events[event.id]
            assert isinstance(replayed, DirectoryAccessEvent)
            assert replayed.entry is restored.assets[asset.id]
            assert replayed.started == event.started
            assert replayed.timestamp == event.timestamp
            assert replayed.count == event.count
            assert replayed.is_directory
            assert replayed.is_synthetic
            assert replayed.to_record() == event.to_record()

    def test_an_access_is_one_line_of_the_log(self) -> None:
        with self.trail_with_tracked_zarr_cube() as (trail, asset):
            event: DirectoryAccessEvent = self.build_unlogged_access_event(asset)
            event.apply(trail)
            lines = trail.events.jsonl.path.read_text(encoding='utf-8').splitlines()
            record = json.loads(lines[-1])
            assert len(lines) == 2
            assert record == {
                'id': event.id,
                'is_accepted': False,
                'timestamp': event.timestamp.isoformat(),
                'src_path': str(asset.path),
                'dest_path': '',
                'event_type': 'modified',
                'is_directory': True,
                'is_synthetic': True,
                'started': event.started.isoformat(),
                'count': {'opened': 1, 'created': 0, 'modified': 72, 'moved': 0, 'deleted': 0},
                'cls': 'DirectoryAccessEvent',
                'entry': asset.id,
                'entry_type': 'DirAsset',
            }

    def test_the_feed_renders_an_access(self) -> None:
        with ExitStack() as stack:
            trail, asset = stack.enter_context(self.trail_with_tracked_zarr_cube())
            pipe = stack.enter_context(create_pipe_input())
            stack.enter_context(create_app_session(input=pipe, output=DummyOutput()))
            console = Console(trail, asset.directory)
            event: DirectoryAccessEvent = self.build_unlogged_access_event(asset)
            event.apply(trail)
            with redirect_stdout(io.StringIO()):
                console.run.drain()
            rows = [
                ''.join(
                    fragment[1]
                    for fragment in row
                )
                for row in console.feed.rows
            ]
            assert '1. DirectoryAccessEvent' in rows
            assert '    src_path: cube.zarr' in rows
            assert '    event_type: modified' in rows
            assert f'    started: {fmt.clock(event.started)}' in rows
            assert '    count: opened 1, modified 72' in rows
            assert repr(event).endswith(
                f'started={fmt.clock(event.started)}, count=opened 1, modified 72)'
            )

    def test_cls_finds_accesses_and_their_base(self) -> None:
        with self.trail_with_tracked_zarr_cube() as (trail, asset):
            event: DirectoryAccessEvent = self.build_unlogged_access_event(asset)
            event.apply(trail)
            events = trail.events
            assert list(events.select('cls=DirectoryAccessEvent')) == [event]
            assert list(events.select('cls=WatchdogEvent')) == [event]
            assert len(events.select('cls=Event')) == 2
            assert list(events.select('event_type=modified')) == [event]
            assert list(events.select(f'started<{event.timestamp.isoformat()}')) == [event]


class TestAccesses:
    """
    Accesses counted and closed with explicit times, then logged by `consume`. No thread is
    involved, so counts and log order are exact.
    """

    @staticmethod
    @contextmanager
    def tracked_dirasset_with_manual_session() -> Iterator[tuple[Trail, DirAsset, WatchdogSession]]:
        """Yield a Trail, its zarr dirasset and a session with no thread."""
        with Playground() as playground:
            node = playground.zarr_store
            node.write_all_files_if_missing()
            trail = Trail(playground.path, ontrail=None)
            asset = trail.ontrail(node.path)
            assert isinstance(asset, DirAsset)
            session = trail.watchdog.session
            session.prepare(LoopThatIgnoresWakeups())
            session.publish()
            try:
                yield trail, asset, session
            finally:
                session.close()

    @staticmethod
    def directory_accesses(trail: Trail) -> list[DirectoryAccessEvent]:
        """The dirasset accesses in the log, oldest first."""
        return [
            event
            for event in trail.events
            if isinstance(event, DirectoryAccessEvent)
        ]

    def test_an_access_is_recorded_once(self) -> None:
        with self.tracked_dirasset_with_manual_session() as (trail, asset, session):
            session.accesses.count(asset.id, 'modified', 1000.0, 10.0)
            session.accesses.count(asset.id, 'modified', 1001.0, 11.0)
            session.accesses.close()
            assert not session.consume()
            [access] = self.directory_accesses(trail)
            assert access.entry is asset
            assert access.count['modified'] == 2
            session.accesses.close()
            session.consume()
            assert self.directory_accesses(trail) == [access]

    def test_an_access_closes_after_the_idle_gap(self) -> None:
        with self.tracked_dirasset_with_manual_session() as (trail, asset, session):
            idle_gap = trail.watchdog.session.idle_gap
            now = time.monotonic()
            session.accesses.count(asset.id, 'modified', 1000.0, now - idle_gap - 1)
            # closed by the consumer's deadline, as `run` closes it
            session.accesses.close(before=now - idle_gap)
            session.consume()
            assert len(self.directory_accesses(trail)) == 1
            session.accesses.count(asset.id, 'modified', 2000.0, now)
            session.accesses.close(before=now - idle_gap)
            session.consume()
            assert len(self.directory_accesses(trail)) == 1
            assert session.accesses.deadline() == now + idle_gap

    def test_a_gap_splits_an_access_even_when_the_loop_was_blocked(self) -> None:
        with self.tracked_dirasset_with_manual_session() as (trail, asset, session):
            idle_gap = trail.watchdog.session.idle_gap
            # the loop consumes nothing while all four are counted
            session.accesses.count(asset.id, 'modified', 1000.0, 10.0)
            session.accesses.count(asset.id, 'modified', 1001.0, 11.0)
            session.accesses.count(asset.id, 'opened', 1100.0, 12.0 + idle_gap)
            session.accesses.count(asset.id, 'opened', 1101.0, 13.0 + idle_gap)
            session.consume()
            [first] = self.directory_accesses(trail)
            assert first.count['modified'] == 2
            assert first.count['opened'] == 0
            assert first.timestamp == datetime.fromtimestamp(1001.0, UTC)
            assert session.accesses[asset.id].count['opened'] == 2

    def test_an_access_starts_at_its_first_event_and_ends_at_its_last(self) -> None:
        with self.tracked_dirasset_with_manual_session() as (trail, asset, session):
            for at in (1000.0, 1002.5, 1005.0):
                session.accesses.count(asset.id, 'opened', at, at)
            session.accesses.close()
            session.consume()
            [access] = self.directory_accesses(trail)
            assert access.started == datetime.fromtimestamp(1000.0, UTC)
            assert access.timestamp == datetime.fromtimestamp(1005.0, UTC)

    def test_an_empty_access_is_never_logged(self) -> None:
        with self.tracked_dirasset_with_manual_session() as (trail, asset, session):
            access = asset.access
            assert access.seen is None
            assert sum(access.count.values()) == 0
            assert session.accesses.deadline() is None
            session.accesses.close()
            assert not session.queue
            session.consume()
            assert not self.directory_accesses(trail)

    def test_an_open_that_no_program_made_is_not_counted(self) -> None:
        with self.tracked_dirasset_with_manual_session() as (trail, asset, session):
            chunk = str(asset.path / 'arr' / 'c' / '0' / '2')
            # on macOS, Trail reports a new file as opened if it is still being written
            session.handler.on_any_event(FileCreatedEvent(chunk))
            session.handler.on_any_event(FileOpenedEvent(chunk, is_synthetic=True))
            session.accesses.close()
            session.consume()
            [access] = self.directory_accesses(trail)
            assert access.count['created'] == 1
            assert access.count['opened'] == 0

    def test_events_lost_inside_a_dirasset_are_warned_about(self) -> None:
        with self.tracked_dirasset_with_manual_session() as (trail, asset, session):
            lost = DirModifiedEvent(str(asset.path / 'arr'), is_synthetic=True)
            session.handler.on_any_event(lost)
            with pytest.warns(UserWarning, match='Changes were lost'):
                session.consume()
            session.accesses.close()
            session.consume()
            assert not self.directory_accesses(trail)

    def test_clearing_the_events_drops_an_open_access(self) -> None:
        with self.tracked_dirasset_with_manual_session() as (trail, asset, session):
            session.accesses.count(asset.id, 'modified', 1000.0, 10.0)
            session.accesses.close()
            session.accesses.count(asset.id, 'modified', 2000.0, 20.0)
            trail.events.clear()
            assert not session.accesses
            assert not session.queue
            session.accesses.close()
            session.consume()
            assert not self.directory_accesses(trail)


class TestAccessesWatched:
    """
    Accesses counted from real filesystem events. The counts of a write in place vary, so they are
    only checked > 0. A read counts one open per file, and a rename counts once.
    """

    @staticmethod
    @asynccontextmanager
    async def trail_opener_with_short_delays() -> AsyncIterator[Callable[..., Trail]]:
        """Opens Trails that react at once, and stops every one of them on the way out."""
        trails: list[Trail] = []

        def open_trail(*args: object, **kwargs: object) -> Trail:
            """A Trail with no debounce that closes an access after 0.1 s of quiet."""
            trail = Trail(*args, **kwargs)
            trail.watchdog.session.idle_gap = 0.1
            trail.watchdog.session.debounce = 0
            trails.append(trail)
            return trail

        try:
            yield open_trail
        finally:
            for trail in trails:
                await trail.watchdog.session.stop()

    @staticmethod
    async def wait_until(predicate: Callable[[], bool]) -> None:
        """Wait until `predicate()` is true. Raise TimeoutError after 5 seconds."""
        async with asyncio.timeout(5):
            while not predicate():
                await asyncio.sleep(0.01)

    @staticmethod
    def directory_accesses_after(trail: Trail, previous: int = 0) -> list[DirectoryAccessEvent]:
        """The dirasset accesses logged after the first `previous` events."""
        return [
            event
            for event in trail.events.select[previous:]
            if isinstance(event, DirectoryAccessEvent)
        ]

    @staticmethod
    def write_ontrail_tracking_zarr_and_safe(playground: Playground) -> None:
        """Write an `.ontrail` that tracks every zarr and SAFE directory."""
        (playground.path / '.ontrail').write_text('./\n*.zarr\n*.safe\n', encoding='utf-8')

    @needs_opens
    def test_reading_a_dirasset_records_one_opened_access(self) -> None:
        with Playground() as playground:
            self.write_ontrail_tracking_zarr_and_safe(playground)
            playground.zarr_store.write_all_files_if_missing()

            async def run() -> None:
                async with self.trail_opener_with_short_delays() as open_trail:
                    trail = open_trail(playground.path)
                    asset = trail.assets[playground.zarr_store.path]
                    assert isinstance(asset, DirAsset)
                    previous = len(trail.events)
                    playground.zarr_store.read_files()
                    await self.wait_until(lambda: self.directory_accesses_after(trail, previous))
                    await asyncio.sleep(0.2)
                    [access] = self.directory_accesses_after(trail, previous)
                    assert access.entry is asset
                    assert access.event_type == 'opened'
                    assert access.count['opened'] == len(playground.zarr_store.files)
                    assert access.started <= access.timestamp

            asyncio.run(run())

    def test_writing_below_the_top_level_is_counted(self) -> None:
        with Playground() as playground:
            self.write_ontrail_tracking_zarr_and_safe(playground)
            playground.zarr_store.write_all_files_if_missing()

            async def run() -> None:
                async with self.trail_opener_with_short_delays() as open_trail:
                    trail = open_trail(playground.path)
                    previous = len(trail.events)
                    playground.zarr_store.write_files('arr/c/0/0', 'arr/c/1/0')
                    await self.wait_until(lambda: self.directory_accesses_after(trail, previous))
                    [access] = self.directory_accesses_after(trail, previous)
                    assert access.event_type == 'modified'
                    assert access.count['modified'] + access.count['created'] > 0
                    # nothing inside reached the log as an event of its own
                    assert len(trail.events) == previous + 1

            asyncio.run(run())

    @needs_opens
    def test_concurrent_reads_merge_into_one_access(self) -> None:
        with Playground() as playground:
            self.write_ontrail_tracking_zarr_and_safe(playground)
            playground.zarr_store.write_all_files_if_missing()

            async def run() -> None:
                async with self.trail_opener_with_short_delays() as open_trail:
                    trail = open_trail(playground.path)
                    previous = len(trail.events)
                    readers = [
                        threading.Thread(target=playground.zarr_store.read_files, args=(name,))
                        for name in playground.zarr_store.files
                        for _ in range(3)
                    ]
                    for reader in readers:
                        reader.start()
                    for reader in readers:
                        reader.join()
                    await self.wait_until(lambda: self.directory_accesses_after(trail, previous))
                    await asyncio.sleep(0.2)
                    [access] = self.directory_accesses_after(trail, previous)
                    assert access.event_type == 'opened'

            asyncio.run(run())

    @needs_opens
    def test_reading_a_band_of_a_safe_product_is_recorded(self) -> None:
        with Playground() as playground:
            self.write_ontrail_tracking_zarr_and_safe(playground)
            safe = playground.safe_product
            safe.write_all_files_if_missing()

            async def run() -> None:
                async with self.trail_opener_with_short_delays() as open_trail:
                    trail = open_trail(playground.path)
                    asset = trail.assets[safe.path]
                    assert isinstance(asset, DirAsset)
                    previous = len(trail.events)
                    safe.read_files('GRANULE/L2A_T33UUP/IMG_DATA/R10m/T33UUP_B04_10m.jp2')
                    await self.wait_until(lambda: self.directory_accesses_after(trail, previous))
                    [access] = self.directory_accesses_after(trail, previous)
                    assert access.entry is asset
                    assert access.event_type == 'opened'

            asyncio.run(run())

    def test_a_temp_file_renamed_into_place_is_a_write(self) -> None:
        with Playground() as playground:
            self.write_ontrail_tracking_zarr_and_safe(playground)
            playground.zarr_store.write_all_files_if_missing()
            chunk = playground.zarr_store.path / 'arr' / 'c' / '0' / '1'
            temporary = Path(f'{chunk}{PARTIAL}')

            async def run() -> None:
                async with self.trail_opener_with_short_delays() as open_trail:
                    trail = open_trail(playground.path)
                    previous = len(trail.events)
                    temporary.write_bytes(b'chunk')
                    temporary.rename(chunk)
                    await self.wait_until(lambda: self.directory_accesses_after(trail, previous))
                    [access] = self.directory_accesses_after(trail, previous)
                    assert access.event_type == 'modified'
                    assert access.count == {
                        'opened': 0,
                        'created': 0,
                        'modified': 1,
                        'moved': 0,
                        'deleted': 0,
                    }
                    # the temporary file is an ordinary file, and nothing tracks it
                    assert len(trail.assets) == 1

            asyncio.run(run())

    @needs_opens
    def test_lock_files_leave_a_read_a_read(self) -> None:
        with Playground() as playground:
            playground.file_geodatabase.write_all_files_if_missing()
            lock = playground.file_geodatabase.path / '_gdb.host.1234.5678.sr.lock'

            async def run() -> None:
                async with self.trail_opener_with_short_delays() as open_trail:
                    trail = open_trail(playground.path, ontrail=None)
                    trail.ontrail(playground.file_geodatabase.path)
                    previous = len(trail.events)
                    lock.touch()
                    playground.file_geodatabase.read_files(
                        'a00000009.gdbtable',
                        'a00000009.gdbtablx',
                    )
                    lock.unlink()
                    await self.wait_until(lambda: self.directory_accesses_after(trail, previous))
                    [access] = self.directory_accesses_after(trail, previous)
                    assert access.event_type == 'opened'
                    assert access.count['opened'] == 2
                    assert access.count['created'] == 0
                    assert access.count['deleted'] == 0

            asyncio.run(run())

    def test_untracking_a_dirasset_records_its_access_first(self) -> None:
        with Playground() as playground:
            self.write_ontrail_tracking_zarr_and_safe(playground)
            playground.zarr_store.write_all_files_if_missing()

            async def run() -> None:
                async with self.trail_opener_with_short_delays() as open_trail:
                    trail = open_trail(playground.path)
                    # nothing closes by itself before the dirasset is untracked
                    trail.watchdog.session.idle_gap = 60
                    asset = trail.assets[playground.zarr_store.path]
                    playground.zarr_store.write_files('arr/c/0/0')
                    await self.wait_until(lambda: asset.access.seen is not None)
                    trail.offtrail(asset.path)
                    access = trail.events.select[-2]
                    removal = trail.events.select[-1]
                    assert isinstance(access, DirectoryAccessEvent)
                    assert access.entry is asset
                    assert isinstance(removal, RemoveAssetEvent)
                    assert removal.entry is asset

            asyncio.run(run())

    def test_stopping_records_every_open_access(self) -> None:
        with Playground() as playground:
            self.write_ontrail_tracking_zarr_and_safe(playground)
            playground.zarr_store.write_all_files_if_missing()
            playground.file_geodatabase.write_all_files_if_missing()

            async def run() -> None:
                trail = Trail(playground.path)
                trail.ontrail(playground.file_geodatabase.path)
                trail.watchdog.session.debounce = 0
                # nothing closes by itself before stop()
                trail.watchdog.session.idle_gap = 60
                previous = len(trail.events)
                playground.zarr_store.write_files('arr/c/0/0')
                playground.file_geodatabase.write_files('a00000009.gdbtable')
                zarr = trail.assets[playground.zarr_store.path]
                assert isinstance(zarr, DirAsset)
                gdb = trail.assets[playground.file_geodatabase.path]
                assert isinstance(gdb, DirAsset)
                assets: list[DirAsset] = [zarr, gdb]
                await self.wait_until(
                    lambda: all(
                        asset.access.seen is not None
                        for asset in assets
                    )
                )
                await trail.watchdog.session.stop()
                entries: list[DirAsset | None] = [
                    access.entry
                    for access in self.directory_accesses_after(trail, previous)
                ]
                assert entries == assets

            asyncio.run(run())

    def test_a_cancelled_consumer_records_its_accesses(self) -> None:
        with Playground() as playground:
            self.write_ontrail_tracking_zarr_and_safe(playground)
            playground.zarr_store.write_all_files_if_missing()
            trail = Trail(playground.path)
            asset = trail.assets[playground.zarr_store.path]
            assert isinstance(asset, DirAsset)
            previous = len(trail.events)

            async def run() -> None:
                assert trail.watchdog.session.start()
                trail.watchdog.session.debounce = 0
                trail.watchdog.session.idle_gap = 60
                playground.zarr_store.write_files('arr/c/0/0')
                # the writer opens the store's metadata before it writes the chunk
                await self.wait_until(lambda: asset.access.count['modified'] > 0)

            # a script that never stops: asyncio.run cancels the consumer as it returns
            asyncio.run(run())
            assert not trail.watchdog.session
            [access] = self.directory_accesses_after(trail, previous)
            assert access.entry is asset
            assert access.event_type == 'modified'


class TestLifecycle:
    """A dirasset deleted, rewritten and moved while it is watched, and the accesses around it."""

    trail_opener_with_short_delays = staticmethod(
        TestAccessesWatched.trail_opener_with_short_delays,
    )
    wait_until = staticmethod(TestAccessesWatched.wait_until)

    @staticmethod
    def watchdog_events_after(trail: Trail, previous: int) -> list[WatchdogEvent]:
        """The events after the first `previous`, each one checked to be a watchdog event."""
        out = []
        for event in trail.events.select[previous:]:
            assert isinstance(event, WatchdogEvent)
            out.append(event)
        return out

    @staticmethod
    def event_labels(events: Iterable[Event]) -> list[str]:
        """Name each event: `access`, the watchdog event type, or the class name."""
        out = []
        for event in events:
            if isinstance(event, DirectoryAccessEvent):
                out.append('access')
            elif isinstance(event, WatchdogEvent):
                out.append(event.event_type)
            else:
                out.append(type(event).__name__)
        return out

    @staticmethod
    def write_ontrail_rules(
            playground: Playground,
            *rules: str,
    ) -> None:
        """Write an `.ontrail` with the given rules, one per line."""
        text = ''.join(
            f'{rule}\n'
            for rule in rules
        )
        (playground.path / '.ontrail').write_text(text, encoding='utf-8')

    def test_an_access_is_recorded_before_the_dirasset_is_deleted(self) -> None:
        with Playground() as playground:
            self.write_ontrail_rules(playground, './', '*.zarr')
            store = playground.zarr_store
            store.write_all_files_if_missing()

            async def run() -> None:
                async with self.trail_opener_with_short_delays() as open_trail:
                    trail = open_trail(playground.path)
                    asset = trail.assets[store.path]
                    assert isinstance(asset, DirAsset)
                    previous = len(trail.events)
                    store.write_files('arr/c/0/0')
                    store.delete_from_disk()
                    await self.wait_until(
                        lambda: 'deleted' in self.event_labels(trail.events.select[previous:])
                    )
                    await asyncio.sleep(0.2)
                    recorded: list[WatchdogEvent] = self.watchdog_events_after(trail, previous)
                    assert self.event_labels(recorded) == ['access', 'deleted']
                    assert all(
                        event.entry is asset
                        for event in recorded
                    )
                    assert recorded[0].count['deleted'] > 0
                    # it stays tracked, and missing
                    assert trail.assets[store.path] is asset

            asyncio.run(run())

    def test_rewriting_a_dirasset_in_place_keeps_its_id(self) -> None:
        with Playground() as playground:
            self.write_ontrail_rules(playground, './', '*.zarr')
            store = playground.zarr_store
            store.write_all_files_if_missing()

            async def run() -> None:
                async with self.trail_opener_with_short_delays() as open_trail:
                    trail = open_trail(playground.path)
                    asset = trail.assets[store.path]
                    assert isinstance(asset, DirAsset)
                    previous = len(trail.events)
                    # as to_zarr(mode='w') does
                    store.delete_then_write_all_files()
                    await self.wait_until(lambda: len(trail.events.select[previous:]) >= 4)
                    await asyncio.sleep(0.2)
                    recorded: list[WatchdogEvent] = self.watchdog_events_after(trail, previous)
                    assert self.event_labels(recorded) == ['access', 'deleted', 'created', 'access']
                    assert all(
                        event.entry is asset
                        for event in recorded
                    )
                    assert recorded[0].count['deleted'] > 0
                    assert recorded[-1].count['created'] > 0
                    assert recorded[-1].count['deleted'] == 0
                    assert trail.assets[store.path] is asset

            asyncio.run(run())

    def test_a_dirasset_renamed_in_its_parent_keeps_its_id(self) -> None:
        with Playground() as playground:
            self.write_ontrail_rules(playground, './', '*.zarr')
            store = playground.zarr_store
            store.write_all_files_if_missing()
            renamed = playground.path / 'renamed.zarr'

            async def run() -> None:
                async with self.trail_opener_with_short_delays() as open_trail:
                    trail = open_trail(playground.path)
                    asset = trail.assets[store.path]
                    assert isinstance(asset, DirAsset)
                    previous = len(trail.events)
                    store.write_files('arr/c/0/0')
                    store.path.rename(renamed)
                    await self.wait_until(lambda: asset.path == renamed)
                    recorded: list[WatchdogEvent] = self.watchdog_events_after(trail, previous)
                    assert self.event_labels(recorded) == ['access', 'moved']
                    assert recorded[0].src_path == str(store.path)
                    assert recorded[1].dest_path == str(renamed)
                    assert trail.assets[renamed] is asset
                restored = Trail(playground.path)
                assert restored.assets[renamed].id == asset.id
                # reopening on a running loop starts a session; stop it before the playground goes
                await restored.watchdog.session.stop()

            asyncio.run(run())

    def test_a_dirasset_moved_between_watches_keeps_its_id(self) -> None:
        with Playground() as playground:
            # two Dirs and no project root, so each is a watch of its own
            self.write_ontrail_rules(playground, 'a/', 'b/', '*.zarr')
            source = playground.subdir('a')
            source.make_folder()
            playground.subdir('b').make_folder()
            store = ZarrV3(source, 'cube')
            store.write_all_files_if_missing()
            moved = playground.path / 'b' / 'cube.zarr'

            async def run() -> None:
                async with self.trail_opener_with_short_delays() as open_trail:
                    trail = open_trail(playground.path)
                    assert list(trail.watchdog.session.watches) == [
                        source.path,
                        playground.path / 'b',
                        playground.path,
                    ]
                    # the deletion at the source comes half a second after the creation
                    trail.watchdog.session.settle = 0.55
                    asset = trail.assets[store.path]
                    assert isinstance(asset, DirAsset)
                    previous = len(trail.events)
                    store.path.rename(moved)
                    await self.wait_until(lambda: asset.path == moved)
                    await trail.watchdog.session.stop()
                    recorded: list[WatchdogEvent] = self.watchdog_events_after(trail, previous)
                    # watchdog also reports each file of the store created at the destination,
                    # and those it reports after the loop has handed the new root to the handler
                    # are counted into an access there
                    kinds = self.event_labels(recorded)
                    assert kinds[0] == 'moved'
                    assert set(kinds[1:]) <= {'access'}
                    assert all(
                        event.entry is asset
                        for event in recorded
                    )
                    for access in recorded[1:]:
                        assert access.src_path == str(moved)
                        assert access.count['deleted'] == 0
                    assert trail.assets[moved] is asset
                    assert asset.inode == (moved.stat().st_dev, moved.stat().st_ino)
                restored = Trail(playground.path)
                assert restored.assets[moved].id == asset.id
                # reopening on a running loop starts a session; stop it before the playground goes
                await restored.watchdog.session.stop()

            asyncio.run(run())

    def test_an_ancestor_rename_records_the_access_at_the_old_path(self) -> None:
        with Playground() as playground:
            self.write_ontrail_rules(playground, './', 'data/', '*.zarr')
            data = playground.subdir('data')
            data.make_folder()
            store = ZarrV3(data, 'cube')
            store.write_all_files_if_missing()
            old = store.path
            renamed = playground.path / 'renamed'

            async def run() -> None:
                async with self.trail_opener_with_short_delays() as open_trail:
                    trail = open_trail(playground.path)
                    asset = trail.assets[old]
                    assert isinstance(asset, DirAsset)
                    previous = len(trail.events)
                    with warnings.catch_warnings(record=True):
                        warnings.simplefilter('always')
                        store.write_files('arr/c/0/0')
                        data.path.rename(renamed)
                        await self.wait_until(lambda: asset.path == renamed / 'cube.zarr')
                    recorded: list[WatchdogEvent] = self.watchdog_events_after(trail, previous)
                    assert self.event_labels(recorded)[0] == 'access'
                    assert recorded[0].src_path == str(old)
                    assert recorded[0].entry is asset
                    assert 'access' not in self.event_labels(recorded)[1:]
                    assert recorded[-1].entry is asset
                    assert recorded[-1].dest_path == str(renamed / 'cube.zarr')

            asyncio.run(run())


class TestConsole:
    """What the console shows of accesses: the header's count, and the ones stop() logs."""

    wait_until = staticmethod(TestAccessesWatched.wait_until)

    @staticmethod
    def console_header_text(console: Console) -> str:
        """The text of the console's header, without its styles."""
        return ''.join(
            fragment[1]
            for fragment in console.renderer.header()
        )

    def test_the_header_counts_open_accesses(self) -> None:
        with ExitStack() as stack:
            trail, asset, session = stack.enter_context(
                TestAccesses.tracked_dirasset_with_manual_session(),
            )
            pipe = stack.enter_context(create_pipe_input())
            stack.enter_context(create_app_session(input=pipe, output=DummyOutput()))
            console = Console(trail, asset.directory)
            assert 'accesses' not in self.console_header_text(console)
            # an empty access, made by reading one, is not open
            assert asset.access.seen is None
            assert 'accesses' not in self.console_header_text(console)
            session.accesses.count(asset.id, 'opened', 1000.0, 10.0)
            assert '  events 1  accesses 1  idle' in self.console_header_text(console)
            session.accesses.close()
            assert 'accesses' not in self.console_header_text(console)

    def test_the_feed_prints_the_accesses_stop_closed(self) -> None:
        with ExitStack() as stack:
            playground = stack.enter_context(Playground())
            store = playground.zarr_store
            store.write_all_files_if_missing()
            pipe = stack.enter_context(create_pipe_input())
            stack.enter_context(create_app_session(input=pipe, output=DummyOutput()))
            trail = Trail(playground.path, ontrail=None)
            asset = trail.ontrail(store.path)
            assert isinstance(asset, DirAsset)
            trail.watchdog.session.debounce = 0
            # nothing closes by itself, so stop() closes it as the console exits
            trail.watchdog.session.idle_gap = 60
            console = Console(trail, playground.path)

            async def run() -> None:
                running = asyncio.create_task(console.run())
                await self.wait_until(
                    lambda: trail.watchdog.session.is_active
                    and console.application.is_running
                )
                store.write_files('arr/c/0/0')
                # the writer opens the store's metadata before it writes the chunk, and the
                # tests stop without waiting for late events
                await self.wait_until(lambda: asset.access.count['modified'] > 0)
                console.application.exit()
                async with asyncio.timeout(5):
                    await running

            with redirect_stdout(io.StringIO()):
                asyncio.run(run())
            rows = [
                ''.join(
                    fragment[1]
                    for fragment in row
                )
                for row in console.feed.rows
            ]
            assert '1. DirectoryAccessEvent' in rows
            assert '    event_type: modified' in rows


if __name__ == "__main__":
    suite_types = (
        TestDirectoryAccessEvent,
        TestAccesses,
        TestAccessesWatched,
        TestLifecycle,
        TestConsole,
    )
    for suite in (suite_type() for suite_type in suite_types):
        for name in dir(suite):
            if name.startswith('test_'):
                getattr(suite, name)()
                print(f"  ✓ {name.removeprefix('test_').replace('_', ' ')}")
