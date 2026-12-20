"""The one PRE_RUN skills graph projection check, shared by the preflight and the live run.

Allocation's JD relevance and every section's graph context read the gitignored skills graph
projection. :func:`graph_projection_fault` says why the checkout's projection cannot be read, with
the gate id both sides report: the model-free preflight's guard row (``runner``) and the live
pre-drafting plan check (``orchestration.pre_drafting_plan_check``), which stops a run before any
model call. Read only: it validates with ``require_c03_graph_sqlite`` and never rebuilds.

It lives in the preflight package because the readiness gate replays the base commit with this
branch's preflight package copied onto it, so it uses only names the base already has.
"""

from __future__ import annotations

from pathlib import Path

GRAPH_PROJECTION_MISSING_GATE_ID = "graph_projection_missing"
GRAPH_PROJECTION_STALE_GATE_ID = "graph_projection_stale"


def graph_projection_fault(repo_root: Path, db_path: Path | None = None) -> tuple[str, Path, str] | None:
    """``(gate_id, path, detail)`` when the projection is missing or not current, ``None`` when it is.

    ``graph_projection_missing``: no file at the path. ``graph_projection_stale``:
    ``require_c03_graph_sqlite`` rejects it (schema, authority, materializer version, input manifest
    or ledger digest).
    """
    from apps_rg.fact_inventory.skills_graph.storage import default_graph_sqlite_path
    from apps_rg.runtime.c03_graph_sqlite_context import (
        C03GraphProjectionUnavailableError,
        require_c03_graph_sqlite,
    )

    path = Path(db_path) if db_path is not None else default_graph_sqlite_path(Path(repo_root))
    if not path.is_file():
        return GRAPH_PROJECTION_MISSING_GATE_ID, path, f"no projection file at {path}"
    try:
        require_c03_graph_sqlite(Path(repo_root), path)
    except C03GraphProjectionUnavailableError as exc:
        return GRAPH_PROJECTION_STALE_GATE_ID, path, str(exc)
    return None


__all__ = [
    "GRAPH_PROJECTION_MISSING_GATE_ID",
    "GRAPH_PROJECTION_STALE_GATE_ID",
    "graph_projection_fault",
]
