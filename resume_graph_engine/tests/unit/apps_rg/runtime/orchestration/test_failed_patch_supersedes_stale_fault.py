"""apps-test-model: LAW. A completed-but-failed patch run supersedes the pre-patch fault.

When the recovery agent re-dispatches failing lanes and the patch runs every lane to
authorization but fails final assembly, the root receipts must report that real outcome,
not the first pass's lane fault (PHASE1_NO_RUN_DIR for lanes the patch then re-ran).
"""
from __future__ import annotations

import json
from pathlib import Path

from apps_rg.runtime.orchestration.ResumeRunRecoveryAgent import patch_failure_outcome
from apps_rg.runtime.orchestration.patch_product_closeout import refresh_root_spine_bundle_after_patch

_STALE = "RuntimeError:FAILED_MODULAR_R4: failure='fatal_lane_recipe_policy:competencies:PHASE1_NO_RUN_DIR'"


def _run_dir(tmp_path: Path, receipt: dict | None) -> Path:
    rd = tmp_path / "full_resume_test"
    rd.mkdir()
    (rd / "x3_disposition_receipt.json").write_text(
        json.dumps({"payload": {"fault": _STALE, "x3_disposition": "X3A_DENY_REROUTE"}}), encoding="utf-8"
    )
    if receipt is not None:
        (rd / "patch_run_receipt.json").write_text(json.dumps(receipt), encoding="utf-8")
    return rd


def _payload(rd: Path, name: str) -> dict:
    return json.loads((rd / name).read_text(encoding="utf-8"))["payload"]


def test_patch_failure_outcome_reads_the_patch_receipt(tmp_path: Path) -> None:
    rd = _run_dir(tmp_path, {
        "patched_lanes": ["competencies", "executive_summary"],
        "all_lanes_authorized": True,
        "decisive_status": "FAIL",
        "failure_reason": "deterministic_assembly_gates_failed",
    })
    assert patch_failure_outcome(rd) == {
        "patched_lanes": ["competencies", "executive_summary"],
        "all_lanes_authorized": True,
        "decisive_status": "FAIL",
        "failure_reason": "deterministic_assembly_gates_failed",
    }


def test_no_patch_receipt_or_no_patched_lanes_yields_none(tmp_path: Path) -> None:
    assert patch_failure_outcome(_run_dir(tmp_path, None)) is None
    other = tmp_path / "b"
    other.mkdir()
    assert patch_failure_outcome(_run_dir(other, {"patched_lanes": []})) is None


def test_failed_patch_refresh_replaces_stale_fault_with_real_outcome(tmp_path: Path) -> None:
    rd = _run_dir(tmp_path, {
        "patched_lanes": ["competencies"],
        "all_lanes_authorized": True,
        "decisive_status": "FAIL",
        "failure_reason": "deterministic_assembly_gates_failed",
    })
    outcome = patch_failure_outcome(rd)
    refresh_root_spine_bundle_after_patch(
        rd,
        x3_disposition="X3A_DENY_REROUTE",
        blockers=[f"patch_run:{outcome['failure_reason']}"],
        decisive_reason=f"PATCH_RUN_FAIL: {outcome['failure_reason']}",
        l2_outcome=outcome,
    )
    x3 = _payload(rd, "x3_disposition_receipt.json")
    assert "PHASE1_NO_RUN_DIR" not in json.dumps(x3)
    assert x3["fault"] == "PATCH_RUN_FAIL: deterministic_assembly_gates_failed"
    l2 = _payload(rd, "l2_sealed_artifact.json")
    assert l2["status"] == "FAIL"
    assert l2["l2_result"] == {
        "all_lanes_authorized": True,
        "decisive_status": "FAIL",
        "final_resume_assembly": "FAIL",
    }


def test_successful_patch_refresh_is_unchanged(tmp_path: Path) -> None:
    rd = _run_dir(tmp_path, None)
    refresh_root_spine_bundle_after_patch(rd)
    l2 = _payload(rd, "l2_sealed_artifact.json")
    assert l2["status"] == "PASS" and l2["fault"] == ""
    assert _payload(rd, "x3_disposition_receipt.json")["fault"] == ""
