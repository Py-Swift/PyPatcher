"""The edits a patch can make to code that it names by what it says or by its line."""

from __future__ import annotations

import ast
import copy
import keyword
from collections.abc import Callable, Collection, Iterator
from dataclasses import dataclass
from functools import cached_property
from inspect import BoundArguments
from typing import TYPE_CHECKING, Any, NamedTuple

from ._errors import PatchError, in_lines
from ._match import COMMAS, Spot, find
from ._reading import MIXED, brief, is_mixed, open_ended, place_of
from ._tree import (
    BLOCKS,
    DEFINITIONS,
    WILD,
    after_docstring,
    blocks,
    hole,
    import_source,
    last_branch,
    line_of,
    next_branch,
    only_header,
    outside_of,
    parameters,
    split_lines,
)

if TYPE_CHECKING:
    from ._python import Python

#: What a string with code can be. If some code is there as more than one of these at once, the first counts.
_KINDS = (
    *("expression", "items", "header", "elif", "branch", "if", "statements", "declarations", "members"),
    *("handlers", "cases", "arguments", "entries", "decorators"),
)
_HEADERS = ("header", "elif")
#: What can go next to a header, or under it.
_WITH_HEADERS = {"branch", "statements", "declarations", "members", "handlers", "cases", "decorators"}


class Span(NamedTuple):
    """The lines of a block."""

    block: list[Any]  #: so that it stays around, and no other list gets the same id
    first: int
    last: int
    column: int


class Original:
    """The file that is patched."""

    def __init__(self, text: str, tree: ast.Module, language: Python, is_stub: bool = False):
        self.text = text
        self.tree = tree
        self.language = language
        self.is_stub = is_stub  #: whether it's a ``.pyi``, in which the order of the code doesn't matter
        self.lines = split_lines(text)
        self.new: set[ast.AST] = set()  #: every node of the patch that is in the tree now
        self.said: dict[ast.AST, int] = {}  #: the statements that the patch has too, with their line there
        #: The statements that the patch adds or gives another value, but not those of its edits, with their line there.
        self.placed: dict[ast.AST, int] = {}
        #: Where each block is, by its id, from before anything was changed.
        self._spans = {
            id(block): Span(block, self._first_line(block[0]), last, self.column(block[0].lineno))
            for node in ast.walk(tree)
            for block in blocks(node)
            if block and (last := block[-1].end_lineno or 0)
        }
        self._spans[id(tree.body)] = Span(tree.body, 1, len(self.lines) - (not self.lines[-1]), 0)
        self._homes = {node: span for span in self._spans.values() for node in span.block}
        parts = ast.stmt, ast.ExceptHandler, ast.match_case
        #: The lines where a statement, an ``except`` or a ``case`` was.
        self.starts = {line for node in ast.walk(tree) if isinstance(node, parts) for line in _starts(node)}

    @cached_property
    def is_valid(self) -> bool:
        """Whether the file as it is can be compiled. A template for Cython can't."""
        try:
            self.language.check(self.text)
        except SyntaxError:
            return False
        return True

    def _first_line(self, first: ast.stmt) -> int:
        """The line under the header of a block, which can be a comment."""
        number = min(_starts(first))
        line = self.lines[first.lineno - 1]
        if first.col_offset > len(line) - len(line.lstrip()):  # it is behind the header
            return number
        while number > 1 and self.is_blank(number - 1):
            number -= 1
        return number

    def span_of(self, block: list[Any]) -> Span | None:
        """The lines where a block was. If it's a new one with code of the file in it, that is where this code was."""
        return self._spans.get(id(block)) or next((self._homes[node] for node in block if node in self._homes), None)

    def where(self, node: ast.AST) -> str:
        """What error messages call a statement: its first line, and which line that is."""
        said = f"`{self.language.header(node)}`"
        return f"{said} in {in_lines([line])}" if (line := line_of(node)) else said

    def is_blank(self, number: int) -> bool:
        return not self.lines[number - 1].split("#")[0].strip()

    def column(self, number: int) -> int:
        """Where the text of a line starts."""
        line = self.lines[number - 1].expandtabs()
        return len(line) - len(line.lstrip())

    def is_added(self, node: Any) -> bool:
        """Whether a statement is from the patch, and not in the place of one that was there."""
        while node in self.new and not node.lineno:
            following = next_branch(node) if isinstance(node, ast.If) else None
            if following is None:
                return True
            node = following  # the first branch can be new, and others not
        return False

    def is_replaced(self, node: Any) -> bool:
        """Whether a function or class is from the patch, in the place of an old one, and not just its header."""
        return node in self.new and self.span_of(node.body) is None


@dataclass
class Place:
    """What a part of a patch is about: the file, a class, a function or a block.

    The public methods are the edits, with the names and arguments they have in ``_markers``.
    They don't see the code of the patch that is in the original already.
    """

    node: Any
    path: tuple[str, ...]  #: the classes and functions it is in
    original: Original
    scope: Any = None  #: for a block, like that of an `if`: the function, class or file it is in
    siblings: list[Any] | None = None  #: for a function or class, the block that it is in
    neighbours: tuple[Any, Any] | None = None  #: the statements around what the last edit changed

    @property
    def name(self) -> str:
        """What error messages call it."""
        whole = f"`{'.'.join(self.path)}`" if self.path else "the file"
        return f"this block of {whole}" if self.scope else whole

    def inside(self, block: list[ast.stmt]) -> Place:
        """The place that a block in this one is, like that of an ``if``."""
        return Place(ast.Module(block, []), self.path, self.original, self.scope or self.node)

    def edit(self, name: str, arguments: BoundArguments) -> tuple[Any, Any] | None:
        """Run one of the edits below. Returns the statements around what it has changed."""
        self.neighbours = None
        getattr(self, name)(*arguments.args, **arguments.kwargs)
        return self.neighbours

    # MARK: - By what the code says

    def replace(self, old: str, new: str, count: int | None = 1) -> None:
        mine, other = self._read(old), self._read_new(new)
        refusal = f"`{brief(new)}` can't go where `{brief(old)}` is"
        if not any(other.values()):
            refusal = f"there is no new code for `{brief(old)}`. Use remove() to delete it"
        elif any(kind in mine or kind in other for kind in _HEADERS):
            refusal += ". Write the code under it too, `...` for any code"
        is_item = len(mine.get("items", ())) == 1  # and not an `a, b`, which can be one expression in brackets
        for spot in reversed(self._find(old, mine, [kind for kind in _KINDS if kind in other], count, refusal)):
            node, kind = spot.nodes[0], spot.kind
            if kind == "expression" and spot.field in COMMAS and is_item:
                kind = "items" if "items" in other else kind
            elif kind == "items" and spot.field not in COMMAS:
                raise PatchError(refusal)
            code = spot.filled(other[kind], self.original.new, moves=True)
            if kind in _HEADERS:
                code = [_under(code[0], other[kind][0], node, spot.pattern[0])]
            elif kind == "branch":
                _continue(code, other[kind], _rest(node, spot.pattern[0]))
            if not code:
                self._check_is_not_said(old, spot.nodes, [])
            is_name = code and isinstance(code[0], ast.Name)
            if spot.field == "target" and not is_name and self.original.language.is_c_variable(spot.parent):
                raise PatchError(f"{refusal} in `{self.original.language.header(spot.parent)}`")
            spot.replace(_checked(code))

    def remove(self, old: str, count: int | None = 1) -> None:
        mine = self._read(old)
        if any(kind in mine for kind in _HEADERS):
            raise PatchError(
                f"`{brief(old)}` is just a header. Write the code under it too, `...` for any code. "
                'To keep that code, use replace() with "..." for the new code'
            )
        for spot in reversed(self._find(old, mine, _KINDS[1:], count, has_room=lambda spot: spot.is_open)):
            if not spot.is_open:
                raise self._is_closed(old, spot)
            rest = _rest(spot.nodes[0], spot.pattern[0]) if spot.kind == "branch" else []
            self._check_is_not_said(old, spot.nodes, rest)
            spot.put(rest)
        _Shortened().visit(self.node)

    def _check_is_not_said(self, code: str, nodes: list[Any], rest: list[Any]) -> None:
        """Raise an error if the patch itself has some code that it removes. The ``rest`` of it stays."""
        parts = [node for node in nodes if node not in rest]
        while parts:
            node = parts.pop()
            parts += [part for part in ast.iter_child_nodes(node) if part not in rest]
            if line := self.original.said.get(node):
                said = self.original.language.header(node)
                raise PatchError(
                    f"the patch has `{said}` in line {line} too, and that is the code of the file that this removes. "
                    f"To have it as new code there, remove `{brief(code)}` above that line"
                )

    def insert_before(self, old: str, new: str, count: int | None = 1) -> None:
        self._insert(old, new, count, after=False)

    def insert_after(self, old: str, new: str, count: int | None = 1) -> None:
        self._insert(old, new, count, after=True)

    def _insert(self, old: str, new: str, count: int | None, after: bool) -> None:
        mine, other = self._read(old), self._read_new(new)
        if not any(other.values()):
            raise PatchError("there is no code to insert")
        refusal = f"`{brief(new)}` can't go next to `{brief(old)}`"
        first, *more = mine.get("statements") or [None]
        if after and "branch" in other and isinstance(first, ast.If) and not more:
            mine = {"if": open_ended([first])}  # it goes below these branches, whatever comes after them
        kinds = {*other} - {"expression"}
        kinds |= {*_HEADERS} if kinds & _WITH_HEADERS else set()
        kinds |= {"if"} if "branch" in other else set()
        # A `name=value` goes after all other arguments.
        kinds |= {"items"} if after and "arguments" in other else set()
        kinds |= {"arguments"} if not after and "items" in other else set()

        def has_room(spot: Spot) -> bool:
            return spot.is_open or spot.kind in _HEADERS or isinstance(spot.nodes[0], ast.BoolOp)

        wanted = [kind for kind in _KINDS if kind in kinds]
        for spot in reversed(self._find(old, mine, wanted, count, refusal, has_room)):
            is_header = spot.kind in _HEADERS
            if not has_room(spot):
                raise self._is_closed(old, spot)
            if not (is_header or spot.is_open):
                [node] = spot.nodes
                spot = Spot(spot.kind, node, "values", 0, len(node.values), spot.pattern[0].values)
            if "branch" in other:
                is_done = self._insert_branch(spot, other["branch"], after)
            elif is_header and after and spot.field not in other:
                is_done = self._insert_under(spot, other)
            else:
                is_done = self._insert_beside(spot, other, after)
            if not is_done:
                raise PatchError(refusal)

    def _insert_under(self, spot: Spot, other: dict[str, list[Any]]) -> bool:
        """Put new code at the start of the block under a header. Returns whether it can go there."""
        node = spot.nodes[0]
        if isinstance(node, ast.Match):
            node.cases[:0] = new = self._new(spot, other.get("cases", []))
            return bool(new)
        at = after_docstring(node.body)
        node.body[at:at] = new = self._new(spot, self._statements(other, node.body))
        return bool(new)

    def _new(self, spot: Spot, code: list[Any]) -> list[Any]:
        """New code to go next to some other code."""
        return _checked(spot.filled(code, self.original.new))

    def _insert_branch(self, spot: Spot, new: list[Any], after: bool) -> bool:
        """Put branches next to one that is there. Returns whether they can go there."""
        node = spot.nodes[0]
        if not isinstance(node, ast.If) or not (after or _is_elif(spot)):
            return False
        copied = spot.filled(new, self.original.new)
        if not after:
            _continue(copied, new, [node])
            spot.put(_checked(copied))
            return True
        last, is_open = _last_of(node, spot.pattern[0])
        if is_open:
            _continue(copied, new, last.orelse)
            last.orelse = _checked(copied)
        return is_open

    def _insert_beside(self, spot: Spot, other: dict[str, list[Any]], after: bool) -> bool:
        """Put new code next to some other code. Returns whether it can go there."""
        node, parent, field = spot.nodes[0], spot.parent, spot.field
        if spot.kind in _HEADERS and "decorators" in other and isinstance(node, DEFINITIONS):
            node.decorator_list += self._new(spot, other["decorators"])
            return True
        if spot.kind == "items" and "arguments" in other:  # a `name=value` goes after all others
            is_last = after and field in ("args", "bases") and spot.end == len(getattr(parent, field))
            if is_last:
                getattr(parent, "keywords")[:0] = self._new(spot, other["arguments"])  # noqa: B009
            return is_last
        if spot.kind == "arguments" and "items" in other:
            is_first = not after and spot.start == 0
            if is_first:  # an `*args` can be behind it in the file
                items = getattr(parent, "bases" if isinstance(parent, ast.ClassDef) else "args")
                at = next((at for at, item in enumerate(items) if place_of(item) > place_of(node)), len(items))
                items[at:at] = self._new(spot, other["items"])
            return is_first
        kind = field if field in ("handlers", "cases") else spot.kind
        new = other.get(kind, [])
        if kind in (*_HEADERS, "statements", "declarations", "members"):
            new = self._statements(other, getattr(parent, field)) if kind != "elif" else []
        elif kind == "items" and field not in COMMAS and (len(new) != 1 or "expression" not in other):
            new = []
        if new:
            spot.insert(self._new(spot, new), after)
        return bool(new)

    def _statements(self, readings: dict[str, list[Any]], block: list[Any]) -> list[Any]:
        """What some code is in a block, nothing if it can't be there."""
        language = self.original.language
        kinds = [kind for kind in ("statements", "declarations", "members") if readings.get(kind)]
        if len(kinds) > 1:
            kinds = [kind for kind in language.kinds_in(outside_of(self.original.tree, block)) if kind in kinds]
        return readings[kinds[0]] if kinds else []

    def replace_text(self, old: str, new: str, count: int | None = 1) -> None:
        if not old:
            raise PatchError("there is no text to replace")
        found = []
        for node in self._parts():
            if isinstance(node, ast.Constant):
                times, value = self.original.language.with_text(node.value, old, new)
                found += [(node, value)] * times
        advice = f"Write more of the text around it, or count={len(found)} for all of them"
        self._check(old, sorted(node.lineno for node, _ in found), count, advice, "in no string")
        for node, value in found:
            node.value = value
        _Shortened().visit(self.node)

    def _parts(self) -> Iterator[Any]:
        """Everything in here, without the new code."""
        return (node for node in ast.walk(self.node) if node not in self.original.new)

    def rename(self, name: str) -> None:
        node = self.node
        if not isinstance(node, DEFINITIONS):
            raise PatchError("rename() gives a function or class another name, so it has to be in one")
        if not name.isidentifier() or keyword.iskeyword(name):
            raise PatchError(f"`{name}` can't be a name")
        old = node.name
        there = [other for other in self.siblings or [] if isinstance(other, DEFINITIONS)]
        if same := [other for other in there if other.name == name != old]:
            raise PatchError(f"`{name}` is there already, in {in_lines([other.lineno for other in same])}")
        for part in there:  # the setter of a property and the @overload variants too
            if part.name == old and not self.original.is_added(part):
                part.name = name
                for inner in [inner for decorator in part.decorator_list for inner in ast.walk(decorator)]:
                    if isinstance(inner, ast.Name) and inner.id == old:
                        inner.id = name

    def _read(self, text: str) -> dict[str, list[Any]]:
        return self.original.language.read(text)

    def _read_new(self, text: str) -> dict[str, list[Any]]:
        """The same for new code. If the file has nothing in it that can't be read, this can't have it either."""
        readings = self._read(text)
        if (problem := self.original.language.problem(text)) and self.original.is_valid:
            raise problem
        return readings

    def _find(
        self,
        old: str,
        mine: dict[str, list[Any]],
        kinds: Any,
        count: int | None,
        refusal: str = "",
        has_room: Callable[[Spot], bool] = lambda spot: True,
    ) -> list[Spot]:
        """Every place where some code is.

        ``refusal`` is the error if it's there, but not as one of these kinds. ``has_room`` tells if an edit can
        do there what it does.
        """
        if any(pattern and all(map(hole, pattern)) for pattern in mine.values()):
            raise PatchError("`...` can be anything. Write some of the code around it too")
        patterns = {kind: mine[kind] for kind in kinds if mine.get(kind)}
        if refusal and any(mine.values()) and not patterns:
            raise PatchError(refusal)
        self._split_import(mine.get("statements", []))
        spots = self._spots(patterns)
        if not spots and refusal and self._spots(mine):
            raise PatchError(refusal)
        if hidden := self.original.language.hidden(old, self._parts(), [spot.nodes[0] for spot in spots]):
            raise PatchError(
                f"`{brief(old)}` is in {in_lines(sorted(map(line_of, hidden)))}{' too' * bool(spots)}, and that can't "
                "be read here. Use replace() on all of the line"
            )
        advice = "Write more of the code around it"
        if all(map(has_room, spots)):
            advice += f", or count={len(spots)} for all of them"
        self._check(old, [spot.line for spot in spots], count, advice, hint="" if spots else self._near(old, mine))
        for spot in spots:
            if not spot.is_clear:
                raise spot.unclear()
        self._remember(spots)
        return spots

    def _spots(self, patterns: dict[str, list[Any]], skip: Collection[ast.AST] | None = None) -> list[Spot]:
        patterns = {kind: pattern for kind, pattern in patterns.items() if pattern}
        header = patterns.get("header", [None])[0]
        if isinstance(header, ast.Try):  # that is the header of one with an `except*` too
            patterns["statements"] = [ast.TryStar(**dict(ast.iter_fields(header)))]
        found = []
        is_declaration = self.original.language.is_declaration
        for spot in find(self.node, patterns, self.original.new if skip is None else skip):
            if _is_elif(spot) != (spot.kind in ("elif", "branch")):  # an `elif b:` isn't an `if b:`
                continue
            node, wanted = spot.nodes[0], spot.pattern[0]
            if isinstance(wanted, DEFINITIONS) and is_declaration(node) != is_declaration(wanted):
                continue
            spot.kind = "header" if header else spot.kind
            found.append(spot)
        return found

    def _remember(self, spots: list[Spot]) -> None:
        """Keep the statements around what an edit is going to change, because new code can go next to that."""
        body = self.node.body
        changing = {id(node) for spot in spots for node in (spot.parent, *spot.nodes)}
        places = [node for node in body if any(id(part) in changing for part in ast.walk(node))] if spots else []
        if places:
            self.neighbours = neighbours(body, places[0], places[-1])

    def _check(
        self, old: str, lines: list[int], count: int | None, advice: str, missing: str = "not", hint: str = ""
    ) -> None:
        if not lines:
            raise PatchError(f"`{brief(old)}` is {missing} in {self.name}{hint}")
        if count is not None and len(lines) != count:
            times = f"`{brief(old)}` is in {self.name} {_times(len(lines))}, in {in_lines(lines)}"
            raise PatchError(f"{times}. {advice}" if count == 1 else f"{times}, and not {_times(count)}")

    def _is_closed(self, old: str, spot: Spot) -> PatchError:
        """The error for a part of an expression that can't be taken out, or have something next to it."""
        where = in_lines([spot.line])
        return PatchError(f"`{brief(old)}` is part of a bigger expression in {where}. Use replace() on that")

    def _near(self, old: str, mine: dict[str, list[Any]]) -> str:
        """For code that isn't there: where there is something like it."""
        language = self.original.language
        if problem := language.problem(old):
            raise problem
        if spots := self._spots(mine, skip=()):
            if not any(spot.line for spot in spots):
                return ". It is new in this patch, and an edit is for the code of the file"
            where = in_lines([spot.line for spot in spots])
            return f". It is only like that in {where} with the new code of the patch. Make both changes in one edit"
        for kind, other in {"header": "elif", "elif": "header", "statements": "branch", "branch": "statements"}.items():
            pattern = mine.get(kind) or [None]
            if isinstance(pattern[0], ast.If) and (spots := self._spots({other: pattern})):
                word = "elif" if other in ("elif", "branch") else "if"
                return f". It is an `{word}` in {in_lines([spot.line for spot in spots])}"
        wanted, *more = mine.get("statements") or [None]
        if wanted and not more and any(blocks(wanted)):
            if getattr(wanted, "decorator_list", None) == []:
                other = copy.copy(wanted)
                other.decorator_list = [WILD]
                if spots := self._spots({"statements": [other]}):
                    said = language.unparse(spots[0].nodes[0].decorator_list[0])
                    where = in_lines([spot.line for spot in spots])
                    return f". The one in {where} has the decorator `@{said}`. Write that too"
            if spots := self._spots({"header": [only_header(wanted)]}):
                have = "has" if len(spots) == 1 else "have"
                where = in_lines([spot.line for spot in spots]).capitalize()
                return f". {where} {have} other code under that, maybe an `else` too"
        definition = (mine.get("header") or mine.get("statements") or [None])[0]
        if isinstance(definition, DEFINITIONS):
            every = [node for node in self._parts() if isinstance(node, DEFINITIONS) and node.name == definition.name]
            there = [f"`{language.header(node)}` in {in_lines([node.lineno])}" for node in every if node.lineno]
            return f". There is {' and '.join(there)}" if there else ""
        if there := [line for node in self._parts() if language.has_words(node, old) and (line := line_of(node))]:
            return f". It's a part of {in_lines(there)} that can't be changed alone. Write more of the code around it"
        for node in self._parts():
            for alias in node.names if isinstance(node, ast.Import | ast.ImportFrom) and line_of(node) else ():
                if old.strip() in (alias.name, alias.asname):
                    alone = copy.copy(node)
                    alone.names = [alias]
                    return f". The import in {in_lines([node.lineno])} has it. Write `{language.unparse(alone)}`"
        call = self._reading_of(f"_({old}\n)")
        if is_mixed(call):
            pattern = ast.Call(ast.Constant(...), [ast.Constant(...), *call.args, ast.Constant(...)], call.keywords)
            if spots := self._spots({"expression": [pattern]}):
                return f". In {in_lines([spot.line for spot in spots])} these are {MIXED}"
        function = self._reading_of(f"def _({old}\n): ...")
        if not isinstance(function, DEFINITIONS[:2]):
            return ""
        found: list[tuple[list[str], Any]] = []  # each function, with the parameters that have another default there
        for node in ast.walk(self.node):
            if isinstance(node, DEFINITIONS[:2]) and _has_parameters(node, function):
                its = parameters(node)
                others = [name for name, (_, default) in parameters(function).items()
                          if default and ast.dump(default) != ast.dump(its[name][1] or ast.Pass())]  # fmt: skip
                found.append((others, node))
        if not found:
            return ""
        others, node = min(found, key=lambda one: len(one[0]))
        said = f"`{', '.join(self._parameter(node, name) for name in others)}`" if others else "it"
        return f". The header of `{node.name}` has {said}. Write the new header, all of it, under a @modify"

    def _reading_of(self, code: str) -> Any:
        """The one statement or expression that some code is, None if it isn't that."""
        try:
            readings = self.original.language.read(code)
        except PatchError:
            return None
        node, *more = readings.get("expression") or readings.get("statements") or [None]
        return None if more else node

    def _parameter(self, function: Any, name: str) -> str:
        """The code of a parameter, with its type and default."""
        parameter, default = parameters(function)[name]
        said = self.original.language.unparse(parameter)
        between = " = " if parameter.annotation else "="
        return said + (between + self.original.language.unparse(default) if default else "")

    def _split_import(self, pattern: list[Any]) -> None:
        """Give the names a pattern imports a statement of their own, with the names in the same order."""
        if len(pattern) != 1 or not isinstance(pattern[0], ast.Import | ast.ImportFrom):
            return
        wanted = [ast.dump(alias) for alias in pattern[0].names]
        every: list[list[Any]] = [block for node in ast.walk(self.node) for block in blocks(node)]
        for block in every:
            for node in [node for node in block if import_source(node) == import_source(pattern[0])]:
                names = {ast.dump(alias): alias for alias in node.names}
                if node in self.original.new or not names.keys() >= {*wanted}:
                    continue
                if others := [alias for name, alias in names.items() if name not in wanted]:
                    rest = copy.copy(node)
                    rest.names = others
                    block.insert(block.index(node), rest)
                node.names = [names[name] for name in wanted]

    # MARK: - By line

    def replace_line(self, line: int, code: str) -> None:
        number = self._number(line, extra=0)
        spot = self._starting(number)
        if spot is None:
            gone = ", because an edit above has taken it away" if number in self.original.starts else ""
            raise PatchError(f"no statement starts in line {line} of {self.name}{gone}: `{self._text(number)}`")
        readings = self._read_new(code)
        refusal = f"`{brief(code)}` can't go where `{self._text(number)}` is"
        node = spot.nodes[0]
        is_elif = _is_elif(spot)
        if any(kind in readings for kind in _HEADERS):
            new = readings.get("elif" if is_elif else "header", [])
            if not any(blocks(node)):
                refusal += ". Write the code under it too"
                new = []
        elif is_elif or spot.field in ("handlers", "cases"):
            new = readings.get("branch" if is_elif else spot.field, [])
        else:
            new = self._statements(readings, getattr(spot.parent, spot.field))
        is_statement = spot.field not in ("handlers", "cases") and not is_elif
        if not any(readings.values()):
            refusal = f"there is no new code for `{self._text(number)}`. Use remove() to delete it"
        if not new and (any(readings.values()) or not is_statement):
            raise PatchError(refusal)
        if not new:
            self._check_is_not_said(self._text(number), spot.nodes, [])
        self._remember([spot])
        replaced = spot.filled(new, self.original.new, moves=True)
        if is_elif:
            _continue(replaced, new, node.orelse)
        if len(new) == 1 and any(blocks(node)) and any(map(_is_left_out, blocks(new[0]))):
            replaced = [_under(replaced[0], new[0], node)]
        spot.replace(_checked(replaced))

    def insert_line(self, line: int, code: str) -> None:
        number = self._number(line, extra=1)
        readings = self._read_new(code)
        body = self.node.body
        last = self.original.span_of(body).last  # type: ignore[union-attr]
        below = next((at for at in range(number, last + 1) if not self.original.is_blank(at)), None)
        spot = self._comment_end(number, below) if number <= last else None
        if spot is None:
            end = Spot("statements", self.node, "body", len(body), len(body), [])
            spot = self._starting(below) or self._without(below) if below else end
        if spot is None or spot.field in ("handlers", "cases") or _is_elif(spot):
            raise PatchError(f"no statement starts in line {line} of {self.name}: `{self._text(below or number)}`")
        new = self._statements(readings, getattr(spot.parent, spot.field))
        if not new:
            raise PatchError(f"`{brief(code)}` is not a statement")
        self._remember([spot])
        if spot.parent is self.node and not spot.nodes:
            self.neighbours = [None, *body][spot.start], [*body, None][spot.start]
        is_docstring = spot.start == 0 and after_docstring(getattr(spot.parent, spot.field))
        spot.insert(self._new(spot, new), after=bool(is_docstring))

    def _number(self, line: int, extra: int) -> int:
        """The line of the file for a line of this place."""
        span = self.original.span_of(self.node.body)
        if span is None:
            raise PatchError(f"{self.name} has no lines of the original in it")
        if not 1 <= line <= span.last - span.first + 1 + extra:
            raise PatchError(f"there is no line {line}: {self.name} has {span.last - span.first + 1}")
        return span.first + line - 1

    def _text(self, number: int) -> str:
        return self.original.lines[number - 1].strip()

    def _starting(self, number: int) -> Spot | None:
        """The statements that start on a line of the file."""
        found: list[Spot] = []
        for parent, field, items in _lists(self.node, ["body"]):
            hits = [at for at, item in enumerate(items) if number in _starts(item)]
            if hits and (not found or place_of(items[hits[0]]) == place_of(found[0].nodes[0]) > (0, 0)):
                found.append(Spot("statements", parent, field, hits[0], hits[-1] + 1, [WILD]))
        if found[1:]:
            raise PatchError(f"line {number} of the file is there more than once now, an edit above has copied it")
        return found[0] if found else None

    def _without(self, number: int) -> Spot | None:
        """The place of a statement that an edit has taken away: below what is still there of the lines above it."""
        if number not in self.original.starts:
            return None
        found = None
        for parent, field, items in _lists(self.node, ["body"]):
            span = self.original.span_of(items)
            if span and span.first <= number <= span.last and field not in ("handlers", "cases"):
                at = next((at for at, item in enumerate(items) if line_of(item) > number), len(items))
                found = Spot("statements", parent, field, at, at, [])
        return found

    def _comment_end(self, number: int, below: int | None) -> Spot | None:
        """For a line with a comment: the end of the block that it is in, if the next line of code isn't in there.

        That is told by how far these lines are indented.
        """
        original = self.original
        if not original.is_blank(number) or not original.lines[number - 1].strip():
            return None
        above = next((at for at in range(number - 1, 0, -1) if not original.is_blank(at)), 0)
        least = original.column(below) if below else -1
        found = None
        for parent, field, items in _lists(self.node, ["body"]):
            span = original.span_of(items)
            if span and span.last == above and least < span.column <= original.column(number):
                least = span.column
                found = Spot("statements", parent, field, len(items), len(items), [])
        return found


def _lists(node: Any, fields: Any = BLOCKS) -> Iterator[tuple[ast.AST, str, list[Any]]]:
    """The lists of statements, ``except`` and ``case`` blocks under a node, outer ones first."""
    for field in fields:
        items = getattr(node, field, None)
        if isinstance(items, list):
            yield node, field, items
            for item in items:
                yield from _lists(item)


def _starts(node: Any) -> set[int]:
    """The lines where a statement starts. For a function that is its first decorator, and its ``def`` too."""
    first = node.lineno if hasattr(node, "lineno") else line_of(node)  # a `case` has none
    return {first, *(decorator.lineno for decorator in getattr(node, "decorator_list", ()))}


# MARK: - Headers


def _under(copied: Any, new: Any, node: Any, old: Any = None) -> Any:
    """New code for a statement, with the blocks of the old one where it is just a header or has a ``...`` for them.

    ``copied`` is a copy of ``new`` to go into the file. ``old`` is the header that the statement was found by.
    """
    if isinstance(new, ast.Try) and isinstance(node, ast.Try | ast.TryStar) and new.handlers == [WILD]:
        return node  # both are just a `try:`
    loops = (ast.For, ast.AsyncFor, ast.While)
    if isinstance(new, ast.stmt) != isinstance(node, ast.stmt):
        raise PatchError("an `except` or `case` can only be replaced by another one")
    if type(new) is not type(node) and not (isinstance(new, loops) and isinstance(node, loops)):
        has_more = any(getattr(node, field, None) for field in BLOCKS[1:])
        if has_more or not isinstance(new, ast.stmt) or isinstance(new, ast.Try | ast.TryStar | ast.Match):
            raise PatchError(
                "the code under the old header can't be under the new one, because that is another kind of block"
            )
    for field in BLOCKS:
        mine, its = getattr(new, field, None), getattr(node, field, None) or []
        if its and not mine:
            raise PatchError(
                f"there is {_BLOCK_NAMES[field]} too, and it isn't clear if that stays. Write it in the new code, "
                "or write just the header to keep everything under it"
            )
        if mine and _is_left_out(mine):
            setattr(copied, field, its)
    if isinstance(new, DEFINITIONS):
        own = [] if new.decorator_list == [WILD] else copied.decorator_list
        there = getattr(node, "decorator_list", [])
        if old is None:
            own = own or there
        elif getattr(old, "decorator_list", [WILD]) == [WILD]:  # it doesn't say anything about them
            own = own + there
        copied.decorator_list = own
    elif getattr(node, "decorator_list", []) and getattr(old, "decorator_list", [WILD]) == [WILD]:
        said = getattr(node, "name", "")
        raise PatchError(f"`{said}` has a decorator, and that can only be on a function or class")
    return copied


#: What messages call the blocks of a statement.
_BLOCK_NAMES = {
    "body": "a block",
    "handlers": "an `except`",
    "cases": "a `case`",
    "orelse": "an `else`",
    "finalbody": "a `finally`",
}


def _is_left_out(block: list[Any]) -> bool:
    """Whether a block of new code is just a ``...``."""
    return len(block) == 1 and hole(block[0]) is not None


def _checked(code: list[Any]) -> list[Any]:
    """New code that is going into the file. Raises an error if there is a ``...`` left that stands for nothing.

    That is one for the block of an ``if`` and the like. A function or class that is just ``...`` is real code.
    """
    parts = [part for node in code for part in ast.walk(node) if not isinstance(part, DEFINITIONS)]
    left = [block for part in parts for block in blocks(part) if _is_left_out(block) and not line_of(block[0])]
    if left:
        raise PatchError(
            "the new code has a `...` for a block, and nothing in the old code that it can stand for. "
            "Write `pass` for an empty block"
        )
    if any(map(_has_new_hole, code)):
        raise PatchError(
            "the new code has a `...`, and nothing in the old code that it can stand for. Write one in the old code "
            "too, or `Ellipsis` if it is meant to be in the file"
        )
    return code


def _has_new_hole(node: Any) -> bool:
    """Whether a part of new code is a ``...`` of the patch. In a function, a type or an ``x[...]`` it's real code."""
    if isinstance(node, DEFINITIONS) or (isinstance(node, ast.AnnAssign) and hole(node.value)):
        return False
    if isinstance(node, ast.Constant):
        return hole(node) is not None and not line_of(node)
    parts = [node.value] if isinstance(node, ast.Subscript) else ast.iter_child_nodes(node)
    return any(map(_has_new_hole, parts))


# MARK: - Branches of an `if`


def _is_elif(spot: Spot) -> bool:
    return spot.field == "orelse" and isinstance(spot.parent, ast.If) and next_branch(spot.parent) is not None


def _last_of(node: ast.If, pattern: ast.If) -> tuple[ast.If, bool]:
    """The last branch that a pattern is about, and whether there can be more after it."""
    while following := next_branch(pattern):
        node, pattern = node.orelse[0], following  # type: ignore[assignment]
    return node, pattern.orelse == [WILD]


def _rest(node: ast.If, pattern: ast.If) -> list[ast.stmt]:
    """What comes after the branches that a pattern is about."""
    last, is_open = _last_of(node, pattern)
    return last.orelse if is_open else []


def _continue(copied: list[Any], new: list[Any], rest: list[ast.stmt]) -> None:
    """Give new branches what comes after them. ``copied`` is a copy of the new code to go into the file."""
    if last_branch(new[0]).orelse == [WILD]:
        last_branch(copied[0]).orelse = rest
    elif rest:
        raise PatchError(f"the new code has an `else`, but in {in_lines([line_of(rest[0])])} there is more after it")


class _Shortened(ast.NodeTransformer):
    """Cleans up what is left when a part of something is removed."""

    def visit_BoolOp(self, node: ast.BoolOp) -> ast.expr:
        """``a and`` is just ``a``."""
        self.generic_visit(node)
        return node.values[0] if len(node.values) == 1 else node

    def visit_Set(self, node: ast.Set) -> ast.expr:
        """``{}`` would be a dict."""
        self.generic_visit(node)
        return node if node.elts else ast.Call(ast.Name("set", ast.Load()), [], [])

    def visit_JoinedStr(self, node: Any) -> ast.expr:
        """An f-string has no empty text."""
        self.generic_visit(node)
        node.values = [value for value in node.values if getattr(value, "value", None) != ""]
        return node

    visit_TemplateStr = visit_JoinedStr


# MARK: - Little things


def neighbours(block: list[Any], first: Any, last: Any) -> tuple[Any, Any]:
    """The statements above and below some others in a block, None if there is none."""
    above, below = block[: block.index(first)], block[block.index(last) + 1 :]
    return above[-1] if above else None, below[0] if below else None


def _has_parameters(node: Any, function: Any) -> bool:
    """Whether a function has all parameters of another one. One without a type can have any."""
    there = parameters(node)
    wanted = [parameter for parameter, _ in parameters(function).values()]
    return bool(wanted) and all(
        mine.arg in there and (mine.annotation is None or ast.dump(mine) == ast.dump(there[mine.arg][0]))
        for mine in wanted
    )


def _times(number: int) -> str:
    return "once" if number == 1 else f"{number} times"
