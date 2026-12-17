"""The projection's whole-file integrity check runs once per unchanged file, and again when the file changes."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from apps_rg.runtime import c03_graph_sqlite_context as ctx


@pytest.fixture
def counted(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    ctx.reset_content_digest_cache_for_testing()
    calls: list[str] = []
    monkeypatch.setattr(ctx, "validate_graphdb_capability_integrity", lambda conn, **_kw: calls.append("integrity"))
    monkeypatch.setattr(ctx, "compute_sqlite_graph_digest", lambda conn: f"logical-{len(calls)}")
    monkeypatch.setattr(ctx, "compute_sqlite_schema_digest", lambda conn: "schema")
    yield calls
    ctx.reset_content_digest_cache_for_testing()


def test_an_unchanged_file_is_checked_once(tmp_path: Path, counted: list[str]) -> None:
    db = tmp_path / "graph.sqlite"
    db.write_bytes(b"projection")
    first = ctx._validated_content_digests(None, db)
    assert ctx._validated_content_digests(None, db) == first == ("logical-1", "schema")
    assert counted == ["integrity"]


def test_a_changed_file_is_checked_again(tmp_path: Path, counted: list[str]) -> None:
    db = tmp_path / "graph.sqlite"
    db.write_bytes(b"projection")
    ctx._validated_content_digests(None, db)
    info = db.stat()
    os.utime(db, ns=(info.st_atime_ns, info.st_mtime_ns + 1_000))
    ctx._validated_content_digests(None, db)
    db.write_bytes(b"projection, rewritten")
    ctx._validated_content_digests(None, db)
    assert counted == ["integrity", "integrity", "integrity"]


def test_a_journal_sidecar_changes_the_key(tmp_path: Path, counted: list[str]) -> None:
    db = tmp_path / "graph.sqlite"
    db.write_bytes(b"projection")
    ctx._validated_content_digests(None, db)
    (tmp_path / "graph.sqlite-wal").write_bytes(b"pending pages")
    ctx._validated_content_digests(None, db)
    assert counted == ["integrity", "integrity"]


def test_a_failed_check_is_never_cached(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    ctx.reset_content_digest_cache_for_testing()
    attempts: list[int] = []

    def failing(conn, **_kw):
        attempts.append(1)
        raise ValueError("capability integrity broken")

    monkeypatch.setattr(ctx, "validate_graphdb_capability_integrity", failing)
    db = tmp_path / "graph.sqlite"
    db.write_bytes(b"projection")
    for _ in range(2):
        with pytest.raises(ValueError, match="capability integrity broken"):
            ctx._validated_content_digests(None, db)
    assert len(attempts) == 2
    ctx.reset_content_digest_cache_for_testing()
