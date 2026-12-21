"""Judge-visible Stage B rubric: blind judges see questions, never weights, tags, or profile labels.

Scoring (`score_v3_atomic_checks`) applies weights and derives failure tags server-side, so
exposing them to the judge only anchors verdicts. The central blind protocol forbids them.
"""
from __future__ import annotations

import json

import pytest

from apps_eval.graders.judge._core_governance_bridge import get_judge_blind_protocol_v3
from apps_eval.graders.judge.v3_evaluator import DEFAULT_V3_DRAFT_KEYS, build_v3_evaluation_bundle
from apps_eval.graders.judge.v3_registry import (
    JudgeRubricRegistryV3,
    render_v3_judge_visible_rubric,
    render_v3_rubric_prompt,
)

_BLIND = get_judge_blind_protocol_v3()
_REGISTRY = JudgeRubricRegistryV3.load()
_PROFILES = [p if hasattr(p, "checks") else _REGISTRY.get_profile(p) for p in _REGISTRY.list_profiles()]


@pytest.mark.parametrize("profile", _PROFILES, ids=lambda p: p.profile_id)
def test_every_profile_renders_blind_with_all_questions(profile) -> None:
    rendered = render_v3_judge_visible_rubric(profile)

    assert _BLIND.scan_judge_visible_leaks(rendered) == []
    assert profile.profile_id not in rendered
    assert profile.cold_read_question in rendered
    for chk in profile.checks:
        assert f"- {chk.id}: {chk.question}" in rendered
        assert chk.failure_tag not in rendered
    assert "w=" not in rendered and "CRITICAL" not in rendered and "WEIGHTED" not in rendered


def test_audit_renderer_remains_leaky_and_is_not_the_judge_renderer() -> None:
    profile = _PROFILES[0]

    assert _BLIND.scan_judge_visible_leaks(render_v3_rubric_prompt(profile))
    assert render_v3_rubric_prompt(profile) != render_v3_judge_visible_rubric(profile)


def _envelope(prompt: str) -> dict:
    start = prompt.index("\n", prompt.index("<sealed_blind_evaluation_envelope")) + 1
    return json.loads(prompt[start : prompt.index("\n</sealed_blind_evaluation_envelope>")])


def test_bundle_prompt_wrapper_is_blind_and_draft_keys_split_envelope() -> None:
    payload = {
        "targeting_brief_text": "# Northwind briefing\n- Imogen Castellane leads revenue.",
        "verified_external_sources": [{"family": "company_basics", "evidence": "Northwind appoints CRO"}],
    }

    _, _, prompt = build_v3_evaluation_bundle(
        profile_token="company_research_brief:targeting_brief_handoff",
        artifact_id="targeting_brief:Northwind",
        raw_input=payload,
        author_model_family="anthropic",
        draft_keys=("targeting_brief_text",),
    )

    wrapper = prompt[: prompt.index("<sealed_blind_evaluation_envelope")]
    assert _BLIND.scan_judge_visible_leaks(wrapper) == []
    env = _envelope(prompt)
    assert list(env["candidate_draft_first"]) == ["targeting_brief_text"]
    assert list(env["source_evidence_after_draft"]) == ["verified_external_sources"]


def test_default_draft_keys_keep_unmatched_payload_whole() -> None:
    payload = {"overview": {"tagline": "Northwind lending"}, "company_brief_text": "Northwind brief."}

    _, _, prompt = build_v3_evaluation_bundle(
        profile_token="company_research_brief:company_brief_synthesis",
        artifact_id="company_brief:Northwind",
        raw_input=payload,
        author_model_family="anthropic",
    )

    env = _envelope(prompt)
    assert "company_brief_text" not in DEFAULT_V3_DRAFT_KEYS
    assert env["candidate_draft_first"] == payload
    assert env["source_evidence_after_draft"] == {}
