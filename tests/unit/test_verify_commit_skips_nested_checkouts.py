"""Tier 1 `--all` file collection must not descend into nested git checkouts.

Desktop sessions keep their worktrees under `.claude/worktrees/<slug>/`; pushing `main` runs
`verify_commit.py --all`, and scanning those folders let another session's files fail this repo's gate.
"""

from __future__ import annotations

from pathlib import Path

from tools.verify_commit import _collect_repository_files


def _write(p: Path, text: str) -> None:
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text, encoding="utf-8")


def test_nested_worktree_with_git_file_is_skipped(tmp_path: Path) -> None:
    _write(tmp_path / "pkg" / "ok.py", "x = 1\n")
    nested = tmp_path / ".claude" / "worktrees" / "other-session"
    _write(nested / ".git", "gitdir: /elsewhere/.git/worktrees/other-session\n")
    _write(nested / "broken.py", "  unexpected_indent = 1\n")
    py_files, _, secret_files = _collect_repository_files(tmp_path)
    rels = {str(p.relative_to(tmp_path)).replace("\\", "/") for p in py_files + secret_files}
    assert "pkg/ok.py" in rels
    assert not any(r.startswith(".claude/worktrees/") for r in rels), rels


def test_nested_clone_with_git_dir_is_skipped(tmp_path: Path) -> None:
    (tmp_path / "vendor_clone" / ".git").mkdir(parents=True)
    _write(tmp_path / "vendor_clone" / "mod.py", "y = 2\n")
    py_files, _, _ = _collect_repository_files(tmp_path)
    assert not any("vendor_clone" in str(p) for p in py_files)


def test_ordinary_claude_config_is_still_scanned(tmp_path: Path) -> None:
    _write(tmp_path / ".claude" / "hooks" / "hook.py", "z = 3\n")
    py_files, _, _ = _collect_repository_files(tmp_path)
    assert any(str(p).endswith(".claude/hooks/hook.py") for p in py_files)
