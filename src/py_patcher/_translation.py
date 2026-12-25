"""Turns Cython into the Python that has the same shape.

Names stand in for the words that Python has no place for. What is code in
between them, like a type or the size of an array, goes behind the name:

    cdef Vec x = 1                   x: _cyD0_[Vec] = 1
    cdef Vec *x[SIZE]                x: _cyD1_[_cyV2_[Vec]][SIZE]
    cdef int f(int a) except -1:     def f(a: _cyD3_[int]) -> _cyF4_[int][-1]:
    cdef int f(int a)                def f(a: _cyD3_[int]) -> _cyF5_[int]: _cyN6_
    cdef class A(B):                 class A(B, __cy__=_cyC7_):
    cdef extern from "x.h":          with _cyB8_['x.h']:
    for i from 0 <= i < n:           for i in _cyG9_[0 <= i < n]:
    IF X:                            if _cyI10_[X]:
    from a cimport b                 from __cy_cimport__.a import b
    except A, b:                     except A as b_cyE_:
    raise A, "b"                     raise _cyR11_ ** (A, "b")
    <Vec>x                           _cyO12_[Vec] ** x
    &x                               _cyW13_ ** x

``**`` binds just like a cast, ``&`` or ``new`` in front of something. The same
words get the same name everywhere, so equal code is equal in the tree. Every
line stays where it is, so the tree has the line numbers of the file. A line
that still isn't Python becomes one name as a whole.
"""

from __future__ import annotations

import ast
import keyword
import re
from itertools import pairwise
from typing import Any

from . import _markers
from ._literals import PLAIN_NUMBER, is_formatted, is_plain, is_unicode, meaning
from ._tokens import (
    CLOSING,
    NEWLINE,
    OPENING,
    Line,
    Token,
    closing_index,
    error,
    first,
    formatted_code,
    is_plain_name,
    opening_index,
    outside,
    said,
    split_at,
    texts,
    top_level,
)
from ._tree import CIMPORT

#: What is in the text of a name where the code behind it goes.
HOLE = "\0"
#: The name of a parameter that is just a type.
NAMELESS = "_cyT_"

DECLARE = ("cdef", "cpdef", "ctypedef")
MODIFIERS = ("public", "api", "readonly", "extern", "inline", "packed")
_CALLS = ("__stdcall", "__cdecl", "__fastcall")
_NONE_ALLOWED = (["not", "None"], ["or", "None"])
_IN_TYPES = ("*", "**", "&", ".", "[", "]", ":", ",", "(", ")")

#: What kind of code is in a block: normal code, declarations that have no `cdef` of their own, or just types or names.
CODE, DECLARATIONS, FUSED, ENUM = "code", "declarations", "fused", "enum"
TYPES = {
    "class": CODE,
    "fused": FUSED,
    "struct": DECLARATIONS,
    "union": DECLARATIONS,
    "cppclass": DECLARATIONS,
    "enum": ENUM,
}

_BEFORE_TYPES = ("const", "volatile", "struct", "union", "enum")
_NUMBER_TYPES = ("unsigned", "signed", "short", "long", "int", "char", "float", "double", "complex")
C_TYPES = (*_NUMBER_TYPES, "void", "bint", "object", "size_t", "ssize_t", "Py_ssize_t")
#: Words that aren't the name of something.
_WORDS = {*DECLARE, *MODIFIERS, *_CALLS, *TYPES, *_BEFORE_TYPES, "nogil", "gil", "noexcept", "property", "namespace"}


class StandIns:
    """The names that stand in for Cython, and what they stand for."""

    def __init__(self) -> None:
        self.texts: list[tuple[str, ...]] = []  #: the text for each number
        self.formatted: dict[str, str] = {}  #: how each f-string is written, by what it says
        self._names: dict[tuple[Any, ...], str] = {}

    def name(self, kind: str, *parts: str, key: Any = None) -> str:
        """The name for some text. It's the same if just the spaces are other ones, or if the ``key`` is the same."""
        parts = tuple(re.sub(r"(?<=[\w\0])(?=\0)|(?<=\0)(?=\w)", " ", part) for part in parts)
        key = key or tuple(tuple(re.findall(r"\w+|\S", part)) for part in parts)
        if (kind, key) not in self._names:
            self._names[kind, key] = f"_cy{kind}{len(self.texts)}_"
            self.texts.append(parts)
        return self._names[kind, key]

    def can_read(self, strings: list[Token], translated: str) -> bool:
        """Whether Python can read a string with an f-string in it. If so, how it's written is remembered."""
        try:
            tree = ast.parse(f"({translated})", mode="eval")
        except (SyntaxError, ValueError):
            return False
        self.formatted[ast.dump(tree.body)] = " ".join(texts(strings))
        return True


class _Unknown(Exception):
    """Cython that isn't known here."""


class Translation:
    """Some Cython code as Python."""

    def __init__(self, names: StandIns, code: str, lines: list[Line], kind: str, kept: set[int] | None):
        """``kept`` has the lines to keep whole. If it's None, a line that isn't known is a SyntaxError."""
        self.names = names
        self.code = code
        self.is_strict = kept is None
        self.edits: list[tuple[int, int, str]] = []
        blocks = [(-1, kind)]
        for at, line in enumerate(lines):
            while line.indent <= blocks[-1][0]:
                blocks.pop()
            start = code.rfind("\n", 0, line.tokens[0].start) + 1
            if "\t" in code[start : line.tokens[0].start]:
                self._edit(start, line.tokens[0].start, " " * line.indent)
            has_block = at + 1 < len(lines) and lines[at + 1].indent > line.indent
            count = len(self.edits)
            try:
                inner = None if kept and at in kept else self._line(line.tokens, blocks[-1][1])
            except _Unknown:
                if kept is None:
                    raise error("invalid syntax", code, line.tokens[0].start) from None
                inner = None
            if inner is None:
                del self.edits[count:]
                self._keep(line.tokens, has_block)
                inner = blocks[-1][1]
            blocks.append((line.indent, inner))

    @property
    def python(self) -> str:
        return self._edited(self.edits, 0, len(self.code)) + "\n"

    def _edited(self, edits: list[tuple[int, int, str]], end: int, stop: int) -> str:
        """A part of the code with some edits in it."""
        parts = []
        for start, after, new in sorted(edits):
            lost = len(NEWLINE.findall(self.code[start:after]))
            parts += [self.code[end:start], new, "\\\n" * lost]
            end = after
        return "".join([*parts, self.code[end:stop]])

    def _edit(self, start: int, end: int, new: str) -> None:
        self.edits.append((start, end, new))

    # MARK: - Names with code behind them

    def _stand_in(self, kind: str, *parts: tuple[list[Token], int, int], is_known: bool = True) -> str:
        """The name for some words, with the code that is in between them.

        With the words go the places where the text before and after them is, to know if there is a space.
        """
        written, codes = [], []
        for tokens, start, end in parts:
            words, more = self._with_holes(tokens, is_known)
            written.append(said(words, start, end))
            codes += more
        return self.names.name(kind, *written) + _behind(codes)

    def _with_holes(self, tokens: list[Token], is_known: bool = True) -> tuple[list[Token], list[str]]:
        """Some words with a hole for each name, number and string in them, and the code for these.

        If the syntax isn't known, only single names are found.
        """
        words: list[Token] = []
        codes: list[str] = []
        at = 0
        while at < len(tokens):
            token = tokens[at]
            end = at + 1
            is_list = token.text == "(" and texts(tokens[at - 1 : at]) == [")"]  # that of an `int (*f)(int a)`
            if is_known and (token.text == "[" or is_list):
                end = closing_index(tokens, at)
                inside = self._with_parameters if is_list else self._with_holes_in_brackets
                more_words, more_codes = inside(tokens[at + 1 : end])
                words += [token, *more_words, *tokens[end : end + 1]]
                codes += more_codes
                at = end + 1
                continue
            if token.kind == "string":
                while end < len(tokens) and tokens[end].kind == "string":
                    end += 1
            elif token.text == "...":
                pass
            elif _is_code(tokens, at, is_known):
                end = self._name_end(tokens, at) if is_known else end
            elif token.kind != "number":
                words.append(token)
                at = end
                continue
            words.append(_hole(tokens[at:end]))
            codes.append(self._python(tokens[at:end]))
            at = end
        return words, codes

    def _with_holes_in_brackets(self, tokens: list[Token]) -> tuple[list[Token], list[str]]:
        """The same for what is in an ``[N + 1]`` or ``[int*, 2]``, where everything between commas is code."""
        words: list[Token] = []
        codes: list[str] = []
        start = 0
        for stop in [*top_level(tokens, ","), len(tokens)]:
            part = tokens[start:stop]
            if top_level(part, ":", "="):
                more_words, more_codes = self._with_holes(part)
                words += more_words
                codes += more_codes
            elif part:
                words.append(_hole(part))
                codes.append(self._type(part) if _is_type(part) else self._python(part))
            words += tokens[stop : stop + 1]
            start = stop + 1
        return words, codes

    def _with_parameters(self, tokens: list[Token]) -> tuple[list[Token], list[str]]:
        """The same for the parameters of a function pointer, like ``int a, void*``."""
        words: list[Token] = []
        codes: list[str] = []
        start = 0
        for stop in [*top_level(tokens, ","), len(tokens)]:
            part = tokens[start:stop]
            name = len(part) if part and _is_nameless(part, DECLARATIONS) else _variable_name(part, 0)
            if texts(part) == ["..."]:  # that is C
                words += part
            elif name and not any(_pointer_name(part, at) for at in top_level(part, "(")):
                more_words, more_codes = self._with_holes(part[name + 1 :])
                words += [_hole(part[:name]), *part[name : name + 1], *more_words]
                codes += [self._type(part[:name]), *more_codes]
            else:
                more_words, more_codes = self._with_holes(part)
                words += more_words
                codes += more_codes
            words += tokens[stop : stop + 1]
            start = stop + 1
        return words, codes

    def _name_end(self, tokens: list[Token], start: int) -> int:
        """Where a name ends that can have others in it, like ``np.ndarray[int]``."""
        end = start + 1
        while end + 1 < len(tokens):
            if tokens[end].text == "." and tokens[end + 1].kind == "name":
                end += 2
                continue
            closing = closing_index(tokens, end) if tokens[end].text == "[" else end + 1
            inner = tokens[end + 1 : closing]
            if not inner or first(inner, "=") is not None:
                break
            end = closing + 1
        return end

    def _type(self, tokens: list[Token]) -> str:
        """A C type as an expression. One that can't be one, like ``unsigned int`` or ``Vec*``, gets a name."""
        if texts(tokens) == ["..."]:
            return "..."
        if tokens[0].text == "(" and closing_index(tokens, 0) == len(tokens) - 1 and top_level(tokens[1:-1], ","):
            return f"({' '.join(self._type(part) + ',' for part in split_at(tokens[1:-1], ','))})"
        if _is_code(tokens, 0) and self._name_end(tokens, 0) == len(tokens):
            return self._python(tokens)
        is_known = _is_known_type(tokens)
        if self.is_strict and not is_known:
            raise _Unknown
        if tokens[-1].text == "**":  # a pointer to an `int*`
            middle = tokens[-1].start + 1
            tokens = [*tokens[:-1], Token("op", "*", middle - 1, middle), Token("op", "*", middle, middle + 1)]
        start, end = _inner_type(tokens) if is_known else (0, 0)
        if start == end:
            return self._stand_in("V", (tokens, tokens[0].start, tokens[-1].end), is_known=is_known)
        inner, more = self._type(tokens[start:end]), tokens[end:]
        size = more[1:-1] if texts(more[:1]) == ["["] else []
        if size and first(size, "=") is None:  # that is Python, like the `[:]` of an `int[:]`
            return f"{inner}[{self._python(size)}]"
        after, codes = self._with_holes(more)
        words = [*tokens[:start], _hole(tokens[start:end]), *after]
        is_second = texts(more) == ["*"] and tokens[end - 1].text in ("*", "**")  # there is no space in an `int**`
        name = self.names.name("V", said(words, tokens[0].start, tokens[-1].end), key="**" if is_second else None)
        return name + _behind([inner, *codes])

    def _python(self, tokens: list[Token]) -> str:
        """An expression as Python."""
        if len(tokens) == 1 and tokens[0].kind == "name":
            return tokens[0].text
        edits, self.edits = self.edits, []
        try:
            self._expression(tokens)
            inner = self.edits
        finally:
            self.edits = edits
        parts = [(token.start, token.end, token.text) for token in tokens
                 if not any(start <= token.start < end for start, end, _ in inner)]  # fmt: skip
        return " ".join(text for _, _, text in sorted([*parts, *inner]))

    # MARK: - Lines

    def _line(self, tokens: list[Token], kind: str) -> str:
        """Translate a logical line. Returns what kind of code is in the block under it."""
        head = tokens[0].text
        colon = first(tokens, ":")
        if head in ("IF", "ELIF", "ELSE") and colon is not None:
            self._condition(tokens, colon)
            self._statements(tokens[colon + 1 :], kind)
            return kind
        if head in DECLARE or (kind == DECLARATIONS and _is_declaration(tokens)):
            return self._declaration(tokens, kind)
        if head == "property" and colon == 2:
            self._class(tokens, 1, colon)
        elif (head == "def" or texts(tokens[:2]) == ["async", "def"]) and colon is not None:
            opening = first(tokens, "(")
            if opening is None:
                raise _Unknown
            closing = closing_index(tokens, opening)
            self._arguments(tokens[opening + 1 : closing])
            self._expression(tokens[closing:colon])
            self._statements(tokens[colon + 1 :], CODE)
        elif head == "for" and colon is not None and _is_c_loop(tokens[:colon]):
            self._c_loop(tokens, colon)
            self._statements(tokens[colon + 1 :], kind)
        elif head == "except" and colon is not None and (commas := top_level(tokens[:colon], ",")):
            if commas == [colon - 2] and tokens[colon - 1].kind == "name":
                self._edit(tokens[colon - 2].start, tokens[colon - 2].end, " as ")
                self._edit(tokens[colon - 1].end, tokens[colon - 1].end, "_cyE_")
                self._expression(tokens[: colon - 2])
            else:
                self._keep(tokens[1:colon], has_block=False)
            self._statements(tokens[colon + 1 :], kind)
        elif keyword.iskeyword(head) and colon is not None and head not in ("lambda", "not", "None", "True", "False"):
            self._expression(tokens[:colon])
            self._statements(tokens[colon + 1 :], kind)
        else:
            self._statements(tokens, kind)
        return CODE

    def _condition(self, tokens: list[Token], colon: int) -> None:
        """``IF``, ``ELIF`` and ``ELSE``, which are for the compiler."""
        word = tokens[0]
        if word.text == "ELSE":
            self._edit(word.start, word.end, "else")
            return
        if colon == 1:
            raise _Unknown
        self._edit(word.start, tokens[1].start, f"{word.text.lower()} {self.names.name('I', HOLE)}[")
        self._expression(tokens[1:colon])
        self._edit(tokens[colon - 1].end, tokens[colon].start, "]")

    def _c_loop(self, tokens: list[Token], colon: int) -> None:
        """``for i from 0 <= i < n by 2`` or ``for 0 <= i < n``."""
        header = tokens[:colon]
        start, by = first(header, "from"), first(header, "by") or colon
        relation = header[(start or 0) + 1 : by]
        signs = top_level(relation, "<", "<=", ">", ">=")
        target = header[1:start] if start else relation[signs[0] + 1 : signs[1]] if len(signs) == 2 else []
        step = header[by + 1 :]
        if not target or not relation or (by < colon and not step):
            raise _Unknown
        after = HOLE + f" by {HOLE}" * bool(step)
        name = self.names.name("G", "for ", f" from {after}") if start else self.names.name("G", f"for {after}")
        codes = [self._python(part) for part in (relation, step) if part]
        self._edit(tokens[0].start, tokens[colon].start, f"for {self._python(target)} in {name}{_behind(codes)}")

    def _statements(self, tokens: list[Token], kind: str) -> None:
        for part in split_at(tokens, ";"):
            self._statement(part, kind)

    def _statement(self, tokens: list[Token], kind: str) -> None:
        head = tokens[0].text
        if kind == ENUM and tokens[0].kind == "name" and head != "pass" and not _is_edit(tokens):
            self._enum_items(tokens)
        elif kind == FUSED and head != "pass" and not _is_edit(tokens):
            self._edit(tokens[0].start, tokens[-1].end, self._type(tokens))
        elif head in DECLARE or (kind == DECLARATIONS and _is_declaration(tokens)):
            self._names(tokens)
        elif head == "DEF" and len(tokens) > 3:
            self._edit(tokens[0].start, tokens[1].end, f"{tokens[1].text}: {self.names.name('D', 'DEF ', '')}")
            self._expression(tokens[3:])
        elif head == "cimport":
            self._edit(tokens[0].start, tokens[0].end, "import")
            for part in split_at(tokens[1:], ","):
                self._edit(part[0].start, part[0].start, f"{CIMPORT}.")
        elif head == "from" and (at := first(tokens, "cimport")):
            module = next(i for i in range(1, at + 1) if tokens[i].text not in (".", "..."))
            place = tokens[module - 1].end if module == at else tokens[module].start
            self._edit(place, place, CIMPORT + "." * (module < at))
            self._edit(tokens[at].start, tokens[at].end, "import")
        elif head == "raise" and top_level(tokens, ","):
            self._edit(tokens[1].start, tokens[1].start, f"{self.names.name('R')} ** (")
            self._expression(tokens[1:])
            self._edit(tokens[-1].end, tokens[-1].end, ")")
        elif head == "include" and len(tokens) > 1 and (tokens[1].kind == "string" or tokens[1].text == "..."):
            self._operator(tokens, 0, 1)
            self._expression(tokens[1:])
        elif head in ("print", "exec") and _is_old_statement(tokens):
            self._keep(tokens, has_block=False)
        else:
            self._expression(tokens)

    def _keep(self, tokens: list[Token], has_block: bool) -> None:
        """Let one name stand in for a whole line, or for the header of a block."""
        if has_block and tokens[-1].text == ":":
            self._block(tokens, len(tokens) - 1, is_known=False)
        else:
            name = self._stand_in("V", (tokens, tokens[0].start, tokens[-1].end), is_known=False)
            self._edit(tokens[0].start, tokens[-1].end, name)

    def _block(self, tokens: list[Token], colon: int, is_known: bool = True) -> None:
        """A header that names nothing, as a ``with``."""
        start, end = tokens[0].start, tokens[colon].start
        self._edit(start, end, f"with {self._stand_in('B', (tokens[:colon], start, end), is_known=is_known)}")

    # MARK: - Declarations

    def _declaration(self, tokens: list[Token], kind: str) -> str:
        """A line that declares something. Returns what kind of code is in the block under it."""
        end = first(tokens, ":", "=")
        has_block = end is not None and tokens[end].text == ":"
        if end is None or not has_block:
            end = len(tokens) - (tokens[-1].text == ";")
        if end == 0 or (has_block and texts(tokens[end : end + 2]) == [":", ":"]):  # that's C++
            raise _Unknown
        is_alone = not top_level(tokens[:end], ",", ";") and _value(tokens) is None
        at = _words_end(tokens[:end])
        word = tokens[at].text if at < len(tokens) else ""
        inner = TYPES.get(word, CODE)
        if has_block and (word == "from" or end - at <= 1):  # `cdef extern from "x.h":`, `cdef nogil:`, `enum:`
            self._block(tokens, end)
            inner = TYPES.get(word, DECLARATIONS)
        elif word in TYPES:
            stop = (i for i in range(at, end) if tokens[i].text in ("(", "[") or tokens[i].kind == "string")
            self._class(tokens, next(stop, end) - 1, end)
        elif has_block or (is_alone and _function_name(tokens[:end], at)):
            self._function(tokens, at, end, kind)
        else:
            self._statements(tokens, kind)
            return CODE
        if has_block:
            self._statements(tokens[end + 1 :], inner)
        return inner

    def _header_end(self, tokens: list[Token], end: int) -> tuple[int, str]:
        """Where the text of a header ends, and what comes after it if there is no block: a name for that."""
        if end < len(tokens) and tokens[end].text == ":":
            return tokens[end].start, ""
        return tokens[end - 1].end, f": {self.names.name('N')}"

    def _class(self, tokens: list[Token], name: int, end: int) -> None:
        if name < 1 or tokens[name].kind != "name":
            raise _Unknown
        stop, no_body = self._header_end(tokens, end)
        opening = next((i for i in top_level(tokens[:end], "(") if i > name), None)
        if opening is None:  # without bases, there can still be an `[object AObject, type AType]` after them
            brackets = (i for i in top_level(tokens[:end], "[") if i > name)
            opening = next((i for i in brackets if _is_struct_name(tokens[i + 1 : i + 3])), end)
            closing = opening - 1
        else:
            closing = closing_index(tokens, opening)
        middle, bases, after = tokens[name + 1 : opening], tokens[opening + 1 : closing], tokens[closing + 1 : end]
        extra = f"__cy__={self._stand_in('C', (tokens[:name], tokens[0].start, tokens[name].start))}"
        if middle or after:
            middle_end = tokens[opening].start if opening < end else stop
            after_start = tokens[closing].end
            rest = self._stand_in("C", (middle, tokens[name].end, middle_end), (after, after_start, stop))
            extra += f", __cy_rest__={rest}"
        self._edit(tokens[0].start, tokens[name].start, "class ")
        if not bases:
            self._edit(tokens[name].end, stop, f"({extra}){no_body}")
            return
        self._edit(tokens[name].end, tokens[opening].start, "")
        self._expression(bases, self._types(bases))
        comma = ", " if bases[-1].text != "," else ""
        self._edit(tokens[closing].start, stop, f"{comma}{extra}){no_body}")

    def _function(self, tokens: list[Token], at: int, end: int, kind: str) -> None:
        found = _function_name(tokens[:end], at)
        if found is None:
            raise _Unknown
        name, opening = found
        stop, no_body = self._header_end(tokens, end)
        closing = closing_index(tokens, opening)
        written, middle = tokens[name].text, tokens[name + 1 : opening]
        if _operator_name(tokens[:end]):
            sign_end = next((i for i in range(1, len(middle)) if middle[i].text == "["), len(middle))  # `operator=[T]`
            sign = "".join(texts(middle[:sign_end]))
            written = self.names.name("P", f"operator {sign}" if sign.isidentifier() else f"operator{sign}")
            middle = middle[sign_end:]
        before, codes = self._before_name(tokens[:at], tokens[at:name])
        middle_words, more = self._with_holes(middle)
        after, most = self._after_arguments(tokens[closing + 1 : end])
        returns = self.names.name(
            "F",
            before,
            said(middle_words, tokens[name].end, tokens[opening].start),
            said(after, tokens[closing].end, tokens[end - 1].end),
        )
        self._edit(tokens[0].start, tokens[opening].start, f"def {written}")
        parameters = tokens[opening + 1 : closing]
        if not no_body and texts(parameters) == ["..."]:
            raise _Unknown
        self._arguments(parameters, kind if no_body else CODE)
        behind = _behind([*codes, *more, *most])
        self._edit(tokens[closing].end, stop, f" -> {returns}{behind}{no_body}")

    def _before_name(self, words: list[Token], type_: list[Token]) -> tuple[str, list[str]]:
        """The text in front of a declared name, with a hole for its type, and that type."""
        opening = next((at for at in top_level(type_, "(") if closing_index(type_, at) == len(type_)), len(type_))
        pointer = "".join(word + " " * (word in _CALLS) for word in texts(type_[opening:]))  # `(*` or `(__stdcall *`
        text = " ".join([*texts(words), *[HOLE] * bool(opening), pointer])
        return text, [self._type(type_[:opening])] if opening else []

    def _after_arguments(self, tokens: list[Token]) -> tuple[list[Token], list[str]]:
        """What comes after the arguments of a function, with holes, and the code for these."""
        at = first(tokens, "except")
        if at is None:
            return self._with_holes(tokens)
        start = at + 1
        while start < len(tokens) and tokens[start].text in ("?", "+", "*"):
            start += 1
        end = next((at for at in range(start, len(tokens)) if tokens[at].text in ("nogil", "with")), len(tokens))
        words, codes = self._with_holes(tokens[:start])
        if value := tokens[start:end]:
            words.append(_hole(value))
            codes.append(self._python(value))
        more_words, more_codes = self._with_holes(tokens[end:])
        return words + more_words, codes + more_codes

    def _arguments(self, tokens: list[Token], kind: str | None = None) -> None:
        """The arguments of a function, those that have a C type as ``name: type``.

        ``kind`` is that of the block that a C function is in, because there a parameter can be just a type.
        """
        for part in split_at(tokens, ","):
            equals = first(part, "=")
            left = part[:equals]
            if equals is not None and texts(part[equals + 1 :]) in (["*"], ["?"]):
                self._keep(part[equals + 1 :], has_block=False)  # there is a value, but it's in the .pyx file
            elif equals is not None:
                self._expression(part[equals + 1 :])
            if left and left[0].text == "...":
                if kind is None:
                    raise _Unknown
                self._edit(left[0].start, left[0].end, f"*{self.names.name('A')}")
                continue
            typed = left[: first(left, ":")]  # it can have an annotation too
            is_none_allowed = len(typed) > 2 and texts(typed[-2:]) in _NONE_ALLOWED
            typed = typed[:-2] if is_none_allowed else typed
            if typed and typed[0].text not in ("*", "**") and _is_nameless(typed, kind):
                self._declare([], typed, None, left[len(typed) :], left[0].start, left[-1].end)
            elif (len(typed) < 2 and not is_none_allowed) or typed[0].text in ("*", "**"):
                self._expression(left)
            elif (name := _variable_name(typed, 0)) is None:
                start, end = left[0].start, left[-1].end
                self._edit(start, end, self.names.name("V", said(left, start, end)))
            else:
                self._declare([], typed[:name], typed[name], left[name + 1 :], left[0].start, left[-1].end)

    def _names(self, tokens: list[Token]) -> None:
        """What a declaration without a block declares: ``cdef int x = 1, *y`` is ``x: … = 1; y: …``."""
        at = _words_end(tokens)
        commas = top_level(tokens[: first(tokens, "lambda")], ",")
        type_: list[Token] = []
        for start, stop in pairwise([-1, *commas, len(tokens)]):
            part = tokens[start + 1 : stop]
            equals = _value(part)
            left = part[:equals]
            skip = at if start < 0 else 0
            function = _function_name(left, skip)
            name = function[0] if function else _variable_name(left, skip)
            if name is None or keyword.iskeyword(left[name].text):
                raise _Unknown
            before = left[skip:name]
            if start < 0:
                end = len(before)
                while end and before[end - 1].text in ("*", "&", "(", "**", *_CALLS):
                    end -= 1
                type_ = before[:end]
            else:
                self._edit(tokens[start].start, tokens[start].end, ";")
                before = type_ + before
            self._declare(tokens[:at], before, left[name], left[name + 1 :], part[0].start, left[-1].end)
            if equals is not None:
                self._expression(part[equals + 1 :])

    def _declare(
        self, words: list[Token], type_: list[Token], name: Token | None, after: list[Token], start: int, end: int
    ) -> None:
        """A name with its C type, as ``name: type``, in the place of some text."""
        before, codes = self._before_name(words, type_)
        after_words, more = self._with_holes(after)
        stand_in = self.names.name("D", before, said(after_words, name.end if name else type_[-1].end, end))
        self._edit(start, end, f"{name.text if name else NAMELESS}: {stand_in}{_behind([*codes, *more])}")

    def _enum_items(self, tokens: list[Token]) -> None:
        """``A, B = 2`` in an enum, as ``A: …; B: … = 2``."""
        for comma in top_level(tokens, ","):
            self._edit(tokens[comma].start, tokens[comma].end, ";" if comma + 1 < len(tokens) else "")
        for part in split_at(tokens, ","):
            equals = first(part, "=") or len(part)
            name, *more = part[:equals]
            if not is_plain_name(name) or any(token.kind != "string" for token in more):  # that is its name in C
                raise _Unknown
            words, codes = self._with_holes(more)
            after = f" {HOLE}" * len(words)
            stand_in = self.names.name("D", "", after, key=("enum", after))
            self._edit(name.start, part[equals - 1].end, f"{name.text}: {stand_in}{_behind(codes)}")
            self._expression(part[equals + 1 :])

    # MARK: - Expressions

    def _expression(self, tokens: list[Token], done: set[Token] | None = None) -> None:
        """Translate what can be anywhere in an expression, in tokens that are Python apart from that."""
        done = done or set()
        at = 0
        while at < len(tokens):
            token = tokens[at]
            is_operand = at == 0 or _is_before_operand(tokens[at - 1])
            end = at + 1
            if token in done:
                pass
            elif token.kind == "string":
                while end < len(tokens) and tokens[end].kind == "string":
                    end += 1
                self._string(tokens[at:end])
            elif token.kind == "number" and not PLAIN_NUMBER.fullmatch(token.text):
                self._edit(token.start, token.end, self.names.name("V", token.text))
            elif is_operand and token.text == "<" and (close := _cast_end(tokens, at)):
                end = close + 1
                self._cast(tokens, at, end)
            elif is_operand and token.text == "&":
                self._operator(tokens, at, end)
            elif token.text == "new" and is_operand and _is_new(tokens[end : end + 1]):
                self._operator(tokens, at, end)
            elif token.text in ("(", "[") and not is_operand:
                done |= self._types(tokens[end : closing_index(tokens, at)])
            at = end

    def _string(self, run: list[Token]) -> None:
        """Strings next to each other. Those that Python can't write in the same way stay as they are."""
        start, end = run[0].start, run[-1].end
        if any(map(is_formatted, run)):
            count = len(self.edits)
            for code in [code for string in filter(is_formatted, run) for code in formatted_code(self.code, string)]:
                self._expression(code)
            if self.names.can_read(run, self._edited(self.edits[count:], start, end)):
                return
            del self.edits[count:]
        if not is_plain(run):
            quote = run[0].text[-1]  # in an f-string that is another one than its own
            self._edit(start, end, quote + self.names.name("V", said(run, start, end), key=meaning(run)) + quote)
        elif any(map(is_unicode, run)):  # Python only remembers a small `u` of the first one
            self._edit(start, run[0].end, "u" + run[0].text.lstrip("rRuU"))

    def _operator(self, tokens: list[Token], start: int, end: int) -> None:
        """Something in front of an operand: ``&``, ``new`` or ``include``."""
        if end >= len(tokens):
            raise _Unknown
        kind = "W" if tokens[start].text == "&" else "O"
        name = self.names.name(kind, said(tokens[start:end], tokens[start].start, tokens[end].start))
        self._edit(tokens[start].start, tokens[end].start, f"{name} ** ")

    def _cast(self, tokens: list[Token], start: int, end: int) -> None:
        if end >= len(tokens):
            raise _Unknown
        type_ = tokens[start + 1 : end - 1]
        is_checked = type_[-1].text == "?" and len(type_) > 1
        name = self.names.name("O", f"<{HOLE}?>" if is_checked else f"<{HOLE}>")
        type_ = type_[:-1] if is_checked else type_
        self._edit(tokens[start].start, tokens[end].start, f"{name}{_behind([self._type(type_)])} ** ")

    def _types(self, tokens: list[Token]) -> set[Token]:
        """C types in brackets that aren't Python: ``sizeof(unsigned int)``, ``vector[int*]``, ``f[int (*)(int)]``.

        Returns the tokens that are done with this.
        """
        done = set()
        for part in split_at(tokens, ","):
            if _is_type(part):
                self._edit(part[0].start, part[-1].end, self._type(part))
                done.update(part)
        return done


def _behind(codes: list[str]) -> str:
    """The code that is behind a name that stands in for something."""
    return "".join(f"[{code}]" for code in codes)


def _hole(tokens: list[Token]) -> Token:
    return Token("op", HOLE, tokens[0].start, tokens[-1].end)


# MARK: - What some tokens are


def _is_code(tokens: list[Token], at: int, is_known: bool = True) -> bool:
    """Whether a token is the name of something, and not one of the words of a declaration."""
    token = tokens[at]
    if not is_plain_name(token) or token.text in _WORDS or not token.text.isidentifier():
        return False
    is_attribute = at > 0 and tokens[at - 1].text == "."
    after = texts(tokens[at + 1 : at + 3])
    # That's `ndim` in `[int, ndim=2]`, but not `T` in `[T=*]`.
    is_keyword = is_known and after[:1] == ["="] and after != ["=", "*"]
    return not is_attribute and not is_keyword


def _is_new(tokens: list[Token]) -> bool:
    """Whether this is what comes after a ``new``. It can be the ``...`` of an edit."""
    return any(is_plain_name(token) or token.text == "..." for token in tokens)


def _is_struct_name(tokens: list[Token]) -> bool:
    """Whether this is like the ``object AObject`` in ``cdef public class A [object AObject, type AType]``."""
    return tokens[0].text in ("object", "type") and tokens[-1].kind == "name" and len(tokens) > 1


def _is_before_operand(token: Token) -> bool:
    """Whether an operand comes after a token, so that ``<`` starts a cast and ``&`` takes an address."""
    if token.kind == "op":
        return token.text not in OPENING
    return keyword.iskeyword(token.text) and token.text not in ("None", "True", "False")


def _is_old_statement(tokens: list[Token]) -> bool:
    """Whether a ``print`` or ``exec`` is a statement, and not a call like in Python 3."""
    if len(tokens) < 2:
        return False
    if tokens[1].text == "(":
        return closing_index(tokens, 1) < len(tokens) - 1
    return tokens[1].text not in ("=", ".", ",", ")", ":")


def _cast_end(tokens: list[Token], start: int) -> int | None:
    """Where the ``>`` is for the ``<`` of a cast."""
    depth = 0
    for at in range(start + 1, len(tokens)):
        text = tokens[at].text
        if text in CLOSING:
            depth += 1
        elif text in OPENING:
            depth -= 1
        elif depth == 0 and text == ">":
            return at if at > start + 1 else None
        if depth < 0:
            break
    return None


def _is_type(tokens: list[Token]) -> bool:
    """Whether an argument in brackets is a C type that Python can't read, like ``unsigned int`` or ``int*``."""
    if _is_buffer(tokens):
        return True
    if tokens[0].text == "new" or not all(
        token.kind in ("name", "number") or token.text in _IN_TYPES for token in tokens
    ):
        return False
    words = texts(tokens)
    if len(tokens) > 1 and is_plain_name(tokens[0]) and words[-1] in ("*", "**", "&"):
        return True
    for left, right in pairwise(tokens[at] for at in outside(tokens)):
        if is_plain_name(right) and (is_plain_name(left) or left.text in (")", "]")):
            return True
    return any(words[at : at + 3] == ["(", "*", ")"] for at in range(len(words)))


def _is_buffer(tokens: list[Token]) -> bool:
    """Whether this is a type like ``np.ndarray[int, ndim=2]``."""
    opening = opening_index(tokens, len(tokens) - 1) if tokens[-1].text == "]" else 0
    is_name = opening > 0 and all(token.text == "." or is_plain_name(token) for token in tokens[:opening])
    return is_name and first(tokens[opening + 1 : -1], "=") is not None


def _is_known_type(tokens: list[Token]) -> bool:
    """Whether this looks like a C type. What a function pointer has from its ``except`` on can be any code."""
    end = first(tokens, "except")
    type_ = tokens[:end]
    if not type_ or (end and type_[-1].text != ")") or (type_[0].kind != "name" and type_[0].text != "("):
        return False
    at_top = [tokens[at] for at in outside(type_)]
    return not any(
        keyword.iskeyword(token.text) or (token.kind == "op" and token.text not in _IN_TYPES) for token in at_top
    )


def _inner_type(tokens: list[Token]) -> tuple[int, int]:
    """Where the type is that another one is made of, like the ``const int`` in ``const int*``. Nowhere if it's none.

    That is all but the last thing after it, so the one in ``int* const`` is an ``int*``.
    """
    end = len(tokens) - 1
    is_qualified = tokens[0].text in ("const", "volatile")
    if brackets := [at for at in top_level(tokens, "(") if at > is_qualified]:  # what an `int* (*)(int)` returns
        return 0, brackets[0]
    if tokens[0].text == "(" and tokens[end].text == ")":
        return 1, end
    has_more = first(tokens, "*", "&") is not None and tokens[end].kind == "name"  # like the `const` in `int* const`
    if tokens[end].text == "]":
        end = opening_index(tokens, end)
        is_view = first(tokens[end + 1 : -1], ":") is not None
        has_more = is_view or tokens[end - 1].text in (*C_TYPES, "*", "&", "]")
    if end and (has_more or tokens[end].text in ("*", "&")):
        return 0, end
    return (1, len(tokens)) if is_qualified else (0, 0)


def is_only_a_type(tokens: list[Token]) -> bool:
    """The same, but not for a type with a name, like ``int x``."""
    if not _is_type(tokens):
        return False
    pairs = pairwise(tokens[at] for at in outside(tokens))
    return all(
        left.text in _BEFORE_TYPES or right.text in (*_NUMBER_TYPES, "const")
        for left, right in pairs
        if right.kind == "name" and (left.kind == "name" or left.text in ("*", "**", "&", "]", ")"))
    )


def _is_nameless(tokens: list[Token], kind: str | None) -> bool:
    """Whether a parameter is just a type, like in ``int f(int, Vec*)``. ``kind`` is None for a ``def``."""
    is_in_brackets = tokens[0].text == "(" and closing_index(tokens, 0) == len(tokens) - 1
    if tokens[-1].text in ("*", "**", "&") or is_in_brackets:
        return True
    if any(_pointer_name(tokens, at) for at in top_level(tokens, "(")):
        return False
    if texts(tokens[-2:-1]) == [")"] and tokens[-1].text not in _WORDS:  # `(int, int) name`
        return False
    at_top = list(outside(tokens))
    names = [tokens[at] for at in at_top if tokens[at].kind == "name" and (not at or tokens[at - 1].text != ".")]
    names = [name for name in names if name.text not in (*_BEFORE_TYPES, "nogil", "noexcept")]
    if len(names) != 1:
        return bool(names) and names[-1].text in _NUMBER_TYPES
    return len(tokens) > 1 or kind == DECLARATIONS or (kind is not None and names[0].text in C_TYPES)


def _is_declaration(tokens: list[Token]) -> bool:
    """For a line in a block of declarations: whether it is one."""
    if len(tokens) < 2 or tokens[0].kind == "string" or tokens[0].text in ("pass", "DEF", "include", "...", "@"):
        return False
    return not _is_edit(tokens)


def _is_edit(tokens: list[Token]) -> bool:
    """Whether this is an edit in a patch, like ``remove("int x")``, and not a constructor like ``A(int x)``."""
    opening = first(tokens, "(")
    if opening != 1 and (opening != 3 or tokens[1].text != "."):
        return False
    values = tokens[opening + 1 : opening + 3]
    is_ours = tokens[opening - 1].text in _markers.__all__
    return is_ours or values[0].kind in ("string", "number") or values[-1].text == "="


def _is_c_loop(tokens: list[Token]) -> bool:
    """``for i from 0 <= i < n`` or ``for 0 <= i < n``."""
    return first(tokens, "from") is not None or first(tokens, "in") is None


# MARK: - Where things are in a declaration


def _words_end(tokens: list[Token]) -> int:
    """Where the type starts, after words like ``cdef public``."""
    at = int(tokens[0].text in DECLARE)
    while at + 1 < len(tokens) and tokens[at].text in MODIFIERS:
        at += 1
    return at


def _function_name(tokens: list[Token], start: int) -> tuple[int, int] | None:
    """Where the name and the ``(`` are in ``int* name(int a) except -1``, None if a variable is declared."""
    if operator := _operator_name(tokens):
        return operator
    for at in top_level(tokens, "("):
        if at <= start or tokens[at - 1].text in ("const", "volatile"):  # a type, like in `cdef (int, int) name()`
            continue
        if pointer := _pointer_name(tokens, at):  # `int (*name)(int)`, or `int (*name(int a))(int)`
            return (pointer, pointer + 1) if tokens[pointer + 1].text == "(" else None
        name = at - 1
        while name > start and tokens[name].text == "]":  # `T name[T](T a)`
            name = opening_index(tokens, name) - 1
        if name > start and tokens[name].kind == "string":  # `int name "c_name"(int a)`
            name -= 1
        return (name, at) if tokens[name].kind == "name" else None
    return None


def _operator_name(tokens: list[Token]) -> tuple[int, int] | None:
    """The same for a C++ operator, like ``bint operator==(T other)``. These have no ``cdef``."""
    name = first(tokens, "operator") if tokens and tokens[0].text not in DECLARE else None
    brackets = [at for at in top_level(tokens, "(") if name is not None and at > name]
    if name is None or not brackets:
        return None
    is_call = len(brackets) > 1 and brackets[1] == name + 3  # `operator()(int a)`
    return name, brackets[is_call]


def _value(tokens: list[Token]) -> int | None:
    """Where the ``=`` in front of a value is."""
    operator = _operator_name(tokens)
    return next((at for at in top_level(tokens, "=") if not operator or at > operator[1]), None)


def _variable_name(tokens: list[Token], start: int) -> int | None:
    """Where the name is in ``int* name[3]``."""
    for at in top_level(tokens, "("):
        if at > start and (pointer := _pointer_name(tokens, at)):  # `int (*name)(int)`
            return pointer
    names = [at for at in outside(tokens) if at >= start and tokens[at].kind == "name"]
    return names[-1] if names else None


def _pointer_name(tokens: list[Token], opening: int) -> int | None:
    """Where the name is in ``(*name)`` or ``(__stdcall *name)``, None if the bracket is something else."""
    at = opening + 1
    if tokens[at].text in _CALLS:
        at += 1
    if tokens[at].text not in ("*", "**"):
        return None
    return next((i for i in range(at, closing_index(tokens, opening)) if tokens[i].kind == "name"), None)
