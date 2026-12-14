"""The documented host CLI binary paths must stay in step with what the transports actually resolve.

Governance (`.agents/rules/provider-resilience-and-healing.md`) and the sdks_mcps README tell operators
where the judging and drafting CLIs live on macOS. These tests fail if the docs drift from the
transport constants: the judging path must be one the agy resolver probes, and the documented drafting
bundle path must match a desktop-bundle pattern the drafting resolver globs.
"""

from __future__ import annotations

import fnmatch
import re
from pathlib import Path

import pytest

from infrastructure.sdks_mcps import agy_cli_transport as agy
from infrastructure.sdks_mcps import host_cli_drafting_transport as drafting

REPO_ROOT = Path(__file__).resolve().parents[3]
DOCS = (
    REPO_ROOT / ".agents" / "rules" / "provider-resilience-and-healing.md",
    REPO_ROOT / "infrastructure" / "sdks_mcps" / "README.md",
)


def _bundle_paths(text: str) -> list[str]:
    """Documented desktop-bundle paths (backticked or exported), normalised to a ~-rooted form."""
    found = re.findall(r"(?:~|\$HOME)/Library/Application Support/[^`\"\n]+/MacOS/[A-Za-z]+", text)
    return [p.replace("$HOME", "~", 1) for p in found]


@pytest.mark.parametrize("doc", DOCS, ids=lambda p: p.name)
def test_docs_name_both_env_vars_and_the_stable_judging_path(doc: Path) -> None:
    text = doc.read_text(encoding="utf-8")
    assert agy.AGY_CLI_ENV_VAR in text
    assert drafting.CLAUDE_CLI_ENV_VAR in text
    assert any(path in text for path in agy.DEFAULT_MACOS_AGY_HELPER_PATHS), (
        f"{doc.name} documents an agy path the resolver never probes: {agy.DEFAULT_MACOS_AGY_HELPER_PATHS}"
    )
    assert "auth login" in text, "the one-time CLI sign-in step must stay documented"


@pytest.mark.parametrize("doc", DOCS, ids=lambda p: p.name)
def test_documented_drafting_bundle_path_matches_a_resolver_glob(doc: Path) -> None:
    paths = _bundle_paths(doc.read_text(encoding="utf-8"))
    assert paths, f"{doc.name} no longer documents the desktop-bundled drafting CLI path"
    for path in paths:
        assert any(fnmatch.fnmatch(path, pattern) for pattern in drafting._DESKTOP_BUNDLE_GLOBS), (
            f"{doc.name} documents {path!r}, which no desktop-bundle glob in the drafting transport matches"
        )
