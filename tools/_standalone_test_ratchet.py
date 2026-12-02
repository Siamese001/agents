"""Auto-synced standalone test/healer ratchet & structural coverage linter fallback."""

from __future__ import annotations

import ast
from typing import Callable, Dict, List, Optional, Sequence, Set, Tuple

CORE_GOVERNANCE_LINTERS_SHA256 = "1b6a9f253b7d59d2f39af7149acba942cb6bad64c5dac5139d0e14aee4297fd9"

def is_assertion_call(node: ast.AST) -> bool:
    if not isinstance(node, ast.Call):
        return False
    if isinstance(node.func, ast.Attribute):
        return node.func.attr.startswith("assert") or node.func.attr == "raises"
    if isinstance(node.func, ast.Name):
        return node.func.id.startswith("assert")
    return False

def _is_trivial_expr(expr: ast.AST) -> bool:
    if isinstance(expr, ast.Constant) and bool(expr.value) is True:
        return True
    if isinstance(expr, ast.BoolOp):
        if isinstance(expr.op, ast.Or) and any(isinstance(v, ast.Constant) and bool(v.value) is True for v in expr.values):
            return True
        if isinstance(expr.op, ast.And) and any(isinstance(v, ast.Constant) and bool(v.value) is False for v in expr.values):
            return True
    if isinstance(expr, ast.Compare) and len(expr.ops) == 1 and len(expr.comparators) == 1:
        if isinstance(expr.ops[0], (ast.Eq, ast.Is)) and isinstance(expr.left, ast.Constant) and isinstance(expr.comparators[0], ast.Constant):
            return expr.left.value == expr.comparators[0].value
    return False

def is_trivial_assert_true(node: ast.Assert) -> bool:
    return _is_trivial_expr(node.test)

def is_trivial_assertion_call(node: ast.AST) -> bool:
    if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "assertTrue":
        return bool(node.args and _is_trivial_expr(node.args[0]))
    return False

def count_fn_non_trivial_assertions(fn_node: ast.AST) -> Tuple[int, int]:
    count = triv = 0
    for child in ast.walk(fn_node):
        if isinstance(child, ast.Assert):
            if is_trivial_assert_true(child):
                triv += 1
            else:
                count += 1
        elif is_assertion_call(child):
            if is_trivial_assertion_call(child):
                triv += 1
            else:
                count += 1
    return count, triv

def parametrize_multiplier(node: ast.AST) -> int:
    mult = 1
    for dec in getattr(node, "decorator_list", ()) or ():
        if not isinstance(dec, ast.Call):
            continue
        is_param = (isinstance(dec.func, ast.Attribute) and dec.func.attr == "parametrize") or (
            isinstance(dec.func, ast.Name) and dec.func.id == "parametrize"
        )
        if not is_param:
            continue
        argvals = dec.args[1] if len(dec.args) >= 2 else next(
            (kw.value for kw in dec.keywords if kw.arg == "argvalues"), None
        )
        if isinstance(argvals, (ast.List, ast.Tuple, ast.Set)):
            mult *= max(1, len(argvals.elts))
    return mult

def _iter_test_functions(tree: ast.Module) -> List[Tuple[str, ast.AST, int]]:
    items: List[Tuple[str, ast.AST, int]] = []
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name.startswith("test_"):
            items.append((node.name, node, 1))
        elif isinstance(node, ast.ClassDef):
            cls_mult = parametrize_multiplier(node)
            for item in node.body:
                if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef)) and item.name.startswith("test_"):
                    items.append((f"{node.name}.{item.name}", item, cls_mult))
    return items

def count_test_assertions(source: str) -> Tuple[Dict[str, int], int]:
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return {}, 0
    func_counts: Dict[str, int] = {}
    trivial_count = 0
    for qual, fn_node, _ in _iter_test_functions(tree):
        cnt, tr = count_fn_non_trivial_assertions(fn_node)
        func_counts[qual] = cnt
        trivial_count += tr
    return func_counts, trivial_count

def count_effective_test_assertions(source: str) -> Tuple[int, int]:
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return 0, 0
    eff_a = eff_c = 0
    for _, fn_node, cls_mult in _iter_test_functions(tree):
        mult = cls_mult * parametrize_multiplier(fn_node)
        cnt, _ = count_fn_non_trivial_assertions(fn_node)
        eff_a += cnt * mult
        eff_c += mult
    return eff_a, eff_c

def count_healer_metrics(source: str) -> Tuple[int, int]:
    lines = [ln for ln in source.splitlines() if ln.strip() and not ln.strip().startswith("#")]
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return len(lines), 0
    rx = sum(
        1 for n in ast.walk(tree)
        if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)
        and n.func.attr in {"compile", "sub", "subn", "search", "match"}
    )
    return len(lines), rx

def check_healer_structural_refactor(main_source: str, branch_source: str, rel_path: str) -> List[str]:
    _, main_rx = count_healer_metrics(main_source)
    _, branch_rx = count_healer_metrics(branch_source)
    if branch_rx > main_rx:
        return [f"{rel_path}: healer regex operations grew from {main_rx} on main to {branch_rx} (healer freeze violation)."]
    return []

def _is_static_doc_only_test_fn(fn_node: ast.AST) -> bool:
    reads_doc = False
    safe_calls = ("assert", "len", "any", "all", "Path", "str", "int", "set", "list", "dict")
    for child in ast.walk(fn_node):
        if isinstance(child, ast.Constant) and isinstance(child.value, str) and child.value.strip().endswith((".md", ".yaml", ".yml")):
            reads_doc = True
        elif isinstance(child, ast.Call) and isinstance(child.func, ast.Name) and not child.func.id.startswith(safe_calls):
            return False
    return reads_doc

def count_static_doc_assertions(source: str) -> Tuple[int, int]:
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return 0, 0
    doc_a = doc_c = 0
    for _, fn_node, cls_mult in _iter_test_functions(tree):
        if _is_static_doc_only_test_fn(fn_node):
            mult = cls_mult * parametrize_multiplier(fn_node)
            cnt, _ = count_fn_non_trivial_assertions(fn_node)
            doc_a += cnt * mult
            doc_c += mult
    return doc_a, doc_c

def audit_structural_test_cohort(
    sources_pair_list: Sequence[Tuple[str, Optional[str], Optional[str]]],
    check_source_text_only_fn: Callable[[Optional[str], str, str], List[str]],
    *,
    changed_symbols: Sequence[str] = (),
) -> List[str]:
    """Symbol-linked test integrity audit (replaces aggregate assertion-count locks)."""
    viols: List[str] = []
    m_tr = b_tr = 0
    changed_sym_set = {s.strip() for s in changed_symbols if s and s.strip()}
    for norm, main_src, branch_src in sources_pair_list:
        main_counts: Dict[str, int] = {}
        if main_src is not None:
            main_counts, tr = count_test_assertions(main_src)
            m_tr += tr
        if branch_src is not None:
            branch_counts, tr = count_test_assertions(branch_src)
            b_tr += tr
            for qual, cnt in branch_counts.items():
                if cnt <= 0:
                    viols.append(f"{norm}::{qual}: test function has 0 non-trivial assertions (silent assertion deletion).")
            if main_counts and not changed_sym_set:
                for qual, prev_cnt in main_counts.items():
                    if qual not in branch_counts and prev_cnt > 0 and not any(tok in (branch_src or "") for tok in (qual,)):
                        # Allow test renames/refactors when file still has non-trivial assertions; flag full wipe
                        if not branch_counts:
                            viols.append(f"{norm}::{qual}: test file emptied of all executable test functions.")
            viols.extend(check_source_text_only_fn(main_src, branch_src, norm))
    if b_tr > m_tr:
        viols.append(f"Structural test cohort: introduced {b_tr - m_tr} trivial assertion(s) (`assert True`, `or True`, `and False`, or `None == None`).")
    return viols

def _collect_repo_imported_names(tree: ast.Module, repo_roots: Set[str]) -> Set[str]:
    imported: Set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for a in node.names:
                if a.name.split(".")[0] in repo_roots:
                    imported.add((a.asname or a.name).split(".")[0])
        elif isinstance(node, ast.ImportFrom):
            if node.level > 0 or (node.module or "").split(".")[0] in repo_roots:
                imported.update(a.asname or a.name for a in node.names if a.name != "*")
    return imported

def _fn_reads_py_text(fn_node: ast.AST) -> bool:
    has_read = has_write = has_target = has_sql_exec = False
    for child in ast.walk(fn_node):
        if isinstance(child, ast.Constant) and isinstance(child.value, str):
            val = child.value.strip().replace("\\", "/")
            if (val.endswith(".py") and ("/" in val or not val.startswith("test_"))) or val.endswith((".md", ".sql")):
                has_target = True
        elif isinstance(child, ast.Call):
            if isinstance(child.func, ast.Attribute):
                if child.func.attr == "getsource":
                    return True
                has_read = has_read or child.func.attr in {"read_text", "read", "splitlines"}
                has_write = has_write or child.func.attr in {"write_text", "write"}
                has_sql_exec = has_sql_exec or child.func.attr in {"executescript", "execute"}
            elif isinstance(child.func, ast.Name) and child.func.id == "open":
                has_read = True
    return has_read and has_target and not has_write and not has_sql_exec

def _fn_calls_repo_symbol(fn_node: ast.AST, repo_syms: Set[str], helpers: Set[str]) -> bool:
    for child in ast.walk(fn_node):
        if not isinstance(child, ast.Call):
            continue
        if isinstance(child.func, ast.Name) and (child.func.id in repo_syms or child.func.id in helpers):
            return True
        if isinstance(child.func, ast.Attribute):
            root = child.func.value
            while isinstance(root, ast.Attribute):
                root = root.value
            if isinstance(root, ast.Name):
                if root.id in repo_syms or (root.id == "self" and child.func.attr in helpers):
                    return True
                if root.id == "subprocess" and child.func.attr in {"run", "check_output", "check_call", "Popen"}:
                    return True
    return False

def check_source_text_only_tests(
    main_source: Optional[str], branch_source: str, rel_path: str, repo_import_roots: Sequence[str] = ()
) -> List[str]:
    try:
        tree = ast.parse(branch_source)
    except SyntaxError:
        return []
    main_counts, _ = count_test_assertions(main_source) if main_source else ({}, 0)
    repo_syms = _collect_repo_imported_names(tree, set(repo_import_roots))
    helpers = {
        n.name for n in ast.walk(tree)
        if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and not n.name.startswith("test_")
        and _fn_calls_repo_symbol(n, repo_syms, set())
    }
    viols: List[str] = []
    for qual, fn_node, _ in _iter_test_functions(tree):
        if qual not in main_counts and _fn_reads_py_text(fn_node) and not _fn_calls_repo_symbol(fn_node, repo_syms, helpers):
            viols.append(
                f"{rel_path}::{qual}: source-text-only test detected; "
                "tests must invoke executable entry points instead of inspecting Python source text."
            )
    return viols
