from __future__ import annotations

import fcntl
import logging
import os
import queue
from collections.abc import Iterable
from functools import cached_property
from pathlib import Path
from typing import Any

from watchdog.events import FileSystemEvent, FileSystemEventHandler
from watchdog.observers.api import EventQueue, ObservedWatch
from watchdog.observers.fsevents import FSEventsEmitter, FSEventsObserver

from trail.macos.states import States, fold
from trail.macos.translate import Flag, Native, Translator

logger = logging.getLogger(__name__)


class _MacEmitter(FSEventsEmitter):
    # ai: review docstring
    """
    Queues what FSEvents gives for one watch, a batch at a time.

    `MacObserver` translates the batches. watchdog's own emitter turns each into events by its
    flags.
    """

    @cached_property
    def root(self) -> str:
        # ai: review docstring
        """The watched folder without symlinks, as FSEvents gives it."""
        out = os.path.realpath(self.watch.path)
        return out

    def events_callback(
            self,
            paths: list[str],
            inodes: list[int | None],
            flags: list[int],
            ids: list[int],
    ) -> None:
        # ai: review docstring
        """
        Queue one batch. This runs on the thread of the watch.

        - FSEvents reports everything below a folder. For a watch that is not recursive, only the
          folder and what is directly in it are kept.
        - If events were dropped, FSEvents names a folder in which they were. It can be one above
          the watched folder. The watched folder then takes its place.
        """
        root = fold(self.root)
        natives = []
        for path, inode, flag in zip(paths, inodes, flags, strict=True):
            is_dropped = bool(flag & Flag.MUST_SCAN)
            if (
                is_dropped
                and root.startswith(fold(path).rstrip(os.sep) + os.sep)
            ):
                path = self.root
            if (
                self.watch.is_recursive
                or fold(path) == root
                or (
                    fold(os.path.dirname(path)) == root
                    # what was dropped is deeper than the watch
                    and not is_dropped
                )
            ):
                native = Native(path=path, inode=inode, flags=flag)
                natives.append(native)
        if natives:
            self._event_queue.put((natives, self.watch))


class MacObserver(FSEventsObserver):
    # ai: review docstring
    """
    The observer that watches directories on macOS.

    It gives the batches of every watch to one `Translator`, on the observer thread. Two watches
    can report the same item, or one path each of a rename. The translator sees both.
    """

    # seconds a change may take to arrive. In eight runs on GitHub's macOS machines, the first of
    # three deletions took less than 0.05 s
    delivery_time = 0.25

    def __init__(self) -> None:
        super().__init__()
        self._emitter_class = _MacEmitter
        self.translator = Translator()
        # whether the handlers are still to be told of events that the translator has let go
        self.is_dispatching = False

    @property
    def states(self) -> States:
        # ai: review docstring
        """What each path held when it was last looked at. `trail.observer.pin` fills it."""
        return self.translator.states

    @property
    def is_holding(self) -> bool:
        # ai: review docstring
        """
        Whether the handlers are still to be told of something.

        It is a batch that is not translated yet, a path that vanished and is held, or an event that
        is being dispatched.
        """
        # the order matters. A batch counts in the queue until its paths are held, and a path is
        # held until its event is being dispatched
        is_holding = (
            bool(self.event_queue.unfinished_tasks)
            or bool(self.translator.held)
            or self.is_dispatching
        )
        return is_holding

    def schedule(
            self,
            event_handler: FileSystemEventHandler,
            path: str | Path,
            **kwargs: Any,
    ) -> ObservedWatch:
        # ai: review docstring
        """
        Watch a directory.

        Raises:
            OSError:
                The directory does not exist or cannot be opened. FSEvents would accept it and never
                report anything.
        """
        path = _path_on_disk(path)
        out = super().schedule(event_handler, path, **kwargs)
        return out

    def dispatch_events(self, event_queue: EventQueue) -> None:
        # ai: review docstring
        """
        Dispatch the events of the next batch, and what is due without one.

        A path that vanished is given up only if no batch is waiting. The next one may tell where
        the item went.
        """
        timeout = self.translator.remaining()
        try:
            entry = event_queue.get(timeout=timeout)
        except queue.Empty:
            entry = None
        if entry is self.stop_event:
            event_queue.task_done()
            return
        self.is_dispatching = True
        events: list[FileSystemEvent] = []
        if entry is not None:
            natives, watch = entry
            # an exception would end the only thread that serves the watches
            try:
                events = self.translator.translate(natives, watch.is_recursive)
            except Exception:
                logger.exception('a batch of FSEvents could not be translated')
        if event_queue.empty():
            events += self.translator.expire()
        self._dispatch(events)
        self.is_dispatching = False
        if entry is not None:
            event_queue.task_done()

    def _dispatch(self, events: Iterable[FileSystemEvent]) -> None:
        # ai: review docstring
        """Give each event once to every handler, whichever watches reported it."""
        with self._lock:
            handlers = set().union(*self._handlers.values())
        for event in events:
            for handler in handlers:
                handler.dispatch(event)


def _path_on_disk(path: str | Path) -> str:
    # ai: review docstring
    """
    Return the path of a directory as it is spelled on disk, without symlinks.

    The user may have typed it in another case. FSEvents gives the spelling on disk.
    """
    descriptor = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        # it is defined only on macOS, and takes a buffer of the longest path there
        out = fcntl.fcntl(descriptor, fcntl.F_GETPATH, bytes(1024))
    finally:
        os.close(descriptor)
    out = os.fsdecode(out.rstrip(b'\0'))
    return out
