"""
Branch inspection, listing, and doctor health audit for PR governance.
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional

from .common import (
    CHECKOUT_ROOT,
    REQUIRED_HOOKS,
    ROOT,
    check_merge_conflict,
    compute_first_parent_sync,
    resolve_python,
    run_git,
    slugify_branch,
)
from .worktree import list_active_worktrees


def is_remote_tracking_branch(branch: str) -> bool:
    """Determines whether a branch ref represents a remote tracking branch."""
    return (
        branch.startswith("origin/")
        or branch.startswith("remotes/")
        or branch.startswith("upstream/")
    )


def get_feature_branches(
    include_remote: bool = False,
    fetch_first: bool = False,
    repo_root: Optional[Path] = None,
) -> List[str]:
    """Returns local (and optionally remote) feature branches, excluding main."""
    root = repo_root or ROOT
    if fetch_first:
        try:
            run_git(["fetch", "--prune", "origin"], check=False, cwd=root, timeout=30.0)
        except Exception as e:
            print(f"⚠️ Warning: git fetch failed: {e}", file=sys.stderr)

    try:
        out = run_git(["branch", "--format=%(refname:short)"], check=True, cwd=root)
    except Exception:
        out = ""

    branches = []
    for line in out.splitlines():
        b = line.strip()
        if b and b not in ("main", "master") and not b.startswith("backup-"):
            branches.append(b)

    if include_remote:
        try:
            remote_out = run_git(
                ["for-each-ref", "--format=%(refname:short)", "refs/remotes/origin/"],
                check=False,
                cwd=root,
                timeout=15.0,
            )
        except Exception:
            remote_out = ""

        local_set = set(branches)
        for line in remote_out.splitlines():
            r = line.strip()
            if not r or r in ("origin", "origin/HEAD", "origin/main", "origin/master"):
                continue
            local_counterpart = r[len("origin/"):] if r.startswith("origin/") else r
            if local_counterpart not in local_set and r not in branches:
                branches.append(r)

    return sorted(branches)


def _check_readiness_receipt_pass(
    branch: str, head_sha: str, slug: str, repo_root: Path = ROOT
) -> bool:
    """Checks whether a valid PASS PR review receipt exists for the branch."""
    candidates = [
        repo_root / "reports" / f"pr_review_{slug}_receipt.json",
        repo_root / ".worktrees" / slug / "reports" / f"pr_review_{slug}_receipt.json",
    ]
    for c in candidates:
        if c.is_file():
            try:
                data = json.loads(c.read_text(encoding="utf-8"))
                if isinstance(data, dict) and data.get("terminal_outcome") == "PASS":
                    rec_sha = str(data.get("head_sha") or data.get("head_commit_sha") or "").strip()
                    if head_sha and rec_sha and rec_sha == head_sha:
                        return True
            except (OSError, ValueError, TypeError):
                pass
    return False


def inspect_branch_status(branch: str, repo_root: Optional[Path] = None) -> Dict[str, Any]:
    """Inspects a feature branch for ahead/behind count, clean mergeability, and review receipts."""
    root = repo_root or ROOT
    head_sha = (run_git(["rev-parse", branch], cwd=root, check=False) or "").strip()
    eff_branch = branch
    if branch == "HEAD":
        try:
            eff_branch = run_git(["rev-parse", "--abbrev-ref", "HEAD"], cwd=root).strip()
        except Exception:
            eff_branch = "HEAD"

    behind, ahead = compute_first_parent_sync("main", eff_branch, cwd=root)
    if behind == -1 or ahead == -1:
        clean_merge = False
    elif ahead > 0:
        clean_merge, _ = check_merge_conflict("main", eff_branch, cwd=root)
    else:
        clean_merge = True

    slug = slugify_branch(eff_branch)
    receipt_pass = _check_readiness_receipt_pass(eff_branch, head_sha, slug, repo_root=root)

    changed_files: list[str] = []
    try:
        raw_diff = run_git(["diff", "--name-only", f"main...{eff_branch}"], cwd=root, check=False)
        changed_files = [f for f in raw_diff.splitlines() if f.strip()]
    except (OSError, RuntimeError, ValueError):
        pass

    merge_base = run_git(["merge-base", "main", eff_branch], cwd=root, check=False).strip()[:8]

    return {
        "branch": eff_branch,
        "ahead": ahead,
        "behind": behind,
        "clean_merge": clean_merge,
        "readiness_receipt_pass": receipt_pass,
        "changed_files_count": len(changed_files),
        "changed_files": changed_files,
        "tip_sha": head_sha[:8],
        "merge_base_sha": merge_base,
    }


CAREER_FACT_FREEZE_MARKER = "fact_freeze_enforced"
CAREER_FACT_FREEZE_CHECK = "freeze_check.sh"
CAREER_FACT_FREEZE_HOOKS = "hooks"
CAREER_FACT_FREEZE_SOURCE = "tools/career_fact_freeze.sh"
CAREER_FACT_FREEZE_TIMEOUT_S = 90.0


def _freeze_git(args: List[str], cwd: Path) -> "subprocess.CompletedProcess[bytes]":
    return subprocess.run(["git", *args], cwd=str(cwd), shell=False, capture_output=True, timeout=30)


def _career_fact_freeze_layout(root: Path) -> Optional[tuple[Path, Path, Path]]:
    """(shared git folder, primary checkout, marker) of the repository holding ``root``; None outside a repo."""
    try:
        proc = _freeze_git(["rev-parse", "--path-format=absolute", "--git-common-dir"], root)
    except (OSError, subprocess.TimeoutExpired):
        return None
    if proc.returncode != 0 or not proc.stdout.strip():
        return None
    common = Path(proc.stdout.decode("utf-8", "replace").strip()).resolve()
    return common, common.parent, common / CAREER_FACT_FREEZE_MARKER


def _career_fact_freeze_state_dir(marker: Path) -> Optional[Path]:
    """The state folder the marker names (its first line, an absolute path); None when it names none."""
    try:
        first = marker.read_text(encoding="utf-8").splitlines()[:1]
    except OSError:
        return None
    return Path(first[0]) if first and first[0].startswith("/") else None


def _career_fact_freeze_pinned_hooks_path(root: Path) -> Optional[str]:
    """The hooks folder every worktree must use once the freeze is installed; None while it is not.

    It lives in the state folder, outside every checkout: git runs hooks from the working tree, and a merge
    writes the merged files there before it moves main, so an in-tree hook can be removed by the merge it guards.
    """
    layout = _career_fact_freeze_layout(root)
    if layout is None or not layout[2].is_file():
        return None
    state_dir = _career_fact_freeze_state_dir(layout[2])
    return str((state_dir or Path("/nonexistent-career-fact-freeze-state")) / CAREER_FACT_FREEZE_HOOKS)


def _career_fact_freeze_wiring_notes(common: Path, primary: Path, pinned: Path) -> List[str]:
    """Worktrees whose own hooks setting runs neither the installed hooks nor the primary checkout's tracked ones.

    An override naming the primary checkout's ``.githooks`` still reaches the check through the tracked hook, so
    it is not reported.
    """
    reaches_check = {pinned.resolve(), (primary / ".githooks").resolve()}
    notes: List[str] = []
    worktrees_dir = common / "worktrees"
    for entry in sorted(worktrees_dir.iterdir()) if worktrees_dir.is_dir() else []:
        override = entry / "config.worktree"
        if not override.is_file():
            continue
        try:
            proc = _freeze_git(["config", "--file", str(override), "--get", "core.hooksPath"], primary)
        except (OSError, subprocess.TimeoutExpired):
            notes.append(f"worktree {entry.name}: its hooks setting could not be read")
            continue
        value = proc.stdout.decode("utf-8", "replace").strip()
        if proc.returncode != 0 or not value:
            continue
        if not Path(value).is_absolute() or Path(value).resolve() not in reaches_check:
            notes.append(
                f"worktree {entry.name} sets its own hooks path '{value}': an update of main from there skips the "
                "career fact freeze check"
            )
    return notes


def career_fact_freeze_precheck(candidate_rev: str, repo_root: Optional[Path] = None) -> tuple[bool, List[str]]:
    """Start-of-merge career fact freeze check. Returns (may the merge go on, lines to print).

    Inert unless the owner installed the freeze: with no ``.git/fact_freeze_enforced`` marker it returns
    ``(True, [])`` and touches nothing. With the marker it refuses when

    * the state folder or the installed check is missing, or the installed check differs from main's tracked
      ``tools/career_fact_freeze.sh`` (so a neutered copy cannot pass);
    * the primary checkout's hooks path is not the installed hooks folder outside the repo (an in-tree hook
      can be removed by the very merge it guards);
    * the frozen files of ``candidate_rev`` (the commit or tree the merge would put on main) match no state
      the owner accepted;
    * a frozen file is modified, deleted or newly untracked in the primary checkout's working tree, since the
      graph rebuild after a merge reads working files, not the commit.

    Worktrees whose own hooks setting bypasses the check, and a main that already differs from every accepted
    state, are reported as lines but do not refuse: a refusal there would also block the merge that repairs it.
    The check itself is the installed copy outside the repo; no file from the candidate is run.
    """
    layout = _career_fact_freeze_layout(repo_root or ROOT)
    if layout is None:
        return True, []
    common, primary, marker = layout
    if not marker.is_file():
        return True, []

    def refused(reason: str) -> tuple[bool, List[str]]:
        return False, [f"Career fact freeze: {reason}"]

    state_dir = _career_fact_freeze_state_dir(marker)
    if state_dir is None or not state_dir.is_dir():
        return refused(f"the enforcement marker is present but the state folder ({state_dir or 'unnamed'}) is missing.")
    if (state_dir / "lifted").exists():
        return True, ["Career fact freeze: lifted by the owner; nothing was checked."]
    check = state_dir / CAREER_FACT_FREEZE_CHECK
    if not check.is_file():
        return refused(f"the installed check {check} is missing.")

    def run_check(mode: str, target: str) -> tuple[int, str]:
        try:
            proc = subprocess.run(
                ["/bin/sh", str(check), mode, str(state_dir), target],
                cwd=str(primary),
                shell=False,
                capture_output=True,
                timeout=CAREER_FACT_FREEZE_TIMEOUT_S,
            )
        except subprocess.TimeoutExpired:
            return 124, f"the check did not finish in {int(CAREER_FACT_FREEZE_TIMEOUT_S)}s"
        except OSError as exc:
            return 126, f"the check could not be started ({exc})"
        text = (proc.stderr.decode("utf-8", "replace") + proc.stdout.decode("utf-8", "replace")).strip()
        return proc.returncode, text

    try:
        tracked = _freeze_git(["show", f"main:{CAREER_FACT_FREEZE_SOURCE}"], primary)
        hooks = _freeze_git(["config", "--get", "core.hooksPath"], primary)
    except (OSError, subprocess.TimeoutExpired) as exc:
        return refused(f"git could not be read ({exc}).")
    if tracked.returncode != 0 or tracked.stdout != check.read_bytes():
        return refused(
            f"the installed check differs from main's {CAREER_FACT_FREEZE_SOURCE}. "
            "The owner must run: python tools/career_fact_freeze_admin.py install"
        )
    hooks_value = hooks.stdout.decode("utf-8", "replace").strip()
    pinned = state_dir / CAREER_FACT_FREEZE_HOOKS
    if hooks_value != str(pinned) or not (pinned / "reference-transaction").is_file():
        return refused(
            f"the primary checkout's hooks path is '{hooks_value or 'unset'}', not the installed '{pinned}', so a "
            "merge could switch the check off. The owner must run: python tools/career_fact_freeze_admin.py install"
        )

    rc, text = run_check("rev", candidate_rev)
    if rc != 0:
        return refused(f"the merge result is refused.\n{text}")
    rc, text = run_check("worktree", str(primary))
    if rc != 0:
        return refused(f"the primary checkout has uncommitted changes to frozen files.\n{text}")

    lines = [f"Career fact freeze: warning: {note}." for note in _career_fact_freeze_wiring_notes(common, primary, pinned)]
    rc, text = run_check("rev", "main")
    if rc != 0:
        lines.append(f"Career fact freeze: warning: main itself matches no accepted state.\n{text}")
    return True, lines


def career_fact_freeze_merge_precheck(branch: str, repo_root: Optional[Path] = None) -> tuple[bool, List[str]]:
    """Run ``career_fact_freeze_precheck`` on what merging ``branch`` into main would put on main.

    The candidate is the tree of a trial merge (computed by git without touching any checkout); when the trial
    merge conflicts, the branch's own tree is judged instead. Inert, with no git call beyond finding the shared
    git folder, while the freeze is not installed.
    """
    root = repo_root or ROOT
    layout = _career_fact_freeze_layout(root)
    if layout is None or not layout[2].is_file():
        return True, []
    candidate = branch
    try:
        trial = _freeze_git(["merge-tree", "--write-tree", "main", branch], layout[1])
    except (OSError, subprocess.TimeoutExpired):
        trial = None
    if trial is not None and trial.returncode == 0:
        first = trial.stdout.decode("utf-8", "replace").splitlines()[:1]
        if first and first[0].strip():
            candidate = first[0].strip()
    return career_fact_freeze_precheck(candidate, repo_root=root)


def career_fact_freeze_working_tree_check(repo_root: Optional[Path] = None) -> tuple[bool, List[str]]:
    """Refuse when a frozen file is modified, deleted or newly untracked in the primary checkout right now.

    For steps that read working files long after the start-of-merge precheck, such as the graph rebuild after a
    merge. Inert while the freeze is not installed; passes while it is lifted.
    """
    layout = _career_fact_freeze_layout(repo_root or ROOT)
    if layout is None or not layout[2].is_file():
        return True, []
    _common, primary, marker = layout
    state_dir = _career_fact_freeze_state_dir(marker)
    check = (state_dir / CAREER_FACT_FREEZE_CHECK) if state_dir is not None else None
    if state_dir is None or check is None or not check.is_file():
        return False, ["Career fact freeze: the enforcement marker is present but the installed check is missing."]
    try:
        proc = subprocess.run(
            ["/bin/sh", str(check), "worktree", str(state_dir), str(primary)],
            cwd=str(primary),
            shell=False,
            capture_output=True,
            timeout=CAREER_FACT_FREEZE_TIMEOUT_S,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        return False, [f"Career fact freeze: the working tree check could not finish ({exc})."]
    if proc.returncode != 0:
        text = proc.stderr.decode("utf-8", "replace").strip()
        return False, [f"Career fact freeze: the primary checkout has uncommitted changes to frozen files.\n{text}"]
    return True, []


def _audit_git_hooks(audit_root: Optional[Path] = None) -> bool:
    """Verifies core.hooksPath and required hook scripts."""
    target_root = audit_root or (CHECKOUT_ROOT if (CHECKOUT_ROOT / ".githooks").is_dir() else ROOT)
    all_healthy = True
    try:
        hooks_path = run_git(["config", "core.hooksPath"], cwd=target_root, check=False).strip()
        pinned = _career_fact_freeze_pinned_hooks_path(target_root)
        if pinned is not None:
            # The career fact freeze is installed: git must run the hooks folder outside the repo.
            if hooks_path == pinned:
                print(f"✅ Git core.hooksPath is pinned to the installed career fact freeze hooks ({pinned}).")
            else:
                print(
                    f"❌ Git core.hooksPath is '{hooks_path}' (expected the pinned '{pinned}'). "
                    "Fix with: python tools/career_fact_freeze_admin.py install"
                )
                all_healthy = False
        elif hooks_path == ".githooks":
            print("✅ Git core.hooksPath is correctly set to '.githooks'.")
        else:
            print(
                f"❌ Git core.hooksPath is '{hooks_path}' (expected '.githooks'). Fix with: git config core.hooksPath .githooks"
            )
            all_healthy = False
    except Exception as e:
        print(f"❌ Failed to check core.hooksPath: {e}")
        all_healthy = False

    for hook_rel in REQUIRED_HOOKS:
        rel_str = hook_rel if hook_rel.startswith(".githooks/") else f".githooks/{hook_rel}"
        hook_path = target_root / rel_str
        if not hook_path.exists():
            print(f"❌ Missing hook script: {rel_str}")
            all_healthy = False
        elif not os.access(hook_path, os.X_OK):
            print(f"❌ Hook is not executable: {rel_str}. Fix with: chmod +x {rel_str}")
            all_healthy = False
        else:
            print(f"✅ Hook exists and is executable: {rel_str}")
    return all_healthy


def cmd_doctor(args: argparse.Namespace) -> int:
    """Audits repository health, git hooks, runtime, and governance tools."""
    target_root = getattr(args, "repo_root", None) or (
        CHECKOUT_ROOT if (CHECKOUT_ROOT / "tools").is_dir() else ROOT
    )
    print("=" * 80)
    print("  LOCAL PR GOVERNANCE: DOCTOR HEALTH AUDIT")
    print("=" * 80)

    all_healthy = True

    # 1. Git hooks audit
    if not _audit_git_hooks(target_root):
        all_healthy = False

    # 2. Python runtime
    py = resolve_python()
    if not Path(py).exists():
        print(f"❌ Python executable not found at: {py}")
        all_healthy = False
    else:
        print(f"✅ Python runtime available: {py}")

    # 3. Critical Gatekeeper Tools
    critical_tools = [
        "tools/verify_commit.py",
        "tools/verify_main_readiness.py",
        "tools/verify_merge_receipt.py",
        "tools/verify_post_merge.py",
        "tools/validate_turn_gates.py",
        "tools/lint_production_purity.py",
        "tools/lint_secrets.py",
    ]
    for tool_rel in critical_tools:
        tool_path = target_root / tool_rel
        if tool_path.exists():
            print(f"✅ Gatekeeper tool present: {tool_rel}")
        else:
            print(f"❌ Missing gatekeeper tool: {tool_rel}")
            all_healthy = False

    # 4. Active worktrees
    active_wts = list_active_worktrees(target_root, ignore_review_artifacts=True)
    dirty_wts = [w for w in active_wts if w["dirty"]]
    if dirty_wts:
        print(f"⚠️ Warning: {len(dirty_wts)} worktree(s) have uncommitted modifications:")
        for dw in dirty_wts:
            print(f"   - {dw['branch']} at {dw['path']} ({dw['summary']})")
    else:
        print(f"✅ All active worktrees ({len(active_wts)}) are clean.")

    print("=" * 80)
    if all_healthy:
        print("✅ REPOSITORY HEALTH CHECK PASSED")
        return 0
    else:
        print("❌ REPOSITORY HEALTH ISSUES DETECTED")
        return 1


def cmd_list(args: argparse.Namespace) -> int:
    """Lists candidate feature branches with ahead/behind stats and mergeability."""
    branches = get_feature_branches(
        include_remote=getattr(args, "remote", False),
        fetch_first=getattr(args, "fetch", False),
        repo_root=ROOT,
    )
    if not branches:
        print("No active feature branches found.")
        return 0

    print("=" * 80)
    print(f"  FEATURE BRANCH QUEUE ({len(branches)} candidates)")
    print("=" * 80)
    header = f"{'Branch':<36} {'Ahead':<7} {'Behind':<8} {'Mergeable':<11} {'Review':<8}"
    print(header)
    print("-" * len(header))

    out_data = []
    for b in branches:
        info = inspect_branch_status(b, repo_root=ROOT)
        out_data.append(info)
        m_str = "YES" if info["clean_merge"] else "CONFLICT"
        r_str = "PASS" if info["readiness_receipt_pass"] else "PENDING"
        print(
            f"{info['branch']:<36} "
            f"{info['ahead']:<7} "
            f"{info['behind']:<8} "
            f"{m_str:<11} "
            f"{r_str:<8}"
        )

    print("=" * 80)
    if getattr(args, "json", False):
        print(json.dumps(out_data, indent=2))
    return 0
