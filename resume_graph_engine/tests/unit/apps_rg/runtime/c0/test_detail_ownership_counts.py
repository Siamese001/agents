"""apps-test-model: LAW. A counted noun phrase ("11 core workstreams") is a cross-section detail.

Run 7ef6a838890d: the summary said "kept 11 core workstreams free of red escalations" and the
Slalom bullet said "into governed production across 11 core workstreams"; both coherence judges
failed ``zero_cross_section_metric_echo``. A bare count with a noun phrase was not a detail, so no
ownership rule saw it. Two mentions are the same count when the number and the plural head noun
match; years, durations, numbers the number-unit extractor owns, and numbers named by the word
before them ("SOC 2", "Fortune 200") are not counts. A count the summary's own allocated root
states belongs to the summary, and a role section whose evidence names it leaves it out.
"""
from __future__ import annotations

from typing import Any

import pytest

from apps_rg.runtime.c0.allocation.detail_ownership import DETAIL_OWNERSHIP_KEY, decide_detail_ownership
from apps_rg.runtime.contracts.prompt_validator_vocab_ssot import (
    RESERVED_DETAIL_INSTEAD,
    ROLE_SECTION_RESERVED_DETAIL_GATE_ID,
    reserved_detail_gates,
    reserved_details_prompt_block,
)
from apps_rg.runtime.quality.resume_details import extract_details

_SUMMARY_7EF6 = (
    "Led 100+ software engineers and data leaders for a Fortune 200 energy and utility company through "
    "outcome-led pods and embedded co-delivery teams that kept 11 core workstreams free of red escalations."
)
_SLALOM_7EF6 = (
    "Architected and led production agentic AI client delivery and A2A multi-agent orchestration across "
    "enterprise transformations, advancing a $3.5M modernization program, SCADA grid-restoration intelligence, "
    "and outage self-service targeting 20% call-center deflection, which moved fragmented AI pilots into "
    "governed production across 11 core workstreams."
)
# The two roots' prose in the run's allocation plan: the summary's root fingerprint carries only
# the zero outcome, the bullet's root fingerprint is empty, and both prose fields carry the count.
_PLAN_7EF6 = {
    "assignments": [
        {
            "section_id": "executive_summary",
            "root_id": "reb_slalom_engineering_practice_leadership",
            "metric_fingerprint_tokens": ["zero:workstreams escalated"],
            "root_claim_text": "Led 100+ software engineers across outcome-led pods with 11 core workstreams and zero workstreams escalated as off track.",
        },
        {
            "section_id": "slalom_bullets",
            "root_id": "reb_slalom_agentic_client_delivery",
            "metric_fingerprint_tokens": [],
            "root_claim_outcome": "Moved fragmented AI pilots into governed production across 11 core workstreams.",
        },
    ]
}


def _counts(text: str) -> dict[str, str]:
    return {d.key: d.label for d in extract_details(text) if d.kind == "count"}


def test_the_run_7ef6_pair_is_one_detail_in_both_sections() -> None:
    assert _counts(_SUMMARY_7EF6) == {"count:100 engineers": "100+ software engineers", "count:11 workstreams": "11 core workstreams"}
    assert _counts(_SLALOM_7EF6) == {"count:11 workstreams": "11 core workstreams"}


def test_the_summary_owns_a_count_its_own_allocated_root_states_and_the_role_section_is_told() -> None:
    """Run 304bc3cfe5fd: told to drop its own "11 core workstreams", the summary invented a scope."""
    decided = decide_detail_ownership(_PLAN_7EF6)
    assert not [r for r in decided["executive_summary"]["reserved_details"] if r["key"].startswith("count:")]
    assert decided["slalom_bullets"]["reserved_details"] == [
        {
            "key": "count:11 workstreams",
            "context": [],
            "label": "11 core workstreams",
            "owner_section_id": "executive_summary",
            "rule": "allocated_to_summary",
        }
    ]

    summary_plan = {DETAIL_OWNERSHIP_KEY: decided["executive_summary"]}
    assert all(g["pass"] for g in reserved_detail_gates(_SUMMARY_7EF6, summary_plan))
    role_plan = {DETAIL_OWNERSHIP_KEY: decided["slalom_bullets"]}
    gate = reserved_detail_gates(_SLALOM_7EF6, role_plan)[0]
    assert gate["gate_id"] == ROLE_SECTION_RESERVED_DETAIL_GATE_ID and gate["pass"] is False
    assert '"11 core workstreams"' in gate["failure_reason"] and RESERVED_DETAIL_INSTEAD in gate["failure_reason"]
    block = reserved_details_prompt_block(role_plan)
    assert '"11 core workstreams"' in block and RESERVED_DETAIL_INSTEAD in block
    rewritten = _SLALOM_7EF6.replace(" across 11 core workstreams", "")
    assert reserved_detail_gates(rewritten, role_plan)[0]["pass"] is True


def test_the_selector_drops_a_role_candidate_stating_the_summary_owned_count() -> None:
    from apps_rg.runtime.judges.bullet_pool_claude_selector import _selector_valid_bullet_paths
    from apps_rg.runtime.reasoning.bullet_lane_self_consistency import SelfConsistencyPath
    from apps_rg.runtime.reasoning.employment_bullet_pool import build_employment_targeting_context

    role_plan = {DETAIL_OWNERSHIP_KEY: decide_detail_ownership(_PLAN_7EF6)["slalom_bullets"]}
    context = build_employment_targeting_context(
        {"selected_fact_plan": role_plan, "allowed_fact_ids": ["bul_slalom_002"], "jd_text": "", "briefing": ""},
        section_lane="slalom_bullets",
    )
    path = SelfConsistencyPath(
        path_index=0, temperature=0.7, runtime_generation_status="REAL_LLM", raw_output="{}",
        parsed={"bullets": [{"bullet_id": "bul_slalom_002", "bullet_text": _SLALOM_7EF6, "source_fact_ids": ["bul_slalom_002"]}], "claim_ledger": []},
        parse_error="", provider_result=None,
    )
    kept, receipt = _selector_valid_bullet_paths([path], required_bullet_ids=("bul_slalom_002",), targeting_context=context)
    assert kept[0].parsed is None
    assert receipt["paths"][0]["rejections"][0]["details"] == ['"11 core workstreams"']


def test_a_count_only_a_derived_summary_row_names_stays_with_the_role_section() -> None:
    plan = {
        "assignments": [
            {**_PLAN_7EF6["assignments"][0], "counts_toward_global_uniqueness": False},
            _PLAN_7EF6["assignments"][1],
        ]
    }
    decided = decide_detail_ownership(plan)
    (reserved,) = [r for r in decided["executive_summary"]["reserved_details"] if r["key"].startswith("count:")]
    assert (reserved["owner_section_id"], reserved["rule"]) == ("slalom_bullets", "named_by_both_allocated_to_neither")
    summary_plan = {DETAIL_OWNERSHIP_KEY: decided["executive_summary"]}
    block = reserved_details_prompt_block(summary_plan)
    assert RESERVED_DETAIL_INSTEAD in block and "generically" not in block
    assert reserved_detail_gates(_SUMMARY_7EF6, summary_plan)[0]["pass"] is False


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("exposing hidden coupling across 120+ service dependencies", {"count:120 dependencies": "120+ service dependencies"}),
        ("instrumented 8 telemetry surfaces", {"count:8 surfaces": "8 telemetry surfaces"}),
        ("gating 18 architecture violation patterns pre-merge", {"count:18 patterns": "18 architecture violation patterns"}),
        ("staffed 40 sales engineers using shared models", {"count:40 engineers": "40 sales engineers"}),
    ],
)
def test_counted_noun_phrases_key_on_number_and_head_noun(text: str, expected: dict[str, str]) -> None:
    assert _counts(text) == expected


@pytest.mark.parametrize(
    "text",
    [
        "Delivered 100% citation accuracy and 99.9% uptime.",
        "Generated $22M in IP-led revenue across 5,750+ seats.",
        "Grew the AI/ML engineering team from 8 to 28.",
        "Brings 15 years of regulated delivery and shipped 6 months early.",
        "In 2019 releases moved to the cloud.",
        "Built SOC 2 controls and BCBS 239 lineage for Tier 1 banks.",
        "Served a Fortune 200 energy and utility company.",
        "Powered a 50-user executive intelligence portal.",
    ],
)
def test_figures_years_durations_and_named_numbers_are_not_counts(text: str) -> None:
    assert _counts(text) == {}


def test_counts_with_different_heads_or_numbers_do_not_collide() -> None:
    ratio = _counts("converted 5 of 8 regional carrier assessments")
    surfaces = _counts("instrumented 8 telemetry surfaces")
    assert set(ratio).isdisjoint(surfaces)
    plan: dict[str, Any] = {
        "assignments": [
            {"section_id": "executive_summary", "root_claim_text": "Instrumented 8 telemetry surfaces for agent runtime health."},
            {"section_id": "insurtech_bullets", "root_claim_text": "Converted 5 of 8 regional carrier assessments into contracts."},
            {"section_id": "unify_bullets", "root_claim_text": "Led 12 core workstreams to production."},
        ]
    }
    assert decide_detail_ownership(plan)["executive_summary"]["reserved_details"] == []
