#!/usr/bin/env python3
"""Agents Repository — 6-Pillar Storage, Worktree, and SQLite Hygiene Audit & Remediation Engine.

Implements the deterministic, fail-closed post-merge quick hygiene and on-demand wave
remediation workflow governed by `.agents/rules/sidecar-automation-routing.md` and
`.agents/skills/agents-governance-hygiene/SKILL.md` (`INV-REPO-SEPARATION-AGENTS-ONLY`).
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import sqlite3
import sys
import time
from pathlib import Path
from typing import Any, Sequence

sys.dont_write_bytecode = True

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from infrastructure.config.env_loader import get_env_str
from tools.lint_secrets import check_file_for_secrets
from tools.prune_merged_chat_worktrees import (
    SIDECAR_ACTIVE_LEASE_FILENAME,
    SIDECAR_LEASE_TTL_SECONDS,
    get_main_repo_root,
    get_merged_branches,
    has_active_sidecar_lease,
    is_worktree_clean,
    list_worktrees,
    prune_merged_worktrees,
)
from tools.validate_sidecar_separation import (
    DEFAULT_SIDECARS_ROOT,
    NEE_CANONICAL_ROOT,
    validate_sidecar_separation,
)
from tools.worktree_run_archive import (
    RUN_ARCHIVE_REL,
    archive_run_paths,
    checkout_label,
    resolve_primary_checkout,
)

WAL_BLOAT_THRESHOLD_MB: float = 32.0
ARTIFACT_SPRAWL_THRESHOLD_MB: float = 500.0
STALE_LOCK_AGE_SECONDS: float = 86400.0
MAX_RETAINED_FULL_RESUME_RUNS: int = 1
MAX_RETAINED_RUNTIME_TEST_RUNS: int = 1
SQLITE_MAGIC_HEADER: bytes = b"SQLite format 3\x00"
SQLITE_SUFFIXES: frozenset[str] = frozenset({".sqlite", ".sqlite3", ".db"})
EXEMPT_LOCK_NAMES: frozenset[str] = frozenset(
    {"uv.lock", "poetry.lock", "Cargo.lock", "package-lock.json", ".sidecar_active_run.lock", ".provisioning.lock"}
)
ATOMIC_PROJECTION_SQLITE_NAMES: frozenset[str] = frozenset({"augmented_skills_graph.sqlite"})
# ChromaDB owns its own journal mode and recreates cache/snapshot stores in DELETE mode on first use;
# integrity is still checked, and journal-mode exemption applies ONLY inside cache/chroma_snapshots dirs.
THIRD_PARTY_MANAGED_SQLITE_NAMES: frozenset[str] = frozenset({"chroma.sqlite3"})
THIRD_PARTY_SQLITE_CACHE_DIR_PARTS: frozenset[str] = frozenset({"cache", "chromadb", "chroma_snapshots"})
CANONICAL_SKILLS_GRAPH_REL_PATH: str = "resume_graph_engine/artifacts/apps_rg/fact_inventory/augmented_skills_graph.sqlite"
EXEMPT_PATH_PARTS: frozenset[str] = frozenset(
    {".git", ".worktrees", ".venv", "venv", "node_modules", "__pycache__"}
)
DB_SCAN_SUBDIRS: tuple[str, ...] = (
    "artifacts", ".codex", "data", "outreach_engine", "resume_engine", "resume_graph_engine",
    "apps_research", "apps_eval", "apps_model_telemetry", "infrastructure", "agents", "ops_scripts", "scripts", "tools",
)
DB_SKIP_DIRS: frozenset[str] = frozenset(
    {"models", "career_calls", "runs", ".git", ".worktrees", ".venv", "venv", "node_modules", "__pycache__"}
)


def _skip_run_archive(dirpath: str, dirnames: list[str], base: Path) -> list[str]:
    """Drop the saved-run archive from an os.walk: archived runs are kept as-is, never scanned or cleaned."""
    archive = str(base / RUN_ARCHIVE_REL)
    return [d for d in dirnames if os.path.join(dirpath, d) != archive]


def _storage_roots(repo_root: Path, *, include_primary_root: bool = False) -> list[Path]:
    """Return [repo_root], optionally including primary root when authorized."""
    root = repo_root.resolve()
    if not include_primary_root:
        return [root]
    primary = get_main_repo_root(root).resolve()
    return [root, primary] if (primary != root and primary.is_dir()) else [root]


def _dir_size_mb(path: Path) -> float:
    """Measure directory disk footprint in megabytes using fast os.walk traversal (skipping symlinks)."""
    if not path.exists() or path.is_symlink():
        return 0.0
    total = 0
    for dirpath, _dirnames, filenames in os.walk(path, followlinks=False):
        for fname in filenames:
            fp = os.path.join(dirpath, fname)
            try:
                if not os.path.islink(fp):
                    total += os.lstat(fp).st_size
            except OSError:
                continue
    return round(total / (1024 * 1024), 3)


def _is_sqlite_file(path: Path) -> bool:
    """Verify standard 16-byte SQLite3 file header."""
    try:
        if not path.is_file() or path.is_symlink():
            return False
        with path.open("rb") as fh:
            return fh.read(16) == SQLITE_MAGIC_HEADER
    except OSError:
        return False


def _discover_sqlite_dbs(repo_root: Path, *, include_primary_root: bool = False) -> list[Path]:
    """Locate repository SQLite/Chroma/vector state databases across scoped roots."""
    found: set[Path] = set()
    for base in _storage_roots(repo_root, include_primary_root=include_primary_root):
        try:
            for root_entry in base.iterdir():
                if root_entry.suffix.lower() in SQLITE_SUFFIXES and _is_sqlite_file(root_entry):
                    found.add(root_entry.resolve())
        except OSError:
            pass
        for rel_sub in DB_SCAN_SUBDIRS:
            scan_dir = base / rel_sub
            if not scan_dir.is_dir():
                continue
            for dirpath, dirnames, filenames in os.walk(scan_dir, followlinks=False):
                dirnames[:] = _skip_run_archive(dirpath, [d for d in dirnames if d not in DB_SKIP_DIRS], base)
                for fname in filenames:
                    if Path(fname).suffix.lower() in SQLITE_SUFFIXES:
                        candidate = Path(dirpath) / fname
                        if _is_sqlite_file(candidate):
                            found.add(candidate.resolve())
    return sorted(found)


def _format_rel_path(target: Path, roots: Sequence[Path]) -> str:
    resolved = target.resolve()
    for base in roots:
        try:
            return str(resolved.relative_to(base.resolve()))
        except ValueError:
            continue
    return str(resolved)


def inspect_sqlite_databases(repo_root: Path, *, include_primary_root: bool = False) -> list[dict[str, Any]]:
    """Run read-only PRAGMA integrity_check, journal_mode, and WAL/SHM size checks."""
    roots = _storage_roots(repo_root, include_primary_root=include_primary_root)
    reports: list[dict[str, Any]] = []
    for db_path in _discover_sqlite_dbs(repo_root, include_primary_root=include_primary_root):
        wal_path, shm_path = Path(str(db_path) + "-wal"), Path(str(db_path) + "-shm")
        wal_mb = round(wal_path.stat().st_size / (1024 * 1024), 3) if wal_path.exists() else 0.0
        shm_mb = round(shm_path.stat().st_size / (1024 * 1024), 3) if shm_path.exists() else 0.0
        size_mb = round(db_path.stat().st_size / (1024 * 1024), 3)
        sha256_before = hashlib.sha256(db_path.read_bytes()).hexdigest()
        try:
            conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True, timeout=10.0)
            integrity_row = conn.execute("PRAGMA integrity_check;").fetchone()
            jmode_row = conn.execute("PRAGMA journal_mode;").fetchone()
            conn.close()
            integrity = str(integrity_row[0]) if integrity_row else "unknown"
            jmode = str(jmode_row[0]).lower() if jmode_row else "unknown"
        except Exception as exc:  # guardian: allow-broad-exception -- database corruption or lock diagnostic fallback
            integrity, jmode = f"ERROR: {exc}", "unknown"

        rel_db = _format_rel_path(db_path, roots)
        is_shadow_skills_graph = (
            db_path.name in ATOMIC_PROJECTION_SQLITE_NAMES
            and Path(rel_db).as_posix() != CANONICAL_SKILLS_GRAPH_REL_PATH
        )
        reports.append({
            "db": rel_db, "size_mb": size_mb, "integrity": integrity,
            "journal_mode": jmode, "wal_mb": wal_mb, "shm_mb": shm_mb,
            "wal_bloat": wal_mb > WAL_BLOAT_THRESHOLD_MB or shm_mb > WAL_BLOAT_THRESHOLD_MB,
            "shadow_skills_graph_db": is_shadow_skills_graph,
            "sha256": sha256_before,
        })
    return reports


def prune_shadow_skills_graph_dbs(repo_root: Path, *, include_primary_root: bool = False) -> list[str]:
    """Remove non-canonical shadow copies of augmented_skills_graph.sqlite outside resume_graph_engine."""
    roots = _storage_roots(repo_root, include_primary_root=include_primary_root)
    removed: list[str] = []
    for db_path in _discover_sqlite_dbs(repo_root, include_primary_root=include_primary_root):
        if db_path.name not in ATOMIC_PROJECTION_SQLITE_NAMES:
            continue
        rel_db = _format_rel_path(db_path, roots)
        if Path(rel_db).as_posix() == CANONICAL_SKILLS_GRAPH_REL_PATH:
            continue
        for target in (db_path, Path(str(db_path) + "-wal"), Path(str(db_path) + "-shm")):
            if target.is_file() and not target.is_symlink():
                try:
                    target.unlink()
                except OSError:  # guardian: allow-silent-swallow -- best-effort shadow db unlink
                    pass
        if not db_path.exists():
            removed.append(rel_db)
    return removed


def remediate_sqlite_wal(repo_root: Path, *, include_primary_root: bool = False) -> list[dict[str, Any]]:
    """Enforce DELETE mode on atomic graph projections and WAL/TRUNCATE on other SQLite DBs."""
    roots = _storage_roots(repo_root, include_primary_root=include_primary_root)
    results: list[dict[str, Any]] = []
    for db_path in _discover_sqlite_dbs(repo_root, include_primary_root=include_primary_root):
        pre_sha = hashlib.sha256(db_path.read_bytes()).hexdigest()
        conn = sqlite3.connect(str(db_path), timeout=30.0)
        pre_mode_row = conn.execute("PRAGMA journal_mode;").fetchone()
        pre_mode = str(pre_mode_row[0]).lower() if pre_mode_row else "unknown"
        target_delete = db_path.name in ATOMIC_PROJECTION_SQLITE_NAMES
        if target_delete:
            chk_row = conn.execute("PRAGMA wal_checkpoint(TRUNCATE);").fetchone()
            post_mode_row = conn.execute("PRAGMA journal_mode=DELETE;").fetchone()
        else:
            post_mode_row = conn.execute("PRAGMA journal_mode=WAL;").fetchone()
            chk_row = conn.execute("PRAGMA wal_checkpoint(TRUNCATE);").fetchone()
        post_mode = str(post_mode_row[0]).lower() if post_mode_row else "unknown"
        integ_row = conn.execute("PRAGMA integrity_check;").fetchone()
        conn.close()
        if target_delete:
            for sp in (Path(str(db_path) + "-wal"), Path(str(db_path) + "-shm")):
                if sp.is_file() and not sp.is_symlink():
                    try:
                        sp.unlink()
                    except OSError:  # guardian: allow-silent-swallow -- best-effort sidecar unlink
                        pass
        wal_path = Path(str(db_path) + "-wal")
        wal_mb = round(wal_path.stat().st_size / (1024 * 1024), 3) if wal_path.exists() else 0.0
        results.append({
            "db": _format_rel_path(db_path, roots), "pre_journal_mode": pre_mode, "post_journal_mode": post_mode,
            "checkpoint_result": list(chk_row) if chk_row else [],
            "integrity": str(integ_row[0]) if integ_row else "unknown", "wal_mb": wal_mb,
            "pre_sha256": pre_sha, "post_sha256": hashlib.sha256(db_path.read_bytes()).hexdigest(),
        })
    return results


def _find_protected_full_resume_runs(runtime_proofs_dir: Path) -> set[str]:
    """Identify full_resume_* directories referenced by top-level section pointer files."""
    protected: set[str] = set()
    if not runtime_proofs_dir.is_dir():
        return protected
    for item in runtime_proofs_dir.iterdir():
        if item.name.startswith("full_resume_") or not item.is_dir():
            continue
        for jf in item.rglob("*.json"):
            try:
                for match in re.finditer(r"full_resume_[a-zA-Z0-9_]+", jf.read_text(encoding="utf-8", errors="ignore")):
                    protected.add(match.group(0))
            except OSError:
                continue
    return protected


def inspect_and_remediate_ephemeral_bloat(
    primary: Path,
    *,
    remediate: bool = False,
    max_retained_full_resume: int = MAX_RETAINED_FULL_RESUME_RUNS,
    max_retained_runtime_tests: int = MAX_RETAINED_RUNTIME_TEST_RUNS,
) -> dict[str, Any]:
    """Audit and optionally remediate duplicate model weights, unretained runtime_proofs, .runtime/tests, and __pycache__.

    Remediation moves unretained runs into the saved-run archive (tools/worktree_run_archive.py) instead
    of deleting them; a run that cannot be moved stays where it is and is still reported as unretained.
    """
    reclaimed_mb = 0.0
    deduplicated_models = False
    pruned_pycache_count = 0

    canon_models, dup_models = primary / "artifacts" / "models", primary / "resume_graph_engine" / "artifacts" / "models"
    duplicate_models_mb = 0.0
    if dup_models.exists() and not dup_models.is_symlink() and canon_models.is_dir():
        canon_files = {str(p.relative_to(canon_models)): p.stat().st_size for p in canon_models.rglob("*") if p.is_file() and not p.is_symlink()}
        dup_files = {str(p.relative_to(dup_models)): p.stat().st_size for p in dup_models.rglob("*") if p.is_file() and not p.is_symlink()}
        if canon_files and canon_files == dup_files:
            dup_mb = _dir_size_mb(dup_models)
            if remediate:
                shutil.rmtree(dup_models)
                dup_models.symlink_to("../../artifacts/models")
                reclaimed_mb += dup_mb
                deduplicated_models = True
            else:
                duplicate_models_mb = dup_mb

    rp_dir = primary / "resume_graph_engine" / "artifacts" / "apps_rg" / "runtime_proofs"
    protected_runs = _find_protected_full_resume_runs(rp_dir)
    all_full_runs: list[tuple[float, float, Path]] = []
    if rp_dir.is_dir():
        for child in rp_dir.iterdir():
            if child.is_dir() and not child.is_symlink() and child.name.startswith("full_resume_"):
                try:
                    mtime = child.stat().st_mtime
                except OSError:
                    mtime = 0.0
                all_full_runs.append((mtime, _dir_size_mb(child), child))

    non_empty_sorted = sorted([r for r in all_full_runs if r[1] > 0.1], key=lambda x: x[0], reverse=True)
    retained_names = set(protected_runs) | {r[2].name for r in non_empty_sorted[:max_retained_full_resume]}
    unretained_full_runs = [(sz_mb, r_path) for _mtime, sz_mb, r_path in all_full_runs if r_path.name not in retained_names]

    def _collect_unretained(rel_dirs: Sequence[str], keep: int) -> list[tuple[float, Path]]:
        runs: list[tuple[float, float, Path]] = []
        for rel in rel_dirs:
            d = primary / rel
            if d.is_dir():
                for ch in d.iterdir():
                    if ch.is_dir() and not ch.is_symlink():
                        runs.append((ch.stat().st_mtime if ch.exists() else 0.0, _dir_size_mb(ch), ch))
        runs.sort(key=lambda x: x[0], reverse=True)
        keep_names = {r[2].name for r in runs[:keep]}
        return [(sz, rp) for _mt, sz, rp in runs if rp.name not in keep_names]

    unretained_test_runs = _collect_unretained(("resume_graph_engine/.runtime/tests",), max_retained_runtime_tests)
    unretained_outreach_runs = _collect_unretained(
        ("outreach_engine/runs", "outreach_engine/.runtime/tests"), max_retained_runtime_tests
    )

    archived_run_moves: list[dict[str, str]] = []
    run_archive_failures: list[dict[str, str]] = []
    if remediate:
        to_archive = [rp for _sz, rp in (*unretained_full_runs, *unretained_test_runs, *unretained_outreach_runs)]
        if to_archive:
            primary_checkout = resolve_primary_checkout(primary)
            archive = archive_run_paths(
                primary,
                [rp.relative_to(primary).as_posix() for rp in to_archive],
                primary_root=primary_checkout,
                label=checkout_label(primary, primary_checkout),
                trigger="storage_hygiene_remediation",
            )
            archived_run_moves, run_archive_failures = list(archive.moved), list(archive.failures)
    archived_rel = {m["relative_path"] for m in archived_run_moves}

    def _split_archived(runs: Sequence[tuple[float, Path]]) -> tuple[float, int, list[str]]:
        unret_mb, unret_cnt, archived_names = 0.0, 0, []
        for sz, rp in runs:
            if rp.relative_to(primary).as_posix() in archived_rel:
                archived_names.append(rp.name)
            else:
                unret_mb += sz
                unret_cnt += 1
        return unret_mb, unret_cnt, archived_names

    unretained_runtime_proofs_mb, unretained_full_resume_count, pruned_full_resume_runs = _split_archived(unretained_full_runs)
    unretained_runtime_tests_mb, unretained_runtime_tests_count, pruned_runtime_test_runs = _split_archived(unretained_test_runs)
    unretained_outreach_runs_mb, unretained_outreach_runs_count, pruned_outreach_runs = _split_archived(unretained_outreach_runs)

    pycache_dirs: list[Path] = []
    pycache_mb = 0.0
    skip_top = {".git", ".venv", "venv", "node_modules", ".worktrees"}
    for dirpath, dirnames, _filenames in os.walk(primary, followlinks=False):
        dirnames[:] = _skip_run_archive(dirpath, [d for d in dirnames if d not in skip_top], primary)
        if os.path.basename(dirpath) == "__pycache__":
            p_dir = Path(dirpath)
            sz_mb = _dir_size_mb(p_dir)
            if remediate:
                shutil.rmtree(p_dir, ignore_errors=True)
                reclaimed_mb += sz_mb
                pruned_pycache_count += 1
            else:
                pycache_dirs.append(p_dir)
                pycache_mb += sz_mb

    unretained_temp_triage_count = 0
    pruned_temp_triage_count = 0
    triage_root = primary / "data" / "eval" / "triage"
    if triage_root.is_dir() and not triage_root.is_symlink():
        for pkt_fp in sorted(triage_root.rglob("*.json")):
            if not pkt_fp.is_file() or pkt_fp.is_symlink():
                continue
            try:
                pkt_doc = json.loads(pkt_fp.read_text(encoding="utf-8"))
            except (OSError, UnicodeDecodeError, json.JSONDecodeError):
                continue
            run_id_str = str(pkt_doc.get("run_id") or "").strip().lower()
            if run_id_str.startswith(("tmp", "pytest")):
                sz_mb = round(pkt_fp.stat().st_size / (1024 * 1024), 3)
                if remediate:
                    try:
                        pkt_fp.unlink()
                        reclaimed_mb += sz_mb
                        pruned_temp_triage_count += 1
                    except OSError:  # guardian: allow-silent-swallow -- best-effort temp triage cleanup
                        pass
                else:
                    unretained_temp_triage_count += 1
        if remediate:
            for dirpath, _dirnames, _filenames in os.walk(triage_root, topdown=False, followlinks=False):
                d_path = Path(dirpath)
                try:
                    if not any(d_path.iterdir()):
                        d_path.rmdir()
                except OSError:  # guardian: allow-silent-swallow -- keep non-empty triage directories
                    pass

    return {
        "duplicate_models_mb": round(duplicate_models_mb, 3), "deduplicated_models": deduplicated_models,
        "unretained_runtime_proofs_mb": round(unretained_runtime_proofs_mb, 3),
        "unretained_full_resume_count": unretained_full_resume_count,
        "retained_full_resume_runs": sorted(retained_names), "pruned_full_resume_count": len(pruned_full_resume_runs),
        "unretained_runtime_tests_mb": round(unretained_runtime_tests_mb, 3),
        "unretained_runtime_tests_count": unretained_runtime_tests_count, "pruned_runtime_test_count": len(pruned_runtime_test_runs),
        "unretained_outreach_runs_mb": round(unretained_outreach_runs_mb, 3),
        "unretained_outreach_runs_count": unretained_outreach_runs_count, "pruned_outreach_run_count": len(pruned_outreach_runs),
        "unretained_temp_triage_count": unretained_temp_triage_count,
        "pruned_temp_triage_count": pruned_temp_triage_count,
        "pycache_dir_count": len(pycache_dirs), "pycache_mb": round(pycache_mb, 3),
        "pruned_pycache_count": pruned_pycache_count, "reclaimed_mb": round(reclaimed_mb, 3),
        "archived_runs": archived_run_moves, "run_archive_failures": run_archive_failures,
    }


def scan_stale_locks_and_temps(
    repo_root: Path, max_age_seconds: float = STALE_LOCK_AGE_SECONDS, *, include_primary_root: bool = False
) -> list[str]:
    """Identify orphaned .lock or .tmp files older than max_age_seconds across scoped roots."""
    now = time.time()
    cutoff, lease_cutoff = now - max_age_seconds, now - max(max_age_seconds, SIDECAR_LEASE_TTL_SECONDS)
    stale: set[str] = set()
    skip_walk = set(EXEMPT_PATH_PARTS) | {"models", "career_calls", "runs"}

    for base in _storage_roots(repo_root, include_primary_root=include_primary_root):
        wt_root = base / ".worktrees"
        if wt_root.is_dir():
            for wt_child in sorted(wt_root.iterdir()):
                if not wt_child.is_dir() or wt_child.is_symlink():
                    continue
                lease_fp = wt_child / SIDECAR_ACTIVE_LEASE_FILENAME
                if lease_fp.is_file() and not lease_fp.is_symlink() and not has_active_sidecar_lease(wt_child, now_ts=now):
                    try:
                        if lease_fp.stat().st_mtime < lease_cutoff:
                            stale.add(str(lease_fp.relative_to(base)))
                    except OSError:
                        pass
        root_lease = base / SIDECAR_ACTIVE_LEASE_FILENAME
        if root_lease.is_file() and not root_lease.is_symlink() and not has_active_sidecar_lease(base, now_ts=now):
            try:
                if root_lease.stat().st_mtime < lease_cutoff:
                    stale.add(str(root_lease.relative_to(base)))
            except OSError:
                pass
        for dirpath, dirnames, filenames in os.walk(base, followlinks=False):
            dirnames[:] = _skip_run_archive(dirpath, [d for d in dirnames if d not in skip_walk], base)
            for fname in filenames:
                if (fname.endswith(".lock") or fname.endswith(".tmp")) and fname not in EXEMPT_LOCK_NAMES:
                    fp = Path(dirpath) / fname
                    if fp.is_file() and not fp.is_symlink():
                        try:
                            if fp.stat().st_mtime < cutoff:
                                stale.add(str(fp.relative_to(base)))
                        except OSError:
                            continue
        teamwork_dir = base / ".agents" / "teamwork"
        if teamwork_dir.is_dir() and not teamwork_dir.is_symlink():
            for fp in sorted(teamwork_dir.rglob("*")):
                if fp.is_file() and not fp.is_symlink():
                    try:
                        if fp.stat().st_mtime < cutoff:
                            stale.add(str(fp.relative_to(base)))
                    except OSError:
                        continue
    return sorted(stale)


def scan_scratch_violations(repo_root: Path, *, include_primary_root: bool = False) -> list[str]:
    """Scan scratch/ for secret credentials and cross-repository path leaks."""
    violations: list[str] = []
    for base in _storage_roots(repo_root, include_primary_root=include_primary_root):
        scratch_dir = base / "scratch"
        if not scratch_dir.is_dir():
            continue
        for fp in sorted(scratch_dir.rglob("*")):
            if not fp.is_file() or fp.is_symlink():
                continue
            rel_name = str(fp.relative_to(base))
            if check_file_for_secrets(fp, base, explicitly_targeted=True):
                violations.append(rel_name)
                continue
            try:
                content = fp.read_text(encoding="utf-8", errors="ignore")
                if NEE_CANONICAL_ROOT in content or "env_di" in content:
                    violations.append(rel_name)
            except OSError:
                continue
    return sorted(set(violations))


def collect_storage_inventory(repo_root: Path, *, include_primary_root: bool = False) -> dict[str, float]:
    """Measure storage inventory across engines, caches, data roots, worktrees, plans, reports, and scratch."""
    primary = _storage_roots(repo_root, include_primary_root=include_primary_root)[-1]
    tracked_dirs = {
        "models_mb": primary / "artifacts" / "models", "career_calls_mb": primary / "artifacts" / "career_calls",
        "outreach_engine_mb": primary / "outreach_engine", "resume_engine_mb": primary / "resume_engine",
        "resume_graph_artifacts_mb": primary / "resume_graph_engine" / "artifacts",
        "resume_graph_runtime_mb": primary / "resume_graph_engine" / ".runtime",
        "resume_graph_data_mb": primary / "resume_graph_engine" / "data", "apps_research_mb": primary / "apps_research",
        "apps_eval_mb": primary / "apps_eval", "apps_model_telemetry_mb": primary / "apps_model_telemetry",
        "data_mb": primary / "data", "worktrees_mb": primary / ".worktrees", "reports_mb": primary / "reports",
        "plans_mb": primary / "plans", "scratch_mb": primary / "scratch",
        "run_archive_mb": primary / RUN_ARCHIVE_REL,
    }
    inventory = {key: _dir_size_mb(path) for key, path in tracked_dirs.items()}
    inventory["total_inventory_mb"] = round(sum(inventory.values()), 3)
    return inventory


def _scan_and_prune_zombie_chat_shells(
    root: Path,
    primary: Path,
    worktrees: Sequence[dict[str, Any]],
    *,
    remediate: bool = False,
) -> list[str]:
    """Detect (and optionally prune) orphaned non-git shell dirs under ~/.gemini/antigravity/worktrees/agents."""
    if primary != get_main_repo_root(REPO_ROOT).resolve():
        return []
    ext_base = Path.home() / ".gemini" / "antigravity" / "worktrees" / "agents"
    if not ext_base.is_dir():
        return []
    registered = {wt["path"].resolve() for wt in worktrees if isinstance(wt.get("path"), Path)}
    try:
        cwd_res = Path.cwd().resolve()
    except OSError:
        cwd_res = root
    protected = {root, cwd_res, *cwd_res.parents}
    for env_key in ("PWD", "OLDPWD"):
        raw_env = get_env_str(env_key, "").strip()
        if raw_env:
            try:
                ep = Path(raw_env).resolve()
                protected.update({ep, *ep.parents})
            except OSError:
                pass
    orphans: list[str] = []
    for child in sorted(ext_base.iterdir()):
        if not child.is_dir() or child.is_symlink():
            continue
        cres = child.resolve()
        if (
            cres in registered
            or cres in protected
            or (child / ".git").exists()
            or (child / ".agents" / "tools").is_symlink()
            or (child / "scripts").is_symlink()
            or has_active_sidecar_lease(child)
        ):
            continue
        if remediate:
            shutil.rmtree(child, ignore_errors=True)
        if child.exists():
            orphans.append(str(child))
    return orphans


CLAUDE_APP_WORKTREES_REL = Path(".claude") / "worktrees"


def is_claude_app_session_worktree(wt_path: Path, primary_root: Path) -> bool:
    """True for worktrees under `<primary repo>/.claude/worktrees/`, which the Claude app creates and removes.

    A Claude desktop session starts its worktree on a fresh branch at main, so the branch reads as merged
    from birth while the session is live and clean. pr_governance teardown does not own these worktrees,
    so their branches are not drift findings. Feature worktrees under `.worktrees/` stay unprotected.
    """
    app_root = primary_root / CLAUDE_APP_WORKTREES_REL
    for base in {app_root, app_root.resolve()}:
        try:
            rel = wt_path.resolve().relative_to(base)
        except ValueError:
            continue
        if rel.parts:
            return True
    return False


def run_six_pillar_hygiene_audit(
    *,
    repo_root: Path = REPO_ROOT,
    sidecars_root: Path = DEFAULT_SIDECARS_ROOT,
    remediate: bool = False,
    include_primary_root: bool = False,
) -> dict[str, Any]:
    """Execute the 6-pillar storage, worktree, and SQLite hygiene audit (and optional remediation)."""
    root = repo_root.resolve()
    roots = _storage_roots(root, include_primary_root=include_primary_root)
    primary = get_main_repo_root(root).resolve()
    bloat_root = primary if include_primary_root else root

    prune_merged_worktrees(repo_root=root, target_ref="main", delete_merged=remediate, active_cwd=root)
    worktrees = list_worktrees(root)
    orphaned_chat_shells = _scan_and_prune_zombie_chat_shells(
        root, primary, worktrees, remediate=(remediate and (include_primary_root or root == primary))
    )
    protected_active_branches: set[str] = {
        str(wt["branch"])
        for wt in worktrees
        if wt.get("branch")
        and isinstance(wt.get("path"), Path)
        and (
            wt["path"].resolve() == root
            or has_active_sidecar_lease(wt["path"])
            or not is_worktree_clean(wt["path"])
            or is_claude_app_session_worktree(wt["path"], primary)
        )
    }

    merged_branches = sorted(b for b in get_merged_branches(root, target_ref="main") if b not in protected_active_branches)
    active_worktree_branches = sorted(protected_active_branches)
    prunable_worktrees = [str(wt["path"]) for wt in worktrees if wt.get("prunable")]

    removed_shadow_skills_graph_dbs = prune_shadow_skills_graph_dbs(root, include_primary_root=include_primary_root) if remediate else []
    sqlite_remediation = remediate_sqlite_wal(root, include_primary_root=include_primary_root) if remediate else []
    db_reports = inspect_sqlite_databases(root, include_primary_root=include_primary_root)
    shadow_skills_graph_dbs = [d["db"] for d in db_reports if d.get("shadow_skills_graph_db")]
    ephemeral_bloat = inspect_and_remediate_ephemeral_bloat(bloat_root, remediate=remediate)

    sidecar_runs_mb = _dir_size_mb(bloat_root / "artifacts" / "sidecar_runs")
    playwright_mb = _dir_size_mb(bloat_root / "artifacts" / "mcp" / "playwright")
    pytest_cache_mb = round(
        sum(_dir_size_mb(bloat_root / rel) for rel in (".pytest_cache", "outreach_engine/.pytest_cache", "resume_graph_engine/.pytest_cache", "apps_eval/.pytest_cache")),
        3,
    )
    total_sprawl_mb = round(
        sidecar_runs_mb + playwright_mb + pytest_cache_mb + ephemeral_bloat["duplicate_models_mb"]
        + ephemeral_bloat["unretained_runtime_proofs_mb"] + ephemeral_bloat["unretained_runtime_tests_mb"]
        + ephemeral_bloat["unretained_outreach_runs_mb"] + ephemeral_bloat["pycache_mb"],
        3,
    )
    storage_inventory = collect_storage_inventory(root, include_primary_root=include_primary_root)

    stale_files = scan_stale_locks_and_temps(root, include_primary_root=include_primary_root)
    scratch_violations = scan_scratch_violations(root, include_primary_root=include_primary_root)
    if remediate and (stale_files or scratch_violations):
        for rel_file in list(stale_files) + list(scratch_violations):
            for base in roots:
                target = base / rel_file
                if target.is_file() and not target.is_symlink():
                    target.unlink()
        for base in roots:
            tw_root = base / ".agents" / "teamwork"
            if tw_root.is_dir() and not tw_root.is_symlink():
                for dirpath, _dirnames, _filenames in os.walk(tw_root, topdown=False, followlinks=False):
                    d_path = Path(dirpath)
                    try:
                        if not any(d_path.iterdir()):
                            d_path.rmdir()
                    except OSError:  # guardian: allow-silent-swallow -- keep non-empty teamwork directories
                        pass
        stale_files = scan_stale_locks_and_temps(root, include_primary_root=include_primary_root)
        scratch_violations = scan_scratch_violations(root, include_primary_root=include_primary_root)

    separation = validate_sidecar_separation(repo_root=root, sidecars_root=sidecars_root)
    has_bloat_findings = (
        total_sprawl_mb > ARTIFACT_SPRAWL_THRESHOLD_MB
        or ephemeral_bloat["duplicate_models_mb"] > 0.0
        or ephemeral_bloat["unretained_full_resume_count"] > 0
        or ephemeral_bloat["unretained_runtime_tests_count"] > 0
        or ephemeral_bloat["unretained_outreach_runs_count"] > 0
        or ephemeral_bloat["unretained_temp_triage_count"] > 0
        or ephemeral_bloat["pycache_dir_count"] > 0
        or pytest_cache_mb > 50.0
    )

    pillar_status = {
        "pillar_1_worktree_branch_drift": "PASS" if (not prunable_worktrees and not merged_branches and not orphaned_chat_shells) else "FINDINGS",
        "pillar_2_sqlite_integrity_wal": "PASS" if (
            not shadow_skills_graph_dbs
            and all(
                d["integrity"] == "ok"
                and (
                    (
                        Path(d["db"]).name in THIRD_PARTY_MANAGED_SQLITE_NAMES
                        and bool(set(Path(d["db"]).parts) & THIRD_PARTY_SQLITE_CACHE_DIR_PARTS)
                    )
                    or d["journal_mode"] == ("delete" if Path(d["db"]).name in ATOMIC_PROJECTION_SQLITE_NAMES else "wal")
                )
                for d in db_reports
            )
        ) else "FINDINGS",
        "pillar_3_wal_shm_bloat": "PASS" if not any(d["wal_bloat"] for d in db_reports) else "FINDINGS",
        "pillar_4_artifact_sprawl": "PASS" if not has_bloat_findings else "FINDINGS",
        "pillar_5_stale_locks_temps": "PASS" if (not stale_files and not scratch_violations) else "FINDINGS",
        "pillar_6_sidecar_isolation": "PASS" if (separation["is_clean"] and not scratch_violations) else "FAIL",
    }

    overall_clean = all(v == "PASS" for v in pillar_status.values())
    return {
        "status": "PASS" if overall_clean else "FINDINGS", "is_clean": overall_clean,
        "repo_root": str(root), "remediated": remediate, "pillar_status": pillar_status,
        "worktree_prunable_count": len(prunable_worktrees), "orphaned_chat_shells": orphaned_chat_shells,
        "merged_branches": merged_branches, "active_worktree_branches": active_worktree_branches,
        "db_count": len(db_reports), "dbs": db_reports,
        "shadow_skills_graph_dbs": shadow_skills_graph_dbs,
        "removed_shadow_skills_graph_dbs": removed_shadow_skills_graph_dbs,
        "sqlite_remediation": sqlite_remediation,
        "sprawl": {
            "sidecar_runs_mb": sidecar_runs_mb, "playwright_mb": playwright_mb, "pytest_cache_mb": pytest_cache_mb,
            **ephemeral_bloat, "total_mb": total_sprawl_mb, "threshold_mb": ARTIFACT_SPRAWL_THRESHOLD_MB,
        },
        "storage_inventory": storage_inventory, "stale_files": stale_files,
        "scratch_violations": scratch_violations, "sidecar_separation": separation,
    }


def run_post_merge_quick_hygiene(repo_root: Path = REPO_ROOT) -> dict[str, Any]:
    """Fast (<1s) post-merge hygiene: checkpoint bloated WAL sidecars, prune __pycache__, and unlink stale >24h .lock/.tmp files."""
    root = repo_root.resolve()
    checkpointed: list[str] = []
    for db_path in _discover_sqlite_dbs(root, include_primary_root=False):
        wal_path = Path(str(db_path) + "-wal")
        shm_path = Path(str(db_path) + "-shm")
        wal_mb = round(wal_path.stat().st_size / (1024 * 1024), 3) if wal_path.exists() else 0.0
        shm_mb = round(shm_path.stat().st_size / (1024 * 1024), 3) if shm_path.exists() else 0.0
        if wal_mb > WAL_BLOAT_THRESHOLD_MB or shm_mb > WAL_BLOAT_THRESHOLD_MB:
            try:
                conn = sqlite3.connect(str(db_path), timeout=5.0)
                conn.execute("PRAGMA wal_checkpoint(TRUNCATE);")
                conn.close()
                checkpointed.append(str(db_path.relative_to(root)))
            except (OSError, sqlite3.Error):  # guardian: allow-silent-swallow -- best-effort post-merge WAL checkpoint
                pass

    stale_files = scan_stale_locks_and_temps(root, include_primary_root=False)
    removed_stale: list[str] = []
    for rel_file in stale_files:
        target = root / rel_file
        if target.is_file() and not target.is_symlink():
            try:
                target.unlink()
                removed_stale.append(rel_file)
            except OSError:  # guardian: allow-silent-swallow -- best-effort stale lock unlink
                pass
    tw_root = root / ".agents" / "teamwork"
    if tw_root.is_dir() and not tw_root.is_symlink():
        for dirpath, _dirnames, _filenames in os.walk(tw_root, topdown=False, followlinks=False):
            d_path = Path(dirpath)
            try:
                if not any(d_path.iterdir()):
                    d_path.rmdir()
            except OSError:  # guardian: allow-silent-swallow -- keep non-empty teamwork directories
                pass

    triage_root = root / "data" / "eval" / "triage"
    if triage_root.is_dir() and not triage_root.is_symlink():
        for pkt_fp in sorted(triage_root.rglob("*.json")):
            if not pkt_fp.is_file() or pkt_fp.is_symlink():
                continue
            try:
                pkt_doc = json.loads(pkt_fp.read_text(encoding="utf-8"))
                if str(pkt_doc.get("run_id") or "").strip().lower().startswith(("tmp", "pytest")):
                    pkt_fp.unlink()
            except (OSError, UnicodeDecodeError, json.JSONDecodeError):  # guardian: allow-silent-swallow -- best-effort temp triage cleanup
                pass
        for dirpath, _dirnames, _filenames in os.walk(triage_root, topdown=False, followlinks=False):
            d_path = Path(dirpath)
            try:
                if not any(d_path.iterdir()):
                    d_path.rmdir()
            except OSError:  # guardian: allow-silent-swallow -- keep non-empty triage directories
                pass

    pruned_pycache_count = 0
    skip_top = {".git", ".venv", "venv", "node_modules", ".worktrees"}
    for dirpath, dirnames, _filenames in os.walk(root, followlinks=False):
        dirnames[:] = _skip_run_archive(dirpath, [d for d in dirnames if d not in skip_top], root)
        if os.path.basename(dirpath) == "__pycache__":
            shutil.rmtree(dirpath, ignore_errors=True)
            dirnames[:] = []
            pruned_pycache_count += 1

    return {
        "status": "PASS",
        "is_clean": True,
        "checkpointed_bloated_wals": checkpointed,
        "removed_stale_files": removed_stale,
        "pruned_pycache_count": pruned_pycache_count,
    }


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run 6-pillar storage, worktree, and SQLite hygiene audit.")
    parser.add_argument("--repo-root", type=Path, default=REPO_ROOT, help="Repository root path")
    parser.add_argument("--sidecars-root", type=Path, default=DEFAULT_SIDECARS_ROOT, help="Global sidecars root")
    parser.add_argument("--remediate", action="store_true", help="Execute bounded WAL, bloat, and worktree remediation")
    parser.add_argument("--post-merge-quick", action="store_true", help="Fast post-merge bloated WAL checkpoint and stale lock cleanup")
    parser.add_argument("--include-primary-root", action="store_true", help="Also scan/remediate primary repo root when run from a worktree")
    parser.add_argument("--output", type=Path, default=None, help="Optional JSON output file path")
    parser.add_argument("--json", action="store_true", help="Print JSON report to stdout")
    args = parser.parse_args(argv)

    if args.post_merge_quick:
        quick_res = run_post_merge_quick_hygiene(repo_root=args.repo_root)
        if args.json:
            print(json.dumps(quick_res, indent=2))
        else:
            print(
                f"[PASS] Post-merge quick hygiene (checkpointed={len(quick_res['checkpointed_bloated_wals'])}, "
                f"removed_stale={len(quick_res['removed_stale_files'])})"
            )
        return 0

    report = run_six_pillar_hygiene_audit(
        repo_root=args.repo_root,
        sidecars_root=args.sidecars_root,
        remediate=args.remediate,
        include_primary_root=args.include_primary_root,
    )
    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    if args.json:
        print(json.dumps(report, indent=2))
    else:
        print(f"[{report['status']}] 6-Pillar Storage & Worktree Hygiene Audit (db_count={report['db_count']})")
    return 0 if report["is_clean"] else 1


if __name__ == "__main__":
    from tools.bounded_execution import install_stack_dump_handler  # R-TRIAGE: SIGUSR1 dumps all stacks

    install_stack_dump_handler()
    sys.exit(main())
