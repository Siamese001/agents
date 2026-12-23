"""Default locations of the Chroma store and its sparse sidecar when no path is configured."""

from __future__ import annotations

from pathlib import Path

from apps_rg.config.runtime_env import get_runtime_env_str
from apps_rg.repository_layout import repository_root
from infrastructure.runtime.vector_cache_isolation import VECTOR_CACHE_ROOT_ENV


def _relocated_cache_root(repo: Path) -> Path | None:
    """The cache folder a gate or test run substitutes for this checkout's own, if any.

    Another root passed by a caller keeps its own folder, and an enforced runtime boundary accepts no substitute.
    """
    raw = str(get_runtime_env_str(VECTOR_CACHE_ROOT_ENV, "") or "").strip()
    if not raw or str(get_runtime_env_str("APPS_RG_RUNTIME_BOUNDARY_ENFORCED", "") or "").strip() == "1":
        return None
    own = repository_root(Path(__file__)).resolve()
    if repo not in (own, own.parent):
        return None
    return Path(raw).expanduser().resolve()


def default_vector_cache_root(repo_root: Path | str | None = None) -> Path:
    """``<repo>/data/cache``, or the substitute folder of an isolated run."""
    repo = Path(repo_root).resolve() if repo_root is not None else repository_root(Path(__file__)).resolve()
    return _relocated_cache_root(repo) or repo / "data" / "cache"


def default_chroma_dir(repo_root: Path | str | None = None) -> Path:
    return default_vector_cache_root(repo_root) / "chromadb"


def default_sparse_dir(repo_root: Path | str | None = None) -> Path:
    return default_vector_cache_root(repo_root) / "sparse"


__all__ = ["default_chroma_dir", "default_sparse_dir", "default_vector_cache_root"]
