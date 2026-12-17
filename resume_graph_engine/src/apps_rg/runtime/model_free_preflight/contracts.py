"""Row and report contracts for the model-free resume preflight.

Every replayed stage produces rows. A row is PASS, FAIL, NOT_REPLAYED (a stage the preflight
cannot run without a model or a saved input, always with the reason) or INFO (drift between the
saved run and the current code that is not by itself a contradiction). Nothing is skipped
silently: a stage the preflight does not run still gets a NOT_REPLAYED row that names why.
"""

from __future__ import annotations

import time
import traceback
from dataclasses import asdict, dataclass, field
from typing import Any, Callable, Iterable, Mapping

PASS = "PASS"
FAIL = "FAIL"
NOT_REPLAYED = "NOT_REPLAYED"
INFO = "INFO"
STATUSES: tuple[str, ...] = (PASS, FAIL, NOT_REPLAYED, INFO)

# Tracks: where a row's inputs come from.
TRACK_INPUTS = "inputs"  # the saved run's own inputs (JD, briefing, target role)
TRACK_RECORDED = "recorded"  # the live run's recorded allocation, replayed downstream with current code
TRACK_RESOLVE = "resolve"  # plans and allocation rebuilt from the saved inputs with current code
TRACK_DRAFTS = "drafts"  # the saved drafts checked by the current X2 code
TRACK_GUARD = "guard"  # the model-transport tripwire and the source-run immutability check

REPORT_SCHEMA_VERSION = "apps_rg.model_free_preflight_report.v1"


@dataclass(frozen=True)
class PreflightRow:
    run_id: str
    track: str
    stage: str
    section: str
    status: str
    gate_ids: tuple[str, ...] = ()
    reasons: tuple[str, ...] = ()
    detail: Mapping[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if self.status not in STATUSES:
            raise ValueError(f"unknown preflight status: {self.status!r}")

    def as_dict(self) -> dict[str, Any]:
        row = asdict(self)
        row["gate_ids"] = list(self.gate_ids)
        row["reasons"] = list(self.reasons)
        row["detail"] = dict(self.detail)
        return row


class RowSink:
    """Collects rows for one run and turns a raising stage into a FAIL row."""

    def __init__(self, run_id: str) -> None:
        self.run_id = run_id
        self.rows: list[PreflightRow] = []
        self.stage_seconds: dict[str, float] = {}

    def add(
        self,
        track: str,
        stage: str,
        section: str,
        status: str,
        *,
        gate_ids: Iterable[str] = (),
        reasons: Iterable[str] = (),
        detail: Mapping[str, Any] | None = None,
    ) -> PreflightRow:
        row = PreflightRow(
            run_id=self.run_id,
            track=track,
            stage=stage,
            section=section,
            status=status,
            gate_ids=tuple(str(g) for g in gate_ids if str(g)),
            reasons=tuple(str(r) for r in reasons if str(r)),
            detail=dict(detail or {}),
        )
        self.rows.append(row)
        return row

    def run(
        self,
        track: str,
        stage: str,
        section: str,
        operation: Callable[[], Any],
    ) -> tuple[bool, Any]:
        """Run one stage; an exception becomes a FAIL row naming the stage, never a crash."""
        started = time.perf_counter()
        try:
            result = operation()
        except Exception as exc:  # guardian: allow-broad-exception -- a replayed pipeline stage that raises is reported as a FAIL row with its error, never a crash of the preflight
            self.add(
                track,
                stage,
                section,
                FAIL,
                gate_ids=(f"stage_raised:{type(exc).__name__}",),
                reasons=(f"{type(exc).__name__}: {exc}",),
                detail={"traceback_tail": _traceback_tail(exc)},
            )
            return False, None
        finally:
            key = f"{track}:{stage}"
            self.stage_seconds[key] = self.stage_seconds.get(key, 0.0) + (time.perf_counter() - started)
        return True, result


def _traceback_tail(exc: BaseException, limit: int = 6) -> list[str]:
    frames = traceback.extract_tb(exc.__traceback__)[-limit:]
    return [f"{frame.filename.rsplit('/apps_rg/', 1)[-1]}:{frame.lineno}:{frame.name}" for frame in frames]


def run_verdict(rows: Iterable[PreflightRow]) -> str:
    return FAIL if any(row.status == FAIL for row in rows) else PASS


__all__ = [
    "FAIL",
    "INFO",
    "NOT_REPLAYED",
    "PASS",
    "REPORT_SCHEMA_VERSION",
    "STATUSES",
    "TRACK_DRAFTS",
    "TRACK_GUARD",
    "TRACK_INPUTS",
    "TRACK_RECORDED",
    "TRACK_RESOLVE",
    "PreflightRow",
    "RowSink",
    "run_verdict",
]
