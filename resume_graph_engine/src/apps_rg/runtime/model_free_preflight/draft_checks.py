"""Checks on saved drafts that need no replayed draft: recorded dense similarity and verdict flips.

* Dense overlap. The replay substitutes orthogonal vectors for the dense embedding channel (no
  model), so the replayed dense cosine is always 0. Live runs recorded the real value as
  ``max_dense_cosine`` in each overlap gate's observed value. Those recorded values are compared
  with today's dense ceilings (``overlap_policy``): a lane gate with the within-section ceiling,
  the cross-section assembly with the lower of the two ceilings (it holds within-section pairs
  too). A recorded pass that today's ceiling would fail, or a recorded dense failure today's ceiling
  would pass, is a FAIL row whose gate id names the value and the ceiling.
* Verdict flips. ``compare_x2`` in the runner reports gates today's code fails; ``verdict_flips``
  reports the other direction: a gate that failed live and passes today, or that failed live and
  today's code no longer runs. Either means a check was weakened or removed, so each is a FAIL row
  (one per gate). A live failure whose reason says an input was missing is not an X2 verdict, so it
  is INFO.
"""

from __future__ import annotations

import hashlib
from pathlib import Path
from typing import Any, Iterable, Mapping

from apps_rg.runtime.model_free_preflight.contracts import FAIL, INFO, PASS, TRACK_DRAFTS, RowSink

DENSE_STAGE = "x2_dense_recorded"
FLIP_STAGE = "x2_verdict_flip"
CROSS_SECTION_X2 = Path("modular_r4") / "final_resume_assembly" / "cross_section_x2_gate_outputs.json"
# Live failure reasons that name a missing input rather than a verdict on the draft.
NON_X2_FAILURE_MARKERS: tuple[str, ...] = (
    "missing",
    "not found",
    "unavailable",
    "no such file",
    "not_replayed",
    "could not load",
)


def gate_passed(gate: Mapping[str, Any]) -> bool:
    return bool(gate.get("pass", gate.get("passed")))


def _dense_value(gate: Mapping[str, Any]) -> float | None:
    for key in ("observed_value", "observed"):
        observed = gate.get(key)
        if isinstance(observed, Mapping) and observed.get("max_dense_cosine") is not None:
            try:
                return float(observed["max_dense_cosine"])
            except (TypeError, ValueError):
                return None
    return None


def dense_limits() -> tuple[float, float]:
    from apps_rg.runtime.quality.overlap_engine import load_default_overlap_policy

    policy = load_default_overlap_policy()
    return float(policy.max_within_section_dense_cosine), float(policy.max_cross_section_dense_cosine)


def _fmt(value: float) -> str:
    return f"{value:.4f}".rstrip("0").rstrip(".")


def check_recorded_dense(
    sink: RowSink,
    section: str,
    gates: Iterable[Mapping[str, Any]],
    *,
    cross_section: bool = False,
) -> None:
    """Re-evaluate every recorded dense cosine against today's ceiling, with no model."""
    within, cross = dense_limits()
    limit = min(within, cross) if cross_section else within
    checked = 0
    for gate in gates:
        value = _dense_value(gate)
        if value is None:
            continue
        checked += 1
        gate_id = str(gate.get("gate_id") or "")
        recorded_pass = gate_passed(gate)
        today_pass = value <= limit
        reason = str(gate.get("failure_reason") or "")
        if recorded_pass and not today_pass:
            sink.add(
                TRACK_DRAFTS,
                DENSE_STAGE,
                section,
                FAIL,
                gate_ids=(f"{gate_id}:dense={_fmt(value)}>limit={_fmt(limit)}",),
                reasons=(
                    f"{gate_id} passed live with dense cosine {_fmt(value)}; today's ceiling {_fmt(limit)} fails it",
                ),
            )
        elif not recorded_pass and today_pass and "dense" in reason.lower():
            sink.add(
                TRACK_DRAFTS,
                DENSE_STAGE,
                section,
                FAIL,
                gate_ids=(f"{gate_id}:dense={_fmt(value)}<=limit={_fmt(limit)}",),
                reasons=(f"{gate_id} failed live on dense cosine {_fmt(value)}; today's ceiling {_fmt(limit)} passes it",),
            )
        else:
            sink.add(
                TRACK_DRAFTS,
                DENSE_STAGE,
                section,
                PASS,
                detail={"gate_id": gate_id, "max_dense_cosine": value, "limit": limit},
            )
    if not checked:
        sink.add(TRACK_DRAFTS, DENSE_STAGE, section, INFO, reasons=("no recorded dense cosine in this draft's X2",))


def non_x2_failure(gate: Mapping[str, Any]) -> bool:
    reason = f"{gate.get('failure_reason') or ''} {gate.get('observed_value') or ''}".lower()
    return any(marker in reason for marker in NON_X2_FAILURE_MARKERS)


def verdict_flips(
    sink: RowSink,
    section: str,
    replayed: Iterable[Mapping[str, Any]],
    saved: Mapping[str, Mapping[str, Any]],
    not_replayed: Mapping[str, str],
) -> None:
    """FAIL per gate that failed live and today passes or is no longer run (a weakened or removed check)."""
    today = {str(gate.get("gate_id") or ""): gate for gate in replayed}
    flips = 0
    for gate_id, live in sorted(saved.items()):
        if gate_passed(live) or gate_id in not_replayed:
            continue
        now = today.get(gate_id)
        if now is not None and not gate_passed(now):
            continue
        change = "no_longer_checked" if now is None else "passes_now"
        flips += 1
        status = INFO if non_x2_failure(live) else FAIL
        sink.add(
            TRACK_DRAFTS,
            FLIP_STAGE,
            section,
            status,
            gate_ids=(f"{gate_id}:{change}",),
            reasons=(
                f"{gate_id} failed live ({str(live.get('failure_reason') or live.get('observed_value'))[:160]}); "
                + ("today's code no longer runs it" if now is None else "today's code passes the same draft")
                + ("; the live failure named a missing input, not a verdict" if status == INFO else ""),
            ),
        )
    if not flips:
        sink.add(TRACK_DRAFTS, FLIP_STAGE, section, PASS, detail={"recorded_failures": sum(not gate_passed(g) for g in saved.values())})


def draft_digest(lane_dir: Path) -> str:
    """Identity of a saved draft: its L2 output and its recorded X2 (mirrors of one attempt share both)."""
    digest = hashlib.sha256()
    for name in ("l2_output.json", "x2_gate_outputs.json"):
        path = lane_dir / name
        digest.update(name.encode("utf-8"))
        digest.update(path.read_bytes() if path.is_file() else b"")
    return digest.hexdigest()


__all__ = [
    "CROSS_SECTION_X2",
    "DENSE_STAGE",
    "FLIP_STAGE",
    "check_recorded_dense",
    "dense_limits",
    "draft_digest",
    "gate_passed",
    "non_x2_failure",
    "verdict_flips",
]
