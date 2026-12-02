"""W4.3 — product hybrid C0.2 read (dense+sparse+metadata) for section evidence room."""

from __future__ import annotations

from dataclasses import replace
import hashlib
from pathlib import Path
from infrastructure.candidate_evidence.qrels_runtime_loader import (
    compute_live_grounding_score,
    load_active_qrels_runtime_profile,
    should_abstain_for_grounding,
)
from infrastructure.config.env_loader import get_env_str
from typing import Any

from apps_rg.runtime.spine_contracts import EvidenceItem

from apps_rg.runtime.c0.c02_hybrid_receipt_truth import (
    build_product_hybrid_truth_receipt,
    bm25_available_from_sparse_refs,
    failure_reason_for_hybrid_miss,
)
from apps_rg.runtime.c0.c0_section_authority import AUTHORITY_CLASS_SPINE_ENRICHMENT

PRODUCT_HYBRID_REASON = "product_hybrid_bounded_section_retrieval"
NOT_REQUIRED_REASON = "product_hybrid_not_required"

# G5 (plan apps-rg-e2e-gap-remediation-7e2d9c): every C0.2 hard block must tell the
# operator how to recover, not just that proof is absent. doctor diagnoses prerequisites;
# bootstrap (W3) rebuilds the fact_vectors collection from tracked graph/proof-pool sources.
_C0_REMEDIATION_HINT = (
    "Remediation: run `python -m apps_rg doctor --strict` to diagnose prerequisites "
    "(.env keys, fact_vectors presence, embedding model/dim), then "
    "`python -m apps_rg bootstrap fact-vectors --strict` to (re)build the fact_vectors "
    "collection. Plan: apps-rg-e2e-gap-remediation-7e2d9c (G5/G6/G7)."
)


def product_hybrid_retrieval_required(section_id: str) -> bool:
    """True when this section lane must run bounded hybrid read (fail-closed on product)."""
    from apps_rg.runtime.c0_mandatory_policy import apps_rg_c0_dense_sparse_mandatory
    from apps_rg.runtime.c0.section_authority_profile import c0_section_authority_profile
    from apps_rg.runtime.product_output_policy import product_fail_closed_runtime

    if not product_fail_closed_runtime() or not apps_rg_c0_dense_sparse_mandatory():
        return False
    authority = c0_section_authority_profile(section_id)
    if not authority.product_hybrid_allowed or not authority.direct_vector_proof:
        return False
    from apps_rg.runtime.bindings.c0_binding import SectionRetrievalProfile

    profile = SectionRetrievalProfile()
    if not profile.enabled:
        return False
    return profile.get_section_config(section_id) is not None


def normalize_section_app_payload(app_payload: dict[str, Any]) -> dict[str, Any]:
    """Map flat CLI ``jd_text`` into ``jd_payload.*`` paths used by retrieval profile."""
    out = dict(app_payload)
    jd_text = str(
        out.get("jd_text") or out.get("job_description_text") or ""
    ).strip()
    jd_payload = dict(out.get("jd_payload") or {})
    if jd_text and not str(jd_payload.get("jd_text") or "").strip():
        jd_payload["jd_text"] = jd_text
    tc = str(out.get("target_company") or "").strip()
    if tc and not jd_payload.get("target_company"):
        jd_payload["target_company"] = tc
    tr = str(out.get("target_role") or out.get("target_title") or "").strip()
    if tr and not jd_payload.get("target_role"):
        jd_payload["target_role"] = tr
    if jd_payload:
        out["jd_payload"] = jd_payload
    return out


def _mark_hybrid_enrichment_item(item: EvidenceItem) -> EvidenceItem:
    return replace(
        item,
        authority_class=AUTHORITY_CLASS_SPINE_ENRICHMENT,
        source_owner_or_authority="product_hybrid_retrieval_non_authoritative",
    )


def _extract_c02_query_text(payload: dict[str, Any], section_id: str) -> str:
    jd = payload.get("jd_payload") or {}
    parts = [
        str(jd.get("target_role") or payload.get("target_role") or ""),
        str(jd.get("jd_text") or payload.get("jd_text") or ""),
        section_id,
    ]
    return " ".join(p.strip() for p in parts if p and p.strip())


def _score_single_c02_item(
    it: EvidenceItem,
    d_rk: int,
    l_rk: int,
    w_dense_eff: float,
    w_lex_eff: float,
    k_val: int,
    apply_replace: bool,
) -> tuple[dict[str, Any], float, EvidenceItem]:
    d_sc = float(getattr(it, "dense_score", 0.0) or 0.0)
    b_sc = float(getattr(it, "bm25_score", 0.0) or 0.0)
    b_norm = (b_sc / (1.0 + b_sc)) if b_sc > 1.0 else max(0.0, b_sc)
    cand_map = {
        "dense_score": d_sc,
        "bm25_score": b_sc,
        "dense_rank": d_rk if d_sc > 0.0 else None,
        "bm25_rank": l_rk if b_sc > 0.0 else None,
    }
    rrf_sc = (
        (w_dense_eff / (k_val + d_rk) if d_sc > 0.0 else 0.0)
        + (w_lex_eff / (k_val + l_rk) if b_sc > 0.0 else 0.0)
    )
    cal_conf = round(0.65 * (w_dense_eff * max(0.0, d_sc) + w_lex_eff * b_norm) + 0.35 * (k_val * rrf_sc), 6)
    out_it = replace(it, confidence_score=cal_conf) if apply_replace else it
    return cand_map, cal_conf, out_it


def _apply_qrels_calibration_to_c02_items(
    items: list[EvidenceItem],
    *,
    section_id: str,
    payload: dict[str, Any],
    bundle_path: str | Path | None = None,
) -> tuple[list[EvidenceItem], bool, float, dict[str, Any]]:
    """Re-rank bounded C0.2 items and evaluate `tau_abstain` under active QRELS runtime profile."""
    profile = load_active_qrels_runtime_profile(
        bundle_path=bundle_path or payload.get("qrels_bundle_path"),
        surface="resume_graph_engine",
    )
    w = profile.weights_for_query(
        _extract_c02_query_text(payload, section_id),
        surface="resume_graph_engine",
    )
    meta = {
        "qrels_profile_source": profile.source,
        "qrels_bundle_sha256": profile.bundle_sha256,
        "active_qrels_weights": dict(w),
        "tau_abstain": profile.tau_abstain,
    }
    if not items:
        return [], False, 0.0, meta

    dense_sorted = sorted(range(len(items)), key=lambda i: (-float(getattr(items[i], "dense_score", 0.0) or 0.0), i))
    lex_sorted = sorted(range(len(items)), key=lambda i: (-float(getattr(items[i], "bm25_score", 0.0) or 0.0), i))
    d_rank = {idx: rk for rk, idx in enumerate(dense_sorted, start=1)}
    l_rank = {idx: rk for rk, idx in enumerate(lex_sorted, start=1)}
    k_val = max(1, int(profile.rrf_k))
    is_sealed = profile.source == "sealed_bundle_v2"
    w_dense_eff = float(w.get("dense", 0.25)) + 0.5 * float(w.get("colbert", 0.10))
    w_lex_eff = float(w.get("bm25", 0.45)) + float(w.get("sparse", 0.20)) + 0.5 * float(w.get("colbert", 0.10))

    cand_maps: list[dict[str, Any]] = []
    scored_indices: list[tuple[float, int, EvidenceItem]] = []
    for idx, it in enumerate(items):
        c_map, cal_conf, out_it = _score_single_c02_item(
            it, d_rank[idx], l_rank[idx], w_dense_eff, w_lex_eff, k_val, is_sealed
        )
        cand_maps.append(c_map)
        scored_indices.append((cal_conf, idx, out_it))

    grounding_score = compute_live_grounding_score(cand_maps, w, rrf_k=k_val)
    if should_abstain_for_grounding(grounding_score, profile.tau_abstain):
        return [], True, grounding_score, meta
    if is_sealed:
        scored_indices.sort(key=lambda t: (-t[0], t[1]))
        return [t[2] for t in scored_indices], False, grounding_score, meta
    return list(items), False, grounding_score, meta


def _lane_status_from_refs(
    *,
    dense_completed: bool,
    sparse_refs: list[str],
    metadata_completed: bool,
) -> dict[str, str]:
    sparse_lane = "not_run"
    if sparse_refs:
        if any("UNAVAILABLE" in ref for ref in sparse_refs):
            sparse_lane = "failed_BLOCKED"
        elif any("NOT_APPLICABLE" in ref for ref in sparse_refs):
            sparse_lane = "not_run"
        else:
            sparse_lane = "completed"
    return {
        "dense": "completed" if dense_completed else "not_run",
        "sparse": sparse_lane,
        "metadata": "completed" if metadata_completed else "not_run",
    }


def _retrieval_mode_from_lanes(lanes: dict[str, str]) -> str:
    completed = [k for k, v in lanes.items() if v == "completed"]
    if len(completed) >= 2:
        return "ledger_plus_hybrid_retrieval"
    if completed == ["dense"]:
        return "ledger_plus_dense_only_profile"
    if completed == ["sparse"]:
        return "ledger_plus_sparse_only_profile"
    if completed == ["metadata"]:
        return "ledger_plus_metadata_exact_only_profile"
    return "C0_RETRIEVAL_LANE_SKIPPED"


def _enforce_mandatory_lanes(
    *,
    section_id: str,
    lanes: dict[str, str],
    sparse_refs: list[str],
) -> None:
    from apps_rg.runtime.bindings.c0_binding import C0EvidenceGapError, SectionRetrievalProfile
    from apps_rg.runtime.c0_mandatory_policy import apps_rg_c0_dense_sparse_mandatory
    from apps_rg.runtime.product_output_policy import product_fail_closed_runtime

    if not product_fail_closed_runtime() or not apps_rg_c0_dense_sparse_mandatory():
        return
    profile = SectionRetrievalProfile()
    section_cfg = profile.get_section_config(section_id)
    if section_cfg is None:
        return
    if lanes.get("dense") != "completed":
        raise C0EvidenceGapError(
            f"C0.2 product hybrid dense lane required for {section_id!r} but did not complete "
            f"(lane_status={lanes}). Likely cause: fact_vectors collection empty/under-populated "
            f"for this section, the section metadata filter removed all candidates, or an "
            f"embedding-function/dimension mismatch. " + _C0_REMEDIATION_HINT
        )
    sparse_cfg = profile.section_sparse_config(section_cfg)
    if sparse_cfg.get("sparse_enabled"):
        if any("UNAVAILABLE" in ref for ref in sparse_refs):
            raise C0EvidenceGapError(
                f"C0.2 product hybrid sparse lane required for {section_id!r} but BM25 unavailable: "
                + ",".join(sparse_refs[:3])
            )
        if lanes.get("sparse") != "completed":
            raise C0EvidenceGapError(
                f"C0.2 product hybrid sparse lane required for {section_id!r} but did not complete "
                f"(lane_status={lanes}). Likely cause: BM25/sparse index missing or empty for this "
                f"section. " + _C0_REMEDIATION_HINT
            )


def _open_c02_fact_vectors_collection(chroma_path: str, section_id: str) -> Any:
    from apps_rg.runtime.bindings.c0_binding import C0EvidenceGapError
    from apps_rg.runtime.c0.c0_perf_sync_helpers import get_or_open_verified_collection
    from apps_rg.runtime.c0.chroma_persistent_client import ensure_apps_rg_chroma_client
    from apps_rg.runtime.chroma_precomputed_collection import (
        assert_collection_embedding_parity,
        get_precomputed_embeddings_collection_for_query,
    )

    try:
        return get_or_open_verified_collection(
            chroma_path=chroma_path,
            collection_name="fact_vectors",
            ensure_client_fn=ensure_apps_rg_chroma_client,
            open_collection_fn=get_precomputed_embeddings_collection_for_query,
            assert_parity_fn=assert_collection_embedding_parity,
        )
    except RuntimeError as exc:
        if "C0.2 embedding parity violation" in str(exc):
            raise C0EvidenceGapError(f"C0.2 product hybrid dense lane for {section_id!r}: {exc}") from exc
        raise C0EvidenceGapError(
            f"C0.2 product hybrid dense lane required for {section_id!r} but "
            f"fact_vectors collection is unavailable at {chroma_path!r}: {exc}. "
            + _C0_REMEDIATION_HINT
        ) from exc
    except Exception as exc:  # guardian: allow-broad-exception -- Chroma collection error taxonomy varies by version
        raise C0EvidenceGapError(
            f"C0.2 product hybrid dense lane required for {section_id!r} but "
            f"fact_vectors collection is unavailable at {chroma_path!r}: {exc}. "
            + _C0_REMEDIATION_HINT
        ) from exc


def _not_required_c02_result(section_id: str) -> dict[str, Any]:
    lanes = {"dense": "not_run", "sparse": "not_run", "metadata": "not_run"}
    return {
        "required": False,
        "abstained": False,
        "enrichment_items": [],
        "c02_vector_query": build_product_hybrid_truth_receipt(
            section_id=section_id,
            product_hybrid_required=False,
            product_hybrid_attempted=False,
            dense_attempted=False,
            sparse_attempted=False,
            bm25_available=True,
            failure_reason=NOT_REQUIRED_REASON,
            lanes=lanes,
            retrieval_mode="ledger_graph_primary_only",
        ),
        "c0_metrics_patch": {},
    }


def _assemble_c02_hybrid_response(
    *,
    section_id: str,
    chroma_path: str,
    dense_completed: bool,
    lanes: dict[str, str],
    sparse_refs_list: list[str],
    status: str,
    calibrated_extra: list[EvidenceItem],
    abstained: bool,
    grounding_score: float,
    qrels_meta: dict[str, Any],
    query_vec_ref: str,
    metadata_filter_ref: str,
) -> dict[str, Any]:
    retrieval_mode = "abstained_below_tau_abstain" if abstained else _retrieval_mode_from_lanes(lanes)
    enrichment = [_mark_hybrid_enrichment_item(it) for it in calibrated_extra]
    dense_refs = [f"dense:fact_vectors:{chroma_path}"] if dense_completed else []
    bm25_ok = bm25_available_from_sparse_refs(sparse_refs_list, sparse_lane=str(lanes.get("sparse") or "not_run"))
    base_r = PRODUCT_HYBRID_REASON if dense_completed else "product_hybrid_dense_lane_incomplete"
    fail_reason = (
        "qrels_tau_abstain_threshold_not_met"
        if abstained
        else failure_reason_for_hybrid_miss(
            product_hybrid_required=True,
            product_hybrid_attempted=True,
            lanes=lanes,
            sparse_refs=sparse_refs_list,
            base_reason=base_r,
        )
    )
    return {
        "required": True,
        "abstained": abstained,
        "grounding_score": grounding_score,
        "tau_abstain": qrels_meta["tau_abstain"],
        "enrichment_items": enrichment,
        "c02_vector_query": build_product_hybrid_truth_receipt(
            section_id=section_id,
            product_hybrid_required=True,
            product_hybrid_attempted=True,
            dense_attempted=dense_completed,
            sparse_attempted=lanes.get("sparse") in ("completed", "failed_BLOCKED"),
            bm25_available=bm25_ok,
            failure_reason=fail_reason,
            lanes=lanes,
            retrieval_mode=retrieval_mode,
            hybrid_enrichment_item_count=len(enrichment),
            dense_search_refs=dense_refs,
            sparse_search_refs=sparse_refs_list,
            status="ABSTAINED" if abstained else status,
        ),
        "c0_metrics_patch": {
            "dense_search_refs": dense_refs,
            "sparse_search_refs": sparse_refs_list,
            "chroma_dense_lane_completed": dense_completed,
            "query_vec_ref": query_vec_ref if dense_completed else "",
            "metadata_filter_ref": metadata_filter_ref if dense_completed else "",
            "metadata_filter_refs": [metadata_filter_ref] if dense_completed else [],
            "qrels_abstained": abstained,
            "qrels_grounding_score": grounding_score,
            **qrels_meta,
        },
    }


def perform_product_hybrid_retrieval(
    *,
    section_id: str,
    app_payload: dict[str, Any],
    evidence_digest: str,
    timestamp_iso: str,
    chromadb_path: str | None = None,
    calibration_bundle_path: str | Path | None = None,
) -> dict[str, Any]:
    """Run bounded hybrid read for one section; return enrichment items + vector query receipt."""
    if not product_hybrid_retrieval_required(section_id):
        return _not_required_c02_result(section_id)

    from apps_rg.runtime.bindings.c0_binding import (
        C0_METADATA_FILTER_REF,
        C0EvidenceGapError,
        C0_QUERY_VEC_REF_BGE,
        _perform_bounded_section_retrieval,
    )
    from apps_rg.runtime.embedding_settings import (
        apply_apps_rg_embedding_env_guards,
        resolve_apps_rg_embedding_settings,
    )

    chroma_path = (chromadb_path or get_env_str("CHROMA_PERSIST_DIR", "") or "").strip()
    if not chroma_path:
        raise C0EvidenceGapError(f"C0.2 product hybrid mandatory for {section_id!r}: CHROMA_PERSIST_DIR required")

    apply_apps_rg_embedding_env_guards(chroma_persist_dir=chroma_path)
    emb = resolve_apps_rg_embedding_settings(chroma_persist_dir=chroma_path)
    if emb.route_result == "FAIL_CLOSED":
        raise C0EvidenceGapError(emb.decisive_reason)

    payload = normalize_section_app_payload(app_payload)
    fv_col = _open_c02_fact_vectors_collection(chroma_path, section_id)
    extra, _verdicts, status, sparse_refs, _scores, _traces = _perform_bounded_section_retrieval(
        chroma_path,
        payload,
        evidence_digest,
        timestamp_iso,
        chroma_collection=fv_col,
        section_id_filter=section_id,
    )
    if status == "PASS" and not extra:
        raise C0EvidenceGapError(
            f"C0.2 dense lane for {section_id!r} reported PASS with zero selected evidence — "
            f"PASS-but-empty is invalid. " + _C0_REMEDIATION_HINT
        )
    dense_completed = status == "PASS" and bool(extra)
    sparse_refs_list = list(sparse_refs)
    lanes = _lane_status_from_refs(
        dense_completed=dense_completed,
        sparse_refs=sparse_refs_list,
        metadata_completed=dense_completed,
    )
    _enforce_mandatory_lanes(section_id=section_id, lanes=lanes, sparse_refs=sparse_refs_list)

    calibrated_extra, abstained, grounding_score, qrels_meta = _apply_qrels_calibration_to_c02_items(
        extra, section_id=section_id, payload=payload, bundle_path=calibration_bundle_path
    )
    return _assemble_c02_hybrid_response(
        section_id=section_id,
        chroma_path=chroma_path,
        dense_completed=dense_completed,
        lanes=lanes,
        sparse_refs_list=sparse_refs_list,
        status=status,
        calibrated_extra=calibrated_extra,
        abstained=abstained,
        grounding_score=grounding_score,
        qrels_meta=qrels_meta,
        query_vec_ref=C0_QUERY_VEC_REF_BGE,
        metadata_filter_ref=C0_METADATA_FILTER_REF,
    )


def provisional_digest_from_atoms(atoms: list[dict[str, Any]]) -> str:
    parts = sorted(
        f"{a.get('fact_id')}:{hashlib.sha256(str(a.get('text_to_embed') or '').encode()).hexdigest()[:16]}"
        for a in atoms
        if a.get("fact_id")
    )
    return hashlib.sha256("|".join(parts).encode()).hexdigest()[:32]


__all__ = [
    "normalize_section_app_payload",
    "perform_product_hybrid_retrieval",
    "product_hybrid_retrieval_required",
    "provisional_digest_from_atoms",
]
