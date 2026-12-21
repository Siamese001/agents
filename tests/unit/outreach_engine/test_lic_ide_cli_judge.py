"""Unit tests for Outreach Engine keyless OpenAI CLI proof-judge wiring, failover, and fail-closed blocks."""
from __future__ import annotations

import json
from typing import Any

import pytest

from apps_lic.judges import ide_cli_judge as lic_ide
from apps_lic.judges.evaluator import GradeOnlyJudgePacket, evaluate_x1d_judge_quorum
from infrastructure.sdks_mcps.openai_cli_transport import (
    OpenAICliOutputInvalidError,
    OpenAICliQuotaExhaustedError,
    OpenAICliResult,
    OpenAICliTransportError,
    clear_openai_cli_quota_cooldowns,
)
from infrastructure.sdks_mcps.openai_cli_judge_pairing import load_openai_cli_judge_pairing

PAIRING = load_openai_cli_judge_pairing()
SLOT1, SLOT2, SELECTOR = PAIRING.slot1("enhanced"), PAIRING.slot2(), PAIRING.selector()


def _sample_packet() -> GradeOnlyJudgePacket:
    return GradeOnlyJudgePacket(
        run_id="run_ide_001",
        mission_id="mission_truist_001",
        touches=(
            {
                "touch_number": 1,
                "subject": "AI governance architecture note",
                "body": "Delivered 22% faster release cycles across regulated platforms [fact_id:f1]. Open to comparing notes Thursday?",
                "cited_fact_ids": ["f1"],
            },
        ),
        allocated_fact_ids_by_touch={1: ["f1"]},
        x2_passed=True,
        drafter_model_id="claude-sonnet-5-5-high",
        drafter_family="anthropic",
    )


def _all_yes_payload(takeaway: str) -> dict[str, Any]:
    check_ids = [c.id for c in lic_ide._sequence_v3_profile().checks]
    return {
        "cold_read_takeaway": takeaway,
        "checks": {cid: {"verdict": "YES", "evidence_span": ""} for cid in check_ids},
        "failure_tags": [],
    }


def _openai_cli_result(model: str, effort: str | None, payload: dict[str, Any], *, thread: str, tokens: int) -> OpenAICliResult:
    return OpenAICliResult(
        model_requested=model,
        judge_model_label=model,
        effort=str(effort),
        status="SUCCESS",
        response=json.dumps(payload),
        structured_output=payload,
        usage={"input_tokens": tokens - 40, "output_tokens": 40, "total_tokens": tokens, "thinking_tokens": 10},
        thread_id=thread,
        duration_seconds=2.1,
    )


@pytest.fixture(autouse=True)
def _clean_cooldowns() -> Any:
    clear_openai_cli_quota_cooldowns()
    yield
    clear_openai_cli_quota_cooldowns()


def test_x1d_openai_cli_dual_quorum_passes_with_real_receipts(monkeypatch: pytest.MonkeyPatch) -> None:
    """Two independent OpenAI CLI calls (one thread each) from the pairing's two slots, at each slot's effort."""
    calls: list[tuple[str, str | None]] = []
    monkeypatch.setattr(lic_ide, "openai_cli_ready", lambda b=None: (True, ""))

    def fake_run_openai_cli(prompt: str, *, model: str, json_schema: dict[str, Any], effort: str | None = None, timeout_s: int = 0, openai_cli_bin: Any = None, **_: Any) -> OpenAICliResult:
        calls.append((model, effort))
        return _openai_cli_result(model, effort, _all_yes_payload("Grounded peer-level sequence with clean low-friction CTA."), thread=f"thread_{len(calls)}", tokens=512)

    monkeypatch.setattr(lic_ide, "run_openai_cli_structured", fake_run_openai_cli)
    report = evaluate_x1d_judge_quorum(_sample_packet(), transport="ide_cli", openai_cli_bin="/fake/codex")
    assert report.quorum_passed is True
    assert report.recommended_x3_disposition == "X3D_ALLOW_FINISH"
    # Slot 1 at the enhanced tier's effort (high), Slot 2 at its own effort (medium); both the approved model.
    assert calls == [(SLOT1.model, SLOT1.effort), (SLOT2.model, SLOT2.effort)]
    assert (SLOT1.effort, SLOT2.effort) == ("high", "medium")
    assert [v.model_id for v in report.votes] == [SLOT1.model, SLOT2.model]
    assert [v.reasoning_effort for v in report.votes] == [SLOT1.effort, SLOT2.effort]
    assert all(v.transport == "openai_cli" for v in report.votes)
    assert all(v.provider_family == "openai" for v in report.votes)
    assert all(v.evaluator_mode == "MODEL_BACKED" for v in report.votes)
    assert all(v.llm_judge_executed is True for v in report.votes)
    assert all(v.thread_id and v.usage.get("total_tokens", 0) > 0 for v in report.votes)
    assert report.votes[0].thread_id != report.votes[1].thread_id
    assert "model_reported" not in report.votes[0].to_dict()


def test_x1d_openai_cli_fails_closed_when_cli_unavailable(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(lic_ide, "openai_cli_ready", lambda b=None: (False, "OPENAI_CLI_BIN not set"))
    report = evaluate_x1d_judge_quorum(_sample_packet(), transport="ide_cli")
    assert report.quorum_passed is False
    assert report.recommended_x3_disposition == "X3E_SAFE_ABSTAIN"
    assert "X1D_IDE_CLI_PROVIDER_BLOCKED" in report.reason_codes
    assert all(v.evaluator_mode == "BLOCKED_PROVIDER_UNAVAILABLE" for v in report.votes)


def test_x1d_openai_cli_quota_blocks_when_no_other_approved_model_exists(monkeypatch: pytest.MonkeyPatch) -> None:
    """With one approved model there is no quota backup: a 429 marks the cooldown and the slot blocks."""
    from infrastructure.sdks_mcps.openai_cli_transport import is_openai_cli_model_quota_cooled_down

    attempted: list[tuple[str, str | None]] = []
    monkeypatch.setattr(lic_ide, "openai_cli_ready", lambda b=None: (True, ""))

    def fake_run_openai_cli(prompt: str, *, model: str, json_schema: dict[str, Any], effort: str | None = None, **_: Any) -> OpenAICliResult:
        attempted.append((model, effort))
        raise OpenAICliQuotaExhaustedError("429 usage limit reached; resets in 2m")

    monkeypatch.setattr(lic_ide, "run_openai_cli_structured", fake_run_openai_cli)
    primary, secondary, p_backups, s_backups = lic_ide.resolve_lic_ide_judge_slots("anthropic")
    assert p_backups == [] and s_backups == []  # a backup equal to the slot's own model is no backup
    res = lic_ide.call_outreach_x1d_ide_cli_judge(
        packet_dict=_sample_packet().to_dict(), slot="primary", drafter_family="anthropic", openai_cli_bin="/fake/codex"
    )
    assert attempted == [(SLOT1.model, SLOT1.effort)]
    assert res.provider_blocked is True and res.passed is False
    assert res.evaluator_mode == "BLOCKED_QUOTA_EXHAUSTED"
    assert is_openai_cli_model_quota_cooled_down(SLOT1.model)


def test_x1d_openai_cli_routes_429_quota_to_a_different_approved_backup_at_the_slot_effort(monkeypatch: pytest.MonkeyPatch) -> None:
    """Failover mechanics, should a second model ever be approved: the backup keeps the slot's effort."""
    from infrastructure.sdks_mcps import drafting_model_ssot as ssot

    backup = "gpt-9.9-testbackup"
    monkeypatch.setattr(ssot, "APPROVED_OPENAI_CLI_JUDGE_MODELS", ssot.APPROVED_OPENAI_CLI_JUDGE_MODELS | {backup})
    attempted: list[tuple[str, str | None]] = []
    monkeypatch.setattr(lic_ide, "openai_cli_ready", lambda b=None: (True, ""))

    def fake_run_openai_cli(prompt: str, *, model: str, json_schema: dict[str, Any], effort: str | None = None, **_: Any) -> OpenAICliResult:
        attempted.append((model, effort))
        if model == SLOT1.model:
            raise OpenAICliQuotaExhaustedError("429 usage limit reached; resets in 2m")
        return _openai_cli_result(model, effort, _all_yes_payload("Passed via failover pin."), thread="thread_backup", tokens=300)

    monkeypatch.setattr(lic_ide, "run_openai_cli_structured", fake_run_openai_cli)
    res = lic_ide._run_with_failover(
        prompt="p",
        candidate_text="c",
        profile=lic_ide._sequence_v3_profile(),
        pin=lic_ide.resolve_lic_ide_judge_slots("anthropic")[0],
        backup_models=[backup],
        slot="primary",
        pass_threshold=0.85,
        openai_cli_bin="/fake/codex",
    )
    assert res.provider_blocked is False and res.passed is True
    assert res.slot_model == SLOT1.model and res.model_requested == backup
    assert res.quota_failover_attempts == (SLOT1.model, backup)
    assert attempted == [(SLOT1.model, SLOT1.effort), (backup, SLOT1.effort)]


def test_x1d_slots_are_two_independent_calls_on_one_model(monkeypatch: pytest.MonkeyPatch) -> None:
    """Operator decision 12/20/2026: both slots may run the same approved model, as separate OpenAI CLI threads."""
    threads: list[str] = []
    monkeypatch.setattr(lic_ide, "openai_cli_ready", lambda b=None: (True, ""))

    def fake_run_openai_cli(prompt: str, *, model: str, json_schema: dict[str, Any], effort: str | None = None, **_: Any) -> OpenAICliResult:
        threads.append(f"thread_{len(threads) + 1}")
        return _openai_cli_result(model, effort, _all_yes_payload("Independent verdict."), thread=threads[-1], tokens=300)

    monkeypatch.setattr(lic_ide, "run_openai_cli_structured", fake_run_openai_cli)
    r1 = lic_ide.call_outreach_x1d_ide_cli_judge(packet_dict=_sample_packet().to_dict(), slot="primary", openai_cli_bin="/fake/codex")
    r2 = lic_ide.call_outreach_x1d_ide_cli_judge(packet_dict=_sample_packet().to_dict(), slot="secondary", openai_cli_bin="/fake/codex")
    assert r1.model_requested == r2.model_requested == SLOT1.model == SLOT2.model
    assert (r1.effort, r2.effort) == (SLOT1.effort, SLOT2.effort)
    assert r1.thread_id and r2.thread_id and r1.thread_id != r2.thread_id


def test_x1d_quorum_blocks_two_verdicts_from_one_thread(monkeypatch: pytest.MonkeyPatch) -> None:
    """Defense in depth: two verdicts that do not come from two separate OpenAI CLI threads fail closed."""

    def same_thread(**kwargs: Any) -> lic_ide.LicIdeCliJudgeResult:
        return lic_ide.LicIdeCliJudgeResult(kwargs["slot"], SLOT1.model, SLOT1.model, SLOT1.effort, "openai", passed=True, score=0.95, normalized_unit_score=0.95, thread_id="t", usage={"total_tokens": 9})

    monkeypatch.setattr(lic_ide, "call_outreach_x1d_ide_cli_judge", same_thread)
    report = evaluate_x1d_judge_quorum(_sample_packet(), transport="ide_cli")
    assert report.quorum_passed is False
    assert "X1D_JUDGES_NOT_INDEPENDENT_CALLS" in report.reason_codes
    assert report.recommended_x3_disposition == "X3E_SAFE_ABSTAIN"


def test_x1d_quorum_blocks_a_verdict_from_an_unapproved_model(monkeypatch: pytest.MonkeyPatch) -> None:
    def retired_model(**kwargs: Any) -> lic_ide.LicIdeCliJudgeResult:
        model = SLOT1.model if kwargs["slot"] == "primary" else "gpt-5.6-luna"
        return lic_ide.LicIdeCliJudgeResult(kwargs["slot"], model, model, "medium", "openai", passed=True, score=0.95, normalized_unit_score=0.95, thread_id=f"t_{kwargs['slot']}", usage={"total_tokens": 9})

    monkeypatch.setattr(lic_ide, "call_outreach_x1d_ide_cli_judge", retired_model)
    report = evaluate_x1d_judge_quorum(_sample_packet(), transport="ide_cli")
    assert report.quorum_passed is False
    assert "X1D_JUDGES_NOT_APPROVED_OPENAI_CLI_MODELS" in report.reason_codes


def test_x1d_openai_cli_blocks_on_non_quota_transport_error(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(lic_ide, "openai_cli_ready", lambda b=None: (True, ""))

    def fake_run_openai_cli(*args: Any, **kwargs: Any) -> OpenAICliResult:
        raise OpenAICliTransportError("OpenAI CLI timed out after 420s")

    monkeypatch.setattr(lic_ide, "run_openai_cli_structured", fake_run_openai_cli)
    res = lic_ide.call_outreach_x1d_ide_cli_judge(
        packet_dict=_sample_packet().to_dict(),
        rubric={"rubric_id": "lic_x1d_v1"},
        slot="secondary",
        drafter_family="anthropic",
        openai_cli_bin="/fake/codex",
    )
    assert res.provider_blocked is True
    assert res.passed is False
    assert res.evaluator_mode == "BLOCKED_PROVIDER_UNAVAILABLE"
    assert res.quota_failover_attempts == (SLOT2.model,)


def test_x1d_openai_cli_schema_invalid_answer_blocks_without_failover(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(lic_ide, "openai_cli_ready", lambda b=None: (True, ""))
    attempted: list[str] = []

    def fake_run_openai_cli(prompt: str, *, model: str, **_: Any) -> OpenAICliResult:
        attempted.append(model)
        raise OpenAICliOutputInvalidError("final message does not match the caller's schema")

    monkeypatch.setattr(lic_ide, "run_openai_cli_structured", fake_run_openai_cli)
    res = lic_ide.call_outreach_x1d_ide_cli_judge(packet_dict=_sample_packet().to_dict(), slot="primary", openai_cli_bin="/fake/codex")
    assert attempted == [SLOT1.model]
    assert res.evaluator_mode == "BLOCKED_SCHEMA_INVALID" and res.provider_blocked is True and res.llm_judge_executed is True


@pytest.mark.parametrize("model", ["claude-sonnet-5-5", "claude-opus-5-5", "gemini-4-carbon-high", "gpt-5.6-sol-high", "gpt-4o"])
def test_only_approved_openai_cli_models_outside_the_writer_family_may_judge(model: str) -> None:
    with pytest.raises(lic_ide.LicIdeCliJudgeConfigError):
        lic_ide.assert_outreach_judge_models([model], drafter_family="anthropic")


def test_a_openai_cli_writer_may_not_be_judged_by_openai_cli() -> None:
    with pytest.raises(lic_ide.LicIdeCliJudgeConfigError):
        lic_ide.assert_outreach_judge_models([SLOT1.model], drafter_family="openai")
    with pytest.raises(lic_ide.LicIdeCliJudgeConfigError):
        lic_ide.resolve_lic_ide_judge_slots("openai")


def test_offline_smoke_orchestrator_skips_ide_cli_judge_transport(monkeypatch: pytest.MonkeyPatch) -> None:
    """Verify OutreachOrchestrator(offline_smoke=True) runs deterministically without invoking the OpenAI CLI."""
    from apps_lic.domain.models import CandidateProfileLoader, ChannelType, TargetOpportunity
    from apps_lic.pipeline.orchestrator import OutreachOrchestrator

    monkeypatch.setattr(lic_ide, "resolve_lic_judge_transport", lambda *a, **kw: "ide_cli")
    orchestrator = OutreachOrchestrator(offline_smoke=True)
    candidate = CandidateProfileLoader.load_default(overrides={"candidate_id": "cand_smoke"})
    opportunity = TargetOpportunity(
        opportunity_id="opp_smoke_01",
        company_name="Truist Enterprise Technology",
        role_title="Head of Engineering, Core Platforms",
        industry="Financial Services & Banking",
        recipient_name="Sarah Jenkins",
        recipient_title="Senior Director of Talent Acquisition",
    )
    draft, verdict = orchestrator.generate_single_draft(
        candidate,
        opportunity,
        ChannelType.LINKEDIN_INMAIL,
        auto_research=False,
    )
    assert verdict.passed is True
    assert "IDE_CLI_JUDGE_V3_FAILED" not in verdict.failure_reasons
    assert "ide_cli_judge" not in draft.metadata
