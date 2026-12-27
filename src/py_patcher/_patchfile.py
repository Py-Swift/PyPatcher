"""A patch file: its code, and what that says about the file it is for."""

from __future__ import annotations

import ast
import copy
import inspect
from collections.abc import Collection, Iterator
from typing import Any

from . import _markers
from ._errors import PatchError
from ._python import Python
from ._statements import FUNCTIONS, expressions, has_hole, inner_statements, key_of, names_set, runs
from ._tree import DEFINITIONS, after_docstring, blocks, hole, is_text, split_lines

PACKAGE = "py_patcher"

#: What goes on top of a function or class.
MARKERS = ("override", "add", "remove", "merge", "modify")
#: What is called. A ``remove`` can be both.
EDITS = tuple(name for name in _markers.__all__ if name not in MARKERS or name == "remove")
#: The kinds of arguments that edits have. All others are strings.
_ARGUMENTS = {"line": (int, "a number"), "count": ((int, type(None)), "a number or None")}


class PatchFile:
    """The code of a patch file, without what it imports from py_patcher."""

    def __init__(self, text: str, name: str, language: Python):
        self.name = name
        self.language = language
        self.lines = split_lines(text)
        self.tree = language.read_file(text, name, strict=True)
        self.lines_taken: set[int] = set()  #: those with an import of py_patcher, ``add_file()`` or ``remove_file()``
        self.markers: dict[str, str] = {}  #: the names of py_patcher, by how they are written in the patch
        self._modules: set[str] = set()  #: the names that py_patcher itself has in the patch
        self._take_markers()
        self.is_removed = self._take_call("remove_file")  #: whether the file has to go
        if self.is_removed and (code := [node for node in self.tree.body if not is_text(node)]):
            message = "remove_file() deletes the whole file, so the patch can't have other code"
            raise PatchError(message, self.name, code[0].lineno)
        self.is_new_file = self._take_call("add_file")
        if after_docstring(self.tree.body) and not self.is_new_file:  # it's about the patch
            self.lines_taken |= _lines_of(self.tree.body[0])

    def _take(self, nodes: list[Any]) -> None:
        """Take statements out of the patch."""
        self.tree.body = [node for node in self.tree.body if node not in nodes]
        self.lines_taken.update(*map(_lines_of, nodes))

    def _take_markers(self) -> None:
        imports = [node for node in self.tree.body if isinstance(node, ast.Import | ast.ImportFrom)]
        every = {name: name for name in _markers.__all__}
        is_imported = False
        for node in imports:
            for alias in list(node.names):
                module = alias.name if isinstance(node, ast.Import) else "." * node.level + (node.module or "")
                name = alias.asname or alias.name
                if module.split(".")[0] != PACKAGE:
                    self.markers.pop(name, None)
                    every.pop(name, None)
                    continue
                node.names.remove(alias)
                is_imported = True
                if isinstance(node, ast.Import):
                    self.markers |= {f"{name}.{marker}": marker for marker in _markers.__all__}
                    self._modules.add(name)
                elif alias.name == "*":
                    self.markers |= {marker: marker for marker in _markers.__all__}
                elif alias.name in _markers.__all__:
                    self.markers[name] = alias.name
                else:
                    raise PatchError(f"{PACKAGE} has no `{alias.name}`", self.name, node.lineno)
        self._take([node for node in imports if not node.names])
        for node in ast.walk(self.tree):  # what isn't at the top level
            if not isinstance(node, ast.Import | ast.ImportFrom):
                continue
            names = {alias.name for alias in node.names}
            is_from = isinstance(node, ast.ImportFrom) and node.module == PACKAGE and not node.level
            if names & {"*", *_markers.__all__} if is_from else isinstance(node, ast.Import) and PACKAGE in names:
                raise PatchError(f"{PACKAGE} has to be imported at the top level of the patch", self.name, node.lineno)
        if not is_imported:
            self.markers = every

    def check_names(self, original: ast.Module) -> None:
        """Raise an error for what the patch uses like something of py_patcher, but doesn't import."""
        every = [node for tree in (self.tree, original) for node in ast.walk(tree)]
        outside = {name for node in every if isinstance(node, ast.Global) for name in node.names}
        outside.update(names_set(self.tree), names_set(original))
        inside = {node: {*names_set(node)} - {node.name} for node in every if isinstance(node, FUNCTIONS)}
        # What the file uses without setting it can be from an `include`, or a builtin.
        outside.update([node.id for node, own, _ in _in_scopes(original, [outside], inside)
                        if isinstance(node, ast.Name) and not _is_in(node.id, own)])  # fmt: skip
        there: dict[str, set[str]] = {}  # the names in the functions of the file
        for node in ast.walk(original):
            if isinstance(node, FUNCTIONS):
                there.setdefault(node.name, set()).update(inside[node])
        for node in ast.walk(self.tree):
            if isinstance(node, FUNCTIONS):
                inside[node] |= there.get(node.name, set())
        for node, own, around in _in_scopes(self.tree, [outside], inside):
            for decorator in getattr(node, "decorator_list", ()):
                self._check_marker(decorator.func if isinstance(decorator, ast.Call) else decorator, own)
            if isinstance(node, ast.Expr) and isinstance(node.value, ast.Call):
                self._check_call(node.value, own, is_merged=not self.is_new_file and all(map(self._is_merged, around)))

    def _is_merged(self, node: Any) -> bool:
        """Whether the code of a function or class is merged into the file, and not new."""
        return any(self.marker(decorator) in ("merge", "modify") for decorator in node.decorator_list)

    def _check_marker(self, node: ast.expr, own: list[set[str]]) -> None:
        """Check a decorator. ``own`` are the names that have a meaning where it is."""
        said = _dotted(node)
        module, _, name = said.rpartition(".")
        self._check_is_there(node, module, name, own)
        if said in self.markers or name not in MARKERS or _is_in(said.split(".")[0], own):
            return
        if not module:
            raise self._not_imported(node, name)
        if module.isidentifier():
            message = f"`{module}` isn't imported. If `{said}` is that of {PACKAGE}, write "
            message += f"`import {PACKAGE}{f' as {module}' if module != PACKAGE else ''}` in the patch"
            raise PatchError(message, self.name, node.lineno)

    def _check_call(self, call: ast.Call, own: list[set[str]], is_merged: bool) -> None:
        """Check a statement that is a call. In new code it's no edit, so it ``is_merged`` if it can be one."""
        said = _dotted(call.func)
        module, _, name = said.rpartition(".")
        self._check_is_there(call, module, name, own)
        if _is_in(said.split(".")[0], own):
            if is_merged and module in self._modules and said in self.markers:
                message = f"`{module}` is {PACKAGE} in this patch, and the code here has another `{module}`. Import "
                raise PatchError(f"{message}{PACKAGE} under another name", self.name, call.lineno)
            return
        values = [*call.args, *[keyword.value for keyword in call.keywords]]
        if said not in self.markers and name in EDITS and all(isinstance(value, ast.Constant) for value in values):
            if module == PACKAGE:
                message = f"`{module}` isn't imported. Write `import {PACKAGE}` in the patch"
                raise PatchError(message, self.name, call.lineno)
            if not module:
                raise self._not_imported(call, name)

    def _check_is_there(self, node: ast.expr, module: str, name: str, own: list[set[str]]) -> None:
        if module in self._modules and name not in _markers.__all__ and not _is_in(module, own):
            raise PatchError(f"{PACKAGE} has no `{name}`", self.name, node.lineno)

    def _not_imported(self, node: ast.expr, name: str) -> PatchError:
        message = f"`{name}` is in {PACKAGE}, but the patch doesn't import it from there"
        return PatchError(message, self.name, node.lineno)

    def _take_call(self, name: str) -> bool:
        """Take the ``add_file()`` or ``remove_file()`` out of the patch. Returns whether there is one."""
        calls: list[Any] = [node for node in self.tree.body if self.edit_of(node) == name]
        for node in calls:
            if node.value.args or node.value.keywords:
                raise PatchError(f"{name}() has no arguments", self.name, node.lineno)
        self._take(calls)
        return bool(calls)

    @property
    def is_empty(self) -> bool:
        """Whether the patch says nothing about the file."""
        says_nothing = all(is_text(node) or isinstance(node, ast.Pass) or hole(node) for node in self.tree.body)
        return says_nothing and not (self.is_new_file or self.is_removed)

    # MARK: - What a part of the patch is

    def marker(self, node: ast.AST) -> str | None:
        """What an expression is in py_patcher, None for something else."""
        return self.markers.get(_dotted(node))

    def edit_of(self, node: Any) -> str | None:
        """The name of the edit that a statement is, like ``replace``, None if it's something else."""
        call = node.value if isinstance(node, ast.Expr) else None
        return self.marker(call.func) if isinstance(call, ast.Call) else None

    def runs(self, node: ast.AST) -> bool:
        """Whether a statement is code that does something when it's its turn, and not an edit."""
        return runs(node) and not self.edit_of(node)

    def is_about_original(self, node: Any, in_function: bool) -> bool:
        """Whether a part of the patch needs code to be there already, because it has a ``...``, an edit or a marker.

        Outside of functions, ``x: int = ...`` can be real code, like in a ``.pyi``.
        """
        if isinstance(node, DEFINITIONS):
            return any(self.marker(decorator) not in (None, "add") for decorator in node.decorator_list)
        if isinstance(node, ast.AnnAssign) and hole(node.value) and not in_function:
            return False
        if hole(node) or self.edit_of(node) or any(map(has_hole, expressions(node))):
            return True
        return any(self.is_about_original(inner, in_function) for block in blocks(node) for inner in block)

    def key_of(self, node: Any) -> str:
        """What tells a function or class from others, see there."""
        node = copy.copy(node)
        node.decorator_list = [decorator for decorator in node.decorator_list if not self.marker(decorator)]
        return key_of(node)

    def take_marker(self, group: list[Any]) -> str | None:
        """Take the marker off a function or class, and return it. ``group`` can have ``@overload`` variants too."""
        found: list[str | None] = []
        for node in group:
            for decorator in node.decorator_list:
                if isinstance(decorator, ast.Call) and self.marker(decorator.func):
                    raise PatchError(f"write just `@{ast.unparse(decorator.func)}`")
            markers = [marker for decorator in node.decorator_list if (marker := self.marker(decorator))]
            if len(markers) > 1:
                raise PatchError(f"`{node.name}` can't have @{markers[0]} and @{markers[1]}")
            node.decorator_list = [decorator for decorator in node.decorator_list if not self.marker(decorator)]
            found.append(markers[0] if markers else None)
        marker = found[0]
        if any(other not in (marker, None) for other in found):
            raise PatchError("the @overload variants of a function can't have different markers")
        if marker not in (*MARKERS, None):
            raise PatchError(f"{marker}() can't be a decorator")
        return marker

    def arguments(self, call: ast.Call, name: str) -> inspect.BoundArguments:
        """The arguments of an edit like ``replace("a", "b")``."""
        try:
            values = [self._value(argument) for argument in call.args]
            named = {str(keyword.arg): self._value(keyword.value) for keyword in call.keywords}
        except (ValueError, SyntaxError):
            raise PatchError(f"{name}() needs plain strings and numbers") from None
        try:
            arguments = inspect.signature(getattr(_markers, name)).bind(*values, **named)
        except TypeError as error:
            raise PatchError(f"{name}(): {error}") from None
        for argument, value in arguments.arguments.items():
            kind, said = _ARGUMENTS.get(argument, (str, "a string"))
            if not isinstance(value, kind) or (argument == "count" and value is not None and value < 1):
                raise PatchError(f"{name}(): `{argument}` has to be {said}, not {value!r}")
        return arguments

    def _value(self, node: ast.expr) -> Any:
        return ast.literal_eval(self.language.unparse(node))

    # MARK: - Its code

    def new(self, nodes: list[Any], names: Collection[str] = (), own: Collection[str] = ()) -> list[Any]:
        """A copy of code from the patch, to go into the original.

        ``names`` are those that have a meaning there. ``own`` are the names of the class
        that it goes into, which the functions in there can't use.
        """
        new = copy.deepcopy(nodes)
        for item in new:
            self._check_new(item, {*names}, {*own})
            for node in ast.walk(item):
                if hasattr(node, "lineno"):
                    node.lineno = node.end_lineno = 0  # type: ignore[attr-defined]
        return new

    def _check_new(self, node: Any, names: set[str], own: set[str]) -> None:
        """Raise an error for what is left of py_patcher in new code. An ``@add`` has done its work, so that goes."""
        marker = self.marker(node)
        if marker and _dotted(node).split(".")[0] not in names | own:
            where = "in new code, only in what is merged into the file: "
            where += "in a @modify function, a @merge class or outside of both"
            if self.is_new_file:
                where = "in a new file"
            raise PatchError(f"`{marker}` can't be {where}", self.name, node.lineno)
        parts = {*ast.iter_child_nodes(node)}
        if isinstance(node, DEFINITIONS):
            for part in node.decorator_list if not self.is_new_file else ():
                if self.marker(part) == "add" and _dotted(part).split(".")[0] not in names | own:
                    node.decorator_list = [other for other in node.decorator_list if other is not part]
            mine = {*names_set(node)}
            if isinstance(node, FUNCTIONS) and not self.is_new_file:
                self._check_is_complete(node)
            for part in node.body:
                if isinstance(node, FUNCTIONS):
                    self._check_new(part, names | mine, set())
                else:
                    self._check_new(part, names, mine)
            parts = {*ast.iter_child_nodes(node)} - {*node.body}
        for part in parts:
            self._check_new(part, names, own)


    def _check_is_complete(self, function: Any) -> None:
        """Raise an error for a ``...`` or ``x = ...`` in the code of a new function, which stand for old code."""
        inside = inner_statements(function.body)
        every = [function.body, *(block for node in inside for block in blocks(node))]
        code = [node for block in every if len(block) > 1 for node in block[after_docstring(block) :]]
        dots = [node for block in every if len(block) - after_docstring(block) > 1 for node in block if hole(node)]
        dots += [node for node in code if isinstance(node, ast.Assign) and hole(node.value)]
        if dots:
            raise PatchError(
                f"`...` stands for what is there, but this is all of the code of `{function.name}`. Use @modify to "
                "change a part of it. If it is meant to be in the file, write `Ellipsis`",
                self.name,
                dots[0].lineno,
            )


def _lines_of(node: ast.stmt) -> set[int]:
    return {*range(node.lineno, (node.end_lineno or 0) + 1)}


def _dotted(node: ast.AST) -> str:
    """``a.b`` for a name like that, nothing for other code."""
    names: list[str] = []
    while isinstance(node, ast.Attribute):
        names.append(node.attr)
        node = node.value
    return ".".join([node.id, *names[::-1]]) if isinstance(node, ast.Name) else ""


def _in_scopes(
    tree: ast.Module, known: list[set[str]], inside: dict[Any, set[str]]
) -> Iterator[tuple[ast.AST, list[set[str]], list[Any]]]:
    """Every node with the names that have a meaning there, and with the functions and classes that it is in.

    ``known`` are the names outside of functions, ``inside`` those of each function. A method isn't one of them.
    """
    parts: list[tuple[ast.AST, list[set[str]], list[Any]]] = [(tree, known, [])]
    while parts:
        node, own, around = parts.pop()
        yield node, own, around
        if isinstance(node, DEFINITIONS):
            own, around = [*own, inside[node]] if node in inside else own, [*around, node]
        parts += [(part, own, around) for part in ast.iter_child_nodes(node)]


def _is_in(name: str, own: list[set[str]]) -> bool:
    return any(name in names for names in own)
