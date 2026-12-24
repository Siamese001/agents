"""Readiness stages import the reviewed checkout's code, not the root checkout's."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

from tools.verify_main_readiness import STAGE_SOURCE_ROOTS, _run_stage_cmd, stage_env


def _make_checkout(root: Path) -> Path:
    for rel in STAGE_SOURCE_ROOTS:
        (root / rel).mkdir(parents=True, exist_ok=True)
    return root


def test_stage_env_puts_reviewed_sources_first(tmp_path: Path) -> None:
    checkout = _make_checkout(tmp_path / "wt")
    env = stage_env(checkout, {"PYTHONPATH": "/root/resume_graph_engine/src"})
    parts = env["PYTHONPATH"].split(os.pathsep)
    assert parts[:3] == [str((checkout / rel).resolve()) for rel in STAGE_SOURCE_ROOTS]
    assert parts[-1] == "/root/resume_graph_engine/src"
    assert env["PYTHONDONTWRITEBYTECODE"] == "1"


def test_stage_env_does_not_duplicate_entries(tmp_path: Path) -> None:
    checkout = _make_checkout(tmp_path / "wt")
    lead = str((checkout / "resume_graph_engine/src").resolve())
    env = stage_env(checkout, {"PYTHONPATH": lead})
    assert env["PYTHONPATH"].split(os.pathsep).count(lead) == 1


def test_stage_env_skips_missing_source_roots(tmp_path: Path) -> None:
    env = stage_env(tmp_path, {})
    assert env["PYTHONPATH"].split(os.pathsep) == [str(tmp_path.resolve())]


def test_stage_child_imports_the_reviewed_package(tmp_path: Path) -> None:
    checkout = _make_checkout(tmp_path / "wt")
    pkg = checkout / "resume_graph_engine/src/apps_rg"
    pkg.mkdir(parents=True)
    (pkg / "__init__.py").write_text("WHERE = 'reviewed checkout'\n", encoding="utf-8")
    res = subprocess.run(
        [sys.executable, "-c", "import apps_rg; print(apps_rg.WHERE)"],
        shell=False,
        cwd=checkout,
        env=stage_env(checkout),
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert res.returncode == 0, res.stderr
    assert res.stdout.strip() == "reviewed checkout"


_WRITE_TO_THE_DEFAULT_STORE = """
import json, os
from apps_rg.runtime.embedding_settings import bootstrap_apps_rg_embedding_env
from apps_rg.runtime.c0.chroma_persistent_client import ensure_apps_rg_chroma_client
from apps_rg.runtime.c0.sparse_sidecar import upsert_documents, sidecar_path

bootstrap_apps_rg_embedding_env()
store = os.environ["CHROMA_PERSIST_DIR"]
collection = ensure_apps_rg_chroma_client(store).get_or_create_collection("fact_vectors", embedding_function=None)
collection.add(ids=["a"], embeddings=[[0.1] * 1024], documents=["one stray row"])
upsert_documents("fact_vectors", [{"id": "a", "document": "one stray row", "metadata": {}}])
print(json.dumps({"store": store, "sparse": str(sidecar_path("fact_vectors")), "rows": collection.count(),
                  "written": os.path.isfile(os.path.join(store, "chroma.sqlite3"))}))
"""


def test_stage_that_writes_the_default_vector_store_leaves_none_behind(monkeypatch) -> None:
    """A stage's real section run stages facts; neither the checkout nor an inherited store may receive them."""
    checkout = Path(__file__).resolve().parents[2]
    own_cache = checkout / "resume_graph_engine" / "data" / "cache"
    monkeypatch.setenv("CHROMA_PERSIST_DIR", str(own_cache / "chromadb"))
    monkeypatch.delenv("APPS_RG_VECTOR_CACHE_ROOT", raising=False)
    monkeypatch.delenv("EMBEDDING_ENABLED", raising=False)
    monkeypatch.delenv("APPS_RG_EMBEDDING_ENABLED", raising=False)

    ok, out, _meta = _run_stage_cmd(
        [sys.executable, "-c", _WRITE_TO_THE_DEFAULT_STORE], cwd=checkout, desc="writes the default store", timeout=90
    )

    assert ok, out
    wrote = json.loads(next(line for line in out.splitlines() if line.startswith("{")))
    assert wrote["written"] is True and wrote["rows"] == 1
    for path in (Path(wrote["store"]), Path(wrote["sparse"])):
        assert not path.is_relative_to(checkout)
        assert not path.exists()  # the stage's throwaway folder went with it
