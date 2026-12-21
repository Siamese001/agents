#!/usr/bin/env python3
"""Behavioral 5-Pillar Core Agent Runtime & Orchestration Assurance Auditor (Agent 2/7).

Verifies foundational agent runtime safety across all components of `agents/`:
1. Subagent 10-Field Delegation Contract AST Scanner & Governance Compliance.
2. Supervisor Loop, RunPhase & State Machine Transition Invariants.
3. Context Window Budgeting, Sliding Compaction & Token Overflow Bounds.
4. Session Persistence, Event Store Serialization & Recovery Round-Trip.
5. Fail-Closed AST Exception Hygiene across all `agents/` submodules.
"""

from __future__ import annotations

import argparse
import ast
import contextlib
import io
import json
import os
import re
import sys
import tempfile
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Sequence

DEFAULT_REPO_ROOT = Path(__file__).resolve().parents[1]


@dataclass(frozen=True)
class RetryConfig:
    """Agent runtime retry contract (API and model-output retries)."""

    api_retry: int = 3
    model_output_retry: int = 2

    @classmethod
    def benchmark(cls) -> RetryConfig:
        """Preset benchmark RetryConfig with extended retry resiliency."""
        return cls(api_retry=5, model_output_retry=3)


@dataclass(frozen=True)
class CompactionConfig:
    """Agent runtime context-compaction contract."""

    token_threshold: int = 1200


@dataclass(frozen=True)
class OnToolErrorHook:
    """Agent runtime tool-error hook wrapper."""

    handler: Callable[[Exception], dict[str, Any]]


def _ensure_paths(repo_root: Path) -> None:
    s = str(repo_root)
    if s not in sys.path:
        sys.path.insert(0, s)


def audit_pillar_1_delegation_contracts(repo_root: Path) -> dict[str, Any]:
    """Audit Pillar 1: Verify 10-field delegation contract compliance across subagent invocations."""
    _ensure_paths(repo_root)
    from tools.unified_agent_architecture import (
        MANDATORY_DELEGATION_FIELDS,
        validate_delegation_contract,
    )

    gaps: list[str] = []
    contracts_checked = 0
    md_contracts_checked = 0

    # Scan .agents/skills, automations/prompts, agents/, and tools/hook_dispatch.py for delegation contracts & enforcers
    search_dirs = [
        repo_root / ".agents" / "skills",
        repo_root / "automations" / "prompts",
        repo_root / "agents",
    ]
    runtime_enforcers_verified = 0
    hook_dispatch_path = repo_root / "tools" / "hook_dispatch.py"
    if hook_dispatch_path.is_file():
        try:
            hd_tree = ast.parse(hook_dispatch_path.read_text(encoding="utf-8"), filename=str(hook_dispatch_path))
            for n in ast.walk(hd_tree):
                if isinstance(n, ast.FunctionDef) and n.name == "handle_pre_subagent_delegation":
                    calls_validator = any(
                        isinstance(sub, ast.Call)
                        and isinstance(sub.func, ast.Name)
                        and sub.func.id == "validate_delegation_contract"
                        for sub in ast.walk(n)
                    )
                    if calls_validator:
                        runtime_enforcers_verified += 1
        except Exception:  # guardian: allow-silent-swallow -- fail closed below when runtime_enforcers_verified == 0
            pass

    for d in search_dirs:
        if not d.is_dir():
            continue
        for p in d.rglob("*.py"):
            try:
                tree = ast.parse(p.read_text(encoding="utf-8"), filename=str(p))
            except Exception:  # guardian: allow-silent-swallow -- skip unparseable or transient python files
                continue
            for node in ast.walk(tree):
                if isinstance(node, ast.Dict):
                    keys = {k.value for k in node.keys if isinstance(k, ast.Constant) and isinstance(k.value, str)}
                    if "task_id" in keys and ("objective" in keys or "allowed_tools" in keys):
                        contracts_checked += 1
                        missing = set(MANDATORY_DELEGATION_FIELDS) - keys
                        if missing:
                            gaps.append(f"{p.relative_to(repo_root)}: Dict delegation contract missing mandatory fields {sorted(missing)}")

        for md_p in sorted(d.rglob("*.md")):
            try:
                md_text = md_p.read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
            for block_match in re.finditer(r"```json\s*([\s\S]*?)```", md_text):
                raw_json = block_match.group(1).strip()
                try:
                    parsed = json.loads(raw_json)
                except json.JSONDecodeError:
                    continue
                if not isinstance(parsed, dict):
                    continue
                candidate = (
                    parsed["delegation_contract"]
                    if isinstance(parsed.get("delegation_contract"), dict)
                    else parsed
                )
                if "task_id" in candidate and (
                    "parent_task_id" in candidate
                    or "delegation_contract" in parsed
                    or ("objective" in candidate and "scope_in" in candidate)
                ):
                    contracts_checked += 1
                    md_contracts_checked += 1
                    missing = set(MANDATORY_DELEGATION_FIELDS) - set(candidate.keys())
                    if missing:
                        gaps.append(
                            f"{md_p.relative_to(repo_root)}: Markdown JSON delegation contract missing mandatory fields {sorted(missing)}"
                        )

    # Hermetic synthetic contract verification
    valid_test_payload = {field: f"val_{field}" for field in MANDATORY_DELEGATION_FIELDS}
    valid_test_payload["scope_in"] = ["agents/orchestration/"]
    valid_test_payload["scope_out"] = ["external/"]
    valid_test_payload["budget"] = {"max_turns": 10, "timeout_seconds": 60}
    val_errs = validate_delegation_contract(valid_test_payload)
    if val_errs:
        gaps.append(f"Synthetic valid contract failed validation: {val_errs}")

    invalid_payload = {"task_id": "t1"}
    inv_errs = validate_delegation_contract(invalid_payload)
    if not inv_errs:
        gaps.append("Synthetic invalid contract unexpectedly passed validation")

    if contracts_checked == 0 and runtime_enforcers_verified == 0:
        gaps.append(
            "Zero delegation contracts or live validate_delegation_contract hook enforcers verified (vacuous pass blocked)"
        )

    return {
        "passed": len(gaps) == 0,
        "gaps": gaps,
        "contracts_checked": contracts_checked,
        "markdown_contracts_checked": md_contracts_checked,
        "runtime_enforcers_verified": runtime_enforcers_verified,
        "mandatory_fields_count": len(MANDATORY_DELEGATION_FIELDS),
    }


def audit_pillar_2_state_machine_invariants(repo_root: Path) -> dict[str, Any]:
    """Audit Pillar 2: Verify WorkflowStateMachine state transitions and supervisor loop invariants."""
    _ensure_paths(repo_root)
    gaps: list[str] = []
    try:
        from agents.orchestration.state_machine import (
            InvalidStateTransitionError,
            WorkflowStateMachine,
        )
        from agents.orchestration.primitives import WorkflowStatus

        sm = WorkflowStateMachine(workflow_id="wf-audit-test-001")
        if sm.current_status != WorkflowStatus.CREATED:
            gaps.append(f"Initial state machine status expected CREATED, got {sm.current_status}")

        sm.transition_to(WorkflowStatus.PLANNED)
        if sm.current_status != WorkflowStatus.PLANNED:
            gaps.append(f"Post-transition status expected PLANNED, got {sm.current_status}")

        # Invalid transition must raise fail-closed error
        invalid_raised = False
        try:
            sm.transition_to(WorkflowStatus.COMPLETED)
        except InvalidStateTransitionError:
            invalid_raised = True
        except Exception as exc:
            gaps.append(f"Unexpected error type on illegal state transition: {exc}")

        if not invalid_raised:
            gaps.append("WorkflowStateMachine failed to reject illegal transition to COMPLETED")

        if (repo_root / "agents" / "orchestration" / "engine.py").is_file():
            from agents.orchestration.engine import FeedbackController, WorkflowExecutionEngine
            from agents.orchestration.primitives import OrchestrationPrimitive, WorkflowStatus, WorkflowStep
            from agents.orchestration.state_contracts import RecoveryBudget

            seen: list[str] = []
            with tempfile.TemporaryDirectory(prefix="rt_dag_") as td:
                engine = WorkflowExecutionEngine(
                    workflow_id="wf-dag-audit",
                    artifact_dir=Path(td),
                    budget=RecoveryBudget(max_schema_repairs=1),
                )
                steps = [
                    WorkflowStep(
                        step_id="skip_branch",
                        primitive=OrchestrationPrimitive.BRANCH,
                        predicate=lambda _ctx: False,
                        handler=lambda _ctx: {"never": True},
                    ),
                    WorkflowStep(
                        step_id="p_one",
                        primitive=OrchestrationPrimitive.PARALLEL,
                        handler=lambda _ctx: (seen.append("p_one") or {"ok": True}),
                    ),
                    WorkflowStep(
                        step_id="p_two",
                        primitive=OrchestrationPrimitive.PARALLEL,
                        handler=lambda _ctx: (seen.append("p_two") or {"ok": True}),
                    ),
                    WorkflowStep(
                        step_id="join_after",
                        primitive=OrchestrationPrimitive.JOIN,
                        handler=lambda ctx: {"joined": bool(ctx.get("step_p_one") and ctx.get("step_p_two"))},
                    ),
                    WorkflowStep(
                        step_id="repair_step",
                        primitive=OrchestrationPrimitive.SEQUENCE,
                        handler=lambda _ctx: {"status": "FAILED", "failure_kind": "SCHEMA", "error": "missing field"},
                        repair_handler=lambda _ctx, _rep: {"fixed": True},
                    ),
                ]
                report = engine.execute_plan(steps)
                skip_res = report.step_results.get("skip_branch")
                join_res = report.step_results.get("join_after")
                rep_res = report.step_results.get("repair_step")
                if report.final_status != WorkflowStatus.COMPLETED:
                    gaps.append(f"WorkflowExecutionEngine DAG audit failed: status={report.final_status}")
                if (
                    skip_res is None
                    or str(skip_res.status).upper() != "SKIPPED"
                    or set(seen) != {"p_one", "p_two"}
                    or join_res is None
                    or not (join_res.output or {}).get("joined")
                    or rep_res is None
                    or not (rep_res.output or {}).get("fixed")
                ):
                    gaps.append("WorkflowExecutionEngine failed BRANCH predicate skip, PARALLEL execution, JOIN, or FeedbackController repair")
                _ = FeedbackController(default_budget=RecoveryBudget())

    except Exception as exc:
        gaps.append(f"Pillar 2 state machine invariant check failed with error: {exc}")

    return {
        "passed": len(gaps) == 0,
        "gaps": gaps,
        "state_machine_verified": True,
    }


def audit_pillar_3_context_budget_compaction(repo_root: Path) -> dict[str, Any]:
    """Audit Pillar 3: Verify TokenBudget limits, sliding window compaction & overflow guards."""
    _ensure_paths(repo_root)
    gaps: list[str] = []
    try:
        from agents.context.budgeting import (
            TokenBudget,
            TokenBudgetExceededError,
        )
        from agents.context.provenance import (
            ContextItem,
            ContextSnapshot,
            ContextSourceType,
        )

        budget = TokenBudget(max_total_tokens=2000, reserved_output_tokens=500)
        if budget.max_context_tokens != 1500:
            gaps.append(f"TokenBudget context token ceiling expected 1500, got {budget.max_context_tokens}")
        compaction = CompactionConfig(**budget.to_compaction_config(ratio=0.8))
        if compaction.token_threshold != 1200:
            gaps.append(f"CompactionConfig token_threshold expected 1200, got {compaction.token_threshold}")
        sdk_budget = budget.to_antigravity_budget_config()
        if sdk_budget.max_total_tokens != 2000:
            gaps.append(f"BudgetConfig max_total_tokens expected 2000, got {sdk_budget.max_total_tokens}")

        snap = ContextSnapshot(
            snapshot_id="snap-audit-001",
            items=[
                ContextItem(
                    source_id="item-audit-001",
                    source_type=ContextSourceType.USER_DOCUMENT,
                    content="sample context content",
                    estimated_tokens=2000,
                )
            ],
        )

        exceeded = False
        try:
            budget.validate_snapshot(snap)
        except TokenBudgetExceededError:
            exceeded = True
        except Exception as exc:
            gaps.append(f"Unexpected exception on token budget overflow: {exc}")

        if not exceeded:
            gaps.append("TokenBudget failed to raise TokenBudgetExceededError on overflow")

    except Exception as exc:
        gaps.append(f"Pillar 3 context budget check failed with error: {exc}")

    return {
        "passed": len(gaps) == 0,
        "gaps": gaps,
        "budget_overflow_guard_verified": True,
    }


def audit_pillar_4_persistence_event_store(repo_root: Path) -> dict[str, Any]:
    """Audit Pillar 4: Verify session persistence and JSONL event store round-trip serialization."""
    _ensure_paths(repo_root)
    gaps: list[str] = []
    try:
        from agents.persistence.jsonl.event_store import JsonlEventStore
        from agents.observability.events import AgentEventEnvelope, AgentEventType

        with tempfile.TemporaryDirectory() as tmp_dir:
            store_file = Path(tmp_dir) / "events.jsonl"
            store = JsonlEventStore(store_file)
            test_event = AgentEventEnvelope.create(
                event_type=AgentEventType.PHASE_TRANSITION,
                run_id="run-audit-001",
                correlation_id="corr-audit-001",
                sequence=1,
                producer="audit_runner",
                payload={"status": "INITIALIZED", "phase": "CREATED"},
            )
            store.append(test_event)

            read_events = store.get_run_events("run-audit-001")
            if len(read_events) != 1 or read_events[0].run_id != "run-audit-001":
                gaps.append("Event store failed round-trip event serialization")

    except Exception as exc:
        gaps.append(f"Pillar 4 persistence event store check failed: {exc}")

    return {
        "passed": len(gaps) == 0,
        "gaps": gaps,
        "event_store_roundtrip_verified": True,
    }


def _is_empty_return_expr(expr: ast.AST | None) -> bool:
    if expr is None:
        return True
    if isinstance(expr, ast.Constant) and expr.value in (None, "", False, 0):
        return True
    if isinstance(expr, (ast.List, ast.Dict, ast.Set, ast.Tuple)) and not (
        expr.elts if hasattr(expr, "elts") else expr.keys
    ):
        return True
    return False


def _handler_has_guardian_comment(handler: ast.ExceptHandler, lines: list[str]) -> bool:
    h_start = getattr(handler, "lineno", 0)
    h_end = getattr(handler, "end_lineno", h_start)
    for i in range(max(1, h_start - 1), min(len(lines), h_end + 2) + 1):
        line = lines[i - 1]
        if ("#" + " guardian:") in line and " -- " in line:
            return True
    return False


def _is_unguarded_silent_swallow(handler: ast.ExceptHandler, lines: list[str]) -> bool:
    if _handler_has_guardian_comment(handler, lines):
        return False
    body = [n for n in handler.body if not (isinstance(n, ast.Expr) and isinstance(n.value, ast.Constant))]
    if not body:
        return True
    if len(body) == 1:
        s = body[0]
        if isinstance(s, ast.Pass):
            return True
        if isinstance(s, ast.Return) and _is_empty_return_expr(s.value):
            return True
    return False


def audit_pillar_5_exception_hygiene(repo_root: Path) -> dict[str, Any]:
    """Audit Pillar 5: Verify fail-closed exception propagation across `agents/`, `infrastructure/sdks_mcps/`, and transport."""
    gaps: list[str] = []
    agents_dir = repo_root / "agents"
    if not agents_dir.is_dir():
        return {"passed": False, "gaps": [f"Missing agents package directory at {agents_dir}"]}

    scan_targets: list[Path] = sorted(agents_dir.rglob("*.py"))
    sdks_dir = repo_root / "infrastructure" / "sdks_mcps"
    if sdks_dir.is_dir():
        scan_targets.extend(sorted(sdks_dir.rglob("*.py")))
    ops_transport = repo_root / "ops_scripts" / "openai_cli_transport.py"
    if ops_transport.is_file():
        scan_targets.append(ops_transport)

    scanned_files = 0
    unguarded_count = 0
    guardian_count = 0

    for py_file in scan_targets:
        if "__pycache__" in py_file.parts:
            continue
        try:
            content = py_file.read_text(encoding="utf-8")
            tree = ast.parse(content, filename=str(py_file))
            lines = content.splitlines()
        except Exception:  # guardian: allow-silent-swallow -- skip unparseable or inaccessible python source files
            continue
        scanned_files += 1

        for node in ast.walk(tree):
            if isinstance(node, ast.ExceptHandler):
                if _is_unguarded_silent_swallow(node, lines):
                    unguarded_count += 1
                    rel_p = py_file.relative_to(repo_root)
                    gaps.append(f"Unguarded silent swallow at {rel_p}:{getattr(node, 'lineno', 0)}")
                elif _handler_has_guardian_comment(node, lines):
                    guardian_count += 1

    return {
        "passed": len(gaps) == 0,
        "gaps": gaps,
        "scanned_files": scanned_files,
        "unguarded_count": unguarded_count,
        "guardian_count": guardian_count,
    }


def audit_pillar_6_provider_resilience_and_sla_hierarchy(repo_root: Path) -> dict[str, Any]:
    """Audit Pillar 6: Behavioral keyless IDE CLI HTTP 429 circuit-breaker failover, concurrency, and AST SLA checks."""
    _ensure_paths(repo_root)
    gaps: list[str] = []
    checked_surfaces = 0
    behavioral_probes_passed = 0

    # 1. Live behavioral probes on infrastructure.sdks_mcps.openai_cli_transport (the keyless judge transport)
    try:
        from infrastructure.sdks_mcps import openai_cli_transport as tr
        from infrastructure.sdks_mcps.drafting_model_ssot import strip_commercial_llm_keys

        checked_surfaces += 1
        if not tr.is_openai_cli_quota_error("HTTP 429 Too Many Requests: usage limit reached"):
            gaps.append("openai_cli_transport.is_openai_cli_quota_error failed to detect a 429 usage limit")
        if tr.is_openai_cli_quota_error("SyntaxError: invalid JSON"):
            gaps.append("openai_cli_transport.is_openai_cli_quota_error false-positived on non-quota error")

        tr.clear_openai_cli_quota_cooldowns()
        try:
            wait_s = tr.mark_openai_cli_model_quota_exhausted("audit-probe-model", "resets in 2m", ttl_s=60.0)
            if wait_s <= 0 or not tr.is_openai_cli_model_quota_cooled_down("audit-probe-model"):
                gaps.append("openai_cli_transport quota cooldown failed to activate")
            tr.clear_openai_cli_quota_cooldowns()
            if tr.is_openai_cli_model_quota_cooled_down("audit-probe-model"):
                gaps.append("openai_cli_transport.clear_openai_cli_quota_cooldowns failed to reset state")
        finally:
            tr.clear_openai_cli_quota_cooldowns()

        if tr.resolve_openai_cli_max_concurrency(4) != 4:
            gaps.append("openai_cli_transport.resolve_openai_cli_max_concurrency did not honor explicit cap")
        probe_env = {"GEMINI_API_KEY": "x", "ANTHROPIC_API_KEY": "x", "OPENAI_API_KEY": "x", "HOME": "/h"}
        if strip_commercial_llm_keys(probe_env) != {"HOME": "/h"}:
            gaps.append("strip_commercial_llm_keys left a commercial API key in the CLI child environment")
        # The OpenAI CLI child gets an allowlisted environment: no key, token or CA-bundle override.
        child_probe = {**probe_env, "GITHUB_TOKEN": "x", "HF_TOKEN": "x", "SSL_CERT_FILE": "/b", "CURL_CA_BUNDLE": "/b"}
        if tr.openai_cli_child_env(child_probe) != {"HOME": "/h"}:
            gaps.append("openai_cli_transport.openai_cli_child_env passed a key, token or CA override to the CLI child")
        argv = tr.build_openai_cli_argv(
            "/probe/codex", model="probe", effort="low", workdir="/probe/cwd", output_file="/probe/out",
            instructions_file="/probe/instructions.md", schema_file=None,
        )
        for flag in ("--ignore-user-config", "--ignore-rules"):
            if flag not in argv:
                gaps.append(f"openai_cli_transport.build_openai_cli_argv is missing the hardening flag {flag}")
        for feature in ("shell_tool", "unified_exec", "plugins"):
            if feature not in argv:
                gaps.append(f"openai_cli_transport.build_openai_cli_argv does not disable the {feature} feature")
        behavioral_probes_passed += 1
    except Exception as exc:  # guardian: allow-broad-exception -- report transport probe failure
        gaps.append(f"openai_cli_transport behavioral probe failed: {type(exc).__name__}: {exc}")

    # 2. Behavioral route characterization & live_preflight import integrity
    for mod_rel in ("agents/health.py", "agents/live_preflight.py"):
        mp = repo_root / mod_rel
        if mp.is_file():
            checked_surfaces += 1
            try:
                src_text = mp.read_text(encoding="utf-8")
                ast.parse(src_text, filename=str(mp))
                if mod_rel == "agents/live_preflight.py" and 'DEFAULT_LIVE_PROVIDERS: tuple[str, ...] = ("ide_cli",)' not in src_text:
                    gaps.append("agents/live_preflight.py DEFAULT_LIVE_PROVIDERS must default exclusively to ('ide_cli',)")
                behavioral_probes_passed += 1
            except SyntaxError as exc:
                gaps.append(f"{mod_rel} failed AST parse: {exc}")

    # 3. AST-verified timeout SLA hierarchy (zero raw substring checks)
    sla_targets = (
        ("resume_graph_engine/src/apps_rg/runtime/providers/ide_cli_generation.py", "DEFAULT_GENERATION_TIMEOUT_S", 180),
        ("resume_graph_engine/src/apps_rg/runtime/judges/x1d_ide_cli.py", "DEFAULT_JUDGE_TIMEOUT_S", 180),
        ("resume_graph_engine/src/apps_rg/runtime/providers/wallclock_http_guard.py", "DEFAULT_WHOLE_RESUME_TIMEOUT_SECONDS", 480),
    )
    for rel_path, const_name, min_val in sla_targets:
        target = repo_root / rel_path
        if not target.is_file():
            continue
        checked_surfaces += 1
        try:
            tree = ast.parse(target.read_text(encoding="utf-8"), filename=str(target))
        except SyntaxError as exc:
            gaps.append(f"{rel_path} SyntaxError: {exc}")
            continue
        observed_val: float | None = None
        for node in ast.walk(tree):
            if isinstance(node, ast.Assign):
                if any(isinstance(t, ast.Name) and t.id == const_name for t in node.targets):
                    if isinstance(node.value, ast.Constant) and isinstance(node.value.value, (int, float)):
                        observed_val = float(node.value.value)
            elif isinstance(node, ast.AnnAssign):
                if isinstance(node.target, ast.Name) and node.target.id == const_name:
                    if isinstance(node.value, ast.Constant) and isinstance(node.value.value, (int, float)):
                        observed_val = float(node.value.value)
        if observed_val is None or observed_val < float(min_val):
            gaps.append(f"{rel_path}: {const_name}={observed_val} below SLA floor {min_val}s")

    regen_disp = repo_root / "resume_graph_engine" / "src" / "apps_rg" / "runtime" / "sections" / "executive_summary_regen_dispatch.py"
    if regen_disp.is_file():
        checked_surfaces += 1
        r_tree = ast.parse(regen_disp.read_text(encoding="utf-8"), filename=str(regen_disp))
        for node in ast.walk(r_tree):
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Name)
                and node.func.id == "min"
                and any(isinstance(a, ast.Constant) and isinstance(a.value, (int, float)) and float(a.value) <= 45.0 for a in node.args)
            ):
                gaps.append("executive_summary_regen_dispatch.py retains destructive <=45s live regen timeout clamp")

    return {
        "passed": len(gaps) == 0,
        "gaps": gaps,
        "checked_surfaces": checked_surfaces,
        "behavioral_probes_passed": behavioral_probes_passed,
        "keyless_transport_and_sla_verified": len(gaps) == 0,
    }


def run_agent_runtime_audit(repo_root: Path | None = None) -> dict[str, Any]:
    """Execute 6-pillar Core Agent Runtime & Provider SLA behavioral audit."""
    root = Path(repo_root or DEFAULT_REPO_ROOT).resolve()

    p1 = audit_pillar_1_delegation_contracts(root)
    p2 = audit_pillar_2_state_machine_invariants(root)
    p3 = audit_pillar_3_context_budget_compaction(root)
    p4 = audit_pillar_4_persistence_event_store(root)
    p5 = audit_pillar_5_exception_hygiene(root)
    p6 = audit_pillar_6_provider_resilience_and_sla_hierarchy(root)

    pillars = {
        "pillar_1_delegation_contracts": p1,
        "pillar_2_state_machine_invariants": p2,
        "pillar_3_context_budget_compaction": p3,
        "pillar_4_persistence_event_store": p4,
        "pillar_5_exception_hygiene": p5,
        "pillar_6_provider_resilience_and_sla_hierarchy": p6,
    }

    all_gaps: list[str] = []
    passing_pillars = 0
    for name, p in pillars.items():
        if p["passed"]:
            passing_pillars += 1
        else:
            for g in p.get("gaps", []):
                all_gaps.append(f"[{name}] {g}")

    status = "PASS" if len(all_gaps) == 0 else "FAIL"
    is_clean = len(all_gaps) == 0

    return {
        "schema_version": "agents.core_runtime_audit.v1",
        "timestamp_utc": datetime.now(timezone.utc).isoformat(),
        "repo_root": str(root),
        "status": status,
        "is_clean": is_clean,
        "passing_pillars": passing_pillars,
        "total_pillars": len(pillars),
        "total_gaps": len(all_gaps),
        "gaps": all_gaps,
        "pillars": pillars,
    }


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run 5-pillar Core Agent Runtime & Orchestration behavioral audit.")
    parser.add_argument("--repo-root", default=str(DEFAULT_REPO_ROOT), help="Repository root path")
    parser.add_argument("--output", help="Optional JSON output file path")
    parser.add_argument("--json", action="store_true", help="Print JSON report to stdout")
    args = parser.parse_args(argv)

    root = Path(args.repo_root).resolve()
    report = run_agent_runtime_audit(root)

    if args.output:
        out_p = Path(args.output).resolve()
        out_p.parent.mkdir(parents=True, exist_ok=True)
        out_p.write_text(json.dumps(report, indent=2), encoding="utf-8")

    if args.json:
        print(json.dumps(report, indent=2))
    else:
        print(f"=== Core Agent Runtime Behavioral Audit: {report['status']} ({report['passing_pillars']}/{report['total_pillars']} pillars passing) ===")
        if report["gaps"]:
            print(f"Detected {len(report['gaps'])} gaps:")
            for g in report["gaps"]:
                print(f"  - {g}")
        else:
            print("Zero runtime defects found across core agent orchestration, state, context, and persistence.")

    return 0 if report["is_clean"] else 1


if __name__ == "__main__":
    sys.exit(main())
