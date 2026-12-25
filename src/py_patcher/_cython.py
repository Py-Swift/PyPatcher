"""Reads and writes Cython, by way of the Python that has the same shape.

See ``_translation`` for what that looks like. Writing goes the other way,
starting with what ``ast.unparse`` makes of the tree.
"""

from __future__ import annotations

import ast
import copy
import re
from bisect import bisect_right
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from typing import Any, NamedTuple

from . import _literals
from ._errors import PatchError
from ._python import Python
from ._reading import read_code
from ._tokens import Line, error, logical_lines, texts, tokens_of
from ._translation import (
    C_TYPES,
    CODE,
    DECLARATIONS,
    DECLARE,
    ENUM,
    FUSED,
    HOLE,
    MODIFIERS,
    NAMELESS,
    TYPES,
    StandIns,
    Translation,
    is_only_a_type,
)
from ._tree import CIMPORT, DEFINITIONS, STAND_IN, blocks, parse

#: What comes after the name in an ``except A, b``, for as long as that is Python.
_WITH_COMMA = "_cyE_"
#: What is in front of the name of a function or class: words like `cdef inline`, and its type.
_WORDS = re.compile(rf"((?:(?:{'|'.join((*DECLARE, *MODIFIERS))}|class|cppclass) )*)(.*)", re.DOTALL)
#: What can be after the arguments of a function.
_EXCEPTION = re.compile(rf" *\b(?:noexcept\b|except\b(?: *(?:\?|\+(?: *\*)?|\*))?(?: *{HOLE})?)")
_GIL = re.compile(r" *\b(?:nogil|with gil)\b")
#: These go first in an `else` that has to stay one: that of an `IF`, and that of an `if` with an `IF` in it.
_ELSE = {True: ast.Expr(ast.Name("_cyL_", ast.Load())), False: ast.Expr(ast.Name("_cyM_", ast.Load()))}

#: The types that can be in an expression, like in a ``sizeof(…)``, and what an ``IF`` can use.
_C_NAMES = {*C_TYPES, *(f"UNAME_{name}" for name in ("SYSNAME", "NODENAME", "RELEASE", "VERSION", "MACHINE"))}
#: The types of numbers and Python objects.
_NEEDS_VALUE = re.compile(
    r"(?:(?:\w+\.)?(?:public|readonly|const|volatile|unsigned|signed|char|short|int|long|float|double|complex|bint|"
    r"\w*size_t|u?int\w*_t|float\d+_t|Py_\w+|object|type|list|dict|set|frozenset|tuple|str|bytes|bytearray|unicode|"
    r"basestring|ndarray)(?:\[.*\])? ?)+"
)

#: What code can be in each kind of block. The first is what it most likely is.
_KINDS = {
    CODE: ("statements", "declarations"),
    DECLARATIONS: ("declarations", "statements"),
    ENUM: ("members", "statements"),
    FUSED: ("statements",),
}


#: A line that says which encoding a file has. It doesn't have to be a comment.
_ENCODING = re.compile(r"(\w*coding)[:=]\s*([-\w.]+)", re.ASCII)


class _StandIn(NamedTuple):
    """A name that stands in for some text, with the code behind it that goes into the holes of that."""

    kind: str
    texts: tuple[str, ...]
    codes: list[ast.expr]

    def part(self, index: int) -> tuple[str, list[ast.expr]]:
        """One of the texts, with the code for its holes."""
        start = sum(text.count(HOLE) for text in self.texts[:index])
        return self.texts[index], self.codes[start : start + self.texts[index].count(HOLE)]


class Cython(Python):
    name = "Cython"
    always_there = Python.always_there | {"NULL", "sizeof", "typeid", *_C_NAMES}

    def __init__(self) -> None:
        self.names = StandIns()
        self._problems: dict[str, PatchError] = {}

    def encoding(self, lines: list[str]) -> str:
        found = [(at, match) for at, line in enumerate(lines) if (match := _ENCODING.search(line))]
        return next((match[2] for at, match in found if at or match[1] != "c_string_encoding"), "utf-8")

    # MARK: - Reading

    def parse(self, code: str, strict: bool = False) -> ast.Module:
        return self._tree(code, CODE, strict)

    def _tree(self, code: str, kind: str, strict: bool = True) -> ast.Module:
        if HOLE in code:
            raise error("there is a null byte in it", code, code.index(HOLE))
        lines = list(logical_lines(code))
        kept: set[int] = set()
        while True:
            python = Translation(self.names, code, lines, kind, None if strict else kept).python
            try:
                tree = parse(python)
            except SyntaxError as problem:
                at = bisect_right(lines, problem.lineno or 0, key=lambda line: line.first) - 1
                while at in kept and at > 0 and lines[at - 1].tokens[0].text == "@":
                    at -= 1  # a decorator can't be above a name
                if strict or at < 0 or at in kept:
                    raise
                kept.add(at)
            else:
                self._finish(tree, lines)
                return tree

    def _finish(self, tree: ast.Module, lines: list[Line]) -> None:
        """Correct what the translation has made different."""
        parts: list[Any] = [tree]
        while parts:
            node = parts.pop()
            parts += [inner for block in blocks(node) for inner in block]
            if isinstance(node, ast.stmt):  # a string over more than one line is a name in the first one
                line = lines[bisect_right(lines, node.end_lineno or 0, key=lambda line: line.first) - 1]
                node.end_lineno = max(node.end_lineno or 0, line.last)
            if self._has_values(node):
                inner: Any
                for inner in ast.walk(node):
                    inner.has_value = True
            for handler in getattr(node, "handlers", ()):
                if handler.name and handler.name.endswith(_WITH_COMMA):
                    handler.name = handler.name.removesuffix(_WITH_COMMA)
                    handler.has_comma = True
            if isinstance(node, DEFINITIONS):
                if match := STAND_IN.fullmatch(node.name):  # a C++ operator
                    node.name = self.names.texts[int(match[2])][0]
                if self._words(node)[-1:] == ["enum"]:
                    enum: Any = node
                    enum.shares_names = True
                if self.is_declaration(node):
                    node.body[0].lineno = node.lineno

    def read(self, code: str) -> dict[str, list[Any]]:
        readings: dict[str, list[Any]] = {}
        problem: PatchError | None = None
        try:
            readings = self._read_as(CODE, code)
        except PatchError as error:
            problem = error
        # What is in a struct, an extern block or an enum looks like something else outside of one, or like nothing.
        for kind, name in (DECLARATIONS, "declarations"), (ENUM, "members"):
            try:
                other = self._read_as(kind, code)
            except PatchError:
                continue
            if "header" in other:
                readings.setdefault("header", other["header"])
            elif "statements" in other:
                readings[name] = other["statements"]
        if "expression" not in readings and (type_ := self._type(code)):
            readings |= {"expression": [type_.value], "items": [type_.value]}
            readings.setdefault("statements", [type_])
        if not readings and problem:
            try:
                readings["statements"] = self.parse(code).body
            except SyntaxError:
                raise problem from None
            self._problems[code] = problem
        return readings

    def problem(self, code: str) -> PatchError | None:
        return self._problems.get(code)

    def _read_as(self, kind: str, code: str) -> dict[str, list[Any]]:
        """What code can be in one kind of block."""
        return read_code(code, lambda part: self._tree(part, kind))

    def _type(self, code: str) -> Any:
        """A C type that isn't Python, like ``unsigned int``, None if it's something else."""
        try:
            tokens = tokens_of(code)
            [statement] = self._tree(code.strip(), FUSED).body if tokens and is_only_a_type(tokens) else [None]
        except (SyntaxError, ValueError):
            return None
        return statement if isinstance(statement, ast.Expr) else None

    # MARK: - What a patch does with the tree

    def merged(self, new: ast.expr, old: ast.expr) -> ast.expr:
        mine, other = self._stand_in(new), self._stand_in(old)
        if not mine or not other or mine.kind != other.kind or mine.kind not in ("C", "F", "D"):
            return super().merged(new, old)
        if mine.kind == "D" and not _is_name_in_c(other.part(1)):
            return super().merged(new, old)
        parts = [mine.part(at) if mine.texts[at] else other.part(at) for at in range(len(mine.texts))]
        if mine.kind == "F" or len(parts) == 1:  # the words in front of a name
            (words, type_), (old_words, old_type) = (_WORDS.fullmatch(one.texts[0]).groups() for one in (mine, other))  # type: ignore[union-attr]
            codes = mine.part(0)[1] if type_ else other.part(0)[1]
            type_ = old_type if old_type.startswith(type_) else type_  # like an `enum class` for an `enum`
            parts[0] = _merged_words(words, old_words) + type_, codes
        if mine.kind == "F":  # what is after the arguments
            after, old_after = mine.part(2), other.part(2)
            found = []
            for pattern in _EXCEPTION, _GIL:
                part, after = _cut(after, pattern)
                old_part, old_after = _cut(old_after, pattern)
                found.append(part if part[0] else old_part)
            found.insert(0, after if after[0].strip() else old_after)
            parts[2] = "".join(text for text, _ in found), [code for _, codes in found for code in codes]
        merged: ast.expr = ast.Name(self.names.name(mine.kind, *(text for text, _ in parts)), ast.Load())
        for code in [code for _, codes in parts for code in codes]:
            merged = ast.Subscript(merged, code, ast.Load())
        return super().merged(merged, old)

    def is_declaration(self, node: Any) -> bool:
        if len(getattr(node, "body", ())) != 1:
            return False
        stand_in = self._stand_in(getattr(node.body[0], "value", None))
        return stand_in is not None and stand_in.kind == "N"

    def is_c_variable(self, node: Any) -> bool:
        stand_in = self._stand_in(node.annotation) if isinstance(node, ast.AnnAssign) else None
        return stand_in is not None and stand_in.kind == "D"

    def is_for_compiler(self, node: Any) -> bool:
        """A ``DEF`` is like that."""
        stand_in = self._stand_in(node.annotation) if isinstance(node, ast.AnnAssign) else None
        return stand_in is not None and stand_in.kind == "D" and stand_in.texts[0].startswith("DEF ")

    def has_room(self, node: Any) -> bool:
        """An array, a struct and a C++ object have that. A number, a pointer and a Python object need a value."""
        said = self.header(node) if self.is_c_variable(node) else ""
        type_ = said.removeprefix("cdef ").rpartition(" ")[0]
        is_pointer_or_view = "*" in said or ":" in said
        return said.endswith("]") or not (not type_ or is_pointer_or_view or _NEEDS_VALUE.fullmatch(type_))

    def has_text(self, node: Any) -> bool:
        """The string in an extern block is C code."""
        return "extern" in self._block_words(node) or super().has_text(node)

    def _has_values(self, node: Any) -> bool:
        """Whether what is declared in a block has a value, because it's the item of an enum, or from C code."""
        return not {"enum", "extern"}.isdisjoint(self._block_words(node)) or "enum" in self._words(node)

    def _block_words(self, node: Any) -> list[str]:
        """The words in front of a block of declarations, like ``cdef extern from``, nothing for other blocks."""
        stand_in = self._stand_in(node.items[0].context_expr) if isinstance(node, ast.With) else None
        return stand_in.texts[0].split() if stand_in and stand_in.kind == "B" else []

    def kinds_in(self, nodes: list[Any]) -> tuple[str, ...]:
        for node in nodes:
            if words := self._block_words(node):
                return _KINDS[ENUM if words[-1] == "enum" else DECLARATIONS]
            if isinstance(node, ast.ClassDef):
                return _KINDS[next((TYPES[word] for word in self._words(node) if word in TYPES), CODE)]
            if isinstance(node, DEFINITIONS):
                break
        return _KINDS[CODE]

    def with_text(self, value: Any, old: str, new: str) -> tuple[int, Any]:
        match = STAND_IN.fullmatch(value) if isinstance(value, str) else None
        if not match:
            return super().with_text(value, old, new)
        count, text = _literals.with_text(self.names.texts[int(match[2])][0], old, new)
        return count, self.names.name("V", text, key=_literals.meaning(tokens_of(text))) if count else value

    def hidden(self, code: str, parts: Iterable[Any], found: list[Any]) -> list[Any]:
        wanted = texts(tokens_of(code))
        is_line = any(isinstance(node, ast.Expr) and self._stand_in(node.value) for node in found)
        hidden = []
        for node in parts:
            if isinstance(node, ast.Constant) and isinstance(node.value, str):
                match = STAND_IN.fullmatch(node.value)
                text = self.names.texts[int(match[2])][0] if match else ""
                is_formatted = bool(text) and any(map(_literals.is_formatted, tokens_of(text)))
                is_part = text.replace(" ", "") != code.replace(" ", "")  # and not all of it
                is_there = is_formatted and is_part and re.search(rf"(?<!\w){re.escape(code.strip())}(?!\w)", text)
            elif isinstance(node, ast.Expr | ast.With) and len(wanted) > 1 and not is_line:  # it finds names in these
                value = node.value if isinstance(node, ast.Expr) else node.items[0].context_expr
                stand_in = self._stand_in(value)
                is_kept = stand_in and stand_in.kind in ("V", "B")
                there = texts(tokens_of("".join(self._filled(stand_in)))) if stand_in and is_kept else []
                is_there = len(there) > len(wanted) and _is_part(wanted, there)
            else:
                continue
            if is_there:
                hidden.append(node)
        return hidden

    def has_words(self, node: Any, code: str) -> bool:
        match = STAND_IN.fullmatch(node.id) if isinstance(node, ast.Name) else None
        if not match or not match[2]:
            return False
        return any(_is_part(code.split(), text.split()) for text in self.names.texts[int(match[2])])

    # MARK: - Writing

    def check(self, code: str) -> ast.Module:
        if left := STAND_IN.search(code):
            raise error("this can't be written as Cython", code, left.start())
        return self.parse(code, strict=True)

    def said(self, tree: ast.AST) -> str:
        def meaning(match: re.Match[str]) -> str:
            text = "".join(self.names.texts[int(match[1])])
            try:
                return repr(ast.literal_eval(text))  # the same string can be written in more than one way
            except (SyntaxError, ValueError):
                return text.replace(" ", "")

        with self._as_text(tree, is_result=False) as names:
            return re.sub(r"'_cy[A-Z](\d+)_'", meaning, super().said(names))

    def unparse(self, tree: ast.AST) -> str:
        with self._as_text(tree, is_result=True) as names:
            code = ast.unparse(names)
        return self._written(code) if "_cy" in code else code

    def _written(self, code: str) -> str:
        """The Cython for the code of a tree, in which a name stands in for all that isn't Python."""
        names = self.names.texts

        def function(match: re.Match[str]) -> str:
            blank, indent, is_async, name, arguments, number, no_body = match.groups()
            before, middle, after = names[int(number)]
            line = f"{indent}{is_async or ''}{before}{name}{middle}({arguments}){after}"
            return line if no_body else f"{blank}{line}:"

        def class_(match: re.Match[str]) -> str:
            blank, indent, name, bases, start, end, no_body = match.groups()
            middle, after = names[int(end)] if end else ("", "")
            line = f"{indent}{names[int(start)][0]}{name}{middle}{f'({bases})' if bases else ''}{after}"
            return line if no_body else f"{blank}{line}:"

        def declaration(match: re.Match[str]) -> str:
            before, after = names[int(match[2])]
            return before.rstrip() + after if match[1] == NAMELESS else f"{before}{match[1]}{after}"

        def text(match: re.Match[str]) -> str:
            return names[int(match["number"])][0]

        no_body = r"(\n +_cyN\d+_)?"
        name = r"operator(?:\(\)|[^\w\s(]+| \w+)|\w+"
        code = re.sub(rf"(?m)^(\n?)( *)(async )?def ({name})\((.*)\) -> _cyF(\d+)_:{no_body}$", function, code)
        code = re.sub(
            rf"(?m)^(\n?)( *)class (\w+)\((.*?)(?:, )?__cy__=_cyC(\d+)_(?:, __cy_rest__=_cyC(\d+)_)?\):{no_body}$",
            class_,
            code,
        )
        code = re.sub(r"(?m)^(?P<indent> *)(?:with|for _ in) _cyB(?P<number>\d+)_:$",
                      lambda match: f"{match['indent']}{text(match)}:", code)  # fmt: skip
        code = re.sub(r"(?m)^(?P<indent> *)(?P<word>if|elif) _cyI(?P<number>\d+)_:$",
                      lambda match: f"{match['indent']}{match['word'].upper()} {text(match)}:", code)  # fmt: skip
        code = re.sub(r"(?m)^( *)else:\n *_cyL_$", r"\1ELSE:", code)
        code = re.sub(r"(?m)^( *else:)\n *_cyM_$", r"\1", code)
        code = re.sub(rf"(?m)^( *)from (\.*){CIMPORT}\.?(\S*) import ", r"\1from \2\3 cimport ", code)
        code = re.sub(rf"(?m)^( *)import (?={CIMPORT}\.)", r"\1cimport ", code).replace(f"{CIMPORT}.", "")
        code = re.sub(r"\b(\w++): _cyD(\d+)_", declaration, code)
        code = re.sub(r"(?m)^( *)except (.*) as (\w+)_cyE_:$", r"\1except \2, \3:", code)
        code = re.sub(r"(?m)^( *)raise _cyR\d+_ \*\* \((.*)\)$", r"\1raise \2", code)
        code = re.sub(r"_cy[OW](?P<number>\d+)_ \*\* ", text, code)
        code = re.sub(r"\*_cyA\d+_", "...", code)
        return re.sub(r"(?P<quote>'|\"{3}|\"|)_cyV(?P<number>\d+)_(?P=quote)", text, code)

    # MARK: - Names that stand in for something

    def _stand_in(self, node: ast.AST | None) -> _StandIn | None:
        """What a name with the code behind it stands in for, None for other nodes."""
        codes = []
        while isinstance(node, ast.Subscript):
            codes.append(node.slice)
            node = node.value
        match = STAND_IN.fullmatch(node.id) if isinstance(node, ast.Name) else None
        if not match or not match[2]:
            return None
        parts = self.names.texts[int(match[2])]
        return _StandIn(match[1], parts, codes[::-1]) if sum(map(_holes, parts)) == len(codes) else None

    def _words(self, node: Any) -> list[str]:
        """The words in front of the name of a class, like ``cdef enum``. None for one that is Python."""
        values = [keyword.value for keyword in getattr(node, "keywords", ()) if keyword.arg == "__cy__"]
        return [word for value in values if (words := self._stand_in(value)) for word in words.texts[0].split()]

    def _is_for_compiler(self, node: ast.AST) -> bool:
        """Whether this is an ``IF``, and not an ``if``."""
        stand_in = self._stand_in(node.test) if isinstance(node, ast.If) else None
        return stand_in is not None and stand_in.kind == "I"

    @contextmanager
    def _as_text(self, tree: ast.AST, is_result: bool) -> Iterator[ast.AST]:
        """A tree with nothing behind the names that stand in for something: it's in the text for them.

        If the ``is_result`` of that will be code, it also has what isn't in the tree, like how an f-string is written.
        """
        root = ast.Module([tree], [])  # type: ignore[list-item]
        parts: list[ast.AST] = [root]
        changed: list[tuple[Any, Any, Any]] = []
        try:
            while parts:
                node = parts.pop()
                if is_result and isinstance(node, ast.If) and node.orelse:
                    is_elif = len(node.orelse) == 1 and self._is_for_compiler(node.orelse[0])
                    if self._is_for_compiler(node) != is_elif:
                        changed.append((node.__dict__, "orelse", node.orelse))
                        node.orelse = [_ELSE[self._is_for_compiler(node)], *node.orelse]
                for field, value in ast.iter_fields(node):
                    place: Any = value if isinstance(value, list) else node.__dict__
                    for key, item in enumerate(value) if isinstance(value, list) else [(field, value)]:
                        if not isinstance(item, ast.AST):
                            continue
                        new = self._with_text_of(item, is_result)
                        parts.append(new or item)
                        if new:
                            changed.append((place, key, item))
                            place[key] = new
            yield root.body[0]
        finally:
            for place, key, item in reversed(changed):
                place[key] = item

    def _with_text_of(self, node: Any, is_result: bool) -> ast.AST | None:
        """What takes the place of a node in ``_as_text``, None if it stays."""
        if isinstance(node, ast.For) and (loop := self._stand_in(node.iter)) and loop.kind == "G":
            start, *end = self._filled(loop)  # `for i from 0 <= i < n`, or `for 0 <= i < n`
            header = f"{start}{self.unparse(node.target)}{end[0]}" if end else start
            again = copy.copy(node)
            again.target = ast.Name("_", ast.Store())
            again.iter = ast.Name(self.names.name("B", header, key=("=", header)), ast.Load())
            return again
        if getattr(node, "has_comma", False):  # `except A, b`, where `b` stays there after that
            handler: Any = copy.copy(node)
            handler.name, handler.has_comma = handler.name + _WITH_COMMA, False
            return handler
        if is_result and isinstance(node, ast.JoinedStr) and (text := self.names.formatted.get(ast.dump(node))):
            return ast.Name(self.names.name("V", text, key=("=", text)), ast.Load())
        if isinstance(node, ast.arg) and node.arg == NAMELESS and (type_ := self._stand_in(node.annotation)):
            # An `f(Node)` is written the same, whether that is a type or a name.
            if "".join(type_.texts).strip() == HOLE and isinstance(type_.codes[0], ast.Name):
                return ast.arg(type_.codes[0].id)
        if isinstance(node, ast.Subscript) and (stand_in := self._stand_in(node)):
            filled = self._filled(stand_in)
            return ast.Name(self.names.name(stand_in.kind, *filled, key=("=", *filled)), ast.Load())
        return None

    def _filled(self, stand_in: _StandIn) -> list[str]:
        """The texts of a name, with the code that is behind it in their holes."""
        codes = iter([self.unparse(code) for code in stand_in.codes])
        return [re.sub(HOLE, lambda _: next(codes), text) for text in stand_in.texts]


def _holes(text: str) -> int:
    return text.count(HOLE)


def _is_part(words: list[str], of: list[str]) -> bool:
    """Whether some words are in some others, one after the other."""
    return any(of[at : at + len(words)] == words for at in range(len(of)))


def _is_name_in_c(part: tuple[str, list[ast.expr]]) -> bool:
    """Whether what is after a declared name is another name for C, like in ``int size "SIZE"``."""
    text, codes = part
    return text.strip() == HOLE and isinstance(codes[0], ast.Constant) and isinstance(codes[0].value, str)


def _merged_words(new: str, old: str) -> str:
    """The words in front of a function or class, like ``cdef inline``. An ``inline`` that one of them has stays."""
    mine, other = new.split(), old.split()
    declared, kinds = (
        [word for word in mine if word in some] or [word for word in other if word in some] for some in (DECLARE, TYPES)
    )
    modifiers = dict.fromkeys(word for word in [*other, *mine] if word in MODIFIERS)
    return "".join(f"{word} " for word in [*declared, *modifiers, *kinds])


def _cut(part: tuple[str, list[ast.expr]], pattern: re.Pattern[str]) -> tuple[Any, Any]:
    """Splits what a pattern fits off a text, each with the code for its holes."""
    text, codes = part
    match = pattern.search(text)
    if not match:
        return ("", []), part
    start = text[: match.start()].count(HOLE)
    end = start + match[0].count(HOLE)
    rest = text[: match.start()] + text[match.end() :], codes[:start] + codes[end:]
    return (match[0], codes[start:end]), rest
