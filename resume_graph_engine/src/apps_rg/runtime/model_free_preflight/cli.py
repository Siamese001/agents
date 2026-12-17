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
    parser.add_argument("--scratch-dir", metavar="PATH", help="scratch folder (default: a new temp folder)")
    parser.add_argument("--verbose", action="store_true", help="list every row, not only FAIL and NOT_REPLAYED")
    return parser


def run_dirs_from(args: argparse.Namespace) -> list[Path]:
    given = [str(path) for path in args.run_dir or [] if str(path).strip()]
    if not given:
        from apps_rg.config.runtime_env import get_runtime_env_str

        given = [part for part in str(get_runtime_env_str(RUN_DIRS_ENV) or "").split(os.pathsep) if part.strip()]
    return [Path(path).expanduser() for path in given]


def run(args: argparse.Namespace) -> int:
    from apps_rg.runtime.model_free_preflight.report import overall_verdict, render_table, report_payload
    from apps_rg.runtime.model_free_preflight.runner import NoSavedRunsError, preflight_runs

    try:
        results = preflight_runs(
            run_dirs_from(args),
            scratch_root=Path(args.scratch_dir).expanduser() if args.scratch_dir else None,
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
