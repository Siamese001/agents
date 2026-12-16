"""apps-test-model: LAW. A role's scale figure appears in the summary and its own role section, nowhere else.

Operator decision on run ea8f794a4f80 ("Summary keeps 'Led 105', the Slalom section says it too"):
a job's own scale figure (team size, budget or portfolio, number of programs or charters it ran)
may appear in the executive summary and in that one job's own section, once each. Every other
repeat stays an echo: Skills and a bullet, two roles, twice within one role, or the summary and a
different role. One shared definition drives the writer blocks, the deterministic checks, and the
whole-resume reviewer.
"""
from __future__ import annotations

import json
from typing import Any

from apps_rg.runtime.assembly.coherence_prompt_compact import compact_evidence_packet_for_prompt
from apps_rg.runtime.assembly.full_resume_llm_coherence import _build_prompt
from apps_rg.runtime.c0.allocation.detail_ownership import (
    competencies_writer_text,
    decide_competencies_detail_ownership,
    decide_detail_ownership,
)
from apps_rg.runtime.contracts.prompt_validator_vocab_ssot import (
    ROLE_SCALE_ECHO_RULE_ID,
    ROLE_SCALE_SHARE_RULE,
    ROLE_SECTION_RESERVED_DETAIL_GATE_ID,
    reserved_detail_gates,
    reserved_details_prompt_block,
    role_scale_echo_rule,
    shared_role_scale_figures,
    summary_shared_role_scale,
)
from apps_rg.runtime.quality.overlap_engine import ResumeUnit, evaluate_resume_overlap
from apps_rg.runtime.quality.resume_details import role_scale_details

_LED_ROOT = "reb_led"
_LED_THEME = "Leadership of 105 software engineers across 33 enterprise AI charters and a $25M+ SOW portfolio"
_LED_OUTCOME = "Sustained 11 core workstreams with zero red escalations and $6.77M quarterly AI engineering SOW."


def _plan() -> dict[str, Any]:
    led = {"root_bundle_theme": _LED_THEME, "root_claim_outcome": _LED_OUTCOME}
    return {
        "assignments": [
            {"section_id": "executive_summary", "root_id": _LED_ROOT, **led},
            {"section_id": "acme_narrative", "root_id": _LED_ROOT, "counts_toward_global_uniqueness": False, **led},
            {
                "section_id": "acme_bullets",
                "root_id": "reb_acme_build",
                "root_claim_text": "Built a governed agent runtime adopted by 105 software engineers.",
            },
            {
                "section_id": "beta_narrative",
                "root_id": "reb_beta",
                "counts_toward_global_uniqueness": False,
                "root_claim_text": "Directed the platform roadmap later staffed by 105 software engineers.",
            },
            {
                "section_id": "competencies",
                "root_id": "reb_skill",
                "skill_label": "Engineering leadership",
                "skill_text": "Engineering leadership of 105 software engineers and a $25M+ SOW portfolio",
            },
        ]
    }


def test_scale_figures_are_people_programs_and_budget_or_portfolio_money_only() -> None:
    keys = [d.key for d in role_scale_details(_LED_THEME)]
    assert keys == ["count:105 engineers", "count:33 charters", "num:$25m"]
    # A SOW figure is a budget or portfolio figure; detail ownership reads only the fact's scope prose.
    assert [d.key for d in role_scale_details(_LED_OUTCOME)] == ["num:$6.77m"]
    assert [d.key for d in role_scale_details("Owned a $12M annual budget")] == ["num:$12m"]
    assert role_scale_details("Drove $10M in net-new revenue and 20% gross margin expansion") == []
    assert role_scale_details("Sustained 11 core workstreams across 6 outcome-led pods") == []


def test_the_summary_facts_scale_is_shared_with_its_own_role_narrative_only() -> None:
    decided = decide_detail_ownership(_plan())
    summary_rows = decided["executive_summary"]["shared_role_scale"]
    assert {(r["label"], r["section_id"], r["rule"]) for r in summary_rows} == {
        ("105 software engineers", "acme_narrative", ROLE_SCALE_SHARE_RULE),
        ("33 enterprise AI charters", "acme_narrative", ROLE_SCALE_SHARE_RULE),
        ("$25M", "acme_narrative", ROLE_SCALE_SHARE_RULE),
    }
    own = decided["acme_narrative"]
    assert [r["label"] for r in own["shared_role_scale"]] == ["105 software engineers", "33 enterprise AI charters", "$25M"]
    own_reserved = {r["label"] for r in own["reserved_details"]}
    assert {"11 core workstreams", "zero red escalations", "$6.77M"} <= own_reserved
    assert not own_reserved & {"105 software engineers", "33 enterprise AI charters", "$25M"}
    # The summary keeps the figures: none is reserved away from it.
    assert not {r["label"] for r in decided["executive_summary"]["reserved_details"]} & {"105 software engineers", "$25M"}


def test_the_figures_stay_reserved_from_the_roles_bullets_other_roles_and_skills() -> None:
    decided = decide_detail_ownership(_plan())
    bullets = {r["label"]: r["rule"] for r in decided["acme_bullets"]["reserved_details"]}
    assert bullets["105 software engineers"] == "allocated_to_summary"  # at most once within the role
    assert "shared_role_scale" not in decided["acme_bullets"]
    other = {r["label"]: r["rule"] for r in decided["beta_narrative"]["reserved_details"]}
    assert other["105 software engineers"] == "allocated_to_summary"
    assert "shared_role_scale" not in decided["beta_narrative"]
    competencies = decide_competencies_detail_ownership(_plan())
    assert {"105 software engineers", "$25M"} <= {r["label"] for r in competencies["reserved_details"]}
    skills_text = competencies_writer_text(_plan(), competencies)
    assert "105" not in skills_text and "$25M" not in skills_text


def test_a_figure_the_summary_must_leave_to_a_role_section_is_not_shared() -> None:
    plan = _plan()
    plan["assignments"][2]["root_claim_text"] = "Rebuilt underwriting inside the $25M+ SOW portfolio."
    decided = decide_detail_ownership(plan)
    summary_reserved = {r["label"]: r["owner_section_id"] for r in decided["executive_summary"]["reserved_details"]}
    assert summary_reserved["$25M"] == "acme_bullets"
    assert "$25M" not in {r["label"] for r in decided["executive_summary"]["shared_role_scale"]}
    assert "$25M" in {r["label"] for r in decided["acme_narrative"]["reserved_details"]}
    assert "$25M" not in {r["label"] for r in decided["acme_bullets"]["reserved_details"]}


def test_writer_block_and_gate_agree_on_the_shared_figures() -> None:
    decided = decide_detail_ownership(_plan())
    own = {"detail_ownership": decided["acme_narrative"]}
    block = reserved_details_prompt_block(own)
    scope = block.split("<ROLE_SCOPE>")[1]
    assert '"105 software engineers", "33 enterprise AI charters", "$25M"' in scope
    assert "only in the executive summary and here" in scope
    owned = block.split("<DETAILS_OWNED_BY_EXECUTIVE_SUMMARY>")[1].split("</DETAILS_OWNED_BY_EXECUTIVE_SUMMARY>")[0]
    assert "105 software engineers" not in owned and '"$25M"' not in owned and "zero red escalations" in owned

    stated = "Directed 105 software engineers and a $25M+ statement-of-work book across enterprise AI programs."
    rows = reserved_detail_gates(stated, own)
    assert [r["pass"] for r in rows] == [True, True]
    assert rows[1]["observed_value"]["shared_scale_figures_stated"] == ["105 software engineers", "$25M"]

    for section_id in ("acme_bullets", "beta_narrative"):
        rows = reserved_detail_gates("Directed 105 software engineers across enterprise AI programs.", {"detail_ownership": decided[section_id]})
        ownership = next(r for r in rows if r["gate_id"] == ROLE_SECTION_RESERVED_DETAIL_GATE_ID)
        assert ownership["pass"] is False and "105 software engineers" in ownership["failure_reason"]


def _units(*placements: tuple[str, str, str]) -> list[ResumeUnit]:
    return [ResumeUnit(unit_id=f"{sid}:{i}", section_id=sid, text=text, unit_kind=kind) for i, (sid, kind, text) in enumerate(placements)]


_SUMMARY = ("executive_summary", "summary_sentence", "Led AI engineering practices with a $25M SOW portfolio across regulated utilities.")
_SHARED = {"$25m": frozenset({"acme_narrative"})}


def _repeats(units: list[ResumeUnit]) -> list[str]:
    report = evaluate_resume_overlap(units, summary_shared_figures=_SHARED)
    return [f.observed_value for f in report.findings if f.finding_type == "REPEATED_NUMBER_UNIT"]


def test_the_repeat_check_allows_the_summary_and_own_role_pair_only() -> None:
    own = ("acme_narrative", "narrative", "Directed delivery teams owning a $25M SOW portfolio for grid operators.")
    assert _repeats(_units(_SUMMARY, own)) == []
    # Without the shared decision the same pair is still a repeat.
    assert evaluate_resume_overlap(_units(_SUMMARY, own)).findings
    other_role = ("beta_narrative", "narrative", "Directed delivery teams owning a $25M SOW portfolio for grid operators.")
    assert _repeats(_units(_SUMMARY, other_role))
    bullet_too = ("acme_bullets", "bullet", "Rebuilt underwriting pipelines inside the $25M SOW portfolio for insurers.")
    assert _repeats(_units(_SUMMARY, own, bullet_too))
    skills = ("competencies", "competency_term", "$25M SOW portfolio governance")
    assert _repeats(_units(skills, bullet_too))
    second_summary = ("executive_summary", "summary_sentence", "Owned a $25M SOW portfolio as practice lead.")
    assert _repeats(_units(_SUMMARY, second_summary))


def _final_resume(entries: list[dict[str, Any]]) -> dict[str, Any]:
    summary_plan = {"detail_ownership": {"section_id": "executive_summary", "reserved_details": [], "shared_role_scale": entries}}
    return {
        "sections": [
            {
                "section_id": "executive_summary",
                "section_kind": "generated_lane",
                "l2_output_snapshot": {
                    "selected_fact_plan": summary_plan,
                    "resume_display_text": _SUMMARY[2],
                    "claim_ledger": [{"claim_text": _SUMMARY[2], "source_fact_ids": ["f1"]}],
                },
            },
            {
                "section_id": "acme_narrative",
                "section_kind": "generated_lane",
                "l2_output_snapshot": {
                    "resume_display_text": "Directed delivery teams owning a $25M SOW portfolio for grid operators.",
                    "claim_ledger": [{"claim_text": "Directed delivery teams owning a $25M SOW portfolio.", "source_fact_ids": ["f1"]}],
                },
            },
        ]
    }


def test_the_reviewer_is_told_the_same_pair_and_that_every_other_repeat_is_an_echo() -> None:
    entries = decide_detail_ownership(_plan())["executive_summary"]["shared_role_scale"]
    final_resume = _final_resume(entries)
    assert summary_shared_role_scale(final_resume) == entries
    assert shared_role_scale_figures(entries) == {"$25m": frozenset({"acme_narrative"})}

    from apps_rg.runtime.assembly.full_resume_llm_coherence import build_full_resume_evidence_packet

    packet = build_full_resume_evidence_packet(final_resume)
    assert {"label": "$25M", "section_id": "acme_narrative"} in packet["shared_role_scale"]
    assert not [f for f in packet["overlap_engine_report"]["findings"] if f["finding_type"] == "REPEATED_NUMBER_UNIT"]
    assert compact_evidence_packet_for_prompt(packet)["shared_role_scale"] == packet["shared_role_scale"]

    prompt = _build_prompt(full_resume_text="x", target_company="", target_role="", jd_context="", evidence_packet=packet)
    rule = role_scale_echo_rule(packet["shared_role_scale"])
    assert rule in prompt and f"{ROLE_SCALE_ECHO_RULE_ID}:" in rule
    assert '"105 software engineers" (Executive Summary and acme_narrative)' in rule
    for other in ("in Skills and a bullet", "in two roles", "twice within one role", "in the summary and a different role"):
        assert other in rule
    assert json.dumps(packet["shared_role_scale"], ensure_ascii=False, sort_keys=True, separators=(",", ":")) in prompt


def test_without_a_shared_decision_nothing_changes() -> None:
    final_resume = _final_resume([])
    final_resume["sections"][0]["l2_output_snapshot"]["selected_fact_plan"] = {}
    assert summary_shared_role_scale(final_resume) == []
    assert "none" in role_scale_echo_rule([])
    narrative_only = {"assignments": [r for r in _plan()["assignments"] if r["section_id"] != "executive_summary"]}
    decided = decide_detail_ownership(narrative_only)
    assert "shared_role_scale" not in decided["executive_summary"]
    assert "shared_role_scale" not in decided["acme_narrative"]
