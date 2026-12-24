"""Splits Cython code into tokens and logical lines."""

from __future__ import annotations

import keyword
import re
from collections.abc import Iterator
from typing import NamedTuple

NEWLINE = re.compile(r"\r\n?|\n")
_TOKEN = re.compile(
    r"""
    (?P<space>[ \t\f\ufeff]+)
    |(?P<comment>\#[^\r\n]*)
    |(?P<newline>\r\n?|\n)
    |(?P<joined>\\(?:\r\n?|\n))
    |(?P<string>[bcfrtuBCFRTU]{0,3}(?:'{3}|"{3}|'|"))
    |(?P<name>(?:[^\W\d]|[^\x00-\x7f])(?:\w|[^\x00-\x7f])*)
    |(?P<number>(?:\d[\d_]*\.?[\d_]*|\.\d[\d_]*)(?:[eE][+-]?\d+)?\w*)
    |(?P<op>\.\.\.|:=|->|(?:\*\*|//|<<|>>|[-+*/%@&|^<>=!])=?|.)
    """,
    re.VERBOSE | re.DOTALL,
)
_STRING_END = {
    "'": re.compile(r"(?:[^'\\\r\n]++|\\(?:\r\n|.))*+'", re.DOTALL),
    '"': re.compile(r'(?:[^"\\\r\n]++|\\(?:\r\n|.))*+"', re.DOTALL),
    "'''": re.compile(r"(?:[^'\\]++|\\.|'(?!''))*+'''", re.DOTALL),
    '"""': re.compile(r'(?:[^"\\]++|\\.|"(?!""))*+"""', re.DOTALL),
}
_FORMAT_STOP = re.compile(r"""[\\{}'"\r\n]""")

CLOSING = {"(": ")", "[": "]", "{": "}"}
OPENING = {closing: opening for opening, closing in CLOSING.items()}


class Token(NamedTuple):
    kind: str  #: "name", "number", "string" or "op"
    text: str
    start: int
    end: int


class Line(NamedTuple):
    """A logical line: the header of a block, or one or more statements."""

    tokens: list[Token]
    indent: int  #: its column, a tab going to the next multiple of 8
    first: int  #: the number of the line where it starts
    last: int


# MARK: - Reading


def logical_lines(code: str) -> Iterator[Line]:
    pos = 0
    number = first = 1  #: the line this is in, and the one where the tokens start
    tokens: list[Token] = []
    brackets: list[Token] = []
    while pos < len(code):
        match = _match(code, pos)
        kind, start, pos = match.lastgroup or "", pos, match.end()
        if kind in ("space", "comment"):
            continue
        if kind in ("newline", "joined"):
            if kind == "newline" and tokens and not brackets:
                yield Line(tokens, _column(code, tokens[0].start), first, number)
                tokens = []
            number += 1
            continue
        first = first if tokens else number
        if kind == "string":
            try:
                pos = _string_end(code, match)
            except ValueError:
                raise error("this string is never closed", code, start) from None
            number += len(NEWLINE.findall(code, start, pos))
        token = Token(kind, code[start:pos], start, pos)
        tokens.append(token)
        if token.text in CLOSING:
            brackets.append(token)
        elif token.text in OPENING and (not brackets or brackets.pop().text != OPENING[token.text]):
            raise error(f"this '{token.text}' closes nothing", code, start)
    if brackets:
        raise error(f"this '{brackets[-1].text}' is never closed", code, brackets[-1].start)
    if tokens:
        yield Line(tokens, _column(code, tokens[0].start), first, number)


def tokens_of(code: str) -> list[Token]:
    """All tokens of some code. Raises SyntaxError if a string or bracket isn't closed."""
    return [token for line in logical_lines(code) for token in line.tokens]


def error(message: str, code: str, offset: int) -> SyntaxError:
    return SyntaxError(message, ("<cython>", len(NEWLINE.findall(code, 0, offset)) + 1, None, None))


def _column(code: str, offset: int) -> int:
    column = 0
    for char in code[max(code.rfind("\n", 0, offset), code.rfind("\r", 0, offset)) + 1 : offset]:
        if char == "\t":
            column += 8 - column % 8
        elif char == "\f":
            column = 0
        elif char == " ":
            column += 1
    return column


def _match(code: str, pos: int) -> re.Match[str]:
    match = _TOKEN.match(code, pos)
    assert match  # the expression's last alternative takes any character
    return match


def _string_end(code: str, opening: re.Match[str]) -> int:
    """Where the string that starts with ``opening`` ends. ValueError if it doesn't."""
    prefix = opening[0].rstrip("'\"")
    quote = opening[0][len(prefix) :]
    if set(prefix) & set("fFtT"):
        return _format_text(code, opening.end(), quote, raw="r" in prefix.lower(), in_spec=False)
    end = _STRING_END[quote].match(code, opening.end())
    if end is None:
        raise ValueError
    return end.end()


def formatted_code(code: str, string: Token) -> list[list[Token]]:
    """The expressions in the ``{…}`` of an f-string. Those of an ``{x=}`` are text too, so not these."""
    opening = _match(code, string.start)
    prefix = opening[0].rstrip("'\"")
    found: list[tuple[int, int]] = []
    _format_text(code, opening.end(), opening[0][len(prefix) :], "r" in prefix.lower(), False, found)
    return [
        [token._replace(start=token.start + start, end=token.end + start) for token in tokens_of(code[start:end])]
        for start, end in found
    ]


def _format_text(
    code: str, pos: int, quote: str, raw: bool, in_spec: bool, found: list[tuple[int, int]] | None = None
) -> int:
    """Skips the literal text of an f-string, up to and including its closing quote.

    In a format spec (``{x:>10}``), up to the ``}`` that ends it. Where the expressions are goes to ``found``.
    """
    found = [] if found is None else found
    while True:
        stop = _FORMAT_STOP.search(code, pos)
        if stop is None:
            raise ValueError
        char, pos = stop[0], stop.start()
        if char == "\\":
            if code.startswith(("{", "}"), pos + 1):
                pos += 1
            elif not raw and code.startswith("N{", pos + 1):
                pos = code.index("}", pos) + 1
            else:
                pos += 3 if code.startswith("\r\n", pos + 1) else 2
        elif char == "{":
            if not in_spec and code.startswith("{{", pos):
                pos += 2
            else:
                pos = _format_field(code, pos + 1, quote, raw, found)
        elif char == "}":
            if in_spec:
                return pos
            pos += 1
        elif char in "\r\n":
            if len(quote) == 1:
                raise ValueError
            pos += 1
        elif code.startswith(quote, pos):
            if in_spec:
                raise ValueError
            return pos + len(quote)
        else:
            pos += 1


def _format_field(code: str, pos: int, quote: str, raw: bool, found: list[tuple[int, int]]) -> int:
    """Skips a ``{…}`` of an f-string, from after its ``{``. It can hold strings with any quotes (PEP 701)."""
    depth, start, is_done = 0, pos, False
    while pos < len(code):
        match = _match(code, pos)
        pos = match.end()
        is_end = depth == 0 and match[0] in ("}", ":", ":=", "!", "=")
        if is_end and not is_done:
            is_done = True
            found += [(start, match.start())] if match[0] != "=" else []
        if match.lastgroup == "string":
            pos = _string_end(code, match)
        elif match[0] in CLOSING:
            depth += 1
        elif depth == 0 and match[0] == "}":
            return pos
        elif depth == 0 and match[0] in (":", ":="):
            return _format_text(code, match.start() + 1, quote, raw, True, found) + 1
        elif match[0] in OPENING:
            depth -= 1
    raise ValueError


# MARK: - Finding things in some tokens


def said(tokens: list[Token], start: int, end: int) -> str:
    """Some tokens as text, with one space where there was any.

    The text in front of them ends at ``start``, and what comes after them starts at ``end``.
    """
    if not tokens:
        return ""
    ends = [*(token.start for token in tokens[1:]), end]
    text = "".join(token.text + " " * (stop > token.end) for token, stop in zip(tokens, ends))
    return " " * (tokens[0].start > start) + text


def texts(tokens: list[Token]) -> list[str]:
    return [token.text for token in tokens]


def is_plain_name(token: Token) -> bool:
    return token.kind == "name" and not keyword.iskeyword(token.text)


def outside(tokens: list[Token]) -> Iterator[int]:
    """The indexes of the tokens that are not inside brackets."""
    depth = 0
    for at, token in enumerate(tokens):
        depth -= token.text in OPENING
        if depth == 0:
            yield at
        depth += token.text in CLOSING


def top_level(tokens: list[Token], *wanted: str) -> list[int]:
    """The indexes of the tokens with one of these texts that are not inside brackets."""
    return [at for at in outside(tokens) if tokens[at].text in wanted]


def first(tokens: list[Token], *wanted: str) -> int | None:
    return next(iter(top_level(tokens, *wanted)), None)


def split_at(tokens: list[Token], separator: str) -> list[list[Token]]:
    """The tokens between separators that are not inside brackets, empty parts left out."""
    parts, start = [], 0
    for at in [*top_level(tokens, separator), len(tokens)]:
        if at > start:
            parts.append(tokens[start:at])
        start = at + 1
    return parts


def closing_index(tokens: list[Token], opening: int) -> int:
    """Where a bracket is closed, the number of tokens if it isn't."""
    depth = 0
    for index in range(opening, len(tokens)):
        if tokens[index].text in CLOSING:
            depth += 1
        elif tokens[index].text in OPENING:
            depth -= 1
            if depth == 0:
                return index
    return len(tokens)


def opening_index(tokens: list[Token], closing: int) -> int:
    depth = 0
    for index in range(closing, -1, -1):
        if tokens[index].text in OPENING:
            depth += 1
        elif tokens[index].text in CLOSING:
            depth -= 1
            if depth == 0:
                return index
    return 0
