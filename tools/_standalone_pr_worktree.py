"""Auto-synced standalone PR worktree and local-merge promotion primitives fallback."""

from __future__ import annotations

import json
import os
from pathlib import Path
import re
import subprocess
from typing import Any, Mapping, Sequence

CORE_GOVERNANCE_LINTERS_SHA256 = "bdf90641c4691a65986dbb1c9c590b433ec47abc881ce22d83eb978e172989c7"

def clean_git_env(extra: Mapping[str, str] | None = None) -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if k not in ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_COMMON_DIR", "GIT_PREFIX")}
    if extra:
        env.update(extra)
    return env

def run_git_cmd(args: Sequence[str], cwd: Path, *, extra_env: Mapping[str, str] | None = None, timeout: float = 30.0) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", "-C", str(Path(cwd).resolve()), *args],
        env=clean_git_env(extra_env),
        capture_output=True,
        text=True,
        check=False,
        timeout=timeout,
    )

def slugify_worktree_branch(branch: str) -> str:
    return re.sub(r"[^a-zA-Z0-9]+", "_", branch.strip()).strip("_").lower()

def parse_porcelain_v2_z(raw: bytes) -> list[dict[str, Any]]:
    """Parse `git status --porcelain=v2 -z` output into structured entries."""
    tokens = raw.split(b"\0")
    out: list[dict[str, Any]] = []
    i = 0
    while i < len(tokens):
        tok = tokens[i]
        i += 1
        if not tok:
            continue
        text = tok.decode("utf-8", errors="surrogateescape")
        code = text[0]
        if code in ("1", "u"):
            parts = text.split(" ", 8 if code == "1" else 10)
            out.append({"type": code, "xy": parts[1], "path": parts[-1]})
        elif code == "2":
            parts = text.split(" ", 9)
            orig = tokens[i].decode("utf-8", errors="surrogateescape") if i < len(tokens) else ""
            i += 1
            out.append({"type": "2", "xy": parts[1], "path": parts[-1], "orig_path": orig})
        elif code in ("?", "!"):
            out.append({"type": code, "xy": code + code, "path": text[2:]})
    return out

def is_worktree_clean(wt_path: Path) -> bool:
    proc = run_git_cmd(["status", "--porcelain"], cwd=wt_path)
    return proc.returncode == 0 and not proc.stdout.strip()

def resolve_branch_head_and_tree(repo_root: Path, ref: str = "HEAD") -> tuple[str, str]:
    c_proc = run_git_cmd(["rev-parse", ref], cwd=repo_root)
    t_proc = run_git_cmd(["rev-parse", f"{ref}^{{tree}}"], cwd=repo_root)
    return (
        c_proc.stdout.strip() if c_proc.returncode == 0 else "",
        t_proc.stdout.strip() if t_proc.returncode == 0 else "",
    )

def create_feature_worktree(repo_root: Path, branch: str, *, base_ref: str = "HEAD") -> tuple[bool, Path | str]:
    """Create an isolated `.worktrees/<slug>` linked worktree for `branch`."""
    root = Path(repo_root).resolve()
    wt_dir = root / ".worktrees" / slugify_worktree_branch(branch)
    wt_dir.parent.mkdir(parents=True, exist_ok=True)
    if wt_dir.exists():
        return False, f"Worktree directory already exists: {wt_dir}"
    chk = run_git_cmd(["show-ref", "--verify", "--quiet", f"refs/heads/{branch}"], cwd=root)
    args = ["worktree", "add", str(wt_dir), branch] if chk.returncode == 0 else ["worktree", "add", "-b", branch, str(wt_dir), base_ref]
    proc = run_git_cmd(args, cwd=root)
    if proc.returncode != 0:
        return False, proc.stderr.strip() or proc.stdout.strip()
    return True, wt_dir

def verify_linear_ancestry(repo_root: Path, branch: str, target_branch: str = "main") -> tuple[bool, str]:
    """Check whether `target_branch` is an ancestor of `branch` (linear history)."""
    proc = run_git_cmd(["merge-base", "--is-ancestor", target_branch, branch], cwd=repo_root)
    if proc.returncode == 0:
        return True, "linear_ancestor"
    return False, f"Branch '{branch}' is behind '{target_branch}'; rebase required."

def sync_worktree_preserving_local_changes(
    root: Path, old_oid: str, new_oid: str, *, extra_env: dict[str, str] | None = None
) -> tuple[bool, str]:
    """Advance the primary checkout from `old_oid` to `new_oid` without discarding uncommitted local edits.

    Uses a two-way `read-tree -m -u` so only paths changed between the two commits are rewritten.
    Local modifications to untouched tracked files (e.g. live Studio ledgers) survive; a local edit that
    collides with an incoming change makes git refuse, and the caller restores the ref.
    """
    proc = run_git_cmd(["read-tree", "-m", "-u", old_oid, new_oid], cwd=root, extra_env=extra_env)
    if proc.returncode != 0:
        return False, proc.stderr.strip() or proc.stdout.strip()
    return True, "synced"


def promote_branch_local_merge(
    repo_root: Path,
    branch: str,
    *,
    target_branch: str = "main",
    message: str | None = None,
    mint_envelope_fn: Any = None,
    mode: str = "local-merge",
) -> dict[str, Any]:
    """Execute a governed `--no-ff` local-main merge with optional orthogonal DSSE authority."""
    root = Path(repo_root).resolve()
    old_main, _ = resolve_branch_head_and_tree(root, target_branch)
    br_head, _ = resolve_branch_head_and_tree(root, branch)
    if not old_main or not br_head:
        return {"ok": False, "reason": f"Unresolvable refs: {target_branch} or {branch}"}
    cur_branch = run_git_cmd(["rev-parse", "--abbrev-ref", "HEAD"], cwd=root).stdout.strip()
    if cur_branch != target_branch:
        return {"ok": False, "reason": f"Primary root HEAD is '{cur_branch}', expected '{target_branch}'."}
    mt = run_git_cmd(["merge-tree", "--write-tree", target_branch, branch], cwd=root)
    if mt.returncode != 0:
        return {"ok": False, "reason": f"Merge conflict preview failed: {mt.stdout.strip() or mt.stderr.strip()}"}
    tree_oid = mt.stdout.splitlines()[0].strip()
    commit_msg = message or f"Merge branch '{branch}' into {target_branch}"
    ct = run_git_cmd(["commit-tree", tree_oid, "-p", old_main, "-p", br_head, "-m", commit_msg], cwd=root)
    if ct.returncode != 0:
        return {"ok": False, "reason": f"commit-tree failed: {ct.stderr.strip()}"}
    new_main = ct.stdout.strip()
    extra_env: dict[str, str] = {"GOVERNED_PR_MERGE": "1"}
    if mint_envelope_fn is not None:
        env_obj = mint_envelope_fn(
            repo_root=root,
            ref_name=f"refs/heads/{target_branch}",
            old_oid=old_main,
            new_oid=new_main,
            op="merge_noff",
            mode=mode,
        )
        extra_env["GOVERNED_MERGE_AUTHORITY_ENVELOPE"] = json.dumps(env_obj, separators=(",", ":"))
    upd = run_git_cmd(["update-ref", f"refs/heads/{target_branch}", new_main, old_main], cwd=root, extra_env=extra_env)
    if upd.returncode != 0:
        return {"ok": False, "reason": f"update-ref failed: {upd.stderr.strip()}"}
    ok_sync, sync_detail = sync_worktree_preserving_local_changes(root, old_main, new_main)
    if not ok_sync:
        rb_env = dict(extra_env)
        if mint_envelope_fn is not None:
            rb_env["GOVERNED_MERGE_AUTHORITY_ENVELOPE"] = json.dumps(
                mint_envelope_fn(
                    repo_root=root,
                    ref_name=f"refs/heads/{target_branch}",
                    old_oid=new_main,
                    new_oid=old_main,
                    op="rollback",
                    mode=mode,
                ),
                separators=(",", ":"),
            )
        run_git_cmd(["update-ref", f"refs/heads/{target_branch}", old_main, new_main], cwd=root, extra_env=rb_env)
        return {
            "ok": False,
            "reason": f"local changes conflict with merge; '{target_branch}' restored to {old_main[:10]}: {sync_detail}",
        }
    return {"ok": True, "mode": mode, "op": "merge_noff", "old_main": old_main, "new_main": new_main, "tree_oid": tree_oid}

def remove_clean_worktree_and_branch(repo_root: Path, branch: str, wt_path: Path | None = None) -> dict[str, Any]:
    """Remove a clean merged worktree and delete its local branch ref."""
    root = Path(repo_root).resolve()
    removed_wt = False
    if wt_path is not None and Path(wt_path).is_dir():
        if not is_worktree_clean(Path(wt_path)):
            return {"ok": False, "reason": f"Refusing to remove dirty worktree: {wt_path}", "removed_worktree": False, "deleted_branch": False}
        rm_p = run_git_cmd(["worktree", "remove", str(Path(wt_path).resolve())], cwd=root)
        removed_wt = rm_p.returncode == 0
    run_git_cmd(["worktree", "prune"], cwd=root)
    del_p = run_git_cmd(["branch", "-d", branch], cwd=root)
    return {"ok": del_p.returncode == 0, "removed_worktree": removed_wt, "deleted_branch": del_p.returncode == 0}
