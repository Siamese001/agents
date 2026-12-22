"""apps-test-model: LAW. The executive summary does not state details other sections own.

The summary is written in parallel with the role sections from role-episode prose that overlaps
across roots. It restated a signature term a Slalom bullet stated ("GraphRAG"), a figure a Unify
bullet was allocated ("35% fewer regulatory findings"), and reworded the locked early-career
bullet ("stochastic capital models ... valuation frameworks for scenario testing"); the
whole-resume overlap check and both coherence judges flagged the echoes. The frozen allocation
decides which section owns each detail; the summary's C0 slice carries that decision as
``detail_ownership``, the prompt names the details and locked sentences, and the X2 gate fails a
draft that states one, naming it so the bounded rewrite can drop it.
"""
from __future__ import annotations

from typing import Any

import pytest

from apps_rg.runtime.c0.allocation.detail_ownership import (
    DETAIL_OWNERSHIP_KEY,
    decide_detail_ownership,
    locked_copy_lines,
)
from apps_rg.runtime.contracts.prompt_validator_vocab_ssot import (
    EXEC_SUMMARY_RESERVED_DETAIL_GATE_ID,
    LOCKED_COPY_MAX_SENTENCE_NGRAM_SHARE,
    LOCKED_COPY_NGRAM_SIZE,
)
from apps_rg.runtime.sections.executive_summary_v2.blind_judge_and_loop import format_x2_failure_feedback
from apps_rg.runtime.sections.executive_summary_v2.prompt_and_generate import build_v2_prompt_messages
from apps_rg.runtime.sections.executive_summary_v2.x2_invariants import evaluate_executive_summary_v2_x2
from apps_rg.runtime.validators.bullet_ngram_overlap_x2 import compute_max_ngram_overlap_multi_reference

_PLAN = {
    "assignments": [
        {
            "section_id": "executive_summary",
            "metric_fingerprint_tokens": ["zero:workstreams escalated"],
            "root_claim_text": "Led 100+ engineers across outcome-led pods with zero workstreams escalated as off track.",
        },
        {
            "section_id": "executive_summary",
            "metric_fingerprint_tokens": ["num:40%"],
            "metric_text": "40% faster regulatory compliance submissions",
            "root_claim_scope": "GraphRAG grounding, BCBS 239-aligned lineage, and 35% fewer regulatory findings.",
        },
        {"section_id": "slalom_bullets", "root_claim_text": "Hybrid GraphRAG retrieval with fail-closed write custody."},
        {"section_id": "unify_bullets", "metric_fingerprint_tokens": ["num:35%"], "metric_text": "35% reduction in regulatory findings"},
        {"section_id": "ibm_bullets", "metric_fingerprint_tokens": ["sig:bcbs 239"], "root_claim_text": "Built BCBS 239-aligned reference architectures."},
    ]
}
# Run 04226dc1aab1: the last sentence reworded the locked early-career bullet (both judges flagged
# it); the first sentence mentions the same background generically.
_RUN26_LOCKED_RESTATEMENT = (
    "Grounds every model decision in early quantitative work building stochastic capital models and "
    "high-performance valuation frameworks for scenario testing and economic capital adequacy."
)
_RUN26_GENERIC_MENTION = (
    "Technology executive who builds agentic AI platforms that enterprises can trust by joining grounded, "
    "policy-routed agent design with regulated model-risk governance and quantitative modeling depth."
)
# Runs 035c57619afc and 71130c8deebd: brief mentions inside longer sentences (3-gram share 0.080, 0.074).
_BRIEF_MENTIONS = (
    "Instituted model-risk controls and automated compliance verification that cut regulatory findings 35% "
    "across banking AI rollouts, backed by early-career work building stochastic capital models and "
    "scenario-testing frameworks.",
    "Combines a quantitative grounding in stochastic capital models and scenario testing with regulated "
    "financial-services AI governance, instituting model-risk controls and automated compliance checks that "
    "cut banking regulatory findings 35%.",
)


def _summary_plan(*, locked: tuple[str, ...] = ()) -> dict[str, Any]:
    return {DETAIL_OWNERSHIP_KEY: decide_detail_ownership(_PLAN, locked_lines=locked)["executive_summary"]}


def _gate(text: str, selected_fact_plan: dict[str, Any] | None) -> dict[str, Any] | None:
    gates = evaluate_executive_summary_v2_x2(
        resume_display_text=text, claim_ledger=[], parsed_output={}, allowed_fact_ids=set(),
        verified_numbers=frozenset(), verified_corpus_lower="", target_company="Northwind", jd_text="",
        selected_fact_plan=selected_fact_plan,
    )
    return next((g for g in gates if g["gate_id"] == EXEC_SUMMARY_RESERVED_DETAIL_GATE_ID), None)


def test_gate_names_each_detail_another_section_owns_for_the_retry() -> None:
    draft = (
        "Architected a governed agent control plane with GraphRAG grounding and BCBS 239-aligned lineage. "
        "Instituted model-risk controls that cut regulatory findings 35% across banking rollouts."
    )
    gate = _gate(draft, _summary_plan())

    assert gate is not None and gate["pass"] is False
    assert gate["observed_value"] == ['"BCBS 239"', '"35% (reduction regulatory findings)"', '"GraphRAG"']
    feedback = format_x2_failure_feedback([gate])
    assert EXEC_SUMMARY_RESERVED_DETAIL_GATE_ID in feedback
    assert all(term in feedback for term in ('"GraphRAG"', '"BCBS 239"', '"35% (reduction regulatory findings)"'))


def test_summary_keeps_its_allocated_details_and_other_percentage_contexts() -> None:
    draft = (
        "Led 100+ engineers across outcome-led pods with zero workstreams escalated as off track. "
        "Delivered 40% faster regulatory compliance submissions and raised partner revenue 35%."
    )

    assert _gate(draft, _summary_plan())["pass"] is True


def test_gate_is_absent_without_an_ownership_payload() -> None:
    assert _gate("GraphRAG grounding.", None) is None
    assert _gate("GraphRAG grounding.", {}) is None
    empty = {DETAIL_OWNERSHIP_KEY: {"section_id": "executive_summary", "reserved_details": [], "locked_copy_sentences": []}}
    assert _gate("GraphRAG grounding.", empty) is None


def test_prompt_names_the_reserved_details_and_locked_sentences() -> None:
    def _user(plan: dict[str, Any]) -> str:
        return build_v2_prompt_messages(
            target_company="Northwind", target_title="CIO", jd_text="", briefing_text="",
            allowed_fact_ids_ordered=["fact_1"], compact_verified_facts=[{"fact_id": "fact_1"}],
            selected_fact_plan=plan,
        )[1]["content"]

    locked = ("Built stochastic capital models and HPC-based valuation frameworks for scenario testing.",)
    plan = {
        **_PLAN,
        "assignments": [*_PLAN["assignments"], {"section_id": "executive_summary", "root_claim_text": "Stochastic capital models for scenario testing."}],
    }
    body = _user({DETAIL_OWNERSHIP_KEY: decide_detail_ownership(plan, locked_lines=locked)["executive_summary"]})

    assert "<DETAILS_OWNED_BY_OTHER_SECTIONS>" in body
    assert all(label in body for label in ('"GraphRAG"', '"BCBS 239"', '"35% (reduction regulatory findings)"'))
    assert f"- {locked[0]}" in body
    assert '"zero workstreams escalated"' not in body
    assert "<DETAILS_OWNED_BY_OTHER_SECTIONS>" not in _user({})


def test_restating_the_locked_early_career_bullet_fails_and_a_generic_mention_passes() -> None:
    lines = locked_copy_lines()
    plan = {"assignments": [{"section_id": "executive_summary", "root_claim_text": "Stochastic capital models and HPC-based valuation frameworks for scenario testing and capital adequacy."}]}
    payload = decide_detail_ownership(plan, locked_lines=lines)["executive_summary"]
    assert len(payload["locked_copy_sentences"]) == 1
    selected = {DETAIL_OWNERSHIP_KEY: payload}

    gate = _gate(f"{_RUN26_GENERIC_MENTION} {_RUN26_LOCKED_RESTATEMENT}", selected)
    assert gate["pass"] is False
    assert '"stochastic capital models and"' in gate["failure_reason"]
    assert _gate(_RUN26_GENERIC_MENTION, selected)["pass"] is True


@pytest.mark.parametrize("sentence", _BRIEF_MENTIONS)
def test_locked_copy_threshold_sits_between_brief_mentions_and_restatements(sentence: str) -> None:
    locked = locked_copy_lines()
    restated = compute_max_ngram_overlap_multi_reference(_RUN26_LOCKED_RESTATEMENT, locked, n=LOCKED_COPY_NGRAM_SIZE)
    brief = compute_max_ngram_overlap_multi_reference(sentence, locked, n=LOCKED_COPY_NGRAM_SIZE)

    assert brief < LOCKED_COPY_MAX_SENTENCE_NGRAM_SHARE <= restated
