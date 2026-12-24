from __future__ import annotations

from pathlib import Path

import pytest

from trail.macos.states import Move, State, States


def state_of_existing_path(path: Path) -> State:
    """Return what a path holds. Raise AssertionError if it holds nothing."""
    out = State.of(str(path))
    assert out is not None
    return out


class TestState:
    """What a path holds."""

    def test_a_missing_path_holds_nothing(self, tmp_path: Path) -> None:
        file = tmp_path / 'data.csv'
        assert State.of(str(file)) is None
        file.touch()
        # a file is no folder
        assert State.of(str(file / 'inside.csv')) is None

    def test_a_write_leaves_the_same_item(self, tmp_path: Path) -> None:
        file = tmp_path / 'data.csv'
        file.write_text('old\n', encoding='utf-8')
        before: State = state_of_existing_path(file)
        file.write_text('longer than before\n', encoding='utf-8')
        after: State = state_of_existing_path(file)
        assert after.is_same_item(before)
        assert not after.is_same_write(before)

    def test_a_replaced_file_is_another_item(self, tmp_path: Path) -> None:
        file = tmp_path / 'data.csv'
        file.write_text('old\n', encoding='utf-8')
        before: State = state_of_existing_path(file)
        other = tmp_path / 'other.csv'
        other.write_text('new\n', encoding='utf-8')
        other.replace(file)
        after: State = state_of_existing_path(file)
        assert not after.is_same_item(before)

    def test_symlinks_and_hard_links_are_links(self, tmp_path: Path) -> None:
        file = tmp_path / 'data.csv'
        file.touch()
        assert not state_of_existing_path(file).is_link
        symlink = tmp_path / 'symlink.csv'
        symlink.symlink_to(file)
        assert state_of_existing_path(symlink).is_link
        (tmp_path / 'hard.csv').hardlink_to(file)
        assert state_of_existing_path(file).is_link


class TestStates:
    """What each path held when Trail last looked."""

    @pytest.fixture
    def states(self) -> States:
        """The states of a new observer, which knows no path."""
        out = States()
        return out

    def test_a_tracked_path_is_pinned_with_the_folders_above_it(
            self,
            states: States,
            tmp_path: Path,
    ) -> None:
        file = tmp_path / 'data' / 'a.csv'
        file.parent.mkdir()
        file.touch()
        missing = tmp_path / 'data' / 'missing.csv'
        states.pin([file, missing])
        for path in (file, file.parent, tmp_path, missing):
            assert str(path) in states.pinned
        assert states[str(file)] == state_of_existing_path(file)
        assert states[str(file.parent)].is_directory
        assert str(missing) not in states

    def test_a_path_that_stays_pinned_keeps_its_old_state(
            self,
            states: States,
            tmp_path: Path,
    ) -> None:
        file = tmp_path / 'a.csv'
        file.write_text('old\n', encoding='utf-8')
        states.pin([file])
        before: State = states[str(file)]
        file.write_text('longer than before\n', encoding='utf-8')
        other = tmp_path / 'b.csv'
        other.touch()
        # the event of the write has not come yet, and has to find a difference
        states.pin([file, other])
        assert states[str(file)] == before

    def test_only_the_latest_states_of_other_paths_are_kept(
            self,
            states: States,
            tmp_path: Path,
    ) -> None:
        file = tmp_path / 'tracked.csv'
        file.touch()
        states.pin([file])
        states.limit = 3
        state: State = state_of_existing_path(file)
        paths = [
            str(tmp_path / f'{number}.csv')
            for number in range(5)
        ]
        for number, path in enumerate(paths):
            states[path] = state._replace(inode=number)
        assert [
            path
            for path in paths
            if path in states
        ] == paths[2:]
        assert str(file) in states
        assert set(states.inode2paths) >= {2, 3, 4}
        assert 0 not in states.inode2paths

    def test_a_moved_folder_takes_its_states_and_pins_along(
            self,
            states: States,
            tmp_path: Path,
    ) -> None:
        file = tmp_path / 'old' / 'a.csv'
        file.parent.mkdir()
        file.touch()
        beside = tmp_path / 'older.csv'
        beside.touch()
        states.pin([file, beside])
        inside: State = states[str(file)]
        destination = tmp_path / 'new'
        states.move(Move(str(file.parent), str(destination)))
        assert states[str(destination / 'a.csv')] == inside
        assert str(destination / 'a.csv') in states.pinned
        assert str(file) not in states
        # a name that only starts like the folder's stays
        assert str(beside) in states
