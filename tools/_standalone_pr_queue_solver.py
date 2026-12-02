"""Auto-synced standalone PR queue v2 Schema 5.0.0 solver primitives fallback."""

from __future__ import annotations

import ast
from pathlib import Path
import subprocess
from typing import Any, Mapping, Sequence

CORE_GOVERNANCE_LINTERS_SHA256 = "0cab1a37bfbb6e0d697c7e75ceb188ae882197142f9fb1799573efd0b09890ce"

SCHEMA_VERSION = "5.0.0"

COLUMNS: tuple[str, ...] = (
    "Priority", "Branch", "Category", "Code Completed?", "PR to Main Required?",
    "Graph Promoted (Y/N)", "Recommended Disposition", "Immediate Blocker", "Next Action",
)

CANONICAL_DISPOSITIONS: tuple[str, ...] = (
    "Promote to Main",
    "Complete In-Flight Work",
    "Salvage Subset & Archive",
    "Hold / Blocked",
    "Decommission (No Value)",
)

ALLOWED_CATEGORIES: tuple[str, ...] = (
    "Live Meeting", "Knowledge Graph", "Ingestion", "Query", "Storage", "Governance",
    "Evaluation", "UI / Design", "Enhancement", "Security", "Testing", "Documentation", "Housekeeping",
)

DOMAIN_BASE_VALUE: dict[str, float] = {
    "Live Meeting": 10.0, "Storage": 10.0, "Security": 10.0, "Query": 9.5, "Knowledge Graph": 9.5,
    "Ingestion": 7.5, "Evaluation": 7.0, "Enhancement": 6.5, "UI / Design": 6.0, "Governance": 5.0,
    "Testing": 4.5, "Documentation": 3.5, "Housekeeping": 2.0,
}

FOUNDATION_TOKENS: tuple[str, ...] = (
    "centraliz", "core/", "v3_evaluator", "contracts/", "schema", "parameters",
)

class QueueSolverError(ValueError):
    """Canonical error raised when PR queue solving cannot produce a valid ordering."""

class QueueConflictCycleError(QueueSolverError):
    """Raised when pairwise branch dependencies form a cycle."""

def extract_defined_and_referenced_symbols(source: str) -> tuple[set[str], set[str]]:
    """Return `(defined_symbols, referenced_symbols)` for polarized AST overlap checks."""
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return set(), set()
    defined: set[str] = set()
    referenced: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            defined.add(node.name)
        elif isinstance(node, ast.Name) and isinstance(node.ctx, ast.Load):
            referenced.add(node.id)
        elif isinstance(node, ast.ImportFrom):
            for alias in node.names:
                if alias.name != "*":
                    referenced.add(alias.name)
    return defined, referenced - defined

def detect_polarized_ast_overlap(
    branch_a_sources: Mapping[str, str],
    branch_b_sources: Mapping[str, str],
) -> dict[str, Any]:
    """Detect polarized AST overlap: same-symbol redefinition vs producer->consumer ordering."""
    a_def, a_ref, b_def, b_ref = set(), set(), set(), set()
    for src in branch_a_sources.values():
        d, r = extract_defined_and_referenced_symbols(src)
        a_def |= d
        a_ref |= r
    for src in branch_b_sources.values():
        d, r = extract_defined_and_referenced_symbols(src)
        b_def |= d
        b_ref |= r
    dual_defs = sorted(a_def & b_def)
    a_before_b = sorted(a_def & b_ref)
    b_before_a = sorted(b_def & a_ref)
    polarity = "conflict" if dual_defs else ("a_before_b" if a_before_b and not b_before_a else ("b_before_a" if b_before_a and not a_before_b else "independent"))
    return {"polarity": polarity, "dual_definitions": dual_defs, "a_before_b_symbols": a_before_b, "b_before_a_symbols": b_before_a}

def is_foundation_branch(branch: str, changed_files: Sequence[str]) -> bool:
    joined = (branch + " " + " ".join(changed_files)).lower()
    return any(tok in joined for tok in FOUNDATION_TOKENS)

def simulate_merge_tree_conflict(repo_root: Path, base_ref: str, branch_ref: str) -> tuple[bool, tuple[str, ...]]:
    """Run in-memory `git merge-tree --write-tree` to detect file conflicts without mutating disk."""
    proc = subprocess.run(
        ["git", "-C", str(Path(repo_root).resolve()), "merge-tree", "--write-tree", base_ref, branch_ref],
        capture_output=True, text=True, check=False, timeout=20,
    )
    if proc.returncode == 0:
        return False, ()
    conflicts: set[str] = set()
    for ln in proc.stdout.splitlines()[1:]:
        if "\t" in ln:
            conflicts.add(ln.split("\t", 1)[1].strip())
        elif "CONFLICT (" in ln and " in " in ln:
            conflicts.add(ln.rsplit(" in ", 1)[-1].strip())
    return True, tuple(sorted(conflicts))

def score_branch_priority(entry: Mapping[str, Any]) -> float:
    """Compute deterministic landing priority score (foundation + domain value - conflict penalty)."""
    cat = str(entry.get("category") or "Housekeeping")
    if cat not in ALLOWED_CATEGORIES:
        raise QueueSolverError(f"Unknown queue category '{cat}'")
    base = DOMAIN_BASE_VALUE.get(cat, 2.0)
    foundation_bonus = 4.0 if is_foundation_branch(str(entry.get("branch") or ""), entry.get("changed_files") or ()) else 0.0
    conflict_penalty = 1.5 * len(entry.get("conflicted_files") or ())
    return round(base + foundation_bonus - conflict_penalty, 4)

def solve_optimal_landing_sequence(
    entries: Sequence[Mapping[str, Any]],
    *,
    dependencies: Mapping[str, Sequence[str]] | None = None,
) -> list[dict[str, Any]]:
    """Topologically sort branches honoring dependencies, foundation tokens, and domain value."""
    by_br = {str(e["branch"]): dict(e) for e in entries}
    deps = {br: [d for d in (dependencies or {}).get(br, ()) if d in by_br] for br in by_br}
    scores = {br: score_branch_priority(by_br[br]) for br in by_br}
    remaining = set(by_br)
    ordered: list[dict[str, Any]] = []
    while remaining:
        ready = [br for br in remaining if all(d not in remaining for d in deps[br])]
        if not ready:
            raise QueueConflictCycleError(f"Dependency cycle among branches: {sorted(remaining)}")
        ready.sort(key=lambda b: (-scores[b], b))
        pick = ready[0]
        remaining.remove(pick)
        rec = dict(by_br[pick])
        rec["priority"] = len(ordered) + 1
        rec["priority_score"] = scores[pick]
        ordered.append(rec)
    return ordered
