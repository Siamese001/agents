"""Regression: executive_summary anchors follow mandate alignment on single-track-dominant mandates.

Observed defect (full_resume_6ddf0476b173, agentic-AI Chief AI Officer JD): the route weighted
``track_genai_agentic`` ~0.59 and the selected graph skills were all agentic, yet the whole-resume
allocator anchored executive_summary claim:03 on an off-mandate IBM NLP/ML root because the solver
ranked any quantified-metric candidate ahead of the far better aligned, metric-free
``reb_unify_agentic_platform_architecture`` root. Both X1D judges then failed the section for
omitting production agentic / multi-agent work.

Fix: executive_summary claim slots that do not require a metric are flagged
``mandate_alignment_first`` when one career track carries a majority of the mandate weight, and the
solver lets the quantified-metric preference reorder only candidates within
``EXEC_SUMMARY_MANDATE_ALIGNMENT_FLOOR`` of the slot's best feasible alignment. Multi-track
mandates keep the metric-first order unchanged (INV-MULTI-JD-NO-WHIPLASH).
"""

from __future__ import annotations

from pathlib import Path

from apps_rg.runtime.c0.allocation.jd_requirement_coverage import credential_ids_named_by_row
from apps_rg.runtime.c0.allocation.slot_candidates import (
    _executive_summary_slot_specs,
    _mandate_is_single_track_dominant,
)
from apps_rg.runtime.c0.resume_graph_allocation import (
    allocate_candidate_sets,
    build_whole_resume_graph_allocation,
    validate_resume_graph_allocation_plan,
)

RGE_ROOT = Path(__file__).resolve().parents[5]

AGENTIC_CAIO_ROLE = "Chief AI Officer"
AGENTIC_CAIO_JD = (
    "Chief AI Officer for an early-stage software company whose product is a virtual office of AI "
    "agents that run business processes alongside human experts.\n"
    "- Own the AI strategy and agent architecture of the product.\n"
    "- Build and improve agents: orchestration, tools and connectors, evaluation, quality.\n"
    "- Shape security, privacy and compliance of the AI systems.\n"
    "- You have taken LLM-based products or agents into production and make architecture decisions.\n"
    "- Nice to have: Anthropic or OpenAI APIs, multi-agent systems."
)

MULTI_TRACK_BANK_ROLE = "Chief AI Officer"
MULTI_TRACK_BANK_JD = (
    "Global bank Chief AI Officer owning SR 11-7 model risk management, BCBS 239 risk data "
    "aggregation, enterprise AI governance, derivatives stress testing, and multi-agent control planes."
)


def _exec_rows(plan: dict) -> dict[str, dict]:
    return {
        str(row["claim_unit_id"]): row
        for row in plan["assignments"]
        if row["section_id"] == "executive_summary"
    }


def _exec_candidate(skill_id: str, root_id: str, *, align: float, metric_text: str = "") -> dict:
    metric_id = f"metric_{skill_id}" if metric_text else ""
    fact_id = f"fact_{skill_id}"
    return {
        "candidate_id": f"cand:executive_summary:claim:03:{skill_id}",
        "section_id": "executive_summary",
        "claim_unit_id": "executive_summary:claim:03",
        "skill_id": skill_id,
        "fact_id": fact_id,
        "root_id": root_id,
        "metric_outcome_id": metric_id,
        "metric_text": metric_text,
        "metric_value": "20" if metric_text else "",
        "metric_unit": "PERCENT" if metric_text else "",
        "authority_pass": True,
        "proof_strength_raw": 1.0,
        "path_confidence_raw": 1.0,
        "source_independence_score": 1.0,
        "target_alignment_score": align,
        "employer_lane": "unify",
        "source_family": "unify",
        "graph_path_ids": [f"root:{root_id}", f"root:{root_id}/skill:{skill_id}"],
        "edge_ids": [f"edge:{root_id}:{skill_id}"],
        "citation_refs": [fact_id],
    }


def _allocate_claim03(*, mandate_alignment_first: bool) -> str:
    slot = {
        "slot_id": "executive_summary:claim:03",
        "section_id": "executive_summary",
        "metric_required": False,
        "employer_lane": "",
        "allowed_employer_lanes": ("unify", "ibm"),
    }
    if mandate_alignment_first:
        slot["mandate_alignment_first"] = True
    candidates = {
        "executive_summary:claim:03": [
            _exec_candidate("skill_on_mandate_orchestration", "reb_on_mandate_root", align=8.7),
            _exec_candidate(
                "skill_off_mandate_quantified",
                "reb_off_mandate_root",
                align=5.0,
                metric_text="20% reduction in false positives",
            ),
        ]
    }
    plan = allocate_candidate_sets(
        candidate_sets=candidates,
        slot_specs=[slot],
        graph_digest="g" * 64,
        policy_digest="p" * 64,
    )
    (row,) = plan["assignments"]
    return str(row["root_id"])


def test_solver_mandate_alignment_first_slot_keeps_on_mandate_root_over_quantified_off_mandate_root() -> None:
    assert _allocate_claim03(mandate_alignment_first=True) == "reb_on_mandate_root"
    # Unflagged (multi-track) slots keep the historical quantified-metric-first order.
    assert _allocate_claim03(mandate_alignment_first=False) == "reb_off_mandate_root"


def test_single_track_dominance_is_derived_from_route_track_weights_only() -> None:
    agentic = {"track_actuarial_risk_derivatives": 0.0926, "track_data_tech_cloud_ml": 0.3148, "track_genai_agentic": 0.5926}
    multi = {"track_actuarial_risk_derivatives": 0.381, "track_data_tech_cloud_ml": 0.2381, "track_genai_agentic": 0.381}
    assert _mandate_is_single_track_dominant({"track_weights": agentic}) is True
    assert _mandate_is_single_track_dominant({"track_weights": multi}) is False
    assert _mandate_is_single_track_dominant({"track_weights": {}}) is False
    assert _mandate_is_single_track_dominant({}) is False


def test_agentic_caio_jd_anchors_executive_summary_on_agentic_platform_root() -> None:
    bundle = build_whole_resume_graph_allocation(
        repo_root=RGE_ROOT,
        target_role=AGENTIC_CAIO_ROLE,
        jd_text=AGENTIC_CAIO_JD,
    )
    plan = bundle["allocation_plan"]
    assert validate_resume_graph_allocation_plan(plan) == []
    route = plan["mandate_route"]
    weights = route["track_weights"]
    assert max(weights, key=weights.get) == "track_genai_agentic"
    assert _mandate_is_single_track_dominant(route) is True

    exec_specs = {
        spec["slot_id"]: spec
        for spec in _executive_summary_slot_specs(bundle["section_plans"]["executive_summary"], mandate_route=route)
    }
    for slot_id, spec in exec_specs.items():
        assert bool(spec.get("mandate_alignment_first")) is (
            not spec["metric_required"] and slot_id != "executive_summary:claim:04"
        ), slot_id

    rows = _exec_rows(plan)
    assert rows["executive_summary:claim:03"]["root_id"] == "reb_unify_agentic_platform_architecture"
    assert rows["executive_summary:claim:03"]["root_id"] != "reb_ibm_nlp_ml_decision_support"
    # Claim 4 is JD-driven, not a Track-1 preset: it is filled only from an employer lane and role
    # episode that claims 1 to 3 leave unused, or dropped with its reason recorded. This mandate
    # names no actuarial credential, so claim 4 is never a credential claim here.
    (decision,) = plan["optional_slot_decisions"]
    assert decision["reason"] != "covers_uncovered_credential"
    required = [rows[f"executive_summary:claim:{i:02d}"] for i in range(1, 4)]
    if decision["decision"] == "filled":
        gap = rows["executive_summary:claim:04"]
        assert gap["employer_lane"] not in {row["employer_lane"] for row in required}
        assert gap["root_id"] not in {row["root_id"] for row in required}
    else:
        assert "executive_summary:claim:04" not in rows


def test_multi_track_jd_executive_summary_anchors_are_unchanged() -> None:
    bundle = build_whole_resume_graph_allocation(
        repo_root=RGE_ROOT,
        target_role=MULTI_TRACK_BANK_ROLE,
        jd_text=MULTI_TRACK_BANK_JD,
    )
    plan = bundle["allocation_plan"]
    assert validate_resume_graph_allocation_plan(plan) == []
    assert _mandate_is_single_track_dominant(plan["mandate_route"]) is False
    exec_specs = _executive_summary_slot_specs(
        bundle["section_plans"]["executive_summary"], mandate_route=plan["mandate_route"]
    )
    assert not any(spec.get("mandate_alignment_first") for spec in exec_specs)
    # Pinned anchors of the required claims for the multi-track bank mandate. Claim 2 is the Unify team since the
    # operator decision of 12/22/2026. The IBM claim moved off reb_ibm_nlp_ml_decision_support when its 20% result
    # was held: no fact places that result at IBM.
    rows = _exec_rows(plan)
    assert {slot: row["root_id"] for slot, row in rows.items() if slot != "executive_summary:claim:04"} == {
        "executive_summary:claim:01": "reb_unify_regulated_enterprise_ai_governance",
        "executive_summary:claim:02": "reb_unify_platform_commercialization_leadership",
        "executive_summary:claim:03": "reb_ibm_cognitive_business_decision_support",
    }
    # Derivatives stress testing elevates the actuarial credential, so claim 4 is a claim whose own
    # evidence names it (the X2 credential gate then needs the summary to surface it).
    (decision,) = plan["optional_slot_decisions"]
    assert decision["reason"] == "covers_uncovered_credential"
    assert credential_ids_named_by_row(rows["executive_summary:claim:04"], ["cert_fsa_001"]) == ["cert_fsa_001"]
