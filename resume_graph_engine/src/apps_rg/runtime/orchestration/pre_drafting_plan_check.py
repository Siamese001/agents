"""The live pre-drafting plan check: plan-side X2 gates on the frozen allocation, before any model call.

It runs right after the whole-resume allocation is frozen, at PRE_RUN, before any lane compiles a
prompt or calls a model: in a full run right after Phase 1 writes the allocation bundle
(``SectionGenerationService.execute_phase1_lanes``), and in a patch round when the persisted
bundle is restored (``patch_run._whole_resume_graph_env_for_patch``). It reuses the model-free
preflight's plan-level checks (``model_free_preflight.plan_replay.run_plan_checks``) by import:

* allocation coverage: the plan validates and every generated lane has a passing final evidence
  contract;
* the Skills layout the plan implies (one category per allocated bundle, one graph-bound term per
  allocated unit) through the structural competencies X2 gates: category count, the per-category
  term floor and the generic category's graph terms (run 45, ``c8fc36874cb9``, stopped on that
  class after drafting);
* IBM held figures: no IBM row asks the writer to state a figure the IBM X2 hold gate forbids;
* the skills graph projection (when the caller passes ``repo_root``): every lane's graph context
  reads it, so a missing or stale projection stops the run here with gate
  ``graph_projection_missing`` / ``graph_projection_stale`` (the model-free preflight's guard, from
  the same ``model_free_preflight.graph_projection``) instead of a lane drafting without it.

The competencies slice is cut from the frozen bundle with the production slicer, as the lane's
proof stage does. A FAIL stops the run in seconds with a receipt naming each failing gate,
instead of a live run that drafts every lane and then stops on the same gate.
"""

from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any, Mapping

from apps_rg.runtime.c0.allocation.contracts_and_validation import ResumeGraphAllocationError

PRE_DRAFTING_PLAN_CHECK_FILENAME = "pre_drafting_plan_check.json"
PRE_DRAFTING_PLAN_CHECK_SCHEMA = "apps_rg.pre_drafting_plan_check.v1"
PRE_DRAFTING_PLAN_CHECK_CONSTRAINT = "pre_drafting_plan_x2"
TRACK_LIVE_PLAN = "live_plan"
_BUNDLE_KEYS = ("allocation_plan", "usage_ledger", "section_final_evidence_contracts", "section_plans")


class PreDraftingPlanCheckError(ResumeGraphAllocationError):
    """The frozen allocation breaks a plan-side X2 gate; no lane may draft against it."""

    def __init__(self, receipt: Mapping[str, Any], *, receipt_path: Path | None = None) -> None:
        failures = list(receipt.get("failures") or [])
        named = "; ".join(
            f"{row['stage']}/{row['section']} [{', '.join(row['gate_ids']) or 'FAIL'}]"
            + (f": {row['reasons'][0]}" if row.get("reasons") else "")
            for row in failures[:4]
        )
        where = f" Receipt: {receipt_path}." if receipt_path is not None else ""
        super().__init__(
            "pre-drafting plan check failed before any model call: "
            f"{named or 'plan-side X2 gate failed'}.{where} Every lane would stop on the same "
            "gate after drafting; fix the allocation and start a new run.",
            receipt={
                "schema_version": "resume_graph_allocation_failure_v1",
                "unsatisfied_constraints": [PRE_DRAFTING_PLAN_CHECK_CONSTRAINT],
                "failing_gate_ids": list(receipt.get("failing_gate_ids") or []),
                "pre_drafting_plan_check": dict(receipt),
            },
        )
        self.pre_drafting_receipt = dict(receipt)
        self.receipt_path = receipt_path


def _competencies_slice(bundle: Mapping[str, Any]) -> dict[str, Any]:
    from apps_rg.runtime.c0.allocation.section_slicer import slice_section_plan_for_allocation

    return slice_section_plan_for_allocation(
        section_plan=bundle["section_plans"]["competencies"],
        allocation_plan=bundle["allocation_plan"],
        final_evidence_contract=bundle["section_final_evidence_contracts"]["competencies"],
        section_id="competencies",
    )


def _check_graph_projection(sink: Any, repo_root: Path) -> None:
    from apps_rg.runtime.model_free_preflight import graph_projection
    from apps_rg.runtime.model_free_preflight.contracts import FAIL, PASS

    fault = graph_projection.graph_projection_fault(repo_root)
    if fault is None:
        sink.add(TRACK_LIVE_PLAN, "graph_projection_present", "*", PASS)
        return
    gate_id, path, detail = fault
    sink.add(
        TRACK_LIVE_PLAN,
        "graph_projection_present",
        "*",
        FAIL,
        gate_ids=(gate_id,),
        reasons=(
            f"the skills graph projection at {path} cannot be read ({detail}); every lane's graph context "
            "reads it, so no lane drafts. PRE_RUN rebuilds a missing or stale projection: start a new run, "
            "or rebuild it (python -m apps_rg.fact_inventory.run_materialize_augmented_skills_graph_sqlite)",
        ),
        detail={"path": str(path)},
    )


def run_pre_drafting_plan_check(
    bundle: Mapping[str, Any],
    *,
    run_id: str = "",
    repo_root: Path | None = None,
) -> dict[str, Any]:
    """Run the plan-side X2 checks over a frozen allocation bundle and return the receipt.

    ``bundle`` has the four parts ``build_whole_resume_graph_allocation`` returns. With
    ``repo_root`` the checkout's skills graph projection is checked too. Pure: no file writes, no
    model, no network. A check that raises is a FAIL row naming the stage.
    """
    from apps_rg.runtime.model_free_preflight.contracts import FAIL, RowSink, run_verdict
    from apps_rg.runtime.model_free_preflight.plan_replay import AllocationBundle, run_plan_checks

    started = time.perf_counter()
    sink = RowSink(run_id or "live")
    if repo_root is not None:
        _check_graph_projection(sink, Path(repo_root))
    missing = [key for key in _BUNDLE_KEYS if not isinstance(bundle.get(key), Mapping)]
    if missing:
        sink.add(
            TRACK_LIVE_PLAN,
            "allocation_bundle",
            "*",
            FAIL,
            gate_ids=("allocation_bundle_incomplete",),
            reasons=(f"the frozen allocation bundle lacks {', '.join(missing)}",),
        )
    else:
        frozen = AllocationBundle(**{key: dict(bundle[key]) for key in _BUNDLE_KEYS})
        sliced: dict[str, dict[str, Any]] = {}
        ok, competencies = sink.run(
            TRACK_LIVE_PLAN, "plan_slice", "competencies", lambda: _competencies_slice(bundle)
        )
        if ok:
            sliced["competencies"] = dict(competencies)
        run_plan_checks(sink, TRACK_LIVE_PLAN, frozen, sliced)
    rows = [row.as_dict() for row in sink.rows]
    failures = [row for row in rows if row["status"] == FAIL]
    plan = bundle.get("allocation_plan") if isinstance(bundle.get("allocation_plan"), Mapping) else {}
    return {
        "schema_version": PRE_DRAFTING_PLAN_CHECK_SCHEMA,
        "stage": "PRE_RUN",
        "run_id": run_id,
        "allocation_plan_digest": str(plan.get("allocation_plan_digest") or ""),
        "verdict": run_verdict(sink.rows),
        "failing_gate_ids": sorted({gate for row in failures for gate in row["gate_ids"]}),
        "failures": failures,
        "rows": rows,
        "provider_call_attempted": False,
        "elapsed_seconds": round(time.perf_counter() - started, 3),
    }


def enforce_pre_drafting_plan_check(
    bundle: Mapping[str, Any],
    *,
    output_dir: Path,
    run_id: str = "",
    repo_root: Path | None = None,
) -> dict[str, Any]:
    """Run the check, write its receipt next to the allocation, and stop the run on FAIL."""
    receipt = run_pre_drafting_plan_check(bundle, run_id=run_id, repo_root=repo_root)
    output_dir = Path(output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    receipt_path = output_dir / PRE_DRAFTING_PLAN_CHECK_FILENAME
    receipt_path.write_text(json.dumps(receipt, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    if receipt["verdict"] != "PASS":
        raise PreDraftingPlanCheckError(receipt, receipt_path=receipt_path)
    return receipt


__all__ = [
    "PRE_DRAFTING_PLAN_CHECK_CONSTRAINT",
    "PRE_DRAFTING_PLAN_CHECK_FILENAME",
    "PRE_DRAFTING_PLAN_CHECK_SCHEMA",
    "PreDraftingPlanCheckError",
    "enforce_pre_drafting_plan_check",
    "run_pre_drafting_plan_check",
]
