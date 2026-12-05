"""Governed promotion must never discard uncommitted local edits (live Studio QRELS ledgers)."""

from __future__ import annotations

import subprocess
from pathlib import Path

from tools._standalone_pr_worktree import promote_branch_local_merge


def _git(root: Path, *args: str) -> str:
    out = subprocess.run(
        ["git", "-C", str(root), *args], capture_output=True, text=True, check=True, timeout=30
    )
    return out.stdout.strip()


def _repo(tmp_path: Path) -> Path:
    root = tmp_path / "repo"
    root.mkdir()
    _git(root, "init", "-q", "-b", "main")
    _git(root, "config", "user.email", "t@example.com")
    _git(root, "config", "user.name", "t")
    (root / "code.py").write_text("v1\n", encoding="utf-8")
    (root / "ledger.json").write_text('{"labels": 22}\n', encoding="utf-8")
    _git(root, "add", "-A")
    _git(root, "commit", "-q", "-m", "base")
    _git(root, "checkout", "-q", "-b", "feat")
    (root / "code.py").write_text("v2\n", encoding="utf-8")
    _git(root, "commit", "-qam", "feat change")
    _git(root, "checkout", "-q", "main")
    return root


def test_dirty_untouched_file_survives_promotion(tmp_path: Path) -> None:
    root = _repo(tmp_path)
    dirty = '{"labels": 38}\n'
    (root / "ledger.json").write_text(dirty, encoding="utf-8")
    res = promote_branch_local_merge(root, "feat", message="fix(test): merge")
    assert res["ok"] is True, res
    assert (root / "code.py").read_text(encoding="utf-8") == "v2\n"
    assert (root / "ledger.json").read_text(encoding="utf-8") == dirty


def test_conflicting_local_edit_aborts_and_restores_main(tmp_path: Path) -> None:
    root = _repo(tmp_path)
    before = _git(root, "rev-parse", "main")
    (root / "code.py").write_text("local unsaved edit\n", encoding="utf-8")
    res = promote_branch_local_merge(root, "feat", message="fix(test): merge")
    assert res["ok"] is False
    assert _git(root, "rev-parse", "main") == before
    assert (root / "code.py").read_text(encoding="utf-8") == "local unsaved edit\n"
