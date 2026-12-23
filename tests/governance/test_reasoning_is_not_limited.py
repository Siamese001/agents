"""Nothing in this repo may quietly cap how much a writer model or an agent reasons.

Operator request 12/23/2026: no word limits on replies or plans, and every model that writes (resume sections, voice
repair, outreach, the research brief) runs at high reasoning effort. These tests read the live configuration, so a
later edit that lowers an effort or brings back a length ceiling fails here.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parents[2]
FULL_EFFORT = {"high", "xhigh", "max"}


def _yaml(rel: str) -> dict[str, Any]:
    return yaml.safe_load((REPO_ROOT / rel).read_text(encoding="utf-8"))


@pytest.mark.parametrize(
    "rel", ["config/provider_profiles.yaml", "resume_graph_engine/src/apps_rg/config/provider_profiles.yaml"]
)
def test_every_resume_section_drafts_at_high_effort(rel: str) -> None:
    writer = _yaml(rel)["profiles"]["external_claude_generator"]
    efforts = writer["effort_by_section"]
    assert set(efforts) == set(writer["model_by_section"])
    assert {s: e for s, e in efforts.items() if e not in FULL_EFFORT} == {}


def test_every_writer_row_in_the_model_registry_is_high_effort() -> None:
    roles = _yaml("resume_graph_engine/config/models/registry.yaml")["roles"]
    writers = {
        role: row["params"]
        for role, row in roles.items()
        if role.startswith(("generation.", "repair.", "apps_research.company_brief"))
    }
    assert len(writers) >= 16
    lowered = {
        role: params for role, params in writers.items()
        if (params.get("effort") or params.get("reasoning_effort")) not in FULL_EFFORT
    }
    assert lowered == {}


def test_outreach_and_research_writers_are_high_effort() -> None:
    outreach = _yaml("outreach_engine/config/provider_profiles.yaml")["profiles"]
    writers = {name: row for name, row in outreach.items() if row.get("transport") == "claude_cli"}
    assert set(writers) >= {"executive_outreach_generator", "recruiter_outreach_generator"}
    assert {name for name, row in writers.items() if row["reasoning_effort"] not in FULL_EFFORT} == set()
    research = _yaml("apps_research/config/domain_contract/provider_profile.company_brief.v1.yaml")
    assert research["approved_model_lanes"]["primary"]["reasoning_effort"] in FULL_EFFORT


def test_recovery_and_rewrites_never_ask_for_less_reasoning() -> None:
    from apps_rg.runtime.orchestration.ResumeRunRecoveryAgent import ResumeRunRecoveryAgent
    from apps_rg.runtime.providers.ide_cli_generation import _resolved_drafting_effort

    agent = ResumeRunRecoveryAgent.__new__(ResumeRunRecoveryAgent)
    plan = agent._call_strategy_re_planner({"failing_lanes_diagnostics": {"unify_bullets": "X2 failed", "headline": "judge"}})
    assert plan["lane_overrides"]
    assert all("reasoning_effort" not in override for override in plan["lane_overrides"].values())
    for section in ("unify_bullets", "headline", "executive_summary"):
        assert _resolved_drafting_effort("low", section) in FULL_EFFORT
        assert _resolved_drafting_effort(None, section) in FULL_EFFORT


def test_replies_and_plans_have_no_length_ceiling() -> None:
    policies = {row["id"]: row for row in _yaml("config/governance/policy_registry.yaml")["policies"]}
    symbols = _yaml("config/governance/centralization_registry.yaml")
    canonical = json.dumps(symbols)
    for policy_id in ("INV-OUTPUT-MAX-WORDS", "INV-OUTPUT-MAX-CHARS", "INV-WAVE-PLAN-MAX-WORDS"):
        assert policies[policy_id]["threshold"] == 0, policy_id
        assert f'"{policy_id}": 0' in canonical, policy_id
    profile = json.loads((REPO_ROOT / "config/governance/linter_profile.json").read_text(encoding="utf-8"))
    assert profile["plan_validator"]["base_max_words"] == 0


def test_live_stage_ceilings_sit_above_the_budgets_inside_them() -> None:
    from agents._cli_helpers import (
        LIVE_E2E_TIMEOUT_S,
        LIVE_OUTREACH_STAGE_TIMEOUT_S,
        LIVE_RESEARCH_STAGE_TIMEOUT_S,
        LIVE_RESUME_STAGE_TIMEOUT_S,
    )
    from apps_research.engines.judges.v3_brief_judge import HIGH_EFFORT_RESEARCH_JUDGE_TIMEOUT_S
    from infrastructure.types.research_handoff_contracts import RESEARCH_BOUNDARY_TIMEOUT_S, RESEARCH_GATEWAY_TIMEOUT_S

    dispatch = _yaml("config/provider_profiles.yaml")["runtime_limits"]["section_dispatch"]
    outreach = _yaml("outreach_engine/config/provider_profiles.yaml")
    assert LIVE_RESEARCH_STAGE_TIMEOUT_S > 3 * RESEARCH_GATEWAY_TIMEOUT_S + HIGH_EFFORT_RESEARCH_JUDGE_TIMEOUT_S
    assert LIVE_RESUME_STAGE_TIMEOUT_S > dispatch["run_timeout_seconds"] + dispatch["patch_run_timeout_seconds"]
    assert LIVE_OUTREACH_STAGE_TIMEOUT_S > (
        RESEARCH_BOUNDARY_TIMEOUT_S + outreach["cli_drafting"]["timeout_s"] + outreach["ide_cli_judging"]["timeout_seconds"]
    )
    assert LIVE_E2E_TIMEOUT_S > LIVE_RESEARCH_STAGE_TIMEOUT_S + LIVE_RESUME_STAGE_TIMEOUT_S + LIVE_OUTREACH_STAGE_TIMEOUT_S
