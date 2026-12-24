"""Keep gate and test runs from writing the checkout's own résumé vector store.

``apps_rg`` keeps its Chroma store and sparse index in ``<checkout>/resume_graph_engine/data/cache`` unless told
otherwise. A test that runs a real section therefore left a three-row store behind, and the next readiness run read it
as if it were the real one (12/23/2026). ``isolated_vector_cache`` moves that default to a directory the caller owns.
"""

from __future__ import annotations

from collections.abc import Iterator, MutableMapping
from contextlib import contextmanager
from pathlib import Path

__all__ = ["BOUNDARY_MARKER_ENV", "CHROMA_DIR_ENV", "VECTOR_CACHE_ROOT_ENV", "isolated_vector_cache"]

# Read by apps_rg.runtime.vector_cache_paths. It replaces only the checkout's default cache folder; unlike
# CHROMA_PERSIST_DIR it does not count as a request for dense retrieval.
VECTOR_CACHE_ROOT_ENV = "APPS_RG_VECTOR_CACHE_ROOT"
CHROMA_DIR_ENV = "CHROMA_PERSIST_DIR"
# A product run sets this in its own process together with the store path it authorizes; one without the other is
# refused as a path violation, so the two are dropped and restored together.
BOUNDARY_MARKER_ENV = "APPS_RG_RUNTIME_BOUNDARY_ENFORCED"


@contextmanager
def isolated_vector_cache(environ: MutableMapping[str, str], root: Path) -> Iterator[Path]:
    """Point ``environ`` at a vector cache under ``root``, dropping an inherited store path; restore it all on exit."""
    saved = {name: environ.get(name) for name in (VECTOR_CACHE_ROOT_ENV, CHROMA_DIR_ENV, BOUNDARY_MARKER_ENV)}
    cache_root = Path(root).resolve() / "data" / "cache"
    environ[VECTOR_CACHE_ROOT_ENV] = str(cache_root)
    environ.pop(CHROMA_DIR_ENV, None)
    environ.pop(BOUNDARY_MARKER_ENV, None)
    try:
        yield cache_root
    finally:
        for name, value in saved.items():
            if value is None:
                environ.pop(name, None)
            else:
                environ[name] = value
