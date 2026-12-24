"""Folders of patch files, and the command line."""

import ast
import os
import subprocess
import sys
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
    before = files(source)
    assert patch_folder(patches, source, tmp_path / "out") == [Path(name) for name in RESULT]
    assert files(tmp_path / "out") == RESULT
    assert files(source) == before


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
    assert files(tmp_path / "out") == RESULT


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
        "latin.py": "#!/usr/bin/env python\nx = 'é'\ny = '€'\n".encode(),
        "bom.py": "x = 1\ny = 'ü'\n".encode(),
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
    assert (source / "a.pyx").read_text("utf-8") == f"{original if result is None else result}x = 'é'\ny = 'ü'\n"


def test_command_line(source, patches, tmp_path, capsys):
    assert main([str(patches), str(source), "-o", str(tmp_path / "out")]) == 0
    assert files(tmp_path / "out") == RESULT
    assert capsys.readouterr().out.splitlines() == [f"patched {name}" for name in RESULT]
    assert main([str(patches), str(source), "--in-place"]) == 0
    assert files(source).items() >= RESULT.items()
    assert main([str(tmp_path / "nowhere"), str(source), "--in-place"]) == 1
    assert capsys.readouterr().err == f"{tmp_path}/nowhere: not a folder\n"
    assert main([str(tmp_path / "out" / "the_lib"), str(source), "--in-place"]) == 1
    assert "there is no" in capsys.readouterr().err
    with pytest.raises(SystemExit):
        main([str(patches), str(source)])


def test_no_patch_files(source, tmp_path, capsys):
    (tmp_path / "empty").mkdir()
    assert main([str(tmp_path / "empty"), str(source), "--in-place"]) == 0
    assert capsys.readouterr().out == f"there are no patch files in {tmp_path}/empty\n"
    write(tmp_path / "empty", {"the_lib/abc.py": "# replace('1', '2')\nfrom py_patcher import *\n"})
    assert main([str(tmp_path / "empty"), str(source), "--in-place"]) == 0
    assert capsys.readouterr().out == f"there is nothing in the patch files in {tmp_path}/empty\n"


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


def run(option: str, *arguments: object) -> None:
    """Run it as a command."""
    command = [sys.executable, option, "-m", "py_patcher", *map(str, arguments)]
    root = Path(__file__).parent.parent
    subprocess.run(command, check=True, env={**os.environ, "PYTHONPATH": str(root / "src")})


def test_as_a_module(source, patches, tmp_path):
    run("-B", patches, source, "-o", tmp_path / "out")
    assert files(tmp_path / "out") == RESULT
