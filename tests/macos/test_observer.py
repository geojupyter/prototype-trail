from __future__ import annotations

import pytest

# FSEvents exists only on macOS. `tests/fsevents_simulation.py` stands in for it on Linux
pytest.importorskip('_watchdog_fsevents', reason='there is no FSEvents')

import asyncio
import os
import time
from collections.abc import Callable, Iterator
from pathlib import Path

from watchdog.events import FileSystemEvent, FileSystemEventHandler
from watchdog.observers.api import ObservedWatch

from trail import Trail
from trail.event import FileAccessEvent, WatchdogEvent
from trail.macos.observer import MacObserver, _MacEmitter
from trail.macos.translate import Flag, Native

from .labels import event_labels


class EventCollector(FileSystemEventHandler):
    """The handler that keeps every event, labelled with its paths relative to a folder."""

    def __init__(self, folder: Path) -> None:
        self.folder = folder
        self.labels: list[str] = []

    def on_any_event(self, event: FileSystemEvent) -> None:
        """Keep the event."""
        self.labels += event_labels([event], self.folder)

    def wait_for_label(self, label: str) -> None:
        """Wait until an event with this label arrived. Raise AssertionError after 5 seconds."""
        deadline = time.monotonic() + 5
        while label not in self.labels:
            assert time.monotonic() < deadline, f'{label!r} is not in {self.labels}'
            time.sleep(0.01)


class HoldingCollector(EventCollector):
    """The collector that also keeps whether an observer held something as each event came."""

    def __init__(
            self,
            folder: Path,
            observer: MacObserver,
    ) -> None:
        super().__init__(folder)
        self.observer = observer
        self.was_holding: list[bool] = []

    def on_any_event(self, event: FileSystemEvent) -> None:
        """Keep whether the observer holds something, then the event."""
        self.was_holding.append(self.observer.is_holding)
        super().on_any_event(event)


def wait_until_all_is_told(
        observer: MacObserver,
        folder: Path,
) -> None:
    """
    Wait until the handlers were told of every change made so far.

    The times of a folder are set for it. It should be in what the observer watches.
    """
    asyncio.run(observer.catch_up(folder))
    while observer.is_holding:
        time.sleep(0.01)


@pytest.fixture
def observer() -> Iterator[MacObserver]:
    """A running observer that watches nothing yet. It is stopped after the test."""
    out = MacObserver()
    out.start()
    yield out
    out.stop()
    out.join(5)
    assert not out.is_alive()


@pytest.fixture
def collector(tmp_path: Path) -> EventCollector:
    """A handler that keeps every event, labelled relative to `tmp_path`."""
    out = EventCollector(tmp_path)
    return out


@pytest.fixture
def data(tmp_path: Path) -> Path:
    """The file `data.csv`, which exists before anything is watched."""
    out = tmp_path / 'data.csv'
    out.write_text('old\n', encoding='utf-8')
    return out


class TestMacObserver:
    """The events that real changes become."""

    def test_a_missing_folder_is_refused(
            self,
            observer: MacObserver,
            collector: EventCollector,
            tmp_path: Path,
    ) -> None:
        # FSEvents would accept it and report nothing
        with pytest.raises(FileNotFoundError):
            observer.schedule(collector, str(tmp_path / 'missing'), recursive=True)
        assert not observer.emitters

    def test_a_write_is_reported_once_the_file_is_closed(
            self,
            observer: MacObserver,
            collector: EventCollector,
            data: Path,
            tmp_path: Path,
    ) -> None:
        observer.states.pin([data])
        observer.schedule(collector, str(tmp_path), recursive=True)
        # macOS can tell a new watch that the file was made a moment ago
        wait_until_all_is_told(observer, tmp_path)
        with data.open('a', encoding='utf-8') as file:
            file.write('new\n')
            file.flush()
            os.fsync(file.fileno())
            wait_until_all_is_told(observer, tmp_path)
            assert collector.labels == []
        collector.wait_for_label('closed data.csv')
        assert collector.labels == ['modified data.csv', 'closed data.csv']

    def test_a_rename_is_one_move(
            self,
            observer: MacObserver,
            collector: EventCollector,
            data: Path,
            tmp_path: Path,
    ) -> None:
        observer.states.pin([data])
        observer.schedule(collector, str(tmp_path), recursive=True)
        data.rename(tmp_path / 'renamed.csv')
        collector.wait_for_label('moved data.csv renamed.csv')
        assert collector.labels == ['moved data.csv renamed.csv']

    def test_a_rename_that_only_changes_case_is_one_move(
            self,
            observer: MacObserver,
            collector: EventCollector,
            data: Path,
            tmp_path: Path,
    ) -> None:
        observer.states.pin([data])
        observer.schedule(collector, str(tmp_path), recursive=True)
        # on macOS, the old path still finds the file by default
        data.rename(tmp_path / 'Data.csv')
        collector.wait_for_label('moved data.csv Data.csv')
        wait_until_all_is_told(observer, tmp_path)
        assert collector.labels == ['moved data.csv Data.csv']

    def test_a_folder_can_be_watched_in_another_case(
            self,
            observer: MacObserver,
            collector: EventCollector,
            tmp_path: Path,
    ) -> None:
        folder = tmp_path / 'raw'
        folder.mkdir()
        typed = tmp_path / 'Raw'
        if not typed.exists():
            pytest.skip('this volume tells names apart that differ only in case')
        observer.states.pin([typed])
        observer.schedule(collector, str(typed), recursive=False)
        (folder / 'new.csv').write_text('new\n', encoding='utf-8')
        collector.wait_for_label('closed Raw/new.csv')

    def test_a_rename_between_two_watches_is_one_move(
            self,
            observer: MacObserver,
            collector: EventCollector,
            tmp_path: Path,
    ) -> None:
        raw = tmp_path / 'raw' / 'a.csv'
        clean = tmp_path / 'clean' / 'a.csv'
        raw.parent.mkdir()
        clean.parent.mkdir()
        raw.write_text('a\n', encoding='utf-8')
        observer.states.pin([raw, clean.parent])
        for folder in (raw.parent, clean.parent):
            observer.schedule(collector, str(folder), recursive=False)
        raw.rename(clean)
        collector.wait_for_label('moved raw/a.csv clean/a.csv')
        # neither watch adds a deletion or a creation once the old path is held no longer
        wait_until_all_is_told(observer, tmp_path)
        assert collector.labels == ['moved raw/a.csv clean/a.csv']

    def test_a_file_renamed_onto_a_tracked_one_does_not_delete_it(
            self,
            observer: MacObserver,
            collector: EventCollector,
            data: Path,
            tmp_path: Path,
    ) -> None:
        observer.states.pin([data])
        observer.schedule(collector, str(tmp_path), recursive=True)
        staged = tmp_path / 'data.tmp'
        staged.write_text('saved by a program\n', encoding='utf-8')
        staged.replace(data)
        wait_until_all_is_told(observer, tmp_path)
        assert 'deleted data.csv' not in collector.labels
        assert 'created data.csv' not in collector.labels
        # it is a write of `data.csv` if its event comes a batch before the one of `data.tmp`
        saves = {'moved data.tmp data.csv', 'closed data.csv'}
        assert saves & set(collector.labels)

    def test_a_new_file_is_created_once(
            self,
            observer: MacObserver,
            collector: EventCollector,
            tmp_path: Path,
    ) -> None:
        observer.schedule(collector, str(tmp_path), recursive=True)
        new = tmp_path / 'new.csv'
        new.write_text('new\n', encoding='utf-8')
        collector.wait_for_label('closed new.csv')
        # FSEvents says again that it was created when it is deleted
        new.unlink()
        collector.wait_for_label('deleted new.csv')
        assert collector.labels.count('created new.csv') == 1
        assert collector.labels[-1] == 'deleted new.csv'

    def test_a_watch_that_is_not_recursive_leaves_out_what_is_deeper(
            self,
            observer: MacObserver,
            collector: EventCollector,
            tmp_path: Path,
    ) -> None:
        deep = tmp_path / 'deep'
        deep.mkdir()
        observer.schedule(collector, str(tmp_path), recursive=False)
        (deep / 'inner.csv').write_text('inner\n', encoding='utf-8')
        (tmp_path / 'outer.csv').write_text('outer\n', encoding='utf-8')
        collector.wait_for_label('closed outer.csv')
        wait_until_all_is_told(observer, tmp_path)
        assert not [
            label
            for label in collector.labels
            if 'inner.csv' in label
        ]

    @pytest.mark.parametrize('is_recursive', [False, True])
    def test_dropped_events_are_told_of_a_folder_watched_with_all_in_it(
            self,
            observer: MacObserver,
            collector: EventCollector,
            tmp_path: Path,
            is_recursive: bool,
    ) -> None:
        observer.schedule(collector, str(tmp_path), recursive=is_recursive)
        [emitter] = observer.emitters
        assert isinstance(emitter, _MacEmitter)
        # it takes 100,000 files to make macOS drop events, so the batch is built. macOS can name a
        # folder above the watched one
        flags: list[int] = [Flag.MUST_SCAN | Flag.IS_DIRECTORY]
        emitter.events_callback([os.sep], [None], flags, [0])
        # its events come in a later batch
        (tmp_path / 'later.csv').write_text('new\n', encoding='utf-8')
        collector.wait_for_label('closed later.csv')
        assert ('modified .' in collector.labels) == is_recursive

    def test_a_vanished_path_is_not_given_up_while_a_batch_waits(
            self,
            collector: EventCollector,
            data: Path,
            tmp_path: Path,
    ) -> None:
        # it is not started, so the test takes the place of its thread
        observer = MacObserver()
        observer.translator.hold = 0
        observer.states.pin([data])
        watch = ObservedWatch(str(tmp_path), recursive=True)
        observer.add_handler_for_watch(collector, watch)
        renamed = tmp_path / 'renamed.csv'
        inode = data.stat().st_ino
        data.rename(renamed)
        for path in (data, renamed):
            native = Native(path=str(path), inode=inode, flags=Flag.RENAMED)
            observer.event_queue.put(([native], watch))
        while not observer.event_queue.empty():
            observer.dispatch_events(observer.event_queue)
        assert collector.labels == ['moved data.csv renamed.csv']


class TestCatchUp:
    """What an observer has read once it caught up."""

    def test_it_has_read_every_change_made_before(
            self,
            observer: MacObserver,
            collector: EventCollector,
            data: Path,
            tmp_path: Path,
    ) -> None:
        # only the change of the folder may end the wait
        observer.delivery_time = 60
        folder = tmp_path / '.trail'
        folder.mkdir()
        observer.states.pin([data])
        observer.schedule(collector, str(tmp_path), recursive=True)
        for number in range(200):
            (tmp_path / f'{number}.csv').write_text('new\n', encoding='utf-8')
        data.unlink()
        asyncio.run(asyncio.wait_for(observer.catch_up(folder), timeout=20))
        while observer.is_holding:
            time.sleep(0.01)
        expected = {
            f'closed {number}.csv'
            for number in range(200)
        }
        expected.add('deleted data.csv')
        assert expected <= set(collector.labels)

    @pytest.mark.parametrize('name', ['elsewhere', 'missing', None])
    def test_it_waits_for_as_long_as_a_change_may_take_if_it_cannot_tell(
            self,
            observer: MacObserver,
            collector: EventCollector,
            tmp_path: Path,
            name: str | None,
    ) -> None:
        observer.delivery_time = 0.2
        watched = tmp_path / 'watched'
        watched.mkdir()
        (tmp_path / 'elsewhere').mkdir()
        folder = None
        if name is not None:
            folder = tmp_path / name
        observer.schedule(collector, str(watched), recursive=True)
        start = time.monotonic()
        asyncio.run(observer.catch_up(folder))
        assert time.monotonic() - start >= 0.2

    def test_the_creation_of_the_folder_does_not_end_the_wait(
            self,
            observer: MacObserver,
            collector: EventCollector,
            tmp_path: Path,
    ) -> None:
        observer.delivery_time = 0.5
        observer.schedule(collector, str(tmp_path), recursive=True)
        folder = tmp_path / '.trail'

        async def run() -> float:
            """Make the folder while the observer waits, and return how long it waited."""
            start = time.monotonic()
            wait = asyncio.create_task(observer.catch_up(folder))
            await asyncio.sleep(0.05)
            # a folder that a new project makes can be reported as late
            folder.mkdir()
            await wait
            out = time.monotonic() - start
            return out

        assert asyncio.run(run()) >= 0.5


class TestIsHolding:
    """How long an observer says that a change is still to be reported."""

    def test_it_holds_a_deletion_until_the_handler_was_told(
            self,
            observer: MacObserver,
            data: Path,
            tmp_path: Path,
            tmp_path_factory: pytest.TempPathFactory,
    ) -> None:
        elsewhere = tmp_path_factory.mktemp('elsewhere') / 'data.csv'
        collector = HoldingCollector(tmp_path, observer)
        observer.states.pin([data])
        observer.schedule(collector, str(tmp_path), recursive=True)
        data.rename(elsewhere)
        collector.wait_for_label('deleted data.csv')
        # a session that stops waits for as long. Its handler hears nothing afterwards
        assert collector.was_holding == [True]


class TestLongWrite:
    """What a session logs of a new file that is open for longer than a session waits."""

    def test_it_is_one_record(self, tmp_path: Path) -> None:
        (tmp_path / '.ontrail').write_text('./\n*.tif\n', encoding='utf-8')
        path = tmp_path / 'scene.tif'

        async def run() -> list[FileAccessEvent]:
            """Write `scene.tif` in ten blocks over a second, and return its records."""
            trail = Trail(tmp_path)
            session = trail.watchdog.session
            session.fold_settle = 0.2
            session.fold_quiet = 0.5
            async with session:
                assert isinstance(session.observer, MacObserver)
                session.observer.translator.interval = 0.1
                with path.open('w', encoding='utf-8') as file:
                    for block in range(10):
                        file.write(f'block {block}\n')
                        file.flush()
                        await asyncio.sleep(0.1)
                await asyncio.sleep(1)
            out = [
                event
                for event in trail.events
                if isinstance(event, FileAccessEvent)
            ]
            return out

        records: list[FileAccessEvent] = asyncio.run(run())
        assert len(records) == 1
        assert records[0].event_type == 'created'
        assert records[0].st_size == path.stat().st_size


class TestStop:
    """What a session logs of a change made just before it stops."""

    @staticmethod
    def labels_logged_of_a_change_just_before_stop(
            data: Path,
            change: Callable[[], object],
    ) -> list[str]:
        """Track a file, make a change, stop the session at once, and label what it logged."""
        async def run() -> list[WatchdogEvent]:
            """Return the filesystem events of the session."""
            trail = Trail(data.parent, ontrail=None)
            trail.ontrail(data)
            change()
            await trail.watchdog.session.stop()
            out = [
                event
                for event in trail.events
                if isinstance(event, WatchdogEvent)
            ]
            return out

        out = event_labels(asyncio.run(run()), data.parent)
        return out

    def test_a_deletion_is_logged(self, data: Path) -> None:
        # it reaches the observer only after `stop` was called
        labels = self.labels_logged_of_a_change_just_before_stop(data, data.unlink)
        assert labels == ['deleted data.csv']

    def test_a_file_that_left_every_watched_folder_is_deleted(
            self,
            data: Path,
            tmp_path_factory: pytest.TempPathFactory,
    ) -> None:
        elsewhere = tmp_path_factory.mktemp('elsewhere') / 'data.csv'
        labels = self.labels_logged_of_a_change_just_before_stop(
            data,
            lambda: data.rename(elsewhere),
        )
        assert labels == ['deleted data.csv']
