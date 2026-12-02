"""Keyless Antigravity IDE CLI provider gateway tests for apps_research."""

from __future__ import annotations

import ast
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from apps_research.config.model_pins import (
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
    redact_sensitive_mapping,
)
from infrastructure.sdks_mcps.agy_cli_transport import (
    AgyQuotaExhaustedError,
    clear_agy_quota_cooldowns,
)


def test_invoke_ide_cli_company_brief_seals_receipt_and_ledger(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    clear_agy_quota_cooldowns()
    pin = company_brief_generation_pin()
    calls: list[dict[str, object]] = []

    def _fake_agy(prompt: str, *, model: str, json_schema=None, effort=None, timeout_s=None):
        calls.append({"prompt": prompt, "model": model, "effort": effort, "timeout_s": timeout_s})
        return SimpleNamespace(
            model_requested=model,
            model_reported=pin.model,
            status="SUCCESS",
            response='{"company_archetype": "platform"}',
            structured_output={"company_archetype": "platform"},
            usage={"prompt_tokens": 110, "completion_tokens": 45, "total_tokens": 155},
            conversation_id="conv-brief-1",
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
        agy_runner=_fake_agy,
    )

    assert len(calls) == 1
    assert calls[0]["model"] == pin.model
    assert calls[0]["effort"] == pin.reasoning_effort
    assert result.receipt["schema_version"] == PROVIDER_RECEIPT_SCHEMA
    assert result.receipt["gateway_id"] == GATEWAY_ID
    assert result.receipt["provider"] == "ide_cli"
    assert result.receipt["observed_model"] == pin.model
    assert result.receipt["lifecycle"]["ide_cli_invoked"] is True
    assert result.receipt["lifecycle"]["sdk_response_returned"] is False
    assert result.receipt["overall_success"] is True
    assert result.parsed == {"company_archetype": "platform"}
    rows = [json.loads(line) for line in ledger.read_text(encoding="utf-8").splitlines() if line.strip()]
    assert len(rows) == 1
    assert rows[0]["total_tokens"] == 155
    assert "Synthesize Acme" not in json.dumps(rows[0])


def test_invoke_ide_cli_judge_fails_closed_on_timeout_empty_and_pin_mismatch() -> None:
    clear_agy_quota_cooldowns()
    judge_pin = apps_rg_handoff_judge_pin()

    with pytest.raises(AppsResearchProviderGatewayError) as timeout_exc:
        invoke_ide_cli_judge(
            prompt="Evaluate brief",
            run_id="r1",
            trace_id="t1",
            agy_runner=lambda *_a, **_k: (_ for _ in ()).throw(TimeoutError("hung subprocess")),
        )
    assert timeout_exc.value.receipt["terminal_status"] == "TRANSPORT_TIMEOUT"

    with pytest.raises(AppsResearchProviderGatewayError) as mismatch_exc:
        invoke_ide_cli_judge(
            prompt="Evaluate brief",
            run_id="r2",
            trace_id="t2",
            agy_runner=lambda _p, **k: SimpleNamespace(
                model_reported="unexpected-model",
                response='{"verdict": "PASS"}',
                structured_output=None,
                usage={"total_tokens": 10},
                conversation_id="c1",
            ),
        )
    assert mismatch_exc.value.receipt["terminal_status"] == "MODEL_PIN_MISMATCH"

    with pytest.raises(AppsResearchProviderGatewayError) as empty_exc:
        invoke_ide_cli_judge(
            prompt="Evaluate brief",
            run_id="r3",
            trace_id="t3",
            agy_runner=lambda _p, **k: SimpleNamespace(
                model_reported=judge_pin.model,
                response="   ",
                structured_output=None,
                usage={"total_tokens": 10},
                conversation_id="c2",
            ),
        )
    assert empty_exc.value.receipt["terminal_status"] == "EMPTY_RESPONSE"


def test_quota_exhaustion_fails_over_once_and_blocks_double_cooldown() -> None:
    clear_agy_quota_cooldowns()
    pin = company_brief_generation_pin()
    attempted: list[str] = []

    def _failover_runner(_prompt: str, *, model: str, **_kwargs):
        attempted.append(model)
        if model == pin.model:
            raise AgyQuotaExhaustedError("429 quota exhausted on primary")
        return SimpleNamespace(
            model_reported=model,
            response="Grounded failover output",
            structured_output=None,
            usage={"prompt_tokens": 20, "completion_tokens": 15, "total_tokens": 35},
            conversation_id="conv-failover",
        )

    res = invoke_ide_cli_company_brief(
        prompt="Generate brief",
        run_id="r-failover",
        trace_id="t-failover",
        agy_runner=_failover_runner,
    )
    assert attempted == [pin.model, pin.quota_failover_model]
    assert res.model == pin.quota_failover_model
    assert res.receipt["terminal_status"] == "SUCCESS"

    clear_agy_quota_cooldowns()
    with pytest.raises(AppsResearchProviderGatewayError) as both_exhausted:
        invoke_ide_cli_company_brief(
            prompt="Generate brief",
            run_id="r-exhausted",
            trace_id="t-exhausted",
            agy_runner=lambda *_a, **_k: (_ for _ in ()).throw(
                AgyQuotaExhaustedError("rate limit exceeded")
            ),
        )
    assert both_exhausted.value.receipt["terminal_status"] == "QUOTA_EXHAUSTED"
    clear_agy_quota_cooldowns()


def test_unavailable_ide_cli_fails_closed_without_fake_bypass(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    clear_agy_quota_cooldowns()
    monkeypatch.setattr(gateway, "ide_cli_ready", lambda **_kwargs: (False, "agy binary not found"))
    with pytest.raises(AppsResearchProviderGatewayError) as exc_info:
        invoke_ide_cli_judge(prompt="Evaluate brief", run_id="r-unavail", trace_id="t-unavail")
    assert exc_info.value.receipt["terminal_status"] == "IDE_CLI_UNAVAILABLE"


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
