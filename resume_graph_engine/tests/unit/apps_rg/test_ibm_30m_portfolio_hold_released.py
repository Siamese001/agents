"""The operator released the IBM $30M portfolio figure on 12/16/2026; the $15M hold stays.

The user-confirmed claim "Led architecture and commercial ownership of a $30M cloud and AI
transformation portfolio" sits on skill_p2_tech_ibm_cloud_portfolio_anchor. The runtime reads
that skill's ``skill_rows`` entry (graph_role_episode_selector, c03_graph_expansion and the
skills-graph materializer all key on ``skill_rows[].allowed_sections``), which admits
executive_summary, ibm_narrative and ibm_bullets. Each test checks both sides: the released
$30M portfolio claim passes the hold, and a $15M figure is still caught by the same check.
"""
from __future__ import annotations

import pytest

from apps_rg.fact_inventory.augmented_skills_graph import load_augmented_skills_graph
from apps_rg.runtime.contracts.metric_lexical_primitives import scan_held_figures
from apps_rg.runtime.sections.ibm_role_episode_evidence import scan_forbidden_metrics_in_text

PORTFOLIO_SKILL_ID = "skill_p2_tech_ibm_cloud_portfolio_anchor"
PORTFOLIO_CLAIM = "Led architecture and commercial ownership of a $30M cloud and AI transformation portfolio"
HELD_CLAIM = "Structured multi-year hyperscaler alliances generating $15M in incremental revenue"
PORTFOLIO_NARRATIVE = (
    "At IBM, led architecture and commercial ownership of a $30M cloud and AI transformation "
    "portfolio for Fortune 500 financial institutions."
)
HELD_NARRATIVE = (
    "At IBM, structured hyperscaler alliances generating $15M in incremental revenue for "
    "Fortune 500 financial institutions."
)


def _portfolio_skill_row_sections() -> list[str]:
    graph = load_augmented_skills_graph()
    row = next(r for r in graph["skill_rows"] if r.get("skill_id") == PORTFOLIO_SKILL_ID)
    assert PORTFOLIO_CLAIM in row["source_snippets"]
    return sorted(str(s) for s in row["allowed_sections"])


def test_the_shared_hold_releases_the_confirmed_portfolio_claim_and_keeps_15m() -> None:
    # The sections the runtime authority admits are exactly the sections the IBM hold guards.
    assert _portfolio_skill_row_sections() == ["executive_summary", "ibm_bullets", "ibm_narrative"]
    assert scan_held_figures(PORTFOLIO_CLAIM, section_id="executive_summary") == []
    assert scan_forbidden_metrics_in_text(PORTFOLIO_CLAIM) == []
    assert scan_held_figures(HELD_CLAIM, section_id="executive_summary") == ["$15M"]
    assert scan_forbidden_metrics_in_text(HELD_CLAIM)


@pytest.mark.parametrize("figure", ["25%", "30%", "35%", "40%"])
def test_the_overloaded_percentages_and_15m_stay_held_while_30m_is_released(figure: str) -> None:
    held = f"Cut platform costs by {figure} across the portfolio."
    assert scan_held_figures(held, section_id="executive_summary") == [figure]
    assert figure in scan_forbidden_metrics_in_text(held)
    assert scan_held_figures("Grew revenue by $15M.", section_id="executive_summary") == ["$15M"]
    assert scan_held_figures("Owned a $30M cloud and AI transformation portfolio.", section_id="executive_summary") == []
    # No $30M spelling is held: the hold gate holds figures, and the operator released $30M (audit ADV3-8).
    assert scan_forbidden_metrics_in_text("Grew $30M Cloud Pak partner revenue.") == []


def _proof_meta(section_id: str) -> dict:
    from apps_rg.runtime.sections.ibm_role_episode_evidence import (
        attach_role_episode_bundles_to_proof_pool_metadata,
    )

    base = {
        "proof_pool_type": "augmented_skills_graph",
        "graph_skills_proof_pool": True,
        "selection_method": "augmented_skills_graph_ibm_bullets_phase2_track_ranked",
    }
    return attach_role_episode_bundles_to_proof_pool_metadata(base, section_id=section_id)


def _narrative_hold_gate(narrative: str):
    from apps_rg.runtime.validators.ibm_narrative_x2 import run_ibm_narrative_x2_gates

    meta = _proof_meta("ibm_narrative")
    ledger = [{"claim_text": narrative, "source_fact_ids": ["bul_ibm_001"]}]
    gates = run_ibm_narrative_x2_gates(
        narrative_sentence=narrative,
        companion_bullet_texts="",
        parsed_output={
            "change_log": [{"role_episode_bundle_id": meta["role_episode_bundle_ids"][0]}],
            "role_episode_bundle_ids": meta["role_episode_bundle_ids"],
            "claim_ledger": ledger,
        },
        claim_ledger=ledger,
        jd_text="",
        runtime_generation_status="REAL_LLM",
        proof_pool_metadata=meta,
        allowed_fact_ids=["bul_ibm_001"],
    )
    return next(g for g in gates if g.gate_id == "x2_ibm_narrative_hold_metric_forbidden")


def test_ibm_narrative_x2_passes_the_30m_portfolio_and_fails_15m() -> None:
    released = _narrative_hold_gate(PORTFOLIO_NARRATIVE)
    assert released.pass_ is True, released.failure_reason
    held = _narrative_hold_gate(HELD_NARRATIVE)
    assert held.pass_ is False
    assert "$15M" in (held.failure_reason or "") or "$15m" in (held.failure_reason or "")


def _bullets_output(first_bullet_text: str) -> dict:
    from apps_rg.runtime.sections.ibm_role_episode_evidence import IBM_BULLET_SLOT_BUNDLE_MAP

    bullets, change_log = [], []
    for bid in ("bul_ibm_001", "bul_ibm_002", "bul_ibm_003", "bul_ibm_004", "bul_ibm_005"):
        text = first_bullet_text if bid == "bul_ibm_001" else (
            f"Led enterprise cloud modernization delivering measurable outcomes for {bid}."
        )
        bullets.append({"bullet_id": bid, "bullet_text": text, "has_metric": False, "metric_raw": "", "source_fact_ids": [bid]})
        change_log.append(
            {
                "bullet_id": bid,
                "role_episode_bundle_id": IBM_BULLET_SLOT_BUNDLE_MAP[bid],
                "graph_skill_node_ids": [PORTFOLIO_SKILL_ID],
                "fact_ids_used": [bid],
                "metric_outcome_ids": [],
            }
        )
    return {
        "bullets": bullets,
        "change_log": change_log,
        "claim_ledger": [{"claim_text": b["bullet_text"], "source_fact_ids": b["source_fact_ids"]} for b in bullets],
        "jd_alignment": {"targeting_only": True},
        "gap_notes": [],
        "self_check": {"bullets_composed_from_role_episode_bundles": True},
        "selected_fact_plan": {"facts": [], "selection_method": "ibm_track_ranked"},
    }


def _bullets_hold_gate(first_bullet_text: str):
    from apps_rg.runtime.validators.ibm_bullets_x2 import run_ibm_bullets_x2_gates

    po = _bullets_output(first_bullet_text)
    gates = run_ibm_bullets_x2_gates(
        bullets=po["bullets"],
        parsed_output=po,
        claim_ledger=po["claim_ledger"],
        allowed_fact_ids={f"bul_ibm_{i:03d}" for i in range(1, 6)},
        jd_text="",
        runtime_generation_status="REAL_LLM",
        proof_pool_metadata=_proof_meta("ibm_bullets"),
    )
    return next(g for g in gates if g.gate_id == "x2_ibm_hold_metric_forbidden_in_output")


def test_ibm_bullets_x2_passes_the_30m_portfolio_and_fails_15m() -> None:
    released = _bullets_hold_gate(f"{PORTFOLIO_CLAIM} for Fortune 500 financial institutions.")
    assert released.pass_ is True, released.failure_reason
    held = _bullets_hold_gate(f"{HELD_CLAIM} through co-sell motions.")
    assert held.pass_ is False


def test_the_hold_strip_keeps_the_30m_portfolio_and_still_strips_15m() -> None:
    from apps_rg.runtime.sections.ibm_bullets.metric_repairs import demote_hold_metrics

    portfolio_text = f"{PORTFOLIO_CLAIM} for Fortune 500 financial institutions."
    parsed = {
        "bullets": [
            {"bullet_id": "bul_ibm_001", "bullet_text": portfolio_text, "metric_raw": "", "has_metric": False},
            {"bullet_id": "bul_ibm_002", "bullet_text": f"{HELD_CLAIM}.", "metric_raw": "$15M", "has_metric": True},
        ]
    }
    demote_hold_metrics(parsed)
    released, held = parsed["bullets"]
    assert released["bullet_text"] == portfolio_text
    assert "$15M" not in held["bullet_text"]
    assert held["metric_raw"] == ""


def test_live_synthesis_keeps_the_30m_portfolio_in_summary_and_ibm_sections_and_drops_15m() -> None:
    from apps_rg.runtime.final_resume_outputs import _synthesize_live_graph_section_snapshots

    rows = []
    for section_id, unit in (
        ("executive_summary", "executive_summary:claim:01"),
        ("ibm_bullets", "ibm_bullets:bul_ibm_001"),
        ("ibm_narrative", "ibm_narrative:claim:01"),
    ):
        rows.append({"section_id": section_id, "claim_unit_id": unit, "root_claim_text": PORTFOLIO_CLAIM, "metric_text": ""})
    rows.append(
        {
            "section_id": "executive_summary",
            "claim_unit_id": "executive_summary:claim:02",
            "root_claim_text": "Structured multi-year hyperscaler alliances",
            "metric_text": "$15M incremental revenue",
        }
    )
    rows.append(
        {
            "section_id": "ibm_bullets",
            "claim_unit_id": "ibm_bullets:bul_ibm_002",
            "root_claim_text": "Structured multi-year hyperscaler alliances",
            "metric_text": "$15M incremental revenue",
        }
    )
    snaps = _synthesize_live_graph_section_snapshots(
        alloc_plan={"assignments": rows},
        comp_plan={},
        base={},
        target_company="Example Bank",
        target_role="Chief Technology Officer",
    )
    exec_text = snaps["executive_summary"]["resume_display_text"]
    assert "$30M cloud and AI transformation portfolio" in exec_text
    assert "$15M" not in exec_text
    ibm_texts = {b["bullet_id"]: b["bullet_text"] for b in snaps["ibm_bullets"]["bullets"]}
    assert "$30M cloud and AI transformation portfolio" in ibm_texts["bul_ibm_001"]
    assert "$15M" not in ibm_texts["bul_ibm_002"]
    assert "$30M cloud and AI transformation portfolio" in snaps["ibm_narrative"]["narrative_sentence"]


def test_the_ibm_prompt_and_both_x2_gates_name_the_same_held_figures() -> None:
    from apps_rg.runtime.contracts.metric_lexical_primitives import ibm_held_metric_figures_label
    from apps_rg.runtime.sections.ibm_role_episode_evidence import format_ibm_role_episode_evidence_pack

    label = ibm_held_metric_figures_label()
    assert label == "25/30/35/40/50%, $15M"
    pack = format_ibm_role_episode_evidence_pack({}, section_id="ibm_narrative")
    hold_lines = [line for line in pack.splitlines() if "HOLD and DO_NOT_PROMOTE" in line]
    assert hold_lines == [f"- HOLD and DO_NOT_PROMOTE metrics are forbidden in output ({label})."]
    assert "$30M" not in hold_lines[0]
    assert label in str(_bullets_hold_gate("Led enterprise cloud modernization.").threshold)
    assert label in str(_narrative_hold_gate(PORTFOLIO_NARRATIVE).threshold)
