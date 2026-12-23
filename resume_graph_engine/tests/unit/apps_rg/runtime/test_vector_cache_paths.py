"""The default vector store moves for an isolated run, and only then."""

from __future__ import annotations

from pathlib import Path

import pytest

from apps_rg.repository_layout import repository_root
from apps_rg.runtime import vector_cache_paths as paths
from apps_rg.runtime.c0 import sparse_sidecar
from infrastructure.runtime.vector_cache_isolation import (
    BOUNDARY_MARKER_ENV,
    CHROMA_DIR_ENV,
    VECTOR_CACHE_ROOT_ENV,
    isolated_vector_cache,
)

OWN_ROOT = repository_root(Path(paths.__file__))


def test_the_test_session_itself_is_isolated() -> None:
    for path in (paths.default_chroma_dir(), paths.default_sparse_dir(), sparse_sidecar.sidecar_path("fact_vectors")):
        assert not path.is_relative_to(OWN_ROOT)


def test_a_product_run_keeps_the_checkouts_store(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(VECTOR_CACHE_ROOT_ENV, raising=False)
    assert paths.default_chroma_dir() == OWN_ROOT / "data" / "cache" / "chromadb"
    assert paths.default_sparse_dir() == sparse_sidecar.SPARSE_PATH


def test_only_this_checkouts_default_moves(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.delenv("APPS_RG_RUNTIME_BOUNDARY_ENFORCED", raising=False)
    monkeypatch.setenv(VECTOR_CACHE_ROOT_ENV, str(tmp_path / "scratch"))
    assert paths.default_chroma_dir(OWN_ROOT) == (tmp_path / "scratch" / "chromadb").resolve()
    assert paths.default_chroma_dir(OWN_ROOT.parent) == (tmp_path / "scratch" / "chromadb").resolve()
    other = (tmp_path / "other").resolve()
    assert paths.default_chroma_dir(other) == other / "data" / "cache" / "chromadb"


def test_an_enforced_runtime_boundary_accepts_no_substitute(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv(VECTOR_CACHE_ROOT_ENV, str(tmp_path))
    monkeypatch.setenv("APPS_RG_RUNTIME_BOUNDARY_ENFORCED", "1")
    assert paths.default_vector_cache_root() == OWN_ROOT / "data" / "cache"


def test_isolation_drops_an_inherited_store_path_and_restores_it(tmp_path: Path) -> None:
    inherited = {CHROMA_DIR_ENV: "/operator/store", BOUNDARY_MARKER_ENV: "1", "OTHER": "kept"}
    environ = dict(inherited)
    with isolated_vector_cache(environ, tmp_path) as root:
        assert CHROMA_DIR_ENV not in environ and BOUNDARY_MARKER_ENV not in environ
        assert environ[VECTOR_CACHE_ROOT_ENV] == str(root)
        environ[CHROMA_DIR_ENV] = str(root / "chromadb")  # what the embedding bootstrap does mid-run
    assert environ == inherited
