"""Auto-synced standalone bounded subprocess runner, deadline propagation and host-wide heavy-gate lease fallback."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from contextlib import suppress
from dataclasses import dataclass
from datetime import datetime, timezone
import faulthandler
import json
import math
import os
from pathlib import Path
import signal
import subprocess
import sys
import tempfile
import time
from typing import Any
import uuid

CORE_GOVERNANCE_LINTERS_SHA256 = "f0934957715494d92b6d1d3c34f62e9948c1ab9af9c7a5a2d39e786a568be5b0"

try:
    from atomic_concurrency import atomic_write_json, exclusive_sentinel_lock
except ImportError:  # standalone bundle inside a consumer repo
    try:
        from _standalone_atomic_concurrency import atomic_write_json, exclusive_sentinel_lock  # type: ignore[no-redef]
    except ImportError:
        from tools._standalone_atomic_concurrency import atomic_write_json, exclusive_sentinel_lock  # type: ignore[no-redef]

DEADLINE_ENV = "AG_DEADLINE_EPOCH"
LEASE_ID_ENV = "AG_HOST_GATE_LEASE_ID"
HOLDER_PID_ENV = "AG_HOST_GATE_HOLDER_PID"
HOST_GATE_DIR_ENV = "AG_HOST_GATE_DIR"
TIMEOUT_RC = 124
DEFAULT_HOST_GATE_WAIT_SECONDS = 3600.0
_TRIAGE_GRACE_S, _TERM_GRACE_S, _KILL_GRACE_S = 1.5, 3.0, 2.0
_POLL_S = 0.05

@dataclass(frozen=True)
class BoundedResult:
    """Outcome of `run_bounded`: rc 124 with `timed_out=True` on expiry; tails hold the last bytes of each stream."""

    rc: int
    timed_out: bool
    duration_s: float
    stdout_tail: str
    stderr_tail: str
    label: str

    @property
    def ok(self) -> bool:
        return self.rc == 0 and not self.timed_out

def _parse_deadline(raw: str | None) -> float | None:
    try:
        val = float(str(raw or "").strip())
    except ValueError:
        return None
    return val if math.isfinite(val) and val > 0 else None

def remaining_budget(default_s: float, *, margin_s: float = 0.0) -> float:
    """Seconds left for this process: min(default_s, AG_DEADLINE_EPOCH - now - margin_s), floored at 0.

    Without a valid inherited deadline this returns `default_s` unchanged.
    """
    deadline = _parse_deadline(os.environ.get(DEADLINE_ENV))
    if deadline is None:
        return float(default_s)
    return max(0.0, min(float(default_s), deadline - time.time() - float(margin_s)))

def install_stack_dump_handler() -> bool:
    """Make SIGUSR1 dump every thread's Python stack to stderr. Idempotent; False where SIGUSR1 is absent."""
    sig = getattr(signal, "SIGUSR1", None)
    if sig is None:
        return False
    for stream in (sys.stderr, sys.__stderr__):
        try:
            faulthandler.register(sig, file=stream, all_threads=True, chain=False)
            return True
        except (AttributeError, RuntimeError, ValueError, OSError):
            continue
    return False

def _tail(data: bytes | None, n: int) -> str:
    return (data or b"")[-n:].decode("utf-8", errors="replace") if n > 0 else ""

def _signal_group(proc: subprocess.Popen[bytes], sig: int, *, use_group: bool) -> None:
    """Signal the child's process group (falling back to the child alone); a reaped child is never signalled."""
    if use_group:
        with suppress(OSError):
            os.killpg(proc.pid, sig)  # pgid == child pid (start_new_session); a live group keeps that id reserved
            return
    with suppress(OSError):
        proc.send_signal(sig)  # no-op once the child has been reaped

def _escalate_and_drain(proc: subprocess.Popen[bytes], posix: bool, stack_dump: bool = True) -> tuple[bytes, bytes]:
    """SIGUSR1 (child pid) -> SIGTERM (group) -> SIGKILL (group), draining pipes between steps so nothing blocks."""
    steps: list[tuple[int, bool, float]] = []
    if stack_dump and posix and hasattr(signal, "SIGUSR1"):
        steps.append((signal.SIGUSR1, False, _TRIAGE_GRACE_S))
    steps.append((signal.SIGTERM, posix, _TERM_GRACE_S))
    steps.append((getattr(signal, "SIGKILL", signal.SIGTERM), posix, _KILL_GRACE_S))
    partial: tuple[bytes, bytes] = (b"", b"")
    for sig, use_group, grace in steps:
        _signal_group(proc, sig, use_group=use_group)
        try:
            out, err = proc.communicate(timeout=grace)
            return out or b"", err or b""
        except subprocess.TimeoutExpired as exc:
            partial = (exc.stdout or b"", exc.stderr or b"")  # type: ignore[assignment]
    for pipe in (proc.stdout, proc.stderr, proc.stdin):  # a setsid escapee still holds the pipes: stop waiting
        with suppress(OSError, ValueError, AttributeError):
            pipe.close()  # type: ignore[union-attr]
    with suppress(subprocess.TimeoutExpired, OSError):
        proc.wait(timeout=1.0)
    return partial

def run_bounded(
    argv: Sequence[str], *, timeout_s: float, label: str, cwd: Path | str | None = None,
    env: Mapping[str, str] | None = None, tail_bytes: int = 8192, input_text: str | None = None, stack_dump: bool = True,
) -> BoundedResult:
    """Run `argv` in its own process group under a nested deadline; never raises on expiry or spawn failure.

    The effective budget is min(timeout_s, time left on any inherited `AG_DEADLINE_EPOCH`), and the absolute
    deadline is exported to the child as `AG_DEADLINE_EPOCH`. stdin is /dev/null unless `input_text` is given.
    Pass `stack_dump=False` for non-Python children such as git: SIGUSR1 kills them without lockfile cleanup.
    """
    t0 = time.monotonic()
    child_env = dict(os.environ if env is None else env)
    budget = max(0.0, float(timeout_s))
    for raw in (os.environ.get(DEADLINE_ENV), child_env.get(DEADLINE_ENV)):
        inherited = _parse_deadline(raw)
        if inherited is not None:
            budget = max(0.0, min(budget, inherited - time.time()))
    child_env[DEADLINE_ENV] = f"{time.time() + budget:.3f}"
    posix = hasattr(os, "killpg") and os.name == "posix"
    try:
        proc = subprocess.Popen(
            list(argv), cwd=str(cwd) if cwd is not None else None, env=child_env,
            stdin=subprocess.PIPE if input_text is not None else subprocess.DEVNULL,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, start_new_session=posix,
        )
    except (OSError, ValueError) as exc:
        msg = f"[run_bounded] '{label}' failed to start: {type(exc).__name__}: {exc}\n".encode()
        return BoundedResult(127, False, round(time.monotonic() - t0, 3), "", _tail(msg, tail_bytes), label)
    timed_out = False
    try:
        try:
            out, err = proc.communicate(input=input_text.encode("utf-8") if input_text is not None else None, timeout=budget)
        except subprocess.TimeoutExpired:
            timed_out = True
            out, err = _escalate_and_drain(proc, posix, stack_dump)
            err += f"\n[run_bounded] '{label}' timed out after {budget:.1f}s; process group killed.\n".encode()
    except BaseException:  # KeyboardInterrupt / SystemExit: never orphan the group
        _signal_group(proc, getattr(signal, "SIGKILL", signal.SIGTERM), use_group=posix)
        with suppress(subprocess.TimeoutExpired, OSError):
            proc.wait(timeout=1.0)
        raise
    rc = TIMEOUT_RC if timed_out else int(proc.returncode if proc.returncode is not None else TIMEOUT_RC)
    return BoundedResult(rc, timed_out, round(time.monotonic() - t0, 3), _tail(out, tail_bytes), _tail(err, tail_bytes), label)

def is_pid_alive(pid: int) -> bool:
    """True if `pid` exists (EPERM counts as alive). A zombie still reads as alive until its parent reaps it."""
    if pid <= 0:
        return False
    try:
        os.kill(pid, 0)
    except PermissionError:
        return True
    except OSError:
        return False
    return True

def resolve_host_gate_dir(explicit: Path | str | None = None) -> Path:
    """Host-wide lease dir: explicit arg, else `AG_HOST_GATE_DIR`, else `~/.cache/antigravity/host_gate/`."""
    raw = str(explicit) if explicit is not None else os.environ.get(HOST_GATE_DIR_ENV, "").strip()
    base = Path(raw).expanduser() if raw else Path.home() / ".cache" / "antigravity" / "host_gate"
    try:
        base.mkdir(parents=True, exist_ok=True)
    except OSError:
        base = Path(tempfile.gettempdir()) / f"antigravity_host_gate_{getattr(os, 'getuid', lambda: 0)()}"
        base.mkdir(parents=True, exist_ok=True)
    return base.resolve()

def _read_json(path: Path, default: Any) -> Any:
    with suppress(OSError, ValueError):
        return json.loads(path.read_text(encoding="utf-8"))
    return default

class HostGateLease:
    """Host-wide FIFO lease serializing heavy gates across DIE, agents and Long-Goodbye worktrees.

    Children inherit through `AG_HOST_GATE_LEASE_ID` / `AG_HOST_GATE_HOLDER_PID` without queuing. Acquire and
    release on the same thread. Take it at the outermost entry point: `wait_seconds` is queue time, never run time.
    """

    def __init__(self, name: str, *, timeout_sec: float | None = None, lock_dir: Path | str | None = None) -> None:
        self.name = str(name)
        self.timeout_sec = DEFAULT_HOST_GATE_WAIT_SECONDS if timeout_sec is None else max(0.0, float(timeout_sec))
        self.lock_dir = resolve_host_gate_dir(lock_dir)
        self.lock_path = self.lock_dir / "heavy_gate.lock"
        self.meta_path = self.lock_dir / "heavy_gate.json"
        self.meta_mutex = self.lock_dir / "heavy_gate.meta.mutex"
        self.queue_path = self.lock_dir / "heavy_gate_queue.json"
        self.queue_mutex = self.lock_dir / "heavy_gate_queue.mutex"
        self.cwd = os.environ.get("PWD", "?")
        with suppress(OSError):
            self.cwd = os.getcwd()
        self.inherited, self.wait_seconds, self.lease_id = False, 0.0, ""
        self._lock_cm: Any = None
        self._prev_env: dict[str, str | None] = {}

    def _read_meta(self) -> dict[str, Any]:
        with suppress(OSError, TimeoutError), exclusive_sentinel_lock(self.meta_mutex, timeout_sec=5.0):
            meta = _read_json(self.meta_path, {})
            return meta if isinstance(meta, dict) else {}
        return {}

    def _can_inherit(self) -> bool:
        lease_id = os.environ.get(LEASE_ID_ENV, "").strip()
        holder = os.environ.get(HOLDER_PID_ENV, "").strip()
        if not lease_id or not holder.isdigit() or not is_pid_alive(int(holder)):
            return False
        meta = self._read_meta()
        if not meta:  # unreadable meta must not strand a child behind its own parent's lease
            return True
        return str(meta.get("lease_id")) == lease_id and str(meta.get("pid")) == holder and meta.get("state") == "held"

    def holder_summary(self) -> str:
        meta = self._read_meta()
        pid = int(meta.get("pid") or 0) if str(meta.get("pid") or "").isdigit() else 0
        if meta.get("state") == "held" and is_pid_alive(pid):
            return f"PID {pid} ('{meta.get('name', '?')}' in {meta.get('cwd', '?')} since {meta.get('acquired_at', '?')})"
        return "no live holder recorded"

    def _queue(self, ticket_id: str, enqueued_ns: int, *, remove: bool = False) -> int:
        """Prune dead-pid tickets, (re)insert or remove ours at its original FIFO slot, return our 1-based position."""
        with exclusive_sentinel_lock(self.queue_mutex, timeout_sec=5.0):
            raw = _read_json(self.queue_path, [])
            live = [e for e in (raw if isinstance(raw, list) else []) if isinstance(e, dict) and isinstance(e.get("pid"), int) and is_pid_alive(e["pid"])]
            live = [e for e in live if e.get("ticket_id") != ticket_id]
            if not remove:
                live.append({"ticket_id": ticket_id, "pid": os.getpid(), "name": self.name, "cwd": self.cwd, "enqueued_at_ns": enqueued_ns})
            live.sort(key=lambda e: int(e.get("enqueued_at_ns") or 0))
            if live != raw:
                atomic_write_json(self.queue_path, live)
            return next((i for i, e in enumerate(live, start=1) if e.get("ticket_id") == ticket_id), 0)

    def _try_lock(self) -> bool:
        cm = exclusive_sentinel_lock(self.lock_path, timeout_sec=0.0, reentrant=False)
        try:
            cm.__enter__()
        except (BlockingIOError, TimeoutError, OSError):
            return False
        self._lock_cm = cm
        return True

    def _write_meta(self, state: str) -> None:
        payload = {"lease_id": self.lease_id, "name": self.name, "pid": os.getpid(), "cwd": self.cwd, "state": state,
                   "acquired_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")}
        with suppress(OSError, TimeoutError), exclusive_sentinel_lock(self.meta_mutex, timeout_sec=5.0):
            if state != "held":
                prev = _read_json(self.meta_path, {})
                if not isinstance(prev, dict) or prev.get("lease_id") != self.lease_id:
                    return
                payload = {**prev, "state": state, "released_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")}
            atomic_write_json(self.meta_path, payload)

    def acquire(self) -> HostGateLease:
        if self._lock_cm is not None or self.inherited:
            raise RuntimeError(f"HostGateLease '{self.name}' is already held by this instance; use a new instance to nest.")
        if self._can_inherit():
            self.inherited, self.lease_id = True, os.environ.get(LEASE_ID_ENV, "")
            return self
        t0 = time.monotonic()
        ticket_id, enqueued_ns = uuid.uuid4().hex[:16], time.time_ns()
        last_pos = -1
        try:
            while True:
                pos = self._queue(ticket_id, enqueued_ns)
                if pos <= 1 and self._try_lock():
                    break
                if pos != last_pos:
                    print(f"[host-gate] '{self.name}' queued at position {pos} behind {self.holder_summary()}", file=sys.stderr, flush=True)
                    last_pos = pos
                if time.monotonic() - t0 >= self.timeout_sec:
                    raise TimeoutError(
                        f"Timed out after {self.timeout_sec:.1f}s waiting for host gate lease '{self.name}' "
                        f"at queue position {pos}; holder: {self.holder_summary()}"
                    )
                time.sleep(_POLL_S)
        finally:
            with suppress(OSError, TimeoutError):
                self._queue(ticket_id, enqueued_ns, remove=True)
        try:
            self.wait_seconds = round(time.monotonic() - t0, 3)
            self.lease_id = uuid.uuid4().hex[:16]
            self._prev_env = {k: os.environ.get(k) for k in (LEASE_ID_ENV, HOLDER_PID_ENV)}
            os.environ.update({LEASE_ID_ENV: self.lease_id, HOLDER_PID_ENV: str(os.getpid())})
            self._write_meta("held")
        except BaseException:
            self.release()
            raise
        return self

    def release(self) -> None:
        if self.inherited:
            self.inherited = False
            return
        if self._lock_cm is None:
            return
        for key, prev in self._prev_env.items():
            if prev is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = prev
        self._prev_env = {}
        self._write_meta("released")
        cm, self._lock_cm = self._lock_cm, None
        cm.__exit__(None, None, None)

    def __enter__(self) -> HostGateLease:
        return self.acquire()

    def __exit__(self, exc_type: Any, exc_val: Any, exc_tb: Any) -> None:
        self.release()

__all__ = [
    "DEADLINE_ENV", "DEFAULT_HOST_GATE_WAIT_SECONDS", "HOLDER_PID_ENV", "HOST_GATE_DIR_ENV", "LEASE_ID_ENV",
    "TIMEOUT_RC", "BoundedResult", "HostGateLease", "install_stack_dump_handler", "is_pid_alive",
    "remaining_budget", "resolve_host_gate_dir", "run_bounded",
]
