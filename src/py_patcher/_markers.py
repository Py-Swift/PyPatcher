"""The names a patch file uses.

Patch files are parsed, never run, so nothing here does any work. The functions
exist so that ``from py_patcher import *`` gives the editor something to
complete, check and explain.

``code``, ``old`` and ``new`` are strings with code in them. ``old`` is compared
as a tree, so its spaces, quotes and line breaks don't matter, and ``...`` in it
stands for any code. The new code that a patch adds is not changed by its edits.
"""

from __future__ import annotations

from typing import Any, TypeVar

#: What ``from py_patcher import *`` gives a patch file.
__all__ = ["override", "add", "merge", "modify", "remove"]
__all__ += ["replace", "insert_before", "insert_after", "replace_text", "rename"]
__all__ += ["replace_line", "insert_line"]
__all__ += ["add_file", "remove_file"]

_T = TypeVar("_T")

# MARK: - On top of a function or class


def override(item: _T, /) -> _T:
    """Replace the function or class with this one, all of its header and decorators included."""
    return item


def add(item: _T, /) -> _T:
    """Add this function or class, after what is above it in the patch file."""
    return item


def merge(item: _T, /) -> _T:
    """Merge what is in this class into the original class. The same as ``modify``.

    What the header leaves out stays, so with ``class Name:`` it keeps its bases.
    """
    return item


def modify(item: _T, /) -> _T:
    """Merge what is in this function into the original function. The same as ``merge``.

    What the header leaves out stays, so with ``def name():`` it keeps its parameters, return type and decorators.
    """
    return item


# MARK: - In a file, class, function or `if`: works on all code in there


def remove(old: Any, count: int | None = 1) -> Any:
    """Delete code: ``remove("import x")``. On top of a function or class, delete that.

    ``old`` can be statements, or an item of a list, a call or a dict. It has to
    be there ``count`` times, None for once or more.
    """


def replace(old: str, new: str, count: int | None = 1) -> None:
    """Replace code: ``replace('value == "down"', "value")``.

    ``old`` can be statements, an expression, a ``name=value`` argument, a dict
    entry, a decorator, or a header like ``if x:``, whose block then stays. It
    has to be there ``count`` times, None for once or more. ``...`` in ``new`` puts
    back what ``...`` in ``old`` stood for: ``replace("if x: ...", "...")`` takes
    the ``if`` away and keeps what is in it.
    """


def insert_before(old: str, new: str, count: int | None = 1) -> None:
    """Put code in front of other code: statements, or an item of a list, a call or a dict."""


def insert_after(old: str, new: str, count: int | None = 1) -> None:
    """Put code after other code. After a header like ``if x:``, that is the start of its block."""


def replace_text(old: str, new: str, count: int | None = 1) -> None:
    """Replace text inside of strings, like the kv rules in a ``Builder.load_string()``."""


def rename(name: str) -> None:
    """Give the function or class that this is in another name. The code that uses it is not changed.

    The setter of a property and ``@overload`` variants get the name too.
    """


# MARK: - By line number


def replace_line(line: int, code: str) -> None:
    """Replace the statement on a line. Line 1 is the first one under the header of the function that this is in.

    In a class or a block like that of an ``if``, it's the first line under the
    header of that. The numbers are those of the original, whatever else the
    patch does. With a header like ``if x:`` for ``code``, the block under it stays.
    """


def insert_line(line: int, code: str) -> None:
    """Put code in front of a line, with the same numbers as in ``replace_line``.

    The number after the last line puts it at the end.
    """


# MARK: - For the whole file


def add_file() -> None:
    """Add this file to the library, with the code that is in it. It can't be there already."""


def remove_file() -> None:
    """Delete this file from the library. It has to be there, and the patch can't have other code."""
