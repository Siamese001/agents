#!/usr/bin/env python3
"""Regression pins for the core-governance cfe5049 bundle sync: batched egress blob reads.

`scan_commit_shas` now reads every blob of a commit through one `git cat-file --batch`. The pre-push
egress gate depends on it, so a parsing slip (offsets, missing objects, odd names) would silently let a
leak through. These tests drive real commits through the gate.
"""

from __future__ import annotations

import subprocess
from pathlib import Path

from tools import _standalone_egress_gate as eg

# Built at runtime so this file never contains a literal host home path (the pre-push gate scans it too).
LEAK = "snapshot = '" + "/".join(("", "Users", "someone", ".gemini", "brain", "x.json")) + "'\n"


def _git(root: Path, *args: str) -> str:
    out = subprocess.run(["git", "-C", str(root), *args], capture_output=True, text=True, check=True, timeout=30)
    return out.stdout.strip()


def _repo(tmp_path: Path) -> Path:
    root = tmp_path / "repo"
    root.mkdir()
    _git(root, "init", "-q", "-b", "main")
    _git(root, "config", "user.email", "t@example.com")
    _git(root, "config", "user.name", "t")
    return root


def _commit(root: Path, files: dict[str, str], msg: str) -> str:
    for rel, text in files.items():
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf-8")
    _git(root, "add", "-A")
    _git(root, "commit", "-q", "-m", msg)
    return _git(root, "rev-parse", "HEAD")


def test_leak_among_many_batched_files_is_found(tmp_path: Path) -> None:
    root = _repo(tmp_path)
    files = {f"pkg/m{i}.py": f"x{i} = {i}\n" * (i + 1) for i in range(12)}
    files["pkg/m7.py"] = "a = 1\n" + LEAK  # mid-batch, after blobs of varying sizes
    sha = _commit(root, files, "chore: many files")
    res = eg.scan_commit_shas(root, [sha])
    assert res["passed"] is False
    assert "HOST_HOME_PATH:pkg/m7.py" in res["findings"], res


def test_clean_commit_passes_and_every_blob_is_read(tmp_path: Path) -> None:
    root = _repo(tmp_path)
    sha = _commit(root, {f"d/f{i}.txt": "ok\n" * i for i in range(1, 6)}, "chore: clean")
    assert eg.scan_commit_shas(root, [sha])["passed"] is True
    blobs = eg._read_commit_blobs(root, sha, [f"d/f{i}.txt" for i in range(1, 6)])
    assert all(blobs[f"d/f{i}.txt"] == b"ok\n" * i for i in range(1, 6)), blobs


def test_names_with_spaces_and_missing_paths(tmp_path: Path) -> None:
    root = _repo(tmp_path)
    sha = _commit(root, {"dir with space/a b.py": LEAK}, "chore: spaced name")
    blobs = eg._read_commit_blobs(root, sha, ["dir with space/a b.py", "not/there.py"])
    assert blobs["dir with space/a b.py"] == LEAK.encode("utf-8")
    assert blobs["not/there.py"] is None
    assert "HOST_HOME_PATH:dir with space/a b.py" in eg.scan_commit_shas(root, [sha])["findings"]
