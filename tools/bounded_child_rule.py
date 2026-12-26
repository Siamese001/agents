"""Operating-system rule for children that must not reach the network or write outside one folder.

`run_ruled` runs a child under the macOS sandbox (`/usr/bin/sandbox-exec`) through `run_bounded` (own process
group, nested deadline, rc 124 on expiry). Two profiles:

- `no_network`: every network operation is denied, loopback and name lookups included (a local model server or a
  local MCP server is still a live call).
- `no_network_no_outside_writes`: the same, and every file write is denied except under `write_root` and a few
  device nodes (`/dev/null`, `/dev/zero`, `/dev/dtracehelper`, the terminal). No system temp folder is opened:
  the child's `TMPDIR` is pointed at `<write_root>/tmp`, so `tempfile` and pytest's `tmp_path` land inside the
  run folder and a write to the real system temp folder is stopped like any other outside write.

`run_ruled_pinned` adds denied read roots, for a child that must load code from a pinned copy and fail loudly
rather than import the live checkout.

The rule is inherited by every descendant and cannot be dropped from inside. Before the first child of each
profile the rule is proved on this machine with a canary child: a socket it opens and a file it writes outside the
allowed folder must both be refused, and a write inside the allowed folder must succeed. If the sandbox tool is
missing, refuses to apply the profile, or applies it without effect (a deprecated-out stub that only runs the
command), `ChildRuleUnavailable` is raised and the child does not run. A caller must then report NOT_CHECKED or
BLOCKED: it must never run the child without the rule and never report PASS.

What the rule cannot tell a caller: a child that catches the refusal and exits 0. The denied operation still did
not happen; `denial_evidence` only reads what the child printed.

What the time limit does not reach: at expiry the child's process group is killed, and only that group. A
descendant that moved itself into a session of its own (`setsid`, a double-forked daemon) has left the group and
keeps running after `run_ruled` returns 124. It is still under the rule it was started with (no network, no
outside writes), so it can do nothing the child could not; but a caller must not read "killed at the time limit"
as "nothing of this child is running".
"""
from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import threading
import uuid
from collections.abc import Sequence
from pathlib import Path

_REPO_ROOT = Path(__file__).resolve().parents[1]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from tools.bounded_execution import TIMEOUT_RC, run_bounded  # noqa: E402

SANDBOX_EXEC = "/usr/bin/sandbox-exec"
PROFILE_NO_NETWORK = "no_network"
PROFILE_NO_NETWORK_NO_OUTSIDE_WRITES = "no_network_no_outside_writes"
PROFILES: tuple[str, ...] = (PROFILE_NO_NETWORK, PROFILE_NO_NETWORK_NO_OUTSIDE_WRITES)

CANARY_TIMEOUT_S = 60.0
OUTPUT_TAIL_BYTES = 262_144
# Device nodes a Python child needs for ordinary work; nothing else outside `write_root` is writable.
_WRITABLE_DEVICE_RULES = '(literal "/dev/null") (literal "/dev/zero") (literal "/dev/dtracehelper") (regex #"^/dev/tty")'

# What a refused operation leaves in a child's output (evidence only: a child may print none of these).
_DENIAL_MARKERS: tuple[str, ...] = (
    "Operation not permitted",
    "PermissionError",
    "attempt to write a readonly database",
    "unable to open database file",
    "nodename nor servname provided",
)

_PROVEN_LOCK = threading.Lock()
_PROVEN: set[tuple[str, str]] = set()


class ChildRuleUnavailable(RuntimeError):
    """The operating-system rule could not be applied or proved; the child was not run."""


def _sbpl_string(path: str) -> str:
    return '"' + path.replace("\\", "\\\\").replace('"', '\\"') + '"'


def _real(path: Path | str) -> str:
    return os.path.realpath(str(path))


def build_profile(profile: str, *, write_root: Path | None = None, deny_read_roots: Sequence[Path] = ()) -> str:
    """Sandbox profile text for `profile` (later rules win, so the write allowances follow the deny)."""
    if profile not in PROFILES:
        raise ValueError(f"unknown child rule profile {profile!r} (expected one of {PROFILES})")
    lines = ["(version 1)", "(allow default)", "(deny network*)"]
    if profile == PROFILE_NO_NETWORK_NO_OUTSIDE_WRITES:
        if write_root is None:
            raise ValueError(f"profile {profile!r} needs write_root: the one folder the child may write")
        lines.append("(deny file-write*)")
        lines.append(f"(allow file-write* (subpath {_sbpl_string(_real(write_root))}) {_WRITABLE_DEVICE_RULES})")
    for root in deny_read_roots:
        lines.append(f"(deny file-read* (subpath {_sbpl_string(_real(root))}))")
    return "\n".join(lines)


def child_env(profile: str, env: dict[str, str] | None, write_root: Path | None) -> dict[str, str]:
    """The child's environment: the caller's (or this process's), with temp files kept inside `write_root`."""
    out = dict(os.environ if env is None else env)
    out["PYTHONDONTWRITEBYTECODE"] = "1"
    if profile == PROFILE_NO_NETWORK_NO_OUTSIDE_WRITES and write_root is not None:
        tmp = Path(_real(write_root)) / "tmp"
        tmp.mkdir(parents=True, exist_ok=True)
        for name in ("TMPDIR", "TEMP", "TMP"):
            out[name] = str(tmp)
    return out


_CANARY_CODE = r"""
import socket, sys
out = []
try:
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    s.settimeout(2)
    s.bind(("127.0.0.1", 0))
    out.append("NET=open")
except PermissionError:
    out.append("NET=refused")
except OSError as exc:
    out.append("NET=error:" + type(exc).__name__)
outside, inside = sys.argv[1], sys.argv[2]
if outside:
    try:
        with open(outside, "w", encoding="utf-8") as fh:
            fh.write("canary")
        out.append("OUTSIDE=written")
    except PermissionError:
        out.append("OUTSIDE=refused")
    except OSError as exc:
        out.append("OUTSIDE=error:" + type(exc).__name__)
    try:
        with open(inside, "w", encoding="utf-8") as fh:
            fh.write("canary")
        out.append("INSIDE=written")
    except OSError as exc:
        out.append("INSIDE=error:" + type(exc).__name__)
print(" ".join(out))
"""


def _prove_rule(profile: str, write_root: Path | None) -> None:
    """Run the canary under `profile`; raise `ChildRuleUnavailable` unless every refusal is observed."""
    if sys.platform != "darwin":
        raise ChildRuleUnavailable(f"the child rule needs the macOS sandbox; this platform is {sys.platform}")
    if not (os.path.isfile(SANDBOX_EXEC) and os.access(SANDBOX_EXEC, os.X_OK)):
        raise ChildRuleUnavailable(f"sandbox tool not found or not executable: {SANDBOX_EXEC}")
    key = (profile, _real(write_root) if write_root is not None else "")
    with _PROVEN_LOCK:
        if key in _PROVEN:
            return
    writes = profile == PROFILE_NO_NETWORK_NO_OUTSIDE_WRITES
    outside = inside = ""
    scratch: tempfile.TemporaryDirectory[str] | None = None
    if writes:
        assert write_root is not None
        scratch = tempfile.TemporaryDirectory(prefix="child_rule_canary_")
        outside = os.path.join(_real(scratch.name), f"outside_{uuid.uuid4().hex}.txt")
        Path(_real(write_root)).mkdir(parents=True, exist_ok=True)
        inside = os.path.join(_real(write_root), f".child_rule_canary_{uuid.uuid4().hex}.txt")
        if os.path.commonpath([outside, _real(write_root)]) == _real(write_root):
            scratch.cleanup()
            raise ChildRuleUnavailable(
                f"write_root {write_root} contains the system temp folder, so an outside write cannot be proved refused"
            )
    try:
        text = build_profile(profile, write_root=write_root)
        argv = [SANDBOX_EXEC, "-p", text, sys.executable, "-I", "-c", _CANARY_CODE, outside, inside]
        res = run_bounded(
            argv, timeout_s=CANARY_TIMEOUT_S, label=f"child-rule-canary:{profile}", cwd=_real(tempfile.gettempdir()),
            env=child_env(PROFILE_NO_NETWORK, None, None), stack_dump=False,
        )
        observed = (res.stdout_tail or "").strip()
        leaked = bool(outside) and os.path.exists(outside)
        problems: list[str] = []
        if res.rc != 0:
            problems.append(f"canary exit {res.rc}: {(res.stderr_tail or '').strip()[-300:]}")
        if "NET=refused" not in observed:
            problems.append("a socket was not refused")
        if writes and ("OUTSIDE=refused" not in observed or leaked):
            problems.append("a write outside write_root was not refused")
        if writes and "INSIDE=written" not in observed:
            problems.append("a write inside write_root did not succeed")
        if problems:
            raise ChildRuleUnavailable(
                f"sandbox rule '{profile}' is not in force on this machine ({'; '.join(problems)}; canary said "
                f"{observed or 'nothing'}). The child was not run."
            )
    finally:
        for path in (outside, inside):
            if path and os.path.exists(path):
                os.unlink(path)
        if scratch is not None:
            scratch.cleanup()
    with _PROVEN_LOCK:
        _PROVEN.add(key)


def _run(
    argv: Sequence[str], *, profile: str, timeout: float, cwd: Path, env: dict[str, str] | None,
    write_root: Path | None, deny_read_roots: Sequence[Path],
) -> subprocess.CompletedProcess[str]:
    if not argv:
        raise ValueError("argv is empty")
    text = build_profile(profile, write_root=write_root, deny_read_roots=deny_read_roots)
    _prove_rule(profile, write_root)
    res = run_bounded(
        [SANDBOX_EXEC, "-p", text, *argv], timeout_s=float(timeout), label=f"ruled[{profile}]:{Path(argv[0]).name}",
        cwd=str(cwd), env=child_env(profile, env, write_root), tail_bytes=OUTPUT_TAIL_BYTES, stack_dump=False,
    )
    done: subprocess.CompletedProcess[str] = subprocess.CompletedProcess(
        args=list(argv), returncode=res.rc, stdout=res.stdout_tail or "", stderr=res.stderr_tail or ""
    )
    done.timed_out = res.timed_out  # type: ignore[attr-defined]
    done.duration_s = res.duration_s  # type: ignore[attr-defined]
    done.rule_profile = profile  # type: ignore[attr-defined]
    return done


def run_ruled(
    argv: list[str], *, profile: str, timeout: float, cwd: Path, env: dict[str, str] | None = None,
    write_root: Path | None = None,
) -> subprocess.CompletedProcess[str]:
    """Run `argv` under the operating-system rule named by `profile`.

    Never raises on expiry: the process group is killed and `returncode` is 124 (`TIMEOUT_RC`), with
    `timed_out=True` set on the result. A descendant that left the group by starting its own session is not
    killed (see the module text); it stays under the rule. Output is the last 256 KiB of each stream. Raises `ChildRuleUnavailable`
    (child not run) when the rule cannot be applied or proved, and `ValueError` for an unknown profile or a
    write-denying profile without `write_root`.
    """
    return _run(argv, profile=profile, timeout=timeout, cwd=cwd, env=env, write_root=write_root, deny_read_roots=())


def run_ruled_pinned(
    argv: list[str], *, timeout: float, cwd: Path, write_root: Path, deny_read_roots: Sequence[Path],
    env: dict[str, str] | None = None,
) -> subprocess.CompletedProcess[str]:
    """`no_network_no_outside_writes`, plus reads denied under each of `deny_read_roots` (the live source folders)."""
    return _run(
        argv, profile=PROFILE_NO_NETWORK_NO_OUTSIDE_WRITES, timeout=timeout, cwd=cwd, env=env, write_root=write_root,
        deny_read_roots=tuple(deny_read_roots),
    )


def denial_evidence(completed: subprocess.CompletedProcess[str], *, limit: int = 5) -> list[str]:
    """Lines of the child's output that show a refused operation (empty when it printed none)."""
    found: list[str] = []
    for line in f"{completed.stdout or ''}\n{completed.stderr or ''}".splitlines():
        if any(marker in line for marker in _DENIAL_MARKERS):
            clipped = line.strip()[:300]
            if clipped and clipped not in found:
                found.append(clipped)
    return found[-limit:]


__all__ = [
    "PROFILES",
    "PROFILE_NO_NETWORK",
    "PROFILE_NO_NETWORK_NO_OUTSIDE_WRITES",
    "SANDBOX_EXEC",
    "TIMEOUT_RC",
    "ChildRuleUnavailable",
    "build_profile",
    "child_env",
    "denial_evidence",
    "run_ruled",
    "run_ruled_pinned",
]
