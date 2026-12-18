"""JD relevance signals for C0.3 allocation candidates.

Computed once per whole-resume allocation from the role and JD text, before candidate pools are
ranked and trimmed:

* Retrieval relevance (every section): the quad-graph hybrid retriever ranks semantic units for the
  role + JD query. Each retrieved unit is mapped to its root node through ``semantic_unit`` first
  (a ``skill_evidence_cluster:<hash>`` unit maps to its skill id), and the score is attached to the
  candidate rows whose ``skill_id`` is that root as ``embedding_similarity``.
* Requirement coverage (competencies, and the executive summary's gap-fill claim): see
  ``jd_requirement_coverage``. Each section is scored against its own skill pool.
* Meaning neighbors (competencies): the skills of the pool whose own evidence wording means the
  same thing (``competency_term_slots.competency_meaning_texts`` and
  ``competency_meaning_neighbors``), embedded by the same model. The solver keeps one Skills term
  per close-meaning pair; the receipt is recorded under ``competencies_meaning_neighbors`` in the
  requirement coverage receipt.

The embedding model runs exactly when the resolved embedding settings say so: embeddings enabled
and the local BGE-M3 model resolved (``resolve_apps_rg_embedding_settings``). When the settings
require embeddings, a model that cannot load, stored vectors from a different model, a dense channel
that did not run, or a failed retrieval stops the allocation with the reason. Otherwise the fallback
and its reason are recorded in the receipts; nothing is skipped silently.
"""

from __future__ import annotations

import hashlib
import logging
import sqlite3
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Mapping, Sequence

from apps_rg.runtime.c0.allocation.contracts_and_validation import ResumeGraphAllocationError
from apps_rg.runtime.c0.allocation.jd_requirement_coverage import (
    JdRequirementExtraction,
    annotate_requirement_rows,
    assign_requirement_coverage,
    extract_jd_requirement_lines,
    load_skill_own_texts,
    requirement_coverage_receipt,
)

_LOGGER = logging.getLogger(__name__)

# Model, file and runtime failures that the embedding path can raise (torch, transformers, sqlite
# file access, the BGE contract error). Anything else is a programming error and propagates.
_EMBEDDING_FAILURES: tuple[type[BaseException], ...] = (OSError, RuntimeError, ImportError, ValueError)

# Sections whose candidate rows carry JD requirement coverage. The plan-level receipt describes the
# competencies pool; the executive summary's pool is recorded under its own key.
_COVERAGE_SECTIONS: tuple[str, ...] = ("competencies", "executive_summary")

RETRIEVAL_TOP_K = 120
RETRIEVAL_UNION_LIMIT = 200


def retrieval_query_text(*, target_role: str, jd_text: str) -> str:
    """The retrieval query: the role title and the whole job description.

    Every line of the JD can name a requirement, so none is cut: a fixed prefix dropped the end of
    longer JDs (their tools, platforms and nice-to-haves) from retrieval.
    """
    return f"{str(target_role or '').strip()} {str(jd_text or '').strip()}".strip()

LineEncoder = Callable[[Sequence[str], str], tuple[str, list[list[float]]]]


@dataclass(frozen=True)
class AllocationEmbeddingRoute:
    """What the resolved embedding settings allow for this allocation."""

    model_enabled: bool
    required: bool
    model_path: str
    reason: str
    settings_route: str

    def as_receipt(self) -> dict[str, Any]:
        return {
            "model_enabled_by_settings": self.model_enabled,
            "embedding_required": self.required,
            "settings_route": self.settings_route,
            "settings_reason": self.reason,
        }


def resolve_allocation_embedding_route(settings: Any = None) -> AllocationEmbeddingRoute:
    """Read the embedding settings; settings that already fail closed stop the allocation."""
    from apps_rg.runtime.embedding_settings import resolve_apps_rg_embedding_settings

    resolved = settings if settings is not None else resolve_apps_rg_embedding_settings()
    if str(resolved.route_result) == "FAIL_CLOSED":
        raise ResumeGraphAllocationError(
            "embedding settings fail closed: " + str(resolved.decisive_reason),
            receipt={
                "schema_version": "resume_graph_allocation_failure_v1",
                "unsatisfied_constraints": ["embedding_settings_fail_closed"],
                "reason": str(resolved.decisive_reason),
            },
        )
    enabled = bool(resolved.embeddings_enabled and resolved.embedding_model_resolved and resolved.embedding_model_path)
    if enabled:
        reason = str(resolved.decisive_reason)
    elif not resolved.embeddings_enabled:
        reason = "embeddings disabled by settings"
    else:
        reason = "embedding model not resolved: " + str(resolved.decisive_reason)
    return AllocationEmbeddingRoute(
        model_enabled=enabled,
        required=bool(resolved.embedding_required),
        model_path=str(resolved.embedding_model_path or ""),
        reason=reason,
        settings_route=str(resolved.route_result),
    )


def _require_or_record(route: AllocationEmbeddingRoute, reason: str, constraint: str) -> str:
    """Fail closed when the settings require embeddings; otherwise hand back the reason to record."""
    if route.required:
        raise ResumeGraphAllocationError(
            "embeddings are required but " + reason,
            receipt={
                "schema_version": "resume_graph_allocation_failure_v1",
                "unsatisfied_constraints": [constraint],
                "reason": reason,
            },
        )
    _LOGGER.warning("allocation embedding fallback (%s): %s", constraint, reason)
    return reason


def _live_model_tag(model_path: str) -> str:
    from apps_rg.runtime.bge_multi_head import compute_fast_bge_m3_model_tag, resolve_local_bge_m3_model_dir

    model_dir = resolve_local_bge_m3_model_dir(model_path or None)
    if model_dir is None:
        raise FileNotFoundError(f"local BGE-M3 directory not found at {model_path!r}")
    return compute_fast_bge_m3_model_tag(model_dir)


def _stored_manifest_tags(conn: sqlite3.Connection) -> frozenset[str]:
    return frozenset(
        str(row[0] or "") for row in conn.execute("SELECT DISTINCT model_manifest_sha FROM unit_vectors").fetchall()
    )


def _live_model_provenance(model_path: str, tag: str) -> dict[str, Any]:
    """The BGE folder used and a hash of its weight bytes (the vector tag reads only their sizes)."""
    from apps_rg.runtime.bge_multi_head import compute_bge_m3_weights_sha256, resolve_local_bge_m3_model_dir

    model_dir = resolve_local_bge_m3_model_dir(model_path or None)
    return {
        "bge_m3_model_dir": str(model_dir or ""),
        "bge_m3_model_manifest_tag": tag,
        "bge_m3_weights_sha256": compute_bge_m3_weights_sha256(model_dir) if model_dir is not None else "",
    }


def _encode_lines_bge_m3(texts: Sequence[str], model_path: str) -> tuple[str, list[list[float]]]:
    from apps_rg.runtime.bge_multi_head import encode_texts_bge_m3_dense

    return encode_texts_bge_m3_dense(list(texts), model_path=model_path or None, batch_size=16)


def _run_quad_retrieval(
    conn: sqlite3.Connection,
    graph_db: Path,
    query_text: str,
    *,
    use_live_bge: bool,
) -> dict[str, Any]:
    from apps_rg.runtime.quad_graph_retriever import QuadGraphHybridRetriever

    return QuadGraphHybridRetriever(conn, db_path=str(graph_db)).retrieve(
        query_text,
        top_k=RETRIEVAL_TOP_K,
        union_limit=RETRIEVAL_UNION_LIMIT,
        include_graph_signals=True,
        use_live_bge=use_live_bge,
    )


def skill_scores_from_retrieval(
    results: Sequence[Mapping[str, Any]],
    unit_to_root: Mapping[str, str],
) -> dict[str, float]:
    """Best retrieval score per root node; every unit is mapped to its root before anything else."""
    scores: dict[str, float] = {}
    for item in results:
        record_id = str(item.get("record_id") or "")
        root_id = str(unit_to_root.get(record_id) or record_id)
        if not root_id:
            continue
        score = float(item.get("final_score") or 0.0)
        if score > scores.get(root_id, float("-inf")):
            scores[root_id] = score
    return scores


def attach_skill_relevance(
    candidate_sets: Mapping[str, Sequence[Mapping[str, Any]]],
    root_scores: Mapping[str, float],
) -> tuple[dict[str, list[dict[str, Any]]], dict[str, int]]:
    """Attach max-normalized retrieval relevance to rows by ``skill_id``; count the rows scored."""
    candidate_skills = {
        str(row.get("skill_id") or "") for rows in candidate_sets.values() for row in rows if row.get("skill_id")
    }
    scored = {skill: float(root_scores[skill]) for skill in candidate_skills if skill in root_scores}
    top = max(scored.values(), default=0.0)
    out: dict[str, list[dict[str, Any]]] = {}
    rows_total = 0
    rows_scored = 0
    for slot_id, rows in candidate_sets.items():
        updated: list[dict[str, Any]] = []
        for raw in rows:
            row = dict(raw)
            rows_total += 1
            skill = str(row.get("skill_id") or "")
            if skill in scored and top > 0.0:
                row["embedding_similarity"] = round(scored[skill] / top, 9)
                rows_scored += 1
            updated.append(row)
        out[slot_id] = updated
    return out, {
        "candidate_skill_count": len(candidate_skills),
        "scored_skill_count": len(scored),
        "rows_total": rows_total,
        "rows_scored": rows_scored,
    }


@dataclass
class _ModelState:
    usable: bool
    reason: str
    tag: str = ""


def _check_model(conn: sqlite3.Connection, route: AllocationEmbeddingRoute) -> _ModelState:
    if not route.model_enabled:
        return _ModelState(False, route.reason)
    try:
        tag = _live_model_tag(route.model_path)
    except _EMBEDDING_FAILURES as exc:
        return _ModelState(False, _require_or_record(route, f"the model is unavailable ({type(exc).__name__}: {exc})", "embedding_model_available"))
    stored = _stored_manifest_tags(conn)
    if stored != {tag}:
        reason = f"stored unit vectors come from {sorted(stored)} but the live model is {tag}"
        return _ModelState(False, _require_or_record(route, reason, "embedding_model_matches_stored_vectors"))
    return _ModelState(True, "", tag)


def _retrieval_relevance(
    conn: sqlite3.Connection,
    graph_db: Path,
    query_text: str,
    candidate_sets: dict[str, list[dict[str, Any]]],
    route: AllocationEmbeddingRoute,
    model: _ModelState,
) -> tuple[dict[str, list[dict[str, Any]]], dict[str, Any]]:
    failures: list[str] = [] if model.usable else [model.reason]
    result: dict[str, Any] | None = None
    use_model = False
    # With the model allowed, a failed neural retrieval is retried keyword-only (BM25 + graph) so
    # relevance still reaches the rows; the failure is recorded, or stops the run when required.
    for attempt_with_model in ([True, False] if model.usable else [False]):
        try:
            result = _run_quad_retrieval(conn, graph_db, query_text, use_live_bge=attempt_with_model)
        except _EMBEDDING_FAILURES as exc:
            mode = "with" if attempt_with_model else "without"
            reason = f"retrieval {mode} the embedding model failed ({type(exc).__name__}: {exc})"
            failures.append(_require_or_record(route, reason, "embedding_retrieval_executed"))
            if attempt_with_model:
                model.usable, model.reason = False, reason
            continue
        use_model = attempt_with_model
        break
    fallback_reason = "; ".join(reason for reason in failures if reason)
    if result is None:
        return candidate_sets, {
            "executed": False,
            "source": "quad_graph_hybrid_retriever_live",
            "fallback_reason": fallback_reason,
        }
    if use_model and not result.get("dense_executed"):
        reason = "the dense retrieval channel did not run"
        fallback_reason = _require_or_record(route, reason, "embedding_dense_channel_executed")
    unit_to_root = {
        str(unit_id): str(root_id)
        for unit_id, root_id in conn.execute("SELECT unit_id, root_node_id FROM semantic_unit").fetchall()
        if unit_id and root_id
    }
    results = list(result.get("results") or [])
    scores = skill_scores_from_retrieval(results, unit_to_root)
    annotated, counts = attach_skill_relevance(candidate_sets, scores)
    receipt: dict[str, Any] = {
        "executed": True,
        "source": "quad_graph_hybrid_retriever_live",
        "model_requested": use_model,
        "fallback_reason": fallback_reason,
        "result_count": len(results),
        "root_mapped_result_count": sum(1 for item in results if str(item.get("record_id") or "") in unit_to_root),
        **counts,
        "abstained": bool(result.get("abstained")),
        "active_weights": dict(result.get("active_weights") or {}),
        "dense_executed": bool(result.get("dense_executed")),
        "sparse_executed": bool(result.get("sparse_executed")),
        "bm25_executed": bool(result.get("bm25_executed")),
        "colbert_executed": bool(result.get("colbert_executed")),
    }
    return annotated, receipt


def _section_skill_pool(
    candidate_sets: Mapping[str, Sequence[Mapping[str, Any]]],
    slot_sections: Mapping[str, str],
    section_id: str,
) -> list[str]:
    return sorted(
        {
            str(row.get("skill_id") or "")
            for slot_id, rows in candidate_sets.items()
            if slot_sections.get(slot_id) == section_id
            for row in rows
            if row.get("skill_id")
        }
    )


def _requirement_coverage(
    conn: sqlite3.Connection,
    candidate_sets: dict[str, list[dict[str, Any]]],
    slot_sections: Mapping[str, str],
    extraction: JdRequirementExtraction,
    route: AllocationEmbeddingRoute,
    model: _ModelState,
    encode_lines: LineEncoder,
) -> tuple[dict[str, list[dict[str, Any]]], dict[str, Any], str]:
    """Requirement coverage per section; the JD's lines and the pools' skill wording are embedded once.

    Each skill is scored on its own wording (``load_skill_own_texts``), encoded in the same call as
    the requirement lines. Returns the annotated candidate sets, the plan-level receipt (the
    competencies pool) with the executive summary's receipt under ``executive_summary``, and the
    reason the encoding failed (empty when it ran cleanly or never ran), so the competencies meaning
    check does not call a model that just failed.
    """
    pools = {section: _section_skill_pool(candidate_sets, slot_sections, section) for section in _COVERAGE_SECTIONS}
    receipts: dict[str, dict[str, Any]] = {}

    def _unavailable(section: str, status: str, reason: str) -> None:
        receipts[section] = requirement_coverage_receipt(
            status=status, reason=reason, extraction=extraction, pool_skill_ids=pools[section]
        )

    ready: dict[str, dict[str, str]] = {}
    for section in _COVERAGE_SECTIONS:
        if not extraction.lines:
            _unavailable(section, "no_requirement_lines", "the JD has no requirement lines")
        elif not pools[section]:
            _unavailable(section, f"no_{section}_candidates", f"no {section} candidate rows")
        elif not model.usable:
            _unavailable(section, "unavailable", model.reason)
        else:
            texts = load_skill_own_texts(conn, pools[section])
            if not texts:
                reason = f"no skill wording for the {section} pool"
                _unavailable(section, "unavailable", _require_or_record(route, reason, "skill_vectors_available"))
            else:
                ready[section] = texts
    annotated = candidate_sets
    failure = ""
    if ready:
        line_texts = [line.text for line in extraction.lines]
        skill_ids = sorted({skill for texts in ready.values() for skill in texts})
        skill_texts = {skill: text for texts in ready.values() for skill, text in texts.items()}
        vectors: list[list[float]] = []
        try:
            tag, vectors = encode_lines([*line_texts, *(skill_texts[skill] for skill in skill_ids)], route.model_path)
        except _EMBEDDING_FAILURES as exc:
            failure = _require_or_record(
                route,
                f"requirement lines could not be embedded ({type(exc).__name__}: {exc})",
                "requirement_lines_embedded",
            )
        else:
            if tag != model.tag:
                failure = _require_or_record(
                    route,
                    f"requirement lines were embedded by {tag} but the live model is {model.tag}",
                    "embedding_model_matches_stored_vectors",
                )
            elif len(vectors) != len(line_texts) + len(skill_ids):
                failure = _require_or_record(
                    route,
                    f"the encoder returned {len(vectors)} vectors for {len(line_texts) + len(skill_ids)} texts",
                    "requirement_lines_embedded",
                )
        line_vectors = vectors[: len(line_texts)]
        skill_vectors = dict(zip(skill_ids, vectors[len(line_texts) :]))
        for section, texts in ready.items():
            if failure:
                _unavailable(section, "unavailable", failure)
                continue
            coverage = assign_requirement_coverage(
                extraction.lines, line_vectors, {skill: skill_vectors[skill] for skill in texts}
            )
            annotated = annotate_requirement_rows(annotated, slot_sections, coverage, section_id=section)
            receipts[section] = requirement_coverage_receipt(
                status="active",
                reason="",
                extraction=extraction,
                coverage=coverage,
                model_manifest_tag=model.tag,
                pool_skill_ids=pools[section],
                skills_without_vectors=[skill for skill in pools[section] if skill not in texts],
            )
    receipt = dict(receipts["competencies"])
    receipt["executive_summary"] = receipts["executive_summary"]
    return annotated, receipt, failure


def _meaning_unavailable_receipt(reason: str) -> dict[str, Any]:
    from apps_rg.runtime.sections.competency_term_slots import (
        COMPETENCY_MEANING_SCHEMA_VERSION,
        COMPETENCY_MEANING_SIMILARITY,
        COMPETENCY_MEANING_SIMILARITY_FLOOR,
    )

    return {
        "schema_version": COMPETENCY_MEANING_SCHEMA_VERSION,
        "similarity": COMPETENCY_MEANING_SIMILARITY,
        "similarity_floor": COMPETENCY_MEANING_SIMILARITY_FLOOR,
        "status": "unavailable",
        "reason": reason,
        "close_pairs": [],
    }


def _competencies_meaning_neighbors(
    candidate_sets: dict[str, list[dict[str, Any]]],
    slot_sections: Mapping[str, str],
    route: AllocationEmbeddingRoute,
    model: _ModelState,
    encode_lines: LineEncoder,
    coverage_failure: str,
) -> tuple[dict[str, list[dict[str, Any]]], dict[str, Any]]:
    """Mark the competencies skills whose own evidence wording means the same thing (see
    ``competency_term_slots.COMPETENCY_MEANING_SIMILARITY_FLOOR``).

    The wording is each skill's row ``skill_text`` (what the writer table shows for the skill) less
    the segments other skills of the pool also carry (``competency_meaning_texts``), embedded in one
    call by the live model. When the model is off or an encoding fails (here, or in the coverage
    call, which is not retried), rows stay unannotated and the receipt records why; required
    embeddings stop the allocation instead.
    """
    from apps_rg.runtime.sections.competency_term_slots import (
        COMPETENCY_MEANING_SCHEMA_VERSION,
        COMPETENCY_MEANING_SIMILARITY,
        COMPETENCY_MEANING_SIMILARITY_FLOOR,
        annotate_competency_meaning_neighbors,
        competency_meaning_neighbors,
        competency_meaning_texts,
    )

    pool = _section_skill_pool(candidate_sets, slot_sections, "competencies")
    receipt: dict[str, Any] = {
        "schema_version": COMPETENCY_MEANING_SCHEMA_VERSION,
        "similarity": COMPETENCY_MEANING_SIMILARITY,
        "similarity_floor": COMPETENCY_MEANING_SIMILARITY_FLOOR,
        "pool_skill_count": len(pool),
    }

    def _unavailable(status: str, reason: str) -> tuple[dict[str, list[dict[str, Any]]], dict[str, Any]]:
        receipt.update(status=status, reason=reason, close_pairs=[])
        return candidate_sets, receipt

    if not pool:
        return _unavailable("no_competencies_candidates", "no competencies candidate rows")
    if not model.usable:
        return _unavailable("unavailable", model.reason)
    if coverage_failure:
        return _unavailable("unavailable", coverage_failure)
    wording: dict[str, str] = {}
    for slot_id, rows in candidate_sets.items():
        if slot_sections.get(slot_id) != "competencies":
            continue
        for row in rows:
            skill = str(row.get("skill_id") or "")
            text = str(row.get("skill_text") or row.get("skill_label") or "").strip()
            if skill and text and skill not in wording:
                wording[skill] = text
    texts, dropped = competency_meaning_texts(wording)
    if not texts:
        return _unavailable(
            "unavailable",
            _require_or_record(route, "no skill wording on the competencies rows", "competencies_meaning_embedded"),
        )
    skills = sorted(texts)
    try:
        tag, vectors = encode_lines([texts[skill] for skill in skills], route.model_path)
    except _EMBEDDING_FAILURES as exc:
        reason = f"competencies skill wording could not be embedded ({type(exc).__name__}: {exc})"
        return _unavailable("unavailable", _require_or_record(route, reason, "competencies_meaning_embedded"))
    if tag != model.tag:
        reason = f"competencies skill wording was embedded by {tag} but the live model is {model.tag}"
        return _unavailable("unavailable", _require_or_record(route, reason, "embedding_model_matches_stored_vectors"))
    if len(vectors) != len(skills):
        reason = f"the encoder returned {len(vectors)} vectors for {len(skills)} texts"
        return _unavailable("unavailable", _require_or_record(route, reason, "competencies_meaning_embedded"))
    neighbors, pairs = competency_meaning_neighbors(dict(zip(skills, vectors)))
    annotated = annotate_competency_meaning_neighbors(candidate_sets, slot_sections, neighbors)
    receipt.update(
        status="active",
        reason="",
        model_manifest_tag=model.tag,
        embedded_skill_count=len(skills),
        shared_segments_left_out=dropped,
        skills_without_wording=[skill for skill in pool if skill not in texts],
        close_pairs=pairs,
    )
    return annotated, receipt


def annotate_jd_relevance(
    *,
    candidate_sets: Mapping[str, Sequence[Mapping[str, Any]]],
    slot_specs: Sequence[Mapping[str, Any]],
    repo_root: Path,
    target_role: str,
    jd_text: str,
    run_live_retrieval: bool,
    settings: Any = None,
    encode_lines: LineEncoder | None = None,
) -> tuple[dict[str, list[dict[str, Any]]], dict[str, Any], dict[str, Any]]:
    """Annotate candidate rows with retrieval relevance and JD requirement coverage.

    Returns ``(candidate_sets, quad_retrieval_receipt, jd_requirement_coverage_receipt)``. Neither
    receipt carries wall-clock time, so the sealed allocation plan stays deterministic.
    """
    from apps_rg.fact_inventory.skills_graph.storage import default_graph_sqlite_path

    started = time.perf_counter()
    route = resolve_allocation_embedding_route(settings)
    sets = {str(slot_id): [dict(row) for row in rows] for slot_id, rows in candidate_sets.items()}
    slot_sections = {str(spec.get("slot_id") or ""): str(spec.get("section_id") or "") for spec in slot_specs}
    extraction = extract_jd_requirement_lines(jd_text)
    query_text = retrieval_query_text(target_role=target_role, jd_text=jd_text)
    query_fields = {
        "query_char_count": len(query_text),
        "query_sha256": hashlib.sha256(query_text.encode("utf-8")).hexdigest() if query_text else "",
    }
    quad_receipt: dict[str, Any] = {
        "executed": False,
        "source": (
            "external_override"
            if not run_live_retrieval
            else ("quad_graph_hybrid_retriever_live" if query_text else "unavailable")
        ),
    }
    graph_db = default_graph_sqlite_path(repo_root)
    if not graph_db.is_file():
        reason = f"graph sqlite not found at {graph_db}"
        if route.model_enabled:
            _require_or_record(route, reason, "graph_sqlite_available")
        quad_receipt["fallback_reason"] = reason
        quad_receipt.update(route.as_receipt())
        quad_receipt.update(query_fields)
        coverage_receipt = requirement_coverage_receipt(status="unavailable", reason=reason, extraction=extraction)
        coverage_receipt["executive_summary"] = requirement_coverage_receipt(
            status="unavailable", reason=reason, extraction=extraction
        )
        coverage_receipt["competencies_meaning_neighbors"] = _meaning_unavailable_receipt(reason)
        coverage_receipt.update(route.as_receipt())
        return sets, quad_receipt, coverage_receipt
    conn = sqlite3.connect(f"file:{graph_db.resolve().as_posix()}?mode=ro", uri=True, timeout=10.0)
    try:
        conn.execute("PRAGMA query_only=ON")
        model = _check_model(conn, route)
        if run_live_retrieval and query_text:
            sets, quad_receipt = _retrieval_relevance(conn, graph_db, query_text, sets, route, model)
        encoder = encode_lines or _encode_lines_bge_m3
        sets, coverage_receipt, coverage_failure = _requirement_coverage(
            conn, sets, slot_sections, extraction, route, model, encoder
        )
        sets, meaning_receipt = _competencies_meaning_neighbors(
            sets, slot_sections, route, model, encoder, coverage_failure
        )
        coverage_receipt["competencies_meaning_neighbors"] = meaning_receipt
    finally:
        conn.close()
    quad_receipt.update(route.as_receipt())
    quad_receipt.update(query_fields)
    if model.usable:
        quad_receipt.update(_live_model_provenance(route.model_path, model.tag))
    coverage_receipt.update(route.as_receipt())
    _LOGGER.info(
        "allocation JD relevance: model=%s dense=%s rows_scored=%s coverage=%s lines=%s in %.2fs",
        model.usable,
        quad_receipt.get("dense_executed"),
        quad_receipt.get("rows_scored"),
        coverage_receipt.get("status"),
        coverage_receipt.get("line_count"),
        time.perf_counter() - started,
    )
    return sets, quad_receipt, coverage_receipt


__all__ = [
    "AllocationEmbeddingRoute",
    "annotate_jd_relevance",
    "attach_skill_relevance",
    "resolve_allocation_embedding_route",
    "retrieval_query_text",
    "skill_scores_from_retrieval",
]
