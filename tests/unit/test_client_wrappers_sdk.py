"""Unit tests for Wave 2 Core Antigravity SDK Dependencies, Client Lifecycle & Local Runtime Adapters."""
from __future__ import annotations

import pytest

from infrastructure.device.device_manager import resolve_litert_backend
from infrastructure.live_execution import api_key, require_live_pipeline
from infrastructure.sdks_mcps import client_wrappers
from infrastructure.sdks_mcps.drafting_model_ssot import CommercialLLMEgressBlocked
from infrastructure.sdks_mcps.client_wrappers import (
    LiteRTBackend,
    create_litert_agent_config,
    create_local_openai_agent_config,
    create_local_openai_client,
)


def test_commercial_provider_keys_fail_closed_and_no_commercial_factories() -> None:
    """Verify Gemini/Google keys are never resolved (fail closed) and paid SDK factories are retired."""
    env = {"GEMINI_API_KEY": "primary-gemini-key", "GOOGLE_API_KEY": "secondary-google-key"}
    for provider in ("gemini", "google"):
        with pytest.raises(CommercialLLMEgressBlocked, match="FAIL_CLOSED_NO_COMMERCIAL_LLM"):
            api_key(provider, environ=env)

    for retired in (
        # The Antigravity/Gemini agent-config factories were retired with agy (12/20/2026).
        "create_antigravity_agent_config",
        "load_agent_config_from_profile",
        "LocalAgentConfig",
        "GeminiAPIEndpoint",
        "GeminiModelOptions",
        "ServiceTier",
        "create_openai_client",
        "create_openai_sync_client",
        "create_anthropic_client",
        "create_anthropic_sync_client",
        "create_vertex_client",
        "create_gemini_model",
    ):
        assert not hasattr(client_wrappers, retired)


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
