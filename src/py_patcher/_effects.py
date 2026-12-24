"""What code sets and uses when it runs."""

from __future__ import annotations

import ast
from collections.abc import Iterable, Iterator
from functools import cached_property
from typing import Any

from ._statements import (
    FUNCTIONS,
    PATHS,
    SCOPES,
    Path,
    bound_by,
    catches,
    inner_statements,
    is_declaration,
    leaves,
    names_set,
    path_of,
    set_by,
    single_targets,
    takes_every_case,
    targets,
)
from ._tree import DEFINITIONS, import_source


class Effects:
    """What a statement changes and uses, as code like ``self.x``."""

    def __init__(self, node: Any):
        self.node = node
        self.is_definition = isinstance(node, DEFINITIONS)
        self.is_import = import_source(node) is not None
        self.is_value = isinstance(node, ast.AugAssign) or bool(targets(node))
        #: Whether it's found by its name, so that its place says nothing.
        self.is_named = self.is_definition or self.is_import or is_declaration(node)

    @cached_property
    def leaves(self) -> bool:
        """Whether nothing after it runs."""
        return leaves(self.node)

    # MARK: What it sets

    @cached_property
    def sets(self) -> set[str]:
        """What it sets, also in the blocks that it has."""
        return set().union(*map(_set_by_one, (self.node, *inner_statements([self.node]))))

    @cached_property
    def gives(self) -> set[str]:
        """What has a value after it, at least if it goes the right way. A declaration gives none."""
        return set() if is_declaration(self.node) else self.sets

    @cached_property
    def always_gives(self) -> set[str]:
        """What has a value after it, whichever way it goes."""
        return self._flow.done

    @cached_property
    def changes(self) -> set[str]:
        """What it sets itself, and what it changes by that: ``x.y = 1`` changes ``x`` too."""
        return bound_by(self.node).union(*map(path_of, _changed_by(self.node)))

    @cached_property
    def results(self) -> list[Path]:
        """What it changes for the code below it, also in its blocks, and not just to use it there."""
        found: list[Path] = []
        for node in (self.node, *inner_statements([self.node])):
            is_named = isinstance(node, DEFINITIONS) or import_source(node)
            found += [(name,) for name in bound_by(node)] if is_named else map(path_of, _changed_by(node))
        own = self.uses - self.needs
        return [path for path in found if own.isdisjoint(path[:-1] or path)]

    # MARK: What it uses

    @cached_property
    def uses(self) -> set[str]:
        """The names, attributes and items that it has in it, also in its types."""
        return {path[-1] for path in _used_by(_running(self.node))}

    @cached_property
    def needs(self) -> set[str]:
        """What it uses before it sets that itself, so that it needs a value for it."""
        return self._flow.needs

    @cached_property
    def lacks(self) -> set[str]:
        """The same, without what it may have set itself, like in a loop above that."""
        return self._flow.lacks

    @cached_property
    def uses_whole(self) -> set[str]:
        """The same as ``uses``, without what it only uses to get at an attribute or an item of that."""
        parts = [part for part in _running(self.node) if isinstance(part, PATHS)]
        inner = {part.value for part in parts if isinstance(part, ast.Attribute | ast.Subscript)}
        return {path_of(part)[-1] for part in parts if part not in inner and not isinstance(part.ctx, ast.Store)}

    @cached_property
    def types(self) -> set[str]:
        """The names that are only in its types. It depends on the file if they need a value."""
        return self.uses - {path[-1] for path in _used_by(_running(self.node, with_types=False))}

    @cached_property
    def _flow(self) -> _Flow:
        flow = _Flow()
        flow.follow([self.node])
        return flow

    @cached_property
    def calls(self) -> bool:
        """Whether it calls something."""
        return any(isinstance(part, ast.Call | ast.Await | ast.Yield | ast.YieldFrom) for part in _running(self.node))

    @cached_property
    def imports(self) -> bool:
        """Whether it imports something."""
        return any(map(import_source, _running(self.node)))

    @cached_property
    def runs_others(self) -> bool:
        """Whether it can run code from somewhere else."""
        return self.calls or self.imports or any(getattr(part, "decorator_list", ()) for part in _running(self.node))

    @cached_property
    def can_leave(self) -> bool:
        """Whether it can keep the code below it from running."""
        return any(isinstance(part, ast.Return | ast.Raise | ast.Break | ast.Continue) for part in _running(self.node))

    @cached_property
    def called(self) -> set[str]:
        """The names of the functions and classes that it calls."""
        functions = [part.func for part in _running(self.node) if isinstance(part, ast.Call)]
        return {function.id for function in functions if isinstance(function, ast.Name)}

    @cached_property
    def is_seen_elsewhere(self) -> bool:
        """Whether other modules can depend on it when they are imported, like on an environment variable."""
        if self.is_definition or self.is_import:
            return False
        return not self.is_value or self.calls or not all(map(str.isidentifier, self.changes))


def order_matters(one: Effects, other: Effects, in_function: bool) -> bool:
    """Whether two statements can't change places. Functions, imports and values can, if none of them uses the other.

    A call can use whatever is in an object that it gets. In a function, two calls also
    can be there to do one thing after the other.
    """
    if not (one.is_definition or other.is_definition or one.is_import or other.is_import):
        are_values = one.is_value and other.is_value
        if not are_values or (in_function and one.calls and other.calls):
            return True
    return any(
        this.sets & (that.sets | that.uses) or (that.calls and this.changes & that.uses)
        for this, that in ((one, other), (other, one))
    )


def uses_itself(node: Any) -> bool:
    """Whether an assignment sets something to a value that it makes from it, like ``x = clean(x)``."""
    return bool(node.value) and any(path[-1] in set_by(node) for path in _used_by(_running(node.value)))


def used_later(function: Any) -> set[str]:
    """The names from outside of a function that it uses when it is called."""
    names = [part.id for node in function.body for part in ast.walk(node) if isinstance(part, ast.Name)]
    return {*names}.difference(names_set(function))


def _set_by_one(node: Any) -> set[str]:
    """What a statement sets, with the plain names in its blocks."""
    names = () if isinstance(node, (*DEFINITIONS, *SCOPES)) else names_set(node)
    return bound_by(node).union(names, (path_of(target)[-1] for target in _changed_by(node)))


def _changed_by(node: Any) -> list[ast.expr]:
    """What an assignment gives a value."""
    if isinstance(node, ast.AugAssign):
        return [node.target]
    return [] if is_declaration(node) else single_targets(node)


def _running(node: Any, with_types: bool = True) -> Iterator[Any]:
    """All parts of a statement that run with it. What is in a function runs later."""
    parts = [node]
    while parts:
        part = parts.pop()
        yield part
        if isinstance(part, (*FUNCTIONS, ast.Lambda)):
            parts += [*getattr(part, "decorator_list", ()), part.args]
            parts += filter(None, [getattr(part, "returns", None) if with_types else None])
            continue
        type_ = None if with_types else getattr(part, "annotation", None)
        parts += [inner for inner in ast.iter_child_nodes(part) if inner is not type_]


def _used_by(running: Iterator[Any]) -> Iterator[Path]:
    """The names, attributes and items that some code uses."""
    parts = list(running)
    own = [name.id for part in parts if isinstance(part, ast.comprehension) for name in ast.walk(part.target)
           if isinstance(name, ast.Name)]  # fmt: skip
    changed = [part.target for part in parts if isinstance(part, ast.AugAssign)]
    used = [part for part in parts if isinstance(part, PATHS) and not isinstance(getattr(part, "ctx", None), ast.Store)]
    return (path for path in map(path_of, [*used, *changed]) if path[0] not in own)


class _Flow:
    """Goes through code the way that it runs, to see what it uses before it sets that."""

    def __init__(self, done: Iterable[str] = (), maybe: set[str] | None = None):
        self.done = set(done)  #: what has a value, whichever way the code went
        self.maybe = set() if maybe is None else maybe  #: what can have a value
        self.needs: set[str] = set()  #: what is used where that isn't done
        self.lacks: set[str] = set()  #: what is used where that can't have a value

    def follow(self, block: list[Any]) -> None:
        for node in block:
            self._step(node)

    def _use(self, *code: Any) -> None:
        for node in filter(None, code):
            named = [part.target for part in _running(node) if isinstance(part, ast.NamedExpr)]
            self._set(target.id for target in named if isinstance(target, ast.Name))  # an edit can put other code there
            used = [*_used_by(_running(node, with_types=False))]
            self.needs.update(path[-1] for path in used if self.done.isdisjoint(path))
            self.lacks.update(path[-1] for path in used if self.done.union(self.maybe).isdisjoint(path))

    def _set(self, names: Iterable[str]) -> None:
        there = [*names]
        self.done.update(there)
        self.maybe.update(there)

    def _inside(self, block: list[Any], given: Iterable[str] = (), *header: Any) -> set[str] | None:
        """Go through a block, where some more names have a value. ``header`` is code that runs first.

        Returns what has a value after it, None if nothing runs after it.
        """
        inner = _Flow(self.done, self.maybe)
        inner._set(given)
        inner._use(*header)
        inner.follow(block)
        self.needs |= inner.needs
        self.lacks |= inner.lacks
        return None if any(map(leaves, block)) else inner.done

    def _one_of(self, *ends: set[str] | None) -> None:
        """Go on below some blocks, of which one has run."""
        if there := [end for end in ends if end is not None]:
            self.done = set.intersection(*there)

    def _step(self, node: Any) -> None:
        match node:
            case ast.If():
                self._use(node.test)
                self._one_of(self._inside(node.body), self._inside(node.orelse))
            case ast.For() | ast.AsyncFor():
                self._use(node.iter)
                self._inside(node.body, names_set(node.target))
                self._inside(node.orelse)
            case ast.While():
                self._use(node.test)
                self._inside(node.body)
                self._inside(node.orelse)
            case ast.With() | ast.AsyncWith():
                for item in node.items:
                    self._use(item.context_expr)
                    self._set(names_set(item))
                if catches(node):
                    self._inside(node.body)
                else:
                    self.follow(node.body)
            case ast.Try() | ast.TryStar():
                there = {name for inner in node.body for name in (*bound_by(inner), *names_set(inner))}
                ends = [self._inside(one.body, {*there, one.name or ""}, one.type) for one in node.handlers]
                self._one_of(self._inside([*node.body, *node.orelse]), *ends)
                self.done.update((self._inside(node.finalbody, there) or set()) - there)
            case ast.Match():
                self._use(node.subject)
                ends = [self._inside(one.body, names_set(one.pattern), one.pattern, one.guard) for one in node.cases]
                self._one_of(*ends, *([] if any(map(takes_every_case, node.cases)) else [self.done]))
            case ast.ClassDef():
                self._use(*node.decorator_list, *node.bases, *node.keywords)
                self._inside(node.body)
                self._set([node.name])
            case ast.AnnAssign(value=None):
                pass
            case _:
                self._use(node)
                self._set(node.names if isinstance(node, SCOPES) else _set_by_one(node))
