"""The shared node listing must give each audit exactly what walking the whole tree would."""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

from tools.ast_nodes import tree_nodes
from tools.lint_layer_imports import _load_backend as load_naming_backend
from tools.lint_layer_imports import check_file_layer_imports
from tools.lint_model_neutral_naming import check_file_model_neutrality

REPO_ROOT = Path(__file__).resolve().parents[2]

_SOURCE = '''"""Module docstring."""
import os
from pathlib import Path

LIMIT = 3


class Job:
    """Class docstring."""

    size: int = 4

    def run(self, *names, flag=None, **rest):
        import json

        try:
            return {**rest, "a": [n for n in names if n], "b": f"{flag!r:>{self.size}}"}
        except (OSError, ValueError):
            from tests.helpers import thing

            return json.dumps(thing)
'''


def _sources() -> list[str]:
    return [_SOURCE, "", *(p.read_text(encoding="utf-8") for p in sorted((REPO_ROOT / "tools").glob("ssot_*.py")))]


def test_listing_is_ast_walk_in_the_same_order() -> None:
    for source in _sources():
        tree = ast.parse(source)
        assert [id(n) for n in tree_nodes(tree)] == [id(n) for n in ast.walk(tree)]


@pytest.mark.parametrize(
    "types",
    [
        (ast.Constant,),
        (ast.Import, ast.ImportFrom),
        (ast.ImportFrom, ast.Import),
        (ast.Assign, ast.AnnAssign, ast.Dict),
        (ast.Call, ast.Call),
        (ast.Global,),
    ],
)
def test_naming_types_keeps_walk_order_and_drops_nothing(types: tuple[type[ast.AST], ...]) -> None:
    for source in _sources():
        tree = ast.parse(source)
        expected = [id(n) for n in ast.walk(tree) if isinstance(n, types)]
        assert [id(n) for n in tree_nodes(tree, *types)] == expected


def test_layer_and_model_checks_report_the_same_with_a_shared_tree(tmp_path: Path) -> None:
    """A caller that passes its parsed tree gets the findings of one that lets the shared check parse the file."""
    forbidden = load_naming_backend().DEFAULT_FORBIDDEN_IMPORTS[0]
    model = "-".join(("gpt", "4o"))  # joined here so this file holds no model literal itself
    target = tmp_path / "scripts" / "job.py"
    target.parent.mkdir()
    target.write_text(
        f'"""Docstring naming {model}."""\nimport os\n\n\ndef run():\n    from {forbidden} import thing\n\n'
        f'    return thing, "{model}"\n',
        encoding="utf-8",
    )
    text = target.read_text(encoding="utf-8")
    shared = {"tree": ast.parse(text), "lines": text.splitlines()}

    imports = check_file_layer_imports(target, tmp_path, **shared)
    models = check_file_model_neutrality(target, tmp_path, **shared)

    assert [(line, name) for line, name, _ in imports] == [(6, forbidden)]
    assert imports == check_file_layer_imports(target, tmp_path)
    assert [line for line, _, _ in models] == [8]
    assert models == check_file_model_neutrality(target, tmp_path)
