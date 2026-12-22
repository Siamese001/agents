"""Command-line arguments and runner for the model-free preflight.

The entry points that build the parser are ``python -m resume_engine model-free-preflight`` and
``ops_scripts/resume_model_free_preflight.py``; apps_rg itself owns no ``__main__`` block or parser.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

RUN_DIRS_ENV = "APPS_RG_PREFLIGHT_RUN_DIRS"
EXIT_PASS = 0
EXIT_FAIL = 1
EXIT_NO_RUNS = 2


def add_arguments(parser: argparse.ArgumentParser) -> argparse.ArgumentParser:
    parser.add_argument(
        "--run-dir",
        action="append",
        default=[],
        metavar="PATH",
        help=f"saved full_resume_<id> run directory (repeatable; default: ${RUN_DIRS_ENV}, {os.pathsep}-separated)",
    )
    parser.add_argument("--json", dest="json_out", metavar="PATH", help="also write the full report as JSON here")
    parser.add_argument("--scratch-dir", metavar="PATH", help="scratch folder, kept afterwards (default: a temp folder, deleted at the end)")
    parser.add_argument("--verbose", action="store_true", help="list every row, not only FAIL and NOT_REPLAYED")
    parser.add_argument(
        "--drafts-only",
        action="store_true",
        help="replay only the saved drafts (for runs blocked live, whose rejected drafts show verdict flips)",
    )
    parser.add_argument(
        "--projection-status",
        action="store_true",
        help="validate this checkout's skills graph projection the way a live run does, then exit (0 current, 1 not)",
    )
    parser.add_argument(
        "--materialize-projection",
        metavar="PATH",
        help="build this checkout's skills graph projection at PATH from its own ledger and materializer, validate it, exit",
    )
    return parser


def run_dirs_from(args: argparse.Namespace) -> list[Path]:
    given = [str(path) for path in args.run_dir or [] if str(path).strip()]
    if not given:
        from apps_rg.config.runtime_env import get_runtime_env_str

        given = [part for part in str(get_runtime_env_str(RUN_DIRS_ENV) or "").split(os.pathsep) if part.strip()]
    return [Path(path).expanduser() for path in given]


def projection_status() -> int:
    """Exit 0 when the projection a live run would read is current for this checkout, else 1 with the reason."""
    from apps_rg.fact_inventory.skills_graph.storage import default_graph_sqlite_path
    from apps_rg.runtime.c03_graph_sqlite_context import C03GraphProjectionUnavailableError, require_c03_graph_sqlite
    from apps_rg.runtime.runtime_proof_layout import find_repo_root

    root = find_repo_root()
    path = default_graph_sqlite_path(root)
    try:
        require_c03_graph_sqlite(root, path)
    except C03GraphProjectionUnavailableError as stale:
        print(f"PROJECTION: NOT CURRENT {path}: {stale}")
        return EXIT_FAIL
    print(f"PROJECTION: CURRENT {path}")
    return EXIT_PASS


def materialize_projection(target: Path) -> int:
    """Build the projection from this checkout's ledger and materializer at ``target`` and validate it."""
    from apps_rg.fact_inventory.skills_graph.materializer import materialize_augmented_skills_graph_sqlite
    from apps_rg.runtime.c03_graph_sqlite_context import C03GraphProjectionUnavailableError, require_c03_graph_sqlite
    from apps_rg.runtime.runtime_proof_layout import find_repo_root

    root = find_repo_root()
    target.parent.mkdir(parents=True, exist_ok=True)
    materialize_augmented_skills_graph_sqlite(repo_root=root, db_path=target)
    try:
        require_c03_graph_sqlite(root, target)
    except C03GraphProjectionUnavailableError as invalid:
        print(f"PROJECTION: REBUILD INVALID {target}: {invalid}")
        return EXIT_FAIL
    print(f"PROJECTION: REBUILT {target}")
    return EXIT_PASS


def run(args: argparse.Namespace) -> int:
    from apps_rg.runtime.model_free_preflight.report import overall_verdict, render_table, report_payload
    from apps_rg.runtime.model_free_preflight.runner import NoSavedRunsError, preflight_runs

    if args.projection_status:
        return projection_status()
    if args.materialize_projection:
        return materialize_projection(Path(args.materialize_projection).expanduser().resolve())
    try:
        results = preflight_runs(
            run_dirs_from(args),
            scratch_root=Path(args.scratch_dir).expanduser() if args.scratch_dir else None,
            drafts_only=bool(args.drafts_only),
        )
    except NoSavedRunsError as empty:
        print(f"MODEL-FREE PREFLIGHT: FAIL (fail closed) {empty}", file=sys.stderr)
        return EXIT_NO_RUNS
    print(render_table(results, verbose=bool(args.verbose)))
    if args.json_out:
        out = Path(args.json_out).expanduser()
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps(report_payload(results), indent=2, ensure_ascii=False, default=str) + "\n", encoding="utf-8")
        print(f"report: {out}")
    return EXIT_PASS if overall_verdict(results) == "PASS" else EXIT_FAIL
