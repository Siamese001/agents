"""IBM bullets: PA compile via section_prompt_adapter.

W1 (Bullet Proof Bundle Redesign): IBM now uses ORGANIC_FROM_GRAPH_BUNDLE treatment.
C0 emits GRAPH_BULLET_EVIDENCE_PACK with bound_skills + proof_atoms (mechanism_vocab,
locked_metrics, domain). claim_text prose is never injected into C0.

W11-M4B SSOT: apps_rg.runtime.sections.ibm_bullets_pa."""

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
    employer_team_relation_rule,
    taught_judge_checks_rule,
)
from apps_rg.prompt_assembly.e0_examples import resolve_e0_for_section
from apps_rg.runtime.bindings.section_prompt_adapter import SectionCompiledPrompt, compile_section_prompt
from apps_rg.runtime.contracts.prompt_validator_vocab_ssot import reserved_details_prompt_block
from apps_rg.runtime.contracts.writer_limits_ssot import bullet_gerund_cap_text, bullet_gerund_stack_text, bullet_overlap_rule
from apps_rg.runtime.dispatch.input_authority_prompt_block import finalize_section_compiled_with_proof_pool
from apps_rg.runtime.judges.writer_taught_judge_checks import judge_check_questions, whole_resume_bullet_voice_rule
from apps_rg.runtime.dispatch.unify_ibm_pa_common import (
    BULLETS_R0,
    load_w7_shell_slot_bodies,
)
from apps_rg.runtime.sections.executive_summary_pa import format_jd_targeting_block
from apps_rg.runtime.sections.ibm_role_episode_evidence import (
    IBM_ROLE_EPISODE_EVIDENCE_MARKER,
    format_ibm_role_episode_evidence_pack,
)
from apps_rg.runtime.validators.ibm_bullets_x2 import IBM_BULLET_IDS

GRAPH_BULLET_EVIDENCE_PACK_MARKER = IBM_ROLE_EPISODE_EVIDENCE_MARKER


def _legacy_i0(
    runtime_payload: dict[str, Any],
    active_bullet_ids: tuple[str, ...] = IBM_BULLET_IDS,
) -> str:
    header = runtime_payload["ibm_header"]
    bullet_ids_str = ", ".join(active_bullet_ids)
    bullet_count = len(active_bullet_ids)
    resultless_rule = bullet_resultless_slots_rule(resultless_bullet_slot_ids(runtime_payload.get("selected_fact_plan")))
    resultless_line = f"{resultless_rule}\n" if resultless_rule else ""
    return (
        "<!-- UNIFY_IBM_PROMPT_CORE_LAW_V3 — section I0; X2 gate IDs in PRODUCT_SHAPE only -->\n\n"
        "# Role\n"
        f"Compose {bullet_count} IBM employment bullets ({bullet_ids_str}) for enterprise AI platform targets "
        f"from {GRAPH_BULLET_EVIDENCE_PACK_MARKER} (graph-bound skills + structured proof atoms). "
        "Proof and targeting: pa_proof_binding_v1 + pa_targeting_only_v1 (pa_core_law_v1.yaml). "
        f"C0 {bullet_ids_str} only; no Unify, InsurTech, EY, education, certification, or early-career facts. "
        "Base resume JSON is not in C0 — do not copy or paraphrase prior IBM bullet wording.\n\n"
        "# Output\n"
        "RAW JSON only ({ ... }); required keys: bullets, selected_fact_plan, claim_ledger, jd_alignment, "
        "gap_notes, change_log, self_check.\n\n"
        "# Read-only header\n"
        f"company={header['employer']}; title={header['title']}; location={header['location']}; "
        f"dates={header['start_date']} to {header['end_date']}. Never rewrite header fields.\n\n"
        "# Bullets\n"
        f"Exactly {bullet_count} bullets; bullet_id {bullet_ids_str} (never B1/B2). "
        "Each bullet: bullet_id, bullet_text, has_metric, metric_raw, source_fact_ids, result_statement_id "
        "(the JUDGE_VISIBLE_EVIDENCE id, fact_id#n, of the one statement the bullet's figure comes from; empty "
        "when the bullet states no figure; the work the bullet credits with that figure is the work that "
        "statement names). "
        "Organic generation: bullet_text must be newly written executive prose from bound_skills + "
        "proof_atoms only — do not reuse IBM base-resume bullet templates. "
        "Authenticity: material claims bind to allowed_source_fact_ids; every technical mechanism MUST be one "
        "that the slot's bound_skills.allowed_phrases or raw_chunk/slot_fact_story atoms name, said in plain words — "
        "NEVER invent or extrapolate ungrounded technical sub-phrases (for example, 'dimensional BI semantic views', "
        "'metadata lineage controls', or 'semantic layer') unless the slot's evidence names them in its "
        "verbatim_grounding_anchor or bound_skills.allowed_phrases. "
        "claim_ledger: one row per bullet; claim_text non-empty after trim; source_fact_ids must match "
        "ALLOWED_SOURCE_FACT_IDS exactly.\n"
        f"POOL: each PROVIDER_MODEL path emits a full {bullet_count}-bullet set with semantically distinct framing; "
        "Claude selector picks best variant per bul_ibm_* slot. "
        "Metrics are expected when the graph supplies differentiated allowed_metric_outcome_ids; "
        "do not under-surface approved graph metrics. Metrics allowed only when bound to "
        "allowed_metric_outcome_ids from role episode bundles. Approved IBM metric examples include "
        "metric_ibm_20pct_joint_revenue_growth, metric_ibm_stress_test_cycle_weeks_to_hours, "
        "metric_ibm_budget_portfolio_bi_views, and metric_ibm_value_realization_account_reviews. "
        "Forbidden: unapproved held-value, overload, ARR, or generic cost-savings metrics.\n"
        "METRIC SURFACING (PROMOTABLE metrics only): when a bullet's selected_fact_plan fact has "
        "has_metric=true AND its metric binds a promotable metric_outcome_id, the bullet_text MUST "
        "state that metric's figure exactly (a metric with no figure is stated word for word, in the approved sentence its slot gives), inside the SAME single sentence (never append the metric "
        "as a second sentence). Do NOT write a qualitative bullet that drops its own approved metric. "
        "Example: a slot bound to metric_ibm_20pct_joint_revenue_growth must state '20%'; "
        "a slot bound to metric_ibm_stress_test_cycle_weeks_to_hours must state its approved result in the approved "
        "sentence its slot gives, word for word, 'weeks to hours' included. "
        "This rule NEVER applies to forbidden/HOLD figures: even if a fact carries one, "
        "write that bullet qualitatively with NO numeric figure. "
        "Mirror promotable metric_raw figures exactly; set has_metric=true and bind metric_outcome_ids.\n"
        "QUALITY FLOOR: before returning each bullet, verify it states (1) a specific executive action, "
        "(2) a named delivery detail, and (3) an evidence-backed business, adoption, risk, or delivery "
        "result that the slot's own evidence states (for qualitative bullets where has_metric=false, state "
        "the slot's verified_result_without_figure in words, or the outcome a statement of the slot's evidence "
        "gives; never present a consideration, goal or deliverable as an achieved result). "
        "A capability-only statement such as a framework, service, or platform with no result is "
        "invalid and will be rejected.\n"
        f"{resultless_line}"
        "GATED-METRIC BAN: NEVER emit a metric whose outcome_id is only *_gated / unconfirmed. "
        "If a savings/efficiency figure is not bound to a confirmed promotable metric_outcome_id, "
        "write that bullet qualitatively with NO numeric figure.\n"
        "PER-SLOT COMPOSITION BINDING: each bul_ibm_NNN bullet_text MUST restate the core activity of "
        "ITS OWN graph_bundle_story from IBM_ROLE_EPISODE_EVIDENCE_PACK. NEVER borrow another "
        "slot's activity, technology, or metric; "
        "NEVER lift a metric from SKILL_PHRASE_CAPSULE guidance — capsule phrases are vocabulary, not claims. "
        "EXACTLY ONE sentence per bullet (one terminal period at the very end — never two sentences). "
        "Every bullet names at least one concrete mechanism, platform, or technology. "
        "No first person; no em dash; no inline source tags; no narrative paragraph; max 4 consecutive JD words. "
        "Cite ONLY bul_ibm_* ids — never reference any non-IBM id anywhere in the output (bullets, claim_ledger, "
        "selected_fact_plan, or change_log): not bul_unify_*, bul_insurtech_*, bul_ey_*, nor "
        "fact_engineering_platform_* (those are Unify facts).\n\n"
        "# Positioning\n"
        "IBM story (career-phase truth): cloud modernization, AWS/hyperscaler engineering, ML/analytics "
        "solutioning, AND pre-sales/GTM solution leadership — the IBM phase blends platform delivery with "
        "commercial engagement (technical pre-sales, client portfolio growth, alliance "
        "revenue). Write each bullet to ITS OWN slot fact's story: a GTM/pre-sales fact yields a "
        "commercial-engineering bullet (do NOT recast it as pure platform delivery); a platform fact yields "
        "a platform bullet. For internal enterprise AI leadership targets (non-partner roles such as VP/Head "
        "of AI, CAIO, or regulated insurance/banking AI leadership), foreground transferable regulated "
        "banking and insurance AI/ML decision systems, CCAR/credit risk analytics, cloud modernization, "
        "and 99.9% production reliability — avoid skewing multiple bullets toward external AWS Partner "
        "co-sell or SI/ISV channel motions unless explicitly allocated. "
        "SENTENCE CADENCE VARIETY & HARD GERUND CAP: Vary sentence cadence across the "
        f"{bullet_count} bullets ({bullet_clause_cadence_rule()}, "
        "rather than ending every bullet with a ', <gerund>ing ...' participial tail). "
        f"Keep {bullet_gerund_cap_text()} (never stack {bullet_gerund_stack_text()} such as "
        "'orchestrating ... cutting ... achieving ...'; "
        f"use noun compounds or {BULLET_GERUND_CAP_ALTERNATIVE} instead). "
        f"{bullet_result_as_achieved_rule()} "
        f"{bullet_cliche_opener_rule()} "
        f"{bullet_banned_words_rule('ibm_bullets')} "
        f"{bullet_figure_stacking_prompt_rule()} {bullet_overlap_rule()} "
        f"{taught_judge_checks_rule(EMPLOYMENT_BULLET_TAUGHT_JUDGE_CHECKS, judge_check_questions('ibm_bullets'))} "
        f"{whole_resume_bullet_voice_rule()} "
        f"{employer_team_relation_rule('ibm_bullets')} "
        "Regulatory lineage (Basel/CCAR) belongs to the EY phase — NOT the IBM story. "
        "NOT the Unify agentic-platform story either.\n"
        "Forbidden Unify/runtime vocab: the BANNED WORDS list above.\n\n"
        "# Targeting (U0 / JD block)\n"
        "Use JD_TEXT and BRIEFING to choose emphasis, ordering, and which bound_skills to foreground — "
        "not to invent employers, tools, platforms, or metrics. "
        "jd_alignment must include selected_jd_themes[], selected_briefing_themes[], targeting_rationale, "
        "targeting_only=true, jd_used_as_proof=false, briefing_used_as_proof=false.\n"
        "change_log: per bullet_id include role_episode_bundle_id, graph_skill_node_ids[], "
        "fact_ids_used[], and metric_outcome_ids[] when has_metric=true.\n"
        "self_check: bullets_composed_from_role_episode_bundles=true, "
        "no_verbatim_base_resume_copy=true, no_archive_prose_copy=true."
        + reserved_details_prompt_block(runtime_payload.get("selected_fact_plan"))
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
    thesis_block = format_career_thesis_u0_block(runtime_payload, section_id="ibm_bullets")
    return f"{base}\n\n{thesis_block}" if thesis_block else base


def compile_ibm_bullets_prompt(
    runtime_payload: dict[str, Any],
    *,
    run_id: str,
) -> SectionCompiledPrompt:
    plan = runtime_payload.get("selected_fact_plan") or {}
    plan_facts = [
        str(f.get("fact_id") or "").strip()
        for f in (plan.get("facts") or [])
        if isinstance(f, dict) and str(f.get("fact_id") or "").strip().startswith("bul_ibm_")
    ]
    active_bullet_ids = tuple(plan_facts) if plan_facts else IBM_BULLET_IDS

    slots = load_w7_shell_slot_bodies()
    c0_body = format_ibm_role_episode_evidence_pack(runtime_payload, section_id="ibm_bullets")
    assembly = PromptAssemblyInput(
        template_id="strategic_tailor_v1",
        request_id=run_id,
        run_id=run_id,
        trace_root=f"ibm_bullets:{run_id}",
        s0_system_preamble=slots["S0"],
        d0_fences=slots["D0"],
        e0_examples=resolve_e0_for_section("ibm_bullets", slots.get("E0")),
        y0_style_preferences=slots["Y0"],
        i0_instructions=_legacy_i0(runtime_payload, active_bullet_ids=active_bullet_ids),
        c0_candidate_facts=EvidenceSource(
            source_type="candidate_facts",
            content=c0_body,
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
            f"Synthesize exactly {len(active_bullet_ids)} IBM bullets ({', '.join(active_bullet_ids)}) by composing proof from "
            f"{GRAPH_BULLET_EVIDENCE_PACK_MARKER} and bound_skills. "
            "Use TARGET_TITLE, JD_TEXT, and BRIEFING only for emphasis and ordering — not as proof. "
            f"Return one JSON object with bullets[{len(active_bullet_ids)}], complete claim_ledger, jd_alignment (themes + "
            "targeting_only flags), change_log with graph_skill_node_ids/fact_ids_used per slot, and self_check."
        ),
        r0_response_schema=BULLETS_R0,
        render_context={"section_id": "ibm_bullets"},
    )
    compiled = compile_section_prompt(
        assembly,
        section_id="ibm_bullets",
        l1_cognitive_advisory=runtime_payload.get("l1_cognitive_advisory"),
        l1_cognitive_plan=runtime_payload.get("l1_cognitive_v3_plan"),
        l1_cognitive_revision=runtime_payload.get("l1_cognitive_revision"),
        l1_cognitive_revision_advisory=runtime_payload.get(
            "l1_cognitive_revision_advisory"
        ),
        diagnostic_focus=runtime_payload.get("recovery_diagnostic_focus"),
    )
    return finalize_section_compiled_with_proof_pool(compiled, runtime_payload=runtime_payload)


__all__ = ["compile_ibm_bullets_prompt"]
