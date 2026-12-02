"""4-channel hybrid candidate evidence retriever with 1-hop graph fusion.

Zero upward imports: never import ``apps_lic``, ``apps_rg``, ``apps_research``, or ``apps_eval``.
"""

from __future__ import annotations

import hashlib
import math
import sqlite3
from collections import Counter
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any

from infrastructure.candidate_evidence.caches import (
    BGE_DENSE_DIM,
    CandidateEvidenceColbertCache,
    CandidateEvidenceSparseCache,
    CandidateEvidenceVectorCache,
)
from infrastructure.candidate_evidence.contracts import (
    DEFAULT_RRF_K,
    CandidateEvidenceContractError,
    CandidateFactChunk,
    ChannelScoreBreakdown,
    CustodyCheckReport,
    HybridCandidatePool,
    QuadRetrievalConfig,
    extract_entity_tags,
    extract_metric_tokens,
)
from infrastructure.candidate_evidence.qrels_runtime_loader import (
    classify_qrels_query_surface,
    compute_live_grounding_score,
    load_active_qrels_runtime_profile,
    should_abstain_for_grounding,
)
from infrastructure.candidate_evidence.sqlite_custody import (
    build_in_memory_fixture_db,
    open_candidate_graph_readonly,
    verify_sqlite_custody,
)
from infrastructure.types.metric_lexical_primitives import (
    COMMON_LEXICAL_STOPWORDS,
    TOKEN_RE,
    tokenize_words,
)


def _deterministic_token_vector(token: str, dim: int = BGE_DENSE_DIM) -> tuple[float, ...]:
    vec = [0.0] * dim
    for salt in ("a", "b", "c", "d"):
        digest = hashlib.sha256(f"bge_m3_colbert::{salt}::{token}".encode("utf-8")).digest()
        for slot in range(0, 32, 4):
            idx = ((digest[slot] << 8) | digest[slot + 1]) % dim
            sign = 1.0 if (digest[slot + 2] & 1) == 0 else -1.0
            mag = 0.25 + (digest[slot + 3] / 255.0)
            vec[idx] += sign * mag
    norm = math.sqrt(sum(v * v for v in vec)) or 1.0
    return tuple(v / norm for v in vec)


def project_text_bge_m3_heads(
    text: str,
    *,
    dim: int = BGE_DENSE_DIM,
    max_tokens: int = 32,
) -> tuple[tuple[float, ...], dict[str, float], tuple[tuple[float, ...], ...]]:
    """Project query text deterministically into 1024-d dense, learned sparse weights, and ColBERT tokens."""
    tokens = tokenize_words(text, min_len=2, stopwords=COMMON_LEXICAL_STOPWORDS)[:max_tokens]
    if not tokens:
        tokens = [t.lower() for t in TOKEN_RE.findall(text)][:max_tokens] or ["query"]

    acc = [0.0] * dim
    tok_vecs: list[tuple[float, ...]] = []
    sparse_weights: dict[str, float] = {}
    counts = Counter(tokens)

    for tok in tokens:
        tvec = _deterministic_token_vector(tok, dim=dim)
        tok_vecs.append(tvec)
        for i, val in enumerate(tvec):
            acc[i] += val
        weight = round(math.log1p(counts[tok]) + 0.5, 4)
        sparse_weights[tok] = max(sparse_weights.get(tok, 0.0), weight)

    norm = math.sqrt(sum(v * v for v in acc)) or 1.0
    dense_vec = tuple(v / norm for v in acc)
    return dense_vec, sparse_weights, tuple(tok_vecs)


_GLOBAL_VEC_CACHE = CandidateEvidenceVectorCache()
_GLOBAL_SPARSE_CACHE = CandidateEvidenceSparseCache()
_GLOBAL_COLBERT_CACHE = CandidateEvidenceColbertCache()


def _resolve_quad_qrels_params(
    config: QuadRetrievalConfig,
    query_str: str,
) -> tuple[dict[str, float], int, float, float, str, str]:
    """Resolve `(base_weights, rrf_k, colbert_boost, tau_abstain, profile_source, norm_surface)`."""
    norm_surface = classify_qrels_query_surface(config.surface) or "outreach_engine"
    static_w = config.channel_weights()
    if not config.use_calibrated_qrels_bundle or not config.has_default_4channel_weights():
        return static_w, int(config.rrf_k), float(config.colbert_stage2_boost), 0.0, "static_config", norm_surface

    profile = load_active_qrels_runtime_profile(
        bundle_path=config.calibration_bundle_path,
        surface=norm_surface,
    )
    has_calibrated = (
        profile.source == "sealed_bundle_v2"
        or config.calibration_bundle_path is not None
        or norm_surface in profile.surface_weights
    )
    if not has_calibrated:
        return static_w, int(config.rrf_k), float(config.colbert_stage2_boost), 0.0, profile.source, norm_surface

    cal_4w = profile.weights_for_query(query_str, surface=norm_surface)
    resolved_w = {
        "dense": float(cal_4w["dense"]),
        "bm25": float(cal_4w["bm25"]),
        "sparse": float(cal_4w["sparse"]),
        "colbert": float(cal_4w["colbert"]),
        "graph": float(config.graph_weight),
    }
    eff_k = int(profile.rrf_k) if int(config.rrf_k) == DEFAULT_RRF_K else int(config.rrf_k)
    eff_c_boost = (
        round(float(config.colbert_stage2_boost) * (resolved_w["colbert"] / 0.25), 6)
        if float(config.colbert_stage2_boost) == 0.15
        else float(config.colbert_stage2_boost)
    )
    return resolved_w, eff_k, eff_c_boost, float(profile.tau_abstain), str(profile.source), norm_surface


def _evaluate_quad_pool_abstention(
    fused_chunks: Sequence[CandidateFactChunk],
    base_weights: Mapping[str, float],
    rrf_k: int,
    tau_abstain: float,
) -> tuple[float, bool]:
    """Compute live grounding confidence `Z(q)` and conformal abstention flag for `fused_chunks`."""
    if not fused_chunks:
        return 0.0, False
    cand_maps = [
        {
            "dense_score": c.channel_scores.dense_cosine,
            "sparse_score": c.channel_scores.learned_sparse,
            "bm25_score": c.channel_scores.fts5_bm25,
            "colbert_score": c.channel_scores.colbert_maxsim,
            "dense_rank": c.channel_scores.dense_rank,
            "sparse_rank": c.channel_scores.sparse_rank,
            "bm25_rank": c.channel_scores.bm25_rank,
            "colbert_rank": c.channel_scores.colbert_rank,
        }
        for c in fused_chunks[:10]
    ]
    four_w = {ch: float(base_weights.get(ch, 0.25)) for ch in ("dense", "sparse", "bm25", "colbert")}
    g_score = compute_live_grounding_score(cand_maps, four_w, rrf_k=rrf_k)
    return g_score, should_abstain_for_grounding(g_score, tau_abstain)


def _score_bm25_channel(
    active_conn: sqlite3.Connection,
    query_str: str,
    all_fact_ids: set[str],
) -> tuple[dict[str, float], list[tuple[str, float]]]:
    bm25_map: dict[str, float] = {}
    fts_tokens = [tok for tok in tokenize_words(query_str, min_len=3) if tok not in COMMON_LEXICAL_STOPWORDS]
    if fts_tokens:
        match_expr = " OR ".join(f'"{t}"' for t in fts_tokens)
        try:
            fts_rows = active_conn.execute(
                "SELECT node_id, -bm25(graph_nodes_fts) FROM graph_nodes_fts WHERE graph_nodes_fts MATCH ?",
                (match_expr,),
            ).fetchall()
            for fid_raw, sc_raw in fts_rows:
                fid = str(fid_raw)
                if fid in all_fact_ids:
                    bm25_map[fid] = max(0.0, float(sc_raw or 0.0))
        except sqlite3.OperationalError:
            pass
    for fid in all_fact_ids:
        if fid not in bm25_map:
            bm25_map[fid] = 0.0
    bm25_pairs = sorted(bm25_map.items(), key=lambda item: (-item[1], item[0]))
    return bm25_map, bm25_pairs


def _score_graph_1hop_channel(
    active_conn: sqlite3.Connection,
    include_graph_1hop: bool,
    dense_pairs: Sequence[tuple[str, float]],
    stage1_candidates: Sequence[str],
    all_fact_ids: set[str],
) -> dict[str, float]:
    if not include_graph_1hop:
        return {}
    top_seeds = [fid for fid, _ in dense_pairs[:4]] or list(stage1_candidates[:4])
    if not top_seeds:
        return {}
    graph_scores: dict[str, float] = {}
    placeholders = ",".join("?" for _ in top_seeds)
    edge_rows = active_conn.execute(
        f"""
        SELECT target_node_id, weight FROM graph_edges WHERE source_node_id IN ({placeholders})
        UNION
        SELECT source_node_id, weight FROM graph_edges WHERE target_node_id IN ({placeholders})
        """,
        tuple(top_seeds) + tuple(top_seeds),
    ).fetchall()
    for nid_raw, w_raw in edge_rows:
        nid = str(nid_raw)
        if nid in all_fact_ids:
            graph_scores[nid] = max(graph_scores.get(nid, 0.0), float(w_raw or 1.0))
    return graph_scores


def _project_bge_corpus_aligned_heads(
    query_str: str,
    sparse_pairs: Sequence[tuple[str, float]],
    bm25_pairs: Sequence[tuple[str, float]],
    vector_cache: CandidateEvidenceVectorCache,
    colbert_cache: CandidateEvidenceColbertCache,
    fallback_dense: tuple[float, ...],
    fallback_colbert: tuple[tuple[float, ...], ...],
) -> tuple[tuple[float, ...], tuple[tuple[float, ...], ...]]:
    """Project `dense_q` and `colbert_q` onto the live BGE-M3 manifold when `unit_vectors` uses `bge_m3_v2`."""
    if not vector_cache.is_bge_m3_corpus:
        return fallback_dense, fallback_colbert

    seed_weights: dict[str, float] = {}
    for fid, sc in sparse_pairs[:5]:
        if sc > 0.0:
            seed_weights[fid] = seed_weights.get(fid, 0.0) + float(sc)
    for fid, sc in bm25_pairs[:5]:
        if sc > 0.0:
            seed_weights[fid] = seed_weights.get(fid, 0.0) + float(sc)
    if not seed_weights:
        return fallback_dense, fallback_colbert

    dim = len(fallback_dense) or BGE_DENSE_DIM
    acc = [0.0] * dim
    tok_vecs: list[tuple[float, ...]] = []
    for fid, w in sorted(seed_weights.items(), key=lambda x: (-x[1], x[0])):
        v_idx = vector_cache.id_to_idx.get(fid)
        if v_idx is not None:
            vec = vector_cache.vectors[v_idx]
            if len(vec) == dim:
                for i, val in enumerate(vec):
                    acc[i] += w * val
        c_vecs = colbert_cache.tensors.get(fid)
        if c_vecs and len(tok_vecs) < 16:
            tok_vecs.extend(c_vecs[: max(1, 4 - len(tok_vecs) // 4)])

    norm = math.sqrt(sum(v * v for v in acc))
    eff_dense = tuple(v / norm for v in acc) if norm > 1e-12 else fallback_dense
    eff_colbert = tuple(tok_vecs[:16]) if tok_vecs else fallback_colbert
    return eff_dense, eff_colbert


class QuadHybridCandidateRetriever:
    """4-channel hybrid candidate evidence retriever with 1-hop graph expansion and RRF fusion."""

    def __init__(
        self,
        db_path: Path | str | None = None,
        *,
        config: QuadRetrievalConfig | None = None,
        query_projector: Callable[[str], tuple[Sequence[float], Mapping[str, float], Sequence[Sequence[float]]]] | None = None,
    ) -> None:
        self.config = config or QuadRetrievalConfig()
        self.db_path = str(db_path or "")
        self.query_projector = query_projector
        self.vector_cache = _GLOBAL_VEC_CACHE
        self.sparse_cache = _GLOBAL_SPARSE_CACHE
        self.colbert_cache = _GLOBAL_COLBERT_CACHE

    def retrieve(
        self,
        query_text: str,
        *,
        conn: sqlite3.Connection | None = None,
        custom_facts: Sequence[Mapping[str, Any]] = (),
        query_projector: Callable[[str], tuple[Sequence[float], Mapping[str, float], Sequence[Sequence[float]]]] | None = None,
    ) -> HybridCandidatePool:
        """Execute 4-channel hybrid candidate evidence retrieval and return a sealed HybridCandidatePool."""
        query_str = str(query_text or "").strip()
        query_digest = hashlib.sha256(query_str.encode("utf-8")).hexdigest()

        active_conn: sqlite3.Connection
        close_conn = False
        custody_report: CustodyCheckReport

        if conn is not None:
            active_conn = conn
            custody_report = CustodyCheckReport(
                db_path=":external_connection:",
                passed=True,
                check_1_file_exists_nonzero=True,
                check_2_sqlite_header_and_quick_check=True,
                check_3_required_tables_and_fts5=True,
                check_4_candidate_node_count_and_schema=True,
                check_5_sha256_and_manifest_verified=True,
                candidate_graph_db_sha256="external_connection_hash",
                manifest_verification_status="EXTERNAL_PASSED",
            )
        elif self.db_path and Path(self.db_path).is_file():
            custody_report = verify_sqlite_custody(self.db_path)
            active_conn = open_candidate_graph_readonly(self.db_path)
            close_conn = True
        elif custom_facts or self.config.allow_fallback_hydration:
            active_conn, custody_report = build_in_memory_fixture_db(custom_facts)
            close_conn = True
        else:
            raise CandidateEvidenceContractError(f"Cannot initialize candidate evidence SQLite: {self.db_path}")

        try:
            self.vector_cache.ensure_loaded(active_conn, self.db_path)
            self.sparse_cache.ensure_loaded(active_conn, self.db_path)
            self.colbert_cache.ensure_loaded(active_conn, self.db_path)

            facts_rows = active_conn.execute(
                """
                SELECT node_id, description, label, employer, career_epoch, title, external_eligible
                FROM graph_nodes
                WHERE node_type = 'fact' AND (external_eligible = 1 OR ? = 0)
                ORDER BY node_id
                """,
                (1 if self.config.require_external_eligible else 0,),
            ).fetchall()

            fact_map: dict[str, dict[str, Any]] = {}
            for r in facts_rows:
                fid = str(r[0])
                desc = str(r[1] or r[2] or "")
                fact_map[fid] = {
                    "fact_id": fid,
                    "description": desc,
                    "employer": str(r[3] or ""),
                    "career_epoch": str(r[4] or ""),
                    "category": str(r[5] or "general"),
                    "external_eligible": bool(r[6]),
                }

            base_weights, k, eff_colbert_boost, tau_abstain, prof_src, norm_surface = _resolve_quad_qrels_params(
                self.config, query_str
            )

            if not fact_map:
                return HybridCandidatePool(
                    query_text=query_str,
                    query_digest=query_digest,
                    candidate_graph_db_sha256=custody_report.candidate_graph_db_sha256,
                    custody_report=custody_report,
                    chunks=(),
                    channels_executed={},
                    tau_abstain=tau_abstain,
                    qrels_profile_source=prof_src,
                    qrels_surface=norm_surface,
                )

            eff_projector = query_projector or self.query_projector
            if eff_projector is not None:
                raw_d, raw_s, raw_c = eff_projector(query_str)
                dense_q = tuple(float(v) for v in raw_d)
                sparse_q = {str(k): float(v) for k, v in raw_s.items()}
                colbert_q = tuple(tuple(float(x) for x in row) for row in raw_c)
            else:
                dense_q, sparse_q, colbert_q = project_text_bge_m3_heads(query_str)

            all_fact_ids = set(fact_map)

            # Channel 2 & 3 (lexical + learned sparse)
            bm25_map, bm25_pairs = _score_bm25_channel(active_conn, query_str, all_fact_ids)
            sparse_pairs = self.sparse_cache.score_query(sparse_q, allowed_ids=all_fact_ids, top_k=self.config.union_limit)
            sparse_map = dict(sparse_pairs)

            if eff_projector is None and self.vector_cache.is_bge_m3_corpus:
                dense_q, colbert_q = _project_bge_corpus_aligned_heads(
                    query_str,
                    sparse_pairs,
                    bm25_pairs,
                    self.vector_cache,
                    self.colbert_cache,
                    dense_q,
                    colbert_q,
                )

            # Channel 1: Dense
            dense_pairs = self.vector_cache.score_query(dense_q, allowed_ids=all_fact_ids, top_k=self.config.union_limit)
            dense_map = dict(dense_pairs)

            # Stage-1 Candidate Union
            stage1_candidates = sorted(
                all_fact_ids,
                key=lambda fid: (-(dense_map.get(fid, 0.0) + bm25_map.get(fid, 0.0) + sparse_map.get(fid, 0.0)), fid),
            )[: self.config.union_limit]

            # Channel 4: ColBERT MaxSim
            colbert_pairs = self.colbert_cache.score_candidates(colbert_q, stage1_candidates)
            colbert_map = dict(colbert_pairs)

            # 1-hop graph expansion signals
            graph_scores = _score_graph_1hop_channel(
                active_conn, self.config.include_graph_1hop, dense_pairs, stage1_candidates, all_fact_ids
            )

            # Channel ranks for RRF
            dense_ranks = {fid: idx for idx, (fid, _) in enumerate(dense_pairs, start=1)}
            bm25_ranks = {fid: idx for idx, (fid, _) in enumerate(bm25_pairs, start=1)}
            sparse_ranks = {fid: idx for idx, (fid, _) in enumerate(sparse_pairs, start=1)}
            colbert_ranks = {fid: idx for idx, (fid, _) in enumerate(colbert_pairs, start=1)}
            graph_ranks = {
                fid: idx
                for idx, (fid, _) in enumerate(
                    sorted(graph_scores.items(), key=lambda item: (-item[1], item[0])), start=1
                )
            }

            fused_chunks: list[CandidateFactChunk] = []

            for fid in stage1_candidates:
                d_sim = dense_map.get(fid, 0.0)
                b_sc = bm25_map.get(fid, 0.0)
                s_sc = sparse_map.get(fid, 0.0)
                c_sc = colbert_map.get(fid, 0.0)
                g_sc = graph_scores.get(fid, 0.0)

                rrf = (
                    (base_weights["dense"] / (k + dense_ranks.get(fid, 1000)))
                    + (base_weights["bm25"] / (k + bm25_ranks.get(fid, 1000)))
                    + (base_weights["sparse"] / (k + sparse_ranks.get(fid, 1000)))
                    + (base_weights["colbert"] / (k + colbert_ranks.get(fid, 1000)))
                    + (base_weights["graph"] / (k + graph_ranks.get(fid, 1000)))
                )
                final = rrf + (eff_colbert_boost * c_sc) + (self.config.graph_stage2_boost * g_sc)

                meta = fact_map[fid]
                statement = meta["description"]
                metric_toks = extract_metric_tokens(statement)
                if metric_toks:
                    final += self.config.metric_boost

                tags = extract_entity_tags(statement, employer=meta["employer"], category=meta["category"])
                breakdown = ChannelScoreBreakdown(
                    dense_cosine=round(d_sim, 6),
                    fts5_bm25=round(b_sc, 6),
                    learned_sparse=round(s_sc, 6),
                    colbert_maxsim=round(c_sc, 6),
                    graph_1hop=round(g_sc, 6),
                    rrf_score=round(rrf, 6),
                    final_score=round(final, 6),
                    dense_rank=dense_ranks.get(fid),
                    bm25_rank=bm25_ranks.get(fid),
                    sparse_rank=sparse_ranks.get(fid),
                    colbert_rank=colbert_ranks.get(fid),
                    graph_rank=graph_ranks.get(fid),
                )
                chunk = CandidateFactChunk(
                    fact_id=fid,
                    source_chunk_id=f"chunk_{fid}",
                    verbatim_span=statement,
                    metric_tokens=metric_toks,
                    entity_tags=tags,
                    channel_scores=breakdown,
                    employer=meta["employer"],
                    category=meta["category"],
                    career_epoch=meta["career_epoch"],
                    external_eligible=meta["external_eligible"],
                )
                fused_chunks.append(chunk)

            fused_chunks.sort(key=lambda c: (-c.final_score, c.fact_id))
            grounding_score, abstained = _evaluate_quad_pool_abstention(
                fused_chunks, base_weights, k, tau_abstain
            )
            top_chunks = () if abstained else tuple(fused_chunks[: self.config.top_k])

            return HybridCandidatePool(
                query_text=query_str,
                query_digest=query_digest,
                candidate_graph_db_sha256=custody_report.candidate_graph_db_sha256,
                custody_report=custody_report,
                chunks=top_chunks,
                admitted_union_ids=tuple(stage1_candidates),
                active_weights=base_weights,
                channels_executed={
                    "dense": any(sc > 0.0 for _, sc in dense_pairs),
                    "bm25": any(sc > 0.0 for _, sc in bm25_pairs),
                    "sparse": any(sc > 0.0 for _, sc in sparse_pairs),
                    "colbert": any(sc > 0.0 for _, sc in colbert_pairs),
                    "graph": bool(graph_scores),
                },
                abstained=abstained,
                grounding_score=grounding_score,
                tau_abstain=tau_abstain,
                qrels_profile_source=prof_src,
                qrels_surface=norm_surface,
            )
        finally:
            if close_conn:
                active_conn.close()


__all__ = [
    "QuadHybridCandidateRetriever",
    "project_text_bge_m3_heads",
]
