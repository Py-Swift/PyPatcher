"""What code sets and uses when it runs."""

from __future__ import annotations

import ast
import re
from collections.abc import Collection, Iterable, Iterator
from functools import cached_property
from typing import Any

from ._statements import (
    ADDRESS,
    FUNCTIONS,
    PATHS,
    SCOPES,
    Path,
    bound_by,
    catches,
    gives_something,
    inner_statements,
    is_declaration,
    leaves,
    names_set,
    own_names,
    path_of,
    set_by,
    single_targets,
    takes_every_case,
    targets,
)
from ._tree import DEFINITIONS, STAND_IN, has_value, import_source

#: What only reads a ``globals()``: functions that get it, and its own methods.
_READS = {
    *("dict", "eval", "frozenset", "len", "list", "print", "set", "sorted", "tuple"),
    *("copy", "get", "items", "keys", "values"),
}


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
    def _parts(self) -> list[Any]:
        """All parts of it that run with it."""
        return [*_running(self.node)]

    @cached_property
    def _addressed(self) -> list[Path]:
        return [*map(path_of, _addressed(self._parts))]

    @cached_property
    def leaves(self) -> bool:
        """Whether nothing after it runs."""
        return leaves(self.node)

    # MARK: What it sets

    @cached_property
    def sets(self) -> set[str]:
        """What it sets or declares, also in the blocks that it has. A call can set an ``x`` if it gets a ``&x``."""
        return self._set(with_declared=True)

    @cached_property
    def gives(self) -> set[str]:
        """What has a value after it, at least if it goes the right way. A declaration gives none."""
        return self._set(with_declared=False)

    def _set(self, with_declared: bool) -> set[str]:
        nodes = [node for node in (self.node, *inner_statements([self.node])) if with_declared or gives_something(node)]
        return {path[-1] for path in self._addressed}.union(*(_set_by_one(node, with_declared) for node in nodes))

    @cached_property
    def gives_any(self) -> bool:
        """Whether it can give any name of the file a value, like an ``exec(code)`` or a ``globals().update(…)``."""
        read = {one for part in self._parts for one in _only_read(part)}
        calls = [part for part in self._parts if isinstance(part, ast.Call) and part not in read]
        count = [(ast.unparse(call.func), len([*call.args, *call.keywords])) for call in calls]
        return not {("exec", 1), ("globals", 0), ("locals", 0), ("vars", 0)}.isdisjoint(count)

    @cached_property
    def always_gives(self) -> set[str]:
        """What has a value after it, whichever way it goes."""
        return self._flow.done

    @cached_property
    def changes(self) -> set[str]:
        """What it sets itself, and what it changes by that: ``x.y = 1`` changes ``x`` too."""
        return bound_by(self.node).union(*map(path_of, _changed_by(self.node)), *self._addressed)

    @cached_property
    def fills(self) -> set[str]:
        """What it changes a part of, see ``filled()``."""
        return {name.id for name in filled(self._parts)}

    @cached_property
    def results(self) -> list[Path]:
        """What it changes for the code below it, also in its blocks, and not just to use it there."""
        found = [*self._addressed]
        own = self.uses.difference(self.needs, *(path[-1:] for path in found))
        for node in (self.node, *inner_statements([self.node])):
            is_named = isinstance(node, DEFINITIONS) or import_source(node)
            found += [(name,) for name in bound_by(node)] if is_named else map(path_of, _changed_by(node))
        return [path for path in found if own.isdisjoint(path[:-1] or path)]

    # MARK: What it uses

    @cached_property
    def uses(self) -> set[str]:
        """The names, attributes and items that it has in it, also in its types."""
        return {path[-1] for path in _used_by(self._parts)}

    @cached_property
    def needs(self) -> set[str]:
        """What it uses before it sets that itself, so that it needs a value for it."""
        return {*self._flow.needs}

    @cached_property
    def always_needs(self) -> set[str]:
        """The same, without what only a branch of it needs, or a ``try`` that can do without."""
        return self.needs & {path[-1] for path in _used_by(_running(self.node, with_types=False, always=True))}

    @cached_property
    def lacks(self) -> set[str]:
        """The same, without what it may have set itself, like in a loop above that."""
        return self._flow.lacks

    @cached_property
    def uses_whole(self) -> set[str]:
        """The same as ``uses``, without what it only uses to get at an attribute or an item of that."""
        parts = [part for part in self._parts if isinstance(part, PATHS)]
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
        return any(isinstance(part, ast.Call | ast.Await | ast.Yield | ast.YieldFrom) for part in self._parts)

    @cached_property
    def imports(self) -> bool:
        """Whether it imports something."""
        return any(map(import_source, self._parts))

    @cached_property
    def runs_others(self) -> bool:
        """Whether it can run code from somewhere else."""
        return self.calls or self.imports or any(getattr(part, "decorator_list", ()) for part in self._parts)

    @cached_property
    def can_leave(self) -> bool:
        """Whether it can keep the code below it from running."""
        return any(isinstance(part, ast.Return | ast.Raise | ast.Break | ast.Continue) for part in self._parts)

    @cached_property
    def called(self) -> set[str]:
        """What it calls, see ``calls_in()``."""
        return calls_in(self._parts)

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


def calls_in(parts: Iterable[Any]) -> set[str]:
    """What is called in some code, also as a decorator. For ``a.b.c()``, that is ``a`` and ``a.b``.

    For ``a(1).b()`` it is ``a().b``. A class statement calls what Python does to make the class.
    """
    found: set[str] = set()
    for part in parts:
        if isinstance(part, ast.ClassDef):
            is_enum = any(re.search("(Enum|Flag)$", ast.unparse(base)) for base in part.bases)
            found.update(f"{ast.unparse(base)}.__init_subclass__" for base in part.bases)
            found.update([part.name] if is_enum else [])
            found.update(ast.unparse(one.value) for one in part.keywords if one.arg == "metaclass")
        for function in [part.func] if isinstance(part, ast.Call) else getattr(part, "decorator_list", ()):
            if isinstance(function, ast.Attribute) and isinstance(function.value, ast.Call):
                found.add(f"{ast.unparse(function.value.func)}().{function.attr}")
            elif isinstance(function, PATHS):
                found.update(path_of(function)[:2])
    return found


def filled(parts: Iterable[Any]) -> set[ast.Name]:
    """The names that some code changes a part of, like ``x[0] = 1``, or as a statement ``x.append(1)`` and ``f(x)``."""
    code = [*parts]
    needed = [part.target for part in code if isinstance(part, ast.AugAssign)]
    found = [part for part in code if isinstance(part, ast.Attribute | ast.Subscript) and part not in needed]
    found = [part for part in found if not isinstance(part.ctx, ast.Load)]
    for call in (part.value for part in code if isinstance(part, ast.Expr) and isinstance(part.value, ast.Call)):
        found += [*call.args, *([call.func.value] if isinstance(call.func, ast.Attribute) else ())]
    names = set[ast.Name]()
    for part in found:
        while isinstance(part, ast.Attribute | ast.Subscript):
            part = part.value
        names.update([part] if isinstance(part, ast.Name) else [])
    return names


def used_later(code: Any, with_global: bool = True) -> Iterator[ast.Name]:
    """The names from outside of the functions in some code that these use when they are called.

    ``with_global`` is whether that is also what a function in a function gets from the file by a ``global``.
    """
    parts: list[tuple[Any, set[str] | None]] = [(code, None)]  # each with the names of the functions that it is in
    while parts:
        node, own = parts.pop()
        inner = [*ast.iter_child_nodes(node)]
        if isinstance(node, (*FUNCTIONS, ast.Lambda)):
            body = node.body if isinstance(node.body, list) else [node.body]
            every = [*body, *inner_statements(body)]
            shared = {name for one in every if isinstance(one, ast.Global) for name in one.names}
            its = own_names(node).union(own or ()) - shared | (set() if with_global or node is code else shared)
            parts += [(part, its) for part in body]
            inner = [part for part in inner if part not in body]
        elif own is not None:
            used = node.target if isinstance(node, ast.AugAssign) else node
            is_set = used is node and isinstance(getattr(node, "ctx", None), ast.Store)
            if isinstance(used, ast.Name) and used.id not in own and not is_set:
                yield used
        if own is not None and (loops := getattr(node, "generators", ())):  # the names of these are their own
            own = own.union(name.id for one in loops for name in ast.walk(one.target) if isinstance(name, ast.Name))
        parts += [(part, own) for part in inner]


def set_first(function: Any) -> set[str]:
    """The names of the file that a function gives a value before it uses them."""
    code = [*function.body, *inner_statements(function.body)]
    names = {name for node in code if isinstance(node, ast.Global) for name in node.names}
    flow = _Flow()
    flow.follow([node for node in function.body if not isinstance(node, ast.Global)] if names else [])
    return names - flow.needs.keys()


def used_unset(function: Any, with_room: Collection[Any] = ()) -> Iterator[ast.Name]:
    """The names that a function uses where they can be without a value in it, also through the functions in it.

    ``with_room`` are declarations that are enough to use something, like the one of a C array.
    """
    code = [*function.body, *inner_statements(function.body)]
    names: dict[Any, str] = {node: node.name for node in code if isinstance(node, DEFINITIONS)}
    names |= {node.value: name for node in code if targets(node) and isinstance(node.value, ast.Lambda)
              for name in set_by(node)}  # fmt: skip
    lambdas = [part for part in ast.walk(function) if isinstance(part, ast.Lambda)]
    flow = _Flow(names_set(function.args), is_strict=True)
    flow.with_room = with_room
    for one in {*names, *lambdas}:
        flow.later.setdefault(names.get(one, one), []).extend(used_later(ast.Module([one], []), with_global=False))
    flow.follow(function.body)
    for name, users in flow.needs.items():
        parts = [part for user in users for part in _running(user)]
        changed = [part.target for part in parts if isinstance(part, ast.AugAssign)]
        for part in parts:
            if isinstance(part, ast.Name) and part.id == name:
                if part in changed or not isinstance(part.ctx, ast.Store):
                    yield part


def _set_by_one(node: Any, with_declared: bool = True) -> set[str]:
    """What a statement sets, with the plain names in its blocks."""
    names = () if isinstance(node, (*DEFINITIONS, *SCOPES)) else names_set(node, with_declared)
    return bound_by(node).union(names, (path_of(target)[-1] for target in _changed_by(node)))


def _changed_by(node: Any) -> list[ast.expr]:
    """What an assignment gives a value."""
    if isinstance(node, ast.AugAssign):
        return [node.target]
    return [] if is_declaration(node) else single_targets(node)


def _addressed(parts: Iterable[Any]) -> list[Any]:
    """What some Cython has the address of, like ``&x``. With that, a call can give it a value."""
    of = [part.right for part in parts if isinstance(part, ast.BinOp) and ADDRESS.match(getattr(part.left, "id", ""))]
    return [part for part in of if isinstance(part, PATHS)]


def _only_read(part: Any) -> list[Any]:
    """What a part of some code only reads, like the ``globals()`` in ``[name for name in globals()]``."""
    match part:
        case ast.Call(func=ast.Name(id=name), args=values) if name in _READS:
            return values
        case ast.Compare(comparators=values):
            return values
        case ast.Attribute(value=value, attr=name) if name in _READS:
            return [value]
        case ast.Dict(keys=keys, values=values):
            return [value for key, value in zip(keys, values) if key is None]
        case ast.Subscript(value=value, ctx=ast.Load()) | ast.keyword(arg=None, value=value):
            return [value]
        case ast.For(iter=value) | ast.comprehension(iter=value) | ast.BinOp(op=ast.Mod(), right=value):
            return [value]
    return []


def _running(node: Any, with_types: bool = True, always: bool = False) -> Iterator[Any]:
    """All parts of a statement that run with it, or those that ``always`` do. What is in a function runs later."""
    parts = [node]
    while parts:
        part = parts.pop()
        yield part
        if isinstance(part, (*FUNCTIONS, ast.Lambda)):
            parts += [*getattr(part, "decorator_list", ()), part.args]
            parts += filter(None, [getattr(part, "returns", None) if with_types else None])
            continue
        if always and (first := _first_of(part)) is not None:
            parts += first
            continue
        type_ = None if with_types else getattr(part, "annotation", None)
        parts += [inner for inner in ast.iter_child_nodes(part) if inner is not type_]


def _first_of(node: Any) -> list[Any] | None:
    """The parts that always run, of code that can go on without the others. None if it's all of them."""
    match node:
        case ast.If() | ast.While() | ast.IfExp():
            return [node.test]
        case ast.For() | ast.AsyncFor():
            return [node.iter]
        case ast.With() | ast.AsyncWith() if catches(node):
            return node.items
        case ast.Match():
            return [node.subject]
        case ast.BoolOp():
            return node.values[:1]
        case ast.Try() | ast.TryStar():
            return []
    return [node.generators[0].iter] if hasattr(node, "generators") else None


def _used_by(running: Iterable[Any]) -> Iterator[Path]:
    """The names, attributes and items that some code uses. What stands in for Cython isn't one."""
    parts = list(running)
    own = [name.id for part in parts if isinstance(part, ast.comprehension) for name in ast.walk(part.target)
           if isinstance(name, ast.Name)]  # fmt: skip
    changed = [part.target for part in parts if isinstance(part, ast.AugAssign)]
    used = [part for part in parts if isinstance(part, PATHS) and not isinstance(getattr(part, "ctx", None), ast.Store)]
    return (path for path in map(path_of, [*used, *changed]) if path[0] not in own and not STAND_IN.match(path[0]))


class _Flow:
    """Goes through code the way that it runs, to see what it uses before it sets that.

    The code of an ``except`` or ``finally`` can use what the ``try`` sets. If it ``is_strict``, it can't, because an
    error can come from anywhere in there.
    """

    def __init__(self, done: Iterable[str] = (), outer: _Flow | None = None, is_strict: bool = False):
        self.is_strict: bool = outer.is_strict if outer else is_strict
        self.with_room: Collection[Any] = outer.with_room if outer else ()  #: declarations that give a value
        self.done = set(done)  #: what has a value, whichever way the code went
        self.maybe: set[str] = outer.maybe if outer else set()  #: what can have a value
        self.needs: dict[str, list[Any]] = outer.needs if outer else {}  #: what is used where that isn't done, by what
        self.lacks: set[str] = outer.lacks if outer else set()  #: what is used where that can't have a value
        #: What functions use when they are called, by their names, and lambdas. It counts where these are used.
        self.later: dict[Any, list[ast.Name]] = outer.later if outer else {}
        self.breaks: list[set[str]] = outer.breaks if outer else []  #: what is done at each ``break`` of the loop

    def follow(self, block: list[Any]) -> None:
        for node in block:
            self._step(node)

    def _use(self, *code: Any) -> None:
        for node in filter(None, code):
            named = [part.target for part in _running(node) if isinstance(part, ast.NamedExpr)]
            self._set(target.id for target in named if isinstance(target, ast.Name))  # an edit can put other code there
            parts = [*_running(node, with_types=False)]
            addressed = _addressed(parts)
            used = [*_used_by(part for part in parts if part not in addressed)]
            for path in used:
                if self.done.isdisjoint(path):
                    self.needs.setdefault(path[-1], []).append(node)
            self.lacks.update(path[-1] for path in used if self.done.union(self.maybe).isdisjoint(path))
            left = {*(path[-1] for path in used), *_running(node)} & self.later.keys()
            seen = {*left}
            while left:
                for name in self.later[left.pop()]:
                    if name.id not in self.done:
                        self.needs.setdefault(name.id, []).append(name)
                    if name.id in self.later and name.id not in seen:  # one that calls another one
                        left.add(name.id)
                        seen.add(name.id)
            self._set(path_of(part)[-1] for part in addressed)

    def _set(self, names: Iterable[str]) -> None:
        there = [*names]
        self.done.update(there)
        self.maybe.update(there)

    def _inside(self, block: list[Any], given: Iterable[str] = (), *header: Any) -> set[str] | None:
        """Go through a block, where some more names have a value. ``header`` is code that runs first.

        Returns what has a value after it, None if nothing runs after it.
        """
        inner = _Flow(self.done, self)
        inner._set(given)
        inner._use(*header)
        inner.follow(block)
        return None if any(map(leaves, block)) else inner.done

    def _one_of(self, *ends: set[str] | None) -> None:
        """Go on below some blocks, of which one has run."""
        if there := [end for end in ends if end is not None]:
            self.done = set.intersection(*there)

    def _loop(self, node: Any, given: Iterable[str] = (), is_endless: bool = False) -> None:
        """Go through a loop. It ends at a ``break``, or with its ``else`` if it isn't endless."""
        around, self.breaks = self.breaks, []
        self._inside(node.body, given)
        ends, self.breaks = self.breaks, around
        self._one_of(*ends, *([] if is_endless else [self._inside(node.orelse)]))

    def _step(self, node: Any) -> None:
        match node:
            case ast.If():
                self._use(node.test)
                self._one_of(self._inside(node.body), self._inside(node.orelse))
            case ast.For() | ast.AsyncFor():
                self._use(node.iter)
                if any(not isinstance(item, ast.Starred) for item in getattr(node.iter, "elts", ())):
                    self._set(names_set(node.target))  # it always has something to go through
                self._loop(node, names_set(node.target))
            case ast.While():
                self._use(node.test)
                self._loop(node, is_endless=isinstance(node.test, ast.Constant) and bool(node.test.value))
            case ast.Break():
                self.breaks.append({*self.done})
            case ast.With() | ast.AsyncWith():
                for item in node.items:
                    self._use(item.context_expr)
                    self._set(names_set(item))
                if catches(node):
                    self._inside(node.body)
                else:
                    self.follow(node.body)
            case ast.Try() | ast.TryStar():
                before, there = {*self.done}, set[str]()
                if not self.is_strict:
                    there = {name for inner in node.body for name in (*bound_by(inner), *names_set(inner))}
                ends = [self._inside([*node.body, *node.orelse])]
                for one in node.handlers:  # it doesn't have its name any more below it
                    end = self._inside(one.body, there.union(filter(None, [one.name])), one.type)
                    ends.append(None if end is None else end - {one.name})
                self._one_of(*ends)
                after, self.done = self.done, before if self.is_strict else self.done
                self.done = after | ((self._inside(node.finalbody, there) or set()) - there)
            case ast.Match():
                self._use(node.subject)
                ends = [self._inside(one.body, names_set(one.pattern), one.pattern, one.guard) for one in node.cases]
                self._one_of(*ends, *([] if any(map(takes_every_case, node.cases)) else [self.done]))
            case ast.ClassDef():
                self._use(*node.decorator_list, *node.bases, *node.keywords)
                self._inside(node.body)
                self._set(bound_by(node))
            case ast.AnnAssign(value=None):
                self._set(set_by(node) if node in self.with_room or has_value(node) else ())
            case _:
                self._use(node)
                self._set(node.names if isinstance(node, SCOPES) else _set_by_one(node))
