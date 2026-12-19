"""Compatibility facade re-exporting canonical `infrastructure.sdks_mcps.codex_cli_transport`."""
from __future__ import annotations

import os
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

_REPO_ROOT = str(Path(__file__).resolve().parents[1])
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)

from infrastructure.sdks_mcps import codex_cli_transport as _canonical
from infrastructure.sdks_mcps.codex_cli_transport import (
    CODEX_CLI_ENV_VAR,
    CODEX_MAX_CONCURRENCY_ENV_VAR,
    DEFAULT_CODEX_EFFORT,
    DEFAULT_CODEX_MAX_CONCURRENCY,
    DEFAULT_CODEX_TIMEOUT_S,
    CodexCancelledError,
    CodexCliUnavailable,
    CodexModelUnavailableError,
    CodexOutputInvalidError,
    CodexQuotaExhaustedError,
    CodexResult,
    CodexSchemaError,
    CodexStrayFileError,
    CodexTimeoutError,
    CodexToolUseError,
    CodexTransportError,
    codex_cli_ready,
    is_codex_quota_error,
    resolve_codex_bin,
    resolve_codex_max_concurrency,
    strict_schema_problems,
)


def run_codex(
    prompt: str,
    model: str,
    json_schema: dict[str, Any] | None = None,
    effort: str | None = None,
    timeout_s: int = DEFAULT_CODEX_TIMEOUT_S,
    codex_bin: str | os.PathLike[str] | None = None,
    should_cancel: Callable[[], bool] | None = None,
) -> CodexResult:
    """Delegate to canonical `infrastructure.sdks_mcps.codex_cli_transport.run_codex`."""
    return _canonical.run_codex(
        prompt,
        model,
        json_schema=json_schema,
        effort=effort,
        timeout_s=timeout_s,
        codex_bin=codex_bin,
        should_cancel=should_cancel,
        _resolver=resolve_codex_bin,
    )


__all__ = [
    "CODEX_CLI_ENV_VAR",
    "CODEX_MAX_CONCURRENCY_ENV_VAR",
    "DEFAULT_CODEX_EFFORT",
    "DEFAULT_CODEX_MAX_CONCURRENCY",
    "DEFAULT_CODEX_TIMEOUT_S",
    "CodexCancelledError",
    "CodexCliUnavailable",
    "CodexModelUnavailableError",
    "CodexOutputInvalidError",
    "CodexQuotaExhaustedError",
    "CodexResult",
    "CodexSchemaError",
    "CodexStrayFileError",
    "CodexTimeoutError",
    "CodexToolUseError",
    "CodexTransportError",
    "codex_cli_ready",
    "is_codex_quota_error",
    "resolve_codex_bin",
    "resolve_codex_max_concurrency",
    "run_codex",
    "strict_schema_problems",
]
