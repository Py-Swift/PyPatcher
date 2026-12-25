"""The basics of the trees that code is read into."""

from __future__ import annotations

import ast
import copy
import re
from collections.abc import Iterator
from typing import Any

DEFINITIONS = (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)
#: The fields with the code under a header.
BLOCKS = ("body", "handlers", "cases", "orelse", "finalbody")
#: ``...`` for code that a pattern leaves out, like the block under a header.
WILD = ast.Expr(ast.Constant(...))
#: What the names start with that only the translation of Cython has.
CYTHON = "__cy_"
#: What it puts in front of the module of a ``cimport``.
CIMPORT = f"{CYTHON}cimport__"
#: A name that stands in for some Cython, by its kind and number.
STAND_IN = re.compile(r"_cy([A-Z])(\d*)_")


def parse(code: str) -> ast.Module:
    """The tree of some Python. ``ast.parse()`` leaves out docstrings if Python runs with ``-OO``."""
    tree: Any = compile(code, "<unknown>", "exec", ast.PyCF_ONLY_AST, dont_inherit=True, optimize=0)
    return tree


def split_lines(code: str) -> list[str]:
    """The lines of some code, the way that Python counts them."""
    return re.split(r"\r\n?|\n", code)


def hole(node: object) -> ast.Constant | None:
    """The ``...`` that a node is, as an expression or as a statement."""
    if isinstance(node, ast.Expr):
        node = node.value
    return node if isinstance(node, ast.Constant) and node.value is Ellipsis else None


def is_in_brackets(here: Any) -> bool:
    """Whether a ``...`` of an edit is written as ``(...)``. The tree doesn't say that."""
    return getattr(here, "in_brackets", False)


def blocks(node: ast.AST) -> Iterator[list[ast.stmt]]:
    """The blocks right under a node: its body, its ``else``, those of its ``except``, …"""
    for field in BLOCKS:
        value = getattr(node, field, None)
        if field in ("handlers", "cases"):
            for part in value or ():
                yield getattr(part, "body", [part])  # in a pattern for a header it's just one `...`
        elif isinstance(value, list):
            yield value


def outside_of(root: ast.AST, block: list[Any]) -> list[Any]:
    """What a block is in, inner ones first, nothing if it isn't under the root."""
    for inner in blocks(root):
        if inner is block:
            return [root]
        for node in inner:
            if found := outside_of(node, block):
                return [*found, root]
    return []


def shares_names(node: Any) -> bool:
    """Whether the names in a class are names of the file too, like the items of a ``cdef enum``."""
    return getattr(node, "shares_names", False)


def has_value(node: Any) -> bool:
    """Whether a declaration is for something that has a value, like those in an enum or a ``cdef extern`` block."""
    return getattr(node, "has_value", False)


def next_branch(node: ast.If) -> ast.If | None:
    """The ``elif`` after a branch. An ``if`` in an ``else`` isn't one, it just looks like that in the tree."""
    inner = node.orelse[0] if len(node.orelse) == 1 else None
    return inner if isinstance(inner, ast.If) and inner.col_offset == node.col_offset else None


def last_branch(node: ast.If) -> ast.If:
    while following := next_branch(node):
        node = following
    return node


def line_of(node: ast.AST) -> int:
    """The line of the original that a node is from, or something in it. 0 for new code."""
    return next((line for part in ast.walk(node) if (line := getattr(part, "lineno", 0))), 0)


def after_docstring(body: list[Any]) -> int:
    """Where the code of a block starts: 1 if it has a docstring, else 0."""
    return int(bool(body) and is_text(body[0]))


def is_text(node: ast.AST) -> bool:
    """Whether a statement is just a string, like a docstring."""
    return isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant) and isinstance(node.value.value, str)


def import_source(node: ast.AST) -> tuple[Any, ...] | None:
    """What an import statement imports from. The same for all ``import x``, None for other statements."""
    if isinstance(node, ast.ImportFrom):
        return "from", node.level, node.module, is_lazy(node)
    return ("import", is_lazy(node)) if isinstance(node, ast.Import) else None


def is_lazy(node: Any) -> bool:
    """Whether this is a ``lazy import``, which Python has since 3.15."""
    return bool(getattr(node, "is_lazy", 0))


def parameters(node: Any) -> dict[str, tuple[ast.arg, ast.expr | None]]:
    """The parameters of a function by their names, each with its default."""
    arguments = node.args
    first = [*arguments.posonlyargs, *arguments.args]
    without = len(first) - len(arguments.defaults)
    defaults = [*[None] * without, *arguments.defaults, *arguments.kw_defaults, None, None]
    every = [*first, *arguments.kwonlyargs, *filter(None, (arguments.vararg, arguments.kwarg))]
    return {parameter.arg: (parameter, default) for parameter, default in zip(every, defaults)}


def only_header(node: ast.AST) -> Any:
    """A pattern for everything with the same header."""
    header: Any = copy.copy(node)
    for field in BLOCKS:
        if isinstance(getattr(node, field, None), list):
            setattr(header, field, [WILD])
    if getattr(node, "decorator_list", None) == []:
        header.decorator_list = [WILD]
    return header
