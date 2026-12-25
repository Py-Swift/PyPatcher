"""Finds what the statements of a patch are about in a block of the original."""

from __future__ import annotations

import ast
from collections.abc import Iterator
from itertools import product
from typing import Any, NamedTuple

from ._effects import uses_itself
from ._errors import PatchError, in_lines
from ._match import fits, in_order
from ._patchfile import PatchFile
from ._statements import (
    SCOPES,
    TRY,
    WITH_BLOCKS,
    branches,
    imports_like,
    inner_statements,
    is_same_arm,
    key_of,
    levels,
    runs,
    set_by,
    targets,
    with_value,
)
from ._steps import Steps
from ._tree import DEFINITIONS, blocks, hole, only_header


class Likeness(NamedTuple):
    """How much a statement of the patch is like one of the block."""

    is_there: int  #: 2 if it says the same or has some of the same code in it, 1 if it has code about the same names
    more: int = 0  #: what else they have in common, from 0 to 3


class Lookup:
    """What the statements of a patch are about in a block.

    Most of them have just one like them there, wherever that is. If there are more, in
    the block or in the patch, the order of the code tells which one it is.
    """

    def __init__(self, steps: Steps, patch: PatchFile, name: str):
        self.steps = steps
        self.patch = patch
        self.name = name  #: what error messages call the block
        self._is_lined_up = False
        self._places: dict[Any, int] = {}  #: the statements of the block that are there to be found, in their order
        self._rows: dict[Any, dict[Any, Likeness]] = {}  #: for those of the patch: what is like them
        self._options: dict[Any, list[Any]] = {}  #: what it can be, if the order is the same
        self._ends: dict[Any, list[Any]] = {}  #: the same for those above or below a `...`
        self._done: dict[Any, Any] = {}  #: what is found already

    def reset(self) -> None:
        """The block isn't what it was, so everything has to be found again."""
        self._is_lined_up = False

    def matched(self, node: Any, old: Any) -> None:
        """A statement of the patch is about this one."""
        self._done[node] = old

    # MARK: - Finding

    def originals_of(self, node: Any) -> list[Any]:
        """The statement in the block that one in the patch is about, nothing if it's new.

        If the patch only says that it is there, it can be more than one: then just its place isn't clear.
        """
        self._line_up()
        if node in self._ends:
            return self._ends[node]
        there = self._rows[node]
        rivals = [other for other, row in self._rows.items() if other is not node and row.keys() & there.keys()]
        self._check_is_one_if(node, [*there], rivals)
        options = self._free_options(node, there)
        self._check_is_one_line(node, there)
        if len(options) > 1 and len(beside := [old for old in options if self._is_beside(node, old)]) == 1:
            options = beside
        if all(self._is_there(node, old) for old in options):
            return options
        if len(options) > 1 or not (len(rivals) + 1 >= len(there) or self._is_the_one(node, options[0])):
            raise self.more_than_once(node, list(there))
        if any(blocks(node)) and any(others == options for mine, others in self._options.items() if mine is not node):
            raise PatchError(
                f"the patch has more than one `{self._header(node)}`, and it isn't clear which one is about "
                f"{in_lines([options[0].lineno])}. Write some of the code in there too, or a `...` for it"
            )
        if targets(node) and uses_itself(node) and not self._is_the_same_step(node, options[0]):
            raise self._in_place_or_below(options[0])
        return options

    def _free_options(self, node: Any, there: dict[Any, Likeness]) -> list[Any]:
        """What one of the patch can be about, without what others are about.

        If none of that is in the same order as in the patch, it's the first one, which leads to an error.
        """
        taken = {old for mine, old in self._done.items() if mine is not node}
        every = self._options.get(node, [])
        if options := [old for old in every if old not in taken]:
            places = [self._places[old] for old in every]
            if len(options) < len(every) <= places[-1] - places[0]:  # it could be the new one just as well, but where?
                raise self.more_than_once(node, list(there))
            return options if any(self._is_in_order(node, old) for old in options) else options[:1]
        taken.update(old for mine, others in self._options.items() if mine is not node for old in others)
        free = [old for old in there if old not in taken]
        options = [old for old in free if self._is_in_order(node, old)]
        return options or (free[:1] if len(free) == len(there) else [])  # if the patch has others of them, it's new

    def _line_up(self) -> None:
        """Find what each statement of the patch can be about, if they have the same order as the block."""
        if self._is_lined_up:
            return
        steps = self.steps
        nodes = [old for old in steps.block if runs(old) and not steps.original.is_added(old)]
        self._places = {old: at for at, old in enumerate(nodes)}
        self._done = {mine: its for mine, its in steps.pairs if its in self._places}
        done = {*self._done.values()}
        free = [old for old in nodes if old not in done]
        self._rows = {
            node: {self._done[node]: Likeness(2)} if node in self._done else self._like(node, free)
            for node in steps.patch
            if self.patch.runs(node)
        }
        self._ends = self._find_ends(free)
        for node, found in self._ends.items():
            self._rows[node] = {old: Likeness(2) for old in found}
        rows = {node: row for node, row in self._rows.items() if row}
        found = in_order(
            [{self._places[old]: likeness for old, likeness in row.items()} for row in rows.values()],
            [self._is_about_original(node) for node in rows],
        )
        self._options = {node: [nodes[at] for at in sorted(places)] for node, places in zip(rows, found)}
        self._is_lined_up = True

    # MARK: What is like it

    def _like(self, node: Any, nodes: list[Any]) -> dict[Any, Likeness]:
        """The statements that one of the patch can be about."""
        if targets(node):
            return self._assignments_like(node, nodes)
        if isinstance(node, ast.If) or (isinstance(node, TRY) and self._is_about_original(node)):
            return self._branches_like(node, nodes)
        if isinstance(node, ast.Return):  # there can be more than one if some of the code never runs
            every = [old for old in nodes if isinstance(old, ast.Return)]
            found = [old for old in every if fits(node, old) is not None] or every[-1:]
        else:
            has_header = isinstance(node, WITH_BLOCKS) and not isinstance(node, TRY)
            pattern = only_header(node) if has_header else node
            found = [old for old in nodes if fits(pattern, old) is not None]
        return {old: Likeness(self._how_much_is_there(node, old)) for old in found}

    def _assignments_like(self, node: Any, nodes: list[Any]) -> dict[Any, Likeness]:
        names = set_by(node)
        every = [old for old in nodes if names & set_by(old)]
        declared = [old for old in every if isinstance(old, ast.AnnAssign)]
        found = [old for old in every if old.value]
        if isinstance(node, ast.AnnAssign):
            is_single = len(found) == 1 and not self.steps.in_function
            found = declared or (found if node.value or is_single else [])
        elif hole(node.value):
            found = found or every
        elif uses_itself(node):  # that is one more step after an `x = load()`
            found = [old for old in found if uses_itself(old)]
        elif isinstance(self.steps.scope, ast.ClassDef):
            found = found or declared
        found = [old for old in found if _has_same_targets(node, old)] or found
        return {old: Likeness(2 * self._is_there(node, old), int(_is_alike(node.value, old.value))) for old in found}

    def _branches_like(self, node: Any, nodes: list[Any]) -> dict[Any, Likeness]:
        """The same for an ``if``, or a ``try``, which has no header, just those of its blocks."""
        arms = {old: self._arms_in(node, old) for old in nodes if type(old) is type(node)}
        if isinstance(node, ast.If) or any(arms.values()):
            arms = {old: found for old, found in arms.items() if found}
        every = {arm for found in arms.values() for arm in found}
        if any(len(found) == len(every) for found in arms.values()):  # all that is there is in one of them
            marks = {arm for arm in every if self._is_about_original(arm)}
            arms = {old: found for old, found in arms.items() if marks.issubset(found)}
        return {old: Likeness(self._how_much_is_there(node, old), min(len(found), 3)) for old, found in arms.items()}

    def _is_there(self, node: Any, old: Any) -> bool:
        """Whether a statement of the patch only says that one of the block is there."""
        is_a_mark = targets(node) and not isinstance(node, ast.AnnAssign) and hole(node.value)
        return bool(is_a_mark or _has_only_holes(node)) or fits(node, old) is not None

    def _how_much_is_there(self, node: Any, old: Any) -> int:
        """How much two statements with the same header have in common, see ``Likeness``."""
        if self._is_there(node, old):
            return 2
        most = 0
        for mine, its in _same_blocks(node, old):
            for one, other in product((*mine, *inner_statements(mine)), (*its, *inner_statements(its))):
                if self.patch.runs(one) and fits(one, other) is not None:
                    return 2
                if set_by(one) & set_by(other) or self._has_same_name(one, other):
                    most = 1
        return most

    def _arms_in(self, node: Any, old: Any) -> list[Any]:
        """The blocks of an ``if`` or ``try`` in the patch that another one has too."""
        if isinstance(node, ast.If):
            arms, _ = levels(old)[-1]
            return [arm for arm in branches(node)[0] if any(is_same_arm(arm, other) for other in arms)]
        found = [arm for arm in node.handlers if any(is_same_arm(arm, other) for other in old.handlers)]
        if node.finalbody and old.finalbody:  # a line stands for that block, the one with a `...` if there is one
            found.append(max(node.finalbody, key=self._is_about_original))
        return found

    def _check_is_one_if(self, node: Any, there: list[Any], rivals: list[Any]) -> None:
        """Raise an error if the patch has the branches of an ``if`` in more than one."""
        if not isinstance(node, ast.If) or len(there) != 1:
            return
        [old] = there
        [mine, *_] = self._arms_in(node, old)
        for other in rivals:
            [first, *more] = self._arms_in(other, old)
            if len(self._rows[other]) == 1 and not any(is_same_arm(mine, branch) for branch in [first, *more]):
                raise PatchError(
                    f"`{self._header(mine)}` and `{self._header(first)}` are branches of one `if`, in "
                    f"{in_lines([old.lineno])}. Write them like that in the patch too, with an `elif`. For one more "
                    "`if`, use insert_after()"
                )

    # MARK: Which one it is

    def _is_the_one(self, node: Any, old: Any) -> bool:
        """Whether it's clear that a statement is about this one, and not about another one like it.

        That is so if it is more like it than the others, or if the patch has the line right above or below it too.
        """
        row = self._rows[node]
        most = [max(numbers) for numbers in zip(*row.values())]
        if (*row[old],) == (*most,) and [*row.values()].count(row[old]) == 1:
            return True
        nodes = list(self._options)
        at = nodes.index(node) if node in self._options else len(nodes) + 1
        for step in (-1, 1):
            beside = self._options[nodes[at + step]] if 0 <= at + step < len(nodes) else []
            if [self._places[other] for other in beside] == [self._places[old] + step]:
                return True
        return self._is_beside(node, old)

    def _is_the_same_step(self, node: Any, old: Any) -> bool:
        """Whether an ``x = clean(x)`` is a new version of the one that is there, and not one more.

        It is if it's made the same way. If the file has more steps like that, like one ``x = x.replace(…)`` after the
        other, the patch also needs to have what is right above and below it.
        """
        steps = [other for other in self._places if _has_same_targets(node, other) and uses_itself(other)]
        alike = [other for other in steps if _is_alike(node.value, other.value)]
        nodes = list(self._options)
        at, place = nodes.index(node), self._places[old]
        beside = [
            [self._places[other] for other in self._options[nodes[at + step]]] == [place + step]
            if 0 <= at + step < len(nodes)
            else not 0 <= place + step < len(self._places)
            for step in (-1, 1)
        ]
        return old in alike and (len(alike) == 1 or all(beside))

    def _is_beside(self, node: Any, old: Any) -> bool:
        """Whether the function, class or import that is next to it in the patch is there too."""
        patch, block = self.steps.patch, self.steps.block
        at, place = patch.index(node), block.index(old)
        pairs = [(patch[at + step], block[place + step]) for step in (-1, 1)
                 if 0 <= at + step < len(patch) and 0 <= place + step < len(block)]  # fmt: skip
        return any(self._has_same_name(mine, its) for mine, its in pairs)

    def _has_same_name(self, mine: Any, its: Any) -> bool:
        """Whether two statements are the same function, class, import or ``global``."""
        if isinstance(mine, DEFINITIONS) and isinstance(its, DEFINITIONS):
            return self.patch.key_of(mine) == key_of(its)
        if isinstance(mine, SCOPES):
            return type(mine) is type(its) and not {*mine.names}.isdisjoint(its.names)
        return isinstance(mine, ast.Import | ast.ImportFrom) and its in imports_like(mine, [its])

    def _is_in_order(self, node: Any, old: Any) -> bool:
        """Whether one of the block is where the patch has it, as far as the order matters."""
        is_above = True
        for mine, others in self._options.items():
            if mine is node:
                is_above = False
            elif others and not any(
                (self._places[other] < self._places[old]) == is_above
                or not self.steps.order_matters(with_value(mine, other), with_value(node, old))
                for other in others
            ):
                return False
        return True

    def _find_ends(self, free: list[Any]) -> dict[Any, list[Any]]:
        """What the statements above and below a ``...`` are about.

        The ``...`` is all of the code, so that is only what is at the start or the end of it. Those with a ``...``
        or an edit in them are about code that is there, wherever that is.
        """
        dots = [at for at, node in enumerate(self.steps.patch) if hole(node)]
        ends: dict[Any, list[Any]] = {}
        if not dots:
            return ends
        taken: set[Any] = set()
        above, below = self.steps.patch[: dots[0]], self.steps.patch[dots[-1] + 1 :]
        for patch, block in ((above, free), (below[::-1], free[::-1])):
            for node in patch:
                if node in self._done or node not in self._rows:
                    continue
                if self._is_about_original(node):
                    taken.update(self._rows[node] if len(self._rows[node]) == 1 else ())
                    continue
                ends[node] = []
                for old in block:
                    if old in taken:
                        continue
                    if old in self._rows[node] and (self._rows[node][old].is_there or not _is_a_step(node, old)):
                        ends[node] = [old]
                        taken.add(old)
                        break
                    if self.steps.order_matters(node, old):
                        break
        for node, found in ends.items():
            middle = [old for old, likeness in self._rows[node].items() if likeness.is_there or any(blocks(node))]
            if middle and not found:
                raise PatchError(
                    f"`{self._header(node)}` is in {in_lines([old.lineno for old in middle])}, and `...` is all of the "
                    "code that is there. If it is about that one, write a `...` in it too. For one more, use "
                    "insert_line()",
                    self.patch.name,
                    node.lineno,
                )
        return ends

    # MARK: - New code

    def _is_about_original(self, node: Any) -> bool:
        return self.patch.is_about_original(node, self.steps.in_function)

    def check_is_new(self, node: Any, said: str = "") -> None:
        """Raise an error for what can't be new, or if it isn't clear that it is."""
        if self._is_about_original(node):
            message = f"there is no `{said or self._header(node)}` in {self.name}"
            inner = [old for old in inner_statements(self.steps.block) if runs(old) and getattr(old, "lineno", 0)]
            if there := [] if said else [old.lineno for old in self._like(node, inner)]:
                message += f", only inside other blocks, in {in_lines(there)}. Write the block around it too"
            elif reason := next(filter(None, map(self._needs_original, inner_statements([node]))), ""):
                message += f", and {reason}"
            raise PatchError(message)
        if targets(node) and uses_itself(node):
            self._check_is_next_step(node, set_by(node))

    def _needs_original(self, node: Any) -> str:
        """What a statement in a new block has that is only for code of the file, nothing if there is no such thing."""
        what, advice = "", ""
        if name := self.patch.edit_of(node):
            what = f"`{self._header(node)}`"
            advice = f". If this isn't the {name}() of py_patcher, write `import py_patcher as p` in the patch"
        elif hole(node):
            what = "the `...`"
        elif isinstance(node, DEFINITIONS):
            markers = [marker for marker in node.decorator_list if self.patch.marker(marker) not in (None, "add")]
            what = "".join(f"`@{self._header(marker)}`" for marker in markers[:1])
        return f"{what} in line {node.lineno} of the patch is for code that is there{advice}" if what else ""

    def _check_is_one_line(self, node: Any, there: dict[Any, Likeness]) -> None:
        """Raise an error for an ``a = b = 1`` if the block sets them in different lines."""
        others = {old for mine, found in self._options.items() if mine is not node for old in found}
        parts = {old: set_by(node) & set_by(old) for old, likeness in there.items() if old not in others}
        both = set().union(*parts.values())
        if len(both) > 1 and set_by(node) not in parts.values():
            raise PatchError(
                f"{in_lines([old.lineno for old in parts])} of the file set `{', '.join(sorted(both))}` one by one. "
                "Write it like that in the patch too, or use replace()"
            )

    def _check_is_next_step(self, node: Any, names: set[str]) -> None:
        """Raise an error if ``x = clean(x)`` could be there in place of an ``x = load()``, and not below it.

        That can be if there is one between what the patch has above and below, and if ``x`` has a value above it.
        """
        self._line_up()
        patch = self.steps.patch
        at = patch.index(node)
        if any(map(hole, patch)):
            return
        above = [self._places[old] for mine in patch[:at] if (old := self._done.get(mine)) in self._places]
        below = [self._places[old] for mine in patch[at + 1 :] for old in self._options.get(mine, ())]
        free = range(max(above, default=-1) + 1, min(below, default=len(self._places)))
        for old, place in self._places.items():
            if place not in free or not (names & set_by(old) and old.value):
                continue
            block = self.steps.block[: self.steps.block.index(old)]
            given = self.steps.known.union(*(self.steps.effects(other).sets for other in block))
            if any(name in given or not name.isidentifier() for name in names):
                raise self._in_place_or_below(old)

    # MARK: - Error messages

    def _header(self, node: Any) -> str:
        return self.steps.original.language.header(node)

    def _in_place_or_below(self, old: ast.stmt) -> PatchError:
        return PatchError(
            f"it isn't clear if this goes in the place of {in_lines([old.lineno])}, or below it. "
            "Use replace(), or write that line above it in the patch too"
        )

    def more_than_once(self, node: Any, there: list[Any]) -> PatchError:
        """The error for a statement that can be about more than one."""
        where = in_lines([old.lineno for old in there])
        if isinstance(node, ast.If):
            found = [self._arms_in(node, old) for old in there]
            if not set.intersection(*map(set, found)):
                message = f"the branches of this `if` are in different ones in {self.name}, in {where}. "
                return PatchError(message + "Write them like that in the patch too", self.patch.name, node.lineno)
        if names := targets(node):
            said = f"`{', '.join(map(self.steps.original.language.unparse, names))}` is set"
        else:
            said = f"`{self._header(node)}` is there"
        beside = "the line right above or below it" + ", or some of the code in it," * any(blocks(node))
        return PatchError(
            f"{said} more than once in {self.name}, in {where}. Write {beside} in the patch too, or use replace() or "
            "insert_after()",
            self.patch.name,
            node.lineno,
        )


def _has_only_holes(node: Any) -> bool:
    """Whether all blocks of a statement just have a ``...`` in them."""
    code = [inner for block in blocks(node) for inner in block]
    return bool(code) and all(hole(inner) or _has_only_holes(inner) for inner in code)


def _has_same_targets(node: Any, old: Any) -> bool:
    return list(map(ast.dump, targets(node))) == list(map(ast.dump, targets(old)))


def _is_a_step(node: Any, old: Any) -> bool:
    """Whether one of two assignments is an ``x = clean(x)``, or if they set something else."""
    return bool(targets(node)) and (uses_itself(node) or uses_itself(old) or not _has_same_targets(node, old))


def _is_alike(mine: Any, its: Any) -> bool:
    """Whether two values are made the same way, like by the same function: then one is a new version of the other."""
    if type(mine) is not type(its):
        return False
    match mine:
        case ast.Name():
            return mine.id == its.id
        case ast.Attribute():
            return mine.attr == its.attr and _is_alike(mine.value, its.value)
        case ast.Call():
            return _is_alike(mine.func, its.func)
        case ast.Subscript():
            return _is_alike(mine.value, its.value)
    return isinstance(mine, ast.BinOp | ast.BoolOp) and type(mine.op) is type(its.op)


def _same_blocks(node: Any, old: Any) -> Iterator[tuple[list[Any], list[Any]]]:
    """The blocks of two statements that are for the same thing."""
    if isinstance(node, ast.If):
        (arms, orelse), (others, _) = branches(node), levels(old)[-1]
        yield orelse, branches(old)[1]
    else:
        arms, others = ([*getattr(one, "handlers", ()), *getattr(one, "cases", ())] for one in (node, old))
        for field in ("body", "orelse", "finalbody"):
            yield getattr(node, field, []), getattr(old, field, [])
    yield from ((arm.body, other.body) for arm in arms for other in others if is_same_arm(arm, other))
