"""Retrieval caching, top-k capping, and frozen-allocation helpers for C0 runtime."""
from __future__ import annotations

from collections import Counter
import hashlib
from pathlib import Path
import threading
from typing import Any, Mapping, Sequence

_COLLECTION_SCAN_LOCK = threading.Lock()
_COLLECTION_SCAN_CACHE: dict[tuple[str, int], dict[str, Any]] = {}
_YAML_PROFILE_LOCK = threading.Lock()
_YAML_PROFILE_CACHE: dict[tuple[str, int, int], dict[str, Any]] = {}
_VERIFIED_COLLECTION_LOCK = threading.Lock()
_VERIFIED_COLLECTION_CACHE: dict[tuple[str, str, int], Any] = {}
_QUERY_VECTOR_LOCK = threading.Lock()
_QUERY_VECTOR_CACHE: dict[tuple[str, str], list[float]] = {}
_QUERY_VECTOR_INFLIGHT: dict[tuple[str, str], threading.Event] = {}
_MAX_QUERY_VECTOR_CACHE = 512
_BOUNDED_SECTION_RETRIEVAL_LOCK = threading.Lock()
_BOUNDED_SECTION_RETRIEVAL_CACHE: dict[tuple[str, int, str, str], tuple[Any, ...]] = {}
_BOUNDED_SECTION_RETRIEVAL_INFLIGHT: dict[tuple[str, int, str, str], threading.Event] = {}
_MAX_BOUNDED_SECTION_RETRIEVAL_CACHE = 128

_SECTION_EMBEDDING_TOP_K_CAPS: dict[str, int] = {
    "executive_summary": 96,
    "headline": 96,
    "competencies": 160,
}


def resolve_effective_section_id_filter(
    section_id_filter: str | None,
    section_profile: Any,
) -> str | None:
    if not section_id_filter:
        return None
    resolved_sid = section_profile.resolve_section_id(section_id_filter)
    known_sids = {str(s.get("section_id") or "") for s in section_profile.get_sections()}
    if section_id_filter in known_sids or resolved_sid in known_sids:
        return section_id_filter
    return None


def get_or_scan_fact_vectors_collection(
    *,
    chroma_path: str,
    collection: Any,
    count: int,
    limit: int,
    metadata_counter_fn: Any,
) -> dict[str, Any]:
    cache_key = (str(Path(chroma_path).resolve()), count)
    with _COLLECTION_SCAN_LOCK:
        cached_scan = _COLLECTION_SCAN_CACHE.get(cache_key)
        if cached_scan is not None:
            return cached_scan
        metadata = getattr(collection, "metadata", None)
        collection_metadata = dict(metadata) if isinstance(metadata, dict) else {}
        rows = collection.get(limit=limit, include=["metadatas"]) if limit else {"metadatas": []}
        metas = [m for m in (rows.get("metadatas") or []) if isinstance(m, dict)]
        source_id_counts: Counter[str] = Counter()
        for meta in metas:
            sid = str(meta.get("source_document_id") or meta.get("candidate_fact_id") or "").strip()
            if sid:
                source_id_counts[sid] += 1
        cached_scan = {
            "collection_metadata": collection_metadata,
            "metas": metas,
            "source_id_counts": dict(sorted(source_id_counts.items())),
            "model_counts": metadata_counter_fn(metas, "embedding_model_id", fallback_key="embedding_model"),
            "dim_counts": metadata_counter_fn(metas, "embedding_dim", fallback_key="embedding_dimension"),
            "source_class_counts": metadata_counter_fn(metas, "source_class"),
            "tier_counts": metadata_counter_fn(metas, "tier"),
        }
        _COLLECTION_SCAN_CACHE[cache_key] = cached_scan
        return cached_scan


def load_cached_yaml_profile(profile_path: Path) -> dict[str, Any]:
    resolved = profile_path.resolve()
    stat = resolved.stat()
    key = (str(resolved), int(stat.st_mtime_ns), int(stat.st_size))
    with _YAML_PROFILE_LOCK:
        cached = _YAML_PROFILE_CACHE.get(key)
        if cached is not None:
            return cached
    import yaml

    loaded = yaml.safe_load(resolved.read_text(encoding="utf-8")) or {}
    data = dict(loaded) if isinstance(loaded, dict) else {}
    with _YAML_PROFILE_LOCK:
        _YAML_PROFILE_CACHE[key] = data
    return data


def get_or_open_verified_collection(
    *,
    chroma_path: str,
    collection_name: str,
    ensure_client_fn: Any,
    open_collection_fn: Any,
    assert_parity_fn: Any,
) -> Any:
    resolved_dir = str(Path(chroma_path).resolve())
    client = ensure_client_fn(resolved_dir)
    key = (resolved_dir, str(collection_name), id(client))
    with _VERIFIED_COLLECTION_LOCK:
        cached = _VERIFIED_COLLECTION_CACHE.get(key)
        if cached is not None:
            return cached
        collection = open_collection_fn(client, collection_name)
        assert_parity_fn(collection)
        _VERIFIED_COLLECTION_CACHE[key] = collection
        return collection


def encode_queries_with_shared_cache(
    *,
    embedding_runtime: Any,
    queries: Sequence[str],
    batch_size_fn: Any,
    workload_id: str = "c02_section_queries",
) -> list[list[float]]:
    if not queries:
        return []
    runtime_key = str(getattr(embedding_runtime, "key", None) or id(embedding_runtime))
    results: list[list[float] | None] = [None] * len(queries)
    to_compute: dict[tuple[str, str], tuple[str, list[int], threading.Event]] = {}
    wait_events: list[tuple[int, tuple[str, str], threading.Event]] = []

    with _QUERY_VECTOR_LOCK:
        for idx, query in enumerate(queries):
            q_text = str(query)
            q_hash = hashlib.sha256(q_text.encode("utf-8")).hexdigest()
            ckey = (runtime_key, q_hash)
            cached = _QUERY_VECTOR_CACHE.get(ckey)
            if cached is not None:
                results[idx] = list(cached)
            elif ckey in to_compute:
                to_compute[ckey][1].append(idx)
            elif ckey in _QUERY_VECTOR_INFLIGHT:
                wait_events.append((idx, ckey, _QUERY_VECTOR_INFLIGHT[ckey]))
            else:
                ev = threading.Event()
                _QUERY_VECTOR_INFLIGHT[ckey] = ev
                to_compute[ckey] = (q_text, [idx], ev)

    if to_compute:
        ordered_keys = list(to_compute.keys())
        texts = [to_compute[k][0] for k in ordered_keys]
        try:
            bsize = batch_size_fn(workload_id, len(texts))
            computed_vecs = embedding_runtime.encode(texts, batch_size=bsize)
            if len(computed_vecs) != len(texts):
                raise RuntimeError("C0.2 section-query embedding cardinality changed")
            with _QUERY_VECTOR_LOCK:
                if len(_QUERY_VECTOR_CACHE) + len(computed_vecs) > _MAX_QUERY_VECTOR_CACHE:
                    _QUERY_VECTOR_CACHE.clear()
                for ckey, vec in zip(ordered_keys, computed_vecs, strict=True):
                    vec_copy = [float(x) for x in vec]
                    _QUERY_VECTOR_CACHE[ckey] = vec_copy
                    for slot_idx in to_compute[ckey][1]:
                        results[slot_idx] = list(vec_copy)
        finally:
            with _QUERY_VECTOR_LOCK:
                for ckey in ordered_keys:
                    ev = _QUERY_VECTOR_INFLIGHT.pop(ckey, None)
                    if ev is not None:
                        ev.set()

    for idx, ckey, ev in wait_events:
        ev.wait(timeout=30.0)
        with _QUERY_VECTOR_LOCK:
            cached = _QUERY_VECTOR_CACHE.get(ckey)
        if cached is not None:
            results[idx] = list(cached)
        else:
            q_text = str(queries[idx])
            bsize = batch_size_fn(workload_id, 1)
            vec = embedding_runtime.encode([q_text], batch_size=bsize)[0]
            results[idx] = [float(x) for x in vec]

    return [vec if vec is not None else [] for vec in results]


def c06_bindings_changed(
    initial_bindings: Sequence[Mapping[str, Any]],
    refined_c03: Mapping[str, Any],
    c06_receipt: Mapping[str, Any],
) -> bool:
    """Return True only when C0.6 attempted, passed, and changed C0.3 bindings."""
    if not (c06_receipt.get("attempted") and c06_receipt.get("pass")):
        return False
    refined_bindings = list(refined_c03.get("bindings") or [])
    return list(initial_bindings) != refined_bindings


def reset_c0_shared_retrieval_caches_for_tests() -> None:
    with _COLLECTION_SCAN_LOCK:
        _COLLECTION_SCAN_CACHE.clear()
    with _YAML_PROFILE_LOCK:
        _YAML_PROFILE_CACHE.clear()
    with _VERIFIED_COLLECTION_LOCK:
        _VERIFIED_COLLECTION_CACHE.clear()
    with _QUERY_VECTOR_LOCK:
        _QUERY_VECTOR_CACHE.clear()
        _QUERY_VECTOR_INFLIGHT.clear()
    with _BOUNDED_SECTION_RETRIEVAL_LOCK:
        _BOUNDED_SECTION_RETRIEVAL_CACHE.clear()
        _BOUNDED_SECTION_RETRIEVAL_INFLIGHT.clear()


def get_or_compute_bounded_section_retrieval(
    *,
    chroma_path: str,
    collection_count: int,
    section_id_filter: str | None,
    app_payload: Mapping[str, Any],
    evidence_digest: str,
    timestamp_iso: str,
    compute_fn: Any,
) -> tuple[list[Any], list[Any], str, list[str], list[tuple[str, float]], list[Any]]:
    """Single-flight bounded section retrieval cache keyed by chroma count + section + targeting payload."""
    import copy
    import dataclasses
    import json

    resolved_dir = str(Path(chroma_path).resolve())
    payload_sig = hashlib.sha256(
        json.dumps(
            {
                "jd_text": app_payload.get("jd_text") or app_payload.get("job_description_text") or "",
                "target_role": app_payload.get("target_role") or app_payload.get("target_title") or "",
                "target_company": app_payload.get("target_company") or "",
                "briefing": app_payload.get("briefing") or app_payload.get("manual_brief") or "",
                "section_id": app_payload.get("section_id") or "",
                "role_family": app_payload.get("role_family") or "",
                "seniority_level": app_payload.get("seniority_level") or "",
            },
            sort_keys=True,
            default=str,
        ).encode("utf-8")
    ).hexdigest()
    key = (resolved_dir, int(collection_count), str(section_id_filter or ""), payload_sig)

    def _restamp(cached_tuple: tuple[Any, ...]) -> tuple[list[Any], list[Any], str, list[str], list[tuple[str, float]], list[Any]]:
        items_raw, verdicts_raw, status, sparse_refs, score_prof, traces_raw = cached_tuple
        items = [
            dataclasses.replace(it, retrieval_timestamp=timestamp_iso)
            if dataclasses.is_dataclass(it) and hasattr(it, "retrieval_timestamp")
            else copy.deepcopy(it)
            for it in items_raw
        ]
        verdicts = [
            dataclasses.replace(v, evaluated_at=timestamp_iso, evidence_digest=evidence_digest)
            if dataclasses.is_dataclass(v) and hasattr(v, "evaluated_at") and hasattr(v, "evidence_digest")
            else copy.deepcopy(v)
            for v in verdicts_raw
        ]
        traces = [
            dataclasses.replace(tr, evaluated_at=timestamp_iso)
            if dataclasses.is_dataclass(tr) and hasattr(tr, "evaluated_at")
            else copy.deepcopy(tr)
            for tr in traces_raw
        ]
        return items, verdicts, str(status), list(sparse_refs), list(score_prof), traces

    wait_ev: threading.Event | None = None
    own_ev: threading.Event | None = None
    with _BOUNDED_SECTION_RETRIEVAL_LOCK:
        hit = _BOUNDED_SECTION_RETRIEVAL_CACHE.get(key)
        if hit is not None:
            return _restamp(hit)
        inflight = _BOUNDED_SECTION_RETRIEVAL_INFLIGHT.get(key)
        if inflight is not None:
            wait_ev = inflight
        else:
            own_ev = threading.Event()
            _BOUNDED_SECTION_RETRIEVAL_INFLIGHT[key] = own_ev

    if wait_ev is not None:
        wait_ev.wait(timeout=30.0)
        with _BOUNDED_SECTION_RETRIEVAL_LOCK:
            hit = _BOUNDED_SECTION_RETRIEVAL_CACHE.get(key)
        if hit is not None:
            return _restamp(hit)
        return compute_fn()

    try:
        computed = compute_fn()
        with _BOUNDED_SECTION_RETRIEVAL_LOCK:
            if len(_BOUNDED_SECTION_RETRIEVAL_CACHE) >= _MAX_BOUNDED_SECTION_RETRIEVAL_CACHE:
                _BOUNDED_SECTION_RETRIEVAL_CACHE.clear()
            _BOUNDED_SECTION_RETRIEVAL_CACHE[key] = computed
        return computed
    finally:
        with _BOUNDED_SECTION_RETRIEVAL_LOCK:
            ev = _BOUNDED_SECTION_RETRIEVAL_INFLIGHT.pop(key, None)
            if ev is not None:
                ev.set()


def resolve_section_embedding_top_k(authority_section_id: str, assertion_count: int) -> int:
    count = int(assertion_count)
    return min(count, _SECTION_EMBEDDING_TOP_K_CAPS.get(authority_section_id, count))


def compute_distinct_root_sections(
    slots: list[Any],
    eligible_by_slot: dict[str, list[dict[str, Any]]],
) -> set[str]:
    slot_counts_by_section = Counter(slot.section_id for slot in slots)
    distinct_root_sections: set[str] = set()
    for sec_id, sec_slot_count in slot_counts_by_section.items():
        if sec_id.endswith("_bullets") or sec_id in {"executive_summary", "headline"}:
            sec_roots = {
                str(r.get("root_id") or "")
                for s in slots
                if s.section_id == sec_id
                for r in eligible_by_slot.get(s.slot_id, ())
                if str(r.get("root_id") or "")
            }
            if len(sec_roots) >= sec_slot_count:
                distinct_root_sections.add(sec_id)
    return distinct_root_sections


def slot_priority_tier(slot: Any) -> int:
    if slot.section_id == "executive_summary":
        return 0
    if slot.section_id == "headline":
        return 1
    if slot.required_root_id:
        return 2
    if slot.section_id.endswith("_bullets"):
        return 3 if slot.metric_required else 4
    return 5


def compute_career_band_filter(
    *,
    section_id: str,
    sec_plan: dict[str, Any],
    grouped_section_buckets: dict[str, dict[str, list[dict[str, Any]]]],
) -> tuple[dict[str, float], dict[str, float], bool, set[str]]:
    employer_root_weights = {str(k): float(v) for k, v in dict(sec_plan.get("employer_root_weights") or {}).items()}
    employer_weights = {
        str(k): float(v) for k, v in dict(((sec_plan.get("graph_weight_profile") or {}).get("employer_weights")) or {}).items()
    }
    mandate_route = sec_plan.get("mandate_route") if isinstance(sec_plan.get("mandate_route"), dict) else {}
    track_weights = mandate_route.get("track_weights") if isinstance(mandate_route.get("track_weights"), dict) else {}
    actuarial_weight = float(track_weights.get("track_actuarial_risk_derivatives") or 0.0)
    is_shared_top_section = section_id in {"executive_summary", "headline", "competencies"}
    # Adaptive three-era band: never lock out Track 1 (early_career/ey/insurtech) on domain-relevant
    # mandates or in shared top sections where three-era positioning is required.
    min_band_weight = 0.45 if actuarial_weight >= 0.20 else 0.50
    primary_secondary_roots = {
        r_id
        for r_id, bkt in grouped_section_buckets.items()
        for r_row in bkt["root"]
        if r_row.get("authority_pass") is True
        and (
            float(employer_root_weights.get(r_id, employer_weights.get(str(r_row.get("employer_lane") or ""), 1.0))) >= min_band_weight
            or (is_shared_top_section and str(r_row.get("employer_lane") or "") in {"slalom", "unify"})
            or (
                is_shared_top_section
                and actuarial_weight >= 0.25
                and str(r_row.get("employer_lane") or "") in {"early_career", "ey", "insurtech"}
            )
        )
    }
    if section_id == "executive_summary":
        for r_id, bkt in grouped_section_buckets.items():
            if any(
                r_row.get("authority_pass") is True
                and float(employer_root_weights.get(r_id, employer_weights.get(str(r_row.get("employer_lane") or ""), 1.0))) >= min_band_weight
                for r_row in bkt["root"]
            ) and any(m_row.get("authority_pass") is True for m_row in bkt.get("metric_outcome", ())):
                primary_secondary_roots.add(r_id)
    enforce_career_band = is_shared_top_section and len(primary_secondary_roots) >= 3
    return employer_root_weights, employer_weights, enforce_career_band, primary_secondary_roots


_ARCHETYPE_ROOT_BOOSTS: dict[str, tuple[tuple[str, ...], dict[str, float]]] = {
    "cloud_arch": (
        ("cloud architecture", "microservices", "event-driven", "kafka", "devsecops", "lakehouse", "databricks", "distributed systems", "aws", "gcp", "google cloud", "architected", "scaled"),
        {
            "reb_slalom_ecosystem_accelerators": 1.8, "reb_slalom_governed_runtime_scaling": 1.7, "reb_slalom_visual_asset_intelligence": 1.6, "reb_slalom_engineering_practice_leadership": 1.5,
            "reb_unify_distributed_ecosystem_engineering": 1.8, "reb_unify_dependency_graph_accelerator": 1.7, "reb_unify_hyperscaler_joint_solution_architecture": 1.6, "reb_unify_production_adoption_lifecycle": 1.5,
            "reb_unify_runtime_reliability_governance": 1.4, "reb_unify_platform_commercialization_leadership": 1.3, "reb_ibm_aws_modernization_architecture": 1.8, "reb_ibm_cognitive_business_decision_support": 1.7,
            "reb_ibm_devsecops_release_resilience": 1.6, "reb_ibm_offering_accelerator_management": 1.5, "reb_ibm_aws_alliance_partner_cosell_gtm": 1.4, "reb_insurtech_aws_cloud_economics": 1.7, "reb_insurtech_public_vs_private_cloud_strategy": 1.6,
            "reb_early_career_stochastic_capital_hpc": 1.5,
        },
    ),
    "ai_ml_platform": (
        ("agentic", "graphrag", "multi-agent", "llm", "mcp", "control plane", "copilot", "bitemporal", "vertex ai", "model armor", "anthropic", "claude", "openai", "codex", "engineered", "automated"),
        {
            "reb_slalom_bitemporal_graphrag_uwg": 2.1, "reb_slalom_bi_temporal_knowledge_graph_hybrid_retrieval": 1.9, "reb_slalom_autonomous_agentic_sdlc_mcp": 1.9, "reb_slalom_live_copilot_acoustic_airgap": 1.8,
            "reb_slalom_dialectical_decision_bayesian_hitl": 1.7, "reb_slalom_ecosystem_accelerators": 1.6, "reb_unify_agentic_platform_architecture": 1.9, "reb_unify_runtime_reliability_governance": 1.8,
            "reb_unify_regulated_enterprise_ai_governance": 1.7, "reb_unify_production_adoption_lifecycle": 1.6, "reb_unify_enterprise_adoption_revenue": 1.75, "reb_unify_platform_commercialization_leadership": 1.65,
            "reb_unify_partner_channel_cosell": 1.7, "reb_unify_hyperscaler_joint_solution_architecture": 1.6, "reb_ibm_nlp_ml_decision_support": 1.8, "reb_ibm_data_modeling_bi_decision_support": 1.7,
            "reb_ibm_presales_solution_engineering": 1.6, "reb_ibm_revenue_sales_target_execution": 1.4, "reb_insurtech_insurance_data_bi_decisioning": 1.7,
            "reb_early_career_stochastic_capital_hpc": 1.5,
        },
    ),
    "ai_partnerships_gtm": (
        ("partner", "alliance", "co-sell", "cosell", "ecosystem", "hyperscaler", "gsi", "channel", "aws", "gcp", "google cloud", "vertex ai", "model armor", "anthropic", "claude", "openai", "codex", "commercialized", "directed"),
        {
            "reb_slalom_ecosystem_accelerators": 2.1, "reb_slalom_nextgen_ai_solutions": 1.8, "reb_slalom_agentic_client_delivery": 1.7, "reb_slalom_governed_runtime_scaling": 1.6,
            "reb_unify_partner_channel_cosell": 2.1, "reb_unify_hyperscaler_joint_solution_architecture": 2.0, "reb_unify_enterprise_adoption_revenue": 1.9, "reb_unify_platform_commercialization_leadership": 1.8,
            "reb_unify_agentic_platform_architecture": 1.7, "reb_ibm_aws_alliance_partner_cosell_gtm": 2.4, "reb_ibm_offering_accelerator_management": 2.2, "reb_ibm_presales_solution_engineering": 2.1,
            "reb_ibm_customer_success_value_realization": 2.0, "reb_ibm_revenue_sales_target_execution": 2.1,
        },
    ),
    "insurance_domain": (
        ("insurance", "brokerage", "underwriting", "claims", "guidewire", "policy", "carrier", "modernization", "governance", "regulatory", "actuarial", "fsa", "reserving", "solvency", "aws"),
        {
            "reb_insurtech_aws_guidewire_core_modernization": 2.1, "reb_insurtech_regulated_aws_control_implementation": 2.0, "reb_insurtech_aws_migration_execution": 1.9,
            "reb_insurtech_insurance_data_bi_decisioning": 1.9, "reb_insurtech_aws_shared_responsibility_operating_model": 1.7,
            "reb_early_career_actuarial_pricing_reserving": 2.2, "reb_early_career_stochastic_capital_hpc": 1.9, "reb_early_career_derivatives_greeks_hedging": 1.8,
            "reb_early_career_credentials_quantitative_pedigree": 2.0,
            "reb_unify_regulated_enterprise_ai_governance": 2.2, "reb_unify_agentic_platform_architecture": 1.9, "reb_unify_distributed_ecosystem_engineering": 1.7,
            "reb_ey_insurance_core_modernization": 2.1, "reb_ey_capital_optimization_solvency": 2.0, "reb_ey_erm_risk_governance": 1.8,
            "reb_ibm_aws_modernization_architecture": 1.8, "reb_ibm_data_modeling_bi_decision_support": 1.7,
        },
    ),
    "insurance_agentic_ai": (
        ("insurance", "insurer", "underwriting", "claims", "actuarial", "fsa", "reserving", "policy", "agentic", "llm", "guidewire", "solvency", "capital", "pricing", "hpc"),
        {
            "reb_early_career_actuarial_pricing_reserving": 2.4, "reb_early_career_stochastic_capital_hpc": 2.1, "reb_early_career_derivatives_greeks_hedging": 1.9,
            "reb_early_career_credentials_quantitative_pedigree": 2.2,
            "reb_insurtech_aws_guidewire_core_modernization": 2.2, "reb_insurtech_regulated_aws_control_implementation": 2.1, "reb_insurtech_insurance_data_bi_decisioning": 2.0,
            "reb_ey_insurance_core_modernization": 2.1, "reb_ey_capital_optimization_solvency": 2.0, "reb_ey_erm_risk_governance": 1.8,
            "reb_slalom_agentic_client_delivery": 2.1, "reb_slalom_governed_runtime_scaling": 2.0, "reb_slalom_engineering_practice_leadership": 1.9,
            "reb_unify_regulated_enterprise_ai_governance": 2.2, "reb_unify_agentic_platform_architecture": 2.0, "reb_unify_production_adoption_lifecycle": 1.9, "reb_unify_runtime_reliability_governance": 1.85, "reb_unify_platform_commercialization_leadership": 1.9,
            "reb_ibm_cognitive_business_decision_support": 2.0, "reb_ibm_aws_modernization_architecture": 1.95, "reb_ibm_nlp_ml_decision_support": 1.85, "reb_ibm_devsecops_release_resilience": 1.8,
        },
    ),
    "banking_model_risk_ai": (
        ("sr 11-7", "bcbs 239", "model risk", "mrm", "erm", "banking", "solvency", "derivatives", "stress testing", "governance", "audit", "regulatory", "capital", "greeks"),
        {
            "reb_ey_erm_risk_governance": 2.4, "reb_ey_capital_optimization_solvency": 2.2, "reb_early_career_derivatives_greeks_hedging": 2.2,
            "reb_early_career_actuarial_pricing_reserving": 2.0, "reb_early_career_stochastic_capital_hpc": 1.9,
            "reb_unify_regulated_enterprise_ai_governance": 2.4, "reb_unify_runtime_reliability_governance": 2.1, "reb_unify_agentic_platform_architecture": 1.9,
            "reb_slalom_governed_runtime_scaling": 2.2, "reb_slalom_bitemporal_graphrag_uwg": 2.0, "reb_slalom_dialectical_decision_bayesian_hitl": 1.9,
            "reb_ibm_nlp_ml_decision_support": 2.1, "reb_ibm_cognitive_business_decision_support": 2.0, "reb_ibm_aws_modernization_architecture": 1.7,
            "reb_insurtech_regulated_aws_control_implementation": 1.8,
        },
    ),
    "healthcare_payer_data_ai": (
        ("healthcare", "payer", "biostatistics", "columbia", "claims", "medical loss", "mlr", "clinical", "actuarial", "fsa", "hipaa", "reserving", "analytics", "population health"),
        {
            "reb_early_career_credentials_quantitative_pedigree": 2.6, "reb_early_career_actuarial_pricing_reserving": 2.3, "reb_early_career_stochastic_capital_hpc": 2.0,
            "reb_ey_erm_risk_governance": 2.0, "reb_ey_insurance_core_modernization": 1.9,
            "reb_insurtech_insurance_data_bi_decisioning": 2.1, "reb_insurtech_regulated_aws_control_implementation": 1.9,
            "reb_unify_regulated_enterprise_ai_governance": 2.2, "reb_unify_agentic_platform_architecture": 2.0, "reb_unify_enterprise_adoption_revenue": 1.8,
            "reb_slalom_bitemporal_graphrag_uwg": 2.1, "reb_slalom_governed_runtime_scaling": 2.0, "reb_slalom_engineering_practice_leadership": 1.9,
            "reb_ibm_data_modeling_bi_decision_support": 2.0, "reb_ibm_nlp_ml_decision_support": 1.9,
        },
    ),
    "quant_risk_hpc": (
        ("stochastic", "monte carlo", "hpc", "high-performance", "derivatives", "greeks", "hedge", "actuarial", "biostatistics", "quant", "c++", "pricing", "solvency", "capital"),
        {
            "reb_early_career_stochastic_capital_hpc": 2.6, "reb_early_career_derivatives_greeks_hedging": 2.5,
            "reb_early_career_actuarial_pricing_reserving": 2.3, "reb_early_career_credentials_quantitative_pedigree": 2.2,
            "reb_ey_capital_optimization_solvency": 2.3, "reb_ey_erm_risk_governance": 2.0,
            "reb_unify_distributed_ecosystem_engineering": 2.0, "reb_unify_runtime_reliability_governance": 1.9,
            "reb_slalom_bitemporal_graphrag_uwg": 1.9, "reb_slalom_dialectical_decision_bayesian_hitl": 1.9,
            "reb_ibm_cognitive_business_decision_support": 2.0, "reb_insurtech_aws_cloud_economics": 1.8,
        },
    ),
    "executive_agentic_transformation": (
        ("ebitda", "margin", "operating partner", "portfolio", "p&l", "value creation", "commercial", "transformation", "governance", "advisory", "revenue"),
        {
            "reb_unify_platform_commercialization_leadership": 2.3, "reb_unify_enterprise_adoption_revenue": 2.2, "reb_unify_regulated_enterprise_ai_governance": 2.0,
            "reb_slalom_engineering_practice_leadership": 2.2, "reb_slalom_ecosystem_accelerators": 2.1, "reb_slalom_agentic_client_delivery": 2.0,
            "reb_ey_erm_risk_governance": 2.1, "reb_ey_insurance_core_modernization": 2.0, "reb_ey_capital_optimization_solvency": 1.9,
            "reb_ibm_revenue_sales_target_execution": 2.1, "reb_ibm_aws_alliance_partner_cosell_gtm": 2.0, "reb_ibm_customer_success_value_realization": 1.9,
            "reb_early_career_actuarial_pricing_reserving": 1.8, "reb_insurtech_aws_cloud_economics": 1.9,
        },
    ),
}


# JD mandate theme (canonical requirement id) -> evidence vocabulary in a candidate's own root/skill
# text. Competencies previously ranked purely by proof and per-root boosts, so verified capabilities
# a JD explicitly asked for (explainability, data protection, team development) lost slots to niche
# high-proof skills. The boost only applies when the JD asks for the theme AND the candidate's own
# verified text evidences it, so it can never surface JD-only coverage.
COMPETENCIES_MANDATE_THEME_EVIDENCE: dict[str, tuple[str, ...]] = {
    "model_explainability": ("explainab", "interpretab", "transparen"),
    # Qualified phrases only: a bare "security" also matched "operational security" in fraud analytics
    # and "pipeline security" in DevSecOps tooling, which are not the data-protection theme a JD asks for.
    "data_protection_security": ("data security", "information security", "privacy", "data protection", "pre-egress", "sanitiz", "encrypt", "pii"),
    "team_development_leadership": ("talent", "coach", "mentor", "hiring", "team scaling", "engineering organization", "practice leadership", "scaling ml"),
}
COMPETENCIES_MANDATE_THEME_BOOST = 2.0
# Competencies terms are ranked inside their category; the mandate's career-track weights scale each
# skill so a category is filled from the tracks the role actually asks for. A skill on the mandate's
# heaviest track keeps its score, a zero-weight track keeps COMPETENCIES_TRACK_FACTOR_FLOOR of it, and
# tracks the mandate does not weigh at all stay neutral.
COMPETENCIES_TRACK_FACTOR_FLOOR = 0.5


def competencies_track_factor(sec_plan: Mapping[str, Any] | None, skill_id: str) -> float:
    """Multiplier from the mandate route's track weight for the skill's career track (1.0 if unknown)."""
    from apps_rg.runtime.sections.competency_term_slots import skill_career_track_id

    route = (sec_plan or {}).get("mandate_route")
    weights = route.get("track_weights") if isinstance(route, Mapping) else None
    if not isinstance(weights, Mapping) or not weights:
        return 1.0
    norm = {str(k).strip().lower(): float(v or 0.0) for k, v in weights.items()}
    top = max(norm.values(), default=0.0)
    track = skill_career_track_id(skill_id).strip().lower()
    if top <= 0.0 or not track or track not in norm:
        return 1.0
    share = max(0.0, min(1.0, norm[track] / top))
    return round(COMPETENCIES_TRACK_FACTOR_FLOOR + (1.0 - COMPETENCIES_TRACK_FACTOR_FLOOR) * share, 6)
COMPETENCIES_SKILL_SOURCE_FACT_BONUS = 0.5


def competencies_mandate_theme_ids(sec_plan: Mapping[str, Any] | None, skill_text: str) -> tuple[str, ...]:
    """JD-requested themes that a competencies skill's OWN graph wording evidences.

    Callers pass skill-level text only (skill id, label, graph-authored phrases). Parent
    role-episode prose is excluded so a skill is never credited with a sibling's theme.
    """
    reqs = set((sec_plan or {}).get("canonical_jd_requirement_ids") or ())
    blob = str(skill_text or "").lower().replace("_", " ")
    return tuple(
        sorted(
            theme
            for theme, vocab in COMPETENCIES_MANDATE_THEME_EVIDENCE.items()
            if theme in reqs and any(tok in blob for tok in vocab)
        )
    )


def competencies_skill_text(skill: Mapping[str, Any] | None) -> str:
    """Skill-level text used for competencies theme evidence (never parent root prose)."""
    s = skill or {}
    return " ".join(
        str(x or "") for x in (s.get("candidate_id"), s.get("skill_label"), s.get("skill_text"))
    )


def competencies_mandate_theme_boost(sec_plan: Mapping[str, Any] | None, candidate_text: str) -> float:
    """Alignment boost for a competencies candidate whose own text evidences a JD-requested theme."""
    return COMPETENCIES_MANDATE_THEME_BOOST if competencies_mandate_theme_ids(sec_plan, candidate_text) else 0.0


def compute_candidate_alignment_and_independence(
    *,
    root: dict[str, Any],
    skill: dict[str, Any],
    metric: dict[str, Any] | None,
    root_weight: float,
    citation_refs: list[str],
    skill_sources: list[str],
    sec_plan: Mapping[str, Any] | None = None,
) -> tuple[float, float, float]:
    from apps_rg.runtime.contracts.metric_lexical_primitives import is_quantified_metric_outcome_text

    raw_proof = float(skill.get("proof_strength_raw") or 0.0)
    raw_align = (
        float(root.get("target_alignment_score") or 0.0)
        + float(skill.get("target_alignment_score") or 0.0)
        + float((metric or {}).get("target_alignment_score") or 0.0)
    ) / (3 if metric is not None else 2)
    root_id = str(root.get("root_id") or root.get("candidate_id") or "")
    sec_id = str((sec_plan or {}).get("section_id") or "")
    if sec_id.endswith("_bullets") and metric is not None:
        metric_text = str(metric.get("metric") or "").strip()
        raw_align += 1.2 if is_quantified_metric_outcome_text(metric_text) else 0.15
    profile = str((sec_plan or {}).get("target_role_profile") or "")
    if profile:
        selected_root_set = {str(r) for r in ((sec_plan or {}).get("selected_nodes") or []) if str(r).strip()}
        if root_id in selected_root_set:
            raw_align += 0.45
        root_text = " ".join(
            str(root.get(k) or "")
            for k in ("root_id", "bundle_theme", "claim_text", "claim_scope", "claim_outcome")
        ).lower()
        skill_text = f"{skill.get('candidate_id', '')} {skill.get('skill_label', '')}".lower()
        cand_blob = f"{root_text} {skill_text}"
        _profile_to_arch = {
            "svp_agentic_engineering": "ai_ml_platform",
            "insurance_agentic_ai": "insurance_agentic_ai",
            "ai_partnerships_gtm": "ai_partnerships_gtm",
            "insurance_it_strategy": "insurance_domain",
            "banking_model_risk_ai": "banking_model_risk_ai",
            "healthcare_payer_data_ai": "healthcare_payer_data_ai",
            "quant_risk_hpc": "quant_risk_hpc",
            "executive_agentic_transformation": "executive_agentic_transformation",
        }
        active_arch = _profile_to_arch.get(profile, "cloud_arch")
        triggers, root_boosts = _ARCHETYPE_ROOT_BOOSTS.get(active_arch, ((), {}))
        sec_id = str((sec_plan or {}).get("section_id") or "")
        sec_reqs = set((sec_plan or {}).get("canonical_jd_requirement_ids") or ())
        mandate_route = (sec_plan or {}).get("mandate_route") if isinstance((sec_plan or {}).get("mandate_route"), Mapping) else {}
        is_fde = bool(mandate_route.get("fde_context")) or ("forward_deployed_execution" in sec_reqs)
        # Competencies is bundle-bound and ranked by mandate themes; per-archetype root boosts (tuned
        # for narrative sections) would let favored episodes crowd a category with off-mandate skills.
        if sec_id == "competencies":
            triggers = ()
        elif active_arch == "ai_ml_platform" and is_fde:
            fde_root_boosts = {
                "reb_slalom_engineering_practice_leadership": 3.5, "reb_slalom_agentic_client_delivery": 3.4,
                "reb_slalom_governed_runtime_scaling": 3.3, "reb_slalom_nextgen_ai_solutions": 3.1,
                "reb_slalom_autonomous_agentic_sdlc_mcp": 2.8, "reb_slalom_bitemporal_graphrag_uwg": 2.6,
                "reb_unify_regulated_enterprise_ai_governance": 3.0, "reb_unify_agentic_platform_architecture": 2.9,
                "reb_unify_production_adoption_lifecycle": 2.7, "reb_unify_runtime_reliability_governance": 2.5,
                "reb_ibm_offering_accelerator_management": 2.6, "reb_ibm_aws_modernization_architecture": 2.4,
            }
            if root_id in fde_root_boosts:
                raw_align += fde_root_boosts[root_id]
            fde_sec_roots = {
                "executive_summary": {
                    "reb_slalom_engineering_practice_leadership",
                    "reb_unify_regulated_enterprise_ai_governance",
                    "reb_slalom_nextgen_ai_solutions",
                    "reb_unify_agentic_platform_architecture",
                    "reb_unify_platform_commercialization_leadership",
                },
                "headline": {"reb_slalom_agentic_client_delivery", "reb_unify_agentic_platform_architecture", "reb_unify_regulated_enterprise_ai_governance", "reb_unify_runtime_reliability_governance", "reb_unify_production_adoption_lifecycle"},
                "slalom_bullets": {"reb_slalom_engineering_practice_leadership", "reb_slalom_agentic_client_delivery", "reb_slalom_governed_runtime_scaling", "reb_slalom_autonomous_agentic_sdlc_mcp"},
            }
            if root_id in fde_sec_roots.get(sec_id, ()):
                raw_align += 2.5
        elif root_id in root_boosts:
            raw_align += root_boosts[root_id]
        hit_count = sum(1 for t in triggers if t in cand_blob)
        if hit_count:
            raw_align += hit_count * 0.25
    if sec_id == "competencies":
        raw_align += competencies_mandate_theme_boost(sec_plan, competencies_skill_text(skill))
        # Prefer citing a fact the skill itself declares as its source, so the visible term
        # and its cited fact text describe the same capability.
        skill_fact_refs = {ref for ref in skill_sources if ref.startswith(("fact_", "exp_"))}
        if skill_fact_refs & set(citation_refs):
            raw_align += COMPETENCIES_SKILL_SOURCE_FACT_BONUS
    # Preserve real proof differentiation below 1.0 (no >= 0.85 -> 1.0 clamp), while capping
    # HIGH-verified skills at 1.0 for lexicographic tiering and carrying extra corroboration depth into alignment.
    if raw_proof > 1.0:
        raw_align += min(raw_proof - 1.0, 0.4) * 0.35
        proof_score = 1.0
    else:
        proof_score = round(max(0.0, raw_proof), 6)
    if sec_id == "competencies":
        raw_align *= competencies_track_factor(sec_plan, str(skill.get("candidate_id") or skill.get("skill_id") or ""))
    align_score = round(raw_align * root_weight, 6)
    indep_score = (
        1.0
        if citation_refs and skill_sources
        else round(min(len(set(citation_refs + skill_sources)), 4) / 4, 6)
    )
    return proof_score, align_score, indep_score


def diversify_slot_candidates(rows: list[dict[str, Any]], *, required_root_id: str, section_id: str) -> list[dict[str, Any]]:
    if required_root_id or len(rows) <= 32:
        return rows
    cap = 2 if section_id == "competencies" else (6 if section_id in {"ibm_bullets", "ey_bullets"} else 3)
    kept_indices: list[int] = []
    seen_skills_by_root: dict[str, set[str]] = {}
    seen_metrics_by_root: dict[str, set[str]] = {}
    seen_facts_by_root: dict[str, set[str]] = {}
    seen_metric_facts_by_root: dict[str, set[tuple[str, str]]] = {}
    # Pass 1a: preserve distinct non-empty metric outcomes on distinct (skill, fact) pairs per root.
    for idx, r in enumerate(rows):
        rid = str(r.get("root_id") or "")
        sid = str(r.get("skill_id") or "")
        mid = str(r.get("metric_outcome_id") or "")
        fid = str(r.get("fact_id") or "")
        if not mid:
            continue
        s_set = seen_skills_by_root.setdefault(rid, set())
        m_set = seen_metrics_by_root.setdefault(rid, set())
        f_set = seen_facts_by_root.setdefault(rid, set())
        mf_set = seen_metric_facts_by_root.setdefault(rid, set())
        if len(s_set) < cap and sid not in s_set and mid not in m_set and (not fid or fid not in f_set):
            s_set.add(sid)
            m_set.add(mid)
            if fid:
                f_set.add(fid)
            mf_set.add((mid, fid))
            kept_indices.append(idx)
    kept_set = set(kept_indices)
    # Pass 1b: preserve up to 2 distinct skills for each distinct metric_outcome_id on a root
    # so executive_summary/headline claiming one skill or fingerprint never starves the root's alternative metric.
    seen_skills_by_root_metric: dict[tuple[str, str], set[str]] = {}
    for idx in kept_indices:
        r0 = rows[idx]
        rm_key = (str(r0.get("root_id") or ""), str(r0.get("metric_outcome_id") or ""))
        seen_skills_by_root_metric.setdefault(rm_key, set()).add(str(r0.get("skill_id") or ""))
    for idx, r in enumerate(rows):
        if idx in kept_set:
            continue
        rid = str(r.get("root_id") or "")
        sid = str(r.get("skill_id") or "")
        mid = str(r.get("metric_outcome_id") or "")
        fid = str(r.get("fact_id") or "")
        if not mid:
            continue
        s_set = seen_skills_by_root.setdefault(rid, set())
        m_set = seen_metrics_by_root.setdefault(rid, set())
        f_set = seen_facts_by_root.setdefault(rid, set())
        mf_set = seen_metric_facts_by_root.setdefault(rid, set())
        rm_skills = seen_skills_by_root_metric.setdefault((rid, mid), set())
        if len(rm_skills) < cap and sid not in rm_skills:
            s_set.add(sid)
            m_set.add(mid)
            rm_skills.add(sid)
            if fid:
                f_set.add(fid)
            mf_set.add((mid, fid))
            kept_indices.append(idx)
            kept_set.add(idx)
    # Pass 2: fill remaining per-root skill slots up to cap in original sorted order.
    for idx, r in enumerate(rows):
        if idx in kept_set:
            continue
        rid = str(r.get("root_id") or "")
        sid = str(r.get("skill_id") or "")
        s_set = seen_skills_by_root.setdefault(rid, set())
        if len(s_set) < cap and sid not in s_set:
            s_set.add(sid)
            kept_indices.append(idx)
            kept_set.add(idx)
    # Pass 3: preserve 1 metric-free (mid == "") fallback candidate per root when not already present
    # so a root whose numeric metric fingerprints are already claimed can still be allocated qualitatively.
    no_metric_skills_by_root: dict[str, set[str]] = {}
    for idx in kept_indices:
        r0 = rows[idx]
        if not str(r0.get("metric_outcome_id") or ""):
            no_metric_skills_by_root.setdefault(str(r0.get("root_id") or ""), set()).add(
                str(r0.get("skill_id") or "")
            )
    for idx, r in enumerate(rows):
        if idx in kept_set:
            continue
        if str(r.get("metric_outcome_id") or ""):
            continue
        rid = str(r.get("root_id") or "")
        sid = str(r.get("skill_id") or "")
        nm_set = no_metric_skills_by_root.setdefault(rid, set())
        if len(nm_set) < 2 and sid not in nm_set:
            nm_set.add(sid)
            kept_indices.append(idx)
            kept_set.add(idx)
    kept_indices.sort()
    kept = [rows[idx] for idx in kept_indices]
    if len(kept) >= 12:
        return kept
    overflow = [r for idx, r in enumerate(rows) if idx not in kept_set]
    return kept + overflow


def build_targeting_provenance(
    *,
    target_role: str | None,
    jd_text: str | None,
    briefing_text: str | None,
) -> dict[str, str]:
    return {
        "target_role": str(target_role or "").strip(),
        "jd_sha256": hashlib.sha256(str(jd_text or "").encode("utf-8")).hexdigest() if jd_text else "",
        "briefing_sha256": hashlib.sha256(str(briefing_text or "").encode("utf-8")).hexdigest() if briefing_text else "",
    }


def build_frozen_competencies_proof_payload(
    selected_graph_plan: dict[str, Any],
    *,
    graph_ref: str,
) -> dict[str, Any]:
    return {
        "graph_source": graph_ref,
        "selection_method": str(
            selected_graph_plan.get("selection_method") or "frozen_whole_resume_fact_allocation"
        ),
        "selected_skill_rows": list(selected_graph_plan.get("selected_skills") or []),
        "selected_tracks": list(selected_graph_plan.get("selected_tracks") or []),
        "selected_skill_count_by_track": dict(
            selected_graph_plan.get("selected_skill_count_by_track") or {}
        ),
        "selected_fact_count_by_track": dict(
            selected_graph_plan.get("selected_fact_count_by_track") or {}
        ),
        "legacy_broad_skills_ledger_path": None,
        "track_expansion": {
            "c03_graph_bound_status": "BOUND",
            "c03_graph_hop_paths_count": len(
                selected_graph_plan.get("allocation_assignments")
                or selected_graph_plan.get("facts")
                or []
            ),
            "tracks_with_facts": list(selected_graph_plan.get("selected_tracks") or []),
        },
        "track_weighted_expansion_ref": str(selected_graph_plan.get("allocation_plan_ref") or ""),
        "graph_hop_paths_sample": list(
            (selected_graph_plan.get("allocation_assignments") or [])[:5]
        ),
    }


RECOVERY_SEALED_C0_MANIFEST_ENV = "APPS_RG_RECOVERY_SEALED_C0_MANIFEST"
RECOVERY_SEALED_C0_MANIFEST_FILENAME = "x3_recovery_sealed_c0_manifest.json"


def extract_c0_targeting_inputs(front_spine: Any, pool: Any) -> tuple[str, str]:
    target_role, jd_text = "", ""
    if front_spine is not None and getattr(front_spine, "validated_request", None) is not None:
        app = getattr(front_spine.validated_request, "app_payload", None) or {}
        if isinstance(app, dict):
            target_role = str(app.get("target_role") or app.get("target_title") or "")
            jd_text = str(app.get("job_description_text") or app.get("jd_text") or "")
            if not jd_text and app.get("job_description_ref"):
                try:
                    jp = Path(str(app["job_description_ref"]))
                    if jp.is_file():
                        jd_text = jp.read_text(encoding="utf-8")
                except (OSError, ValueError):
                    pass
    if pool is not None:
        meta = getattr(pool, "proof_pool_metadata", None) or {}
        target_role = target_role or str(meta.get("target_role") or "")
        jd_text = jd_text or str(meta.get("jd_text") or "")
        if not jd_text and meta.get("job_description_ref"):
            try:
                jp = Path(str(meta["job_description_ref"]))
                if jp.is_file():
                    jd_text = jp.read_text(encoding="utf-8")
            except (OSError, ValueError):
                pass
    return target_role, jd_text


def compute_c0_input_identity(
    *,
    section_id: str,
    target_role: str,
    jd_text: str,
    pool: Any,
) -> dict[str, str]:
    import json

    pool_facts = getattr(pool, "selected_fact_plan", None) or getattr(pool, "facts", None) or {}
    pool_blob = json.dumps(pool_facts, sort_keys=True, default=str, separators=(",", ":"))
    return {
        "section_id": str(section_id or "").strip(),
        "target_role": str(target_role or "").strip(),
        "jd_sha256": hashlib.sha256(str(jd_text or "").strip().encode("utf-8")).hexdigest() if str(jd_text or "").strip() else "",
        "proof_pool_sha256": hashlib.sha256(pool_blob.encode("utf-8")).hexdigest(),
    }


def collect_sealed_c0_manifest_for_lanes(
    artifact_dir: Path,
    target_lanes: Sequence[str],
    *,
    raw_request: Mapping[str, Any] | None = None,
) -> dict[str, dict[str, Any]]:
    import json

    req = raw_request or {}
    jd_raw = str(req.get("job_description_text") or req.get("jd") or "").strip()
    if not jd_raw and isinstance(req.get("jd_payload"), Mapping):
        jd_raw = str(req["jd_payload"].get("description") or "").strip()
    req_jd_sha = hashlib.sha256(jd_raw.encode("utf-8")).hexdigest() if jd_raw else ""
    req_role = str(req.get("target_role") or "").strip()

    entries: dict[str, dict[str, Any]] = {}
    for lane in target_lanes:
        candidates: list[Path] = []
        for base in (artifact_dir / "modular_r4" / "sections" / lane, artifact_dir / "lanes" / lane):
            if not base.is_dir():
                continue
            if (base / "c0_evidence_room_receipt.json").is_file():
                candidates.append(base)
            for child in sorted(base.rglob("c0_evidence_room_receipt.json")):
                if child.parent not in candidates:
                    candidates.append(child.parent)
        chosen: Path | None = None
        chosen_ident: dict[str, Any] = {}
        for cand in reversed(candidates):
            room_path = cand / "c0_evidence_room_receipt.json"
            fec_path = cand / "final_evidence_contract.json"
            if not (room_path.is_file() and fec_path.is_file()):
                continue
            try:
                room_doc = json.loads(room_path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            bridge_doc = room_doc.get("bridge_doc") if isinstance(room_doc, dict) else None
            if not isinstance(bridge_doc, dict):
                continue
            if str(bridge_doc.get("section_id") or "") != lane or not bridge_doc.get("c07_handoff_safe"):
                continue
            chosen = cand
            chosen_ident = dict(bridge_doc.get("c0_input_identity") or {})
            break
        if chosen is not None:
            entries[lane] = {
                "section_id": lane,
                "source_lane_dir": str(chosen.resolve()),
                "expected_target_role": chosen_ident.get("target_role") or req_role,
                "expected_jd_sha256": chosen_ident.get("jd_sha256") or req_jd_sha,
                "expected_proof_pool_sha256": chosen_ident.get("proof_pool_sha256") or "",
            }
    return entries


def try_reuse_recovery_sealed_c0_bridge(
    *,
    artifact_dir: Path,
    section_id: str,
    target_role: str,
    jd_text: str,
    pool: Any,
    runtime_payload: dict[str, Any],
) -> Any | None:
    import json
    import shutil

    from apps_rg.config.runtime_env import get_runtime_env_str

    manifest_raw = (get_runtime_env_str(RECOVERY_SEALED_C0_MANIFEST_ENV, "") or "").strip()
    if not manifest_raw:
        return None
    manifest_path = Path(manifest_raw)
    if not manifest_path.is_file():
        return None
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    lanes_map = manifest.get("lanes") if isinstance(manifest, dict) else None
    entry = lanes_map.get(section_id) if isinstance(lanes_map, dict) else None
    if not isinstance(entry, dict):
        return None
    src_dir = Path(str(entry.get("source_lane_dir") or ""))
    room_path = src_dir / "c0_evidence_room_receipt.json"
    fec_path = src_dir / "final_evidence_contract.json"
    if not (src_dir.is_dir() and room_path.is_file() and fec_path.is_file()):
        return None
    try:
        room_doc = json.loads(room_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    bridge_doc = dict(room_doc.get("bridge_doc") or {}) if isinstance(room_doc, dict) else {}
    if str(bridge_doc.get("section_id") or "") != section_id or not bridge_doc.get("c07_handoff_safe"):
        return None

    ident = compute_c0_input_identity(section_id=section_id, target_role=target_role, jd_text=jd_text, pool=pool)
    exp_role = str(entry.get("expected_target_role") or "").strip()
    exp_jd = str(entry.get("expected_jd_sha256") or "").strip()
    exp_pool = str(entry.get("expected_proof_pool_sha256") or "").strip()
    if exp_role and ident["target_role"] and exp_role != ident["target_role"]:
        return None
    if exp_jd and ident["jd_sha256"] and exp_jd != ident["jd_sha256"]:
        return None
    if exp_pool and ident["proof_pool_sha256"] and exp_pool != ident["proof_pool_sha256"]:
        return None

    artifact_dir.mkdir(parents=True, exist_ok=True)
    if src_dir.resolve() != artifact_dir.resolve():
        for src_file in src_dir.glob("*.json"):
            if src_file.name.startswith(("c0", "final_evidence_contract", "fact_vector_index_preflight")):
                shutil.copy2(src_file, artifact_dir / src_file.name)

    from apps_rg.runtime.c0.c0_section_authority import bridge_authority_fields
    from apps_rg.runtime.evidence.canonical_section_evidence_set import (
        apply_canonical_section_evidence_materialization,
        build_canonical_section_evidence_set,
        materialize_fec_allowed_from_c04,
    )
    from apps_rg.runtime.spine.c0_fec_compose import (
        FEC_BRIDGE_ARTIFACT,
        FEC_BRIDGE_RECEIPT,
        SectionFecBridge,
        emit_spine_c0_fec_artifacts,
    )

    canonical = build_canonical_section_evidence_set(pool)
    snap = dict(bridge_doc.get("final_evidence_contract_snapshot") or {})
    c04_allowed = list(snap.get("allowed_fact_ids") or [])
    allowed, fec_materialization_receipt = materialize_fec_allowed_from_c04(c04_allowed=c04_allowed, canonical=canonical)
    runtime_payload["canonical_section_evidence_set"] = canonical.as_dict()
    runtime_payload["fec_materialization_receipt"] = fec_materialization_receipt
    bridge_doc["c0_recovery_reused_from"] = str(src_dir.resolve())
    bridge = SectionFecBridge(section_id=section_id, bridge_doc=bridge_doc)
    apply_canonical_section_evidence_materialization(
        pool=pool, runtime_payload=runtime_payload, bridge=bridge,
        fec_allowed=allowed, fec_materialization_receipt=fec_materialization_receipt,
    )
    authority = bridge_authority_fields()
    runtime_payload.update({
        "section_fec_bridge": bridge.bridge_doc,
        "fec_bridge_ref": FEC_BRIDGE_ARTIFACT,
        "final_evidence_contract_ref": FEC_BRIDGE_ARTIFACT,
        "c0_fec_bridge_receipt_ref": FEC_BRIDGE_RECEIPT,
        "canonical_final_evidence_contract_snapshot": snap,
        "raw_proof_pool_direct_to_pa": False,
        "product_visible": True,
        "c0_authority_mode": authority["c0_authority_mode"],
    })
    emit_spine_c0_fec_artifacts(artifact_dir, bridge)
    receipt_doc = {"schema_version": "c0_recovery_reuse_receipt_v1", "section_id": section_id, "reused_from": str(src_dir.resolve()), "c0_input_identity": ident}
    (artifact_dir / "c0_recovery_reuse_receipt.json").write_text(json.dumps(receipt_doc, indent=2) + "\n", encoding="utf-8")
    return bridge
