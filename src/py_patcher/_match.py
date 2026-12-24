"""Finds code in a tree by what it says, and puts other code in its place.

``...`` in the code to find stands for anything: an expression, or any number of
arguments, items or statements. If there is more than one in a row, that is one
thing each. ``...`` in the new code puts that back.
"""

from __future__ import annotations

import ast
import copy
from collections.abc import Collection
from dataclasses import dataclass
from typing import Any, NamedTuple

from ._errors import PatchError, in_lines
from ._tree import BLOCKS, CYTHON, WILD, hole, is_in_brackets, line_of, next_branch

#: What each ``...`` of a pattern stands for, and the operator if these are values of an ``and`` or ``or``.
Holes = tuple[tuple[ast.Constant, list[Any], ast.boolop | None], ...]

#: Fields that say nothing about what the code does.
_IGNORED = {"ctx", "kind", "simple", "type_comment"}
#: Lists of things with commas between them.
COMMAS = ("elts", "args", "bases")
#: Lists that can get longer and shorter. In others, like the operators of `a < b < c`, items belong together.
_OPEN_LISTS = {*BLOCKS, *COMMAS, "keywords", "decorator_list", "entries", "ifs"}
#: The lists where the kinds of code can be that aren't in a block. An expression can be in other places too.
_LISTS = {
    "expression": COMMAS,
    "items": COMMAS,
    "arguments": ("keywords",),
    "entries": ("entries",),
    "decorators": ("decorator_list",),
}


class Entry(ast.AST):
    """``key: value`` in a dict, which ``ast`` has no node for."""

    _fields = ("key", "value")

    def __init__(self, key: ast.expr | None = None, value: ast.expr | None = None):
        self.key = key
        self.value = value


# MARK: - Comparing


def fits(pattern: Any, node: Any, holes: Holes = (), most: bool = False) -> Holes | None:
    """What the ``...`` of a pattern stand for in a node, None if the node says something else.

    If there is more than one way, each ``...`` stands for as little as it can, or for as much as it can (``most``).
    """
    if (here := hole(pattern)) and isinstance(node, ast.AST):
        return (*holes, (here, [node], None))
    if type(pattern) is not type(node):
        return None
    if isinstance(pattern, list):
        return _fits_all(pattern, node, holes, most)
    if not isinstance(pattern, ast.AST):
        return holes if pattern == node else None
    if isinstance(pattern, ast.If) and next_branch(node) and not next_branch(pattern):
        if len(pattern.orelse) != 1 or not hole(pattern.orelse[0]):
            return None  # an `else` isn't an `elif`, just `else: ...` can be all other branches
    found: Holes | None = holes
    for field in pattern._fields:
        if field in _IGNORED or (field == "keywords" and isinstance(pattern, ast.Call | ast.ClassDef)):
            continue
        mine, its = getattr(pattern, field, None), getattr(node, field, None)
        if field in ("args", "bases") and isinstance(pattern, ast.Call | ast.ClassDef):
            found = _fits_arguments(mine or [], pattern.keywords, [*(its or []), *node.keywords], found, most)
        elif isinstance(pattern, ast.BoolOp) and field == "values":
            found = _fits_all(pattern.values, node.values, found, most, pattern.op)
        elif isinstance(mine, list) and isinstance(its, list) and field not in _OPEN_LISTS:
            found = _fits_each(mine, its, found, most)
        else:
            found = fits(mine, its, found, most)
        if found is None:
            return None
    return found


def _fits_all(
    patterns: list[Any], nodes: list[Any], holes: Holes, most: bool = False, operator: ast.boolop | None = None
) -> Holes | None:
    """The same for a list. A ``...`` stands for any number of items, but for one if there is another next to it."""
    first, *others = _split(patterns)
    if not others:
        return _fits_each(patterns, nodes, holes, most)
    *middle, last = others
    low, high = len(first.items), len(nodes) - len(last.items)
    if low > high:
        return None
    places = [0, high]
    found = _fits_each([*first.items, *last.items], nodes[:low] + nodes[high:], holes, most)
    for part in reversed(middle) if most else middle:  # taking the first place for each leaves the most for the others
        size = len(part.items)
        tries = range(low, high - size + 1)
        place = _first_place(part.items, nodes, tries[::-1] if most else tries)
        if place is None or found is None:
            return None
        found = _fits_each(part.items, nodes[place : place + size], found, most)
        low, high = (low, place) if most else (place + size, high)
        places.append(place)
    if found is None:
        return None
    ends = [place + len(part.items) for place, part in zip(sorted(places), (first, *middle))]
    for part, start, end in zip(others, ends, sorted(places)[1:]):
        found = (*found, (part.hole, nodes[start:end], operator))
    return found


def _fits_each(patterns: list[Any], nodes: list[Any], holes: Holes, most: bool = False) -> Holes | None:
    """The same for a list where each ``...`` is one item, like one whose items belong to those of another list."""
    if len(patterns) != len(nodes):
        return None
    for pattern, node in zip(patterns, nodes):
        if (found := fits(pattern, node, holes, most)) is None:
            return None
        holes = found
    return holes


def _fits_arguments(
    patterns: list[Any], keywords: list[ast.keyword], nodes: list[Any], holes: Holes, most: bool
) -> Holes | None:
    """The same for arguments. The order of ``name=value`` doesn't matter, and a ``...`` stands for them too."""
    rest = in_file_order(nodes)
    for wanted in keywords:
        given = next((item for item in rest if fits(wanted, item) is not None), None)
        if given is None:
            return None
        rest.remove(given)
        holes = fits(wanted, given, holes, most) or ()
    if any(isinstance(node, ast.keyword) and str(node.arg).startswith(CYTHON) for node in rest):
        return None  # a `class A(...)` isn't a `cdef class A(B)`
    found = _fits_all(patterns, rest, holes, most)
    return found if found is not None else _fits_all(patterns, [node for node in nodes if node in rest], holes, most)


def in_file_order(arguments: list[Any]) -> list[Any]:
    """The arguments of a call as they are in the file. In the tree, an ``*a`` is above every ``name=value``."""
    has_both = {ast.Starred, ast.keyword} <= {*map(type, arguments)}
    if not has_both or not all(argument.lineno for argument in arguments):  # some are new
        return list(arguments)
    return sorted(arguments, key=lambda argument: (argument.lineno, argument.col_offset))


class _Part(NamedTuple):
    """The items of a pattern up to the next ``...`` that can be any number of items, and the one in front of them."""

    hole: Any
    items: list[Any]


def _split(patterns: list[Any]) -> list[_Part]:
    """A pattern for a list as its parts. The first one has no ``...``, and can have no items."""
    parts = [_Part(None, [])]
    for at, pattern in enumerate(patterns):
        here = hole(pattern)
        if here and not any(map(hole, (*patterns[at - 1 : at], *patterns[at + 1 : at + 2]))):
            parts.append(_Part(here, []))
        else:
            parts[-1].items.append(pattern)
    return parts


def _first_place(patterns: list[Any], nodes: list[Any], places: range) -> int | None:
    """The first of some places in a list where all items of a pattern fit."""
    size = len(patterns)
    return next((at for at in places if _fits_each(patterns, nodes[at : at + size], ()) is not None), None)


# MARK: - Lining up


def in_order(rows: list[dict[int, Any]], marks: list[bool]) -> list[set[int]]:
    """Which place each row can have, if the places go up from row to row like in a ``diff``.

    A row has the places it fits, how exactly it fits them, from 0 to 2, and how much it is like
    what is there, from 0 to 3. The ``marks`` have to be there, so the best way is the one with the
    most of them, then with the most rows that get a place, then with the most that fit exactly,
    then with the most that are next to each other, and then with the most likeness. If the
    most exact ones aren't in that, it isn't clear what is best, and the places of both ways
    are returned.
    """
    found: list[set[int]] = [set() for _ in rows]
    more = 3 * len(rows) + 1  # than what counts less can add up to
    for pair, exact in (more**3, more**2), (more**2, more**3):
        worth = [
            {place: more**4 * is_mark + pair + exact * fits + like for place, (fits, like) in row.items()}
            for row, is_mark in zip(rows, marks)
        ]
        above = _best_sums(worth, more)
        below = _best_sums([{-place: value for place, value in row.items()} for row in reversed(worth)], more)[::-1]
        sums = [{at: up[at] + down[-at] - row[at] for at in row} for row, up, down in zip(worth, above, below)]
        best = max((total for row in sums for total in row.values()), default=0)
        for places, row in zip(found, sums):
            places |= {place for place, total in row.items() if total == best}
    return found


def _best_sums(rows: list[dict[int, int]], beside: int) -> list[dict[int, int]]:
    """What the rows up to each one can be worth together, for every place that it can have.

    ``beside`` is what it is worth if two rows are next to each other.
    """
    sums: list[dict[int, int]] = []
    places = sorted({place for row in rows for place in row})
    best = dict.fromkeys(places, 0)  # the best sum that ends in a place
    for row in rows:
        before = sums[-1] if sums else {}
        ending = {}
        highest = 0
        for place in places:
            if place in row:
                ending[place] = row[place] + max(highest, before.get(place - 1, -beside) + beside)
            highest = max(highest, best[place])
        best |= {place: max(total, best[place]) for place, total in ending.items()}
        sums.append(ending)
    return sums


# MARK: - Finding


@dataclass
class Spot:
    """A place where a pattern fits: items next to each other in a list, or the node in a field."""

    kind: str  #: the kind of code that the pattern is
    parent: ast.AST
    field: str
    start: int
    end: int | None  #: None for a field with one node
    pattern: list[Any]
    is_clear: bool = True  #: whether it can't start or end in another place too, because of a ``...``

    @property
    def nodes(self) -> list[Any]:
        if self.end is None:
            return [getattr(self.parent, self.field)]
        return _items(self.parent, self.field)[self.start : self.end]

    @property
    def line(self) -> int:
        return line_of(self.nodes[0])

    @property
    def is_open(self) -> bool:
        """Whether there can be something next to it, or nothing in its place."""
        return self.end is not None and (self.field in _OPEN_LISTS or isinstance(self.parent, ast.BoolOp))

    def filled(self, new: list[Any], made: set[ast.AST], moves: bool = False) -> list[Any]:
        """A copy of new code as it is when it's here, with what ``...`` stands for.

        Its nodes are added to those that are ``made``. What ``...`` stands for is new code too, if it isn't just
        there because it ``moves`` with the rest.
        """
        columns = [getattr(nodes[0], "col_offset", 0) if nodes else 0 for nodes in (self.nodes, new)]
        operator = self.parent.op if isinstance(self.parent, ast.BoolOp) and self.field == "values" else None
        ways = [way for most in (False, True)
                if (way := _fits_all(self.pattern, self.nodes, (), most, operator)) is not None]  # fmt: skip
        if not ways:
            raise PatchError(f"the code in {in_lines([self.line])} has another place with the old code in it, and that "
                             "has changed it. Use one replace() for all of it")  # fmt: skip
        shift = columns[0] - columns[1]
        fills = [_partners(new, self.pattern, way) for way in ways]
        if len({str([list(map(id, code)) for _, code, _ in way]) for way in ways}) > 1:
            results = [list(map(ast.dump, _filled(new, fill, shift, set(), False))) for fill in fills]
            if results[0] != results[1]:
                raise self.unclear()
        tuples = [code for here, code, _ in ways[0] if is_in_brackets(here) and code and isinstance(code[0], ast.Tuple)]
        lists = [getattr(part, field, None) for node in new for part in ast.walk(node) for field in COMMAS]
        items = [fills[0].get(id(here)) for items in lists if isinstance(items, list)
                 for item in items if (here := hole(item)) and not is_in_brackets(here)]  # fmt: skip
        if any(code is item for code in tuples for item in items):
            raise PatchError(f"`(...)` in the old code is all of the tuple in {in_lines([self.line])}. Write `(...,)` "
                             "for just what is in it")  # fmt: skip
        return _filled(new, fills[0], shift, made, moves)

    def unclear(self) -> PatchError:
        """The error for old code with a ``...`` that can stand for more than one thing."""
        return PatchError(
            f"the old code fits {in_lines([self.line])} in more than one way. Write more of it in place of a `...`"
        )

    def replace(self, new: list[Any]) -> None:
        if self.kind in ("expression", "items") and self.field not in COMMAS:
            new = [_one(new)]
        first = self.nodes[0]
        if new and hasattr(new[0], "lineno") and hasattr(first, "lineno") and not new[0].lineno:
            new[0].lineno, new[0].end_lineno = first.lineno, first.end_lineno  # so that its line can be found again
        self.put(new)

    def put(self, new: list[Any]) -> None:
        """The same, but the lines of the new code are right already, and there can be nothing."""
        self._put(self.start, self.end, new)

    def insert(self, new: list[Any], after: bool) -> None:
        at = self.end if after else self.start
        self._put(at, at, new)

    def _put(self, start: int | None, end: int | None, new: list[Any]) -> None:
        if self.end is None:
            setattr(self.parent, self.field, new[0])
        elif self.field == "entries" and isinstance(self.parent, ast.Dict):
            self.parent.keys[start:end] = [entry.key for entry in new]
            self.parent.values[start:end] = [entry.value for entry in new]
        else:
            getattr(self.parent, self.field)[start:end] = [part for node in new for part in _values(node, self.parent)]
            _tidy(self.parent)


def _items(node: ast.AST, field: str) -> Any:
    if field == "entries" and isinstance(node, ast.Dict):
        return [Entry(key, value) for key, value in zip(node.keys, node.values)]
    return getattr(node, field, None)


def find(root: ast.AST, patterns: dict[str, list[Any]], skip: Collection[ast.AST] = ()) -> list[Spot]:
    """Every place under a node where a pattern fits, also those in what ``...`` stands for in another one.

    There is a pattern for each kind of code that something can be. If more than one fits, the
    first counts. Only a ``...`` can stand for one of the nodes to ``skip``.
    """
    spots: list[Spot] = []
    everywhere = [(kind, pattern, _LISTS.get(kind, BLOCKS)) for kind, pattern in patterns.items()]
    chains = {kind: first for kind, (first, *more) in patterns.items() if not more and _operator(first)}

    def visit(node: ast.AST, free: set[int] | None, is_found: bool = False) -> None:
        """Look under a node, for ``free`` nodes only: the others are part of a place that is found already."""
        ways = everywhere
        if chains and not is_found and (operator := _operator(node)):  # `b or c` is in `a or b or c`
            same = {kind: one for kind, one in chains.items() if _operator(one) is operator}
            ways = [*everywhere, *((kind, one.values, ("values",)) for kind, one in same.items())]
        for field in ("entries",) if isinstance(node, ast.Dict) and "entries" in patterns else node._fields:
            value = _items(node, field)
            items = value if isinstance(value, list) else [value]
            at = 0
            missing: set[str] = set()  # the kinds that start with a `...` and aren't in the rest of the list
            while at < len(items):
                item = items[at]
                is_text_part = isinstance(item, ast.Constant) and type(node).__name__ in ("JoinedStr", "TemplateStr")
                if is_text_part or not isinstance(item, ast.AST):
                    at += 1
                    continue
                is_free = free is None or id(item) in free
                missing = missing if is_free else set()
                for kind, pattern, lists in ways if is_free and item not in skip else ():
                    if kind in missing or (field not in lists and (kind not in ("expression", "items") or pattern[1:])):
                        continue
                    run = _run(pattern, items if field in lists else items[: at + 1], at)
                    if not run:
                        missing.update([kind] if hole(pattern[0]) and not any(map(hole, pattern[1:2])) else ())
                        continue
                    if free is not None and not all(id(other) in free for other in items[at : run.end]):
                        continue
                    if not _has_any(items[at : run.end], run.holes, skip):
                        break
                else:
                    visit(item, None if is_free else free)
                    at += 1
                    continue
                end = run.end if isinstance(value, list) else None
                spots.append(Spot(kind, node, field, at, end, pattern, run.is_clear))
                if inside := {id(part) for _, parts, _ in run.holes for part in parts}:
                    for part in items[at : run.end]:
                        visit(part, None if id(part) in inside else inside, is_found=True)
                at = run.end
                missing = set()

    visit(root, None)
    return spots


def _has_any(nodes: list[Any], holes: Holes, wanted: Collection[ast.AST]) -> bool:
    """Whether some of the ``wanted`` nodes are in some code, apart from what the ``...`` of a pattern stand for."""
    left = {id(part) for _, code, _ in holes for part in code}
    parts = [node for node in nodes if id(node) not in left]
    while parts:
        node = parts.pop()
        if node in wanted:
            return True
        parts += [part for part in ast.iter_child_nodes(node) if id(part) not in left]
    return False


def _operator(node: Any) -> type[ast.boolop] | None:
    """Whether a node is an ``and`` or an ``or``, None for others."""
    return type(node.op) if isinstance(node, ast.BoolOp) else None


class _Run(NamedTuple):
    """What a pattern fits from an item of a list on."""

    end: int
    holes: Holes
    is_clear: bool


def _run(pattern: list[Any], nodes: list[Any], at: int) -> _Run | None:
    """What a pattern fits from an index on: as little as it can, but a last ``...`` is everything up to the end."""
    if not hole(pattern[0]) and fits(pattern[0], nodes[at]) is None:
        return None
    first, *others = [part.items for part in _split(pattern)]
    end = at + len(first)
    if _fits_each(first, nodes[at:end], ()) is None:
        return None
    for part in others:
        place = _first_place(part, nodes, range(end, len(nodes) - len(part) + 1)) if part else len(nodes)
        if place is None:
            return None
        end = place + len(part)
    holes = _fits_all(pattern, nodes[at:end], ()) or ()
    return _Run(end, holes, not others or _is_clear(pattern, nodes, at, end))


def _is_clear(pattern: list[Any], nodes: list[Any], start: int, end: int) -> bool:
    """Whether a pattern with a ``...`` can't start later, or end later without another one that starts in between."""
    first, *_, last = [part.items for part in _split(pattern)]
    if first:
        later = [at for at in range(start + 1, end) if fits(first[0], nodes[at]) is not None]
        if any(_fits_all(pattern, nodes[at:end], ()) is not None for at in later):
            return False
    after = _first_place(last, nodes, range(end - len(last) + 1, len(nodes) - len(last) + 1)) if last else None
    again = _first_place(first, nodes, range(end, len(nodes) - len(first) + 1)) if first else None
    return after is None or (again is not None and again < after)


# MARK: - New code


def _partners(new: list[Any], pattern: list[Any], holes: Holes) -> dict[int, list[Any]]:
    """What each ``...`` of some new code stands for: what one in the pattern did, in the same order.

    If the pattern has just one, that is for all of them. Those for statements and those for
    expressions are told apart, so `with a(...): ...` can become `if b: ...`.
    """
    stood = {id(here): [ast.BoolOp(op, code)] if op and len(code) > 1 else code for here, code, op in holes}
    old = _holes(pattern, with_items=True)
    own = _holes(new, with_items=len(old) > len(_holes(pattern, with_items=False)))
    if not own and any(not is_statement for _, is_statement in old):  # an `x[...]` can be the only place for it
        own = [(here, False) for node in new for part in ast.walk(node)
               if isinstance(part, ast.Subscript) and (here := hole(part.slice))]  # fmt: skip
    found: dict[int, list[Any]] = {}
    counts = [("", len(old), len(own))]
    for is_statement, kind in (True, " for statements"), (False, " for expressions"):
        mine = [here for here, is_one in own if is_one == is_statement]
        codes = [stood[id(here)] for here, is_one in old if is_one == is_statement]
        count = len(codes)
        if codes and all(list(map(ast.dump, code)) == list(map(ast.dump, codes[0])) for code in codes):
            codes = codes[:1] * len(mine)
        if len(codes) == len(mine):
            found |= {id(here): code for here, code in zip(mine, codes)}
        elif mine and count < len(old):  # there are some of the other kind too
            counts.append((kind, count, len(mine)))
    if old and not found and len(own) == len(old):  # statements in place of an expression, or the other way round
        found = {id(here): stood[id(there)] for (here, _), (there, _) in zip(own, old)}
    if old and len(found) < len(own):
        kind, there, here = counts[-1]
        raise PatchError(
            f"the old code has {there} `...`{kind} and the new code has {here}, so it isn't clear what goes where"
        )
    return found


def _filled(
    new: list[Any], fill: dict[int, list[Any]], shift: int, made: set[ast.AST], moves: bool
) -> list[Any]:
    """A copy of new code with other code in place of its ``...``, see ``Spot.filled()``.

    The columns are moved by ``shift``, because they tell an ``elif`` from an ``if`` in an ``else``.
    """
    moved: set[int] = set()

    def put_back(code: list[Any]) -> list[Any]:
        """What a ``...`` stands for. It can only be in one place, so there is a copy of it in others."""
        if moves and id(code) not in moved:
            moved.add(id(code))
            return code
        copied = copy.deepcopy(code)
        old, new = ([part for node in nodes for part in ast.walk(node)] for nodes in (code, copied))
        part: Any
        made.update(part for part, there in zip(new, old) if not moves or there in made)
        for part in new if not moves else ():
            if hasattr(part, "lineno") and not isinstance(part, ast.Constant):  # a real `...` is told by its line
                part.lineno = part.end_lineno = 0
        return copied

    def items(nodes: list[Any], parent: ast.AST | None = None) -> list[Any]:
        """``parent`` is given if there is only room for one expression in place of each one."""
        result: list[Any] = []
        for node in nodes:
            code = fill.get(id(hole(node)))
            if code is not None:
                parts = [_as(isinstance(node, ast.stmt), part) for part in put_back(code)]
                result += _values(_one(parts), parent) if parent else parts
            else:
                result.append(one(node) if isinstance(node, ast.AST) else node)
        return result

    def one(node: ast.AST) -> ast.AST:
        filled: Any = copy.copy(node)
        made.add(filled)
        if hasattr(node, "lineno"):
            filled.lineno = filled.end_lineno = 0
            filled.col_offset += shift
        for field, value in ast.iter_fields(node):
            if isinstance(value, list):
                setattr(filled, field, items(value, None if field in _OPEN_LISTS else node))
            elif isinstance(value, ast.AST):
                setattr(filled, field, items([value], node)[0])
        return _tidy(filled)

    return items(new)


def _as(statement: bool, code: ast.AST) -> ast.AST:
    """Code that ``...`` stands for, to go where there are statements or where there are expressions."""
    if isinstance(code, ast.stmt) == statement:
        return code
    if isinstance(code, ast.expr):
        return ast.copy_location(ast.Expr(code), code)
    if isinstance(code, ast.Expr):
        return code.value
    raise PatchError("what `...` stands for can't go where it is in the new code")


def _one(nodes: list[Any]) -> Any:
    """What goes to a place that has room for just one expression."""
    if len(nodes) != 1 or isinstance(nodes[0], ast.keyword):
        raise PatchError("in the new code there is only room for one expression where the `...` is")
    return nodes[0]


def _values(code: ast.AST, parent: ast.AST) -> list[Any]:
    """What some code is in a list of another node: in an ``or``, ``a or b`` are two more of its values."""
    return code.values if isinstance(code, ast.BoolOp) and _operator(code) is _operator(parent) else [code]


def _tidy(node: Any) -> Any:
    """Put what is new in a node where the tree has it, like a ``name=value`` that is with the other arguments."""
    for field in COMMAS:
        items = getattr(node, field, None)
        named = [item for item in items if isinstance(item, ast.keyword)] if isinstance(items, list) else []
        if named and not hasattr(node, "keywords"):
            raise PatchError("what `...` stands for has a `name=value`, and that can't go where it is in the new code")
        if named:
            setattr(node, field, [item for item in items or () if item not in named])
            node.keywords = named + node.keywords
    return node


def _holes(nodes: list[Any], with_items: bool) -> list[tuple[ast.Constant, bool]]:
    """Every ``...`` in some code, in their order, and whether it is a statement.

    One in an ``x[...]`` can be real code, so these only count ``with_items``.
    """
    found: dict[int, tuple[ast.Constant, bool]] = {}
    parts = list(nodes)
    while parts:
        node = parts.pop()
        if (here := hole(node)) and here is not WILD.value:
            found.setdefault(id(here), (here, isinstance(node, ast.stmt)))
        parts += [node.value] if isinstance(node, ast.Subscript) and not with_items else ast.iter_child_nodes(node)
    return sorted(found.values(), key=lambda item: (getattr(item[0], "lineno", 0), getattr(item[0], "col_offset", 0)))
