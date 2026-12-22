#!/usr/bin/env python3
"""Tier 2 readiness stage 14: the resume contract tests that no other stage runs.

These files pin the resume planner across job archetypes, the section judges' questions and pass marks,
judge-driven repair, the executive summary's lane contract and packaging, the role narratives, the
research bridge, the product entry and the retired research delegation. Until 12/22/2026 no readiness
stage ran them, and 30 of their tests went red on ``main`` unnoticed while the engine changed
underneath them.

Applies when the branch changes anything stage 13 applies to (``resume_graph_engine/`` with its tests,
``resume_engine/``, or a module the engine imports) or this gate, and always with ``--all``. Each file
runs in its own pytest process, ``MAX_WORKERS`` at a time: a minute or two of wall clock on a busy
host, with no model calls.

It fails closed: a listed file that is missing, collects no test, is killed by the time limit or cannot
start fails the stage.
"""

from __future__ import annotations

import argparse
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from typing import Sequence

_REPO_ROOT = Path(__file__).resolve().parent.parent
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from tools.resume_model_free_preflight_gate import applies as resume_code_changed  # noqa: E402
from tools.resume_model_free_preflight_gate import changed_paths  # noqa: E402

GATE = "tools/resume_regression_tests_gate.py"
# Slowest first, so the long files do not start last and stretch the stage.
TEST_FILES: tuple[str, ...] = (
    "resume_graph_engine/tests/end_to_end/test_full_career_six_archetype_senior_resumes_e2e.py",
    "resume_graph_engine/tests/unit/apps_rg/test_failure_evidence_w1.py",
    "resume_graph_engine/tests/unit/apps_rg/test_executive_summary_altitude_regression.py",
    "resume_graph_engine/tests/unit/apps_rg/test_executive_summary_v2_engine.py",
    "resume_graph_engine/tests/unit/apps_rg/runtime/c0/test_adaptive_two_page_allocation_w3.py",
    "resume_graph_engine/tests/unit/apps_rg/test_judge_healing_and_cold_sla.py",
    "resume_graph_engine/tests/unit/apps_rg/test_apps_research_delegation_removed.py",
    "resume_graph_engine/tests/end_to_end/test_judge_v3_resume_sections_and_coherence_e2e.py",
    "resume_graph_engine/tests/unit/apps_rg/validators/test_x2_x1d_mandate_differentiation_blocking_w5.py",
    "resume_graph_engine/tests/unit/apps_rg/test_executive_summary_x1d_dimension_verdicts.py",
    "resume_graph_engine/tests/unit/apps_rg/test_product_entry.py",
    "resume_graph_engine/tests/unit/apps_rg/test_insurtech_ey_role_episode_wiring.py",
    "resume_graph_engine/tests/unit/apps_rg/test_narrative_pa_opener_gate_consistency.py",
    "resume_graph_engine/tests/unit/apps_rg/test_apps_research_bridge_contract_gate.py",
    "resume_graph_engine/tests/unit/apps_rg/runtime/sections/test_role_narrative_v2.py",
)
MAX_WORKERS = 5
PER_TEST_TIMEOUT_S = 120
# One file's cap: every wave of ``MAX_WORKERS`` files at its cap still stays inside the stage's budget in tools/verify_main_readiness.py.
FILE_TIMEOUT_S = 180
OUTPUT_TAIL_CHARS = 3000
LOG_PREFIX = "[resume-regression-tests]"


@dataclass(frozen=True)
class FileResult:
    path: str
    ok: bool
    seconds: float
    detail: str


def applies(paths: Sequence[str], repo_root: Path | None = None) -> bool:
    return GATE in paths or resume_code_changed(paths, repo_root)


def run_file(repo_root: Path, rel_path: str) -> FileResult:
    """Run one test file; pytest's own exit code decides (5, nothing collected, is a failure too)."""
    started = time.perf_counter()
    if not (repo_root / rel_path).is_file():
        return FileResult(rel_path, False, 0.0, "the test file is missing")
    argv = [sys.executable, "-m", "pytest", rel_path, "-q", "--tb=short", f"--timeout={PER_TEST_TIMEOUT_S}"]
    try:
        proc = subprocess.run(argv, cwd=repo_root, capture_output=True, text=True, shell=False, timeout=FILE_TIMEOUT_S)
    except subprocess.TimeoutExpired:
        return FileResult(rel_path, False, time.perf_counter() - started, f"killed after {FILE_TIMEOUT_S}s")
    except OSError as exc:
        return FileResult(rel_path, False, time.perf_counter() - started, f"could not start pytest: {exc}")
    output = (proc.stdout + "\n" + proc.stderr).strip()
    seconds = time.perf_counter() - started
    if proc.returncode != 0:
        return FileResult(rel_path, False, seconds, f"pytest exit {proc.returncode}\n{output[-OUTPUT_TAIL_CHARS:]}")
    return FileResult(rel_path, True, seconds, (proc.stdout.strip().splitlines() or [""])[-1])


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--repo-root", default=".", help="checkout to test (default: current directory)")
    parser.add_argument("--all", action="store_true", help="run even when the branch does not change resume code")
    args = parser.parse_args(list(argv) if argv is not None else None)
    repo_root = Path(args.repo_root).resolve()

    if not args.all:
        paths = changed_paths(repo_root)
        if not applies(paths, repo_root):
            print(f"{LOG_PREFIX} NOT_APPLICABLE: no resume code changed ({len(paths)} changed path(s)); pass --all to run anyway")
            return 0

    started = time.perf_counter()
    with ThreadPoolExecutor(max_workers=MAX_WORKERS) as pool:
        results = list(pool.map(lambda rel: run_file(repo_root, rel), TEST_FILES))
    failed = [result for result in results if not result.ok]
    for result in results:
        if result.ok:
            print(f"{LOG_PREFIX} PASS {result.path}: {result.detail}")
    for result in failed:
        print(f"{LOG_PREFIX} FAIL {result.path} ({result.seconds:.1f}s): {result.detail}", file=sys.stderr)
    verdict = "FAIL" if failed else "PASS"
    print(f"{LOG_PREFIX} {verdict}: {len(results) - len(failed)}/{len(results)} files green in {time.perf_counter() - started:.1f}s")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
