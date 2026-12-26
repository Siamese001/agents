#!/usr/bin/env python3
"""Tier 2 readiness stage 14: the resume contract tests that no other stage runs.

These files pin the resume planner across job archetypes, the section judges' questions and pass marks,
judge-driven repair, the executive summary's lane contract and packaging, the role narratives, the
research bridge, the product entry and the retired research delegation. Until 12/22/2026 no readiness
stage ran them, and 30 of their tests went red on ``main`` unnoticed while the engine changed
underneath them.

Since 12/25/2026 the list also holds the label-queue freshness test (the three label queues must match
the passages built from the committed career facts) and the exit tests (exit codes, whole-run exit
authority, mandatory run outputs and the X3 roll-up). No gate named them before. The two final-review
files (the user's voice sign-off after a final review that failed on voice only: its unit tests and the
command run end to end) joined the same day.

Applies when the branch changes anything stage 13 applies to (``resume_graph_engine/`` with its tests,
``resume_engine/``, or a module the engine imports), a label queue file under ``data/qrels/``, a listed
test file, a repository module a listed test file imports directly (edited or deleted; one step, the
rule stage 15 uses), or this gate, and always with ``--all``. Each file runs in its own pytest
process, ``MAX_WORKERS`` at a time, with no model calls. Each child runs through ``run_bounded``: its
own process group (the whole group is killed at the time limit; a process that moved itself into a
session of its own is outside the group and is not killed) and a limit clipped to any deadline the
caller passed down.

It fails closed: a listed file that is missing, collects no test, is killed by the time limit or cannot
start fails the stage.
"""

from __future__ import annotations

import argparse
import functools
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from typing import Sequence

_REPO_ROOT = Path(__file__).resolve().parent.parent
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from tools.bounded_execution import run_bounded  # noqa: E402
from tools.resume_model_free_preflight_gate import applies as resume_code_changed  # noqa: E402
from tools.resume_model_free_preflight_gate import changed_paths  # noqa: E402

GATE = "tools/resume_regression_tests_gate.py"
# Slowest first, so the long files do not start last and stretch the stage.
TEST_FILES: tuple[str, ...] = (
    # Added 12/25/2026: the final-review files. In the pool with the other 31 (1-minute load 19 to 26) they took
    # 150s and 62s, the two slowest of the run, so they start first.
    "resume_graph_engine/tests/unit/apps_rg/runtime/test_operator_voice_signoff.py",
    "resume_graph_engine/tests/end_to_end/test_operator_voice_signoff_e2e.py",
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
    # Added 12/25/2026: label-queue freshness, then the exit tests.
    "tests/unit/qrels/test_label_queues_match_current_career_facts.py",
    "resume_graph_engine/tests/unit/apps_rg/test_whole_run_exit_authority.py",
    "resume_graph_engine/tests/unit/apps_rg/test_modular_phase1_allow_non_allow_exit_zero.py",
    "resume_graph_engine/tests/unit/apps_rg/test_mandatory_run_outputs.py",
    "resume_graph_engine/tests/unit/apps_rg/test_r1b_whole_run_lookup_w9.py",
    "resume_graph_engine/tests/unit/apps_rg/test_one_spine_exit_receipt_w6.py",
    "resume_graph_engine/tests/unit/apps_rg/test_r1b_post_exit_ingestion_eligibility.py",
    "resume_graph_engine/tests/unit/apps_rg/runtime/exit/test_executive_summary_x3_aggregate.py",
    "resume_graph_engine/tests/unit/apps_rg/test_resume_package_x3_offline_rollup_not_exit_x3.py",
    "resume_graph_engine/tests/unit/apps_rg/test_resume_package_x3_generation_status.py",
    "resume_graph_engine/tests/unit/apps_rg/test_section_x3_finalize.py",
    "resume_graph_engine/tests/unit/apps_rg/test_post_x3_completion.py",
    "resume_graph_engine/tests/unit/apps_rg/test_judge_reliability_exit.py",
    "resume_graph_engine/tests/unit/apps_rg/runtime/mandatory_outputs/test_seal.py",
    "resume_graph_engine/tests/unit/apps_rg/test_cli_exit_codes_whole_run.py",
    "resume_graph_engine/tests/unit/apps_rg/test_cli_exit_codes.py",
)
# Paths outside the resume engine that fire the stage: the label queue files. A listed test file fires it too.
EXTRA_TRIGGER_PREFIXES: tuple[str, ...] = ("data/qrels/",)
MAX_WORKERS = 5
PER_TEST_TIMEOUT_S = 120
# One file's cap, from three runs of the first 31 files in the pool of five on 12/25/2026:
#   1-minute load 19 to 25: slowest file 80s, whole pool 149s
#   1-minute load 15 to 22: slowest file 86s, whole pool 141s
#   1-minute load 25 to 29 (other test runs on the machine): slowest file 123s, whole pool 207s
# With the two final-review files (33 files, 1-minute load 19 to 26): slowest file 150s, whole pool 295s.
# The cap is about twice the slowest of the first 31 files and 1.6 times the slowest of all 33. Seven waves of
# ``MAX_WORKERS`` files at this cap (1,680s) still stay inside the stage's 1,800s budget in
# tools/verify_main_readiness.py.
FILE_TIMEOUT_S = 240
OUTPUT_TAIL_CHARS = 3000
# run_bounded's exit code for a child that could not be started.
START_FAILED_RC = 127
LOG_PREFIX = "[resume-regression-tests]"


@dataclass(frozen=True)
class FileResult:
    path: str
    ok: bool
    seconds: float
    detail: str


@functools.lru_cache(maxsize=8)
def listed_test_import_paths(repo_root: Path, test_files: tuple[str, ...] = TEST_FILES) -> frozenset[str]:
    """Repo-relative paths the listed test files import directly (one step), present or not.

    A listed test can import a module outside the resume engine's own import closure (the label-queue test
    builds its passages with ``apps_eval.qrels``); a change there breaks the test without touching resume code.
    """
    from tools.changed_path_tests_gate import direct_import_paths

    root = Path(repo_root).resolve()
    return direct_import_paths(root, [root / rel for rel in test_files if (root / rel).is_file()])


def applies(paths: Sequence[str], repo_root: Path | None = None) -> bool:
    normalized = [str(path).replace("\\", "/") for path in paths]
    if GATE in normalized or any(path.startswith(EXTRA_TRIGGER_PREFIXES) or path in TEST_FILES for path in normalized):
        return True
    from tools.changed_path_tests_gate import SHARED_FILES

    if any(path in SHARED_FILES for path in normalized):
        return True
    if resume_code_changed(paths, repo_root):
        return True
    if not normalized:
        return False
    imported = listed_test_import_paths(Path(repo_root or _REPO_ROOT).resolve(), TEST_FILES)
    return any(path in imported for path in normalized)


def run_file(repo_root: Path, rel_path: str) -> FileResult:
    """Run one test file; pytest's own exit code decides (5, nothing collected, is a failure too)."""
    started = time.perf_counter()
    if not (repo_root / rel_path).is_file():
        return FileResult(rel_path, False, 0.0, "the test file is missing")
    argv = [sys.executable, "-m", "pytest", rel_path, "-q", "--tb=short", f"--timeout={PER_TEST_TIMEOUT_S}"]
    # run_bounded never raises: expiry signals the child's whole process group (rc 124), a failed start is rc 127.
    # stack_dump=False on purpose: the stack-dump signal goes to pytest alone and ends it, after which run_bounded
    # stops escalating and whatever the test started lives on. Without it the first signal already goes to the group.
    res = run_bounded(argv, timeout_s=FILE_TIMEOUT_S, label=rel_path, cwd=repo_root, tail_bytes=65536, stack_dump=False)
    seconds = time.perf_counter() - started
    output = (res.stdout_tail + "\n" + res.stderr_tail).strip()
    if res.timed_out:
        return FileResult(rel_path, False, seconds, f"killed after {seconds:.0f}s (limit {FILE_TIMEOUT_S}s or the caller's deadline)")
    if res.rc == START_FAILED_RC and "failed to start" in res.stderr_tail:
        return FileResult(rel_path, False, seconds, f"could not start pytest: {res.stderr_tail.strip()[-300:]}")
    if res.rc != 0:
        return FileResult(rel_path, False, seconds, f"pytest exit {res.rc}\n{output[-OUTPUT_TAIL_CHARS:]}")
    return FileResult(rel_path, True, seconds, (res.stdout_tail.strip().splitlines() or [""])[-1])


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
