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
the module, which the module has only once that scope runs. In a class and its
functions, a private name (``__x``) is found in the table of its scope as
Python mangles it (``_C__x``); the imports are still matched to it by the name
as written. The targets of a comprehension hide the names they bind. Within the
scope of a module or of a function, the order of the imports and the uses, and
a name assigned again after its import, are not followed: an import anywhere in
the scope binds its name in all of it. A name imported more than once in a
scope maps to each of the qualified names.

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
assignment expression, is taken as it is written. The annotations of the body
and of its functions, and the values of its ``type`` statements and the bounds
and the defaults of their type parameters, are evaluated later (PEP 649, PEP
695): they read the names that the class binds anywhere in its body, and
otherwise those of the module. The scopes of the type parameters of a function
or a class of the body do not see the names of the class, though Python lets
them: the annotations, the bounds and the bases there are read as in the
module.

A text that ``symtable`` does not take, though :mod:`ast` parses it (such as
``nonlocal`` at the level of the module), gets one table for the whole module:
an import anywhere binds its name everywhere.
"""

import ast
import symtable
from collections import defaultdict
from collections.abc import Iterable, Iterator, Mapping
from dataclasses import dataclass, field
from types import MappingProxyType
from typing import TYPE_CHECKING, Literal, Self

if TYPE_CHECKING:
    from .source import Source

_EMPTY: frozenset[str] = frozenset()
_CLASS = symtable.SymbolTableType.CLASS
type _Kind = Literal["class", "function", "comprehension", "type parameters", "other"]


@dataclass(frozen=True, slots=True)
class ImportTable:
    """
    The qualified names that the imports of a module bind: ``bindings``, those
    that the code of the module scope binds, and the name of each node of the
    tree, by its scope.
    """

    bindings: Mapping[str, frozenset[str]]
    _resolved: Mapping[int, frozenset[str]] = field(
        default=MappingProxyType({}), compare=False, repr=False
    )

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
        scopes.walk(source.tree, top, _EMPTY)
        resolved = {
            id(node): scopes.resolve(node, table, hidden)
            for node, table, hidden in scopes.uses
        }
        return cls(scopes.bindings(top), MappingProxyType(resolved))

    @classmethod
    def from_tree(cls, tree: ast.Module) -> Self:
        """
        One table for the whole module of ``tree``, without its scopes: an
        import anywhere binds its name everywhere.
        """
        found: defaultdict[str, set[str]] = defaultdict(set)
        for node in ast.walk(tree):
            if isinstance(node, (ast.Import, ast.ImportFrom)):
                for name, qualified in bound(node):
                    found[name].add(qualified)
        bindings = {name: frozenset(names) for name, names in found.items()}
        return cls(MappingProxyType(bindings))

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
            return self.bindings.get(node.id, _EMPTY)
        if isinstance(node, ast.Attribute):
            bases = self.qualified_names(node.value)
            return frozenset(f"{base}.{node.attr}" for base in bases)
        return _EMPTY


def bound(node: ast.Import | ast.ImportFrom) -> Iterator[tuple[str, str]]:
    """The names that ``node`` binds, with their qualified names."""
    if isinstance(node, ast.Import):
        for alias in node.names:
            if alias.asname:
                yield alias.asname, alias.name
            else:
                # "import a.b.c" binds "a".
                top = alias.name.partition(".")[0]
                yield top, top
        return
    dots = "." * node.level
    module = f"{dots}{node.module}." if node.module else dots
    for alias in node.names:
        if alias.name != "*":
            yield alias.asname or alias.name, module + alias.name


class _Scopes:
    """
    The walk of a tree along the tables of :mod:`symtable`: the imports of
    each table, the parent of each table, and each name with its table and
    the names that comprehensions hide there.
    """

    # The tables are by their identifiers: symtable keeps the objects of the
    # tables in a weak dictionary, and gives the id() of one walked and freed
    # to another, as the walk takes each from the list of its parent.

    def __init__(self, top: symtable.SymbolTable) -> None:
        self.top = top
        self.imports: defaultdict[int, defaultdict[str, set[str]]] = defaultdict(
            lambda: defaultdict(set)
        )
        self.parents: dict[int, symtable.SymbolTable] = {}
        self.uses: list[tuple[ast.Name, symtable.SymbolTable, frozenset[str]]] = []
        # The imports under global in a function or a class: of the module,
        # but not of its bindings.
        self.global_imports: defaultdict[str, set[str]] = defaultdict(set)
        # Where each class body first binds each name, by the table of the class.
        self.bound_at: dict[int, dict[str, tuple[int, int]]] = {}
        # The nodes evaluated later: the annotations, and the values and the
        # type parameters of type statements.
        self.later: set[int] = set()
        # The children of each table not taken yet, by name, line and kind.
        self._children: dict[
            int, dict[tuple[str, int, _Kind], list[symtable.SymbolTable]]
        ] = {}

    def bindings(self, table: symtable.SymbolTable) -> Mapping[str, frozenset[str]]:
        found = self.imports[table.get_id()]
        return MappingProxyType({n: frozenset(q) for n, q in found.items()})

    def walk(
        self, node: ast.AST, table: symtable.SymbolTable, hidden: frozenset[str]
    ) -> None:
        """Walk ``node``, evaluated in ``table``, with ``hidden`` names."""
        match node:
            case ast.Name():
                self.uses.append((node, table, hidden))
            case ast.Import() | ast.ImportFrom():
                self._import(node, table)
            case ast.AnnAssign(annotation=annotation):
                self._later([annotation])
                self._each(ast.iter_child_nodes(node), table, hidden)
            case ast.TypeAlias(type_params=parameters, value=value):
                self._later([*parameters, value])
                self._each(ast.iter_child_nodes(node), table, hidden)
            case ast.FunctionDef() | ast.AsyncFunctionDef():
                self._function(node, table, hidden)
            case ast.ClassDef():
                self._class(node, table, hidden)
            case ast.Lambda():
                self._each(_defaults(node.args), table, hidden)
                inner = self._child(table, "lambda", node.lineno, "function") or table
                self.walk(node.body, inner, _EMPTY)
            case ast.GeneratorExp():
                self._comprehension(node, table, hidden, "genexpr")
            case ast.ListComp() | ast.SetComp() | ast.DictComp():
                name = type(node).__name__.lower()
                self._comprehension(node, table, hidden, name)
            case _:
                self._each(ast.iter_child_nodes(node), table, hidden)

    def _import(
        self, node: ast.Import | ast.ImportFrom, table: symtable.SymbolTable
    ) -> None:
        for name, qualified in bound(node):
            owner = self._owner(name, table)
            if owner is self.top and table is not self.top:
                self.global_imports[name].add(qualified)
            else:
                self.imports[owner.get_id()][name].add(qualified)

    def _later(self, nodes: Iterable[ast.AST]) -> None:
        self.later.update(id(n) for node in nodes for n in ast.walk(node))

    def _each(
        self,
        nodes: Iterable[ast.AST],
        table: symtable.SymbolTable,
        hidden: frozenset[str],
    ) -> None:
        for child in nodes:
            self.walk(child, table, hidden)

    def _function(
        self,
        node: ast.FunctionDef | ast.AsyncFunctionDef,
        table: symtable.SymbolTable,
        hidden: frozenset[str],
    ) -> None:
        # The decorators and the defaults are evaluated where the function is
        # defined; its annotations are taken as evaluated there too.
        self._each(node.decorator_list, table, hidden)
        self._each(_defaults(node.args), table, hidden)
        outer = self._type_parameters(node, table, hidden)
        annotations = _annotations(node)
        self._later(annotations)
        self._each(annotations, outer, hidden)
        inner = self._child(outer, node.name, node.lineno, "function") or outer
        self._each(node.body, inner, _EMPTY)

    def _class(
        self, node: ast.ClassDef, table: symtable.SymbolTable, hidden: frozenset[str]
    ) -> None:
        self._each(node.decorator_list, table, hidden)
        outer = self._type_parameters(node, table, hidden)
        self._each(node.bases, outer, hidden)
        self._each(node.keywords, outer, hidden)
        inner = self._child(outer, node.name, node.lineno, "class") or outer
        found = _Bindings()
        found.visit_body(node.body)
        self.bound_at[inner.get_id()] = found.points
        self._each(node.body, inner, _EMPTY)

    def _type_parameters(
        self,
        node: ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef,
        table: symtable.SymbolTable,
        hidden: frozenset[str],
    ) -> symtable.SymbolTable:
        """The table of the type parameters of ``node`` (PEP 695), or ``table``."""
        if not node.type_params:
            return table
        scope = self._child(table, node.name, node.lineno, "type parameters") or table
        self._each(node.type_params, scope, hidden)
        return scope

    def _comprehension(
        self,
        node: ast.GeneratorExp | ast.ListComp | ast.SetComp | ast.DictComp,
        table: symtable.SymbolTable,
        hidden: frozenset[str],
        name: str,
    ) -> None:
        # The first iterable is evaluated outside the comprehension.
        first, *rest = node.generators
        self.walk(first.iter, table, hidden)
        inner = self._child(table, name, node.lineno, "comprehension")
        targets = frozenset(
            n.id
            for generator in node.generators
            for n in ast.walk(generator.target)
            if isinstance(n, ast.Name)
        )
        if inner is None:
            # Inlined (PEP 709): its targets hide the names of the scope. In a
            # class, it still does not see the names of the class.
            inner, inside = table, hidden | targets
            while inner.get_type() == _CLASS:
                inner = self.parents.get(inner.get_id(), self.top)
        else:
            inside = _EMPTY
        for generator in node.generators:
            self.walk(generator.target, inner, inside)
            self._each(generator.ifs, inner, inside)
        for generator in rest:
            self.walk(generator.iter, inner, inside)
        if isinstance(node, ast.DictComp):
            # With unpacking (PEP 798, Python 3.15), as {**d for d in ds}, the
            # value is None (#179).
            self._each(filter(None, [node.key, node.value]), inner, inside)
        else:
            self.walk(node.elt, inner, inside)

    def _child(
        self, table: symtable.SymbolTable, name: str, line: int, kind: _Kind
    ) -> symtable.SymbolTable | None:
        """
        The child of ``table`` of the kind ``kind`` for the scope ``name`` that
        starts on ``line``, the next one of them in their order, or ``None`` if
        there is none. The kind tells a class or a function from a
        comprehension inlined on its line (PEP 709), which has no table:
        ``class listcomp(k=[...])``, ``def listcomp(k=[...])``.
        """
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

    def resolve(
        self, name: ast.Name, table: symtable.SymbolTable, hidden: frozenset[str]
    ) -> frozenset[str]:
        """The qualified names of ``name``, used in ``table``."""
        if name.id in hidden:
            return _EMPTY
        try:
            symbol = self._lookup(table, name.id)
        except KeyError:
            # Only in an annotation, or in a scope of its own: of the module.
            return self._of(self.top, name.id)
        if symbol.is_declared_global() or self._unbound(name, table, symbol):
            return self._of(self.top, name.id)
        if symbol.is_free():
            return self._of(self._binder(symbol.get_name(), table), name.id)
        if symbol.is_local():
            return self._of(table, name.id)
        # Left: a global that the scope does not declare.
        return self._of(self.top, name.id)

    def _unbound(
        self, name: ast.Name, table: symtable.SymbolTable, symbol: symtable.Symbol
    ) -> bool:
        """
        Whether ``name`` is read in a class body before the class binds it:
        Python looks it up in the globals then, past the functions around the
        class (Python Language Reference, 4.2.2). An annotation is evaluated
        once the body has run: before it only if the class never binds it.
        """
        if table.get_type() != _CLASS or not symbol.is_local():
            return False
        bound = self.bound_at[table.get_id()].get(name.id)
        if bound is None:
            return True
        # Not the module's names and the class's both, where a loop, a branch,
        # del or an except may give either: a read after a binding in straight
        # code, the common case, would get the module's names too.
        return id(name) not in self.later and (name.lineno, name.col_offset) < bound

    def _lookup(self, table: symtable.SymbolTable, name: str) -> symtable.Symbol:
        """
        The symbol of ``name`` in ``table``. symtable has a private name of a
        class (``__x``) as Python mangles it, by the class around (Python
        Language Reference, 6.2.1.1): ``_C__x``.
        """
        if name.startswith("__") and not name.endswith("__"):
            scope: symtable.SymbolTable | None = table
            while scope is not None and scope.get_type() != _CLASS:
                scope = self.parents.get(scope.get_id())
            owner = scope.get_name().lstrip("_") if scope is not None else ""
            if owner:
                name = f"_{owner}{name}"
        return table.lookup(name)

    def _owner(self, name: str, table: symtable.SymbolTable) -> symtable.SymbolTable:
        """
        The table where an import of ``name`` in ``table`` binds it: that of the
        module under ``global``, that of the function around under
        ``nonlocal``, or ``table``.
        """
        symbol = self._lookup(table, name)
        if symbol.is_declared_global():
            return self.top
        if symbol.is_nonlocal():
            return self._binder(symbol.get_name(), table)
        return table

    def _binder(self, name: str, table: symtable.SymbolTable) -> symtable.SymbolTable:
        """
        The function that binds a free variable of ``table``, by its name in
        symtable (mangled where it is read). symtable passes it through the
        scopes between, as a free variable of each. A class does not bind a
        name for the functions in it.
        """
        parent = self.parents.get(table.get_id())
        while parent is not None:
            is_class = parent.get_type() == _CLASS
            if not is_class and parent.lookup(name).is_local():
                return parent
            parent = self.parents.get(parent.get_id())
        raise AssertionError(f"a function around a free variable binds it: {name}")

    def _of(self, table: symtable.SymbolTable, name: str) -> frozenset[str]:
        found = self.imports[table.get_id()].get(name, set())
        if table is self.top:
            found = found | self.global_imports.get(name, set())
        return frozenset(found)


class _Bindings(ast.NodeVisitor):
    """
    Where a class body first binds each name: the end of what Python runs
    before it binds the name, such as the statement of an assignment, or the
    iterable of a ``for``. The scopes of their own in the body (functions,
    classes, lambdas) bind nothing in it.
    """

    def __init__(self) -> None:
        self.points: dict[str, tuple[int, int]] = {}

    def visit_body(self, body: list[ast.stmt]) -> None:
        for statement in body:
            self.visit(statement)

    def bind(self, name: str, after: ast.stmt | ast.expr | ast.pattern) -> None:
        line, column = after.end_lineno, after.end_col_offset
        if line is None or column is None:
            raise AssertionError("a node of a parsed tree has its end")
        point = (line, column)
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
    match table:
        case symtable.Class():
            return "class"
        case symtable.Function() if ".0" in table.get_parameters():
            return "comprehension"
        case symtable.Function():
            return "function"
    if table.get_type() == symtable.SymbolTableType.TYPE_PARAMETERS:
        return "type parameters"
    return "other"


def _defaults(arguments: ast.arguments) -> list[ast.expr]:
    """The default values of ``arguments``."""
    return [*arguments.defaults, *(d for d in arguments.kw_defaults if d is not None)]


def _annotations(node: ast.FunctionDef | ast.AsyncFunctionDef) -> list[ast.expr]:
    """The annotations of the parameters and of the return of ``node``."""
    arguments = node.args
    every = [
        *arguments.posonlyargs,
        *arguments.args,
        *arguments.kwonlyargs,
        *(a for a in (arguments.vararg, arguments.kwarg) if a is not None),
    ]
    found = [a.annotation for a in every if a.annotation is not None]
    return found + ([node.returns] if node.returns is not None else [])
