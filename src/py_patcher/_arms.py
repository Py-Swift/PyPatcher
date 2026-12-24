"""Where new branches of an ``if``, and new ``except`` and ``case`` blocks go."""

from __future__ import annotations

import ast
import builtins
from typing import Any

from ._statements import takes_every_case


def place_for_arm(arms: list[Any], new: Any, at: int | None) -> int:
    """Where a new one goes, ``at`` or below that. None is for one that the patch has nothing above.

    It can't be below one that takes everything it is for, and not above one that it takes everything from.
    """
    if at is None:
        at = next((place for place, arm in enumerate(arms) if takes_all(arm, new)), len(arms))
    return max([at, *(place for place, arm in enumerate(arms, 1) if place > at and takes_all(new, arm))])


def takes_all(one: Any, other: Any) -> bool:
    """Whether an ``except`` or ``case`` leaves nothing for another one below it."""
    if isinstance(one, ast.match_case):
        return not one.guard and (takes_every_case(one) or _patterns(other.pattern) <= _patterns(one.pattern))
    if not isinstance(one, ast.ExceptHandler):
        return False
    names = _exceptions(one)
    caught = tuple(kind for kind in map(_builtin, names) if kind is not _Other)
    return all(name in names or issubclass(_builtin(name), caught) for name in _exceptions(other))


def _patterns(pattern: ast.pattern) -> set[str]:
    return {ast.dump(option) for option in (pattern.patterns if isinstance(pattern, ast.MatchOr) else [pattern])}


def _exceptions(handler: ast.ExceptHandler) -> list[str]:
    if handler.type is None:
        return ["BaseException"]
    return list(map(ast.unparse, handler.type.elts if isinstance(handler.type, ast.Tuple) else [handler.type]))


class _Other(Exception):
    """An exception that isn't a builtin."""


def _builtin(name: str) -> type:
    kind = getattr(builtins, name, None)
    return kind if isinstance(kind, type) and issubclass(kind, BaseException) else _Other
