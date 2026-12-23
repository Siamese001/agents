"""Unmocked stdio JSON-RPC integration tests for Agents Graph Hygiene Studio MCP App Server v4."""
from __future__ import annotations

import json
from pathlib import Path
import re
import subprocess
import sys

REPO_ROOT = Path(__file__).resolve().parents[2]
PLUGIN_ROOT = Path.home() / ".gemini" / "config" / "plugins" / "02-agent-graph-hygiene"
SERVER_SCRIPT = PLUGIN_ROOT / "mcp" / "graph_hygiene_server.py"
BUILT_HTML = PLUGIN_ROOT / "mcp" / "ui" / "studio_app.html"


def _send_mcp_batch(requests: list[dict], *, data_dir: Path) -> list[dict]:
    stdin_payload = "\n".join(json.dumps(r) for r in requests) + "\n"
    proc = subprocess.run(
        [sys.executable, "-u", str(SERVER_SCRIPT), "--data-dir", str(data_dir)],
        input=stdin_payload,
        capture_output=True,
        text=True,
        shell=False,
        timeout=60,
        check=True,
    )
    return [json.loads(ln) for ln in proc.stdout.splitlines() if ln.strip()]


def test_studio_v4_tools_bundle_state_and_fail_closed_promotion_guards(tmp_path: Path) -> None:
    assert BUILT_HTML.is_file(), "Studio v4 HTML bundle missing"
    html_text = BUILT_HTML.read_text(encoding="utf-8")
    assert "<title>Career &amp; Evidence Graph Studio" in html_text
    assert "app_judge_item" in html_text
    assert "app_create_worktree" in html_text
    assert "app_promote_to_main" in html_text
    assert "app_full_audit_start" in html_text
    assert "app_full_audit_status" in html_text

    # Isolated synthetic worktree directory with zero judge receipts so this test stays
    # deterministic even after the real feature worktree seals its own PR promotion receipt.
    fake_unverified_wt = tmp_path / ".worktrees" / "fake_unverified_wt"
    fake_unverified_wt.mkdir(parents=True, exist_ok=True)
    fake_main_root = tmp_path / "fake_main_root"
    fake_main_root.mkdir(parents=True, exist_ok=True)

    resps = _send_mcp_batch(
        [
            {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}},
            {"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}},
            {"jsonrpc": "2.0", "id": 3, "method": "resources/read", "params": {"uri": "ui://agents-graph-hygiene/app.html"}},
            {
                "jsonrpc": "2.0",
                "id": 4,
                "method": "tools/call",
                "params": {"name": "app_get_state", "arguments": {"repo_root": str(REPO_ROOT), "force_rescan": False}},
            },
            {
                "jsonrpc": "2.0",
                "id": 5,
                "method": "tools/call",
                "params": {
                    "name": "app_promote_to_main",
                    "arguments": {"repo_root": str(fake_unverified_wt), "confirm_merge_to_main": False},
                },
            },
            {
                "jsonrpc": "2.0",
                "id": 6,
                "method": "tools/call",
                "params": {
                    "name": "app_promote_to_main",
                    "arguments": {"repo_root": str(fake_unverified_wt), "confirm_merge_to_main": True},
                },
            },
            {
                "jsonrpc": "2.0",
                "id": 7,
                "method": "tools/call",
                "params": {
                    "name": "app_promote_to_main",
                    "arguments": {"repo_root": str(fake_main_root), "confirm_merge_to_main": True},
                },
            },
        ],
        data_dir=tmp_path / "studio_data",
    )
    by_id = {r["id"]: r for r in resps}

    # 1. Version 4.0.0 initialize
    assert by_id[1]["result"]["serverInfo"]["version"] == "4.0.0"

    # 2. All 12 MCP tools exposed
    tool_names = {t["name"] for t in by_id[2]["result"]["tools"]}
    assert {
        "open_graph_hygiene_studio",
        "show_graph_hygiene_studio",
        "app_get_state",
        "app_save_item_decision",
        "app_save_cluster_decision",
        "app_rescan",
        "app_dry_run",
        "app_apply_approved",
        "app_judge_item",
        "app_judge_cluster",
        "app_create_worktree",
        "app_promote_to_main",
        "app_full_audit_start",
        "app_full_audit_status",
    }.issubset(tool_names)

    # 3. Resource serves built v4 HTML cleanly
    res_html = by_id[3]["result"]["contents"][0]["text"]
    assert "<title>Career &amp; Evidence Graph Studio" in res_html

    # 4. State carries promotion_status and zero fake council_debate
    state = by_id[4]["result"]["structuredContent"]
    assert state["status"] == "READY"
    assert "promotion_status" in state
    assert "run_provenance" in state
    prov = state["run_provenance"]
    assert {"last_quick_scan_utc", "last_full_audit", "last_agent_run", "automation_enabled"}.issubset(prov.keys())
    assert re.fullmatch(r"v4\.\d+", state["audit"]["studio_enrich_version"])
    for c in state["audit"]["hitl_clusters"]:
        assert "council_debate" not in c
        assert c["judge_metadata"]["panel_mode"] == "judge_v3_two_stage_cached"

    # 5. app_promote_to_main fails closed without explicit confirmation
    assert by_id[5]["result"].get("isError") is True
    assert "Explicit operator confirmation required" in by_id[5]["result"]["content"][0]["text"]

    # 6. app_promote_to_main fails closed without valid 2-family receipt (even when confirm=True)
    assert by_id[6]["result"].get("isError") is True
    assert "Missing 2-family hash-bound Judge v3 promotion receipt" in by_id[6]["result"]["content"][0]["text"]

    # 7. app_promote_to_main fails closed when targeting primary main (non-worktree)
    assert by_id[7]["result"].get("isError") is True
    assert "isolated feature worktree" in by_id[7]["result"]["content"][0]["text"]

    # 8. State carries full freshness fingerprint + ui_build_sha + auto-refresh metadata
    fp_initial = str(state.get("state_fingerprint") or "")
    assert len(fp_initial) == 24
    assert len(str(state.get("ui_build_sha") or "")) == 16
    assert str(state.get("refreshed_at_utc") or "").endswith("Z")

    # 9. Passing matching known_fingerprint returns UNCHANGED fast-path cleanly
    unchanged_resps = _send_mcp_batch(
        [
            {
                "jsonrpc": "2.0",
                "id": 10,
                "method": "tools/call",
                "params": {
                    "name": "app_get_state",
                    "arguments": {
                        "repo_root": str(REPO_ROOT),
                        "force_rescan": False,
                        "known_fingerprint": fp_initial,
                    },
                },
            },
            {
                "jsonrpc": "2.0",
                "id": 11,
                "method": "tools/call",
                "params": {
                    "name": "app_get_state",
                    "arguments": {
                        "repo_root": str(REPO_ROOT),
                        "force_rescan": False,
                        "known_fingerprint": "000000000000000000000000",
                    },
                },
            },
        ],
        data_dir=tmp_path / "studio_data",
    )
    u_by_id = {r["id"]: r for r in unchanged_resps}
    assert u_by_id[10]["result"]["structuredContent"]["status"] == "UNCHANGED"
    assert u_by_id[10]["result"]["structuredContent"]["state_fingerprint"] == fp_initial
    assert u_by_id[11]["result"]["structuredContent"]["status"] == "READY"
    assert u_by_id[11]["result"]["structuredContent"]["state_fingerprint"] == fp_initial


def test_studio_v4_hot_reload_dispatcher_reloads_updated_server_module(tmp_path: Path) -> None:
    import importlib.util

    spec = importlib.util.spec_from_file_location("_ghs_test_mod", str(SERVER_SCRIPT))
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)

    dummy_server = tmp_path / "dummy_server.py"
    dummy_server.write_text(
        "def handle_mcp_request(req, *, data_dir):\n"
        "    return {'jsonrpc': '2.0', 'id': req.get('id'), 'result': {'rev': 1}}\n",
        encoding="utf-8",
    )
    disp = mod._HotReloadDispatcher(dummy_server)
    # Force initial load from dummy_server by bumping signature mismatch
    disp._sig = (0, 0, "")
    r1 = disp.dispatch({"id": 1, "method": "ping"}, data_dir=tmp_path)
    assert r1 is not None and r1["result"]["rev"] == 1
    assert disp._reload_count == 1

    # Update file on disk and verify next dispatch transparently hot-reloads rev 2
    dummy_server.write_text(
        "def handle_mcp_request(req, *, data_dir):\n"
        "    return {'jsonrpc': '2.0', 'id': req.get('id'), 'result': {'rev': 2, 'fresh': True}}\n",
        encoding="utf-8",
    )
    r2 = disp.dispatch({"id": 2, "method": "ping"}, data_dir=tmp_path)
    assert r2 is not None and r2["result"]["rev"] == 2 and r2["result"]["fresh"] is True
    assert disp._reload_count == 2


def test_three_way_workbench_action_parity_and_counterfactual_drift_block(tmp_path: Path) -> None:
    import importlib.util

    parity_file = next(
        (
            p
            for p in (
                Path.home()
                / ".gemini"
                / "config"
                / "plugins"
                / "core-governance"
                / ".worktrees"
                / "graph-hygiene-optional-full-audit"
                / "mcp"
                / "graph_hygiene_contract_parity.py",
                Path.home() / ".gemini" / "config" / "plugins" / "core-governance" / "mcp" / "graph_hygiene_contract_parity.py",
                Path.home()
                / ".gemini"
                / "config"
                / "plugins"
                / "core-governance"
                / ".worktrees"
                / "feat_graph_hygiene_4action_parity"
                / "mcp"
                / "graph_hygiene_contract_parity.py",
            )
            if p.is_file()
        ),
        None,
    )
    assert parity_file is not None, "graph_hygiene_contract_parity.py missing"
    spec = importlib.util.spec_from_file_location("_gh_parity_test", str(parity_file))
    assert spec is not None and spec.loader is not None
    pmod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(pmod)

    # Nominal 3-way parity across Workbenches 1, 2, 3 and agents contract + prompt must PASS
    res = pmod.audit_workbench_action_parity(REPO_ROOT)
    assert res["status"] == "PASS", f"Parity violations: {res['violations']}"
    assert res["violations"] == []

    # Counterfactual tamper: inject an unknown required flag into a temp contract copy -> must FAIL (exit 1)
    orig_contract = json.loads((REPO_ROOT / "config" / "governance" / "graph_hygiene_action_contract.json").read_text(encoding="utf-8"))
    tampered = json.loads(json.dumps(orig_contract))
    tampered["actions"]["rescan"]["required_flags"].append("--nonexistent-drift-flag")
    bad_contract_path = tmp_path / "tampered_contract.json"
    bad_contract_path.write_text(json.dumps(tampered, indent=2), encoding="utf-8")

    proc = subprocess.run(
        [
            sys.executable,
            str(parity_file),
            "--repo-root",
            str(REPO_ROOT),
            "--contract-path",
            str(bad_contract_path),
            "--json",
        ],
        capture_output=True,
        text=True,
        shell=False,
        timeout=30,
        check=False,
    )
    assert proc.returncode == 1
    out = json.loads(proc.stdout)
    assert out["status"] == "FAIL"
    assert any("--nonexistent-drift-flag" in v for v in out["violations"])


def test_rescan_never_overwrites_agent_audit_and_full_audit_tools_poll_cleanly(tmp_path: Path) -> None:
    import os
    import time

    fake_repo = tmp_path / "isolated_agents_repo"
    (fake_repo / "tools").mkdir(parents=True)
    (fake_repo / "config" / "governance").mkdir(parents=True)
    (fake_repo / "resume_graph_engine" / "artifacts" / "apps_rg" / "fact_inventory").mkdir(parents=True)
    (fake_repo / "resume_graph_engine" / "src" / "apps_rg" / "fact_inventory").mkdir(parents=True)

    # Minimal valid SQLite + ledger + stub audit + stub full-audit runner
    import sqlite3

    db_path = (
        fake_repo / "resume_graph_engine" / "artifacts" / "apps_rg" / "fact_inventory" / "augmented_skills_graph.sqlite"
    )
    conn = sqlite3.connect(str(db_path))
    conn.execute(
        "CREATE TABLE graph_nodes (node_id TEXT PRIMARY KEY, node_type TEXT, label TEXT, description TEXT, employer TEXT)"
    )
    conn.execute(
        "CREATE TABLE graph_edges (edge_id TEXT PRIMARY KEY, source_node_id TEXT, target_node_id TEXT, rationale TEXT)"
    )
    conn.commit()
    conn.close()
    (fake_repo / "resume_graph_engine" / "src" / "apps_rg" / "fact_inventory" / "master_skills_arsenal_ledger.json").write_text(
        json.dumps({"skill_rows": []}),
        encoding="utf-8",
    )
    (fake_repo / "config" / "governance" / "graph_hygiene_action_contract.json").write_text(
        (REPO_ROOT / "config" / "governance" / "graph_hygiene_action_contract.json").read_text(encoding="utf-8"),
        encoding="utf-8",
    )
    (fake_repo / "tools" / "audit_graph_hygiene_and_consolidation.py").write_text(
        "import json\n"
        "print(json.dumps({'timestamp_utc': '2026-12-04T17:30:00Z', 'status': 'PASS', 'is_clean': True, "
        "'pre_promotion_regression_gates': {'status': 'PASS'}, 'hitl_clusters': []}))\n",
        encoding="utf-8",
    )
    (fake_repo / "tools" / "run_graph_hygiene_full_audit.py").write_text(
        "import argparse, json, pathlib\n"
        "p = argparse.ArgumentParser()\n"
        "p.add_argument('--repo-root'); p.add_argument('--producer'); p.add_argument('--job-id')\n"
        "p.add_argument('--include-tests', action='store_true'); p.add_argument('--json', action='store_true')\n"
        "a, _ = p.parse_known_args()\n"
        "out = pathlib.Path(a.repo_root) / '.local' / 'graph_hygiene' / 'full_audit'\n"
        "out.mkdir(parents=True, exist_ok=True)\n"
        "rec = {'run_id': a.job_id or 'j1', 'job_id': a.job_id or 'j1', 'producer': 'button', 'status': 'COMPLETE', "
        "'overall_status': 'PASS', 'started_at_utc': '2026-12-04T17:31:00Z', 'finished_at_utc': '2026-12-04T17:31:01Z', "
        "'checks': [], 'groups': {'graph_hygiene': {'status': 'PASS'}, 'retrieval_qrels': {'status': 'PASS'}}}\n"
        "(out / 'progress.json').write_text(json.dumps(rec), encoding='utf-8')\n"
        "(out / 'latest.json').write_text(json.dumps(rec), encoding='utf-8')\n"
        "print(json.dumps(rec))\n",
        encoding="utf-8",
    )

    fake_cfg = tmp_path / "antigravity_config.json"
    fake_cfg.write_text(
        json.dumps({"sidecars": {"agents-graph-retrieval-qrels-assurance": {"enabled": False}}}),
        encoding="utf-8",
    )
    cfg_before = fake_cfg.read_text(encoding="utf-8")

    # Pre-seed an older agent artifact and ensure app_rescan NEVER overwrites it
    agent_art = fake_repo / ".local" / "graph_hygiene" / "latest_agent_audit.json"
    agent_art.parent.mkdir(parents=True, exist_ok=True)
    sentinel_text = json.dumps({"sentinel_agent_only": True, "timestamp_utc": "2026-11-29T15:01:23Z"})
    agent_art.write_text(sentinel_text, encoding="utf-8")

    env = dict(os.environ, AGENTS_GRAPH_HYGIENE_CONFIG_JSON=str(fake_cfg))
    data_dir = tmp_path / "plugin_data"

    def _call(reqs: list[dict]) -> list[dict]:
        p = subprocess.run(
            [sys.executable, "-u", str(SERVER_SCRIPT), "--data-dir", str(data_dir)],
            input="\n".join(json.dumps(r) for r in reqs) + "\n",
            capture_output=True,
            text=True,
            shell=False,
            timeout=30,
            env=env,
            check=True,
        )
        return [json.loads(ln) for ln in p.stdout.splitlines() if ln.strip()]

    # 1. app_rescan must NOT overwrite .local/graph_hygiene/latest_agent_audit.json
    res_scan = _call(
        [
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "tools/call",
                "params": {"name": "app_rescan", "arguments": {"repo_root": str(fake_repo)}},
            }
        ]
    )[0]["result"]["structuredContent"]
    assert agent_art.read_text(encoding="utf-8") == sentinel_text
    assert res_scan["run_provenance"]["automation_enabled"] is False
    assert res_scan["run_provenance"]["last_agent_run"] is None
    assert fake_cfg.read_text(encoding="utf-8") == cfg_before

    # 2. app_full_audit_start returns in < 2s with job_id, then app_full_audit_status reflects completion
    t0 = time.monotonic()
    started = _call(
        [
            {
                "jsonrpc": "2.0",
                "id": 2,
                "method": "tools/call",
                "params": {
                    "name": "app_full_audit_start",
                    "arguments": {"repo_root": str(fake_repo), "include_tests": False},
                },
            }
        ]
    )[0]["result"]["structuredContent"]
    assert (time.monotonic() - t0) < 2.0
    assert started["status"] == "FULL_AUDIT_STATUS"
    assert started["job_id"].startswith("button-")

    final_status = None
    for _ in range(30):
        st = _call(
            [
                {
                    "jsonrpc": "2.0",
                    "id": 3,
                    "method": "tools/call",
                    "params": {"name": "app_full_audit_status", "arguments": {"repo_root": str(fake_repo)}},
                }
            ]
        )[0]["result"]["structuredContent"]
        if not st["is_running"] and st.get("receipt") and st["receipt"].get("status") == "COMPLETE":
            final_status = st
            break
        time.sleep(0.1)

    assert final_status is not None
    assert final_status["receipt"]["overall_status"] == "PASS"
    assert agent_art.read_text(encoding="utf-8") == sentinel_text
