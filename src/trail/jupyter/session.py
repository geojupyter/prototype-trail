from __future__ import annotations

import asyncio
import os
import time
from functools import cached_property
from pathlib import Path
from typing import TYPE_CHECKING

from trail.jupyter.kernels import Kernels
from trail.jupyter.message import SkipReason
from trail.jupyter.server import Servers
from trail.session import Session

if TYPE_CHECKING:
    from trail.event import FileAccessEvent
    from trail.jupyter.jupyter import Jupyter
    from trail.jupyter.message import _Run
    from trail.jupyter.notebook import ContentsServiceV1Event


class JupyterSession(Session):
    """The run that discovers Jupyter servers and listens to their feeds."""

    # Jupyter instance that owns the session
    _parent: Jupyter
    # seconds between server and kernel discovery refreshes
    interval = 2.0
    # discovery task of the current run, or None
    task: asyncio.Task[None] | None = None
    # seconds without a save after which a run of saves of one file is logged
    run_gap = 30.0
    # seconds around a save within which a file session on its path belongs to it
    window = 0.25

    @cached_property
    def servers(self) -> Servers:
        """The Jupyter servers of the run."""
        out = Servers(self)
        return out

    @cached_property
    def runs(self) -> dict[Path, _Run]:
        # ai: review docstring
        """Open run of saves, by file path."""
        out = {}
        return out

    @cached_property
    def kernels(self) -> Kernels:
        # ai: review docstring
        """The kernels that the run follows."""
        out = Kernels(self)
        return out

    @property
    def is_active(self) -> bool:
        """Whether the discovery task is alive."""
        is_active = (
            bool(self)
            and self.task is not None
            and not self.task.done()
        )
        return is_active

    def start(self) -> bool:
        # ai: review docstring
        """
        Start discovery if there is a running loop and Trail's lock is available.

        Returns:
            Whether the session is active after the call.
        """
        if self.is_active:
            return True
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return False
        if not self._trail.lock.acquire(self):
            return False
        self.pid = os.getpid()
        self.is_started = True
        # offer the file sessions of Jupyter's saves to their save runs
        self._trail.watchdog.observers.append(self.claim)
        try:
            self.task = loop.create_task(self.run(), name='jupyter-discovery')
            self.servers.refresh()
        except BaseException:
            self.close()
            raise
        return True

    async def run(self) -> None:
        # ai: review docstring
        """
        Refresh discovery and close idle save runs at each interval until the session stops.

        Discovery covers servers and kernels.
        """
        try:
            while True:
                await asyncio.sleep(self.interval)
                self.servers.refresh()
                self.kernels.refresh()
                self.close_runs(before=time.time() - self.run_gap)
        finally:
            if self.task is asyncio.current_task():
                self.close()

    def close(self) -> None:
        """End the run without waiting."""
        if not self:
            return
        self.is_started = False
        try:
            current = asyncio.current_task()
        except RuntimeError:
            current = None
        if (
            self.task is not None
            and self.task is not current
            and not self.task.done()
            and not self.task.get_loop().is_closed()
        ):
            self.task.cancel()
        try:
            for server in self.servers.values():
                server.close('stopped')
            self.kernels.close()
            # end the file sessions of the last saves, so their runs get them before being logged
            watchdog = self._trail.watchdog.session
            if watchdog:
                for path in list(self.runs):
                    watchdog.end_fold(str(path))
            self.close_runs()
        finally:
            observers = self._trail.watchdog.observers
            if self.claim in observers:
                observers.remove(self.claim)
            self._trail.lock.release(self)

    async def stop(self) -> None:
        """End the run and wait for its tasks."""
        if not self:
            return
        tasks = [
            server.task
            for server in self.servers.values()
            if server.task is not None
            and server.task.get_loop() is asyncio.get_running_loop()
        ]
        if (
            self.task is not None
            and self.task.get_loop() is asyncio.get_running_loop()
        ):
            tasks.append(self.task)
        self.close()
        await asyncio.gather(*tasks, return_exceptions=True)

    def _close_run(self, path: Path) -> ContentsServiceV1Event | None:
        # ai: review docstring
        """
        Log the open run of a file as one event.

        Skips its saves if the file is no longer tracked.

        Returns:
            The logged event, or None if there is no open run or its saves were skipped.
        """
        run = self.runs.pop(path, None)
        if run is None:
            return None
        event = run.event
        asset = event.entry
        if (
            asset is None
            or self._trail.assets.id2entry.get(asset.id) is not asset
        ):
            for message in run.messages:
                message.skip_reason = SkipReason.OFFTRAILED
                message.event = None
            run.server.counts.skipped[SkipReason.OFFTRAILED] += len(run.messages)
            return None
        event.path = str(asset.path)
        event.apply(self._trail)
        run.server.counts.recorded += 1
        return event

    def close_runs(self, before: float | None = None) -> None:
        # ai: review docstring
        """
        Close the open runs.

        Args:
            before:
                Close only the runs whose last save is at or before this time, in seconds since the
                epoch. None closes every run.
        """
        due = [
            path
            for path, run in self.runs.items()
            if (
                before is None
                or run.saves[-1] <= before
            )
        ]
        for path in due:
            self._close_run(path)

    def claim(self, event: FileAccessEvent) -> bool:
        # ai: review docstring
        """
        Whether a run of saves explains a file session.

        If so, the run counts the session, and the session is not logged.
        """
        if event.event_type not in ('modified', 'opened'):
            return False
        run = self.runs.get(Path(event.src_path))
        if run is None:
            return False
        start = event.started.timestamp() - self.window
        end = event.timestamp.timestamp() + self.window
        is_explained = any(
            start <= at <= end
            for at in run.saves
        )
        if not is_explained:
            return False
        run.event.writes += 1
        return True
