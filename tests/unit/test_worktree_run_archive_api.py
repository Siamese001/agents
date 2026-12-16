"""Direct checks of the saved-run archive helpers (tools/worktree_run_archive.py) on real temporary repos."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

from tools.pr_governance_core.worktree import WorktreeRemoval, remove_worktree_keeping_runs
from tools.worktree_run_archive import (
    RUN_ARCHIVE_REL,
    RunArchiveResult,
    archive_run_paths,
    archive_worktree_saved_runs,
    checkout_label,
    describe_holders,
    find_saved_runs,
    find_worktree_process_holders,
    format_archive_report,
    resolve_primary_checkout,
)

PROOFS = "resume_graph_engine/artifacts/apps_rg/runtime_proofs"


def _git(args: list[str], cwd: Path) -> str:
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    return subprocess.run(
        ["git", *args], cwd=str(cwd), env=env, shell=False, capture_output=True, text=True, timeout=30, check=True
    ).stdout


def _repo_and_worktree(tmp_path: Path) -> tuple[Path, Path]:
    repo = tmp_path.resolve() / "repo"
    repo.mkdir()
    _git(["init", "-q", "-b", "main"], repo)
    _git(["config", "user.email", "test@example.com"], repo)
    _git(["config", "user.name", "Test Operator"], repo)
    (repo / ".gitignore").write_text(f".worktrees/\n{PROOFS}/\n", encoding="utf-8")
    (repo / "outreach_engine" / "runs").mkdir(parents=True)
    (repo / "outreach_engine" / "runs" / "README.md").write_text("tracked\n", encoding="utf-8")
    _git(["add", "."], repo)
    _git(["commit", "-q", "-m", "chore: init"], repo)
    wt = repo / ".worktrees" / "feature-run"
    _git(["worktree", "add", "-q", "-b", "fix/feature-run", str(wt), "main"], repo)
    return repo, wt


def test_find_saved_runs_lists_ignored_runs_and_untracked_runs_only_when_forced(tmp_path: Path) -> None:
    repo, wt = _repo_and_worktree(tmp_path)
    (wt / PROOFS / "full_resume_a").mkdir(parents=True)
    (wt / PROOFS / "full_resume_a" / "x.json").write_text("{}", encoding="utf-8")
    (wt / "outreach_engine" / "runs" / "run_1").mkdir()
    (wt / "outreach_engine" / "runs" / "run_1" / "log.txt").write_text("log\n", encoding="utf-8")
    elsewhere = tmp_path / "elsewhere"
    (elsewhere / "tests" / "run_outside").mkdir(parents=True)
    (wt / "resume_graph_engine" / ".runtime").symlink_to(elsewhere)  # a root reached through a symlink is skipped

    runs, err = find_saved_runs(wt)
    assert err == ""
    assert runs == [f"{PROOFS}/full_resume_a"], "untracked, not-ignored runs stay for git to protect"

    forced, err = find_saved_runs(wt, include_unignored=True)
    assert err == ""
    assert sorted(forced) == sorted([f"{PROOFS}/full_resume_a", "outreach_engine/runs/run_1"])
    assert "outreach_engine/runs/README.md" not in forced, "tracked files are never moved"
    assert (elsewhere / "tests" / "run_outside").is_dir()


def test_archive_run_paths_moves_and_records_and_keeps_archive_ignored(tmp_path: Path) -> None:
    repo, wt = _repo_and_worktree(tmp_path)
    run = wt / PROOFS / "full_resume_b"
    run.mkdir(parents=True)
    (run / "payload.json").write_text('{"v": 1}', encoding="utf-8")

    label = checkout_label(wt, resolve_primary_checkout(wt))
    assert label == "feature-run"
    assert checkout_label(repo, repo) == "main-checkout"
    result = archive_run_paths(wt, [f"{PROOFS}/full_resume_b"], primary_root=repo, label=label, trigger="unit")

    assert isinstance(result, RunArchiveResult) and result.ok
    dst = repo / RUN_ARCHIVE_REL / label / PROOFS / "full_resume_b"
    assert (dst / "payload.json").read_text(encoding="utf-8") == '{"v": 1}'
    assert not run.exists()
    manifest = json.loads(Path(result.manifest_path).read_text(encoding="utf-8"))
    assert manifest["events"][0]["moved"][0]["destination"] == str(dst)
    assert result.as_dict()["moved"] == result.moved
    assert any("Archived saved run" in line for line in format_archive_report(result, wt))
    assert _git(["check-ignore", (RUN_ARCHIVE_REL / "x").as_posix()], repo).strip()


def test_archive_worktree_saved_runs_refuses_the_primary_checkout(tmp_path: Path) -> None:
    repo, _wt = _repo_and_worktree(tmp_path)
    result = archive_worktree_saved_runs(repo, repo, trigger="unit")
    assert not result.ok
    assert "primary checkout" in result.failures[0]["reason"]


def test_process_holders_report_other_processes_but_not_this_one(tmp_path: Path) -> None:
    _repo, wt = _repo_and_worktree(tmp_path)
    holders, err = find_worktree_process_holders(wt)
    assert err == "" and holders == []

    job = subprocess.Popen(
        [sys.executable, "-c", "import time; time.sleep(60)"], cwd=str(wt), start_new_session=True,
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )
    try:
        holders, err = find_worktree_process_holders(wt)
        assert err == ""
        assert [h["pid"] for h in holders] == [job.pid]
        assert f"PID {job.pid}" in describe_holders(holders)
    finally:
        job.kill()
        job.wait(timeout=30)


def test_remove_worktree_keeping_runs_reports_each_outcome(tmp_path: Path) -> None:
    repo, wt = _repo_and_worktree(tmp_path)
    (wt / "notes.txt").write_text("untracked\n", encoding="utf-8")

    refused = remove_worktree_keeping_runs(wt, force=False, root=repo)
    assert isinstance(refused, WorktreeRemoval)
    assert (refused.removed, refused.status) == (False, "git_refused")

    removed = remove_worktree_keeping_runs(wt, force=True, root=repo, trigger="unit")
    assert (removed.removed, removed.status) == (True, "removed")
    assert not wt.exists()
