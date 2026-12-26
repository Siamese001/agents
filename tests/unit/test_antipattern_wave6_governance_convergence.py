"""Unit tests for Wave 6: Cutover, Cleanup, and Continuous Architecture Governance.

Verifies:
1. tools/verify_release_gate.py executes and emits canonical release receipts and manifests.
2. tools/lint_architecture_boundaries.py enforces domain storage isolation, sys.path purity, and layer boundaries.
3. AST detection correctly catches synthetic violations of concrete storage imports, layer leaks, and sys.path mutations.
4. Repository configuration runs warning-free without Pydantic deprecation or pytest config warnings.
5. All 6 Wave test suites exist and maintain full architectural convergence.
"""

from __future__ import annotations

import ast
import json
from pathlib import Path
import pytest

from tools.bounded_execution import remaining_budget
from tools.lint_architecture_boundaries import (
    FORBIDDEN_STORAGE_MODULES,
    check_domain_storage_isolation,
    check_layer_boundaries,
    check_sys_path_purity,
    run_architecture_linter,
)
from tools.verify_release_gate import (
    RELEASE_GATE_MARGIN_S,
    WAVE_TEST_FILES,
    execute_release_gate,
    get_git_metadata,
    release_gate_inner_sum_s,
    run_antipattern_wave_suites,
)


# The outreach parity check runs inside this process, so no subprocess cap bounds it (about 5s on a quiet host).
PARITY_CHECK_ALLOWANCE_S = 60


def _release_gate_test_limit_s() -> float:
    """Time limit for the test that runs the whole gate: above the sum of the gate's own caps, inside any parent's.

    Alone, the limit must hold the gate's Tier 1 and linter caps, or pytest kills the test before a slow step can
    report itself. Under a parent that set a deadline (the release gate runs this file as a wave suite) the limit
    is what is left of that deadline, so a hang still fails here, with a traceback, and not as a killed suite.
    """
    alone = release_gate_inner_sum_s(n_wave_suites=0) + PARITY_CHECK_ALLOWANCE_S
    return max(1.0, remaining_budget(alone, margin_s=RELEASE_GATE_MARGIN_S))


@pytest.mark.timeout(_release_gate_test_limit_s())
def test_release_gate_receipt_and_manifest_generation(tmp_path: Path) -> None:
    """Verify release gate generates valid, cryptographically attested receipt and manifest.

    No wave suite is nested here: this file is itself one of the release gate's wave suites, so a nested pytest
    child repeated a suite the enclosing gate already runs, and its start-up and run (10.5s at load 11 on 12/18)
    were charged to this test's 60s per-test limit inside readiness stage 11 (it timed out there on 12/17).

    This test must stay first in the file: its limit is computed at collection from the time then left.
    """
    repo_root = Path(__file__).resolve().parent.parent.parent
    receipt = execute_release_gate(
        repo_root,
        output_dir=tmp_path,
        keep_going=True,
        wave_suites=[],
        run_full_suite=False,
    )

    failed = [(c["check_name"], c["duration_seconds"], c["violations"]) for c in receipt["checks"] if c["status"] != "PASSED"]
    assert receipt["gate_name"] == "SOVEREIGN_PLATFORM_RELEASE_GATE"
    assert receipt["wave"] == 6
    assert receipt["status"] == "PASSED", failed
    assert receipt["all_passed"] is True, failed
    assert "receipt_digest" in receipt
    assert len(receipt["receipt_digest"]) == 64
    check_names = [c["check_name"] for c in receipt["checks"]]
    assert check_names[0] == "Tier 1 Pre-Commit Quality Gate"
    assert any(name.startswith("Architectural Boundaries Linter") for name in check_names)
    assert any(name.startswith("Outreach Engine Rigor Parity Gate") for name in check_names)
    assert not any(name.startswith("Anti-Pattern Unit Suite") for name in check_names)

    # Verify receipt file on disk
    receipt_file = tmp_path / "release_receipt.json"
    assert receipt_file.exists()
    loaded_receipt = json.loads(receipt_file.read_text(encoding="utf-8"))
    assert loaded_receipt["receipt_digest"] == receipt["receipt_digest"]

    # Verify manifest file on disk
    manifest_file = tmp_path / "release_manifest.json"
    assert manifest_file.exists()
    manifest = json.loads(manifest_file.read_text(encoding="utf-8"))
    assert manifest["manifest_type"] == "RELEASE_MANIFEST"
    assert manifest["receipt_sha256"] == receipt["receipt_digest"]
    assert manifest["status"] == "PASSED", failed
    assert manifest["checks_total"] == len(receipt["checks"]) == manifest["checks_passed"]


def test_wave_test_files_presence() -> None:
    """Ensure all 6 anti-pattern remediation wave test suites exist."""
    repo_root = Path(__file__).resolve().parent.parent.parent
    assert len(WAVE_TEST_FILES) == 6
    for rel_path in WAVE_TEST_FILES:
        path = repo_root / rel_path
        assert path.exists(), f"Wave test suite missing: {rel_path}"


def test_git_metadata_extraction() -> None:
    """Ensure git metadata helper extracts branch and SHA without throwing."""
    repo_root = Path(__file__).resolve().parent.parent.parent
    meta = get_git_metadata(repo_root)
    assert "branch" in meta
    assert "commit_sha" in meta
    assert len(meta["commit_sha"]) > 0


def test_lint_architecture_boundaries_clean_repo() -> None:
    """Ensure the active repository passes all continuous architecture boundary checks."""
    repo_root = Path(__file__).resolve().parent.parent.parent
    results = run_architecture_linter(repo_root)
    assert results["is_clean"] is True
    assert results["status"] == "PASS"
    assert results["total_violation_count"] == 0
    assert results["checks"]["domain_storage_isolation"]["status"] == "PASS"
    assert results["checks"]["layer_boundaries"]["status"] == "PASS"
    assert results["checks"]["sys_path_purity"]["status"] == "PASS"
    assert "file_budgets" not in results["checks"]


def test_lint_layer_boundaries_catches_leaks(tmp_path: Path) -> None:
    """Verify AST scanner detects CLI framework and concrete persistence leaks in orchestration services."""
    services_dir = tmp_path / "agents" / "orchestration" / "services"
    services_dir.mkdir(parents=True)
    bad_file = services_dir / "bad_layer.py"
    bad_file.write_text(
        "import argparse\n"
        "import sqlite3\n",
        encoding="utf-8",
    )

    violations = check_layer_boundaries(services_dir)
    assert len(violations) == 2
    assert any("argparse" in v for v in violations)
    assert any("sqlite3" in v for v in violations)


def test_lint_domain_storage_isolation_catches_violations(tmp_path: Path) -> None:
    """Verify AST scanner detects forbidden concrete storage imports in domain services."""
    domain_dir = tmp_path / "agents" / "orchestration" / "services"
    domain_dir.mkdir(parents=True)
    violation_file = domain_dir / "bad_service.py"
    violation_file.write_text(
        "import sqlite3\n"
        "from agents.persistence.sqlite.state_repository import SqliteStateRepository\n",
        encoding="utf-8",
    )

    violations = check_domain_storage_isolation(tmp_path)
    assert len(violations) >= 2
    assert any("sqlite3" in v for v in violations)
    assert any("SqliteStateRepository" in v or "agents.persistence.sqlite" in v for v in violations)


def test_lint_sys_path_purity_catches_mutations(tmp_path: Path) -> None:
    """Verify AST scanner detects sys.path modifications."""
    prod_dir = tmp_path / "agents" / "orchestration"
    prod_dir.mkdir(parents=True)
    bad_file = prod_dir / "bad_path.py"
    bad_file.write_text(
        "import sys\n"
        "sys.path.insert(0, '/tmp/hack')\n"
        "sys.path.append('/tmp/hack2')\n",
        encoding="utf-8",
    )

    violations = check_sys_path_purity(tmp_path)
    assert len(violations) == 2
    assert any("Forbidden sys.path.insert() call" in v for v in violations)
    assert any("Forbidden sys.path.append() call" in v for v in violations)


def test_wave_suite_runner_fails_closed_on_a_missing_suite() -> None:
    """A wave suite that is not on disk is a FAILED check (no subprocess), so the receipt cannot pass over it."""
    repo_root = Path(__file__).resolve().parent.parent.parent
    missing = "tests/unit/test_antipattern_wave_missing_on_purpose.py"
    results = run_antipattern_wave_suites(repo_root, target_suites=[missing])
    assert len(results) == 1
    assert results[0].status == "FAILED"
    assert results[0].violations == [f"File not found: {missing}"]
    assert run_antipattern_wave_suites(repo_root, target_suites=[]) == []
