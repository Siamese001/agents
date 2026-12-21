"""Keyless local inference wrappers and CLI transports package."""

from __future__ import annotations

from .client_wrappers import (
    LiteRTAgentConfig,
    LiteRTBackend,
    LocalOpenAIAgentConfig,
    create_litert_agent_config,
    create_local_openai_agent_config,
    create_local_openai_client,
    create_local_openai_sync_client,
)

__all__ = [
    "LiteRTAgentConfig",
    "LiteRTBackend",
    "LocalOpenAIAgentConfig",
    "create_litert_agent_config",
    "create_local_openai_agent_config",
    "create_local_openai_client",
    "create_local_openai_sync_client",
]

__version__ = "2.0.0"
__description__ = "Keyless Antigravity IDE and local OpenAI/LiteRT wrappers"
