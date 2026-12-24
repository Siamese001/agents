"""Unify narrative: PA compile via section_prompt_adapter (W7 mechanical).

Prompt semantics: accepted companion bullets are the primary synthesis input for the role capstone;
C0 remains proof/provenance, and JD requirements remain targeting only.
Compile failures propagate (no inline fallback).

W11-M4B SSOT: apps_rg.runtime.sections.unify_narrative_pa."""

from __future__ import annotations

from typing import Any

from apps_rg.prompt_assembly.contracts import EvidenceSource, PromptAssemblyInput
from apps_rg.prompt_assembly.e0_examples import resolve_e0_for_section
from apps_rg.runtime.bindings.section_prompt_adapter import SectionCompiledPrompt, compile_section_prompt
from apps_rg.runtime.contracts.prompt_validator_vocab_ssot import (
    ROLE_NARRATIVE_TAUGHT_JUDGE_CHECKS,
    narrative_companion_opener_rule,
    narrative_opener_examples,
    reserved_details_prompt_block,
    taught_judge_checks_rule,
    text_opening_word,
)
from apps_rg.runtime.judges.section_role_needs_block import writer_role_needs_text
from apps_rg.runtime.judges.writer_taught_judge_checks import judge_check_questions
from apps_rg.runtime.dispatch.input_authority_prompt_block import finalize_section_compiled_with_proof_pool
from apps_rg.runtime.sections.executive_summary_pa import format_selected_facts_for_c0
from apps_rg.runtime.contracts.writer_limits_ssot import narrative_bullet_cosine_rule, narrative_length_rule, role_narrative_comma_rule
from apps_rg.runtime.dispatch.unify_ibm_pa_common import (
    NARRATIVE_R0,
    jd_non_proof_block,
    load_w7_shell_slot_bodies,
)


def _canonical_unify_facts_c0(runtime_payload: dict[str, Any]) -> str:
    facts = list((runtime_payload.get("selected_fact_plan") or {}).get("facts") or [])
    raw_allowed = runtime_payload.get("allowed_fact_ids")
    if isinstance(raw_allowed, list) and raw_allowed:
        allowed_ids = [str(x) for x in raw_allowed]
    else:
        allowed_ids = [str(f.get("fact_id") or "") for f in facts if f.get("fact_id")]

    # Annotate base-resume narrative facts as calibration only (not organic proof authority).
    # These facts are included for seniority/voice calibration and must not be copied,
    # paraphrased, or used as organic proof for the generated narrative.
    _BASE_NARRATIVE_PREFIX = "unify_narrative_base_"
    annotated_facts: list[dict[str, Any]] = []
    base_calibration_lines: list[str] = []
    for fact in facts:
        fid = str(fact.get("fact_id") or "")
        if fid.startswith(_BASE_NARRATIVE_PREFIX):
            ct = str(fact.get("claim_text") or "").strip()
            if ct:
                base_calibration_lines.append(f"- {fid}: {ct}")
        else:
            annotated_facts.append(fact)

    base_block = ""
    if base_calibration_lines:
        base_block = (
            "\n\nUNIFY_NARRATIVE_BASE_CALIBRATION (seniority/voice baseline only — NOT proof; "
            "do not copy, paraphrase, or hydrate from this text):\n"
            + "\n".join(base_calibration_lines)
        )

    core = format_selected_facts_for_c0(annotated_facts, allowed_ids)

    episode_block = ""
    pp_meta = runtime_payload.get("proof_pool_metadata") if isinstance(runtime_payload.get("proof_pool_metadata"), dict) else {}
    if pp_meta.get("role_episode_bundle_consumption") and pp_meta.get("unify_role_episode_section_packet"):
        try:
            from apps_rg.runtime.sections.unify_role_episode_evidence import (
                format_unify_role_episode_evidence_pack,
            )

            episode_block = "\n\n" + format_unify_role_episode_evidence_pack(
                runtime_payload, section_id="unify_narrative"
            )
        except (OSError, ValueError, TypeError):  # guardian: allow-default-fallback -- episode pack optional boundary
            episode_block = ""

    return core + base_block + episode_block


# Substantive openers the Unify narrative prompt suggests (none is a gate-forbidden mechanical
# opener); it names only those no accepted companion bullet opens with.
UNIFY_NARRATIVE_SUBSTANTIVE_OPENERS: tuple[str, ...] = (
    "Owned", "Drove", "Directed", "Anchored", "Stewarded", "Championed", "Established", "Originated",
)
# Good-pattern examples; a prompt shows only those whose opener no companion bullet uses.
_UNIFY_NARRATIVE_GOOD_EXAMPLES: tuple[tuple[str, str], ...] = (
    (
        "Good",
        "Owned Unify Consulting's governed agentic AI platform as SVP Engineering, guiding "
        "roadmap direction, engineering organization growth, and commercial adoption across regulated financial institutions.",
    ),
    (
        "Good alt",
        "Directed Unify Consulting's agentic AI platform charter and engineering organization, aligning "
        "runtime architecture with commercial P&L stewardship for regulated financial-services clients.",
    ),
)


def _good_examples(companion_text: str) -> str:
    allowed = set(narrative_opener_examples([text for _, text in _UNIFY_NARRATIVE_GOOD_EXAMPLES], companion_text))
    return "".join(f"{label}: {text}\n" for label, text in _UNIFY_NARRATIVE_GOOD_EXAMPLES if text in allowed)


def _legacy_i0(runtime_payload: dict[str, Any], companion_text: str = "") -> str:
    header = runtime_payload["unify_header"]
    dep_status = str(runtime_payload.get("companion_unify_bullets_status") or "UNKNOWN")
    dep_reason = str(runtime_payload.get("companion_unify_bullets_reason") or "")
    # Literal source anchor for prompt/gate consistency tests: "partner co-sell motions".
    return (
        "<!-- UNIFY_IBM_PROMPT_CORE_LAW_V3 — section I0; X2 gate IDs in PRODUCT_SHAPE only -->\n\n"
        "# Role\n"
        "Write exactly ONE Unify Consulting role capstone sentence above six finalized bullets. "
        "This is a lightweight synthesis step: turn the accepted bullet themes into a higher-level role thesis. "
        "Do not redo first-principles graph selection; the finalized bullets already carry the hard proof work. "
        "The narrative states why the role mattered; the bullets prove what was delivered. "
        "pa_proof_binding_v1 + pa_targeting_only_v1 (pa_core_law_v1.yaml).\n\n"
        "# North star (summarize accepted bullets; stay inside C0 unify_narrative_base_* and bul_unify_*)\n"
        "Executive role scope, as ROLE_HEADER and the allowed facts state it: SVP Engineering ownership of Unify Consulting's agentic AI "
        "platform roadmap, engineering organization growth, and commercial operating charter for regulated "
        "financial institutions — framing the leadership scope above the granular mechanisms proved in the bullets.\n\n"
        "# Output\n"
        "RAW JSON only: first character {, last character }. No markdown code fences, no commentary before or "
        "after the JSON object (deterministic gate x2_json_parse_valid rejects fenced output). "
        "Keys: narrative_sentence, selected_fact_plan, claim_ledger, jd_alignment, gap_notes, change_log, self_check. "
        "All self_check counts and metrics must be strict numeric digits (e.g. 39, not spelled-out words).\n"
        "claim_ledger: non-empty claim_text and source_fact_ids from ALLOWED_SOURCE_FACT_IDS only.\n"
        "jd_alignment: selected_jd_themes, selected_briefing_themes (non-empty when briefing present), targeting_rationale, "
        "jd_used_as_proof:false, briefing_used_as_proof:false, companion_context_used_as_proof:false.\n\n"
        f"# Dependency\n"
        f"companion_unify_bullets_status={dep_status}; reason={dep_reason}. "
        "If not ACCEPTED_FINALIZED, record gap in gap_notes/self_check — do not fabricate production narrative.\n\n"
        f"# Header\n"
        f"employer={header['employer']}; title={header['title']}; location={header['location']}; "
        f"dates={header['start_date']} to {header['end_date']}. Unify Consulting once; never candidate name.\n"
        "No IBM, InsurTech, EY, education, certification, early-career facts.\n\n"
        "# Companion synthesis (HARD GATE x2_no_companion_ngram_copy)\n"
        "Use ACCEPTED_UNIFY_BULLETS as the source of themes, but the narrative_sentence MUST NOT contain ANY run "
        "of four consecutive words (case-insensitive) that also appears in those bullets. Summarize the role arc "
        "at a higher level of abstraction and re-express shared concepts with different word order and synonyms. "
        "Known recurring overlaps to AVOID verbatim: \"platform roadmap and commercialization\", "
        "\"partner co-sell motions\", "
        "\"bespoke client delivery into reusable\", \"converting bespoke delivery into\", \"reusable IP and scalable "
        "platform services\", \"for Fortune 500 financial institutions\", \"Fortune 500 financial\" (rename the "
        "client base — e.g. 'regulated enterprise clients'). "
        "Prefer crisp executive framing grounded in the allowed facts: SVP Engineering charter, platform roadmap "
        "ownership, ML engineering organization scaling (qualitative, no bullet digits, except a team size a ROLE_SCOPE block gives this sentence), regulated financial-services "
        "scope, and commercial platform stewardship — rather than echoing bul_unify_005's bespoke-to-reusable-services "
        "recap or buzzword phrases like 'industrialized', 'commercial engine', or 'durable platform economics' "
        "(use partner-channel enablement or alliance distribution ONLY when partner co-sell is explicitly present in ACCEPTED_UNIFY_BULLETS; "
        "NEVER mention partner-channel enablement, partner enablement, or alliances if absent from ACCEPTED_UNIFY_BULLETS and ALLOWED_FACT_PACKET), "
        "with distinct word order.\n\n"
        "# Shape\n"
        f"One crisp sentence; {narrative_length_rule()}; {role_narrative_comma_rule()}; no bullets; third person; no em dash; no inline tags.\n"
        "ROLE SCOPE & NATURAL VOICE LAW: Open directly with the role's executive scope at Unify "
        "Consulting as the allowed facts state it, never a mandate or purpose no allowed fact states (leadership charter, engineering organization scope, regulated financial-services domain, and "
        "commercial platform direction) readable on first pass. NEVER open with AI filler verbs like 'Operationalized', "
        "'Industrialized', 'Leveraged', or 'Catalyzed'; NEVER stack participial tails (', using ... that strengthened ... "
        "across ...'); and NEVER repeat the word 'enterprise' twice in one sentence.\n"
        "Prefer one clean executive through-line over a comma-packed list of mechanisms. "
        f"{taught_judge_checks_rule(ROLE_NARRATIVE_TAUGHT_JUDGE_CHECKS, judge_check_questions('unify_narrative'))}\n"
        f"{narrative_bullet_cosine_rule()} "
        "Companion bullets: primary synthesis context after finalization; C0 remains proof/provenance. "
        "Default zero metrics; at most one cluster if C0-supported and non-redundant.\n"
        "Forbidden labels: Enterprise Agentic AI Platform Architecture; Dependency Graph Accelerator; Governed Runtime Reliability; "
        "Production Adoption; Distributed Ecosystem Engineering; Platform Commercialization and Engineering Leadership.\n"
        "Do not open with At Unify Consulting, the / At Unify, the; no mechanism comma-stacks (routing, GraphRAG, gating, traces).\n"
        "FORBIDDEN MECHANICAL OPENERS — narrative MUST NOT begin with any of (case-insensitive): "
        "led, successfully, also, built, delivered, designed, implemented, architected, scaled, productized. "
        "Use substantive openers instead: "
        f"{', '.join(narrative_opener_examples(UNIFY_NARRATIVE_SUBSTANTIVE_OPENERS, companion_text))}.\n"
        + (f"{narrative_companion_opener_rule(companion_text)}\n" if companion_text.strip() else "")
        + "STRICT METRIC POLICY — DEFAULT zero metrics in the narrative; bullets carry the metrics. "
        "NEVER repeat $22M, 20%, six-months-to-three-weeks, 8-to-28 (or any bullet-side number) — those are bullet content, not capstone content.\n\n"
        "MECHANISM LAW — narrative must name at least one concrete mechanism/technology token from "
        "the role's finalized bullets (e.g. agentic, runtime, pipeline, orchestration, telemetry, lakehouse, Databricks). "
        "Ground the role thesis in at least one named platform mechanism rather than purely abstract consulting terminology.\n\n"
        "# Examples (patterns only — note: none reuse a 4-word run from the bullets)\n"
        + _good_examples(companion_text)
        + "Bad (mechanical opener): \"Led platform roadmap and commercialization ...\" — fails the forbidden-opener gate.\n"
        "Bad (AI filler / bullet recap): \"Owned Unify Consulting's mandate to industrialize governed agentic architecture into a commercial operating model, using runtime controls to turn bespoke enterprise engagements into reusable IP...\" — duplicates bul_unify_005, stacks participial clauses, and repeats 'enterprise'.\n"
        "Bad (metric recap): \"... reducing cycle times from six months to three weeks while generating $22M ...\" — "
        "fails metric-cap and bullet-overlap gates.\n"
        "Bad (companion copy): \"partner co-sell motions\" — fails x2_no_companion_ngram_copy; use partner-channel enablement or alliance distribution.\n"
        "Bad: JD-as-proof; bullet-label paste."
        + writer_role_needs_text("unify_narrative", runtime_payload)
        + reserved_details_prompt_block((runtime_payload.get("proof_pool_metadata") or {}).get("selected_graph_evidence_plan"))
    )


def _u0(companion_nonempty: bool, dependency_status: str) -> str:
    closing = (
        "Write one crisp narrative_sentence only: open directly with the executive role scope the allowed facts state for "
        "Unify Consulting (SVP Engineering platform roadmap, engineering organization growth, commercial charter, "
        "and regulated financial-services scope grounded in allowed facts) paired with at least one concrete "
        "platform mechanism (such as agentic or runtime) without repeating bullet metrics, copying bul_unify_005's "
        "bespoke-to-reusable-services recap, or using AI filler ('Operationalized', 'industrialized', stacked participial tails), "
        "third person, one period, one clean executive through-line, "
        f"{narrative_length_rule()}, {role_narrative_comma_rule()}, no while also stack."
    )
    if dependency_status != "ACCEPTED_FINALIZED":
        return (
            "Finalized Unify bullets are not accepted yet. Return JSON that marks dependency_not_finalized in "
            "gap_notes and self_check. Do not fabricate a production-ready narrative.\n\n"
            + closing
        )
    if companion_nonempty:
        return closing
    return (
        "Accepted dependency metadata exists but no companion bullet text was supplied; mark this as a dependency gap.\n\n"
        + closing
    )


def compile_unify_narrative_prompt(
    runtime_payload: dict[str, Any],
    companion_text: str,
    *,
    run_id: str,
) -> SectionCompiledPrompt:
    slots = load_w7_shell_slot_bodies()
    companion_nonempty = bool(companion_text.strip())
    tier = (
        f"ACCEPTED_UNIFY_BULLETS (read-only; synthesize these themes without copying line phrasing):\n{companion_text.strip()}"
        if companion_nonempty
        else None
    )
    assembly = PromptAssemblyInput(
        template_id="strategic_tailor_v1",
        request_id=run_id,
        run_id=run_id,
        trace_root=f"unify_narrative:{run_id}",
        s0_system_preamble=slots["S0"],
        d0_fences=slots["D0"],
        e0_examples=resolve_e0_for_section("unify_narrative", slots.get("E0")),
        y0_style_preferences=slots["Y0"],
        i0_instructions=_legacy_i0(runtime_payload, companion_text),
        c0_candidate_facts=EvidenceSource(
            source_type="candidate_facts",
            content=_canonical_unify_facts_c0(runtime_payload),
            confidence=1.0,
            source_tag="candidate_facts",
        ),
        c0_jd_requirements=EvidenceSource(
            source_type="jd_requirements",
            content=jd_non_proof_block(runtime_payload),
            confidence=0.0,
            source_tag="jd_requirements",
        ),
        u0_user_task=_u0(companion_nonempty, str(runtime_payload.get("companion_unify_bullets_status") or "UNKNOWN")),
        r0_response_schema=NARRATIVE_R0,
        render_context={
            "section_id": "unify_narrative",
            "target_title": str(runtime_payload.get("target_title") or ""),
            "target_company": str(runtime_payload.get("target_company") or ""),
        },
    )
    compiled = compile_section_prompt(
        assembly,
        section_id="unify_narrative",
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


__all__ = ["compile_unify_narrative_prompt"]
