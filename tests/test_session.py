from __future__ import annotations

import asyncio
import threading
import time
import warnings
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from tempfile import TemporaryDirectory

import pytest
from watchdog.events import DirModifiedEvent, FileModifiedEvent, FileOpenedEvent

from trail import Trail
from trail.asset import Asset
from trail.event import AddAssetEvent, Event, WatchdogEvent
from trail.watchdog import Arrival


class LoopThatCountsWakeups:
    """Stands in for the loop a session wakes, and counts the wakeups."""

    def __init__(self) -> None:
        self.wakeups = 0

    def call_soon_threadsafe(
            self,
            callback: Callable[..., object],
            *args: object,
    ) -> None:
        """Count the wakeup. The callback is not called."""
        self.wakeups += 1


class TestSession:
    """How events reach the loop from watchdog's thread, and how a session ends."""

    @staticmethod
    @contextmanager
    def folder_with_three_csvs() -> Iterator[Path]:
        """Yield a temporary folder that holds `a.csv`, `b.csv` and `c.csv`."""
        with TemporaryDirectory() as temporary:
            root = Path(temporary).resolve()
            for name in ('a.csv', 'b.csv', 'c.csv'):
                (root / name).write_text(f'{name}\n', encoding='utf-8')
            yield root

    @staticmethod
    async def wait_until(predicate: Callable[[], bool]) -> None:
        """Wait until `predicate()` is true. Raise TimeoutError after 5 seconds."""
        async with asyncio.timeout(5):
            while not predicate():
                await asyncio.sleep(0.01)

    @staticmethod
    def deletion_events(events: list[Event]) -> list[WatchdogEvent]:
        """The watchdog events that report a deletion."""
        return [
            event
            for event in events
            if isinstance(event, WatchdogEvent)
            and event.event_type == 'deleted'
        ]

    def test_an_event_is_stamped_when_it_arrives(self) -> None:
        with self.folder_with_three_csvs() as root:
            csv = root / 'a.csv'
            trail = Trail(root, ontrail=None)
            entry: Asset = trail.ontrail(csv)
            session = trail.watchdog.session
            session.prepare(LoopThatCountsWakeups())
            moment = datetime(2026, 1, 2, 3, 4, 5, 678000, UTC)
            arrival = Arrival(at=moment.timestamp(), event=FileOpenedEvent(str(csv)))
            session.put(arrival)
            assert not session.consume()
            event: WatchdogEvent = trail.events.select[-1]
            assert isinstance(event, WatchdogEvent)
            assert event.entry is entry
            assert event.event_type == 'opened'
            assert event.timestamp == moment

    def test_one_wakeup_carries_a_burst(self) -> None:
        with self.folder_with_three_csvs() as root:
            trail = Trail(root, ontrail=None)
            loop = LoopThatCountsWakeups()
            session = trail.watchdog.session
            session.prepare(loop)
            for _ in range(100):
                session.handler.on_any_event(FileModifiedEvent(str(root / 'a.csv')))
            assert loop.wakeups == 1
            drained = []
            while (item := session.pop()) is not None:
                drained.append(item)
            assert len(drained) == 100
            # the wakeup is spent once the queue is found empty, so the next burst gets its own
            session.handler.on_any_event(FileModifiedEvent(str(root / 'a.csv')))
            assert loop.wakeups == 2

    def test_a_folder_whose_events_were_lost_is_scanned(self) -> None:
        with self.folder_with_three_csvs() as root:
            (root / '.ontrail').write_text('./\n*.csv\n', encoding='utf-8')
            trail = Trail(root)
            session = trail.watchdog.session
            # nothing is watched, so the session hears of the new file only through its folder
            session.prepare(LoopThatCountsWakeups())
            csv = root / 'new.csv'
            csv.write_text('new\n', encoding='utf-8')
            previous = len(trail.events)
            session.handler.on_any_event(DirModifiedEvent(str(root), is_synthetic=True))
            with pytest.warns(UserWarning, match='Changes were lost'):
                session.consume()
            [event] = trail.events.select[previous:]
            assert isinstance(event, AddAssetEvent)
            assert event.entry is trail.assets[csv]

    @pytest.mark.parametrize('offtrail', ['', '.*\n!.hidden/\n'])
    def test_new_files_in_an_included_hidden_folder_are_seen(self, offtrail: str) -> None:
        with self.folder_with_three_csvs() as root:
            (root / '.ontrail').write_text('./\n*.csv\n', encoding='utf-8')
            (root / '.offtrail').write_text(offtrail, encoding='utf-8')
            hidden = root / '.hidden'
            hidden.mkdir()
            csv = hidden / 'new.csv'

            async def run() -> None:
                trail = Trail(root)
                async with trail.watchdog.session:
                    csv.write_text('new\n', encoding='utf-8')
                    await self.wait_until(lambda: csv in trail.assets)

            asyncio.run(run())

    def test_changing_offtrail_updates_the_live_directory_filter(self) -> None:
        with self.folder_with_three_csvs() as root:
            (root / '.ontrail').write_text('./\n*.csv\n', encoding='utf-8')
            hidden = root / '.hidden'
            hidden.mkdir()
            csv = hidden / 'new.csv'

            async def run() -> None:
                trail = Trail(root)
                async with trail.watchdog.session:
                    trail.offtrail.add('!.hidden/')
                    csv.write_text('new\n', encoding='utf-8')
                    await self.wait_until(lambda: csv in trail.assets)

            asyncio.run(run())

    def test_ignored_folders_keep_events_for_explicitly_tracked_assets(self) -> None:
        with self.folder_with_three_csvs() as root:
            ignored = root / 'ignored'
            ignored.mkdir()
            csv = ignored / 'explicit.csv'
            csv.write_text('old\n', encoding='utf-8')
            (root / '.offtrail').write_text('ignored/\n', encoding='utf-8')

            async def run() -> None:
                trail = Trail(root, ontrail=None)
                asset: Asset = trail.ontrail(csv)
                previous = len(trail.events)

                def is_asset_modification_logged() -> bool:
                    """A `modified` event of `asset` is logged after `previous`."""
                    out = any(
                        isinstance(event, WatchdogEvent)
                        and event.event_type == 'modified'
                        and event.entry is asset
                        for event in trail.events.select[previous:]
                    )
                    return out

                async with trail.watchdog.session:
                    csv.write_text('new\n', encoding='utf-8')
                    await self.wait_until(is_asset_modification_logged)

            asyncio.run(run())

    def test_a_file_moved_out_of_an_ignored_directory_is_tracked(self) -> None:
        with self.folder_with_three_csvs() as root:
            (root / '.ontrail').write_text('./\n*.csv\n', encoding='utf-8')
            hidden = root / '.hidden'
            hidden.mkdir()
            source = hidden / 'new.csv'
            source.write_text('new\n', encoding='utf-8')
            destination = root / 'moved.csv'

            async def run() -> None:
                trail = Trail(root)
                async with trail.watchdog.session:
                    assert source not in trail.assets
                    source.rename(destination)
                    await self.wait_until(lambda: destination in trail.assets)

            asyncio.run(run())

    def test_a_session_left_running_ends_with_its_loop(self) -> None:
        with self.folder_with_three_csvs() as root:
            csv = root / 'a.csv'
            trail = Trail(root, ontrail=None)
            trail.ontrail(csv)
            observers = []

            async def start_session_and_never_stop_it() -> None:
                """Start a run and never stop it, like a script without `stop`."""
                assert trail.watchdog.session.start()
                observers.append(trail.watchdog.session.observer)

            asyncio.run(start_session_and_never_stop_it())
            [left] = observers
            assert not left.is_alive()
            assert not trail.watchdog.session
            assert trail.lock.fd is None

            async def open_second_trail_and_stop_it() -> None:
                """Open a second Trail, which needs the lock of the first run."""
                other = Trail(trail.dir)
                assert other.watchdog.session.is_active
                await other.watchdog.session.stop()

            asyncio.run(open_second_trail_and_stop_it())

            async def run() -> None:
                assert trail.watchdog.session.start()
                assert trail.watchdog.session.observer is not left
                previous = len(trail.events)
                csv.unlink()
                await self.wait_until(lambda: self.deletion_events(trail.events.select[previous:]))
                await asyncio.sleep(0.2)
                await trail.watchdog.session.stop()
                assert len(self.deletion_events(trail.events.select[previous:])) == 1

            asyncio.run(run())

    def test_nothing_after_stop_starts_a_session(self) -> None:
        with self.folder_with_three_csvs() as root:
            (root / '.ontrail').write_text('./\n*.csv\n', encoding='utf-8')

            async def run() -> None:
                trail = Trail(root)
                session = trail.watchdog.session
                assert session.is_active
                observer = session.observer
                # a new folder is applied while stop() drains, which places watches
                (root / 'folder').mkdir()
                (root / 'folder' / 'd.csv').write_text('d\n', encoding='utf-8')
                stopping = asyncio.create_task(session.stop())
                await asyncio.sleep(0)
                assert session.is_closing
                assert not session.start()
                session.reconcile()
                assert session.observer is observer
                await stopping
                assert not session
                assert not session.is_active
                assert not observer.is_alive()

            asyncio.run(run())

    def test_stop_keeps_the_events_watchdog_already_read(self) -> None:
        with self.folder_with_three_csvs() as root:
            paths = sorted(root.iterdir())

            async def run() -> None:
                trail = Trail(root, ontrail=None)
                trail.ontrail(*paths)
                session = trail.watchdog.session
                handle = session.handler.handle

                def handle_after_delay(event: object) -> None:
                    """Handle the event after 0.1 s."""
                    time.sleep(0.1)
                    handle(event)

                # the first deletion is being handled when stop() begins, and the rest wait in
                # watchdog's own queue
                session.handler.handle = handle_after_delay
                previous = len(trail.events)
                for path in paths:
                    path.unlink()
                await asyncio.sleep(0.05)
                await trail.watchdog.session.stop()
                assert len(self.deletion_events(trail.events.select[previous:])) == 3

            asyncio.run(run())

    def test_a_handler_exception_does_not_stop_dispatch(self) -> None:
        with self.folder_with_three_csvs() as root:
            first = root / 'a.csv'
            second = root / 'b.csv'

            async def run() -> None:
                trail = Trail(root, ontrail=None)
                trail.ontrail(first, second)
                trail.watchdog.session.debounce = 0
                session = trail.watchdog.session
                handle = session.handler.handle
                failed = []

                def raise_once_then_handle(event: object) -> None:
                    """Raise on the first event. Handle the later ones."""
                    if not failed:
                        failed.append(event)
                        raise RuntimeError('the handler broke')
                    handle(event)

                session.handler.handle = raise_once_then_handle
                previous = len(trail.events)
                with warnings.catch_warnings(record=True) as caught:
                    warnings.simplefilter('always')
                    first.unlink()
                    await self.wait_until(lambda: bool(failed))
                    second.unlink()
                    await self.wait_until(
                        lambda: self.deletion_events(trail.events.select[previous:]),
                    )
                    await trail.watchdog.session.stop()
                [deleted] = self.deletion_events(trail.events.select[previous:])
                assert deleted.src_path == str(second)
                assert any(
                    'the handler broke' in str(warning.message)
                    for warning in caught
                )

            asyncio.run(run())

    def test_notifying_from_another_thread_wakes_a_watcher(self) -> None:
        with self.folder_with_three_csvs() as root:
            csv = root / 'a.csv'

            async def run() -> None:
                trail = Trail()
                watching = trail.events.watch(timeout=5)

                async def next_watched_event() -> Event | None:
                    """The first event `watching` yields, or None if it ends."""
                    async for event in watching:
                        return event
                    return None

                waiting = asyncio.create_task(next_watched_event())
                # the watcher is suspended on its flag before the other thread appends
                await asyncio.sleep(0.05)
                thread = threading.Thread(target=trail.ontrail, args=(csv,))
                thread.start()
                event = await asyncio.wait_for(waiting, 1)
                assert isinstance(event, AddAssetEvent)
                thread.join()
                assert isinstance(event, AddAssetEvent)
                assert event.entry is trail.assets[csv]

            asyncio.run(run())

    def test_notifying_a_closed_loop_raises_nothing(self) -> None:
        trail = Trail()
        loop = asyncio.new_event_loop()
        waiter = asyncio.Event()
        trail.events.watch.waiters[waiter] = loop
        loop.close()
        trail.events.watch.notify()
        assert not waiter.is_set()


if __name__ == "__main__":
    suite = TestSession()
    for name in dir(suite):
        if name.startswith('test_'):
            getattr(suite, name)()
            print(f"  ✓ {name.removeprefix('test_').replace('_', ' ')}")
