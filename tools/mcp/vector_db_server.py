#!/usr/bin/env python3
"""Repository-local Vector DB MCP Stdio Server for ChromaDB & local 1024-d BGE-M3 semantic search.

Honors root `.mcp.json` configuration (`VECTOR_DB_CHROMA_PATH`, `VECTOR_DB_EMBEDDING_MODEL`,
`VECTOR_DB_DEVICE`, `VECTOR_DB_ALLOW_MODEL_DOWNLOAD=0`, `HF_HUB_OFFLINE=1`, bounded timeouts,
and threadpool worker limits) with strict 1024-d BGE-M3 parity enforcement and zero echo stubs.
"""

from __future__ import annotations

from concurrent.futures import Future, TimeoutError as FuturesTimeoutError
import json
import math
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import threading
import time
from typing import Any, Dict

REPO_ROOT = Path(__file__).resolve().parents[2]
for _src_cand in (REPO_ROOT, REPO_ROOT / "resume_graph_engine" / "src", REPO_ROOT / "outreach_engine" / "src"):
    if _src_cand.is_dir() and str(_src_cand) not in sys.path:
        sys.path.insert(0, str(_src_cand))

from apps_rg.runtime.bge_embedding import BgeEmbeddingContractError, get_bge_runtime
from apps_rg.runtime.chroma_precomputed_collection import (
    EXPECTED_BGE_DIMENSION,
    assert_chroma_default_ef_forbidden,
    assert_collection_embedding_parity,
    get_precomputed_embeddings_collection_for_query,
    persistent_chroma_client,
)
from apps_rg.runtime.embedding_settings import CANONICAL_BGE_HF_ID, _resolve_local_bge_path
from tools.bounded_execution import remaining_budget

_WORKER_SEM_LOCK = threading.Lock()
_WORKER_SEMAPHORE: threading.BoundedSemaphore | None = None
_WORKER_LIMIT: int = 0
_ENCODE_SEM_LOCK = threading.Lock()
_ENCODE_SEMAPHORE = threading.BoundedSemaphore(2)
# Seconds kept back from the caller's deadline (AG_DEADLINE_EPOCH) so a timed-out step still returns an MCP
# isError response before the caller kills this process (R-NEST, R-CONTAIN).
VECTOR_DB_DEADLINE_MARGIN_S = 5.0
# Configured per-step caps (env-overridable). Their sum (slot wait, load, CPU-fallback load, encode, search)
# exceeds the canary's 210s probe; each step is therefore clipped to the remaining deadline at call time.
# The load cap covers a cold BGE-M3 load on a contended host (65s on MPS at load average ~35, 12/09).
VECTOR_DB_STEP_DEFAULTS_S: dict[str, float] = {
    "VECTOR_DB_ENCODE_QUEUE_WAIT_TIMEOUT": 90.0,
    "VECTOR_DB_MODEL_LOAD_TIMEOUT": 150.0,
    "VECTOR_DB_SEARCH_PER_COLLECTION_TIMEOUT": 15.0,
}


def _resolve_primary_repo_root(start: Path = REPO_ROOT) -> Path:
    try:
        proc = subprocess.run(
            ["git", "-C", str(start), "rev-parse", "--git-common-dir"],
            capture_output=True,
            text=True,
            shell=False,
            timeout=5,
            check=False,
        )
        if proc.returncode == 0 and proc.stdout.strip():
            common = Path(proc.stdout.strip())
            resolved = (common if common.is_absolute() else (start / common)).resolve()
            if resolved.name == ".git":
                return resolved.parent
    except (OSError, subprocess.SubprocessError):
        pass
    return start.resolve()


def _parse_positive_float(env_key: str, default: float) -> float:
    raw = os.environ.get(env_key, "").strip()
    if not raw:
        return default
    try:
        val = float(raw)
        return val if val > 0 and math.isfinite(val) else default
    except ValueError:
        return default


def _parse_positive_int(env_key: str, default: int, *, maximum: int = 16) -> int:
    raw = os.environ.get(env_key, "").strip()
    if not raw:
        return default
    try:
        val = int(raw)
        return max(1, min(maximum, val))
    except ValueError:
        return default


def _worker_semaphore() -> threading.BoundedSemaphore:
    global _WORKER_SEMAPHORE, _WORKER_LIMIT
    workers = _parse_positive_int("MCP_MAX_THREADPOOL_WORKERS", 2, maximum=8)
    with _WORKER_SEM_LOCK:
        if _WORKER_SEMAPHORE is None or _WORKER_LIMIT != workers:
            _WORKER_SEMAPHORE = threading.BoundedSemaphore(workers)
            _WORKER_LIMIT = workers
        return _WORKER_SEMAPHORE


def _step_budget(env_key: str) -> float:
    """R-NEST: the configured step cap clipped to the caller's remaining deadline minus the response margin."""
    configured = _parse_positive_float(env_key, VECTOR_DB_STEP_DEFAULTS_S[env_key])
    budget = remaining_budget(configured, margin_s=VECTOR_DB_DEADLINE_MARGIN_S)
    if budget <= 0.5:
        raise TimeoutError(f"{env_key}: caller deadline leaves {budget:.1f}s; step not started")
    return budget


def _run_bounded(fn: Any, timeout_s: float) -> Any:
    """Run `fn` on a daemon worker thread (at most MCP_MAX_THREADPOOL_WORKERS at once) for up to `timeout_s`.

    Daemon threads: an abandoned, still-running call can never block interpreter exit after stdin closes,
    which a ThreadPoolExecutor worker would (its threads are joined at shutdown).
    """
    deadline = time.monotonic() + float(timeout_s)
    sem = _worker_semaphore()
    if not sem.acquire(timeout=max(0.0, float(timeout_s))):
        raise TimeoutError(f"Timed out after {timeout_s:.1f}s waiting for a vector_db worker slot")
    fut: Future[Any] = Future()

    def _target() -> None:
        try:
            if fut.set_running_or_notify_cancel():
                try:
                    fut.set_result(fn())
                except BaseException as exc:  # guardian: allow-broad-exception -- relayed to the waiting caller via the future
                    fut.set_exception(exc)
        finally:
            sem.release()

    threading.Thread(target=_target, name="vector_db_mcp", daemon=True).start()
    try:
        return fut.result(timeout=max(0.0, deadline - time.monotonic()))
    except FuturesTimeoutError as exc:
        raise TimeoutError(f"Operation timed out after {timeout_s:.1f}s") from exc


def _apply_offline_and_chroma_guards() -> None:
    if os.environ.get("VECTOR_DB_ALLOW_MODEL_DOWNLOAD", "0").strip() in ("0", "false", "no", ""):
        os.environ.setdefault("HF_HUB_OFFLINE", "1")
        os.environ.setdefault("TRANSFORMERS_OFFLINE", "1")
    os.environ["APPS_RG_FORBID_CHROMA_DEFAULT_EF"] = "1"
    os.environ.setdefault("CHROMA_DISABLE_DEFAULT_EMBEDDING", "1")


def _resolve_effective_chroma_path() -> tuple[str, bool]:
    """Return (chroma_path_str, explicitly_configured)."""
    if "VECTOR_DB_CHROMA_PATH" in os.environ:
        raw = os.environ.get("VECTOR_DB_CHROMA_PATH", "").strip()
        return raw, True
    if os.environ.get("CHROMA_PERSIST_DIR", "").strip():
        return os.environ["CHROMA_PERSIST_DIR"].strip(), True
    mcp_cfg = REPO_ROOT / ".mcp.json"
    if mcp_cfg.is_file():
        try:
            doc = json.loads(mcp_cfg.read_text(encoding="utf-8"))
            cfg_path = (
                ((doc.get("mcpServers") or {}).get("vector_db") or {}).get("env") or {}
            ).get("VECTOR_DB_CHROMA_PATH", "")
            if cfg_path and Path(str(cfg_path)).exists():
                return str(Path(str(cfg_path)).resolve()), False
        except (OSError, json.JSONDecodeError):
            pass
    for base in (REPO_ROOT, _resolve_primary_repo_root(REPO_ROOT)):
        cand = base / "resume_graph_engine" / "data" / "cache" / "chromadb"
        if cand.is_dir():
            return str(cand.resolve()), False
    return str((REPO_ROOT / "resume_graph_engine" / "data" / "cache" / "chromadb").resolve()), False


def _inspect_collection_dimension(col: Any) -> int | None:
    try:
        peek = col.peek(limit=1)
    except Exception:  # guardian: allow-broad-exception -- Chroma peek varies across empty/corrupt segments
        return None
    embeddings = peek.get("embeddings") if isinstance(peek, dict) else None
    try:
        n_rows = len(embeddings) if embeddings is not None else 0
    except TypeError:
        n_rows = 0
    if n_rows == 0:
        return None
    try:
        return len(embeddings[0])
    except TypeError:
        return None


def _inspect_c03_sqlite_graph_summary() -> dict[str, Any]:
    for base in (REPO_ROOT, _resolve_primary_repo_root(REPO_ROOT)):
        db_file = base / "resume_graph_engine" / "artifacts" / "apps_rg" / "fact_inventory" / "augmented_skills_graph.sqlite"
        if db_file.is_file():
            try:
                conn = sqlite3.connect(f"file:{db_file}?mode=ro", uri=True, timeout=5.0)
                try:
                    uv_count = int(conn.execute("SELECT COUNT(*) FROM unit_vectors").fetchone()[0])
                    node_count = int(conn.execute("SELECT COUNT(*) FROM graph_nodes").fetchone()[0])
                finally:
                    conn.close()
                return {
                    "sqlite_graph_present": True,
                    "sqlite_graph_path": str(db_file.resolve()),
                    "unit_vectors_count": uv_count,
                    "graph_nodes_count": node_count,
                    "architecture_boundary": "separate_stores_reconciled_in_python_memory",
                }
            except sqlite3.Error:
                return {"sqlite_graph_present": True, "sqlite_graph_path": str(db_file.resolve())}
    return {"sqlite_graph_present": False}


def _open_verified_chroma_client() -> tuple[Any, Path]:
    _apply_offline_and_chroma_guards()
    assert_chroma_default_ef_forbidden()
    chroma_raw, _ = _resolve_effective_chroma_path()
    if not chroma_raw:
        raise ValueError("VECTOR_DB_CHROMA_PATH_MISSING: VECTOR_DB_CHROMA_PATH is empty.")
    chroma_dir = Path(chroma_raw).expanduser().resolve()
    sqlite_catalog = chroma_dir / "chroma.sqlite3"
    if not chroma_dir.is_dir() or not sqlite_catalog.is_file():
        raise FileNotFoundError(
            f"VECTOR_DB_CHROMA_NOT_FOUND: Missing ChromaDB directory or chroma.sqlite3 at {chroma_dir}"
        )
    return persistent_chroma_client(str(chroma_dir)), chroma_dir


def _tool_list_collections() -> dict[str, Any]:
    client, chroma_dir = _open_verified_chroma_client()
    raw_cols = client.list_collections()
    records: list[dict[str, Any]] = []
    for item in raw_cols:
        col_name = item if isinstance(item, str) else getattr(item, "name", str(item))
        col = get_precomputed_embeddings_collection_for_query(client, col_name)
        count = int(col.count())
        dim: int | None = None
        if count > 0:
            assert_collection_embedding_parity(col, expected_dim=EXPECTED_BGE_DIMENSION)
            dim = _inspect_collection_dimension(col)
        records.append(
            {
                "name": col_name,
                "id": str(getattr(col, "id", "")),
                "count": count,
                "dimension": dim,
                "metadata": dict(getattr(col, "metadata", None) or {}),
            }
        )
    records.sort(key=lambda r: r["name"])
    return {
        "status": "ok",
        "chroma_path": str(chroma_dir),
        "collection_count": len(records),
        "collections": records,
    }


def _resolve_bge_model_dir(model_name: str) -> tuple[str | None, bool, str]:
    for base in (REPO_ROOT, _resolve_primary_repo_root(REPO_ROOT)):
        m_path, m_ok, m_src = _resolve_local_bge_path(model_name, repo_root=base)
        if m_ok and m_path:
            return m_path, True, str(m_src)
    return None, False, "unavailable"


def _tool_vector_stats() -> dict[str, Any]:
    col_summary = _tool_list_collections()
    model_name = os.environ.get("VECTOR_DB_EMBEDDING_MODEL", CANONICAL_BGE_HF_ID).strip() or CANONICAL_BGE_HF_ID
    device = (
        os.environ.get("VECTOR_DB_DEVICE", "").strip()
        or os.environ.get("EMBEDDING_DEVICE", "").strip()
        or "mps"
    )
    model_path, model_resolved, model_source = _resolve_bge_model_dir(model_name)
    total_vectors = sum(int(c["count"]) for c in col_summary["collections"])
    return {
        "status": "ok",
        "tool": "vector_stats",
        "chroma_path": col_summary["chroma_path"],
        "chroma_exists": True,
        "collection_count": col_summary["collection_count"],
        "total_vectors": total_vectors,
        "expected_dimension": EXPECTED_BGE_DIMENSION,
        "collections": col_summary["collections"],
        "embedding_model": model_name,
        "embedding_model_resolved": model_resolved,
        "embedding_model_source": model_source,
        "embedding_model_path": model_path,
        "device": device,
        "offline_enforced": os.environ.get("HF_HUB_OFFLINE") == "1",
        "max_threadpool_workers": _parse_positive_int("MCP_MAX_THREADPOOL_WORKERS", 2, maximum=8),
        "c03_sqlite_graph_companion": _inspect_c03_sqlite_graph_summary(),
    }


def _encode_query_1024d(query_text: str, model_name: str) -> list[float]:
    model_path, model_resolved, _ = _resolve_bge_model_dir(model_name)
    if not model_resolved or not model_path:
        raise BgeEmbeddingContractError(
            f"Local BGE-M3 weights unresolved for '{model_name}'; HuggingFace downloads are forbidden."
        )
    req_device = (
        os.environ.get("VECTOR_DB_DEVICE", "").strip()
        or os.environ.get("EMBEDDING_DEVICE", "").strip()
        or None
    )
    prewarm = os.environ.get("VECTOR_DB_ENABLE_MODEL_PREWARM", "1").strip() not in ("0", "false", "no")

    with _ENCODE_SEM_LOCK:
        sem = _ENCODE_SEMAPHORE
    slot_wait = _step_budget("VECTOR_DB_ENCODE_QUEUE_WAIT_TIMEOUT")
    acquired = sem.acquire(timeout=slot_wait)
    if not acquired:
        raise TimeoutError(f"Timed out waiting {slot_wait:.1f}s for BGE encode slot")
    try:
        try:
            runtime = _run_bounded(
                lambda: get_bge_runtime(model_path=model_path, device=req_device, warmup=prewarm),
                timeout_s=_step_budget("VECTOR_DB_MODEL_LOAD_TIMEOUT"),
            )
        except TimeoutError:
            # A timed-out load means a contended host, not a broken device. The abandoned load keeps running and
            # registers its runtime for the next call, so a CPU reload would only compete with it for the same
            # cores and starve the encode and search steps of the remaining deadline. Only device errors fall back.
            raise
        except (RuntimeError, BgeEmbeddingContractError, OSError):
            if req_device and req_device != "cpu":
                runtime = _run_bounded(
                    lambda: get_bge_runtime(model_path=model_path, device="cpu", warmup=prewarm),
                    timeout_s=_step_budget("VECTOR_DB_MODEL_LOAD_TIMEOUT"),
                )
            else:
                raise
        vecs = _run_bounded(
            lambda: runtime.encode([query_text], batch_size=1),
            timeout_s=_step_budget("VECTOR_DB_ENCODE_QUEUE_WAIT_TIMEOUT"),
        )
    finally:
        sem.release()

    if not vecs or len(vecs[0]) != EXPECTED_BGE_DIMENSION:
        got_dim = len(vecs[0]) if vecs else 0
        raise BgeEmbeddingContractError(
            f"Expected {EXPECTED_BGE_DIMENSION}-d BGE-M3 query vector, got {got_dim}-d"
        )
    return [float(x) for x in vecs[0]]


def _tool_vector_search(arguments: Dict[str, Any]) -> dict[str, Any]:
    query_text = str(arguments.get("query_text") or arguments.get("query") or "").strip()
    if not query_text:
        raise ValueError("VECTOR_SEARCH_QUERY_REQUIRED: 'query_text' must be a non-empty string.")
    collection_name = str(arguments.get("collection_name") or "fact_vectors").strip() or "fact_vectors"
    raw_top_k = arguments.get("top_k", 5)
    try:
        top_k = max(1, min(50, int(raw_top_k)))
    except (TypeError, ValueError) as exc:
        raise ValueError(f"Invalid top_k={raw_top_k!r}") from exc
    where_filter = arguments.get("where")
    if where_filter is not None and not isinstance(where_filter, dict):
        raise ValueError("'where' filter must be a JSON object when provided.")

    client, chroma_dir = _open_verified_chroma_client()
    col = get_precomputed_embeddings_collection_for_query(client, collection_name)
    col_count = int(col.count())
    if col_count == 0:
        raise RuntimeError(f"Collection '{collection_name}' at {chroma_dir} is empty (0 vectors).")
    assert_collection_embedding_parity(col, expected_dim=EXPECTED_BGE_DIMENSION)

    model_name = os.environ.get("VECTOR_DB_EMBEDDING_MODEL", CANONICAL_BGE_HF_ID).strip() or CANONICAL_BGE_HF_ID
    q_vec = _encode_query_1024d(query_text, model_name)
    search_timeout = _step_budget("VECTOR_DB_SEARCH_PER_COLLECTION_TIMEOUT")
    eff_k = min(top_k, col_count)

    def _query_chroma() -> dict[str, Any]:
        kwargs: dict[str, Any] = {
            "query_embeddings": [q_vec],
            "n_results": eff_k,
            "include": ["documents", "metadatas", "distances"],
        }
        if where_filter:
            kwargs["where"] = where_filter
        return col.query(**kwargs)

    raw_res = _run_bounded(_query_chroma, timeout_s=search_timeout)
    ids_row = (raw_res.get("ids") or [[]])[0]
    docs_row = (raw_res.get("documents") or [[]])[0]
    metas_row = (raw_res.get("metadatas") or [[]])[0]
    dists_row = (raw_res.get("distances") or [[]])[0]

    hits: list[dict[str, Any]] = []
    for idx, doc_id in enumerate(ids_row):
        dist = float(dists_row[idx]) if idx < len(dists_row) and dists_row[idx] is not None else 0.0
        hits.append(
            {
                "id": str(doc_id),
                "distance": round(dist, 6),
                "cosine_similarity": round(1.0 - dist, 6),
                "document": str(docs_row[idx]) if idx < len(docs_row) and docs_row[idx] is not None else "",
                "metadata": dict(metas_row[idx] or {}) if idx < len(metas_row) and isinstance(metas_row[idx], dict) else {},
            }
        )

    return {
        "status": "ok",
        "collection_name": collection_name,
        "query_text": query_text,
        "query_dimension": len(q_vec),
        "collection_total_vectors": col_count,
        "hit_count": len(hits),
        "hits": hits,
    }


MCP_TOOL_SCHEMAS: list[dict[str, Any]] = [
    {
        "name": "vector_stats",
        "description": "Inspect live ChromaDB collections, 1024-d BGE-M3 parity, local encoder path, and C0.3 SQLite companion status.",
        "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
    },
    {
        "name": "list_collections",
        "description": "List live ChromaDB vector collections with verified vector counts, 1024-d dimensions, and metadata.",
        "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
    },
    {
        "name": "vector_search",
        "description": "Encode query_text locally via 1024-d BAAI/bge-m3 and run cosine nearest-neighbor search against a ChromaDB collection.",
        "inputSchema": {
            "type": "object",
            "required": ["query_text"],
            "properties": {
                "query_text": {"type": "string", "description": "Natural-language search query to embed with local BGE-M3."},
                "collection_name": {"type": "string", "default": "fact_vectors"},
                "top_k": {"type": "integer", "minimum": 1, "maximum": 50, "default": 5},
                "where": {"type": "object", "description": "Optional Chroma metadata filter."},
            },
            "additionalProperties": False,
        },
    },
]


def _mcp_tool_result(req_id: Any, payload: dict[str, Any], *, is_error: bool = False) -> Dict[str, Any]:
    return {
        "jsonrpc": "2.0",
        "id": req_id,
        "result": {
            "isError": is_error,
            "content": [{"type": "text", "text": json.dumps(payload, ensure_ascii=False)}],
        },
    }


def handle_mcp_request(request: Dict[str, Any]) -> Dict[str, Any] | None:
    """Process a single JSON-RPC 2.0 MCP stdio request (returns None for notifications)."""
    req_id = request.get("id")
    method = str(request.get("method") or "").strip()

    if req_id is None and method.startswith("notifications/"):
        return None

    if method == "initialize":
        _apply_offline_and_chroma_guards()
        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "result": {
                "protocolVersion": "2024-11-05",
                "serverInfo": {"name": "vector_db", "version": "2.0.0"},
                "capabilities": {"tools": {}},
            },
        }
    if method == "ping":
        return {"jsonrpc": "2.0", "id": req_id, "result": {}}
    if method == "tools/list":
        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "result": {"tools": MCP_TOOL_SCHEMAS},
        }
    if method == "tools/call":
        params = request.get("params") or {}
        tool_name = str(params.get("name") or "").strip()
        arguments = params.get("arguments") or {}
        if not isinstance(arguments, dict):
            return _mcp_tool_result(
                req_id,
                {"status": "error", "error": "'arguments' must be a JSON object"},
                is_error=True,
            )
        try:
            if tool_name == "vector_stats":
                return _mcp_tool_result(req_id, _tool_vector_stats())
            if tool_name == "list_collections":
                return _mcp_tool_result(req_id, _tool_list_collections())
            if tool_name == "vector_search":
                return _mcp_tool_result(req_id, _tool_vector_search(arguments))
            return _mcp_tool_result(
                req_id,
                {"status": "error", "error": f"UNKNOWN_MCP_TOOL: '{tool_name}'"},
                is_error=True,
            )
        except Exception as exc:  # guardian: allow-broad-exception -- serialize tool runtime errors into MCP isError responses
            return _mcp_tool_result(
                req_id,
                {"status": "error", "tool": tool_name, "error_type": type(exc).__name__, "error": str(exc)},
                is_error=True,
            )

    return {
        "jsonrpc": "2.0",
        "id": req_id,
        "error": {"code": -32601, "message": f"Method not found: {method}"},
    }


def main() -> int:
    """Run MCP stdio NDJSON server loop."""
    _apply_offline_and_chroma_guards()
    for raw_line in sys.stdin:
        line = raw_line.strip()
        if not line:
            continue
        try:
            req = json.loads(line)
        except json.JSONDecodeError as exc:
            err_resp = {
                "jsonrpc": "2.0",
                "id": None,
                "error": {"code": -32700, "message": f"Parse error: {exc}"},
            }
            sys.stdout.write(json.dumps(err_resp) + "\n")
            sys.stdout.flush()
            continue
        if isinstance(req, dict):
            resp = handle_mcp_request(req)
            if resp is not None:
                sys.stdout.write(json.dumps(resp) + "\n")
                sys.stdout.flush()
    return 0


if __name__ == "__main__":
    from tools.bounded_execution import install_stack_dump_handler  # R-TRIAGE: SIGUSR1 dumps all stacks

    install_stack_dump_handler()
    sys.exit(main())
