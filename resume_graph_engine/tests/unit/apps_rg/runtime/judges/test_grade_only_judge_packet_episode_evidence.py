"""Judges grade bullets against the same episode evidence the writer was bound to."""

from __future__ import annotations

from apps_rg.runtime.judges.grade_only_judge_packet import (
    build_grade_only_judge_packet,
    render_judge_prompt_from_packet,
)
from apps_rg.runtime.sections.role_episode_bundle_registry import find_role_episode_bundle


def _packet(rows: list[dict]) -> dict:
    return build_grade_only_judge_packet(
        section_id="ibm_bullets",
        candidate_output={
            "bullets": [
                {
                    "bullet_id": "bul_ibm_004",
                    "bullet_text": "Owned quota-aligned solution leadership by tying sales forecasting frameworks and CRM data to solution validation.",
                }
            ]
        },
        section_rubric="CHECKS:\n- episode_fact_grounding: grounded?",
        rubric_ref="test",
        allowed_fact_packet=rows,
    )


def test_judge_fact_rows_carry_the_bound_skill_phrases_and_scope_the_writer_was_given() -> None:
    """The last run's IBM judge called "CRM data" a hallucinated fact: the writer took it verbatim from the
    slot's bound sales-forecasting skill, but the judge's fact row named only the skill ID."""
    bundle_id = "reb_ibm_revenue_sales_target_execution"
    bundle = find_role_episode_bundle(bundle_id)
    assert bundle is not None
    packet = _packet(
        [
            {"fact_id": "bul_ibm_004", "claim_text": "Owned quota-aligned solution leadership", "role_episode_bundle_id": bundle_id},
            {"fact_id": "exp_ibm_001", "kind": "employment_header", "employer": "IBM"},
        ]
    )
    rows = packet["allowed_fact_packet"]
    ev = rows[0]["episode_evidence"]
    assert "CRM data" in ev["bound_skill_phrases"]["skill_revops_sales_forecasting_frameworks"]
    assert ev["architecture_scope_signals"] == list(bundle["architecture_scope_signals"])
    assert "episode_evidence" not in rows[1]
    prompt = render_judge_prompt_from_packet(packet)
    assert "CRM data" in prompt.split("ALLOWED_FACT_PACKET:", 1)[1]


def test_rows_without_a_known_bundle_are_left_as_they_were() -> None:
    rows = [{"fact_id": "f1", "claim_text": "x", "role_episode_bundle_id": "reb_does_not_exist"}, {"fact_id": "f2"}]
    assert _packet(rows)["allowed_fact_packet"] == rows
    assert _packet([{"fact_id": "f2"}])["allowed_fact_packet"] == [{"fact_id": "f2"}]
