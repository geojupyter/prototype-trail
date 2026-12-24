from __future__ import annotations

import os
from collections.abc import Iterable
from pathlib import Path

from watchdog.events import FileSystemEvent

from trail.event import WatchdogEvent


def event_labels(
        events: Iterable[FileSystemEvent | WatchdogEvent],
        folder: Path,
) -> list[str]:
    """Return each event as its type and its paths relative to a folder, such as `moved a b`."""
    out = []
    for event in events:
        source = os.fsdecode(event.src_path)
        label = f'{event.event_type} {os.path.relpath(source, folder)}'
        if event.dest_path:
            destination = os.fsdecode(event.dest_path)
            label += f' {os.path.relpath(destination, folder)}'
        out.append(label)
    return out
