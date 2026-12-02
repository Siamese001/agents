"""Adversarial regression tests for runtime orchestration and research handoff loopholes (LH-13..LH-18)."""

from __future__ import annotations

import threading
import time
from pathlib import Path

from agents.orchestration.engine import FeedbackController, WorkflowExecutionEngine
from agents.orchestration.primitives import OrchestrationPrimitive, WorkflowStatus, WorkflowStep
from agents.orchestration.state_contracts import RecoveryBudget
from tools.agent_runtime_auditor import run_agent_runtime_audit
from tools.apps_research_auditor import run_apps_research_audit
from tools.loophole_redteam_auditor import (
    audit_repository_loopholes,
    scan_r1_mock_and_canned_fallbacks,
    scan_r4_agent_prompt_and_gate_bypasses,
)

REPO_ROOT = Path(__file__).resolve().parents[2]


def test_live_repo_passes_redteam_runtime_and_research_auditors() -> None:
    """Live repository triggers 0 LH-01..LH-18 loopholes and passes all runtime/research auditor pillars."""
    redteam = audit_repository_loopholes(REPO_ROOT)
    assert redteam["status"] == "PASS", f"Unexpected loopholes: {redteam['findings']}"
    assert redteam["total_findings"] == 0

    rt = run_agent_runtime_audit(REPO_ROOT)
    assert rt["status"] == "PASS", rt["gaps"]

    res = run_apps_research_audit(REPO_ROOT, read_only=True)
    assert res["status"] == "PASS", res["gaps"]


def test_lh13_through_lh18_caught_in_isolation(tmp_path: Path) -> None:
    """Each new loophole archetype LH-13..LH-18 fails closed in isolation."""
    # LH-13: IS_STUB = True in production module
    stub_file = tmp_path / "apps_research" / "engines" / "judges" / "bad_stub.py"
    stub_file.parent.mkdir(parents=True)
    stub_file.write_text("class S:\n    IS_STUB = True\n", encoding="utf-8")
    assert any(f.loophole_id == "LH-13" for f in scan_r1_mock_and_canned_fallbacks(tmp_path))

    # LH-16: Static brief sidecar forging OBSERVED_PROVIDER_RESPONSE
    forged = tmp_path / "outreach_engine" / "src" / "apps_lic" / "integrations" / "boundary_policy_pkg" / "briefs.py"
    forged.parent.mkdir(parents=True)
    forged.write_text(
        'def build_static_asset_sidecar():\n    return {"generation_model_observation_status": "OBSERVED_PROVIDER_RESPONSE"}\n',
        encoding="utf-8",
    )
    assert any(f.loophole_id == "LH-16" for f in scan_r1_mock_and_canned_fallbacks(tmp_path))

    # LH-14, LH-15, LH-17, LH-18 via scan_r4
    (tmp_path / "agents" / "orchestration").mkdir(parents=True)
    (tmp_path / "agents" / "orchestration" / "engine.py").write_text(
        "class WorkflowExecutionEngine:\n    def execute_plan(self, steps):\n        return [s.handler({}) for s in steps]\n",
        encoding="utf-8",
    )
    (tmp_path / "agents" / "_cli_helpers.py").write_text(
        'def add(p):\n    p.add_argument("--research-status", default="disabled")\n',
        encoding="utf-8",
    )
    (tmp_path / "infrastructure").mkdir(parents=True)
    (tmp_path / "infrastructure" / "live_execution.py").write_text(
        'def ok(key, model_pin):\n    return len(key.strip()) >= 10 and ("argon" == model_pin or "api.openai.com/v1/models" in key)\n',
        encoding="utf-8",
    )
    pers = tmp_path / "outreach_engine" / "src" / "apps_lic" / "integrations" / "research_bridge_pkg" / "persistence.py"
    pers.parent.mkdir(parents=True)
    pers.write_text(
        "def build_hermetic_fallback_result():\n    return ResearchResult(is_blocked=False)\n",
        encoding="utf-8",
    )

    r4_ids = {f.loophole_id for f in scan_r4_agent_prompt_and_gate_bypasses(tmp_path)}
    assert {"LH-14", "LH-15", "LH-17", "LH-18"}.issubset(r4_ids)


def test_runtime_engine_dag_cooperative_timeout_cancels_cleanly(tmp_path: Path) -> None:
    """Timeout cooperates via _cancel_event without leaving leaked active worker threads."""
    released = threading.Event()

    def cooperative_step(ctx: dict) -> dict:
        cancel_ev = ctx["_cancel_event"]
        while not cancel_ev.wait(0.01):
            pass
        released.set()
        return {"cancelled": True}

    engine = WorkflowExecutionEngine(
        artifact_dir=tmp_path / "wf",
        workflow_id="wf-cancel-probe",
        budget=RecoveryBudget(max_transport_retries=0),
    )
    report = engine.execute_plan(
        [
            WorkflowStep(
                step_id="slow",
                primitive=OrchestrationPrimitive.SEQUENCE,
                handler=cooperative_step,
                timeout=0.05,
            )
        ]
    )
    assert report.final_status == WorkflowStatus.FAILED
    deadline = time.monotonic() + 1.0
    while not released.is_set() and time.monotonic() < deadline:
        time.sleep(0.01)
    assert released.is_set()
    fb = FeedbackController(default_budget=RecoveryBudget(max_transport_retries=1))
    assert fb.default_budget.max_transport_retries == 1
