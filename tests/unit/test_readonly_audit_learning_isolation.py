"""Read-only audit and smoke runs must never write into the real learning ledger."""
from __future__ import annotations

import hashlib
import os
from pathlib import Path

import pytest

import ops_scripts.run_e2e_authoritative_smoke as smoke
import tools.e2e_functionality_auditor as auditor
from agents.observability.eval_flywheel import DEFAULT_LEARNING_DIR, DEFAULT_TRIAGE_ROOT, EvalFlywheelEngine
from agents.observability.flywheel_sync_hook import sync_flywheel_after_run
from agents.observability.trace_collector import RunTraceCollector, build_run_trace
from agents.orchestration.learning_store import FeedbackLearningStore
from infrastructure.config.env_loader import LEARNING_RUNTIME_ROOT_ENV

REPO_ROOT = Path(__file__).resolve().parents[2]
REAL_LEARNING_DIR = REPO_ROOT / "artifacts" / "learning"


def _store_fingerprint(store_dir: Path) -> dict[str, str]:
    """SHA-256 of every file in a learning store, keyed by relative path."""
    if not store_dir.is_dir():
        return {}
    return {
        p.relative_to(store_dir).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
        for p in sorted(store_dir.rglob("*"))
        if p.is_file()
    }


def test_default_learning_writers_follow_the_isolated_root(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Every writer that defaults to artifacts/learning lands in the redirected directory instead."""
    isolated = tmp_path / "isolated_learning"
    monkeypatch.setenv(LEARNING_RUNTIME_ROOT_ENV, str(isolated))
    monkeypatch.delenv("AGENTS_LEARNING_STORE_PATH", raising=False)

    collector = RunTraceCollector()
    assert collector.traces_path == isolated.resolve() / "run_traces.jsonl"
    assert collector.cursor_path == isolated.resolve() / "run_traces_cursor.json"

    engine = EvalFlywheelEngine()
    for path in (
        engine.learning_db_path,
        engine.trajectory_store_path,
        engine.calibration_history_path,
        engine.graduation_state_path,
        engine.triage_root,
    ):
        assert path.is_relative_to(isolated.resolve()), path

    store = FeedbackLearningStore()
    try:
        assert store.db_path == isolated.resolve() / "feedback_learning.sqlite"
    finally:
        store.close()

    # The same demo-shaped PASS row the outreach stage emits, then the post-run sync that grades it.
    collector.emit(
        build_run_trace(
            app_id="apps_lic",
            run_id="run_readonly_probe",
            session_id="run_readonly_probe",
            terminal_status="PASS",
            raw_input={"company": "Probe", "role": "Probe", "offline_smoke": True},
            gate_outcomes={"x2_gates": {"validation_passed": True}},
            telemetry={"latency_ms": 10.0},
        )
    )
    summary = sync_flywheel_after_run(force_in_pytest=True)
    assert summary is not None
    assert summary["new_traces_drained"] == 1
    assert (isolated / "online_eval_ledger.jsonl").is_file()
    assert (isolated / "remediation_queue.sqlite").is_file()


def test_writers_keep_the_real_defaults_without_the_override(monkeypatch: pytest.MonkeyPatch) -> None:
    """Normal (non read-only) runs still resolve to the repository learning ledger."""
    monkeypatch.delenv(LEARNING_RUNTIME_ROOT_ENV, raising=False)
    assert RunTraceCollector().traces_path == REPO_ROOT / "artifacts" / "learning" / "run_traces.jsonl"
    engine = EvalFlywheelEngine()
    assert engine.calibration_history_path.parent == DEFAULT_LEARNING_DIR
    assert engine.triage_root == DEFAULT_TRIAGE_ROOT


def test_auditor_read_only_redirects_learning_writes_for_the_whole_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """--read-only points the audit (and the children that inherit its environment) at a temp store."""
    seen: dict[str, str | None] = {}

    def _record_environment(root: Path, *, read_only: bool) -> dict[str, object]:
        seen["root"] = os.environ.get(LEARNING_RUNTIME_ROOT_ENV)
        seen["store_path"] = os.environ.get("AGENTS_LEARNING_STORE_PATH")
        return {"read_only": read_only}

    monkeypatch.setenv("AGENTS_LEARNING_STORE_PATH", str(REAL_LEARNING_DIR / "feedback_learning.sqlite"))
    monkeypatch.delenv(LEARNING_RUNTIME_ROOT_ENV, raising=False)
    monkeypatch.setattr(auditor, "_run_audit_pillars", _record_environment)

    assert auditor.run_e2e_functionality_audit(tmp_path, read_only=True) == {"read_only": True}
    isolated = Path(str(seen["root"]))
    assert seen["root"] and not isolated.is_relative_to(REPO_ROOT)
    assert seen["store_path"] is None
    assert not isolated.exists(), "the throwaway learning store must be removed after the audit"
    assert os.environ.get(LEARNING_RUNTIME_ROOT_ENV) is None

    assert auditor.run_e2e_functionality_audit(tmp_path, read_only=False) == {"read_only": False}
    assert seen["root"] is None


def test_read_only_demo_run_leaves_the_real_learning_store_byte_identical(monkeypatch: pytest.MonkeyPatch) -> None:
    """The real `agents e2e --demo` child used by --read-only must not touch artifacts/learning."""
    # The child must behave as it does outside pytest, where its post-run learning hooks are live.
    monkeypatch.delenv("PYTEST_CURRENT_TEST", raising=False)
    monkeypatch.delenv("AGENTS_TRACE_IN_PYTEST", raising=False)
    monkeypatch.delenv(LEARNING_RUNTIME_ROOT_ENV, raising=False)

    before = _store_fingerprint(REAL_LEARNING_DIR)
    rc = smoke.run_smoke(
        skip_resume=True,
        read_only=True,
        repo_root=REPO_ROOT,
        verify_deterministic_resume=False,
        quiet=True,
    )
    after = _store_fingerprint(REAL_LEARNING_DIR)

    assert rc == 0
    assert after == before
