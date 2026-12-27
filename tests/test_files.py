"""Folders of patch files, and the command line."""

import ast
import os
import subprocess
import sys
import time
import tomllib
from importlib.metadata import EntryPoint
from pathlib import Path

import pytest

from helpers import refused
from py_patcher import PatchError, patch_folder, patch_source
from py_patcher.__main__ import main


def write(folder: Path, files: dict[str, str | bytes]) -> Path:
    for name, content in files.items():
        path = folder / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content if isinstance(content, bytes) else content.encode())
    return folder


def files(folder: Path) -> dict[str, bytes]:
    return {path.relative_to(folder).as_posix(): path.read_bytes() for path in folder.rglob("*") if path.is_file()}


@pytest.fixture
def source(tmp_path) -> Path:
    return write(
        tmp_path / "source",
        {
            "the_lib/__init__.py": "x = 1\n",
            "the_lib/abc.py": "def f():\n    return 1\n",
            "the_lib/abc.pyi": "def f() -> None: ...\n",
            "the_lib/fast.pyx": "cdef int f():\n    return 1\n",
            "the_lib/fast.pxd": "cdef int f()\n",
            "the_lib/untouched.py": "x = 1  # a comment\n",
        },
    )


@pytest.fixture
def patches(tmp_path) -> Path:
    return write(
        tmp_path / "patches",
        {
            "the_lib/__init__.py": "",
            "the_lib/abc.py": "from py_patcher import *\n\n@override\ndef f():\n    return 2\n",
            "the_lib/abc.pyi": "@override\ndef f() -> int: ...\n",
            "the_lib/fast.pyx": "@override\ncdef long f():\n    return 2\n",
            "the_lib/fast.pxd": "cdef long f()\n",
            "README.md": "Not a patch.",
        },
    )


RESULT = {
    "the_lib/abc.py": b"def f():\n    return 2\n",
    "the_lib/abc.pyi": b"def f() -> int:\n    ...\n",
    "the_lib/fast.pxd": b"cdef long f()\n",
    "the_lib/fast.pyx": b"cdef long f():\n    return 2\n",
}


def test_to_another_folder(source, patches, tmp_path):
    """The whole library goes there, so that a wheel can be made from it."""
    write(source, {"pyproject.toml": "[project]\n", "the_lib/logo.png": b"\x89PNG\r\n\xff", "the_lib/.hidden": ""})
    write(source, {"run.sh": "#!/bin/sh\n"}).joinpath("run.sh").chmod(0o755)
    (source / "empty").mkdir()
    before = files(source)
    assert patch_folder(patches, source, tmp_path / "a/new/out") == [Path(name) for name in RESULT]
    assert files(tmp_path / "a/new/out") == before | RESULT
    assert (tmp_path / "a/new/out/run.sh").stat().st_mode & 0o777 == 0o755
    assert (tmp_path / "a/new/out/empty").is_dir()
    assert files(source) == before


def test_links_in_a_copy(source, patches, tmp_path):
    """They lead to the copy too, and nothing outside of it is patched through them."""
    lib, out = source / "the_lib", tmp_path / "out"
    elsewhere = write(tmp_path / "elsewhere", {"abc.py": "def f():\n    return 1\n", "sub/b.py": "b"})
    (elsewhere / "sub" / "back").symlink_to(lib)
    (elsewhere / "sub" / "loop").symlink_to(elsewhere)
    (lib / "same.py").symlink_to("untouched.py")
    (lib / "absolute.py").symlink_to(lib / "abc.py")
    (lib / "up").symlink_to("..")
    (source / "old_name").symlink_to("the_lib")
    (source / "other").symlink_to(elsewhere)
    (source / "other.py").symlink_to("../elsewhere/abc.py")
    (source / "gone").symlink_to("/not/there")
    (source / "all").symlink_to(tmp_path)
    write(patches, {"other/abc.py": (patches / "the_lib/abc.py").read_bytes()})
    write(patches, {"other.py": (patches / "the_lib/abc.py").read_bytes()})
    (patches / "the_lib").rename(patches / "old_name")
    before = files(tmp_path)
    for _ in range(2):
        patch_folder(patches, source, out)
        links = {path.relative_to(out).as_posix(): os.readlink(path) for path in out.rglob("*") if path.is_symlink()}
        assert links == {
            "the_lib/same.py": "untouched.py",
            "the_lib/absolute.py": "abc.py",
            "the_lib/up": "..",
            "old_name": "the_lib",
            "other/sub/back": "../../the_lib",
            "gone": "/not/there",
        }
        assert (out / "the_lib/absolute.py").read_bytes() == RESULT["the_lib/abc.py"]
        assert (out / "other/abc.py").read_bytes() == (out / "other.py").read_bytes() == RESULT["the_lib/abc.py"]
        assert (out / "other/sub/b.py").read_bytes() == b"b"
        assert sorted(path.name for path in out.iterdir()) == ["gone", "old_name", "other", "other.py", "the_lib"]
        assert files(tmp_path).items() >= before.items()


def test_a_copy_in_the_source(source, patches):
    before = files(source)
    for _ in range(2):
        patch_folder(patches, source, source / "build")
        assert files(source / "build") == before | RESULT
    assert files(source).items() >= before.items()


def test_a_copy_where_files_are_already(source, patches, tmp_path, capsys):
    out = write(tmp_path / "out", {"the_lib/abc.py": "old", "the_lib/untouched.py": "old", "the_lib/__pycache__/a": ""})
    # what a build makes is no reason for a note
    write(out, {".hidden/a.py": "", "build/lib/the_lib/a.py": "", "src/the_lib.egg-info/top_level.txt": ""})
    write(out, {"the_lib/fast.c": "", "the_lib/fast.cpython-313-darwin.so": ""})
    command = [str(patches), str(source), "-o", str(out)]
    assert main(command) == 0
    assert files(out).items() >= (files(source) | RESULT).items()
    assert "note" not in capsys.readouterr().out
    write(patches, {"the_lib/new.py": "add_file()\n"})
    assert main(command) == 0
    assert "note" not in capsys.readouterr().out
    (patches / "the_lib/new.py").unlink()
    write(out, {"the_lib/older.py": ""})
    assert main(command) == 0
    assert capsys.readouterr().out.splitlines()[-2:] == [
        f"copied all other files of {source} to {out}",
        f"note: {out} has files that aren't from {source}: the_lib/new.py, the_lib/older.py. They can get into the "
        f"wheel. Delete {out} and run this again if you don't want them",
    ]
    # links too, and what is left of a run that was stopped
    write(out, {"the_lib/.pypatcher-1a2b": ""})
    (out / "a").symlink_to("the_lib")
    assert main(command) == 0
    said = "a, the_lib/.pypatcher-1a2b, the_lib/new.py and 1 more"
    assert f"aren't from {source}: {said}. They can" in capsys.readouterr().out


def test_the_time_of_a_copy(source, patches, tmp_path):
    """Cython and setuptools only work again on files that are newer than their last result."""
    lib, out = source / "the_lib", tmp_path / "out" / "the_lib"
    write(lib, {"fast.c": "from the original"})
    for path in lib.iterdir():
        os.utime(path, (1, 1))
    os.utime(lib / "untouched.py", (2, 2))

    def times() -> dict[str, float]:
        return {path.name: path.stat().st_mtime for path in out.iterdir()}

    def build() -> float:
        write(out, {"fast.c": "from the patched file"})
        time.sleep(0.02)
        return time.time()

    began = time.time()
    patch_folder(patches, source, out.parent)
    old = {"__init__.py": 1, "fast.c": 1, "untouched.py": 2}
    assert {name: changed for name, changed in times().items() if changed < began} == old
    assert {f"the_lib/{name}" for name, changed in times().items() if changed >= began} == {*RESULT}
    time.sleep(0.02)
    again = time.time()
    patch_folder(patches, source, out.parent)  # nothing has changed, so there is nothing to build again
    assert {name: changed for name, changed in times().items() if changed < again} == old
    built = build()
    patch_folder(patches, source, out.parent)
    assert (out / "fast.c").read_text() == "from the original"
    assert built <= times()["__init__.py"] == times()["fast.c"] < times()["untouched.py"]
    assert times()["untouched.py"] < min(times()[Path(name).name] for name in RESULT)
    built = build()
    for name in "abc.py", "fast.pyx", "fast.pxd":
        (patches / "the_lib" / name).unlink()
    patch_folder(patches, source, out.parent)
    assert files(out) == files(lib) | {"abc.pyi": RESULT["the_lib/abc.pyi"]}
    assert built <= times()["fast.c"] == times()["fast.pyx"] == times()["fast.pxd"] < times()["untouched.py"]


def test_the_time_of_what_a_build_reads(source, patches, tmp_path):
    """The patched `setup.py`, or a link that leads to another file now, can change what is made from the others."""
    out = tmp_path / "out"
    write(source, {"setup.py": "setup(a=1)\n", "one.py": "1", "two.py": "2"})
    (source / "link.py").symlink_to("one.py")

    def is_new() -> bool:
        time.sleep(0.02)
        began = time.time()
        patch_folder(patches, source, out)
        changed = {(out / "the_lib" / name).stat().st_mtime >= began for name in ("__init__.py", "untouched.py")}
        assert len(changed) == 1
        return changed.pop()

    write(patches, {"setup.py": "replace('1', '2')\n"})
    assert [is_new(), is_new()] == [False, False]
    write(patches, {"setup.py": "replace('1', '3')\n"})
    assert [is_new(), is_new()] == [True, False]
    (source / "link.py").unlink()
    (source / "link.py").symlink_to("two.py")
    assert [is_new(), is_new()] == [True, False]
    (patches / "setup.py").unlink()
    assert [is_new(), is_new()] == [True, False]


def test_the_time_of_old_results(source, patches, tmp_path):
    """The library can have some that are older than its code. A build makes these again, in the copy too."""
    lib, out = source / "the_lib", tmp_path / "out" / "the_lib"
    write(lib, {"other.pyx": "x = 1\n", "other.c": "from something older"})
    os.utime(lib / "other.c", (1, 1))
    for name in "nothing.txt", "other.c", "other.pyx":
        if (out / name).exists():
            write(out, {"other.c": "from a build"})
            (out / name).unlink()
        patch_folder(patches, source, out.parent)
        assert (out / "other.c").read_text() == "from something older"
        assert (out / "other.c").stat().st_mtime_ns < (out / "other.pyx").stat().st_mtime_ns


def test_a_repository_in_a_copy(source, patches, tmp_path):
    """The version of the wheel can be from there, so it has to be all from the source, or nothing is written."""
    out = tmp_path / "out"
    head = {".git/HEAD": "ref: refs/heads/main\n", ".git/config": "[core]\n"}
    write(source, {**head, ".git/refs/heads/main": "1\n", ".git/refs/tags/v1/a": "1\n"})
    write(source, {"sub/.git": "gitdir: ../.git/modules/sub\n", "linked/.git": f"gitdir: {tmp_path}/repo\n"})
    patch_folder(patches, source, out)
    assert files(out) == files(source) | RESULT
    write(source, {".git/index": "new"})
    write(out, {".git/index": "changed", ".git/config": "[user]\n"})  # nothing about the version
    patch_folder(patches, source, out)
    assert files(out) == files(source) | RESULT | {".git/index": b"changed", ".git/config": b"[user]\n"}
    message = f"{out}/.git: this isn't like {source}/.git. If {out} is an old copy, delete it. If not, use another"
    for change in {"HEAD": "1\n"}, {"refs/heads/main": "2\n"}, {"packed-refs": "2 refs/tags/v2\n"}, {"shallow": "1\n"}:
        write(source / ".git", change)
        before = files(tmp_path)
        with pytest.raises(PatchError) as error:
            patch_folder(patches, source, out)
        assert str(error.value).startswith(message)
        assert files(tmp_path) == before
        write(out / ".git", change)
        patch_folder(patches, source, out)


def test_a_submodule(source, patches, tmp_path):
    """Its ``.git`` is a file with the way to the repository, which would be a wrong one in another place."""
    write(source, {".git": "gitdir: ../.git/modules/source\n"})
    patch_folder(patches, source, tmp_path / "out")
    assert files(tmp_path / "out") == {name: code for name, code in (files(source) | RESULT).items() if name != ".git"}


def test_a_link_up_in_a_linked_folder(source, patches, tmp_path):
    """Or else the copy would have everything that is around it."""
    write(tmp_path / "elsewhere", {"b/c.txt": "c", "other.txt": "other"})
    (tmp_path / "elsewhere/b/up").symlink_to("..")
    (source / "b").symlink_to(tmp_path / "elsewhere/b")
    patch_folder(patches, source, tmp_path / "out")
    assert sorted(path.name for path in (tmp_path / "out/b").iterdir()) == ["c.txt"]


@pytest.mark.parametrize("link", ["work/lib", "work/patches", "patches/out"])
def test_a_link_to_where_a_copy_cannot_go(source, patches, tmp_path, link):
    """The copy would overwrite the files there."""
    folders = {"patches": patches, "lib": source, "out": tmp_path / "work"}
    folders["out"].mkdir()
    name = Path(link).name
    (tmp_path / link).symlink_to(folders[name])
    folders[name] = tmp_path / link
    before = files(tmp_path)
    with pytest.raises(PatchError, match=r"this is in the folder of|is in this folder, so a copy could overwrite"):
        patch_folder(*folders.values())
    assert files(tmp_path) == before


@pytest.mark.parametrize(
    ("out", "message"),
    [
        (".", "{0}/source is in this folder, so a copy could overwrite other files here. Use a new folder"),
        ("work", "{0}/work/patches is in this folder, so a copy could overwrite other files here. Use a new folder"),
        ("work/patches", "this is in the folder of the patch files, so the result would be patch files too. Use an"),
        ("work/patches/new", "this is in the folder of the patch files, so the result would be patch files too. Use"),
    ],
)
def test_where_a_copy_cannot_go(source, patches, tmp_path, out, message):
    (tmp_path / "work").mkdir()
    patches = patches.rename(tmp_path / "work" / "patches")
    before = files(tmp_path)
    with pytest.raises(PatchError) as error:
        patch_folder(patches, source, tmp_path / out)
    assert str(error.value).startswith(f"{tmp_path / out}: {message.format(tmp_path)}")
    assert files(tmp_path) == before


def test_in_place(source, patches):
    before = files(source)
    patch_folder(str(patches), str(source), str(source))
    assert files(source) == before | RESULT


def test_all_or_nothing(source, patches):
    write(patches, {"the_lib/gone.py": "x = 1\n", "the_lib/untouched.py": "\n@remove\ndef g(): ...\n"})
    write(patches, {"the_lib/__init__.py": "x = 'é'\n".encode("latin-1")})
    before = files(source)
    with pytest.raises(PatchError) as error:
        patch_folder(patches, source, source)
    wrong, gone, missing = str(error.value).splitlines()
    assert wrong.startswith(f"{patches}/the_lib/__init__.py: can't be read as text: ")
    assert gone.startswith(f"{patches}/the_lib/gone.py: there is no {source}/the_lib/gone.py to patch. For a new file")
    assert missing == f"{patches}/the_lib/untouched.py:3: there is no `g` in the file"
    assert files(source) == before


def test_new_files(source, tmp_path):
    code = '"""Doc."""\nimport b\nfrom a import c\nimport d\nfrom a import e\n\ndef f():\n    return 1\n'
    patches = write(
        tmp_path / "patches",
        {
            "the_lib/more/__init__.py": "from py_patcher import *\nadd_file()\n",
            "the_lib/more/new.py": f"{code}\nadd_file()\n",
            "the_lib/more/new.pyx": "# cython: boundscheck=False\n# why\nadd_file()\ncdef int x = 1\n",
            "the_lib/more/cpp.pyx": "add_file()\n\n# distutils: language = c++\n\ncdef int x = 1\n# y\n",
        },
    )
    (patches / "the_lib/more/new.py").chmod(0o744)
    patch_folder(patches, source, source)
    assert (source / "the_lib/more/__init__.py").read_bytes() == b""
    assert ast.dump(ast.parse((source / "the_lib/more/new.py").read_text())) == ast.dump(ast.parse(code))
    assert (source / "the_lib/more/new.py").stat().st_mode & 0o777 == 0o744
    assert (source / "the_lib/more/new.pyx").read_text() == "# cython: boundscheck=False\n# why\ncdef int x = 1\n"
    assert (source / "the_lib/more/cpp.pyx").read_text() == "# distutils: language = c++\ncdef int x = 1\n"
    with pytest.raises(PatchError, match=r"new.py: .*/source/the_lib/more/new.py is there already, so add_file\(\)"):
        patch_folder(patches, source, source)


@pytest.mark.parametrize(
    ("patch", "message"),
    [
        ("add_file('x')", "patch.py:1: add_file() has no arguments"),
        ("add_file()\n@add\ndef f(): ...", "patch.py:2: `add` can't be in a new file"),
        ("add_file()\ndef f():\n    add_file()", "patch.py:3: `add_file` can't be in a new file"),
        ("add_file()\ndef f():\n    remove_file()", "patch.py:3: `remove_file` can't be in a new file"),
        ("remove_file()", "patch.py: there is no a.py, so remove_file() can't remove it"),
        ("x = 1", "patch.py: there is no a.py to patch. For a new file, write add_file() at the top level of the"),
        ("if a:\n    add_file()", "patch.py: there is no a.py to patch. For a new file, write add_file() at the top"),
        ("from py_patcher import add\nadd_file()", "patch.py:2: `add_file` is in py_patcher, but the patch doesn't"),
        ("add_file()\ndef f():\n    await g()", "patch.py: the patched file isn't valid, 'await' outside"),
        ("add_file()\nreturn 1", "patch.py: the patched file isn't valid, 'return' outside function: `return 1`"),
    ],
)
def test_new_files_refused(patch, message):
    with pytest.raises(PatchError) as error:
        patch_source(None, patch, original_name="a.py", patch_name="patch.py")
    assert str(error.value).startswith(message)


def test_an_empty_patch_for_a_file_that_is_not_there(source, patches):
    """It's easy to forget the `add_file()` in an empty `__init__.py`."""
    write(patches, {"the_lib/more/__init__.py": "", "the_lib/__init__.py": '"""Nothing to do."""\n'})
    with pytest.raises(PatchError, match=r"more/__init__.py to patch. For a new file, write add_file\(\)"):
        patch_folder(patches, source, source)


def test_linked_folders(source, patches, tmp_path):
    (patches / "the_lib").rename(tmp_path / "shared")
    (patches / "the_lib").symlink_to(tmp_path / "shared")
    (tmp_path / "shared" / "again").symlink_to(patches)  # it's in itself
    (tmp_path / "shared" / ".#abc.py").symlink_to("somebody@a-computer")  # how an editor says that it has it open
    patch_folder(patches, source, tmp_path / "out")
    assert files(tmp_path / "out") == files(source) | RESULT


@pytest.mark.parametrize("name", ["the_lib/abc.py", "more"])
def test_a_broken_link(source, patches, tmp_path, name):
    (patches / name).unlink(missing_ok=True)
    (patches / name).symlink_to(tmp_path / "moved")
    with pytest.raises(PatchError) as error:
        patch_folder(patches, source, tmp_path / "out")
    assert str(error.value) == f"{patches}/{name}: this link leads nowhere, there is no {tmp_path}/moved"


def test_add_file_is_for_the_whole_file():
    assert refused("if a: ...", "if a:\n    add_file()") == (
        "patch.py:2: add_file() is for the whole file, so it can't be in a function, class or block"
    )
    assert "a.py is there already" in refused("", "add_file()")


REMOVE = "from py_patcher import *\n\nremove_file()\n"


def test_removed_files(source, patches):
    """A `.pyx` can take over for a `.py`."""
    write(patches, {"the_lib/abc.py": REMOVE, "the_lib/abc.pyx": "add_file()\n\ndef f():\n    return 2\n"})
    (source / "the_lib/link.py").symlink_to("untouched.py")
    write(patches, {"the_lib/link.py": '"""Why it has to go."""\nimport py_patcher as p\n\np.remove_file()  # now\n'})
    result = files(source) | RESULT | {"the_lib/abc.pyx": b"def f():\n    return 2\n"}
    del result["the_lib/abc.py"], result["the_lib/link.py"]
    changed = sorted({*RESULT, "the_lib/abc.pyx", "the_lib/link.py"})
    assert patch_folder(patches, source, source) == [Path(name) for name in changed]
    assert files(source) == result
    assert not os.path.lexists(source / "the_lib/link.py")
    with pytest.raises(PatchError) as error:
        patch_folder(patches, source, source)
    gone = f"{patches}/the_lib/abc.py: there is no {source}/the_lib/abc.py, so remove_file() can't remove it"
    assert gone in str(error.value).splitlines()
    assert files(source) == result


def test_removed_files_in_a_copy(source, patches, tmp_path):
    """It doesn't get them. One that has them from before the patch loses them."""
    (source / "the_lib/link.py").symlink_to("untouched.py")
    (source / "old_name").symlink_to("the_lib")
    patch_folder(patches, source, tmp_path / "old")
    assert files(tmp_path / "old").keys() == files(source).keys()
    write(patches, {"the_lib/link.py": REMOVE, "old_name/abc.py": REMOVE, "the_lib/abc.pyx": "add_file()\n"})
    (patches / "the_lib/abc.py").unlink()
    before = files(source)
    names = {"abc.py", "link.py"}
    result = {name: code for name, code in before.items() if Path(name).name not in names}
    result |= RESULT | {"the_lib/abc.pyx": b""}
    del result["the_lib/abc.py"]
    for out in tmp_path / "old", tmp_path / "old", tmp_path / "new":
        patch_folder(patches, source, out)
        assert files(out) == result
        assert not os.path.lexists(out / "the_lib/link.py")
    assert files(source) == before


def test_the_time_after_a_file_is_removed(source, patches, tmp_path):
    """The copy that had it can have results from it, so a build has to work on all files again."""
    out = tmp_path / "out"

    def is_new() -> bool:
        time.sleep(0.02)
        began = time.time()
        patch_folder(patches, source, out)
        return (out / "the_lib/__init__.py").stat().st_mtime >= began

    assert not is_new()
    write(patches, {"the_lib/untouched.py": REMOVE})
    assert [is_new(), is_new()] == [True, False]
    assert not (out / "the_lib/untouched.py").exists()


def test_remove_file_is_all_that_the_patch_says():
    assert patch_source("x = 1\n", '"""Why."""\n\nfrom py_patcher import *\n\nremove_file()\n') is None
    assert patch_source("cdef int x = 1\n", "remove_file()", cython=True) is None
    assert "can't be read as Python" in refused("print 'Python 2'\n", "x = 1")
    assert patch_source("print 'Python 2'\n", "remove_file()") is None


@pytest.mark.parametrize(
    ("patch", "message"),
    [
        ("remove_file('x')", "patch.py:1: remove_file() has no arguments"),
        ("remove_file()\nx = 1", "patch.py:2: remove_file() deletes the whole file, so the patch can't have other"),
        ("import os\nremove_file()", "patch.py:1: remove_file() deletes the whole file, so the patch can't have"),
        ("add_file()\nremove_file()", "patch.py:1: remove_file() deletes the whole file, so the patch can't have"),
        ("if a:\n    remove_file()", "patch.py:2: remove_file() is for the whole file, so it can't be in a function"),
        ("from py_patcher import add\nremove_file()", "patch.py:2: `remove_file` is in py_patcher, but the patch"),
        ("@remove_file\ndef f(): ...", "patch.py:2: remove_file() can't be a decorator"),
    ],
)
def test_removed_files_refused(patch, message):
    assert refused("if a: ...\ndef f(): ...", patch).startswith(message)


def test_a_removed_file_and_a_patch_that_does_not_fit(source, patches):
    write(patches, {"the_lib/abc.py": REMOVE, "the_lib/untouched.py": "@remove\ndef g(): ...\n"})
    before = files(source)
    with pytest.raises(PatchError, match="there is no `g` in the file"):
        patch_folder(patches, source, source)
    assert files(source) == before


def test_a_folder_where_a_removed_file_is(source, patches, tmp_path):
    write(patches, {"the_lib/untouched.py": REMOVE})
    out = write(tmp_path / "out", {"the_lib/untouched.py/a.txt": "a"})
    with pytest.raises(PatchError) as error:
        patch_folder(patches, source, out)
    assert str(error.value) == f"{out}/the_lib/untouched.py: can't be removed, because it's a folder"
    assert files(out) == {"the_lib/untouched.py/a.txt": b"a"}


@pytest.mark.skipif(os.name == "nt" or os.geteuid() == 0, reason="permissions are different there")
def test_no_permission_to_remove(source, patches, capsys):
    """Then the other files aren't patched either."""
    write(source, {"old/gone.py": "x = 1\n"})
    write(patches, {"old/gone.py": REMOVE})
    before = files(source)
    (source / "old").chmod(0o555)
    assert main([str(patches), str(source), "--in-place"]) == 1
    (source / "old").chmod(0o755)
    assert capsys.readouterr().err == f"{source}/old/gone.py: can't be removed: Permission denied\n"
    assert files(source) == before


def test_other_links_to_the_file_are_left_alone(source, patches, tmp_path):
    """uv links the files of an environment to its cache."""
    os.link(source / "the_lib/abc.py", tmp_path / "cached.py")
    (source / "the_lib/abc.py").chmod(0o755)
    patch_folder(patches, source, source)
    assert (tmp_path / "cached.py").read_bytes() == b"def f():\n    return 1\n"
    assert (source / "the_lib/abc.py").stat().st_mode & 0o777 == 0o755


def test_the_result_is_utf_8(tmp_path):
    source = write(
        tmp_path / "source",
        {
            "latin.py": "#!/usr/bin/env python\n# coding: latin-1\nx = 'é'\n".encode("latin-1"),
            "bom.py": b"\xef\xbb\xbfx = 1\r\n",
        },
    )
    patches = write(tmp_path / "patches", {"latin.py": "y = '€'\n", "bom.py": "y = 'ü'\n"})
    patch_folder(patches, source, tmp_path / "out")
    assert files(tmp_path / "out") == {
        "latin.py": "#!/usr/bin/env python\ny = '€'\nx = 'é'\n".encode(),
        "bom.py": "y = 'ü'\nx = 1\n".encode(),
    }


@pytest.mark.parametrize("target", ["source", "out"])
def test_what_cannot_be_written(source, patches, tmp_path, target):
    """Then nothing is, or else some files would be patched and others not."""
    before = files(source)
    write(patches, {"the_lib/more/new.py": "add_file()\n"})
    write(tmp_path / target, {"the_lib/more/new.py/a.txt": "a"})
    with pytest.raises(PatchError) as error:
        patch_folder(patches, source, tmp_path / target)
    where = tmp_path / target / "the_lib/more/new.py"
    assert str(error.value) == f"{where}: can't be written, because it's a folder"
    (where / "a.txt").unlink()
    assert files(source) == before
    assert target == "source" or not files(tmp_path / target)


def test_a_link_where_a_folder_has_to_be(source, patches, tmp_path):
    """Files would be written to where it leads."""
    before = files(source)
    (tmp_path / "out").mkdir()
    (tmp_path / "out/the_lib").symlink_to(source / "the_lib")
    with pytest.raises(PatchError, match="/out/the_lib: can't be written, because it's a link to another folder"):
        patch_folder(patches, source, tmp_path / "out")
    assert files(source) == before


def test_a_new_file_where_a_link_is(source, patches, tmp_path):
    """It would be written to where that leads."""
    write(patches, {"more/new.py": "add_file()\n", "new.py": "add_file()\n"})
    elsewhere = write(tmp_path / "elsewhere", {"new.py": "mine"})
    out = write(tmp_path / "out", {"a.py": ""})
    (out / "more").symlink_to(elsewhere)
    (out / "new.py").symlink_to(elsewhere / "new.py")
    before = files(tmp_path)
    with pytest.raises(PatchError, match="/out/more: can't be written, because it's a link to another folder"):
        patch_folder(patches, source, out)
    assert files(tmp_path) == before
    (out / "more").unlink()
    patch_folder(patches, source, out)
    assert files(elsewhere) == {"new.py": b"mine"}
    assert files(out)["new.py"] == files(out)["more/new.py"] == b""


@pytest.mark.parametrize("is_link", [True, False])
def test_a_new_file_in_a_file(source, patches, tmp_path, is_link):
    write(patches, {"more/new.py": "add_file()\n"})
    write(source, {} if is_link else {"more": ""})
    if is_link:
        (source / "more").symlink_to(tmp_path / "gone")
    with pytest.raises(PatchError, match="/out/more: can't be a folder, because there is a file or a link"):
        patch_folder(patches, source, tmp_path / "out")
    assert not (tmp_path / "out").exists()


def test_a_file_in_links_in_links(source, patches, tmp_path):
    """The one of the copy is patched, wherever the way to it goes."""
    write(tmp_path / "elsewhere", {"a.py": "x = 1\n"})
    (source / "the_lib/more").symlink_to(tmp_path / "elsewhere")
    (source / "old_name").symlink_to("the_lib")
    write(patches, {"old_name/more/a.py": "x = 2\n"})
    patch_folder(patches, source, tmp_path / "out")
    assert (tmp_path / "out/the_lib/more/a.py").read_text() == "x = 2\n"
    assert files(tmp_path / "elsewhere") == {"a.py": b"x = 1\n"}


@pytest.mark.parametrize("patch", ["x = 1\n", "remove_file()\n"])
@pytest.mark.parametrize("target", ["source", "out"])
def test_two_patches_for_a_file(source, patches, tmp_path, target, patch):
    (source / "new_name").symlink_to("the_lib")
    write(patches, {"new_name/abc.py": patch})
    before = files(source)
    with pytest.raises(PatchError) as error:
        patch_folder(patches, source, tmp_path / target)
    assert str(error.value) == f"{patches}/the_lib/abc.py: this is for the same file as {patches}/new_name/abc.py"
    assert files(source) == before


def test_the_folders_in_the_wrong_order(source, patches):
    """If the library has just these files, the patches would be gone."""
    before = files(patches)
    with pytest.raises(PatchError) as error:
        patch_folder(source, patches, patches)
    message = f"{patches}/the_lib/abc.py: this is a patch file itself. The folder with the patches comes first"
    assert message in str(error.value).splitlines()
    assert files(patches) == before


@pytest.mark.skipif(os.name == "nt" or os.geteuid() == 0, reason="permissions are different there")
@pytest.mark.parametrize("mode", [0o000, 0o444])
@pytest.mark.parametrize("name", ["patches", "patches/the_lib", "source", "source/the_lib", "out", "out/the_lib"])
def test_a_folder_that_cannot_be_entered(source, patches, tmp_path, capsys, name, mode):
    """That can't look like nothing is in there."""
    out = write(tmp_path / "out", {"the_lib/untouched.py": "x = 1"})
    before = files(tmp_path)
    (tmp_path / name).chmod(mode)
    try:
        assert main([str(patches), str(source), "-o", str(out)]) == 1
    finally:
        (tmp_path / name).chmod(0o755)
    assert ": Permission denied" in capsys.readouterr().err
    assert files(tmp_path) == before


@pytest.mark.skipif(os.name == "nt" or os.geteuid() == 0, reason="permissions are different there")
def test_no_permission(source, patches, capsys):
    before = files(source)
    (source / "the_lib").chmod(0o555)
    assert main([str(patches), str(source), "--in-place"]) == 1
    assert capsys.readouterr().err == f"{source}/the_lib/abc.py: can't be written: Permission denied\n"
    (source / "the_lib").chmod(0o755)
    assert files(source) == before
    for path in patches / "the_lib/abc.pyi", source / "the_lib/abc.pyi":
        path.chmod(0o000)
        assert main([str(patches), str(source), "--in-place"]) == 1
        assert capsys.readouterr().err == f"{path}: can't be read: Permission denied\n"
        path.chmod(0o644)
    (patches / "the_lib").chmod(0o000)
    assert main([str(patches), str(source), "--in-place"]) == 1
    (patches / "the_lib").chmod(0o755)
    assert "the_lib: can't be read: Permission denied" in capsys.readouterr().err


@pytest.mark.skipif(os.name == "nt" or os.geteuid() == 0, reason="permissions are different there")
@pytest.mark.parametrize(("name", "mode"), [("untouched.py", 0o000), ("more", 0o000), ("more/b.txt", 0o444)])
def test_no_permission_to_copy(source, patches, tmp_path, name, mode):
    """A copy without some of the files would be wrong."""
    write(source / "the_lib", {"more/b.txt": "b"})
    changed = source / "the_lib" / name
    if name == "more/b.txt":  # the names in the folder can be read, but no more
        changed = changed.parent
    changed.chmod(mode)
    with pytest.raises(PatchError) as error:
        patch_folder(patches, source, tmp_path / "out")
    changed.chmod(0o755)
    assert str(error.value) == f"{source}/the_lib/{name}: can't be read: Permission denied"
    assert not files(tmp_path / "out") if (tmp_path / "out").exists() else True


@pytest.mark.parametrize(
    ("original", "result"),
    [
        ("# coding: utf-8\n#\n# Percent-encoding: see RFC 3986\n",
         "# coding: utf-8\n#\n# Percent-encoding: see RFC 3986\n"),
        ("# coding: ascii\n#\n# Percent-encoding: see RFC 3986\n",
         "# coding: utf-8\n#\n# Percent-encoding: see RFC 3986\n"),
        ("#!/bin/python\n# coding: ascii\n# vim: fileencoding=ascii\n",
         "#!/bin/python\n# coding: utf-8\n# vim: fileencoding=ascii\n"),
        ("# a\n\n# coding: ascii\n", "# a\n\n# coding: ascii\n"),
    ],
)  # fmt: skip
def test_what_looks_like_an_encoding(tmp_path, original, result):
    """Python looks for it in the first two lines, and another line can get there."""
    source = write(tmp_path / "source", {"a.py": f"{original}x = 1\n"})
    patch_folder(write(tmp_path / "patches", {"a.py": "x = 'ü'\n"}), source, source)
    assert (source / "a.py").read_text("utf-8") == f"{result}x = 'ü'\n"
    assert compile((source / "a.py").read_bytes(), "a.py", "exec").co_consts[0] == "ü"


@pytest.mark.parametrize(
    ("original", "encoding", "result"),
    [
        ("# cython: c_string_type=str, c_string_encoding=default\n", "utf-8", None),
        ("# cython: c_string_encoding=ascii\n", "utf-8", None),
        ("# a\n# coding: latin-1\n", "latin-1", "# a\n"),
        ("\n# cython: c_string_encoding=utf8\n", "utf-8", "# cython: c_string_encoding=utf8\n"),
        ("# a\n#\n# cython: c_string_encoding=ascii\n", "utf-8", None),
        ("# coding: latin-1\n# a\n# cython: c_string_encoding=ascii\n", "latin-1",
         "# coding: utf-8\n# a\n# cython: c_string_encoding=ascii\n"),
    ],
)  # fmt: skip
def test_the_encoding_of_cython(tmp_path, original, encoding, result):
    source = write(tmp_path / "source", {"a.pyx": f"{original}x = 'é'\n".encode(encoding)})
    patch_folder(write(tmp_path / "patches", {"a.pyx": "y = 'ü'\n"}), source, source)
    assert (source / "a.pyx").read_text("utf-8") == f"{original if result is None else result}y = 'ü'\nx = 'é'\n"


def test_command_line(source, patches, tmp_path, capsys):
    assert main([str(patches), str(source), "-o", str(tmp_path / "out")]) == 0
    assert files(tmp_path / "out") == files(source) | RESULT
    done = [f"patched {name}" for name in RESULT]
    assert capsys.readouterr().out.splitlines() == [*done, f"copied all other files of {source} to {tmp_path}/out"]
    assert main([str(patches), str(source), "--in-place"]) == 0
    assert files(source).items() >= RESULT.items()
    assert capsys.readouterr().out.splitlines() == done
    assert main([str(tmp_path / "nowhere"), str(source), "--in-place"]) == 1
    assert capsys.readouterr().err == f"{tmp_path}/nowhere: not a folder\n"
    write(patches, {"abc.py": ""})
    assert main([str(patches), str(source), "-o", str(tmp_path / "new")]) == 1
    assert "there is no" in capsys.readouterr().err
    assert not (tmp_path / "new").exists()
    with pytest.raises(SystemExit):
        main([str(patches), str(source)])


def test_command_line_with_removed_files(source, patches, tmp_path, capsys):
    write(patches, {"the_lib/abc.py": REMOVE, "the_lib/abc.pyx": "add_file()\n"})
    assert main([str(patches), str(source), "-o", str(tmp_path / "out")]) == 0
    written = sorted({*RESULT, "the_lib/abc.pyx"} - {"the_lib/abc.py"})
    done = ["removed the_lib/abc.py", *(f"patched {name}" for name in written)]
    assert capsys.readouterr().out.splitlines() == [*done, f"copied all other files of {source} to {tmp_path}/out"]
    only = write(tmp_path / "only", {"the_lib/untouched.py": REMOVE})
    assert main([str(only), str(source), "--in-place"]) == 0
    assert capsys.readouterr().out == "removed the_lib/untouched.py\n"
    assert not (source / "the_lib/untouched.py").exists()


def test_c_code_from_before(source, patches, tmp_path, capsys):
    """The wheel would be without the patch if the build uses it."""
    code = "/* Generated by Cython 3.1.2 */\n"
    write(source, {"the_lib/abc.c": "/* by hand */", "the_lib/untouched.c": code, "the_lib/fast.cpp": code})
    for target in ["-o", str(tmp_path / "out")], ["--in-place"]:
        assert main([str(patches), str(source), *target]) == 0
        assert capsys.readouterr().out.splitlines()[-1] == f"{OLD_C_CODE}the_lib/fast.cpp"


OLD_C_CODE = (
    "note: this C code is older than the code that it was made from. If the build doesn't make it again, delete it: "
)


@pytest.mark.parametrize(
    ("patched", "code", "is_read"),
    [
        ("the_lib/a.pxi", "include 'a.pxi'", True),
        ("the_lib/a.pxi", 'if 1:\n    include "../the_lib/a.pxi"', True),
        ("the_lib/a.pxi", "include 'the_lib/a.pxi'", True),
        ("the_lib/a.pxi", "include 'sub/a.pxi'\ninclude 'aa.pxi'\n# include 'a.pxi'", False),
        ("the_lib/sub/a.pxi", "include 'a.pxi'", True),
        ("a.pxi", "include 'x.pyx'\ninclude '../a.pxi'", True),
        ("the_lib/a.pxd", "cimport b, the_lib.a as c", True),
        ("the_lib/a.pxd", "from the_lib.a cimport b", True),
        ("the_lib/a.pxd", "from the_lib cimport (b,\n    a)", True),
        ("the_lib/a.pxd", "from .a cimport b", True),
        ("the_lib/a.pxd", "from . cimport b, a", True),
        ("the_lib/a.pxd", "from ..the_lib cimport a", True),
        ("the_lib/a.pxd", "from .. cimport a\nfrom .sub.a cimport b\nfrom b.a cimport c  # the_lib.a", False),
        ("the_lib/a.pxd", "import the_lib.a\ninclude 'a.pxi'\ncimport the_lib.ab", False),
        ("the_lib/__init__.pxd", "from the_lib cimport b", True),
        ("the_lib/__init__.pxd", "from . cimport b", True),
        ("the_lib/x.pxd", "", True),
    ],
)
def test_c_code_from_more_than_one_file(source, tmp_path, capsys, patched, code, is_read):
    """A build reads a ``.pxi`` or ``.pxd`` for others too, if it doesn't use their C code."""
    write(source, {patched: "cdef int x\n", "the_lib/x.pyx": f"{code}\n", "the_lib/y.pyx": "cimport x\n"})
    write(source, {f"the_lib/{name}.c": "/* Generated by Cython 3.1.2 */\n" for name in "xy"})
    patches = write(tmp_path / "patches", {patched: "cdef long x\n"})
    assert main([str(patches), str(source), "-o", str(tmp_path / "out")]) == 0
    old = "the_lib/x.c, the_lib/y.c" if patched == "the_lib/x.pxd" else "the_lib/x.c"
    assert (f"{OLD_C_CODE}{old}\n" in capsys.readouterr().out) == is_read


def test_c_code_from_a_file_with_the_same_name(source, tmp_path, capsys):
    write(source, {"the_lib/a.pxi": "x = 1\n", "the_lib/sub/a.pxi": "x = 1\n", "the_lib/x.pyx": "include 'a.pxi'\n"})
    write(source, {"the_lib/x.c": "/* Generated by Cython 3.1.2 */\n"})
    patches = write(tmp_path / "patches", {"the_lib/sub/a.pxi": "x = 2\n"})
    assert main([str(patches), str(source), "-o", str(tmp_path / "out")]) == 0
    assert "note" not in capsys.readouterr().out


def test_c_code_from_files_in_files(source, tmp_path, capsys):
    write(source, {"a.pxi": "x = 1\n", "b.pxi": "include 'a.pxi'\n", "c.pxd": "include 'b.pxi'\n"})
    write(source, {"d.pyx": "cimport c\n"})
    write(source, {f"{name}.c": "/* Generated by Cython 3.1.2 */\n" for name in "cde"})
    patches = write(tmp_path / "patches", {"a.pxi": "x = 2\n"})
    assert main([str(patches), str(source), "-o", str(tmp_path / "out")]) == 0
    assert capsys.readouterr().out.splitlines()[-1] == f"{OLD_C_CODE}c.c, d.c"


def test_c_code_from_a_patch_that_is_gone(source, patches, tmp_path, capsys):
    """The build before that has made it from the patched file."""
    out = tmp_path / "out"
    command = [str(patches), str(source), "-o", str(out)]
    assert main(command) == 0
    time.sleep(0.02)
    write(out, {"the_lib/fast.c": "/* Generated by Cython 3.1.2 */\n"})
    capsys.readouterr()
    for name in "fast.pyx", "fast.pxd":
        (patches / "the_lib" / name).unlink()
    assert main(command) == 0
    assert capsys.readouterr().out.splitlines()[-1] == f"{OLD_C_CODE}the_lib/fast.c"


def test_no_patch_files(source, tmp_path, capsys):
    (tmp_path / "empty").mkdir()
    assert main([str(tmp_path / "empty"), str(source), "--in-place"]) == 0
    assert capsys.readouterr().out == f"there are no patch files in {tmp_path}/empty\n"
    write(tmp_path / "empty", {"the_lib/abc.py": "# replace('1', '2')\nfrom py_patcher import *\n"})
    assert main([str(tmp_path / "empty"), str(source), "--in-place"]) == 0
    assert capsys.readouterr().out == f"there is nothing in the patch files in {tmp_path}/empty\n"
    assert main([str(tmp_path / "empty"), str(source), "-o", str(tmp_path / "out")]) == 0
    assert capsys.readouterr().out.endswith(f"/empty\ncopied all other files of {source} to {tmp_path}/out\n")
    assert files(tmp_path / "out") == files(source)
    assert main([str(tmp_path / "empty"), str(source), "-o", str(source)]) == 0
    assert "copied" not in capsys.readouterr().out


def test_the_first_line(source, tmp_path):
    patches = write(tmp_path / "patches", {"the_lib/abc.py": "#!/usr/bin/env python3\n# a\n"})
    write(source, {"the_lib/abc.py": "#!/usr/bin/python2\n# b\nx = 1\n"})
    patch_folder(patches, source, source)
    assert (source / "the_lib/abc.py").read_text() == "#!/usr/bin/env python3\n# b\nx = 1\n"
    write(source, {"the_lib/abc.py": "x = 1\n"})
    patch_folder(patches, source, source)
    assert (source / "the_lib/abc.py").read_text() == "#!/usr/bin/env python3\nx = 1\n"


def test_docstrings_stay(source, tmp_path):
    """Since 3.14, Python leaves them out of the tree with `-OO`."""
    patches = write(tmp_path / "patches", {"a.py": "x = 2", "b.pyx": "x = 2"})
    code = '"""One."""\n\ndef f():\n    """Two."""\nx = 1\n'
    write(source, {"a.py": code, "b.pyx": code})
    run("-OO", patches, source, "--in-place")
    assert (source / "a.py").read_text() == (source / "b.pyx").read_text() == code.replace("1", "2")


def test_the_command():
    """What `pypatcher` runs when the package is installed."""
    project = tomllib.loads((Path(__file__).parent.parent / "pyproject.toml").read_text("utf-8"))["project"]
    assert EntryPoint("pypatcher", project["scripts"]["pypatcher"], "console_scripts").load() is main


def run(option: str, *arguments: object) -> None:
    """Run it as a module."""
    command = [sys.executable, option, "-m", "py_patcher", *map(str, arguments)]
    root = Path(__file__).parent.parent
    subprocess.run(command, check=True, env={**os.environ, "PYTHONPATH": str(root / "src")})


def test_as_a_module(source, patches, tmp_path):
    run("-B", patches, source, "-o", tmp_path / "out")
    assert files(tmp_path / "out") == files(source) | RESULT
