"""What the statements of a file define, set and use."""

from __future__ import annotations

import ast
import re
from collections.abc import Iterator
from typing import Any

from ._match import fits
from ._tree import (
    BLOCKS,
    CIMPORT,
    DEFINITIONS,
    blocks,
    has_value,
    hole,
    import_source,
    is_text,
    next_branch,
    only_header,
    shares_names,
)

FUNCTIONS = (ast.FunctionDef, ast.AsyncFunctionDef)
SCOPES = (ast.Global, ast.Nonlocal)
TRY = (ast.Try, ast.TryStar)
#: Statements with blocks that aren't a branch of something.
WITH_BLOCKS = (ast.For, ast.AsyncFor, ast.While, ast.With, ast.AsyncWith, *TRY, ast.Match)
#: What has names of its own.
OWN_NAMES = (ast.Module, *DEFINITIONS, ast.Lambda)
PATHS = (ast.Name, ast.Attribute, ast.Subscript)
#: The name that stands in for the word in front of an ``"a.pxi"``.
INCLUDE = re.compile(r"_cyO\d+_")
#: The same for the ``&`` of a ``&x``.
ADDRESS = re.compile(r"_cyW\d+_")

#: The code of a name, attribute or item, with what it is a part of in front of it: ``("a", "a.b", "a.b[0]")``.
Path = tuple[str, ...]


# MARK: - Functions and classes


def groups(block: list[ast.stmt]) -> Iterator[list[Any]]:
    """The statements of a block, those that define the ``@overload`` variants of a function together."""
    group: list[Any] = []
    for node in block:
        if group and not (isinstance(node, FUNCTIONS) and is_overload(group[-1]) and node.name == group[-1].name):
            yield group
            group = []
        group.append(node)
    if group:
        yield group


def is_overload(node: Any) -> bool:
    return any(ast.unparse(decorator).split(".")[-1] == "overload" for decorator in getattr(node, "decorator_list", ()))


def key_of(node: Any) -> str:
    """The name of a function or class, or ``name.setter`` for that part of a property.

    A function called ``_`` is only there for its decorator, so it's the whole header that tells it from others.
    """
    decorators = list(map(ast.unparse, node.decorator_list))
    if node.name == "_" and decorators and isinstance(node, FUNCTIONS):
        return " ".join([*(f"@{decorator}" for decorator in decorators), f"def _({ast.unparse(node.args)})"])
    return next((name for name in decorators if re.fullmatch(rf"{re.escape(node.name)}\.\w+", name)), node.name)


def definitions(block: list[Any], key: str) -> Iterator[tuple[list[Any], list[Any]]]:
    """The blocks that define a function or class, also those of an ``if`` or ``try``, each with the nodes for it."""
    if nodes := [node for node in block if isinstance(node, DEFINITIONS) and key_of(node) == key]:
        yield block, nodes
    for node in block:
        if not isinstance(node, DEFINITIONS):
            for inner in blocks(node):
                yield from definitions(inner, key)


# MARK: - Blocks


def runs(node: ast.AST) -> bool:
    """Whether a statement does something when it's its turn, so that its place matters."""
    if isinstance(node, (ast.Pass, *SCOPES, *DEFINITIONS)):
        return False
    return not (is_text(node) or hole(node) or import_source(node))


def is_declaration(node: Any) -> bool:
    """Whether a statement only says what type something has, like ``x: int``."""
    return isinstance(node, ast.AnnAssign) and node.value is None


def gives_something(node: Any) -> bool:
    """Whether a statement isn't just a declaration of something that has no value yet."""
    return not is_declaration(node) or has_value(node)


def inner_statements(block: list[Any]) -> Iterator[ast.stmt]:
    """What is in the blocks of an ``if``, ``for``, … in a block."""
    for node in block:
        if not isinstance(node, DEFINITIONS):
            for inner in blocks(node):
                yield from inner
                yield from inner_statements(inner)


def outer_statements(outer: list[Any], block: list[Any], nodes: list[Any]) -> tuple[Any, Any]:
    """The first and last statement of a block that some nodes further down are in."""
    if block is outer:
        return nodes[0], nodes[-1]
    node = next(node for node in outer if any(inner is block for part in ast.walk(node) for inner in blocks(part)))
    return node, node


def branches(node: ast.If) -> tuple[list[ast.If], list[ast.stmt]]:
    """The branches of an ``if``, and the block of its ``else``."""
    found = [node]
    while following := next_branch(found[-1]):
        found.append(following)
    return found, found[-1].orelse


def levels(node: ast.If) -> list[tuple[list[ast.If], list[ast.stmt]]]:
    """The same, then with the branches of an ``if`` that is alone in the ``else``, which is as good as an ``elif``."""
    found = [branches(node)]
    while len(orelse := found[-1][1]) == 1 and isinstance(orelse[0], ast.If):
        arms, following = branches(orelse[0])
        found.append(([*found[-1][0], *arms], following))
    return found


def is_same_arm(mine: Any, arm: Any) -> bool:
    """Whether two branches, or two ``except`` or ``case`` blocks, are for the same thing."""
    if isinstance(mine, ast.ExceptHandler):
        return fits(mine.type, arm.type) is not None
    return fits(only_header(mine), arm) is not None


def leaves(node: Any) -> bool:
    """Whether nothing after a statement runs."""

    def every(*inner: list[Any]) -> bool:
        return all(any(map(leaves, block)) for block in inner)

    match node:
        case ast.Return() | ast.Raise() | ast.Break() | ast.Continue():
            return True
        case ast.If():
            return every(node.body, node.orelse)
        case ast.With() | ast.AsyncWith():
            return not catches(node) and every(node.body)
        case ast.Try() | ast.TryStar():
            handlers = [handler.body for handler in node.handlers]
            return every(node.finalbody) or (every([*node.body, *node.orelse]) and every(*handlers))
        case ast.Match():
            return any(map(takes_every_case, node.cases)) and every(*(case.body for case in node.cases))
        case ast.While(test=ast.Constant(value=value)) if value:
            return not any(map(_breaks, node.body))
        case ast.For() | ast.AsyncFor() | ast.While():
            return every(node.orelse) and not any(map(_breaks, node.body))
        case ast.Assert(test=ast.Constant(value=value)):
            return not value
        case ast.Expr(value=ast.Call(func=function)):
            return ast.unparse(function) in ("sys.exit", "os._exit")
    return False


def catches(node: ast.With | ast.AsyncWith) -> bool:
    """Whether the code below a ``with`` can run without all that is in it, like with ``suppress(KeyError)``."""
    return any(re.search("suppress|raises", ast.unparse(item.context_expr), re.I) for item in node.items)


def takes_every_case(case: ast.match_case) -> bool:
    """Whether this is a ``case _:``."""
    return isinstance(case.pattern, ast.MatchAs) and case.pattern.pattern is None and case.guard is None


def _breaks(node: Any) -> bool:
    """Whether a statement in a loop can end the loop."""
    if isinstance(node, ast.For | ast.AsyncFor | ast.While):
        return any(map(_breaks, node.orelse))
    inner = [] if isinstance(node, DEFINITIONS) else [other for block in blocks(node) for other in block]
    return isinstance(node, ast.Break) or any(map(_breaks, inner))


def expressions(node: Any) -> list[ast.AST]:
    """The parts of a statement that aren't blocks. A type isn't one of them, because a ``...`` is real code there."""
    fields = [value for name, value in ast.iter_fields(node) if name not in (*BLOCKS, "annotation")]
    parts = [part for value in fields for part in (value if isinstance(value, list) else [value])]
    return [part for part in parts if isinstance(part, ast.AST)]


def has_hole(node: ast.AST) -> bool:
    """Whether an expression has a ``...`` that stands for something. In an ``x[...]`` it is real code."""
    if isinstance(node, ast.Subscript):
        return has_hole(node.value)
    return hole(node) is not None or any(map(has_hole, ast.iter_child_nodes(node)))


# MARK: - Names and values


def targets(node: Any) -> list[ast.expr]:
    """What an assignment or a ``type`` statement sets, nothing for other statements."""
    if isinstance(node, ast.Assign):
        return node.targets
    if isinstance(node, ast.AnnAssign):
        return [node.target]
    return [node.name] if type(node).__name__ == "TypeAlias" else []


def path_of(node: ast.expr) -> Path:
    if not isinstance(node, ast.Attribute | ast.Subscript) or not isinstance(node.value, PATHS):
        return (node.id if isinstance(node, ast.Name) else ast.unparse(node),)
    base = path_of(node.value)
    return (*base, base[-1] + (f".{node.attr}" if isinstance(node, ast.Attribute) else f"[{ast.unparse(node.slice)}]"))


def single_targets(node: Any) -> list[ast.expr]:
    """The names, attributes and items that an assignment sets, also those in an ``a, b = …``."""
    return list(_single(targets(node)))


def set_by(node: Any) -> set[str]:
    """The same as text."""
    return {path_of(target)[-1] for target in single_targets(node)}


def bound_by(node: Any) -> set[str]:
    """What a statement defines, imports or sets. That is a ``*`` for all of a module, or of an ``include``."""
    match node:
        case ast.FunctionDef() | ast.AsyncFunctionDef() | ast.ClassDef():
            return {*names_set(node)} if shares_names(node) else {node.name}
        case ast.Import() | ast.ImportFrom():
            return _imported(node.names)
        case ast.Expr(value=ast.BinOp(left=ast.Name(id=name), right=ast.Constant(value=str()))) if INCLUDE.match(name):
            return {"*"}
    return set_by(node)


def names_set(scope: Any, with_declared: bool = True) -> Iterator[str]:
    """The names that a file, class, function or statement gives a value, each as often as it does.

    ``with_declared`` is whether that is also what it only says the type of, so that it's a name of its own.
    """
    parts = [scope]
    while parts:
        node = parts.pop()
        if not (with_declared or gives_something(node)):
            continue
        if isinstance(node, ast.comprehension):  # its names are its own
            parts += [node.iter, *node.ifs]
        elif node is scope or not isinstance(node, OWN_NAMES):
            parts += ast.iter_child_nodes(node)
        if isinstance(node, ast.Name) and isinstance(getattr(node, "ctx", None), ast.Store):
            yield node.id
        elif isinstance(node, ast.arg):
            yield node.arg
        elif isinstance(node, SCOPES):
            yield from node.names
        elif isinstance(node, ast.Import | ast.ImportFrom):
            yield from _imported(node.names)
        elif not isinstance(node, ast.alias):  # a function, a class, an `except` or a `case`
            yield from (name for field in ("name", "rest") if isinstance(name := getattr(node, field, None), str))


def own_names(function: Any) -> set[str]:
    """The names that only a function has: its parameters, and what it sets without a ``global`` or ``nonlocal``."""
    body = function.body if isinstance(function.body, list) else [function.body]
    shared = {name for node in (*body, *inner_statements(body)) if isinstance(node, SCOPES) for name in node.names}
    return {*names_set(function.args), *names_set(ast.Module(body, []))} - shared


def imports_like(node: Any, block: list[Any]) -> list[Any]:
    """The imports in a block that import something that another one does too."""
    names = {ast.dump(alias) for alias in node.names}
    same = [old for old in block if (import_source(old) or ())[:-1] == (import_source(node) or ())[:-1] != ()]
    return [old for old in same if any(ast.dump(alias) in names for alias in old.names)]


def origins(node: Any) -> dict[str, tuple[Any, ...]]:
    """What an import gives a name to, nothing for other statements."""
    if isinstance(node, ast.ImportFrom):
        return {alias.asname or alias.name: (*(import_source(node) or ()), alias.name) for alias in node.names}
    if not isinstance(node, ast.Import):
        return {}
    first = {alias.asname or alias.name.split(".")[0]: alias for alias in node.names}
    return {name: (alias.name if alias.asname else name,) for name, alias in first.items()}


def with_value(node: Any, old: Any) -> Any:
    """What a statement of the patch is in the file. For an ``x = ...`` that is the one that is there."""
    return old if targets(node) and (node.value is None or hole(node.value)) else node


def _single(nodes: list[ast.expr]) -> Iterator[ast.expr]:
    for node in nodes:
        if isinstance(node, ast.Tuple | ast.List):
            yield from _single(node.elts)
        elif isinstance(node, ast.Starred):
            yield from _single([node.value])
        else:
            yield node


def _imported(names: list[ast.alias]) -> set[str]:
    return {alias.asname or alias.name.removeprefix(f"{CIMPORT}.").split(".")[0] for alias in names}
