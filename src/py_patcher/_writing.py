"""Writes files, all of them or none, and what a copy of a folder needs."""

from __future__ import annotations

import errno
import os
import re
import shutil
import stat
import tempfile
import time
from collections.abc import Callable, Collection, Iterator, Mapping
from functools import partial
from pathlib import Path, PurePath

from ._errors import PatchError, in_words

#: Fills a file. It's an empty one at first.
Writer = Callable[[str], object]

#: How the names of files start that don't have their own name yet.
_TEMPORARY = ".pypatcher-"


class Copy:
    """A copy of ``source`` in ``out``, where other files can be already. If these are the same folder, it's just that.

    A link to something in ``source`` leads to the same thing in the copy. In place of any other link, the copy has
    what that leads to. So it's complete, and writing to it changes nothing outside of it.
    """

    def __init__(self, source: Path, out: Path) -> None:
        self.source = source
        self.out = out
        self.real_source = real(source)
        self.is_in_place = is_same(source, out)
        self.began = time.time_ns()

    def files(self, patched: Mapping[Path, str], removed: Collection[Path] = ()) -> dict[Path, Writer | None]:
        """What to write, None for a folder. ``patched`` is the code of the files that get other code, by their places.

        ``removed`` are the places of the files that the copy doesn't get.

        Cython and setuptools only work again on files that are newer than their last result. So a new copy has the
        times of the original files. In one that is there already, a file that is gone or changed can mean that it has
        results from other code. So can a removed file that is still there. Then all files get a new time, in the order
        of the old ones. The patched files are newer in any case, but another ``setup.py`` can also change what is made
        from the other files.
        """
        if self.is_in_place:
            return {}
        with in_words(self.out, "read"):
            is_new = not mode_of(self.out) or not any(self.out.iterdir())
        files: dict[Path, Writer | None] = {}
        originals: dict[Path, Path] = {}
        scripts = [place for place in patched if place.parent == self.out and place.suffix == ".py"]
        is_changed = is_new or not all(_has_code(place, patched[place]) for place in scripts)
        for place, what in self._files_in(self.source, (self.real_source, *self.real_source.parents)):
            if place in removed:
                is_changed = is_changed or os.path.lexists(place)
            elif isinstance(what, str):
                files[place] = partial(_fill_link, what)
                is_changed = is_changed or not os.path.islink(place) or os.readlink(place) != what
            elif what is None:
                files[place] = None
            elif place not in patched:
                originals[place] = what
        if is_changed or not all(_has_same_content(original, place) for place, original in originals.items()):
            times = {place: _time_of(original) for place, original in originals.items()}
            if not is_new:
                new = {old: self.began + 1000 * at for at, old in enumerate(sorted({*times.values()}))}
                times = {place: new[old] for place, old in times.items()}
            files.update((place, partial(_fill_copy, originals[place], times[place])) for place in originals)
        return files

    def _files_in(self, folder: Path, outside: tuple[Path, ...]) -> Iterator[tuple[Path, Path | str | None]]:
        """What the places in the copy get: a folder for None, a link for a text, or the content of another file."""
        place = self._place(folder)
        if folder != self.source and os.path.islink(place):
            raise PatchError("can't be written, because it's a link to another folder", str(place))
        yield place, None
        with in_words(folder, "read"):
            paths = sorted(folder.iterdir())
        for path in paths:
            place = self._place(path)
            with in_words(path, "read"):
                if is_same(path, self.out):  # it can be in ``source``
                    continue
                link = self._link(path, place.parent) if path.is_symlink() else None
                mode = 0 if link else path.stat().st_mode
            if link:
                yield place, link
            elif path.name == ".git" and self._leave_out(path, place, mode):
                continue
            elif stat.S_ISDIR(mode) and real(path) not in outside:  # or else it's a link to a folder that it is in
                yield from self._files_in(path, (*outside, real(path), *real(path).parents))
            elif stat.S_ISREG(mode):
                yield place, path

    def _place(self, path: Path) -> Path:
        return self.out / path.relative_to(self.source)

    def _link(self, path: Path, folder: Path) -> str | None:
        """What to write into a link in ``folder``, None if there has to be what it leads to."""
        if real(path).is_relative_to(self.real_source):
            return os.path.relpath(self.out / real(path).relative_to(self.real_source), folder)
        return None if mode_of(path) else os.readlink(path)

    def _leave_out(self, path: Path, place: Path, mode: int) -> bool:
        """Whether to leave out a ``.git``. If the copy has one already, it can't be a mixture of two.

        The one of a submodule is a file that says where the repository is, and that would be wrong in the copy.
        """
        if stat.S_ISREG(mode):
            with in_words(path, "read"):
                leads_to = path.read_text("utf-8", "replace").removeprefix("gitdir:").strip()
            return not (os.path.isabs(leads_to) or is_in(path.parent / leads_to, self.source))
        if not os.path.exists(place):
            return False
        with in_words(path, "read"):
            versions = _versions_in(path)
        with in_words(place, "read"):
            if versions == _versions_in(place):
                return True
        message = f"this isn't like {path}. If {self.out} is an old copy, delete it. If not, use another folder"
        raise PatchError(message, str(place))

    def place(self, path: Path) -> Path:
        """Where a patched file goes to. If it's in a linked folder, that is where the link leads to."""
        inside = next(one for one in path.parents if real(self.source / one).is_relative_to(self.real_source))
        folder = real(self.source / inside).relative_to(self.real_source)
        place = self.out / folder / path.relative_to(inside)
        for above in () if self.is_in_place else place.relative_to(self.out).parents:
            if above.name and os.path.islink(self.out / above):
                raise PatchError("can't be written, because it's a link to another folder", str(self.out / above))
        return place


def fill_code(code: str, like: Path, path: str) -> None:
    """Fill a file with code, and give it the permissions of another one.

    It has to be newer than the files that were copied, like the C code that a library comes with. That's why it gets
    the exact time: Linux would take the one of its last tick, which can be before that.
    """
    _fill(code.encode(), like, time.time_ns(), path)


def _fill_copy(original: Path, time_of_change: int, path: str) -> None:
    with in_words(original, "read"):
        code = original.read_bytes()
    _fill(code, original, time_of_change, path)


def _fill(code: bytes, like: Path, time_of_change: int, path: str) -> None:
    Path(path).write_bytes(code)
    shutil.copymode(like, path)
    os.utime(path, ns=(time_of_change, time_of_change))


def _fill_link(leads_to: str, path: str) -> None:
    os.unlink(path)
    os.symlink(leads_to, path)


def write(files: Mapping[Path, Writer | None], removed: Collection[Path] = ()) -> None:
    """Make files, and folders where there is None, and delete the ``removed`` files that are there.

    If one of the files can't be written or deleted, none is.

    New files take the place of the old ones, instead of being written into them:
    uv links the files of an environment to its cache, and writing into one
    would patch every other environment too.
    """
    for path in files:
        for folder in path.parents:
            if files.get(folder):
                raise PatchError("can't be a folder, because there is a file or a link", str(folder))
    written: dict[Path, str] = {}
    tried: dict[Path, str] = {}  # a file can be deleted from a folder where one can be made
    try:
        for path, fill in files.items():
            with in_words(path, "written"):
                (path.parent if fill else path).mkdir(parents=True, exist_ok=True)
                if fill:
                    written[path] = _temporary(path, "written")
                    fill(written[path])
        for path in removed:
            with in_words(path, "removed"):
                if mode_of(path) or path.is_symlink():
                    tried[path] = _temporary(path, "removed")
        for path in [*written]:
            with in_words(path, "written"):
                os.replace(written[path], path)
                del written[path]
        for path in tried:
            with in_words(path, "removed"):
                os.unlink(path)
    finally:
        for temporary in (*written.values(), *tried.values()):
            Path(temporary).unlink(missing_ok=True)


def _temporary(path: Path, done: str) -> str:
    """A new, empty file in the folder of one that gets ``done``, like "written"."""
    if stat.S_ISDIR(mode_of(path)) and not path.is_symlink():
        raise PatchError(f"can't be {done}, because it's a folder", str(path))
    handle, temporary = tempfile.mkstemp(dir=path.parent, prefix=_TEMPORARY)
    os.close(handle)
    return temporary


#: What a build makes in the folder of a library.
_BUILT = re.compile(r"(build|dist)/|(.*/)?(__pycache__|[^/]+\.egg-info)/|.*\.(so|pyd)$")


def other_files(source: Path, out: Path, patched: list[Path]) -> list[Path]:
    """The files and links in ``out`` that aren't from ``source``, a patch or a build.

    Hidden ones aren't in there, except for what is left of a run that was stopped.
    """
    found = (path.relative_to(out) for path in out.rglob("*") if os.path.isfile(path) or os.path.islink(path))
    return sorted(
        path
        for path in found
        if not os.path.lexists(source / path)
        and path not in patched
        and not _BUILT.match(path.as_posix())
        and not any(part.startswith(".") and not part.startswith(_TEMPORARY) for part in path.parts)
        and not (path.suffix in (".c", ".cpp") and os.path.exists(out / path.with_suffix(".pyx")))
    )


#: What another file is read for in Cython. A line can have more than one name, and brackets around these.
_READS = re.compile(
    r"""^[ \t]*(?:include[ \t]*["']([^"'\n]+)|(?:from[ \t]+([.\w]+)[ \t]+)?cimport\b[ \t]*(\([^)]*\)|[^#\n]*))""",
    re.MULTILINE,
)


def old_c_files(source: Path, out: Path, patched: list[Path]) -> list[Path]:
    """The C code in ``out`` that Cython has made from the patched files before that.

    It can also be from a patch that is gone now. Then ``source`` doesn't have it, and it's older than the file next to
    it, because all files have got new times.
    """
    changed = _with_what_reads_it(out, patched)
    found = []
    for path in sorted(out.rglob("*.c*")):
        place = path.relative_to(out)
        if path.suffix not in (".c", ".cpp") or _BUILT.match(place.as_posix()) or not _is_from_cython(path):
            continue
        beside = [place.with_suffix(suffix) for suffix in (".py", ".pyx", ".pxd")]
        is_older = any(mode_of(out / one) and _time_of(path) < _time_of(out / one) for one in beside)
        if not changed.isdisjoint(beside) or (is_older and not os.path.lexists(source / place)):
            found.append(place)
    return found


def _is_from_cython(path: Path) -> bool:
    with in_words(path, "read"):
        if not stat.S_ISREG(mode_of(path)):
            return False
        with path.open("rb") as file:
            return file.readline().startswith(b"/* Generated by Cython")


def _with_what_reads_it(out: Path, patched: list[Path]) -> set[Path]:
    """The patched files, and those in ``out`` that have an ``include`` or a ``cimport`` of one, also through others."""
    found = [*patched]
    todo = [one for one in found if one.suffix in (".pxi", ".pxd")]
    paths = [path for path in out.rglob("*.p*") if path.suffix in (".pyx", ".pxd", ".pxi")] if todo else []
    reads = {path.relative_to(out): _read_in(path, path.relative_to(out)) for path in paths}
    for one in todo:
        parts = PurePath("/", one.with_suffix("") if one.suffix == ".pxd" else one).parts
        parts = parts[:-1] if parts[-1] == "__init__" else parts
        more = [place for place, names in reads.items() if any(parts[-len(name) :] == name for name in names)]
        found += more
        todo += [place for place in more if place.suffix != ".pyx" and place not in todo]
    return {*found}


def _read_in(path: Path, place: Path) -> set[tuple[str, ...]]:
    """What a Cython file reads: the parts of paths in a folder that is the ``/``, or of the ends of paths.

    Modules have no suffix there.
    """
    with in_words(path, "read"):
        code = path.read_text("latin-1") if stat.S_ISREG(mode_of(path)) else ""
    found = set[tuple[str, ...]]()
    for file, package, names in _READS.findall(code):
        if file:
            is_there = os.path.exists(path.parent / file)
            found.add(PurePath(os.path.normpath(Path("/", place.parent, file)) if is_there else file).parts)
        start = f"{package.rstrip('.')}." if package.strip(".") else package
        for module in [package, *(start + name for name in re.findall(r"[.\w]+", names))]:
            above = len(module) - len(module.lstrip("."))
            found.add((*(PurePath("/", place).parts[:-above] if above else ()), *filter(None, module.split("."))))
    return found - {()}


def real(path: Path) -> Path:
    """The path without links in it, also if there is nothing yet."""
    return Path(os.path.realpath(path))


def mode_of(path: Path) -> int:
    """What is there, as a mode for ``stat``. It's 0 for nothing, also at the end of a link.

    If it isn't allowed to look, that is an error. Since Python 3.14, ``path.exists()`` says that nothing is there then.
    """
    try:
        return path.stat().st_mode
    except OSError as error:
        if error.errno in (errno.ENOENT, errno.ENOTDIR, errno.ELOOP):
            return 0
        raise


def is_same(path: Path, other: Path) -> bool:
    """If both are the same file or folder. Their names can be different, like in upper and lower case."""
    return os.path.exists(path) and os.path.exists(other) and os.path.samefile(path, other)


def is_in(path: Path, folder: Path) -> bool:
    """If that is ``folder`` or something in it, or a link to that, also if there is nothing yet."""
    ways = real(path), Path(os.path.abspath(path))
    return any(is_same(one, folder) for way in ways for one in (way, *way.parents))


def _time_of(path: Path) -> int:
    with in_words(path, "read"):
        return path.stat().st_mtime_ns


def _versions_in(repository: Path) -> dict[str, bytes]:
    """What says which version is checked out in a git repository, and which branches and tags there are."""
    files = [repository / name for name in ("HEAD", "packed-refs", "shallow", "reftable/tables.list")]
    files += [path for name in ("heads", "tags") for path in (repository / "refs" / name).rglob("*")]
    return {path.relative_to(repository).as_posix(): path.read_bytes() for path in files if stat.S_ISREG(mode_of(path))}


def _has_code(path: Path, code: str) -> bool:
    with in_words(path, "read"):
        return os.path.isfile(path) and path.read_bytes() == code.encode()


def _has_same_content(path: Path, other: Path) -> bool:
    if os.path.islink(other) or not os.path.isfile(other):
        return False
    with in_words(path, "read"):
        status, code = path.stat(), path.read_bytes()
    with in_words(other, "read"):
        return status.st_mode == other.stat().st_mode and code == other.read_bytes()
