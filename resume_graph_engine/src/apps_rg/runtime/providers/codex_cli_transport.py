"""Compatibility facade re-exporting canonical `infrastructure.sdks_mcps.codex_cli_transport`.

Every apps_rg judge, selector, reviewer and voice auditor reaches the keyless Codex CLI through this module, so
each call made inside a lane cancellation scope stops as soon as its lane is cancelled.
"""
from __future__ import annotations

import os
from typing import Any

from infrastructure.sdks_mcps import codex_cli_transport as _canonical
from infrastructure.sdks_mcps.codex_cli_transport import (
    CHATGPT_APP_CODEX_BIN,
    CODEX_CLI_ENV_VAR,
    CODEX_EFFORTS,
    CODEX_MAX_CONCURRENCY_ENV_VAR,
    DEFAULT_CODEX_EFFORT,
    DEFAULT_CODEX_MAX_CONCURRENCY,
    DEFAULT_CODEX_TIMEOUT_S,
    TRANSPORT_ID,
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
    clear_codex_quota_cooldowns,
    codex_cli_ready,
    is_codex_model_quota_cooled_down,
    is_codex_quota_error,
    mark_codex_model_quota_exhausted,
    resolve_codex_bin,
    resolve_codex_max_concurrency,
    strict_schema_problems,
    to_strict_schema,
)


def is_codex_quota_failure(exc: BaseException) -> bool:
    """True when a failed Codex call hit a usage limit or quota.

    The error's type decides first: a ``CodexQuotaExhaustedError`` is quota and any other typed failure
    (model unavailable, timeout, tool use, schema, ...) is not, even when its text happens to contain a
    quota word (for example a model slug). Only an untyped ``CodexTransportError`` or a foreign exception
    falls back to the message text (``is_codex_quota_error``).
    """
    if isinstance(exc, CodexQuotaExhaustedError):
        return True
    if isinstance(exc, CodexTransportError) and type(exc) is not CodexTransportError:
        return False
    return is_codex_quota_error(exc)


def _lane_should_cancel():
    """The current lane's cancel check, or ``None`` outside a lane cancellation scope."""
    from apps_rg.runtime.providers.wallclock_http_guard import current_cancel_event

    cancel_event = current_cancel_event()
    return cancel_event.is_set if cancel_event is not None else None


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
    return _canonical.run_codex(
        prompt,
        model,
        json_schema=json_schema,
        effort=effort,
        timeout_s=timeout_s,
        codex_bin=codex_bin,
        should_cancel=_lane_should_cancel(),
        _resolver=resolve_codex_bin,
    )


def run_codex_structured(
    prompt: str,
    *,
    model: str,
    json_schema: dict[str, Any],
    effort: str | None = None,
    timeout_s: int = DEFAULT_CODEX_TIMEOUT_S,
    codex_bin: str | os.PathLike[str] | None = None,
) -> CodexResult:
    """Delegate to canonical ``run_codex_structured`` (a caller's lenient schema), wired to lane cancellation."""
    return _canonical.run_codex_structured(
        prompt,
        model=model,
        json_schema=json_schema,
        effort=effort,
        timeout_s=timeout_s,
        codex_bin=codex_bin,
        should_cancel=_lane_should_cancel(),
        _resolver=resolve_codex_bin,
    )


__all__ = [
    "CHATGPT_APP_CODEX_BIN",
    "CODEX_CLI_ENV_VAR",
    "CODEX_EFFORTS",
    "CODEX_MAX_CONCURRENCY_ENV_VAR",
    "DEFAULT_CODEX_EFFORT",
    "DEFAULT_CODEX_MAX_CONCURRENCY",
    "DEFAULT_CODEX_TIMEOUT_S",
    "TRANSPORT_ID",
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
    "clear_codex_quota_cooldowns",
    "codex_cli_ready",
    "is_codex_model_quota_cooled_down",
    "is_codex_quota_error",
    "is_codex_quota_failure",
    "mark_codex_model_quota_exhausted",
    "resolve_codex_bin",
    "resolve_codex_max_concurrency",
    "run_codex",
    "run_codex_structured",
    "strict_schema_problems",
    "to_strict_schema",
]
