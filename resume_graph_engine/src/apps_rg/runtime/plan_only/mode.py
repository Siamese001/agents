"""Plan-only runs: the live pipeline up to and including the pre-drafting plan check, then a stop.

``python -m resume_engine run ... --plan-only`` runs everything a live run does before drafting (the
input freeze, the research stage, U0/L1/L0, the whole-resume allocation and the pre-drafting plan
check), writes the plan and the check's receipt, and stops before career thesis alignment and any
lane. The stop is :class:`PlanOnlyStop`, raised in the planning stage of Phase 1:

* after the check passes (``stop_after_plan_check``, in ``execute_phase1_lanes``);
* on a planning-stage error (``stop_on_planning_error``, at the coordinator's Phase 1 call): a check
  that fails, an allocation that cannot be built, or a research brief too thin to plan from.

It derives from ``BaseException`` so the run's broad failure handlers cannot turn the deliberate stop
into a lane failure and carry on; ``finally`` blocks still restore the environment on the way out.
Outside plan-only mode both hooks are no-ops and the run goes on exactly as before.
"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Mapping

from apps_rg.config.runtime_env import get_runtime_env_str

PLAN_ONLY_ENV = "APPS_RG_PLAN_ONLY"
PLAN_ONLY_STOP_FILENAME = "plan_only_stop.json"
PLAN_ONLY_STOP_SCHEMA = "apps_rg.plan_only_stop.v1"
# Plan-only runs live beside, not inside, the saved-run root (``artifacts/apps_rg/runtime_proofs``):
# they are diagnostics, so worktree teardown never moves them into the saved-runs archive. The
# ``runtime_proofs`` leaf keeps them under the package's ``artifacts/**/runtime_proofs/`` ignore rule.
PLAN_ONLY_RUNS_SUBPATH = "artifacts/apps_rg/plan_only/runtime_proofs"

STATUS_PLAN_CHECK_PASS = "PLAN_CHECK_PASS"
STATUS_PLAN_CHECK_FAIL = "PLAN_CHECK_FAIL"
STATUS_PLAN_BUILD_FAIL = "PLAN_BUILD_FAIL"
STATUS_SETUP_FAIL = "SETUP_FAIL"
STATUS_MODEL_CALL_BLOCKED = "MODEL_CALL_BLOCKED"


def plan_only_active() -> bool:
    return str(get_runtime_env_str(PLAN_ONLY_ENV, "") or "").strip() == "1"


def plan_only_runs_root(repo_root: Path) -> Path:
    return Path(repo_root) / PLAN_ONLY_RUNS_SUBPATH


class PlanOnlyStop(BaseException):
    """The deliberate end of a plan-only run; carries the planning-stage outcome."""

    def __init__(self, outcome: Mapping[str, Any]) -> None:
        super().__init__(f"plan-only run stopped: {outcome.get('status')}")
        self.outcome = dict(outcome)


def _utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _stop(art: Path, outcome: dict[str, Any]) -> PlanOnlyStop:
    outcome = {"schema_version": PLAN_ONLY_STOP_SCHEMA, "stopped_at_utc": _utc_now(), **outcome}
    path = Path(art) / PLAN_ONLY_STOP_FILENAME
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(outcome, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    outcome["stop_receipt_path"] = str(path.resolve())
    return PlanOnlyStop(outcome)


def _check_fields(receipt: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "allocation_plan_digest": str(receipt.get("allocation_plan_digest") or ""),
        "plan_check_verdict": str(receipt.get("verdict") or ""),
        "failing_gate_ids": list(receipt.get("failing_gate_ids") or []),
        "failures": [dict(row) for row in receipt.get("failures") or [] if isinstance(row, Mapping)],
    }


def stop_after_plan_check(
    *,
    art: Path,
    alloc_out_dir: Path,
    run_id: str,
    check_receipt: Mapping[str, Any],
) -> None:
    """In a plan-only run, stop right after the pre-drafting plan check passed; a no-op otherwise."""
    if not plan_only_active():
        return
    from apps_rg.runtime.orchestration.pre_drafting_plan_check import PRE_DRAFTING_PLAN_CHECK_FILENAME

    raise _stop(
        art,
        {
            "status": STATUS_PLAN_CHECK_PASS,
            "run_id": run_id,
            "allocation_dir": str(Path(alloc_out_dir).resolve()),
            "plan_check_receipt_path": str((Path(alloc_out_dir) / PRE_DRAFTING_PLAN_CHECK_FILENAME).resolve()),
            **_check_fields(check_receipt),
        },
    )


def stop_on_planning_error(*, art: Path, run_id: str, error: BaseException) -> None:
    """In a plan-only run, stop on a planning-stage error instead of the run's failure path.

    A failed check is ``PLAN_CHECK_FAIL``; a research brief too thin to plan from is ``SETUP_FAIL``
    (the plan never started); any other allocation error is ``PLAN_BUILD_FAIL``. Other errors, and
    every error outside plan-only mode, keep the run's own failure path.
    """
    if not plan_only_active():
        return
    from apps_rg.prerequisites.research_brief_usability import ResearchBriefUnusableError
    from apps_rg.runtime.c0.allocation.contracts_and_validation import ResumeGraphAllocationError
    from apps_rg.runtime.orchestration.pre_drafting_plan_check import PreDraftingPlanCheckError

    if not isinstance(error, ResumeGraphAllocationError):
        return
    detail = f"{type(error).__name__}: {error}"
    base: dict[str, Any] = {"run_id": run_id, "error": detail}
    receipt_path = getattr(error, "receipt_path", None)
    if isinstance(error, PreDraftingPlanCheckError):
        outcome = {
            **base,
            "status": STATUS_PLAN_CHECK_FAIL,
            "allocation_dir": str(Path(receipt_path).resolve().parent) if receipt_path else "",
            "plan_check_receipt_path": str(Path(receipt_path).resolve()) if receipt_path else "",
            **_check_fields(error.pre_drafting_receipt),
        }
    elif isinstance(error, ResearchBriefUnusableError):
        outcome = {**base, "status": STATUS_SETUP_FAIL, "setup_stage": "research_brief_usability"}
    else:
        receipt = dict(getattr(error, "receipt", {}) or {})
        outcome = {
            **base,
            "status": STATUS_PLAN_BUILD_FAIL,
            "failing_gate_ids": [str(item) for item in receipt.get("unsatisfied_constraints") or []],
            "allocation_error_receipt": receipt,
        }
    raise _stop(art, outcome) from error


__all__ = [
    "PLAN_ONLY_ENV",
    "PLAN_ONLY_RUNS_SUBPATH",
    "PLAN_ONLY_STOP_FILENAME",
    "PlanOnlyStop",
    "STATUS_MODEL_CALL_BLOCKED",
    "STATUS_PLAN_BUILD_FAIL",
    "STATUS_PLAN_CHECK_FAIL",
    "STATUS_PLAN_CHECK_PASS",
    "STATUS_SETUP_FAIL",
    "plan_only_active",
    "plan_only_runs_root",
    "stop_after_plan_check",
    "stop_on_planning_error",
]
