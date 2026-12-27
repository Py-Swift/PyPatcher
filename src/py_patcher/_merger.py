"""Merges a block of a patch into one of the original."""

from __future__ import annotations

import ast
import copy
import re
from collections.abc import Collection, Iterator, Sequence
from itertools import pairwise, permutations
from typing import Any, NamedTuple

from ._arms import place_for_arm, takes_all
from ._edits import Place, neighbours
from ._errors import PatchError, in_lines
from ._lookup import Lookup
from ._match import fits
from ._patchfile import PatchFile
from ._places import Places
from ._python import Python
from ._statements import (
    FUNCTIONS,
    SCOPES,
    TRY,
    WITH_BLOCKS,
    bound_by,
    branches,
    definitions,
    expressions,
    groups,
    has_hole,
    imports_like,
    inner_statements,
    is_overload,
    is_same_arm,
    key_of,
    leaves,
    levels,
    names_set,
    outer_statements,
    set_by,
    targets,
)
from ._steps import Steps
from ._tree import DEFINITIONS, after_docstring, blocks, hole, import_source, is_lazy, is_text, line_of, parameters
from ._undone import Undone


class Merger:
    """Merges the statements that a patch has for a block, one after the other."""

    def __init__(
        self,
        patch: PatchFile,
        nodes: Sequence[Any],
        place: Place,
        names: Collection[str] = (),
        own: Collection[str] = (),
        known: Collection[str] = (),
    ):
        self.patch = patch
        self.nodes = nodes
        self.place = place
        self.names = names  #: those that have a meaning in the block
        self.own = own  #: the same for those of the class that it is in, which functions in there can't use
        self.original = place.original
        self.block: list[Any] = place.node.body
        self.steps = Steps(place, nodes, known)
        self.lookup = Lookup(self.steps, patch, place.name)
        runs = next((at for at, node in enumerate(nodes) if patch.runs(node)), len(nodes))
        #: The imports that the patch has other code above. That can be there to run before them.
        self.late_imports = [node for node in nodes[runs:] if import_source(node)]
        self.removed: list[str] = []  #: the functions and classes that the patch has removed

    def run(self) -> None:
        block = self.block
        if self.nodes and is_text(self.nodes[0]) and isinstance(self.place.node, DEFINITIONS):
            self._set_text(self.nodes[0], block)
        node: Any = None
        try:
            for group in self._in_turn():
                node = group[0]
                before = list(block)
                self._merge(group)
                self.steps.keep_up(before)
            self.steps.sort()
            Places(self.steps).put_in()
            if self.place.scope is None:
                self._check_declarations()
                Undone(self.place.node, self.original).check()
        except PatchError as error:
            error.locate(self.patch.name, node.lineno)
            raise
        if isinstance(self.place.node, FUNCTIONS) and any(map(self.original.is_added, block)):
            says = [node for node in block if isinstance(node, SCOPES)]  # has to be above all that uses the name
            start = after_docstring(block)
            block[start:] = [*says, *(node for node in block[start:] if node not in says)]

    def _in_turn(self) -> list[list[Any]]:
        """The statements of the patch in the order to merge them, ``@overload`` variants together.

        A function is found by the name that it has in the file. So what changes or removes it comes before
        a ``rename()``, and a new one with that name after all of these.
        """
        found = list(groups([*self.nodes]))
        same: dict[str, list[int]] = {}
        for at, (node, *_) in enumerate(found):
            if isinstance(node, DEFINITIONS):
                same.setdefault(node.name, []).append(at)
        for places in same.values():
            for at, group in zip(places, sorted([found[at] for at in places], key=self._turn)):
                found[at] = group
        return found

    def _turn(self, group: list[Any]) -> int:
        markers = {self.patch.marker(decorator) for decorator in group[0].decorator_list}
        if not markers & {"modify", "merge", "remove"}:
            return 2
        return int(any(self.patch.edit_of(inner) == "rename" for inner in group[0].body))

    def _merge(self, group: list[Any]) -> None:
        node = group[0]
        if isinstance(node, DEFINITIONS):
            self._definition(group)
        elif is_text(node) or isinstance(node, ast.Pass):
            pass
        elif hole(node):
            self._rest(node)
        elif self.patch.edit_of(node):
            self._edit(node)
        elif isinstance(node, ast.Import | ast.ImportFrom):
            self._import(node)
        elif isinstance(node, SCOPES):
            self._scope(node)
        else:
            self._statement(node)

    def _inside(self, nodes: Sequence[Any], block: list[Any], known: Collection[str]) -> None:
        """Merge a block that is in this one, like that of an ``if``. ``known`` are the names with a value there."""
        Merger(self.patch, nodes, self.place.inside(block), self.names, self.own, known).run()

    def _set_text(self, node: Any, block: list[Any]) -> None:
        """Give a block the docstring that it has in the patch."""
        if not block or fits(node, block[0]) is None:
            block[: after_docstring(block)] = self._new([node])

    def _new(self, nodes: Sequence[Any]) -> list[Any]:
        """A copy of code from the patch, to go into the original."""
        new = self.patch.new([*nodes], self.names, self.own)
        self.original.new.update(part for node in new for part in ast.walk(node))
        for node, copied in zip(nodes, new):  # both have the same shape, but the copy has no lines any more
            statements = ([part for part in ast.walk(one) if isinstance(part, ast.stmt)] for one in (node, copied))
            self.original.placed.update({its: mine.lineno for mine, its in zip(*statements)})
        return new

    def _rest(self, node: Any) -> None:
        above = [other for other in self.nodes[: self.nodes.index(node)] if self.patch.runs(other)]
        if above and leaves(above[-1]):
            said = self.original.language.header(above[-1])
            raise PatchError(f"`...` is the code that is there, and that would never run below `{said}`")
        self.steps.rest(node)

    def _edit(self, node: Any) -> None:
        """Run a call like ``replace("a", "b")``."""
        name = self.patch.edit_of(node) or ""
        if name in ("add_file", "remove_file"):
            raise PatchError(f"{name}() is for the whole file, so it can't be in a function, class or block")
        if not hasattr(self.place, name):
            raise PatchError(f"{name} goes on top of a function or class, as @{name}")
        around = self.place.edit(name, self.patch.arguments(node.value, name))
        self.lookup.reset()
        if around:
            self.steps.edited(node, *around)

    # MARK: - Functions and classes

    def _definition(self, group: list[Any]) -> None:
        marker = self.patch.take_marker(group)
        node, steps = group[0], self.steps
        for one in group:
            steps.changed(one)
        key = key_of(node)
        found = self._definitions(node, key, marker)
        if not found and node.name == "_" and marker not in ("add", None):
            found = self._nameless(node, key)
        if marker is None and self.original.language.is_declaration(node):  # in C++ there can be more with this name
            if same := [old for old in self.block if fits(node, old) is not None]:
                steps.found(node, same[0])
                return
        lines = in_lines([old.lineno for _, nodes in found for old in nodes])
        if marker == "add" and found:
            raise PatchError(f"`{key}` is there already, in {lines}. Use @override, or insert_after() to have both")
        if marker is None and any(isinstance(one, ast.ClassDef) for _, nodes in found for one in (node, *nodes)):
            raise PatchError(f"`{key}` is there already, in {lines}. Use @merge to change it, @override to replace it")
        if marker in ("override", None) and not found:  # `x = partial(y)` can become a function
            last = next((old for old in reversed(self.block) if key in steps.effects(old).sets), None)
            if last and set_by(last) == {key} and not self.original.is_added(last):
                found = [(self.block, [last])]
                self.lookup.reset()
        if marker == "add" or (marker is None and not found):
            steps.add(node, self._new(group))
            return
        if not found and marker == "remove" and node.name in self.removed:  # a setter, gone with its property
            return
        if not found and key in self.removed:
            raise PatchError(f"this patch removes `{key}` too. Make all changes in one of them")
        if not found:
            raise PatchError(f"there is no `{key}` in {self.place.name}{self._elsewhere(node, key)}")
        for block, nodes in found:
            self._check_is_one(group, key, marker, block, nodes)
            if marker not in ("merge", "modify") and (said := list(filter(None, map(self.original.said.get, nodes)))):
                done = "removes" if marker == "remove" else "replaces"
                raise PatchError(
                    f"line {said[0]} of the patch changes `{key}`, and this {done} it. Make all changes in one of them"
                )
        if marker in ("merge", "modify"):
            if len(found) > 1:
                raise PatchError(f"`{key}` is in {lines}. Write the `if` or `try` around one of them in the patch too")
            self._merge_definition(group, *found[0])
        elif marker == "remove":
            self._remove(node, key, found)
        else:
            self._check_header(node)
            for block, nodes in found:
                new = self._new(group)
                for one in new:
                    one.lineno = nodes[0].lineno
                at = block.index(nodes[0])
                block[:] = [*block[:at], *new, *(old for old in block[at:] if old not in nodes)]
                steps.found(node, *outer_statements(self.block, block, new))

    def _definitions(self, node: Any, key: str, marker: str | None) -> list[tuple[list[Any], list[Any]]]:
        """The blocks that have a function or class, with the nodes for it."""
        is_declaration = self.original.language.is_declaration
        found = []
        for block, nodes in definitions(self.block, key):
            nodes = [old for old in nodes if not self.original.is_added(old)]
            if marker != "remove":  # that takes the declaration along
                nodes = [old for old in nodes if is_declaration(old) == is_declaration(node)]
            if any(map(self.original.is_replaced, nodes)):
                if marker is None:  # there are two in the patch
                    continue
                raise PatchError(f"this patch has `{key}` more than once. Make all changes in one of them")
            if nodes:
                found.append((block, nodes))
        if marker != "remove" and found and found[0][0] is self.block:  # it takes the place of those above it
            last = self.block.index(found[0][1][-1])
            below = [there for there in found[1:] if self.block.index(outer_statements(self.block, *there)[0]) > last]
            found = [found[0], *below]
        return found

    def _nameless(self, node: Any, key: str) -> list[tuple[list[Any], list[Any]]]:
        """The same for a function called ``_`` with less in its header than it has in the file."""
        outside: list[Any] = [ast.Module(self.block, []), *inner_statements(self.block)]
        around = [one for one in outside if not isinstance(one, DEFINITIONS)]
        there = [(block, old) for one in around for block in blocks(one) for old in block
                 if isinstance(old, FUNCTIONS) and old.name == "_"]  # fmt: skip
        fitting = [(block, old) for block, old in there if _is_short_for(node, old)]
        if len(fitting) == 1:
            return [(block, [old]) for block, old in fitting]
        if not there:
            return []
        message = f"it isn't clear which `{key}` this is" if fitting else f"there is no `{key}` in {self.place.name}"
        said = " and ".join(f"`{key_of(old)}` in {in_lines([old.lineno])}" for _, old in fitting or there)
        raise PatchError(f"{message}. There is {said}. Write the decorators and parameters like that")

    def _check_is_one(self, group: list[Any], key: str, marker: str | None, block: list[Any], nodes: list[Any]) -> None:
        """Raise an error if it isn't clear that a function of the patch is the one that is there."""
        is_declaration = self.original.language.is_declaration
        node = group[0]
        where = in_lines([old.lineno for old in nodes])
        pairs = [(old, new) for old, new in pairwise(nodes) if is_declaration(old) == is_declaration(new)]
        if not all(is_overload(old) for old, _ in pairs):
            raise PatchError(f"there is more than one `{key}`, in {where}. Use replace() or remove() on one")
        if all(map(is_overload, group)) and marker not in ("merge", "modify"):
            self._check_are_all_variants(group, key, marker, nodes)
        parts = [old for old in block if isinstance(old, FUNCTIONS) and key_of(old).startswith(f"{key}.")]
        if not parts or marker == "remove" or not all(isinstance(one, FUNCTIONS) for one in (node, nodes[-1])):
            return
        count = [sum(isinstance(part, ast.arg) for part in ast.walk(one.args)) for one in (node, nodes[-1])]
        is_merged = marker in ("merge", "modify")
        if not (count[0] in (0, count[1]) if is_merged else node.decorator_list):
            raise PatchError(
                f"`{key}` is a property, in {in_lines([old.lineno for old in (*nodes, *parts)])}. Write the decorator "
                f"of the part that this is about in the patch too, like `@{key_of(parts[0])}`"
            )

    def _check_are_all_variants(self, group: list[Any], key: str, marker: str | None, nodes: list[Any]) -> None:
        """Raise an error if the patch has ``@overload`` variants, and not all that there have to be."""
        where = in_lines([old.lineno for old in nodes])
        is_stub = len(nodes) == 1 and hole(nodes[0].body[-1]) and marker == "override"
        if not is_overload(nodes[-1]) and not (is_stub and len(group) > 1):
            raise PatchError(
                f"the patch only has @overload variants of `{key}`, and the function itself is in "
                f"{in_lines([nodes[-1].lineno])}. Write that in the patch too, or use replace() on a variant"
            )
        mine = [ast.dump(one.args) for one in group]
        if is_overload(nodes[-1]) and (len(group) == 1 or marker != "override"):
            if any(ast.dump(old.args) not in mine for old in nodes):
                raise PatchError(
                    f"the file has other @overload variants of `{key}`, in {where}. Use @override with all that there "
                    "should be, or replace(), remove() or insert_after() for one of them"
                )

    def _remove(self, node: Any, key: str, found: list[tuple[list[Any], list[Any]]]) -> None:
        for block, nodes in found:
            if "." not in key and node.name != "_":  # a property goes with its setter
                nodes = [old for old in block if isinstance(old, DEFINITIONS) and old.name == key]
                nodes = [old for old in nodes if not self.original.is_added(old)]
                self.removed.append(key)
            around = neighbours(self.block, *outer_statements(self.block, block, nodes))
            block[:] = [old for old in block if old not in nodes]
            self.steps.edited(node, *around)
        self.lookup.reset()

    def _merge_definition(self, group: list[Any], block: list[Any], nodes: list[Any]) -> None:
        node, old = group[0], nodes[-1]
        if len(group) > 1 or is_overload(node) or is_overload(old):
            raise PatchError("only one function can be merged, not its @overload variants")
        if isinstance(node, ast.ClassDef) != isinstance(old, ast.ClassDef):
            raise PatchError(f"`{old.name}` is a {'class' if isinstance(old, ast.ClassDef) else 'function'}")
        new = self._with_header(node, old)
        block[block.index(old)] = new
        self.original.said[new] = node.lineno
        place = Place(new, (*self.place.path, key_of(node)), self.original, siblings=block)
        own = {*names_set(old), *names_set(node)}
        if isinstance(new, FUNCTIONS):
            known = {part.arg for part in ast.walk(new.args) if isinstance(part, ast.arg)}
            code = inner_statements([ast.Module([*new.body, *node.body], [])])
            known.update(name for inner in code if isinstance(inner, SCOPES) for name in inner.names)
            Merger(self.patch, node.body, place, {*self.names, *own}, own, known).run()
        else:  # what isn't set in the class is from the outside
            Merger(self.patch, node.body, place, self.names, own, self.names).run()
        self.steps.found(node, *outer_statements(self.block, block, [new]))

    def _check_header(self, node: Any) -> None:
        """Raise an error for a ``...`` in the header of a function or class that takes the place of another one."""
        parts = [*node.decorator_list, *getattr(node, "bases", ()), getattr(node, "returns", None)]
        parts += [keyword.value for keyword in getattr(node, "keywords", ())]
        if any(has_hole(part) for part in parts if part):
            marker = "@merge" if isinstance(node, ast.ClassDef) else "@modify"
            raise PatchError(
                f"`...` stands for what is there, but this replaces all of `{node.name}`. Use {marker} to change a part"
            )

    def _with_header(self, node: Any, old: Any) -> Any:
        """The original function or class with the header it has in the patch. What the patch leaves out stays."""
        header = copy.copy(node)
        header.body = []
        new = self._new([header])[0]
        self._decorate(new, old)
        if getattr(new, "type_params", None):
            old.type_params = new.type_params
        language = self.original.language
        if isinstance(new, ast.ClassDef):
            named = [ast.dump(base) for base in new.bases]
            others = [base for base in old.bases if ast.dump(base) not in named]
            bases = [base for one in new.bases for base in (others if hole(one) else [one])]
            if bases and not _is_same(bases, old.bases):
                old.bases = bases
            keywords = {keyword.arg: keyword for keyword in old.keywords if keyword.arg}
            for keyword in new.keywords:
                there = keywords.get(keyword.arg)
                if hole(keyword.value) and not there:
                    raise self._nothing_there(f"{keyword.arg}=...", old)
                if there and not hole(keyword.value):
                    there.value = language.merged(keyword.value, there.value)
            known = [keyword.arg or ast.dump(keyword) for keyword in old.keywords]
            old.keywords += [keyword for keyword in new.keywords if (keyword.arg or ast.dump(keyword)) not in known]
            return old
        if any(ast.iter_child_nodes(new.args)):
            self._keep_parameters(new, old)
            if not _is_same([new.args], [old.args]):
                old.args = new.args
        if hole(new.returns):
            if not old.returns:
                raise self._nothing_there("-> ...", old)
        elif new.returns:
            old.returns = language.merged(new.returns, old.returns) if old.returns else new.returns
        if isinstance(new, ast.AsyncFunctionDef) and not isinstance(old, ast.AsyncFunctionDef):
            return ast.copy_location(ast.AsyncFunctionDef(**dict(ast.iter_fields(old))), old)
        return old

    def _nothing_there(self, code: str, old: Any) -> PatchError:
        return PatchError(
            f"`...` stands for what is there, and `{old.name}` has nothing for `{code}`, in {in_lines([old.lineno])}"
        )

    def _keep_parameters(self, new: Any, old: Any) -> None:
        """Put the old types and defaults of parameters in the place of ``...``."""
        mine, its = parameters(new), parameters(old)
        # In a stub it is real code.
        is_stub = bool(old.body and hole(old.body[-1])) or any(default and hole(default) for _, default in its.values())
        for name, (parameter, default) in mine.items():
            there, value = its.get(name, (None, None))
            if hole(parameter.annotation):
                if not (there and there.annotation):
                    raise self._nothing_there(f"{name}: ...", old)
                parameter.annotation = there.annotation
            if default and hole(default) and not value and not is_stub:
                raise self._nothing_there(f"{name}=...", old)
            if default and hole(default) and value:
                for defaults in new.args.defaults, new.args.kw_defaults:
                    defaults[:] = [value if other is default else other for other in defaults]

    def _decorate(self, new: Any, old: Any) -> None:
        """Give a function or class the decorators that it has in the patch, if there are any.

        One that tells it from others, like ``@x.setter``, says nothing about the rest.
        """
        if new.name == "_" and isinstance(new, FUNCTIONS):  # all of them do that
            return
        there = list(old.decorator_list)
        decorators = []
        for decorator in new.decorator_list:
            same = next((other for other in there if fits(decorator, other) is not None), None)
            if same is None and has_hole(decorator):
                said = self.original.language.unparse(decorator)
                raise PatchError(f"there is no `@{said}` on `{old.name}`")
            decorators.append(same or decorator)
        if decorators and [ast.unparse(decorator) for decorator in decorators] != [key_of(new)]:
            old.decorator_list = decorators

    def _elsewhere(self, node: Any, key: str) -> str:
        """For a function or class that isn't where a patch has it: where there is one."""
        every: list[Any] = [*ast.walk(self.original.tree)]
        nodes = [old for old in every if isinstance(old, DEFINITIONS) and key_of(old) == key]
        nodes = [old for old in nodes if not self.original.is_added(old)]
        if not nodes:
            lines = [old.lineno for old in every if key in bound_by(old)]
            return f". It is set in {in_lines(lines)}" if any(lines) else ""
        lines = in_lines([old.lineno for old in nodes])
        is_declared = self.original.language.is_declaration(node)
        if any(self.original.language.is_declaration(old) == is_declared for old in nodes):
            return f". There is one in {lines}"
        return f", just one {'with' if is_declared else 'without'} a body in {lines}"

    # MARK: - Statements

    def _statement(self, node: Any) -> None:
        """Merge a statement with the one in the original that it is about, or add it."""
        originals = self.lookup.originals_of(node)
        if not originals:
            self.lookup.check_is_new(node)
            self.steps.add(node, self._new([node]))
            return
        if len(originals) > 1:
            self.steps.found_one_of(node, originals, self.lookup.more_than_once(node, originals))
            return
        new = old = originals[0]
        is_changed = bool(targets(node) and node.value) and not hole(node.value) and fits(node, old) is None
        if isinstance(node, ast.If):
            new = self._merged_if(node, old)
        elif isinstance(node, WITH_BLOCKS):
            self._merge_blocks(node, old)
        elif targets(node):
            new = self._merged_assignment(node, old)
        elif isinstance(node, ast.Return):
            self._merge_return(node, old)
        self.block[self.block.index(old)] = new
        self.original.said[new] = node.lineno
        self.original.placed.pop(new, None)
        types = [ast.dump(one.annotation) if isinstance(one, ast.AnnAssign) else "" for one in (new, old)]
        if is_changed and types[0] in ("", types[1]):  # another type is never in vain
            self.original.placed[new] = node.lineno
        self.lookup.matched(node, old)
        self.steps.found(node, new, is_changed=is_changed)

    def _merged_assignment(self, node: Any, old: Any) -> Any:
        """The assignment that takes the place of an old one. What the patch has a ``...`` for stays."""
        is_a_type = isinstance(node, ast.AnnAssign) and (node.value is None or bool(hole(node.value)))
        if fits(node, old) is not None or (hole(node.value) and not is_a_type):
            return old
        self._check_holes(node, old)
        [new] = self._new([node])
        is_same = list(map(ast.dump, targets(old))) == list(map(ast.dump, targets(node)))
        if more := sorted(set_by(old) - set_by(node)):
            raise PatchError(f"{in_lines([old.lineno])} of the file sets `{', '.join(more)}` too. Use replace() on it")
        if is_a_type and not is_same:
            said = self.original.language.header(old)
            raise PatchError(f"{in_lines([old.lineno])} of the file is `{said}`. Use replace() on it")
        if isinstance(new, ast.AnnAssign) and isinstance(old, ast.AnnAssign):
            new.annotation = self.original.language.merged(new.annotation, old.annotation)
        if is_a_type:
            new.value = old.value
        elif is_same and isinstance(old, ast.AnnAssign) and isinstance(new, ast.Assign):
            old.value = new.value  # it keeps its type
            return old
        new.lineno, new.end_lineno = old.lineno, old.end_lineno
        return new

    def _merge_return(self, node: ast.Return, old: ast.Return) -> None:
        if fits(node, old) is None:
            self._check_holes(node, old)
            old.value = self._new([node])[0].value

    def _check_holes(self, node: Any, old: Any) -> None:
        """Raise an error for a ``...`` in a new value. It isn't clear what of the old one it stands for."""
        parts = [part for part in expressions(node) if not hole(part)]
        if any(map(has_hole, parts)):
            said, there = map(self.original.language.header, (node, old))
            raise PatchError(
                f"`...` stands for what is there, but `{said}` doesn't fit `{there}` in {in_lines([old.lineno])}. "
                "Use replace() to change a part of that"
            )

    def _check_declarations(self) -> None:
        """Raise an error if the patch declares a C variable that is there already, inside or outside of a block."""
        there: dict[str, list[_Declaration]] = {}
        for one in _declarations(self.block, self.original.language):
            for name in set_by(one.node):
                there.setdefault(name, []).append(one)
        for name, every in there.items():
            for new, old in permutations(every, 2):
                if new.node in self.original.new and old.node not in self.original.new and new.is_with(old):
                    nodes = [node for one in self.nodes for node in ast.walk(one)]
                    lines = [node.lineno for node in nodes if isinstance(node, ast.AnnAssign) and name in set_by(node)]
                    where = in_lines([old.node.lineno])
                    message = f"`{name}` is declared already, in {where}. Write it in the same block in the patch too"
                    raise PatchError(message, line=next(iter(lines), None))

    # MARK: Blocks

    def _merged_if(self, node: ast.If, old: ast.If) -> ast.If:
        mine, other = branches(node)
        mine = [copy.copy(branch) for branch in mine]
        for branch in mine:
            branch.orelse = []
        ways = levels(old)
        counts = [sum(any(is_same_arm(branch, arm) for arm in arms) for branch in mine) for arms, _ in ways]
        arms, orelse = ways[counts.index(max(counts))]
        # An `if` in the `else` of the patch can be an `elif` in the file. The code above it has to run before its test.
        tests = [inner for inner in other if isinstance(inner, ast.If)]
        starts = [at for at, arm in enumerate(arms) if at and any(is_same_arm(inner, arm) for inner in tests)]
        if starts and not any(is_same_arm(branch, arm) for branch in mine for arm in arms[starts[0] :]):
            arms, orelse = arms[: starts[0]], [_chained(arms[starts[0] :], orelse, old.col_offset + 1)]
        known = self.steps.known_inside(node, old)
        self._merge_arms(mine, arms, known)
        self._inside(other, orelse, known)
        return _chained(arms, orelse, old.col_offset)

    def _merge_blocks(self, node: Any, old: Any) -> None:
        """Merge a ``for``, ``while``, ``with``, ``try`` or ``match``."""
        headers = [getattr(old, "target", None), *getattr(old, "items", ())]
        known = self.steps.known_inside(node, old, [name for one in headers if one for name in names_set(one)])
        tried = [name for one in (node, old) if isinstance(one, TRY) for name in names_set(ast.Module(one.body, []))]
        for field in ("handlers", "cases"):
            self._merge_arms(getattr(node, field, []), getattr(old, field, []), known.union(tried))
        for field in ("body", "orelse", "finalbody"):
            if new := getattr(node, field, None):
                block = getattr(old, field)
                before = block[0] if block and is_text(block[0]) else None
                if is_text(new[0]) and self.original.language.has_text(old):
                    self._set_text(new[0], block)
                self._inside(new, block, known if field == "body" else known.union(tried))
                if before and before not in block:
                    self._check_c_code(before, block, old)

    def _check_c_code(self, before: Any, block: list[Any], old: Any) -> None:
        """Raise an error if the C code of a block had something that the block still declares, and doesn't have it now.

        Then the patch means one more block, and not another version of this one.
        """
        was, now = ({*re.findall(r"\w+", self.original.language.unparse(text))} for text in (before, block[0]))
        if lost := sorted((was - now).intersection(*[set().union(*map(bound_by, block))])):
            raise PatchError(
                f"the C code of `{self.original.language.header(old)}` in {in_lines([old.lineno])} has `{lost[0]}` in "
                "it, and the one in the patch hasn't. Write that too, or use insert_after() to have one more block"
            )

    def _merge_arms(self, patch: list[Any], arms: list[Any], known: Collection[str]) -> None:
        """Merge the branches of an ``if``, or the ``except`` or ``case`` blocks."""
        found = [[arm for arm in arms if is_same_arm(mine, arm)] for mine in patch]
        place: int | None = None  # below what the patch has above, None if nothing of that is there
        for at, (mine, there) in enumerate(zip(patch, found)):
            is_elif = isinstance(mine, ast.If) and at > 0
            said = "el" * is_elif + self.original.language.header(mine)
            try:
                if len(there) > 1:
                    where = in_lines([arm.body[0].lineno for arm in there])
                    raise PatchError(
                        f"more than one block has this header, with {where} in it. Use replace() or insert_after()"
                    )
                if there:
                    if place is not None and arms.index(there[0]) < place:
                        raise PatchError(f"`{said}` is further up in the file, in {in_lines([line_of(there[0])])}")
                    self._merge_arm(mine, there[0], known)
                    place = arms.index(there[0]) + 1
                    continue
                self.lookup.check_is_new(mine, said)
                [new] = self._new([mine])
                following = next((arms.index(others[0]) for others in found[at:] if others), None)
                place = place_for_arm(arms, new, following if place is None else place)
                if above := [arm for arm in arms[:place] if takes_all(arm, new)]:
                    header = self.original.language.header(above[0])
                    raise PatchError(f"`{said}` would never run below `{header}`")
                arms.insert(place, new)
                place += 1
            except PatchError as error:
                error.locate(self.patch.name, line_of(mine))
                raise

    def _merge_arm(self, mine: Any, arm: Any, known: Collection[str]) -> None:
        names = [getattr(one, "name", None) for one in (mine, arm)]
        if all(names) and names[0] != names[1]:
            where = in_lines([arm.lineno])
            raise PatchError(f"the file calls it `{names[1]}`, in {where}. Write it like that in the patch too")
        own = names_set(getattr(arm, "pattern", None) or ast.Pass())
        self._inside(mine.body, arm.body, {*known, *own, *filter(None, names)})
        if names[0]:
            arm.name = names[0]

    # MARK: - Names from elsewhere

    def _scope(self, node: Any) -> None:
        """Merge a ``global`` or ``nonlocal``."""
        there = [old for old in self.block if type(old) is type(node) and {*old.names} & {*node.names}]
        known = [name for old in there for name in old.names]
        if names := [name for name in node.names if name not in known]:
            self.block.insert(after_docstring(self.block), type(node)(names=names, lineno=0, end_lineno=0))
        if there:
            self.steps.found(node, there[-1])

    def _import(self, node: Any) -> None:
        """Import what a block doesn't import yet."""
        there = imports_like(node, self.block)
        for old in there:
            self.original.said[old] = node.lineno
            if is_lazy(old) != is_lazy(node):
                self._make_lazy(node, old)
        known = [ast.dump(alias) for old in there for alias in old.names]
        is_late = node in self.late_imports and getattr(node, "module", None) != "__future__"
        if there:
            self.steps.found(node, there[-1], is_late=is_late)
        [new] = self._new([node])
        new.names = [alias for alias in new.names if ast.dump(alias) not in known]
        if new.names:
            self.steps.add(node, [new], is_late)

    def _make_lazy(self, node: Any, old: Any) -> None:
        """Import what the patch imports too the way that the patch does, now or when it's used."""
        names = [ast.dump(alias) for alias in node.names]
        if others := [alias for alias in old.names if ast.dump(alias) not in names]:
            rest = copy.copy(old)
            rest.names = others
            self.block.insert(self.block.index(old), rest)
            old.names = [alias for alias in old.names if ast.dump(alias) in names]
        old.is_lazy = int(is_lazy(node))


class _Declaration(NamedTuple):
    """A C variable, like that of a ``cdef int x``."""

    node: Any
    arms: dict[Any, int]  #: for every ``IF`` that it is in: which branch of that
    is_extern: bool

    def is_with(self, other: _Declaration) -> bool:
        """Whether there can't be both. In C there can, and only one branch of an ``IF`` is compiled."""
        are_apart = any(self.arms[node] != other.arms[node] for node in self.arms.keys() & other.arms.keys())
        return not are_apart and not (self.is_extern and other.is_extern)


def _declarations(
    block: list[Any], language: Python, arms: dict[Any, int] | None = None, is_extern: bool = False
) -> Iterator[_Declaration]:
    """The C variables that a file, class or function declares."""
    for node in block:
        if language.is_c_variable(node):
            yield _Declaration(node, arms or {}, is_extern)
        elif isinstance(node, ast.If | ast.With):
            for at, inner in enumerate(blocks(node)):
                within = {**(arms or {}), node: at}
                yield from _declarations(inner, language, within, is_extern or language.has_text(node))


def _chained(arms: list[ast.If], orelse: list[Any], column: int) -> ast.If:
    """The ``if`` with these branches. The columns tell an ``elif`` from an ``if`` in an ``else``."""
    for arm, following in pairwise(arms):
        arm.orelse = [following]
    arms[-1].orelse = orelse
    for arm in arms:
        arm.col_offset = column
    return arms[0]


def _is_same(new: list[Any], old: list[Any]) -> bool:
    return list(map(ast.dump, new)) == list(map(ast.dump, old))


def _is_short_for(node: Any, old: Any) -> bool:
    """Whether the header of a function can be that of another one, with things left out."""
    if any(all(fits(decorator, other) is None for other in old.decorator_list) for decorator in node.decorator_list):
        return False
    mine, its = parameters(node), parameters(old)
    is_same = list(mine) == list(its) and all(
        parameter.annotation is None or ast.dump(parameter) == ast.dump(its[name][0])
        for name, (parameter, _) in mine.items()
    )
    return not mine or is_same
