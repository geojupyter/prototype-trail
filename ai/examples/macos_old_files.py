"""Print what a write to a file is told with, if the file is minutes or days old."""
from __future__ import annotations

import os
import sys
import time
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from macos_probe import Probe


def old_files(home: Path, count: int) -> list[Path]:
    """Return some files of the user that are older than a day, from different folders."""
    out: list[Path] = []
    folders = set()
    for parent, names, files in os.walk(home):
        names[:] = [name for name in names if name not in ('Library', 'work', '.Trash')][:40]
        if parent.count(os.sep) - str(home).count(os.sep) > 3:
            names.clear()
        for name in files:
            path = Path(parent, name)
            try:
                metadata = path.lstat()
            except OSError:
                continue
            if (
                path.is_symlink()
                or parent in folders
                or not os.access(path, os.W_OK)
                or metadata.st_size > 1_000_000
                or time.time() - metadata.st_mtime < 86_400
                or time.time() - metadata.st_ctime < 86_400
            ):
                continue
            folders.add(parent)
            out.append(path)
            if len(out) == count:
                return out
    return out


def main() -> None:
    """Change files that are days old, and files that were made some time ago."""
    sys.stdout.reconfigure(line_buffering=True)
    home = Path(os.path.realpath(Path.home()))
    print('up since', os.popen('sysctl -n kern.boottime').read().strip())
    for path in old_files(home, 4):
        metadata = path.stat()
        content = path.read_bytes()
        age = (time.time() - metadata.st_ctime) / 86_400
        print(f'\n== {path.name}, changed {age:.1f} days ago')
        with Probe(path.parent) as probe:
            time.sleep(0.5)
            probe.show('its permissions are set again', lambda: path.chmod(metadata.st_mode))
            probe.show('its permissions change', lambda: path.chmod(metadata.st_mode ^ 0o040))
            probe.show('it is written', lambda: path.write_bytes(content + b'\n'))
            probe.show('it is renamed', lambda: path.rename(path.with_name(path.name + '.new')))
            path.with_name(path.name + '.new').rename(path)
            time.sleep(0.5)
    folder = home / 'macos-old-files'
    folder.mkdir()
    waits = (0, 1, 5, 15, 30, 60, 120, 180)
    for wait in waits:
        (folder / f'{wait}.csv').write_text('a\n', encoding='utf-8')
    start = time.monotonic()
    with Probe(folder) as probe:
        time.sleep(0.5)
        for wait in waits:
            time.sleep(max(0.0, start + wait - time.monotonic()))
            path = folder / f'{wait}.csv'
            probe.show(
                f'a file that was made {time.monotonic() - start:.0f} s ago is written',
                lambda: path.write_text('longer\n', encoding='utf-8'),
            )
        first = folder / '1.csv'
        probe.show('the file written long ago is made longer', lambda: first.write_text('longer still\n'))


if __name__ == '__main__':
    main()
