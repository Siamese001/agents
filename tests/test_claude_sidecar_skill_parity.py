"""Parity: every `tools/run_sidecar.py` AGENT_SPECS id has a manual-only Claude skill that points at a real prompt.

Claude desktop "Run now" launches report `scheduledTaskId` = the skill/task id, which the launch detector
accepts only when it is an `AGENT_SPECS` id. This test pins the id <-> skill <-> prompt mapping so a renamed
skill or prompt cannot silently break run-button detection.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from tools import run_sidecar

REPO_ROOT = Path(__file__).resolve().parents[1]
SKILLS_DIR = REPO_ROOT / ".claude" / "skills"
PROMPT_REF_RE = re.compile(r"`(automations/prompts/[A-Za-z0-9_\-]+\.md)`")


def _frontmatter(text: str) -> dict[str, str]:
    lines = text.splitlines()
    assert lines and lines[0].strip() == "---", "SKILL.md must start with YAML frontmatter"
    fields: dict[str, str] = {}
    for line in lines[1:]:
        if line.strip() == "---":
            return fields
        key, sep, value = line.partition(":")
        if sep:
            fields[key.strip()] = value.strip()
    raise AssertionError("SKILL.md frontmatter is not terminated")


def test_agent_specs_has_seven_agents_ids() -> None:
    ids = sorted(run_sidecar.AGENT_SPECS)
    assert len(ids) == 7
    assert all(agent_id.startswith("agents-") for agent_id in ids)


@pytest.mark.parametrize("agent_id", sorted(run_sidecar.AGENT_SPECS))
def test_agent_spec_has_manual_claude_skill_with_existing_prompt(agent_id: str) -> None:
    skill_md = SKILLS_DIR / agent_id / "SKILL.md"
    assert skill_md.is_file(), f"missing Claude skill for {agent_id}: {skill_md}"
    text = skill_md.read_text(encoding="utf-8")
    fm = _frontmatter(text)
    assert fm.get("name") == agent_id
    assert fm.get("disable-model-invocation") == "true", f"{agent_id} skill must be manual-only"
    refs = PROMPT_REF_RE.findall(text)
    assert refs, f"{agent_id} skill does not reference an automations/prompts/*.md file"
    for ref in refs:
        assert (REPO_ROOT / ref).is_file(), f"{agent_id} skill references missing prompt {ref}"
