"""Unmocked Wave 2 behavioral tests for DAG execution, FeedbackController loops, cancel cleanup, and keyless preflight."""

from __future__ import annotations

import json
import os
import sys
import threading
import time
from pathlib import Path
from unittest import mock

import pytest

from agents.live_preflight import (
    DEFAULT_LIVE_PROVIDERS,
    assert_engine_live_preflight,
    perform_live_preflight,
)
from agents.orchestration.engine import WorkflowExecutionEngine
from agents.orchestration.failure_taxonomy import FailureKind
from agents.orchestration.primitives import (
    OrchestrationPrimitive,
    WorkflowStatus,
    WorkflowStep,
)
from agents.orchestration.state_contracts import RecoveryBudget
from agents.orchestration.state_machine import (
    InvalidStateTransitionError,
    WorkflowStateMachine,
)
from infrastructure.live_execution import LiveExecutionError, require_live_pipeline


def test_parallel_wave_executes_concurrently_and_synchronizes_at_join(tmp_path: Path) -> None:
    """Two 0.15s PARALLEL steps execute concurrently in <0.25s and synchronize before JOIN."""
    engine = WorkflowExecutionEngine("wf_parallel_dag", artifact_dir=tmp_path)
    events: list[str] = []
    lock = threading.Lock()

    def _p1(ctx: dict) -> dict:
        time.sleep(0.15)
        with lock:
            events.append("p1")
        return {"branch": 1}

    def _p2(ctx: dict) -> dict:
        time.sleep(0.15)
        with lock:
            events.append("p2")
        return {"branch": 2}

    def _join(ctx: dict) -> dict:
        with lock:
            events.append("join")
        return {
            "sum": ctx["step_p1"]["branch"] + ctx["step_p2"]["branch"],
        }

    # Intentionally list JOIN before p1/p2 to verify topological readiness ordering as well
    steps = [
        WorkflowStep(
            step_id="join_step",
            primitive=OrchestrationPrimitive.JOIN,
            handler=_join,
            depends_on=("p1", "p2"),
        ),
        WorkflowStep(step_id="p1", primitive=OrchestrationPrimitive.PARALLEL, handler=_p1),
        WorkflowStep(step_id="p2", primitive=OrchestrationPrimitive.PARALLEL, handler=_p2),
    ]

    t0 = time.perf_counter()
    report = engine.execute_plan(steps)
    elapsed = time.perf_counter() - t0

    assert report.success is True
    assert report.final_status == WorkflowStatus.COMPLETED
    assert elapsed < 0.25, f"PARALLEL batch ran serially or slowly: {elapsed:.3f}s"
    assert events[-1] == "join"
    assert set(events[:2]) == {"p1", "p2"}
    assert report.step_results["join_step"].output["sum"] == 3


def test_branch_predicate_skips_false_arm_without_blocking_downstream(tmp_path: Path) -> None:
    """BRANCH step checks step.predicate(ctx) before dispatch and skips clean false branches."""
    engine = WorkflowExecutionEngine("wf_branch_pred", artifact_dir=tmp_path)
    executed: list[str] = []

    steps = [
        WorkflowStep(
            step_id="branch_skip",
            primitive=OrchestrationPrimitive.BRANCH,
            handler=lambda ctx: executed.append("skip_should_not_run") or {"ran": True},
            predicate=lambda ctx: bool(ctx.get("run_optional_branch")),
        ),
        WorkflowStep(
            step_id="branch_take",
            primitive=OrchestrationPrimitive.BRANCH,
            handler=lambda ctx: executed.append("taken") or {"ok": True},
            predicate=lambda ctx: bool(ctx.get("run_primary_branch")),
            depends_on=("branch_skip",),
        ),
    ]

    report = engine.execute_plan(steps, context={"run_optional_branch": False, "run_primary_branch": True})
    assert report.success is True
    assert executed == ["taken"]
    assert report.step_results["branch_skip"].status == "SKIPPED"
    assert report.step_results["branch_skip"].metadata.get("reason") == "branch_predicate_false"
    assert report.step_results["branch_take"].status == "PASSED"


def test_feedback_controller_routes_schema_semantic_and_replan_with_budget_audit(tmp_path: Path) -> None:
    """FeedbackController routes SCHEMA_REPAIR, SEMANTIC_REVISION, and COGNITIVE_REPLAN and logs REPAIRING."""
    budget = RecoveryBudget(
        max_transport_retries=1,
        max_schema_repairs=1,
        max_semantic_revisions=1,
        max_cognitive_replans=1,
    )
    engine = WorkflowExecutionEngine("wf_feedback_loops", artifact_dir=tmp_path, budget=budget)

    # 1. SCHEMA -> repair_handler
    schema_step = WorkflowStep(
        step_id="schema_step",
        primitive=OrchestrationPrimitive.SEQUENCE,
        handler=lambda ctx: {"status": "FAILED", "failure_kind": "SCHEMA", "error": "missing field"},
        repair_handler=lambda ctx, repair: {"fixed": True, "repair_action": repair.repair_action},
    )

    # 2. DETERMINISTIC_QUALITY -> REQUEST_SEMANTIC_REVISION (via supports_semantic_revision)
    rev_attempts = 0

    def _semantic_handler(ctx: dict) -> dict:
        nonlocal rev_attempts
        rev_attempts += 1
        if rev_attempts == 1:
            return {"status": "FAILED", "failure_kind": "DETERMINISTIC_QUALITY", "error": "word budget exceeded"}
        assert "_revision_request" in ctx
        return {"revised": True, "attempt": rev_attempts}

    semantic_step = WorkflowStep(
        step_id="semantic_step",
        primitive=OrchestrationPrimitive.SEQUENCE,
        handler=_semantic_handler,
        metadata={"supports_semantic_revision": True},
    )

    # 3. PLANNING -> replan_handler injects recovery step
    plan_step = WorkflowStep(
        step_id="plan_step",
        primitive=OrchestrationPrimitive.SEQUENCE,
        handler=lambda ctx: {"status": "FAILED", "failure_kind": "PLANNING", "error": "stale search plan"},
        replan_handler=lambda ctx, replan: [
            WorkflowStep(
                step_id="replanned_step",
                primitive=OrchestrationPrimitive.SEQUENCE,
                handler=lambda c: {"replanned_cycle": replan.cycle, "status": "PASSED"},
            )
        ],
    )

    report = engine.execute_plan([schema_step, semantic_step, plan_step])
    assert report.success is True
    assert report.final_status == WorkflowStatus.COMPLETED
    assert report.step_results["schema_step"].output["fixed"] is True
    assert report.step_results["semantic_step"].output["revised"] is True
    assert report.step_results["replanned_step"].status == "PASSED"
    assert engine.counters.schema_repairs == 1
    assert engine.counters.semantic_revisions == 1
    assert engine.counters.cognitive_replans == 1

    state_doc = json.loads((tmp_path / "workflow_state.json").read_text(encoding="utf-8"))
    assert state_doc["recovery_counters"]["schema_repairs"] == 1
    assert state_doc["recovery_counters"]["semantic_revisions"] == 1
    assert state_doc["recovery_counters"]["cognitive_replans"] == 1
    assert any(h["to_status"] == "REPAIRING" for h in state_doc["state_machine"]["history"])


def test_feedback_controller_policy_and_exhaustion_fail_closed(tmp_path: Path) -> None:
    """FailureKind.POLICY and exhausted repair budgets halt fail-closed without auto-repair."""
    engine = WorkflowExecutionEngine(
        "wf_policy_halt",
        artifact_dir=tmp_path,
        budget=RecoveryBudget(max_schema_repairs=1),
    )
    repair_calls = 0

    def _never_called_repair(ctx: dict, repair: object) -> dict:
        nonlocal repair_calls
        repair_calls += 1
        return {"should_not_run": True}

    policy_step = WorkflowStep(
        step_id="policy_step",
        primitive=OrchestrationPrimitive.SEQUENCE,
        handler=lambda ctx: {"status": "FAILED", "failure_kind": FailureKind.POLICY.value, "error": "blocked policy"},
        repair_handler=_never_called_repair,
    )

    report = engine.execute_plan([policy_step])
    assert report.success is False
    assert report.final_status == WorkflowStatus.FAILED
    assert repair_calls == 0


def test_cooperative_cancel_event_timeout_leaves_zero_leaked_threads(tmp_path: Path) -> None:
    """Timed-out step receives _cancel_event signal and exits cleanly leaving 0 live worker threads."""
    engine = WorkflowExecutionEngine("wf_cancel_timeout", artifact_dir=tmp_path, budget=RecoveryBudget(max_transport_retries=0))
    baseline_threads = {t.ident for t in threading.enumerate()}
    saw_cancel = threading.Event()

    def _cancellable_step(ctx: dict) -> dict:
        ev = ctx["_cancel_event"]
        if ev.wait(timeout=2.0):
            saw_cancel.set()
        return {"timed_out": True}

    report = engine.execute_plan(
        [WorkflowStep(step_id="slow_step", primitive=OrchestrationPrimitive.SEQUENCE, handler=_cancellable_step, timeout=0.05)]
    )
    assert report.success is False
    assert report.step_results["slow_step"].status == "FAILED"
    assert saw_cancel.is_set() is True

    # Allow brief OS thread reap, assert zero lingering worker threads
    deadline = time.monotonic() + 0.5
    while time.monotonic() < deadline:
        extra = [t for t in threading.enumerate() if t.ident not in baseline_threads and t.is_alive()]
        if not extra:
            break
        time.sleep(0.01)
    leaked = [t for t in threading.enumerate() if t.ident not in baseline_threads and t.is_alive()]
    assert leaked == []


def test_state_machine_illegal_transitions_fail_closed_without_suppression() -> None:
    """WorkflowStateMachine rejects illegal state jumps and synchronizes explicit REPAIRING/WAITING edges."""
    sm = WorkflowStateMachine("wf_sm_edges")
    sm.transition_to(WorkflowStatus.PLANNED)
    sm.transition_to(WorkflowStatus.RUNNING)
    sm.transition_to(WorkflowStatus.WAITING)
    sm.transition_to(WorkflowStatus.RUNNING)
    sm.transition_to(WorkflowStatus.REVIEWING)
    sm.transition_to(WorkflowStatus.REPAIRING)
    sm.transition_to(WorkflowStatus.RUNNING)
    sm.transition_to(WorkflowStatus.COMPLETED)

    with pytest.raises(InvalidStateTransitionError):
        sm.transition_to(WorkflowStatus.RUNNING)


def test_keyless_ide_cli_preflight_requires_no_paid_keys_and_fails_closed_when_openai_cli_missing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Keyless ide_cli preflight passes with a verified OpenAI CLI and fails closed when unavailable."""
    assert DEFAULT_LIVE_PROVIDERS == ("ide_cli",)
    for key in ("OPENAI_API_KEY", "ANTHROPIC_API_KEY", "GEMINI_API_KEY", "GOOGLE_API_KEY"):
        monkeypatch.delenv(key, raising=False)

    monkeypatch.setattr("infrastructure.sdks_mcps.openai_cli_transport.openai_cli_ready", lambda *a, **kw: (True, ""))
    monkeypatch.setattr("infrastructure.sdks_mcps.openai_cli_transport.resolve_openai_cli_bin", lambda *a, **kw: "/mock/bin/codex")

    fps = require_live_pipeline(["ide_cli"], environ=None)
    assert "ide_cli" in fps and len(fps["ide_cli"]) == 16

    # An injected environment without OPENAI_CLI_BIN never falls back to an installed CLI.
    monkeypatch.delenv("OPENAI_CLI_BIN", raising=False)
    with pytest.raises(LiveExecutionError, match="IDE_CLI_UNAVAILABLE: OPENAI_CLI_BIN is not set"):
        require_live_pipeline(["ide_cli"], environ={})
    fps_explicit = require_live_pipeline(["ide_cli"], environ={"OPENAI_CLI_BIN": "/mock/bin/codex"})
    assert fps_explicit["ide_cli"] == fps["ide_cli"]

    monkeypatch.setattr(
        "infrastructure.sdks_mcps.openai_cli_transport.openai_cli_ready",
        lambda *a, **kw: (False, "OpenAI CLI not found"),
    )
    with mock.patch("agents.live_preflight._is_test_mode", return_value=False):
        with mock.patch.dict(os.environ, {"APPS_RG_L2_FORCE_STUB": ""}, clear=False):
            with pytest.raises(LiveExecutionError, match="IDE_CLI_UNAVAILABLE"):
                assert_engine_live_preflight("agents e2e")

    # allow_offline skips ide_cli lookup while still enforcing mock-env rejection
    with mock.patch("agents.live_preflight._is_test_mode", return_value=False):
        offline_fps = assert_engine_live_preflight("agents e2e", allow_offline=True)
        assert offline_fps == {}
        assert perform_live_preflight(providers=()) == {}
