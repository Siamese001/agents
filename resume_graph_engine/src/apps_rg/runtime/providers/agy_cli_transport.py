"""Compatibility facade re-exporting canonical `infrastructure.sdks_mcps.agy_cli_transport`."""
from __future__ import annotations

import os
import subprocess
from typing import Any

from infrastructure.sdks_mcps import agy_cli_transport as _canonical
from infrastructure.sdks_mcps.agy_cli_transport import (
    AGY_CLI_ENV_VAR,
    AGY_MAX_CONCURRENCY_ENV_VAR,
    AgyCancelledError,
    AgyQuotaExhaustedError,
    AgyResult,
    AgyTransportError,
    DEFAULT_AGY_MAX_CONCURRENCY,
    DEFAULT_MACOS_AGY_HELPER_PATHS,
    KEY_ENV_VARS,
    MAX_PROMPT_CHARS,
    NO_TOOLS_SETTINGS,
    _acquire_cli_slot,
    _parse_quota_cooldown_seconds,
    _ready_cached,
    _verify_banner,
    agy_quota_group,
    check_agy_account_usage,
    clear_agy_account_state,
    clear_agy_quota_cooldowns,
    discover_agy_accounts,
    discover_agy_bin,
    ide_cli_ready,
    is_agy_model_quota_cooled_down,
    is_agy_quota_error,
    mark_agy_model_quota_exhausted,
    parse_models_output,
    parse_stream,
    resolve_agy_bin,
    resolve_agy_max_concurrency,
)


def list_agy_models(
    agy_bin: str | os.PathLike[str] | None = None,
    *,
    timeout_s: int = 30,
) -> list[str]:
    """Delegate to canonical `infrastructure.sdks_mcps.agy_cli_transport.list_agy_models`."""
    return _canonical.list_agy_models(agy_bin=agy_bin, timeout_s=timeout_s, _resolver=resolve_agy_bin)


def run_agy(
    prompt: str,
    *,
    model: str,
    json_schema: dict[str, Any] | None = None,
    effort: str | None = None,
    timeout_s: int = 600,
    agy_bin: str | os.PathLike[str] | None = None,
) -> AgyResult:
    """Delegate to canonical `infrastructure.sdks_mcps.agy_cli_transport.run_agy`.

    When called inside a lane cancellation scope (Phase-1 / patch_run lane workers and the
    judge pools they spawn), the CLI subprocess is killed as soon as the lane is cancelled
    instead of running on for its full timeout in an abandoned daemon thread.
    """
    from apps_rg.runtime.providers.wallclock_http_guard import current_cancel_event

    cancel_event = current_cancel_event()
    return _canonical.run_agy(
        prompt,
        model=model,
        json_schema=json_schema,
        effort=effort,
        timeout_s=timeout_s,
        agy_bin=agy_bin,
        _resolver=resolve_agy_bin,
        should_cancel=cancel_event.is_set if cancel_event is not None else None,
    )


__all__ = [
    "AGY_CLI_ENV_VAR",
    "AGY_MAX_CONCURRENCY_ENV_VAR",
    "AgyCancelledError",
    "AgyQuotaExhaustedError",
    "AgyResult",
    "AgyTransportError",
    "DEFAULT_AGY_MAX_CONCURRENCY",
    "DEFAULT_MACOS_AGY_HELPER_PATHS",
    "KEY_ENV_VARS",
    "MAX_PROMPT_CHARS",
    "NO_TOOLS_SETTINGS",
    "_acquire_cli_slot",
    "_parse_quota_cooldown_seconds",
    "_ready_cached",
    "_verify_banner",
    "agy_quota_group",
    "check_agy_account_usage",
    "clear_agy_account_state",
    "clear_agy_quota_cooldowns",
    "discover_agy_accounts",
    "discover_agy_bin",
    "ide_cli_ready",
    "is_agy_model_quota_cooled_down",
    "is_agy_quota_error",
    "list_agy_models",
    "mark_agy_model_quota_exhausted",
    "parse_models_output",
    "parse_stream",
    "resolve_agy_bin",
    "resolve_agy_max_concurrency",
    "run_agy",
    "subprocess",
]
