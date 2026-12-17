#!/usr/bin/env python3
"""Tier 2 readiness stage 13: the resume model-free preflight, compared against the base code.

Applies when the branch changes ``resume_graph_engine/`` or ``resume_engine/`` (or with ``--all``).
It replays every deterministic stage of a resume run (plans, allocation, narrative derivation, lane
slicing and authority projection, competencies layout, prompt compile, X2) against saved runs with
zero model calls (``ops_scripts/resume_model_free_preflight.py``).

The verdict is differential. Saved runs were made by older code, so some rows fail on any code
(a check added after the run, a saved format the code no longer reads). A FAIL therefore blocks
only when the branch introduced it: the same harness replays the same runs on the base commit (the
merge base with ``main``, or the first parent when the checkout is ``main`` itself) in a temporary
detached worktree, and a FAIL row (run, track, stage, section, gate ids) that the base also fails
is reported as pre-existing, not blocking. Guard rows (the model transport tripwire and the
saved-run integrity stamp) block whenever they fail. The base is replayed only for runs the branch
fails, so a clean branch costs one replay. Each run replays in its own process, in parallel.

Saved runs come from ``APPS_RG_PREFLIGHT_RUN_DIRS`` (``os.pathsep``-separated) or, when unset, from
the discovery globs below, resolved against the main checkout (saved runs are untracked, so a
worktree finds them through the shared git directory). A discovered run counts only when it
finished (``APPS_RG_MANDATORY_RUN_OUTPUT.json``), kept its allocation bundle, and was authorized live
(``result_summary.outcome_authorized``), so its saved outputs are a known-good reference. A run that
failed live is replayed only when named in ``APPS_RG_PREFLIGHT_RUN_DIRS`` for diagnosis.

It fails closed: no saved run, a replay that writes no report, a replay that exits non-zero with no
FAIL row, or a base that cannot be replayed all fail the stage. It never passes on nothing.
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, Sequence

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
RUNNER = "ops_scripts/resume_model_free_preflight.py"
# The harness is copied onto the base checkout so both sides run the same replay code and differ
# only in the pipeline code under test.
HARNESS_PATHS: tuple[str, ...] = (
    "resume_graph_engine/src/apps_rg/runtime/model_free_preflight",
    RUNNER,
)
ALWAYS_BLOCKING_TRACKS: frozenset[str] = frozenset({"guard"})
# Gitignored and read by every live run; the base checkout gets the main checkout's copy, as a governed
# worktree does (tools/pr_governance_core/worktree.py WORKTREE_RUNTIME_DATA), so both sides replay the
# same route.
GRAPH_PROJECTION_REL = "resume_graph_engine/artifacts/apps_rg/fact_inventory/augmented_skills_graph.sqlite"
BASE_REF = "main"
MAX_RUNS = 3
PREFLIGHT_TIMEOUT_S = 270
GIT_TIMEOUT_S = 60
EXIT_NO_SAVED_RUNS = 3
LOG_PREFIX = "[resume-model-free-preflight]"

FailKey = tuple[str, str, str, str, tuple[str, ...]]


def changed_paths(repo_root: Path) -> list[str]:
    from tools.change_lane_classifier import collect_git_changed_paths

    paths, _ = collect_git_changed_paths(repo_root, staged=False, base_ref=BASE_REF)
    return paths


def applies(paths: Sequence[str]) -> bool:
    return any(str(path).replace("\\", "/").startswith(APPLIES_TO_PREFIXES) for path in paths)


def _git(repo_root: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", *args],
        cwd=repo_root,
        capture_output=True,
        text=True,
        shell=False,
        timeout=GIT_TIMEOUT_S,
    )


def main_checkout_root(repo_root: Path) -> Path:
    """The checkout that owns the shared git directory (a worktree's saved runs live there)."""
    proc = _git(repo_root, "rev-parse", "--path-format=absolute", "--git-common-dir")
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


def base_commit(repo_root: Path) -> str | None:
    """The commit the branch is judged against: the merge base with main, or HEAD's first parent on main."""
    head = _git(repo_root, "rev-parse", "HEAD").stdout.strip()
    base = _git(repo_root, "merge-base", "HEAD", BASE_REF).stdout.strip()
    if base and base != head:
        return base
    parent = _git(repo_root, "rev-parse", "--verify", "--quiet", "HEAD^1").stdout.strip()
    return parent or None


def _replay_one(checkout: Path, run: Path, json_path: Path) -> tuple[int, dict[str, Any] | None]:
    argv = [sys.executable, str(checkout / RUNNER), "--run-dir", str(run), "--json", str(json_path)]
    try:
        proc = subprocess.run(argv, cwd=checkout, shell=False, timeout=PREFLIGHT_TIMEOUT_S)
    except subprocess.TimeoutExpired:
        print(f"{LOG_PREFIX} replay of {run.name} in {checkout} timed out after {PREFLIGHT_TIMEOUT_S}s", file=sys.stderr)
        return 124, None
    try:
        report = json.loads(json_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return int(proc.returncode), None
    return int(proc.returncode), report if isinstance(report, dict) else None


def run_preflight(checkout: Path, runs: Sequence[Path], json_path: Path) -> tuple[int, dict[str, Any] | None]:
    """Replay ``runs`` with ``checkout``'s code, one process per run in parallel.

    Returns the worst exit code and the merged report, or None when any run wrote no report.
    """
    jobs = [(run, json_path.with_name(f"{json_path.stem}_{index}{json_path.suffix}")) for index, run in enumerate(runs)]
    with ThreadPoolExecutor(max_workers=max(1, len(jobs))) as pool:
        results = list(pool.map(lambda job: _replay_one(checkout, job[0], job[1]), jobs))
    worst = max((rc for rc, _ in results), default=0)
    if any(report is None for _, report in results):
        return worst or 1, None
    merged = {"runs": [entry for _, report in results for entry in (report or {}).get("runs") or []]}
    json_path.write_text(json.dumps(merged, indent=2, ensure_ascii=False, default=str) + "\n", encoding="utf-8")
    return worst, merged


def fail_rows(report: dict[str, Any]) -> dict[FailKey, dict[str, Any]]:
    rows: dict[FailKey, dict[str, Any]] = {}
    for run in report.get("runs") or []:
        for row in run.get("rows") or []:
            if row.get("status") != "FAIL":
                continue
            key = (
                str(row.get("run_id") or run.get("run_id") or ""),
                str(row.get("track") or ""),
                str(row.get("stage") or ""),
                str(row.get("section") or ""),
                tuple(sorted(str(gate) for gate in row.get("gate_ids") or [])),
            )
            rows[key] = row
    return rows


def classify(
    branch: dict[FailKey, dict[str, Any]], base: dict[FailKey, dict[str, Any]]
) -> tuple[list[FailKey], list[FailKey], list[FailKey]]:
    """Split FAIL rows into (introduced by the branch, pre-existing on the base, fixed by the branch)."""
    introduced = sorted(key for key in branch if key not in base or key[1] in ALWAYS_BLOCKING_TRACKS)
    pre_existing = sorted(key for key in branch if key in base and key[1] not in ALWAYS_BLOCKING_TRACKS)
    fixed = sorted(key for key in base if key not in branch)
    return introduced, pre_existing, fixed


def materialize_base(repo_root: Path, commit: str, dest: Path) -> bool:
    """Check ``commit`` out at ``dest`` (detached) and copy the branch's harness onto it."""
    proc = _git(repo_root, "worktree", "add", "--detach", str(dest), commit)
    if proc.returncode != 0:
        print(f"{LOG_PREFIX} could not check out the base {commit[:10]}: {proc.stderr.strip()}", file=sys.stderr)
        return False
    for rel in HARNESS_PATHS:
        src, dst = repo_root / rel, dest / rel
        if dst.is_dir():
            shutil.rmtree(dst)
        elif dst.exists():
            dst.unlink()
        dst.parent.mkdir(parents=True, exist_ok=True)
        if src.is_dir():
            shutil.copytree(src, dst, ignore=shutil.ignore_patterns("__pycache__"))
        else:
            shutil.copy2(src, dst)
    seed_graph_projection(repo_root, dest)
    return True


def seed_graph_projection(repo_root: Path, dest: Path) -> Path | None:
    """Copy the main checkout's graph projection (else the branch's) into the base checkout."""
    target = dest / GRAPH_PROJECTION_REL
    for source_root in dict.fromkeys([main_checkout_root(repo_root), repo_root]):
        source = source_root / GRAPH_PROJECTION_REL
        if source.is_file() and not source.is_symlink():
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(source, target)
            return source
    print(f"{LOG_PREFIX} no graph projection to seed the base with; its replay will fail closed", file=sys.stderr)
    return None


def remove_base(repo_root: Path, dest: Path) -> None:
    """Remove the gate's own temporary base worktree (it carries the copied harness, so it is never clean)."""
    _git(repo_root, "worktree", "remove", "--force", str(dest))
    if dest.exists():
        shutil.rmtree(dest, ignore_errors=True)
    _git(repo_root, "worktree", "prune")


def _describe(key: FailKey, row: dict[str, Any]) -> str:
    run_id, track, stage, section, gates = key
    reasons = row.get("reasons") or []
    reason = str(reasons[0])[:160] if reasons else ""
    return f"  {run_id} {track}/{stage} {section} [{','.join(gates)}] {reason}"


def _print_rows(title: str, keys: list[FailKey], rows: dict[FailKey, dict[str, Any]], *, stream: Any) -> None:
    if keys:
        print(f"{LOG_PREFIX} {title} ({len(keys)}):", file=stream)
        for key in keys:
            print(_describe(key, rows[key]), file=stream)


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
                f"{LOG_PREFIX} NOT_APPLICABLE: the branch changes nothing under "
                + " or ".join(APPLIES_TO_PREFIXES)
                + f" ({len(paths)} changed path(s)); pass --all to run anyway"
            )
            return 0

    runs, source = discover_run_dirs(repo_root)
    if not runs:
        print(
            f"{LOG_PREFIX} FAIL (fail closed): no finished, live-authorized saved run with an allocation bundle "
            f"was found ({source}). Set {RUN_DIRS_ENV} to one or more full_resume_<id> run directories.",
            file=sys.stderr,
        )
        return EXIT_NO_SAVED_RUNS
    print(f"{LOG_PREFIX} {len(runs)} saved run(s) from {source}")

    with tempfile.TemporaryDirectory(prefix="resume_preflight_gate_") as scratch_name:
        scratch = Path(scratch_name)
        rc, branch_report = run_preflight(repo_root, runs, scratch / "branch.json")
        if branch_report is None:
            print(f"{LOG_PREFIX} FAIL (fail closed): the branch replay wrote no report (exit {rc})", file=sys.stderr)
            return 1
        branch_fails = fail_rows(branch_report)
        if not branch_fails:
            if rc != 0:
                print(f"{LOG_PREFIX} FAIL (fail closed): the replay exited {rc} with no FAIL row", file=sys.stderr)
                return 1
            print(f"{LOG_PREFIX} PASS: no FAIL row on {len(runs)} run(s)")
            return 0

        commit = base_commit(repo_root)
        if commit is None:
            _print_rows("FAIL rows with no base commit to compare", sorted(branch_fails), branch_fails, stream=sys.stderr)
            return 1
        failing_ids = {key[0] for key in branch_fails}
        base_runs = [run for run in runs if run.name in failing_ids]
        base_dir = scratch / "base"
        try:
            if not materialize_base(repo_root, commit, base_dir):
                return 1
            base_rc, base_report = run_preflight(base_dir, base_runs, scratch / "base.json")
        finally:
            remove_base(repo_root, base_dir)
        if base_report is None:
            print(
                f"{LOG_PREFIX} FAIL (fail closed): the base {commit[:10]} replay wrote no report (exit {base_rc}), "
                "so the branch's FAIL rows cannot be told apart from pre-existing ones",
                file=sys.stderr,
            )
            _print_rows("FAIL rows on the branch", sorted(branch_fails), branch_fails, stream=sys.stderr)
            return 1

    base_fails = fail_rows(base_report)
    introduced, pre_existing, fixed = classify(branch_fails, base_fails)
    _print_rows(f"pre-existing on base {commit[:10]}, not blocking", pre_existing, branch_fails, stream=sys.stdout)
    _print_rows("fixed by this branch", fixed, base_fails, stream=sys.stdout)
    if introduced:
        _print_rows(f"FAIL: introduced by this branch (base {commit[:10]} passes them)", introduced, branch_fails, stream=sys.stderr)
        return 1
    print(f"{LOG_PREFIX} PASS: the branch introduces no FAIL row against base {commit[:10]} on {len(runs)} run(s)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
