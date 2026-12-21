"""The documented host CLI binary paths must stay in step with what the transports actually resolve.

Governance (`.agents/rules/provider-resilience-and-healing.md`) and the sdks_mcps README tell operators
where the judging and drafting CLIs live on macOS. These tests fail if the docs drift from the
transport constants: the judging path must be the ChatGPT app path the OpenAI CLI resolver uses, and the
documented drafting bundle path must match a desktop-bundle pattern the drafting resolver globs.
"""

from __future__ import annotations

import fnmatch
import re
from pathlib import Path

import pytest

from infrastructure.sdks_mcps import openai_cli_transport as judging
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
    assert judging.OPENAI_CLI_ENV_VAR in text
    assert drafting.CLAUDE_CLI_ENV_VAR in text
    assert all(path in text for path in judging.default_openai_cli_bin_candidates()), (
        f"{doc.name} does not document the judging CLI path the resolver uses: {judging.default_openai_cli_bin_candidates()}"
    )
    assert "auth login" in text, "the one-time Claude CLI sign-in step must stay documented"
    assert "codex login" in text, "the judging CLI's enterprise sign-in step must stay documented"
    assert "PATH` is never searched" in text, "the judging CLI never falls back to PATH"


@pytest.mark.parametrize("doc", DOCS, ids=lambda p: p.name)
def test_documented_drafting_bundle_path_matches_a_resolver_glob(doc: Path) -> None:
    paths = _bundle_paths(doc.read_text(encoding="utf-8"))
    assert paths, f"{doc.name} no longer documents the desktop-bundled drafting CLI path"
    for path in paths:
        assert any(fnmatch.fnmatch(path, pattern) for pattern in drafting._DESKTOP_BUNDLE_GLOBS), (
            f"{doc.name} documents {path!r}, which no desktop-bundle glob in the drafting transport matches"
        )
