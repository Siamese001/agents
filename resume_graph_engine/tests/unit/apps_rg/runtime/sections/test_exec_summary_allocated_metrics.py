"""The executive summary cites only the metrics a whole-resume allocation gave it."""
from __future__ import annotations

from typing import Any

from apps_rg.runtime.sections.executive_summary_v2.evidence_firewall import verify_and_compact_fact_slice

_FACT_ID = "reb_unify_regulated_enterprise_ai_governance"
_SUMMARY_METRIC = "metric_unify_compliance_submission_acceleration_40pct"
_BULLET_METRIC = "metric_unify_banking_regulatory_findings_reduction_35pct"


def _fact(metric_outcome_ids: list[str]) -> dict[str, Any]:
    return {
        "fact_id": _FACT_ID,
        "employer": "Unify Consulting",
        "claim_text": "Established regulated financial-services AI governance, model-risk controls, and automated compliance verification workflows",
        "metric_outcome_ids": metric_outcome_ids,
        "allowed_graph_evidence_ids": [_FACT_ID, _SUMMARY_METRIC, _BULLET_METRIC],
    }


def test_summary_does_not_offer_a_metric_the_allocation_gave_another_section() -> None:
    plan = {
        "global_uniqueness_claimed": True,
        "selected_metrics": [_SUMMARY_METRIC],
        "allocation_assignments": [{"section_id": "executive_summary", "fact_id": _FACT_ID, "metric_outcome_id": _SUMMARY_METRIC}],
        "facts": [_fact([_SUMMARY_METRIC])],
    }
    rows, verified_numbers, _ = verify_and_compact_fact_slice(plan, {_FACT_ID, _SUMMARY_METRIC}, {"facts": {}})
    metrics = " ".join(rows[0]["verified_metrics"])
    assert "40%" in metrics and "35%" not in metrics
    assert "40%" in verified_numbers and "35%" not in verified_numbers


def test_summary_without_a_whole_resume_allocation_still_hydrates_the_bundle_metrics() -> None:
    rows, verified_numbers, _ = verify_and_compact_fact_slice({"facts": [_fact([])]}, {_FACT_ID}, {"facts": {}})
    metrics = " ".join(rows[0]["verified_metrics"])
    assert "40%" in metrics and "35%" in metrics
    assert "35%" in verified_numbers
