"""Unified preflight validator for keyless live execution (Claude CLI drafting, OpenAI CLI judging)."""

from __future__ import annotations

import os
import sys
from typing import Sequence

from infrastructure.live_execution import (
    LiveExecutionError,
    load_agent_environment,
    require_live_pipeline,
)
from infrastructure.sdks_mcps.drafting_model_ssot import CommercialLLMEgressBlocked

DEFAULT_LIVE_PROVIDERS: tuple[str, ...] = ("ide_cli",)


def _is_test_mode() -> bool:
    return bool(os.environ.get("PYTEST_CURRENT_TEST") or ("pytest" in sys.modules))


def perform_live_preflight(
    providers: Sequence[str] = DEFAULT_LIVE_PROVIDERS,
) -> dict[str, str]:
    """Execute fail-closed IDE CLI readiness and mock flag validation before running engine pipelines.

    Returns:
        Mapping of provider -> safe readiness fingerprint (never raw credentials).
    """
    load_agent_environment()
    return require_live_pipeline(providers)


def assert_engine_live_preflight(
    engine: str,
    providers: Sequence[str] = DEFAULT_LIVE_PROVIDERS,
    *,
    is_demo: bool = False,
    allow_offline: bool = False,
) -> dict[str, str]:
    """Validate live posture for CLI command invocation.

    In test environments (active pytest runner), validation is bypassed.
    In production environments, any mock flag or missing IDE CLI readiness raises LiveExecutionError,
    and any commercial LLM provider raises CommercialLLMEgressBlocked (FAIL_CLOSED_NO_COMMERCIAL_LLM).
    """
    if _is_test_mode():
        return {}
    if allow_offline:
        providers = ()
    elif is_demo:
        providers = DEFAULT_LIVE_PROVIDERS
    try:
        return perform_live_preflight(providers=providers)
    except (LiveExecutionError, CommercialLLMEgressBlocked) as exc:
        sys.stderr.write(f"\n[FATAL] Live Execution Preflight Failed for '{engine}':\n  {exc}\n\n")
        raise
