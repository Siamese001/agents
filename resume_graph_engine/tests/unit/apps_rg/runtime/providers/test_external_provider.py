from __future__ import annotations

import json
from types import SimpleNamespace

from tests.helpers import apps_rg_model_pins as pins

import pytest

from apps_rg.runtime.providers import external_provider as subject
from apps_rg.runtime.providers.external_provider import ExternalProvider
from apps_rg.runtime.providers.provider_gateway import ProviderProfile


def _compiled_prompt() -> SimpleNamespace:
    return SimpleNamespace(
        prompt_blocks=(
            SimpleNamespace(role="system", content="System guard."),
            SimpleNamespace(role="user", content="Write one bullet."),
        ),
        system_preamble="Fallback system",
        user_instruction="Fallback user",
    )


def test_prompt_text_prefers_prompt_blocks() -> None:
    assert subject._prompt_text(_compiled_prompt()) == (
        "system: System guard.\nuser: Write one bullet."
    )


def test_prompt_text_falls_back_to_preamble_and_instruction() -> None:
    compiled = SimpleNamespace(
        prompt_blocks=(),
        system_preamble="System preamble.",
        user_instruction="User instruction.",
    )

    assert subject._prompt_text(compiled) == "System preamble.\nUser instruction."


def test_coerce_timeout_seconds_uses_default_for_invalid_values() -> None:
    assert subject._coerce_timeout_seconds("12.5") == 12.5
    assert subject._coerce_timeout_seconds(None) == subject.DEFAULT_EXTERNAL_PROVIDER_TIMEOUT_SECONDS
    assert subject._coerce_timeout_seconds("bad") == subject.DEFAULT_EXTERNAL_PROVIDER_TIMEOUT_SECONDS
    assert subject._coerce_timeout_seconds(0) == subject.DEFAULT_EXTERNAL_PROVIDER_TIMEOUT_SECONDS
    assert subject._coerce_timeout_seconds(-1) == subject.DEFAULT_EXTERNAL_PROVIDER_TIMEOUT_SECONDS


def test_external_provider_blocks_keyed_default_transport_without_reading_keys() -> None:
    """A pin outside the keyless CLI transports fails closed; no provider key is read or required."""
    provider = ExternalProvider(
        provider_profile=ProviderProfile.EXTERNAL_OPENAI,
        model=pins.RESEARCH_GENERATOR_MODEL,
        environ={"OPENAI_API_KEY": "must-not-be-read-secret"},
    )

    result = provider.generate(_compiled_prompt(), token_budget=50)

    assert result.runtime_generation_status == "BLOCKED"
    assert result.provider_attempted is False
    assert result.provider_available is False
    assert "FAIL_CLOSED_NO_COMMERCIAL_LLM" in str(result.exact_provider_error)
    assert "must-not-be-read-secret" not in str(result.exact_provider_error)
    assert result.provider_response is not None
    assert result.provider_response["attempt_started_at_utc"]
    assert result.provider_response["attempt_completed_at_utc"]
    spans = result.provider_response["provider_attempt_spans"]
    assert len(spans) == 1
    assert spans[0]["schema_version"] == "apps_rg_provider_attempt_span_v1"
    assert spans[0]["provider"] == "external_openai"
    assert spans[0]["provider_attempted"] is False
    assert spans[0]["runtime_generation_status"] == "BLOCKED"
    assert spans[0]["duration_seconds"] is not None


def test_external_provider_threads_request_to_injected_transport() -> None:
    captured: dict[str, object] = {}

    def _transport(request):
        captured.update(request)
        return {"text": "Generated section.", "model": "external-test-model"}

    provider = ExternalProvider(
        provider_profile=ProviderProfile.EXTERNAL_OPENAI,
        model="external-test-model",
        base_url="https://provider.example.test/responses",
        transport=_transport,
        environ={"OPENAI_API_KEY": "test-key"},
    )

    result = provider.generate(
        _compiled_prompt(),
        token_budget=88,
        temperature=0.21,
        timeout_seconds="6.5",
    )

    assert result.runtime_generation_status == "REAL_LLM"
    assert result.raw_model_output == "Generated section."
    assert result.provider_requested == "external_openai"
    assert result.model == "external-test-model"
    assert result.provider_response is not None
    assert result.provider_response["request_digest"]
    assert result.provider_response["attempt_started_at_utc"]
    assert result.provider_response["attempt_completed_at_utc"]
    assert result.provider_response["transport_response"]["text"] == "Generated section."
    spans = result.provider_response["provider_attempt_spans"]
    assert len(spans) == 1
    assert spans[0]["provider"] == "external_openai"
    assert spans[0]["model"] == "external-test-model"
    assert spans[0]["runtime_generation_status"] == "REAL_LLM"
    assert spans[0]["timeout_seconds"] == 6.5
    assert spans[0]["token_budget"] == 88
    assert result.provider_response["provider_attempt_timing_summary"]["span_count"] == 1
    assert captured == {
        "provider_profile": "external_openai",
        "model": "external-test-model",
        "prompt": "system: System guard.\nuser: Write one bullet.",
        "messages": [
            {"role": "system", "content": "System guard."},
            {"role": "user", "content": "Write one bullet."},
        ],
        "max_tokens": 88,
        "temperature": 0.21,
        "base_url": "https://provider.example.test/responses",
        "timeout_seconds": 6.5,
        "progress_sink": {},
    }


def _compiled_prompt_with_anthropic_cache() -> SimpleNamespace:
    compiled = _compiled_prompt()
    compiled.anthropic_payload = {
        "system": [
            {
                "type": "text",
                "text": "Stable system rules.",
                "cache_control": {"type": "ephemeral"},
            }
        ],
        "messages": [{"role": "user", "content": "Write one bullet."}],
    }
    compiled.anthropic_cache_receipt_seed = {"cache_enabled": True}
    return compiled


def test_custom_anthropic_transport_does_not_receive_cache_directives_without_capability() -> None:
    captured: dict[str, object] = {}

    def _transport(request):
        captured.update(request)
        return {"text": "Generated section.", "model": pins.CLAUDE_GENERATOR_MODEL}

    provider = ExternalProvider(
        provider_profile=ProviderProfile.EXTERNAL_CLAUDE,
        model=pins.CLAUDE_GENERATOR_MODEL,
        base_url="https://proxy.example.test/v1/messages",
        transport=_transport,
        environ={"ANTHROPIC_API_KEY": "test-key"},
    )

    result = provider.generate(_compiled_prompt_with_anthropic_cache(), token_budget=88)

    assert "anthropic_payload" not in captured
    assert "anthropic_cache_receipt_seed" not in captured
    assert captured["messages"] == [
        {"role": "system", "content": "System guard."},
        {"role": "user", "content": "Write one bullet."},
    ]
    assert result.provider_response is not None
    assert result.provider_response["anthropic_prompt_cache_transport"] == {
        "cache_directives_requested": True,
        "cache_directives_transmitted": False,
        "capability_source": "custom_transport_not_confirmed",
    }


def test_explicitly_cache_capable_anthropic_adapter_receives_native_payload() -> None:
    captured: dict[str, object] = {}

    def _transport(request):
        captured.update(request)
        return {"text": "Generated section.", "model": pins.CLAUDE_GENERATOR_MODEL}

    provider = ExternalProvider(
        provider_profile=ProviderProfile.EXTERNAL_CLAUDE,
        model=pins.CLAUDE_GENERATOR_MODEL,
        base_url="https://proxy.example.test/v1/messages",
        transport=_transport,
        supports_anthropic_prompt_caching=True,
        environ={"ANTHROPIC_API_KEY": "test-key"},
    )

    result = provider.generate(_compiled_prompt_with_anthropic_cache(), token_budget=88)

    assert captured["anthropic_payload"]["system"][0]["cache_control"] == {
        "type": "ephemeral"
    }
    assert result.provider_response is not None
    assert result.provider_response["anthropic_prompt_cache_transport"] == {
        "cache_directives_requested": True,
        "cache_directives_transmitted": True,
        "capability_source": "explicit_adapter_capability",
    }


def test_external_provider_threads_section_effort_to_request_and_receipt() -> None:
    captured: dict[str, object] = {}

    def _transport(request):
        captured.update(request)
        return {"text": "Generated section.", "model": pins.RESEARCH_GENERATOR_MODEL}

    provider = ExternalProvider(
        provider_profile=ProviderProfile.EXTERNAL_OPENAI,
        model=pins.RESEARCH_GENERATOR_MODEL,
        transport=_transport,
        environ={"OPENAI_API_KEY": "test-key"},
    )
    compiled = _compiled_prompt()
    compiled.reasoning_effort = "medium"

    result = provider.generate(compiled, token_budget=88)

    assert captured["reasoning_effort"] == "medium"
    assert result.provider_response is not None
    assert result.provider_response["reasoning_effort"] == "medium"


def test_external_provider_transport_errors_fail_closed() -> None:
    provider = ExternalProvider(
        provider_profile=ProviderProfile.EXTERNAL_OPENAI,
        model=pins.RESEARCH_GENERATOR_MODEL,
        transport=lambda _request: (_ for _ in ()).throw(OSError("down")),
        environ={"OPENAI_API_KEY": "test-key"},
    )

    result = provider.generate(_compiled_prompt(), token_budget=10)

    assert result.runtime_generation_status == "BLOCKED"
    assert result.provider_attempted is True
    assert result.provider_available is False
    assert "ProviderGatewayError" in str(result.exact_provider_error)
    assert result.provider_response is not None
    assert result.provider_response["attempt_started_at_utc"]
    assert result.provider_response["attempt_completed_at_utc"]
    span = result.provider_response["provider_attempt_spans"][0]
    assert span["provider_attempted"] is True
    assert span["provider_available"] is False
    assert span["runtime_generation_status"] == "BLOCKED"
    assert "ProviderGatewayError" in span["exact_provider_error"]


def test_external_provider_json_errors_fail_closed() -> None:
    provider = ExternalProvider(
        provider_profile=ProviderProfile.EXTERNAL_OPENAI,
        model=pins.RESEARCH_GENERATOR_MODEL,
        transport=lambda _request: (_ for _ in ()).throw(
            json.JSONDecodeError("bad", "{}", 0)
        ),
        environ={"OPENAI_API_KEY": "test-key"},
    )

    result = provider.generate(_compiled_prompt(), token_budget=10)

    assert result.runtime_generation_status == "BLOCKED"
    assert result.provider_attempted is True
    assert result.provider_available is False
    assert "JSONDecodeError" in str(result.exact_provider_error)


def test_explicit_section_effort_overrides_native_payload_effort() -> None:
    body = {
        "model": "claude-sonnet-5",
        "output_config": {"effort": "low"},
    }

    subject.apply_anthropic_adaptive_thinking_config(
        body,
        {"APPS_RG_ANTHROPIC_EFFORT": "low"},
        effort="high",
    )

    assert body["output_config"] == {"effort": "high"}


# Legacy keyed OpenAI HTTP plumbing only (fail-closed in product config; the unit conftest lifts it).
_LEGACY_OPENAI_HTTP_MODEL = "gpt-5.6-luna"


def test_external_provider_empty_text_fails_closed_with_stop_details() -> None:
    def _transport(_request):
        return {
            "text": "",
            "model": pins.CLAUDE_GENERATOR_MODEL,
            "transport_timing": {"raw_output_chars": 0},
            "raw_response": {
                "stop_reason": "max_tokens",
                "usage": {
                    "output_tokens_details": {"thinking_tokens": 2048},
                },
            },
        }

    provider = ExternalProvider(
        provider_profile=ProviderProfile.EXTERNAL_CLAUDE,
        model=pins.CLAUDE_GENERATOR_MODEL,
        transport=_transport,
        environ={"ANTHROPIC_API_KEY": "test-key"},
    )

    result = provider.generate(_compiled_prompt(), token_budget=2048)

    assert result.runtime_generation_status == "BLOCKED"
    assert result.provider_available is False
    assert "External provider returned empty text" in str(result.exact_provider_error)
    assert "stop_reason=max_tokens" in str(result.exact_provider_error)
    assert "thinking_tokens" in str(result.exact_provider_error)


def test_external_provider_requires_explicit_model() -> None:
    with pytest.raises(Exception, match="requires an explicit model"):
        ExternalProvider(provider_profile=ProviderProfile.EXTERNAL_OPENAI, environ={})
