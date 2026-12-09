"""Auto-synced standalone post-fork sync and sequential rebinding primitives fallback."""

from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
from typing import Any, Mapping, Sequence

CORE_GOVERNANCE_LINTERS_SHA256 = "a75c13244dfb303d54ea0ac8f95226875b0f86301073717b0e87d949b42890a4"

def _git(args: Sequence[str], cwd: Path, *, extra_env: Mapping[str, str] | None = None, timeout: float = 30.0) -> subprocess.CompletedProcess[str]:
    env = {k: v for k, v in os.environ.items() if k not in ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_COMMON_DIR", "GIT_PREFIX")}
    if extra_env:
        env.update(extra_env)
    return subprocess.run(["git", "-C", str(Path(cwd).resolve()), *args], env=env, capture_output=True, text=True, check=False, timeout=timeout)

def _rev(repo_root: Path, ref: str) -> str:
    p = _git(["rev-parse", ref], cwd=repo_root)
    return p.stdout.strip() if p.returncode == 0 else ""

def detect_post_fork_sync_strategy(repo_root: Path, *, local_ref: str = "main", upstream_ref: str = "origin/main") -> str:
    """Classify sync relationship between local main and upstream ref."""
    loc = _rev(repo_root, local_ref)
    up = _rev(repo_root, upstream_ref)
    if not loc or not up:
        return "unresolvable"
    if loc == up:
        return "in_sync"
    if _git(["merge-base", "--is-ancestor", loc, up], cwd=repo_root).returncode == 0:
        return "fast_forward"
    if _git(["merge-base", "--is-ancestor", up, loc], cwd=repo_root).returncode == 0:
        return "local_ahead"
    loc_tree = _rev(repo_root, f"{local_ref}^{{tree}}")
    up_tree = _rev(repo_root, f"{upstream_ref}^{{tree}}")
    if loc_tree and loc_tree == up_tree:
        return "tree_identical_squash_or_rebase"
    return "diverged"

def sync_local_main_from_remote(
    repo_root: Path,
    *,
    remote: str = "origin",
    branch: str = "main",
    mint_envelope_fn: Any = None,
    mode: str = "remote-pr",
    allow_squash_rebind: bool = True,
) -> dict[str, Any]:
    """Synchronize local main with remote (FF, Squash-Rebind, or Rebase-Rebind) under DSSE authority."""
    root = Path(repo_root).resolve()
    fetch_p = _git(["fetch", remote, branch], cwd=root)
    if fetch_p.returncode != 0:
        return {"ok": False, "reason": f"git fetch failed: {fetch_p.stderr.strip()}"}
    old_oid = _rev(root, f"refs/heads/{branch}")
    new_oid = _rev(root, f"refs/remotes/{remote}/{branch}")
    strategy = detect_post_fork_sync_strategy(root, local_ref=branch, upstream_ref=f"{remote}/{branch}")
    if strategy == "in_sync":
        return {"ok": True, "strategy": strategy, "old_oid": old_oid, "new_oid": new_oid, "op": "noop"}
    if strategy == "local_ahead":
        return {"ok": False, "strategy": strategy, "reason": "Local main is ahead of remote; refusing overwrite."}
    if strategy == "diverged" and not allow_squash_rebind:
        return {"ok": False, "strategy": strategy, "reason": "Diverged history and squash/rebase rebind disabled."}
    op = "ff_remote" if strategy == "fast_forward" else "orphan_reset"
    extra_env: dict[str, str] = {"GOVERNED_PR_MERGE": "1"}
    if mint_envelope_fn is not None:
        env_obj = mint_envelope_fn(
            repo_root=root,
            ref_name=f"refs/heads/{branch}",
            old_oid=old_oid,
            new_oid=new_oid,
            op=op,
            mode=mode,
        )
        extra_env["GOVERNED_MERGE_AUTHORITY_ENVELOPE"] = json.dumps(env_obj, separators=(",", ":"))
    upd = _git(["update-ref", f"refs/heads/{branch}", new_oid, old_oid], cwd=root, extra_env=extra_env)
    if upd.returncode != 0:
        return {"ok": False, "strategy": strategy, "reason": f"update-ref failed: {upd.stderr.strip()}"}
    # Two-way read-tree rewrites only paths that differ between old and new, so uncommitted local edits
    # (e.g. live Studio ledgers) survive; a colliding local edit makes git refuse and the ref is restored.
    sync = _git(["read-tree", "-m", "-u", old_oid, new_oid], cwd=root)
    if sync.returncode != 0:
        rb_env = dict(extra_env)
        if mint_envelope_fn is not None:
            rb_env["GOVERNED_MERGE_AUTHORITY_ENVELOPE"] = json.dumps(
                mint_envelope_fn(
                    repo_root=root,
                    ref_name=f"refs/heads/{branch}",
                    old_oid=new_oid,
                    new_oid=old_oid,
                    op="rollback",
                    mode=mode,
                ),
                separators=(",", ":"),
            )
        _git(["update-ref", f"refs/heads/{branch}", old_oid, new_oid], cwd=root, extra_env=rb_env)
        detail = sync.stderr.strip() or sync.stdout.strip()
        return {
            "ok": False,
            "strategy": strategy,
            "reason": f"local changes conflict with sync; '{branch}' restored to {old_oid[:10]}: {detail}",
        }
    return {"ok": True, "strategy": strategy, "op": op, "old_oid": old_oid, "new_oid": new_oid}

def rebind_sequential_feature_branches(
    repo_root: Path,
    branches: Sequence[str],
    *,
    onto_ref: str = "main",
) -> list[dict[str, Any]]:
    """Verify or plan sequential rebinding of stacked feature branches onto updated `onto_ref`."""
    root = Path(repo_root).resolve()
    results: list[dict[str, Any]] = []
    for br in branches:
        br_oid = _rev(root, br)
        onto_oid = _rev(root, onto_ref)
        if not br_oid or not onto_oid:
            results.append({"branch": br, "status": "missing_ref", "conflict_free": False})
            continue
        mt = _git(["merge-tree", "--write-tree", onto_ref, br], cwd=root)
        results.append({
            "branch": br,
            "onto_ref": onto_ref,
            "onto_oid": onto_oid,
            "branch_oid": br_oid,
            "conflict_free": mt.returncode == 0,
            "status": "rebind_clean" if mt.returncode == 0 else "conflict_detected",
        })
    return results
