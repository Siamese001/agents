"""Wave 10A apps_rg provider gateway tests."""
from __future__ import annotations

import time
import json
from types import SimpleNamespace

import pytest

from tests.helpers import apps_rg_model_pins as pins

import apps_rg.runtime.providers.external_provider as external_provider_module
import apps_rg.runtime.providers.section_provider_call as section_provider_call_module
import apps_rg.runtime.sections.section_generation as section_generation_module
from apps_rg.runtime.section_model_limits import (
    DEFAULT_EXTERNAL_CLAUDE_MODEL,
    DEFAULT_EXTERNAL_OPENAI_MODEL,
    SectionModelSSOTError,
    external_claude_generation_model,
    external_openai_generation_model,
    resolve_section_generation_model,
)
from apps_rg.runtime.sections.section_generation import build_section_request
from apps_rg.runtime.providers import (
    ExternalProvider,
    ProviderGateway,
    ProviderProfile,
    ProviderProfileNotRegisteredError,
    load_provider_profiles_config,
    resolve_provider_profile,
)
from apps_rg.runtime.providers.provider_contract import ProviderResult


def _prompt() -> SimpleNamespace:
    return SimpleNamespace(
        request_id="req-1",
        run_id="run-1",
        compilation_hash="abc123",
        prompt_blocks=(),
        system_preamble="System",
        user_instruction="Write a concise resume section.",
    )


def test_provider_profiles_config_uses_external_claude_default() -> None:
    data = load_provider_profiles_config()
    assert data["wave10a_policy"]["default_provider"] == "external_claude"
    assert data["wave10a_policy"]["external_default_status"] == "ide_gemini_default_for_apps_rg_e2e"
    profiles = data["profiles"]
    assert "default_model" not in profiles["external_openai_generator"]
    # Keyless: the external_openai profile owns no pins (narratives moved to IDE Neon High).
    assert "model_by_section" not in profiles["external_openai_generator"]
    assert profiles["external_openai_generator"]["default"] is False
    assert profiles["external_claude_generator"]["default"] is True
    assert "default_model" not in profiles["external_claude_generator"]
    assert profiles["external_claude_generator"]["model_by_section"] == {
        "competencies": "gemini-4-neon-medium",
        "slalom_bullets": "gemini-4-neon-medium",
        "unify_bullets": "gemini-4-neon-medium",
        "ibm_bullets": "gemini-4-neon-medium",
        "insurtech_bullets": "gemini-4-neon-medium",
        "ey_bullets": "gemini-4-neon-medium",
        "headline": "gemini-4-neon-medium",
        "executive_summary": "gemini-4-carbon-high",
        "slalom_narrative": "gemini-4-neon-high",
        "unify_narrative": "gemini-4-neon-high",
        "ibm_narrative": "gemini-4-neon-high",
        "insurtech_narrative": "gemini-4-neon-high",
        "ey_narrative": "gemini-4-neon-high",
    }
    assert "local_retired_provider_generator" not in profiles


def test_external_claude_competencies_pin_is_sonnet() -> None:
    assert external_claude_generation_model(section_id="competencies") == DEFAULT_EXTERNAL_CLAUDE_MODEL
    assert DEFAULT_EXTERNAL_CLAUDE_MODEL == "gemini-4-neon-medium"
    assert "haiku" not in DEFAULT_EXTERNAL_CLAUDE_MODEL


def test_external_openai_narrative_pin_is_keyless_neon_high() -> None:
    assert external_openai_generation_model(section_id="unify_narrative") == DEFAULT_EXTERNAL_OPENAI_MODEL
    assert DEFAULT_EXTERNAL_OPENAI_MODEL == "gemini-4-neon-high"


def test_competencies_primary_model_survives_anthropic_limit_signal(monkeypatch) -> None:
    assert resolve_section_generation_model("competencies") == "gemini-4-neon-medium"
    assert external_openai_generation_model(section_id="competencies") == "gemini-4-neon-medium"
    with pytest.raises(SectionModelSSOTError):
        external_openai_generation_model(section_id="unknown_section")
    monkeypatch.setenv(
        "APPS_RG_ANTHROPIC_LIMIT_PREFLIGHT",
        "credit balance too low",
    )
    # No keyed OpenAI backup exists any more: the limit signal keeps the IDE pin.
    assert external_openai_generation_model(section_id="competencies") == "gemini-4-neon-medium"


def test_section_request_uses_external_claude_section_pin() -> None:
    request, payload = build_section_request(
        messages=[{"role": "user", "content": "Return competencies JSON."}],
        prompt_hash="prompt-hash",
        input_payload_hash="input-hash",
        model=resolve_section_generation_model("competencies"),
    )

    assert request.provider_requested == "external_claude"
    assert request.model == DEFAULT_EXTERNAL_CLAUDE_MODEL
    assert payload["model"] == DEFAULT_EXTERNAL_CLAUDE_MODEL


def test_repair_generation_preserves_original_provider_profile(monkeypatch) -> None:
    _request, payload = build_section_request(
        messages=[{"role": "user", "content": "Return narrative JSON."}],
        prompt_hash="prompt-hash",
        input_payload_hash="input-hash",
        model=DEFAULT_EXTERNAL_OPENAI_MODEL,
        provider_requested="external_openai",
    )
    captured: dict[str, object] = {}

    def _call(profile, body, **kwargs):
        captured.update(profile=profile, body=body, kwargs=kwargs)
        return ProviderResult(
            provider_requested=str(profile),
            provider_attempted=True,
            provider_available=True,
            exact_provider_error=None,
            runtime_generation_status="REAL_LLM",
            model=str(body["model"]),
            raw_model_output="{}",
            provider_response={},
        )

    monkeypatch.setattr(section_generation_module, "call_section_model_provider", _call)
    monkeypatch.setattr(
        section_generation_module,
        "resolve_provider_profile",
        lambda: pytest.fail("bound repair must not re-resolve the global provider"),
    )

    section_generation_module.generate_section(payload, run_id="run-bound")

    assert captured["profile"] == "external_openai"
    assert captured["body"]["model"] == DEFAULT_EXTERNAL_OPENAI_MODEL
    assert "_provider_profile" not in captured["body"]


def test_provider_profile_resolution_defaults_to_external_claude(monkeypatch) -> None:
    monkeypatch.delenv("APPS_RG_PROVIDER_PROFILE", raising=False)
    selected = resolve_provider_profile()
    assert selected.profile == ProviderProfile.EXTERNAL_CLAUDE
    assert selected.source == "apps_rg_default_external_claude"


def test_wave10a_provider_profile_env_selects_external(monkeypatch) -> None:
    monkeypatch.setenv("APPS_RG_PROVIDER_PROFILE", "external_openai")
    selected = resolve_provider_profile()
    assert selected.profile == ProviderProfile.EXTERNAL_OPENAI
    assert selected.source == "APPS_RG_PROVIDER_PROFILE"


def test_provider_gateway_dispatches_registered_provider() -> None:
    class _Provider:
        provider_profile = ProviderProfile.EXTERNAL_CLAUDE

        def generate(
            self,
            compiled_prompt,
            *,
            token_budget: int,
            temperature: float = 0.7,
            timeout_seconds: int | float | None = None,
        ):
            return ProviderResult(
                provider_requested="external_claude",
                provider_attempted=True,
                provider_available=True,
                exact_provider_error=None,
                runtime_generation_status="REAL_LLM",
                model="m",
                raw_model_output=f"{compiled_prompt.run_id}:{token_budget}:{temperature}:{timeout_seconds}",
                provider_response={},
            )

    gateway = ProviderGateway({ProviderProfile.EXTERNAL_CLAUDE: _Provider()})
    result = gateway.generate(
        ProviderProfile.EXTERNAL_CLAUDE,
        _prompt(),
        token_budget=123,
        temperature=0.2,
        timeout_seconds=12,
    )
    assert result.raw_model_output == "run-1:123:0.2:12"


def test_provider_gateway_blocks_unregistered_profile() -> None:
    gateway = ProviderGateway()
    with pytest.raises(ProviderProfileNotRegisteredError):
        gateway.generate(ProviderProfile.EXTERNAL_OPENAI, _prompt(), token_budget=10)


def test_external_provider_fail_closed_without_credentials(monkeypatch) -> None:
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    provider = ExternalProvider(
        provider_profile=ProviderProfile.EXTERNAL_OPENAI,
        model=DEFAULT_EXTERNAL_OPENAI_MODEL,
        environ={},
    )
    result = provider.generate(_prompt(), token_budget=100)
    assert result.runtime_generation_status == "BLOCKED"
    assert result.provider_attempted is False
    assert "OPENAI_API_KEY" in str(result.exact_provider_error)


def test_external_provider_bootstraps_process_env_before_credential_gate(monkeypatch) -> None:
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    calls = {"count": 0}

    def _bootstrap(environ) -> None:
        calls["count"] += 1
        monkeypatch.setenv("OPENAI_API_KEY", "dotenv-openai")

    monkeypatch.setattr(
        external_provider_module,
        "bootstrap_process_env_if_needed",
        _bootstrap,
    )
    provider = ExternalProvider(
        provider_profile=ProviderProfile.EXTERNAL_OPENAI,
        model=DEFAULT_EXTERNAL_OPENAI_MODEL,
        transport=lambda _request: {"text": "bootstrapped output"},
    )

    result = provider.generate(_prompt(), token_budget=100)

    assert calls["count"] == 1
    assert result.runtime_generation_status == "REAL_LLM"
    assert result.raw_model_output == "bootstrapped output"


def test_external_provider_uses_injected_transport(monkeypatch) -> None:
    monkeypatch.setenv("OPENAI_API_KEY", "test-key")

    def _transport(request):
        assert request["provider_profile"] == "external_openai"
        assert request["max_tokens"] == 100
        assert request["timeout_seconds"] == external_provider_module.DEFAULT_EXTERNAL_PROVIDER_TIMEOUT_SECONDS
        return {"text": "external output", "model": "external-test-model"}

    provider = ExternalProvider(
        provider_profile=ProviderProfile.EXTERNAL_OPENAI,
        model="external-test-model",
        transport=_transport,
    )
    gateway = ProviderGateway({ProviderProfile.EXTERNAL_OPENAI: provider})

    result = gateway.generate(ProviderProfile.EXTERNAL_OPENAI, _prompt(), token_budget=100)

    assert result.runtime_generation_status == "REAL_LLM"
    assert result.raw_model_output == "external output"
    assert result.provider_requested == "external_openai"


def test_openai_responses_transport_omits_temperature_for_catalog_model(monkeypatch) -> None:
    captured: dict[str, object] = {}

    class _Response:
        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

        def read(self):
            return json.dumps({"output_text": "{\"ok\":true}", "model": "gpt-catalog"}).encode("utf-8")

    def _urlopen(req, timeout):
        captured["timeout"] = timeout
        captured["body"] = json.loads(req.data.decode("utf-8"))
        return _Response()

    monkeypatch.setattr(external_provider_module.urllib.request, "urlopen", _urlopen)
    # Legacy keyed HTTP plumbing (fail-closed in product config; the unit conftest lifts the guard).
    legacy_openai_model = "gpt-5.6-luna"
    provider = ExternalProvider(
        provider_profile=ProviderProfile.EXTERNAL_OPENAI,
        model=legacy_openai_model,
        environ={"OPENAI_API_KEY": "test"},
    )

    response = provider._openai_responses_transport(
        {"prompt": "Return JSON", "max_tokens": 20, "temperature": 0.4, "timeout_seconds": 5}
    )

    assert response["text"] == "{\"ok\":true}"
    assert captured["body"]["model"] == legacy_openai_model
    assert "temperature" not in captured["body"]


def test_section_provider_call_threads_payload_timeout_to_gateway(monkeypatch) -> None:
    calls: dict[str, object] = {}

    class _Gateway:
        def generate(
            self,
            profile,
            compiled_prompt,
            *,
            token_budget: int,
            temperature: float = 0.7,
            timeout_seconds: int | float | None = None,
        ):
            calls.update(
                {
                    "profile": profile,
                    "prompt_blocks": len(compiled_prompt.prompt_blocks),
                    "token_budget": token_budget,
                    "temperature": temperature,
                    "timeout_seconds": timeout_seconds,
                }
            )
            return ProviderResult(
                provider_requested="external_claude",
                provider_attempted=True,
                provider_available=True,
                exact_provider_error=None,
                runtime_generation_status="REAL_LLM",
                model="m",
                raw_model_output="ok",
                provider_response={},
            )

    monkeypatch.setattr(
        section_provider_call_module,
        "build_section_provider_gateway",
        lambda claude_model=None, openai_model=None: _Gateway(),
    )

    result = section_provider_call_module.call_section_model_provider(
        "external_claude",
        {
            "messages": [{"role": "user", "content": "Write one bullet."}],
            "max_tokens": 44,
            "temperature": 0.33,
            "timeout_seconds": 7,
        },
        section_id="competencies",
    )

    assert result.runtime_generation_status == "REAL_LLM"
    assert calls == {
        "profile": ProviderProfile.EXTERNAL_CLAUDE,
        "prompt_blocks": 1,
        "token_budget": 44,
        "temperature": 0.33,
        "timeout_seconds": 7,
    }


def test_external_provider_wall_clock_timeout_fails_closed(monkeypatch) -> None:
    monkeypatch.setenv("OPENAI_API_KEY", "test-key")

    def _slow_transport(_request):
        time.sleep(0.25)
        return {"text": "late output"}

    provider = ExternalProvider(
        provider_profile=ProviderProfile.EXTERNAL_OPENAI,
        model=DEFAULT_EXTERNAL_OPENAI_MODEL,
        transport=_slow_transport,
    )

    started = time.perf_counter()
    result = provider.generate(_prompt(), token_budget=100, timeout_seconds=0.01)
    elapsed = time.perf_counter() - started

    assert elapsed < 0.2
    assert result.runtime_generation_status == "BLOCKED"
    assert result.provider_attempted is True
    assert result.provider_available is False
    assert "wall-clock timeout" in str(result.exact_provider_error)


def test_external_default_routes_to_registered_external_provider(monkeypatch) -> None:
    monkeypatch.setenv("OPENAI_API_KEY", "test-key")
    provider = ExternalProvider(
        provider_profile=ProviderProfile.EXTERNAL_OPENAI,
        model=DEFAULT_EXTERNAL_OPENAI_MODEL,
        transport=lambda _request: {"text": "default external"},
    )
    gateway = ProviderGateway({ProviderProfile.EXTERNAL_OPENAI: provider})
    result = gateway.generate(ProviderProfile.EXTERNAL_DEFAULT, _prompt(), token_budget=80)
    assert result.raw_model_output == "default external"
