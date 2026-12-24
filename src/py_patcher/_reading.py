"""Reads the strings with code that edits have."""

from __future__ import annotations

import ast
import keyword
import re
from collections.abc import Callable
from typing import Any

from ._errors import PatchError
from ._match import Entry
from ._tree import WILD, blocks, hole, last_branch, only_header

#: Turns code into a tree, or raises SyntaxError.
Parse = Callable[[str], ast.Module]

#: Strings, and the comments that can have quotes in them.
_STRINGS = re.compile(r"""('''|\"""|'|")(?:\\.|(?!\1)[^\\])*\1|#[^\n]*""", re.DOTALL)


def read_code(text: str, parse: Parse) -> dict[str, list[Any]]:
    """Everything that a string with code can be: statements, an expression, an argument, …

    A header like ``if a:`` can't be anything else. It is a pattern then, with ``WILD`` in its blocks.
    """
    code = _with_indent(text, "").strip()
    *_, last = [None, *_STRINGS.finditer(code)]
    if last and last[0].startswith("#") and last.end() == len(code):
        code = code[: last.start()].rstrip()
    found = re.match(r"\w*", code)
    word = found.group().lower() if found else ""
    readings = (_header(code, word, parse) if code.endswith(":") else None) or _readings(code, word, parse)
    dots = _brackets(code)
    for nodes in readings.values():
        every = {id(here): here for node in nodes for part in ast.walk(node) if (here := hole(part))}
        holes = sorted((here for here in every.values() if here is not WILD.value), key=place_of)
        if len(holes) == len(dots):  # or else some mean something in Cython
            for here, is_alone in zip(holes, dots):
                setattr(here, "in_brackets", is_alone)  # noqa: B010
    return readings


def _without_strings(code: str) -> str:
    """Code with spaces in the place of its strings and comments."""
    return _STRINGS.sub(lambda match: re.sub(r"[^\n]", " ", match[0]), code)


def _closes_too_much(code: str) -> bool:
    """Whether there is a bracket like that in ``a)(b``, which could be read if it was in some more of them."""
    depth = 0
    for char in re.findall(r"[()\[\]{}]", _without_strings(code)):
        depth += 1 if char in "([{" else -1
        if depth < 0:
            return True
    return False


def _brackets(code: str) -> list[bool]:
    """For every ``...`` in some code whether it's alone in brackets that aren't those of a call."""
    code = _without_strings(code)
    found = []
    for match in re.finditer(r"\.{3}", code):
        before, after = code[: match.start()].rstrip(), code[match.end() :].lstrip()
        outside = before[:-1].rstrip()
        word = re.search(r"\w*$", outside)
        is_call = outside.endswith((")", "]")) or (word and word[0] and not keyword.iskeyword(word[0]))
        found.append(before.endswith("(") and after.startswith(")") and not is_call)
    return found


def _readings(code: str, word: str, parse: Parse) -> dict[str, list[Any]]:
    """The same for code that isn't a header, with the kind of code for each."""
    is_mix = False

    def arguments(body: list[Any]) -> list[Any]:
        nonlocal is_mix
        is_mix = is_mixed(body[0].value)
        return [] if body[0].value.args else body[0].value.keywords

    ways: dict[str, tuple[str, Callable[[list[Any]], list[Any]]]] = {
        "statements": (code, lambda body: body),
        "expression": (f"({code}\n)", lambda body: [body[0].value]),
        "items": (f"[{code}\n]", lambda body: body[0].value.elts),
        "arguments": (f"_({code}\n)", arguments),
        "entries": (f"{{{code}\n}}", lambda body: list(map(Entry, body[0].value.keys, body[0].value.values))),
        "decorators": (f"{code}\ndef _(): ...", lambda body: body[0].decorator_list if len(body) == 1 else []),
    }
    if _closes_too_much(code):
        ways = {"statements": ways["statements"]}
    elif word == "elif":
        ways = {"branch": (code[2:], open_ended)}
    elif word == "except":
        ways = {"handlers": (f"try: ...\n{code}", _handlers)}
    elif word == "case":
        ways["cases"] = ("match _:\n" + _with_indent(code, " "), lambda body: body[0].cases)
    readings: dict[str, list[Any]] = {}
    problem = ""
    for kind, (source, part) in ways.items():
        try:
            nodes = part(parse(source).body)
        except SyntaxError as error:
            problem = problem or error.msg
        except (AttributeError, IndexError):
            pass  # it's something else, like the `[x for x in y]` that isn't a list of items
        else:
            if nodes:
                readings[kind] = nodes
            elif kind == "statements":
                return {kind: []}
    if not readings and is_mix:
        raise PatchError(f"`{brief(code)}` has {MIXED}")
    if not readings:
        raise PatchError(f"can't read `{brief(code)}`: {problem}")
    return readings


#: What is wrong with code like `a, b=1`.
MIXED = "positional and `name=value` arguments, and one edit can't be about both. Write all of the call"


def is_mixed(node: Any) -> bool:
    """Whether a call has positional and ``name=value`` arguments."""
    return isinstance(node, ast.Call) and bool(node.args) and any(keyword.arg for keyword in node.keywords)


def place_of(node: Any) -> tuple[int, int]:
    """Where a node starts, to sort by that."""
    return getattr(node, "lineno", 0), getattr(node, "col_offset", 0)


def brief(code: str) -> str:
    first, *more = code.strip().split("\n")
    return first + " …" if more else first


def _with_indent(code: str, indent: str) -> str:
    """Code with another indentation in front of all of it. What is in a string stays as it is."""
    inside = set()
    for string in _STRINGS.finditer(code):
        first = code.count("\n", 0, string.start())
        inside |= set(range(first + 1, first + 1 + string.group().count("\n")))
    lines = code.split("\n")  # where a comment starts has no meaning, so without those that are just that
    lines = ["" if line.lstrip().startswith("#") and at not in inside else line for at, line in enumerate(lines)]
    margins = [len(line) - len(line.lstrip()) for at, line in enumerate(lines) if at not in inside and line.strip()]
    margin = min(margins, default=0)
    return "\n".join(line if at in inside else (indent + line[margin:]).rstrip() for at, line in enumerate(lines))


def _header(code: str, word: str, parse: Parse) -> dict[str, list[Any]] | None:
    """A header without the code under it, None if this is something else."""
    source, part = f"{code} ...", lambda body: body
    if word == "elif":
        source = source[2:]
    elif word == "except":
        source, part = f"try: ...\n{source}", _handlers
    elif word == "case":
        source, part = f"match _:\n {source}", lambda body: body[0].cases
    elif word == "try":
        source += "\nfinally: ..."
    elif word == "match":
        source = f"{code}\n case _: ..."
    try:
        nodes = part(parse(source).body)
    except SyntaxError as error:
        raise PatchError(f"can't read `{brief(code)}`: {error.msg}") from None
    last = nodes[-1] if nodes else None
    while inner := [node for block in blocks(last) for node in block] if last else []:
        last = inner[-1]
    if not hole(last):  # like for the `x: ...` that `x:` becomes
        return None
    if len(nodes) > 1 or not all(hole(inner) for block in blocks(nodes[0]) for inner in block):
        raise PatchError(
            f"`{brief(code)}` ends with a header that has other code above it. Write the code under it too, "
            "`...` for any code"
        )
    return {"elif" if word == "elif" else "header": [only_header(nodes[0])]}


def _handlers(body: list[Any]) -> list[Any]:
    if isinstance(body[0], ast.TryStar):  # what the tree has for an `except*` alone is the same as for an `except`
        raise PatchError(
            "an `except*` can't be on its own here. Write all of the `try`, with `...` for code that stays"
        )
    if len(body) > 1 or body[0].orelse or body[0].finalbody:
        raise PatchError(
            "code that starts with `except` can only have more of these. For the `else` or `finally` of a `try`, "
            "write a `try: ...` with that in the patch"
        )
    return body[0].handlers


def open_ended(body: list[Any]) -> list[Any]:
    """An ``elif`` as a pattern: there can be more branches after it."""
    if len(body) > 1:
        raise PatchError("code that starts with `elif` can only have more branches of the `if`")
    last = last_branch(body[0])
    last.orelse = last.orelse or [WILD]
    return body
