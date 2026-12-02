"""Keyless Antigravity SDK and local inference wrappers package."""

from __future__ import annotations

from .client_wrappers import (
    GeminiAPIEndpoint,
    GeminiModelOptions,
    LiteRTAgentConfig,
    LiteRTBackend,
    LocalAgentConfig,
    LocalOpenAIAgentConfig,
    ServiceTier,
    create_antigravity_agent_config,
    create_litert_agent_config,
    create_local_openai_agent_config,
    create_local_openai_client,
    create_local_openai_sync_client,
    load_agent_config_from_profile,
)

__all__ = [
    "GeminiAPIEndpoint",
    "GeminiModelOptions",
    "LiteRTAgentConfig",
    "LiteRTBackend",
    "LocalAgentConfig",
    "LocalOpenAIAgentConfig",
    "ServiceTier",
    "create_antigravity_agent_config",
    "create_litert_agent_config",
    "create_local_openai_agent_config",
    "create_local_openai_client",
    "create_local_openai_sync_client",
    "load_agent_config_from_profile",
]

__version__ = "2.0.0"
__description__ = "Keyless Antigravity IDE and local OpenAI/LiteRT wrappers"
