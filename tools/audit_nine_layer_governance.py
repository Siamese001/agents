#!/usr/bin/env python3
"""Agents Nine-Layer Single-Owner Governance Gate (Repo 3 of 5)."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys
from typing import Sequence

REPO_ROOT = Path(__file__).resolve().parent.parent
TOOLS_DIR = REPO_ROOT / "tools"
if str(TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(TOOLS_DIR))

from _standalone_nine_layer_five_layer import run_nine_layer_audit  # noqa: E402
from _standalone_nine_layer_four_layer import audit_four_layer_single_owner  # noqa: E402
from _standalone_nine_layer_hydrator import hydrate_candidate_state  # noqa: E402
from _standalone_nine_layer_permissions import audit_permission_and_parameter_drift, load_manifest_or_fail  # noqa: E402


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run Nine-Layer Single-Owner Governance Audit on agents.")
    parser.add_argument("--check", action="store_true")
    parser.add_argument("--candidate-tree", default=None)
    args = parser.parse_args(argv)

    manifest = load_manifest_or_fail(REPO_ROOT / "config" / "governance" / "nine_layer_governance_manifest.json")
    ext_lock = REPO_ROOT / "config" / "governance" / "external_mcp_schemas.lock.json"
    idx_path = REPO_ROOT / "config" / "governance" / "central_governance_index.json"
    state = hydrate_candidate_state(
        REPO_ROOT,
        tree_oid=args.candidate_tree,
        central_index_path=idx_path if idx_path.is_file() else None,
        external_lock_path=ext_lock if ext_lock.is_file() else None,
    )
    four_f = audit_four_layer_single_owner(state, manifest=manifest)
    perm_f = audit_permission_and_parameter_drift(REPO_ROOT, manifest)
    report = run_nine_layer_audit(REPO_ROOT, manifest, state=state, four_layer_findings=four_f, permission_findings=perm_f)
    print(json.dumps(report, indent=2))
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
