"""Finds the place for the new code of a patch."""

from __future__ import annotations

import ast
import builtins
import re
from collections.abc import Iterator
from itertools import product
from typing import Any, NamedTuple

from ._effects import Effects, used_later, uses_itself
from ._errors import PatchError, in_lines
from ._match import fits
from ._statements import (
    FUNCTIONS,
    SCOPES,
    TRY,
    Path,
    imports_like,
    inner_statements,
    is_declaration,
    leaves,
    names_set,
    origins,
    runs,
    set_by,
    targets,
)
from ._steps import CODE, EDIT, IMPORT, NAMED, NEW, REST, Step, Steps
from ._tree import CIMPORT, DEFINITIONS, after_docstring, blocks, hole, import_source, only_header


class Bound(NamedTuple):
    """How far up or down some new code can go, and the statement that is the reason."""

    at: int
    node: Any = None


class Places:
    """Puts the new code of a patch in a block, when everything else is known.

    It goes right below what the patch has above it, or else right above what is below it. If the
    patch has nothing around it that is there, it goes below what sets the thing that it changes, or
    to the end. Functions, classes, imports and edits are found by what they say, wherever they are,
    so they count less than other code. New code always goes below what it needs.

    A place is a number: how many of the old statements are above it.
    """

    def __init__(self, steps: Steps):
        self.steps = steps
        self.new = [step for step in steps.all if step.new]
        self.effects = steps.effects
        self.old = list(steps.block)  #: the block without the new code
        self._given: dict[str, list[int]] = {}  #: which statements give something a value
        self._declared: dict[str, int] = {}  #: the places below the declarations
        self._lacking: dict[str, int] = {}  #: the first one that needs a name for which there is no value any more
        self._highest: dict[Step, Bound] = {}  #: how far down new code can go, because of the old code
        steps.changed()
        steps.look_up_places()
        for at, node in enumerate(self.old):
            effects = self.effects(node)
            for name in effects.needs - self._given.keys() - steps.missing.get(node, set()) - steps.known:
                self._lacking.setdefault(name, at)
            for name in effects.gives:
                self._given.setdefault(name, []).append(at)
            if is_declaration(node):
                self._declared |= dict.fromkeys(effects.sets, at + 1)

    def put_in(self) -> None:
        for step in reversed(self.new):  # most of the code that has to be below it is further down
            self._high(step)
        for step in sorted(self.new, key=self._turn):
            step.at = self._place_for_import(step) if self._is_import(step) else self._place(step)
        block = self.steps.block
        block.clear()
        for at in range(len(self.old) + 1):
            for step in self._in_order([step for step in self.new if step.at == at]):
                self._check_it_runs(step)
                block += step.new
            block += self.old[at : at + 1]
        if self.new:
            code = [node for node in block if not isinstance(node, ast.Pass) and not hole(node)]
            block[:] = code or block
        self._check_needs()

    def _turn(self, step: Step) -> int:
        """Functions and classes come last, because they can go wherever other new code needs them. Then imports."""
        return 2 if self._is_import(step) else int(self._is_named(step))

    def _is_import(self, step: Step) -> bool:
        return self.effects(step.mine).is_import

    def _is_named(self, step: Step) -> bool:
        return self.effects(step.mine).is_named

    def _place(self, step: Step) -> int:
        """The place for new code that isn't an import."""
        if self.steps.in_function and is_declaration(step.mine):
            return self._start()
        low, high = self._window(step)
        at, is_sure = self._natural(step)
        if low.at > high.at:
            raise self._conflict(step, low, high)
        return self._moved(step, min(max(at, low.at), high.at), high, is_sure)

    # MARK: - Where the patch has it

    def _natural(self, step: Step) -> tuple[int, bool]:
        """The place next to what the patch has around some new code, and whether that is one that says it for sure."""
        steps = self.steps
        above, below = steps.all[: step.index], steps.all[step.index + 1 :]
        last = next((other for other in reversed(above) if other.kind in (CODE, REST)), None)
        first = next((other for other in below if other.kind in (CODE, REST)), None)
        if last and first and last.kind == first.kind == REST:
            message = "it isn't clear where the code between these two `...` goes. Write a line next to it that is"
            raise self._error(step, f"{message} there, too")
        top = 0 if last is None else self._end(step) if last.kind == REST else steps.below(last.first)
        bottom = len(self.old) if first is None else self._start() if first.kind == REST else steps.above(first.last)
        if not any(other and other.kind == REST for other in (last, first)):
            self._check_is_not_there(step, self.old[top:bottom])
        beside = None  # the place below something that is found by its name, if that is in between
        for other in above[above.index(last) + 1 if last else 0 :]:
            place = -1 if other.kind == NEW else steps.below_step(other)
            if top <= place <= bottom and (other.kind != IMPORT or beside is None or place > beside):
                beside = place
        if beside is not None:
            moved = self._moved(step, beside, Bound(len(self.old)), is_sure=False)
            if moved == beside or moved > bottom:  # what undoes it is below it in the patch too
                return beside, True
        for other, place in (last, top), (first, bottom):
            if other and other.error:
                raise other.error
            if other is last and other:
                return place if beside is None else beside, True
            if other:
                between = [steps.above_step(one) for one in below[: below.index(other)] if one.kind != NEW]
                return max(next((one for one in between if one <= place), place), self._start()), True
        self._check_is_clear(step)
        if (place := self._below_what_it_changes(step)) is not None:
            return place, False
        if beside is None:
            beside = next((max(steps.above_step(other), self._start()) for other in below if other.kind != NEW), None)
        if beside is not None:
            for name in self._wanted(step)[0]:
                if not self._has_value(name, step, beside):
                    self._last_of(step, (name,))
            return beside, False
        for other in (*reversed(above), *below):
            if not self._is_import(other) and (place := self._below_what_it_changes(other)) is not None:
                return place, False
        return self._end(step), False

    def _start(self) -> int:
        """The place above all of the code."""
        at = after_docstring(self.old)
        while at < len(self.old) and self._has_to_be_first(self.old[at]):
            at += 1
        return at

    def _has_to_be_first(self, node: Any) -> bool:
        if self.steps.in_function:
            return isinstance(node, SCOPES) or is_declaration(node)
        return getattr(node, "module", None) == "__future__"

    def _end(self, step: Step) -> int:
        """The place below all of the code, but above what would keep new code from running."""
        if not self.old:
            return 0
        last = self.old[-1]
        is_main = isinstance(last, ast.If) and ast.unparse(last.test) == "__name__ == '__main__'"
        if not (is_main or self.effects(last).leaves):
            return len(self.old)
        if self.effects(step.mine).leaves and any(blocks(last)):
            header = self.steps.header
            raise self._error(
                step,
                f"above `{header(last)}`, `{header(step.mine)}` would keep that from running. Use replace() on it, "
                "or write the code that is above this one in the patch too",
            )
        return len(self.old) - 1

    def _check_is_not_there(self, step: Step, near: list[Any]) -> None:
        """Raise an error if the code around the place of a new statement has that in another block, or without a block.

        The patch can mean the one that is there. Or it wants to put a block around code that is there.
        """
        mine, header = step.mine, self.steps.header
        if isinstance(mine, TRY):
            self._check_is_another_try(step, near)
        if self._is_named(step) or self.effects(mine).leaves:
            return
        pattern = only_header(mine) if any(blocks(mine)) else mine
        inner = [] if isinstance(mine, TRY) else inner_statements(near)
        if there := [old.lineno for old in inner if old.lineno and fits(pattern, old) is not None]:
            raise self._error(
                step,
                f"`{header(mine)}` is only inside other blocks, in {in_lines(there)}. Write the block around it in the "
                "patch too, or use insert_after() to have it here as well",
            )
        for block in blocks(mine):
            code = [one for one in block if runs(one) and not leaves(one)]
            pairs = [(one, old) for one in code for old in near if old.lineno and fits(one, old) is not None]
            does_more = any(not (effects := self.effects(old)).is_value or effects.calls for _, old in pairs)
            if does_more and {one for one, _ in pairs} == {*code}:
                raise self._error(
                    step,
                    f"`{header(pairs[0][1])}` is in {in_lines([old.lineno for _, old in pairs])} already. Use "
                    f"replace() to put `{header(mine)}` around that, or insert_after() to have it there twice",
                )

    def _check_is_another_try(self, step: Step, near: list[Any]) -> None:
        """Raise an error if one that is there has some of the same code. A ``try`` has no header to know it by.

        That is fine if the one that is there just sets something, because then only the last one counts.
        """
        mine = [*step.mine.body, *inner_statements(step.mine.body)]
        for old in near:
            if not isinstance(old, TRY) or not old.lineno:
                continue
            code = [node for node in inner_statements([old]) if runs(node) and not any(blocks(node))]
            if not self.effects(old).calls and all(targets(node) and not uses_itself(node) for node in code):
                continue
            its = [*old.body, *inner_statements(old.body)]
            if there := next((other for one, other in product(mine, its) if self._does_the_same(one, other)), None):
                raise self._error(
                    step,
                    f"the `try:` in {in_lines([old.lineno])} has `{self.steps.header(there)}` in it too. If this is "
                    "about that one, write a `...` in it for the code that stays. For one more, use insert_after()",
                )

    def _does_the_same(self, one: Any, other: Any) -> bool:
        """Whether two statements set the same thing, or say the same. An ``if x: return`` or ``x += 1`` says little."""
        if targets(one) and targets(other) and not (uses_itself(one) or uses_itself(other)):
            return not set_by(one).isdisjoint(set_by(other))
        effects = self.effects(one)
        says_little = isinstance(one, ast.AugAssign) or (effects.can_leave and not effects.calls)
        return (effects.is_import or (runs(one) and not says_little)) and fits(one, other) is not None

    # MARK: - What it changes

    def _below_what_it_changes(self, step: Step) -> int | None:
        """The place right below what sets the thing that new code changes, None if nothing does."""
        places = []
        for path in [path for node in step.new for path in self.effects(node).results]:
            parts = [path[:length] for length in range(1, len(path) + 1)]
            places += [self._last_of(step, part) for part in parts if self._phases(part)][-1:]
        return max(places, default=None)

    def _phases(self, path: Path) -> list[list[int]]:
        """Which old statements set something. The next list of them starts with a value that isn't made of the last
        one, if that was used in between. The first one is empty if something is used before it is set."""
        phases: list[list[int]] = [[]]
        said, is_used = path[-1], False
        for at, node in enumerate(self.old):
            effects = self.effects(node)
            is_needed = said in effects.needs
            if not effects.gives.isdisjoint(path):
                if is_used and not is_needed:
                    phases.append([])
                phases[-1].append(at)
                is_used = False
            elif is_needed or (len(path) > 1 and effects.calls and phases[-1]):
                is_used = True
        return phases if phases[-1] else []

    def _last_of(self, step: Step, path: Path) -> int:
        """The place below the statements that set something, 0 if none does. An error if it isn't clear which."""
        phases = self._phases(path)
        every = [at for phase in phases for at in phase]
        if not every or self._is_named(step):
            return every[-1] + 1 if every else 0
        lines = [line for at in every for line in self._lines_of(self.old[at], path)]
        said, header = path[-1], self.steps.name
        if any(said in self.effects(node).needs for node in step.new) and not self._is_there_after(every, path):
            raise self._error(step, self._only_inside(said, lines))
        if len(phases) > 1:
            times = "more than once" if all(phases) else "after it is used"
            raise self._error(
                step,
                f"`{said}` is set {times} in {header}, in {in_lines(lines)}. Write the line right above or below "
                "this one in the patch too, or use replace() or insert_after()",
            )
        return every[-1] + 1

    def _is_there_after(self, places: list[int], path: Path) -> bool:
        """Whether something has a value after some old statements, that isn't just meant for a block in them."""
        if path[0] in self.steps.known:
            return True
        for at in places:
            node: Any = self.old[at]
            headers = [getattr(node, "target", None)] if isinstance(node, ast.For | ast.AsyncFor) else []
            headers += node.items if isinstance(node, ast.With | ast.AsyncWith) else []
            inside = {name for header in headers for name in names_set(header)}
            if not self.effects(node).always_gives.difference(inside).isdisjoint(path):
                return True
        return any(path[-1] in self.effects(node).needs for node in self.old[places[-1] + 1 :])

    def _lines_of(self, node: Any, path: Path) -> list[int]:
        """The lines in which a statement sets something."""
        if not any(blocks(node)) or isinstance(node, DEFINITIONS):
            return [node.lineno]
        inner = [other for other in inner_statements([node]) if not any(blocks(other))]
        return [other.lineno for other in inner if not Effects(other).gives.isdisjoint(path)] or [node.lineno]

    def _only_inside(self, said: str, lines: list[int]) -> str:
        return (
            f"`{said}` is only set inside other blocks, in {in_lines(lines)}. Write the block around it in the patch "
            "too, or a line that is next to it to set it here as well"
        )

    def _check_is_clear(self, step: Step) -> None:
        """Raise an error if the patch has nothing around a new ``x = 1``, and there is more than one place for it."""
        names = set_by(step.mine)
        if not names or is_declaration(step.mine) or uses_itself(step.mine):
            return
        said = ", ".join(sorted(names))
        there = [node for node in self.old if names & self.effects(node).gives]
        if there and not any(names & set_by(node) for node in there):
            lines = [line for node in there for name in names for line in self._lines_of(node, (name,))]
            raise self._error(step, self._only_inside(said, lines))
        plain = {name for name in names if name.isidentifier()}
        if self.steps.in_function and not there:
            if used := [node.lineno for node in self.old if plain & self.effects(node).uses]:
                message = f"`{said}` is used in {in_lines(used)}, so it isn't clear where this goes. Write the line"
                raise self._error(step, f"{message} right above or below it in the patch too")

    # MARK: - What it needs

    def _window(self, step: Step) -> tuple[Bound, Bound]:
        """How far up and down new code can go, because of what is there and what the patch has around it."""
        steps, effects = self.steps, [self.effects(node) for node in step.new]
        lows, highs = [Bound(0)], [self._high(step)]
        for other in self.new:
            if other is not step and other.at is not None:
                if self._is_above(other, step):
                    lows.append(Bound(other.at, other.new[-1]))
                elif self._is_above(step, other):
                    highs.append(Bound(other.at, other.new[0]))
        for other in steps.all[: step.index]:
            if other.kind == CODE and any(steps.order_matters(other.first, node) for node in step.new):
                lows.append(Bound(steps.below(other.first), other.first))
        gives = set().union(*(one.gives for one in effects))
        for name in gives.union(*(one.uses for one in effects)) & self._declared.keys():
            lows.append(Bound(self._declared[name], self.old[self._declared[name] - 1]))
        if self._is_named(step):  # its name has this value last, unless the patch sets it again
            for name in gives.difference(*(self.effects(other.mine).sets for other in steps.all[step.index + 1 :])):
                lows += [Bound(at + 1, self.old[at]) for at in self._given.get(name, ()) if self._is_other(step, at)]
        return max(lows, key=lambda bound: bound.at), min(highs, key=lambda bound: bound.at)

    def _high(self, step: Step) -> Bound:
        """How far down new code can go, because of the old code that has to be below it, or below what needs it."""
        if step in self._highest:
            return self._highest[step]
        steps, effects = self.steps, [self.effects(node) for node in step.new]
        self._highest[step] = Bound(len(self.old))  # for new code that needs each other
        gives = set().union(*(one.gives for one in effects))
        nodes = [self.old[self._lacking[name]] for name in gives & self._lacking.keys()]
        for other in steps.all[step.index + 1 :]:
            if other.kind == CODE and any(steps.order_matters(other.first, node) for node in step.new):
                nodes.append(other.last)
            elif other.kind == IMPORT and other.is_late and any(one.is_seen_elsewhere for one in effects):
                nodes.append(other.first)
            elif other.kind in (IMPORT, NAMED) and self._is_named(step) and gives & self.effects(other.mine).sets:
                nodes += [old for old in self.old if old is other.first and self._is_other(step, self.old.index(old))]
            elif other.kind == REST:
                there = {one.first for one in steps.all[: step.index] if one.kind == CODE}
                nodes += [old for old in self.old if runs(old) and not is_declaration(old) and old not in there][:1]
        below = [self._high(other) for other in self.new if other is not step and self._is_above(step, other)]
        bounds = [Bound(len(self.old)), *(Bound(steps.above(node), node) for node in nodes), *below]
        self._highest[step] = min(bounds, key=lambda bound: bound.at)
        return self._highest[step]

    def _is_other(self, step: Step, at: int) -> bool:
        """Whether an old statement gives a name another value than some new code. The same import doesn't."""
        mine, its = origins(step.new[0]), origins(self.old[at])
        return not mine.keys() & its.keys() or any(mine[name] != its[name] for name in mine.keys() & its.keys())

    def _is_above(self, one: Step, other: Step) -> bool:
        """Whether some new code has to be above some other new code."""
        if self._is_named(one) or self._is_named(other):
            if self._depends_on(other, one):
                return True
            if self._depends_on(one, other):
                return False
        if one.index > other.index:
            return False
        if other.is_late and any(self.effects(node).is_seen_elsewhere for node in one.new):
            return True
        return any(self.steps.order_matters(mine, its) for mine in one.new for its in other.new)

    def _depends_on(self, step: Step, other: Step) -> bool:
        """Whether some new code needs a name that only some other new code sets."""
        needs = set().union(*(self.effects(node).needs | self.effects(node).types for node in step.new))
        gives = set().union(*(self.effects(node).gives for node in other.new))
        return any(name not in self.steps.known and name not in self._given for name in needs & gives)

    def _in_order(self, row: list[Step]) -> Iterator[Step]:
        """The new code for one place in the order of the patch, but functions and the like above what needs them."""
        while row:
            free = [step for step in row if not any(self._is_above(other, step) for other in row if other is not step)]
            yield (step := (free or row)[0])
            row = [other for other in row if other is not step]

    def _moved(self, step: Step, at: int, high: Bound, is_sure: bool) -> int:
        """The same place, or one further down where new code has what it needs, and where it isn't undone.

        ``is_sure`` is whether the patch says where it goes. Then it stays there if that can be right.
        """
        needs, maybe = self._wanted(step)
        paths = self._can_be_undone(step)
        before = -1
        while before != at:
            before = at
            for name in needs + maybe:
                there = None if self._has_value(name, step, at) else self._given_next((name,), at, is_sure=False)
                if there and there.at > high.at and name in needs:
                    raise self._conflict(step, there, high)
                at = there.at if there and there.at <= high.at else at
            for path, is_part in paths:
                if not is_part or self._given.get(path[-1], [at])[0] >= at:
                    there = self._given_next(path, at, is_sure)
                    at = there.at if there and there.at <= high.at else at
        return at

    def _wanted(self, step: Step) -> tuple[list[str], list[str]]:
        """The names that new code needs a value for, and those that it may need one for."""
        needs: set[str] = set()
        maybe: set[str] = set()
        nodes = list(step.new)
        for node in nodes:
            effects = self.effects(node)
            needs |= {name for name in effects.lacks if name.isidentifier() and not hasattr(builtins, name)}
            maybe |= effects.needs | effects.types
            for other in self.new:  # what is going to be above it needs something too
                if other.at is None and other.new[0] not in nodes and self._is_named(other):
                    nodes += other.new if self._depends_on(step, other) else ()
        maybe |= self._used_by_calls(nodes)
        known = {*self._given, *self.steps.known}
        if not needs <= known.union(*(self.effects(node).gives for other in self.new for node in other.new)):
            maybe.add("*")  # it can be from a `from x import *`
        return sorted(needs), sorted(name for name in maybe - needs if name == "*" or name.isidentifier())

    def _used_by_calls(self, nodes: list[Any]) -> set[str]:
        """The names that the functions need which some new code calls."""
        code = [*self.old, *(node for step in self.new for node in step.new)]
        functions = {node.name: node for node in code if isinstance(node, DEFINITIONS)}
        found: set[str] = set()
        called = set().union(*(self.effects(node).called for node in nodes))
        while there := called & functions.keys():
            function: Any = functions.pop(min(there))
            if isinstance(function, ast.ClassDef):
                function = next((node for node in function.body if getattr(node, "name", None) == "__init__"), None)
            found |= used_later(function) if isinstance(function, FUNCTIONS) else set()
            called |= found
        return found

    def _can_be_undone(self, step: Step) -> list[tuple[Path, bool]]:
        """What a value that comes next would undo: what new code sets, or changes a part of.

        The second one of each is whether that is a part of something, so that a value above it is as good.
        """
        found: list[tuple[Path, bool]] = []
        for path in [path for node in step.new for path in self.effects(node).results]:
            found += [(path[-1:], False), *((path[:length], True) for length in range(2, len(path)))]
        scope = self.steps.scope
        if self.steps.in_function and scope.name == "__init__" and scope.args.args:
            own = scope.args.args[0].arg  # that has no attributes before they are set here
            needs = set().union(*(self.effects(node).needs for node in step.new))
            found += [((own, name), True) for name in needs if re.fullmatch(rf"{re.escape(own)}\.\w+", name)]
        return found

    def _has_value(self, name: str, step: Step, at: int) -> bool:
        """Whether a name has a value in the place of some new code."""
        if name in self.steps.known or self._given.get(name, [at])[0] < at:
            return True
        for other in self.new:
            if other is not step and any(name in self.effects(node).gives for node in other.new):
                if other.at is None and self._is_named(other):
                    return True
                if other.at is not None and other.at <= at and not self._is_above(step, other):
                    return True
        return False

    def _given_next(self, path: Path, at: int, is_sure: bool) -> Bound | None:
        """The place below what sets something, if that comes before what uses it.

        If ``is_sure``, that only counts if it is set for sure, and if nothing is called before that could use it.
        """
        found = None
        said, is_a_part = path[-1], len(path) > 1
        for place, node in enumerate(self.old[at:], at + 1):
            effects = self.effects(node)
            is_given = not effects.gives.isdisjoint(path)
            if not (found and is_given):
                if said in effects.needs or (is_sure and is_a_part and effects.calls and not is_given):
                    break
            if is_given and (found or not is_sure or not effects.always_gives.isdisjoint(path)):
                found = Bound(place, node)
        return found

    # MARK: - Imports

    def _place_for_import(self, step: Step) -> int | None:
        """The place for a new import, None if it is a part of another one now.

        It goes below the imports at the start of the block, unless the patch has other code above it.
        """
        [new] = step.new
        low, high = self._window(step)
        is_first = getattr(new, "module", None) == "__future__"
        if is_first:
            low, at = Bound(0), after_docstring(self.old)
        else:
            at = max(self._natural(step)[0] if step.is_late else after_imports(self.old), low.at)
        packages = _packages(new)
        if not any(packages & _packages(old) for old in self.old[:at]):  # there can be code that has to run before it
            at = next((place for place, old in enumerate(self.old, 1) if packages & _packages(old)), at)
        if low.at > high.at:
            raise self._conflict(step, low, high)
        at = min(at, high.at)
        like = imports_like(step.mine, self.old)
        above = [other.at for other in self.new if other.at is not None and self._is_above(other, step)]
        for place, old in reversed([*enumerate(self.old, 1)]):
            is_near = is_first or (place == at or old in like if step.is_late else place <= at)
            if is_near and low.at <= place <= high.at and place not in above and _can_be_joined(old, new):
                old.names += new.names
                self.steps.changed(old)
                return None
        return at

    # MARK: - Checks

    def _check_it_runs(self, step: Step) -> None:
        """Raise an error if new code is going below something that always leaves."""
        above = self.steps.block[-1] if self.steps.block else None
        if above is None or not self.effects(above).leaves:
            return
        if isinstance(above, ast.With | ast.AsyncWith) and above is not self.old[-1]:  # there is code below it already
            return
        header = self.steps.header
        raise self._error(step, f"`{header(step.mine)}` would never run below `{header(above)}`")

    def _check_needs(self) -> None:
        """Raise an error if something new or changed doesn't have what it needs above it, or some old code any more."""
        steps, block, where = self.steps, self.steps.block, self.steps.original.where
        given: set[str] = set()
        for at, node in enumerate(block):
            missing = self.effects(node).lacks - given - steps.known - steps.missing.get(node, set())
            for name in sorted(missing - vars(builtins).keys()) if "*" not in given else ():
                had_it = name in steps.had.get(node, ())
                there = [other for other in block[at + (not had_it) :] if name in self.effects(other).gives]
                if not there or not name.isidentifier():  # it can be from somewhere else
                    continue
                if had_it:
                    message = f"{where(node)} needs `{name}`, and nothing above it sets that any more"
                    raise PatchError(message, line=self._line_that_took(name, node))
                message = f"`{steps.header(node)}` needs {where(there[0])}, so it can't be above that"
                raise PatchError(message, line=self._line_in_patch(node))
            given |= self.effects(node).gives

    def _conflict(self, step: Step, low: Bound, high: Bound) -> PatchError:
        """The error for new code that has to be below one thing and above another one, which isn't possible."""
        where = self.steps.original.where
        said, below = f"`{self.steps.header(step.mine)}`", where(low.node)
        if low.node is high.node:
            return self._error(step, f"{said} needs {below}, so it can't be above that")
        return self._error(step, f"{said} can't be above {where(high.node)}, because it has to be below {below}")

    def _line_in_patch(self, node: Any) -> int | None:
        """The line of the patch that something in the block is from, or that has changed it."""
        for step in reversed(self.steps.all):
            if node in step.new or (step.kind not in (NEW, REST) and node in self.old):
                at = -1 if node in step.new else self.old.index(node)
                if at < 0 or self.steps.above_step(step) <= at < self.steps.below_step(step):
                    return step.mine.lineno
        return None

    def _line_that_took(self, name: str, node: Any) -> int | None:
        """The line of the patch that has taken away what gave a name its value above some old code."""
        steps, at = self.steps, self.old.index(node)
        edits = [step for step in steps.all if step.kind == EDIT or step.is_changed]
        edits = [step for step in edits if steps.above_step(step) <= at]
        gone = [steps.above(old) for old in steps.gone if name in Effects(old).gives]
        sure = [step for step in edits if any(steps.above_step(step) <= at <= steps.below_step(step) for at in gone)]
        return next((step.mine.lineno for step in reversed(sure or edits)), None)

    def _error(self, step: Step, message: str) -> PatchError:
        return PatchError(message, line=step.mine.lineno)


def after_imports(block: list[Any]) -> int:
    """Where the code of a block starts, below its docstring and imports."""
    end = after_docstring(block)
    for at, node in enumerate(block[end:], end):
        if isinstance(node, (ast.Import, ast.ImportFrom, *SCOPES)):
            end = at + 1
        elif not any(re.fullmatch(r"__\w+__", name) for name in set_by(node)):  # like the `__all__` above them
            break
    return end


def _can_be_joined(old: Any, new: Any) -> bool:
    """Whether an import can get the names of another one too."""
    is_from = isinstance(old, ast.ImportFrom) and import_source(old) == import_source(new)
    return is_from and "*" not in (old.names[0].name, new.names[0].name)


def _packages(node: Any) -> set[str]:
    """The packages that an import runs, or the module if it is next to the file. A ``cimport`` runs nothing."""
    if isinstance(node, ast.ImportFrom):
        names = ["." * node.level + (node.module or "") if node.level else str(node.module).split(".")[0]]
    else:
        names = [alias.name.split(".")[0] for alias in node.names] if isinstance(node, ast.Import) else []
    return {*names} - {CIMPORT}
