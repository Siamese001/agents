"""Make the shared lane runtime ready on the main thread before section lanes start.

Two process-wide resources are read by the whole-resume allocation and by every section
lane, and neither may be created lazily inside a lane worker:

* the C0.3 skills graph SQLite projection. It is gitignored and built from the tracked
  ledger, so a fresh checkout has none until ``ensure_c03_graph_sqlite`` builds it.
* the local BGE-M3 models. Their first load must happen once, on one thread: concurrent
  loads corrupt each other (see ``apps_rg.runtime.hf_model_load_lock``).

Phase 1 calls :func:`prewarm_lane_runtime` before the whole-resume allocation, the Phase-1
dispatcher calls the two steps before its worker pool, and a patch round calls
:func:`prewarm_lane_runtime` before its worker pool (a ``--patch-run`` can start in a
fresh process on a fresh checkout).

Under pytest both steps are skipped unless a test passes ``bypass_pytest_guard=True``, so
unit tests never build the real projection or load real weights.
"""

from __future__ import annotations

import logging
import sqlite3
from pathlib import Path
from typing import Any

from apps_rg.config.runtime_env import get_runtime_env_str

_LOGGER = logging.getLogger(__name__)

_MODEL_WARM_FAILURES = (ImportError, OSError, RuntimeError, ValueError)


def _pytest_guard_active(bypass_pytest_guard: bool) -> bool:
    return not bypass_pytest_guard and bool(get_runtime_env_str("PYTEST_CURRENT_TEST"))


def ensure_graph_sqlite_projection(
    repo_root: Path | None = None,
    *,
    bypass_pytest_guard: bool = False,
) -> Path | None:
    """Build the C0.3 skills graph SQLite if it is missing or stale, then verify it.

    Fails fast with structured logging on projection, schema, or authority errors, so the
    caller stops with the SQLite reason instead of a later, opaque failure downstream.
    Returns the verified path, or None when skipped under pytest.
    """
    if _pytest_guard_active(bypass_pytest_guard):
        return None
    from apps_rg.repository_layout import repository_root
    from apps_rg.runtime.c0.c03_errors import (
        C03GraphProjectionUnavailableError,
        C03UnauthorizedSourceAuthorityError,
    )
    from apps_rg.runtime.c03_graph_sqlite_context import ensure_c03_graph_sqlite

    root = Path(repo_root) if repo_root is not None else repository_root(Path(__file__))
    try:
        return ensure_c03_graph_sqlite(root)
    except (
        C03GraphProjectionUnavailableError,
        C03UnauthorizedSourceAuthorityError,
        OSError,
        RuntimeError,
        ValueError,
        sqlite3.Error,
    ) as exc:
        _LOGGER.error(
            "Pre-run C0.3 skills graph SQLite verification/rebuild failed: %s",
            exc,
        )
        raise


def warm_lane_embedding_models(*, bypass_pytest_guard: bool = False) -> dict[str, Any]:
    """Load the local BGE-M3 models on the calling thread, once, before lanes fan out.

    Warms both resident loaders the lanes use: the SentenceTransformer runtime
    (``bge_embedding``) and the AutoModel backbone with its sparse/ColBERT heads
    (``bge_multi_head``). Skips when the embedding settings do not enable a resolved local
    model. A load failure stops the run where live BGE is mandatory; elsewhere it is logged
    and the lanes keep their own fallback policy.
    """
    if _pytest_guard_active(bypass_pytest_guard):
        return {"warmed": False, "reason": "skipped_under_pytest"}
    from apps_rg.runtime.embedding_settings import resolve_apps_rg_embedding_settings

    settings = resolve_apps_rg_embedding_settings()
    model_path = str(settings.embedding_model_path or "")
    if not (settings.embeddings_enabled and settings.embedding_model_resolved and model_path):
        return {"warmed": False, "reason": str(settings.decisive_reason or "embedding model not resolved")}

    from apps_rg.runtime.bge_embedding import get_bge_runtime_for_settings
    from apps_rg.runtime.bge_multi_head import warm_resident_bge_m3_backbone
    from apps_rg.runtime.product_output_policy import require_live_bge_embeddings

    try:
        get_bge_runtime_for_settings(settings)
        backbone_dir = warm_resident_bge_m3_backbone(model_path)
    except _MODEL_WARM_FAILURES as exc:
        if require_live_bge_embeddings():
            _LOGGER.error("Pre-run BGE-M3 model load failed: %s: %s", type(exc).__name__, exc)
            raise
        _LOGGER.warning(
            "Pre-run BGE-M3 model load failed (%s: %s); lanes will apply their own fallback",
            type(exc).__name__,
            exc,
        )
        return {"warmed": False, "reason": f"{type(exc).__name__}: {exc}"}
    return {
        "warmed": True,
        "model_path": model_path,
        "backbone_dir": str(backbone_dir or ""),
    }


def prewarm_lane_runtime(
    repo_root: Path | None = None,
    *,
    bypass_pytest_guard: bool = False,
) -> dict[str, Any]:
    """Ensure the graph SQLite projection, then warm the embedding models, in that order."""
    sqlite_path = ensure_graph_sqlite_projection(
        repo_root,
        bypass_pytest_guard=bypass_pytest_guard,
    )
    models = warm_lane_embedding_models(bypass_pytest_guard=bypass_pytest_guard)
    return {
        "graph_sqlite": str(sqlite_path or ""),
        "embedding_models": models,
    }


__all__ = [
    "ensure_graph_sqlite_projection",
    "prewarm_lane_runtime",
    "warm_lane_embedding_models",
]
