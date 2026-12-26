#!/usr/bin/env python3
"""Unified Sidecar Automation Entrypoint for Agents Repository Assurance Workflows.

Provides fail-closed repository containment, deterministic launch-mode detection
(`run_button` vs `pasted`), read-only preflight classification (`COMPLETE`, `PARKED`,
`BLOCKED`, `NEEDS_WORKTREE`), governed worktree provisioning, `--stage-only` PR
staging (never mutating `main`), and durable gitignored run receipts under
`<primary_root>/.local/sidecar_runs/<agent_id>/<run_id>/receipt.json`.

One run is one folder: `preflight.json` (always written) and the terminal `receipt.json` share the run id. Every
receipt is bound to the commit and tree state of the checkout that was judged, the launch mode, and a SHA-256 digest
of each check's captured output; the binding rules live in `tools/audit_sidecar_receipts.py`, which also audits them.

How a check is judged: its report is found wherever it sits in the output (not only when stdout is one JSON object),
every verdict-bearing field in it counts, and exit code 0 is `PASS` only with affirmative evidence. A defect the
tool reported is `FAIL` whatever else happened; `BLOCKED` (time limit, crash, unread input, nothing judged) comes
from structured evidence, never from words in a log line. A remediation worktree is whatever git lists as a worktree
of this repository, and `STAGED` needs the run's own provision manifest plus a staged manifest at the worktree HEAD.
`PARKED` records what it was parked over; only a human-queue park closes a run cleanly.
"""
from __future__ import annotations

import argparse
from dataclasses import dataclass, field
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import subprocess
import sys
import tempfile
import time
from typing import Any, Callable, Mapping, Sequence
import xml.etree.ElementTree as ElementTree

sys.dont_write_bytecode = True
os.environ.setdefault("PYTHONDONTWRITEBYTECODE", "1")

_SCRIPT_REPO_HINT = Path(__file__).resolve().parents[1]
if str(_SCRIPT_REPO_HINT) not in sys.path:
    sys.path.insert(0, str(_SCRIPT_REPO_HINT))

from tools.pr_governance_core.common import (  # noqa: E402
    bootstrap_shared_venv,
    sanitized_git_env,
    slugify_branch,
)
from tools.audit_sidecar_receipts import (  # noqa: E402
    PARK_HUMAN_QUEUE,
    PREFLIGHT_FILENAME,
    PREFLIGHT_SCHEMA_VERSION,
    PROVISION_FILENAME,
    RECEIPT_FILENAME,
    RECEIPT_SCHEMA_VERSION,
    STAGED_PREFLIGHT_OUTCOMES,
    TERMINAL_OUTCOMES,
    derive_park_basis,
    load_preflight_record,
    load_provision_manifest,
    provision_binding_findings,
    seal,
    sha256_file,
    validate_preflight_record,
    validate_receipt,
)
from tools.bounded_execution import failure_tail, run_bounded  # noqa: E402
from tools.live_canary_release_auditor import OPENAI_CLI_CANARY_PILLAR, VECTOR_DB_PROBE_TIMEOUT_S  # noqa: E402
from tools.run_drift_gate import DRIFT_CHECK_BUDGETS_S  # noqa: E402
from tools.verify_main_readiness import READINESS_STAGE_BUDGETS_S  # noqa: E402

# Caps for checks that also run inside a Tier 2 gate come from that gate's table (R-SSOT) instead of being
# restated here with smaller values that killed the check before the gate's own limit could.
_CANARY_STAGE = "11. Live Keyless Canary, MCP Vector DB, Graph Portal & Release Gate"

bootstrap_shared_venv(_SCRIPT_REPO_HINT)

ALL_PHASES = ("detect", "preflight", "provision", "stage", "receipt")

# Where a checkout of this repository may sit. Remediation happens only under `.worktrees/`; a Claude desktop
# session checkout under `.claude/worktrees/` may run the read-only phases (detect, preflight, receipt).
CHECKOUT_PRIMARY = "primary"
CHECKOUT_REMEDIATION_WORKTREE = "remediation_worktree"
CHECKOUT_CLAUDE_DESKTOP_WORKTREE = "claude_desktop_worktree"


class RepoContainmentError(RuntimeError):
    """Raised when execution occurs outside the `agents` repository checkout or worktrees."""


class ReceiptExistsError(RuntimeError):
    """Raised when a run id already carries a terminal receipt that must not be overwritten."""


class ReceiptBindingError(ValueError):
    """Raised when a receipt would break the binding rules in `tools/audit_sidecar_receipts.py`."""


class RunIdResolutionError(ValueError):
    """Raised when a phase that continues a run cannot tell which run it belongs to."""


@dataclass(frozen=True)
class CheckSpec:
    """Declarative specification for one preflight check command."""

    name: str
    kind: str  # "script" | "pytest" | "callable_floor"
    target: str
    args: tuple[str, ...] = ()
    timeout_s: int = 180
    classifier: str = "default"


@dataclass(frozen=True)
class AgentSpec:
    """Canonical launch specification for one of the 7 Agents assurance workflows."""

    agent_id: str
    agent_slug: str
    default_title: str
    checks: tuple[CheckSpec, ...]
    # Test directories (or single test files) this agent owns. Every test file under them that no pytest check of
    # this agent is handed lands in the preflight record's `not_run` section, so `COMPLETE` never reads as "tested".
    owned_test_roots: tuple[str, ...] = ()
    # `(path prefix, reason)` pairs for owned tests that are left out on purpose; the longest matching prefix wins.
    not_run_reasons: tuple[tuple[str, str], ...] = ()


NOT_RUN_DEFAULT_REASON = (
    "NOT_SELECTED: outside this agent's preflight slice (time budget on an unattended run); preflight never executes it"
)
_TEST_FILE_GLOBS = ("test_*.py", "*_test.py")
_TEST_DIR_SKIP_PARTS = frozenset({"__pycache__", "_archived_obsolete"})

# `python -c` body every pytest check runs through. It refuses name lookups and connects to anything but the
# loopback interface before pytest starts, so an unattended preflight cannot reach a live service; a test that
# tries gets an ordinary `gaierror` / `ConnectionRefusedError`. In-process only: it does not follow a test into
# the subprocesses that test starts.
_PYTEST_OFFLINE_BOOTSTRAP = """
import errno, ipaddress, socket, sys

_MSG = 'blocked by the sidecar preflight: outbound network is off for unattended test runs'

def _local(host):
    if host is None:
        return True
    if isinstance(host, (bytes, bytearray)):
        host = bytes(host).decode('ascii', 'replace')
    host = str(host)
    if host in ('', 'localhost', '0.0.0.0', '::'):
        return True
    try:
        return ipaddress.ip_address(host.split('%')[0]).is_loopback
    except ValueError:
        return False

def _inet(sock):
    return sock.family in (socket.AF_INET, socket.AF_INET6)

_getaddrinfo, _connect, _connect_ex = socket.getaddrinfo, socket.socket.connect, socket.socket.connect_ex

def _guard_getaddrinfo(host, *args, **kwargs):
    if not _local(host):
        raise socket.gaierror(socket.EAI_NONAME, f'{_MSG} (lookup of {host!r})')
    return _getaddrinfo(host, *args, **kwargs)

def _guard_connect(self, address):
    if _inet(self) and isinstance(address, tuple) and not _local(address[0]):
        raise ConnectionRefusedError(errno.ECONNREFUSED, f'{_MSG} (connect to {address[0]!r})')
    return _connect(self, address)

def _guard_connect_ex(self, address):
    if _inet(self) and isinstance(address, tuple) and not _local(address[0]):
        return errno.ECONNREFUSED
    return _connect_ex(self, address)

socket.getaddrinfo = _guard_getaddrinfo
socket.socket.connect = _guard_connect
socket.socket.connect_ex = _guard_connect_ex

import pytest
sys.exit(pytest.main(sys.argv[1:]))
"""


def pytest_path_args(args: Sequence[str]) -> list[str]:
    """Positional test paths in a pytest check's arguments (option values after `-p` are not paths)."""
    out: list[str] = []
    for idx, arg in enumerate(args):
        if arg.startswith("-") or (idx > 0 and args[idx - 1] == "-p") or arg in out:
            continue
        out.append(arg)
    return out


def _under(path: str, prefix: str) -> bool:
    prefix = prefix.rstrip("/")
    return path == prefix or path.startswith(prefix + "/")


def _reason_for(path: str, reasons: Sequence[tuple[str, str]]) -> tuple[str, bool]:
    """`(reason, declared_for_this_file)` for one owned test path that preflight does not run."""
    best: tuple[str, str] | None = None
    for prefix, reason in reasons:
        if (_under(path, prefix) or path.startswith(prefix + "::")) and (best is None or len(prefix) > len(best[0])):
            best = (prefix, reason)
    if best is None:
        return NOT_RUN_DEFAULT_REASON, False
    return best[1], best[0].split("::")[0].endswith(".py")


def compute_test_coverage(spec: AgentSpec, exec_root: Path) -> dict[str, Any]:
    """What this agent owns under its test roots against what its pytest checks are handed.

    Returns `{"test_coverage": {...counts...}, "not_run": [{"directory", "file_count", "reason"}, ...]}`. A file
    counts as run only when a pytest check names it or a directory above it and no `--ignore=` covers it; single
    tests removed with `--deselect=` are listed under `test_coverage.deselected_tests`.
    """
    run_paths: list[str] = []
    ignored: list[str] = []
    deselected: list[str] = []
    for chk in spec.checks:
        if chk.kind != "pytest":
            continue
        run_paths.extend(p.rstrip("/") for p in pytest_path_args(chk.args))
        ignored.extend(a.split("=", 1)[1].rstrip("/") for a in chk.args if a.startswith("--ignore="))
        deselected.extend(a.split("=", 1)[1] for a in chk.args if a.startswith("--deselect="))

    owned: list[str] = []
    missing_roots: list[str] = []
    for root in spec.owned_test_roots:
        base = exec_root / root
        if base.is_file():
            found = [root.rstrip("/")]
        elif base.is_dir():
            found = sorted(
                {
                    f.relative_to(exec_root).as_posix()
                    for pattern in _TEST_FILE_GLOBS
                    for f in base.rglob(pattern)
                    if f.is_file() and not _TEST_DIR_SKIP_PARTS.intersection(f.parts)
                }
            )
        else:
            missing_roots.append(root)
            found = []
        owned.extend(f for f in found if f not in owned)

    def _runs(path: str) -> bool:
        return any(_under(path, p) for p in run_paths) and not any(_under(path, p) for p in ignored)

    groups: dict[tuple[str, str], dict[str, Any]] = {}
    not_run_total = 0
    for path in owned:
        if _runs(path):
            continue
        not_run_total += 1
        reason, per_file = _reason_for(path, spec.not_run_reasons)
        directory = path.rsplit("/", 1)[0] if "/" in path else "."
        entry = groups.setdefault((directory, reason), {"directory": directory, "file_count": 0, "reason": reason})
        entry["file_count"] += 1
        if per_file:
            entry.setdefault("files", []).append(path)
    not_run = [groups[key] for key in sorted(groups)]
    not_run.extend(
        {"directory": root, "file_count": 0, "reason": "MISSING_ROOT: owned test root does not exist in this checkout"}
        for root in missing_roots
    )
    return {
        "test_coverage": {
            "owned_test_roots": list(spec.owned_test_roots),
            "owned_test_files": len(owned),
            "run_test_files": len(owned) - not_run_total,
            "not_run_test_files": not_run_total,
            "deselected_tests": [
                {"nodeid": nodeid, "reason": _reason_for(nodeid, spec.not_run_reasons)[0]} for nodeid in deselected
            ],
        },
        "not_run": not_run,
    }


AGENT_SPECS: dict[str, AgentSpec] = {
    "agents-architecture-cost-governance": AgentSpec(
        agent_id="agents-architecture-cost-governance",
        agent_slug="architecture-cost",
        default_title="fix(governance): remediate architecture boundaries and token budgets",
        checks=(
            CheckSpec(
                name="ssot_boundary_auditor",
                kind="script",
                target="tools/ssot_boundary_auditor.py",
                args=("--repo-root", "{exec_root}", "--include-ratchet-backlog", "--json"),
                timeout_s=DRIFT_CHECK_BUDGETS_S["ssot_boundary_auditor"],
            ),
            CheckSpec(
                name="cost_token_budget_auditor",
                kind="script",
                target="tools/cost_token_budget_auditor.py",
                args=("--repo-root", "{exec_root}", "--json", "--strict"),
                timeout_s=120,
            ),
            CheckSpec(
                name="storage_worktree_hygiene",
                kind="script",
                target="tools/storage_worktree_hygiene.py",
                args=("--repo-root", "{exec_root}", "--json"),
                timeout_s=DRIFT_CHECK_BUDGETS_S["storage_worktree_hygiene"],
            ),
            CheckSpec(
                name="audit_governance_harmonization",
                kind="script",
                target="tools/audit_governance_harmonization.py",
                args=("--repo-root", "{exec_root}", "--strict", "--json-only"),
                timeout_s=120,
            ),
            CheckSpec(
                name="zero_bugfix_constraint_gate",
                kind="callable_floor",
                target="tools/zero_bugfix_constraint_gate.py",
                timeout_s=60,
            ),
            CheckSpec(
                name="validate_sidecar_separation",
                kind="script",
                target="tools/validate_sidecar_separation.py",
                args=("--repo-root", "{exec_root}", "--json"),
                timeout_s=60,
            ),
            CheckSpec(
                name="lint_contract_schemas",
                kind="script",
                target="tools/lint_contract_schemas.py",
                args=("--all", "--repo-root", "{exec_root}"),
                timeout_s=120,
            ),
            CheckSpec(
                name="lint_secrets",
                kind="script",
                target="tools/lint_secrets.py",
                args=("--all", "--repo-root", "{exec_root}"),
                timeout_s=120,
            ),
            CheckSpec(
                name="benchmark_macbook_runtime",
                kind="script",
                target="tools/benchmark_macbook_runtime.py",
                args=("--iterations", "5", "--assert-gates"),
                timeout_s=120,
            ),
            CheckSpec(
                name="architecture_cost_pytest",
                kind="pytest",
                target="tests/unit/test_ssot_centralization_auditor.py",
                args=(
                    "tests/unit/test_ssot_centralization_auditor.py",
                    "tests/unit/test_evals_and_budget_full_parity.py",
                    "tests/macbook_runtime",
                    "-q",
                    "-p",
                    "no:cacheprovider",
                    "--timeout=60",
                ),
                # Measured 364s under load (the 240s limit was hit inside tests/macbook_runtime); limit is 3x.
                timeout_s=1100,
            ),
        ),
        owned_test_roots=(
            "tests/macbook_runtime",
            "tests/unit",
        ),
    ),
    "agents-core-runtime-orchestration": AgentSpec(
        agent_id="agents-core-runtime-orchestration",
        agent_slug="core-runtime-orchestration",
        default_title="fix(agents): remediate core runtime orchestration contracts",
        checks=(
            CheckSpec(
                name="agent_runtime_auditor",
                kind="script",
                target="tools/agent_runtime_auditor.py",
                args=("--repo-root", "{exec_root}", "--json"),
                timeout_s=120,
            ),
            CheckSpec(
                name="core_runtime_pytest",
                kind="pytest",
                target="tests/test_unified_agent_architecture.py",
                args=(
                    "tests/test_unified_agent_architecture.py",
                    "tests/test_hook_dispatch.py",
                    "tests/test_hitl_governance_enforcement.py",
                    "tests/test_hitl_confidence_bayesian_scoring.py",
                    "-q",
                    "-p",
                    "no:cacheprovider",
                    "--timeout=60",
                ),
                timeout_s=240,
            ),
            CheckSpec(
                name="core_runtime_integration_pytest",
                kind="pytest",
                target="tests/integration",
                args=(
                    "tests/integration",
                    "-q",
                    "-p",
                    "no:cacheprovider",
                    "--timeout=180",
                ),
                # Measured 48s under load (load average 17); limit is 5x.
                timeout_s=240,
            ),
        ),
        owned_test_roots=(
            "tests/integration",
            "tests/test_unified_agent_architecture.py",
            "tests/test_hook_dispatch.py",
            "tests/test_hitl_governance_enforcement.py",
            "tests/test_hitl_confidence_bayesian_scoring.py",
        ),
    ),
    "agents-graph-retrieval-qrels-assurance": AgentSpec(
        agent_id="agents-graph-retrieval-qrels-assurance",
        agent_slug="graph-retrieval-qrels",
        default_title="fix(retrieval): remediate graph hygiene, deduplication, consolidation, and promotion",
        checks=(
            CheckSpec(
                name="run_graph_hygiene_full_audit",
                kind="script",
                target="tools/run_graph_hygiene_full_audit.py",
                args=("--repo-root", "{exec_root}", "--producer", "agent", "--include-tests", "--json"),
                timeout_s=600,
                classifier="graph_hygiene_full_audit",
            ),
        ),
    ),
    "agents-domain-synthesis-pipelines": AgentSpec(
        agent_id="agents-domain-synthesis-pipelines",
        agent_slug="domain-synthesis-pipelines",
        default_title="fix(pipelines): remediate domain synthesis, vocab symmetry, and v2 spine contracts",
        checks=(
            CheckSpec(
                name="e2e_functionality_auditor",
                kind="script",
                target="tools/e2e_functionality_auditor.py",
                args=("--repo-root", "{exec_root}", "--read-only", "--json"),
                timeout_s=180,
            ),
            CheckSpec(
                name="lint_prompt_validator_vocab_symmetry",
                kind="script",
                target="tools/lint_prompt_validator_vocab_symmetry.py",
                args=("--repo-root", "{exec_root}", "--json"),
                timeout_s=90,
            ),
            CheckSpec(
                name="lint_apps_rg_domain_literals",
                kind="script",
                target="tools/lint_apps_rg_domain_literals.py",
                args=("--repo-root", "{exec_root}"),
                timeout_s=90,
            ),
            CheckSpec(
                name="lint_no_jd_overfitting",
                kind="script",
                target="tools/lint_no_jd_overfitting.py",
                args=("--all", "--repo-root", "{exec_root}", "--json"),
                timeout_s=90,
            ),
            CheckSpec(
                name="run_e2e_authoritative_smoke",
                kind="script",
                target="ops_scripts/run_e2e_authoritative_smoke.py",
                args=("--repo-root", "{exec_root}", "--read-only"),
                timeout_s=240,
            ),
            CheckSpec(
                name="domain_synthesis_pytest",
                kind="pytest",
                target="tests/unit/test_e2e_and_retrieval_full_parity.py",
                args=(
                    "tests/unit/test_e2e_and_retrieval_full_parity.py",
                    "tests/unit/test_domain_synthesis_auditor_v2_spine_rigor.py",
                    "tests/unit/test_lint_prompt_validator_vocab_symmetry.py",
                    "-q",
                    "-p",
                    "no:cacheprovider",
                    "--timeout=180",
                ),
                # Measured 347s under load (these tests run whole-repository auditors in process); limit is 3x.
                timeout_s=1080,
            ),
            CheckSpec(
                name="outreach_engine_pytest",
                kind="pytest",
                target="outreach_engine/tests",
                args=(
                    "outreach_engine/tests",
                    "-q",
                    "-p",
                    "no:cacheprovider",
                    "--timeout=180",
                ),
                # Measured 582s under load for 790 tests; limit is 3x. It was one check with the three files above at 300s.
                timeout_s=1800,
            ),
            CheckSpec(
                name="domain_readers_pytest",
                kind="pytest",
                target="tests/unit/infrastructure/test_career_record_reader.py",
                args=(
                    "tests/unit/infrastructure/test_career_record_reader.py",
                    "tests/unit/infrastructure/test_base_resume_reader.py",
                    "-q",
                    "-p",
                    "no:cacheprovider",
                    "--timeout=60",
                ),
                # Measured 21s under load, 12s of it tests.
                timeout_s=120,
            ),
            CheckSpec(
                name="resume_engine_contract_pytest",
                kind="pytest",
                target="resume_graph_engine/tests/unit/apps_rg/runtime/contracts",
                args=(
                    "resume_graph_engine/tests/unit/apps_rg/runtime/contracts",
                    "resume_graph_engine/tests/unit/apps_rg/runtime/spine",
                    "resume_graph_engine/tests/unit/apps_rg/runtime/test_spine_contracts.py",
                    "resume_graph_engine/tests/unit/apps_rg/test_spine_contracts_facade.py",
                    "resume_graph_engine/tests/unit/apps_rg/runtime/test_graph_evidence_contract.py",
                    "resume_graph_engine/tests/unit/apps_rg/runtime/test_offline_contract_status.py",
                    "resume_graph_engine/tests/unit/apps_rg/test_run_output_contract.py",
                    "resume_graph_engine/tests/unit/apps_rg/test_bare_pipeline_contract.py",
                    "resume_graph_engine/tests/unit/apps_rg/test_app_agent_contract.py",
                    "resume_graph_engine/tests/unit/apps_rg/test_section_contract_bundles_wave5.py",
                    "resume_graph_engine/tests/unit/apps_rg/test_evidence_contract_authority_scopes.py",
                    "resume_graph_engine/tests/unit/apps_rg/test_layout_path_and_lane_contracts.py",
                    "resume_graph_engine/tests/unit/apps_rg/test_x1d_canonical_contract_hash_parity.py",
                    "resume_graph_engine/tests/unit/apps_rg/test_functional_hotspot_contract_inventory.py",
                    "resume_graph_engine/tests/unit/apps_rg/test_selector_skip_contract.py",
                    "resume_graph_engine/tests/unit/apps_rg/test_prompt_caching_contracts.py",
                    "resume_graph_engine/tests/unit/apps_rg/test_headline_pillar_contract.py",
                    "resume_graph_engine/tests/unit/apps_rg/test_unify_bullet_slot_contract.py",
                    "resume_graph_engine/tests/unit/apps_rg/test_exec_summary_allocated_claims_contract.py",
                    "resume_graph_engine/tests/unit/apps_rg/test_executive_summary_x1d_judge_contract.py",
                    "resume_graph_engine/tests/unit/apps_rg/test_role_episode_x1d_judge_contract.py",
                    "resume_graph_engine/tests/unit/apps_rg/test_r1b_uwg_receipt_contract_parity_w10b.py",
                    "resume_graph_engine/tests/unit/apps_rg/test_apps_research_bridge_contract_gate.py",
                    "-q",
                    "-p",
                    "no:cacheprovider",
                    "--timeout=180",
                ),
                # Measured 78s under load.
                timeout_s=300,
            ),
            CheckSpec(
                name="resume_engine_enforcement_pytest",
                kind="pytest",
                target="resume_graph_engine/tests/unit/apps_rg/enforcement",
                args=(
                    "resume_graph_engine/tests/unit/apps_rg/enforcement",
                    "resume_graph_engine/tests/unit/apps_rg/runtime/validators",
                    "resume_graph_engine/tests/unit/apps_rg/validators",
                    "resume_graph_engine/tests/unit/apps_rg/test_l0_wiring_gaps.py",
                    "resume_graph_engine/tests/unit/apps_rg/runtime/test_live_judge_only_guard.py",
                    "resume_graph_engine/tests/unit/apps_rg/runtime/test_runtime_boundary.py",
                    "resume_graph_engine/tests/unit/apps_rg/runtime/test_model_free_preflight.py",
                    "resume_graph_engine/tests/unit/apps_rg/runtime/test_model_free_preflight_checks.py",
                    "resume_graph_engine/tests/unit/apps_rg/runtime/test_product_fail_closed_p0.py",
                    "resume_graph_engine/tests/unit/apps_rg/runtime/test_graph_projection_fails_closed.py",
                    "-q",
                    "-p",
                    "no:cacheprovider",
                    "--timeout=180",
                ),
                # Measured 234s under load; limit is 3x.
                timeout_s=720,
            ),
            CheckSpec(
                name="resume_engine_final_review_pytest",
                kind="pytest",
                target="resume_graph_engine/tests/unit/apps_rg/runtime/test_operator_voice_signoff.py",
                args=(
                    "resume_graph_engine/tests/unit/apps_rg/runtime/test_operator_voice_signoff.py",
                    "resume_graph_engine/tests/end_to_end/test_operator_voice_signoff_e2e.py",
                    "resume_graph_engine/tests/unit/apps_rg/test_final_resume_assembly_aggregate_judge_x2.py",
                    "resume_graph_engine/tests/unit/apps_rg/test_final_resume_assembly_gap.py",
                    "resume_graph_engine/tests/unit/apps_rg/test_full_resume_llm_coherence.py",
                    "resume_graph_engine/tests/unit/apps_rg/evals/test_final_resume_output_review.py",
                    "resume_graph_engine/tests/unit/apps_rg/runtime/review",
                    "resume_graph_engine/tests/unit/apps_rg/runtime/judges",
                    "resume_graph_engine/tests/unit/apps_rg/test_coherence_plan_evidence.py",
                    "resume_graph_engine/tests/unit/apps_rg/runtime/test_evaluation_assurance.py",
                    "resume_graph_engine/tests/unit/apps_rg/test_judge_no_synthetic_scores.py",
                    "resume_graph_engine/tests/unit/apps_rg/test_judge_quote_every_verdict.py",
                    "-q",
                    "-p",
                    "no:cacheprovider",
                    "--timeout=180",
                ),
                # Measured 266s under load; limit is 3x.
                timeout_s=840,
            ),
            CheckSpec(
                name="resume_engine_exit_pytest",
                kind="pytest",
                target="resume_graph_engine/tests/unit/apps_rg/runtime/exit",
                args=(
                    "resume_graph_engine/tests/unit/apps_rg/runtime/exit",
                    "resume_graph_engine/tests/unit/apps_rg/runtime/mandatory_outputs",
                    "resume_graph_engine/tests/unit/apps_rg/test_cli_exit_codes.py",
                    "resume_graph_engine/tests/unit/apps_rg/test_cli_exit_codes_whole_run.py",
                    "resume_graph_engine/tests/unit/apps_rg/test_whole_run_exit_authority.py",
                    "resume_graph_engine/tests/unit/apps_rg/test_judge_reliability_exit.py",
                    "resume_graph_engine/tests/unit/apps_rg/test_one_spine_exit_receipt_w6.py",
                    "resume_graph_engine/tests/unit/apps_rg/test_modular_phase1_allow_non_allow_exit_zero.py",
                    "resume_graph_engine/tests/unit/apps_rg/test_r1b_post_exit_ingestion_eligibility.py",
                    "resume_graph_engine/tests/unit/apps_rg/test_resume_package_x3_offline_rollup_not_exit_x3.py",
                    "resume_graph_engine/tests/unit/apps_rg/test_resume_package_x3_generation_status.py",
                    "resume_graph_engine/tests/unit/apps_rg/test_post_x3_completion.py",
                    "resume_graph_engine/tests/unit/apps_rg/test_section_x3_finalize.py",
                    "resume_graph_engine/tests/unit/apps_rg/test_mandatory_run_outputs.py",
                    "resume_graph_engine/tests/unit/apps_rg/test_r1b_whole_run_lookup_w9.py",
                    "-q",
                    "-p",
                    "no:cacheprovider",
                    "--timeout=180",
                ),
                # Measured 124s under load.
                timeout_s=480,
            ),
        ),
        owned_test_roots=(
            "outreach_engine/tests",
            "resume_graph_engine/tests",
            "tests/unit/infrastructure/test_career_record_reader.py",
            "tests/unit/infrastructure/test_base_resume_reader.py",
            "tests/unit/test_e2e_and_retrieval_full_parity.py",
            "tests/unit/test_domain_synthesis_auditor_v2_spine_rigor.py",
            "tests/unit/test_lint_prompt_validator_vocab_symmetry.py",
        ),
        not_run_reasons=(
            (
                "resume_graph_engine/tests/apps_research",
                "RUN_BY_OTHER_AGENT: the agents-research-intelligence-handoff preflight runs this directory, this one does not",
            ),
            (
                "resume_graph_engine/tests/unit/apps_research",
                "RUN_BY_OTHER_AGENT: the agents-research-intelligence-handoff preflight runs this directory, this one does not",
            ),
            (
                "resume_graph_engine/tests/unit/apps_rg/test_product_evidence_authority_contract.py",
                "NEEDS_GRAPH_PROJECTION: fails in a fresh checkout with 'projection stale: input manifest digest mismatch' on the built skills graph",
            ),
            (
                "resume_graph_engine/tests/unit/apps_rg/runtime/test_c03_fail_closed_w4.py",
                "NEEDS_GRAPH_PROJECTION: fails in a fresh checkout with 'projection stale: input manifest digest mismatch' on the built skills graph",
            ),
        ),
    ),
    "agents-evals-flywheel-assurance": AgentSpec(
        agent_id="agents-evals-flywheel-assurance",
        agent_slug="evals-flywheel-assurance",
        default_title="fix(evals): remediate judge rubrics and apply flywheel fixes",
        checks=(
            CheckSpec(
                name="validate_eval_rubrics",
                kind="script",
                target="tools/validate_eval_rubrics.py",
                args=("--repo-root", "{exec_root}", "--json"),
                timeout_s=120,
            ),
            CheckSpec(
                name="lint_production_purity",
                kind="script",
                target="tools/lint_production_purity.py",
                args=("--all", "--repo-root", "{exec_root}"),
                timeout_s=120,
            ),
            CheckSpec(
                name="audit_eval_construct_validity",
                kind="script",
                target="tools/audit_eval_construct_validity.py",
                args=("--repo-root", "{exec_root}", "--verify-strict", "--include-e2e-pin"),
                timeout_s=120,
            ),
            CheckSpec(
                name="loophole_redteam_auditor",
                kind="script",
                target="tools/loophole_redteam_auditor.py",
                args=("--repo-root", "{exec_root}", "--verify-strict", "--counterfactual-self-test"),
                timeout_s=180,
            ),
            CheckSpec(
                name="verify_fix_eval_pinning",
                kind="script",
                target="tools/verify_fix_eval_pinning.py",
                args=("--repo-root", "{exec_root}", "--require-branch-test", "--json"),
                timeout_s=120,
            ),
            CheckSpec(
                name="run_diff_scoped_eval_shield",
                kind="script",
                target="tools/run_diff_scoped_eval_shield.py",
                args=("--repo-root", "{exec_root}", "--all"),
                timeout_s=180,
            ),
            CheckSpec(
                name="testing_gaps_auditor",
                kind="script",
                target="tools/testing_gaps_auditor.py",
                args=("--repo-root", "{exec_root}", "--include-uncovered-backlog"),
                timeout_s=180,
            ),
            CheckSpec(
                name="audit_multi_ssot_judge_gate_drift",
                kind="script",
                target="tools/audit_multi_ssot_judge_gate_drift.py",
                args=("--repo-root", "{exec_root}"),
                timeout_s=120,
            ),
            CheckSpec(
                name="run_ide_judge_drift",
                kind="script",
                target="ops_scripts/run_ide_judge_drift.py",
                args=("--check-preflight", "--require-sealed-receipt"),
                timeout_s=90,
                classifier="ide_judge_drift",
            ),
            CheckSpec(
                name="run_eval_flywheel_cycle",
                kind="script",
                target="tools/run_eval_flywheel_cycle.py",
                args=(
                    "--repo-root",
                    "{exec_root}",
                    "--sandbox",
                    "--emit-next-hitl-question",
                    "--fail-on-pending-action",
                    "--harvest-borderline",
                    "--json",
                ),
                timeout_s=120,
                classifier="eval_flywheel_cycle",
            ),
            CheckSpec(
                name="evals_flywheel_pytest",
                kind="pytest",
                target="tests/unit/test_flywheel_hitl_dispatcher.py",
                args=(
                    "tests/unit/test_flywheel_hitl_dispatcher.py",
                    "tests/unit/test_evals_flywheel_fail_closed_preflight.py",
                    "-q",
                    "-p",
                    "no:cacheprovider",
                    "--timeout=60",
                ),
                timeout_s=240,
            ),
            CheckSpec(
                name="evals_apps_eval_pytest",
                kind="pytest",
                target="apps_eval/tests",
                args=(
                    "apps_eval/tests",
                    "-q",
                    "-p",
                    "no:cacheprovider",
                    "--timeout=60",
                ),
                # Measured 51s under load.
                timeout_s=300,
            ),
            CheckSpec(
                name="evals_adversarial_pytest",
                kind="pytest",
                target="tests/adversarial",
                args=(
                    "tests/adversarial",
                    "-q",
                    "-p",
                    "no:cacheprovider",
                    "--timeout=180",
                ),
                # Measured 108s under load; two tests audit the whole repository and take 80s or more each.
                timeout_s=600,
            ),
            CheckSpec(
                name="evals_judge_flywheel_e2e_pytest",
                kind="pytest",
                target="tests/end_to_end/test_ai_sdlc_eval_shield_e2e.py",
                args=(
                    "tests/end_to_end/test_ai_sdlc_eval_shield_e2e.py",
                    "tests/end_to_end/test_ai_sdlc_full_gate_lifecycle_e2e.py",
                    "tests/end_to_end/test_flywheel_hitl_remediation_e2e.py",
                    "tests/end_to_end/test_ide_judge_drift_and_promotion_gate_e2e.py",
                    "tests/end_to_end/test_judge_studio_construct_validity_e2e.py",
                    "tests/end_to_end/test_judge_v3_calibration_alignment_e2e.py",
                    "tests/end_to_end/test_judge_v3_outreach_and_research_e2e.py",
                    "tests/end_to_end/test_unified_eval_flywheel_v2_e2e.py",
                    "tests/end_to_end/test_wave4_eval_flywheel_e2e_fault_injection.py",
                    "-q",
                    "-p",
                    "no:cacheprovider",
                    "--timeout=180",
                ),
                # Measured 194s under load; limit is 3x.
                timeout_s=600,
            ),
            CheckSpec(
                name="evals_pipeline_scale_e2e_pytest",
                kind="pytest",
                target="tests/end_to_end/test_exec_summary_v2_multi_jd_e2e.py",
                args=(
                    "tests/end_to_end/test_exec_summary_v2_multi_jd_e2e.py",
                    "tests/end_to_end/test_ibm_partner_and_graph_promotion_hygiene.py",
                    "tests/end_to_end/test_narrative_and_headline_v2_multi_jd_scale.py",
                    "-q",
                    "-p",
                    "no:cacheprovider",
                    "--timeout=180",
                ),
                # Measured 264s under load; limit is 3x.
                timeout_s=840,
            ),
        ),
        owned_test_roots=(
            "apps_eval/tests",
            "tests/adversarial",
            "tests/end_to_end",
            "tests/unit/test_flywheel_hitl_dispatcher.py",
            "tests/unit/test_evals_flywheel_fail_closed_preflight.py",
        ),
        not_run_reasons=(
            (
                "tests/end_to_end/test_qrels_studio_and_calibration_e2e.py",
                "NEEDS_LOCAL_DATA: needs data/qrels/qrels_authentic_candidate_pool.v1.json, which is gitignored and absent from a fresh checkout",
            ),
        ),
    ),
    "agents-research-intelligence-handoff": AgentSpec(
        agent_id="agents-research-intelligence-handoff",
        agent_slug="research-intelligence-handoff",
        default_title="fix(research): remediate research airlocks and cross-engine handoffs",
        checks=(
            CheckSpec(
                name="apps_research_auditor",
                kind="script",
                target="tools/apps_research_auditor.py",
                args=("--repo-root", "{exec_root}", "--read-only", "--json"),
                timeout_s=120,
            ),
            CheckSpec(
                name="research_intelligence_pytest",
                kind="pytest",
                target="tests/test_research_retrieval_engine.py",
                args=(
                    "tests/test_research_retrieval_engine.py",
                    "tests/test_governed_research_lineage.py",
                    "tests/test_research_boundary_policy.py",
                    "-q",
                    "-p",
                    "no:cacheprovider",
                    "--timeout=60",
                ),
                timeout_s=240,
            ),
            CheckSpec(
                name="research_brief_pytest",
                kind="pytest",
                target="tests/unit/apps_research",
                args=(
                    "tests/unit/apps_research",
                    "-q",
                    "-p",
                    "no:cacheprovider",
                    "--timeout=60",
                ),
                # Measured 67s under load; limit is 3.5x.
                timeout_s=240,
            ),
            CheckSpec(
                name="research_engine_handoff_pytest",
                kind="pytest",
                target="resume_graph_engine/tests/apps_research",
                args=(
                    "resume_graph_engine/tests/apps_research",
                    "resume_graph_engine/tests/unit/apps_research",
                    "-q",
                    "-p",
                    "no:cacheprovider",
                    "--timeout=180",
                ),
                # Measured 23s and 58s under load in two runs.
                timeout_s=300,
            ),
        ),
        owned_test_roots=(
            "tests/unit/apps_research",
            "resume_graph_engine/tests/apps_research",
            "resume_graph_engine/tests/unit/apps_research",
            "tests/test_research_retrieval_engine.py",
            "tests/test_governed_research_lineage.py",
            "tests/test_research_boundary_policy.py",
        ),
    ),
    "agents-live-canary-release-certification": AgentSpec(
        agent_id="agents-live-canary-release-certification",
        agent_slug="live-canary-release",
        default_title="fix(release): remediate live canary, mcp server, and release certification",
        checks=(
            CheckSpec(
                name="live_canary_release_auditor",
                kind="script",
                target="tools/live_canary_release_auditor.py",
                args=("--repo-root", "{exec_root}", "--preflight-readiness", "--run-release-gate", "--json"),
                timeout_s=READINESS_STAGE_BUDGETS_S[_CANARY_STAGE],
                classifier="live_canary_release",
            ),
            CheckSpec(
                name="verify_graph_explorer_gate",
                kind="script",
                target="tools/verify_graph_explorer_gate.py",
                args=(),
                timeout_s=120,
            ),
            CheckSpec(
                name="verify_graph_explorer_gate_standalone",
                kind="script",
                target="tools/verify_graph_explorer_gate.py",
                args=("--standalone",),
                timeout_s=120,
            ),
            CheckSpec(
                name="live_canary_pytest",
                kind="pytest",
                target="tests/unit/test_live_canary_release_auditor.py",
                args=(
                    "tests/unit/test_live_canary_release_auditor.py",
                    "tests/unit/test_vector_db_mcp_server.py",
                    "-q",
                    "-p",
                    "no:cacheprovider",
                    "--timeout=180",
                ),
                # The live stdio test carries its own marker (probe budget + 30s). The rest measured 157s under
                # load (255s beside another test run), and the offline-mode auditor test alone took 118s, past the former
                # 60s per-test limit.
                timeout_s=VECTOR_DB_PROBE_TIMEOUT_S + 30 + 600,
            ),
        ),
        owned_test_roots=(
            "tests/unit/test_live_canary_release_auditor.py",
            "tests/unit/test_vector_db_mcp_server.py",
        ),
    ),
}


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _generate_run_id() -> str:
    return f"{datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')}-{secrets.token_hex(3)}"


def _git_env() -> dict[str, str]:
    """Git environment for identity queries: no inherited GIT_* redirection and no injected `-c` configuration."""
    return {k: v for k, v in sanitized_git_env().items() if not k.startswith("GIT_CONFIG_")}


def _git_query(cwd: Path, args: Sequence[str], *, timeout_s: int = 10) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", *args],
        cwd=str(cwd),
        env=_git_env(),
        capture_output=True,
        text=True,
        shell=False,
        timeout=timeout_s,
        check=False,
    )


def _checkout_location(toplevel: Path, primary_root: Path) -> str | None:
    """Where `toplevel` sits relative to `primary_root` by path alone (says nothing about what the directory is)."""
    top, primary = Path(toplevel).resolve(), Path(primary_root).resolve()
    if top == primary:
        return CHECKOUT_PRIMARY
    if (primary / ".worktrees").resolve() in top.parents:
        return CHECKOUT_REMEDIATION_WORKTREE
    if (primary / ".claude" / "worktrees").resolve() in top.parents:
        return CHECKOUT_CLAUDE_DESKTOP_WORKTREE
    return None


def checkout_identity_problem(checkout: Path, primary_root: Path) -> str | None:
    """Why git does not call `checkout` a worktree of the repository at `primary_root` (`None` when it does).

    Proven with git, never by path: the directory is its own toplevel (a plain directory resolves upward to the
    repository around it), its git common dir is the primary's (an unrelated repository has its own), and the
    primary lists it in `git worktree list`.
    """
    top, primary = Path(checkout).resolve(), Path(primary_root).resolve()
    try:
        toplevel, owner = _derive_git_roots(top)
        if toplevel != top:
            return f"'{top}' is not a git checkout of its own (git resolves it to '{toplevel}')"
        if owner != primary:
            return f"'{top}' belongs to the repository at '{owner}', not to '{primary}'"
        if top == primary:
            return None
        listing = _git_query(primary, ["worktree", "list", "--porcelain"], timeout_s=30)
    except RepoContainmentError as exc:
        return str(exc)
    except (OSError, subprocess.SubprocessError) as exc:
        return f"git could not be asked about '{top}': {type(exc).__name__}: {exc}"
    registered = {
        Path(line[len("worktree "):]).resolve() for line in listing.stdout.splitlines() if line.startswith("worktree ")
    }
    if listing.returncode != 0 or top not in registered:
        return f"'{top}' is not a registered worktree of '{primary}'"
    return None


def classify_checkout(toplevel: Path, primary_root: Path) -> str | None:
    """Name the kind of checkout `toplevel` is for `primary_root`, or `None` when it is not an accepted one.

    The location decides the kind; git decides whether the directory is a checkout of this repository at all, so
    an unrelated repository or a plain directory placed under `.worktrees/` is `None`, not a remediation worktree.
    """
    kind = _checkout_location(toplevel, primary_root)
    if kind in (CHECKOUT_REMEDIATION_WORKTREE, CHECKOUT_CLAUDE_DESKTOP_WORKTREE):
        return None if checkout_identity_problem(toplevel, primary_root) else kind
    return kind


def git_checkout_state(checkout: Path, *, primary_root: Path | None = None) -> dict[str, Any]:
    """HEAD commit and clean/dirty tree state of `checkout`: what a receipt says was judged.

    `tree_state` is `dirty` when tracked files are modified or untracked (non-ignored) files exist, and `unknown`
    when git cannot answer, so an unreadable checkout is never recorded as clean.
    """
    state: dict[str, Any] = {
        "checkout": str(checkout),
        "checkout_kind": classify_checkout(checkout, primary_root) if primary_root is not None else None,
        "head_sha": None,
        "tree_state": "unknown",
        "dirty_tracked_count": None,
        "untracked_count": None,
    }
    try:
        head = _git_query(checkout, ["rev-parse", "HEAD"])
        status = _git_query(checkout, ["status", "--porcelain", "--untracked-files=normal"], timeout_s=120)
    except (OSError, subprocess.SubprocessError):
        return state
    sha = head.stdout.strip()
    if head.returncode == 0 and re.fullmatch(r"[0-9a-f]{40}", sha):
        state["head_sha"] = sha
    if status.returncode == 0:
        lines = [ln for ln in status.stdout.splitlines() if ln.strip()]
        untracked = sum(1 for ln in lines if ln.startswith("??"))
        state["dirty_tracked_count"] = len(lines) - untracked
        state["untracked_count"] = untracked
        state["tree_state"] = "dirty" if lines else "clean"
    return state


def _derive_git_roots(target_dir: Path) -> tuple[Path, Path]:
    """Return `(toplevel, primary_root)` for `target_dir` or raise `RepoContainmentError`."""
    if not target_dir.is_dir():
        raise RepoContainmentError(f"REPO_CONTAINMENT_ERROR: directory does not exist: {target_dir}")
    top_proc = _git_query(target_dir, ["rev-parse", "--show-toplevel"])
    if top_proc.returncode != 0 or not top_proc.stdout.strip():
        raise RepoContainmentError(
            f"REPO_CONTAINMENT_ERROR: cwd '{target_dir}' is outside a git repository."
        )
    toplevel = Path(top_proc.stdout.strip()).resolve()
    common_proc = _git_query(toplevel, ["rev-parse", "--path-format=absolute", "--git-common-dir"])
    if common_proc.returncode != 0 or not common_proc.stdout.strip():
        raise RepoContainmentError(
            f"REPO_CONTAINMENT_ERROR: unable to resolve git-common-dir for '{toplevel}'."
        )
    common_dir = Path(common_proc.stdout.strip()).resolve()
    primary_root = common_dir.parent if common_dir.name == ".git" else common_dir
    return toplevel, primary_root


def resolve_repo_roots(
    cwd: Path | None = None,
    *,
    expected_primary_root: Path | None = None,
) -> tuple[Path, Path]:
    """Resolve `(exec_root, primary_root)` via git and fail closed outside this `agents` repo."""
    if expected_primary_root is None:
        _, canonical_primary = _derive_git_roots(_SCRIPT_REPO_HINT)
    else:
        canonical_primary = Path(expected_primary_root).resolve()

    effective_cwd = (cwd or Path.cwd()).resolve()
    toplevel, primary_root = _derive_git_roots(effective_cwd)
    if primary_root != canonical_primary:
        raise RepoContainmentError(
            f"REPO_CONTAINMENT_ERROR: cwd '{effective_cwd}' resolves to '{primary_root}', expected '{canonical_primary}'."
        )
    if expected_primary_root is None and primary_root.name != "agents":
        raise RepoContainmentError(
            f"REPO_CONTAINMENT_ERROR: expected 'agents' primary repo, got '{primary_root.name}'."
        )
    if not (primary_root / "automations" / "prompts").is_dir():
        raise RepoContainmentError(
            f"REPO_CONTAINMENT_ERROR: missing automations/prompts under '{primary_root}'."
        )
    # `primary_root` above comes from the checkout's own git common dir, so a checkout that reaches this line is a
    # real worktree of this repository, not a look-alike path. The location list only limits where one may sit.
    if classify_checkout(toplevel, primary_root) is None:
        raise RepoContainmentError(
            f"REPO_CONTAINMENT_ERROR: checkout '{toplevel}' is outside '{primary_root}', its '.worktrees/' "
            "directory, and its '.claude/worktrees/' directory."
        )
    return toplevel, primary_root


def require_remediation_worktree(worktree: Path, primary_root: Path, *, phase: str) -> Path:
    """Fail closed unless `worktree` is a registered git worktree of this repository under `.worktrees/`.

    The place is checked by path and the identity by git (`checkout_identity_problem`): fixes land only in a
    directory git itself lists as a worktree of the primary checkout.
    """
    wt_dir = Path(worktree).resolve()
    kind = _checkout_location(wt_dir, primary_root)
    if kind == CHECKOUT_PRIMARY:
        raise RepoContainmentError(f"STAGE_ERROR: --phase {phase} cannot operate directly on primary checkout.")
    if kind != CHECKOUT_REMEDIATION_WORKTREE:
        raise RepoContainmentError(
            f"STAGE_ERROR: --phase {phase} needs a remediation worktree under "
            f"'{Path(primary_root).resolve() / '.worktrees'}', got '{wt_dir}'."
        )
    problem = checkout_identity_problem(wt_dir, primary_root)
    if problem:
        raise RepoContainmentError(
            f"STAGE_ERROR: --phase {phase} needs a registered git worktree of this repository as its remediation "
            f"worktree: {problem}"
        )
    return wt_dir


def resolve_python_bin(exec_root: Path, primary_root: Path) -> str:
    """Resolve the shared `.venv/bin/python` interpreter without relying on bare `python3`.

    A worktree normally has no `.venv` of its own, so the primary checkout's is used; the checkout that holds this
    script is the last candidate, which covers a caller that passes a worktree as both roots.
    """
    seen: list[Path] = []
    for base in (exec_root, primary_root, _SCRIPT_REPO_HINT, _script_primary_root()):
        if base is None:
            continue
        resolved = Path(base).resolve()
        if resolved in seen:
            continue
        seen.append(resolved)
        for cand in (resolved / ".venv" / "bin" / "python", resolved / ".venv" / "Scripts" / "python.exe"):
            if cand.is_file() and os.access(cand, os.X_OK):
                return str(cand)
    return sys.executable


def _script_primary_root() -> Path | None:
    """Primary checkout of the repository that holds this script (`None` when git cannot say)."""
    try:
        return _derive_git_roots(_SCRIPT_REPO_HINT)[1]
    except (RepoContainmentError, OSError, subprocess.SubprocessError):
        return None


def build_subprocess_env(
    exec_root: Path,
    agent_id: str,
    base_env: Mapping[str, str] | None = None,
) -> dict[str, str]:
    """Build sanitized subprocess env setting PYTHONDONTWRITEBYTECODE, SIDECAR_AGENT_ID, and PYTHONPATH."""
    env = dict(os.environ if base_env is None else base_env)
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    env["SIDECAR_AGENT_ID"] = agent_id

    pythonpath_parts: list[str] = []
    for candidate in (
        exec_root.resolve(),
        (exec_root / "resume_graph_engine" / "src").resolve(),
        (exec_root / "outreach_engine" / "src").resolve(),
    ):
        if candidate.is_dir():
            c_str = str(candidate)
            if c_str not in pythonpath_parts:
                pythonpath_parts.append(c_str)
    existing = env.get("PYTHONPATH", "")
    if existing:
        for tok in existing.split(os.pathsep):
            if tok and tok not in pythonpath_parts:
                pythonpath_parts.append(tok)
    env["PYTHONPATH"] = os.pathsep.join(pythonpath_parts)
    return env


_CLAUDE_HOST_SESSION_ID_RE = re.compile(r"^local_[0-9a-fA-F-]{36}$")
_CLAUDE_SESSION_RECORD_MAX_BYTES = 16 * 1024 * 1024


def _default_claude_sessions_root() -> Path:
    return Path.home() / "Library" / "Application Support" / "Claude" / "claude-code-sessions"


def _resolve_claude_desktop_run_now(
    env: Mapping[str, str],
    *,
    sessions_root: Path | None = None,
    primary_root: Path | None = None,
) -> str | None:
    """Return the allowlisted scheduled-task id when the Claude desktop host launched this session via "Run now".

    Reads only the host-written session record
    `<sessions_root>/<accountUuid>/<orgUuid>/<CLAUDE_CODE_HOST_SESSION_ID>.json` and requires its
    `scheduledTaskId` to be an `AGENT_SPECS` id and its `cwd` (fallback `originCwd`) to resolve to
    `primary_root` or a path inside it. Interactive sessions carry no `scheduledTaskId`. Fails closed
    (returns `None`) on any malformed id, missing/oversized/unreadable record, or JSON error.
    """
    sid = str(env.get("CLAUDE_CODE_HOST_SESSION_ID") or "").strip()
    if not _CLAUDE_HOST_SESSION_ID_RE.fullmatch(sid):
        return None
    root = Path(sessions_root) if sessions_root is not None else _default_claude_sessions_root()
    try:
        if not root.is_dir():
            return None
        record_path = next(iter(sorted(root.glob(f"*/*/{sid}.json"))), None)
        if record_path is None or not record_path.is_file():
            return None
        if record_path.stat().st_size > _CLAUDE_SESSION_RECORD_MAX_BYTES:
            return None
        record = json.loads(record_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError, ValueError):
        return None
    if not isinstance(record, Mapping):
        return None
    task_id = record.get("scheduledTaskId")
    if not isinstance(task_id, str) or task_id not in AGENT_SPECS:
        return None
    if primary_root is None:
        return None
    raw_cwd = record.get("cwd") or record.get("originCwd")
    if not isinstance(raw_cwd, str) or not raw_cwd.strip():
        return None
    try:
        rec_cwd = Path(raw_cwd).expanduser().resolve()
        repo = Path(primary_root).resolve()
    except (OSError, RuntimeError, ValueError):
        return None
    if rec_cwd != repo and repo not in rec_cwd.parents:
        return None
    return task_id


def _build_launch_policy(launch: str) -> dict[str, Any]:
    is_run_button = launch == "run_button"
    return {
        "allow_ask_question": not is_run_button,
        "allow_brain_implementation_plan": not is_run_button,
        "allow_model_switch_for_judge": not is_run_button,
        "allow_auto_merge_to_main": False,
        "stage_flag": "--stage-only",
        "park_human_items_without_worktree": True,
    }


def detect_launch_mode(
    agent_id: str,
    *,
    exec_root: Path,
    primary_root: Path,
    env: Mapping[str, str] | None = None,
    claude_sessions_root: Path | None = None,
) -> dict[str, Any]:
    """Detect `(A) run_button` vs `(B) pasted` from real runtime metadata (never prompt text)."""
    eff_env = os.environ if env is None else env

    def _finish(launch: str, sidecar_id: str | None, source: str) -> dict[str, Any]:
        return {
            "agent_id": agent_id,
            "agent_slug": AGENT_SPECS[agent_id].agent_slug,
            "launch": launch,
            "sidecar_id": sidecar_id,
            "detection_source": source,
            "repo_root": str(exec_root),
            "primary_repo_root": str(primary_root),
            "in_worktree": exec_root.resolve() != primary_root.resolve(),
            "policy": _build_launch_policy(launch),
        }

    # Claude desktop "Run now": the host app (not the prompt) writes a session record keyed by
    # CLAUDE_CODE_HOST_SESSION_ID carrying `scheduledTaskId`. The task id is reported as-is even if it
    # differs from `agent_id`.
    claude_task_id = _resolve_claude_desktop_run_now(
        eff_env,
        sessions_root=claude_sessions_root,
        primary_root=primary_root,
    )
    if claude_task_id:
        return _finish("run_button", claude_task_id, "claude_desktop:scheduled_task_run")

    return _finish("pasted", None, "default:pasted")


def _atomic_write_json(path: Path, payload: Mapping[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent))
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(dict(payload), fh, indent=2, sort_keys=False)
            fh.write("\n")
        os.replace(tmp_path, path)
    except OSError:
        if tmp_path.exists():
            tmp_path.unlink(missing_ok=True)
        raise


def sidecar_runs_root(primary_root: Path, receipts_root: Path | None = None) -> Path:
    """Receipts directory: `<primary_root>/.local/sidecar_runs` unless an explicit root is given (tests, audits)."""
    if receipts_root is not None:
        return Path(receipts_root).resolve()
    return Path(primary_root).resolve() / ".local" / "sidecar_runs"


def receipt_path_for(
    primary_root: Path, agent_id: str, run_id: str, *, receipts_root: Path | None = None
) -> Path:
    if not re.fullmatch(r"[A-Za-z0-9_.-]+", run_id) or run_id in (".", ".."):
        raise ValueError(f"Invalid run_id '{run_id}': expected [A-Za-z0-9_.-]+.")
    return sidecar_runs_root(primary_root, receipts_root) / agent_id / run_id / RECEIPT_FILENAME


def resolve_open_run_id(primary_root: Path, agent_id: str, *, receipts_root: Path | None = None) -> str | None:
    """Newest run of `agent_id` that a later phase can continue (`None` when there is none).

    A run is open when it has a preflight record and either no receipt, or a `BLOCKED` receipt that a phase after
    preflight left on a preflight that found something to fix: a stage attempt that was blocked is retried under
    the same run, it does not end the run.
    """
    agent_dir = sidecar_runs_root(primary_root, receipts_root) / agent_id
    if not agent_dir.is_dir():
        return None
    open_runs: list[tuple[str, str]] = []
    for run_dir in agent_dir.iterdir():
        if not run_dir.is_dir():
            continue
        record, _err = load_preflight_record(run_dir)
        if record is None:
            continue
        receipt_path = run_dir / RECEIPT_FILENAME
        if receipt_path.is_file():
            try:
                prior = json.loads(receipt_path.read_text(encoding="utf-8"))
            except (OSError, UnicodeDecodeError, json.JSONDecodeError):
                continue
            retryable = (
                isinstance(prior, dict)
                and prior.get("outcome") == "BLOCKED"
                and prior.get("source_phase") not in (None, "preflight")
                and record.get("outcome") in STAGED_PREFLIGHT_OUTCOMES
            )
            if not retryable:
                continue
        open_runs.append((str(record.get("timestamp_utc") or ""), run_dir.name))
    return max(open_runs)[1] if open_runs else None


def _digest_output(stdout: Any, stderr: Any) -> str:
    """SHA-256 over a check's captured stdout and stderr."""
    hasher = hashlib.sha256()
    for label, chunk in (("stdout", stdout), ("stderr", stderr)):
        data = chunk if isinstance(chunk, (bytes, bytearray)) else str(chunk or "").encode("utf-8", errors="replace")
        hasher.update(f"{label}:{len(data)}\n".encode("ascii"))
        hasher.update(bytes(data))
    return hasher.hexdigest()


def _with_output_digest(row: Mapping[str, Any]) -> dict[str, Any]:
    """Give a check row a digest when its producer captured none: the digest then covers the reported result only."""
    out = dict(row)
    if not re.fullmatch(r"[0-9a-f]{64}", str(out.get("output_sha256") or "")):
        canonical = json.dumps(out, sort_keys=True, separators=(",", ":"), default=str)
        out["output_sha256"] = hashlib.sha256(canonical.encode("utf-8")).hexdigest()
        out["output_digest_basis"] = "result_record"
    return out


def _archive_superseded(path: Path) -> dict[str, Any]:
    """Move an earlier file of a reused run id aside (never delete it) and describe what was replaced."""
    try:
        prior = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        prior = None
    digest = sha256_file(path)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    archived = path.with_name(f"{path.stem}.superseded-{stamp}-{secrets.token_hex(3)}{path.suffix}")
    os.replace(path, archived)
    return {
        "archived_as": archived.name,
        "sha256": digest,
        "outcome": prior.get("outcome") if isinstance(prior, dict) else None,
    }


def _guard_existing_receipt(receipt_path: Path) -> bool:
    """`True` when a receipt exists and may be superseded (a `BLOCKED` one); raise for any other terminal receipt."""
    if not receipt_path.is_file():
        return False
    try:
        prior = json.loads(receipt_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        prior = None
    prior_outcome = prior.get("outcome") if isinstance(prior, dict) else None
    if prior_outcome == "BLOCKED":
        return True
    raise ReceiptExistsError(
        f"RECEIPT_EXISTS: run '{receipt_path.parent.name}' already has a terminal receipt "
        f"(outcome {prior_outcome!r}) at {receipt_path}; start a new run instead of reusing its run id."
    )


def _default_reason(outcome: str, parked: Sequence[Mapping[str, Any]], checks: Sequence[Mapping[str, Any]]) -> str | None:
    if outcome == "PARKED":
        parts = [str(item.get("reason")) for item in parked if item.get("reason")]
        return "; ".join(dict.fromkeys(parts)) or None
    if outcome == "BLOCKED":
        parts = [
            f"{row.get('name')}: {str(row.get('reason') or row.get('detail') or row.get('status')).strip()[:300]}"
            for row in checks
            if row.get("status") in ("BLOCKED", "FAIL")
        ]
        return "; ".join(parts) or None
    return None


def write_run_receipt(
    *,
    primary_root: Path,
    agent_id: str,
    run_id: str,
    launch: str,
    outcome: str,
    worktree: str | None = None,
    branch: str | None = None,
    parked: Sequence[Mapping[str, Any]] = (),
    skipped: Sequence[Mapping[str, Any]] = (),
    checks: Sequence[Mapping[str, Any]] = (),
    sidecar_id: str | None = None,
    reason: str | None = None,
    judged: Mapping[str, Any] | None = None,
    source_phase: str = "receipt",
    receipts_root: Path | None = None,
    extra: Mapping[str, Any] | None = None,
) -> tuple[Path, dict[str, Any]]:
    """Atomically write `.local/sidecar_runs/<agent>/<run_id>/receipt.json` outside any worktree.

    The receipt is bound to `judged` (HEAD commit and tree state), the run id, the launch mode, each check's output
    digest, and the preflight record sitting in the same run folder. It is validated against the binding rules
    before it touches disk (`ReceiptBindingError`), and a run id that already has a terminal receipt is refused
    (`ReceiptExistsError`) unless that receipt is `BLOCKED`, which is archived and named in `supersedes`.
    """
    if outcome not in TERMINAL_OUTCOMES:
        raise ValueError(f"Invalid terminal receipt outcome '{outcome}' (expected one of {TERMINAL_OUTCOMES}).")
    out_path = receipt_path_for(primary_root, agent_id, run_id, receipts_root=receipts_root)
    run_dir = out_path.parent
    supersedable = _guard_existing_receipt(out_path)

    check_rows = [_with_output_digest(x) for x in checks]
    parked_rows = [dict(x) for x in parked]
    preflight_ref: dict[str, Any] | None = None
    preflight_path = run_dir / PREFLIGHT_FILENAME
    record: dict[str, Any] | None = None
    if preflight_path.is_file():
        record, _err = load_preflight_record(run_dir)
        preflight_ref = {
            "file": PREFLIGHT_FILENAME,
            "sha256": sha256_file(preflight_path),
            "outcome": record.get("outcome") if record else None,
        }
    payload: dict[str, Any] = {
        "schema_version": RECEIPT_SCHEMA_VERSION,
        "agent_id": agent_id,
        "run_id": run_id,
        "launch": launch,
        "sidecar_id": sidecar_id,
        "outcome": outcome,
        "reason": (reason or "").strip() or _default_reason(outcome, parked_rows, check_rows),
        "source_phase": source_phase,
        "worktree": worktree,
        "branch": branch,
        "judged": dict(judged) if judged is not None else {"checkout": None, "head_sha": None, "tree_state": "unknown"},
        "preflight": preflight_ref,
        "parked": parked_rows,
        "skipped": [dict(x) for x in skipped],
        "checks": check_rows,
        "supersedes": None,
        "timestamp_utc": _utc_now_iso(),
    }
    if outcome == "PARKED":
        # What the run was parked over is read from disk, never taken from the caller: a park over a preflight
        # that found defects, or over nothing at all, is recorded as exactly that.
        payload["park_basis"] = derive_park_basis(
            (record or {}).get("outcome"), has_preflight=preflight_path.is_file(), check_count=len(check_rows)
        )
    if extra:
        payload.update({k: v for k, v in extra.items() if k not in payload})
    if supersedable:
        payload["supersedes"] = {"file": RECEIPT_FILENAME, "sha256": sha256_file(out_path), "outcome": "BLOCKED"}

    sealed = seal(payload)
    _kind, problems = validate_receipt(sealed, run_dir, repo_root=Path(primary_root))
    if problems:
        raise ReceiptBindingError(f"RECEIPT_BINDING_ERROR: refusing to write {outcome} receipt: " + "; ".join(problems))
    if supersedable:
        sealed = seal({**sealed, "supersedes": {"file": RECEIPT_FILENAME, **_archive_superseded(out_path)}})
    _atomic_write_json(out_path, sealed)
    return out_path, sealed


_JSON_DECODER = json.JSONDecoder()
_REPORT_SCAN_MAX_FAILED_ATTEMPTS = 4000


def find_json_reports(text: str) -> list[dict[str, Any]]:
    """Every JSON object printed in `text`, in order, wherever it sits.

    A report does not have to be the whole output: a progress line before it, a log line after it, or a second
    object next to it leave it readable. Each `{` is tried as the start of an object; a decoded object is skipped
    past, so its nested objects are not returned again.
    """
    found: list[dict[str, Any]] = []
    failed = 0
    idx = (text or "").find("{")
    while idx != -1 and failed < _REPORT_SCAN_MAX_FAILED_ATTEMPTS:
        try:
            obj, end = _JSON_DECODER.raw_decode(text, idx)
        except (json.JSONDecodeError, RecursionError):
            failed += 1
            idx = text.find("{", idx + 1)
            continue
        if isinstance(obj, dict):
            found.append(obj)
        idx = text.find("{", end)
    return found


def find_report_objects(text: str) -> list[dict[str, Any]]:
    """Every JSON object in `text` that starts a line, in order.

    A report is printed as its own block: it starts at the beginning of a line. An object in the middle of a log
    line (`processing {item}`) is not one, and braces inside prose cost nothing to skip.
    """
    found: list[dict[str, Any]] = []
    text = text or ""
    idx = text.find("{")
    while idx != -1:
        line_start = text.rfind("\n", 0, idx) + 1
        if text[line_start:idx].strip():
            idx = text.find("{", idx + 1)
            continue
        try:
            obj, end = _JSON_DECODER.raw_decode(text, idx)
        except (json.JSONDecodeError, RecursionError):
            idx = text.find("{", idx + 1)
            continue
        if isinstance(obj, dict):
            found.append(obj)
        idx = text.find("{", end)
    return found


def is_report(obj: Mapping[str, Any]) -> bool:
    """Whether a printed JSON object carries a verdict field, so it is a report and not a log record."""
    return any(key in obj for key in _VERDICT_BEARING_FIELDS)


def reads_json_report(spec: CheckSpec) -> bool:
    """Whether everything this check's report says is read: it is asked for JSON, or its classifier knows its schema.

    Any other script is a text check. Its exit code is its verdict, and a JSON object in its output can only
    contradict a zero exit code (it names a defect or says "not passed"); it can never excuse a non-zero one.
    """
    return expects_json_report(spec) or spec.classifier != "default"


def _primary_report(reports: Sequence[Mapping[str, Any]]) -> Mapping[str, Any] | None:
    """The report among several printed objects: the one that says the most."""
    if not reports:
        return None
    return max(reports, key=lambda r: len(json.dumps(r, default=str)))


def expects_json_report(spec: CheckSpec) -> bool:
    """Whether this check is asked for a JSON report, so that exit code 0 without one proves nothing."""
    return spec.kind == "callable_floor" or (
        spec.kind == "script" and any(a in ("--json", "--json-only") for a in spec.args)
    )


def _execute_single_check(
    spec: CheckSpec,
    *,
    exec_root: Path,
    py_bin: str,
    env: Mapping[str, str],
) -> dict[str, Any]:
    t0 = time.monotonic()
    junit_dir: Path | None = None
    if spec.kind == "callable_floor":
        cmd = [
            py_bin,
            "-B",
            "-c",
            (
                "import json, sys; from pathlib import Path; "
                "from tools.zero_bugfix_constraint_gate import validate_zero_bugfix_constraint_floor; "
                "r = validate_zero_bugfix_constraint_floor(Path(sys.argv[1])); "
                "print(json.dumps(r)); sys.exit(0 if r.get('status') == 'PASS' else 1)"
            ),
            str(exec_root),
        ]
    elif spec.kind == "pytest":
        # pytest's own summary line is cut at the terminal width, which loses the failure reason of any test with
        # a long id. The reason is read from the JUnit report instead, written outside the checkout.
        junit_dir = Path(tempfile.mkdtemp(prefix="sidecar_junit_"))
        cmd = [
            py_bin, "-B", "-c", _PYTEST_OFFLINE_BOOTSTRAP, *spec.args,
            f"--junitxml={junit_dir / _JUNIT_FILENAME}", "-o", "junit_family=xunit2",
        ]
    else:
        script_path = exec_root / spec.target
        if not script_path.is_file():
            detail = f"Missing required check script: {spec.target}"
            return {
                "name": spec.name,
                "command": [py_bin, str(script_path)],
                "exit_code": 127,
                "status": "BLOCKED",
                "reason": f"MISSING_INPUT: {detail}",
                "duration_s": 0.0,
                "detail": detail,
                "output_sha256": _digest_output("", detail),
                "payload": None,
            }
        resolved_args = [a.replace("{exec_root}", str(exec_root)) for a in spec.args]
        cmd = [py_bin, "-B", str(script_path), *resolved_args]

    # R-GROUP / R-TRIAGE / R-CONTAIN: own process group, SIGUSR1 stack dump then group kill on expiry.
    junit_xml = ""
    try:
        res = run_bounded(
            cmd, timeout_s=spec.timeout_s, label=spec.name, cwd=exec_root, env=dict(env), tail_bytes=_CAPTURE_TAIL_BYTES
        )
        if junit_dir is not None:
            junit_file = junit_dir / _JUNIT_FILENAME
            try:
                if junit_file.is_file() and junit_file.stat().st_size <= _JUNIT_MAX_BYTES:
                    junit_xml = junit_file.read_text(encoding="utf-8", errors="replace")
            except OSError:
                junit_xml = ""
    finally:
        if junit_dir is not None:
            shutil.rmtree(junit_dir, ignore_errors=True)
    digest = _digest_output(res.stdout_tail, res.stderr_tail)
    # Only the last bytes of each stream are kept. A stream that fills the cap lost its beginning.
    truncated = any(
        len((tail or "").encode("utf-8", errors="replace")) >= _CAPTURE_TAIL_BYTES
        for tail in (res.stdout_tail, res.stderr_tail)
    )
    if res.timed_out:
        return {
            "name": spec.name,
            "command": cmd,
            "exit_code": 124,
            "status": "BLOCKED",
            "reason": f"TIMEOUT: check exceeded its {spec.timeout_s}s limit",
            "duration_s": round(time.monotonic() - t0, 3),
            "detail": f"Check timed out after {spec.timeout_s}s\n{failure_tail(res, max_chars=2000)}",
            "output_sha256": digest,
            "payload": None,
        }
    if res.rc == 127 and not res.stdout_tail and "failed to start" in res.stderr_tail:
        return {
            "name": spec.name,
            "command": cmd,
            "exit_code": 1,
            "status": "BLOCKED",
            "reason": "INFRASTRUCTURE_CRASH: check process failed to start",
            "duration_s": round(time.monotonic() - t0, 3),
            "detail": f"Subprocess execution error: {res.stderr_tail.strip()}",
            "output_sha256": digest,
            "payload": None,
        }
    return {
        "name": spec.name,
        "command": cmd,
        "exit_code": res.rc,
        "status": "PASS" if res.rc == 0 else "FAIL",
        "duration_s": round(time.monotonic() - t0, 3),
        "detail": "",
        "output_sha256": digest,
        # Read by `_classify_preflight_result` and dropped there: the captured text never reaches a receipt. The
        # classifier finds the report in the text itself (`find_json_reports`).
        "stdout_text": res.stdout_tail or "",
        "stderr_text": res.stderr_tail or "",
        "junit_xml_text": junit_xml,
        "output_truncated": truncated,
        "payload": None,
    }


_CAPTURE_TAIL_BYTES = 8 * 1024 * 1024
_JUNIT_FILENAME = "report.xml"
_JUNIT_MAX_BYTES = 64 * 1024 * 1024
_SUMMARY_ITEM_MAX_CHARS = 240
_SUMMARY_MAX_ITEMS = 8
_RELEASE_GATE_PILLAR = "pillar_4_sequential_release_gate"

# Verdict vocabulary of the called auditors. Anything a report says in a verdict field is sorted into one of these
# before exit code 0 is believed; a word that is in none of them is not a pass.
_VERDICT_BOOL_FIELDS = ("is_clean", "passed", "ok", "success")
_STATUS_FIELDS = ("status", "overall_status", "gate_status")
_COUNT_FIELDS = ("total_gaps", "critical_count", "violation_count", "failure_count")
_DEFECT_LIST_FIELDS = ("gaps", "violations", "failures", "errors", "blockers", "failed_checks")
# Any other spelling of "how many things are wrong": a number above zero under such a key is "not passed".
_NEGATIVE_COUNT_KEY_RE = re.compile(
    r"^(?:total_|num_|n_)?(?:gaps?|violations?|failures?|errors?|blockers?|critical|high)(?:_count|_total|_found)?$"
)
# One level of wrapping some tools put around their verdict.
_WRAPPER_FIELDS = ("summary", "result", "report", "verdict", "overall")
# Rows of sub-checks, as a list or as a mapping of name to row.
_ROW_CONTAINER_FIELDS = ("checks", "results")
_ROW_NAME_FIELDS = ("id", "name", "check_name", "check")
# Severities under which an entry of `issues` / `findings` is a defect even in a report that says it passed.
_BLOCKING_SEVERITIES = frozenset({"CRITICAL", "HIGH", "ERROR", "BLOCKER", "FATAL"})
# A status word that is in no list but plainly says "stopped".
_BLOCKING_STATUS_WORD_RE = re.compile(r"BLOCK|FAIL|ERROR|DENY|DENIED|REJECT|VIOLAT|BROKEN|INVALID")
# A list of faults the tool itself files as infrastructure, not as defects of the code it judged.
_INFRASTRUCTURE_LIST_FIELD = "infrastructure_gaps"
# Lists that some tools also use for advisories: they count as defects unless the same report says it passed.
_ADVISORY_LIST_FIELDS = ("issues", "findings")
_MISSING_INPUT_LIST_FIELDS = ("missing_inputs", "unchecked_inputs", "not_checked")
_PILLAR_ITEM_FIELDS = ("gaps", "violations", "failures", "issues")
_PASS_STATUSES = frozenset({"PASS", "PASSED", "OK", "CLEAN", "SUCCESS", "SUCCEEDED", "VERIFIED", "GREEN"})
_DEFECT_STATUSES = frozenset(
    {"FAIL", "FAILED", "FAILURE", "FINDINGS", "ACTION_REQUIRED", "BACKLOG_ACTION_REQUIRED", "VIOLATIONS", "DIRTY",
     "NOT_CLEAN", "RED", "DRIFT_ALERT"}
)
_CRASH_STATUSES = frozenset({"ERROR", "HARD_FAIL", "CRASHED"})
_NOT_CHECKED_STATUSES = frozenset({"NOT_CHECKED", "MISSING_INPUT"})
_UNFINISHED_STATUSES = frozenset({"RUNNING", "PENDING", "NOT_RUN", "SKIPPED", "UNKNOWN"})
# Human-only work: a classifier parks it; left unparked it is not a pass.
_HUMAN_WAIT_STATUSES = frozenset({"PASS_WITH_LABEL_GAP", "NEEDS_LABELS", "AWAITING_HUMAN_ADJUDICATION"})
# Lifecycle words that are not a verdict either way.
_NEUTRAL_STATUSES = frozenset({"COMPLETE", "COMPLETED", "DONE", "FINISHED", "INITIALIZED", "DRY_RUN"})
# Fields that make a printed JSON object a report (a log record carries none of them).
_VERDICT_BEARING_FIELDS = (
    *_VERDICT_BOOL_FIELDS, *_STATUS_FIELDS, *_COUNT_FIELDS, *_DEFECT_LIST_FIELDS, *_MISSING_INPUT_LIST_FIELDS,
    *_ROW_CONTAINER_FIELDS, "pillars", "groups", "auto_apply_dispatch", "drift_alerts", "passing_pillars",
    _INFRASTRUCTURE_LIST_FIELD,
)
# What the report of a check without a pass verdict field must carry before exit code 0 is believed.
_REQUIRED_REPORT_FIELDS_BY_CLASSIFIER: dict[str, tuple[str, ...]] = {
    "eval_flywheel_cycle": ("auto_apply_dispatch", "drift_alerts", "exit_code"),
}
# Statuses of inner check rows (graph hygiene full audit) that are not a failure of the code that was judged.
_INNER_OK_STATUSES = frozenset({"PASS", "SKIPPED", "NEEDS_LABELS"})

INFRA_BUSY = "INFRASTRUCTURE_BUSY"
INFRA_CRASH = "INFRASTRUCTURE_CRASH"
INFRA_TIMEOUT = "INNER_TIMEOUT"
INFRA_MISSING = "MISSING_INPUT"
_INFRA_ORDER = (INFRA_BUSY, INFRA_CRASH, INFRA_MISSING, INFRA_TIMEOUT)

# How a reported item is filed as infrastructure. By structure only, never by a word somewhere in its text:
# 1. the tool says so: the item is an object with a `kind`, it is listed in `infrastructure_gaps`, or it names an
#    input the same report lists under `missing_inputs`;
# 2. the item starts with one of these tags (after an optional `[pillar] ` prefix);
# 3. the item quotes a caught exception (`...: sqlite3.OperationalError: database is locked`) whose class is the
#    environment's fault.
# A defect whose text merely mentions a time limit or a missing file (`handler does not catch TimeoutError`) is a
# defect.
INFRA_ITEM_TAGS: dict[str, str] = {"not_checked:": INFRA_MISSING, "infrastructure:": INFRA_CRASH, "timeout:": INFRA_TIMEOUT}
_ITEM_KIND_CODES: dict[str, str] = {
    "infrastructure": INFRA_CRASH, "crash": INFRA_CRASH, "busy": INFRA_BUSY, "timeout": INFRA_TIMEOUT,
    "missing_input": INFRA_MISSING, "not_checked": INFRA_MISSING,
}
CODE_FAULT = "CODE_CRASH"
# Top-level packages of this repository: an import of one of these that fails is broken code, not a missing install.
_REPO_PACKAGE_ROOTS = frozenset(
    {"agents", "apps_eval", "apps_model_telemetry", "apps_research", "apps_rg", "apps_outreach", "outreach_engine",
     "resume_engine", "resume_graph_engine", "infrastructure", "ops_scripts", "scripts", "tools", "tests"}
)
_TIMEOUT_EXCEPTION_RE = re.compile(r"^\w*Timeout(?:Error|Expired)?$")
_MISSING_INPUT_EXCEPTIONS = frozenset({"FileNotFoundError", "NotADirectoryError"})
_ENVIRONMENT_EXCEPTIONS = frozenset(
    {"OperationalError", "DatabaseError", "InterfaceError", "ConnectionError", "ConnectionRefusedError",
     "ConnectionResetError", "ConnectionAbortedError", "BrokenPipeError", "PermissionError", "OSError", "IOError",
     "BlockingIOError", "InterruptedError", "IsADirectoryError", "FileExistsError", "MemoryError", "gaierror",
     "URLError", "SSLError", "ChildRuleUnavailable", "KeyboardInterrupt"}
)
_CODE_FAULT_EXCEPTIONS = frozenset(
    {"AttributeError", "NameError", "UnboundLocalError", "TypeError", "SyntaxError", "IndentationError", "TabError",
     "NotImplementedError", "AssertionError", "ZeroDivisionError", "IndexError", "RecursionError"}
)
_EXCEPTION_NAME = r"(?:[A-Za-z_]\w*\.)*[A-Za-z_]\w*"
_QUOTED_EXCEPTION_RE = re.compile(rf"(?:^|[:\]]\s+)({_EXCEPTION_NAME})(?=:\s|\s\[Errno|$)")
_IMPORT_TARGET_RE = re.compile(r"No module named '([^']+)'|from '([^']+)'")
_PILLAR_PREFIX_RE = re.compile(r"^\[[^\]]+\]\s*")
# pytest-timeout's own failure message; an exception class at the start of a failure message is read by class.
_PYTEST_TIMEOUT_MESSAGE_RE = re.compile(r"^(?:Failed: )?Timeout \(?>")
_MESSAGE_EXCEPTION_RE = re.compile(rf"^({_EXCEPTION_NAME})(?::\s|$)")
# Verdict tags text tools print at the start of a line (`[FAIL] 2 literals`, `[tool] status=FAIL ...`).
_TEXT_VERDICT_TAG_RE = re.compile(r"^\[([A-Z][A-Z0-9_ ]*)\]|^\[[^\]]+\]\s+status=([A-Z][A-Z0-9_]*)", re.MULTILINE)
_TRACEBACK_HEADER_RE = re.compile(r"^(?:  \+ Exception Group )?Traceback \(most recent call last\):$")
_TRACEBACK_TRAILING_MAX_LINES = 40
# Shell-style exit codes of a process ended by a signal (128 + HUP, INT, QUIT, ABRT, KILL, SEGV, PIPE, TERM).
_SIGNAL_EXIT_CODES = frozenset(128 + n for n in (1, 2, 3, 6, 9, 11, 13, 15))


def exception_kind(name: str, message: str = "") -> str | None:
    """What an exception class says about whose fault it is: an `INFRA_*` code, `CODE_FAULT`, or `None` (unknown)."""
    last = name.rsplit(".", 1)[-1]
    if _TIMEOUT_EXCEPTION_RE.match(last) or name == "socket.timeout":
        return INFRA_TIMEOUT
    if last in _MISSING_INPUT_EXCEPTIONS:
        return INFRA_MISSING
    if last in ("ModuleNotFoundError", "ImportError"):
        found = _IMPORT_TARGET_RE.search(message or "")
        top = ((found.group(1) or found.group(2)) if found else "").split(".")[0]
        return CODE_FAULT if top in _REPO_PACKAGE_ROOTS else INFRA_CRASH
    if last in _ENVIRONMENT_EXCEPTIONS:
        return INFRA_CRASH
    if last in _CODE_FAULT_EXCEPTIONS:
        return CODE_FAULT
    return None


def structural_infra_code(text: str) -> str | None:
    """The `INFRA_*` code of one reported item, read from its tag or the exception class it quotes (else `None`)."""
    body = _PILLAR_PREFIX_RE.sub("", text or "")
    for tag, code in INFRA_ITEM_TAGS.items():
        if body.startswith(tag):
            return code
    for found in _QUOTED_EXCEPTION_RE.finditer(text or ""):
        kind = exception_kind(found.group(1), text[found.end():])
        if kind and kind != CODE_FAULT:
            return kind
    return None
_PYTEST_SUMMARY_LINE_RE = re.compile(r"^=*\s*(?:no tests ran|\d+ [a-z]+(?:, \d+ [a-z]+)*) in [\d.]+s(?: \([\d:]+\))?\s*=*$")
_PYTEST_COUNT_RE = re.compile(r"\b(\d+) (passed|failed|errors?|skipped|deselected|xfailed|xpassed)\b")
_PYTEST_FAILURE_LINE_RE = re.compile(r"^(?:FAILED|ERROR) (\S+\.py(?:::.*?)?)(?: - (.*))?$", re.MULTILINE)
_PYTEST_THREAD_TIMEOUT_RE = re.compile(r"\+{5,} Timeout \+{5,}")
_PYTEST_INTERRUPTED_RE = re.compile(r"^!+ (KeyboardInterrupt|Interrupted: .*|_pytest\.outcomes\.Exit: .*) !+$", re.MULTILINE)
_EXCEPTION_LINE_RE = re.compile(r"^([A-Za-z_][\w.]*)(?::\s|$)")


def _scalar(value: Any) -> bool:
    return isinstance(value, (str, bool, int, float)) and not isinstance(value, bytes)


def _as_bool(value: Any) -> bool | None:
    """A verdict flag however it was spelled (`false`, `0`, `"false"`); `None` when it is not a yes or a no."""
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return bool(value)
    if isinstance(value, str):
        token = value.strip().lower()
        if token in ("true", "yes", "1", "pass", "passed"):
            return True
        if token in ("false", "no", "0", "fail", "failed"):
            return False
    return None


def _as_number(value: Any) -> float | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, str):
        try:
            return float(value.strip())
        except ValueError:
            return None
    return None


def _item_text(entry: Any) -> str:
    if isinstance(entry, str):
        return entry.strip()
    if isinstance(entry, Mapping):
        text = entry.get("text") or entry.get("message") or entry.get("detail") or entry.get("input")
        return str(text or json.dumps(dict(entry), sort_keys=True, default=str)).strip()
    return str(entry).strip()


def _list_items(container: Mapping[str, Any], keys: Sequence[str]) -> list[str]:
    out: list[str] = []
    for key in keys:
        raw = container.get(key)
        for entry in raw if isinstance(raw, list) else []:
            text = _item_text(entry)
            if text:
                out.append(text[:_SUMMARY_ITEM_MAX_CHARS])
    return out


def _item_kind(entry: Any) -> str | None:
    """The `INFRA_*` code an item object declares for itself (`kind`, or `infrastructure: true`), else `None`."""
    if not isinstance(entry, Mapping):
        return None
    if entry.get("infrastructure") is True:
        return INFRA_CRASH
    return _ITEM_KIND_CODES.get(str(entry.get("kind") or "").strip().lower())


def _typed_items(container: Mapping[str, Any], keys: Sequence[str]) -> list[tuple[str, str | None]]:
    """`(text, declared INFRA code or None)` for everything listed under `keys`, whatever shape the tool used.

    A list of strings or objects, a mapping of name to problem, one bare string, or a bare count above zero all
    say the same thing: something is listed there.
    """
    out: list[tuple[str, str | None]] = []
    for key in keys:
        raw = container.get(key)
        entries: list[Any]
        if isinstance(raw, list):
            entries = raw
        elif isinstance(raw, Mapping):
            entries = [f"{name}: {_item_text(value)}" for name, value in raw.items()]
        elif isinstance(raw, str):
            entries = [raw]
        elif isinstance(raw, (int, float)) and not isinstance(raw, bool) and raw > 0:
            entries = [f"{key} is {raw:g}"]
        else:
            entries = []
        for entry in entries:
            text = _item_text(entry)
            if text:
                out.append((text[:_SUMMARY_ITEM_MAX_CHARS], _item_kind(entry)))
    return out


_DECLARED_NEEDLE_MIN_CHARS = 12


def _declared_infra(container: Mapping[str, Any]) -> list[tuple[str, str]]:
    """`(text, INFRA code)` for what a report (or one pillar of it) itself files as infrastructure.

    `infrastructure_gaps` entries, and the name and path of every input listed as missing or unchecked.
    """
    out: list[tuple[str, str]] = []
    raw = container.get(_INFRASTRUCTURE_LIST_FIELD)
    for entry in raw if isinstance(raw, list) else []:
        text = _item_text(entry)
        if text:
            out.append((text, _item_kind(entry) or INFRA_CRASH))
    for key in _MISSING_INPUT_LIST_FIELDS:
        raw = container.get(key)
        for entry in raw if isinstance(raw, list) else []:
            values = [entry.get("path"), entry.get("input")] if isinstance(entry, Mapping) else [entry]
            out.extend((v, INFRA_MISSING) for v in values if isinstance(v, str) and v.strip())
    return out


def _declared_code(text: str, declared: Sequence[tuple[str, str]]) -> str | None:
    """The code under which the report itself declared this item as infrastructure, else `None`."""
    body = _PILLAR_PREFIX_RE.sub("", text)
    for needle, code in declared:
        if needle in (text, body) or (len(needle) >= _DECLARED_NEEDLE_MIN_CHARS and needle[:_SUMMARY_ITEM_MAX_CHARS] in text):
            return code
    return None


def _named_rows(raw: Any) -> list[tuple[str, bool, Mapping[str, Any]]]:
    """`(name, keyed by id, row)` for sub-check rows given as a list of objects or as a mapping of name to row."""
    out: list[tuple[str, bool, Mapping[str, Any]]] = []
    pairs = list(raw.items()) if isinstance(raw, Mapping) else [(None, row) for row in raw] if isinstance(raw, list) else []
    for key, row in pairs:
        if not isinstance(row, Mapping):
            continue
        name = next((row[f] for f in _ROW_NAME_FIELDS if row.get(f)), key)
        if name:
            out.append((str(name), bool(row.get("id")), row))
    return out


@dataclass
class CheckEvidence:
    """What one check's own report says, sorted by what it means for the run.

    `defects` are failures of the code that was judged. `negatives` are verdict fields that say "not passed"
    without naming anything. `infra` are `(code, text)` reasons the check reached no verdict. `vacuous` is
    evidence that proves nothing. `human_wait` are statuses that say human-only work remains, and
    `pending_human` counts items waiting on a person.
    """

    defects: list[str] = field(default_factory=list)
    negatives: list[str] = field(default_factory=list)
    infra: list[tuple[str, str]] = field(default_factory=list)
    vacuous: list[str] = field(default_factory=list)
    human_wait: list[str] = field(default_factory=list)
    pending_human: int = 0
    # The report carries an explicit pass verdict of its own (a verdict flag that is true, or a pass status).
    positive: bool = False

    def add_item(self, text: str, code: str | None = None) -> bool:
        """File one reported item: infrastructure when the tool declared it so or its structure says so, else a defect.

        Returns whether it was filed as infrastructure.
        """
        code = code or structural_infra_code(text)
        if code:
            self.infra.append((code, text))
            return True
        self.defects.append(text)
        return False

    def merge(self, other: "CheckEvidence") -> None:
        self.positive = self.positive or other.positive
        self.defects.extend(other.defects)
        self.negatives.extend(other.negatives)
        self.infra.extend(other.infra)
        self.vacuous.extend(other.vacuous)
        self.human_wait.extend(other.human_wait)
        self.pending_human = max(self.pending_human, other.pending_human)

    def infra_reason(self) -> str | None:
        """`CODE: texts` for the infrastructure reasons, most decisive code first (`None` when there are none)."""
        for code in _INFRA_ORDER:
            texts = list(dict.fromkeys(t for c, t in self.infra if c == code))
            if texts:
                return f"{code}: " + "; ".join(texts[:_SUMMARY_MAX_ITEMS])[:1200]
        return None


def report_evidence(payload: Mapping[str, Any]) -> CheckEvidence:
    """Read every verdict-bearing field of one JSON report. Field names are the ones the called auditors emit.

    Top level: `is_clean` / `passed` / `ok` / `success`; `status` / `overall_status` / `gate_status`; any count of
    gaps, violations, failures, errors, blockers or critical findings; `passing_pillars` against `total_pillars`;
    whatever is listed under `gaps` / `violations` / `failures` / `errors` / `blockers` / `failed_checks` (defects
    whatever the verdict fields say) and `issues` / `findings` (defects unless the report says it passed, and
    then still for entries of blocking severity); `missing_inputs` / `unchecked_inputs`; `infrastructure_gaps`;
    `error`; `drift_alerts` and `auto_apply_dispatch.pending_hitl_count` (eval flywheel cycle). One level of
    wrapping (`summary`, `result`, `report`, `verdict`, `overall`). Per pillar (a mapping or a list): its verdict
    flags, `crashed`, `status`, `contracts_checked`, its own items; `live_canary.executed` and the release gate's
    `executed` against `*_requested`. `groups` and sub-check rows under `checks` / `results`.

    An item is infrastructure only by structure (`structural_infra_code`, or the report's own declaration). An
    `error` string is a crash only in a report that carries no verdict; next to a "not passed" verdict it names
    the defect.
    """
    ev = CheckEvidence()
    if not payload:
        ev.vacuous.append("the report is an empty object")
        return ev

    positive = False
    for key in _VERDICT_BOOL_FIELDS:
        if key not in payload:
            continue
        verdict = _as_bool(payload[key])
        if verdict is False:
            ev.negatives.append(f"{key} is {str(payload[key]).lower()}")
        elif verdict is True:
            positive = True
        else:
            ev.vacuous.append(f"{key} is {payload[key]!r}, neither a yes nor a no")

    error_text = payload["error"].strip() if isinstance(payload.get("error"), str) else ""
    unknown_statuses: list[str] = []
    for key in _STATUS_FIELDS:
        raw = payload.get(key)
        if not isinstance(raw, str) or not raw.strip():
            continue
        token = raw.strip().upper()
        if token in _PASS_STATUSES:
            positive = True
        elif token in _DEFECT_STATUSES:
            ev.negatives.append(f"{key} is {raw}")
        elif token == "ALREADY_RUNNING":
            ev.infra.append((INFRA_BUSY, "another run of this audit holds its lock"))
        elif token in _CRASH_STATUSES:
            ev.infra.append((INFRA_CRASH, f"tool reported {key} {raw}" + (f": {error_text}" if error_text else "")))
            error_text = ""
        elif token == "TIMEOUT":
            ev.infra.append((INFRA_TIMEOUT, f"tool reported {key} {raw}"))
        elif token in _NOT_CHECKED_STATUSES:
            ev.infra.append((INFRA_MISSING, f"tool reported {key} {raw}: a required input was not read"))
        elif token in _UNFINISHED_STATUSES:
            ev.vacuous.append("the audit reports it is still running" if token == "RUNNING" else f"{key} is {raw}")
        elif token in _HUMAN_WAIT_STATUSES:
            ev.human_wait.append(f"{key} is {raw}")
        elif token not in _NEUTRAL_STATUSES:
            if _BLOCKING_STATUS_WORD_RE.search(token):
                ev.negatives.append(f"{key} is {raw}")
            else:
                unknown_statuses.append(f"{key} is {raw}, which is not a pass verdict")

    counted = 0.0
    for key, value in payload.items():
        if not isinstance(key, str) or not (key in _COUNT_FIELDS or _NEGATIVE_COUNT_KEY_RE.match(key)):
            continue
        count = _as_number(value)
        if count is not None and count > 0:
            ev.negatives.append(f"{key} is {count:g}")
            counted = max(counted, count)
    passing, total = _as_number(payload.get("passing_pillars")), _as_number(payload.get("total_pillars"))
    if passing is not None and total is not None and passing < total:
        ev.negatives.append(f"passing_pillars is {passing:g} of {total:g}")
    if payload.get("skipped") is True:
        ev.vacuous.append("the report says the check was skipped")

    for key in _WRAPPER_FIELDS:
        wrapped = payload.get(key)
        if isinstance(wrapped, Mapping) and wrapped:
            inner_ev = report_evidence(wrapped)
            ev.defects.extend(inner_ev.defects)
            ev.negatives.extend(f"{key}.{said}" for said in inner_ev.negatives)
        elif isinstance(wrapped, str) and wrapped.strip().upper() in (_DEFECT_STATUSES | _CRASH_STATUSES):
            ev.negatives.append(f"{key} is {wrapped.strip()}")
        elif isinstance(wrapped, bool) and wrapped is False and key in ("result", "verdict", "overall"):
            ev.negatives.append(f"{key} is false")

    if error_text:
        clipped = error_text[:_SUMMARY_ITEM_MAX_CHARS]
        if ev.negatives:
            # The tool said "not passed" and this is what it named.
            ev.defects.append(f"tool reported: {clipped}")
        elif positive:
            ev.vacuous.append(f"the report carries an error next to its pass verdict: {clipped}")
        else:
            ev.infra.append((INFRA_CRASH, f"tool reported an error: {clipped}"))

    # Pillars first: a crashed probe's own gap text is infrastructure wherever else the report repeats it.
    pillars = payload.get("pillars")
    pillar_rows: list[tuple[str, Mapping[str, Any]]] = []
    if isinstance(pillars, Mapping):
        pillar_rows = [(str(name), pillar) for name, pillar in pillars.items() if isinstance(pillar, Mapping)]
    elif isinstance(pillars, list):
        pillar_rows = [
            (str(pillar.get("name") or pillar.get("id") or f"#{idx}"), pillar)
            for idx, pillar in enumerate(pillars) if isinstance(pillar, Mapping)
        ]
    top_declared = _declared_infra(payload)
    pillar_declared = [entry for _name, pillar in pillar_rows for entry in _declared_infra(pillar)]
    declared = [*top_declared, *pillar_declared]
    crash_texts: list[str] = []
    undeclared_infra = 0
    crashed_pillars = 0
    for name, pillar in pillar_rows:
        own_items = _typed_items(pillar, _PILLAR_ITEM_FIELDS)
        pillar_status = str(pillar.get("status") or "").strip().upper()
        failed = (
            ("passed" in pillar and _as_bool(pillar["passed"]) is not True)
            or any(key in pillar and _as_bool(pillar[key]) is False for key in _VERDICT_BOOL_FIELDS)
            or pillar_status in (_DEFECT_STATUSES | _CRASH_STATUSES)
        )
        if pillar.get("crashed") is True:
            crashed_pillars += 1
            crash_texts.extend(text for text, _kind in own_items)
            ev.infra.append((INFRA_CRASH, f"probe {name} crashed" + (f": {own_items[0][0]}" if own_items else "")))
        elif failed:
            before = len(ev.defects) + len(ev.infra)
            for text, kind in own_items:
                by_report = _declared_code(text, declared)
                filed_infra = ev.add_item(text if text.startswith(f"[{name}]") else f"[{name}] {text}", kind or by_report)
                undeclared_infra += 1 if filed_infra and not by_report else 0
            if len(ev.defects) + len(ev.infra) == before and not _declared_infra(pillar):
                ev.defects.append(f"pillar {name} did not pass")
        if "contracts_checked" in pillar:
            checked = _as_number(pillar["contracts_checked"])
            if checked is None or checked <= 0:
                ev.vacuous.append(f"{name}.contracts_checked is {pillar['contracts_checked']}")
    if "contracts_checked" in payload:
        checked = _as_number(payload["contracts_checked"])
        if checked is None or checked <= 0:
            ev.vacuous.append(f"contracts_checked is {payload['contracts_checked']}")

    if isinstance(pillars, Mapping) or "live_canary_requested" in payload or "release_gate_requested" in payload:
        table = pillars if isinstance(pillars, Mapping) else {}
        canary = table.get(OPENAI_CLI_CANARY_PILLAR)
        live = canary.get("live_canary") if isinstance(canary, Mapping) else None
        gate = table.get(_RELEASE_GATE_PILLAR)
        if _as_bool(payload.get("live_canary_requested")) is True and not (
            isinstance(live, Mapping) and live.get("executed") is True
        ):
            ev.vacuous.append("live_canary.executed is not true although the live canary was requested")
        if _as_bool(payload.get("release_gate_requested")) is True and not (
            isinstance(gate, Mapping) and gate.get("executed") is True
        ):
            ev.vacuous.append("the release gate was requested but its pillar does not report executed true")

    listed = _typed_items(payload, _DEFECT_LIST_FIELDS)
    for key in _ADVISORY_LIST_FIELDS:
        raw = payload.get(key)
        if not positive:
            listed.extend(_typed_items(payload, (key,)))
            continue
        # A report that passed may list advisories; an entry of blocking severity is not one.
        for entry in raw if isinstance(raw, list) else []:
            if isinstance(entry, Mapping) and str(entry.get("severity") or "").strip().upper() in _BLOCKING_SEVERITIES:
                listed.append((f"{entry.get('severity')} {key[:-1]}: {_item_text(entry)}"[:_SUMMARY_ITEM_MAX_CHARS], _item_kind(entry)))
    for text, kind in listed:
        body = _PILLAR_PREFIX_RE.sub("", text)
        # Only the crashed probe's own text, in full: a short crash text must not swallow another pillar's gap.
        if any(crash in (text, body) for crash in crash_texts):
            continue
        by_report = _declared_code(text, declared)
        filed_infra = ev.add_item(text, kind or by_report)
        undeclared_infra += 1 if filed_infra and not by_report else 0
    for text, code in top_declared or pillar_declared:
        ev.infra.append((code, f"input not read: {text}" if code == INFRA_MISSING else text))

    inner_not_ok = 0
    for field_name in _ROW_CONTAINER_FIELDS:
        for name, by_id, row in _named_rows(payload.get(field_name)):
            status = str(row.get("status") or "").strip().upper()
            said_no = any(key in row and _as_bool(row[key]) is False for key in _VERDICT_BOOL_FIELDS)
            if by_id and field_name == "checks":
                # The graph hygiene audit's own rows: anything but a known good status is not passed.
                not_ok = said_no or status not in _INNER_OK_STATUSES
            else:
                not_ok = said_no or status in (_DEFECT_STATUSES | _CRASH_STATUSES | _NOT_CHECKED_STATUSES | {"TIMEOUT"})
            if not not_ok:
                continue
            inner_not_ok += 1
            label = f"inner check {name} is {status or ('not passed' if said_no else 'without a status')}"
            if status == "TIMEOUT":
                ev.infra.append((INFRA_TIMEOUT, label))
            elif status in _CRASH_STATUSES:
                ev.infra.append((INFRA_CRASH, label))
            elif status in _NOT_CHECKED_STATUSES:
                ev.infra.append((INFRA_MISSING, label))
            elif status in _UNFINISHED_STATUSES and not said_no:
                ev.vacuous.append(label)
            else:
                ev.defects.append(label)
    groups = payload.get("groups")
    for name, group in groups.items() if isinstance(groups, Mapping) else []:
        status = str(group.get("status") or "").strip().upper() if isinstance(group, Mapping) else ""
        # A group folds its rows: when the rows already explain it, the rows are the evidence.
        if status in _DEFECT_STATUSES and inner_not_ok == 0:
            ev.defects.append(f"group {name} is {status}")
        elif status in _NOT_CHECKED_STATUSES and inner_not_ok == 0:
            ev.infra.append((INFRA_MISSING, f"group {name} is {status}"))

    if isinstance(payload.get("drift_alerts"), list) and payload["drift_alerts"]:
        ev.defects.append(f"drift_alerts lists {len(payload['drift_alerts'])} alert(s)")
    dispatch = payload.get("auto_apply_dispatch")
    if isinstance(dispatch, Mapping):
        pending = _as_number(dispatch.get("pending_hitl_count"))
        ev.pending_human = int(pending) if pending is not None and pending > 0 else 0

    # A count of problems larger than what is filed as infrastructure means defects the report did not list:
    # an unread input next to them does not make the run "reached no verdict".
    explained = max(len(top_declared), len(pillar_declared)) + undeclared_infra + crashed_pillars
    if ev.infra and not ev.defects and counted > explained:
        ev.defects.append(
            f"the report counts {counted:g} problem(s) and only {explained} of them are infrastructure or unread inputs"
        )

    if unknown_statuses and not (ev.defects or ev.negatives or ev.infra):
        ev.vacuous.extend(unknown_statuses)
    ev.positive = positive
    return ev


def pytest_summary_counts(stdout: str) -> dict[str, int]:
    """Counts from pytest's own final summary line (`N passed, M skipped in 1.2s`), not from anything a test printed."""
    for line in reversed((stdout or "").splitlines()):
        stripped = line.strip()
        if _PYTEST_SUMMARY_LINE_RE.match(stripped):
            counts: dict[str, int] = {}
            for num, label in _PYTEST_COUNT_RE.findall(stripped):
                counts["error" if label.startswith("error") else label] = int(num)
            return counts
    return {}


def junit_failures(junit_xml: str) -> list[tuple[str, str]] | None:
    """`(test id, failure message)` of every failed or errored test in pytest's JUnit report.

    `None` when there is no readable report (pytest was ended before it wrote one). The message is the whole
    first line of the failure, however long the test id is.
    """
    if not (junit_xml or "").strip():
        return None
    try:
        root = ElementTree.fromstring(junit_xml)
    except ElementTree.ParseError:
        return None
    out: list[tuple[str, str]] = []
    for case in root.iter("testcase"):
        for child in case:
            if child.tag not in ("failure", "error"):
                continue
            node = "::".join(part for part in (case.get("classname") or "", case.get("name") or "") if part)
            message = (child.get("message") or "").strip() or ((child.text or "").strip().splitlines() or [""])[0]
            out.append((node or "<unnamed test>", message))
    return out


_JUNIT_PHASE_PREFIX_RE = re.compile(r'^failed on (?:setup|teardown) with "(.*?)"?$', re.DOTALL)


def failure_message_code(message: str) -> str | None:
    """The `INFRA_*` code of one test failure, read from what kind of failure it is.

    pytest-timeout's own message, or a failure that is an exception whose class is the environment's fault (the
    class is the first thing in the message). An assertion that talks about a timeout is an assertion.
    """
    text = (message or "").strip()
    phase = _JUNIT_PHASE_PREFIX_RE.match(text)
    if phase:
        text = phase.group(1).strip()
    if _PYTEST_TIMEOUT_MESSAGE_RE.match(text):
        return INFRA_TIMEOUT
    found = _MESSAGE_EXCEPTION_RE.match(text)
    if found:
        kind = exception_kind(found.group(1), text)
        if kind and kind != CODE_FAULT:
            return kind
    return None


def pytest_evidence(rc: int, stdout: str, stderr: str, junit_xml: str = "") -> CheckEvidence:
    """Sort a pytest run's failures into infrastructure (time limits, the environment) and real failures.

    Failures are read from the JUnit report when pytest wrote one, else from its own summary lines (which are
    cut at the terminal width and may have lost the reason).
    """
    ev = CheckEvidence()
    counts = pytest_summary_counts(stdout)
    if rc == 5:
        ev.vacuous.append("pytest collected no tests")
        return ev
    if rc == 4:
        ev.infra.append((INFRA_MISSING, f"pytest could not use its arguments: {_last_lines(stderr or stdout, count=2)}"))
        return ev
    if rc == 3:
        ev.infra.append((INFRA_CRASH, f"pytest internal error: {_last_lines(stderr or stdout, count=2)}"))
        return ev
    failures: list[tuple[str, str]] = [
        (f"{node} - {message}" if message else node, message) for node, message in (junit_failures(junit_xml) or [])
    ]
    if not failures:
        failures = [(match.group(0), match.group(2) or "") for match in _PYTEST_FAILURE_LINE_RE.finditer(stdout or "")]
    for line, message in failures:
        code = failure_message_code(message)
        if code:
            ev.infra.append((code, line[:_SUMMARY_ITEM_MAX_CHARS]))
        else:
            ev.defects.append(line[:_SUMMARY_ITEM_MAX_CHARS])
    if rc != 0 and not ev.defects and not ev.infra:
        # pytest-timeout's thread method ends the whole process: no failure line, only its banner and stack dump.
        if _PYTEST_THREAD_TIMEOUT_RE.search(f"{stdout}\n{stderr}"):
            ev.infra.append((INFRA_TIMEOUT, "pytest-timeout ended the test process (thread method)"))
        elif rc == 2 and _PYTEST_INTERRUPTED_RE.search(f"{stdout}\n{stderr}"):
            ev.infra.append((INFRA_CRASH, "pytest was interrupted before it finished"))
        else:
            failed = counts.get("failed", 0) + counts.get("error", 0)
            ev.negatives.append(f"pytest exited {rc}" + (f" with {failed} failed or errored" if failed else ""))
    if rc == 0:
        if counts.get("failed", 0) or counts.get("error", 0):
            ev.negatives.append("pytest summary reports failures")
        if counts.get("passed", 0) <= 0:
            ev.vacuous.append("pytest reported zero passed tests")
    return ev


def uncaught_exception(stderr: str) -> str | None:
    """The exception line of the Python traceback that ended the process, read from the end of a stream.

    Parsed from the last traceback header (plain or exception group). The exception's message may run over
    several lines and interpreter noise may follow it (`sys:1: ResourceWarning`), so the traceback does not have
    to be the very last line. It counts as the exception that ended the process only when its outermost frame
    is module level (an uncaught exception always unwinds to `<module>`; one that was caught and logged inside
    a function does not) and no verdict line or report of the tool follows it.
    """
    lines = [ln.rstrip() for ln in (stderr or "").splitlines() if ln.strip()]
    starts = [i for i, ln in enumerate(lines) if _TRACEBACK_HEADER_RE.match(ln)]
    if not starts:
        return None
    start = starts[-1]
    group = lines[start].startswith("  +")
    exc_at, exc_line = -1, ""
    for i in range(start + 1, len(lines)):
        ln = lines[i]
        if group:
            if ln.startswith("  |  "):  # frames and their source lines sit deeper than the exception line
                continue
            if ln.startswith("  | "):
                exc_at, exc_line = i, ln[4:]
            break
        if ln.startswith((" ", "\t")):
            continue
        exc_at, exc_line = i, ln
        break
    if exc_at < 0 or not _EXCEPTION_LINE_RE.match(exc_line):
        return None
    frames = [ln.lstrip(" |") for ln in lines[start + 1 : exc_at]]
    first_frame = next((ln for ln in frames if ln.startswith("File ")), "")
    if not first_frame.endswith("in <module>"):
        return None
    trailing = lines[exc_at + 1 :]
    if len(trailing) > _TRACEBACK_TRAILING_MAX_LINES:
        return None
    if not group and any(_TEXT_VERDICT_TAG_RE.match(ln) or ln.lstrip().startswith("{") for ln in trailing):
        return None
    return exc_line[:400]


def extract_gating_fields(payload: Any, *, kind: str = "script", stdout: str = "") -> dict[str, Any]:
    """The fields of a check's JSON report (or pytest summary) that decide whether exit code 0 is believable.

    A record for the receipt: the verdict itself is `report_evidence` / `pytest_evidence`, which read the same
    fields.
    """
    out: dict[str, Any] = {}
    if kind == "pytest":
        counts = pytest_summary_counts(stdout)
        out["tests_passed"] = counts.get("passed", 0)
        for label in ("failed", "error", "skipped", "deselected"):
            if label in counts:
                out[f"tests_{label}"] = counts[label]
    if not isinstance(payload, Mapping):
        return out

    for key in (
        *_STATUS_FIELDS,
        *_VERDICT_BOOL_FIELDS,
        *_COUNT_FIELDS,
        "passing_pillars",
        "total_pillars",
        "live_canary_requested",
        "release_gate_requested",
    ):
        if key in payload and _scalar(payload[key]):
            out[key] = payload[key]

    dispatch = payload.get("auto_apply_dispatch")
    if isinstance(dispatch, Mapping):
        for key in ("pending_hitl_count", "auto_applied_count"):
            if _scalar(dispatch.get(key)):
                out[key] = dispatch[key]
    if isinstance(payload.get("drift_alerts"), list):
        out["drift_alert_count"] = len(payload["drift_alerts"])
    missing = _list_items(payload, _MISSING_INPUT_LIST_FIELDS)
    if missing:
        out["missing_inputs"] = missing[:_SUMMARY_MAX_ITEMS]

    pillars = payload.get("pillars")
    if isinstance(pillars, Mapping):
        failed = [
            str(k) for k, v in pillars.items()
            if isinstance(v, Mapping) and "passed" in v and _as_bool(v["passed"]) is not True
        ]
        if failed:
            out["failed_pillars"] = failed
        crashed = [str(k) for k, v in pillars.items() if isinstance(v, Mapping) and v.get("crashed") is True]
        if crashed:
            out["crashed_pillars"] = crashed
        by_pillar = {
            str(k): v["contracts_checked"]
            for k, v in pillars.items()
            if isinstance(v, Mapping) and "contracts_checked" in v and (_scalar(v["contracts_checked"]) or v["contracts_checked"] is None)
        }
        if by_pillar:
            # One pillar never hides another: every pillar's count is kept, and the headline is the smallest.
            out["contracts_checked_by_pillar"] = by_pillar
            numbers = [_as_number(v) for v in by_pillar.values()]
            out["contracts_checked"] = min((n if n is not None else 0.0) for n in numbers)
            if float(out["contracts_checked"]).is_integer():
                out["contracts_checked"] = int(out["contracts_checked"])
        canary = pillars.get(OPENAI_CLI_CANARY_PILLAR)
        live = canary.get("live_canary") if isinstance(canary, Mapping) else None
        if isinstance(live, Mapping) and "executed" in live:
            out["live_canary_executed"] = live["executed"]
        gate = pillars.get(_RELEASE_GATE_PILLAR)
        if isinstance(gate, Mapping) and "executed" in gate:
            out["release_gate_executed"] = gate["executed"]
    if "contracts_checked" in payload and _scalar(payload["contracts_checked"]):
        out.setdefault("contracts_checked", payload["contracts_checked"])

    groups = payload.get("groups")
    if isinstance(groups, Mapping):
        out["groups"] = {str(k): v.get("status") for k, v in groups.items() if isinstance(v, Mapping)}
    inner = payload.get("checks")
    if isinstance(inner, list):
        not_pass = {
            str(c.get("id")): c.get("status")
            for c in inner
            if isinstance(c, Mapping) and c.get("id") and str(c.get("status") or "").upper() not in _INNER_OK_STATUSES
        }
        if not_pass:
            out["inner_checks_not_pass"] = not_pass

    items = _list_items(payload, (*_DEFECT_LIST_FIELDS, *_ADVISORY_LIST_FIELDS))
    if isinstance(payload.get("error"), str) and payload["error"].strip():
        items.append(payload["error"].strip()[:_SUMMARY_ITEM_MAX_CHARS])
    if items:
        out["failure_summary"] = items[:_SUMMARY_MAX_ITEMS]
        out["failure_summary_total"] = len(items)
    return out


def _last_lines(text: str, count: int = 6, max_chars: int = 800) -> str:
    lines = [ln.rstrip() for ln in (text or "").splitlines() if ln.strip()]
    return "\n".join(lines[-count:])[-max_chars:]


def _failure_detail(
    spec: CheckSpec, gating: Mapping[str, Any], evidence: CheckEvidence, stdout: str, stderr: str, fallback: str
) -> str:
    """Prefer the tool's own failure summary; fall back to what the evidence names, then to the output tail."""
    items = gating.get("failure_summary")
    if items:
        total = int(gating.get("failure_summary_total") or len(items))
        more = f" (+{total - len(items)} more)" if total > len(items) else ""
        return ("; ".join(str(i) for i in items) + more)[:2000]
    named = list(dict.fromkeys([*evidence.defects, *(t for _c, t in evidence.infra)]))
    if spec.kind == "pytest":
        tail = _last_lines(stdout, count=1)
        return "; ".join([*named[:_SUMMARY_MAX_ITEMS], tail] if tail else named[:_SUMMARY_MAX_ITEMS])[:2000] or fallback
    if named:
        return "; ".join(named[:_SUMMARY_MAX_ITEMS])[:2000]
    return _last_lines(stderr) or _last_lines(stdout) or fallback


def _classify_preflight_result(
    spec: CheckSpec,
    raw_res: dict[str, Any],
    *,
    exec_root: Path,
) -> tuple[dict[str, Any], list[dict[str, Any]], list[dict[str, Any]]]:
    """Classify one executed check into `(check_row, parked_items, skipped_items)`.

    The verdict is read from structured evidence only: the fields of the report the check printed (found wherever
    it sits in the output), pytest's own failure lines, and an uncaught exception that ended the process. Words
    such as "timed out" in a log line decide nothing.

    * `FAIL`: the check reports at least one defect of the code that was judged, whatever else happened (a time
      limit hit alongside it does not turn a defect into an infrastructure problem), or it crashed on a
      programming fault (an import of this repository's own code that fails, an `AttributeError`).
    * `BLOCKED`: it reached no verdict (time limit, crash of the environment, unread input, evidence that proves
      nothing, no report, a report without a pass verdict, output larger than what is kept).
    * `PARKED`: only human-only work remains.
    * `PASS`: exit code 0 and a report that agrees with it.

    Which output is a report: a check asked for JSON (or whose classifier knows its schema) is read in full, from
    both streams. A text check's exit code is its verdict; a JSON object or a `[FAIL]` line in its output can
    contradict exit code 0 and nothing else.
    """
    parked: list[dict[str, Any]] = []
    skipped: list[dict[str, Any]] = []
    # A custom executor that captured no output digest gets one over everything it reported, payload included.
    row = _with_output_digest(raw_res)
    given = row.pop("payload", None)
    stdout = str(row.pop("stdout_text", "") or "")
    stderr = str(row.pop("stderr_text", "") or "")
    junit_xml = str(row.pop("junit_xml_text", "") or "")
    truncated = bool(row.pop("output_truncated", False))
    rc = int(row.get("exit_code", 1))

    def _park(item: dict[str, Any]) -> tuple[dict[str, Any], list[dict[str, Any]], list[dict[str, Any]]]:
        row["status"] = "PARKED"
        row["reason"] = str(item.get("reason"))
        parked.append(item)
        return row, parked, skipped

    if row.get("status") == "BLOCKED":
        row["gating"] = extract_gating_fields(given, kind=spec.kind, stdout=stdout)
        row.setdefault("reason", _last_lines(str(row.get("detail") or ""), count=1) or "BLOCKED")
        return row, parked, skipped

    # The report: what a custom executor handed over, else the report objects printed on either stream.
    asked = reads_json_report(spec) or isinstance(given, Mapping)
    if truncated and asked and spec.kind != "pytest":
        row["gating"] = {}
        row["status"] = "BLOCKED"
        row["reason"] = (
            "VACUOUS_EVIDENCE: the check printed more than the "
            f"{_CAPTURE_TAIL_BYTES // (1024 * 1024)} MiB that is kept of a stream, so its report cannot be read whole"
        )
        row["detail"] = row["reason"]
        return row, parked, skipped
    reports: list[Mapping[str, Any]] = []
    streams: list[str] = []
    if isinstance(given, Mapping):
        reports, streams = [given], ["executor"]
    elif spec.kind != "pytest":
        error_only: list[tuple[Mapping[str, Any], str]] = []
        for stream_name, text in (("stdout", stdout), ("stderr", stderr)):
            for obj in find_report_objects(text):
                if is_report(obj):
                    reports.append(obj)
                    streams.append(stream_name)
                elif isinstance(obj.get("error"), str) and obj["error"].strip():
                    error_only.append((obj, stream_name))
        if asked and not reports and error_only:
            # A tool that died printing only `{"error": ...}` said why; next to a real report it is a log record.
            reports, streams = [obj for obj, _ in error_only], [name for _, name in error_only]
        if asked and not reports and stdout.strip() == "{}":
            reports, streams = [{}], ["stdout"]
    payload = _primary_report(reports)
    gating = extract_gating_fields(payload, kind=spec.kind, stdout=stdout)
    if len(reports) > 1:
        gating["reports_found"] = len(reports)
    if streams and set(streams) == {"stderr"}:
        gating["report_stream"] = "stderr"
    row["gating"] = gating

    if spec.kind == "pytest":
        evidence = pytest_evidence(rc, stdout, stderr, junit_xml)
    else:
        evidence = CheckEvidence()
        for report in reports:
            found = report_evidence(report)
            if not asked:
                # A text check: an object in its output can say "not passed", and nothing else.
                found = CheckEvidence(defects=found.defects, negatives=found.negatives)
            evidence.merge(found)
    has_defects = bool(evidence.defects or evidence.negatives)

    if spec.classifier == "graph_hygiene_full_audit" and isinstance(payload, Mapping):
        overall = str(payload.get("overall_status") or "")
        groups = payload.get("groups") if isinstance(payload.get("groups"), Mapping) else {}
        qrels_g = groups.get("retrieval_qrels") if isinstance(groups.get("retrieval_qrels"), Mapping) else {}
        gh_g = groups.get("graph_hygiene") if isinstance(groups.get("graph_hygiene"), Mapping) else {}
        label_gap = overall == "PASS_WITH_LABEL_GAP" or (
            qrels_g.get("status") == "NEEDS_LABELS" and gh_g.get("status") == "PASS"
        )
        # A label gap parks only a run in which nothing failed, timed out or went unread next to it.
        if label_gap and rc == 0 and not has_defects and not evidence.infra and not evidence.vacuous:
            return _park(
                {
                    "studio": "6. Search Relevance Training Studio",
                    "queue_path": "data/qrels/resume_hitl_qrels_queue.v1.json",
                    "reason": "QRELS_NEEDS_LABELS",
                    "labels_have": qrels_g.get("labels_have", 0),
                    "labels_need": qrels_g.get("labels_need", 200),
                }
            )

        if rc != 0:
            checks_list = payload.get("checks") if isinstance(payload.get("checks"), list) else []
            non_gh_failures = [
                c
                for c in checks_list
                if isinstance(c, Mapping)
                and c.get("id") != "graph_hygiene"
                and str(c.get("status") or "").upper() not in _INNER_OK_STATUSES
            ]
            gh_failed = any(
                isinstance(c, Mapping) and c.get("id") == "graph_hygiene" and c.get("status") == "FAIL"
                for c in checks_list
            )
            # Where the audit wrote it: the checkout's `.local`, or the primary's when that link leads nowhere.
            from tools.run_graph_hygiene_full_audit import local_state_root

            audit_json = local_state_root(exec_root) / "graph_hygiene" / "latest_agent_audit.json"
            if gh_failed and not non_gh_failures and audit_json.is_file():
                try:
                    audit_doc = json.loads(audit_json.read_text(encoding="utf-8"))
                    clusters = audit_doc.get("hitl_clusters") or []
                    if clusters:
                        return _park(
                            {
                                "studio": "2. Career & Evidence Graph Studio",
                                "queue_path": ".local/graph_hygiene/latest_agent_audit.json",
                                "reason": "GRAPH_HYGIENE_HUMAN_CLUSTER_REVIEW",
                                "cluster_count": len(clusters),
                            }
                        )
                except (OSError, json.JSONDecodeError):
                    pass

    if spec.classifier == "ide_judge_drift":
        status_tok = str(payload.get("status") or "") if isinstance(payload, Mapping) else ""
        # Exit code 3 alone is not the human queue: a crash or a FAIL report can carry it too.
        if status_tok == "AWAITING_HUMAN_ADJUDICATION" and rc in (0, 3) and not has_defects and not evidence.infra:
            return _park(
                {
                    "studio": "7. Judge Calibration Studio",
                    "queue_path": "data/judge_calibration/resume_human_gold.v1.jsonl",
                    "reason": "AWAITING_HUMAN_ADJUDICATION",
                    "gold_candidates_verified": (payload or {}).get("gold_candidates_verified", 0)
                    if isinstance(payload, Mapping)
                    else 0,
                }
            )

    # Items waiting on a person are a human queue however many were auto-applied beside them. Exit 3 is the
    # flywheel cycle's own "pending action" code; exit 0 with pending items is the same queue reported by the
    # payload alone. Neither reads as a clean pass, and neither hides a defect the same report names.
    pending_exit = rc == 0 or (rc == 3 and spec.classifier == "eval_flywheel_cycle")
    if evidence.pending_human > 0 and pending_exit and not has_defects and not evidence.infra:
        return _park(
            {
                "studio": "8. Quality Health & Feedback Loop Hub",
                "queue_path": "artifacts/learning/remediation_queue.sqlite",
                "reason": "PENDING_FLYWHEEL_HITL",
                "pending_hitl_count": evidence.pending_human,
            }
        )

    if spec.classifier == "live_canary_release" and isinstance(payload, Mapping) and rc != 0:
        pillars = payload.get("pillars") if isinstance(payload.get("pillars"), Mapping) else {}
        p1 = bool((pillars.get("pillar_1_vector_db_mcp_stdio") or {}).get("passed"))
        p2 = bool((pillars.get("pillar_2_graph_explorer_and_portal") or {}).get("passed"))
        p3 = pillars.get(OPENAI_CLI_CANARY_PILLAR) or {}
        p4 = bool((pillars.get("pillar_4_sequential_release_gate") or {}).get("passed"))
        if p1 and p2 and p4 and not p3.get("passed"):
            p3_gaps = " ".join(str(g) for g in (p3.get("gaps") or [])).lower()
            # Read from the pillar's own readiness flag. Words in its gaps ("offline", "not found") decide nothing:
            # a wrong model slug or a failed comparison is a defect.
            if p3.get("openai_cli_ready") is False:
                return _park(
                    {
                        "studio": "Live Keyless Canary (headless OpenAI CLI on the ChatGPT sign-in)",
                        "queue_path": "infrastructure/sdks_mcps/drafting_model_ssot.py",
                        "reason": "OPENAI_CLI_OFFLINE_OR_UNAVAILABLE",
                        "detail": p3.get("openai_cli_reason") or p3_gaps[:200],
                    }
                )

    fallback_detail = str(row.get("detail") or row.get("summary") or "")

    def _finish(status: str, reason: str | None) -> tuple[dict[str, Any], list[dict[str, Any]], list[dict[str, Any]]]:
        row["status"] = status
        if reason:
            row["reason"] = reason
        if status == "PASS":
            row["detail"] = _last_lines(stdout, count=1, max_chars=200) if spec.kind == "pytest" else fallback_detail[:200]
        elif status == "BLOCKED" and rc == 0:
            row["detail"] = reason or fallback_detail
        else:
            row["detail"] = _failure_detail(spec, gating, evidence, stdout, stderr, reason or fallback_detail)
        return row, parked, skipped

    # 1. A reported defect is a defect, whatever else the run hit.
    if evidence.defects:
        named = "; ".join(dict.fromkeys([*evidence.negatives, *evidence.defects[:3]]))[:600]
        return _finish("FAIL", f"PAYLOAD_REPORTS_DEFECTS: exit code 0 but {named}" if rc == 0 else None)
    # 2. Structured reasons the check reached no verdict.
    infra = evidence.infra_reason()
    if infra:
        return _finish("BLOCKED", infra)
    # 3. The tool says "not passed" and names nothing: still its verdict.
    if evidence.negatives:
        named = "; ".join(dict.fromkeys(evidence.negatives))
        return _finish("FAIL", f"PAYLOAD_REPORTS_DEFECTS: exit code 0 but {named}" if rc == 0 else None)

    if rc != 0 or row.get("status") == "FAIL":
        if rc < 0:
            return _finish("BLOCKED", f"{INFRA_CRASH}: check was killed by signal {-rc}")
        if rc in _SIGNAL_EXIT_CODES:
            return _finish("BLOCKED", f"{INFRA_CRASH}: check was killed by signal {rc - 128} (exit code {rc})")
        if spec.kind != "pytest":
            # 4. The process itself ended on an exception or rejected its arguments. Whose fault that is is read
            # from the exception's class: broken code of this repository is a defect, the environment is not.
            ended_on = uncaught_exception(stderr) or uncaught_exception(stdout)
            if ended_on:
                kind = exception_kind(ended_on.split(":", 1)[0].strip(), ended_on)
                if kind == CODE_FAULT:
                    return _finish("FAIL", f"{CODE_FAULT}: the check crashed on broken code: {ended_on}")
                if kind == INFRA_TIMEOUT:
                    return _finish("BLOCKED", f"{INFRA_TIMEOUT}: check ended on a time limit: {ended_on}")
                if kind == INFRA_MISSING:
                    return _finish("BLOCKED", f"{INFRA_MISSING}: check crashed: {ended_on}")
                return _finish("BLOCKED", f"{INFRA_CRASH}: check crashed: {ended_on}")
            if rc == 2 and "usage:" in stderr and not reports:
                return _finish("BLOCKED", f"{INFRA_CRASH}: check rejected its arguments: {_last_lines(stderr, count=1)}")
        if evidence.vacuous:
            return _finish("BLOCKED", "VACUOUS_EVIDENCE: " + "; ".join(dict.fromkeys(evidence.vacuous)))
        # 5. A non-zero exit that nothing structured explains away is the check failing.
        return _finish("FAIL", None)

    if evidence.vacuous:
        return _finish("BLOCKED", "VACUOUS_EVIDENCE: exit code 0 but " + "; ".join(dict.fromkeys(evidence.vacuous)))
    if evidence.human_wait:
        return _finish(
            "BLOCKED",
            "VACUOUS_EVIDENCE: exit code 0 but " + "; ".join(dict.fromkeys(evidence.human_wait))
            + ": human-only work remains and this check has no rule that parks it",
        )
    if spec.kind != "pytest" and not reports:
        # What "printed no report" means depends on the check: one asked for JSON owes a JSON report, and any
        # script owes at least a line saying what it did. Silence is never a pass.
        if not stdout.strip() and not stderr.strip():
            return _finish("BLOCKED", "VACUOUS_EVIDENCE: exit code 0 with no output at all: nothing was reported")
        if expects_json_report(spec):
            return _finish(
                "BLOCKED",
                "VACUOUS_EVIDENCE: exit code 0 but no JSON report was found in the output of a check that is asked for one",
            )
    if spec.kind != "pytest" and not asked:
        # A text check that exits 0 and prints its own "not passed" tag contradicts itself.
        said_no = [
            tag.strip() for pair in _TEXT_VERDICT_TAG_RE.findall(stdout) for tag in pair
            if tag.strip() in (_DEFECT_STATUSES | _CRASH_STATUSES) or tag.strip() == "X3_BLOCK"
        ]
        if said_no:
            return _finish("FAIL", f"PAYLOAD_REPORTS_DEFECTS: exit code 0 but the output is tagged {said_no[0]}")
    if expects_json_report(spec) and isinstance(payload, Mapping):
        # Exit code 0 is believed only next to the report's own pass verdict (or the fields its classifier names).
        required = _REQUIRED_REPORT_FIELDS_BY_CLASSIFIER.get(spec.classifier)
        if evidence.positive:
            pass
        elif required:
            absent = [name for name in required if name not in payload]
            if absent:
                return _finish("BLOCKED", "VACUOUS_EVIDENCE: exit code 0 but the report lacks " + ", ".join(absent))
        else:
            return _finish(
                "BLOCKED",
                "VACUOUS_EVIDENCE: exit code 0 but the report carries no pass verdict: none of "
                f"{', '.join(_VERDICT_BOOL_FIELDS)} is true and none of {', '.join(_STATUS_FIELDS)} says it passed",
            )
    return _finish("PASS", None)


def run_preflight(
    agent_id: str,
    *,
    exec_root: Path,
    primary_root: Path,
    launch_info: Mapping[str, Any],
    run_id: str,
    dry_run: bool = True,
    check_executor: Callable[[CheckSpec, Path, str, Mapping[str, str]], dict[str, Any]] | None = None,
    receipts_root: Path | None = None,
) -> dict[str, Any]:
    """Execute read-only preflight checks and emit `COMPLETE`, `PARKED`, `BLOCKED`, or `NEEDS_WORKTREE`.

    Always writes `<run>/preflight.json` (the record later phases are bound to) and, for a terminal outcome, the
    receipt. `COMPLETE` needs every check `PASS`, at least one check, and a HEAD commit that did not move.
    """
    spec = AGENT_SPECS[agent_id]
    receipt_file_path = receipt_path_for(primary_root, agent_id, run_id, receipts_root=receipts_root)
    run_dir = receipt_file_path.parent
    stale_blocked_receipt = _guard_existing_receipt(receipt_file_path)
    judged = git_checkout_state(exec_root, primary_root=primary_root)

    py_bin = resolve_python_bin(exec_root, primary_root)
    env = build_subprocess_env(exec_root, agent_id)
    executor = check_executor or (
        lambda chk, root, py, ch_env: _execute_single_check(chk, exec_root=root, py_bin=py, env=ch_env)
    )

    checks_out: list[dict[str, Any]] = []
    parked_out: list[dict[str, Any]] = []
    skipped_out: list[dict[str, Any]] = []

    for chk in spec.checks:
        raw_res = executor(chk, exec_root, py_bin, env)
        row, p_items, s_items = _classify_preflight_result(chk, raw_res, exec_root=exec_root)
        checks_out.append(row)
        parked_out.extend(p_items)
        skipped_out.extend(s_items)

    coverage = compute_test_coverage(spec, exec_root)

    head_after = git_checkout_state(exec_root, primary_root=primary_root).get("head_sha")
    binding_block: str | None = None
    if not judged.get("head_sha"):
        binding_block = "UNBOUND_CHECKOUT: git could not name the HEAD commit of the checkout that was judged"
    elif head_after != judged["head_sha"]:
        binding_block = (
            f"CHECKOUT_MOVED: HEAD went from {judged['head_sha']} to {head_after} while the checks ran"
        )
    elif not checks_out:
        binding_block = "NO_CHECKS_EXECUTED: nothing ran, so nothing was proven"

    statuses = [c["status"] for c in checks_out]
    if binding_block or any(s == "BLOCKED" for s in statuses):
        outcome = "BLOCKED"
    elif any(s == "FAIL" for s in statuses):
        outcome = "NEEDS_WORKTREE"
    elif parked_out or any(s != "PASS" for s in statuses):
        outcome = "PARKED"
    else:
        outcome = "COMPLETE"

    reason: str | None = None
    if outcome == "BLOCKED":
        parts = [binding_block] if binding_block else []
        parts.extend(f"{c.get('name')}: {c.get('reason') or c.get('detail')}" for c in checks_out if c["status"] == "BLOCKED")
        # A check that could not run decides the outcome, but it must not hide a defect another check did find.
        parts.extend(
            f"ALSO FAILED {c.get('name')}: {str(c.get('detail') or '')[:200]}" for c in checks_out if c["status"] == "FAIL"
        )
        reason = "; ".join(str(p) for p in parts)
    elif outcome == "PARKED":
        reason = _default_reason("PARKED", parked_out, checks_out) or "human-only items remain"
    elif outcome == "NEEDS_WORKTREE":
        reason = "; ".join(f"{c.get('name')}: {str(c.get('detail') or '')[:200]}" for c in checks_out if c["status"] == "FAIL")

    launch_mode = str(launch_info.get("launch") or "pasted")
    sidecar_id = launch_info.get("sidecar_id")
    worktree_val = str(exec_root) if exec_root.resolve() != primary_root.resolve() else None
    branch_val: str | None = None
    if worktree_val:
        br = _git_query(exec_root, ["rev-parse", "--abbrev-ref", "HEAD"])
        branch_val = br.stdout.strip() if br.returncode == 0 and br.stdout.strip() else None

    preflight_file = run_dir / PREFLIGHT_FILENAME
    superseded_preflight = _archive_superseded(preflight_file) if preflight_file.is_file() else None
    _atomic_write_json(
        preflight_file,
        seal(
            {
                "schema_version": PREFLIGHT_SCHEMA_VERSION,
                "agent_id": agent_id,
                "run_id": run_id,
                "launch": launch_mode,
                "sidecar_id": sidecar_id,
                "outcome": outcome,
                "reason": reason,
                "dry_run": bool(dry_run),
                "judged": judged,
                "worktree": worktree_val,
                "branch": branch_val,
                "parked": parked_out,
                "skipped": skipped_out,
                "checks": checks_out,
                "test_coverage": coverage["test_coverage"],
                "not_run": coverage["not_run"],
                "supersedes": superseded_preflight,
                "timestamp_utc": _utc_now_iso(),
            }
        ),
    )

    receipt_file: Path | None = None
    if outcome in TERMINAL_OUTCOMES:
        receipt_file, _ = write_run_receipt(
            primary_root=primary_root,
            agent_id=agent_id,
            run_id=run_id,
            launch=launch_mode,
            outcome=outcome,
            worktree=worktree_val,
            branch=branch_val,
            parked=parked_out,
            skipped=skipped_out,
            checks=checks_out,
            sidecar_id=sidecar_id,
            reason=reason,
            judged=judged,
            source_phase="preflight",
            receipts_root=receipts_root,
        )
    elif stale_blocked_receipt:
        # The earlier BLOCKED receipt of this run id described a preflight record that no longer exists.
        _archive_superseded(receipt_file_path)

    return {
        "agent_id": agent_id,
        "run_id": run_id,
        "launch": launch_mode,
        "sidecar_id": sidecar_id,
        "outcome": outcome,
        "reason": reason,
        "needs_worktree": outcome == "NEEDS_WORKTREE",
        "worktree": worktree_val,
        "branch": branch_val,
        "judged": judged,
        "parked": parked_out,
        "skipped": skipped_out,
        "checks": checks_out,
        "test_coverage": coverage["test_coverage"],
        "not_run": coverage["not_run"],
        "preflight_path": str(preflight_file),
        "receipt_path": str(receipt_file) if receipt_file else None,
    }


def run_provision(
    agent_id: str,
    *,
    primary_root: Path,
    run_id: str,
    branch: str | None = None,
    dry_run: bool = False,
    receipts_root: Path | None = None,
) -> dict[str, Any]:
    """Provision an isolated worktree under `<primary_root>/.worktrees/` via `pr_governance.py start`."""
    spec = AGENT_SPECS[agent_id]
    branch_name = branch or f"chore/{spec.agent_slug}-{run_id}"
    wt_slug = slugify_branch(branch_name)
    worktree_dir = (primary_root / ".worktrees" / wt_slug).resolve()
    plan_rel = f"plans/{spec.agent_slug}-{run_id.split('-')[-1]}.md"

    if dry_run:
        return {
            "agent_id": agent_id,
            "run_id": run_id,
            "status": "DRY_RUN",
            "branch": branch_name,
            "worktree": str(worktree_dir),
            "plan_relpath": plan_rel,
        }

    py_bin = resolve_python_bin(primary_root, primary_root)
    env = build_subprocess_env(primary_root, agent_id)
    pr_gov = primary_root / "tools" / "pr_governance.py"
    proc = subprocess.run(
        [py_bin, "-B", str(pr_gov), "--repo-root", str(primary_root), "start", branch_name],
        cwd=str(primary_root),
        env=env,
        capture_output=True,
        text=True,
        shell=False,
        timeout=120,
        check=False,
    )
    if proc.returncode != 0:
        raise RuntimeError(
            f"pr_governance.py start failed (rc={proc.returncode}): {(proc.stderr or proc.stdout).strip()}"
        )

    try:
        from tools.prompt_scope_isolation import register_active_stage_lease

        register_active_stage_lease(primary_root, agent_id, branch_name, worktree_dir)
    except (ImportError, OSError, ValueError):  # guardian: allow-silent-swallow -- best-effort stage lease registration
        pass

    # The manifest binds this branch and worktree to this run: only what git itself lists as a worktree of this
    # repository, checked out on that branch, is written down as provisioned.
    require_remediation_worktree(worktree_dir, primary_root, phase="provision")
    manifest_path = write_provision_manifest(
        primary_root,
        agent_id=agent_id,
        run_id=run_id,
        branch=branch_name,
        worktree=worktree_dir,
        plan_relpath=plan_rel,
        receipts_root=receipts_root,
    )
    return {
        "agent_id": agent_id,
        "run_id": run_id,
        "status": "PROVISIONED",
        "branch": branch_name,
        "worktree": str(worktree_dir),
        "plan_relpath": plan_rel,
        "manifest_path": str(manifest_path),
    }


def write_provision_manifest(
    primary_root: Path,
    *,
    agent_id: str,
    run_id: str,
    branch: str,
    worktree: Path,
    plan_relpath: str | None = None,
    receipts_root: Path | None = None,
) -> Path:
    """Write `<run>/manifest.json`: the sealed record that this run of this agent owns `branch` and `worktree`."""
    manifest_path = receipt_path_for(primary_root, agent_id, run_id, receipts_root=receipts_root).with_name(
        PROVISION_FILENAME
    )
    _atomic_write_json(
        manifest_path,
        seal(
            {
                "agent_id": agent_id,
                "run_id": run_id,
                "branch": branch,
                "worktree": str(Path(worktree).resolve()),
                "plan_relpath": plan_relpath,
                "provisioned_at_utc": _utc_now_iso(),
            }
        ),
    )
    return manifest_path


def run_provision_binding(
    run_dir: Path, *, agent_id: str, run_id: str, branch: str, worktree: Path
) -> tuple[dict[str, Any] | None, str | None]:
    """`(binding, None)` when this run's provision manifest names `branch` and `worktree`, else `(None, why not)`.

    A branch that another run (or another agent) provisioned and staged is not this run's work, whatever state
    the branch is in.
    """
    manifest, err = load_provision_manifest(run_dir)
    if manifest is None:
        return None, f"run '{run_id}' has no usable provision manifest ({err}); the branch was not provisioned by this run"
    problems = provision_binding_findings(
        manifest, agent_id=agent_id, run_id=run_id, branch=branch, worktree=str(Path(worktree).resolve())
    )
    if problems:
        return None, "; ".join(problems)
    return {"file": PROVISION_FILENAME, "sha256": sha256_file(run_dir / PROVISION_FILENAME)}, None


def staged_manifest_path(primary_root: Path, branch: str) -> Path:
    return primary_root / ".local" / "merge_queue" / "staged_morning_approvals" / f"{slugify_branch(branch)}.json"


def staged_manifest_evidence(
    primary_root: Path, branch: str, *, worktree: Path | None = None
) -> tuple[dict[str, Any] | None, str | None]:
    """Proof that `branch` is staged at its current head: `(evidence, None)` or `(None, why nothing is staged)`.

    `pr_governance.py submit --stage-only` writes the manifest with the branch `head_sha`; a manifest left by an
    earlier staging of a branch that has since moved proves nothing about this run. With `worktree`, git must
    also say that worktree is checked out on `branch` at that same commit, so the staged commit is the one in the
    directory this run worked in.
    """
    path = staged_manifest_path(primary_root, branch)
    if not path.is_file():
        return None, f"no staged manifest at {path}"
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        return None, f"staged manifest {path} is unreadable: {exc}"
    if not isinstance(doc, dict):
        return None, f"staged manifest {path} is not a JSON object"
    head = _git_query(primary_root, ["rev-parse", "--verify", f"refs/heads/{branch}"])
    branch_sha = head.stdout.strip() if head.returncode == 0 else ""
    manifest_sha = str(doc.get("head_sha") or "")
    if not branch_sha or manifest_sha != branch_sha:
        return None, (
            f"staged manifest {path} names commit {manifest_sha or 'none'} but branch '{branch}' "
            f"is at {branch_sha or 'an unknown commit'}"
        )
    if doc.get("branch") not in (None, branch):
        return None, f"staged manifest {path} is for branch {doc.get('branch')!r}, not '{branch}'"
    if worktree is not None:
        wt_branch = _git_query(worktree, ["symbolic-ref", "--quiet", "--short", "HEAD"])
        wt_head = _git_query(worktree, ["rev-parse", "HEAD"])
        on_branch = wt_branch.stdout.strip() if wt_branch.returncode == 0 else ""
        at_sha = wt_head.stdout.strip() if wt_head.returncode == 0 else ""
        if on_branch != branch or at_sha != branch_sha:
            return None, (
                f"worktree '{worktree}' is on branch {on_branch or 'none (detached)'!r} at "
                f"{at_sha or 'an unknown commit'}, not on the staged branch '{branch}' at {branch_sha}"
            )
    return {"path": str(path), "sha256": sha256_file(path), "head_sha": manifest_sha}, None


def _run_stage_command(
    name: str, cmd: Sequence[str], *, cwd: Path, env: Mapping[str, str], timeout_s: int, detail_chars: int = 400
) -> dict[str, Any]:
    """Run one stage gate; a timeout or a process that cannot start is a `BLOCKED` row, never an exception."""
    try:
        proc = subprocess.run(
            list(cmd),
            cwd=str(cwd),
            env=dict(env),
            capture_output=True,
            text=True,
            shell=False,
            timeout=timeout_s,
            check=False,
        )
    except subprocess.TimeoutExpired as exc:
        return {
            "name": name,
            "exit_code": 124,
            "status": "BLOCKED",
            "reason": f"TIMEOUT: {name} exceeded its {timeout_s}s limit",
            "detail": f"{name} timed out after {timeout_s}s",
            "output_sha256": _digest_output(exc.stdout, exc.stderr),
        }
    except OSError as exc:
        return {
            "name": name,
            "exit_code": 127,
            "status": "BLOCKED",
            "reason": f"INFRASTRUCTURE_CRASH: {name} could not start: {exc}",
            "detail": str(exc),
            "output_sha256": _digest_output("", str(exc)),
        }
    return {
        "name": name,
        "exit_code": proc.returncode,
        "status": "PASS" if proc.returncode == 0 else "FAIL",
        "detail": (proc.stderr or proc.stdout).strip()[-detail_chars:],
        "output_sha256": _digest_output(proc.stdout, proc.stderr),
    }


def run_stage(
    agent_id: str,
    *,
    exec_root: Path,
    primary_root: Path,
    launch_info: Mapping[str, Any],
    run_id: str,
    branch: str | None = None,
    worktree: Path | None = None,
    title: str | None = None,
    auto_commit: bool = False,
    skip_readiness_run: bool = False,
    dry_run: bool = False,
    receipts_root: Path | None = None,
) -> dict[str, Any]:
    """Validate and stage branch via `pr_governance.py submit <branch> --stage-only` (never merges to main).

    `STAGED` is recorded only when the run's preflight record exists, the run's provision manifest names this
    branch and worktree, the worktree is a registered git worktree of this repository checked out on the branch,
    and the staged manifest names the branch's current head. A submit that exits 0 while nothing is staged is
    `BLOCKED` with `stage_result: NOTHING_STAGED`.
    """
    spec = AGENT_SPECS[agent_id]
    wt_dir = require_remediation_worktree(worktree or exec_root, primary_root, phase="stage")

    target_branch = branch
    if not target_branch:
        br_proc = _git_query(wt_dir, ["rev-parse", "--abbrev-ref", "HEAD"])
        target_branch = br_proc.stdout.strip() if br_proc.returncode == 0 else ""
    if not target_branch or target_branch in ("main", "master", "HEAD"):
        raise ValueError(f"STAGE_ERROR: invalid target branch '{target_branch}' for --stage-only submission.")
    wt_branch_proc = _git_query(wt_dir, ["symbolic-ref", "--quiet", "--short", "HEAD"])
    wt_branch = wt_branch_proc.stdout.strip() if wt_branch_proc.returncode == 0 else ""
    if wt_branch != target_branch:
        raise ValueError(
            f"STAGE_ERROR: worktree '{wt_dir}' is on branch {wt_branch or 'none (detached)'!r}, "
            f"not on the branch to stage '{target_branch}'."
        )

    resolved_title = (title or spec.default_title).strip()
    py_bin = resolve_python_bin(wt_dir, primary_root)
    env = build_subprocess_env(wt_dir, agent_id)
    launch_mode = str(launch_info.get("launch") or "pasted")
    sidecar_id = launch_info.get("sidecar_id")
    checks_log: list[dict[str, Any]] = []
    run_dir = receipt_path_for(primary_root, agent_id, run_id, receipts_root=receipts_root).parent
    preflight_record, preflight_err = load_preflight_record(run_dir)

    if dry_run:
        return {
            "agent_id": agent_id,
            "run_id": run_id,
            "launch": launch_mode,
            "status": "DRY_RUN",
            "branch": target_branch,
            "worktree": str(wt_dir),
            "title": resolved_title,
            "stage_only": True,
            "preflight_record_found": preflight_record is not None,
        }

    def _finish(outcome: str, reason: str | None, stage_result: str, extra: Mapping[str, Any] | None = None) -> dict[str, Any]:
        rec_p, rec_payload = write_run_receipt(
            primary_root=primary_root,
            agent_id=agent_id,
            run_id=run_id,
            launch=launch_mode,
            outcome=outcome,
            worktree=str(wt_dir) if wt_dir.is_dir() else None,
            branch=target_branch,
            checks=checks_log,
            sidecar_id=sidecar_id,
            reason=reason,
            judged=git_checkout_state(wt_dir, primary_root=primary_root),
            source_phase="stage",
            receipts_root=receipts_root,
            extra={"stage_result": stage_result, **(dict(extra) if extra else {})},
        )
        return {**rec_payload, "receipt_path": str(rec_p)}

    if preflight_record is None:
        return _finish(
            "BLOCKED",
            f"NO_PREFLIGHT_RECORD: run '{run_id}' has no usable preflight record ({preflight_err}); "
            "pass the --run-id that --phase preflight printed",
            "NOT_ATTEMPTED",
        )
    preflight_problems = validate_preflight_record(preflight_record, agent_id=agent_id, run_id=run_id)
    if preflight_problems or preflight_record.get("outcome") not in STAGED_PREFLIGHT_OUTCOMES:
        why = "; ".join(preflight_problems) or (
            f"preflight outcome is {preflight_record.get('outcome')!r}, staging follows {STAGED_PREFLIGHT_OUTCOMES}"
        )
        return _finish("BLOCKED", f"PREFLIGHT_RECORD_INCONSISTENT: {why}", "NOT_ATTEMPTED")
    provision_ref, not_bound = run_provision_binding(
        run_dir, agent_id=agent_id, run_id=run_id, branch=target_branch, worktree=wt_dir
    )
    if provision_ref is None:
        return _finish("BLOCKED", f"NOT_PROVISIONED_BY_THIS_RUN: {not_bound}", "NOT_ATTEMPTED")

    if auto_commit:
        st_proc = _git_query(wt_dir, ["status", "--porcelain"], timeout_s=120)
        if st_proc.stdout.strip():
            for g_name, g_cmd, g_timeout in (
                ("git_add", ["git", "add", "-A"], 30),
                ("git_commit", ["git", "commit", "-m", resolved_title], 120),
            ):
                row = _run_stage_command(g_name, g_cmd, cwd=wt_dir, env=sanitized_git_env(), timeout_s=g_timeout)
                if row["status"] != "PASS":
                    checks_log.append(row)
                    return _finish("BLOCKED", f"{g_name} failed: {row.get('reason') or row['detail']}", "NOT_ATTEMPTED")

    gate_cmds: list[tuple[str, list[str]]] = [
        (
            "validate_sidecar_separation",
            [py_bin, "-B", str(wt_dir / "tools" / "validate_sidecar_separation.py"), "--repo-root", str(wt_dir), "--json"],
        ),
        (
            "validate_turn_gates",
            [py_bin, "-B", str(wt_dir / "tools" / "validate_turn_gates.py"), "--mode", "all", "--repository-root", str(wt_dir)],
        ),
        (
            "verify_commit",
            [py_bin, "-B", str(wt_dir / "tools" / "verify_commit.py"), "--repo-root", str(wt_dir)],
        ),
    ]
    for g_name, g_cmd in gate_cmds:
        row = _run_stage_command(g_name, g_cmd, cwd=wt_dir, env=env, timeout_s=240)
        checks_log.append(row)
        if row["status"] != "PASS":
            return _finish(
                "BLOCKED",
                f"stage gate {g_name} did not pass: {row.get('reason') or row['detail'] or 'exit ' + str(row['exit_code'])}",
                "NOT_ATTEMPTED",
            )

    submit_cmd = [
        py_bin,
        "-B",
        str(wt_dir / "tools" / "pr_governance.py"),
        "-C",
        str(wt_dir),
        "--repo-root",
        str(primary_root),
        "submit",
        target_branch,
        "--stage-only",
        "--title",
        resolved_title,
    ]
    if skip_readiness_run:
        submit_cmd.append("--skip-readiness-run")

    submit_row = _run_stage_command(
        "pr_governance_submit_stage_only", submit_cmd, cwd=wt_dir, env=env, timeout_s=2700, detail_chars=500
    )
    checks_log.append(submit_row)
    if submit_row["status"] != "PASS":
        return _finish(
            "BLOCKED",
            f"pr_governance submit --stage-only did not pass: {submit_row.get('reason') or submit_row['detail']}",
            "SUBMIT_FAILED",
        )

    evidence, nothing_staged = staged_manifest_evidence(primary_root, target_branch, worktree=wt_dir)
    if evidence is None:
        return _finish(
            "BLOCKED",
            f"NOTHING_STAGED: pr_governance submit --stage-only exited 0 but {nothing_staged}",
            "NOTHING_STAGED",
            {"staged_manifest": None},
        )
    return _finish(
        "STAGED",
        None,
        "STAGED",
        {"staged_manifest": evidence["path"], "staged_manifest_evidence": evidence, "provision": provision_ref},
    )


def record_terminal_receipt(
    agent_id: str,
    *,
    exec_root: Path,
    primary_root: Path,
    launch_info: Mapping[str, Any],
    run_id: str,
    outcome: str,
    launch: str | None = None,
    reason: str | None = None,
    worktree: Path | None = None,
    branch: str | None = None,
    parked: Sequence[Mapping[str, Any]] = (),
    skipped: Sequence[Mapping[str, Any]] = (),
    claimed_checks: Sequence[Mapping[str, Any]] = (),
    receipts_root: Path | None = None,
) -> dict[str, Any]:
    """`--phase receipt`: close a run with a caller-stated outcome, bound to what is on disk for that run.

    `COMPLETE` and `STAGED` cannot be minted here: they need the run's preflight record, and it must agree.
    `COMPLETE`: the preflight itself was `COMPLETE`. `STAGED`: this run's provision manifest names the branch and
    worktree, git lists the worktree as a worktree of this repository checked out on that branch, and a staged
    manifest names that same commit. `PARKED` and `BLOCKED` stay writable but must carry a reason, and a `PARKED`
    receipt records what it was parked over (`park_basis`): a preflight that found defects, a preflight with no
    verdict, or nothing executed at all is written down as that, and `clean_close` is false. Checks the caller
    lists are kept apart as `supplemental_checks` (self-reported); the receipt's `checks` are the ones the
    preflight captured.
    """
    if outcome not in TERMINAL_OUTCOMES:
        raise ValueError(f"Invalid terminal receipt outcome '{outcome}' (expected one of {TERMINAL_OUTCOMES}).")
    out_path = receipt_path_for(primary_root, agent_id, run_id, receipts_root=receipts_root)
    run_dir = out_path.parent
    record, record_err = load_preflight_record(run_dir)
    if record is not None:
        problems = validate_preflight_record(record, agent_id=agent_id, run_id=run_id)
        if problems:
            raise ReceiptBindingError("RECEIPT_BINDING_ERROR: preflight record is not usable: " + "; ".join(problems))

    if out_path.is_file():
        try:
            existing = json.loads(out_path.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, json.JSONDecodeError):
            existing = None
        if isinstance(existing, dict) and existing.get("outcome") == outcome:
            kind, _problems = validate_receipt(existing, run_dir)
            if kind == "valid":
                return {
                    **existing,
                    "receipt_path": str(out_path),
                    "already_recorded": True,
                    "clean_close": is_clean_close(existing),
                }

    detected_launch = str(launch_info.get("launch") or "pasted")
    bound_launch = str(record.get("launch")) if record is not None else detected_launch
    if launch and launch != bound_launch:
        raise ReceiptBindingError(
            f"RECEIPT_BINDING_ERROR: --launch {launch} contradicts the launch mode "
            f"{'the preflight record' if record is not None else 'detection'} reported ({bound_launch})."
        )

    extra: dict[str, Any] = {
        "supplemental_checks": [{**_with_output_digest(c), "self_reported": True} for c in claimed_checks]
    }
    worktree_val = str(Path(worktree).resolve()) if worktree else None
    if outcome in ("COMPLETE", "STAGED") and record is None:
        raise ReceiptBindingError(
            f"RECEIPT_BINDING_ERROR: {outcome} needs the preflight record of run '{run_id}' ({record_err})."
        )
    bound = record or {}
    if outcome == "COMPLETE":
        if bound.get("outcome") != "COMPLETE":
            raise ReceiptBindingError(
                f"RECEIPT_BINDING_ERROR: COMPLETE needs a preflight in which every check passed and at least one "
                f"ran; the preflight record of run '{run_id}' says {bound.get('outcome')!r}."
            )
        checks = list(bound.get("checks") or [])
        judged = dict(bound.get("judged") or {})
    elif outcome == "STAGED":
        if bound.get("outcome") not in STAGED_PREFLIGHT_OUTCOMES:
            raise ReceiptBindingError(
                f"RECEIPT_BINDING_ERROR: STAGED follows a preflight outcome in {STAGED_PREFLIGHT_OUTCOMES}; "
                f"the preflight record of run '{run_id}' says {bound.get('outcome')!r}."
            )
        if not worktree or not branch:
            raise ReceiptBindingError("RECEIPT_BINDING_ERROR: STAGED needs --worktree and --branch.")
        wt_dir = require_remediation_worktree(worktree, primary_root, phase="receipt")
        provision_ref, not_bound = run_provision_binding(
            run_dir, agent_id=agent_id, run_id=run_id, branch=branch, worktree=wt_dir
        )
        if provision_ref is None:
            raise ReceiptBindingError(f"RECEIPT_BINDING_ERROR: STAGED but {not_bound}.")
        evidence, nothing_staged = staged_manifest_evidence(primary_root, branch, worktree=wt_dir)
        if evidence is None:
            raise ReceiptBindingError(f"RECEIPT_BINDING_ERROR: STAGED but {nothing_staged}.")
        checks = []
        judged = git_checkout_state(wt_dir, primary_root=primary_root)
        extra.update(
            {
                "stage_result": "STAGED",
                "staged_manifest": evidence["path"],
                "staged_manifest_evidence": evidence,
                "provision": provision_ref,
            }
        )
    else:
        checks = list(record.get("checks") or []) if record is not None else []
        judged = (
            dict(record.get("judged") or {})
            if record is not None
            else git_checkout_state(exec_root, primary_root=primary_root)
        )
        reason = (reason or "").strip() or _default_reason(outcome, [dict(p) for p in parked], [])
        if not reason:
            raise ReceiptBindingError(f"RECEIPT_BINDING_ERROR: {outcome} needs --reason (or parked items that carry one).")

    rec_path, rec_payload = write_run_receipt(
        primary_root=primary_root,
        agent_id=agent_id,
        run_id=run_id,
        launch=bound_launch,
        outcome=outcome,
        worktree=worktree_val,
        branch=branch,
        parked=parked,
        skipped=skipped,
        checks=checks,
        sidecar_id=launch_info.get("sidecar_id"),
        reason=reason,
        judged=judged,
        source_phase="receipt",
        receipts_root=receipts_root,
        extra=extra,
    )
    return {
        **rec_payload,
        "receipt_path": str(rec_path),
        "already_recorded": False,
        "clean_close": is_clean_close(rec_payload),
    }


def is_clean_close(receipt: Mapping[str, Any]) -> bool:
    """Whether a terminal receipt closes its run with nothing left open.

    `BLOCKED` never does, and `PARKED` does only when it was parked on a human queue: parked over a preflight
    that found defects, over a preflight with no verdict, or with nothing executed, the work is still there.
    """
    outcome = receipt.get("outcome")
    if outcome == "PARKED":
        return receipt.get("park_basis") == PARK_HUMAN_QUEUE
    return outcome in ("COMPLETE", "STAGED")


def _parse_json_list_arg(raw: str | None, label: str) -> list[dict[str, Any]]:
    if not raw:
        return []
    val = json.loads(raw)
    if not isinstance(val, list):
        raise ValueError(f"{label} must be a JSON array")
    return [dict(item) for item in val if isinstance(item, Mapping)]


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Unified sidecar assurance launch entrypoint.")
    parser.add_argument(
        "--agent",
        required=True,
        choices=sorted(AGENT_SPECS.keys()),
        help="Target consolidated sidecar agent ID.",
    )
    parser.add_argument(
        "--phase",
        required=True,
        choices=ALL_PHASES,
        help="Lifecycle phase to execute.",
    )
    parser.add_argument(
        "--run-id",
        default=None,
        help=(
            "Run identifier. Preflight generates one when omitted; provision, stage and receipt continue a run, "
            "so they take the id preflight printed or fall back to the agent's newest run without a receipt."
        ),
    )
    parser.add_argument("--branch", default=None, help="Target feature branch for provision/stage/receipt.")
    parser.add_argument("--worktree", type=Path, default=None, help="Target worktree path for stage/receipt.")
    parser.add_argument("--title", default=None, help="Conventional merge/commit title for --phase stage.")
    parser.add_argument("--auto-commit", action="store_true", help="Commit dirty worktree edits before staging.")
    parser.add_argument("--skip-readiness-run", action="store_true", help="Pass --skip-readiness-run to pr_governance submit.")
    parser.add_argument("--dry-run", action="store_true", help="Run non-mutating dry-run mode.")
    parser.add_argument("--json", action="store_true", help="Emit structured JSON output.")
    parser.add_argument("--launch", choices=("run_button", "pasted"), default=None, help="Explicit launch mode for --phase receipt.")
    parser.add_argument("--outcome", choices=TERMINAL_OUTCOMES, default=None, help="Terminal outcome for --phase receipt.")
    parser.add_argument("--reason", default=None, help="Why the run is PARKED or BLOCKED (required for those outcomes).")
    parser.add_argument("--parked-json", default=None, help="JSON array of parked items for --phase receipt.")
    parser.add_argument("--skipped-json", default=None, help="JSON array of skipped items for --phase receipt.")
    parser.add_argument(
        "--checks-json",
        default=None,
        help="JSON array of self-reported check results for --phase receipt (kept as supplemental_checks).",
    )
    parser.add_argument(
        "--receipts-root",
        type=Path,
        default=None,
        help="Receipts directory (default <primary_root>/.local/sidecar_runs); for tests and audits.",
    )
    return parser


def _emit(args: argparse.Namespace, payload: Mapping[str, Any], text: str, *, error: bool = False) -> None:
    if args.json:
        print(json.dumps(dict(payload), indent=2))
    else:
        print(text, file=sys.stderr if error else sys.stdout)


def _blocked_exit(
    args: argparse.Namespace,
    *,
    primary_root: Path | None,
    run_id: str | None,
    launch: str,
    sidecar_id: str | None,
    error: str,
    judged: Mapping[str, Any] | None,
    receipts_root: Path | None,
    exit_code: int = 1,
    write_receipt: bool = True,
) -> int:
    """Report a blocked phase and, wherever a primary root is known, leave a `BLOCKED` receipt that says why."""
    payload: dict[str, Any] = {"status": "ERROR", "outcome": "BLOCKED", "error": error, "receipt_path": None}
    if write_receipt and primary_root is not None:
        rid = run_id or _generate_run_id()
        try:
            rec_path, _ = write_run_receipt(
                primary_root=primary_root,
                agent_id=args.agent,
                run_id=rid,
                launch=launch,
                outcome="BLOCKED",
                sidecar_id=sidecar_id,
                reason=error,
                judged=judged,
                source_phase=str(args.phase),
                receipts_root=receipts_root,
            )
            payload.update({"run_id": rid, "receipt_path": str(rec_path)})
        except (ReceiptExistsError, ReceiptBindingError, ValueError, OSError) as exc:
            payload["receipt_error"] = str(exc)
    _emit(args, payload, error, error=True)
    return exit_code


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    receipts_root = args.receipts_root.resolve() if args.receipts_root else None

    try:
        exec_root, primary_root = resolve_repo_roots()
    except RepoContainmentError as exc:
        # The launch directory is wrong, but the repository that holds this script is known: the receipt goes there.
        home_root = _script_primary_root()
        if home_root is not None and not (home_root / "automations" / "prompts").is_dir():
            home_root = None
        cwd = Path.cwd()
        launch = "pasted"
        sidecar_id = None
        if home_root is not None:
            info = detect_launch_mode(args.agent, exec_root=cwd, primary_root=home_root)
            launch, sidecar_id = str(info["launch"]), info.get("sidecar_id")
        return _blocked_exit(
            args,
            primary_root=home_root,
            run_id=args.run_id,
            launch=launch,
            sidecar_id=sidecar_id,
            error=str(exc),
            judged={"checkout": str(cwd), "checkout_kind": None, "head_sha": None, "tree_state": "unknown"},
            receipts_root=receipts_root,
            exit_code=2,
            # `detect` is read-only wherever it is launched from: it reports the refusal and writes nothing.
            write_receipt=args.phase != "detect",
        )

    launch_info = detect_launch_mode(
        args.agent,
        exec_root=exec_root,
        primary_root=primary_root,
    )
    launch_mode = str(launch_info["launch"])
    sidecar_id = launch_info.get("sidecar_id")

    def _blocked(error: str, run_id: str | None, *, write_receipt: bool = True) -> int:
        return _blocked_exit(
            args,
            primary_root=primary_root,
            run_id=run_id,
            launch=launch_mode,
            sidecar_id=sidecar_id,
            error=error,
            judged=git_checkout_state(exec_root, primary_root=primary_root),
            receipts_root=receipts_root,
            write_receipt=write_receipt,
        )

    def _continued_run_id(*, required: bool) -> str | None:
        """Run id for a phase that continues a run: the explicit one, else the agent's newest open run."""
        if args.run_id:
            return str(args.run_id)
        open_id = resolve_open_run_id(primary_root, args.agent, receipts_root=receipts_root)
        if open_id or not required:
            return open_id
        raise RunIdResolutionError(
            f"RUN_ID_REQUIRED: --phase {args.phase} continues a run, but --run-id was not given and "
            f"{args.agent} has no run with a preflight record and no receipt. Pass the run_id that "
            "--phase preflight printed."
        )

    if args.phase == "detect":
        if args.json:
            print(json.dumps(launch_info, indent=2))
        else:
            print(f"[{launch_info['launch']}] agent={args.agent} sidecar_id={launch_info['sidecar_id']} ({launch_info['detection_source']})")
        return 0

    if args.phase == "preflight":
        run_id = args.run_id or _generate_run_id()
        try:
            res = run_preflight(
                args.agent,
                exec_root=exec_root,
                primary_root=primary_root,
                launch_info=launch_info,
                run_id=run_id,
                dry_run=bool(args.dry_run),
                receipts_root=receipts_root,
            )
        except ReceiptExistsError as exc:
            return _blocked(str(exc), run_id, write_receipt=False)
        except (ReceiptBindingError, ValueError, OSError, subprocess.SubprocessError) as exc:
            return _blocked(f"PREFLIGHT_ERROR: {type(exc).__name__}: {exc}", run_id)
        if args.json:
            print(json.dumps(res, indent=2))
        else:
            print(f"[{res['outcome']}] agent={args.agent} run_id={run_id} launch={res['launch']} receipt={res['receipt_path']}")
            for chk in res["checks"]:
                if chk["status"] != "PASS":
                    print(f"  - {chk.get('name')}: {chk['status']} {chk.get('reason') or ''} {str(chk.get('detail') or '')[:400]}")
        return 1 if res["outcome"] == "BLOCKED" else 0

    if args.phase == "provision":
        try:
            run_id = _continued_run_id(required=not args.dry_run) or _generate_run_id()
        except RunIdResolutionError as exc:
            # No run to continue means nothing was started: the refusal is reported, and no run folder is invented.
            return _blocked(str(exc), None, write_receipt=False)
        try:
            res = run_provision(
                args.agent,
                primary_root=primary_root,
                run_id=run_id,
                branch=args.branch,
                dry_run=bool(args.dry_run),
                receipts_root=receipts_root,
            )
        except (RuntimeError, ValueError, OSError, subprocess.SubprocessError) as exc:
            return _blocked(f"PROVISION_ERROR: {exc}", run_id)
        if args.json:
            print(json.dumps(res, indent=2))
        else:
            print(f"[{res['status']}] worktree={res['worktree']} branch={res['branch']}")
        return 0

    if args.phase == "stage":
        try:
            run_id = _continued_run_id(required=not args.dry_run) or _generate_run_id()
        except RunIdResolutionError as exc:
            # No run to continue means nothing was started: the refusal is reported, and no run folder is invented.
            return _blocked(str(exc), None, write_receipt=False)
        try:
            res = run_stage(
                args.agent,
                exec_root=exec_root,
                primary_root=primary_root,
                launch_info=launch_info,
                run_id=run_id,
                branch=args.branch,
                worktree=args.worktree,
                title=args.title,
                auto_commit=bool(args.auto_commit),
                skip_readiness_run=bool(args.skip_readiness_run),
                dry_run=bool(args.dry_run),
                receipts_root=receipts_root,
            )
        except ReceiptExistsError as exc:
            return _blocked(str(exc), run_id, write_receipt=False)
        except (RepoContainmentError, ReceiptBindingError, ValueError, OSError, subprocess.SubprocessError) as exc:
            return _blocked(str(exc), run_id, write_receipt=not args.dry_run)
        if args.json:
            print(json.dumps(res, indent=2))
        else:
            print(
                f"[{res.get('outcome', res.get('status'))}] branch={res.get('branch')} "
                f"receipt={res.get('receipt_path')} {res.get('reason') or ''}"
            )
        return 1 if res.get("outcome") == "BLOCKED" else 0

    # --phase receipt
    if not args.outcome:
        parser.error("--phase receipt requires --outcome COMPLETE|STAGED|PARKED|BLOCKED")
    try:
        # COMPLETE and STAGED close a run that preflight opened; PARKED and BLOCKED may also record a run that
        # never reached preflight, which then gets its own id.
        run_id = _continued_run_id(required=args.outcome in ("COMPLETE", "STAGED")) or _generate_run_id()
        out = record_terminal_receipt(
            args.agent,
            exec_root=exec_root,
            primary_root=primary_root,
            launch_info=launch_info,
            run_id=run_id,
            outcome=args.outcome,
            launch=args.launch,
            reason=args.reason,
            worktree=args.worktree,
            branch=args.branch,
            parked=_parse_json_list_arg(args.parked_json, "--parked-json"),
            skipped=_parse_json_list_arg(args.skipped_json, "--skipped-json"),
            claimed_checks=_parse_json_list_arg(args.checks_json, "--checks-json"),
            receipts_root=receipts_root,
        )
    except (
        RunIdResolutionError,
        ReceiptExistsError,
        ReceiptBindingError,
        RepoContainmentError,
        ValueError,
        OSError,
    ) as exc:
        # A refused receipt is reported, never written: the run keeps whatever record it already has.
        return _blocked(str(exc), None, write_receipt=False)
    label = str(out["outcome"]) + (f":{out['park_basis']}" if out.get("park_basis") else "")
    if args.json:
        print(json.dumps(out, indent=2))
    else:
        print(f"[{label}] receipt written: {out['receipt_path']}")
        if not out.get("clean_close"):
            print(f"  not a clean close: {out.get('reason')}", file=sys.stderr)
    # The receipt is on disk either way; the exit code says whether the run closed with nothing left open.
    return 0 if out.get("clean_close") else 1


if __name__ == "__main__":
    raise SystemExit(main())
