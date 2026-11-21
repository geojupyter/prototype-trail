from __future__ import annotations

from dataclasses import dataclass
from typing import ClassVar

from trail.jupyter.event import JupyterEvent


@dataclass(kw_only=True, slots=True, repr=False)
class DocumentEvent(JupyterEvent):
    # ai: review docstring
    """A map created, opened or closed in a page."""

    is_shared: ClassVar[bool] = False


@dataclass(kw_only=True, slots=True, repr=False)
class DocumentV1Event(DocumentEvent):
    schema: ClassVar[str] = 'https://schema.jupytergis.org/events/document/v1'
