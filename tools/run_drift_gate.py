#!/usr/bin/env python3
"""Tier 2 Stage 12: drift scanners plus planted-defect proof, run in parallel.

Runs the configuration-drift auditors that previously only ran when an operator
launched an on-demand automation, and proves they still catch known planted
defects. A scanner that silently goes blind fails this stage.

Each check runs under `run_bounded` (own process group, nested deadline, SIGUSR1 stack dump on expiry), so a
slow check fails alone with rc 124 and a stack tail while the other checks still report. The standalone CLI
takes the agents-only heavy-gate lease first; under the readiness gate it inherits the parent's lease.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Sequence

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from tools.bounded_execution import (  # noqa: E402
    HostGateLease,
    failure_tail,
    install_stack_dump_handler,
    remaining_budget,
    run_bounded,
)

PLANTED_DEFECT_SUITE = "tests/unit/test_drift_gate_planted_defects.py"

# Per-check caps (R-SSOT). Not raised by the timeout nesting repair: these checks take ~2s on an idle host and
# only exceeded the caps under host overload, which the host lease now serializes. Re-measure before changing.
DRIFT_CHECK_BUDGETS_S: dict[str, int] = {
    "render_automation_catalog": 60,
    "ssot_boundary_auditor": 240,
    "validate_eval_rubrics": 180,
    "storage_worktree_hygiene": 180,
    "planted_defect_suite": 240,
}
# Two workers (was one per check): five concurrent Python scanners amplified host overload into timeouts.
DRIFT_GATE_MAX_WORKERS = 2
# Seconds kept back from an inherited deadline so this gate can still print its report.
DRIFT_GATE_REPORT_MARGIN_S = 10
HOST_GATE_LEASE_NAME = "agents-drift-gate"


def drift_checks(repo_root: Path, python_bin: str) -> list[tuple[str, list[str], int]]:
    root = str(repo_root)
    b = DRIFT_CHECK_BUDGETS_S
    return [
        ("automation catalog single-source parity", [python_bin, "tools/render_automation_catalog.py", "--repo-root", root, "--check"], b["render_automation_catalog"]),
        ("SSOT boundaries, hardcoding & config sprawl", [python_bin, "tools/ssot_boundary_auditor.py", "--repo-root", root, "--json"], b["ssot_boundary_auditor"]),
        ("eval rubrics & holdout data counts", [python_bin, "tools/validate_eval_rubrics.py", "--repo-root", root, "--json"], b["validate_eval_rubrics"]),
        ("storage, bytecode & ephemeral sprawl hygiene", [python_bin, "tools/storage_worktree_hygiene.py", "--repo-root", root, "--json"], b["storage_worktree_hygiene"]),
        ("planted-defect proof (scanners must catch seeded bugs)", [python_bin, "-m", "pytest", PLANTED_DEFECT_SUITE, "-q", "-p", "no:cacheprovider", "--timeout=120"], b["planted_defect_suite"]),
    ]


def worst_case_makespan_s(budgets: Sequence[int], workers: int = DRIFT_GATE_MAX_WORKERS) -> int:
    """Wall clock if every check runs to its cap, scheduled in order onto `workers` threads (pool.map order)."""
    finish = [0] * max(1, workers)
    for cap in budgets:
        idx = finish.index(min(finish))
        finish[idx] += int(cap)
    return max(finish)


def _run(name: str, argv: list[str], cwd: Path, timeout: int) -> dict[str, object]:
    env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1")
    budget = remaining_budget(float(timeout), margin_s=DRIFT_GATE_REPORT_MARGIN_S)
    if budget <= 1.0:
        return {"check": name, "passed": False, "seconds": 0.0, "rc": 124, "timed_out": True,
                "tail": [f"skipped: parent deadline exhausted ({budget:.1f}s left of {timeout}s cap)"]}
    res = run_bounded(argv, timeout_s=budget, label=name, cwd=cwd, env=env, tail_bytes=65536)
    if res.ok:
        tail = (res.stdout_tail + "\n" + res.stderr_tail).strip().splitlines()[-8:]
    else:
        tail = failure_tail(res, max_chars=6000).splitlines()[-80:]
    return {"check": name, "passed": res.ok, "seconds": res.duration_s, "rc": res.rc, "timed_out": res.timed_out,
            "budget_s": round(budget, 1), "tail": tail}


def run_drift_gate(repo_root: Path = REPO_ROOT) -> dict[str, object]:
    root = repo_root.resolve()
    venv_py = root / ".venv" / "bin" / "python"
    python_bin = str(venv_py) if venv_py.exists() else sys.executable
    checks = drift_checks(root, python_bin)
    with ThreadPoolExecutor(max_workers=min(DRIFT_GATE_MAX_WORKERS, len(checks))) as pool:
        results = list(pool.map(lambda c: _run(c[0], c[1], root, c[2]), checks))
    passed = all(bool(r["passed"]) for r in results)
    return {"status": "PASS" if passed else "FAIL", "is_clean": passed, "checks": results}


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo-root", type=Path, default=REPO_ROOT)
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)
    install_stack_dump_handler()
    with HostGateLease(HOST_GATE_LEASE_NAME) as lease:
        if lease.wait_seconds >= 1.0:
            print(f"[host-gate] drift gate acquired after {lease.wait_seconds:.1f}s in queue", file=sys.stderr)
        host_gate = {"inherited": lease.inherited, "wait_seconds": lease.wait_seconds}
        report = run_drift_gate(args.repo_root)
    report["host_gate"] = host_gate
    if args.json:
        print(json.dumps(report, indent=2))
    else:
        for r in report["checks"]:  # type: ignore[union-attr]
            print(f"  [{'PASS' if r['passed'] else 'FAIL'}] {r['check']} ({r['seconds']}s)")
            if not r["passed"]:
                for ln in r["tail"]:
                    print(f"      | {ln}")
        print(f"[{report['status']}] drift gate")
    return 0 if report["is_clean"] else 1


if __name__ == "__main__":
    sys.exit(main())
