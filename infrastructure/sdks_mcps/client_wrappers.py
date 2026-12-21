"""Canonical keyless SDK wrapper factories (LiteRT, local OpenAI-compatible servers).

Commercial provider keys are never read. Hosted models are reached only through the keyless CLI transports
(Claude CLI drafting, OpenAI CLI judging); the Antigravity/Gemini agent-config factories were retired with agy
(12/20/2026).
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
import os
from pathlib import Path
from typing import Any

from infrastructure.live_execution import LiveExecutionError

__all__ = [
    "create_local_openai_client",
    "create_local_openai_sync_client",
    "create_litert_agent_config",
    "create_local_openai_agent_config",
    "LiteRTBackend",
    "LiteRTAgentConfig",
    "LocalOpenAIAgentConfig",
]


class LiteRTBackend(str, Enum):
    CPU = "CPU"
    GPU = "GPU"
    NPU = "NPU"


@dataclass
class LiteRTAgentConfig:
    model_path: str
    backend: LiteRTBackend = LiteRTBackend.GPU
    enable_speculative_decoding: bool = True
    keyless: bool = True


@dataclass
class LocalOpenAIAgentConfig:
    model: str
    base_url: str
    api_key: str | None = None
    is_lightweight: bool = False
    keyless: bool = True

    def lightweight(self) -> LocalOpenAIAgentConfig:
        """Enable lightweight local OpenAI execution mode without heavy workspace hooks."""
        self.is_lightweight = True
        return self


def create_litert_agent_config(
    model_path: str | Path,
    *,
    backend: LiteRTBackend | str = LiteRTBackend.GPU,
    enable_speculative_decoding: bool = True,
) -> LiteRTAgentConfig:
    """Create a keyless LiteRTAgentConfig for local .litertlm execution on GPU/NPU/CPU."""
    resolved_backend = LiteRTBackend(backend.upper()) if isinstance(backend, str) else backend
    return LiteRTAgentConfig(
        model_path=str(model_path),
        backend=resolved_backend,
        enable_speculative_decoding=enable_speculative_decoding,
        keyless=True,
    )


def create_local_openai_agent_config(
    model: str | None = None,
    base_url: str | None = None,
    *,
    lightweight: bool = True,
    api_key: str | None = None,
) -> LocalOpenAIAgentConfig:
    """Create a keyless LocalOpenAIAgentConfig(...).lightweight() without requiring LOCAL_OPENAI_API_KEY."""
    resolved_url = (base_url or os.getenv("LOCAL_OPENAI_BASE_URL") or "").strip()
    if not resolved_url:
        raise LiveExecutionError(
            "LOCAL_PROVIDER_ERROR: LOCAL_OPENAI_BASE_URL must be explicitly configured for local server execution."
        )
    resolved_model = (model or os.getenv("LOCAL_OPENAI_MODEL") or "local-default-27b").strip()
    cfg = LocalOpenAIAgentConfig(
        model=resolved_model,
        base_url=resolved_url,
        api_key=api_key or os.getenv("LOCAL_OPENAI_API_KEY"),
        keyless=True,
    )
    return cfg.lightweight() if lightweight else cfg


def create_local_openai_client(*, require_api_key: bool = False) -> Any:
    """Create an async OpenAI client configured for an explicitly declared local server (keyless by default)."""
    import openai

    base_url = os.getenv("LOCAL_OPENAI_BASE_URL")
    key = os.getenv("LOCAL_OPENAI_API_KEY")
    if not base_url or (require_api_key and not key):
        raise LiveExecutionError(
            "LOCAL_PROVIDER_ERROR: LOCAL_OPENAI_BASE_URL must be explicitly configured. "
            "Implicit fallback to localhost is prohibited in live runtime."
        )
    return openai.AsyncOpenAI(api_key=key or "keyless-local", base_url=base_url)


def create_local_openai_sync_client(*, require_api_key: bool = False) -> Any:
    """Create a sync OpenAI client configured for an explicitly declared local server (keyless by default)."""
    import openai

    base_url = os.getenv("LOCAL_OPENAI_BASE_URL")
    key = os.getenv("LOCAL_OPENAI_API_KEY")
    if not base_url or (require_api_key and not key):
        raise LiveExecutionError(
            "LOCAL_PROVIDER_ERROR: LOCAL_OPENAI_BASE_URL must be explicitly configured. "
            "Implicit fallback to localhost is prohibited in live runtime."
        )
    return openai.OpenAI(api_key=key or "keyless-local", base_url=base_url)
