"""
Worktree lifecycle commands for PR governance: start, dehydrate, finish, and list.

Enforces isolated worktree development under .worktrees/<slug>/ to prevent
parallel workspace collisions and uncommitted file pollution in the repository root.
"""

from __future__ import annotations

import argparse
import contextlib
import logging
import os
import re
import subprocess
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, Iterator, List, Optional, Set, Tuple

from tools.atomic_concurrency import exclusive_sentinel_lock

from tools.worktree_run_archive import (
    RunArchiveResult, archive_worktree_saved_runs, describe_holders, find_worktree_process_holders,
    format_archive_report,
)

from .common import (
    CONVENTIONAL_BRANCH_RE, GENERATED_ARTIFACT_PATTERNS, ROOT,
    run_git, sanitized_git_env, slugify_branch,
)

logger = logging.getLogger("tools.pr_governance_core.worktree")

# Top-level links that provisioning adds to a worktree; teardown removes them before `git worktree remove`.
PROVISIONED_LINK_NAMES = (".venv", ".vscode", ".agents", ".antigravity")

VALUABLE_IGNORED_EXTENSIONS = (".sqlite-wal", ".sqlite", ".db")
VALUABLE_IGNORED_PREFIXES = ("output/", "output\\", "artifacts/")
BENIGN_IGNORED_SUBSTRINGS = (
    "__pycache__", ".pytest_cache", ".venv", ".local", ".git", ".DS_Store", ".pyc", ".sqlite-shm",
)


@dataclass
class WorktreeDirtyResult:
    dirty: bool
    summary: str
    dirty_files_count: int
    authored_files_count: int
    authored_code_files: List[str] = field(default_factory=list)
    deliverable_files: List[str] = field(default_factory=list)
    ephemeral_attempt_files: List[str] = field(default_factory=list)


@contextlib.contextmanager
def worktree_provisioning_lock(timeout_seconds: float = 120.0, root: Path = ROOT) -> Iterator[Path]:
    """Acquires the advisory provisioning lock (per-thread reentrant)."""
    lock_file = root / ".worktrees" / ".provisioning.lock"
    lock = exclusive_sentinel_lock(lock_file, timeout_sec=timeout_seconds)
    try:
        lock.__enter__()
    except (TimeoutError, BlockingIOError) as exc:
        raise TimeoutError(
            f"Could not acquire worktree provisioning lock within {timeout_seconds}s at {lock_file}"
        ) from exc
    try:
        yield lock_file
    finally:
        lock.__exit__(None, None, None)


def link_worktree_dependencies(root: Path, worktree_dir: Path) -> list[str]:
    """Symlink runtime dependencies, editor configs, and read-only toolchains into worktree_dir."""
    linked: list[str] = []
    for link_name in PROVISIONED_LINK_NAMES:
        src, dst = root / link_name, worktree_dir / link_name
        if (src.exists() or src.is_symlink()) and not (dst.exists() or dst.is_symlink()):
            with contextlib.suppress(OSError):
                os.symlink(os.path.relpath(src, worktree_dir), dst)
                linked.append(link_name)
    src_local, dst_local = root / ".local", worktree_dir / ".local"
    if (src_local.exists() or src_local.is_symlink()) and not dst_local.is_symlink():
        with contextlib.suppress(OSError):
            dst_local.mkdir(exist_ok=True)
            for sub in ("bin", "node", "share"):
                sub_src, sub_dst = src_local / sub, dst_local / sub
                if (sub_src.exists() or sub_src.is_symlink()) and not (sub_dst.exists() or sub_dst.is_symlink()):
                    os.symlink(os.path.relpath(sub_src, dst_local), sub_dst)
                    linked.append(f".local/{sub}")
    agents_dir = worktree_dir / ".agents"
    agents_tools_link = agents_dir / "tools"
    if agents_dir.is_dir() and not agents_dir.is_symlink() and not (agents_tools_link.exists() or agents_tools_link.is_symlink()):
        with contextlib.suppress(OSError):
            os.symlink("../tools", agents_tools_link)
            linked.append(".agents/tools")
    return linked


# Gitignored runtime data a resume_engine run needs; copied (not symlinked) because Chroma and the
# skills-graph SQLite are written at runtime and must not be shared with the main checkout.
WORKTREE_RUNTIME_DATA: tuple[str, ...] = (
    "resume_graph_engine/artifacts/apps_rg/fact_inventory/augmented_skills_graph.sqlite",
    "resume_graph_engine/data/cache/chromadb",
    "resume_graph_engine/data/cache/sparse",
    # QRELS candidate pools are >100 MB, so they are gitignored; QRELS tests and auditors read them.
    "data/qrels/qrels_authentic_candidate_pool.v1.json",
    "data/qrels/resume_qrels_authentic_candidate_pool.v1.json",
)
WORKTREE_ENV_FILE = ".worktree_env"


def _ensure_git_excluded(worktree_dir: Path, name: str) -> None:
    """Add ``name`` to the shared ``info/exclude`` so it never makes a worktree dirty.

    ``git worktree remove`` refuses worktrees with untracked (non-ignored) files, so an
    un-ignored generated file would break governed teardown/merge in every repo.
    """
    try:
        out = subprocess.run(
            ["git", "rev-parse", "--git-common-dir"],
            cwd=worktree_dir, env=sanitized_git_env(), capture_output=True, text=True,
            timeout=30, check=False, shell=False,
        )
    except (OSError, subprocess.SubprocessError):
        return
    if out.returncode != 0 or not out.stdout.strip():
        return
    common = Path(out.stdout.strip())
    exclude = (common if common.is_absolute() else worktree_dir / common) / "info" / "exclude"
    try:
        existing = exclude.read_text(encoding="utf-8") if exclude.is_file() else ""
        if f"/{name}" in existing.splitlines() or name in existing.splitlines():
            return
        exclude.parent.mkdir(parents=True, exist_ok=True)
        sep = "" if not existing or existing.endswith("\n") else "\n"
        exclude.write_text(f"{existing}{sep}/{name}\n", encoding="utf-8")
    except OSError:
        return


def write_worktree_env_file(worktree_dir: Path) -> Path:
    """Write ``<worktree>/.worktree_env`` pinning PYTHONPATH to the worktree's own sources.

    The symlinked main ``.venv`` maps first-party packages to the main checkout via its editable
    finder; PYTHONPATH entries precede site-packages, so sourcing this file makes runs execute the
    worktree's code.
    """
    wt = worktree_dir.resolve()
    env_path = wt / WORKTREE_ENV_FILE
    _ensure_git_excluded(wt, WORKTREE_ENV_FILE)
    env_path.write_text(
        "# Generated by tools/pr_governance.py (start/bootstrap): run worktree code, not main's.\n"
        f"export PYTHONPATH=\"{wt}/resume_graph_engine/src:{wt}/outreach_engine/src:{wt}${{PYTHONPATH:+:$PYTHONPATH}}\"\n",
        encoding="utf-8",
    )
    return env_path


def seed_worktree_runtime_data(root: Path, worktree_dir: Path) -> list[str]:
    """Copy missing gitignored runtime data from the primary checkout into ``worktree_dir``.

    Idempotent: existing targets are left untouched. Returns the repo-relative paths copied.
    """
    import shutil

    seeded: list[str] = []
    for rel in WORKTREE_RUNTIME_DATA:
        src, dst = root / rel, worktree_dir / rel
        if not (src.exists() and not src.is_symlink()) or dst.exists() or dst.is_symlink():
            continue
        dst.parent.mkdir(parents=True, exist_ok=True)
        if src.is_dir():
            shutil.copytree(src, dst)
        else:
            shutil.copy2(src, dst)
        seeded.append(rel)
    return seeded


def bootstrap_worktree_runtime(root: Path, worktree_dir: Path) -> tuple[list[str], Path]:
    """Seed runtime data and write the PYTHONPATH env file for a provisioned worktree."""
    seeded = seed_worktree_runtime_data(root, worktree_dir)
    return seeded, write_worktree_env_file(worktree_dir)


def cmd_bootstrap(args: argparse.Namespace) -> int:
    """Seed runtime data + PYTHONPATH env file into an existing worktree (``bootstrap <path>``)."""
    root = Path(getattr(args, "repo_root", None) or ROOT).resolve()
    worktree_dir = Path(args.path).resolve()
    if not (worktree_dir / ".git").exists():
        print(f"❌ Error: {worktree_dir} is not a git worktree.")
        return 1
    if worktree_dir == root:
        print("❌ Error: bootstrap targets a linked worktree, not the primary checkout.")
        return 1
    seeded, env_path = bootstrap_worktree_runtime(root, worktree_dir)
    print(f"Seeded runtime data: {', '.join(seeded) if seeded else 'none (already present)'}")
    print(f"Before running resume_engine from this worktree:  source {env_path}")
    return 0


def _git_tracked_names(worktree_dir: Path, names: list[str]) -> set[str] | None:
    """The names among ``names`` that git tracks at the top of worktree_dir; None when git cannot say."""
    if not names:
        return set()
    try:
        listed = run_git(["ls-files", "--", *names], cwd=worktree_dir, check=True)
    except (OSError, subprocess.SubprocessError):
        return None
    return {line.strip() for line in listed.splitlines() if line.strip()}


def safely_unlink_worktree_dependencies(worktree_dir: Path) -> list[str]:
    """Safely unlink symlinks and sidecar lock files inside worktree_dir before removal."""
    unlinked: list[str] = []
    if not worktree_dir.exists() or not worktree_dir.is_dir():
        return unlinked
    local_dir = worktree_dir / ".local"
    if local_dir.is_dir() and not local_dir.is_symlink():
        for sub in list(local_dir.iterdir()):
            if sub.is_symlink():
                with contextlib.suppress(OSError):
                    sub.unlink()
                    unlinked.append(f".local/{sub.name}")
    top_level_links = [item.name for item in worktree_dir.iterdir() if item.is_symlink()]
    tracked_links = _git_tracked_names(worktree_dir, top_level_links)
    for item in list(worktree_dir.iterdir()):
        if item.is_symlink():
            # A link the repository tracks (such as `.local`) is part of the checkout: removing it
            # leaves the worktree with a deleted file, and `git worktree remove` then refuses it.
            if tracked_links is None:
                if item.name not in PROVISIONED_LINK_NAMES:
                    continue
            elif item.name in tracked_links:
                continue
        elif item.name != ".sidecar_active_run.lock":
            continue
        with contextlib.suppress(OSError):
            item.unlink()
            unlinked.append(item.name)
    try:
        from tools.prompt_scope_isolation import release_active_stage_lease

        release_active_stage_lease(worktree_dir, worktree_dir=worktree_dir)
    except (ImportError, OSError, ValueError):  # guardian: allow-silent-swallow -- best-effort stage lease teardown
        pass
    return unlinked


def is_within_in_repo_worktrees(root: Path, worktree_dir: Path) -> bool:
    """Returns True if worktree_dir resolves strictly inside <root>/.worktrees/."""
    allowed_parent = (root.resolve() / ".worktrees").resolve()
    resolved_target = worktree_dir.resolve()
    return allowed_parent in resolved_target.parents


def find_external_worktrees(root: Path, ignore_review_artifacts: bool = True) -> list[dict[str, Any]]:
    """Returns registered secondary worktrees that reside outside <root>/.worktrees/."""
    resolved_root = root.resolve()
    external: list[dict[str, Any]] = []
    for entry in list_active_worktrees(root, ignore_review_artifacts=ignore_review_artifacts):
        wt_path = Path(str(entry["path"])).resolve()
        if wt_path == resolved_root or entry.get("is_root"):
            continue
        if not is_within_in_repo_worktrees(resolved_root, wt_path):
            external.append(entry)
    return external


def deduplicate_external_chat_worktrees(
    root: Path,
    base_branch: str = "main",
    preserve_cwd: Optional[Path] = None,
) -> list[str]:
    """Removes clean external chat worktrees merged into base_branch while preserving CWD stub directories."""
    from tools.prune_merged_chat_worktrees import (
        _preserve_cwd_stub_if_needed, get_truly_merged_branches, has_active_sidecar_lease, is_worktree_clean
    )

    resolved_root = root.resolve()
    eff_cwd = (preserve_cwd or Path.cwd()).resolve()
    merged = get_truly_merged_branches(resolved_root, target_ref=base_branch)
    removed_branches: list[str] = []

    for ext in find_external_worktrees(resolved_root, ignore_review_artifacts=True):
        wt_path = Path(str(ext["path"])).resolve()
        branch = str(ext.get("branch") or "")
        if not branch or branch in ("main", "master", "HEAD", "detached", "unknown"):
            continue
        if eff_cwd == wt_path or wt_path in eff_cwd.parents or has_active_sidecar_lease(wt_path):
            continue
        if branch not in merged or ext.get("dirty") or not is_worktree_clean(wt_path):
            continue
        if _remove_worktree_files(wt_path, force=False, root=resolved_root, trigger="external_chat_worktree_dedupe"):
            _preserve_cwd_stub_if_needed(wt_path, resolved_root, preserve_cwd=eff_cwd, force_stub_for_antigravity=True)
            with contextlib.suppress(Exception):
                run_git(["branch", "-D", branch], cwd=resolved_root, check=True)
                removed_branches.append(branch)
    return removed_branches


def provision_isolated_worktree(
    root: Path,
    worktree_dir: Path,
    branch: str,
    base_branch: str = "main",
) -> Path:
    """
    Provisions a new git worktree with relative dependency symlinks.
    Accepts <root>/.worktrees/<slug> and leftover external IDE chat worktree roots.
    """
    from tools.prune_merged_chat_worktrees import is_antigravity_chat_worktree

    if not is_within_in_repo_worktrees(root, worktree_dir) and not is_antigravity_chat_worktree(worktree_dir):
        allowed_dir = (root.resolve() / ".worktrees").resolve()
        raise ValueError(
            f"Governance violation: worktree path '{worktree_dir}' must reside strictly inside '{allowed_dir}'."
        )

    worktree_dir.parent.mkdir(parents=True, exist_ok=True)
    deduplicate_external_chat_worktrees(root, base_branch=base_branch)

    try:
        branches = run_git(
            ["branch", "--format=%(refname:short)"], cwd=root, check=True
        ).splitlines()
    except Exception:
        branches = []
    branch_exists = branch in branches

    if branch_exists:
        cmd = ["worktree", "add", str(worktree_dir), branch]
    else:
        cmd = ["worktree", "add", str(worktree_dir), "-b", branch, base_branch]

    try:
        run_git(cmd, cwd=root, check=True)
    except Exception as e:
        raise RuntimeError(
            f"Failed to create worktree at '{worktree_dir}' for branch '{branch}': {e}"
        ) from e

    link_worktree_dependencies(root, worktree_dir)
    with contextlib.suppress(OSError):
        bootstrap_worktree_runtime(root, worktree_dir)
    return worktree_dir


def is_ephemeral_worktree_path(rel_path: str) -> bool:
    """Checks if a relative path corresponds to an ephemeral receipt or cache."""
    norm = rel_path.replace("\\", "/")
    if any(norm.startswith(pat) for pat in GENERATED_ARTIFACT_PATTERNS):
        return True
    if any(b in norm for b in BENIGN_IGNORED_SUBSTRINGS):
        return True
    if norm.endswith(".pyc") or norm.endswith(".lock"):
        return True
    return False


def is_mid_rebase(wt_path: Path) -> bool:
    """Returns True if the worktree is currently halted mid-rebase or mid-merge."""
    git_dir = wt_path / ".git"
    if git_dir.is_file():
        try:
            content = git_dir.read_text(encoding="utf-8").strip()
            if content.startswith("gitdir:"):
                git_dir = Path(content.split("gitdir:", 1)[1].strip())
                if not git_dir.is_absolute():
                    git_dir = (wt_path / git_dir).resolve()
        except (OSError, ValueError, IndexError):
            pass
    return (
        (git_dir / "rebase-apply").exists()
        or (git_dir / "rebase-merge").exists()
        or (git_dir / "MERGE_HEAD").exists()
    )


def _inspect_worktree_dirty(wt_path: Path, ignore_review_artifacts: bool) -> WorktreeDirtyResult:
    """Audits whether a given worktree path has uncommitted modifications."""
    if not wt_path.exists():
        return WorktreeDirtyResult(False, "UNKNOWN (missing directory)", 0, 0)
    if is_mid_rebase(wt_path):
        return WorktreeDirtyResult(True, "UNKNOWN (mid-rebase in progress)", 0, 0)

    try:
        res = subprocess.run(
            ["git", "status", "--porcelain"],
            cwd=wt_path,
            env=sanitized_git_env(),
            capture_output=True,
            text=True,
            check=False,
            timeout=15.0,
        )
        lines = [l.strip() for l in res.stdout.splitlines() if l.strip()]
    except Exception:
        return WorktreeDirtyResult(True, "status-check-failed", 0, 0)

    dirty_files: list[str] = []
    authored_code: list[str] = []
    deliverables: list[str] = []
    ephemeral: list[str] = []

    for line in lines:
        if len(line) < 3:
            continue
        rel_path = line[3:].strip()
        if ignore_review_artifacts and is_ephemeral_worktree_path(rel_path):
            ephemeral.append(rel_path)
            continue
        dirty_files.append(rel_path)
        if rel_path.endswith((".py", ".sh", ".json", ".yaml", ".yml", ".md")):
            authored_code.append(rel_path)

    dirty = len(dirty_files) > 0
    summary = f"dirty ({len(dirty_files)} files)" if dirty else "clean"
    return WorktreeDirtyResult(
        dirty=dirty,
        summary=summary,
        dirty_files_count=len(dirty_files),
        authored_files_count=len(authored_code),
        authored_code_files=authored_code,
        deliverable_files=deliverables,
        ephemeral_attempt_files=ephemeral,
    )


def _inspect_single_worktree_entry(
    wt_path: Path,
    branch_ref: str,
    head_sha: str,
    is_bare: bool,
    is_detached: bool,
    root: Path,
    ignore_review_artifacts: bool,
) -> dict[str, Any]:
    if not wt_path.exists():
        return {
            "path": str(wt_path),
            "branch": branch_ref or "unknown",
            "head": head_sha,
            "dirty": False,
            "summary": "UNKNOWN (missing directory)",
            "status": "UNKNOWN",
            "dirty_files_count": 0,
            "authored_files_count": 0,
            "is_root": False,
        }

    mid_reb = is_mid_rebase(wt_path)
    dirty = False
    summary = "clean"
    dirty_count = 0
    authored_count = 0

    if not is_bare:
        res = _inspect_worktree_dirty(wt_path, ignore_review_artifacts)
        dirty = res.dirty
        summary = res.summary
        dirty_count = res.dirty_files_count
        authored_count = res.authored_files_count

    return {
        "path": str(wt_path),
        "branch": branch_ref or ("detached" if is_detached else ("bare" if is_bare else "unknown")),
        "head": head_sha,
        "dirty": dirty,
        "summary": summary,
        "status": "UNKNOWN" if mid_reb else ("dirty" if dirty else "clean"),
        "mid_rebase": mid_reb,
        "dirty_files_count": dirty_count,
        "authored_files_count": authored_count,
        "is_root": str(wt_path.resolve()) == str(root.resolve()),
    }


def list_active_worktrees(
    root: Path, ignore_review_artifacts: bool = False, include_orphans: bool = False
) -> list[dict[str, Any]]:
    """Discovers all registered git worktrees and audits their branch and dirty state."""
    entries: list[dict[str, Any]] = []
    try:
        wt_list = run_git(["worktree", "list", "--porcelain"], cwd=root, check=True)
    except Exception:
        return entries

    for block in wt_list.split("\n\n"):
        if not block.strip():
            continue
        lines = block.strip().splitlines()
        wt_path: Optional[Path] = None
        branch_ref = ""
        head_sha = ""
        is_bare = False
        is_detached = False

        for line in lines:
            if line.startswith("worktree "):
                wt_path = Path(line.split(" ", 1)[1].strip())
            elif line.startswith("HEAD "):
                head_sha = line.split(" ", 1)[1].strip()[:8]
            elif line.startswith("branch "):
                branch_ref = line.split(" ", 1)[1].strip().replace("refs/heads/", "")
            elif line.strip() == "bare":
                is_bare = True
            elif line.strip() == "detached":
                is_detached = True

        if wt_path:
            entry = _inspect_single_worktree_entry(
                wt_path, branch_ref, head_sha, is_bare, is_detached, root, ignore_review_artifacts
            )
            entries.append(entry)

    return entries


_BRANCH_WORKTREE_CACHE: Dict[Tuple[str, str, bool], Optional[dict[str, Any]]] = {}


def clear_branch_worktree_cache() -> None:
    _BRANCH_WORKTREE_CACHE.clear()


def resolve_branch_worktree(
    root: Path, branch: str, ignore_review_artifacts: bool = True
) -> Optional[dict[str, Any]]:
    """O(1) worktree resolver targeting .worktrees/<slug> before full registry scan."""
    cache_key = (str(root.resolve()), branch, ignore_review_artifacts)
    if cache_key in _BRANCH_WORKTREE_CACHE:
        return _BRANCH_WORKTREE_CACHE[cache_key]

    slug = slugify_branch(branch)
    candidate_path = root / ".worktrees" / slug

    if candidate_path.is_dir() and (candidate_path / ".git").is_file():
        try:
            head_branch = run_git(["rev-parse", "--abbrev-ref", "HEAD"], cwd=candidate_path, check=True).strip()
            if head_branch == branch:
                head_sha = run_git(["rev-parse", "HEAD"], cwd=candidate_path, check=True).strip()[:8]
                entry = _inspect_single_worktree_entry(
                    candidate_path,
                    branch,
                    head_sha,
                    is_bare=False,
                    is_detached=False,
                    root=root,
                    ignore_review_artifacts=ignore_review_artifacts,
                )
                _BRANCH_WORKTREE_CACHE[cache_key] = entry
                return entry
        except (OSError, RuntimeError, ValueError):
            pass

    try:
        root_branch = run_git(["rev-parse", "--abbrev-ref", "HEAD"], cwd=root, check=True).strip()
        if root_branch == branch:
            root_sha = run_git(["rev-parse", "HEAD"], cwd=root, check=True).strip()[:8]
            entry = _inspect_single_worktree_entry(
                root,
                branch,
                root_sha,
                is_bare=False,
                is_detached=False,
                root=root,
                ignore_review_artifacts=ignore_review_artifacts,
            )
            _BRANCH_WORKTREE_CACHE[cache_key] = entry
            return entry
    except (OSError, RuntimeError, ValueError):
        pass

    for wt in list_active_worktrees(root, ignore_review_artifacts=ignore_review_artifacts):
        if wt.get("branch") == branch:
            _BRANCH_WORKTREE_CACHE[cache_key] = wt
            return wt

    _BRANCH_WORKTREE_CACHE[cache_key] = None
    return None


def _find_worktree_dir(branch: str, slug: str, root: Path = ROOT) -> Path:
    """Finds worktree directory checking registered worktrees first."""
    with contextlib.suppress(Exception):
        wt_list = run_git(["worktree", "list", "--porcelain"], cwd=root, check=True)
        for block in wt_list.split("\n\n"):
            lines = block.strip().splitlines()
            wt_path, wt_branch = None, None
            for line in lines:
                if line.startswith("worktree "):
                    wt_path = Path(line.split(" ", 1)[1].strip())
                elif line.startswith("branch "):
                    wt_branch = line.split(" ", 1)[1].strip().replace("refs/heads/", "")
            if wt_branch == branch and wt_path:
                return wt_path
    return root / ".worktrees" / slug


def _is_branch_merged(branch: str, root: Path = ROOT) -> bool:
    """Checks if a branch is fully merged into main."""
    try:
        res = subprocess.run(
            ["git", "merge-base", "--is-ancestor", branch, "main"],
            cwd=root,
            env=sanitized_git_env(),
            capture_output=True,
            check=False,
            timeout=30,
        )
        return res.returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


@dataclass(frozen=True)
class WorktreeRemoval:
    """Outcome of one removal attempt.

    ``status`` is ``removed``, ``git_refused`` (git would refuse, or did), ``in_use`` (another process
    has its working directory or an open file in the worktree), ``process_check_failed`` or
    ``archive_failed`` (a saved run could not be moved out). Only ``git_refused`` is worth a forced retry.
    """

    removed: bool
    status: str
    detail: str = ""
    archive: Optional[RunArchiveResult] = None


def _git_removal_refusal(worktree_dir: Path, force: bool) -> str:
    """Why ``git worktree remove`` would refuse this worktree, checked before any run is moved."""
    try:
        git_dir = run_git(["rev-parse", "--absolute-git-dir"], cwd=worktree_dir, check=True).strip()
    except (OSError, RuntimeError, subprocess.SubprocessError) as exc:
        return f"not a usable git worktree: {exc}"
    if git_dir and (Path(git_dir) / "locked").exists():
        return "the worktree is locked"
    if force:
        return ""
    try:
        status = run_git(["status", "--porcelain", "--ignore-submodules=none"], cwd=worktree_dir, check=True)
    except (OSError, RuntimeError, subprocess.SubprocessError) as exc:
        return f"git status failed: {exc}"
    if status.strip():
        return "it has modified or untracked files"
    return ""


def remove_worktree_keeping_runs(
    worktree_dir: Path, force: bool, root: Path = ROOT, *, trigger: str = "worktree_removal"
) -> WorktreeRemoval:
    """Removes a worktree after moving its saved runs into the run archive.

    Never terminates processes: a worktree another process still uses is left in place and reported
    (git's own fsmonitor daemon does not count; it exits when the worktree goes). A worktree whose
    saved runs cannot all be moved is left in place too.
    """
    refusal = _git_removal_refusal(worktree_dir, force)
    if refusal:
        print(f"❌ git worktree remove {'--force ' if force else ''}refused for '{worktree_dir}': {refusal}")
        return WorktreeRemoval(False, "git_refused", refusal)

    holders, holder_err = find_worktree_process_holders(worktree_dir)
    if holder_err:
        detail = f"could not check for processes using it ({holder_err})"
        print(f"⚠️ Leaving worktree '{worktree_dir}' in place: {detail}.")
        return WorktreeRemoval(False, "process_check_failed", detail)
    if holders:
        detail = f"still in use by {describe_holders(holders)}"
        print(f"⚠️ Leaving worktree '{worktree_dir}' in place: {detail}. Nothing was stopped; finish that work, then rerun finish.")
        return WorktreeRemoval(False, "in_use", detail)

    archive = archive_worktree_saved_runs(worktree_dir, root, trigger=trigger, include_unignored=force)
    for line in format_archive_report(archive, worktree_dir):
        print(line)
    if not archive.ok:
        detail = f"{len(archive.failures)} saved run(s) could not be archived"
        print(f"⚠️ Leaving worktree '{worktree_dir}' in place for the operator: {detail}.")
        return WorktreeRemoval(False, "archive_failed", detail, archive)

    safely_unlink_worktree_dependencies(worktree_dir)
    rm_args = ["worktree", "remove", str(worktree_dir)]
    if force:
        rm_args.append("--force")
    try:
        run_git(rm_args, cwd=root, check=True)
        return WorktreeRemoval(True, "removed", "", archive)
    except (OSError, RuntimeError, subprocess.SubprocessError) as e:
        print(f"❌ git worktree remove {'--force ' if force else ''}failed: {e}")
        return WorktreeRemoval(False, "git_refused", str(e), archive)


def _remove_worktree_files(
    worktree_dir: Path, force: bool, root: Path = ROOT, *, trigger: str = "worktree_removal"
) -> bool:
    """Removes git worktree files after archiving saved runs; False when the worktree was left in place."""
    return remove_worktree_keeping_runs(worktree_dir, force, root=root, trigger=trigger).removed


def cmd_start(args: argparse.Namespace) -> int:
    """Creates a new conventional branch inside an isolated worktree."""
    root = Path(getattr(args, "repo_root", None) or ROOT).resolve()
    with worktree_provisioning_lock(root=root):
        branch = args.branch
        slug = slugify_branch(branch)
        print(f"  LOCAL PR GOVERNANCE: START WORKTREE FOR {branch}")
        print(f"  Target Worktree Path: .worktrees/{slug}")

        if branch in ("main", "master") or "main_merge" in branch:
            print(f"❌ Error: Branch '{branch}' is strictly prohibited for isolated worktrees.")
            return 1

        if not CONVENTIONAL_BRANCH_RE.match(branch):
            print(f"❌ Error: Branch name '{branch}' does not conform to conventional branch format.")
            print("   Allowed patterns: feat/*, feature/*, fix/*, chore/*, docs/*, refactor/*, test/*, ci/*")
            return 1

        worktree_dir = root / ".worktrees" / slug
        if worktree_dir.exists():
            print(f"❌ Error: Worktree directory already exists at: {worktree_dir}")
            return 1

        print(f"Provisioning isolated worktree at '.worktrees/{slug}'...")
        try:
            provision_isolated_worktree(root, worktree_dir, branch, "main")
        except Exception as e:
            print(f"❌ Failed to create worktree: {e}")
            return 1
        if (worktree_dir / ".gitignore").exists():
            from tools.prune_merged_chat_worktrees import write_sidecar_lease
            write_sidecar_lease(worktree_dir, branch)

        print("\n" + "=" * 80)
        print("✅ Isolated worktree created successfully!")
        print("   To begin development, run:")
        print(f"     cd .worktrees/{slug}")
        print(f"     source {WORKTREE_ENV_FILE}   # run this worktree's code, not main's")
        print("=" * 80)
        return 0


def cmd_dehydrate(args: argparse.Namespace) -> int:
    """Dehydrates a worktree by removing its folder while preserving the branch."""
    with worktree_provisioning_lock():
        branch = args.branch
        slug = slugify_branch(branch)
        worktree_dir = _find_worktree_dir(branch, slug, root=ROOT)
        if not worktree_dir.exists():
            print(f"ℹ️ Worktree directory does not exist: {worktree_dir}")
            return 0

        res = _inspect_worktree_dirty(worktree_dir, ignore_review_artifacts=True)
        if res.dirty:
            print(f"❌ Error: Worktree '{worktree_dir}' has uncommitted changes ({res.dirty_files_count} files).")
            print("   Commit or stash changes before dehydrating.")
            return 1

        print(f"Dehydrating worktree '{worktree_dir}' (preserving branch '{branch}')...")
        if not _remove_worktree_files(worktree_dir, force=False, root=ROOT, trigger="dehydrate"):
            return 1

        print(f"✅ Worktree for '{branch}' dehydrated successfully.")
        return 0


def cmd_finish(args: argparse.Namespace) -> int:
    """Removes a finished worktree after merge to main."""
    with worktree_provisioning_lock():
        branch = args.branch
        slug = slugify_branch(branch)
        force = getattr(args, "force", False)
        delete_branch = getattr(args, "delete_branch", True)

        print(f"  LOCAL PR GOVERNANCE: FINISH WORKTREE FOR {branch}")
        print(f"  Target Worktree Path: .worktrees/{slug}")

        worktree_dir = _find_worktree_dir(branch, slug, root=ROOT)
        if not worktree_dir.exists():
            print(f"ℹ️ Worktree directory does not exist: {worktree_dir}")
            if delete_branch:
                try:
                    recorded_sha = run_git(["rev-parse", f"refs/heads/{branch}"], cwd=ROOT, check=False).strip()
                    if recorded_sha:
                        run_git(["update-ref", "-d", f"refs/heads/{branch}", recorded_sha], cwd=ROOT, check=True)
                        print(f"✅ Branch '{branch}' deleted.")
                except Exception as e:
                    print(f"⚠️ Could not delete branch ref: {e}")
            return 0

        recorded_sha = ""
        with contextlib.suppress(Exception):
            recorded_sha = run_git(["rev-parse", f"refs/heads/{branch}"], cwd=ROOT, check=True).strip()

        if not force:
            is_merged = _is_branch_merged(branch, root=ROOT)
            is_clean = not _inspect_worktree_dirty(worktree_dir, ignore_review_artifacts=True).dirty
            if not is_merged:
                print(f"❌ Error: Branch '{branch}' is not fully merged into main. Use --force to remove anyway.")
                return 1
            if not is_clean:
                print(f"❌ Error: Worktree '{worktree_dir}' has uncommitted changes. Use --force to remove anyway.")
                return 1

        print(f"Removing worktree '{worktree_dir}'...")
        if not _remove_worktree_files(worktree_dir, force=force, root=ROOT, trigger="finish"):
            return 1

        if delete_branch and recorded_sha:
            print(f"Deleting branch '{branch}'...")
            try:
                run_git(["update-ref", "-d", f"refs/heads/{branch}", recorded_sha], cwd=ROOT, check=True)
                print(f"✅ Branch '{branch}' deleted.")
            except Exception as e:
                print(f"⚠️ Failed to delete branch ref: {e}")
                return 1

        try:
            from tools.prompt_scope_isolation import release_active_stage_lease

            release_active_stage_lease(ROOT, branch_name=branch, worktree_dir=worktree_dir)
        except (ImportError, OSError, ValueError):  # guardian: allow-silent-swallow -- best-effort stage lease release
            pass

        print("✅ Worktree teardown complete.")
        return 0


def cmd_worktree_list(args: argparse.Namespace) -> int:
    """Lists all active worktrees and their status."""
    root = Path(getattr(args, "repo_root", None) or ROOT).resolve()
    entries = list_active_worktrees(root, ignore_review_artifacts=True)
    if not entries:
        print("No active worktrees found.")
        return 0

    print("=" * 80)
    print(f"  ACTIVE WORKTREES ({len(entries)})")
    print("=" * 80)
    header = f"{'Branch':<30} {'Status':<10} {'Head':<10} {'Path'}"
    print(header)
    print("-" * len(header))
    for e in entries:
        st = "DIRTY" if e["dirty"] else "CLEAN"
        print(f"{e['branch']:<30} {st:<10} {e['head']:<10} {e['path']}")
    print("=" * 80)
    return 0
