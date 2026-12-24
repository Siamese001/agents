"""Unify bullets: PA compile via section_prompt_adapter (W7 mechanical).

W11-M4B SSOT: apps_rg.runtime.sections.unify_bullets_pa."""

from __future__ import annotations

from typing import Any

from apps_rg.prompt_assembly.contracts import EvidenceSource, PromptAssemblyInput
from apps_rg.runtime.contracts.prompt_validator_vocab_ssot import (
    BULLET_GERUND_CAP_ALTERNATIVE,
    EMPLOYMENT_BULLET_TAUGHT_JUDGE_CHECKS,
    bullet_banned_words_rule,
    bullet_cliche_opener_rule,
    bullet_clause_cadence_rule,
    bullet_figure_stacking_prompt_rule,
    bullet_result_as_achieved_rule,
    bullet_resultless_slots_rule,
    resultless_bullet_slot_ids,
    taught_judge_checks_rule,
)
from apps_rg.prompt_assembly.e0_examples import resolve_e0_for_section
from apps_rg.runtime.bindings.section_prompt_adapter import SectionCompiledPrompt, compile_section_prompt
from apps_rg.runtime.contracts.prompt_validator_vocab_ssot import reserved_details_prompt_block
from apps_rg.runtime.contracts.writer_limits_ssot import (
    bullet_gerund_cap_text,
    bullet_gerund_stack_text,
    bullet_length_rule,
    bullet_max_gerunds,
    bullet_overlap_rule,
    limit_text,
)
from apps_rg.runtime.dispatch.input_authority_prompt_block import finalize_section_compiled_with_proof_pool
from apps_rg.runtime.judges.writer_taught_judge_checks import judge_check_questions
from apps_rg.runtime.judges.section_role_needs_block import render_writer_role_needs_block, section_role_needs
from apps_rg.runtime.sections.executive_summary_pa import (
    _ordered_allowed_source_fact_ids,
    format_allowed_source_fact_ids_contract,
    format_jd_targeting_block,
)
from apps_rg.runtime.dispatch.unify_ibm_pa_common import (
    BULLETS_R0,
    load_w7_shell_slot_bodies,
)
from apps_rg.runtime.sections.unify_bullets_graph_evidence import GRAPH_BULLET_EVIDENCE_PACK_MARKER
from apps_rg.runtime.sections.unify_role_episode_evidence import active_unify_bullet_slot_ids
from apps_rg.runtime.validators.unify_bullets_x2 import UNIFY_BULLET_IDS


def _unify_id_hygiene_block() -> str:
    return (
        "\nUNIFY FACT-ID HYGIENE (fact-scope checks every bullets[].source_fact_ids "
        "and claim_ledger[].source_fact_ids token):\n"
        '- Prefix must be exactly bul_unify_ with no extra underscores inside that prefix '
        '(letters u-n-i-f-y must be contiguous).\n'
        '- INVALID typo observed on real runs: bul_un_ify_NNN_metric_* '
        "(underscore between 'un' and 'ify') — fails fact-scope gate.\n"
        '- VALID metric satellites match allowed lines exactly, e.g. bul_unify_006_metric_<hash>.\n'
        "- bullets[].source_fact_ids and claim_ledger[].source_fact_ids must contain ONLY allocated "
        "bul_unify_* and linked fact_* IDs — NEVER put metric_*, reb_*, or skill_* graph IDs inside "
        "source_fact_ids (record those in change_log.metric_outcome_ids, change_log.role_episode_bundle_id, "
        "and change_log.graph_skill_node_ids).\n"
        "- bullets[].source_fact_ids must mirror claim_ledger[].source_fact_ids for the same bullet "
        "(same strings; no stray typo in bullets while ledger is correct).\n"
    )


def _candidate_facts_block(runtime_payload: dict[str, Any]) -> str:
    plan = runtime_payload.get("selected_fact_plan") or {}
    facts = list(plan.get("facts") or [])
    allowed_ids_list = _ordered_allowed_source_fact_ids(runtime_payload, facts)
    allowed_block = format_allowed_source_fact_ids_contract(allowed_ids_list)

    pp_meta = runtime_payload.get("proof_pool_metadata") if isinstance(runtime_payload.get("proof_pool_metadata"), dict) else {}
    if not pp_meta.get("role_episode_bundle_consumption"):
        raise ValueError(
            "unify_bullets: proof_pool_metadata missing role_episode_bundle_consumption; graph packet is mandatory"
        )
    if not pp_meta.get("unify_role_episode_section_packet"):
        raise ValueError(
            "unify_bullets: proof_pool_metadata missing unify_role_episode_section_packet; graph packet is mandatory"
        )

    from apps_rg.runtime.sections.unify_role_episode_evidence import (
        format_unify_role_episode_evidence_pack,
    )

    return (
        f"{allowed_block}{_unify_id_hygiene_block()}\n\n"
        + format_unify_role_episode_evidence_pack(runtime_payload, section_id="unify_bullets")
    )


def _jd_targeting_block(runtime_payload: dict[str, Any]) -> str:
    base = format_jd_targeting_block(
        target_title=str(runtime_payload.get("target_title") or ""),
        target_company=str(runtime_payload.get("target_company") or ""),
        jd_text=str(runtime_payload.get("jd_text") or ""),
        briefing=str(runtime_payload.get("briefing") or runtime_payload.get("briefing_text") or ""),
        graph_proof_pool_mode=True,
    )
    from apps_rg.runtime.reasoning.CareerThesisAlignmentAgent import format_career_thesis_u0_block
    thesis_block = format_career_thesis_u0_block(runtime_payload, section_id="unify_bullets")
    return f"{base}\n\n{thesis_block}" if thesis_block else base


def _legacy_i0(
    runtime_payload: dict[str, Any],
    active_bullet_ids: tuple[str, ...] | None = None,
) -> str:
    header = runtime_payload["unify_header"]
    resolved_ids = active_bullet_ids or active_unify_bullet_slot_ids(runtime_payload)
    bullet_count = len(resolved_ids)
    bullet_ids_str = ", ".join(resolved_ids)
    count_word = {1: "one", 2: "two", 3: "three", 4: "four", 5: "five", 6: "six"}.get(
        bullet_count, str(bullet_count)
    )
    reserved_terms = sorted(
        {
            str(t).strip().lower()
            for t in (runtime_payload.get("prior_lane_reserved_signature_terms") or ())
            if str(t).strip()
        }
    )
    reserved_clause = (
        f" PRIOR-LANE RESERVED SIGNATURE TERMS (DO NOT EMIT ANY OF THESE TERMS IN UNIFY BULLETS): "
        f"{', '.join(reserved_terms)}."
        if reserved_terms
        else ""
    )
    resultless_rule = bullet_resultless_slots_rule(resultless_bullet_slot_ids(runtime_payload.get("selected_fact_plan")))
    resultless_line = f"{resultless_rule}\n" if resultless_rule else ""
    needs_block = render_writer_role_needs_block(
        "unify_bullets", section_role_needs("unify_bullets", runtime_payload.get("selected_fact_plan"))
    )
    return (
        "<!-- UNIFY_IBM_PROMPT_CORE_LAW_V3 — section I0; X2 gate IDs in PRODUCT_SHAPE only -->\n\n"
        "# Role\n"
        f"Compose {count_word} Unify Consulting employment bullets ({bullet_ids_str}) for SVP Engineering / Agentic AI platform targets "
        f"from {GRAPH_BULLET_EVIDENCE_PACK_MARKER} (graph-bound skills + fact atoms). "
        "Proof and targeting: pa_proof_binding_v1 + pa_targeting_only_v1 (pa_core_law_v1.yaml). "
        f"C0 {bullet_ids_str} only; emit ONLY these allocated slot IDs (do NOT emit unallocated slot IDs); "
        "no IBM, InsurTech, EY, education, certification, or early-career facts. "
        "Base resume JSON is not in C0 — do not seek parity with prior bullet wording.\n\n"
        "# Output\n"
        "RAW JSON only ({ ... }); required keys: bullets, selected_fact_plan, claim_ledger, jd_alignment, "
        "gap_notes, change_log, self_check.\n\n"
        f"# Read-only header\n"
        f"company={header['employer']}; title={header['title']}; location={header['location']}; "
        f"dates={header['start_date']} to {header['end_date']}. Never rewrite header fields.\n\n"
        "# Bullets\n"
        f"Exactly {bullet_count} bullets; bullet_id values must be exactly {bullet_ids_str} (never B1/B2 and never unallocated slot IDs). "
        "Each bullet: bullet_id, bullet_text, has_metric, metric_raw, source_fact_ids. "
        f"{bullet_length_rule()} "
        "Organic generation: bullet_text must be newly written executive prose from bound_skills + "
        "proof_atoms only — do not reuse legacy base-resume bullet templates. "
        "Authenticity: material claims bind to allowed_source_fact_ids; use bound_skills allowed_phrases "
        "only when supported by linked ledger facts. NEVER fabricate ungrounded product categories, regulatory "
        "or explainability standard labels, or platforms absent from the slot's verified fact (for example, NEVER "
        "invent 'data-ingestion platforms' on bul_unify_006, NEVER borrow target-JD compliance standard phrases "
        "absent from allowed_fact_packet, and NEVER promote metadata-only skill_id labels (such as 'exit disposition "
        "governance') absent from verified claim_text prose; on reb_unify_production_adoption_lifecycle, express "
        "standardized intake, validation, and production-readiness gates in plain executive English; on "
        "reb_unify_enterprise_adoption_revenue, keep CFO-aligned workflow adoption and consumption-based licensing "
        "tied strictly to commercial adoption, contract value, and renewal performance rather than claiming licensing "
        "models 'strengthen enterprise governance'; when reb_unify_regulated_enterprise_ai_governance is allocated, ground prose strictly "
        "in verified LLM document intelligence, compliance checkpoints, data usage controls, executive AI governance "
        "councils, and the slot's allocated regulatory percentage outcome). "
        "For internal enterprise AI leadership targets (non-partner roles such as VP/Head of AI, CAIO, or "
        "insurance/banking AI leadership), foreground transferable enterprise AI platform architecture, "
        "regulated lifecycle governance, scaling the ML engineering organization (when allocated), "
        "commercial operating-model discipline, and C-suite AI roadmap execution rather than "
        "B2B software pre-sales or external channel selling. "
        "claim_ledger: one row per bullet; claim_text non-empty after trim; source_fact_ids must match "
        "ALLOWED_SOURCE_FACT_IDS exactly (bul_unify_* and linked fact_* only; never metric_*, reb_*, or skill_* IDs).\n"
        f"POOL: each PROVIDER_MODEL path emits a full {bullet_count}-bullet set with semantically distinct framing; "
        "Claude selector picks best variant per slot. "
        "Each slot must use the slot-specific metric_outcome_usage_contract from C0: use exactly its one "
        "selected_metric_outcome_id, state in bullet_text what that metric names as that contract says, set metric_raw to that "
        "one ID, and record the same one ID in change_log.metric_outcome_ids[]. Numeric claims are allowed only "
        "when supplied by the slot's selected_metric_outcome_id OR when verified same-bundle team-scaling and "
        "IP-led revenue figures explicitly appear in that slot's allowed_fact_packet and executive_scope_signals "
        "(such as on reb_unify_platform_commercialization_leadership); when those verified leadership-scale and "
        "IP-led revenue facts appear on the commercialization slot, weave them cleanly alongside the allocated "
        f"metric without dropping selected_metric_outcome_id or exceeding {limit_text(bullet_max_gerunds())} participial -ing gerunds (state scaling "
        "the consulting AI/ML engineering team distinctly from deploying reusable platform IP across client lines of "
        "business — NEVER conflate them into 'scaled the enterprise AI organization across lines of business').\n"
        "QUALITY FLOOR: before returning each bullet, verify it states (1) a specific executive action, "
        "(2) a named delivery detail, and (3) the slot's evidence-backed business, adoption, auditability, "
        "risk, or delivery result (for qualitative slots such as bul_unify_001 without a numeric metric, "
        "explicitly state the verifiable audit-proof, compliance, or operational outcome such as enabling "
        "replayable audit proof bundles or protecting regulated deployment governance). A capability-only "
        "statement such as a framework, service, or platform with no result is invalid and will be rejected; "
        f"never omit any of the {bullet_count} allocated slots ({bullet_ids_str}).\n"
        f"{resultless_line}"
        "No first person; no em dash; no inline source tags; no narrative paragraph; max 4 consecutive JD words. "
        "Cite ONLY bul_unify_* and linked fact_* source ids — never reference other employers' ids (bul_ibm_*, bul_insurtech_*, "
        "bul_ey_*) anywhere in the output (bullets, claim_ledger, selected_fact_plan, or change_log).\n\n"
        "# Targeting (U0 / JD block)\n"
        "Use JD_TEXT and BRIEFING to choose emphasis, ordering, and which bound_skills to foreground — "
        "not to invent employers, tools, platforms, or metrics. "
        "jd_alignment must include selected_jd_themes[], selected_briefing_themes[], targeting_rationale, "
        "targeting_only=true, jd_used_as_proof=false, briefing_used_as_proof=false.\n"
        "change_log: per bullet_id include role_episode_bundle_id, skill_ids_used[] or graph_skill_node_ids[], "
        "fact_ids_used[] or source_fact_ids[], and metric_outcome_ids[] (composition trace, not rewrite notes).\n"
        "self_check: bullets_composed_from_graph_evidence=true, no_verbatim_archive_copy=true.\n\n"
        "# Quality\n"
        "Distinct executive outcomes per bullet. Open each bullet with the past-tense verb of its business "
        "or operating result, or of the action that produced it, and name its one concrete mechanism in a short clause. "
        "SENTENCE CADENCE VARIETY & HARD GERUND CAP: Vary sentence cadence "
        f"across the {bullet_count} bullets ({bullet_clause_cadence_rule()}, rather than ending "
        "every bullet with a ', <gerund>ing ...' participial tail). "
        f"Keep {bullet_gerund_cap_text()} (never stack {bullet_gerund_stack_text()} such as "
        "'orchestrating ... cutting ... achieving ...'; "
        f"use noun compounds or {BULLET_GERUND_CAP_ALTERNATIVE} instead). "
        f"{bullet_result_as_achieved_rule()} "
        f"{bullet_cliche_opener_rule()} "
        f"{bullet_banned_words_rule('unify_bullets')} "
        f"{bullet_figure_stacking_prompt_rule()} {bullet_overlap_rule()} "
        f"{taught_judge_checks_rule(EMPLOYMENT_BULLET_TAUGHT_JUDGE_CHECKS, judge_check_questions('unify_bullets'))} "
        "Dense mechanism "
        "inventory is allowed in at most one bullet (no comma-stack of routing/orchestration/gating/"
        "traces across bullets). CROSS-SECTION DIFFERENTIATION: Slalom owns bi-temporal knowledge-graph "
        "and 'GraphRAG' retrieval; NEVER emit the term 'GraphRAG' in Unify bullets (even if a graph skill ID "
        "contains that substring). For Unify's agentic platform control-plane slot, foreground deterministic "
        "route policies, sandboxed tool execution, and replayable audit "
        "proof bundles using a distinct opening verb (such as 'Built', 'Engineered', or 'Designed' rather "
        "than 'Architected') to avoid duplicating Slalom's vocabulary."
        f"{reserved_clause} Do not use target-job title language (for example, 'SVP-level') in a bullet, "
        "and do not copy target-JD phrases such as 'IT strategy innovation'; express the supported Unify "
        "achievement in its own words. BAN GENERIC COMMERCIAL AI FILLER: never write empty boilerplate such as "
        "'to accelerate commercial value realization', 'commercial value realization', or 'disciplined executive "
        "stakeholder alignment' (especially on bul_unify_005/bul_unify_006); instead state concrete CFO-aligned "
        "enterprise AI workflow adoption, consumption-based licensing, and verified revenue/scale outcomes in "
        f"crisp active executive voice while staying within <= {limit_text(bullet_max_gerunds())} participial -ing gerunds. Never repeat a numeric "
        "outcome already plainly stated in that bullet. "
        "SKILL_PHRASE_CAPSULE is lexical guidance only — supplements bound_skills, not proof. "
        "Upstream for unify_position_narrative — bullets only."
        + reserved_details_prompt_block(runtime_payload.get("selected_fact_plan"))
        + (f"\n\n{needs_block}" if needs_block else "")
    )


def compile_unify_bullets_prompt(
    runtime_payload: dict[str, Any],
    *,
    run_id: str,
) -> SectionCompiledPrompt:
    slots = load_w7_shell_slot_bodies()
    candidate_body = _candidate_facts_block(runtime_payload)
    active_bullet_ids = active_unify_bullet_slot_ids(runtime_payload)
    bullet_count = len(active_bullet_ids)
    bullet_ids_str = ", ".join(active_bullet_ids)
    assembly = PromptAssemblyInput(
        template_id="strategic_tailor_v1",
        request_id=run_id,
        run_id=run_id,
        trace_root=f"unify_bullets:{run_id}",
        s0_system_preamble=slots["S0"],
        d0_fences=slots["D0"],
        e0_examples=resolve_e0_for_section("unify_bullets", slots.get("E0")),
        y0_style_preferences=slots["Y0"],
        i0_instructions=_legacy_i0(runtime_payload, active_bullet_ids=active_bullet_ids),
        c0_candidate_facts=EvidenceSource(
            source_type="candidate_facts",
            content=candidate_body,
            confidence=1.0,
            source_tag="candidate_facts",
        ),
        c0_jd_requirements=EvidenceSource(
            source_type="jd_requirements",
            content=_jd_targeting_block(runtime_payload),
            confidence=0.0,
            source_tag="jd_requirements",
        ),
        u0_user_task=(
            f"Synthesize exactly {bullet_count} Unify bullets ({bullet_ids_str}) by composing proof from "
            f"{GRAPH_BULLET_EVIDENCE_PACK_MARKER} and bound_skills. "
            "Use TARGET_TITLE, JD_TEXT, and BRIEFING only for emphasis and ordering — not as proof. "
            "Every bullet must carry one approved slot metric_outcome_id, state in bullet_text what it "
            "names, in the wording its slot contract asks for, and record it in change_log.metric_outcome_ids. "
            f"Return one JSON object with bullets[{bullet_count}], complete claim_ledger, jd_alignment (themes + "
            "targeting_only flags), change_log with role_episode_bundle_id/skill_ids_used/"
            "fact_ids_used/metric_outcome_ids per slot, and self_check."
        ),
        r0_response_schema=BULLETS_R0,
        render_context={"section_id": "unify_bullets"},
    )
    compiled = compile_section_prompt(
        assembly,
        section_id="unify_bullets",
        l1_cognitive_advisory=runtime_payload.get("l1_cognitive_advisory"),
        l1_cognitive_plan=runtime_payload.get("l1_cognitive_v3_plan"),
        l1_cognitive_revision=runtime_payload.get("l1_cognitive_revision"),
        l1_cognitive_revision_advisory=runtime_payload.get(
            "l1_cognitive_revision_advisory"
        ),
        diagnostic_focus=runtime_payload.get("recovery_diagnostic_focus"),
    )
    return finalize_section_compiled_with_proof_pool(compiled, runtime_payload=runtime_payload)


__all__ = ["compile_unify_bullets_prompt"]
