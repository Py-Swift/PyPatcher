# PyPatcher

Patches Python and Cython libraries with files that look like the code they patch. It is made for changing a library right before you build a wheel from it.

A patch file has the same name as the file it is for. It only has what should be different, and it says by name what that is about: this function, that class, the `if` with this test. So it keeps working when the library moves its code around, where a `.patch` file would not.

## Example

Original, `the_lib/abc.py`:

```py
def mod_func():
    a = 1
    b = 2
    return a + b

def deprecated_func():
    ...

class ABC:

    def base_function(self):
        ...
```

Patch, `patches/the_lib/abc.py`:

```py
from py_patcher import *
import os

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
```

Result:

```py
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
```

## Using it

It needs Python 3.11 or newer, and nothing else.

```sh
pip install git+https://github.com/Py-Swift/PyPatcher
```

The folder with the patches has the same layout as the one with the library:

```sh
pypatcher patches the_lib-1.0 --in-place   # change the files in the_lib-1.0
pypatcher patches the_lib-1.0 -o build     # or make a patched copy of it in build
```

With `-o` you get the whole library, and `the_lib-1.0` stays as it was. So you can make the wheel from the copy: `pip wheel ./build`. After you have changed a patch, run the same two commands again.

If one of the patches doesn't fit, no file is changed and you get a list of what is wrong. The exit code is 1 then.

With [uv](https://docs.astral.sh/uv/) you don't have to install it first:

```sh
uvx --from git+https://github.com/Py-Swift/PyPatcher pypatcher patches the_lib-1.0 --in-place
```

From Python:

```py
from py_patcher import PatchError, patch_folder, patch_source

patch_folder("patches", "the_lib-1.0", "the_lib-1.0")
code = patch_source(original, patch)  # with cython=True for the code of a .pyx
```

Both files are read into a syntax tree, the tree of the original is changed, and the new file is written from that. Patch files are never run. The comments and the formatting of a patched file are gone, except for the comments above its first statement, like `#!/usr/bin/env python`.

## Functions and classes

| Marker | What it does | Stops if |
|---|---|---|
| `@override` | replaces the function or class, with its decorators | it isn't there |
| `@add` | adds it | it is there already |
| `@remove` | deletes it, a property together with its setter | it isn't there |
| `@merge`, `@modify` | puts what is in the patch into it | it isn't there |
| none | replaces a function, or adds what isn't there | it is a class that is there already |

`@merge` and `@modify` are the same. The first one reads better on a class, the second one on a function.

With these two, what you leave out of a header stays as it is. With `def f():` the function keeps its parameters, its return type and its decorators, and with `class X:` the class keeps its bases. What you write replaces that, but a `...` in it is what is there now: `class X(..., Mixin):` adds one more base. If you write parameters, write all of them, also `self`, because the others are gone then. `def f(a, b=..., c=2):` keeps the default of `b`. `@override` and a function without a marker take all of the header from the patch.

Functions and classes are found by their name, also in an `if` or `try` around them. Their order in the patch doesn't matter. If more functions have the same name, like the setter of a property, write the decorator too: `@x.setter`.

## Variables and constants

These need no marker. Write them the way that the file has them.

Original:

```py
import os

TIMEOUT = 10
FORMATS = ["png", "jpg"]
USE_GL = os.name != "nt"

class Image:
    quality = 75
```

Patch:

```py
DEBUG = False
TIMEOUT = 60
FORMATS += ["webp"]
remove("USE_GL = ...")

@merge
class Image:
    quality = 90
    lossless = False
```

Result:

```py
import os

DEBUG = False
TIMEOUT = 60
FORMATS = ["png", "jpg"]
FORMATS += ["webp"]

class Image:
    quality = 90
    lossless = False
```

- `TIMEOUT = 60` replaces the value where the file sets it. If the file doesn't set it, it is added. If you want an error then, write `replace("TIMEOUT = ...", "TIMEOUT = 60")`.
- A new constant goes below the imports at the start of the file, so all of the code can use it. That is a value without a call in it, made of literals, imported names and other new constants.
- Any other new variable, like `PATTERN = re.compile("a+")`, goes to the end of the file, or above the first code that needs it when the file is imported.

## The code in them

The code in a merged class or function, and the code outside of all functions and classes, is merged statement by statement:

| In the patch | What happens |
|---|---|
| `import os`, `from a import b` | is added if the file doesn't have it |
| `x = 1`, `self.x = 1`, `options["x"] = 1` | replaces the value where that is set, or is added |
| `if a:`, `elif a:`, `for …:`, `while …:`, `with …:`, `match …:` | is merged with the block that has the same header, or is added |
| `try:` | the same, but only with a `...`, an edit or a marker in it, because a `try` has no header to know it by. Without those, it is one more `try` |
| `return x` | replaces the `return` at the end of the block |
| other statements | are added if they aren't there |
| `...` | is all of the code that is there now |

Original:

```py
def load(path):
    config = read(path)
    if config.debug:
        print(path)
    elif config.quiet:
        mute()
    return config
```

Patch:

```py
@modify
def load(path, debug=False):
    config = ...
    config.debug = debug
    if config.quiet:
        config.level = 0
        ...
    return Config(config)
```

Result:

```py
def load(path, debug=False):
    config = read(path)
    config.debug = debug
    if config.debug:
        print(path)
    elif config.quiet:
        config.level = 0
        mute()
    return Config(config)
```

### Where new code goes

Write a patch in the same order as the file. New code goes right below the code that is above it in the patch. If the file has nothing of that, it goes right above the code that is below it in the patch. If the patch has nothing of the file around it:

- `config.debug = True` and `LIBS += ["x"]` go right below the lines that set `config` and `LIBS`.
- A new constant of the file, like `DEBUG = True` or `SEP = os.sep`, goes below the imports at the start.
- Everything else goes to the end, but above a last `return` and above `if __name__ == "__main__":`. That includes a call like `LIBS.append("x")`, and in a `setup.py` the end is below `setup()`. So write `LIBS += ["x"]` there.

A new import goes below the imports at the start, unless the patch has other code above it. A new C variable goes to the start of its function. New code always stays below what it needs, like an import or the line that sets a name, and above the code that needs it. If the file sets the same name again before anything could use it, you get an error, because the new code would do nothing.

So to put something in a certain place, write the line next to it in the patch too. It doesn't have to be complete: `config = ...`, `run(...)` and `if a: ...` stand for what the file has there. An import or a `global` that the file has works too. To put something at the start or the end of a function, write it above or below a `...`.

If the file has the same line more than once, the lines around it tell which one you mean. For an `if` or a loop, the code in it tells that too. If that line is in an `if` or a loop itself, write the block around it in the patch too.

## Edits

These change a part of a statement, or code that you don't want to repeat. They work on everything in the function, class or block that you write them in. At the top level, that is the whole file.

| Edit | What it does |
|---|---|
| `replace(old, new)` | puts other code in the place of some code |
| `remove(old)` | deletes code |
| `insert_before(old, new)`, `insert_after(old, new)` | puts new code next to some code |
| `replace_text(old, new)` | changes text in strings |
| `rename(name)` | gives the function or class that it is in another name, but doesn't change the code that uses it |
| `replace_line(line, code)` | replaces the statement in a line |
| `insert_line(line, code)` | puts code above a line |

Original:

```py
class Button(Widget):

    def __init__(self, **kwargs):
        super().__init__(size=(10, 10), text="", **kwargs)
        self.bind(on_press=self.press, state=self.update)

    def update(self, button, state):
        if state == "down" and self.is_visible():
            self.color = theme.get("down", default="red")
```

Patch:

```py
@merge
class Button:

    @modify
    def __init__():
        replace("size=(10, 10)", "size_hint=(1, 1)")
        remove("state=self.update")

    @modify
    def update():
        rename("on_state")
        replace('state == "down"', "state")
        replace("theme.get(..., default='red')", "colors.get(...)")
```

Result:

```py
class Button(Widget):

    def __init__(self, **kwargs):
        super().__init__(size_hint=(1, 1), text="", **kwargs)
        self.bind(on_press=self.press)

    def on_state(self, button, state):
        if state and self.is_visible():
            self.color = colors.get("down")
```

- `old` can be statements, an expression, a `name=value` argument, an item of a list or a dict, a decorator, or just a header like `if a:`. With a header, the code under it stays. For one name of an import, write `remove("from subprocess import PIPE")`.
- It is compared as code, so quotes, spaces and line breaks don't matter.
- `...` in `old` stands for any code, and `...` in `new` puts that back. So `replace("if a: ...", "...")` takes the `if` away and keeps what is in it. A `...` can be wherever Python takes an expression or a statement. So it can't stand for the parameters of a function, for imported names, or for the `x` in `for x in y:`.
- `(...)` is all of a tuple, and `(...,)` is what is in it. So `replace("x = (...,)", "x = (..., 1)")` adds an item.
- `old` has to be there exactly once. With `count=2` it has to be there twice, and with `count=None` once or more.
- Edits change the code of the file, not what the patch or another edit has added to it.
- Line 1 is the first line under the header of the function, class or block that the edit is in, or the first line of the file. The numbers are those of the original, also after other edits.

## Cython

`.pyx`, `.pxd` and `.pxi` files work the same way.

Original:

```pyx
from libc.math cimport sqrt

cdef class Vector:
    cdef double x, y

    cpdef double length(self):
        return sqrt(self.x ** 2 + self.y ** 2)
```

Patch:

```pyx
from libc.math cimport hypot

@merge
cdef class Vector:

    @override
    cpdef double length(self):
        return hypot(self.x, self.y)

    cdef double dot(self, Vector other) nogil:
        return self.x * other.x + self.y * other.y
```

Result:

```pyx
from libc.math cimport sqrt, hypot

cdef class Vector:
    cdef double x, y

    cpdef double length(self):
        return hypot(self.x, self.y)

    cdef double dot(self, Vector other) nogil:
        return self.x * other.x + self.y * other.y
```

- In a merged header, the return type, `except -1`, `nogil` and words like `inline` each stay if the patch leaves them out.
- Edits also find what is in C types, casts and `sizeof()`. `replace("float", "double", count=None)` changes `<float*>malloc(n * sizeof(float))` too.
- What isn't Cython, like a line of a template, stays as it is.

## Good to know

- For a file that the library doesn't have yet, write `add_file()` at the top level of the patch. Everything in there is its code then.
- To delete a file of the library, write `remove_file()` at the top level of the patch, and no other code. So if a `.pyx` takes over for a `.py`, the patch for the `.py` is just `remove_file()`, and the one for the `.pyx` has `add_file()`.
- Files that aren't Python or Cython are ignored in a folder of patches.
- With `-o`, a file that is in the folder already gets replaced, or deleted if its patch has `remove_file()`. One that isn't in the library stays, and you get a note about it. So delete the folder first after you have deleted a patch with `add_file()`, or for another version of the library. Do that too if a patch takes something out of the wheel, with `remove_file()` or in `setup.py`, because the last build has left it in there.
- The C code that Cython has made from a file isn't patched, and you get a note if there is any. Most builds make it again, because the patched file is newer. If yours doesn't, delete the `.c` file in `the_lib-1.0`, and in the copy if you have one. If the build can't do without it, run `cython` on the patched `.pyx` after each run of `pypatcher`.
- The copy of a git submodule has no `.git`. If the build takes the version from git, set `SETUPTOOLS_SCM_PRETEND_VERSION`, or use `--in-place`.
- If it isn't clear what a patch means, you get an error that says what to write instead. For example, if a function sets `x` twice, a patch with just `x = 5` needs the line next to the one that you mean.
- If the original is valid Python, the result is too. A Cython file is only read again, not compiled.
- It reads and writes code for the Python that you run it with. For a library with newer syntax, run it with a newer Python. An older one can't always read the result: `a[(0, *b)]` is written as `a[0, *b]`, and that is new in Python 3.11.
- A docstring at the top of a patch is about the patch. To change the one of the file, use `replace_text()`.
- Comments in a patch are ignored, except for settings above its first statement: a `#!` line, and `# cython:` and `# distutils:`. These are merged into those of the file.
- If the library has its own `replace` or `add`, write `import py_patcher as p` and `p.replace(...)`, `@p.add`.
- Most patches can't be applied to the same file twice. With `--in-place`, start from a fresh copy of the library each time.

## Tests

```sh
uv run --group test pytest
```
