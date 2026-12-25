"""Reads and writes Python."""

from __future__ import annotations

import ast
import builtins
import copy
import re
import warnings
from collections.abc import Iterable
from typing import Any

from ._errors import PatchError
from ._reading import read_code
from ._tree import DEFINITIONS, parse, split_lines

#: A comment that says which encoding a file has.
_ENCODING = re.compile(r"[ \t\f]*#.*?coding[:=][ \t]*([-\w.]+)", re.ASCII)
#: A comment with settings, like `# cython: boundscheck=False, wraparound=False` or `# distutils: language = c++`.
#: Cython reads them in a `.py` too.
_SETTINGS = re.compile(r"#\s*(cython|distutils)\s*:(.*)")
#: The start of a function or class, which can be one of Cython.
_DEFINITION = re.compile(
    r"\s*(?:@|(?:async|def|class)\b|(?:cdef|cpdef|ctypedef)\b.*(?:\(|\b(?:class|struct|union|enum)\s+\w))"
)


class Python:
    name = "Python"
    #: The names that every file has a value for.
    always_there = frozenset({*vars(builtins), "__annotations__", "__cached__", "__file__", "__path__"})

    def encoding(self, lines: list[str]) -> str:
        """The encoding of a file that starts with these two lines."""
        for line in lines:
            if match := _ENCODING.match(line):
                return match[1]
            if line.split("#")[0].strip():
                break
        return "utf-8"

    def merged_comments(self, new: list[str], old: list[str]) -> list[str]:
        """The comments on top of a file, with those of the patch merged in if they have a meaning."""
        comments = [(line, _settings(line)) for line in old]
        if new and new[0].startswith("#!"):
            comments[: old[:1] != [] and old[0].startswith("#!")] = [(new[0], {})]
        for line in new:
            for key, setting in _settings(line).items():
                there = [at for at, (_, settings) in enumerate(comments) if key in settings]
                if not there:
                    comments.append((f"# {key[0]}: {setting}", {key: setting}))
                for at in there:
                    settings = comments[at][1] | {key: setting}
                    if settings != comments[at][1]:
                        comments[at] = f"# {key[0]}: {', '.join(settings.values())}", settings
        return [line for line, _ in comments]

    def parse(self, code: str, strict: bool = False) -> ast.Module:
        """The tree of a file. Raises SyntaxError, for Cython only if this is ``strict`` or if nothing can be read."""
        return parse(code)

    def read_file(self, text: str, name: str, strict: bool = False) -> ast.Module:
        """The tree of a file. ``name`` is for the PatchError if it can't be read."""
        try:
            with warnings.catch_warnings():
                warnings.simplefilter("ignore")  # like the one about an invalid escape sequence
                return self.parse(text, strict)
        except SyntaxError as error:
            message = f"can't be read as {self.name}: {error.msg}"
            above, line, *_ = [*["", *split_lines(text)][(error.lineno or 1) - 1 :], "", ""]
            is_decorator = re.match(r"\s*@", above) and above.count("(") == above.count(")")
            if strict and is_decorator and not _DEFINITION.match(line):
                message += ". Only a function or class can have a decorator. For other code, use remove() or replace()"
            if strict and _DEFINITION.match(line) and re.search(r"\w\(\s*\.\.\.\s*\)", line):
                message += ". A `...` can't be the parameters of a function. To keep them, write just `()`"
            raise PatchError(message, name, error.lineno) from None
        except ValueError as error:  # there is a null byte in it
            raise PatchError(f"can't be read as {self.name}: {error}", name) from None

    def read(self, code: str) -> dict[str, list[Any]]:
        """Everything that the code in an edit can be."""
        return read_code(code, self.parse)

    def merged(self, new: ast.expr, old: ast.expr) -> ast.expr:
        """What a part of a header is, like the return type, if a patch has ``new`` for it."""
        return old if ast.dump(new) == ast.dump(old) else new

    def is_declaration(self, node: Any) -> bool:
        """Whether a function or class has no body. Only Cython has these."""
        return False

    def is_c_variable(self, node: Any) -> bool:
        """Whether a statement is like ``cdef int x``, which can only be about a name."""
        return False

    def is_for_compiler(self, node: Any) -> bool:
        """Whether a statement gives a name that only the code below it has, also that in functions."""
        return False

    def has_room(self, node: Any) -> bool:
        """Whether a declaration without a value is enough to use something, like the one of a C array."""
        return False

    def has_text(self, node: Any) -> bool:
        """Whether a string at the start of the block under a header has a meaning, like a docstring."""
        return isinstance(node, DEFINITIONS)

    def kinds_in(self, nodes: list[Any]) -> tuple[str, ...]:
        """The kinds of code that can be in a block, the most likely first. ``nodes`` are what it is in, inner first."""
        return ("statements",)

    def with_text(self, value: Any, old: str, new: str) -> tuple[int, Any]:
        """A string of the tree with other text in it, and how often the old text is there."""
        if isinstance(value, str):
            return value.count(old), value.replace(old, new)
        if not isinstance(value, bytes) or not old.isascii():
            return 0, value
        count = value.count(old.encode())
        if count and not new.isascii():
            raise PatchError(f"`{new}` can't be in `{value!r}`, only ASCII characters can")
        return count, value.replace(old.encode(), new.encode())

    def problem(self, code: str) -> PatchError | None:
        """What is wrong with the code of an edit that can't be read. It still can be in a file that can't, either."""
        return None

    def hidden(self, code: str, parts: Iterable[Any], found: list[Any]) -> list[Any]:
        """The parts of a file that have some code in them that can't be found there, because they can't be read.

        ``found`` is where it is found.
        """
        return []

    def has_words(self, node: Any, code: str) -> bool:
        """Whether some words are in a node, but not as code of their own, like the ``inline`` of a function."""
        return False

    def unparse(self, tree: ast.AST) -> str:
        """The code for a tree, or for a part of one."""
        return ast.unparse(tree)

    def header(self, node: ast.AST) -> str:
        """The first line of the code for a statement, for error messages. A decorator isn't that."""
        if isinstance(node, DEFINITIONS):
            node = copy.copy(node)
            node.decorator_list = []
        return self.unparse(node).strip().split("\n")[0]

    def check(self, code: str) -> ast.Module:
        """The tree of a finished file. Raises SyntaxError for more than ``parse``, like a ``return`` in a class."""
        compile(code, "<patched>", "exec", dont_inherit=True)
        return parse(code)

    def said(self, tree: ast.AST) -> str:
        """What a tree says, to compare it with another one."""
        return re.sub(r"(, )?(ctx=\w+\(\)|kind='u'|simple=\d)", "", ast.dump(tree))


def _settings(comment: str) -> dict[tuple[str, str], str]:
    """What a comment on top of a file tells Cython, by the names of these settings."""
    match = _SETTINGS.match(comment)
    if not match:
        return {}
    settings = [setting.strip() for setting in (match[2].split(",") if match[1] == "cython" else [match[2]])]
    return {(match[1], setting.split("=")[0].strip()): setting for setting in settings if "=" in setting}
