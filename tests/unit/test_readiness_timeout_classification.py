"""Readiness receipts say when a stage failed by timeout, how long it ran and how loaded the host was.

A timeout is still a failure: these tests pin the receipt fields and the classification, never a pass or a skip.
"""
from __future__ import annotations

import json
import subprocess
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from tools import bounded_execution as be
from tools import live_canary_release_auditor as canary
from tools import verify_graph_explorer_gate as gate
from tools import verify_main_readiness as vmr

PYTEST_TIMEOUT_OUT = (
    "+++++++++++++++++++++++++++++++++++ Timeout +++++++++++++++++++++++++++++++++++\n"
    "E       Failed: Timeout (>60.0s) from pytest-timeout.\n"
    "FAILED tests/unit/test_antipattern_wave6_governance_convergence.py::"
    "test_release_gate_receipt_and_manifest_generation - Failed: Timeout (>60.0s) from pytest-timeout.\n"
    "1 failed, 6 passed in 61.20s\n"
)
PYTEST_ASSERT_OUT = (
    "E       assert 'FAILED' == 'PASSED'\n"
    "FAILED tests/unit/test_antipattern_wave6_governance_convergence.py::test_lint_architecture_boundaries_clean_repo"
    " - AssertionError: assert 'FAILED' == 'PASSED'\n"
    "1 failed, 6 passed in 12.00s\n"
)
VM_TIMEOUT_TRACEBACK = (
    "subprocess.TimeoutExpired: Command '['/usr/local/bin/node', '/tmp/x/harness.js', '/tmp/x/bundle.html']' "
    "timed out after 30 seconds\n"
)


# ---------------------------------------------------------------- shared evidence helpers


def test_timeout_signatures_are_found_and_assertions_are_not_timeouts() -> None:
    assert be.find_timeout_evidence(PYTEST_TIMEOUT_OUT) == ["Timeout (>60.0s) from pytest-timeout"]
    assert be.find_timeout_evidence(VM_TIMEOUT_TRACEBACK)[0].startswith("TimeoutExpired: Command '[")
    assert be.find_timeout_evidence("vector_db_server.py timed out after 211s (rc 124)") == ["timed out after 211s"]
    assert be.find_timeout_evidence(PYTEST_ASSERT_OUT) == []
    assert be.find_timeout_evidence('{"timed_out": false, "status": "FAIL"}') == []

    assert be.classify_failure_output(PYTEST_TIMEOUT_OUT)["kind"] == "timeout"
    assert be.classify_failure_output(VM_TIMEOUT_TRACEBACK)["kind"] == "timeout"
    assert be.classify_failure_output(PYTEST_ASSERT_OUT)["kind"] == "failure"
    mixed = be.classify_failure_output(PYTEST_TIMEOUT_OUT + PYTEST_ASSERT_OUT)
    assert mixed["kind"] == "timeout_and_failure"
    assert any("test_lint_architecture_boundaries_clean_repo" in e for e in mixed["other_failure_evidence"])


def test_json_report_gaps_without_a_timeout_count_as_other_failures() -> None:
    only_timeouts = json.dumps({"status": "FAIL", "gaps": ["explorer gate (plugin) timed out after 30s"]})
    assert be.classify_failure_output(only_timeouts)["kind"] == "timeout"
    real_gap = "vector_db_server.py returned 5 JSON-RPC responses (expected 6)"
    verdict = be.classify_failure_output(json.dumps({"status": "FAIL", "gaps": ["x timed out after 30s", real_gap]}))
    assert verdict["kind"] == "timeout_and_failure"
    assert verdict["other_failure_evidence"] == [real_gap]


def test_host_load_snapshot_and_description() -> None:
    snap = be.host_load_snapshot()
    assert snap["cpu_count"] and len(snap["load_avg_1_5_15"]) == 3
    text = be.describe_host_load({"load_avg_1_5_15": [35.2, 30.1, 25.0], "cpu_count": 18})
    assert text == "load average 35.20 / 30.10 / 25.00 (1/5/15 min) on 18 CPUs"
    assert be.describe_host_load({"load_avg_1_5_15": None, "cpu_count": 18}) == "load average unavailable"


# ---------------------------------------------------------------- readiness stage records


def _fake_bounded(rc: int, timed_out: bool, stdout: str, stderr: str = "", duration: float = 61.2) -> Any:
    def run_bounded(argv: list[str], *, timeout_s: float, **_kw: Any) -> be.BoundedResult:
        return be.BoundedResult(rc, timed_out, duration, stdout, stderr, "stage")

    return run_bounded


def _stage(monkeypatch: pytest.MonkeyPatch, **kw: Any) -> tuple[bool, str, dict[str, Any]]:
    monkeypatch.delenv(be.DEADLINE_ENV, raising=False)
    monkeypatch.setattr(vmr, "run_bounded", _fake_bounded(**kw))
    return vmr._run_stage_cmd(["true"], cwd=Path.cwd(), desc="stage", timeout=900)


def test_passing_stage_records_duration_and_host_load_without_a_failure_kind(monkeypatch: pytest.MonkeyPatch) -> None:
    ok, _out, meta = _stage(monkeypatch, rc=0, timed_out=False, stdout="ok", duration=12.5)
    assert ok and meta["duration_s"] == 12.5 and meta["budget_s"] == 900
    assert set(meta["host_load"]) == {"start", "end"} and meta["host_load"]["end"]["cpu_count"]
    assert "failure_kind" not in meta and "timeout_summary" not in meta


def test_inner_pytest_timeout_is_reported_as_a_timeout_and_still_fails(monkeypatch: pytest.MonkeyPatch) -> None:
    ok, _out, meta = _stage(monkeypatch, rc=1, timed_out=False, stdout=PYTEST_TIMEOUT_OUT, duration=460.4)
    assert ok is False
    assert meta["failure_kind"] == "inner_timeout" and meta["timed_out"] is False
    assert meta["timeout_evidence"] == ["Timeout (>60.0s) from pytest-timeout"]
    summary = meta["timeout_summary"]
    assert summary.startswith("TIMEOUT (inner_timeout)") and "460.4s of its 900s budget" in summary
    assert "load average" in summary and "The stage still fails." in summary


def test_vm_probe_timeout_in_a_canary_report_is_classified_from_its_gaps(monkeypatch: pytest.MonkeyPatch) -> None:
    pillars = {"pillar_2": {"failure_tails": {"plugin": VM_TIMEOUT_TRACEBACK}}}
    # The 12/18 report: the gap was a bare traceback head, so a limit was hit (the tail shows TimeoutExpired) but a
    # gap it cannot attribute to that limit was also reported; the receipt says both rather than guessing.
    old_gap = "verify_graph_explorer_gate.py (plugin) failed (rc=1): Traceback (most recent call last): ..."
    report = json.dumps({"status": "FAIL", "gaps": [old_gap], "pillars": pillars}, indent=2)
    ok, _out, meta = _stage(monkeypatch, rc=1, timed_out=False, stdout=report, duration=299.2)
    assert ok is False and meta["failure_kind"] == "timeout_and_failure"
    assert meta["timeout_evidence"][0].startswith("TimeoutExpired: Command")
    # Today the gate reports the timeout itself, so the same failure is a plain inner timeout.
    new_gap = (
        "verify_graph_explorer_gate.py (plugin) timed out (rc=1, 31.2s): INV-GRAPH-HOP-FORCE-MONOTONICITY: "
        "node VM behavioural probe timed out after 30s (the backend's fixed cap)"
    )
    report = json.dumps({"status": "FAIL", "gaps": [new_gap], "pillars": pillars}, indent=2)
    ok, _out, meta = _stage(monkeypatch, rc=1, timed_out=False, stdout=report, duration=299.2)
    assert ok is False and meta["failure_kind"] == "inner_timeout"


def test_assertion_failure_is_a_plain_failure(monkeypatch: pytest.MonkeyPatch) -> None:
    ok, _out, meta = _stage(monkeypatch, rc=1, timed_out=False, stdout=PYTEST_ASSERT_OUT, duration=40.0)
    assert ok is False and meta["failure_kind"] == "failure"
    assert "timeout_summary" not in meta and "timeout_evidence" not in meta


def test_stage_budget_timeout_is_a_stage_timeout(monkeypatch: pytest.MonkeyPatch) -> None:
    ok, _out, meta = _stage(monkeypatch, rc=124, timed_out=True, stdout="", stderr="Thread 0x1 ...", duration=900.0)
    assert ok is False and meta["failure_kind"] == "stage_timeout" and meta["timed_out"] is True
    assert meta["timeout_evidence"][0] == "stage budget of 900s exhausted; process group killed"


def test_receipt_carries_host_load_and_failures_by_kind(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """Full readiness flow on a scratch root: one stage times out inside, one fails, the rest pass; overall FAIL."""
    timeout_stage = "11. Live Keyless Canary, MCP Vector DB, Graph Portal & Release Gate"
    failing_stage = "4. Declarative Contracts & Schemas"

    def run_bounded(argv: list[str], *, timeout_s: float, label: str, **_kw: Any) -> be.BoundedResult:
        if "live_canary_release_auditor.py" in " ".join(argv):
            return be.BoundedResult(1, False, 460.4, PYTEST_TIMEOUT_OUT, "", label)
        if "lint_contract_schemas.py" in " ".join(argv):
            return be.BoundedResult(1, False, 2.0, PYTEST_ASSERT_OUT, "", label)
        return be.BoundedResult(0, False, 0.5, "ok", "", label)

    monkeypatch.delenv(be.DEADLINE_ENV, raising=False)
    monkeypatch.setattr(vmr, "run_bounded", run_bounded)
    monkeypatch.setattr(vmr, "_verify_stage_target_exists", lambda _argv, _root: (True, ""))
    rc = vmr.verify_main_readiness(tmp_path, branch="test/timeout-receipt", full=True)
    receipts = sorted((tmp_path / "reports" / "readiness").glob("local_main_readiness_*_receipt.json"))
    assert len(receipts) == 1
    receipt = json.loads(receipts[0].read_text(encoding="utf-8"))
    assert rc == 1 and receipt["terminal_outcome"] == "FAIL"
    assert receipt["failures_by_kind"]["inner_timeout"] == [timeout_stage]
    assert receipt["failures_by_kind"]["failure"] == [failing_stage]
    assert receipt["failures_by_kind"]["stage_timeout"] == [] == receipt["failures_by_kind"]["timeout_and_failure"]
    assert set(receipt["host"]) == {"load_at_start", "load_at_end"}
    by_name = {s["stage_name"]: s for s in receipt["stages"]}
    assert by_name[timeout_stage]["status"] == "FAIL" and by_name[timeout_stage]["duration_s"] == 460.4
    assert "load average" in by_name[timeout_stage]["timeout_summary"]
    assert all("host_load" in s and "duration_s" in s for s in receipt["stages"])


# ---------------------------------------------------------------- graph explorer gate: the backend's fixed 30s cap


def test_graph_gate_turns_a_vm_probe_timeout_into_a_reported_failure(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[bool] = []

    def run_graph_explorer_quality_gate(html_text: str, *, run_vm: bool = True, **_kw: Any) -> dict[str, Any]:
        calls.append(run_vm)
        if run_vm:
            raise subprocess.TimeoutExpired(["node", "harness.js"], 30)
        return {"passed": False, "profile": "port_8081", "violation_count": 1, "violations": ["INV-X: real"],
                "vm_metrics": {}}

    backend = SimpleNamespace(run_graph_explorer_quality_gate=run_graph_explorer_quality_gate, __file__="fake.py")
    monkeypatch.setattr(gate, "load_graph_gate_backend", lambda **_kw: backend)
    res = gate.run_agents_graph_quality_gate("<html></html>")
    assert calls == [True, False]  # the static checks are re-run so their findings survive the timeout
    assert res["passed"] is False and res["timed_out"] is True and res["failure_kind"] == "timeout"
    assert res["violations"][0] == "INV-X: real"
    assert "timed out after 30s" in res["violations"][-1] and "load average" in res["violations"][-1]
    assert res["timeout"]["cap_s"] == 30 and res["violation_count"] == 2


def test_canary_gaps_name_explorer_and_release_gate_timeouts() -> None:
    explorer_doc = {"passed": False, "timed_out": True, "duration_s": 31.2,
                    "violations": ["INV-GRAPH-HOP-FORCE-MONOTONICITY: node VM behavioural probe timed out after 30s"]}
    gap = canary._explorer_gate_failure_gap(
        "verify_graph_explorer_gate.py (plugin)", be.BoundedResult(1, False, 33.0, json.dumps(explorer_doc), "", "x")
    )
    assert gap.startswith("verify_graph_explorer_gate.py (plugin) timed out (rc=1, 31.2s)")
    assert be.classify_failure_output(gap)["kind"] == "timeout"

    receipt = {"status": "FAILED", "checks": [
        {"check_name": "Anti-Pattern Unit Suite: test_antipattern_wave6_governance_convergence", "status": "FAILED",
         "duration_seconds": 75.0, "violations": [f"Suite failed (exit 1): {PYTEST_TIMEOUT_OUT}"]},
        {"check_name": "Architectural Boundaries Linter", "status": "PASSED", "duration_seconds": 9.0,
         "violations": []},
    ]}
    rg_gap = canary._release_gate_failure_gap(
        "verify_release_gate.py --no-write", be.BoundedResult(1, False, 190.0, json.dumps(receipt), "", "x")
    )
    assert "Anti-Pattern Unit Suite: test_antipattern_wave6_governance_convergence [timed out:" in rg_gap
    assert "Architectural Boundaries Linter" not in rg_gap
    assert be.classify_failure_output(json.dumps({"gaps": [rg_gap]}))["kind"] == "timeout"

    receipt["checks"][0]["violations"] = [f"Suite failed (exit 1): {PYTEST_ASSERT_OUT}"]
    rg_gap = canary._release_gate_failure_gap(
        "verify_release_gate.py --no-write", be.BoundedResult(1, False, 190.0, json.dumps(receipt), "", "x")
    )
    assert "[failed:" in rg_gap and be.classify_failure_output(json.dumps({"gaps": [rg_gap]}))["kind"] == "failure"
