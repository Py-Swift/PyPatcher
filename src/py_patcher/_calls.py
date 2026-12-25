"""What the functions of a file use when something calls them."""

from __future__ import annotations

import ast
from collections import defaultdict
from collections.abc import Callable, Iterable
from typing import Any

from ._effects import calls_in, filled, set_first, used_later
from ._statements import FUNCTIONS, inner_statements, targets

#: The methods that a call of a class runs. The last one is for a value in another class, right after that.
_STARTS = ("__cinit__", "__new__", "__init__", "__post_init__", "__set_name__")


class Calls:
    """The functions of a block, by what calls them: ``f``, ``A``, ``A.f``, ``A().f``, and ``a.f`` after ``a = A()``."""

    def __init__(self, block: list[Any], counts: Callable[[ast.Name], bool], arrays: set[str]):
        self._counts = counts  #: whether a name in a function is one of those that this is about
        self._arrays = arrays  #: the names that get a value by setting a part of them
        self._parts: dict[Any, tuple[set[str], set[str], set[str], set[str]]] = {}  #: see ``_parts_of()``
        self._uses = defaultdict[str, set[str]](set)  #: the names that each one uses, and the others that it calls
        self._sets = defaultdict[str, set[str]](set)  #: the names of the file that each one gives a value
        #: The methods of each class, also from the classes above it, with the bases of the class that each is in.
        self._methods: dict[str, dict[str, tuple[Any, list[str]]]] = {}
        code: list[Any] = [*block, *inner_statements(block)]
        for node in code:
            if isinstance(node, FUNCTIONS):
                self._add(node.name, node)
            elif isinstance(node, ast.ClassDef):
                self._add_class(node)
        for node in code:
            value = getattr(node, "value", None)
            if targets(node) and isinstance(value, ast.Call) and isinstance(value.func, ast.Name):
                for target in targets(node):
                    self._add_methods(ast.unparse(target), value.func.id)

    def used_by(self, called: Iterable[str]) -> set[str]:
        """What the functions use or set that some calls run."""
        return set().union(*(self._uses[name] | self._sets[name] for name in self._run_by(called)))

    def set_by(self, called: Iterable[str]) -> set[str]:
        """The names of the file that some calls give a value."""
        return set().union(*(self._sets[name] for name in self._run_by(called)))

    def _run_by(self, called: Iterable[str]) -> set[str]:
        """The functions that some calls run, also through what they call."""
        done: set[str] = set()
        left = {*called}
        while there := left & self._uses.keys() - done:
            done |= there
            left.update(*(self._uses[name] for name in there))
        return done

    def users_of(self, names: set[str]) -> set[str]:
        """What uses some names when it is called, also through what it calls."""
        found: set[str] = set()
        while names := {name for name, used in self._uses.items() if not used.isdisjoint(names)} - found:
            found |= names
        return found

    def _add(self, name: str, function: Any, owners: dict[str, list[str]] | None = None) -> None:
        """Add a function. ``owners`` are the classes that a ``self`` and a ``super()`` in it stand for."""
        outside, counting, calls, sets = self._parts_of(function)
        self._sets[name] |= sets
        uses = self._uses[name]
        uses |= counting
        for called in calls:
            owner, _, method = called.partition(".")
            if owners and owner in owners:
                uses.update(f"{one}.{method}" for one in owners[owner])
            elif owner.removesuffix("()") in outside:
                uses.add(called)

    def _parts_of(self, function: Any) -> tuple[set[str], set[str], set[str], set[str]]:
        """The names from outside in a function, those of them that count, the methods that it calls, and what it sets.

        A name that it sets before it uses that doesn't count.
        """
        if function not in self._parts:
            outside, sets = {*used_later(function)}, set_first(function)
            parts = {part for part in filled(ast.walk(function)) if part.id in self._arrays} if self._arrays else set()
            counting = {part.id for part in outside - parts if self._counts(part)} - sets
            sets.update({part.id for part in outside & parts} - counting)
            calls = {called for called in calls_in(ast.walk(function)) if "." in called}
            self._parts[function] = {part.id for part in outside}, counting, calls, sets
        return self._parts[function]

    def _add_class(self, node: ast.ClassDef) -> None:
        bases = [ast.unparse(base) for base in node.bases]
        methods: dict[str, tuple[Any, list[str]]] = {}
        for base in reversed(bases):  # its methods can call those that this class has in their place
            methods |= self._methods.get(base, {})
        own = [one for one in (*node.body, *inner_statements(node.body)) if isinstance(one, FUNCTIONS)]
        self._methods[node.name] = methods = {**methods, **{one.name: (one, bases) for one in own}}
        starts = self._uses[node.name]
        starts.update(f"{base}.__cinit__" for base in bases)  # Cython always calls these too
        for name, (function, above) in methods.items():
            parameters = [*function.args.posonlyargs, *function.args.args]
            itself = {parameters[0].arg: [node.name]} if parameters else {}
            self._add(f"{node.name}.{name}", function, {**itself, "super()": above})
            starts.update([f"{node.name}.{name}"] if name in _STARTS else [])
        self._add_methods(f"{node.name}()", node.name)

    def _add_methods(self, name: str, owner: str) -> None:
        """Something has the methods of a class."""
        for method in self._methods.get(owner, ()):
            self._uses[f"{name}.{method}"].add(f"{owner}.{method}")
