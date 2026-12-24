"""apps-test-model: LAW. A role's team size appears in the summary and its own role section, nowhere else.

A job's team size (the head count of the group it led) may appear in the executive summary and in
that one job's own section, once each. Since the operator decision of 12/22/2026 the summary tells the
Unify team and the 105-person team appears only in the Slalom section, so the 105 rows below show the
rule on a plan that still allocates it to the summary. Nothing else of that fact is shared: its
charter or program counts and its budget, portfolio, or statement-of-work money stay in the
summary. Run 89fb00004417 shows the wider rule failing: the Slalom narrative was told it shared
"$25M" and two charter counts, wrote the SOW portfolio, and the judge blocked it as a summary echo.
Every other repeat stays an echo: Skills and a bullet, two roles, twice within one role, or the
summary and a different role. One shared definition drives the writer blocks, the deterministic
checks, and the whole-resume reviewer.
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
    ROLE_SCOPE_GATE_ID,
    ROLE_SECTION_RESERVED_DETAIL_GATE_ID,
    reserved_detail_gates,
    reserved_details_prompt_block,
    role_scale_echo_rule,
    summary_shared_role_scale,
)
from apps_rg.runtime.quality.overlap_engine import ResumeUnit, evaluate_resume_overlap

_LED_ROOT = "reb_led"
_TEAM = "105 software engineers and data leaders"
_LED_THEME = f"Leadership of {_TEAM} across 33 enterprise AI charters and a $25M+ SOW portfolio"
_LED_OUTCOME = "Sustained 11 core workstreams with zero workstreams escalated as off track and $6.77M quarterly AI engineering SOW."
_SUMMARY_ONLY = {"33 enterprise AI charters", "$25M", "11 core workstreams", "zero workstreams escalated", "$6.77M"}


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


def test_only_the_led_groups_head_count_is_shared_with_its_own_role_narrative() -> None:
    decided = decide_detail_ownership(_plan())
    summary_rows = decided["executive_summary"]["shared_role_scale"]
    assert [(r["key"], r["label"], r["section_id"], r["rule"]) for r in summary_rows] == [
        ("count:105 engineers", _TEAM, "acme_narrative", ROLE_SCALE_SHARE_RULE),
    ]
    own = decided["acme_narrative"]
    assert own["shared_role_scale"] == summary_rows
    own_reserved = {r["label"]: r["rule"] for r in own["reserved_details"]}
    # The fact's charter counts, its SOW portfolio money, and its outcome details stay in the summary.
    assert _SUMMARY_ONLY <= set(own_reserved)
    assert {own_reserved[label] for label in _SUMMARY_ONLY} == {"stated_by_summary_allocated_fact"}
    assert not {label for label in own_reserved if label.startswith("105")}
    # The summary keeps every figure of its fact: none is reserved away from it.
    assert not {r["label"] for r in decided["executive_summary"]["reserved_details"]} & ({_TEAM} | _SUMMARY_ONLY)


def test_the_team_size_stays_reserved_from_the_roles_bullets_other_roles_and_skills() -> None:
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


def test_a_team_size_the_summary_must_leave_to_a_role_section_is_not_shared() -> None:
    plan = _plan()
    plan["assignments"][0]["counts_toward_global_uniqueness"] = False  # rule 3 now gives the count to the bullets
    decided = decide_detail_ownership(plan)
    summary_reserved = {r["label"]: r["owner_section_id"] for r in decided["executive_summary"]["reserved_details"]}
    assert summary_reserved["105 software engineers"] == "acme_bullets"
    assert "shared_role_scale" not in decided["executive_summary"]
    assert "shared_role_scale" not in decided["acme_narrative"]
    assert "105 software engineers" in {r["label"] for r in decided["acme_narrative"]["reserved_details"]}


def test_writer_block_and_gates_agree_on_the_shared_team_size() -> None:
    decided = decide_detail_ownership(_plan())
    own = {"detail_ownership": decided["acme_narrative"]}
    block = reserved_details_prompt_block(own)
    scope = block.split("<ROLE_SCOPE>")[1]
    assert f'once, as "{_TEAM}", naming the whole group as written' in scope
    assert "only in the executive summary and here" in scope
    assert "leave out its charter and program counts, its budget, portfolio, and statement-of-work money" in scope
    assert "Apart from that team size, do not reuse more than 4 consecutive words" in scope
    assert '"$25M"' not in scope and "33 enterprise AI charters" not in scope
    owned = block.split("<DETAILS_OWNED_BY_EXECUTIVE_SUMMARY>")[1].split("</DETAILS_OWNED_BY_EXECUTIVE_SUMMARY>")[0]
    assert "105 software engineers" not in owned
    assert all(f'"{label}"' in owned for label in _SUMMARY_ONLY)

    stated = f"Directed {_TEAM} delivering production agentic AI programs for regulated utilities."
    rows = {r["gate_id"]: r for r in reserved_detail_gates(stated, own)}
    assert [r["pass"] for r in rows.values()] == [True, True]
    assert rows[ROLE_SCOPE_GATE_ID]["observed_value"]["shared_scale_figures_stated"] == [_TEAM]
    assert rows[ROLE_SCOPE_GATE_ID]["observed_value"]["reused_word_runs"] == []

    # Run 89fb00004417's patch-round draft: the SOW portfolio money is the summary's, not shared.
    money = f"Directed AI programs and led {_TEAM} across a cumulative $25M+ statement-of-work portfolio."
    ownership = next(r for r in reserved_detail_gates(money, own) if r["gate_id"] == ROLE_SECTION_RESERVED_DETAIL_GATE_ID)
    assert ownership["pass"] is False and '"$25M"' in ownership["failure_reason"]
    charters = f"Led {_TEAM} who ran 33 enterprise AI charters for regulated utilities."
    ownership = next(r for r in reserved_detail_gates(charters, own) if r["gate_id"] == ROLE_SECTION_RESERVED_DETAIL_GATE_ID)
    assert ownership["pass"] is False and "33 enterprise AI charters" in ownership["failure_reason"]

    for section_id in ("acme_bullets", "beta_narrative"):
        rows_other = reserved_detail_gates(
            "Directed 105 software engineers across enterprise AI programs.", {"detail_ownership": decided[section_id]}
        )
        ownership = next(r for r in rows_other if r["gate_id"] == ROLE_SECTION_RESERVED_DETAIL_GATE_ID)
        assert ownership["pass"] is False and "105 software engineers" in ownership["failure_reason"]


def test_the_shared_team_size_phrase_is_not_reused_wording_but_the_words_around_it_are() -> None:
    own = {"detail_ownership": decide_detail_ownership(_plan())["acme_narrative"]}
    # Six words of the fact, but they are the team size the narrative is told to state as written.
    plain = f"Led {_TEAM} building governed agent platforms for regulated utilities."
    gate = next(r for r in reserved_detail_gates(plain, own) if r["gate_id"] == ROLE_SCOPE_GATE_ID)
    assert gate["pass"] is True, gate["failure_reason"]
    # The fact's wording beyond the team size is still reuse, and the gate names that run only.
    copied = f"Led {_TEAM} across 33 enterprise AI charters for regulated utilities."
    gate = next(r for r in reserved_detail_gates(copied, own) if r["gate_id"] == ROLE_SCOPE_GATE_ID)
    assert gate["pass"] is False
    assert gate["observed_value"]["reused_word_runs"] == ['"across 33 enterprise ai charters"']


def _units(*placements: tuple[str, str, str]) -> list[ResumeUnit]:
    return [ResumeUnit(unit_id=f"{sid}:{i}", section_id=sid, text=text, unit_kind=kind) for i, (sid, kind, text) in enumerate(placements)]


_SUMMARY = ("executive_summary", "summary_sentence", "Led AI engineering practices with a $25M SOW portfolio across regulated utilities.")


def _repeats(units: list[ResumeUnit]) -> list[str]:
    report = evaluate_resume_overlap(units)
    return [f.observed_value for f in report.findings if f.finding_type == "REPEATED_NUMBER_UNIT"]


def test_a_portfolio_figure_in_the_summary_and_its_own_role_is_an_echo() -> None:
    own = ("acme_narrative", "narrative", "Directed delivery teams owning a $25M SOW portfolio for grid operators.")
    assert _repeats(_units(_SUMMARY, own))
    other_role = ("beta_narrative", "narrative", "Directed delivery teams owning a $25M SOW portfolio for grid operators.")
    assert _repeats(_units(_SUMMARY, other_role))
    skills = ("competencies", "competency_term", "$25M SOW portfolio governance")
    bullet = ("acme_bullets", "bullet", "Rebuilt underwriting pipelines inside the $25M SOW portfolio for insurers.")
    assert _repeats(_units(skills, bullet))


def _final_resume(entries: list[dict[str, Any]]) -> dict[str, Any]:
    summary_plan = {"detail_ownership": {"section_id": "executive_summary", "reserved_details": [], "shared_role_scale": entries}}
    narrative = f"Directed {_TEAM} delivering governed agent platforms for grid operators."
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
                    "resume_display_text": narrative,
                    "claim_ledger": [{"claim_text": narrative, "source_fact_ids": ["f1"]}],
                },
            },
        ]
    }


def test_the_reviewer_is_told_the_team_size_and_that_every_other_repeat_is_an_echo() -> None:
    entries = decide_detail_ownership(_plan())["executive_summary"]["shared_role_scale"]
    final_resume = _final_resume(entries)
    assert summary_shared_role_scale(final_resume) == entries

    from apps_rg.runtime.assembly.full_resume_llm_coherence import build_full_resume_evidence_packet

    packet = build_full_resume_evidence_packet(final_resume)
    assert packet["shared_role_scale"] == [{"label": _TEAM, "section_id": "acme_narrative"}]
    assert any("a role's team size listed in shared_role_scale" in line for line in packet["authority_semantics"])
    assert compact_evidence_packet_for_prompt(packet)["shared_role_scale"] == packet["shared_role_scale"]

    prompt = _build_prompt(full_resume_text="x", target_company="", target_role="", jd_context="", evidence_packet=packet)
    rule = role_scale_echo_rule(packet["shared_role_scale"])
    assert rule in prompt and f"{ROLE_SCALE_ECHO_RULE_ID}:" in rule
    assert f'"{_TEAM}" (Executive Summary and acme_narrative)' in rule
    assert "a charter or program count and a budget, portfolio, or statement-of-work figure included" in rule
    for other in ("in Skills and a bullet", "in two roles", "twice within one role", "in the summary and a different role"):
        assert other in rule
    assert json.dumps(packet["shared_role_scale"], ensure_ascii=False, sort_keys=True, separators=(",", ":")) in prompt

    # The same packet with the narrative restating the summary's SOW portfolio: the overlap check flags it.
    final_resume["sections"][1]["l2_output_snapshot"]["claim_ledger"] = [
        {"claim_text": "Directed delivery teams owning a $25M SOW portfolio for grid operators.", "source_fact_ids": ["f1"]}
    ]
    packet = build_full_resume_evidence_packet(final_resume)
    assert [f for f in packet["overlap_engine_report"]["findings"] if f["finding_type"] == "REPEATED_NUMBER_UNIT"]


def test_without_a_shared_decision_nothing_changes() -> None:
    final_resume = _final_resume([])
    final_resume["sections"][0]["l2_output_snapshot"]["selected_fact_plan"] = {}
    assert summary_shared_role_scale(final_resume) == []
    assert "none" in role_scale_echo_rule([])
    narrative_only = {"assignments": [r for r in _plan()["assignments"] if r["section_id"] != "executive_summary"]}
    decided = decide_detail_ownership(narrative_only)
    assert "shared_role_scale" not in decided["executive_summary"]
    assert "shared_role_scale" not in decided["acme_narrative"]
