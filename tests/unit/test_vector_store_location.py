"""A small vector store left in a worktree must not shadow the primary checkout's real one."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import chromadb
import pytest
from chromadb.config import Settings

from tools.live_canary_release_auditor import _build_mcp_vector_env
from tools.mcp import vector_db_server
from tools.vector_store_location import CHROMA_STORE_REL, canonical_chroma_dir, resolve_configured_chroma_path

REAL_ROWS = 12
STRAY_ROWS = 3


def _git(cwd: Path, *args: str) -> None:
    subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@example.com", "-c", "core.hooksPath=/dev/null", *args],
        cwd=cwd, check=True, capture_output=True, text=True, shell=False, timeout=30,
    )


def _write_store(checkout: Path, rows: int) -> Path:
    store = checkout / CHROMA_STORE_REL
    store.mkdir(parents=True)
    client = chromadb.PersistentClient(path=str(store), settings=Settings(anonymized_telemetry=False))
    collection = client.create_collection("fact_vectors", embedding_function=None, metadata={"hnsw:space": "cosine"})
    collection.add(
        ids=[f"f{i}" for i in range(rows)],
        embeddings=[[0.01 * (i + 1)] * 1024 for i in range(rows)],
        documents=[f"fact {i}" for i in range(rows)],
    )
    return store.resolve()


@pytest.fixture
def checkouts(tmp_path: Path) -> tuple[Path, Path]:
    primary, worktree = tmp_path / "primary", tmp_path / "primary" / ".worktrees" / "wt"
    primary.mkdir()
    _git(primary, "init", "-q")
    (primary / ".mcp.json").write_text(
        json.dumps({"mcpServers": {"vector_db": {"env": {"VECTOR_DB_CHROMA_PATH": CHROMA_STORE_REL}}}}), encoding="utf-8"
    )
    _git(primary, "add", ".mcp.json")
    _git(primary, "commit", "-qm", "seed")
    _git(primary, "worktree", "add", "-q", "--detach", str(worktree))
    return primary, worktree


def _served_rows() -> int:
    reply = vector_db_server.handle_mcp_request(
        {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "list_collections", "arguments": {}}}
    )
    assert reply is not None and reply["result"]["isError"] is False, reply
    payload = json.loads(reply["result"]["content"][0]["text"])
    return {c["name"]: c["count"] for c in payload["collections"]}["fact_vectors"]


def test_stray_worktree_store_does_not_shadow_the_real_one(
    checkouts: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    primary, worktree = checkouts
    real, stray = _write_store(primary, REAL_ROWS), _write_store(worktree, STRAY_ROWS)
    assert real != stray

    # The live canary's probe environment.
    env = _build_mcp_vector_env(worktree)
    assert env["VECTOR_DB_CHROMA_PATH"] == str(real)

    # The server, however it learns the default: from the client's env, from .mcp.json, or from neither.
    monkeypatch.setattr(vector_db_server, "REPO_ROOT", worktree)
    monkeypatch.chdir(worktree)
    monkeypatch.delenv("CHROMA_PERSIST_DIR", raising=False)
    monkeypatch.setenv("VECTOR_DB_CHROMA_PATH", CHROMA_STORE_REL)
    assert _served_rows() == REAL_ROWS
    monkeypatch.delenv("VECTOR_DB_CHROMA_PATH")
    assert _served_rows() == REAL_ROWS
    (worktree / ".mcp.json").unlink()
    assert _served_rows() == REAL_ROWS

    # Asking for one store by its full path still reads that store.
    monkeypatch.setenv("VECTOR_DB_CHROMA_PATH", str(stray))
    assert _served_rows() == STRAY_ROWS


def test_a_worktree_store_is_used_only_when_the_primary_has_none(checkouts: tuple[Path, Path]) -> None:
    primary, worktree = checkouts
    assert canonical_chroma_dir(worktree) is None
    assert resolve_configured_chroma_path(CHROMA_STORE_REL, worktree) == str((worktree / CHROMA_STORE_REL).resolve())

    (primary / CHROMA_STORE_REL).mkdir(parents=True)  # an empty folder is not a store
    own = _write_store(worktree, STRAY_ROWS)
    assert canonical_chroma_dir(worktree) == own


def test_the_primary_checkout_resolves_its_own_store(checkouts: tuple[Path, Path]) -> None:
    primary, _worktree = checkouts
    assert canonical_chroma_dir(primary) is None
    assert canonical_chroma_dir(primary) != _write_store(primary, 1) == canonical_chroma_dir(primary)
