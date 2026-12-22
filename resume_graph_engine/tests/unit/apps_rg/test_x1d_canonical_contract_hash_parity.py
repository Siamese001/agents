"""Canonical judge contract hash parity across provider transport wiring."""

from __future__ import annotations

from apps_rg.runtime.judges.executive_summary_x1d import build_x1d_judge_system_prompt
from apps_rg.runtime.judges.executive_summary_judge_packet import (
    judge_contract_hash,
    render_judge_prompt_from_packet,
)
from apps_rg.runtime.judges.x1d_judge_transport_contract import (
    PROOF_JUDGE_PROVIDER_KEYS,
    build_provider_transport_profile,
)
from apps_rg.runtime.sections.executive_summary_x1d_judge_contract import (
    build_brown_brown_six_sentence_packet,
)


def test_contract_hash_covers_what_the_judge_reads_and_ignores_gate_results() -> None:
    packet = build_brown_brown_six_sentence_packet()
    expected = judge_contract_hash(packet)
    assert judge_contract_hash({**packet, "deterministic_gate_summary": {"x2": {"pass": False}}}) == expected
    changed = {**packet, "candidate_output": {"resume_display_text": "Another draft."}}
    assert judge_contract_hash(changed) != expected
    assert "Another draft." in render_judge_prompt_from_packet(changed)


def test_all_judge_slots_send_the_shared_system_prompt() -> None:
    assert "cold_read_takeaway" in build_x1d_judge_system_prompt(compact=True)
    for slot in PROOF_JUDGE_PROVIDER_KEYS:
        assert build_provider_transport_profile(slot).system_includes_score_schema, slot
