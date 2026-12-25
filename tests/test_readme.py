"""The examples in README.md."""

import re
from pathlib import Path

import pytest

from py_patcher import patch_source

README = (Path(__file__).parent.parent / "README.md").read_text(encoding="utf-8")
BLOCK = r"[^\n]*:\n\n```(pyx?)\n(.*?)```\n\n"
EXAMPLES = re.findall(f"Original{BLOCK}Patch{BLOCK}Result{BLOCK}", README, re.DOTALL)


@pytest.mark.parametrize("example", EXAMPLES)
def test_example(example):
    language, original, _, patch, _, result = example
    cython = language == "pyx"
    assert patch_source(original, patch, cython=cython) == patch_source(result, "", cython=cython)


def test_there_are_examples():
    assert len(EXAMPLES) == README.count("Result:") == 5
