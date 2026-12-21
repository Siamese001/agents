#!/usr/bin/env python3
"""Live Keyless Canary, MCP Stdio Server, Graph Portal & Sequential Release-Gate Auditor (Agent 7/7).

Executes unmocked, fail-closed certification across 4 pillars:
1. Vector DB MCP Stdio Server (`tools/mcp/vector_db_server.py`): live ChromaDB 1024-d collections + local BGE-M3 search + unknown-tool rejection.
2. Interactive Graph Explorer Portal (`scripts/serve_agents_graph_portal.py` & `tools/verify_graph_explorer_gate.py`): live ephemeral localhost HTTP route verification + active port-8081 verification + plugin/standalone WCAG & firewall parity.
3. Keyless headless OpenAI CLI Transport & Live Model Canary (`infrastructure/sdks_mcps/openai_cli_transport.py`
   `run_openai_cli`, ChatGPT sign-in, no API key; models from `drafting_model_ssot.APPROVED_OPENAI_CLI_JUDGE_MODELS`):
   executed by default unless `--offline` is explicitly set. One strict-schema call at low effort, passing on the
   first approved model that answers (quota and rate-limit errors move to the next model). The receipt records model
   requested, usage, latency, thread id, tool items (must be 0) and files written (must be 0); input tokens above
   `OPENAI_CLI_TRIMMED_INPUT_TOKEN_CEILING` fail the canary. The served model cannot be confirmed through the OpenAI CLI, so the
   receipt states that gap instead of comparing a reported model.
4. Sequential Authoritative Release Gate (`tools/verify_release_gate.py --no-write --json`).
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import importlib.util
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import threading
import time
from typing import Any, Sequence
import urllib.error
import urllib.request

DEFAULT_REPO_ROOT = Path(__file__).resolve().parents[1]
if str(DEFAULT_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(DEFAULT_REPO_ROOT))

from tools.bounded_execution import (  # noqa: E402
    BoundedResult,
    HostGateLease,
    classify_failure_output,
    describe_host_load,
    failure_tail,
    host_load_snapshot,
    install_stack_dump_handler,
    remaining_budget,
    run_bounded,
)
from tools.verify_release_gate import release_gate_inner_sum_s  # noqa: E402
from infrastructure.sdks_mcps.openai_cli_transport import (  # noqa: E402
    OPENAI_CLI_TRIMMED_INPUT_TOKEN_CEILING,
    TRANSPORT_ID as OPENAI_CLI_TRANSPORT_ID,
    OpenAICliQuotaExhaustedError,
    OpenAICliResult,
    OpenAICliStrayFileError,
    OpenAICliToolUseError,
    OpenAICliUnavailable,
    OpenAICliTransportError,
    openai_cli_identity,
    openai_cli_ready,
    run_openai_cli,
)
from infrastructure.sdks_mcps.drafting_model_ssot import (  # noqa: E402
    APPROVED_OPENAI_CLI_JUDGE_MODELS,
    UnapprovedJudgeModelError,
)

# Timeout SSOT for the canary (R-SSOT, R-NEST). Every bounded call is min(cap, inherited deadline - margin), and a
# timeout becomes a pillar gap with a stack tail (R-CONTAIN) instead of an uncaught TimeoutExpired.
# Cold start under host contention: ~15s of imports plus a 65s BGE-M3 load at load average ~35 (12/09). The probe
# must hold the server's full model-load cap plus the search step, or a slow load starves the search.
VECTOR_DB_PROBE_TIMEOUT_S = 210
GRAPH_EXPLORER_GATE_TIMEOUT_S = 60
# Whole live OpenAI CLI canary, every candidate included (one trimmed call took about 5s on 12/18).
LIVE_OPENAI_CLI_CANARY_BUDGET_S = 180
# A candidate is not started with less time than this left in the canary budget.
OPENAI_CLI_CANARY_MIN_CALL_BUDGET_S = 5
RELEASE_GATE_TIMEOUT_MARGIN_S = 60
RELEASE_GATE_PROBE_TIMEOUT_S = release_gate_inner_sum_s() + RELEASE_GATE_TIMEOUT_MARGIN_S
CANARY_REPORT_MARGIN_S = 10
FAILURE_TAIL_CHARS = 4000
HOST_GATE_LEASE_NAME = "agents-live-canary"

# Pillar 3 report key, read by tools/run_sidecar.py to park the sidecar when the OpenAI CLI is offline.
OPENAI_CLI_CANARY_PILLAR = "pillar_3_keyless_openai_cli_transport_and_canary"
OPENAI_CLI_CANARY_PROMPT = 'Return strictly valid JSON: {"canary": "ok"}.'
OPENAI_CLI_CANARY_SCHEMA: dict[str, Any] = {
    "type": "object",
    "required": ["canary"],
    "properties": {"canary": {"type": "string", "enum": ["ok"]}},
    "additionalProperties": False,
}
OPENAI_CLI_CANARY_EXPECTED_OUTPUT: dict[str, str] = {"canary": "ok"}
OPENAI_CLI_CANARY_EFFORT = "low"
# Recorded in every live receipt in place of a served-model check (see openai_cli_transport "Known gaps").
OPENAI_CLI_SERVED_MODEL_GAP = (
    "not verified: codex exec --json events carry no model id and --ephemeral writes no session file, so the "
    "served model cannot be confirmed; only the approved-list check before launch and the CLI's unknown-model "
    "warning (which fails the call) apply"
)


def _bounded_cap(cap_s: float) -> float:
    """R-NEST: a child gets its cap, clipped to the inherited deadline minus the time this report still needs."""
    return remaining_budget(float(cap_s), margin_s=CANARY_REPORT_MARGIN_S)


def _timeout_gap(label: str, res: BoundedResult) -> str:
    return (
        f"{label} timed out after {res.duration_s:.0f}s (rc {res.rc}); process group killed, stack tail recorded; "
        f"host {describe_host_load(host_load_snapshot())}"
    )


def _explorer_gate_failure_gap(label: str, res: BoundedResult) -> str:
    """Name what failed from the gate's JSON report: a VM probe timeout reads as a timeout, not a traceback."""
    try:
        doc = json.loads(res.stdout_tail)
    except json.JSONDecodeError:
        doc = None
    if not isinstance(doc, dict) or not isinstance(doc.get("violations"), list):
        return f"{label} failed (rc={res.rc}): {(res.stderr_tail or res.stdout_tail)[:240]}"
    kind = "timed out" if doc.get("timed_out") else "failed"
    violations = "; ".join(str(v) for v in doc["violations"])
    return f"{label} {kind} (rc={res.rc}, {doc.get('duration_s', '?')}s): {violations[:600]}"


def _release_gate_failure_gap(label: str, res: BoundedResult) -> str:
    """List the release gate's FAILED checks and say which of them hit a timeout inside (e.g. pytest-timeout)."""
    try:
        doc = json.loads(res.stdout_tail)
    except json.JSONDecodeError:
        doc = None
    checks = doc.get("checks") if isinstance(doc, dict) else None
    if not isinstance(checks, list):
        return f"{label} failed (rc={res.rc}): {(res.stderr_tail or res.stdout_tail)[-400:]}"
    failed: list[str] = []
    for check in checks:
        if not isinstance(check, dict) or check.get("status") == "PASSED":
            continue
        verdict = classify_failure_output("\n".join(str(v) for v in check.get("violations") or []))
        why = {"timeout": "timed out", "timeout_and_failure": "timed out and failed"}.get(verdict["kind"], "failed")
        evidence = " | ".join([*verdict["timeout_evidence"][:2], *verdict["other_failure_evidence"][:2]])
        detail = f"{why}: {evidence}" if evidence else why
        failed.append(f"{check.get('check_name')} [{detail}; {check.get('duration_seconds')}s]")
    return f"{label} failed (rc={res.rc}); FAILED checks: {'; '.join(failed) or 'none listed'}"


def _resolve_primary_repo_root(repo_root: Path) -> Path:
    try:
        proc = subprocess.run(
            ["git", "-C", str(repo_root), "rev-parse", "--git-common-dir"],
            capture_output=True,
            text=True,
            shell=False,
            timeout=5,
            check=False,
        )
        if proc.returncode == 0 and proc.stdout.strip():
            common = Path(proc.stdout.strip())
            resolved = (common if common.is_absolute() else (repo_root / common)).resolve()
            if resolved.name == ".git":
                return resolved.parent
    except (OSError, subprocess.SubprocessError):
        return repo_root.resolve()
    return repo_root.resolve()


def _build_mcp_vector_env(repo_root: Path) -> dict[str, str]:
    env = dict(os.environ)
    mcp_cfg = repo_root / ".mcp.json"
    if mcp_cfg.is_file():
        try:
            doc = json.loads(mcp_cfg.read_text(encoding="utf-8"))
            v_env = ((doc.get("mcpServers") or {}).get("vector_db") or {}).get("env") or {}
            for k, v in v_env.items():
                env[str(k)] = str(v)
        except (OSError, json.JSONDecodeError) as exc:
            env["VECTOR_DB_MCP_CONFIG_ERROR"] = str(exc)

    primary_root = _resolve_primary_repo_root(repo_root)
    for cand_root in (repo_root, primary_root):
        chroma_cand = cand_root / "resume_graph_engine" / "data" / "cache" / "chromadb"
        if (chroma_cand / "chroma.sqlite3").is_file():
            env["VECTOR_DB_CHROMA_PATH"] = str(chroma_cand.resolve())
            break
    env["PYTHONPATH"] = f"{repo_root}:{repo_root / 'resume_graph_engine' / 'src'}:{repo_root / 'outreach_engine' / 'src'}"
    return env


def _probe_vector_db_mcp_stdio(repo_root: Path, *, env_override: dict[str, str] | None = None) -> dict[str, Any]:
    gaps: list[str] = []
    srv = repo_root / "tools" / "mcp" / "vector_db_server.py"
    if not srv.is_file():
        return {"passed": False, "gaps": ["Missing tools/mcp/vector_db_server.py"]}

    env = dict(env_override) if env_override is not None else _build_mcp_vector_env(repo_root)
    if env.get("VECTOR_DB_MCP_CONFIG_ERROR"):
        gaps.append(f".mcp.json parse failure: {env['VECTOR_DB_MCP_CONFIG_ERROR']}")
    requests_ndjson = "\n".join(
        [
            json.dumps({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}}),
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
            json.dumps(
                {
                    "jsonrpc": "2.0",
                    "id": 6,
                    "method": "tools/call",
                    "params": {"name": "__counterfactual_unknown_tool__", "arguments": {}},
                }
            ),
        ]
    ) + "\n"

    res = run_bounded(
        [sys.executable, "-u", str(srv)],
        timeout_s=_bounded_cap(VECTOR_DB_PROBE_TIMEOUT_S),
        label="vector_db_server.py MCP stdio probe",
        cwd=repo_root,
        env=env,
        input_text=requests_ndjson,
        tail_bytes=1024 * 1024,
    )
    stack_tail = ""
    if res.timed_out:
        gaps.append(_timeout_gap("vector_db_server.py", res))
        stack_tail = failure_tail(res, max_chars=FAILURE_TAIL_CHARS)
    elif res.rc != 0:
        gaps.append(f"vector_db_server.py exited {res.rc}: {res.stderr_tail.strip()[:240]}")
        stack_tail = failure_tail(res, max_chars=FAILURE_TAIL_CHARS)

    lines = [ln.strip() for ln in (res.stdout_tail or "").splitlines() if ln.strip()]
    stats_summary: dict[str, Any] = {}
    search_hits = 0
    if len(lines) != 6:
        gaps.append(f"vector_db_server.py returned {len(lines)} JSON-RPC responses (expected 6)")
    else:
        try:
            r1, r2, r3, r4, r5, r6 = (json.loads(ln) for ln in lines)
            if (r1.get("result") or {}).get("serverInfo", {}).get("name") != "vector_db":
                gaps.append("vector_db_server initialize missing serverInfo.name == 'vector_db'")
            tool_names = {t.get("name") for t in (r2.get("result") or {}).get("tools", []) if isinstance(t, dict)}
            required_tools = {"vector_stats", "list_collections", "vector_search"}
            if not required_tools.issubset(tool_names):
                gaps.append(f"vector_db_server tools/list missing required tools {sorted(required_tools - tool_names)}")

            res_stats = r3.get("result") or {}
            if res_stats.get("isError"):
                gaps.append(f"vector_stats returned error: {(res_stats.get('content') or [{}])[0].get('text', '')[:200]}")
            else:
                stats_payload = json.loads(((res_stats.get("content") or [{}])[0]).get("text") or "{}")
                stats_summary = {
                    "chroma_exists": bool(stats_payload.get("chroma_exists")),
                    "total_vectors": int(stats_payload.get("total_vectors") or 0),
                    "expected_dimension": stats_payload.get("expected_dimension"),
                    "embedding_model_resolved": bool(stats_payload.get("embedding_model_resolved")),
                }
                if not stats_summary["chroma_exists"]:
                    gaps.append("vector_stats reported chroma_exists == False")
                if stats_summary["expected_dimension"] != 1024:
                    gaps.append(f"vector_stats expected_dimension={stats_summary['expected_dimension']} (expected 1024)")
                if not stats_summary["embedding_model_resolved"]:
                    gaps.append("vector_stats reported local BGE-M3 embedding_model_resolved == False")

            res_cols = r4.get("result") or {}
            if res_cols.get("isError"):
                gaps.append(f"list_collections returned error: {(res_cols.get('content') or [{}])[0].get('text', '')[:200]}")
            else:
                cols_payload = json.loads(((res_cols.get("content") or [{}])[0]).get("text") or "{}")
                by_name = {c.get("name"): c for c in (cols_payload.get("collections") or []) if isinstance(c, dict)}
                fv = by_name.get("fact_vectors")
                if not fv:
                    gaps.append("list_collections missing canonical 'fact_vectors' collection")
                else:
                    if int(fv.get("count") or 0) < 300:
                        gaps.append(f"fact_vectors collection count too low: {fv.get('count')} (< 300)")
                    if fv.get("dimension") != 1024:
                        gaps.append(f"fact_vectors dimension mismatch: {fv.get('dimension')} (expected 1024)")

            res_search = r5.get("result") or {}
            if res_search.get("isError"):
                gaps.append(f"vector_search returned error: {(res_search.get('content') or [{}])[0].get('text', '')[:200]}")
            else:
                search_payload = json.loads(((res_search.get("content") or [{}])[0]).get("text") or "{}")
                hits = search_payload.get("hits") or []
                search_hits = len(hits)
                if search_payload.get("query_dimension") != 1024 or search_hits == 0:
                    gaps.append(
                        f"vector_search invalid result (dim={search_payload.get('query_dimension')}, hits={search_hits})"
                    )

            res_unknown = r6.get("result") or {}
            if not res_unknown.get("isError"):
                gaps.append("vector_db_server failed counterfactual unknown-tool rejection (echo stub behavior)")
        except (json.JSONDecodeError, KeyError, TypeError, ValueError) as exc:
            gaps.append(f"vector_db_server emitted malformed JSON-RPC payload: {exc}")

    return {
        "passed": len(gaps) == 0,
        "gaps": gaps,
        "responses_verified": len(lines),
        "vector_stats": stats_summary,
        "search_hits_verified": search_hits,
        "returncode": res.rc,
        "timed_out": res.timed_out,
        "duration_seconds": res.duration_s,
        "failure_tail": stack_tail,
    }


def _http_request(url: str, *, method: str = "GET", body: bytes | None = None, timeout: float = 10.0) -> tuple[int, str]:
    req = urllib.request.Request(url, data=body, method=method)
    if body is not None:
        req.add_header("Content-Type", "application/json")
        req.add_header("Content-Length", str(len(body)))
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return int(resp.status), resp.read().decode("utf-8", errors="replace")
    except urllib.error.HTTPError as exc:
        return int(exc.code), exc.read().decode("utf-8", errors="replace")


def _exercise_portal_http_endpoints(base_url: str, label: str) -> tuple[list[str], int]:
    from tools._standalone_graph_quality_gate import FIREWALL_BLOCKLISTS

    gaps: list[str] = []
    routes_checked = 0

    try:
        st, raw_health = _http_request(f"{base_url}/healthz")
        routes_checked += 1
        health = json.loads(raw_health) if st == 200 else {}
        if st != 200 or health.get("status") != "ok" or health.get("repo") != "agents":
            gaps.append(f"{label} /healthz failed (status={st}, payload={raw_health[:160]})")
            return gaps, routes_checked
        if int(health.get("total_nodes") or 0) < 800 or int(health.get("total_edges") or 0) < 4000:
            gaps.append(f"{label} /healthz underpopulated graph: {health}")

        st_g, html_graph = _http_request(f"{base_url}/graph")
        routes_checked += 1
        if st_g != 200 or 'id="graphCanvas"' not in html_graph or "/api/v1/bootstrap" not in html_graph:
            gaps.append(f"{label} /graph shell missing graphCanvas or bootstrap endpoint (status={st_g})")
        for forbidden in FIREWALL_BLOCKLISTS["port_8081"]:
            if forbidden in html_graph:
                gaps.append(f"{label} /graph leaked forbidden cross-repo token '{forbidden}'")
                break

        st_e, html_exp = _http_request(f"{base_url}/explorer")
        routes_checked += 1
        if st_e != 200 or '"opmodel"' not in html_exp:
            gaps.append(f"{label} /explorer shell failed opmodel check (status={st_e})")

        st_b, raw_boot = _http_request(f"{base_url}/api/v1/bootstrap")
        routes_checked += 1
        boot = json.loads(raw_boot) if st_b == 200 else {}
        if st_b != 200 or int(boot.get("total_nodes") or 0) < 800 or len(boot.get("skills") or []) < 200:
            gaps.append(f"{label} /api/v1/bootstrap invalid dataset (status={st_b})")

        st_l, raw_lens = _http_request(f"{base_url}/api/v1/lens/backbone")
        routes_checked += 1
        lens = json.loads(raw_lens) if st_l == 200 else {}
        if st_l != 200 or not (15 <= int(lens.get("node_count") or 0) <= 35):
            gaps.append(f"{label} /api/v1/lens/backbone unexpected node_count={lens.get('node_count')} (status={st_l})")

        hop_counts: list[int] = []
        root_id = "identity_amit_ayer_governed_ai_platform_leader"
        for h in (1, 2, 3):
            st_n, raw_node = _http_request(f"{base_url}/api/v1/node/{root_id}?hops={h}")
            routes_checked += 1
            node_payload = json.loads(raw_node) if st_n == 200 else {}
            if st_n != 200 or node_payload.get("hops") != h:
                gaps.append(f"{label} /api/v1/node/{root_id}?hops={h} failed (status={st_n})")
            hop_counts.append(int(node_payload.get("node_count") or 0))
        if len(hop_counts) == 3 and not (0 < hop_counts[0] < hop_counts[1] < hop_counts[2]):
            gaps.append(f"{label} /api/v1/node multi-hop growth failed: {hop_counts}")

        st_s, raw_srch = _http_request(f"{base_url}/api/v1/search?q=slalom")
        routes_checked += 1
        srch = json.loads(raw_srch) if st_s == 200 else {}
        if st_s != 200 or int(srch.get("count") or 0) <= 0:
            gaps.append(f"{label} /api/v1/search?q=slalom returned 0 results (status={st_s})")

        st_t, _ = _http_request(f"{base_url}/api/v1/telemetry", method="POST", body=b'{"event":"audit"}')
        routes_checked += 1
        if st_t != 204:
            gaps.append(f"{label} POST /api/v1/telemetry returned {st_t} (expected 204)")

        st_f, _ = _http_request(f"{base_url}/api/v1/forbidden_write", method="POST", body=b"{}")
        routes_checked += 1
        if st_f != 403:
            gaps.append(f"{label} POST /api/v1/forbidden_write returned {st_f} (expected 403)")
    except (OSError, json.JSONDecodeError, ValueError) as exc:
        gaps.append(f"{label} HTTP probe failed: {type(exc).__name__}: {exc}")

    return gaps, routes_checked


def _is_tcp_port_listening(host: str, port: int, timeout: float = 0.75) -> bool:
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def _load_portal_factory(portal_script: Path) -> Any:
    spec = importlib.util.spec_from_file_location("_audit_serve_agents_graph_portal", portal_script)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"Cannot load module spec from {portal_script}")
    mod = importlib.util.module_from_spec(spec)
    sys.modules["_audit_serve_agents_graph_portal"] = mod
    spec.loader.exec_module(mod)
    return mod.create_agents_graph_portal_server


def _probe_graph_explorer_and_portal(repo_root: Path, *, active_port: int = 8081) -> dict[str, Any]:
    gaps: list[str] = []
    portal_script = repo_root / "scripts" / "serve_agents_graph_portal.py"
    if not portal_script.is_file():
        return {"passed": False, "gaps": ["Missing scripts/serve_agents_graph_portal.py"]}

    gate_script = repo_root / "tools" / "verify_graph_explorer_gate.py"
    if not gate_script.is_file():
        return {"passed": False, "gaps": ["Missing tools/verify_graph_explorer_gate.py"]}

    ephemeral_verified = False
    routes_checked = 0
    try:
        create_server = _load_portal_factory(portal_script)
        server = create_server(host="127.0.0.1", port=0)
        bound_port = int(server.server_address[1])
        srv_thread = threading.Thread(target=server.serve_forever, daemon=True)
        srv_thread.start()
        try:
            eph_gaps, routes_checked = _exercise_portal_http_endpoints(
                f"http://127.0.0.1:{bound_port}",
                "ephemeral_portal",
            )
            gaps.extend(eph_gaps)
            ephemeral_verified = len(eph_gaps) == 0 and routes_checked >= 11
        finally:
            server.shutdown()
            server.server_close()
            srv_thread.join(timeout=5.0)
    except Exception as exc:  # guardian: allow-broad-exception -- record ephemeral portal server startup/runtime failure
        gaps.append(f"Failed to start or verify ephemeral serve_agents_graph_portal.py: {type(exc).__name__}: {exc}")

    port_active = _is_tcp_port_listening("127.0.0.1", active_port)
    port_verified: bool | None = None
    port_external_non_portal = False
    if port_active:
        try:
            st_h, raw_h = _http_request(f"http://127.0.0.1:{active_port}/healthz", timeout=3.0)
            h_doc = json.loads(raw_h) if st_h == 200 else {}
        except (OSError, json.JSONDecodeError, ValueError):
            st_h, h_doc = 0, {}
        if isinstance(h_doc, dict) and "repo" not in h_doc and st_h in (200, 404):
            # Another unrelated host tool without Graph Portal `repo` identity occupies the port;
            # never terminate external processes (INV-REPO-SCOPED-CONVERSATION-ISOLATION).
            port_external_non_portal = True
        else:
            live_gaps, _ = _exercise_portal_http_endpoints(
                f"http://127.0.0.1:{active_port}",
                f"port_{active_port}_portal",
            )
            gaps.extend(live_gaps)
            port_verified = len(live_gaps) == 0

    # Run both default (core-governance plugin when installed) and standalone quality gates
    failure_tails: dict[str, str] = {}
    proc_plugin = run_bounded(
        [sys.executable, str(gate_script)],
        timeout_s=_bounded_cap(GRAPH_EXPLORER_GATE_TIMEOUT_S),
        label="verify_graph_explorer_gate.py (plugin)",
        cwd=repo_root,
        tail_bytes=1024 * 1024,
    )
    plugin_passed = proc_plugin.ok
    if proc_plugin.timed_out:
        gaps.append(_timeout_gap("verify_graph_explorer_gate.py (plugin)", proc_plugin))
    elif not plugin_passed:
        gaps.append(_explorer_gate_failure_gap("verify_graph_explorer_gate.py (plugin)", proc_plugin))
    if not plugin_passed:
        failure_tails["plugin"] = failure_tail(proc_plugin, max_chars=FAILURE_TAIL_CHARS)

    proc_standalone = run_bounded(
        [sys.executable, str(gate_script), "--standalone"],
        timeout_s=_bounded_cap(GRAPH_EXPLORER_GATE_TIMEOUT_S),
        label="verify_graph_explorer_gate.py --standalone",
        cwd=repo_root,
        tail_bytes=1024 * 1024,
    )
    standalone_passed = proc_standalone.ok
    if proc_standalone.timed_out:
        gaps.append(_timeout_gap("verify_graph_explorer_gate.py --standalone", proc_standalone))
    elif not standalone_passed:
        gaps.append(_explorer_gate_failure_gap("verify_graph_explorer_gate.py --standalone", proc_standalone))
    if not standalone_passed:
        failure_tails["standalone"] = failure_tail(proc_standalone, max_chars=FAILURE_TAIL_CHARS)

    if plugin_passed and standalone_passed:
        try:
            p_doc = json.loads(proc_plugin.stdout_tail)
            s_doc = json.loads(proc_standalone.stdout_tail)
            if (p_doc.get("vm_metrics") or {}).get("counts") != (s_doc.get("vm_metrics") or {}).get("counts"):
                gaps.append("Plugin vs standalone Graph Explorer VM hop counts diverged")
        except json.JSONDecodeError as exc:
            gaps.append(f"verify_graph_explorer_gate.py emitted invalid JSON: {exc}")

    primary_root = _resolve_primary_repo_root(repo_root)
    exported_html = primary_root / "artifacts" / "explorer" / "interactive_knowledge_graph.html"
    local_html = repo_root / "artifacts" / "explorer" / "interactive_knowledge_graph.html"
    html_present = local_html.is_file() or exported_html.is_file()
    if not html_present:
        gaps.append("Missing exported artifacts/explorer/interactive_knowledge_graph.html")

    return {
        "passed": len(gaps) == 0,
        "gaps": gaps,
        "ephemeral_portal_verified": ephemeral_verified,
        "routes_checked": routes_checked,
        f"port_{active_port}_active": port_active,
        f"port_{active_port}_verified": port_verified,
        f"port_{active_port}_occupied_by_non_portal": port_external_non_portal,
        "explorer_gate_passed": plugin_passed and standalone_passed,
        "plugin_gate_passed": plugin_passed,
        "standalone_gate_passed": standalone_passed,
        "exported_html_present": html_present,
        "failure_tails": failure_tails,
    }


def _openai_cli_canary_candidates() -> list[str]:
    """Approved OpenAI CLI judge models in a stable (sorted) order: the only models the canary may call."""
    return sorted(APPROVED_OPENAI_CLI_JUDGE_MODELS)


def _openai_cli_canary_receipt(res: OpenAICliResult, *, tried: list[str], quota_exhausted: list[str]) -> dict[str, Any]:
    usage = dict(res.usage or {})
    return {
        "executed": True,
        "mode": "LIVE_KEYLESS_DEFAULT",
        "transport": res.transport,
        "status": res.status,
        "model_requested": res.model_requested,
        "judge_model_label": res.judge_model_label,
        "effort": res.effort,
        "model_reported": res.model_reported,
        "served_model_verified": False,
        "served_model_gap": OPENAI_CLI_SERVED_MODEL_GAP,
        "structured_output": res.structured_output,
        "thread_id": res.thread_id,
        # The judge sign-in the call ran on: plan type, email domain and pass/fail only.
        "sign_in": dict(res.sign_in),
        "usage": usage,
        "input_tokens": usage.get("input_tokens"),
        "input_token_ceiling": OPENAI_CLI_TRIMMED_INPUT_TOKEN_CEILING,
        "duration_seconds": res.duration_seconds,
        "queue_wait_seconds": res.queue_wait_seconds,
        "tool_items": 0,  # run_openai_cli raises OpenAICliToolUseError on any tool item in the stream
        "files_written": 0,  # run_openai_cli raises OpenAICliStrayFileError on any file in its working directory
        "warnings": list(res.warnings),
        "candidates_tried": list(tried),
        "quota_exhausted_candidates": list(quota_exhausted),
        "marginal_api_cost_usd": 0.0,
    }


def _openai_cli_canary_receipt_gaps(receipt: dict[str, Any]) -> list[str]:
    """Checks on a call run_openai_cli accepted: the expected answer, a thread id, and input tokens under the ceiling."""
    gaps: list[str] = []
    model = receipt.get("model_requested")
    if receipt.get("status") != "SUCCESS":
        gaps.append(f"Live keyless OpenAI CLI canary returned non-SUCCESS status on {model}: {receipt.get('status')}")
    if receipt.get("structured_output") != OPENAI_CLI_CANARY_EXPECTED_OUTPUT:
        gaps.append(
            f"Live keyless OpenAI CLI canary returned unexpected structured_output on {model}: "
            f"{receipt.get('structured_output')!r}"
        )
    if not str(receipt.get("thread_id") or "").strip():
        gaps.append(f"Live keyless OpenAI CLI canary returned an empty thread id on {model}")
    input_tokens = receipt.get("input_tokens")
    if not isinstance(input_tokens, int) or isinstance(input_tokens, bool):
        gaps.append(f"Live keyless OpenAI CLI canary usage has no input token count on {model}: {receipt.get('usage')!r}")
    elif input_tokens > OPENAI_CLI_TRIMMED_INPUT_TOKEN_CEILING:
        gaps.append(
            f"Live keyless OpenAI CLI canary used {input_tokens} input tokens on {model}, above the "
            f"{OPENAI_CLI_TRIMMED_INPUT_TOKEN_CEILING} ceiling (OPENAI_CLI_TRIMMED_INPUT_TOKEN_CEILING): this OpenAI CLI "
            "probably ignores a harness trim setting"
        )
    return gaps


def _run_live_openai_cli_canary(candidates: list[str]) -> tuple[dict[str, Any], list[str]]:
    """One strict-schema call per candidate until one answers; quota and rate-limit errors move to the next."""
    receipt: dict[str, Any] = {"executed": False, "mode": "LIVE_KEYLESS_DEFAULT", "transport": OPENAI_CLI_TRANSPORT_ID}
    gaps: list[str] = []
    tried: list[str] = []
    quota_exhausted: list[str] = []
    deadline = time.monotonic() + _bounded_cap(LIVE_OPENAI_CLI_CANARY_BUDGET_S)
    for model in candidates:
        call_budget = int(deadline - time.monotonic())
        if call_budget < OPENAI_CLI_CANARY_MIN_CALL_BUDGET_S:
            gaps.append(
                f"Live keyless OpenAI CLI canary budget ({LIVE_OPENAI_CLI_CANARY_BUDGET_S}s) exhausted before candidate {model!r}"
            )
            break
        tried.append(model)
        try:
            res = run_openai_cli(
                OPENAI_CLI_CANARY_PROMPT,
                model,
                json_schema=OPENAI_CLI_CANARY_SCHEMA,
                effort=OPENAI_CLI_CANARY_EFFORT,
                timeout_s=call_budget,
            )
        except OpenAICliQuotaExhaustedError as exc:
            quota_exhausted.append(f"{model}: {exc}")
            continue
        except (OpenAICliTransportError, UnapprovedJudgeModelError) as exc:
            receipt.update(model_requested=model, error=f"{type(exc).__name__}: {exc}")
            if isinstance(exc, OpenAICliToolUseError):
                receipt["tool_items"] = "1+"
            if isinstance(exc, OpenAICliStrayFileError):
                receipt["files_written"] = "1+"
            gaps.append(f"Live keyless OpenAI CLI canary failed on {model}: {type(exc).__name__}: {exc}")
            break
        receipt = _openai_cli_canary_receipt(res, tried=tried, quota_exhausted=quota_exhausted)
        gaps.extend(_openai_cli_canary_receipt_gaps(receipt))
        break
    else:
        if quota_exhausted:
            gaps.append(
                f"Live keyless OpenAI CLI canary quota-exhausted across all {len(quota_exhausted)} candidates: "
                + "; ".join(quota_exhausted)
            )
    receipt.setdefault("candidates_tried", tried)
    receipt.setdefault("quota_exhausted_candidates", quota_exhausted)
    return receipt, gaps


def _probe_keyless_openai_cli_transport_and_canary(*, live_canary: bool = True, offline: bool = False) -> dict[str, Any]:
    """Pillar 3: a genuine OpenAI CLI is configured and, unless offline, one live keyless judge-style call passes."""
    gaps: list[str] = []
    ready, reason = openai_cli_ready()
    # Identity of the CLI the canary runs: the real executable behind the ChatGPT app's wrapper, never PATH.
    cli_identity: dict[str, str] = {}
    if ready:
        try:
            cli_identity = openai_cli_identity()
        except (OpenAICliUnavailable, OSError) as exc:
            gaps.append(f"OpenAI CLI identity unavailable: {type(exc).__name__}: {exc}")
    candidates = _openai_cli_canary_candidates()
    if not candidates:
        gaps.append("Zero approved OpenAI CLI judge models in drafting_model_ssot.APPROVED_OPENAI_CLI_JUDGE_MODELS")
    execute_live = bool(live_canary and not offline)
    live_probe_result: dict[str, Any] = {
        "executed": False,
        "mode": "LIVE_KEYLESS_DEFAULT" if execute_live else "OFFLINE_EXPLICIT",
        "transport": OPENAI_CLI_TRANSPORT_ID,
    }
    if execute_live:
        if not ready:
            gaps.append(f"Live keyless OpenAI CLI not ready: {reason}")
        elif candidates:
            live_probe_result, live_gaps = _run_live_openai_cli_canary(candidates)
            gaps.extend(live_gaps)

    return {
        "passed": len(gaps) == 0,
        "gaps": gaps,
        "openai_cli_ready": ready,
        "openai_cli_reason": reason,
        "openai_cli_identity": cli_identity,
        "candidates": candidates,
        "live_canary": live_probe_result,
    }


def _probe_sequential_release_gate(repo_root: Path, *, run_release_gate: bool = False) -> dict[str, Any]:
    gate_script = repo_root / "tools" / "verify_release_gate.py"
    if not gate_script.is_file():
        return {"passed": False, "gaps": ["Missing tools/verify_release_gate.py"], "executed": False}
    if not run_release_gate:
        return {"passed": True, "gaps": [], "executed": False, "gate_script_present": True}

    proc = run_bounded(
        [sys.executable, str(gate_script), "--root", str(repo_root), "--no-write", "--json"],
        timeout_s=_bounded_cap(RELEASE_GATE_PROBE_TIMEOUT_S),
        label="verify_release_gate.py --no-write",
        cwd=repo_root,
        tail_bytes=4 * 1024 * 1024,
    )
    gaps: list[str] = []
    checks_total = 0
    receipt_digest = ""
    stack_tail = ""
    if proc.timed_out:
        gaps.append(_timeout_gap("verify_release_gate.py --no-write", proc))
        stack_tail = failure_tail(proc, max_chars=FAILURE_TAIL_CHARS)
    elif proc.rc != 0:
        gaps.append(_release_gate_failure_gap("verify_release_gate.py --no-write", proc))
        stack_tail = failure_tail(proc, max_chars=FAILURE_TAIL_CHARS)
    else:
        try:
            payload = json.loads(proc.stdout_tail)
            checks_total = len(payload.get("checks") or [])
            receipt_digest = str(payload.get("receipt_digest") or "")
            if not payload.get("all_passed") or payload.get("status") != "PASSED":
                gaps.append(f"verify_release_gate.py JSON reported non-PASSED status: {payload.get('status')}")
            if checks_total < 9 or len(receipt_digest) != 64:
                gaps.append(
                    f"verify_release_gate.py incomplete receipt (checks={checks_total}, digest_len={len(receipt_digest)})"
                )
        except json.JSONDecodeError as exc:
            gaps.append(f"verify_release_gate.py emitted invalid JSON: {exc}")

    return {
        "passed": len(gaps) == 0,
        "gaps": gaps,
        "executed": True,
        "returncode": proc.rc,
        "timed_out": proc.timed_out,
        "duration_seconds": proc.duration_s,
        "checks_verified": checks_total,
        "receipt_digest": receipt_digest,
        "failure_tail": stack_tail,
    }


def _contained_pillar(name: str, probe: Any) -> dict[str, Any]:
    """R-CONTAIN: one pillar's crash becomes that pillar's gap; the other pillars still run and report."""
    try:
        return probe()
    except Exception as exc:  # guardian: allow-broad-exception -- a crashed probe is recorded as its own pillar gap
        return {"passed": False, "gaps": [f"{name} probe crashed: {type(exc).__name__}: {exc}"], "crashed": True}


def run_live_canary_release_audit(
    repo_root: Path | None = None,
    *,
    live_canary: bool = True,
    offline: bool = False,
    run_release_gate: bool = False,
) -> dict[str, Any]:
    """Execute Agent 7/7 certification probes across MCP stdio, Graph Portal, keyless canary, and release gate."""
    root = Path(repo_root or DEFAULT_REPO_ROOT).resolve()
    effective_live = bool(live_canary and not offline)
    pillars = {
        "pillar_1_vector_db_mcp_stdio": _contained_pillar(
            "pillar_1_vector_db_mcp_stdio", lambda: _probe_vector_db_mcp_stdio(root)
        ),
        "pillar_2_graph_explorer_and_portal": _contained_pillar(
            "pillar_2_graph_explorer_and_portal", lambda: _probe_graph_explorer_and_portal(root)
        ),
        OPENAI_CLI_CANARY_PILLAR: _contained_pillar(
            OPENAI_CLI_CANARY_PILLAR,
            lambda: _probe_keyless_openai_cli_transport_and_canary(
                live_canary=effective_live,
                offline=not effective_live,
            ),
        ),
        "pillar_4_sequential_release_gate": _contained_pillar(
            "pillar_4_sequential_release_gate",
            lambda: _probe_sequential_release_gate(
                root,
                run_release_gate=run_release_gate,
            ),
        ),
    }
    all_gaps = [g for p in pillars.values() for g in p.get("gaps", [])]
    passing = sum(1 for p in pillars.values() if p.get("passed"))
    is_clean = len(all_gaps) == 0
    return {
        "schema_version": "agents.live_canary_release_audit.v3",
        "timestamp_utc": datetime.now(timezone.utc).isoformat(),
        "repo_root": str(root),
        "live_canary_requested": effective_live,
        "offline_mode": not effective_live,
        "release_gate_requested": run_release_gate,
        "status": "PASS" if is_clean else "FAIL",
        "is_clean": is_clean,
        "passing_pillars": passing,
        "total_pillars": len(pillars),
        "total_gaps": len(all_gaps),
        "gaps": all_gaps,
        "pillars": pillars,
    }


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Live Keyless Canary, MCP Portal & Release Gate Auditor.")
    parser.add_argument("--repo-root", type=Path, default=DEFAULT_REPO_ROOT)
    parser.add_argument(
        "--preflight-readiness",
        action="store_true",
        help="Execute MCP stdio, live HTTP Graph Portal, and live keyless canary certification.",
    )
    parser.add_argument(
        "--live-canary",
        action="store_true",
        default=True,
        help="Execute the live keyless OpenAI CLI canary (ChatGPT sign-in, no API key; enabled by default).",
    )
    parser.add_argument(
        "--offline",
        action="store_true",
        help="Explicitly skip the live keyless OpenAI CLI model call in headless/unauthenticated CI environments.",
    )
    parser.add_argument("--run-release-gate", action="store_true", help="Execute sequential verify_release_gate.py --no-write.")
    parser.add_argument("--json", action="store_true", help="Emit JSON report.")
    args = parser.parse_args(argv)

    effective_live = bool(args.live_canary and not args.offline)
    report = run_live_canary_release_audit(
        args.repo_root,
        live_canary=effective_live,
        offline=args.offline,
        run_release_gate=args.run_release_gate,
    )
    if args.json:
        print(json.dumps(report, indent=2))
    else:
        print(
            f"[{report['status']}] Live Canary & Release Certification: "
            f"{report['passing_pillars']}/{report['total_pillars']} pillars passing (gaps={report['total_gaps']})"
        )
        for g in report["gaps"]:
            print(f"  - {g}", file=sys.stderr)
    return 0 if report["is_clean"] else 1


if __name__ == "__main__":
    install_stack_dump_handler()
    # R-LEASE at the script entry point (inherited under the readiness gate); in-process callers of main() skip it.
    with HostGateLease(HOST_GATE_LEASE_NAME):
        _rc = main()
    raise SystemExit(_rc)
