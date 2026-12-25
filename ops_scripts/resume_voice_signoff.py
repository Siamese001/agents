#!/usr/bin/env python3
"""Launcher for the operator's voice sign-off on a resume that failed its final review on voice only.

    python ops_scripts/resume_voice_signoff.py --show <full_resume_dir>
    python ops_scripts/resume_voice_signoff.py --apply <full_resume_dir> --decisions <file.json>
    python ops_scripts/resume_voice_signoff.py --verify <voice_signoff_dir>/attempt_1

A person runs this by hand. No part of the automatic pipeline calls it or writes the decisions file
(``test_operator_voice_signoff.py`` holds that). The rules live in
``apps_rg.runtime.operator_voice_signoff``; this file only puts this checkout's code first on the path.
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

from apps_rg.runtime.operator_voice_signoff.command import add_arguments, run  # noqa: E402


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="resume_voice_signoff",
        description="Show, apply or verify the user's own decision on lines the final review flagged for writing voice.",
    )
    return run(add_arguments(parser).parse_args(list(argv) if argv is not None else None))


if __name__ == "__main__":
    raise SystemExit(main())
