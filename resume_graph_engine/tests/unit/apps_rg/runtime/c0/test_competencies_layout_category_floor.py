"""apps-test-model: LAW. The Skills seniority layout never plans a category its own X2 rejects.

Run 45 (c8fc36874cb9, Chief AI Officer) shrank "Technology Strategy & Innovation"
(ccb_retrieval_context_engineering, a generic taxonomy label) to its one hands-on term: the category's
pool held nine skills, all confirmed hands-on, so the one-hands-on-term cap left it one term. The
generic-category X2 gate requires GENERIC_CATEGORY_MIN_GRAPH_TERMS graph-backed terms under a generic
label, so the run blocked, and its clean-up round blocked again on the frozen allocation. The layout now
keeps every category at the floor X2 applies to its governed label, fills it with executive or untagged
terms when the pool allows, drops a category whose floor the cap makes unreachable (never raising the
cap), keeps the section at MIN_CATEGORY_COUNT categories, and a patch round refuses an allocation
frozen below the floor.
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from apps_rg.runtime.c0.allocation.contracts_and_validation import ResumeGraphAllocationError
from apps_rg.runtime.c0.allocation.solver import COMPETENCIES_SENIORITY_LAYOUT_POLICY, allocate_candidate_sets
from apps_rg.runtime.c0.mandate_routing_engine import ROLE_LEVEL_EXECUTIVE
from apps_rg.runtime.sections import competency_term_slots as cts
from apps_rg.runtime.sections.competencies_rigor import MIN_CATEGORY_COUNT
from apps_rg.runtime.sections.competency_term_slots import (
    COMPETENCY_SKILL_SENIORITY_KEY,
    competencies_term_slot_specs,
)
from apps_rg.runtime.validators.competencies_quality_x2 import (
    GENERIC_CATEGORY_MIN_GRAPH_TERMS,
    check_competencies_generic_category_has_graph_terms,
)

RETRIEVAL = "ccb_retrieval_context_engineering"  # "Technology Strategy & Innovation" (generic)
GOVERNANCE = "ccb_runtime_governance"  # "Governance, Risk & Compliance" (generic)
DISTRIBUTED = "ccb_distributed_systems_engineering"  # "Data & Analytics Modernization" (generic)
PRODUCTIZATION = "ccb_platform_productization"  # "Commercial & Operating Impact" (generic)
AGENTIC = "ccb_agentic_platforms"  # "AI Platform Leadership"
LLMOPS = "ccb_llmops_reliability"  # "LLMOps & Reliability"
LEADERSHIP = "ccb_engineering_leadership"  # "Engineering & Delivery Leadership"
_NON_PARTNER_BUNDLES = (AGENTIC, GOVERNANCE, RETRIEVAL, LLMOPS, DISTRIBUTED, PRODUCTIZATION, LEADERSHIP)

_WORDS = (
    "amber basil cedar delta ember fable garnet harbor indigo juniper kestrel lantern meadow nectar "
    "orchid pepper quartz raven saffron timber umber velvet willow xenon yarrow zephyr acorn bramble "
    "cobalt dune estuary falcon glacier hazel iris jasper kelp lagoon marble nimbus oasis prairie"
).split()

# (skill, alignment, confirmed tier or None). Every skill cites its own fact and root and has its own
# two-word label, so no cap other than the hands-on cap separates them.
_Pool = list[tuple[str, float, str | None]]


def _row(slot_id: str, bundle: str, skill: str, align: float, tier: str | None, label: str) -> dict[str, Any]:
    fact = f"fact_{skill}"
    row: dict[str, Any] = {
        "candidate_id": f"cand:{slot_id}:{skill}",
        "section_id": "competencies",
        "claim_unit_id": slot_id,
        "competency_bundle_id": bundle,
        "skill_id": skill,
        "skill_label": label,
        "fact_id": fact,
        "metric_outcome_id": "",
        "root_id": f"reb_{skill}",
        "authority_pass": True,
        "proof_strength_raw": 1.0,
        "target_alignment_score": align,
        "path_confidence_raw": 1.0,
        "source_independence_score": 1.0,
        "employer_lane": "lane_a",
        "source_family": "lane_a",
        "graph_path_ids": [f"skill:{skill}", f"fact:{fact}"],
        "edge_ids": [f"edge:{skill}:{fact}"],
        "citation_refs": [fact],
    }
    if tier:
        row[COMPETENCY_SKILL_SENIORITY_KEY] = tier
    return row


def _executive_specs(bundles: list[str], monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    """The production slot specs (three per bundle, bundle-major) for an executive-level route."""
    monkeypatch.setattr(cts, "competency_term_slot_bundles", lambda _plan: [b for b in bundles for _ in range(3)])
    return competencies_term_slot_specs({}, {"role_level": ROLE_LEVEL_EXECUTIVE})


def _allocate(pools: dict[str, _Pool], monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    specs = _executive_specs(list(pools), monkeypatch)
    labels: dict[str, str] = {}
    for pool in pools.values():
        for skill, _a, _t in pool:
            if skill not in labels:
                n = len(labels)
                labels[skill] = f"{_WORDS[(2 * n) % len(_WORDS)]} {_WORDS[(2 * n + 1) % len(_WORDS)]}".capitalize()
    candidates = {
        spec["slot_id"]: [
            _row(spec["slot_id"], spec["competency_bundle_id"], s, a, t, labels[s])
            for s, a, t in pools[spec["competency_bundle_id"]]
        ]
        for spec in specs
    }
    return allocate_candidate_sets(
        candidate_sets=candidates,
        slot_specs=specs,
        graph_digest="g" * 64,
        policy_digest="p" * 64,
        max_fact_reuse=3,
        max_source_family_share=1.0,
    )


def _picked(plan: dict[str, Any], bundle: str) -> set[str]:
    return {
        row["skill_id"]
        for row in plan["assignments"]
        if row["section_id"] == "competencies" and row["competency_bundle_id"] == bundle
    }


def _executive_pool(prefix: str, n: int = 3, align: float = 7.0) -> _Pool:
    return [(f"skill_{prefix}_exec_{i}", align - 0.1 * i, "executive") for i in range(n)]


def _hands_on_pool(prefix: str, n: int = 3, align: float = 9.0) -> _Pool:
    return [(f"skill_{prefix}_hands_{i}", align - 0.1 * i, "hands_on") for i in range(n)]


# Run 45's shape: the generic retrieval category and the LLMOps category hold only hands-on skills.
_RUN45_SHAPE: dict[str, _Pool] = {
    AGENTIC: _executive_pool("agentic", 1) + _hands_on_pool("agentic"),
    GOVERNANCE: _hands_on_pool("governance", 1) + _executive_pool("governance", 2),
    RETRIEVAL: _hands_on_pool("retrieval"),
    LLMOPS: _hands_on_pool("llmops"),
    DISTRIBUTED: _hands_on_pool("distributed", 1) + _executive_pool("distributed", 2),
    PRODUCTIZATION: _executive_pool("productization"),
    LEADERSHIP: _executive_pool("leadership"),
}


# --- shared floor ----------------------------------------------------------------------------


def test_the_category_floor_is_the_x2_floor_of_the_governed_label() -> None:
    from apps_rg.runtime.validators.competencies_quality_x2 import (
        competency_category_term_floor,
        generic_category_label_requires_graph_terms,
    )

    assert competency_category_term_floor("Technology Strategy & Innovation") == GENERIC_CATEGORY_MIN_GRAPH_TERMS
    assert competency_category_term_floor("  technology strategy & innovation ") == GENERIC_CATEGORY_MIN_GRAPH_TERMS
    assert competency_category_term_floor("LLMOps & Reliability") == 1
    assert generic_category_label_requires_graph_terms("Governance, Risk & Compliance")
    assert not generic_category_label_requires_graph_terms("AI Platform Leadership")
    assert cts.competency_category_term_floor_for_bundle(RETRIEVAL, 3) == GENERIC_CATEGORY_MIN_GRAPH_TERMS
    assert cts.competency_category_term_floor_for_bundle(LLMOPS, 3) == 1
    # Never above the category's planned terms.
    assert cts.competency_category_term_floor_for_bundle(RETRIEVAL, 2) == 2


def test_executive_slot_specs_carry_their_category_floor(monkeypatch: pytest.MonkeyPatch) -> None:
    specs = _executive_specs([RETRIEVAL, LLMOPS], monkeypatch)
    assert [spec["competency_category_term_floor"] for spec in specs] == [3, 3, 3, 1, 1, 1]
    # Below executive level the specs are unchanged: no layout, no floor.
    for spec in competencies_term_slot_specs({}, {"role_level": ""}):
        assert "competency_category_term_floor" not in spec and "competency_seniority_layout" not in spec


# --- solver ----------------------------------------------------------------------------------


def test_a_generic_category_the_hands_on_cap_keeps_below_its_floor_is_dropped_whole(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    plan = _allocate(_RUN45_SHAPE, monkeypatch)
    assert _picked(plan, RETRIEVAL) == set()
    # A non-generic category still shrinks to its one hands-on term (floor 1).
    assert _picked(plan, LLMOPS) == {"skill_llmops_hands_0"}
    assert len(_picked(plan, AGENTIC)) == 2
    for bundle in (GOVERNANCE, DISTRIBUTED, PRODUCTIZATION, LEADERSHIP):
        assert len(_picked(plan, bundle)) == 3, bundle
    meta = plan["solver_metadata"]["competencies_seniority_layout"]
    assert meta["policy"] == COMPETENCIES_SENIORITY_LAYOUT_POLICY
    [dropped] = meta["dropped_categories"]
    assert dropped["competency_bundle_id"] == RETRIEVAL
    assert dropped["reason"] == "category_floor_unreachable_under_hands_on_cap"
    assert dropped["term_floor"] == GENERIC_CATEGORY_MIN_GRAPH_TERMS
    categories = {c["competency_bundle_id"]: c for c in meta["categories"]}
    assert categories[RETRIEVAL]["category_dropped"] is True and categories[RETRIEVAL]["filled_slot_count"] == 0
    for category in categories.values():
        # The hands-on cap is never raised.
        assert category["picks_by_tier"].get("hands_on", 0) <= 1
        # No kept category ends below its floor.
        assert category["category_dropped"] or category["filled_slot_count"] >= category["term_floor"]
    budget = plan["budget_receipt"]
    assert budget["pass"] is True
    assert budget["seniority_layout_dropped_category_bundle_ids"] == [RETRIEVAL]
    assert budget["required_assignment_count_by_section"] == {"competencies": 15}
    retrieval_slots = {row["claim_unit_id"] for row in plan["candidate_decisions"] if row["candidate_id"].endswith("retrieval_hands_0")}
    reasons = {
        tuple(row["reason_codes"]) for row in plan["candidate_decisions"] if row["claim_unit_id"] in retrieval_slots
    }
    assert reasons == {("seniority_layout_category_dropped", "category_floor_unreachable_under_hands_on_cap")}


def test_the_replayed_layout_passes_the_generic_category_gate(monkeypatch: pytest.MonkeyPatch) -> None:
    from apps_rg.runtime.sections.competency_capability_evidence import visible_graph_surface_taxonomy_for_bundle

    plan = _allocate(_RUN45_SHAPE, monkeypatch)
    section = [
        {
            "category_label": visible_graph_surface_taxonomy_for_bundle(bundle)[1],
            "competency_bundle_id": bundle,
            "terms": [
                {"text": f"Allocated capability {row['skill_id']}", "source_skill_ids": [row["skill_id"]], "source_fact_ids": [row["fact_id"]]}
                for row in plan["assignments"]
                if row["section_id"] == "competencies" and row["competency_bundle_id"] == bundle
            ],
        }
        for bundle in _NON_PARTNER_BUNDLES
        if _picked(plan, bundle)
    ]
    assert len(section) == MIN_CATEGORY_COUNT
    result = check_competencies_generic_category_has_graph_terms(section)
    assert result.passed, result.failure_reason


def test_the_floor_makes_the_search_backtrack_instead_of_shrinking_a_generic_category(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # The agentic category takes the shared executive skill first; only by giving it up can the
    # generic governance category reach its three terms with one hands-on term.
    shared = ("skill_shared_exec", 9.5, "executive")
    pools: dict[str, _Pool] = {
        AGENTIC: [shared, ("skill_agentic_y", 5.0, "executive"), ("skill_agentic_z", 4.9, "executive"), ("skill_agentic_w", 4.8, "executive")],
        GOVERNANCE: _hands_on_pool("governance") + [("skill_governance_exec", 5.0, "executive"), (shared[0], 6.0, "executive")],
    }
    plan = _allocate(pools, monkeypatch)
    assert _picked(plan, GOVERNANCE) == {"skill_governance_hands_0", "skill_governance_exec", "skill_shared_exec"}
    assert _picked(plan, AGENTIC) == {"skill_agentic_y", "skill_agentic_z", "skill_agentic_w"}
    meta = plan["solver_metadata"]["competencies_seniority_layout"]
    assert meta["dropped_slot_ids"] == [] and meta["dropped_categories"] == []


def test_dropping_below_the_minimum_category_count_fails_closed(monkeypatch: pytest.MonkeyPatch) -> None:
    pools = dict(_RUN45_SHAPE)
    pools[DISTRIBUTED] = _hands_on_pool("distributed")  # a second generic category the cap keeps at one term
    with pytest.raises(ResumeGraphAllocationError) as excinfo:
        _allocate(pools, monkeypatch)
    receipt = excinfo.value.receipt
    assert receipt["reason"] == "competencies_category_floor_unreachable_under_hands_on_cap"
    assert "competencies_min_category_count" in receipt["unsatisfied_constraints"]
    below = {row["competency_bundle_id"] for row in receipt["competencies_seniority_layout"]["categories_below_floor"]}
    assert below == {RETRIEVAL, DISTRIBUTED}
    assert receipt["competencies_seniority_layout"]["min_category_count"] == MIN_CATEGORY_COUNT


def test_a_category_the_pool_cannot_fill_even_uncapped_is_not_dropped(monkeypatch: pytest.MonkeyPatch) -> None:
    # Two executive skills and no hands-on skill: the cap is not what keeps the category short, so the
    # layout does not drop it and the allocation fails as it did before the layout existed.
    pools = dict(_RUN45_SHAPE)
    pools[PRODUCTIZATION] = _executive_pool("productization", 2)
    with pytest.raises(ResumeGraphAllocationError) as excinfo:
        _allocate(pools, monkeypatch)
    layout = excinfo.value.receipt["competencies_seniority_layout"]
    assert layout["dropped_category_bundle_ids"] == [RETRIEVAL]
    assert layout["category_term_floors"][PRODUCTIZATION] == GENERIC_CATEGORY_MIN_GRAPH_TERMS


# --- writer prompt and selector --------------------------------------------------------------


def _allocation_rows(counts: dict[str, int]) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for bundle, count in counts.items():
        for i in range(count):
            rows.append(
                {
                    "section_id": "competencies",
                    "claim_unit_id": f"competencies:skill:{len(rows) + 1:02d}",
                    "competency_bundle_id": bundle,
                    "skill_id": f"skill_{bundle}_{i}",
                    "fact_id": f"fact_{bundle}_{i}",
                }
            )
    return rows


def test_the_writer_and_selector_ask_only_for_allocated_categories() -> None:
    from apps_rg.runtime.reasoning.competencies_graph_pool import (
        allocated_required_competency_bundle_by_family,
        build_competencies_targeting_context,
        required_competency_bundle_by_family,
    )

    base = {"target_role_profile": "svp_agentic_engineering", "selected_competency_families": ["agentic_platform"]}
    full = required_competency_bundle_by_family(base)
    assert RETRIEVAL in full.values()
    # No allocation: the full required map, as before.
    assert allocated_required_competency_bundle_by_family(base) == full
    kept = {bundle: 3 for bundle in full.values() if bundle != RETRIEVAL}
    plan = {**base, "allocation_assignments": _allocation_rows(kept)}
    allocated = allocated_required_competency_bundle_by_family(plan)
    assert set(allocated.values()) == set(kept)
    assert "retrieval_context" not in allocated
    context = build_competencies_targeting_context({"selected_fact_plan": plan, "proof_pool_metadata": {}})
    assert context["required_competency_bundle_by_family"] == allocated


# --- clean-up round --------------------------------------------------------------------------


def _write_allocation_bundle(run_dir: Path, counts: dict[str, int]) -> None:
    from apps_rg.runtime.c0.allocation.contracts_and_validation import finalize_resume_graph_allocation_plan

    rows = _allocation_rows(counts)
    plan = finalize_resume_graph_allocation_plan(
        {
            "schema_version": "resume_graph_allocation_plan_v1",
            "allocation_scope": "WHOLE_RESUME",
            "global_uniqueness_claimed": True,
            "assignments": [
                {**row, "candidate_id": f"candidate-{i}", "counts_toward_global_uniqueness": True}
                for i, row in enumerate(rows)
            ],
            "candidate_decisions": [],
            "candidate_conservation_receipt": {"pass": True},
            "durable_graph_state_mutated": False,
        }
    )
    allocation_dir = run_dir / "modular_r4" / "resume_graph_allocation"
    allocation_dir.mkdir(parents=True, exist_ok=True)
    for name, payload in {
        "resume_graph_allocation_plan.json": plan,
        "resume_graph_usage_ledger.json": {"allocation_plan_digest": plan["allocation_plan_digest"]},
        "section_final_graph_evidence_contracts.json": {"competencies": {"pass": True}},
        "c03_section_graph_plans.json": {"competencies": {"section_id": "competencies"}},
    }.items():
        (allocation_dir / name).write_text(json.dumps(payload), encoding="utf-8")


def test_a_patch_round_refuses_an_allocation_frozen_below_a_category_floor(tmp_path: Path) -> None:
    from apps_rg.runtime.orchestration import patch_run as pr

    assert cts.competencies_allocation_category_floor_shortfalls(_allocation_rows({RETRIEVAL: 1, LLMOPS: 1})) == [
        {
            "competency_bundle_id": RETRIEVAL,
            "category_label": "Technology Strategy & Innovation",
            "terms": 1,
            "term_floor": GENERIC_CATEGORY_MIN_GRAPH_TERMS,
        }
    ]
    frozen = tmp_path / "run45"
    _write_allocation_bundle(frozen, {AGENTIC: 2, RETRIEVAL: 1, LLMOPS: 1})
    with pytest.raises(pr.PatchRunInputError, match="start a new run"):
        pr._whole_resume_graph_env_for_patch(frozen)
    reason = pr.whole_resume_allocation_unavailable_reason(frozen)
    assert "Technology Strategy & Innovation" in reason and "1 of the 3 terms" in reason
    # An allocation that keeps every category at its floor clears this check. This bundle holds
    # only the Skills rows, so the pre-drafting plan check that follows refuses it for the lanes
    # it lacks; a real healthy bundle binds (test_patch_run).
    fixed = tmp_path / "fixed"
    _write_allocation_bundle(fixed, {AGENTIC: 2, RETRIEVAL: 3, LLMOPS: 1})
    reason = pr.whole_resume_allocation_unavailable_reason(fixed)
    assert "terms the competencies X2 requires" not in reason
    assert "pre-drafting plan check" in reason
    with pytest.raises(pr.PatchRunPreDraftingPlanCheckError):
        pr._whole_resume_graph_env_for_patch(fixed)
