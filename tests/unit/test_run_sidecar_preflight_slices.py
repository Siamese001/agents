"""Tests for the preflight test slices in tools/run_sidecar.py: what each agent's pytest checks are handed, the
`not_run` section that lists every owned test file they are not handed, and the outbound-network block every
pytest check runs under.

Nothing here runs a real slice or reads `artifacts/`; the table tests are static and the rest work under `tmp_path`.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from tools import audit_sidecar_receipts as receipts_audit
from tools import run_sidecar
from tools import validate_sidecar_separation as separation

REPO_ROOT = Path(__file__).resolve().parents[2]
DOMAIN = "agents-domain-synthesis-pipelines"
CORE = "agents-core-runtime-orchestration"
EVALS = "agents-evals-flywheel-assurance"
RESEARCH = "agents-research-intelligence-handoff"
RGE_TESTS = "resume_graph_engine/tests"
RGE_UNIT = f"{RGE_TESTS}/unit/apps_rg"


def _pytest_checks(agent_id: str) -> list[run_sidecar.CheckSpec]:
    return [c for c in run_sidecar.AGENT_SPECS[agent_id].checks if c.kind == "pytest"]


def _handed(agent_id: str) -> list[str]:
    return [p for c in _pytest_checks(agent_id) for p in run_sidecar.pytest_path_args(c.args)]


def _is_run(agent_id: str, rel: str) -> bool:
    return any(rel == p or rel.startswith(p.rstrip("/") + "/") for p in _handed(agent_id))


def _touch(root: Path, *rels: str) -> None:
    for rel in rels:
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("def test_ok():\n    assert True\n", encoding="utf-8")


# ------------------------------------------------------------------------------------------ the real table
@pytest.mark.parametrize(
    ("agent_id", "must_run"),
    [
        (
            DOMAIN,
            [
                # the voice-only final review sign-off (commits 3b48f19790 and 8bec4f7940)
                f"{RGE_UNIT}/runtime/test_operator_voice_signoff.py",
                f"{RGE_TESTS}/end_to_end/test_operator_voice_signoff_e2e.py",
                # final review
                f"{RGE_UNIT}/test_final_resume_assembly_aggregate_judge_x2.py",
                f"{RGE_UNIT}/runtime/judges/test_x1d_panel_harness.py",
                # contract, enforcement and exit suites
                f"{RGE_UNIT}/runtime/contracts/test_plan_execution_receipt.py",
                f"{RGE_UNIT}/runtime/test_spine_contracts.py",
                f"{RGE_UNIT}/enforcement/test_hardened_anthropic_executor_setup.py",
                f"{RGE_UNIT}/runtime/validators/test_companion_bullet_fail_closed.py",
                f"{RGE_UNIT}/runtime/exit/test_executive_summary_x3_aggregate.py",
                f"{RGE_UNIT}/test_whole_run_exit_authority.py",
                # the career-record and base-resume readers
                "tests/unit/infrastructure/test_career_record_reader.py",
                "tests/unit/infrastructure/test_base_resume_reader.py",
                "outreach_engine/tests/test_orchestrator.py",
            ],
        ),
        (CORE, ["tests/integration/test_provider_gateway_convergence.py", "tests/test_hook_dispatch.py"]),
        (
            EVALS,
            [
                "apps_eval/tests/test_registry_contracts.py",
                "tests/adversarial/test_loophole_redteam_auditor.py",
                "tests/end_to_end/test_flywheel_hitl_remediation_e2e.py",
                "tests/end_to_end/test_narrative_and_headline_v2_multi_jd_scale.py",
            ],
        ),
        (
            RESEARCH,
            [
                "tests/unit/apps_research/test_brief_facts.py",
                f"{RGE_TESTS}/apps_research/test_contract.py",
                f"{RGE_TESTS}/unit/apps_research/test_apps_rg_handoff_canonical_exit.py",
            ],
        ),
    ],
)
def test_each_agent_runs_the_suites_it_owns(agent_id: str, must_run: list[str]) -> None:
    for rel in must_run:
        assert (REPO_ROOT / rel).is_file(), f"fixture path is gone: {rel}"
        assert _is_run(agent_id, rel), f"{agent_id} preflight never runs {rel}"


def test_every_slice_path_exists_and_the_table_stays_a_literal_the_validator_can_read() -> None:
    parsed = separation.load_executed_checks(REPO_ROOT)
    for agent_id, spec in run_sidecar.AGENT_SPECS.items():
        names = [c.name for c in spec.checks]
        assert len(names) == len(set(names)), f"{agent_id}: duplicate check name"
        assert [c["name"] for c in parsed[agent_id]] == names
        for parsed_check, check in zip(parsed[agent_id], spec.checks):
            assert tuple(parsed_check["args"]) == tuple(check.args)
        for check in _pytest_checks(agent_id):
            paths = run_sidecar.pytest_path_args(check.args)
            assert paths and check.target == paths[0]
            for rel in paths:
                assert (REPO_ROOT / rel).exists(), f"{agent_id}/{check.name}: {rel} does not exist"
            # resume_graph_engine has its own pytest.ini; a mixed check would silently fall back to the root one.
            in_engine = [rel.startswith("resume_graph_engine/") for rel in paths]
            assert all(in_engine) or not any(in_engine), f"{agent_id}/{check.name} mixes engine and repo test paths"
            assert any(a.startswith("--timeout=") for a in check.args), f"{check.name} has no per-test time limit"
            assert check.timeout_s >= 120
        for root in spec.owned_test_roots:
            assert (REPO_ROOT / root).exists(), f"{agent_id}: owned test root {root} does not exist"


def test_no_preflight_slice_is_handed_a_test_known_to_need_absent_data() -> None:
    left_out = {
        DOMAIN: [f"{RGE_UNIT}/test_product_evidence_authority_contract.py", f"{RGE_UNIT}/runtime/test_c03_fail_closed_w4.py"],
        EVALS: ["tests/end_to_end/test_qrels_studio_and_calibration_e2e.py"],
    }
    for agent_id, files in left_out.items():
        coverage = run_sidecar.compute_test_coverage(run_sidecar.AGENT_SPECS[agent_id], REPO_ROOT)
        named = {f: e["reason"] for e in coverage["not_run"] for f in e.get("files", [])}
        for rel in files:
            assert not _is_run(agent_id, rel)
            assert rel in named and named[rel].split(":")[0] in {"NEEDS_GRAPH_PROJECTION", "NEEDS_LOCAL_DATA"}


def test_the_real_not_run_section_accounts_for_every_owned_test_file() -> None:
    for agent_id, spec in run_sidecar.AGENT_SPECS.items():
        coverage = run_sidecar.compute_test_coverage(spec, REPO_ROOT)
        counts, not_run = coverage["test_coverage"], coverage["not_run"]
        assert counts["owned_test_files"] == counts["run_test_files"] + counts["not_run_test_files"]
        assert sum(e["file_count"] for e in not_run) == counts["not_run_test_files"]
        for entry in not_run:
            assert entry["directory"] and entry["file_count"] > 0 and entry["reason"].split(":")[0].isupper()
        json.dumps(coverage)  # machine-readable as it stands

    domain = run_sidecar.compute_test_coverage(run_sidecar.AGENT_SPECS[DOMAIN], REPO_ROOT)
    engine_files = len(list((REPO_ROOT / RGE_TESTS).rglob("test_*.py")))
    assert domain["test_coverage"]["owned_test_files"] > engine_files
    # The engine suite is far larger than any unattended slice: most of it must show up as not run, by directory.
    assert domain["test_coverage"]["run_test_files"] >= 100
    assert domain["test_coverage"]["not_run_test_files"] > domain["test_coverage"]["run_test_files"]
    assert any(e["directory"] == f"{RGE_UNIT}/fact_inventory" for e in domain["not_run"])


# ------------------------------------------------------------------------------------------ the not_run section
def test_not_run_lists_what_no_check_is_handed_with_a_count_and_a_reason(tmp_path: Path) -> None:
    _touch(
        tmp_path,
        "pkg/tests/a/test_one.py",
        "pkg/tests/a/test_two.py",
        "pkg/tests/b/test_three.py",
        "pkg/tests/b/deep/test_four.py",
        "pkg/tests/b/deep/five_test.py",
        "pkg/tests/c/test_six.py",
        "pkg/tests/c/test_seven.py",
        "pkg/tests/__pycache__/test_stale.py",
        "pkg/tests/c/helper.py",
        "solo/test_owned_file.py",
        "elsewhere/test_not_owned.py",
    )
    common = ("-q", "-p", "no:cacheprovider", "--timeout=60")
    spec = run_sidecar.AgentSpec(
        agent_id="x",
        agent_slug="x",
        default_title="x",
        checks=(
            run_sidecar.CheckSpec(name="script", kind="script", target="pkg/tests/c/test_six.py"),
            run_sidecar.CheckSpec(
                name="slice",
                kind="pytest",
                target="pkg/tests/a",
                args=(
                    "pkg/tests/a",
                    "pkg/tests/b/test_three.py",
                    "elsewhere/test_not_owned.py",
                    "--ignore=pkg/tests/a/test_two.py",
                    "--deselect=pkg/tests/a/test_one.py::test_live",
                    *common,
                ),
            ),
        ),
        owned_test_roots=("pkg/tests", "solo/test_owned_file.py", "gone/tests"),
        not_run_reasons=(
            ("pkg/tests/b/deep", "NEEDS_LIVE_MODEL: calls a model"),
            ("pkg/tests/b/deep/five_test.py", "NEEDS_NETWORK: fetches a page"),
            ("pkg/tests/a/test_one.py::test_live", "NEEDS_NETWORK: fetches a page"),
        ),
    )
    out = run_sidecar.compute_test_coverage(spec, tmp_path)

    assert out["test_coverage"] == {
        "owned_test_roots": ["pkg/tests", "solo/test_owned_file.py", "gone/tests"],
        "owned_test_files": 8,
        "run_test_files": 2,  # a/test_one.py and b/test_three.py; a script check and an unowned path prove nothing
        "not_run_test_files": 6,
        "deselected_tests": [{"nodeid": "pkg/tests/a/test_one.py::test_live", "reason": "NEEDS_NETWORK: fetches a page"}],
    }
    default = run_sidecar.NOT_RUN_DEFAULT_REASON
    assert out["not_run"] == [
        {"directory": "pkg/tests/a", "file_count": 1, "reason": default},
        {"directory": "pkg/tests/b/deep", "file_count": 1, "reason": "NEEDS_LIVE_MODEL: calls a model"},
        {
            "directory": "pkg/tests/b/deep",
            "file_count": 1,
            "reason": "NEEDS_NETWORK: fetches a page",
            "files": ["pkg/tests/b/deep/five_test.py"],
        },
        {"directory": "pkg/tests/c", "file_count": 2, "reason": default},
        {"directory": "solo", "file_count": 1, "reason": default},
        {
            "directory": "gone/tests",
            "file_count": 0,
            "reason": "MISSING_ROOT: owned test root does not exist in this checkout",
        },
    ]


def _git(args: list[str], cwd: Path) -> None:
    subprocess.run(["git", *args], cwd=str(cwd), capture_output=True, text=True, shell=False, timeout=30, check=True)


def test_a_complete_preflight_still_says_what_it_did_not_run(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    repo = tmp_path / "agents"
    _touch(repo, "owned/test_run.py", "owned/sub/test_left_out.py", "owned/sub/test_also_left_out.py")
    (repo / ".gitignore").write_text(".local/\n", encoding="utf-8")
    _git(["init", "-b", "main"], cwd=repo)
    _git(["config", "user.email", "test@example.com"], cwd=repo)
    _git(["config", "user.name", "Test Runner"], cwd=repo)
    _git(["add", "."], cwd=repo)
    _git(["commit", "-m", "init"], cwd=repo)
    repo = repo.resolve()
    spec = run_sidecar.AgentSpec(
        agent_id=CORE,
        agent_slug="core-runtime-orchestration",
        default_title="t",
        checks=(
            run_sidecar.CheckSpec(
                name="slice", kind="pytest", target="owned/test_run.py", args=("owned/test_run.py", "-q", "--timeout=60")
            ),
        ),
        owned_test_roots=("owned",),
    )
    monkeypatch.setitem(run_sidecar.AGENT_SPECS, CORE, spec)

    def _passes(chk: run_sidecar.CheckSpec, exec_root: Path, py_bin: str, env: dict[str, str]) -> dict[str, Any]:
        return {"name": chk.name, "exit_code": 0, "status": "PASS", "duration_s": 0.01, "payload": None,
                "stdout_text": "1 passed in 0.01s\n"}

    receipts_root = tmp_path / "receipts"
    result = run_sidecar.run_preflight(
        CORE,
        exec_root=repo,
        primary_root=repo,
        launch_info={"launch": "pasted", "sidecar_id": None},
        run_id="run-1",
        check_executor=_passes,
        receipts_root=receipts_root,
    )
    assert result["outcome"] == "COMPLETE"
    expected = [{"directory": "owned/sub", "file_count": 2, "reason": run_sidecar.NOT_RUN_DEFAULT_REASON}]
    assert result["not_run"] == expected
    assert result["test_coverage"]["run_test_files"] == 1 and result["test_coverage"]["not_run_test_files"] == 2

    record = json.loads(Path(result["preflight_path"]).read_text(encoding="utf-8"))
    assert record["outcome"] == "COMPLETE" and record["not_run"] == expected
    assert record["test_coverage"]["owned_test_files"] == 3
    # The section is inside the sealed record: editing it away breaks the digest the receipt is bound to.
    assert receipts_audit.validate_preflight_record(record, agent_id=CORE, run_id="run-1") == []
    tampered = {**record, "not_run": []}
    assert receipts_audit.validate_preflight_record(tampered, agent_id=CORE, run_id="run-1")
    receipt = json.loads(Path(result["receipt_path"]).read_text(encoding="utf-8"))
    assert receipts_audit.validate_receipt(receipt, Path(result["receipt_path"]).parent) == ("valid", [])


# ------------------------------------------------------------------------------------------ no outbound network
_NETWORK_PROBE = '''import socket

import pytest

MARK = "blocked by the sidecar preflight"


def test_a_public_address_is_refused_before_anything_leaves_the_machine():
    with pytest.raises(OSError, match=MARK):
        socket.create_connection(("192.0.2.1", 9), timeout=2)
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        with pytest.raises(ConnectionRefusedError, match=MARK):
            sock.connect(("192.0.2.1", 9))
        assert sock.connect_ex(("192.0.2.1", 9)) != 0
    finally:
        sock.close()


def test_a_host_name_is_not_looked_up():
    with pytest.raises(socket.gaierror, match=MARK):
        socket.getaddrinfo("example.invalid", 443)


def test_the_loopback_interface_still_works():
    server = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        server.bind(("127.0.0.1", 0))
        server.listen(1)
        client = socket.create_connection(("localhost", server.getsockname()[1]), timeout=5)
        client.close()
    finally:
        server.close()
'''


def test_a_pytest_check_runs_with_outbound_network_refused(tmp_path: Path) -> None:
    (tmp_path / "test_network_probe.py").write_text(_NETWORK_PROBE, encoding="utf-8")
    check = run_sidecar.CheckSpec(
        name="probe",
        kind="pytest",
        target="test_network_probe.py",
        args=("test_network_probe.py", "-q", "-p", "no:cacheprovider"),
        timeout_s=120,
    )
    env = {**os.environ, "PYTHONDONTWRITEBYTECODE": "1"}
    raw = run_sidecar._execute_single_check(check, exec_root=tmp_path, py_bin=sys.executable, env=env)
    row, _, _ = run_sidecar._classify_preflight_result(check, raw, exec_root=tmp_path)
    assert row["status"] == "PASS", raw.get("stdout_text") or raw.get("detail")
    assert row["gating"]["tests_passed"] == 3
