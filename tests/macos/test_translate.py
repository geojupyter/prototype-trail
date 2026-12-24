from __future__ import annotations

import itertools
import os
from collections.abc import Iterable
from pathlib import Path

import pytest
from watchdog.events import FileSystemEvent

from trail.macos.translate import Flag, Native, Translator

from .labels import event_labels

CREATED = Flag.CREATED
MODIFIED = Flag.MODIFIED
REMOVED = Flag.REMOVED
RENAMED = Flag.RENAMED
FOLDER = Flag.IS_DIRECTORY
# a change of the owner or the permissions. Trail has no name for it, since it reports nothing
OWNER = 0x4000


def native_event(
        path: Path,
        flags: int,
        inode: int | None = None,
) -> Native:
    """Build the event FSEvents gives for a path, with the inode there now unless one is given."""
    if inode is None:
        inode = path.lstat().st_ino
    out = Native(path=str(path), inode=inode, flags=flags)
    return out


def translators_that_track(
        paths: Iterable[Path],
        count: int,
) -> list[Translator]:
    """Return new translators that all track these paths as they are now."""
    paths = list(paths)
    out = []
    for _ in range(count):
        translator = Translator()
        translator.states.pin(paths)
        out.append(translator)
    return out


def let_time_pass(
        translator: Translator,
        seconds: float,
) -> None:
    """Move everything a translator waits for this many seconds closer."""
    for path in translator.held:
        translator.held[path] -= seconds
    for path, file in translator.growing.items():
        translator.growing[path] = file._replace(
            changed=file.changed - seconds,
            due=file.due - seconds,
        )


@pytest.fixture
def data(tmp_path: Path) -> Path:
    """The file `data.csv`, which exists before anything is watched."""
    out = tmp_path / 'data.csv'
    out.write_text('old\n', encoding='utf-8')
    return out


def is_case_ignored_in(folder: Path) -> bool:
    """Whether a folder finds a file by its name in another case, as on macOS by default."""
    probe = folder / 'probe'
    probe.touch()
    is_ignored = (folder / 'PROBE').exists()
    probe.unlink()
    return is_ignored


@pytest.fixture
def folder_that_ignores_case(tmp_path: Path) -> Path:
    """The folder `tmp_path`. The test is skipped if its volume tells `a` from `A`."""
    if not is_case_ignored_in(tmp_path):
        pytest.skip('this volume tells names apart that differ only in case')
    return tmp_path


@pytest.fixture
def translator(data: Path) -> Translator:
    """A translator for a Trail that tracks `data.csv`."""
    [out] = translators_that_track([data], 1)
    return out


class TestWrites:
    """When a file counts as written."""

    def test_a_write_to_a_tracked_file_is_reported_once(
            self,
            translator: Translator,
            data: Path,
            tmp_path: Path,
    ) -> None:
        data.write_text('longer than before\n', encoding='utf-8')
        batch = [native_event(data, MODIFIED)]
        events: list[FileSystemEvent] = translator.translate(batch)
        assert event_labels(events, tmp_path) == ['modified data.csv', 'closed data.csv']
        # FSEvents repeats old flags with later news of the same file
        os.chmod(data, 0o600)
        batch = [native_event(data, CREATED | MODIFIED | OWNER)]
        assert translator.translate(batch) == []

    def test_a_new_file_is_reported_as_written_and_closed(
            self,
            translator: Translator,
            tmp_path: Path,
    ) -> None:
        new = tmp_path / 'new.csv'
        new.write_text('new\n', encoding='utf-8')
        batch = [native_event(new, CREATED | MODIFIED)]
        events: list[FileSystemEvent] = translator.translate(batch)
        assert event_labels(events, tmp_path) == [
            'created new.csv',
            'modified new.csv',
            'closed new.csv',
        ]

    def test_a_new_file_that_is_still_written_is_open(
            self,
            translator: Translator,
            tmp_path: Path,
    ) -> None:
        new = tmp_path / 'new.csv'
        with new.open('w', encoding='utf-8') as file:
            file.write('first\n')
            file.flush()
            events: list[FileSystemEvent] = translator.translate([native_event(new, CREATED)])
            assert event_labels(events, tmp_path) == ['created new.csv', 'opened new.csv']
            # no program was seen to open it
            assert events[1].is_synthetic
        # the size and the mtime are the ones seen while it was open
        events = translator.translate([native_event(new, CREATED | MODIFIED)])
        assert event_labels(events, tmp_path) == ['modified new.csv', 'closed new.csv']

    def test_a_new_file_that_grows_is_reported_until_it_is_closed(
            self,
            translator: Translator,
            tmp_path: Path,
    ) -> None:
        new = tmp_path / 'new.tif'
        with new.open('w', encoding='utf-8') as file:
            file.write('first block\n')
            file.flush()
            translator.translate([native_event(new, CREATED)])
            file.write('second block\n')
            file.flush()
            # FSEvents says nothing of the second write yet
            assert translator.expire() == []
            let_time_pass(translator, translator.interval)
            events: list[FileSystemEvent] = translator.expire()
            assert event_labels(events, tmp_path) == ['modified new.tif']
            assert events[0].is_synthetic
            let_time_pass(translator, translator.interval)
            assert translator.expire() == []
            assert translator.remaining()
        events = translator.translate([native_event(new, CREATED | MODIFIED)])
        assert event_labels(events, tmp_path) == ['modified new.tif', 'closed new.tif']
        assert translator.remaining() is None

    def test_a_new_file_that_stays_quiet_is_looked_at_no_longer(
            self,
            translator: Translator,
            tmp_path: Path,
    ) -> None:
        new = tmp_path / 'empty.csv'
        new.touch()
        translator.translate([native_event(new, CREATED)])
        let_time_pass(translator, translator.interval)
        assert translator.expire() == []
        assert translator.remaining()
        let_time_pass(translator, translator.quiet)
        assert translator.expire() == []
        assert translator.remaining() is None

    def test_a_write_to_an_unknown_old_file_is_not_a_creation(
            self,
            translator: Translator,
            tmp_path: Path,
    ) -> None:
        old = tmp_path / 'old.csv'
        old.write_text('old\n', encoding='utf-8')
        events: list[FileSystemEvent] = translator.translate([native_event(old, MODIFIED)])
        assert event_labels(events, tmp_path) == ['modified old.csv', 'closed old.csv']

    def test_a_new_link_is_whole(
            self,
            translator: Translator,
            data: Path,
            tmp_path: Path,
    ) -> None:
        link = tmp_path / 'link.csv'
        link.symlink_to(data)
        # nothing will be written to it, so it is not reported as open
        events: list[FileSystemEvent] = translator.translate([native_event(link, CREATED)])
        assert event_labels(events, tmp_path) == ['created link.csv']

    def test_a_path_that_cannot_be_looked_up_reports_nothing(
            self,
            translator: Translator,
            data: Path,
            tmp_path: Path,
    ) -> None:
        batch = [native_event(data, MODIFIED | RENAMED)]
        os.chmod(tmp_path, 0)
        try:
            if os.access(data, os.F_OK):
                pytest.skip('this user may look into any folder')
            assert translator.translate(batch) == []
            assert translator.remaining() is None
        finally:
            os.chmod(tmp_path, 0o700)


class TestSaves:
    """A program that saves a tracked file by putting another file in its place."""

    @pytest.mark.parametrize('named', [('new', 'old'), ('old', 'new'), ('new',), ('old',)])
    @pytest.mark.parametrize('is_split', [False, True])
    def test_a_file_renamed_onto_a_tracked_one_replaces_it(
            self,
            translator: Translator,
            data: Path,
            tmp_path: Path,
            named: tuple[str, ...],
            is_split: bool,
    ) -> None:
        inodes = dict(old=data.stat().st_ino)
        staged = tmp_path / 'data.tmp'
        staged.write_text('saved by a program\n', encoding='utf-8')
        inodes['new'] = staged.stat().st_ino
        staged.replace(data)
        batch = [native_event(staged, CREATED | MODIFIED | RENAMED, inodes['new'])]
        # macOS 15 names both items at the tracked path. That is not documented
        for item in named:
            native = native_event(data, RENAMED, inodes[item])
            batch.append(native)
        batches = [batch]
        if is_split:
            batches = [
                [native]
                for native in batch
            ]
        events: list[FileSystemEvent] = []
        for batch in batches:
            events += translator.translate(batch)
        assert event_labels(events, tmp_path) == [
            'modified data.tmp',
            'closed data.tmp',
            'moved data.tmp data.csv',
        ]
        assert translator.remaining() is None

    def test_a_file_replaced_from_an_unwatched_folder_is_written(
            self,
            translator: Translator,
            data: Path,
            tmp_path: Path,
            tmp_path_factory: pytest.TempPathFactory,
    ) -> None:
        staged = tmp_path_factory.mktemp('elsewhere') / 'data.tmp'
        staged.write_text('saved by a program\n', encoding='utf-8')
        staged.replace(data)
        events: list[FileSystemEvent] = translator.translate([native_event(data, RENAMED)])
        assert event_labels(events, tmp_path) == ['modified data.csv', 'closed data.csv']

    def test_a_tracked_file_that_swaps_its_name_with_a_new_one_is_written(
            self,
            translator: Translator,
            data: Path,
            tmp_path: Path,
    ) -> None:
        old = data.stat().st_ino
        staged = tmp_path / 'data.tmp'
        staged.write_text('saved by a program\n', encoding='utf-8')
        new = staged.stat().st_ino
        # macOS has a call that swaps two names at once
        aside = tmp_path / 'aside'
        data.rename(aside)
        staged.rename(data)
        aside.rename(staged)
        batch = [
            native_event(path, flags, inode)
            for path, flags in ((data, RENAMED), (staged, CREATED | MODIFIED | RENAMED))
            for inode in (old, new)
        ]
        events: list[FileSystemEvent] = translator.translate(batch)
        assert sorted(event_labels(events, tmp_path)) == [
            'closed data.csv',
            'closed data.tmp',
            'created data.tmp',
            'modified data.csv',
            'modified data.tmp',
        ]

    def test_a_tracked_file_moved_aside_for_a_new_one_keeps_its_path(
            self,
            translator: Translator,
            data: Path,
            tmp_path: Path,
    ) -> None:
        old = data.stat().st_ino
        backup = tmp_path / 'data.csv~'
        data.rename(backup)
        data.write_text('saved by an editor\n', encoding='utf-8')
        batch = [
            native_event(data, RENAMED, old),
            native_event(backup, RENAMED, old),
            native_event(data, CREATED | MODIFIED),
        ]
        events: list[FileSystemEvent] = translator.translate(batch)
        assert sorted(event_labels(events, tmp_path)) == [
            'closed data.csv',
            'created data.csv~',
            'modified data.csv',
        ]


class TestMoves:
    """How a file or folder is followed to its new path."""

    @pytest.mark.parametrize('order', [(0, 1), (1, 0)])
    @pytest.mark.parametrize('is_split', [False, True])
    def test_the_two_paths_of_a_rename_make_one_move(
            self,
            translator: Translator,
            data: Path,
            tmp_path: Path,
            order: tuple[int, int],
            is_split: bool,
    ) -> None:
        renamed = tmp_path / 'renamed.csv'
        inode = data.stat().st_ino
        data.rename(renamed)
        halves = [
            native_event(data, RENAMED, inode),
            native_event(renamed, RENAMED, inode),
        ]
        batch = [
            halves[index]
            for index in order
        ]
        batches = [batch]
        if is_split:
            batches = [batch[:1], batch[1:]]
        events: list[FileSystemEvent] = []
        for batch in batches:
            events += translator.translate(batch)
        assert event_labels(events, tmp_path) == ['moved data.csv renamed.csv']
        assert translator.remaining() is None

    def test_an_untracked_file_is_followed_too(
            self,
            translator: Translator,
            tmp_path: Path,
    ) -> None:
        old = tmp_path / 'draft.csv'
        old.write_text('draft\n', encoding='utf-8')
        inode = old.stat().st_ino
        new = tmp_path / 'final.csv'
        old.rename(new)
        # the paths can come in two batches, and nothing was known about the file
        assert translator.translate([native_event(old, RENAMED, inode)]) == []
        assert translator.remaining()
        events: list[FileSystemEvent] = translator.translate([native_event(new, RENAMED)])
        assert event_labels(events, tmp_path) == ['moved draft.csv final.csv']

    def test_a_file_renamed_away_and_back_is_still_followed(
            self,
            translator: Translator,
            tmp_path: Path,
    ) -> None:
        file = tmp_path / 'draft.csv'
        file.write_text('draft\n', encoding='utf-8')
        away = tmp_path / 'away.csv'
        file.rename(away)
        renamed = native_event(away, RENAMED)._replace(path=str(file))
        assert translator.translate([renamed]) == []
        away.rename(file)
        assert translator.translate([renamed]) == []
        # it is where it was, so nothing is held
        assert translator.remaining() is None
        file.write_text('longer than before\n', encoding='utf-8')
        batch = [native_event(file, RENAMED | MODIFIED)]
        events: list[FileSystemEvent] = translator.translate(batch)
        assert event_labels(events, tmp_path) == ['modified draft.csv', 'closed draft.csv']

    def test_a_folder_moves_as_one_with_what_is_in_it(self, tmp_path: Path) -> None:
        file = tmp_path / 'raw' / 'deep' / 'a.csv'
        file.parent.mkdir(parents=True)
        file.write_text('a\n', encoding='utf-8')
        [translator] = translators_that_track([file], 1)
        folder = tmp_path / 'raw'
        inode = folder.stat().st_ino
        destination = tmp_path / 'clean'
        folder.rename(destination)
        moved = destination / 'deep' / 'a.csv'
        with moved.open('a', encoding='utf-8') as handle:
            handle.write('one more line\n')
        batch = [
            # FSEvents gives no order. The file is named before the folder that took it along
            native_event(moved, MODIFIED),
            native_event(destination, RENAMED | FOLDER, inode),
            native_event(folder, RENAMED | FOLDER, inode),
        ]
        events: list[FileSystemEvent] = translator.translate(batch)
        assert event_labels(events, tmp_path) == [
            'moved raw clean',
            'modified clean/deep/a.csv',
            'closed clean/deep/a.csv',
        ]

    def test_a_write_just_before_a_folder_moves_is_reported_at_the_old_path(
            self,
            tmp_path: Path,
    ) -> None:
        file = tmp_path / 'raw' / 'a.csv'
        file.parent.mkdir()
        file.write_text('a\n', encoding='utf-8')
        [translator] = translators_that_track([file], 1)
        written = file.stat().st_ino
        file.write_text('longer than before\n', encoding='utf-8')
        folder = tmp_path / 'raw'
        inode = folder.stat().st_ino
        destination = tmp_path / 'clean'
        folder.rename(destination)
        batch = [
            native_event(file, MODIFIED, written),
            native_event(folder, RENAMED | FOLDER, inode),
            native_event(destination, RENAMED | FOLDER, inode),
        ]
        events: list[FileSystemEvent] = translator.translate(batch)
        assert event_labels(events, tmp_path) == [
            'modified raw/a.csv',
            'closed raw/a.csv',
            'moved raw clean',
        ]

    def test_a_folder_that_arrives_is_reported_with_its_files(
            self,
            translator: Translator,
            tmp_path: Path,
            tmp_path_factory: pytest.TempPathFactory,
    ) -> None:
        folder = tmp_path_factory.mktemp('elsewhere') / 'survey'
        folder.mkdir()
        (folder / 'a.csv').write_text('a\n', encoding='utf-8')
        destination = tmp_path / 'survey'
        folder.rename(destination)
        # FSEvents names only the folder
        batch = [native_event(destination, RENAMED | FOLDER)]
        events: list[FileSystemEvent] = translator.translate(batch)
        assert event_labels(events, tmp_path) == ['created survey', 'created survey/a.csv']


# two spellings of one name for macOS: another case, and an accented letter made of two characters
SPELLINGS = [
    ('data.csv', 'Data.CSV'),
    ('caf\u00e9.csv', 'cafe\u0301.csv'),
]


class TestSpellings:
    """How a file is followed under names that macOS does not tell apart."""

    @pytest.mark.parametrize(('tracked', 'typed'), SPELLINGS)
    def test_a_deletion_under_another_spelling_is_one_of_the_tracked_file(
            self,
            tmp_path: Path,
            tracked: str,
            typed: str,
    ) -> None:
        file = tmp_path / tracked
        file.touch()
        [translator] = translators_that_track([file], 1)
        inode = file.stat().st_ino
        file.unlink()
        # FSEvents gives the name as the program typed it
        batch = [native_event(tmp_path / typed, REMOVED, inode)]
        events: list[FileSystemEvent] = translator.translate(batch)
        assert event_labels(events, tmp_path) == [f'deleted {tracked}']

    @pytest.mark.parametrize(('tracked', 'typed'), SPELLINGS)
    def test_a_rename_under_another_spelling_is_one_of_the_tracked_file(
            self,
            tmp_path: Path,
            tracked: str,
            typed: str,
    ) -> None:
        file = tmp_path / tracked
        file.touch()
        [translator] = translators_that_track([file], 1)
        inode = file.stat().st_ino
        renamed = tmp_path / 'renamed.csv'
        file.rename(renamed)
        batch = [
            native_event(tmp_path / typed, RENAMED, inode),
            native_event(renamed, RENAMED, inode),
        ]
        events: list[FileSystemEvent] = translator.translate(batch)
        assert event_labels(events, tmp_path) == [f'moved {tracked} renamed.csv']
        assert translator.remaining() is None

    @pytest.mark.parametrize(('old', 'new'), SPELLINGS)
    def test_a_rename_that_changes_only_the_spelling_is_a_move(
            self,
            tmp_path: Path,
            old: str,
            new: str,
    ) -> None:
        file = tmp_path / old
        file.touch()
        [translator] = translators_that_track([file], 1)
        inode = file.stat().st_ino
        renamed = tmp_path / new
        file.rename(renamed)
        if new not in os.listdir(tmp_path):
            pytest.skip('this volume keeps the old spelling')
        batch = [
            native_event(file, RENAMED, inode),
            native_event(renamed, RENAMED, inode),
        ]
        events: list[FileSystemEvent] = translator.translate(batch)
        assert event_labels(events, tmp_path) == [f'moved {old} {new}']
        # later news repeats the flag
        assert translator.translate(batch[1:]) == []

    def test_a_folder_renamed_to_another_case_takes_its_files_along(self, tmp_path: Path) -> None:
        file = tmp_path / 'raw' / 'a.csv'
        file.parent.mkdir()
        file.touch()
        [translator] = translators_that_track([file], 1)
        inode = file.parent.stat().st_ino
        renamed = tmp_path / 'Raw'
        file.parent.rename(renamed)
        batch = [
            native_event(file.parent, RENAMED | FOLDER, inode),
            native_event(renamed, RENAMED | FOLDER, inode),
        ]
        events: list[FileSystemEvent] = translator.translate(batch)
        assert event_labels(events, tmp_path) == ['moved raw Raw']
        with (renamed / 'a.csv').open('w', encoding='utf-8') as handle:
            handle.write('new\n')
        events = translator.translate([native_event(renamed / 'a.csv', MODIFIED)])
        assert event_labels(events, tmp_path) == ['modified Raw/a.csv', 'closed Raw/a.csv']

    def test_events_are_told_in_the_spelling_trail_uses(
            self,
            folder_that_ignores_case: Path,
    ) -> None:
        folder = folder_that_ignores_case
        file = folder / 'raw' / 'data.csv'
        file.parent.mkdir()
        file.touch()
        # the user typed the path in another case
        [translator] = translators_that_track([folder / 'Raw' / 'Data.csv'], 1)
        file.write_text('new\n', encoding='utf-8')
        new = folder / 'raw' / 'new.csv'
        new.write_text('new\n', encoding='utf-8')
        batch = [
            native_event(file, MODIFIED),
            native_event(new, CREATED | MODIFIED),
        ]
        events: list[FileSystemEvent] = translator.translate(batch)
        assert event_labels(events, folder) == [
            'modified Raw/Data.csv',
            'closed Raw/Data.csv',
            'created Raw/new.csv',
            'modified Raw/new.csv',
            'closed Raw/new.csv',
        ]

    def test_a_path_tracked_later_in_another_case_replaces_the_known_one(
            self,
            folder_that_ignores_case: Path,
    ) -> None:
        folder = folder_that_ignores_case
        file = folder / 'data.csv'
        file.touch()
        translator = Translator()
        translator.translate([native_event(file, CREATED)])
        translator.states.pin([folder / 'Data.csv'])
        file.write_text('new\n', encoding='utf-8')
        events: list[FileSystemEvent] = translator.translate([native_event(file, MODIFIED)])
        assert event_labels(events, folder) == ['modified Data.csv', 'closed Data.csv']

    def test_a_folder_tracked_later_in_another_case_takes_its_files_along(
            self,
            folder_that_ignores_case: Path,
    ) -> None:
        folder = folder_that_ignores_case
        file = folder / 'raw' / 'a.csv'
        file.parent.mkdir()
        file.touch()
        translator = Translator()
        batch = [
            native_event(file.parent, CREATED | FOLDER),
            native_event(file, CREATED),
        ]
        translator.translate(batch)
        translator.states.pin([folder / 'Raw'])
        file.write_text('new\n', encoding='utf-8')
        events: list[FileSystemEvent] = translator.translate([native_event(file, MODIFIED)])
        assert event_labels(events, folder) == ['modified Raw/a.csv', 'closed Raw/a.csv']

    def test_names_that_the_volume_tells_apart_are_two_files(
            self,
            translator: Translator,
            tmp_path: Path,
    ) -> None:
        if is_case_ignored_in(tmp_path):
            pytest.skip('this volume does not tell names apart that differ only in case')
        other = tmp_path / 'Data.csv'
        other.write_text('new\n', encoding='utf-8')
        batch = [native_event(other, CREATED | MODIFIED)]
        events: list[FileSystemEvent] = translator.translate(batch)
        assert event_labels(events, tmp_path) == [
            'created Data.csv',
            'modified Data.csv',
            'closed Data.csv',
        ]


class TestDeletions:
    """When a path counts as deleted."""

    def test_a_deleted_file_is_not_also_reported_as_created(
            self,
            translator: Translator,
            data: Path,
            tmp_path: Path,
    ) -> None:
        batch = [native_event(data, CREATED | MODIFIED | REMOVED)]
        data.unlink()
        events: list[FileSystemEvent] = translator.translate(batch)
        assert event_labels(events, tmp_path) == ['deleted data.csv']

    def test_a_write_just_before_the_deletion_of_a_new_file_is_kept(
            self,
            translator: Translator,
            tmp_path: Path,
    ) -> None:
        new = tmp_path / 'new.csv'
        new.touch()
        created = native_event(new, CREATED)
        translator.translate([created])
        new.write_text('new\n', encoding='utf-8')
        new.unlink()
        batch = [created._replace(flags=CREATED | MODIFIED | REMOVED)]
        events: list[FileSystemEvent] = translator.translate(batch)
        assert event_labels(events, tmp_path) == [
            'modified new.csv',
            'closed new.csv',
            'deleted new.csv',
        ]

    def test_a_vanished_file_is_deleted_if_it_does_not_show_up(
            self,
            translator: Translator,
            data: Path,
            tmp_path: Path,
            tmp_path_factory: pytest.TempPathFactory,
    ) -> None:
        inode = data.stat().st_ino
        data.rename(tmp_path_factory.mktemp('trash') / 'data.csv')
        # FSEvents says that it was renamed, and never where to
        assert translator.translate([native_event(data, RENAMED, inode)]) == []
        assert translator.expire() == []
        remaining = translator.remaining()
        assert remaining is not None
        assert 0 < remaining <= translator.hold
        let_time_pass(translator, translator.hold)
        events: list[FileSystemEvent] = translator.expire()
        assert event_labels(events, tmp_path) == ['deleted data.csv']
        assert translator.remaining() is None

    def test_a_folder_made_again_was_deleted_first(self, tmp_path: Path) -> None:
        store = tmp_path / 'cube.zarr'
        store.mkdir()
        chunk = store / 'zarr.json'
        chunk.write_text('{}', encoding='utf-8')
        orders = list(itertools.permutations(range(4)))
        translators = translators_that_track([store, chunk], len(orders))
        store_inode = store.stat().st_ino
        chunk_inode = chunk.stat().st_ino
        # the old folder is moved out of sight, since Linux would give its inode to the new one
        store.rename(tmp_path.parent / f'{tmp_path.name}-old')
        store.mkdir()
        chunk.write_text('{"a": 1}', encoding='utf-8')
        batch = [
            native_event(store, REMOVED | FOLDER, store_inode),
            native_event(chunk, REMOVED, chunk_inode),
            native_event(store, CREATED | FOLDER),
            native_event(chunk, CREATED | MODIFIED),
        ]
        for order, translator in zip(orders, translators, strict=True):
            shuffled = [
                batch[index]
                for index in order
            ]
            events: list[FileSystemEvent] = translator.translate(shuffled)
            assert event_labels(events, tmp_path) == [
                'deleted cube.zarr/zarr.json',
                'deleted cube.zarr',
                'created cube.zarr',
                'created cube.zarr/zarr.json',
                'modified cube.zarr/zarr.json',
                'closed cube.zarr/zarr.json',
            ]


class TestDroppedEvents:
    """What is found out after FSEvents dropped the events of a folder."""

    def test_known_files_are_compared_again(self, tmp_path: Path) -> None:
        files = {
            name: tmp_path / f'{name}.csv'
            for name in ('written', 'renamed', 'deleted', 'unchanged')
        }
        for file in files.values():
            file.write_text('old\n', encoding='utf-8')
        [translator] = translators_that_track(files.values(), 1)
        files['written'].write_text('longer than before\n', encoding='utf-8')
        deep = tmp_path / 'deep'
        deep.mkdir()
        files['renamed'].rename(deep / 'renamed.csv')
        # made before the deletion, since Linux would give it the inode of the deleted file
        (tmp_path / 'new.csv').touch()
        files['deleted'].unlink()
        dropped = Native(path=str(tmp_path), inode=None, flags=Flag.MUST_SCAN | FOLDER)
        events: list[FileSystemEvent] = translator.translate([dropped])
        assert event_labels(events, tmp_path) == [
            'modified written.csv',
            'closed written.csv',
            'moved renamed.csv deep/renamed.csv',
            # the folder comes last. The session looks for new files in it
            'modified .',
        ]
        let_time_pass(translator, translator.hold)
        events = translator.expire()
        assert event_labels(events, tmp_path) == ['deleted deleted.csv']
        assert translator.expire() == []

    @pytest.mark.parametrize('is_recursive', [False, True])
    def test_a_missing_file_is_looked_for_as_deep_as_the_watch_goes(
            self,
            translator: Translator,
            data: Path,
            tmp_path: Path,
            is_recursive: bool,
    ) -> None:
        deep = tmp_path / 'deep'
        deep.mkdir()
        data.rename(deep / 'data.csv')
        dropped = Native(path=str(tmp_path), inode=None, flags=Flag.MUST_SCAN | FOLDER)
        events: list[FileSystemEvent] = translator.translate([dropped], is_recursive)
        expected = []
        if is_recursive:
            expected = ['moved data.csv deep/data.csv', 'modified .']
        assert event_labels(events, tmp_path) == expected
        assert bool(translator.held) != is_recursive

    def test_a_folder_watched_alone_is_compared_without_the_folders_in_it(
            self,
            data: Path,
            tmp_path: Path,
    ) -> None:
        # a project in the watched folder. It has a watch of its own
        inside = tmp_path / 'project' / 'inside.csv'
        inside.parent.mkdir()
        inside.write_text('old\n', encoding='utf-8')
        [translator] = translators_that_track([data, inside], 1)
        for file in (data, inside):
            file.write_text('longer than before\n', encoding='utf-8')
        dropped = Native(path=str(tmp_path), inode=None, flags=Flag.MUST_SCAN | FOLDER)
        events: list[FileSystemEvent] = translator.translate([dropped], is_recursive=False)
        # the folder is not reported, so the session does not scan it
        assert event_labels(events, tmp_path) == ['modified data.csv', 'closed data.csv']

    def test_a_folder_above_every_known_path_can_be_named(
            self,
            translator: Translator,
            data: Path,
            tmp_path: Path,
    ) -> None:
        data.write_text('longer than before\n', encoding='utf-8')
        dropped = Native(path=os.sep, inode=None, flags=Flag.MUST_SCAN | FOLDER)
        events: list[FileSystemEvent] = translator.translate([dropped])
        assert event_labels(events[:2], tmp_path) == ['modified data.csv', 'closed data.csv']
        assert events[2].src_path == os.sep
