from __future__ import annotations

from collections.abc import Iterator
from typing import ClassVar

from trail import fmt
from trail.details import Detailed
from trail.event import Event


class Block(Detailed):
    """A record with a name, a list and an empty list, shown as a block."""

    def details(self) -> Iterator[tuple[str, object]]:
        """The name, the list and the empty list."""
        yield 'name', 'roads'
        yield 'tables', ['roads', 'bridges']
        yield 'empty', []


class Inline(Block):
    """`Block` shown on one line."""

    layout: ClassVar[str] = 'inline'


def test_block_brackets_lists() -> None:
    expected = (
        'Block\n'
        '    name: roads\n'
        '    tables: [\n'
        '        roads,\n'
        '        bridges,\n'
        '    ]\n'
        '    empty: []'
    )
    assert repr(Block()) == expected


def test_inline_is_one_line() -> None:
    expected = "Inline(name=roads, tables=['roads', 'bridges'], empty=[])"
    assert repr(Inline()) == expected


def test_items_numbers_each_block() -> None:
    expected = (
        'Blocks (1)\n'
        '    0. Block\n'
        '        name: roads\n'
        '        tables: [\n'
        '            roads,\n'
        '            bridges,\n'
        '        ]\n'
        '        empty: []'
    )
    assert fmt.items('Blocks', [Block()]) == expected


def test_flat_joins_lists() -> None:
    assert fmt.flat(['./*.png', 'data/']) == './*.png, data/'
    assert fmt.flat('a b ') == "'a b '"


def test_event_keeps_slots() -> None:
    event = Event()
    assert not hasattr(event, '__dict__')
    assert repr(event).startswith(f'Event(id={event.id}, timestamp=')
