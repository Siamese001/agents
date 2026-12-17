#!/usr/bin/env python3
"""Thin runner for the resume model-free preflight.

Replays every deterministic stage of a resume run (plans, allocation, narrative derivation, lane
slicing and authority projection, competencies layout, prompt compile, X2) against saved runs with
zero model calls, and exits non-zero on any FAIL. The domain logic lives in
``apps_rg.runtime.model_free_preflight``; this file only puts this checkout's code first on the path
so a worktree replays its own code, not the shared virtualenv's editable install.

    python ops_scripts/resume_model_free_preflight.py --run-dir <full_resume_dir> [--run-dir ...]
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path
from typing import Sequence

REPO_ROOT = Path(__file__).resolve().parents[1]
for path in (REPO_ROOT, REPO_ROOT / "resume_graph_engine" / "src"):
    if str(path) not in sys.path:
        sys.path.insert(0, str(path))

from apps_rg.runtime.model_free_preflight.cli import add_arguments, run  # noqa: E402


def main(argv: Sequence[str] | None = None) -> int:
    parser = add_arguments(
        argparse.ArgumentParser(
            prog="resume_model_free_preflight",
            description="Replay every deterministic stage of a resume run against saved runs, with zero model calls.",
        )
    )
    return run(parser.parse_args(list(argv) if argv is not None else None))


if __name__ == "__main__":
    raise SystemExit(main())
