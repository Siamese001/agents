"""apps-test-model: LAW. Executive-summary X2 retry feedback names what failed and the verified values.

With only a gate id the retry could not tell that "100+ engineers" / "$20M+" were rounded
restatements of verified "105" / "$25M+", so it fixed one check and broke another.
"""
from __future__ import annotations

from apps_rg.runtime.sections.executive_summary_v2.blind_judge_and_loop import format_x2_failure_feedback

_PLAN = {
    "allocation_assignments": [
        {"section_id": "executive_summary", "metric_text": "105 software engineers and data leaders"},
        {"section_id": "executive_summary", "metric_text": "35% reduction in regulatory findings"},
        {"section_id": "slalom_bullets", "metric_text": "3,500+ governed entities"},
    ]
}


def test_binding_failure_lists_observed_reason_and_verified_surfaces() -> None:
    gates = [{
        "gate_id": "x2_resume_graph_claim_binding",
        "failure_reason": "resume_graph_claim_binding_failed",
        "observed_value": {"failure_reasons": ["claim_2:rendered_metric_exact_value_unit_binding_failed"]},
        "threshold": "every claim bound",
    }]
    text = format_x2_failure_feedback(gates, selected_fact_plan=_PLAN)
    assert "claim_2:rendered_metric_exact_value_unit_binding_failed" in text
    assert "105 software engineers and data leaders" in text
    assert "35% reduction in regulatory findings" in text
    assert "3,500+ governed entities" not in text  # another section's metric is not offered
    assert "sanctioned one-significant-digit 'N+' floor" in text
    # Minimal revision, not a from-scratch rewrite that re-breaks already-passing checks.
    assert "fix ONLY these checks" in text and "rewrite from scratch" not in text


def test_other_gates_carry_observed_detail_without_metric_block() -> None:
    gates = [{"gate_id": "x2_v2_no_inanimate_subject_openers", "failure_reason": "opener", "observed_value": ["The platform"], "threshold": 0}]
    text = format_x2_failure_feedback(gates)
    assert "observed: ['The platform']" in text
    assert "Verified metric surfaces" not in text
