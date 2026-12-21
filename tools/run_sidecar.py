#!/usr/bin/env python3
"""Unified Sidecar Automation Entrypoint for Agents Repository Assurance Workflows.

Provides fail-closed repository containment, deterministic launch-mode detection
(`run_button` vs `pasted`), read-only preflight classification (`COMPLETE`, `PARKED`,
`BLOCKED`, `NEEDS_WORKTREE`), governed worktree provisioning, `--stage-only` PR
staging (never mutating `main`), and durable gitignored run receipts under
`<primary_root>/.local/sidecar_runs/<agent_id>/<run_id>/receipt.json`.
"""
from __future__ import annotations

import argparse
from dataclasses import dataclass
from datetime import datetime, timezone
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
from tools.bounded_execution import failure_tail, run_bounded  # noqa: E402
from tools.live_canary_release_auditor import OPENAI_CLI_CANARY_PILLAR, VECTOR_DB_PROBE_TIMEOUT_S  # noqa: E402
from tools.run_drift_gate import DRIFT_CHECK_BUDGETS_S  # noqa: E402
from tools.verify_main_readiness import READINESS_STAGE_BUDGETS_S  # noqa: E402

# Caps for checks that also run inside a Tier 2 gate come from that gate's table (R-SSOT) instead of being
# restated here with smaller values that killed the check before the gate's own limit could.
_CANARY_STAGE = "11. Live Keyless Canary, MCP Vector DB, Graph Portal & Release Gate"

bootstrap_shared_venv(_SCRIPT_REPO_HINT)

RECEIPT_SCHEMA_VERSION = "agents.sidecar_run_receipt.v1"
TERMINAL_OUTCOMES = ("COMPLETE", "STAGED", "PARKED", "BLOCKED")
ALL_PHASES = ("detect", "preflight", "provision", "stage", "receipt")


class RepoContainmentError(RuntimeError):
    """Raised when execution occurs outside the `agents` repository checkout or worktrees."""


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
                timeout_s=240,
            ),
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
                    "outreach_engine/tests",
                    "tests/unit/test_lint_prompt_validator_vocab_symmetry.py",
                    "-q",
                    "-p",
                    "no:cacheprovider",
                    "--timeout=60",
                ),
                timeout_s=300,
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
                    "apps_eval/tests/test_apps_lic_dev_suite.py",
                    "-q",
                    "-p",
                    "no:cacheprovider",
                    "--timeout=60",
                ),
                timeout_s=240,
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
                    "--timeout=60",
                ),
                # The live stdio test carries its own marker (probe budget + 30s); the rest finish well inside 120s.
                timeout_s=VECTOR_DB_PROBE_TIMEOUT_S + 30 + 120,
            ),
        ),
    ),
}


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _generate_run_id() -> str:
    return f"{datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')}-{secrets.token_hex(3)}"


def _git_query(cwd: Path, args: Sequence[str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", *args],
        cwd=str(cwd),
        env=sanitized_git_env(),
        capture_output=True,
        text=True,
        shell=False,
        timeout=10,
        check=False,
    )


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
    in_repo_worktree = (primary_root / ".worktrees").resolve() in toplevel.parents
    if toplevel != primary_root and not in_repo_worktree:
        raise RepoContainmentError(
            f"REPO_CONTAINMENT_ERROR: checkout '{toplevel}' is outside '{primary_root}' and its '.worktrees/' directory."
        )
    return toplevel, primary_root


def resolve_python_bin(exec_root: Path, primary_root: Path) -> str:
    """Resolve the shared `.venv/bin/python` interpreter without relying on bare `python3`."""
    for base in (exec_root, primary_root):
        cand = base / ".venv" / "bin" / "python"
        if cand.is_file() and os.access(cand, os.X_OK):
            return str(cand)
    return sys.executable


def build_subprocess_env(
    exec_root: Path,
    agent_id: str,
    base_env: Mapping[str, str] | None = None,
) -> dict[str, str]:
    """Build sanitized subprocess env setting PYTHONDONTWRITEBYTECODE, AGY_SIDECAR_AGENT_ID, and PYTHONPATH."""
    env = dict(os.environ if base_env is None else base_env)
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    env["AGY_SIDECAR_AGENT_ID"] = agent_id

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


def _resolve_agentapi_bin(explicit: Path | str | None = None) -> Path | None:
    if explicit is not None:
        p = Path(explicit).expanduser()
        return p if p.is_file() else None
    env_bin = os.environ.get("ANTIGRAVITY_AGENTAPI_BIN", "").strip()
    if env_bin:
        p = Path(env_bin).expanduser()
        return p if p.is_file() else None
    default_bin = Path.home() / ".gemini" / "antigravity" / "bin" / "agentapi"
    if default_bin.is_file():
        return default_bin
    found = shutil.which("agentapi")
    return Path(found) if found else None


def _extract_sidecar_id_from_metadata(payload: Any) -> tuple[str | None, str, str]:
    """Return `(sidecar_id, root_conversation_id, parent_conversation_id)` from agentapi JSON."""
    if not isinstance(payload, Mapping):
        return None, "", ""
    meta = (
        (payload.get("response") or {}).get("conversationMetadata", {}).get("metadata")
        if isinstance(payload.get("response"), Mapping)
        else payload.get("metadata")
    )
    if not isinstance(meta, Mapping):
        meta = payload
    root_id = str(meta.get("rootConversationId") or "").strip()
    parent_id = str(meta.get("parentConversationId") or "").strip()
    source_meta = meta.get("sourceMetadata")
    if isinstance(source_meta, Mapping):
        sidecar = source_meta.get("sidecar")
        if isinstance(sidecar, Mapping):
            sid = sidecar.get("sidecarId") or sidecar.get("id") or sidecar.get("sidecar_id")
            if sid and str(sid).strip():
                return str(sid).strip(), root_id, parent_id
    return None, root_id, parent_id


def _query_agentapi_metadata(agentapi_bin: Path, conversation_id: str) -> dict[str, Any] | None:
    if not conversation_id:
        return None
    try:
        proc = subprocess.run(
            [str(agentapi_bin), "get-conversation-metadata", conversation_id],
            capture_output=True,
            text=True,
            shell=False,
            timeout=10,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if proc.returncode != 0 or not proc.stdout.strip():
        return None
    try:
        parsed = json.loads(proc.stdout)
        return parsed if isinstance(parsed, dict) else None
    except json.JSONDecodeError:
        return None


def _scan_sidecar_data_events(app_data_dir: Path, target_conv_ids: set[str]) -> str | None:
    """Fallback scan of `<app_data_dir>/sidecar_data/*/events/*.json` matching any target conversationId."""
    sidecar_root = app_data_dir / "sidecar_data"
    if not target_conv_ids or not sidecar_root.is_dir():
        return None

    event_files: list[tuple[float, Path]] = []
    for ev_path in sidecar_root.glob("*/events/*.json"):
        if not ev_path.is_file():
            continue
        try:
            mtime = ev_path.stat().st_mtime
        except OSError:
            mtime = 0.0
        event_files.append((mtime, ev_path))

    event_files.sort(key=lambda item: item[0], reverse=True)
    for _, ev_path in event_files:
        try:
            doc = json.loads(ev_path.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, json.JSONDecodeError):
            continue
        if isinstance(doc, Mapping) and str(doc.get("conversationId") or "").strip() in target_conv_ids:
            return ev_path.parent.parent.name
    return None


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
    agentapi_bin: Path | str | None = None,
    app_data_dir: Path | None = None,
    metadata_fetcher: Callable[[str], Mapping[str, Any] | None] | None = None,
    claude_sessions_root: Path | None = None,
) -> dict[str, Any]:
    """Detect `(A) run_button` vs `(B) pasted` from real runtime metadata (never prompt text)."""
    eff_env = os.environ if env is None else env
    conv_id = str(eff_env.get("ANTIGRAVITY_CONVERSATION_ID") or "").strip()
    env_root_id = ""
    env_parent_id = ""
    raw_src_meta = str(eff_env.get("ANTIGRAVITY_SOURCE_METADATA") or "").strip()
    if raw_src_meta.startswith("{"):
        try:
            parsed_sm = json.loads(raw_src_meta)
            if isinstance(parsed_sm, Mapping):
                env_root_id = str(parsed_sm.get("rootConversationId") or "").strip()
                env_parent_id = str(parsed_sm.get("parentConversationId") or "").strip()
        except json.JSONDecodeError:
            pass

    def _finish(launch: str, sidecar_id: str | None, source: str, root_cid: str) -> dict[str, Any]:
        return {
            "agent_id": agent_id,
            "agent_slug": AGENT_SPECS[agent_id].agent_slug,
            "launch": launch,
            "sidecar_id": sidecar_id,
            "detection_source": source,
            "conversation_id": conv_id,
            "root_conversation_id": root_cid or env_root_id,
            "repo_root": str(exec_root),
            "primary_repo_root": str(primary_root),
            "in_worktree": exec_root.resolve() != primary_root.resolve(),
            "policy": _build_launch_policy(launch),
        }

    if str(eff_env.get("AGY_AUTOMATION_ON_DEMAND") or "").strip() == "1":
        sid = str(eff_env.get("AGY_SIDECAR_AGENT_ID") or "").strip() or agent_id
        return _finish("run_button", sid, "env:AGY_AUTOMATION_ON_DEMAND", env_root_id)

    fetcher = metadata_fetcher
    if fetcher is None:
        resolved_bin = _resolve_agentapi_bin(agentapi_bin)
        if resolved_bin is not None:
            fetcher = lambda cid: _query_agentapi_metadata(resolved_bin, cid)

    root_id = env_root_id
    parent_id = env_parent_id
    if fetcher is not None and conv_id:
        conv_meta = fetcher(conv_id)
        sid, fetched_root, fetched_parent = _extract_sidecar_id_from_metadata(conv_meta)
        root_id = fetched_root or root_id
        parent_id = fetched_parent or parent_id
        if sid:
            return _finish("run_button", sid, "agentapi:conversation", root_id)

        for ancestor_id in (root_id, parent_id):
            if ancestor_id and ancestor_id != conv_id:
                anc_meta = fetcher(ancestor_id)
                anc_sid, _, _ = _extract_sidecar_id_from_metadata(anc_meta)
                if anc_sid:
                    return _finish("run_button", anc_sid, "agentapi:root_conversation", root_id)

    eff_app_data = Path(
        app_data_dir
        or eff_env.get("ANTIGRAVITY_APP_DATA_DIR")
        or (Path.home() / ".gemini" / "antigravity")
    )
    target_ids = {cid for cid in (conv_id, root_id, parent_id) if cid}
    ev_sid = _scan_sidecar_data_events(eff_app_data, target_ids)
    if ev_sid:
        return _finish("run_button", ev_sid, "sidecar_data_events", root_id)

    # Claude desktop "Run now": the host app (not the prompt) writes a session record keyed by
    # CLAUDE_CODE_HOST_SESSION_ID carrying `scheduledTaskId`. The task id is reported as-is even if it
    # differs from `agent_id`, mirroring the AGY_SIDECAR_AGENT_ID env path.
    claude_task_id = _resolve_claude_desktop_run_now(
        eff_env,
        sessions_root=claude_sessions_root,
        primary_root=primary_root,
    )
    if claude_task_id:
        return _finish("run_button", claude_task_id, "claude_desktop:scheduled_task_run", root_id)

    return _finish("pasted", None, "default:pasted", root_id)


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


def receipt_path_for(primary_root: Path, agent_id: str, run_id: str) -> Path:
    if not re.fullmatch(r"[A-Za-z0-9_.-]+", run_id):
        raise ValueError(f"Invalid run_id '{run_id}': expected [A-Za-z0-9_.-]+.")
    return primary_root.resolve() / ".local" / "sidecar_runs" / agent_id / run_id / "receipt.json"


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
) -> tuple[Path, dict[str, Any]]:
    """Atomically write `.local/sidecar_runs/<agent>/<run_id>/receipt.json` outside any worktree."""
    if outcome not in TERMINAL_OUTCOMES:
        raise ValueError(f"Invalid terminal receipt outcome '{outcome}' (expected one of {TERMINAL_OUTCOMES}).")
    payload: dict[str, Any] = {
        "schema_version": RECEIPT_SCHEMA_VERSION,
        "agent_id": agent_id,
        "run_id": run_id,
        "launch": launch,
        "sidecar_id": sidecar_id,
        "outcome": outcome,
        "worktree": worktree,
        "branch": branch,
        "parked": [dict(x) for x in parked],
        "skipped": [dict(x) for x in skipped],
        "checks": [dict(x) for x in checks],
        "timestamp_utc": _utc_now_iso(),
    }
    out_path = receipt_path_for(primary_root, agent_id, run_id)
    _atomic_write_json(out_path, payload)
    return out_path, payload


def _parse_trailing_json(raw: str) -> dict[str, Any] | None:
    stripped = raw.strip()
    if not stripped:
        return None
    try:
        parsed = json.loads(stripped)
        if isinstance(parsed, dict):
            return parsed
    except json.JSONDecodeError:
        pass
    idx = stripped.find("{")
    while idx != -1:
        try:
            parsed = json.loads(stripped[idx:])
            if isinstance(parsed, dict):
                return parsed
        except json.JSONDecodeError:
            pass
        idx = stripped.find("{", idx + 1)
    return None


def _execute_single_check(
    spec: CheckSpec,
    *,
    exec_root: Path,
    py_bin: str,
    env: Mapping[str, str],
) -> dict[str, Any]:
    t0 = time.monotonic()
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
        cmd = [py_bin, "-B", "-m", "pytest", *spec.args]
    else:
        script_path = exec_root / spec.target
        if not script_path.is_file():
            return {
                "name": spec.name,
                "command": [py_bin, str(script_path)],
                "exit_code": 127,
                "status": "BLOCKED",
                "duration_s": 0.0,
                "detail": f"Missing required check script: {spec.target}",
                "payload": None,
            }
        resolved_args = [a.replace("{exec_root}", str(exec_root)) for a in spec.args]
        cmd = [py_bin, "-B", str(script_path), *resolved_args]

    # R-GROUP / R-TRIAGE / R-CONTAIN: own process group, SIGUSR1 stack dump then group kill on expiry.
    res = run_bounded(
        cmd, timeout_s=spec.timeout_s, label=spec.name, cwd=exec_root, env=dict(env), tail_bytes=8 * 1024 * 1024
    )
    if res.timed_out:
        return {
            "name": spec.name,
            "command": cmd,
            "exit_code": 124,
            "status": "BLOCKED",
            "duration_s": round(time.monotonic() - t0, 3),
            "detail": f"Check timed out after {spec.timeout_s}s\n{failure_tail(res, max_chars=2000)}",
            "payload": None,
        }
    if res.rc == 127 and not res.stdout_tail and "failed to start" in res.stderr_tail:
        return {
            "name": spec.name,
            "command": cmd,
            "exit_code": 1,
            "status": "BLOCKED",
            "duration_s": round(time.monotonic() - t0, 3),
            "detail": f"Subprocess execution error: {res.stderr_tail.strip()}",
            "payload": None,
        }
    stdout_tail = (res.stdout_tail or "").strip()[-800:]
    stderr_tail = (res.stderr_tail or "").strip()[-400:]
    return {
        "name": spec.name,
        "command": cmd,
        "exit_code": res.rc,
        "status": "PASS" if res.rc == 0 else "FAIL",
        "duration_s": round(time.monotonic() - t0, 3),
        "detail": stderr_tail or stdout_tail,
        "payload": _parse_trailing_json(res.stdout_tail or ""),
    }


def _classify_preflight_result(
    spec: CheckSpec,
    raw_res: dict[str, Any],
    *,
    exec_root: Path,
) -> tuple[dict[str, Any], list[dict[str, Any]], list[dict[str, Any]]]:
    """Classify one executed check into `(check_row, parked_items, skipped_items)`."""
    parked: list[dict[str, Any]] = []
    skipped: list[dict[str, Any]] = []
    row = dict(raw_res)
    payload = row.pop("payload", None)
    rc = int(row.get("exit_code", 1))

    if row.get("status") == "BLOCKED":
        return row, parked, skipped

    if spec.classifier == "graph_hygiene_full_audit" and isinstance(payload, Mapping):
        overall = str(payload.get("overall_status") or "")
        groups = payload.get("groups") if isinstance(payload.get("groups"), Mapping) else {}
        qrels_g = groups.get("retrieval_qrels") if isinstance(groups.get("retrieval_qrels"), Mapping) else {}
        gh_g = groups.get("graph_hygiene") if isinstance(groups.get("graph_hygiene"), Mapping) else {}
        if overall == "PASS_WITH_LABEL_GAP" or (
            qrels_g.get("status") == "NEEDS_LABELS" and gh_g.get("status") == "PASS"
        ):
            row["status"] = "PARKED"
            parked.append(
                {
                    "studio": "6. Search Relevance Training Studio",
                    "queue_path": "data/qrels/resume_hitl_qrels_queue.v1.json",
                    "reason": "QRELS_NEEDS_LABELS",
                    "labels_have": qrels_g.get("labels_have", 0),
                    "labels_need": qrels_g.get("labels_need", 200),
                }
            )
            return row, parked, skipped

        if rc != 0:
            checks_list = payload.get("checks") if isinstance(payload.get("checks"), list) else []
            non_gh_failures = [
                c
                for c in checks_list
                if isinstance(c, Mapping)
                and c.get("id") != "graph_hygiene"
                and c.get("status") in ("FAIL", "TIMEOUT", "ERROR")
            ]
            gh_failed = any(
                isinstance(c, Mapping) and c.get("id") == "graph_hygiene" and c.get("status") == "FAIL"
                for c in checks_list
            )
            audit_json = exec_root / ".local" / "graph_hygiene" / "latest_agent_audit.json"
            if gh_failed and not non_gh_failures and audit_json.is_file():
                try:
                    audit_doc = json.loads(audit_json.read_text(encoding="utf-8"))
                    clusters = audit_doc.get("hitl_clusters") or []
                    if clusters:
                        row["status"] = "PARKED"
                        parked.append(
                            {
                                "studio": "2. Career & Evidence Graph Studio",
                                "queue_path": ".local/graph_hygiene/latest_agent_audit.json",
                                "reason": "GRAPH_HYGIENE_HUMAN_CLUSTER_REVIEW",
                                "cluster_count": len(clusters),
                            }
                        )
                        return row, parked, skipped
                except (OSError, json.JSONDecodeError):
                    pass

    if spec.classifier == "ide_judge_drift":
        status_tok = str(payload.get("status") or "") if isinstance(payload, Mapping) else ""
        if rc == 3 or status_tok == "AWAITING_HUMAN_ADJUDICATION":
            row["status"] = "PARKED"
            parked.append(
                {
                    "studio": "7. Judge Calibration Studio",
                    "queue_path": "data/judge_calibration/resume_human_gold.v1.jsonl",
                    "reason": "AWAITING_HUMAN_ADJUDICATION",
                    "gold_candidates_verified": (payload or {}).get("gold_candidates_verified", 0)
                    if isinstance(payload, Mapping)
                    else 0,
                }
            )
            return row, parked, skipped

    if spec.classifier == "eval_flywheel_cycle" and isinstance(payload, Mapping):
        if rc == 3:
            dispatch = payload.get("auto_apply_dispatch") if isinstance(payload.get("auto_apply_dispatch"), Mapping) else {}
            drift_alerts = payload.get("drift_alerts") or []
            auto_cnt = int(dispatch.get("auto_applied_count") or 0)
            pending_cnt = int(dispatch.get("pending_hitl_count") or 0)
            if not drift_alerts and auto_cnt == 0 and pending_cnt > 0:
                row["status"] = "PARKED"
                parked.append(
                    {
                        "studio": "8. Quality Health & Feedback Loop Hub",
                        "queue_path": "artifacts/learning/remediation_queue.sqlite",
                        "reason": "PENDING_FLYWHEEL_HITL",
                        "pending_hitl_count": pending_cnt,
                    }
                )
                return row, parked, skipped

    if spec.classifier == "live_canary_release" and isinstance(payload, Mapping) and rc != 0:
        pillars = payload.get("pillars") if isinstance(payload.get("pillars"), Mapping) else {}
        p1 = bool((pillars.get("pillar_1_vector_db_mcp_stdio") or {}).get("passed"))
        p2 = bool((pillars.get("pillar_2_graph_explorer_and_portal") or {}).get("passed"))
        p3 = pillars.get(OPENAI_CLI_CANARY_PILLAR) or {}
        p4 = bool((pillars.get("pillar_4_sequential_release_gate") or {}).get("passed"))
        if p1 and p2 and p4 and not p3.get("passed"):
            p3_gaps = " ".join(str(g) for g in (p3.get("gaps") or [])).lower()
            offline_tokens = ("not ready", "quota", "offline", "unauthenticated", "timed out", "not found")
            if p3.get("openai_cli_ready") is False or any(tok in p3_gaps for tok in offline_tokens):
                row["status"] = "PARKED"
                parked.append(
                    {
                        "studio": "Live Keyless Canary (headless OpenAI CLI on the ChatGPT sign-in)",
                        "queue_path": "infrastructure/sdks_mcps/drafting_model_ssot.py",
                        "reason": "OPENAI_CLI_OFFLINE_OR_UNAVAILABLE",
                        "detail": p3.get("openai_cli_reason") or p3_gaps[:200],
                    }
                )
                return row, parked, skipped

    return row, parked, skipped


def run_preflight(
    agent_id: str,
    *,
    exec_root: Path,
    primary_root: Path,
    launch_info: Mapping[str, Any],
    run_id: str,
    dry_run: bool = True,
    check_executor: Callable[[CheckSpec, Path, str, Mapping[str, str]], dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Execute read-only preflight checks and emit `COMPLETE`, `PARKED`, `BLOCKED`, or `NEEDS_WORKTREE`."""
    spec = AGENT_SPECS[agent_id]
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

    statuses = [c["status"] for c in checks_out]
    if any(s == "BLOCKED" for s in statuses):
        outcome = "BLOCKED"
    elif any(s == "FAIL" for s in statuses):
        outcome = "NEEDS_WORKTREE"
    elif parked_out:
        outcome = "PARKED"
    else:
        outcome = "COMPLETE"

    launch_mode = str(launch_info.get("launch") or "pasted")
    sidecar_id = launch_info.get("sidecar_id")
    worktree_val = str(exec_root) if exec_root.resolve() != primary_root.resolve() else None
    branch_val: str | None = None
    if worktree_val:
        br = _git_query(exec_root, ["rev-parse", "--abbrev-ref", "HEAD"])
        branch_val = br.stdout.strip() if br.returncode == 0 and br.stdout.strip() else None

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
        )
    else:
        preflight_file = receipt_path_for(primary_root, agent_id, run_id).with_name("preflight.json")
        _atomic_write_json(
            preflight_file,
            {
                "agent_id": agent_id,
                "run_id": run_id,
                "launch": launch_mode,
                "outcome": outcome,
                "dry_run": bool(dry_run),
                "parked": parked_out,
                "skipped": skipped_out,
                "checks": checks_out,
                "timestamp_utc": _utc_now_iso(),
            },
        )

    return {
        "agent_id": agent_id,
        "run_id": run_id,
        "launch": launch_mode,
        "sidecar_id": sidecar_id,
        "outcome": outcome,
        "needs_worktree": outcome == "NEEDS_WORKTREE",
        "worktree": worktree_val,
        "branch": branch_val,
        "parked": parked_out,
        "skipped": skipped_out,
        "checks": checks_out,
        "receipt_path": str(receipt_file) if receipt_file else None,
    }


def run_provision(
    agent_id: str,
    *,
    primary_root: Path,
    run_id: str,
    branch: str | None = None,
    dry_run: bool = False,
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

    manifest_path = receipt_path_for(primary_root, agent_id, run_id).with_name("manifest.json")
    _atomic_write_json(
        manifest_path,
        {
            "agent_id": agent_id,
            "run_id": run_id,
            "branch": branch_name,
            "worktree": str(worktree_dir),
            "plan_relpath": plan_rel,
            "provisioned_at_utc": _utc_now_iso(),
        },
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
) -> dict[str, Any]:
    """Validate and stage branch via `pr_governance.py submit <branch> --stage-only` (never merges to main)."""
    spec = AGENT_SPECS[agent_id]
    wt_dir = (worktree or exec_root).resolve()
    if wt_dir == primary_root.resolve():
        raise RepoContainmentError("STAGE_ERROR: --phase stage cannot operate directly on primary checkout.")

    target_branch = branch
    if not target_branch:
        br_proc = _git_query(wt_dir, ["rev-parse", "--abbrev-ref", "HEAD"])
        target_branch = br_proc.stdout.strip() if br_proc.returncode == 0 else ""
    if not target_branch or target_branch in ("main", "master", "HEAD"):
        raise ValueError(f"STAGE_ERROR: invalid target branch '{target_branch}' for --stage-only submission.")

    resolved_title = (title or spec.default_title).strip()
    py_bin = resolve_python_bin(wt_dir, primary_root)
    env = build_subprocess_env(wt_dir, agent_id)
    launch_mode = str(launch_info.get("launch") or "pasted")
    sidecar_id = launch_info.get("sidecar_id")
    checks_log: list[dict[str, Any]] = []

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
        }

    if auto_commit:
        st_proc = _git_query(wt_dir, ["status", "--porcelain"])
        if st_proc.stdout.strip():
            subprocess.run(
                ["git", "add", "-A"],
                cwd=str(wt_dir),
                env=sanitized_git_env(),
                capture_output=True,
                text=True,
                shell=False,
                timeout=30,
                check=True,
            )
            cm_proc = subprocess.run(
                ["git", "commit", "-m", resolved_title],
                cwd=str(wt_dir),
                env=sanitized_git_env(),
                capture_output=True,
                text=True,
                shell=False,
                timeout=120,
                check=False,
            )
            if cm_proc.returncode != 0:
                checks_log.append(
                    {
                        "name": "git_commit",
                        "exit_code": cm_proc.returncode,
                        "status": "FAIL",
                        "detail": (cm_proc.stderr or cm_proc.stdout).strip()[-400:],
                    }
                )
                rec_p, _ = write_run_receipt(
                    primary_root=primary_root,
                    agent_id=agent_id,
                    run_id=run_id,
                    launch=launch_mode,
                    outcome="BLOCKED",
                    worktree=str(wt_dir),
                    branch=target_branch,
                    checks=checks_log,
                    sidecar_id=sidecar_id,
                )
                return {
                    "agent_id": agent_id,
                    "run_id": run_id,
                    "outcome": "BLOCKED",
                    "branch": target_branch,
                    "worktree": str(wt_dir),
                    "receipt_path": str(rec_p),
                    "checks": checks_log,
                }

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
        g_proc = subprocess.run(
            g_cmd,
            cwd=str(wt_dir),
            env=env,
            capture_output=True,
            text=True,
            shell=False,
            timeout=240,
            check=False,
        )
        checks_log.append(
            {
                "name": g_name,
                "exit_code": g_proc.returncode,
                "status": "PASS" if g_proc.returncode == 0 else "FAIL",
                "detail": (g_proc.stderr or g_proc.stdout).strip()[-400:],
            }
        )
        if g_proc.returncode != 0:
            rec_p, _ = write_run_receipt(
                primary_root=primary_root,
                agent_id=agent_id,
                run_id=run_id,
                launch=launch_mode,
                outcome="BLOCKED",
                worktree=str(wt_dir),
                branch=target_branch,
                checks=checks_log,
                sidecar_id=sidecar_id,
            )
            return {
                "agent_id": agent_id,
                "run_id": run_id,
                "outcome": "BLOCKED",
                "branch": target_branch,
                "worktree": str(wt_dir),
                "receipt_path": str(rec_p),
                "checks": checks_log,
            }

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

    sub_proc = subprocess.run(
        submit_cmd,
        cwd=str(wt_dir),
        env=env,
        capture_output=True,
        text=True,
        shell=False,
        timeout=2700,
        check=False,
    )
    checks_log.append(
        {
            "name": "pr_governance_submit_stage_only",
            "exit_code": sub_proc.returncode,
            "status": "PASS" if sub_proc.returncode == 0 else "FAIL",
            "detail": (sub_proc.stderr or sub_proc.stdout).strip()[-500:],
        }
    )

    stage_manifest = (
        primary_root / ".local" / "merge_queue" / "staged_morning_approvals" / f"{slugify_branch(target_branch)}.json"
    )
    if sub_proc.returncode != 0:
        outcome = "BLOCKED"
    elif stage_manifest.is_file():
        outcome = "STAGED"
    else:
        outcome = "COMPLETE"

    rec_p, rec_payload = write_run_receipt(
        primary_root=primary_root,
        agent_id=agent_id,
        run_id=run_id,
        launch=launch_mode,
        outcome=outcome,
        worktree=str(wt_dir) if wt_dir.is_dir() else None,
        branch=target_branch if outcome == "STAGED" else None,
        checks=checks_log,
        sidecar_id=sidecar_id,
    )
    return {
        **rec_payload,
        "staged_manifest": str(stage_manifest) if stage_manifest.is_file() else None,
        "receipt_path": str(rec_p),
    }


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
    parser.add_argument("--run-id", default=None, help="Stable run identifier (auto-generated if omitted).")
    parser.add_argument("--branch", default=None, help="Target feature branch for provision/stage/receipt.")
    parser.add_argument("--worktree", type=Path, default=None, help="Target worktree path for stage/receipt.")
    parser.add_argument("--title", default=None, help="Conventional merge/commit title for --phase stage.")
    parser.add_argument("--auto-commit", action="store_true", help="Commit dirty worktree edits before staging.")
    parser.add_argument("--skip-readiness-run", action="store_true", help="Pass --skip-readiness-run to pr_governance submit.")
    parser.add_argument("--dry-run", action="store_true", help="Run non-mutating dry-run mode.")
    parser.add_argument("--json", action="store_true", help="Emit structured JSON output.")
    parser.add_argument("--launch", choices=("run_button", "pasted"), default=None, help="Explicit launch mode for --phase receipt.")
    parser.add_argument("--outcome", choices=TERMINAL_OUTCOMES, default=None, help="Terminal outcome for --phase receipt.")
    parser.add_argument("--parked-json", default=None, help="JSON array of parked items for --phase receipt.")
    parser.add_argument("--skipped-json", default=None, help="JSON array of skipped items for --phase receipt.")
    parser.add_argument("--checks-json", default=None, help="JSON array of check results for --phase receipt.")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    run_id = args.run_id or _generate_run_id()

    try:
        exec_root, primary_root = resolve_repo_roots()
    except RepoContainmentError as exc:
        err_payload = {"status": "ERROR", "outcome": "BLOCKED", "error": str(exc)}
        if args.json:
            print(json.dumps(err_payload, indent=2))
        else:
            print(str(exc), file=sys.stderr)
        return 2

    launch_info = detect_launch_mode(
        args.agent,
        exec_root=exec_root,
        primary_root=primary_root,
    )

    if args.phase == "detect":
        if args.json:
            print(json.dumps(launch_info, indent=2))
        else:
            print(f"[{launch_info['launch']}] agent={args.agent} sidecar_id={launch_info['sidecar_id']} ({launch_info['detection_source']})")
        return 0

    if args.phase == "preflight":
        res = run_preflight(
            args.agent,
            exec_root=exec_root,
            primary_root=primary_root,
            launch_info=launch_info,
            run_id=run_id,
            dry_run=bool(args.dry_run),
        )
        if args.json:
            print(json.dumps(res, indent=2))
        else:
            print(f"[{res['outcome']}] agent={args.agent} run_id={run_id} launch={res['launch']} receipt={res['receipt_path']}")
        return 1 if res["outcome"] == "BLOCKED" else 0

    if args.phase == "provision":
        try:
            res = run_provision(
                args.agent,
                primary_root=primary_root,
                run_id=run_id,
                branch=args.branch,
                dry_run=bool(args.dry_run),
            )
        except RuntimeError as exc:
            err = {"status": "ERROR", "outcome": "BLOCKED", "error": str(exc)}
            if args.json:
                print(json.dumps(err, indent=2))
            else:
                print(str(exc), file=sys.stderr)
            return 1
        if args.json:
            print(json.dumps(res, indent=2))
        else:
            print(f"[{res['status']}] worktree={res['worktree']} branch={res['branch']}")
        return 0

    if args.phase == "stage":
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
            )
        except (RepoContainmentError, ValueError, subprocess.SubprocessError) as exc:
            err = {"status": "ERROR", "outcome": "BLOCKED", "error": str(exc)}
            if args.json:
                print(json.dumps(err, indent=2))
            else:
                print(str(exc), file=sys.stderr)
            return 1
        if args.json:
            print(json.dumps(res, indent=2))
        else:
            print(f"[{res.get('outcome', res.get('status'))}] branch={res.get('branch')} receipt={res.get('receipt_path')}")
        return 1 if res.get("outcome") == "BLOCKED" else 0

    # --phase receipt
    if not args.outcome:
        parser.error("--phase receipt requires --outcome COMPLETE|STAGED|PARKED|BLOCKED")
    eff_launch = args.launch or str(launch_info["launch"])
    rec_path, rec_payload = write_run_receipt(
        primary_root=primary_root,
        agent_id=args.agent,
        run_id=run_id,
        launch=eff_launch,
        outcome=args.outcome,
        worktree=str(args.worktree.resolve()) if args.worktree else None,
        branch=args.branch,
        parked=_parse_json_list_arg(args.parked_json, "--parked-json"),
        skipped=_parse_json_list_arg(args.skipped_json, "--skipped-json"),
        checks=_parse_json_list_arg(args.checks_json, "--checks-json"),
        sidecar_id=launch_info.get("sidecar_id"),
    )
    out = {**rec_payload, "receipt_path": str(rec_path)}
    if args.json:
        print(json.dumps(out, indent=2))
    else:
        print(f"[{rec_payload['outcome']}] receipt written: {rec_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
