"""Contract tests for Gemini/OpenAI X1D packet and transport parity."""

from __future__ import annotations

import json
from pathlib import Path

from apps_rg.runtime.judges.executive_summary_judge_packet import (
    GRAPH_ONLY_GRADE_ONLY_RUBRIC,
    SRFS_GRADE_ONLY_RUBRIC,
    judge_contract_hash,
    reconcile_grade_only_judge_result,
    write_executive_summary_judge_packet,
)
from apps_rg.runtime.judges.executive_summary_x1d import _make_model_backed_output
from apps_rg.runtime.sections.executive_summary_x1d_judge_contract import (
    audit_active_graph_rubric_x2_supremacy,
    audit_executive_summary_x1d_judge_coherence,
    audit_identical_judge_json_same_pass_all_providers,
    build_brown_brown_six_sentence_packet,
)

def _violation_codes(violations: list) -> list[str]:
    return [getattr(v, "code", getattr(v, "kind", "")) for v in violations]


# --- Would-have-caught: rubric / packet instruction conflict -----------------


def test_graph_rubric_includes_x2_supremacy_dim8_like_srfs() -> None:
    """The blind summary rubric asks every Judge v3 check and never mentions the X2 gate results."""
    assert "deterministic_gate_summary" not in SRFS_GRADE_ONLY_RUBRIC.lower()
    violations = audit_active_graph_rubric_x2_supremacy()
    assert violations == [], _violation_codes(violations)


def test_canonical_contract_hash_stable_for_same_packet() -> None:
    packet_a = build_brown_brown_six_sentence_packet()
    packet_b = build_brown_brown_six_sentence_packet()
    assert judge_contract_hash(packet_a) == judge_contract_hash(packet_b)


def test_written_judge_packet_is_blind_to_gate_results(tmp_path: Path) -> None:
    packet = build_brown_brown_six_sentence_packet()
    path = tmp_path / "executive_summary_judge_packet.json"
    write_executive_summary_judge_packet(path, packet)
    body = json.loads(path.read_text(encoding="utf-8"))
    assert "deterministic_gate_summary" not in body
    assert body["judge_task"] == "GRADE_ONLY"
    assert judge_contract_hash(body) == judge_contract_hash(packet)


def test_judge_verdict_is_never_coerced_by_gate_results() -> None:
    body = {"score_scale": "0_to_5", "score": 3.2, "pass": False, "findings": ["Weak synthesis."]}
    gates = {"x2_exec_summary_sentence_band": {"pass": True, "detail": "ok"}}
    for section_id in ("executive_summary", "headline"):
        assert reconcile_grade_only_judge_result(body, gates, section_id=section_id) == body


# --- Sanity: pass math is provider-neutral for identical JSON ----------------


def test_identical_judge_json_same_pass_all_providers() -> None:
    violations = audit_identical_judge_json_same_pass_all_providers()
    assert violations == []


def test_make_model_backed_output_parity_explicit() -> None:
    body = {
        "score_scale": "0_to_5",
        "score": 3.5,
        "threshold": 4.0,
        "pass": False,
        "decisive_failure": False,
        "findings": ["metric stack"],
        "cited_sentence_indexes": [2],
        "remediation_suggestions": [],
    }
    gate_summary = {"x2_exec_summary_no_credential_dump": {"pass": True, "detail": "ok"}}
    statuses = {}
    for key in ("slot1_judge", "openai_chatgpt"):
        out = _make_model_backed_output(
            key, "h", "m", dict(body), deterministic_gate_summary=gate_summary
        )
        statuses[key] = (out.provider_status, out.normalized_score, out.pass_)
    assert statuses["slot1_judge"] == statuses["openai_chatgpt"]


# --- CI-shaped aggregate (feeds drift gate when wired) -----------------------


def test_executive_summary_x1d_judge_coherence_aggregate() -> None:
    violations = audit_executive_summary_x1d_judge_coherence()
    assert violations == [], "\n".join(f"[{v.kind}] {v.detail}" for v in violations)


def test_active_rubric_is_graph_only() -> None:
    packet = build_brown_brown_six_sentence_packet()
    assert packet["section_rubric"] == GRAPH_ONLY_GRADE_ONLY_RUBRIC


def test_display_override_parity_synthesis() -> None:
    from apps_rg.runtime.judges.executive_summary_judge_packet import (
        build_executive_summary_judge_packet,
    )
    from apps_rg.runtime.sections.executive_summary_synthesis_contract import (
        FACT_C0_DISPLAY_OVERRIDES,
        FSA_CREDENTIAL_FACT_ID,
    )

    override_fid = FSA_CREDENTIAL_FACT_ID
    expected_override = FACT_C0_DISPLAY_OVERRIDES[override_fid]

    def _packet(facts: list[dict]) -> dict:
        return build_executive_summary_judge_packet(
            resume_display_text="Sentence one. Sentence two. Sentence three. Sentence four.",
            claim_ledger=[
                {
                    "sentence_index": 1,
                    "claim_text": "Built enterprise platform.",
                    "source_fact_ids": [override_fid],
                }
            ],
            allowed_fact_packet=facts,
            allowed_fact_ids={override_fid},
            target_title="VP of Engineering",
            target_company="Acme Corp",
            jd_text="Job description",
            briefing_text="Briefing",
        )

    gate_id = "x2_executive_summary_judge_packet_display_override_parity"
    packet = _packet([{"fact_id": override_fid, "claim_text": "Actuarial credential."}])
    assert packet["allowed_fact_packet"][0]["display_override_text"] == expected_override
    assert packet["deterministic_gate_summary"][gate_id]["pass"] is True
    # A cited fact the judge was never shown is reported, not quietly added to the proof.
    assert _packet([])["deterministic_gate_summary"][gate_id]["pass"] is False


def test_regulated_banking_targets_allow_bcbs_239_while_ai_native_targets_reject() -> None:
    from apps_rg.runtime.sections.executive_summary_v2.x2_invariants import (
        evaluate_executive_summary_v2_x2,
    )
    from apps_rg.runtime.validators.allocation_jd_alignment_gate import (
        check_allocation_jd_alignment_gate,
        is_regulated_finance_or_insurance_target,
    )

    banking_prose = (
        "Enterprise AI and cloud platform executive taking agentic systems into production. "
        "Architected a multi-layer agentic AI control plane with deterministic route policy and GraphRAG grounding. "
        "Led AWS modernization for regulated banking workloads with BCBS 239-aligned reference architectures."
    )
    assert (
        is_regulated_finance_or_insurance_target(
            target_role="Head of Forward Deployed Engineering",
            jd_text="Deploy production agentic AI across commercial banking, wealth management, and regulated financial services.",
            briefing_text="Top-10 U.S. commercial bank.",
        )
        is True
    )
    bank_ok, _, bank_reason = check_allocation_jd_alignment_gate(
        section_id="executive_summary",
        candidate_text=banking_prose,
        selected_facts=[],
        target_role="Head of Forward Deployed Engineering",
        jd_text="Deploy production agentic AI across commercial banking, wealth management, and regulated financial services.",
        briefing_text="Top-10 U.S. commercial bank.",
    )
    assert bank_ok is True, bank_reason

    ai_native_gates = evaluate_executive_summary_v2_x2(
        resume_display_text=banking_prose,
        claim_ledger=[],
        parsed_output={"resume_display_text": banking_prose},
        allowed_fact_ids=set(),
        verified_numbers=frozenset(),
        verified_corpus_lower="bcbs 239",
        target_company="Anthropic",
        target_role="Manager, Applied AI Architecture & Partnerships",
        jd_text="Partner solution architecture, GSI/SI co-sell enablement, enterprise AI deployment.",
        briefing_text="Frontier AI lab partnerships role.",
    )
    vendor_gate = next(
        g for g in ai_native_gates if g["gate_id"] == "x2_v2_zero_unverified_vendors_or_employers"
    )
    assert vendor_gate["pass"] is False
    assert "off_domain_clutter:bcbs 239" in str(vendor_gate["failure_reason"])
