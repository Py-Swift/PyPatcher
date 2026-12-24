"""Applies a folder of patch files to a folder of source files."""

from __future__ import annotations

import io
import os
import shutil
import tempfile
import tokenize
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from ._cython import Cython
from ._errors import PatchError
from ._patcher import Patcher

PYTHON = (".py", ".pyi")
CYTHON = (".pyx", ".pxd", ".pxi")


def patch_folder(patches: str | Path, source: str | Path, out: str | Path) -> list[Path]:
    """Patches the files in ``source`` that have a patch file at the same path in ``patches``.

    The results go to the same paths in ``out``, which can be ``source`` itself.
    If any patch fails, nothing is written and the PatchError lists every
    failure. Returns the paths of the patched and added files, inside of ``out``.
    """
    patches, source, out = Path(patches), Path(source), Path(out)
    for folder in (patches, source):
        if not folder.is_dir():
            raise PatchError("not a folder", str(folder))
    results: dict[Path, str] = {}
    errors: list[PatchError] = []
    for patch in patch_files(patches):
        path = patch.relative_to(patches)
        try:
            code = _patched(patch, source / path)
        except PatchError as error:
            errors.append(error)
        else:
            if code is not None:
                results[path] = code
    if errors:
        raise PatchError("\n".join(map(str, errors)))
    _write(
        {out / path: code for path, code in results.items()},
        {out / path: source / path if (source / path).is_file() else patches / path for path in results},
    )
    return list(results)


def patch_files(folder: Path) -> list[Path]:
    """All patch files in a folder."""
    return sorted(path for path in _files_in(folder) if path.suffix in PYTHON + CYTHON)


def _files_in(folder: Path, outside: tuple[Path, ...] = ()) -> Iterator[Path]:
    """All files in a folder, also those in folders that are links."""
    real = folder.resolve()
    if real in outside:  # it's a link to a folder that it is in
        return
    with _in_words(folder, "read"):
        paths = [(path, path.is_dir()) for path in folder.iterdir()]
    for path, is_folder in paths:
        if is_folder:
            yield from _files_in(path, (*outside, real))
        elif path.is_file():
            yield path
        elif path.is_symlink() and not path.name.startswith("."):  # editors have links like `.#a.py`
            raise PatchError(f"this link leads nowhere, there is no {path.readlink()}", str(path))


def _patched(patch: Path, original: Path) -> str | None:
    """The code of a patched file, None if the patch file has nothing in it."""
    with _in_words(original, "read"):
        is_there = original.is_file()
    code = _read(original) if is_there else None
    text = _read(patch)
    try:
        patcher = Patcher(code, text, str(original), str(patch), cython=patch.suffix in CYTHON)
        return None if patcher.is_empty and is_there else patcher.run()
    except PatchError:
        raise
    except Exception as error:
        error.add_note(f"This is a bug in py_patcher. It was at {patch}")
        raise


@contextmanager
def _in_words(path: Path, done: str) -> Iterator[None]:
    """Raise a PatchError if a file can't be ``done``, like "read"."""
    try:
        yield
    except OSError as error:
        raise PatchError(f"can't be {done}: {error.strerror or error}", str(path)) from None


def _read(path: Path) -> str:
    with _in_words(path, "read"):
        data = path.read_bytes()
    try:
        if path.suffix in CYTHON:
            encoding = Cython().encoding([line.decode("latin-1") for line in data.split(b"\n")[:2]])
        else:
            encoding, _ = tokenize.detect_encoding(io.BytesIO(data).readline)
        return data.decode(encoding)
    except (SyntaxError, LookupError, UnicodeDecodeError) as error:
        raise PatchError(f"can't be read as text: {error}", str(path)) from None


def _write(files: dict[Path, str], like: dict[Path, Path]) -> None:
    """Writes files, each with the permissions of another one. If one of them can't be written, none is.

    New files take the place of the old ones, instead of being written into them:
    uv links the files of an environment to its cache, and writing into one
    would patch every other environment too.
    """
    written: dict[Path, str] = {}
    try:
        for path, code in files.items():
            with _in_words(path, "written"):
                path.parent.mkdir(parents=True, exist_ok=True)
                if path.is_dir():
                    raise PatchError("can't be written, because it's a folder", str(path))
                handle, written[path] = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.")
                with os.fdopen(handle, "wb") as file:
                    file.write(code.encode())
                shutil.copymode(like[path], written[path])
        for path in files:
            with _in_words(path, "written"):
                os.replace(written[path], path)
                del written[path]
    finally:
        for temporary in written.values():
            os.unlink(temporary)
