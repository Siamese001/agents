"""Compatibility facade re-exporting canonical `infrastructure.sdks_mcps.openai_cli_transport`.

Every apps_rg judge, selector, reviewer and voice auditor reaches the keyless OpenAI CLI through this module, so
each call made inside a lane cancellation scope stops as soon as its lane is cancelled.
"""
from __future__ import annotations

import os
from typing import Any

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
    OpenAICliBackendUnreachableError,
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
    openai_cli_ready,
    is_openai_cli_model_quota_cooled_down,
    is_openai_cli_quota_error,
    mark_openai_cli_model_quota_exhausted,
    resolve_openai_cli_bin,
    resolve_openai_cli_max_concurrency,
    strict_schema_problems,
    to_strict_schema,
)


def is_openai_cli_quota_failure(exc: BaseException) -> bool:
    """True when a failed OpenAI CLI call hit a usage limit or quota.

    The error's type decides first: a ``OpenAICliQuotaExhaustedError`` is quota and any other typed failure
    (model unavailable, timeout, tool use, schema, ...) is not, even when its text happens to contain a
    quota word (for example a model slug). Only an untyped ``OpenAICliTransportError`` or a foreign exception
    falls back to the message text (``is_openai_cli_quota_error``).
    """
    if isinstance(exc, OpenAICliQuotaExhaustedError):
        return True
    if isinstance(exc, OpenAICliTransportError) and type(exc) is not OpenAICliTransportError:
        return False
    return is_openai_cli_quota_error(exc)


def _lane_should_cancel():
    """The current lane's cancel check, or ``None`` outside a lane cancellation scope."""
    from apps_rg.runtime.providers.wallclock_http_guard import current_cancel_event

    cancel_event = current_cancel_event()
    return cancel_event.is_set if cancel_event is not None else None


def run_openai_cli(
    prompt: str,
    model: str,
    json_schema: dict[str, Any] | None = None,
    effort: str | None = None,
    timeout_s: int = DEFAULT_OPENAI_CLI_TIMEOUT_S,
    openai_cli_bin: str | os.PathLike[str] | None = None,
) -> OpenAICliResult:
    """Delegate to canonical `infrastructure.sdks_mcps.openai_cli_transport.run_openai_cli`.

    When called inside a lane cancellation scope (Phase-1 / patch_run lane workers and the judge pools
    they spawn), the CLI subprocess is killed as soon as the lane is cancelled instead of running on for
    its full timeout in an abandoned daemon thread.
    """
    return _canonical.run_openai_cli(
        prompt,
        model,
        json_schema=json_schema,
        effort=effort,
        timeout_s=timeout_s,
        openai_cli_bin=openai_cli_bin,
        should_cancel=_lane_should_cancel(),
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
) -> OpenAICliResult:
    """Delegate to canonical ``run_openai_cli_structured`` (a caller's lenient schema), wired to lane cancellation."""
    return _canonical.run_openai_cli_structured(
        prompt,
        model=model,
        json_schema=json_schema,
        effort=effort,
        timeout_s=timeout_s,
        openai_cli_bin=openai_cli_bin,
        should_cancel=_lane_should_cancel(),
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
    "OpenAICliBackendUnreachableError",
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
    "openai_cli_ready",
    "is_openai_cli_model_quota_cooled_down",
    "is_openai_cli_quota_error",
    "is_openai_cli_quota_failure",
    "mark_openai_cli_model_quota_exhausted",
    "resolve_openai_cli_bin",
    "resolve_openai_cli_max_concurrency",
    "run_openai_cli",
    "run_openai_cli_structured",
    "strict_schema_problems",
    "to_strict_schema",
]
