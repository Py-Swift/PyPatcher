"""The two examples in plan.md, character for character."""

from helpers import written
from py_patcher import patch_source

ABC = """\

def mod_func():
    a = 1
    b = 2
    return a + b

def deprecated_func():
    ...

class ABC:

    def base_function(self):
        ...

class XYZ:

    def text(self):
        return "hello"

"""

ABC_PATCH = """\
from py_patcher import * # should be ignored by py_patcher by default
import os # merged or added

@override
def mod_func():
    a = 1
    b = 2
    return a - b

@add
def mod_func2():
    ...

@remove
def deprecated_func():
    ...

@merge
class ABC:

    def another_func(self):
        ...

@override
class XYZ:

    def text(self):
        return "something else"

"""

ABC_RESULT = """\

import os

def mod_func():
    a = 1
    b = 2
    return a - b

def mod_func2():
    ...

class ABC:

    def base_function(self):
        ...

    def another_func(self):
        ...

class XYZ:

    def text(self):
        return "something else"

"""

HELLO = """\
def hello() -> str:
    output = "hello"
    return output

"""

HELLO_PATCH = """\

@modify
def hello() -> str:
    replace_line(line=1, code="output = \\"Hello\\"")
    insert_line(line=2, code="output += \\" World\\"")

"""

HELLO_RESULT = """\
def hello() -> str:
    output = "Hello"
    output += " World"
    return output

"""


def test_functions_and_classes():
    assert patch_source(ABC, ABC_PATCH) == written(ABC_RESULT)


def test_lines():
    assert patch_source(HELLO, HELLO_PATCH) == written(HELLO_RESULT)
