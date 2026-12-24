"""Where the canonical résumé vector store lives, for every tool that reads it.

The store is git-ignored. The primary checkout owns the full one; a worktree may hold none, a seeded copy, or a few
rows left by a local run. The primary's store therefore wins whenever it exists, whatever the worktree holds.
"""

from __future__ import annotations

import subprocess
from pathlib import Path

CHROMA_STORE_REL = "resume_graph_engine/data/cache/chromadb"
CHROMA_CATALOG_NAME = "chroma.sqlite3"


def primary_checkout(start: Path) -> Path:
    """The checkout that owns the shared git directory (``start`` itself outside a linked worktree)."""
    try:
        proc = subprocess.run(
            ["git", "-C", str(start), "rev-parse", "--git-common-dir"],
            capture_output=True,
            text=True,
            shell=False,
            timeout=5,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return start.resolve()
    if proc.returncode == 0 and proc.stdout.strip():
        common = Path(proc.stdout.strip())
        resolved = (common if common.is_absolute() else (start / common)).resolve()
        if resolved.name == ".git":
            return resolved.parent
    return start.resolve()


def canonical_chroma_dir(repo_root: Path) -> Path | None:
    """The primary checkout's store; ``repo_root``'s own only when the primary has none; ``None`` without either."""
    for base in (primary_checkout(repo_root), repo_root):
        store = base / CHROMA_STORE_REL
        if (store / CHROMA_CATALOG_NAME).is_file():
            return store.resolve()
    return None


def resolve_configured_chroma_path(raw: str, repo_root: Path) -> str:
    """Resolve a configured path: the repo-relative default means the canonical store, anything else stays as given."""
    if raw and Path(raw) == Path(CHROMA_STORE_REL):
        store = canonical_chroma_dir(repo_root)
        return str(store if store is not None else (repo_root / CHROMA_STORE_REL).resolve())
    return raw
