"""The error for everything that can be wrong with a patch."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path


class PatchError(Exception):
    """A patch that can't be applied. The message starts with the place in the patch file."""

    def __init__(self, message: str, file: str | None = None, line: int | None = None):
        super().__init__(message)
        self.message = message
        self.file = file
        self.line = line

    def __str__(self) -> str:
        place = [str(part) for part in (self.file, self.line) if part is not None]
        return ": ".join([":".join(place), self.message]) if place else self.message

    def locate(self, file: str, line: int) -> PatchError:
        """Say where it happened, unless that is known already."""
        if self.file is None:
            self.file, self.line = file, self.line or line
        return self


@contextmanager
def in_words(path: Path, done: str) -> Iterator[None]:
    """Raise a PatchError if a file can't be ``done``, like "read"."""
    try:
        yield
    except OSError as error:
        raise PatchError(f"can't be {done}: {error.strerror or error}", str(path)) from None


def in_lines(numbers: list[int]) -> str:
    """``line 3`` or ``lines 3, 5 and 8``, of the original."""
    known = sorted({number for number in numbers if number})
    if not known:
        return "code this patch added"
    if len(known) == 1:
        return f"line {known[0]}"
    return f"lines {', '.join(map(str, known[:-1]))} and {known[-1]}"
