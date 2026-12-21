"""The release gate's X1D quorum probe never runs a live judge, whatever transport is configured."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
for path in (ROOT, ROOT / "outreach_engine" / "src", ROOT / "tools"):
    if str(path) not in sys.path:
        sys.path.insert(0, str(path))

import verify_release_gate as gate  # noqa: E402
from apps_lic.judges import ide_cli_judge  # noqa: E402
from apps_lic.judges.evaluator import GradeOnlyJudgePacket, evaluate_x1d_judge_quorum, load_x1d_exit_rubric  # noqa: E402


def _packet() -> GradeOnlyJudgePacket:
    return GradeOnlyJudgePacket(
        run_id="release-gate-probe",
        mission_id="release-gate-probe",
        touches=({"touch_number": 1, "subject": "Platform risk", "body": "Led the platform program.", "cited_fact_ids": ["f1"]},),
        pct_certificates=(),
        allocated_fact_ids_by_touch={1: ["f1"]},
        x2_passed=True,
        drafter_model_id="claude-sonnet-5-5",
        drafter_family="anthropic",
    )


def _no_live_judge(**_kwargs: object) -> object:
    raise AssertionError("the release gate's quorum probe called a live judge")


def test_the_probe_stays_offline_when_the_configured_transport_is_the_live_cli(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(ide_cli_judge.LIC_JUDGE_TRANSPORT_ENV, "ide_cli")
    monkeypatch.setattr(ide_cli_judge, "call_outreach_x1d_ide_cli_judge", _no_live_judge)
    assert gate.x1d_quorum_contract_violations(_packet(), load_x1d_exit_rubric(), evaluate_x1d_judge_quorum) == []


def test_a_no_score_quorum_that_reports_a_judge_run_is_a_violation() -> None:
    def _claims_a_run(packet: object, **kwargs: object) -> object:
        report = evaluate_x1d_judge_quorum(packet, **kwargs)
        if not kwargs.get("primary_score"):
            return type(report)(**{**report.__dict__, "llm_judge_executed": True})
        return report

    violations = gate.x1d_quorum_contract_violations(_packet(), load_x1d_exit_rubric(), _claims_a_run)
    assert len(violations) == 1
    assert "the no-score quorum reported a judge run" in violations[0]


def test_explicit_scores_never_report_a_live_judge_run(monkeypatch: pytest.MonkeyPatch) -> None:
    """Regression: the routing review saw caller-supplied scores reported as two ide_cli judges executed."""
    monkeypatch.setenv(ide_cli_judge.LIC_JUDGE_TRANSPORT_ENV, "ide_cli")
    monkeypatch.setattr(ide_cli_judge, "call_outreach_x1d_ide_cli_judge", _no_live_judge)

    report = evaluate_x1d_judge_quorum(_packet(), primary_score=0.92, secondary_score=0.88)

    assert report.quorum_passed is True
    assert report.llm_judge_executed is False
    assert all(v.llm_judge_executed is False and v.transport == "caller_supplied_score" for v in report.votes)


def test_an_explicit_score_quorum_that_reports_a_judge_run_is_a_violation() -> None:
    def _claims_a_run(packet: object, **kwargs: object) -> object:
        report = evaluate_x1d_judge_quorum(packet, **kwargs)
        if kwargs.get("primary_score"):
            return type(report)(**{**report.__dict__, "llm_judge_executed": True})
        return report

    violations = gate.x1d_quorum_contract_violations(_packet(), load_x1d_exit_rubric(), _claims_a_run)
    assert len(violations) == 2
    assert all("explicit-score quorum reported a judge run" in v for v in violations)
