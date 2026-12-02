"""Deterministic BM25 and RRF fusion for authority-bound C0.3 candidates."""

from __future__ import annotations

import math
import re
from collections import Counter
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

_TOKEN_RE = re.compile(r"[a-z0-9]+(?:[&+/.-][a-z0-9+]+)*")
_SIMPLE_ALNUM_RE = re.compile(r"[a-z0-9]+")

CALIBRATED_HYBRID_RRF_WEIGHTS: dict[str, float] = {
    "dense": 0.25,
    "sparse": 0.20,
    "bm25": 0.45,
    "colbert": 0.10,
}
DEFAULT_GRAPH_SIGNAL_WEIGHT = 0.15


def _load_qrels_runtime_module() -> Any:
    try:
        from infrastructure.candidate_evidence import qrels_runtime_loader

        return qrels_runtime_loader
    except ImportError:
        return None


def resolve_calibrated_hybrid_weights(
    query_text: str = "",
    *,
    bundle_path: Path | str | None = None,
    surface: str = "resume_graph_engine",
) -> tuple[dict[str, float], int, float, str]:
    """Resolve `(weights, rrf_k, tau_abstain, source)` dynamically from `qrels_runtime_loader`."""
    loader = _load_qrels_runtime_module()
    if loader is None:
        return dict(CALIBRATED_HYBRID_RRF_WEIGHTS), 60, 0.0, "static_fallback"
    profile = loader.load_active_qrels_runtime_profile(
        bundle_path=bundle_path,
        surface=surface,
    )
    return (
        profile.weights_for_query(query_text, surface=surface),
        int(profile.rrf_k),
        float(profile.tau_abstain),
        str(profile.source),
    )


def renormalize_active_rrf_weights(
    weights: Mapping[str, float],
    active_modalities: set[str],
) -> dict[str, float]:
    """Renormalize RRF weights across active non-empty retrieval channels."""
    filtered = {
        str(k): float(v)
        for k, v in weights.items()
        if str(k) in active_modalities and math.isfinite(float(v)) and float(v) > 0.0
    }
    total = math.fsum(filtered.values())
    if total <= 0.0:
        if not active_modalities:
            return {}
        equal = round(1.0 / len(active_modalities), 6)
        return {str(k): equal for k in sorted(active_modalities)}
    return {k: round(v / total, 6) for k, v in sorted(filtered.items())}


def compute_candidate_union(
    preliminary_ranks: Mapping[str, Mapping[str, int]],
    weights: Mapping[str, float],
    *,
    rrf_k: int = 60,
    union_limit: int = 100,
    min_per_modality: int | None = None,
) -> list[str]:
    """Form Stage-1 candidate union with DIE per-modality admission quota before RRF fill."""
    if rrf_k <= 0 or union_limit <= 0:
        raise GraphSkillHybridRetrievalError("rrf_k and union_limit must be positive")
    quota = (
        int(min_per_modality)
        if min_per_modality is not None
        else min(15, max(1, int(union_limit) // 4))
    )
    admitted: list[str] = []
    seen: set[str] = set()
    for modality in ("dense", "sparse", "bm25"):
        r_map = preliminary_ranks.get(modality, {})
        ordered = [rid for rid, _ in sorted(r_map.items(), key=lambda item: (item[1], item[0]))]
        count = 0
        for rid in ordered:
            if rid not in seen:
                seen.add(rid)
                admitted.append(rid)
                count += 1
            if count >= quota or len(admitted) >= union_limit:
                break
        if len(admitted) >= union_limit:
            return admitted[:union_limit]

    all_ids: set[str] = set()
    for r_map in preliminary_ranks.values():
        all_ids.update(r_map.keys())
    active_weights = renormalize_active_rrf_weights(
        weights, {m for m, r_map in preliminary_ranks.items() if r_map}
    )
    prelim_scores: list[tuple[float, str]] = []
    for rid in all_ids - seen:
        sc = 0.0
        for mod, w in active_weights.items():
            pos = preliminary_ranks.get(mod, {}).get(rid)
            if pos is not None:
                sc += float(w) / (rrf_k + pos)
        prelim_scores.append((sc, rid))
    prelim_scores.sort(key=lambda item: (-item[0], item[1]))
    for _, rid in prelim_scores:
        if len(admitted) >= union_limit:
            break
        admitted.append(rid)
    return admitted


def compute_graph_expand_signals(
    conn: Any,
    seed_ids: Sequence[str],
    candidate_ids: Sequence[str],
) -> tuple[dict[str, int], dict[str, float]]:
    """Compute 1-hop graph neighborhood/member/edge overlap signals from top seed records."""
    if not seed_ids or not candidate_ids:
        return {}, {}
    cand_set = {str(cid) for cid in candidate_ids}
    seed_set = {str(sid) for sid in seed_ids}

    seed_nodes: set[str] = set(seed_set)
    has_unit_member = bool(
        conn.execute("SELECT 1 FROM sqlite_master WHERE name = 'semantic_unit_member' LIMIT 1").fetchone()
    )
    if has_unit_member:
        placeholders = ",".join("?" for _ in seed_set)
        rows = conn.execute(
            f"SELECT member_id FROM semantic_unit_member WHERE unit_id IN ({placeholders}) AND member_kind = 'node'",
            tuple(sorted(seed_set)),
        ).fetchall()
        seed_nodes.update(str(r[0]) for r in rows if r[0])

    neighbor_counts: Counter[str] = Counter()
    has_edges = bool(
        conn.execute("SELECT 1 FROM sqlite_master WHERE name = 'graph_edges' LIMIT 1").fetchone()
    )
    if has_edges and seed_nodes:
        ph = ",".join("?" for _ in seed_nodes)
        params = tuple(sorted(seed_nodes))
        edge_rows = conn.execute(
            f"SELECT source_node_id, target_node_id, weight FROM graph_edges WHERE source_node_id IN ({ph}) OR target_node_id IN ({ph})",
            params + params,
        ).fetchall()
        for src, dst, w in edge_rows:
            wf = max(0.1, float(w or 1.0))
            if str(src) in seed_nodes:
                neighbor_counts[str(dst)] += wf
            if str(dst) in seed_nodes:
                neighbor_counts[str(src)] += wf

    scores: dict[str, float] = {}
    if has_unit_member and neighbor_counts:
        ph_c = ",".join("?" for _ in cand_set)
        u_rows = conn.execute(
            f"SELECT unit_id, member_id FROM semantic_unit_member WHERE unit_id IN ({ph_c}) AND member_kind = 'node'",
            tuple(sorted(cand_set)),
        ).fetchall()
        for uid, mid in u_rows:
            if str(mid) in neighbor_counts:
                scores[str(uid)] = round(scores.get(str(uid), 0.0) + float(neighbor_counts[str(mid)]), 6)

    for cid in cand_set:
        if cid in neighbor_counts:
            scores[cid] = round(scores.get(cid, 0.0) + float(neighbor_counts[cid]), 6)
        elif cid in seed_set and cid not in scores:
            scores[cid] = 1.0

    if not scores:
        return {}, {}
    max_sc = max(scores.values()) or 1.0
    norm_scores = {cid: round(sc / max_sc, 6) for cid, sc in scores.items() if sc > 0.0}
    ordered = [cid for cid, _ in sorted(norm_scores.items(), key=lambda item: (-item[1], item[0]))]
    ranks = {cid: rank for rank, cid in enumerate(ordered, start=1)}
    return ranks, norm_scores


class GraphSkillHybridRetrievalError(ValueError):
    """Raised when ranked candidate inputs cannot be fused safely."""


def _tokens(text: str) -> list[str]:
    low = text.lower()
    compound = _TOKEN_RE.findall(low)
    out: list[str] = []
    for tok in compound:
        out.append(tok)
        if any(ch in tok for ch in ("&", "+", "-", "/", ".")):
            out.extend(sub for sub in _SIMPLE_ALNUM_RE.findall(tok) if sub != tok)
    return out


def bm25_rank(
    query_text: str,
    documents: Mapping[str, str],
    *,
    k1: float = 1.2,
    b: float = 0.75,
) -> list[dict[str, float | str]]:
    """Rank immutable text documents with deterministic Okapi BM25.

    Zero-score documents remain in the result so callers can fuse complete,
    stable candidate sets.  Ties are resolved by assertion ID.
    """
    if k1 <= 0:
        raise GraphSkillHybridRetrievalError("BM25 k1 must be positive")
    if not 0 <= b <= 1:
        raise GraphSkillHybridRetrievalError("BM25 b must be within [0, 1]")
    assertion_ids = sorted(str(assertion_id) for assertion_id in documents)
    if not assertion_ids:
        return []
    query_terms = Counter(_tokens(query_text))
    term_frequencies = {
        assertion_id: Counter(_tokens(str(documents[assertion_id])))
        for assertion_id in assertion_ids
    }
    document_frequency: Counter[str] = Counter()
    for frequencies in term_frequencies.values():
        document_frequency.update(frequencies.keys())
    average_length = math.fsum(sum(frequencies.values()) for frequencies in term_frequencies.values()) / len(assertion_ids)
    scores: list[tuple[float, str]] = []
    for assertion_id in assertion_ids:
        frequencies = term_frequencies[assertion_id]
        document_length = sum(frequencies.values())
        length_normalizer = k1 * (1.0 - b + b * document_length / average_length) if average_length else k1
        score = math.fsum(
            frequency * math.log(1.0 + (len(assertion_ids) - document_frequency[term] + 0.5) / (document_frequency[term] + 0.5))
            * (frequencies.get(term, 0) * (k1 + 1.0))
            / (frequencies.get(term, 0) + length_normalizer)
            for term, frequency in query_terms.items()
            if frequencies.get(term, 0)
        )
        scores.append((score, assertion_id))
    scores.sort(key=lambda row: (-row[0], row[1]))
    return [
        {"assertion_id": assertion_id, "bm25_score": score}
        for score, assertion_id in scores
    ]


def sqlite_fts5_bm25_rank(
    conn: Any,
    query_text: str,
    *,
    node_ids: set[str] | None = None,
    node_type: str | None = None,
) -> list[dict[str, float | str]]:
    """Rank SQLite graph_nodes using the native FTS5 BM25 virtual index.

    Preserves zero-score candidates in the authority set so results can be
    passed directly into ``fuse_dense_bm25``. Falls back to ``bm25_rank`` if
    ``graph_nodes_fts`` is unavailable on a custom connection.
    """
    where_clauses: list[str] = []
    params: list[Any] = []
    if node_type is not None:
        where_clauses.append("node_type = ?")
        params.append(str(node_type))
    where_sql = f" WHERE {' AND '.join(where_clauses)}" if where_clauses else ""
    rows = conn.execute(
        f"SELECT node_id, label, description FROM graph_nodes{where_sql}",
        tuple(params),
    ).fetchall()

    candidate_docs: dict[str, str] = {}
    for row in rows:
        nid = str(row[0])
        if node_ids is not None and nid not in node_ids:
            continue
        candidate_docs[nid] = f"{row[1] or ''} {row[2] or ''}".strip()

    if node_ids is not None:
        missing_ids = set(node_ids) - set(candidate_docs)
        if missing_ids:
            raise GraphSkillHybridRetrievalError(
                f"node_ids contains unknown or filtered graph_nodes IDs: {sorted(missing_ids)}"
            )

    if not candidate_docs:
        return []

    has_fts = bool(
        conn.execute(
            "SELECT 1 FROM sqlite_master WHERE name = 'graph_nodes_fts' LIMIT 1"
        ).fetchone()
    )
    if not has_fts:
        return bm25_rank(query_text, candidate_docs)

    tokens = list(dict.fromkeys(_tokens(query_text)))
    fts_scores: dict[str, float] = dict.fromkeys(candidate_docs, 0.0)
    if tokens:
        match_expr = " OR ".join(f'"{token}"' for token in tokens)
        fts_rows = conn.execute(
            """
            SELECT node_id, -bm25(graph_nodes_fts, 0.0, 0.0, 1.5, 1.0) AS score
            FROM graph_nodes_fts
            WHERE graph_nodes_fts MATCH ?
            """,
            (match_expr,),
        ).fetchall()
        for nid_raw, raw_score in fts_rows:
            nid = str(nid_raw)
            if nid in fts_scores:
                val = float(raw_score or 0.0)
                fts_scores[nid] = val if val > 0.0 and math.isfinite(val) else 0.0

    ordered = sorted(candidate_docs, key=lambda aid: (-fts_scores[aid], aid))
    return [
        {"assertion_id": assertion_id, "bm25_score": fts_scores[assertion_id]}
        for assertion_id in ordered
    ]


def reciprocal_rank_fusion(
    rankings: Sequence[Sequence[str]],
    *,
    assertion_ids: set[str],
    rank_constant: int = 60,
    authority_boosts: Mapping[str, float] | None = None,
) -> list[dict[str, float | int | str | None]]:
    """Fuse ranked assertion IDs with optional calibrated authority boosts."""
    if rank_constant <= 0:
        raise GraphSkillHybridRetrievalError("RRF rank constant must be positive")
    if authority_boosts:
        for _aid, boost in authority_boosts.items():
            if not math.isfinite(float(boost)) or float(boost) < 0:
                raise GraphSkillHybridRetrievalError(
                    "authority boosts must be non-negative and finite"
                )
    scores = dict.fromkeys(assertion_ids, 0.0)
    ranks: dict[str, list[int | None]] = {
        assertion_id: [None] * len(rankings) for assertion_id in assertion_ids
    }
    for source_index, ranking in enumerate(rankings):
        seen: set[str] = set()
        for rank, assertion_id in enumerate(ranking, start=1):
            if assertion_id in assertion_ids and assertion_id not in seen:
                scores[assertion_id] += 1.0 / (rank_constant + rank)
                ranks[assertion_id][source_index] = rank
                seen.add(assertion_id)
    if authority_boosts:
        for assertion_id, boost in authority_boosts.items():
            if assertion_id in scores and boost > 0:
                scores[assertion_id] += float(boost)
    ordered = sorted(assertion_ids, key=lambda assertion_id: (-scores[assertion_id], assertion_id))
    return [
        {
            "assertion_id": assertion_id,
            "rrf_score": scores[assertion_id],
            "ranks": ranks[assertion_id],
        }
        for assertion_id in ordered
    ]


def fuse_dense_bm25(
    dense_candidates: Sequence[Mapping[str, Any]],
    bm25_candidates: Sequence[Mapping[str, Any]],
    *,
    assertion_ids: set[str],
    rank_constant: int = 60,
    authority_boosts: Mapping[str, float] | None = None,
    metric_bearing_assertion_ids: set[str] | None = None,
    metric_boost: float = 0.05,
) -> list[dict[str, float | int | str | None]]:
    """Fuse dense and BM25 rankings with component scores retained for audit."""
    dense_scores: dict[str, float] = {}
    for candidate in dense_candidates:
        if set(candidate) != {"assertion_id", "similarity"}:
            raise GraphSkillHybridRetrievalError("dense candidate shape is invalid")
        assertion_id = str(candidate["assertion_id"])
        similarity = float(candidate["similarity"])
        if assertion_id not in assertion_ids:
            raise GraphSkillHybridRetrievalError("dense candidate is outside the authority set")
        if assertion_id in dense_scores or not math.isfinite(similarity):
            raise GraphSkillHybridRetrievalError("dense candidates must be unique and finite")
        dense_scores[assertion_id] = similarity
    bm25_scores: dict[str, float] = {}
    for candidate in bm25_candidates:
        if set(candidate) != {"assertion_id", "bm25_score"}:
            raise GraphSkillHybridRetrievalError("BM25 candidate shape is invalid")
        assertion_id = str(candidate["assertion_id"])
        score = float(candidate["bm25_score"])
        if assertion_id not in assertion_ids:
            raise GraphSkillHybridRetrievalError("BM25 candidate is outside the authority set")
        if assertion_id in bm25_scores or not math.isfinite(score):
            raise GraphSkillHybridRetrievalError("BM25 candidates must be unique and finite")
        bm25_scores[assertion_id] = score
    fused = reciprocal_rank_fusion(
        [list(dense_scores), list(bm25_scores)],
        assertion_ids=assertion_ids,
        rank_constant=rank_constant,
        authority_boosts=authority_boosts,
    )
    result = [
        row
        | {
            "dense_similarity": dense_scores.get(str(row["assertion_id"])),
            "bm25_score": bm25_scores.get(str(row["assertion_id"])),
            "dense_rank": row["ranks"][0],
            "bm25_rank": row["ranks"][1],
        }
        for row in fused
    ]
    if metric_bearing_assertion_ids is not None:
        if not math.isfinite(float(metric_boost)) or float(metric_boost) < 0.0 or float(metric_boost) > 0.20:
            raise GraphSkillHybridRetrievalError(
                "metric_boost must be non-negative, finite, and <= 0.20"
            )
        invalid_metric_aids = set(metric_bearing_assertion_ids) - assertion_ids
        if invalid_metric_aids:
            raise GraphSkillHybridRetrievalError(
                f"metric_bearing_assertion_ids contains unauthorized IDs: {sorted(invalid_metric_aids)}"
            )
        boosted = []
        for r in result:
            aid = str(r["assertion_id"])
            boost = metric_boost if aid in metric_bearing_assertion_ids else 0.0
            boosted.append(
                r
                | {
                    "metric_authority_boost": boost,
                    "final_score": round(float(r["rrf_score"]) + boost, 6),
                }
            )
        boosted.sort(key=lambda r: (-float(r["final_score"]), str(r["assertion_id"])))
        return boosted
    return result


def learned_sparse_rank(
    query_weights: Mapping[str, float],
    document_weights: Mapping[str, Mapping[str, float]],
) -> list[dict[str, float | str]]:
    """Rank immutable candidate documents using BGE-M3 learned sparse lexical weights."""
    assertion_ids = sorted(str(assertion_id) for assertion_id in document_weights)
    if not assertion_ids:
        return []
    for tok, qw in query_weights.items():
        if not str(tok).strip() or not math.isfinite(float(qw)) or float(qw) < 0.0:
            raise GraphSkillHybridRetrievalError("query learned sparse weights must be finite and non-negative")
    scores: list[tuple[float, str]] = []
    for aid in assertion_ids:
        doc_w = document_weights[aid]
        overlap = 0.0
        for tok, qw in query_weights.items():
            if tok in doc_w:
                dw = float(doc_w[tok])
                if not math.isfinite(dw) or dw < 0.0:
                    raise GraphSkillHybridRetrievalError("document learned sparse weights must be finite and non-negative")
                overlap += float(qw) * dw
        scores.append((round(overlap, 6), aid))
    scores.sort(key=lambda row: (-row[0], row[1]))
    return [
        {"assertion_id": assertion_id, "learned_sparse_score": score}
        for score, assertion_id in scores
    ]


def colbert_maxsim_score(
    query_vectors: Sequence[Sequence[float]],
    doc_vectors: Sequence[Sequence[float]],
) -> float:
    """Compute ColBERT MaxSim late-interaction score between query and document token vectors."""
    if not query_vectors or not doc_vectors:
        return 0.0
    total = 0.0
    for q_vec in query_vectors:
        q_floats = [float(v) for v in q_vec]
        best_token_sim = -1.0
        for d_vec in doc_vectors:
            if len(d_vec) != len(q_floats):
                raise GraphSkillHybridRetrievalError("ColBERT token vector dimension mismatch")
            dot = math.fsum(a * float(b) for a, b in zip(q_floats, d_vec))
            if not math.isfinite(dot):
                raise GraphSkillHybridRetrievalError("ColBERT token similarity must be finite")
            if dot > best_token_sim:
                best_token_sim = dot
        total += max(0.0, best_token_sim)
    return round(total / len(query_vectors), 6)


def colbert_maxsim_rank(
    query_vectors: Sequence[Sequence[float]],
    document_vectors: Mapping[str, Sequence[Sequence[float]]],
) -> list[dict[str, float | str]]:
    """Rank candidate documents using ColBERT multi-vector MaxSim late interaction."""
    assertion_ids = sorted(str(assertion_id) for assertion_id in document_vectors)
    if not assertion_ids:
        return []
    scores: list[tuple[float, str]] = []
    for aid in assertion_ids:
        sim = colbert_maxsim_score(query_vectors, document_vectors[aid])
        scores.append((sim, aid))
    scores.sort(key=lambda row: (-row[0], row[1]))
    return [
        {"assertion_id": assertion_id, "colbert_score": score}
        for score, assertion_id in scores
    ]


def _weighted_quad_rrf(
    rankings: Sequence[Sequence[str]],
    assertion_ids: set[str],
    rank_constant: int,
    channel_weights: Mapping[str, float],
    authority_boosts: Mapping[str, float] | None,
) -> list[dict[str, float | int | str | None]]:
    channel_order = ("dense", "sparse", "bm25", "colbert")
    active = renormalize_active_rrf_weights(channel_weights, set(channel_order))
    scores = dict.fromkeys(assertion_ids, 0.0)
    ranks: dict[str, list[int | None]] = {aid: [None] * len(rankings) for aid in assertion_ids}
    for idx, ranking in enumerate(rankings):
        seen: set[str] = set()
        scale = 4.0 * float(active.get(channel_order[idx], 0.25))
        for rank, aid in enumerate(ranking, start=1):
            if aid in assertion_ids and aid not in seen:
                scores[aid] += scale / (rank_constant + rank)
                ranks[aid][idx] = rank
                seen.add(aid)
    if authority_boosts:
        for aid, boost in authority_boosts.items():
            if aid in scores and float(boost) > 0.0:
                scores[aid] += float(boost)
    ordered = sorted(assertion_ids, key=lambda aid: (-scores[aid], aid))
    return [{"assertion_id": aid, "rrf_score": scores[aid], "ranks": ranks[aid]} for aid in ordered]


def _extract_quad_lane_scores(
    candidates: Sequence[Mapping[str, Any]],
    score_key: str,
    label: str,
    assertion_ids: set[str],
) -> dict[str, float]:
    lane_scores: dict[str, float] = {}
    for candidate in candidates:
        if set(candidate) != {"assertion_id", score_key}:
            raise GraphSkillHybridRetrievalError(f"{label} candidate shape is invalid")
        aid = str(candidate["assertion_id"])
        val = float(candidate[score_key])
        if aid not in assertion_ids:
            raise GraphSkillHybridRetrievalError(f"{label} candidate is outside the authority set")
        if aid in lane_scores or not math.isfinite(val):
            raise GraphSkillHybridRetrievalError(f"{label} candidates must be unique and finite")
        lane_scores[aid] = val
    return lane_scores


def _validate_quad_metric_boost(
    metric_bearing_assertion_ids: set[str] | None,
    assertion_ids: set[str],
    metric_boost: float,
) -> None:
    if metric_bearing_assertion_ids is None:
        return
    if not math.isfinite(float(metric_boost)) or float(metric_boost) < 0.0 or float(metric_boost) > 0.20:
        raise GraphSkillHybridRetrievalError("metric_boost must be non-negative, finite, and <= 0.20")
    invalid = set(metric_bearing_assertion_ids) - assertion_ids
    if invalid:
        raise GraphSkillHybridRetrievalError(
            f"metric_bearing_assertion_ids contains unauthorized IDs: {sorted(invalid)}"
        )


def fuse_quad_hybrid(
    dense_candidates: Sequence[Mapping[str, Any]],
    learned_sparse_candidates: Sequence[Mapping[str, Any]],
    bm25_candidates: Sequence[Mapping[str, Any]],
    colbert_candidates: Sequence[Mapping[str, Any]],
    *,
    assertion_ids: set[str],
    rank_constant: int = 60,
    colbert_stage2_weight: float = 0.15,
    authority_boosts: Mapping[str, float] | None = None,
    metric_bearing_assertion_ids: set[str] | None = None,
    metric_boost: float = 0.05,
    weights: Mapping[str, float] | None = None,
    query_text: str = "",
    bundle_path: Path | str | None = None,
) -> list[dict[str, float | int | str | None]]:
    """Fuse all 4 retrieval signals (Dense + Learned Sparse + BM25 + Stage-2 ColBERT MaxSim)."""
    if not math.isfinite(float(colbert_stage2_weight)) or not (0.0 <= float(colbert_stage2_weight) <= 0.50):
        raise GraphSkillHybridRetrievalError("colbert_stage2_weight must be within [0.0, 0.50]")
    _validate_quad_metric_boost(metric_bearing_assertion_ids, assertion_ids, metric_boost)

    dense_scores = _extract_quad_lane_scores(dense_candidates, "similarity", "dense", assertion_ids)
    learned_sparse_scores = _extract_quad_lane_scores(learned_sparse_candidates, "learned_sparse_score", "learned_sparse", assertion_ids)
    bm25_scores = _extract_quad_lane_scores(bm25_candidates, "bm25_score", "BM25", assertion_ids)
    colbert_scores = _extract_quad_lane_scores(colbert_candidates, "colbert_score", "ColBERT", assertion_ids)

    rankings = [
        [aid for aid, _ in sorted(sc.items(), key=lambda x: (-x[1], x[0]))]
        for sc in (dense_scores, learned_sparse_scores, bm25_scores, colbert_scores)
    ]
    prof_w, prof_k, _tau, prof_src = resolve_calibrated_hybrid_weights(query_text, bundle_path=bundle_path)
    eff_k = prof_k if (rank_constant == 60 and (bundle_path is not None or prof_src == "sealed_bundle_v2")) else rank_constant
    if weights is not None or bundle_path is not None or prof_src == "sealed_bundle_v2":
        fused = _weighted_quad_rrf(rankings, assertion_ids, eff_k, weights or prof_w, authority_boosts)
    else:
        fused = reciprocal_rank_fusion(rankings, assertion_ids=assertion_ids, rank_constant=eff_k, authority_boosts=authority_boosts)

    metric_set = metric_bearing_assertion_ids or set()
    out: list[dict[str, float | int | str | None]] = []
    for row in fused:
        aid = str(row["assertion_id"])
        stage2_colbert_boost = round(float(colbert_scores.get(aid, 0.0)) * float(colbert_stage2_weight), 6)
        m_boost = float(metric_boost) if aid in metric_set else 0.0
        out.append(
            row
            | {
                "dense_similarity": dense_scores.get(aid),
                "learned_sparse_score": learned_sparse_scores.get(aid),
                "bm25_score": bm25_scores.get(aid),
                "colbert_score": colbert_scores.get(aid),
                "dense_rank": row["ranks"][0],
                "learned_sparse_rank": row["ranks"][1],
                "bm25_rank": row["ranks"][2],
                "colbert_rank": row["ranks"][3],
                "colbert_stage2_boost": stage2_colbert_boost,
                "metric_authority_boost": m_boost,
                "final_score": round(float(row["rrf_score"]) + stage2_colbert_boost + m_boost, 6),
            }
        )
    out.sort(key=lambda r: (-float(r["final_score"]), str(r["assertion_id"])))
    return out


__all__ = [
    "CALIBRATED_HYBRID_RRF_WEIGHTS",
    "DEFAULT_GRAPH_SIGNAL_WEIGHT",
    "GraphSkillHybridRetrievalError",
    "bm25_rank",
    "colbert_maxsim_rank",
    "colbert_maxsim_score",
    "compute_candidate_union",
    "compute_graph_expand_signals",
    "fuse_dense_bm25",
    "fuse_quad_hybrid",
    "learned_sparse_rank",
    "reciprocal_rank_fusion",
    "renormalize_active_rrf_weights",
    "resolve_calibrated_hybrid_weights",
    "sqlite_fts5_bm25_rank",
]
