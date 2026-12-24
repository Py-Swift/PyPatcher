"""What the statements of a patch are in a block of the original."""

from __future__ import annotations

import ast
from collections.abc import Collection, Sequence
from dataclasses import dataclass
from typing import Any

from ._edits import Place
from ._effects import Effects, order_matters
from ._errors import PatchError, in_lines
from ._statements import FUNCTIONS, SCOPES, names_set
from ._tree import line_of

#: What a statement of the patch can be: code that is there, a function or class that is, an import or a ``global``
#: that is, an edit, a ``...`` for all of the code, or new code.
CODE, NAMED, IMPORT, EDIT, REST, NEW = "code", "named", "import", "edit", "rest", "new"


@dataclass(eq=False)
class Step:
    """A statement of the patch, and what it is in the block."""

    mine: Any
    kind: str
    index: int  #: how many there are above it in the patch
    first: Any = None  #: what it is about. For an edit, the statement above that
    last: Any = None  #: the same, or the last one of them. For an edit, the statement below that
    error: PatchError | None = None  #: if it can be about the first or the last one: why that isn't clear
    is_late: bool = False  #: for an import: whether the patch has other code above it
    is_changed: bool = False  #: for an assignment that is there: whether it has another value now
    new: Sequence[Any] = ()  #: the new code
    at: int | None = None  #: where that goes: how many of the old statements are above it


class Steps:
    """The statements of a patch for a block, one after the other. ``Places`` puts the new ones in after that."""

    def __init__(self, place: Place, patch: Sequence[Any], known: Collection[str] = ()):
        self.block: list[Any] = place.node.body
        self.patch = patch
        self._turns = {node: at for at, node in enumerate(patch)}
        self.scope = place.scope or place.node  #: the function, class or file that the block is in
        self.in_function = isinstance(self.scope, FUNCTIONS)
        self.original = place.original
        self.name = place.name  #: what error messages call the block
        self.all: list[Step] = []
        self._effects: dict[Any, Effects] = {}
        self.gone: dict[Any, tuple[Any, Any]] = {}  #: what was above and below the statements that are gone
        self._places: dict[Any, int] = {}  #: where the statements of the block are
        #: What each statement of the block uses that isn't set above it, from before anything was changed.
        self.missing: dict[Any, set[str]] = {}
        self.had: dict[Any, set[str]] = {}  #: the same for what is set above it
        given: set[str] = set()
        for node in self.block:
            self.missing[node] = self.effects(node).needs - given
            self.had[node] = self.effects(node).needs & given
            given |= self.effects(node).gives
        #: The names that have a value from somewhere else, like the parameters of a function.
        self.known = {*known, *given.intersection(*[set().union(*self.missing.values())])}

    # MARK: What is known about the code

    def effects(self, node: Any) -> Effects:
        """What a statement of the patch or the block does."""
        if node not in self._effects:
            self._effects[node] = Effects(node)
        return self._effects[node]

    def order_matters(self, one: Any, other: Any) -> bool:
        """Whether two statements can't change places."""
        return order_matters(self.effects(one), self.effects(other), self.in_function)

    def changed(self, node: Any = None) -> None:
        """A statement of the block isn't what it was, or any of them if none is given."""
        if node is None:
            self._effects.clear()
        else:
            self._effects.pop(node, None)

    def known_inside(self, mine: Any, its: Any, more: Collection[str] = ()) -> set[str]:
        """The names that have a value in the blocks of a statement, from the code around it."""
        above = [*self.block[: self.block.index(its)], *self.patch[: self.patch.index(mine)]]
        found = self.known.union(*(self.effects(node).gives for node in above), more)
        if isinstance(its, ast.For | ast.AsyncFor | ast.While):  # it can be from the last time around
            found.update(names_set(its))
        return found

    def header(self, node: Any) -> str:
        return self.original.language.header(node)

    # MARK: Going through the patch

    @property
    def pairs(self) -> list[tuple[Any, Any]]:
        """The statements of the patch that are there, each with the one in the block."""
        return [(step.mine, step.first) for step in self.all if step.kind == CODE and not step.error]

    def found(self, mine: Any, first: Any, last: Any = None, is_late: bool = False, is_changed: bool = False) -> None:
        """The patch has come to something that is in the block, and that it may have changed."""
        self.changed(first)
        effects = self.effects(mine)
        kind = IMPORT if effects.is_import or isinstance(mine, SCOPES) else NAMED if effects.is_named else CODE
        self._add_found(Step(mine, kind, len(self.all), first, last or first, None, is_late, is_changed))

    def found_one_of(self, mine: Any, there: list[Any], error: PatchError) -> None:
        """The patch has come to something that is there more than once, which is fine without new code next to it."""
        self._add_found(Step(mine, CODE, len(self.all), there[0], there[-1], error))

    def edited(self, mine: Any, above: Any, below: Any) -> None:
        """The patch has come to an edit of what is between two statements, None for the start and the end."""
        self.changed()
        self.all.append(Step(mine, EDIT, len(self.all), above, below))

    def rest(self, mine: Any) -> None:
        """The patch has come to a ``...``, which is all of the code that is there."""
        self.all.append(Step(mine, REST, len(self.all)))

    def add(self, mine: Any, new: Sequence[Any], is_late: bool = False) -> None:
        """The patch has come to something new."""
        self.all.append(Step(mine, NEW, len(self.all), new=new, is_late=is_late))

    def sort(self) -> None:
        """Put them in the order of the patch. Some functions had to be merged before others."""
        self.all.sort(key=lambda step: self._turns[step.mine])
        for at, step in enumerate(self.all):
            step.index = at

    def keep_up(self, before: list[Any]) -> None:
        """The block was changed. ``before`` is what it was."""
        there = {*self.block}
        for at, node in enumerate(before):
            if node not in there:
                above = next((other for other in reversed(before[:at]) if other in there), None)
                below = next((other for other in before[at + 1 :] if other in there), None)
                self.gone[node] = above, below

    def _add_found(self, step: Step) -> None:
        self.look_up_places()
        at = self.above(step.last)
        for other in self.all:
            if other.kind not in (CODE, NAMED, IMPORT) or self._turns[other.mine] > self._turns[step.mine]:
                continue
            if self.above(other.first) > at and self._is_in_order(other, step):
                raise PatchError(
                    f"`{self.header(step.mine)}` is above `{self.header(other.mine)}` in {self.name}, in "
                    f"{in_lines([line_of(step.last)])}. Write it above that in the patch too, or use insert_after() "
                    "to have it there twice"
                )
        self.all.append(step)

    def _is_in_order(self, one: Step, other: Step) -> bool:
        """Whether the order that the patch has two statements in has to be the one of the block.

        A function, class, import or declaration is found by its name, so its place in the patch says nothing.
        But code above a late import can be there to run before that.
        """
        if other.kind != CODE:
            return other.is_late and one.kind == CODE and self.effects(one.first).is_seen_elsewhere
        # A function, class or import only says something about itself.
        return self.order_matters(*(step.first if step.kind == CODE else step.mine for step in (one, other)))

    # MARK: Where things are

    def look_up_places(self) -> None:
        self._places = {node: at for at, node in enumerate(self.block)}

    def above(self, node: Any) -> int:
        """The place right above a statement: how many are above that. If it's gone, where it was."""
        if node in self._places:
            return self._places[node]
        above, _ = self.gone[node]
        return self.below(above) if above else 0

    def below(self, node: Any) -> int:
        """The place right below a statement."""
        if node in self._places:
            return self._places[node] + 1
        _, below = self.gone[node]
        return self.above(below) if below else len(self._places)

    def above_step(self, step: Step) -> int:
        """The place right above what a statement of the patch is about."""
        if step.kind != EDIT:
            return self.above(step.first)
        return self.below(step.first) if step.first else 0

    def below_step(self, step: Step) -> int:
        """The place right below what a statement of the patch is about."""
        if step.kind != EDIT:
            return self.below(step.last)
        return self.above(step.last) if step.last else len(self._places)
