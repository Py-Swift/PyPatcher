"""What the tests share."""

import ast
from textwrap import dedent

import pytest

from py_patcher import PatchError, patch_source


def text(code: str) -> str:
    """Code without the spaces that it has in a test."""
    return dedent(code).lstrip("\n")


def patched(original: str, patch: str, cython: bool = False) -> str:
    return patch_source(text(original), text(patch), original_name="a.py", patch_name="patch.py", cython=cython)


def written(code: str) -> str:
    """Code the way that patched files are written."""
    return ast.unparse(ast.parse(text(code))) + "\n"


def check(original: str, patch: str, result: str) -> None:
    assert patched(original, patch) == written(result)


def refused(original: str, patch: str, cython: bool = False) -> str:
    """What is wrong with a patch."""
    with pytest.raises(PatchError) as error:
        patched(original, patch, cython)
    return str(error.value)
