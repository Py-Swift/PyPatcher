"""Applies a folder of patch files to a folder of source files."""

from __future__ import annotations

import io
import re
import stat
import tokenize
from collections.abc import Iterator
from functools import partial
from pathlib import Path

from ._cython import Cython
from ._errors import PatchError, in_words
from ._patcher import Patcher
from ._writing import Copy, fill_code, is_in, is_same, mode_of, write

PYTHON = (".py", ".pyi")
CYTHON = (".pyx", ".pxd", ".pxi")


def patch_folder(patches: str | Path, source: str | Path, out: str | Path) -> list[Path]:
    """Patches the files in ``source`` that have a patch file at the same path in ``patches``.

    ``out`` becomes a copy of all that is in ``source``, with the patched files. What else is
    there already stays. If it's ``source`` itself, only the patched files are written.

    If any patch fails, nothing is written and the PatchError lists every failure. Returns the
    paths of the patched, added and removed files, inside of ``out``. The removed ones aren't
    there any more.
    """
    return list(apply_patches(patches, source, out))


def apply_patches(patches: str | Path, source: str | Path, out: str | Path) -> dict[Path, str | None]:
    """Does the work of ``patch_folder()``.

    Returns the code of the patched and added files by their paths inside of ``out``, and None
    for the files that a ``remove_file()`` has deleted.
    """
    patches, source, out = Path(patches), Path(source), Path(out)
    for folder in (patches, source):
        with in_words(folder, "read"):
            if not stat.S_ISDIR(mode_of(folder)):
                raise PatchError("not a folder", str(folder))
    if not is_same(source, out):
        _check_out(out, source, patches)
    results: dict[Path, str | None] = {}
    errors: list[PatchError] = []
    for patch in patch_files(patches):
        path = patch.relative_to(patches)
        try:
            is_changed, code = _patched(patch, source / path)
        except PatchError as error:
            errors.append(error)
        else:
            if is_changed:
                results[path] = code
    if errors:
        raise PatchError("\n".join(map(str, errors)))
    copy = Copy(source, out)
    places: dict[Path, Path] = {}
    for path in results:
        if (other := places.setdefault(copy.place(path), path)) != path:
            raise PatchError(f"this is for the same file as {patches / other}", str(patches / path))
    patched = {place: code for place, path in places.items() if (code := results[path]) is not None}
    removed = places.keys() - patched.keys()
    files = copy.files(patched, removed)
    for place, code in patched.items():
        like = source / places[place] if (source / places[place]).is_file() else patches / places[place]
        files[place] = partial(fill_code, code, like)
    write(files, removed)
    return results


def _check_out(out: Path, source: Path, patches: Path) -> None:
    """A copy has many files, so they shouldn't get between others."""
    if is_in(out, patches):
        message = "this is in the folder of the patch files, so the result would be patch files too. Use another folder"
        raise PatchError(message, str(out))
    for folder in (source, patches):
        if is_in(folder, out):
            message = f"{folder} is in this folder, so a copy could overwrite other files here. Use a new folder"
            raise PatchError(message, str(out))


def patch_files(folder: Path) -> list[Path]:
    """All patch files in a folder."""
    return sorted(path for path in _files_in(folder) if path.suffix in PYTHON + CYTHON)


def _files_in(folder: Path, outside: tuple[Path, ...] = ()) -> Iterator[Path]:
    """All files in a folder, also those in folders that are links."""
    real = folder.resolve()
    if real in outside:  # it's a link to a folder that it is in
        return
    with in_words(folder, "read"):
        paths = [(path, mode_of(path)) for path in folder.iterdir()]
    for path, mode in paths:
        if stat.S_ISDIR(mode):
            yield from _files_in(path, (*outside, real))
        elif stat.S_ISREG(mode):
            yield path
        elif path.is_symlink() and not path.name.startswith("."):  # editors have links like `.#a.py`
            raise PatchError(f"this link leads nowhere, there is no {path.readlink()}", str(path))


def _patched(patch: Path, original: Path) -> tuple[bool, str | None]:
    """Whether a patch file has something in it, and the code of the patched file then: None if it's removed."""
    with in_words(original, "read"):
        is_there = stat.S_ISREG(mode_of(original))
    code = _read(original) if is_there else None
    text = _read(patch)
    if code and re.search(r"(?m)^from py_patcher import \*", code):
        raise PatchError("this is a patch file itself. The folder with the patches comes first", str(original))
    try:
        patcher = Patcher(code, text, str(original), str(patch), cython=patch.suffix in CYTHON)
        return (False, None) if patcher.is_empty and is_there else (True, patcher.run())
    except PatchError:
        raise
    except Exception as error:
        error.add_note(f"This is a bug in py_patcher. It was at {patch}")
        raise


def _read(path: Path) -> str:
    with in_words(path, "read"):
        data = path.read_bytes()
    try:
        if path.suffix in CYTHON:
            encoding = Cython().encoding([line.decode("latin-1") for line in data.split(b"\n")[:2]])
        else:
            encoding, _ = tokenize.detect_encoding(io.BytesIO(data).readline)
        return data.decode(encoding)
    except (SyntaxError, LookupError, UnicodeDecodeError) as error:
        raise PatchError(f"can't be read as text: {error}", str(path)) from None
