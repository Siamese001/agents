#!/usr/bin/env python3
"""Regression pins for the standalone (offline) core-governance linter bundles.

`tools/_standalone_*.py` are generated from core-governance and must share one
`CORE_GOVERNANCE_LINTERS_SHA256`; a stale copy fails readiness with `standalone_bundle_drift`.
The current bundle also carries the exemption for the CLI agent's required config paths
(`.claude/`, `CLAUDE.md`), mirroring the existing `.agents/` exemption.
"""

from __future__ import annotations

import re
from pathlib import Path

from tools import _standalone_boundary_naming as naming

REPO_ROOT = Path(__file__).resolve().parents[2]
_DIGEST_RE = re.compile(r'^CORE_GOVERNANCE_LINTERS_SHA256 = "([0-9a-f]{64})"$', re.M)


def _digest(name: str) -> str:
    match = _DIGEST_RE.search((REPO_ROOT / "tools" / name).read_text(encoding="utf-8"))
    assert match, f"{name} is missing CORE_GOVERNANCE_LINTERS_SHA256"
    return match.group(1)


def test_core_bundles_share_one_digest() -> None:
    assert _digest("_standalone_boundary_naming.py") == _digest("_standalone_security_purity.py")


def test_agent_config_paths_are_exempt_like_agents_dir() -> None:
    for rel in (".agents/rules/x.md", ".claude/rules/x.md", ".claude/skills/a/SKILL.md",
                "CLAUDE.md", "resume_graph_engine/CLAUDE.md"):
        assert naming.scan_path_for_model_tokens(rel) == [], rel


def test_model_tokens_still_flagged_outside_exempt_paths() -> None:
    assert naming.scan_path_for_model_tokens("tools/claude_router.py") != []
    assert naming.scan_path_for_model_tokens("docs/CLAUDE_notes.md") != []
