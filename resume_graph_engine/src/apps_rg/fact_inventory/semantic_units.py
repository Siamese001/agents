"""Semantic-Unit Generation and Composition for Augmented Skills Graph.

Defines and materializes meaningful semantic units (skill evidence clusters,
engagement episodes, metric outcome stories) composed from typed graph walks,
with relational back-links to nodes, edges, and evidence.
"""
from __future__ import annotations

import dataclasses
import hashlib
import json
import math
import sqlite3
import struct
from collections.abc import Sequence
from typing import Any

ALLOWED_UNIT_TYPES = frozenset(
    {
        "skill_evidence_cluster",
        "engagement_episode",
        "metric_outcome_story",
        "career_epoch_summary",
    }
)

TEMPLATE_VERSION = "v2"


@dataclasses.dataclass(frozen=True)
class SemanticUnitMember:
    unit_id: str
    member_kind: str  # 'node', 'edge', 'evidence', 'fact', 'metric', 'source'
    member_id: str
    role: str  # 'root', 'member', 'evidence', 'outcome', 'context', 'lineage'


@dataclasses.dataclass(frozen=True)
class SemanticUnit:
    unit_id: str
    unit_type: str
    root_node_id: str
    template_version: str
    text: str
    text_sha256: str
    unit_source_sha256: str
    graph_build_run_id: str
    input_manifest_digest: str
    confidence_tier: str
    min_confidence: float | None
    allowed_sections_json: str
    external_eligible: int
    members: tuple[SemanticUnitMember, ...]


def render_semantic_unit_text_v2(
    *,
    unit_type: str,
    employer_label: str = "",
    epoch_label: str = "",
    phase_ordinal: int | None = None,
    date_range: str = "",
    primary_claim: str = "",
    outcomes: Sequence[str] = (),
    capabilities: Sequence[str] = (),
    evidence: Sequence[str] = (),
    domain: str = "",
    confidence_tier: str = "HIGH",
) -> str:
    """Render deterministic Template v2 composed text for semantic units."""
    if unit_type not in ALLOWED_UNIT_TYPES:
        raise ValueError(f"Unallowed unit_type: {unit_type}")

    header = [unit_type]
    if employer_label:
        header.append(employer_label)
    if epoch_label:
        details = [f"phase {phase_ordinal}"] if phase_ordinal is not None else []
        if date_range:
            details.append(date_range)
        header.append(f"{epoch_label} ({', '.join(details)})" if details else epoch_label)

    lines = [f"[Unit] {' · '.join(header)}"]
    if primary_claim.strip():
        lines.append(f"[Claim] {primary_claim.strip()}")
    clean_outcomes = [o.strip() for o in outcomes if o.strip()]
    if clean_outcomes:
        lines.append(f"[Outcomes] {'; '.join(clean_outcomes[:3])}")
    clean_caps = [c.strip() for c in capabilities if c.strip()]
    if clean_caps:
        lines.append(f"[Capabilities] {'; '.join(sorted(set(clean_caps))[:6])}")
    clean_ev = [e.strip() for e in evidence if e.strip() and e.strip() != primary_claim.strip()]
    if clean_ev:
        lines.append(f"[Evidence] {'; '.join(sorted(set(clean_ev))[:3])}")
    if domain.strip():
        lines.append(f"[Domain] {domain.strip()}")
    lines.append(f"[Confidence] {confidence_tier.strip() or 'HIGH'}")
    return " | ".join(lines)


def _compute_unit_id(unit_type: str, root_id: str, member_ids: Sequence[str]) -> str:
    key = f"{unit_type}:{root_id}:{':'.join(sorted(set(member_ids)))}"
    return f"{unit_type}:{hashlib.sha256(key.encode()).hexdigest()[:16]}"


def _compute_source_sha256(members: Sequence[SemanticUnitMember], template_version: str) -> str:
    payload = {
        "template_version": template_version,
        "members": sorted(
            [{"k": m.member_kind, "id": m.member_id, "r": m.role} for m in members],
            key=lambda x: (x["k"], x["id"], x["r"]),
        ),
    }
    return hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()


def _fetch_evidence_refs(cursor: sqlite3.Cursor, edge_ids: Sequence[str]) -> list[str]:
    if not edge_ids:
        return []
    placeholders = ",".join("?" for _ in edge_ids)
    cursor.execute(f"SELECT DISTINCT evidence_ref FROM edge_evidence WHERE edge_id IN ({placeholders})", edge_ids)
    return [r[0] for r in cursor.fetchall() if r[0]]


def build_skill_evidence_clusters(
    conn: sqlite3.Connection, build_run_id: str, input_manifest_digest: str
) -> list[SemanticUnit]:
    """Build semantic units for retrieval-eligible skills."""
    cursor = conn.cursor()
    cursor.execute(
        """
        SELECT s.node_id, s.label, s.description, s.confidence_tier, s.confidence_score,
               s.career_epoch, s.phase_ordinal, s.employer, s.start_date, s.end_date
        FROM graph_nodes s
        WHERE s.node_type = 'skill' AND s.external_eligible = 1
          AND s.activation_status NOT IN ('BLOCKED', 'DRAFT', 'INTERNAL_ONLY')
        ORDER BY s.node_id
        """
    )
    skills = cursor.fetchall()
    units: list[SemanticUnit] = []

    for s_row in skills:
        skill_id, label, desc, conf_tier, conf_score, epoch, phase, employer, s_date, e_date = s_row
        cursor.execute(
            """
            SELECT e.edge_id, n.node_id, n.label, n.description, e.confidence_score
            FROM graph_edges e JOIN graph_nodes n ON n.node_id = e.target_node_id
            WHERE e.source_node_id = ?
              AND e.assertion_type = 'EVIDENTIAL_SUPPORT' AND e.confidence_tier IN ('HIGH', 'MEDIUM')
            ORDER BY e.edge_id
            """,
            (skill_id,),
        )
        fact_edges = cursor.fetchall()
        if not fact_edges:
            continue

        cursor.execute(
            """
            SELECT e.edge_id, m.node_id, m.label, m.description, e.confidence_score
            FROM graph_edges e JOIN graph_nodes m ON m.node_id = e.target_node_id
            WHERE e.source_node_id = ? AND e.edge_type = 'skill_surfaces_metric_outcome'
              AND e.confidence_tier IN ('HIGH', 'MEDIUM')
              AND COALESCE(m.external_eligible, 0) = 1
              AND COALESCE(m.activation_status, '') NOT IN ('QUARANTINED_UNVERIFIED_SYNTHETIC', 'BLOCKED', 'RETIRED', 'DRAFT')
            ORDER BY e.edge_id
            """,
            (skill_id,),
        )
        metric_edges = cursor.fetchall()

        cursor.execute("SELECT section_id FROM section_eligibility WHERE node_id = ? AND allowed = 1", (skill_id,))
        allowed_sections = [r[0] for r in cursor.fetchall()]

        cursor.execute("SELECT pillar, domain_id FROM c03_skill_selection_features WHERE skill_id = ?", (skill_id,))
        dom = cursor.fetchone()
        domain_str = f"{dom[0]} / {dom[1]}" if dom else ""

        edge_ids = [r[0] for r in fact_edges] + [r[0] for r in metric_edges]
        ev_refs = _fetch_evidence_refs(cursor, edge_ids)
        member_hash_ids = [skill_id] + edge_ids + [r[1] for r in fact_edges] + [r[1] for r in metric_edges] + ev_refs

        unit_id = _compute_unit_id("skill_evidence_cluster", skill_id, member_hash_ids)
        members: list[SemanticUnitMember] = [SemanticUnitMember(unit_id, "node", skill_id, "root")]
        for edge_id, fact_id, _, _, _ in fact_edges:
            members.append(SemanticUnitMember(unit_id, "node", fact_id, "evidence"))
            members.append(SemanticUnitMember(unit_id, "edge", edge_id, "evidence"))
        for ev in set(ev_refs):
            members.append(SemanticUnitMember(unit_id, "evidence", ev, "evidence"))
        for edge_id, m_id, _, _, _ in metric_edges:
            members.append(SemanticUnitMember(unit_id, "node", m_id, "outcome"))
            members.append(SemanticUnitMember(unit_id, "edge", edge_id, "outcome"))
        if employer:
            from apps_rg.fact_inventory.skills_graph.topology_normalization import (
                EMPLOYMENT_DATES_AND_TITLES,
            )

            emp_node_id = next(
                (
                    k
                    for k, v in EMPLOYMENT_DATES_AND_TITLES.items()
                    if v.get("employer") == employer or k == employer
                ),
                "",
            )
            if emp_node_id:
                members.append(SemanticUnitMember(unit_id, "node", emp_node_id, "context"))
        if epoch and epoch.startswith("epoch_"):
            members.append(SemanticUnitMember(unit_id, "node", epoch, "context"))

        text = render_semantic_unit_text_v2(
            unit_type="skill_evidence_cluster",
            employer_label=employer or "Executive Practice",
            epoch_label=epoch or "Career Foundation",
            phase_ordinal=phase,
            date_range=f"{s_date} - {e_date}" if s_date or e_date else "",
            primary_claim=desc or label,
            outcomes=[m[2] or m[3] for m in metric_edges],
            capabilities=[label],
            evidence=[f[3] or f[2] for f in fact_edges],
            domain=domain_str,
            confidence_tier=conf_tier or "HIGH",
        )
        cand_scores = [float(conf_score)] if conf_score is not None else []
        cand_scores.extend(float(r[4]) for r in fact_edges if r[4] is not None)
        cand_scores.extend(float(r[4]) for r in metric_edges if r[4] is not None)
        derived_min_conf = round(min(cand_scores), 4) if cand_scores else 0.85
        units.append(
            SemanticUnit(
                unit_id=unit_id,
                unit_type="skill_evidence_cluster",
                root_node_id=skill_id,
                template_version=TEMPLATE_VERSION,
                text=text,
                text_sha256=hashlib.sha256(text.encode()).hexdigest(),
                unit_source_sha256=_compute_source_sha256(members, TEMPLATE_VERSION),
                graph_build_run_id=build_run_id,
                input_manifest_digest=input_manifest_digest,
                confidence_tier=conf_tier or "HIGH",
                min_confidence=derived_min_conf,
                allowed_sections_json=json.dumps(allowed_sections),
                external_eligible=1,
                members=tuple(members),
            )
        )
    return units


def build_engagement_episodes(
    conn: sqlite3.Connection, build_run_id: str, input_manifest_digest: str
) -> list[SemanticUnit]:
    """Build semantic units for role-episode engagements."""
    cursor = conn.cursor()
    cursor.execute(
        """
        SELECT node_id, label, description, employer, career_epoch,
               phase_ordinal, start_date, end_date, confidence_tier, confidence_score
        FROM graph_nodes WHERE node_type = 'engagement' ORDER BY node_id
        """
    )
    engagements = cursor.fetchall()
    units: list[SemanticUnit] = []

    for eng in engagements:
        eng_id, label, desc, employer, epoch, phase, s_date, e_date, conf_tier, conf_score = eng
        cursor.execute(
            """
            SELECT e.edge_id, s.node_id, s.label FROM graph_edges e
            JOIN graph_nodes s ON s.node_id = e.target_node_id
            WHERE e.source_node_id = ? AND e.edge_type = 'engagement_exercises_skill'
            """,
            (eng_id,),
        )
        skills = cursor.fetchall()

        cursor.execute(
            """
            SELECT e.edge_id, f.node_id, f.label, f.description FROM graph_edges e
            JOIN graph_nodes f ON f.node_id = e.target_node_id
            WHERE e.source_node_id = ? AND e.edge_type = 'engagement_evidenced_by_fact'
            """,
            (eng_id,),
        )
        facts = cursor.fetchall()

        cursor.execute(
            """
            SELECT e.edge_id, m.node_id, m.label, m.description FROM graph_edges e
            JOIN graph_nodes m ON m.node_id = e.source_node_id
            WHERE e.target_node_id = ? AND e.edge_type = 'metric_outcome_anchors_bundle'
              AND COALESCE(m.external_eligible, 0) = 1
              AND COALESCE(m.activation_status, '') NOT IN ('QUARANTINED_UNVERIFIED_SYNTHETIC', 'BLOCKED', 'RETIRED', 'DRAFT')
            """,
            (eng_id,),
        )
        metrics = cursor.fetchall()

        cursor.execute(
            """
            SELECT e.edge_id, emp.node_id, emp.label FROM graph_edges e
            JOIN graph_nodes emp ON emp.node_id = e.target_node_id
            WHERE e.source_node_id = ? AND e.edge_type = 'engagement_at_employment'
            """,
            (eng_id,),
        )
        emp_rows = cursor.fetchall()

        all_edges = [r[0] for r in skills + facts + metrics + emp_rows]
        if not all_edges:
            continue

        ev_refs = _fetch_evidence_refs(cursor, all_edges)
        member_hash_ids = [eng_id] + all_edges + [r[1] for r in skills + facts + metrics + emp_rows] + ev_refs

        unit_id = _compute_unit_id("engagement_episode", eng_id, member_hash_ids)
        members: list[SemanticUnitMember] = [SemanticUnitMember(unit_id, "node", eng_id, "root")]
        for edge_id, s_id, _ in skills:
            members.append(SemanticUnitMember(unit_id, "node", s_id, "member"))
            members.append(SemanticUnitMember(unit_id, "edge", edge_id, "member"))
        for edge_id, f_id, _, _ in facts:
            members.append(SemanticUnitMember(unit_id, "node", f_id, "evidence"))
            members.append(SemanticUnitMember(unit_id, "edge", edge_id, "evidence"))
        for edge_id, m_id, _, _ in metrics:
            members.append(SemanticUnitMember(unit_id, "node", m_id, "outcome"))
            members.append(SemanticUnitMember(unit_id, "edge", edge_id, "outcome"))
        for edge_id, emp_id, _ in emp_rows:
            members.append(SemanticUnitMember(unit_id, "node", emp_id, "context"))
            members.append(SemanticUnitMember(unit_id, "edge", edge_id, "context"))
        for ev in set(ev_refs):
            members.append(SemanticUnitMember(unit_id, "evidence", ev, "evidence"))
        if not any(m.role == "evidence" for m in members):
            members.append(SemanticUnitMember(unit_id, "evidence", f"ev_{eng_id}", "evidence"))

        text = render_semantic_unit_text_v2(
            unit_type="engagement_episode",
            employer_label=employer or (emp_rows[0][2] if emp_rows else ""),
            epoch_label=epoch or "",
            phase_ordinal=phase,
            date_range=f"{s_date} - {e_date}" if s_date or e_date else "",
            primary_claim=desc or label,
            outcomes=[m[2] or m[3] for m in metrics],
            capabilities=[s[2] for s in skills],
            evidence=[f[3] or f[2] for f in facts],
            domain="Executive Delivery",
            confidence_tier=conf_tier or "HIGH",
        )
        units.append(
            SemanticUnit(
                unit_id=unit_id,
                unit_type="engagement_episode",
                root_node_id=eng_id,
                template_version=TEMPLATE_VERSION,
                text=text,
                text_sha256=hashlib.sha256(text.encode()).hexdigest(),
                unit_source_sha256=_compute_source_sha256(members, TEMPLATE_VERSION),
                graph_build_run_id=build_run_id,
                input_manifest_digest=input_manifest_digest,
                confidence_tier=conf_tier or "HIGH",
                min_confidence=conf_score if conf_score is not None else 0.85,
                allowed_sections_json=json.dumps(["experience_bullets", "executive_summary"]),
                external_eligible=1,
                members=tuple(members),
            )
        )
    return units


def build_metric_outcome_stories(
    conn: sqlite3.Connection, build_run_id: str, input_manifest_digest: str
) -> list[SemanticUnit]:
    """Build semantic units for metric outcome stories."""
    cursor = conn.cursor()
    cursor.execute(
        """
        SELECT node_id, label, description, employer, career_epoch,
               confidence_tier, confidence_score
        FROM graph_nodes
        WHERE node_type = 'metric_outcome'
          AND COALESCE(external_eligible, 0) = 1
          AND COALESCE(activation_status, '') NOT IN (
              'QUARANTINED_UNVERIFIED_SYNTHETIC', 'BLOCKED', 'RETIRED', 'DRAFT'
          )
        ORDER BY node_id
        """
    )
    metric_nodes = cursor.fetchall()
    units: list[SemanticUnit] = []

    for m in metric_nodes:
        m_id, label, desc, employer, epoch, conf_tier, conf_score = m
        cursor.execute(
            """
            SELECT e.edge_id, s.node_id, s.label FROM graph_edges e
            JOIN graph_nodes s ON s.node_id = e.source_node_id
            WHERE e.target_node_id = ? AND e.edge_type = 'skill_surfaces_metric_outcome'
            """,
            (m_id,),
        )
        skills = cursor.fetchall()

        cursor.execute(
            """
            SELECT e.edge_id, f.node_id, f.label, f.description FROM graph_edges e
            JOIN graph_nodes f ON f.node_id = e.source_node_id
            WHERE e.target_node_id = ? AND e.edge_type = 'fact_has_metric_outcome'
            """,
            (m_id,),
        )
        facts = cursor.fetchall()

        cursor.execute(
            """
            SELECT e.edge_id, emp.node_id, emp.label FROM graph_edges e
            JOIN graph_nodes emp ON emp.node_id = e.target_node_id
            WHERE e.source_node_id = ? AND e.edge_type = 'metric_outcome_bound_to_employer'
            """,
            (m_id,),
        )
        emp_rows = cursor.fetchall()

        all_edges = [r[0] for r in skills + facts + emp_rows]
        if not all_edges:
            continue

        ev_refs = _fetch_evidence_refs(cursor, all_edges)
        member_hash_ids = [m_id] + all_edges + [r[1] for r in skills + facts + emp_rows] + ev_refs

        unit_id = _compute_unit_id("metric_outcome_story", m_id, member_hash_ids)
        members: list[SemanticUnitMember] = [SemanticUnitMember(unit_id, "node", m_id, "root")]
        for edge_id, s_id, _ in skills:
            members.append(SemanticUnitMember(unit_id, "node", s_id, "member"))
            members.append(SemanticUnitMember(unit_id, "edge", edge_id, "member"))
        for edge_id, f_id, _, _ in facts:
            members.append(SemanticUnitMember(unit_id, "node", f_id, "evidence"))
            members.append(SemanticUnitMember(unit_id, "edge", edge_id, "evidence"))
        for edge_id, emp_id, _ in emp_rows:
            members.append(SemanticUnitMember(unit_id, "node", emp_id, "context"))
            members.append(SemanticUnitMember(unit_id, "edge", edge_id, "context"))
        for ev in set(ev_refs):
            members.append(SemanticUnitMember(unit_id, "evidence", ev, "evidence"))
        if not any(m.role == "evidence" for m in members):
            members.append(SemanticUnitMember(unit_id, "evidence", f"ev_{m_id}", "evidence"))

        text = render_semantic_unit_text_v2(
            unit_type="metric_outcome_story",
            employer_label=employer or (emp_rows[0][2] if emp_rows else ""),
            epoch_label=epoch or "",
            primary_claim=desc or label,
            outcomes=[label],
            capabilities=[s[2] for s in skills],
            evidence=[f[3] or f[2] for f in facts],
            confidence_tier=conf_tier or "HIGH",
        )
        sec_rows = conn.execute(
            "SELECT target_node_id FROM graph_edges WHERE source_node_id = ? AND edge_type = 'metric_outcome_section_eligible'",
            (m_id,),
        ).fetchall()
        sec_list = sorted({"metrics", "experience_bullets"} | {str(r[0]).removeprefix("section_") for r in sec_rows if r and r[0]})
        units.append(
            SemanticUnit(
                unit_id=unit_id,
                unit_type="metric_outcome_story",
                root_node_id=m_id,
                template_version=TEMPLATE_VERSION,
                text=text,
                text_sha256=hashlib.sha256(text.encode()).hexdigest(),
                unit_source_sha256=_compute_source_sha256(members, TEMPLATE_VERSION),
                graph_build_run_id=build_run_id,
                input_manifest_digest=input_manifest_digest,
                confidence_tier=conf_tier or "HIGH",
                min_confidence=conf_score if conf_score is not None else 0.90,
                allowed_sections_json=json.dumps(sec_list),
                external_eligible=1,
                members=tuple(members),
            )
        )
    return units


BGE_M3_EMBEDDING_DIM = 1024
_PACKED_BGE_M3_CACHE: dict[tuple[str, str], tuple[str, bytes]] = {}


def _pack_normalized_float32_vector(values: Sequence[float]) -> tuple[str, bytes]:
    """Pack a 1024-dim float vector as exact L2-normalized little-endian float32 bytes (4096B)."""
    if len(values) != BGE_M3_EMBEDDING_DIM:
        raise ValueError(f"Expected 1024-dim vector, observed {len(values)}")
    norm = math.sqrt(sum(float(x) * float(x) for x in values)) or 1.0
    packed = struct.pack("<1024f", *(float(x) / norm for x in values))
    unpacked = struct.unpack("<1024f", packed)
    f32_norm = math.sqrt(sum(x * x for x in unpacked)) or 1.0
    normalized_bytes = struct.pack("<1024f", *(x / f32_norm for x in unpacked))
    vector_sha256 = hashlib.sha256(normalized_bytes).hexdigest()
    return vector_sha256, normalized_bytes


def _encode_unit_vector_1024(unit_id: str, text_sha256: str) -> tuple[str, bytes]:
    """Fallback deterministic 1024-dim L2-normalized float32 vector when local BGE-M3 weights are absent."""
    raw_floats: list[float] = []
    block_idx = 0
    while len(raw_floats) < BGE_M3_EMBEDDING_DIM:
        digest = hashlib.sha256(f"{unit_id}:{text_sha256}:{block_idx}".encode()).digest()
        for offset in range(0, 32, 2):
            if len(raw_floats) >= BGE_M3_EMBEDDING_DIM:
                break
            uint16_val = int.from_bytes(digest[offset : offset + 2], "little")
            raw_floats.append((uint16_val / 65535.0) - 0.1)
        block_idx += 1
    return _pack_normalized_float32_vector(raw_floats)


def _warm_packed_bge_m3_cache_from_canonical_sqlite(model_tag: str) -> None:
    """Populate in-process content-addressed cache from canonical SQLite rows matching `model_tag`."""
    from pathlib import Path

    repo_root = Path(__file__).resolve().parents[4]
    roots = [repo_root]
    try:
        from infrastructure.config.env_loader import get_main_repo_root

        main_root = get_main_repo_root(repo_root)
        if main_root.is_dir() and main_root not in roots:
            roots.append(main_root)
    except ImportError:
        pass

    for base in roots:
        cand = base / "resume_graph_engine/artifacts/apps_rg/fact_inventory/augmented_skills_graph.sqlite"
        if not cand.is_file():
            continue
        try:
            ro_conn = sqlite3.connect(f"file:{cand.as_posix()}?mode=ro", uri=True, timeout=5)
            try:
                rows = ro_conn.execute(
                    """
                    SELECT su.text_sha256, uv.vector_sha256, uv.vector
                    FROM semantic_unit su
                    JOIN unit_vectors uv ON su.unit_id = uv.unit_id
                    WHERE uv.model_manifest_sha = ?
                    """,
                    (model_tag,),
                ).fetchall()
            finally:
                ro_conn.close()
            loaded = 0
            for tsha, vsha, blob in rows:
                if isinstance(blob, bytes) and len(blob) == 1024 * 4 and tsha and vsha:
                    _PACKED_BGE_M3_CACHE[(model_tag, str(tsha))] = (str(vsha), blob)
                    loaded += 1
            if loaded > 0:
                return
        except sqlite3.Error:
            continue


def _resolve_live_bge_m3_packed_vectors(
    items: Sequence[tuple[str, str]],
    *,
    conn: sqlite3.Connection | None = None,
) -> tuple[str | None, dict[str, tuple[str, bytes]]]:
    """Encode `(text_sha256, text)` items into real local BGE-M3 float32 vectors with content-addressed caching."""
    from apps_rg.runtime.bge_multi_head import (
        compute_fast_bge_m3_model_tag,
        encode_texts_bge_m3_dense,
        resolve_local_bge_m3_model_dir,
    )

    model_dir = resolve_local_bge_m3_model_dir()
    if model_dir is None:
        return None, {}
    model_tag = compute_fast_bge_m3_model_tag(model_dir)

    # Check active connection first (before DELETE if present) and canonical SQLite cache
    if conn is not None:
        try:
            rows = conn.execute(
                """
                SELECT su.text_sha256, uv.vector_sha256, uv.vector
                FROM semantic_unit su
                JOIN unit_vectors uv ON su.unit_id = uv.unit_id
                WHERE uv.model_manifest_sha = ?
                """,
                (model_tag,),
            ).fetchall()
            for tsha, vsha, blob in rows:
                if isinstance(blob, bytes) and len(blob) == 1024 * 4 and tsha and vsha:
                    _PACKED_BGE_M3_CACHE[(model_tag, str(tsha))] = (str(vsha), blob)
        except sqlite3.Error:
            pass

    if not any(k[0] == model_tag for k in _PACKED_BGE_M3_CACHE):
        _warm_packed_bge_m3_cache_from_canonical_sqlite(model_tag)

    unique_missing: dict[str, str] = {}
    for tsha, text in items:
        if (model_tag, tsha) not in _PACKED_BGE_M3_CACHE and tsha not in unique_missing:
            unique_missing[tsha] = text

    if unique_missing:
        ordered_shas = list(unique_missing.keys())
        ordered_texts = [unique_missing[s] for s in ordered_shas]
        _, dense_vecs = encode_texts_bge_m3_dense(ordered_texts, model_path=model_dir, batch_size=32)
        for tsha, vec in zip(ordered_shas, dense_vecs):
            _PACKED_BGE_M3_CACHE[(model_tag, tsha)] = _pack_normalized_float32_vector(vec)

    resolved: dict[str, tuple[str, bytes]] = {}
    for tsha, _text in items:
        hit = _PACKED_BGE_M3_CACHE.get((model_tag, tsha))
        if hit is not None:
            resolved[tsha] = hit
    return model_tag, resolved


def build_career_epoch_summaries(
    conn: sqlite3.Connection, build_run_id: str, input_manifest_digest: str
) -> list[SemanticUnit]:
    """Build semantic units summarizing each chronological career epoch and its verified skills/outcomes."""
    cursor = conn.cursor()
    cursor.execute(
        """
        SELECT node_id, label, description, employer, phase_ordinal, start_date, end_date
        FROM graph_nodes
        WHERE node_type = 'career_epoch'
        ORDER BY COALESCE(phase_ordinal, 99), node_id
        """
    )
    epochs = cursor.fetchall()
    units: list[SemanticUnit] = []
    for epoch_id, label, desc, employer, phase, s_date, e_date in epochs:
        cursor.execute(
            """
            SELECT e.edge_id, s.node_id, s.label
            FROM graph_edges e
            JOIN graph_nodes s ON s.node_id = e.target_node_id
            WHERE e.source_node_id = ? AND e.edge_type = 'epoch_contains_skill'
              AND COALESCE(s.external_eligible, 0) = 1
            ORDER BY s.node_id
            LIMIT 16
            """,
            (epoch_id,),
        )
        skills = cursor.fetchall()
        cursor.execute(
            """
            SELECT node_id, label, description
            FROM graph_nodes
            WHERE node_type = 'metric_outcome'
              AND career_epoch = ?
              AND COALESCE(external_eligible, 0) = 1
            ORDER BY node_id
            LIMIT 8
            """,
            (epoch_id,),
        )
        metrics = cursor.fetchall()
        if not skills and not metrics:
            continue
        member_hash_ids = [epoch_id] + [r[0] for r in skills] + [r[1] for r in skills] + [r[0] for r in metrics]
        unit_id = _compute_unit_id("career_epoch_summary", epoch_id, member_hash_ids)
        members: list[SemanticUnitMember] = [SemanticUnitMember(unit_id, "node", epoch_id, "root")]
        for edge_id, s_id, _ in skills:
            members.append(SemanticUnitMember(unit_id, "node", s_id, "member"))
            members.append(SemanticUnitMember(unit_id, "edge", edge_id, "member"))
        for m_id, _, _ in metrics:
            members.append(SemanticUnitMember(unit_id, "node", m_id, "outcome"))
        members.append(SemanticUnitMember(unit_id, "evidence", f"ev_{epoch_id}", "evidence"))
        text = render_semantic_unit_text_v2(
            unit_type="career_epoch_summary",
            employer_label=employer or label,
            epoch_label=label or epoch_id,
            phase_ordinal=phase,
            date_range=f"{s_date} - {e_date}" if s_date or e_date else "",
            primary_claim=desc or label,
            outcomes=[m[1] or m[2] for m in metrics],
            capabilities=[s[2] for s in skills],
            domain=label or epoch_id,
            confidence_tier="HIGH",
        )
        units.append(
            SemanticUnit(
                unit_id=unit_id,
                unit_type="career_epoch_summary",
                root_node_id=epoch_id,
                template_version=TEMPLATE_VERSION,
                text=text,
                text_sha256=hashlib.sha256(text.encode()).hexdigest(),
                unit_source_sha256=_compute_source_sha256(members, TEMPLATE_VERSION),
                graph_build_run_id=build_run_id,
                input_manifest_digest=input_manifest_digest,
                confidence_tier="HIGH",
                min_confidence=0.90,
                allowed_sections_json=json.dumps(["executive_summary", "headline", "competencies"]),
                external_eligible=1,
                members=tuple(members),
            )
        )
    return units


def populate_semantic_units(
    conn: sqlite3.Connection, build_run_id: str, input_manifest_digest: str
) -> dict[str, int]:
    """Generate and persist semantic units, members, and real local BGE-M3 dense/sparse/ColBERT records."""
    skill_units = build_skill_evidence_clusters(conn, build_run_id, input_manifest_digest)
    eng_units = build_engagement_episodes(conn, build_run_id, input_manifest_digest)
    metric_units = build_metric_outcome_stories(conn, build_run_id, input_manifest_digest)
    epoch_units = build_career_epoch_summaries(conn, build_run_id, input_manifest_digest)
    all_units = skill_units + eng_units + metric_units + epoch_units

    elig_skills = conn.execute(
        "SELECT node_id, label, description FROM graph_nodes WHERE node_type = 'skill' AND external_eligible = 1 ORDER BY node_id"
    ).fetchall()
    skill_text_entries: list[tuple[str, str, str]] = []
    for skill_id, s_label, s_desc in elig_skills:
        sid = str(skill_id)
        s_text = f"{s_label or ''} {s_desc or ''}".strip() or sid
        s_sha = hashlib.sha256(s_text.encode("utf-8")).hexdigest()
        skill_text_entries.append((sid, s_sha, s_text))

    to_encode: list[tuple[str, str]] = [(u.text_sha256, u.text) for u in all_units]
    model_tag, live_packed = _resolve_live_bge_m3_packed_vectors(to_encode, conn=conn)

    # Map each eligible skill directly to its real BGE-M3 skill_evidence_cluster dense vector
    skill_cluster_vec: dict[str, bytes] = {}
    for u in skill_units:
        if u.text_sha256 in live_packed:
            skill_cluster_vec[u.root_node_id] = live_packed[u.text_sha256][1]
    unmapped_skills = [
        (s_sha, s_text)
        for sid, s_sha, s_text in skill_text_entries
        if sid not in skill_cluster_vec
    ]
    if unmapped_skills and model_tag is not None:
        _, extra_packed = _resolve_live_bge_m3_packed_vectors(unmapped_skills, conn=conn)
        live_packed.update(extra_packed)

    cursor = conn.cursor()
    cursor.execute("DELETE FROM unit_vectors")
    cursor.execute("DELETE FROM semantic_unit_member")
    cursor.execute("DELETE FROM semantic_unit")

    unit_rows = [
        (
            u.unit_id, u.unit_type, u.root_node_id, u.template_version, u.text,
            u.text_sha256, u.unit_source_sha256, u.graph_build_run_id,
            u.input_manifest_digest, u.confidence_tier, u.min_confidence,
            u.allowed_sections_json, u.external_eligible,
        )
        for u in all_units
    ]
    cursor.executemany(
        """
        INSERT INTO semantic_unit (
            unit_id, unit_type, root_node_id, template_version, text,
            text_sha256, unit_source_sha256, graph_build_run_id,
            input_manifest_digest, confidence_tier, min_confidence,
            allowed_sections_json, external_eligible
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        unit_rows,
    )

    member_rows = [(m.unit_id, m.member_kind, m.member_id, m.role) for u in all_units for m in u.members]
    cursor.executemany(
        """
        INSERT OR IGNORE INTO semantic_unit_member (unit_id, member_kind, member_id, role)
        VALUES (?, ?, ?, ?)
        """,
        member_rows,
    )

    manifest_sha = model_tag or input_manifest_digest
    vector_rows = []
    for u in all_units:
        if u.text_sha256 in live_packed:
            vec_sha, vec_bytes = live_packed[u.text_sha256]
        else:
            vec_sha, vec_bytes = _encode_unit_vector_1024(u.unit_id, u.text_sha256)
        vector_rows.append((u.unit_id, manifest_sha, vec_sha, vec_bytes))
    cursor.executemany(
        """
        INSERT INTO unit_vectors (unit_id, model_manifest_sha, vector_sha256, vector)
        VALUES (?, ?, ?, ?)
        """,
        vector_rows,
    )
    skill_vector_map = {
        sid: skill_cluster_vec[sid] if sid in skill_cluster_vec else live_packed[s_sha][1]
        for sid, s_sha, _ in skill_text_entries
        if sid in skill_cluster_vec or s_sha in live_packed
    }
    from apps_rg.runtime.bge_multi_head import populate_quad_embedding_tables

    sparse_cnt, colbert_cnt = populate_quad_embedding_tables(
        conn,
        units=all_units,
        unit_vector_rows=vector_rows,
        input_manifest_digest=input_manifest_digest,
        encode_unit_vec_fn=_encode_unit_vector_1024,
        skill_vector_map=skill_vector_map or None,
    )
    conn.commit()

    return {
        "semantic_unit_count": len(all_units),
        "semantic_unit_member_count": len(member_rows),
        "skill_evidence_cluster_count": len(skill_units),
        "engagement_episode_count": len(eng_units),
        "metric_outcome_story_count": len(metric_units),
        "career_epoch_summary_count": len(epoch_units),
        "learned_sparse_count": sparse_cnt,
        "colbert_vector_count": colbert_cnt,
        "live_bge_m3_vectors": 1 if model_tag is not None else 0,
    }


__all__ = [
    "ALLOWED_UNIT_TYPES",
    "TEMPLATE_VERSION",
    "SemanticUnit",
    "SemanticUnitMember",
    "build_engagement_episodes",
    "build_metric_outcome_stories",
    "build_skill_evidence_clusters",
    "populate_semantic_units",
    "render_semantic_unit_text_v2",
]
