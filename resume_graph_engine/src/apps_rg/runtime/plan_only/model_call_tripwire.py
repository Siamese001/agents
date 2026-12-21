"""The plan-only model-call tripwire: every child process, connection and model import, recorded.

While armed, the tripwire sees every child process (``subprocess.Popen``, ``os.system``, the
``_posixsubprocess`` helpers multiprocessing uses), every socket connection and host lookup, and every
import of a model SDK or local model library. Each attempt is recorded with the phase it happened in
(``research`` inside :func:`research_phase`, which wraps the research stage's dispatch; ``apps_rg``
otherwise) and the app frames that made it. Kinds:

* ``model_call``: a model command line asked for a completion (``claude``/``codex``/... with a prompt
  flag; ``MODEL_CLI_NAMES`` also catches retired model CLIs so they can never run unseen), a lookup of a
  model provider's API host, or a loopback connection to a local model server port;
* ``model_cli_probe``: a model command line run without a prompt (``codex --version``, ``claude --version``);
* ``network``: a connection to a host other than this machine (web search, page fetches, telemetry);
* ``subprocess`` / ``local_connection``: any other child process, or a loopback/unix-socket connection;
* ``model_library_import``: a model SDK or local model library imported (an import is not a call;
  local embedding inference runs in-process through these libraries, so the import is its trace).

Policy. ``block_outside_research`` (the plan-only default): in the research stage everything goes
through and is recorded (brief generation runs on the Claude CLI and the research stage's own judges on the OpenAI CLI there); in
every other stage a ``model_call`` or a non-loopback ``network`` attempt raises
:class:`ModelCallBlocked` before it starts. ``block_all``: a ``model_call`` is blocked in every stage,
research included. A blocked attempt stays in the ledger even when the caller catches the error.
"""

from __future__ import annotations

import importlib.abc
import ipaddress
import os
import socket
import subprocess
import sys
import threading
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterator, Mapping

POLICY_BLOCK_OUTSIDE_RESEARCH = "block_outside_research"
POLICY_BLOCK_ALL = "block_all"
PHASE_RESEARCH = "research"
PHASE_APPS_RG = "apps_rg"

KIND_MODEL_CALL = "model_call"
KIND_MODEL_CLI_PROBE = "model_cli_probe"
KIND_NETWORK = "network"
KIND_SUBPROCESS = "subprocess"
KIND_LOCAL_CONNECTION = "local_connection"
KIND_MODEL_LIBRARY_IMPORT = "model_library_import"

TRIPWIRE_LEDGER_SCHEMA = "apps_rg.plan_only_model_call_ledger.v1"

# Command lines that answer prompts with a model. Matched on the executable's base name.
MODEL_CLI_NAMES: frozenset[str] = frozenset(
    {"agy", "claude", "gemini", "codex", "ollama", "llm", "openai", "aichat", "aider", "lms"}  # ssot: exempt(HARDCODED_MODEL_LITERAL)
)
PROMPT_FLAGS: frozenset[str] = frozenset({"-p", "--print", "--prompt", "run", "chat", "generate", "exec"})
# Hosted model APIs (matched as the host or a parent domain of it).
MODEL_PROVIDER_HOSTS: tuple[str, ...] = (
    "api.anthropic.com",
    "api.openai.com",
    "generativelanguage.googleapis.com",
    "aiplatform.googleapis.com",
    "openrouter.ai",
    "api.together.xyz",
    "api.groq.com",
    "api.mistral.ai",  # ssot: exempt(HARDCODED_MODEL_LITERAL)
    "api.cohere.ai",
    "api.cohere.com",
    "api.deepseek.com",
    "api-inference.huggingface.co",
    "router.huggingface.co",
)
MODEL_PROVIDER_HOST_MARKERS: tuple[str, ...] = ("bedrock-runtime.", "openai.azure.com")
# Local model servers: Ollama, LM Studio, vLLM / text-generation-inference defaults.
LOCAL_MODEL_SERVER_PORTS: frozenset[int] = frozenset({11434, 1234, 8000})
MODEL_LIBRARY_PREFIXES: tuple[str, ...] = (
    "anthropic",
    "openai",
    "litellm",
    "google.genai",
    "google.generativeai",
    "torch",
    "transformers",
    "sentence_transformers",
    "FlagEmbedding",
    "vllm",
    "llama_cpp",  # ssot: exempt(HARDCODED_MODEL_LITERAL)
)
_APP_FRAME_PREFIXES = ("apps_rg", "apps_research", "infrastructure", "agents", "resume_engine", "apps_eval")
_MAX_ARG_CHARS = 120


class ModelCallBlocked(RuntimeError):
    """A model call (or, outside the research stage, a network call) the tripwire did not allow."""


@dataclass
class ModelCallAttempt:
    kind: str
    phase: str
    target: str
    blocked: bool
    stack: list[str] = field(default_factory=list)

    def as_dict(self) -> dict[str, Any]:
        return {
            "kind": self.kind,
            "phase": self.phase,
            "target": self.target,
            "blocked": self.blocked,
            "stack": list(self.stack),
        }


_ACTIVE: "ModelCallTripwire | None" = None
_ACTIVE_LOCK = threading.Lock()


def active_tripwire() -> "ModelCallTripwire | None":
    return _ACTIVE


@contextmanager
def research_phase() -> Iterator[None]:
    """Mark the research stage for an armed tripwire; a no-op when none is armed."""
    tripwire = _ACTIVE
    if tripwire is None:
        yield
        return
    with tripwire.phase(PHASE_RESEARCH):
        yield


def _app_stack(limit: int = 8) -> list[str]:
    frames: list[str] = []
    frame = sys._getframe(2)
    while frame is not None and len(frames) < limit:
        module = str(frame.f_globals.get("__name__") or "")
        if module.startswith(_APP_FRAME_PREFIXES) and not module.startswith(__name__):
            frames.append(f"{module}:{frame.f_lineno}:{frame.f_code.co_name}")
        frame = frame.f_back
    return frames


def _short(value: object) -> str:
    text = str(value)
    return text if len(text) <= _MAX_ARG_CHARS else text[:_MAX_ARG_CHARS] + f"...(+{len(text) - _MAX_ARG_CHARS} chars)"


def describe_argv(argv: object) -> str:
    """The command with any prompt text dropped and long arguments cut (prompts never enter the ledger)."""
    if isinstance(argv, (str, bytes)):
        items = [argv.decode("utf-8", "replace") if isinstance(argv, bytes) else argv]
    else:
        try:
            items = [os.fsdecode(item) if isinstance(item, (bytes, os.PathLike)) else str(item) for item in argv]  # type: ignore[union-attr]
        except TypeError:
            items = [str(argv)]
    out: list[str] = []
    skip_next = False
    for index, item in enumerate(items):
        if skip_next:
            out.append("<prompt omitted>")
            skip_next = False
            continue
        if index > 0 and item in {"-p", "--print", "--prompt"}:
            out.append(item)
            nxt = items[index + 1] if index + 1 < len(items) else ""
            skip_next = bool(nxt) and not nxt.startswith("-")
            continue
        out.append(_short(item))
    return " ".join(out)


def classify_command(argv: object) -> str:
    """``model_call``, ``model_cli_probe`` or ``subprocess`` for one child-process command."""
    if isinstance(argv, (str, bytes)):
        text = argv.decode("utf-8", "replace") if isinstance(argv, bytes) else argv
        items = text.split()
    else:
        try:
            items = [os.fsdecode(item) if isinstance(item, (bytes, os.PathLike)) else str(item) for item in argv]  # type: ignore[union-attr]
        except TypeError:
            return KIND_SUBPROCESS
    if not items:
        return KIND_SUBPROCESS
    names = {Path(items[0]).name.lower()}
    try:
        names.add(Path(os.path.realpath(items[0])).name.lower())
    except (OSError, ValueError):
        pass
    if not names & MODEL_CLI_NAMES:
        return KIND_SUBPROCESS
    return KIND_MODEL_CALL if any(item in PROMPT_FLAGS for item in items[1:]) else KIND_MODEL_CLI_PROBE


def classify_host(host: object) -> str:
    """``model_call`` for a hosted model API, ``local_connection`` for this machine, else ``network``."""
    name = str(host or "").strip().lower().rstrip(".")
    if not name or name in {"localhost", "localhost.localdomain"}:
        return KIND_LOCAL_CONNECTION
    try:
        if ipaddress.ip_address(name.split("%", 1)[0]).is_loopback:
            return KIND_LOCAL_CONNECTION
    except ValueError:
        pass
    if any(name == known or name.endswith("." + known) for known in MODEL_PROVIDER_HOSTS):
        return KIND_MODEL_CALL
    if any(marker in name for marker in MODEL_PROVIDER_HOST_MARKERS):
        return KIND_MODEL_CALL
    return KIND_NETWORK


def classify_address(address: object) -> str:
    """Kind of a ``socket.connect`` address: unix sockets and loopback are local, model ports are calls."""
    if not isinstance(address, tuple) or not address:
        return KIND_LOCAL_CONNECTION  # AF_UNIX path (or an unparsed address on this machine)
    host = address[0]
    port = address[1] if len(address) > 1 else None
    kind = classify_host(host)
    if kind == KIND_LOCAL_CONNECTION and isinstance(port, int) and port in LOCAL_MODEL_SERVER_PORTS:
        return KIND_MODEL_CALL
    return kind


class _ModelImportFinder(importlib.abc.MetaPathFinder):
    """Sees every first import (``import`` statements and ``importlib`` alike); never loads anything."""

    def __init__(self, tripwire: "ModelCallTripwire") -> None:
        self._tripwire = tripwire

    def find_spec(self, fullname: str, path: Any = None, target: Any = None) -> None:
        del path, target
        self._tripwire._record_import(fullname)
        return None


class ModelCallTripwire:
    """Records every child process, connection and model import; blocks by policy (see module doc)."""

    def __init__(self, *, policy: str = POLICY_BLOCK_OUTSIDE_RESEARCH) -> None:
        if policy not in {POLICY_BLOCK_OUTSIDE_RESEARCH, POLICY_BLOCK_ALL}:
            raise ValueError(f"unknown tripwire policy: {policy!r}")
        self.policy = policy
        self.attempts: list[ModelCallAttempt] = []
        self.preloaded_model_libraries: list[str] = []
        self._phase_depth = 0
        self._lock = threading.Lock()
        self._saved: dict[str, Any] = {}
        self._seen_imports: set[str] = set()
        self._finder = _ModelImportFinder(self)

    # ------------------------------------------------------------------ phase + policy
    @property
    def current_phase(self) -> str:
        return PHASE_RESEARCH if self._phase_depth > 0 else PHASE_APPS_RG

    @contextmanager
    def phase(self, name: str) -> Iterator[None]:
        if name != PHASE_RESEARCH:
            raise ValueError(f"unknown tripwire phase: {name!r}")
        with self._lock:
            self._phase_depth += 1
        try:
            yield
        finally:
            with self._lock:
                self._phase_depth -= 1

    def _blocks(self, kind: str, phase: str) -> bool:
        if kind == KIND_MODEL_CALL:
            return self.policy == POLICY_BLOCK_ALL or phase != PHASE_RESEARCH
        if kind == KIND_NETWORK:
            return phase != PHASE_RESEARCH
        return False

    def observe(self, kind: str, target: str) -> None:
        """Record one attempt; raise :class:`ModelCallBlocked` when the policy forbids it."""
        phase = self.current_phase
        blocked = self._blocks(kind, phase)
        attempt = ModelCallAttempt(kind=kind, phase=phase, target=target, blocked=blocked, stack=_app_stack())
        with self._lock:
            self.attempts.append(attempt)
        if blocked:
            raise ModelCallBlocked(f"plan-only tripwire blocked a {kind} in the {phase} stage: {target}")

    # ------------------------------------------------------------------ ledger
    def ledger(self) -> dict[str, Any]:
        with self._lock:
            rows = [attempt.as_dict() for attempt in self.attempts]
        counts: dict[str, dict[str, int]] = {}
        for row in rows:
            phase_counts = counts.setdefault(row["phase"], {})
            phase_counts[row["kind"]] = phase_counts.get(row["kind"], 0) + 1
        model_calls = [row for row in rows if row["kind"] == KIND_MODEL_CALL]
        return {
            "schema_version": TRIPWIRE_LEDGER_SCHEMA,
            "policy": self.policy,
            "counts_by_phase": counts,
            "model_calls_total": len(model_calls),
            "model_calls_by_phase": {
                phase: sum(1 for row in model_calls if row["phase"] == phase)
                for phase in (PHASE_RESEARCH, PHASE_APPS_RG)
            },
            "blocked_total": sum(1 for row in rows if row["blocked"]),
            "preloaded_model_libraries": list(self.preloaded_model_libraries),
            "attempts": rows,
        }

    # ------------------------------------------------------------------ hooks
    def _record_import(self, name: str) -> None:
        root = name.split(".", 1)[0]
        for prefix in MODEL_LIBRARY_PREFIXES:
            if name == prefix or name.startswith(prefix + ".") or root == prefix:
                if prefix in self._seen_imports or prefix in self.preloaded_model_libraries:
                    return
                self._seen_imports.add(prefix)
                self.observe(KIND_MODEL_LIBRARY_IMPORT, prefix)
                return

    def _install(self) -> None:
        import _posixsubprocess

        tripwire = self
        original_execute_child = subprocess.Popen._execute_child  # type: ignore[attr-defined]
        original_fork_exec = _posixsubprocess.fork_exec
        original_system = os.system
        original_connect = socket.socket.connect
        original_connect_ex = socket.socket.connect_ex
        original_getaddrinfo = socket.getaddrinfo
        self._saved = {
            "execute_child": original_execute_child,
            "fork_exec": original_fork_exec,
            "system": original_system,
            "connect": original_connect,
            "connect_ex": original_connect_ex,
            "getaddrinfo": original_getaddrinfo,
        }

        def execute_child(popen_self: Any, args: Any, *rest: Any, **kwargs: Any) -> Any:
            tripwire.observe(classify_command(args), describe_argv(args))
            return original_execute_child(popen_self, args, *rest, **kwargs)

        def fork_exec(args: Any, *rest: Any, **kwargs: Any) -> Any:
            tripwire.observe(classify_command(args), describe_argv(args))
            return original_fork_exec(args, *rest, **kwargs)

        def system(command: Any) -> int:
            tripwire.observe(classify_command(command), describe_argv(command))
            return original_system(command)

        def connect(sock: socket.socket, address: Any) -> Any:
            tripwire.observe(classify_address(address), _short(address))
            return original_connect(sock, address)

        def connect_ex(sock: socket.socket, address: Any) -> int:
            tripwire.observe(classify_address(address), _short(address))
            return original_connect_ex(sock, address)

        def getaddrinfo(host: Any, *args: Any, **kwargs: Any) -> Any:
            kind = classify_host(host)
            if kind != KIND_LOCAL_CONNECTION:
                tripwire.observe(kind, f"dns:{host}")
            return original_getaddrinfo(host, *args, **kwargs)

        subprocess.Popen._execute_child = execute_child  # type: ignore[attr-defined,method-assign]
        _posixsubprocess.fork_exec = fork_exec
        os.system = system  # type: ignore[assignment]
        socket.socket.connect = connect  # type: ignore[method-assign]
        socket.socket.connect_ex = connect_ex  # type: ignore[method-assign]
        socket.getaddrinfo = getaddrinfo
        sys.meta_path.insert(0, self._finder)

    def _uninstall(self) -> None:
        import _posixsubprocess

        saved = self._saved
        subprocess.Popen._execute_child = saved["execute_child"]  # type: ignore[attr-defined,method-assign]
        _posixsubprocess.fork_exec = saved["fork_exec"]
        os.system = saved["system"]  # type: ignore[assignment]
        socket.socket.connect = saved["connect"]  # type: ignore[method-assign]
        socket.socket.connect_ex = saved["connect_ex"]  # type: ignore[method-assign]
        socket.getaddrinfo = saved["getaddrinfo"]
        if self._finder in sys.meta_path:
            sys.meta_path.remove(self._finder)

    def __enter__(self) -> "ModelCallTripwire":
        global _ACTIVE
        with _ACTIVE_LOCK:
            if _ACTIVE is not None:
                raise RuntimeError("a plan-only model-call tripwire is already armed")
            self.preloaded_model_libraries = sorted(
                {
                    prefix
                    for prefix in MODEL_LIBRARY_PREFIXES
                    if prefix in sys.modules
                }
            )
            self._install()
            _ACTIVE = self
        return self

    def __exit__(self, *_exc: object) -> None:
        global _ACTIVE
        with _ACTIVE_LOCK:
            self._uninstall()
            _ACTIVE = None


def model_calls(ledger: Mapping[str, Any], *, phase: str | None = None) -> list[dict[str, Any]]:
    """The ledger's model calls, optionally of one phase."""
    return [
        dict(row)
        for row in ledger.get("attempts") or []
        if row.get("kind") == KIND_MODEL_CALL and (phase is None or row.get("phase") == phase)
    ]


__all__ = [
    "KIND_LOCAL_CONNECTION",
    "KIND_MODEL_CALL",
    "KIND_MODEL_CLI_PROBE",
    "KIND_MODEL_LIBRARY_IMPORT",
    "KIND_NETWORK",
    "KIND_SUBPROCESS",
    "ModelCallBlocked",
    "ModelCallTripwire",
    "PHASE_APPS_RG",
    "PHASE_RESEARCH",
    "POLICY_BLOCK_ALL",
    "POLICY_BLOCK_OUTSIDE_RESEARCH",
    "active_tripwire",
    "classify_address",
    "classify_command",
    "classify_host",
    "describe_argv",
    "model_calls",
    "research_phase",
]
