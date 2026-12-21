"""The apps_rg and ops_scripts OpenAI CLI facades: structured calls delegate to the canonical transport.

No model is called: the canonical ``run_openai_cli_structured`` is replaced by a recorder.
"""
from __future__ import annotations

import threading
from typing import Any

import pytest

from apps_rg.runtime.providers import openai_cli_transport as rg_t
from infrastructure.sdks_mcps import openai_cli_transport as canonical
from infrastructure.sdks_mcps.openai_cli_judge_pairing import load_openai_cli_judge_pairing
from ops_scripts import openai_cli_transport as ops_t

MODEL = load_openai_cli_judge_pairing().slot2().model
SCHEMA = {"type": "object", "properties": {"verdict": {"type": "string"}}}


@pytest.fixture
def recorded(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    calls: list[dict[str, Any]] = []

    def _record(prompt: str, **kwargs: Any) -> str:
        calls.append({"prompt": prompt, **kwargs})
        return "result"

    monkeypatch.setattr(canonical, "run_openai_cli_structured", _record)
    return calls


def test_facades_export_every_name_they_list() -> None:
    for module in (rg_t, ops_t):
        missing = [name for name in module.__all__ if not hasattr(module, name)]
        assert missing == [], f"{module.__name__} lists names it does not define: {missing}"
    for name in ("run_openai_cli_structured", "to_strict_schema", "CHATGPT_APP_OPENAI_CLI_BIN", "TRANSPORT_ID"):
        assert name in rg_t.__all__ and name in ops_t.__all__


def test_apps_rg_structured_call_delegates_with_the_lane_cancel_check(recorded: list[dict[str, Any]]) -> None:
    from apps_rg.runtime.providers.wallclock_http_guard import lane_cancellation_scope

    assert rg_t.run_openai_cli_structured("p", model=MODEL, json_schema=SCHEMA, effort="high", timeout_s=30) == "result"
    first = recorded[0]
    assert first["model"] == MODEL and first["json_schema"] is SCHEMA and first["effort"] == "high"
    assert first["timeout_s"] == 30 and first["openai_cli_bin"] is None
    assert first["should_cancel"] is None and first["_resolver"] is canonical.resolve_openai_cli_bin

    cancelled = threading.Event()
    with lane_cancellation_scope(cancelled):
        rg_t.run_openai_cli_structured("p", model=MODEL, json_schema=SCHEMA, openai_cli_bin="/fake/codex")
    second = recorded[1]
    assert second["openai_cli_bin"] == "/fake/codex"
    assert second["should_cancel"] is not None and second["should_cancel"]() is False
    cancelled.set()
    assert second["should_cancel"]() is True


def test_ops_scripts_structured_call_passes_the_callers_cancel_check(recorded: list[dict[str, Any]]) -> None:
    def stop() -> bool:
        return False

    ops_t.run_openai_cli_structured("p", model=MODEL, json_schema=SCHEMA, should_cancel=stop)
    assert recorded[0]["should_cancel"] is stop and recorded[0]["_resolver"] is canonical.resolve_openai_cli_bin
    assert recorded[0]["model"] == MODEL and recorded[0]["json_schema"] is SCHEMA


@pytest.mark.parametrize(
    "exc, is_quota",
    [
        (rg_t.OpenAICliQuotaExhaustedError("usage limit reached"), True),
        (rg_t.OpenAICliTransportError("OpenAI CLI exit=1: 429 Too Many Requests"), True),
        (rg_t.OpenAICliTransportError("OpenAI CLI exit=1: boom"), False),
        # A typed failure is never reclassified by a quota word in its text (for example a model slug).
        (rg_t.OpenAICliModelUnavailableError("model gpt-quota-x is not supported when using Codex"), False),
        (rg_t.OpenAICliTimeoutError("rate limit wait exceeded the budget"), False),
    ],
)
def test_quota_classification_trusts_the_error_type_first(exc: BaseException, is_quota: bool) -> None:
    assert rg_t.is_openai_cli_quota_failure(exc) is is_quota
