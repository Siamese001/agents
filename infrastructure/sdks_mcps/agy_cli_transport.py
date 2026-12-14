"""Keyless, model-pinned LLM transport that shells out to the headless Antigravity CLI (`agy -p`).

Canonical SSOT transport shared across `resume_graph_engine`, `outreach_engine`, `apps_eval`, and `ops_scripts`.

Why: the google-antigravity Python SDK requires a Gemini API key, so IDE-account models cannot be
reached from Python. The headless CLI uses the signed-in Antigravity session instead.

Guarantees enforced here (each one is checked, not assumed):
  * Every commercial provider key (``COMMERCIAL_LLM_KEY_NAMES``) is removed from the child environment,
    so the call cannot silently use a key; this module never reads a key value.
  * Tools are denied for the session via a session-only --settings file (deny beats allow); the
    call runs in an empty temp directory; any tool call in the result stream fails the call.
  * The model the CLI reports in its `init` event must equal the requested model.
  * The result status must be SUCCESS, with a non-empty conversation id and real token usage
    (so an imitation that skips the model cannot pass).

Note: on some machines `agy` on PATH is the IDE launcher, not this CLI. The CLI binary is therefore
taken from the AGY_CLI_BIN environment variable (or an explicit argument) and verified by its --help banner.
"""
from __future__ import annotations

import json
import math
import os
import re
import signal
import subprocess
import tempfile
import threading
import time
from contextlib import contextmanager
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path
from typing import Any, Callable, Iterator

from infrastructure.runtime.call_deadline import remaining_call_budget
from infrastructure.sdks_mcps.drafting_model_ssot import COMMERCIAL_LLM_KEY_NAMES

AGY_CLI_ENV_VAR = "AGY_CLI_BIN"
DEFAULT_MACOS_AGY_HELPER_PATHS: tuple[str, ...] = (
    "/Applications/Gemini.app/Contents/Helpers/agy",
)
AGY_MAX_CONCURRENCY_ENV_VAR = "AGY_CLI_MAX_CONCURRENCY"
DEFAULT_AGY_MAX_CONCURRENCY = 8
_CONCURRENCY_LOCK = threading.Lock()
_CONCURRENCY_LIMIT = DEFAULT_AGY_MAX_CONCURRENCY
_CLI_CONCURRENCY_SEMAPHORE = threading.BoundedSemaphore(DEFAULT_AGY_MAX_CONCURRENCY)
_QUOTA_LOCK = threading.Lock()
_QUOTA_COOLDOWN_UNTIL: dict[str, float] = {}
_QUOTA_ERROR_RE = re.compile(
    r"(?:resource_exhausted|code\s*429|\b429\b|individual quota reached|rate[_\s-]*limit|quota[_\s-]*exceeded)",
    re.IGNORECASE,
)
_QUOTA_RESET_RE = re.compile(
    r"resets\s+in\s+(?:(\d+)h)?(?:(\d+)m)?(?:(\d+)s)?",
    re.IGNORECASE,
)


def resolve_agy_max_concurrency(explicit: int | None = None) -> int:
    """Resolve active concurrency cap for headless `agy -p` calls (explicit > env > default=8)."""
    if explicit is not None:
        return max(1, int(explicit))
    raw = str(os.environ.get(AGY_MAX_CONCURRENCY_ENV_VAR) or "").strip()
    if raw:
        try:
            return max(1, int(raw))
        except ValueError:
            return DEFAULT_AGY_MAX_CONCURRENCY
    return DEFAULT_AGY_MAX_CONCURRENCY


@contextmanager
def _acquire_cli_slot(max_concurrency: int | None = None, *, timeout_s: float | None = None) -> Iterator[float]:
    """Acquire a concurrency slot dynamically honoring AGY_CLI_MAX_CONCURRENCY; yields queue_wait_seconds.

    With `timeout_s`, waiting longer raises `subprocess.TimeoutExpired`, so queue time counts against the
    caller's budget instead of blocking without limit behind other calls.
    """
    global _CONCURRENCY_LIMIT, _CLI_CONCURRENCY_SEMAPHORE
    target = resolve_agy_max_concurrency(max_concurrency)
    with _CONCURRENCY_LOCK:
        if target != _CONCURRENCY_LIMIT:
            _CONCURRENCY_LIMIT = target
            _CLI_CONCURRENCY_SEMAPHORE = threading.BoundedSemaphore(target)
        sem = _CLI_CONCURRENCY_SEMAPHORE
    t0 = time.monotonic()
    acquired = sem.acquire() if timeout_s is None else sem.acquire(timeout=max(0.0, float(timeout_s)))
    wait_s = round(time.monotonic() - t0, 4)
    if not acquired:
        raise subprocess.TimeoutExpired(cmd="agy concurrency slot", timeout=float(timeout_s or 0.0))
    try:
        yield wait_s
    finally:
        sem.release()


#: Provider key names stripped from every agy child environment (derived from the shared SSOT denylist).
KEY_ENV_VARS: tuple[str, ...] = tuple(sorted(COMMERCIAL_LLM_KEY_NAMES))
MAX_PROMPT_CHARS = 400_000  # well under macOS ARG_MAX (1 MiB); the prompt is passed as an argv element
NO_TOOLS_SETTINGS: dict[str, Any] = {
    "toolPermission": "request-review",
    "permissions": {
        "allow": [],
        "ask": [],
        "deny": [
            "command(*)", "unsandboxed(*)", "read_file(*)", "write_file(*)",
            "edit_file(*)", "read_url(*)", "execute_url(*)", "search_web(*)",
            "invoke_subagent(*)", "run_workflow(*)", "ask_question(*)", "mcp(*)",
        ],
    },
}


class AgyTransportError(RuntimeError):
    """Raised for any violated guarantee; the message states which one."""


class AgyQuotaExhaustedError(AgyTransportError):
    """Raised when `agy` reports per-model 429 / RESOURCE_EXHAUSTED quota exhaustion."""


def is_agy_quota_error(exc_or_msg: BaseException | str) -> bool:
    """Return True when an exception or stderr/status message indicates 429 quota exhaustion."""
    if isinstance(exc_or_msg, AgyQuotaExhaustedError):
        return True
    return bool(_QUOTA_ERROR_RE.search(str(exc_or_msg or "")))


def _parse_quota_cooldown_seconds(detail: str, *, default_s: float = 120.0, max_s: float = 600.0) -> float:
    m = _QUOTA_RESET_RE.search(str(detail or ""))
    if m and any(m.groups()):
        hours = int(m.group(1) or 0)
        mins = int(m.group(2) or 0)
        secs = int(m.group(3) or 0)
        parsed = float(hours * 3600 + mins * 60 + secs)
        if parsed > 0:
            return min(max_s, max(30.0, parsed))
    return default_s


def mark_agy_model_quota_exhausted(model_slug: str, detail: str = "", *, ttl_s: float | None = None) -> float:
    """Record an in-process cooldown deadline for an exhausted `agy` model slug."""
    slug = str(model_slug or "").strip()
    if not slug:
        return 0.0
    wait_s = float(ttl_s) if ttl_s is not None and ttl_s > 0 else _parse_quota_cooldown_seconds(detail)
    until = time.monotonic() + wait_s
    with _QUOTA_LOCK:
        _QUOTA_COOLDOWN_UNTIL[slug] = max(_QUOTA_COOLDOWN_UNTIL.get(slug, 0.0), until)
    return wait_s


def is_agy_model_quota_cooled_down(model_slug: str) -> bool:
    """Return True when `model_slug` is currently inside an active 429 cooldown window."""
    slug = str(model_slug or "").strip()
    if not slug:
        return False
    now = time.monotonic()
    with _QUOTA_LOCK:
        until = _QUOTA_COOLDOWN_UNTIL.get(slug)
        if until is None:
            return False
        if now >= until:
            _QUOTA_COOLDOWN_UNTIL.pop(slug, None)
            return False
        return True


def clear_agy_quota_cooldowns() -> None:
    """Reset in-process `agy` model quota cooldown state (primarily for unit tests)."""
    with _QUOTA_LOCK:
        _QUOTA_COOLDOWN_UNTIL.clear()


# ---------------------------------------------------------------------------------------------------
# Signed-in account pool. Each installed agy CLI build keeps its own sign-in (the Gemini.app helper reads
# its CLI keychain token, the auto-updated ~/.gemini/bin/agy reads the unified desktop sign-in), and quota
# is per account and per model group (the Gemini models share one weekly limit, the Claude/GPT models
# another). By default every call checks all of them and runs on the one with the most allowance left for
# the model's group, moving to the next on a quota error. No credential file is read here.
# ---------------------------------------------------------------------------------------------------
AGY_ACCOUNT_BINS_ENV_VAR = "AGY_ACCOUNT_BINS"
AGY_USAGE_CACHE_TTL_S = 300.0
_ACCOUNT_LOCK = threading.Lock()
_ACCOUNT_EXHAUSTED_UNTIL: dict[tuple[str, str], float] = {}
_ACCOUNT_USAGE_CACHE: dict[str, tuple[float, dict[str, dict[str, float | None]]]] = {}


@dataclass(frozen=True)
class AgyAccount:
    """One agy CLI build and the sign-in it carries."""

    binary: str
    label: str


def default_agy_account_bins() -> tuple[str, ...]:
    """Where agy builds with their own sign-in are installed (override with AGY_ACCOUNT_BINS)."""
    return (str(Path.home() / ".gemini" / "bin" / "agy"), *DEFAULT_MACOS_AGY_HELPER_PATHS)


def _account_label(path: str) -> str:
    home = str(Path.home())
    return "~" + path[len(home):] if path.startswith(home + os.sep) else path


def discover_agy_accounts(primary_bin: str | os.PathLike[str] | None = None) -> list[AgyAccount]:
    """The primary agy binary plus every other installed, genuine agy build (each its own sign-in)."""
    raw_env = os.environ.get(AGY_ACCOUNT_BINS_ENV_VAR)
    extras = [p for p in raw_env.split(os.pathsep) if p.strip()] if raw_env is not None else list(default_agy_account_bins())
    accounts: list[AgyAccount] = []
    seen: set[str] = set()
    if primary_bin:
        primary = str(primary_bin)
        accounts.append(AgyAccount(binary=primary, label=_account_label(primary)))
        seen.add(os.path.realpath(primary))
    for cand in extras:
        path = str(Path(cand).expanduser())
        real = os.path.realpath(path)
        if real in seen or not Path(path).is_file() or not os.access(path, os.X_OK):
            continue
        if _ready_cached(path):
            continue  # not the headless agy CLI
        seen.add(real)
        accounts.append(AgyAccount(binary=path, label=_account_label(path)))
    return accounts


def agy_quota_group(model: str) -> str:
    """The quota group a model draws from, keyed like agy's usage bucket ids (``gemini``, ``3p``)."""
    return "3p" if str(model or "").strip().lower().startswith(("claude", "gpt")) else "gemini"


def _parse_reset_epoch(raw: Any) -> float | None:
    from datetime import datetime

    text = str(raw or "").strip()
    if not text:
        return None
    try:
        return datetime.fromisoformat(text.replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


def parse_agy_usage(stdout: str) -> dict[str, dict[str, float | None]]:
    """``agy usage --json`` as {group: {"remaining": fraction, "reset_at": epoch}}; empty when unreadable."""
    try:
        doc = json.loads(stdout)
    except ValueError:
        return {}
    groups = (((doc or {}).get("command") or {}).get("data") or {}).get("groups") if isinstance(doc, dict) else None
    out: dict[str, dict[str, float | None]] = {}
    for group in groups or []:
        for bucket in (group or {}).get("buckets") or []:
            if not isinstance(bucket, dict) or bucket.get("disabled"):
                continue
            key = str(bucket.get("id") or "").split("-", 1)[0]
            frac = bucket.get("remaining_fraction")
            if not key or not isinstance(frac, (int, float)):
                continue
            cur = out.setdefault(key, {"remaining": 1.0, "reset_at": None})
            if float(frac) <= float(cur["remaining"] or 0.0):
                cur["remaining"] = float(frac)
                cur["reset_at"] = _parse_reset_epoch(bucket.get("reset_time"))
    return out


def check_agy_account_usage(
    account: AgyAccount, *, timeout_s: int = 30, max_age_s: float = AGY_USAGE_CACHE_TTL_S
) -> dict[str, dict[str, float | None]]:
    """Remaining allowance per quota group for one account (cached for ``max_age_s``)."""
    now = time.time()
    with _ACCOUNT_LOCK:
        cached = _ACCOUNT_USAGE_CACHE.get(account.binary)
    if cached and now - cached[0] < max_age_s:
        return cached[1]
    env = {k: v for k, v in os.environ.items() if k not in KEY_ENV_VARS}
    try:
        proc = subprocess.run(
            [account.binary, "usage", "--json"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            env=env,
            timeout=timeout_s,
            check=False,
            shell=False,
        )
        usage = parse_agy_usage(proc.stdout) if proc.returncode == 0 else {}
    except (subprocess.TimeoutExpired, OSError):
        usage = {}
    with _ACCOUNT_LOCK:
        _ACCOUNT_USAGE_CACHE[account.binary] = (time.time(), usage)
    return usage


def mark_agy_account_quota_exhausted(binary: str, group: str, detail: str = "") -> float:
    """Skip ``binary``'s account for ``group`` until its stated reset (no cap: a weekly limit means days)."""
    m = _QUOTA_RESET_RE.search(str(detail or ""))
    wait_s = 600.0
    if m and any(m.groups()):
        wait_s = max(60.0, float(int(m.group(1) or 0) * 3600 + int(m.group(2) or 0) * 60 + int(m.group(3) or 0)))
    with _ACCOUNT_LOCK:
        key = (binary, group)
        _ACCOUNT_EXHAUSTED_UNTIL[key] = max(_ACCOUNT_EXHAUSTED_UNTIL.get(key, 0.0), time.time() + wait_s)
        _ACCOUNT_USAGE_CACHE.pop(binary, None)
    return wait_s


def _account_exhausted(binary: str, group: str) -> bool:
    with _ACCOUNT_LOCK:
        until = _ACCOUNT_EXHAUSTED_UNTIL.get((binary, group))
        if until is not None and time.time() >= until:
            _ACCOUNT_EXHAUSTED_UNTIL.pop((binary, group), None)
            return False
        return until is not None


def clear_agy_account_state() -> None:
    """Reset account exhaustion marks and cached usage (primarily for unit tests)."""
    with _ACCOUNT_LOCK:
        _ACCOUNT_EXHAUSTED_UNTIL.clear()
        _ACCOUNT_USAGE_CACHE.clear()


def _usage_fingerprint(usage: dict[str, dict[str, float | None]]) -> tuple[Any, ...] | None:
    """Two builds signed in to the same account report the same reset instants; None when that is unknown."""
    marks = tuple(sorted((g, round(float(v["reset_at"]))) for g, v in usage.items() if v.get("reset_at")))
    return marks or None


def agy_accounts_for_model(model: str, *, binary: str) -> list[AgyAccount]:
    """Accounts able to serve ``model`` now, most allowance left first.

    With one account the primary binary is used unchanged. With several, every account's usage is
    checked; an account at 0% with a future reset is skipped until that reset, and a second build on the
    same account (same reset instants) is not counted twice.
    """
    accounts = discover_agy_accounts(binary)
    if len(accounts) <= 1:
        return accounts
    group = agy_quota_group(model)
    ranked: list[tuple[float, int, AgyAccount]] = []
    fingerprints: set[tuple[Any, ...]] = set()
    for idx, account in enumerate(accounts):
        if _account_exhausted(account.binary, group):
            continue
        usage = check_agy_account_usage(account)
        fp = _usage_fingerprint(usage)
        if fp is not None:
            if fp in fingerprints:
                continue
            fingerprints.add(fp)
        info = usage.get(group)
        if info is None:
            ranked.append((0.5, idx, account))  # usage unreadable: still a candidate, after known allowance
            continue
        remaining = float(info.get("remaining") or 0.0)
        reset_at = info.get("reset_at")
        if remaining <= 0.0:
            if reset_at is not None and reset_at > time.time():
                with _ACCOUNT_LOCK:
                    _ACCOUNT_EXHAUSTED_UNTIL[(account.binary, group)] = float(reset_at)
            continue
        ranked.append((remaining, idx, account))
    ranked.sort(key=lambda r: (-r[0], r[1]))
    return [r[2] for r in ranked]


@dataclass(frozen=True)
class AgyResult:
    model_requested: str
    model_reported: str
    status: str
    response: str
    structured_output: Any
    usage: dict[str, Any] = field(default_factory=dict)
    duration_seconds: float | None = None
    conversation_id: str | None = None
    queue_wait_seconds: float = 0.0
    account_label: str = ""


def _verify_banner(path: str) -> None:
    try:
        out = subprocess.run(
            [path, "--help"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=30,
            check=False,
            shell=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise AgyTransportError(f"cannot run {path}: {exc}") from exc
    banner = (out.stdout or "") + (out.stderr or "")
    if "Usage of agy" not in banner or "--print" not in banner:
        raise AgyTransportError(f"{path} is not the headless Antigravity CLI (missing 'Usage of agy' / --print)")


def resolve_agy_bin(
    agy_bin: str | os.PathLike[str] | None = None,
    *,
    allow_default_app_bundle: bool = False,
) -> str:
    path = str(agy_bin or os.environ.get(AGY_CLI_ENV_VAR) or "")
    if not path and allow_default_app_bundle:
        for cand in DEFAULT_MACOS_AGY_HELPER_PATHS:
            if Path(cand).is_file() and os.access(cand, os.X_OK):
                path = cand
                break
    if not path:
        raise AgyTransportError(
            f"agy binary not given: pass agy_bin= or set {AGY_CLI_ENV_VAR} (PATH 'agy' may be the IDE launcher)"
        )
    _verify_banner(path)
    return path


def discover_agy_bin(
    agy_bin: str | os.PathLike[str] | None = None,
    *,
    allow_default_app_bundle: bool = True,
) -> str:
    """Resolve explicit/env headless `agy` binary, optionally discovering the verified macOS app helper."""
    return resolve_agy_bin(agy_bin, allow_default_app_bundle=allow_default_app_bundle)


@lru_cache(maxsize=8)
def _ready_cached(path: str) -> str:
    try:
        _verify_banner(path)
    except AgyTransportError as exc:
        return str(exc)
    return ""


def ide_cli_ready(
    agy_bin: str | os.PathLike[str] | None = None,
    *,
    allow_default_app_bundle: bool = False,
) -> tuple[bool, str]:
    """Cheap readiness check for preflight and credential gates: binary configured and genuine."""
    path = str(agy_bin or os.environ.get(AGY_CLI_ENV_VAR) or "")
    if not path and allow_default_app_bundle:
        for cand in DEFAULT_MACOS_AGY_HELPER_PATHS:
            if Path(cand).is_file() and os.access(cand, os.X_OK):
                path = cand
                break
    if not path:
        return False, f"{AGY_CLI_ENV_VAR} is not set; the IDE CLI transport needs the headless Antigravity CLI path"
    reason = _ready_cached(path)
    return (not reason), reason


_ANSI_ESCAPE_RE = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]")
_MODEL_SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9._-]*$")


def parse_models_output(raw: str) -> list[str]:
    """Extract model slugs from `agy models` stdout (strips spinner CR frames and ANSI sequences)."""
    cleaned = _ANSI_ESCAPE_RE.sub("", raw or "")
    seen: list[str] = []
    for segment in re.split(r"[\r\n]+", cleaned):
        line = segment.strip()
        if not line or "Fetching available models" in line:
            continue
        first = line.split(None, 1)[0]
        if _MODEL_SLUG_RE.match(first) and "-" in first and first not in seen:
            seen.append(first)
    return seen


def list_agy_models(
    agy_bin: str | os.PathLike[str] | None = None,
    *,
    timeout_s: int = 30,
    _resolver: Callable[[str | os.PathLike[str] | None], str] | None = None,
) -> list[str]:
    """Query `agy models` using the signed-in OS session (with API-key env vars stripped)."""
    binary = (_resolver or resolve_agy_bin)(agy_bin)
    env = {k: v for k, v in os.environ.items() if k not in KEY_ENV_VARS}
    try:
        proc = subprocess.run(
            [binary, "models"],
            env=env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=timeout_s,
            check=False,
            shell=False,
        )
    except subprocess.TimeoutExpired as exc:
        raise AgyTransportError(f"`agy models` timed out after {timeout_s}s") from exc
    except OSError as exc:
        raise AgyTransportError(f"`agy models` failed to start: {exc}") from exc
    if proc.returncode != 0:
        detail = (proc.stderr or proc.stdout or "").strip()[:300]
        raise AgyTransportError(f"`agy models` exited with code {proc.returncode} (check CLI sign-in): {detail}")
    models = parse_models_output((proc.stdout or "") + "\n" + (proc.stderr or ""))
    if not models:
        raise AgyTransportError("`agy models` returned zero model slugs (check CLI sign-in)")
    return models


def parse_stream(ndjson: str) -> dict[str, Any]:
    """Reduce stream-json output to init model, distinct tool calls, and the final result event."""
    init_model: str | None = None
    tools: dict[tuple[Any, Any], list[str]] = {}
    result: dict[str, Any] | None = None
    for line in ndjson.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            evt = json.loads(line)
        except json.JSONDecodeError as exc:
            raise AgyTransportError(f"non-JSON line in agy stream: {line[:120]!r}") from exc
        kind = evt.get("event")
        if kind == "init":
            init_model = (evt.get("init") or {}).get("model")
        elif kind == "step_update":
            step = evt.get("step_update") or {}
            if step.get("step_type") == "tool":
                tools.setdefault((step.get("step_index"), step.get("tool_name")), []).append(str(step.get("state")))
        elif kind == "result":
            result = evt.get("result") or {}
    return {"init_model": init_model, "tool_calls": [k[1] for k in tools], "result": result}


def _is_transient_model_catalog_race(text: str) -> bool:
    low = str(text or "").lower()
    return (
        "invalid model selection" in low
        or "not recognized as a known model" in low
    )


class AgyCancelledError(AgyTransportError):
    """The caller cancelled an in-flight CLI call (e.g. its lane hit its wall-clock deadline)."""


CANCEL_POLL_INTERVAL_S = 0.5


def _run_cancellable(
    argv: list[str],
    *,
    cwd: str,
    env: dict[str, str],
    timeout_s: int,
    should_cancel: Callable[[], bool],
) -> subprocess.CompletedProcess[str]:
    """Run ``argv`` like ``subprocess.run(capture_output=True, text=True)`` but kill it on cancel.

    A blocking ``subprocess.run`` keeps a timed-out lane's CLI call (and its concurrency slot)
    alive for up to its full timeout after the lane was abandoned; polling lets the caller
    reclaim it within ``CANCEL_POLL_INTERVAL_S``.
    """
    # Own process group: killing only the CLI would leave its helper children holding the
    # stdout/stderr pipes open, and the reap below would block until they exit on their own.
    proc = subprocess.Popen(
        argv,
        cwd=cwd,
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        shell=False,
        start_new_session=True,
    )

    def _kill_group() -> None:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            proc.kill()
        proc.communicate()

    deadline = time.monotonic() + float(timeout_s)
    while True:
        if should_cancel():
            _kill_group()
            raise AgyCancelledError("agy cancelled by caller")
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            _kill_group()
            raise subprocess.TimeoutExpired(argv, timeout_s)
        try:
            stdout, stderr = proc.communicate(timeout=min(CANCEL_POLL_INTERVAL_S, remaining))
        except subprocess.TimeoutExpired:
            continue
        return subprocess.CompletedProcess(argv, proc.returncode, stdout, stderr)


def run_agy(
    prompt: str,
    *,
    model: str,
    json_schema: dict[str, Any] | None = None,
    effort: str | None = None,
    timeout_s: int = 600,
    agy_bin: str | os.PathLike[str] | None = None,
    _resolver: Callable[[str | os.PathLike[str] | None], str] | None = None,
    should_cancel: Callable[[], bool] | None = None,
) -> AgyResult:
    if not prompt.strip():
        raise AgyTransportError("empty prompt")
    if len(prompt) > MAX_PROMPT_CHARS:
        raise AgyTransportError(f"prompt too large for argv transport: {len(prompt)} chars")
    binary = (_resolver or resolve_agy_bin)(agy_bin)
    # R-NEST: one deadline covers slot wait, every transient-race retry, each account and each CLI run, and it
    # never outlives an enclosing call deadline (research boundary, bounded parent process).
    total_budget_s = remaining_call_budget(float(timeout_s))
    deadline = time.monotonic() + total_budget_s
    group = agy_quota_group(model)
    accounts = agy_accounts_for_model(model, binary=binary)
    if not accounts:
        raise AgyQuotaExhaustedError(
            f"RESOURCE_EXHAUSTED: every signed-in agy account is out of {group} quota "
            f"({len(discover_agy_accounts(binary))} accounts checked)"
        )
    last_quota: AgyQuotaExhaustedError | None = None
    for idx, account in enumerate(accounts):
        try:
            return _run_agy_on_account(
                prompt,
                model=model,
                json_schema=json_schema,
                effort=effort,
                timeout_s=timeout_s,
                account=account,
                should_cancel=should_cancel,
                deadline=deadline,
                total_budget_s=total_budget_s,
            )
        except AgyQuotaExhaustedError as exc:
            last_quota = exc
            if idx + 1 < len(accounts):
                mark_agy_account_quota_exhausted(account.binary, group, str(exc))
                continue
            mark_agy_model_quota_exhausted(model, str(exc))
            raise
    assert last_quota is not None
    raise last_quota


def _run_agy_on_account(
    prompt: str,
    *,
    model: str,
    json_schema: dict[str, Any] | None,
    effort: str | None,
    timeout_s: int,
    account: AgyAccount,
    should_cancel: Callable[[], bool] | None,
    deadline: float,
    total_budget_s: float,
) -> AgyResult:
    """One `agy -p` call on one signed-in account; quota errors are raised for the caller to rotate on."""
    binary = account.binary
    env = {k: v for k, v in os.environ.items() if k not in KEY_ENV_VARS}
    max_attempts = 3
    parsed: dict[str, Any] = {}
    res: dict[str, Any] | None = None
    proc: subprocess.CompletedProcess[str] | None = None
    stray: list[str] = []
    queue_wait_s = 0.0
    for attempt in range(1, max_attempts + 1):
        with tempfile.TemporaryDirectory(prefix="agy_transport_") as tmp:
            settings = Path(tmp) / "no_tools_settings.json"
            settings.write_text(json.dumps(NO_TOOLS_SETTINGS), encoding="utf-8")
            argv = [
                binary,
                "-p",
                prompt,
                "--model",
                model,
                "--output-format",
                "stream-json",
                "--settings",
                str(settings),
            ]
            norm_effort = str(effort or "").strip().lower()
            if norm_effort in {"low", "medium", "high", "xhigh", "max"} and not model.endswith(
                ("-low", "-medium", "-high", "-xhigh", "-max")
            ):
                argv += ["--effort", norm_effort]
            if json_schema is not None:
                argv += ["--json-schema", json.dumps(json_schema)]
            try:
                slot_wait_budget = deadline - time.monotonic()
                if slot_wait_budget <= 0:
                    raise subprocess.TimeoutExpired(argv, timeout_s)
                with _acquire_cli_slot(timeout_s=slot_wait_budget) as queue_wait_s:
                    if should_cancel is not None and should_cancel():
                        raise AgyCancelledError("agy cancelled by caller before dispatch")
                    run_timeout = min(timeout_s, max(1, math.ceil(deadline - time.monotonic())))
                    if should_cancel is None:
                        proc = subprocess.run(
                            argv,
                            cwd=tmp,
                            env=env,
                            capture_output=True,
                            text=True,
                            encoding="utf-8",
                            timeout=run_timeout,
                            check=False,
                            shell=False,
                        )
                    else:
                        proc = _run_cancellable(
                            argv, cwd=tmp, env=env, timeout_s=run_timeout, should_cancel=should_cancel
                        )
            except subprocess.TimeoutExpired as exc:
                raise AgyTransportError(
                    f"agy timed out after {timeout_s}s (budget {total_budget_s:.0f}s incl. slot wait)"
                ) from exc
            except OSError as exc:
                raise AgyTransportError(f"agy failed to start: {exc}") from exc
            stray = [p.name for p in Path(tmp).iterdir() if p.name != settings.name]
        parsed = parse_stream(proc.stdout)
        res = parsed["result"]
        if proc.returncode != 0 or res is None:
            combined_err = f"{proc.stderr} {(res or {}).get('error') or ''}"
            if attempt < max_attempts and _is_transient_model_catalog_race(combined_err):
                if not os.environ.get("PYTEST_CURRENT_TEST"):
                    time.sleep(2.0 * attempt)
                continue
        break
    assert proc is not None
    if proc.returncode != 0 or res is None:
        err_msg = (
            f"agy exit={proc.returncode}, result={'missing' if res is None else res.get('status')}: "
            f"{proc.stderr.strip()[:300]}"
        )
        if is_agy_quota_error(err_msg) or is_agy_quota_error(proc.stderr):
            raise AgyQuotaExhaustedError(f"{err_msg} {proc.stderr.strip()[300:600]}".strip())
        raise AgyTransportError(err_msg)
    if res.get("status") != "SUCCESS":
        err_msg = f"agy status={res.get('status')}: {str(res.get('error'))[:300]}"
        if is_agy_quota_error(err_msg) or is_agy_quota_error(proc.stderr):
            raise AgyQuotaExhaustedError(f"{err_msg} {proc.stderr.strip()[:300]}".strip())
        raise AgyTransportError(err_msg)
    if parsed["tool_calls"]:
        raise AgyTransportError(f"tool calls attempted despite deny-all settings: {parsed['tool_calls']}")
    if stray:
        raise AgyTransportError(f"files appeared in the isolated cwd: {stray}")
    if parsed["init_model"] != model:
        raise AgyTransportError(f"model mismatch: requested {model!r}, CLI reported {parsed['init_model']!r}")
    usage = dict(res.get("usage") or {})
    if not str(res.get("conversation_id") or "").strip():
        raise AgyTransportError("no conversation id in the CLI result (missing receipt)")
    if not isinstance(usage.get("total_tokens"), (int, float)) or usage["total_tokens"] <= 0:
        raise AgyTransportError("no real token usage in the CLI result (missing receipt)")
    return AgyResult(
        model_requested=model,
        model_reported=str(parsed["init_model"]),
        status="SUCCESS",
        response=str(res.get("response") or ""),
        structured_output=res.get("structured_output"),
        usage=usage,
        duration_seconds=res.get("duration_seconds"),
        conversation_id=str(res.get("conversation_id")),
        queue_wait_seconds=queue_wait_s,
        account_label=account.label,
    )


__all__ = [
    "AGY_ACCOUNT_BINS_ENV_VAR",
    "AgyAccount",
    "default_agy_account_bins",
    "agy_accounts_for_model",
    "agy_quota_group",
    "check_agy_account_usage",
    "clear_agy_account_state",
    "discover_agy_accounts",
    "mark_agy_account_quota_exhausted",
    "parse_agy_usage",
    "AGY_CLI_ENV_VAR",
    "AGY_MAX_CONCURRENCY_ENV_VAR",
    "AgyCancelledError",
    "AgyQuotaExhaustedError",
    "AgyResult",
    "AgyTransportError",
    "DEFAULT_AGY_MAX_CONCURRENCY",
    "KEY_ENV_VARS",
    "MAX_PROMPT_CHARS",
    "NO_TOOLS_SETTINGS",
    "_acquire_cli_slot",
    "_parse_quota_cooldown_seconds",
    "_ready_cached",
    "_verify_banner",
    "clear_agy_quota_cooldowns",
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
