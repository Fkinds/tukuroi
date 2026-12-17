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


def scoped(
    code: str, line: int, name: str, context: type[ast.expr_context] = ast.Load
) -> frozenset[str]:
    """
    The qualified names of the last ``name`` read on ``line`` of ``code`` (or
    bound there, with ``ast.Store``), with the table of the scopes of ``code``
    (#146).
    """
    source = Source.from_text(code)
    table = ImportTable.from_source(source)
    found = [
        node
        for node in ast.walk(source.tree)
        if isinstance(node, ast.Name)
        and node.id == name
        and node.lineno == line
        and isinstance(node.ctx, context)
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

    def test_annotation_scopes(self) -> None:
        # Annotations, type statements and type parameters have scopes of their
        # own (Python Language Reference, 4.2.3): those in a class see the names
        # of the class, but a lambda or a comprehension in them does not.
        cases = (
            # (label, code, line and name read there, qualified names)
            ("a lambda in an annotation of a class", "from re import match\nclass A:\n    match = 1\n    y: (lambda: match)\n", (4, "match"), {RM}),
            ("a lambda in an annotation of a method", "from re import match\nclass A:\n    match = 1\n    def f(self, y: (lambda: match)): pass\n", (4, "match"), {RM}),
            ("a comprehension in an annotation of a class", "from re import match\nclass A:\n    match = 1\n    y: [match for _ in ys]\n", (4, "match"), {RM}),
            ("a comprehension in a type statement of a class", "from re import match\nclass A:\n    match = 1\n    type T = [match for _ in ys]\n", (4, "match"), {RM}),
            ("a type parameter of a type statement hides the import", "from re import T\ntype X[T] = list[T]\n", (2, "T"), set()),
            ("a type parameter in an annotation", "from re import T\ndef f[T](x: T): pass\n", (2, "T"), set()),
            ("a bound reads a type parameter after it", "from re import T\ndef f[U: T, T](): pass\n", (2, "T"), set()),
            ("a default after a bound reads the class", "from re import match\nclass A:\n    type T[U: int = match] = int\n    match = 1\n", (3, "match"), set()),
            ("a bound of a second type parameter reads the class", "from re import match\nclass A:\n    type T[U, V: match] = int\n    match = 1\n", (3, "match"), set()),
            ("a bound of a generic class in a class reads the class", "from re import match\nclass A:\n    class B[T: match]: pass\n    match = 1\n", (3, "match"), set()),
            ("an annotation of a generic method reads the class", "from re import match\nclass A:\n    def f[T](self, x: match): pass\n    match = 1\n", (3, "match"), set()),
            ("an annotation in a class in a class sees the inner one only", "from re import match\nclass A:\n    match = 1\n    class B:\n        y: match\n", (5, "match"), {RM}),
            ("a name that the class declares global", "from re import match\nclass A:\n    global match\n    match = 1\n    y: match\n", (5, "match"), {RM}),
            ("a decorator of a generic method is out of its type parameters", "from re import T\nclass A:\n    @T\n    def f[T](self): pass\n", (3, "T"), {"re.T"}),
            # The type parameters of a generic class, with its bases, are
            # evaluated where they are written.
            ("a base of a generic class before the class binds the name", "from re import match\nclass A:\n    class B[T](match): pass\n    match = 1\n", (3, "match"), {RM}),
            ("a base of a generic class after the class binds the name", "from re import match\nclass A:\n    match = 1\n    class B[T](match): pass\n", (4, "match"), set()),
            ("a keyword of a generic class at the level of the module", "from re import match\nclass B[T](k=match): pass\n", (2, "match"), {RM}),
            ("a lambda in the second annotation of a class", "from re import match\nclass A:\n    match = 1\n    x: (lambda match: match)\n    y: (lambda: match)\n", (5, "match"), {RM}),
        )  # fmt: skip
        for label, code, (line, name), names in cases:
            with self.subTest(label):
                self.assertEqual(scoped(code, line, name), names)

    def test_the_order_of_symtable(self) -> None:
        # The tables of the lambdas of a line are taken in the order that
        # symtable makes them, which is not always that of the text. The name
        # read is in the last lambda of the line.
        cases = (
            # (label, code, the qualified names)
            ("the value of a dict comprehension, after its key", "xs = {(lambda: match): (lambda match: match) for _ in ys}", set()),
            ("the value of a dict comprehension, read outside", "xs = {(lambda match: match): (lambda: match) for _ in ys}", {RM}),
            ("a condition, before the element", "xs = [(lambda: match) for _ in ys if (lambda match: match)]", set()),
            ("a condition, before the element, read outside", "xs = [(lambda match: match) for _ in ys if (lambda: match)]", {RM}),
            ("a condition of a second generator, after its iterable", "xs = [0 for _ in ys for _ in (lambda: match) if (lambda match: match)]", set()),
            ("a condition of a second generator, read outside", "xs = [0 for _ in ys for _ in (lambda match: match) if (lambda: match)]", {RM}),
            ("a condition of a third generator", "xs = [0 for _ in ys for _ in zs for _ in (lambda: match) if (lambda match: match)]", set()),
            ("an annotation of **, before the keyword-only ones", "def f(*, k: (lambda: match), **kw: (lambda match: match)): pass", set()),
            ("an annotation of **, read outside", "def f(*, k: (lambda match: match), **kw: (lambda: match)): pass", {RM}),
        )  # fmt: skip
        for label, line, names in cases:
            with self.subTest(label):
                code = f"from re import match\n{line}\n"
                self.assertEqual(scoped(code, 2, "match"), names)

    def test_the_parts_of_a_definition(self) -> None:
        # What a definition evaluates where it is, in a function: its
        # decorators and defaults, the bases and keywords of a class, the first
        # iterable of a comprehension, the value of an annotated assignment.
        cases = (
            # (label, code, line and name read there, qualified names)
            ("a decorator of a function", "def g():\n    from functools import cache\n    @cache\n    def f(): pass\n", (3, "cache"), {"functools.cache"}),
            ("a default of a function", "def g():\n    from functools import cache\n    def f(x=cache): pass\n", (3, "cache"), {"functools.cache"}),
            ("a decorator of a class", "def g():\n    from dataclasses import dataclass\n    @dataclass\n    class A: pass\n", (3, "dataclass"), {"dataclasses.dataclass"}),
            ("a keyword of a class", "def g():\n    from abc import ABCMeta\n    class A(metaclass=ABCMeta): pass\n", (3, "ABCMeta"), {"abc.ABCMeta"}),
            ("a default of a lambda", "def g():\n    from re import match\n    return lambda x=match: x\n", (3, "match"), {RM}),
            ("the first iterable of a comprehension", "def g():\n    from re import match\n    return [x for x in match]\n", (3, "match"), {RM}),
            ("the value of an annotated assignment", "from re import match\ndef f(match):\n    x: int = match\n", (3, "match"), set()),
        )  # fmt: skip
        for label, code, (line, name), names in cases:
            with self.subTest(label):
                self.assertEqual(scoped(code, line, name), names)

    def test_targets(self) -> None:
        # A name that a function binds is not the import of the module.
        cases = (
            # (label, code, line and name bound there)
            ("the target of an annotated assignment", "from re import match\ndef f():\n    match: int = 1\n", (3, "match")),
            ("the name of a type statement", "from re import match\ndef f():\n    type match = int\n", (3, "match")),
            ("the target of a comprehension", "from re import match\ndef f():\n    return [0 for match in ys]\n", (3, "match")),
            ("the target of a second generator", "from re import match\ndef f():\n    return [0 for _ in ys for match in zs]\n", (3, "match")),
        )  # fmt: skip
        for label, code, (line, name) in cases:
            with self.subTest(label):
                self.assertEqual(scoped(code, line, name, ast.Store), set())

    def test_an_annotation_in_a_function_with_a_copy_around(self) -> None:
        # The copy of a target of an inlined comprehension in a function around
        # does not bind the name for the annotation, but becomes a cell that it
        # reads where a function further around binds the name.
        cases = (
            # (label, code, line and name read there, qualified names)
            ("of a function", "from os import path\ndef g(ps):\n    a = [path for path in ps]\n    def f():\n        def h(x: path): pass\n", (5, "path"), {"os.path"}),
            ("of a function, future", "from __future__ import annotations\nfrom os import path\ndef g(ps):\n    a = [path for path in ps]\n    def f():\n        def h(x: path): pass\n", (6, "path"), {"os.path"}),
            ("of a variable", "from os import path\ndef g(ps):\n    a = [path for path in ps]\n    def f():\n        x: path\n", (5, "path"), {"os.path"}),
            # A name read in a target is no local of the function: Python
            # passes it by.
            ("read in a target of a function between", "def g():\n    import os as path\n    def f(ys):\n        a = [0 for path.x in ys]\n        def h():\n            x: path\n", (6, "path"), {"os"}),
            ("read in a target of a function between, future", "from __future__ import annotations\ndef g():\n    import os as path\n    def f(ys):\n        a = [0 for path.x in ys]\n        def h():\n            def k(y: path): pass\n", (7, "path"), {"os"}),
            # Python reads the cell of the copy, which nothing binds, and fails.
            ("a function around binds it", "from __future__ import annotations\ndef k():\n    from os import path\n    def g(ps):\n        a = [path for path in ps]\n        def f():\n            def h(x: path): pass\n", (7, "path"), set()),
        )  # fmt: skip
        for label, code, (line, name), names in cases:
            with self.subTest(label):
                self.assertEqual(scoped(code, line, name), names)

    def test_a_name_read_in_the_target_of_a_comprehension(self) -> None:
        cases = (
            # (label, code, line and name read there)
            ("in a function", "import os as cache\ndef f(ys):\n    return [0 for cache[0] in ys]\n", (3, "cache")),
            ("at the level of the module", "import os as cache\nxs = [0 for cache[0] in ys]\n", (2, "cache")),
            ("an attribute", "import os as cache\nxs = [0 for cache.x in ys]\n", (2, "cache")),
            ("in a generator expression", "import os as cache\nxs = (0 for cache[0] in ys)\n", (2, "cache")),
            ("in a function in one that imports it", "def g():\n    import os as cache\n    def f(ys):\n        return [0 for cache[0] in ys]\n", (4, "cache")),
        )  # fmt: skip
        for label, code, (line, name) in cases:
            with self.subTest(label):
                self.assertEqual(scoped(code, line, name), {"os"})

    def test_a_lambda_in_an_inlined_comprehension(self) -> None:
        # The targets of an inlined comprehension (PEP 709) are not the names
        # of the scope it is in, for a lambda in it either.
        cases = (
            # (label, code, line and name read there)
            ("at the level of the module", "from re import match\nxs = [(lambda: match) for match in ys]\n", (2, "match")),
            ("in a function", "def f():\n    from re import match\n    return [(lambda: match) for match in ys]\n", (3, "match")),
            ("the first of two targets", "from re import match, search\nxs = [(lambda: (match, search)) for match in ys for search in zs]\n", (2, "match")),
            ("the second of two targets", "from re import match, search\nxs = [(lambda: (match, search)) for match in ys for search in zs]\n", (2, "search")),
            ("a parameter of the lambda", "from re import match\nxs = [(lambda match: match) for match in ys]\n", (2, "match")),
        )  # fmt: skip
        for label, code, (line, name) in cases:
            with self.subTest(label):
                self.assertEqual(scoped(code, line, name), set())

    def test_a_target_of_another_inlined_comprehension(self) -> None:
        # symtable copies the targets of an inlined comprehension (PEP 709) to
        # the scope around it, but another one reads the name from a scope of
        # its own, as Python does.
        path = {"os.path"}
        cases = (
            # (label, code, line and name read there, qualified names)
            ("in a function", "from os import path\ndef f(ps, fs):\n    a = [path for path in ps]\n    return [path for x in fs]\n", (4, "path"), path),
            ("in the annotations of the module", "from os import path\nx: [0 for path in ps]\ny: [path for _ in fs]\n", (3, "path"), path),
            ("in a type statement", "from os import path\ntype X = ([0 for path in ps], [path for _ in fs])\n", (2, "path"), path),
            ("in a class", "from os import path\nclass A:\n    a = [path for path in ps]\n    b = [path for x in fs]\n", (4, "path"), path),
            ("in a class in a function that imports it", "def g():\n    from os import path\n    class A:\n        a = [path for path in ps]\n        b = [path for x in fs]\n", (5, "path"), path),
            ("in a method of a class that binds it", "from os import path\ndef g():\n    class A:\n        path = 1\n        def f(self, ps, fs):\n            a = [path for path in ps]\n            return [path for x in fs]\n", (7, "path"), path),
            ("at the level of the module, which has it nowhere else", "a = [path for path in ps]\nb = [path for x in fs]\n", (2, "path"), set()),
            ("in a method of a class", "from os import path\nclass A:\n    def f(self, ps, fs):\n        a = [path for path in ps]\n        return [path for x in fs]\n", (5, "path"), path),
            ("in a function in one that reads it", "from os import path\ndef g(ps, fs):\n    r = path\n    def f():\n        a = [path for path in ps]\n        return [path for x in fs]\n", (6, "path"), path),
            ("in a function in one that declares it global", "from os import path\ndef g():\n    global path\n    def f(ps, fs):\n        a = [path for path in ps]\n        return [path for x in fs]\n", (6, "path"), path),
            ("in a function in one that declares it global, in one that imports it", "from os import path\ndef h():\n    import sys as path\n    def g():\n        global path\n        def f(ps, fs):\n            a = [path for path in ps]\n            return [path for x in fs]\n", (8, "path"), path),
            ("in a generator expression", "from os import path\nxs = (([0 for path in ps], [path for x in fs]) for _ in zs)\n", (2, "path"), path),
            ("in a function in one that has it from a comprehension only", "from os import path\ndef g(ps):\n    a = [path for path in ps]\n    def f(qs, fs):\n        b = [path for path in qs]\n        return [path for x in fs]\n", (6, "path"), path),
            ("read in a target, in a function in one that imports it", "def g():\n    import os as path\n    def f(ys, zs):\n        a = [0 for path.x in ys]\n        return [path for _ in zs]\n", (5, "path"), {"os"}),
            ("read in a target of a generator expression, in a function", "def g(ys):\n    import os as path\n    return (0 for path.x in ys)\n", (3, "path"), {"os"}),
            ("bound under nonlocal by a function in the function", "def h():\n    from os import path\n    def g(ps, fs):\n        a = [path for path in ps]\n        def f():\n            nonlocal path\n            import sys as path\n        return [path for x in fs]\n", (8, "path"), {"sys"}),
            ("a target of the generator expression itself", "from os import path\nxs = ([path for x in fs] for path in zs)\n", (2, "path"), set()),
            # Python reads it as a local of the function, and fails.
            ("in a function in one that imports it", "def g():\n    from os import path\n    def f(ps, fs):\n        a = [path for path in ps]\n        return [path for x in fs]\n", (5, "path"), set()),
            ("in a method of a class in a function that imports it", "from os import sep as path\ndef g():\n    from os import path\n    class A:\n        def f(self, ps, fs):\n            a = [path for path in ps]\n            return [path for x in fs]\n", (7, "path"), set()),
            ("in a lambda in a generator expression that binds it", "from os import path\nxs = ((lambda: ([0 for path in ps], [path for x in fs]))() for path in zs)\n", (2, "path"), set()),
            ("in a lambda in an annotation of a class in a function that imports it", "from os import path\ndef h():\n    import sys as path\n    class A:\n        path = 1\n        y: (path, lambda ps, fs: ([0 for path in ps], [path for _ in fs]))\n", (6, "path"), set()),
            ("in a lambda in an annotation of a class that declares it global, in a function that imports it", "from os import sep as path\ndef h():\n    from os import path\n    class A:\n        global path\n        y: (path, lambda ps, fs: ([0 for path in ps], [path for _ in fs]))\n", (6, "path"), set()),
            ("__class__ in a method", "from os import path as __class__\nclass A:\n    def f(self, ps, fs):\n        a = [0 for __class__ in ps]\n        return [__class__ for x in fs]\n", (5, "__class__"), set()),
            ("in a function in one that has it free", "def h():\n    from os import path\n    def g():\n        path\n        def f(ps, fs):\n            a = [path for path in ps]\n            return [path for x in fs]\n", (7, "path"), set()),
        )  # fmt: skip
        for label, code, (line, name), names in cases:
            with self.subTest(label):
                self.assertEqual(scoped(code, line, name), names)

    def test_annotations_that_python_does_not_evaluate(self) -> None:
        # Those of the variables of a function, and all of them under the
        # future import: read as Python 3.14 would evaluate them without it.
        future = "from __future__ import annotations\n"
        cases = (
            # (label, code, line and name read there, qualified names)
            ("a variable of a function", "def f():\n    from re import match\n    x: match\n", (3, "match"), {RM}),
            ("a variable of a function, of the function around", "def f():\n    from re import match\n    def g():\n        x: match\n", (4, "match"), {RM}),
            ("a variable of a function, free in the function around", "def h():\n    from re import match\n    def f():\n        match\n        def g():\n            x: match\n", (6, "match"), {RM}),
            ("a variable of a method, of the function around the class", "def f():\n    from re import match\n    class A:\n        def g(self):\n            x: match\n", (5, "match"), {RM}),
            ("a variable of a method does not see the class", "from re import match\nclass A:\n    match = 1\n    def g(self):\n        x: match\n", (5, "match"), {RM}),
            ("a variable of a function, global in the function around", "from re import match\ndef f():\n    match(1)\n    def g():\n        x: match\n", (5, "match"), {RM}),
            ("a variable of a method of a generic class in a class that declares it global", "from os import sep as path\ndef h():\n    from os import path\n    class A:\n        global path\n        class B[T](*((path,) and ())):\n            def f(self):\n                x: path\n", (8, "path"), {OP}),
            ("a lambda in an annotation of a variable of a function", "from re import match\ndef f():\n    x: (lambda match: match)\n", (3, "match"), set()),
            ("future: a class reads the names that it binds anywhere", f"{future}from re import match\nclass A:\n    y: match\n    match = 1\n", (4, "match"), set()),
            ("future: a method reads the class", f"{future}from re import match\nclass A:\n    def f(self, y: match): pass\n    match = 1\n", (4, "match"), set()),
            ("future: a generic method reads the class", f"{future}from re import match\nclass A:\n    def f[T](self, y: match): pass\n    match = 1\n", (4, "match"), set()),
            ("future: a function", f"{future}from re import match\ndef f(x: match): pass\n", (3, "match"), {RM}),
            ("future: a lambda hides its parameters", f"{future}from re import match\ndef f(x: (lambda match: match)): pass\n", (3, "match"), set()),
            ("future: a lambda hides *args", f"{future}from re import match\ndef f(x: (lambda *match: match)): pass\n", (3, "match"), set()),
            ("future: a lambda hides what it binds with :=", f"{future}from re import match\ndef f(x: (lambda: (match := 1) and match)): pass\n", (3, "match"), set()),
            ("future: and with := in a comprehension in it", f"{future}from re import match\ndef f(x: (lambda: [(match := y) for y in ys] and match)): pass\n", (3, "match"), set()),
            ("future: and with := in a default of a lambda in it", f"{future}from re import match\ndef f(x: (lambda: (lambda y=(match := 1): y) and match)): pass\n", (3, "match"), set()),
            ("future: not what a lambda in it binds with :=", f"{future}from re import match\ndef f(x: (lambda: (lambda: (match := 1)) and match)): pass\n", (3, "match"), {RM}),
            ("future: a lambda hides **kwargs", f"{future}from re import match\ndef f(x: (lambda **match: match)): pass\n", (3, "match"), set()),
            ("future: a name that the class declares global", f"{future}from re import match\nclass A:\n    global match\n    match = 1\n    def f[T](self, y: match): pass\n", (6, "match"), {RM}),
            ("future: a generic method, a name that the class declares global, in a function that imports it", f"{future}from os import sep as path\ndef g():\n    from os import path\n    class A:\n        global path\n        def f[T](self, y: path): pass\n", (7, "path"), {"os.sep"}),
            ("future: a name that the class has only as a copy, in a function that imports it", f"{future}from os import sep as path\ndef g():\n    from os import path\n    class A:\n        a = [0 for path in ()]\n        y: path\n", (7, "path"), {"os.sep"}),
            ("future: a method, a name that the class has only as a copy", f"{future}from os import sep as path\ndef g():\n    from os import path\n    class A:\n        a = [0 for path in ()]\n        def f(self, y: path): pass\n", (7, "path"), {"os.sep"}),
            ("future: a generic method, a name that the class has only as a copy", f"{future}from os import sep as path\ndef g():\n    from os import path\n    class A:\n        a = [0 for path in ()]\n        def f[T](self, y: path): pass\n", (7, "path"), {"os.sep"}),
            ("future: a name that the class reads in a target", f"{future}from os import sep as path\ndef g():\n    from os import path\n    class A:\n        a = [0 for path.x in ()]\n        y: path\n", (7, "path"), {"os.path"}),
            ("future: a generic method, a name that the class reads in a target", f"{future}from os import sep as path\ndef g():\n    from os import path\n    class A:\n        a = [0 for path.x in ()]\n        def f[T](self, y: path): pass\n", (7, "path"), {"os.path"}),
            ("future: a name that the class declares nonlocal", f"{future}def g():\n    from re import match\n    class A:\n        nonlocal match\n        match = 1\n        def f[T](self, y: match): pass\n", (7, "match"), {RM}),
            ("future: a lambda does not see the class", f"{future}from re import match\nclass A:\n    match = 1\n    y: (lambda: match)\n", (5, "match"), {RM}),
            ("future: a comprehension hides its targets", f"{future}from re import match\nclass A:\n    y: [match for match in ys]\n", (4, "match"), set()),
            ("future: a lambda mangles a private name", f"{future}import os as _C__x\nclass C:\n    y: (lambda: __x)\n", (4, "__x"), {"os"}),
        )  # fmt: skip
        for label, code, (line, name), names in cases:
            with self.subTest(label):
                self.assertEqual(scoped(code, line, name), names)

    def test_what_a_class_gives_its_functions(self) -> None:
        # __class__ is the class, not a name of its namespace: no import binds
        # it, but one under nonlocal __class__ in a function of the class.
        cases = (
            # (label, code, line and name read there, qualified names)
            ("__class__ in a method", "class A:\n    def m(self):\n        return __class__\n", (3, "__class__"), set()),
            ("super()", "class A:\n    def m(self):\n        return super().m()\n", (3, "super"), set()),
            ("__classdict__ in a method", "class A:\n    def m(self):\n        return __classdict__\n", (3, "__classdict__"), set()),
            ("__conditional_annotations__ in a method", "class A:\n    def m(self):\n        return __conditional_annotations__\n", (3, "__conditional_annotations__"), set()),
            ("__class__ that the class binds", "from os import path as __class__\nclass A:\n    __class__ = 1\n    def m(self):\n        return __class__\n", (5, "__class__"), set()),
            ("__class__ in an annotation of a variable of a method", "from os import path as __class__\nclass A:\n    def f(self):\n        x: __class__\n", (4, "__class__"), set()),
            ("__class__ in an annotation of the class, future", "from __future__ import annotations\nfrom os import path as __class__\nclass A:\n    y: __class__\n", (4, "__class__"), set()),
            ("__class__ in an annotation of a method, future", "from __future__ import annotations\nfrom os import path as __class__\nclass A:\n    def m(self, z: __class__): pass\n", (4, "__class__"), set()),
            ("an import under nonlocal __class__", "class A:\n    def m(self):\n        nonlocal __class__\n        import posixpath as __class__\n    def n(self):\n        return __class__\n", (6, "__class__"), {"posixpath"}),
            ("an import of __class__ in a function between", "class A:\n    def m(self):\n        from os import path as __class__\n        def g():\n            return __class__\n", (5, "__class__"), {OP}),
        )  # fmt: skip
        for label, code, (line, name), names in cases:
            with self.subTest(label):
                self.assertEqual(scoped(code, line, name), names)

    def test_private_names(self) -> None:
        # In a class, Python mangles a private name of an import, of what it
        # imports, and of what reads it (Python Language Reference, 6.2.2.1).
        cases = (
            # (label, code, line and name read there, qualified names)
            ("a private import of the module, read in a class", "import os as __x\nclass C:\n    y = __x\n", (3, "__x"), set()),
            ("a private import of the module, read in a method", "import os as __x\nclass C:\n    def m(self):\n        return __x\n", (4, "__x"), set()),
            ("the mangled import of the module", "import os as _C__x\nclass C:\n    y = __x\n", (3, "__x"), {"os"}),
            ("import of a private module", "class C:\n    import __spam\n    y = __spam\n", (3, "__spam"), {"_C__spam"}),
            ("import of a private module, as", "class C:\n    import __a.b as __z\n    y = __z\n", (3, "__z"), {"__a.b"}),
            ("from a private module", "class C:\n    from __spam import x\n    y = x\n", (3, "x"), {"_C__spam.x"}),
            ("from a private module, relative", "class C:\n    from .__m import x\n    y = x\n", (3, "x"), {"._C__m.x"}),
            ("from a dotted private module", "class C:\n    from __a.b import x\n    y = x\n", (3, "x"), {"__a.b.x"}),
            ("a private name from a module", "class C:\n    from spam import __f\n    y = __f\n", (3, "__f"), {"spam._C__f"}),
            ("an inlined comprehension in a class", "class C:\n    from os import path as __p\n    xs = [__p for _ in ys]\n", (3, "__p"), set()),
            ("the target of an inlined comprehension in a class", "import os as _C__p\nclass C:\n    xs = [__p for __p in ys]\n", (3, "__p"), set()),
            # The scope of the type parameters of a generic class mangles only
            # their names.
            ("a type parameter of a generic class", "import os as __T\nclass C[__T](__T): pass\n", (2, "__T"), set()),
            ("a base of a generic class", "from os import path as __b\nclass C[T](__b): pass\n", (2, "__b"), {OP}),
            ("a keyword of a generic class in a class", "from os import path as __b\nclass D:\n    class C[T](k=__b): pass\n", (3, "__b"), {OP}),
            ("a bound of a generic method", "from os import path as _D__b\nclass D:\n    def g[U: __b](self): pass\n", (3, "__b"), {OP}),
        )  # fmt: skip
        for label, code, (line, name), names in cases:
            with self.subTest(label):
                self.assertEqual(scoped(code, line, name), names)

    def test_private_attributes(self) -> None:
        # spam.__f read in a class is spam._C__f.
        cases = (
            # (label, code, the qualified names of the attribute on line 3)
            ("in a class", "import spam\nclass C:\n    y = spam.__f\n", {"spam._C__f"}),
            ("of an attribute", "import spam\nclass C:\n    y = spam.a.__f\n", {"spam.a._C__f"}),
            ("of an attribute of an attribute", "import spam\nclass C:\n    y = spam.a.b.__f\n", {"spam.a.b._C__f"}),
            ("in a method", "import spam\nclass C:\n    def m(self): return spam.__f\n", {"spam._C__f"}),
            ("a name of underscores around", "import spam\nclass C:\n    y = spam.__f__\n", {"spam.__f__"}),
            ("out of a class", "import spam\ndef f():\n    return spam.__f\n", {"spam.__f"}),
        )  # fmt: skip
        for label, code, names in cases:
            with self.subTest(label):
                source = Source.from_text(code)
                table = ImportTable.from_source(source)
                node = max(
                    (
                        n
                        for n in ast.walk(source.tree)
                        if isinstance(n, ast.Attribute) and n.lineno == 3
                    ),
                    key=lambda n: n.end_col_offset or 0,
                )
                self.assertEqual(table.qualified_names(node), names)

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

    def test_bindings_of_the_module_scope(self) -> None:
        # The imports in a function or a class resolve the names, but are not
        # the bindings of the module: one may be under global, or not.
        code = "import a\ndef f():\n    global b\n    import b\nclass C:\n    import c\nif x:\n    import d\n"
        table = ImportTable.from_tree(ast.parse(code))
        self.assertEqual(dict(table.bindings), {"a": {"a"}, "d": {"d"}})
        self.assertEqual(resolve(code, "b.x"), {"b.x"})

    def test_empty_module(self) -> None:
        table = ImportTable.from_tree(ast.parse(""))
        self.assertEqual(dict(table.bindings), {})
