"""apps-test-model: LAW. The executive summary does not restate signature terms other sections own.

The summary restated its role episode's claim ("BCBS 239-aligned risk-data aggregation") while an
IBM bullet was allocated a metric naming "BCBS 239"; the cross-section overlap engine allows each
signature term once per resume and blocked the assembled resume. Summary and bullet lanes run in
parallel, so ownership comes from the frozen allocation's ``sig:`` fingerprint tokens, carried to
the summary in its C0 slice as ``reserved_signature_terms``.
"""
from __future__ import annotations

from apps_rg.runtime.c0.allocation.section_slicer import overlap_peer_signature_terms
from apps_rg.runtime.contracts.prompt_validator_vocab_ssot import EXEC_SUMMARY_RESERVED_SIGNATURE_GATE_ID
from apps_rg.runtime.sections.executive_summary_v2.blind_judge_and_loop import format_x2_failure_feedback
from apps_rg.runtime.sections.executive_summary_v2.prompt_and_generate import build_v2_prompt_messages
from apps_rg.runtime.sections.executive_summary_v2.x2_invariants import evaluate_executive_summary_v2_x2

_PLAN = {
    "assignments": [
        {"section_id": "ibm_bullets", "metric_fingerprint_tokens": ["sig:bcbs 239", "num:99.9%"]},
        {"section_id": "slalom_narrative", "metric_fingerprint_tokens": ["sig:maximo"]},
        {"section_id": "competencies", "metric_fingerprint_tokens": ["sig:ccar"]},
        {"section_id": "executive_summary", "metric_fingerprint_tokens": ["sig:maximo", "zero:red escalations"]},
    ]
}
_SUMMARY = (
    "Leads enterprise engineering and data organizations that scale governed AI across regulated banking. "
    "Directed 100+ software engineers and data leaders across outcome-led delivery pods. "
    "Architected enterprise risk operating models with BCBS 239-aligned data-lineage controls."
)


def _gates(reserved: list[str] | None) -> dict[str, dict]:
    plan = {"reserved_signature_terms": reserved} if reserved is not None else {}
    gates = evaluate_executive_summary_v2_x2(
        resume_display_text=_SUMMARY, claim_ledger=[], parsed_output={}, allowed_fact_ids=set(),
        verified_numbers=frozenset(), verified_corpus_lower="", target_company="Northwind", jd_text="",
        selected_fact_plan=plan,
    )
    return {g["gate_id"]: g for g in gates}


def test_reserved_terms_are_peer_bullet_and_narrative_terms_minus_the_summarys_own() -> None:
    # Competencies/headline are not overlap-engine units; the summary keeps terms it was allocated.
    assert overlap_peer_signature_terms(_PLAN, section_id="executive_summary") == ["bcbs 239"]
    assert overlap_peer_signature_terms({}, section_id="executive_summary") == []


def test_gate_fails_on_a_reserved_term_and_names_it_for_the_retry() -> None:
    gate = _gates(["bcbs 239"])[EXEC_SUMMARY_RESERVED_SIGNATURE_GATE_ID]

    assert gate["pass"] is False
    assert gate["observed_value"] == ["bcbs 239"]
    feedback = format_x2_failure_feedback([gate])
    assert EXEC_SUMMARY_RESERVED_SIGNATURE_GATE_ID in feedback and "bcbs 239" in feedback


def test_gate_is_absent_without_reserved_terms_and_passes_when_unused() -> None:
    assert EXEC_SUMMARY_RESERVED_SIGNATURE_GATE_ID not in _gates(None)
    assert EXEC_SUMMARY_RESERVED_SIGNATURE_GATE_ID not in _gates([])
    assert _gates(["maximo"])[EXEC_SUMMARY_RESERVED_SIGNATURE_GATE_ID]["pass"] is True


def test_prompt_lists_terms_owned_by_other_sections() -> None:
    def _user(reserved: list[str]) -> str:
        return build_v2_prompt_messages(
            target_company="Northwind", target_title="CIO", jd_text="", briefing_text="",
            allowed_fact_ids_ordered=["fact_1"], compact_verified_facts=[{"fact_id": "fact_1"}],
            selected_fact_plan={"reserved_signature_terms": reserved},
        )[1]["content"]

    assert "<TERMS_OWNED_BY_OTHER_SECTIONS>" in _user(["bcbs 239"]) and '"bcbs 239"' in _user(["bcbs 239"])
    assert "<TERMS_OWNED_BY_OTHER_SECTIONS>" not in _user([])
