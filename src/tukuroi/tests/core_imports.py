# Copyright (c) Meta Platforms, Inc. and affiliates.
#
# This source code is licensed under the MIT license found in the
# LICENSE file in the root directory of this source tree.

"""
Tests of ``tukuroi.core.imports``. The cases are decision tables (ISO/IEC/IEEE
29119-4) of how a module is already imported (not at all, the same name, the
module, an alias, another thing with the name), and of the shapes of a module
where the import goes (empty, comments, a docstring, imports, code, line ends).
The cases of remove_import (#141) partition the imports by what binds the name,
where else it is read, and where the statement is.
"""

from unittest import TestCase

from ..core.edits import apply_fixes
from ..core.imports import add_import, remove_import
from ..core.names import ImportTable
from ..core.source import Source


def added(
    text: str, module: str, name: str | None = None, *, scopes: bool = False
) -> tuple[str, str] | None:
    """
    The name to use, and the text with the import added, or ``None``: with the
    table of the whole module, or with that of its ``scopes``.
    """
    source = Source.from_text(text)
    table = (
        ImportTable.from_source(source)
        if scopes
        else ImportTable.from_tree(source.tree)
    )
    result = add_import(source, table, module, name)
    if result is None:
        return None
    fixes = [[result.edit]] if result.edit else []
    return result.name, apply_fixes(text, fixes).text


class AddImportTest(TestCase):
    def test_already_imported(self) -> None:
        cases = (
            # (label, text, module, name, the name to use)
            ("the same", "from dataclasses import dataclass\n", "dataclasses", "dataclass", "dataclass"),
            ("an alias", "from dataclasses import dataclass as dc\n", "dataclasses", "dataclass", "dc"),
            ("the module", "import dataclasses\n", "dataclasses", "dataclass", "dataclasses.dataclass"),
            ("the module, alias", "import dataclasses as d\n", "dataclasses", "dataclass", "d.dataclass"),
            ("import, the same", "import os\n", "os", None, "os"),
            ("import, an alias", "import os as o\n", "os", None, "o"),
            ("the same, again under global", "from dataclasses import dataclass\ndef f():\n    global dataclass\n    from dataclasses import dataclass\n", "dataclasses", "dataclass", "dataclass"),
        )  # fmt: skip
        for label, text, module, name, use in cases:
            with self.subTest(label):
                self.assertEqual(added(text, module, name), (use, text))

    def test_imported_in_a_function(self) -> None:
        # The module does not have the name, or has it only once the function
        # runs: it needs its own import.
        line = "from dataclasses import dataclass\n"
        cases = (
            # (label, text, with the table of the scopes)
            ("in a function", "def f():\n    from dataclasses import dataclass\n", False),
            ("in a class", "class A:\n    from dataclasses import dataclass\n", False),
            ("under global", "def f():\n    global dataclass\n    from dataclasses import dataclass\n", False),
            ("under global, with the scopes", "def f():\n    global dataclass\n    from dataclasses import dataclass\n", True),
        )  # fmt: skip
        for label, text, scopes in cases:
            with self.subTest(label):
                self.assertEqual(
                    added(text, "dataclasses", "dataclass", scopes=scopes),
                    ("dataclass", line + text),
                )

    def test_clash(self) -> None:
        cases = (
            # (label, text, module, name)
            ("another import of the name", "from attrs import dataclass\n", "dataclasses", "dataclass"),
            ("a class of the name", "class dataclass:\n    pass\n", "dataclasses", "dataclass"),
            ("a function of the name", "def dataclass():\n    pass\n", "dataclasses", "dataclass"),
            ("a variable of the name", "dataclass = 1\n", "dataclasses", "dataclass"),
            ("an annotated variable", "dataclass: int = 1\n", "dataclasses", "dataclass"),
            ("in a tuple target", "a, dataclass = 1, 2\n", "dataclasses", "dataclass"),
            ("import, another module", "import other as os\n", "os", None),
            ("import, a variable", "os = 1\n", "os", None),
            # The module has the name once the function runs.
            ("under global in a function", "def f():\n    global dataclass\n    from attrs import dataclass\n", "dataclasses", "dataclass"),
            ("import, under global in a function", "def f():\n    global os\n    import other as os\n", "os", None),
            # Without the scopes, an import in a function may be under global.
            ("in a function", "def f():\n    from attrs import dataclass\n", "dataclasses", "dataclass"),
            ("imported, and in a function", "from dataclasses import dataclass\ndef f():\n    from attrs import dataclass\n", "dataclasses", "dataclass"),
        )  # fmt: skip
        for label, text, module, name in cases:
            with self.subTest(label):
                self.assertIsNone(added(text, module, name))

    def test_imported_also_under_global(self) -> None:
        # The name is another thing once the function runs, but the module is
        # still imported under its own.
        text = "import dataclasses\nfrom dataclasses import dataclass\ndef f():\n    global dataclass\n    from attrs import dataclass\n"
        self.assertEqual(
            added(text, "dataclasses", "dataclass", scopes=True),
            ("dataclasses.dataclass", text),
        )

    def test_clash_with_the_scopes(self) -> None:
        cases = (
            # (label, text, module, name)
            ("under global in a function", "def f():\n    global dataclass\n    from attrs import dataclass\n", "dataclasses", "dataclass"),
            ("under global in a class", "class A:\n    global dataclass\n    from attrs import dataclass\n", "dataclasses", "dataclass"),
            ("import, under global in a function", "def f():\n    global os\n    import other as os\n", "os", None),
            ("imported, and under global in a function", "from dataclasses import dataclass\ndef f():\n    global dataclass\n    from attrs import dataclass\n", "dataclasses", "dataclass"),
            ("the module imported, and under global in a function", "import dataclasses\ndef f():\n    global dataclasses\n    import attrs as dataclasses\n", "dataclasses", None),
        )  # fmt: skip
        for label, text, module, name in cases:
            with self.subTest(label):
                self.assertIsNone(added(text, module, name, scopes=True))

    def test_where_it_goes(self) -> None:
        line = "from dataclasses import dataclass"
        cases = (
            # (label, text, text with the import)
            ("empty", "", f"{line}\n"),
            ("a comment", "# c\n", f"# c\n{line}\n"),
            ("a comment, no line end", "# c", f"# c\n{line}\n"),
            ("code", "x = 1\n", f"{line}\nx = 1\n"),
            ("comments, then code", "#!/x\n# c\n\nx = 1\n", f"#!/x\n# c\n\n{line}\nx = 1\n"),
            ("a decorated class", "# c\n@d\nclass C:\n    pass\n", f"# c\n{line}\n@d\nclass C:\n    pass\n"),
            ("a docstring", '"""doc"""\nx = 1\n', f'"""doc"""\n{line}\nx = 1\n'),
            ("a docstring, then imports", '"""doc"""\nimport os\n\nx = 1\n', f'"""doc"""\nimport os\n{line}\n\nx = 1\n'),
            ("imports", "import os\nimport sys\n\nx = 1\n", f"import os\nimport sys\n{line}\n\nx = 1\n"),
            ("__future__", "from __future__ import annotations\nx = 1\n", f"from __future__ import annotations\n{line}\nx = 1\n"),
            ("an import on 2 lines", "from os import (\n    path,\n)\nx = 1\n", f"from os import (\n    path,\n)\n{line}\nx = 1\n"),
            ("an import, then a comment", "import os  # c\nx = 1\n", f"import os  # c\n{line}\nx = 1\n"),
            ("imports after code", "x = 1\nimport os\n", f"{line}\nx = 1\nimport os\n"),
            ("the last line, no line end", "import os", f"import os\n{line}\n"),
            ("\\r\\n", "import os\r\nx = 1\r\n", f"import os\r\n{line}\r\nx = 1\r\n"),
            ("\\r", "import os\rx = 1\r", f"import os\r{line}\rx = 1\r"),
        )  # fmt: skip
        for label, text, result in cases:
            with self.subTest(label):
                self.assertEqual(
                    added(text, "dataclasses", "dataclass"), ("dataclass", result)
                )

    def test_import_module(self) -> None:
        cases = (
            # (label, text, module, name to use, text with the import)
            ("a module", "x = 1\n", "os", "os", "import os\nx = 1\n"),
            ("a dotted module", "x = 1\n", "os.path", "os.path", "import os.path\nx = 1\n"),
            ("next to its package", "import os\n", "os.path", "os.path", "import os\nimport os.path\n"),
        )  # fmt: skip
        for label, text, module, use, result in cases:
            with self.subTest(label):
                self.assertEqual(added(text, module), (use, result))


NT = "typing.NamedTuple"


def removed(text: str, *names: str) -> str:
    """``text`` without the imports of ``names`` that no code reads."""
    edits = remove_import(Source.from_text(text), *names)
    return apply_fixes(text, [edits] if edits else []).text


class RemoveImportTest(TestCase):
    def test_removed(self) -> None:
        cases = (
            # (label, text, the text without the import)
            ("from", "from typing import NamedTuple\nx = 1\n", "x = 1\n"),
            ("from, as", "from typing import NamedTuple as NT\nx = 1\n", "x = 1\n"),
            ("the module", "import typing\nx = 1\n", "x = 1\n"),
            ("the module, as", "import typing as t\nx = 1\n", "x = 1\n"),
            ("in a function", "def f():\n    from typing import NamedTuple\n    return 1\n", "def f():\n    return 1\n"),
            ("the last line, without a line end", "x = 1\nfrom typing import NamedTuple", "x = 1\n"),
            ("over lines", "from typing import (\n    NamedTuple,\n)\nx = 1\n", "x = 1\n"),
        )  # fmt: skip
        for label, text, expected in cases:
            with self.subTest(label):
                self.assertEqual(removed(text, NT), expected)

    def test_a_dotted_module(self) -> None:
        self.assertEqual(removed("import a.b.c\nx = 1\n", "a.b.c.X"), "x = 1\n")

    def test_names_out_of_their_statement(self) -> None:
        cases = (
            # (label, text, the text without NamedTuple)
            ("first", "from typing import NamedTuple, Protocol\n", "from typing import Protocol\n"),
            ("last", "from typing import Protocol, NamedTuple\n", "from typing import Protocol\n"),
            ("in the middle", "from typing import Any, NamedTuple, Protocol\n", "from typing import Any, Protocol\n"),
            (
                "over lines, with a trailing comma",
                "from typing import (\n    Protocol,\n    NamedTuple,\n)\n",
                "from typing import (\n    Protocol,\n)\n",
            ),
            ("two names in a run", "from typing import Any, NamedTuple, NamedTuple as N, Protocol\n", "from typing import Any, Protocol\n"),
            ("the module, with another one", "import os, typing\nos.sep\n", "import os\nos.sep\n"),
        )  # fmt: skip
        for label, text, expected in cases:
            with self.subTest(label):
                self.assertEqual(removed(text, NT), expected)

    def test_kept(self) -> None:
        cases = (
            # (label, text)
            ("read as a name", "from typing import NamedTuple\nx = NamedTuple\n"),
            ("read as an attribute of the module", "import typing\nx = typing.Any\n"),
            (
                "read in an annotation in quotes",
                "from typing import NamedTuple\nx: 'NamedTuple'\n",
            ),
            ("in __all__", "from typing import NamedTuple\n__all__ = ['NamedTuple']\n"),
            ("another module", "from typing_extensions import NamedTuple\nx = 1\n"),
            ("a star import", "from typing import *\nx = 1\n"),
            (
                "a line with another statement",
                "import os; from typing import NamedTuple\nos.sep\n",
            ),
            (
                "the only statement of a block",
                "if TYPE_CHECKING:\n    from typing import NamedTuple\n",
            ),
            (
                "a comment at the end of the line",
                "from typing import NamedTuple  # c\nx = 1\n",
            ),
            (
                "a comment between the names",
                "from typing import (\n    NamedTuple,  # c\n    Protocol,\n)\nx = Protocol\n",
            ),
        )
        for label, text in cases:
            with self.subTest(label):
                self.assertEqual(removed(text, NT), text)

    def test_no_names(self) -> None:
        self.assertEqual(remove_import(Source.from_text("import typing\n")), ())
