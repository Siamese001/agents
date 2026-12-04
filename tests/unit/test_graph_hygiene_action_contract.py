"""Unit tests for the shared 4-action Graph Hygiene contract and fail-closed version-drift guard."""
from __future__ import annotations

import json
from pathlib import Path
import subprocess
import sys

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
_CORE_PARITY_CANDIDATES = (
    Path.home() / ".gemini" / "config" / "plugins" / "core-governance" / "mcp",
    Path.home() / ".gemini" / "config" / "plugins" / "core-governance" / ".worktrees" / "feat_graph_hygiene_4action_parity" / "mcp",
)
for _cand_dir in _CORE_PARITY_CANDIDATES:
    if (_cand_dir / "graph_hygiene_contract_parity.py").is_file() and str(_cand_dir) not in sys.path:
        sys.path.insert(0, str(_cand_dir))
        break

from graph_hygiene_contract_parity import (  # noqa: E402
    ACTION_CONTRACT_SCHEMA,
    assert_no_live_version_drift,
    compute_contract_fingerprint,
    validate_action_contract,
    verify_live_action_fingerprint,
)
from tools.graph_hygiene_action_contract import (  # noqa: E402
    compute_contract_runtime_stamp,
    get_skill_matrix_keys,
    load_graph_hygiene_contract,
    verify_stamp_against_live,
)


def test_agents_native_contract_schema_and_matrix_keys() -> None:
    contract = load_graph_hygiene_contract(REPO_ROOT)
    ok, errs = validate_action_contract(contract)
    assert ok, f"Contract validation errors: {errs}"
    assert contract["schema"] == ACTION_CONTRACT_SCHEMA
    assert contract["plugin_id"] == "02-agent-graph-hygiene"
    matrix_keys = get_skill_matrix_keys(REPO_ROOT)
    assert len(matrix_keys) == 10
    assert "skill_rows" in matrix_keys
    assert "senior_role_w12_partner_matrix" in matrix_keys


def test_action_contract_validator_rejects_missing_action_or_unsafe_promote() -> None:
    bad = {
        "schema": ACTION_CONTRACT_SCHEMA,
        "contract_version": "1.0.0",
        "workspace_id": "demo",
        "plugin_id": "03-die-graph-hygiene",
        "actions": {
            "rescan": {"script": "tools/a.py", "tool_name": "wb_rescan", "required_flags": ["--json"]},
            "dry_run": {"script": "tools/b.py", "tool_name": "wb_dry_run", "required_flags": ["--dry-run"]},
            "apply": {"script": "tools/b.py", "tool_name": "wb_apply_approved", "required_flags": ["--apply"]},
            "promote": {
                "script": "tools/p.py",
                "tool_name": "wb_promote_to_main",
                "required_flags": ["submit"],
                "requires_worktree": False,
                "requires_confirm": False,
            },
        },
    }
    ok, errs = validate_action_contract(bad)
    assert not ok
    assert any("requires_confirm" in e for e in errs)
    assert any("requires_worktree" in e for e in errs)


def test_live_version_drift_blocks_on_tampered_contract_engine_or_graph_hash(tmp_path: Path) -> None:
    live = compute_contract_runtime_stamp(REPO_ROOT)
    assert live["contract_sha256"]
    assert live["engine_sha256"]
    assert verify_live_action_fingerprint(live, live, action_name="apply")["passed"] is True

    # Perturb engine_sha256 -> must fail closed
    tampered_engine = {**live, "engine_sha256": "0" * 64}
    verdict = verify_live_action_fingerprint(tampered_engine, live, action_name="apply")
    assert verdict["passed"] is False
    assert verdict["drift_blocked"] is True
    with pytest.raises(ValueError, match="VERSION_DRIFT_BLOCKED"):
        assert_no_live_version_drift(tampered_engine, live, action_name="apply")

    # Perturb contract_sha256 -> CLI --verify-stamp must exit 1
    stamp_file = tmp_path / "tampered_audit.json"
    stamp_file.write_text(
        json.dumps({"action_contract": {**live, "contract_sha256": "f" * 64}}),
        encoding="utf-8",
    )
    proc = subprocess.run(
        [
            sys.executable,
            str(REPO_ROOT / "tools" / "graph_hygiene_action_contract.py"),
            "--repo-root",
            str(REPO_ROOT),
            "--verify-stamp",
            "--stamp-file",
            str(stamp_file),
            "--json",
        ],
        capture_output=True,
        text=True,
        shell=False,
        timeout=30,
        check=False,
    )
    assert proc.returncode == 1
    parsed = json.loads(proc.stdout)
    assert parsed["verdict"]["drift_blocked"] is True


def test_compute_contract_fingerprint_detects_graph_hash_drift(tmp_path: Path) -> None:
    contract = load_graph_hygiene_contract(REPO_ROOT)
    fake_db = tmp_path / "graph.sqlite"
    fake_db.write_bytes(b"v1-graph-bytes")
    stamp_v1 = compute_contract_fingerprint(REPO_ROOT, contract, graph_db_override=fake_db)
    fake_db.write_bytes(b"v2-mutated-graph-bytes")
    stamp_v2 = compute_contract_fingerprint(REPO_ROOT, contract, graph_db_override=fake_db)
    verdict = verify_stamp_against_live(stamp_v1, repo_root=REPO_ROOT, graph_db_override=fake_db, action_name="promote")
    assert stamp_v1["graph_sha256"] != stamp_v2["graph_sha256"]
    assert verdict["drift_blocked"] is True
