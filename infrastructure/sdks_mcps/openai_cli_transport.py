"""Keyless headless OpenAI CLI transport for judge-style calls (``codex exec``).

Operator decision 12/18/2026: judge-style calls run only on the headless OpenAI CLI signed in with the
operator's ChatGPT account. Every judge, selector,
auditor and research call reaches the CLI through this module (:func:`run_openai_cli` for a strict schema,
:func:`run_openai_cli_structured` for an ordinary one); the model pairing per role is
``infrastructure.sdks_mcps.openai_cli_judge_pairing``.

Guarantees enforced here (each one is checked, not assumed):
  * The model must be on ``drafting_model_ssot.APPROVED_OPENAI_CLI_JUDGE_MODELS``, checked before launch.
  * The child environment is built from an allowlist (``OPENAI_CLI_CHILD_ENV_ALLOWLIST``), never copied from
    this process: no commercial provider key, token or secret reaches the CLI, so it can only use the ChatGPT
    sign-in, and no CA-bundle override (``SSL_CERT_FILE``, ``CURL_CA_BUNDLE`` ...) replaces the system trust
    store the CLI needs to reach the ChatGPT workspace backend. This module never reads a key or a credential
    file.
  * The prompt goes on stdin (``-``), so prompt size is not capped by argv limits.
  * The child runs read-only, ephemeral, in a fresh empty working directory, ignoring the user's
    ``config.toml`` and exec-policy rules, with every tool feature turned off (``HARDENING_ARGS``).
  * After the run: exit code 0; a ``turn.completed`` event and no ``turn.failed``/``error`` event; zero
    items other than the final message, reasoning and CLI warnings; the working directory is still empty;
    the CLI did not fall back to unknown-model metadata; with a schema, the final message parses as JSON
    and validates against it; ``output_tokens > 0`` and a thread id are present.

Harness prompt (measured 12/18/2026 on codex-cli 0.154.0, gpt-5.6-sol, low effort, the same small judge
prompt): plain ``codex exec`` sends about 15,600 input tokens of the OpenAI CLI's own harness. Turning off the
skills/apps/permissions/environment instructions, the multi-agent hint and the tool features cut it to
about 5,950; ignoring the user config to about 5,180; replacing the OpenAI CLI's built-in coding-agent instructions
with the short neutral ``JUDGE_BASE_INSTRUCTIONS`` (``model_instructions_file``) to about 1,660.
Re-measured 12/20/2026 on the ChatGPT app's codex-cli 0.177.3 (the judging binary, see
``CHATGPT_APP_OPENAI_CLI_BIN``), gpt-6.2-sol, low effort, the same prompt: every ``DISABLED_FEATURES`` name
still exists and the trimmed call used 2,690 input tokens (an untrimmed probe used 16,316), under
``OPENAI_CLI_TRIMMED_INPUT_TOKEN_CEILING``.

Known gaps (stated, not hidden):
  * The served model cannot be confirmed. ``codex exec --json`` events (``thread.started``,
    ``turn.started``, ``item.*``, ``turn.completed``) carry no model id, ``--ephemeral`` writes no session
    file, and ``codex debug models`` lists the catalog, not what served a call. ``OpenAICliResult.model_reported``
    is therefore always ``None``; the only model checks are the approved-list check before launch and the
    CLI's own unknown-model warning, which fails the call.
  * OpenAI CLI ignores unknown ``-c`` keys silently, so a CLI update could quietly stop a harness trim from
    working (the call still succeeds, just with more input tokens). ``ops_scripts/openai_cli_smoke.py``
    prints input tokens per model, and the readiness stage 11 canary (``tools/live_canary_release_auditor.py``)
    fails when a call uses more than ``OPENAI_CLI_TRIMMED_INPUT_TOKEN_CEILING`` input tokens. Unknown ``--disable``
    features fail the call loudly.
  * OpenAI CLI sends the output schema in strict mode: every object needs ``additionalProperties: false`` and
    every property listed in ``required``. :func:`strict_schema_problems` rejects other schemas before launch.
"""

from __future__ import annotations

import hashlib
import json
import logging
import math
import os
import re
import signal
import subprocess
import tempfile
import threading
import time
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from functools import lru_cache
from pathlib import Path
from typing import Any

from infrastructure.runtime.call_deadline import remaining_call_budget
from infrastructure.sdks_mcps.drafting_model_ssot import (
    approved_openai_cli_judge_model,
    approved_openai_cli_judge_model_label,
)
from infrastructure.sdks_mcps.installed_cli_test_guard import (
    account_home,
    installed_cli_refusal,
    installed_realpaths,
    path_lookup_at_import,
)
from infrastructure.sdks_mcps.openai_cli_sign_in_gate import JudgeSignInError, check_judge_sign_in

_log = logging.getLogger(__name__)

OPENAI_CLI_ENV_VAR = "OPENAI_CLI_BIN"
#: The only variables the OpenAI CLI child process receives (``openai_cli_child_env``). Measured 12/21/2026 on
#: codex-cli 0.177.3: ``--version`` and ``login status`` work with an empty environment, and a live judge call works
#: with exactly this set. Everything else stays out, in particular:
#:   * CA-bundle overrides (``SSL_CERT_FILE``, ``SSL_CERT_DIR``, ``CURL_CA_BUNDLE``, ``REQUESTS_CA_BUNDLE``): the shared
#:     ``~/.config/ai_env/common.env`` sets ``SSL_CERT_FILE`` and ``CURL_CA_BUNDLE`` for Python tools, and with them
#:     the CLI fails every call with "workspace routing discovery failed" (A/B probe, 12/21/2026). Without them it
#:     uses the system trust store, which already trusts the corporate TLS proxy;
#:   * every token, key and secret (``GITHUB_TOKEN``, ``HF_TOKEN``, provider keys ...);
#:   * proxy settings: none were needed on the measured network. A machine that reaches the internet only through
#:     an explicit proxy must add its proxy variable here on purpose (a proxy URL can carry credentials).
#: ``HOME`` and ``CODEX_HOME`` locate the CLI's sign-in; ``TMPDIR`` its temporary files; ``PATH``, ``USER``,
#: ``LOGNAME`` and the locale variables are the basic process identity.
OPENAI_CLI_CHILD_ENV_ALLOWLIST: tuple[str, ...] = (
    "HOME",
    "CODEX_HOME",
    "TMPDIR",
    "PATH",
    "USER",
    "LOGNAME",
    "LANG",
    "LC_ALL",
    "LC_CTYPE",
)
#: The OpenAI CLI bundled with the ChatGPT desktop app: the operator's judging binary (12/20/2026). Older
#: standalone installs (``~/.local/bin/codex`` 0.154.0) lack the approved judge model in their catalog, and
#: ``PATH`` still resolves ``codex`` to one, so ``PATH`` is never searched. This path is a small ``sh`` wrapper
#: that execs ``../CodexCLI.app/Contents/MacOS/codex``; :func:`resolve_openai_cli_executable` follows it, and the
#: CLI's identity (version, SHA-256) is always taken from that real executable.
CHATGPT_APP_OPENAI_CLI_BIN = "/Applications/ChatGPT.app/Contents/Resources/codex-cli/bin/codex"
#: Oldest OpenAI CLI accepted for judging: the first build verified to serve ``gpt-6.2-sol`` with the trims
#: in ``HARDENING_ARGS``. An older binary is refused before any call.
MIN_OPENAI_CLI_VERSION: tuple[int, int, int] = (0, 177, 3)
OPENAI_CLI_MAX_CONCURRENCY_ENV_VAR = "OPENAI_CLI_MAX_CONCURRENCY"
DEFAULT_OPENAI_CLI_MAX_CONCURRENCY = 4
DEFAULT_OPENAI_CLI_EFFORT = "low"
DEFAULT_OPENAI_CLI_TIMEOUT_S = 600
TRANSPORT_ID = "openai_cli"
#: Reasoning efforts every approved model accepts (from ``codex debug models``, 12/18/2026).
OPENAI_CLI_EFFORTS: frozenset[str] = frozenset({"low", "medium", "high", "xhigh", "max"})
_VERSION_MARKER = "codex-cli"
CANCEL_POLL_INTERVAL_S = 0.5
#: A call still unanswered after this long is taken as hung: it is killed and started once more inside the same
#: budget. Judge calls measured on 12/21/2026 took 13 s at the median and 31 s at most, while one that hung used
#: up its whole budget and blocked a run whose draft passed in 10 s when judged again.
OPENAI_CLI_STALL_LIMIT_S = 150.0
#: Efforts whose answer can honestly take longer than the stall limit; those calls keep their whole budget.
_NO_STALL_LIMIT_EFFORTS: frozenset[str] = frozenset({"xhigh", "max"})

#: Neutral replacement for OpenAI CLI's built-in coding-agent instructions (``model_instructions_file``).
JUDGE_BASE_INSTRUCTIONS = (
    "You are a careful evaluator running without tools. Answer the user's request directly and completely "
    "in your final message, following any output format it specifies. Do not run commands, read or write "
    "files, browse, or call any tool."
)

#: Features turned off for every call (each name exists in ``codex features list`` on 0.154.0 and 0.177.3; an unknown
#: name makes the CLI exit non-zero, so a renamed feature fails loudly instead of silently re-enabling).
DISABLED_FEATURES: tuple[str, ...] = (
    "apps",
    "browser_use",
    "code_mode_host",
    "goals",
    "hooks",
    "image_generation",
    "in_app_browser",
    "multi_agent",
    "plugins",
    "shell_tool",
    "skill_search",
    "sleep_tool",
    "tool_suggest",
    "unified_exec",
    "view_image",
)

#: Config overrides that drop harness instructions and remaining tools (unknown keys are ignored by the OpenAI CLI).
CONFIG_OVERRIDES: tuple[str, ...] = (
    "skills.include_instructions=false",
    "include_permissions_instructions=false",
    "include_apps_instructions=false",
    "include_environment_context=false",
    "agents.enabled=false",
    'web_search="disabled"',
    "tools.update_plan.enabled=false",
)

#: Every hardening argument added to ``codex exec`` (besides model, effort, sandbox, schema and I/O paths).
HARDENING_ARGS: tuple[str, ...] = (
    "--ignore-user-config",
    "--ignore-rules",
    *(arg for name in DISABLED_FEATURES for arg in ("--disable", name)),
    *(arg for kv in CONFIG_OVERRIDES for arg in ("-c", kv)),
)

#: Input-token ceiling for a small call made with the trims above (``HARDENING_ARGS`` plus
#: ``JUDGE_BASE_INSTRUCTIONS``). Measured 12/18/2026: about 1,660 to 1,674 input tokens trimmed, about 15,600
#: untrimmed. OpenAI CLI ignores unknown ``-c`` keys silently, so a call above this ceiling means a CLI update
#: stopped honouring a trim; the readiness stage 11 canary fails on it.
OPENAI_CLI_TRIMMED_INPUT_TOKEN_CEILING = 4_000

#: Stream item types that are not tool use: the answer, reasoning summaries and CLI warnings.
ALLOWED_ITEM_TYPES: frozenset[str] = frozenset({"agent_message", "reasoning", "error"})

_QUOTA_RE = re.compile(
    r"(?:usage[ _-]?limit|out of credits|rate[ _-]?limit|too many requests|\b429\b|insufficient_quota|quota)",
    re.IGNORECASE,
)
_MODEL_UNAVAILABLE_RE = re.compile(
    r"(?:model_not_in_accessible_catalog|model_not_found|is not supported when using codex"
    r"|does not exist or you do not have access)",
    re.IGNORECASE,
)
_SCHEMA_REJECTED_RE = re.compile(r"invalid_json_schema|invalid schema for response_format", re.IGNORECASE)
_UNKNOWN_MODEL_WARNING_RE = re.compile(r"model metadata for `[^`]*` not found", re.IGNORECASE)
#: The CLI never reached the ChatGPT workspace backend (codex-cli 0.177.3 wording, 12/21/2026).
_BACKEND_UNREACHABLE_RE = re.compile(
    r"workspace routing discovery (?:failed|timed out|unauthorized)|selected workspace missing from routing discovery"
    r"|error sending request for url|certificate verify failed|invalid peer certificate|UnknownIssuer"
    r"|dns error|failed to lookup address",
    re.IGNORECASE,
)


class OpenAICliTransportError(RuntimeError):
    """Raised for any violated guarantee or failed call; the message states which one.

    ``code`` names the cause in a stable, machine-readable way (``OPENAI_CLI_*``); every subclass sets its own.
    A caller that blocks a judge on this error reports the code, never a verdict.
    """

    code = "OPENAI_CLI_CALL_FAILED"


class OpenAICliUnavailable(OpenAICliTransportError):
    """No genuine OpenAI CLI binary is configured on this machine."""

    code = "OPENAI_CLI_UNAVAILABLE"


class OpenAICliBackendUnreachableError(OpenAICliTransportError):
    """The CLI started but could not reach the ChatGPT workspace backend (routing discovery, TLS, DNS)."""

    code = "OPENAI_CLI_BACKEND_UNREACHABLE"


class OpenAICliSignInRefused(OpenAICliUnavailable):
    """The CLI's sign-in may not judge (no sign-in, an API key, or another plan or domain): fail closed.

    ``code`` is the gate's ``JUDGE_SIGN_IN_*`` code; ``sign_in`` holds only plan type, domain and pass/fail.
    """

    def __init__(self, exc: JudgeSignInError) -> None:
        self.code = exc.code
        self.sign_in = exc.receipt()
        super().__init__(str(exc))


def check_openai_cli_sign_in() -> dict[str, Any]:
    """The judge sign-in receipt (plan type, email domain, passed), or raise :class:`OpenAICliSignInRefused`."""
    try:
        return check_judge_sign_in().receipt()
    except JudgeSignInError as exc:
        raise OpenAICliSignInRefused(exc) from exc


class OpenAICliModelUnavailableError(OpenAICliTransportError):
    """The ChatGPT account cannot use the requested model (or the CLI does not know it)."""

    code = "OPENAI_CLI_MODEL_UNAVAILABLE"


class OpenAICliQuotaExhaustedError(OpenAICliTransportError):
    """The ChatGPT account hit a usage limit, rate limit or quota (429)."""

    code = "OPENAI_CLI_QUOTA_EXHAUSTED"


class OpenAICliTimeoutError(OpenAICliTransportError):
    """The call (slot wait plus run) did not finish within its budget."""

    code = "OPENAI_CLI_TIMEOUT"


class OpenAICliStalledError(OpenAICliTimeoutError):
    """The first try gave no answer within the stall limit, with enough budget left for a second try."""


class OpenAICliCancelledError(OpenAICliTransportError):
    """The caller cancelled an in-flight call (e.g. its lane hit its wall-clock deadline)."""

    code = "OPENAI_CLI_CANCELLED"


class OpenAICliToolUseError(OpenAICliTransportError):
    """The stream shows a tool item (command, file change, MCP, web search, plan, ...)."""

    code = "OPENAI_CLI_TOOL_USE"


class OpenAICliStrayFileError(OpenAICliTransportError):
    """Files appeared in the isolated working directory."""

    code = "OPENAI_CLI_STRAY_FILE"


class OpenAICliSchemaError(OpenAICliTransportError):
    """The output schema is not strict-mode compatible (rejected before launch or by the service)."""

    code = "OPENAI_CLI_SCHEMA_REJECTED"


class OpenAICliOutputInvalidError(OpenAICliTransportError):
    """The final message is missing, not JSON, or does not validate against the schema."""

    code = "OPENAI_CLI_OUTPUT_INVALID"


@dataclass(frozen=True)
class OpenAICliResult:
    """Receipt of one successful ``codex exec`` call.

    ``model_reported`` is always ``None``: the OpenAI CLI does not report the served model (see module doc).
    ``usage`` holds the CLI's ``turn.completed`` usage plus ``total_tokens`` (input + output) and
    ``thinking_tokens`` (reasoning tokens, already counted inside ``output_tokens``).
    """

    model_requested: str
    judge_model_label: str
    effort: str
    status: str
    response: str
    structured_output: Any
    usage: dict[str, Any] = field(default_factory=dict)
    thread_id: str = ""
    duration_seconds: float = 0.0
    queue_wait_seconds: float = 0.0
    warnings: tuple[str, ...] = ()
    model_reported: str | None = None
    transport: str = TRANSPORT_ID
    # The judge sign-in that ran the call: plan type, email domain and pass/fail only.
    sign_in: dict[str, Any] = field(default_factory=dict)
    # 2 when the first try hung and was killed; a try that returned anything is never repeated.
    attempts: int = 1


# ---------------------------------------------------------------------------------------------------
# Concurrency
# ---------------------------------------------------------------------------------------------------
_CONCURRENCY_LOCK = threading.Lock()
_CONCURRENCY_LIMIT = DEFAULT_OPENAI_CLI_MAX_CONCURRENCY
_CLI_SEMAPHORE = threading.BoundedSemaphore(DEFAULT_OPENAI_CLI_MAX_CONCURRENCY)


def resolve_openai_cli_max_concurrency(explicit: int | None = None) -> int:
    """Concurrency cap for ``codex exec`` calls (explicit > ``OPENAI_CLI_MAX_CONCURRENCY`` > default 4)."""
    if explicit is not None:
        return max(1, int(explicit))
    raw = str(os.environ.get(OPENAI_CLI_MAX_CONCURRENCY_ENV_VAR) or "").strip()
    if raw:
        try:
            return max(1, int(raw))
        except ValueError:
            return DEFAULT_OPENAI_CLI_MAX_CONCURRENCY
    return DEFAULT_OPENAI_CLI_MAX_CONCURRENCY


@contextmanager
def _acquire_cli_slot(timeout_s: float, max_concurrency: int | None = None) -> Iterator[float]:
    """Hold one process-wide CLI slot; yields the queue wait. Waiting past ``timeout_s`` raises a timeout."""
    global _CONCURRENCY_LIMIT, _CLI_SEMAPHORE
    target = resolve_openai_cli_max_concurrency(max_concurrency)
    with _CONCURRENCY_LOCK:
        if target != _CONCURRENCY_LIMIT:
            _CONCURRENCY_LIMIT = target
            _CLI_SEMAPHORE = threading.BoundedSemaphore(target)
        sem = _CLI_SEMAPHORE
    start = time.monotonic()
    if not sem.acquire(timeout=max(0.0, float(timeout_s))):
        raise OpenAICliTimeoutError(f"no OpenAI CLI slot free within {timeout_s:.0f}s")
    try:
        yield round(time.monotonic() - start, 4)
    finally:
        sem.release()


# ---------------------------------------------------------------------------------------------------
# Binary resolution
# ---------------------------------------------------------------------------------------------------
#: ``codex`` (the OpenAI CLI's binary name) on ``PATH`` as this process started, and the ChatGPT app's CLI path as
#: this module defined it: a fake a test later puts on ``PATH`` or names in ``CHATGPT_APP_OPENAI_CLI_BIN`` is
#: therefore not "installed".
_OPENAI_CLI_ON_PATH_AT_IMPORT = path_lookup_at_import("codex")
_CHATGPT_APP_OPENAI_CLI_BIN_AT_IMPORT = CHATGPT_APP_OPENAI_CLI_BIN


def installed_openai_cli_realpaths() -> frozenset[str]:
    """Real paths of the OpenAI CLIs installed on this machine; each carries a real ChatGPT sign-in.

    The ChatGPT app's bundled CLI (its wrapper and the executable the wrapper execs, which is what every call
    runs), the older standalone install under ``~/.local/bin`` and the ``codex`` ``PATH`` found at import. The
    home folder comes from the user database, so a test that moves ``HOME`` does not hide an install.
    """
    candidates = (
        _CHATGPT_APP_OPENAI_CLI_BIN_AT_IMPORT,
        str(account_home() / ".local" / "bin" / "codex"),
        _OPENAI_CLI_ON_PATH_AT_IMPORT,
    )
    found = set(installed_realpaths(candidates))
    for cand in candidates:
        if cand and os.path.exists(cand):
            try:
                found.add(resolve_openai_cli_executable(cand))
            except OpenAICliUnavailable:
                continue  # a broken wrapper runs nothing; its own real path is already in the set
    return frozenset(found)


def _installed_openai_cli_refusal(binary: str | os.PathLike[str]) -> str:
    """Checked before every OpenAI CLI process start: a test may run a fake CLI, never an installed one."""
    return installed_cli_refusal(binary, cli="OpenAI CLI", installed=installed_openai_cli_realpaths())


def default_openai_cli_bin_candidates() -> tuple[str, ...]:
    """Where the OpenAI CLI is looked for when neither ``openai_cli_bin=`` nor ``OPENAI_CLI_BIN`` is set.

    Only the ChatGPT desktop app's bundled CLI. ``PATH`` is never searched: it still resolves ``codex`` to an
    old standalone install whose catalog lacks the approved judge model.
    """
    return (CHATGPT_APP_OPENAI_CLI_BIN,)


def _candidate_bin(openai_cli_bin: str | os.PathLike[str] | None) -> str:
    path = str(openai_cli_bin or os.environ.get(OPENAI_CLI_ENV_VAR) or "")
    if path:
        if not os.path.isabs(path):
            # A bare name would be looked up on PATH by the OS; PATH is never used to find the CLI.
            raise OpenAICliUnavailable(
                f"OpenAI CLI path {path!r} is not absolute; give the full path (PATH is never searched), "
                f"e.g. {CHATGPT_APP_OPENAI_CLI_BIN}"
            )
        return path
    for cand in default_openai_cli_bin_candidates():
        if Path(cand).is_file() and os.access(cand, os.X_OK):
            return cand
    return ""


# The ChatGPT app's ``bin/codex`` wrapper ends with: exec "$bin_dir/../CodexCLI.app/Contents/MacOS/codex" "$@"
_WRAPPER_EXEC_RE = re.compile(r'^\s*exec\s+"\$bin_dir/([^"\s]+)"\s+"\$@"\s*$', re.MULTILINE)
_WRAPPER_MAX_BYTES = 4096


def resolve_openai_cli_executable(path: str | os.PathLike[str]) -> str:
    """The real OpenAI CLI executable behind ``path`` (symlinks and the ChatGPT app's wrapper followed).

    The ChatGPT app ships ``bin/codex`` as a small ``sh`` script that execs
    ``$bin_dir/../CodexCLI.app/Contents/MacOS/codex "$@"``. A script of that shape resolves to its target, so the
    version check, the identity hash and every call use the executable that actually runs. Any other file is its
    own executable. A wrapper whose target is not an executable file raises :class:`OpenAICliUnavailable`.
    """
    real = os.path.realpath(os.fspath(path))
    try:
        with open(real, "rb") as fh:
            head = fh.read(_WRAPPER_MAX_BYTES + 1)
    except OSError as exc:
        raise OpenAICliUnavailable(f"cannot read OpenAI CLI {path}: {exc}") from exc
    if not head.startswith(b"#!") or len(head) > _WRAPPER_MAX_BYTES:
        return real
    match = _WRAPPER_EXEC_RE.search(head.decode("utf-8", errors="replace"))
    if match is None:
        return real
    target = os.path.realpath(os.path.join(os.path.dirname(real), match.group(1)))
    if not (Path(target).is_file() and os.access(target, os.X_OK)):
        raise OpenAICliUnavailable(f"OpenAI CLI wrapper {path} execs {target}, which is not an executable file")
    return target


@lru_cache(maxsize=8)
def _version_banner(path: str) -> tuple[int, str]:
    """``(returncode, output)`` of ``path --version``; ``(-1, reason)`` when it cannot run."""
    refusal = _installed_openai_cli_refusal(path)
    if refusal:
        return -1, refusal
    try:
        out = subprocess.run(
            [path, "--version"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=30,
            check=False,
            shell=False,
            stdin=subprocess.DEVNULL,
            env=openai_cli_child_env(),
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        return -1, f"cannot run {path}: {exc}"
    return out.returncode, f"{out.stdout or ''}{out.stderr or ''}".strip()


def _version_problem(path: str) -> str:
    """Empty when ``path --version`` names the OpenAI CLI at or above the floor; otherwise why it does not."""
    returncode, banner = _version_banner(path)
    if returncode == -1:
        return banner
    if returncode != 0 or _VERSION_MARKER not in banner:
        return f"{path} is not the OpenAI CLI (no '{_VERSION_MARKER}' in --version output)"
    version = parse_openai_cli_version(banner)
    floor = ".".join(str(part) for part in MIN_OPENAI_CLI_VERSION)
    if version is None:
        return f"{path} does not report an OpenAI CLI version (need {floor} or newer)"
    if version < MIN_OPENAI_CLI_VERSION:
        shown = ".".join(str(part) for part in version)
        return (
            f"{path} is OpenAI CLI {shown}, older than {floor}: its model catalog lacks the approved judge "
            f"model. Use the ChatGPT app's bundled CLI ({CHATGPT_APP_OPENAI_CLI_BIN}) or set {OPENAI_CLI_ENV_VAR}"
        )
    return ""


_VERSION_RE = re.compile(r"codex-cli\s+(\d+)\.(\d+)\.(\d+)")


def parse_openai_cli_version(banner: str) -> tuple[int, int, int] | None:
    """``(major, minor, patch)`` from ``codex --version`` output (``"codex-cli 0.177.3"``), else ``None``."""
    match = _VERSION_RE.search(str(banner or ""))
    if match is None:
        return None
    return int(match.group(1)), int(match.group(2)), int(match.group(3))


def resolve_openai_cli_bin(openai_cli_bin: str | os.PathLike[str] | None = None) -> str:
    """Return the verified real OpenAI CLI executable or raise :class:`OpenAICliUnavailable` (calls no model).

    The candidate (``openai_cli_bin=``, else ``OPENAI_CLI_BIN``, else the ChatGPT app's CLI; never ``PATH``) is
    resolved to the executable behind it (:func:`resolve_openai_cli_executable`), and that file's ``--version`` must
    be at or above :data:`MIN_OPENAI_CLI_VERSION`. The returned path is what every call runs.
    """
    path = _candidate_bin(openai_cli_bin)
    if not path:
        raise OpenAICliUnavailable(
            f"OpenAI CLI not found: install the ChatGPT app ({CHATGPT_APP_OPENAI_CLI_BIN}) or set {OPENAI_CLI_ENV_VAR} "
            "to an absolute path, and sign in with ChatGPT (`codex login`; no API key is used)"
        )
    executable = resolve_openai_cli_executable(path)
    problem = _version_problem(executable)
    if problem:
        raise OpenAICliUnavailable(problem)
    return executable


@lru_cache(maxsize=8)
def _file_sha256(path: str, size: int, mtime_ns: int) -> str:
    """SHA-256 of a file's bytes (keyed by size and mtime so a replaced binary is re-hashed)."""
    digest = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def openai_cli_identity(openai_cli_bin: str | os.PathLike[str] | None = None) -> dict[str, str]:
    """Identity of the OpenAI CLI a call would run: entry path, real executable, its SHA-256 and version.

    Hash and version come from the real executable behind the ChatGPT app's wrapper, never the wrapper.
    Raises :class:`OpenAICliUnavailable` like :func:`resolve_openai_cli_bin`. Calls no model.
    """
    entry = _candidate_bin(openai_cli_bin)
    executable = resolve_openai_cli_bin(openai_cli_bin)
    stat = os.stat(executable)
    version = parse_openai_cli_version(_version_banner(executable)[1])
    return {
        "entry_path": entry,
        "executable_path": executable,
        "executable_sha256": _file_sha256(executable, stat.st_size, stat.st_mtime_ns),
        "version": ".".join(str(part) for part in version) if version else "",
    }


def openai_cli_ready(openai_cli_bin: str | os.PathLike[str] | None = None) -> tuple[bool, str]:
    """Cheap preflight: a genuine OpenAI CLI is configured and signed in on an allowed account (no model call)."""
    try:
        resolve_openai_cli_bin(openai_cli_bin)
        check_openai_cli_sign_in()
    except OpenAICliUnavailable as exc:
        return False, str(exc)
    return True, ""


# ---------------------------------------------------------------------------------------------------
# Schema checks
# ---------------------------------------------------------------------------------------------------
def strict_schema_problems(schema: Any, path: str = "$") -> list[str]:
    """Strict-mode problems the OpenAI CLI would reject: the root must be an object schema, and every object
    needs ``additionalProperties: false`` and every property in ``required``."""
    problems: list[str] = []
    if not isinstance(schema, dict):
        return [f"{path}: schema node is not an object"]
    if path == "$" and schema.get("type") != "object":
        problems.append("$: the root schema must have type 'object'")
    is_object = schema.get("type") == "object" or (isinstance(schema.get("type"), list) and "object" in schema["type"])
    props = schema.get("properties")
    if is_object or isinstance(props, dict):
        if schema.get("additionalProperties") is not False:
            problems.append(f"{path}: additionalProperties must be false")
        keys = set(props) if isinstance(props, dict) else set()
        missing = sorted(keys - set(schema.get("required") or []))
        if missing:
            problems.append(f"{path}: every property must be required (missing {missing})")
    for key, sub in (props or {}).items() if isinstance(props, dict) else ():
        problems.extend(strict_schema_problems(sub, f"{path}.properties.{key}"))
    items = schema.get("items")
    if isinstance(items, dict):
        problems.extend(strict_schema_problems(items, f"{path}.items"))
    for combo in ("anyOf", "oneOf", "allOf"):
        for idx, sub in enumerate(schema.get(combo) or []):
            problems.extend(strict_schema_problems(sub, f"{path}.{combo}[{idx}]"))
    for defs in ("$defs", "definitions"):
        for key, sub in (schema.get(defs) or {}).items():
            problems.extend(strict_schema_problems(sub, f"{path}.{defs}.{key}"))
    return problems


def _validate_against_schema(obj: Any, schema: dict[str, Any]) -> str:
    """Empty when ``obj`` validates against ``schema`` (JSON Schema 2020-12); otherwise the first error."""
    try:
        import jsonschema
    except ImportError as exc:  # fail closed: an unvalidated verdict must never pass
        raise OpenAICliTransportError("jsonschema is not installed; cannot validate OpenAI CLI output") from exc
    validator = jsonschema.Draft202012Validator(schema)
    errors = sorted(validator.iter_errors(obj), key=lambda e: list(e.absolute_path))
    if not errors:
        return ""
    first = errors[0]
    where = "/".join(str(p) for p in first.absolute_path) or "/"
    return f"{first.message} at {where}"


# ---------------------------------------------------------------------------------------------------
# Command line and stream parsing
# ---------------------------------------------------------------------------------------------------
def _toml_string(value: str) -> str:
    return json.dumps(str(value))


def build_openai_cli_argv(
    binary: str,
    *,
    model: str,
    effort: str,
    workdir: str,
    output_file: str,
    instructions_file: str,
    schema_file: str | None = None,
) -> list[str]:
    """``codex exec`` argv: prompt on stdin (``-``), read-only, ephemeral, JSONL events, every tool off."""
    argv = [
        binary,
        "exec",
        "-m",
        model,
        "-c",
        f"model_reasoning_effort={effort}",
        "-c",
        f"model_instructions_file={_toml_string(instructions_file)}",
        "-s",
        "read-only",
        "--skip-git-repo-check",
        "--ephemeral",
        "--json",
        *HARDENING_ARGS,
    ]
    if schema_file is not None:
        argv += ["--output-schema", schema_file]
    argv += ["-o", output_file, "-C", workdir, "-"]
    return argv


def parse_openai_cli_events(jsonl: str) -> dict[str, Any]:
    """Reduce ``codex exec --json`` output to thread id, usage, messages, warnings, tool items and errors."""
    thread_id = ""
    usage: dict[str, Any] | None = None
    messages: list[str] = []
    warnings: list[str] = []
    tool_items: list[str] = []
    errors: list[str] = []
    turn_failed = False
    for line in (jsonl or "").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            evt = json.loads(line)
        except ValueError as exc:
            raise OpenAICliTransportError(f"non-JSON line in OpenAI CLI stream: {line[:120]!r}") from exc
        if not isinstance(evt, dict):
            raise OpenAICliTransportError(f"non-object event in OpenAI CLI stream: {line[:120]!r}")
        kind = str(evt.get("type") or "")
        if kind == "thread.started":
            thread_id = str(evt.get("thread_id") or "")
        elif kind == "turn.completed":
            usage = dict(evt.get("usage") or {})
        elif kind == "turn.failed":
            turn_failed = True
            err = evt.get("error")
            errors.append(str(err.get("message") if isinstance(err, dict) else err or "turn failed"))
        elif kind == "error":
            errors.append(str(evt.get("message") or "error"))
        elif kind.startswith("item."):
            item = evt.get("item") if isinstance(evt.get("item"), dict) else {}
            item_type = str(item.get("type") or "")
            if item_type not in ALLOWED_ITEM_TYPES:
                label = f"{item_type or 'unknown'}:{item.get('id') or '?'}"
                if label not in tool_items:
                    tool_items.append(label)
            elif kind == "item.completed" and item_type == "agent_message":
                messages.append(str(item.get("text") or ""))
            elif kind == "item.completed" and item_type == "error":
                warnings.append(str(item.get("message") or ""))
    return {
        "thread_id": thread_id,
        "usage": usage,
        "messages": messages,
        "warnings": warnings,
        "tool_items": tool_items,
        "errors": errors,
        "turn_failed": turn_failed,
    }


def is_openai_cli_quota_error(text: BaseException | str) -> bool:
    """True when an exception or CLI message reports a usage limit, rate limit or quota (429)."""
    if isinstance(text, OpenAICliQuotaExhaustedError):
        return True
    return bool(_QUOTA_RE.search(str(text or "")))


def classify_openai_cli_failure(detail: str) -> type[OpenAICliTransportError]:
    """Map a failed call's error text to the most specific typed error."""
    if _BACKEND_UNREACHABLE_RE.search(detail):
        return OpenAICliBackendUnreachableError
    if _MODEL_UNAVAILABLE_RE.search(detail):
        return OpenAICliModelUnavailableError
    if _SCHEMA_REJECTED_RE.search(detail):
        return OpenAICliSchemaError
    if is_openai_cli_quota_error(detail):
        return OpenAICliQuotaExhaustedError
    return OpenAICliTransportError


def openai_cli_child_env(environ: Mapping[str, str] | None = None) -> dict[str, str]:
    """The environment every OpenAI CLI child gets: the allowlisted variables that are set, nothing else."""
    source = os.environ if environ is None else environ
    return {name: str(source[name]) for name in OPENAI_CLI_CHILD_ENV_ALLOWLIST if str(source.get(name) or "")}


# ---------------------------------------------------------------------------------------------------
# Process runner
# ---------------------------------------------------------------------------------------------------
def _run_process(
    argv: list[str],
    *,
    prompt: str,
    cwd: str,
    env: dict[str, str],
    timeout_s: float,
    should_cancel: Callable[[], bool] | None,
) -> subprocess.CompletedProcess[str]:
    """Run ``argv`` with ``prompt`` on stdin; kill its process group on timeout or cancel.

    Own process group: killing only the CLI could leave helper children holding the pipes open.

    The prompt is handed over as an open file, not a pipe. ``Popen.communicate`` stops feeding stdin once a
    timed-out call is repeated, so a prompt larger than the pipe's buffer (16 KB on macOS) that the CLI had
    not read within the first ``CANCEL_POLL_INTERVAL_S`` was never finished, and the CLI waited for the rest
    until its budget ran out.
    """
    refusal = _installed_openai_cli_refusal(argv[0])
    if refusal:
        raise OpenAICliUnavailable(refusal)
    # Unnamed temporary file: it has no path to leave behind and is gone when it is closed.
    with tempfile.TemporaryFile() as prompt_file:
        prompt_file.write(prompt.encode("utf-8"))
        prompt_file.seek(0)
        proc = subprocess.Popen(
            argv,
            cwd=cwd,
            env=env,
            stdin=prompt_file,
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
        proc.communicate(timeout=30)

    deadline = time.monotonic() + float(timeout_s)
    while True:
        if should_cancel is not None and should_cancel():
            _kill_group()
            raise OpenAICliCancelledError("OpenAI CLI cancelled by caller")
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            _kill_group()
            raise OpenAICliTimeoutError(f"codex exec timed out after {timeout_s:.0f}s")
        try:
            stdout, stderr = proc.communicate(timeout=min(CANCEL_POLL_INTERVAL_S, remaining))
        except subprocess.TimeoutExpired:
            continue
        return subprocess.CompletedProcess(argv, proc.returncode, stdout, stderr)


def _stray_files(workdir: str) -> list[str]:
    root = Path(workdir)
    return sorted(str(p.relative_to(root)) for p in root.rglob("*"))


# ---------------------------------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------------------------------
def run_openai_cli(
    prompt: str,
    model: str,
    json_schema: dict[str, Any] | None = None,
    effort: str | None = None,
    timeout_s: int = DEFAULT_OPENAI_CLI_TIMEOUT_S,
    openai_cli_bin: str | os.PathLike[str] | None = None,
    should_cancel: Callable[[], bool] | None = None,
    *,
    _resolver: Callable[[str | os.PathLike[str] | None], str] | None = None,
) -> OpenAICliResult:
    """One keyless ``codex exec`` call with an approved model; every guarantee in the module doc is checked."""
    if not str(prompt or "").strip():
        raise OpenAICliTransportError("empty prompt")
    slug = approved_openai_cli_judge_model(model)
    label = approved_openai_cli_judge_model_label(slug)
    norm_effort = str(effort or DEFAULT_OPENAI_CLI_EFFORT).strip().lower()
    if norm_effort not in OPENAI_CLI_EFFORTS:
        raise OpenAICliTransportError(f"unsupported reasoning effort {effort!r}; use one of {sorted(OPENAI_CLI_EFFORTS)}")
    if json_schema is not None:
        problems = strict_schema_problems(json_schema)
        if problems:
            raise OpenAICliSchemaError(f"output schema is not strict-mode compatible: {problems[:5]}")
    binary = (_resolver or resolve_openai_cli_bin)(openai_cli_bin)
    # The enterprise sign-in gate runs before every call; a refused sign-in never reaches the CLI.
    sign_in = check_openai_cli_sign_in()
    env = openai_cli_child_env()
    total_budget_s = remaining_call_budget(float(timeout_s))
    deadline = time.monotonic() + total_budget_s
    can_retry = norm_effort not in _NO_STALL_LIMIT_EFFORTS and total_budget_s >= 2 * OPENAI_CLI_STALL_LIMIT_S

    def _try_once(stall_limit_s: float | None) -> OpenAICliResult:
        return _run_attempt(
            prompt,
            binary=binary,
            slug=slug,
            label=label,
            effort=norm_effort,
            json_schema=json_schema,
            env=env,
            deadline=deadline,
            total_budget_s=total_budget_s,
            stall_limit_s=stall_limit_s,
            should_cancel=should_cancel,
        )

    try:
        result = _try_once(OPENAI_CLI_STALL_LIMIT_S if can_retry else None)
    except OpenAICliStalledError as exc:
        _log.warning("%s; trying once more", exc)
        result = replace(_try_once(None), attempts=2)
    return replace(result, sign_in=dict(sign_in))


def _run_attempt(
    prompt: str,
    *,
    binary: str,
    slug: str,
    label: str,
    effort: str,
    json_schema: dict[str, Any] | None,
    env: dict[str, str],
    deadline: float,
    total_budget_s: float,
    stall_limit_s: float | None,
    should_cancel: Callable[[], bool] | None,
) -> OpenAICliResult:
    """One ``codex exec`` process in its own clean directories, run and checked.

    ``stall_limit_s`` caps the run (not the wait for a slot). Reaching it with budget left raises
    :class:`OpenAICliStalledError`, the only failure the caller repeats: no answer was received.
    """
    started = time.monotonic()
    with tempfile.TemporaryDirectory(prefix="openai_cli_io_") as io_dir, tempfile.TemporaryDirectory(
        prefix="openai_cli_cwd_"
    ) as workdir:
        io = Path(io_dir)
        instructions = io / "instructions.md"
        instructions.write_text(JUDGE_BASE_INSTRUCTIONS + "\n", encoding="utf-8")
        schema_file: Path | None = None
        if json_schema is not None:
            schema_file = io / "output_schema.json"
            schema_file.write_text(json.dumps(json_schema), encoding="utf-8")
        out_file = io / "last_message.txt"
        argv = build_openai_cli_argv(
            binary,
            model=slug,
            effort=effort,
            workdir=workdir,
            output_file=str(out_file),
            instructions_file=str(instructions),
            schema_file=str(schema_file) if schema_file is not None else None,
        )
        slot_budget_s = deadline - time.monotonic()
        if slot_budget_s <= 0:
            raise OpenAICliTimeoutError(f"no time left for the OpenAI CLI call (budget {total_budget_s:.0f}s)")
        try:
            with _acquire_cli_slot(slot_budget_s) as queue_wait_s:
                if should_cancel is not None and should_cancel():
                    raise OpenAICliCancelledError("OpenAI CLI cancelled by caller before dispatch")
                run_timeout = max(1.0, math.ceil(deadline - time.monotonic()))
                stall_applies = stall_limit_s is not None and run_timeout > stall_limit_s
                if stall_applies:
                    run_timeout = float(stall_limit_s)
                try:
                    proc = _run_process(
                        argv, prompt=prompt, cwd=workdir, env=env, timeout_s=run_timeout, should_cancel=should_cancel
                    )
                except OpenAICliTimeoutError as exc:
                    if stall_applies:
                        raise OpenAICliStalledError(f"no answer from the OpenAI CLI within {run_timeout:.0f}s") from exc
                    raise
        except OSError as exc:
            raise OpenAICliTransportError(f"OpenAI CLI failed to start: {exc}") from exc
        stray = _stray_files(workdir)
        last_message = out_file.read_text(encoding="utf-8") if out_file.is_file() else None
    return _verify_run(
        proc,
        slug=slug,
        label=label,
        effort=effort,
        json_schema=json_schema,
        stray=stray,
        last_message=last_message,
        queue_wait_s=queue_wait_s,
        duration_s=round(time.monotonic() - started, 3),
    )


def _verify_run(
    proc: subprocess.CompletedProcess[str],
    *,
    slug: str,
    label: str,
    effort: str,
    json_schema: dict[str, Any] | None,
    stray: list[str],
    last_message: str | None,
    queue_wait_s: float,
    duration_s: float,
) -> OpenAICliResult:
    """Apply every post-call check; raise the most specific typed error for the first one that fails."""
    try:
        parsed = parse_openai_cli_events(proc.stdout)
    except OpenAICliTransportError as exc:
        if proc.returncode == 0:
            raise
        detail = (proc.stderr or "").strip()[-600:] or str(exc)
        error_type = classify_openai_cli_failure(detail)
        raise error_type(f"{error_type.code}: OpenAI CLI exit={proc.returncode}: {detail}") from exc
    if proc.returncode != 0 or parsed["errors"] or parsed["turn_failed"] or parsed["usage"] is None:
        detail = " | ".join(parsed["errors"]) or (proc.stderr or "").strip()[-600:] or "no turn.completed event"
        error_type = classify_openai_cli_failure(f"{detail} {proc.stderr or ''}")
        raise error_type(f"{error_type.code}: OpenAI CLI exit={proc.returncode}: {detail[:600]}")
    if parsed["tool_items"]:
        raise OpenAICliToolUseError(f"tool items in the OpenAI CLI stream despite every tool being off: {parsed['tool_items']}")
    if stray:
        raise OpenAICliStrayFileError(f"files appeared in the isolated working directory: {stray[:20]}")
    unknown_model = [w for w in parsed["warnings"] if _UNKNOWN_MODEL_WARNING_RE.search(w)]
    if unknown_model:
        raise OpenAICliModelUnavailableError(f"the OpenAI CLI does not know model {slug!r}: {unknown_model[0][:300]}")
    if not parsed["thread_id"]:
        raise OpenAICliTransportError("no thread id in the OpenAI CLI stream (missing receipt)")
    usage = dict(parsed["usage"] or {})
    output_tokens = usage.get("output_tokens")
    if not isinstance(output_tokens, int) or isinstance(output_tokens, bool) or output_tokens <= 0:
        raise OpenAICliTransportError("no real output token usage in the OpenAI CLI stream (missing receipt)")
    input_tokens = usage.get("input_tokens") if isinstance(usage.get("input_tokens"), int) else 0
    usage["total_tokens"] = int(input_tokens) + int(output_tokens)
    reasoning = usage.get("reasoning_output_tokens")
    if isinstance(reasoning, int) and not isinstance(reasoning, bool) and "thinking_tokens" not in usage:
        usage["thinking_tokens"] = reasoning
    response = last_message if last_message is not None else (parsed["messages"][-1] if parsed["messages"] else "")
    if not response.strip():
        raise OpenAICliOutputInvalidError("OpenAI CLI returned no final message")
    structured: Any = None
    if json_schema is not None:
        try:
            structured = json.loads(response)
        except ValueError as exc:
            raise OpenAICliOutputInvalidError(f"final message is not JSON: {response[:200]!r}") from exc
        problem = _validate_against_schema(structured, json_schema)
        if problem:
            raise OpenAICliOutputInvalidError(f"final message does not match the output schema: {problem}")
    return OpenAICliResult(
        model_requested=slug,
        judge_model_label=label,
        effort=effort,
        status="SUCCESS",
        response=response,
        structured_output=structured,
        usage=usage,
        thread_id=parsed["thread_id"],
        duration_seconds=duration_s,
        queue_wait_seconds=queue_wait_s,
        warnings=tuple(parsed["warnings"]),
    )


# ---------------------------------------------------------------------------------------------------
# Lenient schemas (the shape every judge and selector already uses)
# ---------------------------------------------------------------------------------------------------
#: Validation-only keywords dropped from the strict copy sent to the OpenAI CLI. They stay enforced: the answer is
#: validated against the caller's original schema after the call (``run_openai_cli_structured``).
STRICT_MODE_DROPPED_KEYWORDS: frozenset[str] = frozenset(
    {
        "$schema",
        "$id",
        "default",
        "examples",
        "format",
        "pattern",
        "minLength",
        "maxLength",
        "minProperties",
        "maxProperties",
        "uniqueItems",
        "contains",
        "minContains",
        "maxContains",
        "not",
        "if",
        "then",
        "else",
        "dependentRequired",
        "dependentSchemas",
        "propertyNames",
        "unevaluatedProperties",
        "unevaluatedItems",
    }
)


def _is_object_node(node: dict[str, Any]) -> bool:
    kind = node.get("type")
    return kind == "object" or (isinstance(kind, list) and "object" in kind) or isinstance(node.get("properties"), dict)


def _nullable(node: dict[str, Any]) -> dict[str, Any]:
    kind = node.get("type")
    out = dict(node)
    if isinstance(kind, str):
        out["type"] = [kind, "null"] if kind != "null" else "null"
    elif isinstance(kind, list):
        out["type"] = list(kind) if "null" in kind else [*kind, "null"]
    else:
        return {"anyOf": [node, {"type": "null"}]}
    if isinstance(out.get("enum"), list) and None not in out["enum"]:
        out["enum"] = [*out["enum"], None]
    return out


def to_strict_schema(schema: Any) -> dict[str, Any]:
    """Strict-mode copy of a JSON schema for ``codex exec --output-schema``.

    Every object is closed (``additionalProperties: false``) and lists every property in ``required``; a
    property the caller left optional becomes nullable, and :func:`run_openai_cli_structured` removes the nulls
    again before validating the answer against the original schema. Validation-only keywords
    (``STRICT_MODE_DROPPED_KEYWORDS``) are dropped here and enforced by that final validation. An object
    whose ``additionalProperties`` is itself a schema (a free-form map) cannot be expressed in strict mode
    and raises :class:`OpenAICliSchemaError`.
    """
    if not isinstance(schema, dict):
        raise OpenAICliSchemaError("output schema must be a JSON object")

    def _walk(node: Any, path: str) -> Any:
        if isinstance(node, list):
            return [_walk(item, f"{path}[{idx}]") for idx, item in enumerate(node)]
        if not isinstance(node, dict):
            return node
        out: dict[str, Any] = {}
        for key, value in node.items():
            if key in STRICT_MODE_DROPPED_KEYWORDS:
                continue
            if key == "properties" and isinstance(value, dict):
                out[key] = {name: _walk(sub, f"{path}.properties.{name}") for name, sub in value.items()}
            elif key in ("items", "anyOf", "oneOf", "allOf", "prefixItems"):
                out[key] = _walk(value, f"{path}.{key}")
            elif key in ("$defs", "definitions") and isinstance(value, dict):
                out[key] = {name: _walk(sub, f"{path}.{key}.{name}") for name, sub in value.items()}
            else:
                out[key] = value
        if _is_object_node(node):
            extra = node.get("additionalProperties")
            listed = isinstance(node.get("properties"), dict) and bool(node.get("properties"))
            if (isinstance(extra, dict) and extra) or (not listed and extra is not False):
                raise OpenAICliSchemaError(f"{path}: a free-form object (no listed properties) has no strict-mode form")
            props = out.get("properties") if isinstance(out.get("properties"), dict) else {}
            required = set(node.get("required") or [])
            out["properties"] = {
                name: (sub if name in required else _nullable(sub)) for name, sub in props.items()
            }
            out["required"] = list(props)
            out["additionalProperties"] = False
        return out

    strict = _walk(schema, "$")
    if strict.get("type") != "object":
        raise OpenAICliSchemaError("$: the root schema must have type 'object'")
    return strict


def _drop_optional_nulls(value: Any, schema: Any) -> Any:
    """Remove the nulls :func:`to_strict_schema` forced onto optional properties (inverse of that step)."""
    if isinstance(value, list) and isinstance(schema, dict) and isinstance(schema.get("items"), dict):
        return [_drop_optional_nulls(item, schema["items"]) for item in value]
    if not isinstance(value, dict) or not isinstance(schema, dict):
        return value
    props = schema.get("properties") if isinstance(schema.get("properties"), dict) else {}
    required = set(schema.get("required") or [])
    out: dict[str, Any] = {}
    for key, item in value.items():
        if key in props and key not in required and item is None:
            continue
        out[key] = _drop_optional_nulls(item, props.get(key)) if key in props else item
    return out


def run_openai_cli_structured(
    prompt: str,
    *,
    model: str,
    json_schema: dict[str, Any],
    effort: str | None = None,
    timeout_s: int = DEFAULT_OPENAI_CLI_TIMEOUT_S,
    openai_cli_bin: str | os.PathLike[str] | None = None,
    should_cancel: Callable[[], bool] | None = None,
    _resolver: Callable[[str | os.PathLike[str] | None], str] | None = None,
) -> OpenAICliResult:
    """:func:`run_openai_cli` for a caller's ordinary (lenient) JSON schema.

    Sends :func:`to_strict_schema` of ``json_schema``, then removes the nulls it forced onto optional
    properties and validates the answer against ``json_schema`` itself, so every keyword the strict copy
    dropped is still enforced. A model that is cooling down after a quota error is not skipped here; callers
    order their candidates with :func:`is_openai_cli_model_quota_cooled_down`.
    """
    strict = to_strict_schema(json_schema)
    result = run_openai_cli(
        prompt,
        model,
        json_schema=strict,
        effort=effort,
        timeout_s=timeout_s,
        openai_cli_bin=openai_cli_bin,
        should_cancel=should_cancel,
        _resolver=_resolver,
    )
    structured = _drop_optional_nulls(result.structured_output, json_schema)
    problem = _validate_against_schema(structured, json_schema)
    if problem:
        raise OpenAICliOutputInvalidError(f"final message does not match the caller's schema: {problem}")
    return replace(result, structured_output=structured, response=json.dumps(structured, ensure_ascii=False))


# ---------------------------------------------------------------------------------------------------
# Quota cooldown (shared by every caller that fails over between approved models)
# ---------------------------------------------------------------------------------------------------
DEFAULT_OPENAI_CLI_QUOTA_COOLDOWN_S = 300.0
_QUOTA_COOLDOWN_LOCK = threading.Lock()
_QUOTA_COOLDOWN_UNTIL: dict[str, float] = {}


def mark_openai_cli_model_quota_exhausted(model: str, detail: str = "", *, ttl_s: float | None = None) -> float:
    """Record that ``model`` hit a quota error; callers try other approved models first until it expires."""
    _ = detail
    until = time.monotonic() + float(DEFAULT_OPENAI_CLI_QUOTA_COOLDOWN_S if ttl_s is None else ttl_s)
    with _QUOTA_COOLDOWN_LOCK:
        _QUOTA_COOLDOWN_UNTIL[str(model or "").strip().lower()] = until
    return until


def is_openai_cli_model_quota_cooled_down(model: str) -> bool:
    """True while ``model`` is inside the cooldown set by :func:`mark_openai_cli_model_quota_exhausted`."""
    key = str(model or "").strip().lower()
    with _QUOTA_COOLDOWN_LOCK:
        until = _QUOTA_COOLDOWN_UNTIL.get(key)
        if until is None:
            return False
        if until <= time.monotonic():
            _QUOTA_COOLDOWN_UNTIL.pop(key, None)
            return False
        return True


def clear_openai_cli_quota_cooldowns() -> None:
    with _QUOTA_COOLDOWN_LOCK:
        _QUOTA_COOLDOWN_UNTIL.clear()


__all__ = [
    "ALLOWED_ITEM_TYPES",
    "CANCEL_POLL_INTERVAL_S",
    "CHATGPT_APP_OPENAI_CLI_BIN",
    "OPENAI_CLI_CHILD_ENV_ALLOWLIST",
    "OPENAI_CLI_ENV_VAR",
    "OPENAI_CLI_EFFORTS",
    "OPENAI_CLI_MAX_CONCURRENCY_ENV_VAR",
    "OPENAI_CLI_TRIMMED_INPUT_TOKEN_CEILING",
    "CONFIG_OVERRIDES",
    "OpenAICliBackendUnreachableError",
    "OpenAICliCancelledError",
    "OpenAICliUnavailable",
    "OpenAICliModelUnavailableError",
    "OpenAICliOutputInvalidError",
    "OpenAICliQuotaExhaustedError",
    "OpenAICliResult",
    "OpenAICliSignInRefused",
    "OpenAICliSchemaError",
    "OpenAICliStrayFileError",
    "OpenAICliStalledError",
    "OpenAICliTimeoutError",
    "OpenAICliToolUseError",
    "OpenAICliTransportError",
    "DEFAULT_OPENAI_CLI_EFFORT",
    "DEFAULT_OPENAI_CLI_QUOTA_COOLDOWN_S",
    "DEFAULT_OPENAI_CLI_MAX_CONCURRENCY",
    "DEFAULT_OPENAI_CLI_TIMEOUT_S",
    "DISABLED_FEATURES",
    "HARDENING_ARGS",
    "JUDGE_BASE_INSTRUCTIONS",
    "MIN_OPENAI_CLI_VERSION",
    "STRICT_MODE_DROPPED_KEYWORDS",
    "TRANSPORT_ID",
    "build_openai_cli_argv",
    "classify_openai_cli_failure",
    "clear_openai_cli_quota_cooldowns",
    "installed_openai_cli_realpaths",
    "openai_cli_child_env",
    "openai_cli_ready",
    "check_openai_cli_sign_in",
    "openai_cli_identity",
    "default_openai_cli_bin_candidates",
    "is_openai_cli_model_quota_cooled_down",
    "is_openai_cli_quota_error",
    "mark_openai_cli_model_quota_exhausted",
    "parse_openai_cli_version",
    "parse_openai_cli_events",
    "resolve_openai_cli_bin",
    "resolve_openai_cli_executable",
    "resolve_openai_cli_max_concurrency",
    "run_openai_cli",
    "run_openai_cli_structured",
    "strict_schema_problems",
    "to_strict_schema",
]
