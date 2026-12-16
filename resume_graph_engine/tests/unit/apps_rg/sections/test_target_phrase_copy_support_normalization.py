"""A job-description or briefing phrase the cited evidence states is not an unsupported lift.

``has_jd_phrase_copy`` reads a term and the target text as tokens split on hyphens, so the phrase it
reports for "human-in-the-loop" is "human in the loop". The competencies and headline gates then
looked that phrase up in the raw proof text, where the fact spells it "human-in-the-loop", so a
target phrase the candidate's own fact states could never count as supported. Runs 31 and 32 sent
"Human-in-the-loop escalation architecture ..." back on ``x2_no_briefing_only_skills`` although
fact_slalom_010 states "Bayesian human-in-the-loop (HITL) escalation".

The evidence side is now read the same way as the phrase. A lift the evidence does not state is still
rejected: run 35's "Governed multi-agent orchestration with deterministic routing" copies the briefing's
"multi-agent orchestration with deterministic", and its cited fact says "multi-agent runtime".
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from apps_rg.runtime.c0.c0_fact_anchor import _CANDIDATE_FACT_LEDGER_FILE
from apps_rg.runtime.validators.competencies_x2 import competency_unit_gate_failures
from apps_rg.runtime.validators.exec_summary_x2.surface_checks import (
    copied_phrase_stated_in,
    has_jd_phrase_copy,
    phrase_copy_token_text,
)
from apps_rg.runtime.validators.headline_x2 import run_headline_x2_gates

REPO_ROOT = Path(__file__).resolve().parents[5]
FACT_LEDGER = REPO_ROOT / "resume_graph_engine/artifacts/apps_rg/fact_inventory" / _CANDIDATE_FACT_LEDGER_FILE

# Briefing guidance of the kind runs 31 and 32 carried (targeting only, never proof).
BRIEFING = (
    "Production agent control planes: emphasize versioned workflow orchestration, human-in-the-loop "
    "approval gates, reasoning audit trails, and rigorous evaluation harnesses."
)
RUN35_BRIEFING = (
    "Production multi-agent orchestration with deterministic human approval gates, auditability, and "
    "self-improving workflow loops."
)
TARGET_PHRASE_GATES = {"x2_no_briefing_only_skills", "x2_no_jd_only_skills", "x2_competency_jd_mirroring_within_limit"}


def _fact_claim(fact_id: str) -> str:
    doc = json.loads(FACT_LEDGER.read_text(encoding="utf-8"))
    for row in doc.get("candidate_facts") or []:
        if str(row.get("candidate_fact_id") or row.get("fact_id")) == fact_id:
            return str(row["claim_text"])
    raise AssertionError(f"{fact_id} missing from {FACT_LEDGER.name}")


def _unit_target_phrase_failures(term: str, fact_id: str, *, briefing: str, jd: str = "") -> list[dict[str, str]]:
    competencies: list[dict[str, Any]] = [
        {
            "category": "AI Governance & Risk",
            "terms": [
                {
                    "text": term,
                    "source_fact_id": fact_id,
                    "source_fact_ids": [fact_id],
                    "allocation_claim_unit_id": "competencies:skill:06",
                }
            ],
        }
    ]
    failures = competency_unit_gate_failures(
        competencies,
        proof_pool_metadata=None,
        c0_proof_blob=_fact_claim(fact_id),
        jd_text=jd,
        briefing_text=briefing,
        evidence_text_by_id={},
    )
    return [row for row in failures.get("competencies:skill:06", []) if row["gate_id"] in TARGET_PHRASE_GATES]


def test_fact_slalom_010_states_human_in_the_loop() -> None:
    assert "human-in-the-loop" in _fact_claim("fact_slalom_010").lower()


def test_the_copy_detector_reports_a_hyphenated_phrase_with_its_hyphens_as_spaces() -> None:
    term = "Human-in-the-loop escalation architecture for governance workflows"
    assert has_jd_phrase_copy(term, BRIEFING, max_words=3) == (True, "human in the loop")


@pytest.mark.parametrize(
    "term",
    [
        "Human-in-the-loop escalation architecture for governance workflows",
        "Human-in-the-loop escalation architecture for governance",
    ],
)
def test_a_briefing_phrase_the_cited_fact_states_is_not_briefing_only(term: str) -> None:
    assert _unit_target_phrase_failures(term, "fact_slalom_010", briefing=BRIEFING) == []


def test_a_jd_phrase_the_cited_fact_states_is_not_jd_only() -> None:
    term = "Human-in-the-loop escalation architecture for governance workflows"
    assert _unit_target_phrase_failures(term, "fact_slalom_010", briefing="", jd=BRIEFING) == []


def test_a_briefing_lift_the_cited_fact_does_not_state_is_still_rejected() -> None:
    rows = _unit_target_phrase_failures(
        "Governed multi-agent orchestration with deterministic routing", "fact_slalom_001", briefing=RUN35_BRIEFING
    )
    assert [r["gate_id"] for r in rows if r["gate_id"] == "x2_no_briefing_only_skills"] == ["x2_no_briefing_only_skills"]
    assert "multi agent orchestration with" in rows[0]["detail"]


def test_evidence_is_read_with_the_same_tokens_as_the_phrase() -> None:
    evidence = _fact_claim("fact_slalom_010")
    assert phrase_copy_token_text("Bayesian human-in-the-loop (HITL)") == "bayesian human in the loop hitl"
    assert copied_phrase_stated_in("human in the loop", evidence)
    assert copied_phrase_stated_in("human in the loop", evidence.lower())
    assert not copied_phrase_stated_in("human in the loop approval", evidence)
    assert not copied_phrase_stated_in("human in the loop", "")


def _headline_jd_gate(headline: str, jd: str, evidence: str) -> Any:
    gates = run_headline_x2_gates(
        headline_line=headline,
        parsed_output={"headline": headline},
        claim_ledger=[],
        jd_text=jd,
        target_company="",
        resume_support_blob=evidence,
        employer_names_lower=[],
        allowed_fact_ids=set(),
        runtime_generation_status="REAL_LLM",
    )
    return next(g for g in gates if g.gate_id == "x2_no_jd_only_claims")


def test_headline_jd_phrase_the_evidence_states_is_not_jd_only() -> None:
    headline = "Enterprise AI Platform Leader | Bayesian Human-in-the-Loop Escalation | Agentic Platforms | Model Risk"
    jd = "Wanted: a leader with Bayesian human-in-the-loop escalation experience for regulated agent platforms."
    gate = _headline_jd_gate(headline, jd, _fact_claim("fact_slalom_010"))
    assert gate.observed_value == "bayesian human in the loop"
    assert gate.pass_ is True, gate


def test_headline_jd_phrase_the_evidence_lacks_is_still_jd_only() -> None:
    headline = "Enterprise AI Platform Leader | Bayesian Human-in-the-Loop Escalation | Agentic Platforms | Model Risk"
    jd = "Wanted: a leader with Bayesian human-in-the-loop escalation experience for regulated agent platforms."
    gate = _headline_jd_gate(headline, jd, _fact_claim("fact_slalom_001"))
    assert gate.pass_ is False, gate
