"""The strings and numbers of Cython, and how they are written."""

from __future__ import annotations

import ast
import re
from collections.abc import Iterator
from contextlib import suppress

from ._errors import PatchError
from ._tokens import Token, tokens_of

#: Literals that Python can write in its own way. How others are written can matter to Cython, so they stay as they are.
_PLAIN_TEXT = re.compile(r"[ -\[\]-~]*")
PLAIN_NUMBER = re.compile(r"(?!0[\d_]*[1-9][\d_]*$)(?:\d[\d_]*\.?[\d_]*|\.\d[\d_]*)(?:[eE][+-]?\d+)?[jJ]?")

#: What stands for a character in the text of a string, and in that of a `bytes`.
_IN_TEXT = re.compile(r"\\(?:[0-7]{1,3}|x[0-9a-fA-F]{2}|u[0-9a-fA-F]{4}|U[0-9a-fA-F]{8}|N\{[^}]*\}|.)|.", re.DOTALL)
_IN_BYTES = re.compile(r"\\(?:[0-7]{1,3}|x[0-9a-fA-F]{2}|.)|.", re.DOTALL)
#: A character that is written as a number, and isn't in ASCII.
_BYTE = re.compile(r"\\(?:x[89a-fA-F][0-9a-fA-F]|[23][0-7]{2})")


def is_plain(strings: list[Token]) -> bool:
    """Whether some strings next to each other have nothing special in them."""
    try:
        value = ast.literal_eval(f"({' '.join(string.text for string in strings)})")
    except (SyntaxError, ValueError):  # it has a prefix like the one of `c"x"` or `f"{x}"`
        return False
    return bool(_PLAIN_TEXT.fullmatch(value if isinstance(value, str) else value.decode("latin-1")))


def is_unicode(string: Token) -> bool:
    """Whether a string has a ``u``. Without it, it can be a ``bytes`` in Cython."""
    return string.text[0] in "uU"


def is_formatted(string: Token) -> bool:
    return bool({*_prefix(string)} & {"f", "t"})


def meaning(strings: list[Token]) -> str:
    """What some strings next to each other are compared by. Their quotes don't matter."""
    text = " ".join(string.text for string in strings)
    try:
        tree = ast.parse(f"({text})")
    except SyntaxError:  # it's one that only Cython has, like `c"x"`
        return text
    for node in ast.walk(tree):
        if isinstance(node, ast.Constant):
            node.kind = None
    # In C, `'\xe9'` is one byte and `'é'` is two.
    as_bytes = [at for at, piece in enumerate(_IN_TEXT.findall(text)) if _BYTE.fullmatch(piece)]
    return "u" * any(map(is_unicode, strings)) + ast.dump(tree) + f" {as_bytes}" * bool(as_bytes)


def with_text(source: str, old: str, new: str) -> tuple[int, str]:
    """A string with other text in it, and how often the old text is there.

    What stays is written like it was, because ``'\\xff'`` and ``'ÿ'`` aren't always the same in Cython.
    """
    strings = tokens_of(source)
    if any(map(is_formatted, strings)):
        if old in source:
            raise PatchError(f"`{old}` is in `{source}`, and that can't be read here. Use replace() on all of it")
        return 0, source
    characters = [character for string in strings for character in _characters(string)]
    text = "".join(value for value, _ in characters)
    count = text.count(old)
    prefix = next((letter for letter in "bcu" if any(letter in _prefix(string) for string in strings)), "")
    if count and prefix in ("b", "c") and not new.isascii():
        raise PatchError(f"`{new}` can't be in `{source}`, only ASCII characters can")
    parts, at = [], 0
    while at < len(characters):
        if text.startswith(old, at):
            parts.append(_written(new))
            at += len(old)
        else:
            parts.append(characters[at][1])
            at += 1
    return count, f"{prefix}'{''.join(parts)}'" if count else source


def _prefix(string: Token) -> str:
    return string.text[: re.search("['\"]", string.text).start()].lower()  # type: ignore[union-attr]


def _characters(string: Token) -> Iterator[tuple[str, str]]:
    """The characters of a string, each with how it is written between single quotes."""
    prefix = _prefix(string)
    text = string.text[len(prefix) :]
    quotes = 3 if len(text) >= 6 and text[:3] in ("'''", '"""') else 1
    text = re.sub(r"\r\n?", "\n", text[quotes:-quotes])
    if "r" in prefix:
        yield from ((char, _written(char)) for char in text)
        return
    is_bytes = "b" in prefix or "c" in prefix
    for piece in (_IN_BYTES if is_bytes else _IN_TEXT).findall(text):
        value = piece
        if piece[0] == "\\":
            with suppress(SyntaxError):
                meant = ast.literal_eval(f"{'b' * is_bytes}'{piece}'")
                value = meant.decode("latin-1") if isinstance(meant, bytes) else str(meant)
        if len(value) == 1 and piece not in ("'", "\n"):
            yield value, piece
        else:  # a backslash that means itself, or one at the end of a line
            yield from ((char, _written(char)) for char in value)


def _written(text: str) -> str:
    """Text as it is between single quotes."""
    return repr('"' + text)[2:-1]
