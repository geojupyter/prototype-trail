from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass
from typing import ClassVar

from trail.jupyter.event import JupyterEvent


@dataclass(kw_only=True, slots=True, repr=False)
class PageEvent(JupyterEvent):
    # ai: review docstring
    """
    An event that a browser page numbers.

    `frontend_id` names the page. `focus_seq` is its counter.
    """

    @property
    def frontend_id(self) -> str | None:
        # ai: review docstring
        """The ID of the browser page that reported the event."""
        out = self.data.get('frontend_id')
        return out

    @property
    def focus_seq(self) -> int | None:
        # ai: review docstring
        """The page sequence shared by focus and tool changes."""
        out = self.data.get('focus_seq')
        return out


@dataclass(kw_only=True, slots=True, repr=False)
class DocumentEvent(PageEvent):
    # ai: review docstring
    """A map opened, created, closed, activated or deactivated in a page."""

    is_shared: ClassVar[bool] = False
    selectable: ClassVar[tuple[str, ...]] = (
        'verb', 'is_focus', 'tool', 'frontend_id', 'focus_seq', 'widget_id', 'reason',
    )

    @property
    def is_focus(self) -> bool:
        # ai: review docstring
        """Whether this is a focus change, activated or deactivated."""
        out = self.verb in ('activated', 'deactivated')
        return out

    @property
    def tool(self) -> str:
        # ai: review docstring
        """The tool, always JupyterGIS."""
        return 'JupyterGIS'

    @property
    def widget_id(self) -> str | None:
        # ai: review docstring
        """The ID of the map widget in the reporting browser page."""
        out = (
            self.data
            .get('object', {})
            .get('widget_id')
        )
        return out

    @property
    def reason(self) -> str | None:
        # ai: review docstring
        """Why the focus changed."""
        out = (
            self.data
            .get('object', {})
            .get('reason')
        )
        return out

    def details(self) -> Iterator[tuple[str, object]]:
        # ai: review docstring
        """Include the tool, page order and widget details for a focus change."""
        yield from JupyterEvent.details(self)
        if self.is_focus:
            yield 'tool', self.tool
            for name in ('frontend_id', 'focus_seq', 'widget_id', 'reason'):
                value = getattr(self, name)
                if value is not None:
                    yield name, value


@dataclass(kw_only=True, slots=True, repr=False)
class DocumentV1Event(DocumentEvent):
    schema: ClassVar[str] = 'https://schema.jupytergis.org/events/document/v1'


@dataclass(kw_only=True, slots=True, repr=False)
class ModeEvent(PageEvent):
    # ai: review docstring
    """A change of the map editor's tool, such as to Identify or Add Marker."""

    is_shared: ClassVar[bool] = False
    selectable: ClassVar[tuple[str, ...]] = (
        'verb', 'mode', 'previous', 'frontend_id', 'focus_seq',
    )
    # display name of each mode
    labels: ClassVar[dict[str, str]] = {
        'panning': 'none',
        'identifying': 'Identify',
        'marking': 'Add Marker',
        'drawing': 'Edit Features',
    }

    @property
    def mode(self) -> str | None:
        # ai: review docstring
        """The tool mode selected by the user."""
        out = (
            self.data
            .get('object', {})
            .get('mode')
        )
        return out

    @property
    def previous(self) -> str | None:
        # ai: review docstring
        """The tool mode active before the change."""
        out = (
            self.data
            .get('object', {})
            .get('previous')
        )
        return out

    def details(self) -> Iterator[tuple[str, object]]:
        # ai: review docstring
        """Display tool mode labels and the order reported by the browser page."""
        yield from JupyterEvent.details(self)
        for name in ('mode', 'previous'):
            value = getattr(self, name)
            if value is not None:
                yield name, self.labels.get(value, value)
        for name in ('frontend_id', 'focus_seq'):
            value = getattr(self, name)
            if value is not None:
                yield name, value


@dataclass(kw_only=True, slots=True, repr=False)
class ModeV1Event(ModeEvent):
    schema: ClassVar[str] = 'https://schema.jupytergis.org/events/mode/v1'


@dataclass(kw_only=True, slots=True, repr=False)
class ViewportEvent(JupyterEvent):
    # ai: review docstring
    """A move of the map view. The properties describe the view after the move."""

    is_shared: ClassVar[bool] = False
    selectable: ClassVar[tuple[str, ...]] = ('verb', 'coordinates', 'zoom', 'extent')

    @property
    def coordinates(self) -> dict[str, float] | None:
        # ai: review docstring
        """The map center after the movement, in the view projection."""
        out = (
            self.data
            .get('object', {})
            .get('new', {})
            .get('coordinates')
        )
        return out

    @property
    def zoom(self) -> float | None:
        # ai: review docstring
        """The zoom level after the movement."""
        out = (
            self.data
            .get('object', {})
            .get('new', {})
            .get('zoom')
        )
        return out

    @property
    def extent(self) -> list[float] | None:
        # ai: review docstring
        """The new view bounds as `[min_x, min_y, max_x, max_y]`."""
        out = (
            self.data
            .get('object', {})
            .get('new', {})
            .get('extent')
        )
        return out

    def details(self) -> Iterator[tuple[str, object]]:
        # ai: review docstring
        """Include the final center, zoom and bounds reported by the map."""
        yield from JupyterEvent.details(self)
        for name in ('coordinates', 'zoom', 'extent'):
            value = getattr(self, name)
            if value is not None:
                yield name, value


@dataclass(kw_only=True, slots=True, repr=False)
class ViewportV1Event(ViewportEvent):
    schema: ClassVar[str] = 'https://schema.jupytergis.org/events/viewport/v1'
