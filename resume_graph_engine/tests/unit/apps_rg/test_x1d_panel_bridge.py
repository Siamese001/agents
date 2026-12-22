"""W2: apps_rg grade-only path delegates to core JudgePanelRunner."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from apps_rg.runtime.judges.executive_summary_judge_packet import (
    judge_packet_hash,
    render_judge_prompt_from_packet,
)
from apps_rg.runtime.judges.executive_summary_x1d import run_llm_judges
from apps_rg.runtime.judges.x1d_panel_bridge import (
    build_core_contract_from_packet,
    emit_judge_attempt_ledger,
)
from apps_rg.runtime.judges.x1d_panel_harness import (
    JudgeAttemptReceipt,
    PanelRunResult,
)
from apps_rg.runtime.sections.executive_summary_x1d_judge_contract import (
    build_brown_brown_six_sentence_packet,
)


def test_build_core_contract_matches_packet_hash() -> None:
    packet = build_brown_brown_six_sentence_packet()
    prompt = render_judge_prompt_from_packet(packet)
    expected = judge_packet_hash(packet)
    contract = build_core_contract_from_packet(packet, prompt, canonical_hash=expected)
    assert contract.contract_hash() == expected


def test_run_llm_judges_grade_only_dispatches_to_panel_bridge(monkeypatch: pytest.MonkeyPatch) -> None:
    called: list[dict] = []

    def _fake_grade_only(**kwargs):
        called.append(kwargs)
        return []

    monkeypatch.setattr(
        "apps_rg.runtime.judges.x1d_panel_bridge.run_grade_only_judges_via_core_panel",
        _fake_grade_only,
    )

    packet = build_brown_brown_six_sentence_packet()
    # A live judge call is refused without the section's fixed role-needs list.
    needs = [{"source": "job_posting", "ask": "Lead AI.", "answered_part": ["Lead AI"], "statement": "Led AI."}]
    packet["section_role_needs"] = needs
    run_llm_judges(
        resume_display_text=packet["candidate_output"]["resume_display_text"],
        claim_ledger=packet["claim_ledger"],
        judge_keys=["slot1_judge"],
        judge_packet=packet,
    )
    assert len(called) == 1
    assert called[0]["judge_packet"] is packet


def test_emit_judge_attempt_ledger_preserves_every_retry(tmp_path: Path) -> None:
    result = PanelRunResult(
        contract_hash="contract-1",
        outcomes=(),
        transport_violations=(),
        attempts=(
            JudgeAttemptReceipt(
                provider_key="anthropic_claude",
                contract_hash="contract-1",
                attempt=1,
                max_attempts=2,
                status="RETRYABLE_FAILURE",
                error="parse error",
            ),
            JudgeAttemptReceipt(
                provider_key="anthropic_claude",
                contract_hash="contract-1",
                attempt=2,
                max_attempts=2,
                status="JUDGED",
                receipt_attempt=2,
                verdict="PASS",
            ),
        ),
    )

    path = emit_judge_attempt_ledger(
        artifact_base=tmp_path,
        section_id="executive_summary",
        panel_result=result,
    )
    payload = json.loads(path.read_text(encoding="utf-8"))

    assert payload["schema_version"] == "apps_rg.judge_attempt_ledger.v2"
    assert payload["attempt_count"] == 2
    assert payload["retry_count"] == 1
    assert (payload["judged_count"], payload["blocked_count"], payload["quorum_met"]) == (1, 0, True)
    assert payload["attempts"][0]["error"] == "parse error"
    assert payload["attempts"][1]["attempt"] == 2


def test_ledger_never_counts_a_blocked_judge_as_judged_and_marks_quorum_short(tmp_path: Path) -> None:
    """Regression: blocked attempts were written as PASS, so the ledger read as two judges executed."""
    result = PanelRunResult(
        contract_hash="contract-1",
        outcomes=(),
        transport_violations=(),
        attempts=(
            JudgeAttemptReceipt("slot1_judge", "contract-1", 1, 2, "BLOCKED", error="BLOCKED_PROVIDER_UNAVAILABLE: x"),
            JudgeAttemptReceipt("slot2_judge", "contract-1", 1, 2, "JUDGED", receipt_attempt=1, verdict="PASS"),
        ),
    )

    payload = json.loads(
        emit_judge_attempt_ledger(artifact_base=tmp_path, section_id="headline", panel_result=result).read_text(
            encoding="utf-8"
        )
    )

    assert payload["judged_count"] == 1 and payload["blocked_count"] == 1
    assert payload["providers_required"] == ["slot1_judge", "slot2_judge"]
    assert payload["providers_judged"] == ["slot2_judge"]
    assert payload["quorum_met"] is False
    assert [a["status"] for a in payload["attempts"]] == ["BLOCKED", "JUDGED"]
