"""Canonical bounded execution facade backed by tools._standalone_bounded_execution.

`run_bounded` runs a child in its own process group under a nested deadline (rc 124 on expiry, never raises);
`remaining_budget` sizes inner limits from the inherited `AG_DEADLINE_EPOCH`; `HostGateLease` serializes heavy
gates across this repository's worktrees only: agents queues in its own lock directory, so its readiness runs
and merges never wait behind another repository's gates, nor they behind ours. The standalone bundle is
generated from core-governance `mcp/bounded_execution.py` and drift-checked by the fleet autosync, exactly like `tools/atomic_concurrency.py`. The helpers defined here
(`failure_tail`, `find_timeout_evidence`, `host_load_snapshot`) are agents-local: they turn a bounded run into
receipt evidence (what failed, whether a limit was hit inside it, how loaded the host was).
"""
from __future__ import annotations

import json
import os
import re
from pathlib import Path
from typing import Any

from tools._standalone_bounded_execution import HostGateLease as _SharedHostGateLease
from tools._standalone_bounded_execution import (
    CORE_GOVERNANCE_LINTERS_SHA256,
    DEADLINE_ENV,
    DEFAULT_HOST_GATE_WAIT_SECONDS,
    HOLDER_PID_ENV,
    HOST_GATE_DIR_ENV,
    LEASE_ID_ENV,
    TIMEOUT_RC,
    BoundedResult,
    install_stack_dump_handler,
    is_pid_alive,
    remaining_budget,
    resolve_host_gate_dir,
    run_bounded,
)

AGENTS_GATE_DIR_NAME = "agents"


class HostGateLease(_SharedHostGateLease):
    """FIFO lease for this repository's heavy gates, held apart from every other repository's queue.

    The vendored lease defaults to one directory shared by all repositories on the host. Agents uses its own
    `agents` directory under it (also under `AG_HOST_GATE_DIR`), so only agents worktrees queue with each other.
    """

    def __init__(self, name: str, *, timeout_sec: float | None = None, lock_dir: Path | str | None = None) -> None:
        own_dir = resolve_host_gate_dir() / AGENTS_GATE_DIR_NAME if lock_dir is None else lock_dir
        super().__init__(name, timeout_sec=timeout_sec, lock_dir=own_dir)

    def _can_inherit(self) -> bool:
        # A lease id exported by another repository's gate is not ours: with no agents record there is no parent.
        return self.meta_path.exists() and super()._can_inherit()


_STACK_MARKERS = ("Current thread 0x", "Thread 0x")


def failure_tail(result: BoundedResult, *, max_chars: int = 6000) -> str:
    """Readable evidence for a failed bounded run, kept small enough for receipts and JSON reports.

    On expiry the SIGUSR1 stack dump lists the innermost frame first, so the dump is kept from its start
    (the frame that was running) rather than from the end; otherwise the last `max_chars` of combined output.
    """
    err = result.stderr_tail or ""
    if result.timed_out:
        starts = [i for i in (err.find(m) for m in _STACK_MARKERS) if i >= 0]
        if starts:
            dump = err[min(starts):]
            footer = err.rstrip().splitlines()[-1] if err.strip() else ""
            clipped = dump[:max_chars]
            return clipped if footer in clipped else f"{clipped}\n...\n{footer}"
    combined = "\n".join(part for part in ((result.stdout_tail or "").strip(), err.strip()) if part)
    return combined[-max_chars:]


# What a limit hit *inside* a gate child leaves in its output (R-TRIAGE). A stage can exit 1 because one of its own
# children timed out (a pytest per-test limit, a fixed `subprocess.run(timeout=...)`, a nested `run_bounded` cap);
# these signatures let a receipt call that a timeout instead of a bare failure. They never turn a failure into a pass.
_TIMEOUT_EVIDENCE_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"Timeout \(>\s*[\d.]+s\) from pytest-timeout"),
    re.compile(r"TimeoutExpired: Command .{0,600}? timed out after [\d.]+ seconds"),
    re.compile(r"\btimed out after [\d.]+ ?s\b"),
    re.compile(r"\b(?:wall clock|caller deadline) exhausted\b"),
)
_TIMEOUT_EVIDENCE_MAX_CHARS = 240


def find_timeout_evidence(text: str, *, limit: int = 5) -> list[str]:
    """Distinct timeout signatures found in `text`, in order of appearance (empty when there is none)."""
    hits: list[tuple[int, str]] = []
    for pattern in _TIMEOUT_EVIDENCE_PATTERNS:
        hits.extend((m.start(), m.group(0)[:_TIMEOUT_EVIDENCE_MAX_CHARS]) for m in pattern.finditer(text or ""))
    seen: set[str] = set()
    evidence: list[str] = []
    for _pos, snippet in sorted(hits):
        if snippet not in seen:
            seen.add(snippet)
            evidence.append(snippet)
    return evidence[:limit]


# A pytest short-summary failure line ("FAILED tests/x.py::test_y - reason"); a pytest-timeout one names the limit.
_PYTEST_FAILURE_LINE = re.compile(r"\b(?:FAILED|ERROR) ([\w./-]+\.py(?:::[\w\[\]./-]+)*)(?: - (.{0,120}))?")


def find_non_timeout_failures(text: str, *, report_json: str | None = None, limit: int = 5) -> list[str]:
    """Failures that are not timeouts: pytest FAILED/ERROR lines in `text` whose reason is not a pytest-timeout limit,
    and entries of the JSON report's `gaps` list (`report_json`, default `text`) that carry no timeout signature."""
    found: dict[str, str] = {}
    for m in _PYTEST_FAILURE_LINE.finditer(text or ""):
        if "Timeout (>" not in (m.group(2) or ""):
            found.setdefault(m.group(1), m.group(0)[:_TIMEOUT_EVIDENCE_MAX_CHARS])
    raw = (text if report_json is None else report_json) or ""
    try:
        doc = json.loads(raw) if raw.lstrip().startswith("{") else None
    except json.JSONDecodeError:
        doc = None
    gaps = doc.get("gaps") if isinstance(doc, dict) else None
    for gap in gaps if isinstance(gaps, list) else []:
        if isinstance(gap, str) and not find_timeout_evidence(gap):
            found.setdefault(gap[:80], gap[:_TIMEOUT_EVIDENCE_MAX_CHARS])
    return list(found.values())[:limit]


def classify_failure_output(stdout: str, stderr: str = "") -> dict[str, Any]:
    """Sort a failed run's output into `timeout` (only limits were hit), `timeout_and_failure`, or `failure`.

    Evidence only: the caller keeps the run failed whatever the kind; the kind tells a busy-host timeout apart from
    a broken check so the operator knows whether a rerun on a quieter host is the right next step. A JSON report on
    stdout (a `gaps` list) is read as well as pytest output and the timeout signatures above.
    """
    text = "\n".join(part for part in (stdout or "", stderr or "") if part)
    timeouts = find_timeout_evidence(text)
    others = find_non_timeout_failures(text, report_json=stdout or "")
    kind = "failure" if not timeouts else ("timeout" if not others else "timeout_and_failure")
    return {"kind": kind, "timeout_evidence": timeouts, "other_failure_evidence": others}


def host_load_snapshot() -> dict[str, Any]:
    """1/5/15-minute load average and CPU count, so a receipt can show how busy the host was during a run."""
    try:
        load: list[float] | None = [round(x, 2) for x in os.getloadavg()]
    except OSError:
        load = None
    return {"load_avg_1_5_15": load, "cpu_count": os.cpu_count()}


def describe_host_load(snapshot: dict[str, Any] | None) -> str:
    """'load average 35.20 / 30.10 / 25.00 (1/5/15 min) on 18 CPUs' (or 'load average unavailable')."""
    load = (snapshot or {}).get("load_avg_1_5_15")
    if not load:
        return "load average unavailable"
    cpus = (snapshot or {}).get("cpu_count")
    on_cpus = f" on {cpus} CPUs" if cpus else ""
    return f"load average {load[0]:.2f} / {load[1]:.2f} / {load[2]:.2f} (1/5/15 min){on_cpus}"


__all__ = [
    "AGENTS_GATE_DIR_NAME",
    "CORE_GOVERNANCE_LINTERS_SHA256",
    "DEADLINE_ENV",
    "DEFAULT_HOST_GATE_WAIT_SECONDS",
    "HOLDER_PID_ENV",
    "HOST_GATE_DIR_ENV",
    "LEASE_ID_ENV",
    "TIMEOUT_RC",
    "BoundedResult",
    "classify_failure_output",
    "describe_host_load",
    "failure_tail",
    "find_non_timeout_failures",
    "find_timeout_evidence",
    "host_load_snapshot",
    "HostGateLease",
    "install_stack_dump_handler",
    "is_pid_alive",
    "remaining_budget",
    "resolve_host_gate_dir",
    "run_bounded",
]
