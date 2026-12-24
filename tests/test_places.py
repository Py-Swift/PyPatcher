"""Where the new code of a patch goes."""

import pytest

from helpers import check, patched, refused, text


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
        original = "def f():\n    a = 1\n    x = 3\n    y = 4"
        patch = "@modify\ndef f():\n    if b:\n        x, y = 1, 2\n    a = 1"
        assert "patch.py:4: `x, y` is set again by `y = 4` in line 4" in refused(original, patch)
        result = "def f():\n    if b:\n        x, y = 1, 2\n    a = 1\n    x = 3\n    "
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
            # another name for the same thing is no value for it
            ("x = None\nif a:\n    from b import c as d", "from e import c\nx = c(1)",
             "from e import c\nx = c(1)\nif a:\n    from b import c as d"),
        ],
    )  # fmt: skip
    def test_above_what_needs_it(self, original, patch, result):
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
