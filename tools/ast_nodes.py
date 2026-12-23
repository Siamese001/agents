"""One shared node listing per parsed tree, for audits that read the same tree many times."""

from __future__ import annotations

import ast


def tree_nodes(tree: ast.AST) -> tuple[ast.AST, ...]:
    """Every node of ``tree`` in ``ast.walk`` order, listed once: the audits read each cached tree many times."""
    nodes = getattr(tree, "_all_nodes", None)
    if nodes is None:
        nodes = tuple(ast.walk(tree))
        tree._all_nodes = nodes  # type: ignore[attr-defined]
    return nodes
