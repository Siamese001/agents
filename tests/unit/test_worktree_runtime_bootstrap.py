"""Worktree bootstrap: seed gitignored runtime data and pin PYTHONPATH to the worktree's sources."""
from __future__ import annotations

from pathlib import Path

from tools.pr_governance_core.worktree import (
    WORKTREE_ENV_FILE,
    WORKTREE_RUNTIME_DATA,
    bootstrap_worktree_runtime,
    cmd_bootstrap,
    seed_worktree_runtime_data,
    write_worktree_env_file,
)


def _fake_primary(root: Path) -> None:
    sqlite_rel, chroma_rel, sparse_rel = WORKTREE_RUNTIME_DATA[:3]
    (root / sqlite_rel).parent.mkdir(parents=True)
    (root / sqlite_rel).write_bytes(b"SQLite format 3\x00graph")
    (root / chroma_rel).mkdir(parents=True)
    (root / chroma_rel / "chroma.sqlite3").write_bytes(b"chroma")
    (root / sparse_rel).mkdir(parents=True)
    (root / sparse_rel / "fact_vectors.db").write_bytes(b"sparse")


def test_seed_copies_missing_runtime_data_and_is_idempotent(tmp_path: Path) -> None:
    root, wt = tmp_path / "main", tmp_path / "wt"
    _fake_primary(root)
    wt.mkdir()

    assert seed_worktree_runtime_data(root, wt) == list(WORKTREE_RUNTIME_DATA[:3])  # fake primary has only these
    sqlite_rel, chroma_rel, _ = WORKTREE_RUNTIME_DATA[:3]
    assert (wt / sqlite_rel).read_bytes() == (root / sqlite_rel).read_bytes()
    assert (wt / chroma_rel / "chroma.sqlite3").is_file()
    assert not (wt / chroma_rel).is_symlink()  # runtime-written stores must not be shared with main

    (wt / sqlite_rel).write_bytes(b"worktree-local")
    assert seed_worktree_runtime_data(root, wt) == []
    assert (wt / sqlite_rel).read_bytes() == b"worktree-local"


def test_seed_skips_sources_missing_in_primary(tmp_path: Path) -> None:
    root, wt = tmp_path / "main", tmp_path / "wt"
    root.mkdir()
    wt.mkdir()
    assert seed_worktree_runtime_data(root, wt) == []


def test_bootstrap_writes_pythonpath_env_file(tmp_path: Path) -> None:
    root, wt = tmp_path / "main", tmp_path / "wt"
    _fake_primary(root)
    wt.mkdir()

    _seeded, env_path = bootstrap_worktree_runtime(root, wt)
    text = env_path.read_text(encoding="utf-8")
    resolved = wt.resolve()
    assert env_path.name == ".worktree_env"
    assert f"{resolved}/resume_graph_engine/src:{resolved}/outreach_engine/src:{resolved}" in text
    assert text.count("export PYTHONPATH=") == 1


def test_worktree_env_file_is_git_ignored_so_teardown_stays_clean(tmp_path: Path) -> None:
    import subprocess

    from tools.pr_governance_core.common import sanitized_git_env

    env = sanitized_git_env()  # hooks export GIT_DIR/GIT_INDEX_FILE pointing at the outer repo
    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "init", "-q"], cwd=repo, env=env, check=True, timeout=30)
    bootstrap_worktree_runtime(tmp_path / "missing-primary", repo)
    status = subprocess.run(
        ["git", "status", "--porcelain"], cwd=repo, env=env, capture_output=True, text=True, check=True, timeout=30
    )
    assert status.stdout.strip() == ""
    bootstrap_worktree_runtime(tmp_path / "missing-primary", repo)  # idempotent exclude entry
    exclude = (repo / ".git" / "info" / "exclude").read_text(encoding="utf-8")
    assert exclude.splitlines().count("/.worktree_env") == 1


def test_write_worktree_env_file_is_idempotent_and_named(tmp_path: Path) -> None:
    first = write_worktree_env_file(tmp_path)
    second = write_worktree_env_file(tmp_path)
    assert first == second == tmp_path.resolve() / WORKTREE_ENV_FILE
    assert second.read_text(encoding="utf-8").count("export PYTHONPATH=") == 1


def test_cmd_bootstrap_rejects_non_worktree_and_primary_checkout(tmp_path: Path, capsys) -> None:
    import argparse

    root = tmp_path / "main"
    root.mkdir()
    assert cmd_bootstrap(argparse.Namespace(path=str(tmp_path / "nope"), repo_root=str(root))) == 1
    assert "not a git worktree" in capsys.readouterr().out
    (root / ".git").mkdir()
    assert cmd_bootstrap(argparse.Namespace(path=str(root), repo_root=str(root))) == 1
    assert "primary checkout" in capsys.readouterr().out


def test_cmd_bootstrap_seeds_linked_worktree(tmp_path: Path, capsys) -> None:
    import argparse

    root, wt = tmp_path / "main", tmp_path / "wt"
    _fake_primary(root)
    wt.mkdir()
    (wt / ".git").write_text("gitdir: elsewhere\n", encoding="utf-8")
    assert cmd_bootstrap(argparse.Namespace(path=str(wt), repo_root=str(root))) == 0
    out = capsys.readouterr().out
    assert "source" in out and WORKTREE_ENV_FILE in out
    assert (wt / WORKTREE_RUNTIME_DATA[0]).is_file()


def test_qrels_candidate_pools_are_seeded_and_never_tracked() -> None:
    """The >100 MB QRELS pools are gitignored local data; new worktrees must still receive them."""
    import subprocess
    from pathlib import Path

    from tools.pr_governance_core.worktree import WORKTREE_RUNTIME_DATA

    root = Path(__file__).resolve().parents[2]
    pools = (
        "data/qrels/qrels_authentic_candidate_pool.v1.json",
        "data/qrels/resume_qrels_authentic_candidate_pool.v1.json",
    )
    for rel in pools:
        assert rel in WORKTREE_RUNTIME_DATA, rel
        ignored = subprocess.run(["git", "-C", str(root), "check-ignore", "-q", "--no-index", rel], check=False, timeout=15)
        assert ignored.returncode == 0, f"{rel} must be gitignored"
