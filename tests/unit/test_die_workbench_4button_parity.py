"""Unmocked stdio JSON-RPC integration tests for Workbench 3 (03-die-graph-hygiene) 4-button parity."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
import subprocess
import sys

PLUGIN_ROOT = Path.home() / ".gemini" / "config" / "plugins" / "03-die-graph-hygiene"
SERVER_SCRIPT = PLUGIN_ROOT / "mcp" / "adjudication_workbench_server.py"
BUILT_HTML = PLUGIN_ROOT / "mcp" / "ui" / "workbench_app.html"


def _send_batch(requests: list[dict], *, data_dir: Path) -> list[dict]:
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


def _make_synthetic_queue(base_graph: Path) -> dict:
    graph_sha = hashlib.sha256(base_graph.read_bytes()).hexdigest()
    return {
        "schema": "die.adjudication_queue.v1",
        "queue_id": "q-synth-001",
        "base_generation_id": "gen_0001",
        "base_graph_sha256": graph_sha,
        "source_package_sha256": "a" * 64,
        "audience_scope": "nee_delivery",
        "groups": [
            {
                "group_id": "grp_orphans",
                "title": "Orphan Workstreams",
                "rationale": "Review isolated workstream nodes.",
            }
        ],
        "catalogs": {
            "parent_workstreams": [{"id": "ws_parent_1", "label": "Core Platform"}],
            "stakeholders": [],
        },
        "items": [
            {
                "item_id": "item_001",
                "group_id": "grp_orphans",
                "parent_cluster_id": "CLUSTER-ORPHAN",
                "archetype": "topology_link_or_archive",
                "subject": {
                    "target_id": "node_orphan_1",
                    "label": "Standalone Migration Stream",
                    "context_digest": "b" * 16,
                },
                "options": [
                    {"option_id": "archive", "action_kind": "ARCHIVE_NODE", "label": "Archive node"},
                    {"option_id": "keep", "action_kind": "KEEP_ACTIVE_INTENTIONAL", "label": "Keep standalone"},
                ],
            }
        ],
    }


def test_workbench3_exposes_4button_tools_html_and_enforces_worktree_and_drift_locks(tmp_path: Path) -> None:
    assert BUILT_HTML.is_file(), "Workbench 3 HTML bundle missing"
    html_text = BUILT_HTML.read_text(encoding="utf-8")
    for token in ("btnNewWorktree", "btnRescan", "btnDryRun", "btnApply", "btnPromote"):
        assert token in html_text, f"Missing UI button id {token} in workbench_app.html"

    # Build a synthetic isolated worktree layout with stub remediation runner
    wt_root = tmp_path / ".worktrees" / "synth_die_wt"
    (wt_root / "tools").mkdir(parents=True, exist_ok=True)
    rt_dir = wt_root / ".local" / "dual_pipeline"
    rt_dir.mkdir(parents=True, exist_ok=True)
    db_file = rt_dir / "graph.sqlite"
    db_file.write_bytes(b"synthetic-die-graph-v1")

    rem_script = wt_root / "tools" / "apply_graph_hygiene_remediation.py"
    rem_script.write_text(
        "import json, sys\n"
        "mode = 'APPLY' if '--apply' in sys.argv else 'DRY_RUN'\n"
        "print(json.dumps({'status': 'PASS', 'mode': mode, 'mutated': mode == 'APPLY'}))\n",
        encoding="utf-8",
    )
    cron_script = wt_root / "tools" / "run_hygiene_agent_cron.py"
    cron_script.write_text("print('ok')\n", encoding="utf-8")

    q_path = rt_dir / "adjudication_queue.v1.json"
    q_path.write_text(json.dumps(_make_synthetic_queue(db_file)), encoding="utf-8")
    data_dir = tmp_path / "wb3_data"

    # Step 1: initialize, tools/list, resources/read, hydrate session, dry-run, and test unsealed apply block
    resps = _send_batch(
        [
            {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}},
            {"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}},
            {"jsonrpc": "2.0", "id": 3, "method": "resources/read", "params": {"uri": "ui://adjudication-workbench/app.html"}},
            {
                "jsonrpc": "2.0",
                "id": 4,
                "method": "tools/call",
                "params": {"name": "wb_get_session", "arguments": {"repo_root": str(wt_root), "queue_path": str(q_path)}},
            },
            {
                "jsonrpc": "2.0",
                "id": 5,
                "method": "tools/call",
                "params": {"name": "wb_dry_run", "arguments": {"repo_root": str(wt_root)}},
            },
            {
                "jsonrpc": "2.0",
                "id": 6,
                "method": "tools/call",
                "params": {"name": "wb_apply_approved", "arguments": {"repo_root": str(wt_root)}},
            },
            {
                "jsonrpc": "2.0",
                "id": 7,
                "method": "tools/call",
                "params": {"name": "wb_promote_to_main", "arguments": {"repo_root": str(wt_root), "confirm_merge_to_main": False}},
            },
        ],
        data_dir=data_dir,
    )
    by_id = {r["id"]: r for r in resps}

    tool_names = {t["name"] for t in by_id[2]["result"]["tools"]}
    assert {
        "wb_rescan",
        "wb_create_worktree",
        "wb_dry_run",
        "wb_apply_approved",
        "wb_promote_to_main",
        "wb_seal_session",
    }.issubset(tool_names)

    # Dry-run succeeds cleanly
    assert not by_id[5]["result"].get("isError")
    assert by_id[5]["result"]["structuredContent"]["last_dry_run"]["mode"] == "DRY_RUN"

    # Unsealed apply fails closed
    assert by_id[6]["result"].get("isError") is True
    assert "Seal completed decisions" in by_id[6]["result"]["content"][0]["text"]

    # Promote without confirm_merge_to_main=True fails closed
    assert by_id[7]["result"].get("isError") is True
    assert "confirm_merge_to_main=True" in by_id[7]["result"]["content"][0]["text"]

    # Step 2: Tamper with remediation script and verify drift_blocked + VERSION_DRIFT_BLOCKED on sealed Apply
    session_sha = by_id[4]["result"]["structuredContent"]["session_sha256"]
    ledger_path = Path(by_id[4]["result"]["structuredContent"]["ledger_path"])
    # Mark ledger sealed as if operator clicked Submit Completed Decisions in-pane
    ledger_doc = json.loads(ledger_path.read_text(encoding="utf-8"))
    ledger_doc["sealed_for_execution"] = True
    ledger_doc["session_status"] = "SEALED_SUBMITTED"
    ledger_path.write_text(json.dumps(ledger_doc, indent=2), encoding="utf-8")

    rem_script.write_text(
        "import json, sys\n"
        "# tampered runner\n"
        "print(json.dumps({'status': 'PASS', 'mode': 'APPLY', 'mutated': True}))\n",
        encoding="utf-8",
    )
    drift_resps = _send_batch(
        [
            {"jsonrpc": "2.0", "id": 20, "method": "tools/call", "params": {"name": "wb_get_session", "arguments": {"repo_root": str(wt_root), "queue_path": str(q_path)}}},
            {
                "jsonrpc": "2.0",
                "id": 22,
                "method": "tools/call",
                "params": {"name": "wb_apply_approved", "arguments": {"repo_root": str(wt_root)}},
            },
        ],
        data_dir=data_dir,
    )
    by_id2 = {r["id"]: r for r in drift_resps}
    assert session_sha
    assert by_id2[20]["result"]["structuredContent"]["drift_blocked"] is True
    assert by_id2[22]["result"].get("isError") is True
    assert "VERSION_DRIFT_BLOCKED" in by_id2[22]["result"]["content"][0]["text"]
