"""In-memory dense, sparse, and ColBERT caches for candidate evidence retrieval.

Zero upward imports: never import ``apps_lic``, ``apps_rg``, ``apps_research``, or ``apps_eval``.
"""

from __future__ import annotations

import json
import math
import sqlite3
import struct
from collections.abc import Mapping, Sequence
from typing import Any

BGE_DENSE_DIM = 1024
_UNIT_ALIAS_PRIORITY_SQL = """
CASE su.unit_type
    WHEN 'engagement_episode' THEN 0
    WHEN 'metric_outcome_story' THEN 1
    WHEN 'skill_evidence_cluster' THEN 2
    WHEN 'career_epoch_summary' THEN 3
    ELSE 4
END, su.unit_id
"""


def _load_unit_alias_links(conn: sqlite3.Connection) -> list[tuple[str, str]]:
    """Return deterministic `(alias_node_id, unit_id)` mappings from `semantic_unit` and `semantic_unit_member`."""
    has_su = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE name = 'semantic_unit' LIMIT 1"
    ).fetchone()
    if not has_su:
        return []

    links: list[tuple[str, str]] = []
    has_member = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE name = 'semantic_unit_member' LIMIT 1"
    ).fetchone()
    if has_member:
        member_rows = conn.execute(
            f"""
            SELECT sum.member_id, su.unit_id
            FROM semantic_unit_member sum
            JOIN semantic_unit su ON su.unit_id = sum.unit_id
            WHERE sum.member_kind = 'node'
              AND TRIM(COALESCE(sum.member_id, '')) <> ''
              AND COALESCE(su.external_eligible, 0) = 1
            ORDER BY {_UNIT_ALIAS_PRIORITY_SQL}
            """
        ).fetchall()
        for member_id, uid in member_rows:
            links.append((str(member_id), str(uid)))

    root_rows = conn.execute(
        f"""
        SELECT su.root_node_id, su.unit_id
        FROM semantic_unit su
        WHERE TRIM(COALESCE(su.root_node_id, '')) <> ''
          AND COALESCE(su.external_eligible, 0) = 1
        ORDER BY {_UNIT_ALIAS_PRIORITY_SQL}
        """
    ).fetchall()
    for root_nid, uid in root_rows:
        links.append((str(root_nid), str(uid)))
    return links


def dequantize_colbert_vectors_int8(
    blob: bytes,
    scales: Sequence[float] | str,
    *,
    dim: int = BGE_DENSE_DIM,
) -> list[tuple[float, ...]]:
    """Dequantize int8 ColBERT vectors with per-token scale factors."""
    parsed_scales = json.loads(scales) if isinstance(scales, str) else scales
    token_count = len(parsed_scales)
    if token_count < 1 or len(blob) != token_count * dim:
        return []
    out: list[tuple[float, ...]] = []
    for idx, scale in enumerate(parsed_scales):
        s = float(scale) or (1.0 / 127.0)
        start = idx * dim
        raw_slice = blob[start : start + dim]
        floats = [((b - 256) if b >= 128 else b) * s for b in raw_slice]
        norm = math.sqrt(sum(v * v for v in floats)) or 1.0
        out.append(tuple(v / norm for v in floats))
    return out


class CandidateEvidenceVectorCache:
    """In-memory dense float32 vector cache loaded from SQLite unit_vectors."""

    def __init__(self) -> None:
        self.record_ids: list[str] = []
        self.vectors: list[tuple[float, ...]] = []
        self.id_to_idx: dict[str, int] = {}
        self.is_bge_m3_corpus: bool = False
        self._key: tuple[str, int] | None = None

    def ensure_loaded(self, conn: sqlite3.Connection, db_path: str = "") -> None:
        """Ensure dense float32 vectors (and `root_node_id` / `semantic_unit_member` aliases) are loaded."""
        has_table = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE name = 'unit_vectors' LIMIT 1"
        ).fetchone()
        if not has_table:
            return
        cnt_row = conn.execute("SELECT COUNT(*) FROM unit_vectors").fetchone()
        raw_cnt = int(cnt_row[0] or 0) if cnt_row else 0
        key = (str(db_path), raw_cnt)
        if self._key == key and self.record_ids:
            return

        cols = {
            str(r[1])
            for r in conn.execute("PRAGMA table_info(unit_vectors)").fetchall()
        }
        has_manifest = "model_manifest_sha" in cols
        if has_manifest:
            rows = conn.execute(
                "SELECT unit_id, vector, model_manifest_sha FROM unit_vectors ORDER BY unit_id"
            ).fetchall()
        else:
            rows = [
                (r[0], r[1], "")
                for r in conn.execute("SELECT unit_id, vector FROM unit_vectors ORDER BY unit_id").fetchall()
            ]

        r_ids: list[str] = []
        vecs: list[tuple[float, ...]] = []
        idx_by_uid: dict[str, int] = {}
        seen_ids: set[str] = set()
        bge_detected = False
        for uid, blob, manifest_sha in rows:
            if str(manifest_sha or "").startswith("bge_m3_v2:"):
                bge_detected = True
            if isinstance(blob, bytes) and len(blob) == BGE_DENSE_DIM * 4:
                vec = struct.unpack(f"<{BGE_DENSE_DIM}f", blob)
                uid_s = str(uid)
                idx_by_uid[uid_s] = len(r_ids)
                r_ids.append(uid_s)
                vecs.append(tuple(float(v) for v in vec))
                seen_ids.add(uid_s)

        if r_ids:
            for alias_id, uid_s in _load_unit_alias_links(conn):
                if alias_id not in seen_ids and uid_s in idx_by_uid:
                    idx_by_uid[alias_id] = len(r_ids)
                    r_ids.append(alias_id)
                    vecs.append(vecs[idx_by_uid[uid_s]])
                    seen_ids.add(alias_id)

        self.record_ids = r_ids
        self.vectors = vecs
        self.id_to_idx = idx_by_uid
        self.is_bge_m3_corpus = bge_detected
        self._key = key

    def score_query(
        self,
        query_vec: Sequence[float],
        *,
        allowed_ids: set[str] | None = None,
        top_k: int = 100,
    ) -> list[tuple[str, float]]:
        """Score dense cosine dot-product against cached L2-normalized vectors."""
        if not self.record_ids or not query_vec:
            return []
        q = tuple(float(v) for v in query_vec)
        scored: list[tuple[float, str]] = []
        for idx, rid in enumerate(self.record_ids):
            if allowed_ids is not None and rid not in allowed_ids:
                continue
            vec = self.vectors[idx]
            sim = math.fsum(a * b for a, b in zip(q, vec))
            scored.append((round(sim, 6), rid))
        scored.sort(key=lambda item: (-item[0], item[1]))
        return [(rid, sim) for sim, rid in scored[: max(1, int(top_k))]]


class CandidateEvidenceSparseCache:
    """In-memory inverted postings index for learned sparse lexical weights."""

    def __init__(self) -> None:
        self.record_ids: list[str] = []
        self.postings: dict[str, list[tuple[int, float]]] = {}
        self._key: tuple[str, int] | None = None

    def ensure_loaded(self, conn: sqlite3.Connection, db_path: str = "") -> None:
        """Ensure inverted index is compiled from assertion_learned_sparse (plus semantic_unit aliases)."""
        has_table = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE name = 'assertion_learned_sparse' LIMIT 1"
        ).fetchone()
        if not has_table:
            return
        cnt_row = conn.execute("SELECT COUNT(*) FROM assertion_learned_sparse").fetchone()
        raw_cnt = int(cnt_row[0] or 0) if cnt_row else 0
        key = (str(db_path), raw_cnt)
        if self._key == key and self.record_ids:
            return
        rows = conn.execute(
            "SELECT assertion_id, weights_json FROM assertion_learned_sparse ORDER BY assertion_id"
        ).fetchall()
        r_ids: list[str] = []
        inv: dict[str, list[tuple[int, float]]] = {}
        weights_by_id: dict[str, dict[str, float]] = {}

        def _append_weights(rid: str, wmap: dict[str, float]) -> None:
            idx = len(r_ids)
            r_ids.append(rid)
            for tok, wf in wmap.items():
                inv.setdefault(tok, []).append((idx, wf))

        for aid, w_json in rows:
            aid_s = str(aid)
            try:
                raw_w = json.loads(str(w_json or "{}"))
            except (json.JSONDecodeError, TypeError):
                raw_w = {}
            clean_w: dict[str, float] = {}
            if isinstance(raw_w, Mapping):
                for tok, w in raw_w.items():
                    wf = float(w or 0.0)
                    if wf > 0.0 and math.isfinite(wf):
                        clean_w[str(tok)] = wf
            weights_by_id[aid_s] = clean_w
            _append_weights(aid_s, clean_w)

        seen_ids = set(weights_by_id)
        for alias_id, uid_s in _load_unit_alias_links(conn):
            if alias_id not in seen_ids and uid_s in weights_by_id:
                _append_weights(alias_id, weights_by_id[uid_s])
                seen_ids.add(alias_id)

        self.record_ids = r_ids
        self.postings = inv
        self._key = key

    def score_query(
        self,
        query_weights: Mapping[str, float],
        *,
        allowed_ids: set[str] | None = None,
        top_k: int = 100,
    ) -> list[tuple[str, float]]:
        """Score learned sparse lexical inner product across inverted postings."""
        if not self.record_ids or not query_weights:
            return []
        acc: dict[int, float] = {}
        for tok, qw in query_weights.items():
            if qw > 0.0:
                for doc_idx, dw in self.postings.get(str(tok), ()):
                    acc[doc_idx] = acc.get(doc_idx, 0.0) + qw * dw
        scored = [
            (round(acc.get(idx, 0.0), 6), rid)
            for idx, rid in enumerate(self.record_ids)
            if allowed_ids is None or rid in allowed_ids
        ]
        scored.sort(key=lambda item: (-item[0], item[1]))
        return [(rid, sc) for sc, rid in scored[: max(1, int(top_k))]]


class CandidateEvidenceColbertCache:
    """In-memory cache for int8 ColBERT token multi-vectors."""

    def __init__(self) -> None:
        self.tensors: dict[str, list[tuple[float, ...]]] = {}
        self._key: tuple[str, int] | None = None

    def ensure_loaded(self, conn: sqlite3.Connection, db_path: str = "") -> None:
        """Ensure int8 multi-vectors (and `root_node_id` / `semantic_unit_member` aliases) are decoded."""
        has_table = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE name = 'assertion_colbert_vectors' LIMIT 1"
        ).fetchone()
        if not has_table:
            return
        cnt_row = conn.execute("SELECT COUNT(*) FROM assertion_colbert_vectors").fetchone()
        raw_cnt = int(cnt_row[0] or 0) if cnt_row else 0
        key = (str(db_path), raw_cnt)
        if self._key == key and self.tensors:
            return
        rows = conn.execute(
            "SELECT assertion_id, scales_json, vectors_int8 FROM assertion_colbert_vectors ORDER BY assertion_id"
        ).fetchall()
        tensors: dict[str, list[tuple[float, ...]]] = {}
        for aid, scales_json, blob in rows:
            vecs = dequantize_colbert_vectors_int8(bytes(blob), str(scales_json))
            if vecs:
                tensors[str(aid)] = vecs

        if tensors:
            for alias_id, uid_s in _load_unit_alias_links(conn):
                if alias_id not in tensors and uid_s in tensors:
                    tensors[alias_id] = tensors[uid_s]

        self.tensors = tensors
        self._key = key

    def score_candidates(
        self,
        query_tokens: Sequence[Sequence[float]],
        candidate_ids: Sequence[str],
    ) -> list[tuple[str, float]]:
        """Compute ColBERT MaxSim late-interaction scores over candidate IDs."""
        if not query_tokens or not candidate_ids:
            return []
        q_vecs = [tuple(float(v) for v in qv) for qv in query_tokens]
        scored: list[tuple[float, str]] = []
        for cid in candidate_ids:
            doc_vecs = self.tensors.get(str(cid))
            if not doc_vecs:
                scored.append((0.0, str(cid)))
                continue
            total = 0.0
            for qv in q_vecs:
                best = max((math.fsum(a * b for a, b in zip(qv, dv)) for dv in doc_vecs), default=0.0)
                total += max(0.0, best)
            scored.append((round(total / len(q_vecs), 6), str(cid)))
        scored.sort(key=lambda item: (-item[0], item[1]))
        return [(cid, sc) for sc, cid in scored]


__all__ = [
    "BGE_DENSE_DIM",
    "CandidateEvidenceColbertCache",
    "CandidateEvidenceSparseCache",
    "CandidateEvidenceVectorCache",
    "dequantize_colbert_vectors_int8",
]
