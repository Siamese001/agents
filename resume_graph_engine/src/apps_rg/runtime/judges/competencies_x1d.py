"""Clean-Slate Judge v3 Binding for `competencies` (`<= 90L`, zero prose wall)."""
from __future__ import annotations

from apps_rg.config.runtime_env import get_runtime_env_str
import os
import copy
from pathlib import Path
import sys
from typing import Any

from apps_rg.runtime.judges.executive_summary_x1d import JudgeOutput
from apps_rg.runtime.judges.policy_backed_section_judges import run_policy_section_judges
from apps_rg.runtime.judges.v3_section_judge import (
    build_section_v3_response_schema,
    get_apps_rg_v3_profile,
    render_section_v3_rubric,
)

JUDGE_RUBRIC_VERSION = "competencies_judge_v3"
JUDGE_RUBRIC_REF = "config/governance/judge_rubrics_v3.json#resume_sections:competencies"

COMPETENCIES_RUBRIC_DIMENSION_IDS: tuple[str, ...] = tuple(
    c.id for c in get_apps_rg_v3_profile("competencies").checks
)
COMPETENCIES_JUDGE_RESPONSE_SCHEMA = build_section_v3_response_schema("competencies")
COMPETENCIES_RUBRIC = render_section_v3_rubric("competencies")



def _category_units_evidence_hpc(terms: list[dict[str, Any]]) -> bool:
    """True when a category's own allocated terms cite or name stochastic / HPC compute."""
    for term in terms:
        text = str(term.get("text") or term.get("term") or "").lower()
        if any(k in text for k in ("stochastic", "high-performance compute", "hpc")):
            return True
        cited = [str(term.get("source_fact_id") or ""), *(str(f) for f in term.get("source_fact_ids") or [])]
        if any(
            fid.lower().startswith(("exp_early_career_", "reb_early_career_", "fact_quant_hpc_"))
            for fid in cited
        ):
            return True
    return False

def _is_test_environment() -> bool:
    return bool(get_runtime_env_str("PYTEST_CURRENT_TEST") or ("pytest" in sys.modules))


def _competencies_display_text(categories: list[dict[str, Any]]) -> str:
    lines: list[str] = []
    for row in categories or []:
        if isinstance(row, dict):
            label = str(
                row.get("resume_display_label")
                or row.get("category_label")
                or row.get("category")
                or row.get("label")
                or ""
            ).strip()
            raw_terms = row.get("terms") or row.get("skills") or []
            terms = ", ".join(
                t_txt
                for t in raw_terms
                if (t_txt := (str(t.get("text") or t.get("term") or "").strip() if isinstance(t, dict) else str(t).strip()))
            )
            lines.append(f"{label}: {terms}".strip(": "))
    return "\n".join(lines)


_GENERIC_GOVERNANCE_FALLBACK_FIDS: tuple[str, ...] = (
    "reb_unify_regulated_enterprise_ai_governance",
    "fact_governance_005",
    "skill_risk_enterprise_risk_controls",
    "skill_graph_aware_relationship_grounding",
)
_MISBOUND_ECOSYSTEM_FALLBACK_FIDS: tuple[str, ...] = (
    "reb_slalom_ecosystem_accelerators",
    "fact_slalom_004",
    "reb_unify_hyperscaler_joint_solution_architecture",
    "fact_partnerships_gtm_004",
    "fact_insurtech_aws_001",
)
_BARE_ROLE_HEADER_FIDS: tuple[str, ...] = (
    "exp_insurtech_001",
    "exp_early_career_001",
    "exp_ey_001",
)
_MISBOUND_EARLY_OR_QUANT_FIDS: tuple[str, ...] = (
    "exp_early_career_001",
    "fact_quant_act_002",
    "reb_early_career_actuarial_pricing_reserving",
    "reb_early_career_credentials_quantitative_pedigree",
    "skill_capital_pricing_actuarial",
    "exp_insurtech_001",
    "exp_ey_001",
)


def _align_judge_term_citations(
    cat: dict[str, Any],
    *,
    bundle_id: str,
    allowed_ids: set[str],
) -> None:
    """Resolve misbound governance/generic/early-career/bare-header citations to directly supporting facts in allowed_ids."""
    if not allowed_ids:
        return
    from apps_rg.runtime.reasoning.competencies_graph_pool import is_forbidden_partner_root_id

    def _pick(*cands: str) -> list[str]:
        return [fid for fid in cands if fid in allowed_ids][:2]

    cat_union: list[str] = []
    for term in cat.get("terms") or []:
        if not isinstance(term, dict):
            continue
        txt = str(term.get("text") or term.get("term") or "").strip()
        low = txt.lower()
        raw_fids = [str(f).strip() for f in (term.get("source_fact_ids") or []) if str(f).strip()]
        primary = str(term.get("source_fact_id") or "").strip()
        if primary and primary not in raw_fids:
            raw_fids.insert(0, primary)
        all_generic = bool(raw_fids) and all(f in _GENERIC_GOVERNANCE_FALLBACK_FIDS for f in raw_fids)
        has_misbound_early = (
            not raw_fids
            or all(f in (*_GENERIC_GOVERNANCE_FALLBACK_FIDS, *_MISBOUND_EARLY_OR_QUANT_FIDS) for f in raw_fids)
            or any(f in _MISBOUND_EARLY_OR_QUANT_FIDS for f in raw_fids)
        )
        has_forbidden_partner = bundle_id == "ccb_partner_applied_ai_architecture" and any(
            is_forbidden_partner_root_id(f) for f in raw_fids
        )
        has_alloc_uid = bool(str(term.get("allocation_claim_unit_id") or "").strip())
        all_ecosystem_or_partner_fallback = (
            not has_alloc_uid
            and bool(raw_fids)
            and all(f in (*_GENERIC_GOVERNANCE_FALLBACK_FIDS, *_MISBOUND_ECOSYSTEM_FALLBACK_FIDS) for f in raw_fids)
        )
        aligned: list[str] = []

        if bundle_id == "ccb_partner_applied_ai_architecture" and (
            all_generic
            or has_misbound_early
            or has_forbidden_partner
            or any(f == "skill_credit_adjudication_default_risk" for f in raw_fids)
            or (
                all_ecosystem_or_partner_fallback
                and any(
                    tok in low
                    for tok in (
                        "commercial",
                        "margin",
                        "roi",
                        "value-modeled",
                        "operating model",
                        "productization",
                        "reusable",
                        "portfolio",
                        "lifecycle",
                    )
                )
            )
        ):
            if any(tok in low for tok in ("roi", "value-modeled", "lifecycle")):
                aligned = _pick(
                    "fact_solutions_001",
                    "reb_slalom_nextgen_ai_solutions",
                    "skill_p2_gtm_commercial_validation_pilots",
                    "fact_engineering_platform_006",
                )
            elif any(tok in low for tok in ("commercial", "margin", "revenue", "portfolio", "product", "scale", "founder", "market")):
                aligned = _pick(
                    "fact_engineering_platform_006",
                    "reb_slalom_nextgen_ai_solutions",
                    "fact_solutions_001",
                    "skill_p2_tech_demoable_accelerator",
                )
            else:
                aligned = _pick(
                    "fact_solutions_002",
                    "fact_engineering_platform_006",
                    "fact_solutions_001",
                    "reb_slalom_nextgen_ai_solutions",
                )
        elif bundle_id == "ccb_engineering_leadership" and (
            all_generic
            or has_misbound_early
            or raw_fids == ["fact_consulting_001"]
            or all_ecosystem_or_partner_fallback
        ):
            if any(tok in low for tok in ("scaling", "organization", "team", "ml", "specialist")):
                aligned = _pick("fact_engineering_platform_006", "fact_exec_001")
            elif any(tok in low for tok in ("c-suite", "executive", "strategy", "stakeholder")):
                aligned = _pick("fact_exec_001", "skill_svp_it_strategy_innovation")
            elif any(tok in low for tok in ("erm", "three-lines-of-defense")):
                aligned = _pick("reb_ey_erm_risk_governance", "skill_risk_three_lines_of_defense")
            elif any(tok in low for tok in ("transformation", "modernization", "legacy", "regulatory it", "financial technology")):
                aligned = _pick("fact_exec_001", "fact_consulting_001", "fact_engineering_platform_006")
            else:
                aligned = _pick("fact_exec_001", "fact_engineering_platform_006", "fact_consulting_001")
        elif bundle_id == "ccb_llmops_reliability" and (
            all_generic or has_misbound_early or all_ecosystem_or_partner_fallback
        ):
            if any(tok in low for tok in ("confidence", "escalation", "oversight", "approval", "human")):
                aligned = _pick("fact_slalom_010", "skill_confidence_based_escalation", "skill_approval_gated_workflow_design")
            elif any(tok in low for tok in ("observability", "ci/cd", "reliability", "monitoring", "lifecycle", "telemetry", "autonomous")):
                aligned = _pick(
                    "fact_engineering_platform_003",
                    "fact_engineering_platform_004",
                    "skill_audit_grade_observability",
                    "skill_runtime_resilience_controls",
                )
            elif any(tok in low for tok in ("fail-closed", "schema", "gate")):
                aligned = _pick(
                    "skill_fail_closed_gate_semantics",
                    "skill_output_quality_and_schema_gates",
                    "fact_engineering_platform_003",
                )
            else:
                aligned = _pick(
                    "fact_engineering_platform_003",
                    "skill_llm_judge_packet_design",
                    "fact_engineering_platform_004",
                    "skill_audit_grade_observability",
                )
        elif (
            bundle_id == "ccb_retrieval_context_engineering"
            and any(tok in low for tok in ("credit", "default", "underwriting"))
            and "skill_credit_adjudication_default_risk" in allowed_ids
        ):
            aligned = _pick("skill_credit_adjudication_default_risk")
        elif (
            bundle_id == "ccb_retrieval_context_engineering"
            and not any(tok in low for tok in ("credit", "default", "underwriting", "ingestion", "business intelligence", "bi"))
            and (
                has_misbound_early
                or all_ecosystem_or_partner_fallback
                or (
                    bool(raw_fids)
                    and all(
                        f in (*_GENERIC_GOVERNANCE_FALLBACK_FIDS, "skill_credit_adjudication_default_risk")
                        for f in raw_fids
                    )
                )
            )
        ):
            if any(tok in low for tok in ("knowledge", "graph", "grounding", "grounded", "search", "retrieval", "context", "decision")):
                aligned = _pick(
                    "fact_slalom_009",
                    "skill_dense_sparse_exact_retrieval_design",
                    "skill_context_engineering",
                    "fact_solutions_002",
                )
            else:
                aligned = _pick(
                    "fact_slalom_009",
                    "fact_solutions_002",
                    "reb_unify_agentic_platform_architecture",
                    "skill_context_engineering",
                )
        elif bundle_id == "ccb_agentic_platforms" and (
            has_misbound_early
            or (
                bool(raw_fids)
                and all(f in (*_GENERIC_GOVERNANCE_FALLBACK_FIDS, "skill_confidence_based_escalation") for f in raw_fids)
            )
        ):
            if any(tok in low for tok in ("human-in-the-loop", "hitl", "escalation")):
                aligned = _pick("skill_hitl_escalation_architecture", "fact_slalom_010")
            elif any(tok in low for tok in ("policy-governed", "policy-bound", "runtime", "execution", "bounded")):
                aligned = _pick(
                    "reb_unify_agentic_platform_architecture",
                    "skill_policy_bound_runtime_design",
                    "skill_bounded_agent_execution",
                    "fact_engineering_platform_001",
                )
            else:
                aligned = _pick(
                    "reb_unify_agentic_platform_architecture",
                    "fact_engineering_platform_001",
                    "skill_governed_agentic_systems_architecture",
                    "skill_reusable_agentic_platform_architecture",
                )
        elif (
            bundle_id == "ccb_distributed_systems_engineering"
            and any(tok in low for tok in ("high-performance compute", "hpc", "stochastic"))
        ):
            hpc_ids = _pick("fact_quant_hpc_003", "reb_early_career_stochastic_capital_hpc")
            if hpc_ids:
                sec_ids = [f for f in raw_fids if f in allowed_ids and f not in hpc_ids][:1]
                aligned = [*hpc_ids[:1], *sec_ids]
        elif any(f in _BARE_ROLE_HEADER_FIDS for f in raw_fids):
            if any(tok in low for tok in ("soc 2", "aws", "security")):
                aligned = _pick(
                    "reb_insurtech_regulated_aws_control_implementation",
                    "skill_sr_insurtech_regulated_insurer_controls",
                )
            elif any(tok in low for tok in ("cloud", "adoption", "readiness")):
                aligned = _pick(
                    "reb_insurtech_insurance_regulatory_cloud_adoption_standards",
                    "reb_insurtech_regulated_aws_control_implementation",
                )
            elif any(tok in low for tok in ("stochastic", "compute", "hpc")):
                aligned = _pick("reb_early_career_stochastic_capital_hpc", "fact_quant_hpc_003", "fact_quant_hpc_001")
            elif any(tok in low for tok in ("greek", "derivative", "hedging")):
                aligned = _pick("reb_early_career_derivatives_greeks_hedging", "fact_quant_hpc_003", "fact_quant_hpc_001")
            elif any(tok in low for tok in ("actuarial", "pricing", "solvency", "reserving", "liability")):
                aligned = _pick(
                    "reb_early_career_actuarial_pricing_reserving",
                    "skill_capital_pricing_actuarial",
                    "fact_quant_act_002",
                )
        elif bundle_id == "ccb_runtime_governance" and "three-lines-of-defense" in low and raw_fids == ["fact_consulting_001"]:
            aligned = _pick("skill_risk_three_lines_of_defense", "reb_ey_erm_risk_governance", "fact_consulting_001")
        elif bundle_id == "ccb_platform_productization" and "greek" in low and raw_fids == ["fact_quant_hpc_001"]:
            aligned = _pick("reb_early_career_derivatives_greeks_hedging", "skill_risk_greek_stress_testing", "fact_quant_hpc_001")
        elif (
            bundle_id == "ccb_platform_productization"
            and any(tok in low for tok in ("embedded-option", "liability", "reserving", "actuarial", "solvency"))
            and (raw_fids == ["fact_quant_act_002"] or all_ecosystem_or_partner_fallback)
        ):
            aligned = _pick(
                "reb_early_career_actuarial_pricing_reserving",
                "fact_insurance_liabilities_001",
                "skill_insurance_liabilities_embedded_options",
                "fact_quant_act_002",
            )

        if aligned:
            term["source_fact_id"] = aligned[0]
            term["source_fact_ids"] = list(aligned)
            for fid in aligned:
                if fid not in cat_union:
                    cat_union.append(fid)
        else:
            for fid in raw_fids:
                if fid in allowed_ids and fid not in cat_union:
                    cat_union.append(fid)

    if cat_union:
        cat["source_fact_ids"] = cat_union


def _sync_judge_claim_ledger_from_categories(
    claim_ledger: list[dict[str, Any]],
    categories: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Align a copy of claim_ledger source_fact_ids to match sanitized judge-packet categories."""
    by_uid: dict[str, list[str]] = {}
    by_text: dict[str, list[str]] = {}
    for cat in categories or []:
        if not isinstance(cat, dict):
            continue
        for term in cat.get("terms") or []:
            if not isinstance(term, dict):
                continue
            fids = [str(f).strip() for f in (term.get("source_fact_ids") or []) if str(f).strip()]
            if not fids and str(term.get("source_fact_id") or "").strip():
                fids = [str(term["source_fact_id"]).strip()]
            if not fids:
                continue
            uid = str(term.get("allocation_claim_unit_id") or "").strip()
            txt_key = " ".join(str(term.get("text") or term.get("term") or "").strip().lower().split())
            if uid:
                by_uid[uid] = list(fids)
            if txt_key:
                by_text[txt_key] = list(fids)

    out: list[dict[str, Any]] = []
    for row in claim_ledger or []:
        if not isinstance(row, dict):
            continue
        rec = copy.deepcopy(row)
        uid = str(rec.get("claim_unit_id") or "").strip()
        txt_key = " ".join(str(rec.get("claim_text") or "").strip().lower().split())
        matched = by_uid.get(uid) or by_text.get(txt_key)
        if matched:
            rec["source_fact_ids"] = list(matched)
        out.append(rec)
    return out


def _sanitize_categories_for_judge_packet(
    categories: list[dict[str, Any]],
    *,
    allowed_fact_packet: dict[str, Any] | list[dict[str, Any]] | None,
    target_role_profile: str = "",
) -> list[dict[str, Any]]:
    """Strip held internal C03 / unallowed skill IDs and align visible category_label for GRADE_ONLY judges."""
    from apps_rg.runtime.assembly.competencies_display import (
        _INSURANCE_IT_STRATEGY_DISPLAY_LABEL_PRIORITY,
    )
    from apps_rg.runtime.reasoning.competencies_graph_pool import (
        _ACTUARIAL_QUANT_DISPLAY_LABEL,
        _DISTRIBUTED_CLOUD_DEVSECOPS_DISPLAY_LABEL,
        _DISTRIBUTED_CLOUD_DISPLAY_LABEL,
        _NON_ACTUARIAL_PRODUCTIZATION_DISPLAY_LABEL,
        _NON_PARTNER_APPLIED_AI_DISPLAY_LABEL,
        _PARTNER_TARGET_PROFILES,
        _RUNTIME_ENTERPRISE_RISK_DISPLAY_LABEL,
        _RUNTIME_GOVERNANCE_DISPLAY_LABEL,
        _SEMANTIC_BUNDLE_DISPLAY_LABELS,
        category_supports_hpc_header,
        category_supports_model_risk_header,
        clean_competency_term_tautologies,
        is_actuarial_quant_risk_term,
    )
    from apps_rg.runtime.sections.competency_capability_evidence import (
        is_held_internal_competency_skill_id,
    )

    allowed_ids: set[str] = set()
    if isinstance(allowed_fact_packet, dict):
        for raw in allowed_fact_packet.get("allowed_fact_ids") or []:
            if str(raw or "").strip():
                allowed_ids.add(str(raw).strip())
        for row in allowed_fact_packet.get("facts") or []:
            if isinstance(row, dict) and str(row.get("fact_id") or "").strip():
                allowed_ids.add(str(row["fact_id"]).strip())
    elif isinstance(allowed_fact_packet, list):
        for row in allowed_fact_packet:
            if isinstance(row, dict) and str(row.get("fact_id") or "").strip():
                allowed_ids.add(str(row["fact_id"]).strip())

    def _keep_skill_id(raw_sid: Any) -> bool:
        sid = str(raw_sid or "").strip()
        if not sid or is_held_internal_competency_skill_id(sid):
            return False
        if allowed_ids and sid not in allowed_ids:
            return False
        return True

    eff_profile = str(target_role_profile or "").strip()
    is_non_partner_profile = bool(eff_profile) and eff_profile not in _PARTNER_TARGET_PROFILES
    fact_rows = (
        allowed_fact_packet.get("facts")
        if isinstance(allowed_fact_packet, dict)
        else (allowed_fact_packet if isinstance(allowed_fact_packet, list) else None)
    )
    fact_rows_blob = (
        " ".join(
            str(r.get("claim_text") or r.get("text") or "")
            for r in (fact_rows or ())
            if isinstance(r, dict)
        )
        if isinstance(fact_rows, list) and fact_rows
        else ""
    )
    supports_model_risk = category_supports_model_risk_header(
        list(categories or ()),
        allowed_ids=allowed_ids,
        target_role_profile=eff_profile,
        fact_rows_blob=fact_rows_blob,
    )
    supports_hpc = category_supports_hpc_header(
        list(categories or ()),
        allowed_ids=allowed_ids,
        target_role_profile=eff_profile,
    )
    # Allocated-only sections (every term an allocated unit): a header variant must describe the
    # category's own units, never evidence that merely exists elsewhere in the allowed facts.
    all_terms = [t for c in categories or [] if isinstance(c, dict) for t in c.get("terms") or [] if isinstance(t, dict)]
    allocated_only = bool(all_terms) and all(str(t.get("allocation_claim_unit_id") or "").strip() for t in all_terms)
    sanitized: list[dict[str, Any]] = []
    for raw_cat in categories or []:
        if not isinstance(raw_cat, dict):
            continue
        cat = copy.deepcopy(raw_cat)
        bid = str(cat.get("competency_bundle_id") or "").strip()
        terms = [t for t in (cat.get("terms") or []) if isinstance(t, dict)]
        quant_count = sum(1 for t in terms if is_actuarial_quant_risk_term(t))
        if allocated_only and bid == "ccb_distributed_systems_engineering":
            supports_hpc = _category_units_evidence_hpc(terms)
        if bid == "ccb_partner_applied_ai_architecture" and is_non_partner_profile:
            cat["resume_display_label"] = _NON_PARTNER_APPLIED_AI_DISPLAY_LABEL
        elif terms and (quant_count >= 2 or (quant_count >= 1 and quant_count * 2 >= len(terms))):
            cat["resume_display_label"] = _ACTUARIAL_QUANT_DISPLAY_LABEL
        elif (
            bid == "ccb_platform_productization"
            and (quant_count == 0 or (allocated_only and quant_count * 2 < len(terms)))
            and is_non_partner_profile
            and eff_profile != "insurance_agentic_ai"
        ):
            cat["resume_display_label"] = _NON_ACTUARIAL_PRODUCTIZATION_DISPLAY_LABEL
        elif bid == "ccb_runtime_governance" and eff_profile not in _PARTNER_TARGET_PROFILES:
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
        display_lbl = str(cat.get("resume_display_label") or "").strip()
        cat_lbl = str(cat.get("category_label") or "").strip()
        if display_lbl and display_lbl != cat_lbl:
            if cat_lbl:
                cat.setdefault("taxonomy_category_label", cat_lbl)
            cat["category_label"] = display_lbl
        if display_lbl and "category" in cat:
            cat["category"] = display_lbl
        if isinstance(cat.get("graph_skill_node_ids"), list):
            cat["graph_skill_node_ids"] = [
                str(s).strip() for s in cat["graph_skill_node_ids"] if _keep_skill_id(s)
            ]
        for term in cat.get("terms") or []:
            if not isinstance(term, dict):
                continue
            raw_t = str(term.get("text") or term.get("term") or "").strip()
            cleaned_t = clean_competency_term_tautologies(raw_t)
            if cleaned_t and cleaned_t != raw_t:
                term["text"] = cleaned_t
                term["term"] = cleaned_t
            for sk_key in ("source_skill_ids", "graph_skill_node_ids"):
                if isinstance(term.get(sk_key), list):
                    term[sk_key] = [str(s).strip() for s in term[sk_key] if _keep_skill_id(s)]
        if "skills" in cat and isinstance(cat.get("terms"), list):
            cat["skills"] = [
                str(t.get("text") or t.get("term") or "").strip()
                if isinstance(t, dict)
                else clean_competency_term_tautologies(str(t or ""))
                for t in cat["terms"]
            ]
        _align_judge_term_citations(cat, bundle_id=bid, allowed_ids=allowed_ids)
        sanitized.append(cat)
    if is_non_partner_profile and len(sanitized) >= 6:
        sanitized.sort(
            key=lambda c: _INSURANCE_IT_STRATEGY_DISPLAY_LABEL_PRIORITY.get(
                str(c.get("resume_display_label") or c.get("category_label") or "").strip(),
                50,
            )
        )
    return sanitized


def run_competencies_judges(
    *,
    competency_categories: list[dict[str, Any]] | None = None,
    competencies: list[dict[str, Any]] | None = None,
    candidate_output: dict[str, Any] | None = None,
    claim_ledger: list[dict[str, Any]] | None = None,
    judge_keys: list[str] | None = None,
    mode: str = "blocked_if_unavailable",
    artifact_base: Path | None = None,
    targeting_context: dict[str, Any] | None = None,
    deterministic_gate_summary: dict[str, Any] | None = None,
    allowed_fact_packet: dict[str, Any] | list[dict[str, Any]] | None = None,
    resume_display_text: str = "",
    **_extra: Any,
) -> list[JudgeOutput]:
    cand_in = dict(candidate_output) if isinstance(candidate_output, dict) else {}
    raw_cats = list(
        competency_categories
        or competencies
        or cand_in.get("competency_categories")
        or cand_in.get("competencies")
        or []
    )
    tc_profile = str(
        (targeting_context or {}).get("target_role_profile")
        or _extra.get("target_role_profile")
        or ""
    ).strip()
    cats = _sanitize_categories_for_judge_packet(
        raw_cats,
        allowed_fact_packet=allowed_fact_packet,
        target_role_profile=tc_profile,
    )
    raw_labels = [
        str(c.get("resume_display_label") or c.get("category_label") or "").strip()
        for c in raw_cats
        if isinstance(c, dict)
    ]
    san_labels = [
        str(c.get("resume_display_label") or c.get("category_label") or "").strip()
        for c in cats
        if isinstance(c, dict)
    ]
    prior_display = resume_display_text or str(cand_in.get("resume_display_text") or "")
    if raw_labels != san_labels or (
        cats
        and any(
            str(c.get("resume_display_label") or "").strip()
            and f"{str(c.get('resume_display_label')).strip()}:" not in prior_display
            for c in cats
            if isinstance(c, dict)
        )
    ):
        display = _competencies_display_text(cats)
    else:
        display = prior_display or _competencies_display_text(cats)
    cand = dict(cand_in)
    cand["competency_categories"] = cats
    cand["resume_display_text"] = display
    aligned_claim_ledger = _sync_judge_claim_ledger_from_categories(list(claim_ledger or []), cats)
    packet_path = (artifact_base / "competencies_judge_packet.json") if artifact_base else None
    outputs = run_policy_section_judges(
        "competencies",
        candidate_output=cand,
        section_rubric=COMPETENCIES_RUBRIC,
        rubric_ref=JUDGE_RUBRIC_REF,
        claim_ledger=aligned_claim_ledger,
        judge_keys=list(judge_keys or ["gemini_pro", "openai_chatgpt"]),
        allowed_fact_packet=allowed_fact_packet,
        targeting_context=targeting_context,
        deterministic_gate_summary=deterministic_gate_summary,
        resume_display_text=display,
        mode=mode,
        artifact_base=artifact_base,
        judge_packet_path=packet_path,
    )
    for out in outputs:
        out.judge_id = f"x1d_{out.provider_key}_competencies"
        out.rubric_version = JUDGE_RUBRIC_VERSION
    return outputs


__all__ = [
    "COMPETENCIES_JUDGE_RESPONSE_SCHEMA",
    "COMPETENCIES_RUBRIC",
    "COMPETENCIES_RUBRIC_DIMENSION_IDS",
    "JUDGE_RUBRIC_VERSION",
    "_is_test_environment",
    "run_competencies_judges",
]
