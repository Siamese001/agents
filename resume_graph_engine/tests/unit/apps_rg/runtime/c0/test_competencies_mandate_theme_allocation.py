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
from apps_rg.runtime.c0.allocation.contracts_and_validation import (
    _validate_assignment_uniqueness,
)
from apps_rg.runtime.reasoning.competencies_graph_pool import (
    assemble_allocated_only_competencies,
)
from apps_rg.runtime.sections.competency_term_slots import (
    COMPETENCY_TERMS_PER_CATEGORY,
    competencies_term_slot_specs,
    competency_bundle_eligible,
)
from apps_rg.runtime.validators.competencies_x2 import (
    check_competencies_all_terms_allocated,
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


def test_competencies_covers_mandate_theme_even_when_exec_summary_uses_the_skill() -> None:
    # Competencies is a section-scoped uniqueness namespace: it may name a skill the executive
    # summary also proves, so neither section has to give up the sole theme-evidencing skill.
    chosen = _exec_vs_competencies(theme_tagged=True)
    comp_skills = {v for k, v in chosen.items() if k.startswith("competencies:")}
    assert "skill_sole_theme" in comp_skills
    assert chosen["executive_summary:claim:01"] == "skill_sole_theme"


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


# --- Allocated-only competencies (every visible term is a bundle-bound allocated unit) ---------



def test_term_slots_are_three_per_role_adaptive_bundle() -> None:
    in_house = competencies_term_slot_specs(_IN_HOUSE_PLAN)
    partner = competencies_term_slot_specs(_PARTNER_PLAN)
    assert len(in_house) == 7 * COMPETENCY_TERMS_PER_CATEGORY
    assert len(partner) == 8 * COMPETENCY_TERMS_PER_CATEGORY
    assert all(s["competency_bundle_id"] for s in in_house)
    assert not any(s["competency_bundle_id"] == "ccb_partner_applied_ai_architecture" for s in in_house)
    assert [s["slot_id"] for s in in_house[:2]] == ["competencies:skill:01", "competencies:skill:02"]


def test_domain_table_eligibility_routes_skills_to_their_category() -> None:
    # Model risk (domain_enterprise_risk) belongs in governance only.
    assert competency_bundle_eligible("ccb_runtime_governance", root_id="reb_x", skill_id="skill_risk_model_risk")
    assert not competency_bundle_eligible("ccb_engineering_leadership", root_id="reb_x", skill_id="skill_risk_model_risk")
    # Revenue-ops / partner-domain skills fit only the partner bundle.
    assert not competency_bundle_eligible("ccb_runtime_governance", root_id="reb_x", skill_id="skill_saas_arr_ltv_cac_metrics")
    assert competency_bundle_eligible(
        "ccb_partner_applied_ai_architecture", root_id="reb_unify_partner_channel_cosell", skill_id="skill_partner_co_selling"
    )
    # Partner guard: InsurTech roots never fill the partner bundle.
    assert not competency_bundle_eligible(
        "ccb_partner_applied_ai_architecture", root_id="reb_insurtech_aws_migration_execution", skill_id="skill_partner_co_selling"
    )


def _bound(slot_id: str, bundle: str) -> dict[str, Any]:
    return {"slot_id": slot_id, "section_id": "competencies", "metric_required": False, "competency_bundle_id": bundle}


def test_root_cap_is_per_category_for_bundle_bound_slots() -> None:
    slots, candidates = [], {}
    for i, bundle in enumerate(["ccb_a", "ccb_a", "ccb_a", "ccb_b", "ccb_b"], start=1):
        sid = f"competencies:skill:{i:02d}"
        slots.append(_bound(sid, bundle))
        rows = [
            {**_cand(sid, "competencies", f"skill_{bundle}_{j}", root_id="reb_shared", fact_id=f"fact_{bundle}_{j}", align=9.0 - j),
             "competency_bundle_id": bundle}
            for j in range(3)
        ] + [
            {**_cand(sid, "competencies", f"skill_{bundle}_alt", root_id=f"reb_alt_{bundle}", fact_id=f"fact_{bundle}_alt", align=1.0),
             "competency_bundle_id": bundle}
        ]
        candidates[sid] = rows
    chosen = _allocate(slots, candidates)
    from_shared = {k: v for k, v in chosen.items() if not v.endswith("_alt")}
    # Two per category from the shared root (4 total), the third ccb_a slot takes its alternative.
    assert len(from_shared) == 2 * COMPETENCIES_MAX_TERMS_PER_ROOT


def test_uniqueness_receipt_scopes_competencies_separately() -> None:
    rows = [
        {"section_id": "executive_summary", "skill_id": "skill_x", "counts_toward_global_uniqueness": True},
        {"section_id": "competencies", "skill_id": "skill_x", "counts_toward_global_uniqueness": True},
    ]
    assert _validate_assignment_uniqueness(rows)["pass"] is True
    rows.append({"section_id": "competencies", "skill_id": "skill_x", "counts_toward_global_uniqueness": True})
    assert _validate_assignment_uniqueness(rows)["repeated_skill_ids"] == ["skill_x"]


_UNITS = [
    {"section_id": "competencies", "claim_unit_id": "competencies:skill:01", "competency_bundle_id": "ccb_runtime_governance",
     "skill_id": "skill_risk_model_risk", "fact_id": "fact_governance_005"},
    {"section_id": "competencies", "claim_unit_id": "competencies:skill:02", "competency_bundle_id": "ccb_runtime_governance",
     "skill_id": "skill_hitl_escalation_architecture", "fact_id": "fact_governance_002"},
]


def _meta() -> dict[str, Any]:
    return {"selected_graph_evidence_plan": {"allocation_assignments": _UNITS}}


def test_all_terms_allocated_gate_rejects_filler_and_misplacement() -> None:
    good = [{"competency_bundle_id": "ccb_runtime_governance", "terms": [
        {"term": "Model explainability and data security", "allocation_claim_unit_id": "competencies:skill:01"},
        {"term": "Human-in-the-loop escalation architecture", "allocation_claim_unit_id": "competencies:skill:02"},
    ]}]
    assert check_competencies_all_terms_allocated(good, _meta())[0]
    filler = [{**good[0], "terms": [*good[0]["terms"], {"term": "Enterprise AI value realization"}]}]
    ok, _, observed = check_competencies_all_terms_allocated(filler, _meta())
    assert not ok and observed["unallocated_terms"] == ["Enterprise AI value realization"]
    moved = [{**good[0], "competency_bundle_id": "ccb_llmops_reliability"}]
    assert check_competencies_all_terms_allocated(moved, _meta())[2]["misplaced_units"]
    missing = [{**good[0], "terms": good[0]["terms"][:1]}]
    assert check_competencies_all_terms_allocated(missing, _meta())[2]["missing_units"] == ["competencies:skill:02"]
    # Legacy (unbound) allocations leave the gate inert.
    assert check_competencies_all_terms_allocated(filler, {"selected_graph_evidence_plan": {"allocation_assignments": []}})[0]


def test_assembler_keeps_only_allocated_units_in_their_category() -> None:
    merged = {"competencies": [
        {"competency_bundle_id": "ccb_llmops_reliability", "category_label": "LLMOps", "terms": [
            {"term": "Model explainability and data security", "allocation_claim_unit_id": "competencies:skill:01"},
            {"term": "Filler phrase from anchors"},
        ]},
    ]}

    class _Path:
        parsed = {"competencies": [{"competency_bundle_id": "ccb_runtime_governance", "category_label": "Governance", "terms": [
            {"term": "Human-in-the-loop escalation design", "allocation_claim_unit_id": "competencies:skill:02"},
        ]}]}

    out = assemble_allocated_only_competencies([_Path()], merged, _UNITS)
    cats = out["competencies"]
    assert [c["competency_bundle_id"] for c in cats] == ["ccb_runtime_governance"]
    assert [t["allocation_claim_unit_id"] for t in cats[0]["terms"]] == ["competencies:skill:01", "competencies:skill:02"]
    assert cats[0]["terms"][0]["source_fact_ids"] == ["fact_governance_005"]
    assert out["allocated_only_assembly"]["unphrased_unit_ids"] == []


def test_allocated_only_headers_follow_the_categorys_own_units() -> None:
    from apps_rg.runtime.judges.competencies_x1d import _sanitize_categories_for_judge_packet
    from apps_rg.runtime.reasoning.competencies_graph_pool import (
        _ACTUARIAL_QUANT_DISPLAY_LABEL,
        _DISTRIBUTED_CLOUD_DEVSECOPS_DISPLAY_LABEL,
    )

    def unit(n: int, text: str, fact: str) -> dict[str, Any]:
        return {"term": text, "text": text, "allocation_claim_unit_id": f"competencies:skill:{n:02d}",
                "source_fact_id": fact, "source_fact_ids": [fact]}

    cats = [
        {"competency_bundle_id": "ccb_platform_productization", "category_label": "Platform Productization",
         "resume_display_label": _ACTUARIAL_QUANT_DISPLAY_LABEL, "terms": [
             unit(1, "Enterprise productization of agentic workflows", "fact_engineering_platform_006"),
             unit(2, "Scalable delivery operating model design", "fact_slalom_006"),
             unit(3, "Specialized actuarial software rollout", "fact_quant_act_003"),
         ]},
        {"competency_bundle_id": "ccb_distributed_systems_engineering", "category_label": "Cloud",
         "terms": [
             unit(4, "DevSecOps release resilience and security scanning", "fact_data_analytics_002"),
             unit(5, "Cloud-native AWS platform modernization", "fact_data_analytics_003"),
             unit(6, "Regulated financial-services IT modernization", "fact_governance_003"),
         ]},
    ]
    out = _sanitize_categories_for_judge_packet(
        cats, allowed_fact_packet={"allowed_fact_ids": ["fact_quant_hpc_003", "exp_early_career_001"]},
        target_role_profile="banking_model_risk_ai",
    )
    by_bundle = {c["competency_bundle_id"]: c for c in out}
    # One actuarial unit of three is not an actuarial category.
    assert by_bundle["ccb_platform_productization"]["resume_display_label"] != _ACTUARIAL_QUANT_DISPLAY_LABEL
    # HPC facts allowed elsewhere do not earn an HPC header for a category without HPC units.
    assert by_bundle["ccb_distributed_systems_engineering"]["resume_display_label"] == _DISTRIBUTED_CLOUD_DEVSECOPS_DISPLAY_LABEL


def test_actuarial_domains_need_an_actuarial_relevant_mandate_signal() -> None:
    from apps_rg.runtime.sections.competency_term_slots import mandate_signal_families

    lending = mandate_signal_families({"detected_domain_signals": ["banking_mrm:8"]})
    insurer = mandate_signal_families({"detected_domain_signals": ["insurance:2"]})
    kw = dict(root_id="reb_early_career_actuarial_pricing_reserving", skill_id="skill_actuarial_actuarial_software")
    assert not competency_bundle_eligible("ccb_platform_productization", mandate_signals=lending, **kw)
    assert competency_bundle_eligible("ccb_platform_productization", mandate_signals=insurer, **kw)
    # Unknown route (legacy callers) keeps prior behavior.
    assert competency_bundle_eligible("ccb_platform_productization", mandate_signals=None, **kw)
    assert mandate_signal_families({}) is None
    # Credit risk is not an actuarial-domain skill and stays eligible for a lender.
    assert competency_bundle_eligible(
        "ccb_runtime_governance", root_id="reb_x", skill_id="skill_risk_model_risk", mandate_signals=lending
    )


def test_competencies_do_not_inherit_archetype_root_boosts() -> None:
    boosted_root = {"root_id": "reb_ey_capital_optimization_solvency", "target_alignment_score": 1.0}
    plain_root = {"root_id": "reb_unboosted", "target_alignment_score": 1.0}
    plan = {"target_role_profile": "banking_model_risk_ai"}

    def align(section: str, root: dict[str, Any]) -> float:
        _, a, _ = compute_candidate_alignment_and_independence(
            root=root, skill={"candidate_id": "skill_x", "target_alignment_score": 1.0}, metric=None,
            root_weight=1.0, citation_refs=["fact_x"], skill_sources=["fact_y"],
            sec_plan={**plan, "section_id": section},
        )
        return a

    assert align("competencies", boosted_root) == align("competencies", plain_root)
    assert align("executive_summary", boosted_root) > align("executive_summary", plain_root)


def test_generic_security_wording_is_not_data_protection_evidence() -> None:
    """Fraud-analytics "operational security" and DevSecOps "pipeline security" are not the JD's data-protection theme."""
    assert competencies_mandate_theme_ids(_REQS, "skill_watson_studio_fraud_aml | fraud and AML analytics operational security") == ()
    assert competencies_mandate_theme_ids(_REQS, "skill_ibm_devsecops_pipeline_security | DevSecOps Pipeline Security") == ()
    assert competencies_mandate_theme_ids(_REQS, "pre-egress privacy sanitization") == ("data_protection_security",)
    assert competencies_mandate_theme_ids(_REQS, "information security controls") == ("data_protection_security",)


def test_banking_platform_skills_need_a_financial_services_mandate_signal() -> None:
    from apps_rg.runtime.sections.competency_term_slots import mandate_signal_families

    agentic = mandate_signal_families({"detected_domain_signals": ["agentic_platform:4", "partnerships_gtm:1"]})
    lender = mandate_signal_families({"detected_domain_signals": ["banking_mrm:6"]})
    kw = dict(root_id="reb_ibm_nlp_ml_decision_support", skill_id="skill_watson_studio_fraud_aml")
    assert not competency_bundle_eligible("ccb_retrieval_context_engineering", mandate_signals=agentic, **kw)
    assert competency_bundle_eligible("ccb_retrieval_context_engineering", mandate_signals=lender, **kw)


def test_competencies_rank_inside_a_category_by_the_mandate_track_weights() -> None:
    from apps_rg.runtime.c0.c0_perf_sync_helpers import (
        COMPETENCIES_TRACK_FACTOR_FLOOR,
        competencies_track_factor,
    )

    plan = {
        "section_id": "competencies",
        "mandate_route": {
            "track_weights": {
                "track_genai_agentic": 0.6,
                "track_data_tech_cloud_ml": 0.3,
                "track_actuarial_risk_derivatives": 0.0,
            }
        },
    }
    assert competencies_track_factor(plan, "skill_agentic_control_plane_design") == 1.0  # TRACK_GENAI_AGENTIC
    assert competencies_track_factor(plan, "skill_sr_cloud_data_platform_engineering") == 0.75  # data/cloud, half weight
    assert (
        competencies_track_factor(plan, "skill_sr_regulated_financial_institutions_fluency")  # actuarial track
        == COMPETENCIES_TRACK_FACTOR_FLOOR
    )
    # Tracks the mandate does not weigh, unknown skills, and plans without a route stay neutral.
    assert competencies_track_factor(plan, "skill_watson_studio_fraud_aml") == 1.0  # TRACK_BANKING_PLATFORM_AI
    assert competencies_track_factor(plan, "skill_does_not_exist") == 1.0
    assert competencies_track_factor({"section_id": "competencies"}, "skill_sr_cloud_data_platform_engineering") == 1.0

    def _score(skill_id: str) -> float:
        _, align, _ = compute_candidate_alignment_and_independence(
            root={"root_id": "reb_x", "target_alignment_score": 2.0},
            skill={"candidate_id": skill_id, "target_alignment_score": 2.0},
            metric=None,
            root_weight=1.0,
            citation_refs=["fact_x"],
            skill_sources=["fact_y"],
            sec_plan=plan,
        )
        return align

    assert _score("skill_agentic_control_plane_design") > _score("skill_sr_cloud_data_platform_engineering")
    assert _score("skill_sr_cloud_data_platform_engineering") > _score("skill_sr_regulated_financial_institutions_fluency")


def test_banking_pillar_skill_in_a_catch_all_domain_needs_a_financial_services_signal() -> None:
    """Basel/CCAR fluency sits in the catch-all senior-role domain but in the banking pillar, so the
    banking mandate gate applies to it through its pillar."""
    kwargs = {
        "root_id": "reb_ibm_aws_modernization_architecture",
        "skill_id": "skill_sr_regulated_financial_institutions_fluency",
    }
    assert not competency_bundle_eligible(
        "ccb_distributed_systems_engineering", mandate_signals=frozenset({"agentic_platform", "partnerships_gtm"}), **kwargs
    )
    assert competency_bundle_eligible("ccb_distributed_systems_engineering", mandate_signals=frozenset({"banking_mrm"}), **kwargs)
    assert competency_bundle_eligible("ccb_distributed_systems_engineering", mandate_signals=None, **kwargs)


def test_one_mechanism_category_detection() -> None:
    from apps_rg.runtime.sections.competency_term_slots import competency_terms_restate_one_mechanism

    assert competency_terms_restate_one_mechanism(
        ["human override and escalation paths for governed agentic workflows", "Confidence based escalation", "Human review freeze and resume"]
    )
    assert competency_terms_restate_one_mechanism(
        ["Fail closed gate semantics", "runtime gate verdict contracts for agent execution release control", "Runtime gate mesh design"]
    )
    # Shared field words (agentic, platform, design) do not make terms restatements of one another.
    assert not competency_terms_restate_one_mechanism(
        ["Agentic control plane design", "Managed workflow orchestration", "Agentic platform productization"]
    )
    assert not competency_terms_restate_one_mechanism(["Model Risk", "Confidence based escalation", "Credit Risk and Adjudication"])
    assert not competency_terms_restate_one_mechanism(["Confidence based escalation", "HITL escalation architecture"])


def test_category_last_slot_prefers_a_term_outside_the_one_mechanism() -> None:
    """With three escalation variants ranked highest, the category's third slot takes a different capability."""
    labels = {
        "skill_override_escalation": "Human override and escalation paths",
        "skill_confidence_escalation": "Confidence based escalation",
        "skill_review_freeze": "Human review freeze and resume",
        "skill_audit_lineage": "Audit lineage manifests",
    }
    aligns = {"skill_override_escalation": 9.0, "skill_confidence_escalation": 8.5, "skill_review_freeze": 8.0, "skill_audit_lineage": 2.0}
    slots, candidates = [], {}
    for i in range(1, 4):
        sid = f"competencies:skill:{i:02d}"
        slots.append(_bound(sid, "ccb_gov"))
        candidates[sid] = [
            {
                **_cand(sid, "competencies", skill, root_id=f"reb_{skill}", fact_id=f"fact_{skill}", align=aligns[skill]),
                "competency_bundle_id": "ccb_gov",
                "skill_label": label,
            }
            for skill, label in labels.items()
        ]
    chosen = set(_allocate(slots, candidates).values())
    assert "skill_audit_lineage" in chosen
    assert len(chosen & {"skill_override_escalation", "skill_confidence_escalation", "skill_review_freeze"}) == 2

    # Only a preference: with no other capability the category still fills.
    for sid in candidates:
        candidates[sid] = [row for row in candidates[sid] if row["skill_id"] != "skill_audit_lineage"]
    assert len(_allocate(slots, candidates)) == 3


def test_term_table_lets_the_writer_drop_off_mandate_industry_and_internal_rule_names() -> None:
    from apps_rg.runtime.sections.competency_term_slots import allocated_competency_term_table

    table = allocated_competency_term_table(
        [{"competency_bundle_id": "ccb_x", "claim_unit_id": "competencies:skill:01", "skill_id": "s", "fact_id": "f", "skill_text": "w"}]
    )
    assert "drop an industry or client qualifier" in table
    assert "as the plain capability they deliver" in table
