#!/usr/bin/env python3
"""Tier 2 Stage 12: drift scanners plus planted-defect proof, run in parallel.

Runs the configuration-drift auditors that previously only ran when an operator
launched an on-demand automation, and proves they still catch known planted
defects. A scanner that silently goes blind fails this stage.
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Sequence

REPO_ROOT = Path(__file__).resolve().parents[1]

PLANTED_DEFECT_SUITE = "tests/unit/test_drift_gate_planted_defects.py"


def drift_checks(repo_root: Path, python_bin: str) -> list[tuple[str, list[str], int]]:
    root = str(repo_root)
    return [
        ("automation catalog single-source parity", [python_bin, "tools/render_automation_catalog.py", "--repo-root", root, "--check"], 60),
        ("SSOT boundaries, hardcoding & config sprawl", [python_bin, "tools/ssot_boundary_auditor.py", "--repo-root", root, "--json"], 240),
        ("eval rubrics & holdout data counts", [python_bin, "tools/validate_eval_rubrics.py", "--repo-root", root, "--json"], 180),
        ("storage, bytecode & ephemeral sprawl hygiene", [python_bin, "tools/storage_worktree_hygiene.py", "--repo-root", root, "--json"], 180),
        ("planted-defect proof (scanners must catch seeded bugs)", [python_bin, "-m", "pytest", PLANTED_DEFECT_SUITE, "-q", "-p", "no:cacheprovider", "--timeout=120"], 240),
    ]


def _run(name: str, argv: list[str], cwd: Path, timeout: int) -> dict[str, object]:
    env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1")
    t0 = time.time()
    try:
        proc = subprocess.run(argv, cwd=cwd, env=env, capture_output=True, text=True, timeout=timeout, shell=False)
        ok, tail = proc.returncode == 0, (proc.stdout + "\n" + proc.stderr).strip().splitlines()[-8:]
    except subprocess.TimeoutExpired:
        ok, tail = False, [f"timed out after {timeout}s"]
    return {"check": name, "passed": ok, "seconds": round(time.time() - t0, 2), "tail": tail}


def run_drift_gate(repo_root: Path = REPO_ROOT) -> dict[str, object]:
    root = repo_root.resolve()
    venv_py = root / ".venv" / "bin" / "python"
    python_bin = str(venv_py) if venv_py.exists() else sys.executable
    checks = drift_checks(root, python_bin)
    with ThreadPoolExecutor(max_workers=len(checks)) as pool:
        results = list(pool.map(lambda c: _run(c[0], c[1], root, c[2]), checks))
    passed = all(bool(r["passed"]) for r in results)
    return {"status": "PASS" if passed else "FAIL", "is_clean": passed, "checks": results}


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo-root", type=Path, default=REPO_ROOT)
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)
    report = run_drift_gate(args.repo_root)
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
