"""Finds old code of functions that can't use a name any more, because the patch has set it there or taken it away."""

from __future__ import annotations

import ast
from collections import defaultdict
from collections.abc import Iterator
from typing import Any

from ._edits import Original
from ._effects import Effects, used_later, used_unset
from ._errors import PatchError, in_lines
from ._statements import FUNCTIONS, inner_statements, names_set, own_names


class OwnNames:
    """The names in the functions of a file, their own ones and those from outside, from before the file is changed.

    If any code of a function sets a name, all of the function has its own one. Then the code
    above that can't use the one from outside any more, which is an error when it runs.
    """

    def __init__(self, original: Original):
        self.original = original
        #: Each use of such a name, by how many functions there are around the function.
        self._from_outside: dict[int, set[ast.Name]] = defaultdict(set)
        #: The names that each function has itself, and those of them that are its parameters.
        self._own: dict[Any, tuple[set[str], set[str]]] = {}
        for function, around in _functions_in(original.tree):
            self._own[function] = own_names(function), {*names_set(function.args)}
            self._from_outside[len(around)].update(used_later(function, with_global=False))

    def check(self, patch_name: str) -> None:
        """Raise an error if old code of a function can't use a name any more."""
        self._check_gone(patch_name)
        for function, around in _functions_in(self.original.tree):
            own, there = own_names(function), self._from_outside[len(around)]
            names = [part for part in ast.walk(function) if isinstance(part, ast.Name)]
            if any(name.id in own and name in there for name in names):
                self._check_function(function, around, own, there, patch_name)

    def _check_gone(self, patch_name: str) -> None:
        """Raise an error if old code uses a parameter or a value that the function had, and nothing gives it now."""
        tree, new = self.original.tree, self.original.new
        shared = (name for part in ast.walk(tree) if isinstance(part, ast.Global) for name in part.names)
        known = {*names_set(tree), *shared, *self.original.language.always_there}
        every = [Effects(node) for node in tree.body]
        if any("*" in one.gives or one.gives_any for one in every):  # any name can be from there
            return
        for function, around in _functions_in(tree):
            own, parameters = self._own.get(function, (set(), set()))
            if not (gone := own.difference(known, *map(own_names, (function, *around)))):
                continue
            # A value can be gone because this code never runs, like the import of something that isn't there.
            needed = parameters.union(*(Effects(node).always_needs for node in function.body))
            uses = [part for part in used_later(function) if part.id in gone & needed and part not in new]
            if first := min(uses, key=lambda part: part.lineno, default=None):
                message = f"{in_lines([first.lineno])} uses `{first.id}`, but with this patch "
                if first.id in parameters:
                    message += f"`{function.name}` has no such parameter. Write the new header, all of it"
                else:
                    message += f"nothing in `{function.name}` sets that any more"
                raise PatchError(message, patch_name, self.original.said.get(function))

    def _check_function(
        self, function: Any, around: tuple[Any, ...], own: set[str], there: set[ast.Name], patch_name: str
    ) -> None:
        code = [*function.body, *inner_statements(function.body)]
        for used in used_unset(function, {node for node in code if self.original.language.has_room(node)}):
            if used.id in own and used in there:
                nodes = [node for node in code if used.id in Effects(node).sets]
                nodes = [node for node in nodes if not any(inner in nodes for inner in inner_statements([node]))]
                lines = [*map(self.original.placed.get, nodes), self.original.said.get(function)]
                scope = "nonlocal" if any(used.id in own_names(one) for one in around) else "global"
                message = f"with this patch, `{used.id}` is a name of `{function.name}` itself, and"
                message += f" {in_lines([used.lineno])} uses it where it can be without a value. Write it above that, "
                message += f"use another name, or add `{scope} {used.id}`"
                raise PatchError(message, patch_name, next(filter(None, lines), None))


def _functions_in(node: Any, around: tuple[Any, ...] = ()) -> Iterator[tuple[Any, tuple[Any, ...]]]:
    """All functions in some code, each with those that it is in."""
    for part in ast.iter_child_nodes(node):
        if isinstance(part, FUNCTIONS):
            yield part, around
            yield from _functions_in(part, (*around, part))
        else:
            yield from _functions_in(part, around)
