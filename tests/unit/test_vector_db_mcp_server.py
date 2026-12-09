"""Unmocked integration and counterfactual tests for tools/mcp/vector_db_server.py."""

from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys
import time

import chromadb
from chromadb.config import Settings
import pytest

from tools.bounded_execution import DEADLINE_ENV
from tools.live_canary_release_auditor import VECTOR_DB_PROBE_TIMEOUT_S
from tools.mcp.vector_db_server import handle_mcp_request

REPO_ROOT = Path(__file__).resolve().parents[2]
SERVER_SCRIPT = REPO_ROOT / "tools" / "mcp" / "vector_db_server.py"


def _load_mcp_vector_env() -> dict[str, str]:
    env = dict(os.environ)
    mcp_file = REPO_ROOT / ".mcp.json"
    if mcp_file.is_file():
        cfg = json.loads(mcp_file.read_text(encoding="utf-8"))
        v_env = ((cfg.get("mcpServers") or {}).get("vector_db") or {}).get("env") or {}
        for k, v in v_env.items():
            env[str(k)] = str(v)
    local_chroma = REPO_ROOT / "resume_graph_engine" / "data" / "cache" / "chromadb"
    if local_chroma.exists():
        env["VECTOR_DB_CHROMA_PATH"] = str(local_chroma.resolve())
    env["PYTHONPATH"] = f"{REPO_ROOT}:{REPO_ROOT / 'resume_graph_engine' / 'src'}:{REPO_ROOT / 'outreach_engine' / 'src'}"
    return env


# R-NEST: the live stdio run gets the canary's probe budget as an inherited deadline, so a cold BGE-M3 load on a
# contended host is clipped inside the server (isError) instead of the subprocess being killed first.
@pytest.mark.timeout(VECTOR_DB_PROBE_TIMEOUT_S + 30)
def test_vector_db_mcp_stdio_live_stats_collections_and_1024d_search() -> None:
    env = _load_mcp_vector_env()
    env[DEADLINE_ENV] = f"{time.time() + VECTOR_DB_PROBE_TIMEOUT_S:.3f}"
    ndjson = "\n".join(
        [
            json.dumps({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}}),
            json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized", "params": {}}),
            json.dumps({"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}}),
            json.dumps({"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "vector_stats", "arguments": {}}}),
            json.dumps({"jsonrpc": "2.0", "id": 4, "method": "tools/call", "params": {"name": "list_collections", "arguments": {}}}),
            json.dumps(
                {
                    "jsonrpc": "2.0",
                    "id": 5,
                    "method": "tools/call",
                    "params": {
                        "name": "vector_search",
                        "arguments": {
                            "collection_name": "fact_vectors",
                            "query_text": "enterprise AI platform architecture and governance",
                            "top_k": 3,
                        },
                    },
                }
            ),
            json.dumps({"jsonrpc": "2.0", "id": 6, "method": "tools/call", "params": {"name": "nonexistent_tool", "arguments": {}}}),
        ]
    ) + "\n"

    proc = subprocess.run(
        [sys.executable, "-u", str(SERVER_SCRIPT)],
        input=ndjson,
        capture_output=True,
        text=True,
        shell=False,
        timeout=VECTOR_DB_PROBE_TIMEOUT_S + 10,
        cwd=str(REPO_ROOT),
        env=env,
    )
    assert proc.returncode == 0, proc.stderr
    lines = [json.loads(ln) for ln in proc.stdout.splitlines() if ln.strip()]
    # Notification produces no output line -> 6 responses expected for IDs 1..6
    assert [r["id"] for r in lines] == [1, 2, 3, 4, 5, 6]

    init_res = lines[0]["result"]
    assert init_res["serverInfo"]["name"] == "vector_db"

    tool_names = {t["name"] for t in lines[1]["result"]["tools"]}
    assert {"vector_stats", "list_collections", "vector_search"}.issubset(tool_names)

    stats_res = lines[2]["result"]
    assert stats_res["isError"] is False
    stats_payload = json.loads(stats_res["content"][0]["text"])
    assert stats_payload["chroma_exists"] is True
    assert stats_payload["expected_dimension"] == 1024
    assert stats_payload["total_vectors"] >= 350
    assert stats_payload["embedding_model_resolved"] is True

    cols_res = lines[3]["result"]
    assert cols_res["isError"] is False
    cols_payload = json.loads(cols_res["content"][0]["text"])
    by_name = {c["name"]: c for c in cols_payload["collections"]}
    assert "fact_vectors" in by_name
    assert by_name["fact_vectors"]["count"] >= 350
    assert by_name["fact_vectors"]["dimension"] == 1024

    search_res = lines[4]["result"]
    assert search_res["isError"] is False, search_res
    search_payload = json.loads(search_res["content"][0]["text"])
    assert search_payload["query_dimension"] == 1024
    assert search_payload["hit_count"] == 3
    assert all(h["id"] and len(h["document"]) > 10 for h in search_payload["hits"])

    unknown_res = lines[5]["result"]
    assert unknown_res["isError"] is True
    assert "UNKNOWN_MCP_TOOL" in unknown_res["content"][0]["text"]


def test_vector_db_mcp_fails_closed_on_missing_path_and_384d_mismatch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # 1. Missing Chroma path fails closed instead of echoing chroma_exists=False as success
    monkeypatch.setenv("VECTOR_DB_CHROMA_PATH", str(tmp_path / "missing_chroma"))
    resp_missing = handle_mcp_request(
        {"jsonrpc": "2.0", "id": 10, "method": "tools/call", "params": {"name": "vector_stats", "arguments": {}}}
    )
    assert resp_missing is not None
    assert resp_missing["result"]["isError"] is True
    assert "VECTOR_DB_CHROMA_NOT_FOUND" in resp_missing["result"]["content"][0]["text"]

    # 2. 384-dim MiniLM-sized collection fails closed on 1024-dim BGE-M3 parity check
    bad_chroma_dir = tmp_path / "bad_384d_chroma"
    client = chromadb.PersistentClient(path=str(bad_chroma_dir), settings=Settings(anonymized_telemetry=False))
    col = client.create_collection(name="fact_vectors", metadata={"hnsw:space": "cosine"})
    col.add(ids=["bad_1"], embeddings=[[0.01] * 384], documents=["384-dim wrong vector"])

    monkeypatch.setenv("VECTOR_DB_CHROMA_PATH", str(bad_chroma_dir))
    resp_384 = handle_mcp_request(
        {"jsonrpc": "2.0", "id": 11, "method": "tools/call", "params": {"name": "list_collections", "arguments": {}}}
    )
    assert resp_384 is not None
    assert resp_384["result"]["isError"] is True
    assert "384-dim" in resp_384["result"]["content"][0]["text"]

    # 3. Unknown JSON-RPC method returns -32601 error
    resp_bad_method = handle_mcp_request({"jsonrpc": "2.0", "id": 12, "method": "resources/nonexistent"})
    assert resp_bad_method is not None
    assert resp_bad_method["error"]["code"] == -32601
