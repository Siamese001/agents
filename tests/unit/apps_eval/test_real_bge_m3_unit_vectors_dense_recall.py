"""Non-mock regression tests for live BGE-M3 unit_vectors and runtime QuadGraphHybridRetriever dense recall."""

from __future__ import annotations

import os
import sqlite3
from pathlib import Path

from apps_rg.fact_inventory.augmented_skills_graph_sqlite import (
    materialize_augmented_skills_graph_sqlite,
)
from apps_rg.runtime.bge_multi_head import (
    LIVE_BGE_M3_MANIFEST_PREFIX,
    encode_texts_bge_m3_multi_head,
    resolve_local_bge_m3_model_dir,
)
from apps_rg.runtime.quad_graph_retriever import QuadGraphHybridRetriever

REPO_ROOT = Path(__file__).resolve().parents[3]
RGE_ROOT = REPO_ROOT / "resume_graph_engine"


def _cpu_seconds() -> float:
    """CPU time of this process and its finished children, so other programs on the computer do not count."""
    t = os.times()
    return t.user + t.system + t.children_user + t.children_system


def _unit_id(conn: sqlite3.Connection, unit_type: str, root_node_id: str) -> str:
    """The unit built for a career node: ids hash the wording, so an approved rewording gives a new one."""
    rows = conn.execute(
        "SELECT unit_id FROM semantic_unit WHERE unit_type = ? AND root_node_id = ?", (unit_type, root_node_id)
    ).fetchall()
    assert len(rows) == 1, f"{unit_type} for {root_node_id}: {rows}"
    return str(rows[0][0])


def test_materialized_unit_vectors_persist_live_bge_m3_and_runtime_dense_recall(tmp_path: Path) -> None:
    model_dir = resolve_local_bge_m3_model_dir()
    assert model_dir is not None and model_dir.is_dir()

    # Fast content-addressed cache reuse when rebuilding into an isolated sandbox DB
    db_path = tmp_path / "augmented_skills_graph.sqlite"
    # Load the libraries and the model first: the budget is for the build, not for starting them.
    encode_texts_bge_m3_multi_head(["warm up"], model_path=model_dir)
    t0 = _cpu_seconds()
    summary = materialize_augmented_skills_graph_sqlite(repo_root=RGE_ROOT, db_path=db_path)
    elapsed_s = _cpu_seconds() - t0
    assert summary["live_bge_m3_vectors"] == 1
    unit_count = summary["semantic_unit_count"]
    assert unit_count >= 352
    assert elapsed_s < 15.0

    with sqlite3.connect(f"file:{db_path.as_posix()}?mode=ro", uri=True) as conn:
        tags = conn.execute(
            "SELECT DISTINCT model_manifest_sha, COUNT(*) FROM unit_vectors GROUP BY model_manifest_sha"
        ).fetchall()
        assert len(tags) == 1
        assert str(tags[0][0]).startswith(LIVE_BGE_M3_MANIFEST_PREFIX)
        assert int(tags[0][1]) == unit_count == conn.execute("SELECT COUNT(*) FROM semantic_unit").fetchone()[0]
        quarantined_units = int(
            conn.execute(
                "SELECT COUNT(*) FROM semantic_unit su JOIN graph_nodes gn ON gn.node_id = su.root_node_id "
                "WHERE COALESCE(gn.activation_status, '') IN ('QUARANTINED_UNVERIFIED_SYNTHETIC', 'BLOCKED', 'RETIRED')"
            ).fetchone()[0]
        )
        assert quarantined_units == 0

        # Live runtime QuadGraphHybridRetriever.retrieve() must find the exact semantic unit via dense channel
        retriever = QuadGraphHybridRetriever(conn, db_path=str(db_path))
        probes = (
            (
                "How many software engineers and data leaders did Slalom leadership direct for the energy and utility company?",
                _unit_id(conn, "engagement_episode", "reb_slalom_engineering_practice_leadership"),
            ),
            (
                "How much gross margin expansion did Unify achieve from its commercial platform operating model?",
                _unit_id(conn, "metric_outcome_story", "metric_unify_20pct_gross_margin_expansion"),
            ),
            (
                "EY BCBS 239 risk-data aggregation lineage metadata controls",
                _unit_id(conn, "metric_outcome_story", "metric_ey_bcbs239_risk_data_domain_count"),
            ),
        )
        for query_text, expected_uid in probes:
            res = retriever.retrieve(query_text, top_k=10, union_limit=100)
            assert res["dense_executed"] is True
            assert res["sparse_executed"] is True
            assert res["colbert_executed"] is True
            assert res["bm25_executed"] is True
            by_id = {row["record_id"]: row for row in res["results"]}
            assert expected_uid in by_id, f"Expected {expected_uid} in top 10 for {query_text!r}"
            assert int(by_id[expected_uid]["dense_rank"]) <= 5, (
                f"Expected live BGE-M3 dense_rank <= 5 for {expected_uid}, got {by_id[expected_uid]['dense_rank']}"
            )

        # Pure semantic paraphrase probe (zero lexical overlap on 'software engineers' / 'energy and utility'):
        # proves persisted unit_vectors carry real BGE-M3 semantic geometry even when BM25 ranks it low.
        paraphrase_res = retriever.retrieve(
            "How many builders and analytics heads reported to the Slalom practice head at a big power provider?",
            top_k=30,
            union_limit=100,
        )
        paraphrase_by_id = {row["record_id"]: row for row in paraphrase_res["results"]}
        # The practice's own size record states this fact most directly.
        practice_uid = _unit_id(conn, "metric_outcome_story", "metric_slalom_consulting_engineering_footprint_scale")
        assert practice_uid in paraphrase_by_id
        assert int(paraphrase_by_id[practice_uid]["dense_rank"]) <= 3
        assert int(paraphrase_by_id[practice_uid]["bm25_rank"]) > 20
