# ai: review docstring
"""
The observer that watches directories on this platform.

It is watchdog's own, except on macOS. See `trail.macos` for the reasons.
"""

from __future__ import annotations

import sys
from collections.abc import Iterable
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from watchdog.observers.api import BaseObserver

    from trail.watchdog import WatchdogSession


def observer_for(session: WatchdogSession) -> BaseObserver:
    # ai: review docstring
    """Return a new observer for a session. It is not started."""
    if sys.platform != 'darwin':
        from watchdog.observers import Observer

        out = Observer()
        return out
    from trail.macos.observer import MacObserver

    out = MacObserver()
    return out


def is_behind(observer: BaseObserver) -> bool:
    # ai: review docstring
    """
    Whether an observer read a change that its handler has not seen yet.

    On macOS, a path that vanished is held for a moment before it is reported.
    """
    is_behind = (
        getattr(observer, 'is_holding', False)
        or bool(observer.event_queue.unfinished_tasks)
    )
    return is_behind


def delivery_time(observer: BaseObserver) -> float:
    # ai: review docstring
    """
    Return the seconds a change may take to reach an observer.

    It is 0 where the system queues a change as it is made. FSEvents on macOS delivers it later.
    """
    out = getattr(observer, 'delivery_time', 0.0)
    return out


def pin(
        observer: BaseObserver,
        paths: Iterable[Path],
) -> None:
    # ai: review docstring
    """
    Tell an observer which paths the Trail tracks.

    The one for macOS compares every event with what the path held before, and keeps this for the
    tracked paths. Any other observer has no use for them.
    """
    states = getattr(observer, 'states', None)
    if states is not None:
        states.pin(paths)
