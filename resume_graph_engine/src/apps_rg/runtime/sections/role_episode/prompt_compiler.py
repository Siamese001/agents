"""Prompt compilation and blocked provider fallback constructors for role-episode lanes."""
from __future__ import annotations

import json
import re
from types import SimpleNamespace
from typing import Any, Mapping

from apps_rg.runtime.contracts.prompt_validator_vocab_ssot import reserved_details_prompt_block
from apps_rg.runtime.contracts.prompt_validator_vocab_ssot import (
    BULLET_GERUND_CAP_ALTERNATIVE,
    BULLET_PROOF_BUSINESS_OUTCOME,
    BULLET_PROOF_QUANTIFIED_METRIC,
    BULLET_SIBLING_FIGURES_KEY,
    EMPLOYMENT_BULLET_TAUGHT_JUDGE_CHECKS,
    ROLE_NARRATIVE_TAUGHT_JUDGE_CHECKS,
    bullet_business_outcome_proof_rule,
    bullet_banned_words_rule,
    bullet_cliche_opener_rule,
    bullet_sibling_figures_rule,
    bullet_clause_cadence_rule,
    bullet_result_as_achieved_rule,
    bullet_figure_stacking_prompt_rule,
    bullet_unquantified_metric_note,
    bullet_resultless_slots_rule,
    resultless_bullet_slot_ids,
    experience_bullet_mandatory_proof,
    narrative_companion_opener_rule,
    narrative_descriptor_grounding_prompt_rule,
    narrative_opener_examples,
    slot_business_outcome,
    slot_own_intent,
    taught_judge_checks_rule,
)
from apps_rg.runtime.contracts.writer_limits_ssot import (
    bullet_gerund_cap_text,
    bullet_length_rule,
    bullet_overlap_rule,
    narrative_bullet_cosine_rule,
    narrative_length_rule,
)
from apps_rg.runtime.judges.judge_evidence_statements import judge_evidence_block
from apps_rg.runtime.judges.section_role_needs_block import render_writer_role_needs_block, section_role_needs
from apps_rg.runtime.validators.narrative_mechanical_x2 import narrative_refused_opening_words_rule
from apps_rg.runtime.judges.writer_taught_judge_checks import judge_check_questions, whole_resume_bullet_voice_rule
from apps_rg.runtime.providers.provider_contract import ProviderResult
from apps_rg.runtime.reasoning.employment_bullet_pool import (
    FINAL_BULLET_COUNT,
    REQUIRED_BULLET_IDS,
    build_employment_targeting_context,
    is_employment_bullet_lane,
)
from apps_rg.runtime.sections.section_product_shape_ssot import role_episode_narrative_min_words
from .judge_fact_packet import role_episode_judge_fact_packet
from .lane_config import (
    RoleEpisodeLaneConfig,
    _facts_from_plan,
    _role_header,
    resolve_role_episode_expected_bullet_count,
)

# Executive ownership verbs a role narrative may open with; the prompt suggests only those no
# companion bullet opens with (the overlap check fails a shared opening word).
ROLE_NARRATIVE_OPENER_EXAMPLES: tuple[str, ...] = (
    "Co-founded", "Owned", "Directed", "Steered", "Built", "Commercialized", "Drove", "Anchored", "Transformed",
)


def _allowed_role_episode_bundles(runtime_payload: dict[str, Any]) -> list[dict[str, Any]]:
    """The role-episode bundles this section's plan facts are bound to (the judges' evidence)."""
    ppm = runtime_payload.get("proof_pool_metadata") or {}
    plan_ids: set[str] = set()
    for fact in _facts_from_plan(runtime_payload.get("selected_fact_plan") or {}):
        plan_ids.update(str(fact.get(key) or "").strip() for key in ("fact_id", "role_episode_bundle_id"))
    plan_ids.discard("")
    return [
        b for b in (ppm.get("role_episode_bundles") or [])
        if isinstance(b, dict) and str(b.get("role_episode_bundle_id") or "").strip() in plan_ids
    ]


def _role_episode_context_block(runtime_payload: dict[str, Any]) -> str:
    """Verified statements of what the employer episode was, from the allowed bundles only.

    A context is shown only when an allowed fact's own text contains it: that text is what the
    judges and the descriptor gate read, so the writer is never handed a descriptor they lack.
    """
    fact_text = " ".join(
        re.sub(r"\s+", " ", str(value or ""))
        for fact in _facts_from_plan(runtime_payload.get("selected_fact_plan") or {})
        for value in ((fact.get("fact_anchor") or {}).get("resolved_raw_chunk"), fact.get("raw_chunk"), fact.get("claim_text"))
    )
    contexts: list[str] = []
    for bundle in _allowed_role_episode_bundles(runtime_payload):
        ctx = re.sub(r"\s+", " ", str(bundle.get("operating_context") or "")).strip()
        if ctx and ctx in fact_text and ctx not in contexts:
            contexts.append(ctx)
    if not contexts:
        return ""
    return "\n".join([
        "ROLE_EPISODE_CONTEXT (verified description of this employer episode; with ROLE_HEADER and the "
        "allowed facts, the only source for what kind of organization the employer was and who it served):",
        *[f"- {ctx}" for ctx in contexts],
    ])


_QUANTIFIED_METRIC_PROOF_NOTE = "MANDATORY: include this exact numeric metric proof in the bullet for this bundle"


def _allocated_proof_lines(alloc: Mapping[str, Any], *, bullet_lane: bool) -> list[str]:
    """The allocated metric and, on a bullet lane, the slot's one mandatory proof.

    Only a quantified metric is a bullet's mandatory metric proof. A metric that is a mechanism
    label is shown as a delivery detail, and the role episode's stated result is the proof.
    A narrative lane keeps its allocated-metric line as it was.
    """
    mid, mtxt = alloc.get("metric_outcome_id", ""), alloc.get("metric_text", "")
    kind, proof = alloc.get("proof_kind", ""), alloc.get("proof_text", "")
    lines: list[str] = []
    if mid or mtxt:
        note = (
            _QUANTIFIED_METRIC_PROOF_NOTE
            if kind == BULLET_PROOF_QUANTIFIED_METRIC or not bullet_lane
            else bullet_unquantified_metric_note(mtxt, proof)
        )
        lines.append(f"  allocated_metric_outcome_id: {mid} | metric_text: {mtxt} ({note})")
    if bullet_lane and kind == BULLET_PROOF_BUSINESS_OUTCOME and proof:
        lines.append(f"  {bullet_business_outcome_proof_rule(proof)}")
    if bullet_lane and (sibling_rule := bullet_sibling_figures_rule(alloc.get("sibling_figures"))):
        lines.append(f"  {sibling_rule}")
    return lines


def _allocation_proof_entry(row: Mapping[str, Any], *, metric_id_key: str, metric_text_key: str) -> dict[str, Any]:
    kind, proof = experience_bullet_mandatory_proof(row)
    return {
        "metric_outcome_id": str(row.get(metric_id_key) or row.get("metric_outcome_id") or "").strip(),
        "metric_text": str(row.get(metric_text_key) or row.get("metric_text") or "").strip(),
        "proof_kind": kind,
        "proof_text": proof,
        "sibling_figures": list(row.get(BULLET_SIBLING_FIGURES_KEY) or []),
    }


def _role_episode_evidence_block(
    runtime_payload: dict[str, Any],
    *,
    allowed_bundles_only: bool = False,
    bullet_lane: bool = True,
) -> str:
    """Proof-substrate block from role-episode bundles plus each allocated slot's mandatory proof.

    ``allowed_bundles_only`` (narrative lanes) lists just the bundles the plan facts are bound to:
    a narrative is judged against those facts alone, so the skill phrases of every other bundle of
    the role are descriptors it must not use. ``bullet_lane`` adds each bullet slot's mandatory proof.
    """
    ppm = runtime_payload.get("proof_pool_metadata") or {}
    bundles = ppm.get("role_episode_bundles") or []
    if allowed_bundles_only:
        bundles = _allowed_role_episode_bundles(runtime_payload) or bundles
    sfp = runtime_payload.get("selected_fact_plan") or {}
    alloc_by_root: dict[str, dict[str, Any]] = {}
    for row in (sfp.get("allocation_assignments") or sfp.get("assignments") or []):
        if isinstance(row, Mapping):
            rid = str(row.get("root_id") or row.get("role_episode_bundle_id") or "").strip()
            entry = _allocation_proof_entry(row, metric_id_key="metric_outcome_id", metric_text_key="metric_text")
            if rid and (entry["metric_outcome_id"] or entry["metric_text"] or (bullet_lane and entry["proof_kind"])):
                alloc_by_root[rid] = entry
    for row in (sfp.get("selected_metrics_detail") or []):
        if isinstance(row, Mapping):
            rid = str(row.get("root_id") or "").strip()
            entry = _allocation_proof_entry(row, metric_id_key="metric_id", metric_text_key="metric")
            if rid and (entry["metric_outcome_id"] or entry["metric_text"]) and rid not in alloc_by_root:
                alloc_by_root[rid] = entry
    if not bundles and not alloc_by_root:
        return ""
    lines = ["GRAPH_SKILL_EVIDENCE (use these bound skills only to choose and order allowed source_fact_ids; phrases are ranking vocabulary, NOT display-text authority; skill_id alone is not proof):"]
    seen_roots: set[str] = set()
    for bundle in bundles:
        if not isinstance(bundle, dict):
            continue
        rid = str(bundle.get("role_episode_bundle_id") or "").strip()
        seen_roots.add(rid)
        intent = slot_own_intent(sfp, rid, bundle.get("bullet_intent")).strip()
        outcome = slot_business_outcome(sfp, rid, str(bundle.get("claim_outcome") or "").strip())
        lines.append(f"- role_episode_bundle_id: {rid}" + (f" | intent: {intent}" if intent else ""))
        if outcome:
            lines.append(f"  graph_business_outcome: {outcome}")
        if rid in alloc_by_root:
            lines.extend(_allocated_proof_lines(alloc_by_root[rid], bullet_lane=bullet_lane))
        primary, optional = [], []
        for skill in bundle.get("bound_skills") or []:
            if not isinstance(skill, dict):
                continue
            phrases = [str(p).strip() for p in (skill.get("allowed_phrases") or []) if str(p).strip()]
            if phrases:
                entry = f"    {skill.get('skill_id')}: {', '.join(phrases)}"
                (primary if str(skill.get("activation_status") or "").upper() == "ACTIVE_CONFIRMED" else optional).append(entry)
        if primary:
            lines.extend(["  primary_skills (foreground these for source_fact_id selection):", *primary])
        if optional:
            lines.extend(["  optional_skills (use only for JD-relevant source_fact_id selection):", *optional])
    for rid, am in sorted(alloc_by_root.items()):
        if rid not in seen_roots:
            lines.extend([f"- role_episode_bundle_id: {rid}", *_allocated_proof_lines(am, bullet_lane=bullet_lane)])
    return "\n".join(lines)


def _compiled_prompt(cfg: RoleEpisodeLaneConfig, runtime_payload: dict[str, Any]) -> str:
    facts = _facts_from_plan(runtime_payload.get("selected_fact_plan") or {})
    # The writer is shown, word for word, every statement its judges read: the plan facts' full
    # chunks, the role header and scope evidence, and each bundle's episode evidence.
    header_for_judges = runtime_payload.get(cfg.header_key)
    judge_block = judge_evidence_block(
        role_episode_judge_fact_packet(
            runtime_payload.get("selected_fact_plan") or {},
            [str(x) for x in runtime_payload.get("allowed_fact_ids") or []],
            header_for_judges if isinstance(header_for_judges, Mapping) else None,
        ),
        bullet_lane=cfg.is_bullet_lane,
        role_needs_block=render_writer_role_needs_block(
            cfg.section_id, section_role_needs(cfg.section_id, runtime_payload.get("selected_fact_plan"))
        ),
    )
    fact_lines = [
        *(f"- {f.get('fact_id')}: cite this id for the statements listed under [{f.get('fact_id')}] below" for f in facts),
        judge_block,
    ]
    resultless_rule = (
        bullet_resultless_slots_rule(resultless_bullet_slot_ids(runtime_payload.get("selected_fact_plan")))
        if cfg.is_bullet_lane
        else ""
    )
    role_methodology = (
        "METHODOLOGY:\n"
        "- Bullets do the hard proof work: each bullet must carry one evidence-bound achievement, "
        "cite only allowed source_fact_ids, and avoid generic substitution.\n"
        "- Quality floor for every bullet: state a specific action, a named delivery detail, and the "
        "business, adoption, risk, or delivery result its evidence states for that work. A capability-only "
        "statement such as a framework, service, or platform with no result is invalid, and so is a result "
        "that no statement states.\n"
        + (f"- {resultless_rule}\n" if resultless_rule else "")
        + f"- {bullet_result_as_achieved_rule()}\n"
        f"- {bullet_cliche_opener_rule()}\n"
        + (f"- {bullet_banned_words_rule(cfg.section_id)}\n" if cfg.is_bullet_lane else "")
        + f"- HARD GERUND CAP: Keep {bullet_gerund_cap_text()} (never stack "
        "chains such as 'orchestrating ... cutting ... achieving ...'; use "
        f"{BULLET_GERUND_CAP_ALTERNATIVE} instead).\n"
        "- Narratives are the lightweight synthesis step above finalized bullets: turn accepted "
        "bullet themes into one higher-level role thesis. The narrative states why the role mattered; "
        "the bullets prove what was delivered.\n"
        "- Do not redo first-principles graph traversal in the narrative. Use the accepted bullet "
        "themes as primary synthesis context after finalization; the active proof pool and "
        "claim_ledger remain the only proof authority.\n"
        "- Prefer one clean executive through-line over a comma-packed list of bullet topics."
    )
    selected_plan_obj = runtime_payload.get("selected_fact_plan")
    expected_bullet_count = (
        resolve_role_episode_expected_bullet_count(
            cfg,
            facts=facts,
            selected_fact_plan=selected_plan_obj if isinstance(selected_plan_obj, dict) else None,
            allowed=list(runtime_payload.get("allowed_fact_ids") or []),
        )
        if cfg.is_bullet_lane
        else FINAL_BULLET_COUNT.get(cfg.section_id, 3)
    )
    companion_text = str(runtime_payload.get("companion_bullet_texts") or "").strip()
    companion_opener_rule = narrative_companion_opener_rule(companion_text)
    shape = (
        f"Return JSON with exactly {expected_bullet_count} bullets: "
        "{bullets:[{bullet_id, bullet_text, source_fact_ids, result_statement_id}], claim_ledger:[{claim_text, source_fact_ids}], "
        "jd_alignment:{targeting_only:true,jd_used_as_proof:false}}. Each bullet is a single "
        "proof-bearing achievement with action, delivery detail, and result; result_statement_id is the "
        "JUDGE_VISIBLE_EVIDENCE id (fact_id#n) of the one statement the bullet's figure comes from (empty "
        "when the bullet states no figure), and the work that bullet credits with that figure is the work "
        "that statement names; do not write a role summary "
        f"or narrative sentence in bullet form. {bullet_length_rule()} {bullet_overlap_rule()} "
        f"{bullet_figure_stacking_prompt_rule()} "
        f"{taught_judge_checks_rule(EMPLOYMENT_BULLET_TAUGHT_JUDGE_CHECKS, judge_check_questions(cfg.section_id))} {whole_resume_bullet_voice_rule()}"
        if cfg.is_bullet_lane
        else "Return JSON with narrative_sentence, claim_ledger:[{claim_text, source_fact_ids}], "
        "jd_alignment:{targeting_only:true,jd_used_as_proof:false}. The narrative is exactly one crisp, natural executive sentence "
        f"of {narrative_length_rule(min_words=role_episode_narrative_min_words(cfg.section_id))}, "
        f"in first-person-implied resume voice: MUST start with a natural executive ownership verb (e.g. {', '.join(narrative_opener_examples(ROLE_NARRATIVE_OPENER_EXAMPLES, companion_text))}) and NEVER start with 'Led', robotic AI filler ('Operationalized'), or a title fragment ('Senior Director ...', 'Co-Founder ...') or third-person subject. "
        f"{narrative_refused_opening_words_rule(cfg.section_id)} "
        f"{companion_opener_rule + ' ' if companion_opener_rule else ''}"
        "ROLE SCOPE FRAMING: Open directly with the distinct role charter, leadership scope, and operating context grounded in ROLE_HEADER and the allowed facts, framed toward the FIXED ROLE NEEDS listed with the evidence (name only the scope, client types, domains, programs, and operating models that ROLE_HEADER, ROLE_EPISODE_CONTEXT, or an allowed fact states — never name an operating model, workflow type, regulator, or engagement form that none of them mentions, and never add a mandate, purpose, or driver that no allowed fact states; leave companion-bullet mechanics to the bullets, NEVER echo the job title from ROLE_HEADER, NEVER use synthetic 'remit' or 'stewardship' boilerplate, NEVER inflate into firm-wide ownership, and never repeat companion bullet metrics) without echoing the companion bullets (leave policy-administration alignment, SOC 2/KMS/Guidewire mechanics, SCADA/outage specifics, migration waves, and bullet numbers to the companion bullets). "
        "NATURAL VOICE (ZERO AI FILLER OR KEYWORD DUMPS): Write crisp, first-pass-readable executive English. NEVER write a comma-stacked keyword list of four or more noun phrases, NEVER write synthetic '<Verb> the ... remit' or '... portfolio stewardship' phrasing, NEVER use unexpanded acronyms such as 'SOW' or 'HITL' (write out 'statement-of-work' and only mention 'human-in-the-loop' if entailed by the allowed facts), NEVER open with 'Operationalized', NEVER use vague consulting boilerplate ('an AI transformation charter', 'demanding operating environments', 'complex technology programs', 'complex technical requirements', 'complex technology priorities', 'measurable business value', 'measurable outcomes', 'novel systems', 'durable client value', 'strategic workflow initiatives', 'high-stakes client workflows', 'reducing barriers to enterprise cloud execution', or 'establishing governance discipline') without concrete AI/governance scope, never stack participial tails (', connecting ... while ...'), and never write practice-leadership-only filler without concrete scope and outcome. "
        "Do NOT repeat numeric metrics from the companion bullets (e.g. 100%, 2.8M+, 7 waves) and do NOT list bullet phrases in a comma-packed inventory; the role's own team size that ROLE_SCOPE lists is not a bullet metric. "
        "Do NOT inject ungrounded JD buzzwords such as 'governed decisioning' or 'frontier AI' as experience claims (stay strictly inside the verified role facts). "
        f"{narrative_bullet_cosine_rule()} "
        f"{narrative_descriptor_grounding_prompt_rule()} "
        f"{taught_judge_checks_rule(ROLE_NARRATIVE_TAUGHT_JUDGE_CHECKS, judge_check_questions(cfg.section_id))}"
    )

    header_obj = runtime_payload.get(cfg.header_key) if isinstance(runtime_payload.get(cfg.header_key), dict) else {}
    header_block = (
        f"ROLE_HEADER (read-only employer scope context — do NOT open the sentence with a title fragment): "
        f"title={header_obj.get('title') or ''}; "
        f"employer={header_obj.get('employer') or cfg.employer_label}; "
        f"dates={header_obj.get('start_date') or ''} to {header_obj.get('end_date') or ''}"
        if not cfg.is_bullet_lane
        else ""
    )
    companion_block = (
        f"ACCEPTED_COMPANION_BULLETS (READ_ONLY_SYNTHESIS_CONTEXT — DO NOT COPY PHRASES, OPENERS, OR METRICS):\n{companion_text}"
        if (not cfg.is_bullet_lane and companion_text) else ""
    )
    ppm = runtime_payload.get("proof_pool_metadata") or {}
    evidence_block = (
        _role_episode_evidence_block(
            runtime_payload,
            allowed_bundles_only=not cfg.is_bullet_lane,
            bullet_lane=cfg.is_bullet_lane,
        )
        if ppm.get("role_episode_bundle_consumption")
        else ""
    )
    context_block = "" if cfg.is_bullet_lane else _role_episode_context_block(runtime_payload)
    focus = str(runtime_payload.get("recovery_diagnostic_focus") or "").strip()
    focus_block = f"<RECOVERY_DIAGNOSTIC_FOCUS>\n{focus}\n</RECOVERY_DIAGNOSTIC_FOCUS>" if focus else ""
    from apps_rg.runtime.reasoning.CareerThesisAlignmentAgent import format_career_thesis_u0_block
    thesis_block = format_career_thesis_u0_block(runtime_payload, section_id=cfg.section_id)
    ownership_block = reserved_details_prompt_block(runtime_payload.get("selected_fact_plan")).strip()
    if evidence_block:
        from apps_rg.runtime.sections.executive_summary_pa import format_jd_targeting_block
        jd_block = format_jd_targeting_block(
            target_title=str(runtime_payload.get("target_title") or ""),
            target_company=str(runtime_payload.get("target_company") or ""),
            jd_text=str(runtime_payload.get("jd_text") or ""),
            briefing=str(runtime_payload.get("briefing") or ""),
            graph_proof_pool_mode=True,
        )
        instruction = (
            "Use JD_TEXT and BRIEFING only to choose emphasis, ordering, and allowed source_fact_ids "
            "for the target role — NOT to create display claim wording, employers, tools, or metrics. "
            "Compose each bullet as a complete, single-sentence executive achievement starting with a strong past-tense executive action verb "
            "(e.g., Architected, Directed, Implemented, Aligned, Modernized, Integrated, Delivered, Founded, Co-founded), "
            "stating the bundle's concrete delivered capability and the slot's MANDATORY proof in GRAPH_SKILL_EVIDENCE "
            "(its quantified metric_text, or its mandatory_result; a metric_text marked as a delivery detail names what was built, never the result). "
            "OUTCOME TIE-BACK: Every bullet must prove what was concretely built or delivered AND the business, commercial, accuracy, adoption, or risk-reduction outcome the evidence states; "
            "tie an outcome to the work that produced it only as JUDGE_VISIBLE_EVIDENCE states it (RESULT BINDING), and never present two workstreams or two statements as cause and effect. "
            f"SENTENCE CADENCE VARIETY & HARD GERUND CAP: Vary clause structures across the bullet set ({bullet_clause_cadence_rule()}; "
            "do not end every bullet with an identical ', <gerund>ing ...' participial tail). "
            f"Keep {bullet_gerund_cap_text()} (never stack chains such as 'orchestrating ... cutting ... achieving ...'; use {BULLET_GERUND_CAP_ALTERNATIVE} instead). "
            "EXECUTIVE REGISTER: Frame every bullet at C-suite/SVP engineering and client-delivery level; name the capability a component count stands for "
            "instead of listing internal package, server or gate counts or low-level database file internals (e.g. SQLite WAL, FTS5, 119-package, 32 readiness gates, "
            "Dirichlet-Laplace, Universal Write Gateway). "
            "Every claim MUST cite only allowed source_fact_ids. targeting_only=true; jd_used_as_proof=false."
            if cfg.is_bullet_lane
            else "Use JD_TEXT, BRIEFING, GRAPH_SKILL_EVIDENCE, ROLE_HEADER, ROLE_EPISODE_CONTEXT, and ACCEPTED_COMPANION_BULLETS to write "
            "one crisp, natural executive sentence grounded in the candidate's allowed graph bundles: "
            "anchor the role's concrete executive remit and operating context (organizational/charter ownership from ROLE_HEADER "
            "and allowed facts — name only the scope, client types, domains, programs, and operating models that ROLE_HEADER, ROLE_EPISODE_CONTEXT, or an allowed fact states, never one that none of them mentions; do not repeat companion bullet mechanics, echo the ROLE_HEADER title, use synthetic 'remit' or 'stewardship' boilerplate, stack four-item keyword inventories, use unexpanded acronyms ('SOW', 'HITL'), repeat bullet metrics, or claim firm-wide ownership), framed toward the FIXED ROLE NEEDS listed with the evidence; state a business or "
            "regulatory purpose only in the terms an allowed fact states it, and never add a mandate, purpose, or driver that no allowed fact states. Write in plain executive English (zero 'Operationalized' openers, zero ungrounded JD buzzwords "
            "like 'governed decisioning', zero vague boilerplate like 'an AI transformation charter', 'demanding operating "
            "environments', 'complex technology programs', 'complex technical requirements', 'measurable business value', "
            "'novel systems', 'durable client value', 'strategic workflow initiatives', or 'reducing barriers to enterprise cloud "
            "execution', zero stacked participial tails). Do NOT copy verbatim "
            "fact claim_text lists or companion bullet metrics; retain graph anchor vocabulary across cited "
            f"source_fact_ids. {narrative_bullet_cosine_rule()} "
            "targeting_only=true; jd_used_as_proof=false."
        )
        return "\n".join([b for b in [focus_block, thesis_block, f"Section: {cfg.section_id}", header_block, context_block, role_methodology, instruction, jd_block, evidence_block, companion_block, ownership_block, shape, "Allowed facts (claim proof — source_fact_ids must cite only these):", *fact_lines] if b])

    return "\n".join([b for b in [focus_block, thesis_block, f"Section: {cfg.section_id}", header_block, context_block, role_methodology, "Use only source_fact_ids from the allowed facts below. Do not use JD or briefing as claim proof.", companion_block, ownership_block, shape, "Allowed facts:", *fact_lines] if b])


def _prompt_object(prompt_text: str, *, run_id: str, prompt_hash: str) -> SimpleNamespace:
    return SimpleNamespace(
        request_id=run_id,
        run_id=run_id,
        compilation_hash=prompt_hash,
        system_preamble="You are an apps_rg section generator. Emit compact JSON only.",
        user_instruction=prompt_text,
        prompt_blocks=(
            SimpleNamespace(role="system", content="You are an apps_rg section generator. Emit compact JSON only."),
            SimpleNamespace(role="user", content=prompt_text),
        ),
    )


def _blocked_provider_result(provider: str, message: str, *, model: str = "") -> ProviderResult:
    return ProviderResult(
        provider_requested=provider,
        provider_attempted=False,
        provider_available=False,
        exact_provider_error=message,
        runtime_generation_status="BLOCKED",
        model=model,
        raw_model_output="",
        provider_response=None,
    )

