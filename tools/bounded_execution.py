"""Canonical bounded execution facade backed by tools._standalone_bounded_execution.

`run_bounded` runs a child in its own process group under a nested deadline (rc 124 on expiry, never raises);
`remaining_budget` sizes inner limits from the inherited `AG_DEADLINE_EPOCH`; `HostGateLease` serializes heavy
gates host-wide across repos. The standalone bundle is generated from core-governance `mcp/bounded_execution.py`
and drift-checked by the fleet autosync, exactly like `tools/atomic_concurrency.py`.
"""
from __future__ import annotations

from tools._standalone_bounded_execution import (
    CORE_GOVERNANCE_LINTERS_SHA256,
    DEADLINE_ENV,
    DEFAULT_HOST_GATE_WAIT_SECONDS,
    HOLDER_PID_ENV,
    HOST_GATE_DIR_ENV,
    LEASE_ID_ENV,
    TIMEOUT_RC,
    BoundedResult,
    HostGateLease,
    install_stack_dump_handler,
    is_pid_alive,
    remaining_budget,
    resolve_host_gate_dir,
    run_bounded,
)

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


__all__ = [
    "CORE_GOVERNANCE_LINTERS_SHA256",
    "DEADLINE_ENV",
    "DEFAULT_HOST_GATE_WAIT_SECONDS",
    "HOLDER_PID_ENV",
    "HOST_GATE_DIR_ENV",
    "LEASE_ID_ENV",
    "TIMEOUT_RC",
    "BoundedResult",
    "failure_tail",
    "HostGateLease",
    "install_stack_dump_handler",
    "is_pid_alive",
    "remaining_budget",
    "resolve_host_gate_dir",
    "run_bounded",
]
