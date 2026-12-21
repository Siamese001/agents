"""Thread-safe deadline propagation for in-process call chains (R-NEST).

`AG_DEADLINE_EPOCH` (exported by `tools.bounded_execution.run_bounded`) bounds a subprocess tree, but it is
process-wide, so it cannot express a per-call deadline inside one process where several calls run on threads.
This module carries that per-call deadline in a ContextVar, e.g. through the chain
apps_lic research bridge -> apps_research IDE gateway -> Claude or OpenAI CLI transport, so each inner limit is
min(configured, remaining - margin) instead of a free-standing constant that can outlive its caller.

Thread pools do not copy context automatically: submit `contextvars.copy_context().run` to carry it across.
"""
from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
import math
import os
import time

PROCESS_DEADLINE_ENV = "AG_DEADLINE_EPOCH"
_CALL_DEADLINE_EPOCH: ContextVar[float | None] = ContextVar("agents_call_deadline_epoch", default=None)


def _parse_epoch(raw: object) -> float | None:
    try:
        val = float(str(raw or "").strip())
    except ValueError:
        return None
    return val if math.isfinite(val) and val > 0 else None


def current_deadline_epoch() -> float | None:
    """Tightest absolute deadline (epoch seconds) from this context and the process env, or None."""
    candidates = [d for d in (_CALL_DEADLINE_EPOCH.get(), _parse_epoch(os.environ.get(PROCESS_DEADLINE_ENV))) if d]
    return min(candidates) if candidates else None


@contextmanager
def call_deadline(seconds: float) -> Iterator[float]:
    """Bound everything called inside this block to `seconds` from now; a tighter enclosing deadline wins."""
    proposed = time.time() + max(0.0, float(seconds))
    enclosing = _CALL_DEADLINE_EPOCH.get()
    effective = proposed if enclosing is None else min(enclosing, proposed)
    token = _CALL_DEADLINE_EPOCH.set(effective)
    try:
        yield effective
    finally:
        _CALL_DEADLINE_EPOCH.reset(token)


def remaining_call_budget(default_s: float, *, margin_s: float = 0.0) -> float:
    """min(default_s, deadline - now - margin_s), floored at 0; `default_s` unchanged when no deadline is set."""
    deadline = current_deadline_epoch()
    if deadline is None:
        return float(default_s)
    return max(0.0, min(float(default_s), deadline - time.time() - float(margin_s)))


__all__ = ["PROCESS_DEADLINE_ENV", "call_deadline", "current_deadline_epoch", "remaining_call_budget"]
