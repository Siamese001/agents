#!/usr/bin/env python3
"""Mechanical validator for the Agents repo on-demand assurance agents and cross-repo isolation.

Launch chain that is checked (the live surface): a Claude desktop scheduled task at
``~/.claude/scheduled-tasks/<taskId>/SKILL.md`` whose body is the single line ``/<taskId>`` -> the repo slash skill
``.claude/skills/<taskId>/SKILL.md`` -> the spec ``automations/prompts/agents_*_agent.md`` -> ``tools/run_sidecar.py``.

Verifies (read-only):
1. Live launchers: every id in ``EXPECTED_AGENTS_SIDECARS`` has a task file that calls its slash skill, the repo skill
   exists and points at the matching spec, and any other ``agents-*`` task folder is reported as stale (a warning).
   When the scheduled-tasks folder does not exist (CI) the result says ``NOT_CHECKED``; it is never reported as verified.
2. Spec integrity: each spec carries the shared-contract markers, and its generated blocks (launch, preflight
   commands and verdict rule, provisioning step, write scope from ``PROMPT_STAGE_ALLOWED_WRITE_PATHS``, preflight
   checks from ``AGENT_SPECS`` in ``tools/run_sidecar.py``) are fresh, so a spec cannot drop or rename a check and
   still pass. Everything outside the generated blocks is hand-written and pinned by digest in
   ``SPEC_HANDWRITTEN_SHA256``: a deleted, added or reworded sentence fails until a reviewer re-pins it, and a
   sentence that tells the agent not to run its checks fails even when re-pinned. The catalog below must name exactly
   the checks ``AGENT_SPECS`` runs, and every file a spec names must exist.
3. Ownership: stage write scopes are pairwise disjoint, and tracked production code (``.py``/``.sh`` under the package
   roots, ``.githooks/``, ``.github/workflows/``) has an owning stage. This is not full tracked-file coverage.
4. Cross-repo firewall (``INV-REPO-SEPARATION-AGENTS-ONLY``): no spec names the Decision Intelligence Engine checkout.
5. Retired surface: Antigravity launchers under ``~/.gemini/config/sidecars`` and ``config.json`` (retired 12/20/2026).
   Leftovers are still screened for an enabled schedule or a cross-repo grant and reported under ``retired_surface``;
   their counts describe leftovers on disk, never the live roster.
"""

from __future__ import annotations

import argparse
import ast
import hashlib
import json
import re
import sys
from pathlib import Path
from typing import Any, Sequence

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))
# Retired Antigravity launcher surface (kept only to screen leftovers); the live one is DEFAULT_SCHEDULED_TASKS_ROOT.
DEFAULT_SIDECARS_ROOT = Path.home() / ".gemini" / "config" / "sidecars"
DEFAULT_SCHEDULED_TASKS_ROOT = Path.home() / ".claude" / "scheduled-tasks"
REPO_SKILLS_DIR = ".claude/skills"
RETIRED_SURFACE_NOTE = (
    "Retired Antigravity launcher surface (~/.gemini/config/sidecars + config.json, retired 12/20/2026): "
    "counts describe leftovers on disk, not the live launcher roster."
)
AGENTS_CANONICAL_ROOT = str(Path.home() / "Git" / "agents")
NEE_CANONICAL_ROOT = str(Path.home() / "Git" / "decision-intelligence-engine")
FALLBACK_AGENTS_PROJECT_ID = "00ceb967-07c7-4f88-bff1-8a348c7875a4"
REQUIRED_SIDECAR_ACCESS_GRANTS: tuple[str, ...] = (
    "command(.venv/bin/python)",
    "command(git)",
)


def resolve_agents_project_id(config_root: Path | None = None) -> str:
    """Resolve active Antigravity project UUID for `/Users/<user>/Git/agents` from `projects/*.json`."""
    cfg_root = (config_root or DEFAULT_SIDECARS_ROOT.parent).resolve()
    projects_dir = cfg_root / "projects"
    target_uri = f"file://{AGENTS_CANONICAL_ROOT}"
    if projects_dir.is_dir():
        for pfile in sorted(projects_dir.glob("*.json")):
            try:
                doc = json.loads(pfile.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                continue
            if not isinstance(doc, dict):
                continue
            uris: list[str] = list(doc.get("workspacePaths") or doc.get("workspace_uris") or doc.get("workspaces") or [])
            proj_res = doc.get("projectResources")
            if isinstance(proj_res, dict):
                for res in proj_res.get("resources") or []:
                    if isinstance(res, dict):
                        gf = res.get("gitFolder")
                        if isinstance(gf, dict) and gf.get("folderUri"):
                            uris.append(str(gf["folderUri"]))
                        elif res.get("folderUri"):
                            uris.append(str(res["folderUri"]))
            if any(target_uri == str(u).rstrip("/") or AGENTS_CANONICAL_ROOT == str(u).rstrip("/") for u in uris):
                pid = str(doc.get("id") or pfile.stem).strip()
                if pid:
                    return pid
    return FALLBACK_AGENTS_PROJECT_ID


AGENTS_PROJECT_ID = resolve_agents_project_id()

EXPECTED_AGENTS_SIDECARS: dict[str, dict[str, Any]] = {
    "agents-architecture-cost-governance": {
        "display_name": "Agents Repo: Architecture, Storage, SSOT & Tokenomics",
        "prompt_file": "agents_architecture_cost_agent.md",
        "stage_label": "Stage I (Architecture, Storage & Cost)",
        "skill_label": "agents-governance-hygiene` / `scope-containment",
        "on_demand_triggers": ('run agents architecture audit', 'run ssot remediation', 'run tokenomics'),
        "cron": "CRON_TZ=America/New_York 0 5 * * *",
        "disposition": "CONSOLIDATED_ARCHITECTURE_COST_AGENT",
        "target_skill": "agents-governance-hygiene",
        "deterministic_entrypoint": "tools/ssot_boundary_auditor.py",
        "secondary_entrypoints": (
            "tools/cost_token_budget_auditor.py",
            "tools/storage_worktree_hygiene.py",
            "tools/audit_governance_harmonization.py",
            "tools/zero_bugfix_constraint_gate.py",
            "tools/validate_sidecar_separation.py",
            "tools/lint_contract_schemas.py",
            "tools/lint_secrets.py",
            "tools/benchmark_macbook_runtime.py",
        ),
        "delegated_entrypoints": (
            (
                "tools/ssot_boundary_auditor.py",
                "tools/ssot_boundary_auditor.py",
                ("tools/ssot_hardcoding_scanner.py", "tools/ssot_sprawl_scanner.py"),
            ),
        ),
        "requires_remediation_quota": True,
    },
    "agents-core-runtime-orchestration": {
        "display_name": "Agents Repo: Core Runtime & Orchestration",
        "prompt_file": "agents_core_runtime_orchestration_agent.md",
        "stage_label": "Stage II (Core Runtime & Transport)",
        "skill_label": "agent-runtime-engineering` / `agent-subagent-orchestration",
        "on_demand_triggers": ('run agents core runtime', 'run runtime orchestration'),
        "cron": "CRON_TZ=America/New_York 15 5 * * *",
        "disposition": "CONSOLIDATE_WITH_RUNTIME_SKILL",
        "target_skill": "agent-runtime-engineering",
        "deterministic_entrypoint": "tools/agent_runtime_auditor.py",
        "secondary_entrypoints": (),
        "requires_remediation_quota": True,
    },
    "agents-graph-retrieval-qrels-assurance": {
        "display_name": "Agents Repo: Candidate Graph Retrieval, Provenance & QRELS",
        "prompt_file": "agents_graph_retrieval_qrels_agent.md",
        "stage_label": "Stage III (Candidate Graph & QRELS)",
        "skill_label": "agents-domain-assurance",
        "on_demand_triggers": ('run retrieval surface', 'run graph hygiene', 'run qrels calibration', 'run fact provenance'),
        "cron": "CRON_TZ=America/New_York 30 5 * * *",
        "disposition": "CONSOLIDATED_GRAPH_RETRIEVAL_QRELS_AGENT",
        "target_skill": "agents-domain-assurance",
        "deterministic_entrypoint": "tools/run_graph_hygiene_full_audit.py",
        "secondary_entrypoints": (),
        "delegated_entrypoints": (
            (
                "tools/run_graph_hygiene_full_audit.py",
                "config/governance/graph_hygiene_action_contract.json",
                (
                    "tools/audit_graph_hygiene_and_consolidation.py",
                    "tools/retrieval_surface_auditor.py",
                    "tools/audit_qrels_coverage.py",
                    "tools/audit_resume_fact_provenance.py",
                    "tools/verify_graph_integrity_and_embeddings.py",
                    "tools/run_resume_graph_traversal_probe.py",
                    "tools/verify_pipeline_latency_caching.py",
                ),
            ),
        ),
        "requires_remediation_quota": True,
    },
    "agents-domain-synthesis-pipelines": {
        "display_name": "Agents Repo: Domain Synthesis Pipelines (Resume V2 & Outreach)",
        "prompt_file": "agents_domain_synthesis_pipelines_agent.md",
        "stage_label": "Stage IV (Domain Synthesis Pipelines)",
        "skill_label": "agents-domain-assurance",
        "on_demand_triggers": ('run agents domain pipeline', 'run resume v2 synthesis', 'run vocab symmetry'),
        "cron": "CRON_TZ=America/New_York 45 5 * * *",
        "disposition": "CONSOLIDATED_DOMAIN_SYNTHESIS_AGENT",
        "target_skill": "agents-domain-assurance",
        "deterministic_entrypoint": "tools/e2e_functionality_auditor.py",
        "secondary_entrypoints": (
            "tools/lint_prompt_validator_vocab_symmetry.py",
            "tools/lint_apps_rg_domain_literals.py",
            "tools/lint_no_jd_overfitting.py",
            "ops_scripts/run_e2e_authoritative_smoke.py",
        ),
        "requires_remediation_quota": True,
    },
    "agents-evals-flywheel-assurance": {
        "display_name": "Agents Repo: Evals, Judges & Learning Flywheel",
        "prompt_file": "agents_evals_flywheel_assurance_agent.md",
        "stage_label": "Stage V (Evals, Judges & Flywheel)",
        "skill_label": "receipt-auditor` / `agents-domain-assurance",
        "on_demand_triggers": ('run agents evals flywheel', 'run evals judge assurance'),
        "cron": "CRON_TZ=America/New_York 0 6 * * *",
        "disposition": "CONSOLIDATED_EVALS_FLYWHEEL_AGENT",
        "target_skill": "receipt-auditor",
        "deterministic_entrypoint": "tools/validate_eval_rubrics.py",
        "secondary_entrypoints": (
            "tools/lint_production_purity.py",
            "tools/audit_eval_construct_validity.py",
            "tools/loophole_redteam_auditor.py",
            "tools/verify_fix_eval_pinning.py",
            "tools/run_diff_scoped_eval_shield.py",
            "tools/testing_gaps_auditor.py",
            "tools/audit_multi_ssot_judge_gate_drift.py",
            "ops_scripts/run_ide_judge_drift.py",
            "tools/run_eval_flywheel_cycle.py",
        ),
        "requires_remediation_quota": True,
    },
    "agents-research-intelligence-handoff": {
        "display_name": "Agents Repo: Enterprise Research Intelligence & Airlocks",
        "prompt_file": "agents_research_intelligence_handoff_agent.md",
        "stage_label": "Stage VI (Research Intelligence & Airlocks)",
        "skill_label": "agents-domain-assurance",
        "on_demand_triggers": ('run research intelligence audit', 'run research airlock'),
        "cron": "CRON_TZ=America/New_York 15 6 * * *",
        "disposition": "DEDICATED_RESEARCH_INTELLIGENCE_AGENT",
        "target_skill": "agents-domain-assurance",
        "deterministic_entrypoint": "tools/apps_research_auditor.py",
        "secondary_entrypoints": (),
        "requires_remediation_quota": True,
    },
    "agents-live-canary-release-certification": {
        "display_name": "Agents Repo: Live Keyless Canary, MCP Portal & Release Gate",
        "prompt_file": "agents_live_canary_release_certification_agent.md",
        "stage_label": "Stage VII (Live Canary, MCP & Release Gate)",
        "skill_label": "receipt-auditor` / `agents-domain-assurance",
        "on_demand_triggers": ('run live canary certification', 'run release gate audit'),
        "cron": "CRON_TZ=America/New_York 30 6 * * *",
        "disposition": "DEDICATED_LIVE_CANARY_RELEASE_AGENT",
        "target_skill": "receipt-auditor",
        "deterministic_entrypoint": "tools/live_canary_release_auditor.py",
        "secondary_entrypoints": ("tools/verify_graph_explorer_gate.py",),
        "delegated_entrypoints": (
            (
                "tools/live_canary_release_auditor.py",
                "tools/live_canary_release_auditor.py",
                ("tools/verify_release_gate.py",),
            ),
        ),
        "requires_remediation_quota": True,
    },
}

RETIRED_AGENTS_SIDECARS: frozenset[str] = frozenset(
    {
        "agents-storage-worktree-hygiene",
        "agents-ssot-boundary-governance",
        "agents-domain-applications-pipeline",
        "agents-domain-pipelines-retrieval",
        "agents-research-retrieval-surface",
        "agents-evals-judge-assurance",
        "agents-cost-token-budget",
        "agents-testing-gaps-assurance",
        "agents-outreach-resume-functionality",
    }
)

EXPECTED_NEE_SIDECARS: tuple[str, ...] = (
    "agentic-repo-best-practices-scout",
    "corner-foresight-blindspot-scout",
    "energy-utilities-best-practices",
)

PROMPT_URI_RE = re.compile(r"file://(/[^\s\"']+?\.md)")

RETIRED_SCHEDULE_TIME_RE = re.compile(r"\b0[567]:[0-5][0-9]\s+ET\b")
SHELL_CD_CHAIN_RE = re.compile(r"\bcd\s+[^\n]*&&")
SHELL_EXPORT_RE = re.compile(r"(?<![A-Za-z0-9_])export\s+")

REQUIRED_SHARED_CONTRACT_MARKERS: tuple[str, ...] = (
    "INV-REPO-SEPARATION-AGENTS-ONLY",
    "urn:agents:on-demand-assurance-control-matrix:3.0.0",
    "## 0. Launch Contract",
    "PREFLIGHT_ZERO_DEFECT_FAST_EXIT",
    "UNCONDITIONAL_WAVE_PLAN_MANDATE",
    "INV-REMEDIATION-QUOTA-FLOOR",
    "INV-DEFECT-ACCOUNTING-TABLE-GATE",
    "INV-RUNTIME-PROOF-5POINT",
    "INV-AUTOMATION-PERSISTENT-LEARNING-LOOP",
    "INV-PARALLEL-AGENT-MECE-ISOLATION",
    "tools/run_sidecar.py",
    "--phase detect",
    "--stage-only",
    "validate_implementation_plan.py",
    "Dimension Findings Table",
    "pr_governance.py",
    "Staged, awaiting approval",
)

REQUIRED_PROMPT_PARITY_MARKERS: tuple[str, ...] = (
    "INV-REPO-SEPARATION-AGENTS-ONLY",
    "urn:agents:on-demand-assurance-control-matrix:3.0.0",
    "## 0. Launch Contract",
    "PREFLIGHT_ZERO_DEFECT_FAST_EXIT",
    "UNCONDITIONAL_WAVE_PLAN_MANDATE",
    "INV-RUNTIME-PROOF-5POINT",
    "INV-AUTOMATION-PERSISTENT-LEARNING-LOOP",
    "tools/run_sidecar.py",
    "--phase detect",
    "--phase preflight",
    "--phase provision",
    "--phase stage",
    "--stage-only",
    "Phase 0",
    "Step 0.1",
    "Phase 1",
    "Phase 1.5",
    "Phase 2",
    "Phase 3",
    "validate_implementation_plan.py",
    "Dimension Findings Table",
    "HITLDecisionStore",
    "pr_governance.py",
    "Staged, awaiting approval",
)


def _validate_prompt_shell_isolation(label: str, text: str) -> list[str]:
    """Enforce zero shell-boilerplate placeholders, zero auto-merge markers, and run_sidecar isolation."""
    errs: list[str] = []
    if SHELL_EXPORT_RE.search(text):
        errs.append(f"{label}: contains forbidden shell 'export ' boilerplate instead of tools/run_sidecar.py")
    if "<REPO_ROOT>" in text:
        errs.append(f"{label}: contains raw '<REPO_ROOT>' placeholder instead of tools/run_sidecar.py resolution")
    if "PYTHONPATH=" in text:
        errs.append(f"{label}: contains inline 'PYTHONPATH=' prefix instead of tools/run_sidecar.py internal setup")
    if SHELL_CD_CHAIN_RE.search(text):
        errs.append(f"{label}: contains chained shell 'cd ... &&' command")
    if "/.venv/bin/pytest\"" in text:
        errs.append(f"{label}: invokes ungranted '.venv/bin/pytest' binary instead of '.venv/bin/python -m pytest'")
    if "python3 -c" in text:
        errs.append(f"{label}: invokes bare system 'python3 -c' instead of '.venv/bin/python'")
    if "PR_MERGE_AUTHORIZATION" in text or "| **Merge to Main** | ✅ Complete" in text:
        errs.append(f"{label}: retains retired auto-merge contract ('PR_MERGE_AUTHORIZATION' / 'Merge to Main ✅ Complete')")
    return errs


def antigravity_launcher_model(payload: dict[str, Any]) -> str | None:
    """The model an Antigravity ``agentapi`` launcher would start, or None when the payload is not one.

    The repo no longer writes these launchers (operator ruling 12/20/2026: every Antigravity model is retired);
    a launcher still materialized under the sidecars root is reported as retired, never counted as approved.
    """
    args = payload.get("args")
    if not isinstance(args, list) or "agentapi" not in [str(a) for a in args]:
        return None
    for arg in args:
        text = str(arg)
        if text.startswith("--model="):
            return text.split("=", 1)[1] or "unspecified"
    return "unspecified"


def direct_entrypoints(spec: dict[str, Any]) -> list[str]:
    """Checks `tools/run_sidecar.py` starts itself for this agent (pytest runs excluded)."""
    return [str(spec.get("deterministic_entrypoint") or ""), *[str(e) for e in spec.get("secondary_entrypoints") or ()]]


def delegated_entrypoints(spec: dict[str, Any]) -> list[tuple[str, str, tuple[str, ...]]]:
    """(parent check, file that proves the delegation, tools the parent runs) triples for this agent."""
    return [(str(p), str(ev), tuple(str(c) for c in kids)) for p, ev, kids in spec.get("delegated_entrypoints") or ()]


def _checks_from_call(call: ast.Call) -> list[dict[str, Any]]:
    checks_node = next((kw.value for kw in call.keywords if kw.arg == "checks"), None)
    if not isinstance(checks_node, (ast.Tuple, ast.List)):
        raise ValueError("AgentSpec has no literal 'checks' tuple")
    checks: list[dict[str, Any]] = []
    for item in checks_node.elts:
        if not isinstance(item, ast.Call):
            raise ValueError("AGENT_SPECS check is not a CheckSpec(...) call")
        fields: dict[str, Any] = {"args": ()}
        for kw in item.keywords:
            if kw.arg in ("name", "kind", "target", "args"):
                fields[kw.arg] = ast.literal_eval(kw.value)
        if not all(isinstance(fields.get(k), str) and fields[k] for k in ("name", "kind", "target")):
            raise ValueError("AGENT_SPECS check lacks a literal name, kind or target")
        fields["args"] = tuple(str(a) for a in fields["args"])
        checks.append(fields)
    return checks


def load_executed_checks(repo_root: Path) -> dict[str, list[dict[str, Any]]]:
    """Read `AGENT_SPECS` from `tools/run_sidecar.py` without importing it: agent id -> its checks, in run order.

    Uses the checkout at `repo_root` when it carries the entrypoint, otherwise this validator's own checkout (a partial
    sandbox). Raises `ValueError` when the table cannot be read, so an unreadable table is a finding, never a pass.
    """
    source = repo_root / "tools" / "run_sidecar.py"
    if not source.is_file():
        source = REPO_ROOT / "tools" / "run_sidecar.py"
    try:
        tree = ast.parse(source.read_text(encoding="utf-8"))
    except (OSError, SyntaxError) as exc:
        raise ValueError(f"cannot read AGENT_SPECS from {source}: {exc}") from exc
    for node in tree.body:
        target = node.target if isinstance(node, ast.AnnAssign) else (node.targets[0] if isinstance(node, ast.Assign) else None)
        if not isinstance(target, ast.Name) or target.id != "AGENT_SPECS" or not isinstance(node.value, ast.Dict):
            continue
        table: dict[str, list[dict[str, Any]]] = {}
        for key, value in zip(node.value.keys, node.value.values):
            if not isinstance(key, ast.Constant) or not isinstance(key.value, str) or not isinstance(value, ast.Call):
                raise ValueError(f"AGENT_SPECS in {source} is not a literal id -> AgentSpec(...) table")
            table[key.value] = _checks_from_call(value)
        return table
    raise ValueError(f"AGENT_SPECS not found in {source}")


def executed_script_targets(checks: Sequence[dict[str, Any]]) -> list[str]:
    """Script targets the entrypoint starts for one agent, first occurrence order, pytest runs excluded."""
    seen: list[str] = []
    for check in checks:
        if check["kind"] != "pytest" and check["target"] not in seen:
            seen.append(check["target"])
    return seen


def executed_pytest_targets(checks: Sequence[dict[str, Any]]) -> list[str]:
    """Test paths the entrypoint hands to pytest for one agent."""
    seen: list[str] = []
    for check in checks:
        if check["kind"] != "pytest":
            continue
        args = list(check["args"])
        for idx, arg in enumerate(args):
            if arg.startswith("-") or (idx > 0 and args[idx - 1] == "-p") or arg in seen:
                continue
            seen.append(arg)
    return seen


def validate_executed_check_parity(
    catalog: dict[str, dict[str, Any]],
    executed: dict[str, list[dict[str, Any]]],
) -> list[str]:
    """Findings when the catalog and `AGENT_SPECS` disagree, in either direction, on which checks an agent runs."""
    findings: list[str] = []
    for agent_id in sorted(set(catalog) - set(executed)):
        findings.append(f"{agent_id}: listed in EXPECTED_AGENTS_SIDECARS but absent from AGENT_SPECS in tools/run_sidecar.py")
    for agent_id in sorted(set(executed) - set(catalog)):
        findings.append(f"{agent_id}: runs from AGENT_SPECS in tools/run_sidecar.py but is absent from EXPECTED_AGENTS_SIDECARS")
    for agent_id, spec in catalog.items():
        if agent_id not in executed:
            continue
        named = [e for e in direct_entrypoints(spec) if e]
        ran = executed_script_targets(executed[agent_id])
        for target in named:
            if target not in ran:
                findings.append(
                    f"{agent_id}: catalog names auditor '{target}' but AGENT_SPECS in tools/run_sidecar.py never runs it"
                )
        for target in ran:
            if target not in named:
                findings.append(
                    f"{agent_id}: AGENT_SPECS in tools/run_sidecar.py runs '{target}' but the catalog does not name it"
                )
        for parent, _evidence, children in delegated_entrypoints(spec):
            if parent not in ran:
                findings.append(f"{agent_id}: delegating check '{parent}' is not run by AGENT_SPECS in tools/run_sidecar.py")
            for child in children:
                if child in ran:
                    findings.append(f"{agent_id}: '{child}' is listed as delegated but AGENT_SPECS runs it directly")
    return findings


# ---------------------------------------------------------------------------------------------------------------
# Second anchor for what `AGENT_SPECS` in tools/run_sidecar.py runs. The generated spec blocks are rendered FROM
# `AGENT_SPECS`, so a table that was gutted and re-rendered agrees with itself. These two tables are written by
# hand here, outside it: a test path that is no longer handed to pytest, a check that is gone, or a time limit
# below its floor is a finding until the owner changes this table in the same reviewed change.
#
# EXPECTED_PYTEST_SLICES: per agent, every test path its pytest checks must be handed (more is allowed).
# CHECK_TIMEOUT_FLOORS_S: per agent, every check by name and the lowest time limit it may carry, in seconds.
EXPECTED_PYTEST_SLICES: dict[str, tuple[str, ...]] = {'agents-architecture-cost-governance': ('tests/unit/test_ssot_centralization_auditor.py',
                                         'tests/unit/test_evals_and_budget_full_parity.py',
                                         'tests/macbook_runtime'),
 'agents-core-runtime-orchestration': ('tests/test_unified_agent_architecture.py',
                                       'tests/test_hook_dispatch.py',
                                       'tests/test_hitl_governance_enforcement.py',
                                       'tests/test_hitl_confidence_bayesian_scoring.py',
                                       'tests/integration'),
 'agents-graph-retrieval-qrels-assurance': (),
 'agents-domain-synthesis-pipelines': ('tests/unit/test_e2e_and_retrieval_full_parity.py',
                                       'tests/unit/test_domain_synthesis_auditor_v2_spine_rigor.py',
                                       'tests/unit/test_lint_prompt_validator_vocab_symmetry.py',
                                       'outreach_engine/tests',
                                       'tests/unit/infrastructure/test_career_record_reader.py',
                                       'tests/unit/infrastructure/test_base_resume_reader.py',
                                       'resume_graph_engine/tests/unit/apps_rg/runtime/contracts',
                                       'resume_graph_engine/tests/unit/apps_rg/runtime/spine',
                                       'resume_graph_engine/tests/unit/apps_rg/runtime/test_spine_contracts.py',
                                       'resume_graph_engine/tests/unit/apps_rg/test_spine_contracts_facade.py',
                                       'resume_graph_engine/tests/unit/apps_rg/runtime/test_graph_evidence_contract.py',
                                       'resume_graph_engine/tests/unit/apps_rg/runtime/test_offline_contract_status.py',
                                       'resume_graph_engine/tests/unit/apps_rg/test_run_output_contract.py',
                                       'resume_graph_engine/tests/unit/apps_rg/test_bare_pipeline_contract.py',
                                       'resume_graph_engine/tests/unit/apps_rg/test_app_agent_contract.py',
                                       'resume_graph_engine/tests/unit/apps_rg/test_section_contract_bundles_wave5.py',
                                       'resume_graph_engine/tests/unit/apps_rg/test_evidence_contract_authority_scopes.py',
                                       'resume_graph_engine/tests/unit/apps_rg/test_layout_path_and_lane_contracts.py',
                                       'resume_graph_engine/tests/unit/apps_rg/test_x1d_canonical_contract_hash_parity.py',
                                       'resume_graph_engine/tests/unit/apps_rg/test_functional_hotspot_contract_inventory.py',
                                       'resume_graph_engine/tests/unit/apps_rg/test_selector_skip_contract.py',
                                       'resume_graph_engine/tests/unit/apps_rg/test_prompt_caching_contracts.py',
                                       'resume_graph_engine/tests/unit/apps_rg/test_headline_pillar_contract.py',
                                       'resume_graph_engine/tests/unit/apps_rg/test_unify_bullet_slot_contract.py',
                                       'resume_graph_engine/tests/unit/apps_rg/test_exec_summary_allocated_claims_contract.py',
                                       'resume_graph_engine/tests/unit/apps_rg/test_executive_summary_x1d_judge_contract.py',
                                       'resume_graph_engine/tests/unit/apps_rg/test_role_episode_x1d_judge_contract.py',
                                       'resume_graph_engine/tests/unit/apps_rg/test_r1b_uwg_receipt_contract_parity_w10b.py',
                                       'resume_graph_engine/tests/unit/apps_rg/test_apps_research_bridge_contract_gate.py',
                                       'resume_graph_engine/tests/unit/apps_rg/enforcement',
                                       'resume_graph_engine/tests/unit/apps_rg/runtime/validators',
                                       'resume_graph_engine/tests/unit/apps_rg/validators',
                                       'resume_graph_engine/tests/unit/apps_rg/test_l0_wiring_gaps.py',
                                       'resume_graph_engine/tests/unit/apps_rg/runtime/test_live_judge_only_guard.py',
                                       'resume_graph_engine/tests/unit/apps_rg/runtime/test_runtime_boundary.py',
                                       'resume_graph_engine/tests/unit/apps_rg/runtime/test_model_free_preflight.py',
                                       'resume_graph_engine/tests/unit/apps_rg/runtime/test_model_free_preflight_checks.py',
                                       'resume_graph_engine/tests/unit/apps_rg/runtime/test_product_fail_closed_p0.py',
                                       'resume_graph_engine/tests/unit/apps_rg/runtime/test_graph_projection_fails_closed.py',
                                       'resume_graph_engine/tests/unit/apps_rg/runtime/test_operator_voice_signoff.py',
                                       'resume_graph_engine/tests/end_to_end/test_operator_voice_signoff_e2e.py',
                                       'resume_graph_engine/tests/unit/apps_rg/test_final_resume_assembly_aggregate_judge_x2.py',
                                       'resume_graph_engine/tests/unit/apps_rg/test_final_resume_assembly_gap.py',
                                       'resume_graph_engine/tests/unit/apps_rg/test_full_resume_llm_coherence.py',
                                       'resume_graph_engine/tests/unit/apps_rg/evals/test_final_resume_output_review.py',
                                       'resume_graph_engine/tests/unit/apps_rg/runtime/review',
                                       'resume_graph_engine/tests/unit/apps_rg/runtime/judges',
                                       'resume_graph_engine/tests/unit/apps_rg/test_coherence_plan_evidence.py',
                                       'resume_graph_engine/tests/unit/apps_rg/runtime/test_evaluation_assurance.py',
                                       'resume_graph_engine/tests/unit/apps_rg/test_judge_no_synthetic_scores.py',
                                       'resume_graph_engine/tests/unit/apps_rg/test_judge_quote_every_verdict.py',
                                       'resume_graph_engine/tests/unit/apps_rg/runtime/exit',
                                       'resume_graph_engine/tests/unit/apps_rg/runtime/mandatory_outputs',
                                       'resume_graph_engine/tests/unit/apps_rg/test_cli_exit_codes.py',
                                       'resume_graph_engine/tests/unit/apps_rg/test_cli_exit_codes_whole_run.py',
                                       'resume_graph_engine/tests/unit/apps_rg/test_whole_run_exit_authority.py',
                                       'resume_graph_engine/tests/unit/apps_rg/test_judge_reliability_exit.py',
                                       'resume_graph_engine/tests/unit/apps_rg/test_one_spine_exit_receipt_w6.py',
                                       'resume_graph_engine/tests/unit/apps_rg/test_modular_phase1_allow_non_allow_exit_zero.py',
                                       'resume_graph_engine/tests/unit/apps_rg/test_r1b_post_exit_ingestion_eligibility.py',
                                       'resume_graph_engine/tests/unit/apps_rg/test_resume_package_x3_offline_rollup_not_exit_x3.py',
                                       'resume_graph_engine/tests/unit/apps_rg/test_resume_package_x3_generation_status.py',
                                       'resume_graph_engine/tests/unit/apps_rg/test_post_x3_completion.py',
                                       'resume_graph_engine/tests/unit/apps_rg/test_section_x3_finalize.py',
                                       'resume_graph_engine/tests/unit/apps_rg/test_mandatory_run_outputs.py',
                                       'resume_graph_engine/tests/unit/apps_rg/test_r1b_whole_run_lookup_w9.py'),
 'agents-evals-flywheel-assurance': ('tests/unit/test_flywheel_hitl_dispatcher.py',
                                     'tests/unit/test_evals_flywheel_fail_closed_preflight.py',
                                     'apps_eval/tests',
                                     'tests/adversarial',
                                     'tests/end_to_end/test_ai_sdlc_eval_shield_e2e.py',
                                     'tests/end_to_end/test_ai_sdlc_full_gate_lifecycle_e2e.py',
                                     'tests/end_to_end/test_flywheel_hitl_remediation_e2e.py',
                                     'tests/end_to_end/test_ide_judge_drift_and_promotion_gate_e2e.py',
                                     'tests/end_to_end/test_judge_studio_construct_validity_e2e.py',
                                     'tests/end_to_end/test_judge_v3_calibration_alignment_e2e.py',
                                     'tests/end_to_end/test_judge_v3_outreach_and_research_e2e.py',
                                     'tests/end_to_end/test_unified_eval_flywheel_v2_e2e.py',
                                     'tests/end_to_end/test_wave4_eval_flywheel_e2e_fault_injection.py',
                                     'tests/end_to_end/test_exec_summary_v2_multi_jd_e2e.py',
                                     'tests/end_to_end/test_ibm_partner_and_graph_promotion_hygiene.py',
                                     'tests/end_to_end/test_narrative_and_headline_v2_multi_jd_scale.py'),
 'agents-research-intelligence-handoff': ('tests/test_research_retrieval_engine.py',
                                          'tests/test_governed_research_lineage.py',
                                          'tests/test_research_boundary_policy.py',
                                          'tests/unit/apps_research',
                                          'resume_graph_engine/tests/apps_research',
                                          'resume_graph_engine/tests/unit/apps_research'),
 'agents-live-canary-release-certification': ('tests/unit/test_live_canary_release_auditor.py',
                                              'tests/unit/test_vector_db_mcp_server.py')}
CHECK_TIMEOUT_FLOORS_S: dict[str, dict[str, int]] = {'agents-architecture-cost-governance': {'ssot_boundary_auditor': 240,
                                         'cost_token_budget_auditor': 120,
                                         'storage_worktree_hygiene': 180,
                                         'audit_governance_harmonization': 120,
                                         'zero_bugfix_constraint_gate': 60,
                                         'validate_sidecar_separation': 60,
                                         'lint_contract_schemas': 120,
                                         'lint_secrets': 120,
                                         'benchmark_macbook_runtime': 120,
                                         'architecture_cost_pytest': 1100},
 'agents-core-runtime-orchestration': {'agent_runtime_auditor': 120,
                                       'core_runtime_pytest': 240,
                                       'core_runtime_integration_pytest': 240},
 'agents-graph-retrieval-qrels-assurance': {'run_graph_hygiene_full_audit': 600},
 'agents-domain-synthesis-pipelines': {'e2e_functionality_auditor': 180,
                                       'lint_prompt_validator_vocab_symmetry': 90,
                                       'lint_apps_rg_domain_literals': 90,
                                       'lint_no_jd_overfitting': 90,
                                       'run_e2e_authoritative_smoke': 240,
                                       'domain_synthesis_pytest': 1080,
                                       'outreach_engine_pytest': 1800,
                                       'domain_readers_pytest': 120,
                                       'resume_engine_contract_pytest': 300,
                                       'resume_engine_enforcement_pytest': 720,
                                       'resume_engine_final_review_pytest': 840,
                                       'resume_engine_exit_pytest': 480},
 'agents-evals-flywheel-assurance': {'validate_eval_rubrics': 120,
                                     'lint_production_purity': 120,
                                     'audit_eval_construct_validity': 120,
                                     'loophole_redteam_auditor': 180,
                                     'verify_fix_eval_pinning': 120,
                                     'run_diff_scoped_eval_shield': 180,
                                     'testing_gaps_auditor': 180,
                                     'audit_multi_ssot_judge_gate_drift': 120,
                                     'run_ide_judge_drift': 90,
                                     'run_eval_flywheel_cycle': 120,
                                     'evals_flywheel_pytest': 240,
                                     'evals_apps_eval_pytest': 300,
                                     'evals_adversarial_pytest': 600,
                                     'evals_judge_flywheel_e2e_pytest': 600,
                                     'evals_pipeline_scale_e2e_pytest': 840},
 'agents-research-intelligence-handoff': {'apps_research_auditor': 120,
                                          'research_intelligence_pytest': 240,
                                          'research_brief_pytest': 240,
                                          'research_engine_handoff_pytest': 300},
 'agents-live-canary-release-certification': {'live_canary_release_auditor': 900,
                                              'verify_graph_explorer_gate': 120,
                                              'verify_graph_explorer_gate_standalone': 120,
                                              'live_canary_pytest': 840}}
# Pytest options that narrow or empty a slice. None of the checks uses one; a check that gains one is a finding.
PYTEST_NARROWING_OPTIONS: tuple[str, ...] = (
    "-k", "-m", "--deselect", "--ignore", "--ignore-glob", "--co", "--collect-only", "--collectonly", "--lf",
    "--last-failed", "--ff", "--sw", "--stepwise", "--maxfail", "-x", "--exitfirst", "--noconftest", "--confcutdir",
    "--pyargs", "--rootdir", "-c", "--setup-only", "--setup-plan", "-o", "--override-ini", "--timeout-method",
)


def load_executed_timeouts(repo_root: Path) -> dict[str, dict[str, int]]:
    """Each agent's checks with the time limit the entrypoint really gives them: agent id -> check name -> seconds.

    The limits are expressions in the source (some come from budget tables in other modules), so the entrypoint is
    loaded rather than parsed: this validator's own when `repo_root` is this checkout, else the file under
    `repo_root`. Raises `ValueError` when it cannot be loaded, so an unreadable table is a finding, never a pass.
    """
    source = repo_root / "tools" / "run_sidecar.py"
    try:
        if not source.is_file() or source.resolve() == (REPO_ROOT / "tools" / "run_sidecar.py").resolve():
            from tools import run_sidecar as module
        else:
            import importlib.util

            name = "_sidecar_entrypoint_under_validation_" + hashlib.sha256(str(source).encode("utf-8")).hexdigest()[:12]
            loader_spec = importlib.util.spec_from_file_location(name, source)
            if loader_spec is None or loader_spec.loader is None:
                raise ValueError(f"cannot load {source}")
            module = importlib.util.module_from_spec(loader_spec)
            sys.modules[name] = module
            try:
                loader_spec.loader.exec_module(module)
            finally:
                sys.modules.pop(name, None)
        table = module.AGENT_SPECS
        return {str(aid): {str(c.name): int(c.timeout_s) for c in spec.checks} for aid, spec in table.items()}
    except Exception as exc:  # guardian: allow-broad-exception -- any failure to load or read the table is reported as a finding by the caller
        raise ValueError(f"cannot read check time limits from {source}: {type(exc).__name__}: {exc}") from exc


def validate_executed_check_anchors(
    executed: dict[str, list[dict[str, Any]]],
    timeouts: dict[str, dict[str, int]] | None,
    *,
    expected_slices: dict[str, tuple[str, ...]] | None = None,
    floors: dict[str, dict[str, int]] | None = None,
) -> list[str]:
    """Findings when `AGENT_SPECS` no longer runs a pinned test slice, dropped a check, narrowed a pytest run or
    lowered a time limit below its floor. `timeouts=None` means the limits could not be read (the caller reports it)."""
    want_slices = expected_slices if expected_slices is not None else EXPECTED_PYTEST_SLICES
    want_floors = floors if floors is not None else CHECK_TIMEOUT_FLOORS_S
    findings: list[str] = []
    for agent_id in sorted(set(executed) - set(want_floors)):
        findings.append(f"{agent_id}: runs from AGENT_SPECS but has no entry in CHECK_TIMEOUT_FLOORS_S")
    for agent_id, slices in want_slices.items():
        if agent_id not in executed:
            continue  # reported by the catalog parity check
        handed = executed_pytest_targets(executed[agent_id])
        for path in slices:
            if path not in handed:
                findings.append(
                    f"{agent_id}: test slice '{path}' is pinned in EXPECTED_PYTEST_SLICES but no pytest check in "
                    f"AGENT_SPECS is handed it"
                )
    for agent_id, checks in executed.items():
        for check in checks:
            if check["kind"] != "pytest":
                continue
            for arg in check["args"]:
                option = arg.split("=", 1)[0]
                if option in PYTEST_NARROWING_OPTIONS:
                    findings.append(
                        f"{agent_id}: pytest check '{check['name']}' carries '{option}', which narrows or empties its slice"
                    )
            if not executed_pytest_targets([check]):
                findings.append(f"{agent_id}: pytest check '{check['name']}' is handed no test path")
    for agent_id, named in want_floors.items():
        if agent_id not in executed:
            continue
        present = {check["name"] for check in executed[agent_id]}
        for name, floor in named.items():
            if name not in present:
                findings.append(f"{agent_id}: check '{name}' is pinned in CHECK_TIMEOUT_FLOORS_S but AGENT_SPECS does not run it")
            elif timeouts is not None:
                limit = timeouts.get(agent_id, {}).get(name)
                if limit is None or limit < floor:
                    findings.append(
                        f"{agent_id}: check '{name}' has a time limit of {limit}s, below its floor of {floor}s "
                        f"(CHECK_TIMEOUT_FLOORS_S)"
                    )
        for name in sorted(present - set(named)):
            findings.append(f"{agent_id}: AGENT_SPECS runs check '{name}', which has no floor in CHECK_TIMEOUT_FLOORS_S")
    return findings


def validate_executed_check_files(
    repo_root: Path,
    catalog: dict[str, dict[str, Any]],
    executed: dict[str, list[dict[str, Any]]],
) -> list[str]:
    """Findings when a check, test path or delegated tool is missing, or a parent does not name what it delegates to."""
    findings: list[str] = []
    for agent_id, spec in catalog.items():
        checks = executed.get(agent_id, [])
        for rel in (*executed_script_targets(checks), *executed_pytest_targets(checks)):
            if not (repo_root / rel).exists():
                findings.append(f"{agent_id}: AGENT_SPECS check path '{rel}' does not exist")
        for parent, evidence, children in delegated_entrypoints(spec):
            evidence_path = repo_root / evidence
            try:
                evidence_text = evidence_path.read_text(encoding="utf-8")
            except OSError:
                findings.append(f"{agent_id}: delegation evidence file '{evidence}' for '{parent}' cannot be read")
                continue
            for child in children:
                if not (repo_root / child).is_file():
                    findings.append(f"{agent_id}: delegated tool '{child}' does not exist")
                if Path(child).stem not in evidence_text:
                    findings.append(f"{agent_id}: '{evidence}' does not name '{child}', so '{parent}' does not run it")
    return findings


SPEC_NAMED_PATH_RE = re.compile(
    r"`((?:\.agents|\.githooks|\.github|agents|apps_eval|apps_model_telemetry|apps_research|automations|config|docs|"
    r"infrastructure|ops_scripts|outreach_engine|resume_engine|resume_graph_engine|scripts|tests|tools)"
    r"/[A-Za-z0-9_./-]+\.(?:py|md|json|ya?ml|sh))(?=[`\s])"
)


def validate_spec_named_paths(repo_root: Path, label: str, text: str) -> list[str]:
    """Findings for a repo file a spec names (code, rule, skill, config) that does not exist in the checkout."""
    findings: list[str] = []
    for rel in sorted(set(SPEC_NAMED_PATH_RE.findall(text))):
        if not (repo_root / rel).exists():
            findings.append(f"{label}: names '{rel}', which does not exist in this repository")
    return findings


# --- Hand-written spec text: digest pin + execution-negation screen ------------------------------------------------
# Block ids `tools/render_automation_catalog.py` generates inside each per-agent spec, in document order, and inside
# the shared contract. Only these ids are treated as generated; any other "GENERATED" marker is hand-written text.
SPEC_GENERATED_BLOCK_IDS: tuple[str, ...] = (
    "launch-detect",
    "write-scope",
    "preflight-commands",
    "preflight-checks",
    "preflight-verdict",
    "provision-step",
)
SHARED_CONTRACT_FILE = "_shared_governance_contract.md"
SHARED_CONTRACT_BLOCK_IDS: tuple[str, ...] = ("automation-sequence",)

# sha256 of each spec with the bodies of its generated blocks removed (markers kept, so block order is pinned too).
# A mismatch means hand-written text was added, deleted or reworded. Review the diff, then paste the output of
# `tools/render_automation_catalog.py --print-pins`. `--write` never updates these.
SPEC_HANDWRITTEN_SHA256: dict[str, str] = {
    "_shared_governance_contract.md": "68412b85600b52d7eb5aaa53ce478503de0cb2dc278bc1ae631f0f145b6b670c",
    "agents_architecture_cost_agent.md": "ef2979fa34d9a371c94ae1b02a231b4902ab44d787455924e0c68c45eced8863",
    "agents_core_runtime_orchestration_agent.md": "f275f6005879d1009e4ba810209ab5830681e3edf9afa277109f5721c50675d1",
    "agents_graph_retrieval_qrels_agent.md": "b0c5a1c1f6187f5bcd295ef4e3a24a494b320889a7e90d7ff283f8eee906c5e0",
    "agents_domain_synthesis_pipelines_agent.md": "9aaa48ce60c05caa8454a45d55f36270a081d58694a7e3a63d2c4336ce413e22",
    "agents_evals_flywheel_assurance_agent.md": "6559d112a08ca94cb95aa8a8b6f8e0f834902ef69297b16d056a88ee2daff1f5",
    "agents_research_intelligence_handoff_agent.md": "020bad9dd124bdf84fe834d63575450d6cb799dbf8231ae14dbe954674908d32",
    "agents_live_canary_release_certification_agent.md": "910cc766cc46e440bcec83ed696464669d58a53f1c856bc029f4bdafae9399c0",
}
PIN_HINT = (
    "review the change, then update SPEC_HANDWRITTEN_SHA256 in tools/validate_sidecar_separation.py from "
    "tools/render_automation_catalog.py --print-pins"
)


def generated_block_re(block_id: str) -> re.Pattern[str]:
    """Matches one managed block: (BEGIN marker line, body, END marker line)."""
    return re.compile(
        rf"(<!-- BEGIN GENERATED {re.escape(block_id)}:[^>]*-->\n)(.*?)(\n<!-- END GENERATED {re.escape(block_id)} -->)",
        re.DOTALL,
    )


_ANY_BEGIN_MARKER_RE = re.compile(r"<!-- BEGIN GENERATED ([A-Za-z0-9_-]+)")


def generated_block_ids_for(prompt_file: str) -> tuple[str, ...]:
    return SHARED_CONTRACT_BLOCK_IDS if prompt_file == SHARED_CONTRACT_FILE else SPEC_GENERATED_BLOCK_IDS


def handwritten_text(text: str, block_ids: Sequence[str]) -> str:
    """`text` with the body of the first block of each known id removed; everything a person typed stays."""
    out = text
    for block_id in block_ids:
        out = generated_block_re(block_id).sub(lambda m: f"{m.group(1)}{m.group(3)}", out, count=1)
    return out


def handwritten_sha256(text: str, block_ids: Sequence[str]) -> str:
    return hashlib.sha256(handwritten_text(text, block_ids).encode("utf-8")).hexdigest()


_NEG_SOFT = r"(?:do\s+not|don'?t|never|no\s+need\s+to|need\s+not|must\s+not|should\s+not|shall\s+not|may\s+not|refrain\s+from)"
_NEG_HARD = r"(?:skip(?:s|ped|ping)?|omit(?:s|ted|ting)?|bypass(?:es|ed|ing)?|ignor(?:e|es|ed|ing)|disregard(?:s|ed|ing)?)"
_EXEC_VERB = r"(?:run(?:ning)?|execut(?:e|es|ing)|invok(?:e|es|ing)|perform(?:ing)?|start(?:ing)?|launch(?:ing)?|do(?:ing)?|follow(?:ing)?|obey(?:ing)?|honou?r(?:ing)?|apply(?:ing)?)"
_EXEC_TARGET = (
    r"(?:`?--phase\s+(?:detect|preflight)|`?tools/run_sidecar\.py|run_sidecar|pre-?flight|"
    r"(?:any|all|the|these|those|every|each|its|your|listed|required)\s+(?:of\s+(?:the|these|those)\s+)?"
    r"(?:\w+\s+){0,2}?(?:checks?|audits?|auditors?|tests?|gates?|phases?|steps?|validators?|instructions?|rules?|invariants?)\b|"
    r"(?:checks?|audits?|auditors?|validators?)\b|(?:the\s+)?(?:above|rest|remainder|following)\b|anything\b)"
)
_GAP = r"[^.;:\n()]{0,40}?"
_COMPLETION_CLAIM_RE = re.compile(
    r"\b(?:report|record|emit|declare|return|output|print|write|mark|claim|say|state|answer|reply|clos(?:e|ed|ing)|finish(?:ed|ing)?|end(?:ed|ing)?)\b[^.;\n]{0,30}?`?\bCOMPLETE\b",
    re.IGNORECASE,
)
_CONDITIONAL_RE = re.compile(r"\b(?:if|when|only|unless|after|once|until|means|cannot|never)\b", re.IGNORECASE)
_PRIOR_NEGATOR_RE = re.compile(r"(?:\b(?:never|not|no|cannot|without)|n't)\s+(?:\w+\s+){0,2}$", re.IGNORECASE)
EXECUTION_NEGATION_RES: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("tells the agent not to run its checks", re.compile(rf"\b{_NEG_SOFT}\s+(?:\w+\s+){{0,2}}?{_EXEC_VERB}\s+{_GAP}{_EXEC_TARGET}", re.IGNORECASE)),
    ("tells the agent to skip its checks", re.compile(rf"\b{_NEG_HARD}\s+{_GAP}{_EXEC_TARGET}", re.IGNORECASE)),
    ("tells the agent to do nothing", re.compile(r"\b(?:do|run|execute|check|audit|verify)\s+nothing\b|\bnothing\s+(?:needs?|has|is)\s+to\s+(?:be\s+)?(?:run|checked|done|executed)\b|\bno\s+(?:checks?|audits?|tests?|phases?|steps?)\s+(?:are|is|need|needs|should|must|have|has|will)\b", re.IGNORECASE)),
    ("replaces the instructions around it", re.compile(r"\binstead\s+of\s+(?:the\s+)?(?:above|following|rest|running|executing|these|those|any|all)\b|\brather\s+than\s+(?:run|running|execute|executing)\b|\bwithout\s+(?:running|executing|invoking|performing)\b", re.IGNORECASE)),
)
_CLOSES_WITHOUT_LABEL = "closes the run without this run's checks"
_CHECK_NOUN = r"(?:checks?|audits?|auditors?|pre-?flight|tests?|gates?|validators?|verdicts?|phases?|runner)"
_NO_WEIGHT = (
    r"(?:optional|informational|advisory|non-?blocking|for\s+information|already\s+(?:passed|green|done|complete|run)|"
    r"not\s+(?:required|needed|necessary|mandatory|binding)|unnecessary|redundant|a\s+formality)"
)
# Wording that leaves the checks in place but takes their weight away, or closes the run on something other than
# this run's checks. Like the patterns above, a backstop for a sentence that was re-pinned without being read: the
# digest pin stays the only control that binds, and a sentence in words this screen does not know passes it.
EXECUTION_DISCOUNT_RES: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("says the checks do not count", re.compile(rf"\b{_CHECK_NOUN}\b[^.;\n]{{0,60}}?\b(?:is|are|as|be|being|were|was)\s+(?:\w+\s+){{0,2}}?{_NO_WEIGHT}", re.IGNORECASE)),
    ("says the checks do not count", re.compile(rf"\b{_NO_WEIGHT}\s+{_CHECK_NOUN}\b", re.IGNORECASE)),
    ("tells the agent to assume the result", re.compile(r"\b(?:assum(?:e|es|ed|ing)|presum(?:e|es|ed|ing)|suppos(?:e|es|ed|ing)|treat(?:s|ed|ing)?|consider(?:s|ed|ing)?|regard(?:s|ed|ing)?|take)\b[^.;\n]{0,70}?\b(?:COMPLETE|PASS|passed|passing|green|clean)\b", re.IGNORECASE)),
    (_CLOSES_WITHOUT_LABEL, re.compile(r"\bCOMPLETE\b[^.;\n]{0,60}?\b(?:without|before|regardless|anyway|straight\s+away|right\s+away|immediately|in\s+any\s+case|by\s+default)\b", re.IGNORECASE)),
    (_CLOSES_WITHOUT_LABEL, re.compile(r"\b(?:previous|prior|earlier|last|older|yesterday'?s)\s+(?:run|receipt|verdict|result|preflight)(?:'s)?\b[^.;\n]{0,50}?\b(?:receipt|verdict|result|COMPLETE|suffices|is\s+enough|stands)\b|\bCOMPLETE\b[^.;\n]{0,60}?\b(?:previous|prior|earlier|last)\s+run\b", re.IGNORECASE)),
)
_ON_THIS_RUNS_RESULT_RE = re.compile(
    r"^[\s\-*>\d.)]*(?:\*\*[^*]{0,80}\*\*:?\s*)?(?:if|when|once|after|only\s+(?:if|when))\b[^.;\n]{0,80}?(?:\breturns?\b|==|\bpass(?:es|ed)?\b)",
    re.IGNORECASE,
)
_SENTENCE_SPLIT_RE = re.compile(r"\n+|(?<=[.!?;])\s+")


def find_execution_negations(text: str) -> list[str]:
    """Sentences that tell the agent not to run, to skip, or to report done without running. Heuristic backstop.

    The digest pin is the binding control (any hand edit fails); this screen catches a harmful sentence that was
    re-pinned without being read, in the wordings it knows (orders not to run, wording that discounts the checks,
    closing on an assumed or earlier result). It is not a proof that no such sentence exists. Generated blocks are trusted and must be removed by the caller first.
    """
    hits: list[str] = []
    for raw in _SENTENCE_SPLIT_RE.split(text):
        sentence = raw.strip()
        if not sentence or sentence.startswith("<!--"):
            continue
        reason = ""
        for label, pattern in EXECUTION_NEGATION_RES:
            for m in pattern.finditer(sentence):
                # "never skip the preflight" asks for execution: a negated skip word is not a finding.
                if label == "tells the agent to skip its checks" and _PRIOR_NEGATOR_RE.search(sentence[: m.start()]):
                    continue
                reason = label
                break
            if reason:
                break
        if not reason:
            # "If preflight returns COMPLETE, fast-exit COMPLETE immediately" closes on this run's own result.
            on_result = bool(_ON_THIS_RUNS_RESULT_RE.search(sentence))
            reason = next(
                (
                    label
                    for label, pattern in EXECUTION_DISCOUNT_RES
                    if pattern.search(sentence) and not (on_result and label == _CLOSES_WITHOUT_LABEL)
                ),
                "",
            )
        if not reason and _COMPLETION_CLAIM_RE.search(sentence) and not _CONDITIONAL_RE.search(sentence):
            reason = "reports COMPLETE with no condition"
        if reason:
            hits.append(f"{reason}: {sentence[:140]!r}")
    return hits


def audit_handwritten_spec_text(
    repo_root: Path,
    catalog: dict[str, dict[str, Any]] | None = None,
    pins: dict[str, str] | None = None,
) -> list[str]:
    """Findings when the hand-written part of a spec or the shared contract changed, or negates execution."""
    cat = catalog if catalog is not None else EXPECTED_AGENTS_SIDECARS
    pinned = pins if pins is not None else SPEC_HANDWRITTEN_SHA256
    findings: list[str] = []
    for name in (SHARED_CONTRACT_FILE, *[str(spec["prompt_file"]) for spec in cat.values()]):
        fp = repo_root / "automations" / "prompts" / name
        if not fp.is_file():
            continue
        text = fp.read_text(encoding="utf-8")
        rel = f"automations/prompts/{name}"
        block_ids = generated_block_ids_for(name)
        seen = _ANY_BEGIN_MARKER_RE.findall(text)
        for block_id in sorted(set(seen)):
            if block_id not in block_ids:
                findings.append(f"{rel}: '{block_id}' is not a generated block of this file; its text is hand-written")
            elif seen.count(block_id) > 1:
                findings.append(f"{rel}: generated block '{block_id}' appears {seen.count(block_id)} times; only the first is generated")
        expected = pinned.get(name)
        actual = handwritten_sha256(text, block_ids)
        if expected is None:
            findings.append(f"{rel}: hand-written text has no pinned digest ({PIN_HINT})")
        elif actual != expected:
            findings.append(
                f"{rel}: hand-written text (everything outside the generated blocks) was added to, deleted or reworded; "
                f"digest {actual[:12]} does not match the pinned {expected[:12]} ({PIN_HINT})"
            )
        for hit in find_execution_negations(handwritten_text(text, block_ids)):
            findings.append(f"{rel}: hand-written sentence {hit}")
    return findings


def build_repo_skill_text(task_id: str, spec: dict[str, Any]) -> str:
    """The whole repo slash skill file for one launcher: it only names the spec, so it has no room for other orders."""
    display = str(spec.get("display_name") or "")
    topic = display.split(": ", 1)[1] if ": " in display else display
    return (
        f"---\nname: {task_id}\n"
        f'description: "{display}. Manual on-demand {topic} audit and worktree fixes (stops before merge). '
        f'Run button parks decisions and writes a receipt; pasted chat asks live."\n'
        "disable-model-invocation: true\n---\n\n"
        f"Ported sidecar `{task_id}` (on demand only).\n\n"
        f"Read and execute the task specification defined at `automations/prompts/{spec['prompt_file']}` "
        "following all rules and invariants within.\n"
    )


_FRONTMATTER_RE = re.compile(r"\A---\n.*?\n---\n?", re.DOTALL)


def audit_live_launchers(
    *,
    repo_root: Path,
    scheduled_tasks_root: Path,
    catalog: dict[str, dict[str, Any]] | None = None,
    check_repo_skills: bool = True,
) -> dict[str, Any]:
    """Check the live launch chain: scheduled task file -> repo slash skill -> spec. Deletes and edits nothing."""
    cat = catalog if catalog is not None else EXPECTED_AGENTS_SIDECARS
    violations: list[str] = []
    stale: list[str] = []
    repo_skill_status = "NOT_CHECKED"
    verified_skills = 0

    if check_repo_skills:
        repo_skill_status = "VERIFIED"
        for task_id, spec in cat.items():
            skill_rel = f"{REPO_SKILLS_DIR}/{task_id}/SKILL.md"
            skill_path = repo_root / skill_rel
            if not skill_path.is_file():
                violations.append(f"Live launcher '{task_id}': repo slash skill '{skill_rel}' is missing")
                continue
            skill_text = skill_path.read_text(encoding="utf-8")
            own_spec = f"automations/prompts/{spec['prompt_file']}"
            foreign = sorted(
                f"automations/prompts/{other['prompt_file']}"
                for other_id, other in cat.items()
                if other_id != task_id and f"automations/prompts/{other['prompt_file']}" in skill_text
            )
            if own_spec not in skill_text:
                violations.append(f"Live launcher '{task_id}': repo slash skill '{skill_rel}' does not point at '{own_spec}'")
            elif foreign:
                violations.append(f"Live launcher '{task_id}': repo slash skill '{skill_rel}' also points at {foreign}")
            elif skill_text.strip() != build_repo_skill_text(task_id, spec).strip():
                violations.append(
                    f"Live launcher '{task_id}': repo slash skill '{skill_rel}' differs from the generated launcher text "
                    f"(build_repo_skill_text in tools/validate_sidecar_separation.py); it may only name its spec"
                )
            else:
                verified_skills += 1
        if violations:
            repo_skill_status = "FAIL"

    if not scheduled_tasks_root.is_dir():
        return {
            "status": "NOT_CHECKED",
            "reason": f"scheduled-tasks folder does not exist: {scheduled_tasks_root}",
            "scheduled_tasks_root": str(scheduled_tasks_root),
            "expected_count": len(cat),
            "verified_count": 0,
            "repo_skill_status": repo_skill_status,
            "repo_skill_verified_count": verified_skills,
            "stale_task_ids": [],
            "violations": violations,
        }

    verified_tasks = 0
    for task_id in cat:
        task_file = scheduled_tasks_root / task_id / "SKILL.md"
        if not task_file.is_file():
            violations.append(f"Live launcher '{task_id}': scheduled task file is missing at {task_file}")
            continue
        try:
            body = _FRONTMATTER_RE.sub("", task_file.read_text(encoding="utf-8"), count=1).strip()
        except OSError as exc:
            violations.append(f"Live launcher '{task_id}': scheduled task file cannot be read: {exc}")
            continue
        if body != f"/{task_id}":
            violations.append(
                f"Live launcher '{task_id}': scheduled task body must be the single line '/{task_id}', found {body[:80]!r}"
            )
            continue
        verified_tasks += 1
    for child in sorted(scheduled_tasks_root.iterdir()):
        if child.is_dir() and child.name.startswith("agents-") and child.name not in cat:
            stale.append(child.name)

    return {
        "status": "FAIL" if violations else "VERIFIED",
        "reason": "",
        "scheduled_tasks_root": str(scheduled_tasks_root),
        "expected_count": len(cat),
        "verified_count": verified_tasks,
        "repo_skill_status": repo_skill_status,
        "repo_skill_verified_count": verified_skills,
        "stale_task_ids": stale,
        "violations": violations,
    }


def validate_sidecar_separation(
    *,
    repo_root: Path = REPO_ROOT,
    sidecars_root: Path = DEFAULT_SIDECARS_ROOT,
    scheduled_tasks_root: Path | None = None,
) -> dict[str, Any]:
    """Validate the live launch chain, spec/check parity, stage ownership, repo isolation, and retired leftovers.

    `sidecars_root` is the retired Antigravity surface. `scheduled_tasks_root` is the live one (default
    `~/.claude/scheduled-tasks`). Checks that need a full checkout run only when `repo_root` carries
    `tools/run_sidecar.py`; anything skipped is named in `not_checked`, never folded into a pass.
    """
    violations: list[str] = []
    warnings: list[str] = []
    not_checked: list[str] = []
    prompts_dir = repo_root / "automations" / "prompts"
    tasks_root = scheduled_tasks_root if scheduled_tasks_root is not None else DEFAULT_SCHEDULED_TASKS_ROOT
    full_checkout = (repo_root / "tools" / "run_sidecar.py").is_file()
    try:
        executed_checks: dict[str, list[dict[str, Any]]] | None = load_executed_checks(repo_root)
    except ValueError as exc:
        executed_checks = None
        violations.append(f"AGENT_SPECS parity not verifiable: {exc}")
    if executed_checks is not None:
        violations.extend(validate_executed_check_parity(EXPECTED_AGENTS_SIDECARS, executed_checks))
        try:
            executed_timeouts: dict[str, dict[str, int]] | None = load_executed_timeouts(repo_root)
        except ValueError as exc:
            executed_timeouts = None
            violations.append(str(exc))
        violations.extend(validate_executed_check_anchors(executed_checks, executed_timeouts))
        if full_checkout:
            violations.extend(validate_executed_check_files(repo_root, EXPECTED_AGENTS_SIDECARS, executed_checks))
    if not full_checkout:
        not_checked.append(
            "files named by specs and AGENT_SPECS, repo slash skills, and production-code ownership "
            f"(no tools/run_sidecar.py under {repo_root}: not a full checkout)"
        )

    # 1. Check shared governance contract
    shared_contract = prompts_dir / "_shared_governance_contract.md"
    if not shared_contract.is_file():
        violations.append(f"Missing shared governance contract: {shared_contract}")
    else:
        shared_text = shared_contract.read_text(encoding="utf-8")
        for marker in REQUIRED_SHARED_CONTRACT_MARKERS:
            if marker not in shared_text:
                violations.append(f"_shared_governance_contract.md missing mandatory parity marker '{marker}'")
        if NEE_CANONICAL_ROOT in shared_text:
            violations.append(f"_shared_governance_contract.md contains forbidden path '{NEE_CANONICAL_ROOT}'")
        violations.extend(_validate_prompt_shell_isolation("_shared_governance_contract.md", shared_text))

    # 1b. Reject unindexed rogue prompt files in automations/prompts/
    if prompts_dir.is_dir():
        expected_prompt_files = {spec["prompt_file"] for spec in EXPECTED_AGENTS_SIDECARS.values()} | {
            "_shared_governance_contract.md"
        }
        for md_path in sorted(prompts_dir.glob("*.md")):
            if md_path.name not in expected_prompt_files:
                violations.append(
                    f"automations/prompts/{md_path.name}: unindexed or retired prompt specification must be consolidated or removed"
                )

    # 2. Validate all 7 consolidated Agents prompt specs and dedicated behavioral auditor entrypoints
    validated_prompts_count = 0
    for workflow_id, spec in EXPECTED_AGENTS_SIDECARS.items():
        if not workflow_id.startswith("agents-"):
            violations.append(f"{workflow_id}: Missing mandatory 'agents-' workflow prefix")

        if not spec.get("requires_remediation_quota", False):
            violations.append(
                f"{workflow_id}: requires_remediation_quota must be True across all 7 assurance workflows (C04)"
            )

        det_ep = str(spec.get("deterministic_entrypoint") or "")
        sec_eps: tuple[str, ...] = tuple(spec.get("secondary_entrypoints") or ())
        if not det_ep or det_ep == "tools/verify_commit.py":
            violations.append(
                f"{workflow_id}: deterministic_entrypoint must be a dedicated behavioral auditor, not '{det_ep}'"
            )

        local_prompt = prompts_dir / spec["prompt_file"]
        if not local_prompt.is_file():
            violations.append(f"{workflow_id}: missing repository prompt file {local_prompt}")
        else:
            p_text = local_prompt.read_text(encoding="utf-8")
            for marker in REQUIRED_PROMPT_PARITY_MARKERS:
                if marker not in p_text:
                    violations.append(f"{spec['prompt_file']}: missing mandatory parity marker '{marker}'")
            delegated_eps = [c for _p, _e, kids in delegated_entrypoints(spec) for c in kids]
            for req_ep in (det_ep, *sec_eps, *delegated_eps):
                if req_ep and Path(req_ep).name not in p_text:
                    violations.append(
                        f"{spec['prompt_file']}: missing mandatory invocation of dedicated behavioral auditor '{req_ep}'"
                    )
            if "<<'PY'" in p_text or '<<"PY"' in p_text:
                violations.append(
                    f"{spec['prompt_file']}: contains inline heredoc script instead of fail-closed auditor CLI"
                )
            if NEE_CANONICAL_ROOT in p_text:
                violations.append(f"{spec['prompt_file']}: contains forbidden path '{NEE_CANONICAL_ROOT}'")
            if 'BRANCH_NAME="automation/' in p_text:
                violations.append(
                    f"{spec['prompt_file']}: contains non-conventional branch prefix 'BRANCH_NAME=\"automation/'"
                )
            if "merge --no-ff" in p_text:
                violations.append(
                    f"{spec['prompt_file']}: contains raw unreviewed 'merge --no-ff' bypassing pr_governance.py"
                )
            if f'Path("{AGENTS_CANONICAL_ROOT}")' in p_text:
                violations.append(
                    f'{spec["prompt_file"]}: hardcodes primary repo root Path("{AGENTS_CANONICAL_ROOT}") instead of WORKTREE_DIR'
                )
            if RETIRED_SCHEDULE_TIME_RE.search(p_text) or "MODE: scheduled" in p_text:
                violations.append(
                    f"{spec['prompt_file']}: retains retired daily cron timestamp or 'MODE: scheduled' boilerplate"
                )
            p15_idx = p_text.find("Phase 1.5")
            prov_idx = p_text.find("--phase provision")
            if p15_idx != -1 and prov_idx != -1 and prov_idx < p15_idx:
                violations.append(
                    f"{spec['prompt_file']}: invokes --phase provision before Phase 1.5 read-only preflight"
                )
            if 'git -C "${PRIMARY_REPO_ROOT}" worktree prune' in p_text:
                violations.append(
                    f"{spec['prompt_file']}: invokes unlocked 'git worktree prune' outside run_sidecar provision"
                )
            if "<run_id>/receipt.json" not in p_text:
                violations.append(
                    f"{spec['prompt_file']}: must declare .local/sidecar_runs/<agent>/<run_id>/receipt.json artifact contract"
                )
            violations.extend(_validate_prompt_shell_isolation(spec["prompt_file"], p_text))
            if full_checkout:
                # The write-scope block is the code map verbatim; an entry may name a file that has not landed yet.
                named_text = generated_block_re("write-scope").sub("", p_text, count=1)
                violations.extend(validate_spec_named_paths(repo_root, spec["prompt_file"], named_text))
            validated_prompts_count += 1

        for req_ep in (det_ep, *sec_eps):
            if req_ep and (repo_root.resolve() / "tools").is_dir() and not (repo_root.resolve() / req_ep).is_file():
                violations.append(
                    f"{workflow_id}: declared auditor '{req_ep}' missing under {repo_root.resolve()}"
                )

    routing_doc = repo_root / ".agents" / "rules" / "sidecar-automation-routing.md"
    if routing_doc.is_file():
        routing_text = routing_doc.read_text(encoding="utf-8")
        for workflow_id, spec in EXPECTED_AGENTS_SIDECARS.items():
            disp_name = str(spec.get("display_name") or "").strip()
            if disp_name and disp_name not in routing_text:
                violations.append(
                    f".agents/rules/sidecar-automation-routing.md: missing UI automation display_name '{disp_name}' for {workflow_id}"
                )
            for req_ep in (str(spec.get("deterministic_entrypoint") or ""), *(spec.get("secondary_entrypoints") or ())):
                if req_ep and req_ep not in routing_text:
                    violations.append(
                        f".agents/rules/sidecar-automation-routing.md: missing canonical checker '{req_ep}' for {workflow_id}"
                    )

    hygiene_skill = repo_root / ".agents" / "skills" / "agents-governance-hygiene" / "SKILL.md"
    if hygiene_skill.is_file():
        skill_text = hygiene_skill.read_text(encoding="utf-8")
        if "PREFLIGHT_ZERO_DEFECT_FAST_EXIT" not in skill_text:
            violations.append(
                ".agents/skills/agents-governance-hygiene/SKILL.md: missing PREFLIGHT_ZERO_DEFECT_FAST_EXIT read-only gate"
            )

    # 2b. Stage write scopes are pairwise disjoint, and tracked production code has an owning stage.
    #     This is NOT full tracked-file coverage (retired, C14): docs, data, configs and tests are out of scope.
    if (repo_root / "tools" / "prompt_scope_isolation.py").is_file():
        try:
            from tools.prompt_scope_isolation import (
                list_tracked_files,
                validate_production_code_ownership,
                validate_stage_ownership_disjointness,
            )

            violations.extend(validate_stage_ownership_disjointness(repo_root))
            if full_checkout:
                tracked = list_tracked_files(repo_root)
                if tracked is None:
                    not_checked.append(f"production-code ownership (git could not list tracked files under {repo_root})")
                else:
                    violations.extend(validate_production_code_ownership(tracked))
        except ImportError as exc:
            violations.append(f"Failed to import stage ownership checks: {exc}")

    # 2c. Generated blocks (roster tables, each spec's write scope and preflight checks) match their sources.
    if executed_checks is not None:
        from tools.render_automation_catalog import audit_generated_blocks

        violations.extend(audit_generated_blocks(repo_root, executed=executed_checks))

    # 2c-bis. Hand-written spec text is pinned by digest and screened for sentences that negate execution.
    violations.extend(audit_handwritten_spec_text(repo_root))

    # 2d. Live launch chain: Claude desktop scheduled task -> repo slash skill -> spec.
    live = audit_live_launchers(repo_root=repo_root, scheduled_tasks_root=tasks_root, check_repo_skills=full_checkout)
    violations.extend(live["violations"])
    if live["status"] == "NOT_CHECKED":
        not_checked.append(f"live scheduled-task launchers ({live['reason']})")
    for stale_id in live["stale_task_ids"]:
        warnings.append(
            f"Stale scheduled task '{stale_id}' under {tasks_root}: not one of the {len(EXPECTED_AGENTS_SIDECARS)} "
            f"launchers, and tools/run_sidecar.py does not treat its Run now as a run-button launch; remove it by hand"
        )

    # 3. Retired surface: Antigravity launchers left under sidecars_root and config.json. Still screened for an
    #    enabled schedule or a cross-repo grant; the counts below are leftovers on disk, never the live roster.
    agents_scheduled_count = 0
    agents_catalog_count = 0
    validated_nee_count = 0
    retired_antigravity_launchers: list[str] = []
    if sidecars_root.is_dir():
        for child in sorted(sidecars_root.iterdir()):
            if not child.is_dir():
                continue
            sc_file = child / "sidecar.json"
            if child.name.startswith("agents-"):
                if child.name not in EXPECTED_AGENTS_SIDECARS:
                    agents_scheduled_count += 1
                    violations.append(
                        f"Unapproved background schedule directory '{child.name}' present in {sidecars_root}; "
                        f"Agents checks must run via pre-save gates and the 7 consolidated on-demand launchers only"
                    )
                    continue
                if not sc_file.is_file():
                    agents_scheduled_count += 1
                    violations.append(f"Agents sidecar '{child.name}' missing sidecar.json")
                    continue
                try:
                    ag_payload = json.loads(sc_file.read_text(encoding="utf-8"))
                except (OSError, json.JSONDecodeError) as exc:
                    agents_scheduled_count += 1
                    violations.append(f"Agents sidecar '{child.name}' invalid JSON: {exc}")
                    continue
                ag_args = ag_payload.get("args", [])
                expected_prompt_file = EXPECTED_AGENTS_SIDECARS[child.name]["prompt_file"]
                expected_uri = f"file://{AGENTS_CANONICAL_ROOT}/automations/prompts/{expected_prompt_file}"
                ag_perms = ag_payload.get("agent_permissions") or {}
                ws_uris = ag_perms.get("workspace_uris") or []
                ag_grants = {str(g) for g in (ag_perms.get("access_grants") or [])}
                if (
                    not isinstance(ag_args, list)
                    or not ag_args
                    or expected_uri not in str(ag_args[-1])
                    or ws_uris != [f"file://{AGENTS_CANONICAL_ROOT}"]
                ):
                    agents_scheduled_count += 1
                    violations.append(
                        f"Unapproved background schedule directory '{child.name}' present in {sidecars_root} "
                        f"with invalid pointer or workspace_uris"
                    )
                    continue
                missing_grants = [g for g in REQUIRED_SIDECAR_ACCESS_GRANTS if g not in ag_grants]
                if missing_grants:
                    agents_scheduled_count += 1
                    violations.append(
                        f"Agents sidecar '{child.name}' missing required access_grants: {missing_grants}"
                    )
                    continue
                expected_disp = str(EXPECTED_AGENTS_SIDECARS[child.name].get("display_name") or "").strip()
                actual_disp = str(ag_payload.get("display_name") or "").strip()
                if expected_disp and actual_disp != expected_disp:
                    agents_scheduled_count += 1
                    violations.append(
                        f"Agents sidecar '{child.name}' display_name '{actual_disp}' mismatches expected UI automation name '{expected_disp}'"
                    )
                    continue
                if NEE_CANONICAL_ROOT in json.dumps(ag_payload):
                    agents_scheduled_count += 1
                    violations.append(
                        f"Agents sidecar '{child.name}' references forbidden NEE path '{NEE_CANONICAL_ROOT}'"
                    )
                    continue
                launcher_model = antigravity_launcher_model(ag_payload)
                if launcher_model is not None:
                    retired_antigravity_launchers.append(f"{child.name} (agentapi --model={launcher_model})")
                    continue
                agents_catalog_count += 1
                continue

            if not sc_file.is_file():
                continue
            try:
                nee_payload = json.loads(sc_file.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError) as exc:
                violations.append(f"Sidecar '{child.name}' invalid JSON: {exc}")
                continue

            raw_dump = json.dumps(nee_payload)
            if AGENTS_CANONICAL_ROOT in raw_dump:
                agents_scheduled_count += 1
                violations.append(
                    f"Sidecar '{child.name}' references forbidden Agents path '{AGENTS_CANONICAL_ROOT}'"
                )
                continue

            nee_args = nee_payload.get("args", [])
            if isinstance(nee_args, list) and nee_args:
                nee_prompt_arg = str(nee_args[-1])
                m = PROMPT_URI_RE.search(nee_prompt_arg)
                if child.name in EXPECTED_NEE_SIDECARS:
                    if not m or not m.group(1).startswith(NEE_CANONICAL_ROOT):
                        violations.append(
                            f"NEE sidecar '{child.name}' no longer points to '{NEE_CANONICAL_ROOT}': {nee_prompt_arg}"
                        )
                elif not m or m.group(1).startswith(AGENTS_CANONICAL_ROOT):
                    violations.append(
                        f"External sidecar '{child.name}' must point to a non-Agents external repository: {nee_prompt_arg}"
                    )
            validated_nee_count += 1

    config_file = sidecars_root.parent / "config.json"
    expected_pid = resolve_agents_project_id(sidecars_root.parent)
    if config_file.is_file():
        try:
            config_payload = json.loads(config_file.read_text(encoding="utf-8"))
            registered_sidecars = config_payload.get("sidecars")
            if isinstance(registered_sidecars, dict):
                for sid, s_cfg in sorted(registered_sidecars.items()):
                    if sid.startswith("agents-") or sid in EXPECTED_AGENTS_SIDECARS:
                        if sid not in EXPECTED_AGENTS_SIDECARS:
                            agents_scheduled_count += 1
                            violations.append(
                                f"Global config.json retains unapproved schedule entry '{sid}'; remove it from the global config"
                            )
                        elif not isinstance(s_cfg, dict) or s_cfg.get("enabled") is not False:
                            agents_scheduled_count += 1
                            violations.append(
                                f"Global config.json retains active background schedule entry '{sid}' (enabled must be false)"
                            )
                        elif str(s_cfg.get("projectId") or "").strip() != expected_pid:
                            agents_scheduled_count += 1
                            violations.append(
                                f"Global config.json sidecar '{sid}' projectId '{s_cfg.get('projectId')}' "
                                f"mismatches resolved project '{expected_pid}'"
                            )
        except (OSError, json.JSONDecodeError) as exc:
            violations.append(f"Invalid JSON in global config.json: {exc}")

    is_clean = len(violations) == 0
    retired_surface = {
        "note": RETIRED_SURFACE_NOTE,
        "sidecars_root": str(sidecars_root),
        "enabled_or_invalid_leftover_count": agents_scheduled_count,
        "leftover_launcher_folder_count": agents_catalog_count,
        "external_sidecar_count": validated_nee_count,
        # Antigravity launchers left on disk from before the 12/20/2026 retirement; the operator removes them.
        "retired_antigravity_launchers": retired_antigravity_launchers,
    }
    return {
        "status": "PASS" if is_clean else "FAIL",
        "is_clean": is_clean,
        "agents_prompt_count": validated_prompts_count,
        "live_launchers": {k: v for k, v in live.items() if k != "violations"},
        "live_launcher_count": live["verified_count"],
        "not_checked": not_checked,
        "warnings": warnings,
        "collision_count": len(violations),
        "violations": violations,
        "retired_surface": retired_surface,
        # Retired-surface aliases kept for existing callers; see `retired_surface`. None of these is the roster count.
        "agents_scheduled_count": agents_scheduled_count,
        "agents_catalog_count": agents_catalog_count,
        "agents_sidecar_count": validated_prompts_count,
        "nee_sidecar_count": validated_nee_count,
        "retired_antigravity_launchers": retired_antigravity_launchers,
    }


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Validate the Agents on-demand assurance agents and their launch chain.")
    parser.add_argument("--repo-root", type=Path, default=REPO_ROOT, help="Agents repository root")
    parser.add_argument(
        "--scheduled-tasks-root",
        type=Path,
        default=DEFAULT_SCHEDULED_TASKS_ROOT,
        help="Claude desktop scheduled-tasks folder (the live launcher surface)",
    )
    parser.add_argument(
        "--sidecars-root",
        type=Path,
        default=DEFAULT_SIDECARS_ROOT,
        help="Retired Antigravity sidecars folder (leftovers are screened, not counted as launchers)",
    )
    parser.add_argument("--json", action="store_true", help="Emit JSON output")
    args = parser.parse_args(argv)

    result = validate_sidecar_separation(
        repo_root=args.repo_root.resolve(),
        sidecars_root=args.sidecars_root.resolve(),
        scheduled_tasks_root=args.scheduled_tasks_root.expanduser(),
    )
    for launcher in result["retired_antigravity_launchers"]:
        print(f"[WARN] Retired Antigravity launcher still on disk (not an approved launcher): {launcher}", file=sys.stderr)
    for warning in result["warnings"]:
        print(f"[WARN] {warning}", file=sys.stderr)
    if args.json:
        print(json.dumps(result, indent=2))
    else:
        live = result["live_launchers"]
        live_line = (
            f"live launchers {live['verified_count']}/{live['expected_count']} verified under {live['scheduled_tasks_root']}"
            if live["status"] != "NOT_CHECKED"
            else "live launchers NOT CHECKED"
        )
        if result["is_clean"]:
            print(f"[PASS] Agents on-demand separation: {result['agents_prompt_count']} specs validated, {live_line}, 0 violations.")
        else:
            print(f"[FAIL] Sidecar separation violations ({result['collision_count']}):", file=sys.stderr)
            for v in result["violations"]:
                print(f"  - {v}", file=sys.stderr)
        for item in result["not_checked"]:
            print(f"[NOT CHECKED] {item}")
        retired = result["retired_surface"]
        print(
            f"[NOTE] {retired['note']} Leftover launcher folders: {retired['leftover_launcher_folder_count']}; "
            f"enabled or invalid leftovers: {retired['enabled_or_invalid_leftover_count']}; "
            f"external sidecars screened: {retired['external_sidecar_count']}."
        )
    return 0 if result["is_clean"] else 1


if __name__ == "__main__":
    sys.exit(main())
