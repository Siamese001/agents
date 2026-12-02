"""Auto-synced standalone Four-Layer Rules/Skills/MCPs/Hooks single-owner auditor fallback."""

from __future__ import annotations

import re
from typing import Any, Mapping, Sequence

CORE_GOVERNANCE_LINTERS_SHA256 = "126b5c4fad72e142e5990f3055843c561bee78bd6661a49d8bf48da197e5d1a4"

_SHELL_FENCE_RE = re.compile(r"```(?:bash|sh|zsh|shell)\s*\n([\s\S]*?)```", re.IGNORECASE)
_RUNBOOK_CMD_RE = re.compile(r"^\s*(?:cd\s+|git\s+|pytest\s+|python3?\s+|uv\s+|npm\s+|curl\s+)", re.MULTILINE)
_WORD_RE = re.compile(r"[a-z0-9_]{3,}")

def _shingles(text: str, k: int = 5) -> set[tuple[str, ...]]:
    toks = _WORD_RE.findall(str(text or "").lower())
    if len(toks) < k:
        return set()
    return {tuple(toks[i : i + k]) for i in range(len(toks) - k + 1)}

def _jaccard(a: set[Any], b: set[Any]) -> float:
    if not a or not b:
        return 0.0
    return len(a & b) / float(len(a | b))

def audit_rules_layer(
    rules: Mapping[str, Mapping[str, Any]],
    *,
    max_shingle_overlap: float = 0.15,
    standalone_exported_repo: bool = False,
) -> list[dict[str, Any]]:
    """Enforce bash-only procedural runbook ban & <=15% pairwise prose-shingle cap on rules."""
    findings: list[dict[str, Any]] = []
    rule_items = sorted(rules.items())
    for rel, obj in rule_items:
        body = str(obj.get("body") or obj.get("text") or "")
        for m in _SHELL_FENCE_RE.finditer(body):
            cmd_lines = _RUNBOOK_CMD_RE.findall(m.group(1))
            if len(cmd_lines) >= 3:
                findings.append({
                    "layer": "layer_1_rules",
                    "severity": "CRITICAL",
                    "message": f"Rule '{rel}' embeds a procedural shell runbook ({len(cmd_lines)} commands in bash/sh fence); move procedures to a Skill.",
                })
    if standalone_exported_repo:
        return findings
    shingle_map = {rel: _shingles(str(obj.get("body") or obj.get("text") or "")) for rel, obj in rule_items}
    names = [r for r, _ in rule_items]
    for i in range(len(names)):
        for j in range(i + 1, len(names)):
            ov = _jaccard(shingle_map[names[i]], shingle_map[names[j]])
            if ov > max_shingle_overlap:
                findings.append({
                    "layer": "layer_1_rules",
                    "severity": "CRITICAL",
                    "message": f"Rule prose shingle overlap {ov:.2%} > {max_shingle_overlap:.0%} between '{names[i]}' and '{names[j]}'.",
                })
    return findings

def audit_skills_layer(
    skills: Mapping[str, Mapping[str, Any]],
    mcp_tools: Sequence[Mapping[str, Any]],
    *,
    max_skill_overlap: float = 0.65,
) -> list[dict[str, Any]]:
    """Enforce <=0.65 skill overlap and reject >=75% single-MCP wrappers (exempting `ui://` companion routers)."""
    findings: list[dict[str, Any]] = []
    ui_servers = {
        str(t.get("server_id") or "")
        for t in mcp_tools
        if str(t.get("resource_uri") or "").startswith("ui://")
    }
    ui_tool_names = {
        str(t.get("name") or "")
        for t in mcp_tools
        if str(t.get("resource_uri") or "").startswith("ui://")
    }
    non_ui_tools = [t for t in mcp_tools if not str(t.get("resource_uri") or "").startswith("ui://")]

    skill_names = sorted(skills)
    tok_sets = {nm: set(_WORD_RE.findall(str(skills[nm].get("body") or "").lower())) for nm in skill_names}
    for i in range(len(skill_names)):
        for j in range(i + 1, len(skill_names)):
            sim = _jaccard(tok_sets[skill_names[i]], tok_sets[skill_names[j]])
            if sim >= max_skill_overlap:
                findings.append({
                    "layer": "layer_2_skills",
                    "severity": "CRITICAL",
                    "message": f"Duplicate skill overlap {sim:.2%} >= {max_skill_overlap:.0%} between '{skill_names[i]}' and '{skill_names[j]}'.",
                })

    for nm, obj in sorted(skills.items()):
        body = str(obj.get("body") or "")
        # Exempt UI companion router skills whose referenced tool/server owns a `ui://` resourceUri
        if any(ut and ut in body for ut in ui_tool_names) or any(srv and nm.replace("-", "_") in srv for srv in ui_servers):
            continue
        sk_toks = tok_sets[nm]
        if len(sk_toks) < 8:
            continue
        for t in non_ui_tools:
            t_name = str(t.get("name") or "")
            t_toks = set(_WORD_RE.findall(f"{t_name} {t.get('description', '')}".lower()))
            if t_name and t_name in body and t_toks and (len(sk_toks & t_toks) / float(len(sk_toks))) >= 0.75:
                findings.append({
                    "layer": "layer_2_skills",
                    "severity": "CRITICAL",
                    "message": f"Skill '{nm}' is a >=75% single-MCP wrapper around non-UI tool '{t_name}'.",
                })
                break
    return findings

def audit_mcp_tools_layer(
    mcp_tools: Sequence[Mapping[str, Any]],
    *,
    cli_backed_mcp_facades: Sequence[str] = (),
) -> list[dict[str, Any]]:
    """Enforce zero duplicate model-visible MCP tool names across servers (recognizing CLI-backed facades)."""
    findings: list[dict[str, Any]] = []
    facades = set(cli_backed_mcp_facades)
    seen: dict[str, str] = {}
    for t in mcp_tools:
        vis = [str(v) for v in (t.get("visibility") or ["model"])]
        if "model" not in vis:
            continue
        tname = str(t.get("name") or "").strip()
        srv = str(t.get("server_id") or "").strip()
        if not tname or tname in facades:
            continue
        if tname in seen and seen[tname] != srv:
            findings.append({
                "layer": "layer_5_mcps",
                "severity": "CRITICAL",
                "message": f"Duplicate model-visible MCP tool '{tname}' across servers '{seen[tname]}' and '{srv}'.",
            })
        else:
            seen[tname] = srv
    return findings

def audit_hooks_layer(hooks: Mapping[str, Mapping[str, Any]]) -> list[dict[str, Any]]:
    """Detect duplicate hook commands registered across multiple hook registries or stages."""
    findings: list[dict[str, Any]] = []
    seen_cmds: dict[str, str] = {}
    for rel, doc in sorted(hooks.items()):
        if not isinstance(doc, Mapping):
            continue
        for owner, cfg in doc.items():
            if not isinstance(cfg, Mapping):
                continue
            for stage, entries in cfg.items():
                if not isinstance(entries, list):
                    continue
                for ent in entries:
                    cmds = [ent.get("command")] if isinstance(ent, Mapping) and ent.get("command") else [
                        h.get("command") for h in (ent.get("hooks") or ()) if isinstance(h, Mapping) and h.get("command")
                    ]
                    for cmd in cmds:
                        key = f"{stage}::{' '.join(str(cmd).split())}"
                        if key in seen_cmds and seen_cmds[key] != f"{rel}:{owner}":
                            findings.append({
                                "layer": "layer_7_hooks",
                                "severity": "CRITICAL",
                                "message": f"Duplicate hook command in '{rel}:{owner}' already owned by '{seen_cmds[key]}' ({stage}).",
                            })
                        else:
                            seen_cmds[key] = f"{rel}:{owner}"
    return findings

def audit_four_layer_single_owner(
    state: Mapping[str, Any],
    *,
    manifest: Mapping[str, Any] | None = None,
) -> list[dict[str, Any]]:
    """Run all four single-owner audits (Rules, Skills, MCPs, Hooks) on a hydrated state."""
    m = manifest or {}
    findings: list[dict[str, Any]] = []
    findings.extend(audit_rules_layer(state.get("rules") or {}, standalone_exported_repo=bool(m.get("standalone_exported_repo", False))))
    findings.extend(audit_skills_layer(state.get("skills") or {}, state.get("mcp_tools") or ()))
    findings.extend(audit_mcp_tools_layer(state.get("mcp_tools") or (), cli_backed_mcp_facades=m.get("cli_backed_mcp_facades") or ()))
    findings.extend(audit_hooks_layer(state.get("hooks") or {}))
    return findings
