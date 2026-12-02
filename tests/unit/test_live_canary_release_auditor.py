"""Unmocked behavioral and counterfactual tests for Agent 7/7 (Live Canary, MCP Server, Graph Portal & Release Gate) and MR012/MR013 mock scanners."""
from __future__ import annotations

import json
from pathlib import Path
import threading

import pytest

from tools.audit_mock_reachability import audit_production_file, run_audit
from tools.live_canary_release_auditor import (
    _probe_graph_explorer_and_portal,
    _probe_keyless_agy_transport_readiness,
    _probe_vector_db_mcp_stdio,
    _resolve_live_canary_candidates,
    main as live_canary_main,
    run_live_canary_release_audit,
)

REPO_ROOT = Path(__file__).resolve().parents[2]


def test_live_canary_release_auditor_explicit_offline_mode_passes() -> None:
    report = run_live_canary_release_audit(REPO_ROOT, live_canary=False, offline=True, run_release_gate=False)
    assert report["status"] == "PASS", report["gaps"]
    assert report["is_clean"] is True
    assert report["offline_mode"] is True
    assert report["passing_pillars"] == 4
    p1 = report["pillars"]["pillar_1_vector_db_mcp_stdio"]
    assert p1["responses_verified"] == 6
    assert p1["search_hits_verified"] >= 1
    assert p1["vector_stats"]["chroma_exists"] is True
    assert p1["vector_stats"]["expected_dimension"] == 1024

    p2 = report["pillars"]["pillar_2_graph_explorer_and_portal"]
    assert p2["ephemeral_portal_verified"] is True
    assert p2["routes_checked"] >= 11
    assert p2["explorer_gate_passed"] is True
    assert p2["plugin_gate_passed"] is True
    assert p2["standalone_gate_passed"] is True

    p3 = report["pillars"]["pillar_3_keyless_agy_transport_and_canary"]
    assert p3["live_canary"]["executed"] is False
    assert p3["live_canary"]["mode"] == "OFFLINE_EXPLICIT"

    assert live_canary_main(["--repo-root", str(REPO_ROOT), "--offline", "--json"]) == 0


def test_live_canary_candidates_resolve_strictly_from_provider_profiles_ssot() -> None:
    from tools.hitl_governance import load_approved_provider_models

    approved = load_approved_provider_models(REPO_ROOT)
    candidates = _resolve_live_canary_candidates(REPO_ROOT, agy_bin="/nonexistent/agy")
    assert len(candidates) >= 2
    assert all(c in approved for c in candidates), f"Unregistered canary model(s): {set(candidates) - approved}"


def test_vector_mcp_probe_fails_closed_when_chroma_path_missing(tmp_path: Path) -> None:
    bad_env = {
        "PYTHONPATH": f"{REPO_ROOT}:{REPO_ROOT / 'resume_graph_engine' / 'src'}:{REPO_ROOT / 'outreach_engine' / 'src'}",
        "VECTOR_DB_CHROMA_PATH": str(tmp_path / "missing_chroma"),
        "PATH": "/usr/bin:/bin",
    }
    res = _probe_vector_db_mcp_stdio(REPO_ROOT, env_override=bad_env)
    assert res["passed"] is False
    assert any("vector_stats returned error" in g or "list_collections returned error" in g for g in res["gaps"])


def test_keyless_canary_fails_closed_when_cli_binary_unconfigured(monkeypatch: pytest.MonkeyPatch) -> None:
    import infrastructure.sdks_mcps.agy_cli_transport as tr

    monkeypatch.setenv("AGY_CLI_BIN", "")
    monkeypatch.setattr(tr, "DEFAULT_MACOS_AGY_HELPER_PATHS", ("/nonexistent/agy_helper_bin",))
    res = _probe_keyless_agy_transport_readiness(REPO_ROOT, live_canary=True, offline=False)
    assert res["passed"] is False
    assert any("not ready" in g for g in res["gaps"])


def test_mock_reachability_scanner_enforces_mr012_and_mr013_and_passes_live_repo(tmp_path: Path) -> None:
    # 1. Live repository passes with 0 violations
    code, violations = run_audit(REPO_ROOT, quiet=True)
    assert code == 0, violations
    assert violations == []

    # 2. Counterfactual MR012: Mock* class, mock brief constant, and canned fallback function in production
    planted_bridge = tmp_path / "outreach_engine" / "src" / "apps_lic" / "bad_bridge.py"
    planted_bridge.parent.mkdir(parents=True)
    planted_bridge.write_text(
        '_CANONICAL_MOCK_BRIEF = "fake"\n'
        "class MockAppsResearchBridge:\n"
        "    pass\n"
        "def _default_grounded_touches():\n"
        "    return []\n",
        encoding="utf-8",
    )
    mr12_hits = audit_production_file(planted_bridge, tmp_path)
    assert sum(1 for h in mr12_hits if "MR012" in h) == 3

    # 3. Counterfactual MR013: Echo MCP server stub under tools/mcp/
    planted_mcp = tmp_path / "tools" / "mcp" / "echo_stub_server.py"
    planted_mcp.parent.mkdir(parents=True)
    planted_mcp.write_text(
        "def handle_mcp_request(request):\n"
        "    if request.get('method') == 'tools/call':\n"
        "        return {'jsonrpc': '2.0', 'result': {'content': [{'type': 'text', 'text': 'ok'}]}}\n"
        "    return {}\n",
        encoding="utf-8",
    )
    mr13_hits = audit_production_file(planted_mcp, tmp_path)
    assert any("MR013" in h for h in mr13_hits), mr13_hits
