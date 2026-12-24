"""Competencies graph_8x8 pool — adaptive paths → 6-8 graph-grounded categories."""

from __future__ import annotations

from apps_rg.config.runtime_env import get_runtime_env_str
import copy
import json
import os
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Final

from apps_rg.runtime.sections.competencies_rigor import (
    CANDIDATE_CATEGORY_COUNT,
    MAX_CATEGORY_COUNT,
    MIN_CATEGORY_COUNT,
)

DEFAULT_COMPETENCIES_INITIAL_SC_PATH_COUNT: Final[int] = 4
COMPETENCIES_MAX_SC_PATH_COUNT: Final[int] = CANDIDATE_CATEGORY_COUNT
COMPETENCIES_SC_PATH_COUNT: Final[int] = DEFAULT_COMPETENCIES_INITIAL_SC_PATH_COUNT
COMPETENCIES_MIN_CATEGORY_COUNT: Final[int] = MIN_CATEGORY_COUNT
COMPETENCIES_MAX_CATEGORY_COUNT: Final[int] = MAX_CATEGORY_COUNT
COMPETENCIES_FINAL_CATEGORY_COUNT: Final[int] = MAX_CATEGORY_COUNT
COMPETENCIES_CANDIDATE_CATEGORY_COUNT: Final[int] = CANDIDATE_CATEGORY_COUNT
COMPETENCIES_REGEN_EXTRA_PATHS: Final[int] = 4

DEFAULT_COMPETENCIES_MIN_SELECTION_SCORE: Final[float] = 0.72
DEFAULT_COMPETENCIES_HIGH_SIGNAL_SELECTION_SCORE: Final[float] = 0.84
MIN_COMPETENCIES_SUPPORTED_TERM_RATIO: Final[float] = 1.0 / 3.0
REQUIRED_COMPETENCY_BUNDLE_BY_FAMILY: Final[dict[str, str]] = {
    "agentic_platform": "ccb_agentic_platforms",
    "runtime_governance": "ccb_runtime_governance",
    "retrieval_context": "ccb_retrieval_context_engineering",
    "llmops": "ccb_llmops_reliability",
    "distributed_infra": "ccb_distributed_systems_engineering",
    "productization": "ccb_platform_productization",
    "partner_architecture": "ccb_partner_applied_ai_architecture",
    "engineering_leadership": "ccb_engineering_leadership",
}


def required_competency_bundle_by_family(plan: Any = None) -> dict[str, str]:
    """Role-adaptive required family -> bundle map (partner family only for partner mandates).

    ``plan`` is the section's selected graph evidence plan (or any dict carrying
    ``target_role_profile`` / ``selected_competency_families``). The rule lives in
    ``competency_capability_registry.competencies_partner_family_required``.
    """
    from apps_rg.runtime.sections.competency_capability_registry import (
        competencies_partner_family_required,
    )

    if competencies_partner_family_required(plan):
        return dict(REQUIRED_COMPETENCY_BUNDLE_BY_FAMILY)
    return {
        family: bundle_id
        for family, bundle_id in REQUIRED_COMPETENCY_BUNDLE_BY_FAMILY.items()
        if family != "partner_architecture"
    }


def allocated_required_competency_bundle_by_family(plan: Any = None) -> dict[str, str]:
    """The required family -> bundle map, cut to the bundles the plan's allocation fills.

    In allocated-only mode the Skills section is exactly the allocation's categories, and the
    seniority layout may drop a whole category whose X2 term floor its pool cannot reach under the
    hands-on cap (allocation.solver COMPETENCIES_SENIORITY_LAYOUT_POLICY). The writer prompt header,
    the pool selector's family check, the governed baseline path and voice repair then ask for the
    allocated categories only, matching ALLOCATED_TERM_TABLE. A plan without bundle-bound
    competencies assignments gets the full required map.
    """
    required = required_competency_bundle_by_family(plan)
    rows = (
        (plan.get("allocation_assignments") or plan.get("assignments") or [])
        if isinstance(plan, dict)
        else []
    )
    allocated = {
        str(row.get("competency_bundle_id") or "").strip()
        for row in rows
        if isinstance(row, dict)
        and str(row.get("section_id") or "").strip() in ("", "competencies")
        and str(row.get("competency_bundle_id") or "").strip()
    }
    if not allocated:
        return required
    return {family: bundle_id for family, bundle_id in required.items() if bundle_id in allocated}


# W6: closeout-mode regen cap when APPS_RG_E2E_CLOSEOUT_MODE=1 and no explicit regen-round env.
DEFAULT_COMPETENCIES_CLOSEOUT_MAX_REGEN_ROUNDS: Final[int] = 1


def e2e_closeout_mode_active() -> bool:
    """True when the operator has explicitly opted into E2E closeout mode (APPS_RG_E2E_CLOSEOUT_MODE).

    Closeout mode is an EXPLICIT, AUDITABLE bias toward finishing the full-resume E2E: it keeps the
    8 final categories, graph authority, and X2/X3 fully intact, and only (optionally) caps regen
    rounds so a long run converges. It is NEVER the product default — the strict product path is
    unchanged unless this flag is set. Artifacts stamp ``e2e_closeout_mode`` so a closeout run is
    distinguishable from a strict one.
    """
    return get_runtime_env_str("APPS_RG_E2E_CLOSEOUT_MODE", "").strip().lower() in ("1", "true", "yes")


@dataclass(frozen=True)
class CompetenciesSelectionGate:
    ok: bool
    section_lane: str
    final_category_count: int
    min_category_count: int
    max_category_count: int
    min_score_threshold: float
    categories_passing: tuple[str, ...]
    categories_below_threshold: tuple[str, ...]
    categories_missing: tuple[str, ...]
    categories_in_merged: int
    bundle_ids_missing: tuple[str, ...]
    duplicate_bundle_ids: tuple[str, ...]
    taxonomy_category_ids_missing: tuple[str, ...]
    duplicate_taxonomy_category_ids: tuple[str, ...]
    missing_capability_families: tuple[str, ...]

    def to_dict(self) -> dict[str, Any]:
        return {
            "ok": self.ok,
            "section_lane": self.section_lane,
            "final_category_count": self.final_category_count,
            "min_category_count": self.min_category_count,
            "max_category_count": self.max_category_count,
            "min_score_threshold": self.min_score_threshold,
            "categories_passing": list(self.categories_passing),
            "categories_below_threshold": list(self.categories_below_threshold),
            "categories_missing": list(self.categories_missing),
            "categories_in_merged": self.categories_in_merged,
            "bundle_ids_missing": list(self.bundle_ids_missing),
            "duplicate_bundle_ids": list(self.duplicate_bundle_ids),
            "taxonomy_category_ids_missing": list(self.taxonomy_category_ids_missing),
            "duplicate_taxonomy_category_ids": list(self.duplicate_taxonomy_category_ids),
            "missing_capability_families": list(self.missing_capability_families),
        }


def _int_env_bounded(name: str, *, default: int, low: int, high: int) -> int:
    raw = get_runtime_env_str(name, "").strip()
    if raw:
        try:
            return max(low, min(high, int(raw)))
        except ValueError:  # guardian: allow-silent-swallow -- optional operator override
            pass
    return max(low, min(high, default))


def _float_env_bounded(name: str, *, default: float, low: float, high: float) -> float:
    raw = get_runtime_env_str(name, "").strip()
    if raw:
        try:
            return max(low, min(high, float(raw)))
        except ValueError:  # guardian: allow-silent-swallow -- optional operator override
            pass
    return max(low, min(high, default))


def competencies_initial_sc_path_count() -> int:
    return _int_env_bounded(
        "APPS_RG_COMPETENCIES_INITIAL_SC_PATHS",
        default=DEFAULT_COMPETENCIES_INITIAL_SC_PATH_COUNT,
        low=1,
        high=COMPETENCIES_MAX_SC_PATH_COUNT,
    )


def competencies_max_sc_path_count() -> int:
    return _int_env_bounded(
        "APPS_RG_COMPETENCIES_MAX_SC_PATHS",
        default=COMPETENCIES_MAX_SC_PATH_COUNT,
        low=competencies_initial_sc_path_count(),
        high=CANDIDATE_CATEGORY_COUNT,
    )


def min_competencies_selection_score() -> float:
    override = get_runtime_env_str("APPS_RG_COMPETENCIES_MIN_SELECTION_SCORE", "").strip()
    if not override:
        override = get_runtime_env_str("APPS_RG_EMPLOYMENT_BULLET_MIN_SELECTION_SCORE", "").strip()
    if override:
        try:
            return max(0.0, min(1.0, float(override)))
        except ValueError:  # guardian: allow-silent-swallow -- P2 burndown: fail-soft optional boundary
            pass
    return DEFAULT_COMPETENCIES_MIN_SELECTION_SCORE


def high_signal_competencies_selection_score() -> float:
    return _float_env_bounded(
        "APPS_RG_COMPETENCIES_HIGH_SIGNAL_SCORE",
        default=DEFAULT_COMPETENCIES_HIGH_SIGNAL_SELECTION_SCORE,
        low=min_competencies_selection_score(),
        high=1.0,
    )


def competencies_regen_extra_path_count() -> int:
    raw = get_runtime_env_str("APPS_RG_COMPETENCIES_REGEN_EXTRA_PATHS", "").strip()
    if raw:
        try:
            return max(0, int(raw))
        except ValueError:  # guardian: allow-silent-swallow -- P2 burndown: fail-soft optional boundary
            pass
    # W6: in closeout mode with no explicit override, suppress extra regen breadth so the run
    # converges on the initial pool. Strict product default is unchanged.
    if e2e_closeout_mode_active():
        return 0
    return COMPETENCIES_REGEN_EXTRA_PATHS


def max_competencies_regen_rounds() -> int:
    raw = get_runtime_env_str("APPS_RG_COMPETENCIES_MAX_REGEN_ROUNDS", "").strip()
    explicit_emp = get_runtime_env_str("APPS_RG_EMPLOYMENT_BULLET_MAX_REGEN_ROUNDS", "").strip()
    if not raw and not explicit_emp and e2e_closeout_mode_active():
        # W6: closeout-mode cap when neither explicit regen env is set. Caps rounds (default 1) so a
        # long competencies run converges; the strict product path (no closeout flag) is unchanged.
        cap_raw = get_runtime_env_str("APPS_RG_COMPETENCIES_CLOSEOUT_MAX_REGEN_ROUNDS", "").strip()
        try:
            return max(0, int(cap_raw)) if cap_raw else DEFAULT_COMPETENCIES_CLOSEOUT_MAX_REGEN_ROUNDS
        except ValueError:
            return DEFAULT_COMPETENCIES_CLOSEOUT_MAX_REGEN_ROUNDS
    if not raw:
        raw = explicit_emp or "2"
    try:
        return max(0, int(raw))
    except ValueError:
        return 2


def is_competencies_pool_generation(gen_meta: dict[str, Any] | None) -> bool:
    mode = str((gen_meta or {}).get("generation_mode") or "")
    return mode.startswith("model_competencies_graph_pool")


_FORBIDDEN_PARTNER_ROOT_EXACT = frozenset(
    {
        "employment_exp_early_career_001",
        "reb_ey_data_governance",
        "fact_consulting_001",
    }
)


def is_forbidden_partner_root_id(fact_id: str) -> bool:
    """Return True if a fact/root id belongs to InsurTech or EY (forbidden under partner category)."""
    low = str(fact_id or "").strip().lower()
    if not low:
        return False
    return (
        "insurtech" in low
        or low.startswith(("reb_ey_", "exp_ey_", "bul_ey_", "employment_exp_ey"))
        or "_ey_" in low
        or low in _FORBIDDEN_PARTNER_ROOT_EXACT
    )


def _forbidden_partner_fact_ids_from_plan(
    selected_plan: dict[str, Any] | None,
    allowed_fact_ids: set[str] | None,
) -> set[str]:
    """Collect all InsurTech/EY fact/root IDs that must never back ccb_partner_applied_ai_architecture."""
    out: set[str] = {
        fid
        for fid in (allowed_fact_ids or set())
        if is_forbidden_partner_root_id(fid)
    }
    plan = selected_plan if isinstance(selected_plan, dict) else {}
    for row in plan.get("facts") or []:
        if not isinstance(row, dict):
            continue
        lane = str(row.get("employer_lane") or row.get("employer") or "").strip().lower()
        row_ids = [
            str(x).strip()
            for x in (
                row.get("fact_id"),
                row.get("role_episode_bundle_id"),
                row.get("employer_node_id"),
                *(row.get("source_fact_ids") or []),
            )
            if str(x).strip()
        ]
        if lane in {"insurtech", "ey"} or any(is_forbidden_partner_root_id(x) for x in row_ids):
            out.update(row_ids)
    return out


def category_has_forbidden_partner_root(
    cat: dict[str, Any],
    forbidden_partner_fact_ids: set[str] | None = None,
) -> bool:
    """Return True if a category or any of its terms binds to a forbidden InsurTech/EY root."""
    forbidden = forbidden_partner_fact_ids or set()
    for fid in _category_source_fact_ids(cat):
        if fid in forbidden or is_forbidden_partner_root_id(fid):
            return True
    return False


_EARLY_CAREER_OR_HEADER_EXACT = frozenset(
    {
        "skill_capital_pricing_actuarial",
        "exp_insurtech_001",
        "exp_early_career_001",
    }
)


def _is_early_career_or_bare_header_fid(fact_id: str) -> bool:
    """Return True if a fact/root id is an early-career/actuarial or bare employer-header fact."""
    low = str(fact_id or "").strip().lower()
    if not low:
        return False
    return (
        low.startswith(("reb_early_career_", "exp_early_career_", "fact_quant_"))
        or low in _EARLY_CAREER_OR_HEADER_EXACT
    )


def _partner_safe_fallback_fact_ids(
    fallback_allowed_facts: list[str],
    forbidden_partner_fids: set[str],
) -> list[str]:
    """Choose partner-safe allowed fact IDs, preferring Unify/Slalom/IBM AI roots over early-career/InsurTech/EY."""
    safe = [
        fid
        for fid in fallback_allowed_facts
        if fid not in forbidden_partner_fids and not is_forbidden_partner_root_id(fid)
    ]
    non_early_safe = [fid for fid in safe if not _is_early_career_or_bare_header_fid(fid)]
    prefix_priority = (
        "fact_engineering_platform_006",
        "fact_solutions_",
        "fact_partnerships_gtm_",
        "reb_unify_",
        "bul_unify_",
        "exp_unify_",
        "fact_engineering_platform_",
        "reb_slalom_",
        "fact_slalom_",
        "fact_exec_",
        "reb_ibm_",
        "bul_ibm_",
        "exp_ibm_",
        "fact_governance_",
    )
    preferred: list[str] = []
    for pref in prefix_priority:
        for fid in non_early_safe:
            if fid.startswith(pref) and fid not in preferred:
                preferred.append(fid)
    return (preferred or non_early_safe or safe)[:2]


def _bundle_direct_allowed_fallback_ids(
    bundle_id: str,
    record: dict[str, Any],
    *,
    allowed: set[str],
    fallback_allowed_facts: list[str],
    forbidden_partner_fids: set[str],
) -> list[str]:
    """Select bundle-faithful allowed fact/skill IDs for governed baseline categories without misbinding early-career facts."""
    from apps_rg.runtime.sections.competency_capability_evidence import (
        is_held_internal_competency_skill_id,
    )

    preferred_by_bundle: dict[str, tuple[str, ...]] = {
        "ccb_agentic_platforms": (
            "reb_unify_agentic_platform_architecture",
            "fact_engineering_platform_001",
            "fact_slalom_007",
            "reb_slalom_agentic_client_delivery",
            "skill_governed_agentic_systems_architecture",
            "skill_reusable_agentic_platform_architecture",
            "skill_policy_bound_runtime_design",
            "skill_bounded_agent_execution",
        ),
        "ccb_retrieval_context_engineering": (
            "fact_slalom_009",
            "reb_slalom_bitemporal_graphrag_uwg",
            "fact_solutions_002",
            "skill_dense_sparse_exact_retrieval_design",
            "skill_graph_aware_relationship_grounding",
            "skill_context_engineering",
            "reb_unify_agentic_platform_architecture",
        ),
        "ccb_llmops_reliability": (
            "fact_engineering_platform_003",
            "fact_engineering_platform_004",
            "fact_slalom_010",
            "skill_audit_grade_observability",
            "skill_confidence_based_escalation",
            "skill_output_quality_and_schema_gates",
            "skill_runtime_resilience_controls",
            "skill_llm_judge_packet_design",
        ),
        "ccb_partner_applied_ai_architecture": (
            "fact_engineering_platform_006",
            "fact_solutions_001",
            "fact_solutions_002",
            "reb_slalom_nextgen_ai_solutions",
            "fact_partnerships_gtm_001",
            "skill_p2_gtm_commercial_validation_pilots",
            "skill_p2_tech_demoable_accelerator",
        ),
        "ccb_engineering_leadership": (
            "fact_engineering_platform_006",
            "fact_exec_001",
            "fact_slalom_001",
            "skill_svp_it_strategy_innovation",
            "skill_commercial_board_level_stakeholder_alignment",
            "reb_slalom_engineering_practice_leadership",
        ),
    }
    picked: list[str] = []
    for cand in preferred_by_bundle.get(bundle_id, ()):
        if cand in allowed and cand not in picked:
            if bundle_id == "ccb_partner_applied_ai_architecture" and (
                cand in forbidden_partner_fids or is_forbidden_partner_root_id(cand)
            ):
                continue
            picked.append(cand)
        if len(picked) >= 2:
            return picked
    for raw_sid in record.get("graph_skill_node_ids") or []:
        sid = str(raw_sid or "").strip()
        if (
            sid
            and sid in allowed
            and not is_held_internal_competency_skill_id(sid)
            and not _is_early_career_or_bare_header_fid(sid)
            and sid not in picked
        ):
            if bundle_id == "ccb_partner_applied_ai_architecture" and (
                sid in forbidden_partner_fids or is_forbidden_partner_root_id(sid)
            ):
                continue
            picked.append(sid)
        if len(picked) >= 2:
            return picked
    if picked:
        return picked
    partner_safe = _partner_safe_fallback_fact_ids(fallback_allowed_facts, forbidden_partner_fids)
    non_early = [fid for fid in partner_safe if not _is_early_career_or_bare_header_fid(fid)]
    return non_early or partner_safe


def build_competencies_targeting_context(
    runtime_payload: dict[str, Any],
    *,
    allowed_fact_ids: set[str] | None = None,
    allowed_skill_ids: set[str] | None = None,
) -> dict[str, Any]:
    """JD/briefing + graph proof metadata for pool selector (targeting only, not proof)."""
    pp = runtime_payload.get("proof_pool_metadata") or {}
    allowed = allowed_fact_ids or set()
    skill_ids: set[str] = set(allowed_skill_ids or [])
    for row in pp.get("selected_skill_rows") or []:
        if isinstance(row, dict):
            sid = str(row.get("skill_id") or "").strip()
            if sid:
                skill_ids.add(sid)
    for sid in pp.get("c03_selected_skill_ids") or []:
        if str(sid).strip():
            skill_ids.add(str(sid).strip())
    packet = (
        pp.get("competency_capability_section_packet")
        or runtime_payload.get("competency_capability_section_packet")
        or {}
    )
    selected_plan = runtime_payload.get("selected_fact_plan") or {}
    from apps_rg.runtime.sections.competency_capability_evidence import (
        HELD_INTERNAL_COMPETENCY_SKILL_IDS,
        _NON_PARTNER_APPLIED_AI_TERMS,
        _plan_fact_ids_for_bundle,
        is_held_internal_competency_skill_id,
        visible_graph_surface_taxonomy_for_bundle,
    )

    records_by_id = {
        str(row.get("competency_bundle_id") or "").strip(): row
        for row in packet.get("competency_bundles") or []
        if isinstance(row, dict) and str(row.get("competency_bundle_id") or "").strip()
    }
    comp_alloc_assignments = [
        dict(row)
        for row in (selected_plan.get("allocation_assignments") or selected_plan.get("assignments") or [])
        if isinstance(row, dict) and str(row.get("section_id") or "").strip() in ("", "competencies")
    ]
    fallback_allowed_facts = [
        fid
        for fid in sorted(allowed)
        if fid.startswith(("fact_", "exp_", "bul_", "reb_"))
    ]
    forbidden_partner_fids = _forbidden_partner_fact_ids_from_plan(selected_plan, allowed)
    target_profile = str(
        selected_plan.get("target_role_profile")
        or pp.get("target_role_profile")
        or ""
    ).strip()
    modern_ai_bundles = {
        "ccb_agentic_platforms",
        "ccb_retrieval_context_engineering",
        "ccb_llmops_reliability",
        "ccb_runtime_governance",
        "ccb_partner_applied_ai_architecture",
    }
    required_bundle_by_family = allocated_required_competency_bundle_by_family(
        selected_plan or {"target_role_profile": target_profile}
    )
    governed_required_candidates: list[dict[str, Any]] = []
    for family, bundle_id in required_bundle_by_family.items():
        record = records_by_id.get(bundle_id)
        if not isinstance(record, dict):
            continue
        taxonomy_id, taxonomy_label = visible_graph_surface_taxonomy_for_bundle(
            bundle_id,
            record=record,
        )
        fact_ids = _plan_fact_ids_for_bundle(
            record,
            selected_graph_evidence_plan=selected_plan,
            allowed_fact_ids=allowed,
        )
        if bundle_id == "ccb_partner_applied_ai_architecture":
            fact_ids = [
                fid
                for fid in fact_ids
                if fid not in forbidden_partner_fids
                and not is_forbidden_partner_root_id(fid)
                and not _is_early_career_or_bare_header_fid(fid)
            ]
            if not fact_ids:
                fact_ids = _bundle_direct_allowed_fallback_ids(
                    bundle_id,
                    record,
                    allowed=allowed,
                    fallback_allowed_facts=fallback_allowed_facts,
                    forbidden_partner_fids=forbidden_partner_fids,
                )
        elif bundle_id == "ccb_retrieval_context_engineering":
            fact_ids = [
                fid
                for fid in fact_ids
                if not _is_early_career_or_bare_header_fid(fid)
            ]
            if not fact_ids:
                fact_ids = _bundle_direct_allowed_fallback_ids(
                    bundle_id,
                    record,
                    allowed=allowed,
                    fallback_allowed_facts=fallback_allowed_facts,
                    forbidden_partner_fids=forbidden_partner_fids,
                )
        elif bundle_id in modern_ai_bundles or bundle_id == "ccb_engineering_leadership":
            fact_ids = [
                fid
                for fid in fact_ids
                if not _is_early_career_or_bare_header_fid(fid)
            ]
            if not fact_ids:
                fact_ids = _bundle_direct_allowed_fallback_ids(
                    bundle_id,
                    record,
                    allowed=allowed,
                    fallback_allowed_facts=fallback_allowed_facts,
                    forbidden_partner_fids=forbidden_partner_fids,
                )
        elif not fact_ids and fallback_allowed_facts:
            # Narrow frozen slices can bind all allocated roots outside a required
            # family's default linked_source_fact_ids; anchor the baseline to the
            # active slice's allowed proof IDs so the 8th required family is never
            # silently dropped during governed bundle completion.
            fact_ids = fallback_allowed_facts[:2]
        graph_skill_ids = [
            str(value).strip()
            for value in record.get("graph_skill_node_ids") or []
            if str(value).strip() and not is_held_internal_competency_skill_id(value)
        ]
        non_partner_arch = (
            bundle_id == "ccb_partner_applied_ai_architecture"
            and target_profile not in {"ai_partnerships_gtm", ""}
        )
        anchor_phrases = (
            list(_NON_PARTNER_APPLIED_AI_TERMS)
            if non_partner_arch
            else list(record.get("vocabulary_anchors") or [])
        )
        terms = []
        for phrase in anchor_phrases:
            text = str(phrase or "").strip()
            if not text:
                continue
            term = {
                "text": text,
                "term": text,
                "source_fact_ids": list(fact_ids),
                "source_skill_ids": list(graph_skill_ids),
                "graph_skill_node_ids": list(graph_skill_ids),
                "support_class": "GOVERNED_COMPETENCY_BUNDLE_CANDIDATE",
                "proof_source": "competency_bundle_governed_selector_baseline",
            }
            if fact_ids:
                term["source_fact_id"] = fact_ids[0]
            terms.append(term)
        bundle_units = [
            unit
            for unit in comp_alloc_assignments
            if str(unit.get("competency_bundle_id") or "").strip() == bundle_id
        ]
        if bundle_units:
            # Allocated-only mode: the baseline category is exactly this bundle's allocated units
            # (graph-authored surface phrase per unit), never vocabulary-anchor filler.
            from apps_rg.runtime.c0.competencies_graph_authority import _allocation_surface_phrase

            terms = []
            for unit in bundle_units:
                text, _source = _allocation_surface_phrase(unit, selected_plan=selected_plan)
                fid = str(unit.get("fact_id") or "").strip()
                sid = str(unit.get("skill_id") or "").strip()
                terms.append(
                    {
                        "text": text,
                        "term": text,
                        "source_fact_id": fid,
                        "source_fact_ids": [fid] if fid else [],
                        "source_skill_ids": [sid] if sid else [],
                        "graph_skill_node_ids": [sid] if sid else [],
                        "allocation_claim_unit_id": str(unit.get("claim_unit_id") or ""),
                        "support_class": "FACT_AND_SKILL_GRAPH",
                        "proof_source": "competency_bundle_allocated_unit_baseline",
                    }
                )
        cat_label = (
            _NON_PARTNER_APPLIED_AI_DISPLAY_LABEL
            if non_partner_arch
            else str(record.get("display_label_candidate") or taxonomy_label).strip()
        )
        display_label = (
            _NON_PARTNER_APPLIED_AI_DISPLAY_LABEL
            if non_partner_arch
            else (
                _SEMANTIC_BUNDLE_DISPLAY_LABELS.get(bundle_id, cat_label)
                if target_profile not in _PARTNER_TARGET_PROFILES
                else cat_label
            )
        )
        governed_required_candidates.append(
            {
                "category_id": taxonomy_id,
                "category_label": cat_label,
                "resume_display_label": display_label,
                "competency_bundle_id": bundle_id,
                "capability_family": str(record.get("capability_family") or family),
                "graph_skill_node_ids": graph_skill_ids,
                "source_fact_ids": list(fact_ids),
                "terms": terms,
                "candidate_origin": "governed_required_bundle_baseline",
            }
        )

    return {
        "target_title": runtime_payload.get("target_title"),
        "target_company": runtime_payload.get("target_company"),
        "target_role_profile": target_profile,
        "jd_text": (runtime_payload.get("jd_text") or "")[:4000],
        "briefing": (runtime_payload.get("briefing") or "")[:2500],
        "jd_used_as_proof": False,
        "briefing_used_as_proof": False,
        "skills_graph_ref": pp.get("graph_ref") or pp.get("augmented_skills_graph_ref"),
        "proof_pool_type": pp.get("proof_pool_type"),
        "selection_method": (runtime_payload.get("selected_fact_plan") or {}).get("selection_method"),
        "pool_path_count": competencies_initial_sc_path_count(),
        "initial_sc_path_count": competencies_initial_sc_path_count(),
        "max_sc_path_count": competencies_max_sc_path_count(),
        "candidate_category_count": COMPETENCIES_CANDIDATE_CATEGORY_COUNT,
        "min_category_count": COMPETENCIES_MIN_CATEGORY_COUNT,
        "max_category_count": COMPETENCIES_MAX_CATEGORY_COUNT,
        "final_category_count": COMPETENCIES_FINAL_CATEGORY_COUNT,
        "min_selection_score": min_competencies_selection_score(),
        "high_signal_selection_score": high_signal_competencies_selection_score(),
        "selection_model": "graph_8x8_v1",
        "allowed_fact_ids_count": len(allowed),
        "allowed_fact_ids": sorted(allowed),
        "allowed_skill_ids": sorted(skill_ids),
        "forbidden_partner_fact_ids": sorted(forbidden_partner_fids),
        "allocation_assignments": comp_alloc_assignments,
        "governed_required_bundle_candidates": governed_required_candidates,
        "required_competency_bundle_by_family": required_bundle_by_family,
    }


def _selection_row_score(row: dict[str, Any]) -> float:
    try:
        return float(row.get("score", 0.0))
    except (TypeError, ValueError):
        return 0.0


def _selection_row_passes(row: dict[str, Any]) -> bool:
    if "passes" not in row:
        return True
    val = row.get("passes")
    if isinstance(val, bool):
        return val
    return str(val).strip().lower() in ("true", "1", "yes")


def _category_by_label(parsed: dict[str, Any], label: str) -> dict[str, Any] | None:
    norm = label.strip().lower()
    for key in ("competencies", "categories"):
        for row in parsed.get(key) or []:
            if not isinstance(row, dict):
                continue
            if str(
                row.get("category_label")
                or row.get("display_label")
                or row.get("resume_display_label")
                or row.get("category")
                or row.get("label")
                or ""
            ).strip().lower() == norm:
                return row
    return None


def sanitize_competency_category_graph_skill_ids(
    cat: dict[str, Any],
    *,
    allowed_skill_ids: set[str],
    allowed_fact_ids: set[str] | None = None,
) -> list[str]:
    """Filter out-of-slice graph_skill_node_ids against allowed_skill_ids before scoring.

    Hydrates any valid allowed skill IDs already referenced on the category's terms or
    supported source facts. When filtering against a non-empty allowed_skill_ids slice
    yields at least one in-slice skill ID, updates ``cat["graph_skill_node_ids"]`` in
    place so extra out-of-slice skills are stripped; when the bundle's own skills are
    all outside the narrow slice, strips out-of-slice term-level skill IDs while keeping
    category bundle lineage non-empty for X2 graph-node presence checks.
    """
    from apps_rg.runtime.sections.competency_capability_evidence import (
        is_held_internal_competency_skill_id,
    )

    if not isinstance(cat, dict):
        return []
    allowed_sk = {str(s).strip() for s in (allowed_skill_ids or set()) if str(s).strip()}
    allowed_f = {str(f).strip() for f in (allowed_fact_ids or set()) if str(f).strip()}

    raw_cat_skills = [
        str(s).strip()
        for s in (cat.get("graph_skill_node_ids") or [])
        if str(s).strip() and not is_held_internal_competency_skill_id(s)
    ]
    hydrated_in_slice: list[str] = []
    for sid in raw_cat_skills:
        if (not allowed_sk or sid in allowed_sk) and sid not in hydrated_in_slice:
            hydrated_in_slice.append(sid)

    for raw_t in cat.get("terms") or []:
        if not isinstance(raw_t, dict):
            continue
        for sk_key in ("source_skill_ids", "graph_skill_node_ids"):
            if isinstance(raw_t.get(sk_key), list):
                cleaned_t_sk = [
                    str(s).strip()
                    for s in raw_t[sk_key]
                    if str(s).strip()
                    and not is_held_internal_competency_skill_id(s)
                    and (not allowed_sk or str(s).strip() in allowed_sk)
                ]
                raw_t[sk_key] = list(dict.fromkeys(cleaned_t_sk))
                for sid in raw_t[sk_key]:
                    if sid not in hydrated_in_slice:
                        hydrated_in_slice.append(sid)
        for fid in [raw_t.get("source_fact_id"), *(raw_t.get("source_fact_ids") or [])]:
            sf = str(fid or "").strip()
            if sf and allowed_sk and sf in allowed_sk and (not allowed_f or sf in allowed_f or sf in allowed_sk):
                if sf not in hydrated_in_slice:
                    hydrated_in_slice.append(sf)

    for fid in cat.get("source_fact_ids") or []:
        sf = str(fid or "").strip()
        if sf and allowed_sk and sf in allowed_sk and sf not in hydrated_in_slice:
            hydrated_in_slice.append(sf)

    if hydrated_in_slice:
        cat["graph_skill_node_ids"] = list(dict.fromkeys(hydrated_in_slice))
        return list(cat["graph_skill_node_ids"])
    if raw_cat_skills:
        cat["graph_skill_node_ids"] = list(dict.fromkeys(raw_cat_skills))
    return []


def _heuristic_category_score(
    cat: dict[str, Any],
    *,
    allowed_fact_ids: set[str],
    allowed_skill_ids: set[str],
    resume_support_blob_lower: str,
) -> float:
    from apps_rg.runtime.validators.competencies_x2 import term_supports_resume_or_graph

    terms = cat.get("terms") or []
    if not isinstance(terms, list) or not terms:
        return 0.0
    cat_valid_skills = [
        str(s).strip()
        for s in (cat.get("graph_skill_node_ids") or [])
        if str(s).strip() and str(s).strip() in allowed_skill_ids
    ]
    cat_ids = [str(x).split("_metric_")[0].strip() for x in (cat.get("source_fact_ids") or []) if str(x).strip()]
    cat_has_valid_bundle_or_facts = bool(cat_valid_skills) or bool(
        str(cat.get("competency_bundle_id") or "").strip()
        and allowed_fact_ids
    ) or bool(
        cat_ids and all(fid in allowed_fact_ids or fid in allowed_skill_ids for fid in cat_ids)
    )
    supported = 0
    for raw_t in terms:
        term = raw_t if isinstance(raw_t, dict) else {"text": str(raw_t)}
        if term_supports_resume_or_graph(
            term,
            allowed_fact_ids=allowed_fact_ids,
            allowed_skill_ids=allowed_skill_ids,
            resume_support_blob_lower=resume_support_blob_lower,
        ):
            supported += 1
        elif cat_has_valid_bundle_or_facts:
            # Raw Path 0 categories carry validated allowed source_fact_ids before
            # finalize_competencies_v3_output stamps support_class="FACT_ONLY" onto
            # each term. Never penalize a category whose terms are 100% backed by
            # allowed_fact_ids below 0.72 simply because bundle graph_skill_node_ids
            # were outside the narrow allowed_skill_ids slice.
            raw_fids = list(term.get("source_fact_ids") or [])
            if not raw_fids and str(term.get("source_fact_id") or "").strip():
                raw_fids = [term.get("source_fact_id")]
            term_fids = [str(x).split("_metric_")[0].strip() for x in raw_fids if str(x).strip()]
            if term_fids and all(
                fid in allowed_fact_ids or fid in allowed_skill_ids for fid in term_fids
            ):
                supported += 1
    base = supported / max(1, len(terms))
    if cat_ids and all(fid in allowed_fact_ids for fid in cat_ids):
        base = min(1.0, base + 0.05)
    return base


def competencies_candidate_support_score(
    category: dict[str, Any],
    *,
    allowed_fact_ids: set[str],
    allowed_skill_ids: set[str],
    resume_support_blob_lower: str = "",
) -> float:
    """Public evidence-support score for governed selector completion rows."""
    return _heuristic_category_score(
        category,
        allowed_fact_ids=allowed_fact_ids,
        allowed_skill_ids=allowed_skill_ids,
        resume_support_blob_lower=resume_support_blob_lower,
    )


def _collect_category_candidates(
    paths: list[Any],
    selections: list[dict[str, Any]],
) -> dict[str, list[tuple[float, int, dict[str, Any]]]]:
    """label_lower -> [(score, path_index, category_dict), ...]"""
    out: dict[str, list[tuple[float, int, dict[str, Any]]]] = {}
    path_by_index = {p.path_index: p for p in paths}

    for sel in selections:
        if not isinstance(sel, dict):
            continue
        label = str(sel.get("category_label") or "").strip()
        if not label:
            continue
        key = label.lower()
        path_idx = int(sel.get("path_index", 0))
        path = path_by_index.get(path_idx)
        cat = _category_by_label(path.parsed or {}, label) if path and path.parsed else None
        if cat is None:
            continue
        score = _selection_row_score(sel)
        out.setdefault(key, []).append((score, path_idx, dict(cat)))

    for path in paths:
        if not path.parsed:
            continue
        for cat in (path.parsed.get("competencies") or path.parsed.get("categories") or []):
            if not isinstance(cat, dict):
                continue
            label = str(
                cat.get("category_label")
                or cat.get("display_label")
                or cat.get("resume_display_label")
                or cat.get("category")
                or cat.get("label")
                or ""
            ).strip()
            if not label:
                continue
            key = label.lower()
            if key in out:
                continue
            out.setdefault(key, []).append((0.5, path.path_index, dict(cat)))
    return out


def _category_graph_skill_node_ids(cat: dict[str, Any]) -> list[str]:
    out: set[str] = set()
    for sid in cat.get("graph_skill_node_ids") or []:
        if str(sid).strip():
            out.add(str(sid).strip())
    for term in cat.get("terms") or []:
        if not isinstance(term, dict):
            continue
        for sid in term.get("graph_skill_node_ids") or term.get("source_skill_ids") or []:
            if str(sid).strip():
                out.add(str(sid).strip())
    return sorted(out)


def _category_source_fact_ids(cat: dict[str, Any]) -> list[str]:
    out: set[str] = set()
    for fid in cat.get("source_fact_ids") or []:
        if str(fid).strip():
            out.add(str(fid).strip())
    for term in cat.get("terms") or []:
        if not isinstance(term, dict):
            continue
        for fid in term.get("source_fact_ids") or []:
            if str(fid).strip():
                out.add(str(fid).strip())
        fid = str(term.get("source_fact_id") or "").strip()
        if fid:
            out.add(fid)
    return sorted(out)


def _selection_score_maps(
    selections: list[dict[str, Any]],
) -> tuple[dict[tuple[str, int], float], dict[str, float], set[tuple[str, int]]]:
    by_label_path: dict[tuple[str, int], float] = {}
    best_by_label: dict[str, float] = {}
    failed_rows: set[tuple[str, int]] = set()
    for sel in selections:
        if not isinstance(sel, dict):
            continue
        label = str(sel.get("category_label") or "").strip().lower()
        if not label:
            continue
        try:
            path_idx = int(sel.get("path_index", 0))
        except (TypeError, ValueError):
            path_idx = 0
        score = _selection_row_score(sel)
        by_label_path[(label, path_idx)] = score
        best_by_label[label] = max(best_by_label.get(label, 0.0), score)
        if not _selection_row_passes(sel):
            failed_rows.add((label, path_idx))
    return by_label_path, best_by_label, failed_rows


def _all_category_candidate_rows(paths: list[Any]) -> list[tuple[str, int, dict[str, Any]]]:
    rows: list[tuple[str, int, dict[str, Any]]] = []
    for path in paths:
        parsed = getattr(path, "parsed", None)
        if not isinstance(parsed, dict):
            continue
        try:
            path_idx = int(getattr(path, "path_index", 0))
        except (TypeError, ValueError):
            path_idx = 0
        for cat in parsed.get("competencies") or parsed.get("categories") or []:
            if not isinstance(cat, dict):
                continue
            label = str(
                cat.get("category_label")
                or cat.get("display_label")
                or cat.get("resume_display_label")
                or cat.get("category")
                or cat.get("label")
                or ""
            ).strip()
            if not label:
                continue
            rows.append((label, path_idx, dict(cat)))
    return rows


def build_competencies_rejected_neighbor_audit(
    paths: list[Any],
    selections: list[dict[str, Any]],
    merged_parsed: dict[str, Any],
    source_path_by_slot: dict[str, int],
    *,
    min_score_threshold: float | None = None,
    allowed_fact_ids: set[str] | None = None,
    allowed_skill_ids: set[str] | None = None,
    resume_support_blob_lower: str = "",
) -> dict[str, Any]:
    """Record selected and rejected graph-pool candidates for auditability."""
    threshold = (
        min_score_threshold
        if min_score_threshold is not None
        else min_competencies_selection_score()
    )
    allowed_fact_ids = allowed_fact_ids or set()
    allowed_skill_ids = allowed_skill_ids or set()
    selected_categories = merged_parsed.get("competencies") or merged_parsed.get("categories") or []
    selected_labels = {
        str(cat.get("category_label") or "").strip().lower()
        for cat in selected_categories
        if isinstance(cat, dict) and str(cat.get("category_label") or "").strip()
    }
    source_map = {str(k).strip().lower(): int(v) for k, v in (source_path_by_slot or {}).items()}
    score_by_label_path, score_by_label, failed_rows = _selection_score_maps(selections)

    selected_neighbors: list[dict[str, Any]] = []
    rejected_neighbors: list[dict[str, Any]] = []
    candidate_label_keys: set[str] = set()

    for label, path_idx, cat in _all_category_candidate_rows(paths):
        label_key = label.lower()
        candidate_label_keys.add(label_key)
        selector_score = score_by_label_path.get((label_key, path_idx))
        heuristic_score = _heuristic_category_score(
            cat,
            allowed_fact_ids=allowed_fact_ids,
            allowed_skill_ids=allowed_skill_ids,
            resume_support_blob_lower=resume_support_blob_lower,
        )
        effective_score = selector_score if selector_score is not None else heuristic_score
        row = {
            "category_label": label,
            "path_index": path_idx,
            "selector_score": round(float(selector_score), 4) if selector_score is not None else None,
            "best_selector_score_for_label": (
                round(float(score_by_label[label_key]), 4) if label_key in score_by_label else None
            ),
            "heuristic_support_score": round(float(heuristic_score), 4),
            "effective_score": round(float(effective_score), 4),
            "source_fact_ids": _category_source_fact_ids(cat),
            "graph_skill_node_ids": _category_graph_skill_node_ids(cat),
            "competency_bundle_id": str(cat.get("competency_bundle_id") or "").strip(),
        }
        selected_path_idx = source_map.get(label_key)
        if label_key in selected_labels and selected_path_idx == path_idx:
            selected_neighbors.append({**row, "selection_status": "selected"})
            continue
        if (label_key, path_idx) in failed_rows:
            reason = "selector_marked_failed"
        elif selector_score is not None and selector_score < threshold:
            reason = "below_selector_threshold"
        elif heuristic_score < MIN_COMPETENCIES_SUPPORTED_TERM_RATIO and allowed_fact_ids:
            reason = "unsupported_by_allowed_graph_evidence"
        elif label_key in selected_labels:
            reason = "duplicate_label_lower_score"
        elif score_by_label and label_key not in score_by_label:
            reason = "not_selected_by_model"
        else:
            reason = "overflow_after_adaptive_emit"
        rejected_neighbors.append(
            {
                **row,
                "selection_status": "rejected",
                "rejection_reason": reason,
            }
        )

    selected_count = len(selected_labels)
    candidate_label_count = len(candidate_label_keys)
    rejected_count = len(rejected_neighbors)
    audit_status = (
        "present"
        if candidate_label_count > selected_count and rejected_count > 0
        else "thin_candidate_pool"
    )
    return {
        "schema_version": "competencies_rejected_neighbor_audit_v1",
        "audit_status": audit_status,
        "min_score_threshold": threshold,
        "candidate_variant_count": len(selected_neighbors) + rejected_count,
        "candidate_label_count": candidate_label_count,
        "selected_count": selected_count,
        "rejected_neighbor_count": rejected_count,
        "selected_labels": sorted(selected_labels),
        "selected_neighbors": selected_neighbors,
        "rejected_neighbors": rejected_neighbors,
    }


def _adaptive_emit_count(
    ranked: list[tuple[float, str, int, dict[str, Any]]],
    *,
    min_count: int = COMPETENCIES_MIN_CATEGORY_COUNT,
    max_count: int = COMPETENCIES_MAX_CATEGORY_COUNT,
    high_signal_threshold: float | None = None,
) -> int:
    if not ranked:
        return 0
    threshold = (
        high_signal_threshold
        if high_signal_threshold is not None
        else high_signal_competencies_selection_score()
    )
    high_signal = sum(1 for score, *_ in ranked if float(score) >= threshold)
    target = max(min_count, high_signal)
    return min(max_count, min(len(ranked), target))


def merge_competencies_graph_pool_top_eight(
    paths: list[Any],
    selections: list[dict[str, Any]],
    *,
    base_parsed: dict[str, Any] | None = None,
    min_score_threshold: float | None = None,
    allowed_fact_ids: set[str] | None = None,
    allowed_skill_ids: set[str] | None = None,
    resume_support_blob_lower: str = "",
) -> tuple[dict[str, Any], dict[str, int]]:
    """Merge pool into adaptive 6-8 categories (top scores, graph-reality filtered)."""
    threshold = (
        min_score_threshold
        if min_score_threshold is not None
        else min_competencies_selection_score()
    )
    allowed_fact_ids = allowed_fact_ids or set()
    allowed_skill_ids = allowed_skill_ids or set()
    anchor = dict(base_parsed or (paths[0].parsed if paths else {}) or {})

    candidates = _collect_category_candidates(paths, selections)
    ranked: list[tuple[float, str, int, dict[str, Any]]] = []
    for key, variants in candidates.items():
        best_score = max((v[0] for v in variants), default=0.0)
        best = max(variants, key=lambda v: v[0])
        ranked.append((best_score, key, best[1], best[2]))

    passing_sel = [
        s
        for s in selections
        if isinstance(s, dict)
        and _selection_row_passes(s)
        and _selection_row_score(s) >= threshold
    ]
    if passing_sel:
        ranked = []
        seen_bundle_ids: set[str] = set()
        seen_taxonomy_ids: set[str] = set()
        from apps_rg.runtime.sections.competency_capability_evidence import (
            visible_graph_surface_taxonomy_for_bundle,
        )

        for sel in sorted(passing_sel, key=_selection_row_score, reverse=True):
            label = str(sel.get("category_label") or "").strip()
            if not label:
                continue
            path_idx = int(sel.get("path_index", 0))
            path = next((p for p in paths if p.path_index == path_idx), paths[0] if paths else None)
            cat = _category_by_label(path.parsed or {}, label) if path and path.parsed else None
            if cat is None:
                continue
            bundle_id = str(cat.get("competency_bundle_id") or "").strip()
            taxonomy_id, _ = visible_graph_surface_taxonomy_for_bundle(bundle_id)
            if (
                not bundle_id
                or not taxonomy_id
                or bundle_id in seen_bundle_ids
                or taxonomy_id in seen_taxonomy_ids
            ):
                continue
            seen_bundle_ids.add(bundle_id)
            seen_taxonomy_ids.add(taxonomy_id)
            ranked.append((_selection_row_score(sel), label.lower(), path_idx, dict(cat)))
        ranked.sort(key=lambda t: (-t[0], t[1]))
    else:
        for key, variants in candidates.items():
            best = max(variants, key=lambda v: v[0])
            h_score = _heuristic_category_score(
                best[2],
                allowed_fact_ids=allowed_fact_ids,
                allowed_skill_ids=allowed_skill_ids,
                resume_support_blob_lower=resume_support_blob_lower,
            )
            ranked.append((max(best[0], h_score), key, best[1], best[2]))
        ranked.sort(key=lambda t: (-t[0], t[1]))

    # In provider-backed selection, the selector's distinct passing rows are
    # the requested 6-8 shape.  Recomputing that count from the number of
    # high-score rows silently truncated valid lower-scoring family coverage
    # (notably Retrieval/Context) back to six.
    target_count = (
        min(COMPETENCIES_MAX_CATEGORY_COUNT, len(ranked))
        if passing_sel
        else _adaptive_emit_count(ranked)
    )
    comps_out: list[dict[str, Any]] = []
    source_map: dict[str, int] = {}
    for score, key, path_idx, cat in ranked:
        if len(comps_out) >= target_count:
            break
        if score < threshold and passing_sel:
            continue
        h_score = _heuristic_category_score(
            cat,
            allowed_fact_ids=allowed_fact_ids,
            allowed_skill_ids=allowed_skill_ids,
            resume_support_blob_lower=resume_support_blob_lower,
        )
        if h_score < MIN_COMPETENCIES_SUPPORTED_TERM_RATIO and allowed_fact_ids:
            continue
        label = str(
            cat.get("category_label")
            or cat.get("display_label")
            or cat.get("resume_display_label")
            or cat.get("category")
            or ""
        ).strip()
        cat_out = dict(cat)
        cat_out.setdefault("selection_score", round(float(score), 4))
        comps_out.append(cat_out)
        source_map[label.lower()] = path_idx

    fallback_target = target_count if passing_sel else min(
        target_count, COMPETENCIES_MIN_CATEGORY_COUNT
    )
    if len(comps_out) < fallback_target:
        for _score, key, path_idx, cat in ranked:
            if len(comps_out) >= fallback_target:
                break
            label = str(
                cat.get("category_label")
                or cat.get("display_label")
                or cat.get("resume_display_label")
                or cat.get("category")
                or cat.get("label")
                or ""
            ).strip()
            if not label or label.lower() in source_map:
                continue
            cat_out = dict(cat)
            cat_out.setdefault("selection_score", round(float(_score), 4))
            comps_out.append(cat_out)
            source_map[label.lower()] = path_idx

    merged = dict(anchor)
    selected_categories = comps_out[:target_count]
    # ``base_parsed`` is an anchor path and can carry its own canonical V3
    # ``categories`` surface.  The selector merge previously replaced only the
    # legacy ``competencies`` mirror, leaving those stale anchor categories in
    # place.  The next V3 synchronization correctly treats ``categories`` as
    # canonical and therefore erased the selector-authorized bundle/taxonomy
    # identities.  Commit the selector result atomically to both mirrors.
    merged["categories"] = copy.deepcopy(selected_categories)
    merged["competencies"] = copy.deepcopy(selected_categories)
    merged["adaptive_category_policy"] = {
        "min_category_count": COMPETENCIES_MIN_CATEGORY_COUNT,
        "max_category_count": COMPETENCIES_MAX_CATEGORY_COUNT,
        "candidate_category_count": COMPETENCIES_CANDIDATE_CATEGORY_COUNT,
        "selected_category_count": len(selected_categories),
        "high_signal_selection_score": high_signal_competencies_selection_score(),
    }
    if paths and paths[0].parsed and paths[0].parsed.get("claim_ledger"):
        merged["claim_ledger"] = list(paths[0].parsed.get("claim_ledger") or [])
    return merged, source_map


_ACTUARIAL_QUANT_DOMAIN_TOKENS: tuple[str, ...] = (
    "greek",
    "derivative",
    "hedging",
    "actuarial",
    "solvency",
    "liability",
    "liabilities",
    "reserving",
    "embedded option",
)
_ACTUARIAL_QUANT_DOMAIN_RE = re.compile(
    r"(?<![a-z])(?:" + "|".join(re.escape(tok) for tok in _ACTUARIAL_QUANT_DOMAIN_TOKENS) + r")"
)
_ACTUARIAL_QUANT_FORBIDDEN_BUNDLES: frozenset[str] = frozenset(
    {
        "ccb_llmops_reliability",
        "ccb_agentic_platforms",
        "ccb_retrieval_context_engineering",
        "ccb_partner_applied_ai_architecture",
    }
)
_ENTERPRISE_RISK_BCBS_TOKENS: tuple[str, ...] = (
    "bcbs 239",
    "bcbs239",
    "three-lines-of-defense",
    "three lines of defense",
    "enterprise risk controls",
    "model-risk",
    "model risk",
    "operating governance",
    "governance council",
    "ai governance",
    "skill_risk_data_aggregation_bcbs239",
    "skill_risk_enterprise_risk_controls",
    "skill_risk_three_lines_of_defense",
    "skill_risk_model_risk",
)
_ACTUARIAL_QUANT_DISPLAY_LABEL: Final[str] = "Actuarial, Quantitative & Risk Analytics"
_AGENTIC_PLATFORMS_DISPLAY_LABEL: Final[str] = "Governed Agentic AI Platform Architecture"
_RUNTIME_GOVERNANCE_DISPLAY_LABEL: Final[str] = "AI Governance, Model Risk & Compliance"
_RUNTIME_ENTERPRISE_RISK_DISPLAY_LABEL: Final[str] = "AI Governance, Enterprise Risk & Compliance"
_LLMOPS_RELIABILITY_DISPLAY_LABEL: Final[str] = "AI Evaluation, Observability & Production Reliability"
_RETRIEVAL_GROUNDING_DISPLAY_LABEL: Final[str] = "Enterprise AI, Analytics & Knowledge Systems"
_NON_PARTNER_APPLIED_AI_DISPLAY_LABEL: Final[str] = "Commercial AI Delivery & Business Impact"
_DISTRIBUTED_CLOUD_DISPLAY_LABEL: Final[str] = "Cloud Architecture, Streaming & High-Performance Compute"
_DISTRIBUTED_CLOUD_DEVSECOPS_DISPLAY_LABEL: Final[str] = "Cloud Architecture, Streaming & DevSecOps"
_NON_ACTUARIAL_PRODUCTIZATION_DISPLAY_LABEL: Final[str] = "Reusable AI Platforms & Workflow Automation"
_ENGINEERING_LEADERSHIP_DISPLAY_LABEL: Final[str] = "Executive AI & Engineering Leadership"
_SEMANTIC_BUNDLE_DISPLAY_LABELS: Final[dict[str, str]] = {
    "ccb_agentic_platforms": _AGENTIC_PLATFORMS_DISPLAY_LABEL,
    "ccb_runtime_governance": _RUNTIME_GOVERNANCE_DISPLAY_LABEL,
    "ccb_llmops_reliability": _LLMOPS_RELIABILITY_DISPLAY_LABEL,
    "ccb_retrieval_context_engineering": _RETRIEVAL_GROUNDING_DISPLAY_LABEL,
    "ccb_distributed_systems_engineering": _DISTRIBUTED_CLOUD_DISPLAY_LABEL,
    "ccb_engineering_leadership": _ENGINEERING_LEADERSHIP_DISPLAY_LABEL,
}
_NON_PARTNER_EXECUTIVE_DISPLAY_LABELS: Final[dict[str, str]] = {
    **_SEMANTIC_BUNDLE_DISPLAY_LABELS,
    "ccb_partner_applied_ai_architecture": _NON_PARTNER_APPLIED_AI_DISPLAY_LABEL,
}
_PARTNER_TARGET_PROFILES: frozenset[str] = frozenset({"ai_partnerships_gtm"})
_FORBIDDEN_COMPETENCY_INTERNAL_JARGON_PHRASES: Final[tuple[str, ...]] = (
    "direct durable writes",
    "bounded execution without direct durable writes",
    "bounded l2 execution",
    "without direct durable writes",
    "from tools or exit",
    "llm judge rubric",
    "relationship grounding for knowledge synthesis",
    "blueprint accelerators",
    "reference blueprints",
    "search indexing",
    "runtime control gates",
    "exit enforcement",
    "across regulated lines",
    "production reliability lifecycle for machine learning",
    "production mlops",
    "mlops lifecycle",
    "p&l impact",
    "write-custody gateway",
    "fail-closed write custody",
    "fail-closed transactional integrity",
    "verifiable receipt",
    "artifact lineage chains",
    "physical data integrity proofs",
    "self-healing low-latency",
    "cryptographic provenance",
    "cryptographic caching",
    "artifact chains",
    "atomic generational promotion",
    "pre-merge semantic boundary",
    "subgraph caching",
    "multimodal synthesis",
    "advisory copilot deployment",
    "live acoustic executive advisory",
    "privacy-isolated local executive advisory",
    "executive architecture workshops",
    "client portfolio stewardship",
    "commercial pilots",
    "crm-harmonized",
    "revenue forecasting",
    "sales forecasting",
    "lifecycle commercialization and packaging",
)
_ENGINEERING_LEADERSHIP_MISROUTED_CLOUD_TOKENS: Final[tuple[str, ...]] = (
    "public-versus-private cloud",
    "public-vs-private cloud",
    "public vs private cloud",
    "cloud strategy",
    "reb_insurtech_public_vs_private_cloud_strategy",
    "skill_private_cloud_complexity_objection_handling",
)
_ENGINEERING_LEADERSHIP_MISROUTED_SECURITY_TOKENS: Final[tuple[str, ...]] = (
    "insurer security",
    "standards readiness",
    "cloud adoption standards",
    "reb_insurtech_insurance_regulatory_cloud_adoption_standards",
    "skill_insurance_regulator_cloud_adoption_engagement",
)
_NON_PARTNER_LEAKED_PHRASES: Final[tuple[str, ...]] = (
    "joint partner",
    "partner solution",
    "partner advisory",
    "partner-led",
    "partner enablement",
    "partner ecosystem",
    "channel program",
    "co-sell",
    "cosell",
    "strategic partner",
    "partner deployment",
    "partner-ready",
    "alliance",
    "hyperscaler alliance",
    "licensing expansion",
    "enterprise licensing",
    "vendor licensing",
    "monetization",
    "go-to-market",
    "gtm",
    "pre-sales",
    "presales",
    "commercial pilots",
    "solution engineering and commercial",
    "crm-harmonized",
    "revenue forecasting",
    "sales forecasting",
    "quota-aligned",
    "sales quota",
    "against quota",
    "revenue operations",
    "portfolio forecasting",
)
_NON_PARTNER_COMMERCIAL_REPLACEMENTS: Final[tuple[str, ...]] = (
    "AI commercialization and gross margin expansion",
    "Commercial AI productization and enterprise delivery",
    "Enterprise AI operating model and margin expansion",
    "Value-modeled AI product lifecycle and ROI",
    "Reusable business-line AI platform adoption",
    "AI portfolio value realization and ROI",
    "Enterprise AI commercialization and margin expansion",
    "Scalable AI productization and delivery adoption",
)
_NON_PARTNER_ALLOCATED_COMMERCIAL_REPLACEMENTS: Final[tuple[str, ...]] = (
    "Enterprise AI solution roadmaps and adoption",
    "Cloud and AI vendor roadmap execution",
    "Commercial AI productization and enterprise delivery",
    "Reusable business-line AI platform adoption",
)
_NON_PARTNER_COMMERCIAL_FACT_MAP: Final[dict[str, tuple[str, ...]]] = {
    "AI commercialization and gross margin expansion": (
        "fact_engineering_platform_006",
        "fact_solutions_001",
    ),
    "Commercial AI productization and enterprise delivery": (
        "fact_engineering_platform_006",
        "reb_slalom_nextgen_ai_solutions",
        "fact_engineering_platform_004",
    ),
    "Enterprise AI operating model and margin expansion": (
        "fact_engineering_platform_006",
        "reb_slalom_nextgen_ai_solutions",
    ),
    "Value-modeled AI product lifecycle and ROI": (
        "reb_slalom_nextgen_ai_solutions",
        "fact_solutions_001",
        "fact_engineering_platform_004",
    ),
    "Reusable business-line AI platform adoption": (
        "fact_engineering_platform_006",
        "fact_solutions_002",
        "fact_engineering_platform_004",
    ),
    "AI portfolio value realization and ROI": (
        "fact_solutions_001",
        "reb_slalom_nextgen_ai_solutions",
        "fact_engineering_platform_006",
    ),
    "Enterprise AI commercialization and margin expansion": (
        "fact_engineering_platform_006",
        "reb_slalom_nextgen_ai_solutions",
    ),
    "Scalable AI productization and delivery adoption": (
        "fact_engineering_platform_006",
        "fact_engineering_platform_004",
    ),
}
_NON_PARTNER_MISBOUND_PARTNER_FIDS: frozenset[str] = frozenset(
    {
        "reb_unify_hyperscaler_joint_solution_architecture",
        "fact_partnerships_gtm_004",
        "reb_slalom_ecosystem_accelerators",
        "fact_slalom_004",
        "metric_slalom_cloud_partner_cosell_initiatives",
        "metric_unify_hyperscaler_joint_solution_roadmaps",
    }
)
_BOARD_LEVEL_CLAIM_RE = re.compile(
    r"\bboard[- ]level\b|\bboard\s+technology\s+vision\b",
    re.IGNORECASE,
)
_BOARD_LEVEL_EXECUTIVE_REPLACEMENTS: Final[tuple[str, ...]] = (
    "Executive AI strategy and platform delivery",
    "C-suite AI strategy and stakeholder alignment",
    "Executive AI roadmap and delivery leadership",
)
_BOARD_LEVEL_PREFERRED_FACT_IDS: Final[tuple[str, ...]] = (
    "fact_exec_001",
    "skill_svp_it_strategy_innovation",
    "fact_engineering_platform_006",
)
_CREDIT_RISK_ML_TERM: Final[str] = "Credit adjudication and default risk analytics"
_CREDIT_RISK_ML_FACT_ID: Final[str] = "skill_credit_adjudication_default_risk"
_RETRIEVAL_CONTEXT_SIGNAL_TOKENS: Final[tuple[str, ...]] = (
    "knowledge",
    "grounding",
    "grounded",
    "graph",
    "graphrag",
    "retrieval",
    "context",
    "vector",
    "embedding",
    "search",
    "rag",
)
_POLICY_BOUND_BOUNDED_RE = re.compile(r"\bpolicy-bound\s+bounded\b", re.IGNORECASE)
_HYPHEN_STEM_TAUTOLOGY_RE = re.compile(
    r"\b([A-Za-z]+)-([A-Za-z]{4,})\s+\2(?:ed|ing|s)?\b",
    re.IGNORECASE,
)
_ADJACENT_DUP_WORD_RE = re.compile(r"\b([A-Za-z]{3,})\s+\1\b", re.IGNORECASE)


def clean_competency_term_tautologies(text: str) -> str:
    """Clean adjacent word-root tautologies such as 'Policy-bound bounded ...' cleanly."""
    s = " ".join(str(text or "").strip().split())
    if not s:
        return ""

    def _replace_policy_bound(match: re.Match[str]) -> str:
        raw = match.group(0)
        return "Policy-governed" if raw[:1].isupper() else "policy-governed"

    s = _POLICY_BOUND_BOUNDED_RE.sub(_replace_policy_bound, s)
    s = _HYPHEN_STEM_TAUTOLOGY_RE.sub(r"\1-\2", s)
    s = _ADJACENT_DUP_WORD_RE.sub(r"\1", s)
    return " ".join(s.split())


def has_non_partner_advisory_leak(text: str) -> bool:
    """Return True if a competency term leaks external partner/channel/licensing GTM phrasing."""
    low = " ".join(str(text or "").strip().lower().split())
    if not low:
        return False
    return any(phrase in low for phrase in _NON_PARTNER_LEAKED_PHRASES)


def has_ungrounded_board_level_claim(text: str, *, c0_proof_blob: str = "") -> bool:
    """Return True if a term claims 'board-level' / 'board technology vision' absent from c0_proof_blob."""
    raw = " ".join(str(text or "").strip().split())
    if not raw or not _BOARD_LEVEL_CLAIM_RE.search(raw):
        return False
    proof_low = " ".join(str(c0_proof_blob or "").strip().lower().split())
    if proof_low and ("board-level" in proof_low or "board technology vision" in proof_low):
        return False
    return True


def _sync_category_skills_mirror(cat: dict[str, Any]) -> None:
    if "skills" in cat and isinstance(cat.get("terms"), list):
        cat["skills"] = [
            str(t.get("text") or t.get("term") or "").strip()
            if isinstance(t, dict)
            else str(t or "").strip()
            for t in cat["terms"]
            if (
                str(t.get("text") or t.get("term") or "").strip()
                if isinstance(t, dict)
                else str(t or "").strip()
            )
        ]


def polish_executive_competency_categories(
    categories: list[dict[str, Any]],
    *,
    allowed_fact_ids: set[str] | None = None,
    forbidden_partner_fact_ids: set[str] | None = None,
    target_role_profile: str | None = None,
    c0_proof_blob: str | None = None,
) -> list[dict[str, Any]]:
    """Apply Wave 17 + Wave 22 deterministic executive polish cleanly and idempotently.

    1. Cleans adjacent word-root tautologies (e.g. 'Policy-bound bounded' -> 'Policy-governed')
       and replaces ungrounded 'board-level' / 'board technology vision' claims (when absent from
       c0_proof_blob) with verified C-suite/executive AI strategy & platform delivery phrasing.
    2. On non-partner profiles, ensures verified predictive credit-risk ML
       ('Credit adjudication and default risk analytics' -> skill_credit_adjudication_default_risk)
       is represented inside ccb_retrieval_context_engineering when available in allowed_fact_ids
       and not already emitted elsewhere, while preserving retrieval_context family coverage.
    3. On non-partner profiles, replaces leaked external partner/advisory/licensing/GTM phrasing
       inside ccb_partner_applied_ai_architecture (including allocated terms while preserving
       allocation_claim_unit_id and bound source_fact_id) with repetition-safe verified enterprise
       AI delivery / commercialization / value-realization terms backed strictly by allowed_fact_ids.
    """
    from apps_rg.runtime.sections.competencies_rigor import (
        check_competencies_keyword_repetition_limit,
    )

    if not isinstance(categories, list) or not categories:
        return categories

    allowed = {str(x).strip() for x in (allowed_fact_ids or set()) if str(x).strip()}
    forbidden_partner = {
        str(x).strip() for x in (forbidden_partner_fact_ids or set()) if str(x).strip()
    }
    eff_profile = str(target_role_profile or "").strip()
    is_non_partner_profile = bool(eff_profile) and eff_profile not in _PARTNER_TARGET_PROFILES
    proof_blob_str = str(c0_proof_blob or "")

    # 1. Unconditional tautology cleanup & ungrounded board-level claim replacement across all categories/terms
    for cat in categories:
        if not isinstance(cat, dict):
            continue
        cat_terms = [t for t in (cat.get("terms") or ()) if isinstance(t, dict)]
        for idx_t, term in enumerate(cat_terms):
            raw_txt = str(term.get("text") or term.get("term") or "").strip()
            if not raw_txt:
                continue
            cleaned_txt = clean_competency_term_tautologies(raw_txt)
            if cleaned_txt and cleaned_txt != raw_txt:
                term["text"] = cleaned_txt
                term["term"] = cleaned_txt
                raw_txt = cleaned_txt
            if has_ungrounded_board_level_claim(raw_txt, c0_proof_blob=proof_blob_str):
                other_lows = {
                    str(t.get("text") or t.get("term") or "").strip().lower()
                    for j, t in enumerate(cat_terms)
                    if j != idx_t
                }
                chosen_exec = ""
                for cand in _BOARD_LEVEL_EXECUTIVE_REPLACEMENTS:
                    if cand.lower() in other_lows:
                        continue
                    old_text, old_term = term.get("text"), term.get("term")
                    term["text"] = cand
                    term["term"] = cand
                    rep_ok, _ = check_competencies_keyword_repetition_limit(
                        categories, max_token_repeat=3
                    )
                    term["text"], term["term"] = old_text, old_term
                    if rep_ok:
                        chosen_exec = cand
                        break
                if not chosen_exec:
                    chosen_exec = next(
                        (
                            cand
                            for cand in _BOARD_LEVEL_EXECUTIVE_REPLACEMENTS
                            if cand.lower() not in other_lows
                        ),
                        _BOARD_LEVEL_EXECUTIVE_REPLACEMENTS[0],
                    )
                term["text"] = chosen_exec
                term["term"] = chosen_exec
                if not str(term.get("allocation_claim_unit_id") or "").strip():
                    exec_fids = [fid for fid in _BOARD_LEVEL_PREFERRED_FACT_IDS if fid in allowed][:2]
                    if exec_fids:
                        term["source_fact_id"] = exec_fids[0]
                        term["source_fact_ids"] = list(exec_fids)
                        cat_fids = [
                            str(f).strip()
                            for f in (cat.get("source_fact_ids") or [])
                            if str(f).strip()
                        ]
                        for ef in exec_fids:
                            if ef not in cat_fids:
                                cat_fids.append(ef)
                        cat["source_fact_ids"] = cat_fids
        _sync_category_skills_mirror(cat)

    if not is_non_partner_profile:
        return categories

    # 2. Deterministic predictive ML / credit-risk inclusion in ccb_retrieval_context_engineering
    if _CREDIT_RISK_ML_FACT_ID in allowed:
        has_credit_ml = False
        for cat in categories:
            if not isinstance(cat, dict):
                continue
            for term in cat.get("terms") or ():
                if not isinstance(term, dict):
                    continue
                t_blob = " ".join(
                    [
                        str(term.get("text") or term.get("term") or ""),
                        str(term.get("source_fact_id") or ""),
                        *(str(f) for f in (term.get("source_fact_ids") or [])),
                    ]
                ).lower()
                if any(
                    tok in t_blob
                    for tok in (
                        "credit adjudication",
                        "default risk",
                        "credit risk",
                        "predictive ml",
                        _CREDIT_RISK_ML_FACT_ID,
                    )
                ):
                    has_credit_ml = True
                    break
            if has_credit_ml:
                break

        if not has_credit_ml:
            ret_cat = next(
                (
                    c
                    for c in categories
                    if isinstance(c, dict)
                    and str(c.get("competency_bundle_id") or "").strip()
                    == "ccb_retrieval_context_engineering"
                ),
                None,
            )
            if isinstance(ret_cat, dict):
                ret_terms = [t for t in (ret_cat.get("terms") or []) if isinstance(t, dict)]
                if len(ret_terms) >= 2:
                    def _is_retrieval_signal_text(phrase: str) -> bool:
                        plow = phrase.lower()
                        return any(tok in plow for tok in _RETRIEVAL_CONTEXT_SIGNAL_TOKENS)

                    def _narrow_retrieval_priority(term: dict[str, Any]) -> tuple[int, int]:
                        plow = str(term.get("text") or term.get("term") or "").lower()
                        if "prompt assembly" in plow or "prompt" in plow:
                            return (0, len(plow))
                        if "context-aware" in plow or "retrieval" in plow:
                            return (1, len(plow))
                        if any(tok in plow for tok in ("search", "chunk", "index", "context")):
                            return (2, len(plow))
                        return (3, len(plow))

                    eligible_indices = [
                        idx
                        for idx, t in enumerate(ret_terms)
                        if not str(t.get("allocation_claim_unit_id") or "").strip()
                        and any(
                            _is_retrieval_signal_text(
                                str(other.get("text") or other.get("term") or "")
                            )
                            for j, other in enumerate(ret_terms)
                            if j != idx
                        )
                    ]
                    if eligible_indices:
                        replace_idx = min(
                            eligible_indices,
                            key=lambda i: _narrow_retrieval_priority(ret_terms[i]),
                        )
                        replacement_term: dict[str, Any] = {
                            "text": _CREDIT_RISK_ML_TERM,
                            "term": _CREDIT_RISK_ML_TERM,
                            "source_fact_id": _CREDIT_RISK_ML_FACT_ID,
                            "source_fact_ids": [_CREDIT_RISK_ML_FACT_ID],
                            "support_class": "FACT_ONLY",
                        }
                        ret_terms[replace_idx] = replacement_term
                        ret_cat["terms"] = ret_terms
                        cat_fids = [
                            str(f).strip()
                            for f in (ret_cat.get("source_fact_ids") or [])
                            if str(f).strip()
                        ]
                        if _CREDIT_RISK_ML_FACT_ID not in cat_fids:
                            cat_fids.append(_CREDIT_RISK_ML_FACT_ID)
                        ret_cat["source_fact_ids"] = cat_fids
                        _sync_category_skills_mirror(ret_cat)

    # 3. Replace leaked external partner/advisory phrasing in non-partner ccb_partner_applied_ai_architecture
    partner_cat = next(
        (
            c
            for c in categories
            if isinstance(c, dict)
            and str(c.get("competency_bundle_id") or "").strip()
            == "ccb_partner_applied_ai_architecture"
        ),
        None,
    )
    if isinstance(partner_cat, dict):
        p_terms = [t for t in (partner_cat.get("terms") or []) if isinstance(t, dict)]
        fallback_allowed = [
            fid
            for fid in sorted(allowed)
            if fid.startswith(("fact_", "exp_", "bul_", "reb_"))
        ] or sorted(allowed)
        partner_safe_fids = _partner_safe_fallback_fact_ids(
            fallback_allowed, forbidden_partner
        )
        mutated_partner = False
        for idx, term in enumerate(p_terms):
            has_alloc_uid = bool(str(term.get("allocation_claim_unit_id") or "").strip())
            raw_txt = str(term.get("text") or term.get("term") or "").strip()
            if not has_non_partner_advisory_leak(raw_txt):
                continue
            other_lows = {
                str(t.get("text") or t.get("term") or "").strip().lower()
                for j, t in enumerate(p_terms)
                if j != idx
            }
            candidate_pool = (
                _NON_PARTNER_ALLOCATED_COMMERCIAL_REPLACEMENTS
                if has_alloc_uid
                else _NON_PARTNER_COMMERCIAL_REPLACEMENTS
            )
            chosen = ""
            for cand in candidate_pool:
                if cand.lower() in other_lows:
                    continue
                old_text, old_term = term.get("text"), term.get("term")
                term["text"] = cand
                term["term"] = cand
                rep_ok, _ = check_competencies_keyword_repetition_limit(
                    categories, max_token_repeat=3
                )
                term["text"], term["term"] = old_text, old_term
                if rep_ok:
                    chosen = cand
                    break
            if not chosen:
                chosen = next(
                    (
                        cand
                        for cand in candidate_pool
                        if cand.lower() not in other_lows
                    ),
                    candidate_pool[0],
                )
            term["text"] = chosen
            term["term"] = chosen
            if not has_alloc_uid:
                mapped_fids = [
                    fid
                    for fid in _NON_PARTNER_COMMERCIAL_FACT_MAP.get(chosen, ())
                    if (not allowed or fid in allowed)
                    and fid not in forbidden_partner
                    and not is_forbidden_partner_root_id(fid)
                ]
                existing_non_partner_fids = [
                    str(f).strip()
                    for f in ([term.get("source_fact_id"), *(term.get("source_fact_ids") or [])])
                    if str(f).strip()
                    and (not allowed or str(f).strip() in allowed)
                    and str(f).strip() not in forbidden_partner
                    and not is_forbidden_partner_root_id(str(f).strip())
                    and str(f).strip() not in _NON_PARTNER_MISBOUND_PARTNER_FIDS
                ]
                valid_fids = mapped_fids[:2] or existing_non_partner_fids or list(partner_safe_fids[:2])
                if valid_fids:
                    dedup_fids = list(dict.fromkeys(valid_fids))
                    term["source_fact_id"] = dedup_fids[0]
                    term["source_fact_ids"] = dedup_fids
                    cat_fids = [
                        str(f).strip()
                        for f in (partner_cat.get("source_fact_ids") or [])
                        if str(f).strip()
                    ]
                    for df in dedup_fids:
                        if df not in cat_fids:
                            cat_fids.append(df)
                    partner_cat["source_fact_ids"] = cat_fids
            mutated_partner = True
        if mutated_partner:
            partner_cat["terms"] = p_terms
            _sync_category_skills_mirror(partner_cat)

    return categories
_BUNDLE_REPLENISH_TERMS: dict[str, tuple[str, ...]] = {
    "ccb_agentic_platforms": (
        "Multi-agent orchestration with managed checkpoints",
        "Sandboxed agent tool execution controls",
        "Governed agentic execution platform boundaries",
    ),
    "ccb_retrieval_context_engineering": (
        "Predictive ML and credit risk adjudication",
        "Enterprise knowledge graph and AI grounding",
        "Evidence-grounded AI decision support workflows",
    ),
    "ccb_llmops_reliability": (
        "Automated AI evaluation and quality assurance",
        "AI CI/CD, observability, and production reliability",
        "Confidence-calibrated human oversight for AI workflows",
    ),
    "ccb_engineering_leadership": (
        "Scaling ML and AI engineering organizations",
        "C-suite AI strategy and stakeholder alignment",
        "Regulatory IT modernization and architecture leadership",
    ),
    "ccb_partner_applied_ai_architecture": (
        "Enterprise AI commercialization and margin expansion",
        "Value-modeled AI product lifecycle and ROI",
        "Enterprise AI portfolio adoption and delivery scale",
    ),
    "ccb_distributed_systems_engineering": (
        "Real-time streaming risk-scoring pipelines",
        "Hybrid-cloud DevSecOps and release security",
        "Legacy-system dependency mapping and modernization",
    ),
    "ccb_platform_productization": (
        "Reusable enterprise AI platform services",
        "Standardized lab-to-production AI delivery lifecycle",
        "Regulated financial-services AI and cloud solutions",
    ),
}


def has_forbidden_competency_jargon(text: str) -> bool:
    """Return True if a competency term contains opaque internal pipeline or blueprint jargon."""
    low = " ".join(str(text or "").strip().lower().split())
    if not low:
        return False
    return any(phrase in low for phrase in _FORBIDDEN_COMPETENCY_INTERNAL_JARGON_PHRASES)


def is_actuarial_quant_risk_term(
    term: dict[str, Any],
    assignment: dict[str, Any] | None = None,
) -> bool:
    """Return True if a competency term belongs to actuarial, derivatives/Greek hedging, solvency, or credit risk."""
    assign = assignment or {}
    blob = " ".join(
        [
            str(term.get("text") or term.get("term") or ""),
            str(term.get("source_fact_id") or ""),
            *(str(f) for f in (term.get("source_fact_ids") or [])),
            *(str(s) for s in (term.get("source_skill_ids") or term.get("graph_skill_node_ids") or [])),
            str(assign.get("skill_id") or ""),
            str(assign.get("root_id") or ""),
            str(assign.get("fact_id") or ""),
        ]
    ).lower()
    return bool(_ACTUARIAL_QUANT_DOMAIN_RE.search(blob))


def is_enterprise_risk_bcbs_term(
    term: dict[str, Any],
    assignment: dict[str, Any] | None = None,
) -> bool:
    """Return True if a term covers BCBS 239 lineage, three-lines-of-defense, or enterprise risk controls."""
    assign = assignment or {}
    blob = " ".join(
        [
            str(term.get("text") or term.get("term") or ""),
            str(term.get("source_fact_id") or ""),
            *(str(f) for f in (term.get("source_fact_ids") or [])),
            *(str(s) for s in (term.get("source_skill_ids") or term.get("graph_skill_node_ids") or [])),
            str(assign.get("skill_id") or ""),
            str(assign.get("root_id") or ""),
        ]
    ).lower()
    return any(tok in blob for tok in _ENTERPRISE_RISK_BCBS_TOKENS)


def is_engineering_leadership_misrouted_cloud_security_term(
    term: dict[str, Any],
    assignment: dict[str, Any] | None = None,
) -> tuple[bool, str]:
    """Return (True, preferred_bundle_id) when a term is cloud-infrastructure strategy or insurer security/standards readiness."""
    assign = assignment or {}
    blob = " ".join(
        [
            str(term.get("text") or term.get("term") or ""),
            str(term.get("source_fact_id") or ""),
            *(str(f) for f in (term.get("source_fact_ids") or [])),
            *(str(s) for s in (term.get("source_skill_ids") or term.get("graph_skill_node_ids") or [])),
            str(assign.get("skill_id") or ""),
            str(assign.get("root_id") or ""),
        ]
    ).lower()
    if any(tok in blob for tok in _ENGINEERING_LEADERSHIP_MISROUTED_CLOUD_TOKENS):
        return True, "ccb_distributed_systems_engineering"
    if any(tok in blob for tok in _ENGINEERING_LEADERSHIP_MISROUTED_SECURITY_TOKENS):
        return True, "ccb_runtime_governance"
    return False, ""


# Evidence ids and term wording that back the "Model Risk" governance header variant.
_MODEL_RISK_EVIDENCE_IDS: Final[frozenset[str]] = frozenset({"fact_governance_005", "skill_risk_model_risk", "bul_ibm_002"})
_MODEL_RISK_TEXT_MARKERS: Final[tuple[str, ...]] = ("model risk", "model-risk", "model explainability", "model-explainability")


def category_units_evidence_model_risk(terms: Any) -> bool:
    """True when a category's own terms name model risk / model explainability or cite model-risk evidence."""
    for term in terms:
        text = str(term.get("text") or term.get("term") or "").lower()
        if any(marker in text for marker in _MODEL_RISK_TEXT_MARKERS):
            return True
        cited = [
            str(term.get("source_fact_id") or ""),
            *(str(f) for f in term.get("source_fact_ids") or []),
            *(str(s) for s in term.get("source_skill_ids") or []),
        ]
        if any(c.strip().lower() in _MODEL_RISK_EVIDENCE_IDS for c in cited):
            return True
    return False


def category_supports_model_risk_header(
    categories: list[dict[str, Any]],
    *,
    allowed_ids: set[str] | None = None,
    target_role_profile: str = "",
    fact_rows_blob: str = "",
) -> bool:
    """Return True only when explicit model-risk or model-explainability evidence backs the header."""
    all_terms = [t for c in categories or () if isinstance(c, dict) for t in c.get("terms") or () if isinstance(t, dict)]
    if all_terms and all(str(t.get("allocation_claim_unit_id") or "").strip() for t in all_terms):
        # Allocated-only section: the header must describe the governance category's own units, not
        # model-risk evidence that is merely allowed elsewhere in the run.
        return category_units_evidence_model_risk(
            t
            for c in categories or ()
            if isinstance(c, dict) and str(c.get("competency_bundle_id") or "").strip() == "ccb_runtime_governance"
            for t in c.get("terms") or ()
            if isinstance(t, dict)
        )
    if str(target_role_profile or "").strip() == "insurance_agentic_ai" and not fact_rows_blob:
        return True
    ids = {str(x).strip().lower() for x in (allowed_ids or set()) if str(x).strip()}
    for cat in categories or ():
        if not isinstance(cat, dict):
            continue
        for f in cat.get("source_fact_ids") or ():
            ids.add(str(f).strip().lower())
        for t in cat.get("terms") or ():
            if isinstance(t, dict):
                if t.get("source_fact_id"):
                    ids.add(str(t["source_fact_id"]).strip().lower())
                for f in t.get("source_fact_ids") or ():
                    ids.add(str(f).strip().lower())
                for s in t.get("source_skill_ids") or ():
                    ids.add(str(s).strip().lower())
                t_low = str(t.get("text") or t.get("term") or "").lower()
                if "model risk" in t_low or "model-risk" in t_low or "model explainability" in t_low:
                    return True
    if ids & _MODEL_RISK_EVIDENCE_IDS:
        return True
    if fact_rows_blob:
        blob_low = fact_rows_blob.lower()
        return "model risk" in blob_low or "model-risk" in blob_low or "model-explainability" in blob_low
    return str(target_role_profile or "").strip() != "banking_model_risk_ai"


def category_units_evidence_hpc(terms: Any) -> bool:
    """True when a category's own terms name stochastic / HPC compute or cite HPC facts."""
    for term in terms:
        text = str(term.get("text") or term.get("term") or "").lower()
        if any(k in text for k in ("stochastic", "high-performance compute", "hpc")):
            return True
        cited = [str(term.get("source_fact_id") or ""), *(str(f) for f in term.get("source_fact_ids") or [])]
        if any(f.lower().startswith(("exp_early_career_", "reb_early_career_", "fact_quant_hpc_")) for f in cited):
            return True
    return False


def category_supports_hpc_header(
    categories: list[dict[str, Any]],
    *,
    allowed_ids: set[str] | None = None,
    target_role_profile: str = "",
) -> bool:
    """Return True only when stochastic / early-career / dedicated HPC compute facts back the HPC header."""
    all_terms = [t for c in categories or () if isinstance(c, dict) for t in c.get("terms") or () if isinstance(t, dict)]
    if all_terms and all(str(t.get("allocation_claim_unit_id") or "").strip() for t in all_terms):
        # Allocated-only section: the header must describe the cloud category's own units, not
        # HPC evidence that is merely allowed elsewhere in the run.
        return category_units_evidence_hpc(
            t
            for c in categories or ()
            if isinstance(c, dict) and str(c.get("competency_bundle_id") or "").strip() == "ccb_distributed_systems_engineering"
            for t in c.get("terms") or ()
            if isinstance(t, dict)
        )
    if str(target_role_profile or "").strip() == "insurance_agentic_ai":
        return True
    ids = {str(x).strip().lower() for x in (allowed_ids or set()) if str(x).strip()}
    for cat in categories or ():
        if not isinstance(cat, dict):
            continue
        for f in cat.get("source_fact_ids") or ():
            ids.add(str(f).strip().lower())
        for t in cat.get("terms") or ():
            if isinstance(t, dict):
                if t.get("source_fact_id"):
                    ids.add(str(t["source_fact_id"]).strip().lower())
                for f in t.get("source_fact_ids") or ():
                    ids.add(str(f).strip().lower())
                if str(cat.get("competency_bundle_id") or "").strip() == "ccb_distributed_systems_engineering":
                    t_low = str(t.get("text") or t.get("term") or "").lower()
                    if any(k in t_low for k in ("stochastic", "high-performance compute", "hpc")):
                        return True
    if any(
        fid.startswith(("exp_early_career_", "reb_early_career_", "fact_quant_hpc_")) or fid == "bul_ibm_001"
        for fid in ids
    ):
        return True
    return str(target_role_profile or "").strip() != "banking_model_risk_ai"


def align_competency_category_display_labels(
    parsed: dict[str, Any],
    *,
    target_role_profile: str | None = None,
    allowed_fact_ids: set[str] | None = None,
) -> dict[str, Any]:
    """Align reader-facing resume_display_label for actuarial/quant categories and non-partner applied AI.

    The governed header a category gets keeps only the facets its own skills back
    (``competency_category_labels.apply_backed_category_header``); a header with no backed facet is
    dropped so the category shows its taxonomy label. In an allocated-only section the header follows
    the units' graph wording, never the writer's phrasing, so the Skills prompt can state the same
    header before generation (``allocated_competency_category_headers``).
    """
    from apps_rg.runtime.sections.competency_category_labels import (
        apply_backed_category_header,
        drop_repeated_category_headers,
        skill_graph_wording,
    )

    if not isinstance(parsed, dict):
        return parsed
    sfp = parsed.get("selected_fact_plan") if isinstance(parsed.get("selected_fact_plan"), dict) else {}
    eff_profile = str(
        target_role_profile
        or parsed.get("target_role_profile")
        or (sfp.get("target_role_profile") if isinstance(sfp, dict) else "")
        or ""
    ).strip()
    is_non_partner_profile = bool(eff_profile) and eff_profile not in _PARTNER_TARGET_PROFILES

    def _decision_term(term: dict[str, Any]) -> dict[str, Any]:
        wording = " | ".join(
            w for w in (skill_graph_wording(sid) for sid in term.get("source_skill_ids") or ()) if w
        )
        return {**term, "text": wording, "term": wording} if wording else term

    for surf_key in ("categories", "competencies"):
        cats = parsed.get(surf_key)
        if not isinstance(cats, list):
            continue
        all_terms = [t for c in cats if isinstance(c, dict) for t in c.get("terms") or [] if isinstance(t, dict)]
        allocated_only = bool(all_terms) and all(str(t.get("allocation_claim_unit_id") or "").strip() for t in all_terms)
        # Allocated-only: decide headers on the units' graph wording (what the prompt saw), not the
        # writer's phrasing, so the header the prompt states is the header the section gets.
        decision_cats = [
            {**c, "terms": [_decision_term(t) for t in c.get("terms") or [] if isinstance(t, dict)]}
            if allocated_only and isinstance(c, dict)
            else c
            for c in cats
        ]
        supports_model_risk = category_supports_model_risk_header(
            decision_cats,
            allowed_ids=allowed_fact_ids,
            target_role_profile=eff_profile,
        )
        supports_hpc = category_supports_hpc_header(
            decision_cats,
            allowed_ids=allowed_fact_ids,
            target_role_profile=eff_profile,
        )
        for cat, decision_cat in zip(cats, decision_cats):
            if not isinstance(cat, dict):
                continue
            _align_one_category_header(
                cat,
                [t for t in (decision_cat.get("terms") or []) if isinstance(t, dict)],
                eff_profile=eff_profile,
                is_non_partner_profile=is_non_partner_profile,
                supports_model_risk=supports_model_risk,
                supports_hpc=supports_hpc,
            )
            apply_backed_category_header(cat)
        drop_repeated_category_headers(cats)
    return parsed


def _align_one_category_header(
    cat: dict[str, Any],
    terms: list[dict[str, Any]],
    *,
    eff_profile: str,
    is_non_partner_profile: bool,
    supports_model_risk: bool,
    supports_hpc: bool,
) -> None:
    """The governed header variant for one category (before facet backing)."""
    bid = str(cat.get("competency_bundle_id") or "").strip()
    if bid == "ccb_partner_applied_ai_architecture" and is_non_partner_profile:
        cat["resume_display_label"] = _NON_PARTNER_APPLIED_AI_DISPLAY_LABEL
        return
    if terms:
        quant_count = sum(1 for t in terms if is_actuarial_quant_risk_term(t))
        if quant_count >= 2 or (quant_count >= 1 and quant_count * 2 >= len(terms)):
            cat["resume_display_label"] = _ACTUARIAL_QUANT_DISPLAY_LABEL
            return
        if (
            bid == "ccb_platform_productization"
            and quant_count == 0
            and (
                is_non_partner_profile
                or str(cat.get("resume_display_label") or "").strip() == _ACTUARIAL_QUANT_DISPLAY_LABEL
            )
        ):
            cat["resume_display_label"] = (
                _NON_ACTUARIAL_PRODUCTIZATION_DISPLAY_LABEL
                if is_non_partner_profile and str(eff_profile) != "insurance_agentic_ai"
                else "Platform Productization & Commercialization"
            )
            return
    if bid == "ccb_runtime_governance" and eff_profile not in _PARTNER_TARGET_PROFILES:
        cat["resume_display_label"] = (
            _RUNTIME_GOVERNANCE_DISPLAY_LABEL
            if supports_model_risk
            else _RUNTIME_ENTERPRISE_RISK_DISPLAY_LABEL
        )
    elif bid == "ccb_distributed_systems_engineering" and eff_profile not in _PARTNER_TARGET_PROFILES:
        cat["resume_display_label"] = (
            _DISTRIBUTED_CLOUD_DISPLAY_LABEL
            if supports_hpc
            else _DISTRIBUTED_CLOUD_DEVSECOPS_DISPLAY_LABEL
        )
    elif bid in _SEMANTIC_BUNDLE_DISPLAY_LABELS and eff_profile not in _PARTNER_TARGET_PROFILES:
        cat["resume_display_label"] = _SEMANTIC_BUNDLE_DISPLAY_LABELS[bid]


def allocated_competency_category_headers(
    allocation_rows: list[dict[str, Any]],
    *,
    target_role_profile: str | None = None,
    allowed_fact_ids: set[str] | None = None,
) -> dict[str, str]:
    """The header each allocated bundle's category gets (bundle id -> header; "" = taxonomy label).

    Runs the same alignment the section gets after generation on the units themselves, so the Skills
    prompt states exactly the header the section will carry.
    """
    by_bundle: dict[str, list[dict[str, Any]]] = {}
    for row in allocation_rows or ():
        if isinstance(row, dict) and str(row.get("competency_bundle_id") or "").strip():
            by_bundle.setdefault(str(row["competency_bundle_id"]).strip(), []).append(row)
    cats = [
        {
            "competency_bundle_id": bundle_id,
            "terms": [
                {
                    "text": "",
                    "allocation_claim_unit_id": str(row.get("claim_unit_id") or ""),
                    "source_skill_ids": [str(row.get("skill_id") or "")],
                    "source_fact_id": str(row.get("fact_id") or ""),
                    "source_fact_ids": [str(row.get("fact_id") or "")] if row.get("fact_id") else [],
                }
                for row in rows
            ],
        }
        for bundle_id, rows in by_bundle.items()
    ]
    aligned = align_competency_category_display_labels(
        {"competencies": cats},
        target_role_profile=target_role_profile,
        allowed_fact_ids=allowed_fact_ids,
    )
    return {
        str(cat["competency_bundle_id"]): str(cat.get("resume_display_label") or "")
        for cat in aligned.get("competencies") or []
    }


def assemble_allocated_only_competencies(
    paths: list[Any],
    merged_parsed: dict[str, Any],
    allocation_assignments: list[dict[str, Any]],
) -> dict[str, Any]:
    """Allocated-only competencies: each category is exactly its bundle's allocated units.

    The phrase for a unit is the model-authored term carrying that unit id, taken from the merged
    selection first and then from any self-consistency path (the governed baseline path, built from
    the units' graph-authored surfaces, is the last resort). Terms without an allocated unit id are
    not carried. A unit no path phrased stays absent so reconciliation and X2 fail closed.
    """
    units = sorted(
        (
            row
            for row in allocation_assignments
            if isinstance(row, dict)
            and str(row.get("section_id") or "competencies") == "competencies"
            and str(row.get("competency_bundle_id") or "").strip()
        ),
        key=lambda row: str(row.get("claim_unit_id") or ""),
    )
    unit_by_id = {str(u.get("claim_unit_id") or ""): u for u in units}

    def _categories_of(parsed: Any) -> list[dict[str, Any]]:
        if not isinstance(parsed, dict):
            return []
        return [c for c in (parsed.get("competencies") or parsed.get("categories") or []) if isinstance(c, dict)]

    sources: list[list[dict[str, Any]]] = [_categories_of(merged_parsed)]
    baseline_sources: list[list[dict[str, Any]]] = []
    for path in paths or []:
        parsed = getattr(path, "parsed", None)
        target = baseline_sources if isinstance(parsed, dict) and parsed.get("candidate_origin") == "governed_required_bundle_baseline" else sources
        target.append(_categories_of(parsed))
    sources.extend(baseline_sources)

    phrased: dict[str, dict[str, Any]] = {}
    category_shell: dict[str, dict[str, Any]] = {}
    for cats in sources:
        for cat in cats:
            bundle_id = str(cat.get("competency_bundle_id") or "").strip()
            if bundle_id and bundle_id not in category_shell:
                category_shell[bundle_id] = cat
            for term in cat.get("terms") or []:
                if not isinstance(term, dict):
                    continue
                unit_id = str(term.get("allocation_claim_unit_id") or "").strip()
                if unit_id in unit_by_id and unit_id not in phrased:
                    phrased[unit_id] = term

    from apps_rg.runtime.sections.competency_capability_evidence import (
        visible_graph_surface_taxonomy_for_bundle,
    )

    assembled: list[dict[str, Any]] = []
    for bundle_id in dict.fromkeys(str(u["competency_bundle_id"]).strip() for u in units):
        shell = copy.deepcopy(category_shell.get(bundle_id) or {})
        if not shell:
            taxonomy_id, taxonomy_label = visible_graph_surface_taxonomy_for_bundle(bundle_id)
            shell = {"category_id": taxonomy_id, "category_label": taxonomy_label, "competency_bundle_id": bundle_id}
        shell["competency_bundle_id"] = bundle_id
        terms: list[dict[str, Any]] = []
        for unit in (u for u in units if str(u["competency_bundle_id"]).strip() == bundle_id):
            unit_id = str(unit.get("claim_unit_id") or "")
            found = phrased.get(unit_id)
            if not found:
                continue
            term = copy.deepcopy(found)
            fid = str(unit.get("fact_id") or "").strip()
            sid = str(unit.get("skill_id") or "").strip()
            term["allocation_claim_unit_id"] = unit_id
            term["source_skill_ids"] = [sid] if sid else []
            term["graph_skill_node_ids"] = [sid] if sid else []
            if fid:
                term["source_fact_id"] = fid
                term["source_fact_ids"] = [fid]
            terms.append(term)
        shell["terms"] = terms
        shell["allocation_claim_unit_ids"] = [str(t["allocation_claim_unit_id"]) for t in terms]
        shell["graph_skill_node_ids"] = sorted({s for t in terms for s in t.get("source_skill_ids") or []})
        shell["source_fact_ids"] = sorted({f for t in terms for f in t.get("source_fact_ids") or []})
        _sync_category_skills_mirror(shell)
        assembled.append(shell)

    out = dict(merged_parsed)
    out["competencies"] = assembled
    out["categories"] = copy.deepcopy(assembled)
    out["allocated_only_assembly"] = {
        "allocated_unit_count": len(units),
        "phrased_unit_count": sum(len(c["terms"]) for c in assembled),
        "unphrased_unit_ids": sorted(u for u in unit_by_id if u not in phrased),
    }
    return out


def preserve_allocated_competency_terms_in_merged(
    paths: list[Any],
    merged_parsed: dict[str, Any],
    *,
    allowed_fact_ids: set[str] | None = None,
    allocation_assignments: list[dict[str, Any]] | None = None,
    forbidden_partner_fact_ids: set[str] | None = None,
    target_role_profile: str | None = None,
    c0_proof_blob: str | None = None,
) -> dict[str, Any]:
    """Preserve model-authored allocated claim-unit terms and enforce category-to-term coherence.

    Retains every verbatim model-authored allocated term (``competencies:skill:NN``), relocates
    InsurTech/EY roots out of ``ccb_partner_applied_ai_architecture``, relocates actuarial/quantitative/
    derivatives/credit-risk terms out of AI/LLMOps bundles into a semantically coherent category,
    relocates BCBS 239 / enterprise risk controls out of ``ccb_engineering_leadership`` into
    ``ccb_runtime_governance``, strips held internal C03 skill IDs, and aligns reader-facing
    ``resume_display_label`` headers so no domain skill lands under a mismatched category label.
    """
    from apps_rg.runtime.sections.competency_capability_evidence import (
        is_held_internal_competency_skill_id,
    )

    categories = [
        copy.deepcopy(c)
        for c in (merged_parsed.get("competencies") or merged_parsed.get("categories") or [])
        if isinstance(c, dict)
    ]
    if not categories:
        return merged_parsed
    if any(
        str(row.get("competency_bundle_id") or "").strip()
        for row in allocation_assignments or ()
        if isinstance(row, dict)
    ):
        return assemble_allocated_only_competencies(paths, merged_parsed, allocation_assignments or [])

    allowed = {str(x).strip() for x in (allowed_fact_ids or set()) if str(x).strip()}
    forbidden_partner = {
        str(x).strip() for x in (forbidden_partner_fact_ids or set()) if str(x).strip()
    }
    assignment_by_unit: dict[str, dict[str, Any]] = {}
    assignment_by_skill: dict[str, dict[str, Any]] = {}
    for row in allocation_assignments or ():
        if not isinstance(row, dict):
            continue
        if str(row.get("section_id") or "").strip() not in ("", "competencies"):
            continue
        cuid = str(row.get("claim_unit_id") or "").strip()
        skid = str(row.get("skill_id") or "").strip()
        if cuid:
            assignment_by_unit[cuid] = row
        if skid and skid not in assignment_by_skill:
            assignment_by_skill[skid] = row

    def _term_forbids_partner_bundle(term: dict[str, Any], uid: str) -> bool:
        assignment = assignment_by_unit.get(uid) or {}
        candidates = [
            str(term.get("source_fact_id") or "").strip(),
            *(str(f).strip() for f in (term.get("source_fact_ids") or [])),
            str(assignment.get("fact_id") or "").strip(),
            str(assignment.get("root_id") or "").strip(),
            str(assignment.get("role_episode_bundle_id") or "").strip(),
            str(assignment.get("skill_id") or "").strip(),
            *(str(s).strip() for s in (term.get("source_skill_ids") or term.get("graph_skill_node_ids") or [])),
        ]
        return any(
            cid and (cid in forbidden_partner or is_forbidden_partner_root_id(cid))
            for cid in candidates
        )

    def _term_is_actuarial_quant_domain(term: dict[str, Any], uid: str = "") -> bool:
        return is_actuarial_quant_risk_term(term, assignment_by_unit.get(uid) or {})

    def _pick_replenish_fact_ids(bundle_id: str, cat: dict[str, Any]) -> list[str]:
        if bundle_id == "ccb_agentic_platforms":
            preferred = [
                "fact_engineering_platform_001",
                "reb_unify_agentic_platform_architecture",
                "reb_unify_regulated_enterprise_ai_governance",
                "fact_governance_005",
                "skill_hitl_escalation_architecture",
            ]
        elif bundle_id == "ccb_llmops_reliability":
            preferred = [
                "fact_engineering_platform_003",
                "fact_engineering_platform_004",
                "reb_slalom_governed_runtime_scaling",
                "fact_slalom_010",
                "skill_confidence_based_escalation",
                "reb_unify_regulated_enterprise_ai_governance",
                "fact_governance_005",
            ]
        elif bundle_id == "ccb_retrieval_context_engineering":
            preferred = [
                "skill_credit_adjudication_default_risk",
                "fact_slalom_009",
                "fact_solutions_002",
                "skill_graph_aware_relationship_grounding",
                "reb_unify_regulated_enterprise_ai_governance",
            ]
        elif bundle_id == "ccb_partner_applied_ai_architecture":
            preferred = [
                "fact_engineering_platform_006",
                "fact_solutions_001",
                "fact_solutions_002",
                "reb_unify_regulated_enterprise_ai_governance",
                "fact_governance_005",
            ]
        elif bundle_id == "ccb_engineering_leadership":
            preferred = [
                "fact_exec_001",
                "fact_engineering_platform_006",
                "fact_consulting_001",
                "reb_unify_regulated_enterprise_ai_governance",
                "fact_governance_005",
                "reb_ey_erm_risk_governance",
            ]
        else:
            preferred = [
                "reb_unify_regulated_enterprise_ai_governance",
                "fact_governance_005",
            ]
        picked = [fid for fid in preferred if (not allowed or fid in allowed)]
        if not picked:
            picked = [
                str(f).strip()
                for f in (cat.get("source_fact_ids") or [])
                if str(f).strip()
                and not str(f).strip().startswith(("reb_early_career_", "exp_early_career_", "fact_quant_"))
                and (not allowed or str(f).strip() in allowed)
            ]
        return picked[:2]

    def _replenish_category_terms(cat: dict[str, Any], *, min_terms: int = 3) -> None:
        bid = str(cat.get("competency_bundle_id") or "").strip()
        candidates = _BUNDLE_REPLENISH_TERMS.get(bid)
        if not candidates:
            return
        terms = list(cat.get("terms") or [])
        if len(terms) >= min_terms:
            return
        existing_low = {
            str(t.get("text") or t.get("term") or "").strip().lower()
            for t in terms
            if isinstance(t, dict)
        }
        fact_ids = _pick_replenish_fact_ids(bid, cat)

        def _pick_phrase_fact(phrase_text: str) -> list[str]:
            plow = phrase_text.lower()
            if "credit" in plow:
                cand_prefs = ("skill_credit_adjudication_default_risk", "fact_solutions_002")
            elif any(tok in plow for tok in ("knowledge", "grounding", "grounded")):
                cand_prefs = ("fact_slalom_009", "skill_graph_aware_relationship_grounding", "fact_solutions_002")
            elif any(tok in plow for tok in ("commercialization", "margin", "business impact")):
                cand_prefs = ("fact_engineering_platform_006", "fact_solutions_001")
            elif any(tok in plow for tok in ("roi", "value-modeled")):
                cand_prefs = ("fact_solutions_001", "fact_engineering_platform_006", "fact_solutions_002")
            elif any(tok in plow for tok in ("evaluation", "ci/cd", "observability", "reliability")):
                cand_prefs = ("fact_engineering_platform_003", "fact_engineering_platform_004", "reb_slalom_governed_runtime_scaling")
            elif any(tok in plow for tok in ("confidence", "oversight")):
                cand_prefs = ("fact_slalom_010", "skill_confidence_based_escalation", "reb_unify_regulated_enterprise_ai_governance")
            elif any(tok in plow for tok in ("scaling ml", "engineering organizations")):
                cand_prefs = ("fact_engineering_platform_006", "fact_exec_001")
            elif "c-suite" in plow:
                cand_prefs = ("fact_exec_001", "fact_consulting_001")
            elif "streaming risk-scoring" in plow:
                cand_prefs = ("fact_data_analytics_003", "reb_ibm_devsecops_release_resilience")
            elif "devsecops" in plow:
                cand_prefs = ("reb_ibm_devsecops_release_resilience", "fact_data_analytics_003")
            elif "cost optimization" in plow or "microservices" in plow:
                cand_prefs = ("fact_revenue_ops_004", "fact_engineering_platform_002")
            elif "lab-to-production" in plow:
                cand_prefs = ("fact_engineering_platform_004", "fact_engineering_platform_006")
            elif "reusable enterprise ai" in plow:
                cand_prefs = ("fact_engineering_platform_006", "fact_engineering_platform_004")
            elif "regulated financial-services" in plow:
                cand_prefs = ("fact_solutions_002", "fact_engineering_platform_006")
            else:
                cand_prefs = ()
            for fid in cand_prefs:
                if not allowed or fid in allowed:
                    return [fid]
            return list(fact_ids[:1])

        used_fids: list[str] = []
        for phrase in candidates:
            if len(terms) >= min_terms:
                break
            if phrase.lower() in existing_low:
                continue
            new_term: dict[str, Any] = {
                "text": phrase,
                "term": phrase,
                "support_class": "FACT_ONLY",
            }
            phrase_fids = _pick_phrase_fact(phrase)
            if phrase_fids:
                new_term["source_fact_id"] = phrase_fids[0]
                new_term["source_fact_ids"] = list(phrase_fids)
                for fid in phrase_fids:
                    if fid not in used_fids:
                        used_fids.append(fid)
            terms.append(new_term)
            existing_low.add(phrase.lower())
        cat["terms"] = terms
        if used_fids or fact_ids:
            cat_fids = [str(f).strip() for f in (cat.get("source_fact_ids") or []) if str(f).strip()]
            for fid in (used_fids or fact_ids):
                if fid not in cat_fids:
                    cat_fids.append(fid)
            cat["source_fact_ids"] = cat_fids

    def _prune_category_after_relocation(
        cat: dict[str, Any],
        relocated_terms: list[dict[str, Any]],
        relocated_uids: set[str],
    ) -> None:
        kept_fids: set[str] = set()
        kept_sids: set[str] = set()
        for t in cat.get("terms") or ():
            if not isinstance(t, dict):
                continue
            for fid in [t.get("source_fact_id"), *(t.get("source_fact_ids") or [])]:
                if str(fid or "").strip():
                    kept_fids.add(str(fid).strip())
            for sid in (t.get("source_skill_ids") or []) + (t.get("graph_skill_node_ids") or []):
                if str(sid or "").strip():
                    kept_sids.add(str(sid).strip())
        removed_fids: set[str] = set()
        removed_sids: set[str] = set()
        for t in relocated_terms:
            for fid in [t.get("source_fact_id"), *(t.get("source_fact_ids") or [])]:
                if str(fid or "").strip():
                    removed_fids.add(str(fid).strip())
            for sid in (t.get("source_skill_ids") or []) + (t.get("graph_skill_node_ids") or []):
                if str(sid or "").strip():
                    removed_sids.add(str(sid).strip())
            uid = str(t.get("allocation_claim_unit_id") or "").strip()
            assign = assignment_by_unit.get(uid) or {}
            for extra_f in (assign.get("fact_id"), assign.get("root_id"), assign.get("role_episode_bundle_id")):
                if str(extra_f or "").strip():
                    removed_fids.add(str(extra_f).strip())
            if str(assign.get("skill_id") or "").strip():
                removed_sids.add(str(assign.get("skill_id")).strip())
        cat["source_fact_ids"] = [
            str(f).strip()
            for f in (cat.get("source_fact_ids") or [])
            if str(f).strip() and (str(f).strip() in kept_fids or str(f).strip() not in removed_fids)
        ]
        if cat.get("graph_skill_node_ids"):
            cat["graph_skill_node_ids"] = [
                str(s).strip()
                for s in (cat.get("graph_skill_node_ids") or [])
                if str(s).strip() and (str(s).strip() in kept_sids or str(s).strip() not in removed_sids)
            ]
        if cat.get("allocation_claim_unit_ids"):
            cat["allocation_claim_unit_ids"] = [
                str(u).strip()
                for u in (cat.get("allocation_claim_unit_ids") or [])
                if str(u).strip() and str(u).strip() not in relocated_uids
            ]

    relocated_allocated: dict[str, tuple[str, dict[str, Any]]] = {}
    relocated_unallocated: list[tuple[str, dict[str, Any]]] = []

    has_non_partner_cat = any(
        str(c.get("competency_bundle_id") or "").strip() != "ccb_partner_applied_ai_architecture"
        for c in categories
    )
    has_quant_target_cat = any(
        str(c.get("competency_bundle_id") or "").strip() not in _ACTUARIAL_QUANT_FORBIDDEN_BUNDLES
        for c in categories
    )
    has_runtime_gov_cat = any(
        str(c.get("competency_bundle_id") or "").strip() == "ccb_runtime_governance"
        for c in categories
    )

    for cat in categories:
        bid = str(cat.get("competency_bundle_id") or "").strip()
        kept_terms: list[Any] = []
        moved_terms: list[dict[str, Any]] = []
        moved_uids: set[str] = set()
        for term in cat.get("terms") or ():
            if not isinstance(term, dict):
                kept_terms.append(term)
                continue
            uid = str(term.get("allocation_claim_unit_id") or "").strip()
            should_move = False
            preferred_dst = ""
            if bid == "ccb_partner_applied_ai_architecture" and has_non_partner_cat and uid and _term_forbids_partner_bundle(term, uid):
                should_move = True
            elif bid in _ACTUARIAL_QUANT_FORBIDDEN_BUNDLES and has_quant_target_cat and _term_is_actuarial_quant_domain(term, uid):
                should_move = True
                preferred_dst = "ccb_platform_productization"
            elif bid == "ccb_engineering_leadership" and has_runtime_gov_cat and is_enterprise_risk_bcbs_term(term, assignment_by_unit.get(uid) or {}):
                should_move = True
                preferred_dst = "ccb_runtime_governance"
            elif bid == "ccb_engineering_leadership":
                is_misrouted_cs, cs_dst = is_engineering_leadership_misrouted_cloud_security_term(
                    term, assignment_by_unit.get(uid) or {}
                )
                if is_misrouted_cs:
                    if uid:
                        should_move = True
                        preferred_dst = cs_dst
                    else:
                        # Strip unallocated cloud-strategy / insurer-security-readiness terms from
                        # ccb_engineering_leadership and replenish with executive leadership terms.
                        moved_terms.append(copy.deepcopy(term))
                        continue
            if should_move:
                moved_terms.append(copy.deepcopy(term))
                if uid:
                    moved_uids.add(uid)
                    relocated_allocated[uid] = (preferred_dst, copy.deepcopy(term))
                else:
                    relocated_unallocated.append((preferred_dst, copy.deepcopy(term)))
                continue
            if not uid and bid in _BUNDLE_REPLENISH_TERMS and has_forbidden_competency_jargon(
                str(term.get("text") or term.get("term") or "")
            ):
                moved_terms.append(copy.deepcopy(term))
                continue
            kept_terms.append(term)
        if moved_terms:
            cat["terms"] = kept_terms
            _prune_category_after_relocation(cat, moved_terms, moved_uids)
            if bid == "ccb_partner_applied_ai_architecture":
                cat["source_fact_ids"] = [
                    str(f).strip()
                    for f in (cat.get("source_fact_ids") or [])
                    if str(f).strip()
                    and str(f).strip() not in forbidden_partner
                    and not is_forbidden_partner_root_id(str(f).strip())
                ]
            _replenish_category_terms(cat, min_terms=3)

        # Prevent engineering/C-suite AI strategy terms from misbinding to early-career credentials
        if bid == "ccb_engineering_leadership":
            exec_fids = _pick_replenish_fact_ids("ccb_engineering_leadership", cat)
            if exec_fids:
                for term in cat.get("terms") or ():
                    if not isinstance(term, dict):
                        continue
                    if _term_is_actuarial_quant_domain(term, str(term.get("allocation_claim_unit_id") or "").strip()):
                        continue
                    t_fids = [
                        str(f).strip()
                        for f in ([term.get("source_fact_id"), *(term.get("source_fact_ids") or [])])
                        if str(f).strip()
                    ]
                    if t_fids and all(
                        f.startswith(("reb_early_career_", "exp_early_career_", "fact_quant_"))
                        for f in t_fids
                    ):
                        term["source_fact_id"] = exec_fids[0]
                        term["source_fact_ids"] = [exec_fids[0]]
                cat["source_fact_ids"] = list(
                    dict.fromkeys(
                        [
                            str(f).strip()
                            for t in (cat.get("terms") or ())
                            if isinstance(t, dict)
                            for f in (t.get("source_fact_ids") or [])
                            if str(f).strip()
                        ]
                        or exec_fids
                    )
                )

    present_units: set[str] = set()
    for cat in categories:
        for term in cat.get("terms") or ():
            if isinstance(term, dict):
                uid = str(term.get("allocation_claim_unit_id") or "").strip()
                if uid:
                    present_units.add(uid)

    authored_by_unit: dict[str, tuple[str, dict[str, Any]]] = dict(relocated_allocated)
    for path in paths:
        parsed = getattr(path, "parsed", None)
        if not isinstance(parsed, dict):
            continue
        for cat in parsed.get("competencies") or parsed.get("categories") or ():
            if not isinstance(cat, dict):
                continue
            if cat.get("candidate_origin") == "governed_required_bundle_baseline":
                continue
            src_bundle = str(cat.get("competency_bundle_id") or "").strip()
            for raw_term in cat.get("terms") or ():
                if not isinstance(raw_term, dict):
                    continue
                phrase = str(raw_term.get("text") or raw_term.get("term") or "").strip()
                if not phrase:
                    continue
                uid = str(raw_term.get("allocation_claim_unit_id") or "").strip()
                if not uid and assignment_by_skill:
                    term_skills = [
                        str(s).strip()
                        for s in (raw_term.get("source_skill_ids") or raw_term.get("graph_skill_node_ids") or [])
                        if str(s).strip()
                    ]
                    if len(term_skills) == 1 and term_skills[0] in assignment_by_skill:
                        uid = str(assignment_by_skill[term_skills[0]].get("claim_unit_id") or "").strip()
                if not uid or uid in present_units or uid in authored_by_unit:
                    continue
                if assignment_by_unit and uid not in assignment_by_unit:
                    continue
                cloned = copy.deepcopy(raw_term)
                cloned["text"] = phrase
                cloned["term"] = phrase
                cloned["allocation_claim_unit_id"] = uid
                assignment = assignment_by_unit.get(uid) or {}
                assigned_fact = str(assignment.get("fact_id") or "").strip()
                assigned_skill = str(assignment.get("skill_id") or "").strip()
                existing_fids = [
                    str(f).strip()
                    for f in ([cloned.get("source_fact_id"), *(cloned.get("source_fact_ids") or [])])
                    if str(f).strip() and (not allowed or str(f).strip() in allowed)
                ]
                if assigned_fact and (not allowed or assigned_fact in allowed):
                    if assigned_fact not in existing_fids:
                        existing_fids.insert(0, assigned_fact)
                if existing_fids:
                    dedup_fids = list(dict.fromkeys(existing_fids))
                    cloned["source_fact_id"] = dedup_fids[0]
                    cloned["source_fact_ids"] = dedup_fids
                existing_sids = [
                    str(s).strip()
                    for s in (cloned.get("source_skill_ids") or cloned.get("graph_skill_node_ids") or [])
                    if str(s).strip() and not is_held_internal_competency_skill_id(s)
                ]
                if assigned_skill and assigned_skill not in existing_sids:
                    existing_sids.insert(0, assigned_skill)
                if existing_sids:
                    cloned["source_skill_ids"] = list(dict.fromkeys(existing_sids))
                    cloned["graph_skill_node_ids"] = list(dict.fromkeys(existing_sids))
                authored_by_unit[uid] = (src_bundle, cloned)

    def _cat_alloc_count(cat: dict[str, Any]) -> int:
        return sum(
            1
            for t in (cat.get("terms") or [])
            if isinstance(t, dict) and str(t.get("allocation_claim_unit_id") or "").strip()
        )

    def _pick_target_category(src_bundle: str, term: dict[str, Any], uid: str) -> dict[str, Any]:
        forbids_partner = _term_forbids_partner_bundle(term, uid)
        is_actuarial_quant = _term_is_actuarial_quant_domain(term, uid)
        forbids_eng_lead, _ = is_engineering_leadership_misrouted_cloud_security_term(
            term, assignment_by_unit.get(uid) or {}
        )
        eligible_categories = [
            cat
            for cat in categories
            if not (
                forbids_partner
                and str(cat.get("competency_bundle_id") or "").strip()
                == "ccb_partner_applied_ai_architecture"
            )
            and not (
                is_actuarial_quant
                and str(cat.get("competency_bundle_id") or "").strip()
                in _ACTUARIAL_QUANT_FORBIDDEN_BUNDLES
            )
            and not (
                forbids_eng_lead
                and str(cat.get("competency_bundle_id") or "").strip()
                == "ccb_engineering_leadership"
            )
        ] or categories

        if (
            src_bundle
            and not (forbids_partner and src_bundle == "ccb_partner_applied_ai_architecture")
            and not (is_actuarial_quant and src_bundle in _ACTUARIAL_QUANT_FORBIDDEN_BUNDLES)
            and not (forbids_eng_lead and src_bundle == "ccb_engineering_leadership")
        ):
            for cat in eligible_categories:
                if str(cat.get("competency_bundle_id") or "").strip() == src_bundle:
                    return cat
        assignment = assignment_by_unit.get(uid) or {}
        skill_id = str(assignment.get("skill_id") or "").strip().lower()
        root_id = str(assignment.get("root_id") or "").strip().lower()
        term_text_low = str(term.get("text") or term.get("term") or "").lower()
        blob = f"{skill_id} {root_id} {term_text_low}"
        preferred_bundles: tuple[str, ...] = ()
        if not forbids_partner and not is_actuarial_quant and any(tok in blob for tok in ("partner", "alliance", "cosell", "co_sell")):
            preferred_bundles = ("ccb_partner_applied_ai_architecture", "ccb_runtime_governance")
        elif _ACTUARIAL_QUANT_DOMAIN_RE.search(blob):
            preferred_bundles = ("ccb_platform_productization", "ccb_distributed_systems_engineering", "ccb_runtime_governance")
        elif any(tok in blob for tok in ("stochastic", "capital", "hpc")):
            preferred_bundles = ("ccb_distributed_systems_engineering", "ccb_platform_productization", "ccb_runtime_governance")
        elif any(tok in blob for tok in ("cloud adoption", "regulator cloud", "cloud_adoption", "cloud", "tco", "aws", "migration", "insurtech", "modernization", "distributed")) and not any(tok in blob for tok in ("bcbs", "three-lines-of-defense", "three lines of defense", "model risk", "model-risk", "hitl", "escalation")):
            preferred_bundles = ("ccb_distributed_systems_engineering", "ccb_runtime_governance")
        elif any(tok in blob for tok in ("bcbs", "three-lines-of-defense", "three lines of defense", "regulator", "nydfs", "naic", "soc2", "control", "compliance", "risk")):
            preferred_bundles = ("ccb_runtime_governance", "ccb_distributed_systems_engineering")
        elif any(tok in blob for tok in ("retrieval", "graph", "context", "grounding")):
            preferred_bundles = ("ccb_retrieval_context_engineering", "ccb_agentic_platforms")
        elif any(tok in blob for tok in ("observability", "reliability", "eval", "llmops")):
            preferred_bundles = ("ccb_llmops_reliability", "ccb_runtime_governance")
        elif any(tok in blob for tok in ("commercial", "product", "gtm")):
            preferred_bundles = (
                ("ccb_platform_productization", "ccb_engineering_leadership")
                if forbids_partner
                else ("ccb_platform_productization", "ccb_partner_applied_ai_architecture")
            )
        for pref in preferred_bundles:
            for cat in eligible_categories:
                if str(cat.get("competency_bundle_id") or "").strip() == pref:
                    return cat
        return min(eligible_categories, key=lambda c: (_cat_alloc_count(c), len(c.get("terms") or [])))

    def _insert_term_into_category(target_cat: dict[str, Any], term: dict[str, Any], uid: str = "") -> None:
        terms_list = list(target_cat.get("terms") or [])
        norm_phrase = str(term.get("text") or term.get("term") or "").strip().lower()
        replaced_existing = False
        for idx, existing in enumerate(terms_list):
            if isinstance(existing, dict):
                ex_txt = str(existing.get("text") or existing.get("term") or "").strip().lower()
                if ex_txt == norm_phrase and not str(existing.get("allocation_claim_unit_id") or "").strip():
                    terms_list[idx] = term
                    replaced_existing = True
                    break
        if not replaced_existing:
            if len(terms_list) >= 5:
                replace_idx = next(
                    (
                        i
                        for i in range(len(terms_list) - 1, -1, -1)
                        if isinstance(terms_list[i], dict)
                        and not str(terms_list[i].get("allocation_claim_unit_id") or "").strip()
                    ),
                    None,
                )
                if replace_idx is not None:
                    terms_list[replace_idx] = term
                else:
                    terms_list.append(term)
            else:
                terms_list.append(term)
        target_cat["terms"] = terms_list
        cat_fids = [str(f).strip() for f in (target_cat.get("source_fact_ids") or []) if str(f).strip()]
        for fid in term.get("source_fact_ids") or []:
            if fid and fid not in cat_fids:
                cat_fids.append(fid)
        target_cat["source_fact_ids"] = cat_fids
        cat_sids = [
            str(s).strip()
            for s in (target_cat.get("graph_skill_node_ids") or [])
            if str(s).strip() and not is_held_internal_competency_skill_id(s)
        ]
        for sid in term.get("source_skill_ids") or []:
            if sid and not is_held_internal_competency_skill_id(sid) and sid not in cat_sids:
                cat_sids.append(sid)
        target_cat["graph_skill_node_ids"] = cat_sids
        if uid:
            cat_cuids = [str(u).strip() for u in (target_cat.get("allocation_claim_unit_ids") or []) if str(u).strip()]
            if uid not in cat_cuids:
                cat_cuids.append(uid)
            target_cat["allocation_claim_unit_ids"] = cat_cuids

    for uid in sorted(authored_by_unit):
        src_bundle, term = authored_by_unit[uid]
        target_cat = _pick_target_category(src_bundle, term, uid)
        _insert_term_into_category(target_cat, term, uid=uid)

    for preferred_dst, term in relocated_unallocated:
        target_cat = _pick_target_category(preferred_dst, term, "")
        _insert_term_into_category(target_cat, term, uid="")

    # Strip held internal C03 / unindexed skill IDs from all categories and terms.
    for cat in categories:
        if isinstance(cat.get("graph_skill_node_ids"), list):
            cat["graph_skill_node_ids"] = [
                str(s).strip()
                for s in cat["graph_skill_node_ids"]
                if str(s).strip() and not is_held_internal_competency_skill_id(s)
            ]
        for term in cat.get("terms") or ():
            if not isinstance(term, dict):
                continue
            for sk_key in ("source_skill_ids", "graph_skill_node_ids"):
                if isinstance(term.get(sk_key), list):
                    term[sk_key] = [
                        str(s).strip()
                        for s in term[sk_key]
                        if str(s).strip() and not is_held_internal_competency_skill_id(s)
                    ]

    polish_executive_competency_categories(
        categories,
        allowed_fact_ids=allowed,
        forbidden_partner_fact_ids=forbidden_partner,
        target_role_profile=target_role_profile,
        c0_proof_blob=c0_proof_blob,
    )

    out = dict(merged_parsed)
    out["categories"] = copy.deepcopy(categories)
    out["competencies"] = copy.deepcopy(categories)
    align_competency_category_display_labels(out, target_role_profile=target_role_profile)
    return out


def sanitize_repaired_competencies_categories(
    categories: list[dict[str, Any]],
    *,
    prior_categories: list[dict[str, Any]] | None = None,
    allowed_fact_ids: set[str] | None = None,
    allowed_skill_ids: set[str] | None = None,
    forbidden_partner_fact_ids: set[str] | None = None,
    target_role_profile: str | None = None,
    c0_proof_blob: str | None = None,
) -> list[dict[str, Any]]:
    """Sanitize post-judge / voice-repaired competencies so X2 proof & root gates pass.

    Removes out-of-slice ``skill_*`` / ``source_fact_ids`` and forbidden InsurTech/EY
    roots on ``ccb_partner_applied_ai_architecture``, filters out-of-slice
    ``graph_skill_node_ids`` / ``source_skill_ids`` against ``allowed_skill_ids`` while
    preserving valid bundle lineage when a bundle has no in-slice skill IDs, and sets
    ``support_class`` consistently so ``term_supports_resume_or_graph`` passes cleanly.
    """
    from apps_rg.runtime.sections.competencies_v3_contract import (
        SUPPORT_CLASS_FACT_AND_SKILL_GRAPH,
        SUPPORT_CLASS_FACT_ONLY,
    )
    from apps_rg.runtime.sections.competency_capability_evidence import (
        is_held_internal_competency_skill_id,
    )

    allowed_f = {str(x).strip() for x in (allowed_fact_ids or set()) if str(x).strip()}
    allowed_sk = {str(x).strip() for x in (allowed_skill_ids or set()) if str(x).strip()}
    forbidden_partner = {
        str(x).strip() for x in (forbidden_partner_fact_ids or set()) if str(x).strip()
    }
    prior_list = [c for c in (prior_categories or []) if isinstance(c, dict)]
    prior_by_bundle = {
        str(c.get("competency_bundle_id") or "").strip(): c
        for c in prior_list
        if str(c.get("competency_bundle_id") or "").strip()
    }
    prior_by_label = {
        str(c.get("category_label") or "").strip().lower(): c
        for c in prior_list
        if str(c.get("category_label") or "").strip()
    }
    fallback_allowed_list = sorted(
        fid for fid in allowed_f if fid.startswith(("fact_", "exp_", "bul_", "reb_"))
    ) or sorted(allowed_f)
    partner_safe_pool = _partner_safe_fallback_fact_ids(fallback_allowed_list, forbidden_partner)

    out_cats: list[dict[str, Any]] = []
    for idx_c, raw_cat in enumerate(categories or []):
        if not isinstance(raw_cat, dict):
            continue
        cat = copy.deepcopy(raw_cat)
        bid = str(cat.get("competency_bundle_id") or "").strip()
        lbl = str(cat.get("category_label") or "").strip().lower()
        prior_cat = (
            prior_by_bundle.get(bid)
            or prior_by_label.get(lbl)
            or (prior_list[idx_c] if idx_c < len(prior_list) else {})
        )
        is_partner_cat = bid == "ccb_partner_applied_ai_architecture" or "partner" in lbl

        def _fid_allowed(fid: str, *, partner_only: bool = False) -> bool:
            sf = str(fid or "").split("_metric_")[0].strip()
            if not sf:
                return False
            if allowed_f and sf not in allowed_f:
                return False
            if partner_only and (sf in forbidden_partner or is_forbidden_partner_root_id(sf)):
                return False
            return True

        prior_valid_fids: list[str] = []
        if isinstance(prior_cat, dict):
            for pf in list(prior_cat.get("source_fact_ids") or []) + [
                fid
                for pt in (prior_cat.get("terms") or [])
                if isinstance(pt, dict)
                for fid in ([pt.get("source_fact_id"), *(pt.get("source_fact_ids") or [])])
            ]:
                sf = str(pf or "").split("_metric_")[0].strip()
                if sf and _fid_allowed(sf, partner_only=is_partner_cat) and sf not in prior_valid_fids:
                    prior_valid_fids.append(sf)

        cat_fallback_fids = (
            prior_valid_fids
            or (partner_safe_pool if is_partner_cat else [])
            or fallback_allowed_list[:2]
        )

        # 1. Sanitize category & term graph_skill_node_ids / source_skill_ids
        sanitize_competency_category_graph_skill_ids(
            cat,
            allowed_skill_ids=allowed_sk,
            allowed_fact_ids=allowed_f,
        )
        if not cat.get("graph_skill_node_ids") and isinstance(prior_cat, dict):
            prior_skills = [
                str(s).strip()
                for s in (prior_cat.get("graph_skill_node_ids") or [])
                if str(s).strip() and not is_held_internal_competency_skill_id(s)
            ]
            if prior_skills:
                cat["graph_skill_node_ids"] = list(dict.fromkeys(prior_skills))

        # 2. Sanitize every term's source_fact_id / source_fact_ids / source_skill_ids / support_class
        surviving_cat_fids: list[str] = []
        cleaned_terms: list[Any] = []
        prior_terms = [
            pt for pt in ((prior_cat.get("terms") or []) if isinstance(prior_cat, dict) else [])
            if isinstance(pt, dict)
        ]
        for idx_t, raw_t in enumerate(cat.get("terms") or []):
            if not isinstance(raw_t, dict):
                cleaned_terms.append(raw_t)
                continue
            term = copy.deepcopy(raw_t)
            raw_t_fids = []
            if term.get("source_fact_id"):
                raw_t_fids.append(term["source_fact_id"])
            raw_t_fids.extend(term.get("source_fact_ids") or [])
            valid_t_fids: list[str] = []
            for fid in raw_t_fids:
                sf = str(fid or "").split("_metric_")[0].strip()
                if sf and _fid_allowed(sf, partner_only=is_partner_cat) and sf not in valid_t_fids:
                    valid_t_fids.append(sf)
            if not valid_t_fids and idx_t < len(prior_terms):
                pt = prior_terms[idx_t]
                for pf in [pt.get("source_fact_id"), *(pt.get("source_fact_ids") or [])]:
                    sf = str(pf or "").split("_metric_")[0].strip()
                    if sf and _fid_allowed(sf, partner_only=is_partner_cat) and sf not in valid_t_fids:
                        valid_t_fids.append(sf)
            if not valid_t_fids and cat_fallback_fids:
                valid_t_fids = [cat_fallback_fids[0]]
            if valid_t_fids:
                term["source_fact_id"] = valid_t_fids[0]
                term["source_fact_ids"] = list(valid_t_fids)
                for fid in valid_t_fids:
                    if fid not in surviving_cat_fids:
                        surviving_cat_fids.append(fid)

            # Strip out-of-slice skill IDs on term
            for sk_key in ("source_skill_ids", "graph_skill_node_ids"):
                if isinstance(term.get(sk_key), list):
                    term[sk_key] = list(
                        dict.fromkeys(
                            str(s).strip()
                            for s in term[sk_key]
                            if str(s).strip()
                            and not is_held_internal_competency_skill_id(s)
                            and (not allowed_sk or str(s).strip() in allowed_sk)
                        )
                    )
            valid_term_skills = [
                str(s).strip()
                for s in (term.get("source_skill_ids") or term.get("graph_skill_node_ids") or [])
                if str(s).strip() and (not allowed_sk or str(s).strip() in allowed_sk)
            ]
            if valid_term_skills:
                term["source_skill_ids"] = list(dict.fromkeys(valid_term_skills))
                term["support_class"] = SUPPORT_CLASS_FACT_AND_SKILL_GRAPH
            elif valid_t_fids:
                term.pop("source_skill_ids", None)
                term.pop("graph_skill_node_ids", None)
                term["support_class"] = SUPPORT_CLASS_FACT_ONLY
            cleaned_terms.append(term)
        cat["terms"] = cleaned_terms

        # 3. Sanitize category-level source_fact_ids
        cat_fids_valid: list[str] = []
        for fid in list(cat.get("source_fact_ids") or []) + surviving_cat_fids:
            sf = str(fid or "").split("_metric_")[0].strip()
            if sf and _fid_allowed(sf, partner_only=is_partner_cat) and sf not in cat_fids_valid:
                cat_fids_valid.append(sf)
        if not cat_fids_valid:
            cat_fids_valid = list(cat_fallback_fids[:2])
        cat["source_fact_ids"] = cat_fids_valid
        out_cats.append(cat)
    polish_executive_competency_categories(
        out_cats,
        allowed_fact_ids=allowed_f,
        forbidden_partner_fact_ids=forbidden_partner,
        target_role_profile=target_role_profile,
        c0_proof_blob=c0_proof_blob,
    )
    if target_role_profile:
        align_competency_category_display_labels(
            {"competencies": out_cats},
            target_role_profile=target_role_profile,
        )
    return out_cats


def evaluate_competencies_selection_quality(
    *,
    selections: list[dict[str, Any]],
    merged_parsed: dict[str, Any],
    min_score: float | None = None,
    required_bundle_by_family: dict[str, str] | None = None,
) -> CompetenciesSelectionGate:
    threshold = min_score if min_score is not None else min_competencies_selection_score()
    min_final = COMPETENCIES_MIN_CATEGORY_COUNT
    max_final = COMPETENCIES_MAX_CATEGORY_COUNT
    comps = merged_parsed.get("competencies") or merged_parsed.get("categories") or []
    comps_n = len(comps) if isinstance(comps, list) else 0

    by_label: dict[str, dict[str, Any]] = {}
    for row in selections:
        if isinstance(row, dict):
            lab = str(row.get("category_label") or "").strip().lower()
            if lab:
                by_label[lab] = row

    passing: list[str] = []
    below: list[str] = []
    missing: list[str] = []

    merged_labels = {
        str(c.get("category_label") or "").strip().lower()
        for c in comps
        if isinstance(c, dict) and str(c.get("category_label") or "").strip()
    }

    from collections import Counter
    from apps_rg.runtime.sections.competency_capability_evidence import (
        visible_graph_surface_taxonomy_for_bundle,
    )

    merged_rows = [c for c in comps if isinstance(c, dict)]
    bundle_ids = [str(c.get("competency_bundle_id") or "").strip() for c in merged_rows]
    taxonomy_ids = [
        visible_graph_surface_taxonomy_for_bundle(bundle_id)[0] if bundle_id else ""
        for bundle_id in bundle_ids
    ]
    bundle_ids_missing = tuple(
        str(c.get("category_label") or "") for c, bid in zip(merged_rows, bundle_ids, strict=True) if not bid
    )
    taxonomy_ids_missing = tuple(
        str(c.get("category_label") or "")
        for c, taxonomy_id in zip(merged_rows, taxonomy_ids, strict=True)
        if not taxonomy_id
    )
    duplicate_bundle_ids = tuple(
        sorted(bundle_id for bundle_id, count in Counter(bundle_ids).items() if bundle_id and count > 1)
    )
    duplicate_taxonomy_ids = tuple(
        sorted(taxonomy_id for taxonomy_id, count in Counter(taxonomy_ids).items() if taxonomy_id and count > 1)
    )

    # The visible-surface enrichment stage replaces each selected category's
    # provider terms with the governed anchors for its single bundle. Text in
    # one category therefore cannot stand in for a different bundle family.
    # The old union of text matches and bundle identities let six rows claim
    # all eight families, only to lose two families after enrichment. Require
    # the exact governed bundle for every family at the selector boundary.
    required_map = (
        dict(required_bundle_by_family)
        if required_bundle_by_family
        else dict(REQUIRED_COMPETENCY_BUNDLE_BY_FAMILY)
    )
    covered_families = {
        family
        for family, required_bundle_id in required_map.items()
        if required_bundle_id in bundle_ids
    }
    missing_capability_families = tuple(
        family
        for family in required_map
        if family not in covered_families
    )

    for lab in sorted(merged_labels):
        sel = by_label.get(lab)
        if sel is None or not _selection_row_passes(sel):
            missing.append(lab)
            continue
        score = _selection_row_score(sel)
        if score < threshold:
            below.append(lab)
        else:
            passing.append(lab)

    identity_ok = not (
        bundle_ids_missing
        or taxonomy_ids_missing
        or duplicate_bundle_ids
        or duplicate_taxonomy_ids
    )
    ok = (
        min_final <= comps_n <= max_final
        and len(passing) == comps_n
        and not below
        and not missing
        and identity_ok
        and not missing_capability_families
    )
    return CompetenciesSelectionGate(
        ok=ok,
        section_lane="competencies",
        final_category_count=comps_n,
        min_category_count=min_final,
        max_category_count=max_final,
        min_score_threshold=threshold,
        categories_passing=tuple(passing),
        categories_below_threshold=tuple(below),
        categories_missing=tuple(missing),
        categories_in_merged=comps_n,
        bundle_ids_missing=bundle_ids_missing,
        duplicate_bundle_ids=duplicate_bundle_ids,
        taxonomy_category_ids_missing=taxonomy_ids_missing,
        duplicate_taxonomy_category_ids=duplicate_taxonomy_ids,
        missing_capability_families=missing_capability_families,
    )


def write_competencies_regen_artifact(artifact_dir: Path, doc: dict[str, Any]) -> None:
    path = artifact_dir / "competencies_graph_pool_regen.json"
    prior: list[dict[str, Any]] = []
    if path.is_file():
        try:
            loaded = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(loaded.get("rounds"), list):
                prior = loaded["rounds"]
        except (json.JSONDecodeError, OSError):
            prior = []
    path.write_text(
        json.dumps({"rounds": prior + [doc]}, indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )


__all__ = [
    "COMPETENCIES_CANDIDATE_CATEGORY_COUNT",
    "COMPETENCIES_FINAL_CATEGORY_COUNT",
    "COMPETENCIES_MAX_CATEGORY_COUNT",
    "COMPETENCIES_MAX_SC_PATH_COUNT",
    "COMPETENCIES_MIN_CATEGORY_COUNT",
    "COMPETENCIES_REGEN_EXTRA_PATHS",
    "REQUIRED_COMPETENCY_BUNDLE_BY_FAMILY",
    "allocated_required_competency_bundle_by_family",
    "required_competency_bundle_by_family",
    "COMPETENCIES_SC_PATH_COUNT",
    "DEFAULT_COMPETENCIES_HIGH_SIGNAL_SELECTION_SCORE",
    "DEFAULT_COMPETENCIES_INITIAL_SC_PATH_COUNT",
    "CompetenciesSelectionGate",
    "align_competency_category_display_labels",
    "build_competencies_rejected_neighbor_audit",
    "build_competencies_targeting_context",
    "category_has_forbidden_partner_root",
    "clean_competency_term_tautologies",
    "competencies_candidate_support_score",
    "competencies_initial_sc_path_count",
    "competencies_max_sc_path_count",
    "competencies_regen_extra_path_count",
    "e2e_closeout_mode_active",
    "evaluate_competencies_selection_quality",
    "has_forbidden_competency_jargon",
    "has_non_partner_advisory_leak",
    "has_ungrounded_board_level_claim",
    "high_signal_competencies_selection_score",
    "is_actuarial_quant_risk_term",
    "is_competencies_pool_generation",
    "is_engineering_leadership_misrouted_cloud_security_term",
    "is_enterprise_risk_bcbs_term",
    "is_forbidden_partner_root_id",
    "max_competencies_regen_rounds",
    "merge_competencies_graph_pool_top_eight",
    "min_competencies_selection_score",
    "polish_executive_competency_categories",
    "preserve_allocated_competency_terms_in_merged",
    "sanitize_competency_category_graph_skill_ids",
    "sanitize_repaired_competencies_categories",
    "write_competencies_regen_artifact",
]
