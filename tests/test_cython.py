"""Cython files. Their tree is that of Python, so what the other tests check goes for them too."""

import pytest

from helpers import patched, refused, text
from py_patcher import patch_source
from py_patcher._cython import Cython

ORIGINAL = """
    # cython: language_level=3
    cimport cython
    from libc.stdlib cimport malloc

    cdef extern from "a/a.h" nogil:
        ctypedef struct point:
            int x, y
        int A_VERSION
        void* a_open(const char* name, ...) except NULL
        int a_close(void*)
        enum: A_MAX

    cdef int helper(int a) nogil

    cdef class Reader(Base):
        cdef public int size
        cdef inline int read(self, int count=*) except -1 nogil:
            cdef int i
            for i from 0 <= i < count:
                self.size += <int>i
            return self.size

    IF USE_X:
        x = 1
    IF USE_Y:
        y = 1
    ELSE:
        y = 2

    cdef int helper(int a) nogil:
        return a + 1
"""


def in_function(code: str) -> str:
    return "def f(x):\n    " + code.replace("\n", "\n    ")


def written(code: str) -> str:
    cython = Cython()
    return cython.unparse(cython.parse(text(code), strict=True)) + "\n"


def check(original: str, patch: str, result: str) -> None:
    assert patched(original, patch, cython=True) == written(result)


def check_original(patch: str, *changes: tuple[str, str]) -> None:
    """Checks that a patch makes some changes to the text of ORIGINAL, and no others."""
    result = ORIGINAL
    for old, new in changes:
        assert result.count(old) == 1, old
        result = result.replace(old, new)
    assert patched(ORIGINAL, patch, cython=True) == "# cython: language_level=3\n" + written(result)


def test_what_is_written():
    """Everything that is not Python goes through the tree as it is."""
    same = """
    cimport cython
    from . cimport a
    from ..b cimport c as d, e
    include 'other.pxi'
    DEF SIZE = 10
    ctypedef unsigned long long big
    cdef extern from 'a.h' namespace 'a' nogil:
        cppclass vector[T](base):
            vector() except +
            vector(size_t, const T&)
            T& operator[](size_t)
            bint operator==(vector&)
            vector& operator=(const vector&)
            @staticmethod
            vector[T]* make(int size=*)
        int (*callback)(void*, int)
        void a_log 'a_log_v2'(const char* format, ...)
    ctypedef fused number:
        int
        unsigned long
        double complex
    cdef enum color:
        RED = 1
        BLUE
    cdef (int, int) pair = (1, 2)
    cdef int* a
    cdef int[10] b
    cdef object key = lambda x, y: x
    cdef public class A(B)[object AObject, type AType]:
        cdef double[:, ::1] view
        cpdef str name(self, char* a not None, *, b=1):
            with nogil:
                x = <char*>&self.a[0] + sizeof(unsigned int)
            y = new vector[int*](<size_t>2)
            z = 0xFFUL + b'\\xff'[0]
            if x is NULL:
                raise MemoryError, 'none left'
            try:
                x = <object>y
            except (KeyError, ValueError), e:
                x = '\\\\'
            for i from 0 <= i < 10 by 2:
                x = c'a'
            else:
                x = 1
        property old:
            def __get__(self):
                return f'{self.x!r:>{10}}\\n'
    IF UNAME_SYSNAME == 'Darwin':
        x = 1
    ELIF A:
        x = 2
    ELSE:
        if a:
            x = 3
    """
    result = patched(same, "", cython=True)
    assert result.replace("\n\n", "\n") == text(same)


class TestMerging:
    def test_a_header_file(self):
        patch = """replace('cdef extern from "a/a.h" nogil:', 'cdef extern from "a.h" nogil:')"""
        check_original(patch, ("a/a.h", "a.h"))

    def test_declarations(self):
        check_original(
            """
            cdef extern from "a/a.h" nogil:
                ctypedef struct point2:
                    int x
                int A_VERSION "A_VERSION_2"
                int a_write(void*, const char* data)
                @remove
                int a_close(void*)
                replace("int x, y", "float x")
            """,
            ("int A_VERSION",
             "ctypedef struct point2:\n            int x\n        int A_VERSION \"A_VERSION_2\"\n"
             "        int a_write(void*, const char* data)"),
            ("        int a_close(void*)\n", ""),
            ("int x, y", "float x"),
        )  # fmt: skip

    def test_functions(self):
        check_original(
            """
            @modify
            cdef helper(int b):
                a = b
                ...
            @merge
            cdef class Reader:
                cdef object lock
                @modify
                cpdef read(self, int count=*):
                    cdef int left = 1
                    remove("cdef int i")
                    replace("<int>i", "<long>i")
            """,
            ("cdef int helper(int a) nogil:\n", "cdef int helper(int b) nogil:\n        a = b\n"),
            ("cdef inline int read(self, int count=*)", "cpdef inline int read(self, int count=*)"),
            ("cdef public int size", "cdef public int size\n        cdef object lock"),
            ("cdef int i\n", "cdef int left = 1\n"),
            ("<int>i", "<long>i"),
        )

    def test_a_function_and_its_declaration(self):
        check_original(
            """
            cdef int helper(int a, int b) nogil
            @override
            cdef int helper(int a, int b) nogil:
                return b
            """,
            ("cdef int helper(int a) nogil\n", "cdef int helper(int a, int b) nogil\n"),
            ("helper(int a) nogil:\n        return a + 1", "helper(int a, int b) nogil:\n        return b"),
        )
        check_original(
            "@remove\ncdef int helper(int a)",
            ("    cdef int helper(int a) nogil\n", ""),
            ("    cdef int helper(int a) nogil:\n        return a + 1\n", ""),
        )

    def test_a_def_can_take_the_place_of_a_cdef(self):
        check_original(
            "@override\ndef helper(a):\n    return a",
            ("cdef int helper(int a) nogil:\n        return a + 1", "def helper(a):\n        return a"),
        )
        check_original("@modify\ndef helper():\n    return 1", ("return a + 1", "return 1"))

    def test_conditions(self):
        check_original(
            """
            IF USE_X: ...
            ELSE:
                x = 2
            IF USE_Y: ...
            ELSE:
                y = 3
            """,
            ("x = 1\n", "x = 1\n    ELSE:\n        x = 2\n"),
            ("y = 2", "y = 3"),
        )

    def test_cimports_and_imports_are_apart(self):
        check(
            "cimport a\nfrom b cimport c\nimport d\nx = 1",
            "import a\nfrom b import c\nfrom b cimport e\ncimport f",
            "cimport a\nfrom b cimport c, e\nimport d\nimport a\nfrom b import c\ncimport f\nx = 1",
        )

    def test_what_is_there_already(self):
        """In C++ there can be more than one declaration with a name."""
        original = "cdef extern from 'a':\n    cppclass A:\n        A()\n        A(int)\n        A(A&)"
        patch = "cdef extern from 'a':\n    @merge\n    cppclass A:\n        A(int)\n        int size()"
        check(original, patch, original.replace("A(int)", "A(int)\n        int size()"))

    def test_strings_are_what_they_say(self):
        original = "x = \"a\\n\"\ny = 'b' 'c\\n'\nz = b'\\x00'"
        patch = "replace(\"'a\\\\n'\", '1')\nreplace('\"bc\\\\n\"', '2')\nreplace('b\"\\\\0\"', '3')"
        check(original, patch, "x = 1\ny = 2\nz = 3")
        check('f(r"""\'""")\ng()', "f('\\'')\nh()\ng()", 'f("\'")\nh()\ng()')

    def test_a_string_stays_unicode(self):
        """With an older `language_level`, one without the `u` is a `bytes`."""
        original = "a = U'x'\nb = U'\\x11'\nc = '\\x11'\nd = r'x' u'y'"
        check(original, "", "a = u'x'\nb = U'\\x11'\nc = '\\x11'\nd = u'xy'")
        check(original, "replace(\"u'xy'\", 'e')", "a = u'x'\nb = U'\\x11'\nc = '\\x11'\nd = e")

    def test_variables(self):
        original = "cdef int a, b\ncdef int c\nc = 1"
        check(original, "cdef long b", "cdef int a\ncdef long b\ncdef int c\nc = 1")
        check(original, "c = 2", "cdef int a, b\ncdef int c\nc = 2")


class TestEdits:
    @pytest.mark.parametrize(
        ("original", "edit", "result"),
        [
            ("x = <int>a", "replace('<int>a', '<long>a')", "x = <long>a"),
            ("x = &a[0]", "replace('&a[0]', 'b')", "x = b"),
            ("cdef int x = 1", "replace('1', '2')", "cdef int x = 2"),
            ("cdef extern from 'a':\n    int b()", "insert_after('int b()', 'ctypedef int c')",
             "cdef extern from 'a':\n    int b()\n    ctypedef int c"),
            ("cdef struct a:\n    int b", "insert_after('int b', 'int c')", "cdef struct a:\n    int b\n    int c"),
            ("cdef struct a:\n    int b", "insert_after('cdef struct a:', 'int c')",
             "cdef struct a:\n    int c\n    int b"),
            ("cdef struct a:\n    int b", "@merge\ncdef struct a:\n    insert_line(2, 'int c')",
             "cdef struct a:\n    int b\n    int c"),
            ("IF A: x = 1\nELIF B: x = 2\nELSE: x = 3", "remove('ELIF B: ...')", "IF A: x = 1\nELSE: x = 3"),
            ("IF A: x = 1\nELIF B: x = 2", "replace('ELIF B:', 'ELIF C:')", "IF A: x = 1\nELIF C: x = 2"),
            ("x = '\\\\n a'", "replace_text('a', 'b')", "x = '\\\\n b'"),
            ("try: a()\nexcept A, e: b()", "replace('except A, e:', 'except B as e:')",
             "try: a()\nexcept B as e: b()"),
        ],
    )  # fmt: skip
    def test_edits(self, original, edit, result):
        check(original, edit, result)


def exactly(original: str, patch: str, result: str) -> None:
    """Checks the text that comes out, where `check` compares with what the same code would become."""
    assert patched(original, patch, cython=True) == text(result)


class TestCode:
    """Names, types, numbers and strings are found in everything that only Cython has."""

    def test_a_name_in_a_formatted_string(self):
        original = "def f(path):\n    name = load(path)\n    return name\n"
        result = "def f(path):\n    name = load(path)\n    name = f'{name}!'\n    return name\n"
        exactly(original, "@modify\ndef f():\n    name = f'{name}!'", result)
        original = "a = self.x\nprint(f'{self.x!r:>{self.x}} px\\n')\n"
        assert "`self.x` is in the file 3 times" in refused(original, "replace('self.x', 'y')", cython=True)
        exactly(original, "replace('self.x', 'y', count=3)", "a = y\nprint(f'{y!r:>{y}} px\\n')\n")
        exactly(original, "replace('a', 'b')", original.replace("a =", "b ="))

    @pytest.mark.parametrize(
        ("original", "edit", "result"),
        [
            ("cdef Vec b = <Vec>a\ng(b, Vec)", "replace('Vec', 'Vector', count=3)",
             "cdef Vector b = <Vector>a\ng(b, Vector)\n"),
            ("cdef int k[SIZE]\ng(k, SIZE)", "replace('SIZE', 'MAX', count=2)", "cdef int k[MAX]\ng(k, MAX)\n"),
            ("cdef float* x = <float*>malloc(n * sizeof(float))", "replace('float', 'double', count=3)",
             "cdef double* x = <double*>malloc(n * sizeof(double))\n"),
            ("for i from 0 <= i < n by 2:\n    g(n)", "replace('n', 'n - 1', count=2)",
             "for i from 0 <= i < n - 1 by 2:\n    g(n - 1)\n"),
            ("for i from 0 <= i < n:\n    pass", "replace('i', 'k', count=2)", "for k from 0 <= k < n:\n    pass\n"),
            ("cdef (int, Vec) a", "replace('Vec', 'Vec*')", "cdef (int, Vec*) a\n"),
            ("cdef Vec[int, Key*]* a", "replace('Key*', 'int')", "cdef Vec[int, int]* a\n"),
            ("cdef Vec[int, Key*]* a", "replace('Key', 'Other')", "cdef Vec[int, Other*]* a\n"),
            ("cdef unsigned int a = <unsigned int>b", "replace('unsigned int', 'size_t', count=2)",
             "cdef size_t a = <size_t>b\n"),
            ("cdef double[:, ::1] a = <double[:2, :3]>b", "replace('double', 'float', count=2)",
             "cdef float[:, ::1] a = <float[:2, :3]>b\n"),
            ("cdef int (*call)(Vec, int)", "replace('Vec', 'Vector')", "cdef int (*call)(Vector, int)\n"),
            ("x = new Vec[int](3)", "replace('Vec[int]', 'Other')", "x = new Other(3)\n"),
            ("print 'a', x", "replace('x', 'y')", "print 'a', y\n"),
            ("raise A, 'x'", "replace(\"'x'\", 'x')", "raise A, x\n"),
            ("cdef extern from 'a.h' nogil:\n    int a 'b'", "replace(\"'b'\", \"'c'\")",
             "cdef extern from 'a.h' nogil:\n    int a 'c'\n"),
            ("cdef extern from 'a.h':\n    int a 'b'", "replace_text('a.h', 'b.h')",
             "cdef extern from 'b.h':\n    int a 'b'\n"),
            ("ctypedef Vec* Pointer", "replace('Vec', 'Vector')", "ctypedef Vector* Pointer\n"),
            ("IF NAME == 'a':\n    x = 1", "replace('NAME', 'OTHER')", "IF OTHER == 'a':\n    x = 1\n"),
            ("DEF SIZE = N + 1", "replace('N', 'M')", "DEF SIZE = M + 1\n"),
        ],
    )  # fmt: skip
    def test_edits(self, original, edit, result):
        exactly(original, edit, result)

    def test_a_function(self):
        original = """
        cdef Vec f(Vec a, Vec[Vec]* b=<Vec*>0) except <Vec*>NULL:
            return a
        """
        exactly(
            original,
            "@modify\ncdef Vec f(Vec c): return c",
            """
            cdef Vec f(Vec c) except <Vec*>NULL:
                return c
            """,
        )
        assert "`Vec` is in the file 6 times" in refused(original, "replace('Vec', 'Vector')", cython=True)
        exactly(original, "replace('Vec', 'Vector', count=6)", text(original).replace("Vec", "Vector"))
        for code in "Vec a", "a", "Vec[Vec]* b", "Vec a, b":
            message = refused(original.replace("return a", "pass"), f"replace('{code}', 'c')", cython=True)
            assert f"`{code}` is not in the file. The header of `f` has it. Write the new header" in message

    def test_a_value_that_uses_the_old_one(self):
        exactly("x = g()\nh(x)", "x = <Vec*>x", "x = g()\nx = <Vec*>x\nh(x)\n")
        exactly("x = g()\nh(x)", "x = <Vec*>y", "x = <Vec*>y\nh(x)\n")

    def test_how_text_is_written_stays(self):
        same = """x = f"{a['b']}" f'\\x41' + c'\\x41' + b'\\xff' + u'\\xe9' + '\\xe9'\n"""
        exactly(same, "", same)

    @pytest.mark.parametrize(
        ("original", "edit", "result"),
        [
            ("print('error\\n')", "replace_text('error\\n', 'Error\\n')", "print('Error\\n')\n"),
            ("print('cannot load\\n')", "replace_text('cannot', \"can't\")", "print('can\\'t load\\n')\n"),
            ("x = 'path\\n'", "replace_text('path', 'C:\\\\temp')", "x = 'C:\\\\temp\\n'\n"),
            ("x = 'one\\two'", "replace_text('wo', '2')", "x = 'one\\t2'\n"),
            ("x = c'abc'", "replace_text('b', 'd')", "x = c'adc'\n"),
            ("x = b'ab\\xff'", "replace_text('b', 'd')", "x = b'ad\\xff'\n"),
            ("x = f'size {size}'", "replace_text('size', 'length')", "x = f'length {size}'\n"),
        ],
    )
    def test_replace_text(self, original, edit, result):
        exactly(original, edit, result)

    @pytest.mark.parametrize(
        ("original", "edit", "result"),
        [
            ("print(f'got {x}')", "replace('x', '<int>x')", "print(f'got {<int>x}')\n"),
            ("print(f'{flags:02x}')", "replace('flags', 'flags & 0xFF')", "print(f'{flags & 0xFF:02x}')\n"),
            ("a = b & 1\nprint(f'{b & 1:02x}')", "replace('b & 1', 'b', count=2)", "a = b\nprint(f'{b:02x}')\n"),
            ("print(f'{a[0xFF]:>{w & 0x0F}}')", "replace('0x0F', '15')", "print(f'{a[0xFF]:>{w & 15}}')\n"),
            ("print(f\"{d['é']}\")", "replace(\"d['é']\", 'e')", "print(f'{e}')\n"),
            ("print(f'''\n{a\n+ 0xFF}\n''')", "replace('a + 0xFF', 'b')", "print(f'\\n{b}\\n')\n"),
        ],
    )  # fmt: skip
    def test_the_code_in_a_formatted_string(self, original, edit, result):
        """It's found like other code, and can be Cython too."""
        exactly(original, edit, result)

    def test_a_formatted_string_that_cannot_be_read(self):
        original = "b = 1\nprint(f'{b !x}')\n"
        message = refused(original, "replace('b', 'c')", cython=True)
        assert "`b` is in line 2 too, and that can't be read here" in message
        message = refused(original.replace("b = 1", "a = 1"), "replace('b', 'c')", cython=True)
        assert "`b` is in line 2, and that can't be read here. Use replace() on all of the line" in message
        exactly(original, "replace(\"print(f'{b !x}')\", 'print(b)')", "b = 1\nprint(b)\n")

    def test_escapes(self):
        r"""`'\xe9'` and `'é'` aren't the same with an older `language_level`."""
        original = "a = '\\xe9'\nb = 'é'\n"
        exactly(original, "", original)
        exactly(original, "replace(\"'é'\", 'c')", original.replace("'é'", "c"))
        exactly(original, "replace(\"'\\\\351'\", 'c')", original.replace("'\\xe9'", "c"))

    def test_a_string_over_more_than_one_line(self):
        original = "def f(a):\n    x = '''one\n    two'''\n"
        exactly(original, "@modify\ndef f():\n    insert_line(3, 'g(x)')", original + "    g(x)\n")


class TestTypes:
    """A type is a tree like other code, so an edit can be about a part of it."""

    @pytest.mark.parametrize(
        ("original", "edit", "result"),
        [
            ("cdef unsigned char *f(unsigned char a): ...", "replace('unsigned char', 'char', count=2)",
             "cdef char * f(char a):\n    ...\n"),
            ("cdef const char *a", "replace('const char', 'char')", "cdef char * a\n"),
            ("cdef const unsigned char *a", "replace('unsigned char', 'char')", "cdef const char * a\n"),
            ("cdef unsigned char* a", "replace('unsigned char*', 'bytes')", "cdef bytes a\n"),
            ("cdef unsigned int a[3]", "replace('unsigned int', 'long')", "cdef long a[3]\n"),
            ("cdef unsigned int[:] a\ncdef unsigned int b", "replace('unsigned int', 'long', count=2)",
             "cdef long[:] a\ncdef long b\n"),
            ("cdef Vec[unsigned int*] a", "replace('unsigned int', 'long')", "cdef Vec[long*] a\n"),
            ("cdef const Vec[int] *a", "replace('Vec[int]', 'list')", "cdef const list * a\n"),
            ("cdef const struct S *a", "replace('struct S', 'T')", "cdef const T * a\n"),
            ("cdef extern int walk(Node*, int)", "replace('Node*', 'NodePtr')", "cdef extern int walk(NodePtr, int)\n"),
        ],
    )  # fmt: skip
    def test_parts(self, original, edit, result):
        exactly(original, edit, result)

    @pytest.mark.parametrize(
        ("original", "old", "result"),
        [
            ("cdef int **a", "int *", "cdef Vec* a\n"),
            ("cdef int ***a", "int **", "cdef Vec* a\n"),
            ("cdef const int * const * const a", "const int *", "cdef Vec const * const a\n"),
            ("cdef void f(int * restrict a, int *b[3])", "int *", "cdef void f(Vec restrict a, Vec b[3])\n"),
            ("cdef const unsigned int[:, ::1] a", "const unsigned int", "cdef Vec[:, ::1] a\n"),
            ("cdef (int *, int) a", "int *", "cdef (Vec, int) a\n"),
            ("cdef const (int *) a", "int *", "cdef const (Vec) a\n"),
            ("cdef void f((int *, int) a)", "int *", "cdef void f((Vec, int) a)\n"),
            ("x = <int *(*)(int **) except -1>y", "int *", "x = <Vec(*)(Vec*) except -1>y\n"),
            ("x = <int (__stdcall *)(int)>y", "int", "x = <Vec (__stdcall *)(Vec)>y\n"),
            ("x = f(sizeof(unsigned int[3]))", "unsigned int", "x = f(sizeof(Vec[3]))\n"),
        ],
    )
    def test_parts_of_parts(self, original, old, result):
        exactly(original, f"replace('{old}', 'Vec', count=None)", result)

    def test_the_parameters_of_a_function_pointer(self):
        original = "ctypedef void (*callback)(void* data, int (*other)(char* x, ...), ...)\ncdef void* handle\n"
        assert "`void*` is in the file 2 times" in refused(original, "replace('void*', 'Data*')", cython=True)
        result = original.replace("void*", "Data*").replace("char*", "bytes")
        exactly(original, "replace('void*', 'Data*', count=2)\nreplace('char*', 'bytes')", result)

    def test_buffers(self):
        original = "def f(np.ndarray[np.double_t, ndim=2] a):\n    return a\n"
        exactly(original, "replace('np.double_t', 'double')", original.replace("np.double_t", "double"))
        for type_ in "np.ndarray[np.double_t, ndim=2]", "object[int, ndim=2]", "unsigned int[N, mode='c']":
            original = f"def f({type_} a):\n    return a\n"
            exactly(original, f'replace("{type_}", "double[:, :]")', "def f(double[:, :] a):\n    return a\n")
        exactly("cdef object[int, ndim=2] a", "replace('int', 'long')", "cdef object[long, ndim=2] a\n")

    @pytest.mark.parametrize(
        ("original", "old"),
        [
            # That is a view of `const double`.
            ("cdef const double[:, :] a", "double[:, :]"),
            # And this points to a `const char`.
            ("cdef const char* a", "char*"),
            ("cdef char** a", "const char*"),
        ],
    )
    def test_what_is_no_part(self, original, old):
        assert f"`{old}` is not in the file" in refused(original, f"replace('{old}', 'x')", cython=True)

    def test_a_name_is_no_type(self):
        original = "cdef double f(double values[], double * more[3]):\n    return values[0] + more[0][0]\n"
        patch = "@modify\ncdef double f():\n    replace('values', 'self.values')\n    replace('more', 'self.more')"
        result = original.replace("return values", "return self.values").replace("+ more", "+ self.more")
        exactly(original, patch, result)
        message = refused("cdef int x", "replace('x', 'self.x')", cython=True)
        assert "`self.x` can't go where `x` is in `cdef int x`" in message


class TestDots:
    """A `...` stands for code that only Cython has too."""

    @pytest.mark.parametrize(
        ("original", "edit", "result"),
        [
            ("cdef Vec* a = new Vec(1)", "replace('new ...', 'NULL')", "cdef Vec* a = NULL\n"),
            ("include 'a.pxi'\nx = 1", "remove('include ...')", "x = 1\n"),
            ("cdef extern from 'a.h':\n    int f()\nx = 1", "remove('cdef extern from ...: ...')", "x = 1\n"),
            ("cdef class A(B, C):\n    cdef int x", "replace('cdef class A(...):', 'cdef class A(..., D):')",
             "cdef class A(B, C, D):\n    cdef int x\n"),
        ],
    )  # fmt: skip
    def test_edits(self, original, edit, result):
        exactly(original, edit, result)

    @pytest.mark.parametrize(
        ("original", "old"),
        [
            ("cdef class A(B): pass", "class A(...):"),
            ("cdef public class A(B) [object O, type T]: pass", "cdef public class A(...):"),
        ],
    )
    def test_the_rest_of_a_header(self, original, old):
        """The dots only stand for what is in their place."""
        message = refused(original, f"replace('{old}', 'class A:')", cython=True)
        assert f"`{old}` is not in the file. There is `{original.removesuffix(' pass')}` in line 1" in message

    def test_a_declaration_has_no_block(self):
        original = "cdef class A\n\ncdef class B:\n    cdef A a\n\ncdef class A(B):\n    cdef int x\n"
        message = refused(original, "remove('cdef class A: ...')", cython=True)
        assert "`cdef class A: ...` is not in the file. There is `cdef class A` in line 1" in message
        exactly(original, "remove('cdef class A(B): ...')", original.split("\ncdef class A(B)")[0])
        original = "cdef int f(int a)\ncdef int f(int a): return a\n"
        exactly(original, "remove('cdef int f(int a): ...')", "cdef int f(int a)\n")

    def test_parameters(self):
        for header in "def f(...):", "cdef int f(...):":
            message = refused("def f(a): return a", f"@modify\n{header}\n    return 1", cython=True)
            assert "patch.py:2: can't be read as Cython: invalid syntax. A `...` can't be the parameters" in message
            assert "To keep them, write just `()`" in message
        # In C it says that there can be more of them.
        original = "cdef extern from 'a.h':\n    int f(...)\n    int g(int a, ...)\n"
        exactly(original, "cdef extern from 'a.h':\n    long f(...)", original.replace("int f", "long f"))


class TestEnums:
    ORIGINAL = "cdef enum Flag:\n    A = 1\n    B\n    C = A + 1\n"

    @pytest.mark.parametrize(
        ("patch", "result"),
        [
            ("remove('A = 1')", "    B\n    C = A + 1\n"),
            ("remove('B')", "    A = 1\n    C = A + 1\n"),
            ("replace('B', 'B = 3')", "    A = 1\n    B = 3\n    C = A + 1\n"),
            ("insert_after('B', 'D')", "    A = 1\n    B\n    D\n    C = A + 1\n"),
            ("insert_line(1, 'D = 0')", "    D = 0\n    A = 1\n    B\n    C = A + 1\n"),
            ("replace_line(2, 'D')", "    A = 1\n    D\n    C = A + 1\n"),
            ("replace('A', 'E', count=2)", "    E = 1\n    B\n    C = E + 1\n"),
            ("B = 5", "    A = 1\n    B = 5\n    C = A + 1\n"),
            ("A", "    A = 1\n    B\n    C = A + 1\n"),
            ("D", "    A = 1\n    B\n    C = A + 1\n    D\n"),
        ],
    )
    def test_items(self, patch, result):
        exactly(self.ORIGINAL, f"@merge\ncdef enum Flag:\n    {patch}", "cdef enum Flag:\n" + result)

    def test_in_an_extern_block(self):
        original = "cdef extern from 'a.h':\n\n    cdef enum Flag:\n        A = 1\n        B\n"
        patch = "cdef extern from 'a.h':\n    @merge\n    cdef enum Flag:\n        remove('A = 1')\n        B = 2"
        exactly(original, patch, "cdef extern from 'a.h':\n\n    cdef enum Flag:\n        B = 2\n")

    def test_the_name_in_c_stays(self):
        original = "cdef extern from 'a.h':\n    enum:\n        A 'LIB_A'\n        B 'LIB_B'\n    int c 'LIB_C'\n"
        patch = "cdef extern from 'a.h':\n    enum:\n        A\n        D\n    long c"
        exactly(original, patch, original.replace("'LIB_A'\n", "'LIB_A'\n        D\n").replace("int c", "long c"))
        exactly(original, "cdef extern from 'a.h':\n    int c 'c2'", original.replace("LIB_C", "c2"))

    def test_the_kind_stays(self):
        original = "cpdef enum class Color(int):\n    RED\n"
        exactly(original, "@merge\ncpdef enum Color:\n    BLUE", f"{original}    BLUE\n")
        result = "cpdef enum class Color:\n    RED\n"
        exactly("cdef enum Color:\n    RED\n", "@merge\ncpdef enum class Color: ...", result)


class TestHeaders:
    @pytest.mark.parametrize(
        ("original", "patch", "result"),
        [
            ("cdef int f(int a) except -1", "cdef int f() nogil", "cdef int f(int a) except -1 nogil"),
            ("cdef int f(int a) except -1", "cdef int f() except? -2", "cdef int f(int a) except? -2"),
            ("cdef int f(int a) except -1", "cdef int f() noexcept", "cdef int f(int a) noexcept"),
            ("cdef int f(int a) nogil", "cdef int f() except -1", "cdef int f(int a) except -1 nogil"),
            ("cdef int f(int a) except -1 nogil", "cdef long f()", "cdef long f(int a) except -1 nogil"),
            ("cdef int f(int a) nogil", "cdef int f() with gil", "cdef int f(int a) with gil"),
            ("cdef inline int f(int a)", "cpdef f()", "cpdef inline int f(int a)"),
            ("cdef int f(int a)", "cdef public api f()", "cdef public api int f(int a)"),
            ("cpdef int f(int a)", "cdef Vec* f(long a, int b)", "cdef Vec* f(long a, int b)"),
            ("cdef int f(int a) except +", "cdef int f(int a, int b=2)", "cdef int f(int a, int b=2) except +"),
            ("cdef int f(int a) except +", "cdef int f() except +raise_it nogil",
             "cdef int f(int a) except +raise_it nogil"),
            ("cdef void f(int a) except * nogil", "cdef void f() noexcept", "cdef void f(int a) noexcept nogil"),
            ("cdef int f(int a) except + nogil", "cdef int f() except *", "cdef int f(int a) except * nogil"),
            ("cdef int f(int a) except +* with gil", "cdef int f() except +", "cdef int f(int a) except + with gil"),
        ],
    )  # fmt: skip
    def test_what_a_header_leaves_out_stays(self, original, patch, result):
        body = ":\n    return a\n"
        exactly(original + body, f"@modify\n{patch}: ...", result + body)

    def test_classes(self):
        original = "cdef public class K [object O, type T]:\n    cdef int a\n"
        result = "cdef public class K(Base) [object O, type T]:\n    cdef int a\n"
        exactly(original, "@merge\ncdef class K(Base): ...", result)
        exactly(result, "@merge\ncdef class K(Other): ...", result.replace("Base", "Other"))

    def test_operators(self):
        """The sign is a part of the name."""
        original = "cdef extern from 'v.h':\n\n    cppclass Vec:\n        double& operator[](size_t)\n"
        merge = "cdef extern from 'v.h':\n    @merge\n    cppclass Vec:\n        "
        exactly(original, f"{merge}bint operator==(Vec&)", f"{original}        bint operator==(Vec&)\n")
        exactly(original, f"{merge}float& operator[](size_t)", original.replace("double", "float"))
        message = refused(original, f"{merge}@remove\n        bint operator==()", cython=True)
        assert "there is no `operator==`" in message

    def test_the_code_of_an_extern_block(self):
        """That isn't a docstring, it goes into the C file."""
        code = '"""\n    static int b(void) { return 1; }\n    """'
        original = "cdef extern from *:\n    int a()\n"
        result = f"cdef extern from *:\n    {code}\n    int a()\n    int b()\n"
        exactly(original, f"cdef extern from *:\n    {code}\n    int b()\n", result)
        exactly(result, f"cdef extern from *:\n    {code.replace('1', '2')}\n", result.replace("1", "2"))
        # a block with other code is one more
        other = f"cdef extern from *:\n    {code.replace('b', 'c')}\n    int c()\n"
        message = refused(result, other, cython=True)
        assert "patch.py:1: the C code of `cdef extern from *:` in line 1 has `b` in it, and the one in the" in message
        exactly(result, f"insert_after('cdef extern from *: ...', {other!r})", result + other)
        both = code.replace("{ return 1; }", "{ return 1; }\n    static int c(void) { return 2; }")
        added = f"cdef extern from *:\n    {both}\n    int c()\n"
        exactly(result, added, result.replace(code, both) + "    int c()\n")


def test_settings():
    """The comments that tell Cython something are merged too."""
    original = "# cython: language_level=3, boundscheck=True\n# a\nx = 1\n"
    result = "# cython: language_level=3, boundscheck=False\n# a\nx = 1\n"
    exactly(original, "# b\n# cython: boundscheck=False", result)
    exactly(result, "# cython: boundscheck=False, language_level=3\n", result)
    more = "# distutils: libraries = a, b\n# distutils: language = c++\nx = 2\n"
    result = result.replace("x = 1\n", f"# cython: wraparound=False\n{more}")
    exactly(original, f"#cython:wraparound=False,boundscheck=False\n{more}", result)
    exactly("x = 1", "'''About it.'''\n# cython: boundscheck=False\nx = 2", "# cython: boundscheck=False\nx = 2\n")
    # Cython can compile a `.py` too.
    assert patched("# cython: annotate=1\nx = 1", "# cython: annotate=2") == "# cython: annotate=2\nx = 1\n"


class TestOrder:
    """What is found by its name can be anywhere in a patch."""

    def test_types(self):
        original = "cdef class Vec:\n    cdef int a\n\ncdef int f(Vec v):\n    return 1\n"
        patch = "@override\ncdef int f(Vec v):\n    return 2\n@merge\ncdef class Vec:\n    cdef int b\n"
        result = "cdef class Vec:\n    cdef int a\n    cdef int b\n\ncdef int f(Vec v):\n    return 2\n"
        exactly(original, patch, result)

    def test_a_new_function_goes_below_its_types(self):
        original = "ctypedef unsigned int uint\n\ncdef int f(uint v):\n    return 1\n"
        patch = "cdef int g(uint v):\n    return 2\nctypedef unsigned long uint"
        result = "ctypedef unsigned long uint\n\ncdef int g(uint v):\n    return 2\n"
        exactly(original, patch, result + original.split("uint\n", 1)[1])

    def test_a_new_cimport_goes_above_what_needs_it(self):
        original = "cdef class A:\n    cdef int x\nfrom cpython.ref cimport PyObject\n"
        patch = "from libc.stdint cimport int8_t\n@merge\ncdef class A:\n    cdef int8_t t"
        result = original.replace("int x\n", "int x\n    cdef int8_t t\n")
        exactly(original, patch, f"from libc.stdint cimport int8_t\n\n{result}")

    def test_an_include_can_set_every_name(self):
        """So new code goes below it, like below an `import *`."""
        original = "import a\ninclude 'a.pxi'\ny = 1\n"
        exactly(original, "import a\nx = g()", "import a\ninclude 'a.pxi'\nx = g()\ny = 1\n")
        original = "def f(): return 1\ninclude 'a.pxi'\ny = 1\n"
        result = "\ndef f():\n    return 1\ninclude 'a.pxi'\ny = 1\nx = g()\n"
        exactly(original, "x = g()", result)

    def test_a_declaration_goes_above_what_uses_it(self):
        original = "def f(n):\n    for i in range(n):\n        a(i)\n"
        exactly(original, "@modify\ndef f():\n    cdef int i", original.replace("    for", "    cdef int i\n    for"))

    @pytest.mark.parametrize(
        ("original", "patch", "result"),
        [
            # a C function can set what it gets with an `&`
            ("cdef int a\nstart(&a)\nuse(a)", "a = 2", "cdef int a\nstart(&a)\na = 2\nuse(a)"),
            ("cdef int a\ncdef int b\nread(x, &a, &b)\ny = 1", "c = a * b\ny = ...",
             "cdef int a\ncdef int b\nread(x, &a, &b)\nc = a * b\ny = 1"),
            # what is declared has a value, but it's better to set it first
            ("cdef int a\nx = 1\nuse(a)", "a = 2", "cdef int a\na = 2\nx = 1\nuse(a)"),
            ("cdef int a\nx = 1\nuse(a)", "use(a)\na = 2", "cdef int a\nx = 1\nuse(a)\na = 2"),
            # these are constants too
            ("import a\nx = 1", "cdef int b = <int>100\ncdef char* c = NULL",
             "import a\ncdef int b = <int>100\ncdef char* c = NULL\nx = 1"),
            ("import a\nx = 1", "cdef:\n    int b = 100", "import a\ncdef:\n    int b = 100\nx = 1"),
            # the items of an enum are names of the file
            ("import a\nx = 1\ncdef enum E:\n    BIG = 4\ny = 2", "cdef int t[BIG]",
             "import a\nx = 1\n\ncdef enum E:\n    BIG = 4\ny = 2\ncdef int t[BIG]"),
            ("import a\nx = 1", "cdef int t[BIG]\ncdef enum E:\n    BIG = 4",
             "import a\nx = 1\n\ncdef enum E:\n    BIG = 4\ncdef int t[BIG]"),
        ],
    )  # fmt: skip
    def test_values(self, original, patch, result):
        exactly(f"{original}\n", patch, f"{result}\n")

    @pytest.mark.parametrize(
        ("original", "patch", "result"),
        [
            ("def f(a): pass\ndef g(a): pass", "ctypedef char T\n@modify\ndef g(T a): ...\n@modify\ndef f(T a): ...",
             "ctypedef char T\n\ndef f(T a): pass\n\ndef g(T a): pass"),
            ("import a\ndef f(): pass\nx = f()\ncdef extern from 'a.h':\n    ctypedef int T\ny = 1",
             "@override\ndef f(): return b\ncdef T b = 5",
             "import a\ndef f(): return b\nx = f()\ncdef extern from 'a.h':\n    ctypedef int T\ncdef T b = 5\ny = 1"),
            ("cdef class A:\n    def __cinit__(self): f(b)\nx = 1\ny = A()", "b = g()",
             "cdef class A:\n    def __cinit__(self): f(b)\nx = 1\nb = g()\ny = A()"),
            # Cython only knows a `DEF` from there on, also in functions.
            ("def f(): return 1\ndef g(): return 2",
             "DEF N = 8\n@override\ndef g(): return N\n@override\ndef f(): return N",
             "DEF N = 8\ndef f(): return N\ndef g(): return N"),
            # A call sets it.
            ("cdef int n\ndef f():\n    global n\n    n = 2\ndef g(): return 1\nf()\nx = 1",
             "@override\ndef g(): return 2\nn = 3",
             "cdef int n\ndef f():\n    global n\n    n = 2\ndef g(): return 2\nf()\nn = 3\nx = 1"),
        ],
    )  # fmt: skip
    def test_above_what_needs_it(self, original, patch, result):
        """But not above what it needs itself."""
        assert patched(original, patch, cython=True) == patch_source(result, "", cython=True)

    @pytest.mark.parametrize(
        ("code", "new", "result"),
        [
            ("int a|start()\na = f(x)\nuse(a)", "start()\nlog(a)", "start()\na = f(x)\nlog(a)\nuse(a)"),
            ("int a|start()\nif x:\n    a = 1\nuse(a)", "start()\nlog(a)", "start()\nif x:\n    a = 1\nlog(a)\nuse(a)"),
            ("int a|x = 1\nread(&a)\nuse(a)", "a = 2", "x = 1\nread(&a)\na = 2\nuse(a)"),
            ("int a|x = 1\nuse(a)", "a = 2\n...", "a = 2\nx = 1\nuse(a)"),
            ("int a|x = 1\nuse(a)", "a = 2", None),
        ],
    )  # fmt: skip
    def test_a_variable_without_a_value(self, code, new, result):
        """It's the same if it's in a ``cdef:`` block. That it is declared there doesn't give it a value."""
        declared, body = code.split("|")
        for start in f"cdef {declared}", f"cdef:\n    {declared}\n    int b":
            original, patch = (in_function(part) for part in (f"{start}\n{body}", new))
            if result:
                exactly(original, f"@modify\n{patch}", in_function(f"{start}\n{result}") + "\n")
            else:
                said = refused(original, f"@modify\n{patch}", cython=True)
                assert f"`a` is used in line {original.count(chr(10)) + 1}, so it isn't clear where this goes" in said

    def test_a_variable_of_a_file_without_a_value(self):
        for start in "cdef int a", "cdef:\n    int a\n    int b":
            exactly(f"import c\n{start}\nx = 1\nuse(a)\n", "a = 2", f"import c\n{start}\na = 2\nx = 1\nuse(a)\n")
        # these have a value from C
        for start in "cdef extern from 'a.h':\n    int a", "cdef enum:\n    a":
            exactly(f"import c\nx = 1\n{start}\ny = 1\n", "y = ...\nz = a", f"import c\nx = 1\n{start}\ny = 1\nz = a\n")

    @pytest.mark.parametrize(
        ("declared", "fill"),
        [
            ("cdef int a[2]", "a[0] = 1\na[1] = 2"),
            ("cdef struct P:\n    int x\ncdef P a", "a.x = 1"),
            ("from libcpp.vector cimport vector\ncdef vector[int] a", "a.push_back(1)"),
        ],
    )
    def test_what_is_filled_part_by_part(self, declared, fill):
        """All of a new value goes below that, or else the parts of the old one would stay."""
        original = f"{written(declared)}{fill}\n"
        exactly(f"{original}x = 1\n", "a = b.c()", f"{original}a = b.c()\nx = 1\n")

    def test_a_c_variable_in_a_function(self):
        original = "from a cimport p\ncdef int a\ncdef char b[9]\ndef f(x):\n    p(&a, b)\n    return a, b\n"
        for new in "int a", "char b[9]":  # the call sets the first one, and there is always room for the other one
            result = original.replace("    p(", f"    cdef {new}\n    p(")
            exactly(original, f"@modify\ndef f(x):\n    cdef {new}", patch_source(result, "", cython=True))
        message = refused(original.replace("&a", "a"), "@modify\ndef f(x):\n    cdef int a", cython=True)
        assert "patch.py:3: with this patch, `a` is a name of `f` itself, and line 5 uses it" in message

    def test_new_code_can_use_what_is_declared(self):
        """That a variable is declared doesn't run, so it can be above code that has to be the first."""
        original = "cdef int f(int n):\n    cdef int i\n    cdef int k = 0\n    for i in range(n):\n        k += i\n"
        new = "    for i in range(3):\n        g(i)\n"
        result = original.replace("    cdef int k", f"{new}    cdef int k")
        exactly(original, f"@modify\ncdef int f():\n{new}    ...", result)


class TestDeclarations:
    """A C variable or type can only be declared once."""

    @pytest.mark.parametrize(
        ("original", "patch", "lines"),
        [
            ("cdef class C:\n    cdef:\n        int a", "@merge\ncdef class C:\n    cdef int b\n    cdef a", (4, 3)),
            ("cdef int a", "cdef:\n    long a", (2, 1)),
            ("def f():\n    cdef:\n        int a\n    a = 1", "@modify\ndef f():\n    cdef int a = 5", (3, 3)),
            ("def f():\n    cdef:\n        int a\n    a = 1",
             "@modify\ndef f():\n    insert_before('a = 1', 'cdef int a')", (3, 3)),
            ("cdef extern from 'a.h':\n    ctypedef int a", "ctypedef char a", (1, 2)),
            ("IF X:\n    cdef int a", "cdef long a", (1, 2)),
        ],
    )  # fmt: skip
    def test_in_another_block(self, original, patch, lines):
        message = f"patch.py:{lines[0]}: `a` is declared already, in line {lines[1]}. Write it in the same block in"
        assert message in refused(original, patch, cython=True)

    def test_a_type_is_never_in_vain(self):
        original = "cdef f():\n    cdef A a = None\n    cdef int b\n    a = c()\n    b = 1\n"
        for old, new in ("A a", "B a"), ("int b", "long b"), ("int b", "long b = 2"):
            exactly(original, f"@modify\ncdef f():\n    cdef {new}", original.replace(old, new))
        message = refused(original, "@modify\ncdef f():\n    cdef A a = d", cython=True)
        assert "`a` is set again by `a = c()` in line 4, before anything uses it. Change it there too" in message

    def test_in_the_same_block(self):
        patch = "cdef:\n    long a\n    int c"
        exactly("cdef:\n    int a\n    int b", patch, "cdef:\n    long a\n    int c\n    int b\n")

    def test_in_blocks_that_can_both_have_it(self):
        original = "IF X:\n    cdef int a\n"
        exactly(original, "IF X: ...\nELSE:\n    cdef long a", f"{original}ELSE:\n    cdef long a\n")
        original = "cdef extern from 'a.h':\n    int a\n"
        patch = "cdef extern from 'b.h':\n    int a\n"
        exactly(original, patch, original + patch)

    def test_a_function_in_a_block(self):
        original = "cdef class C:\n    cdef:\n        int f(self, a):\n            return 1\n"
        patch = "@merge\ncdef class C:\n    cdef int f(self, a):\n        return 2"
        result = "cdef class C:\n    cdef:\n\n        cdef int f(self, a):\n            return 2\n"
        exactly(original, patch, result)

    @pytest.mark.parametrize("block", ["cdef extern from 'a.h'", "@modify\ncdef struct S", "cdef"])
    @pytest.mark.parametrize("edit", ["remove(f)", "remove(int f(int a))", "rename(g)"])
    def test_an_edit_without_quotes(self, block, edit):
        """In these blocks that looks like a declaration."""
        original = f"{block.removeprefix('@modify')}:\n    int f(int a)"
        message = refused(original, f"{block}:\n    {edit}", cython=True)
        assert f"{edit.split('(')[0]}() needs plain strings and numbers" in message

    def test_a_c_function_with_the_name_of_an_edit(self):
        original = "cdef extern from 'stdio.h':\n    int remove(char* path)\n    int rename(char*, char*)\n"
        patch = "cdef extern from 'stdio.h':\n    int rename(const char*, const char*)"
        exactly(original, patch, original.replace("(char*, char*)", "(const char*, const char*)"))


class TestLines:
    def test_a_declaration_over_more_than_one_line(self):
        original = "cdef int f(int a,\n           int b)\ncdef int g(int a)\n"
        for edit in "replace_line(2, 'cdef long g(long a)')", "insert_line(2, 'cdef long g(long a)')":
            assert "no statement starts in line 2 of the file: `int b)`" in refused(original, edit, cython=True)
        result = "cdef int f(int a, int b)\ncdef long g(long a)\n"
        exactly(original, "replace_line(3, 'cdef long g(long a)')", result)

    @pytest.mark.parametrize("after", ["", " nogil", " except -1", " except? NULL nogil", " except *", " noexcept"])
    def test_a_cast_to_a_function_pointer(self, after):
        code = f"x = <int (*)(void *){after}>y\n"
        exactly("a = 1\n", f"a = 1\n{code}", f"a = 1\n{code}")

    def test_a_function_pointer(self):
        original = "cdef struct S:\n    int a\n"
        patch = "@merge\ncdef struct S:\n    insert_line(1, 'int (*n)(int)')"
        exactly(original, patch, "cdef struct S:\n    int (*n)(int)\n    int a\n")

    def test_fused_types(self):
        original = "ctypedef fused number:\n    int\n    unsigned int\n"
        merge = "@merge\nctypedef fused number:\n    "
        exactly(original, f"{merge}remove('unsigned int')", "ctypedef fused number:\n    int\n")
        result = original.replace("unsigned int", "unsigned long")
        exactly(original, f"{merge}replace('unsigned int', 'unsigned long')", result)
        exactly(original, f"{merge}insert_line(1, 'float')", original.replace(":\n", ":\n    float\n"))


class TestRefused:
    @pytest.mark.parametrize(
        ("patch", "message"),
        [
            ("cdef int f(:", "patch.py:1: can't be read as Cython: this '(' is never closed"),
            ("x = 1\nif x = 1:\n    pass", "patch.py:2: can't be read as Cython: invalid syntax"),
            ("@remove\ncdef int x", "patch.py:2: can't be read as Cython: "),
            ("@override\ncdef int a_open(int a): return 1",
             "there is no `a_open` in the file, just one without a body in line 9"),
            ("@modify\ncdef int nothing(int a): ...", "patch.py:2: there is no `nothing` in the file"),
            ("insert_after('cdef int helper(int a) nogil', 'x y z')",
             "patch.py: the patched file isn't valid, invalid syntax: `x y z`"),
            ("replace('int a', 'long a')",
             "patch.py:1: `int a` is not in the file. The header of `helper` has it. Write the new header"),
            ("@modify\ncdef helper():\n    remove('a is None')", "patch.py:3: `a is None` is not in `helper`"),
            ("@modify\ncdef helper():\n    remove('# a note:')", "patch.py:3: `# a note:` is not in `helper`"),
        ],
    )  # fmt: skip
    def test_messages(self, patch, message):
        assert message in refused(ORIGINAL, patch, cython=True)


class TestMessagesOfEdits:
    @pytest.mark.parametrize(
        ("original", "edit", "message"),
        [
            # Code that can't be read isn't just "not in the file".
            ("if x:\n    y = 1", "replace('if x', 'if z')", "can't read `if z`: expected ':'"),
            ("if x:\n    y = 1", "remove('if x')", "can't read `if x`: expected ':'"),
            ("cdef enum:\n    A = 1", "replace('if x', 'C')", "can't read `if x`: expected ':'"),
            ("x = f(1, 2)", "remove('x = f(1 2)')", "can't read `x = f(1 2)`: invalid syntax. Perhaps you forgot"),
            ("x = 1", "replace('1', 'f(1 2)')", "can't read `f(1 2)`: invalid syntax. Perhaps you forgot a comma?"),
            ("x = 1", "insert_line(1, 'y = f(1 2)')", "can't read `y = f(1 2)`: invalid syntax. Perhaps you forgot"),
            ("x = 1", "remove(':')", "can't read `:`: invalid syntax"),
            ("x = 1", "remove('::1')", "can't read `::1`: invalid syntax"),
            ("cdef string s", "replace('cdef string s', 'cdef std::string s')", "can't read `cdef std::string s`: "),
            # It is in there, but not as something that can be found.
            ("cdef inline int f(): pass", "remove('inline')",
             "`inline` is not in the file. It's a part of line 1 that can't be changed alone. Write more of the code"),
            ("x = 1\ndef f(A a not None): pass", "remove('not None')",
             "`not None` is not in the file. It's a part of line 2 that can't be changed alone"),
        ],
    )  # fmt: skip
    def test_code_that_is_not_found(self, original, edit, message):
        assert f"patch.py:1: {message}" in refused(original, edit, cython=True)

    @pytest.mark.parametrize(
        "code", ["cdef extern from 'a.h':\n    int f()", "cdef int x", "ctypedef int T", "cdef:\n    int x"]
    )
    def test_a_marker_above_other_code(self, code):
        message = "patch.py:2: can't be read as Cython: invalid syntax. Only a function or class can have a decorator"
        assert message in refused(code, f"@remove\n{code}", cython=True)


def test_new_text_stays_in_its_string():
    original = "a = '\\n'\nb = 'x\\n'\nc = b'x\\xff'\nd = c\"x'\""
    result = "a = '\\n'\nb = 'x\\'; c = \\'\\n'\nc = b'x\\'; c = \\'\\xff'\nd = c'x\\'; c = \\'\\''"
    check(original, "replace_text('x', \"x'; c = '\", count=3)", result)
    assert "`é` can't be in `b'x'`, only ASCII characters can" in refused("b'x'", "replace_text('x', 'é')", cython=True)


def test_what_cannot_be_read_stays_as_it_is():
    """An original can have anything in it, like the ``print`` of Python 2 or a template."""
    original = "x = `y`\nprint 'a', x\nif x <> 1:\n    y = 1\n@z\nwhat is this\ny = 2\n"
    result = "x = `y`\nprint 'a', x\nif x <> 1:\n    y = 1\n@z\nwhat is this\ny = 3\na = 1\n"
    assert patched(original, "y = 3\na = 1", cython=True) == result


def test_edits_of_what_cannot_be_read():
    original = "{{for i in x}}\ncdef int {{i}}\n{{endfor}}\ny = 1\n"
    edit = "replace('cdef int {{i}}', 'cdef long {{i}}')"
    exactly(original, f"{edit}\ny = 2", original.replace("int", "long").replace("1", "2"))
    assert "`cdef int {{i}}` is not in the file" in refused(original.replace("int", "char"), edit, cython=True)
    assert "can't read `{{y}} = 1`" in refused("y = 1", "replace('y = 1', '{{y}} = 1')", cython=True)
    exactly("print a\nprint a, b", "replace('print a', 'print(a)')", "print(a)\nprint a, b\n")


@pytest.mark.parametrize("cython", [True, False])
@pytest.mark.parametrize("end", ["\r\n", "\r"])
def test_other_line_ends(end, cython):
    original = "\ufeffif a:\n\tif b:\n\t\tx = 1\n\t\ty = 1\n".replace("\n", end)
    patch = "\ufeffif a:\n\tif b:\n\t\tx = 2\n".replace("\n", end)
    result = "if a:\n    if b:\n        x = 2\n        y = 1\n"
    assert patch_source(original, patch, cython=cython) == result


def test_python_is_cython_too():
    code = "x = a << b >> c\ny = [lambda *, a=1: a]\nz = a < b > c\nprint(-1 ** 2, *a, **b)\nw = a[b](c)[d:e]\n"
    assert patched(code, "", cython=True) == code
