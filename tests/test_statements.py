"""Statements in a patch: what they replace, and where new ones go."""

import sys
import warnings

import pytest

from helpers import check, patched, refused


class TestAssignments:
    @pytest.mark.parametrize(
        ("original", "patch", "result"),
        [
            ("x = 1\ny = 2", "x = 3", "x = 3\ny = 2"),
            ("x = 1", "y = 2", "y = 2\nx = 1"),
            ("x: int = 1", "x = 2", "x: int = 2"),
            ("x: int = 1", "x: float", "x: float = 1"),
            ("x = 1", "x: int = ...", "x: int = 1"),
            ("x: int\nx = 1", "x = 2", "x: int\nx = 2"),
            ("x: int\nx = 1", "x: float", "x: float\nx = 1"),
            ("a.b = 1\na['c'] = 1", "a.b = 2\na['c'] = 2", "a.b = 2\na['c'] = 2"),
            ("a, b = 1, 2", "(a, b) = 3, 4", "a, b = 3, 4"),
            ("a = b = 1", "a = b = 2", "a = b = 2"),
            ("a = 1", "a = b = 2", "a = b = 2"),
            ("a, b = c()\nd()", "a = ...\nnew()", "a, b = c()\nnew()\nd()"),
            ("a = b(1)\nd()", "a = b(...)\nnew()", "a = b(1)\nnew()\nd()"),
            ("x = 1\na()\nx = x + 1\nb()", "x = 1\na()\nx = 5\nb()", "x = 1\na()\nx = 5\nb()"),
            ("a, b = c()\nb = d(b)\ne()", "a, b = c(1)\ne()", "a, b = c(1)\nb = d(b)\ne()"),
            ("a, b = c()\nb, d = e(b)\ne()", "a, b = c(1)\ne()", "a, b = c(1)\nb, d = e(b)\ne()"),
        ],
    )
    def test_replaced(self, original, patch, result):
        check(original, patch, result)

    @pytest.mark.skipif(sys.version_info < (3, 12), reason="new in Python 3.12")
    def test_a_type(self):
        check("type X = int", "type X = str\ntype Y = X", "type X = str\ntype Y = X")

    def test_three_dots_mark_a_place(self):
        check("a = 1\nb = 1\nc = 1", "a = ...\nnew = 1\nc = 2", "a = 1\nnew = 1\nb = 1\nc = 2")

    def test_changes_go_below_what_they_change(self):
        check("x = []\nx += [1]\nz = 1", "x += [2]", "x = []\nx += [1]\nx += [2]\nz = 1")
        check("import a\nb = 1\nc = 1", "b = 2\na.x = 1", "import a\nb = 2\na.x = 1\nc = 1")
        check("b = 1\ndef f(): ...\nc = 1", "b = 2\nf = cached(f)", "b = 2\ndef f(): ...\nf = cached(f)\nc = 1")
        check("x = X()\nx.a = 1\nrun(x)", "x.b.c = 1", "x = X()\nx.b.c = 1\nx.a = 1\nrun(x)")

    def test_another_attribute_does_not_matter(self):
        check(
            "def f(self):\n    self.run()\n    self.a = 1",
            "@modify\ndef f():\n    self.b = 1\n    self.run()",
            "def f(self):\n    self.b = 1\n    self.run()\n    self.a = 1",
        )

    @pytest.mark.parametrize(
        ("original", "patch", "message"),
        [
            ("x = 1\nx = 2", "x = 3", "`x` is set more than once in the file, in lines 1 and 2. Write the line"),
            ("a, b, c = d", "b = 3", "patch.py:1: line 1 of the file sets `a, c` too. Use replace() on it"),
            ("a, = b", "a: int", "patch.py:1: line 1 of the file is `"),
            ("if y:\n    x = 1", "x = 3", "`x` is only set inside other blocks, in line 2. Write the block around it"),
            ("x: int\nif y: x = 1\nelse: x = 2", "x = 3", "`x` is only set inside other blocks, in lines 2 and 3."),
            ("a = b()", "c = ...\nc.d = 1", "patch.py:1: there is no `c = ...` in the file"),
            ("def f(a):\n    log(a, level)\n    return a", "@modify\ndef f():\n    level = 1",
             "patch.py:3: `level` is used in line 2, so it isn't clear where this goes"),
            ("a = 1\nb = 2", "a = b = 3",
             "patch.py:1: lines 1 and 2 of the file set `a, b` one by one. Write it like that"),
            ("c()\na = 1\nb = 2", "c()\na, b = 3, 4", "patch.py:2: lines 2 and 3 of the file set `a, b` one by one."),
            ("a = b(1, 2)", "a = b(..., 3, 4)",
             "`...` stands for what is there, but `a = b(..., 3, 4)` doesn't fit `a = b(1, 2)` in line 1. Use"),
        ],
    )  # fmt: skip
    def test_refused(self, original, patch, message):
        assert message in refused(original, patch)


class TestBlocks:
    def test_an_if(self):
        original = """
            if a:
                x = 1
            elif b:
                x = 2
            else:
                x = 3
        """
        check(original, "if a:\n    x = 5", original.replace("1", "5"))
        check(original, "if b:\n    x = 5", original.replace("2", "5"))
        check(original, "if a: ...\nelse:\n    x = 5", original.replace("3", "5"))
        check(
            original,
            "if a: ...\nelif c:\n    x = 4\nelif b:\n    y = 1",
            "if a:\n    x = 1\nelif c:\n    x = 4\nelif b:\n    x = 2\n    y = 1\nelse:\n    x = 3",
        )
        check(original, "if c:\n    x = 5", original.rstrip() + "\n            if c:\n                x = 5")

    def test_an_if_in_an_else_is_not_an_elif(self):
        check(
            "if a:\n    x()\nelse:\n    if b:\n        y()",
            "if a: ...\nelse:\n    z()",
            "if a:\n    x()\nelse:\n    if b:\n        y()\n    z()",
        )
        check(
            "if a:\n    x()\nelif b:\n    y()",
            "if a: ...\nelse:\n    z()",
            "if a:\n    x()\nelif b:\n    y()\nelse:\n    z()",
        )

    def test_an_elif_can_be_an_if_in_an_else(self):
        """It is the same, and a library can have it either way."""
        check(
            "if a:\n    x()\nelse:\n    if b:\n        y()\n    else:\n        z()",
            "if a: ...\nelif b:\n    y2()\nelif c:\n    w()",
            "if a:\n    x()\nelif b:\n    y()\n    y2()\nelif c:\n    w()\nelse:\n    z()",
        )

        check(
            "if a:\n    x()\nelse:\n    if b:\n        y()\n    else:\n        if c:\n            z()",
            "if a: ...\nelif c:\n    new()",
            "if a:\n    x()\nelif b:\n    y()\nelif c:\n    z()\n    new()",
        )

    def test_an_if_in_an_else_can_be_an_elif(self):
        """The new code above it has to run before its test."""
        patch = "if a: ...\nelse:\n    new()\n    if b:\n        y()"
        check("if a:\n    x()\nelif b:\n    y()", patch, patch.replace("...", "x()"))

    @pytest.mark.parametrize(
        ("original", "patch", "message"),
        [
            ("if a: x()\nelif b: y()", "if b: ...\nelif a: ...\nelif c: z()",
             "patch.py:2: `elif a:` is further up in the file, in line 1"),
            ("if a: x()\nif b: y()", "if a: ...\nelif b: z()",
             "the branches of this `if` are in different ones in the file, in lines 1 and 2. Write them like that"),
        ],
    )  # fmt: skip
    def test_other_branches(self, original, patch, message):
        assert message in refused(original, patch)

    def test_a_new_elif_goes_to_the_end(self):
        check(
            "def f():\n    if a: return 1\n    else: return 2",
            "@modify\ndef f():\n    if a: ...\n    elif b: return 3",
            "def f():\n    if a: return 1\n    elif b: return 3\n    else: return 2",
        )

    def test_loops_and_with(self):
        check(
            "for a in b:\n    x()\nwith open(p) as f:\n    y()\nwhile c: z()",
            "for a in b:\n    ...\n    x2()\nelse:\n    x3()\nwith open(p) as f:\n    y2()\n    ...",
            "for a in b:\n    x()\n    x2()\nelse:\n    x3()\nwith open(p) as f:\n    y2()\n    y()\nwhile c: z()",
        )

    def test_try(self):
        original = "try:\n    x()\nexcept KeyError:\n    a()\nexcept Exception:\n    b()"
        check(
            original,
            """
            try:
                ...
            except KeyError as error:
                a(error)
            except ValueError:
                c()
            finally:
                d()
            """,
            """
            try:
                x()
            except KeyError as error:
                a()
                a(error)
            except ValueError:
                c()
            except Exception:
                b()
            finally:
                d()
            """,
        )
        another = "try:\n    y()\nexcept KeyError:\n    a()"
        check(original, another, f"{original}\n{another}")
        result = original.replace("except Exception", "except OSError:\n    c()\nexcept Exception")
        check(original, "try: ...\nexcept OSError: c()", result)
        patch = "try: ...\nexcept KeyError as error:\n    c(error)"
        message = refused(original.replace("KeyError", "KeyError as e"), patch)
        assert message == "patch.py:2: the file calls it `e`, in line 3. Write it like that in the patch too"

    def test_a_new_except_can_run(self):
        """It goes below the one that is above it in the patch, but not below one that catches the same."""
        original = "try: a()\nexcept KeyError: b()\nexcept ValueError: c()"
        new = "except Exception: d()"
        check(original, f"try: ...\nexcept KeyError: ...\n{new}", f"{original}\n{new}")
        original = "try: a()\nexcept (x.Error, x.Timeout): b()"
        new = "except x.Timeout: c()"
        check(original, f"try: ...\n{new}", original.replace("except", f"{new}\nexcept"))
        message = refused("try: a()\nexcept Exception: b()", "try: ...\nexcept Exception: ...\nexcept KeyError: c()")
        assert message == "patch.py:3: `except KeyError:` would never run below `except Exception:`"

    def test_match(self):
        original = "match a:\n    case 1:\n        x()\n    case _:\n        y()"
        check(
            original,
            "match a:\n    case 1:\n        z()\n    case 2:\n        x2()",
            "match a:\n    case 1:\n        x()\n        z()\n    case 2:\n        x2()\n    case _:\n        y()",
        )

    def test_a_block_that_is_not_there(self):
        original = "def f():\n    x()\n    return 1"
        new = "@modify\ndef f():\n    if a:\n        y()"
        check(original, new, "def f():\n    x()\n    if a:\n        y()\n    return 1")
        assert "patch.py:3: there is no `if a:` in `f`" in refused(original, new + "\n        ...")
        assert "there is no `if a:` in `f`" in refused(original, new.replace("y()", "replace('x', 'y')"))
        message = refused("if a: x()\nelse:\n    if b: y()\n    z()", "if a: ...\nelif b: ...")
        assert message.startswith("patch.py:2: there is no `elif b:` in the file")

    def test_a_new_block_with_code_for_an_old_one(self):
        """The error names the line in it, which can be one that isn't meant like that."""
        message = refused("a()", "a()\nif b:\n    x()\n    if c:\n        remove(x)")
        assert "patch.py:2: there is no `if b:` in the file, and `remove(x)` in line 5 of the patch is for" in message
        assert "If this isn't the remove() of py_patcher, write `import py_patcher as p` in the patch" in message
        message = refused("a()", "a()\nif b:\n    x()\n    ...")
        assert message.endswith("in the file, and the `...` in line 4 of the patch is for code that is there")
        message = refused("a()", "a()\nif b:\n    @override\n    def f(): ...")
        assert message.endswith("in the file, and `@override` in line 4 of the patch is for code that is there")

    def test_an_if_that_is_there_with_more_branches(self):
        """The lines around it count more than the number of branches that are the same."""
        original = "if a: x()\nz()\nif a: y()\nelif b: w()"
        result = original.replace("x()", "x()\nelif b: new()", 1)
        check(original, original.replace("x()", "x()\nelif b: new()", 1), result)
        check(original, "if a: ...\nelif b: new()\nz()", result)
        message = refused(original, "if a: x()\nelif b: v()")
        assert "`if a:` is there more than once in the file, in lines 1 and 3" in message
        check(original, "if a: v()\nelif b: ...", original.replace("y()", "\n    y()\n    v()"))

    def test_a_try_that_is_there_with_more_blocks(self):
        original = "try: a()\nexcept E: b()\nfinally: c()\nz()\ntry: d()\nexcept E: e()"
        check(original, "z()\ntry: ...\nexcept E: ...\nfinally: new()", f"{original}\nfinally: new()")
        result = original.replace("c()", "\n    c()\n    new()")
        check(original, "try: ...\nexcept E: ...\nfinally: new()", result)

    def test_more_than_once(self):
        original = "if a:\n    x()\nif a:\n    y()"
        message = refused(original, "if a:\n    z()")
        assert "`if a:` is there more than once in the file, in lines 1 and 3. Write the line right above or" in message
        check(original, "if a:\n    x()\nz()", "if a:\n    x()\nz()\nif a:\n    y()")
        message = refused("if a: x()", "if a: y()\nif a: z()")
        assert "patch.py:1: the patch has more than one `if a:`, and it isn't clear which one is about" in message
        message = refused("if a: x()\nelif a: y()", "if a: z()")
        assert "more than one block has this header, with lines 1 and 2 in it" in message

    @pytest.mark.parametrize("header", ["if a:", "for a in b:", "while a:", "with a:"])
    def test_what_is_in_it_tells_which_one(self, header):
        """That counts more than what is next to it."""
        blocks = ["x = 1", "self.y = 1", "def z(): ...", "import d", "e()"]
        original = "\n".join(["c()", *(f"{header}\n    {code}" for code in blocks)])
        for old, new in [
            ("x = 1", "x = 2"),
            ("self.y = 1", "self.y = 2"),
            ("def z(): ...", "def z(): return 1"),
            ("import d", "import d\n    f()"),
            ("e()", "e()\n    f()"),
        ]:
            for patch in f"{header}\n    {new}", f"c()\n{header}\n    {new}":
                check(original, patch, original.replace(old, new))
        both = f"c()\n{header}\n    x = 1\nc(x)\n{header}\n    x = 2"
        said = "is there more than once in the file, in lines 2 and 5. Write the line right above or below it, or some"
        assert f"`{header}` {said} of the code in it, in the patch too" in refused(both, f"{header}\n    x = 3")
        check(both, f"c()\n{header}\n    x = 3", both.replace("x = 1", "x = 3"))
        check(both, f"c()\n{header}\n    x = 2\n    f()", f"{both}\n    f()")  # it's the same line

    def test_what_is_in_it_tells_which_try(self):
        original = "import os\ntry: import a\nexcept E: a = None\ntry: import b\nexcept E: b = None\nrun(a, b)"
        for name in "a", "b":
            for patch in "try: ...\nexcept E: X = c()", "import os\ntry: ...\nexcept E: X = c()\nrun(...)":
                check(original, patch.replace("X", name), original.replace(f"{name} = None", f"{name} = c()"))


class TestOrder:
    """A patch has its code in the order of the file. That tells which code it means, and where new code goes."""

    @pytest.mark.parametrize(
        ("original", "patch", "result"),
        [
            ("x = 1\na()\nx = 2", "x = 3\nx = 4", "x = 3\na()\nx = 4"),
            ("x = 1\na()\nx = 2\nb()", "a()\nx = 3\nb()", "x = 1\na()\nx = 3\nb()"),
            ("x = 1\na()\nx = 2\nb()", "a()\nx = 3", "x = 1\na()\nx = 3\nb()"),
            ("a()\nx = 1", "x = 2\na()\nx = 3", "x = 2\na()\nx = 3"),
            ("x = a(x)\nb()\nx = c(x)\nx = d", "x = e(x)\nx = a(x)\nb()", "x = e(x)\nx = a(x)\nb()\nx = c(x)\nx = d"),
            ("x = a()\nx = b(x)", "x = c()\nx = d(x)\nx = b(x)", "x = c()\nx = d(x)\nx = b(x)"),
            ("if a: x()\nb()\nif a: y()", "if a: x2()\nif a: y2()",
             "if a:\n    x()\n    x2()\nb()\nif a:\n    y()\n    y2()"),
            ("if a: x()\nb()\nif a: y()", "b()\nif a: y2()", "if a: x()\nb()\nif a:\n    y()\n    y2()"),
            ("try: a()\nfinally: b()\nc()\ntry: d()\nfinally: e()", "c()\ntry: ...\nfinally: ...\nx()",
             "try: a()\nfinally: b()\nc()\ntry: d()\nfinally: e()\nx()"),
        ],
    )  # fmt: skip
    def test_what_is_there_more_than_once(self, original, patch, result):
        check(original, patch, result)

    @pytest.mark.parametrize(
        ("original", "patch"),
        [
            ("x = 1\na()\nx = 2", "x = 2\nx = 1"),
            ("x = 1\na()\nx = 2\nb()\nx = 3", "x = 4\nc()"),
            ("x = 1\na()\nx = 2", "x = 3\nx = 4\nx = 5"),
            ("a()\nx = 1\na()\nx = 2", "a()\nx = 3"),
            ("if a: x()\nb()\nif a: y()", "if a: x2()"),
        ],
    )
    def test_when_it_does_not_tell(self, original, patch):
        assert "more than once in the file" in refused(original, patch)

    @pytest.mark.parametrize(
        ("original", "patch", "result"),
        [
            ("a()\nb()\nc()", "a()\nb()\nb()\nc()", "a()\nb()\nb()\nc()"),
            ("a()\nb()\nc()", "a()\nb()\nn()\nb()\nc()", "a()\nb()\nn()\nb()\nc()"),
            ("a()\nb()\nc()", "b()\nn()\nb()", "a()\nb()\nn()\nb()\nc()"),
            ("b()\nb()", "b()\nb()\nb()", "b()\nb()\nb()"),
            ("b()\na()\nb()", "a()\nb()\nb()", "b()\na()\nb()\nb()"),
            ("x = 0", "x = 1\nx = 2", "x = 1\nx = 2"),
            ("x = 0\nb(x)", "x = 1\nb(x)\nx = 2\nb(x)", "x = 1\nb(x)\nx = 2\nb(x)"),
            ("x: int = 0", "x = 1\nb(x)\nx = 2", "x: int = 1\nb(x)\nx = 2"),
            ("with a: b()\nc()", "with a: ...\nn()\nwith a:\n    b()\n    d()\nc()",
             "with a: b()\nn()\nwith a:\n    b()\n    d()\nc()"),
            ("x = 0\na(x)", "x = ...\nb(x)\nx = 0\na(x)", "x = 0\nb(x)\nx = 0\na(x)"),
        ],
    )  # fmt: skip
    def test_what_the_patch_has_more_often(self, original, patch, result):
        """One of them is the one that is there, the others are new."""
        check(original, patch, result)

    def test_what_the_patch_has_more_often_and_elsewhere(self):
        message = refused("b()\na()\nb()", "b()\nb()\nb()")
        assert "`b()` is there more than once in the file, in lines 1 and 3" in message
        message = refused("def f(): return 1", "@modify\ndef f():\n    return 2\n    return 3")
        assert message == "patch.py:4: `return 3` would never run below `return 2`"
        assert "there is no `x = ...` in the file" in refused("x = 1", "x = ...\na()\nx = ...")

    def test_none_of_them_is_in_order(self):
        message = refused("a()\nb()\nc()\na()", "b()\na()\nc()")
        assert message.startswith("patch.py:2: `a()` is above `b()` in the file, in line 1. Write it above that")
        assert "`x = 1` is above `a()` in the file, in line 1." in refused("x = 0\na()\na()", "a()\nx = 1")

    @pytest.mark.parametrize(
        ("original", "patch", "result"),
        [
            ("a()\nimport b\na()\nc()", "import b\na()\nn()", "a()\nimport b\na()\nn()\nc()"),
            ("a()\nc()\na()\nimport b", "n()\na()\nimport b", "a()\nc()\nn()\na()\nimport b"),
            ("x = 1\nclass B: y = 1\nx = 2", "@merge\nclass B: ...\nx = 3", "x = 1\nclass B: y = 1\nx = 3"),
            ("a()\ndef b(): ...\na()\nc()", "@modify\ndef b(): ...\na()\nn()", "a()\ndef b(): ...\na()\nn()\nc()"),
        ],
    )
    def test_a_function_or_an_import_next_to_it_tells_which_one(self, original, patch, result):
        check(original, patch, result)

    def test_a_marker_that_is_there_twice(self):
        """It only has to be clear which one it is if there is new code next to it."""
        original = "a()\nx = 1\nb()\ny = 1\na()\nz = 1\nb()"
        check(original, "y = 2\na()", original.replace("y = 1", "y = 2"))
        check(original, "x = 2\nb()\nnew()", original.replace("x = 1\nb()", "x = 2\nb()\nnew()"))
        message = "patch.py:1: `a()` is there more than once in the file, in lines 1 and 5. Write the line right above"
        assert message in refused(original, "a()\nnew()")
        assert message.replace(":1:", ":2:") in refused(original, "new()\na()")
        assert message not in patched(original, "a()\ny = 2\nnew()")

    def test_another_order(self):
        """It can be a mistake, or the patch wants to have it twice."""
        assert refused("x = 1\nrun()", "run()\nx = 2") == (
            "patch.py:2: `x = 2` is above `run()` in the file, in line 1. Write it above that in the patch too, "
            "or use insert_after() to have it there twice"
        )
        assert "`b()` is above `a()` in the file" in refused("b()\na()", "a()\nb()")
        assert "`a = b` is above `b = 3` in the file" in refused("a = 1\nb = 2", "b = 3\na = b")

    def test_the_order_of_calls(self):
        """A call can use what the object that it gets has in it, and two of them can work together."""
        original = "def f(self):\n    self.x = 1\n    y = self.run()\n    z = 1\n    a = b()\n    c = d()"
        message = refused(original, "@modify\ndef f():\n    y = ...\n    self.x = 2")
        assert message.startswith("patch.py:4: `self.x = 2` is above `y = ...` in `f`, in line 2.")
        assert "`a = e()` is above `c = d()`" in refused(original, "@modify\ndef f():\n    c = d()\n    a = e()")
        result = original.replace("z = 1", "z = 2\n    y2()")
        check(original, "@modify\ndef f():\n    y = ...\n    z = 2\n    y2()", result)
        check("a = env('A')\nb = env('B')", "b = env('C')\na = env('D')", "a = env('D')\nb = env('C')")

    def test_another_order_that_does_not_matter(self):
        check("a = 1\nb = 2\nc = 3", "c = 4\na = 5\nnew = 6", "a = 5\nnew = 6\nb = 2\nc = 4")
        check("a = 1\nb = 2\nc()", "b = 3\na = 4\nuse(a, b)", "a = 4\nb = 3\nuse(a, b)\nc()")
        check("a = 1\ndef f(): ...\nb()", "b()\n@override\ndef f(): x\nc()", "a = 1\ndef f(): x\nb()\nc()")

    def test_the_patch_says_where_it_goes(self):
        """Then it doesn't matter where else the file sets what the new code changes."""
        original = "x.a = A()\nrun()\nstop()\nx.a = None"
        check(original, "run()\nx.a.b = 1\nstop()", "x.a = A()\nrun()\nx.a.b = 1\nstop()\nx.a = None")
        check(original, "run()\nx.a.b = 1", "x.a = A()\nrun()\nx.a.b = 1\nstop()\nx.a = None")
        check("d = {}\nd[1] = a\nd = {}", "d[1] = a\nd[2] = b", "d = {}\nd[1] = a\nd[2] = b\nd = {}")
        check("a()\nd = {}\nd[1] = a", "a()\ne = d = {}\nd[1] = b\nd = {}\nd[1] = a",
              "a()\ne = d = {}\nd[1] = b\nd = {}\nd[1] = a")  # fmt: skip
        check("run()\nx = X()\nstop()", "run()\nx.a = 1", "run()\nx = X()\nx.a = 1\nstop()")

    def test_one_more_step(self):
        """In place of the one that is there, it would have nothing to work with."""
        check("x = load()\nrun(x)", "x = clean(x)", "x = load()\nx = clean(x)\nrun(x)")
        check("x = load()\nx = clean(x)", "x = clean(x, 1)", "x = load()\nx = clean(x, 1)")
        check("x = load()\nx = x.a(1).b()", "x = x.a(2).b()", "x = load()\nx = x.a(2).b()")
        check("x = load()\nx = clean(x)", "x = load(1)", "x = load(1)\nx = clean(x)")
        assert "`x` is set more than once in the file, in lines 1 and 2" in refused("x = load()\nx = clean(x)", "x = 1")
        check("x = load()\nx = clean(x)\nrun(x)", "x = ...\nnew()\nrun(x)",
              "x = load()\nx = clean(x)\nnew()\nrun(x)")  # fmt: skip
        original = "def f():\n    x = load()"
        check(original, "@modify\ndef f():\n    x = clean(x)", original + "\n    x = clean(x)")

    @pytest.mark.parametrize("name", ["self.x", "x", "d['x']"])
    def test_one_more_step_or_not(self, name):
        """If there is a value from somewhere else, it could be in place of the other one too."""
        original = f"def f(self, x):\n    {name} = load()"
        patch = f"@modify\ndef f():\n    {name} = clean({name})"
        message = "patch.py:3: it isn't clear if this goes in the place of line 2, or below it. Use replace(), or write"
        assert message in refused(original, patch)
        check(original, patch.replace("():\n", f"():\n    {name} = ...\n"), f"{original}\n    {name} = clean({name})")
        message = refused(original.replace("load()", f"other({name})"), patch)
        assert "patch.py:3: it isn't clear if this goes in the place of line 2, or below it." in message
        check(original, patch.replace("    ", "    ...\n    "), f"{original}\n    {name} = clean({name})")

    def test_one_more_step_of_a_chain(self):
        """The lines around it have to say which one it is, if the file has more of them."""
        original = "def f(x):\n    x = x.a('&')\n    x = x.a('<')\n    return x"
        patch = "@modify\ndef f(x):\n    x = x.a('&')\n    x = x.a('>')"
        message = "patch.py:4: it isn't clear if this goes in the place of line 3, or below it."
        assert message in refused(original, patch)
        check(original, f"{patch}\n    return x", original.replace("'<'", "'>'"))
        check("x = a()\nx = x.a('&')\nb(x)", "x = x.a('>')", "x = a()\nx = x.a('>')\nb(x)")

    def test_one_more_step_in_a_place(self):
        """The patch says where it goes, but not if the line that is there stays."""
        original = "x = 1\na()\nx = 2\nb()"
        message = refused(original, "x = 1\na()\nx = clean(x)\nb()")
        assert "patch.py:3: it isn't clear if this goes in the place of line 3, or below it." in message
        original = "def f(x):\n    x = load()\n    a()\n    b(x)"
        patch = "@modify\ndef f():\n    a()\n    x = clean(x)"
        check(original, patch, original.replace("a()", "a()\n    x = clean(x)"))

    @pytest.mark.parametrize(
        ("original", "patch", "result"),
        [
            ("a()\nif b:\n    x = 1\nc(x)", "a()\nx = 0", "a()\nx = 0\nif b:\n    x = 1\nc(x)"),
            ("a = 1\nif b:\n    x = 2", "a = 1\nx = 0", "a = 1\nx = 0\nif b:\n    x = 2"),
            ("if b:\n    x = 2\nc(x)", "x = 0\n...", "x = 0\nif b:\n    x = 2\nc(x)"),
            ("x = 1\na(x)\nx = 2", "x = 5\nnew()\na(x)", "x = 5\nnew()\na(x)\nx = 2"),
            ("a()\nx = x or 1\nb(x)\nx = c()\nb(x)", "a()\nx = 2", "a()\nx = 2\nb(x)\nx = c()\nb(x)"),
            ("x = int(h)\nt = 1 - h\nx = x % 6\na(t, x)", "t = 1 - h\nx = 0", "x = int(h)\nt = 1 - h\nx = 0\na(t, x)"),
        ],
    )
    def test_a_value_in_a_place(self, original, patch, result):
        """The line next to it in the patch says which value it is, or that it's one more."""
        check(original, patch, result)

    @pytest.mark.parametrize(
        ("original", "patch", "result"),
        [
            ("x = {}\nx.update(y)\nrun(x)", "x[1] = 2\nrun(x)", "x = {}\nx.update(y)\nx[1] = 2\nrun(x)"),
            ("w = a.w\nh = a.h\nrun(w, h)", "w = 1\nr = w / h", "w = 1\nh = a.h\nr = w / h\nrun(w, h)"),
            ("import sys\nprint(sys.path)", "import os\nsys.path += [os.getcwd()]",
             "import sys\nimport os\nsys.path += [os.getcwd()]\nprint(sys.path)"),
            ("size = 1\nbox = Box()", "box.x = 1\npad = 3\nbox.y = pad\nsize = 2",
             "pad = 3\nsize = 2\nbox = Box()\nbox.x = 1\nbox.y = pad"),
            ("x = []\ny = 1\nx += [1]\nz = 1", "y = 2\nx += [2]", "x = []\ny = 2\nx += [2]\nx += [1]\nz = 1"),
            ("def f(c):\n    n = 1\n    c.read(n)\n    c = merge(c)", "@modify\ndef f():\n    n = 1\n    c.x = 1",
             "def f(c):\n    n = 1\n    c.x = 1\n    c.read(n)\n    c = merge(c)"),
            ("def f():\n    a()\n    import b\n    return b.c", "@modify\ndef f():\n    import b\n    a()\n    x = b.d",
             "def f():\n    a()\n    import b\n    x = b.d\n    return b.c"),
        ],
    )  # fmt: skip
    def test_new_code_has_what_it_needs(self, original, patch, result):
        check(original, patch, result)

    def test_new_code_that_cannot_have_what_it_needs(self):
        message = refused("x = 1", "y = x + 1\nx = 2")
        assert message == "patch.py:1: `y = x + 1` needs `x = 2` in line 1, so it can't be above that"
        message = refused("a = 1\nb = 2", "b = 3\nnew()\na = 4")
        assert "`new()` can't be above `a = 4` in line 1, because it has to be below `b = 3` in line 2" in message

    def test_one_loop_becomes_two(self):
        original = "for a in b:\n    a.x()\nc()"
        patch = "for a in b:\n    a.x()\n    a.y()\nfor a in b:\n    a.z()\nc()"
        check(original, patch, patch)

    def test_one_if_in_two_parts(self):
        """The second part would be new code, which has no effect here."""
        original = "def f():\n    if a: return 1\n    elif b: return 2"
        message = refused(original, "@modify\ndef f():\n    if a: return 3\n    if b: return 4")
        assert message.startswith("patch.py:3: `if a:` and `if b:` are branches of one `if`, in line 2. Write them")
        original = "if a: x()\nif a: y()\nelif b: z()"
        check(original, "if a: ...\nnew()\nif b: ...", "if a: x()\nnew()\nif a: y()\nelif b: z()")
        check("if a: x()", "if a: ...\nif a: y()", "if a: x()\nif a: y()")

    def test_code_that_would_never_run(self):
        original = "def f():\n    if a: return 1\n    else: return 2"
        message = refused(original, "@modify\ndef f():\n    if a: ...\n    log()")
        assert message == "patch.py:4: `log()` would never run below `if a:`"
        message = refused(original, "@modify\ndef f():\n    return 3\n    ...")
        assert message == "patch.py:4: `...` is the code that is there, and that would never run below `return 3`"


class TestFunctionBodies:
    def test_new_code_goes_in_front_of_the_return(self):
        new = "@modify\ndef f():\n    y()"
        check("def f():\n    x()\n    return 1", new, "def f():\n    x()\n    y()\n    return 1")
        check("def f():\n    x()\n    raise E", new, "def f():\n    x()\n    y()\n    raise E")
        check(
            "def f():\n    if a:\n        return 1\n    else:\n        return 2",
            new,
            "def f():\n    y()\n    if a:\n        return 1\n    else:\n        return 2",
        )

    @pytest.mark.parametrize(
        "last",
        [
            "with a:\n        return 1",
            "try:\n        return a\n    except E:\n        raise",
            "while True:\n        a()",
            "match a:\n        case 1:\n            return 1\n        case _:\n            return 2",
        ],
    )
    def test_new_code_goes_in_front_of_a_block_that_leaves(self, last):
        check(f"def f(a):\n    {last}", "@modify\ndef f():\n    y()", f"def f(a):\n    y()\n    {last}")

    @pytest.mark.parametrize(
        "last", ["with a: x()", "while True: break", "while a: x()", "try: return 1\n    except E: x()"]
    )
    def test_new_code_goes_below_other_blocks(self, last):
        check(f"def f(a):\n    {last}", "@modify\ndef f():\n    y()", f"def f(a):\n    {last}\n    y()")

    def test_a_return_that_would_keep_the_rest_from_running(self):
        original = "def f():\n    if a:\n        a.close()\n        return 1\n    else:\n        return 2"
        message = refused(original, "@modify\ndef f():\n    return 3")
        assert "patch.py:3: above `if a:`, `return 3` would keep that from running. Use replace() on it, or" in message

    def test_three_dots_are_the_old_code(self):
        check(
            "def f():\n    '''Doc.'''\n    import a\n    x()\n    return 1",
            "@modify\ndef f():\n    before()\n    ...\n    after()",
            "def f():\n    '''Doc.'''\n    before()\n    import a\n    x()\n    after()\n    return 1",
        )
        check("a()\nimport b\nc()", "...\nnew()\nimport b", "a()\nnew()\nimport b\nc()")
        assert "it isn't clear where the code between these two `...` goes" in refused("a()\nb()", "...\nc()\n...")
        message = refused("a = 1\nb(a)", "log(a)\n...")
        assert message == "patch.py:1: `log(a)` needs `a = 1` in line 1, so it can't be above that"

    def test_next_to_three_dots(self):
        """What is above and below them isn't about the code in the middle."""
        above, below = "@modify\ndef f():\n    a.x = 0\n    ...", "@modify\ndef f():\n    ...\n    a.x = 0"
        original = "def f(a):\n    a.x = 1\n    run()"
        check(original, above, original.replace("1", "0"))
        check(original, below, f"{original}\n    a.x = 0")
        original = "def f(a):\n    run()\n    a.x = 1"
        check(original, above, original.replace("run", "a.x = 0\n    run"))
        check(original, below, original.replace("1", "0"))
        message = refused("a()\nif b: x()\nc()", "if b: y()\n...")
        assert "`if b:` is in line 2, and `...` is all of the code that is there. If it is about that one," in message

    def test_a_return_is_replaced(self):
        check("def f():\n    x()\n    return 1", "@modify\ndef f():\n    return 2", "def f():\n    x()\n    return 2")
        check("def f(): x()", "@modify\ndef f():\n    return 2", "def f():\n    x()\n    return 2")
        original = "def f():\n    x()\n    return 1\n    y()\n    return 1"  # the rest never runs
        check(original, f"@modify\n{original}", original)
        check(original, "@modify\ndef f():\n    y()\n    return 2", original[:-1] + "2")

    def test_what_is_there_already_marks_a_place(self):
        check(
            "def f():\n    a()\n    b(1, 2)\n    c()",
            "@modify\ndef f():\n    b(...)\n    new()\n    c()",
            "def f():\n    a()\n    b(1, 2)\n    new()\n    c()",
        )
        assert "there is no `d(...)` in `f`" in refused("def f(): a()", "@modify\ndef f():\n    d(...)")
        original = "def f():\n    global a\n    if a: b()"
        check(original, "@modify\ndef f():\n    global a\n    new()", original.replace("if", "new()\n    if"))

    def test_edits_mark_a_place(self):
        original = "def f():\n    a()\n    b()\n    c()\n    d()"
        check(
            original,
            "@modify\ndef f():\n    one()\n    remove('b()')\n    two()\n    replace('c', 'e')\n    three()",
            "def f():\n    a()\n    one()\n    two()\n    e()\n    three()\n    d()",
        )
        check(
            original,
            "@modify\ndef f():\n    replace_line(1, 'x()')\n    one()\n    insert_line(4, 'y()')\n    two()",
            "def f():\n    x()\n    one()\n    b()\n    c()\n    y()\n    d()\n    two()",
        )

    def test_an_edit_that_empties_a_block(self):
        original = "if a:\n    x()\nelse:\n    y()"
        check(original, "remove('x()')\nnew()", original.replace("x()", "pass") + "\nnew()")
        check(original, "remove('y()')\nnew()", "if a:\n    x()\nnew()")
        check(
            "def f():\n    if a:\n        return 1\n    else:\n        return 2",
            "@modify\ndef f():\n    remove('return 1')\n    new()",
            "def f():\n    if a:\n        pass\n    else:\n        return 2\n    new()",
        )

    def test_edits_count_less_than_code(self):
        original = "a()\nb()\nc()\nd()"
        check(original, "remove('d()')\nnew()\nb()", "a()\nnew()\nb()\nc()")
        check(original, "c()\nreplace('a', 'e')\nnew()", "e()\nb()\nc()\nnew()\nd()")

    def test_global_and_docstring(self):
        check(
            "def f():\n    global a\n    a = 1",
            "@modify\ndef f():\n    'Doc.'\n    global a, b\n    b = 1",
            "def f():\n    'Doc.'\n    global b\n    global a\n    b = 1\n    a = 1",
        )
        check(
            "def f():\n    x()\n    global a\n    a = 1",
            "@modify\ndef f():\n    log(a)\n    x()",
            "def f():\n    global a\n    log(a)\n    x()\n    a = 1",
        )


class TestImports:
    @pytest.mark.parametrize(
        ("original", "patch", "result"),
        [
            ("import a\nx = 1", "import b", "import a\nimport b\nx = 1"),
            ("'''Doc.'''\nx = 1", "import b", "'''Doc.'''\nimport b\nx = 1"),
            ("x = 1", "import b\nfrom c import d", "import b\nfrom c import d\nx = 1"),
            ("import a, b", "import b, c", "import a, b\nimport c"),
            ("from a import b\nx = 1", "from a import b, c as d", "from a import b, c as d\nx = 1"),
            ("from a import (\n    b,  # why\n)\nx = 1", "from a import c", "from a import b, c\nx = 1"),
            ("from a import *", "from a import b", "from a import *\nfrom a import b"),
            ("from .a import b", "from a import b", "from .a import b\nfrom a import b"),
            ("from __future__ import annotations\nimport a", "from __future__ import division",
             "from __future__ import annotations, division\nimport a"),
            ("'''Doc.'''\nimport a", "from __future__ import annotations",
             "'''Doc.'''\nfrom __future__ import annotations\nimport a"),
            ("__all__ = ['a']\nimport a\nx = 1", "import b", "__all__ = ['a']\nimport a\nimport b\nx = 1"),
            ("import a.b\nx = 1", "import a.c", "import a.b\nimport a.c\nx = 1"),
            ("x = 1\nfrom a import b\ny = 1", "from c import b", "x = 1\nfrom a import b\nfrom c import b\ny = 1"),
            ("try:\n    import a\nexcept ImportError:\n    a = None", "try:\n    import b\nexcept ImportError: ...",
             "try:\n    import a\n    import b\nexcept ImportError:\n    a = None"),
        ],
    )  # fmt: skip
    def test_added(self, original, patch, result):
        check(original, patch, result)

    @pytest.mark.parametrize(
        ("original", "patch", "result"),
        [
            ("import a\ntry: import b\nexcept E: import c as b\nb.x()", "import b",
             "import a\ntry: import b\nexcept E: import c as b\nimport b\nb.x()"),
            ("from a import b\nfrom c import d\nd()", "from a import d",
             "from a import b\nfrom c import d\nfrom a import d\nd()"),
            ("import a\na.x = 1\nfrom b.c import d\nd()", "from b.c import d, e",
             "import a\na.x = 1\nfrom b.c import d, e\nd()"),
            ("import a\na.x = 1\nfrom b.c import d\nd()", "from b.d import e",
             "import a\na.x = 1\nfrom b.c import d\nfrom b.d import e\nd()"),
            ("import a\nimport b.c\nx = 1", "import a\na.x(0)", "import a\na.x(0)\nimport b.c\nx = 1"),
        ],
    )  # fmt: skip
    def test_it_has_an_effect(self, original, patch, result):
        """It goes below what else sets the name, and not above code that has to run before a package is imported."""
        check(original, patch, result)

    def test_not_a_place_for_other_code(self):
        check("import a\nx = 1\ny = 1", "import b\nz()", "import a\nimport b\nx = 1\ny = 1\nz()")
        check(
            "import a\ndef f(): ...\ndef g(): ...",
            "@modify\ndef f(): ...\nimport a, b\ndef new(): ...",
            "import a\nimport b\ndef f(): ...\ndef new(): ...\ndef g(): ...",
        )

    @pytest.mark.parametrize(
        ("patch", "result"),
        [
            ("import os\nos.x = 1\nimport b\nb.y()", "import a\nimport os\nos.x = 1\nimport b\nb.y()\nimport c\nz = 1"),
            ("a.x()\nfrom b import d\nz = 2", "import a\nimport b\nimport c\na.x()\nfrom b import d\nz = 2"),
            ("z = 2\nimport a\nx = 1", "import a\nimport b\nimport c\nz = 2\nx = 1"),
        ],
    )
    def test_below_other_code_an_import_keeps_its_place(self, patch, result):
        """What is above it can be there to run first, like setting an environment variable."""
        check("import a\nimport b\nimport c\nz = 1", patch, result)


    @pytest.mark.skipif(sys.version_info < (3, 15), reason="new in Python 3.15")
    @pytest.mark.parametrize(
        ("original", "patch", "result"),
        [
            ("import a\nx = 1", "lazy import a", "lazy import a\nx = 1"),
            ("lazy import a\nx = 1", "import a", "import a\nx = 1"),
            ("from a import b\nx = 1", "lazy from a import c", "from a import b\nlazy from a import c\nx = 1"),
            ("lazy from a import b, c\nx = 1", "from a import b", "lazy from a import c\nfrom a import b\nx = 1"),
        ],
    )
    def test_lazy(self, original, patch, result):
        check(original, patch, result)


class TestTheEnd:
    def test_the_main_block_stays_last(self):
        original = "x = 1\nif __name__ == '__main__': run()"
        check(original, "y()", "x = 1\ny()\nif __name__ == '__main__': run()")
        check(original, "if __name__ == '__main__': ...\ndone()", original + "\ndone()")


class TestWholeFiles:
    def test_an_empty_patch(self):
        assert patched("x = 'a' # why\n", "") == "x = 'a'\n"
        assert patched("x = 1\n", "'''About this patch.'''\nfrom py_patcher import *\npass\n") == "x = 1\n"

    def test_an_empty_original(self):
        assert patched("", "x = 1\n") == "x = 1\n"
        assert patched("", "") == ""

    def test_the_comments_at_the_start_stay(self):
        """They can mean something to Python, Cython or a build."""
        original = "#!/usr/bin/env python\n# coding: latin-1\n\n# type: ignore\nx = 1  # gone\n"
        assert patched(original, "x = 2") == "#!/usr/bin/env python\n\n# type: ignore\nx = 2\n"

    def test_the_result_is_valid(self):
        message = "patch.py: the patched file isn't valid, 'return' outside function: `return 1`"
        assert message in refused("x = 1", "return 1")
        assert patched("return 1\n", "x = 1") == "x = 1\nreturn 1\n"  # it wasn't before either

    def test_the_result_says_what_the_patch_does(self):
        """In a `case`, a name would catch everything."""
        message = refused("x = 0\nmatch a:\n    case 1:\n        x()", "replace('1', 'b')")
        assert message == "patch.py: `match a:` from line 2 can't be written as Python after this patch"

    @pytest.mark.skipif(sys.version_info < (3, 14), reason="new in Python 3.14")
    def test_a_template_string(self):
        """It has its expressions as text too, and that is what gets written."""
        assert "`x = t'a{b}'` from line 1 can't be written" in refused("x = t'a{b}'", "replace('b', 'c')")
        check("x = t'a{b}'", "replace_text('a', '')", "x = t'{b}'")

    def test_long_ones(self):
        long = "x = " + " + ".join(["a"] * 600)
        assert patched(long, "y = 1") == f"y = 1\n{long}\n"
        many = "if a == 0:\n    b()\n" + "".join(f"elif a == {n}:\n    b()\n" for n in range(1, 300))
        assert patched("", many) == many
        chain = "a" + ".b(1)" * 200
        assert patched("x = 1", chain) == f"x = 1\n{chain}\n"

    def test_no_warnings(self):
        with warnings.catch_warnings():
            warnings.simplefilter("error")
            assert patched("x = '\\d'", "y = '\\d'") == "y = '\\\\d'\nx = '\\\\d'\n"
