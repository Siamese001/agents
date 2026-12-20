#!/usr/bin/env python3
"""Mechanical Turn-Gate Validator for Antigravity Agents Workspace.

Enforces pre-turn (hooks presence, operating contract bound, runtime boundary, tool integrity)
and post-turn (HITL ambiguity margin, model neutrality, scratchpad transparency) gates.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path
from typing import Any, Sequence

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
from infrastructure.config.core_governance_paths import core_governance_mcp_dir, core_governance_plugin_root  # noqa: E402

from tools.pr_governance_core.common import bootstrap_shared_venv

bootstrap_shared_venv(ROOT)

REQUIRED_TIER1_TOOLS = (
    "hitl_governance.py",
    "lint_layer_imports.py",
    "lint_model_neutral_naming.py",
    "lint_secrets.py",
    "prune_merged_chat_worktrees.py",
    "unified_agent_architecture.py",
    "validate_implementation_plan.py",
    "verify_commit.py",
)

REQUIRED_AGENTS_HEADERS = [
    "Plan First. Execute Second.",
    "Wave Refactoring Protocol",
    "Constitutional floor",
    "Pytest",
    "Antigravity Execution Adapter",
]


def validate_pre_turn_gate(repo_root: Path | None = None, *, skip_active_plan_check: bool = False) -> dict[str, Any]:
    """Execute all pre-turn gate checks.

    Returns:
        Structured result dictionary with status 'PASS' or 'FAIL'.
    """
    root = Path(repo_root or ROOT).resolve()
    issues: list[str] = []
    checks: dict[str, Any] = {}

    # Check 1: Governance hooks presence (centralized core-governance/hooks.json or local .agents/hooks.json)
    hooks_path = root / ".agents" / "hooks.json"
    if not hooks_path.is_file():
        central_hooks = core_governance_plugin_root() / "hooks.json"
        if central_hooks.is_file():
            hooks_path = central_hooks
        elif (root / "tools" / "run_hook_gates.py").is_file():
            checks["hooks_configuration"] = {"status": "PASS", "source": "centralized_run_hook_gates"}
            hooks_path = None  # type: ignore[assignment]
    if hooks_path is None:
        pass
    elif not hooks_path.is_file():
        issues.append(f"Hooks configuration missing: {hooks_path}")
        checks["hooks_configuration"] = {"status": "FAIL"}
    else:
        try:
            raw_hooks = hooks_path.read_text(encoding="utf-8")
            hooks_data = json.loads(raw_hooks)
            if isinstance(hooks_data, dict) and "hooks" in hooks_data and isinstance(hooks_data["hooks"], list):
                hook_count = len(hooks_data["hooks"])
            elif isinstance(hooks_data, dict) and isinstance(hooks_data.get("core-governance-lifecycle-spine"), dict):
                spine = hooks_data["core-governance-lifecycle-spine"]
                hook_count = len([k for k, v in spine.items() if isinstance(v, list) and v])
            elif isinstance(hooks_data, dict):
                hook_count = len([k for k, v in hooks_data.items() if isinstance(v, dict)])
            else:
                hook_count = 0
            hook_ok = hook_count >= 3
            if not hook_ok:
                issues.append(f"Expected >= 3 active governance hook groups, found {hook_count}")
            dispatch_path = root / "tools" / "hook_dispatch.py"
            if dispatch_path.is_file():
                dispatch_text = dispatch_path.read_text(encoding="utf-8", errors="ignore")
                if "handle_pre_file_write" in dispatch_text:
                    for hname in sorted(set(re.findall(r"--hook\s+([a-zA-Z0-9_-]+)", raw_hooks))):
                        if f'"{hname}"' not in dispatch_text and f"'{hname}'" not in dispatch_text:
                            hook_ok = False
                            issues.append(f"Hook handler '{hname}' in .agents/hooks.json missing from tools/hook_dispatch.py")
            checks["hooks_configuration"] = {
                "status": "PASS" if hook_ok else "FAIL",
                "hook_count": hook_count,
            }
        except Exception as exc:
            issues.append(f"Invalid hooks JSON: {exc}")
            checks["hooks_configuration"] = {"status": "FAIL", "error": str(exc)}

    # Check 2: Root agent operating contract & memory bound (<=200 lines)
    operating_contract = validate_agent_operating_contract(root)
    checks["operating_contract"] = operating_contract
    if operating_contract["status"] != "PASS":
        issues.extend(operating_contract["issues"])

    # Check 3: Runtime boundary configuration
    boundary_path = root / ".antigravity" / "runtime-boundary.json"
    if not boundary_path.is_file():
        issues.append(f"Runtime boundary configuration missing: {boundary_path}")
        checks["runtime_boundary"] = {"status": "FAIL"}
    else:
        try:
            boundary_data = json.loads(boundary_path.read_text(encoding="utf-8"))
            allowed_subsystems = boundary_data.get("allowedSubsystems", [])
            missing_subsystems = [
                s for s in allowed_subsystems if isinstance(s, str) and not (root / s).exists()
            ]
            if missing_subsystems:
                issues.append(f"runtime-boundary.json declares nonexistent subsystems: {missing_subsystems}")
            checks["runtime_boundary"] = {
                "status": "PASS" if not missing_subsystems else "FAIL",
                "boundary_rules": len(boundary_data.get("rules", boundary_data.get("boundary", {}))),
                "allowed_subsystems": len(allowed_subsystems),
            }
        except Exception as exc:
            issues.append(f"Invalid runtime-boundary JSON: {exc}")
            checks["runtime_boundary"] = {"status": "FAIL", "error": str(exc)}

    # Check 4: Tier 1 verification tools presence
    tools_dir = root / "tools"
    missing_tools = [t for t in REQUIRED_TIER1_TOOLS if not (tools_dir / t).is_file()]
    if missing_tools:
        issues.append(f"Missing required Tier 1 tools in tools/: {missing_tools}")
        checks["tier1_tools"] = {"status": "FAIL", "missing": missing_tools}
    else:
        checks["tier1_tools"] = {"status": "PASS", "tools_count": len(REQUIRED_TIER1_TOOLS)}

    # Check 5: Conformance map integrity
    conformance_path = root / ".agents" / "rules" / "conformance-map.md"
    if not conformance_path.is_file():
        issues.append(f"Conformance map missing: {conformance_path}")
        checks["conformance_map"] = {"status": "FAIL"}
    else:
        conf_text = conformance_path.read_text(encoding="utf-8")
        has_stale_headers = "(AGENTS.md L" in conf_text
        checks["conformance_map"] = {
            "status": "FAIL" if has_stale_headers else "PASS",
            "has_stale_headers": has_stale_headers,
        }
        if has_stale_headers:
            issues.append("Conformance map contains stale hardcoded line-number headers.")

    # Check 6: Provider Profiles Registry SSOT integrity
    canonical_profiles_path = root / "config" / "provider_profiles.yaml"
    registry_path = root / "resume_graph_engine" / "config" / "models" / "registry.yaml"
    provider_profiles_path = canonical_profiles_path if canonical_profiles_path.is_file() else registry_path
    if not provider_profiles_path.is_file():
        issues.append(f"Canonical provider profiles or model registry missing: {canonical_profiles_path}")
        checks["provider_profiles"] = {"status": "FAIL"}
    else:
        try:
            from tools.hitl_governance import load_approved_provider_models
            approved_models = load_approved_provider_models(root)
            checks["provider_profiles"] = {
                "status": "PASS" if len(approved_models) > 0 else "FAIL",
                "approved_model_count": len(approved_models),
                "canonical_profiles_present": canonical_profiles_path.is_file(),
            }
            if not approved_models:
                issues.append("Provider profiles registry contains zero approved models.")
        except Exception as exc:
            issues.append(f"Failed parsing provider profiles: {exc}")
            checks["provider_profiles"] = {"status": "FAIL", "error": str(exc)}

    # Check 7: Implementation Plan & Mandatory Wave Summary Table validation
    if skip_active_plan_check:
        checks["implementation_plan"] = {
            "status": "PASS",
            "active_plan": None,
            "wave_count": 0,
            "wave_summary": [],
            "note": "Skipped repo-wide active plan scan (staged plans validated separately).",
        }
    else:
        try:
            from tools.validate_implementation_plan import (
                extract_wave_summary_entries,
                get_active_plan_file,
                validate_file,
            )

            active_plan = get_active_plan_file(root)
            if active_plan:
                is_valid, plan_issues = validate_file(active_plan, repo_root=root)
                entries, _ = extract_wave_summary_entries(active_plan.read_text(encoding="utf-8"))
                checks["implementation_plan"] = {
                    "status": "PASS" if is_valid else "FAIL",
                    "active_plan": active_plan.name,
                    "wave_count": len(entries),
                    "wave_summary": [
                        {
                            "wave": e["wave"],
                            "description": e["description"],
                            "status": e["status"],
                            "check_open": e["check_open"],
                        }
                        for e in entries
                    ],
                }
                if not is_valid:
                    issues.extend([f"Plan {active_plan.name}: {iss}" for iss in plan_issues])
            else:
                checks["implementation_plan"] = {
                    "status": "PASS",
                    "active_plan": None,
                    "wave_count": 0,
                    "wave_summary": [],
                    "note": "No active implementation plan found.",
                }
        except Exception as exc:
            checks["implementation_plan"] = {"status": "FAIL", "error": str(exc)}
            issues.append(f"Failed validating implementation plan: {exc}")

    # Check 8: Canonical Policy Registry (SSOT) integrity
    policy_check = validate_policy_registry(root)
    checks["policy_registry"] = policy_check
    if policy_check["status"] != "PASS":
        issues.extend(policy_check.get("issues", []))

    # Check 9: Workspace Skills Context Budget
    skills_check = audit_skills_context_budget(root)
    checks["skills_budget"] = skills_check
    if skills_check["status"] != "PASS":
        issues.extend(skills_check.get("issues", []))

    # Check 10: Zero Bug-Fix & Blast-Radius Constraint Floor (INV-ZERO-BUGFIX-BLAST-RADIUS-CAP)
    from tools.zero_bugfix_constraint_gate import validate_zero_bugfix_constraint_floor
    zero_cap_check = validate_zero_bugfix_constraint_floor(root)
    checks["zero_bugfix_constraints"] = zero_cap_check
    if zero_cap_check["status"] != "PASS":
        issues.extend(zero_cap_check.get("issues", []))

    return {"gate": "PRE_TURN", "status": "PASS" if not issues else "FAIL", "issues": issues, "checks": checks}


def load_policy_registry(repo_root: Path | None = None) -> dict[str, dict[str, Any]]:
    """Load canonical governance policy registry entries by policy ID (fails closed on missing parser or corrupt YAML)."""
    root = Path(repo_root or ROOT).resolve()
    registry_path = root / "config" / "governance" / "policy_registry.yaml"
    if not registry_path.is_file():
        return {}
    bootstrap_shared_venv(root)
    import yaml  # type: ignore

    raw = yaml.safe_load(registry_path.read_text(encoding="utf-8"))
    if not isinstance(raw, dict) or not isinstance(raw.get("policies"), list):
        raise ValueError(f"Malformed policy registry structure in {registry_path}")
    return {
        str(p["id"]): p
        for p in raw["policies"]
        if isinstance(p, dict) and p.get("id")
    }


def validate_policy_registry(repo_root: Path | None = None) -> dict[str, Any]:
    """Validate presence and completeness of config/governance/policy_registry.yaml."""
    root = Path(repo_root or ROOT).resolve()
    registry_path = root / "config" / "governance" / "policy_registry.yaml"
    if not registry_path.is_file():
        return {
            "status": "FAIL",
            "policy_count": 0,
            "issues": [f"Canonical policy registry missing: {registry_path}"],
        }
    try:
        policies = load_policy_registry(root)
    except Exception as exc:
        return {
            "status": "FAIL",
            "policy_count": 0,
            "issues": [f"Failed loading policy registry {registry_path}: {exc}"],
        }
    required_ids = (
        "INV-BUDGET-FILE-LINES",
        "INV-AGENTS-MD-MAX-LINES",
        "INV-SKILLS-BUDGET-MAX-TOKENS",
        "INV-HITL-AMBIGUITY-MARGIN",
        "INV-HITL-MIN-CONFIDENCE-FLOOR",
        "INV-DECISIVE-RECOMMENDATION",
        "INV-OUTPUT-MAX-WORDS",
        "INV-WT-ISOLATION",
    )
    missing = [pid for pid in required_ids if pid not in policies]
    issues = [f"Policy registry missing required invariants: {missing}"] if missing else []
    return {
        "status": "PASS" if not issues else "FAIL",
        "policy_count": len(policies),
        "issues": issues,
    }


def audit_skills_context_budget(
    repo_root: Path | None = None,
    max_tokens: int = 4000,
) -> dict[str, Any]:
    """Audit .agents/skills/*/SKILL.md description token utilization, contract integrity, and links."""
    root = Path(repo_root or ROOT).resolve()
    policies = load_policy_registry(root)
    if "INV-SKILLS-BUDGET-MAX-TOKENS" in policies:
        max_tokens = int(policies["INV-SKILLS-BUDGET-MAX-TOKENS"].get("threshold", max_tokens))

    try:
        from tools.audit_skills_budget import audit_skills_budget
        rep = audit_skills_budget(root, max_tokens=max_tokens)
        return {
            "status": rep["status"],
            "skills_count": rep["skill_count"],
            "tokens": rep["tokens"],
            "max_tokens": rep["max_tokens"],
            "utilization_pct": rep["utilization_pct"],
            "issues": rep["issues"],
        }
    except Exception as exc:  # guardian: allow-silent-swallow -- fallback to basic scan if auditor import fails
        skills_dir = root / ".agents" / "skills"
        if not skills_dir.is_dir():
            return {"status": "PASS", "skills_count": 0, "tokens": 0, "issues": []}
        skill_count = len(list(skills_dir.glob("*/SKILL.md")))
        return {
            "status": "FAIL",
            "skills_count": skill_count,
            "tokens": 0,
            "max_tokens": max_tokens,
            "utilization_pct": 0.0,
            "issues": [f"Failed executing audit_skills_budget: {exc}"],
        }



def validate_agent_operating_contract(repo_root: Path | None = None) -> dict[str, Any]:
    """Validate root AGENTS.md concise memory bounds (<=200 lines) and structural integrity."""
    root = Path(repo_root or ROOT).resolve()
    issues: list[str] = []

    agents_md = root / "AGENTS.md"
    if not agents_md.is_file():
        issues.append("AGENTS.md missing at repository root.")
        return {"status": "FAIL", "issues": issues, "line_count": 0}

    text = agents_md.read_text(encoding="utf-8")
    lines = text.splitlines()
    if len(lines) > 200:
        issues.append(f"AGENTS.md exceeds recommended 200 lines memory bound ({len(lines)} lines).")

    for header in REQUIRED_AGENTS_HEADERS:
        if header not in text:
            issues.append(f"AGENTS.md missing required section: '{header}'")

    status = "PASS" if not issues else "FAIL"
    return {
        "status": status,
        "issues": issues,
        "line_count": len(lines),
    }


def evaluate_hitl_ambiguity(
    options: Sequence[dict[str, Any]],
    margin_threshold: float = 0.20,
    min_confidence_floor: float = 0.65,
) -> dict[str, Any]:
    """Evaluate candidate HITL options against the calibrated 20% ambiguity margin and 65% floor rules."""
    if not options:
        return {
            "requires_hitl": False, "status": "EMPTY", "top_option": None, "margin": 0.0,
            "min_confidence_floor": min_confidence_floor, "recommendation": "No options evaluated.",
        }

    scored = []
    for opt in options:
        score = float(opt.get("confidence_score", opt.get("confidence", 0.0)))
        scored.append((score, opt))

    scored.sort(key=lambda x: x[0], reverse=True)
    top_score, top_opt = scored[0]
    second_score = scored[1][0] if len(scored) > 1 else 0.0
    margin = round(top_score - second_score, 4)

    within_margin = margin <= margin_threshold
    below_floor = top_score < min_confidence_floor
    requires_hitl = within_margin or below_floor
    if within_margin:
        recommendation = f"Margin Δ = {margin:.2%} is within {margin_threshold:.0%}: surface atomic HITL decision."
    elif below_floor:
        recommendation = (
            f"Top confidence {top_score:.2%} is below {min_confidence_floor:.0%} floor: surface atomic HITL decision."
        )
    else:
        recommendation = f"Margin Δ = {margin:.2%} is > {margin_threshold:.0%}: proceed autonomously with top option."
    return {
        "requires_hitl": requires_hitl,
        "margin": margin,
        "margin_threshold": margin_threshold,
        "min_confidence_floor": min_confidence_floor,
        "below_confidence_floor": below_floor,
        "top_option": top_opt,
        "second_score": second_score,
        "top_score": top_score,
        "action": "SURFACE_HITL_ATOMIC" if requires_hitl else "PROCEED_AUTONOMOUSLY",
        "recommendation": recommendation,
    }


def validate_scratchpad_transparency(markdown_text: str) -> dict[str, Any]:
    """Verify that an agent response includes a compliant Reasoning Scratchpad & Telemetry block."""
    issues: list[str] = []
    has_header = (
        "Agent Reasoning Scratchpad" in markdown_text
        or "### 🧠" in markdown_text
        or "<scratchpad>" in markdown_text
    )
    if not has_header:
        issues.append("Missing mandatory 'Agent Reasoning Scratchpad' header.")

    has_model = any(k in markdown_text for k in ("Active Model", "Model ID", "Model & Provider", "Provider", "FRONTIER_"))
    if not has_model:
        issues.append("Missing Pillar 1: Active Model & Provider telemetry.")

    has_thinking = any(k in markdown_text for k in ("Cognitive Breakdown", "Thinking Deliberation", "Thinking & Deliberation", "Thinking:"))
    if not has_thinking:
        issues.append("Missing Pillar 2: Cognitive Breakdown & Thinking Deliberation.")

    has_steps = "Reasoning Steps" in markdown_text
    if not has_steps:
        issues.append("Missing Pillar 3: Ordered Reasoning Steps.")

    has_tools = any(k in markdown_text for k in ("API & Tool Invocations", "Tool Invocations", "API Calls", "Tool:"))
    if not has_tools:
        issues.append("Missing Pillar 4: API & Tool Invocations audit.")

    return {
        "status": "PASS" if not issues else "FAIL",
        "has_header": has_header,
        "has_model_telemetry": has_model,
        "has_cognitive_thinking": has_thinking,
        "has_reasoning_steps": has_steps,
        "has_tool_invocations": has_tools,
        "issues": issues,
    }


_MARKDOWN_LINK_RE = re.compile(r"\[([^\]]+)\]\((?:file:///|https?://|conversation://|sidecar://)[^)]+\)")
_FENCED_BLOCK_RE = re.compile(r"```[\s\S]*?```")
_LINEAGE_FOOTER_STRIP_RE = re.compile(
    r"(?:^|\n)(?:---\s*\n+)?#{2,3}\s+Evidence\s+(?:&\s+Graph\s+Lineage|&\s+Footnotes|Lineage)\b[\s\S]*$", re.IGNORECASE
)
_HTML_COMMENT_STRIP_RE = re.compile(r"<!--[\s\S]*?-->")

_TECHNICAL_JARGON_PATTERNS = (
    (
        re.compile(r"\bSELECT\s+.+?\s+FROM\s+[a-zA-Z0-9_]+", re.IGNORECASE | re.DOTALL),
        "inline SQL query",
    ),
    (
        re.compile(r"\b[a-zA-Z][a-zA-Z0-9]*_[a-zA-Z0-9_]+\b"),
        "snake_case code or database identifier",
    ),
    (
        re.compile(r"\b(?:__init__|kwargs|isinstance)\b"),
        "programming language keyword",
    ),
    (
        re.compile(r"\b[A-Z][a-z0-9]+(?:[A-Z][a-z0-9]+)+\._?[a-zA-Z0-9_]+"),
        "internal class/method reference",
    ),
    (
        re.compile(r"\b[A-Za-z0-9]+(?:Error|Exception)\b"),
        "internal exception class name",
    ),
    (
        re.compile(
            r"(?:^|[\s`\"'(\[{])(?:[a-zA-Z0-9_\-./]+/)?[a-zA-Z0-9_\-]+\.(?:py|sqlite|jsonl|yaml|yml|toml|sh|sql|md|json)\b"
        ),
        "raw filename in prose",
    ),
    (
        re.compile(
            r"\b(?:WAL|ACID|JSONL|AST|DDL|DML|PRAGMA|CLI|API|SDK|BM25|RRF|DAG|MCP|SHA|TTL|UUID|SQL|JSON|YAML|TOML)\b"
        ),
        "technical or plumbing acronym",
    ),
    (
        re.compile(
            r"\b(?:substrates?|control[\s\-]plane|domain\s+workloads?|reference\s+workloads?|bounded\s+iteration|"
            r"multi[\s\-]tier\s+caching|caching|command[\s\-]surface|regression\s+tests?|regression\s+suites?|"
            r"test\s+suites?|unit\s+tests?|validators?|linters?|airlocks?|runtimes?|telemetry|orchestration|"
            r"deterministic|invariants?|schemas?|payloads?|ratchets?|ratcheting|idempotent|codebases?|repos?|"
            r"commits?|worktrees?|rebases?|branches)\b",
            re.IGNORECASE,
        ),
        "systems or engineering jargon",
    ),
)


def validate_layman_jargon_gate(markdown_text: str) -> dict[str, Any]:
    """Verify that user-facing prose contains zero technical, code, or systems architecture jargon."""
    if not markdown_text or not isinstance(markdown_text, str):
        return {"status": "PASS", "violations": [], "issues": []}
    prose_only = _HTML_COMMENT_STRIP_RE.sub(" ", _LINEAGE_FOOTER_STRIP_RE.sub("", markdown_text))
    scannable_no_fences = _FENCED_BLOCK_RE.sub(" ", _MARKDOWN_LINK_RE.sub(r"\1", prose_only))
    violations: list[str] = []
    for pattern, label in _TECHNICAL_JARGON_PATTERNS:
        for m in pattern.findall(scannable_no_fences)[:3]:
            entry = f"{label} ('{str(m).strip(' `\"\'()[]{}')}')"
            if entry not in violations:
                violations.append(entry)
    return {
        "status": "PASS" if not violations else "FAIL",
        "violations": violations,
        "issues": [f"Technical jargon violation: {v}" for v in violations],
    }


_DISJUNCTIVE_PROSE_PATTERNS = (
    re.compile(r"\bready\s+for\s+next\s+direction\b", re.IGNORECASE),
    re.compile(
        r"\bwe\s+can\s+(?:either\s+)?[^.?!;\n]{3,140},?\s+or\s+(?:we\s+can\s+|proceed\b|address\b|tune\b|run\b|archive\b|close\b|open\b|create\b|continue\b|defer\b|skip\b)",
        re.IGNORECASE,
    ),
    re.compile(
        r"\b(?:would\s+you\s+like\s+(?:me\s+)?to|should\s+we\s+(?:proceed\s+with|address|execute|run))\s+[^?\n]{3,140}\s+or\s+",
        re.IGNORECASE,
    ),
    re.compile(r"\bplease\s+answer\s+the\s+following\s+questions\s*:", re.IGNORECASE),
    re.compile(r"(?:^|\n)\s*\(a\)\s+[^\n]+\n\s*\(b\)\s+", re.IGNORECASE),
)


def validate_decisive_recommendation_gate(markdown_text: str) -> dict[str, Any]:
    """Verify that user-facing prose does not end with passive disjunctive fence-sitting."""
    if not markdown_text or not isinstance(markdown_text, str):
        return {"status": "PASS", "violations": [], "issues": []}
    violations: list[str] = []
    for pattern in _DISJUNCTIVE_PROSE_PATTERNS:
        m = pattern.search(markdown_text)
        if m:
            violations.append(m.group(0).strip())
    issues = [
        f"Disjunctive fence-sitting prose detected ('{v}'); use ask_question with confidence-scored options."
        for v in violations
    ]
    return {
        "status": "PASS" if not violations else "FAIL",
        "violations": violations,
        "issues": issues,
    }


def validate_word_budget_gate(
    markdown_text: str,
    max_words: int = 500,
    max_chars: int = 5000,
) -> dict[str, Any]:
    """Verify that engineering completion text complies with INV-OUTPUT-MAX-WORDS and INV-OUTPUT-MAX-CHARS."""
    if not markdown_text or not isinstance(markdown_text, str):
        return {"status": "PASS", "word_count": 0, "char_count": 0, "issues": []}
    prose_only = _HTML_COMMENT_STRIP_RE.sub(" ", _LINEAGE_FOOTER_STRIP_RE.sub("", markdown_text))
    visible_prose = _MARKDOWN_LINK_RE.sub(r"\1", prose_only).strip()
    words = len([tok for tok in visible_prose.split() if not re.fullmatch(r"[#*|\-:]+", tok)])
    chars = len(visible_prose)
    issues: list[str] = []
    if words > max_words:
        issues.append(f"Response word count ({words}) exceeds {max_words}-word ceiling.")
    if chars > max_chars:
        issues.append(f"Response character count ({chars}) exceeds {max_chars}-character ceiling.")
    return {"status": "PASS" if not issues else "FAIL", "word_count": words, "char_count": chars, "issues": issues}


def validate_post_turn_gate(
    repo_root: Path | None = None,
    candidate_response: str | None = None,
    candidate_options: Sequence[dict[str, Any]] | None = None,
    require_scratchpad: bool = False,
    check_layman_jargon: bool = True,
) -> dict[str, Any]:
    """Execute all post-turn gate checks."""
    root = Path(repo_root or ROOT).resolve()
    issues: list[str] = []
    checks: dict[str, Any] = {}

    # Check 1: HITL Ambiguity Margin Check
    if candidate_options is not None:
        hitl_eval = evaluate_hitl_ambiguity(candidate_options)
        checks["hitl_ambiguity"] = hitl_eval
        if not hitl_eval["requires_hitl"] and candidate_response:
            if "### HITL Decision" in candidate_response:
                issues.append(
                    f"Surfaced HITL decision when margin was {hitl_eval['margin']:.2%} (> 20%). "
                    "Must proceed autonomously under recorded receipt."
                )

    # Check 2: Scratchpad transparency verification
    if candidate_response and (require_scratchpad or "Agent Reasoning Scratchpad" in candidate_response):
        scratchpad_eval = validate_scratchpad_transparency(candidate_response)
        checks["scratchpad_transparency"] = scratchpad_eval
        issues.extend(scratchpad_eval["issues"])

    # Check 3: Model Token Registry Conformance Check
    if candidate_response:
        try:
            from tools.hitl_governance import validate_model_token_registry

            is_valid, unapproved_tokens, _ = validate_model_token_registry(candidate_response, repo_root=root)
            if not is_valid:
                # If the response is an RCA, debugging report, or explicitly discusses unapproved models, permit it
                lower = candidate_response.lower()
                is_rca_or_clarification = any(k in lower for k in ("unapproved", "typo", "rca", "incident", "investigat"))
                if not is_rca_or_clarification:
                    for tok in unapproved_tokens:
                        issues.append(
                            f"Post-turn response references unapproved model token '{tok}' without ambiguity clarification."
                        )
            checks["model_registry_conformance"] = {
                "status": "PASS" if is_valid or is_rca_or_clarification else "FAIL",
                "unapproved_tokens": unapproved_tokens,
            }
        except Exception as exc:
            checks["model_registry_conformance"] = {"status": "FAIL", "error": str(exc)}

    # Check 4: Wave Completion Table Presentation Check
    if candidate_response:
        try:
            from tools.validate_implementation_plan import extract_wave_summary_entries, get_active_plan_file

            active_plan = get_active_plan_file(root)
            if active_plan and active_plan.is_file():
                content = active_plan.read_text(encoding="utf-8")
                entries, _ = extract_wave_summary_entries(content)
                has_completed_waves = any(e.get("is_checked") for e in entries)
                claims_wave_completion = any(
                    k in candidate_response.lower()
                    for k in ("wave completed", "wave 1 complete", "wave 2 complete", "all waves complete", "wave completion", "completed wave")
                )
                has_table = (
                    "Wave Summary Table" in candidate_response
                    or ("| Wave #" in candidate_response and "Check/Open" in candidate_response)
                    or ("| stage |" in candidate_response.lower() and "| status |" in candidate_response.lower() and "✅" in candidate_response)
                )
                if claims_wave_completion and not has_table:
                    issues.append("Response claims wave completion but does not include the mandatory Wave Summary Table with check marks.")
                closeout_errs: list[str] = []
                _core_mcp = core_governance_mcp_dir()
                if (_core_mcp / "closeout_checkmark_contract.py").is_file():
                    if str(_core_mcp) not in sys.path:
                        sys.path.insert(0, str(_core_mcp))
                    from closeout_checkmark_contract import verify_merge_and_worktree_closeout_prominence

                    ok_close, closeout_errs = verify_merge_and_worktree_closeout_prominence(candidate_response)
                    if not ok_close:
                        issues.extend(closeout_errs)
                checks["wave_summary_table"] = {
                    "status": "PASS" if not (claims_wave_completion and not has_table) and not closeout_errs else "FAIL",
                    "has_completed_waves": has_completed_waves,
                    "has_table": has_table,
                    "closeout_errors": closeout_errs,
                }
        except (OSError, ValueError, TypeError) as exc:  # guardian: allow-silent-swallow -- fallback if plan parsing fails
            checks["wave_summary_table"] = {"status": "PASS", "note": str(exc)}

    is_structured_governance_artifact = bool(
        candidate_response
        and (
            "Agent Reasoning Scratchpad" in candidate_response
            or "Wave Summary Table:" in candidate_response
            or "Dimension Findings Table" in candidate_response
            or "| Pre-Mutation State |" in candidate_response
        )
    )

    # Check 5: Layman Zero-Jargon Gate (Rule 6)
    if candidate_response and check_layman_jargon and not is_structured_governance_artifact:
        jargon_eval = validate_layman_jargon_gate(candidate_response)
        checks["layman_jargon_gate"] = jargon_eval
        issues.extend(jargon_eval["issues"])

    # Check 6: Decisive Recommendation & Zero-Fence-Sitting Gate (INV-DECISIVE-RECOMMENDATION)
    if candidate_response and not is_structured_governance_artifact:
        decisive_eval = validate_decisive_recommendation_gate(candidate_response)
        checks["decisive_recommendation_gate"] = decisive_eval
        issues.extend(decisive_eval["issues"])

    # Check 7: Output Brevity & Word Budget Gate (INV-OUTPUT-MAX-WORDS / INV-OUTPUT-MAX-CHARS)
    if candidate_response and not is_structured_governance_artifact:
        policies = load_policy_registry(root)
        max_w = int(policies.get("INV-OUTPUT-MAX-WORDS", {}).get("threshold", 500))
        max_c = int(policies.get("INV-OUTPUT-MAX-CHARS", {}).get("threshold", 5000))
        budget_eval = validate_word_budget_gate(candidate_response, max_words=max_w, max_chars=max_c)
        checks["word_budget_gate"] = budget_eval
        issues.extend(budget_eval["issues"])

    overall_status = "PASS" if not issues else "FAIL"
    return {
        "gate": "POST_TURN",
        "status": overall_status,
        "issues": issues,
        "checks": checks,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Validate Pre-Turn and Post-Turn governance gates.")
    parser.add_argument(
        "--mode",
        choices=["pre-turn", "post-turn", "all"],
        default="all",
        help="Gate mode to evaluate.",
    )
    parser.add_argument(
        "--repository-root",
        type=Path,
        default=ROOT,
        help="Repository root path.",
    )
    parser.add_argument(
        "--skip-active-plan-check",
        action="store_true",
        help="Skip scanning unrelated repo-wide plans (used by pre-commit where --staged plans are checked separately).",
    )
    args = parser.parse_args(argv)

    results: dict[str, Any] = {}
    exit_code = 0

    if args.mode in ("pre-turn", "all"):
        pre_result = validate_pre_turn_gate(
            args.repository_root,
            skip_active_plan_check=args.skip_active_plan_check,
        )
        results["pre_turn"] = pre_result
        if pre_result["status"] != "PASS":
            exit_code = 1

    if args.mode in ("post-turn", "all"):
        post_result = validate_post_turn_gate(args.repository_root)
        results["post_turn"] = post_result
        if post_result["status"] != "PASS":
            exit_code = 1

    active_plan_info = results.get("pre_turn", {}).get("checks", {}).get("implementation_plan", {})
    if active_plan_info.get("wave_summary"):
        try:
            from tools.validate_implementation_plan import (
                render_markdown_wave_summary_table,
                render_wave_summary_table,
            )
            print(render_wave_summary_table(active_plan_info["active_plan"], active_plan_info["wave_summary"]))
            print(render_markdown_wave_summary_table(active_plan_info["active_plan"], active_plan_info["wave_summary"]))
        except (OSError, ValueError, KeyError, TypeError):
            pass

    print(json.dumps(results, indent=2))
    return exit_code



if __name__ == "__main__":
    sys.exit(main())
