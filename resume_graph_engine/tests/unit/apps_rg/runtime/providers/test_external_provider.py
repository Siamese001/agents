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


def _anthropic_message_start() -> bytes:
    return (
        f'data: {{"type":"message_start","message":{{"model":"{pins.CLAUDE_GENERATOR_MODEL}"}}}}\n'
    ).encode()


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


def test_external_provider_blocks_without_credentials_and_does_not_call_transport() -> None:
    def _transport(_request):
        raise AssertionError("transport should not be called without credentials")

    provider = ExternalProvider(
        provider_profile=ProviderProfile.EXTERNAL_OPENAI,
        model=pins.RESEARCH_GENERATOR_MODEL,
        transport=_transport,
        environ={},
    )

    result = provider.generate(_compiled_prompt(), token_budget=50)

    assert result.runtime_generation_status == "BLOCKED"
    assert result.provider_attempted is False
    assert result.provider_available is False
    assert "OPENAI_API_KEY" in str(result.exact_provider_error)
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


def test_direct_anthropic_messages_endpoint_supports_native_cache_directives() -> None:
    provider = ExternalProvider(
        provider_profile=ProviderProfile.EXTERNAL_CLAUDE,
        model=pins.CLAUDE_GENERATOR_MODEL,
        environ={"ANTHROPIC_API_KEY": "test-key"},
    )

    assert provider._native_anthropic_prompt_cache_capability({}) == (
        True,
        "direct_anthropic_messages_api",
    )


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


def test_anthropic_messages_transport_omits_temperature_for_sonnet5(monkeypatch) -> None:
    from apps_rg.runtime.providers import ide_cli_generation as icg

    captured: dict[str, object] = {}

    class _StreamResponse:
        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

        def __iter__(self):
            return iter(
                [
                    b'data: {"type":"message_start","message":{"model":"claude-sonnet-5"}}\n',
                    b'data: {"type":"content_block_delta","delta":{"type":"text_delta","text":"{}"}}\n',
                    b'data: {"type":"message_stop"}\n',
                ]
            )

    def _urlopen(req, timeout):
        captured["timeout"] = timeout
        captured["body"] = json.loads(req.data.decode("utf-8"))
        return _StreamResponse()

    monkeypatch.setattr(icg, "forbidden_vendor_families", lambda: ())
    monkeypatch.setattr(subject.urllib.request, "urlopen", _urlopen)
    provider = ExternalProvider(
        provider_profile=ProviderProfile.EXTERNAL_CLAUDE,
        model="claude-sonnet-5",
        environ={"ANTHROPIC_API_KEY": "test-key"},
    )

    response = provider._anthropic_messages_transport(
        {"prompt": "Return JSON", "max_tokens": 20, "temperature": 0.4}
    )

    assert response["text"] == "{}"
    assert captured["body"]["model"] == "claude-sonnet-5"
    assert "temperature" not in captured["body"]
    assert captured["body"]["thinking"] == {"type": "adaptive", "display": "omitted"}
    assert captured["body"]["output_config"] == {"effort": "low"}


def test_anthropic_messages_transport_uses_explicit_section_effort(monkeypatch) -> None:
    from apps_rg.runtime.providers import ide_cli_generation as icg

    captured: dict[str, object] = {}

    class _StreamResponse:
        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

        def __iter__(self):
            return iter(
                [
                    b'data: {"type":"message_start","message":{"model":"claude-sonnet-5"}}\n',
                    b'data: {"type":"content_block_delta","delta":{"type":"text_delta","text":"{}"}}\n',
                    b'data: {"type":"message_stop"}\n',
                ]
            )

    def _urlopen(req, timeout):
        captured["body"] = json.loads(req.data.decode("utf-8"))
        return _StreamResponse()

    monkeypatch.setattr(icg, "forbidden_vendor_families", lambda: ())
    monkeypatch.setattr(subject.urllib.request, "urlopen", _urlopen)
    provider = ExternalProvider(
        provider_profile=ProviderProfile.EXTERNAL_CLAUDE,
        model="claude-sonnet-5",
        environ={"ANTHROPIC_API_KEY": "test-key", "APPS_RG_ANTHROPIC_EFFORT": "low"},
    )

    provider._anthropic_messages_transport(
        {
            "prompt": "Return JSON",
            "max_tokens": 20,
            "temperature": 0.4,
            "reasoning_effort": "high",
        }
    )

    assert captured["body"]["output_config"] == {"effort": "high"}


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


def test_openai_responses_transport_uses_explicit_section_effort(monkeypatch) -> None:
    captured: dict[str, object] = {}

    class _Response:
        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

        def read(self):
            return json.dumps({"model": _LEGACY_OPENAI_HTTP_MODEL, "output_text": "{}"}).encode()

    def _urlopen(req, timeout):
        captured["body"] = json.loads(req.data.decode("utf-8"))
        return _Response()

    monkeypatch.setattr(subject.urllib.request, "urlopen", _urlopen)
    provider = ExternalProvider(
        provider_profile=ProviderProfile.EXTERNAL_OPENAI,
        model=_LEGACY_OPENAI_HTTP_MODEL,
        environ={"OPENAI_API_KEY": "test-key"},
    )

    provider._openai_responses_transport(
        {"prompt": "Return JSON", "max_tokens": 20, "reasoning_effort": "medium"}
    )

    assert captured["body"]["reasoning"] == {"effort": "medium"}
    assert "temperature" not in captured["body"]


def test_anthropic_messages_transport_keeps_temperature_for_sonnet4(monkeypatch) -> None:
    captured: dict[str, object] = {}

    class _StreamResponse:
        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

        def __iter__(self):
            return iter(
                [
                    b'data: {"type":"message_start","message":{"model":"claude-sonnet-4-6"}}\n',
                    b'data: {"type":"content_block_delta","delta":{"type":"text_delta","text":"{}"}}\n',
                    b'data: {"type":"message_stop"}\n',
                ]
            )

    def _urlopen(req, timeout):
        captured["body"] = json.loads(req.data.decode("utf-8"))
        return _StreamResponse()

    from apps_rg.runtime.providers import ide_cli_generation as icg

    monkeypatch.setattr(icg, "forbidden_vendor_families", lambda: ())
    monkeypatch.setattr(subject.urllib.request, "urlopen", _urlopen)
    provider = ExternalProvider(
        provider_profile=ProviderProfile.EXTERNAL_CLAUDE,
        model="claude-sonnet-4-6",
        environ={"ANTHROPIC_API_KEY": "test-key"},
    )

    provider._anthropic_messages_transport(
        {"prompt": "Return JSON", "max_tokens": 20, "temperature": 0.4}
    )

    assert captured["body"]["temperature"] == 0.4
    assert "thinking" not in captured["body"]
    assert "output_config" not in captured["body"]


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


def test_anthropic_messages_transport_preserves_system_and_user_messages(monkeypatch) -> None:
    captured: dict[str, object] = {}

    class _StreamResponse:
        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

        def __iter__(self):
            return iter(
                [
                    _anthropic_message_start(),
                    b'data: {"type":"content_block_delta","delta":{"type":"text_delta","text":"{}"}}\n',
                    b'data: {"type":"message_stop"}\n',
                ]
            )

    def _urlopen(req, timeout):
        captured["body"] = json.loads(req.data.decode("utf-8"))
        return _StreamResponse()

    monkeypatch.setattr(subject.urllib.request, "urlopen", _urlopen)
    provider = ExternalProvider(
        provider_profile=ProviderProfile.EXTERNAL_CLAUDE,
        model=pins.CLAUDE_GENERATOR_MODEL,
        environ={"ANTHROPIC_API_KEY": "test-key"},
    )

    provider._anthropic_messages_transport(
        {
            "prompt": "fallback prompt",
            "max_tokens": 20,
            "temperature": 0.4,
            "messages": [
                {"role": "system", "content": "Return compact JSON only."},
                {"role": "user", "content": "Build competencies JSON."},
            ],
        }
    )

    assert captured["body"]["system"] == "Return compact JSON only."
    assert captured["body"]["messages"] == [
        {"role": "user", "content": "Build competencies JSON."}
    ]


def test_anthropic_messages_transport_does_not_duplicate_system_only_prompt(monkeypatch) -> None:
    captured: dict[str, object] = {}

    class _StreamResponse:
        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

        def __iter__(self):
            return iter(
                [
                    _anthropic_message_start(),
                    b'data: {"type":"content_block_delta","delta":{"type":"text_delta","text":"{}"}}\n',
                    b'data: {"type":"message_stop"}\n',
                ]
            )

    def _urlopen(req, timeout):
        captured["body"] = json.loads(req.data.decode("utf-8"))
        return _StreamResponse()

    monkeypatch.setattr(subject.urllib.request, "urlopen", _urlopen)
    provider = ExternalProvider(
        provider_profile=ProviderProfile.EXTERNAL_CLAUDE,
        model=pins.CLAUDE_GENERATOR_MODEL,
        environ={"ANTHROPIC_API_KEY": "test-key"},
    )

    provider._anthropic_messages_transport(
        {
            "prompt": "system: System guard.",
            "max_tokens": 20,
            "temperature": 0.4,
            "messages": [{"role": "system", "content": "System guard."}],
        }
    )

    assert captured["body"]["system"] == "System guard."
    assert captured["body"]["messages"] == [
        {"role": "user", "content": subject.ANTHROPIC_SYSTEM_ONLY_USER_PROMPT}
    ]
    assert captured["body"]["messages"][0]["content"] != "system: System guard."


def test_anthropic_stream_default_uses_one_long_lived_wall_budget(monkeypatch) -> None:
    calls = {"count": 0}

    def _urlopen(req, timeout):
        calls["count"] += 1
        assert timeout <= 235.0
        assert timeout > 234.0
        raise TimeoutError("read timed out")

    monkeypatch.setattr(subject.urllib.request, "urlopen", _urlopen)
    monkeypatch.setattr(subject.time, "sleep", lambda *_args, **_kwargs: None)
    monkeypatch.delenv("APPS_RG_STREAM_READ_TIMEOUT_S", raising=False)
    monkeypatch.delenv("APPS_RG_STREAM_ATTEMPTS", raising=False)
    provider = ExternalProvider(
        provider_profile=ProviderProfile.EXTERNAL_CLAUDE,
        model=pins.CLAUDE_GENERATOR_MODEL,
        environ={"ANTHROPIC_API_KEY": "test-key"},
    )

    with pytest.raises(TimeoutError):
        provider._anthropic_messages_transport(
            {"prompt": "Return JSON", "max_tokens": 20, "temperature": 0.4, "timeout_seconds": 240}
        )

    assert calls["count"] == 2


def test_anthropic_stream_never_replays_after_response_started(monkeypatch) -> None:
    calls = {"count": 0}

    class _StartedThenStalled:
        headers = {"request-id": "req-started"}
        status = 200

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

        def __iter__(self):
            yield _anthropic_message_start()
            raise TimeoutError("read body timed out")

    def _urlopen(req, timeout):
        calls["count"] += 1
        return _StartedThenStalled()

    monkeypatch.setattr(subject.urllib.request, "urlopen", _urlopen)
    monkeypatch.setenv("APPS_RG_STREAM_READ_TIMEOUT_S", "5")
    monkeypatch.setenv("APPS_RG_STREAM_ATTEMPTS", "3")
    provider = ExternalProvider(
        provider_profile=ProviderProfile.EXTERNAL_CLAUDE,
        model=pins.CLAUDE_GENERATOR_MODEL,
        environ={"ANTHROPIC_API_KEY": "test-key"},
    )

    with pytest.raises(TimeoutError):
        provider._anthropic_messages_transport(
            {"prompt": "Return JSON", "max_tokens": 20, "temperature": 0.4}
        )

    assert calls["count"] == 1


def test_anthropic_stream_attempt_override_is_hard_capped_at_two(monkeypatch) -> None:
    calls = {"count": 0}

    def _urlopen(_request, timeout):
        assert timeout > 0
        calls["count"] += 1
        raise OSError("pre-response transport failure")

    monkeypatch.setattr(subject.urllib.request, "urlopen", _urlopen)
    monkeypatch.setattr(subject.time, "sleep", lambda *_args, **_kwargs: None)
    monkeypatch.setenv("APPS_RG_STREAM_ATTEMPTS", "99")
    provider = ExternalProvider(
        provider_profile=ProviderProfile.EXTERNAL_CLAUDE,
        model=pins.CLAUDE_GENERATOR_MODEL,
        environ={"ANTHROPIC_API_KEY": "test-key"},
    )

    with pytest.raises(OSError, match="pre-response transport failure"):
        provider._anthropic_messages_transport(
            {"prompt": "Return JSON", "max_tokens": 20, "temperature": 0.4}
        )

    assert calls["count"] == 2


def test_external_provider_requires_explicit_model() -> None:
    with pytest.raises(Exception, match="requires an explicit model"):
        ExternalProvider(provider_profile=ProviderProfile.EXTERNAL_OPENAI, environ={})
