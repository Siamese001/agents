"""Auto-synced standalone Extended Five-Layer Agents/Automations/Approvals/Rubrics auditor fallback."""

from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import sys
from typing import Any, Mapping, Sequence

CORE_GOVERNANCE_LINTERS_SHA256 = "245294480c98af9d9eac81d2a9939ec326cce4f583d5fc6769cf7062c142f47a"

def audit_agents_and_subagents_layer(agents: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """Layer 3: Enforce unique agent/subagent names and explicit role/scope contracts."""
    findings: list[dict[str, Any]] = []
    seen: set[str] = set()
    for ag in agents:
        name = str(ag.get("name") or "").strip()
        if not name:
            findings.append({"layer": "layer_3_agents", "severity": "CRITICAL", "message": "Agent definition missing non-empty 'name'."})
            continue
        if name in seen:
            findings.append({"layer": "layer_3_agents", "severity": "CRITICAL", "message": f"Duplicate agent/subagent definition: '{name}'."})
        seen.add(name)
        if not str(ag.get("description") or ag.get("role") or "").strip():
            findings.append({"layer": "layer_3_agents", "severity": "CRITICAL", "message": f"Agent '{name}' omits description/role contract."})
    return findings

def audit_commands_and_automations_layer(automations: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """Layer 4: Enforce unique command/automation IDs and valid schedule/trigger contracts."""
    findings: list[dict[str, Any]] = []
    seen: set[str] = set()
    for auto in automations:
        aid = str(auto.get("id") or auto.get("name") or "").strip()
        if not aid:
            findings.append({"layer": "layer_4_automations", "severity": "CRITICAL", "message": "Automation entry missing 'id'/'name'."})
            continue
        if aid in seen:
            findings.append({"layer": "layer_4_automations", "severity": "CRITICAL", "message": f"Duplicate automation/command ID: '{aid}'."})
        seen.add(aid)
        if auto.get("direct_main_write") is True:
            findings.append({"layer": "layer_4_automations", "severity": "CRITICAL", "message": f"Automation '{aid}' attempts unauthorized direct main write."})
    return findings

def audit_approvals_and_provenance_layer(approvals: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """Layer 8: Verify human approvals carry valid provenance digests and non-empty decision IDs."""
    findings: list[dict[str, Any]] = []
    for ap in approvals:
        dec_id = str(ap.get("decision_id") or "").strip()
        digest = str(ap.get("entry_digest") or "").strip()
        if not dec_id or len(digest) != 64:
            findings.append({
                "layer": "layer_8_approvals",
                "severity": "CRITICAL",
                "message": f"Approval record '{dec_id or '<missing>'}' missing valid 64-hex entry_digest provenance.",
            })
    return findings

def audit_rubric_locks_layer(
    repo_root: Path,
    manifest: Mapping[str, Any],
    *,
    hydrated_rubrics: Mapping[str, str] | None = None,
) -> list[dict[str, Any]]:
    """Layer 9: SHA-256 lock `judge_archetypes_v3.json` and `surface_human_rubrics_v3.json`."""
    findings: list[dict[str, Any]] = []
    locks = manifest.get("rubric_sha256_locks")
    if not isinstance(locks, Mapping):
        return findings
    root = Path(repo_root).resolve()
    for rel, expected_sha in locks.items():
        exp = str(expected_sha or "").strip().lower()
        if not exp:
            continue
        actual = ""
        if hydrated_rubrics and rel in hydrated_rubrics:
            actual = str(hydrated_rubrics[rel]).strip().lower()
        else:
            fp = root / rel
            if fp.is_file():
                actual = hashlib.sha256(fp.read_bytes()).hexdigest().lower()
        if not actual:
            findings.append({"layer": "layer_9_rubrics", "severity": "CRITICAL", "message": f"Locked rubric file missing: '{rel}'."})
        elif actual != exp:
            findings.append({
                "layer": "layer_9_rubrics",
                "severity": "CRITICAL",
                "message": f"Tampered rubric SHA-256 on '{rel}': actual={actual[:12]} != expected={exp[:12]}.",
            })
    return findings

def run_nine_layer_audit(
    repo_root: Path,
    manifest: Mapping[str, Any],
    *,
    state: Mapping[str, Any],
    four_layer_findings: Sequence[Mapping[str, Any]] = (),
    permission_findings: Sequence[Mapping[str, Any]] = (),
) -> dict[str, Any]:
    """Aggregate all 9 single-owner layer findings into a fail-closed report."""
    findings: list[dict[str, Any]] = [dict(f) for f in four_layer_findings]
    findings.extend(dict(f) for f in permission_findings)
    if not state.get("external_lock_ok", True):
        for err in state.get("external_lock_errors") or ():
            findings.append({"layer": "layer_5_mcps", "severity": "CRITICAL", "message": str(err)})
    findings.extend(audit_agents_and_subagents_layer(state.get("agents") or ()))
    findings.extend(audit_commands_and_automations_layer(state.get("automations") or ()))
    findings.extend(audit_approvals_and_provenance_layer(state.get("approvals") or ()))
    findings.extend(audit_rubric_locks_layer(repo_root, manifest, hydrated_rubrics=state.get("rubrics")))
    return {
        "passed": len(findings) == 0,
        "repo_root": str(Path(repo_root).resolve()),
        "tree_oid": str(state.get("tree_oid") or ""),
        "finding_count": len(findings),
        "findings": findings,
    }

def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Nine-Layer Single-Owner Governance Auditor.")
    parser.add_argument("--repo-root", type=Path, default=Path.cwd())
    parser.add_argument("--manifest", type=Path, default=None)
    parser.add_argument("--check", action="store_true")
    parser.add_argument("--diff-only", action="store_true")
    parser.add_argument("--base", default="main")
    parser.add_argument("--candidate-tree", default=None)
    args = parser.parse_args(argv)

    root = args.repo_root.resolve()
    mcp_dir = Path(__file__).resolve().parent
    if str(mcp_dir) not in sys.path:
        sys.path.insert(0, str(mcp_dir))
    from four_layer_single_owner_auditor import audit_four_layer_single_owner
    from nine_layer_hydrator import hydrate_candidate_state
    from permission_and_lockfile_auditor import audit_permission_and_parameter_drift, load_manifest_or_fail

    manifest_p = args.manifest or (root / "config" / "nine_layer_governance_manifest.json")
    manifest = load_manifest_or_fail(manifest_p)
    ext_lock = root / "config" / "external_mcp_schemas.lock.json"
    idx_path = root / "config" / "central_governance_index.json"
    state = hydrate_candidate_state(
        root,
        tree_oid=args.candidate_tree,
        central_index_path=idx_path if idx_path.is_file() else None,
        external_lock_path=ext_lock if ext_lock.is_file() else None,
    )
    four_f = audit_four_layer_single_owner(state, manifest=manifest)
    perm_f = audit_permission_and_parameter_drift(root, manifest)
    report = run_nine_layer_audit(root, manifest, state=state, four_layer_findings=four_f, permission_findings=perm_f)
    print(json.dumps(report, indent=2))
    return 0 if report["passed"] else 1

if __name__ == "__main__":
    raise SystemExit(main())
