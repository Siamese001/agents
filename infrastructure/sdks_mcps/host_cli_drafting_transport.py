"""Keyless headless Claude Code CLI transport for drafting (shared by apps_rg and apps_lic).

Operator policy (12/18/2026): Claude models draft, OpenAI CLI models judge. Drafting runs through the
operator's signed-in Claude Code CLI (``claude -p``), never through a keyed HTTP API:

- the model must be an approved drafting model (``drafting_model_ssot.APPROVED_CLAUDE_DRAFTING_MODELS``),
  checked before launch and against the model the CLI reports after the run;
- every commercial provider key is stripped from the child environment, so the CLI can only use the
  operator's subscription sign-in (``--bare`` is never used: it requires an API key);
- no tools, no MCP servers, no session persistence; the prompt goes on stdin; the child runs in an
  empty temporary directory under a bounded timeout and a concurrency semaphore.

The binary resolves from ``claude_bin=``, then ``CLAUDE_CLI_BIN``, then ``claude`` on ``PATH``, then
(only when allowed) the Claude desktop app's bundled Claude Code. A missing or non-Claude-Code binary
raises :class:`ClaudeCliUnavailable` before any model call.
"""

from __future__ import annotations

import json
import math
import os
import shutil
import subprocess
import tempfile
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path
from typing import Any

from infrastructure.sdks_mcps.drafting_model_ssot import (
    UnapprovedDraftingModelError,
    approved_drafting_model_label,
    strip_secret_env,
)
from infrastructure.sdks_mcps.installed_cli_test_guard import (
    account_home,
    installed_cli_refusal,
    installed_realpaths,
    path_lookup_at_import,
)

CLAUDE_CLI_ENV_VAR = "CLAUDE_CLI_BIN"
CLAUDE_MAX_CONCURRENCY_ENV_VAR = "CLAUDE_CLI_MAX_CONCURRENCY"
DEFAULT_CLAUDE_MAX_CONCURRENCY = 4
TRANSPORT_ID = "claude_cli"
_EFFORTS = frozenset({"low", "medium", "high", "xhigh", "max"})
_VERSION_MARKER = "(Claude Code)"

#: Claude Code builds bundled with the Claude desktop app (macOS); used only when explicitly allowed.
_DESKTOP_BUNDLE_GLOBS: tuple[str, ...] = (
    "~/Library/Application Support/Claude/claude-code/*/*/claude.app/Contents/MacOS/claude",  # ssot: exempt(HARDCODED_MODEL_LITERAL)
    "~/Library/Application Support/Claude/claude-code-fixed/*/claude.app/Contents/MacOS/claude",  # ssot: exempt(HARDCODED_MODEL_LITERAL)
)

_SEMAPHORE_LOCK = threading.Lock()
_SEMAPHORE: threading.BoundedSemaphore | None = None
_SEMAPHORE_SIZE = 0


class ClaudeCliError(RuntimeError):
    """The headless Claude CLI call failed or returned no verifiable receipt."""


class ClaudeCliUnavailable(ClaudeCliError):
    """No genuine Claude Code CLI binary is configured on this machine."""


@dataclass(frozen=True)
class ClaudeResult:
    model_requested: str
    model_reported: str
    drafting_model_label: str
    status: str
    response: str
    structured_output: Any
    usage: dict[str, Any] = field(default_factory=dict)
    duration_seconds: float | None = None
    session_id: str | None = None
    queue_wait_seconds: float = 0.0
    transport: str = TRANSPORT_ID


def _max_concurrency() -> int:
    raw = str(os.environ.get(CLAUDE_MAX_CONCURRENCY_ENV_VAR) or "").strip()
    try:
        value = int(raw) if raw else DEFAULT_CLAUDE_MAX_CONCURRENCY
    except ValueError:
        value = DEFAULT_CLAUDE_MAX_CONCURRENCY
    return max(1, min(value, 32))


@contextmanager
def _acquire_slot(timeout_s: float) -> Iterator[float]:
    global _SEMAPHORE, _SEMAPHORE_SIZE
    size = _max_concurrency()
    with _SEMAPHORE_LOCK:
        if _SEMAPHORE is None or _SEMAPHORE_SIZE != size:
            _SEMAPHORE, _SEMAPHORE_SIZE = threading.BoundedSemaphore(size), size
        sem = _SEMAPHORE
    start = time.monotonic()
    if not sem.acquire(timeout=max(0.0, timeout_s)):
        raise ClaudeCliError(f"no Claude CLI slot free within {timeout_s:.0f}s")
    try:
        yield time.monotonic() - start
    finally:
        sem.release()


#: The one credential variable the Claude CLI child may keep: its own headless sign-in token (used only when the
#: operator signs the CLI in that way). Every other token, key or secret (``GITHUB_TOKEN``, ``HF_TOKEN``, provider
#: keys ...) is dropped. CA settings are left alone: Claude drafting works with them today.
CLAUDE_CLI_SIGN_IN_ENV_KEEP: frozenset[str] = frozenset({"CLAUDE_CODE_OAUTH_TOKEN"})


def claude_cli_child_env(environ: Any = None) -> dict[str, str]:
    """The environment the Claude CLI child gets: this process's, minus every credential it does not need."""
    return strip_secret_env(os.environ if environ is None else environ, keep=CLAUDE_CLI_SIGN_IN_ENV_KEEP)


@lru_cache(maxsize=8)
def _version_banner(path: str) -> str:
    refusal = _installed_claude_cli_refusal(path)
    if refusal:
        return refusal
    try:
        out = subprocess.run(
            [path, "--version"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=30,
            check=False,
            shell=False,
            env=claude_cli_child_env(),
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        return f"cannot run {path}: {exc}"
    banner = f"{out.stdout or ''}{out.stderr or ''}".strip()
    if _VERSION_MARKER not in banner:
        return f"{path} is not the Claude Code CLI (no '{_VERSION_MARKER}' in --version output)"
    return ""


def _desktop_bundle_candidates() -> list[str]:
    found: list[str] = []
    for pattern in _DESKTOP_BUNDLE_GLOBS:
        expanded = Path(pattern).expanduser()
        anchor = Path(expanded.anchor)
        found.extend(str(p) for p in sorted(anchor.glob(str(expanded.relative_to(anchor))), reverse=True))
    return [p for p in found if os.access(p, os.X_OK)]


#: The Claude CLIs installed when this process started: ``claude`` on ``PATH``, ``CLAUDE_CLI_BIN`` and the
#: desktop app's bundled builds. A fake a test later puts on ``PATH`` or names in ``CLAUDE_CLI_BIN`` is therefore
#: not "installed".
_CLAUDE_ON_PATH_AT_IMPORT = path_lookup_at_import("claude")
_CLAUDE_CLI_BIN_AT_IMPORT = os.environ.get(CLAUDE_CLI_ENV_VAR, "")
_DESKTOP_BUNDLES_AT_IMPORT = tuple(_desktop_bundle_candidates())


def installed_claude_cli_realpaths() -> frozenset[str]:
    """Real paths of the Claude CLIs installed on this machine; each carries a real Claude subscription sign-in.

    The standalone install under ``~/.local/bin`` (the home folder comes from the user database, so a test that
    moves ``HOME`` does not hide it), and the ``PATH``, ``CLAUDE_CLI_BIN`` and desktop-bundle builds found at import.
    """
    return installed_realpaths(
        (
            str(account_home() / ".local" / "bin" / "claude"),
            _CLAUDE_ON_PATH_AT_IMPORT,
            _CLAUDE_CLI_BIN_AT_IMPORT,
            *_DESKTOP_BUNDLES_AT_IMPORT,
        )
    )


def _installed_claude_cli_refusal(binary: str | os.PathLike[str]) -> str:
    """Checked before every Claude CLI process start: a test may run a fake CLI, never an installed one."""
    return installed_cli_refusal(binary, cli="Claude CLI", installed=installed_claude_cli_realpaths())


def _candidate_bin(claude_bin: str | os.PathLike[str] | None, *, allow_desktop_bundle: bool) -> str:
    path = str(claude_bin or os.environ.get(CLAUDE_CLI_ENV_VAR) or "")
    if not path:
        path = shutil.which("claude") or ""
    if not path and allow_desktop_bundle:
        bundled = _desktop_bundle_candidates()
        path = bundled[0] if bundled else ""
    return path


def resolve_claude_bin(
    claude_bin: str | os.PathLike[str] | None = None,
    *,
    allow_desktop_bundle: bool = False,
) -> str:
    """Return a verified Claude Code CLI path or raise :class:`ClaudeCliUnavailable`."""
    path = _candidate_bin(claude_bin, allow_desktop_bundle=allow_desktop_bundle)
    if not path:
        raise ClaudeCliUnavailable(
            f"Claude Code CLI not found: set {CLAUDE_CLI_ENV_VAR} or put 'claude' on PATH and sign in with "
            "your Claude subscription (no API key is used)"
        )
    reason = _version_banner(path)
    if reason:
        raise ClaudeCliUnavailable(reason)
    return path


def claude_cli_ready(
    claude_bin: str | os.PathLike[str] | None = None,
    *,
    allow_desktop_bundle: bool = False,
) -> tuple[bool, str]:
    """Cheap preflight: a genuine Claude Code CLI is configured (does not call a model)."""
    try:
        resolve_claude_bin(claude_bin, allow_desktop_bundle=allow_desktop_bundle)
    except ClaudeCliUnavailable as exc:
        return False, str(exc)
    return True, ""


def build_claude_argv(
    binary: str,
    *,
    model: str,
    json_schema: dict[str, Any] | None = None,
    effort: str | None = None,
    system_prompt: str | None = None,
) -> list[str]:
    argv = [
        binary,
        "-p",
        "--model",
        model,
        "--output-format",
        "json",
        "--tools",
        "",
        "--strict-mcp-config",
        "--no-session-persistence",
    ]
    norm_effort = str(effort or "").strip().lower()
    if norm_effort in _EFFORTS:
        argv += ["--effort", norm_effort]
    if system_prompt:
        argv += ["--system-prompt", system_prompt]
    if json_schema is not None:
        argv += ["--json-schema", json.dumps(json_schema)]
    return argv


def _reported_models(payload: dict[str, Any]) -> list[str]:
    model_usage = payload.get("modelUsage")
    if isinstance(model_usage, dict):
        return [str(k) for k in model_usage if str(k).strip()]
    return []


def _bundled_thinking_tokens(payload: dict[str, Any], usage: dict[str, Any], reported_model: str) -> int | None:
    """Return the hidden thinking tokens the Claude CLI counts inside ``usage.output_tokens``.

    The CLI reports them as ``usage.output_tokens_details.thinking_tokens`` (and per model as
    ``modelUsage.<model>.thinkingTokens``), never as a top-level ``thinking_tokens`` key, so consumers
    that read the top-level key would treat every thinking token as visible draft output.
    """
    details = usage.get("output_tokens_details")
    if isinstance(details, dict):
        value = details.get("thinking_tokens")
        if isinstance(value, int) and not isinstance(value, bool) and value >= 0:
            return value
    model_usage = payload.get("modelUsage")
    per_model = model_usage.get(reported_model) if isinstance(model_usage, dict) else None
    if isinstance(per_model, dict):
        value = per_model.get("thinkingTokens")
        if isinstance(value, int) and not isinstance(value, bool) and value >= 0:
            return value
    return None


def _matches_requested(requested: str, reported: str) -> bool:
    try:
        return approved_drafting_model_label(reported) == approved_drafting_model_label(requested)
    except UnapprovedDraftingModelError:  # guardian: allow-silent-swallow -- an unapproved reported model is a mismatch (False), which the caller refuses
        return False


def parse_claude_json(stdout: str) -> dict[str, Any]:
    text = (stdout or "").strip()
    if not text:
        raise ClaudeCliError("Claude CLI printed no result")
    try:
        payload = json.loads(text)
    except ValueError:
        # Some builds print a JSON array of events; the last "result" event carries the answer.
        payload = None
    if isinstance(payload, list):
        results = [e for e in payload if isinstance(e, dict) and e.get("type") == "result"]
        payload = results[-1] if results else None
    if not isinstance(payload, dict):
        raise ClaudeCliError("Claude CLI output is not a JSON result object")
    return payload


def run_claude(
    prompt: str,
    *,
    model: str,
    json_schema: dict[str, Any] | None = None,
    effort: str | None = None,
    system_prompt: str | None = None,
    timeout_s: int = 600,
    claude_bin: str | os.PathLike[str] | None = None,
    allow_desktop_bundle: bool = False,
    _resolver: Callable[..., str] | None = None,
) -> ClaudeResult:
    """Draft with an approved Claude model through the signed-in, keyless headless Claude CLI."""
    if not str(prompt or "").strip():
        raise ClaudeCliError("empty prompt")
    label = approved_drafting_model_label(model)
    if _resolver is not None:
        binary = _resolver(claude_bin)
    else:
        binary = resolve_claude_bin(claude_bin, allow_desktop_bundle=allow_desktop_bundle)
    argv = build_claude_argv(binary, model=model, json_schema=json_schema, effort=effort, system_prompt=system_prompt)
    refusal = _installed_claude_cli_refusal(argv[0])
    if refusal:
        raise ClaudeCliUnavailable(refusal)
    env = claude_cli_child_env()
    deadline = time.monotonic() + float(timeout_s)
    started = time.monotonic()
    with tempfile.TemporaryDirectory(prefix="claude_transport_") as tmp:
        try:
            with _acquire_slot(deadline - time.monotonic()) as queue_wait_s:
                run_timeout = max(1, math.ceil(deadline - time.monotonic()))
                proc = subprocess.run(
                    argv,
                    input=prompt,
                    cwd=tmp,
                    env=env,
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    timeout=run_timeout,
                    check=False,
                    shell=False,
                )
        except subprocess.TimeoutExpired as exc:
            raise ClaudeCliError(f"Claude CLI timed out after {timeout_s}s") from exc
        except OSError as exc:
            raise ClaudeCliError(f"Claude CLI failed to start: {exc}") from exc
        stray = [p.name for p in Path(tmp).iterdir()]
    try:
        payload = parse_claude_json(proc.stdout)
    except ClaudeCliError:
        if proc.returncode != 0:
            raise ClaudeCliError(
                f"Claude CLI exit={proc.returncode}: {(proc.stderr or proc.stdout or '').strip()[:300]}"
            ) from None
        raise
    if proc.returncode != 0 or payload.get("is_error") or str(payload.get("subtype") or "success") != "success":
        detail = str(payload.get("result") or "")[:300]
        api_error = str(payload.get("api_error") or "")
        hint = " (sign in to the Claude CLI with your subscription: run `claude` then /login)" if api_error == "no_credential" else ""
        raise ClaudeCliError(
            f"Claude CLI returned an error result (exit={proc.returncode}, {payload.get('subtype')}, "
            f"api_error={api_error or 'none'}): {detail}{hint}"
        )
    if stray:
        raise ClaudeCliError(f"files appeared in the isolated cwd: {stray}")
    reported = _reported_models(payload)
    if not reported:
        raise ClaudeCliError("no model usage in the Claude CLI result (missing receipt)")
    matching = [m for m in reported if _matches_requested(model, m)]
    if not matching:
        raise ClaudeCliError(f"model mismatch: requested {model!r}, Claude CLI reported {reported!r}")
    usage = dict(payload.get("usage") or {})
    total = sum(v for k, v in usage.items() if k.endswith("_tokens") and isinstance(v, (int, float)))
    if total <= 0:
        raise ClaudeCliError("no real token usage in the Claude CLI result (missing receipt)")
    if "thinking_tokens" not in usage:
        # Surface the thinking bundled in output_tokens under the key every usage consumer reads (the usage
        # convention: output_tokens includes thinking_tokens), so output budgets count only visible text.
        thinking = _bundled_thinking_tokens(payload, usage, matching[0])
        if thinking is not None:
            usage["thinking_tokens"] = thinking
    session_id = str(payload.get("session_id") or "").strip() or None
    duration_ms = payload.get("duration_ms")
    return ClaudeResult(
        model_requested=model,
        model_reported=matching[0],
        drafting_model_label=label,
        status="SUCCESS",
        response=str(payload.get("result") or ""),
        structured_output=payload.get("structured_output"),
        usage=usage,
        duration_seconds=(float(duration_ms) / 1000.0)
        if isinstance(duration_ms, (int, float))
        else time.monotonic() - started,
        session_id=session_id,
        queue_wait_seconds=queue_wait_s,
    )


__all__ = [
    "CLAUDE_CLI_ENV_VAR",
    "CLAUDE_CLI_SIGN_IN_ENV_KEEP",
    "CLAUDE_MAX_CONCURRENCY_ENV_VAR",
    "ClaudeCliError",
    "ClaudeCliUnavailable",
    "ClaudeResult",
    "DEFAULT_CLAUDE_MAX_CONCURRENCY",
    "TRANSPORT_ID",
    "build_claude_argv",
    "claude_cli_child_env",
    "claude_cli_ready",
    "parse_claude_json",
    "installed_claude_cli_realpaths",
    "resolve_claude_bin",
    "run_claude",
]
