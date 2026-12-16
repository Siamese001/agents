"""apps-test-model: LAW. The Skills section takes a confirmed executive capability before a hands-on term.

Runs 53623f556818, ea8f794a4f80 and 89fb00004417 held Skills at the judge's pass line while several
terms dropped from executive altitude into internal system mechanics. The operator now confirms each
skill's seniority tier (executive capability or hands-on skill) in the graph hygiene studio, and a
competencies row whose skill is a confirmed executive capability carries the tier. The solver ranks a
competitive executive row (target alignment at least COMPETENCIES_COVERAGE_ALIGNMENT_FLOOR of the
slot's best) ahead of hands-on and untagged rows, right after the theme and meaning caps. It is a
preference, never a filter, and with no confirmed tag the ranking is exactly what it was.
"""
from __future__ import annotations

from typing import Any

from apps_rg.runtime.c0.allocation.jd_requirement_coverage import COMPETENCIES_COVERAGE_ALIGNMENT_FLOOR
from apps_rg.runtime.c0.allocation.solver import COMPETENCIES_SENIORITY_PREFERENCE_POLICY, allocate_candidate_sets
from apps_rg.runtime.sections.competency_term_slots import (
    COMPETENCY_MEANING_NEIGHBORS_KEY,
    COMPETENCY_SKILL_SENIORITY_KEY,
)

# (skill, fact, alignment, label, confirmed tier or None). Labels share no word and every skill cites
# its own fact, so neither the theme cap nor the meaning cap separates them.
_POOL: list[tuple[str, str, float, str, str | None]] = [
    ("skill_gate_semantics", "fact_a", 9.0, "Gate verdict semantics", "hands_on"),
    ("skill_retry_guards", "fact_b", 8.8, "Retry thrash guards", None),
    ("skill_mesh_contracts", "fact_c", 8.6, "Runtime mesh contracts", "hands_on"),
    ("skill_ai_strategy", "fact_d", 7.0, "Enterprise AI strategy", "executive"),
    ("skill_operating_model", "fact_e", 6.5, "Delivery operating model", "executive"),
]


def _row(slot_id: str, skill: str, fact: str, align: float, label: str, tier: str | None, close: list[str]) -> dict[str, Any]:
    row: dict[str, Any] = {
        "candidate_id": f"cand:{slot_id}:{skill}",
        "section_id": "competencies",
        "claim_unit_id": slot_id,
        "competency_bundle_id": "ccb_leadership",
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
        COMPETENCY_MEANING_NEIGHBORS_KEY: close,
    }
    if tier:
        row[COMPETENCY_SKILL_SENIORITY_KEY] = tier
    return row


def _allocate(
    pool: list[tuple[str, str, float, str, str | None]],
    *,
    tagged: bool = True,
    close: dict[str, list[str]] | None = None,
) -> dict[str, Any]:
    slots: list[dict[str, Any]] = []
    candidates: dict[str, list[dict[str, Any]]] = {}
    for n in range(1, 4):
        slot_id = f"competencies:skill:{n:02d}"
        slots.append(
            {"slot_id": slot_id, "section_id": "competencies", "metric_required": False, "competency_bundle_id": "ccb_leadership"}
        )
        candidates[slot_id] = [
            _row(slot_id, skill, fact, align, label, tier if tagged else None, (close or {}).get(skill, []))
            for skill, fact, align, label, tier in pool
        ]
    return allocate_candidate_sets(
        candidate_sets=candidates,
        slot_specs=slots,
        graph_digest="g" * 64,
        policy_digest="p" * 64,
        max_fact_reuse=3,
        max_source_family_share=1.0,
    )


def _picked(plan: dict[str, Any]) -> set[str]:
    return {row["skill_id"] for row in plan["assignments"] if row["section_id"] == "competencies"}


def test_confirmed_executive_capabilities_lead_a_competitive_pool() -> None:
    plan = _allocate(_POOL)
    assert _picked(plan) == {"skill_ai_strategy", "skill_operating_model", "skill_gate_semantics"}
    meta = plan["solver_metadata"]["competencies_seniority_preference"]
    assert meta["policy"] == COMPETENCIES_SENIORITY_PREFERENCE_POLICY
    assert meta["preferred_tier"] == "executive"
    assert meta["tier_source"] == "operator_confirmed_ledger_tags_only"
    assert meta["competitive_alignment_floor"] == COMPETENCIES_COVERAGE_ALIGNMENT_FLOOR
    assert meta["active"] is True and meta["tagged_candidate_rows"] == 12
    assert meta["picks_by_tier"] == {"executive": 2, "hands_on": 1}
    # The third slot had no executive row left, so it took the best hands-on term and says why.
    [fallback] = meta["slots_without_executive_pick"]
    assert fallback["picked_skill_id"] == "skill_gate_semantics"
    assert fallback["picked_tier"] == "hands_on"
    assert fallback["reason"] == "competitive_executive_rows_infeasible_or_capped"
    assert fallback["competitive_executive_skill_ids"] == ["skill_ai_strategy", "skill_operating_model"]


def test_with_no_confirmed_tag_the_picks_are_unchanged() -> None:
    untagged = _allocate(_POOL, tagged=False)
    assert _picked(untagged) == {"skill_gate_semantics", "skill_retry_guards", "skill_mesh_contracts"}
    meta = untagged["solver_metadata"]["competencies_seniority_preference"]
    assert meta["active"] is False and meta["tagged_candidate_rows"] == 0
    assert meta["picks_by_tier"] == {"untagged": 3}
    assert meta["slots_without_executive_pick"] == []
    # Hands-on tags alone change nothing either: hands-on and untagged rows rank alike.
    hands_on_only = [(s, f, a, lbl, "hands_on" if tier == "hands_on" else None) for s, f, a, lbl, tier in _POOL]
    assert [row["skill_id"] for row in _allocate(hands_on_only)["assignments"]] == [
        row["skill_id"] for row in untagged["assignments"]
    ]


def test_an_executive_row_below_the_competitive_floor_gets_no_preference() -> None:
    weak = [(s, f, (4.0 if tier == "executive" else a), lbl, tier) for s, f, a, lbl, tier in _POOL]
    assert 4.0 < COMPETENCIES_COVERAGE_ALIGNMENT_FLOOR * 9.0
    plan = _allocate(weak)
    assert _picked(plan) == {"skill_gate_semantics", "skill_retry_guards", "skill_mesh_contracts"}
    reasons = {f["reason"] for f in plan["solver_metadata"]["competencies_seniority_preference"]["slots_without_executive_pick"]}
    assert reasons == {"no_competitive_executive_row_in_pool"}


def test_a_pool_without_executive_rows_still_fills_every_slot() -> None:
    hands_on_pool = [entry for entry in _POOL if entry[4] != "executive"]
    plan = _allocate(hands_on_pool)
    assert len(_picked(plan)) == 3
    meta = plan["solver_metadata"]["competencies_seniority_preference"]
    assert meta["picks_by_tier"] == {"hands_on": 2, "untagged": 1}
    assert len(meta["slots_without_executive_pick"]) == 3
    assert {f["reason"] for f in meta["slots_without_executive_pick"]} == {"no_competitive_executive_row_in_pool"}


def test_the_meaning_cap_still_ranks_before_seniority() -> None:
    # Two executive terms that mean the same thing: only one fills the section.
    close = {"skill_ai_strategy": ["skill_operating_model"], "skill_operating_model": ["skill_ai_strategy"]}
    plan = _allocate(_POOL, close=close)
    picked = _picked(plan)
    assert len(picked & {"skill_ai_strategy", "skill_operating_model"}) == 1
    assert plan["solver_metadata"]["competencies_meaning_cap"]["relaxed_pairs"] == []


def test_the_preference_is_input_order_independent() -> None:
    assert _picked(_allocate(list(reversed(_POOL)))) == _picked(_allocate(_POOL))
