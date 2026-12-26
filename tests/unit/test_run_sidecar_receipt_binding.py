"""Behavioral tests for tools/run_sidecar.py: checkout containment, receipt binding, non-vacuous evidence,
failure routing, the per-check record, run-id continuity, and the stage outcome.

Every test builds a real git repository under `tmp_path` and writes receipts there; nothing reads or writes the
real `.local/sidecar_runs` or `artifacts/learning`.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from tools import run_sidecar
from tools.live_canary_release_auditor import OPENAI_CLI_CANARY_PILLAR
from tools.pr_governance_core.common import slugify_branch

REPO_ROOT = Path(__file__).resolve().parents[2]
AGENT = "agents-core-runtime-orchestration"
LAUNCH = {"launch": "pasted", "sidecar_id": None}



class _LazyReceiptsAudit:
    """`tools.audit_sidecar_receipts`, imported on first use.

    Each test then fails on its own assertion when the tool or the launcher behavior is missing, instead of the
    whole file failing once at collection.
    """

    def __getattr__(self, name: str) -> Any:
        import importlib

        return getattr(importlib.import_module("tools.audit_sidecar_receipts"), name)


receipts_audit = _LazyReceiptsAudit()

_GATE_OK = "import sys\nsys.exit(0)\n"
# Stand-in for `pr_governance.py submit --stage-only`: stages (writes the manifest the real tool writes, with the
# branch head) only when the test left a `.stage_target` file naming the manifest path; otherwise exits 0 unstaged.
_FAKE_PR_GOVERNANCE = '''import json, subprocess, sys
from pathlib import Path
args = sys.argv[1:]
primary = Path(args[args.index("--repo-root") + 1])
branch = args[args.index("submit") + 1]
target = primary / ".stage_target"
if target.is_file():
    spec = json.loads(target.read_text(encoding="utf-8"))
    head = spec.get("head_sha") or subprocess.run(
        ["git", "rev-parse", branch], cwd=str(primary), capture_output=True, text=True, shell=False, timeout=30
    ).stdout.strip()
    manifest = Path(spec["manifest"])
    manifest.parent.mkdir(parents=True, exist_ok=True)
    manifest.write_text(json.dumps({"branch": branch, "head_sha": head}), encoding="utf-8")
sys.exit(0)
'''


def _git(args: list[str], cwd: Path) -> str:
    proc = subprocess.run(
        ["git", *args], cwd=str(cwd), capture_output=True, text=True, shell=False, timeout=30, check=True
    )
    return proc.stdout.strip()


def _init_repo(base_dir: Path, name: str = "agents") -> Path:
    repo = base_dir / name
    (repo / "automations" / "prompts").mkdir(parents=True)
    (repo / "tools").mkdir()
    (repo / "automations" / "prompts" / "keep.md").write_text("x\n", encoding="utf-8")
    (repo / ".gitignore").write_text(".local/\n.worktrees/\n.claude/\n.stage_target\n", encoding="utf-8")
    for gate in ("validate_sidecar_separation.py", "validate_turn_gates.py", "verify_commit.py"):
        (repo / "tools" / gate).write_text(_GATE_OK, encoding="utf-8")
    (repo / "tools" / "pr_governance.py").write_text(_FAKE_PR_GOVERNANCE, encoding="utf-8")
    _git(["init", "-b", "main"], cwd=repo)
    _git(["config", "user.email", "test@example.com"], cwd=repo)
    _git(["config", "user.name", "Test Runner"], cwd=repo)
    _git(["add", "."], cwd=repo)
    _git(["commit", "-m", "init"], cwd=repo)
    return repo.resolve()


def _add_worktree(repo: Path, rel: str, branch: str) -> Path:
    path = repo / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    _git(["worktree", "add", "-b", branch, str(path)], cwd=repo)
    return path.resolve()


def _executor(overrides: dict[str, dict[str, Any]] | None = None):
    """Check executor that reports a clean pass unless `overrides[check_name]` says otherwise."""

    def _run(chk: run_sidecar.CheckSpec, exec_root: Path, py_bin: str, env: dict[str, str]) -> dict[str, Any]:
        base: dict[str, Any] = {"name": chk.name, "exit_code": 0, "status": "PASS", "duration_s": 0.01}
        if chk.kind == "pytest":
            base["stdout_text"] = "...\n3 passed in 0.10s\n"
        else:
            base["payload"] = {"status": "PASS", "is_clean": True}
        return {**base, **(overrides or {}).get(chk.name, {})}

    return _run


def _preflight(repo: Path, run_id: str, overrides: dict[str, dict[str, Any]] | None = None, **kw: Any) -> dict[str, Any]:
    return run_sidecar.run_preflight(
        AGENT,
        exec_root=kw.pop("exec_root", repo),
        primary_root=repo,
        launch_info=kw.pop("launch_info", LAUNCH),
        run_id=run_id,
        check_executor=_executor(overrides),
        **kw,
    )


def _provisioned(repo: Path, run_id: str, wt: Path, branch: str = "chore/fix-one", **kw: Any) -> Path:
    """Leave the record `--phase provision` leaves: this run of this agent owns `branch` and `wt`."""
    return run_sidecar.write_provision_manifest(
        repo, agent_id=kw.pop("agent_id", AGENT), run_id=run_id, branch=branch, worktree=wt, **kw
    )


def _failing(detail: str = "contract x is broken") -> dict[str, Any]:
    return {"exit_code": 1, "status": "FAIL", "payload": {"status": "FAIL", "is_clean": False, "gaps": [detail]}}


def _spec(kind: str = "script", classifier: str = "default", target: str = "tools/fake_check.py", **kw: Any) -> run_sidecar.CheckSpec:
    return run_sidecar.CheckSpec(name="fake_check", kind=kind, target=target, classifier=classifier, **kw)


def _classify(spec: run_sidecar.CheckSpec, **raw: Any) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    row, parked, _ = run_sidecar._classify_preflight_result(spec, {"name": spec.name, **raw}, exec_root=REPO_ROOT)
    return row, parked


def _run_real_check(repo: Path, body: str, *, timeout_s: int = 60) -> dict[str, Any]:
    """Run a real script through the real executor and classifier (own process, real captured output)."""
    (repo / "tools" / "fake_check.py").write_text(body, encoding="utf-8")
    spec = _spec(timeout_s=timeout_s)
    raw = run_sidecar._execute_single_check(
        spec, exec_root=repo, py_bin=sys.executable, env=run_sidecar.build_subprocess_env(repo, AGENT)
    )
    row, _parked, _ = run_sidecar._classify_preflight_result(spec, raw, exec_root=repo)
    return row


# ---------------------------------------------------------------- 1. containment and interpreter


def test_claude_desktop_worktree_is_accepted_and_look_alike_paths_are_not(tmp_path: Path) -> None:
    repo = _init_repo(tmp_path)
    session = _add_worktree(repo, ".claude/worktrees/session-1", "claude/session-1")
    remediation = _add_worktree(repo, ".worktrees/fix_one", "chore/fix-one")
    stray = tmp_path / "stray_worktree"
    _git(["worktree", "add", "-b", "chore/stray", str(stray)], cwd=repo)

    assert run_sidecar.resolve_repo_roots(cwd=session, expected_primary_root=repo) == (session, repo)
    assert run_sidecar.classify_checkout(session, repo) == run_sidecar.CHECKOUT_CLAUDE_DESKTOP_WORKTREE
    assert run_sidecar.resolve_repo_roots(cwd=remediation, expected_primary_root=repo) == (remediation, repo)
    assert run_sidecar.classify_checkout(remediation, repo) == run_sidecar.CHECKOUT_REMEDIATION_WORKTREE

    # A real worktree of the repository in any other place stays rejected.
    with pytest.raises(run_sidecar.RepoContainmentError):
        run_sidecar.resolve_repo_roots(cwd=stray, expected_primary_root=repo)
    # A different repository placed at the accepted path is rejected: its git common dir is not this repository's.
    impostor = repo / ".claude" / "worktrees" / "impostor"
    impostor.mkdir(parents=True)
    _git(["init", "-b", "main"], cwd=impostor)
    with pytest.raises(run_sidecar.RepoContainmentError):
        run_sidecar.resolve_repo_roots(cwd=impostor, expected_primary_root=repo)


def test_preflight_runs_in_a_claude_desktop_worktree_and_binds_that_checkout(tmp_path: Path) -> None:
    repo = _init_repo(tmp_path)
    session = _add_worktree(repo, ".claude/worktrees/session-1", "claude/session-1")
    (session / "note.txt").write_text("session work\n", encoding="utf-8")
    _git(["add", "."], cwd=session)
    _git(["commit", "-m", "session commit"], cwd=session)

    res = _preflight(repo, "run-session", exec_root=session)
    assert res["outcome"] == "COMPLETE"
    receipt = json.loads(Path(res["receipt_path"]).read_text(encoding="utf-8"))
    assert receipt["judged"]["head_sha"] == _git(["rev-parse", "HEAD"], cwd=session)
    assert receipt["judged"]["head_sha"] != _git(["rev-parse", "HEAD"], cwd=repo)
    assert receipt["judged"]["checkout_kind"] == run_sidecar.CHECKOUT_CLAUDE_DESKTOP_WORKTREE
    assert Path(res["receipt_path"]).parent == repo / ".local" / "sidecar_runs" / AGENT / "run-session"


def test_remediation_is_only_under_dot_worktrees(tmp_path: Path) -> None:
    repo = _init_repo(tmp_path)
    session = _add_worktree(repo, ".claude/worktrees/session-1", "claude/session-1")
    _preflight(repo, "run-a", {"agent_runtime_auditor": _failing()})

    with pytest.raises(run_sidecar.RepoContainmentError, match="remediation worktree"):
        run_sidecar.run_stage(AGENT, exec_root=session, primary_root=repo, launch_info=LAUNCH, run_id="run-a")
    with pytest.raises(run_sidecar.RepoContainmentError, match="primary checkout"):
        run_sidecar.run_stage(AGENT, exec_root=repo, primary_root=repo, launch_info=LAUNCH, run_id="run-a")
    planned = run_sidecar.run_provision(AGENT, primary_root=repo, run_id="run-a", dry_run=True)
    assert Path(planned["worktree"]).parent == repo / ".worktrees"


def test_interpreter_resolves_when_the_checkout_has_no_venv(tmp_path: Path) -> None:
    repo = _init_repo(tmp_path)
    session = _add_worktree(repo, ".claude/worktrees/session-1", "claude/session-1")
    assert not (session / ".venv").exists()

    # Neither root has a .venv: the answer is still an interpreter that exists.
    fallback = run_sidecar.resolve_python_bin(session, session)
    assert Path(fallback).is_file() and os.access(fallback, os.X_OK)

    shared = repo / ".venv" / "bin" / "python"
    shared.parent.mkdir(parents=True)
    shared.symlink_to(sys.executable)
    assert run_sidecar.resolve_python_bin(session, repo) == str(shared)


def test_cli_detect_runs_from_this_checkout() -> None:
    """The real CLI accepts the checkout the tests run from (primary, `.worktrees/`, or `.claude/worktrees/`)."""
    proc = subprocess.run(
        [sys.executable, "-B", str(REPO_ROOT / "tools" / "run_sidecar.py"), "--agent", AGENT, "--phase", "detect", "--json"],
        cwd=str(REPO_ROOT), capture_output=True, text=True, shell=False, timeout=120, check=False,
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert json.loads(proc.stdout)["repo_root"] == str(REPO_ROOT)


# ---------------------------------------------------------------- 2. a blocked run leaves a receipt


def test_cli_launched_outside_the_repository_leaves_a_blocked_receipt(tmp_path: Path) -> None:
    other = _init_repo(tmp_path, name="other_project")
    receipts = tmp_path / "receipts"
    proc = subprocess.run(
        [sys.executable, "-B", str(REPO_ROOT / "tools" / "run_sidecar.py"), "--agent", AGENT, "--phase", "preflight",
         "--dry-run", "--json", "--run-id", "run-outside", "--receipts-root", str(receipts)],
        cwd=str(other), capture_output=True, text=True, shell=False, timeout=120, check=False,
    )
    assert proc.returncode == 2
    out = json.loads(proc.stdout)
    assert out["outcome"] == "BLOCKED" and "REPO_CONTAINMENT_ERROR" in out["error"]
    run_dir = receipts / AGENT / "run-outside"
    assert Path(out["receipt_path"]) == run_dir / "receipt.json"
    receipt = json.loads((run_dir / "receipt.json").read_text(encoding="utf-8"))
    assert receipt["outcome"] == "BLOCKED" and "REPO_CONTAINMENT_ERROR" in receipt["reason"]
    assert receipts_audit.validate_receipt(receipt, run_dir) == ("valid", [])
    assert not (other / ".local").exists()


def test_stage_without_a_preflight_record_is_blocked_with_a_receipt(tmp_path: Path) -> None:
    repo = _init_repo(tmp_path)
    wt = _add_worktree(repo, ".worktrees/fix_one", "chore/fix-one")
    res = run_sidecar.run_stage(AGENT, exec_root=wt, primary_root=repo, launch_info=LAUNCH, run_id="never-preflighted")
    assert res["outcome"] == "BLOCKED" and res["reason"].startswith("NO_PREFLIGHT_RECORD")
    assert res["stage_result"] == "NOT_ATTEMPTED"
    assert Path(res["receipt_path"]).is_file()


def test_failed_stage_gate_and_gate_timeout_leave_blocked_receipts(tmp_path: Path) -> None:
    repo = _init_repo(tmp_path)
    wt = _add_worktree(repo, ".worktrees/fix_one", "chore/fix-one")
    _preflight(repo, "run-gate", {"agent_runtime_auditor": _failing()})
    _provisioned(repo, "run-gate", wt)
    (wt / "tools" / "verify_commit.py").write_text("import sys\nprint('lint broke')\nsys.exit(1)\n", encoding="utf-8")
    res = run_sidecar.run_stage(AGENT, exec_root=wt, primary_root=repo, launch_info=LAUNCH, run_id="run-gate")
    assert res["outcome"] == "BLOCKED" and "verify_commit" in res["reason"] and "lint broke" in res["reason"]
    assert json.loads(Path(res["receipt_path"]).read_text(encoding="utf-8"))["outcome"] == "BLOCKED"

    row = run_sidecar._run_stage_command(
        "slow_gate", [sys.executable, "-c", "import time; time.sleep(30)"], cwd=wt, env=dict(os.environ), timeout_s=1
    )
    assert row["status"] == "BLOCKED" and row["reason"].startswith("TIMEOUT") and len(row["output_sha256"]) == 64


# ---------------------------------------------------------------- 3. receipt binding


def test_receipt_is_bound_to_commit_tree_state_run_launch_and_output_digests(tmp_path: Path) -> None:
    repo = _init_repo(tmp_path)
    res = _preflight(repo, "run-bound", launch_info={"launch": "run_button", "sidecar_id": AGENT})
    run_dir = Path(res["receipt_path"]).parent
    receipt = json.loads(Path(res["receipt_path"]).read_text(encoding="utf-8"))

    assert receipt["schema_version"] == receipts_audit.RECEIPT_SCHEMA_VERSION
    assert receipt["outcome"] == "COMPLETE" and receipt["run_id"] == "run-bound" and receipt["launch"] == "run_button"
    assert receipt["judged"]["head_sha"] == _git(["rev-parse", "HEAD"], cwd=repo)
    assert receipt["judged"]["tree_state"] == "clean"
    assert receipt["checks"] and all(len(c["output_sha256"]) == 64 for c in receipt["checks"])
    assert receipt["preflight"]["sha256"] == receipts_audit.sha256_file(run_dir / "preflight.json")
    assert receipt["binding_sha256"] == receipts_audit.compute_binding_digest(receipt)
    assert receipts_audit.validate_receipt(receipt, run_dir) == ("valid", [])

    (repo / "uncommitted.py").write_text("x = 1\n", encoding="utf-8")
    dirty = _preflight(repo, "run-dirty")
    assert dirty["judged"]["tree_state"] == "dirty" and dirty["judged"]["untracked_count"] == 1


def test_real_check_output_digest_covers_the_captured_output(tmp_path: Path) -> None:
    repo = _init_repo(tmp_path)
    body = "import json\nprint(json.dumps({'is_clean': True, 'status': 'PASS'}))\n"
    first = _run_real_check(repo, body)
    again = _run_real_check(repo, body)
    changed = _run_real_check(repo, body + "print('extra line')\n")
    assert first["status"] == "PASS" and "output_digest_basis" not in first
    assert first["output_sha256"] == again["output_sha256"] != changed["output_sha256"]
    assert "stdout_text" not in first and "stderr_text" not in first and "payload" not in first


def test_receipt_phase_cannot_mint_complete_or_staged(tmp_path: Path) -> None:
    repo = _init_repo(tmp_path)
    wt = _add_worktree(repo, ".worktrees/fix_one", "chore/fix-one")

    def record(run_id: str, outcome: str, **kw: Any) -> dict[str, Any]:
        return run_sidecar.record_terminal_receipt(
            AGENT, exec_root=repo, primary_root=repo, launch_info=LAUNCH, run_id=run_id, outcome=outcome, **kw
        )

    # No preflight record for the run id: neither success outcome can be written.
    for outcome in ("COMPLETE", "STAGED"):
        with pytest.raises(run_sidecar.ReceiptBindingError, match="preflight record"):
            record("no-preflight", outcome, worktree=wt, branch="chore/fix-one",
                   claimed_checks=[{"name": "self_reported", "status": "PASS"}])
    assert not (repo / ".local" / "sidecar_runs" / AGENT / "no-preflight" / "receipt.json").exists()

    # A preflight that found defects cannot be closed as COMPLETE, and not as STAGED while nothing is staged.
    _preflight(repo, "run-defects", {"agent_runtime_auditor": _failing()})
    with pytest.raises(run_sidecar.ReceiptBindingError, match="every check passed"):
        record("run-defects", "COMPLETE")
    with pytest.raises(run_sidecar.ReceiptBindingError, match="no usable provision manifest"):
        record("run-defects", "STAGED", worktree=wt, branch="chore/fix-one")
    _provisioned(repo, "run-defects", wt)
    with pytest.raises(run_sidecar.ReceiptBindingError, match="no staged manifest"):
        record("run-defects", "STAGED", worktree=wt, branch="chore/fix-one")
    with pytest.raises(run_sidecar.ReceiptBindingError, match="--worktree and --branch"):
        record("run-defects", "STAGED")
    assert not (repo / ".local" / "sidecar_runs" / AGENT / "run-defects" / "receipt.json").exists()

    # PARKED and BLOCKED stay writable, with a reason.
    for outcome in ("PARKED", "BLOCKED"):
        with pytest.raises(run_sidecar.ReceiptBindingError, match="--reason"):
            record("run-defects", outcome)
    with pytest.raises(run_sidecar.ReceiptBindingError, match="contradicts the launch mode"):
        record("run-defects", "PARKED", reason="waiting on a decision", launch="run_button")
    parked = record("run-defects", "PARKED", reason="waiting on a human decision",
                    claimed_checks=[{"name": "self_reported", "status": "PASS"}])
    assert parked["outcome"] == "PARKED" and parked["reason"] == "waiting on a human decision"
    assert parked["park_basis"] == "PREFLIGHT_DEFECTS_UNRESOLVED" and parked["clean_close"] is False
    assert parked["supplemental_checks"][0]["self_reported"] is True
    assert [c["name"] for c in parked["checks"]] == [c.name for c in run_sidecar.AGENT_SPECS[AGENT].checks]
    blocked = record("run-never-started", "BLOCKED", reason="host had no disk space")
    assert blocked["outcome"] == "BLOCKED" and blocked["preflight"] is None and blocked["clean_close"] is False

    # Confirming a COMPLETE that preflight already recorded changes nothing on disk.
    done = _preflight(repo, "run-clean")
    before = Path(done["receipt_path"]).read_bytes()
    confirmed = record("run-clean", "COMPLETE")
    assert confirmed["already_recorded"] is True and Path(done["receipt_path"]).read_bytes() == before
    assert confirmed["clean_close"] is True


def test_cli_receipt_phase_refuses_an_unbacked_complete(tmp_path: Path) -> None:
    receipts = tmp_path / "receipts"
    proc = subprocess.run(
        [sys.executable, "-B", str(REPO_ROOT / "tools" / "run_sidecar.py"), "--agent", AGENT, "--phase", "receipt",
         "--outcome", "COMPLETE", "--run-id", "made-up", "--json", "--receipts-root", str(receipts),
         "--checks-json", json.dumps([{"name": "trust_me", "status": "PASS", "exit_code": 0}])],
        cwd=str(REPO_ROOT), capture_output=True, text=True, shell=False, timeout=120, check=False,
    )
    assert proc.returncode == 1, proc.stdout + proc.stderr
    out = json.loads(proc.stdout)
    assert out["outcome"] == "BLOCKED" and "preflight record" in out["error"]
    assert not list(receipts.rglob("receipt.json"))


def test_reused_run_id_never_silently_overwrites_a_terminal_receipt(tmp_path: Path) -> None:
    repo = _init_repo(tmp_path)
    done = _preflight(repo, "run-once")
    receipt_path = Path(done["receipt_path"])
    before = receipt_path.read_bytes()

    with pytest.raises(run_sidecar.ReceiptExistsError):
        _preflight(repo, "run-once", {"agent_runtime_auditor": _failing()})
    with pytest.raises(run_sidecar.ReceiptExistsError):
        run_sidecar.record_terminal_receipt(
            AGENT, exec_root=repo, primary_root=repo, launch_info=LAUNCH, run_id="run-once",
            outcome="BLOCKED", reason="second thoughts",
        )
    assert receipt_path.read_bytes() == before

    # A BLOCKED receipt may be replaced by a rerun, but it is archived and named, never lost.
    blocked = _preflight(repo, "run-retry", {"agent_runtime_auditor": {"exit_code": 124, "status": "BLOCKED", "detail": "timed out"}})
    assert blocked["outcome"] == "BLOCKED"
    blocked_bytes = Path(blocked["receipt_path"]).read_bytes()
    retried = _preflight(repo, "run-retry")
    assert retried["outcome"] == "COMPLETE"
    receipt = json.loads(Path(retried["receipt_path"]).read_text(encoding="utf-8"))
    archived = Path(retried["receipt_path"]).with_name(receipt["supersedes"]["archived_as"])
    assert receipt["supersedes"]["outcome"] == "BLOCKED" and archived.read_bytes() == blocked_bytes
    assert receipts_audit.validate_receipt(receipt, archived.parent) == ("valid", [])


# ---------------------------------------------------------------- 4. non-vacuous evidence


@pytest.mark.parametrize(
    ("payload", "status", "needle"),
    [
        ({"is_clean": True, "status": "PASS"}, "PASS", ""),
        ({"is_clean": False, "status": "PASS"}, "FAIL", "is_clean is false"),
        ({"status": "FAIL"}, "FAIL", "status is FAIL"),
        ({"passed": False}, "FAIL", "passed is false"),
        ({"is_clean": True, "total_gaps": 2}, "FAIL", "total_gaps is 2"),
        ({"overall_status": "FAIL"}, "FAIL", "overall_status is FAIL"),
        ({"overall_status": "RUNNING"}, "BLOCKED", "still running"),
        ({"is_clean": True, "pillars": {"pillar_1_delegation_contracts": {"passed": True, "contracts_checked": 4}}}, "PASS", ""),
        ({"is_clean": True, "pillars": {"pillar_1_delegation_contracts": {"passed": True, "contracts_checked": 0}}},
         "BLOCKED", "contracts_checked is 0"),
        ({"is_clean": True, "live_canary_requested": True,
          "pillars": {OPENAI_CLI_CANARY_PILLAR: {"passed": True, "live_canary": {"executed": True}}}}, "PASS", ""),
        ({"is_clean": True, "live_canary_requested": True,
          "pillars": {OPENAI_CLI_CANARY_PILLAR: {"passed": True, "live_canary": {"executed": False}}}},
         "BLOCKED", "live_canary.executed is not true"),
        ({"is_clean": True, "release_gate_requested": True,
          "pillars": {"pillar_4_sequential_release_gate": {"passed": True, "executed": False}}},
         "BLOCKED", "release gate was requested"),
    ],
)
def test_exit_zero_is_not_pass_when_the_payload_contradicts_it(payload: dict[str, Any], status: str, needle: str) -> None:
    row, parked = _classify(_spec(), exit_code=0, status="PASS", payload=payload)
    assert row["status"] == status and parked == []
    assert needle in str(row.get("reason") or "")
    for key in ("is_clean", "status", "overall_status", "passed", "total_gaps"):
        if key in payload:
            assert row["gating"][key] == payload[key]


def test_pending_flywheel_items_and_zero_passed_tests_are_not_pass() -> None:
    cycle = {"auto_apply_dispatch": {"pending_hitl_count": 3, "auto_applied_count": 0}, "drift_alerts": []}
    row, parked = _classify(_spec(classifier="eval_flywheel_cycle"), exit_code=0, status="PASS", payload=cycle)
    assert row["status"] == "PARKED" and parked[0]["reason"] == "PENDING_FLYWHEEL_HITL"
    assert parked[0]["pending_hitl_count"] == 3 and row["gating"]["pending_hitl_count"] == 3
    idle = {"auto_apply_dispatch": {"pending_hitl_count": 0, "auto_applied_count": 0}, "drift_alerts": []}
    assert _classify(_spec(classifier="eval_flywheel_cycle"), exit_code=0, status="PASS", payload=idle)[0]["status"] == "PASS"

    pytest_spec = _spec(kind="pytest")
    skipped, _ = _classify(pytest_spec, exit_code=0, status="PASS", stdout_text="sss\n3 skipped in 0.10s\n")
    assert skipped["status"] == "BLOCKED" and "zero passed tests" in skipped["reason"]
    ran, _ = _classify(pytest_spec, exit_code=0, status="PASS", stdout_text="..\n2 passed, 1 skipped in 0.10s\n")
    assert ran["status"] == "PASS" and ran["gating"]["tests_passed"] == 2
    none_collected, _ = _classify(pytest_spec, exit_code=5, status="FAIL", stdout_text="no tests ran in 0.01s\n")
    assert none_collected["status"] == "BLOCKED" and none_collected["reason"].startswith("VACUOUS_EVIDENCE")


def test_real_script_that_exits_zero_with_a_dirty_report_cannot_complete_a_preflight(tmp_path: Path) -> None:
    repo = _init_repo(tmp_path)
    row = _run_real_check(repo, "import json\nprint(json.dumps({'is_clean': False, 'gaps': ['budget exceeded']}))\n")
    assert row["exit_code"] == 0 and row["status"] == "FAIL" and "budget exceeded" in row["detail"]

    vacuous = {"exit_code": 0, "status": "PASS",
               "payload": {"is_clean": True, "pillars": {"p1": {"passed": True, "contracts_checked": 0}}}}
    blocked = _preflight(repo, "run-vacuous", {"agent_runtime_auditor": vacuous})
    assert blocked["outcome"] == "BLOCKED" and "contracts_checked is 0" in blocked["reason"]
    dirty = _preflight(repo, "run-contradiction", {"agent_runtime_auditor": {"exit_code": 0, "status": "PASS", "payload": {"is_clean": False}}})
    assert dirty["outcome"] == "NEEDS_WORKTREE" and dirty["receipt_path"] is None


# ---------------------------------------------------------------- 5. failure routing


def test_timeout_crash_and_missing_input_are_blocked_not_needs_worktree(tmp_path: Path) -> None:
    repo = _init_repo(tmp_path)

    timed_out = _run_real_check(repo, "import time\ntime.sleep(120)\n", timeout_s=2)
    assert timed_out["status"] == "BLOCKED" and timed_out["reason"].startswith("TIMEOUT")

    crashed = _run_real_check(repo, "raise RuntimeError('database handle went away')\n")
    assert crashed["status"] == "BLOCKED" and crashed["reason"].startswith("INFRASTRUCTURE_CRASH")
    assert "database handle went away" in crashed["reason"]

    no_input = _run_real_check(repo, "open('/nonexistent/input.json', encoding='utf-8')\n")
    assert no_input["status"] == "BLOCKED" and no_input["reason"].startswith("MISSING_INPUT")

    bad_args = _run_real_check(repo, "import argparse\nargparse.ArgumentParser().parse_args(['--nope'])\n")
    assert bad_args["status"] == "BLOCKED" and "rejected its arguments" in bad_args["reason"]

    spec = _spec(target="tools/does_not_exist.py")
    raw = run_sidecar._execute_single_check(spec, exec_root=repo, py_bin=sys.executable, env=dict(os.environ))
    missing, _, _ = run_sidecar._classify_preflight_result(spec, raw, exec_root=repo)
    assert missing["status"] == "BLOCKED" and missing["reason"].startswith("MISSING_INPUT")

    defect = _run_real_check(repo, "import json, sys\nprint(json.dumps({'is_clean': False, 'gaps': ['x broke']}))\nsys.exit(1)\n")
    assert defect["status"] == "FAIL" and "reason" not in defect


def test_inner_timeouts_and_tool_reported_infrastructure_failures_are_blocked() -> None:
    only_timeouts = "FAILED tests/test_a.py::test_slow - Failed: Timeout (>60.0s) from pytest-timeout.\n1 failed in 61.2s\n"
    row, _ = _classify(_spec(kind="pytest"), exit_code=1, status="FAIL", stdout_text=only_timeouts)
    assert row["status"] == "BLOCKED" and row["reason"].startswith("INNER_TIMEOUT")
    real_failure = "FAILED tests/test_a.py::test_logic - AssertionError: 1 != 2\n1 failed, 4 passed in 1.2s\n"
    row, _ = _classify(_spec(kind="pytest"), exit_code=1, status="FAIL", stdout_text=real_failure)
    assert row["status"] == "FAIL" and "tests/test_a.py::test_logic" in row["detail"]

    graph = _spec(classifier="graph_hygiene_full_audit")
    stuck = {"overall_status": "FAIL", "groups": {}, "checks": [{"id": "qrels_coverage", "status": "TIMEOUT"}]}
    row, _ = _classify(graph, exit_code=1, status="FAIL", payload=stuck)
    assert row["status"] == "BLOCKED" and row["reason"].startswith("INNER_TIMEOUT") and "qrels_coverage is TIMEOUT" in row["reason"]
    broken = {"overall_status": "FAIL", "groups": {}, "checks": [{"id": "qrels_coverage", "status": "FAIL"}]}
    assert _classify(graph, exit_code=1, status="FAIL", payload=broken)[0]["status"] == "FAIL"
    row, _ = _classify(graph, exit_code=2, status="FAIL", payload={"status": "ALREADY_RUNNING", "error": "lock held"})
    assert row["status"] == "BLOCKED" and row["reason"].startswith("INFRASTRUCTURE_BUSY")

    row, _ = _classify(_spec(classifier="eval_flywheel_cycle"), exit_code=1, status="FAIL",
                       payload={"status": "HARD_FAIL", "error": "runtime root is missing"})
    assert row["status"] == "BLOCKED" and "runtime root is missing" in row["reason"]

    crashed_probe = {"is_clean": False, "pillars": {"pillar_1_vector_db_mcp_stdio": {
        "passed": False, "crashed": True, "gaps": ["pillar_1_vector_db_mcp_stdio probe crashed: OSError: boom"]}}}
    row, _ = _classify(_spec(), exit_code=1, status="FAIL", payload=crashed_probe)
    assert row["status"] == "BLOCKED" and row["reason"].startswith("INFRASTRUCTURE_CRASH")


def test_preflight_outcome_follows_the_check_classification(tmp_path: Path) -> None:
    repo = _init_repo(tmp_path)
    crash = {"exit_code": 1, "status": "FAIL", "payload": None, "stderr_text": 'Traceback (most recent call last):\n  File "tools/a.py", line 3, in <module>\n    run()\nOSError: disk full\n'}
    blocked = _preflight(repo, "run-crash", {"agent_runtime_auditor": crash})
    assert blocked["outcome"] == "BLOCKED" and blocked["needs_worktree"] is False
    receipt = json.loads(Path(blocked["receipt_path"]).read_text(encoding="utf-8"))
    assert receipt["outcome"] == "BLOCKED" and "disk full" in receipt["reason"]

    defects = _preflight(repo, "run-defects", {"agent_runtime_auditor": _failing()})
    assert defects["outcome"] == "NEEDS_WORKTREE" and defects["needs_worktree"] is True


# ---------------------------------------------------------------- 6. the failing check is visible


def test_failing_check_keeps_its_gating_fields_and_the_tools_own_summary(tmp_path: Path) -> None:
    repo = _init_repo(tmp_path)
    body = (
        "import json, sys\n"
        "sys.stderr.write('DeprecationWarning: unrelated noise ' * 40 + '\\n')\n"
        "print(json.dumps({'status': 'FAIL', 'is_clean': False, 'total_gaps': 2,\n"
        "                  'gaps': ['[pillar_2] supervisor retries are unbounded', '[pillar_4] event store hash chain broken']}))\n"
        "sys.exit(1)\n"
    )
    row = _run_real_check(repo, body)
    assert row["status"] == "FAIL"
    assert row["gating"]["is_clean"] is False and row["gating"]["total_gaps"] == 2 and row["gating"]["status"] == "FAIL"
    assert "supervisor retries are unbounded" in row["detail"] and "event store hash chain broken" in row["detail"]
    assert "unrelated noise" not in row["detail"]

    res = _preflight(repo, "run-visible", {"agent_runtime_auditor": _failing("supervisor retries are unbounded")})
    persisted = json.loads(Path(res["preflight_path"]).read_text(encoding="utf-8"))
    failed = next(c for c in persisted["checks"] if c["name"] == "agent_runtime_auditor")
    assert failed["gating"]["is_clean"] is False and "supervisor retries are unbounded" in failed["detail"]
    assert "supervisor retries are unbounded" in res["reason"]
    assert receipts_audit.validate_preflight_record(persisted, agent_id=AGENT, run_id="run-visible") == []


# ---------------------------------------------------------------- 7 and 8. one run, one folder; honest stage outcome


def _stage(repo: Path, wt: Path, run_id: str) -> dict[str, Any]:
    return run_sidecar.run_stage(
        AGENT, exec_root=wt, primary_root=repo, launch_info=LAUNCH, run_id=run_id, branch="chore/fix-one"
    )


def test_stage_reuses_the_preflight_run_and_staged_needs_a_current_manifest(tmp_path: Path) -> None:
    repo = _init_repo(tmp_path)
    wt = _add_worktree(repo, ".worktrees/fix_one", "chore/fix-one")
    assert run_sidecar.resolve_open_run_id(repo, AGENT) is None
    pre = _preflight(repo, "20261225T010203Z-aaa111", {"agent_runtime_auditor": _failing()})
    assert pre["outcome"] == "NEEDS_WORKTREE" and pre["receipt_path"] is None
    run_id = run_sidecar.resolve_open_run_id(repo, AGENT)
    assert run_id == "20261225T010203Z-aaa111"
    run_dir = Path(pre["preflight_path"]).parent
    manifest = run_sidecar.staged_manifest_path(repo, "chore/fix-one")
    assert manifest.name == f"{slugify_branch('chore/fix-one')}.json"

    # A worktree this run did not provision is not this run's to stage: no gate runs, nothing is submitted.
    unowned = _stage(repo, wt, run_id)
    assert unowned["outcome"] == "BLOCKED" and unowned["stage_result"] == "NOT_ATTEMPTED"
    assert unowned["reason"].startswith("NOT_PROVISIONED_BY_THIS_RUN") and unowned["checks"] == []
    # (f) The blocked stage attempt did not end the run: a retry without --run-id still finds it.
    assert run_sidecar.resolve_open_run_id(repo, AGENT) == run_id
    _provisioned(repo, run_id, wt)

    # 8. Submit exits 0 but nothing was staged: distinguishable, and never COMPLETE.
    nothing = _stage(repo, wt, run_id)
    assert nothing["outcome"] == "BLOCKED" and nothing["stage_result"] == "NOTHING_STAGED"
    assert nothing["reason"].startswith("NOTHING_STAGED") and nothing["staged_manifest"] is None
    assert Path(nothing["receipt_path"]).parent == run_dir
    assert run_sidecar.resolve_open_run_id(repo, AGENT) == run_id

    # A manifest left over from an older head of the branch is not proof either.
    (repo / ".stage_target").write_text(json.dumps({"manifest": str(manifest), "head_sha": "0" * 40}), encoding="utf-8")
    stale = _stage(repo, wt, run_id)
    assert stale["outcome"] == "BLOCKED" and stale["stage_result"] == "NOTHING_STAGED"

    # 7. Really staged: the receipt lands next to preflight.json, bound to the worktree's commit.
    (repo / ".stage_target").write_text(json.dumps({"manifest": str(manifest)}), encoding="utf-8")
    staged = _stage(repo, wt, run_id)
    assert staged["outcome"] == "STAGED" and staged["stage_result"] == "STAGED"
    assert Path(staged["receipt_path"]) == run_dir / "receipt.json" and (run_dir / "preflight.json").is_file()
    assert staged["judged"]["head_sha"] == _git(["rev-parse", "chore/fix-one"], cwd=repo)
    assert staged["staged_manifest_evidence"]["head_sha"] == staged["judged"]["head_sha"]
    assert staged["provision"]["sha256"] == receipts_audit.sha256_file(run_dir / "manifest.json")
    assert staged["supersedes"]["outcome"] == "BLOCKED"
    receipt = json.loads((run_dir / "receipt.json").read_text(encoding="utf-8"))
    assert receipts_audit.validate_receipt(receipt, run_dir, repo_root=repo) == ("valid", [])
    assert run_sidecar.resolve_open_run_id(repo, AGENT) is None
    assert sorted(p.name for p in (repo / ".local" / "sidecar_runs" / AGENT).iterdir()) == [run_id]


def test_stage_after_a_clean_preflight_is_refused(tmp_path: Path) -> None:
    repo = _init_repo(tmp_path)
    wt = _add_worktree(repo, ".worktrees/fix_one", "chore/fix-one")
    _preflight(repo, "run-clean")
    with pytest.raises(run_sidecar.ReceiptExistsError):
        _stage(repo, wt, "run-clean")


def test_cli_stage_without_a_run_id_or_an_open_run_does_not_invent_one(tmp_path: Path) -> None:
    """Nothing was started, so the refusal is reported and no run folder is created under a made-up id."""
    receipts = tmp_path / "receipts"
    proc = subprocess.run(
        [sys.executable, "-B", str(REPO_ROOT / "tools" / "run_sidecar.py"), "--agent", AGENT, "--phase", "stage",
         "--json", "--receipts-root", str(receipts)],
        cwd=str(REPO_ROOT), capture_output=True, text=True, shell=False, timeout=120, check=False,
    )
    assert proc.returncode == 1, proc.stdout + proc.stderr
    out = json.loads(proc.stdout)
    assert out["outcome"] == "BLOCKED" and out["error"].startswith("RUN_ID_REQUIRED")
    assert out["receipt_path"] is None and "run_id" not in out
    assert not receipts.exists() or not any(receipts.rglob("*"))


# ---------------------------------------------------------------- repair: the report is found wherever it sits


def _whole_stdout_as_one_object(stdout: str) -> dict[str, Any] | None:
    """The rule the launcher used to apply: a report exists only when it is the last thing on stdout."""
    stripped = stdout.strip()
    idx = stripped.find("{")
    while idx != -1:
        try:
            parsed = json.loads(stripped[idx:])
        except json.JSONDecodeError:
            idx = stripped.find("{", idx + 1)
            continue
        return parsed if isinstance(parsed, dict) else None
    return None


_DIRTY = "{'is_clean': False, 'gaps': ['contract x broke']}"


@pytest.mark.parametrize(
    ("label", "body"),
    [
        ("trailing_log_line", f"import json\nprint(json.dumps({_DIRTY}))\nprint('[done] audit finished')\n"),
        ("second_object_after_it", f"import json\nprint(json.dumps({_DIRTY}, indent=2))\nprint('{{}}')\n"),
        ("log_line_with_a_brace_after_it", f"import json\nprint(json.dumps({_DIRTY}))\nprint('cache {{stale}} dropped')\n"),
    ],
)
def test_report_followed_by_other_output_is_still_read(tmp_path: Path, label: str, body: str) -> None:
    repo = _init_repo(tmp_path)
    (repo / "tools" / "fake_check.py").write_text(body, encoding="utf-8")
    spec = _spec()
    raw = run_sidecar._execute_single_check(
        spec, exec_root=repo, py_bin=sys.executable, env=run_sidecar.build_subprocess_env(repo, AGENT)
    )
    stdout = raw["stdout_text"]
    # Old: the whole tail had to parse, so this output carried no report at all and exit 0 was believed.
    assert _whole_stdout_as_one_object(stdout) in (None, {}), label
    assert run_sidecar.find_json_reports(stdout)[0] == {"is_clean": False, "gaps": ["contract x broke"]}
    row, _parked, _ = run_sidecar._classify_preflight_result(spec, raw, exec_root=repo)
    assert row["exit_code"] == 0 and row["status"] == "FAIL", label
    assert "contract x broke" in row["detail"] and row["gating"]["is_clean"] is False


def test_report_after_a_progress_line_or_on_stderr_and_no_report_at_all(tmp_path: Path) -> None:
    repo = _init_repo(tmp_path)
    progress = _run_real_check(repo, f"import json\nprint('[1/3] scanning {{a}}')\nprint(json.dumps({_DIRTY}))\n")
    assert progress["status"] == "FAIL" and "contract x broke" in progress["detail"]

    on_stderr = _run_real_check(
        repo, "import json, sys\nprint(json.dumps({'is_clean': False, 'status': 'FAIL'}), file=sys.stderr)\n"
    )
    assert on_stderr["status"] == "FAIL" and on_stderr["gating"]["report_stream"] == "stderr"

    # What "printed no report" means is decided per check kind; none of them is a pass.
    silent = _run_real_check(repo, "pass\n")
    assert silent["exit_code"] == 0 and silent["status"] == "BLOCKED" and "no output at all" in silent["reason"]

    (repo / "tools" / "fake_check.py").write_text("print('[PASS] everything looks fine')\n", encoding="utf-8")
    env = run_sidecar.build_subprocess_env(repo, AGENT)
    text_spec, json_spec = _spec(), _spec(args=("--json",))
    assert run_sidecar.expects_json_report(json_spec) and not run_sidecar.expects_json_report(text_spec)
    as_text, _, _ = run_sidecar._classify_preflight_result(
        text_spec, run_sidecar._execute_single_check(text_spec, exec_root=repo, py_bin=sys.executable, env=env), exec_root=repo
    )
    as_json, _, _ = run_sidecar._classify_preflight_result(
        json_spec, run_sidecar._execute_single_check(json_spec, exec_root=repo, py_bin=sys.executable, env=env), exec_root=repo
    )
    assert as_text["status"] == "PASS"  # a text linter that says what it did
    assert as_json["status"] == "BLOCKED" and "no JSON report" in as_json["reason"]  # asked for a report, gave none

    empty_stdout_pytest, _ = _classify(_spec(kind="pytest"), exit_code=0, status="PASS", stdout_text="")
    assert empty_stdout_pytest["status"] == "BLOCKED" and "zero passed tests" in empty_stdout_pytest["reason"]
    printed_by_a_test = "summary: 12 passed earlier\ns\n1 skipped in 0.02s\n"
    fooled, _ = _classify(_spec(kind="pytest"), exit_code=0, status="PASS", stdout_text=printed_by_a_test)
    assert fooled["status"] == "BLOCKED" and fooled["gating"]["tests_passed"] == 0


# ---------------------------------------------------------------- repair: every verdict-bearing field counts

_GATE = "pillar_4_sequential_release_gate"
_GRAPH_OK_GROUPS = {"graph_hygiene": {"status": "PASS"}, "retrieval_qrels": {"status": "PASS"}}


@pytest.mark.parametrize(
    ("payload", "classifier", "new", "needle"),
    [
        # Every row was PASS under the previous rules (exit code 0, fields not read or read too narrowly).
        ({"pillars": {"p1": {"passed": False, "gaps": ["retries unbounded"]}}}, "default", "FAIL", "retries unbounded"),
        ({"pillars": {"p1": {"passed": False}}}, "default", "FAIL", "pillar p1 did not pass"),
        ({"gaps": ["something is broken"]}, "default", "FAIL", "something is broken"),
        ({"violations": ["v1"], "status": "PASS"}, "default", "FAIL", "v1"),
        ({"finding_count": 3, "findings": [{"detail": "d1"}]}, "default", "FAIL", "d1"),
        ({"gate_status": "FAIL", "failures": ["topic_leak"]}, "default", "FAIL", "gate_status is FAIL"),
        ({"is_clean": 0}, "default", "FAIL", "is_clean is 0"),
        ({"is_clean": "false"}, "default", "FAIL", "is_clean is false"),
        ({"passed": 0}, "default", "FAIL", "passed is 0"),
        ({"status": "FAILED"}, "default", "FAIL", "status is FAILED"),
        ({"status": "fail"}, "default", "FAIL", "status is fail"),
        ({"total_gaps": "3"}, "default", "FAIL", "total_gaps is 3"),
        ({"status": "ERROR"}, "default", "BLOCKED", "INFRASTRUCTURE_CRASH"),
        ({"overall_status": "HARD_FAIL"}, "default", "BLOCKED", "INFRASTRUCTURE_CRASH"),
        ({"overall_status": "TIMEOUT"}, "default", "BLOCKED", "INNER_TIMEOUT"),
        ({"status": "NOT_CHECKED"}, "default", "BLOCKED", "MISSING_INPUT"),
        ({"status": "SOMETHING_ELSE"}, "default", "BLOCKED", "not a pass verdict"),
        ({}, "default", "BLOCKED", "empty object"),
        ({"is_clean": True, "pillars": {"p1": {"contracts_checked": 0}, "p2": {"contracts_checked": 5}}},
         "default", "BLOCKED", "p1.contracts_checked is 0"),
        ({"is_clean": True, "pillars": {"p1": {"contracts_checked": 5}, "p2": {"contracts_checked": "0"}}},
         "default", "BLOCKED", "p2.contracts_checked is 0"),
        ({"is_clean": True, "contracts_checked": 0}, "default", "BLOCKED", "contracts_checked is 0"),
        ({"is_clean": True, "release_gate_requested": True, "pillars": {}}, "default", "BLOCKED", "release gate was requested"),
        ({"is_clean": True, "release_gate_requested": True, "pillars": {_GATE: {"passed": True, "executed": None}}},
         "default", "BLOCKED", "release gate was requested"),
        ({"is_clean": True, "live_canary_requested": "true", "pillars": {}}, "default", "BLOCKED", "live_canary.executed is not true"),
        ({"overall_status": "PASS", "groups": _GRAPH_OK_GROUPS, "checks": [{"id": "a", "status": "TIMEOUT"}]},
         "graph_hygiene_full_audit", "BLOCKED", "inner check a is TIMEOUT"),
        ({"overall_status": "PASS", "groups": _GRAPH_OK_GROUPS, "checks": [{"id": "a", "status": "FAIL"}]},
         "graph_hygiene_full_audit", "FAIL", "inner check a is FAIL"),
        ({"overall_status": "PASS", "groups": {"graph_hygiene": {"status": "FAIL"}}},
         "graph_hygiene_full_audit", "FAIL", "group graph_hygiene is FAIL"),
        ({"overall_status": "PASS_WITH_LABEL_GAP"}, "default", "BLOCKED", "human-only work remains"),
    ],
)
def test_exit_zero_with_any_verdict_field_against_it_is_not_pass(
    payload: dict[str, Any], classifier: str, new: str, needle: str
) -> None:
    row, parked = _classify(_spec(classifier=classifier), exit_code=0, status="PASS", payload=payload)
    assert row["status"] == new != "PASS" and parked == []
    assert needle in f"{row.get('reason')} {row.get('detail')}"


def test_release_gate_and_canary_rules_are_symmetric_and_one_pillar_never_hides_another() -> None:
    for requested, pillar in (("release_gate_requested", _GATE), ("live_canary_requested", OPENAI_CLI_CANARY_PILLAR)):
        def shape(executed: Any, *, absent: bool = False) -> dict[str, Any]:
            inner = {"executed": executed} if pillar == _GATE else {"live_canary": {"executed": executed}}
            return {"is_clean": True, requested: True, "pillars": {} if absent else {pillar: {"passed": True, **inner}}}

        assert _classify(_spec(), exit_code=0, status="PASS", payload=shape(True))[0]["status"] == "PASS", requested
        for bad in (shape(False), shape(None), shape("yes"), shape(True, absent=True)):
            assert _classify(_spec(), exit_code=0, status="PASS", payload=bad)[0]["status"] == "BLOCKED", (requested, bad)

    report = {"is_clean": True, "pillars": {"a": {"contracts_checked": 0}, "b": {"contracts_checked": 7}}}
    gating = run_sidecar.extract_gating_fields(report)
    assert gating["contracts_checked_by_pillar"] == {"a": 0, "b": 7} and gating["contracts_checked"] == 0
    reordered = {"is_clean": True, "pillars": {"b": {"contracts_checked": 7}, "a": {"contracts_checked": 0}}}
    assert run_sidecar.extract_gating_fields(reordered)["contracts_checked"] == 0
    for shape_ in (report, reordered):
        assert _classify(_spec(), exit_code=0, status="PASS", payload=shape_)[0]["status"] == "BLOCKED"
    healthy = {"is_clean": True, "pillars": {"a": {"contracts_checked": 3}, "b": {"contracts_checked": 7}}}
    assert _classify(_spec(), exit_code=0, status="PASS", payload=healthy)[0]["status"] == "PASS"


@pytest.mark.parametrize("classifier", ["eval_flywheel_cycle", "default"])
@pytest.mark.parametrize("auto_applied", [0, 1, 5])
def test_pending_human_items_park_whatever_was_auto_applied(classifier: str, auto_applied: int) -> None:
    """Previously only `auto_applied_count == 0` with no drift alerts parked; anything else was PASS."""
    cycle = {"auto_apply_dispatch": {"pending_hitl_count": 3, "auto_applied_count": auto_applied}, "drift_alerts": []}
    row, parked = _classify(_spec(classifier=classifier), exit_code=0, status="PASS", payload=cycle)
    assert row["status"] == "PARKED" and parked[0]["pending_hitl_count"] == 3

    with_drift = {**cycle, "drift_alerts": [{"detector": "rolling_window"}]}
    row, parked = _classify(_spec(classifier=classifier), exit_code=0, status="PASS", payload=with_drift)
    assert row["status"] == "FAIL" and parked == [] and "drift_alerts lists 1" in row["reason"]


def test_flywheel_pending_exit_code_three_parks_only_for_the_flywheel_check() -> None:
    cycle = {"auto_apply_dispatch": {"pending_hitl_count": 2, "auto_applied_count": 4}, "drift_alerts": []}
    row, parked = _classify(_spec(classifier="eval_flywheel_cycle"), exit_code=3, status="FAIL", payload=cycle)
    assert row["status"] == "PARKED" and parked[0]["reason"] == "PENDING_FLYWHEEL_HITL"
    row, parked = _classify(_spec(), exit_code=3, status="FAIL", payload=cycle)
    assert row["status"] == "FAIL" and parked == []


# ---------------------------------------------------------------- repair: routing reads structure, not words

_TIMEOUT_LOG = "warn: cache warmup timed out after 5s, continuing\n"


@pytest.mark.parametrize(
    ("label", "payload", "stdout_prefix"),
    [
        ("violations", {"is_clean": False, "status": "FAIL", "violations": ["contract X missing owner"]}, ""),
        ("gaps_after_progress_line", {"is_clean": False, "gaps": ["contract X missing owner"]}, "[1/3] scanning\n"),
        ("failed_pillar_with_issues", {"pillars": {"p1": {"passed": False}}, "issues": ["contract X missing owner"]}, ""),
        ("defect_next_to_a_real_inner_timeout",
         {"is_clean": False, "gaps": ["contract X missing owner", "probe timed out after 30s"]}, ""),
    ],
)
def test_a_real_defect_is_fail_even_when_a_time_limit_was_also_hit(
    label: str, payload: dict[str, Any], stdout_prefix: str
) -> None:
    """Previously the words "timed out after 5s" in a log line turned these into BLOCKED INNER_TIMEOUT."""
    row, _ = _classify(_spec(), exit_code=1, status="FAIL",
                       stdout_text=stdout_prefix + json.dumps(payload) + "\n", stderr_text=_TIMEOUT_LOG)
    assert row["status"] == "FAIL" and "reason" not in row, label
    assert "contract X missing owner" in row["detail"]


def test_the_words_timed_out_in_a_log_line_decide_nothing() -> None:
    clean = {"is_clean": True, "status": "PASS"}
    row, _ = _classify(_spec(), exit_code=0, status="PASS", stdout_text=json.dumps(clean), stderr_text=_TIMEOUT_LOG)
    assert row["status"] == "PASS"
    # Exit 1 with nothing structured to explain it is the check failing; the log line is not evidence either way.
    row, _ = _classify(_spec(), exit_code=1, status="FAIL", stdout_text="[FAIL] 2 violations\n", stderr_text=_TIMEOUT_LOG)
    assert row["status"] == "FAIL" and "reason" not in row


def test_crash_or_missing_input_after_a_parsed_report_is_still_infrastructure(tmp_path: Path) -> None:
    """Previously any parsed JSON object switched crash detection off, so these were FAIL (NEEDS_WORKTREE)."""
    repo = _init_repo(tmp_path)
    crashed = _run_real_check(repo, "import json\nprint(json.dumps({'progress': 1}))\nraise RuntimeError('db handle went away')\n")
    assert crashed["status"] == "BLOCKED" and crashed["reason"].startswith("INFRASTRUCTURE_CRASH")
    assert "db handle went away" in crashed["reason"]

    no_input = _run_real_check(
        repo, "import json\nprint(json.dumps({'stage': 'load'}))\nopen('/nonexistent/x.json', encoding='utf-8')\n"
    )
    assert no_input["status"] == "BLOCKED" and no_input["reason"].startswith("MISSING_INPUT")

    inner_limit = _run_real_check(
        repo,
        "import subprocess, sys\n"
        "subprocess.run([sys.executable, '-c', 'import time; time.sleep(30)'], timeout=1, check=True)\n",
    )
    assert inner_limit["status"] == "BLOCKED" and inner_limit["reason"].startswith("INNER_TIMEOUT")

    # A report that names a defect and then a crash: the defect was reported, so it is a defect.
    both = _run_real_check(
        repo, "import json\nprint(json.dumps({'is_clean': False, 'gaps': ['x broke']}))\nraise RuntimeError('boom')\n"
    )
    assert both["status"] == "FAIL" and "x broke" in both["detail"]

    # A traceback that was only logged on the way is not the exception that ended the process.
    logged = "Traceback (most recent call last):\n  File \"a.py\", line 1, in <module>\nValueError: retried\n[FAIL] 3 violations\n"
    assert run_sidecar.uncaught_exception(logged) is None
    row, _ = _classify(_spec(), exit_code=1, status="FAIL", stdout_text="", stderr_text=logged)
    assert row["status"] == "FAIL"


@pytest.mark.parametrize(
    "gap",
    [
        "vector_db probe failed: TimeoutExpired",
        "timeout: probe timed out after 30 seconds",
        "[pillar_1] timeout: vector_db_server.py timed out after 30s (rc 124)",
        "judge call ended: TimeoutError",
        "probe failed: httpx.ReadTimeout",
        "probe failed: socket.timeout: timed out",
    ],
)
def test_inner_timeout_forms_reported_by_the_tool_are_blocked(gap: str) -> None:
    """A time limit is read from the item's tag or from the exception class it quotes, never from its wording."""
    row, _ = _classify(_spec(), exit_code=1, status="FAIL", payload={"is_clean": False, "status": "FAIL", "gaps": [gap]})
    assert row["status"] == "BLOCKED" and row["reason"].startswith("INNER_TIMEOUT") and gap in row["reason"]


def test_pytest_inner_timeouts_are_read_from_pytests_own_failure_lines(tmp_path: Path) -> None:
    inner = ("FAILED tests/test_inner.py::test_probe - subprocess.TimeoutExpired: Command '['/usr/bin/python', '-c', "
             "'import time;time.sl...\n1 failed in 1.20s\n")
    row, _ = _classify(_spec(kind="pytest"), exit_code=1, status="FAIL", stdout_text=inner)
    assert row["status"] == "BLOCKED" and row["reason"].startswith("INNER_TIMEOUT")

    mixed = inner.replace("1 failed", "2 failed") + ""
    mixed = "FAILED tests/test_a.py::test_logic - AssertionError: 1 != 2\n" + mixed
    row, _ = _classify(_spec(kind="pytest"), exit_code=1, status="FAIL", stdout_text=mixed)
    assert row["status"] == "FAIL" and "tests/test_a.py::test_logic" in row["detail"]

    # A test that merely prints the words is not a timeout.
    chatty = "retry timed out after 2s\nFAILED tests/test_a.py::test_logic - AssertionError: 1 != 2\n1 failed in 0.20s\n"
    row, _ = _classify(_spec(kind="pytest"), exit_code=1, status="FAIL", stdout_text=chatty)
    assert row["status"] == "FAIL"

    # pytest-timeout's thread method ends the process: no failure line, only its banner. Run it for real.
    (tmp_path / "test_sleep.py").write_text("import time\n\n\ndef test_slow():\n    time.sleep(60)\n", encoding="utf-8")
    spec = _spec(kind="pytest", target="test_sleep.py", timeout_s=120,
                 args=("test_sleep.py", "-q", "-p", "no:cacheprovider", "--timeout=2", "--timeout-method=thread"))
    raw = run_sidecar._execute_single_check(
        spec, exec_root=tmp_path, py_bin=sys.executable, env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1"}
    )
    row, _, _ = run_sidecar._classify_preflight_result(spec, raw, exec_root=tmp_path)
    assert raw["exit_code"] != 0 and row["status"] == "BLOCKED", raw.get("stdout_text")
    assert row["reason"].startswith("INNER_TIMEOUT") and "thread method" in row["reason"]


def test_outer_timeout_and_missing_script_stay_blocked_regression_guard(tmp_path: Path) -> None:
    """Regression guard, not proof of a change: the executor already blocked both before the routing rules moved."""
    repo = _init_repo(tmp_path)
    timed_out = _run_real_check(repo, "import time\ntime.sleep(120)\n", timeout_s=2)
    assert timed_out["status"] == "BLOCKED" and timed_out["reason"].startswith("TIMEOUT") and timed_out["exit_code"] == 124
    spec = _spec(target="tools/does_not_exist.py")
    raw = run_sidecar._execute_single_check(spec, exec_root=repo, py_bin=sys.executable, env=dict(os.environ))
    assert raw["exit_code"] == 127
    assert run_sidecar._classify_preflight_result(spec, raw, exec_root=repo)[0]["reason"].startswith("MISSING_INPUT")


# ---------------------------------------------------------------- repair: an unread input is not a code defect

_POOL = "data/qrels/qrels_authentic_candidate_pool.v1.json"


def test_missing_gitignored_input_is_blocked_missing_input_not_needs_worktree(tmp_path: Path) -> None:
    """The QRELS candidate pool is gitignored and absent from a Claude desktop worktree: that is not a defect."""
    graph = _spec(classifier="graph_hygiene_full_audit")
    unread = {
        "status": "COMPLETE", "overall_status": "NOT_CHECKED",
        "groups": {"graph_hygiene": {"status": "PASS"},
                   "retrieval_qrels": {"status": "NOT_CHECKED", "reason": "MISSING_INPUT"}},
        "checks": [{"id": "graph_hygiene", "status": "PASS"}, {"id": "retrieval_surface", "status": "NOT_CHECKED"}],
        "missing_inputs": [{"check": "retrieval_surface", "input": _POOL}],
    }
    row, parked = _classify(graph, exit_code=3, status="FAIL", payload=unread)
    assert row["status"] == "BLOCKED" and row["reason"].startswith("MISSING_INPUT") and parked == []
    assert _POOL in row["reason"] and row["gating"]["missing_inputs"] == [_POOL]

    # The auditor's own report, built by its own folding code: every failure it lists is an input it could not
    # read, and it says so in a field (`missing_inputs`), which is what routes it.
    from tools import retrieval_surface_auditor as retrieval

    unread_input = retrieval._missing_input("qrels_authentic_candidate_pool", Path("/checkout") / _POOL)
    pillars = {"pillar_1": {"passed": True, "gaps": []},
               "pillar_8": {"passed": False, "gaps": [], "missing_inputs": [unread_input]}}
    direct = {**retrieval.summarize_pillars(pillars), "pillars": pillars}
    assert direct["status"] == "NOT_CHECKED" and direct["total_gaps"] == 1 and "not checked" in direct["gaps"][0]
    row, _ = _classify(_spec(), exit_code=1, status="FAIL", payload=direct)
    assert row["status"] == "BLOCKED" and row["reason"].startswith("MISSING_INPUT")
    # A real defect in another pillar beside the unread input is a defect.
    pillars_bad = {**pillars, "pillar_1": {"passed": False, "gaps": ["hybrid ranker dropped the lexical leg"]}}
    mixed = {**retrieval.summarize_pillars(pillars_bad), "pillars": pillars_bad}
    row, _ = _classify(_spec(), exit_code=1, status="FAIL", payload=mixed)
    assert row["status"] == "FAIL" and "lexical leg" in row["detail"]

    # A real defect next to the unread input is still a defect, and a label gap next to it does not park.
    with_defect = {**unread, "overall_status": "FAIL",
                   "checks": [*unread["checks"], {"id": "qrels_coverage", "status": "FAIL"}]}
    assert _classify(graph, exit_code=1, status="FAIL", payload=with_defect)[0]["status"] == "FAIL"
    gap_beside_unread = {**unread, "overall_status": "PASS_WITH_LABEL_GAP"}
    row, parked = _classify(graph, exit_code=0, status="PASS", payload=gap_beside_unread)
    assert row["status"] == "BLOCKED" and parked == []

    repo = _init_repo(tmp_path)
    blocked = _preflight(repo, "run-unread", {"agent_runtime_auditor": {"exit_code": 1, "status": "FAIL", "payload": direct}})
    assert blocked["outcome"] == "BLOCKED" and blocked["needs_worktree"] is False


def test_label_gap_parks_only_a_run_in_which_nothing_else_went_wrong() -> None:
    graph = _spec(classifier="graph_hygiene_full_audit")
    groups = {"graph_hygiene": {"status": "PASS"}, "retrieval_qrels": {"status": "NEEDS_LABELS", "labels_have": 40}}
    clean_gap = {"status": "COMPLETE", "overall_status": "PASS_WITH_LABEL_GAP", "groups": groups,
                 "checks": [{"id": "graph_hygiene", "status": "PASS"}, {"id": "qrels_coverage", "status": "NEEDS_LABELS"}]}
    row, parked = _classify(graph, exit_code=0, status="PASS", payload=clean_gap)
    assert row["status"] == "PARKED" and parked[0]["reason"] == "QRELS_NEEDS_LABELS" and parked[0]["labels_have"] == 40

    # Previously the park ran before the exit code and the inner statuses were looked at.
    inconsistent = {"overall_status": "PASS_WITH_LABEL_GAP", "checks": [{"id": "graph_hygiene", "status": "FAIL"}],
                    "groups": {"graph_hygiene": {"status": "FAIL"}, "retrieval_qrels": {"status": "NEEDS_LABELS"}}}
    row, parked = _classify(graph, exit_code=1, status="FAIL", payload=inconsistent)
    assert row["status"] == "FAIL" and parked == []
    other_failure = {"overall_status": "FAIL", "groups": groups, "checks": [{"id": "x", "status": "FAIL"}]}
    row, parked = _classify(graph, exit_code=1, status="FAIL", payload=other_failure)
    assert row["status"] == "FAIL" and parked == []


# ---------------------------------------------------------------- repair: worktree and STAGED are proven with git


def test_remediation_worktree_is_proven_with_git_not_by_its_path(tmp_path: Path) -> None:
    repo = _init_repo(tmp_path)
    wt = _add_worktree(repo, ".worktrees/fix_one", "chore/fix-one")
    plain = repo / ".worktrees" / "not-a-worktree"
    plain.mkdir()
    foreign = _init_repo(repo / ".worktrees", name="foreign-clone")
    marker = tmp_path / "foreign_gate_ran"
    (foreign / "tools" / "validate_sidecar_separation.py").write_text(
        f"from pathlib import Path\nPath({str(marker)!r}).write_text('ran', encoding='utf-8')\n", encoding="utf-8"
    )

    # By path all three sit under .worktrees/; git lists only one of them as a worktree of this repository.
    for path in (wt, plain, foreign):
        assert run_sidecar._checkout_location(path, repo) == run_sidecar.CHECKOUT_REMEDIATION_WORKTREE
    assert run_sidecar.classify_checkout(wt, repo) == run_sidecar.CHECKOUT_REMEDIATION_WORKTREE
    assert run_sidecar.classify_checkout(plain, repo) is None
    assert run_sidecar.classify_checkout(foreign, repo) is None
    assert run_sidecar.require_remediation_worktree(wt, repo, phase="stage") == wt
    with pytest.raises(run_sidecar.RepoContainmentError, match="not a git checkout of its own"):
        run_sidecar.require_remediation_worktree(plain, repo, phase="stage")
    with pytest.raises(run_sidecar.RepoContainmentError, match="belongs to the repository at"):
        run_sidecar.require_remediation_worktree(foreign, repo, phase="stage")

    _preflight(repo, "run-foreign", {"agent_runtime_auditor": _failing()})
    _provisioned(repo, "run-foreign", foreign, branch="main")
    with pytest.raises(run_sidecar.RepoContainmentError):
        run_sidecar.run_stage(AGENT, exec_root=foreign, primary_root=repo, launch_info=LAUNCH, run_id="run-foreign",
                              worktree=foreign, branch="chore/anything")
    assert not marker.exists()  # the unrelated repository's gate script never ran
    assert run_sidecar.git_checkout_state(foreign, primary_root=repo)["checkout_kind"] is None


def test_staged_receipt_is_bound_to_this_runs_branch_worktree_and_commit(tmp_path: Path) -> None:
    repo = _init_repo(tmp_path)
    wt = _add_worktree(repo, ".worktrees/fix_one", "chore/fix-one")
    other_wt = _add_worktree(repo, ".worktrees/other", "fix/other-agent-work")
    plain = repo / ".worktrees" / "not-a-worktree"
    plain.mkdir()

    def staged_manifest(branch: str) -> None:
        path = run_sidecar.staged_manifest_path(repo, branch)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"branch": branch, "head_sha": _git(["rev-parse", branch], cwd=repo)}), encoding="utf-8")

    def record(run_id: str, worktree: Path, branch: str) -> dict[str, Any]:
        return run_sidecar.record_terminal_receipt(
            AGENT, exec_root=repo, primary_root=repo, launch_info=LAUNCH, run_id=run_id, outcome="STAGED",
            worktree=worktree, branch=branch,
        )

    # Another run genuinely staged its own branch earlier.
    _preflight(repo, "run-other", {"agent_runtime_auditor": _failing()})
    _provisioned(repo, "run-other", other_wt, branch="fix/other-agent-work")
    staged_manifest("fix/other-agent-work")

    # This run found defects, fixed and staged nothing, and claims the other run's branch.
    _preflight(repo, "run-mine", {"agent_runtime_auditor": _failing()})
    with pytest.raises(run_sidecar.RepoContainmentError, match="not a git checkout of its own"):
        record("run-mine", plain, "fix/other-agent-work")  # previously ALLOWED: a plain directory, judged = primary HEAD
    with pytest.raises(run_sidecar.ReceiptBindingError, match="no usable provision manifest"):
        record("run-mine", other_wt, "fix/other-agent-work")  # a real worktree, but not provisioned by this run
    _provisioned(repo, "run-mine", wt)
    with pytest.raises(run_sidecar.ReceiptBindingError, match="names branch 'chore/fix-one'"):
        record("run-mine", other_wt, "fix/other-agent-work")
    # Its own worktree, but passing the other run's (staged) branch name.
    _provisioned(repo, "run-mine", wt, branch="fix/other-agent-work")
    with pytest.raises(run_sidecar.ReceiptBindingError, match="not on the staged branch"):
        record("run-mine", wt, "fix/other-agent-work")
    assert not (repo / ".local" / "sidecar_runs" / AGENT / "run-mine" / "receipt.json").exists()

    # Its own branch, staged at an older commit than the worktree now holds: the manifest proves nothing.
    _provisioned(repo, "run-mine", wt)
    staged_manifest("chore/fix-one")
    (wt / "later.txt").write_text("more work\n", encoding="utf-8")
    _git(["add", "."], cwd=wt)
    _git(["commit", "-m", "later"], cwd=wt)
    with pytest.raises(run_sidecar.ReceiptBindingError, match="names commit"):
        record("run-mine", wt, "chore/fix-one")

    staged_manifest("chore/fix-one")
    done = record("run-mine", wt, "chore/fix-one")
    run_dir = Path(done["receipt_path"]).parent
    assert done["outcome"] == "STAGED" and done["judged"]["head_sha"] == _git(["rev-parse", "HEAD"], cwd=wt)
    assert done["judged"]["head_sha"] != _git(["rev-parse", "HEAD"], cwd=repo)
    assert receipts_audit.validate_receipt(json.loads((run_dir / "receipt.json").read_text(encoding="utf-8")),
                                           run_dir, repo_root=repo) == ("valid", [])
    # The other run's own receipt for its own branch is still writable.
    assert record("run-other", other_wt, "fix/other-agent-work")["outcome"] == "STAGED"


# ---------------------------------------------------------------- repair: a park that closes nothing says so


def test_parked_over_defects_or_over_nothing_is_recorded_distinctly_and_flagged(tmp_path: Path) -> None:
    repo = _init_repo(tmp_path)
    root = repo / ".local" / "sidecar_runs"

    def record(run_id: str, **kw: Any) -> dict[str, Any]:
        return run_sidecar.record_terminal_receipt(
            AGENT, exec_root=repo, primary_root=repo, launch_info=LAUNCH, run_id=run_id, outcome="PARKED", **kw
        )

    # A park the preflight itself reached on a human queue is a clean close.
    queued = _preflight(repo, "run-queue", {"agent_runtime_auditor": {
        "exit_code": 0, "status": "PASS", "payload": {"auto_apply_dispatch": {"pending_hitl_count": 2}}}})
    assert queued["outcome"] == "PARKED"
    queue_receipt = json.loads(Path(queued["receipt_path"]).read_text(encoding="utf-8"))
    assert queue_receipt["park_basis"] == "HUMAN_QUEUE" and run_sidecar.is_clean_close(queue_receipt)
    clean = receipts_audit.audit_receipts(root, repo_root=repo, agent_ids=[AGENT])
    assert clean["status"] == "PASS"

    # Parked over a preflight that found defects, with nothing fixed: written, but as exactly that.
    _preflight(repo, "run-defects", {"agent_runtime_auditor": _failing()})
    over_defects = record("run-defects", reason="operator will look later")
    assert over_defects["outcome"] == "PARKED" and over_defects["park_basis"] == "PREFLIGHT_DEFECTS_UNRESOLVED"
    assert over_defects["clean_close"] is False

    # Parked with no preflight and nothing executed: a bare claim.
    bare = record("run-bare", reason="will look later")
    assert bare["park_basis"] == "NOTHING_EXECUTED" and bare["checks"] == [] and bare["clean_close"] is False

    # Parked over a preflight that reached no verdict.
    _preflight(repo, "run-blocked", {"agent_runtime_auditor": {"exit_code": 124, "status": "BLOCKED", "detail": "timed out"}})
    no_verdict = record("run-blocked", reason="parking it")
    assert no_verdict["park_basis"] == "PREFLIGHT_NO_VERDICT" and no_verdict["clean_close"] is False

    report = receipts_audit.audit_receipts(root, repo_root=repo, agent_ids=[AGENT])
    flagged = [f for f in report["findings"] if f["type"] == "PARKED_NOT_A_CLEAN_CLOSE"]
    assert report["status"] == "FAIL" and len(flagged) == 1 and report["totals"]["invalid"] == 0
    newest = report["agents"][AGENT]["newest_valid"]
    assert flagged[0]["run_id"] == newest["run_id"] and newest["park_basis"] != "HUMAN_QUEUE"

    # Relabelling the basis by hand does not survive the audit: the basis is derived from what is on disk.
    path = root / AGENT / "run-defects" / "receipt.json"
    doc = json.loads(path.read_text(encoding="utf-8"))
    path.write_text(json.dumps(receipts_audit.seal({**doc, "park_basis": "HUMAN_QUEUE"})), encoding="utf-8")
    kind, problems = receipts_audit.validate_receipt(json.loads(path.read_text(encoding="utf-8")), path.parent)
    assert kind == "invalid" and "PREFLIGHT_DEFECTS_UNRESOLVED" in " ".join(problems)


def _cli(args: list[str], cwd: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-B", str(REPO_ROOT / "tools" / "run_sidecar.py"), "--agent", AGENT, *args],
        cwd=str(cwd), capture_output=True, text=True, shell=False, timeout=120, check=False,
    )


def test_cli_bare_parked_claim_is_written_as_nothing_executed_and_exits_nonzero(tmp_path: Path) -> None:
    receipts = tmp_path / "receipts"
    proc = _cli(["--phase", "receipt", "--outcome", "PARKED", "--reason", "will look later", "--json",
                 "--receipts-root", str(receipts)], REPO_ROOT)
    out = json.loads(proc.stdout)
    assert proc.returncode == 1, proc.stdout + proc.stderr  # previously 0 with "[PARKED] receipt written"
    assert out["outcome"] == "PARKED" and out["park_basis"] == "NOTHING_EXECUTED" and out["clean_close"] is False
    report = receipts_audit.audit_receipts(receipts, repo_root=REPO_ROOT, agent_ids=[AGENT], max_age_days=7)
    assert sorted(f["type"] for f in report["findings"]) == ["PARKED_NOT_A_CLEAN_CLOSE", "STALE_OR_MISSING_RECEIPT"]


# ---------------------------------------------------------------- repair: read-only detect, and a run that survives


def test_detect_from_a_wrong_directory_writes_nothing(tmp_path: Path) -> None:
    other = _init_repo(tmp_path, name="other_project")
    receipts = tmp_path / "receipts"
    detect = _cli(["--phase", "detect", "--json", "--receipts-root", str(receipts)], other)
    out = json.loads(detect.stdout)
    assert detect.returncode == 2 and "REPO_CONTAINMENT_ERROR" in out["error"]
    assert out["receipt_path"] is None and "run_id" not in out
    assert not receipts.exists()  # previously a BLOCKED receipt under a generated run id

    # A phase that is not read-only still leaves its BLOCKED receipt.
    preflight = _cli(["--phase", "preflight", "--dry-run", "--json", "--run-id", "run-x", "--receipts-root", str(receipts)], other)
    assert preflight.returncode == 2 and (receipts / AGENT / "run-x" / "receipt.json").is_file()


def test_stage_retry_after_a_blocked_stage_finds_its_run(tmp_path: Path) -> None:
    repo = _init_repo(tmp_path)
    wt = _add_worktree(repo, ".worktrees/fix_one", "chore/fix-one")
    _preflight(repo, "20261225T010203Z-aaa111", {"agent_runtime_auditor": _failing()})
    _provisioned(repo, "20261225T010203Z-aaa111", wt)
    (wt / "tools" / "verify_commit.py").write_text("import sys\nprint('lint broke')\nsys.exit(1)\n", encoding="utf-8")
    first = _stage(repo, wt, "20261225T010203Z-aaa111")
    assert first["outcome"] == "BLOCKED" and first["source_phase"] == "stage"
    # Previously the BLOCKED receipt ended the run and a retry without --run-id failed RUN_ID_REQUIRED.
    assert run_sidecar.resolve_open_run_id(repo, AGENT) == "20261225T010203Z-aaa111"

    (wt / "tools" / "verify_commit.py").write_text(_GATE_OK, encoding="utf-8")
    manifest = run_sidecar.staged_manifest_path(repo, "chore/fix-one")
    (repo / ".stage_target").write_text(json.dumps({"manifest": str(manifest)}), encoding="utf-8")
    retried = _stage(repo, wt, run_sidecar.resolve_open_run_id(repo, AGENT))
    assert retried["outcome"] == "STAGED" and retried["supersedes"]["outcome"] == "BLOCKED"
    assert run_sidecar.resolve_open_run_id(repo, AGENT) is None

    # A run whose preflight itself was BLOCKED, or that ended COMPLETE, is not reopened.
    _preflight(repo, "run-blocked", {"agent_runtime_auditor": {"exit_code": 124, "status": "BLOCKED", "detail": "timed out"}})
    _preflight(repo, "run-clean")
    assert run_sidecar.resolve_open_run_id(repo, AGENT) is None


# ---------------------------------------------------------------- repair 4: structure decides, both directions

_J = {"args": ("--json",)}


@pytest.mark.parametrize(
    "gap",
    [
        "agents/x.py: subprocess call does not catch TimeoutError",
        "retry policy lacks a 'deadline exceeded' branch",
        "schema field owner is not checked by any validator",
        "AGENTS.md cites tools/gone.py: No such file or directory",
        "probe timed out after 30s is never retried",
        "probe failed: ModuleNotFoundError: No module named 'agents.core_runtime_removed'",
    ],
)
def test_a_defect_whose_text_mentions_a_time_limit_or_a_missing_file_is_still_a_defect(gap: str) -> None:
    """Previously words such as TimeoutError, 'not checked' or 'No such file' in a gap made the run BLOCKED."""
    row, _ = _classify(_spec(**_J), exit_code=1, status="FAIL", stdout_text=json.dumps({"is_clean": False, "gaps": [gap]}))
    assert row["status"] == "FAIL" and gap[:60] in row["detail"], row
    assert run_sidecar.structural_infra_code(gap) is None


@pytest.mark.parametrize(
    ("report", "code"),
    [
        ({"gaps": ["[pillar_3] probe failed: OperationalError: database is locked"]}, "INFRASTRUCTURE_CRASH"),
        ({"gaps": ["probe failed: sqlite3.OperationalError: database is locked"]}, "INFRASTRUCTURE_CRASH"),
        ({"gaps": ["vector_db MCP: ConnectionRefusedError [Errno 61]"]}, "INFRASTRUCTURE_CRASH"),
        ({"gaps": ["probe failed: ModuleNotFoundError: No module named 'faiss'"]}, "INFRASTRUCTURE_CRASH"),
        ({"gaps": ["infrastructure: graph projection is stale, rebuild it"]}, "INFRASTRUCTURE_CRASH"),
        ({"gaps": ["not_checked: data/qrels/pool.json"]}, "MISSING_INPUT"),
        ({"gaps": [{"message": "graph store did not answer", "kind": "timeout"}]}, "INNER_TIMEOUT"),
        ({"gaps": [{"message": "projection stale", "infrastructure": True}]}, "INFRASTRUCTURE_CRASH"),
        ({"gaps": ["[p3] projection stale: input manifest digest mismatch"],
          "infrastructure_gaps": ["projection stale: input manifest digest mismatch"]}, "INFRASTRUCTURE_CRASH"),
        ({"gaps": ["required input data/qrels/pool.json is missing"],
          "missing_inputs": [{"input": "pool", "path": "data/qrels/pool.json"}]}, "MISSING_INPUT"),
    ],
)
def test_an_item_is_infrastructure_when_its_structure_or_the_report_says_so(report: dict[str, Any], code: str) -> None:
    """Previously a gap quoting a caught exception outside a short word list was FAIL (NEEDS_WORKTREE)."""
    doc = {"is_clean": False, "status": "FAIL", "total_gaps": 1, **report}
    row, _ = _classify(_spec(**_J), exit_code=1, status="FAIL", stdout_text=json.dumps(doc))
    assert row["status"] == "BLOCKED" and row["reason"].startswith(code), row
    # The same item next to a real defect is a defect.
    doc["gaps"] = [*doc["gaps"], "contract X has no owner"]
    doc["total_gaps"] = 2
    row, _ = _classify(_spec(**_J), exit_code=1, status="FAIL", stdout_text=json.dumps(doc))
    assert row["status"] == "FAIL" and "contract X has no owner" in row["detail"]


def test_a_negative_verdict_outranks_an_error_string_and_an_unread_input() -> None:
    named = {"status": "FAIL", "is_clean": False, "error": "3 unowned production files"}
    row, _ = _classify(_spec(**_J), exit_code=1, status="FAIL", stdout_text=json.dumps(named))
    assert row["status"] == "FAIL" and "3 unowned production files" in row["detail"]

    # Three problems counted, one unread input: two defects are not listed, and the run is not "no verdict".
    counted = {"is_clean": False, "total_gaps": 3, "unchecked_inputs": ["data/qrels/pool.json"]}
    row, _ = _classify(_spec(**_J), exit_code=1, status="FAIL", stdout_text=json.dumps(counted))
    assert row["status"] == "FAIL" and "counts 3 problem(s)" in row["detail"]
    only_unread = {**counted, "total_gaps": 1}
    row, _ = _classify(_spec(**_J), exit_code=1, status="FAIL", stdout_text=json.dumps(only_unread))
    assert row["status"] == "BLOCKED" and row["reason"].startswith("MISSING_INPUT")

    # An error with no verdict at all is still the tool saying it could not run.
    row, _ = _classify(_spec(**_J), exit_code=1, status="FAIL", stdout_text=json.dumps({"error": "graph store unreachable"}))
    assert row["status"] == "BLOCKED" and row["reason"].startswith("INFRASTRUCTURE_CRASH")
    row, _ = _classify(_spec(**_J), exit_code=1, status="FAIL", stdout_text=json.dumps({"status": "ERROR", "violations": ["v1"]}))
    assert row["status"] == "FAIL"

    # A crashed probe's short text does not swallow another pillar's gap that happens to contain it.
    swallow = {"is_clean": False, "pillars": {"p1": {"crashed": True, "passed": False, "gaps": ["error"]}},
               "gaps": ["[p1] error", "p2 contract error: owner missing"]}
    row, _ = _classify(_spec(**_J), exit_code=1, status="FAIL", stdout_text=json.dumps(swallow))
    assert row["status"] == "FAIL" and "owner missing" in row["detail"]


def test_a_text_check_is_judged_by_its_exit_code_and_json_in_its_output_can_only_contradict_a_pass(tmp_path: Path) -> None:
    """Previously any JSON object in a text check's output was its report: a log record could block or excuse it."""
    repo = _init_repo(tmp_path)
    text_spec = _spec()
    assert run_sidecar.reads_json_report(text_spec) is False and run_sidecar.reads_json_report(_spec(**_J)) is True

    def run(body: str) -> dict[str, Any]:
        (repo / "tools" / "fake_check.py").write_text(body, encoding="utf-8")
        raw = run_sidecar._execute_single_check(
            text_spec, exec_root=repo, py_bin=sys.executable, env=run_sidecar.build_subprocess_env(repo, AGENT)
        )
        return run_sidecar._classify_preflight_result(text_spec, raw, exec_root=repo)[0]

    failing = run("import sys\nprint('[FAIL] 2 hardcoded secrets found')\n"
                  "print('{\"event\": \"cache\", \"error\": \"cache miss, rescanning\"}')\nsys.exit(1)\n")
    assert failing["status"] == "FAIL" and "reason" not in failing
    skipped_log = run("import sys\nprint('[FAIL] 2 literals found')\nprint('{\"lane\": \"x\", \"status\": \"SKIPPED\"}')\nsys.exit(1)\n")
    assert skipped_log["status"] == "FAIL"
    clean = run("print('[PASS] no literals')\nprint('{\"lane\": \"optional\", \"status\": \"skipped\"}')\n")
    assert clean["status"] == "PASS"
    # Exit code 0 is still not believed against the tool's own words.
    says_no = run("import json\nprint('scanning')\nprint(json.dumps({'is_clean': False, 'gaps': ['real']}))\n")
    assert says_no["status"] == "FAIL" and says_no["reason"].startswith("PAYLOAD_REPORTS_DEFECTS")
    on_stderr = run("import json, sys\nprint('{\"event\": \"start\"}')\nprint(json.dumps({'is_clean': False, 'gaps': ['real']}), file=sys.stderr)\n")
    assert on_stderr["status"] == "FAIL"
    tagged = run("print('[FAIL] 3 violations found')\n")
    assert tagged["status"] == "FAIL" and "tagged FAIL" in tagged["reason"]
    assert run("print('[my-tool] status=ACTION_REQUIRED gaps=2')\n")["status"] == "FAIL"
    # An object inside a log line is not a report, however many there are.
    noisy = run("for _ in range(5000):\n    print('processing {item}')\nprint('[PASS] done')\n")
    assert noisy["status"] == "PASS"


def test_a_crash_is_read_from_the_traceback_and_routed_by_whose_fault_the_exception_is(tmp_path: Path) -> None:
    """Previously only a traceback whose very last line was a one-line exception counted, and every crash was infrastructure."""
    repo = _init_repo(tmp_path)

    def run(body: str) -> dict[str, Any]:
        return _run_real_check(repo, body)

    for body, said in (
        ("raise RuntimeError('graph store unavailable\\nretry later')\n", "RuntimeError: graph store unavailable"),
        ("import atexit, sys\natexit.register(lambda: print('sys:1: ResourceWarning: unclosed file', file=sys.stderr))\n"
         "raise OSError('disk quota exceeded')\n", "OSError: disk quota exceeded"),
        ("raise ExceptionGroup('probe failures', [OSError('db locked')])\n", "ExceptionGroup: probe failures"),
        ("import sqlite3\nraise sqlite3.OperationalError('database is locked')\n", "database is locked"),
        ("import faiss_that_is_not_installed\n", "No module named 'faiss_that_is_not_installed'"),
    ):
        row = run(body)
        assert row["status"] == "BLOCKED" and row["reason"].startswith("INFRASTRUCTURE_CRASH") and said in row["reason"], row

    # The judged code is broken: that is a defect to fix, not a run that reached no verdict.
    for body, said in (
        ("from agents.core_runtime_removed import run\n", "agents.core_runtime_removed"),
        ("import json\njson.renamed_function()\n", "AttributeError"),
        ("def audit():\n    return undefined_name\naudit()\n", "NameError"),
    ):
        row = run(body)
        assert row["status"] == "FAIL" and row["reason"].startswith("CODE_CRASH") and said in row["reason"], row

    # A traceback on stdout, and a process ended by a signal reported the way a shell does.
    on_stdout = 'Traceback (most recent call last):\n  File "a.py", line 1, in <module>\n    x()\nMemoryError\n'
    row, _ = _classify(_spec(**_J), exit_code=1, status="FAIL", stdout_text=on_stdout)
    assert row["status"] == "BLOCKED" and "MemoryError" in row["reason"]
    for code in (137, 143):
        row, _ = _classify(_spec(), exit_code=code, status="FAIL", stdout_text="working...\n")
        assert row["status"] == "BLOCKED" and f"signal {code - 128}" in row["reason"]

    # Caught and logged inside a function, then the tool went on: not the exception that ended the process.
    logged = ('Traceback (most recent call last):\n  File "a.py", line 9, in probe\n    x()\nOSError: retried\n'
              "2 gaps remain\n")
    assert run_sidecar.uncaught_exception(logged) is None
    row, _ = _classify(_spec(), exit_code=1, status="FAIL", stderr_text=logged)
    assert row["status"] == "FAIL"


@pytest.mark.parametrize(
    "report",
    [
        {"summary": {"is_clean": False, "total_gaps": 3}, "status": "PASS"},
        {"result": "FAIL"}, {"verdict": "FAIL"}, {"pass": False}, {"valid": False}, {"errors": ["x is broken"]},
        {"error_count": 2, "status": "PASS"}, {"status": "PASS", "total_violations": 4}, {"status": "PASS", "high_count": 4},
        {"status": "PASS", "blockers": ["b"]}, {"status": "PASS", "failed_checks": ["a"]},
        {"status": "PASS", "findings": [{"severity": "critical", "detail": "secret in repo"}]},
        {"is_clean": True, "status": "X3_BLOCK"}, {"is_clean": True, "status": "BLOCKED"}, {"is_clean": True, "status": "WARN"},
        {"status": "PASS", "pillars": [{"name": "p1", "passed": False, "gaps": ["g"]}]},
        {"status": "PASS", "passing_pillars": 3, "total_pillars": 9},
        {"status": "PASS", "pillars": {"p": {"status": "FAIL"}}},
        {"status": "PASS", "pillars": {"p": {"is_clean": False, "gaps": ["bad"]}}},
        {"status": "PASS", "pillars": {"p": {"ok": False}}},
        {"status": "PASS", "checks": [{"name": "a", "status": "FAIL"}]},
        {"status": "PASS", "results": [{"id": "a", "status": "FAIL"}]},
        {"status": "PASS", "checks": {"a": {"status": "FAIL"}}},
        {"status": "PASS", "checks": [{"id": "a", "passed": False}]},
        {"status": "PASS", "gaps": {"a": "broken"}}, {"status": "PASS", "gaps": "contract broken"},
        {"status": "PASS", "violations": 4}, {"status": "PASS", "skipped": True},
        {"status": "COMPLETE"}, {"status": "DONE", "gaps_found": 5}, {"status": "PARTIAL"}, {"status": "DEGRADED", "ok": True},
        {"schema_version": "x.v1", "rows": 12},
    ],
)
def test_exit_code_zero_is_not_believed_for_a_json_report_that_does_not_say_it_passed(report: dict[str, Any]) -> None:
    """Previously verdicts were read from a fixed top-level field list, and anything else at exit 0 was PASS."""
    row, _ = _classify(_spec(**_J), exit_code=0, status="PASS", stdout_text=json.dumps(report))
    assert row["status"] in ("FAIL", "BLOCKED"), (report, row)


def test_a_json_check_is_read_from_both_streams_and_needs_its_own_pass_verdict(tmp_path: Path) -> None:
    passing = _classify(_spec(**_J), exit_code=0, status="PASS", stdout_text='{"status": "PASS", "violations": []}')[0]
    assert passing["status"] == "PASS"
    hidden = _classify(_spec(**_J), exit_code=0, status="PASS", stdout_text='{"status":"PASS"}',
                       stderr_text='{"status":"FAIL","gaps":["real"]}')[0]
    assert hidden["status"] == "FAIL" and "real" in hidden["reason"]
    lines = _classify(_spec(**_J), exit_code=0, status="PASS",
                      stdout_text='{"check":"a","status":"PASS"}\n{"check":"b","status":"FAIL"}')[0]
    assert lines["status"] == "FAIL"
    no_verdict = _classify(_spec(**_J), exit_code=0, status="PASS", stdout_text='{"schema_version": "v1", "gaps": []}')[0]
    assert no_verdict["status"] == "BLOCKED" and "no pass verdict" in no_verdict["reason"]
    # The flywheel cycle's receipt has no verdict field: its classifier names what it must carry instead.
    cycle = {"auto_apply_dispatch": {"pending_hitl_count": 0, "auto_applied_count": 0}, "drift_alerts": [], "exit_code": 0}
    flywheel = _spec(classifier="eval_flywheel_cycle", **_J)
    assert _classify(flywheel, exit_code=0, status="PASS", stdout_text=json.dumps(cycle))[0]["status"] == "PASS"
    cut = {k: v for k, v in cycle.items() if k != "drift_alerts"}
    row = _classify(flywheel, exit_code=0, status="PASS", stdout_text=json.dumps(cut))[0]
    assert row["status"] == "BLOCKED" and "lacks drift_alerts" in row["reason"]

    # A report larger than what is kept lost its beginning: it is not read at all. Run it for real.
    repo = _init_repo(tmp_path)
    body = ("import json\nprint(json.dumps({'is_clean': False, 'status': 'FAIL', 'gaps': ['real defect'], "
            "'rows': [{'id': i, 'ok': True, 'pad': 'x' * 80} for i in range(90000)], "
            "'pillars': {'p1': {'passed': True, 'contracts_checked': 4}}}))\n")
    (repo / "tools" / "fake_check.py").write_text(body, encoding="utf-8")
    spec = _spec(timeout_s=120, **_J)
    raw = run_sidecar._execute_single_check(spec, exec_root=repo, py_bin=sys.executable,
                                            env=run_sidecar.build_subprocess_env(repo, AGENT))
    assert raw["exit_code"] == 0 and raw["output_truncated"] is True
    row = run_sidecar._classify_preflight_result(spec, raw, exec_root=repo)[0]
    assert row["status"] == "BLOCKED" and "cannot be read whole" in row["reason"]


def test_pytest_failure_reasons_are_read_from_the_junit_report_whatever_the_length_of_the_test_id(tmp_path: Path) -> None:
    """Previously the reason came from pytest's summary line, which is cut at 80 columns: a long id lost it."""
    deep = tmp_path / "resume_graph_engine" / "tests" / "unit" / "apps_rg" / "runtime"
    deep.mkdir(parents=True)
    long_name = "test_the_saved_review_is_reused_when_one_more_line_is_decided"
    (deep / "test_operator_voice_signoff_probe.py").write_text(
        "import subprocess, sys, time\n\n\n"
        f"def {long_name}():\n    time.sleep(30)\n\n\n"
        f"def {long_name}_and_the_child_is_bounded():\n"
        "    subprocess.run([sys.executable, '-c', 'import time; time.sleep(30)'], timeout=1, check=True)\n\n\n"
        f"def {long_name}_and_the_handler_converts_timeouts():\n"
        "    assert False, 'handler must convert subprocess.TimeoutExpired to BLOCKED'\n",
        encoding="utf-8",
    )
    rel = "resume_graph_engine/tests/unit/apps_rg/runtime/test_operator_voice_signoff_probe.py"

    def run(selector: str) -> tuple[dict[str, Any], dict[str, Any]]:
        spec = _spec(kind="pytest", target=rel, timeout_s=120,
                     args=(rel, "-q", "-p", "no:cacheprovider", "--timeout=3", "--timeout-method=signal", "-k", selector))
        raw = run_sidecar._execute_single_check(
            spec, exec_root=tmp_path, py_bin=sys.executable, env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1"}
        )
        return raw, run_sidecar._classify_preflight_result(spec, raw, exec_root=tmp_path)[0]

    raw, row = run(f"{long_name} and not child and not handler")
    summary = [ln for ln in raw["stdout_text"].splitlines() if ln.startswith("FAILED ")]
    assert summary and "Timeout" not in summary[0]  # the summary line really lost the reason
    assert [msg for _node, msg in run_sidecar.junit_failures(raw["junit_xml_text"])] == ["Failed: Timeout (>3.0s) from pytest-timeout."]
    assert row["status"] == "BLOCKED" and row["reason"].startswith("INNER_TIMEOUT") and long_name in row["reason"], row
    assert "junit_xml_text" not in row and not list(tmp_path.glob("**/report.xml"))

    _raw, row = run("child_is_bounded")
    assert row["status"] == "BLOCKED" and row["reason"].startswith("INNER_TIMEOUT") and "TimeoutExpired" in row["reason"]
    # An assertion that talks about a timeout is an assertion.
    _raw, row = run("handler_converts_timeouts")
    assert row["status"] == "FAIL" and "handler must convert" in row["detail"]


def test_pytest_failures_are_routed_by_the_kind_of_failure_not_by_words_in_it() -> None:
    def lines(text: str, rc: int = 1) -> dict[str, Any]:
        return _classify(_spec(kind="pytest"), exit_code=rc, status="FAIL", stdout_text=text)[0]

    for defect in (
        "FAILED tests/t.py::test_raises - Failed: DID NOT RAISE <class 'TimeoutError'>\n1 failed, 3 passed in 0.5s",
        "FAILED tests/t.py::test_handles - AssertionError: handler must convert subprocess.TimeoutExpired to BLOCKED\n1 failed in 0.5s",
        "FAILED tests/t.py::test_msg - AssertionError: assert 'timed out after 30s' in ''\n1 failed in 0.5s",
    ):
        assert lines(defect)["status"] == "FAIL", defect
    for infra in (
        "ERROR tests/t.py::test_a - FileNotFoundError: [Errno 2] No such file or directory: 'data/x.json'\n1 error in 0.5s",
        "FAILED tests/t.py::test_a - sqlite3.OperationalError: database is locked\n1 failed in 0.5s",
        "FAILED tests/t.py::test_a - OSError: blocked by the sidecar preflight: outbound network is off\n1 failed in 0.5s",
        "FAILED tests/t.py::test_a - MemoryError\n1 failed in 0.5s",
        "FAILED tests/t.py::test_a - Failed: Timeout (>2.0s) from pytest-timeout.\n1 failed in 2.5s",
    ):
        assert lines(infra)["status"] == "BLOCKED", infra
    interrupted = "!!!!!!!!!!!!!!!!!!!! KeyboardInterrupt !!!!!!!!!!!!!!!!!!!!\nno tests ran in 0.5s"
    assert lines(interrupted, rc=2)["status"] == "BLOCKED"

    junit = ('<testsuites><testsuite><testcase classname="tests.t" name="test_a">'
             '<error message="failed on setup with &quot;FileNotFoundError: [Errno 2] No such file: x&quot;">tb</error>'
             '</testcase><testcase classname="tests.t" name="test_b"><failure message="assert 1 == 2">tb</failure>'
             "</testcase></testsuite></testsuites>")
    assert run_sidecar.junit_failures(junit) == [
        ("tests.t::test_a", 'failed on setup with "FileNotFoundError: [Errno 2] No such file: x"'),
        ("tests.t::test_b", "assert 1 == 2"),
    ]
    assert run_sidecar.failure_message_code(run_sidecar.junit_failures(junit)[0][1]) == "MISSING_INPUT"
    assert run_sidecar.junit_failures("") is None and run_sidecar.junit_failures("<not xml") is None


def test_human_queue_parks_are_read_from_fields_not_from_exit_codes_or_words() -> None:
    drift = _spec(classifier="ide_judge_drift")
    waiting = {"status": "AWAITING_HUMAN_ADJUDICATION", "gold_candidates_verified": 12}
    assert _classify(drift, exit_code=3, status="FAIL", stdout_text=json.dumps(waiting))[0]["status"] == "PARKED"
    # Exit code 3 with a FAIL report, or with a crash, is not the human queue.
    failed = {"status": "FAIL", "gaps": ["sealed receipt hash mismatch"]}
    row, parked = _classify(drift, exit_code=3, status="FAIL", stdout_text=json.dumps(failed))
    assert row["status"] == "FAIL" and parked == []
    crash = 'Traceback (most recent call last):\n  File "a.py", line 1, in <module>\n    x()\nRuntimeError: boom\n'
    row, parked = _classify(drift, exit_code=3, status="FAIL", stderr_text=crash)
    assert row["status"] == "BLOCKED" and parked == []

    canary = _spec(classifier="live_canary_release", **_J)

    def report(p3: dict[str, Any]) -> str:
        return json.dumps({"is_clean": False, "pillars": {
            "pillar_1_vector_db_mcp_stdio": {"passed": True}, "pillar_2_graph_explorer_and_portal": {"passed": True},
            "pillar_4_sequential_release_gate": {"passed": True}, run_sidecar.OPENAI_CLI_CANARY_PILLAR: p3}})

    offline = {"passed": False, "openai_cli_ready": False, "openai_cli_reason": "not signed in", "gaps": ["OpenAI CLI not ready"]}
    assert _classify(canary, exit_code=1, status="FAIL", stdout_text=report(offline))[0]["status"] == "PARKED"
    for gap in ("drafting model slug not found in provider_profiles.yaml", "canary answer failed the offline golden comparison"):
        defect = {"passed": False, "openai_cli_ready": True, "gaps": [gap]}
        row, parked = _classify(canary, exit_code=1, status="FAIL", stdout_text=report(defect))
        assert row["status"] == "FAIL" and parked == [], gap


def test_a_blocked_run_still_names_the_check_that_found_a_defect(tmp_path: Path) -> None:
    repo = _init_repo(tmp_path)
    names = [check.name for check in run_sidecar.AGENT_SPECS[AGENT].checks]
    result = _preflight(
        repo,
        "run-both",
        {names[0]: {"exit_code": -9, "status": "FAIL", "payload": None, "stdout_text": ""}, names[1]: _failing("contract x is broken")},
        receipts_root=tmp_path / "receipts",
    )
    assert result["outcome"] == "BLOCKED"
    assert f"ALSO FAILED {names[1]}" in result["reason"] and "contract x is broken" in result["reason"]
