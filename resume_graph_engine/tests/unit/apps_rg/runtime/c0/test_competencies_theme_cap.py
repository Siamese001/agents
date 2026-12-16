"""apps-test-model: LAW. One theme never fills more than two Skills slots across the whole section.

Run f2123e9f6f43 gave three Skills terms the same cited fact (fact_slalom_010) in three different
categories, and run 53623f556818 gave three terms one theme word ("escalation") from two facts. The
per-root cap and the one-mechanism check work inside one category, so the solver now prefers, across
the whole competencies section, rows that keep every theme (a cited fact, or a theme word of the
wording the writer is shown) at COMPETENCIES_MAX_TERMS_PER_THEME terms. The cap is a preference
ranked first: when no other row fits a slot the allocation still succeeds and records the theme.
"""
from __future__ import annotations

from collections import Counter
from typing import Any

from apps_rg.runtime.c0.allocation.solver import (
    COMPETENCIES_MAX_TERMS_PER_THEME,
    COMPETENCIES_THEME_KEYS,
    allocate_candidate_sets,
)
from apps_rg.runtime.sections.competency_term_slots import competency_row_theme_words


def _row(slot_id: str, bundle: str, skill: str, *, fact: str, root: str, align: float, label: str = "") -> dict[str, Any]:
    return {
        "candidate_id": f"cand:{slot_id}:{skill}",
        "section_id": "competencies",
        "claim_unit_id": slot_id,
        "competency_bundle_id": bundle,
        "skill_id": skill,
        "skill_label": label or skill.replace("skill_", "").replace("_", " "),
        "fact_id": fact,
        "metric_outcome_id": "",
        "root_id": root,
        "authority_pass": True,
        "proof_strength_raw": 1.0,
        "target_alignment_score": align,
        "path_confidence_raw": 1.0,
        "source_independence_score": 1.0,
        "employer_lane": "lane_a",
        "source_family": "lane_a",
        "graph_path_ids": [f"root:{root}", f"skill:{skill}", f"fact:{fact}"],
        "edge_ids": [f"edge:{root}:{skill}"],
        "citation_refs": [fact],
    }


def _allocate(pool: list[tuple[str, str, str, float, str]], *, bundles: int = 3, per_bundle: int = 1) -> dict[str, Any]:
    slots: list[dict[str, Any]] = []
    candidates: dict[str, list[dict[str, Any]]] = {}
    n = 0
    for b in range(1, bundles + 1):
        for _ in range(per_bundle):
            n += 1
            slot_id = f"competencies:skill:{n:02d}"
            bundle = f"ccb_{b}"
            slots.append({"slot_id": slot_id, "section_id": "competencies", "metric_required": False, "competency_bundle_id": bundle})
            candidates[slot_id] = [
                _row(slot_id, bundle, skill, fact=fact, root=root, align=align, label=label)
                for skill, fact, root, align, label in pool
            ]
    return allocate_candidate_sets(
        candidate_sets=candidates,
        slot_specs=slots,
        graph_digest="g" * 64,
        policy_digest="p" * 64,
        max_fact_reuse=3,
        max_source_family_share=1.0,
    )


def test_three_categories_never_take_three_terms_from_one_fact() -> None:
    # The three strongest skills all cite one fact (max_fact_reuse=3 allows it); a weaker skill
    # citing another fact takes the third place.
    pool = [
        ("skill_route_posture", "fact_shared", "reb_a", 9.0, "Routing posture design"),
        ("skill_handoff_design", "fact_shared", "reb_b", 8.9, "Handoff workflow design"),
        ("skill_approval_flows", "fact_shared", "reb_c", 8.8, "Approval flow controls"),
        ("skill_platform_strategy", "fact_other", "reb_d", 6.0, "Platform strategy planning"),
    ]
    plan = _allocate(pool)
    facts = Counter(row["fact_id"] for row in plan["assignments"])
    assert facts == {"fact_shared": COMPETENCIES_MAX_TERMS_PER_THEME, "fact_other": 1}
    cap = plan["solver_metadata"]["competencies_theme_cap"]
    assert cap["max_terms_per_theme"] == COMPETENCIES_MAX_TERMS_PER_THEME == 2
    assert cap["theme_keys"] == COMPETENCIES_THEME_KEYS
    assert cap["relaxed_themes"] == {}


def test_a_theme_word_shared_across_facts_is_capped_too() -> None:
    # Three skills from three facts whose wording shares the theme word "escalation".
    pool = [
        ("skill_risk_routing", "fact_1", "reb_a", 9.0, "Risk routing with escalation"),
        ("skill_review_escalation", "fact_2", "reb_b", 8.9, "Review escalation architecture"),
        ("skill_confidence_escalation", "fact_3", "reb_c", 8.8, "Confidence escalation thresholds"),
        ("skill_retrieval_design", "fact_4", "reb_d", 6.0, "Hybrid retrieval design"),
    ]
    plan = _allocate(pool)
    picks = {row["skill_id"] for row in plan["assignments"]}
    assert picks == {"skill_risk_routing", "skill_review_escalation", "skill_retrieval_design"}


def test_the_cap_gives_way_when_no_other_row_fits() -> None:
    pool = [
        ("skill_route_posture", "fact_shared", "reb_a", 9.0, "Routing posture design"),
        ("skill_handoff_design", "fact_shared", "reb_b", 8.9, "Handoff workflow design"),
        ("skill_approval_flows", "fact_shared", "reb_c", 8.8, "Approval flow controls"),
    ]
    plan = _allocate(pool)
    assert len(plan["assignments"]) == 3
    assert plan["solver_metadata"]["competencies_theme_cap"]["relaxed_themes"] == {"fact:fact_shared": 3}


def test_the_cap_is_input_order_independent() -> None:
    pool = [
        ("skill_route_posture", "fact_shared", "reb_a", 9.0, "Routing posture design"),
        ("skill_handoff_design", "fact_shared", "reb_b", 8.9, "Handoff workflow design"),
        ("skill_approval_flows", "fact_shared", "reb_c", 8.8, "Approval flow controls"),
        ("skill_platform_strategy", "fact_other", "reb_d", 6.0, "Platform strategy planning"),
    ]
    baseline = [(row["claim_unit_id"], row["skill_id"]) for row in _allocate(pool)["assignments"]]
    assert [(row["claim_unit_id"], row["skill_id"]) for row in _allocate(list(reversed(pool)))["assignments"]] == baseline


def test_field_words_many_graph_skills_use_are_not_themes() -> None:
    # "data" and "cloud" name fields (many graph skills use them); "escalation" names a theme.
    words = competency_row_theme_words({"skill_label": "Cloud data escalation design"})
    assert "escalation" in words
    assert not words & {"data", "cloud"}
