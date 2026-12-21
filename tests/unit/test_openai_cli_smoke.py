"""ops_scripts/openai_cli_smoke.py: per-model receipts, line formatting and exit codes (runner faked)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from infrastructure.sdks_mcps.openai_cli_transport import (
    OpenAICliQuotaExhaustedError,
    OpenAICliResult,
    OpenAICliStrayFileError,
    OpenAICliToolUseError,
    strict_schema_problems,
)
from infrastructure.sdks_mcps.drafting_model_ssot import UnapprovedJudgeModelError, approved_openai_cli_judge_model
from ops_scripts import openai_cli_smoke


def _result(model: str, verdict: str = "pass") -> OpenAICliResult:
    return OpenAICliResult(
        model_requested=model,
        judge_model_label="label",
        effort="low",
        status="SUCCESS",
        response=json.dumps({"verdict": verdict, "reason": "r"}),
        structured_output={"verdict": verdict, "reason": "r"},
        usage={"input_tokens": 1659, "cached_input_tokens": 0, "output_tokens": 32, "reasoning_output_tokens": 0},
        thread_id="thread-1",
        duration_seconds=3.68,
        warnings=("approval_policy warning",),
    )


def _runner(outcomes: dict[str, Any]):
    calls: list[dict[str, Any]] = []

    def run(prompt: str, model: str, **kw: Any) -> OpenAICliResult:
        calls.append({"prompt": prompt, "model": model, **kw})
        approved_openai_cli_judge_model(model)
        outcome = outcomes.get(model, "pass")
        if isinstance(outcome, BaseException):
            raise outcome
        return _result(model, verdict=outcome)

    run.calls = calls  # type: ignore[attr-defined]
    return run


def test_smoke_schema_is_strict_and_the_prompt_has_a_known_answer() -> None:
    assert strict_schema_problems(openai_cli_smoke.SMOKE_SCHEMA) == []
    assert openai_cli_smoke.SMOKE_EXPECTED_VERDICT == "pass"
    assert "12 engineers" in openai_cli_smoke.SMOKE_PROMPT


def test_smoke_one_records_usage_and_passes() -> None:
    runner = _runner({})
    record = openai_cli_smoke.smoke_one("gpt-6.2-sol", effort="low", timeout_s=90, runner=runner)
    assert record["ok"] is True and record["error"] is None
    assert record["latency_s"] == 3.68
    assert (record["input_tokens"], record["output_tokens"]) == (1659, 32)
    assert record["tool_items"] == 0 and record["files_written"] == 0
    assert record["verdict"] == "pass" and record["thread_id"] == "thread-1"
    (call,) = runner.calls  # type: ignore[attr-defined]
    assert call["json_schema"] == openai_cli_smoke.SMOKE_SCHEMA and call["timeout_s"] == 90


@pytest.mark.parametrize(
    ("outcome", "field", "value"),
    [
        (OpenAICliToolUseError("tool items: ['command_execution:item_5']"), "tool_items", "1+"),
        (OpenAICliStrayFileError("files appeared: ['x']"), "files_written", "1+"),
        (OpenAICliQuotaExhaustedError("usage limit"), "tool_items", None),
        ("fail", "verdict", "fail"),
    ],
)
def test_smoke_one_fails_on_any_failed_check(outcome: Any, field: str, value: Any) -> None:
    record = openai_cli_smoke.smoke_one("gpt-6.2-sol", runner=_runner({"gpt-6.2-sol": outcome}))
    assert record["ok"] is False and record["error"]
    assert record[field] == value


def test_smoke_one_reports_an_unapproved_model() -> None:
    record = openai_cli_smoke.smoke_one("gpt-4o", runner=_runner({}))
    assert record["ok"] is False and record["error"].startswith(UnapprovedJudgeModelError.__name__)


def test_format_smoke_line() -> None:
    ok = openai_cli_smoke.smoke_one("gpt-6.2-sol", runner=_runner({}))
    line = openai_cli_smoke.format_smoke_line(ok)
    assert line.startswith("PASS model=gpt-6.2-sol effort=low latency=3.68s input_tokens=1659")
    assert "tool_items=0 files_written=0 verdict=pass" in line and "error=" not in line
    bad = openai_cli_smoke.smoke_one("gpt-6.2-sol", runner=_runner({"gpt-6.2-sol": OpenAICliQuotaExhaustedError("429")}))
    bad_line = openai_cli_smoke.format_smoke_line(bad)
    assert bad_line.startswith("FAIL model=gpt-6.2-sol") and "latency=n/a" in bad_line
    assert "error=OpenAICliQuotaExhaustedError: 429" in bad_line


def test_main_exit_codes_and_receipt(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    out = tmp_path / "wave_1" / "smoke.json"
    rc = openai_cli_smoke.main(
        ["--model", "gpt-6.2-sol", "--model", "gpt-6.2-sol", "--json-out", str(out)], runner=_runner({})
    )
    assert rc == 0
    printed = capsys.readouterr().out
    assert printed.count("PASS model=") == 2 and "SUMMARY: 2/2 passed" in printed
    receipt = json.loads(out.read_text(encoding="utf-8"))
    assert [r["model"] for r in receipt["records"]] == ["gpt-6.2-sol", "gpt-6.2-sol"]

    rc = openai_cli_smoke.main(["--model", "gpt-6.2-sol"], runner=_runner({"gpt-6.2-sol": "fail"}))
    assert rc == 1
    assert "failed: ['gpt-6.2-sol']" in capsys.readouterr().out


def test_main_requires_a_model_and_a_known_effort() -> None:
    parser = openai_cli_smoke.build_parser()
    with pytest.raises(SystemExit) as no_model:
        parser.parse_args([])
    assert no_model.value.code == 2
    with pytest.raises(SystemExit) as bad_effort:
        openai_cli_smoke.main(["--model", "gpt-6.2-sol", "--effort", "ultra"], runner=_runner({}))
    assert bad_effort.value.code == 2
