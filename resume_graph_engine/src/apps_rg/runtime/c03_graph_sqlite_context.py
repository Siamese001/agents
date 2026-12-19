"""C0.3 context assembly from SQLite-backed augmented skills graph.

Lane-local retrieval for section graph binding — not canonical spine C0.3 traverse.
Graph context is routing support only; claim proof remains fact/SRFS-bound.
"""

from __future__ import annotations

from apps_rg.config.runtime_env import get_runtime_env_str
import hashlib
import json
import os
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from apps_rg.runtime.core_sqlite import sqlite3_adapter as sqlite3
from apps_rg.fact_inventory.augmented_skills_graph import (
    SOURCE_AUTHORITY_AUGMENTED_SKILLS_GRAPH,
    augmented_skills_graph_override_path,
    load_augmented_skills_graph,
)
from apps_rg.fact_inventory.augmented_skills_graph_sqlite import (
    C03_SQLITE_MATERIALIZER_CODE_VERSION, default_graph_sqlite_path, inprocess_graph_sqlite_lock,
    load_graph_metadata_row, materialize_augmented_skills_graph_sqlite, open_graph_sqlite,
    verify_sqlite_physical_write_proof,
)
from apps_rg.repository_layout import repository_root
from apps_rg.runtime.c0.c03_errors import (
    C03GraphProjectionUnavailableError,
    C03UnauthorizedSourceAuthorityError,
    RoleFamilyProjectionError,
)
from apps_rg.fact_inventory.skills_graph.lineage import (
    compute_input_manifest_digest,
    validate_projection_source_authorities,
)

PROOF_CLASSIFICATION = "graph_context_routing_support_not_claim_proof"
C03_GRAPH_SQLITE_AUTHORITY_STATUS = "augmented_skills_graph_authoritative"
RANKING_INPUT_DIGEST_SCHEMA_VERSION = "c03_resume_metric_usage_ranking_input_v1"

BRIDGE_EDGE_TYPES = frozenset(
    {"pillar_phase_bridge", "pillar_section_eligibility", "career_track_contains_pillar"}
)

_REQUIRED_PROJECTION_COLUMNS: dict[str, frozenset[str]] = {
    "graph_metadata": frozenset(
        {
            "graph_version",
            "materialized_from",
            "materialized_at",
            "ledger_hash",
            "graph_count_summary",
            "authority_status",
        }
    ),
    "graph_nodes": frozenset(
        {
            "node_id",
            "node_type",
            "label",
            "activation_status",
            "support_level",
            "confidence",
            "external_eligible",
        }
    ),
    "graph_edges": frozenset(
        {
            "edge_id",
            "source_node_id",
            "target_node_id",
            "edge_family",
            "edge_type",
            "weight",
            "section_fit",
        }
    ),
    "skill_fact_links": frozenset(
        {
            "skill_id",
            "fact_id",
            "support_level",
            "claim_eligibility",
            "external_eligible",
        }
    ),
    "section_eligibility": frozenset(
        {"node_id", "section_id", "allowed", "claim_policy", "reason", "blocked_reason"}
    ),
    "role_family_projection": frozenset(
        {
            "role_family_id",
            "projection_role_family_key",
            "track_weight_profile",
            "taxonomy_source",
            "targeting_keywords",
            "proof_policy_note",
        }
    ),
    "c03_skill_selection_features": frozenset(
        {
            "skill_id",
            "pillar",
            "subpillar",
            "domain_id",
            "skill_family",
            "metric_bucket",
            "role_family_weights",
            "source_fact_count",
            "confidence",
            "activation_status",
            "support_level",
            "external_eligible",
            "source_trace",
        }
    ),
    "c03_role_family_skill_weights": frozenset({"skill_id", "role_family_key", "weight", "source"}),
    "v_partner_architecture_competency_candidates": frozenset(
        {
            "skill_id",
            "role_family_key",
            "weight",
            "pillar",
            "subpillar",
            "domain_id",
            "skill_family",
            "metric_bucket",
            "label",
            "confidence",
            "activation_status",
            "support_level",
            "external_eligible",
            "fact_id",
            "claim_eligibility",
            "fact_external_eligible",
            "competencies_allowed",
        }
    ),
}

_PROJECTION_POPULATION_COUNTS: dict[str, str] = {
    "node_count_sqlite": "graph_nodes",
    "edge_count_sqlite": "graph_edges",
    "skill_fact_link_count": "skill_fact_links",
    "section_eligibility_count": "section_eligibility",
    "role_family_projection_count": "role_family_projection",
    "c03_skill_selection_feature_count": "c03_skill_selection_features",
    "c03_role_family_skill_weight_count": "c03_role_family_skill_weights",
    "graph_path_count": "graph_paths",
    "graph_neighborhood_count": "graph_neighborhoods",
    "graph_sibling_link_count": "graph_sibling_links",
    "section_evidence_budget_count": "section_evidence_budget",
}


def _repo_root() -> Path:
    return repository_root(Path(__file__))


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _ledger_hash(repo_root: Path) -> str:
    payload = load_augmented_skills_graph(repo_root=repo_root)
    material = json.dumps(payload, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(material.encode("utf-8")).hexdigest()


def _projection_path(repo_root: Path, db_path: Path | None) -> Path:
    return Path(db_path) if db_path is not None else default_graph_sqlite_path(repo_root)


def _require_projection_columns(conn: sqlite3.Connection) -> None:
    for object_name, required_columns in _REQUIRED_PROJECTION_COLUMNS.items():
        missing_columns = sorted(required_columns - table_columns(conn, object_name))
        if missing_columns:
            raise ValueError(f"{object_name} missing columns: {','.join(missing_columns)}")


def _require_projection_population_counts(
    conn: sqlite3.Connection,
    summary: dict[str, Any],
) -> None:
    issues: list[str] = []
    for summary_key, table_name in _PROJECTION_POPULATION_COUNTS.items():
        if summary_key not in summary:
            issues.append(f"{table_name} population count unavailable: metadata key missing: {summary_key}")
            continue
        try:
            expected_count = int(summary[summary_key])
        except (TypeError, ValueError):
            issues.append(
                f"{table_name} population count unavailable: metadata[{summary_key}]={summary[summary_key]!r}"
            )
            continue
        actual_count = int(conn.execute(f'SELECT COUNT(*) FROM "{table_name}"').fetchone()[0])
        if actual_count != expected_count:
            issues.append(
                f"{table_name} population count mismatch: "
                f"metadata[{summary_key}]={expected_count}, actual={actual_count}"
            )
    if issues:
        raise ValueError("; ".join(issues))


def _resume_metric_usage_ranking_input_digest(
    conn: sqlite3.Connection,
    *,
    run_id: str,
) -> str:
    """Digest only the run-scoped usage values consumed by C0.3 ranking."""
    effective_run_id = str(run_id or "") or "__NO_CURRENT_RUN__"
    usage_rows = [
        {
            "fact_id": str(row[0] or ""),
            "skill_id": str(row[1] or ""),
            "usage_count": int(row[2] or 0),
        }
        for row in conn.execute(
            """
            SELECT fact_id, skill_id, SUM(usage_count) AS usage_count
            FROM resume_metric_usage
            WHERE run_id = ?
            GROUP BY fact_id, skill_id
            ORDER BY fact_id, skill_id
            """,
            (effective_run_id,),
        ).fetchall()
    ]
    payload = {
        "schema_version": RANKING_INPUT_DIGEST_SCHEMA_VERSION,
        "effective_run_id": effective_run_id,
        "usage_rows": usage_rows,
    }
    material = json.dumps(
        payload,
        sort_keys=True,
        ensure_ascii=False,
        separators=(",", ":"),
    )
    return hashlib.sha256(material.encode("utf-8")).hexdigest()


# The capability integrity check and the logical and schema digests read every row of the projection
# (about 4s on the 100 MB graph), and every section opens the projection twice. Their result depends
# only on the file's bytes, so it is kept per process for an unchanged file: the key is the file's
# identity (device, inode, size, modification time) plus any journal sidecar and the materializer
# version, and a result is stored only if that identity held across the computation. Every other
# check (schema objects, authority status, source authorities, population counts, materializer
# version, input manifest, ledger hash) still runs on every open.
_CONTENT_DIGEST_CACHE: dict[tuple[Any, ...], tuple[str, str]] = {}
_CONTENT_DIGEST_CACHE_LOCK = threading.Lock()
_CONTENT_DIGEST_CACHE_MAX = 8


def _projection_file_identity(path: Path) -> tuple[Any, ...] | None:
    try:
        info = path.stat()
    except OSError:
        return None
    sidecars: list[tuple[str, int, int]] = []
    for suffix in ("-wal", "-journal"):
        try:
            side = path.with_name(path.name + suffix).stat()
        except FileNotFoundError:
            continue
        except OSError:
            return None
        sidecars.append((suffix, int(side.st_size), int(side.st_mtime_ns)))
    return (
        str(path.resolve()),
        int(info.st_dev),
        int(info.st_ino),
        int(info.st_size),
        int(info.st_mtime_ns),
        tuple(sidecars),
        C03_SQLITE_MATERIALIZER_CODE_VERSION,
    )


def _validated_content_digests(conn: sqlite3.Connection, path: Path) -> tuple[str, str]:
    """Capability integrity plus the logical and schema digests, computed once per unchanged file."""
    key = _projection_file_identity(path)
    if key is not None:
        with _CONTENT_DIGEST_CACHE_LOCK:
            cached = _CONTENT_DIGEST_CACHE.get(key)
        if cached is not None:
            return cached
    validate_graphdb_capability_integrity(
        conn,
        expected_materializer_version=C03_SQLITE_MATERIALIZER_CODE_VERSION,
    )
    digests = (compute_sqlite_graph_digest(conn), compute_sqlite_schema_digest(conn))
    if key is not None and key == _projection_file_identity(path):
        with _CONTENT_DIGEST_CACHE_LOCK:
            if len(_CONTENT_DIGEST_CACHE) >= _CONTENT_DIGEST_CACHE_MAX:
                _CONTENT_DIGEST_CACHE.clear()
            _CONTENT_DIGEST_CACHE[key] = digests
    return digests


_SEMANTIC_DIGEST_CACHE: dict[tuple[Any, ...], str] = {}


def _validated_semantic_digest(conn: sqlite3.Connection, path: Path) -> str:
    """Digest of the semantic unit and vector tables, computed once per unchanged file."""
    key = _projection_file_identity(path)
    if key is not None:
        with _CONTENT_DIGEST_CACHE_LOCK:
            cached = _SEMANTIC_DIGEST_CACHE.get(key)
        if cached is not None:
            return cached
    digest = compute_sqlite_semantic_digest(conn)
    if key is not None and key == _projection_file_identity(path):
        with _CONTENT_DIGEST_CACHE_LOCK:
            if len(_SEMANTIC_DIGEST_CACHE) >= _CONTENT_DIGEST_CACHE_MAX:
                _SEMANTIC_DIGEST_CACHE.clear()
            _SEMANTIC_DIGEST_CACHE[key] = digest
    return digest


def reset_content_digest_cache_for_testing() -> None:
    with _CONTENT_DIGEST_CACHE_LOCK:
        _CONTENT_DIGEST_CACHE.clear()
        _SEMANTIC_DIGEST_CACHE.clear()


def _validate_c03_graph_sqlite_connection(
    conn: sqlite3.Connection,
    *,
    repo_root: Path,
    db_path: Path,
) -> dict[str, Any]:
    """Validate one already-open C0.3 projection connection without mutating it."""
    root = Path(repo_root)
    path = Path(db_path)
    try:
        require_graphdb_capability_schema(conn)
        required_objects = {
            ("table", "graph_metadata"),
            ("table", "graph_nodes"),
            ("table", "graph_nodes_fts"),
            ("table", "graph_edges"),
            ("table", "skill_fact_links"),
            ("table", "section_eligibility"),
            ("table", "role_family_projection"),
            ("table", "c03_skill_selection_features"),
            ("table", "c03_role_family_skill_weights"),
            ("table", "graph_paths"),
            ("table", "graph_neighborhoods"),
            ("table", "graph_sibling_links"),
            ("table", "resume_metric_usage"),
            ("table", "section_evidence_budget"),
            ("table", "graph_selection_rejections"),
            ("view", "graph_edges_reverse"),
            ("view", "v_partner_architecture_competency_candidates"),
        }
        object_names = tuple(sorted(name for _object_type, name in required_objects))
        placeholders = ",".join("?" for _ in object_names)
        present = {
            (str(row[0]), str(row[1]))
            for row in conn.execute(
                f"SELECT type, name FROM sqlite_master WHERE name IN ({placeholders})",
                object_names,
            ).fetchall()
        }
        missing_objects = sorted(required_objects - present)
        if missing_objects:
            missing = ", ".join(f"{object_type}:{name}" for object_type, name in missing_objects)
            raise ValueError(f"required projection objects missing: {missing}")
        _require_projection_columns(conn)
        meta = load_graph_metadata_row(conn)
        authority_status = str(meta.get("authority_status") or "").strip()
        if authority_status != C03_GRAPH_SQLITE_AUTHORITY_STATUS:
            raise ValueError(
                "graph_metadata authority_status is not trusted: "
                f"{authority_status!r} != {C03_GRAPH_SQLITE_AUTHORITY_STATUS!r}"
            )
        try:
            validate_projection_source_authorities(conn)
        except ValueError as exc:
            raise C03UnauthorizedSourceAuthorityError(
                f"C0.3 graph SQLite projection contains unauthorized source authority at {path}: {exc}"
            ) from exc

        summary = meta.get("graph_count_summary") if isinstance(meta.get("graph_count_summary"), dict) else {}
        _require_projection_population_counts(conn, summary)
        validated_sqlite_logical_digest, validated_sqlite_schema_digest = _validated_content_digests(conn, path)

        actual_version = str(summary.get("c03_sqlite_materializer_code_version") or "")
        if actual_version != C03_SQLITE_MATERIALIZER_CODE_VERSION:
            raise ValueError(
                "projection stale: materializer version "
                f"{actual_version!r} != {C03_SQLITE_MATERIALIZER_CODE_VERSION!r}"
            )

        stored_sqlite_graph_digest = str(summary.get("sqlite_graph_digest") or "").strip()
        if stored_sqlite_graph_digest and stored_sqlite_graph_digest != validated_sqlite_logical_digest:
            raise ValueError(
                "projection corrupted: stored sqlite_graph_digest "
                f"{stored_sqlite_graph_digest!r} != {validated_sqlite_logical_digest!r}"
            )

        expected_manifest_digest = compute_input_manifest_digest(root)
        actual_manifest_digest = str(summary.get("input_manifest_digest") or "").strip()
        if actual_manifest_digest != expected_manifest_digest:
            raise ValueError(
                "projection stale: input manifest digest mismatch "
                f"(stored={actual_manifest_digest!r}, expected={expected_manifest_digest!r})"
            )

        expected_hash = _ledger_hash(root)
        actual_hash = str(meta.get("ledger_hash") or "")
        if actual_hash != expected_hash:
            raise ValueError("projection stale: ledger digest mismatch")
        meta = dict(meta)
        meta["validated_sqlite_logical_digest"] = validated_sqlite_logical_digest
        meta["validated_sqlite_schema_digest"] = validated_sqlite_schema_digest
        meta["validated_sqlite_semantic_digest"] = _validated_semantic_digest(conn, path)
    except C03GraphProjectionUnavailableError:
        raise
    except (OSError, RuntimeError, TypeError, ValueError, sqlite3.Error) as exc:
        raise C03GraphProjectionUnavailableError(
            f"C0.3 graph SQLite projection unavailable at {path}: {exc}"
        ) from exc
    return meta


def _open_c03_graph_sqlite_read_snapshot(
    repo_root: Path,
    db_path: Path | None = None,
) -> tuple[Path, sqlite3.Connection, dict[str, Any]]:
    """Open, pin, and validate one read-only C0.3 SQLite snapshot."""
    root = Path(repo_root)
    path = _projection_path(root, db_path)
    if not path.is_file():
        raise C03GraphProjectionUnavailableError(
            f"C0.3 graph SQLite projection unavailable; file missing: {path}"
        )

    conn: sqlite3.Connection | None = None
    try:
        verify_sqlite_physical_write_proof(path)
        conn = open_graph_sqlite(repo_root=root, db_path=path, read_only=True)
        conn.execute("BEGIN")
        meta = _validate_c03_graph_sqlite_connection(
            conn,
            repo_root=root,
            db_path=path,
        )
    except C03GraphProjectionUnavailableError:
        if conn is not None:
            conn.close()
        raise
    except (OSError, RuntimeError, TypeError, ValueError, sqlite3.Error) as exc:
        if conn is not None:
            conn.close()
        raise C03GraphProjectionUnavailableError(
            f"C0.3 graph SQLite projection unavailable at {path}: {exc}"
        ) from exc
    return path, conn, meta


def require_c03_graph_sqlite(repo_root: Path, db_path: Path | None = None) -> Path:
    """Verify and return an existing current C0.3 projection without mutating it."""
    path, conn, _meta = _open_c03_graph_sqlite_read_snapshot(repo_root, db_path)
    conn.close()
    return path


# The PRE_RUN projection check's gate ids, shared by the live pre-drafting plan check and the
# model-free preflight's guard row.
GRAPH_PROJECTION_MISSING_GATE_ID = "graph_projection_missing"
GRAPH_PROJECTION_STALE_GATE_ID = "graph_projection_stale"


def c03_graph_projection_fault(repo_root: Path, db_path: Path | None = None) -> tuple[str, Path, str] | None:
    """Why the checkout's skills graph projection cannot be read, or ``None`` when it is current.

    The one PRE_RUN projection check: ``(gate_id, path, detail)`` with gate id
    ``graph_projection_missing`` (no file) or ``graph_projection_stale`` (``require_c03_graph_sqlite``
    rejects it: schema, authority, materializer version, input manifest or ledger digest). Read only;
    the live run's pre-drafting plan check and the model-free preflight both decide with it.
    """
    path = _projection_path(Path(repo_root), db_path)
    if not path.is_file():
        return GRAPH_PROJECTION_MISSING_GATE_ID, path, f"no projection file at {path}"
    try:
        require_c03_graph_sqlite(Path(repo_root), path)
    except C03GraphProjectionUnavailableError as exc:
        return GRAPH_PROJECTION_STALE_GATE_ID, path, str(exc)
    return None


def ensure_c03_graph_sqlite(repo_root: Path, db_path: Path | None = None) -> Path:
    """Explicitly materialize a missing/stale C0.3 projection, then verify it."""
    root = Path(repo_root)
    path = _projection_path(root, db_path)
    with inprocess_graph_sqlite_lock(path):
        try:
            return require_c03_graph_sqlite(root, path)
        except C03UnauthorizedSourceAuthorityError:
            raise
        except C03GraphProjectionUnavailableError:
            materialize_augmented_skills_graph_sqlite(
                repo_root=root,
                db_path=path,
                json_source_path=augmented_skills_graph_override_path(root),
            )
        return require_c03_graph_sqlite(root, path)


from apps_rg.fact_inventory.graph_sqlite_path_index import (  # noqa: E402
    compute_sqlite_graph_digest,
    compute_sqlite_schema_digest,
    compute_sqlite_semantic_digest,
    query_best_metric_candidates,
    query_reverse_metric_paths,
    query_section_evidence_budget,
    query_sibling_alternatives,
    require_graphdb_capability_schema,
    table_columns,
    validate_graphdb_capability_integrity,
)

PARTNER_ARCHITECTURE_ROLE_KEYS: tuple[str, ...] = (
    "PARTNER_APPLIED_AI_ARCHITECTURE",
    "ANTHROPIC_PARTNERSHIPS_APPLIED_AI",
)


def query_partner_architecture_competency_candidates(
    conn: sqlite3.Connection,
    *,
    role_family_key: str,
    limit: int = 25,
) -> list[dict[str, Any]]:
    """Return C0.3 partner-architecture skill candidates for competency generation."""
    keys: list[str] = []
    rf = str(role_family_key or "").strip()
    if rf:
        keys.append(rf)
    for key in PARTNER_ARCHITECTURE_ROLE_KEYS:
        if key not in keys:
            keys.append(key)
    placeholders = ",".join("?" * len(keys))
    cur = conn.execute(
        f"""
        SELECT
            skill_id,
            role_family_key,
            weight,
            pillar,
            subpillar,
            domain_id,
            skill_family,
            metric_bucket,
            label,
            confidence,
            activation_status,
            support_level,
            external_eligible,
            fact_id,
            claim_eligibility,
            fact_external_eligible,
            competencies_allowed
        FROM v_partner_architecture_competency_candidates
        WHERE role_family_key IN ({placeholders})
        ORDER BY weight DESC, fact_external_eligible DESC, confidence DESC, skill_id
        LIMIT ?
        """,
        (*keys, int(limit)),
    )
    columns = [str(col[0]) for col in cur.description]
    return [dict(zip(columns, row)) for row in cur.fetchall()]


def assemble_c03_graph_sqlite_context(
    *,
    role_family_key: str,
    section_id: str,
    selected_fact_ids: list[str] | None = None,
    repo_root: Path | None = None,
    db_path: Path | None = None,
    max_skills: int = 40,
    max_pillars: int = 20,
    pillar_hint_ids: list[str] | None = None,
    run_id: str = "",
) -> dict[str, Any]:
    """Query SQLite graph for C0.3-style context bundle + inline receipt fields."""
    root = repo_root or _repo_root()
    # Fail-closed runtime path: strictly require projection without rematerializing.
    path = require_c03_graph_sqlite(root, db_path)
    facts_in = sorted({str(x).strip() for x in (selected_fact_ids or []) if str(x).strip()})
    sec = str(section_id or "").strip() or "executive_summary"
    rf = str(role_family_key or "").strip() or "SVP_ENGINEERING_AI_PLATFORM"

    path, conn, meta = _open_c03_graph_sqlite_read_snapshot(root, path)
    try:
        run_id_scope = str(run_id or "")
        ranking_input_digest = _resume_metric_usage_ranking_input_digest(
            conn,
            run_id=run_id_scope,
        )
        prof = conn.execute(
            """
            SELECT role_family_id, projection_role_family_key, track_weight_profile,
                   taxonomy_source, targeting_keywords, proof_policy_note
            FROM role_family_projection
            WHERE role_family_id = ? OR projection_role_family_key = ?
            LIMIT 1
            """,
            (rf, rf),
        ).fetchone()

        if not prof:
            raise RoleFamilyProjectionError(
                f"missing role_family_projection row for role_family_key={rf!r}; "
                "graph targeting cannot continue without role-specific graph data"
            )

        pillar_ids: list[str] = []
        try:
            targeting = json.loads(prof[4] or "[]")
            for item in targeting:
                if isinstance(item, dict) and item.get("pillar_id"):
                    pillar_ids.append(str(item["pillar_id"]))
                elif isinstance(
                    item, str
                ):  # guardian: allow-silent-swallow -- P2 burndown: fail-soft optional boundary
                    pillar_ids.append(item)
        except (
            json.JSONDecodeError
        ):  # guardian: allow-silent-swallow -- P2 burndown: fail-soft optional boundary
            pass
        if not pillar_ids and pillar_hint_ids:
            pillar_ids = [str(p).strip() for p in pillar_hint_ids if str(p).strip()][:max_pillars]
        if not pillar_ids:
            raise RoleFamilyProjectionError(
                f"role_family_projection row for role_family_key={rf!r} has no pillar targeting data"
            )
        fallback_pillar_bridge_used = False

        pillar_args: tuple[Any, ...] = tuple(pillar_ids)
        if pillar_ids:
            placeholders = ",".join("?" * len(pillar_ids))
            selected_pillars = conn.execute(
                f"""
                SELECT node_id, label, support_level, activation_status, confidence, external_eligible
                FROM graph_nodes
                WHERE node_type = 'pillar' AND node_id IN ({placeholders})
                ORDER BY node_id
                LIMIT ?
                """,
                (*pillar_args, max_pillars),
            ).fetchall()
        else:
            selected_pillars = []

        role_key_for_weights = str(prof[1] or rf or "")
        pillar_placeholders = ",".join("?" * len(pillar_ids)) if pillar_ids else "''"
        skill_query_args: list[Any] = [role_key_for_weights]
        if pillar_ids:
            skill_query_args.extend(pillar_ids)
        skill_query_args.append(max_skills)

        skill_rows = conn.execute(
            f"""
            SELECT n.node_id, n.label, n.support_level, n.activation_status, n.confidence, n.external_eligible
            FROM graph_nodes n
            LEFT JOIN c03_role_family_skill_weights w
              ON w.skill_id = n.node_id AND w.role_family_key = ?
            LEFT JOIN c03_skill_selection_features f
              ON f.skill_id = n.node_id
            WHERE n.node_type = 'skill'
              AND n.activation_status <> 'RETIRED'
              AND (
                n.activation_status NOT IN ('DRAFT','INTERNAL_ONLY','DO_NOT_PROMOTE','BLOCKED','RETIRED')
                OR n.external_eligible = 1
              )
            ORDER BY
              COALESCE(w.weight, 0.0) DESC,
              CASE WHEN f.pillar IN ({pillar_placeholders}) THEN 1.0 ELSE 0.0 END DESC,
              n.external_eligible DESC,
              n.node_id ASC
            LIMIT ?
            """,
            tuple(skill_query_args),
        ).fetchall()

        bridge_edges = (
            conn.execute(
                f"""
            SELECT edge_id, source_node_id, target_node_id, edge_family, edge_type, weight, section_fit
            FROM graph_edges
            WHERE edge_type IN ({",".join("?" * len(BRIDGE_EDGE_TYPES))})
              AND (
                source_node_id IN ({",".join("?" * len(pillar_ids))})
                OR target_node_id LIKE 'section_%'
              )
            ORDER BY edge_type, edge_id
            LIMIT 120
            """,
                (
                    *BRIDGE_EDGE_TYPES,
                    *pillar_args,
                ),
            ).fetchall()
            if pillar_ids
            else conn.execute(
                f"""
            SELECT edge_id, source_node_id, target_node_id, edge_family, edge_type, weight, section_fit
            FROM graph_edges
            WHERE edge_type IN ({",".join("?" * len(BRIDGE_EDGE_TYPES))})
            ORDER BY edge_type, edge_id
            LIMIT 120
            """,
                tuple(BRIDGE_EDGE_TYPES),
            ).fetchall()
        )

        norm_sec = sec if sec.startswith("section_") else f"section_{sec}"
        raw_sec = sec[len("section_") :] if sec.startswith("section_") else sec
        section_elig = conn.execute(
            """
            SELECT node_id, section_id, allowed, claim_policy, reason, blocked_reason
            FROM section_eligibility
            WHERE section_id IN (?, ?, '*')
            ORDER BY allowed DESC, node_id
            LIMIT 200
            """,
            (norm_sec, raw_sec),
        ).fetchall()

        if facts_in:
            ph = ",".join("?" * len(facts_in))
            fact_links = conn.execute(
                f"""
                SELECT skill_id, fact_id, support_level, claim_eligibility, external_eligible
                FROM skill_fact_links
                WHERE fact_id IN ({ph})
                ORDER BY claim_eligibility DESC, skill_id
                """,
                tuple(facts_in),
            ).fetchall()
        else:
            fact_links = conn.execute(
                """
                SELECT skill_id, fact_id, support_level, claim_eligibility, external_eligible
                FROM skill_fact_links
                WHERE claim_eligibility = 1
                ORDER BY skill_id
                LIMIT 80
                """
            ).fetchall()

        excluded_nodes = conn.execute(
            """
            SELECT node_id, node_type, activation_status, support_level, label
            FROM graph_nodes
            WHERE activation_status IN ('DRAFT','INTERNAL_ONLY','DO_NOT_PROMOTE','BLOCKED')
               OR (node_type = 'skill' AND external_eligible = 0 AND support_level IN (
                   'INTERNAL_ONLY','REPO_EVIDENCE_PORTFOLIO','TARGETING_ONLY','STYLE_ONLY','BLOCKED'))
            ORDER BY node_id
            LIMIT 60
            """
        ).fetchall()
        path_index_status = "AVAILABLE"
        reverse_path_receipts: list[dict[str, Any]] = []
        sibling_alternatives: list[dict[str, Any]] = []
        metric_novelty_candidates: list[dict[str, Any]] = []
        rejected_candidate_receipts: list[dict[str, Any]] = []
        section_evidence_budget: dict[str, Any] | None = None
        partner_architecture_candidate_rows: list[dict[str, Any]] = []
        partner_architecture_sqlite_query_status = "NOT_QUERIED"
        try:
            partner_architecture_candidate_rows = query_partner_architecture_competency_candidates(
                conn,
                role_family_key=rf,
                limit=25,
            )
            partner_architecture_sqlite_query_status = "AVAILABLE"
        except sqlite3.Error as exc:
            raise C03GraphProjectionUnavailableError(
                f"C0.3 graph SQLite required partner view unavailable at {path}: {exc}"
            ) from exc
        try:
            selected_skill_ids = [str(row[0] or "") for row in fact_links if str(row[0] or "")]
            metric_targets: list[str] = []
            if facts_in:
                m_sql = f"SELECT DISTINCT target_node_id FROM graph_edges WHERE edge_type = 'fact_has_metric_outcome' AND source_node_id IN ({','.join('?' for _ in facts_in[:5])})"
                metric_targets = [str(r[0]) for r in conn.execute(m_sql, tuple(facts_in[:5])).fetchall()]
            for target in metric_targets[:5]:
                for row in query_reverse_metric_paths(conn, metric_id=target, limit=12):
                    reverse_path_receipts.append({"target_node_id": target, **row})
            for skill_id in list(dict.fromkeys(selected_skill_ids))[:8]:
                for row in query_sibling_alternatives(conn, node_id=skill_id, limit=5):
                    sibling_alternatives.append({"node_id": skill_id, **row})
            metric_novelty_candidates = query_best_metric_candidates(
                conn,
                section_id=sec,
                role_family_key=rf,
                run_id=run_id_scope,
                limit=20,
            )
            section_evidence_budget = query_section_evidence_budget(
                conn,
                section_id=sec,
                role_family_key=rf,
            )
            try:
                partner_architecture_candidate_rows = query_partner_architecture_competency_candidates(
                    conn,
                    role_family_key=rf,
                    limit=25,
                )
                partner_architecture_sqlite_query_status = "AVAILABLE"
            except sqlite3.Error as exc:
                raise C03GraphProjectionUnavailableError(
                    f"C0.3 graph SQLite required partner view unavailable at {path}: {exc}"
                ) from exc
            conn.row_factory = sqlite3.Row
            rejected_candidate_receipts = [
                dict(row)
                for row in conn.execute(
                    """
                    SELECT section_id, candidate_node_id, candidate_node_type,
                           rejected_reason, rejected_at_stage,
                           competing_selected_node_id, path_signature, created_at
                    FROM graph_selection_rejections
                    WHERE section_id = ?
                    ORDER BY created_at DESC, candidate_node_id
                    LIMIT 40
                    """,
                    (sec,),
                ).fetchall()
            ]
        except sqlite3.Error as exc:
            raise C03GraphProjectionUnavailableError(
                f"C0.3 graph SQLite path index unavailable at {path}: {exc}"
            ) from exc
    finally:
        conn.close()

    selected_nodes = [
        {
            "node_id": r[0],
            "node_type": "pillar",
            "label": r[1],
            "support_level": r[2],
            "activation_status": r[3],
            "confidence": r[4],
            "external_eligible": bool(r[5]),
        }
        for r in selected_pillars
    ] + [
        {
            "node_id": r[0],
            "node_type": "skill",
            "label": r[1],
            "support_level": r[2],
            "activation_status": r[3],
            "confidence": r[4],
            "external_eligible": bool(r[5]),
        }
        for r in skill_rows
    ]

    receipt = {
        "schema_version": "c03_graph_sqlite_context_receipt_v2",
        "generated_at_utc": _utc_now(),
        "sqlite_db_path": str(path),
        "graph_version": meta["graph_version"],
        "graph_hash": meta["ledger_hash"],
        "canonical_ledger_hash": meta["ledger_hash"],
        "sqlite_logical_digest": meta["validated_sqlite_logical_digest"],
        "sqlite_schema_digest": meta["validated_sqlite_schema_digest"],
        "sqlite_semantic_digest": meta.get("validated_sqlite_semantic_digest", ""),
        "resume_metric_usage_ranking_input_digest": ranking_input_digest,
        "ranking_input_run_id_scope": run_id_scope,
        "query_inputs": {
            "role_family_key": rf,
            "section_id": sec,
            "selected_fact_ids": facts_in,
            "source_authority": SOURCE_AUTHORITY_AUGMENTED_SKILLS_GRAPH,
            "sqlite_projection_row_found": prof is not None,
            "fallback_pillar_bridge_used": fallback_pillar_bridge_used,
        },
        "selected_nodes": selected_nodes,
        "selected_edges": [
            {
                "edge_id": r[0],
                "source_node_id": r[1],
                "target_node_id": r[2],
                "edge_family": r[3],
                "edge_type": r[4],
                "weight": r[5],
                "section_fit": r[6],
            }
            for r in bridge_edges
        ],
        "selected_fact_links": [
            {
                "skill_id": r[0],
                "fact_id": r[1],
                "support_level": r[2],
                "claim_eligibility": bool(r[3]),
                "external_eligible": bool(r[4]),
            }
            for r in fact_links
        ],
        "excluded_nodes": [
            {
                "node_id": r[0],
                "node_type": r[1],
                "activation_status": r[2],
                "support_level": r[3],
                "label": r[4],
            }
            for r in excluded_nodes
        ],
        "section_eligibility": [
            {
                "node_id": r[0],
                "section_id": r[1],
                "allowed": bool(r[2]),
                "claim_policy": r[3],
                "reason": r[4],
                "blocked_reason": r[5],
            }
            for r in section_elig
        ],
        "path_index_status": path_index_status,
        "reverse_path_receipts": reverse_path_receipts,
        "sibling_alternatives": sibling_alternatives,
        "metric_novelty_candidates": metric_novelty_candidates,
        "rejected_candidate_receipts": rejected_candidate_receipts,
        "section_evidence_budget": section_evidence_budget,
        "partner_architecture_sqlite_query_status": partner_architecture_sqlite_query_status,
        "partner_architecture_candidate_count": len(partner_architecture_candidate_rows),
        "partner_architecture_candidate_rows": partner_architecture_candidate_rows,
        "proof_classification": PROOF_CLASSIFICATION,
        "explicit_non_claims": [
            "sqlite_graph_rows_are_not_claim_proof",
            "jd_briefing_not_proof",
            "skills_not_proof_without_active_fact_binding",
            "broad_skills_ledger_non_authority",
        ],
        "broad_skills_ledger_status": "non_authority",
        "c03_integration_status": "SQLITE_CONTEXT_AVAILABLE",
    }
    return {
        "context": {
            "role_family_key": rf,
            "section_id": sec,
            "pillars": [n for n in selected_nodes if n["node_type"] == "pillar"],
            "skills": [n for n in selected_nodes if n["node_type"] == "skill"],
            "bridge_edges": receipt["selected_edges"],
            "fact_links": receipt["selected_fact_links"],
            "section_eligibility": receipt["section_eligibility"],
            "excluded_nodes": receipt["excluded_nodes"],
            "path_index_status": receipt["path_index_status"],
            "reverse_path_receipts": receipt["reverse_path_receipts"],
            "sibling_alternatives": receipt["sibling_alternatives"],
            "metric_novelty_candidates": receipt["metric_novelty_candidates"],
            "rejected_candidate_receipts": receipt["rejected_candidate_receipts"],
            "section_evidence_budget": receipt["section_evidence_budget"],
            "partner_architecture_sqlite_query_status": receipt["partner_architecture_sqlite_query_status"],
            "partner_architecture_candidate_count": receipt["partner_architecture_candidate_count"],
            "partner_architecture_candidate_rows": receipt["partner_architecture_candidate_rows"],
        },
        "receipt": receipt,
        "sqlite_db_path": str(path),
    }


def write_c03_graph_sqlite_context_receipt(
    bundle: dict[str, Any],
    *,
    repo_root: Path | None = None,
    run_id: str | None = None,
) -> Path:
    """Persist C0.3 SQLite context receipt under artifacts/apps_rg/runtime_proofs/."""
    root = repo_root or _repo_root()
    rid = run_id or datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S_%f")
    configured_out_dir = get_runtime_env_str(
        "APPS_RG_C03_GRAPH_SQLITE_CONTEXT_RECEIPT_DIR", ""
    ).strip()
    out_dir = (
        Path(configured_out_dir)
        if configured_out_dir
        else root / "artifacts/apps_rg/runtime_proofs/c03_graph_sqlite_context"
    )
    out_dir.mkdir(parents=True, exist_ok=True)
    out_path = out_dir / f"c03_graph_sqlite_context_{rid}.json"
    from apps_rg.runtime.core_io import write_gateway as _wg

    payload = bundle.get("receipt") or bundle
    if out_path.exists() and run_id is None:
        digest = hashlib.sha256(json.dumps(payload, sort_keys=True, default=str).encode("utf-8")).hexdigest()[
            :8
        ]
        out_path = out_dir / f"c03_graph_sqlite_context_{rid}_{digest}.json"
    _wg.write_text(
        out_path,
        json.dumps(payload, indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )
    return out_path


def enrich_c03_bound_with_sqlite_context(
    c03_doc: dict[str, Any],
    *,
    role_family_key: str = "SVP_ENGINEERING_AI_PLATFORM",
    section_id: str | None = None,
    selected_fact_ids: list[str] | None = None,
    repo_root: Path | None = None,
    db_path: Path | None = None,
) -> dict[str, Any]:
    """Attach SQLite context receipt to an existing section graph binding shim document.

    Fails closed: a missing or stale projection raises ``C03GraphProjectionUnavailableError``
    naming the section, never a DEGRADED context a lane would draft from. A live run checks the
    projection before drafting (``c03_graph_projection_fault`` in the pre-drafting plan check), so
    this raises only when the projection breaks after that check.
    """
    sec = section_id or str(c03_doc.get("section_id") or "executive_summary")
    try:
        bundle = assemble_c03_graph_sqlite_context(
            role_family_key=role_family_key,
            section_id=sec,
            selected_fact_ids=list(selected_fact_ids or []),
            repo_root=repo_root,
            db_path=db_path,
        )
        receipt_path = write_c03_graph_sqlite_context_receipt(bundle, repo_root=repo_root)
        out = dict(c03_doc)
        out["c03_sqlite_attach_status"] = "ATTACHED"
        out["c03_sqlite_context_status"] = "ATTACHED"
        out["c03_sqlite_attach_reason"] = "sqlite_context_bound"
        out["c03_sqlite_db_path"] = bundle["sqlite_db_path"]
        out["c03_sqlite_graph_version"] = bundle["receipt"]["graph_version"]
        out["c03_sqlite_graph_hash"] = bundle["receipt"]["graph_hash"]
        out["c03_sqlite_context_receipt_path"] = str(
            receipt_path.relative_to(repo_root or _repo_root())
            if receipt_path.is_relative_to(repo_root or _repo_root())
            else receipt_path
        )
        out["c03_sqlite_proof_classification"] = PROOF_CLASSIFICATION
        out["c03_sqlite_context_summary"] = {
            "pillar_count": len(bundle["context"]["pillars"]),
            "skill_count": len(bundle["context"]["skills"]),
            "bridge_edge_count": len(bundle["context"]["bridge_edges"]),
            "fact_link_count": len(bundle["context"]["fact_links"]),
            "excluded_node_count": len(bundle["context"]["excluded_nodes"]),
            "partner_architecture_candidate_count": int(
                bundle["context"].get("partner_architecture_candidate_count") or 0
            ),
        }
        return out
    except (C03GraphProjectionUnavailableError, OSError, ValueError) as exc:
        raise C03GraphProjectionUnavailableError(
            f"{sec}: the C0.3 skills graph SQLite context cannot be attached ({type(exc).__name__}: {exc}); "
            "no lane drafts without it. Rebuild the projection (python -m apps_rg graph materialize) or start "
            "a new run, whose PRE_RUN step rebuilds it."
        ) from exc


__all__ = [
    "GRAPH_PROJECTION_MISSING_GATE_ID",
    "GRAPH_PROJECTION_STALE_GATE_ID",
    "PROOF_CLASSIFICATION",
    "c03_graph_projection_fault",
    "assemble_c03_graph_sqlite_context",
    "ensure_c03_graph_sqlite",
    "enrich_c03_bound_with_sqlite_context",
    "query_partner_architecture_competency_candidates",
    "require_c03_graph_sqlite",
    "write_c03_graph_sqlite_context_receipt",
]
