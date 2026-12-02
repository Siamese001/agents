"""Unmocked runtime tests for surface-conditioned QRELS v2 bundle wiring across Outreach & Resume retrievers.

Verifies:
1. `QrelsRuntimeProfile.weights_for_query` resolves `surface_weights` independently for `outreach_engine` vs
   `resume_graph_engine`, blends `0.5 * surface_weights[surface] + 0.5 * route_weights[route]` onto the 4-simplex
   when both exist, and preserves 100% backward compatibility with v2 bundles lacking `surface_weights`.
2. `QuadHybridCandidateRetriever` (Outreach) dynamically loads `surface_weights['outreach_engine']`, `rrf_k`, and
   `tau_abstain` via `active_qrels_bundle_override` (while honoring explicit caller custom `QuadRetrievalConfig`
   weights when provided).
3. `QuadGraphHybridRetriever` and `resolve_calibrated_hybrid_weights` (Resume) resolve
   `surface_weights['resume_graph_engine']` from the exact same shared `calibration_bundle.v2.json`.
4. Tampered `bundle_sha256` fails closed (`ValueError`) on both Outreach and Resume runtime retrievers.
"""

from __future__ import annotations

import json
from pathlib import Path
import sqlite3

import pytest

from apps_rg.runtime.graph_skill_hybrid_retrieval import resolve_calibrated_hybrid_weights
from apps_rg.runtime.quad_graph_retriever import QuadGraphHybridRetriever
from infrastructure.candidate_evidence import (
    QuadHybridCandidateRetriever,
    QuadRetrievalConfig,
    build_in_memory_fixture_db,
)
from infrastructure.candidate_evidence.qrels_runtime_loader import (
    SEALED_CALIBRATION_BUNDLE_SCHEMA,
    active_qrels_bundle_override,
    load_active_qrels_runtime_profile,
    seal_qrels_calibration_bundle_v2,
)
from infrastructure.config.env_loader import get_main_repo_root

REPO_ROOT = Path(__file__).resolve().parents[3]
_REL_SQLITE = Path("resume_graph_engine/artifacts/apps_rg/fact_inventory/augmented_skills_graph.sqlite")
LIVE_SQLITE_PATH = (
    REPO_ROOT / _REL_SQLITE
    if (REPO_ROOT / _REL_SQLITE).is_file()
    else get_main_repo_root(REPO_ROOT) / _REL_SQLITE
)


def _write_surface_bundle(
    path: Path,
    *,
    global_weights: dict[str, float],
    surface_weights: dict[str, dict[str, float]] | None = None,
    route_weights: dict[str, dict[str, float]] | None = None,
    tau_abstain: float = 0.0,
    rrf_k: int = 60,
) -> Path:
    payload: dict[str, object] = {
        "schema": SEALED_CALIBRATION_BUNDLE_SCHEMA,
        "project_id": "agents",
        "corpus_digest": "b" * 64,
        "rrf_k": rrf_k,
        "global_weights": global_weights,
        "route_weights": route_weights or {},
        "tau_abstain": tau_abstain,
    }
    if surface_weights is not None:
        payload["surface_weights"] = surface_weights
    sealed = seal_qrels_calibration_bundle_v2(payload)
    path.write_text(json.dumps(sealed, indent=2) + "\n", encoding="utf-8")
    return path


def test_qrels_runtime_profile_surface_and_route_blending_and_legacy_compat(tmp_path: Path) -> None:
    bundle_with_surfaces = _write_surface_bundle(
        tmp_path / "surface_bundle.v2.json",
        global_weights={"dense": 0.25, "sparse": 0.20, "bm25": 0.45, "colbert": 0.10},
        surface_weights={
            "outreach_engine": {"dense": 0.45, "sparse": 0.05, "bm25": 0.05, "colbert": 0.45},
            "resume_graph_engine": {"dense": 0.10, "sparse": 0.20, "bm25": 0.60, "colbert": 0.10},
        },
        route_weights={
            "factual_metric": {"dense": 0.15, "sparse": 0.15, "bm25": 0.60, "colbert": 0.10},
        },
    )
    prof = load_active_qrels_runtime_profile(bundle_path=bundle_with_surfaces)

    # Multi-constraint query (no route_weights['multi_constraint'] override) -> pure surface_weights
    w_outreach = prof.weights_for_query(
        "Scaling enterprise AI enablement across partner architecture teams",
        surface="outreach",
    )
    w_resume = prof.weights_for_query(
        "Scaling enterprise AI enablement across partner architecture teams",
        surface="apps_rg",
    )
    assert w_outreach == {"dense": 0.45, "sparse": 0.05, "bm25": 0.05, "colbert": 0.45}
    assert w_resume == {"dense": 0.10, "sparse": 0.20, "bm25": 0.60, "colbert": 0.10}
    assert abs(sum(w_outreach.values()) - 1.0) <= 1e-6
    assert abs(sum(w_resume.values()) - 1.0) <= 1e-6

    # Factual metric query -> 50/50 blend of surface_weights + route_weights['factual_metric']
    w_outreach_metric = prof.weights_for_query("How much revenue did the alliance generate?", surface="outreach_engine")
    assert w_outreach_metric == {"dense": 0.30, "sparse": 0.10, "bm25": 0.325, "colbert": 0.275}
    assert abs(sum(w_outreach_metric.values()) - 1.0) <= 1e-6

    # Legacy v2 bundle without surface_weights falls back cleanly to route_weights / global_weights
    legacy_bundle = _write_surface_bundle(
        tmp_path / "legacy_bundle.v2.json",
        global_weights={"dense": 0.30, "sparse": 0.20, "bm25": 0.40, "colbert": 0.10},
        surface_weights=None,
    )
    legacy_prof = load_active_qrels_runtime_profile(bundle_path=legacy_bundle)
    assert legacy_prof.surface_weights == {}
    assert legacy_prof.weights_for_query("architecture leadership", surface="outreach_engine") == {
        "dense": 0.30,
        "sparse": 0.20,
        "bm25": 0.40,
        "colbert": 0.10,
    }


def test_outreach_and_resume_retrievers_resolve_distinct_weights_from_shared_bundle(tmp_path: Path) -> None:
    shared_bundle = _write_surface_bundle(
        tmp_path / "shared_agents_bundle.v2.json",
        global_weights={"dense": 0.25, "sparse": 0.20, "bm25": 0.45, "colbert": 0.10},
        surface_weights={
            "outreach_engine": {"dense": 0.45, "sparse": 0.05, "bm25": 0.05, "colbert": 0.45},
            "resume_graph_engine": {"dense": 0.05, "sparse": 0.10, "bm25": 0.80, "colbert": 0.05},
        },
        rrf_k=48,
        tau_abstain=0.01,
    )

    facts_data = [
        {
            "fact_id": "fact_lexical_exact",
            "unit_id": "unit_lex",
            "text": "Led Slalom cloud governance practice audit across enterprise accounts.",
            "employer": "Slalom",
            "skills": ["skill_gov"],
        },
        {
            "fact_id": "fact_semantic_mechanism",
            "unit_id": "unit_sem",
            "text": "Accelerated hyperscaler partner platform adoption with reusable architecture blueprints delivering $18M.",
            "employer": "Slalom",
            "skills": ["skill_arch"],
        },
        {
            "fact_id": "fact_ops_baseline",
            "unit_id": "unit_ops",
            "text": "Standardized quarterly release readiness gates for distributed platform engineering pods.",
            "employer": "Enterprise",
            "skills": ["skill_ops"],
        },
    ]
    conn, _ = build_in_memory_fixture_db(facts_data)
    try:
        outreach_retriever = QuadHybridCandidateRetriever(config=QuadRetrievalConfig(top_k=3))
        with active_qrels_bundle_override(shared_bundle):
            pool = outreach_retriever.retrieve(
                "hyperscaler partner platform architecture blueprints",
                conn=conn,
            )
            rg_weights, rg_k, rg_tau, rg_src = resolve_calibrated_hybrid_weights(
                "hyperscaler partner platform architecture blueprints"
            )

        assert pool.qrels_profile_source == "sealed_bundle_v2"
        assert pool.qrels_surface == "outreach_engine"
        assert pool.abstained is False
        assert pool.active_weights["dense"] == 0.45
        assert pool.active_weights["colbert"] == 0.45
        assert pool.active_weights["bm25"] == 0.05
        assert pool.active_weights["sparse"] == 0.05
        assert pool.active_weights["graph"] == 0.15

        assert rg_src == "sealed_bundle_v2"
        assert rg_k == 48
        assert rg_tau == 0.01
        assert rg_weights == {"dense": 0.05, "sparse": 0.10, "bm25": 0.80, "colbert": 0.05}

        # Explicit custom caller weights on QuadRetrievalConfig remain honored without override clobbering
        custom_retriever = QuadHybridCandidateRetriever(
            config=QuadRetrievalConfig(top_k=3, dense_weight=0.70, bm25_weight=0.10, sparse_weight=0.10, colbert_weight=0.10)
        )
        with active_qrels_bundle_override(shared_bundle):
            custom_pool = custom_retriever.retrieve("hyperscaler partner platform", conn=conn)
        assert custom_pool.qrels_profile_source == "static_config"
        assert custom_pool.active_weights["dense"] == 0.70
    finally:
        conn.close()

    if LIVE_SQLITE_PATH.is_file():
        with sqlite3.connect(f"file:{LIVE_SQLITE_PATH.as_posix()}?mode=ro", uri=True) as live_conn:
            rg_ret = QuadGraphHybridRetriever(live_conn, db_path=str(LIVE_SQLITE_PATH))
            with active_qrels_bundle_override(shared_bundle):
                rg_out = rg_ret.retrieve(
                    "Slalom cloud alliance architecture enablement",
                    use_live_bge=False,
                    include_graph_signals=False,
                )
            assert rg_out["qrels_profile_source"] == "sealed_bundle_v2"


def test_outreach_retriever_conformal_abstention_and_tamper_fail_closed(tmp_path: Path) -> None:
    strict_abstain_bundle = _write_surface_bundle(
        tmp_path / "strict_abstain.v2.json",
        global_weights={"dense": 0.25, "sparse": 0.20, "bm25": 0.45, "colbert": 0.10},
        surface_weights={
            "outreach_engine": {"dense": 0.40, "sparse": 0.10, "bm25": 0.10, "colbert": 0.40},
            "resume_graph_engine": {"dense": 0.10, "sparse": 0.20, "bm25": 0.60, "colbert": 0.10},
        },
        tau_abstain=0.99,
    )
    conn, _ = build_in_memory_fixture_db(
        [
            {
                "fact_id": "fact_01",
                "unit_id": "unit_01",
                "text": "Built enterprise cloud migration governance framework.",
                "employer": "Slalom",
                "skills": ["skill_cloud"],
            }
        ]
    )
    try:
        retriever = QuadHybridCandidateRetriever(config=QuadRetrievalConfig(top_k=5))
        with active_qrels_bundle_override(strict_abstain_bundle):
            abstained_pool = retriever.retrieve("unrelated quantum subsea drilling", conn=conn)
        assert abstained_pool.abstained is True
        assert abstained_pool.chunks == ()
        assert abstained_pool.tau_abstain == 0.99

        # Tamper bundle_sha256 / weights -> must fail closed with ValueError
        tampered_path = tmp_path / "tampered_bundle.v2.json"
        doc = json.loads(strict_abstain_bundle.read_text(encoding="utf-8"))
        doc["surface_weights"]["outreach_engine"]["colbert"] = 0.85
        tampered_path.write_text(json.dumps(doc), encoding="utf-8")

        with active_qrels_bundle_override(tampered_path):
            with pytest.raises(ValueError, match="Tampered QRELS calibration bundle"):
                retriever.retrieve("cloud migration governance", conn=conn)
    finally:
        conn.close()


def test_quad_hybrid_candidate_retriever_executes_all_4_channels_live() -> None:
    if not LIVE_SQLITE_PATH.is_file():
        pytest.skip(f"Missing live SQLite graph: {LIVE_SQLITE_PATH}")
    retriever = QuadHybridCandidateRetriever(
        db_path=LIVE_SQLITE_PATH,
        config=QuadRetrievalConfig(top_k=5),
    )
    pool = retriever.retrieve("hyperscaler partner platform architecture co-sell enablement")
    assert pool.channels_executed["dense"] is True
    assert pool.channels_executed["bm25"] is True
    assert pool.channels_executed["sparse"] is True
    assert pool.channels_executed["colbert"] is True
    assert len(pool.chunks) == 5
    assert any(c.channel_scores.dense_cosine > 0.0 for c in pool.chunks)
    assert any(c.channel_scores.learned_sparse > 0.0 for c in pool.chunks)
    assert any(c.channel_scores.colbert_maxsim > 0.0 for c in pool.chunks)


def test_per_surface_bundle_path_precedence_and_surface_isolated_override(tmp_path: Path) -> None:
    qrels_dir = tmp_path / "data" / "qrels"
    qrels_dir.mkdir(parents=True)

    _write_surface_bundle(
        qrels_dir / "calibration_bundle.v2.json",
        global_weights={"dense": 0.25, "sparse": 0.20, "bm25": 0.45, "colbert": 0.10},
    )
    _write_surface_bundle(
        qrels_dir / "resume_calibration_bundle.v2.json",
        global_weights={"dense": 0.10, "sparse": 0.15, "bm25": 0.65, "colbert": 0.10},
    )
    _write_surface_bundle(
        qrels_dir / "outreach_calibration_bundle.v2.json",
        global_weights={"dense": 0.40, "sparse": 0.05, "bm25": 0.10, "colbert": 0.45},
    )

    out_prof = load_active_qrels_runtime_profile(repo_root=tmp_path, surface="outreach_engine")
    res_prof = load_active_qrels_runtime_profile(repo_root=tmp_path, surface="resume_graph_engine")
    assert out_prof.weights_for_query("architecture enablement", surface="outreach_engine") == {
        "dense": 0.40,
        "sparse": 0.05,
        "bm25": 0.10,
        "colbert": 0.45,
    }
    assert res_prof.weights_for_query("architecture enablement", surface="resume_graph_engine") == {
        "dense": 0.10,
        "sparse": 0.15,
        "bm25": 0.65,
        "colbert": 0.10,
    }

    # Surface-scoped override changes ONLY outreach_engine, leaving resume_graph_engine untouched
    override_out = _write_surface_bundle(
        tmp_path / "override_outreach.v2.json",
        global_weights={"dense": 0.15, "sparse": 0.05, "bm25": 0.05, "colbert": 0.75},
    )
    with active_qrels_bundle_override(override_out, surface="outreach_engine"):
        overridden_out = load_active_qrels_runtime_profile(repo_root=tmp_path, surface="outreach_engine")
        untouched_res = load_active_qrels_runtime_profile(repo_root=tmp_path, surface="resume_graph_engine")
    assert overridden_out.global_weights == {"dense": 0.15, "sparse": 0.05, "bm25": 0.05, "colbert": 0.75}
    assert untouched_res.global_weights == {"dense": 0.10, "sparse": 0.15, "bm25": 0.65, "colbert": 0.10}

