from __future__ import annotations

import sys
from collections.abc import Iterator
from dataclasses import dataclass, field
from typing import Any, ClassVar

from trail.event import Event


def intern(value: Any) -> Any:
    """Copy nested dictionaries and lists, interning dictionary keys."""
    if isinstance(value, dict):
        out = {
            sys.intern(key): intern(item)
            for key, item in value.items()
        }
    elif isinstance(value, list):
        out = [
            intern(item)
            for item in value
        ]
    else:
        out = value
    return out


@dataclass(kw_only=True, slots=True, repr=False)
class JupyterEvent(Event):
    """An event reported by a Jupyter server's event feed."""

    # event classes keyed by their schema URI
    registry: ClassVar[dict[str, type[JupyterEvent]]] = {}
    # fields exposed by default in event selection
    selectable: ClassVar[tuple[str, ...]] = ('verb',)

    # schema URI from the message or the event type
    schema: str = field(repr=False)
    # event feed payload
    data: dict[str, Any] = field(repr=False)
    # URL of the reporting Jupyter server
    server: str = ''
    # absolute path of the file the event concerns, or empty if unresolved
    src_path: str = ''

    def __init_subclass__(cls, **kwargs: Any) -> None:
        """Register the subclass by schema and reject duplicate registrations."""
        schema = cls.schema
        if not isinstance(schema, str):
            schema = ''
        if schema:
            known = cls.registry.get(schema)
            if known is not None:
                is_same_module = known.__module__ == cls.__module__
                is_same_name = known.__qualname__ == cls.__qualname__
                is_dataclass_replacement = (
                    '__slots__' in cls.__dict__
                    and '__dataclass_fields__' in cls.__dict__
                    and cls.__dict__['__dataclass_fields__']
                    is known.__dict__.get('__dataclass_fields__')
                )
                is_same_registration = (
                    is_same_module
                    and (
                        is_same_name
                        or is_dataclass_replacement
                    )
                )
                if not is_same_registration:
                    raise TypeError(f'{schema} is already registered by {known.__name__}')
        super(JupyterEvent, cls).__init_subclass__(**kwargs)
        if schema:
            cls.registry[schema] = cls

    def __post_init__(self) -> None:
        """Normalize the event fields and intern keys in the feed payload."""
        Event.__post_init__(self)
        self.data = intern(self.data)

    @property
    def verb(self) -> str:
        """The action reported by the feed, or an empty string if omitted."""
        out = self.data.get('verb', '')
        return out

    def _repr_items(self) -> Iterator[tuple[str, object]]:
        """Include the schema and the feed action when known."""
        yield from Event._repr_items(self)
        if self.schema:
            yield 'schema', self.schema
        if self.verb:
            yield 'verb', self.verb
