#!/usr/bin/env python3
"""Regression pins for the Claude Code view of this repo's Antigravity config.

`.agents/` stays the single source of truth; Claude Code reads it through:
1. `CLAUDE.md` next to every `AGENTS.md`, importing it (`@AGENTS.md`).
2. `.claude/rules/*` symlinks for `always_on` / `glob` rules (glob rules carry a mirrored `paths:` key).
3. `.claude/skills/<name>` symlinks for `model_decision` rules and `.agents/skills/*`.
"""

from __future__ import annotations

import os
import re
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
AGENTS_DIR = REPO_ROOT / ".agents"
CLAUDE_DIR = REPO_ROOT / ".claude"
_FM = re.compile(r"\A---\n(.*?)\n---\n", re.S)
_SKIP_PARTS = {".git", ".venv", ".worktrees", "node_modules", "worktrees"}


def _frontmatter(path: Path) -> dict[str, str]:
    match = _FM.match(path.read_text(encoding="utf-8"))
    out: dict[str, str] = {}
    for line in (match.group(1).splitlines() if match else []):
        if ":" in line and not line.startswith((" ", "-")):
            key, val = line.split(":", 1)
            out[key.strip()] = val.strip()
    return out


def _agents_md_files() -> list[Path]:
    return sorted(
        p for p in REPO_ROOT.rglob("AGENTS.md")
        if not (_SKIP_PARTS & set(p.relative_to(REPO_ROOT).parts))
    )


def _rules() -> list[Path]:
    return sorted((AGENTS_DIR / "rules").glob("*.md"))


@pytest.mark.parametrize("agents_md", _agents_md_files(), ids=lambda p: str(p.relative_to(REPO_ROOT)))
def test_every_agents_md_has_claude_md_import(agents_md: Path) -> None:
    claude_md = agents_md.with_name("CLAUDE.md")
    assert claude_md.is_file(), f"missing {claude_md.relative_to(REPO_ROOT)}"
    first = claude_md.read_text(encoding="utf-8").splitlines()[0].strip()
    assert first == "@AGENTS.md", f"{claude_md.relative_to(REPO_ROOT)} must start with '@AGENTS.md'"


@pytest.mark.parametrize("rule", _rules(), ids=lambda p: p.stem)
def test_rule_is_exposed_by_trigger(rule: Path) -> None:
    trigger = _frontmatter(rule).get("trigger", "always_on")
    link = (CLAUDE_DIR / "skills" / rule.stem / "SKILL.md") if trigger == "model_decision" \
        else (CLAUDE_DIR / "rules" / rule.name)
    assert link.is_symlink(), f"{rule.name} ({trigger}) should be exposed at {link.relative_to(REPO_ROOT)}"
    assert link.resolve() == rule.resolve(), f"{link.relative_to(REPO_ROOT)} must point at {rule.relative_to(REPO_ROOT)}"


@pytest.mark.parametrize("rule", [r for r in _rules() if _frontmatter(r).get("trigger") == "glob"],
                         ids=lambda p: p.stem)
def test_glob_rule_paths_mirror_globs(rule: Path) -> None:
    text = rule.read_text(encoding="utf-8")
    globs = _frontmatter(rule).get("globs", "")
    assert re.search(rf"^paths:\n  - {re.escape(globs)}$", _FM.match(text).group(1), re.M), \
        f"{rule.name}: `paths:` must mirror `globs: {globs}`"


def test_agents_skills_are_linked() -> None:
    for skill in sorted((AGENTS_DIR / "skills").iterdir()):
        if not (skill / "SKILL.md").is_file():
            continue
        link = CLAUDE_DIR / "skills" / skill.name
        assert link.is_symlink() and link.resolve() == skill.resolve(), f"missing .claude/skills/{skill.name}"


def test_claude_links_are_relative_and_resolve() -> None:
    for sub in ("rules", "skills"):
        for path in (CLAUDE_DIR / sub).rglob("*"):
            if not path.is_symlink():
                continue
            target = os.readlink(path)
            assert not os.path.isabs(target), f"{path.relative_to(REPO_ROOT)} must use a relative link (worktree-safe)"
            assert path.exists(), f"dangling link {path.relative_to(REPO_ROOT)} -> {target}"
