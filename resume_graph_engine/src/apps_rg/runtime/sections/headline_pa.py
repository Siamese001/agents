"""Headline: PromptAssemblyInput from headline_tailor_v1.yaml + section_prompt_adapter (W6).

C0 carries canonical employment bullets, forbidden employer names, and selected_fact_plan stub.
JD/title/company/briefing are non-proof in ``c0_jd_requirements`` (targeting / prioritization only;
must not keyword-stuff). Companion lanes are U-tier only.
Compile failures propagate (no silent inline fallback).

W11-M4B SSOT: apps_rg.runtime.sections.headline_pa."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import yaml

from apps_rg.prompt_assembly.contracts import EvidenceSource, PromptAssemblyInput
from apps_rg.runtime.bindings.section_prompt_adapter import SectionCompiledPrompt, compile_section_prompt
from apps_rg.runtime.contracts.prompt_validator_vocab_ssot import (
    HEADLINE_TAUGHT_JUDGE_CHECKS,
    taught_judge_checks_rule,
    HEADLINE_LEAD_MAX_WORDS,
    HEADLINE_LEAD_MIN_WORDS,
    HEADLINE_NO_HYPHEN_RULE,
    HEADLINE_PIPE_SEPARATORS,
    HEADLINE_SEGMENT_COUNT,
    HEADLINE_FORBIDDEN_PLUMBING_LABELS,
    HEADLINE_PILLAR_MAX_WORDS,
    HEADLINE_PILLAR_MIN_WORDS,
    HEADLINE_SIGNAL_FLOOR_GOVERNANCE_TOKENS,
    HEADLINE_SIGNAL_FLOOR_PLATFORM_TOKENS,
    headline_pillar_contract_block,
)
from apps_rg.runtime.judges.writer_taught_judge_checks import judge_check_questions
from apps_rg.runtime.sections.section_product_shape_ssot import HEADLINE_MAX_CHARS, HEADLINE_WORD_MAX, HEADLINE_WORD_MIN
from apps_rg.runtime.dispatch.input_authority_prompt_block import (
    augment_section_compiled_with_input_authority,
    proof_pool_mode_from_metadata,
)


def _repo_root() -> Path:
    here = Path(__file__).resolve()
    for parent in [here.parent, *here.parents]:
        if (
            parent
            / "apps_rg"
            / "prompt_assembly"
            / "templates"
            / "headline_tailor_v1.yaml"
        ).is_file():
            return parent
    raise FileNotFoundError("Cannot resolve repo root from headline_pa.py")


_REPO_ROOT = _repo_root()
_TEMPLATE_PATH = (
    _REPO_ROOT
    / "apps_rg"
    / "prompt_assembly"
    / "templates"
    / "headline_tailor_v1.yaml"
)

_HEADLINE_OUTPUT_SCHEMA_JSON = json.dumps(
    {
        "type": "object",
        "required": [
            "headline_line",
            "selected_fact_plan",
            "claim_ledger",
            "jd_alignment",
            "gap_notes",
            "change_log",
            "self_check",
        ],
        "properties": {
            "headline_line": {
                "type": "string",
                "description": (
                    "Single line: <Capability Value-Proposition Lead> | X | Y — exactly two ' | ' separators, "
                    f"three segments (Segment 1 {HEADLINE_LEAD_MIN_WORDS}-{HEADLINE_LEAD_MAX_WORDS} words, X and Y {HEADLINE_PILLAR_MIN_WORDS}-{HEADLINE_PILLAR_MAX_WORDS} words each), no hyphenated words, {HEADLINE_WORD_MIN}-{HEADLINE_WORD_MAX} words total, zero inflated job titles, no metrics, no employer or target company names"
                ),
            },
            "selected_fact_plan": {"type": "object"},
            "claim_ledger": {
                "type": "array",
                "minItems": 1,
                "description": (
                    "PROOF CRITICAL: array of OBJECT rows only — never a flat list of bul_* strings. "
                    "Each row proves headline_line themes using candidate facts."
                ),
                "items": {
                    "type": "object",
                    "required": ["claim_text", "source_fact_ids"],
                    "additionalProperties": True,
                    "properties": {
                        "claim_text": {"type": "string", "minLength": 1},
                        "statement_id": {
                            "type": "string",
                            "description": "For an X or Y row: the fact_id#n of the one verified statement the pillar names.",
                        },
                        "source_fact_ids": {
                            "type": "array",
                            "minItems": 1,
                            "items": {"type": "string"},
                        },
                    },
                },
            },
            "jd_alignment": {
                "type": "object",
                "description": (
                    "Must include targeting_only true, jd_used_as_proof false, briefing_used_as_proof false, "
                    "selected_theme, anti_stuffing_check; JD/briefing are ranking only. "
                    "When U_TIER_COMPANION_CONTEXT in the assembled prompt is non-empty, MUST include "
                    "companion_used_as_proof: false (boolean)."
                ),
                "properties": {
                    "targeting_only": {"type": "boolean"},
                    "jd_used_as_proof": {"type": "boolean"},
                    "briefing_used_as_proof": {"type": "boolean"},
                    "companion_used_as_proof": {"type": "boolean"},
                    "selected_theme": {"type": "string"},
                    "anti_stuffing_check": {"type": "string"},
                },
            },
            "gap_notes": {"type": "array"},
            "change_log": {"type": "array"},
            "self_check": {
                "type": "object",
                "description": (
                    "Dispatch-normalized booleans/counts: fixed_prefix, segment_count 3, separator_count 2, "
                    "word_count, word_count_in_range, no_metrics, no_company_names, no_employer_names, "
                    "no_jd_phrase_lift, base_identity_preserved, jd_used_as_targeting_only"
                ),
            },
        },
    },
    sort_keys=True,
)


def load_headline_template_slots() -> dict[str, str]:
    raw = yaml.safe_load(_TEMPLATE_PATH.read_text(encoding="utf-8"))
    bodies = raw.get("slot_bodies") or {}
    return {str(k): str(v) for k, v in bodies.items() if isinstance(v, str)}


def format_headline_fact_lines(bullet_rows: list[dict[str, Any]]) -> str:
    """Render the writer's proof rows: claim text, then the fact's verified capability theme.

    The theme (the plan fact's ``domain``) is the capability-level statement of what the fact proves.
    The pillar contract tells the writer to name pillars at that level and the literal-grounding gate
    accepts words from it (``HEADLINE_PILLAR_GROUNDING_EVIDENCE_FIELDS``), so the writer must see it.
    """
    lines: list[str] = []
    for row in bullet_rows:
        line = f"- {row['fact_id']}: {row['claim_text']}"
        theme = str(row.get("domain") or "").strip()
        if theme:
            line += f" | capability theme: {theme}"
        if row.get("technologies"):
            line += f" | tech: {', '.join(row['technologies'])}"
        lines.append(line)
    return "\n".join(lines)


def format_narrowing_it_labels_blocklist_block() -> str:
    """Render the narrowing/demoting-label blocklist FROM the X2 SSOT constant.

    W0-E (plan prompt-gate-ssot-consolidation-e7c9a2): ``x2_headline_no_narrowing_it_labels``
    HARD-fails any headline containing a NARROWING_IT_LABELS phrase, but the prompt never
    enumerated them -- the generator could not avoid what it was never shown. Source the block
    directly from ``headline_quality_x2.NARROWING_IT_LABELS`` so prompt and gate cannot drift:
    one constant, rendered into the prompt at compile time.
    """
    from apps_rg.runtime.validators.headline_quality_x2 import NARROWING_IT_LABELS

    labels = ", ".join(f'"{label}"' for label in sorted(NARROWING_IT_LABELS))
    return (
        "\n<narrowing_label_blocklist>\n"
        "FORBIDDEN narrowing/demoting label phrases — the narrowing-label gate HARD-fails any "
        "headline_line that contains one (case-insensitive substring match). They juniorize the SVP "
        "positioning; never use any as (part of) a segment: " + labels + ".\n"
        "</narrowing_label_blocklist>"
    )


_ALLOCATION_ROOT_COMPACT_PHRASES: dict[str, str] = {
    "reb_unify_agentic_platform_architecture": "Agentic AI Platforms",
    "reb_slalom_autonomous_agentic_sdlc_mcp": "Agentic AI Platforms",
    "reb_slalom_agentic_client_delivery": "Agentic AI Systems",
    "reb_slalom_nextgen_ai_solutions": "Agentic AI Solutions",
    "reb_slalom_engineering_practice_leadership": "Client Delivery Leadership",
    "reb_slalom_enterprise_lakehouse_platforms": "Cloud Data Platforms",
    "reb_slalom_cloud_operating_model_transformation": "Cloud Modernization Architecture",
    "reb_slalom_regulated_data_governance_quality": "Regulated Data Governance",
    "reb_slalom_governed_runtime_scaling": "Runtime Governance Controls",
    "reb_unify_regulated_enterprise_ai_governance": "Regulated AI Governance",
    "reb_unify_runtime_reliability_governance": "Runtime Reliability Architecture",
    "reb_unify_production_adoption_lifecycle": "Enterprise AI Adoption",
    "reb_unify_platform_commercialization_leadership": "Platform Commercialization",
    "reb_unify_distributed_ecosystem_engineering": "Cloud Data Modernization",
    "reb_ibm_aws_modernization_architecture": "Cloud Data Modernization",
    "reb_ibm_devsecops_release_resilience": "Regulated Release Governance",
    "reb_insurtech_aws_migration_execution": "Insurance Platform Modernization",
    "reb_insurtech_aws_guidewire_core_modernization": "Insurance Core Modernization",
    "reb_insurtech_public_vs_private_cloud_strategy": "Insurance Cloud Architecture",
    "reb_insurtech_regulated_aws_control_implementation": "Regulated Insurance Governance",
    "reb_ey_insurance_core_modernization": "Insurance Core Modernization",
    "reb_ey_erm_risk_governance": "Regulated Insurance Governance",
    "reb_ey_ccar_capital_liquidity_stress_testing": "Regulated Risk Systems",
    "reb_ey_regulatory_analytics_modernization": "Regulated Analytics Platforms",
    "reb_ibm_aws_alliance_partner_cosell_gtm": "Hyperscaler Partner Ecosystem",
    "reb_unify_partner_channel_cosell": "Hyperscaler Partner Ecosystem",
    "reb_slalom_ecosystem_accelerators": "AI Partner Ecosystems",
    "reb_unify_hyperscaler_joint_solution_architecture": "Joint Solution Architecture",
    "reb_unify_enterprise_adoption_revenue": "Enterprise AI Adoption",
    "reb_ibm_customer_success_value_realization": "Enterprise AI Architecture",
    "reb_ibm_offering_accelerator_management": "Enterprise AI Architecture",
}


def _format_allocation_authority_block(
    plan: dict[str, Any] | None,
    *,
    prefix: str = "Enterprise AI Platform Leader",
) -> str:
    """Format assigned headline allocation units with compact <=3-word executive positioning guidance."""
    if not isinstance(plan, dict):
        return ""
    rows = [
        r
        for r in (plan.get("allocation_assignments") or [])
        if isinstance(r, dict)
        and str(r.get("section_id") or "") == "headline"
        and str(r.get("root_id") or "").strip()
    ]
    if not rows:
        return ""
    headline_allocs = [f"{r.get('claim_unit_id')}:{r.get('root_id')}" for r in rows]
    from apps_rg.runtime.validators.headline_x2 import pillar_names_something_specific

    recommended_phrases: list[str] = []
    for r in rows:
        rid = str(r.get("root_id") or "").strip()
        rec = _ALLOCATION_ROOT_COMPACT_PHRASES.get(rid)
        if rec and pillar_names_something_specific(rec):
            recommended_phrases.append(f"{rid} -> '{rec}'")
    rec_clause = (
        f" Recommended 3-word positioning phrases for assigned roots: {'; '.join(recommended_phrases)}."
        if recommended_phrases
        else ""
    )
    prefix_wc = len(prefix.split())
    forbidden_plumbing = ", ".join(f"'{lbl}'" for lbl in HEADLINE_FORBIDDEN_PLUMBING_LABELS)
    platform_floor = ", ".join(f"'{tok}'" for tok in HEADLINE_SIGNAL_FLOOR_PLATFORM_TOKENS[:-1]) + f", or '{HEADLINE_SIGNAL_FLOOR_PLATFORM_TOKENS[-1]}'"
    governance_floor = ", ".join(f"'{tok}'" for tok in HEADLINE_SIGNAL_FLOOR_GOVERNANCE_TOKENS[:-1]) + f", or '{HEADLINE_SIGNAL_FLOOR_GOVERNANCE_TOKENS[-1]}'"
    return (
        "MANDATORY WHOLE-RESUME ALLOCATION BINDING: Every assigned headline allocation unit "
        f"({', '.join(headline_allocs)}) MUST be represented 1-to-1 across X and Y and its root_id "
        "MUST be cited in claim_ledger (set each claim_ledger row's claim_text to the exact X/Y segment "
        "and cite that segment's assigned root_id). Never exclude any assigned root_id to gap_notes, and "
        "never spend both segments on one root_id while dropping another."
        + rec_clause
        + f" FORBIDDEN BACK-OFFICE & PLUMBING LABELS: Never emit {forbidden_plumbing}; "
        "express governance/insurance roots as governance of the specific thing the root's statement names, "
        "and modernization/platform/delivery roots as the specific platform, architecture or delivery work it "
        "names (for example 'Autonomous Software Delivery' or 'Cloud Data Modernization'); an abstract noun "
        "added for weight ('Systems', 'Governance') names no work. "
        "Do NOT repeat 'AI' in more than 2 of the 3 segments and never invert English modifier order (e.g., never write 'Licensing AI Platform' or 'Partner AI Ecosystem'; write 'AI Partner Ecosystems' or 'Platform Commercialization'). "
        f"At least ONE segment MUST include {platform_floor}, AND at least ONE segment MUST include {governance_floor}. "
        f"STRICT COMPACT 3-SEGMENT ARITHMETIC: Suggested capability-first Segment 1 '{prefix}' is {prefix_wc} words "
        "(any verified 2-4 word capability/value-proposition lead is allowed; NEVER use job titles like SVP/VP/CTO/Chief Officer), "
        f"and every X/Y segment MUST be {HEADLINE_PILLAR_MIN_WORDS} to {HEADLINE_PILLAR_MAX_WORDS} words ({HEADLINE_WORD_MIN} to {HEADLINE_WORD_MAX} words total, <= {HEADLINE_MAX_CHARS} characters total, zero dollar metrics; {HEADLINE_NO_HYPHEN_RULE}; "
        "never stack redundant trailing nouns like 'Accelerators Platform' or "
        "'Infrastructure Systems', and never embed vendor names like 'Databricks' inside a segment).\n"
    )


def build_headline_assembly_input(
    runtime_payload: dict[str, Any],
    fact_lines: str,
    forbidden_employer_lines: str,
    *,
    request_id: str,
    run_id: str,
    trace_root: str,
    companion_context_nonempty: bool = False,
) -> PromptAssemblyInput:
    slots = load_headline_template_slots()
    plan = runtime_payload.get("selected_fact_plan") or {}
    stub = json.dumps(
        {
            "section_id": "headline",
            "selection_method": plan.get("selection_method") or "canonical_base_resume_employment_bullets",
            "required_fact_ids": plan.get("required_fact_ids") or [],
        },
        separators=(",", ":"),
        ensure_ascii=False,
    )

    t_title = str(runtime_payload.get("target_title") or "")
    t_company = str(runtime_payload.get("target_company") or "")
    jd = str(runtime_payload.get("jd_text") or "").strip()
    briefing = str(runtime_payload.get("briefing") or "").strip()

    positioning_block = ""
    pp_meta = runtime_payload.get("proof_pool_metadata") if isinstance(runtime_payload.get("proof_pool_metadata"), dict) else {}
    if not pp_meta.get("headline_positioning_bundle_consumption"):
        raise ValueError(
            "headline: proof_pool_metadata missing headline_positioning_bundle_consumption; graph packet is mandatory"
        )
    from apps_rg.runtime.sections.headline_positioning_evidence import (
        format_headline_positioning_evidence_pack,
        infer_headline_prefix,
    )

    positioning_block = (
        "\n\n" + format_headline_positioning_evidence_pack(runtime_payload, section_id="headline") + "\n"
    )

    # The writer is shown, word for word, every statement the headline judges read (the same
    # allowed-fact packet the lane builds for them).
    from apps_rg.runtime.judges.judge_evidence_statements import judge_evidence_block
    from apps_rg.runtime.judges.section_role_needs_block import render_writer_role_needs_block, section_role_needs
    from apps_rg.runtime.sections.headline_v2.evidence_firewall import build_headline_allowed_fact_packet

    plan_for_judges = runtime_payload.get("selected_fact_plan")
    judge_block = judge_evidence_block(
        build_headline_allowed_fact_packet(
            selected_fact_plan=plan_for_judges if isinstance(plan_for_judges, dict) else {},
            proof_pool_ref="",
            proof_pool_digest="",
            allowed_fact_ids=[str(x) for x in runtime_payload.get("allowed_fact_ids") or []],
            proof_pool_metadata=pp_meta,
        ),
        role_needs_block=render_writer_role_needs_block(
            "headline", section_role_needs("headline", plan_for_judges if isinstance(plan_for_judges, dict) else None)
        ),
        citable_fact_ids={str(x) for x in runtime_payload.get("allowed_fact_ids") or []},
    )
    if judge_block:
        positioning_block += "\n" + judge_block + "\n"

    c0_block = (
        "CANONICAL_EMPLOYMENT_BULLETS (proof only; do not paste verbatim into headline_line):\n"
        + fact_lines.strip()
        + "\n\nFORBIDDEN_EMPLOYER_NAMES (must not appear in headline_line):\n"
        + forbidden_employer_lines.strip()
        + positioning_block
        + "\n\nSELECTED_FACT_PLAN_STUB (output this shape only; do not paste facts[]):\n"
        + stub
    )

    jd_block = (
        f"TARGET_TITLE (NOT PROOF — framing only): {t_title}\n"
        f"TARGET_COMPANY (NOT PROOF): {t_company}\n"
        f"JD_TEXT (ranking/targeting only — NOT PROOF): {jd}\n"
        f"BRIEFING (ranking/targeting only — NOT PROOF): {briefing}\n"
        "Use JD_TEXT and BRIEFING to prioritize which evidenced themes from candidate_facts to foreground. "
        "Do not treat JD_TEXT as a keyword checklist; avoid stuffing JD nouns into segments.\n"
        "These lines may shape emphasis but cannot prove claims."
    )

    prefix = infer_headline_prefix(t_title)

    u0_parts = [
        f"<role>You are writing one executive resume headline expressing what the candidate brings to the table: "
        f"lead Segment 1 with a capability-first executive value proposition (e.g. {prefix}), then pick the two strongest fact-supported positioning themes for the target role; express them as <Value-Proposition Lead> | X | Y.</role>\n",
        f"North Star: headline_line MUST follow <Value-Proposition Lead> | X | Y (e.g. {prefix} | X | Y) — Segment 1 states the candidate's broad executive capabilities/value proposition matching the target mandate's primary axis (e.g. enterprise AI transformation, platform architecture, or applied AI delivery — NEVER an employer or target job title such as SVP Engineering, Senior Vice President, VP, Chief AI Officer, or CTO, and NEVER narrowed to a governance-only specialist label like 'Enterprise AI Governance Leader' when targeting a broad Head of AI / Enterprise AI mandate; place governance in X or Y); X/Y are creative executive phrases from the fact ledger, ranked by JD/briefing relevance only (never proof).\n",
        "Headline display policy: X/Y MUST be executive positioning labels backed by grounded proof, not raw vendor/tool architecture. "
        "Name the work itself, the way Enterprise AI Platforms, Cloud Data Platforms and Autonomous Software Delivery do. "
        "Vendor/product names such as Databricks, AWS, Snowflake, Anthropic, or OpenAI "
        "belong in source facts/proof; do not use them as standalone headline segments unless the target explicitly requires vendor-specialist positioning "
        "and the segment still names the work done with it.\n",
        "Produce exactly ONE resume headline JSON object per R0 schema.\n",
        "Return RAW JSON only: first character {, last character }. No markdown fences.\n",
        "Anti-copy: do not default-copy examples, identity-reference lines, JD title, JD phrases, briefing phrases, or the base resume headline verbatim — "
        "prefer fresh fact-led wording unless verbatim text is truly best and still compliant.\n",
        f"headline_line MUST use a capability-first value-proposition Segment 1 (2-4 words, zero inflated job titles), exactly two ' | ' separators (three non-empty segments, 2-3 words in each of X and Y), no hyphenated words, {HEADLINE_WORD_MIN}-{HEADLINE_WORD_MAX} words total, ",
        "no metrics, no employer or target company names, no candidate names, no inline source tags, no first person, no em dash.\n",
        "claim_ledger MUST be an array of OBJECT rows with claim_text (non-empty string) and ",
        "source_fact_ids (non-empty string array drawn exactly from ALLOWED_SOURCE_FACT_IDS; graph-era reb_* and skill_* IDs are valid when explicitly allowed). ",
        "FORBIDDEN: flat arrays of strings such as [\"bul_unify_001\",\"bul_unify_005\"] — invalid for proof.\n",
        "jd_alignment must include jd_used_as_proof: false and briefing_used_as_proof: false (both booleans).\n",
        taught_judge_checks_rule(HEADLINE_TAUGHT_JUDGE_CHECKS, judge_check_questions("headline")) + "\n",
    ]
    alloc_block = _format_allocation_authority_block(plan, prefix=prefix)
    if alloc_block:
        u0_parts.append(alloc_block)
    from apps_rg.runtime.reasoning.CareerThesisAlignmentAgent import format_career_thesis_u0_block
    thesis_block = format_career_thesis_u0_block(runtime_payload, section_id="headline")
    if thesis_block:
        u0_parts.append(f"\n{thesis_block}\n")
    if companion_context_nonempty:
        u0_parts.append(
            "Because U_TIER_COMPANION_CONTEXT is included below (non-empty), jd_alignment MUST also include "
            "companion_used_as_proof: false exactly — boolean false, never true; omitting this key is invalid.\n"
        )
    u0_parts.append(
        "self_check counts MUST match deterministic headline_line metrics: strip headline_line; replace every '|' "
        "with one ASCII space; split on whitespace; word_count = token count (pipes are not tokens). "
        f"Then fill segment_count={HEADLINE_SEGMENT_COUNT}, separator_count={HEADLINE_PIPE_SEPARATORS}, word_count from headline_line, "
        "word_count_in_range, booleans per R0.\n"
    )
    u0 = "".join(u0_parts)

    return PromptAssemblyInput(
        template_id="strategic_tailor_v1",
        request_id=request_id,
        run_id=run_id,
        trace_root=trace_root,
        s0_system_preamble=slots.get("S0", ""),
        d0_fences=slots.get("D0"),
        i0_instructions=slots.get("I0", "") + headline_pillar_contract_block() + format_narrowing_it_labels_blocklist_block(),
        e0_examples=slots.get("E0"),
        y0_style_preferences=slots.get("Y0"),
        c0_candidate_facts=EvidenceSource(
            source_type="candidate_facts",
            content=c0_block,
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
        r0_response_schema=_HEADLINE_OUTPUT_SCHEMA_JSON,
        render_context={
            "target_title": t_title,
            "target_company": t_company,
            "section_id": "headline",
        },
    )


def compile_headline_prompt(
    runtime_payload: dict[str, Any],
    *,
    companion_context: str,
    fact_lines: str,
    forbidden_employer_lines: str,
    run_id: str,
) -> SectionCompiledPrompt:
    from apps_rg.runtime.spine.c0_fec_compose import resolve_pa_proof_authority_for_compile

    assembly = build_headline_assembly_input(
        runtime_payload,
        fact_lines,
        forbidden_employer_lines,
        request_id=run_id,
        run_id=run_id,
        trace_root=f"headline:{run_id}",
        companion_context_nonempty=bool(companion_context.strip()),
    )
    tier = companion_context.strip() or None
    compiled = compile_section_prompt(
        assembly,
        section_id="headline",
        companion_u_tier=tier,
        l1_cognitive_advisory=runtime_payload.get("l1_cognitive_advisory"),
        l1_cognitive_plan=runtime_payload.get("l1_cognitive_v3_plan"),
        l1_cognitive_revision=runtime_payload.get("l1_cognitive_revision"),
        l1_cognitive_revision_advisory=runtime_payload.get(
            "l1_cognitive_revision_advisory"
        ),
        diagnostic_focus=runtime_payload.get("recovery_diagnostic_focus"),
    )
    ids = sorted(str(x) for x in (runtime_payload.get("allowed_fact_ids") or []))
    pp_meta, _fec = resolve_pa_proof_authority_for_compile(runtime_payload)
    proof_pool_mode_from_metadata(pp_meta)
    return augment_section_compiled_with_input_authority(
        compiled,
        allowed_source_fact_ids=ids,
        skills_authority_metadata=pp_meta,
        runtime_payload=runtime_payload,
    )


__all__ = [
    "_format_allocation_authority_block",
    "build_headline_assembly_input",
    "compile_headline_prompt",
    "format_headline_fact_lines",
    "load_headline_template_slots",
]
