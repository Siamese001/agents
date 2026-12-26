"""Timeout nesting invariants for the agents gates and call chains (R-NEST, R-CONTAIN, R-SSOT).

Every declared chain must satisfy `inner + margin < outer`, or the inner limit must be derived from the
remaining outer budget at call time. These tests read the live timeout tables, so a future edit that
re-introduces an inversion (readiness 600 vs 3,330, vector_db 90 vs 345, release per-test 180 vs 120,
research 30 vs 180) fails here instead of surfacing as a bare "timed out after Ns" under load.
"""
from __future__ import annotations

import os
from pathlib import Path
import sys
import threading
import time
from typing import Any

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from tools import _standalone_bounded_execution as bounded_mod  # noqa: E402
from tools.bounded_execution import DEADLINE_ENV  # noqa: E402

CANARY_STAGE = "11. Live Keyless Canary, MCP Vector DB, Graph Portal & Release Gate"
DRIFT_STAGE = "12. Drift Scanners & Planted-Defect Proof"


class _FakeClock:
    """Deterministic wall clock for `remaining_budget` (patched onto the standalone module's `time`)."""

    def __init__(self, start: float = 1_000_000.0) -> None:
        self.now = start

    def time(self) -> float:
        return self.now

    def monotonic(self) -> float:
        return self.now


# ---------------------------------------------------------------- readiness: outer wall clock >= stage sum


def test_readiness_wall_clock_covers_every_schedule_and_promoters_use_it() -> None:
    from tools.pr_governance_core.lifecycle import DEFAULT_READINESS_WALL_CLOCK_SECONDS
    from tools.verify_main_readiness import (
        READINESS_STAGE_BUDGETS_S,
        READINESS_WALL_CLOCK_MARGIN_S,
        READINESS_WALL_CLOCK_S,
        readiness_wall_clock_s,
        readiness_worst_case_s,
    )

    stage_sum = sum(READINESS_STAGE_BUDGETS_S.values())
    assert readiness_worst_case_s(fail_fast=True) == stage_sum  # --fail-fast runs every stage in sequence
    assert readiness_worst_case_s(fail_fast=False) <= stage_sum
    for mode in (True, False):
        assert readiness_wall_clock_s(fail_fast=mode) == readiness_worst_case_s(fail_fast=mode) + READINESS_WALL_CLOCK_MARGIN_S
        assert READINESS_WALL_CLOCK_S >= readiness_wall_clock_s(fail_fast=mode)
    assert DEFAULT_READINESS_WALL_CLOCK_SECONDS == READINESS_WALL_CLOCK_S
    for rel in ("tools/pr_governance_core/sync.py", "tools/rebase_orchestrator.py", "tools/pr_governance_core/lifecycle.py"):
        src = (REPO_ROOT / rel).read_text(encoding="utf-8")
        assert "readiness_wall_clock_s(" in src, f"{rel} must size the readiness child from the scheduler model"
        assert "run_gate_subprocess" in src, f"{rel} must take the host lease and run readiness bounded"
        assert "timeout=600" not in src and "= 2700" not in src, f"{rel} restates a readiness wall clock"


@pytest.mark.timeout(120)
@pytest.mark.parametrize("fail_fast", [False, True])
def test_readiness_worst_case_model_matches_the_real_stage_scheduler(
    fail_fast: bool, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Drive `_run_readiness_stages` with every stage sleeping its full cap (scaled) and compare to the model."""
    import tools.verify_main_readiness as vmr

    scale = 0.002  # real seconds per budget second
    caps = dict(vmr.READINESS_STAGE_BUDGETS_S)

    def run_cmd(argv: list[str], cwd: Path, desc: str, timeout: int = 180, dry_run: bool = False) -> tuple[bool, str]:
        time.sleep(caps[desc] * scale)
        return True, "ok"

    monkeypatch.setattr(vmr, "run_cmd", run_cmd)
    runnable = [(name, ["x"], name, cap) for name, cap in caps.items()]
    t0 = time.monotonic()
    vmr._run_readiness_stages(runnable, tmp_path, {}, fail_fast=fail_fast, dry_run=False)
    measured = (time.monotonic() - t0) / scale
    model = vmr.readiness_worst_case_s(fail_fast=fail_fast)
    assert measured >= 0.9 * model, f"model {model}s is looser than the scheduler ({measured:.0f}s)"
    assert measured <= 1.15 * model + vmr.READINESS_WALL_CLOCK_MARGIN_S, f"scheduler took {measured:.0f}s > model {model}s"
    assert measured <= vmr.readiness_wall_clock_s(fail_fast=fail_fast) * 1.15


def test_readiness_stage_table_matches_executed_stage_order(tmp_path: Path) -> None:
    import json

    from tools.verify_main_readiness import READINESS_STAGE_BUDGETS_S, verify_main_readiness

    rc = verify_main_readiness(REPO_ROOT, branch="test/timeout-nesting-stage-table", dry_run=True, full=True)
    preview = REPO_ROOT / "reports" / "readiness" / "local_main_readiness_test_timeout_nesting_stage_table_dry_run_preview.json"
    try:
        assert rc == 0
        names = [s["stage_name"] for s in json.loads(preview.read_text(encoding="utf-8"))["stages"]]
    finally:
        preview.unlink(missing_ok=True)
    assert names == list(READINESS_STAGE_BUDGETS_S)


def test_readiness_stage_is_clipped_to_inherited_deadline(monkeypatch: pytest.MonkeyPatch) -> None:
    import tools.verify_main_readiness as vmr

    clock = _FakeClock()
    monkeypatch.setattr(bounded_mod, "time", clock)
    monkeypatch.setenv(DEADLINE_ENV, f"{clock.now + 100:.3f}")
    seen: dict[str, float] = {}

    def fake_run_bounded(argv: list[str], *, timeout_s: float, **_kw: Any) -> Any:
        seen["timeout_s"] = timeout_s
        return bounded_mod.BoundedResult(0, False, 0.1, "ok", "", "stage")

    monkeypatch.setattr(vmr, "run_bounded", fake_run_bounded)
    ok, _out, meta = vmr._run_stage_cmd(["true"], cwd=REPO_ROOT, desc="stage", timeout=900)
    assert ok
    assert seen["timeout_s"] == pytest.approx(100 - vmr.READINESS_STAGE_MARGIN_S)
    monkeypatch.setenv(DEADLINE_ENV, f"{clock.now + 5:.3f}")
    ok, out, meta = vmr._run_stage_cmd(["true"], cwd=REPO_ROOT, desc="stage", timeout=900)
    assert not ok and meta["timed_out"] and "exhausted" in out


# ---------------------------------------------------------------- drift gate: inner caps < stage


def test_drift_inner_caps_and_worst_case_schedule_fit_inside_stage_12() -> None:
    from tools.run_drift_gate import (
        DRIFT_CHECK_BUDGETS_S,
        DRIFT_GATE_MAX_WORKERS,
        DRIFT_GATE_REPORT_MARGIN_S,
        drift_checks,
        worst_case_makespan_s,
    )
    from tools.verify_main_readiness import READINESS_STAGE_BUDGETS_S

    stage = READINESS_STAGE_BUDGETS_S[DRIFT_STAGE]
    caps = [c[2] for c in drift_checks(REPO_ROOT, sys.executable)]
    assert caps == list(DRIFT_CHECK_BUDGETS_S.values())
    assert DRIFT_GATE_MAX_WORKERS == 2
    assert all(cap + DRIFT_GATE_REPORT_MARGIN_S < stage for cap in caps)
    assert worst_case_makespan_s(caps, DRIFT_GATE_MAX_WORKERS) + DRIFT_GATE_REPORT_MARGIN_S < stage
    # The caps were not raised by this repair (they only failed under host overload).
    assert DRIFT_CHECK_BUDGETS_S["ssot_boundary_auditor"] == 240
    assert DRIFT_CHECK_BUDGETS_S["validate_eval_rubrics"] == 180


def test_sidecar_reuses_gate_tables_instead_of_smaller_restatements() -> None:
    from tools.run_drift_gate import DRIFT_CHECK_BUDGETS_S
    from tools.run_sidecar import AGENT_SPECS
    from tools.verify_main_readiness import READINESS_STAGE_BUDGETS_S

    by_name = {c.name: c.timeout_s for spec in AGENT_SPECS.values() for c in spec.checks}
    assert by_name["ssot_boundary_auditor"] == DRIFT_CHECK_BUDGETS_S["ssot_boundary_auditor"]
    assert by_name["storage_worktree_hygiene"] == DRIFT_CHECK_BUDGETS_S["storage_worktree_hygiene"]
    assert by_name["live_canary_release_auditor"] == READINESS_STAGE_BUDGETS_S[CANARY_STAGE]


# ---------------------------------------------------------------- canary: vector_db inner sum < outer


def test_vector_db_inner_steps_never_outlive_the_canary_probe(monkeypatch: pytest.MonkeyPatch) -> None:
    import tools.live_canary_release_auditor as canary
    import tools.mcp.vector_db_server as srv

    configured_sum = (
        2 * srv.VECTOR_DB_STEP_DEFAULTS_S["VECTOR_DB_ENCODE_QUEUE_WAIT_TIMEOUT"]
        + 2 * srv.VECTOR_DB_STEP_DEFAULTS_S["VECTOR_DB_MODEL_LOAD_TIMEOUT"]
        + srv.VECTOR_DB_STEP_DEFAULTS_S["VECTOR_DB_SEARCH_PER_COLLECTION_TIMEOUT"]
    )
    assert configured_sum > canary.VECTOR_DB_PROBE_TIMEOUT_S  # still inverted (495 vs 210), so every step is clipped
    clock = _FakeClock()
    monkeypatch.setattr(bounded_mod, "time", clock)
    outer = canary.VECTOR_DB_PROBE_TIMEOUT_S
    monkeypatch.setenv(DEADLINE_ENV, f"{clock.now + outer:.3f}")
    for key in srv.VECTOR_DB_STEP_DEFAULTS_S:
        monkeypatch.delenv(key, raising=False)
    consumed = 0.0
    steps = ["VECTOR_DB_ENCODE_QUEUE_WAIT_TIMEOUT", "VECTOR_DB_MODEL_LOAD_TIMEOUT", "VECTOR_DB_MODEL_LOAD_TIMEOUT",
             "VECTOR_DB_ENCODE_QUEUE_WAIT_TIMEOUT", "VECTOR_DB_SEARCH_PER_COLLECTION_TIMEOUT"]
    for key in steps:
        try:
            budget = srv._step_budget(key)
        except TimeoutError:
            break  # the server answers isError instead of starting a step it cannot finish
        consumed += budget
        clock.now += budget  # worst case: every step runs to its full clipped budget
    assert consumed <= outer - srv.VECTOR_DB_DEADLINE_MARGIN_S
    assert srv.VECTOR_DB_DEADLINE_MARGIN_S < outer


# Cold-start imports of torch, sentence-transformers and chromadb before the first step can start (15s measured at
# load average ~35 on 12/09; 1s on an idle host).
VECTOR_DB_COLD_IMPORT_RESERVE_S = 15.0


def test_vector_db_probe_holds_a_full_model_load_and_the_search_step(monkeypatch: pytest.MonkeyPatch) -> None:
    """A model load that runs to its full cap must still leave the search its full cap (12/09 starvation)."""
    import tools.live_canary_release_auditor as canary
    import tools.mcp.vector_db_server as srv

    caps = srv.VECTOR_DB_STEP_DEFAULTS_S
    assert (
        VECTOR_DB_COLD_IMPORT_RESERVE_S
        + caps["VECTOR_DB_MODEL_LOAD_TIMEOUT"]
        + caps["VECTOR_DB_SEARCH_PER_COLLECTION_TIMEOUT"]
        + srv.VECTOR_DB_DEADLINE_MARGIN_S
        <= canary.VECTOR_DB_PROBE_TIMEOUT_S
    )
    clock = _FakeClock()
    monkeypatch.setattr(bounded_mod, "time", clock)
    monkeypatch.setenv(DEADLINE_ENV, f"{clock.now + canary.VECTOR_DB_PROBE_TIMEOUT_S:.3f}")
    for key in caps:
        monkeypatch.delenv(key, raising=False)
    clock.now += VECTOR_DB_COLD_IMPORT_RESERVE_S
    load = srv._step_budget("VECTOR_DB_MODEL_LOAD_TIMEOUT")
    assert load == caps["VECTOR_DB_MODEL_LOAD_TIMEOUT"]  # the load is not clipped on the healthy cold path
    clock.now += load
    assert srv._step_budget("VECTOR_DB_SEARCH_PER_COLLECTION_TIMEOUT") >= caps["VECTOR_DB_SEARCH_PER_COLLECTION_TIMEOUT"] - 1e-6


def test_mcp_config_feeds_the_canary_the_server_load_cap_inside_the_ide_tool_timeout() -> None:
    """The canary builds the server env from .mcp.json, so a stale override there silently re-tightens the load cap."""
    import json

    import tools.mcp.vector_db_server as srv

    cfg = json.loads((REPO_ROOT / ".mcp.json").read_text(encoding="utf-8"))["mcpServers"]["vector_db"]
    for key, default in srv.VECTOR_DB_STEP_DEFAULTS_S.items():
        assert float(cfg["env"][key]) == default, f".mcp.json {key} drifted from VECTOR_DB_STEP_DEFAULTS_S"
    assert (
        srv.VECTOR_DB_STEP_DEFAULTS_S["VECTOR_DB_MODEL_LOAD_TIMEOUT"]
        + srv.VECTOR_DB_STEP_DEFAULTS_S["VECTOR_DB_SEARCH_PER_COLLECTION_TIMEOUT"]
        < cfg["tool_timeout_sec"]
    )


@pytest.mark.timeout(30)
@pytest.mark.parametrize(
    ("failure", "expect_cpu_reload"),
    [("timeout", False), ("device_error", True)],
)
def test_cpu_fallback_reloads_only_after_a_device_error_not_a_slow_load(
    failure: str, expect_cpu_reload: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A timed-out MPS load is still running; a CPU reload beside it only burns the deadline the search needs."""
    import tools.mcp.vector_db_server as srv

    release = threading.Event()
    devices: list[str | None] = []

    class _Runtime:
        def encode(self, texts: list[str], batch_size: int = 1) -> list[list[float]]:
            return [[0.0] * srv.EXPECTED_BGE_DIMENSION for _ in texts]

    def fake_get_bge_runtime(*, model_path: str, device: str | None = None, warmup: bool = True) -> _Runtime:
        devices.append(device)
        if device == "mps":
            if failure == "timeout":
                release.wait(10)  # outlives the 0.6s load cap, like a cold load on a contended host
            else:
                raise RuntimeError("MPS backend out of memory")
        return _Runtime()

    monkeypatch.delenv(DEADLINE_ENV, raising=False)
    monkeypatch.setenv("VECTOR_DB_DEVICE", "mps")
    monkeypatch.setenv("VECTOR_DB_MODEL_LOAD_TIMEOUT", "0.6")
    monkeypatch.setattr(srv, "_resolve_bge_model_dir", lambda _name: ("/models/bge-m3", True, "test"))
    monkeypatch.setattr(srv, "get_bge_runtime", fake_get_bge_runtime)
    try:
        if expect_cpu_reload:
            assert len(srv._encode_query_1024d("q", "BAAI/bge-m3")) == srv.EXPECTED_BGE_DIMENSION
            assert devices == ["mps", "cpu"]
        else:
            with pytest.raises(TimeoutError):
                srv._encode_query_1024d("q", "BAAI/bge-m3")
            assert devices == ["mps"]
    finally:
        release.set()


def test_canary_release_gate_cap_covers_release_inner_sum_and_nests_under_stage_11(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import tools.live_canary_release_auditor as canary
    from tools.verify_main_readiness import READINESS_STAGE_BUDGETS_S
    from tools.verify_release_gate import release_gate_inner_sum_s

    assert canary.RELEASE_GATE_PROBE_TIMEOUT_S == release_gate_inner_sum_s() + canary.RELEASE_GATE_TIMEOUT_MARGIN_S
    clock = _FakeClock()
    monkeypatch.setattr(bounded_mod, "time", clock)
    stage = READINESS_STAGE_BUDGETS_S[CANARY_STAGE]
    monkeypatch.setenv(DEADLINE_ENV, f"{clock.now + stage:.3f}")
    for cap in (canary.VECTOR_DB_PROBE_TIMEOUT_S, canary.GRAPH_EXPLORER_GATE_TIMEOUT_S,
                canary.LIVE_OPENAI_CLI_CANARY_BUDGET_S, canary.RELEASE_GATE_PROBE_TIMEOUT_S):
        assert canary._bounded_cap(cap) <= stage - canary.CANARY_REPORT_MARGIN_S
    # The pillars run in sequence and the release gate takes what is left, so the fixed pillar caps must leave it a
    # floor well above its measured run (76s on 12/09) when every earlier pillar runs to its cap.
    fixed = canary.VECTOR_DB_PROBE_TIMEOUT_S + canary.GRAPH_EXPLORER_GATE_TIMEOUT_S + canary.LIVE_OPENAI_CLI_CANARY_BUDGET_S
    assert stage - fixed - canary.CANARY_REPORT_MARGIN_S >= 400


# ---------------------------------------------------------------- release gate: per-test < subprocess cap


def test_release_gate_per_test_limit_is_below_every_pytest_subprocess_cap(monkeypatch: pytest.MonkeyPatch) -> None:
    import tools.verify_release_gate as rg

    calls: list[tuple[list[str], int]] = []

    def fake_run(cmd: list[str], cwd: Path, timeout: int = 180, **_kw: Any) -> tuple[int, str, str, float]:
        calls.append((list(cmd), timeout))
        return 0, "", "", 0.0

    monkeypatch.setattr(rg, "run_command_buffered", fake_run)
    rg.run_antipattern_wave_suites(REPO_ROOT)
    assert len(calls) == len(rg.WAVE_TEST_FILES)
    for cmd, cap in calls:
        assert f"--timeout={rg.RELEASE_GATE_PER_TEST_TIMEOUT_S}" in cmd
        assert rg.RELEASE_GATE_PER_TEST_TIMEOUT_S < cap
    assert rg.RELEASE_GATE_PER_TEST_TIMEOUT_S < rg.RELEASE_GATE_BUDGETS_S["full_unit_suite"]


def test_release_gate_and_readiness_give_the_same_full_scan_the_same_cap() -> None:
    """Both run `verify_commit.py` over the whole repository; 120s here against 300s there failed on a busy host."""
    from tools.verify_main_readiness import VERIFY_COMMIT_ALL_TIMEOUT_S
    from tools.verify_release_gate import RELEASE_GATE_BUDGETS_S

    assert RELEASE_GATE_BUDGETS_S["tier1_precommit"] == VERIFY_COMMIT_ALL_TIMEOUT_S


# Loaded into a collect-only pytest run: writes each collected test, its timeout marker and the time then left.
_MARKER_PLUGIN = '''
import json, os, time

def pytest_collection_finish(session):
    rows = []
    for item in session.items:
        mark = item.get_closest_marker("timeout")
        limit = None if mark is None else (mark.args[0] if mark.args else mark.kwargs.get("timeout"))
        rows.append({"file": str(item.path), "test": item.nodeid, "limit": limit})
    left = float(os.environ["AG_DEADLINE_EPOCH"]) - time.time()
    with open(os.environ["MARKER_REPORT"], "w", encoding="utf-8") as fh:
        json.dump({"left": left, "rows": rows}, fh)
'''


def _collect_timeout_markers(files: list[str], tmp_path: Path, *extra_args: str) -> dict[str, Any]:
    """Collect `files` the way the gate starts a wave suite (same runner, flag, cap and deadline), running nothing."""
    import json

    import tools.verify_release_gate as rg

    (tmp_path / "marker_report_plugin.py").write_text(_MARKER_PLUGIN, encoding="utf-8")
    report = tmp_path / "markers.json"
    python_path = os.pathsep.join(p for p in (str(tmp_path), str(REPO_ROOT), os.environ.get("PYTHONPATH", "")) if p)
    rc, out, err, _dur = rg.run_command_buffered(
        [sys.executable, "-m", "pytest", "-q", "--collect-only", "-p", "marker_report_plugin",
         "-c", str(REPO_ROOT / "pytest.ini"), f"--timeout={rg.RELEASE_GATE_PER_TEST_TIMEOUT_S}", *extra_args, *files],
        cwd=REPO_ROOT, timeout=rg.RELEASE_GATE_BUDGETS_S["wave_suite"],
        extra_env={"PYTHONPATH": python_path, "MARKER_REPORT": str(report)},
    )
    assert rc == 0, err or out
    return json.loads(report.read_text(encoding="utf-8"))


def _marker_nesting_violations(report: dict[str, Any]) -> list[str]:
    """Markers that could outlive the wave-suite cap. A marker replaces the `--timeout` flag, so the flag proves nothing.

    A marker may exceed the per-test flag only on the first test of its file: only there is the time left at
    collection still the time left when the test starts.
    """
    import tools.verify_release_gate as rg

    problems: list[str] = []
    started: set[str] = set()
    for row in report["rows"]:
        first = row["file"] not in started
        started.add(row["file"])
        if row["limit"] is None:
            continue
        allowed = report["left"] if first else float(rg.RELEASE_GATE_PER_TEST_TIMEOUT_S)
        if not 0 < float(row["limit"]) <= allowed or float(row["limit"]) >= rg.RELEASE_GATE_BUDGETS_S["wave_suite"]:
            problems.append(f"{row['test']}: marker {row['limit']}s, allowed {allowed:.1f}s")
    return problems


def test_release_gate_wave_suite_markers_stay_below_the_suite_cap(tmp_path: Path) -> None:
    import tools.verify_release_gate as rg

    report = _collect_timeout_markers([str(REPO_ROOT / f) for f in rg.WAVE_TEST_FILES], tmp_path)
    assert {Path(row["file"]).name for row in report["rows"]} == {Path(f).name for f in rg.WAVE_TEST_FILES}
    assert any(row["limit"] is not None for row in report["rows"]), "the wave 6 gate test lost its derived limit"
    assert _marker_nesting_violations(report) == []


def test_a_marker_above_the_suite_cap_is_reported(tmp_path: Path) -> None:
    """Negative control: a fixed 400s marker, and a raised marker on a later test, are both caught."""
    planted = tmp_path / "test_planted_markers.py"
    planted.write_text(
        "import pytest\n\n\n@pytest.mark.timeout(400)\ndef test_first():\n    pass\n\n\n"
        "@pytest.mark.timeout(100)\ndef test_later():\n    pass\n\n\n"
        "@pytest.mark.timeout(30)\ndef test_short():\n    pass\n",
        encoding="utf-8",
    )
    # Without the cut, pytest lists every parent folder of the planted file, the shared temp folder included (59s).
    report = _collect_timeout_markers([str(planted)], tmp_path, f"--confcutdir={tmp_path}")
    problems = _marker_nesting_violations(report)
    assert len(problems) == 2
    assert "test_first" in problems[0] and "test_later" in problems[1]


def test_release_gate_hands_a_passed_tier1_scan_to_its_pytest_children(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """The wave 6 suite runs the gate again; a passed scan is claimed for the commit it started on, a failed one never is."""
    import tools.verify_release_gate as rg

    scanned, moved = "a" * 40, "b" * 40
    head = scanned
    tier1_rc = 0
    suite_env: list[dict[str, str]] = []

    def fake_run(cmd: list[str], cwd: Path, timeout: int = 180, *, extra_env: Any = None) -> tuple[int, str, str, float]:
        nonlocal head
        if "tools/verify_commit.py" in cmd:
            head = moved  # a commit lands while the scan runs; it was never scanned
            return tier1_rc, "", "", 0.0
        if any("test_antipattern_wave6" in part for part in cmd):
            suite_env.append(dict(extra_env or {}))
        return 0, head + "\n", "", 0.0

    ok = rg.CheckResult("parity", "PASSED", 0.0, "", [])
    monkeypatch.delenv(rg.TIER1_VERIFIED_HEAD_ENV, raising=False)
    monkeypatch.setattr(rg, "run_command_buffered", fake_run)
    monkeypatch.setattr(rg, "run_outreach_rigor_parity_gate", lambda _root: ok)
    wave6 = [f for f in rg.WAVE_TEST_FILES if "wave6" in f]
    assert rg.execute_release_gate(REPO_ROOT, wave_suites=wave6)["all_passed"] is True
    head, tier1_rc = scanned, 1
    assert rg.execute_release_gate(REPO_ROOT, wave_suites=wave6)["all_passed"] is False
    assert suite_env == [{rg.TIER1_VERIFIED_HEAD_ENV: scanned}, {}]


def test_release_gate_tier1_delegation_runs_bounded_under_readiness_env(monkeypatch: pytest.MonkeyPatch) -> None:
    """Readiness sets AGENTS_TIER1_VERIFIED_HEAD; the release gate's HEAD check must run (bounded), not crash."""
    import subprocess

    import tools.verify_release_gate as rg

    head = subprocess.run(["git", "rev-parse", "HEAD"], cwd=REPO_ROOT, capture_output=True, text=True, check=True, timeout=10)
    monkeypatch.setenv(rg.TIER1_VERIFIED_HEAD_ENV, head.stdout.strip())
    res = rg.run_tier1_precommit(REPO_ROOT)
    assert res.status == "PASSED" and res.duration_seconds == 0.0 and "Delegated" in res.details
    monkeypatch.setenv(rg.TIER1_VERIFIED_HEAD_ENV, "0" * 40)
    assert rg._tier1_covered_by_readiness(REPO_ROOT) is False


# ---------------------------------------------------------------- research chain: gateway < outer


def test_research_boundary_outlives_gateway_and_never_retries_a_timeout() -> None:
    from apps_lic.integrations.boundary_policy_pkg.briefs import ResearchBoundaryPolicy
    from apps_lic.integrations.boundary_policy_pkg.execution import execute_bounded_live_research
    from apps_lic.integrations.managed_research_pkg.contracts import RequestForOutreachBriefing
    from apps_research.integrations.ide_cli_research_gateway import DEFAULT_IDE_CLI_TIMEOUT_S
    from infrastructure.runtime.call_deadline import remaining_call_budget
    from infrastructure.types.research_handoff_contracts import (
        RESEARCH_BOUNDARY_TIMEOUT_S,
        RESEARCH_GATEWAY_TIMEOUT_S,
    )

    assert DEFAULT_IDE_CLI_TIMEOUT_S == RESEARCH_GATEWAY_TIMEOUT_S
    assert RESEARCH_GATEWAY_TIMEOUT_S < RESEARCH_BOUNDARY_TIMEOUT_S
    assert ResearchBoundaryPolicy().timeout_seconds == RESEARCH_BOUNDARY_TIMEOUT_S
    req = RequestForOutreachBriefing(request_id="r", run_id="r", trace_id="t", company_name="C", job_title="J")
    assert req.timeout_seconds == RESEARCH_BOUNDARY_TIMEOUT_S

    # The gateway, running on the boundary's worker thread, sees the boundary deadline (R-NEST).
    seen = execute_bounded_live_research(
        invoke_fn=lambda: remaining_call_budget(10_000.0), timeout_seconds=2.0, max_retries=0
    )
    assert 0.0 < seen <= 2.0

    calls = {"n": 0}
    release = threading.Event()

    def hanging() -> str:
        calls["n"] += 1
        release.wait(timeout=2.0)
        return "late"

    with pytest.raises(TimeoutError, match="apps_research timed out"):
        execute_bounded_live_research(invoke_fn=hanging, timeout_seconds=0.05, max_retries=2)
    release.set()
    assert calls["n"] == 1, "a timed-out research call must not be retried on top of the still-running one"


# ---------------------------------------------------------------- judging CLI transport: slot wait is bounded


def test_judging_cli_slot_wait_is_bounded_and_charged_to_the_call_budget() -> None:
    from infrastructure.sdks_mcps import openai_cli_transport as tr

    with tr._acquire_cli_slot(30.0, max_concurrency=1):
        t0 = time.monotonic()
        with pytest.raises(tr.OpenAICliTimeoutError):
            with tr._acquire_cli_slot(0.2, max_concurrency=1):
                pass
        assert time.monotonic() - t0 < 2.0
    with tr._acquire_cli_slot(30.0):  # the next default-limit acquire restores the configured concurrency
        pass


# ---------------------------------------------------------------- canary containment (runtime)


def _slow_server_env(tmp_path: Path, delay_s: float) -> dict[str, str]:
    shim = tmp_path / "slow_vector_db_shim"
    shim.mkdir()
    (shim / "sitecustomize.py").write_text(
        "import faulthandler, signal, time\n"
        "faulthandler.register(signal.SIGUSR1, all_threads=True)\n"
        f"time.sleep({delay_s})\n",
        encoding="utf-8",
    )
    env = dict(os.environ)
    env["PYTHONPATH"] = f"{shim}:{REPO_ROOT}"
    return env


@pytest.mark.timeout(120)
def test_slow_vector_db_server_becomes_a_recorded_gap_with_stack_tail(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import tools.live_canary_release_auditor as canary

    monkeypatch.setattr(canary, "VECTOR_DB_PROBE_TIMEOUT_S", 15)
    monkeypatch.setattr(canary, "CANARY_REPORT_MARGIN_S", 0)
    res = canary._probe_vector_db_mcp_stdio(REPO_ROOT, env_override=_slow_server_env(tmp_path, 600))
    assert res["passed"] is False
    assert res["timed_out"] is True and res["returncode"] == 124
    assert any("timed out" in g for g in res["gaps"])
    assert "sitecustomize.py" in res["failure_tail"] and "thread 0x" in res["failure_tail"].lower()


def test_one_crashed_pillar_does_not_lose_the_other_pillars(monkeypatch: pytest.MonkeyPatch) -> None:
    import tools.live_canary_release_auditor as canary

    def boom(_root: Path) -> dict[str, Any]:
        raise RuntimeError("simulated pillar crash")

    ok = {"passed": True, "gaps": []}
    monkeypatch.setattr(canary, "_probe_vector_db_mcp_stdio", boom)
    monkeypatch.setattr(canary, "_probe_graph_explorer_and_portal", lambda _r: dict(ok))
    monkeypatch.setattr(canary, "_probe_keyless_openai_cli_transport_and_canary", lambda **_k: dict(ok))
    monkeypatch.setattr(canary, "_probe_sequential_release_gate", lambda _r, **_k: dict(ok))
    report = canary.run_live_canary_release_audit(REPO_ROOT, live_canary=False, offline=True)
    assert report["total_pillars"] == 4 and report["passing_pillars"] == 3
    assert report["pillars"]["pillar_1_vector_db_mcp_stdio"]["crashed"] is True
    assert report["status"] == "FAIL"


# ---------------------------------------------------------------- agents gates queue apart from other repositories


def test_agents_gates_never_wait_behind_another_repository(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """Another repository holding the shared host lease must not delay agents; agents gates still take turns."""
    from tools import run_drift_gate, verify_main_readiness
    from tools.bounded_execution import HOLDER_PID_ENV, HOST_GATE_DIR_ENV, LEASE_ID_ENV, HostGateLease

    monkeypatch.setenv(HOST_GATE_DIR_ENV, str(tmp_path))
    for name in (LEASE_ID_ENV, HOLDER_PID_ENV):
        monkeypatch.delenv(name, raising=False)
    assert verify_main_readiness.HostGateLease is HostGateLease
    assert run_drift_gate.HostGateLease is HostGateLease

    with bounded_mod.HostGateLease("die-readiness"):
        with HostGateLease("agents-readiness", timeout_sec=0.0) as mine:
            assert mine.inherited is False
            for name in (LEASE_ID_ENV, HOLDER_PID_ENV):
                monkeypatch.delenv(name)
            with pytest.raises(TimeoutError):
                HostGateLease("agents-drift-gate", timeout_sec=0.0).acquire()
