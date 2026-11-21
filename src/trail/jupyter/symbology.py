from __future__ import annotations

import json
from collections import Counter
from dataclasses import dataclass
from functools import cached_property
from typing import Any, Literal

# a grammar layer's id, and a rule's id or None for the grammar layer's own predicates
type Scope = tuple[str, str | None]


def _canonical(value: object) -> str:
    # ai: review docstring
    """
    Return `value` as JSON text with sorted keys.

    Key order does not change the text.
    """
    out = json.dumps(value, sort_keys=True)
    return out


def _number(value: object) -> str:
    # ai: review docstring
    """Return `value` as text, with whole floats written as integers."""
    # 5.0 from a saved map and 5 from the dialog are the same threshold
    if (
        isinstance(value, float)
        and value.is_integer()
    ):
        value = int(value)
    out = str(value)
    return out


@dataclass(frozen=True, slots=True, kw_only=True)
class _Conditions:
    # ai: review docstring
    """The conditions that limit what a grammar layer or rule applies to."""

    # predicates as canonical JSON
    when: tuple[str, ...] = ()
    # all or any
    when_op: str = 'all'

    @classmethod
    def of(cls, item: dict[str, Any]) -> _Conditions:
        # ai: review docstring
        """Read canonical predicates and default to matching all of them."""
        when = tuple(
            _canonical(predicate)
            for predicate in (
                item.get('when')
                or []
            )
        )
        out = cls(
            when=when,
            when_op=(
                item.get('whenOp')
                or 'all'
            ),
        )
        return out


@dataclass(frozen=True, slots=True, kw_only=True)
class _PredicateChange:
    # ai: review docstring
    """A predicate added to or removed from a scope."""

    # added or removed
    verb: Literal['added', 'removed']
    # grammar layer and rule
    scope: Scope
    # the predicate
    predicate: dict[str, Any]

    @property
    def is_geometry(self) -> bool:
        # ai: review docstring
        """Whether the predicate matches a geometry type."""
        is_geometry = self.predicate.get('type') == 'geometryType'
        return is_geometry

    @property
    def label(self) -> str:
        # ai: review docstring
        """
        The row label: filter, geometry condition or rule condition, then the verb.
        """
        if self.scope[1] is not None:
            out = f'rule condition {self.verb}'
        elif self.is_geometry:
            out = f'geometry condition {self.verb}'
        else:
            out = f'filter {self.verb}'
        return out

    @property
    def text(self) -> str:
        # ai: review docstring
        """The predicate in words. An unknown predicate type is shown as JSON."""
        predicate = self.predicate
        kind = predicate.get('type')
        field = predicate.get('field')
        if kind == 'fieldCompare':
            out = f"{field} {predicate.get('op')} {_number(predicate.get('value'))}"
        elif kind == 'between':
            out = f"{_number(predicate.get('min'))} <= {field} <= {_number(predicate.get('max'))}"
        elif kind == 'fieldEquals':
            out = f"{field} = {_number(predicate.get('value'))}"
        elif kind == 'hasField':
            out = f'has {field}'
        elif kind == 'geometryType':
            out = str(predicate.get('value'))
        else:
            out = _canonical(predicate)
        return out


@dataclass(frozen=True, slots=True, kw_only=True)
class _CombinatorChange:
    # ai: review docstring
    """A scope whose conditions switched between all and any."""

    # grammar layer and rule
    scope: Scope
    # previous setting
    old: str
    # current setting
    new: str

    @property
    def label(self) -> str:
        return 'combinator changed'

    @property
    def text(self) -> str:
        # ai: review docstring
        """The old and new match modes, joined by an arrow."""
        out = f'{self.old} -> {self.new}'
        return out


class SymbologyDiff:
    # ai: review docstring
    """The difference between a layer's style before and after an update."""

    def __init__(
            self,
            old: dict[str, Any] | None,
            new: dict[str, Any] | None,
    ) -> None:
        # style before
        self.old = old
        # style after
        self.new = new

    @staticmethod
    def _conditions(state: dict[str, Any] | None) -> dict[Scope, _Conditions]:
        # ai: review docstring
        """
        Return the conditions of a style, by scope.

        Empty if `state` is not a dict.
        """
        out: dict[Scope, _Conditions] = {}
        if not isinstance(state, dict):
            return out
        for index, grammar in enumerate(
            state.get('layers')
            or []
        ):
            grammar_id = str(grammar.get('id', f'#{index}'))
            out[grammar_id, None] = _Conditions.of(grammar)
            for position, rule in enumerate(
                grammar.get('rules')
                or []
            ):
                rule_id = str(rule.get('id', f'#{position}'))
                out[grammar_id, rule_id] = _Conditions.of(rule)
        return out

    @cached_property
    def before(self) -> dict[Scope, _Conditions]:
        # ai: review docstring
        """Conditions by scope before the update."""
        out = self._conditions(self.old)
        return out

    @cached_property
    def after(self) -> dict[Scope, _Conditions]:
        # ai: review docstring
        """Conditions by scope after the update."""
        out = self._conditions(self.new)
        return out

    @cached_property
    def predicates(self) -> tuple[_PredicateChange, ...]:
        # ai: review docstring
        """The predicates added or removed in each scope."""
        empty = _Conditions()
        changes = []
        scopes = dict.fromkeys([*self.before, *self.after])
        for scope in scopes:
            old = Counter(self.before.get(scope, empty).when)
            new = Counter(self.after.get(scope, empty).when)
            for verb, texts in (('removed', old - new), ('added', new - old)):
                changes.extend(
                    _PredicateChange(
                        verb=verb,
                        scope=scope,
                        predicate=json.loads(text),
                    )
                    for text in texts.elements()
                )
        out = tuple(changes)
        return out

    @cached_property
    def combinators(self) -> tuple[_CombinatorChange, ...]:
        # ai: review docstring
        """The scopes whose all or any setting changed."""
        empty = _Conditions()
        changes = []
        scopes = dict.fromkeys([*self.before, *self.after])
        for scope in scopes:
            old = self.before.get(scope, empty).when_op
            new = self.after.get(scope, empty).when_op
            if old != new:
                changes.append(_CombinatorChange(scope=scope, old=old, new=new))
        out = tuple(changes)
        return out

    @staticmethod
    def stripped(state: dict[str, Any] | None) -> str:
        # ai: review docstring
        """Return a style as JSON text without any conditions."""
        if not isinstance(state, dict):
            return _canonical(state)

        def bare(item: dict[str, Any]) -> dict[str, Any]:
            out = {
                key: value
                for key, value in item.items()
                if key not in ('when', 'whenOp')
            }
            return out

        layers = []
        for grammar in (
            state.get('layers')
            or []
        ):
            layer = bare(grammar)
            layer['rules'] = [
                bare(rule)
                for rule in (
                    grammar.get('rules')
                    or []
                )
            ]
            layers.append(layer)
        out = _canonical({**state, 'layers': layers})
        return out

    @cached_property
    def has_other_changes(self) -> bool:
        # ai: review docstring
        """Whether the style changed apart from its conditions."""
        has_changes = self.stripped(self.old) != self.stripped(self.new)
        return has_changes

    @property
    def has_filter_change(self) -> bool:
        # ai: review docstring
        """Whether any condition changed."""
        has_change = bool(
            self.predicates
            or self.combinators
        )
        return has_change
