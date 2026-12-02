"""Regression tests for SqliteFindingsQueueStore thin-bridge delegation to eval-flywheel."""
from __future__ import annotations

from pathlib import Path

from agents.persistence.sqlite.findings_queue_store import SqliteFindingsQueueStore
from apps_eval._core_governance_bridge import (
    classify_hitl_semantics,
    compute_native_flywheel_scorecard,
    evaluate_hitl_confidence_calibration,
    sync_all_inbound_return_loops,
)


def test_findings_queue_store_thin_bridge_and_scorecard(tmp_path: Path) -> None:
    store = SqliteFindingsQueueStore(tmp_path / "remediation_queue.sqlite")
    rec = store.upsert_finding(
        source_surface="agent_trace",
        app_id="apps_eval",
        failed_gate_signature="schema_mismatch",
        root_cause_bucket="trace_schema",
        owner_subsystem="eval_flywheel",
        track="TRACK_2_CODE_FIX",
        priority="P1",
        title="Schema drift in trace output",
        summary="Detected missing field in agent trace.",
        recommended_action="Align trace schema.",
        target_files=["apps_eval/_core_governance_bridge.py"],
        sample_trace_ids=["trc-001"],
    )
    assert rec.finding_id.startswith("find-")
    assert rec.target_files == ["apps_eval/_core_governance_bridge.py"]
    assert len(store.list_findings()) == 1
    store.close()

    assert classify_hitl_semantics("pr_merge_authorization") == "APPROVAL"
    assert classify_hitl_semantics("entity_resolution") == "GROUND_TRUTH"
    cal = evaluate_hitl_confidence_calibration([
        {"category": "pr_merge_authorization", "outcome_type": "OVERRIDDEN", "top_confidence": 0.9},
        {"category": "entity_resolution", "outcome_type": "APPROVED", "top_confidence": 0.8},
    ])
    assert cal["scored_decisions"] == 1
    assert cal["excluded_approval_decisions"] == 1

    sc = compute_native_flywheel_scorecard(tmp_path)
    assert sc["status"] == "PASS" and "hc_fdr" in sc["metrics"]
    loops = sync_all_inbound_return_loops(tmp_path, tmp_path)
    assert isinstance(loops, dict)
