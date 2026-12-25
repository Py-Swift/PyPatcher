# PyPatcher pre-plan

How PyPatcher does what [plan.md](plan.md) describes. What a patch can say is in the [README](README.md).

It patches a library right before a wheel is made from it, so only what the code does counts. Comments and formatting of a patched file are lost.

## How it works

1. Parse the original and the patch into trees.
2. Change the original's tree.
3. Write the tree back out as code, and read that again to be sure that it says the same.

`.py` and `.pyi` use Python's own `ast`, so there is nothing to install or compile.

`.pyx`, `.pxd` and `.pxi` use the same `ast`. Cython is first translated into Python of the same shape, with names standing in for what Python doesn't have. After patching it is translated back:

| Cython | In the tree |
|---|---|
| `cdef Vec x = 1` | `x: _cyD0_[Vec] = 1` |
| `cdef double length(self) nogil:` | `def length(self) -> _cyF1_[double]:` |
| `<int>y` | `_cyO2_[int] ** y`, which binds the same way |
| `cimport numpy as np` | `import __cy_cimport__.numpy as np` |

So there is one tree and one patcher for all file types. Names, types and numbers in what only Cython has are real code in the tree, so edits find them there too. A line that can't be translated, like one of a template, becomes one name and is written back as it was.

CySwiftAST isn't used because it keeps a `def` as raw text when it has C types or a `cdef` line in it, so a patch couldn't find it by name. It would also need wasmtime and a wasm file.

## The parts

| Module | What it does |
|---|---|
| `_patcher.py` | takes one patch and one file, and writes the result |
| `_patchfile.py` | reads a patch file: its markers, edits and new code |
| `_merger.py` | merges a block of the patch into one of the file |
| `_lookup.py` | which statement of the file one in the patch is about |
| `_steps.py` | remembers that for all statements of a block |
| `_places.py`, `_arms.py` | where new code goes, and new branches like an `elif` |
| `_undone.py` | whether the file sets again what the patch has just set |
| `_own.py` | whether a function can still use its parameters, and its names from outside |
| `_statements.py`, `_effects.py` | what a statement defines, sets and uses |
| `_calls.py` | what functions use when they are called |
| `_edits.py` | `replace()`, `remove()`, `insert_line()`, … |
| `_reading.py`, `_match.py` | read the code in an edit, and find it in the tree, with `...` for anything |
| `_python.py`, `_cython.py` | read and write the two languages |
| `_translation.py`, `_tokens.py`, `_literals.py` | turn Cython into Python of the same shape |
| `_files.py`, `__main__.py` | folders and the command line |
| `_writing.py` | writes all files or none, and copies the rest of the library with `-o` |
| `_markers.py` | the names that a patch file imports |
| `_tree.py`, `_errors.py` | what the others share |

## Never guess

A patch that does the wrong thing without a word ends up in a wheel. So where a patch can mean two things, it stops and says what to write instead:

- A line that the file has more than once is matched by its order, like in a `diff`. If that doesn't tell, it stops. The same goes for a line that the file only has inside another block.
- If the patch has two statements in another order than the file, it stops, unless the order doesn't matter. That is so for what is found by its name, like a function, and for values that don't use each other.
- `x = clean(x)` can go in the place of `x = load()` or below it. It goes below if that is the only value of `x`. If the file has another step like that already, it stops. A `x = clean(x, 1)` is a new version of `x = clean(x)`, if there is just one of these.
- A new constant only goes to the top of the file if it has the same value there as at the end. So it can't have a call in it, or a name that the file gives more than one value.
- New code is put in when everything else is done, because then it is known what sets and uses each name. If it can't be where the patch has it, below what it needs and above what needs it, it stops. The same goes for code that would never run, and for a value that is set again before anything uses it.
- If any code of a function sets a name, Python gives all of the function its own one. So it stops if a patch does that with a name from outside, and the function uses it above that. It also stops if the patch takes away a parameter or an import that old code still needs.
- An edit has to find its code exactly as often as it says. All kinds of code count together, like an argument `a=1` and a statement `a = 1`.
- With `-o`, a folder that was used before can have results of a build in it. If something in there has changed, all files get a new time, so that the next build doesn't use the old results.

## How it is tested

The tests in `tests` run on Python 3.11 to 3.15.

These checks were made with scripts that aren't in the repository, because they need other projects:

- The existing patches for Kivy, pyobjus, pyjnius, CarbonKivy and KivyMD, rewritten for PyPatcher: the result has to be the same tree as with the `.patch`.
- What changed in Python's own library from 3.11 to 3.14, made into patches in four ways: the old file with the patch has to be the new file.
- Whole files as patches for themselves: nothing may change.
- Random edits of real files, against the same change made in another way.
- Cython's own test files, Kivy and pyjnius: Cython's parser has to see the same before and after the round trip.
- A small package with a `.py` and a `.pyx`: patched, made into a wheel, installed and run.
