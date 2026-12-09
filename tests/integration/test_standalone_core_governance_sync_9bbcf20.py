#!/usr/bin/env python3
"""Regression pins for the core-governance 9bbcf20 standalone bundle sync.

- Post-fork sync (`_standalone_post_fork_rebinding`) must keep uncommitted local edits, like governed
  promotion already does (tests/unit/test_pr_governance_preserves_local_edits.py). Earlier upstream
  renders used `read-tree --reset -u HEAD`, which wiped live Studio QRELS ledgers.
- `exclusive_sentinel_lock` is per-thread reentrant: a nested acquire must not self-deadlock on a
  second flock fd, and `reentrant=False` must refuse instead.
- The credential-isolation scanner knows the newer provider key names.
"""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from tools import _standalone_atomic_concurrency as ac
from tools import _standalone_post_fork_rebinding as pfr
from tools import _standalone_security_purity as sec

DIRTY_LEDGER = '{"labels": 38}\n'


def _git(root: Path, *args: str) -> str:
    out = subprocess.run(["git", "-C", str(root), *args], capture_output=True, text=True, check=True, timeout=30)
    return out.stdout.strip()


def _identity(root: Path) -> None:
    _git(root, "config", "user.email", "t@example.com")
    _git(root, "config", "user.name", "t")


def _clone_behind_origin(tmp_path: Path) -> Path:
    """Return a clone whose main is one commit behind origin/main (fast-forward available)."""
    seed, origin, clone = tmp_path / "seed", tmp_path / "origin.git", tmp_path / "clone"
    seed.mkdir()
    _git(seed, "init", "-q", "-b", "main")
    _identity(seed)
    (seed / "code.py").write_text("v1\n", encoding="utf-8")
    (seed / "ledger.json").write_text('{"labels": 22}\n', encoding="utf-8")
    _git(seed, "add", "-A")
    _git(seed, "commit", "-q", "-m", "base")
    subprocess.run(["git", "clone", "-q", "--bare", str(seed), str(origin)], check=True, timeout=30)
    subprocess.run(["git", "clone", "-q", str(origin), str(clone)], check=True, timeout=30)
    _identity(clone)
    _git(seed, "remote", "add", "origin", str(origin))
    (seed / "code.py").write_text("v2\n", encoding="utf-8")
    _git(seed, "commit", "-qam", "remote change")
    _git(seed, "push", "-q", "origin", "main")
    return clone


def test_post_fork_ff_keeps_dirty_untouched_file(tmp_path: Path) -> None:
    clone = _clone_behind_origin(tmp_path)
    (clone / "ledger.json").write_text(DIRTY_LEDGER, encoding="utf-8")
    res = pfr.sync_local_main_from_remote(clone)
    assert res["ok"] is True, res
    assert (clone / "code.py").read_text(encoding="utf-8") == "v2\n"
    assert (clone / "ledger.json").read_text(encoding="utf-8") == DIRTY_LEDGER


def test_post_fork_conflicting_local_edit_aborts_and_restores_main(tmp_path: Path) -> None:
    clone = _clone_behind_origin(tmp_path)
    before = _git(clone, "rev-parse", "main")
    (clone / "code.py").write_text("local unsaved edit\n", encoding="utf-8")
    res = pfr.sync_local_main_from_remote(clone)
    assert res["ok"] is False
    assert _git(clone, "rev-parse", "main") == before
    assert (clone / "code.py").read_text(encoding="utf-8") == "local unsaved edit\n"


def test_sentinel_lock_is_reentrant_per_thread(tmp_path: Path) -> None:
    sentinel = tmp_path / "ledger.json.mutex"
    with ac.exclusive_sentinel_lock(sentinel, timeout_sec=2.0):
        with ac.exclusive_sentinel_lock(sentinel, timeout_sec=2.0):
            assert sentinel.exists()
    assert sentinel.exists()  # sentinels are never unlinked


def test_sentinel_lock_non_reentrant_refuses_nested_acquire(tmp_path: Path) -> None:
    sentinel = tmp_path / "ledger.json.mutex"
    with ac.exclusive_sentinel_lock(sentinel, timeout_sec=2.0):
        with pytest.raises(BlockingIOError):
            with ac.exclusive_sentinel_lock(sentinel, timeout_sec=2.0, reentrant=False):
                pass


@pytest.mark.parametrize("name", ["GROQ_API_KEY", "OPENROUTER_API_KEY", "XAI_API_KEY", "HUGGINGFACEHUB_API_TOKEN"])
def test_newer_provider_keys_are_sensitive(name: str) -> None:
    assert name in sec.DEFAULT_SENSITIVE_ENV_VARS
