"""Functions and classes, with the markers on top of them."""

import sys

import pytest

from helpers import check, patched, refused, text

ORIGINAL = """
    import sys

    def first(a, b=1) -> int:
        return a

    X = 1

    class C(Base, metaclass=Meta):
        size = 1

        @property
        def x(self):
            return 1

        @x.setter
        def x(self, value):
            self.y = value

        def last(self):
            return 2

    if __name__ == "__main__":
        first(1)
"""


class TestOverride:
    def test_a_function(self):
        check("@old\ndef f(a): return a", "@override\n@new\ndef f(b, c): return b", "@new\ndef f(b, c): return b")

    def test_without_a_marker(self):
        check("def f(): return 1\nx = 1", "def f(): return 2", "def f(): return 2\nx = 1")

    def test_a_class(self):
        check("class C(A):\n    x = 1", "@override\nclass C:\n    y = 1", "class C:\n    y = 1")

    def test_an_async_function(self):
        check("def f(): return 1", "@override\nasync def f(): return 2", "async def f(): return 2")

    def test_the_marker_can_be_below_other_decorators(self):
        check(
            "class C:\n    @property\n    def x(self): return 1",
            "@merge\nclass C:\n    @property\n    @override\n    def x(self): return 2",
            "class C:\n    @property\n    def x(self): return 2",
        )

    def test_every_one_in_an_if(self):
        check(
            """
            if x:
                def f(): return 1
            else:
                try:
                    def f(): return 2
                except: pass
            """,
            "@override\ndef f(): return 3",
            """
            if x:
                def f(): return 3
            else:
                try:
                    def f(): return 3
                except: pass
            """,
        )

    def test_the_one_in_the_same_block_goes_first(self):
        original = "try:\n    from a import f\nexcept ImportError:\n    def f(): x()\ndef f(): y()"
        check(original, "def f(): z()", original.replace("y()", "z()"))
        check(original, "@modify\ndef f(): z()", original.replace("def f(): y()", "def f():\n    y()\n    z()"))

    def test_every_one_that_can_be_used(self):
        """One in an `if` or `try` below it can take its place."""
        original = "import a\ndef f(): return 1\nif a.x:\n    def f(): return 2"
        check(original, "@override\ndef f(): return 3", original.replace("1", "3").replace("2", "3"))

    def test_other_functions_with_the_name(self):
        """Its decorator says what this one belongs to, and not to the one that is there."""
        original = "@show.register\ndef _(a: int): return 1"
        new = "@show.register\ndef _(a: str): return 2"
        check(original, new, f"{original}\n{new}")
        message = refused("class C: ...", "def C(): ...")
        assert "`C` is there already, in line 1. Use @merge to change it, @override to replace it" in message

    def test_not_what_the_patch_itself_has_added(self):
        original = "if a:\n    x()\ndef f(): return 1"
        patch = "if a:\n    def f(): return 2\n@remove\ndef f(): ..."
        check(original, patch, "if a:\n    x()\n    def f(): return 2")
        patch = "if a: ...\nelif b:\n    def f(): return 2\n@remove\ndef f(): ..."
        check(original, patch, "if a:\n    x()\nelif b:\n    def f(): return 2")

    def test_a_variable(self):
        check("f = partial(g, 1)\nx = 1", "@override\ndef f(): ...", "def f(): ...\nx = 1")
        check("f = None\nx = 1", "def f(): ...", "def f(): ...\nx = 1")

    def test_getter_and_setter_are_apart(self):
        original = """
            class C:
                @property
                def x(self): return 1
                @x.setter
                def x(self, value): self.y = value
        """
        check(
            original,
            """
            @merge
            class C:
                @override
                @x.setter
                def x(self, value): pass
            """,
            """
            class C:
                @property
                def x(self): return 1
                @x.setter
                def x(self, value): pass
            """,
        )
        check(
            original,
            """
            @merge
            class C:
                @override
                @property
                def x(self): return 2
            """,
            """
            class C:
                @property
                def x(self): return 2
                @x.setter
                def x(self, value): self.y = value
            """,
        )

    def test_overloads_are_one(self):
        check(
            """
            @overload
            def f(a: int) -> int: ...
            @overload
            def f(a: str) -> str: ...
            def f(a): return a
            def g(): ...
            """,
            """
            @override
            @typing.overload
            def f(a: bytes) -> bytes: ...
            def f(a): return a + a
            """,
            """
            @typing.overload
            def f(a: bytes) -> bytes: ...
            def f(a): return a + a
            def g(): ...
            """,
        )

    def test_just_a_variant(self):
        original = "@overload\ndef f(a: int) -> int: ...\ndef f(a): return a"
        message = refused(original, "@overload\ndef f(a: str) -> str: ...")
        assert "patch.py:2: the patch only has @overload variants of `f`, and the function itself is in" in message

    def test_overloads_in_a_stub(self):
        """There they are all that there is of a function."""
        int_, str_, bytes_ = (f"@overload\ndef f(a: {name}) -> {name}: ...\n" for name in ("int", "str", "bytes"))
        check(int_ + str_, int_ + str_ + bytes_, int_ + str_ + bytes_)
        check(int_ + str_, "@override\n" + int_ + bytes_, int_ + bytes_)
        check("def f(a): ...", "@override\n" + int_ + bytes_, int_ + bytes_)
        message = "the file has other @overload variants of `f`, in lines 2 and 4. Use @override with all that there"
        for patch in bytes_, int_ + bytes_, "@override\n" + bytes_:
            assert message in refused(int_ + str_, patch)
        for original, patch in ("def f(a): ...", int_ + bytes_), ("def f(a): x()", "@override\n" + int_ + bytes_):
            assert "the patch only has @overload variants of `f`, and the function itself" in refused(original, patch)

    def test_a_class_and_a_function_with_the_same_name(self):
        original = "class A: ...\n@A.register\ndef A(): ..."
        check(original, "@override\ndef A(): x", "def A(): x\n@A.register\ndef A(): ...")


class TestAdd:
    def test_after_what_is_above_it(self):
        check(
            "def a(): ...\ndef b(): ...",
            "def a(): return 1\n@add\ndef new(): ...",
            "def a(): return 1\ndef new(): ...\ndef b(): ...",
        )

    def test_in_front_of_what_is_below_it(self):
        check(
            "def a(): ...\ndef b(): ...",
            "import os\n@add\ndef new(): ...\n@add\ndef newer(): ...\n@remove\ndef b(): ...",
            "import os\ndef a(): ...\ndef new(): ...\ndef newer(): ...",
        )

    def test_at_the_end(self):
        assert patched(ORIGINAL, "@add\ndef new(): ...").endswith(
            "\ndef new():\n    ...\nif __name__ == '__main__':\n    first(1)\n"
        )

    def test_a_setter_goes_with_its_property(self):
        check(
            """
            class C:
                @property
                def x(self): return 1
                def y(self): ...
            """,
            """
            @merge
            class C:
                @x.setter
                def x(self, value): ...
            """,
            """
            class C:
                @property
                def x(self): return 1
                @x.setter
                def x(self, value): ...
                def y(self): ...
            """,
        )

    @pytest.mark.parametrize("block", ["if a", "try", "with a"])
    def test_in_a_new_block(self, block):
        end = "\nexcept E: pass" if block == "try" else ""
        check("import a", f"{block}:\n    @add\n    def f(): ...{end}", f"import a\n{block}:\n    def f(): ...{end}")

    def test_below_what_it_needs(self):
        """What is found by its name can be anywhere in the patch."""
        original = "class C:\n    x = 1\ndef f(): ..."
        patch = "def g(c=C()): ...\n@merge\nclass C:\n    y = 2"
        check(original, patch, "class C:\n    x = 1\n    y = 2\ndef g(c=C()): ...\ndef f(): ...")
        check("class A: ...\nclass B(A): ...", "@merge\nclass B(A):\n    x = 1\n@override\nclass A:\n    y = 1",
              "class A:\n    y = 1\nclass B(A):\n    x = 1")  # fmt: skip
        original = "from a import B\ndef f(b: B): ..."
        check(original, "@override\ndef f(b: B): x\nfrom a import B, C", "from a import B, C\ndef f(b: B): x")

    def test_between_statements(self):
        original = "SIZE = 1\ndef size(): return 1"
        message = refused(original, "@override\ndef size(): return 2\nSIZE = size()")
        assert "`SIZE = size()` is above `def size():` in the file, in line 1. Write it above that" in message
        result = "SIZE = 2\ndef size(): return 2\nX = size()"
        check(original, "def size(): return 2\nSIZE = 2\nX = size()", result)

    def test_below_what_has_the_same_name(self):
        check(
            "try:\n    from a import f\nexcept ImportError:\n    f = None\nx = 1",
            "def f(): ...\nx = 2",
            "try:\n    from a import f\nexcept ImportError:\n    f = None\ndef f(): ...\nx = 2",
        )


class TestRemove:
    def test_functions_and_classes(self):
        check("def f(): ...\nx = 1\nclass C: ...", "@remove\ndef f(): ...\n@remove\nclass C: ...", "x = 1")

    def test_a_block_is_never_empty(self):
        check("class C:\n    def f(self): ...", "@merge\nclass C:\n    @remove\n    def f(self): ...", "class C: pass")
        check("if x:\n    def f(): ...\nelse:\n    def f(): ...", "@remove\ndef f(): ...", "if x: pass")

    def test_a_property_goes_with_its_setter(self):
        patch = "@merge\nclass C:\n    @remove\n    def x(self): ..."
        assert "value" not in patched(ORIGINAL, patch)
        both = patch + "\n    @remove\n    @x.setter\n    def x(self, value): ..."
        assert patched(ORIGINAL, both) == patched(ORIGINAL, patch)

    def test_just_the_setter(self):
        result = patched(ORIGINAL, "@merge\nclass C:\n    @remove\n    @x.setter\n    def x(self, value): ...")
        assert "return 1" in result and "value" not in result

    def test_a_setter_above_its_property(self):
        original = "class C:\n    @x.setter\n    def x(self, value): ...\n    @property\n    def x(self): ..."
        check(original, "@merge\nclass C:\n    @remove\n    def x(self): ...", "class C: pass")


class TestMoreThanOnePart:
    """A patch can have more than one part for a function. The order of these doesn't matter."""

    def test_a_wrapper(self):
        rename, wrapper = "@modify\ndef f(): rename('_f')\n", "def f(a): return _f(a) + 1\n"
        old = "def _f(a): return a\n"
        check("def f(a): return a", rename + wrapper, old + wrapper)
        check("def f(a): return a", wrapper + rename, wrapper + old)

    def test_the_parts_of_a_property(self):
        original = """
            class C:
                @property
                def x(self): return 1
                @x.setter
                def x(self, value): a()
        """
        rename = "\n    @modify\n    @property\n    def x(): rename('y')"
        change = "\n    @modify\n    @x.setter\n    def x(): b()"
        result = """
            class C:
                @property
                def y(self): return 1
                @y.setter
                def y(self, value):
                    a()
                    b()
        """
        check(original, f"@merge\nclass C:{rename}{change}", result)
        check(original, f"@merge\nclass C:{change}{rename}", result)

    def test_a_new_one_in_the_place_of_a_removed_one(self):
        new, remove = "def f(b): b()\n", "@remove\ndef f(): ...\n"
        for patch in new + remove, remove + new:
            check("def f(): a()\ndef g(): ...", patch, "def f(b): b()\ndef g(): ...")

    def test_more_than_one_change(self):
        check("def f(): a()", "@modify\ndef f(): b()\n@modify\ndef f(): c()", "def f():\n    a()\n    b()\n    c()")
        check("class C: x = 1", "@merge\nclass C: x = 2\n@merge\nclass C: y = 1", "class C:\n    x = 2\n    y = 1")

    @pytest.mark.parametrize(
        ("one", "other", "message"),
        [
            ("modify", "remove", "patch.py:4: line 2 of the patch changes `f`, and this removes it. Make all changes"),
            ("remove", "modify", "patch.py:4: this patch removes `f` too. Make all changes in one of them"),
            ("modify", "override", "patch.py:4: line 2 of the patch changes `f`, and this replaces it. Make all"),
            ("override", "modify", "patch.py:2: line 4 of the patch changes `f`, and this replaces it. Make all"),
            ("override", "remove", "patch.py:2: this patch removes `f` too. Make all changes in one of them"),
            ("override", "override", "patch.py:4: this patch has `f` more than once. Make all changes in one of them"),
        ],
    )
    def test_refused(self, one, other, message):
        assert message in refused("def f(): a()", f"@{one}\ndef f(): b()\n@{other}\ndef f(): c()")


class TestMerge:
    def test_a_class(self):
        check(
            """
            class C(Base, metaclass=Meta):
                \"""Old.\"""
                size = 1
                def a(self): return 1
                def b(self): return 1
                def c(self): return 1
            """,
            """
            @merge
            class C:
                \"""New.\"""
                size = 2
                color = "red"
                def a(self): return 2
                def new(self): ...
                @remove
                def b(self): ...
                @modify
                def c(self):
                    print("c")
            """,
            """
            class C(Base, metaclass=Meta):
                \"""New.\"""
                size = 2
                color = "red"
                def a(self): return 2
                def new(self): ...
                def c(self):
                    print("c")
                    return 1
            """,
        )

    def test_a_property(self):
        """The decorator says which part of it this is about, and nothing about the other decorators."""
        original = """
            class C:
                @property
                def x(self): return self._x
                @x.setter
                @checked
                def x(self, value): self._x = value
        """
        patch = "@merge\nclass C:\n    @modify\n    @x.setter\n    def x(): log()"
        check(original, patch, text(original).replace("self._x = value", "\n        self._x = value\n        log()"))
        patch = "@merge\nclass C:\n    @modify\n    def x(): rename('y')"
        check(original, patch, text(original).replace("def x", "def y").replace("x.setter", "y.setter"))
        for new in "def x(self, value): log()", "def x(self, a, b): log()":
            message = refused(original, f"@merge\nclass C:\n    @modify\n    {new}")
            assert "patch.py:4: `x` is a property, in lines 3 and 6. Write the decorator of the part" in message
            assert message.endswith("in the patch too, like `@x.setter`")
        message = refused("class C:\n    @property\n    def x(self): ...", patch.replace("def", "@x.setter\n    def"))
        assert message.endswith("there is no `x.setter` in `C`")

    def test_what_the_patch_leaves_out_of_the_header_stays(self):
        check("class C(A, **a, **b): x = 1", "@merge\nclass C: y = 1", "class C(A, **a, **b):\n    x = 1\n    y = 1")
        original = "@a\nclass C(B, x=1, y=2): z = 1"
        check(original, "@merge\nclass C: ...", original)
        check(original, "@merge\nclass C(D, y=3): ...", "@a\nclass C(D, x=1, y=3): z = 1")
        check(original, "@merge\n@b\nclass C: ...", "@b\nclass C(B, x=1, y=2): z = 1")
        original = "class C(B, x=1, **a): z = 1"
        check(original, "@merge\nclass C(B, x=1, **a): ...", original)
        check(original, "@merge\nclass C(**a, **b): ...", "class C(B, x=1, **a, **b): z = 1")

    def test_dots_among_the_bases(self):
        """They are the old ones, without those that the patch names."""
        original = "class C(A, B, x=1): y = 1"
        check(original, "@merge\nclass C(D, ..., E): ...", "class C(D, A, B, E, x=1): y = 1")
        check(original, "@merge\nclass C(..., B): ...", original)
        check(original, "@merge\nclass C(B, ...): ...", "class C(B, A, x=1): y = 1")
        check(original, "@merge\nclass C(D, x=...): ...", "class C(D, x=1): y = 1")
        message = refused(original, "@merge\nclass C(D, z=...): ...")
        assert message == "patch.py:2: `...` stands for what is there, and `C` has nothing for `z=...`, in line 1"
        for header in "C(..., D)", "C(A, x=...)":
            message = refused(original, f"@override\nclass {header}: ...")
            assert message.startswith("patch.py:2: `...` stands for what is there, but this replaces all of `C`. Use")

    def test_classes_in_classes(self):
        check(
            "class A:\n    class B:\n        x = 1\n    y = 1",
            "@merge\nclass A:\n    @merge\n    class B:\n        x = 2\n        z = 3",
            "class A:\n    class B:\n        x = 2\n        z = 3\n    y = 1",
        )

    def test_pass_goes_away(self):
        check("class C: pass", "@merge\nclass C:\n    x = 1", "class C:\n    x = 1")
        check("class C: ...", "@merge\nclass C:\n    x = 1", "class C:\n    x = 1")

    def test_a_class_in_an_if(self):
        check(
            "if a:\n    class C:\n        x = 1",
            "@merge\nclass C:\n    x = 2",
            "if a:\n    class C:\n        x = 2",
        )


class TestModify:
    def test_the_signature(self):
        original = "@a\nasync def f(x, y=1) -> int:\n    return x"
        check(original, "@modify\ndef f(): ...", original)
        check(original, "@modify\ndef f(x, *, z): ...", "@a\nasync def f(x, *, z) -> int:\n    return x")
        check(original, "@modify\n@b\n@c\ndef f() -> str: ...", "@b\n@c\nasync def f(x, y=1) -> str:\n    return x")
        check("def f(): return 1", "@modify\nasync def f(): ...", "async def f(): return 1")

    def test_dots_in_the_signature(self):
        original = "def f(a: int, b=1) -> int: return a"
        check(original, "@modify\ndef f(a: ..., b=..., c=2) -> ...: ...", "def f(a: int, b=1, c=2) -> int: return a")
        for header, said in ("(b: ...)", "b: ..."), ("(a=...)", "a=..."), ("(c: ...)", "c: ..."):
            message = refused(original, f"@modify\ndef f{header}: ...")
            assert f"patch.py:2: `...` stands for what is there, and `f` has nothing for `{said}`, in line 1" in message
        message = refused("def f(): return 1", "@modify\ndef f() -> ...: ...")
        assert "`f` has nothing for `-> ...`, in line 1" in message
        assert "but this replaces all of `f`. Use @modify" in refused(original, "@override\ndef f() -> ...: ...")

    @pytest.mark.skipif(sys.version_info < (3, 12), reason="new in Python 3.12")
    def test_type_parameters(self):
        original = "def f[T](a: T) -> T: return a"
        check(original, "@modify\ndef f[T: int](): ...", "def f[T: int](a: T) -> T: return a")
        check(original, "@modify\ndef f(a): ...", "def f[T](a) -> T: return a")

    def test_dots_in_a_stub(self):
        """There a default can be just that."""
        original = "def f(a, b=...) -> int: ..."
        check(original, "@modify\ndef f(a, b=..., c=...) -> str: ...", "def f(a, b=..., c=...) -> str: ...")
        check(original, "@override\ndef f(a=...): ...", "def f(a=...): ...")

    def test_new_code(self):
        check(
            """
            def f(a):
                b = a + 1
                print(b)
                return b
            """,
            """
            @modify
            def f():
                \"""Now with a docstring.\"""
                import os
                b = a + 2
                c = b
                return c
            """,
            """
            def f(a):
                \"""Now with a docstring.\"""
                import os
                b = a + 2
                c = b
                print(b)
                return c
            """,
        )

    def test_a_function_in_a_function(self):
        check(
            "def f():\n    def g(x): return x\n    return g",
            "@modify\ndef f():\n    @modify\n    def g(y): return y",
            "def f():\n    def g(y): return y\n    return g",
        )


class TestUnderscore:
    """There can be more than one function with that name. Its decorators and types tell them apart."""

    ORIGINAL = "@show.register\ndef _(x: int): a()\n@show.register\n@log\ndef _(x: str): b()"

    def test_with_less_in_the_header(self):
        new = self.ORIGINAL.replace("b()", "\n    b()\n    d()")
        for header in "@show.register\n@log\ndef _(x: str)", "@show.register\ndef _(x: str)", "@log\ndef _()":
            check(self.ORIGINAL, f"@modify\n{header}: d()", new)
        check(self.ORIGINAL, "@remove\n@log\ndef _(): ...", "@show.register\ndef _(x: int): a()")
        check("def _(): a()", "@modify\ndef _(x): ...", "def _(x): a()")

    def test_refused(self):
        said = "`@show.register def _(x: int)` in line 2 and `@show.register @log def _(x: str)` in line 5"
        assert said in refused(self.ORIGINAL, "@modify\n@show.register\ndef _(x): d()")
        message = refused(self.ORIGINAL, "@modify\ndef _(x: bytes): d()")
        assert message.startswith("patch.py:2: there is no `_` in the file. There is `@show.register def _(x: int)`")
        assert message.endswith("Write the decorators and parameters like that")


class TestMarkers:
    @pytest.mark.parametrize(
        ("imports", "marker"),
        [
            ("from py_patcher import *", "override"),
            ("from py_patcher import override", "override"),
            ("from py_patcher import override as o, add", "o"),
            ("import py_patcher", "py_patcher.override"),
            ("import os, py_patcher as p", "p.override"),
            ("", "override"),
        ],
    )
    def test_names(self, imports, marker):
        result = patched("def f(): ...", f"{imports}\n@{marker}\ndef f(): return 1")
        assert result == ("import os\n\n" if "os" in imports else "") + "def f():\n    return 1\n"

    def test_names_from_elsewhere(self):
        """`override` is in `typing` too. The import that comes last counts."""
        check(
            "class C: ...",
            """
            from py_patcher import *
            from typing import override
            @merge
            class C:
                @override
                def f(self): ...
            """,
            "from typing import override\nclass C:\n    @override\n    def f(self): ...",
        )
        check(
            "def f(): ...",
            "from typing import override\nfrom py_patcher import *\n@override\ndef f(): return 1",
            "from typing import override\ndef f(): return 1",
        )

    def test_nothing_of_py_patcher_is_left(self):
        assert "can't be in new code" in refused("", "def f():\n    replace('a', 'b')")
        assert "can't be in new code" in refused("", "class C:\n    @override\n    def f(self): ...")
        check("", "def replace(a): ...\ndef f():\n    replace('a')", "def replace(a): ...\ndef f():\n    replace('a')")
        patch = "import py_patcher as p\n@p.override\ndef f():\n    p.replace('a', 'b')"
        original = "def g():\n    p = 1\ndef f(): a()"
        assert "patch.py:4: `replace` can't be in new code" in refused(original, patch)
        patch = "from py_patcher import modify\n@modify\ndef f():\n    replace('a', 'b')"
        message = "patch.py:4: `replace` is in py_patcher, but the patch doesn't import it from there"
        assert refused(original, patch) == message

    @pytest.mark.parametrize(
        "original",
        [
            "class C:\n    def replace(self): ...\ndef f(): a()",
            "def g(replace=False): ...\ndef f(): a()",
            "def g():\n    replace = 1\ndef f(): a()",
            "from a import *\ndef f(): a()",
        ],
    )
    def test_not_imported(self, original):
        """What a name is in another function says nothing about it here."""
        message = refused(original, "from py_patcher import modify\n@modify\ndef f(): replace('a()', 'b()')")
        assert message == "patch.py:3: `replace` is in py_patcher, but the patch doesn't import it from there"

    @pytest.mark.parametrize(
        ("original", "code"),
        [
            ("from a import replace\ndef f(): ...", "replace('a', 'b')"),
            ("def f():\n    replace = g()", "replace('a', 'b')"),
            ("replace('b', 'c')\ndef f(): ...", "replace('a', 'b')"),  # wherever that is from
            ("def f(): ...", "replace(a, 'b')"),
            ("def f(): ...", "add(1)"),
            ("def f(): ...", "x.replace('a', 'b')"),
        ],
    )
    def test_a_name_of_the_file(self, original, code):
        assert code in patched(original, f"import py_patcher as p\n@p.modify\ndef f(): {code}")

    @pytest.mark.parametrize(
        ("patch", "message"),
        [
            ("@p.modify\ndef f(): ...", "patch.py:1: `p` isn't imported. If `p.modify` is that of py_patcher, write"),
            ("@py_patcher.add\ndef f(): ...", "write `import py_patcher` in the patch"),
            ("py_patcher.remove('a()')", "patch.py:1: `py_patcher` isn't imported. Write `import py_patcher` in the"),
            ("import py_patcher as p\n@p.overide\ndef f(): ...", "patch.py:2: py_patcher has no `overide`"),
            ("import py_patcher as p\n@p.override()\ndef f(): ...", "patch.py:3: write just `@p.override`"),
            ("import py_patcher as p\np.insert('a()')", "patch.py:2: py_patcher has no `insert`"),
            ("@override\ndef f():\n    from py_patcher import *", "patch.py:3: py_patcher has to be imported at the"),
            ("if a:\n    import os, py_patcher as p", "patch.py:2: py_patcher has to be imported at the top level"),
        ],
    )
    def test_how_it_is_imported(self, patch, message):
        assert message in refused("def f(): a()", patch)

    def test_another_meaning_of_its_name(self):
        """`p` is a common name for a path."""
        patch = "import py_patcher as p\n@p.modify\ndef f():\n    p.rename('a')"
        message = "patch.py:4: `p` is py_patcher in this patch, and the code here has another `p`. Import py_patcher"
        for original in "def f(p): ...", "def f():\n    p = Path()", "for p in x: ...\ndef f(): ...":
            assert message in refused(original, patch)
        check("def f(q): ...\ndef g(p): ...", patch, "def a(q): ...\ndef g(p): ...")
        new = "def f(p):\n    p.rename('a')"
        check("def f(p): ...", f"import py_patcher as p\n@p.override\n{new}", new)

    def test_add_in_new_code(self):
        """The library can have an `add` too."""
        patch = "import py_patcher as p\nif a:\n    @p.add\n    @add\n    def g(): ..."
        check("def add(f): ...", patch, "def add(f): ...\nif a:\n    @add\n    def g(): ...")


@pytest.mark.parametrize(
    ("patch", "message"),
    [
        ("@override\ndef nothing(): ...", "patch.py:2: there is no `nothing` in the file"),
        ("@remove\nclass nothing: ...", "patch.py:2: there is no `nothing` in the file"),
        ("@override\ndef last(self): ...", "patch.py:2: there is no `last` in the file. There is one in line 19"),
        ("@merge\nclass X: ...", "patch.py:2: there is no `X` in the file. It is set in line 6"),
        ("@add\ndef first(): ...", "patch.py:2: `first` is there already, in line 3. Use @override"),
        ("class C: ...", "patch.py:1: `C` is there already, in line 8. Use @merge to change it, @override"),
        ("@merge\ndef C(): ...", "patch.py:2: `C` is a class"),
        ("@override()\ndef first(): ...", "patch.py:2: write just `@override`"),
        ("@replace\ndef first(): ...", "patch.py:2: replace() can't be a decorator"),
        ("override('a', 'b')", "patch.py:1: override goes on top of a function or class, as @override"),
        ("@merge\nclass C:\n    @remove\n    def y(self): ...", "patch.py:4: there is no `y` in `C`"),
        ("from py_patcher import patch", "patch.py:1: py_patcher has no `patch`"),
        ("def first(:", "patch.py:1: can't be read as Python: "),
        ("@remove\nX = 1", "Only a function or class can have a decorator"),
        ("@override\n@add\ndef first(): ...", "patch.py:3: `first` can't have @override and @add"),
        ("@modify\n@overload\ndef first(): ...", "patch.py:3: only one function can be merged"),
        ("@override\ndef first()\n    x()", "patch.py:2: can't be read as Python: expected ':'"),
    ],
)
def test_refused(patch, message):
    assert message in refused(ORIGINAL, patch)


@pytest.mark.parametrize("marker", ["", "@override\n", "@add\n"])
@pytest.mark.parametrize("code", ["...\n    b()", "b()\n    ...", "b = ...\n    c()"])
def test_dots_in_all_of_the_code(marker, code):
    """They would be in the file, in place of the old code that they stand for in a function with @modify."""
    original = "x = 1" if marker == "@add\n" else "def f(a):\n    c()\n    return a"
    message = refused(original, f"{marker}def f(a):\n    {code}")
    assert "`...` stands for what is there, but this is all of the code of `f`. Use @modify to change a part" in message
    assert message.endswith("If it is meant to be in the file, write `Ellipsis`")


@pytest.mark.parametrize("code", ["...", "'Doc.'\n    ...", "if b: ...", "b = Ellipsis\n    c()", "return b[..., 0]"])
def test_dots_that_stand_for_nothing(code):
    patch = f"def f(a):\n    {code}"
    check("def f(a):\n    c()\n    return a", patch, patch)


def test_more_than_one():
    twice = "def f(): ...\ndef f(): ...\n"
    assert "there is more than one `f`, in lines 1 and 2" in refused(twice, "@override\ndef f(): ...")
    in_an_if = "if x:\n    def f(): ...\nelse:\n    def f(): ...\n"
    assert "`f` is in lines 2 and 4. Write the `if`" in refused(in_an_if, "@modify\ndef f():\n    x = 1")


def test_an_original_that_cannot_be_read():
    assert refused("print 'x'", "x = 1").startswith("a.py:1: can't be read as Python: ")
