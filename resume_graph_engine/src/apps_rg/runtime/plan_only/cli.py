"""``resume_engine run --plan-only``: run the live pipeline to the pre-drafting plan check and stop.

The run goes through the same entry point as a live run (input freeze, research, U0/L1/L0, the
whole-resume allocation and the pre-drafting plan check) inside the model-call tripwire, with the
caches off, then stops (``mode.PlanOnlyStop``). It never reaches career thesis alignment or a lane,
so it makes no drafting call and no judge call of its own; the tripwire blocks any model call outside
the research stage and records every one inside it.

Output: ``plan_only_receipt.json`` in the run directory (plan digest, check verdict and failing
gates, the research brief's frozen key, whether it was reused and, for a reuse, that both judges were
skipped with the frozen verdicts it cites, every model call by stage, the research stage's network
connections, wall time) and an exit status per outcome:

* 0 ``PLAN_CHECK_PASS``: the check passed;
* 10 ``PLAN_CHECK_FAIL``: the check ran and failed (the failing gate ids are in the receipt);
* 11 ``PLAN_BUILD_FAIL``: the allocation raised before the check could run;
* 12 ``SETUP_FAIL``: the run stopped before planning (inputs, research, an unusable brief);
* 13 ``MODEL_CALL_BLOCKED``: the tripwire blocked a call, so the run is not a clean plan-only run.

Run directories go under ``resume_graph_engine/artifacts/apps_rg/plan_only/runtime_proofs/``, never
the saved-run root, so worktree teardown never moves them into the saved-runs archive.
"""

from __future__ import annotations

import argparse
import json
import sys
import time
import uuid
from pathlib import Path
from typing import Any, Mapping

from apps_rg.runtime.cli_exit_codes import (
    EXIT_E2E_PASS,
    EXIT_PLAN_ONLY_MODEL_CALL_BLOCKED,
    EXIT_PLAN_ONLY_PLAN_BUILD_FAILED,
    EXIT_PLAN_ONLY_PLAN_CHECK_FAILED,
    EXIT_PLAN_ONLY_SETUP_FAILED,
)
from apps_rg.runtime.plan_only.mode import (
    PLAN_ONLY_ENV,
    PlanOnlyStop,
    STATUS_MODEL_CALL_BLOCKED,
    STATUS_PLAN_BUILD_FAIL,
    STATUS_PLAN_CHECK_FAIL,
    STATUS_PLAN_CHECK_PASS,
    STATUS_SETUP_FAIL,
    plan_only_runs_root,
)
from apps_rg.runtime.plan_only.model_call_tripwire import (
    KIND_NETWORK,
    PHASE_APPS_RG,
    PHASE_RESEARCH,
    POLICY_BLOCK_ALL,
    POLICY_BLOCK_OUTSIDE_RESEARCH,
    ModelCallBlocked,
    ModelCallTripwire,
    model_calls,
)

PLAN_ONLY_RECEIPT_FILENAME = "plan_only_receipt.json"
PLAN_ONLY_RECEIPT_SCHEMA = "apps_rg.plan_only_receipt.v1"
STOPPED_BEFORE = "career thesis alignment and every section lane: no drafting call, no judge call"

EXIT_CODE_BY_STATUS: Mapping[str, int] = {
    STATUS_PLAN_CHECK_PASS: EXIT_E2E_PASS,
    STATUS_PLAN_CHECK_FAIL: EXIT_PLAN_ONLY_PLAN_CHECK_FAILED,
    STATUS_PLAN_BUILD_FAIL: EXIT_PLAN_ONLY_PLAN_BUILD_FAILED,
    STATUS_SETUP_FAIL: EXIT_PLAN_ONLY_SETUP_FAILED,
    STATUS_MODEL_CALL_BLOCKED: EXIT_PLAN_ONLY_MODEL_CALL_BLOCKED,
}
_SETUP_RESULT_KEYS = (
    "exit_status",
    "execution_status",
    "fault",
    "x3_disposition",
    "research_delegation_outcome",
    "r5_reason_code",
    "completion_status",
    "detail",
)


def allocate_plan_only_run_dir(repo_root: Path, explicit: str = "") -> Path:
    """A fresh run directory under the plan-only root (an explicit one must be inside it and empty)."""
    root = plan_only_runs_root(repo_root).resolve()
    if str(explicit or "").strip():
        candidate = Path(explicit).expanduser().resolve()
        try:
            candidate.relative_to(root)
        except ValueError as exc:
            raise ValueError(f"a plan-only run directory must be under {root}; got {candidate}") from exc
        if candidate.exists() and any(candidate.iterdir()):
            raise ValueError(f"a plan-only run directory must be new or empty: {candidate}")
        return candidate
    return root / f"full_resume_{uuid.uuid4().hex[:12]}"


def _setup_detail(result: Mapping[str, Any], run_dir: Path) -> dict[str, Any]:
    detail = {key: result.get(key) for key in _SETUP_RESULT_KEYS if result.get(key) not in (None, "")}
    route = result.get("route_decision")
    if isinstance(route, Mapping) and route.get("research_failure"):
        detail["research_failure"] = route.get("research_failure")
    response = run_dir / "research_bridge_response.json"
    if response.is_file():
        try:
            data = json.loads(response.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            data = {}
        if isinstance(data, Mapping) and data.get("outcome") != "ResumeBriefingReady":
            detail["research_bridge_response"] = {
                key: data.get(key) for key in ("outcome", "r5_reason_code", "detail") if key in data
            }
    usability = run_dir / "modular_r4" / "resume_graph_allocation" / "research_brief_usability_receipt.json"
    if usability.is_file():
        detail["research_brief_usability_receipt"] = str(usability)
    return detail


def _brief_state(run_dir: Path) -> dict[str, Any]:
    from apps_rg.integrations.frozen_research_brief import research_brief_state_for_run_dir

    return research_brief_state_for_run_dir(run_dir)


def build_plan_only_receipt(
    *,
    args: argparse.Namespace,
    run_dir: Path,
    stop: Mapping[str, Any] | None,
    result: Mapping[str, Any] | None,
    error: str,
    ledger: Mapping[str, Any],
    wall_time_seconds: float,
    brief_state: Mapping[str, Any],
) -> dict[str, Any]:
    """The plan-only outcome: status, exit code, plan, check, brief and the model-call ledger."""
    if int(ledger.get("blocked_total") or 0) > 0:
        status = STATUS_MODEL_CALL_BLOCKED
    elif stop is not None:
        status = str(stop.get("status") or STATUS_SETUP_FAIL)
    else:
        status = STATUS_SETUP_FAIL
    if status not in EXIT_CODE_BY_STATUS:
        status = STATUS_SETUP_FAIL
    stop = dict(stop or {})
    setup: dict[str, Any] = {}
    if stop.get("status") == STATUS_SETUP_FAIL:
        setup = {"stage": stop.get("setup_stage") or "", "error": stop.get("error") or ""}
    elif stop.get("status") is None:
        setup = {"stage": "before_planning", "error": error}
        if result is not None:
            setup.update(_setup_detail(result, run_dir))
    research_calls = model_calls(ledger, phase=PHASE_RESEARCH)
    apps_rg_calls = model_calls(ledger, phase=PHASE_APPS_RG)
    research_counts = (ledger.get("counts_by_phase") or {}).get(PHASE_RESEARCH) or {}
    return {
        "schema_version": PLAN_ONLY_RECEIPT_SCHEMA,
        "status": status,
        "exit_code": EXIT_CODE_BY_STATUS[status],
        "run_dir": str(run_dir),
        "target_company": str(getattr(args, "target_company", "") or ""),
        "target_role": str(getattr(args, "target_role", "") or ""),
        "jd": str(getattr(args, "jd", "") or ""),
        "briefing": str(getattr(args, "briefing", "") or ""),
        "stopped_before": STOPPED_BEFORE,
        "plan": {
            "allocation_plan_digest": str(stop.get("allocation_plan_digest") or ""),
            "allocation_dir": str(stop.get("allocation_dir") or ""),
            "plan_check_receipt_path": str(stop.get("plan_check_receipt_path") or ""),
            "plan_check_verdict": str(stop.get("plan_check_verdict") or ""),
            "failing_gate_ids": list(stop.get("failing_gate_ids") or []),
            "failures": list(stop.get("failures") or []),
            "build_error": str(stop.get("error") or "") if stop.get("status") == STATUS_PLAN_BUILD_FAIL else "",
            "allocation_error_receipt": stop.get("allocation_error_receipt") or {},
        },
        "setup": setup,
        "research_brief": dict(brief_state),
        "model_calls": {
            "policy": ledger.get("policy"),
            "research_stage": len(research_calls),
            # Web fetches of the research stage (a reused frozen brief makes none).
            "research_stage_network": int(research_counts.get(KIND_NETWORK) or 0),
            "before_check_outside_research": len(apps_rg_calls),
            "blocked": int(ledger.get("blocked_total") or 0),
        },
        "model_call_ledger": dict(ledger),
        "wall_time_seconds": round(float(wall_time_seconds), 3),
    }


def _summary_lines(receipt: Mapping[str, Any]) -> list[str]:
    plan = receipt.get("plan") or {}
    brief = receipt.get("research_brief") or {}
    calls = receipt.get("model_calls") or {}
    lines = [
        f"[resume_engine] plan-only: {receipt['status']} (exit {receipt['exit_code']}) "
        f"in {receipt['wall_time_seconds']:.1f}s",
        f"[resume_engine] plan digest: {plan.get('allocation_plan_digest') or '-'}; "
        f"check: {plan.get('plan_check_verdict') or '-'}",
    ]
    for row in plan.get("failures") or []:
        reasons = "; ".join(str(item) for item in (row.get("reasons") or [])[:2])
        lines.append(
            f"[resume_engine]   FAIL {row.get('stage')}/{row.get('section')} "
            f"[{', '.join(row.get('gate_ids') or [])}] {reasons}"
        )
    if plan.get("build_error"):
        lines.append(f"[resume_engine]   plan build error: {plan['build_error']}")
    if receipt.get("setup"):
        lines.append(f"[resume_engine]   setup: {json.dumps(receipt['setup'], sort_keys=True)[:600]}")
    lines.append(
        f"[resume_engine] research brief: {brief.get('status') or '-'} key={brief.get('key') or '-'} "
        f"reused={brief.get('reused')} judges_skipped={bool(brief.get('judges_skipped'))}"
    )
    if brief.get("provenance_note"):
        lines.append(f"[resume_engine]   {brief['provenance_note']}")
    lines.append(
        f"[resume_engine] model calls: research stage {calls.get('research_stage')}, "
        f"outside research {calls.get('before_check_outside_research')}, blocked {calls.get('blocked')}; "
        f"research stage network connections {calls.get('research_stage_network')}"
    )
    lines.append(f"[resume_engine] receipt: {Path(receipt['run_dir']) / PLAN_ONLY_RECEIPT_FILENAME}")
    return lines


def run_plan_only(args: argparse.Namespace, *, prog: str = "python -m resume_engine") -> int:
    """Run one plan-only run and return its exit status (see the module docstring)."""
    from apps_rg.__main__ import _dispatch_product_from_cli
    from apps_rg.runtime.env_bootstrap import temporary_env_override
    from apps_rg.runtime.runtime_proof_layout import find_repo_root

    started = time.perf_counter()
    try:
        run_dir = allocate_plan_only_run_dir(find_repo_root(), str(getattr(args, "artifact_dir", "") or ""))
    except ValueError as exc:
        sys.stderr.write(f"[{prog}] plan-only refused: {exc}\n")
        return EXIT_PLAN_ONLY_SETUP_FAILED
    args.artifact_dir = str(run_dir)
    # A whole-run cache hit would skip the pipeline, so a plan-only run is always fresh.
    args.no_cache = True
    policy = POLICY_BLOCK_ALL if getattr(args, "forbid_model_calls", False) else POLICY_BLOCK_OUTSIDE_RESEARCH
    sys.stderr.write(f"[resume_engine] plan-only run (model-call policy: {policy}) -> {run_dir}\n")
    stop: dict[str, Any] | None = None
    result: dict[str, Any] | None = None
    error = ""
    tripwire = ModelCallTripwire(policy=policy)
    with temporary_env_override({PLAN_ONLY_ENV: "1"}):
        with tripwire:
            try:
                result = _dispatch_product_from_cli(args)
            except PlanOnlyStop as exc:
                stop = exc.outcome
            except ModelCallBlocked as exc:
                error = f"{type(exc).__name__}: {exc}"
            except Exception as exc:  # guardian: allow-broad-exception -- a plan-only run reports any pre-planning crash as a setup failure receipt instead of a traceback
                error = f"{type(exc).__name__}: {exc}"
    brief_state = _brief_state(run_dir) if run_dir.is_dir() else {"status": "NO_RUN_DIR"}
    receipt = build_plan_only_receipt(
        args=args,
        run_dir=run_dir,
        stop=stop,
        result=result,
        error=error,
        ledger=tripwire.ledger(),
        wall_time_seconds=time.perf_counter() - started,
        brief_state=brief_state,
    )
    run_dir.mkdir(parents=True, exist_ok=True)
    (run_dir / PLAN_ONLY_RECEIPT_FILENAME).write_text(
        json.dumps(receipt, ensure_ascii=False, indent=2, default=str) + "\n", encoding="utf-8"
    )
    if getattr(args, "json", False):
        print(json.dumps(receipt, indent=2, sort_keys=True, default=str))
    else:
        for line in _summary_lines(receipt):
            print(line)
    return int(receipt["exit_code"])


__all__ = [
    "EXIT_CODE_BY_STATUS",
    "PLAN_ONLY_RECEIPT_FILENAME",
    "PLAN_ONLY_RECEIPT_SCHEMA",
    "allocate_plan_only_run_dir",
    "build_plan_only_receipt",
    "run_plan_only",
]
