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
    COMPETENCIES_FORBIDDEN_CREDENTIAL_TOKENS,
    COMPETENCIES_TERM_MAX_WORDS,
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
                        "description": "Non-empty bul_* ids backing the term (primary must be listed)",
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
            "\nALLOWED_SOURCE_FACT_IDS (bul_* only — every emitted competency term MUST map here):\n"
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
    if alloc_rows:
        from apps_rg.runtime.reasoning.competencies_graph_pool import (
            REQUIRED_COMPETENCY_BUNDLE_BY_FAMILY,
            is_actuarial_quant_risk_term,
            is_forbidden_partner_root_id,
        )

        required_bundles_csv = ", ".join(REQUIRED_COMPETENCY_BUNDLE_BY_FAMILY.values())
        forbidden_cred_list = ", ".join(f"'{tok.capitalize()}'" for tok in COMPETENCIES_FORBIDDEN_CREDENTIAL_TOKENS[:-1]) + f", or '{COMPETENCIES_FORBIDDEN_CREDENTIAL_TOKENS[-1].capitalize()}'"
        non_partner_alloc_clause = (
            ' For ccb_partner_applied_ai_architecture on enterprise AI leadership profiles, set "resume_display_label": "Applied AI Reference Architecture & Enablement" and frame terms strictly for internal enterprise leadership (e.g., Reusable enterprise AI solution accelerators, Production AI reference architectures across business lines, Scalable AI platform enablement and adoption) with ZERO external partner/channel co-sell or vendor/consulting-buyer phrasing (NEVER emit "executive buyers", "demoable platform accelerators", or "enterprise pursuits");'
            if is_non_partner_profile
            else ""
        )
        alloc_lines = [
            f"\nMANDATORY_ALLOCATED_GRAPH_SKILLS (HARD X2 GATE x2_resume_graph_claim_binding — emit ALL 8 required competency_bundle_id categories [{required_bundles_csv}] and NEVER substitute optional bundles such as ccb_insurance_domain_erm or ccb_decision_intelligence_strategic_reasoning; set \"resume_display_label\": \"Enterprise Knowledge & AI Grounding\" on ccb_retrieval_context_engineering and \"resume_display_label\": \"Cloud Architecture & Regulated Infrastructure\" on ccb_distributed_systems_engineering; place EVERY allocated skill row below inside one of those 8 required categories as a 3-{COMPETENCIES_TERM_MAX_WORDS} word plain-English executive capability noun phrase carrying the EXACT \"allocation_claim_unit_id\", \"source_skill_ids\", and \"source_fact_id\" shown below; EVERY term in EVERY category MUST cite ONLY a directly supporting source_fact_id/source_fact_ids from ALLOWED_SOURCE_FACT_IDS above; NEVER invent unverified infrastructure/data-architecture terms absent from C0 facts (such as lakehouse, data mesh, data fabric, or data warehouse) and NEVER copy target-company operating vocabulary from JD or briefing (such as field adoption, agent distribution, or advisor copilot) unless explicitly grounded in candidate facts; NEVER write narrative episode descriptions ending in 'engagement', 'initiative', or 'project' — express insurer cloud adoption readiness cleanly as e.g. 'Regulated cloud adoption and compliance readiness' or 'Insurer cloud security and regulatory controls' under ccb_distributed_systems_engineering; NEVER use opaque internal pipeline or low-level indexing jargon such as 'indexing', 'search indexing', 'chunking', 'execution spines', 'authority-ordered prompt context assembly pipelines', 'dense-sparse retrieval with relationship-aware ranking', 'Hybrid semantic and lexical search indexing', 'evaluation packet design', 'exit control', 'exit enforcement', 'x1/x2/x3', or 'C03'; NEVER use certification/credential words like {forbidden_cred_list} in term text; NEVER emit generic table-stakes filler like 'stakeholder alignment across delivery teams'; NEVER place InsurTech (*insurtech*) or EY (*ey*, fact_consulting_001) allocated skills or source_fact_ids inside ccb_partner_applied_ai_architecture (route InsurTech/EY cloud adoption or security readiness to ccb_distributed_systems_engineering and ERM/risk governance to ccb_runtime_governance instead);{non_partner_alloc_clause} NEVER place actuarial, derivatives/Greek hedging, solvency, or credit-risk terms inside ccb_llmops_reliability, ccb_agentic_platforms, ccb_retrieval_context_engineering, or ccb_partner_applied_ai_architecture — group all actuarial, derivatives/Greek hedging, solvency, and credit-risk skills together inside ccb_platform_productization with \"resume_display_label\": \"Actuarial, Quantitative & Risk Analytics\" (keeping HPC stochastic compute in ccb_distributed_systems_engineering); route BCBS 239, model-risk, operating governance, and enterprise risk controls strictly to ccb_runtime_governance (NEVER ccb_engineering_leadership); keep ccb_engineering_leadership strictly on executive AI organization scaling, operating-model delivery, platform engineering leadership, and regulated IT/cloud transformation with ZERO 'model-risk' or 'governance' overlap with ccb_runtime_governance (NEVER cite reb_early_career_credentials_quantitative_pedigree); and ensure NO non-stopword repeats >3 times across the entire section):"
        ]
        for arow in alloc_rows:
            if not isinstance(arow, dict):
                continue
            cuid = str(arow.get("claim_unit_id") or "").strip()
            skid = str(arow.get("skill_id") or "").strip()
            fid = str(arow.get("fact_id") or "").strip()
            rid = str(arow.get("root_id") or arow.get("role_episode_bundle_id") or "").strip()
            kw_hint = sanitize_allocated_skill_concept_hint(skid)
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

    u0 = (
        "MODE: Competencies graph_8x8 — target-aware, fact-constrained SELECTION and GROUPING.\n"
        "Do NOT seed from locked base-resume competencies or facts.skills rows. Do NOT generate from JD/briefing alone.\n"
        "Rank the 8 executive capability category candidates using VERIFIED_SKILL_INVENTORY_PROJECTION "
        "(augmented_skills_graph) plus ALLOWED_SOURCE_FACT_IDS; emit only the highest-signal 6-8 "
        "categories that pass graph/fact reality. Do not pad with low-signal categories just to reach 8.\n"
        "Build a professional Competencies section by selecting, grouping, and normalizing ONLY supported terms "
        "from graph projection and C0 employment facts.\n"
        "The professional Competencies section must be a scannable executive capability index, "
        "not a narrative impact section.\n"
        "Every emitted competency term must trace to allowed source_fact_ids from C0 candidate facts "
        "(bul_* / fact_*); optional source_skill_ids must be graph-backed.\n"
        "- Copy source_fact_id strings EXACTLY from ALLOWED_SOURCE_FACT_IDS / C0 (no typos such as fact_g_overnance_003).\n"
        "- Skill taxonomy phrasing may be informed by VERIFIED_SKILL_INVENTORY_PROJECTION; claim ids remain bul_* / fact_* only.\n\n"
        "DISPLAY PATTERN (resume-facing intent): Category Label: compact phrase, compact phrase, compact phrase\n"
        "Do NOT use full sentences, impact narratives, metrics, or accomplishment prose inside terms.\n\n"
        "Return RAW JSON only: first character {, last character }. No ``` fences.\n\n"
        "OUTPUT CONTRACT (top-level object):\n"
        "- categories: array of 6-8 executive capability category objects (the graph-backed final category set), each with:\n"
        "  - category_id: stable taxonomy id when known\n"
        "  - category_label: crisp professional label (no colon, no newlines, not a sentence; not generic "
        '"Skills" / "Competency 1")\n'
        "  - terms: array of EXACTLY 3 to 6 entries (MINIMUM 3 per category — a category with "
        "fewer than 3 terms fails the deterministic min-items gate and BLOCKS the section); "
        "EACH entry MUST be an object with keys "
        "\"text\" (compact phrase), \"source_fact_id\" (single bul_* or fact_* primary), "
        "\"source_fact_ids\" (non-empty array including the primary), "
        "optional \"source_skill_ids\" (array of graph skill_* ids), "
        "optional \"allocation_claim_unit_id\" (EXACT \"competencies:skill:NN\" id when fulfilling a row in MANDATORY_ALLOCATED_GRAPH_SKILLS), "
        "optional \"jd_signal_ids\" (ranking only).\n"
        "    Phrasing: prefer 5-7 word executive noun phrases with specific mechanisms; "
        "shorter terms are allowed only for resume-grounded technical names, "
        "acronyms, platforms, products, or credentials (for example GraphRAG, AWS, external model); "
        "never emit bare generic skills or commodity phrases without proof overlap.\n"
        "  - source_fact_ids: non-empty array of bul_* ids backing the category\n"
        "  - competency_bundle_id: required when COMPETENCY_CAPABILITY_EVIDENCE_PACK is present\n"
        "  - capability_family: required bundle capability family\n"
        "  - capability_facets: array copied from the selected bundle when present\n"
        "  - graph_skill_node_ids: non-empty array from the selected competency bundle\n"
        "  (Legacy read adapters may mirror categories[] to competencies[] after parse — do not emit competencies as the primary top-level key.)\n"
        "- selected_fact_plan: stub only {section_id, selection_method, required_fact_ids}\n"
        "- claim_ledger: one row per emitted term; claim_text non-empty; source_fact_ids [single bul_*]\n"
        "- jd_alignment must include: targeting_only: true, jd_used_as_proof: false, "
        "briefing_used_as_proof: false, companion_context_used_as_proof: false\n"
        "- excluded_jd_skills, removed_or_rewritten_terms, gap_notes, change_log, self_check\n\n"
        "CORE RULES:\n"
        "- Certifications and credentials are RESERVED for the dedicated CERTIFICATIONS & CREDENTIALS section. "
        "Never emit category labels: Certifications, Credentials, Licenses, Accreditations, or Professional Certifications. "
        "Never relist credential titles as competency terms (e.g. AWS Certified Solutions Architect, FSA). "
        "Express AWS/Databricks as platform skills under Cloud and Data Platforms when needed.\n"
        "- Do not invent tools, platforms, certifications, industries, metrics, or employers.\n"
        "- Do not treat U-tier companion context as proof — tone/positioning only.\n"
        "- No em dash (U+2014). No bullet markers in terms. No inline [source:] tags.\n"
        "- When COMPETENCY_CAPABILITY_EVIDENCE_PACK is present: generate categories organically "
        "from competency capability bundles. Each category must bind to a competency_bundle_id and "
        "its graph_skill_node_ids. Use each bundle's display_label_candidate VERBATIM as the "
        "category_label — do NOT substitute a generic taxonomy label (e.g. emit 'Platform "
        "Productization & Commercialization', NOT 'Commercial & Operating Impact'); generic "
        "labels trigger a stricter graph-backing gate that requires >=3 graph-backed terms. "
        "Emit each competency_bundle_id at most once. The final 6-8 categories must represent "
        "distinct competency bundles and distinct target_taxonomy_category_ids; do not split one "
        "partner bundle into several differently named categories. "
        "Base resume and archive competencies are calibration/provenance only "
        "— never copy or paraphrase their prose. Preserve or exceed the base resume's rigor and "
        "senior executive engineering specificity.\n"
        "- HIGH-SIGNAL FAMILY COVERAGE: score all 8 SVP-Engineering capability families, then emit "
        "the strongest 6-8 for this JD/briefing and graph bundle. Do not drop a target-critical family "
        "when source facts support it; do not force a weak family into display only to preserve a static count. "
        "Use graph/fact-backed terms that name each selected family's mechanisms:\n"
        "    1. Agentic Platform — agentic / multi-agent orchestration, GraphRAG, agent routing\n"
        "    2. Runtime Governance — runtime policy gates, deterministic guardrails, model risk governance, three-lines-of-defense controls\n"
        "    3. Retrieval & Context — Enterprise knowledge graph and AI grounding, Context-aware enterprise knowledge architecture, Evidence-grounded AI decision workflows (set \"resume_display_label\": \"Enterprise Knowledge & AI Grounding\"; executive-altitude knowledge/grounding architecture — NEVER emit low-level 'indexing', 'search indexing', 'Hybrid semantic and lexical search indexing', or 'chunking')\n"
        "    4. LLMOps & Reliability — production quality controls, automated evaluation and reliability standards, confidence-calibrated human oversight\n"
        "    5. Distributed Infrastructure — distributed cloud, containerized microservices, high-performance compute, regulated cloud adoption and security controls (set \"resume_display_label\": \"Cloud Architecture & Regulated Infrastructure\"; NEVER invent 'lakehouse', 'data mesh', 'data fabric', or 'warehouse' unless explicitly present in C0 facts)\n"
        "    6. Productization — Enterprise AI commercialization and operating scale, platform productization, roadmap, and grounded quantitative/credit-risk analytics (e.g., Credit adjudication and default risk analytics when supported by allowed facts)\n"
        + (
            "    7. Applied AI Reference Architecture & Enablement — Reusable enterprise AI solution accelerators, Production AI reference architectures across business lines, Scalable AI platform enablement and adoption (set \"resume_display_label\": \"Applied AI Reference Architecture & Enablement\"; NEVER emit vendor-buyer phrasing like 'executive buyers' or 'demoable platform accelerators' and NEVER copy target-briefing terms like 'field adoption' or 'agent distribution')\n"
            if is_non_partner_profile
            else "    7. Partner Applied AI Architecture — partner-ready reference architectures, joint solution patterns, partner deployment enablement\n"
        )
        + "    8. Engineering Leadership — Enterprise AI platform engineering and delivery leadership, Cross-functional technology transformation across regulated lines, Executive operating models and engineering scale-out (NEVER emit consulting-pursuit buzzwords like 'technical discovery operating cadences' or 'enterprise pursuit operating model')\n"
        "  Each such term must still trace to allowed source_fact_ids (no JD-only / invented coverage). "
        "Families 4 (LLMOps) and 5 (Distributed Infra) are frequently under-covered; include them when "
        "the JD/briefing and graph bundle make them high signal, and otherwise preserve their strongest "
        "fact-supported mechanisms inside a related selected category when that is more concise.\n"
        + (
            "- APPLIED AI REFERENCE ARCHITECTURE LAW (NON-PARTNER PROFILE): when ccb_partner_applied_ai_architecture is present, include "
            "one category bound to that bundle with \"resume_display_label\": \"Applied AI Reference Architecture & Enablement\". "
            "Focus terms on internal enterprise AI platform leadership (Reusable enterprise AI solution accelerators, Production AI reference architectures across business lines, Scalable AI platform enablement and adoption) "
            "strictly from allowed facts (NEVER emit vendor/consulting-buyer phrasing such as 'demoable platform accelerators', 'executive buyers', 'enterprise pursuits', or external partner/channel co-sell). "
            if is_non_partner_profile
            else "- PARTNER-APPLIED AI ARCHITECTURE LAW: when ccb_partner_applied_ai_architecture is present, include "
            "one category bound to that bundle. Use mechanism plus partner-facing outcome, such as "
            "reference architecture, joint AI solution pattern, partner deployment enablement, or safe reuse. "
        )
        + "Partner, alliance, co-sell, solution accelerator, and reference architecture terms MUST bind ONLY "
        "to non-InsurTech, non-EY IDs in ALLOWED_SOURCE_FACT_IDS (preferring valid Unify/IBM roots such as "
        "bul_unify_*, bul_ibm_*, reb_unify_*, reb_ibm_*, or fact_governance_* when present). "
        "NEVER bind any term or category source_fact_id in ccb_partner_applied_ai_architecture to Slalom "
        "(bul_slalom_*), InsurTech (*insurtech*), or EY (*ey*, fact_consulting_001) roots.\n"
        "- RUNTIME GOVERNANCE LAW: Runtime Governance must focus strictly on runtime policy gates, "
        "deterministic guardrails, model risk, and sandboxed execution backed by modern AI/enterprise platform "
        "facts (Unify/IBM/Slalom AI). Do NOT combine or pollute Runtime Governance with legacy insurance capital, "
        "statutory reserves, or insurance balance sheet facts from InsurTech.\n"
        "- DOMAIN FIDELITY, PLAIN EXECUTIVE TERMINOLOGY & CATEGORY COHERENCE LAW: NEVER extrapolate unverified verticals such as 'healthcare payer transformation' "
        "(use exact grounded domains such as life, annuity, and insurance actuarial/solvency leadership). "
        "NEVER place derivatives/Greek hedging, actuarial liability/pricing/solvency, or credit-risk terms inside ccb_llmops_reliability, ccb_agentic_platforms, ccb_retrieval_context_engineering, or ccb_partner_applied_ai_architecture: "
        "group actuarial, derivatives/Greek hedging, solvency, and credit-risk skills cohesively in ccb_platform_productization with \"resume_display_label\": \"Actuarial, Quantitative & Risk Analytics\" (keeping HPC stochastic compute in ccb_distributed_systems_engineering). "
        "Keep ccb_llmops_reliability strictly on production quality controls, automated evaluation and reliability standards, and confidence-calibrated human oversight. "
        "Keep BCBS 239 metadata/lineage, three-lines-of-defense, model-risk, operating governance, and enterprise risk controls strictly inside ccb_runtime_governance (NEVER ccb_engineering_leadership). "
        "Keep ccb_engineering_leadership strictly on executive AI organization scaling, operating-model delivery, platform engineering leadership, and regulated IT/cloud transformation cited to executive/platform facts with ZERO 'model-risk' or 'governance' overlap with ccb_runtime_governance (NEVER reb_early_career_credentials_quantitative_pedigree). "
        "Frame ccb_retrieval_context_engineering with \"resume_display_label\": \"Enterprise Knowledge & AI Grounding\" at the executive enterprise knowledge architecture and evidence-grounded decision-support level (e.g., 'Enterprise knowledge graph and AI grounding', 'Context-aware enterprise knowledge architecture', 'Evidence-grounded AI decision workflows') and NEVER emit low-level 'indexing', 'search indexing', or 'chunking' plumbing phrasing. "
        "Frame ccb_distributed_systems_engineering with \"resume_display_label\": \"Cloud Architecture & Regulated Infrastructure\" so regulated cloud adoption, AWS security controls, and HPC compute sit cleanly under a coherent cloud/infrastructure header. "
        "Include grounded broader AI/ML and risk leadership capabilities (such as 'Credit adjudication and default risk analytics' or 'Enterprise AI commercialization and operating scale') where supported by allowed facts. "
        "ZERO UNVERIFIED ARCHITECTURE BUZZWORDS OR TARGET-BRIEFING LEAKAGE: NEVER emit infrastructure or data-architecture terms absent from ALLOWED_SOURCE_FACT_IDS / CANONICAL_EMPLOYMENT_BULLETS (such as 'lakehouse', 'data mesh', 'data fabric', 'data warehouse'); NEVER copy target-company operating vocabulary from JD or briefing (such as 'field adoption', 'agent distribution', 'advisor copilot', 'field force') into candidate competency claims unless explicitly grounded in candidate evidence; and NEVER write narrative episode descriptions (never end a competency phrase with 'engagement', 'initiative', or 'project' — express exp_insurtech_001 cloud adoption cleanly as 'Regulated cloud adoption and compliance readiness' or 'Insurer cloud security and regulatory controls' in ccb_distributed_systems_engineering). "
        "Every term's source_fact_id MUST directly support that term's claim text (for retrieval/grounding terms, cite skill_graph_aware_relationship_grounding or retrieval facts when present rather than fact_governance_005). "
        "ZERO opaque internal pipeline or low-level indexing jargon: NEVER emit 'indexing', 'search indexing', 'chunking', 'Bounded execution spines', 'authority-ordered prompt context assembly pipelines', 'dense-sparse retrieval with relationship-aware ranking', 'Hybrid semantic and lexical search indexing', 'Automated LLM judge evaluation packet design', 'runtime spine', 'exit control', 'exit enforcement', 'x1/x2/x3', or C03 internal skill names.\n"
    )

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


def compile_competencies_prompt(
    runtime_payload: dict[str, Any],
    *,
    companion_context: str,
    fact_lines: str,
    run_id: str,
) -> SectionCompiledPrompt:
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
