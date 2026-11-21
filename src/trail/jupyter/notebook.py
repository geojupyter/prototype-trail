from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass
from datetime import datetime
from typing import ClassVar

from trail.jupyter.event import JupyterEvent


@dataclass(kw_only=True, slots=True, repr=False)
class ExecutionEvent(JupyterEvent):
    # ai: review docstring
    """
    One execution of code in a kernel.

    `Kernels` builds it from the kernel's messages. The verbs are `started`, `completed`,
    `errored` and `recovered`.
    """

    schema: ClassVar[str] = 'trail/notebook-execution/v1'
    is_shared: ClassVar[bool] = False
    selectable: ClassVar[tuple[str, ...]] = (
        'verb', 'execution_count', 'kernel_id', 'request_id', 'status', 'code', 'cell_id',
    )

    @property
    def execution_count(self) -> int | None:
        # ai: review docstring
        """The count assigned by the kernel, if available."""
        out = self.data.get('execution_count')
        return out

    @property
    def kernel_id(self) -> str | None:
        # ai: review docstring
        """The ID of the kernel that ran the code."""
        out = self.data.get('kernel_id')
        return out

    @property
    def request_id(self) -> str | None:
        # ai: review docstring
        """The Jupyter execute request ID, when available."""
        out = self.data.get('request_id')
        return out

    @property
    def code(self) -> str:
        # ai: review docstring
        """The submitted code, or an empty string if the event omits it."""
        out = self.data.get('code', '')
        return out

    @property
    def cell_id(self) -> str | None:
        # ai: review docstring
        """The notebook cell ID, if the request was matched to a cell."""
        out = self.data.get('cell_id')
        return out

    @property
    def status(self) -> str | None:
        # ai: review docstring
        """The outcome, `ok` or `error`, or None if the event does not report one."""
        if self.verb == 'completed':
            return 'ok'
        if self.verb == 'errored':
            return 'error'
        return None

    @property
    def duration(self) -> float | None:
        # ai: review docstring
        """Seconds from start to end, if both are known."""
        started = self.data.get('started_at')
        ended = self.data.get('ended_at')
        if (
            not isinstance(started, str)
            or not isinstance(ended, str)
        ):
            return None
        delta = datetime.fromisoformat(ended) - datetime.fromisoformat(started)
        out = delta.total_seconds()
        return out

    def details(self) -> Iterator[tuple[str, object]]:
        # ai: review docstring
        """
        Include a code preview if `status` is None, and timing and output counts when available.
        """
        yield from JupyterEvent.details(self)
        if self.execution_count is not None:
            yield 'execution_count', self.execution_count
        if self.verb in ('started', 'recovered'):
            lines = (
                self.code.splitlines()
                or ['']
            )
            first = lines[0]
            if len(first) > 72:
                first = f'{first[:69]}...'
            if len(lines) > 1:
                first = f'{first} (+{len(lines) - 1} lines)'
            yield 'code', first
        duration = self.duration
        if duration is not None:
            yield 'duration', f'{duration:.3f} s'
        outputs = self.data.get('outputs')
        if outputs:
            yield 'outputs', ', '.join(
                f'{kind} {count}'
                for kind, count in outputs.items()
            )
        error = self.data.get('error')
        if isinstance(error, dict):
            yield 'error', f"{error.get('ename')}: {error.get('evalue')}"
        if self.cell_id is not None:
            yield 'cell_id', self.cell_id
        if not self.path:
            paths = self.data.get('paths')
            if paths:
                yield 'paths', paths
        yield 'kernel_id', self.kernel_id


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
