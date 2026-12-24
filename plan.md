# PyPatcher

create a new kind of patcher library for .py / .pyi / .pyx

not sure if we should depend on 
https://github.com/Py-Swift/PySwiftAST
https://github.com/Py-Swift/CySwiftAst

and compile as wasm and do like PySpirv

or make it pure python


but benefit of the swift i guess we can both do python and cython
where i didnt very a good standalone cython ast one.. 


but concept would be example

some existing library contains

the_lib/abc.py

original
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

class XYZ:

    def text(self):
        return "hello"

```

and then a file with same name contains

patch
```py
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

```

final result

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

class XYZ:

    def text(self):
        return "something else"

```



dont know if example for functions
we could also work like this

original
```py
def hello() -> str:
    output = "hello"
    return output

```
patch
```py

@modify
def hello() -> str:
    replace_line(line=1, code="output = \"Hello\"")
    insert_line(line=2, code="output += \" World\"")

```

result

```py
def hello() -> str:
    output = "Hello"
    output += " World"
    return output

```