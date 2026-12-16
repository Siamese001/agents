"""apps-test-model: LAW. An executive-level role gets an executive Skills section once tags are confirmed.

Replays of runs ea8f794a4f80, 89fb00004417 and 519a2dfdd69d with every proposed seniority tag
confirmed changed no Skills pick: four of the seven categories held no competitive executive skill, so
the executive-first preference (COMPETENCIES_SENIORITY_PREFERENCE_POLICY) filled them with hands-on
terms. For a role whose title names an executive rank (``MandateRouteDecision.role_level``) the
competencies slots now carry the seniority layout: with confirmed tags in the pool a category holds at
most one hands-on term, its other slots go to its executive skills, and a slot no executive or untagged
row can fill is dropped, so the category shrinks instead of filling with hands-on terms. The X2 term
floors follow the allocation's plan. With no confirmed tag, or for a role below executive level, the
allocation is exactly what it was.
"""
from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from apps_rg.runtime.c0.allocation.solver import COMPETENCIES_SENIORITY_LAYOUT_POLICY, allocate_candidate_sets
from apps_rg.runtime.c0.mandate_routing_engine import (
    ROLE_LEVEL_EXECUTIVE,
    resolve_mandate_route,
    resolve_role_level,
)
from apps_rg.runtime.sections import competency_term_slots as cts
from apps_rg.runtime.sections.competencies_rigor import (
    MIN_ITEMS_PER_CATEGORY,
    allocated_competency_term_counts,
    check_competencies_min_items_per_category,
    competency_category_min_items,
)
from apps_rg.runtime.sections.competency_term_slots import (
    COMPETENCIES_SENIORITY_LAYOUT_EXECUTIVE,
    COMPETENCY_SKILL_SENIORITY_KEY,
    allocated_competency_term_table,
    competencies_seniority_layout,
    competencies_term_slot_specs,
)
from apps_rg.runtime.validators.competencies_quality_x2 import (
    COMPETENCY_RIGOR_MIN_DISTINCT_TERMS,
    competency_rigor_floor_terms,
)

_LAYOUT = COMPETENCIES_SENIORITY_LAYOUT_EXECUTIVE

# (skill, alignment, confirmed tier or None). Every skill cites its own fact and root and its label
# shares no word with another, so neither the theme cap, the meaning cap nor the root cap separates them.
_Pool = list[tuple[str, float, str | None]]
_LABELS = {
    "skill_gate_semantics": "Gate verdict semantics",
    "skill_retry_guards": "Retry thrash guards",
    "skill_mesh_contracts": "Runtime mesh contracts",
    "skill_ai_strategy": "Enterprise AI strategy",
    "skill_operating_model": "Delivery operating model",
    "skill_portfolio_steering": "Portfolio investment steering",
    "skill_vendor_audit": "Supplier assurance audits",
    "skill_queue_tuning": "Backlog queue tuning",
}


def _row(slot_id: str, bundle: str, skill: str, align: float, tier: str | None) -> dict[str, Any]:
    fact = f"fact_{skill}"
    row: dict[str, Any] = {
        "candidate_id": f"cand:{slot_id}:{skill}",
        "section_id": "competencies",
        "claim_unit_id": slot_id,
        "competency_bundle_id": bundle,
        "skill_id": skill,
        "skill_label": _LABELS[skill],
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


def _allocate(pools: dict[str, _Pool], *, layout: str = _LAYOUT, tagged: bool = True) -> dict[str, Any]:
    """Three slots per bundle (bundle-major, as competencies_term_slot_specs emits them)."""
    slots: list[dict[str, Any]] = []
    candidates: dict[str, list[dict[str, Any]]] = {}
    index = 0
    for bundle, pool in pools.items():
        for _ in range(MIN_ITEMS_PER_CATEGORY):
            index += 1
            slot_id = f"competencies:skill:{index:02d}"
            slots.append(
                {
                    "slot_id": slot_id,
                    "section_id": "competencies",
                    "metric_required": False,
                    "competency_bundle_id": bundle,
                    **({"competency_seniority_layout": layout} if layout else {}),
                }
            )
            candidates[slot_id] = [_row(slot_id, bundle, s, a, t if tagged else None) for s, a, t in pool]
    return allocate_candidate_sets(
        candidate_sets=candidates,
        slot_specs=slots,
        graph_digest="g" * 64,
        policy_digest="p" * 64,
        max_fact_reuse=3,
        max_source_family_share=1.0,
    )


def _picked(plan: dict[str, Any], bundle: str | None = None) -> set[str]:
    return {
        row["skill_id"]
        for row in plan["assignments"]
        if row["section_id"] == "competencies" and (bundle is None or row["competency_bundle_id"] == bundle)
    }


def _tiers(pool: _Pool) -> dict[str, str | None]:
    return {skill: tier for skill, _a, tier in pool}


# A category whose only executive skill is competitive and whose hands-on skills align best.
_THIN_EXECUTIVE: _Pool = [
    ("skill_gate_semantics", 9.0, "hands_on"),
    ("skill_retry_guards", 8.8, "hands_on"),
    ("skill_mesh_contracts", 8.6, "hands_on"),
    ("skill_ai_strategy", 7.0, "executive"),
]


# --- role level ------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "title",
    ["Chief AI Officer", "Chief Technology Officer", "CTO", "SVP, Engineering", "VP of AI Platform", "Vice President, Data", "EVP Technology"],
)
def test_a_title_naming_an_executive_rank_is_executive_level(title: str) -> None:
    decision = resolve_role_level(title)
    assert decision["level"] == ROLE_LEVEL_EXECUTIVE
    assert decision["matched_title_terms"]


@pytest.mark.parametrize(
    "title",
    ["Director of Engineering", "Head of AI", "Chief Architect", "Chief of Staff", "Staff Engineer", "VPN Engineer", ""],
)
def test_a_title_without_an_executive_rank_sets_no_level(title: str) -> None:
    assert resolve_role_level(title)["level"] == ""


def test_the_route_carries_the_role_level_from_the_title_alone() -> None:
    route = resolve_mandate_route(target_role="Chief AI Officer", jd_text="Own the AI strategy and agent architecture.")
    assert route.role_level == ROLE_LEVEL_EXECUTIVE
    assert route.as_dict()["role_level"] == ROLE_LEVEL_EXECUTIVE
    assert route.route_evidence["role_level"]["matched_title_terms"] == ["chief officer"]
    # A job description that names the board or the C-suite says whom the role serves, not its rank.
    below = resolve_mandate_route(target_role="Director of AI", jd_text="Present the AI strategy to the board and the CEO.")
    assert below.role_level == "" and below.as_dict()["role_level"] == ""


# --- slot plan -------------------------------------------------------------------------------


def test_executive_routes_put_the_layout_on_every_competencies_slot(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(cts, "competency_term_slot_bundles", lambda _plan: ["ccb_a"] * 3 + ["ccb_b"] * 3)
    executive = competencies_term_slot_specs({}, {"role_level": ROLE_LEVEL_EXECUTIVE})
    assert [spec["competency_seniority_layout"] for spec in executive] == [_LAYOUT] * 6
    # Below executive level (or with no route) the specs are the ones emitted before the layout existed.
    for route in ({"role_level": ""}, {}, None):
        specs = competencies_term_slot_specs({}, route)
        assert all("competency_seniority_layout" not in spec for spec in specs)
        assert [spec["slot_id"] for spec in specs] == [spec["slot_id"] for spec in executive]
    # With no route passed, the competencies plan's own route decides.
    from_plan = competencies_term_slot_specs({"mandate_route": {"role_level": ROLE_LEVEL_EXECUTIVE}})
    assert {spec["competency_seniority_layout"] for spec in from_plan} == {_LAYOUT}
    assert competencies_seniority_layout({"role_level": ROLE_LEVEL_EXECUTIVE}) == _LAYOUT
    assert competencies_seniority_layout(None) == ""


# --- solver ----------------------------------------------------------------------------------


def test_a_category_holds_one_hands_on_term_and_shrinks_when_executive_skills_run_out() -> None:
    plan = _allocate({"ccb_a": _THIN_EXECUTIVE})
    assert _picked(plan) == {"skill_ai_strategy", "skill_gate_semantics"}
    tiers = _tiers(_THIN_EXECUTIVE)
    assert sorted(tiers[s] for s in _picked(plan)) == ["executive", "hands_on"]
    meta = plan["solver_metadata"]["competencies_seniority_layout"]
    assert meta["policy"] == COMPETENCIES_SENIORITY_LAYOUT_POLICY
    assert meta["active"] is True and meta["layout"] == _LAYOUT
    assert meta["max_hands_on_terms_per_category"] == 1
    [category] = meta["categories"]
    assert category["planned_slot_count"] == 3 and category["filled_slot_count"] == 2
    assert category["picks_by_tier"] == {"executive": 1, "hands_on": 1}
    assert len(meta["dropped_slot_ids"]) == 1 and category["dropped_slot_ids"] == meta["dropped_slot_ids"]
    budget = plan["budget_receipt"]
    assert budget["pass"] is True
    assert budget["required_assignment_count_by_section"] == {"competencies": 2}
    assert budget["seniority_layout_dropped_slot_ids"] == meta["dropped_slot_ids"]
    dropped_reasons = {
        tuple(row["reason_codes"])
        for row in plan["candidate_decisions"]
        if row["claim_unit_id"] == meta["dropped_slot_ids"][0] and row["decision"] == "rejected"
    }
    assert dropped_reasons == {("seniority_layout_slot_dropped", "category_holds_its_hands_on_term_no_executive_row_fits")}


def test_the_other_slots_go_to_executive_skills_even_below_the_competitive_floor() -> None:
    # No executive skill is competitive, so today all three slots take hands-on terms.
    pool: _Pool = [
        ("skill_gate_semantics", 9.0, "hands_on"),
        ("skill_retry_guards", 8.8, "hands_on"),
        ("skill_mesh_contracts", 8.6, "hands_on"),
        ("skill_ai_strategy", 3.0, "executive"),
        ("skill_operating_model", 2.9, "executive"),
    ]
    assert _picked(_allocate({"ccb_a": pool}, layout="")) == {"skill_gate_semantics", "skill_retry_guards", "skill_mesh_contracts"}
    plan = _allocate({"ccb_a": pool})
    assert _picked(plan) == {"skill_gate_semantics", "skill_ai_strategy", "skill_operating_model"}
    assert plan["solver_metadata"]["competencies_seniority_layout"]["dropped_slot_ids"] == []


def test_a_category_with_enough_executive_skills_fills_every_slot() -> None:
    pool: _Pool = [
        ("skill_gate_semantics", 9.0, "hands_on"),
        ("skill_retry_guards", 8.8, "hands_on"),
        ("skill_ai_strategy", 7.0, "executive"),
        ("skill_operating_model", 6.5, "executive"),
        ("skill_portfolio_steering", 6.0, "executive"),
    ]
    plan = _allocate({"ccb_a": pool})
    assert _picked(plan) == {"skill_ai_strategy", "skill_operating_model", "skill_portfolio_steering"}
    assert plan["budget_receipt"]["seniority_layout_dropped_slot_ids"] == []


def test_the_hands_on_cap_is_per_category() -> None:
    pool_b: _Pool = [
        ("skill_vendor_audit", 9.0, "hands_on"),
        ("skill_queue_tuning", 8.9, "hands_on"),
        ("skill_portfolio_steering", 7.0, "executive"),
        ("skill_operating_model", 6.8, "executive"),
    ]
    plan = _allocate({"ccb_a": _THIN_EXECUTIVE, "ccb_b": pool_b})
    assert _picked(plan, "ccb_a") == {"skill_ai_strategy", "skill_gate_semantics"}
    assert _picked(plan, "ccb_b") == {"skill_portfolio_steering", "skill_operating_model", "skill_vendor_audit"}
    categories = {c["competency_bundle_id"]: c for c in plan["solver_metadata"]["competencies_seniority_layout"]["categories"]}
    assert categories["ccb_a"]["filled_slot_count"] == 2 and categories["ccb_b"]["filled_slot_count"] == 3
    for bundle in ("ccb_a", "ccb_b"):
        assert categories[bundle]["picks_by_tier"].get("hands_on", 0) <= 1


def test_untagged_skills_are_neither_capped_nor_preferred() -> None:
    pool: _Pool = [
        ("skill_gate_semantics", 9.0, "hands_on"),
        ("skill_retry_guards", 8.9, None),
        ("skill_mesh_contracts", 8.8, "hands_on"),
        ("skill_queue_tuning", 8.7, None),
        ("skill_ai_strategy", 1.0, "executive"),
    ]
    plan = _allocate({"ccb_a": pool})
    # One hands-on term, then the untagged terms by alignment, ahead of the weak executive skill.
    assert _picked(plan) == {"skill_gate_semantics", "skill_retry_guards", "skill_queue_tuning"}
    assert plan["solver_metadata"]["competencies_seniority_layout"]["dropped_slot_ids"] == []


def test_with_no_confirmed_tag_the_layout_changes_nothing() -> None:
    today = _allocate({"ccb_a": _THIN_EXECUTIVE}, layout="", tagged=False)
    plan = _allocate({"ccb_a": _THIN_EXECUTIVE}, tagged=False)
    assert plan["assignments"] == today["assignments"]
    assert plan["candidate_decisions"] == today["candidate_decisions"]
    meta = plan["solver_metadata"]["competencies_seniority_layout"]
    assert meta["active"] is False and meta["inactive_reason"] == "no_confirmed_seniority_tag_in_pool"
    assert meta["categories"] == [] and meta["dropped_slot_ids"] == []
    assert plan["budget_receipt"]["seniority_layout_dropped_slot_ids"] == []


def test_below_executive_level_tags_keep_todays_preference() -> None:
    plan = _allocate({"ccb_a": _THIN_EXECUTIVE}, layout="")
    # The executive-first preference alone: the executive skill leads, hands-on terms fill the rest.
    assert _picked(plan) == {"skill_ai_strategy", "skill_gate_semantics", "skill_retry_guards"}
    meta = plan["solver_metadata"]["competencies_seniority_layout"]
    assert meta["active"] is False and meta["inactive_reason"] == "role_level_sets_no_layout"


def test_the_layout_is_input_order_independent() -> None:
    forward = _allocate({"ccb_a": _THIN_EXECUTIVE})
    backward = _allocate({"ccb_a": list(reversed(_THIN_EXECUTIVE))})
    assert _picked(forward) == _picked(backward)
    assert (
        forward["solver_metadata"]["competencies_seniority_layout"]["dropped_slot_ids"]
        == backward["solver_metadata"]["competencies_seniority_layout"]["dropped_slot_ids"]
    )


# --- coupled gates and writer table ----------------------------------------------------------


def _assignments(counts: dict[str, int]) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    index = 0
    for bundle, count in counts.items():
        for _ in range(count):
            index += 1
            rows.append(
                {
                    "section_id": "competencies",
                    "claim_unit_id": f"competencies:skill:{index:02d}",
                    "competency_bundle_id": bundle,
                    "skill_id": f"skill_{bundle}_{index}",
                    "fact_id": f"fact_{bundle}_{index}",
                }
            )
    return rows


def _section(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    by_bundle: dict[str, list[dict[str, Any]]] = {}
    for row in rows:
        by_bundle.setdefault(row["competency_bundle_id"], []).append(row)
    return [
        {
            "category_label": f"Capability area {n}",
            "competency_bundle_id": bundle,
            "source_fact_ids": [unit["fact_id"] for unit in units],
            "terms": [
                {
                    "text": f"Governed platform capability number {unit['claim_unit_id'][-2:]}",
                    "allocation_claim_unit_id": unit["claim_unit_id"],
                    "source_fact_id": unit["fact_id"],
                    "source_fact_ids": [unit["fact_id"]],
                    "source_skill_ids": [unit["skill_id"]],
                }
                for unit in units
            ],
        }
        for n, (bundle, units) in enumerate(by_bundle.items(), start=1)
    ]


_SHRUNK_PLAN = {"ccb_a": 2, "ccb_b": 1, "ccb_c": 3, "ccb_d": 3, "ccb_e": 1, "ccb_f": 3}


def test_the_term_floor_follows_the_allocation_plan() -> None:
    rows = _assignments(_SHRUNK_PLAN)
    counts = allocated_competency_term_counts(rows)
    assert counts == _SHRUNK_PLAN
    section = _section(rows)
    assert check_competencies_min_items_per_category(section, allocated_term_counts=counts) == (True, None)
    # Without the plan the shrunk categories fail the fixed floor, as before.
    ok, reason = check_competencies_min_items_per_category(section)
    assert ok is False and "required=3-" in str(reason)
    # A category showing fewer terms than its plan still fails.
    short = [dict(cat) for cat in section]
    short[0] = {**short[0], "terms": short[0]["terms"][:1]}
    ok, reason = check_competencies_min_items_per_category(short, allocated_term_counts=counts)
    assert ok is False and "required=2-" in str(reason)
    # The plan never raises the floor above MIN_ITEMS_PER_CATEGORY.
    assert competency_category_min_items({"competency_bundle_id": "ccb_x"}, {"ccb_x": 5}) == MIN_ITEMS_PER_CATEGORY
    assert competency_category_min_items({"competency_bundle_id": "ccb_x"}, {}) == MIN_ITEMS_PER_CATEGORY


def test_the_rigor_floor_follows_the_allocation_plan() -> None:
    assert competency_rigor_floor_terms(None) == COMPETENCY_RIGOR_MIN_DISTINCT_TERMS
    assert competency_rigor_floor_terms({"a": 3, "b": 3, "c": 3, "d": 3, "e": 3, "f": 3, "g": 3}) == COMPETENCY_RIGOR_MIN_DISTINCT_TERMS
    # A plan of 13 terms keeps the fixed floor; only a plan below it lowers the floor to the plan.
    assert competency_rigor_floor_terms(_SHRUNK_PLAN) == COMPETENCY_RIGOR_MIN_DISTINCT_TERMS
    assert competency_rigor_floor_terms({"a": 2, "b": 1, "c": 3, "d": 1, "e": 1, "f": 1}) == 9


def test_x2_count_and_format_gates_accept_a_shrunk_plan(tmp_path: Path) -> None:
    from apps_rg.runtime.validators.competencies_x2 import run_competencies_x2_gates

    rows = _assignments(_SHRUNK_PLAN)
    section = _section(rows)

    def _gates(meta: dict[str, Any] | None) -> dict[str, Any]:
        gates = run_competencies_x2_gates(
            competencies=section,
            parsed_output={"competencies": section},
            claim_ledger=[],
            jd_text="",
            bullet_texts_lower=[],
            resume_support_blob="",
            allowed_fact_ids={row["fact_id"] for row in rows},
            runtime_generation_status="REAL_LLM",
            artifacts_dir=tmp_path,
            proof_pool_metadata=meta,
        )
        return {g.gate_id: g for g in gates}

    planned = _gates({"proof_pool_type": "augmented_skills_graph", "selected_graph_evidence_plan": {"allocation_assignments": rows}})
    for gate_id in (
        "x2_competencies_min_items_per_category",
        "x2_competency_format_category_colon_terms",
        "x2_competencies_all_terms_allocated",
    ):
        assert planned[gate_id].pass_ is True, (gate_id, planned[gate_id].failure_reason)
    assert "allocation-planned floors" in str(planned["x2_competencies_min_items_per_category"].threshold)
    unplanned = _gates({"proof_pool_type": "augmented_skills_graph"})
    assert unplanned["x2_competencies_min_items_per_category"].pass_ is False
    assert unplanned["x2_competency_format_category_colon_terms"].pass_ is False


def test_the_writer_table_names_short_categories_only_when_the_plan_has_them() -> None:
    full = allocated_competency_term_table(_assignments({"ccb_a": 3, "ccb_b": 3}), ["ccb_a", "ccb_b"])
    assert "complete as planned" not in full
    shrunk = allocated_competency_term_table(_assignments({"ccb_a": 3, "ccb_b": 1}), ["ccb_a", "ccb_b"])
    assert "A category below with fewer than 3 rows is complete as planned: never add a term to reach 3." in shrunk
    assert "EXACTLY these 4 terms in 2 categories" in shrunk


def test_assembly_and_display_keep_each_category_at_its_planned_size() -> None:
    from apps_rg.runtime.assembly.competencies_display import competency_display_rows
    from apps_rg.runtime.reasoning.competencies_graph_pool import assemble_allocated_only_competencies

    rows = _assignments(_SHRUNK_PLAN)
    assembled = assemble_allocated_only_competencies([], {"competencies": _section(rows)}, rows)
    sizes = {cat["competency_bundle_id"]: len(cat["terms"]) for cat in assembled["competencies"]}
    assert sizes == _SHRUNK_PLAN
    assert assembled["allocated_only_assembly"]["unphrased_unit_ids"] == []
    display = competency_display_rows({"competencies": assembled["competencies"]})
    assert [len(terms) for _label, terms in display] == list(_SHRUNK_PLAN.values())
