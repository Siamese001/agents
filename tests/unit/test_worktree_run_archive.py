"""Removing a merged worktree keeps its saved runs.

``git worktree remove`` deletes gitignored files, forced or not. These tests run real git worktrees in
temporary repositories and check that every removal path moves saved runs into the run archive first,
leaves the worktree when a run cannot be moved or another process still uses it, and that the storage
hygiene check neither flags nor cleans the archive.
"""

from __future__ import annotations

import errno
import hashlib
import json
import os
import sqlite3
import subprocess
import sys
import time
from pathlib import Path

import pytest

from tools.pr_governance_core.lifecycle import _teardown_merged_worktree
from tools.pr_governance_core.worktree import _remove_worktree_files
from tools.prune_merged_chat_worktrees import prune_merged_worktrees
from tools.storage_worktree_hygiene import run_post_merge_quick_hygiene, run_six_pillar_hygiene_audit
from tools.validate_sidecar_separation import DEFAULT_SIDECARS_ROOT, REPO_ROOT

RUN_REL = "resume_graph_engine/artifacts/apps_rg/runtime_proofs/full_resume_2186a600ca45"
BRANCH = "fix/keeps-runs"
SLUG = "fix_keeps_runs"


def _git(args: list[str], cwd: Path) -> subprocess.CompletedProcess[str]:
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    return subprocess.run(
        ["git", *args], cwd=str(cwd), env=env, shell=False, capture_output=True, text=True, timeout=30, check=True
    )


def _repo_with_merged_worktree(tmp_path: Path) -> tuple[Path, Path]:
    """Primary repo whose ``.worktrees/<slug>`` branch is merged into main; runtime proofs are gitignored."""
    repo = tmp_path.resolve() / "repo"
    repo.mkdir()
    _git(["init", "-q", "-b", "main"], repo)
    _git(["config", "user.email", "test@example.com"], repo)
    _git(["config", "user.name", "Test Operator"], repo)
    _git(["config", "commit.gpgsign", "false"], repo)
    (repo / ".gitignore").write_text(".worktrees/\nresume_graph_engine/artifacts/**/runtime_proofs/\n", encoding="utf-8")
    (repo / "README.md").write_text("# repo\n", encoding="utf-8")
    _git(["add", ".gitignore", "README.md"], repo)
    _git(["commit", "-q", "-m", "chore: init"], repo)
    wt = repo / ".worktrees" / SLUG
    _git(["worktree", "add", "-q", "-b", BRANCH, str(wt), "main"], repo)
    (wt / "feature.py").write_text("VALUE = 1\n", encoding="utf-8")
    _git(["add", "feature.py"], wt)
    _git(["commit", "-q", "-m", "fix: feature"], wt)
    _git(["merge", "-q", "--no-ff", BRANCH, "-m", f"Merge {BRANCH}"], repo)
    return repo, wt


def _seed_run(wt: Path, rel: str = RUN_REL) -> bytes:
    payload = os.urandom(4096)
    run = wt / rel
    (run / "lanes" / "summary").mkdir(parents=True)
    (run / "payload.bin").write_bytes(payload)
    (run / "lanes" / "summary" / "result.json").write_text('{"ok": true}\n', encoding="utf-8")
    return payload


def _archived(repo: Path, label: str = SLUG, rel: str = RUN_REL) -> Path:
    return repo / "artifacts" / "archives" / "saved_runs" / label / rel


def test_merge_teardown_forced_removal_archives_saved_runs(tmp_path: Path) -> None:
    """The incident path: plain removal refuses (untracked lock file), forced removal runs, the run survives."""
    repo, wt = _repo_with_merged_worktree(tmp_path)
    payload = _seed_run(wt)
    (wt / "scratch.lock").write_text("ephemeral\n", encoding="utf-8")  # makes plain `git worktree remove` refuse

    _teardown_merged_worktree(BRANCH, delete_branch=False, repo_root=repo)

    assert not wt.exists(), "a clean merged worktree is still removed"
    archived = _archived(repo)
    assert (archived / "payload.bin").read_bytes() == payload
    assert (archived / "lanes" / "summary" / "result.json").is_file()
    manifest = json.loads((repo / "artifacts/archives/saved_runs" / SLUG / "archive_manifest.json").read_text(encoding="utf-8"))
    event = manifest["events"][-1]
    assert event["trigger"] == "merge_teardown"
    assert [m["relative_path"] for m in event["moved"]] == [RUN_REL]
    assert event["failures"] == []
    assert "artifacts" not in _git(["status", "--porcelain"], repo).stdout, "the archive stays out of git"


def test_run_name_collision_keeps_both_runs(tmp_path: Path) -> None:
    repo, wt = _repo_with_merged_worktree(tmp_path)
    earlier = _archived(repo)
    earlier.mkdir(parents=True)
    (earlier / "payload.bin").write_bytes(b"earlier run")
    payload = _seed_run(wt)

    assert _remove_worktree_files(wt, force=True, root=repo)

    assert (earlier / "payload.bin").read_bytes() == b"earlier run"
    siblings = [p for p in earlier.parent.iterdir() if p.name.startswith(earlier.name + "__")]
    assert len(siblings) == 1 and (siblings[0] / "payload.bin").read_bytes() == payload


def test_move_failure_keeps_worktree_and_run(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    repo, wt = _repo_with_merged_worktree(tmp_path)
    payload = _seed_run(wt)
    real_rename = os.rename

    def _cross_device(src: object, dst: object) -> None:
        if str(wt) in str(src):
            raise OSError(errno.EXDEV, "Cross-device link")
        real_rename(src, dst)

    monkeypatch.setattr(os, "rename", _cross_device)

    assert _remove_worktree_files(wt, force=True, root=repo) is False
    assert wt.is_dir(), "the worktree is left for the operator"
    assert (wt / RUN_REL / "payload.bin").read_bytes() == payload
    assert not _archived(repo).exists()
    manifest = json.loads((repo / "artifacts/archives/saved_runs" / SLUG / "archive_manifest.json").read_text(encoding="utf-8"))
    assert "different disk" in manifest["events"][-1]["failures"][0]["reason"]


def test_process_running_in_worktree_is_not_killed_and_worktree_stays(tmp_path: Path) -> None:
    repo, wt = _repo_with_merged_worktree(tmp_path)
    payload = _seed_run(wt)
    job = subprocess.Popen(
        [sys.executable, "-c", "import time; time.sleep(120)"], cwd=str(wt), start_new_session=True,
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )
    try:
        assert _remove_worktree_files(wt, force=True, root=repo) is False
        _teardown_merged_worktree(BRANCH, delete_branch=False, repo_root=repo)
        time.sleep(0.5)
        assert job.poll() is None, "the job using the worktree must not be terminated"
        assert wt.is_dir()
        assert (wt / RUN_REL / "payload.bin").read_bytes() == payload, "runs of a busy worktree are not moved"
    finally:
        job.kill()
        job.wait(timeout=30)


def test_clean_worktree_without_runs_is_removed_and_nothing_archived(tmp_path: Path) -> None:
    repo, wt = _repo_with_merged_worktree(tmp_path)

    _teardown_merged_worktree(BRANCH, delete_branch=False, repo_root=repo)

    assert not wt.exists()
    assert not (repo / "artifacts").exists()


def test_dirty_authored_file_still_blocks_removal(tmp_path: Path) -> None:
    repo, wt = _repo_with_merged_worktree(tmp_path)
    payload = _seed_run(wt)
    (wt / "feature.py").write_text("VALUE = 2\n", encoding="utf-8")

    _teardown_merged_worktree(BRANCH, delete_branch=False, repo_root=repo)

    assert wt.is_dir()
    assert (wt / RUN_REL / "payload.bin").read_bytes() == payload, "a kept worktree keeps its runs in place"


def test_prune_merged_worktrees_archives_runs_before_removal(tmp_path: Path) -> None:
    repo, wt = _repo_with_merged_worktree(tmp_path)
    payload = _seed_run(wt)

    res = prune_merged_worktrees(repo, target_ref="main", delete_merged=True, active_cwd=repo)

    assert str(wt) in res["removed_worktrees"]
    assert (_archived(repo) / "payload.bin").read_bytes() == payload
    assert [m["relative_path"] for m in res["archived_runs"]] == [RUN_REL]


def _fsmonitor_supported() -> bool:
    probe = subprocess.run(
        ["git", "fsmonitor--daemon", "status"], capture_output=True, text=True, timeout=30, check=False, shell=False
    )
    return "not supported" not in (probe.stdout + probe.stderr).lower()


@pytest.mark.skipif(not _fsmonitor_supported(), reason="git fsmonitor daemon is not supported on this platform")
def test_git_fsmonitor_daemon_does_not_block_removal(tmp_path: Path) -> None:
    repo, wt = _repo_with_merged_worktree(tmp_path)
    _git(["fsmonitor--daemon", "start"], wt)
    try:
        assert _remove_worktree_files(wt, force=False, root=repo)
        assert not wt.exists()
    finally:
        if wt.exists():
            subprocess.run(["git", "fsmonitor--daemon", "stop"], cwd=str(wt), capture_output=True, timeout=30, check=False, shell=False)


def _hygiene_sandbox(tmp_path: Path) -> Path:
    sandbox = tmp_path / "hygiene_sandbox"
    (sandbox / "automations" / "prompts").mkdir(parents=True)
    for md_file in (REPO_ROOT / "automations" / "prompts").glob("*.md"):
        (sandbox / "automations" / "prompts" / md_file.name).write_text(md_file.read_text(encoding="utf-8"), encoding="utf-8")
    subprocess.run(["git", "init", "-q", "-b", "main", str(sandbox)], check=True, capture_output=True, timeout=30)
    return sandbox


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def test_storage_hygiene_neither_flags_nor_cleans_the_run_archive(tmp_path: Path) -> None:
    sandbox = _hygiene_sandbox(tmp_path)
    run = sandbox / "artifacts" / "archives" / "saved_runs" / "old-worktree" / RUN_REL
    run.mkdir(parents=True)
    for name in ("run_state.sqlite", "augmented_skills_graph.sqlite"):  # DELETE journal mode; a shadow graph name
        conn = sqlite3.connect(str(run / name))
        conn.execute("CREATE TABLE t (x INTEGER)")
        conn.execute("INSERT INTO t VALUES (1)")
        conn.commit()
        conn.close()
    stale_lock = run / "writer.lock"
    stale_lock.write_text("held\n", encoding="utf-8")
    old = time.time() - 3 * 86400
    os.utime(stale_lock, (old, old))
    (run / "__pycache__").mkdir()
    (run / "__pycache__" / "mod.cpython-312.pyc").write_bytes(b"c" * 64)
    before = {p.relative_to(run).as_posix(): _sha(p) for p in run.rglob("*") if p.is_file()}

    audit = run_six_pillar_hygiene_audit(repo_root=sandbox, sidecars_root=DEFAULT_SIDECARS_ROOT, remediate=False)
    assert audit["status"] == "PASS", audit["pillar_status"]
    assert not any("saved_runs" in d["db"] for d in audit["dbs"])

    run_six_pillar_hygiene_audit(repo_root=sandbox, sidecars_root=DEFAULT_SIDECARS_ROOT, remediate=True)
    run_post_merge_quick_hygiene(repo_root=sandbox)
    after = {p.relative_to(run).as_posix(): _sha(p) for p in run.rglob("*") if p.is_file()}
    assert after == before, "the archive is never modified or pruned"


def test_storage_hygiene_remediation_archives_unretained_runs_instead_of_deleting(tmp_path: Path) -> None:
    sandbox = _hygiene_sandbox(tmp_path)
    proofs = sandbox / "resume_graph_engine" / "artifacts" / "apps_rg" / "runtime_proofs"
    now = time.time()
    for name, age in (("full_resume_old", 7200), ("full_resume_new", 60)):
        r_dir = proofs / name
        r_dir.mkdir(parents=True)
        (r_dir / "payload.bin").write_bytes(name.encode("utf-8") * 20000)
        os.utime(r_dir, (now - age, now - age))

    pre = run_six_pillar_hygiene_audit(repo_root=sandbox, sidecars_root=DEFAULT_SIDECARS_ROOT, remediate=False)
    assert pre["sprawl"]["unretained_full_resume_count"] == 1

    post = run_six_pillar_hygiene_audit(repo_root=sandbox, sidecars_root=DEFAULT_SIDECARS_ROOT, remediate=True)
    assert post["status"] == "PASS", post["pillar_status"]
    assert (proofs / "full_resume_new").is_dir()
    assert not (proofs / "full_resume_old").exists()
    archived = sandbox / "artifacts" / "archives" / "saved_runs" / "main-checkout" / proofs.relative_to(sandbox) / "full_resume_old"
    assert (archived / "payload.bin").read_bytes() == b"full_resume_old" * 20000
