"""Compatibility facade re-exporting canonical `infrastructure.sdks_mcps.openai_cli_transport`."""
from __future__ import annotations

import os
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

_REPO_ROOT = str(Path(__file__).resolve().parents[1])
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)

from infrastructure.sdks_mcps import openai_cli_transport as _canonical
from infrastructure.sdks_mcps.openai_cli_transport import (
    CHATGPT_APP_OPENAI_CLI_BIN,
    OPENAI_CLI_ENV_VAR,
    OPENAI_CLI_EFFORTS,
    OPENAI_CLI_MAX_CONCURRENCY_ENV_VAR,
    DEFAULT_OPENAI_CLI_EFFORT,
    DEFAULT_OPENAI_CLI_MAX_CONCURRENCY,
    DEFAULT_OPENAI_CLI_TIMEOUT_S,
    TRANSPORT_ID,
    OpenAICliCancelledError,
    OpenAICliUnavailable,
    OpenAICliModelUnavailableError,
    OpenAICliOutputInvalidError,
    OpenAICliQuotaExhaustedError,
    OpenAICliResult,
    OpenAICliSchemaError,
    OpenAICliStrayFileError,
    OpenAICliTimeoutError,
    OpenAICliToolUseError,
    OpenAICliTransportError,
    clear_openai_cli_quota_cooldowns,
    openai_cli_identity,
    openai_cli_ready,
    is_openai_cli_model_quota_cooled_down,
    is_openai_cli_quota_error,
    mark_openai_cli_model_quota_exhausted,
    resolve_openai_cli_bin,
    resolve_openai_cli_max_concurrency,
    strict_schema_problems,
    to_strict_schema,
)


def run_openai_cli(
    prompt: str,
    model: str,
    json_schema: dict[str, Any] | None = None,
    effort: str | None = None,
    timeout_s: int = DEFAULT_OPENAI_CLI_TIMEOUT_S,
    openai_cli_bin: str | os.PathLike[str] | None = None,
    should_cancel: Callable[[], bool] | None = None,
) -> OpenAICliResult:
    """Delegate to canonical `infrastructure.sdks_mcps.openai_cli_transport.run_openai_cli`."""
    return _canonical.run_openai_cli(
        prompt,
        model,
        json_schema=json_schema,
        effort=effort,
        timeout_s=timeout_s,
        openai_cli_bin=openai_cli_bin,
        should_cancel=should_cancel,
        _resolver=resolve_openai_cli_bin,
    )


def run_openai_cli_structured(
    prompt: str,
    *,
    model: str,
    json_schema: dict[str, Any],
    effort: str | None = None,
    timeout_s: int = DEFAULT_OPENAI_CLI_TIMEOUT_S,
    openai_cli_bin: str | os.PathLike[str] | None = None,
    should_cancel: Callable[[], bool] | None = None,
) -> OpenAICliResult:
    """Delegate to canonical `infrastructure.sdks_mcps.openai_cli_transport.run_openai_cli_structured`."""
    return _canonical.run_openai_cli_structured(
        prompt,
        model=model,
        json_schema=json_schema,
        effort=effort,
        timeout_s=timeout_s,
        openai_cli_bin=openai_cli_bin,
        should_cancel=should_cancel,
        _resolver=resolve_openai_cli_bin,
    )


__all__ = [
    "CHATGPT_APP_OPENAI_CLI_BIN",
    "OPENAI_CLI_ENV_VAR",
    "OPENAI_CLI_EFFORTS",
    "OPENAI_CLI_MAX_CONCURRENCY_ENV_VAR",
    "DEFAULT_OPENAI_CLI_EFFORT",
    "DEFAULT_OPENAI_CLI_MAX_CONCURRENCY",
    "DEFAULT_OPENAI_CLI_TIMEOUT_S",
    "TRANSPORT_ID",
    "OpenAICliCancelledError",
    "OpenAICliUnavailable",
    "OpenAICliModelUnavailableError",
    "OpenAICliOutputInvalidError",
    "OpenAICliQuotaExhaustedError",
    "OpenAICliResult",
    "OpenAICliSchemaError",
    "OpenAICliStrayFileError",
    "OpenAICliTimeoutError",
    "OpenAICliToolUseError",
    "OpenAICliTransportError",
    "clear_openai_cli_quota_cooldowns",
    "openai_cli_identity",
    "openai_cli_ready",
    "is_openai_cli_model_quota_cooled_down",
    "is_openai_cli_quota_error",
    "mark_openai_cli_model_quota_exhausted",
    "resolve_openai_cli_bin",
    "resolve_openai_cli_max_concurrency",
    "run_openai_cli",
    "run_openai_cli_structured",
    "strict_schema_problems",
    "to_strict_schema",
]
