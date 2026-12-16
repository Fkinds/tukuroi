.. _writing-rules:

Writing Rules
-------------

tukuroi makes it easy to write new lint rules, directly in your codebase
alongside the code they lint. A rule finds code in the syntax tree of Python's
:mod:`ast` module, and fixes it by replacing ranges of the original text: the
rest of the file stays as it was, comments included. With ``formatter = "ruff"``
(see :attr:`formatter`), tukuroi then sorts the imports of each file it fixes,
and formats it, with ruff. Write a replacement that reads well without it.

A Rule
^^^^^^

A rule is a subclass of :class:`tukuroi.Rule`, with a message, examples of code
it accepts and reports, and ``visit_<node>`` methods named after the classes of
:mod:`ast`:

.. code:: python

    # teambread/rules/hollywood.py

    import ast

    from tukuroi import Invalid, Rule, Valid


    class HollywoodName(Rule):
        MESSAGE = "It's underproved!"
        VALID = (
            Valid('name = "Susan"\n'),
            Valid('print("Terry")\n'),
        )
        INVALID = (
            Invalid('name = "Paul"\n', expected_replacement='name = "Mary"\n'),
            Invalid("print('Paul')\n", expected_replacement='print("Mary")\n'),
        )

        def visit_Constant(self, node: ast.Constant) -> None:
            if node.value == "Paul":
                self.report(node, replacement='"Mary"')

- ``MESSAGE`` is the message of a report that gives none. The name of the rule
  is the name of its class, without a ``Rule`` at its end.
- tukuroi walks the tree once, parents before children, and calls the methods of
  every rule for each node. ``visit_stmt`` or ``visit_expr`` takes every node of
  that kind; the most specific method runs first.
- ``self.report(node, message=None, *, replacement=None, edits=(), span=None,
  unused_imports=())`` reports ``node``, at the start of its range, or of
  ``span`` when it is given. Without ``replacement`` or ``edits``, the report
  has no fix.

Where a Report Is
^^^^^^^^^^^^^^^^^

Some code has no node of its own: an operator such as ``is``, the ``@`` of a
decorator, or the module of ``from a.b import c``. To report it, give the node
that holds it, and its ``span``, from the tokens of the source. The comments
that suppress the report are still those of the node:

.. code:: python

    import ast

    from tukuroi import Invalid, Position, Rule, Span, Valid


    class IsLiteral(Rule):
        MESSAGE = "Compare with a literal with ==, not with is."
        VALID = (Valid("x is None\n"), Valid("x == 1\n"))
        INVALID = (Invalid("if (x) is 1:\n    pass\n", position=Position(1, 7)),)

        def visit_Compare(self, node: ast.Compare) -> None:
            right = node.comparators[0]
            if not (
                isinstance(node.ops[0], ast.Is)
                and isinstance(right, ast.Constant)
                and type(right.value) in (int, float, str)
            ):
                return
            between = Span(
                self.source.span(node.left).end, self.source.span(right).start
            )
            is_ = next(t for t in self.source.tokens_in(between) if t.string == "is")
            self.report(node, span=is_.span)

State
^^^^^

tukuroi makes an instance of each rule for each file. A rule that keeps a
state, such as the names that it has seen, sets it up in ``__init__``: it takes
the :class:`tukuroi.Source` of the file and its :class:`tukuroi.ImportTable`,
and passes them on to ``super().__init__``:

.. code:: python

    import ast

    from tukuroi import ImportTable, Rule, Source, Valid


    class NoRepeatedImport(Rule):
        MESSAGE = "This module is imported already."
        VALID = (Valid("import os\nimport sys\n"),)
        INVALID = ("import os\nimport os\n",)

        def __init__(self, source: Source, imports: ImportTable) -> None:
            super().__init__(source, imports)
            self.seen: set[str] = set()

        def visit_Import(self, node: ast.Import) -> None:
            for alias in node.names:
                if alias.name in self.seen:
                    self.report(node)
                self.seen.add(alias.name)

Fixes
^^^^^

A fix is ``replacement``, a string for the text of the node reported, or
``edits``, a list of :class:`tukuroi.Edit`: each replaces a :class:`tukuroi.Span`
of the text, and an empty span inserts. Build them from the original text, so
that quotes, comments and spacing stay as they are:

- ``self.source.text`` is the text of the file, and ``self.source.span(node)``
  the span of a node in it. ``self.source.comments`` (each a
  :class:`tukuroi.Comment`) and ``self.source.tokens`` (each a
  :class:`tukuroi.Token`) come from :mod:`tokenize`: each token has its
  ``type`` (such as ``tokenize.OP``), its ``string``, its ``span``, and the
  positions ``start`` and ``end`` of the span. ``self.source.tokens_in(span)``
  gives the tokens in a span, such as that of a node: the operators, ``@`` or
  parentheses that the tree has no node for.
- ``self.imports.qualified_names(node)`` tells what a name or an attribute
  refers to through the imports of the module: with ``import typing as t``,
  ``t.Callable`` is ``typing.Callable``. It follows the scopes of Python: an
  import in a function counts in that function only, and a parameter, an
  assignment or the target of a comprehension hides an import of the module.
  An import under ``global`` or ``nonlocal`` counts in the scope that the
  statement names; one under ``global`` is not in ``bindings``, for the module
  has it only once the function runs. In a module or a function, a name
  assigned again after its import is not followed. In a class body, a name
  that the class binds is that of the module before its first binding in the
  class, by the place in the text: a loop, a branch, ``del`` or the end of an
  ``except`` is not followed. Annotations, ``type`` statements and type
  parameters see the names of the class around them, but a lambda or a
  comprehension in them does not: what is evaluated later (annotations, the
  values of ``type`` statements, bounds and defaults) reads the names that the
  class binds anywhere in its body; the type parameters and the bases of a
  generic class, those that it binds before them. An annotation that Python
  does not evaluate, of a variable in a function or under ``from __future__
  import annotations``, is read as if it were. ``__class__`` in a method is
  the class, which no import binds. In a class, a private name (``__x``) is
  mangled as Python mangles it (``_C__x``): in the names, in the imports
  (``from spam import __f`` imports ``spam._C__f``) and in the attributes
  (``spam.__f`` is ``spam._C__f``).
- ``tukuroi.core.imports.add_import`` gives the name to use for a module or a
  name of it, and the edit that imports it when the file does not yet. It
  takes only the imports at the level of the module, and gives ``None`` when
  the name is bound to something else there, or by an import under
  ``global`` in a function or a class: without the scopes of ``symtable``, by
  any import in a function or a class.
- A fix that may leave an import unused names it in ``unused_imports``, by its
  qualified name, such as ``"typing.NamedTuple"``. After all the fixes,
  tukuroi takes out its imports that no code reads any more: ``from typing
  import NamedTuple``, or ``import typing`` that it was read through. A name
  that is still read, as code or as a word in a string (``__all__``, an
  annotation in quotes), keeps its import. ``tukuroi.core.imports.remove_import``
  gives these edits, for a fix that needs them itself.

tukuroi applies the fixes of a file in the order of their start, and skips one
that overlaps a fix applied before it. Then it lints the result again, until no
fix is left (at most 100 rounds). A fix that would drop a comment inside the
range it replaces is not applied: the report has no fix. Nor is a fix after
which the file would not parse: tukuroi warns, with the name of the rule, and
applies the other fixes. Test the replacements of a rule with its
``INVALID`` cases.

Tests
^^^^^

``VALID`` and ``INVALID`` are the tests of the rule. A valid case must not be
reported. An invalid case must be reported, with ``expected_message`` and
``position`` (a :class:`tukuroi.Position`) when given. When the rule fixes it,
the case must give ``expected_replacement``: the file after all the fixes, as
they leave it, compared as it is written. The tests do not format it.

Run them with :ref:`tukuroi test <test_command>`, or add them to a test module
of your own:

.. code:: python

    from tukuroi.testing import add_rule_tests_to_module

    from .rules.hollywood import HollywoodName

    add_rule_tests_to_module(globals(), [HollywoodName])

Enabling Rules
^^^^^^^^^^^^^^

Enable the rules in the project's :ref:`configuration` file:

.. code:: toml

    # teambread/pyproject.toml

    [tool.tukuroi]
    enable = [
        ".rules.hollywood",  # enable just the rules in hollywood.py
        ".rules",  # enable rules from all files in the rules/ directory
    ]

.. note::

    The leading ``.`` (period) is required when using in-repo, or "local", lint
    rules, with a module path relative to the directory containing the config
    file. This allows tukuroi to locate and import the lint rule without needing
    to install a plugin in the user's environment.

tukuroi imports each module of rules once in a process. After changing a rule,
restart :ref:`tukuroi lsp <lsp_command>` (or the editor that runs it) for the
change to take effect.

Rules run the code of the repo: see :ref:`security` before linting code you do
not trust.
