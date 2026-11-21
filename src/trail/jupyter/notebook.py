from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass
from datetime import datetime
from typing import ClassVar

from trail.jupyter.event import JupyterEvent


@dataclass(kw_only=True, slots=True, repr=False)
class KernelSessionEvent(JupyterEvent):
    # ai: review docstring
    """
    A notebook attached to a kernel, detached from it, or its kernel restarted.

    Built by `Kernels`, not sent by the server.
    """

    schema: ClassVar[str] = 'trail/kernel-session/v1'
    is_shared: ClassVar[bool] = False
    selectable: ClassVar[tuple[str, ...]] = ('verb', 'kernel_id', 'kernel_name', 'server_path')

    @property
    def kernel_id(self) -> str | None:
        # ai: review docstring
        """The ID of the kernel involved in the notebook session change."""
        out = self.data.get('kernel_id')
        return out

    @property
    def kernel_name(self) -> str | None:
        # ai: review docstring
        """The name of the kernel spec reported by the server."""
        out = self.data.get('kernel_name')
        return out

    @property
    def server_path(self) -> str | None:
        # ai: review docstring
        """The notebook path relative to the reporting server's root."""
        out = self.data.get('path')
        return out

    def details(self) -> Iterator[tuple[str, object]]:
        # ai: review docstring
        """
        Include kernel details and the reported path if no local path was resolved.
        """
        yield from JupyterEvent.details(self)
        for name in ('kernel_name', 'kernel_id'):
            value = getattr(self, name)
            if value:
                yield name, value
        if not self.path:
            yield 'server_path', self.server_path


@dataclass(kw_only=True, slots=True, repr=False)
class ContentsServiceV1Event(JupyterEvent):
    # ai: review docstring
    """A run of saves of one tracked file, from Jupyter Server's contents service."""

    schema: ClassVar[str] = 'https://events.jupyter.org/jupyter_server/contents_service/v1'
    is_shared: ClassVar[bool] = False
    selectable: ClassVar[tuple[str, ...]] = ('verb',)

    # time of the first save
    started: datetime | None = None
    # number of saves
    saves: int = 1
    # file sessions folded into the run
    writes: int = 0

    def __post_init__(self) -> None:
        # ai: review docstring
        """Read `started` from text when replayed."""
        JupyterEvent.__post_init__(self)
        if isinstance(self.started, str):
            self.started = datetime.fromisoformat(self.started)

    @property
    def verb(self) -> str:
        # ai: review docstring
        """The action, with `saved` for a save."""
        if self.data.get('action') == 'save':
            return 'saved'
        out = self.data.get('action', '')
        return out
