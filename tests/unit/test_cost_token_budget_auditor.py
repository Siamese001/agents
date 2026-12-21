"""Unit tests for Wave 4 Budgets, Retries, Compaction & Observability."""

from __future__ import annotations

import json
from pathlib import Path


def test_budget_config_and_stop_reason_projections() -> None:
    """Verify BudgetConfig and StopReason projections across all 4 token governors."""
    from agents.context.budgeting import TokenBudget as ContextTokenBudget
    from apps_model_telemetry.token_budget_governor import TokenBudgetPolicy
    from apps_rg.runtime.model_token_governor import apps_rg_antigravity_budget_config
    from infrastructure.live_governor import (
        BudgetScope,
        LiveTokenGovernor,
        StopReason,
    )

    ctx_budget = ContextTokenBudget(max_total_tokens=4000, reserved_output_tokens=1000)
    cfg_forward = ctx_budget.to_antigravity_budget_config(scope="forward_looking")
    assert cfg_forward.max_input_tokens == 3000
    assert cfg_forward.max_output_tokens == 1000
    assert cfg_forward.scope == BudgetScope.FORWARD_LOOKING
    assert ctx_budget.to_compaction_config(ratio=0.8)["token_threshold"] == 2400

    pol = TokenBudgetPolicy(
        chars_per_token_estimate=4,
        safety_multiplier=1.1,
        max_input_tokens_per_attempt=48000,
        max_reserved_tokens_per_run=300000,
    )
    pol_cfg = pol.to_antigravity_budget_config(max_output_tokens=8192)
    assert pol_cfg.max_input_tokens == 48000
    assert pol_cfg.max_total_tokens == 300000

    rg_cfg = apps_rg_antigravity_budget_config(max_output_tokens=4096)
    assert getattr(rg_cfg, "max_output_tokens", 0) == 4096

    assert LiveTokenGovernor.inspect_stop_reason({"stop_reason": "MAX_TOTAL_TOKENS"}) == StopReason.MAX_TOTAL_TOKENS


def test_retry_compaction_persistence_and_runtime_boundary() -> None:
    """Verify RetryConfig.benchmark(), CompactionConfig, and runtime-boundary.json."""
    from tools.agent_runtime_auditor import (
        CompactionConfig,
        OnToolErrorHook,
        RetryConfig,
        run_agent_runtime_audit,
    )

    bench = RetryConfig.benchmark()
    assert bench.api_retry >= 3
    assert bench.model_output_retry >= 2
    assert CompactionConfig(token_threshold=1500).token_threshold == 1500

    hook = OnToolErrorHook(handler=lambda exc: {"recovered": isinstance(exc, (ValueError, ConnectionError))})
    assert hook.handler(ValueError("bad arg"))["recovered"] is True

    repo_root = Path(__file__).resolve().parents[2]
    boundary = json.loads((repo_root / ".antigravity" / "runtime-boundary.json").read_text(encoding="utf-8"))
    assert "app_data_dir" in boundary
    assert "save_dir" in boundary
    assert "workspaces" in boundary

    audit_report = run_agent_runtime_audit(repo_root)
    assert audit_report["is_clean"] is True


def test_record_llm_call_thought_tokens_and_retired_vendor_refusal(tmp_path: Path) -> None:
    """Reasoning tokens are recorded from OpenAI-shaped usage; a Gemini model is recorded but never priced."""
    from apps_model_telemetry.telemetry_facade import record_llm_call

    usage = {
        "input_tokens": 1000,
        "output_tokens": 250,
        "output_tokens_details": {"reasoning_tokens": 150},
        "input_tokens_details": {"cached_tokens": 400},
        "total_tokens": 1400,
    }
    rec = record_llm_call(
        artifact_dir=tmp_path,
        provider="openai_cli",
        model="gpt-6.2-sol",  # guardian: allow-model-id -- unit test fixture
        request_digest="req_wave4",
        usage=usage,
        run_id="wave4_test",
        stage="L2",
    )
    assert rec["thought_tokens"] == 150
    assert rec["prompt_tokens"] == 1000
    assert rec["cached_tokens"] == 400

    refused = record_llm_call(
        artifact_dir=tmp_path,
        provider="google",
        model="gemini-2.5-flash",  # guardian: allow-model-id -- retired-vendor refusal fixture
        request_digest="req_wave4_retired",
        usage=usage,
        run_id="wave4_test",
        stage="L2",
    )
    assert refused["cost_usd"] is None
    assert refused["pricing_version"] == "refused_retired_vendor"
