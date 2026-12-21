"""The agent-trajectory Judge v3 runs on the keyless OpenAI CLI with the shared pairing's Slot 1 (12/18/2026 policy).

No live model call: the OpenAI CLI transport is replaced with a fake that records what it was asked to run.
"""

from __future__ import annotations

import json
from typing import Any

import pytest

from apps_eval.graders.judge import v3_trajectory_judge as tj
from apps_eval.graders.judge.v3_registry import JudgeRubricRegistryV3
from infrastructure.sdks_mcps import openai_cli_transport as openai_cli
from infrastructure.sdks_mcps.openai_cli_judge_pairing import load_openai_cli_judge_pairing

PAIRING = load_openai_cli_judge_pairing()
TRACE = {
    "trace_id": "trace-openai-cli-1",
    "app_id": "resume_graph_engine",
    "terminal_status": "SUCCESS",
    "input_redacted": {"task": "draft headline"},
    "output_summary": {"sections": 1},
    "trajectory_steps": [{"tool": "fact_inventory.lookup", "status": "ok"}],
}


def _profile() -> Any:
    return JudgeRubricRegistryV3.load().get_profile(tj.TRAJECTORY_PROFILE_ID)


def _install_fake_openai_cli(monkeypatch: pytest.MonkeyPatch, *, ready: bool = True) -> list[dict[str, Any]]:
    calls: list[dict[str, Any]] = []
    check_ids = [c.id for c in _profile().checks]

    def fake_run(prompt: str, *, model: str, json_schema: dict[str, Any], effort: str | None = None, **kw: Any) -> openai_cli.OpenAICliResult:
        calls.append({"model": model, "effort": effort, "openai_cli_bin": kw.get("openai_cli_bin")})
        payload = {
            "cold_read_takeaway": "Clean trajectory with grounded tool use.",
            "checks": {cid: {"verdict": "YES", "evidence_span": ""} for cid in check_ids},
            "failure_tags": [],
        }
        return openai_cli.OpenAICliResult(
            model_requested=model, judge_model_label=model, effort=str(effort), status="SUCCESS",
            response=json.dumps(payload), structured_output=payload, usage={"total_tokens": 321},
            thread_id="thread_traj_1", duration_seconds=1.0,
        )

    monkeypatch.setattr(openai_cli, "openai_cli_ready", lambda b=None: (ready, "" if ready else "missing"))
    monkeypatch.setattr(openai_cli, "run_openai_cli_structured", fake_run)
    return calls


def test_trajectory_judge_runs_pairing_slot1_at_the_profile_tier_effort(monkeypatch: pytest.MonkeyPatch) -> None:
    calls = _install_fake_openai_cli(monkeypatch)
    _pre, card = tj.run_trajectory_ide_cli_judge(TRACE, author_model_family="anthropic", openai_cli_bin="/fake/codex")
    tier = tj.openai_cli_judge_tier_for_assurance(_profile().assurance_tier)
    expected = PAIRING.slot1(tier)
    assert calls == [{"model": expected.model, "effort": expected.effort, "openai_cli_bin": "/fake/codex"}]
    # The receipt names the requested model (never a claimed served model), the OpenAI CLI thread and effort.
    assert card.llm_judge_executed is True
    assert card.judge_model_id == expected.model and card.judge_model_family == "openai"
    assert card.conversation_id == "thread_traj_1"
    assert card.usage["effort"] == expected.effort and card.usage["transport"] == "openai_cli"


@pytest.mark.parametrize(("assurance", "tier"), [("standard", "standard"), ("high_stakes", "enhanced"), ("release_critical", "enhanced")])
def test_assurance_tier_maps_onto_a_pairing_tier(assurance: str, tier: str) -> None:
    assert tj.openai_cli_judge_tier_for_assurance(assurance) == tier
    assert tj.resolve_trajectory_judge_pin(assurance) == PAIRING.slot1(tier)


@pytest.mark.parametrize("author", ["openai", "gpt-5.6-luna"])
def test_openai_cli_authored_trace_is_never_graded_by_openai_cli(monkeypatch: pytest.MonkeyPatch, author: str) -> None:
    # Every approved judge is an OpenAI CLI (openai) model, so the blind bundle has no orthogonal judge family for a
    # OpenAI CLI author and fails closed before any judge call.
    calls = _install_fake_openai_cli(monkeypatch)
    with pytest.raises(ValueError, match="No orthogonal judge family"):
        tj.run_trajectory_ide_cli_judge(TRACE, author_model_family=author, openai_cli_bin="/fake/codex")
    assert calls == []


def test_missing_openai_cli_blocks_without_a_call(monkeypatch: pytest.MonkeyPatch) -> None:
    calls = _install_fake_openai_cli(monkeypatch, ready=False)
    _pre, card = tj.run_trajectory_ide_cli_judge(TRACE, author_model_family="anthropic", openai_cli_bin="/fake/codex")
    assert calls == []
    assert card.status == "BLOCKED_IDE_CLI_UNAVAILABLE" and card.passed is False


def test_transport_failure_blocks_the_scorecard(monkeypatch: pytest.MonkeyPatch) -> None:
    _install_fake_openai_cli(monkeypatch)

    def boom(*_a: Any, **_k: Any) -> openai_cli.OpenAICliResult:
        raise openai_cli.OpenAICliOutputInvalidError("schema mismatch")

    monkeypatch.setattr(openai_cli, "run_openai_cli_structured", boom)
    _pre, card = tj.run_trajectory_ide_cli_judge(TRACE, author_model_family="anthropic", openai_cli_bin="/fake/codex")
    assert card.status == "BLOCKED_IDE_CLI_CALL_FAILED" and card.normalized_unit_score is None
