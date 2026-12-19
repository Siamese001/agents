"""B4 provenance pins: what a plan was built from is recorded and covered by digests.

ADV5-2: the semantic unit and vector tables have their own digest, and the BGE weights a real
content hash. ADV5-3: the ledger an override names is the one recorded and digested. ADV5-5: the
core-governance code a run imports is recorded with byte hashes. ADV5-6: one BGE folder resolver.
"""

from __future__ import annotations

import json
import shutil
import sqlite3
from pathlib import Path

import pytest

from apps_eval.graders.judge import _core_governance_bridge as cg_bridge
from apps_rg.fact_inventory.graph_sqlite_path_index import compute_sqlite_semantic_digest
from apps_rg.runtime import bge_multi_head, embedding_settings
from apps_rg.runtime.c0.allocation.plan_input_provenance import (
    research_brief_provenance,
    skills_ledger_provenance,
)

_SEMANTIC_SCHEMA = """
CREATE TABLE semantic_unit (
    unit_id TEXT PRIMARY KEY, unit_type TEXT, root_node_id TEXT, template_version TEXT, text TEXT,
    text_sha256 TEXT, unit_source_sha256 TEXT, graph_build_run_id TEXT, input_manifest_digest TEXT,
    confidence_tier TEXT, min_confidence REAL, allowed_sections_json TEXT, external_eligible INTEGER,
    created_at TEXT
);
CREATE TABLE unit_vectors (unit_id TEXT PRIMARY KEY, model_manifest_sha TEXT, vector_sha256 TEXT, vector BLOB);
"""


def _semantic_conn(*, vector: bytes = b"\x00" * 16, text_sha: str = "a" * 64, run_id: str = "run-1") -> sqlite3.Connection:
    conn = sqlite3.connect(":memory:")
    conn.executescript(_SEMANTIC_SCHEMA)
    conn.execute(
        "INSERT INTO semantic_unit VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        ("u1", "engagement_episode", "reb_x", "v2", "text", text_sha, "b" * 64, run_id, "m", "HIGH", 0.9, "[]", 1, run_id),
    )
    conn.execute("INSERT INTO unit_vectors VALUES (?,?,?,?)", ("u1", "bge_m3_v2:tag", "c" * 64, vector))
    return conn


def test_semantic_digest_covers_unit_text_and_vector_bytes_not_build_ids() -> None:
    base = compute_sqlite_semantic_digest(_semantic_conn())
    assert compute_sqlite_semantic_digest(_semantic_conn(run_id="run-2")) == base
    assert compute_sqlite_semantic_digest(_semantic_conn(vector=b"\x01" + b"\x00" * 15)) != base
    assert compute_sqlite_semantic_digest(_semantic_conn(text_sha="d" * 64)) != base


def _fake_bge_dir(root: Path, weight: bytes) -> Path:
    root.mkdir(parents=True)
    (root / "config.json").write_text("{}", encoding="utf-8")
    (root / "pytorch_model.bin").write_bytes(weight)
    return root


def test_bge_weight_hash_reads_content_while_the_vector_tag_reads_sizes(tmp_path: Path) -> None:
    one = _fake_bge_dir(tmp_path / "one", b"\x01" * 64)
    two = _fake_bge_dir(tmp_path / "two", b"\x02" * 64)
    bge_multi_head._MODEL_TAG_CACHE.clear()
    assert bge_multi_head.compute_fast_bge_m3_model_tag(one) == bge_multi_head.compute_fast_bge_m3_model_tag(two)
    assert bge_multi_head.compute_bge_m3_weights_sha256(one) != bge_multi_head.compute_bge_m3_weights_sha256(two)
    bge_multi_head._MODEL_TAG_CACHE.clear()


def test_one_bge_resolver_and_no_fallback_from_a_named_folder(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    complete = _fake_bge_dir(tmp_path / "complete", b"\x01" * 8)
    monkeypatch.setenv("APPS_RG_EMBEDDING_MODEL_PATH", str(complete))
    settings_path, ok, _source = embedding_settings._resolve_local_bge_path("BAAI/bge-m3", repo_root=tmp_path)
    assert ok and Path(settings_path) == complete.resolve() == bge_multi_head.resolve_local_bge_m3_model_dir()

    weightless = tmp_path / "weightless"
    weightless.mkdir()
    (weightless / "config.json").write_text("{}", encoding="utf-8")
    monkeypatch.setenv("APPS_RG_EMBEDDING_MODEL_PATH", str(weightless))
    # The settings name this folder; the loader must not pick another folder that has weights.
    assert embedding_settings.resolve_bge_m3_model_dir()[0] == weightless.resolve()
    assert bge_multi_head.resolve_local_bge_m3_model_dir() is None


def test_skills_ledger_provenance_records_the_override_actually_read(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    ledger = tmp_path / "ledger.json"
    ledger.write_text(json.dumps({"graph_nodes": []}), encoding="utf-8")
    monkeypatch.setenv("APPS_RG_AUGMENTED_SKILLS_GRAPH_PATH", str(ledger))
    record = skills_ledger_provenance(tmp_path / "repo")
    assert record["path"] == str(ledger.resolve())
    assert record["env_override"] is True
    import hashlib

    assert record["sha256"] == hashlib.sha256(ledger.read_bytes()).hexdigest()


def test_input_manifest_follows_the_ledger_override(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from apps_rg.fact_inventory.augmented_skills_graph import default_augmented_skills_graph_path
    from apps_rg.fact_inventory.skills_graph.lineage import compute_input_manifest

    repo = Path(__file__).resolve().parents[4]  # the resume_graph_engine checkout root
    override = tmp_path / "override_ledger.json"
    shutil.copyfile(default_augmented_skills_graph_path(repo), override)
    override.write_bytes(override.read_bytes() + b"\n")
    monkeypatch.setenv("APPS_RG_AUGMENTED_SKILLS_GRAPH_PATH", str(override))
    manifest = compute_input_manifest(repo)
    ledger_rows = [row for row in manifest["inputs"] if row["role"] == "canonical_graph_ledger"]
    assert [Path(row["path"]).resolve() for row in ledger_rows] == [override.resolve()]


@pytest.mark.parametrize("override", [True, False])
def test_projection_rebuild_reads_and_records_the_override_ledger(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, override: bool
) -> None:
    from apps_rg.runtime import c03_graph_sqlite_context as ctx
    from apps_rg.runtime.c0.c03_errors import C03GraphProjectionUnavailableError

    ledger = tmp_path / "override_ledger.json"
    if override:
        monkeypatch.setenv("APPS_RG_AUGMENTED_SKILLS_GRAPH_PATH", str(ledger))
    else:
        monkeypatch.delenv("APPS_RG_AUGMENTED_SKILLS_GRAPH_PATH", raising=False)
    calls: list[dict] = []
    checks = iter([C03GraphProjectionUnavailableError("stale"), None])

    def fake_require(_root: Path, path: Path) -> Path:
        outcome = next(checks)
        if outcome is not None:
            raise outcome
        return path

    monkeypatch.setattr(ctx, "require_c03_graph_sqlite", fake_require)
    monkeypatch.setattr(ctx, "materialize_augmented_skills_graph_sqlite", lambda **kw: calls.append(kw) or {})
    ctx.ensure_c03_graph_sqlite(tmp_path, tmp_path / "graph.sqlite")
    expected = ledger.resolve() if override else None
    assert [None if c["json_source_path"] is None else Path(c["json_source_path"]).resolve() for c in calls] == [expected]


def test_core_governance_version_records_the_code_imported(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    mcp = tmp_path / "plugins" / "core-governance" / "mcp"
    mcp.mkdir(parents=True)
    module = mcp / "b4_probe_module.py"
    module.write_text("VALUE = 1\n", encoding="utf-8")
    monkeypatch.setenv("CORE_GOVERNANCE_MCP_DIR", str(mcp))
    monkeypatch.delitem(__import__("sys").modules, "b4_probe_module", raising=False)
    before = cg_bridge.core_governance_code_version()
    cg_bridge._load_core_gov_module("b4_probe_module", "b4_probe_module.py")
    try:
        after = cg_bridge.core_governance_code_version()
        assert after["modules"]["b4_probe_module"]["path"] == str(module.resolve())
        assert after["version_sha256"] != before["version_sha256"]
        assert set(after["bridge_files"]) >= {"judge_v3_rigor_engine.py", "judge_ide_router_v3.py"}
    finally:
        __import__("sys").modules.pop("b4_probe_module", None)
        cg_bridge._LOADED_CODE_SHA256.pop("b4_probe_module", None)


def test_run_records_whether_it_reused_the_frozen_brief(tmp_path: Path) -> None:
    producer = tmp_path / "producer"
    producer.mkdir()
    reuse = {"schema_version": "apps_research.frozen_research_brief_reuse.v1", "reused": True, "key": "k"}
    (producer / "provider_attempt_evidence.json").write_text(json.dumps({"frozen_brief_reuse": reuse}), encoding="utf-8")
    run = tmp_path / "run"
    (run / "research").mkdir(parents=True)
    (run / "research" / "research_artifact_ref.json").write_text(
        json.dumps({"research_artifact_dir": str(producer)}), encoding="utf-8"
    )
    record = research_brief_provenance(run, "Brief text.")
    assert record["reused_frozen_brief"] is True and record["frozen_brief"] == reuse
    assert record["brief_sha256"]
    fresh = research_brief_provenance(tmp_path / "no_research", "Brief text.")
    assert fresh["reused_frozen_brief"] is False and fresh["brief_sha256"] == record["brief_sha256"]
