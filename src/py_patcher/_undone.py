"""Finds what a patch sets in vain, because other code sets it again before anything can use it."""

from __future__ import annotations

import ast
import builtins
from collections import Counter
from collections.abc import Iterator
from functools import cached_property
from typing import Any

from ._edits import Original
from ._effects import Effects
from ._errors import PatchError
from ._statements import (
    FUNCTIONS,
    OWN_NAMES,
    SCOPES,
    TRY,
    bound_by,
    inner_statements,
    is_declaration,
    names_set,
    origins,
    set_by,
)
from ._tree import DEFINITIONS, blocks

#: The statements with blocks that code can run again in, or leave for another one.
_JUMPS = (ast.For, ast.AsyncFor, ast.While, *TRY)
#: The functions that can use any name.
_SEE_ALL = {"dir", "eval", "exec", "globals", "locals", "vars"}

#: A block, and where in it.
_Spot = tuple[list[Any], int]


class Undone:
    """Goes through the code of a file, class or function, also through its blocks."""

    def __init__(self, scope: Any, original: Original):
        self.scope = scope
        self.original = original
        self._effects_of: dict[Any, Effects] = {}

    def check(self) -> None:
        """Raise an error for what the patch sets in vain. It's fine if the patch itself has both like that."""
        self._check_block(self.scope.body, ())

    def _check_block(self, block: list[Any], around: tuple[_Spot, ...]) -> None:
        for at, node in enumerate(block):
            here = (*around, (block, at))
            for names in self._sets(node) if node in self.original.placed else ():
                if other := self._undone_by(node, names, here):
                    advice = "Change it there too" if node.lineno else "Use insert_after() to have this below that"
                    raise PatchError(
                        f"`{', '.join(sorted(names))}` is set again by {self.original.where(other)}, before anything "
                        f"uses it. {advice}",
                        line=self.original.placed[node],
                    )
            if not isinstance(node, DEFINITIONS):
                for inner in blocks(node):
                    self._check_block(inner, here)

    def _undone_by(self, node: Any, names: set[str], here: tuple[_Spot, ...]) -> Any:
        """The code that sets some names again, before anything can use what a statement has set them to."""
        can_jump = any(isinstance(block[at], _JUMPS) for block, at in here[:-1])
        above = [self._effects(old).gives for block, at in here for old in block[:at]]
        is_first = not node.lineno and {*names, "*"}.isdisjoint(self._from_outside.union(*above))
        left = set(names)
        for other, always_runs in _below(here):
            effects = self._effects(other)
            if (can_jump and effects.can_leave) or self._can_use(effects, names, is_first):
                return None
            if not always_runs or left.isdisjoint(effects.gives):
                continue
            if self._is_meant(other, self.original.placed[node]) or _is_same_import(names, node, other):
                return None
            left -= effects.always_gives
            if not left:
                return None if self._is_set_later(names, self.original.placed[node]) else other
        return None

    def _effects(self, node: Any) -> Effects:
        if node not in self._effects_of:
            self._effects_of[node] = Effects(node)
        return self._effects_of[node]

    # MARK: What is known about names

    @cached_property
    def _more_than_once(self) -> set[str]:
        """The names that the code sets in more than one place."""
        nodes = (*self.scope.body, *inner_statements(self.scope.body))
        return {name for name, times in Counter(name for node in nodes for name in bound_by(node)).items() if times > 1}

    @cached_property
    def _from_outside(self) -> set[str]:
        """The names that have a value before the code runs."""
        return {*vars(builtins), *(names_set(self.scope.args) if isinstance(self.scope, FUNCTIONS) else ())}

    @cached_property
    def _shared(self) -> dict[str, bool]:
        """The names that functions in there use, so that any call can, each with whether that is new."""
        found: dict[str, bool] = {}
        for part in ast.walk(self.scope):
            if isinstance(part, OWN_NAMES) and part is not self.scope:
                for name in ast.walk(part):
                    if isinstance(name, ast.Name):
                        found[name.id] = found.get(name.id, False) or name in self.original.new
            elif isinstance(part, SCOPES):
                found |= dict.fromkeys(part.names, True)
        return found

    # MARK: What code does

    def _sets(self, node: Any) -> list[set[str]]:
        """The names and attributes that a statement of the patch sets, if that is all that it does.

        Those in the same set are only in vain together.
        """
        if isinstance(node, DEFINITIONS):  # a decorator can keep it, and one with a line is in the place of an old one
            is_plain = not (node.decorator_list or node.lineno or self.original.language.is_declaration(node))
            found = [{node.name}] if is_plain else []
        elif names := origins(node):
            found = [{name} for name in names]
        elif node.lineno:
            found = [] if is_declaration(node) else [set_by(node)]
        else:  # a new type does something too
            found = [] if isinstance(node, ast.AnnAssign) or self._effects(node).calls else [set_by(node)]
        return [names for names in found if names and names <= self._more_than_once and all(map(_is_attribute, names))]

    def _can_use(self, effects: Effects, names: set[str], is_first: bool) -> bool:
        """Whether a statement can use the value that some names have, or make other code run that can.

        ``is_first`` is whether they had no value there before. Then only the code of the patch can use it.
        """
        if not effects.uses.isdisjoint(names | _SEE_ALL):
            return True
        if any("." in name for name in names):
            whole = {".".join(name.split(".")[:length]) for name in names for length in range(1, name.count(".") + 1)}
            return effects.runs_others or effects.can_leave or not effects.uses_whole.isdisjoint(whole)
        is_shared = any(self._shared.get(name, False) or (name in self._shared and not is_first) for name in names)
        if isinstance(self.scope, ast.Module) and effects.imports and not is_first:  # that module can import this one
            return not names <= effects.always_gives
        return effects.runs_others and is_shared

    def _is_meant(self, other: Any, line: int) -> bool:
        """Whether the patch says itself that some code is below that line of the patch."""
        its = self.original.said.get(other) or self.original.placed.get(other)
        return its >= line if its else other in self.original.new

    def _is_set_later(self, names: set[str], line: int) -> bool:
        """Whether the patch itself has another value for some names below that line."""
        nodes = [node for node in self.scope.body if self.original.placed.get(node, 0) > line]
        return any(names <= self._effects(node).always_gives for node in nodes)


def _below(here: tuple[_Spot, ...]) -> Iterator[tuple[Any, bool]]:
    """What can run after the statement in a place, each with whether it always does."""
    for depth, (block, at) in enumerate(reversed(here)):
        if depth and isinstance(block[at], _JUMPS):
            yield block[at], False
        for other in block[at + 1 :]:
            yield other, True


def _is_same_import(names: set[str], node: Any, other: Any) -> bool:
    """Whether some names are the same thing from the same module after another statement too."""
    return any(names <= dict(origins(node).items() & origins(one).items()).keys()
               for one in (other, *inner_statements([other])))  # fmt: skip


def _is_attribute(name: str) -> bool:
    """Whether this is a name or an attribute, not an item. An ``_`` is for what nothing uses."""
    return name != "_" and all(map(str.isidentifier, name.split(".")))
