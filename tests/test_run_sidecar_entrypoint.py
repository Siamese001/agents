"""Behavioral tests for tools/run_sidecar.py launch detection, dry-run preflight, receipts, containment, and Wave 3 CLIs."""

from __future__ import annotations

import json
import os
import sqlite3
import stat
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from agents.learning import commit_engine
from tools import hitl_governance, lint_apps_rg_domain_literals, run_sidecar

REPO_ROOT = Path(__file__).resolve().parents[1]


def _git(args: list[str], cwd: Path) -> str:
    proc = subprocess.run(
        ["git", *args],
        cwd=str(cwd),
        capture_output=True,
        text=True,
        shell=False,
        timeout=15,
        check=True,
    )
    return proc.stdout.strip()


def _init_fake_agents_repo(base_dir: Path, *, repo_name: str = "agents") -> Path:
    """Create a real minimal git repository named `agents` (or another name) inside `tmp_path`."""
    repo = base_dir / repo_name
    (repo / "automations" / "prompts").mkdir(parents=True, exist_ok=True)
    (repo / "tools").mkdir(parents=True, exist_ok=True)
    (repo / "resume_graph_engine" / "src").mkdir(parents=True, exist_ok=True)
    (repo / "outreach_engine" / "src").mkdir(parents=True, exist_ok=True)
    (repo / "README.md").write_text("# test repo\n", encoding="utf-8")
    _git(["init", "-b", "main"], cwd=repo)
    _git(["config", "user.email", "test@example.com"], cwd=repo)
    _git(["config", "user.name", "Test Runner"], cwd=repo)
    _git(["add", "."], cwd=repo)
    _git(["commit", "-m", "init"], cwd=repo)
    return repo


def _write_fake_agentapi_cli(bin_dir: Path, responses_by_cid: dict[str, dict[str, Any]]) -> Path:
    """Create a real executable stub `agentapi` script returning per-conversation JSON metadata."""
    script = bin_dir / "agentapi"
    payload_map = json.dumps(responses_by_cid)
    script.write_text(
        "#!/usr/bin/env python3\n"
        "import json, sys\n"
        f"DATA = {payload_map!r}\n"
        "mapping = json.loads(DATA)\n"
        "if len(sys.argv) >= 3 and sys.argv[1] == 'get-conversation-metadata':\n"
        "    cid = sys.argv[2]\n"
        "    print(json.dumps(mapping.get(cid, {'metadata': {'sourceMetadata': None}})))\n"
        "    sys.exit(0)\n"
        "sys.exit(1)\n",
        encoding="utf-8",
    )
    script.chmod(script.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    return script


def test_detect_launch_mode_env_override_and_policy(tmp_path: Path) -> None:
    """`AGY_AUTOMATION_ON_DEMAND=1` forces `(A) run_button` with non-interactive policy flags."""
    repo = _init_fake_agents_repo(tmp_path)
    out = run_sidecar.detect_launch_mode(
        "agents-research-intelligence-handoff",
        exec_root=repo,
        primary_root=repo,
        env={"AGY_AUTOMATION_ON_DEMAND": "1"},
        app_data_dir=tmp_path / "empty_appdata",
    )
    assert out["launch"] == "run_button"
    assert out["detection_source"] == "env:AGY_AUTOMATION_ON_DEMAND"
    assert out["sidecar_id"] == "agents-research-intelligence-handoff"
    assert out["policy"]["allow_ask_question"] is False
    assert out["policy"]["allow_brain_implementation_plan"] is False
    assert out["policy"]["allow_model_switch_for_judge"] is False
    assert out["policy"]["allow_auto_merge_to_main"] is False
    assert out["policy"]["stage_flag"] == "--stage-only"


_CLAUDE_SID = "local_b344248f-b6cc-458e-9eb1-ee7e706fd2e8"


def _write_claude_session_record(sessions_root: Path, sid: str, record: dict[str, Any] | str) -> Path:
    """Write a fake host-written Claude desktop session record at `<root>/<acct>/<org>/<sid>.json`."""
    rec_dir = sessions_root / "acct-0000" / "org-0000"
    rec_dir.mkdir(parents=True, exist_ok=True)
    path = rec_dir / f"{sid}.json"
    path.write_text(record if isinstance(record, str) else json.dumps(record), encoding="utf-8")
    return path


def _detect_with_claude_root(repo: Path, sessions_root: Path, env: dict[str, str], tmp_path: Path) -> dict[str, Any]:
    return run_sidecar.detect_launch_mode(
        "agents-evals-flywheel-assurance",
        exec_root=repo,
        primary_root=repo,
        env=env,
        metadata_fetcher=lambda _cid: None,
        app_data_dir=tmp_path / "empty_appdata",
        claude_sessions_root=sessions_root,
    )


def test_detect_launch_mode_claude_desktop_run_now_record(tmp_path: Path) -> None:
    """A host-written Claude session record with an allowlisted `scheduledTaskId` and in-repo cwd yields run_button."""
    repo = _init_fake_agents_repo(tmp_path)
    sessions_root = tmp_path / "claude-code-sessions"
    worktree_cwd = repo / ".worktrees" / "some_slug"
    worktree_cwd.mkdir(parents=True)
    _write_claude_session_record(
        sessions_root,
        _CLAUDE_SID,
        {"scheduledTaskId": "agents-evals-flywheel-assurance", "cwd": str(worktree_cwd), "originCwd": str(repo)},
    )
    out = _detect_with_claude_root(repo, sessions_root, {"CLAUDE_CODE_HOST_SESSION_ID": _CLAUDE_SID}, tmp_path)
    assert out["launch"] == "run_button"
    assert out["detection_source"] == "claude_desktop:scheduled_task_run"
    assert out["sidecar_id"] == "agents-evals-flywheel-assurance"
    assert out["policy"]["allow_ask_question"] is False
    assert out["policy"]["allow_brain_implementation_plan"] is False
    assert out["policy"]["allow_model_switch_for_judge"] is False
    assert out["policy"]["allow_auto_merge_to_main"] is False
    assert out["policy"]["stage_flag"] == "--stage-only"

    # originCwd fallback when cwd is absent; a differing task id is reported as-is (never swapped).
    _write_claude_session_record(
        sessions_root,
        _CLAUDE_SID,
        {"scheduledTaskId": "agents-research-intelligence-handoff", "originCwd": str(repo)},
    )
    other = _detect_with_claude_root(repo, sessions_root, {"CLAUDE_CODE_HOST_SESSION_ID": _CLAUDE_SID}, tmp_path)
    assert other["launch"] == "run_button"
    assert other["sidecar_id"] == "agents-research-intelligence-handoff"


@pytest.mark.parametrize(
    "case",
    [
        "id_not_found",
        "no_scheduled_task_id",
        "task_not_allowlisted",
        "cwd_outside_repo",
        "cwd_sibling_prefix",
        "malformed_json",
        "bad_session_id",
        "missing_env",
        "spoofed_prompt_claim",
    ],
)
def test_detect_launch_mode_claude_desktop_record_fails_closed(tmp_path: Path, case: str) -> None:
    """Every malformed, unattributed, or spoofed Claude desktop signal must fall through to `pasted`."""
    repo = _init_fake_agents_repo(tmp_path)
    sessions_root = tmp_path / "claude-code-sessions"
    good = {"scheduledTaskId": "agents-evals-flywheel-assurance", "cwd": str(repo)}
    env: dict[str, str] = {"CLAUDE_CODE_HOST_SESSION_ID": _CLAUDE_SID}

    if case == "id_not_found":
        _write_claude_session_record(sessions_root, "local_00000000-0000-0000-0000-000000000000", good)
    elif case == "no_scheduled_task_id":
        _write_claude_session_record(sessions_root, _CLAUDE_SID, {"cwd": str(repo), "originCwd": str(repo)})
    elif case == "task_not_allowlisted":
        _write_claude_session_record(sessions_root, _CLAUDE_SID, {"scheduledTaskId": "die-graph-hygiene", "cwd": str(repo)})
    elif case == "cwd_outside_repo":
        outside = tmp_path / "elsewhere"
        outside.mkdir()
        _write_claude_session_record(sessions_root, _CLAUDE_SID, {**good, "cwd": str(outside)})
    elif case == "cwd_sibling_prefix":
        sibling = tmp_path / "agents-evil"
        sibling.mkdir()
        _write_claude_session_record(sessions_root, _CLAUDE_SID, {**good, "cwd": str(sibling)})
    elif case == "malformed_json":
        _write_claude_session_record(sessions_root, _CLAUDE_SID, "{not json")
    elif case == "bad_session_id":
        _write_claude_session_record(sessions_root, _CLAUDE_SID, good)
        env = {"CLAUDE_CODE_HOST_SESSION_ID": "../x"}
    elif case == "missing_env":
        _write_claude_session_record(sessions_root, _CLAUDE_SID, good)
        env = {}
    elif case == "spoofed_prompt_claim":
        _write_claude_session_record(sessions_root, _CLAUDE_SID, {"cwd": str(repo)})
        env = {
            "CLAUDE_CODE_HOST_SESSION_ID": _CLAUDE_SID,
            "PROMPT_CLAIM_LAUNCH": "run_button: agents-evals-flywheel-assurance",
            "CLAUDE_CODE_SESSION_ATTENDED": "0",
            "CLAUDE_CODE_ENTRYPOINT": "claude-desktop",
        }

    out = _detect_with_claude_root(repo, sessions_root, env, tmp_path)
    assert out["launch"] == "pasted"
    assert out["sidecar_id"] is None
    assert out["detection_source"] == "default:pasted"
    assert out["policy"]["allow_ask_question"] is True


def test_detect_launch_mode_agentapi_direct_root_and_spoof_resistance(tmp_path: Path) -> None:
    """Verify `agentapi` direct `sourceMetadata.sidecar`, subagent `rootConversationId` fallback, and spoof resistance."""
    repo = _init_fake_agents_repo(tmp_path)
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir(parents=True)
    agentapi_bin = _write_fake_agentapi_cli(
        bin_dir,
        {
            "conv-direct": {
                "response": {
                    "conversationMetadata": {
                        "metadata": {
                            "sourceMetadata": {"sidecar": {"sidecarId": "agents-evals-flywheel-assurance"}},
                            "rootConversationId": "conv-direct",
                        }
                    }
                }
            },
            "conv-child": {
                "metadata": {
                    "sourceMetadata": None,
                    "rootConversationId": "conv-root-ui",
                    "parentConversationId": "conv-root-ui",
                }
            },
            "conv-root-ui": {
                "metadata": {
                    "sourceMetadata": {"sidecar": {"sidecarId": "agents-graph-retrieval-qrels-assurance"}},
                }
            },
            "conv-pasted": {
                "metadata": {
                    "sourceMetadata": None,
                    "rootConversationId": "conv-pasted",
                }
            },
        },
    )

    direct = run_sidecar.detect_launch_mode(
        "agents-evals-flywheel-assurance",
        exec_root=repo,
        primary_root=repo,
        env={"ANTIGRAVITY_CONVERSATION_ID": "conv-direct"},
        agentapi_bin=agentapi_bin,
        app_data_dir=tmp_path / "empty_appdata",
    )
    assert direct["launch"] == "run_button"
    assert direct["sidecar_id"] == "agents-evals-flywheel-assurance"
    assert direct["detection_source"] == "agentapi:conversation"

    child = run_sidecar.detect_launch_mode(
        "agents-graph-retrieval-qrels-assurance",
        exec_root=repo,
        primary_root=repo,
        env={"ANTIGRAVITY_CONVERSATION_ID": "conv-child"},
        agentapi_bin=agentapi_bin,
        app_data_dir=tmp_path / "empty_appdata",
    )
    assert child["launch"] == "run_button"
    assert child["sidecar_id"] == "agents-graph-retrieval-qrels-assurance"
    assert child["detection_source"] == "agentapi:root_conversation"
    assert child["root_conversation_id"] == "conv-root-ui"

    # Spoof attempt via fake prose/env vars when agentapi explicitly reports sourceMetadata: null
    spoofed_pasted = run_sidecar.detect_launch_mode(
        "agents-research-intelligence-handoff",
        exec_root=repo,
        primary_root=repo,
        env={
            "ANTIGRAVITY_CONVERSATION_ID": "conv-pasted",
            "AGY_AUTOMATION_ON_DEMAND": "0",
            "PROMPT_CLAIM_LAUNCH": "run_button: agents-research-intelligence-handoff",
            "ANTIGRAVITY_SOURCE_METADATA": "not-json sourceMetadata.sidecar",
        },
        agentapi_bin=agentapi_bin,
        app_data_dir=tmp_path / "empty_appdata",
    )
    assert spoofed_pasted["launch"] == "pasted"
    assert spoofed_pasted["sidecar_id"] is None
    assert spoofed_pasted["detection_source"] == "default:pasted"
    assert spoofed_pasted["policy"]["allow_ask_question"] is True
    assert spoofed_pasted["policy"]["allow_auto_merge_to_main"] is False


def test_detect_launch_mode_sidecar_data_events_fallback_and_cli_json(tmp_path: Path) -> None:
    """Verify `<ANTIGRAVITY_APP_DATA_DIR>/sidecar_data/*/events/*.json` fallback via real subprocess CLI."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir(parents=True)
    # Stub agentapi returns null sourceMetadata so fallback must discover sidecar_data events
    agentapi_bin = _write_fake_agentapi_cli(bin_dir, {"conv-ev-99": {"metadata": {"sourceMetadata": None}}})

    app_data = tmp_path / "appdata"
    ev_dir = app_data / "sidecar_data" / "agents-architecture-cost-governance" / "events"
    ev_dir.mkdir(parents=True)
    (ev_dir / "event_01.json").write_text(
        json.dumps({"conversationId": "conv-ev-99", "ts": "2026-12-06T00:00:00Z"}),
        encoding="utf-8",
    )

    child_env = dict(os.environ)
    child_env["ANTIGRAVITY_CONVERSATION_ID"] = "conv-ev-99"
    child_env["ANTIGRAVITY_APP_DATA_DIR"] = str(app_data)
    child_env["ANTIGRAVITY_AGENTAPI_BIN"] = str(agentapi_bin)
    child_env.pop("AGY_AUTOMATION_ON_DEMAND", None)
    child_env.pop("CLAUDE_CODE_HOST_SESSION_ID", None)

    proc = subprocess.run(
        [
            sys.executable,
            "-B",
            str(REPO_ROOT / "tools" / "run_sidecar.py"),
            "--agent",
            "agents-architecture-cost-governance",
            "--phase",
            "detect",
            "--json",
        ],
        cwd=str(REPO_ROOT),
        env=child_env,
        capture_output=True,
        text=True,
        shell=False,
        timeout=20,
        check=True,
    )
    payload = json.loads(proc.stdout)
    assert payload["launch"] == "run_button"
    assert payload["sidecar_id"] == "agents-architecture-cost-governance"
    assert payload["detection_source"] == "sidecar_data_events"


def test_preflight_dry_run_parks_human_only_items_without_worktree_and_writes_receipt(tmp_path: Path) -> None:
    """When only human/studio items exist, preflight returns `PARKED`, creates no worktree, and writes valid receipt."""
    repo = _init_fake_agents_repo(tmp_path)
    before_worktrees = _git(["worktree", "list", "--porcelain"], cwd=repo)

    def _parked_eval_executor(chk: run_sidecar.CheckSpec, exec_root: Path, py_bin: str, env: dict[str, str]) -> dict[str, Any]:
        assert env["PYTHONDONTWRITEBYTECODE"] == "1"
        assert env["AGY_SIDECAR_AGENT_ID"] == "agents-evals-flywheel-assurance"
        assert str(exec_root.resolve()) in env["PYTHONPATH"]
        if chk.classifier == "ide_judge_drift":
            return {
                "name": chk.name,
                "status": "FAIL",
                "exit_code": 3,
                "duration_s": 0.01,
                "summary": "AWAITING_HUMAN_ADJUDICATION",
                "payload": {"status": "AWAITING_HUMAN_ADJUDICATION", "gold_candidates_verified": 12},
            }
        return {
            "name": chk.name,
            "status": "PASS",
            "exit_code": 0,
            "duration_s": 0.01,
            "summary": "ok",
            "payload": {"status": "PASS", "is_clean": True},
        }

    launch_info = {"launch": "run_button", "sidecar_id": "agents-evals-flywheel-assurance"}
    res = run_sidecar.run_preflight(
        "agents-evals-flywheel-assurance",
        exec_root=repo,
        primary_root=repo,
        launch_info=launch_info,
        run_id="20261206T010203Z-abc123",
        dry_run=True,
        check_executor=_parked_eval_executor,
    )
    after_worktrees = _git(["worktree", "list", "--porcelain"], cwd=repo)

    assert before_worktrees == after_worktrees
    assert not (repo / ".worktrees").exists()
    assert res["outcome"] == "PARKED"
    assert res["needs_worktree"] is False
    assert res["worktree"] is None
    assert len(res["parked"]) == 1
    assert res["parked"][0]["reason"] == "AWAITING_HUMAN_ADJUDICATION"
    assert "Judge Calibration Studio" in res["parked"][0]["studio"]

    receipt_path = Path(str(res["receipt_path"]))
    assert receipt_path.is_file()
    assert receipt_path == (repo.resolve() / ".local" / "sidecar_runs" / "agents-evals-flywheel-assurance" / "20261206T010203Z-abc123" / "receipt.json")
    receipt = json.loads(receipt_path.read_text(encoding="utf-8"))
    for key in ("agent_id", "run_id", "launch", "outcome", "worktree", "branch", "parked", "skipped", "checks"):
        assert key in receipt, f"Missing receipt key: {key}"
    assert receipt["outcome"] == "PARKED"
    assert receipt["launch"] == "run_button"
    assert receipt["worktree"] is None
    assert len(receipt["parked"]) == 1


def test_resolve_repo_roots_and_cli_fail_closed_outside_agents(tmp_path: Path) -> None:
    """Invoking `run_sidecar.py` from outside the `agents` repository must fail closed."""
    outside_non_git = tmp_path / "not_a_repo"
    outside_non_git.mkdir()
    with pytest.raises(run_sidecar.RepoContainmentError):
        run_sidecar.resolve_repo_roots(cwd=outside_non_git)

    other_repo = _init_fake_agents_repo(tmp_path, repo_name="other_external_project")
    with pytest.raises(run_sidecar.RepoContainmentError):
        run_sidecar.resolve_repo_roots(cwd=other_repo)

    proc = subprocess.run(
        [
            sys.executable,
            "-B",
            str(REPO_ROOT / "tools" / "run_sidecar.py"),
            "--agent",
            "agents-research-intelligence-handoff",
            "--phase",
            "detect",
            "--json",
        ],
        cwd=str(other_repo),
        capture_output=True,
        text=True,
        shell=False,
        timeout=15,
        check=False,
    )
    assert proc.returncode == 2
    err = json.loads(proc.stdout)
    assert err["outcome"] == "BLOCKED"
    assert "REPO_CONTAINMENT_ERROR" in err["error"]


def test_wave3_auxiliary_clis_and_hitl_store_bridge_isolation(tmp_path: Path) -> None:
    """Verify `--repo-root` on domain literals linter, `commit_engine` CLI, and custom DB bridge isolation."""
    rc_lint = lint_apps_rg_domain_literals.main(["--repo-root", str(REPO_ROOT), "--json"])
    assert rc_lint == 0

    rc_status = commit_engine.main(["--repo-root", str(tmp_path), "--status", "--json"])
    assert rc_status == 0

    rc_missing = commit_engine.main(["--repo-root", str(tmp_path), "--json"])
    assert rc_missing == 2

    custom_db = tmp_path / "isolated" / "hitl.sqlite"
    store = hitl_governance.HITLDecisionStore(db_path=custom_db)
    try:
        store.record_decision(
            decision_id="dec-iso-001",
            task_id="task-iso-001",
            category="sidecar_test",
            options=[{"label": "Keep isolated", "confidence_score": 0.90}],
            selected_option="Keep isolated",
            operator_action="PROCEED_AUTONOMOUSLY",
            margin=0.40,
            calibrated_confidence=0.90,
        )
        metrics = store.get_calibration_metrics()
        assert metrics["central_bridge_active"] is False
        assert metrics["total_decisions"] == 1
        assert "global_hitl_decisions.sqlite" in metrics["global_store_path"]
    finally:
        store.close()
    assert sqlite3.connect(str(custom_db)).execute("SELECT COUNT(*) FROM hitl_decisions").fetchone()[0] == 1
