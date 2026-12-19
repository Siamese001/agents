"""Compatibility facade re-exporting canonical `infrastructure.sdks_mcps.codex_cli_transport`."""
from __future__ import annotations

import os
from typing import Any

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
) -> CodexResult:
    """Delegate to canonical `infrastructure.sdks_mcps.codex_cli_transport.run_codex`.

    When called inside a lane cancellation scope (Phase-1 / patch_run lane workers and the judge pools
    they spawn), the CLI subprocess is killed as soon as the lane is cancelled instead of running on for
    its full timeout in an abandoned daemon thread.
    """
    from apps_rg.runtime.providers.wallclock_http_guard import current_cancel_event

    cancel_event = current_cancel_event()
    return _canonical.run_codex(
        prompt,
        model,
        json_schema=json_schema,
        effort=effort,
        timeout_s=timeout_s,
        codex_bin=codex_bin,
        should_cancel=cancel_event.is_set if cancel_event is not None else None,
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
