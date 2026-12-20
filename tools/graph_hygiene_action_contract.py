#!/usr/bin/env python3
"""Native Graph Hygiene Action Contract Loader, Full-Audit Spec & Stamp Verifier for `agents`.

Single Source of Truth (SSOT) binding `config/governance/graph_hygiene_action_contract.json`,
`automations/prompts/agents_graph_retrieval_qrels_agent.md`, `tools/audit_graph_hygiene_and_consolidation.py`,
`tools/run_graph_hygiene_full_audit.py`, `tools/apply_graph_hygiene_remediation.py`, and `02-agent-graph-hygiene`.
"""
from __future__ import annotations

import argparse
from dataclasses import dataclass
import hashlib
import importlib.util
import json
from pathlib import Path
import re
import sys
from typing import Any, Mapping, Sequence

REPO_ROOT = Path(__file__).resolve().parents[1]
CONTRACT_RELPATH = Path("config/governance/graph_hygiene_action_contract.json")
ACTION_CONTRACT_SCHEMA = "urn:core-governance:graph-hygiene-action-contract:1.0.0"
REQUIRED_LIFECYCLE_ACTIONS: tuple[str, ...] = ("rescan", "dry_run", "apply", "promote")
VALID_FULL_AUDIT_GROUPS: frozenset[str] = frozenset({"graph_hygiene", "retrieval_qrels"})
ALLOWED_FULL_AUDIT_PLACEHOLDERS: frozenset[str] = frozenset({"{repo_root}", "{hygiene_output}"})
_PLACEHOLDER_RE = re.compile(r"\{[^{}]+\}")


@dataclass(frozen=True)
class FullAuditCheckSpec:
    """Typed specification for a single read-only check inside `optional_actions.full_audit`."""

    id: str
    label: str
    group: str
    argv: tuple[str, ...]
    timeout_s: int
    script: str | None = None
    module: str | None = None
    optional: bool = False
    classifier: str = "default"


@dataclass(frozen=True)
class FullAuditSpec:
    """Typed specification for `optional_actions.full_audit`."""

    runner: str
    tool_names: tuple[str, ...]
    read_only: bool
    overall_timeout_s: int
    checks: tuple[FullAuditCheckSpec, ...]


def _load_core_parity_module() -> Any | None:
    from infrastructure.config.core_governance_paths import core_governance_plugin_root
    core_root = core_governance_plugin_root()
    for cand in (
        core_root / ".worktrees" / "graph-hygiene-optional-full-audit" / "mcp" / "graph_hygiene_contract_parity.py",
        core_root / "mcp" / "graph_hygiene_contract_parity.py",
        core_root / ".worktrees" / "feat_graph_hygiene_4action_parity" / "mcp" / "graph_hygiene_contract_parity.py",
    ):
        if cand.is_file():
            spec = importlib.util.spec_from_file_location("_core_graph_hygiene_contract_parity", cand)
            if spec is not None and spec.loader is not None:
                mod = importlib.util.module_from_spec(spec)
                spec.loader.exec_module(mod)
                return mod
    return None


def _sha256_file(path: Path) -> str:
    if not path.is_file():
        return ""
    h = hashlib.sha256()
    with path.open("rb") as fh:
        while chunk := fh.read(65536):
            h.update(chunk)
    return h.hexdigest()


def _canonical_json(obj: Any) -> str:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def resolve_contract_path(repo_root: Path | None = None) -> Path:
    root = Path(repo_root or REPO_ROOT).resolve()
    cand = root / CONTRACT_RELPATH
    if cand.is_file():
        return cand
    return (REPO_ROOT / CONTRACT_RELPATH).resolve()


def load_graph_hygiene_contract(repo_root: Path | None = None) -> dict[str, Any]:
    path = resolve_contract_path(repo_root)
    if not path.is_file():
        raise FileNotFoundError(f"Native graph hygiene action contract not found: {path}")
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError(f"Invalid graph hygiene action contract JSON at {path}")
    mod = _load_core_parity_module()
    if mod is not None:
        ok, errs = mod.validate_action_contract(data)
        if not ok:
            raise ValueError("Invalid graph hygiene action contract: " + "; ".join(errs))
    return data


def load_full_audit_spec(
    repo_root: Path | None = None,
    *,
    contract: Mapping[str, Any] | None = None,
    require_files_exist: bool = True,
) -> FullAuditSpec:
    """Load and validate `optional_actions.full_audit` fail-closed."""
    root = Path(repo_root or REPO_ROOT).resolve()
    cfg = dict(contract) if contract is not None else load_graph_hygiene_contract(root)
    opt = cfg.get("optional_actions")
    if not isinstance(opt, Mapping) or not isinstance(opt.get("full_audit"), Mapping):
        raise ValueError("Contract does not declare 'optional_actions.full_audit'.")
    raw = opt["full_audit"]

    runner = str(raw.get("runner") or "").strip()
    if not runner:
        raise ValueError("optional_actions.full_audit.runner must be a non-empty relative path.")
    if require_files_exist and not (root / runner).is_file():
        raise FileNotFoundError(f"Declared full_audit runner not found: {root / runner}")

    read_only = raw.get("read_only")
    if read_only is not True:
        raise ValueError("optional_actions.full_audit.read_only must be true.")

    tool_names_raw = raw.get("tool_names")
    if not isinstance(tool_names_raw, list) or not tool_names_raw or not all(
        isinstance(t, str) and t.strip() for t in tool_names_raw
    ):
        raise ValueError("optional_actions.full_audit.tool_names must be a non-empty string list.")
    tool_names = tuple(t.strip() for t in tool_names_raw)

    overall_timeout_s = int(raw.get("overall_timeout_s") or 0)
    if overall_timeout_s <= 0:
        raise ValueError("optional_actions.full_audit.overall_timeout_s must be a positive integer.")

    checks_raw = raw.get("checks")
    if not isinstance(checks_raw, list) or not checks_raw:
        raise ValueError("optional_actions.full_audit.checks must be a non-empty list.")

    seen_ids: set[str] = set()
    parsed_checks: list[FullAuditCheckSpec] = []
    for idx, entry in enumerate(checks_raw):
        if not isinstance(entry, Mapping):
            raise ValueError(f"full_audit.checks[{idx}] must be an object.")
        cid = str(entry.get("id") or "").strip()
        if not cid or cid in seen_ids:
            raise ValueError(f"full_audit.checks[{idx}] has missing or duplicate id '{cid}'.")
        seen_ids.add(cid)

        group = str(entry.get("group") or "").strip()
        if group not in VALID_FULL_AUDIT_GROUPS:
            raise ValueError(f"full_audit.checks[{cid}] invalid group '{group}' (expected {sorted(VALID_FULL_AUDIT_GROUPS)}).")

        script = str(entry.get("script") or "").strip() or None
        module = str(entry.get("module") or "").strip() or None
        if bool(script) == bool(module):
            raise ValueError(f"full_audit.checks[{cid}] must set exactly one of 'script' or 'module'.")
        if script and require_files_exist and not (root / script).is_file():
            raise FileNotFoundError(f"full_audit.checks[{cid}] missing script: {root / script}")

        argv_raw = entry.get("argv")
        if not isinstance(argv_raw, list) or not all(isinstance(a, str) for a in argv_raw):
            raise ValueError(f"full_audit.checks[{cid}].argv must be a list of strings.")
        for tok in argv_raw:
            for ph in _PLACEHOLDER_RE.findall(tok):
                if ph not in ALLOWED_FULL_AUDIT_PLACEHOLDERS:
                    raise ValueError(f"full_audit.checks[{cid}] uses unsupported placeholder '{ph}'.")

        timeout_s = int(entry.get("timeout_s") or 0)
        if timeout_s <= 0:
            raise ValueError(f"full_audit.checks[{cid}].timeout_s must be a positive integer.")

        label = str(entry.get("label") or cid).strip()
        optional = bool(entry.get("optional", False))
        classifier = str(entry.get("classifier") or "default").strip()
        parsed_checks.append(
            FullAuditCheckSpec(
                id=cid,
                label=label,
                group=group,
                argv=tuple(argv_raw),
                timeout_s=timeout_s,
                script=script,
                module=module,
                optional=optional,
                classifier=classifier,
            )
        )

    return FullAuditSpec(
        runner=runner,
        tool_names=tool_names,
        read_only=True,
        overall_timeout_s=overall_timeout_s,
        checks=tuple(parsed_checks),
    )


def verify_full_audit_matches_prompt(
    repo_root: Path | None = None,
    *,
    contract: Mapping[str, Any] | None = None,
    prompt_override: Path | None = None,
) -> dict[str, Any]:
    """Verify `optional_actions.full_audit` checks and runner match `agent_prompt_relpath`."""
    root = Path(repo_root or REPO_ROOT).resolve()
    cfg = dict(contract) if contract is not None else load_graph_hygiene_contract(root)
    violations: list[str] = []
    try:
        spec = load_full_audit_spec(root, contract=cfg, require_files_exist=False)
    except (ValueError, FileNotFoundError) as exc:
        return {"passed": False, "violations": [str(exc)], "checked_count": 0}

    prompt_rel = str(cfg.get("agent_prompt_relpath") or "").strip()
    prompt_path = prompt_override.resolve() if prompt_override is not None else (root / prompt_rel).resolve()
    if not prompt_rel or not prompt_path.is_file():
        return {
            "passed": False,
            "violations": [f"Agent prompt file missing: {prompt_path}"],
            "checked_count": len(spec.checks),
        }

    prompt_text = prompt_path.read_text(encoding="utf-8")
    runner_name = Path(spec.runner).name
    if runner_name not in prompt_text:
        violations.append(f"{prompt_path.name}: missing shared runner invocation '{runner_name}'.")
    if "--producer agent" not in prompt_text:
        violations.append(f"{prompt_path.name}: missing '--producer agent' flag on shared runner invocation.")

    for chk in spec.checks:
        if chk.script:
            script_name = Path(chk.script).name
            if script_name not in prompt_text:
                violations.append(f"{prompt_path.name}: missing check script reference '{chk.script}' (check '{chk.id}').")
        elif chk.module == "pytest":
            for arg in chk.argv:
                if arg.endswith(".py"):
                    tname = Path(arg).name
                    if tname not in prompt_text:
                        violations.append(
                            f"{prompt_path.name}: missing pytest target reference '{arg}' (check '{chk.id}')."
                        )

    return {
        "passed": len(violations) == 0,
        "violations": violations,
        "checked_count": len(spec.checks),
        "runner": spec.runner,
        "prompt_relpath": prompt_rel,
    }


def get_skill_matrix_keys(repo_root: Path | None = None) -> tuple[str, ...]:
    contract = load_graph_hygiene_contract(repo_root)
    keys = contract.get("skill_matrix_keys") or []
    return tuple(str(k) for k in keys if str(k).strip())


def _collect_standalone_script_hashes(root: Path, contract: Mapping[str, Any]) -> dict[str, str]:
    actions = contract.get("actions") if isinstance(contract.get("actions"), Mapping) else {}
    script_hashes: dict[str, str] = {}
    for act in REQUIRED_LIFECYCLE_ACTIONS:
        spec = actions.get(act) if isinstance(actions.get(act), Mapping) else {}
        rel = str(spec.get("script") or "").strip()
        if rel and rel not in script_hashes:
            script_hashes[rel] = _sha256_file(root / rel)
    j_rel = str((contract.get("judge_action") or {}).get("script") or "").strip()
    if j_rel and j_rel not in script_hashes:
        script_hashes[j_rel] = _sha256_file(root / j_rel)
    opt = contract.get("optional_actions")
    if isinstance(opt, Mapping) and isinstance(opt.get("full_audit"), Mapping):
        fa = opt["full_audit"]
        r_rel = str(fa.get("runner") or "").strip()
        if r_rel and r_rel not in script_hashes:
            script_hashes[r_rel] = _sha256_file(root / r_rel)
        for chk in fa.get("checks") or []:
            if isinstance(chk, Mapping):
                c_rel = str(chk.get("script") or "").strip()
                if c_rel and c_rel not in script_hashes:
                    script_hashes[c_rel] = _sha256_file(root / c_rel)
    return script_hashes


def compute_contract_runtime_stamp(
    repo_root: Path | None = None,
    *,
    graph_db_override: Path | None = None,
) -> dict[str, Any]:
    root = Path(repo_root or REPO_ROOT).resolve()
    contract = load_graph_hygiene_contract(root)
    resolved_db = graph_db_override
    if resolved_db is None:
        g_rel = str(contract.get("graph_db_relpath") or "").strip()
        if g_rel:
            local_db = (root / g_rel).resolve()
            if local_db.is_file():
                resolved_db = local_db
            else:
                from tools.audit_graph_hygiene_and_consolidation import resolve_graph_db_path  # noqa: E402

                cand_db = resolve_graph_db_path(root)
                if cand_db.is_file():
                    resolved_db = cand_db
    mod = _load_core_parity_module()
    if mod is not None:
        return mod.compute_contract_fingerprint(root, contract, graph_db_override=resolved_db)

    # Standalone fallback when core-governance plugin is not mounted (e.g. clean CI container)
    contract_sha = hashlib.sha256(_canonical_json(contract).encode("utf-8")).hexdigest()
    script_hashes = _collect_standalone_script_hashes(root, contract)
    engine_sha = hashlib.sha256(_canonical_json(script_hashes).encode("utf-8")).hexdigest()
    g_rel = str(contract.get("graph_db_relpath") or "").strip()
    g_path = Path(graph_db_override).resolve() if graph_db_override else ((root / g_rel).resolve() if g_rel else None)
    graph_sha = _sha256_file(g_path) if g_path is not None else ""
    stamp_material = {
        "action_contract_version": str(contract.get("contract_version") or ""),
        "contract_sha256": contract_sha,
        "engine_sha256": engine_sha,
        "graph_sha256": graph_sha,
    }
    return {
        "schema": ACTION_CONTRACT_SCHEMA,
        "action_contract_version": str(contract.get("contract_version") or ""),
        "contract_sha256": contract_sha,
        "engine_sha256": engine_sha,
        "graph_sha256": graph_sha,
        "artifact_sha256": graph_sha,
        "stamp_sha256": hashlib.sha256(_canonical_json(stamp_material).encode("utf-8")).hexdigest(),
        "script_hashes": script_hashes,
    }


def verify_stamp_against_live(
    recorded_stamp: Mapping[str, Any] | None,
    *,
    repo_root: Path | None = None,
    graph_db_override: Path | None = None,
    action_name: str = "apply",
) -> dict[str, Any]:
    live_stamp = compute_contract_runtime_stamp(repo_root, graph_db_override=graph_db_override)
    mod = _load_core_parity_module()
    if mod is not None:
        return mod.verify_live_action_fingerprint(recorded_stamp, live_stamp, action_name=action_name)
    if not isinstance(recorded_stamp, Mapping) or not recorded_stamp:
        return {"passed": False, "drift_blocked": True, "drift_reasons": ["Missing recorded action contract stamp."]}
    reasons: list[str] = []
    for k in ("action_contract_version", "contract_sha256", "engine_sha256"):
        if str(recorded_stamp.get(k) or "") != str(live_stamp.get(k) or ""):
            reasons.append(f"{k} mismatch")
    rec_g = str(recorded_stamp.get("graph_sha256") or "")
    cur_g = str(live_stamp.get("graph_sha256") or "")
    if rec_g and cur_g and rec_g != cur_g:
        reasons.append("graph_sha256 mismatch")
    return {"passed": len(reasons) == 0, "drift_blocked": len(reasons) > 0, "drift_reasons": reasons}


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Graph Hygiene Action Contract Loader & Stamp Verifier.")
    parser.add_argument("--repo-root", type=Path, default=REPO_ROOT)
    parser.add_argument("--print-contract", action="store_true")
    parser.add_argument("--verify-stamp", action="store_true")
    parser.add_argument("--stamp-file", type=Path, default=None)
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)

    root = args.repo_root.resolve()
    if args.print_contract:
        print(json.dumps(load_graph_hygiene_contract(root), indent=2))
        return 0

    live_stamp = compute_contract_runtime_stamp(root)
    if args.verify_stamp:
        if args.stamp_file is not None:
            raw = json.loads(args.stamp_file.read_text(encoding="utf-8"))
            recorded = raw.get("action_contract") if isinstance(raw, dict) and isinstance(raw.get("action_contract"), dict) else raw
            verdict = verify_stamp_against_live(recorded, repo_root=root, action_name="verify_stamp")
            out = {"verdict": verdict, "live_stamp": live_stamp}
            print(json.dumps(out, indent=2) if args.json else f"[{'PASS' if verdict['passed'] else 'FAIL'}] {verdict['drift_reasons']}")
            return 0 if verdict["passed"] else 1
        print(json.dumps({"verdict": {"passed": True, "drift_blocked": False, "drift_reasons": []}, "live_stamp": live_stamp}, indent=2))
        return 0

    contract = load_graph_hygiene_contract(root)
    if isinstance((contract.get("optional_actions") or {}).get("full_audit"), Mapping):
        parity = verify_full_audit_matches_prompt(root, contract=contract)
        out_payload = {**live_stamp, "full_audit_prompt_parity": parity}
        print(json.dumps(out_payload, indent=2))
        return 0 if parity["passed"] else 1

    print(json.dumps(live_stamp, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
