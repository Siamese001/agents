"""Keyless CLI provider gateway tests for apps_research (Claude CLI drafts, OpenAI CLI judges).

Every runner is a fake: no test launches the claude or codex binaries.
"""

from __future__ import annotations

import ast
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from apps_research.config.model_pins import (
    GENERATION_PROVIDER,
    JUDGE_PROVIDER,
    apps_rg_handoff_judge_pin,
    company_brief_generation_pin,
)
from apps_research.integrations import ide_cli_research_gateway as gateway
from apps_research.integrations.provider_gateway import (
    GATEWAY_ID,
    PROVIDER_RECEIPT_SCHEMA,
    AppsResearchProviderGatewayError,
    invoke_ide_cli_company_brief,
    invoke_ide_cli_judge,
    is_retryable_ide_cli_transport_error,
    redact_sensitive_mapping,
)
from infrastructure.sdks_mcps.openai_cli_transport import (
    OpenAICliQuotaExhaustedError,
    clear_openai_cli_quota_cooldowns,
    is_openai_cli_model_quota_cooled_down,
)
from infrastructure.sdks_mcps.host_cli_drafting_transport import ClaudeCliError


def _boom(exc: BaseException):
    def _runner(*_a, **_k):
        raise exc

    return _runner


def _openai_cli_result(model: str, response: str = '{"verdict": "PASS"}', **extra) -> SimpleNamespace:
    """A OpenAICliResult-shaped fake: the OpenAI CLI never reports the served model."""
    fields = {
        "model_requested": model,
        "model_reported": None,
        "status": "SUCCESS",
        "response": response,
        "structured_output": None,
        "usage": {"input_tokens": 30, "output_tokens": 12, "cached_input_tokens": 4},
        "thread_id": "thread-1",
        "duration_seconds": 0.4,
    }
    fields.update(extra)
    return SimpleNamespace(**fields)


@pytest.fixture(autouse=True)
def _no_live_cli(monkeypatch: pytest.MonkeyPatch):
    """Fail any test that reaches a real CLI readiness probe or transport."""

    def _forbidden(*_a, **_k):
        raise AssertionError("a test reached a real CLI")

    for name in ("claude_cli_ready", "openai_cli_ready", "run_claude", "run_openai_cli", "run_openai_cli_structured"):
        monkeypatch.setattr(gateway, name, _forbidden)
    clear_openai_cli_quota_cooldowns()
    yield
    clear_openai_cli_quota_cooldowns()


def test_invoke_ide_cli_company_brief_drafts_on_claude_and_seals_receipt_and_ledger(tmp_path: Path) -> None:
    pin = company_brief_generation_pin()
    calls: list[dict[str, object]] = []

    def _fake_claude(prompt: str, *, model: str, system_prompt=None, json_schema=None, effort=None, timeout_s=None):
        calls.append(
            {"prompt": prompt, "system": system_prompt, "model": model, "effort": effort, "schema": json_schema}
        )
        return SimpleNamespace(
            model_requested=model,
            model_reported=f"{pin.model}[1m]",
            status="SUCCESS",
            response='{"company_archetype": "platform"}',
            structured_output={"company_archetype": "platform"},
            usage={"input_tokens": 110, "output_tokens": 45},
            session_id="session-brief-1",
            duration_seconds=0.8,
        )

    ledger = tmp_path / "usage.jsonl"
    result = invoke_ide_cli_company_brief(
        messages=[
            {"role": "system", "content": "System instructions"},
            {"role": "user", "content": "Synthesize Acme"},
        ],
        run_id="run-1",
        trace_id="trace-1",
        json_mode=True,
        ledger_path=ledger,
        claude_runner=_fake_claude,
    )

    assert len(calls) == 1
    assert calls[0]["model"] == pin.model
    assert calls[0]["effort"] == pin.reasoning_effort
    # System text goes to the CLI system prompt (with the output directive); user text goes on stdin.
    assert calls[0]["prompt"] == "Synthesize Acme"
    assert str(calls[0]["system"]).startswith("System instructions")
    assert gateway.DRAFTING_OUTPUT_DIRECTIVE in str(calls[0]["system"])
    receipt = result.receipt
    assert receipt["schema_version"] == PROVIDER_RECEIPT_SCHEMA
    assert receipt["gateway_id"] == GATEWAY_ID
    assert receipt["provider"] == receipt["provider_key"] == GENERATION_PROVIDER == "claude_cli"
    assert receipt["requested_model"] == receipt["observed_model"] == pin.model
    assert receipt["observed_model_reported"] == f"{pin.model}[1m]"
    assert receipt["served_model_confirmed"] is True
    assert receipt["model_observation_source"] == gateway.CLAUDE_MODEL_OBSERVATION
    assert receipt["provider_response_id"] == "session-brief-1"
    assert receipt["lifecycle"]["cli_invoked"] is True
    assert receipt["lifecycle"]["sdk_response_returned"] is False
    assert receipt["lifecycle"]["remote_outcome"] == "PROVIDER_RESPONDED"
    assert receipt["overall_success"] is True
    assert receipt["ledger_event_digest"] == receipt["ledger_event"]["event_digest"]
    assert result.parsed == {"company_archetype": "platform"}
    rows = [json.loads(line) for line in ledger.read_text(encoding="utf-8").splitlines() if line.strip()]
    assert len(rows) == 1
    assert rows[0]["total_tokens"] == 155
    assert "Synthesize Acme" not in json.dumps(rows[0])


def test_company_brief_refuses_a_claude_cli_that_served_another_model() -> None:
    with pytest.raises(AppsResearchProviderGatewayError) as exc_info:
        invoke_ide_cli_company_brief(
            prompt="Generate brief",
            claude_runner=lambda _p, **k: SimpleNamespace(
                model_requested=k["model"],
                model_reported="unexpected-model",
                response="text",
                structured_output=None,
                usage={},
                session_id="s",
            ),
        )
    receipt = exc_info.value.receipt
    assert receipt["terminal_status"] == "MODEL_PIN_MISMATCH"
    assert receipt["served_model_confirmed"] is False
    assert receipt["observed_model_reported"] == "unexpected-model"


def test_company_brief_has_no_quota_backup_model() -> None:
    attempted: list[str] = []

    def _quota(_prompt: str, *, model: str, **_kwargs):
        attempted.append(model)
        raise ClaudeCliError("claude CLI failed: rate limit exceeded")

    with pytest.raises(AppsResearchProviderGatewayError) as exc_info:
        invoke_ide_cli_company_brief(prompt="Generate brief", claude_runner=_quota)
    assert attempted == [company_brief_generation_pin().model]
    assert exc_info.value.receipt["terminal_status"] in {"QUOTA_EXHAUSTED", "TRANSPORT_ERROR"}
    # A Claude failure never cools down an OpenAI CLI judge model.
    assert not is_openai_cli_model_quota_cooled_down(company_brief_generation_pin().model)


def test_invoke_ide_cli_judge_runs_openai_cli_and_says_the_served_model_is_unconfirmed() -> None:
    judge_pin = apps_rg_handoff_judge_pin()
    calls: list[dict[str, object]] = []
    gemini_schema = {
        "type": "OBJECT",
        "properties": {"verdict": {"type": "STRING"}, "score": {"type": "NUMBER"}},
        "required": ["verdict", "score"],
    }

    def _fake_openai_cli(prompt: str, **kwargs):
        calls.append({"prompt": prompt, **kwargs})
        return _openai_cli_result(kwargs["model"], '{"verdict": "PASS", "score": 0.9}')

    body = json.dumps(
        {
            "systemInstruction": {"parts": [{"text": "Judge rules"}]},
            "contents": [{"role": "user", "parts": [{"text": "Brief to judge"}]}],
        }
    )
    result = invoke_ide_cli_judge(
        body=body,
        json_schema=gemini_schema,
        thinking_level="high",
        run_id="r-judge",
        trace_id="t-judge",
        openai_cli_runner=_fake_openai_cli,
    )
    assert len(calls) == 1
    assert calls[0]["model"] == judge_pin.model
    assert calls[0]["effort"] == "high"
    assert calls[0]["json_schema"]["type"] == "object"
    assert calls[0]["json_schema"]["properties"]["verdict"]["type"] == "string"
    assert "Judge rules" in calls[0]["prompt"] and "Brief to judge" in calls[0]["prompt"]
    receipt = result.receipt
    assert receipt["provider"] == receipt["provider_key"] == JUDGE_PROVIDER == "openai_cli"
    assert receipt["requested_model"] == receipt["observed_model"] == judge_pin.model
    assert receipt["served_model_confirmed"] is False
    assert receipt["model_observation_source"] == gateway.OPENAI_CLI_MODEL_OBSERVATION
    assert receipt["provider_response_id"] == "thread-1"
    assert receipt["terminal_status"] == "SUCCESS"
    assert result.parsed == {"verdict": "PASS", "score": 0.9}


def test_invoke_ide_cli_judge_fails_closed_on_timeout_empty_and_pin_mismatch() -> None:
    judge_pin = apps_rg_handoff_judge_pin()

    with pytest.raises(AppsResearchProviderGatewayError) as timeout_exc:
        invoke_ide_cli_judge(
            prompt="Evaluate brief",
            run_id="r1",
            trace_id="t1",
            openai_cli_runner=_boom(TimeoutError("hung subprocess")),
        )
    assert timeout_exc.value.receipt["terminal_status"] == "TRANSPORT_TIMEOUT"
    assert is_retryable_ide_cli_transport_error(timeout_exc.value)

    with pytest.raises(AppsResearchProviderGatewayError) as mismatch_exc:
        invoke_ide_cli_judge(
            prompt="Evaluate brief",
            run_id="r2",
            trace_id="t2",
            openai_cli_runner=lambda _p, **k: _openai_cli_result("unexpected-model"),
        )
    assert mismatch_exc.value.receipt["terminal_status"] == "MODEL_PIN_MISMATCH"
    assert not is_retryable_ide_cli_transport_error(mismatch_exc.value)

    with pytest.raises(AppsResearchProviderGatewayError) as empty_exc:
        invoke_ide_cli_judge(
            prompt="Evaluate brief",
            run_id="r3",
            trace_id="t3",
            openai_cli_runner=lambda _p, **k: _openai_cli_result(judge_pin.model, "   "),
        )
    assert empty_exc.value.receipt["terminal_status"] == "EMPTY_RESPONSE"


def test_judge_quota_cools_the_model_down_and_the_next_call_never_runs() -> None:
    judge_pin = apps_rg_handoff_judge_pin()
    with pytest.raises(AppsResearchProviderGatewayError) as quota_exc:
        invoke_ide_cli_judge(
            prompt="Evaluate brief",
            openai_cli_runner=_boom(OpenAICliQuotaExhaustedError("usage limit reached")),
        )
    assert quota_exc.value.receipt["terminal_status"] == "QUOTA_EXHAUSTED"
    assert is_openai_cli_model_quota_cooled_down(judge_pin.model)

    attempted: list[str] = []

    def _runner(_p, **k):
        attempted.append(k["model"])
        return _openai_cli_result(k["model"])

    with pytest.raises(AppsResearchProviderGatewayError) as cooldown_exc:
        invoke_ide_cli_judge(prompt="Evaluate brief", openai_cli_runner=_runner)
    assert cooldown_exc.value.receipt["terminal_status"] == "QUOTA_COOLDOWN"
    assert attempted == []


def test_unavailable_cli_fails_closed_without_fake_bypass(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(gateway, "openai_cli_ready", lambda *_a, **_k: (False, "OpenAI CLI binary not found"))
    with pytest.raises(AppsResearchProviderGatewayError) as judge_exc:
        invoke_ide_cli_judge(prompt="Evaluate brief", run_id="r-unavail", trace_id="t-unavail")
    assert judge_exc.value.receipt["terminal_status"] == "CLI_UNAVAILABLE"
    assert judge_exc.value.receipt["lifecycle"]["cli_invoked"] is False

    monkeypatch.setattr(gateway, "claude_cli_ready", lambda *_a, **_k: (False, "claude binary not found"))
    with pytest.raises(AppsResearchProviderGatewayError) as brief_exc:
        invoke_ide_cli_company_brief(prompt="Generate brief")
    assert brief_exc.value.receipt["terminal_status"] == "CLI_UNAVAILABLE"
    assert brief_exc.value.receipt["provider"] == "claude_cli"


def test_empty_prompt_is_refused_before_any_call() -> None:
    with pytest.raises(AppsResearchProviderGatewayError) as exc_info:
        invoke_ide_cli_judge(prompt="   ", openai_cli_runner=_boom(AssertionError("must not run")))
    assert exc_info.value.receipt["terminal_status"] == "EMPTY_PROMPT"


def test_redaction_strips_secret_headers_and_tokens() -> None:
    redacted = redact_sensitive_mapping(
        {
            "authorization": "Bearer supersecret-token",
            "x-api-key": "sk-secret123456",
            "nested": {"note": "failed with AIzaAbCdEfGhIjKlMnOp"},
        }
    )
    assert redacted["authorization"] == "[REDACTED]"
    assert redacted["x-api-key"] == "[REDACTED]"
    assert "AIza" not in redacted["nested"]["note"]


def test_apps_research_tree_imports_zero_paid_provider_sdks() -> None:
    package_root = Path(__file__).resolve().parents[4] / "apps_research"
    forbidden_roots = {
        "openai",
        "anthropic",
        "litellm",
        "tavily",
        "google.generativeai",
        "google.genai",
    }
    violations: list[str] = []
    for py_file in sorted(package_root.rglob("*.py")):
        tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    if alias.name in forbidden_roots or alias.name.split(".")[0] in {"openai", "anthropic", "litellm", "tavily"}:
                        violations.append(f"{py_file.relative_to(package_root)}:{alias.name}")
            elif isinstance(node, ast.ImportFrom) and node.module:
                if node.module in forbidden_roots or node.module.split(".")[0] in {"openai", "anthropic", "litellm", "tavily"}:
                    violations.append(f"{py_file.relative_to(package_root)}:{node.module}")
    assert violations == []
