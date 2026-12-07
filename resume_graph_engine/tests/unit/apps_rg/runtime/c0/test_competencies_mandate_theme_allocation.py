"""apps-test-model: LAW. Competencies mandate-theme coverage at allocation and term grounding.

Covers three coupled defects behind competencies X3 blocks on mandate-heavy executive JDs:
the solver let earlier sections consume the only skill evidencing a JD theme, theme
evidence was read from the parent root's prose instead of the skill's own wording, and
visible terms were checked only for allowlisted IDs, never against their cited evidence.
"""
from __future__ import annotations

from typing import Any

from apps_rg.runtime.reasoning.competencies_graph_pool import (
    REQUIRED_COMPETENCY_BUNDLE_BY_FAMILY,
    evaluate_competencies_selection_quality,
    required_competency_bundle_by_family,
)
from apps_rg.runtime.sections.competency_capability_registry import (
    competencies_partner_family_required,
)
from apps_rg.runtime.validators.competencies_quality_x2 import (
    required_capability_family_floor,
)
from apps_rg.runtime.c0.allocation.solver import (
    COMPETENCIES_MAX_TERMS_PER_ROOT,
    allocate_candidate_sets,
)
from apps_rg.runtime.c0.c0_perf_sync_helpers import (
    COMPETENCIES_MANDATE_THEME_BOOST,
    compute_candidate_alignment_and_independence,
    competencies_mandate_theme_ids,
)
from apps_rg.runtime.validators.competencies_x2 import (
    check_competency_terms_grounded_in_cited_evidence,
    unsupported_term_tokens,
)

_REQS = {"canonical_jd_requirement_ids": ["model_explainability", "data_protection_security"]}


def _cand(
    slot_id: str,
    section_id: str,
    skill_id: str,
    *,
    root_id: str,
    fact_id: str,
    align: float,
    themes: tuple[str, ...] = (),
) -> dict[str, Any]:
    row: dict[str, Any] = {
        "candidate_id": f"cand:{slot_id}:{skill_id}:{fact_id}",
        "section_id": section_id,
        "claim_unit_id": slot_id,
        "skill_id": skill_id,
        "fact_id": fact_id,
        "metric_outcome_id": "",
        "root_id": root_id,
        "authority_pass": True,
        "proof_strength_raw": 1.0,
        "target_alignment_score": align,
        "claim_entailment_score": 1.0,
        "path_confidence_raw": 1.0,
        "source_independence_score": 1.0,
        "employer_lane": "unify",
        "source_family": "unify",
        "graph_path_ids": [f"root:{root_id}", f"root:{root_id}/skill:{skill_id}", f"root:{root_id}/fact:{fact_id}"],
        "edge_ids": [f"edge:{root_id}:{skill_id}"],
        "citation_refs": [fact_id],
    }
    if section_id == "competencies":
        row["mandate_theme_ids"] = list(themes)
    return row


def _allocate(slots: list[dict[str, Any]], candidates: dict[str, list[dict[str, Any]]]) -> dict[str, str]:
    plan = allocate_candidate_sets(
        candidate_sets=candidates,
        slot_specs=slots,
        graph_digest="g" * 64,
        policy_digest="p" * 64,
        max_fact_reuse=3,
        max_source_family_share=1.0,
    )
    return {row["claim_unit_id"]: row["skill_id"] for row in plan["assignments"]}


def _exec_vs_competencies(theme_tagged: bool) -> dict[str, str]:
    exec_slot = "executive_summary:claim:01"
    slots = [{"slot_id": exec_slot, "section_id": "executive_summary", "metric_required": False}]
    candidates = {
        exec_slot: [
            _cand(exec_slot, "executive_summary", "skill_sole_theme", root_id="reb_a", fact_id="fact_a", align=9.0),
            _cand(exec_slot, "executive_summary", "skill_exec_alt", root_id="reb_a", fact_id="fact_a2", align=8.0),
        ]
    }
    themes = ("model_explainability",) if theme_tagged else ()
    for i in (1, 2):
        sid = f"competencies:skill:{i:02d}"
        slots.append({"slot_id": sid, "section_id": "competencies", "metric_required": False})
        candidates[sid] = [
            _cand(sid, "competencies", "skill_sole_theme", root_id="reb_a", fact_id="fact_a", align=3.0, themes=themes),
            _cand(sid, "competencies", "skill_generic_x", root_id="reb_b", fact_id="fact_b", align=4.0),
            _cand(sid, "competencies", "skill_generic_y", root_id="reb_c", fact_id="fact_c", align=3.5),
        ]
    return _allocate(slots, candidates)


def test_competencies_claims_sole_mandate_theme_skill_before_exec_summary() -> None:
    chosen = _exec_vs_competencies(theme_tagged=True)
    comp_skills = {v for k, v in chosen.items() if k.startswith("competencies:")}
    assert "skill_sole_theme" in comp_skills
    assert chosen["executive_summary:claim:01"] == "skill_exec_alt"


def test_without_theme_evidence_exec_summary_priority_is_unchanged() -> None:
    chosen = _exec_vs_competencies(theme_tagged=False)
    assert chosen["executive_summary:claim:01"] == "skill_sole_theme"
    assert {v for k, v in chosen.items() if k.startswith("competencies:")} == {"skill_generic_x", "skill_generic_y"}


def test_competencies_cap_terms_per_role_episode_root() -> None:
    slots, candidates = [], {}
    for i in range(1, 5):
        sid = f"competencies:skill:{i:02d}"
        slots.append({"slot_id": sid, "section_id": "competencies", "metric_required": False})
        candidates[sid] = [
            _cand(sid, "competencies", f"skill_dominant_{j}", root_id="reb_dominant", fact_id=f"fact_d{j}", align=9.0 - j)
            for j in range(4)
        ] + [
            _cand(sid, "competencies", f"skill_other_{j}", root_id=f"reb_other_{j}", fact_id=f"fact_o{j}", align=2.0)
            for j in range(4)
        ]
    chosen = _allocate(slots, candidates)
    dominant = [v for v in chosen.values() if v.startswith("skill_dominant_")]
    assert len(dominant) == COMPETENCIES_MAX_TERMS_PER_ROOT


def test_competencies_rank_on_alignment_not_unused_fact_spreading() -> None:
    slots, candidates = [], {}
    for i in (1, 2):
        sid = f"competencies:skill:{i:02d}"
        slots.append({"slot_id": sid, "section_id": "competencies", "metric_required": False})
        candidates[sid] = [
            _cand(sid, "competencies", "skill_aligned_1", root_id="reb_a", fact_id="fact_shared", align=8.0),
            _cand(sid, "competencies", "skill_aligned_2", root_id="reb_b", fact_id="fact_shared", align=7.5),
            _cand(sid, "competencies", "skill_offmandate", root_id="reb_c", fact_id="fact_fresh", align=1.0),
        ]
    chosen = _allocate(slots, candidates)
    assert set(chosen.values()) == {"skill_aligned_1", "skill_aligned_2"}


def test_theme_ids_read_only_skill_level_wording() -> None:
    assert competencies_mandate_theme_ids(_REQS, "skill_risk_model_risk | model explainability and data security frameworks") == (
        "data_protection_security",
        "model_explainability",
    )
    assert competencies_mandate_theme_ids(_REQS, "skill_release_pipelines | automated release pipelines") == ()
    # A theme the JD never asked for is not tagged even when the skill evidences it.
    assert competencies_mandate_theme_ids({"canonical_jd_requirement_ids": ["model_explainability"]}, "pii encryption") == ()


def _align(skill: dict[str, Any], root: dict[str, Any]) -> float:
    _, align, _ = compute_candidate_alignment_and_independence(
        root={"root_id": "reb_x", **root},
        skill={"candidate_id": "skill_x", **skill},
        metric=None,
        root_weight=1.0,
        citation_refs=["fact_x"],
        skill_sources=["fact_y"],
        sec_plan={"section_id": "competencies", **_REQS},
    )
    return align


def test_parent_root_prose_no_longer_boosts_a_skill() -> None:
    neutral = _align({"skill_text": "automated release pipelines"}, {})
    via_root = _align({"skill_text": "automated release pipelines"}, {"claim_text": "DevSecOps security and privacy controls"})
    via_skill = _align({"skill_text": "model explainability frameworks"}, {})
    assert via_root == neutral
    assert round(via_skill - neutral, 6) == COMPETENCIES_MANDATE_THEME_BOOST


def test_cited_skill_source_fact_is_preferred_pairing() -> None:
    base = dict(
        root={"root_id": "reb_x"},
        skill={"candidate_id": "skill_x"},
        metric=None,
        root_weight=1.0,
        sec_plan={"section_id": "competencies"},
    )
    _, own, _ = compute_candidate_alignment_and_independence(citation_refs=["fact_own"], skill_sources=["fact_own"], **base)
    _, other, _ = compute_candidate_alignment_and_independence(citation_refs=["fact_other"], skill_sources=["fact_own"], **base)
    assert own > other


def _ledger_meta() -> dict[str, Any]:
    return {
        "graph_candidate_decision_ledger": [
            {
                "candidate_type": "role_episode_root",
                "candidate_id": "reb_live_copilot",
                "authority_pass": True,
                "claim_text": "Built a deterministic route-selection layer with cache fallback for grounded actions.",
            },
            {"candidate_type": "source_fact", "candidate_id": "fact_route", "root_id": "reb_live_copilot", "authority_pass": True},
            {
                "candidate_type": "leaf_skill",
                "candidate_id": "skill_route_selection",
                "authority_pass": True,
                "skill_label": "",
                "skill_text": "Deterministic route selection | cache fallback routing",
            },
            {
                "candidate_type": "leaf_skill",
                "candidate_id": "skill_hitl_review",
                "authority_pass": True,
                "skill_text": "HITL escalation architecture | approval queues",
            },
        ]
    }


def _section(*terms: tuple[str, list[str], list[str]]) -> list[dict[str, Any]]:
    return [
        {
            "category_label": "AI Platform Leadership",
            "terms": [
                {"term": text, "source_skill_ids": skills, "source_fact_ids": facts}
                for text, skills, facts in terms
            ],
        }
    ]


def test_stretched_term_fails_against_its_own_cited_evidence() -> None:
    ok, reason, failures = check_competency_terms_grounded_in_cited_evidence(
        _section(("Governed multi-agent orchestration control planes", ["skill_route_selection"], ["fact_route"])),
        _ledger_meta(),
    )
    assert not ok
    assert failures[0]["term"].startswith("Governed multi-agent")
    assert "orchestration" in failures[0]["unsupported_tokens"]
    assert reason and "orchestration" in reason


def test_term_worded_from_cited_evidence_passes() -> None:
    ok, _, failures = check_competency_terms_grounded_in_cited_evidence(
        _section(
            ("Deterministic route selection with cache fallback", ["skill_route_selection"], ["fact_route"]),
            ("Human-in-the-loop escalation and approval queues", ["skill_hitl_review"], []),
        ),
        _ledger_meta(),
    )
    assert ok, failures


def test_spelled_out_acronym_counts_as_supported() -> None:
    assert unsupported_term_tokens("human-in-the-loop escalation", "hitl escalation architecture") == []


def test_gate_is_inert_without_ledger_text() -> None:
    ok, reason, failures = check_competency_terms_grounded_in_cited_evidence(
        _section(("Anything at all here", ["skill_unknown_zz"], [])),
        {"graph_candidate_decision_ledger": []},
    )
    # Graph skill rows still load; an ID with no wording anywhere is not judged here
    # (``x2_competency_term_supported`` owns ID authority).
    assert ok and failures == [] and reason is None


# --- Role-adaptive capability families -------------------------------------------------------

_IN_HOUSE_PLAN = {
    "target_role_profile": "banking_model_risk_ai",
    "selected_competency_families": ["runtime_governance", "data_governance_security", "engineering_leadership"],
}
_PARTNER_PLAN = {"target_role_profile": "ai_partnerships_gtm"}


def test_partner_family_required_only_for_partner_mandates() -> None:
    assert not competencies_partner_family_required(_IN_HOUSE_PLAN)
    assert competencies_partner_family_required(_PARTNER_PLAN)
    assert competencies_partner_family_required(
        {"target_role_profile": "executive_agentic_transformation", "selected_competency_families": ["partner_applied_ai_architecture"]}
    )
    # No role context keeps the full governed floor (legacy callers unchanged).
    assert competencies_partner_family_required({})
    assert competencies_partner_family_required(None)


def test_in_house_required_bundles_drop_partner_architecture() -> None:
    in_house = required_competency_bundle_by_family(_IN_HOUSE_PLAN)
    assert "ccb_partner_applied_ai_architecture" not in in_house.values()
    assert len(in_house) == len(REQUIRED_COMPETENCY_BUNDLE_BY_FAMILY) - 1
    assert required_competency_bundle_by_family(_PARTNER_PLAN) == dict(REQUIRED_COMPETENCY_BUNDLE_BY_FAMILY)


def _selection_rows(bundle_ids: list[str]) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    cats = [
        {"category_label": f"cat {i}", "competency_bundle_id": bid, "terms": []}
        for i, bid in enumerate(bundle_ids)
    ]
    sels = [{"category_label": f"cat {i}", "score": 0.95, "passes": True} for i in range(len(bundle_ids))]
    return sels, {"competencies": cats}


def test_selection_gate_accepts_seven_categories_for_in_house_role() -> None:
    in_house = required_competency_bundle_by_family(_IN_HOUSE_PLAN)
    sels, merged = _selection_rows(list(in_house.values()))
    role_gate = evaluate_competencies_selection_quality(
        selections=sels, merged_parsed=merged, min_score=0.5, required_bundle_by_family=in_house
    )
    assert role_gate.missing_capability_families == ()
    legacy_gate = evaluate_competencies_selection_quality(selections=sels, merged_parsed=merged, min_score=0.5)
    assert legacy_gate.missing_capability_families == ("partner_architecture",)


def test_x2_family_floor_is_role_adaptive() -> None:
    assert required_capability_family_floor({"selected_graph_evidence_plan": _PARTNER_PLAN}) == 8
    assert required_capability_family_floor({"selected_graph_evidence_plan": _IN_HOUSE_PLAN}) == 7
