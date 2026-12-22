"""Competencies: build PromptAssemblyInput from runtime payload + competency_selector_v2.pa_slots (W5).

Loads slot bodies from ``competency_selector_v2.pa_slots.yaml`` (PA-only extract) and compiles via
``section_prompt_adapter``. Narrative SSOT remains ``competency_selector_v2.yaml`` on disk for humans/registry;

**Proof facts** live in **C0 only** (single canonical employment block). JD/title/company/briefing are
non-proof in ``c0_jd_requirements``. Companion lanes are **U-tier only** via ``companion_u_tier``.

Runtime compile failures propagate (no silent inline fallback).

W11-M4B SSOT: apps_rg.runtime.sections.competencies_pa."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import yaml

from apps_rg.prompt_assembly.contracts import EvidenceSource, PromptAssemblyInput
from apps_rg.prompt_assembly.e0_examples import resolve_e0_for_section
from apps_rg.runtime.bindings.section_prompt_adapter import SectionCompiledPrompt, compile_section_prompt
from apps_rg.runtime.contracts.prompt_validator_vocab_ssot import (
    COMPETENCIES_CATEGORY_COUNT_MAX,
    COMPETENCIES_CATEGORY_COUNT_MIN,
    COMPETENCIES_FORBIDDEN_CREDENTIAL_TOKENS,
    COMPETENCIES_TERM_MAX_WORDS,
    COMPETENCIES_TERMS_PER_CATEGORY_MIN,
    competencies_shape_rule,
    competencies_term_word_rule,
    sanitize_allocated_skill_concept_hint,
)
from apps_rg.runtime.dispatch.input_authority_prompt_block import finalize_section_compiled_with_proof_pool


def _repo_root() -> Path:
    here = Path(__file__).resolve()
    for parent in [here.parent, *here.parents]:
        if (
            parent
            / "apps_rg"
            / "prompt_assembly"
            / "templates"
            / "competency_selector_v2.pa_slots.yaml"
        ).is_file():
            return parent
    raise FileNotFoundError(
        "Cannot resolve repo root from competencies_pa.py (competency_selector_v2.pa_slots.yaml not found)"
    )


_REPO_ROOT = _repo_root()
_TEMPLATE_PATH = (
    _REPO_ROOT
    / "apps_rg"
    / "prompt_assembly"
    / "templates"
    / "competency_selector_v2.pa_slots.yaml"
)

COMPETENCIES_OUTPUT_SCHEMA: dict[str, Any] = {
        "type": "object",
        "required": [
            "categories",
            "selected_fact_plan",
            "claim_ledger",
            "jd_alignment",
            "excluded_jd_skills",
            "removed_or_rewritten_terms",
            "gap_notes",
            "change_log",
            "self_check",
        ],
        "properties": {
            "categories": {
                "type": "array",
                "minItems": 8,
                "maxItems": 8,
                "description": (
                    "Executive capability categories: category_id, category_label, "
                    "terms[{text, source_fact_id, source_fact_ids, optional source_skill_ids, support_class}]"
                ),
            },
            "competencies": {
                "type": "array",
                "description": "Legacy mirror of categories[] for transitional consumers",
            },
            "selected_fact_plan": {"type": "object"},
            "claim_ledger": {"type": "array"},
            "jd_alignment": {"type": "object"},
            "excluded_jd_skills": {"type": "array"},
            "removed_or_rewritten_terms": {"type": "array"},
            "gap_notes": {"type": "array"},
            "change_log": {"type": "array"},
            "self_check": {"type": "object"},
        },
        "definitions": {
            "competency_term": {
                "type": "object",
                "required": ["text", "source_fact_id", "source_fact_ids"],
                "properties": {
                    "text": {"type": "string"},
                    "source_fact_id": {"type": "string"},
                    "source_fact_ids": {
                        "type": "array",
                        "minItems": 1,
                        "items": {"type": "string"},
                        "description": "Non-empty ids from ALLOWED_SOURCE_FACT_IDS backing the term (primary must be listed)",
                    },
                    "jd_signal_ids": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "Optional JD phrases used only for ranking; not proof",
                    },
                },
            }
        },
}

_COMPETENCIES_OUTPUT_SCHEMA_JSON = json.dumps(COMPETENCIES_OUTPUT_SCHEMA, sort_keys=True)


def load_competencies_template_slots() -> dict[str, str]:
    raw = yaml.safe_load(_TEMPLATE_PATH.read_text(encoding="utf-8"))
    bodies = raw.get("slot_bodies") or {}
    return {str(k): str(v) for k, v in bodies.items() if isinstance(v, str)}


def build_competencies_assembly_input(
    runtime_payload: dict[str, Any],
    fact_lines: str,
    *,
    request_id: str,
    run_id: str,
    trace_root: str,
) -> PromptAssemblyInput:
    from apps_rg.fact_inventory.augmented_skills_graph import build_verified_skill_inventory_projection

    from apps_rg.runtime.spine.c0_fec_compose import resolve_pa_proof_authority_for_compile

    slots = load_competencies_template_slots()
    plan = runtime_payload.get("selected_fact_plan") or {}
    pp_meta, _fec = resolve_pa_proof_authority_for_compile(runtime_payload)
    allowed_raw = runtime_payload.get("allowed_fact_ids") or []
    allowed_set = {str(x) for x in allowed_raw} if isinstance(allowed_raw, (list, tuple)) else set()
    skill_projection_block = ""
    if pp_meta.get("augmented_skills_graph_present") or pp_meta.get("skills_authority_status") == "PASS":
        try:
            proj = build_verified_skill_inventory_projection(
                section_id="competencies",  # guardian: allow-default-fallback -- P2 burndown: fail-soft optional boundary
                allowed_fact_ids=allowed_set,
            )
            skill_projection_block = (
                "\nVERIFIED_SKILL_INVENTORY_PROJECTION (graph-authoritative; not base-resume facts.skills):\n"
                + json.dumps(proj.get("verified_skill_inventory_projection") or {}, ensure_ascii=False)[:4500]
                + "\nprojection_from_graph=true; source_authority=augmented_skills_graph\n"
            )
        except (OSError, ValueError, TypeError, json.JSONDecodeError):  # guardian: allow-default-fallback -- P2 burndown: fail-soft optional boundary
            skill_projection_block = (
                "\nVERIFIED_SKILL_INVENTORY_PROJECTION: BLOCKED — augmented skills graph unavailable\n"
            )
    stub = json.dumps(
        {
            "section_id": plan.get("section_id") or "competencies",
            "selection_method": plan.get("selection_method") or "canonical_base_resume_employment_bullets",
            "required_fact_ids": plan.get("required_fact_ids") or [],
        },
        separators=(",", ":"),
        ensure_ascii=False,
    )

    t_title = str(runtime_payload.get("target_title") or "")
    t_company = str(runtime_payload.get("target_company") or "")
    jd = str(runtime_payload.get("jd_text") or "")
    briefing = str(runtime_payload.get("briefing") or "")

    allowed_list = sorted(allowed_set)
    allowed_block = ""
    if allowed_list:
        allowed_block = (
            "\nALLOWED_SOURCE_FACT_IDS (every emitted competency term MUST cite one of these ids):\n"
            + ", ".join(sorted(allowed_list))
        )

    from apps_rg.runtime.sections.competency_capability_evidence import (
        attach_competency_bundles_to_proof_pool_metadata,
        format_competency_capability_evidence_pack,
    )

    def _competencies_plan_has_selection(plan: Any) -> bool:
        if not isinstance(plan, dict) or not plan:
            return False
        families = [
            str(x).strip()
            for x in (plan.get("selected_competency_families") or [])
            if str(x).strip()
        ]
        skills = [str(x).strip() for x in (plan.get("selected_skill_ids") or []) if str(x).strip()]
        return bool(families or skills)

    prompt_runtime_payload = runtime_payload
    selected_graph_plan = pp_meta.get("selected_graph_evidence_plan")
    if not _competencies_plan_has_selection(selected_graph_plan):
        selected_graph_plan = runtime_payload.get("selected_graph_evidence_plan")
    if not _competencies_plan_has_selection(selected_graph_plan):
        non_product_schema_fixture = (
            not bool(runtime_payload.get("product_visible", True))
            and str(plan.get("selection_method") or "").strip()
            == "canonical_base_resume_employment_bullets"
        )
        if non_product_schema_fixture:
            selected_graph_plan = {
                "section_id": "competencies",
                "selected_competency_families": ["schema_alignment_fixture"],
                "selected_skill_ids": [],
                "selection_method": "non_product_schema_alignment_fixture",
            }
        else:
            raise ValueError(
                "competencies: canonical selected_graph_evidence_plan missing; "
                "prompt assembly must not reselect graph evidence"
            )
    if not _competencies_plan_has_selection(selected_graph_plan):
        raise ValueError(
            "competencies: canonical selected_graph_evidence_plan missing; "
            "prompt assembly must not reselect graph evidence"
        )
    if not pp_meta.get("competency_capability_bundle_consumption"):
        if bool(runtime_payload.get("product_visible", True)):
            raise ValueError(
                "competencies: proof_pool_metadata missing competency_capability_bundle_consumption; graph packet is mandatory"
            )
        proof_pool_metadata = dict(pp_meta)
        proof_pool_metadata["selected_graph_evidence_plan"] = selected_graph_plan
        proof_pool_metadata = attach_competency_bundles_to_proof_pool_metadata(
            proof_pool_metadata,
            section_id="competencies",
            repo_root=_REPO_ROOT,
        )
        prompt_runtime_payload = dict(runtime_payload)
        prompt_runtime_payload["proof_pool_metadata"] = proof_pool_metadata
    else:
        proof_pool_metadata = dict(pp_meta)
        proof_pool_metadata["selected_graph_evidence_plan"] = selected_graph_plan
        prompt_runtime_payload = dict(runtime_payload)
        prompt_runtime_payload["proof_pool_metadata"] = proof_pool_metadata
        prompt_runtime_payload["selected_graph_evidence_plan"] = selected_graph_plan

    competency_bundle_block = (
        "\n\n"
        + format_competency_capability_evidence_pack(prompt_runtime_payload, section_id="competencies")
        + "\n"
    )
    alloc_rows = list((selected_graph_plan or {}).get("allocation_assignments") or []) if isinstance(selected_graph_plan, dict) else []
    target_role_profile = str(
        (selected_graph_plan.get("target_role_profile") if isinstance(selected_graph_plan, dict) else "")
        or (plan.get("target_role_profile") if isinstance(plan, dict) else "")
        or (pp_meta.get("target_role_profile") if isinstance(pp_meta, dict) else "")
        or ""
    ).strip()
    is_non_partner_profile = bool(target_role_profile) and target_role_profile != "ai_partnerships_gtm"
    alloc_block = ""
    # Allocated-only mode: every visible term is a bundle-bound allocation unit.
    allocated_only_mode = any(
        str(r.get("competency_bundle_id") or "").strip() for r in alloc_rows if isinstance(r, dict)
    )
    has_actuarial_evidence = any(
        any(tok in str(fid).lower() for tok in ("early_career", "actuar", "greek", "solvency", "deriv"))
        for fid in (runtime_payload.get("allowed_fact_ids") or ())
    )
    if alloc_rows:
        from apps_rg.runtime.sections.competency_term_slots import (
            allocated_competency_term_table,
            competency_unit_skill_wording,
        )
        from apps_rg.runtime.reasoning.competencies_graph_pool import (
            allocated_required_competency_bundle_by_family,
            category_units_evidence_model_risk,
            is_actuarial_quant_risk_term,
            is_forbidden_partner_root_id,
        )

        # Allocated-only mode asks for the categories the allocation fills (ALLOCATED_TERM_TABLE): the
        # seniority layout may drop a category whose term floor its pool cannot reach.
        required_bundle_map = allocated_required_competency_bundle_by_family(
            selected_graph_plan if isinstance(selected_graph_plan, dict) else {"target_role_profile": target_role_profile}
        )
        n_required = len(required_bundle_map)
        partner_bundle_required = "ccb_partner_applied_ai_architecture" in required_bundle_map.values()

        has_actuarial_alloc = has_actuarial_evidence or any(
            is_actuarial_quant_risk_term(
                {"text": sanitize_allocated_skill_concept_hint(str(r.get("skill_id") or ""))},
                r,
            )
            for r in alloc_rows
            if isinstance(r, dict)
        )
        has_model_risk_evidence = any(
            str(fid).strip().lower() in {"fact_governance_005", "skill_risk_model_risk", "bul_ibm_002"}
            for fid in (runtime_payload.get("allowed_fact_ids") or ())
        )
        has_hpc_evidence = has_actuarial_alloc or any(
            str(fid).strip().lower().startswith(("exp_early_career_", "reb_early_career_", "fact_quant_hpc_"))
            or str(fid).strip().lower() == "bul_ibm_001"
            for fid in (runtime_payload.get("allowed_fact_ids") or ())
        )
        if allocated_only_mode:
            # Header variants follow the bundle's own allocated units, not evidence elsewhere.
            _prod_units = [r for r in alloc_rows if isinstance(r, dict) and r.get("competency_bundle_id") == "ccb_platform_productization"]
            _dist_units = [r for r in alloc_rows if isinstance(r, dict) and r.get("competency_bundle_id") == "ccb_distributed_systems_engineering"]
            _gov_units = [r for r in alloc_rows if isinstance(r, dict) and r.get("competency_bundle_id") == "ccb_runtime_governance"]
            # Same rule the post-generation label alignment applies to the governance category's terms.
            has_model_risk_evidence = category_units_evidence_model_risk(
                {
                    "text": competency_unit_skill_wording(r),
                    "source_fact_id": str(r.get("fact_id") or ""),
                    "source_skill_ids": [str(r.get("skill_id") or "")],
                }
                for r in _gov_units
            )
            has_actuarial_alloc = bool(_prod_units) and 2 * sum(
                1
                for r in _prod_units
                if is_actuarial_quant_risk_term({"text": sanitize_allocated_skill_concept_hint(str(r.get("skill_id") or ""))}, r)
            ) > len(_prod_units)
            has_hpc_evidence = any(
                str(r.get("fact_id") or "").startswith(("exp_early_career_", "reb_early_career_", "fact_quant_hpc_"))
                or "stochastic" in str(r.get("skill_id") or "")
                for r in _dist_units
            )
        gov_label_target = (
            "AI Governance, Model Risk & Compliance"
            if has_model_risk_evidence
            else "AI Governance, Enterprise Risk & Compliance"
        )
        cloud_label_target = (
            "Cloud Architecture, Streaming & High-Performance Compute"
            if has_hpc_evidence
            else "Cloud Architecture, Streaming & DevSecOps"
        )
        prod_label_clause = (
            'ccb_platform_productization="Actuarial, Quantitative & Risk Analytics";'
            if has_actuarial_alloc
            else 'ccb_platform_productization="Reusable AI Platforms & Workflow Automation" (reusable enterprise AI platform services, standardized lab-to-production AI delivery lifecycle, and automated regulatory compliance workflows from fact_engineering_platform_004 / fact_engineering_platform_006 / fact_solutions_002 — ZERO "Actuarial" label or actuarial claims when no actuarial facts are in ALLOWED_SOURCE_FACT_IDS, ZERO repeated "commercialization" wording here so it stays distinct from Commercial AI Delivery & Business Impact, and NEVER emit "Privacy-isolated local executive advisory copilots");'
        )
        required_bundles_csv = ", ".join(required_bundle_map.values())
        forbidden_cred_list = ", ".join(f"'{tok.capitalize()}'" for tok in COMPETENCIES_FORBIDDEN_CREDENTIAL_TOKENS[:-1]) + f", or '{COMPETENCIES_FORBIDDEN_CREDENTIAL_TOKENS[-1].capitalize()}'"
        non_partner_alloc_clause = (
            f' For enterprise AI leadership profiles, rebalance all {n_required} executive "resume_display_label" headers so only 1-2 focus on agentic platforms/governance while showcasing full CIO / Head-of-AI / CAIO breadth grounded strictly in allowed facts: '
            'ccb_agentic_platforms="Governed Agentic AI Platform Architecture", '
            f'ccb_runtime_governance="{gov_label_target}" (three-lines-of-defense enterprise risk accountability, auditable BCBS 239 risk-data aggregation, pre-egress privacy sanitization, and when present in ALLOWED_SOURCE_FACT_IDS confidence-calibrated human-in-the-loop escalation — NEVER claim "Model Risk" in header or terms unless fact_governance_005 or skill_risk_model_risk is in ALLOWED_SOURCE_FACT_IDS), '
            'ccb_llmops_reliability="AI Evaluation, Observability & Production Reliability" (audit-traceable AI provenance and automated rollback controls, production AI quality and release reliability, and automated AI evaluation gates citing ONLY IDs in ALLOWED_SOURCE_FACT_IDS — NEVER emit internal subsystem jargon like "Fail-closed write custody", "Fail-closed transactional integrity", "Verifiable receipt", "Artifact lineage chains", "Physical data integrity proofs", "Cryptographic provenance", "Atomic generational promotion", "Self-healing low-latency", or "Multimodal synthesis"), '
            'ccb_retrieval_context_engineering="Enterprise AI, Analytics & Knowledge Systems" (combine Credit adjudication and default risk analytics with Evidence-grounded AI decision workflows and ONE knowledge-graph grounding term — NEVER repeat "knowledge graph" twice in the same category), '
            + (
            'ccb_partner_applied_ai_architecture="Commercial AI Delivery & Business Impact" (value-modeled AI product lifecycle and ROI, enterprise modernization and stress-test ROI validation from fact_sales_accounts_002, reusable business-line AI adoption — ZERO literal "P&L", ZERO "Pre-sales", "pre-sales", "commercial pilots", "solution engineering", "CRM-harmonized", "revenue forecasting", "sales forecasting", "Quota-aligned", "quota", or "revenue operations", ZERO "Joint partner solution architecture and advisory", ZERO external vendor "licensing expansion", "hyperscaler alliance", "monetization", "co-sell", or "vendor licensing", ZERO "blueprint accelerators" or "reference blueprints", ZERO "executive buyers" or "demoable platform accelerators"), '
            if partner_bundle_required
            else ""
            )
            + f'ccb_distributed_systems_engineering="{cloud_label_target}" (ALWAYS include Real-time streaming risk-scoring pipelines from fact_data_analytics_003 when in ALLOWED_SOURCE_FACT_IDS, Hybrid-cloud DevSecOps and automated release security from reb_ibm_devsecops_release_resilience, and Legacy-system dependency mapping and modernization from fact_engineering_platform_002 — NEVER repeat "hybrid-cloud" twice in the same category, NEVER emit internal linter jargon like "Pre-merge semantic boundary drift detection", "boundary checks", "write-custody gateway", or "subgraph caching", and NEVER claim "High-Performance Compute" in the header unless fact_quant_hpc_* or exp_early_career_* is in ALLOWED_SOURCE_FACT_IDS), '
            'ccb_engineering_leadership="Executive AI & Engineering Leadership" (enterprise AI operating model and governance leadership, large-scale regulatory IT transformation leadership from fact_consulting_001, distributed team leadership and talent development when supported by ALLOWED_SOURCE_FACT_IDS, and when fact_engineering_platform_006 is in ALLOWED_SOURCE_FACT_IDS scaling ML and AI engineering organizations — NEVER emit "copilot deployment", "advisory copilot", "live acoustic", "executive workshops", "Executive architecture workshops", "client portfolio stewardship", "regulatory metadata standards" overlapping BCBS 239, cloud-infrastructure strategy such as "Public-versus-private cloud strategy" or "cloud strategy", or insurer security/standards readiness such as "Insurer security and standards readiness" here; route cloud strategy to ccb_distributed_systems_engineering and security/standards controls to ccb_runtime_governance; ZERO "across regulated lines", ZERO "board-level" or "board technology vision" unless literally in C0 facts), '
            f"{prod_label_clause}"
            if is_non_partner_profile
            else ""
        )
        alloc_lines = [
            f"\nMANDATORY_ALLOCATED_GRAPH_SKILLS (HARD X2 GATE x2_resume_graph_claim_binding — emit ALL {n_required} required competency_bundle_id categories [{required_bundles_csv}] and NEVER substitute optional bundles such as ccb_insurance_domain_erm or ccb_decision_intelligence_strategic_reasoning; place EVERY allocated skill row below inside one of those {n_required} required categories as a 3-{COMPETENCIES_TERM_MAX_WORDS} word plain-English executive capability noun phrase carrying the EXACT \"allocation_claim_unit_id\", \"source_skill_ids\", and \"source_fact_id\" shown below; EVERY term in EVERY category MUST cite ONLY a directly supporting source_fact_id/source_fact_ids from ALLOWED_SOURCE_FACT_IDS above; NEVER invent unverified infrastructure/data-architecture terms absent from C0 facts (such as lakehouse, data mesh, data fabric, or data warehouse) and NEVER emit literal 'MLOps', 'Production reliability lifecycle for machine learning', literal 'P&L', or 'across regulated lines' unless explicitly present in C0 facts; NEVER copy target-company operating vocabulary from JD or briefing (such as field adoption, agent distribution, or advisor copilot) unless explicitly grounded in candidate facts; NEVER write narrative episode descriptions ending in 'engagement', 'initiative', or 'project' — express insurer cloud adoption readiness cleanly as e.g. 'Cloud-native AWS modernization for regulated insurers' or 'Real-time ingestion and streaming underwriting analytics' under ccb_distributed_systems_engineering; NEVER use opaque internal pipeline, runtime, blueprint, or low-level indexing jargon such as 'direct durable writes', 'Bounded execution without direct durable writes', 'Bounded L2 execution', 'LLM judge rubric', 'relationship grounding for knowledge synthesis', 'blueprint accelerators', 'reference blueprints', 'Runtime Control Gates', 'indexing', 'search indexing', 'chunking', 'execution spines', 'authority-ordered prompt context assembly pipelines', 'dense-sparse retrieval with relationship-aware ranking', 'Hybrid semantic and lexical search indexing', 'evaluation packet design', 'exit control', 'exit enforcement', 'x1/x2/x3', or 'C03' (express bounded agentic controls in plain executive English such as 'Tool-sandboxed agent execution' or 'Governed agentic execution boundaries'); NEVER use certification/credential words like {forbidden_cred_list} in term text; NEVER emit generic table-stakes filler like 'stakeholder alignment across delivery teams'; NEVER place InsurTech (*insurtech*) or EY (*ey*, fact_consulting_001) allocated skills or source_fact_ids inside ccb_partner_applied_ai_architecture (route InsurTech/EY cloud adoption or security readiness to ccb_distributed_systems_engineering and ERM/risk governance to ccb_runtime_governance instead);{non_partner_alloc_clause} NEVER place actuarial, derivatives/Greek hedging, or statutory reserving/solvency terms inside ccb_llmops_reliability, ccb_agentic_platforms, ccb_retrieval_context_engineering, or ccb_partner_applied_ai_architecture — group all actuarial, derivatives/Greek hedging, embedded-option liability, and solvency skills together inside ccb_platform_productization with \"resume_display_label\": \"Actuarial, Quantitative & Risk Analytics\" (keeping HPC stochastic capital compute in ccb_distributed_systems_engineering and predictive ML / credit risk adjudication in ccb_retrieval_context_engineering); route BCBS 239, model-risk, operating governance, enterprise risk controls, and insurer security/standards readiness strictly to ccb_runtime_governance and route public-versus-private cloud strategy strictly to ccb_distributed_systems_engineering (NEVER ccb_engineering_leadership); keep ccb_engineering_leadership strictly on scaling ML/AI and data engineering organizations, enterprise AI operating models, C-suite technology strategy/advisory, and portfolio/operating-model delivery with ZERO cloud-infrastructure strategy ('public-versus-private cloud', 'cloud strategy'), ZERO insurer security/standards readiness ('insurer security', 'standards readiness', reb_insurtech_public_vs_private_cloud_strategy, reb_insurtech_insurance_regulatory_cloud_adoption_standards), ZERO 'model-risk' or 'governance' overlap with ccb_runtime_governance, and ZERO 'across regulated lines' (NEVER cite reb_early_career_credentials_quantitative_pedigree); and ensure NO non-stopword repeats >3 times across the entire section):"
        ]
        for arow in alloc_rows:
            if not isinstance(arow, dict):
                continue
            cuid = str(arow.get("claim_unit_id") or "").strip()
            skid = str(arow.get("skill_id") or "").strip()
            fid = str(arow.get("fact_id") or "").strip()
            rid = str(arow.get("root_id") or arow.get("role_episode_bundle_id") or "").strip()
            kw_hint = sanitize_allocated_skill_concept_hint(skid)
            if is_non_partner_profile:
                _non_partner_skill_hints = {
                    "skill_revops_sales_forecasting_frameworks": "enterprise modernization and stress-test ROI validation",
                    "skill_partner_presales_sa_support": "finance resource-cost dashboards and optimization",
                    "skill_receipt_and_artifact_chain_design": "audit-traceable AI provenance and automated rollback",
                    "skill_static_governance_drift_detection": "legacy-system dependency mapping and architecture governance",
                }
                kw_hint = _non_partner_skill_hints.get(skid, kw_hint)
            if cuid or skid:
                root_suffix = f', root_id="{rid}"' if rid else ""
                guard_tags: list[str] = []
                if any(is_forbidden_partner_root_id(tok) for tok in (fid, rid, skid)):
                    guard_tags.append(
                        "FORBIDDEN in ccb_partner_applied_ai_architecture — place in ccb_runtime_governance or ccb_distributed_systems_engineering"
                    )
                if is_actuarial_quant_risk_term({"text": kw_hint}, arow):
                    guard_tags.append(
                        "QUANTITATIVE/ACTUARIAL/DERIVATIVES DOMAIN — FORBIDDEN in ccb_llmops_reliability, ccb_agentic_platforms, ccb_retrieval_context_engineering, or ccb_partner_applied_ai_architecture; place in ccb_platform_productization with resume_display_label=\"Actuarial, Quantitative & Risk Analytics\""
                    )
                guard_suffix = f" [{' | '.join(guard_tags)}]" if guard_tags else ""
                alloc_lines.append(
                    f'- allocation_claim_unit_id="{cuid}", source_skill_ids=["{skid}"], source_fact_id="{fid}"{root_suffix} (capability concept: {kw_hint}){guard_suffix}'
                )
        if allocated_only_mode:
            from apps_rg.runtime.contracts.prompt_validator_vocab_ssot import DETAIL_OWNERSHIP_SLICE_KEY
            from apps_rg.runtime.reasoning.competencies_graph_pool import allocated_competency_category_headers
            from apps_rg.runtime.sections.competency_capability_evidence import (
                visible_graph_surface_taxonomy_for_bundle,
            )
            from apps_rg.runtime.validators.competencies_x2 import competencies_cited_evidence_text_by_id

            # The grounding gate scores terms against runtime_payload["proof_pool_metadata"] (its
            # decision ledger); the writer table shows evidence only where that same map holds it.
            # The allocation fixes placement, counts and headers, so the header line carries no
            # placement, count or label guidance of its own (ALLOCATED_TERM_TABLE states all three).
            alloc_lines = [
                _allocated_skills_header(forbidden_cred_list),
                allocated_competency_term_table(
                    alloc_rows,
                    list(required_bundle_map.values()),
                    evidence_text_by_id=competencies_cited_evidence_text_by_id(
                        runtime_payload.get("proof_pool_metadata")
                        if isinstance(runtime_payload.get("proof_pool_metadata"), dict)
                        else None
                    ),
                    detail_ownership=(selected_graph_plan or {}).get(DETAIL_OWNERSHIP_SLICE_KEY)
                    if isinstance(selected_graph_plan, dict)
                    else None,
                    category_labels={
                        bid: visible_graph_surface_taxonomy_for_bundle(bid)[1]
                        for bid in dict.fromkeys(
                            str(r.get("competency_bundle_id") or "").strip()
                            for r in alloc_rows
                            if isinstance(r, dict) and str(r.get("competency_bundle_id") or "").strip()
                        )
                    },
                    category_headers=allocated_competency_category_headers(
                        alloc_rows,
                        target_role_profile=target_role_profile,
                        allowed_fact_ids={str(x) for x in runtime_payload.get("allowed_fact_ids") or () if str(x).strip()},
                    ),
                ),
            ]
        if len(alloc_lines) > 1:
            alloc_block = "\n".join(alloc_lines) + "\n"

    c0_facts = (
        "CANONICAL_EMPLOYMENT_BULLETS (claim evidence — candidate_fact_ledger slice; NOT skills authority):\n"
        + fact_lines.strip()
        + allowed_block
        + skill_projection_block
        + competency_bundle_block
        + alloc_block
        + "\n\nSELECTED_FACT_PLAN_STUB (echo this shape in output only; do not paste facts[] array):\n"
        + stub
    )

    jd_block = (
        f"TARGET_TITLE (NOT PROOF): {t_title}\n"
        f"TARGET_COMPANY (NOT PROOF): {t_company}\n"
        f"JD_TEXT (ranking/targeting only — NOT PROOF): {jd}\n"
        f"BRIEFING (NOT PROOF): {briefing}\n"
        "Use the JD and briefing only to prioritize, label, order, and tune emphasis. "
        "Do not use the JD, briefing, title, company, or companion generated sections as proof "
        "for any emitted competency term."
    )

    if allocated_only_mode:
        u0 = _allocated_only_u0()
    else:
        u0 = _legacy_selection_u0(is_non_partner_profile)

    from apps_rg.runtime.reasoning.CareerThesisAlignmentAgent import format_career_thesis_u0_block
    thesis_block = format_career_thesis_u0_block(runtime_payload, section_id="competencies")
    if thesis_block:
        u0 = f"{u0}\n\n{thesis_block}\n"

    return PromptAssemblyInput(
        template_id="competency_selector_v2",
        request_id=request_id,
        run_id=run_id,
        trace_root=trace_root,
        s0_system_preamble=slots.get("S0", ""),
        d0_fences=slots.get("D0"),
        i0_instructions=slots.get("I0", ""),
        e0_examples=resolve_e0_for_section("competencies", slots.get("E0")),
        y0_style_preferences=slots.get("Y0"),
        c0_candidate_facts=EvidenceSource(
            source_type="candidate_facts",
            content=c0_facts,
            confidence=1.0,
            source_tag="candidate_facts",
        ),
        c0_jd_requirements=EvidenceSource(
            source_type="jd_requirements",
            content=jd_block,
            confidence=0.0,
            source_tag="jd_requirements",
        ),
        u0_user_task=u0,
        r0_response_schema=_COMPETENCIES_OUTPUT_SCHEMA_JSON,
        render_context={
            "target_title": t_title,
            "target_company": t_company,
            "section_id": "competencies",
        },
    )


def _competencies_taught_checks_rule() -> str:
    from apps_rg.runtime.judges.writer_taught_judge_checks import competencies_taught_checks_rule

    return competencies_taught_checks_rule()


def _allocated_skills_header(forbidden_cred_list: str) -> str:
    """The allocated-only MANDATORY_ALLOCATED_GRAPH_SKILLS line: binding and wording bans only."""
    return (
        "\nMANDATORY_ALLOCATED_GRAPH_SKILLS (HARD X2 GATE x2_resume_graph_claim_binding — the competencies section is "
        "exactly the allocation in ALLOCATED_TERM_TABLE below: every term carries its row's EXACT "
        "\"allocation_claim_unit_id\", \"source_skill_ids\" and \"source_fact_id\" and cites ONLY ids from "
        "ALLOWED_SOURCE_FACT_IDS above; NEVER use certification/credential words like "
        f"{forbidden_cred_list} in term text; NEVER emit generic table-stakes filler like 'stakeholder alignment "
        "across delivery teams'):"
    )


def _allocated_only_u0() -> str:
    """U0 for an allocated-only Skills section: the table fixes categories, counts and headers."""
    return (
        "MODE: Competencies allocated — phrase the allocated graph skills of ALLOCATED_TERM_TABLE as a "
        "target-aware executive capability index. Do NOT add, drop, move or regroup terms or categories; the "
        "allocation already selected and grouped them.\n"
        "Every emitted competency term must cite its row's ids from ALLOWED_SOURCE_FACT_IDS; source_skill_ids are "
        "the row's graph skill.\n\n"
        "DISPLAY PATTERN (resume-facing intent): Category Label: compact phrase, compact phrase, compact phrase\n"
        "Do NOT use full sentences, impact narratives, metrics, counts (team sizes, head counts, growth from one number to another), or accomplishment prose inside terms.\n"
        "NO HEADING ECHO: a term never restates its own category label. When a skill's wording shares most of its "
        "words with the label above it (an architecture skill under an architecture heading), phrase the term as what "
        "that skill adds beyond the label: the mechanism, control or scope its JUDGE_VISIBLE_EVIDENCE statements name.\n"
        f"{_competencies_taught_checks_rule()}\n\n"
        "Return RAW JSON only: first character {, last character }. No ``` fences.\n\n"
        "OUTPUT CONTRACT (top-level object):\n"
        f"- Skills shape: the shape ALLOCATED_TERM_TABLE states (each term one {competencies_term_word_rule()} "
        "executive capability noun phrase).\n"
        "- categories: one object per competency_bundle_id in ALLOCATED_TERM_TABLE, each with:\n"
        "  - competency_bundle_id: the table's bundle id\n"
        "  - category_label: the category_label ALLOCATED_TERM_TABLE shows for the bundle\n"
        "  - resume_display_label: the resume_display_label ALLOCATED_TERM_TABLE shows for the bundle (omit when none is shown)\n"
        "  - terms: exactly the bundle's table rows, each an object with keys \"text\" (compact phrase), "
        "\"allocation_claim_unit_id\", \"source_skill_ids\", \"source_fact_id\" and \"source_fact_ids\" "
        "(non-empty array including the primary), copied from the row\n"
        "  - source_fact_ids: non-empty array of the category's cited ids\n"
        "  - graph_skill_node_ids: the category's source_skill_ids\n"
        "  (Legacy read adapters may mirror categories[] to competencies[] after parse — do not emit competencies as the primary top-level key.)\n"
        "- selected_fact_plan: stub only {section_id, selection_method, required_fact_ids}\n"
        "- claim_ledger: one row per emitted term; claim_text non-empty; source_fact_ids [the term's primary id]\n"
        "- jd_alignment must include: targeting_only: true, jd_used_as_proof: false, "
        "briefing_used_as_proof: false, companion_context_used_as_proof: false\n"
        "- excluded_jd_skills, removed_or_rewritten_terms, gap_notes, change_log, self_check\n\n"
        "CORE RULES:\n"
        + _COMPETENCIES_CORE_RULES
        + _COMPETENCIES_CONTENT_LAWS
    )


_COMPETENCIES_CORE_RULES = (
    "- Certifications and credentials are RESERVED for the dedicated CERTIFICATIONS & CREDENTIALS section. "
    "Never emit category labels: Certifications, Credentials, Licenses, Accreditations, or Professional Certifications. "
    "Never relist credential titles as competency terms (e.g. AWS Certified Solutions Architect, FSA). "
    "Express AWS/Databricks as platform skills under Cloud and Data Platforms when needed.\n"
    "- Do not invent tools, platforms, certifications, industries, metrics, or employers.\n"
    "- Do not treat U-tier companion context as proof — tone/positioning only.\n"
    "- No em dash (U+2014). No bullet markers in terms. No inline [source:] tags.\n"
)

# Wording laws every Skills prompt states (no counts and no headers: those are the shape rule's and
# the header alignment's).
_COMPETENCIES_CONTENT_LAWS = (
    "ZERO UNVERIFIED ARCHITECTURE BUZZWORDS OR TARGET-BRIEFING LEAKAGE: NEVER emit infrastructure or data-architecture terms absent from ALLOWED_SOURCE_FACT_IDS / CANONICAL_EMPLOYMENT_BULLETS (such as 'lakehouse', 'data mesh', 'data fabric', 'data warehouse', literal 'MLOps', literal 'P&L', or 'across regulated lines'); NEVER copy target-company operating vocabulary from JD or briefing (such as 'field adoption', 'agent distribution', 'advisor copilot', 'field force') into candidate competency claims unless explicitly grounded in candidate evidence; and NEVER write narrative episode descriptions (never end a competency phrase with 'engagement', 'initiative', or 'project' — express exp_insurtech_001 cloud adoption cleanly as 'Cloud-native AWS modernization for regulated insurers' or 'Real-time ingestion and streaming underwriting analytics' in ccb_distributed_systems_engineering). "
    "Every term's source_fact_id MUST directly support that term's claim text. "
    "ZERO opaque internal pipeline, runtime, blueprint, or low-level indexing jargon: NEVER emit 'direct durable writes', 'Bounded execution without direct durable writes', 'Bounded L2 execution', 'LLM judge rubric', 'relationship grounding for knowledge synthesis', 'blueprint accelerators', 'reference blueprints', 'Runtime Control Gates', 'indexing', 'search indexing', 'chunking', 'Bounded execution spines', 'authority-ordered prompt context assembly pipelines', 'dense-sparse retrieval with relationship-aware ranking', 'Hybrid semantic and lexical search indexing', 'Automated LLM judge evaluation packet design', 'runtime spine', 'exit control', 'exit enforcement', 'x1/x2/x3', or C03 internal skill names (express bounded agent controls cleanly as 'Tool-sandboxed agent execution' or 'Governed agentic execution boundaries').\n"
)


def _legacy_selection_u0(is_non_partner_profile: bool) -> str:
    """U0 for a Skills section the model selects and groups itself (no allocated term table)."""
    return (
        "MODE: Competencies graph_8x8 — target-aware, fact-constrained SELECTION and GROUPING.\n"
        "Do NOT seed from locked base-resume competencies or facts.skills rows. Do NOT generate from JD/briefing alone.\n"
        "Rank the 8 executive capability category candidates using VERIFIED_SKILL_INVENTORY_PROJECTION "
        "(augmented_skills_graph) plus ALLOWED_SOURCE_FACT_IDS; emit only the highest-signal "
        "categories that pass graph/fact reality. Do not pad with low-signal categories.\n"
        "Build a professional Competencies section by selecting, grouping, and normalizing ONLY supported terms "
        "from graph projection and C0 employment facts.\n"
        "The professional Competencies section must be a scannable executive capability index, "
        "not a narrative impact section.\n"
        "Every emitted competency term must trace to allowed source_fact_ids from C0 candidate facts "
        "(ids in ALLOWED_SOURCE_FACT_IDS); optional source_skill_ids must be graph-backed.\n"
        "- Copy source_fact_id strings EXACTLY from ALLOWED_SOURCE_FACT_IDS / C0 (no typos such as fact_g_overnance_003).\n"
        "- Skill taxonomy phrasing may be informed by VERIFIED_SKILL_INVENTORY_PROJECTION; claim ids remain ALLOWED_SOURCE_FACT_IDS only.\n\n"
        "DISPLAY PATTERN (resume-facing intent): Category Label: compact phrase, compact phrase, compact phrase\n"
        "Do NOT use full sentences, impact narratives, metrics, counts (team sizes, head counts, growth from one number to another), or accomplishment prose inside terms.\n\n"
        "Return RAW JSON only: first character {, last character }. No ``` fences.\n\n"
        "OUTPUT CONTRACT (top-level object):\n"
        f"- Skills shape: {competencies_shape_rule()}.\n"
        "- categories: array of executive capability category objects (the graph-backed final category set), each with:\n"
        "  - category_id: stable taxonomy id when known\n"
        "  - category_label: crisp professional label (no colon, no newlines, not a sentence; not generic "
        '"Skills" / "Competency 1")\n'
        f"  - terms: array in the Skills shape above (a category with fewer than {COMPETENCIES_TERMS_PER_CATEGORY_MIN} "
        "terms fails the deterministic min-items gate and BLOCKS the section); "
        "EACH entry MUST be an object with keys "
        "\"text\" (compact phrase), \"source_fact_id\" (single primary id from ALLOWED_SOURCE_FACT_IDS), "
        "\"source_fact_ids\" (non-empty array including the primary), "
        "optional \"source_skill_ids\" (array of graph skill_* ids), "
        "optional \"allocation_claim_unit_id\" (EXACT \"competencies:skill:NN\" id when fulfilling a row in MANDATORY_ALLOCATED_GRAPH_SKILLS), "
        "optional \"jd_signal_ids\" (ranking only).\n"
        "    Phrasing: executive noun phrases with specific mechanisms, in the Skills shape's term length; "
        "shorter terms are allowed only for resume-grounded technical names, "
        "acronyms, platforms, products, or credentials (for example GraphRAG, AWS, external model); "
        "never emit bare generic skills or commodity phrases without proof overlap.\n"
        "  - source_fact_ids: non-empty array of ALLOWED_SOURCE_FACT_IDS ids backing the category\n"
        "  - competency_bundle_id: required when COMPETENCY_CAPABILITY_EVIDENCE_PACK is present\n"
        "  - capability_family: required bundle capability family\n"
        "  - capability_facets: array copied from the selected bundle when present\n"
        "  - graph_skill_node_ids: non-empty array from the selected competency bundle\n"
        "  (Legacy read adapters may mirror categories[] to competencies[] after parse — do not emit competencies as the primary top-level key.)\n"
        "- selected_fact_plan: stub only {section_id, selection_method, required_fact_ids}\n"
        "- claim_ledger: one row per emitted term; claim_text non-empty; source_fact_ids [the term's primary id]\n"
        "- jd_alignment must include: targeting_only: true, jd_used_as_proof: false, "
        "briefing_used_as_proof: false, companion_context_used_as_proof: false\n"
        "- excluded_jd_skills, removed_or_rewritten_terms, gap_notes, change_log, self_check\n\n"
        "CORE RULES:\n"
        + _COMPETENCIES_CORE_RULES
        + "- When COMPETENCY_CAPABILITY_EVIDENCE_PACK is present: generate categories organically "
        "from competency capability bundles. Each category must bind to a competency_bundle_id and "
        "its graph_skill_node_ids. Use each bundle's display_label_candidate VERBATIM as the "
        "category_label — do NOT substitute a generic taxonomy label (e.g. emit 'Platform "
        "Productization & Commercialization', NOT 'Commercial & Operating Impact'); generic "
        "labels trigger a stricter graph-backing gate that requires >=3 graph-backed terms. "
        "Emit each competency_bundle_id at most once. The final categories must represent "
        "distinct competency bundles and distinct target_taxonomy_category_ids; do not split one "
        "partner bundle into several differently named categories. "
        "Base resume and archive competencies are calibration/provenance only "
        "— never copy or paraphrase their prose. Preserve or exceed the base resume's rigor and "
        "senior executive engineering specificity.\n"
        "- HIGH-SIGNAL FAMILY COVERAGE: score all 8 SVP-Engineering capability families, then emit "
        f"the strongest {COMPETENCIES_CATEGORY_COUNT_MIN}-{COMPETENCIES_CATEGORY_COUNT_MAX} for this JD/briefing and graph bundle. Do not drop a target-critical family "
        "when source facts support it; do not force a weak family into display only to preserve a static count. "
        "Use graph/fact-backed terms that name each selected family's mechanisms:\n"
        "    1. Agentic Platform (set \"resume_display_label\": \"Governed Agentic AI Platform Architecture\") — tool-sandboxed agent execution / governed agentic execution boundaries, deterministic workflow routing (NEVER emit repeated word-root tautologies like 'Policy-bound bounded' or opaque runtime shorthand like 'Bounded execution without direct durable writes' / 'direct durable writes' / 'Bounded L2 execution')\n"
        "    2. AI Governance & Enterprise Risk (set \"resume_display_label\": \"AI Governance, Model Risk & Compliance\" ONLY when fact_governance_005 or skill_risk_model_risk is in ALLOWED_SOURCE_FACT_IDS, otherwise set \"resume_display_label\": \"AI Governance, Enterprise Risk & Compliance\"; NEVER emit 'Runtime Control Gates' or unverified regulatory-authority phrasing like 'supervisory governance' / 'regulatory supervision') — human-in-the-loop oversight, three-lines-of-defense ERM, BCBS 239 risk-data aggregation, pre-egress privacy controls\n"
        "    3. Enterprise AI, Analytics & Knowledge Systems (set \"resume_display_label\": \"Enterprise AI, Analytics & Knowledge Systems\"; NEVER emit unverified 'Data Science' header or term unless literally in C0 facts) — ALWAYS include verified predictive credit-risk ML ('Credit adjudication and default risk analytics' cited to skill_credit_adjudication_default_risk when present in ALLOWED_SOURCE_FACT_IDS) paired with Enterprise knowledge graph and AI grounding (cite fact_slalom_009 or skill_graph_aware_relationship_grounding) and Evidence-grounded AI decision workflows (cite fact_solutions_002 or fact_slalom_009) — NEVER fill all 3 terms with RAG/prompt-assembly phrasing and NEVER emit 'prompt assembly', 'relationship grounding for knowledge synthesis', 'indexing', 'search indexing', or 'chunking'\n"
        "    4. AI Evaluation, Observability & Production Reliability (set \"resume_display_label\": \"AI Evaluation, Observability & Production Reliability\") — Automated AI evaluation gates and CI/CD (fact_engineering_platform_003), Transactional data integrity and automated rollback (fact_slalom_011), Standardized AI monitoring and release reliability (fact_engineering_platform_004) — NEVER emit literal 'MLOps', 'Production reliability lifecycle for machine learning', 'Automated LLM judge rubric quality assurance', 'LLM judge rubric', 'Fail-closed write custody', 'Atomic generational promotion', or 'Self-healing multimodal synthesis'\n"
        "    5. Cloud Architecture, Streaming & DevSecOps / High-Performance Compute (set \"resume_display_label\": \"Cloud Architecture, Streaming & High-Performance Compute\" ONLY when fact_quant_hpc_* or exp_early_career_* is in ALLOWED_SOURCE_FACT_IDS, otherwise set \"resume_display_label\": \"Cloud Architecture, Streaming & DevSecOps\") — Real-time streaming risk-scoring pipelines (fact_data_analytics_003), Hybrid-cloud DevSecOps and automated release security (reb_ibm_devsecops_release_resilience), Legacy-system dependency mapping and modernization (fact_engineering_platform_002) — NEVER emit 'Pre-merge semantic boundary drift detection' and NEVER invent 'lakehouse', 'data mesh', 'data fabric', 'warehouse', or unverified 'cloud security' / 'SOC 2' unless explicitly present in C0 facts\n"
        "    6. Platform Productization OR Actuarial & Quantitative Analytics (ccb_platform_productization; ONLY set \"resume_display_label\": \"Actuarial, Quantitative & Risk Analytics\" when actuarial/derivatives facts are present in ALLOWED_SOURCE_FACT_IDS — otherwise set \"resume_display_label\": \"Platform Productization & Commercialization\" covering reusable AI platform productization, lab-to-production cycle-time acceleration, and governed business-line workflow adoption, with ZERO unverified 'Actuarial' headers or terms)\n"
        + (
            "    7. Commercial AI Delivery & Business Impact (ccb_partner_applied_ai_architecture; set \"resume_display_label\": \"Commercial AI Delivery & Business Impact\") — Commercial AI productization and enterprise delivery (fact_engineering_platform_006), Enterprise AI commercialization and margin expansion / Enterprise AI operating model and margin expansion (fact_engineering_platform_006 / reb_slalom_nextgen_ai_solutions), Value-modeled AI product lifecycle and ROI (fact_solutions_001 / reb_slalom_nextgen_ai_solutions), Reusable business-line AI platform adoption (fact_engineering_platform_004 / fact_solutions_002) — NEVER emit 'Joint partner solution architecture and advisory', 'partner advisory', 'licensing expansion', 'hyperscaler alliance', 'monetization', 'co-sell', 'vendor licensing', literal 'P&L', 'blueprint accelerators', 'reference blueprints', 'executive buyers', 'demoable platform accelerators', 'field adoption', or 'agent distribution'\n"
            if is_non_partner_profile
            else "    7. Partner Applied AI Architecture — partner-ready reference architectures, joint solution patterns, partner deployment enablement\n"
        )
        + "    8. Executive AI & Engineering Leadership (set \"resume_display_label\": \"Executive AI & Engineering Leadership\") — Scaling ML and AI engineering organizations (fact_engineering_platform_006), Executive AI strategy and operating-model delivery (fact_exec_001 / skill_svp_it_strategy_innovation), Enterprise AI advisory and portfolio delivery leadership (fact_consulting_001 / fact_consulting_002) — NEVER place cloud-infrastructure strategy ('Public-versus-private cloud strategy', 'cloud strategy', reb_insurtech_public_vs_private_cloud_strategy) or insurer security/standards readiness ('Insurer security and standards readiness', reb_insurtech_insurance_regulatory_cloud_adoption_standards) here (route those to ccb_distributed_systems_engineering / ccb_runtime_governance); NEVER emit 'board-level', 'board technology vision', 'across regulated lines', or consulting-pursuit buzzwords like 'technical discovery operating cadences' or 'enterprise pursuit operating model' unless literally present in C0 facts\n"
        "  Each such term must still trace to allowed source_fact_ids (no JD-only / invented coverage). "
        "Families 4 (Evaluation/Observability/Reliability) and 5 (Distributed Cloud/HPC) are frequently under-covered; include them when "
        "the JD/briefing and graph bundle make them high signal, and otherwise preserve their strongest "
        "fact-supported mechanisms inside a related selected category when that is more concise.\n"
        + (
            "- COMMERCIAL AI DELIVERY & BUSINESS IMPACT LAW (NON-PARTNER PROFILE): when ccb_partner_applied_ai_architecture is present, include "
            "one category bound to that bundle with \"resume_display_label\": \"Commercial AI Delivery & Business Impact\". "
            "Focus terms on verified commercial AI productization, enterprise delivery, operating model and margin expansion, value-modeled AI product lifecycle/ROI, and reusable business-line adoption "
            "strictly from allowed facts (fact_engineering_platform_006, fact_solutions_001, fact_solutions_002, reb_slalom_nextgen_ai_solutions — NEVER emit literal 'P&L', 'licensing expansion', 'hyperscaler alliance', 'monetization', 'co-sell', 'vendor licensing', 'blueprint accelerators', 'reference blueprints', 'demoable platform accelerators', 'executive buyers', 'enterprise pursuits', or external partner/channel co-sell). "
            if is_non_partner_profile
            else "- PARTNER-APPLIED AI ARCHITECTURE LAW: when ccb_partner_applied_ai_architecture is present, include "
            "one category bound to that bundle. Use mechanism plus partner-facing outcome, such as "
            "reference architecture, joint AI solution pattern, partner deployment enablement, or safe reuse. "
        )
        + "Partner, alliance, co-sell, solution accelerator, and commercial AI delivery terms MUST bind ONLY "
        "to non-InsurTech, non-EY IDs in ALLOWED_SOURCE_FACT_IDS (preferring valid Unify/IBM roots such as "
        "fact_engineering_platform_006, fact_solutions_001, fact_solutions_002, bul_unify_*, bul_ibm_*, reb_unify_*, reb_ibm_*, or fact_governance_* when present). "
        "NEVER bind any term or category source_fact_id in ccb_partner_applied_ai_architecture to Slalom "
        "(bul_slalom_*), InsurTech (*insurtech*), or EY (*ey*, fact_consulting_001) roots.\n"
        "- AI GOVERNANCE & MODEL RISK LAW: ccb_runtime_governance (resume_display_label: \"AI Governance, Model Risk & Compliance\") must focus strictly on human-in-the-loop oversight, "
        "three-lines-of-defense ERM, BCBS 239 risk-data aggregation, and model-risk controls backed by verified enterprise AI/risk facts. "
        "Do NOT use internal 'Runtime Control Gates' phrasing, NEVER emit unsupported bank-regulator claims like 'supervisory governance' or 'regulatory supervision' (use 'Model explainability and BCBS 239 governance' or 'Model risk governance and validation' instead), and do NOT pollute ccb_runtime_governance with legacy insurance capital or statutory reserving.\n"
        "- DOMAIN FIDELITY, PLAIN EXECUTIVE TERMINOLOGY & CATEGORY COHERENCE LAW: NEVER extrapolate unverified verticals such as 'healthcare payer transformation' "
        "(use exact grounded domains such as life, annuity, and insurance actuarial/solvency leadership). "
        "NEVER place derivatives/Greek hedging or actuarial liability/pricing/solvency terms inside ccb_llmops_reliability, ccb_agentic_platforms, ccb_retrieval_context_engineering, or ccb_partner_applied_ai_architecture: "
        "group actuarial, derivatives/Greek hedging, embedded-option liability, and solvency skills cohesively in ccb_platform_productization with \"resume_display_label\": \"Actuarial, Quantitative & Risk Analytics\" (keeping high-performance stochastic capital compute in ccb_distributed_systems_engineering under \"Cloud Architecture, Streaming & High-Performance Compute\"). "
        "Frame ccb_llmops_reliability with \"resume_display_label\": \"AI Evaluation, Observability & Production Reliability\" strictly on automated AI evaluation and quality assurance, AI CI/CD, observability, and production reliability, and confidence-calibrated human oversight workflows (NEVER emit literal 'MLOps', 'Production reliability lifecycle for machine learning', or 'LLM judge rubric'). "
        "Keep BCBS 239 metadata/lineage, three-lines-of-defense, model-risk, operating governance, and enterprise risk controls strictly inside ccb_runtime_governance with \"resume_display_label\": \"AI Governance, Model Risk & Compliance\" (NEVER ccb_engineering_leadership). "
        "Keep ccb_engineering_leadership with \"resume_display_label\": \"Executive AI & Engineering Leadership\" strictly on scaling ML/AI and data engineering organizations, enterprise AI operating models, executive technology strategy/advisory, and portfolio/operating-model delivery cited to executive/platform facts with ZERO cloud-infrastructure strategy ('public-versus-private cloud', 'cloud strategy', reb_insurtech_public_vs_private_cloud_strategy), ZERO insurer security/standards readiness ('insurer security', 'standards readiness', reb_insurtech_insurance_regulatory_cloud_adoption_standards), ZERO 'model-risk' or 'governance' overlap with ccb_runtime_governance, ZERO 'board-level' or 'board technology vision' unless literally in C0 facts, and ZERO 'across regulated lines' (NEVER reb_early_career_credentials_quantitative_pedigree). "
        "Frame ccb_retrieval_context_engineering with \"resume_display_label\": \"Enterprise AI, Analytics & Knowledge Systems\" combining verified predictive ML / credit-risk adjudication ('Credit adjudication and default risk analytics' cited to skill_credit_adjudication_default_risk) with executive enterprise knowledge graph and evidence-grounded AI decision workflows (fact_slalom_009 / fact_solutions_002 / skill_graph_aware_relationship_grounding) and NEVER emit 'Data Science', 'prompt assembly', 'relationship grounding for knowledge synthesis', 'indexing', 'search indexing', or 'chunking'. "
        "Frame ccb_distributed_systems_engineering with \"resume_display_label\": \"Cloud Architecture, Streaming & High-Performance Compute\" so insurer AWS cloud modernization, real-time ingestion and streaming analytics feeds, and high-performance stochastic capital compute sit cleanly under a coherent cloud/streaming/HPC header. "
        + _COMPETENCIES_CONTENT_LAWS
    )

def compile_competencies_prompt(
    runtime_payload: dict[str, Any],
    *,
    companion_context: str,
    fact_lines: str,
    run_id: str,
) -> SectionCompiledPrompt:
    # The writer is shown, word for word, every statement the competencies judges read (the lane's
    # judge packet built from the allocation alone, before any category is rendered).
    from apps_rg.runtime.judges.judge_evidence_statements import judge_evidence_block
    from apps_rg.runtime.judges.section_role_needs_block import render_writer_role_needs_block, section_role_needs
    from apps_rg.runtime.sections.competencies_judge_fact_packet import competencies_judge_fact_packet

    plan = runtime_payload.get("selected_fact_plan") if isinstance(runtime_payload.get("selected_fact_plan"), dict) else {}
    ppm = runtime_payload.get("proof_pool_metadata") if isinstance(runtime_payload.get("proof_pool_metadata"), dict) else {}
    judge_block = judge_evidence_block(
        competencies_judge_fact_packet(
            plan_facts=[f for f in plan.get("facts") or [] if isinstance(f, dict)],
            allowed_fact_ids=[str(x) for x in runtime_payload.get("allowed_fact_ids") or []],
            proof_pool_metadata=ppm,
        ),
        role_needs_block=render_writer_role_needs_block("competencies", section_role_needs("competencies", plan)),
    )
    if judge_block:
        fact_lines = f"{fact_lines.rstrip()}\n\n{judge_block}"
    assembly = build_competencies_assembly_input(
        runtime_payload,
        fact_lines,
        request_id=run_id,
        run_id=run_id,
        trace_root=f"competencies:{run_id}",
    )
    tier = companion_context.strip() or None
    compiled = compile_section_prompt(
        assembly,
        section_id="competencies",
        companion_u_tier=tier,
        l1_cognitive_advisory=runtime_payload.get("l1_cognitive_advisory"),
        l1_cognitive_plan=runtime_payload.get("l1_cognitive_v3_plan"),
        l1_cognitive_revision=runtime_payload.get("l1_cognitive_revision"),
        l1_cognitive_revision_advisory=runtime_payload.get(
            "l1_cognitive_revision_advisory"
        ),
        diagnostic_focus=runtime_payload.get("recovery_diagnostic_focus"),
    )
    return finalize_section_compiled_with_proof_pool(compiled, runtime_payload=runtime_payload)


__all__ = [
    "COMPETENCIES_OUTPUT_SCHEMA",
    "build_competencies_assembly_input",
    "compile_competencies_prompt",
    "load_competencies_template_slots",
]
