#!/usr/bin/env python3
"""Authoritative Tier 2 Local Main Readiness Gate: Does the structurally legal system actually work?

Orchestrates deep validation before merging local feature branches into local main:
1. Tier 1 Structural Governance Gate (verify_commit.py --all)
2. Unit & Architectural Boundary Tests
3. Adversarial Purity & Derivation Integrity Suite (Cases A-F)
4. Runtime Pipeline Contracts & Provenance Verification
5. Governed PR Merge Queue & Trunk Lock Suite
...
12. Drift Scanners & Planted-Defect Proof (tools/run_drift_gate.py)
13. Resume Model-Free Preflight (tools/resume_model_free_preflight_gate.py)
14. Resume Regression Tests (tools/resume_regression_tests_gate.py)
15. Changed-Path Tests: runtime, research, cost and outreach groups, children denied network (tools/changed_path_tests_gate.py)
"""

from __future__ import annotations

import argparse
import contextlib
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path
from typing import Any, Sequence

_REPO_ROOT = Path(__file__).resolve().parent.parent
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from infrastructure.runtime.vector_cache_isolation import isolated_vector_cache  # noqa: E402
from tools.bounded_execution import (  # noqa: E402
    TIMEOUT_RC,
    BoundedResult,
    HostGateLease,
    classify_failure_output,
    describe_host_load,
    failure_tail,
    host_load_snapshot,
    install_stack_dump_handler,
    remaining_budget,
    run_bounded,
)

# Timeout SSOT for the Tier 2 gate (R-SSOT). Stage budgets are per-stage caps; every caller that bounds the
# whole gate uses readiness_wall_clock_s() / READINESS_WALL_CLOCK_S (defined after the stage scheduler below),
# the scheduler's worst case plus a margin, so the outer limit can never undercut the stages it contains.
READINESS_STAGE_BUDGETS_S: dict[str, int] = {
    "1. Tier 1 Structural Governance": 180,
    "2. Architecture & Service Boundaries": 120,
    "3. Adversarial Purity & Derivation Integrity": 120,
    "4. Declarative Contracts & Schemas": 30,
    "5. PR Merge Queue & Trunk Lock Governance": 120,
    "6. Resume & Outreach Eval Harness & Promotion Gate": 180,
    "7. Eval Construct Validity & Unmocked E2E Pinning": 300,
    "9. Governance Harmonization & SSOT Drift Audit": 120,
    "10. Testing Gaps, Handoff Contracts & Mock Reachability": 180,
    "11. Live Keyless Canary, MCP Vector DB, Graph Portal & Release Gate": 900,
    "12. Drift Scanners & Planted-Defect Proof": 900,
    "13. Resume Model-Free Preflight": 600,
    # 33 files (31 when measured) in a pool of five; measured 141s, 149s and 207s on 12/25/2026 at loads of 15 to 29. The cap is the
    # worst case, not the expected time: seven waves at the gate's 240s per-file limit
    # (tools/resume_regression_tests_gate.py), so the stage budget never undercuts a file.
    "14. Resume Regression Tests": 1800,
    # Hard ceiling of tools/changed_path_tests_gate.py; every group together measured 76s (load 13 to 18) and 157s
    # (load 23 to 25) on 12/25/2026 under the network rule. With the outreach group (39 files) added on 12/25/2026
    # every group together measured 298s (load 19 to 21), 58/58 green.
    "15. Changed-Path Tests": 600,
    "8. Diff-Scoped Unmocked Domain Eval Shield": 180,
}
READINESS_WALL_CLOCK_MARGIN_S = 120
# Seconds reserved after the last stage for the receipt write and summary (R-NEST margin per stage).
READINESS_STAGE_MARGIN_S = 15
# Fallback Tier 1 `verify_commit.py --all` cap used by promoters when no readiness script exists.
VERIFY_COMMIT_ALL_TIMEOUT_S = 300
HOST_GATE_LEASE_NAME = "agents-readiness"
STAGE_OUTPUT_TAIL_CHARS = 6000


def run_gate_subprocess(
    argv: Sequence[str], *, cwd: Path, timeout_s: float, label: str, lease_name: str = HOST_GATE_LEASE_NAME
) -> BoundedResult:
    """Run a heavy gate child (readiness, `verify_commit --all`) for a promoter.

    Takes the agents-only lease first (R-LEASE: queue time is never charged to `timeout_s`), then `run_bounded`
    (R-GROUP, R-TRIAGE, R-CONTAIN), and echoes the child's output tails so the operator still sees the summary.
    """
    try:
        with HostGateLease(lease_name) as lease:
            if lease.wait_seconds >= 1.0:
                print(f"[host-gate] '{label}' acquired after {lease.wait_seconds:.1f}s in queue")
            res = run_bounded(list(argv), timeout_s=timeout_s, label=label, cwd=cwd, tail_bytes=262144)
    except TimeoutError as exc:
        print(f"[host-gate] {exc}", file=sys.stderr)
        return BoundedResult(TIMEOUT_RC, True, 0.0, "", str(exc), label)
    if res.stdout_tail.strip():
        print(res.stdout_tail.rstrip())
    if res.stderr_tail.strip():
        print(res.stderr_tail.rstrip(), file=sys.stderr)
    if res.timed_out:
        print(f"[{label}] timed out after {timeout_s:.0f}s; process group killed (stack dump above).", file=sys.stderr)
    return res


# Source roots, relative to the reviewed checkout, that every stage must import first. The shared
# venv's `repo_sources.pth` points at the ROOT checkout's sources, so without this a review run from
# the root (as governed merges are) would import main's `apps_rg` while checking a branch's files.
STAGE_SOURCE_ROOTS: tuple[str, ...] = ("resume_graph_engine/src", "outreach_engine/src", ".")


def stage_env(repo_root: Path, base_env: dict[str, str] | None = None) -> dict[str, str]:
    """Environment for one readiness stage: the reviewed checkout's sources lead PYTHONPATH."""
    env = dict(os.environ if base_env is None else base_env)
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    lead = [str((repo_root / rel).resolve()) for rel in STAGE_SOURCE_ROOTS if (repo_root / rel).is_dir()]
    rest = [part for part in env.get("PYTHONPATH", "").split(os.pathsep) if part and part not in lead]
    env["PYTHONPATH"] = os.pathsep.join(lead + rest)
    return env


def run_cmd(argv: list[str], cwd: Path, desc: str, timeout: int = 180, dry_run: bool = False) -> tuple[bool, str]:
    """Run one stage under `run_bounded`: own process group, nested deadline, stack dump on expiry (rc 124)."""
    ok, out, meta = _run_stage_cmd(argv, cwd=cwd, desc=desc, timeout=timeout, dry_run=dry_run)
    _STAGE_META.last = meta  # picked up by _timed_stage on this thread for the stage receipt record
    return ok, out


def _run_stage_cmd(
    argv: list[str], *, cwd: Path, desc: str, timeout: int, dry_run: bool = False
) -> tuple[bool, str, dict[str, Any]]:
    print(f"--> [RUNNING] {desc}...")
    if dry_run:
        print(f"    [DRY-RUN PASS] {desc} (0.00s)")
        return True, "dry-run", {}
    load_start = host_load_snapshot()
    budget = remaining_budget(float(timeout), margin_s=READINESS_STAGE_MARGIN_S)
    if budget <= 1.0:
        msg = f"Readiness wall clock exhausted before stage start (stage cap {timeout}s, {budget:.1f}s left)"
        print(f"    [FAIL] {desc} ({msg})")
        exhausted: dict[str, Any] = {"rc": 124, "timed_out": True, "budget_s": round(budget, 1), "duration_s": 0.0}
        exhausted.update(_failure_classification("stage_timeout", [msg], [], 0.0, budget, load_start, load_start))
        return False, msg, exhausted
    # A stage that runs real résumé sections stages facts in the default vector store. Give each stage its own
    # throwaway one, so no run leaves a partial store for the next run's live check to find.
    with tempfile.TemporaryDirectory(prefix="readiness_vector_cache_", ignore_cleanup_errors=True) as scratch:
        sub_env = stage_env(cwd)
        with isolated_vector_cache(sub_env, Path(scratch)):
            res = run_bounded(argv, timeout_s=budget, label=desc, cwd=cwd, env=sub_env, tail_bytes=65536)
    load_end = host_load_snapshot()
    meta: dict[str, Any] = {
        "rc": res.rc,
        "timed_out": res.timed_out,
        "budget_s": round(budget, 1),
        "duration_s": res.duration_s,
        "host_load": {"start": load_start, "end": load_end},
    }
    if res.ok:
        print(f"    [PASS] {desc} ({res.duration_s:.2f}s)")
        return True, (res.stdout_tail + "\n" + res.stderr_tail).strip(), meta
    tail = failure_tail(res, max_chars=STAGE_OUTPUT_TAIL_CHARS)
    meta["output_tail"] = tail
    verdict = classify_failure_output(res.stdout_tail, res.stderr_tail)
    if res.timed_out:
        kind = "stage_timeout"
        evidence = [f"stage budget of {budget:.0f}s exhausted; process group killed", *verdict["timeout_evidence"]]
    else:
        kind = _STAGE_KIND_BY_VERDICT.get(verdict["kind"], "failure")
        evidence = list(verdict["timeout_evidence"])
    meta.update(
        _failure_classification(
            kind, evidence, verdict["other_failure_evidence"], res.duration_s, budget, load_start, load_end
        )
    )
    if res.timed_out:
        print(f"    [FAIL] {desc} (timed out after {budget:.0f}s; stack dump recorded in receipt)")
    else:
        print(f"    [FAIL] {desc} ({res.duration_s:.2f}s, exit code {res.rc})")
    if kind != "failure":
        print(f"    [TIMEOUT] {meta['timeout_summary']}")
    return False, tail, meta


# Receipt vocabulary for a failed stage (R-TRIAGE). Every kind is still a FAIL; the kind only says whether a time
# limit was hit, so a busy-host timeout reads differently from a broken check.
FAILURE_KINDS: dict[str, str] = {
    "stage_timeout": "the stage ran out of its readiness budget and was killed",
    "inner_timeout": "a time limit inside the stage was hit (no other failure found in its output)",
    "timeout_and_failure": "a time limit inside the stage was hit and other checks also failed",
    "failure": "the stage failed without hitting a time limit",
}
# classify_failure_output() verdict -> stage failure kind when the stage itself finished inside its budget.
_STAGE_KIND_BY_VERDICT = {"timeout": "inner_timeout", "timeout_and_failure": "timeout_and_failure"}


def _failure_classification(
    kind: str,
    timeout_evidence: list[str],
    other_failures: list[str],
    duration_s: float,
    budget_s: float,
    load_start: dict[str, Any],
    load_end: dict[str, Any],
) -> dict[str, Any]:
    """Receipt fields for a failed stage; a timeout also gets a one-line summary with duration and host load."""
    fields: dict[str, Any] = {"failure_kind": kind, "host_load": {"start": load_start, "end": load_end}}
    if kind == "failure":
        return fields
    fields["timeout_evidence"] = timeout_evidence
    if other_failures:
        fields["other_failure_evidence"] = other_failures
    fields["timeout_summary"] = (
        f"TIMEOUT ({kind}): {FAILURE_KINDS[kind]}. Stage ran {duration_s:.1f}s of its {budget_s:.0f}s budget; "
        f"host {describe_host_load(load_end)} at the end, {describe_host_load(load_start)} at the start. "
        f"First evidence: {timeout_evidence[0] if timeout_evidence else 'none captured'}. The stage still fails."
    )
    return fields


def _resolve_branch_and_sha(repo_root: Path, explicit_branch: str | None) -> tuple[str, str]:
    branch = explicit_branch or ""
    if not branch:
        with contextlib.suppress(Exception):
            res = subprocess.run(
                ["git", "rev-parse", "--abbrev-ref", "HEAD"],
                cwd=repo_root,
                capture_output=True,
                text=True,
                check=False,
                timeout=10,
            )
            if res.returncode == 0:
                branch = res.stdout.strip()
    branch = branch or "HEAD"
    head_sha = ""
    with contextlib.suppress(Exception):
        res = subprocess.run(
            ["git", "rev-parse", branch],
            cwd=repo_root,
            capture_output=True,
            text=True,
            check=False,
            timeout=10,
        )
        if res.returncode == 0:
            head_sha = res.stdout.strip()
    return branch, head_sha


def _load_prior_passing_stages(receipt_path: Path, expected_head_sha: str | None = None) -> set[str]:
    if not receipt_path.is_file():
        return set()
    try:
        data = json.loads(receipt_path.read_text(encoding="utf-8"))
        if data.get("dry_run") is True or str(data.get("terminal_outcome") or "").startswith("DRY_RUN"):
            return set()
        if expected_head_sha and data.get("head_commit_sha") != expected_head_sha:
            return set()
        stages = data.get("stages", [])
        return {
            str(s.get("stage_name"))
            for s in stages
            if isinstance(s, dict) and s.get("status") in ("PASS", "REUSED_PASS")
        }
    except Exception:  # guardian: allow-broad-exception -- treat corrupt or unreadable prior receipt as empty
        return set()


def _verify_stage_target_exists(argv: list[str] | None, repo_root: Path) -> tuple[bool, str]:
    """Fail closed when a mandatory readiness stage script or pytest target path is absent on disk."""
    if not argv or len(argv) < 2:
        return False, "Mandatory readiness stage command is unconfigured"
    if len(argv) >= 4 and argv[1] == "-m" and argv[2] == "pytest":
        target_rel = argv[3]
    else:
        target_rel = argv[1]
    target_path = Path(target_rel) if Path(target_rel).is_absolute() else (repo_root / target_rel)
    if not target_path.exists():
        return False, f"Mandatory readiness stage target missing on disk: {target_rel}"
    return True, ""


PARALLEL_STAGE_WORKERS = 4

# Stages allowed to run concurrently with each other. Anything not listed runs afterwards, one at a time,
# in stage_defs order (so "8. Diff-Scoped Unmocked Domain Eval Shield" keeps its solo post-pytest slot).
# Chosen so the long live-canary/release stage (11) overlaps the short linters and audits. Excluded on purpose:
# pytest stages 2/3/5/14/15 (don't stack suites), 6 (writes artifacts/eval_harness/), 12 (runs its own check pool),
# 8 (solo post-pytest). None of the members write shared files: stage 10 only writes with --output, and
# stage 11 runs the release gate with --no-write.
PARALLEL_SAFE_STAGES: frozenset[str] = frozenset(
    {
        "1. Tier 1 Structural Governance",
        "4. Declarative Contracts & Schemas",
        "7. Eval Construct Validity & Unmocked E2E Pinning",
        "9. Governance Harmonization & SSOT Drift Audit",
        "10. Testing Gaps, Handoff Contracts & Mock Reachability",
        "11. Live Keyless Canary, MCP Vector DB, Graph Portal & Release Gate",
    }
)


def readiness_worst_case_s(*, fail_fast: bool = False, stage_names: Sequence[str] | None = None) -> int:
    """Longest wall clock `_run_readiness_stages` can take if every stage runs to its cap.

    Parallel mode: the parallel-safe group is list-scheduled in stage_defs order onto PARALLEL_STAGE_WORKERS
    threads (ThreadPoolExecutor FIFO), then the remaining stages run one at a time. --fail-fast runs every
    stage sequentially, so its worst case is the plain sum.
    """
    names = list(READINESS_STAGE_BUDGETS_S) if stage_names is None else list(stage_names)
    caps = [READINESS_STAGE_BUDGETS_S[n] for n in names]
    if fail_fast:
        return sum(caps)
    parallel = [READINESS_STAGE_BUDGETS_S[n] for n in names if n in PARALLEL_SAFE_STAGES]
    finish = [0] * max(1, min(PARALLEL_STAGE_WORKERS, len(parallel)))
    for cap in parallel:
        finish[finish.index(min(finish))] += cap
    return max(finish) + sum(READINESS_STAGE_BUDGETS_S[n] for n in names if n not in PARALLEL_SAFE_STAGES)


def readiness_wall_clock_s(*, fail_fast: bool = False) -> int:
    """Outer cap for one readiness run in the given scheduling mode (worst case + margin)."""
    return readiness_worst_case_s(fail_fast=fail_fast) + READINESS_WALL_CLOCK_MARGIN_S


# Mode-independent upper bound (the sequential --fail-fast schedule is the longer one).
READINESS_WALL_CLOCK_S = max(readiness_wall_clock_s(fail_fast=True), readiness_wall_clock_s(fail_fast=False))
_STAGE_META = threading.local()


def _timed_stage(
    argv: list[str], repo_root: Path, desc: str, timeout_s: int, dry_run: bool
) -> tuple[bool, str, str, str, dict[str, Any]]:
    started = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    _STAGE_META.last = {}
    ok, out = run_cmd(argv, cwd=repo_root, desc=desc, timeout=timeout_s, dry_run=dry_run)
    meta = dict(getattr(_STAGE_META, "last", {}) or {})
    return ok, out, started, time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), meta


def _run_readiness_stages(
    runnable: list[tuple[str, list[str], str, int]],
    repo_root: Path,
    categories: dict[str, tuple[bool, str]],
    *,
    fail_fast: bool,
    dry_run: bool,
) -> dict[str, dict[str, Any]]:
    """Run parallel-safe stages concurrently, then the rest sequentially; fail_fast keeps strict ordering."""
    from concurrent.futures import ThreadPoolExecutor

    records: dict[str, dict[str, Any]] = {}

    def _record(name: str, result: tuple[bool, str, str, str, dict[str, Any]]) -> bool:
        ok, out, started, finished, meta = result
        categories[name] = (ok, out)
        records[name] = {
            "stage_name": name, "status": "PASS" if ok else "FAIL", "started_at_utc": started, "finished_at_utc": finished,
            **meta,
        }
        return ok

    parallel = [] if fail_fast else [s for s in runnable if s[0] in PARALLEL_SAFE_STAGES]
    if parallel:
        with ThreadPoolExecutor(max_workers=min(PARALLEL_STAGE_WORKERS, len(parallel))) as pool:
            futures = {name: pool.submit(_timed_stage, argv, repo_root, desc, t, dry_run) for name, argv, desc, t in parallel}
            for name, fut in futures.items():
                _record(name, fut.result())
    for name, argv, desc, timeout_s in runnable:
        if name in records:
            continue
        if not _record(name, _timed_stage(argv, repo_root, desc, timeout_s, dry_run)) and fail_fast:
            print("    [FAIL-FAST] Halting readiness run on first stage failure.")
            break
    return records


def verify_main_readiness(
    repo_root: Path,
    branch: str | None = None,
    fail_fast: bool = False,
    recheck_failed_only: bool = False,
    dry_run: bool = False,
    full: bool = False,
) -> int:
    python_bin = repo_root / ".venv" / "bin" / "python"
    if not python_bin.exists():
        python_bin = Path(sys.executable)

    eff_branch, head_sha = _resolve_branch_and_sha(repo_root, branch)
    try:
        from tools.pr_governance_core.common import slugify_branch

        slug = slugify_branch(eff_branch)
    except Exception:  # guardian: allow-broad-exception -- fallback branch slug formatting on import error
        slug = eff_branch.replace("/", "_")

    # Classify effective risk lane (Lane 0 / Lane 1 / Lane 2, fail-closed).
    effective_lane = 2
    lane_name = "Lane 2 (High / Critical Risk)"
    required_stage_set: set[str] | None = None
    batch_advisories: list[dict[str, Any]] = []
    changed_paths: list[str] = []
    try:
        from tools.change_lane_classifier import classify_paths, collect_git_changed_paths

        changed_paths, churn_loc = collect_git_changed_paths(repo_root, staged=False, base_ref="main")
        if changed_paths:
            lane_report = classify_paths(changed_paths, repo_root=repo_root, churn_loc=churn_loc)
            effective_lane = int(lane_report.get("effective_lane", 2))
            lane_name = str(lane_report.get("lane_name") or lane_name)
            batch_advisories = list(lane_report.get("advisories") or [])
            req_list = list(lane_report.get("required_readiness_stages") or [])
            if not full and effective_lane < 2 and req_list:
                required_stage_set = set(req_list)
                if any(
                    str(p).replace("\\", "/").startswith("tests/") or "/tests/" in str(p).replace("\\", "/")
                    for p in changed_paths
                ):
                    required_stage_set.add("8. Diff-Scoped Unmocked Domain Eval Shield")
    except (ImportError, OSError, ValueError, KeyError):
        effective_lane = 2

    receipt_dir = repo_root / "reports" / "readiness"
    receipt_path = receipt_dir / f"local_main_readiness_{slug}_receipt.json"
    prior_passed = (
        _load_prior_passing_stages(receipt_path, expected_head_sha=head_sha)
        if recheck_failed_only
        else set()
    )

    categories: dict[str, tuple[bool, str]] = {}
    stage_records: list[dict[str, Any]] = []
    run_load_start = host_load_snapshot()

    print("=" * 76)
    print("  LOCAL PR / MAIN READINESS GATE (Tier 2)")
    print("  Invariant: Does the structurally legal system actually work?")
    print(f"  Risk Lane: {lane_name} (Lane {effective_lane}, full={full}, paths={len(changed_paths)})")
    for adv in batch_advisories:
        print(f"  [ADVISORY:{adv.get('code')}] {adv.get('message')}")
    print("=" * 76 + "\n")

    shield_cmd = [str(python_bin), "tools/run_diff_scoped_eval_shield.py"]
    if full or effective_lane >= 2 or not changed_paths:
        shield_cmd.append("--all")

    # Stage 1 checks the branch diff (as pre-push does); main's own tree was verified when it was merged.
    tier1_files = [p for p in changed_paths if (repo_root / p).is_file()]
    tier1_argv = (
        [str(python_bin), "tools/verify_commit.py", "--files", *tier1_files, "--shard-fast"]
        if tier1_files and not full
        else [str(python_bin), "tools/verify_commit.py", "--all"]
    )
    # Stage 11's release gate would re-run verify_commit; bind its skip to this HEAD so stage 1 stays the owner.
    if head_sha and (required_stage_set is None or "1. Tier 1 Structural Governance" in required_stage_set):
        os.environ["AGENTS_TIER1_VERIFIED_HEAD"] = head_sha

    stage_defs: list[tuple[str, list[str] | None, str, int]] = [
        (
            "1. Tier 1 Structural Governance",
            tier1_argv,
            "Tier 1 Structural Governance (All 5 Categories)",
            READINESS_STAGE_BUDGETS_S["1. Tier 1 Structural Governance"],
        ),
        (
            "2. Architecture & Service Boundaries",
            [str(python_bin), "-m", "pytest", "tests/unit/test_architecture_wave2_boundaries.py", "--timeout=60", "-q"],
            "Architectural Boundary & Decomposed Services Tests",
            READINESS_STAGE_BUDGETS_S["2. Architecture & Service Boundaries"],
        ),
        (
            "3. Adversarial Purity & Derivation Integrity",
            [str(python_bin), "-m", "pytest", "tests/unit/test_adversarial_governance.py", "--timeout=60", "-q"],
            "Adversarial Quality & Purity Suite (Cases A-F)",
            READINESS_STAGE_BUDGETS_S["3. Adversarial Purity & Derivation Integrity"],
        ),
        (
            "4. Declarative Contracts & Schemas",
            [str(python_bin), "tools/lint_contract_schemas.py", "--all"],
            "Declarative Schema & Contract Validation",
            READINESS_STAGE_BUDGETS_S["4. Declarative Contracts & Schemas"],
        ),
        (
            "5. PR Merge Queue & Trunk Lock Governance",
            [str(python_bin), "-m", "pytest", "tests/test_pr_merge_queue_governance.py", "--timeout=60", "-q"],
            "Governed PR Merge Queue & Trunk Lock Suite",
            READINESS_STAGE_BUDGETS_S["5. PR Merge Queue & Trunk Lock Governance"],
        ),
        (
            "6. Resume & Outreach Eval Harness & Promotion Gate",
            [
                str(python_bin),
                "ops_scripts/ci/check_eval_harness_promotion_evidence.py",
                "--run-offline",
                "--out",
                "artifacts/eval_harness/readiness/final_gate_report.json",
            ],
            "Resume & Outreach Eval Harness & Promotion Gate",
            READINESS_STAGE_BUDGETS_S["6. Resume & Outreach Eval Harness & Promotion Gate"],
        ),
        (
            "7. Eval Construct Validity & Unmocked E2E Pinning",
            [str(python_bin), "tools/audit_eval_construct_validity.py", "--verify-strict", "--include-e2e-pin"],
            "Eval Construct Validity & Unmocked E2E Pinning Gate",
            READINESS_STAGE_BUDGETS_S["7. Eval Construct Validity & Unmocked E2E Pinning"],
        ),
        (
            "9. Governance Harmonization & SSOT Drift Audit",
            [str(python_bin), "tools/audit_governance_harmonization.py", "--strict"],
            "Governance Harmonization & SSOT Drift Audit",
            READINESS_STAGE_BUDGETS_S["9. Governance Harmonization & SSOT Drift Audit"],
        ),
        (
            "10. Testing Gaps, Handoff Contracts & Mock Reachability",
            [str(python_bin), "tools/testing_gaps_auditor.py", "--repo-root", str(repo_root)],
            "Testing Gaps, Handoff Contracts & Mock Reachability Gate",
            READINESS_STAGE_BUDGETS_S["10. Testing Gaps, Handoff Contracts & Mock Reachability"],
        ),
        (
            "11. Live Keyless Canary, MCP Vector DB, Graph Portal & Release Gate",
            [
                str(python_bin),
                "tools/live_canary_release_auditor.py",
                "--repo-root",
                str(repo_root),
                "--run-release-gate",
                "--json",
            ],
            "Live Keyless Canary, MCP Vector DB, Graph Portal & Release Gate",
            READINESS_STAGE_BUDGETS_S["11. Live Keyless Canary, MCP Vector DB, Graph Portal & Release Gate"],
        ),
        (
            "12. Drift Scanners & Planted-Defect Proof",
            [str(python_bin), "tools/run_drift_gate.py", "--repo-root", str(repo_root)],
            "Drift Scanners (SSOT, Hardcoding, Eval Counts, Hygiene, Catalog) & Planted-Defect Proof",
            READINESS_STAGE_BUDGETS_S["12. Drift Scanners & Planted-Defect Proof"],
        ),
        (
            "13. Resume Model-Free Preflight",
            [
                str(python_bin),
                "tools/resume_model_free_preflight_gate.py",
                "--repo-root",
                str(repo_root),
                *(["--all"] if full else []),
            ],
            "Resume Model-Free Preflight (deterministic stages and X2 replayed on saved runs, zero model calls)",
            READINESS_STAGE_BUDGETS_S["13. Resume Model-Free Preflight"],
        ),
        (
            "14. Resume Regression Tests",
            [
                str(python_bin),
                "tools/resume_regression_tests_gate.py",
                "--repo-root",
                str(repo_root),
                *(["--all"] if full else []),
            ],
            "Resume Regression Tests (planner, judge contract, packaging and entry tests, zero model calls)",
            READINESS_STAGE_BUDGETS_S["14. Resume Regression Tests"],
        ),
        (
            "15. Changed-Path Tests",
            [
                str(python_bin),
                "tools/changed_path_tests_gate.py",
                "--repo-root",
                str(repo_root),
                *(["--all"] if full else []),
            ],
            "Changed-Path Tests (runtime, research, cost and outreach groups fired by the branch diff; children denied network)",
            READINESS_STAGE_BUDGETS_S["15. Changed-Path Tests"],
        ),
        (
            "8. Diff-Scoped Unmocked Domain Eval Shield",
            shield_cmd,
            "Diff-Scoped Unmocked Domain Eval Shield (Solo Post-Pytest)",
            READINESS_STAGE_BUDGETS_S["8. Diff-Scoped Unmocked Domain Eval Shield"],
        ),
    ]

    runnable: list[tuple[str, list[str], str, int]] = []
    early_records: dict[str, dict[str, Any]] = {}
    halted = False
    for stage_name, argv, desc, timeout_s in stage_defs:
        now_iso = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
        if required_stage_set is not None and stage_name not in required_stage_set:
            print(f"--> [LANE_EXEMPT] {desc} (Lane {effective_lane} exemption)")
            categories[stage_name] = (True, f"Exempt under Lane {effective_lane}")
            early_records[stage_name] = {"stage_name": stage_name, "status": "LANE_EXEMPT", "started_at_utc": now_iso, "finished_at_utc": now_iso}
            continue

        if stage_name in prior_passed:
            print(f"--> [REUSED_PASS] {desc} (skipped via --recheck-failed-only)")
            categories[stage_name] = (True, "Reused prior PASS stage receipt")
            early_records[stage_name] = {"stage_name": stage_name, "status": "REUSED_PASS", "started_at_utc": now_iso, "finished_at_utc": now_iso}
            continue

        target_ok, target_err = _verify_stage_target_exists(argv, repo_root)
        if not target_ok or argv is None:
            err_msg = target_err or "Mandatory readiness stage command missing"
            print(f"    [FAIL] {desc} ({err_msg})")
            categories[stage_name] = (False, err_msg)
            early_records[stage_name] = {
                "stage_name": stage_name, "status": "FAIL", "started_at_utc": now_iso, "finished_at_utc": now_iso,
                "failure_kind": "failure",
            }
            if fail_fast:
                print("    [FAIL-FAST] Halting readiness run on first stage failure.")
                halted = True
                break
            continue
        runnable.append((stage_name, argv, desc, timeout_s))

    run_records = {} if halted else _run_readiness_stages(runnable, repo_root, categories, fail_fast=fail_fast, dry_run=dry_run)
    stage_records.extend(
        rec for name, *_ in stage_defs if (rec := early_records.get(name) or run_records.get(name)) is not None
    )

    all_passed = all(passed for passed, _ in categories.values()) and len(categories) == len(stage_defs)
    host = {"load_at_start": run_load_start, "load_at_end": host_load_snapshot()}
    failures_by_kind: dict[str, list[str]] = {kind: [] for kind in FAILURE_KINDS}
    for rec in stage_records:
        if rec.get("status") == "FAIL":
            failures_by_kind.setdefault(str(rec.get("failure_kind") or "failure"), []).append(str(rec["stage_name"]))

    if not dry_run:
        with contextlib.suppress(Exception):
            receipt_dir.mkdir(parents=True, exist_ok=True)
            receipt_payload = {
                "branch": eff_branch,
                "head_commit_sha": head_sha,
                "timestamp_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                "dry_run": False,
                "effective_lane": effective_lane,
                "lane_name": lane_name,
                "batch_advisories": batch_advisories,
                "total_stages": len(stage_defs),
                "stages_evaluated": len(stage_records),
                "host": host,
                "failures_by_kind": failures_by_kind,
                "stages": stage_records,
                "terminal_outcome": "PASS" if all_passed else "FAIL",
            }
            receipt_path.write_text(json.dumps(receipt_payload, indent=2) + "\n", encoding="utf-8")
    else:
        with contextlib.suppress(Exception):
            receipt_dir.mkdir(parents=True, exist_ok=True)
            dry_preview_path = receipt_dir / f"local_main_readiness_{slug}_dry_run_preview.json"
            dry_payload = {
                "branch": eff_branch,
                "head_commit_sha": head_sha,
                "timestamp_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                "dry_run": True,
                "effective_lane": effective_lane,
                "lane_name": lane_name,
                "batch_advisories": batch_advisories,
                "total_stages": len(stage_defs),
                "stages_evaluated": len(stage_records),
                "stages": stage_records,
                "terminal_outcome": "DRY_RUN_PREVIEW" if all_passed else "FAIL",
            }
            dry_preview_path.write_text(json.dumps(dry_payload, indent=2) + "\n", encoding="utf-8")

    # Summary report
    print("\n" + "=" * 76)
    print("  MAIN READINESS GATE SUMMARY")
    print("=" * 76)
    records_by_name = {str(rec.get("stage_name")): rec for rec in stage_records}
    for cat_name, (passed, details) in categories.items():
        st = "[PASS]" if passed else "[FAIL]"
        print(f"  {cat_name:<46} {st}")
        if not passed:
            rec = records_by_name.get(cat_name, {})
            if rec.get("timeout_summary"):
                print(f"      | {rec['timeout_summary']}")
            lines = details.splitlines()
            for l in lines[-6:]:
                print(f"      | {l}")

    print("-" * 76)
    if all_passed:
        print("  RESULT: LOCAL MAIN READINESS GATE PASSED")
        print("  Feature branch is verified and READY for local-main merge.")
        print("=" * 76 + "\n")
        return 0
    else:
        print("  RESULT: LOCAL MAIN READINESS GATE FAILED", file=sys.stderr)
        print("  Feature branch is NOT READY for merge into local-main.", file=sys.stderr)
        print("=" * 76 + "\n", file=sys.stderr)
        return 1


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Authoritative Tier 2 Local Main Readiness Gate.")
    parser.add_argument("--repo-root", default=".", help="Root of repository")
    parser.add_argument("--branch", default=None, help="Branch name being qualified")
    parser.add_argument("--fail-fast", action="store_true", help="Halt on first stage failure")
    parser.add_argument(
        "--recheck-failed-only",
        action="store_true",
        help="Only re-execute stages that failed in prior run",
    )
    parser.add_argument("--full", action="store_true", help="Run full readiness suite")
    parser.add_argument("--dry-run", action="store_true", help="Simulate readiness verification")
    args = parser.parse_args(argv)
    repo_root = Path(args.repo_root).resolve()
    run_kwargs: dict[str, Any] = {
        "branch": args.branch,
        "fail_fast": args.fail_fast,
        "recheck_failed_only": args.recheck_failed_only,
        "dry_run": args.dry_run,
        "full": args.full,
    }
    if args.dry_run:
        return verify_main_readiness(repo_root, **run_kwargs)
    install_stack_dump_handler()
    # R-LEASE: serialize with this repository's other heavy gates (never another repository's); inherited when a promoter already holds it.
    with HostGateLease(HOST_GATE_LEASE_NAME) as lease:
        if lease.wait_seconds >= 1.0:
            print(f"[host-gate] acquired after {lease.wait_seconds:.1f}s in queue (not charged to any stage budget)")
        return verify_main_readiness(repo_root, **run_kwargs)


if __name__ == "__main__":
    sys.exit(main())
