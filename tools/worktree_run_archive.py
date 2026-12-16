#!/usr/bin/env python3
"""Keep a worktree's saved runs when the worktree is removed.

``git worktree remove`` deletes gitignored files along with the worktree, forced or not, so the
résumé and outreach runs a branch produced would be lost with it. Every removal path (merge
teardown, ``finish``, ``dehydrate``, merged-worktree pruning) first moves the saved runs into the run
archive below, and leaves the worktree in place when any run cannot be moved or when another process
is still using the worktree.

Archive layout: ``<primary checkout>/artifacts/archives/saved_runs/<worktree name>/<repo-relative run
path>``. ``artifacts/archives/`` is the repo's gitignored quarantine folder
(``config/structure_blueprint/structure_policy.yaml``); each worktree folder holds an
``archive_manifest.json`` listing every move. The storage hygiene check skips the archive and never
deletes from it.
"""

from __future__ import annotations

import datetime as dt
import errno
import json
import os
import re
import subprocess
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Sequence

RUN_ARCHIVE_REL = Path("artifacts") / "archives" / "saved_runs"
ARCHIVE_MANIFEST_NAME = "archive_manifest.json"
ARCHIVE_MANIFEST_SCHEMA = "worktree_run_archive.v1"
PRIMARY_CHECKOUT_LABEL = "main-checkout"

# Repo-relative folders whose entries are saved runs. Mirrors the run families the storage hygiene
# check retains (MAX_RETAINED_FULL_RESUME_RUNS / MAX_RETAINED_RUNTIME_TEST_RUNS) plus the run roots
# the engines write to (apps_rg runtime_proof_layout, outreach CLI artifact dir, sidecar run manifests).
SAVED_RUN_ROOTS: tuple[str, ...] = (
    "resume_graph_engine/artifacts/apps_rg/runtime_proofs",
    "resume_graph_engine/.runtime/tests",
    "outreach_engine/runs",
    "outreach_engine/.runtime/tests",
    "artifacts/outreach_engine/runs",
    "artifacts/apps_research/runs",
    "artifacts/sidecar_runs",
)

PROCESS_CHECK_TIMEOUT_S = 60.0
GIT_TIMEOUT_S = 30.0


@dataclass
class RunArchiveResult:
    """Outcome of moving saved runs into the archive. ``ok`` is False if any run stayed behind."""

    ok: bool
    archive_dir: str = ""
    manifest_path: str = ""
    moved: list[dict[str, str]] = field(default_factory=list)
    failures: list[dict[str, str]] = field(default_factory=list)

    def as_dict(self) -> dict[str, Any]:
        return {
            "ok": self.ok,
            "archive_dir": self.archive_dir,
            "manifest_path": self.manifest_path,
            "moved": list(self.moved),
            "failures": list(self.failures),
        }


def _git(args: Sequence[str], cwd: Path, *, stdin: str | None = None) -> subprocess.CompletedProcess[str]:
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    return subprocess.run(
        ["git", *args],
        cwd=str(cwd),
        env=env,
        input=stdin,
        capture_output=True,
        text=True,
        check=False,
        shell=False,
        timeout=GIT_TIMEOUT_S,
    )


def resolve_primary_checkout(repo_root: Path) -> Path:
    """Return the primary checkout that owns ``repo_root`` (itself when it is the primary checkout)."""
    try:
        res = _git(["rev-parse", "--path-format=absolute", "--git-common-dir"], repo_root)
    except (OSError, subprocess.SubprocessError):
        return repo_root.resolve()
    common = Path(res.stdout.strip()) if res.returncode == 0 and res.stdout.strip() else None
    if common is not None and common.name == ".git":
        return common.parent.resolve()
    return repo_root.resolve()


def checkout_label(checkout_dir: Path, primary_root: Path) -> str:
    """Archive folder name for a checkout: its worktree folder name, or ``main-checkout``."""
    if checkout_dir.resolve() == primary_root.resolve():
        return PRIMARY_CHECKOUT_LABEL
    label = re.sub(r"[^A-Za-z0-9._-]+", "-", checkout_dir.name).strip("-.")
    return label or "worktree"


def _immune_pids() -> set[int]:
    immune = {os.getpid()}
    for getter in (os.getppid, lambda: os.getpgid(0)):
        try:
            immune.add(int(getter()))
        except OSError:
            continue
    return immune


def _process_commands(pids: Sequence[int]) -> dict[int, str]:
    if not pids:
        return {}
    try:
        res = subprocess.run(
            ["ps", "-ww", "-o", "pid=,args=", "-p", ",".join(str(p) for p in pids)],
            capture_output=True, text=True, check=False, shell=False, timeout=15.0,
        )
    except (OSError, subprocess.SubprocessError):
        return {}
    commands: dict[int, str] = {}
    for line in res.stdout.splitlines():
        parts = line.strip().split(None, 1)
        if parts and parts[0].isdigit():
            commands[int(parts[0])] = parts[1] if len(parts) > 1 else ""
    return commands


def _is_git_file_watcher(command: str) -> bool:
    """git's fsmonitor daemon watches a worktree and exits by itself once the worktree is removed."""
    tokens = command.split()
    return bool(tokens) and Path(tokens[0]).name == "git" and "fsmonitor--daemon" in tokens


def find_worktree_process_holders(worktree_dir: Path) -> tuple[list[dict[str, Any]], str]:
    """Return ``(holders, error)``: other processes with their working directory or an open file in the worktree.

    This process, its parent and its process group leader are not reported, nor is git's own
    fsmonitor daemon. ``error`` is non-empty when the check itself could not run.
    """
    try:
        res = subprocess.run(
            ["lsof", "-t", "+D", str(worktree_dir)],
            capture_output=True, text=True, check=False, shell=False, timeout=PROCESS_CHECK_TIMEOUT_S,
        )
    except FileNotFoundError:
        return [], "lsof is not installed"
    except subprocess.TimeoutExpired:
        return [], f"lsof did not finish within {PROCESS_CHECK_TIMEOUT_S:.0f}s"
    except OSError as exc:
        return [], f"lsof failed: {exc}"
    immune = _immune_pids()
    pids = sorted({int(tok) for tok in res.stdout.split() if tok.strip().isdigit()} - immune)
    commands = _process_commands(pids)
    holders = [
        {"pid": pid, "command": commands.get(pid, "")}
        for pid in pids
        if not _is_git_file_watcher(commands.get(pid, ""))
    ]
    return holders, ""


def describe_holders(holders: Sequence[dict[str, Any]]) -> str:
    return ", ".join(f"PID {h['pid']} ({str(h.get('command') or 'unknown command')[:80]})" for h in holders)


def _tracked_prefixes(worktree_dir: Path, rel_roots: Sequence[str]) -> set[str] | None:
    res = _git(["ls-files", "-z", "--", *rel_roots], worktree_dir)
    if res.returncode != 0:
        return None
    prefixes: set[str] = set()
    for tracked in filter(None, res.stdout.split("\0")):
        parts = tracked.split("/")
        for idx in range(1, len(parts) + 1):
            prefixes.add("/".join(parts[:idx]))
    return prefixes


def _ignored_subset(worktree_dir: Path, rel_paths: Sequence[str]) -> set[str] | None:
    if not rel_paths:
        return set()
    res = _git(["check-ignore", "-z", "--stdin"], worktree_dir, stdin="\0".join(rel_paths) + "\0")
    if res.returncode not in (0, 1):
        return None
    return set(filter(None, res.stdout.split("\0")))


def find_saved_runs(worktree_dir: Path, *, include_unignored: bool = False) -> tuple[list[str], str]:
    """List the repo-relative saved runs in ``worktree_dir`` that a worktree removal would delete.

    An entry under a saved-run root counts when no tracked file lives under it. Gitignored entries are
    always listed; untracked entries that are not ignored only when ``include_unignored`` (a forced
    removal deletes them too, while a plain removal refuses to run while they exist).
    """
    wt = worktree_dir.resolve()
    roots: list[str] = []
    for rel in SAVED_RUN_ROOTS:
        root_abs = worktree_dir / rel
        if root_abs.is_symlink() or not root_abs.is_dir():
            continue
        if root_abs.resolve() != wt / rel:
            continue  # a symlinked parent points outside this worktree; removal leaves its target alone
        roots.append(rel)
    if not roots:
        return [], ""
    try:
        tracked = _tracked_prefixes(worktree_dir, roots)
    except (OSError, subprocess.SubprocessError) as exc:
        return [], f"could not list tracked files: {exc}"
    if tracked is None:
        return [], "could not list tracked files"

    candidates: list[str] = []

    def _collect(dir_abs: Path, rel: str) -> None:
        for child in sorted(dir_abs.iterdir(), key=lambda p: p.name):
            if child.is_symlink():
                continue  # removal deletes the link only, never its target
            child_rel = f"{rel}/{child.name}"
            if child_rel not in tracked:
                candidates.append(child_rel)
            elif child.is_dir():
                _collect(child, child_rel)

    try:
        for rel in roots:
            _collect(worktree_dir / rel, rel)
    except OSError as exc:
        return [], f"could not read saved runs: {exc}"
    if include_unignored:
        return candidates, ""
    try:
        ignored = _ignored_subset(worktree_dir, candidates)
    except (OSError, subprocess.SubprocessError) as exc:
        return [], f"could not check ignored files: {exc}"
    if ignored is None:
        return [], "could not check ignored files"
    return [c for c in candidates if c in ignored], ""


def _ensure_archive_ignored(primary_root: Path) -> str:
    """Keep the archive out of git: add it to ``info/exclude`` when no ignore rule covers it yet."""
    probe = (RUN_ARCHIVE_REL / "probe").as_posix()
    try:
        if _git(["check-ignore", "-q", probe], primary_root).returncode == 0:
            return ""
        common = _git(["rev-parse", "--path-format=absolute", "--git-common-dir"], primary_root)
    except (OSError, subprocess.SubprocessError) as exc:
        return f"could not check that the archive is gitignored: {exc}"
    if common.returncode != 0 or not common.stdout.strip():
        return "could not find the git folder to keep the archive gitignored"
    exclude = Path(common.stdout.strip()) / "info" / "exclude"
    line = f"/{RUN_ARCHIVE_REL.as_posix()}/"
    try:
        existing = exclude.read_text(encoding="utf-8") if exclude.is_file() else ""
        if line not in existing.splitlines():
            exclude.parent.mkdir(parents=True, exist_ok=True)
            sep = "" if not existing or existing.endswith("\n") else "\n"
            exclude.write_text(f"{existing}{sep}{line}\n", encoding="utf-8")
    except OSError as exc:
        return f"could not keep the archive gitignored: {exc}"
    return ""


def _free_destination(dst: Path, stamp: str) -> Path:
    """``dst`` itself, or a sibling with a time suffix when a run of that name is already archived."""
    if not (dst.exists() or dst.is_symlink()):
        return dst
    candidate = dst.with_name(f"{dst.name}__{stamp}")
    counter = 2
    while candidate.exists() or candidate.is_symlink():
        candidate = dst.with_name(f"{dst.name}__{stamp}_{counter}")
        counter += 1
    return candidate


def _append_manifest(manifest: Path, label: str, event: dict[str, Any], stamp: str) -> None:
    doc: dict[str, Any] = {"schema_version": ARCHIVE_MANIFEST_SCHEMA, "label": label, "events": []}
    if manifest.is_file():
        try:
            loaded = json.loads(manifest.read_text(encoding="utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            loaded = None
            manifest.rename(manifest.with_name(f"{manifest.stem}.unreadable_{stamp}.json"))
        if isinstance(loaded, dict) and isinstance(loaded.get("events"), list):
            doc = loaded
    doc["events"].append(event)
    tmp = manifest.with_name(f".{manifest.name}.{os.getpid()}.partial")
    tmp.write_text(json.dumps(doc, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, manifest)


def archive_run_paths(
    source_root: Path,
    relative_paths: Sequence[str],
    *,
    primary_root: Path,
    label: str,
    trigger: str,
) -> RunArchiveResult:
    """Move each ``source_root/<rel>`` to ``<archive>/<label>/<rel>`` by rename and record it in the manifest.

    Never copies: a run on a different disk than the archive stays where it is and is reported.
    """
    if not relative_paths:
        return RunArchiveResult(ok=True)
    archive_dir = primary_root / RUN_ARCHIVE_REL / label
    manifest = archive_dir / ARCHIVE_MANIFEST_NAME
    result = RunArchiveResult(ok=False, archive_dir=str(archive_dir), manifest_path=str(manifest))
    ignore_err = _ensure_archive_ignored(primary_root)
    if ignore_err:
        result.failures = [{"relative_path": rel, "reason": ignore_err} for rel in relative_paths]
        return result

    now = dt.datetime.now(dt.timezone.utc)
    stamp = now.strftime("%Y%m%dT%H%M%SZ")
    resolved_archive = archive_dir.resolve()
    for rel in relative_paths:
        src = source_root / rel
        if not (src.exists() or src.is_symlink()):
            continue
        if src.resolve() == resolved_archive or src.resolve() in resolved_archive.parents:
            result.failures.append({"relative_path": rel, "reason": "the archive lies inside this run"})
            continue
        dst = _free_destination(archive_dir / rel, stamp)
        try:
            dst.parent.mkdir(parents=True, exist_ok=True)
            os.rename(src, dst)
        except OSError as exc:
            reason = (
                "the run is on a different disk than the archive; it was not copied"
                if exc.errno == errno.EXDEV
                else f"move failed: {exc.strerror or exc}"
            )
            result.failures.append({"relative_path": rel, "reason": reason})
            continue
        if src.exists() or not dst.exists():
            result.failures.append({"relative_path": rel, "reason": "the move could not be verified"})
            continue
        result.moved.append({"relative_path": rel, "source": str(src), "destination": str(dst)})

    if result.moved or result.failures:
        event = {
            "archived_at": now.isoformat(),
            "trigger": trigger,
            "source_checkout": str(source_root),
            "moved": result.moved,
            "failures": result.failures,
        }
        try:
            archive_dir.mkdir(parents=True, exist_ok=True)
            _append_manifest(manifest, label, event, stamp)
        except OSError as exc:
            result.failures.append({"relative_path": ARCHIVE_MANIFEST_NAME, "reason": f"could not write the manifest: {exc}"})
    result.ok = not result.failures
    return result


def archive_worktree_saved_runs(
    worktree_dir: Path,
    repo_root: Path,
    *,
    trigger: str,
    include_unignored: bool = False,
) -> RunArchiveResult:
    """Move every saved run out of ``worktree_dir`` before it is removed; ``ok`` False means keep the worktree."""
    primary = resolve_primary_checkout(repo_root)
    wt = worktree_dir.resolve()
    if wt == primary:
        return RunArchiveResult(ok=False, failures=[{"relative_path": ".", "reason": "refusing to treat the primary checkout as a removable worktree"}])
    archive_dir = (primary / RUN_ARCHIVE_REL).resolve()
    if archive_dir == wt or wt in archive_dir.parents:
        return RunArchiveResult(ok=False, failures=[{"relative_path": ".", "reason": f"the run archive {archive_dir} lies inside the worktree"}])
    runs, err = find_saved_runs(worktree_dir, include_unignored=include_unignored)
    if err:
        return RunArchiveResult(ok=False, failures=[{"relative_path": ".", "reason": err}])
    return archive_run_paths(worktree_dir, runs, primary_root=primary, label=checkout_label(worktree_dir, primary), trigger=trigger)


def format_archive_report(result: RunArchiveResult, worktree_dir: Path) -> list[str]:
    """Human-readable lines naming every moved run and every run that stayed."""
    lines = [f"📦 Archived saved run '{m['relative_path']}' -> {m['destination']}" for m in result.moved]
    if result.moved or result.failures:
        lines.append(f"   Run archive manifest: {result.manifest_path or 'not written'}")
    for f in result.failures:
        lines.append(f"❌ Could not archive '{f['relative_path']}' from {worktree_dir}: {f['reason']}")
    return lines
