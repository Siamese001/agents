"""apps-test-model: LAW. Skills terms are executive capabilities, not one platform's internal mechanics.

Run 53623f556818 filled executive Skills slots with "runtime proof bundle lineage", "gate verdict
contracts" and an operator-held internal skill. Three producer-side fixes, all read from structured
graph data: a skill the operator holds out of external claims (``operator_hold_mode``) is never a
competencies candidate; competencies alignment carries an altitude factor from how many role
episodes exercise the skill; and JD requirement coverage scores the skill's own wording (see
``test_jd_requirement_coverage``), not its parent fact's evidence cluster.
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from apps_rg.fact_inventory.skills_graph.constants import OPERATOR_HOLD_MODES
from apps_rg.fact_inventory.skills_graph.graph_builder import _skill_external_eligible
from apps_rg.runtime.c0 import c0_perf_sync_helpers
from apps_rg.runtime.c0.c0_perf_sync_helpers import (
    COMPETENCIES_BREADTH_FACTOR_FLOOR,
    COMPETENCIES_BREADTH_FULL_ENGAGEMENTS,
    competencies_skill_breadth_factor,
    compute_candidate_alignment_and_independence,
)
from apps_rg.runtime.sections import competency_capability_evidence, competency_term_slots, role_episode_bundle_registry
from apps_rg.runtime.sections.competency_capability_evidence import is_held_internal_competency_skill_id


def test_operator_held_skills_are_not_competencies_skills(monkeypatch: pytest.MonkeyPatch) -> None:
    graph = {
        "skill_rows": [
            {"skill_id": "skill_internal_gate", "activation_status": "ACTIVE", "operator_hold_mode": "INTERNAL_ONLY"},
            {"skill_id": "skill_portfolio_piece", "activation_status": "ACTIVE", "operator_hold_mode": "portfolio_only"},
            {"skill_id": "skill_retired", "activation_status": "ACTIVE", "operator_hold_mode": "RETIRED"},
            {"skill_id": "skill_public", "activation_status": "ACTIVE_CONFIRMED", "operator_hold_mode": ""},
            {"skill_id": "skill_inactive", "activation_status": "RETIRED", "operator_hold_mode": ""},
        ]
    }
    monkeypatch.setattr(competency_capability_evidence, "load_augmented_skills_graph", lambda *a, **k: graph)
    competency_capability_evidence.operator_held_skill_ids.cache_clear()
    try:
        assert {sid for sid in ("skill_internal_gate", "skill_portfolio_piece", "skill_retired", "skill_public", "skill_inactive")
                if is_held_internal_competency_skill_id(sid)} == {"skill_internal_gate", "skill_portfolio_piece", "skill_retired", "skill_inactive"}
    finally:
        competency_capability_evidence.operator_held_skill_ids.cache_clear()


def test_the_graph_builder_and_the_competencies_lane_share_one_hold_list() -> None:
    assert OPERATOR_HOLD_MODES == frozenset({"INTERNAL_ONLY", "PORTFOLIO_ONLY", "RETIRED"})
    for mode in OPERATOR_HOLD_MODES:
        assert _skill_external_eligible({"skill_id": "skill_x", "operator_hold_mode": mode}, has_fact_link=True) is False


def test_engagement_breadth_counts_active_role_episodes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    (tmp_path / "a_role_episode_bundles.json").write_text(
        json.dumps(
            {
                "bundles": [
                    {"activation_status": "ACTIVE_CONFIRMED", "graph_skill_node_ids": ["skill_broad", "skill_narrow", "skill_broad"]},
                    {"activation_status": "ACTIVE", "graph_skill_node_ids": ["skill_broad"]},
                    {"activation_status": "DRAFT", "graph_skill_node_ids": ["skill_narrow"]},
                ]
            }
        ),
        encoding="utf-8",
    )
    (tmp_path / "b_role_episode_bundles.json").write_text(
        json.dumps({"bundles": [{"activation_status": "ACTIVE_CONFIRMED", "graph_skill_node_ids": ["skill_broad"]}]}),
        encoding="utf-8",
    )
    monkeypatch.setattr(role_episode_bundle_registry, "ROLE_EPISODE_BUNDLE_DIR", tmp_path)
    competency_term_slots._skill_engagement_counts.cache_clear()
    try:
        assert competency_term_slots.skill_engagement_count("skill_broad") == 3
        assert competency_term_slots.skill_engagement_count("skill_narrow") == 1
        assert competency_term_slots.skill_engagement_count("skill_absent") == 0
        assert competencies_skill_breadth_factor("skill_broad") == 1.0
        assert competencies_skill_breadth_factor("skill_narrow") == pytest.approx(
            COMPETENCIES_BREADTH_FACTOR_FLOOR + (1 - COMPETENCIES_BREADTH_FACTOR_FLOOR) / COMPETENCIES_BREADTH_FULL_ENGAGEMENTS
        )
        assert competencies_skill_breadth_factor("skill_absent") == COMPETENCIES_BREADTH_FACTOR_FLOOR
    finally:
        competency_term_slots._skill_engagement_counts.cache_clear()


def _alignment(skill_id: str, section_id: str) -> float:
    _, align, _ = compute_candidate_alignment_and_independence(
        root={"root_id": "reb_x", "target_alignment_score": 2.0},
        skill={"candidate_id": skill_id, "skill_id": skill_id, "target_alignment_score": 2.0, "proof_strength_raw": 1.0},
        metric=None,
        root_weight=1.0,
        citation_refs=[],
        skill_sources=[],
        sec_plan={"section_id": section_id},
    )
    return align


def test_competencies_alignment_ranks_a_broad_capability_over_a_one_engagement_mechanism(monkeypatch: pytest.MonkeyPatch) -> None:
    counts = {"skill_capability": 4, "skill_mechanism": 1}
    monkeypatch.setattr(competency_term_slots, "skill_engagement_count", lambda sid: counts.get(sid, 0))
    monkeypatch.setattr(c0_perf_sync_helpers, "competencies_track_factor", lambda plan, sid: 1.0)
    broad, narrow = _alignment("skill_capability", "competencies"), _alignment("skill_mechanism", "competencies")
    assert narrow < broad
    assert narrow / broad == pytest.approx(competencies_skill_breadth_factor("skill_mechanism"), rel=1e-3)
    # Only the competencies section reads altitude.
    assert _alignment("skill_capability", "headline") == _alignment("skill_mechanism", "headline")
