"""Applies a patch to a file. Both are read into trees, and the result is written from the changed tree."""

from __future__ import annotations

import ast
import codecs
import re
import sys
import warnings

from ._cython import Cython
from ._edits import Original, Place
from ._errors import PatchError, in_lines
from ._merger import Merger
from ._own import OwnNames
from ._patchfile import PatchFile
from ._python import Python
from ._statements import names_set
from ._tree import blocks, line_of


def patch_source(
    original: str | None,
    patch: str,
    *,
    original_name: str = "<original>",
    patch_name: str = "<patch>",
    cython: bool = False,
) -> str | None:
    """The code of a file with a patch applied to it. The names are for error messages.

    ``original`` is None if there is no such file, which is right for a patch with
    ``add_file()``. The result is None if there is no such file any more, because the
    patch has a ``remove_file()``. Raises PatchError if the patch doesn't fit the file.
    """
    return Patcher(original, patch, original_name, patch_name, cython).run()


class Patcher:
    """One patch file and the file it is for."""

    def __init__(
        self,
        original: str | None,
        patch: str,
        original_name: str = "<original>",
        patch_name: str = "<patch>",
        cython: bool = False,
    ):
        self.language = Cython() if cython else Python()
        patch = _clean(patch)
        self.patch = PatchFile(patch, patch_name, self.language)
        self.is_there = original is not None
        self.original_name = original_name
        is_read = not (self.patch.is_new_file or self.patch.is_removed)  # the code of a removed file doesn't matter
        self.text = _clean(original or "") if is_read else patch
        tree = self.language.read_file(self.text, original_name) if is_read else self.patch.tree
        self.original = Original(self.text, tree, self.language, is_stub=original_name.endswith(".pyi"))

    @property
    def is_empty(self) -> bool:
        """Whether the patch says nothing about the file."""
        return self.patch.is_empty and not self.language.merged_comments(self._comments(self.patch.lines), [])

    def run(self) -> str | None:
        """Change the tree of the original, and return its code. That is None if the patch removes the file."""
        limit = sys.getrecursionlimit()
        sys.setrecursionlimit(max(limit, 10_000))  # in a tree, a sum of 500 things is 500 levels deep
        try:
            with warnings.catch_warnings():
                warnings.simplefilter("ignore")
                tree = self.original.tree
                names = {*names_set(tree), *names_set(self.patch.tree)}
                self.patch.check_names(tree)
                self._check_is_there()
                if self.patch.is_removed:
                    return None
                if self.patch.is_new_file:
                    tree.body = self.patch.new(tree.body, names)
                else:
                    own_names = OwnNames(self.original)
                    Merger(self.patch, self.patch.tree.body, Place(tree, (), self.original), names).run()
                    own_names.check(self.patch.name)
                return self._written(tree)
        finally:
            sys.setrecursionlimit(limit)

    def _check_is_there(self) -> None:
        if self.patch.is_new_file and self.is_there:
            raise PatchError(f"{self.original_name} is there already, so add_file() can't add it", self.patch.name)
        if self.patch.is_removed and not self.is_there:
            raise PatchError(f"there is no {self.original_name}, so remove_file() can't remove it", self.patch.name)
        if not (self.patch.is_new_file or self.is_there):
            message = f"there is no {self.original_name} to patch. For a new file, write add_file() at the top level"
            raise PatchError(f"{message} of the patch", self.patch.name)

    def _written(self, tree: ast.Module) -> str:
        """The code for the changed tree. It has to say the same, and to be valid if the original is."""
        for node in ast.walk(tree):
            if getattr(node, "body", None) == [] and node is not tree:
                node.body = [ast.Pass()]  # type: ignore[attr-defined]
            if isinstance(node, ast.Try | ast.TryStar) and not node.handlers:
                node.body, node.orelse = node.body + node.orelse, []  # there is no `else` without an `except`
                node.finalbody = node.finalbody or [ast.Pass()]
        try:
            code = self._first_comments() + (self.language.unparse(tree) + "\n" if tree.body else "")
            if not self._is_utf_8(code.split("\n")[:2]):
                line = code.startswith("#!") and code.index("\n") + 1
                code = f"{code[:line]}# coding: utf-8\n{code[line:]}"
        except ValueError as error:  # before Python 3.12 there are things an f-string can't have in it
            raise PatchError(f"the patched file can't be written: {error}", self.patch.name) from None
        try:
            written = self.language.check(code)
        except SyntaxError as error:
            if self.patch.is_new_file or self.original.is_valid:
                line = "".join(code.split("\n")[(error.lineno or 0) - 1 : error.lineno]).strip()
                raise PatchError(f"the patched file isn't valid, {error.msg}: `{line}`", self.patch.name) from None
            return code
        if changed := self._changed(tree, written):
            where = f"`{self.language.header(changed)}` from {in_lines([line_of(changed)])}"
            raise PatchError(f"{where} can't be written as {self.language.name} after this patch", self.patch.name)
        return code

    def _changed(self, tree: ast.AST, written: ast.AST) -> ast.AST | None:
        """The innermost statement of a tree that says something else when its code is read again."""
        if self.language.said(tree) == self.language.said(written):
            return None
        pairs = [pair for mine, other in zip(blocks(tree), blocks(written)) for pair in zip(mine, other)]
        return next((node for pair in pairs if (node := self._changed(*pair))), tree)

    def _first_comments(self) -> str:
        """The comments at the start of the file. A ``#!`` or ``# cython:`` in there has a meaning."""
        comments = self._comments(self.patch.lines)
        if not self.patch.is_new_file:
            comments = self.language.merged_comments(comments, self._comments(self.original.lines))
        text = "\n".join(comments).strip()
        return text + "\n" if text else ""

    def _comments(self, lines: list[str]) -> list[str]:
        """The comments and blank lines above the first statement of the original or the patch."""
        comments = []
        for number, line in enumerate(lines, 1):
            if lines is self.patch.lines and number in self.patch.lines_taken:
                continue
            if line.split("#")[0].strip():
                break
            if number > 2 or "c_string_encoding" in line or self._is_utf_8([line]):
                comments.append(line.strip())
        return comments

    def _is_utf_8(self, lines: list[str]) -> bool:
        """Whether a file that starts with these lines is read as UTF-8, which the result always is."""
        try:
            return codecs.lookup(self.language.encoding(lines)).name == "utf-8"
        except LookupError:
            return False


def _clean(text: str) -> str:
    """The text of a file with the usual line ends, and without the mark that can be at the start of it."""
    return re.sub(r"\r\n?", "\n", text.removeprefix("\ufeff"))
