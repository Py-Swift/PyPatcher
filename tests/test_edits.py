"""Edits like ``replace("a", "b")``, which name code by what it says or by its line."""

import pytest

from helpers import check, patched, refused


class TestReplace:
    @pytest.mark.parametrize(
        ("original", "old", "new", "result"),
        [
            pytest.param("x = a == 'b'", 'a == "b"', "c", "x = c", id="expression"),
            pytest.param("x = (a or b) and c", "a or b", "d", "x = d and c", id="precedence"),
            pytest.param("x = a * b", "a", "c + d", "x = (c + d) * b", id="brackets"),
            pytest.param("x = a or b or c", "b or c", "d", "x = a or d", id="part of a chain"),
            pytest.param("x = 1\ny = 2", "x = 1", "x = 2\nz = 3", "x = 2\nz = 3\ny = 2", id="statement"),
            pytest.param("a()\nb()\nc()", "a()\nb()", "d()", "d()\nc()", id="statements"),
            pytest.param("f(a, b=1)", "b=1", "b=2, c=3", "f(a, b=2, c=3)", id="keyword argument"),
            pytest.param("f(a, b, c)", "a, b", "d", "f(d, c)", id="arguments"),
            pytest.param("x = [1, 2, 3]", "2, 3", "4", "x = [1, 4]", id="items"),
            pytest.param("x = {'a': 1, 'b': 2}", "'a': 1", "'a': 3, 'c': 4",
                         "x = {'a': 3, 'c': 4, 'b': 2}", id="entry"),
            pytest.param("if a:\n    x()\nelse:\n    y()", "if a:", "if b:",
                         "if b:\n    x()\nelse:\n    y()", id="header"),
            pytest.param("for a in b:\n    x()", "for a in b:", "if c:", "if c:\n    x()", id="another header"),
            pytest.param("def f(a): x()", "def f(a):", "def g(b):", "def g(b): x()", id="def"),
            pytest.param("@a\ndef f(): ...", "@a", "@b\n@c", "@b\n@c\ndef f(): ...", id="decorator"),
            pytest.param("try: a()\nexcept A: b()", "except A:", "except B as b:",
                         "try: a()\nexcept B as b: b()", id="except"),
            pytest.param("if a: x()\nelif b: y()\nelse: z()", "elif b:", "elif c:",
                         "if a: x()\nelif c: y()\nelse: z()", id="elif header"),
            pytest.param("if a: x()\nelif b: y()\nelse: z()", "elif b: y()", "elif c: w()\nelif d: v()",
                         "if a: x()\nelif c: w()\nelif d: v()\nelse: z()", id="elif"),
            pytest.param("match a:\n    case 1: x()\n    case 2: y()", "case 1: x()", "case 3: z()",
                         "match a:\n    case 3: z()\n    case 2: y()", id="case"),
            pytest.param("import a, b, c", "import b", "import d", "import a, c\nimport d", id="one of the imports"),
            pytest.param("from a import b, c", "from a import b", "from d import b",
                         "from a import c\nfrom d import b", id="one of the names"),
            pytest.param("x = lambda: a.b.c", "a.b", "d", "x = lambda: d.c", id="attribute"),
            pytest.param("x = f'{a!r:>{b}}'", "a", "c", "x = f'{c!r:>{b}}'", id="f-string"),
            pytest.param("def f(a, b=1): ...", "1", "2", "def f(a, b=2): ...", id="default"),
            pytest.param("x = (a and b) and c", "a and b", "d", "x = d and c", id="and in an and"),
            pytest.param("f((a, b))", "a, b", "c, d", "f((c, d))", id="in the brackets"),
            pytest.param("f((a, b))", "(a, b)", "c, d", "f(c, d)", id="with the brackets"),
            pytest.param("if a and b: f(a, b)", "a, b", "b, a", "if a and b: f(b, a)", id="not an and"),
            pytest.param("x = y = 0\nf(x, y)", "x, y", "z", "x = y = 0\nf(z)", id="not two targets"),
            pytest.param("x = {'w': w, 'h': h}\nf(w, h)", "w, h", "h, w", "x = {'w': w, 'h': h}\nf(h, w)",
                         id="not two values"),
            pytest.param("[x for x in y if a if b]\nf(a, b)", "a, b", "c", "[x for x in y if a if b]\nf(c)",
                         id="not two conditions"),
            pytest.param("try: a()\nexcept: b()", "except:", "except A:", "try: a()\nexcept A: b()", id="bare except"),
            pytest.param("x = 1 # note:", "x = 1 # note:", "x = 2", "x = 2", id="comment with a colon"),
        ],
    )  # fmt: skip
    def test_what_it_can_be(self, original, old, new, result):
        check(original, f"replace({old!r}, {new!r})", result)

    def test_all_kinds_of_code_count(self):
        original = "for x, y in z:\n    f(x, y)\n"
        assert "`x, y` is in the file 2 times, in lines 1 and 2" in refused(original, "replace('x, y', 'y, x')")
        check(original, "replace('x, y', 'y, x', count=2)", "for y, x in z:\n    f(y, x)")
        original = "a = 1\nf(a=1)\n"
        assert "`a=1` is in the file 2 times" in refused(original, "remove('a=1')")
        check(original, "replace('a=1', 'a=2', count=None)", "a = 2\nf(a=2)")
        check(original, "insert_after('a=1', 'x()')", "a = 1\nx()\nf(a=1)")  # it can't go after the argument
        check("f(**a)\nx = {**a}", "replace('**a', '**b', count=2)", "f(**b)\nx = {**b}")

    @pytest.mark.parametrize(
        ("original", "old", "new", "result"),
        [
            ("f(a, b, c=1)", "f(...)", "g(...)", "g(a, b, c=1)"),
            ("f(a, b, c=1)", "f(a, ..., c=...)", "g(..., d=...)", "g(b, d=1)"),
            ("x = f(g(1))", "f(...)", "...", "x = g(1)"),
            ("if a:\n    x()\n    y()", "if a: ...", "with b:\n    ...", "with b:\n    x()\n    y()"),
            ("a.b(c).d", "...(c)", "e(...)", "e(a.b).d"),
            ("f(1, f(2))", "f(...)", "g(...)", "g(1, g(2))"),
            ("x = y = 1", "x = y = ...", "z = ...", "z = 1"),
            ("x = load(a)", "load(...)", "f(...) if b else load(...)", "x = f(a) if b else load(a)"),
            ("x = f(a)", "x = f(...)", "x: Callable[..., int] = f(...)", "x: Callable[..., int] = f(a)"),
            ("x = {'a': 1, 'b': 2}", "{'a': ..., 'b': ...}", "{'a': ..., 'c': 3, 'b': g(...)}",
             "x = {'a': 1, 'c': 3, 'b': g(2)}"),
            ("def f(a=1, b=2): ...", "def f(a=..., b=...):", "def f(a=..., c=3, b=...):", "def f(a=1, c=3, b=2): ..."),
            ("x = f(a, b, c)", "f(..., ..., c)", "g(..., 0, ...)", "x = g(a, 0, b)"),
            ("with a(1):\n    b()", "with a(...): ...", "if c: ...\nelse: d(...)", "if c:\n    b()\nelse:\n    d(1)"),
            ("if a and b and c: x()", "a and ...", "z or ...", "if z or (b and c): x()"),
            ("if a and b and c: x()", "a and ...", "...", "if b and c: x()"),
            ("if a and b and c: x()", "a and ...", "z and ...", "if z and b and c: x()"),
            ("x = a or b", "... or ...", "f(..., ...)", "x = f(a, b)"),
            ("f(g(), g(1, k=2), 3)", "g(...)", "...", "f(1, 3, k=2)"),
            ("class A(B, k=1): ...", "class A(...):", "class C(..., D):", "class C(B, D, k=1): ..."),
            ("if a: x()\nelif b: y()", "if a: ...\nelif b: ...", "if a: ...\nelse: ...", "if a: x()\nelse: y()"),
            ("if a: x()\nelif b: y()\nelse: z()", "if a: ...\nelse: ...", "if c: ...\nelse: ...",
             "if c: x()\nelif b: y()\nelse: z()"),
            ("if a: x()\nelif b: y()", "if a: ...\nelse: ...", "if c:\n    w()\n    ...\nelse:\n    v()\n    ...",
             "if c:\n    w()\n    x()\nelse:\n    v()\n    if b: y()"),
            ("x = cfg.get(key)", "cfg.get(...)", "cfg[...]", "x = cfg[key]"),
            ("x = ('a', 'b')", "x = (...,)", "x = (..., 'c')", "x = ('a', 'b', 'c')"),
            ("x = ('a', 'b')", "x = ...", "x = (..., 'c')", "x = (('a', 'b'), 'c')"),
            ("x = (a + b)", "x = (...)", "x = (..., c)", "x = (a + b, c)"),
            ("isinstance(x, (a, b))", "isinstance(x, (...))", "isinstance(y, (...))", "isinstance(y, (a, b))"),
            ("f(k=1, *a)", "f(..., *a)", "g(..., *a)", "g(*a, k=1)"),
            ("f(k=1, *a)", "f(*a, ...)", "g(*a, ...)", "g(*a, k=1)"),
            ("a()\nb()\nc()\nd()", "a()\n...\nd()", "x()\n...", "x()\nb()\nc()"),
            ("a()\nb()\nc()\nd()", "...\nc()", "...\nx()", "a()\nb()\nx()\nd()"),
            ("a()\nm()\nx()\nm()\nb()", "a()\n...\nm()\n...\nb()", "c()", "c()"),
            ("if a or b or a: x()", "... or a", "... or c", "if a or b or c: x()"),
            # these are just what they say
            ("x: int = 1", "int", "Callable[..., int]", "x: Callable[..., int] = 1"),
            ("x = a[0]", "a[0]", "a[..., 0]", "x = a[..., 0]"),
            ("f(a)", "f(a)", "g(Ellipsis)", "g(Ellipsis)"),
        ],
    )  # fmt: skip
    def test_three_dots(self, original, old, new, result):
        check(original, f"replace({old!r}, {new!r}, count=None)", result)

    @pytest.mark.parametrize(
        ("original", "old", "new", "message"),
        [
            ("x = f(a, b=c)", "f(..., b=...)", "g(b=...)", "the old code has 2 `...` and the new code has 1"),
            ("x = f(a, b)", "f(...)", "...", "only room for one expression where the `...` is"),
            ("x = f()", "f(...)", "...", "only room for one expression where the `...` is"),
            ("x = y and f(a, b)", "f(...)", "...", "only room for one expression where the `...` is"),
            ("x = [f(a=1)]", "f(...)", "...", "what `...` stands for has a `name=value`"),
            ("x = 1", "x = 1", "if a: ...", "nothing in the old code that it can stand for. Write `pass`"),
            ("if f(1): x()\nelse: y()", "if f(...): ...\nelse: ...", "if f(...) or g(...): ...",
             "the old code has 2 `...` for statements and the new code has 1, so it isn't clear what goes where"),
            ("if f(1):\n    g(2)\n    x()", "if f(...):\n    g(...)\n    ...", "if a:\n    g(...)\n    ...\nelse: ...",
             "the old code has 2 `...` for expressions and the new code has 1"),
            ("x = f(a, b)", "f(...)", "cfg[...]", "only room for one expression where the `...` is"),
            ("x = (a, b)", "x = (...)", "x = (..., c)",
             "`(...)` in the old code is all of the tuple in line 1. Write `(...,)` for just what is in it"),
            ("try: x()\nexcept (A, B): y()", "except (...):", "except (..., C):", "all of the tuple in line 2"),
            # what is there more than once can be in more than one place
            ("f(a, None, None)", "f(..., None, ...)", "f(..., 0, ...)",
             "the old code fits line 1 in more than one way. Write more of it in place of a `...`"),
            ("if a:\n    b()\n    x()\n    b()", "if a:\n    ...\n    b()\n    ...", "if a:\n    ...\n    ...",
             "in more than one way"),
            ("a()\nx()\nb()\ny()\nb()", "a()\n...\nb()", "c()", "in more than one way"),
            ("a()\na()\nx()\nb()", "a()\n...\nb()", "c()", "in more than one way"),
            ("a()\nx()\na()\ny()", "a()\n...", "c()", "in more than one way"),
            ("f(a)", "f(a)", "g(...)", "patch.py:1: the new code has a `...`, and nothing in the old code that it can "
             "stand for. Write one in the old code too, or `Ellipsis` if it is meant to be in the file"),
        ],
    )  # fmt: skip
    def test_three_dots_refused(self, original, old, new, message):
        assert message in refused(original, f"replace({old!r}, {new!r})")

    def test_three_dots_in_places_that_come_after_each_other(self):
        original = "a()\nx()\nb()\na()\ny()\nb()\nc()"
        check(original, "replace('a()\\n...\\nb()', 'd()', count=2)", "d()\nd()\nc()")

    def test_three_dots_in_a_long_list(self):
        """This took minutes when every end was tried for every start."""
        numbers = ", ".join(map(str, range(1000)))
        check(f"x = [{numbers}]\nf(a, b, c)", "remove('..., b')", f"x = [{numbers}]\nf(c)")
        code = "\n".join(f"x{at} = {at}" for at in range(1000))
        assert "is not in the file" in refused(code, "remove('...\\ny()')")

    def test_an_inner_place_changes_an_outer_one(self):
        message = refused("g(f(f(1, 2), 3))", "replace('f(..., ...)', '..., ...', count=2)")
        assert "line 1 has another place with the old code in it, and that has changed it. Use one replace()" in message

    def test_brackets_stay(self):
        """That `a and (b and c)` is the same as `a and b and c` is no reason to change it."""
        check("x = a and (b and c)", "replace('a', 'd')", "x = d and (b and c)")
        check("x = a", "replace('a', 'b or (c or d)')", "x = b or (c or d)")
        check("x = a or b", "replace('b', 'c or d')", "x = a or c or d")

    def test_new_code_of_the_patch_stays(self):
        check(
            "a = 1\ndef f(): return old()",
            "a = 2\ndef helper(): return old() + 1\nreplace('old()', 'helper()', count=None)",
            "a = 2\ndef helper(): return old() + 1\ndef f(): return helper()",
        )
        assert "`'b'` is not in the file" in refused("a = 'a'", "a = 'b'\nreplace(\"'b'\", '1')")
        assert "`b` is in no string in the file" in refused("a = 'a'", "a = 'b'\nreplace_text('b', 'c')")
        assert "`a() …` is not in the file" in refused("a()\nc()", "a()\nb()\nreplace('a()\\nb()', 'd()')")
        original = "def f(a):\n    return g(a, None)"
        patch = "@modify\ndef f(a, b=None):\n    replace('None', 'b', count=None)"
        check(original, patch, "def f(a, b=None):\n    return g(a, b)")
        check("class C(A):\n    x = B", "@merge\nclass C(B):\n    replace('B', 'D')", "class C(B):\n    x = D")
        check("def f(a=1): ...", "@modify\ndef f(a=1):\n    replace('1', '2')", "def f(a=2): ...")  # that isn't new

    def test_new_code_of_an_edit_stays(self):
        swap = "replace('left', 'right', count=None)\nreplace('right', 'left', count=None)"
        check("f(left)\ng(right)", swap, "f(right)\ng(left)")
        check("a()\nb()", "replace('a()', 'b()')\nremove('b()')", "b()")
        check("f(a)", "insert_after('f(a)', 'g(a)')\nreplace('a', 'b')", "f(b)\ng(a)")
        check("f(a, 1)", "replace('1', '2')\nreplace('f(a, ...)', 'g(a, ...)')", "g(a, 2)")
        message = refused("a()\nb()", "insert_after('a()', 'c()')\nreplace('c()', 'd()')")
        assert "`c()` is not in the file. It is new in this patch, and an edit is for the code of the file" in message
        message = refused("f(a, 1)", "replace('1', '2')\nreplace('f(a, 2)', 'g(a, 2)')")
        assert "only like that in line 1 with the new code of the patch. Make both changes in one edit" in message

    def test_what_is_put_back_stays_what_it_is(self):
        """Also in a new block, new code is new and the lines have their numbers."""
        original = "if a:\n    x()\n    # note\nold()"
        patch = "if a:\n    x()\n    y(old())\nreplace('if a: ...', 'if b: ...')\n"
        check(original, f"{patch}replace('old()', 'new()')", "if b:\n    x()\n    y(old())\nnew()")
        patch = "replace('if a: ...', 'if b: ...')\n"
        check(original, f"{patch}insert_line(3, 'q()')", "if b:\n    x()\n    q()\nold()")
        check(original, f"{patch}if b:\n    replace_line(1, 'q()')", "if b:\n    q()\nold()")

    def test_what_is_put_back_twice(self):
        twice = "replace('if a: ...', 'if b: ...\\nelse: ...')\n"
        check("if a: x()", f"{twice}replace('x()', 'y()', count=2)", "if b: y()\nelse: y()")
        assert "`x()` is in the file 2 times, in line 1" in refused("if a: x()", f"{twice}replace('x()', 'y()')")
        message = refused("if a:\n    x()", f"{twice}replace_line(2, 'y()')")
        assert "line 2 of the file is there more than once now, an edit above has copied it" in message
        # with insert_before() and insert_after() that is new code
        inserted = "insert_before('if a: ...', 'if b: ...')\n"
        result = "if b:\n    x()\nif a:\n    y()"
        check("if a:\n    x()", f"{inserted}replace('x()', 'y()')", result)
        check("if a:\n    x()", f"{inserted}replace_line(2, 'y()')", result)
        check("if a:\n    with b: ...", inserted, "if b:\n    with b: ...\nif a:\n    with b: ...")

    def test_old_code_under_new_code(self):
        original = "if a:\n    x()\nelif b:\n    y('t')"
        patch = "if c: z()\nelif b: ...\n"
        result = "if a:\n    x()\nelif c:\n    z()\nelif b:\n    w('t')"
        check(original, f"{patch}replace('y', 'w')", result)
        check(original, f"{patch}replace_text('t', 'u')", result.replace("w('t')", "y('u')"))
        check("x = load(a)", "x: T = ...\nreplace('a', 'b')", "x: T = load(b)")
        new = original.replace("if a:\n    x()", "if c:\n    z()\nelif a:\n    v()")
        check(original, "if c: z()\nelif a: ...\nreplace_line(2, 'v()')", new)

    @pytest.mark.parametrize(
        ("old", "new", "result"),
        [
            ("def f(a):", "@x\ndef f(b):", "@x\n@y\ndef f(b): ..."),
            ("@y\ndef f(a):", "@x\ndef f(a):", "@x\ndef f(a): ..."),
            ("@y\ndef f(a):", "def f(a):", "def f(a): ..."),
            ("def f(a):", "class f(a):", "@y\nclass f(a): ..."),
        ],
    )
    def test_the_decorators_of_a_header(self, old, new, result):
        check("@y\ndef f(a): ...", f"replace({old!r}, {new!r})", result)

    def test_headers(self):
        original = "for a in b: x()\nelse: y()"
        check(original, "replace('for a in b:', 'while c:')", "while c: x()\nelse: y()")
        assert "that is another kind of block" in refused(original, "replace('for a in b:', 'if c:')")
        assert "that is another kind of block" in refused("if a: x()", "replace('if a:', 'try:')")
        assert "can only be replaced by another one" in refused("if a: x()", "replace('if a:', 'case 1:')")
        assert "ends with a header that has other code above it" in refused("if a: x()", "remove('y()\\nif a:')")
        assert "`f` has a decorator" in refused("@a\ndef f(): x()", "replace('def f():', 'if b:')")

    @pytest.mark.parametrize(
        ("original", "edit", "result"),
        [
            ("if a: x()\nelif b: y()", "replace('elif b: y()', 'elif b: y()\\nelse: z()')",
             "if a: x()\nelif b: y()\nelse: z()"),
            ("if a: x()\nelif b: y()\nelse: z()", "replace('elif b: ...\\nelse: z()', 'elif c: ...')",
             "if a: x()\nelif c: y()"),
            ("if a: x()\nelif b: y()\nif b: z()", "replace('elif b:', 'elif c:')",
             "if a: x()\nelif c: y()\nif b: z()"),
            ("if a: x()\nelif b: y()\nif b: z()", "replace('if b:', 'if c:')",
             "if a: x()\nelif b: y()\nif c: z()"),
            ("if a: x()\nelif b: y()", "insert_after('elif b: ...', 'elif c: w()\\nelse: z()')",
             "if a: x()\nelif b: y()\nelif c: w()\nelse: z()"),
            ("if a: x()\nelif b: y()\nelif c: z()", "insert_after('elif b: y()\\nelif c: z()', 'elif d: w()')",
             "if a: x()\nelif b: y()\nelif c: z()\nelif d: w()"),
            ("if a: x()\nelse: z()", "insert_after('if a: x()', 'elif b: y()')",
             "if a: x()\nelif b: y()\nelse: z()"),
            ("if a: x()\nelse: z()", "insert_after('if a:', 'elif b: y()')",
             "if a: x()\nelif b: y()\nelse: z()"),
            ("if a: x()\nelif b: y()\nelse: z()", "remove('elif b: ...\\nelse: ...')", "if a: x()"),
            ("if a: x()\nelif b: y()\nelif d: w()", "replace_line(2, 'elif b: y()\\nelif c: z()')",
             "if a: x()\nelif b: y()\nelif c: z()\nelif d: w()"),
            # A line of the file is the same one below another edit.
            ("if a: x()\nelif b: y()", "insert_before('elif b: ...', 'elif c: z()')\nreplace_line(2, 'elif d:')",
             "if a: x()\nelif c: z()\nelif d: y()"),
        ],
    )  # fmt: skip
    def test_branches(self, original, edit, result):
        check(original, edit, result)

    def test_branches_refused(self):
        original = "if a: x()\nelif b: y()\nelse: z()"
        message = refused(original, "insert_after('elif b: ...', 'elif c: w()\\nelse: v()')")
        assert "the new code has an `else`, but in line 3 there is more after it" in message
        message = refused(original, "replace_line(2, 'elif c:\\n    w()\\nelse: ...')")
        assert "the new code has an `else`, but in line 3 there is more after it" in message
        assert "`elif c: w()` can't go next to" in refused("with a: x()", "insert_after('with a:', 'elif c: w()')")
        assert "`w()` can't go next to `elif b:`" in refused(original, "insert_before('elif b:', 'w()')")
        assert "It is an `elif` in line 2" in refused(original, "replace('if b:', 'if c:')")
        assert "It is an `if` in line 1" in refused(original, "replace('elif a:', 'elif c:')")

    def test_except(self):
        original = "try: x()\nexcept A: y()"
        message = "code that starts with `except` can only have more of these"
        assert message in refused(original, "replace('except A: y()', 'except A: y()\\nfinally: z()')")
        assert "an `except*` can't be on its own here" in refused(original, "replace('except A:', 'except* B:')")
        star = "try: x()\nexcept* A: y()"
        check(star, "insert_after('try:', 'z()')", "try:\n    z()\n    x()\nexcept* A: y()")
        check(star, "replace('try: ...\\nexcept* A: ...', 'try: ...\\nexcept* B: ...')", star.replace("A", "B"))

    def test_how_often(self):
        original = "a(1)\nif b:\n    a(1)\n"
        check(original, "replace('1', '2', count=2)", original.replace("1", "2"))
        check(original, "replace(old='1', new='2', count=None)", original.replace("1", "2"))
        message = "patch.py:1: `1` is in the file 2 times, in lines 1 and 3"
        assert f"{message}. Write more" in refused(original, "replace('1', '2')")
        assert f"{message}, and not 3 times" in refused(original, "replace('1', '2', 3)")

    def test_only_where_the_patch_is(self):
        check(
            "def f(): return 1\ndef g(): return 1",
            "@modify\ndef g():\n    replace('1', '2')",
            "def f(): return 1\ndef g(): return 2",
        )
        check(
            "if a:\n    x = 1\nelse:\n    x = 1",
            "if a: ...\nelse:\n    replace('1', '2')",
            "if a:\n    x = 1\nelse:\n    x = 2",
        )

    def test_the_text_of_an_f_string_is_not_a_string(self):
        check("x = f'a{b}'\ny = 'a'", "replace(\"'a'\", 'c')", "x = f'a{b}'\ny = c")

    def test_an_elif_is_not_just_any_if(self):
        assert "`elif b: x()` is not in the file" in refused("if b: x()", "remove('elif b: x()')")

    @pytest.mark.parametrize(
        ("edit", "message"),
        [
            ("replace('b', 'c')", "`b` is not in the file"),
            ("replace('b()', 'c')", "`b()` is not in the file"),
            ("replace('a(', 'c')", "can't read `a(`"),
            ("replace('a)(b', 'c')", "can't read `a)(b`: unmatched ')'"),
            ("replace('a', 'if b: c')", "`if b: c` can't go where `a` is"),
            ("replace('if a:', 'b')", "`b` can't go where `if a:` is. Write the code under it too"),
            ("replace('...', 'b')", "`...` can be anything. Write some of the code around it too"),
            ("replace('f(...)', '... + 1')", "there is only room for one expression where the `...` is"),
            ("replace('a')", "replace(): missing a required argument: 'new'"),
            ("replace('a', b)", "replace() needs plain strings and numbers"),
            ("replace('a', 1)", "replace(): `new` has to be a string, not 1"),
            ("replace('a', 'b', 0)", "replace(): `count` has to be a number or None, not 0"),
            ("replace('1', '')", "there is no new code for `1`. Use remove() to delete it"),
            ("replace('f(1, 2)', 'b=1')", "`b=1` can't go where `f(1, 2)` is"),
            ("replace('# a note:', 'b')", "`# a note:` is not in the file"),
            ("remove('')", "`` is not in the file"),
        ],
    )
    def test_refused(self, edit, message):
        assert message in refused("x = a + f(1, 2)", edit)

    def test_comments_in_the_code(self):
        original = "for x in y:\n    a()"
        check(original, "replace('for x in y:  # noqa: B1', 'for x in z:  # a note:')", original.replace("y", "z"))
        # it doesn't matter where they start
        check("a()\nb()", "replace('''\n    a()\n#   old()\n    b()\n''', 'c()')", "c()")
        check("a()", 'replace("a()", """\n# note\n    b(\'\'\'\n# text\n\'\'\')\n""")', "b('''\n# text\n''')")
        patch = "@modify\ndef f():\n    insert_after('a()', '''\n    x = \"\"\"\n    b\n    \"\"\"\n    ''')"
        check("def f(): a()", patch, "def f():\n    a()\n    x = '\\n    b\\n    '")

    def test_code_that_cannot_be_everywhere(self):
        original = "def f():\n    if a := b():\n        c(a)"
        message = refused(original, "replace('a', '[d, e]', count=None)")
        assert "patch.py: the patched file isn't valid, cannot use assignment expressions with list" in message

    def test_the_order_of_imported_names(self):
        original = "from a import b, c, d"
        check(original, "remove('from a import d, b')", "from a import c")
        check(original, "replace('from a import d, b', 'from e import b')", "from a import c\nfrom e import b")
        check(original, "replace('from a import d, c, b', 'import e')", "import e")


class TestRemove:
    @pytest.mark.parametrize(
        ("original", "old", "result"),
        [
            ("a()\nb()", "a()", "b()"),
            ("if x:\n    a()\ny()", "a()", "if x:\n    pass\ny()"),
            ("x = a and b and c", "b", "x = a and c"),
            ("x = a and b", "b", "x = a"),
            ("f(a, b=1)", "b=1", "f(a)"),
            ("x = {'a': 1, 'b': 2}", "'a': 1", "x = {'b': 2}"),
            ("x = [a, b]", "a", "x = [b]"),
            ("x = {a}", "a", "x = set()"),
            ("class C(A, B): ...", "B", "class C(A): ..."),
            ("@a\n@b\ndef f(): ...", "@a", "@b\ndef f(): ..."),
            ("import a, b", "import a", "import b"),
            ("if a: x()\nelif b: y()\nelse: z()", "elif b: ...", "if a: x()\nelse: z()"),
            ("try: x()\nexcept A: a()\nexcept B: b()", "except A: ...", "try: x()\nexcept B: b()"),
            ("try: x()\nfinally: y()", "y()", "try: x()\nfinally: pass"),
            ("try: x()\nexcept A: y()\nelse: z()", "except A: ...", "try:\n    x()\n    z()\nfinally: pass"),
            ("try: x()\nexcept: y()", "except: ...", "try: x()\nfinally: pass"),
            ("x = (a and b) and c", "a and b", "x = c"),
            ("def f():\n    x = \"\"\"\n    a\n    \"\"\"\n    y()", "x = \"\"\"\n    a\n    \"\"\"",
             "def f(): y()"),
        ],
    )  # fmt: skip
    def test_what_it_can_be(self, original, old, result):
        check(original, f"remove({old!r})", result)

    def test_refused(self):
        assert "`a` is in the file 2 times" in refused("x = a\nf(a)", "remove('a')")
        message = refused("@a\ndef f(): x()", "remove('def f(): ...')")
        assert "The one in line 2 has the decorator `@a`. Write that too" in message
        assert "`a` is part of a bigger expression in line 1. Use replace()" in refused("x = a + 1", "remove('a')")
        assert "`if a:` is just a header. Write the code under it too" in refused("if a: x()", "remove('if a:')")
        assert "Line 1 has other code under that" in refused("if a: x()", "remove('if a: y()')")
        message = "The header of `f` has it. Write the new header, all of it, under a @modify"
        assert message in refused("def f(a, b: int = 1): ...", "remove('b: int')")
        message = refused("def f(a, b: int = 1): ...", "remove('b=2')")
        assert "The header of `f` has `b: int = 1`. Write the new header" in message
        assert "The header of `g` has it" in refused("def f(b=1): ...\ndef g(b=2): ...", "remove('b=2')")
        message = refused("from a import b, c", "remove('b')")
        assert message.endswith("`b` is not in the file. The import in line 1 has it. Write `from a import b`")
        check("from a import b, c", "remove('from a import b')", "from a import c")

    def test_positional_and_named_arguments_at_once(self):
        message = "positional and `name=value` arguments, and one edit can't be about both. Write all of the call"
        assert f"`a, k=1` is not in the file. In line 1 these are {message}" in refused("f(a, k=1)", "remove('a, k=1')")
        assert f"`a(), k=1` has {message}" in refused("f(a(), k=1)", "remove('a(), k=1')")

    def test_the_count_is_only_advice_if_it_works(self):
        message = refused("f()\nx = f()", "remove('f()')")
        assert message.endswith("`f()` is in the file 2 times, in lines 1 and 2. Write more of the code around it")
        assert "count=" not in refused("f()\nx = f()", "insert_after('f()', 'g()')")
        assert "or count=2 for all of them" in refused("f()\nif a: f()", "remove('f()')")

    def test_code_that_the_patch_has_too(self):
        original = "def f(x):\n    a()\n    b = x\n    return b"
        header, code, edit = "@modify\ndef f():\n", "    b = x\n    if b: c()\n", "    remove('b = x')\n"
        message = refused(original, header + code + edit)
        assert message.startswith("patch.py:5: the patch has `b = x` in line 3 too, and that is the code of the file")
        assert message.endswith("To have it as new code there, remove `b = x` above that line")
        check(original, header + edit + code, original.replace("b = x\n", "b = x\n    if b: c()\n"))
        assert "the patch has `b = x` in line 3 too" in refused(original, f"{header}{code}    replace_line(2, '')")
        assert "the patch has `if a:` in line 1 too" in refused("if a: x()", "if a:\n    x()\nremove('if a: ...')")


class TestInsert:
    @pytest.mark.parametrize(
        ("original", "edit", "result"),
        [
            ("a()\nb()", "insert_after('a()', 'x()\\ny()')", "a()\nx()\ny()\nb()"),
            ("a()\nb()", "insert_before('b()', 'x()')", "a()\nx()\nb()"),
            ("if a:\n    b()", "insert_after('if a:', 'x()')", "if a:\n    x()\n    b()"),
            ("def f():\n    'Doc.'\n    b()", "insert_after('def f():', 'x()')",
             "def f():\n    'Doc.'\n    x()\n    b()"),
            ("if a:\n    b()", "insert_before('if a:', 'x()')", "x()\nif a:\n    b()"),
            ("f(a, b=1)", "insert_after('b=1', 'c=2')", "f(a, b=1, c=2)"),
            ("x = a or b", "insert_after('a', 'c')", "x = a or c or b"),
            ("x = {'a': 1}", "insert_before(\"'a': 1\", \"'b': 2\")", "x = {'b': 2, 'a': 1}"),
            ("class C(A): ...", "insert_after('A', 'B')", "class C(A, B): ..."),
            ("try: a()\nexcept A: b()", "insert_after('except A:', 'except B: c()')",
             "try: a()\nexcept A: b()\nexcept B: c()"),
            ("if a: x()\nelse: y()", "insert_after('if a:', 'z()')", "if a:\n    z()\n    x()\nelse: y()"),
            ("if a: x()\nelif b: y()", "insert_after('elif b: ...', 'elif c: z()')",
             "if a: x()\nelif b: y()\nelif c: z()"),
            ("if a: x()\nelif b: y()", "insert_before('elif b: ...', 'elif c: z()')",
             "if a: x()\nelif c: z()\nelif b: y()"),
            ("f(a, b)", "insert_after('b', 'c=1')", "f(a, b, c=1)"),
            ("f(a, b=1)", "insert_before('b=1', 'c')", "f(a, c, b=1)"),
            ("f(a, b=1, *d)", "insert_before('b=1', 'c')", "f(a, c, *d, b=1)"),
            ("class C(A): ...", "insert_after('A', 'metaclass=M')", "class C(A, metaclass=M): ..."),
            ("x = a and b", "insert_after('a and b', 'c')", "x = a and b and c"),
            ("@a\ndef f(): ...", "insert_before('def f():', '@b')", "@a\n@b\ndef f(): ..."),
            ("match a:\n    case 1: x()", "insert_after('match a:', 'case 2: y()')",
             "match a:\n    case 2: y()\n    case 1: x()"),
            ("match a:\n    case 1: x()", "insert_after('case 1:', 'y()')",
             "match a:\n    case 1:\n        y()\n        x()"),
        ],
    )  # fmt: skip
    def test_next_to_code(self, original, edit, result):
        check(original, edit, result)

    @pytest.mark.parametrize(
        ("original", "edit", "message"),
        [
            ("if a: x()", "insert_after('if a:', 'except B: c()')", "`except B: c()` can't go next to `if a:`"),
            ("match a:\n    case 1: x()", "insert_after('match a:', 'y()')", "`y()` can't go next to `match a:`"),
            ("match a:\n    case 1: x()", "insert_before('case 1:', 'y()')", "`y()` can't go next to `case 1:`"),
            ("f(a, b)", "insert_after('a', 'c=1')", "`c=1` can't go next to `a`"),
            ("f(a, b)", "insert_after('b', 'if c: d()')", "`if c: d()` can't go next to `b`"),
            ("x = a and b", "insert_after('a', 'c, d')", "`c, d` can't go next to `a`"),
            ("x = a", "insert_after('a', 'b')", "`a` is part of a bigger expression in line 1. Use replace()"),
            ("x()", "insert_after('x()', '# note')", "there is no code to insert"),
        ],
    )
    def test_refused(self, original, edit, message):
        assert message in refused(original, edit)


class TestText:
    KV = "from kivy.lang import Builder\nBuilder.load_string('''\n<A>:\n    size: 1, 1\n''')\n"

    def test_in_strings(self):
        result = patched(self.KV, "replace_text('size: 1, 1', 'size: 2, 2')")
        assert result == patched(self.KV.replace("1, 1", "2, 2"), "")
        check("x = f'a {a} b'", "replace_text('b', 'c')", "x = f'a {a} c'")
        check("x = f'a {a}'", "replace_text('a ', '')", "x = f'{a}'")
        check("x = 'a' 'a'", "replace_text('a', 'b', count=2)", "x = 'bb'")

    def test_refused(self):
        assert "`from` is in no string in the file" in refused(self.KV, "replace_text('from', 'x')")


class TestRename:
    def test_a_function_and_a_class(self):
        check(
            "def f(): f()\nclass C:\n    def g(self): ...",
            """
            @modify
            def f(): rename('h')
            @merge
            class C:
                rename('D')
                @modify
                def g(self): rename('i')
            """,
            "def h(): f()\nclass D:\n    def i(self): ...",
        )

    def test_what_belongs_to_it(self):
        original = """
            class C:
                @property
                def a(self): ...
                @a.setter
                def a(self, value): ...
            @overload
            def f(a: int): ...
            @overload
            def f(a: str): ...
            def f(a): ...
        """
        patch = "@merge\nclass C:\n    @modify\n    def a(): rename('b')\n@modify\ndef f():\n    rename('g')"
        check(original, patch, original.replace("def a", "def b").replace("@a", "@b").replace("def f", "def g"))

    def test_refused(self):
        assert "it has to be in one" in refused("x = 1", "rename('a')")
        for name in "a b", "class":
            message = refused("def f(): ...", f"@modify\ndef f():\n    rename('{name}')")
            assert f"`{name}` can't be a name" in message
        message = refused("def g(): ...\ndef f(): ...", "@modify\ndef f():\n    rename('g')")
        assert "`g` is there already, in line 1" in message


class TestLines:
    ORIGINAL = """
        def f(a):
            '''Doc.'''
            # a comment
            b = (a +
                 1)
            if b: # line 5
                c = 1

            elif d:
                c = 2
            return c
    """

    def edited(self, *edits: str) -> str:
        return patched(self.ORIGINAL, "@modify\ndef f(a):\n    " + "\n    ".join(edits))

    def result(self, old: str, new: str) -> str:
        assert old in self.ORIGINAL
        return patched(self.ORIGINAL.replace(old, new), "")

    def test_replace(self):
        assert self.edited("replace_line(line=3, code='b = 2')") == self.result("(a +\n                 1)", "2")
        assert self.edited("replace_line(5, 'if x:')") == self.result("if b", "if x")
        assert self.edited("replace_line(6, 'c = 3\\ne = 4')") == self.result("c = 1", "c = 3; e = 4")
        assert self.edited("replace_line(8, 'elif x:')") == self.result("elif d", "elif x")
        assert self.edited("replace_line(10, 'return 1')") == self.result("return c", "return 1")

    def test_insert(self):
        assert self.edited("insert_line(line=3, code='x = 1')") == self.result("b = (", "x = 1\n            b = (")
        assert self.edited("insert_line(2, 'x = 1')") == self.result("b = (", "x = 1\n            b = (")
        assert self.edited("insert_line(6, 'x = 1')") == self.result("c = 1", "x = 1; c = 1")
        assert self.edited("insert_line(11, 'x = 1')") == self.result("return c", "return c; x = 1")

    def test_the_numbers_are_those_of_the_original(self):
        result = self.edited("insert_line(3, 'x = 1')", "replace_line(10, 'return x')", "replace_line(3, 'b = 2')")
        assert result == patched(
            """
            def f(a):
                '''Doc.'''
                x = 1
                b = 2
                if b:
                    c = 1
                elif d:
                    c = 2
                return x
            """,
            "",
        )

    def test_a_line_that_is_gone(self):
        original = "a()\nif b:\n    x()\n    y()\nc()"
        check(original, "remove('y()')\ninsert_line(4, 'n()')", original.replace("y", "n"))
        check(original, "remove('x()')\ninsert_line(3, 'n()')", original.replace("x", "n"))
        check(original, "remove('if b: ...')\ninsert_line(3, 'n()')", "a()\nn()\nc()")
        check(original, "remove('a()')\ninsert_line(1, 'n()')", original.replace("a", "n"))
        check("a()\nb()\nc()", "replace('a()\\nb()', 'd()')\ninsert_line(2, 'n()')", "d()\nn()\nc()")
        message = refused(original, "remove('a()')\nreplace_line(1, 'n()')")
        assert "no statement starts in line 1 of the file, because an edit above has taken it away: `a()`" in message

    @pytest.mark.parametrize(
        ("original", "patch"),
        [
            ("if a:\n    y()\n\nelse: x()", "if a: ...\nelse:\n    {}"),
            ("try:\n    y()\n# note\nfinally: x()", "try: ...\nfinally:\n    {}"),
            ("match a:\n\n    case 1: x()", "match a:\n    case 1:\n        {}"),
        ],
    )
    def test_a_block_on_the_line_of_its_header(self, original, patch):
        check(original, patch.format("replace_line(1, 'z()')"), original.replace("x()", "z()"))
        check(original, patch.format("insert_line(2, 'z()')"), original.replace("x()", "x(); z()"))

    def test_in_a_file_a_class_and_a_block(self):
        check("a = 1\nb = 1", "replace_line(2, 'b = 2')", "a = 1\nb = 2")
        check("a = 1\nif b: x()\nc = 1", "replace_line(2, '')", "a = 1\nc = 1")
        check(
            "\nclass C:\n    a = 1\n    b = 1",
            "@merge\nclass C:\n    replace_line(2, 'b = 2')",
            "class C:\n    a = 1\n    b = 2",
        )
        check(
            "if x:\n    a = 1\n    b = 1",
            "if x:\n    insert_line(2, 'c = 2')",
            "if x:\n    a = 1\n    c = 2\n    b = 1",
        )

    def test_a_function_on_one_line(self):
        check("x = 1\n\ndef f(): x()", "@modify\ndef f():\n    replace_line(1, 'y()')", "x = 1\ndef f(): y()")

    def test_a_comment(self):
        """A new line goes into the block that the comment is in."""
        original = "if a:\n    b()\n    # in the block\n# below it\nc()"
        check(original, "insert_line(3, 'x()')", "if a:\n    b()\n    x()\nc()")
        check(original, "insert_line(4, 'x()')", "if a:\n    b()\nx()\nc()")

    @pytest.mark.parametrize(
        ("original", "edit", "message"),
        [
            ("for a in b: x()\nelse: y()", "replace_line(1, 'for a in c: ...')",
             "there is an `else` too, and it isn't clear"),
            ("x = 1\nif a: y()", "replace_line(1, 'if b:')",
             "`if b:` can't go where `x = 1` is. Write the code under it too"),
        ],
    )  # fmt: skip
    def test_blocks_refused(self, original, edit, message):
        assert message in refused(original, edit)

    @pytest.mark.parametrize(
        ("edit", "message"),
        [
            ("replace_line(4, 'x')", "patch.py:3: no statement starts in line 4 of `f`: `1)`"),
            ("replace_line(7, 'x')", "no statement starts in line 7 of `f`: ``"),
            ("replace_line(11, 'x')", "there is no line 11: `f` has 10"),
            ("insert_line(12, 'x')", "there is no line 12: `f` has 10"),
            ("replace_line(0, 'x')", "there is no line 0: `f` has 10"),
            ("replace_line('1', 'x')", "`line` has to be a number, not '1'"),
            ("insert_line(8, 'x')", "no statement starts in line 8 of `f`: `elif d:`"),
            ("replace_line(5, 'except A: b()')", "`except A: b()` can't go where `if b: # line 5` is"),
            ("replace_line(8, '')", "there is no new code for `elif d:`. Use remove() to delete it"),
        ],
    )
    def test_refused(self, edit, message):
        with pytest.raises(Exception) as error:
            self.edited(edit)
        assert message in str(error.value)
