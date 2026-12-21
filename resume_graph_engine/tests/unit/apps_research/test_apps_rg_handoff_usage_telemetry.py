from __future__ import annotations

import json
from pathlib import Path

from apps_rg.runtime.apps_runtime_compat import Dimension, GraderClass, JudgeResponse
from apps_model_telemetry.external_model_usage import LEDGER_FILENAME
from apps_research.config.model_pins import apps_rg_handoff_judge_pin
from apps_research.integrations.apps_rg_handoff import (
    _AppsRgTargetingBriefGoogleJudge,
    run_apps_rg_handoff_x2_judge,
)


_JUDGE_PIN = apps_rg_handoff_judge_pin()


class _UsageReportingJudge:
    observed_model = _JUDGE_PIN.model
    model_usage_attempts = [
        {
            "provider": _JUDGE_PIN.provider,
            "model": _JUDGE_PIN.model,
            "response_id": "response-1",
            "prompt_tokens": 100,
            "output_tokens": 50,
            "thought_tokens": 25,
            "cached_tokens": 0,
            "cache_write_tokens": None,
            "total_tokens": 175,
        }
    ]

    def judge(self, _dimension, _context):
        return JudgeResponse(score=0.91, abstain=False, reasoning="supported")


def test_x2_receipt_carries_safe_provider_usage_metadata() -> None:
    receipt = run_apps_rg_handoff_x2_judge(
        brief_text="## Company Thesis\n- Proven evidence.",
        jd_text="Lead partner architecture.",
        research_notes="Verified partner motion.",
        source_register=[{"family": "overview", "has_content": True}],
        judge=_UsageReportingJudge(),
    )

    assert receipt["status"] == "PASS"
    assert receipt["model_usage_attempts"] == _UsageReportingJudge.model_usage_attempts


def test_x2_blocks_an_oversize_input_before_calling_the_judge(monkeypatch) -> None:
    monkeypatch.setenv("APPS_RESEARCH_X2_MAX_INPUT_TOKENS", "1024")

    receipt = run_apps_rg_handoff_x2_judge(
        brief_text="x" * 4_000,
        jd_text="Lead partner architecture.",
        research_notes="Verified partner motion.",
        judge=_UsageReportingJudge(),
    )

    assert receipt["provider_status"] == "BLOCKED_TOKEN_BUDGET"
    assert receipt["attempt_count"] == 0
    assert receipt["model_usage_attempts"] == []


def test_x2_default_google_judge_receives_the_resolved_api_key(monkeypatch) -> None:
    captured: dict[str, object] = {}

    class _CapturingJudge:
        observed_model = _JUDGE_PIN.model
        model_usage_attempts: list[dict[str, object]] = []
        provider_evidence: dict[str, object] = {}

        def __init__(self, **kwargs: object) -> None:
            captured.update(kwargs)

        def judge(self, _dimension, _context):
            return JudgeResponse(score=0.91, abstain=False, reasoning="supported")

    monkeypatch.delenv("GOOGLE_API_KEY", raising=False)
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.setattr(
        "apps_research.integrations.apps_rg_handoff._AppsRgTargetingBriefGoogleJudge",
        _CapturingJudge,
    )

    receipt = run_apps_rg_handoff_x2_judge(
        brief_text="## Company Thesis\n- Proven evidence.",
        jd_text="Lead partner architecture.",
        research_notes="Verified partner motion.",
    )

    assert receipt["status"] == "PASS"
    assert captured["api_key"] == "ide_cli"


def test_google_x2_usage_is_appended_to_a_bound_run_ledger(
    monkeypatch,
    tmp_path: Path,
) -> None:
    from types import SimpleNamespace

    judge = _AppsRgTargetingBriefGoogleJudge(
        model=_JUDGE_PIN.model,
        api_key="ide_cli",
        usage_artifact_dir=tmp_path,
    )
    monkeypatch.setattr(
        "apps_research.integrations.ide_cli_research_gateway.openai_cli_ready",
        lambda *_args, **_kwargs: (True, "fake OpenAI CLI"),
    )
    # A OpenAICliResult-shaped fake: OpenAI CLI reports usage but never the served model.
    monkeypatch.setattr(
        "apps_research.integrations.ide_cli_research_gateway.run_openai_cli",
        lambda _prompt, **kwargs: SimpleNamespace(
            model_requested=kwargs["model"],
            model_reported=None,
            status="SUCCESS",
            response='{"verdict": "PASS", "score": 0.91, "reasoning": "ok"}',
            structured_output=None,
            usage={
                "input_tokens": 101,
                "cached_input_tokens": 40,
                "output_tokens": 34,
                "reasoning_output_tokens": 13,
                "thinking_tokens": 13,
                "total_tokens": 135,
            },
            thread_id="openai-cli-thread-1",
            duration_seconds=0.4,
        ),
    )

    response = judge.judge(
        Dimension(
            name="faithfulness",
            grader_class=GraderClass.MODEL_BASED,
            threshold=0.75,
            is_hard_gate=True,
            abstain_allowed=True,
        ),
        {
            "brief_text": "## Company Thesis\n- Evidence.",
            "jd_text": "Lead partner architecture.",
            "research_notes": "Verified partner motion.",
            "source_register": [],
        },
    )

    assert response.score == 0.91
    events = [
        json.loads(line)
        for line in (tmp_path / LEDGER_FILENAME).read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    event = next(row for row in events if row["outcome"] == "SUCCESS")
    assert event["provider"] == _JUDGE_PIN.provider
    assert event["prompt_tokens"] == 101
    assert event["thought_tokens"] == 13
    assert event["total_tokens"] == 135
    assert "Company Thesis" not in json.dumps(event)
    assert event["cached_tokens"] == 40
    assert judge.provider_evidence["lifecycle"]["cli_invoked"] is True
    assert judge.provider_evidence["observed_model"] == _JUDGE_PIN.model
    assert judge.provider_evidence["served_model_confirmed"] is False
    assert judge.provider_evidence["lifecycle"]["remote_outcome"] == "PROVIDER_RESPONDED"
    assert judge.provider_evidence["lifecycle"]["sdk_response_returned"] is False
