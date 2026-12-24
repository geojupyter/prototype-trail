"""Add the FSEvents batches that a test got to its report, so they show if it fails."""
from __future__ import annotations

import os
import time
from collections.abc import Iterator
from pathlib import Path

import pytest

NAMES = {
    0x1: 'MustScanSubDirs', 0x2: 'UserDropped', 0x4: 'KernelDropped', 0x10: 'HistoryDone',
    0x20: 'RootChanged', 0x100: 'Created', 0x200: 'Removed', 0x400: 'InodeMetaMod',
    0x800: 'Renamed', 0x1000: 'Modified', 0x2000: 'FinderInfoMod', 0x4000: 'ChangeOwner',
    0x8000: 'XattrMod', 0x10000: 'IsFile', 0x20000: 'IsDir', 0x40000: 'IsSymlink',
    0x80000: 'OwnEvent', 0x100000: 'IsHardlink', 0x200000: 'IsLastHardlink', 0x400000: 'Cloned',
}
lines: list[str] = []


@pytest.hookimpl(trylast=True)
def pytest_configure() -> None:
    """Wrap the two methods through which every change passes."""
    from trail.macos import observer

    emit = observer._MacEmitter.events_callback
    dispatch = observer.MacObserver._dispatch

    def events_callback(self, paths, inodes, flags, ids) -> None:
        """Note a batch and pass it on."""
        at = time.monotonic()
        lines.append(f'{at:.4f} batch for {self.watch.path} (recursive: {self.watch.is_recursive})')
        for path, inode, flag, number in zip(paths, inodes, flags, ids, strict=True):
            names = '|'.join(name for bit, name in NAMES.items() if flag & bit)
            lines.append(f'    {path} {inode} {names} {number}')
        emit(self, paths, inodes, flags, ids)

    def _dispatch(self, events) -> None:
        """Note the events that a batch became and pass them on."""
        events = list(events)
        at = time.monotonic()
        for event in events:
            lines.append(f'{at:.4f} -> {event.event_type} {event.src_path} {event.dest_path}')
        dispatch(self, events)

    observer._MacEmitter.events_callback = events_callback
    observer.MacObserver._dispatch = _dispatch

    from trail.jupyter import session

    claim = session.JupyterSession.claim

    def noted_claim(self, event) -> bool:
        """Note how a file session is compared with the saves."""
        run = self.runs.get(Path(event.src_path))
        is_claimed = claim(self, event)
        late = None
        if run is not None:
            late = [round(event.started.timestamp() - at, 3) for at in run.saves]
        at = time.monotonic()
        lines.append(f'{at:.4f} CLAIM {is_claimed} {event.event_type} of {event.src_path}, started {late} s after the saves')
        return is_claimed

    session.JupyterSession.claim = noted_claim


@pytest.hookimpl(wrapper=True)
def pytest_runtest_call(item: pytest.Item) -> Iterator[None]:
    """Keep only what comes during the test itself."""
    lines.clear()
    lines.append(f'{time.monotonic():.4f} the test starts')
    try:
        return (yield)
    finally:
        lines.append(f'{time.monotonic():.4f} the test ends')
        item.add_report_section('call', 'FSEvents', '\n'.join(lines))
