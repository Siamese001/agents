"""
PR Lifecycle: Review, Governed Merge to Main, Automatic Catch-Up Under Lock, and Teardown.
"""

from __future__ import annotations

import argparse
import contextlib
import datetime as dt
import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any, Dict, Optional, Tuple

from .common import (
    CHECKOUT_ROOT,
    ROOT,
    check_disjoint_base_advance_equivalence,
    check_merge_conflict,
    compute_branch_delta_digest,
    compute_first_parent_sync,
    resolve_python,
    run_git,
    sanitized_git_env,
    slugify_branch,
)
from .inspection import (
    career_fact_freeze_merge_precheck,
    career_fact_freeze_working_tree_check,
    get_feature_branches,
)
from .merge_approval import find_branch_merge_approval
from .merge_lock import GovernedMergeQueueLock, resolve_git_common_dir
from .worktree import (
    _find_worktree_dir,
    _remove_worktree_files,
    list_active_worktrees,
    provision_isolated_worktree,
    resolve_branch_worktree,
)
from tools.verify_main_readiness import (
    READINESS_WALL_CLOCK_S,
    VERIFY_COMMIT_ALL_TIMEOUT_S,
    readiness_wall_clock_s,
    run_gate_subprocess,
)


_SKILLS_GRAPH_SSOT_PREFIXES = (
    "resume_graph_engine/src/apps_rg/fact_inventory/",
    "resume_graph_engine/artifacts/apps_rg/fact_inventory/",
)


def _refresh_skills_graph_sqlite_if_changed(repo_root: Path, pre_merge_main_sha: str) -> bool:
    """Auto-materialize main's gitignored augmented_skills_graph.sqlite when graph SSOT files change."""
    if not pre_merge_main_sha:
        return False
    changed = run_git(["diff", "--name-only", pre_merge_main_sha, "HEAD"], cwd=repo_root, check=False).splitlines()
    if not any(path.strip().startswith(_SKILLS_GRAPH_SSOT_PREFIXES) for path in changed):
        return False
    rge_root = repo_root / "resume_graph_engine"
    if not (rge_root / "src" / "apps_rg" / "fact_inventory" / "skills_graph" / "materializer.py").exists():
        return False
    # The rebuild reads working files, not the commit: a frozen file edited in the primary checkout while the
    # gate ran must not be built into the live graph. Inert until the freeze is installed.
    tree_ok, tree_lines = career_fact_freeze_working_tree_check(repo_root)
    if not tree_ok:
        raise RuntimeError("Graph refresh refused: " + "\n".join(tree_lines))
    py = resolve_python()
    env = dict(os.environ)
    env["PYTHONPATH"] = str(rge_root / "src")
    code = (
        "from pathlib import Path; "
        "from apps_rg.fact_inventory.skills_graph.materializer import materialize_augmented_skills_graph_sqlite; "
        f"rge = Path({str(rge_root)!r}); "
        "res = materialize_augmented_skills_graph_sqlite(repo_root=rge, db_path=rge / 'artifacts/apps_rg/fact_inventory/augmented_skills_graph.sqlite'); "
        "print(f'Refreshed augmented_skills_graph.sqlite (digest={res.get(\"canonical_graph_digest\", \"\")[:16]})')"
    )
    proc = subprocess.run([py, "-B", "-c", code], cwd=repo_root, env=env, capture_output=True, text=True, timeout=180.0)
    if proc.returncode != 0:
        raise RuntimeError(f"Auto-refresh of augmented_skills_graph.sqlite failed:\n{proc.stdout}{proc.stderr}")
    print(f"✅ {proc.stdout.strip()}")
    return True


def _is_disjoint_rebase_equivalent(
    repo_root: Path,
    branch: str,
    old_head_sha: str,
    new_head_sha: str,
    old_base_sha: str,
) -> Tuple[bool, str]:
    """Verifies whether `new_head_sha` is a pure disjoint rebase of `old_head_sha` onto current `main`."""
    if not old_head_sha or not new_head_sha:
        return False, ""
    try:
        main_sha = run_git(["rev-parse", "main"], cwd=repo_root, check=False).strip()
        if not main_sha:
            return False, ""
        if not old_base_sha:
            old_base_sha = run_git(["merge-base", "main", old_head_sha], cwd=repo_root, check=False).strip()
        if not old_base_sha:
            return False, ""

        old_delta = compute_branch_delta_digest(repo_root, ref=old_head_sha, base_ref=old_base_sha)
        new_delta = compute_branch_delta_digest(repo_root, ref=new_head_sha, base_ref=main_sha)
        if old_delta and new_delta and old_delta != new_delta:
            return False, ""

        branch_diff = [
            line.strip()
            for line in run_git(["diff", "--name-only", f"{main_sha}...{new_head_sha}"], cwd=repo_root, check=False).splitlines()
            if line.strip()
        ]
        is_disjoint, _ = check_disjoint_base_advance_equivalence(
            old_base_sha, main_sha, branch_diff, repo_root=repo_root
        )
        return is_disjoint, main_sha
    except Exception:
        return False, ""


def _resolve_pr_review_receipt(
    branch: str, slug: str, head_sha: str, repo_root: Optional[Path] = None
) -> Optional[Dict[str, Any]]:
    """Resolves and parses PR review receipt for the branch, supporting disjoint rebase rebinding."""
    root = repo_root or ROOT
    candidates = [
        root / "reports" / f"pr_review_{slug}_receipt.json",
        root / ".worktrees" / slug / "reports" / f"pr_review_{slug}_receipt.json",
    ]
    for c in candidates:
        if not c.is_file():
            continue
        try:
            data = json.loads(c.read_text(encoding="utf-8"))
            if not isinstance(data, dict):
                continue
            if data.get("branch") not in (None, branch):
                continue
            rec_sha = str(data.get("head_sha") or data.get("head_commit_sha") or "")
            if not head_sha or rec_sha == head_sha:
                return data
            if data.get("terminal_outcome") == "PASS" and data.get("clean_merge") is True and rec_sha and head_sha:
                old_base = str(data.get("base_commit_sha") or "")
                is_disjoint, new_main = _is_disjoint_rebase_equivalent(
                    root, branch, rec_sha, head_sha, old_base
                )
                if is_disjoint:
                    rebound = dict(data)
                    rebound["head_sha"] = head_sha
                    rebound["commits_behind"] = 0
                    if new_main:
                        rebound["base_commit_sha"] = new_main
                    with contextlib.suppress(Exception):
                        c.write_text(json.dumps(rebound, indent=2) + "\n", encoding="utf-8")
                    return rebound
        except (OSError, ValueError, TypeError, RuntimeError):
            pass
    return None


def _validate_merge_receipt(
    branch: str, slug: str, head_sha: str, repo_root: Optional[Path] = None
) -> bool:
    """Verifies that a passing review receipt exists, is not stale, and aligns with main."""
    root = repo_root or ROOT
    receipt = _resolve_pr_review_receipt(branch, slug, head_sha, repo_root=root)
    if not receipt:
        return False
    if receipt.get("terminal_outcome") != "PASS":
        return False
    if receipt.get("head_sha") != head_sha:
        return False
    return True


def _check_merge_cleanliness(branch: str, repo_root: Optional[Path] = None) -> bool:
    """Checks that the worktree for the branch is clean."""
    root = repo_root or ROOT
    for wt in list_active_worktrees(root, ignore_review_artifacts=True):
        if wt.get("branch") == branch and wt.get("dirty"):
            print(f"❌ Error: Worktree for '{branch}' has uncommitted modifications: {wt.get('summary')}")
            return False
    return True


def verify_checker_lock_human_approval(
    repo_root: Path,
    branch: str,
    *,
    hitl_db_path: Optional[Path] = None,
) -> Tuple[bool, str]:
    """Enforce authentic human_operator merge authorization when a branch touches checker-locked paths or two-sided diffs."""
    policy_file = repo_root / "config" / "governance" / "risk_lanes_policy.json"
    if not policy_file.is_file():
        return True, "unconfigured_sandbox"
    try:
        from tools.change_lane_classifier import classify_paths

        diff_paths = [
            ln.strip()
            for ln in run_git(["diff", "--name-only", f"main...{branch}"], cwd=repo_root, check=False).splitlines()
            if ln.strip()
        ]
        if not diff_paths:
            return True, "empty_diff"
        lane_info = classify_paths(diff_paths, repo_root=repo_root)
    except Exception as exc:  # guardian: allow-broad-exception -- fail closed if classifier fails on governed repo
        return False, f"CHECKER_LOCK_CLASSIFIER_ERROR: {exc}"

    if not lane_info.get("requires_human_approval"):
        return True, "human_approval_not_required"

    candidate_dbs: list[Path] = []
    if hitl_db_path is not None:
        candidate_dbs.append(Path(hitl_db_path))
    else:
        common = resolve_git_common_dir(repo_root)
        roots = [repo_root] + ([common.parent] if common.name == ".git" else [])
        for root in roots:
            candidate_dbs.append(root / "artifacts" / "governance" / "hitl_decisions.sqlite")
            candidate_dbs.append(root / ".local_data" / "global_hitl_decisions.sqlite")
        candidate_dbs.append(
            Path.home() / ".gemini" / "config" / "plugins" / "core-governance" / ".local_data" / "global_hitl_decisions.sqlite"
        )

    try:
        approved, detail = find_branch_merge_approval(repo_root, branch, candidate_dbs)
    except Exception as exc:  # guardian: allow-broad-exception -- fail closed if git or the ledger lookup fails
        approved, detail = False, f"approval lookup failed: {exc}"
    if approved:
        return True, f"verified_human_operator_approval:{detail}"

    return (
        False,
        "CHECKER_LOCK_HUMAN_APPROVAL_REQUIRED: branch modifies locked scanner/checker files or contains a "
        f"two-sided author/checker diff, and {detail}. Ask for approval via ask_question with the branch name "
        f"'{branch}' in the question, after the last commit, before merge.",
    )


# Whole-gate upper bound for the readiness child, derived from the stage table and scheduler so it can never
# undercut the stages it contains (it was 2700 while the stages summed to 3330, so the outer kill fired first and
# lost the output). Calls use readiness_wall_clock_s() for their scheduling mode, which is at most this value.
DEFAULT_READINESS_WALL_CLOCK_SECONDS = READINESS_WALL_CLOCK_S


def _check_merge_prerequisites(branch: str, repo_root: Optional[Path] = None) -> int:
    """Validates that branch exists and is not main."""
    root = repo_root or ROOT
    if branch in ("main", "master"):
        print(f"❌ Error: Cannot merge '{branch}' into itself.")
        return 1

    branches = get_feature_branches(repo_root=root)
    try:
        cur = run_git(["rev-parse", "--abbrev-ref", "HEAD"], cwd=root).strip()
        if branch not in branches and cur != branch:
            print(f"❌ Error: Branch '{branch}' does not exist.")
            return 1
    except Exception:
        if branch not in branches:
            print(f"❌ Error: Branch '{branch}' does not exist.")
            return 1
    return 0


def cmd_review(args: argparse.Namespace) -> int:
    """Executes pre-merge review validation (cleanliness, mergeability, readiness)."""
    branch = args.branch
    repo_root = getattr(args, "repo_root", None) or ROOT
    slug = slugify_branch(branch)
    print("=" * 80)
    print(f"  PRE-MERGE REVIEW VALIDATION: {branch}")
    print("=" * 80)

    if _check_merge_prerequisites(branch, repo_root) != 0:
        return 1

    if not _check_merge_cleanliness(branch, repo_root):
        return 1

    wt_info = resolve_branch_worktree(repo_root, branch, ignore_review_artifacts=True)
    wt_dir = Path(str(wt_info["path"])) if (wt_info and wt_info.get("path")) else repo_root

    behind, ahead = compute_first_parent_sync("main", branch, cwd=wt_dir)
    print(f"Branch Status: {ahead} ahead, {behind} behind main.")

    is_clean, conflict_msg = check_merge_conflict("main", branch, cwd=wt_dir)
    if not is_clean:
        print(f"❌ Conflict detected between 'main' and '{branch}':\n   {conflict_msg[:300]}")
        return 1
    print("✅ In-memory merge tree check: CLEAN (no merge conflicts).")

    # Surface non-blocking AI-SDLC risk-lane classification and batch advisories
    try:
        from tools.change_lane_classifier import classify_paths, collect_git_changed_paths

        diff_paths, churn_loc = collect_git_changed_paths(wt_dir, staged=False, base_ref="main")
        if diff_paths:
            lane_info = classify_paths(diff_paths, repo_root=wt_dir, churn_loc=churn_loc)
            print(f"Risk Classification: {lane_info['lane_name']} (Lane {lane_info['effective_lane']}, {len(diff_paths)} file(s)).")
            for adv in lane_info.get("advisories", []):
                print(f"  [ADVISORY:{adv['code']}] {adv['message']}")
    except (ImportError, OSError, ValueError, KeyError):
        pass

    # Run readiness suite
    py = resolve_python()
    readiness_script = wt_dir / "tools" / "verify_main_readiness.py"
    if not readiness_script.exists():
        readiness_script = repo_root / "tools" / "verify_main_readiness.py"

    head_sha = run_git(["rev-parse", branch], cwd=wt_dir).strip()
    if getattr(args, "skip_readiness_run", False):
        verified_existing = False
        for cand_r in (
            wt_dir / "reports" / "readiness" / f"local_main_readiness_{slug}_receipt.json",
            repo_root / "reports" / "readiness" / f"local_main_readiness_{slug}_receipt.json",
        ):
            if cand_r.is_file():
                try:
                    rdoc = json.loads(cand_r.read_text(encoding="utf-8"))
                    rsha = str(rdoc.get("head_sha") or rdoc.get("head_commit_sha") or "").strip()
                    if rdoc.get("terminal_outcome") == "PASS" and head_sha and rsha == head_sha:
                        verified_existing = True
                        break
                except (OSError, ValueError, TypeError):
                    continue
        if not verified_existing:
            print(
                f"❌ --skip-readiness-run rejected fail-closed: missing or stale readiness receipt for HEAD {head_sha[:10]}."
            )
            return 1
    elif readiness_script.exists():
        print("\nExecuting readiness gate verification...")
        r_cmd = [py, str(readiness_script), "--repo-root", str(wt_dir), "--branch", branch]
        if getattr(args, "fail_fast", False):
            r_cmd.append("--fail-fast")
        if getattr(args, "recheck_failed_only", False):
            r_cmd.append("--recheck-failed-only")
        if getattr(args, "full", False):
            r_cmd.append("--full")
        r_res = run_gate_subprocess(
            r_cmd, cwd=wt_dir, timeout_s=readiness_wall_clock_s(fail_fast="--fail-fast" in r_cmd), label="pre-merge readiness"
        )
        if not r_res.ok:
            print("❌ Readiness verification failed.")
            return 1
        print("✅ Readiness verification passed.")
    else:
        verify_commit_script = wt_dir / "tools" / "verify_commit.py"
        if verify_commit_script.exists():
            print("\nExecuting Tier 1 structural verification...")
            v_res = run_gate_subprocess(
                [py, str(verify_commit_script), "--all"],
                cwd=wt_dir,
                timeout_s=VERIFY_COMMIT_ALL_TIMEOUT_S,
                label="pre-merge verify_commit --all",
            )
            if not v_res.ok:
                print("❌ Tier 1 structural verification failed.")
                return 1
            print("✅ Tier 1 structural verification passed.")

    base_sha = run_git(["merge-base", "main", branch], cwd=wt_dir, check=False).strip()
    diff_names = [
        line
        for line in run_git(
            ["diff", "--name-only", f"main...{branch}"], cwd=repo_root, check=False
        ).splitlines()
        if line.strip()
    ]

    review_receipt = {
        "pr_type": "LOCAL_FEATURE_BRANCH_REVIEW",
        "branch": branch,
        "head_sha": head_sha,
        "base": "main",
        "base_commit_sha": base_sha,
        "timestamp_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "commits_ahead": ahead,
        "commits_behind": behind,
        "modified_files_count": len(diff_names),
        "clean_merge": True,
        "readiness_verified": True,
        "terminal_outcome": "PASS",
    }

    reports_dir = repo_root / "reports"
    reports_dir.mkdir(parents=True, exist_ok=True)
    receipt_file = reports_dir / f"pr_review_{slug}_receipt.json"
    receipt_file.write_text(json.dumps(review_receipt, indent=2) + "\n", encoding="utf-8")

    if wt_dir.resolve() != repo_root.resolve():
        wt_reports = wt_dir / "reports"
        wt_reports.mkdir(parents=True, exist_ok=True)
        (wt_reports / f"pr_review_{slug}_receipt.json").write_text(
            json.dumps(review_receipt, indent=2) + "\n", encoding="utf-8"
        )

    print(f"✅ PR Review Receipt recorded: {receipt_file}")
    print("=" * 80)
    print("✅ PRE-MERGE REVIEW PASSED")
    print("=" * 80)
    return 0


def _rebind_receipt_after_disjoint_catchup(
    repo_root: Path, branch: str, slug: str, new_head_sha: str, new_main_sha: str
) -> None:
    """Rebinds an existing passing review receipt to the new rebased HEAD when catch-up is disjoint."""
    for receipt_file in (
        repo_root / "reports" / f"pr_review_{slug}_receipt.json",
        repo_root / ".worktrees" / slug / "reports" / f"pr_review_{slug}_receipt.json",
    ):
        if not receipt_file.is_file():
            continue
        with contextlib.suppress(Exception):
            data = json.loads(receipt_file.read_text(encoding="utf-8"))
            if isinstance(data, dict) and data.get("terminal_outcome") == "PASS":
                data["head_sha"] = new_head_sha
                data["base_commit_sha"] = new_main_sha
                data["commits_behind"] = 0
                receipt_file.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")


def _catch_up_queued_branch_under_lock(
    branch: str, slug: str, repo_root: Path
) -> Tuple[bool, bool]:
    """When a queued PR wakes up after main has moved, automatically catches up onto main under lock."""
    try:
        main_head_sha = run_git(["rev-parse", "main"], cwd=repo_root, check=False).strip()
        base_ancestor = run_git(["merge-base", "main", branch], cwd=repo_root, check=False).strip()
    except Exception:
        return True, True

    if not main_head_sha or not base_ancestor or base_ancestor == main_head_sha:
        return True, True

    from .sync import rebase_branch_onto_main

    wt = resolve_branch_worktree(repo_root, branch, ignore_review_artifacts=True)
    wt_dir = Path(str(wt["path"])) if (wt and Path(str(wt["path"])).is_dir()) else None
    rebase_cwd = wt_dir or repo_root

    print(f"🔄 Queue wake-up: catching up '{branch}' onto updated main ({main_head_sha[:8]})...")

    is_jit = False
    if wt_dir is None:
        jit_path = repo_root / ".worktrees" / slug
        print(f"⚡ JIT rehydration: provisioning temporary worktree for queue rebase at {jit_path}...")
        try:
            provision_isolated_worktree(repo_root, jit_path, branch, "main")
            wt_dir = jit_path
            rebase_cwd = jit_path
            is_jit = True
        except Exception as e:
            print(f"❌ Post-pause JIT rehydration failed for '{branch}': {e}")
            return False, False

    outcome = rebase_branch_onto_main(
        branch=branch,
        base_branch="main",
        repo_root=repo_root,
        work_dir=rebase_cwd,
        use_lock=False,
        timeout_sec=120.0,
    )
    if outcome.status not in ("SUCCESS", "UP_TO_DATE"):
        if is_jit and wt_dir is not None:
            _remove_worktree_files(wt_dir, force=True, root=repo_root, trigger="queue_rebase_jit_teardown")
        print(f"❌ Post-pause catch-up rebase failed for '{branch}': {outcome.message}")
        return False, False

    if is_jit and wt_dir is not None:
        print(f"⚡ JIT teardown: cleaning up temporary queue rebase worktree at {wt_dir}...")
        _remove_worktree_files(wt_dir, force=False, root=repo_root, trigger="queue_rebase_jit_teardown")

    branch_diff = [
        line.strip()
        for line in run_git(["diff", "--name-only", f"{main_head_sha}...{branch}"], cwd=repo_root, check=False).splitlines()
        if line.strip()
    ]
    is_disjoint, reason = check_disjoint_base_advance_equivalence(
        base_ancestor, main_head_sha, branch_diff, repo_root=repo_root
    )
    if is_disjoint:
        new_head = run_git(["rev-parse", branch], cwd=repo_root, check=False).strip()
        if new_head:
            _rebind_receipt_after_disjoint_catchup(repo_root, branch, slug, new_head, main_head_sha)
    else:
        print(f"ℹ️ Overlapping mainline changes detected ({reason}); requiring post-rebase re-verification.")

    return True, is_disjoint


def verify_ephemeral_merge_tree(
    repo_root: Path, main_ref: str, branch_ref: str
) -> Tuple[bool, str]:
    """Verifies combined main + branch tree in-memory via git merge-tree --write-tree before mutating main."""
    try:
        proc = subprocess.run(
            ["git", "merge-tree", "--write-tree", main_ref, branch_ref],
            cwd=repo_root,
            env=sanitized_git_env(),
            capture_output=True,
            text=True,
            check=False,
            timeout=30.0,
        )
        if proc.returncode != 0:
            detail = (proc.stderr or proc.stdout).strip()
            return False, f"Ephemeral merge-tree conflict detected: {detail[:240]}"
        tree_oid = proc.stdout.splitlines()[0].strip() if proc.stdout.strip() else ""
        return True, tree_oid
    except Exception as exc:
        return False, f"git merge-tree check failed: {exc}"


def atomic_rollback_main_to_sha(repo_root: Path, pre_merge_main_sha: str) -> bool:
    """Atomically restores refs/heads/main and working tree to pre_merge_main_sha on post-merge failure (DSSE op=rollback)."""
    if not pre_merge_main_sha:
        return False
    try:
        rb_env = sanitized_git_env()
        rb_env["GOVERNED_PR_MERGE"] = "1"
        cur_p = subprocess.run(["git", "rev-parse", "refs/heads/main"], cwd=repo_root, env=rb_env, capture_output=True, text=True, check=False, timeout=10.0)
        cur_main = cur_p.stdout.strip() if cur_p.returncode == 0 else ""
        try:
            import json as _json
            from tools._standalone_dsse_merge_authority import mint_merge_authority_envelope
            if cur_main:
                env_obj = mint_merge_authority_envelope(
                    repo_root=repo_root, ref_name="refs/heads/main", old_oid=cur_main, new_oid=pre_merge_main_sha, op="rollback", mode="local-merge"
                )
                rb_env["GOVERNED_MERGE_AUTHORITY_ENVELOPE"] = _json.dumps(env_obj, separators=(",", ":"))
        except Exception:  # guardian: allow-broad-exception -- atomic rollback must proceed even if optional DSSE envelope minting fails
            pass
        subprocess.run(
            ["git", "update-ref", "refs/heads/main", pre_merge_main_sha],
            cwd=repo_root,
            env=rb_env,
            capture_output=True,
            text=True,
            check=True,
            timeout=15.0,
        )
        # Two-way sync (current main -> pre-merge main) keeps uncommitted local edits in untouched files.
        subprocess.run(
            ["git", "read-tree", "-m", "-u", cur_main, pre_merge_main_sha],
            cwd=repo_root,
            env=sanitized_git_env(),
            capture_output=True,
            text=True,
            check=True,
            timeout=15.0,
        ) if cur_main else subprocess.run(
            ["git", "read-tree", "--reset", "-u", "HEAD"],
            cwd=repo_root,
            env=sanitized_git_env(),
            capture_output=True,
            text=True,
            check=True,
            timeout=15.0,
        )
        return True
    except (OSError, RuntimeError, subprocess.SubprocessError):
        return False


def _execute_merge_under_lock(
    branch: str,
    title: str,
    slug: str,
    repo_root: Optional[Path] = None,
) -> int:
    """Executes the actual merge into main under lock after all prerequisites pass."""
    root = repo_root or ROOT

    with GovernedMergeQueueLock(branch=branch, repo_root=root):
        main_base_sha = run_git(["rev-parse", "HEAD"], check=True, cwd=root).strip()
        try:
            base_ancestor = run_git(["merge-base", "HEAD", branch], check=True, cwd=root).strip()
        except Exception:
            print(f"❌ [MERGE_BLOCKED] Cannot find merge-base between HEAD and '{branch}'.")
            return 1

        if base_ancestor != main_base_sha:
            print(
                f"❌ [MERGE_BLOCKED] Base mismatch: 'main' ({main_base_sha[:8]}) "
                f"has advanced beyond merge-base ({base_ancestor[:8]}). Branch must be caught up."
            )
            return 1

        branch_head_sha = run_git(["rev-parse", branch], check=True, cwd=root).strip()

        r_data = _resolve_pr_review_receipt(branch, slug, branch_head_sha, repo_root=root)
        if not isinstance(r_data, dict):
            print(f"❌ [MERGE_BLOCKED] Missing or invalid PR Review Receipt for '{branch}'.")
            return 1
        if r_data.get("terminal_outcome") != "PASS":
            print(f"❌ [MERGE_BLOCKED] PR Review Receipt outcome is not PASS (was '{r_data.get('terminal_outcome')}').")
            return 1
        if r_data.get("head_sha") != branch_head_sha:
            print("❌ [MERGE_BLOCKED] PR Review Receipt is stale! The branch has new commits.")
            return 1

        mt_ok, mt_detail = verify_ephemeral_merge_tree(root, "main", branch)
        if not mt_ok:
            print(f"❌ [MERGE_BLOCKED] {mt_detail}")
            return 1

        merge_msg = f"Merge branch '{branch}' into main ({title})"
        print(f"Executing governed merge: {merge_msg} (tree {mt_detail[:10]})...")

        merge_receipt = {
            "pr_type": "LOCAL_FEATURE_BRANCH_MERGE",
            "branch": branch,
            "head_sha": branch_head_sha,
            "target": "main",
            "branch_head_sha": branch_head_sha,
            "main_base_sha": main_base_sha,
            "merge_message": merge_msg,
            "timestamp_utc": dt.datetime.now(dt.timezone.utc).isoformat(),
            "terminal_outcome": "PASS",
        }
        merge_receipt_file = root / "reports" / f"pr_merge_{slug}_receipt.json"
        merge_receipt_file.parent.mkdir(parents=True, exist_ok=True)
        merge_receipt_file.write_text(json.dumps(merge_receipt, indent=2) + "\n", encoding="utf-8")

        full_commit_msg = (
            f"{merge_msg}\n\n"
            f"PR-Merge-Target: main\n"
            f"PR-Branch-Head: {branch_head_sha}\n"
            f"PR-Main-Base: {main_base_sha}\n"
            f"PR-Terminal-Outcome: PASS"
        )
        from tools._standalone_dsse_merge_authority import (
            ENFORCEMENT_SENTINEL_NAME,
            mint_merge_authority_envelope,
            resolve_git_common_dir,
        )
        from tools._standalone_pr_worktree import promote_branch_local_merge

        if (resolve_git_common_dir(root) / ENFORCEMENT_SENTINEL_NAME).is_file():
            pm = promote_branch_local_merge(
                root,
                branch,
                target_branch="main",
                message=full_commit_msg,
                mint_envelope_fn=mint_merge_authority_envelope,
                mode="local-merge",
            )
            if not pm.get("ok"):
                print(f"❌ DSSE governed local-merge failed: {pm.get('reason')}")
                return 1
        else:
            merge_res = subprocess.run(
                ["git", "merge", "--no-ff", "--no-commit", branch],
                cwd=root,
                env=sanitized_git_env(),
                capture_output=True,
                text=True,
                timeout=180.0,
            )
            if merge_res.returncode != 0:
                print(f"❌ Merge failed:\n{merge_res.stderr}")
                subprocess.run(["git", "merge", "--abort"], cwd=root, env=sanitized_git_env(), capture_output=True, text=True, timeout=30.0)
                return 1

            commit_env = sanitized_git_env({"GOVERNED_PR_MERGE": "1"})
            commit_res = subprocess.run(
                ["git", "commit", "-m", full_commit_msg],
                cwd=root,
                capture_output=True,
                text=True,
                env=commit_env,
                timeout=300.0,
            )
            if commit_res.returncode != 0:
                print(f"❌ Merge commit creation failed:\n{commit_res.stderr}")
                subprocess.run(["git", "merge", "--abort"], cwd=root, env=sanitized_git_env(), capture_output=True, text=True, timeout=30.0)
                return 1

        merge_sha = run_git(["rev-parse", "HEAD"], check=True, cwd=root).strip()
        print(f"✅ Governed merge commit created: {merge_sha}")
        print(f"✅ Out-of-tree PR Merge Receipt recorded: {merge_receipt_file}")
    return 0


def _teardown_merged_worktree(branch: str, delete_branch: bool = True, repo_root: Optional[Path] = None) -> None:
    """Cleans up the worktree and branch after a successful merge, plus any other merged secondary worktrees."""
    from .worktree import _inspect_worktree_dirty, remove_worktree_keeping_runs

    root = repo_root or ROOT
    slug = slugify_branch(branch)
    wt_dir = _find_worktree_dir(branch, slug, root=root)
    if wt_dir.exists():
        print(f"Tearing down merged worktree at '{wt_dir}'...")
        wt_reports = wt_dir / "reports"
        if wt_reports.is_dir():
            for eph in (*wt_reports.glob("pr_review_*_receipt.json"), *wt_reports.glob("pr_merge_*_receipt.json")):
                with contextlib.suppress(OSError):
                    eph.unlink()
            with contextlib.suppress(OSError):
                wt_reports.rmdir()
        is_clean_authored = not _inspect_worktree_dirty(wt_dir, ignore_review_artifacts=True).dirty
        # Saved runs are archived before either attempt; a worktree in use or with an unmovable run stays.
        removal = remove_worktree_keeping_runs(wt_dir, force=False, root=root, trigger="merge_teardown")
        if removal.status == "git_refused" and is_clean_authored:
            removal = remove_worktree_keeping_runs(wt_dir, force=True, root=root, trigger="merge_teardown")
        if not removal.removed:
            print(f"ℹ️ Merged worktree left in place at '{wt_dir}' ({removal.status}): {removal.detail}")

    if delete_branch:
        print(f"Deleting merged branch '{branch}'...")
        try:
            run_git(["branch", "-d", branch], cwd=root, check=False)
        except (OSError, RuntimeError):
            try:
                run_git(["branch", "-D", branch], cwd=root, check=False)
            except (OSError, RuntimeError):
                pass

        with contextlib.suppress(Exception):
            from tools.prune_merged_chat_worktrees import prune_merged_worktrees

            pruned = prune_merged_worktrees(
                repo_root=root,
                target_ref="main",
                delete_merged=True,
                active_cwd=root,
            )
            for moved in pruned.get("archived_runs", []):
                print(f"📦 Archived saved run '{moved['relative_path']}' -> {moved['destination']}")
            for skip in pruned.get("skipped", []):
                if str(skip.get("reason", "")).startswith(("in_use_by_process", "process_check_failed", "run_archive_failed")):
                    print(f"ℹ️ Merged secondary worktree left in place: {skip['path']} ({skip['reason']})")
            for r_wt in pruned.get("removed_worktrees", []):
                print(f"Pruned merged secondary worktree: {r_wt}")
            for d_br in pruned.get("deleted_branches", []):
                print(f"Deleted merged local branch: {d_br}")
        with contextlib.suppress(Exception):
            from tools.storage_worktree_hygiene import run_post_merge_quick_hygiene

            run_post_merge_quick_hygiene(repo_root=root)


# ---------------------------------------------------------------------------------------------------------------
# Merge-end step. Runs after a governed merge is final and the trunk lock is released. It backs up this
# repository's ledgers once a day, checks the hooks wiring, and prints at most three lines the owner must act on.
# Nothing in it can fail, undo or hold the merge: every error becomes a line, and the whole step stops waiting
# at MERGE_END_CEILING_S.
MERGE_END_CEILING_S = 60.0
# Seconds of the ceiling kept back so the worker stops itself before the caller stops waiting for it.
MERGE_END_RESERVE_S = 5.0
MERGE_END_MAX_OWNER_LINES = 3
MERGE_END_OWNER_LINE_MAX_CHARS = 240
MERGE_END_KEEP_DAYS = 14
MERGE_END_STALE_BACKUP_DAYS = 2
MERGE_END_GIT_TIMEOUT_S = 10.0
MERGE_END_LABEL_FILE_MAX_BYTES = 20 * 1024 * 1024
MERGE_END_BACKUP_PAGES_PER_STEP = 2048
ASSURANCE_STATE_DIR_ENV = "AGENTS_ASSURANCE_STATE_DIR"
ASSURANCE_STATE_DIR_DEFAULT = Path(".local") / "state" / "agents-assurance"
ASSURANCE_BACKUPS_DIRNAME = "backups"
ASSURANCE_OWNER_LINES_FILE = "owner_lines.txt"
ASSURANCE_MANIFEST_FILE = "manifest.json"
OWNER_LINE_PREFIX = "OWNER ACTION:"
PINNED_HOOKS_DIRNAME = ".githooks"
# Folders whose uncommitted human label files are copied beside the ledgers (name must contain "label").
HUMAN_LABEL_ROOTS: Tuple[str, ...] = ("data/qrels", "evals", "outreach_engine/data/evals")
# Career fact freeze: its marker in the shared git folder holds one line, the owner's state folder outside every
# checkout; the hooks the owner installed live in that folder's "hooks" (tools/career_fact_freeze_admin.py).
FACT_FREEZE_MARKER_NAME = "fact_freeze_enforced"
FACT_FREEZE_HOOKS_DIRNAME = "hooks"
FACT_FREEZE_NOTE_PREFIX = "Career fact freeze:"
# Receipts of the owner-started runs (tools/assurance_run.py): one folder per mode under the primary checkout.
OWNER_RUN_RECEIPTS_REL = Path(".local") / "assurance_run"
OWNER_RUN_MODES: Tuple[Tuple[str, str], ...] = (("state_runs", "graph audit"), ("suite_runs", "full test run"))
# A receipt resets the age only when every check in it ran to its own verdict; a blocked, unchecked or cut-short
# run does not. The status word alone does not say so: a run is FAIL as soon as one check failed, even when the
# others never started or were cut at their time limit, so ``owner_run_receipt_is_complete`` reads the rows.
OWNER_RUN_COMPLETE_STATUSES: Tuple[str, ...] = ("PASS", "FAIL")
OWNER_RUN_COMPLETE_ROW_RESULTS: Tuple[str, ...] = ("PASS", "FAIL")
OWNER_RUN_STALE_DAYS = 14
_BACKUP_DAY_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


class MergeEndDeadline(RuntimeError):
    """The merge-end step ran out of its time; the work in progress is abandoned."""


# A partial copy older than this was left by a merge that died; a younger one may still be being written.
STALE_PARTIAL_AGE_S = 3600


def default_assurance_state_dir() -> Path:
    """The owner's assurance folder: ``AGENTS_ASSURANCE_STATE_DIR`` or ``~/.local/state/agents-assurance``."""
    override = os.environ.get(ASSURANCE_STATE_DIR_ENV, "").strip()
    return Path(override).expanduser() if override else Path.home() / ASSURANCE_STATE_DIR_DEFAULT


def merge_end_ledger_sources(repo_root: Path) -> Dict[str, Path]:
    """The four ledgers of this repository and the global decision store, by backup name."""
    return {
        "hitl_decisions": repo_root / "artifacts" / "governance" / "hitl_decisions.sqlite",
        "learning_ledger": repo_root / "artifacts" / "learning" / "learning_ledger.sqlite",
        "remediation_queue": repo_root / "artifacts" / "learning" / "remediation_queue.sqlite",
        "feedback_learning": repo_root / "artifacts" / "learning" / "feedback_learning.sqlite",
        "global_hitl_decisions": Path.home() / ".gemini" / "config" / "plugins" / "core-governance" / ".local_data" / "global_hitl_decisions.sqlite",
    }


def _primary_checkout(repo_root: Path) -> Path:
    common = resolve_git_common_dir(repo_root)
    return common.parent.resolve() if common.name == ".git" else Path(repo_root).resolve()


def _merge_end_left(deadline: float) -> float:
    left = deadline - time.monotonic()
    if left <= 0:
        raise MergeEndDeadline("the merge-end step ran out of time")
    return left


def _merge_end_git(args: list[str], cwd: Path, deadline: float) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", *args],
        cwd=cwd,
        env=sanitized_git_env(),
        capture_output=True,
        text=True,
        check=False,
        shell=False,
        timeout=max(0.1, min(MERGE_END_GIT_TIMEOUT_S, _merge_end_left(deadline))),
    )


def sqlite_table_row_counts(conn: sqlite3.Connection) -> Dict[str, int]:
    """Row count of every ordinary table, by name."""
    names = [str(row[0]) for row in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%' ORDER BY name")]
    return {name: int(conn.execute(f'SELECT COUNT(*) FROM "{name.replace(chr(34), chr(34) * 2)}"').fetchone()[0]) for name in names}


def backup_sqlite_ledger(source: Path, dest: Path, *, deadline: Optional[float] = None) -> Dict[str, Any]:
    """Copy one SQLite ledger with the online backup API and prove the copy.

    The source is opened read-only and one read transaction covers both its row counts and the copy, so the two
    describe the same moment even while another process writes. The copy is switched to plain journal mode (one
    file, readable from a write-denied folder), then reopened for an integrity check and a row count per table.
    It is written beside ``dest`` as ``*.partial`` (a name of its own per process and thread, so two merges
    finishing together do not remove each other's copy) and renamed only once it has passed; a failed copy is removed.

    Two limits of a read-only open, kept on purpose. A ledger in write-ahead-log mode gets its ``-wal`` and
    ``-shm`` files created beside it if they are not there (SQLite needs them to read; the ledger file itself is
    not changed). They are left in place: another process may have opened the ledger in the same moment, and
    removing its log would lose its writes. And a write-ahead-log ledger in a folder this process cannot write to
    cannot be read at all; that backup fails with SQLite's error and is reported, never skipped.
    Raises ``RuntimeError`` (or ``sqlite3.Error`` / ``OSError``) when the copy cannot be made or does not verify.
    """
    limit = time.monotonic() + MERGE_END_CEILING_S if deadline is None else deadline
    partial = dest.with_name(f"{dest.name}.{os.getpid()}-{threading.get_ident()}.partial")
    dest.parent.mkdir(parents=True, exist_ok=True)
    partial.unlink(missing_ok=True)

    def _progress(_status: int, _remaining: int, _total: int) -> None:
        _merge_end_left(limit)

    try:
        src = sqlite3.connect(f"{source.resolve().as_uri()}?mode=ro", uri=True, timeout=5.0, isolation_level=None)
        try:
            src.execute("BEGIN")
            source_counts = sqlite_table_row_counts(src)
            dst = sqlite3.connect(partial, timeout=5.0)
            try:
                src.backup(dst, pages=MERGE_END_BACKUP_PAGES_PER_STEP, progress=_progress, sleep=0.01)
                dst.commit()
                mode = str(dst.execute("PRAGMA journal_mode=DELETE").fetchone()[0]).lower()
            finally:
                dst.close()
            src.execute("ROLLBACK")
        finally:
            src.close()
        if mode != "delete":
            raise RuntimeError(f"the copy stayed in journal mode '{mode}'")
        check = sqlite3.connect(f"{partial.resolve().as_uri()}?mode=ro", uri=True, timeout=5.0)
        try:
            integrity = [str(row[0]) for row in check.execute("PRAGMA integrity_check")]
            copy_counts = sqlite_table_row_counts(check)
        finally:
            check.close()
        if integrity != ["ok"]:
            raise RuntimeError(f"integrity check of the copy failed: {'; '.join(integrity)[:200]}")
        if copy_counts != source_counts:
            differing = sorted(name for name in set(copy_counts) | set(source_counts) if copy_counts.get(name) != source_counts.get(name))
            raise RuntimeError(f"row counts of the copy differ from the source in table(s): {', '.join(differing)[:200]}")
        os.replace(partial, dest)
    except BaseException:  # guardian: allow-broad-exception -- remove the unverified partial copy on any exit, then re-raise unchanged
        with contextlib.suppress(OSError):
            partial.unlink(missing_ok=True)
        for leftover in (partial.with_name(partial.name + "-journal"), partial.with_name(partial.name + "-wal"), partial.with_name(partial.name + "-shm")):
            with contextlib.suppress(OSError):
                leftover.unlink(missing_ok=True)
        raise
    return {
        "source": str(source),
        "copy": dest.name,
        "bytes": dest.stat().st_size,
        "integrity_check": "ok",
        "journal_mode": "delete",
        "row_counts": copy_counts,
        "rows_total": sum(copy_counts.values()),
    }


def _uncommitted_human_label_files(repo_root: Path, deadline: float) -> list[str]:
    """Human label files that are modified or untracked in the checkout (repo-relative)."""
    roots = [rel for rel in HUMAN_LABEL_ROOTS if (repo_root / rel).is_dir()]
    if not roots:
        return []
    # NUL-separated output: git prints every name as it is, so a name with accents or spaces is not escaped.
    proc = _merge_end_git(["status", "--porcelain", "-z", "--untracked-files=all", "--", *roots], repo_root, deadline)
    if proc.returncode != 0:
        raise RuntimeError(f"git status for the label folders failed: {proc.stderr.strip()[:200]}")
    found: list[str] = []
    entries = iter(proc.stdout.split("\0"))
    for entry in entries:
        if len(entry) < 4:
            continue
        code, rel = entry[:2], entry[3:]
        if code[0] in "RC":
            next(entries, None)  # a rename or copy is followed by the name it came from
        if code.strip() == "D":
            continue
        if "label" in Path(rel).name.lower() and (repo_root / rel).is_file():
            found.append(rel)
    return sorted(set(found))


def _backup_day_dirs(backups_root: Path) -> list[Path]:
    if not backups_root.is_dir():
        return []
    return sorted(path for path in backups_root.iterdir() if path.is_dir() and _BACKUP_DAY_RE.match(path.name))


def _read_backup_manifest(day_dir: Path) -> Dict[str, Any]:
    try:
        doc = json.loads((day_dir / ASSURANCE_MANIFEST_FILE).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return doc if isinstance(doc, dict) else {}


def latest_verified_backup_day(backups_root: Path) -> Optional[dt.date]:
    """The newest day whose backup finished and verified, or None."""
    for day_dir in reversed(_backup_day_dirs(backups_root)):
        if _read_backup_manifest(day_dir).get("status") == "ok":
            with contextlib.suppress(ValueError):
                return dt.date.fromisoformat(day_dir.name)
    return None


def prune_old_backups(backups_root: Path, today: dt.date, keep_days: int = MERGE_END_KEEP_DAYS) -> list[str]:
    """Delete day folders older than ``keep_days``; the newest verified backup is kept whatever its age."""
    newest_ok = latest_verified_backup_day(backups_root)
    removed: list[str] = []
    for day_dir in _backup_day_dirs(backups_root):
        try:
            day = dt.date.fromisoformat(day_dir.name)
        except ValueError:
            continue
        if (today - day).days < keep_days or day == newest_ok:
            continue
        shutil.rmtree(day_dir, ignore_errors=True)
        if not day_dir.exists():
            removed.append(day_dir.name)
    return removed


def _shrunk_ledger_problems(backups_root: Path, this_repo: str, day: dt.date, ledgers: Dict[str, Any]) -> list[str]:
    """Ledgers that are gone, or hold under half the rows, compared with this repository's newest good backup.

    The day then counts as failed: the owner gets a line at every merge and no older backup is deleted. When the
    loss was intended, renaming the older day folder named in the line ends it (a folder whose name is not a
    date is neither compared nor deleted).
    """
    for day_dir in reversed(_backup_day_dirs(backups_root)):
        doc = _read_backup_manifest(day_dir)
        if day_dir.name >= day.isoformat() or doc.get("status") != "ok" or str(doc.get("repo_root") or "") != this_repo:
            continue
        found: list[str] = []
        for name, before in (doc.get("ledgers") or {}).items():
            had = int(before.get("rows_total") or 0)
            now = ledgers.get(name)
            if before.get("status") != "ok" or had == 0 or now is None or now.get("status") == "failed":
                continue
            if now.get("status") == "absent":
                found.append(f"{name} is gone; the {day_dir.name} backup holds {had} rows")
            elif int(now.get("rows_total") or 0) * 2 < had:
                found.append(f"{name} fell from {had} rows to {now.get('rows_total')} since the {day_dir.name} backup")
        return found
    return []


def run_daily_ledger_backup(
    repo_root: Path,
    state_dir: Path,
    *,
    ledger_sources: Optional[Dict[str, Path]] = None,
    today: Optional[dt.date] = None,
    deadline: Optional[float] = None,
) -> Dict[str, Any]:
    """Back up the ledgers and uncommitted human label files once per day; returns the day's manifest.

    ``status`` is ``ok`` (every present ledger copied and verified), ``failed`` (``problems`` says why) or
    ``already_done`` (today's verified backup of THIS repository exists; nothing was written). A day folder whose
    manifest names another repository does not count as done: the backup is made again for this one. It is
    ``failed`` when no ledger at all was found, and when the ledger list names ledgers inside this repository
    and none of those is there (a copy of the global store alone is not a backup of this repository).
    """
    day = today or dt.date.today()
    limit = time.monotonic() + MERGE_END_CEILING_S if deadline is None else deadline
    backups_root = state_dir / ASSURANCE_BACKUPS_DIRNAME
    day_dir = backups_root / day.isoformat()
    this_repo = str(Path(repo_root).resolve())
    done = _read_backup_manifest(day_dir)
    if done.get("status") == "ok" and str(done.get("repo_root") or "") == this_repo:
        return {"status": "already_done", "day": day.isoformat(), "problems": []}
    sources = merge_end_ledger_sources(repo_root) if ledger_sources is None else dict(ledger_sources)
    day_dir.mkdir(parents=True, exist_ok=True)
    for stale in day_dir.glob("*.partial*"):
        with contextlib.suppress(OSError):
            if time.time() - stale.stat().st_mtime > STALE_PARTIAL_AGE_S:
                stale.unlink()
    ledgers: Dict[str, Any] = {}
    problems: list[str] = []
    for name, source in sources.items():
        _merge_end_left(limit)
        if not Path(source).is_file():
            ledgers[name] = {"source": str(source), "status": "absent"}
            continue
        try:
            ledgers[name] = {"status": "ok", **backup_sqlite_ledger(Path(source), day_dir / f"{name}.sqlite", deadline=limit)}
        except MergeEndDeadline:
            raise
        except (sqlite3.Error, OSError, RuntimeError) as exc:
            ledgers[name] = {"source": str(source), "status": "failed", "error": f"{type(exc).__name__}: {exc}"[:300]}
            problems.append(f"{name}: {type(exc).__name__}: {exc}"[:200])
    if not any(entry.get("status") == "ok" for entry in ledgers.values()):
        problems.append("no ledger was found to back up")
    else:
        own = [name for name, source in sources.items() if Path(this_repo) in Path(source).resolve().parents]
        if own and all(ledgers[name].get("status") == "absent" for name in own):
            problems.append(f"none of this repository's own ledgers was found ({', '.join(own)})")
    problems.extend(_shrunk_ledger_problems(backups_root, this_repo, day, ledgers))
    label_copies: list[str] = []
    try:
        for rel in _uncommitted_human_label_files(repo_root, limit):
            _merge_end_left(limit)
            src_file = repo_root / rel
            if src_file.stat().st_size > MERGE_END_LABEL_FILE_MAX_BYTES:
                problems.append(f"label file {rel} is larger than {MERGE_END_LABEL_FILE_MAX_BYTES} bytes and was not copied")
                continue
            target = day_dir / "label_files" / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src_file, target)
            if target.read_bytes() != src_file.read_bytes():
                problems.append(f"label file {rel}: the copy differs from the source")
                continue
            label_copies.append(rel)
    except MergeEndDeadline:
        raise
    except (OSError, RuntimeError, subprocess.SubprocessError) as exc:
        problems.append(f"label files: {type(exc).__name__}: {exc}"[:200])
    manifest = {
        "schema": "agents_assurance_backup.v1",
        "status": "failed" if problems else "ok",
        "day": day.isoformat(),
        "created_at_utc": dt.datetime.now(dt.timezone.utc).isoformat(),
        "repo_root": this_repo,
        "ledgers": ledgers,
        "uncommitted_label_files": label_copies,
        "problems": problems,
    }
    (day_dir / ASSURANCE_MANIFEST_FILE).write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    if not problems:
        manifest["pruned_days"] = prune_old_backups(backups_root, day)
    return manifest


def restore_ledger_from_backup(backup_file: Path, target: Path) -> Dict[str, int]:
    """Copy a backed-up ledger to ``target`` (which must not exist) and return its row counts."""
    if target.exists():
        raise FileExistsError(f"refusing to overwrite {target}")
    target.parent.mkdir(parents=True, exist_ok=True)
    src = sqlite3.connect(f"{backup_file.resolve().as_uri()}?mode=ro", uri=True, timeout=5.0)
    try:
        dst = sqlite3.connect(target, timeout=5.0)
        try:
            src.backup(dst)
            dst.commit()
            return sqlite_table_row_counts(dst)
        finally:
            dst.close()
    finally:
        src.close()


def _resolved_hooks_path(value: str, base: Path) -> Path:
    path = Path(value).expanduser()
    return (path if path.is_absolute() else base / path).resolve()


def _installed_freeze_hooks_dir(common: Path) -> Optional[Path]:
    """The hooks folder the owner's freeze install put outside the repository, or None when none is installed."""
    try:
        first = (common / FACT_FREEZE_MARKER_NAME).read_text(encoding="utf-8").splitlines()[:1]
    except OSError:
        return None
    if not first or not first[0].startswith("/"):
        return None
    return (Path(first[0]) / FACT_FREEZE_HOOKS_DIRNAME).resolve()


def _worktree_checkout_root(admin_dir: Path) -> Optional[Path]:
    """The checkout folder of the worktree whose admin folder is ``<common>/worktrees/<name>``; None if unreadable."""
    try:
        return Path((admin_dir / "gitdir").read_text(encoding="utf-8").strip()).parent
    except OSError:
        return None


def check_hooks_wiring(repo_root: Path, deadline: Optional[float] = None) -> list[str]:
    """Problems with the hooks wiring of the primary checkout and every worktree (empty when sound).

    The primary's effective hooks folder must be its own ``.githooks`` or, once the owner installed the career
    fact freeze, the installed hooks folder outside the repository; and the tracked hook files in the primary
    must be the ones ``main`` holds.

    Every worktree is then checked, with or without a setting of its own. A worktree's ``config.worktree`` is
    read after the shared config and wins, so one that names any other hooks folder is reported. A worktree with
    no setting of its own uses the shared one; when that is a relative path such as ``.githooks`` git resolves it
    inside the worktree, so the worktree runs its own branch's copy of the hooks. That copy is compared with
    ``main``: a worktree whose branch removed or changed a hook file is reported, because an update of ``main``
    made from there runs that version, or no hook at all.
    """
    limit = time.monotonic() + MERGE_END_CEILING_S if deadline is None else deadline
    primary = _primary_checkout(repo_root)
    common = resolve_git_common_dir(repo_root)
    tracked_hooks = (primary / PINNED_HOOKS_DIRNAME).resolve()
    installed = _installed_freeze_hooks_dir(common)
    sound = {tracked_hooks} | ({installed} if installed is not None else set())
    expected = " or ".join(str(path) for path in sorted(sound))
    problems: list[str] = []
    proc = _merge_end_git(["config", "--get", "core.hooksPath"], primary, limit)
    effective = proc.stdout.strip()
    if proc.returncode != 0 or not effective:
        problems.append(f"the primary checkout has no hooks folder set (expected {expected})")
    elif _resolved_hooks_path(effective, primary) not in sound:
        problems.append(f"the primary checkout runs hooks from {effective}, not {expected}")
    if not tracked_hooks.is_dir():
        problems.append(f"the hooks folder {tracked_hooks} is missing")
    else:
        diff = _merge_end_git(["status", "--porcelain", "--", PINNED_HOOKS_DIRNAME], primary, limit)
        changed = [line[3:].strip() for line in diff.stdout.splitlines() if len(line) > 3]
        if diff.returncode != 0:
            problems.append(f"could not compare the hook files with main: {diff.stderr.strip()[:120]}")
        elif changed:
            problems.append(f"{len(changed)} hook file(s) in the primary checkout differ from main without a commit: {changed[0]}")
    worktrees_dir = common / "worktrees"
    # The shared setting as written (not as one checkout resolves it): only a relative one differs per worktree.
    shared = _merge_end_git(["config", "--file", str(common / "config"), "--includes", "--get", "core.hooksPath"], primary, limit).stdout.strip()
    for admin_dir in sorted(path for path in worktrees_dir.iterdir() if path.is_dir()) if worktrees_dir.is_dir() else []:
        name = admin_dir.name
        value = ""
        config_file = admin_dir / "config.worktree"
        if config_file.is_file():
            got = _merge_end_git(["config", "--file", str(config_file), "--get", "core.hooksPath"], primary, limit)
            value = got.stdout.strip() if got.returncode == 0 else ""
        worktree_root = _worktree_checkout_root(admin_dir)
        if value:
            if _resolved_hooks_path(value, worktree_root or primary) not in sound:
                problems.append(f"worktree '{name}' runs hooks from {value}, not {expected}")
            continue
        if not shared or Path(shared).expanduser().is_absolute() or worktree_root is None or not worktree_root.is_dir():
            continue  # an absolute shared folder is the same for every worktree; a missing checkout runs nothing
        if _resolved_hooks_path(shared, worktree_root) in sound:
            continue
        diff = _merge_end_git(["diff", "--name-only", "main", "--", shared], worktree_root, limit)
        differing = [line.strip() for line in diff.stdout.splitlines() if line.strip()]
        if diff.returncode != 0:
            problems.append(f"worktree '{name}': its copy of the hooks could not be compared with main: {diff.stderr.strip()[:120]}")
        elif differing:
            problems.append(
                f"worktree '{name}' runs its own copy of the hooks ({shared}), and {len(differing)} hook file(s) there differ from "
                f"main or are gone: {differing[0]}"
            )
    return problems


def check_fact_freeze(repo_root: Path, deadline: Optional[float] = None) -> list[str]:
    """Problems with the career fact freeze as ``main`` now stands (empty when sound, lifted or never installed).

    With the freeze marker present this runs the same check the merge ran before it started
    (``inspection.career_fact_freeze_precheck``), now against the new ``main``. That check calls the owner's
    installed copy outside the repository directly, so it does not depend on the hooks wiring: a ``main`` that
    matches no accepted state because some update skipped the hook, a frozen file edited in the primary checkout
    without a commit, a changed or missing installed check and a worktree that bypasses the hooks all come back
    as problems here. Nothing is refused or undone; the merge is already final.
    """
    if deadline is not None:
        _merge_end_left(deadline)
    common = resolve_git_common_dir(repo_root)
    if not (common / FACT_FREEZE_MARKER_NAME).is_file():
        return []
    try:
        from .inspection import career_fact_freeze_precheck
    except ImportError:
        return ["the fact freeze is switched on but this checkout has no freeze precheck to run"]
    allowed, notes = career_fact_freeze_precheck("main", repo_root)
    problems: list[str] = []
    for note in notes:
        text = " ".join(str(note).split())
        if text.startswith(FACT_FREEZE_NOTE_PREFIX):
            text = text[len(FACT_FREEZE_NOTE_PREFIX) :].strip()
        if text.startswith("warning:"):
            text = text[len("warning:") :].strip()
        if allowed and text.startswith("lifted by the owner"):
            continue
        if text:
            problems.append(text)
    if not allowed and not problems:
        problems.append("the freeze check refused main and gave no reason")
    return problems


def owner_run_receipt_is_complete(doc: Any) -> bool:
    """True when a run receipt shows every one of its checks ran to a PASS or FAIL of its own.

    The receipt must carry its tally and its check rows. A row that did not run, was not checked, was cut at its
    time limit (TIMEOUT) or was stopped by the child rule (BLOCKED) makes the run incomplete, whatever the
    overall status word says.
    """
    if not isinstance(doc, dict) or doc.get("status") not in OWNER_RUN_COMPLETE_STATUSES:
        return False
    tally, rows = doc.get("tally"), doc.get("checks")
    if not isinstance(tally, dict) or not isinstance(rows, list) or not rows:
        return False
    if tally.get("not_run") != 0 or tally.get("not_checked") != 0:
        return False
    return all(
        isinstance(row, dict) and row.get("ran") == "RUN" and row.get("result") in OWNER_RUN_COMPLETE_ROW_RESULTS
        for row in rows
    )


def last_complete_owner_run_day(receipts_dir: Path) -> Optional[dt.date]:
    """The day of the newest receipt in ``receipts_dir`` whose every check ran, or None."""
    newest: Optional[dt.date] = None
    if not receipts_dir.is_dir():
        return None
    for path in receipts_dir.glob("*.json"):
        try:
            doc = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if not owner_run_receipt_is_complete(doc):
            continue
        try:
            day = dt.datetime.fromisoformat(str(doc.get("finished_at_utc") or "").replace("Z", "+00:00")).date()
        except ValueError:
            continue
        if newest is None or day > newest:
            newest = day
    return newest


def check_owner_run_age(run_receipts_dir: Path, today: dt.date) -> list[str]:
    """One entry per owner-started run that has not completed in the last ``OWNER_RUN_STALE_DAYS`` days."""
    overdue: list[str] = []
    for folder, label in OWNER_RUN_MODES:
        last = last_complete_owner_run_day(run_receipts_dir / folder)
        if last is None:
            overdue.append(f"{label} never completed")
        elif (today - last).days > OWNER_RUN_STALE_DAYS:
            overdue.append(f"{label} last completed {(today - last).days} days ago")
    return overdue


def _owner_line(text: str) -> str:
    flat = " ".join(str(text).split())
    line = f"{OWNER_LINE_PREFIX} {flat}"
    return line if len(line) <= MERGE_END_OWNER_LINE_MAX_CHARS else line[: MERGE_END_OWNER_LINE_MAX_CHARS - 1].rstrip() + "…"


def _joined(problems: list[str]) -> str:
    return problems[0] if len(problems) == 1 else f"{problems[0]} (and {len(problems) - 1} more)"


def merge_end_owner_lines(
    repo_root: Path,
    state_dir: Path,
    *,
    ledger_sources: Optional[Dict[str, Path]] = None,
    run_receipts_dir: Optional[Path] = None,
    today: Optional[dt.date] = None,
    deadline: Optional[float] = None,
) -> list[str]:
    """Do the merge-end work and return the lines the owner must act on (at most three, usually none)."""
    limit = time.monotonic() + MERGE_END_CEILING_S if deadline is None else deadline
    day = today or dt.date.today()
    lines: list[str] = []

    # 1. Freeze and hooks wiring: cheap, and the most urgent thing the owner can be told.
    wiring: list[str] = []
    for label, check in (
        ("hooks wiring", lambda: check_hooks_wiring(repo_root, limit)),
        ("fact freeze", lambda: check_fact_freeze(repo_root, limit)),
    ):
        try:
            wiring.extend(check())
        except MergeEndDeadline:
            raise
        except (OSError, RuntimeError, ValueError, subprocess.SubprocessError) as exc:
            wiring.append(f"the {label} check could not run: {type(exc).__name__}: {exc}")
    if wiring:
        lines.append(_owner_line(f"freeze or hooks wiring is wrong: {_joined(wiring)}"))

    # 2. The daily backup.
    backup_problem = ""
    try:
        manifest = run_daily_ledger_backup(repo_root, state_dir, ledger_sources=ledger_sources, today=day, deadline=limit)
        if manifest.get("status") == "failed":
            backup_problem = f"today's ledger backup failed: {_joined(list(manifest.get('problems') or ['no reason recorded']))}"
    except MergeEndDeadline:
        backup_problem = "today's ledger backup ran out of time and was abandoned"
    except (sqlite3.Error, OSError, RuntimeError, ValueError, subprocess.SubprocessError) as exc:
        backup_problem = f"today's ledger backup failed: {type(exc).__name__}: {exc}"
    newest = latest_verified_backup_day(state_dir / ASSURANCE_BACKUPS_DIRNAME)
    if newest is None:
        backup_problem = backup_problem or "there is no verified ledger backup"
    elif (day - newest).days > MERGE_END_STALE_BACKUP_DAYS:
        backup_problem = (backup_problem + "; " if backup_problem else "") + f"the newest verified ledger backup is {(day - newest).days} days old"
    if backup_problem:
        lines.append(_owner_line(f"{backup_problem} (folder {state_dir / ASSURANCE_BACKUPS_DIRNAME})"))

    # 3. The owner-started runs: nothing at a merge runs them, so their age is all a merge can report.
    try:
        receipts = run_receipts_dir if run_receipts_dir is not None else _primary_checkout(repo_root) / OWNER_RUN_RECEIPTS_REL
        overdue = check_owner_run_age(Path(receipts), day)
    except (OSError, RuntimeError, ValueError, subprocess.SubprocessError) as exc:
        overdue = [f"the receipts of the owner-started runs could not be read: {type(exc).__name__}: {exc}"]
    if overdue:
        lines.append(_owner_line(f"owner-started checks are overdue ({'; '.join(overdue)}); start tools/assurance_run.py from Terminal"))
    return lines[:MERGE_END_MAX_OWNER_LINES]


def _write_owner_lines_file(state_dir: Path, lines: list[str]) -> None:
    """Replace the one status file with the current lines (empty when there are none); it is never appended to."""
    state_dir.mkdir(parents=True, exist_ok=True)
    stamp = dt.datetime.now(dt.timezone.utc).isoformat()
    body = "".join(f"{line}\n" for line in lines) or "No owner action is waiting.\n"
    tmp = state_dir / (ASSURANCE_OWNER_LINES_FILE + ".tmp")
    tmp.write_text(f"# written by the merge-end step at {stamp}\n{body}", encoding="utf-8")
    os.replace(tmp, state_dir / ASSURANCE_OWNER_LINES_FILE)


def run_merge_end_step(
    repo_root: Path,
    *,
    state_dir: Optional[Path] = None,
    ledger_sources: Optional[Dict[str, Path]] = None,
    run_receipts_dir: Optional[Path] = None,
    today: Optional[dt.date] = None,
    ceiling_s: float = MERGE_END_CEILING_S,
) -> list[str]:
    """Run the merge-end step after a finished merge; print and return at most three owner lines.

    It never raises and never waits longer than ``ceiling_s``: the work runs on a daemon thread, and when that
    thread is still busy at the ceiling this function stops waiting, says so in one line and returns. The merge
    that called it is already final and is never touched.

    With no ``state_dir`` the folder named by ``AGENTS_ASSURANCE_STATE_DIR`` is used, or else the owner's folder
    under the home directory; either way only for this repository's own primary checkout. A merge run against any
    other repository (a scratch repository in a test) does nothing here, whether or not the variable is set: the
    folder holds one backup per day and one status file, and another repository's merge would otherwise mark the
    day done without one of this repository's ledgers and replace the owner's lines with its own.
    """
    lines: list[str] = []
    try:
        ceiling = max(0.0, min(float(ceiling_s), MERGE_END_CEILING_S))
        box: Dict[str, Any] = {}
        deadline = time.monotonic() + max(0.0, ceiling - min(MERGE_END_RESERVE_S, ceiling / 2))

        def _work() -> None:
            try:
                target_dir = Path(state_dir) if state_dir is not None else None
                if target_dir is None:
                    if _primary_checkout(Path(repo_root)) != _primary_checkout(CHECKOUT_ROOT):
                        box["lines"] = []
                        return
                    target_dir = default_assurance_state_dir()
                box["state_dir"] = target_dir
                box["lines"] = merge_end_owner_lines(
                    Path(repo_root), target_dir, ledger_sources=ledger_sources, run_receipts_dir=run_receipts_dir,
                    today=today, deadline=deadline,
                )
            except MergeEndDeadline:
                box["lines"] = [_owner_line(f"the merge-end step ran out of its {ceiling:.0f}s and did not finish; the backup and wiring state is unknown")]
            except BaseException as exc:  # guardian: allow-broad-exception -- the merge is final; any failure here becomes an owner line, never an error
                box["lines"] = [_owner_line(f"the merge-end step failed: {type(exc).__name__}: {exc}")]

        worker = threading.Thread(target=_work, name="merge-end-step", daemon=True)
        worker.start()
        worker.join(ceiling)
        if worker.is_alive() or "lines" not in box:
            lines = [_owner_line(f"the merge-end step did not finish inside {ceiling:.0f}s and was left behind; the backup and wiring state is unknown")]
        else:
            lines = list(box["lines"])[:MERGE_END_MAX_OWNER_LINES]
        if box.get("state_dir") is not None:
            with contextlib.suppress(OSError):
                _write_owner_lines_file(Path(box["state_dir"]), lines)
    except Exception as exc:  # guardian: allow-broad-exception -- nothing in the merge-end step may fail a finished merge
        lines = [_owner_line(f"the merge-end step failed: {type(exc).__name__}: {exc}")]
    lines = lines[:MERGE_END_MAX_OWNER_LINES]
    for line in lines:
        with contextlib.suppress(Exception):  # guardian: allow-broad-exception -- a closed or broken stdout must not fail a finished merge
            print(line)
    return lines


def cmd_merge(args: argparse.Namespace) -> int:
    """Governed PR Merge into local main using trunk reservation lock and automatic catch-up."""
    branch = args.branch
    title = args.title
    repo_root = getattr(args, "repo_root", None) or ROOT
    print("=" * 80)
    print(f"  GOVERNED PR MERGE TO MAIN: {branch}")
    print(f"  Merge Title: {title}")
    print("=" * 80)

    if not title or len(title.strip()) < 5:
        print("❌ Error: Merge title must be at least 5 characters.")
        return 1

    if _check_merge_prerequisites(branch, repo_root) != 0:
        return 1

    if not _check_merge_cleanliness(branch, repo_root):
        return 1

    # Career fact freeze, before the long gate: a merge the hook would refuse stops here. Inert until installed.
    freeze_ok, freeze_lines = career_fact_freeze_merge_precheck(branch, repo_root)
    for line in freeze_lines:
        print(f"{'⚠️' if freeze_ok else '❌ [MERGE_BLOCKED]'} {line}")
    if not freeze_ok:
        return 1

    approval_ok, approval_msg = verify_checker_lock_human_approval(repo_root, branch)
    if not approval_ok:
        print(f"❌ [MERGE_BLOCKED] {approval_msg}")
        return 1

    slug = slugify_branch(branch)
    branch_head_sha = run_git(["rev-parse", branch], cwd=repo_root).strip()

    review_args = argparse.Namespace(
        branch=branch,
        repo_root=repo_root,
        skip_readiness_run=getattr(args, "skip_readiness_run", False),
        fail_fast=getattr(args, "fail_fast", False),
        recheck_failed_only=getattr(args, "recheck_failed_only", False),
        full=getattr(args, "full", False),
    )

    # Pre-qualification outside trunk lock: ensure review receipt exists and passes
    if not _validate_merge_receipt(branch, slug, branch_head_sha, repo_root=repo_root):
        print(f"ℹ️ Fresh review receipt not found for '{branch}'. Running pre-merge validation...")
        rev_rc = cmd_review(review_args)
        if rev_rc != 0:
            print("❌ Pre-merge validation failed. Merge aborted.")
            return rev_rc
        branch_head_sha = run_git(["rev-parse", branch], cwd=repo_root).strip()
        if not _validate_merge_receipt(branch, slug, branch_head_sha, repo_root=repo_root):
            return 1

    q_lock = GovernedMergeQueueLock(branch=branch, repo_root=repo_root)
    max_lock_cycles = 3
    pre_merge_main_sha = ""
    try:
        for cycle in range(max_lock_cycles):
            print(f"\n[Lock Cycle {cycle + 1}/{max_lock_cycles}] Acquiring trunk reservation lock...")
            q_lock.acquire()
            catchup_ok, is_disjoint = _catch_up_queued_branch_under_lock(branch, slug, repo_root)
            if not catchup_ok:
                return 1
            branch_head_sha = run_git(["rev-parse", branch], cwd=repo_root).strip()
            if not _validate_merge_receipt(branch, slug, branch_head_sha, repo_root=repo_root):
                if not is_disjoint:
                    print("ℹ️ Overlapping mainline changes detected. Releasing queue lock before re-validation...")
                    q_lock.release()
                    reval_args = argparse.Namespace(**{**vars(review_args), "skip_readiness_run": False})
                    rev_rc = cmd_review(reval_args)
                    if rev_rc != 0:
                        print("❌ Validation failed after catch-up. Merge aborted.")
                        return rev_rc
                    continue
                return 1
            current_branch = run_git(["rev-parse", "--abbrev-ref", "HEAD"], cwd=repo_root, check=True).strip()
            if current_branch != "main":
                print("Checking out 'main'...")
                run_git(["checkout", "main"], cwd=repo_root, check=True)
            pre_merge_main_sha = run_git(["rev-parse", "main"], cwd=repo_root, check=True).strip()
            merge_rc = _execute_merge_under_lock(branch, title, slug, repo_root=repo_root)
            if merge_rc != 0:
                return merge_rc
            break
        else:
            print(f"❌ Exhausted {max_lock_cycles} lock cycles attempting to catch up and land '{branch}'.")
            return 1

        # Post-merge verification held under trunk lock so rollback is atomic
        py = resolve_python()
        post_verify_script = repo_root / "tools" / "verify_post_merge.py"
        if not post_verify_script.exists():
            from .common import CHECKOUT_ROOT

            post_verify_script = CHECKOUT_ROOT / "tools" / "verify_post_merge.py"

        if post_verify_script.exists():
            print("\nCertifying the committed merge tree on 'main'...")
            post_verify = subprocess.run(
                [py, "-B", str(post_verify_script), "--repo-root", str(repo_root)],
                cwd=repo_root,
                capture_output=True,
                text=True,
                timeout=120.0,
            )
            if post_verify.returncode != 0:
                print(f"❌ Post-merge certification failed:\n{post_verify.stdout}{post_verify.stderr}")
                rolled_back = atomic_rollback_main_to_sha(repo_root, pre_merge_main_sha)
                print(f"⏪ Atomic auto-rollback of 'main' to {pre_merge_main_sha[:10]}: {'SUCCESS' if rolled_back else 'FAILED'}")
                return 1
            print(f"✅ {post_verify.stdout.strip()}")

        try:
            _refresh_skills_graph_sqlite_if_changed(repo_root, pre_merge_main_sha)
        except (RuntimeError, subprocess.TimeoutExpired) as exc:
            print(f"❌ Post-merge skills graph refresh failed:\n{exc}")
            rolled_back = atomic_rollback_main_to_sha(repo_root, pre_merge_main_sha)
            print(f"⏪ Atomic auto-rollback of 'main' to {pre_merge_main_sha[:10]}: {'SUCCESS' if rolled_back else 'FAILED'}")
            return 1
    finally:
        if q_lock.is_acquired():
            q_lock.release()

    # Merge-end step: the merge is final and the trunk lock is released. It cannot fail, undo or hold the merge.
    run_merge_end_step(repo_root)

    # Teardown merged worktree and branch
    delete_br = getattr(args, "delete_branch", True)
    _teardown_merged_worktree(branch, delete_branch=delete_br, repo_root=repo_root)

    print("\n" + "=" * 80)
    print(f"✅ Governed merge of '{branch}' into 'main' completed successfully!")
    print("=" * 80)
    return 0
