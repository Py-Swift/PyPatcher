"""Where the new code of a patch goes."""

import pytest

from helpers import check, patched, refused, text
from py_patcher import patch_source


def in_function(code: str, header: str = "def f(self, x):") -> str:
    return header + "\n    " + code.replace("\n", "\n    ")


class TestBelowWhatItNeeds:
    @pytest.mark.parametrize(
        ("original", "patch", "result"),
        [
            # another branch or later code sets it too
            ("if a:\n    x = 1\n    b()\nelse:\n    x = 2", "if a:\n    log(x)",
             "if a:\n    x = 1\n    b()\n    log(x)\nelse:\n    x = 2"),
            ("if a:\n    b()\n    x = 1\nelse:\n    x = 2", "if a:\n    b()\n    log(x)",
             "if a:\n    b()\n    x = 1\n    log(x)\nelse:\n    x = 2"),
            # a block that uses and changes it
            ("import os\nx = [1]", "import os\nif os.name:\n    x += [2]",
             "import os\nx = [1]\nif os.name:\n    x += [2]"),
            ("a()\nx = b()\nc(x)", "a()\nif x is None:\n    x = 0", "a()\nx = b()\nif x is None:\n    x = 0\nc(x)"),
            ("a()\nx = b()\nc(x)", "a()\nfor y in x:\n    x = y", "a()\nx = b()\nfor y in x:\n    x = y\nc(x)"),
            # a class that only a type has used so far
            ("def f() -> A: ...\nclass A: ...", "class B(A): ...", "def f() -> A: ...\nclass A: ...\nclass B(A): ..."),
            ("def f(): ...\ndef g(a: A): ...\nclass A: ...", "def f(): return B()\nclass B(A): ...",
             "def f(): return B()\ndef g(a: A): ...\nclass A: ...\nclass B(A): ..."),
            # an import with another name doesn't set it
            ("from a import f as _f\nx = 1\ndef f(): return _f()", "x = 1\ny = f()",
             "from a import f as _f\nx = 1\ndef f(): return _f()\ny = f()"),
            ("import a as _a\nx = 1\na = _a.b", "x = 1\na.c()", "import a as _a\nx = 1\na = _a.b\na.c()"),
            # a name from a star import
            ("import a\nfrom b import *\nx = B(1)", "import a\ny = B(2)",
             "import a\nfrom b import *\ny = B(2)\nx = B(1)"),
            # what a function uses that it calls
            ("import a\nclass C: x = 1\nrun()", "import a\ndef f():\n    C.x = 0\nif a.b:\n    f()",
             "import a\ndef f():\n    C.x = 0\nclass C: x = 1\nif a.b:\n    f()\nrun()"),
            ("import a\nLEVEL = 1\nrun()",
             "import a\nclass C:\n    def __init__(self):\n        self.x = LEVEL\nc = C()",
             "import a\nclass C:\n    def __init__(self):\n        self.x = LEVEL\nLEVEL = 1\nc = C()\nrun()"),
        ],
    )  # fmt: skip
    def test_a_name(self, original, patch, result):
        check(original, patch, result)

    def test_an_own_attribute(self):
        """In an `__init__` it has none before."""
        header = "def __init__(self):"
        original = in_function("super().__init__()\nself.x = 1\nself.draw()", header)
        new = in_function("super().__init__()\nself.y = self.x * 2\nself.draw()", header)
        check(original, f"@modify\n{new}", original.replace("self.draw", "self.y = self.x * 2\n    self.draw"))
        original = in_function("a()\nself.x = 1\nself.draw()")
        check(original, "@modify\ndef f():\n    a()\n    log(self.x)", original.replace("a()", "a()\n    log(self.x)"))

    @pytest.mark.parametrize(
        ("original", "patch", "message"),
        [
            ("x = 1\ndef f(): return 1", "x = f()",
             "patch.py:1: `x = f()` needs `def f():` in line 2, so it can't be above"),
            ("class A: ...\nclass B: ...", "@merge\nclass A(B): ...",
             "patch.py:2: `class A(B):` needs `class B:` in line 2"),
            ("@a\ndef f(): ...\ndef b(g): ...", "@modify\n@b\ndef f(): ...",
             "patch.py:3: `def f():` needs `def b(g):` in line 3"),
        ],
    )  # fmt: skip
    def test_a_change_needs_something_too(self, original, patch, message):
        assert message in refused(original, patch)

    @pytest.mark.parametrize(
        "edit", ["remove('path = find()')", "replace_line(1, 'log()')", "replace('path = find()', 'name = 1')"]
    )
    def test_old_code_that_loses_what_it_needs(self, edit):
        original = "def f():\n    path = find()\n    path = path or 1\n    run(path)"
        message = refused(original, f"@modify\ndef f():\n    {edit}\n    new()")
        assert message.startswith("patch.py:3: `path = path or 1` in line 3 needs `path`, and nothing above it sets")

    def test_code_that_can_have_what_it_needs(self):
        original = "def f():\n    path = find()\n    try: run(path)\n    finally: end()"
        patch = "@modify\ndef f():\n    remove('path = find()')"
        new = "for path in find(): pass"  # that sets it, if there is something to find
        result = f"def f():\n    try:\n        {new}\n        run(path)\n    finally: end()"
        check(original, f"{patch}\n    insert_before('run(path)', '{new}')", result)
        # Without a value in the function, a name is that of the file.
        check(original, patch, original.replace("path = find()", "").replace("    \n", ""))
        # New code can be above a line that sets what it sets itself.
        new = result.split("\n", 1)[1]
        end = "    a()\n    path = 1"
        check(f"def f():\n{end}", f"@modify\ndef f():\n{new}\n    a()", f"{result}\n{end}")

    def test_a_new_class_goes_above_what_needs_it(self):
        result = "class B: ...\nclass A(B):\n    x = 1"
        check("class A:\n    x = 1", "@merge\nclass A(B): ...\nclass B: ...", result)
        original = "def f(): return 1\ndef g(): return 2"
        patch = "def new(h): return h\n@modify\n@new\ndef g(): ...\n@modify\n@new\ndef f(): ..."
        check(original, patch, "def new(h): return h\n@new\ndef f(): return 1\n@new\ndef g(): return 2")


class TestBelowWhatItChanges:
    @pytest.mark.parametrize(
        ("original", "patch", "result"),
        [
            ("self.a = A()\nself.b = B()", "self.a.x = 1\nself.b.x = 2",
             "self.a = A()\nself.a.x = 1\nself.b = B()\nself.b.x = 2"),
            ("x = None\nif a:\n    x = [1]\nlog(x)", "x.append(2)",
             "x = None\nif a:\n    x = [1]\nlog(x)\nx.append(2)"),
            ("x = None\nif a:\n    x = [1]\nlog(x)", "x += [2]", "x = None\nif a:\n    x = [1]\nx += [2]\nlog(x)"),
            ("a()\nx = 1\nb(x)", "a()\nif c:\n    x = 2", "a()\nx = 1\nif c:\n    x = 2\nb(x)"),
            ("x = 1\nb(x)", "if c:\n    x = 2", "x = 1\nif c:\n    x = 2\nb(x)"),
        ],
    )  # fmt: skip
    def test_a_value(self, original, patch, result):
        check(in_function(original), "@modify\n" + in_function(patch), in_function(result))

    @pytest.mark.parametrize("there", ["from a import x, y", "import x", "def x(): ...", "class x: ..."])
    def test_a_name_that_has_a_value(self, there):
        """What uses it further down gets the new one."""
        check(f"{there}\nb = 1\nc(x)", "x = 5", f"{there}\nx = 5\nb = 1\nc(x)")

    def test_a_function_in_an_if(self):
        """Above the one that is there, it would have no effect."""
        original = "import a\ndef f(): return 1\nx = 1"
        new = "if a.b:\n    def f(): return 2"
        check(original, f"import a\n{new}", f"import a\ndef f(): return 1\n{new}\nx = 1")
        check(original, new, f"import a\ndef f(): return 1\n{new}\nx = 1")

    @pytest.mark.parametrize(
        ("code", "message"),
        [
            ("b = B(1)\nc.add(b)\nb = B(2)\nc.add(b)",
             "patch.py:3: `b.x` is set more than once in `f`, in lines 2 and 4. Write the line right"),
            ("c.add(b)\nb = B(2)", "patch.py:3: `b.x` is set after it is used in `f`, in line 3."),
            ("if a:\n    b = B(1)\nc.add()",
             "patch.py:3: `b.x` is only set inside other blocks, in line 3. Write"),
        ],
    )  # fmt: skip
    def test_when_it_is_not_clear(self, code, message):
        original = in_function(code, "def f(self, b):" if code.startswith("c") else "def f(self):")
        assert message.split(" ", 1)[1].split("`", 2)[2] in refused(original, "@modify\ndef f():\n    b.x = 1")


class TestNextToOtherCode:
    @pytest.mark.parametrize(
        ("original", "patch", "result"),
        [
            # between two imports
            ("import a\nfrom .b import c", "import a\nX = 1\nfrom .b import c", "import a\nX = 1\nfrom .b import c"),
            ("import a\nimport b", "import a\nX = 1\na.x['y'] = X\nimport b",
             "import a\nX = 1\na.x['y'] = X\nimport b"),
            ("import a\nimport b", "import a\nX = '/x'\na.path.insert(0, X)",
             "import a\nX = '/x'\na.path.insert(0, X)\nimport b"),
            # an edit counts less than a line
            ("a(1)\nb = B()\nc(b)", "replace('1', '2')\nb.x = 1\nc(b)", "a(2)\nb = B()\nb.x = 1\nc(b)"),
            # a function that is above that line in the file
            ("a()\ndef f(): return 1", "n()\n@override\ndef f(): return 2\na()", "n()\na()\ndef f(): return 2"),
        ],
    )  # fmt: skip
    def test_a_line(self, original, patch, result):
        check(original, patch, result)

    def test_below_a_function(self):
        """Also if something further down sets the same name, like for code that there is in C too."""
        original = "x = 1\ndef a(): ...\ndef b(): ...\ndef d(): ...\ntry:\n    from _c import b\nexcept E: pass"
        new = "def c(): return 2"
        patch = f"@modify\ndef b(): ...\n{new}\ntry:\n    from _c import b, c\nexcept E: ..."
        result = original.replace("def d", f"{new}\ndef d").replace("import b", "import b, c")
        check(original, patch, result)
        check(original, f"x = 1\n{patch}", result)
        original, new = "x = 1\ny = 0\na(y)\ndef b(): ...\ny = 3\na(y)", "if x:\n    y = 2"
        patch = f"@modify\ndef b(): ...\n{new}"
        check(original, f"x = 1\n{patch}", original.replace("y = 3", f"y = 3\n{new}"))
        assert "`y` is set more than once in the file, in lines 2 and 5." in refused(original, patch)

    def test_below_a_with_that_can_be_left(self):
        original = in_function("with a():\n    return b(x)\nreturn None")
        patch = "@modify\ndef f():\n    log()\n    return None"
        check(original, patch, original.replace("return None", "log()\n    return None"))

    def test_above_a_loop_that_leaves(self):
        loop = "for y in x:\n    if y: return y\nelse:\n    raise E"
        check(in_function(loop), "@modify\ndef f():\n    self.n += 1", in_function(f"self.n += 1\n{loop}"))

    @pytest.mark.parametrize(
        ("patch", "message"),
        [
            ("n = 1\nx = b(n)\na()",
             "patch.py:5: `a()` is above `x = b(n)` in `f`, in line 2. Write it above that in the"),
            ("b()\nn()\nreplace('b()', 'c()')\na()", "patch.py:6: `a()` is above `b()` in `f`, in line 2."),
        ],
    )
    def test_another_order(self, patch, message):
        """The reason that it gives is the real one, also if there is new code or an edit."""
        assert message in refused(in_function("a()\nx = 1\nb()"), "@modify\n" + in_function(patch, "def f():"))


class TestAroundThreeDots:
    def test_the_start_is_above_the_imports_too(self):
        """That can be why it's there: they can fail, or read something when they run."""
        original = in_function("import a\nreturn a.b()")
        patch = "@modify\ndef f():\n    if X: return 1\n    ..."
        check(original, patch, original.replace("import a", "if X: return 1\n    import a"))
        original = "import a\nfrom b import c\nc()"
        check(original, "a.x['y'] = 1\n...", original.replace("from", "a.x['y'] = 1\nfrom"))
        future = "from __future__ import annotations"
        check(f"{future}\nimport b", "x = 1\n...", f"{future}\nx = 1\nimport b")

    def test_a_line_above_them_that_is_there(self):
        original = in_function("super().f(1)\nself.x = 10\nself.run()")
        patch = "@modify\ndef f():\n    super().f(...)\n    self.x = 20\n    ..."
        check(original, patch, original.replace("10", "20"))
        check(original, patch.replace("    ...", "    log()\n    ..."), original.replace("10", "20\n    log()"))


class TestCodeThatIsElsewhere:
    """The patch can mean a line that is in another block, or put a block around one that is there."""

    RUN = "def run():\n    try:\n        start()\n    finally:\n        stop()"

    def test_a_line_in_another_block(self):
        message = refused(self.RUN, "@modify\ndef run():\n    prepare()\n    start()")
        assert message == (
            "patch.py:4: `start()` is only inside other blocks, in line 3. Write the block around it in the patch too, "
            "or use insert_after() to have it here as well"
        )
        message = refused(self.RUN, "@modify\ndef run():\n    prepare()\n    start(...)")
        assert "there is no `start(...)` in `run`, only inside other blocks, in line 3. Write the block" in message
        message = refused("with a:\n    if b: c()", "if b: d()")
        assert "`if b:` is only inside other blocks, in line 2." in message
        check(self.RUN, "@modify\ndef run():\n    ...\n    start()", f"{self.RUN}\n    start()")
        original = "if a: b()\nx = 1"
        check(original, "x = 2\nb()", "if a: b()\nx = 2\nb()")

    @pytest.mark.parametrize("header", ["if a:", "with a:", "for a in b:", "if a:\n        c()\n    else:"])
    def test_a_block_around_a_line(self, header):
        original = "def run():\n    prepare()\n    start()"
        message = refused(original, f"@modify\ndef run():\n    {header}\n        start()")
        said = header.split("\n")[0]
        assert f"patch.py:3: `start()` is in line 3 already. Use replace() to put `{said}` around that, or" in message
        new = f"    {header}\n        start()\n        more()"
        check(original, f"@modify\ndef run():\n{new}", f"{original}\n{new}")

    @pytest.mark.parametrize(
        ("old", "new", "there"),
        [
            ("yield x\nfinally: a()", "yield x\nfinally: b()", "yield x"),
            ("x = a(1)\nexcept E: x = None", "x = a(2)\nexcept E: x = None", "x = a(1)"),
            ("x = a(x)\nexcept E: pass", "x = a(x)\nexcept E: x = None", "x = a(x)"),
            ("a()\n    b()\nexcept E: pass", "a()\nexcept E: pass", "a()"),
            ("a()\nexcept E: pass", "a()\n    b()\nexcept E: pass", "a()"),
            ("a()\nexcept E: return 1", "a()\nexcept F: b()", "a()"),
            ("return a()\nexcept E: pass", "return a()\nexcept E: return 1", "return a()"),
            ("import a\nexcept E: b()", "import a\nexcept E: raise F", "import a"),
            ("with a as b: c = b.d()\nexcept E: pass", "with a(1) as b: c = b.d()\nexcept E: pass", "c = b.d()"),
        ],
    )  # fmt: skip
    def test_a_try_that_is_almost_there(self, old, new, there):
        """It has no header that says if it's about that one."""
        original = in_function(f"start()\ntry:\n    {old}\nstop()")
        message = f"the `try:` in line 3 has `{there}` in it too. If this is about that one, write a `...` in it"
        for patch in f"try:\n    {new}", f"start()\ntry:\n    {new}", f"try:\n    {new}\nstop()":
            assert message in refused(original, "@modify\n" + in_function(patch))
        for patch in f"stop()\ntry:\n    {new}", f"try:\n    {old}\ntry:\n    {new}":
            assert patched(original, "@modify\n" + in_function(patch)).count("try:") == 2

    @pytest.mark.parametrize(
        ("old", "new"),
        [
            # they don't do the same
            ("import a\n    B.add(a)\nexcept E: pass", "import c\n    B.add(c)\nexcept E: pass"),
            ("a()\n    n += 1\nexcept E: b()", "c()\n    n += 1\nexcept E: b()"),
            ("a()\n    if b: return\nfinally: c()", "d()\n    if b: return\nfinally: c()"),
            # what the first one sets doesn't count any more
            ("import a\nexcept E: a = None", "import a\nexcept E: import b as a"),
            ("a = b.c\nexcept E: a = 1", "a = b.d\nexcept E: a = 1"),
        ],
    )
    def test_another_try(self, old, new):
        original = in_function(f"start()\ntry:\n    {old}\nstop()", "def f(n):")
        result = original.replace("    stop()", in_function(f"try:\n    {new}\nstop()", "").lstrip("\n"))
        check(original, "@modify\n" + in_function(f"try:\n    {new}\nstop()", "def f():"), result)

    def test_a_block_that_does_the_same(self):
        """That is fine if it just sets something to the value that it has."""
        new = "if a:\n    x = 2\nelse:\n    x = 1"
        check("x = 1\nb(x)", new, f"x = 1\n{new}\nb(x)")
        new = "start()\nif a:\n    start()"
        check("start()", new, new)


class TestAboveWhatIsBelowIt:
    @pytest.mark.parametrize(
        ("original", "patch", "result"),
        [
            # the patch has nothing of the file above it
            ("a()\ndef f(): ...\nimport b\nc()", "x = 1\n@modify\ndef f(): ...\nc()",
             "a()\nx = 1\ndef f(): ...\nimport b\nc()"),
            ("a()\ndef f(): ...\nimport b\nc()", "x = 1\nimport b\nc()", "a()\ndef f(): ...\nx = 1\nimport b\nc()"),
            ("a()\nf()\nb()\nc()", "x = 1\nreplace('f()', 'g()')\nc()", "a()\nx = 1\ng()\nb()\nc()"),
            # but not if that is further up, so that it has another order
            ("a()\ndef f(): ...\nb()\nc()", "b()\nx = 1\n@modify\ndef f(): ...\nc()",
             "a()\ndef f(): ...\nb()\nx = 1\nc()"),
            # and never above what has to be first
            ("'text'\nfrom __future__ import annotations\nb()", "x = 1\nfrom __future__ import annotations\nb()",
             "'text'\nfrom __future__ import annotations\nx = 1\nb()"),
            ("def f():\n    'text'\n    global a\n    b()", "@modify\ndef f():\n    x = 1\n    global a\n    b()",
             "def f():\n    'text'\n    global a\n    x = 1\n    b()"),
        ],
    )  # fmt: skip
    def test_the_next_thing(self, original, patch, result):
        check(original, patch, result)

    @pytest.mark.parametrize(
        "helpers",
        [
            "A = 1\nB = [A]",
            "A = 1\nclass B: a = A",
            "class A: ...\nB = A()",
            "class A: ...\nb = [A]\nclass B: a = b",
            "def A(): ...\nB = A()",
            "import a\nA = a.b\nB = A.c",
            "if a:\n    A = 1\nelse:\n    A = 2\nB = A",
        ],
    )
    def test_what_else_needs_it(self, helpers):
        """The one that needs the last helper is above the one that the patch has next to it."""
        original = "class C: ...\ndef d(): ...\ne()"
        result = f"{helpers}\n{original}".replace("class C", "class C(B)")
        for patch in [
            f"{helpers}\n@modify\ndef d(): ...\n@merge\nclass C(B): ...",
            f"{helpers}\n@merge\nclass C(B): ...",
            f"{helpers}\ne()\n@merge\nclass C(B): ...",
        ]:
            check(original, patch, result)

    def test_above_a_late_import(self):
        """Code that calls something can be there to run before that. Then so is what it uses."""
        original = "def f():\n    import a\n    a.b()\n    c()"
        check(original, "@modify\ndef f():\n    x = 1\n    y = [x]\n    d(y)\n    import a\n    c()",
              "def f():\n    x = 1\n    y = [x]\n    d(y)\n    import a\n    a.b()\n    c()")  # fmt: skip


class TestConstants:
    """If the patch has nothing around a new one."""

    @pytest.mark.parametrize(
        ("original", "patch", "result"),
        [
            # below the imports at the start
            ("'''Doc.'''\nfrom __future__ import annotations\nimport b\nx = 1\nimport c", "DEBUG = True",
             "'''Doc.'''\nfrom __future__ import annotations\nimport b\nDEBUG = True\nx = 1\nimport c"),
            ("import a\nx = 1", "import b\nA, B = 1, a.b\nC: int = -A\nD = E = {'a': [b.C]}\nF: int",
             "import a\nimport b\nA, B = 1, a.b\nC: int = -A\nD = E = {'a': [b.C]}\nF: int\nx = 1"),
            # and below an `import *`, which can have the same name
            ("import a\nx = 1\nfrom b import *\ny = 1", "DEBUG = True",
             "import a\nx = 1\nfrom b import *\nDEBUG = True\ny = 1"),
            # it is made of something in the file
            ("import a\nx = 1\ny = 2\nz = 3", "A = x", "import a\nx = 1\ny = 2\nz = 3\nA = x"),
            ("import a\na.x = 1\ny = 2", "A = a.x", "import a\na.x = 1\ny = 2\nA = a.x"),
            ("import a\na.x.insert(0, 1)\ny = 2", "A = a.x[0]", "import a\na.x.insert(0, 1)\ny = 2\nA = a.x[0]"),
            # or of something that can have another value further down
            ("import a\ndef f():\n    global x\n    x = {}\nf()\ny = 2", "A = x",
             "import a\ndef f():\n    global x\n    x = {}\nf()\ny = 2\nA = x"),
            ("import a\nimport b\nb = b.c\ny = 1", "A = b.d", "import a\nimport b\nb = b.c\ny = 1\nA = b.d"),
            ("import a\nx = 1\nfrom b.c import d\ny = 2", "from b import e\nA = e",
             "import a\nx = 1\nfrom b.c import d\nfrom b import e\ny = 2\nA = e"),
            ("try:\n    import a\nexcept ImportError:\n    a = None\ny = 1", "import a\nA = a.b",
             "try:\n    import a\nexcept ImportError:\n    a = None\nimport a\ny = 1\nA = a.b"),
            ("from a import b\nx = 1\ny = 2", "A = b.c", "from a import b\nx = 1\ny = 2\nA = b.c"),
            # or of something that isn't there to see
            ("import a\na.b(globals())\ny = 1", "A = c", "import a\na.b(globals())\ny = 1\nA = c"),
            # a function gives it another value when it is called
            ("import a\ndef f():\n    global x\n    x = 1\nf()\ny = 2", "x = 3",
             "import a\ndef f():\n    global x\n    x = 1\nf()\ny = 2\nx = 3"),
            # it isn't a constant
            ("import a\nx = 1\ny = 2", "b = a.c()", "import a\nx = 1\ny = 2\nb = a.c()"),
            ("import a\nx = 1\ny = 2", "if a.b:\n    z = 3", "import a\nx = 1\ny = 2\nif a.b:\n    z = 3"),
            ("class A:\n    x = 1\n    y = 2", "@merge\nclass A:\n    z = 3",
             "class A:\n    x = 1\n    y = 2\n    z = 3"),
            ("import a\nR = {}\nR['b'] = 1\ny = 2", "z = sorted(a.b, key=lambda c: R[c])",
             "import a\nR = {}\nR['b'] = 1\ny = 2\nz = sorted(a.b, key=lambda c: R[c])"),
            # there is something around it
            ("import a\nx = 1\ny = 2", "x = 1\nz = 3", "import a\nx = 1\nz = 3\ny = 2"),
            ("import a\nx = 1\ny = 2", "...\nz = 3", "import a\nx = 1\ny = 2\nz = 3"),
            ("import a\nimport b", "z = 3\nimport b", "import a\nz = 3\nimport b"),
            ("import a\ndef f(): ...\ndef g(): ...", "@modify\ndef f(): ...\nz = 3",
             "import a\ndef f(): ...\nz = 3\ndef g(): ..."),
        ],
    )  # fmt: skip
    def test_where_they_go(self, original, patch, result):
        check(original, patch, result)


class TestWhatChangesIt:
    """Code that gives something another value, or changes a part of it, belongs to that."""

    @pytest.mark.parametrize(
        ("original", "patch", "result"),
        [
            # a function that sets it is called
            ("import a\nx = None\ny = 1", "def f():\n    global x\n    x = 2\nf()",
             "import a\nx = None\ny = 1\ndef f():\n    global x\n    x = 2\nf()"),
            ("x = None\ny = 1", "x = None\ndef f():\n    global x\n    x = 2\nf()",
             "x = None\ndef f():\n    global x\n    x = 2\nf()\ny = 1"),
            ("import a\ndef f():\n    global x\n    x = 2\nf()\ny = x", "x = None",
             "import a\ndef f():\n    global x\n    x = 2\nf()\nx = None\ny = x"),
            # old code needs all of a new table
            ("import a\ny = T['b']\nz = 1", "T = {}\nT['b'] = 2\nT.update(c=3)\ndel T['c']",
             "import a\nT = {}\nT['b'] = 2\nT.update(c=3)\ndel T['c']\ny = T['b']\nz = 1"),
            ("import a\ny = f(T)\nz = 1", "T = []\nfor b in a.c():\n    T.append(b)",
             "import a\nT = []\nfor b in a.c():\n    T.append(b)\ny = f(T)\nz = 1"),
            # all of a new chain is above that, too
            ("import a\nx = 1\nclass A: ...\ny = 1", "x = 1\nclass B(A): ...\ndef f(): return B()\nz = f()",
             "import a\nx = 1\ndef f(): return B()\nclass A: ...\nclass B(A): ...\nz = f()\ny = 1"),
        ],
    )  # fmt: skip
    def test_where_it_goes(self, original, patch, result):
        check(original, patch, result)

    def test_the_old_function_in_the_new_one(self):
        original = "import a\ndef load(): return 1\ny = 1"
        for code in "return old()", "return a.b(old)":
            assert refused(original, f"old = load\n@override\ndef load(): {code}") == (
                "patch.py:1: `old` would be the `load` of this patch, and not the one that is there. To keep that one, "
                "give it another name with rename() in a `@modify def load():`"
            )
        patch = "@modify\ndef load():\n    rename('old')\n@add\ndef load(): return old()"
        check(original, patch, "import a\ndef old(): return 1\ndef load(): return old()\ny = 1")


class TestAboveWhatNeedsIt:
    """For something that the file uses, and that it has no value for."""

    @pytest.mark.parametrize(
        ("original", "patch", "result"),
        [
            ("import a\nx = 1\nT = (int, long)", "if a.b:\n    long = int",
             "import a\nx = 1\nif a.b:\n    long = int\nT = (int, long)"),
            ("import a\nx = 1\ndef f(y=LIMIT): ...", "LIMIT = a.b()",
             "import a\nx = 1\nLIMIT = a.b()\ndef f(y=LIMIT): ..."),
            ("import a\nx = 1\nclass B(C):\n    y = D", "D = a.b()\nclass C: ...",
             "import a\nx = 1\nD = a.b()\nclass C: ...\nclass B(C):\n    y = D"),
            ("import a\nx = 1\n@b\ndef f(): ...", "def b(f): ...", "import a\nx = 1\ndef b(f): ...\n@b\ndef f(): ..."),
            # also if the patch has it below something else that is there
            ("import a\nx = (b,)\ny = 1\ndef f(): ...", "@modify\ndef f(): ...\nb = 1",
             "import a\nb = 1\nx = (b,)\ny = 1\ndef f(): ..."),
            # a function needs it when it's called, also through another one
            ("import a\ndef f(): return g()\ndef g(): return LIMIT\nx = 1\ny = f()", "LIMIT = a.b()",
             "import a\ndef f(): return g()\ndef g(): return LIMIT\nx = 1\nLIMIT = a.b()\ny = f()"),
            ("import a\ndef f(b):\n    b.x = LIMIT\n    return b\n@f\ndef g(): ...", "LIMIT = a.b()",
             "import a\ndef f(b):\n    b.x = LIMIT\n    return b\nLIMIT = a.b()\n@f\ndef g(): ..."),
            # the patch makes it use that
            ("def f(): return 1\nx = f()\ndef g(): return 2",
             "@modify\ndef f():\n    replace('1', 'LIMIT')\n@override\ndef g(): return LIMIT\nLIMIT = 3",
             "def f(): return LIMIT\nLIMIT = 3\nx = f()\ndef g(): return LIMIT"),
            ("def f(): return 1\nx = f()\ndef g(): return 2",
             "@modify\ndef f():\n    replace('1', 'max')\n@override\ndef g(): return 3\nmax = 3",
             "def f(): return max\nmax = 3\nx = f()\ndef g(): return 3"),
            # it can do without that, or has its own
            ("import a\ndef f(): return max\nx = f()\ny = 1", "max = a.b()",
             "import a\ndef f(): return max\nx = f()\ny = 1\nmax = a.b()"),
            ("import a\ndef f():\n    LIMIT = 1\n    return LIMIT\nx = f()", "LIMIT = a.b()",
             "import a\ndef f():\n    LIMIT = 1\n    return LIMIT\nx = f()\nLIMIT = a.b()"),
            # it needs something itself that comes later
            ("import a\ndef f(): return LIMIT\nx = f()\nb = a.c()", "LIMIT = b.d",
             "import a\ndef f(): return LIMIT\nx = f()\nb = a.c()\nLIMIT = b.d"),
            # the patch has it below the call
            ("import a\ndef f(): return LIMIT\nx = f()\ny = 1", "x = f()\nLIMIT = 3",
             "import a\ndef f(): return LIMIT\nx = f()\nLIMIT = 3\ny = 1"),
            ("import a\ndef f(): return LIMIT\nx = f()\ny = 1", "...\nLIMIT = 3",
             "import a\ndef f(): return LIMIT\nx = f()\ny = 1\nLIMIT = 3"),
        ],
    )  # fmt: skip
    def test_a_name(self, original, patch, result):
        check(original, patch, result)

    @pytest.mark.parametrize(
        ("code", "calls"),
        [
            ("def f(self): LIMIT", "x = A()\nx.f()"),
            ("def f(self): LIMIT", "A(1).f()"),
            ("@classmethod\ndef f(cls): LIMIT", "A.f()"),
            ("def __init__(self): LIMIT", "x = [A()]"),
            # through another one
            ("def __init__(me): me.f()\ndef f(self): LIMIT", "A()"),
            ("def f(self): LIMIT", "def g(): b.f()\nb = A()\ng()"),
            # from another class
            ("def f(self): LIMIT", "class B(A): ...\nx = B()\nx.f()"),
            ("def __init__(self): LIMIT", "class B(A): ...\nx = B()"),
            ("def f(self): LIMIT", "class B(A):\n    def f(self): super().f()\nB().f()"),
            ("def __init__(self): self.f()\ndef f(self): ...", "class B(A):\n    def f(self): LIMIT\nB()"),
            # by what makes a class
            ("def __init_subclass__(cls): LIMIT", "class B(A): ..."),
            ("def __set_name__(self, b, c): LIMIT", "class B: x = A()"),
            ("def __new__(*b): LIMIT", "class B(metaclass=A): ..."),
        ],
    )
    def test_a_method_that_is_called(self, code, calls):
        *above, last = calls.split("\n")
        original = "\n".join(["import a", in_function(code, "class A:"), *above])
        check(f"{original}\n{last}", "LIMIT = a.b()", f"{original}\nLIMIT = a.b()\n{last}")

    @pytest.mark.parametrize(
        ("code", "calls"),
        [
            ("def f(self): LIMIT", "x = A()\nx.g()"),
            ("def f(self): LIMIT", "class B(A):\n    def f(self): ...\nB().f()"),
            ("def __init__(self): self.f()\ndef f(self): ...", "class B(A):\n    def f(self): LIMIT\nA()"),
            ("def __init__(self, LIMIT): LIMIT", "A(1)"),
            ("def f(self): LIMIT", "x = A()\ndef g(x): x.f()\ng(1)"),
        ],
    )
    def test_a_method_that_is_not_called(self, code, calls):
        original = f"import a\n{in_function(code, 'class A:')}\n{calls}"
        check(original, "LIMIT = a.b()", f"{original}\nLIMIT = a.b()")

    def test_an_enum_makes_its_items(self):
        original = "from enum import Enum\nx = 1\nclass A(Enum):\n    B = 1\n    def __init__(self, b): LIMIT"
        check(original, "LIMIT = f()", original.replace("class A", "LIMIT = f()\nclass A"))

    @pytest.mark.parametrize(
        ("original", "patch", "result"),
        [
            ("import a\ndef f(x): ...\ndef g(x): ...",
             "T = a.b()\n@modify\ndef g(x: T): ...\n@modify\ndef f(x: T): ...",
             "import a\nT = a.b()\ndef f(x: T): ...\ndef g(x: T): ..."),
            ("import a\ndef f(x): ...", "@modify\ndef f(x: B): ...\nclass B: ...",
             "import a\nclass B: ...\ndef f(x: B): ..."),
            ("import a\nclass B:\n    x: int", "@merge\nclass B:\n    y: list[C]\n@a.b\nclass C:\n    z: int",
             "import a\n@a.b\nclass C:\n    z: int\nclass B:\n    x: int\n    y: list[C]"),
        ],
    )  # fmt: skip
    def test_a_type(self, original, patch, result):
        """It depends on the version of Python if a type needs a value."""
        check(original, patch, result)

    def test_a_stub(self):
        """The order says nothing in a ``.pyi``."""
        original, patch = "class A:\n    x: B\n\ndef f() -> int:\n    ...\n", "class B:\n    y: int\n"
        new = "class B:\n    y: int\n"
        assert patch_source(original, patch, original_name="a.pyi") == f"{original}\n{new}"
        assert patch_source(original, patch, original_name="a.py") == f"{new}\n{original}"

    @pytest.mark.parametrize(
        ("original", "patch", "result"),
        [
            ("import a\nx = 1\ndel x\ny = 2", "z = x", "import a\nx = 1\nz = x\ndel x\ny = 2"),
            ("import a\nx = a.b()\ndel x.c, a\ny = 2", "z = x.c", "import a\nx = a.b()\nz = x.c\ndel x.c, a\ny = 2"),
            ("import a\nx = 1\ndel x\nx = 2\ny = 2", "y = 2\nz = x", "import a\nx = 1\ndel x\nx = 2\ny = 2\nz = x"),
        ],
    )  # fmt: skip
    def test_above_what_takes_it_away(self, original, patch, result):
        check(original, patch, result)

    @pytest.mark.parametrize(
        ("original", "patch", "message"),
        [
            ("import a\nb = (int, long)", "b = ...\nlong = int",
             "2: `b = (int, long)` in line 2 needs `long = int`, so that can't be below it. Write it above that line"),
            ("from a import long\nb = (int, long)", "remove('from a import long')\nb = ...\nlong = int",
             "3: `b = (int, long)` in line 2 needs `long = int`, so that can't be below it. Write it above that line"),
            ("a = (b, 1)\nc = 1\nd()", "b = c + 1",
             "1: `b = c + 1` can't be above `a = (b, 1)` in line 1, because it has to be below `c = 1` in line 2"),
        ],
    )  # fmt: skip
    def test_when_it_is_not_possible(self, original, patch, message):
        assert f"patch.py:{message}" in refused(original, patch)

    def test_a_name_that_an_exec_can_set(self):
        """Like in a `setup.py`."""
        original = "import a\nexec(open('version.py').read())\nx = 1\nsetup(__version__)"
        check(original, "__version__ = '2'", original.replace("x =", "__version__ = '2'\nx ="))
        check(original, "import a\nNAME = __version__", original.replace("x =", "NAME = __version__\nx ="))
        check(original, "x = 1\n__version__ = '2'", original.replace("x = 1", "x = 1\n__version__ = '2'"))

    def test_a_name_that_an_import_can_set(self):
        original = "import a\nfrom b import *\nx = (sep, 1)\ny = 2"
        check(original, "sep = 3", original.replace("x =", "sep = 3\nx ="))
        check(original, "y = 2\nsep = 3", f"{original}\nsep = 3")
        message = "patch.py:1: `sep` is used in line 3, so it isn't clear where this goes. Write the line right above"
        assert message in refused(original.replace("from b import *", "globals().update(a.b)"), "sep = a.c()")
        for new in "sep = a.c()", "def sep(): ...":
            assert f"{message} or below it in the patch too" in refused(original, new)
        assert message in refused(f"{original}\nfrom c import *", "sep = 3")
        # only a function uses it, or nothing does
        original = "import a\ndef f(): return sep\nfrom b import *\nx = 1"
        check(original, "@modify\ndef f(): ...\nsep = 3", original.replace("x =", "sep = 3\nx ="))
        check(original, "@modify\ndef f(): ...\nend = 3", original.replace("from", "end = 3\nfrom"))
        # the patch has it above the import, so that is where the value is from if it has one
        check(original, "sep = 3\nfrom b import *", original.replace("from", "sep = 3\nfrom"))
        check(original, "import a\nsep = 3\nfrom b import *", original.replace("def", "sep = 3\ndef"))

    @pytest.mark.parametrize("read", ["[b for b in globals() if b]", "sorted(globals())", "{**globals()}"])
    def test_a_globals_that_is_only_read(self, read):
        """It gives nothing a value."""
        original = f"import a\n__all__ = {read}\nx = (sep, 1)\ny = 2"
        check(original, "sep = a.c()", original.replace("x =", "sep = a.c()\nx ="))

    def test_the_methods_of_something_else(self):
        """What new code calls says nothing about its place, if that isn't a function of the file."""
        old = "for y in (1, 2):\n    x.append(y.a())"
        new = "for y in (3, 4):\n    x.append(y.a())"
        check(f"x = []\n{old}", f"x = []\n{new}", f"x = []\n{new}\n{old}")


class TestNamesOfAFunction:
    """If any code of a function sets a name, all of the function has its own one."""

    @pytest.mark.parametrize(
        ("original", "patch", "name", "line"),
        [
            ("a = [LIMIT]\nb = 1", "b = ...\nLIMIT = 6", "LIMIT", 4),
            ("a = [LIMIT]\nb = 1", "b = ...\nif a:\n    LIMIT = 6", "LIMIT", 5),
            ("b = a and LIMIT\nif a:\n    b = 1", "if a:\n    LIMIT = 6\n    b = 1", "LIMIT", 4),
            ("a = len(x)\nb = 1", "b = ...\nlen = 5", "len", 4),
            ("a = os.sep\nb = 1", "b = ...\nimport os", "os", 4),
            ("a = LIMIT\nb = 1", "replace('b = 1', 'LIMIT = 1')", "LIMIT", 2),
            ("a = f(x - 1)\nb = 1", "b = ...\nf = 6", "f", 4),
            # it can be without a value below that
            ("return LIMIT", "for LIMIT in x:\n    a()\n...", "LIMIT", 3),
            ("return LIMIT", "try:\n    from a import LIMIT\nexcept ImportError:\n    pass\n...", "LIMIT", 4),
            ("return LIMIT", "try:\n    a()\nexcept OSError as LIMIT:\n    b()\n...", "LIMIT", 3),
            ("return LIMIT", "while x:\n    LIMIT = 6\n    break\n...", "LIMIT", 4),
            # through a function that is used above it
            ("def g(): return LIMIT\na = g()\nb = 1", "b = ...\nLIMIT = 6", "LIMIT", 4),
            ("a = sorted(x, key=lambda b: b[KEY])\nb = 1", "b = ...\nKEY = 6", "KEY", 4),
            ("g = lambda: LIMIT\na = g()\nb = 1", "b = ...\nLIMIT = 6", "LIMIT", 4),
        ],
    )
    def test_one_from_outside(self, original, patch, name, line):
        original, patch = in_function(original, "def f(x):"), "@modify\n" + in_function(patch, "def f(x):")
        assert refused(original, patch) == (
            f"patch.py:{line}: with this patch, `{name}` is a name of `f` itself, and line 2 uses it where it can be "
            f"without a value. Write it above that, use another name, or add `global {name}`"
        )

    @pytest.mark.parametrize(
        ("original", "patch", "result"),
        [
            ("a = 1\nreturn LIMIT", "a = ...\nLIMIT = 6", "a = 1\nLIMIT = 6\nreturn LIMIT"),
            ("a = 1\nreturn LIMIT", "if x:\n    LIMIT = 6\nelse:\n    LIMIT = 7\na = 1",
             "if x:\n    LIMIT = 6\nelse:\n    LIMIT = 7\na = 1\nreturn LIMIT"),
            ("a = LIMIT\nb = 1", "global LIMIT\nb = ...\nLIMIT = 6", "global LIMIT\na = LIMIT\nb = 1\nLIMIT = 6"),
            ("a = LIMIT\nb = 1", "b = ...\nc = [LIMIT for LIMIT in x]", "a = LIMIT\nb = 1\nc = [LIMIT for LIMIT in x]"),
            ("def g(): return LIMIT\nb = 1\nreturn g()", "b = ...\nLIMIT = 6",
             "def g(): return LIMIT\nb = 1\nLIMIT = 6\nreturn g()"),
            # it was its own before
            ("if x:\n    a = 1\nb = a\nc = 1", "c = ...\na = 2", "if x:\n    a = 1\nb = a\nc = 1\na = 2"),
            # it has a value whichever way the code goes
            ("return LIMIT", "for LIMIT in (1, 2):\n    a()\n...", "for LIMIT in (1, 2):\n    a()\nreturn LIMIT"),
            ("return LIMIT", "for LIMIT in x:\n    break\nelse:\n    return 1\n...",
             "for LIMIT in x:\n    break\nelse:\n    return 1\nreturn LIMIT"),
            ("return LIMIT", "while True:\n    try:\n        LIMIT = 6\n        break\n    except a:\n        b()\n...",
             "while True:\n    try:\n        LIMIT = 6\n        break\n    except a:\n        b()\nreturn LIMIT"),
            ("return LIMIT", "try:\n    from a import LIMIT\nexcept ImportError:\n    from b import LIMIT\n...",
             "try:\n    from a import LIMIT\nexcept ImportError:\n    from b import LIMIT\nreturn LIMIT"),
            # the function in it has the one of the file
            ("def g():\n    global LIMIT\n    return LIMIT\na = g()\nb = 1", "b = ...\nLIMIT = 6",
             "def g():\n    global LIMIT\n    return LIMIT\na = g()\nb = 1\nLIMIT = 6"),
        ],
    )  # fmt: skip
    def test_what_is_fine(self, original, patch, result):
        original, patch, result = (in_function(code, "def f(x):") for code in (original, patch, result))
        check(original, f"@modify\n{patch}", result)

    def test_one_from_the_function_around_it(self):
        original = "def f(x):\n    a = 1\n    def g():\n        b = a\n    return g"
        patch = "@modify\ndef f(x):\n    @modify\n    def g():\n        b = ...\n        a = 2"
        message = refused(original, patch)
        assert "patch.py:6: with this patch, `a` is a name of `g` itself, and line 4 uses it" in message
        assert message.endswith("use another name, or add `nonlocal a`")
        result = original.replace("b = a", "nonlocal a\n        b = a\n        a = 2")
        check(original, patch.replace("b = ...", "nonlocal a\n        b = ..."), result)

    def test_a_method_can_have_the_name_of_what_it_calls(self):
        original = "from copy import copy\nclass A:\n    def copy(self):\n        return copy(self)"
        patch = "@merge\nclass A:\n    @modify\n    def copy(self):\n        for copy in self.a: copy.b()\n"
        message = refused(original, f"{patch}        ...")
        assert "with this patch, `copy` is a name of `copy` itself, and line 4 uses it" in message

    def test_a_removed_global(self):
        message = refused("a = 1\ndef f():\n    global a\n    a += 1", "@modify\ndef f():\n    remove('global a')")
        assert "with this patch, `a` is a name of `f` itself, and line 4 uses it" in message

    def test_a_new_header(self):
        original = "def f(x):\n    a = LIMIT\n    return a"
        check(original, "@modify\ndef f(x, LIMIT=1): ...", original.replace("x)", "x, LIMIT=1)"))
        check(original, "@modify\ndef f(x):\n    rename('LIMIT')", original.replace("f(x)", "LIMIT(x)"))
        said = refused(original, "@modify\nasync def f(x):\n    a = ...\n    LIMIT = 1")
        assert "patch.py:4: with this patch, `LIMIT` is a name of `f` itself, and line 2 uses it" in said


class TestNamesFromMoreThanOneModule:
    """The patch says which one counts by its order, like Python."""

    @pytest.mark.parametrize(
        ("original", "patch", "result"),
        [
            ("from b import x, y\nx()", "from c import x", "from b import x, y\nfrom c import x\nx()"),
            ("from b import x, y", "from b import x\nfrom c import x", "from b import x, y\nfrom c import x"),
            ("from b import x, y", "from c import x\nfrom b import x", "from c import x\nfrom b import x, y"),
            ("from b import x", "from c import x, y\nfrom b import x, y", "from c import x, y\nfrom b import x, y"),
            ("from b import y", "from c import x\nfrom b import x",
             "from b import y\nfrom c import x\nfrom b import x"),
            ("from b import y", "from c import z\nfrom b import x", "from b import y, x\nfrom c import z"),
            ("a = 1\ndef x(): ...", "from c import x\n@override\ndef x(): return 1",
             "from c import x\na = 1\ndef x(): return 1"),
            ("a = 1\ndef x(): ...", "@modify\ndef x(): ...\nfrom c import x",
             "a = 1\ndef x(): ...\nfrom c import x"),
        ],
    )  # fmt: skip
    def test_the_last_one_counts(self, original, patch, result):
        check(original, patch, result)

    def test_an_import_that_the_patch_removes(self):
        message = refused("import a\nb()", "import a\nremove('import a')")
        assert "patch.py:2: the patch has `import a` in line 1 too, and that is the code of the file" in message
        check("import a\nb()", "remove('import a')\nimport a.c as a", "import a.c as a\nb()")


class TestInVain:
    """What is set again before anything can use it."""

    def test_a_changed_value(self):
        original = "x = None\nif a: x = 1\nelse: x = 2\nb(x)"
        said = "patch.py:1: `x` is set again by `if a:` in line 2, before anything uses it. Change it there too"
        assert refused(original, "x = 3") == said
        assert refused(original.replace("x =", "x: int =", 1), "x = 3") == said
        for old, new in ("else", "elif c"), ("if a", "if a(x)"), ("if a", "c = x\nif a"):
            check(original.replace(old, new), "x = 3", original.replace(old, new).replace("None", "3"))
        check(original, "x: int", original.replace("x =", "x: int =", 1))  # it's no other value

    @pytest.mark.parametrize("code", ["from b import x", "import b as x", "def x(): ...", "class x: ...", "x = 5"])
    @pytest.mark.parametrize("old", ["def x(): return 1", "class x: b = 1", "x = 1", "from c import x", "import x"])
    def test_new_code(self, code, old):
        original = f"a = 1\ndef c(): ...\n{old}\ndef d(): return 2"
        header = old if ":" not in old else old.split(":")[0] + ":"
        new = f"if b:\n    {code}"
        said = f"patch.py:2: `x` is set again by `{header}` in line 3, before anything uses it. "
        assert refused(original, f"{new}\na = 1") == f"{said}Use insert_after() to have this below that"
        check(original, f"insert_after({old!r}, {new!r})", original.replace(old, f"{old}\n{new}"))
        check(original, f"insert_before('a = 1', {new!r})", f"{new}\n{original}")

    def test_new_code_in_a_block(self):
        original = "if a:\n    b()\ndef c(): ..."
        said = "`c` is set again by `def c():` in line 3, before anything uses it"
        for patch, line in [
            ("if a:\n    def c(): return 1", 2),
            ("if a: ...\nelif d:\n    c = 1", 3),
            ("if a: ...\nelse:\n    if d:\n        c = 1\n    else:\n        c = 2", 4),
        ]:
            assert f"patch.py:{line}: {said}" in refused(original, patch)
        original = "try:\n    b()\nexcept d: ...\nc = 1"
        assert "patch.py:4: `c` is set again by `c = 1` in line 4" in refused(
            original, "try: ...\nexcept e:\n    f()\n    c = 2"
        )

    def test_in_a_function(self):
        """A call can't use what only the function knows."""
        original = "def f(self):\n    CALL\n    if self.b: x = 1\n    else: x = 2\n    return x"
        patch = "@modify\ndef f():\n    x = 3\n    CALL"
        message = refused(original.replace("CALL", "a()"), patch.replace("CALL", "a()"))
        assert "patch.py:3: `x` is set again by `if self.b:` in line 3, before anything uses it" in message
        for code in "a(x)", "a(lambda: x)", "a(locals())":
            there = original.replace("CALL", code).replace("(self)", "(self, x)")
            check(there, patch.replace("CALL", code), there.replace(code, f"x = 3\n    {code}"))
        message = refused(original.replace("CALL", "a(lambda: x)"), patch.replace("CALL", "a(lambda: x)"))
        assert "`x` is set again by" in message  # that had no value there before, so nothing needs one
        for old, new in ("else", "elif c"), ("else: x", "else: y"), ("def f(self):", "def f(self):\n    global x"):
            there = original.replace("CALL", "a()").replace(old, new)
            check(there, patch.replace("CALL", "a()"), there.replace("a()", "x = 3\n    a()"))

    def test_an_attribute(self):
        """Any call can use that."""
        original = "def f(self):\n    self.a = 1\n    self.b = 2\n    self.x = 3"
        patch = "@modify\ndef f():\n    if c:\n        self.x = 4\n    self.a = 1"
        assert "patch.py:4: `self.x` is set again by `self.x = 3` in line 4" in refused(original, patch)
        result = original.replace("    self.a", "    if c:\n        self.x = 4\n    self.a")
        for code in "self.b()", "d = self", "d = self.x", "d = self.x.b", "if d: return", "import d", "yield":
            check(original.replace("self.b = 2", code), patch, result.replace("self.b = 2", code))
        original, result = (code.replace("self.x", "self.x[0]") for code in (original, result))
        check(original, patch.replace("self.x", "self.x[0]"), result)

    def test_a_loop(self):
        original = "def f():\n    for a in b:\n        c()\n        d(x)\n    x = 1"
        patch = "@modify\ndef f():\n    for a in b:\n        if e:\n            x = 2\n        c()"
        with_it = "    for a in b:\n        if e:\n            x = 2\n        c()"
        for code in "d(x)", "if d: break", "if d: continue":
            there = original.replace("d(x)", code)
            if code != "d(x)":
                there = there.replace("    x = 1", "        x = 0\n    d(x)")
            check(there, patch, there.replace("    for a in b:\n        c()", with_it))
        message = refused(original.replace("d(x)", "d()"), patch)
        assert "patch.py:5: `x` is set again by `x = 1` in line 5" in message

    def test_a_try(self):
        """Its `except` can come after any of the code in it."""
        original = "def f():\n    try:\n        a()\n    except E:\n        b(x)\n    x = 1"
        patch = "@modify\ndef f():\n    try:\n        x = 2\n        a()\n    except E: ..."
        check(original, patch, original.replace("a()", "x = 2\n        a()"))
        assert "patch.py:4: `x` is set again by `x = 1` in line 6" in refused(original.replace("b(x)", "b()"), patch)

    def test_more_than_one_name(self):
        original = "def f(y):\n    a = 1\n    x = 3\n    y = 4"
        patch = "@modify\ndef f():\n    if b:\n        x, y = 1, 2\n    a = 1"
        assert "patch.py:4: `x, y` is set again by `y = 4` in line 4" in refused(original, patch)
        result = "def f(y):\n    if b:\n        x, y = 1, 2\n    a = 1\n    x = 3\n    "
        check(original.replace("y = 4", "return y"), patch, f"{result}return y")
        patch = "@modify\ndef f():\n    if b:\n        from c import x, y\n    a = 1"
        said = "patch.py:4: `x` is set again by `x = 3` in line 3"
        assert said in refused(original.replace("y = 4", "return y"), patch)

    @pytest.mark.parametrize(
        ("original", "patch", "result"),
        [
            # the patch has both like that
            ("a = 1\nx = 2", "if b: x = 1\na = 1\nx = 2", "if b: x = 1\na = 1\nx = 2"),
            ("x = 1\nif a: x = 2\nelse: x = 3", "x = 4\nif a: ...", "x = 4\nif a: x = 2\nelse: x = 3"),
            ("a = 1\ndef x(): ...", "if b: x = 1\na = 1\n@override\ndef x(): return 1",
             "if b: x = 1\na = 1\ndef x(): return 1"),
            ("a = 1", "if b: x = 1\na = 1\ninsert_after('a = 1', 'x = 2')", "if b: x = 1\na = 1\nx = 2"),
            ("a = 1\nfrom b import x\nc = 1", "from d import x\nfrom d import x as y, z as x",
             "from d import x\na = 1\nfrom b import x\nfrom d import x as y, z as x\nc = 1"),
            # the same import
            ("a = 1\nimport b.c", "if d: import b\na = 1", "if d: import b\na = 1\nimport b.c"),
            ("a = 1\ntry: import b\nexcept E: b = None", "if d: import b\na = 1",
             "if d: import b\na = 1\ntry: import b\nexcept E: b = None"),
            # what it does isn't just that
            ("a = 1\nx = 2", "if b: x = c()\na = 1", "if b: x = c()\na = 1\nx = 2"),
            ("a = 1\ndef x(): ...", "if b:\n    @overload\n    def x(y): ...\na = 1",
             "if b:\n    @overload\n    def x(y): ...\na = 1\ndef x(): ..."),
            ("a = 1\n_ = 2", "if b: _ = 1\na = 1", "if b: _ = 1\na = 1\n_ = 2"),
            # something can use it
            ("x = 0\ndef c(): return x\na = 1\nb()\nx = 1", "if d: x = 2\na = 1",
             "x = 0\ndef c(): return x\nif d: x = 2\na = 1\nb()\nx = 1"),
            ("def c(): ...\na = 1\nc()\nx = 1", "@override\ndef c(): return x\nif d: x = 2\na = 1",
             "def c(): return x\nif d: x = 2\na = 1\nc()\nx = 1"),
            ("def c(): return open\na = 1\nc()\nopen = 1", "if d: open = 2\na = 1",
             "def c(): return open\nif d: open = 2\na = 1\nc()\nopen = 1"),
            ("x = 0\na = 1\nfrom . import b\nx = 1", "if d: x = 2\na = 1",
             "x = 0\nif d: x = 2\na = 1\nfrom . import b\nx = 1"),
            ("from b import *\na = 1\nimport c\nx = 1", "if d: x = 2\na = 1",
             "from b import *\nif d: x = 2\na = 1\nimport c\nx = 1"),
            # it isn't always set again
            ("def f():\n    a = 1\n    with suppress(E):\n        x = b()\n    return x",
             "@modify\ndef f():\n    x = None\n    a = 1",
             "def f():\n    x = None\n    a = 1\n    with suppress(E):\n        x = b()\n    return x"),
        ],
    )  # fmt: skip
    def test_what_is_fine(self, original, patch, result):
        check(original, patch, result)

    def test_a_name_without_a_value(self):
        """What the file has below that worked without it, so it doesn't need it."""
        original = "import a\ndef b(): return x\nc = b\nimport d\nc()\ndef x(): ..."
        message = refused(original, "import a\nif a.b:\n    from e import x\nc = ...")
        assert "patch.py:3: `x` is set again by `def x():` in line 6, before anything uses it" in message

    def test_in_another_order(self):
        """A function is found by its name, so the patch can have it above."""
        original = "a = 1\ndef x(): ..."
        patch = "@override\ndef x(): return 1\nif b:\n    x = 1\na = 1"
        assert "patch.py:4: `x` is set again by `def x():` in line 2" in refused(original, patch)


class TestImports:
    @pytest.mark.parametrize(
        ("original", "patch", "result"),
        [
            # the same package is imported further down
            ("X = 1\nfrom a.b import c", "import a\nX = a.d", "import a\nX = a.d\nfrom a.b import c"),
            ("class A: ...\nfrom b import c", "from b import d\n@merge\nclass A(d): ...",
             "from b import d\nclass A(d): ...\nfrom b import c"),
            ("from a.b import c", "from a.d import e\ne.set(1)\nfrom a.b import c",
             "from a.d import e\ne.set(1)\nfrom a.b import c"),
            ("import a\na.path.insert(0, 'x')\nfrom b import c", "import a\nX = a.b\nfrom b import d",
             "import a\nX = a.b\na.path.insert(0, 'x')\nfrom b import c, d"),
            # there are no imports above the code that needs it
            ("__version__ = '1'\nimport a", "import b\n__version__ = b.c", "import b\n__version__ = b.c\nimport a"),
            # a new `import *` can have the names that new code uses
            ("import a\nimport b\nclass C: ...\nx = 1", "import a\nfrom d import *\nclass E(F): ...",
             "import a\nfrom d import *\nclass E(F): ...\nimport b\nclass C: ...\nx = 1"),
            # a `try` that only looks if there is a name
            ("import a\nx = 1\ntry:\n    long\nexcept NameError:\n    long = int\ny = 1", "x = 1\nz = (long, 1)",
             "import a\nx = 1\ntry:\n    long\nexcept NameError:\n    long = int\nz = (long, 1)\ny = 1"),
            # another name for the same thing is no value for it
            ("x = None\nif a:\n    from b import c as d", "from e import c\nx = c(1)",
             "from e import c\nx = c(1)\nif a:\n    from b import c as d"),
        ],
    )  # fmt: skip
    def test_above_what_needs_it(self, original, patch, result):
        check(original, patch, result)


class TestWhatIsGone:
    """Old code can still need it."""

    @pytest.mark.parametrize(
        ("original", "patch", "message"),
        [
            ("import a\nx = a.b", "remove('import a')",
             "1: `x = a.b` in line 2 needs `a`, and nothing above it sets that any more"),
            ("from a import b, c\nx = [b]", "remove('from a import b')",
             "1: `x = [b]` in line 2 needs `b`, and nothing above it sets that any more"),
            ("def f():\n    import a\n    return a.b", "@modify\ndef f():\n    remove('import a')",
             "2: line 3 uses `a`, but with this patch nothing in `f` sets that any more"),
            ("def f(a, b=1):\n    return a + b", "@modify\ndef f(a): ...",
             "2: line 2 uses `b`, but with this patch `f` has no such parameter. Write the new header, all of it"),
            ("class A:\n    def f(self, a):\n        return self.b", "@merge\nclass A:\n    @modify\n    def f(a): ...",
             "4: line 3 uses `self`, but with this patch `f` has no such parameter"),
        ],
    )  # fmt: skip
    def test_refused(self, original, patch, message):
        assert f"patch.py:{message}" in refused(original, patch)

    @pytest.mark.parametrize(
        ("original", "patch", "result"),
        [
            # it's from somewhere else now, or that can be
            ("import a\nx = a.b", "remove('import a')\nfrom c import a", "from c import a\nx = a.b"),
            ("import a\nfrom c import *\nx = a.b", "remove('import a')", "from c import *\nx = a.b"),
            ("def f():\n    import a\n    return a.b", "import a\n@modify\ndef f():\n    remove('import a')",
             "import a\ndef f():\n    return a.b"),
            ("def f():\n    from a import id\n    return id(1)", "@modify\ndef f():\n    remove('from a import id')",
             "def f():\n    return id(1)"),
            ("def f(self, a):\n    return a.b", "@modify\ndef f(self):\n    a = self.a\n    ...",
             "def f(self):\n    a = self.a\n    return a.b"),
            # it isn't always needed
            ("import a\nif b:\n    x = a.b", "remove('import a')", "if b:\n    x = a.b"),
            ("import a\ndef f(): return a.b", "remove('import a')", "def f(): return a.b"),
            # nothing uses it, or only what the patch replaces
            ("def f(a, b=1):\n    return a", "@modify\ndef f(a): ...", "def f(a):\n    return a"),
            ("def f(a, b=1):\n    c(b)\n    return a", "@modify\ndef f(a):\n    replace('b', '1')",
             "def f(a):\n    c(1)\n    return a"),
        ],
    )  # fmt: skip
    def test_what_is_fine(self, original, patch, result):
        check(original, patch, result)


def test_the_places_of_everything():
    """New code of all kinds in one patch."""
    original = """
        import os

        LEVEL = 1

        def start():
            return LEVEL

        class App(Base):
            def build(self):
                root = Root()
                root.add(1)
                return root

        if __name__ == "__main__":
            App().run()
    """
    patch = """
        from .ios import IOS
        LEVEL = 2
        DEBUG = LEVEL > 1

        def helper(): ...

        @merge
        class App(Mixin, ...):
            color = "red"

            @modify
            def build():
                root.color = self.color
                root.add(2)
                if IOS:
                    root.pad = helper()

        class Mixin: ...
    """
    result = """
        import os
        from .ios import IOS

        LEVEL = 2
        DEBUG = LEVEL > 1

        def helper(): ...

        def start():
            return LEVEL

        class Mixin: ...

        class App(Mixin, Base):
            color = "red"

            def build(self):
                root = Root()
                root.color = self.color
                root.add(2)
                if IOS:
                    root.pad = helper()
                root.add(1)
                return root

        if __name__ == "__main__":
            App().run()
    """
    assert patched(original, patch) == patched(text(result), "")
