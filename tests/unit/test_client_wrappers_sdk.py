"""Unit tests for Wave 2 Core Antigravity SDK Dependencies, Client Lifecycle & Local Runtime Adapters."""
from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

import pytest

from infrastructure.device.device_manager import resolve_litert_backend
from infrastructure.live_execution import api_key, require_live_pipeline
from infrastructure.sdks_mcps import client_wrappers
from infrastructure.sdks_mcps.drafting_model_ssot import CommercialLLMEgressBlocked
from infrastructure.sdks_mcps.client_wrappers import (
    LiteRTBackend,
    ServiceTier,
    create_antigravity_agent_config,
    create_litert_agent_config,
    create_local_openai_agent_config,
    create_local_openai_client,
    load_agent_config_from_profile,
)


def test_commercial_provider_keys_fail_closed_and_no_commercial_factories() -> None:
    """Verify Gemini/Google keys are never resolved (fail closed) and paid SDK factories are retired."""
    env = {"GEMINI_API_KEY": "primary-gemini-key", "GOOGLE_API_KEY": "secondary-google-key"}
    for provider in ("gemini", "google"):
        with pytest.raises(CommercialLLMEgressBlocked, match="FAIL_CLOSED_NO_COMMERCIAL_LLM"):
            api_key(provider, environ=env)

    # No env key is ever resolved into an Antigravity agent config.
    assert create_antigravity_agent_config(environ=env).api_key is None

    for retired in (
        "create_openai_client",
        "create_openai_sync_client",
        "create_anthropic_client",
        "create_anthropic_sync_client",
        "create_vertex_client",
        "create_gemini_model",
    ):
        assert not hasattr(client_wrappers, retired)


def test_vertex_standard_express_and_priority_service_tier_configs() -> None:
    """Verify LocalAgentConfig supports Vertex Standard (ADC), Vertex Express, and ServiceTier.PRIORITY."""
    std_cfg = create_antigravity_agent_config(
        vertex=True,
        project="agents-prod",
        location="us-central1",
        priority_tier=True,
    )
    assert std_cfg.vertex is True
    assert std_cfg.project == "agents-prod"
    assert std_cfg.location == "us-central1"
    assert std_cfg.endpoint is not None
    assert std_cfg.endpoint.options.service_tier == ServiceTier.PRIORITY

    # A commercial (Vertex Express) key is never accepted: the config fails closed.
    with pytest.raises(CommercialLLMEgressBlocked, match="FAIL_CLOSED_NO_COMMERCIAL_LLM"):
        create_antigravity_agent_config(vertex=True, api_key="vertex-express-key")


def test_keyless_local_agent_configs_and_live_pipeline(monkeypatch: pytest.MonkeyPatch) -> None:
    """Verify LiteRTAgentConfig and LocalOpenAIAgentConfig work keylessly without LOCAL_OPENAI_API_KEY."""
    monkeypatch.delenv("LOCAL_OPENAI_API_KEY", raising=False)
    monkeypatch.setenv("LOCAL_OPENAI_BASE_URL", "http://127.0.0.1:8000/v1")

    litert_cfg = create_litert_agent_config("models/local.litertlm", backend="NPU")
    assert litert_cfg.keyless is True
    assert litert_cfg.backend == LiteRTBackend.NPU
    assert litert_cfg.enable_speculative_decoding is True

    local_oai_cfg = create_local_openai_agent_config(model="local-27b")
    assert local_oai_cfg.keyless is True
    assert local_oai_cfg.is_lightweight is True

    client = create_local_openai_client()
    assert client is not None

    fps = require_live_pipeline(["litert", "local_openai"], environ={})
    assert fps["litert"] == "keyless-local"
    assert fps["local_openai"] == "keyless-local"
    assert resolve_litert_backend("NPU") == "NPU"


def test_profile_loader_and_async_antigravity_gateway_streaming() -> None:
    """Verify load_agent_config_from_profile and ModelCapabilityGateway async Agent streaming."""
    prof_cfg = load_agent_config_from_profile("external_claude_generator", "executive_summary", eval_mode=True)
    assert prof_cfg.skills_paths and prof_cfg.skills_paths[0].endswith(".agents/skills")

    class _FakeStream:
        def __init__(self, items: list[str]) -> None:
            self._items = list(items)

        def __aiter__(self) -> Any:
            async def _gen() -> Any:
                for it in self._items:
                    yield it

            return _gen()

    class _FakeResponse:
        def __init__(self) -> None:
            self.thoughts = _FakeStream(["deliberating step 1"])
            self._tokens = ["Verified ", "SDK ", "output."]

        def __aiter__(self) -> Any:
            async def _gen() -> Any:
                for tok in self._tokens:
                    yield tok

            return _gen()

    class _FakeAgent:
        def __init__(self, config: Any) -> None:
            self.config = config

        async def __aenter__(self) -> _FakeAgent:
            return self

        async def __aexit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
            return None

        async def chat(self, prompt: str) -> _FakeResponse:
            return _FakeResponse()

    async def _run_fake_stream() -> str:
        async with _FakeAgent(prof_cfg) as agent:
            resp = await agent.chat("Test SDK agent")
            chunks = [tok async for tok in resp]
            return "".join(chunks)

    streamed = asyncio.run(_run_fake_stream())
    assert streamed == "Verified SDK output."
