from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path
from tempfile import TemporaryDirectory

from prompt_toolkit.completion import CompleteEvent
from prompt_toolkit.document import Document

from trail import Trail
from trail.cli.rule_completion import Paths, RulePaths
from trail.dir import build, match

PROJECT = Path('/home/user/project').resolve()


def rule_line_deciding_path(
        lines: Sequence[str],
        path: Path,
        project: Path = PROJECT,
) -> str | None:
    """The line of `lines` that decides whether `path` is tracked, or None."""
    dirs, scopes = build(lines, project)
    return match(path, dirs, scopes)


def is_path_tracked_by_rules(
        lines: Sequence[str],
        path: Path,
        project: Path = PROJECT,
) -> bool:
    """The rules in `lines` track `path`."""
    line = rule_line_deciding_path(lines, path, project)
    return (
        line is not None
        and not line.startswith('!')
    )


class TestMatching:
    """The matching table of `notes/scopes-refactor-review.md` §8."""

    def test_a_root_scope_applies_beneath_a_root(self) -> None:
        assert rule_line_deciding_path(['./', '*.csv'], PROJECT / 'a.csv') == '*.csv'
        assert rule_line_deciding_path(
            ['./', '*.csv'],
            PROJECT / 'deep' / 'er' / 'a.csv',
        ) == '*.csv'

    def test_a_root_scope_does_not_apply_in_a_dir_that_is_not_a_root(self) -> None:
        lines = ['./', '*.csv', '/mnt/data/*.tif']
        assert not is_path_tracked_by_rules(lines, Path('/mnt/data/a.csv'))
        assert is_path_tracked_by_rules(lines, Path('/mnt/data/a.tif'))

    def test_a_dir_scope_takes_only_direct_children(self) -> None:
        assert not is_path_tracked_by_rules(['/mnt/data/*.tif'], Path('/mnt/data/raw/b.tif'))

    def test_a_double_star_reaches_any_depth_and_none(self) -> None:
        lines = ['/mnt/data/**/*.tif']
        assert is_path_tracked_by_rules(lines, Path('/mnt/data/raw/b.tif'))
        assert is_path_tracked_by_rules(lines, Path('/mnt/data/b.tif'))

    def test_a_dir_scope_decides_before_the_root_scopes(self) -> None:
        lines = ['./', '*.csv', '!outputs/**']
        assert rule_line_deciding_path(lines, PROJECT / 'outputs' / 'a.csv') == '!outputs/**'
        assert not is_path_tracked_by_rules(lines, PROJECT / 'outputs' / 'a.csv')

    def test_the_last_matching_line_of_a_dir_wins(self) -> None:
        path = PROJECT / 'outputs' / 'final_1.png'
        assert is_path_tracked_by_rules(['!outputs/**', 'outputs/final_*.png'], path)
        assert not is_path_tracked_by_rules(['outputs/final_*.png', '!outputs/**'], path)

    def test_a_home_scope_is_anchored(self) -> None:
        lines = ['~/Downloads/prefix_*.png']
        home = (
            Path.home()
            .resolve()
        )
        downloads = home / 'Downloads'
        assert is_path_tracked_by_rules(lines, downloads / 'prefix_a.png')
        assert not is_path_tracked_by_rules(lines, downloads / 'sub' / 'prefix_b.png')

    def test_a_dir_outside_the_project(self) -> None:
        lines = ['../dir/*.png']
        assert list(build(lines, PROJECT)[0]) == [PROJECT.parent / 'dir']
        assert is_path_tracked_by_rules(lines, PROJECT.parent / 'dir' / 'a.png')
        assert not is_path_tracked_by_rules(lines, PROJECT / 'a.png')

    def test_case_is_ignored_on_both_sides(self) -> None:
        assert is_path_tracked_by_rules(['./', '*.csv'], PROJECT / 'A.CSV')
        assert is_path_tracked_by_rules(['./', '*.CSV'], PROJECT / 'a.csv')
        assert is_path_tracked_by_rules(['Data/*.PNG'], PROJECT / 'Data' / 'b.png')

    def test_dot_star_takes_every_top_level_file(self) -> None:
        lines = ['./*']
        assert is_path_tracked_by_rules(lines, PROJECT / 'notes.ipynb')
        assert is_path_tracked_by_rules(lines, PROJECT / '.env')
        assert not is_path_tracked_by_rules(lines, PROJECT / 'data' / 'a.csv')

    def test_nothing_outside_a_dir_is_tracked(self) -> None:
        assert rule_line_deciding_path(['./', '*.csv'], Path('/elsewhere/a.csv')) is None
        assert rule_line_deciding_path(['*.csv'], PROJECT / 'a.csv') is None


class TestRoots:
    """`./` and `./*`, and a dir with and without its own root rule, such as `dir/`."""

    files = (
        'a.csv',
        'data/a.csv',
        'notes.ipynb',
        '.env',
    )

    def tracked_file_names(self, lines: Sequence[str]) -> list[str]:
        """The names in `self.files` that the rules in `lines` track."""
        return [
            name
            for name in self.files
            if is_path_tracked_by_rules(lines, PROJECT / name)
        ]

    def test_a_root_versus_every_top_level_file(self) -> None:
        assert self.tracked_file_names(['./', '*.csv']) == ['a.csv', 'data/a.csv']
        assert self.tracked_file_names(['./*', '*.csv']) == ['a.csv', 'notes.ipynb', '.env']

    def test_a_dir_takes_the_root_scopes_only_with_its_root_rule(self) -> None:
        directory = Path('/dir')
        without = ['*.csv', '/dir/*.png']
        assert not is_path_tracked_by_rules(without, directory / 'a.csv')
        assert is_path_tracked_by_rules(without, directory / 'a.png')
        rooted = ['*.csv', '/dir/', '/dir/*.png']
        assert is_path_tracked_by_rules(rooted, directory / 'a.csv')
        assert is_path_tracked_by_rules(rooted, directory / 'a.png')

    def test_a_subtree_is_taken_out_and_partly_back_in(self) -> None:
        lines = ['./', '*.csv', '!data/images/**', 'data/images/*.png']
        assert is_path_tracked_by_rules(lines, PROJECT / 'a.csv')
        assert is_path_tracked_by_rules(lines, PROJECT / 'data' / 'a.csv')
        assert not is_path_tracked_by_rules(lines, PROJECT / 'data' / 'images' / 'a.csv')
        assert is_path_tracked_by_rules(lines, PROJECT / 'data' / 'images' / 'a.png')


class TestCompletion:
    def test_a_dirasset_completes_without_a_slash(self) -> None:
        with TemporaryDirectory() as temporary:
            project = Path(temporary).resolve()
            (project / 'cube.zarr').mkdir()
            (project / 'data').mkdir()
            completer = RulePaths(lambda: project, lambda: project)
            completions = {
                completion.display_text: completion.text
                for text in ('./cu', './da')
                for completion in completer.get_completions(
                    Document(text, len(text)),
                    CompleteEvent(),
                )
            }
            assert completions == {'cube.zarr': 'be.zarr', 'data/': 'ta/'}

    def test_a_directory_completes_through_its_slash(self) -> None:
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root / 'folder').mkdir()
            (root / 'file.csv').write_text('a\n', encoding='utf-8')
            completer = Paths(get_paths=lambda: [str(root)])
            completions = {
                completion.text
                for completion in completer.get_completions(
                    Document('f'),
                    CompleteEvent(completion_requested=True),
                )
            }
            assert completions == {'older/', 'ile.csv'}


class TestReprs:
    RULES = './\n*.csv\ndata/\ndata/*.png\ndata/raw/*.tif\n'

    def test_dirs_and_scopes(self) -> None:
        with TemporaryDirectory() as temporary:
            root = Path(temporary).resolve()
            (root / '.ontrail').write_text(self.RULES, encoding='utf-8')
            trail = Trail(root)
            ids = trail.dirs.ids
            assert repr(trail.dirs) == '\n'.join(
                [
                    'Dirs (3)',
                    '    0. Dir',
                    f'        id: {ids[0]}',
                    f'        path: {root}',
                    '        root: True',
                    '        scopes: []',
                    '    1. Dir',
                    f'        id: {ids[1]}',
                    f'        path: {root}/data',
                    '        root: True',
                    '        scopes: [',
                    '            ./*.png,',
                    '        ]',
                    '    2. Dir',
                    f'        id: {ids[2]}',
                    f'        path: {root}/data/raw',
                    '        root: False',
                    '        scopes: [',
                    '            ./*.tif,',
                    '        ]',
                ]
            )
            assert list(trail.scopes) == ['*.csv']

    def test_a_dir_outside_the_project(self) -> None:
        [directory] = build(['/mnt/data/images/train_*.png'], PROJECT)[0].values()
        assert repr(directory) == (
            'Dir\n'
            f'    id: {directory.id}\n'
            '    path: /mnt/data/images\n'
            '    root: False\n'
            '    scopes: [\n'
            '        ./train_*.png,\n'
            '    ]'
        )

    def test_an_exclusion_reads_from_its_dir(self) -> None:
        [directory] = build(['!outputs/**', 'outputs/final_*.png'], PROJECT)[0].values()
        assert directory.scopes.relative == ('!./**', './final_*.png')
        assert list(directory.scopes) == ['!outputs/**', 'outputs/final_*.png']


if __name__ == "__main__":
    for suite in (TestMatching(), TestRoots(), TestCompletion(), TestReprs()):
        for name in dir(suite):
            if name.startswith('test_'):
                getattr(suite, name)()
                print(f"  ✓ {name.removeprefix('test_').replace('_', ' ')}")
