"""Resume tuning queries must read like one job-description requirement, not a reworded resume claim."""

from __future__ import annotations

from ops_scripts.build_qrels_benchmark import (
    _CORPUS_FIRST_SPECS,
    _NEGATIVE_PROBES,
    audit_resume_jd_query_clarity,
)

_BAYESIAN_TARGET = (
    "[Claim] Graph evidence supports 99% policy-gate auditability and full abstention precision via "
    "confidence-calibrated Bayesian human-in-the-loop (HITL) escalation."
)


def _spec(query_text: str, *, partition: str = "calibration", gt: str = _BAYESIAN_TARGET) -> dict[str, object]:
    return {
        "query_id": "q_x",
        "surface": "resume_graph_engine",
        "partition": partition,
        "query_text": query_text,
        "ground_truth_summary": gt,
    }


def test_reworded_resume_claim_is_rejected_on_every_axis() -> None:
    bad = (
        "How did confidence-calibrated Bayesian human-in-the-loop escalation deliver policy-gate "
        "auditability and full abstention precision at Slalom?"
    )
    issues = audit_resume_jd_query_clarity([_spec(bad)])
    joined = " | ".join(issues)
    assert "phrased as a question" in joined
    assert "'Slalom'" in joined
    assert "copies a 6-token run" in joined


def test_word_count_bounds() -> None:
    long_bullet = "Design and operate governed enterprise platforms spanning data, models, agents, retrieval, evaluation, release gates, telemetry and budgets"
    assert any("words" in i for i in audit_resume_jd_query_clarity([_spec(long_bullet)]))
    assert any("words" in i for i in audit_resume_jd_query_clarity([_spec("Hedging")]))


def test_jd_requirement_bullet_passes() -> None:
    good = "Escalate low-confidence AI decisions to human reviewers with an auditable trail"
    assert audit_resume_jd_query_clarity([_spec(good)]) == []


def test_candidate_reference_and_ing_employer_are_rejected() -> None:
    assert audit_resume_jd_query_clarity([_spec("Statutory reserving work the candidate did for annuities")])
    assert audit_resume_jd_query_clarity([_spec("Annuity reserving models built at ING for regulators")])
    assert audit_resume_jd_query_clarity([_spec("Pricing and reserving for annuity products")]) == []


def test_sealed_holdout_and_other_surfaces_are_exempt() -> None:
    bad = "How did Slalom do it?"
    assert audit_resume_jd_query_clarity([_spec(bad, partition="final_holdout")]) == []
    assert audit_resume_jd_query_clarity([{**_spec(bad), "surface": "outreach_engine"}]) == []


def test_live_resume_tuning_table_is_clean() -> None:
    specs = [
        {"query_id": qid, "surface": surf, "partition": part, "query_text": qtxt, "ground_truth_summary": ""}
        for qid, _tid, part, surf, _tier, _style, _uid, qtxt in _CORPUS_FIRST_SPECS
    ] + [
        {"query_id": qid, "surface": surf, "partition": part, "query_text": qtxt, "ground_truth_summary": ""}
        for qid, _tid, part, surf, qtxt in _NEGATIVE_PROBES
    ]
    assert sum(1 for s in specs if s["surface"] == "resume_graph_engine" and s["partition"] != "final_holdout") == 58
    assert audit_resume_jd_query_clarity(specs) == []
