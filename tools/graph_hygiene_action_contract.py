#!/usr/bin/env python3
"""Native Graph Hygiene 4-Action Contract Loader & Stamp Verifier for `agents`.

Single Source of Truth (SSOT) binding `config/governance/graph_hygiene_action_contract.json`,
`automations/prompts/agents_graph_retrieval_qrels_agent.md`, `tools/audit_graph_hygiene_and_consolidation.py`,
`tools/apply_graph_hygiene_remediation.py`, and `02-agent-graph-hygiene`.
"""
from __future__ import annotations

import argparse
import hashlib
import importlib.util
import json
from pathlib import Path
import sys
from typing import Any, Mapping, Sequence

REPO_ROOT = Path(__file__).resolve().parents[1]
CONTRACT_RELPATH = Path("config/governance/graph_hygiene_action_contract.json")
ACTION_CONTRACT_SCHEMA = "urn:core-governance:graph-hygiene-action-contract:1.0.0"
REQUIRED_LIFECYCLE_ACTIONS: tuple[str, ...] = ("rescan", "dry_run", "apply", "promote")


def _load_core_parity_module() -> Any | None:
    core_root = Path.home() / ".gemini" / "config" / "plugins" / "core-governance"
    for cand in (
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


def get_skill_matrix_keys(repo_root: Path | None = None) -> tuple[str, ...]:
    contract = load_graph_hygiene_contract(repo_root)
    keys = contract.get("skill_matrix_keys") or []
    return tuple(str(k) for k in keys if str(k).strip())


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
    parser = argparse.ArgumentParser(description="Graph Hygiene 4-Action Contract Loader & Stamp Verifier.")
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

    print(json.dumps(live_stamp, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
