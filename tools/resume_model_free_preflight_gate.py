#!/usr/bin/env python3
"""Tier 2 readiness stage 13: the resume model-free preflight.

Applies when the branch changes ``resume_graph_engine/`` or ``resume_engine/`` (or with ``--all``).
It replays every deterministic stage of a resume run (plans, allocation, narrative derivation, lane
slicing and authority projection, competencies layout, prompt compile, X2) against the newest
finished saved runs with zero model calls, and fails on any FAIL row
(``ops_scripts/resume_model_free_preflight.py``).

Saved runs come from ``APPS_RG_PREFLIGHT_RUN_DIRS`` (``os.pathsep``-separated) or, when unset, from
the discovery globs below, resolved against the main checkout (saved runs are untracked, so a
worktree finds them through the shared git directory). A discovered run counts only when it
finished (``APPS_RG_MANDATORY_RUN_OUTPUT.json``), kept its allocation bundle, and was authorized live
(``result_summary.outcome_authorized``): its recorded picks and saved drafts are then a known-good
reference, so a FAIL means today's code broke something. A run that failed live still fails on its
own saved outputs whatever the code does, so it is replayed only when named in
``APPS_RG_PREFLIGHT_RUN_DIRS`` for diagnosis. When the stage applies and no saved run is found it
fails closed: it never passes on nothing.
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Sequence

_REPO_ROOT = Path(__file__).resolve().parent.parent
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

APPLIES_TO_PREFIXES: tuple[str, ...] = ("resume_graph_engine/", "resume_engine/")
RUN_DIRS_ENV = "APPS_RG_PREFLIGHT_RUN_DIRS"
DISCOVERY_GLOBS: tuple[str, ...] = (
    "resume_graph_engine/artifacts/apps_rg/runtime_proofs/full_resume_*",
    "artifacts/archives/saved_runs/*/resume_graph_engine/artifacts/apps_rg/runtime_proofs/full_resume_*",
)
REQUIRED_MARKERS: tuple[str, ...] = (
    "APPS_RG_MANDATORY_RUN_OUTPUT.json",
    "modular_r4/resume_graph_allocation/resume_graph_allocation_plan.json",
)
MAX_RUNS = 4
PREFLIGHT_TIMEOUT_S = 270
EXIT_NO_SAVED_RUNS = 3


def changed_paths(repo_root: Path) -> list[str]:
    from tools.change_lane_classifier import collect_git_changed_paths

    paths, _ = collect_git_changed_paths(repo_root, staged=False, base_ref="main")
    return paths


def applies(paths: Sequence[str]) -> bool:
    return any(str(path).replace("\\", "/").startswith(APPLIES_TO_PREFIXES) for path in paths)


def main_checkout_root(repo_root: Path) -> Path:
    """The checkout that owns the shared git directory (a worktree's saved runs live there)."""
    proc = subprocess.run(
        ["git", "rev-parse", "--path-format=absolute", "--git-common-dir"],
        cwd=repo_root,
        capture_output=True,
        text=True,
        shell=False,
        timeout=15,
    )
    common = Path(proc.stdout.strip()) if proc.returncode == 0 and proc.stdout.strip() else None
    return common.parent if common is not None and common.name == ".git" else repo_root


def finished_run(path: Path) -> bool:
    return path.is_dir() and all((path / marker).is_file() for marker in REQUIRED_MARKERS)


def authorized_run(path: Path) -> bool:
    """True when the run's résumé was authorized live, so its saved outputs are a known-good reference."""
    try:
        output = json.loads((path / REQUIRED_MARKERS[0]).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    summary = output.get("result_summary") if isinstance(output, dict) else None
    return isinstance(summary, dict) and summary.get("outcome_authorized") is True


def discover_run_dirs(repo_root: Path, *, limit: int = MAX_RUNS) -> tuple[list[Path], str]:
    configured = [part for part in os.environ.get(RUN_DIRS_ENV, "").split(os.pathsep) if part.strip()]
    if configured:
        runs = [Path(part).expanduser() for part in configured]
        return runs, f"${RUN_DIRS_ENV}"
    roots = list(dict.fromkeys([main_checkout_root(repo_root), repo_root]))
    found: dict[Path, float] = {}
    for root in roots:
        for pattern in DISCOVERY_GLOBS:
            for path in root.glob(pattern):
                if finished_run(path) and authorized_run(path):
                    found[path.resolve()] = (path / REQUIRED_MARKERS[0]).stat().st_mtime
    newest = sorted(found, key=lambda path: found[path], reverse=True)[:limit]
    return newest, "discovery under " + ", ".join(str(root) for root in roots)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--repo-root", default=".", help="checkout to replay (default: current directory)")
    parser.add_argument("--all", action="store_true", help="run even when the branch does not change resume code")
    args = parser.parse_args(list(argv) if argv is not None else None)
    repo_root = Path(args.repo_root).resolve()

    if not args.all:
        paths = changed_paths(repo_root)
        if not applies(paths):
            print(
                "[resume-model-free-preflight] NOT_APPLICABLE: the branch changes nothing under "
                + " or ".join(APPLIES_TO_PREFIXES)
                + f" ({len(paths)} changed path(s)); pass --all to run anyway"
            )
            return 0

    runs, source = discover_run_dirs(repo_root)
    if not runs:
        print(
            "[resume-model-free-preflight] FAIL (fail closed): no finished saved run with an allocation bundle "
            f"was found ({source}). Set {RUN_DIRS_ENV} to one or more full_resume_<id> run directories.",
            file=sys.stderr,
        )
        return EXIT_NO_SAVED_RUNS
    print(f"[resume-model-free-preflight] {len(runs)} saved run(s) from {source}")
    argv_out = [sys.executable, str(repo_root / "ops_scripts" / "resume_model_free_preflight.py")]
    for run in runs:
        argv_out += ["--run-dir", str(run)]
    try:
        proc = subprocess.run(argv_out, cwd=repo_root, shell=False, timeout=PREFLIGHT_TIMEOUT_S)
    except subprocess.TimeoutExpired:
        print(f"[resume-model-free-preflight] FAIL: timed out after {PREFLIGHT_TIMEOUT_S}s", file=sys.stderr)
        return 1
    return int(proc.returncode)


if __name__ == "__main__":
    raise SystemExit(main())
