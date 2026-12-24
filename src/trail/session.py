from __future__ import annotations

import os
from typing import TYPE_CHECKING, Self

from trail.node import Node

if TYPE_CHECKING:
    from types import TracebackType


class Session(Node):
    # ai: review docstring
    """
    A run owned by one Watchdog or Jupyter instance.

    A run lasts from `start` to `close` or `stop`. It holds the Trail's lock while it is open.

    - `bool(session)` says whether a run has started in this process and has not closed.
    - `is_active` says whether the run's tasks are alive.
    """

    # whether a run has started and not closed
    is_started = False
    # id of the process that started the run. A forked child inherits the run but none of its
    # threads or tasks
    pid: int

    def __bool__(self) -> bool:
        """Whether a run has started in this process and has not closed."""
        out = (
            self.is_started
            and self.pid == os.getpid()
        )
        return out

    @property
    def is_active(self) -> bool:
        """Whether the run's tasks are alive."""
        raise NotImplementedError

    def start(self) -> bool:
        # ai: review docstring
        """
        Start a run on the running loop.

        Returns:
            Whether the session is active afterward.
        """
        raise NotImplementedError

    def close(self) -> None:
        """End the run without waiting."""
        raise NotImplementedError

    async def stop(self) -> None:
        """End the run and wait for its tasks."""
        raise NotImplementedError

    async def __aenter__(self) -> Self:
        """Start a run, or keep the active one."""
        self.start()
        return self

    async def __aexit__(
            self,
            exc_type: type[BaseException] | None,
            exc: BaseException | None,
            traceback: TracebackType | None,
    ) -> None:
        # ai: review docstring
        """Stop the run and wait for its tasks."""
        await self.stop()
