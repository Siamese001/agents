"""Wave 3A verification tests for neural BGE-M3 heads, 50-query QRELS migration, and live v2 bundle loader."""

from __future__ import annotations

import json
import re
from pathlib import Path
import sqlite3
from typing import Any

import pytest

from apps_eval.qrels.qrels_rubric_contract import validate_qrels_rejection_tags
from apps_rg.runtime import bge_multi_head, local_retrieval, quad_graph_retriever
from apps_rg.runtime.c0 import c02_product_hybrid_retrieval
from apps_rg.runtime.spine_contracts import (
    ALLOWED_PROMPT_SLOT_C0_EVIDENCE_DATA_ONLY,
    SUPPORT_STATUS_PASS,
    EvidenceItem,
)
from infrastructure.candidate_evidence.qrels_runtime_loader import (
    SEALED_CALIBRATION_BUNDLE_SCHEMA,
    active_qrels_bundle_override,
    load_active_qrels_runtime_profile,
    seal_qrels_calibration_bundle_v2,
)
from infrastructure.config.env_loader import get_main_repo_root
from tools.audit_qrels_coverage import audit_qrels_coverage

REPO_ROOT = Path(__file__).resolve().parents[3]
_REL_SQLITE = Path("resume_graph_engine/artifacts/apps_rg/fact_inventory/augmented_skills_graph.sqlite")
SQLITE_PATH = (
    REPO_ROOT / _REL_SQLITE
    if (REPO_ROOT / _REL_SQLITE).is_file()
    else get_main_repo_root(REPO_ROOT) / _REL_SQLITE
)
QRELS_DIR = REPO_ROOT / "data" / "qrels"


def _write_sealed_bundle(
    path: Path,
    *,
    global_weights: dict[str, float],
    tau_abstain: float = 0.05,
    rrf_k: int = 60,
    route_weights: dict[str, dict[str, float]] | None = None,
) -> Path:
    sealed = seal_qrels_calibration_bundle_v2(
        {
            "schema": SEALED_CALIBRATION_BUNDLE_SCHEMA,
            "project_id": "agents",
            "corpus_digest": "a" * 64,
            "rrf_k": rrf_k,
            "global_weights": global_weights,
            "route_weights": route_weights or {},
            "tau_abstain": tau_abstain,
        }
    )
    path.write_text(json.dumps(sealed, indent=2) + "\n", encoding="utf-8")
    return path


def test_zero_sha256_token_hash_and_neural_sparse_stopword_ratio() -> None:
    bge_src = Path(bge_multi_head.__file__).read_text(encoding="utf-8")
    quad_src = Path(quad_graph_retriever.__file__).read_text(encoding="utf-8")

    assert "_deterministic_token_vector" not in bge_src
    assert "_deterministic_token_vector" not in quad_src
    assert "bge_m3_colbert::" not in bge_src
    assert "bge_m3_colbert::" not in quad_src
    assert not hasattr(bge_multi_head, "_deterministic_token_vector")

    mh = bge_multi_head.project_text_multi_head(
        "How did the candidate manage a large-scale platform of Kubernetes clusters in production?",
        max_colbert_tokens=16,
    )
    assert len(mh.dense) == 1024
    assert len(mh.colbert) >= 5
    w_k8s = mh.sparse.get("kubernetes", 0.0)
    w_of = mh.sparse.get("of", 0.0)
    assert w_k8s > 0.10
    assert (w_of / w_k8s) < 0.25

    mh_compat = bge_multi_head.project_text_multi_head(
        "How did the candidate manage a large-scale platform of Kubernetes clusters in production?",
        use_live_bge=False,
    )
    assert mh_compat.sparse == mh.sparse


def test_qrels_queue_200_live_records_digest_parity_migration_and_coverage_gate() -> None:
    assert SQLITE_PATH.is_file(), f"Missing live SQLite graph: {SQLITE_PATH}"

    with sqlite3.connect(f"file:{SQLITE_PATH.as_posix()}?mode=ro", uri=True) as conn:
        live_units = {
            str(r[0])
            for r in conn.execute(
                "SELECT unit_id FROM semantic_unit WHERE external_eligible = 1"
            ).fetchall()
        }
        uv_tags = {
            str(r[0])
            for r in conn.execute("SELECT DISTINCT model_manifest_sha FROM unit_vectors").fetchall()
        }
        sp_cnt = int(conn.execute("SELECT COUNT(*) FROM assertion_learned_sparse").fetchone()[0])
        cb_cnt = int(conn.execute("SELECT COUNT(*) FROM assertion_colbert_vectors").fetchone()[0])

    assert len(uv_tags) == 1 and next(iter(uv_tags)).startswith("bge_m3_v2:")
    assert sp_cnt > 350 and cb_cnt == sp_cnt

    queue = json.loads((QRELS_DIR / "hitl_qrels_queue.v1.json").read_text(encoding="utf-8"))
    ledger = json.loads((QRELS_DIR / "qrels_human_label_ledger.v1.json").read_text(encoding="utf-8"))
    parts = json.loads((QRELS_DIR / "qrels_partitions.v1.json").read_text(encoding="utf-8"))
    gt = json.loads((QRELS_DIR / "qrels_independent_ground_truth.v1.json").read_text(encoding="utf-8"))

    # One build wrote every committed file. The digest names that build's own SQLite file, whose bytes hold
    # build times, so no other checkout reproduces it; test_label_queues_match_current_career_facts.py
    # holds the queues to the current career facts.
    db_sha = str(parts["corpus_digest"])
    assert re.fullmatch(r"[0-9a-f]{64}", db_sha)
    assert ledger["corpus_digest"] == db_sha
    assert gt["corpus_digest"] == db_sha

    assert len(queue) == 50
    assert sum(1 for q in queue if q["answerable"]) == 45
    assert sum(1 for q in queue if not q["answerable"]) == 5

    holdout_qids = set(parts["query_partitions"]["final_holdout"])
    assert all(q["partition"] in ("dev", "calibration") for q in queue)
    assert all(q["query_id"] not in holdout_qids for q in queue)
    assert all(q["corpus_digest"] == db_sha for q in queue)

    all_rids = [str(c["record_id"]) for q in queue for c in q["candidates"]]
    all_pairs = [(str(q["query_id"]), str(c["record_id"])) for q in queue for c in q["candidates"]]
    assert len(all_rids) == 200
    assert len(set(all_pairs)) == 200
    assert set(all_rids) <= live_units
    assert sum(
        1 for q in queue if q["answerable"] and q["target_record_id"] in {c["record_id"] for c in q["candidates"]}
    ) == 45
    non_target_counts: dict[str, int] = {}
    for q in queue:
        tgt = str(q.get("target_record_id") or "") if q.get("answerable") else ""
        for c in q["candidates"]:
            rid = str(c["record_id"])
            if rid != tgt:
                non_target_counts[rid] = non_target_counts.get(rid, 0) + 1
    assert max(non_target_counts.values(), default=0) <= 3

    assert int(ledger["total_human_passage_labels"]) > 0
    assert len(ledger["human_graded_queries"]) > 0

    validated_tags = validate_qrels_rejection_tags(
        "WRONG_EMPLOYER,Missing Scope+Missing Proof;Out-of-Scope Query,KEYWORD_TRAP"
    )
    assert "WRONG_EMPLOYER" in validated_tags
    assert "MISSING_SCOPE" in validated_tags
    assert "OUT_OF_SCOPE_QUERY" in validated_tags

    bench_src = (REPO_ROOT / "ops_scripts/build_qrels_benchmark.py").read_text(encoding="utf-8")
    assert "0.9291" not in bench_src
    assert "[3, 1, 0, 0, 3, 2, 1, 0" not in bench_src

    cov = audit_qrels_coverage(
        QRELS_DIR / "qrels_partitions.v1.json",
        QRELS_DIR / "qrels_independent_ground_truth.v1.json",
        QRELS_DIR / "qrels_authentic_candidate_pool.v1.json",
        queue_path=QRELS_DIR / "resume_hitl_qrels_queue.v1.json",
    )
    assert cov["gate_status"] == "PASS", cov["failures"]
    assert cov["failures"] == []


def test_runtime_loader_manifest_fallback_and_tamper_rejection(tmp_path: Path) -> None:
    missing_bundle = tmp_path / "absent_bundle.v2.json"
    fallback = load_active_qrels_runtime_profile(bundle_path=missing_bundle)
    assert fallback.source == "calibration_manifest_defaults"
    assert fallback.tau_abstain == 0.0
    assert fallback.rrf_k == 60
    assert fallback.global_weights == {"dense": 0.25, "sparse": 0.20, "bm25": 0.45, "colbert": 0.10}

    bad_bundle = _write_sealed_bundle(
        tmp_path / "tampered.v2.json",
        global_weights={"dense": 0.40, "sparse": 0.20, "bm25": 0.20, "colbert": 0.20},
    )
    doc = json.loads(bad_bundle.read_text(encoding="utf-8"))
    doc["tau_abstain"] = 0.77
    bad_bundle.write_text(json.dumps(doc), encoding="utf-8")
    with pytest.raises(ValueError, match="Tampered QRELS calibration bundle"):
        load_active_qrels_runtime_profile(bundle_path=bad_bundle)


def test_two_synthetic_bundles_shift_quad_graph_retriever_and_abstention(tmp_path: Path) -> None:
    dense_bundle = _write_sealed_bundle(
        tmp_path / "dense_heavy.v2.json",
        global_weights={"dense": 0.85, "sparse": 0.05, "bm25": 0.05, "colbert": 0.05},
        tau_abstain=0.05,
    )
    bm25_bundle = _write_sealed_bundle(
        tmp_path / "bm25_heavy.v2.json",
        global_weights={"dense": 0.05, "sparse": 0.05, "bm25": 0.85, "colbert": 0.05},
        tau_abstain=0.05,
    )
    abstain_bundle = _write_sealed_bundle(
        tmp_path / "strict_abstain.v2.json",
        global_weights={"dense": 0.25, "sparse": 0.20, "bm25": 0.45, "colbert": 0.10},
        tau_abstain=0.98,
    )

    query = "How many builders and client engagements did Slalom engineering leadership scale?"
    with sqlite3.connect(f"file:{SQLITE_PATH.as_posix()}?mode=ro", uri=True) as conn:
        retriever = quad_graph_retriever.QuadGraphHybridRetriever(conn, db_path=str(SQLITE_PATH))
        with active_qrels_bundle_override(dense_bundle):
            res_dense = retriever.retrieve(query, top_k=10, union_limit=80, include_graph_signals=False)
        with active_qrels_bundle_override(bm25_bundle):
            res_bm25 = retriever.retrieve(query, top_k=10, union_limit=80, include_graph_signals=False)
        with active_qrels_bundle_override(abstain_bundle):
            res_abstain = retriever.retrieve(
                "What semiconductor EUV lithography yield-optimization ML pipeline did the candidate deploy at TSMC?",
                top_k=10,
                union_limit=80,
                include_graph_signals=False,
            )

    assert res_dense["abstained"] is False and res_dense["qrels_profile_source"] == "sealed_bundle_v2"
    assert res_bm25["abstained"] is False and res_bm25["qrels_profile_source"] == "sealed_bundle_v2"
    dense_top5 = [r["record_id"] for r in res_dense["results"][:5]]
    bm25_top5 = [r["record_id"] for r in res_bm25["results"][:5]]
    assert dense_top5 != bm25_top5

    assert res_abstain["abstained"] is True
    assert res_abstain["results"] == []
    assert res_abstain["suppressed_results_count"] > 0


def test_two_synthetic_bundles_shift_c02_product_hybrid_and_local_rrf(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    dense_bundle = _write_sealed_bundle(
        tmp_path / "c02_dense.v2.json",
        global_weights={"dense": 0.88, "sparse": 0.04, "bm25": 0.04, "colbert": 0.04},
        tau_abstain=0.05,
    )
    bm25_bundle = _write_sealed_bundle(
        tmp_path / "c02_bm25.v2.json",
        global_weights={"dense": 0.04, "sparse": 0.04, "bm25": 0.88, "colbert": 0.04},
        tau_abstain=0.05,
    )
    abstain_bundle = _write_sealed_bundle(
        tmp_path / "c02_abstain.v2.json",
        global_weights={"dense": 0.25, "sparse": 0.20, "bm25": 0.45, "colbert": 0.10},
        tau_abstain=0.98,
    )

    d_rows = [
        local_retrieval.HybridSearchResult("chunk_dense", "Dense match", {}, vector_score=0.92, lexical_score=0.05),
        local_retrieval.HybridSearchResult("chunk_bm25", "Lexical match", {}, vector_score=0.30, lexical_score=8.50),
    ]
    s_rows = [
        local_retrieval.HybridSearchResult("chunk_bm25", "Lexical match", {}, vector_score=0.30, lexical_score=8.50),
        local_retrieval.HybridSearchResult("chunk_dense", "Dense match", {}, vector_score=0.92, lexical_score=0.05),
    ]
    rrf_d = local_retrieval.merge_dense_sparse_rrf(d_rows, s_rows, bundle_path=dense_bundle)
    rrf_b = local_retrieval.merge_dense_sparse_rrf(d_rows, s_rows, bundle_path=bm25_bundle)
    rrf_abs = local_retrieval.merge_dense_sparse_rrf(d_rows, s_rows, bundle_path=abstain_bundle)
    assert rrf_d[0].chunk_id == "chunk_dense"
    assert rrf_b[0].chunk_id == "chunk_bm25"
    assert rrf_abs == []

    items = [
        EvidenceItem(
            source="chromadb:project_evidence:doc_dense",
            content="Semantic platform leadership architecture",
            source_type="fact_vectors",
            evidence_id="ev_dense",
            source_id="doc_dense",
            citation_anchor="urn:fact:dense",
            chunk_digest="1" * 32,
            confidence_score=0.91,
            dense_score=0.91,
            bm25_score=0.10,
            allowed_prompt_slot=ALLOWED_PROMPT_SLOT_C0_EVIDENCE_DATA_ONLY,
            support_status=SUPPORT_STATUS_PASS,
        ),
        EvidenceItem(
            source="chromadb:project_evidence:doc_bm25",
            content="Exact keyword token match",
            source_type="fact_vectors",
            evidence_id="ev_bm25",
            source_id="doc_bm25",
            citation_anchor="urn:fact:bm25",
            chunk_digest="2" * 32,
            confidence_score=0.45,
            dense_score=0.35,
            bm25_score=9.20,
            allowed_prompt_slot=ALLOWED_PROMPT_SLOT_C0_EVIDENCE_DATA_ONLY,
            support_status=SUPPORT_STATUS_PASS,
        ),
    ]
    monkeypatch.setattr(c02_product_hybrid_retrieval, "product_hybrid_retrieval_required", lambda _sid: True)
    monkeypatch.setattr(c02_product_hybrid_retrieval, "_open_c02_fact_vectors_collection", lambda _p, _s: object())
    monkeypatch.setattr(c02_product_hybrid_retrieval, "_enforce_mandatory_lanes", lambda **_kw: None)
    monkeypatch.setattr(
        "apps_rg.runtime.embedding_settings.apply_apps_rg_embedding_env_guards",
        lambda **_kw: None,
    )
    monkeypatch.setattr(
        "apps_rg.runtime.embedding_settings.resolve_apps_rg_embedding_settings",
        lambda **_kw: type("_Emb", (), {"route_result": "OK", "decisive_reason": ""})(),
    )
    monkeypatch.setattr(
        "apps_rg.runtime.bindings.c0_binding._perform_bounded_section_retrieval",
        lambda *_a, **_kw: (list(items), [], "PASS", ["ref:sparse:OK:test"], [], []),
    )

    c02_d: dict[str, Any] = c02_product_hybrid_retrieval.perform_product_hybrid_retrieval(
        section_id="competencies",
        app_payload={"jd_text": "Enterprise AI platform leadership"},
        evidence_digest="dig",
        timestamp_iso="2026-11-29T12:00:00Z",
        chromadb_path=str(tmp_path),
        calibration_bundle_path=dense_bundle,
    )
    c02_b: dict[str, Any] = c02_product_hybrid_retrieval.perform_product_hybrid_retrieval(
        section_id="competencies",
        app_payload={"jd_text": "Enterprise AI platform leadership"},
        evidence_digest="dig",
        timestamp_iso="2026-11-29T12:00:00Z",
        chromadb_path=str(tmp_path),
        calibration_bundle_path=bm25_bundle,
    )
    c02_abs: dict[str, Any] = c02_product_hybrid_retrieval.perform_product_hybrid_retrieval(
        section_id="competencies",
        app_payload={"jd_text": "Out of scope semiconductor EUV lithography"},
        evidence_digest="dig",
        timestamp_iso="2026-11-29T12:00:00Z",
        chromadb_path=str(tmp_path),
        calibration_bundle_path=abstain_bundle,
    )

    assert c02_d["abstained"] is False
    assert c02_b["abstained"] is False
    assert c02_d["enrichment_items"][0].evidence_id == "ev_dense"
    assert c02_b["enrichment_items"][0].evidence_id == "ev_bm25"
    assert c02_abs["abstained"] is True
    assert c02_abs["enrichment_items"] == []
    assert c02_abs["c02_vector_query"]["c0_retrieval_mode"] == "abstained_below_tau_abstain"
    assert c02_abs["c02_vector_query"]["status"] == "ABSTAINED"
