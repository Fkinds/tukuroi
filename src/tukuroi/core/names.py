# Copyright (c) Meta Platforms, Inc. and affiliates.
#
# This source code is licensed under the MIT license found in the
# LICENSE file in the root directory of this source tree.

"""
Qualified names from the imports of a module: after ``import typing as t``,
``t.Callable`` is ``typing.Callable``.

The names follow the scopes of Python, as :mod:`symtable` gives them (#146): an
import in a function or a class binds its name in that scope only, and a
parameter, an assignment or a ``global`` statement decides what a name of a
function is, as Python does. An import of a name that a ``global`` or a
``nonlocal`` statement declares binds it in the scope that the statement names;
one under ``global`` in a function or a class is not one of the ``bindings`` of
the module, which the module has only once that scope runs. A class gives the
functions in it ``__class__`` (and ``__classdict__`` and
``__conditional_annotations__``): a function reads it as the class, which no
import binds, but one under ``nonlocal __class__`` in a function of the class.
The targets of a comprehension hide the names they bind. Within the scope of a
module or of a function, the order of the imports and the uses, and a name
assigned again after its import, are not followed: an import anywhere in the
scope binds its name in all of it. A name imported more than once in a scope
maps to each of the qualified names.

In a class and in the scopes in it, comprehensions too, a private name (``__x``)
is mangled as Python mangles it (Python Language Reference, 6.2.2.1): ``_C__x``,
in the names, the imports and the attributes. ``from spam import __f`` imports
``spam._C__f``, ``import __spam`` and ``from __spam import x`` the module
``_C__spam``, and ``spam.__f`` read in the class is ``spam._C__f``; a dotted name
of a module is not mangled. In the scope of the type parameters of a generic
class, only the names of its type parameters are mangled.

In a class body, a name that the class binds is that of the module before the
first binding of it in the class, as Python looks it up in the globals then
(Python Language Reference, 4.2.2), and that of the class from there on. A
binding is where Python has run what comes before it: the end of an assignment,
an import, an assignment expression, a ``def``, a ``class`` or a ``type``
statement, the iterable of a ``for``, the context of a ``with``, the type of an
``except`` and the pattern of a ``case``. An annotation without a value and
``del`` do not bind. Only the place in the text counts: a read in a loop, in a
branch other than the one that bound the name, after ``del``, after the
``except`` that bound the name, or in an assignment that binds it in an
assignment expression, is taken as it is written.

Annotations, ``type`` statements and the type parameters of functions and
classes have annotation scopes of their own (Python Language Reference, 4.2.3).
In a class, those read the names that the class binds before those of the
module and of the functions around, as Python reads the namespace of the class:
the annotations, the values of ``type`` statements, and the bounds and the
defaults of type parameters are evaluated later (PEP 649, PEP 695), and read
the names that the class binds anywhere in its body; the type parameters of a
generic function or class of the body, with the bases of the class, are
evaluated where they are written, and read those that the class has bound
before them. A lambda or a comprehension in them does not see the names of the
class.

An annotation that Python does not evaluate, that of a variable in a function or
any annotation under ``from __future__ import annotations``, is read as if
Python evaluated it where it is written, as 3.14 does without the future
import: in a class, with the names that the class binds anywhere in its body. A
lambda in it still hides its parameters and the names that it binds with
``:=``, a comprehension its targets, and neither sees the names of a class. A
comprehension or a lambda in it that reads a target of a comprehension in it
reads the name around: evaluated there, Python would read a local of the scope
that symtable makes of the target (PEP 709), and fail where a function around
binds the name.

A text that ``symtable`` does not take, though :mod:`ast` parses it (such as
``nonlocal`` at the level of the module), gets one table for the whole module:
an import anywhere binds its name everywhere, though the ``bindings`` of the
module are only the imports at its level.
"""

import ast
import symtable
from collections import defaultdict
from collections.abc import Iterable, Iterator, Mapping
from dataclasses import dataclass, field, replace
from types import MappingProxyType
from typing import TYPE_CHECKING, Literal, Self

if TYPE_CHECKING:
    from .source import Source

_EMPTY: frozenset[str] = frozenset()
_TYPE = symtable.SymbolTableType
_CLASS = _TYPE.CLASS
# What a class gives the functions in it, outside its namespace: a method reads
# __class__ as a free variable (Python Data Model, "Creating the class object").
_CELLS = frozenset({"__class__", "__classdict__", "__conditional_annotations__"})
type _Kind = Literal[
    "class",
    "function",
    "comprehension",
    "type parameters",
    "annotation",
    "type alias",
    "type variable",
]
type _Names = Mapping[str, frozenset[str]]
# The kinds of the other scopes that a table has in it: not a module.
_KINDS: Mapping[symtable.SymbolTableType, _Kind] = MappingProxyType(
    {
        _CLASS: "class",
        _TYPE.TYPE_PARAMETERS: "type parameters",
        _TYPE.ANNOTATION: "annotation",
        _TYPE.TYPE_ALIAS: "type alias",
        _TYPE.TYPE_VARIABLE: "type variable",
    }
)


@dataclass(frozen=True, slots=True)
class _Private:
    """
    How a scope in a class mangles a private name (``__x``): by the name of
    the class (Python Language Reference, 6.2.2.1). In the scope of the type
    parameters of a generic class, only the names in ``only``.
    """

    owner: str
    only: frozenset[str] | None = None

    def mangle(self, name: str) -> str:
        if not name.startswith("__") or name.endswith("__") or "." in name:
            return name
        if self.only is not None and name not in self.only:
            return name
        owner = self.owner.lstrip("_")
        return f"_{owner}{name}" if owner else name


@dataclass(frozen=True, slots=True)
class ImportTable:
    """
    The qualified names that the imports of a module bind: ``bindings``, those
    that the code of the module scope binds, and the name of each node of the
    tree, by its scope.
    """

    bindings: _Names
    _resolved: Mapping[int, frozenset[str]] = field(
        default=MappingProxyType({}), compare=False, repr=False
    )
    # How each name read in a class mangles the attributes read through it.
    _private: Mapping[int, _Private] = field(
        default=MappingProxyType({}), compare=False, repr=False
    )
    # The imports of a name that the module has only once what imports it under
    # global runs, or, without the scopes, those of the functions and the
    # classes: add_import neither imports nor uses another thing as the name.
    _deferred: _Names = field(default=MappingProxyType({}), compare=False, repr=False)
    # Without the scopes: the imports of the whole module, for each name.
    _everywhere: _Names | None = field(default=None, compare=False, repr=False)

    @classmethod
    def from_source(cls, source: Source) -> Self:
        """
        The table of the imports of ``source``. A star import binds nothing; a
        relative import keeps its dots (``.typing.Callable``).
        """
        try:
            top = symtable.symtable(source.text, "<source>", "exec")
        except SyntaxError:
            return cls.from_tree(source.tree)
        scopes = _Scopes(top)
        scopes.walk(source.tree, _Where(top, top))
        resolved: dict[int, frozenset[str]] = {}
        private: dict[int, _Private] = {}
        for node, where in scopes.uses:
            resolved[id(node)] = scopes.resolve(node, where)
            if where.private is not None:
                private[id(node)] = where.private
        return cls(
            scopes.bindings(top),
            MappingProxyType(resolved),
            MappingProxyType(private),
            _frozen(scopes.deferred),
        )

    @classmethod
    def from_tree(cls, tree: ast.Module) -> Self:
        """
        One table for the whole module of ``tree``, without its scopes: an
        import anywhere binds its name everywhere. The ``bindings`` are those
        of the module scope, out of the functions and the classes.
        """
        module: defaultdict[str, set[str]] = defaultdict(set)
        nested: defaultdict[str, set[str]] = defaultdict(set)
        everywhere: defaultdict[str, set[str]] = defaultdict(set)
        todo: list[tuple[ast.AST, bool]] = [(tree, False)]
        while todo:
            node, inside = todo.pop()
            if isinstance(node, (ast.Import, ast.ImportFrom)):
                for name, qualified in bound(node):
                    (nested if inside else module)[name].add(qualified)
                    everywhere[name].add(qualified)
                continue
            inside = inside or isinstance(
                node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)
            )
            todo.extend((child, inside) for child in ast.iter_child_nodes(node))
        return cls(
            _frozen(module), _deferred=_frozen(nested), _everywhere=_frozen(everywhere)
        )

    def qualified_names(self, node: ast.expr) -> frozenset[str]:
        """
        The qualified names of ``node``: a name, or attributes of a name. Any
        other node, and a name that no import binds in its scope, has none. A
        name that is not a node of the tree, such as one made by a rule, is
        taken as a name of the module scope.
        """
        if isinstance(node, ast.Name):
            found = self._resolved.get(id(node))
            if found is not None:
                return found
            names = self.bindings if self._everywhere is None else self._everywhere
            return names.get(node.id, _EMPTY)
        if isinstance(node, ast.Attribute):
            bases = self.qualified_names(node.value)
            if not bases:
                return _EMPTY
            attribute = self._attribute(node)
            return frozenset(f"{base}.{attribute}" for base in bases)
        return _EMPTY

    def _attribute(self, node: ast.Attribute) -> str:
        """
        The name of the attribute of ``node``, mangled as the name it is read
        through. In a bound or a default of a type parameter of a generic class,
        that is by the type parameters before it, as symtable mangles the names
        there; Python mangles the attributes there by all of them.
        """
        root = node.value
        while isinstance(root, ast.Attribute):
            root = root.value
        private = self._private.get(id(root))
        return node.attr if private is None else private.mangle(node.attr)


def bound(node: ast.Import | ast.ImportFrom) -> Iterator[tuple[str, str]]:
    """The names that ``node`` binds, with their qualified names."""
    return _bound_in(node, None)


def _bound_in(
    node: ast.Import | ast.ImportFrom, private: _Private | None
) -> Iterator[tuple[str, str]]:
    """The names that ``node`` binds, mangled by ``private``, with their qualified names."""
    if isinstance(node, ast.Import):
        for alias in node.names:
            module = _mangle(private, alias.name)
            if alias.asname:
                yield _mangle(private, alias.asname), module
            else:
                # "import a.b.c" binds "a", the package: unlike "import __a",
                # "import __a.b" imports __a, though it binds _C__a.
                top = alias.name.partition(".")[0]
                yield _mangle(private, top), module if top == alias.name else top
        return
    dots = "." * node.level
    module = f"{dots}{_mangle(private, node.module)}." if node.module else dots
    for alias in node.names:
        if alias.name != "*":
            name = _mangle(private, alias.name)
            yield _mangle(private, alias.asname or alias.name), module + name


def _mangle(private: _Private | None, name: str) -> str:
    return name if private is None else private.mangle(name)


def _frozen(found: Mapping[str, Iterable[str]]) -> _Names:
    return MappingProxyType({name: frozenset(names) for name, names in found.items()})


def _lookup(table: symtable.SymbolTable, name: str) -> symtable.Symbol | None:
    try:
        return table.lookup(name)
    except KeyError:
        return None


@dataclass(frozen=True, slots=True)
class _Cell:
    """What the class of ``table`` gives the functions in it as ``__class__``."""

    table: symtable.SymbolTable


type _Scope = symtable.SymbolTable | _Cell


@dataclass(frozen=True, slots=True)
class _Where:
    """
    Where a node is evaluated: the table that it reads its names in, and the
    table that has the tables of the scopes in it, if symtable made them.
    """

    table: symtable.SymbolTable
    scopes: symtable.SymbolTable | None
    # The names that the scopes without a table of their own hide.
    hidden: frozenset[str] = _EMPTY
    # The names that inlined comprehensions around bind: a free variable of
    # a scope in them, as a lambda, reads theirs (PEP 709).
    closed: frozenset[str] = _EMPTY
    private: _Private | None = None
    # The class whose names an annotation scope reads first.
    sees: symtable.SymbolTable | None = None
    # Whether that scope runs where it is written, and not later.
    eager: bool = False
    # In an annotation that Python does not evaluate: symtable has no names.
    unevaluated: bool = False


class _Scopes:
    """
    The walk of a tree along the tables of :mod:`symtable`: the imports of
    each table, the parent of each table, and each name with where it is read.
    """

    # The tables are by their identifiers: symtable keeps the objects of the
    # tables in a weak dictionary, and gives the id() of one walked and freed
    # to another, as the walk takes each from the list of its parent.

    def __init__(self, top: symtable.SymbolTable) -> None:
        self.top = top
        self.imports: defaultdict[int, defaultdict[str, set[str]]] = defaultdict(
            lambda: defaultdict(set)
        )
        # The imports under nonlocal of what a class gives its functions.
        self.cells: defaultdict[int, defaultdict[str, set[str]]] = defaultdict(
            lambda: defaultdict(set)
        )
        self.parents: dict[int, symtable.SymbolTable] = {}
        self.uses: list[tuple[ast.Name, _Where]] = []
        # The imports under global in a function or a class: of the module,
        # but not of its bindings.
        self.deferred: defaultdict[str, set[str]] = defaultdict(set)
        # Where each class body first binds each name, by the table of the class.
        self.bound_at: dict[int, dict[str, tuple[int, int]]] = {}
        # The targets of each comprehension that has a table.
        self.targets: dict[int, frozenset[str]] = {}
        # The scope of the annotations of the variables of each scope: one
        # for all of them.
        self._annotations: dict[int, symtable.SymbolTable | None] = {}
        # The children of each table not taken yet, by name, line and kind.
        self._children: dict[
            int, dict[tuple[str, int, _Kind], list[symtable.SymbolTable]]
        ] = {}

    def bindings(self, table: symtable.SymbolTable) -> _Names:
        return _frozen(self.imports[table.get_id()])

    def walk(self, node: ast.AST, where: _Where) -> None:
        """Walk ``node``, evaluated ``where``, in the order of symtable."""
        match node:
            case ast.Name():
                self.uses.append((node, where))
            case ast.Import() | ast.ImportFrom():
                self._import(node, where)
            case ast.AnnAssign(target=target, annotation=annotation, value=value):
                self.walk(target, where)
                self._annotation(annotation, where)
                if value is not None:
                    self.walk(value, where)
            case ast.TypeAlias():
                self._type_alias(node, where)
            case ast.FunctionDef() | ast.AsyncFunctionDef():
                self._function(node, where)
            case ast.ClassDef():
                self._class(node, where)
            case ast.Lambda():
                self._lambda(node, where)
            case ast.GeneratorExp():
                self._comprehension(node, where, "genexpr")
            case ast.ListComp() | ast.SetComp() | ast.DictComp():
                self._comprehension(node, where, type(node).__name__.lower())
            case _:
                self._each(ast.iter_child_nodes(node), where)

    def _each(self, nodes: Iterable[ast.AST], where: _Where) -> None:
        for child in nodes:
            self.walk(child, where)

    def _import(self, node: ast.Import | ast.ImportFrom, where: _Where) -> None:
        table = where.table
        for name, qualified in _bound_in(node, where.private):
            owner = self._owner(name, table)
            if isinstance(owner, _Cell):
                self.cells[owner.table.get_id()][name].add(qualified)
            elif owner is self.top and table is not self.top:
                self.deferred[name].add(qualified)
            else:
                self.imports[owner.get_id()][name].add(qualified)

    def _annotation(self, annotation: ast.expr, where: _Where) -> None:
        """
        The annotation of a variable, in the scope of the annotations of the
        variables of ``where``: one for all of them, which Python evaluates in
        a module and a class only. Under ``from __future__ import annotations``,
        symtable makes no table for them, nor for the scopes in them.
        """
        key = where.table.get_id()
        if key not in self._annotations:
            self._annotations[key] = self._child(
                where.scopes, "__annotate__", annotation.lineno, "annotation"
            )
        scope = self._annotations[key]
        if scope is None:
            self.walk(annotation, replace(where, scopes=None, unevaluated=True))
        elif where.table.get_type() == _TYPE.FUNCTION:
            # symtable has the scopes in it, but none of its names.
            self.walk(annotation, replace(where, scopes=scope, unevaluated=True))
        else:
            sees = where.table if where.table.get_type() == _CLASS else None
            self.walk(
                annotation, _Where(scope, scope, private=where.private, sees=sees)
            )

    def _function(
        self, node: ast.FunctionDef | ast.AsyncFunctionDef, where: _Where
    ) -> None:
        # The defaults and the decorators are evaluated where the function is
        # defined, out of the scope of its type parameters.
        self._each(_defaults(node.args), where)
        self._each(node.decorator_list, where)
        outer = self._type_parameters(node, node.name, where, None)
        self._signature(node, outer)
        inner = self._scope(outer.scopes, node.name, node.lineno, "function")
        self._each(node.body, _Where(inner, inner, private=where.private))

    def _signature(
        self, node: ast.FunctionDef | ast.AsyncFunctionDef, outer: _Where
    ) -> None:
        """
        The annotations of the parameters and of the return of ``node``, in a
        scope that symtable makes for each function, but under ``from
        __future__ import annotations``.
        """
        scope = self._child(outer.scopes, "__annotate__", node.lineno, "annotation")
        if scope is None:
            where = replace(outer, scopes=None, eager=False, unevaluated=True)
        else:
            sees = outer.table if outer.table.get_type() == _CLASS else outer.sees
            where = _Where(scope, scope, private=outer.private, sees=sees)
        self._each(_annotations(node), where)

    def _class(self, node: ast.ClassDef, where: _Where) -> None:
        self._each(node.decorator_list, where)
        outer = self._type_parameters(node, node.name, where, node.name)
        self._each(node.bases, outer)
        self._each(node.keywords, outer)
        inner = self._scope(outer.scopes, node.name, node.lineno, "class")
        private = _Private(node.name)
        found = _Bindings(private)
        found.visit_body(node.body)
        self.bound_at[inner.get_id()] = found.points
        self._each(node.body, _Where(inner, inner, private=private))

    def _type_alias(self, node: ast.TypeAlias, where: _Where) -> None:
        self.walk(node.name, where)
        name = node.name.id
        outer = self._type_parameters(node, name, where, None)
        inner = self._scope(outer.scopes, name, node.lineno, "type alias")
        sees = where.table if where.table.get_type() == _CLASS else None
        self.walk(node.value, _Where(inner, inner, private=outer.private, sees=sees))

    def _type_parameters(
        self,
        node: ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef | ast.TypeAlias,
        name: str,
        where: _Where,
        owner: str | None,
    ) -> _Where:
        """
        Where the scope of the type parameters of ``node`` (PEP 695) evaluates
        what is in it, or ``where`` without one. ``owner`` is the name of a
        generic class: it mangles there the names of its type parameters only.
        """
        if not node.type_params:
            return where
        table = self._scope(where.scopes, name, node.lineno, "type parameters")
        sees = where.table if where.table.get_type() == _CLASS else None
        scope = _Where(table, table, private=where.private, sees=sees, eager=True)
        names: list[str] = []
        for parameter in node.type_params:
            parameter_name, values = _bounds(parameter)
            if owner is not None:
                names.append(parameter_name)
                scope = replace(scope, private=_Private(owner, frozenset(names)))
            for value in values:
                bound_scope = self._scope(
                    table, parameter_name, value.lineno, "type variable"
                )
                inner = _Where(
                    bound_scope, bound_scope, private=scope.private, sees=sees
                )
                self.walk(value, inner)
        return scope

    def _lambda(self, node: ast.Lambda, where: _Where) -> None:
        self._each(_defaults(node.args), where)
        inner = self._child(where.scopes, "lambda", node.lineno, "function")
        if inner is not None:
            self.walk(node.body, self._inside(inner, where))
            return
        # Without a table, in an annotation that Python does not evaluate.
        bound = [a.arg for a in _parameters(node.args)] + list(_assigned(node.body))
        hidden = where.hidden | {_mangle(where.private, name) for name in bound}
        self.walk(node.body, self._out_of_class(replace(where, hidden=hidden)))

    def _comprehension(
        self,
        node: ast.GeneratorExp | ast.ListComp | ast.SetComp | ast.DictComp,
        where: _Where,
        name: str,
    ) -> None:
        # The first iterable is evaluated outside the comprehension.
        first, *rest = node.generators
        self.walk(first.iter, where)
        table = self._child(where.scopes, name, node.lineno, "comprehension")
        targets = _targets(node, where.private)
        if table is None:
            # Inlined (PEP 709), or without a table: its targets hide the
            # names of the scope, and it has the children of its tables.
            hidden = where.hidden | targets
            inside = self._out_of_class(replace(where, hidden=hidden))
        else:
            self.targets[table.get_id()] = targets
            inside = self._inside(table, where)
        self.walk(first.target, inside)
        self._each(first.ifs, inside)
        for generator in rest:
            self.walk(generator.target, inside)
            self.walk(generator.iter, inside)
            self._each(generator.ifs, inside)
        if isinstance(node, ast.DictComp):
            # With unpacking (PEP 798, Python 3.15), as {**d for d in ds}, the
            # value is None (#179).
            self._each(filter(None, [node.value, node.key]), inside)
        else:
            self.walk(node.elt, inside)

    def _inside(self, table: symtable.SymbolTable, where: _Where) -> _Where:
        """
        Where the lambda or the comprehension of ``table``, in ``where``,
        evaluates its names: the names that inlined comprehensions around bind
        are still theirs, but for those that ``table`` binds itself.
        """
        around = where.closed | where.hidden
        closed = frozenset(
            name
            for name in around
            if (symbol := _lookup(table, name)) is None or not symbol.is_local()
        )
        return _Where(table, table, private=where.private, closed=closed)

    def _out_of_class(self, where: _Where) -> _Where:
        """``where`` for a scope in it without a table: it does not see a class."""
        table = where.table
        while table.get_type() == _CLASS:
            table = self.parents.get(table.get_id(), self.top)
        return replace(where, table=table, sees=None, eager=False)

    def _child(
        self, table: symtable.SymbolTable | None, name: str, line: int, kind: _Kind
    ) -> symtable.SymbolTable | None:
        """
        The child of ``table`` of the kind ``kind`` for the scope ``name`` that
        starts on ``line``, the next one of them in their order, or ``None`` if
        there is none. The kind tells a class or a function from a
        comprehension inlined on its line (PEP 709), which has no table:
        ``class listcomp(k=[...])``, ``def listcomp(k=[...])``.
        """
        if table is None:
            return None
        if table.get_id() not in self._children:
            children: dict[tuple[str, int, _Kind], list[symtable.SymbolTable]] = {}
            for child in table.get_children():
                key = (child.get_name(), child.get_lineno(), _kind(child))
                children.setdefault(key, []).append(child)
            self._children[table.get_id()] = children
        children = self._children[table.get_id()]
        # Python 3.15 names the tables of lambdas and comprehensions <lambda>,
        # <genexpr>; 3.14, lambda, genexpr.
        found = children.get((name, line, kind)) or children.get(
            (f"<{name}>", line, kind)
        )
        if not found:
            return None
        child = found.pop(0)
        self.parents[child.get_id()] = table
        return child

    def _scope(
        self, table: symtable.SymbolTable | None, name: str, line: int, kind: _Kind
    ) -> symtable.SymbolTable:
        """The child of ``table`` that symtable makes for each scope of ``kind``."""
        found = self._child(table, name, line, kind)
        if found is None:
            raise AssertionError(f"symtable makes the {kind} scope of {name}")
        return found

    def resolve(self, name: ast.Name, where: _Where) -> frozenset[str]:
        """The qualified names of ``name``, read ``where``."""
        key = _mangle(where.private, name.id)
        if key in where.hidden:
            return _EMPTY
        table = where.table
        symbol = _lookup(table, key)
        if symbol is not None and symbol.is_declared_global():
            return self._of(self.top, key)
        seen = self._seen(name, key, where)
        if seen is not None and (symbol is None or not symbol.is_local()):
            return self._of(seen, key)
        if symbol is None:
            return self._of(self._unrecorded(key, table), key)
        if symbol.is_local() and self._copied(key, table, symbol):
            # Read in a class, but for its comprehensions: by an annotation
            # that Python does not evaluate, as from a scope that sees the class.
            if table.get_type() == _CLASS:
                return self._of(self.top, key)
            return self._of(self._comprehended(key, table), key)
        if self._unbound(name, key, table, symbol, where):
            return self._of(self.top, key)
        if symbol.is_free():
            if key in where.closed:
                return _EMPTY
            return self._of(self._binder(symbol.get_name(), table), key)
        if symbol.is_local():
            return self._of(table, key)
        # Left: a global that the scope does not declare.
        return self._of(self.top, key)

    def _seen(
        self, name: ast.Name, key: str, where: _Where
    ) -> symtable.SymbolTable | None:
        """
        Where ``name`` is read in an annotation scope that sees a class (Python
        Language Reference, 4.2.3): in the class, where it binds the name, not
        as global or nonlocal, and before ``name`` if the scope runs where it is
        written; in the module, where the class declares it global, or has it
        only as a copy (``_copied``), which its namespace never gets.
        """
        if where.sees is None:
            return None
        symbol = _lookup(where.sees, key)
        if symbol is None or symbol.is_nonlocal():
            return None
        if symbol.is_declared_global() or (
            symbol.is_local() and self._copied(key, where.sees, symbol)
        ):
            return self.top
        bound = self.bound_at[where.sees.get_id()].get(key)
        if bound is None:
            return None
        if where.eager and (name.lineno, name.col_offset) < bound:
            return None
        return where.sees

    def _unbound(
        self,
        name: ast.Name,
        key: str,
        table: symtable.SymbolTable,
        symbol: symtable.Symbol,
        where: _Where,
    ) -> bool:
        """
        Whether ``name`` is read in a class body before the class binds it:
        Python looks it up in the globals then, past the functions around the
        class (Python Language Reference, 4.2.2). An annotation that Python
        does not evaluate is read as if once the body has run.
        """
        if table.get_type() != _CLASS or not symbol.is_local():
            return False
        bound = self.bound_at[table.get_id()].get(key)
        if bound is None:
            return True
        # Not the module's names and the class's both, where a loop, a branch,
        # del or an except may give either: a read after a binding in straight
        # code, the common case, would get the module's names too.
        return not where.unevaluated and (name.lineno, name.col_offset) < bound

    def _unrecorded(self, key: str, table: symtable.SymbolTable) -> _Scope:
        """
        The scope of a name that symtable has not recorded in ``table``, in an
        annotation that Python does not evaluate, as Python would find it from
        a scope of its own in ``table``: what binds it from ``table`` out, but
        through the cell of a function between that has it as a copy
        (``_copied``), or the module.
        """
        copy, binder = self._around(key, table)
        if binder is None:
            return self.top
        return binder if copy is None else copy

    def _comprehended(self, key: str, table: symtable.SymbolTable) -> _Scope:
        """
        The scope of a name read in a comprehension inlined in ``table`` (PEP
        709), that another one binds: symtable copies it to ``table`` as a name
        of ``table``, but Python reads it as from a scope of its own, which
        does not see such copies. Where a function around binds it, Python
        reads it in ``table`` all the same: in a cell that only an import under
        nonlocal in a function in ``table`` binds, else as a local that nothing
        binds, and fails. In a class, the comprehensions are read in the scope
        around it.
        """
        _, binder = self._around(key, self.parents.get(table.get_id()))
        return self.top if binder is None else table

    def _around(
        self, key: str, table: symtable.SymbolTable | None
    ) -> tuple[symtable.SymbolTable | None, _Scope | None]:
        """
        For a name read in a scope in ``table``, that has it at most as a copy,
        from ``table`` out: the first function that has it as a copy, and what
        binds it, or ``None`` for the module. A class binds only what it gives
        the scopes in it, such as ``__class__``.
        """
        copy = None
        while table is not None and table is not self.top:
            symbol = _lookup(table, key)
            if table.get_type() == _CLASS:
                if key in _CELLS:
                    return copy, _Cell(table)
            elif symbol is None:
                pass
            elif symbol.is_local():
                # Only a copy of a name that a target binds is local: one of a
                # name read in a target is free or global, and passes it on.
                if not self._copied(key, table, symbol):
                    return copy, table
                copy = copy or table
            elif symbol.is_free():
                return copy, self._binder(symbol.get_name(), table)
            # A scope that sees a class has a name global where the class has
            # it global or binds it, yet the functions around still bind it for
            # the scopes in it: only a function declares it global for them.
            elif symbol.is_declared_global() and table.get_type() == _TYPE.FUNCTION:
                return None, None
            table = self.parents.get(table.get_id())
        return None, None

    def _copied(
        self, key: str, table: symtable.SymbolTable, symbol: symtable.Symbol
    ) -> bool:
        """
        Whether symtable has copied ``symbol`` to ``table`` from a comprehension
        inlined in it (PEP 709): a name in its targets, bound or read there.
        """
        return symbol.is_comp_iter() and key not in self.targets.get(table.get_id(), ())

    def _owner(self, name: str, table: symtable.SymbolTable) -> _Scope:
        """
        Where an import of ``name`` in ``table`` binds it: in the module under
        ``global``, in what binds it around under ``nonlocal``, or in ``table``.
        """
        symbol = table.lookup(name)
        if symbol.is_declared_global():
            return self.top
        if symbol.is_nonlocal():
            return self._binder(symbol.get_name(), table)
        return table

    def _binder(self, name: str, table: symtable.SymbolTable) -> _Scope:
        """
        What binds a free variable of ``table``, by its name in symtable
        (mangled where it is read): the first function around that binds it.
        symtable passes it through the scopes between, as a free variable of
        each. A class binds no name for the functions in it, but what it
        gives them, such as ``__class__``.
        """
        parent = self.parents.get(table.get_id())
        while parent is not None:
            if parent.get_type() == _CLASS:
                if name in _CELLS:
                    return _Cell(parent)
            elif parent.lookup(name).is_local():
                return parent
            parent = self.parents.get(parent.get_id())
        raise AssertionError(f"a function around a free variable binds it: {name}")

    def _of(self, scope: _Scope, name: str) -> frozenset[str]:
        if isinstance(scope, _Cell):
            return frozenset(self.cells[scope.table.get_id()].get(name, ()))
        found = self.imports[scope.get_id()].get(name, set())
        if scope is self.top:
            found = found | self.deferred.get(name, set())
        return frozenset(found)


class _Bindings(ast.NodeVisitor):
    """
    Where a class body first binds each name, mangled by ``private``: the end
    of what Python runs before it binds the name, such as the statement of an
    assignment, or the iterable of a ``for``. The scopes of their own in the
    body (functions, classes, lambdas) bind nothing in it.
    """

    def __init__(self, private: _Private) -> None:
        self.private = private
        self.points: dict[str, tuple[int, int]] = {}

    def visit_body(self, body: list[ast.stmt]) -> None:
        for statement in body:
            self.visit(statement)

    def bind(self, name: str, after: ast.stmt | ast.expr | ast.pattern) -> None:
        line, column = after.end_lineno, after.end_col_offset
        if line is None or column is None:
            raise AssertionError("a node of a parsed tree has its end")
        point = (line, column)
        name = self.private.mangle(name)
        if name not in self.points or point < self.points[name]:
            self.points[name] = point

    def bind_targets(self, target: ast.expr, after: ast.stmt | ast.expr) -> None:
        """Bind the names of ``target``: not those in an attribute or a subscript."""
        match target:
            case ast.Name(id=name):
                self.bind(name, after)
            case ast.Tuple(elts=elements) | ast.List(elts=elements):
                for element in elements:
                    self.bind_targets(element, after)
            case ast.Starred(value=value):
                self.bind_targets(value, after)

    def visit_Assign(self, node: ast.Assign) -> None:
        self.generic_visit(node)
        for target in node.targets:
            self.bind_targets(target, node)

    def visit_AugAssign(self, node: ast.AugAssign) -> None:
        self.generic_visit(node)
        self.bind_targets(node.target, node)

    def visit_AnnAssign(self, node: ast.AnnAssign) -> None:
        self.generic_visit(node)
        if node.value is not None:
            self.bind_targets(node.target, node)

    def visit_For(self, node: ast.For) -> None:
        self.visit(node.iter)
        self.bind_targets(node.target, node.iter)
        self.visit_body(node.body)
        self.visit_body(node.orelse)

    def visit_With(self, node: ast.With) -> None:
        for item in node.items:
            self.visit(item.context_expr)
            if item.optional_vars is not None:
                self.bind_targets(item.optional_vars, item.context_expr)
        self.visit_body(node.body)

    def visit_ExceptHandler(self, node: ast.ExceptHandler) -> None:
        if node.type is not None:
            self.visit(node.type)
            if node.name is not None:
                self.bind(node.name, node.type)
        self.visit_body(node.body)

    def visit_match_case(self, node: ast.match_case) -> None:
        for pattern in ast.walk(node.pattern):
            match pattern:
                case ast.MatchAs(name=str(name)) | ast.MatchStar(name=str(name)):
                    self.bind(name, node.pattern)
                case ast.MatchMapping(rest=str(name)):
                    self.bind(name, node.pattern)
        self.generic_visit(node)

    def visit_NamedExpr(self, node: ast.NamedExpr) -> None:
        self.visit(node.value)
        self.bind(node.target.id, node)

    def visit_Import(self, node: ast.Import) -> None:
        for name, _ in bound(node):
            self.bind(name, node)

    def visit_ImportFrom(self, node: ast.ImportFrom) -> None:
        for name, _ in bound(node):
            self.bind(name, node)

    def visit_FunctionDef(self, node: ast.FunctionDef | ast.AsyncFunctionDef) -> None:
        for child in [*node.decorator_list, *_defaults(node.args)]:
            self.visit(child)
        self.bind(node.name, node)

    visit_AsyncFunctionDef = visit_FunctionDef

    def visit_ClassDef(self, node: ast.ClassDef) -> None:
        for child in [*node.decorator_list, *node.bases, *node.keywords]:
            self.visit(child)
        self.bind(node.name, node)

    def visit_Lambda(self, node: ast.Lambda) -> None:
        for child in _defaults(node.args):
            self.visit(child)

    def visit_TypeAlias(self, node: ast.TypeAlias) -> None:
        self.bind(node.name.id, node)


def _kind(table: symtable.SymbolTable) -> _Kind:
    """The kind of scope of ``table``: a comprehension takes its iterable as ``.0``."""
    if isinstance(table, symtable.Function):
        return "comprehension" if ".0" in table.get_parameters() else "function"
    return _KINDS[table.get_type()]


def _assigned(node: ast.expr) -> Iterator[str]:
    """
    The names that the assignment expressions in ``node``, the body of a
    lambda, bind in the lambda (PEP 572): in its comprehensions too, and in the
    defaults of a lambda in it, which it evaluates, but not in their bodies.
    """
    nodes: list[ast.AST] = [node]
    while nodes:
        child = nodes.pop()
        if isinstance(child, ast.NamedExpr):
            yield child.target.id
        if isinstance(child, ast.Lambda):
            nodes.extend(_defaults(child.args))
        else:
            nodes.extend(ast.iter_child_nodes(child))


def _targets(
    node: ast.GeneratorExp | ast.ListComp | ast.SetComp | ast.DictComp,
    private: _Private | None,
) -> frozenset[str]:
    """
    The names that the targets of the comprehension ``node`` bind, mangled by
    ``private``: not those read in them, as ``cache`` in ``cache[0]``.
    """
    return frozenset(
        _mangle(private, n.id)
        for generator in node.generators
        for n in ast.walk(generator.target)
        if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Store)
    )


def _bounds(parameter: ast.type_param) -> tuple[str, list[ast.expr]]:
    """The name of ``parameter``, with its bound and its default, in their order."""
    match parameter:
        case ast.TypeVar(name=name, bound=bound, default_value=default):
            return name, [v for v in (bound, default) if v is not None]
        case (
            ast.ParamSpec(name=name, default_value=default)
            | ast.TypeVarTuple(name=name, default_value=default)
        ):
            return name, [default] if default is not None else []
    raise AssertionError(f"a type parameter is of one of three kinds: {parameter}")


def _defaults(arguments: ast.arguments) -> list[ast.expr]:
    """The default values of ``arguments``."""
    return [*arguments.defaults, *(d for d in arguments.kw_defaults if d is not None)]


def _parameters(arguments: ast.arguments) -> list[ast.arg]:
    """The parameters of ``arguments``."""
    return [
        *arguments.posonlyargs,
        *arguments.args,
        *(a for a in (arguments.vararg,) if a is not None),
        *arguments.kwonlyargs,
        *(a for a in (arguments.kwarg,) if a is not None),
    ]


def _annotations(node: ast.FunctionDef | ast.AsyncFunctionDef) -> list[ast.expr]:
    """
    The annotations of the parameters and of the return of ``node``, in the
    order of symtable: the variadic ones before the keyword-only ones.
    """
    arguments = node.args
    every = [
        *arguments.posonlyargs,
        *arguments.args,
        *(a for a in (arguments.vararg, arguments.kwarg) if a is not None),
        *arguments.kwonlyargs,
    ]
    found = [a.annotation for a in every if a.annotation is not None]
    return found + ([node.returns] if node.returns is not None else [])
