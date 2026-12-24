"""Graph-native role-episode selection with pre-target authority and real traversal receipts."""
from __future__ import annotations

import json
import math
from collections import Counter
from pathlib import Path
from typing import Any, Mapping, Sequence

from apps_rg.fact_inventory.augmented_skills_graph import (
    graph_payload_digest,
    graph_version_from_payload,
    load_augmented_skills_graph,
)
from apps_rg.fact_inventory.master_skills_arsenal_ledger import (
    skill_row_eligible_for_external_claim,
)
from apps_rg.runtime.contracts.prompt_validator_vocab_ssot import (
    EXEC_SUMMARY_INTERNAL_PLUMBING_ROOTS,
    filter_executive_summary_credential_elevation_ids,
)
from apps_rg.repository_layout import resolve_apps_rg_path
from apps_rg.runtime.base_resume_employment import role_episode_bundle_title
from apps_rg.runtime.c0.c03_resume_graph_contracts import (
    TraversalRecorder,
    build_candidate_decision,
    build_candidate_receipt,
    evaluate_pretarget_authority,
    finalize_canonical_section_plan,
    stable_digest,
)
from apps_rg.runtime.graph.graph_skill_concentration_policy import (
    build_graph_skill_concentration_policy,
)
from apps_rg.runtime.sections.executive_summary_briefing import extract_briefing_signal_packet
from apps_rg.runtime.sections.graph_evidence_contract import (
    build_allowed_fact_ids_for_plan_facts,
    build_graph_evidence_depth_comparison_report,
    build_graph_evidence_depth_report,
    selection_method_for_section,
)

_BUNDLE_FILES: tuple[tuple[str, str], ...] = (
    ("slalom", "slalom_role_episode_bundles.json"),
    ("unify", "unify_role_episode_bundles.json"),
    ("ibm", "ibm_role_episode_bundles.json"),
    ("insurtech", "insurtech_role_episode_bundles.json"),
    ("ey", "ey_role_episode_bundles.json"),
    ("early_career", "early_career_role_episode_bundles.json"),
)

_EMPLOYER_SECTION_LIMITS: dict[str, int] = {
    "slalom_bullets": 8,
    "slalom_narrative": 8,
    "unify_bullets": 8,
    "unify_narrative": 8,
    "ibm_bullets": 10,
    "ibm_narrative": 10,
    "insurtech_bullets": 12,
    "insurtech_narrative": 12,
    "ey_bullets": 6,
    "ey_narrative": 6,
    "early_career_bullets": 6,
    "early_career_narrative": 6,
}

_SHARED_SECTION_LIMITS: dict[str, int] = {
    "executive_summary": 10,
    "headline": 4,
    "competencies": 8,
}

_SHARED_CROSS_EMPLOYER_ELIGIBILITY: tuple[str, ...] = (
    "executive_summary",
    "headline",
    "competencies",
    "slalom_bullets",
    "slalom_narrative",
    "unify_bullets",
    "unify_narrative",
    "ibm_bullets",
    "ibm_narrative",
    "insurtech_bullets",
    "insurtech_narrative",
    "ey_bullets",
    "ey_narrative",
    "early_career_bullets",
    "early_career_narrative",
)
_SHARED_SECTION_ELIGIBILITY = {
    "executive_summary": _SHARED_CROSS_EMPLOYER_ELIGIBILITY,
    "headline": _SHARED_CROSS_EMPLOYER_ELIGIBILITY,
    "competencies": _SHARED_CROSS_EMPLOYER_ELIGIBILITY,
}

from apps_rg.runtime.c0.summary_leadership_claim import choose_summary_leadership_claim
from apps_rg.runtime.c0.mandate_routing_engine import (
    COSELL_HEAVY_ROOT_IDS as _COSELL_HEAVY_ROOT_IDS,
    COSELL_OFF_MANDATE_PROFILES as _COSELL_OFF_MANDATE_PROFILES,
    SELECTOR_EMPLOYER_WEIGHTS as _ROLE_EMPLOYER_WEIGHTS,
    resolve_mandate_route,
)

# A role episode is always admitted by graph authority before it reaches this
# selector.  Requirement ids describe *targeting coverage*, never claim
# authority; the vocabulary is shared with the mandate router via the c0 SSOT.
from apps_rg.runtime.c0.jd_requirement_ids import (
    CANONICAL_REQUIREMENT_PATTERNS as _CANONICAL_REQUIREMENT_PATTERNS,
    PARTNER_ONLY_REQUIREMENT_IDS as _PARTNER_ONLY_REQUIREMENT_IDS,
    canonical_requirement_ids as _canonical_requirement_ids,
    normalized_requirement_text as _normalized_text,
)
_FDE_CORE_ROOT_IDS = frozenset({
    "reb_slalom_engineering_practice_leadership", "reb_slalom_agentic_client_delivery", "reb_slalom_governed_runtime_scaling",
    "reb_slalom_nextgen_ai_solutions", "reb_slalom_visual_asset_intelligence",
    "reb_unify_agentic_platform_architecture", "reb_unify_production_adoption_lifecycle", "reb_unify_regulated_enterprise_ai_governance",
    "reb_unify_runtime_reliability_governance", "reb_ibm_aws_modernization_architecture", "reb_ibm_devsecops_release_resilience",
    "reb_ibm_offering_accelerator_management", "reb_ibm_presales_solution_engineering",
})

# Employer history remains useful when two candidates offer materially the
# same evidence.  It is intentionally too small to reserve a root slot ahead
# of a stronger candidate from another employer.
_EMPLOYER_TIEBREAK_WEIGHT = 0.05
_REQUIREMENT_COVERAGE_BONUS = 1.25

_CAPS_BY_BAND: dict[str, dict[str, tuple[int, int]]] = {
    "executive_summary": {"primary": (5, 3), "secondary": (3, 2), "tertiary": (2, 1), "context": (1, 0)},
    "headline": {"primary": (4, 2), "secondary": (3, 1), "tertiary": (1, 0), "context": (0, 0)},
    "competencies": {"primary": (5, 2), "secondary": (3, 1), "tertiary": (2, 1), "context": (1, 0)},
}

_HEADLINE_FAMILIES_BY_PROFILE: dict[str, tuple[str, ...]] = {
    "svp_agentic_engineering": ("svp_engineering_leadership", "agentic_ai_platforms", "runtime_governance", "enterprise_ai_architecture"),
    "executive_agentic_transformation": (
        "executive_transformation_strategy", "agentic_ai_platforms", "enterprise_operating_model",
        "pe_due_diligence_value_creation", "csuite_transformation_advisory",
    ),
    "ai_partnerships_gtm": ("svp_engineering_leadership", "partner_applied_ai_architecture", "platform_productization", "enterprise_ai_architecture"),
    "insurance_it_strategy": ("svp_engineering_leadership", "regulated_ai_systems", "enterprise_ai_architecture", "runtime_governance"),
    "insurance_agentic_ai": ("agentic_ai_platforms", "regulated_ai_systems", "runtime_governance", "enterprise_ai_architecture"),
    "banking_model_risk_ai": ("regulated_ai_systems", "runtime_governance", "agentic_ai_platforms", "enterprise_ai_architecture"),
    "healthcare_payer_data_ai": ("regulated_ai_systems", "enterprise_ai_architecture", "agentic_ai_platforms", "runtime_governance"),
    "quant_risk_hpc": ("regulated_ai_systems", "distributed_ai_infrastructure", "enterprise_ai_architecture", "runtime_governance"),
    "balanced_enterprise_ai": ("svp_engineering_leadership", "enterprise_ai_architecture", "distributed_ai_infrastructure", "runtime_governance"),
}

_COMPETENCY_FAMILIES_BY_PROFILE: dict[str, tuple[str, ...]] = {
    "svp_agentic_engineering": (
        "agentic_platforms", "runtime_governance", "retrieval_context_engineering", "llmops_reliability",
        "distributed_systems_engineering", "platform_productization", "engineering_leadership", "data_governance_security",
    ),
    "executive_agentic_transformation": (
        "agentic_platforms",
        "partner_applied_ai_architecture",
        "platform_productization",
        "runtime_governance",
        "enterprise_ai_architecture",
        "engineering_leadership",
        "partnerships_ecosystem_execution",
        "distributed_systems_engineering",
    ),
    "ai_partnerships_gtm": (
        "partner_applied_ai_architecture",
        "platform_productization",
        "distributed_systems_engineering",
        "engineering_leadership",
        "cloud_hpc_modernization",
        "data_governance_security",
        "agentic_platforms",
        "runtime_governance",
    ),
    "insurance_it_strategy": (
        "insurance_domain_modernization",
        "data_governance_security",
        "cloud_hpc_modernization",
        "devsecops_delivery_governance",
        "engineering_leadership",
        "distributed_systems_engineering",
        "platform_productization",
        "runtime_governance",
    ),
    "insurance_agentic_ai": ("agentic_platforms", "insurance_domain_modernization", "runtime_governance", "retrieval_context_engineering", "llmops_reliability", "distributed_systems_engineering", "platform_productization", "engineering_leadership"),
    "banking_model_risk_ai": (
        "runtime_governance",
        "data_governance_security",
        "agentic_platforms",
        "insurance_domain_modernization",
        "cloud_hpc_modernization",
        "distributed_systems_engineering",
        "engineering_leadership",
        "platform_productization",
    ),
    "healthcare_payer_data_ai": (
        "data_governance_security",
        "agentic_platforms",
        "insurance_domain_modernization",
        "runtime_governance",
        "cloud_hpc_modernization",
        "distributed_systems_engineering",
        "engineering_leadership",
        "platform_productization",
    ),
    "quant_risk_hpc": (
        "cloud_hpc_modernization",
        "insurance_domain_modernization",
        "data_governance_security",
        "distributed_systems_engineering",
        "runtime_governance",
        "agentic_platforms",
        "engineering_leadership",
        "platform_productization",
    ),
    "balanced_enterprise_ai": (
        "distributed_systems_engineering",
        "runtime_governance",
        "platform_productization",
        "engineering_leadership",
        "data_governance_security",
        "cloud_hpc_modernization",
        "agentic_platforms",
        "retrieval_context_engineering",
    ),
}

_TARGET_TERMS = (
    "agentic", "graphrag", "multi agent", "llm", "runtime", "orchestration",
    "control plane", "ai", "aws", "gcp", "google cloud", "vertex ai",
    "model armor", "anthropic", "claude", "openai", "codex", "cloud",
    "insurance", "insurer", "insurtech", "brokerage", "policy", "underwriting", "claims", "guidewire",
    "actuarial", "actuary", "fsa", "reserving", "annuity", "solvency ii", "ifrs 17",
    "derivatives", "greeks", "stochastic", "hpc", "capital modeling", "economic capital",
    "healthcare", "payer", "health plan", "mlr", "medical loss ratio", "hipaa", "biostatistics", "clinical",
    "private equity", "operating partner", "ebitda", "margin", "board", "value creation",
    "data", "platform", "gtm", "partnership", "alliance", "co sell",
    "modernization", "governance", "risk", "regulatory", "revenue",
    "engineering leadership", "architected", "directed", "engineered", "scaled",
    "compressed", "automated", "commercialized", "delivered",
    "forward deployed", "rapid prototyping", "prototype", "deployment",
    "operating model", "model risk", "sr 11 7", "bcbs 239", "ccar", "basel", "banking",
    "financial services", "devsecops", "microservices", "105",
)


_BUNDLE_DOC_CACHE: dict[Path, tuple[int, int, str]] = {}


def _load_bundle_doc(repo_root: Path, filename: str) -> dict[str, Any]:
    path = resolve_apps_rg_path(repo_root, "fact_inventory", filename).resolve()
    st = path.stat()
    sig = (st.st_mtime_ns, st.st_size)
    cached = _BUNDLE_DOC_CACHE.get(path)
    if cached is not None and cached[:2] == sig:
        return json.loads(cached[2])
    raw_text = path.read_text(encoding="utf-8")
    doc = json.loads(raw_text)
    _BUNDLE_DOC_CACHE[path] = (sig[0], sig[1], raw_text)
    return doc


def _bundle_metric_nodes(doc: dict[str, Any]) -> dict[str, dict[str, Any]]:
    raw = doc.get("metric_outcome_nodes") or {}
    if isinstance(raw, dict):
        return {str(key): value for key, value in raw.items() if isinstance(value, dict)}
    if isinstance(raw, list):
        return {
            str(row["metric_outcome_id"]): row
            for row in raw
            if isinstance(row, dict) and row.get("metric_outcome_id")
        }
    return {}


def _infer_target_role_profile(*, target_role: str, jd_text: str, briefing_text: str) -> str:
    return resolve_mandate_route(
        target_role=target_role,
        jd_text=jd_text,
        briefing_text=briefing_text,
    ).selector_profile


def _weight_band(weight: float) -> str:
    if weight >= 0.80:
        return "primary"
    if weight >= 0.55:
        return "secondary"
    if weight >= 0.30:
        return "tertiary"
    return "context"


def _caps_for(*, section_id: str, weight: float) -> tuple[int, int, str]:
    band = _weight_band(weight)
    caps = _CAPS_BY_BAND.get(section_id) or _CAPS_BY_BAND["executive_summary"]
    skill_cap, metric_cap = caps[band]
    if section_id == "ibm_bullets":
        skill_cap = max(skill_cap, 7 if band == "primary" else 5)
    return skill_cap, metric_cap, band


def _metric_floor_for_section(section_id: str) -> int:
    # Shared profile lanes are judged on evidence density, not just topical
    # relevance.  Reserve enough approved outcome evidence for every selected
    # item before a lower employer weight can collapse its metric cap to zero.
    if section_id in {"competencies", "executive_summary"}:
        return 2
    # Every visible employment bullet must have an approved outcome surface.
    # A single linked graph outcome is enough to guide a concise bullet without
    # turning it into a metrics dump; zero leaves the generator unable to meet
    # the universal action-detail-outcome quality bar.
    if section_id.endswith("_bullets"):
        return 1
    return 0


def _section_allowed(section_id: str, eligibility: Any) -> bool:
    allowed_values = {str(value) for value in (eligibility or []) if str(value).strip()}
    if section_id in _SHARED_SECTION_ELIGIBILITY:
        return bool(set(_SHARED_SECTION_ELIGIBILITY[section_id]) & allowed_values)
    return section_id in allowed_values


def _allocate_employer_root_budgets(
    *,
    candidates_by_employer: dict[str, list[dict[str, Any]]],
    employer_weights: dict[str, float],
    max_items: int,
) -> dict[str, int]:
    active = {
        employer: employer_weights.get(employer, 0.0)
        for employer, rows in candidates_by_employer.items()
        if rows and employer_weights.get(employer, 0.0) > 0.0
    }
    if not active:
        return {}
    total = sum(active.values())
    exact = {employer: (weight / total) * max_items for employer, weight in active.items()}
    budgets: dict[str, int] = {}
    for employer, value in exact.items():
        floor = int(math.floor(value))
        if floor == 0 and active[employer] >= 0.30 and max_items >= len(active):
            floor = 1
        budgets[employer] = min(floor, len(candidates_by_employer[employer]))
    remaining = max_items - sum(budgets.values())
    ranked = sorted(active, key=lambda employer: (-(exact[employer] - math.floor(exact[employer])), -active[employer], employer))
    while remaining > 0:
        changed = False
        for employer in ranked:
            if remaining <= 0:
                break
            if budgets.get(employer, 0) >= len(candidates_by_employer[employer]):
                continue
            budgets[employer] = budgets.get(employer, 0) + 1
            remaining -= 1
            changed = True
        if not changed:
            break
    return {employer: count for employer, count in budgets.items() if count > 0}


def _root_requirement_ids(root: dict[str, Any]) -> tuple[str, ...]:
    """Extract targetable requirement ids from an already-authorized root."""

    bundle = root["bundle"]
    parts = [
        str(bundle.get("role_episode_bundle_id") or ""),
        str(bundle.get("bundle_theme") or ""),
        str(bundle.get("claim_text") or ""),
        str(bundle.get("claim_action") or ""),
        str(bundle.get("claim_scope") or ""),
        str(bundle.get("claim_outcome") or ""),
    ]
    for skill in root.get("skills") or []:
        if not skill.get("authority", {}).get("authority_pass"):
            continue
        row = skill.get("row") or {}
        parts.extend(
            [
                str(skill.get("candidate_id") or ""),
                str(row.get("label") or row.get("name") or ""),
                " ".join(str(value) for value in row.get("allowed_phrases") or []),
            ]
        )
    for metric in root.get("metrics") or []:
        if not metric.get("authority", {}).get("authority_pass"):
            continue
        node = metric.get("node") or {}
        parts.extend(
            [
                str(metric.get("candidate_id") or ""),
                str(node.get("metric") or node.get("claim_text") or ""),
                " ".join(str(value) for value in node.get("surface_tokens") or []),
            ]
        )
    return _canonical_requirement_ids("\n".join(parts))


# Sections whose selected facts face the SVP evidence-depth floor on the facts packet
# (proof_pool_resolver -> require_graph_evidence_depth): an item is rich only with a skill
# and a metric of its own, so a root that the roots picked before it leave without either
# must not take a slot while a rich root is still available.
_FACT_DEPTH_FLOOR_SECTIONS = frozenset({"executive_summary"})


def _root_claim_if_selected_next(
    root: dict[str, Any],
    *,
    section_id: str,
    employer_weights: dict[str, float],
    claimed_skill_ids: set[str],
    claimed_metric_ids: set[str],
) -> tuple[list[str], list[str]]:
    """The skills and metrics this root takes if selected next: the plan build's own caps, order and de-duplication."""
    weight = employer_weights.get(root["employer_lane"], 0.0)
    skill_cap, metric_cap, _band = _caps_for(section_id=section_id, weight=weight)
    eligible_skills = sorted(
        [row for row in root.get("skills") or [] if row["authority"]["authority_pass"]],
        key=lambda row: (-float(row.get("ranking_score") or 0.0), row["candidate_id"]),
    )
    eligible_metrics = sorted(
        [row for row in root.get("metrics") or [] if row["authority"]["authority_pass"]],
        key=lambda row: (-float(row.get("ranking_score") or 0.0), row["candidate_id"]),
    )
    effective_metric_cap = min(len(eligible_metrics), max(metric_cap, _metric_floor_for_section(section_id)))
    skills: list[str] = []
    for row in eligible_skills:
        if row["candidate_id"] in claimed_skill_ids:
            continue
        if len(skills) >= skill_cap:
            break
        skills.append(row["candidate_id"])
    metrics = [
        row["candidate_id"] for row in eligible_metrics if row["candidate_id"] not in claimed_metric_ids
    ][:effective_metric_cap]
    return skills, metrics


_CREDENTIALS_ROOT_ID = "reb_early_career_credentials_quantitative_pedigree"


def _select_shared_roots_with_requirement_coverage(
    *,
    eligible_roots: list[dict[str, Any]],
    required_requirement_ids: tuple[str, ...],
    employer_weights: dict[str, float],
    max_items: int,
    section_id: str = "",
    credential_elevation_ids: tuple[str, ...] = (),
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Select shared-section root slots globally, not by employer quota.

    All rows are already graph-authorized.  The selector first rewards a root
    that covers an unmet JD requirement, then uses the existing job-fit score
    and a deliberately small employer tie-break.  For executive_summary, it
    caps the lowest-weight employer at <= 2 roots and reserves verified
    leadership-scale and credential-elevation roots when authority-eligible.
    """

    required = set(required_requirement_ids)
    remaining = list(eligible_roots)
    selected: list[dict[str, Any]] = []
    covered: set[str] = set()
    trace: list[dict[str, Any]] = []

    ranked_by_fit = sorted(
        eligible_roots,
        key=lambda row: (
            -float(row.get("ranking_score") or 0.0),
            str(row["bundle"].get("role_episode_bundle_id") or ""),
        ),
    )
    for index, root in enumerate(ranked_by_fit, start=1):
        root["job_fit_rank"] = index

    exec_reserved_ids: list[str] = []
    # The credentials episode takes a summary slot only when the job elevates a credential, or when
    # it covers a requirement no picked root covers yet. It is never filler for a leftover slot.
    unelevated_credential_root_id = ""
    if section_id == "executive_summary":
        leadership = choose_summary_leadership_claim(
            {
                str(root["bundle"].get("role_episode_bundle_id") or ""): (
                    {**root["bundle"], "ranking_score": root.get("ranking_score")},
                    [str((m.get("node") or {}).get("metric") or "") for m in root.get("metrics") or () if m["authority"]["authority_pass"]],
                )
                for root in eligible_roots
            }
        )
        if leadership.root_id:
            exec_reserved_ids.append(leadership.root_id)
        if filter_executive_summary_credential_elevation_ids(credential_elevation_ids):
            exec_reserved_ids.append(_CREDENTIALS_ROOT_ID)
        else:
            unelevated_credential_root_id = _CREDENTIALS_ROOT_ID

    lowest_weight_lanes: set[str] = set()
    if section_id == "executive_summary" and employer_weights:
        distinct_weights = sorted({float(v) for v in employer_weights.values()})
        if len(distinct_weights) > 1:
            min_w = distinct_weights[0]
            lowest_weight_lanes = {
                lane for lane, w in employer_weights.items() if float(w) <= min_w + 1e-9
            }

    selected_counts_by_lane: Counter[str] = Counter()
    depth_floor = section_id in _FACT_DEPTH_FLOOR_SECTIONS
    claimed_skill_ids: set[str] = set()
    claimed_metric_ids: set[str] = set()
    thin_roots_passed_over: set[str] = set()

    def _claim(root: dict[str, Any]) -> tuple[list[str], list[str]]:
        return _root_claim_if_selected_next(
            root,
            section_id=section_id,
            employer_weights=employer_weights,
            claimed_skill_ids=claimed_skill_ids,
            claimed_metric_ids=claimed_metric_ids,
        )

    def _pick_root(root: dict[str, Any], *, gained: set[str], selection_score: float, job_fit_score: float, employer_tiebreak: float) -> None:
        bundle_id = str(root["bundle"].get("role_episode_bundle_id") or "")
        skills, metrics = _claim(root)
        claimed_skill_ids.update(skills)
        claimed_metric_ids.update(metrics)
        root["slot_selection_score"] = selection_score
        root["slot_requirement_gain"] = sorted(gained)
        root["slot_employer_tiebreak"] = round(employer_tiebreak, 6)
        selected.append(root)
        remaining.remove(root)
        selected_counts_by_lane[root["employer_lane"]] += 1
        covered.update(gained)
        trace.append(
            {
                "slot_index": len(selected),
                "role_episode_bundle_id": bundle_id,
                "job_fit_rank": root["job_fit_rank"],
                "job_fit_score": round(job_fit_score, 6),
                "requirement_gain": sorted(gained),
                "employer_tiebreak": round(employer_tiebreak, 6),
                "slot_selection_score": selection_score,
            }
        )

    for reserved_id in exec_reserved_ids:
        if len(selected) >= max_items:
            break
        match = next(
            (r for r in remaining if str(r["bundle"].get("role_episode_bundle_id") or "") == reserved_id),
            None,
        )
        if match is not None:
            req_ids = set(match.get("canonical_requirement_ids") or ())
            gained = (req_ids & required) - covered
            fit_sc = float(match.get("ranking_score") or 0.0)
            emp_tb = float(employer_weights.get(match["employer_lane"], 0.0)) * _EMPLOYER_TIEBREAK_WEIGHT
            sel_sc = round(fit_sc + (len(gained) * _REQUIREMENT_COVERAGE_BONUS) + emp_tb, 6)
            _pick_root(match, gained=gained, selection_score=sel_sc, job_fit_score=fit_sc, employer_tiebreak=emp_tb)

    while remaining and len(selected) < max_items:
        pool_candidates = [
            r for r in remaining
            if not (
                lowest_weight_lanes
                and r["employer_lane"] in lowest_weight_lanes
                and selected_counts_by_lane[r["employer_lane"]] >= 2
            )
        ] or remaining
        if unelevated_credential_root_id:
            pool_candidates = [
                r for r in pool_candidates
                if str(r["bundle"].get("role_episode_bundle_id") or "") != unelevated_credential_root_id
                or (set(r.get("canonical_requirement_ids") or ()) & required) - covered
            ] or pool_candidates
        if depth_floor:
            rich_candidates = [r for r in pool_candidates if all(_claim(r))]
            if rich_candidates:
                rich_ids = {id(r) for r in rich_candidates}
                thin_roots_passed_over.update(
                    str(r["bundle"].get("role_episode_bundle_id") or "")
                    for r in pool_candidates
                    if id(r) not in rich_ids
                )
                pool_candidates = rich_candidates
        scored: list[tuple[float, float, float, str, dict[str, Any], set[str]]] = []
        for root in pool_candidates:
            requirement_ids = set(root.get("canonical_requirement_ids") or ())
            new_requirement_ids = (requirement_ids & required) - covered
            job_fit_score = float(root.get("ranking_score") or 0.0)
            employer_tiebreak = float(employer_weights.get(root["employer_lane"], 0.0)) * _EMPLOYER_TIEBREAK_WEIGHT
            selection_score = round(
                job_fit_score
                + (len(new_requirement_ids) * _REQUIREMENT_COVERAGE_BONUS)
                + employer_tiebreak,
                6,
            )
            scored.append(
                (
                    selection_score,
                    job_fit_score,
                    employer_tiebreak,
                    str(root["bundle"].get("role_episode_bundle_id") or ""),
                    root,
                    new_requirement_ids,
                )
            )
        selection_score, job_fit_score, employer_tiebreak, _bundle_id, root, gained = sorted(
            scored,
            key=lambda item: (-item[0], -item[1], -item[2], item[3]),
        )[0]
        _pick_root(root, gained=gained, selection_score=selection_score, job_fit_score=job_fit_score, employer_tiebreak=employer_tiebreak)

    selected_ids = {
        str(root["bundle"].get("role_episode_bundle_id") or "") for root in selected
    }
    for root in remaining:
        root["slot_selection_score"] = round(float(root.get("ranking_score") or 0.0), 6)
        root["slot_requirement_gain"] = []
        root["slot_employer_tiebreak"] = round(
            float(employer_weights.get(root["employer_lane"], 0.0)) * _EMPLOYER_TIEBREAK_WEIGHT,
            6,
        )
        root["slot_rejection_reason"] = "global_root_budget_not_selected"

    return selected, {
        "strategy": "global_requirement_coverage_v1",
        "max_root_slots": max_items,
        "required_requirement_ids": sorted(required),
        "covered_requirement_ids": sorted(covered),
        "missing_requirement_ids": sorted(required - covered),
        "selected_root_ids": sorted(selected_ids),
        "thin_root_ids_passed_over": sorted(thin_roots_passed_over - selected_ids),
        "slot_decisions": trace,
    }


def _alignment_score(target_blob: str, candidate_blob: str) -> float:
    from apps_rg.runtime.sections.lane_perf_sync_helpers import score_domain_aware_target_alignment
    return score_domain_aware_target_alignment(_normalized_text(target_blob), _normalized_text(candidate_blob), _TARGET_TERMS)


def _bundle_target_blob(bundle: Mapping[str, Any]) -> str:
    """The words of a root the plan targeting text is scored against."""
    return " ".join(
        [
            str(bundle.get("role_episode_bundle_id") or ""),
            str(bundle.get("bundle_theme") or ""),
            str(bundle.get("claim_text") or ""),
            " ".join(str(value) for value in bundle.get("executive_scope_signals") or []),
            " ".join(str(value) for value in bundle.get("architecture_scope_signals") or []),
            str(bundle.get("operating_context") or ""),
        ]
    )


def _bundle_target_score(bundle: dict[str, Any], *, target_blob: str) -> float:
    """Job-fit score of a root against the plan targeting text (role + job description)."""
    return round(_alignment_score(target_blob, _bundle_target_blob(bundle)), 6)


def _confidence_score(value: str) -> float:
    return {"HIGH": 1.0, "MEDIUM": 0.7, "LOW": 0.35, "BLOCKED": 0.0}.get(
        str(value or "").upper(), 0.5
    )


def _skill_proof_strength(row: dict[str, Any]) -> float:
    source_count = len(row.get("fact_id_links") or []) + len(row.get("source_snippets") or [])
    return round(_confidence_score(str(row.get("confidence_grade") or row.get("confidence") or "")) + min(source_count, 4) * 0.1, 6)


def _skill_target_blob(row: Mapping[str, Any], skill_id: str) -> str:
    return " ".join(
        [
            skill_id,
            str(row.get("label") or row.get("skill_name") or ""),
            str(row.get("pillar") or ""),
            str(row.get("subpillar") or ""),
            " ".join(str(value) for value in row.get("allowed_phrases") or []),
        ]
    )


def _skill_target_score(row: dict[str, Any], skill_id: str, target_blob: str) -> float:
    return _alignment_score(target_blob, _skill_target_blob(row, skill_id))


def _metric_target_blob(node: Mapping[str, Any], metric_id: str) -> str:
    return " ".join(
        [
            metric_id,
            str(node.get("metric") or ""),
            str(node.get("claim_text") or ""),
            str(node.get("metric_type") or ""),
            " ".join(str(value) for value in node.get("surface_tokens") or []),
        ]
    )


def _metric_target_score(node: dict[str, Any], metric_id: str, target_blob: str) -> float:
    return _alignment_score(target_blob, _metric_target_blob(node, metric_id))


def _claim_text(bundle: dict[str, Any]) -> str:
    claim = str(bundle.get("claim_text") or "").strip()
    if claim:
        return claim
    signals = [str(value).strip() for value in bundle.get("executive_scope_signals") or [] if str(value).strip()]
    return signals[0] if signals else str(bundle.get("bundle_theme") or bundle.get("role_episode_bundle_id") or "").strip()


def _metric_values(metric_ids: list[str], metric_nodes: dict[str, dict[str, Any]]) -> list[str]:
    return [
        str((metric_nodes.get(metric_id) or {}).get("metric") or (metric_nodes.get(metric_id) or {}).get("claim_text") or metric_id).strip()
        for metric_id in metric_ids
        if str(metric_id).strip()
    ]


def _bundle_to_fact(
    bundle: dict[str, Any],
    *,
    employer_lane: str,
    metric_nodes: dict[str, dict[str, Any]],
    selected_skill_ids: list[str],
    selected_metric_ids: list[str],
) -> dict[str, Any]:
    bundle_id = str(bundle.get("role_episode_bundle_id") or "").strip()
    linked_source_fact_ids = [str(value).strip() for value in bundle.get("linked_source_fact_ids") or [] if str(value).strip()]
    return {
        "fact_id": bundle_id,
        "candidate_fact_id": bundle_id,
        "claim_text": _claim_text(bundle),
        "role_episode_bundle_id": bundle_id,
        "graph_evidence_type": "role_episode_bundle",
        "employer": str(bundle.get("employer") or ""),
        "employer_lane": employer_lane,
        "employer_node_id": str(bundle.get("employer_node_id") or ""),
        "source_employment": str(bundle.get("employer") or ""),
        "graph_skill_node_ids": list(selected_skill_ids),
        "metric_outcome_ids": list(selected_metric_ids),
        "selected_metric_ids": list(selected_metric_ids),
        "allowed_graph_evidence_ids": [bundle_id, *selected_skill_ids, *selected_metric_ids],
        "linked_identity_fact_ids": linked_source_fact_ids,
        "linked_source_fact_ids": linked_source_fact_ids,
        "source_fact_ids": [bundle_id],
        "confidence": str(bundle.get("support_level") or "HIGH"),
        "support_level": str(bundle.get("support_level") or "verified_base_resume"),
        "verification_status": str(bundle.get("support_level") or "verified_base_resume"),
        "metric_values": _metric_values(selected_metric_ids, metric_nodes),
        "technologies": list(selected_skill_ids),
        "domain": str(bundle.get("bundle_theme") or ""),
    }


def _root_authority(bundle: dict[str, Any], *, section_id: str) -> dict[str, Any]:
    return evaluate_pretarget_authority(
        candidate_id=str(bundle.get("role_episode_bundle_id") or ""),
        candidate_type="role_episode_root",
        section_id=section_id,
        section_allowed=_section_allowed(section_id, bundle.get("section_eligibility")),
        activation_status=str(bundle.get("activation_status") or ""),
        support_level=str(bundle.get("support_level") or ""),
        external_claim_policy=str(bundle.get("external_claim_policy") or ""),
        external_eligible=True,
        claim_eligible=True,
        source_refs=bundle.get("linked_source_fact_ids") or [],
        path_present=True,
    )


def _skill_surface_text(row: dict[str, Any] | None) -> str:
    """The skill's own graph-authored wording (capability, allowed phrases, source snippets).

    Downstream theme matching must read what the skill itself evidences, never the
    parent role-episode claim text, so a skill is not credited with a sibling's theme.
    An operator-approved plain-English display name (``confirmed_skills_display_name``) leads the
    wording, so writers and the grounding gate read the approved name first.
    """
    from apps_rg.fact_inventory.skills_graph.graph_builder import confirmed_skills_display_name

    if not isinstance(row, dict):
        return ""
    parts: list[str] = [confirmed_skills_display_name(row), str(row.get("capability") or "")]
    for key in ("allowed_phrases", "source_snippets"):
        parts.extend(str(v) for v in row.get(key) or [] if str(v).strip())
    seen: set[str] = set()
    out: list[str] = []
    for part in parts:
        text = " ".join(part.split()).strip()
        if text and text.lower() not in seen:
            seen.add(text.lower())
            out.append(text)
    return " | ".join(out)


def _skill_authority(
    *,
    skill_id: str,
    row: dict[str, Any] | None,
    bundle: dict[str, Any],
    section_id: str,
) -> dict[str, Any]:
    skill = row or {}
    source_refs = list(skill.get("fact_id_links") or []) + list(skill.get("source_snippets") or [])
    eligible = bool(row) and skill_row_eligible_for_external_claim(skill)
    # Employer-lane sections need both the episode and the skill row to admit them (an empty
    # skill list sets no restriction). Shared sections keep their own gates: skill rows encode
    # headline eligibility only for one actuarial authoring wave, so enforcing it there would
    # push off-mandate quant terms into every headline.
    skill_sections = {str(v) for v in skill.get("allowed_sections") or [] if str(v).strip()}
    row_admits = (
        section_id in _SHARED_SECTION_ELIGIBILITY or not skill_sections or section_id in skill_sections
    )
    return evaluate_pretarget_authority(
        candidate_id=skill_id,
        candidate_type="leaf_skill",
        section_id=section_id,
        section_allowed=_section_allowed(section_id, bundle.get("section_eligibility")) and row_admits,
        activation_status=str(skill.get("activation_status") or ""),
        support_level=str(skill.get("support_level") or ""),
        external_claim_policy=str(skill.get("external_claim_policy") or ""),
        external_eligible=eligible,
        claim_eligible=eligible,
        source_refs=source_refs,
        path_present=skill_id in {str(value) for value in bundle.get("graph_skill_node_ids") or []},
        extra_reason_codes=[] if row else ["missing_skill_authority_row"],
    )


def _metric_authority(
    *,
    metric_id: str,
    node: dict[str, Any] | None,
    bundle: dict[str, Any],
    section_id: str,
) -> dict[str, Any]:
    metric = node or {}
    bindings = {str(value) for value in metric.get("bundle_bindings") or []}
    bundle_id = str(bundle.get("role_episode_bundle_id") or "")
    path_present = bool(node) and (not bindings or bundle_id in bindings)
    approved = bool(metric.get("approved", True)) if node else False
    raw_metric_elig = [str(v).strip() for v in (metric.get("section_eligibility") or []) if str(v).strip()]
    if raw_metric_elig:
        metric_section_allowed = section_id in set(raw_metric_elig)
    else:
        metric_section_allowed = _section_allowed(section_id, bundle.get("section_eligibility"))
    provenance_refs = [
        str(v).strip()
        for v in (metric.get("provenance_source_refs") or bundle.get("provenance_source_refs") or bundle.get("linked_source_fact_ids") or [])
        if str(v).strip()
    ]
    return evaluate_pretarget_authority(
        candidate_id=metric_id,
        candidate_type="metric_outcome",
        section_id=section_id,
        section_allowed=metric_section_allowed,
        support_level=str(metric.get("support_level") or ""),
        external_claim_policy=str(metric.get("external_claim_policy") or ""),
        external_eligible=bool(node) and approved,
        claim_eligible=bool(node) and approved,
        approved=approved,
        approval_status=str(metric.get("approval_status") or ""),
        source_refs=provenance_refs,
        path_present=path_present,
        extra_reason_codes=[] if node else ["missing_metric_authority_row"],
    )


def build_selected_graph_evidence_plan_for_section(
    *,
    repo_root: Path,
    section_id: str,
    target_role: str = "",
    jd_text: str = "",
    briefing_text: str = "",
    limit: int | None = None,
    brief_source_facts: Sequence[Any] = (),
) -> tuple[dict[str, Any], list[str], set[str]]:
    """Traverse, authority-filter, rank, and terminally decision graph evidence.

    ``brief_source_facts`` are the research brief's numbered source facts (word for word from a cited
    page, ``apps_rg.runtime.c0.brief_source_facts``). They add asks ranked below the posting's; the
    brief's other text never scores a candidate."""
    if briefing_text and ("\n" not in briefing_text) and len(briefing_text) < 500:
        try:
            _bp = Path(briefing_text)
            if _bp.is_file():
                briefing_text = _bp.read_text(encoding="utf-8")
        except (OSError, ValueError):
            pass
    if jd_text and ("\n" not in jd_text) and len(jd_text) < 500:
        try:
            _jp = Path(jd_text)
            if _jp.is_file():
                jd_text = _jp.read_text(encoding="utf-8")
        except (OSError, ValueError):
            pass

    graph = load_augmented_skills_graph(repo_root=repo_root)
    graph_digest = graph_payload_digest(graph)
    skill_by_id = {
        str(row.get("skill_id") or ""): row
        for row in graph.get("skill_rows") or []
        if isinstance(row, dict) and row.get("skill_id")
    }
    recorder = TraversalRecorder(section_id=section_id, max_hop_depth=2)
    prepared_roots: list[dict[str, Any]] = []
    raw_skill_counts_by_employer: dict[str, int] = {}
    raw_metric_counts_by_employer: dict[str, int] = {}

    # Pass 1: authority and actual graph walk only. No targeting text is consulted.
    for employer_lane, filename in _BUNDLE_FILES:
        doc = _load_bundle_doc(repo_root, filename)
        metric_nodes = _bundle_metric_nodes(doc)
        for bundle in doc.get("bundles") or []:
            if not isinstance(bundle, dict):
                continue
            bundle_id = str(bundle.get("role_episode_bundle_id") or "").strip()
            if not bundle_id:
                continue
            root_path = f"root:{bundle_id}"
            recorder.record(
                event_type="node_discovered",
                hop_depth=0,
                target_node_id=bundle_id,
                candidate_path_id=root_path,
                metadata={"candidate_type": "role_episode_root", "employer_lane": employer_lane},
            )
            root_auth = _root_authority(bundle, section_id=section_id)
            recorder.record(
                event_type="authority_evaluated",
                hop_depth=0,
                target_node_id=bundle_id,
                candidate_path_id=root_path,
                authority_pass=bool(root_auth["authority_pass"]),
                reason_codes=root_auth["reason_codes"],
            )

            skill_records: list[dict[str, Any]] = []
            raw_skill_ids = sorted({str(value).strip() for value in bundle.get("graph_skill_node_ids") or [] if str(value).strip()})
            raw_skill_counts_by_employer[employer_lane] = raw_skill_counts_by_employer.get(employer_lane, 0) + len(raw_skill_ids)
            for skill_id in raw_skill_ids:
                path_id = f"{root_path}/skill:{skill_id}"
                recorder.record(
                    event_type="edge_traversed",
                    hop_depth=1,
                    source_node_id=bundle_id,
                    target_node_id=skill_id,
                    edge_type="role_episode_contains_skill",
                    candidate_path_id=path_id,
                )
                authority = _skill_authority(
                    skill_id=skill_id,
                    row=skill_by_id.get(skill_id),
                    bundle=bundle,
                    section_id=section_id,
                )
                recorder.record(
                    event_type="authority_evaluated",
                    hop_depth=1,
                    source_node_id=bundle_id,
                    target_node_id=skill_id,
                    edge_type="role_episode_contains_skill",
                    candidate_path_id=path_id,
                    authority_pass=bool(authority["authority_pass"]),
                    reason_codes=authority["reason_codes"],
                )
                skill_records.append(
                    {
                        "candidate_id": skill_id,
                        "candidate_path_id": path_id,
                        "authority": authority,
                        "row": skill_by_id.get(skill_id) or {},
                    }
                )

            metric_records: list[dict[str, Any]] = []
            raw_metric_ids = sorted({str(value).strip() for value in bundle.get("linked_metric_outcome_ids") or [] if str(value).strip()})
            raw_metric_counts_by_employer[employer_lane] = raw_metric_counts_by_employer.get(employer_lane, 0) + len(raw_metric_ids)
            for metric_id in raw_metric_ids:
                path_id = f"{root_path}/metric:{metric_id}"
                recorder.record(
                    event_type="edge_traversed",
                    hop_depth=1,
                    source_node_id=bundle_id,
                    target_node_id=metric_id,
                    edge_type="role_episode_has_metric_outcome",
                    candidate_path_id=path_id,
                )
                authority = _metric_authority(
                    metric_id=metric_id,
                    node=metric_nodes.get(metric_id),
                    bundle=bundle,
                    section_id=section_id,
                )
                recorder.record(
                    event_type="authority_evaluated",
                    hop_depth=1,
                    source_node_id=bundle_id,
                    target_node_id=metric_id,
                    edge_type="role_episode_has_metric_outcome",
                    candidate_path_id=path_id,
                    authority_pass=bool(authority["authority_pass"]),
                    reason_codes=authority["reason_codes"],
                )
                metric_records.append(
                    {
                        "candidate_id": metric_id,
                        "candidate_path_id": path_id,
                        "authority": authority,
                        "node": metric_nodes.get(metric_id) or {},
                    }
                )

            fact_records: list[dict[str, Any]] = []
            for fact_id in sorted({str(value).strip() for value in bundle.get("linked_source_fact_ids") or [] if str(value).strip()}):
                path_id = f"{root_path}/fact:{fact_id}"
                recorder.record(
                    event_type="edge_traversed",
                    hop_depth=1,
                    source_node_id=bundle_id,
                    target_node_id=fact_id,
                    edge_type="role_episode_supported_by_fact",
                    candidate_path_id=path_id,
                )
                authority = evaluate_pretarget_authority(
                    candidate_id=fact_id,
                    candidate_type="source_fact",
                    section_id=section_id,
                    section_allowed=bool(root_auth["section_allowed"]),
                    external_eligible=True,
                    claim_eligible=True,
                    source_refs=[fact_id],
                    path_present=True,
                )
                recorder.record(
                    event_type="authority_evaluated",
                    hop_depth=1,
                    source_node_id=bundle_id,
                    target_node_id=fact_id,
                    edge_type="role_episode_supported_by_fact",
                    candidate_path_id=path_id,
                    authority_pass=bool(authority["authority_pass"]),
                    reason_codes=authority["reason_codes"],
                )
                fact_records.append(
                    {
                        "candidate_id": fact_id,
                        "candidate_path_id": path_id,
                        "authority": authority,
                    }
                )

            prepared_roots.append(
                {
                    "employer_lane": employer_lane,
                    "bundle": bundle,
                    "metric_nodes": metric_nodes,
                    "candidate_path_id": root_path,
                    "authority": root_auth,
                    "skills": skill_records,
                    "metrics": metric_records,
                    "facts": fact_records,
                }
            )

    if not prepared_roots:
        raise ValueError(f"selected graph evidence plan produced empty traversal for {section_id!r}")

    # Pass 2: target relevance is computed only for authority-passing evidence.
    mandate_route = resolve_mandate_route(
        target_role=target_role, jd_text=jd_text, briefing_text=briefing_text
    )
    target_role_profile = mandate_route.selector_profile
    canonical_projection_role = mandate_route.canonical_projection_role
    unify_slot_bundle_map: dict[str, str] = {}
    required_unify_root_ids: set[str] = set()
    ibm_slot_bundle_map: dict[str, str] = {}
    required_ibm_root_ids: set[str] = set()
    if section_id == "unify_bullets":
        from apps_rg.runtime.sections.unify_role_episode_evidence import (
            resolve_unify_bullet_slot_bundle_map_with_fallback,
        )

        unify_slot_bundle_map = resolve_unify_bullet_slot_bundle_map_with_fallback(
            canonical_projection_role,
            repo_root=repo_root,
        )
        required_unify_root_ids = {
            str(root_id).strip()
            for root_id in unify_slot_bundle_map.values()
            if str(root_id).strip()
        }
    elif section_id == "ibm_bullets":
        from apps_rg.runtime.sections.ibm_role_episode_evidence import (
            resolve_ibm_bullet_slot_bundle_map_with_fallback,
        )

        ibm_slot_bundle_map = resolve_ibm_bullet_slot_bundle_map_with_fallback(
            canonical_projection_role,
            repo_root=repo_root,
        )
        required_ibm_root_ids = {
            str(root_id).strip()
            for root_id in ibm_slot_bundle_map.values()
            if str(root_id).strip()
        }
    from apps_rg.runtime.c0.mandate_routing_engine import plan_targeting_text

    # The plan targets the role and the job description only (denied clauses cut). The briefing adds
    # no requirement, route, root or ranking score: it is reworded on every research run, and the
    # same job must give the same plan. It is recorded below and reaches the writers' prompts.
    target_blob = plan_targeting_text(target_role=target_role, jd_text=jd_text)
    jd_role_blob = target_blob.lower()
    from apps_rg.runtime.c0.brief_source_facts import (
        BRIEF_FACT_ASK_SCHEMA,
        BriefFactAsks,
        brief_source_facts_digest,
        coerce_brief_source_facts,
        delivered_work_text,
    )

    plan_brief_facts = coerce_brief_source_facts(brief_source_facts)
    fact_asks = BriefFactAsks(
        plan_brief_facts,
        target_blob,
        [
            text
            for root in prepared_roots
            for text in (
                _bundle_target_blob(root["bundle"]),
                *(_skill_target_blob(sk["row"], sk["candidate_id"]) for sk in root["skills"]),
                *(_metric_target_blob(m["node"], m["candidate_id"]) for m in root["metrics"]),
            )
        ],
    )
    fact_raises: list[dict[str, Any]] = []

    def _apply_fact_ask(record: dict[str, Any], kind: str, candidate_id: str, candidate_text: str, delivered: str) -> float:
        raised = fact_asks.raise_for(candidate_text, delivered)
        if raised is None:
            return 0.0
        record["brief_fact_ask"] = raised.as_dict()
        fact_raises.append({"candidate_type": kind, "candidate_id": candidate_id, **raised.as_dict()})
        return raised.bonus
    has_explicit_cosell = any(
        k in jd_role_blob
        for k in ("co-sell", "cosell", "hyperscaler alliance", "partner gtm", "channel partner", "joint gtm", "joint go-to-market")
    )
    required_requirement_ids = tuple(
        rid for rid in _canonical_requirement_ids(target_blob)
        if target_role_profile == "ai_partnerships_gtm" or has_explicit_cosell or rid not in _PARTNER_ONLY_REQUIREMENT_IDS
    )
    fde_context = mandate_route.fde_context
    briefing_signal_packet = {
        **extract_briefing_signal_packet(briefing_text),
        "role_family_key": canonical_projection_role,
        "target_role_profile": target_role_profile,
    }
    employer_weights = dict(mandate_route.employer_weights)
    has_non_plumbing_exec_root = section_id == "executive_summary" and any(
        str(r["bundle"].get("role_episode_bundle_id") or "") not in EXEC_SUMMARY_INTERNAL_PLUMBING_ROOTS
        and r["authority"]["authority_pass"]
        for r in prepared_roots
    )
    eligible_roots: list[dict[str, Any]] = []
    for root in prepared_roots:
        if has_non_plumbing_exec_root and str(root["bundle"].get("role_episode_bundle_id") or "") in EXEC_SUMMARY_INTERNAL_PLUMBING_ROOTS:
            root["target_alignment_score"] = 0.0
            root["ranking_score"] = 0.0
            root["structural_rejection_reason"] = "exec_summary_internal_plumbing_excluded"
            continue
        if not root["authority"]["authority_pass"]:
            root["target_alignment_score"] = 0.0
            root["ranking_score"] = 0.0
            continue
        authorized_skills = [row for row in root["skills"] if row["authority"]["authority_pass"]]
        authorized_facts = [row for row in root["facts"] if row["authority"]["authority_pass"]]
        authorized_metrics = [row for row in root["metrics"] if row["authority"]["authority_pass"]]
        skill_cap, _metric_cap, _band = _caps_for(
            section_id=section_id,
            weight=employer_weights.get(root["employer_lane"], 0.0),
        )
        if (
            not authorized_skills
            or not authorized_facts
            or skill_cap <= 0
            or (section_id in ("executive_summary", "competencies") and not authorized_metrics)
        ):
            root["target_alignment_score"] = 0.0
            root["ranking_score"] = 0.0
            if not authorized_skills:
                reason = "no_authorized_skill_children"
            elif not authorized_facts:
                reason = "no_authorized_source_fact_children"
            elif section_id in ("executive_summary", "competencies") and not authorized_metrics:
                reason = "no_authorized_metric_children"
            else:
                reason = "section_skill_cap_zero"
            root["structural_rejection_reason"] = reason
            continue
        root_alignment = _bundle_target_score(root["bundle"], target_blob=target_blob)
        bundle_id_str = str(root["bundle"].get("role_episode_bundle_id") or "")
        if (
            target_role_profile != "ai_partnerships_gtm"
            and not has_explicit_cosell
            and bundle_id_str in _COSELL_HEAVY_ROOT_IDS
            and (
                not mandate_route.requires_commercial_pairing
                or target_role_profile in _COSELL_OFF_MANDATE_PROFILES
            )
        ):
            root_alignment = max(0.1, round(root_alignment - 0.65, 6))
        elif fde_context and bundle_id_str in _FDE_CORE_ROOT_IDS:
            root_alignment = round(root_alignment + 1.25, 6)
        root_delivered = delivered_work_text(root["bundle"])
        root_alignment = round(
            root_alignment
            + _apply_fact_ask(root, "root", bundle_id_str, _bundle_target_blob(root["bundle"]), root_delivered),
            6,
        )
        root["target_alignment_score"] = root_alignment
        # Employer affinity must never reserve a root slot ahead of a more
        # relevant graph-approved candidate.  Keep it as a small deterministic
        # tie-break only during shared-section slot selection.
        root["ranking_score"] = round(root_alignment, 6)
        root["canonical_requirement_ids"] = _root_requirement_ids(root)
        for skill in authorized_skills:
            proof = _skill_proof_strength(skill["row"])
            alignment = _skill_target_score(skill["row"], skill["candidate_id"], target_blob)
            alignment = round(
                alignment
                + _apply_fact_ask(
                    skill, "skill", str(skill["candidate_id"]), _skill_target_blob(skill["row"], skill["candidate_id"]), root_delivered
                ),
                6,
            )
            skill["proof_strength_raw"] = proof
            skill["target_alignment_score"] = alignment
            skill["ranking_score"] = round(proof + alignment, 6)
        for metric in root["metrics"]:
            if not metric["authority"]["authority_pass"]:
                continue
            proof = 1.0 if metric["node"].get("approved", True) else 0.0
            alignment = _metric_target_score(metric["node"], metric["candidate_id"], target_blob)
            metric_blob = _metric_target_blob(metric["node"], metric["candidate_id"])
            alignment = round(
                alignment
                + _apply_fact_ask(
                    metric,
                    "metric",
                    str(metric["candidate_id"]),
                    metric_blob,
                    f"{root_delivered} {metric['node'].get('claim_text') or ''}",
                ),
                6,
            )
            metric["proof_strength_raw"] = proof
            metric["target_alignment_score"] = alignment
            metric["ranking_score"] = round(proof + alignment, 6)
        eligible_roots.append(root)

    if not eligible_roots:
        raise ValueError(f"selected graph evidence plan has no authority-passing roots for {section_id!r}")

    max_items = int(
        limit
        or _EMPLOYER_SECTION_LIMITS.get(section_id)
        or _SHARED_SECTION_LIMITS.get(section_id)
        or 8
    )
    if required_unify_root_ids:
        eligible_by_id = {
            str(row["bundle"].get("role_episode_bundle_id") or ""): row
            for row in eligible_roots
        }
        missing_required_roots = sorted(required_unify_root_ids - set(eligible_by_id))
        if missing_required_roots:
            raise ValueError(
                f"{section_id}: required slot bundles are not authority-eligible: "
                + ", ".join(missing_required_roots)
            )
        if len(required_unify_root_ids) > max_items:
            raise ValueError(
                f"{section_id}: {len(required_unify_root_ids)} required slot bundles exceed "
                f"the root budget {max_items}"
            )
        required_order = [
            str(root_id).strip()
            for _slot_id, root_id in unify_slot_bundle_map.items()
            if str(root_id).strip()
        ]
        selected_roots = [eligible_by_id[root_id] for root_id in required_order]
        selected_roots.extend(
            row
            for row in sorted(
                eligible_roots,
                key=lambda row: (
                    -float(row["ranking_score"]),
                    row["employer_lane"],
                    str(row["bundle"].get("role_episode_bundle_id") or ""),
                ),
            )
            if str(row["bundle"].get("role_episode_bundle_id") or "")
            not in required_unify_root_ids
        )
        selected_roots = selected_roots[:max_items]
        budgets = {
            "required_unify_slot_bundles": len(required_unify_root_ids),
            "ranked_remainder": max_items - len(required_unify_root_ids),
        }
    elif section_id in _SHARED_SECTION_LIMITS:
        selected_roots, budgets = _select_shared_roots_with_requirement_coverage(
            eligible_roots=eligible_roots,
            required_requirement_ids=required_requirement_ids,
            employer_weights=employer_weights,
            max_items=max_items,
            section_id=section_id,
            credential_elevation_ids=tuple(mandate_route.credential_elevation_ids),
        )
    else:
        budgets = {}
        selected_roots = sorted(
            eligible_roots,
            key=lambda row: (
                -float(row["ranking_score"]),
                row["employer_lane"],
                str(row["bundle"].get("role_episode_bundle_id") or ""),
            ),
        )[:max_items]

    selected_root_ids = {
        str(root["bundle"].get("role_episode_bundle_id") or "") for root in selected_roots
    }
    selected_skill_ids_seen: set[str] = set()
    selected_metric_ids_seen: set[str] = set()
    facts: list[dict[str, Any]] = []
    pre_facts: list[dict[str, Any]] = []
    selected_skills: list[dict[str, Any]] = []
    selected_metrics_detail: list[dict[str, Any]] = []
    excluded_due_to_root_cap: list[dict[str, Any]] = []
    excluded_due_to_metric_cap: list[dict[str, Any]] = []
    decisions: list[dict[str, Any]] = []
    skill_caps_by_root: dict[str, int] = {}
    metric_caps_by_root: dict[str, int] = {}
    metric_caps_by_root_before_floor: dict[str, int] = {}
    root_weight_bands: dict[str, str] = {}
    employer_root_weights: dict[str, float] = {}
    selected_skill_counts_by_employer: Counter[str] = Counter(
        {employer: 0 for employer in employer_weights}
    )
    selected_metric_counts_by_employer: Counter[str] = Counter(
        {employer: 0 for employer in employer_weights}
    )
    selected_metric_counts_by_employer_before_floor: Counter[str] = Counter(
        {employer: 0 for employer in employer_weights}
    )

    selected_root_order = {
        str(root["bundle"].get("role_episode_bundle_id") or ""): index
        for index, root in enumerate(selected_roots)
    }
    processing_roots = sorted(
        prepared_roots,
        key=lambda root: (
            0
            if str(root["bundle"].get("role_episode_bundle_id") or "")
            in selected_root_order
            else 1,
            selected_root_order.get(
                str(root["bundle"].get("role_episode_bundle_id") or ""), 10**9
            ),
            str(root["candidate_path_id"]),
        ),
    )

    for root in processing_roots:
        bundle = root["bundle"]
        bundle_id = str(bundle.get("role_episode_bundle_id") or "")
        employer_lane = root["employer_lane"]
        root_selected = bundle_id in selected_root_ids
        if not root["authority"]["authority_pass"]:
            root_reason = list(root["authority"]["reason_codes"])
        elif root.get("structural_rejection_reason"):
            root_reason = [str(root["structural_rejection_reason"])]
        elif root_selected:
            root_reason = [
                "selected_by_required_unify_slot_bundle_map"
                if bundle_id in required_unify_root_ids
                else (
                    "selected_by_global_requirement_coverage"
                    if section_id in _SHARED_SECTION_LIMITS
                    else "selected_by_authority_then_rank"
                )
            ]
        else:
            root_reason = [
                "global_root_budget_not_selected"
                if section_id in _SHARED_SECTION_LIMITS
                else "root_budget_not_selected"
            ]
        root_decision = build_candidate_decision(
            section_id=section_id,
            candidate_id=bundle_id,
            candidate_type="role_episode_root",
            candidate_path_id=root["candidate_path_id"],
            decision="selected" if root_selected else "rejected",
            reason_codes=root_reason,
            authority=root["authority"],
            hop_depth=0,
            root_id=bundle_id,
            employer_lane=employer_lane,
            target_alignment_score=float(root.get("target_alignment_score") or 0.0),
            ranking_score=float(root.get("ranking_score") or 0.0),
            extra={
                "employer": str(bundle.get("employer") or ""),
                "title": role_episode_bundle_title(bundle),
                # Preserve the graph-authored role-episode theme in the frozen
                # C0.3 candidate record. A later whole-resume allocation can
                # use this exact, human-readable surface without re-reading a
                # mutable graph source or inventing a phrase from node IDs.
                "bundle_theme": str(bundle.get("bundle_theme") or ""),
                "claim_text": str(bundle.get("claim_text") or ""),
                "claim_action": str(bundle.get("claim_action") or ""),
                "claim_scope": str(bundle.get("claim_scope") or ""),
                "claim_outcome": str(bundle.get("claim_outcome") or ""),
                "linked_source_fact_ids": [
                    str(value)
                    for value in bundle.get("linked_source_fact_ids") or []
                    if str(value).strip()
                ],
                "graph_skill_node_ids": [row["candidate_id"] for row in root["skills"]],
                "metric_outcome_ids": [row["candidate_id"] for row in root["metrics"]],
                "job_fit_rank": root.get("job_fit_rank"),
                "canonical_requirement_ids": list(root.get("canonical_requirement_ids") or []),
                "slot_requirement_gain": list(root.get("slot_requirement_gain") or []),
                "slot_employer_tiebreak": root.get("slot_employer_tiebreak"),
                "slot_selection_score": root.get("slot_selection_score"),
            },
        )
        decisions.append(root_decision)
        recorder.record(
            event_type="candidate_terminal",
            hop_depth=0,
            target_node_id=bundle_id,
            candidate_path_id=root["candidate_path_id"],
            authority_pass=bool(root["authority"]["authority_pass"]),
            decision=root_decision["decision"],
            reason_codes=root_reason,
        )

        weight = employer_weights.get(employer_lane, 0.0)
        skill_cap, metric_cap, band = _caps_for(section_id=section_id, weight=weight)
        metric_floor = _metric_floor_for_section(section_id)
        eligible_skills = sorted(
            [row for row in root["skills"] if row["authority"]["authority_pass"]],
            key=lambda row: (-float(row.get("ranking_score") or 0.0), row["candidate_id"]),
        )
        eligible_metrics = sorted(
            [row for row in root["metrics"] if row["authority"]["authority_pass"]],
            key=lambda row: (-float(row.get("ranking_score") or 0.0), row["candidate_id"]),
        )
        effective_metric_cap = min(len(eligible_metrics), max(metric_cap, metric_floor))
        skill_caps_by_root[bundle_id] = skill_cap
        metric_caps_by_root_before_floor[bundle_id] = metric_cap
        metric_caps_by_root[bundle_id] = effective_metric_cap
        root_weight_bands[bundle_id] = band
        employer_root_weights[bundle_id] = weight

        selected_skill_rows: list[dict[str, Any]] = []
        selected_metric_rows_before_floor: list[dict[str, Any]] = []
        selected_metric_rows: list[dict[str, Any]] = []
        if root_selected:
            for row in eligible_skills:
                if row["candidate_id"] in selected_skill_ids_seen:
                    continue
                if len(selected_skill_rows) >= skill_cap:
                    break
                selected_skill_rows.append(row)
                selected_skill_ids_seen.add(row["candidate_id"])
            available_metrics = [row for row in eligible_metrics if row["candidate_id"] not in selected_metric_ids_seen]
            selected_metric_rows_before_floor = available_metrics[:metric_cap]
            selected_metric_rows = available_metrics[:effective_metric_cap]
            selected_metric_ids_seen.update(row["candidate_id"] for row in selected_metric_rows)

        selected_skill_ids = [row["candidate_id"] for row in selected_skill_rows]
        selected_metric_ids_before_floor = [row["candidate_id"] for row in selected_metric_rows_before_floor]
        selected_metric_ids = [row["candidate_id"] for row in selected_metric_rows]

        if root_selected:
            selected_skill_counts_by_employer[employer_lane] += len(selected_skill_ids)
            selected_metric_counts_by_employer_before_floor[employer_lane] += len(selected_metric_ids_before_floor)
            selected_metric_counts_by_employer[employer_lane] += len(selected_metric_ids)
            for row in selected_skill_rows:
                selected_skills.append(
                    {
                        "skill_id": row["candidate_id"],
                        # Preserve the graph-authored display surface and the
                        # supporting references through C0.3 selection.  A
                        # downstream allocation may render the selected skill
                        # for a résumé, but must never reconstruct it from an
                        # opaque node ID.
                        "skill_label": str(
                            row["row"].get("label") or row["row"].get("name") or ""
                        ),
                        "source_refs": list(
                            row["authority"].get("source_refs") or []
                        ),
                        "role_episode_bundle_id": bundle_id,
                        "employer_lane": employer_lane,
                        "root_weight": weight,
                        "root_weight_band": band,
                        "proof_strength_raw": row.get("proof_strength_raw", 0.0),
                        "target_alignment_score": row.get("target_alignment_score", 0.0),
                        "ranking_score": row.get("ranking_score", 0.0),
                    }
                )
            for row in selected_metric_rows:
                node = row["node"]
                selected_metrics_detail.append(
                    {
                        "metric_outcome_id": row["candidate_id"],
                        "role_episode_bundle_id": bundle_id,
                        "employer_lane": employer_lane,
                        "root_weight": weight,
                        "root_weight_band": band,
                        "metric": str(node.get("metric") or node.get("claim_text") or row["candidate_id"]),
                        "proof_strength_raw": row.get("proof_strength_raw", 0.0),
                        "target_alignment_score": row.get("target_alignment_score", 0.0),
                        "ranking_score": row.get("ranking_score", 0.0),
                    }
                )
            pre_facts.append(
                _bundle_to_fact(
                    bundle,
                    employer_lane=employer_lane,
                    metric_nodes=root["metric_nodes"],
                    selected_skill_ids=selected_skill_ids,
                    selected_metric_ids=selected_metric_ids_before_floor,
                )
            )
            facts.append(
                _bundle_to_fact(
                    bundle,
                    employer_lane=employer_lane,
                    metric_nodes=root["metric_nodes"],
                    selected_skill_ids=selected_skill_ids,
                    selected_metric_ids=selected_metric_ids,
                )
            )

        selected_skill_set = set(selected_skill_ids)
        for row in root["skills"]:
            if not row["authority"]["authority_pass"]:
                decision, reasons = "rejected", list(row["authority"]["reason_codes"])
            elif not root_selected:
                decision, reasons = "rejected", ["parent_root_not_selected"]
            elif row["candidate_id"] in selected_skill_set:
                decision, reasons = "selected", ["selected_after_full_sibling_ranking"]
            elif row["candidate_id"] in selected_skill_ids_seen:
                decision, reasons = "rejected", ["skill_already_selected_in_section"]
            else:
                decision, reasons = "rejected", ["skill_root_cap"]
                excluded_due_to_root_cap.append(
                    {
                        "graph_evidence_id": row["candidate_id"],
                        "role_episode_bundle_id": bundle_id,
                        "employer_lane": employer_lane,
                        "cap": skill_cap,
                        "reason": "skill_root_cap",
                    }
                )
            candidate = build_candidate_decision(
                section_id=section_id,
                candidate_id=row["candidate_id"],
                candidate_type="leaf_skill",
                candidate_path_id=row["candidate_path_id"],
                decision=decision,
                reason_codes=reasons,
                authority=row["authority"],
                hop_depth=1,
                parent_id=bundle_id,
                root_id=bundle_id,
                employer_lane=employer_lane,
                proof_strength_raw=float(row.get("proof_strength_raw") or 0.0),
                target_alignment_score=float(row.get("target_alignment_score") or 0.0),
                ranking_score=float(row.get("ranking_score") or 0.0),
                path_signature=f"{bundle_id}->role_episode_contains_skill->{row['candidate_id']}",
                extra={
                    "skill_label": str(
                        row["row"].get("label") or row["row"].get("name") or ""
                    ),
                    "skill_text": _skill_surface_text(row["row"]),
                    "source_refs": list(row["authority"].get("source_refs") or []),
                },
            )
            decisions.append(candidate)
            recorder.record(
                event_type="candidate_terminal",
                hop_depth=1,
                source_node_id=bundle_id,
                target_node_id=row["candidate_id"],
                edge_type="role_episode_contains_skill",
                candidate_path_id=row["candidate_path_id"],
                authority_pass=bool(row["authority"]["authority_pass"]),
                decision=decision,
                reason_codes=reasons,
            )

        selected_metric_set = set(selected_metric_ids)
        for row in root["metrics"]:
            if not row["authority"]["authority_pass"]:
                decision, reasons = "rejected", list(row["authority"]["reason_codes"])
            elif not root_selected:
                decision, reasons = "rejected", ["parent_root_not_selected"]
            elif row["candidate_id"] in selected_metric_set:
                decision, reasons = "selected", ["selected_after_full_metric_ranking"]
            elif row["candidate_id"] in selected_metric_ids_seen:
                decision, reasons = "rejected", ["metric_already_selected_in_section"]
            else:
                decision, reasons = "rejected", ["metric_root_cap"]
                excluded_due_to_metric_cap.append(
                    {
                        "graph_evidence_id": row["candidate_id"],
                        "role_episode_bundle_id": bundle_id,
                        "employer_lane": employer_lane,
                        "cap": effective_metric_cap,
                        "reason": "metric_root_cap",
                    }
                )
            candidate = build_candidate_decision(
                section_id=section_id,
                candidate_id=row["candidate_id"],
                candidate_type="metric_outcome",
                candidate_path_id=row["candidate_path_id"],
                decision=decision,
                reason_codes=reasons,
                authority=row["authority"],
                hop_depth=1,
                parent_id=bundle_id,
                root_id=bundle_id,
                employer_lane=employer_lane,
                proof_strength_raw=float(row.get("proof_strength_raw") or 0.0),
                target_alignment_score=float(row.get("target_alignment_score") or 0.0),
                ranking_score=float(row.get("ranking_score") or 0.0),
                path_signature=f"{bundle_id}->role_episode_has_metric_outcome->{row['candidate_id']}",
                extra={
                    "metric": str(row["node"].get("metric") or ""),
                    "metric_type": str(row["node"].get("metric_type") or ""),
                    "metric_claim_text": str(row["node"].get("claim_text") or ""),
                    "approved": bool(row["node"].get("approved", True)),
                    "support_level": str(row["node"].get("support_level") or ""),
                    "section_eligibility": [
                        str(value).strip()
                        for value in row["node"].get("section_eligibility") or []
                        if str(value).strip()
                    ],
                    "provenance_source_refs": [
                        str(value).strip()
                        for value in row["node"].get("provenance_source_refs") or []
                        if str(value).strip()
                    ],
                    "metric_surface_tokens": [
                        str(value)
                        for value in row["node"].get("surface_tokens") or []
                        if str(value).strip()
                    ],
                    "source_refs": list(row["authority"].get("source_refs") or []),
                },
            )
            decisions.append(candidate)
            recorder.record(
                event_type="candidate_terminal",
                hop_depth=1,
                source_node_id=bundle_id,
                target_node_id=row["candidate_id"],
                edge_type="role_episode_has_metric_outcome",
                candidate_path_id=row["candidate_path_id"],
                authority_pass=bool(row["authority"]["authority_pass"]),
                decision=decision,
                reason_codes=reasons,
            )

        for row in root["facts"]:
            if not row["authority"]["authority_pass"]:
                decision, reasons = "rejected", list(row["authority"]["reason_codes"])
            elif root_selected:
                decision, reasons = "selected", ["selected_support_fact_with_root"]
            else:
                decision, reasons = "rejected", ["parent_root_not_selected"]
            candidate = build_candidate_decision(
                section_id=section_id,
                candidate_id=row["candidate_id"],
                candidate_type="source_fact",
                candidate_path_id=row["candidate_path_id"],
                decision=decision,
                reason_codes=reasons,
                authority=row["authority"],
                hop_depth=1,
                parent_id=bundle_id,
                root_id=bundle_id,
                employer_lane=employer_lane,
                proof_strength_raw=1.0 if row["authority"]["authority_pass"] else 0.0,
                path_signature=f"{bundle_id}->role_episode_supported_by_fact->{row['candidate_id']}",
                extra={"source_refs": list(row["authority"].get("source_refs") or [])},
            )
            decisions.append(candidate)
            recorder.record(
                event_type="candidate_terminal",
                hop_depth=1,
                source_node_id=bundle_id,
                target_node_id=row["candidate_id"],
                edge_type="role_episode_supported_by_fact",
                candidate_path_id=row["candidate_path_id"],
                authority_pass=bool(row["authority"]["authority_pass"]),
                decision=decision,
                reason_codes=reasons,
            )

    if not facts:
        raise ValueError(f"selected graph evidence plan produced no selected facts for {section_id!r}")

    decisions.sort(
        key=lambda row: (
            int(row.get("hop_depth") or 0),
            str(row.get("candidate_type") or ""),
            str(row.get("candidate_path_id") or ""),
        )
    )
    ordered, allowed = build_allowed_fact_ids_for_plan_facts(facts)
    selected_nodes = [str(fact["role_episode_bundle_id"]) for fact in facts]
    selected_metrics = list(dict.fromkeys(str(row["metric_outcome_id"]) for row in selected_metrics_detail))
    selected_skill_ids_all = [str(row["skill_id"]) for row in selected_skills]
    selected_employer_roots: dict[str, list[str]] = {}
    selected_employers: list[str] = []
    for fact in facts:
        employer_lane = str(fact.get("employer_lane") or "")
        selected_employer_roots.setdefault(employer_lane, []).append(str(fact["role_episode_bundle_id"]))
        employer = str(fact.get("employer") or "")
        if employer and employer not in selected_employers:
            selected_employers.append(employer)

    selected_edges = [
        {
            "edge_type": "role_episode_contains_skill",
            "source": str(row["role_episode_bundle_id"]),
            "target": str(row["skill_id"]),
        }
        for row in selected_skills
    ] + [
        {
            "edge_type": "role_episode_has_metric_outcome",
            "source": str(row["role_episode_bundle_id"]),
            "target": str(row["metric_outcome_id"]),
        }
        for row in selected_metrics_detail
    ]

    pre_depth_report = build_graph_evidence_depth_report({"facts": pre_facts}, section_id=section_id)
    post_depth_report = build_graph_evidence_depth_report({"facts": facts}, section_id=section_id)
    depth_comparison_report = build_graph_evidence_depth_comparison_report(
        section_id=section_id,
        pre_report=pre_depth_report,
        post_report=post_depth_report,
        fix_label="competencies_metric_floor_v1" if section_id == "competencies" else "shared_lane_metric_floor_v1",
    )
    candidate_receipt = build_candidate_receipt(section_id=section_id, decisions=decisions)
    rejected_root_ids = [
        str(row["candidate_id"])
        for row in decisions
        if row.get("candidate_type") == "role_episode_root" and row.get("decision") == "rejected"
    ]
    traversal_receipt = recorder.build_receipt(
        decisions=decisions,
        selected_root_ids=selected_nodes,
        rejected_root_ids=rejected_root_ids,
        target_role_profile=target_role_profile,
    )
    counts = traversal_receipt["frontier_size_by_hop_depth"]
    traversal_receipt["frontier_size_by_hop_depth"] = {
        "0_role_episode_roots": int(counts.get("0") or 0),
        "1_leaf_skill_candidates": sum(1 for row in decisions if row.get("candidate_type") == "leaf_skill"),
        "2_metric_outcome_candidates": sum(1 for row in decisions if row.get("candidate_type") == "metric_outcome"),
        "1_source_fact_candidates": sum(1 for row in decisions if row.get("candidate_type") == "source_fact"),
    }
    authority_rows = [dict(row["authority"]) for row in decisions]
    pretarget_authority_receipt = {
        "schema_version": "c03_pretarget_authority_receipt_v1",
        "section_id": section_id,
        "candidate_count": len(authority_rows),
        "authority_pass_count": sum(1 for row in authority_rows if row.get("authority_pass")),
        "authority_block_count": sum(1 for row in authority_rows if not row.get("authority_pass")),
        "targeting_consulted_count": sum(1 for row in authority_rows if row.get("targeting_consulted")),
        "authority_before_targeting_pass": all(
            row.get("targeting_consulted") is False
            and row.get("authority_evaluated_before_targeting") is True
            for row in authority_rows
        ),
        "authority_decisions_digest": stable_digest(authority_rows),
    }
    concentration_policy = build_graph_skill_concentration_policy(
        counts=dict(selected_skill_counts_by_employer),
        distribution_kind="employer_lane",
        bucket_ids=tuple(employer_weights.keys()),
        context={
            "section_id": section_id,
            "target_role_profile": target_role_profile,
            "target_role": target_role,
        },
    )
    raw_max_emp = max(raw_skill_counts_by_employer, key=raw_skill_counts_by_employer.get)
    selected_max_emp = (
        max(selected_skill_counts_by_employer, key=selected_skill_counts_by_employer.get)
        if selected_skill_counts_by_employer
        else ""
    )

    plan = {
        "section_id": section_id,
        "selection_method": selection_method_for_section(section_id),
        "source_authority_contract": {
            "schema_version": "c03_source_authority_contract_v1",
            "authority_source": "augmented_skills_graph",
            "graph_ref": "apps_rg/fact_inventory/master_skills_arsenal_ledger.json",
            "graph_digest": graph_digest,
            "graph_version": graph_version_from_payload(graph),
            "authority_evaluated_before_targeting": True,
            "targeting_inputs_are_non_authority": True,
            "missing_authority_fails_closed": True,
        },
        "pretarget_authority_receipt": pretarget_authority_receipt,
        "target_role_profile": target_role_profile,
        "role_family_key": canonical_projection_role,
        "canonical_projection_role": canonical_projection_role,
        "mandate_route": mandate_route.as_dict(),
        "credential_elevation_ids": (
            list(filter_executive_summary_credential_elevation_ids(mandate_route.credential_elevation_ids))
            if section_id == "executive_summary"
            else list(mandate_route.credential_elevation_ids)
        ),
        "slot_budget_profile": dict(mandate_route.slot_budget_profile),
        "unify_bullet_slot_bundle_map_resolved": unify_slot_bundle_map,
        "ibm_bullet_slot_bundle_map_resolved": ibm_slot_bundle_map,
        "graph_weight_profile": {
            "profile": target_role_profile,
            "employer_weights": employer_weights,
            "selection_model": "authority_first_global_requirement_coverage_v1",
        },
        "canonical_jd_requirement_ids": list(required_requirement_ids),
        "requirement_coverage": (
            budgets
            if section_id in _SHARED_SECTION_LIMITS
            else {
                "strategy": "section_local_ranking",
                "required_requirement_ids": list(required_requirement_ids),
                "covered_requirement_ids": [],
                "missing_requirement_ids": list(required_requirement_ids),
                "slot_decisions": [],
            }
        ),
        "selected_employer_roots": selected_employer_roots,
        "employer_root_weights": employer_root_weights,
        "root_weight_bands": root_weight_bands,
        "skill_caps_by_root": skill_caps_by_root,
        "metric_caps_by_root": metric_caps_by_root,
        "selected_nodes": selected_nodes,
        "selected_edges": selected_edges,
        "selected_skills": selected_skills,
        "selected_skill_ids": selected_skill_ids_all,
        "selected_metrics": selected_metrics,
        "selected_metrics_detail": selected_metrics_detail,
        "selected_employer_lanes": selected_employers,
        "selected_employer_lane_ids": [str(fact.get("employer_lane") or "") for fact in facts],
        "selected_headline_positioning_families": list(_HEADLINE_FAMILIES_BY_PROFILE.get(target_role_profile, ())),
        "selected_competency_families": list(_COMPETENCY_FAMILIES_BY_PROFILE.get(target_role_profile, ())),
        "briefing_signal_packet": briefing_signal_packet,
        # Which numbered brief fact raised which candidate (empty when the run held no such facts).
        "brief_source_fact_asks": {
            "schema_version": BRIEF_FACT_ASK_SCHEMA,
            "facts_digest": brief_source_facts_digest(plan_brief_facts),
            "fact_ids": [fact.fact_id for fact in plan_brief_facts],
            "raised": sorted(fact_raises, key=lambda r: (r["candidate_type"], r["candidate_id"])),
        },
        "concentration_policy": concentration_policy,
        "excluded_due_to_root_cap": excluded_due_to_root_cap,
        "excluded_due_to_metric_cap": excluded_due_to_metric_cap,
        "allowed_graph_evidence_ids": ordered,
        "selection_rationale": (
            "Authority and source lineage were evaluated before any target-role, JD, or briefing score. "
            "Every bounded root, skill, metric, and source-fact path received a terminal decision after "
            "full sibling ranking; targeting only ordered authority-passing candidates."
        ),
        "skew_diagnostics": {
            "raw_skill_counts_by_employer": raw_skill_counts_by_employer,
            "raw_metric_counts_by_employer": raw_metric_counts_by_employer,
            "selected_skill_counts_by_employer": dict(selected_skill_counts_by_employer),
            "selected_metric_counts_by_employer_before_floor": dict(selected_metric_counts_by_employer_before_floor),
            "selected_metric_counts_by_employer": dict(selected_metric_counts_by_employer),
            "root_slot_selection": budgets,
            "max_raw_skill_count_employer": raw_max_emp,
            "max_selected_skill_count_employer": selected_max_emp,
            "selection_normalized_by_employer_root_cap": False,
            "selection_uses_global_requirement_coverage": section_id in _SHARED_SECTION_LIMITS,
            "metric_caps_by_root_before_floor": metric_caps_by_root_before_floor,
            "metric_caps_by_root_after_floor": metric_caps_by_root,
            "thin_item_ids_before_floor": pre_depth_report.get("thin_item_ids") or [],
            "thin_item_ids_after_floor": post_depth_report.get("thin_item_ids") or [],
            "raw_density_dominance_detected": bool((pre_depth_report.get("detail_reuse_ratio") or 0.0) > 0.35),
        },
        "facts": facts,
        "required_fact_ids": [str(fact["fact_id"]) for fact in facts],
        "graph_candidate_decision_ledger": decisions,
        "graph_candidate_receipt": candidate_receipt,
        "graph_traversal_receipt": traversal_receipt,
        "graph_evidence_depth_pre_report": pre_depth_report,
        "graph_evidence_depth_report": post_depth_report,
        "graph_evidence_depth_post_report": post_depth_report,
        "graph_evidence_depth_comparison_report": depth_comparison_report,
        "graph_evidence_depth_status": post_depth_report.get("status"),
        "graph_evidence_semantic_coverage_pct": post_depth_report.get("semantic_coverage_pct"),
    }
    final = finalize_canonical_section_plan(plan)
    return final, ordered, allowed


__all__ = ["build_selected_graph_evidence_plan_for_section"]
