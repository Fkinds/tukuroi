# Copyright (c) Meta Platforms, Inc. and affiliates.
#
# This source code is licensed under the MIT license found in the
# LICENSE file in the root directory of this source tree.

"""
Tests of ``tukuroi.core.names``. The cases come from equivalence partitioning
(ISO/IEC/IEEE 29119-4) of the kinds of imports and of expressions, and from the
cases where libcst, which the old engine uses, follows scopes.
"""

import ast
import sys
from unittest import TestCase, skipUnless

from ..core.names import ImportTable
from ..core.source import Source

TC = "typing.Callable"


def resolve(code: str, expression: str) -> frozenset[str]:
    """The qualified names of ``expression`` with the imports of ``code``."""
    table = ImportTable.from_tree(ast.parse(code))
    node = ast.parse(expression, mode="eval").body
    return table.qualified_names(node)


def scoped(code: str, line: int, name: str) -> frozenset[str]:
    """
    The qualified names of the last ``name`` read on ``line`` of ``code``, with
    the table of the scopes of ``code`` (#146).
    """
    source = Source.from_text(code)
    table = ImportTable.from_source(source)
    found = [
        node
        for node in ast.walk(source.tree)
        if isinstance(node, ast.Name)
        and node.id == name
        and node.lineno == line
        and isinstance(node.ctx, ast.Load)
    ]
    return table.qualified_names(max(found, key=lambda n: n.col_offset))


RM, RS, OP = "re.match", "re.search", "os.path"


class ScopedImportTableTest(TestCase):
    def test_scopes(self) -> None:
        cases = (
            # (label, code, line and name read there, qualified names)
            ("import of the module", "from re import match\nmatch(1)\n", (2, "match"), {RM}),
            # The three that the import table of the whole module got wrong.
            ("a parameter hides the import", "from re import match\ndef f(match):\n    return match(1)\n", (3, "match"), set()),
            ("an import in a function, read outside", "def f():\n    from re import search\nsearch(1)\n", (3, "search"), set()),
            ("an import in a class, read in a method", "class A:\n    from re import search\n    def m(self):\n        return search(1)\n", (4, "search"), set()),
            ("an import in a function, read in it", "def f():\n    from re import search\n    return search(1)\n", (3, "search"), {RS}),
            ("an import in a class, read in its body", "class A:\n    from re import search\n    x = search(1)\n", (3, "search"), {RS}),
            ("an import of the module, read in a method", "from re import search\nclass A:\n    def m(self):\n        return search(1)\n", (4, "search"), {RS}),
            ("an assignment in a function hides the import", "from re import match\ndef f():\n    match = 1\n    return match\n", (4, "match"), set()),
            ("a global statement", "from re import match\ndef f():\n    global match\n    match = 1\n    return match\n", (5, "match"), {RM}),
            ("an import of an enclosing function", "def f():\n    from os import path\n    def g():\n        return path\n", (4, "path"), {OP}),
            ("a parameter of an enclosing function", "from os import path\ndef f(path):\n    def g():\n        return path\n", (4, "path"), set()),
            ("nonlocal", "from os import path\ndef f():\n    path = 1\n    def g():\n        nonlocal path\n        return path\n", (6, "path"), set()),
            ("an import two functions out", "def f():\n    from os import path\n    def g():\n        def h():\n            return path\n", (5, "path"), {OP}),
            ("an import of a function around a generic one", "def f():\n    from os import path\n    def g[T]():\n        return path\n", (4, "path"), {OP}),
            ("a class between a function and its use", "def f():\n    from os import path\n    class A:\n        def m(self):\n            return path\n", (5, "path"), {OP}),
            ("a parameter of a lambda", "from re import match\ng = lambda match: match(1)\n", (2, "match"), set()),
            ("the target of a comprehension", "from re import match\nxs = [match for match in ys]\n", (2, "match"), set()),
            ("a lambda in a function", "from re import match\ndef f(x):\n    return lambda: match(x)\n", (3, "match"), {RM}),
            ("a generator expression that reads a parameter", "from re import match\ndef f(match):\n    return (match(y) for y in ys)\n", (3, "match"), set()),
            ("the target of a generator expression", "from re import match\nxs = (match for match in ys)\n", (2, "match"), set()),
            ("the first iterable of a comprehension", "from re import match\nxs = [x for x in match]\n", (2, "match"), {RM}),
            ("a comprehension in a class does not see the class", "class A:\n    from re import match\n    xs = [match(y) for y in ys]\n", (3, "match"), set()),
            ("a default, outside the function", "from functools import cache\ndef f(cache=cache):\n    return cache\n", (2, "cache"), {"functools.cache"}),
            ("a parameter with a default", "from functools import cache\ndef f(cache=cache):\n    return cache\n", (3, "cache"), set()),
            ("a decorator", "import functools\n@functools.cache\ndef f():\n    pass\n", (2, "functools"), {"functools"}),
            ("an annotation", "import typing as t\ndef f(x: t.Any) -> t.Any:\n    pass\n", (2, "t"), {"typing"}),
            ("a type parameter hides the import", "from re import match\ndef f[match](x: match) -> None:\n    return match\n", (3, "match"), set()),
            ("a base of a class", "from typing import NamedTuple\nclass A(NamedTuple):\n    x: int\n", (2, "NamedTuple"), {"typing.NamedTuple"}),
            # An import of a name declared global or nonlocal binds it there.
            ("an import under global, read in another function", "def f():\n    global search\n    from re import search\ndef g():\n    return search(1)\n", (5, "search"), {RS}),
            ("an import under global, read in its function", "def f():\n    global search\n    from re import search\n    return search(1)\n", (4, "search"), {RS}),
            ("an import under global in a class, read in the module", "class A:\n    global search\n    from re import search\nsearch(1)\n", (4, "search"), {RS}),
            ("an import under nonlocal, read in the function around", "def f():\n    search = None\n    def g():\n        nonlocal search\n        from re import search\n    return search(1)\n", (6, "search"), {RS}),
            ("an import under nonlocal, read in its function", "def f():\n    search = None\n    def g():\n        nonlocal search\n        from re import search\n        return search(1)\n", (6, "search"), {RS}),
            # A class body, in the order of its text: before the class binds a
            # name, it is that of the module (Python Language Reference, 4.2.2).
            ("a class body reads the module without a binding", "from re import match\nclass A:\n    x = match(1)\n", (3, "match"), {RM}),
            ("a class body reads the module before a binding", "from re import match\nclass A:\n    x = match(1)\n    match = 1\n", (3, "match"), {RM}),
            ("a class body after a binding", "from re import match\nclass A:\n    match = 1\n    x = match(1)\n", (4, "match"), set()),
            ("the value of the binding itself", "from re import match\nclass A:\n    match = match(1)\n", (3, "match"), {RM}),
            ("before an import of the class", "from re import match\nclass A:\n    x = match(1)\n    from os import path as match\n", (3, "match"), {RM}),
            ("past the function around the class", "from re import match\ndef f():\n    from re import search as match\n    class A:\n        x = match(1)\n        match = 1\n", (5, "match"), {RM}),
            ("an annotation without a value does not bind", "from re import match\nclass A:\n    match: int\n    x = match(1)\n", (4, "match"), {RM}),
            ("an annotation with a value binds", "from re import match\nclass A:\n    match: int = 1\n    x = match(1)\n", (4, "match"), set()),
            ("an augmented assignment binds", "from re import match\nclass A:\n    match += 1\n    x = match(1)\n", (4, "match"), set()),
            ("before a method of the name", "from re import match\nclass A:\n    x = match(1)\n    def match(self):\n        pass\n", (3, "match"), {RM}),
            ("a decorator of a method of the name", "from re import match\nclass A:\n    @match\n    def match(self):\n        pass\n", (3, "match"), {RM}),
            ("a default of an async method of the name", "from re import match\nclass A:\n    async def match(self, x=match):\n        pass\n", (3, "match"), {RM}),
            ("a base of a class of the name", "from re import match\nclass A:\n    @dataclass\n    class match(match, metaclass=M):\n        pass\n", (4, "match"), {RM}),
            ("the body of a method binds nothing in the class", "from re import match\nclass A:\n    def f(self):\n        (match := 1)\n    x = match(1)\n    match = 2\n", (5, "match"), {RM}),
            ("the body of a lambda binds nothing in the class", "from re import match\nclass A:\n    f = lambda y=1: (match := 1)\n    x = match(1)\n    match = 2\n", (4, "match"), {RM}),
            ("the iterable of a for", "from re import match\nclass A:\n    for match in match(1):\n        pass\n", (3, "match"), {RM}),
            ("the body of a for", "from re import match\nclass A:\n    for match in ys:\n        x = match\n    else:\n        y = 1\n", (4, "match"), set()),
            ("the context of a with", "from re import match\nclass A:\n    with lock, match(1) as match:\n        pass\n", (3, "match"), {RM}),
            ("the body of a with", "from re import match\nclass A:\n    with match(1) as match:\n        x = match\n", (4, "match"), set()),
            ("the type of an except", "from re import match\nclass A:\n    try:\n        pass\n    except ValueError:\n        pass\n    except match as match:\n        x = match\n    except:\n        pass\n", (7, "match"), {RM}),
            ("the body of an except", "from re import match\nclass A:\n    try:\n        pass\n    except ValueError as match:\n        x = match\n", (6, "match"), set()),
            ("the value of an assignment expression", "from re import match\nclass A:\n    x = (match := match(1))\n", (3, "match"), {RM}),
            ("after an assignment expression", "from re import match\nclass A:\n    x = (match := 1)\n    y = match\n", (4, "match"), set()),
            ("the subject of a match", "from re import search\nclass A:\n    match search(1):\n        case [search, *_]:\n            pass\n", (3, "search"), {RS}),
            ("the guard of a capture", "from re import search\nclass A:\n    match x:\n        case [search, *_] if search:\n            pass\n", (4, "search"), set()),
            ("a star capture", "from re import search\nclass A:\n    match x:\n        case [*search]:\n            y = search\n", (5, "search"), set()),
            ("the rest of a mapping", "from re import search\nclass A:\n    match x:\n        case {**search}:\n            y = search\n        case _:\n            pass\n", (5, "search"), set()),
            ("a type alias", "from re import match\nclass A:\n    type match = int\n    x = match\n", (4, "match"), set()),
            ("an inlined comprehension in a class in a class", "from os import path\nclass A:\n    path = 1\n    class B:\n        path = 2\n        xs = [path for _ in ys]\n", (6, "path"), {OP}),
            ("an inlined comprehension in a class in a function", "def f():\n    from os import path\n    class A:\n        path = 1\n        xs = [path for _ in ys]\n", (5, "path"), {OP}),
            ("two names in one import of a function", "def f():\n    from re import match, search\n    return search(1)\n", (3, "search"), {RS}),
            ("a class in a function reads a name of the function", "def f():\n    from os import path\n    class A:\n        x = path\n", (4, "path"), {OP}),
            ("a class that binds the name, between a function and its use", "def f():\n    from os import path\n    class A:\n        path = 1\n        def m(self):\n            return path\n", (6, "path"), {OP}),
            ("an import of the class, read after it", "from re import match\nclass A:\n    import sys, os.path as match\n    x = match\n    match = 2\n", (4, "match"), {OP}),
            ("the second name of an import of the class", "from re import match\nclass A:\n    from os import sep, path as match\n    x = match\n    match = 2\n", (4, "match"), {OP}),
            ("after a method of the name", "from re import match\nclass A:\n    def match(self):\n        pass\n    x = match\n    match = 2\n", (5, "match"), set()),
            ("after a class of the name", "from re import match\nclass A:\n    class match:\n        pass\n    x = match\n    match = 2\n", (5, "match"), set()),
            ("only the first binding counts", "from re import match\nclass A:\n    match = 1\n    x = match\n    match = 2\n", (4, "match"), set()),
            ("del does not bind", "from re import match\nclass A:\n    del match\n    x = match\n    match = 1\n", (4, "match"), {RM}),
            ("a tuple target", "from re import match\nclass A:\n    y, [*match] = 1, [2]\n    x = match\n", (4, "match"), set()),
            ("an attribute or a subscript target binds nothing", "from re import match\nclass A:\n    o.match = d[[match for match in ys][0]] = 1\n    x = match\n    match = 2\n", (4, "match"), {RM}),
            # Annotations and type statements are evaluated once the body has run.
            ("an annotation of a name that the class never binds", "from datetime import date\nclass Event:\n    date: date\n", (3, "date"), {"datetime.date"}),
            ("a method annotation of a name that the class never binds", "from datetime import date\nclass Event:\n    def f(self) -> date: ...\n", (3, "date"), {"datetime.date"}),
            # Python mangles a private name of a class: _C__p.
            ("a private name of a class", "class C:\n    from os import path as __p\n    x = __p\n", (3, "__p"), {OP}),
            ("a private name in a method", "class C:\n    def m(self):\n        from os import path as __p\n        return __p\n", (4, "__p"), {OP}),
            ("a private name in a function in a method", "class C:\n    def m(self):\n        from os import path as __p\n        def g():\n            return __p\n", (5, "__p"), {OP}),
            ("a private dotted import of a class", "class C:\n    import __a.b\n    x = __a\n", (3, "__a"), {"__a"}),
            ("a private name of a class in a class", "class A:\n    class B:\n        from os import path as __p\n        x = __p\n", (4, "__p"), {OP}),
            ("a private name of a class of underscores", "class ___:\n    from os import path as __p\n    x = __p\n", (3, "__p"), {OP}),
            ("a name of underscores around, in a class", "class C:\n    from os import path as __p__\n    x = __p__\n", (3, "__p__"), {OP}),
            ("a private name out of a class", "def f():\n    from os import path as __p\n    return __p\n", (3, "__p"), {OP}),
            ("an annotation reads the class", "from re import match\nclass A:\n    y: match\n    match = 1\n", (3, "match"), set()),
            ("an annotation of a method reads the class", "from re import match\nclass A:\n    def f(self, y: match) -> None:\n        pass\n    match = 1\n", (3, "match"), set()),
            ("a type statement reads the class", "from re import match\nclass A:\n    type T = match\n    match = 1\n", (3, "match"), set()),
            ("a bound of a type statement reads the class", "from re import match\nclass A:\n    type T[U: match] = int\n    match = 1\n", (3, "match"), set()),
            ("a default of a type statement reads the class", "from re import match\nclass A:\n    type T[*U = match] = int\n    match = 1\n", (3, "match"), set()),
        )  # fmt: skip
        for label, code, (line, name), names in cases:
            with self.subTest(label):
                self.assertEqual(scoped(code, line, name), names)

    def test_where_a_class_body_binds(self) -> None:
        # Each first binds match by an assignment expression, or in a block:
        # a read after it is of the class, as long as the binding counts.
        cases = (
            # (label, the code that binds, in the class body)
            ("a decorator", "@(match := d)\n    def f(self):\n        pass"),
            ("a default", "def f(self, y=(match := 1)):\n        pass"),
            ("a default, after a decorator", "@d\n    def f(self, y=(match := 1)):\n        pass"),
            ("a default of a lambda, after another", "f = lambda y=1, z=(match := 1): y"),
            ("a keyword of a class, after a base", "class B(C, k=(match := 1)):\n        pass"),
            ("a base of a class", "class B((match := C)):\n        pass"),
            ("the context of a with", "with (match := c):\n        pass"),
            ("the second item of a with", "with a, b as match:\n        pass"),
            ("the body of a with", "with c:\n        pass\n        match = 1"),
            ("the type of an except", "try:\n        pass\n    except (match := E):\n        pass"),
            ("the iterable of a for", "for y in (match := ys):\n        pass"),
            ("the body of a for", "for y in ys:\n        pass\n        match = 1"),
            ("the else of a for", "for y in ys:\n        pass\n    else:\n        match = 1"),
            ("the second target of an assignment", "y = match = 1"),
            ("an assignment expression in another", "y = (z := (match := 1))"),
            ("the body of an except", "try:\n        pass\n    except E:\n        pass\n        match = 1"),
            ("an augmented assignment", "y += (match := 1)"),
            ("an annotated assignment", "y: int = (match := 1)"),
            ("an if", "if c:\n        match = 1"),
            ("a while", "while c:\n        match = 1"),
            ("a try", "try:\n        match = 1\n    finally:\n        pass"),
            ("an except*", "try:\n        pass\n    except* E:\n        match = 1"),
            ("the body of a case", "match v:\n        case 1:\n            match = 1"),
            ("the guard of a case", "match v:\n        case 1 if (match := g):\n            pass"),
            ("a case in a case", "match v:\n        case 1:\n            match w:\n                case [match]:\n                    pass"),
        )  # fmt: skip
        for label, binds in cases:
            with self.subTest(label):
                code = f"from re import match\nclass A:\n    pass\n    {binds}\n    x = match\n    match = 2\n"
                line = code.count("\n") - 1
                self.assertEqual(scoped(code, line, "match"), set())

    @skipUnless(sys.version_info >= (3, 15), "unpacking in comprehensions: 3.15")
    def test_unpacking_in_a_dict_comprehension(self) -> None:
        # Its value is None (PEP 798): only the key is read (#179).
        code = "from re import match\nxs = {**match(y) for y in ys}\n"
        self.assertEqual(scoped(code, 2, "match"), {RM})

    def test_bindings_of_the_module_scope(self) -> None:
        code = "import a\ndef f():\n    import b\nclass C:\n    import c\nif x:\n    import d\n"
        table = ImportTable.from_source(Source.from_text(code))
        self.assertEqual(dict(table.bindings), {"a": {"a"}, "d": {"d"}})

    def test_an_import_under_global_is_not_a_binding_of_the_module(self) -> None:
        # The module has it once the function runs: add_import must still add
        # its own import.
        code = "def f():\n    global search\n    from re import search\n"
        table = ImportTable.from_source(Source.from_text(code))
        self.assertEqual(dict(table.bindings), {})

    def test_a_scope_named_as_the_table_of_a_comprehension(self) -> None:
        # The list comprehension is inlined (PEP 709): no table of its own on
        # the line to take for the class or the function. The generator
        # expression has one, in the scope of the annotations.
        cases = (
            # (label, code, (line, name), the qualified names)
            ("a class", "from re import match\nclass listcomp(B, k=[x for x in ()]):\n    x = match(1)\n    match = 1\n", (3, "match"), {RM}),
            ("a function", "def listcomp(k=[x for x in ()]):\n    from os import path\n    return path\n", (3, "path"), {OP}),
            ("an annotation", "def genexpr(x: (y for y in z)):\n    from os import path\n    return path\n", (3, "path"), {OP}),
            ("a generator expression first", "def genexpr(k=(y for y in z)):\n    from os import path\n    return path\n", (3, "path"), {OP}),
            ("two on a line", "from os import path\na, b = (path for _ in x), (path for path in z)\n", (2, "path"), set()),
            ("a lambda in a generator expression", "from os import path\nfs = (lambda path: path for _ in x)\n", (2, "path"), set()),
        )  # fmt: skip
        for label, code, (line, name), names in cases:
            with self.subTest(label):
                self.assertEqual(scoped(code, line, name), names)

    def test_a_table_walked_before(self) -> None:
        # symtable frees the object of a table walked, and gives its id() to
        # another: the parameter is not the import of setup.
        code = "def setup():\n    import json\n\ndef make():\n    def dump(json):\n        return json.dumps\n    return dump\n"
        for _ in range(20):
            self.assertEqual(scoped(code, 6, "json"), set())

    def test_text_that_symtable_refuses(self) -> None:
        # ast parses it, symtable does not: one table for the whole module.
        code = "def f():\n    from re import search\nnonlocal x\nsearch(1)\n"
        self.assertEqual(scoped(code, 4, "search"), {RS})

    def test_name_not_in_the_tree(self) -> None:
        # A name that a rule makes is a name of the module scope.
        code = "from re import match\ndef f(match):\n    pass\n"
        table = ImportTable.from_source(Source.from_text(code))
        made = ast.Name(id="match", ctx=ast.Load())
        self.assertEqual(table.qualified_names(made), {RM})


class ImportTableTest(TestCase):
    def test_kinds_of_imports(self) -> None:
        cases = (
            # (label, code, expression, qualified names)
            ("from", "from typing import Callable", "Callable", {TC}),
            ("from, as", "from typing import Callable as C", "C", {TC}),
            ("module", "import typing", "typing.Callable", {TC}),
            ("module, as", "import typing as t", "t.Callable", {TC}),
            (
                "dotted module",
                "import collections.abc",
                "collections.abc.Callable",
                {"collections.abc.Callable"},
            ),
            ("dotted module, as", "import a.b.c as d", "d.X", {"a.b.c.X"}),
            ("dotted module binds the top", "import os.path", "os", {"os"}),
            ("relative", "from .typing import Callable", "Callable", {".typing.Callable"}),
            ("relative, no module", "from . import x", "x", {".x"}),
            ("relative, 2 levels", "from ..a import b", "b", {"..a.b"}),
            ("2 names in one import", "from typing import Any, Callable", "Any", {"typing.Any"}),
        )  # fmt: skip
        for label, code, expression, names in cases:
            with self.subTest(label):
                self.assertEqual(resolve(code, expression), names)

    def test_not_resolved(self) -> None:
        cases = (
            # (label, code, expression)
            ("no import", "x = 1", "Callable"),
            ("built-in", "x = 1", "print"),
            ("star import", "from typing import *", "Callable"),
            ("other name", "from typing import Callable", "Any"),
            ("attribute of a call", "import typing", "typing.get()().Callable"),
            ("attribute of a subscript", "import typing", "typing.x[0].y"),
            ("call", "from typing import Callable", "Callable()"),
            ("constant", "import typing", "1"),
        )
        for label, code, expression in cases:
            with self.subTest(label):
                self.assertEqual(resolve(code, expression), frozenset())

    def test_whole_module_without_scopes(self) -> None:
        # from_tree: one table for the whole module, without its scopes.
        cases = (
            # (label, code, expression, qualified names)
            # libcst follows scopes and does not resolve this one.
            (
                "import in a function, used outside",
                "def f():\n    from typing import Callable\n",
                "Callable",
                {TC},
            ),
            (
                "import in if TYPE_CHECKING",
                "if TYPE_CHECKING:\n    from typing import Callable\n",
                "Callable",
                {TC},
            ),
            (
                "import in a class",
                "class A:\n    import typing as t\n",
                "t.Callable",
                {TC},
            ),
            # Neither the order nor the name assigned again is followed.
            (
                "import after the use",
                "x: Callable\nfrom typing import Callable\n",
                "Callable",
                {TC},
            ),
            (
                "assigned again",
                "from typing import Callable\nCallable = int\n",
                "Callable",
                {TC},
            ),
            # libcst resolves neither one at the module level.
            (
                "imported twice",
                (
                    "def f():\n    from a import X as C\n"
                    "def g():\n    from typing import Callable as C\n"
                ),
                "C",
                {"a.X", TC},
            ),
            (
                "imported twice, as a module",
                "import typing as t\nimport collections.abc as t\n",
                "t.Callable",
                {TC, "collections.abc.Callable"},
            ),
        )
        for label, code, expression, names in cases:
            with self.subTest(label):
                self.assertEqual(resolve(code, expression), names)

    def test_bindings(self) -> None:
        code = "import typing as t\nfrom a import b, c as d\nfrom e import *\n"
        table = ImportTable.from_tree(ast.parse(code))
        expected = {"t": {"typing"}, "b": {"a.b"}, "d": {"a.c"}}
        self.assertEqual(dict(table.bindings), expected)
        with self.assertRaises(TypeError):
            table.bindings["x"] = frozenset()  # type: ignore[index]

    def test_empty_module(self) -> None:
        table = ImportTable.from_tree(ast.parse(""))
        self.assertEqual(dict(table.bindings), {})
