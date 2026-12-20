"""Where the central core-governance plugin lives, for every loader in this repo.

One resolver so a run can point the whole repo at another core-governance checkout (a release
worktree under review, for example) with one variable instead of patching each loader.

Precedence for the plugin's ``mcp`` folder:

1. ``CORE_GOVERNANCE_MCP_DIR``: an explicit ``mcp`` folder (kept for existing callers and tests).
2. ``CORE_GOVERNANCE_PLUGIN_ROOT``: a plugin checkout; its ``mcp`` folder is used.
3. ``~/.gemini/config/plugins/core-governance/mcp``, the installed plugin.

The plugin root follows the same order (``CORE_GOVERNANCE_PLUGIN_ROOT``, then the parent of
``CORE_GOVERNANCE_MCP_DIR``, then the installed plugin). Stdlib only: ``tools/`` gates import it
before the repo's dependencies are guaranteed to be installed.
"""
from __future__ import annotations

import os
from pathlib import Path

DEFAULT_CORE_GOVERNANCE_PLUGIN_ROOT = Path.home() / ".gemini" / "config" / "plugins" / "core-governance"


def _env_path(name: str) -> Path | None:
    raw = os.environ.get(name)
    if not raw or not raw.strip():
        return None
    return Path(raw.strip()).expanduser().resolve()


def core_governance_plugin_root() -> Path:
    """The core-governance plugin checkout this process should load from."""
    root = _env_path("CORE_GOVERNANCE_PLUGIN_ROOT")
    if root is not None:
        return root
    mcp_dir = _env_path("CORE_GOVERNANCE_MCP_DIR")
    if mcp_dir is not None:
        return mcp_dir.parent
    return DEFAULT_CORE_GOVERNANCE_PLUGIN_ROOT


def core_governance_mcp_dir() -> Path:
    """The core-governance ``mcp`` folder this process should load modules from."""
    mcp_dir = _env_path("CORE_GOVERNANCE_MCP_DIR")
    if mcp_dir is not None:
        return mcp_dir
    root = _env_path("CORE_GOVERNANCE_PLUGIN_ROOT")
    if root is not None:
        return root / "mcp"
    return DEFAULT_CORE_GOVERNANCE_PLUGIN_ROOT / "mcp"


__all__ = [
    "DEFAULT_CORE_GOVERNANCE_PLUGIN_ROOT",
    "core_governance_mcp_dir",
    "core_governance_plugin_root",
]
