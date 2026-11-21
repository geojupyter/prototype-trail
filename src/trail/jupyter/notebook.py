from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import ClassVar

from trail.jupyter.event import JupyterEvent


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
