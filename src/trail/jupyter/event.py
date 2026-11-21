from __future__ import annotations

import sys
from collections.abc import Iterator
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, ClassVar

from trail.event import Event

if TYPE_CHECKING:
    from trail.jupyter.message import Message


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
    # ai: review docstring
    """An event from a Jupyter server."""

    # event classes keyed by their schema URI
    registry: ClassVar[dict[str, type[JupyterEvent]]] = {}
    # whether every view sends this message
    is_shared: ClassVar[bool] = True
    # fields exposed by default in event selection
    selectable: ClassVar[tuple[str, ...]] = ('verb',)

    # schema URI from the message or the event type
    schema: str = field(repr=False)
    # event feed payload
    data: dict[str, Any] = field(repr=False)
    # URL of the reporting Jupyter server
    server: str = ''
    # absolute path of the file the event concerns, or empty if unresolved
    path: str = ''

    def __init_subclass__(cls, **kwargs: Any) -> None:
        # ai: review docstring
        """
        Register the subclass by its schema.

        A subclass without a schema string is not registered.

        Raises:
            TypeError:
                A different event class has the same schema or name.
        """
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
        # ai: review docstring
        """Normalize the ID and intern the keys of `data`."""
        Event.__post_init__(self)
        self.data = intern(self.data)

    @classmethod
    def from_message(
            cls,
            message: Message,
            /,
            **fields: object,
    ) -> JupyterEvent:
        # ai: review docstring
        """
        Build the event for a message whose map file was found.

        Args:
            message:
                Message with `path` set. Its `asset` is None if the file is not tracked.
            **fields:
                Extra fields of the event. A subclass passes the fields it reads from the payload.
        """
        # a class without a schema of its own keeps the message's
        if not isinstance(cls.schema, str):
            fields['schema'] = message.schema
        data = message.data
        server = message.server.json.url
        path = message.path
        timestamp = message.timestamp
        out = cls(data=data, server=server, path=path, timestamp=timestamp, **fields)
        out.entry = message.asset
        return out

    @property
    def verb(self) -> str:
        # ai: review docstring
        """The action in `data`, or an empty string if omitted."""
        out = self.data.get('verb', '')
        return out

    @property
    def is_local(self) -> bool | None:
        # ai: review docstring
        """Whether the reporting view made the change, or None if unknown."""
        is_local = self.data.get('local')
        if type(is_local) is not bool:
            return None
        return is_local

    def details(self) -> Iterator[tuple[str, object]]:
        # ai: review docstring
        """Include the schema and the action details when known."""
        yield from Event.details(self)
        if self.schema:
            yield 'schema', self.schema
        if self.verb:
            yield 'verb', self.verb
        if self.is_local is not None:
            yield 'local', self.is_local
