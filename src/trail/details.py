from __future__ import annotations

from collections.abc import Iterator
from typing import ClassVar

from trail import fmt


class Detailed:
    # ai: review docstring
    """
    A record that describes itself as (name, value) pairs.

    `details` yields them. The repr and the console feed are built from them.
    """

    # no __dict__ for slotted dataclasses that inherit this
    __slots__ = ()
    # 'block' shows each detail on its own line; 'inline' shows Name(a=b, ...)
    layout: ClassVar[str] = 'block'

    def details(self) -> Iterator[tuple[str, object]]:
        # ai: review docstring
        """Yield the name and value of each field the record shows."""
        raise NotImplementedError

    def __repr__(self) -> str:
        name = type(self).__name__
        if self.layout == 'inline':
            out = fmt.inline(name, self.details())
        else:
            out = fmt.block(name, self.details())
        return out
