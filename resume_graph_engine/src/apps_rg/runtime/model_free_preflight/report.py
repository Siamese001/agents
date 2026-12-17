"""Compact table and JSON report for the model-free preflight."""

from __future__ import annotations

from collections import Counter
from pathlib import Path
from typing import Any, Iterable

from apps_rg.runtime.model_free_preflight.contracts import (
    FAIL,
    INFO,
    NOT_REPLAYED,
    PASS,
    REPORT_SCHEMA_VERSION,
    run_verdict,
)
from apps_rg.runtime.model_free_preflight.runner import RunResult

_MAX_REASON = 160


def _clip(text: str, limit: int = _MAX_REASON) -> str:
    text = " ".join(str(text).split())
    return text if len(text) <= limit else text[: limit - 3] + "..."


def code_checkout() -> str:
    """The checkout whose apps_rg code was replayed (a worktree must not replay the shared install)."""
    import apps_rg

    return str(Path(apps_rg.__file__).resolve().parents[2])


def overall_verdict(results: Iterable[RunResult]) -> str:
    rows = [row for result in results for row in result.rows]
    return run_verdict(rows) if rows else FAIL


def render_table(results: list[RunResult], *, verbose: bool = False) -> str:
    lines: list[str] = [f"code: {code_checkout()}"]
    for result in results:
        counts = Counter(row.status for row in result.rows)
        lines.append(
            f"== {result.run_id}  {result.verdict}  {result.seconds:.1f}s  "
            f"(PASS {counts[PASS]}, FAIL {counts[FAIL]}, NOT_REPLAYED {counts[NOT_REPLAYED]}, INFO {counts[INFO]})"
        )
        shown = (FAIL, NOT_REPLAYED, INFO, PASS) if verbose else (FAIL, NOT_REPLAYED)
        for status in shown:
            for row in result.rows:
                if row.status != status:
                    continue
                gates = ",".join(row.gate_ids)
                reason = row.reasons[0] if row.reasons else ""
                lines.append(
                    f"  {row.status:<12} {row.track:<8} {row.stage:<28} {row.section:<20} "
                    + (f"[{_clip(gates, 90)}] " if gates else "")
                    + _clip(reason)
                )
        if not verbose:
            passed = Counter((row.track, row.stage) for row in result.rows if row.status == PASS)
            if passed:
                lines.append(
                    "  PASS         "
                    + "; ".join(f"{track}/{stage} x{count}" for (track, stage), count in sorted(passed.items()))
                )
    lines.append(f"MODEL-FREE PREFLIGHT: {overall_verdict(results)} ({len(results)} run(s))")
    return "\n".join(lines)


def report_payload(results: list[RunResult]) -> dict[str, Any]:
    return {
        "schema_version": REPORT_SCHEMA_VERSION,
        "verdict": overall_verdict(results),
        "code_checkout": code_checkout(),
        "runs": [
            {
                "run_id": result.run_id,
                "run_dir": result.run_dir,
                "verdict": result.verdict,
                "seconds": round(result.seconds, 2),
                "stage_seconds": {key: round(value, 2) for key, value in sorted(result.stage_seconds.items())},
                "notes": result.notes,
                "rows": [row.as_dict() for row in result.rows],
            }
            for result in results
        ],
    }


__all__ = ["overall_verdict", "render_table", "report_payload"]
