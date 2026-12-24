"""One shared node listing per parsed tree, for audits that read the same tree many times."""

from __future__ import annotations

import ast
from collections import defaultdict
from collections.abc import Sequence
from operator import itemgetter


def tree_nodes(tree: ast.AST, *types: type[ast.AST]) -> Sequence[ast.AST]:
    """Every node of ``tree`` in ``ast.walk`` order, listed once: the audits read each cached tree many times.

    With ``types``, only the nodes of exactly those classes, in the same order. A caller that skips every
    other node should name them: most of a tree is names, constants and contexts that it would only test.
    """
    nodes = getattr(tree, "_all_nodes", None)
    if nodes is None:
        nodes = tuple(_walk(tree))
        tree._all_nodes = nodes  # type: ignore[attr-defined]
    if not types:
        return nodes
    by_type: defaultdict[type, list[tuple[int, ast.AST]]] | None = getattr(tree, "_nodes_by_type", None)
    if by_type is None:
        by_type = defaultdict(list)
        for position, node in enumerate(nodes):
            by_type[type(node)].append((position, node))
        by_type.default_factory = None
        tree._nodes_by_type = by_type  # type: ignore[attr-defined]
    found = [entry for wanted in dict.fromkeys(types) for entry in by_type.get(wanted, ())]
    if len(types) > 1:
        found.sort(key=itemgetter(0))
    return [node for _position, node in found]


def _walk(tree: ast.AST) -> list[ast.AST]:
    """``list(ast.walk(tree))`` without its generator per node and per field, which cost most of a walk."""
    node_type = ast.AST
    found = [tree]
    for node in found:  # grows while it is read: parents first, level by level
        for field in node._fields:
            value = getattr(node, field, None)
            if isinstance(value, list):
                found.extend([item for item in value if isinstance(item, node_type)])
            elif isinstance(value, node_type):
                found.append(value)
    return found
