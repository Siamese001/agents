"""Executive Voice Repair Agent for executive_summary, headline, and competencies.

Provides a bounded (max 1 pass) intelligent repair loop that receives X1D diagnostic
feedback (findings, cited sentences, and remediation suggestions) and produces targeted
section rewrites while preserving verified C0 fact grounding and format contracts.
"""

from __future__ import annotations

from apps_rg.config.runtime_env import get_runtime_env_str, get_runtime_environ
import json
import re
import sys
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from apps_rg.runtime.contracts.prompt_validator_vocab_ssot import (
    APPROVED_HEADLINE_SENIORITY_PREFIXES,
    COMPETENCIES_FORBIDDEN_CREDENTIAL_TOKENS,
    COMPETENCIES_TERM_MAX_WORDS,
    COMPETENCIES_TERM_MIN_WORDS,
    COMPETENCIES_TERMS_PER_CATEGORY_MAX,
    COMPETENCIES_TERMS_PER_CATEGORY_MIN,
    COMPETENCY_MAX_CONTENT_WORD_REPEAT,
    COMPETENCY_INTERNAL_NAME_RULE,
    COMPETENCY_PLAIN_TERM_RULE,
    COMPETENCY_ECHO_RULE,
    COMPETENCY_SIBLING_PHRASE_RULE,
    COMPETENCY_TERM_EVIDENCE_RULE,
    HEADLINE_EXECUTIVE_ABSTRACTION_NOUNS,
    HEADLINE_FORBIDDEN_PLUMBING_LABELS,
    HEADLINE_PILLAR_STATEMENT_KEY,
    HEADLINE_PILLAR_STATEMENT_RULE,
    HEADLINE_SIGNAL_FLOOR_GOVERNANCE_TOKENS,
    HEADLINE_SIGNAL_FLOOR_PLATFORM_TOKENS,
    headline_pillar_revision_rule,
    competency_signature_term_rule,
)
from apps_rg.runtime.judges.x1d_panel_harness import extract_x1d_diagnostic
from apps_rg.runtime.quality.flagged_unit_repair import split_headline

EXECUTIVE_VOICE_REPAIR_AGENT_ENABLED_DEFAULT = True
EXECUTIVE_VOICE_REPAIR_MAX_ATTEMPTS = 1
from apps_rg.runtime.model_registry import resolve

DEFAULT_REPAIR_MODEL = resolve("repair.executive_voice").model
DEFAULT_AUDITOR_MODEL = resolve("proof_judge.standard.openai_chatgpt").model


@dataclass(frozen=True)
class ExecutiveVoiceRepairReceipt:
    """Audit receipt for an Executive Voice repair attempt."""

    section_id: str
    repair_attempted: bool
    repair_succeeded: bool
    repair_mechanism: str  # "deterministic_fast_path", "llm_repair_agent", or "none"
    diagnostic_summary: dict[str, Any]
    repaired_fields: tuple[str, ...] = field(default_factory=tuple)
    original_snippet: str = ""
    repaired_snippet: str = ""
    notes: str = ""

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data["repaired_fields"] = list(self.repaired_fields)
        return data


def executive_voice_repair_enabled() -> bool:
    """Return whether the executive voice repair agent is active."""
    raw = get_runtime_env_str("APPS_RG_X1_REPAIR_ENABLED", "1").strip().lower()
    return EXECUTIVE_VOICE_REPAIR_AGENT_ENABLED_DEFAULT and raw not in ("0", "false", "no", "off")


def _split_into_sentences(text: str) -> list[str]:
    """Split text into sentences preserving order."""
    raw = re.split(r"(?<=[.!?])\s+", text.strip())
    return [s.strip() for s in raw if s.strip()]


def _format_allowed_facts_for_prompt(
    allowed_facts: list[dict[str, Any]] | None,
    *,
    limit: int = 30,
    include_capability_theme: bool = False,
) -> list[str]:
    facts_summary: list[str] = []
    for f in (allowed_facts or [])[:limit]:
        if isinstance(f, dict):
            txt = str(
                f.get("claim_text")
                or f.get("fact_text")
                or f.get("canonical_bullet")
                or ""
            ).strip()
            fid = str(f.get("fact_id") or f.get("assertion_id") or "").strip()
            reb = str(f.get("role_episode_bundle_id") or "").strip()
            if txt:
                prefix = f"[{fid}]" if fid else "[fact]"
                if reb and reb != fid:
                    prefix = f"[{fid} | {reb}]"
                theme = str(f.get("domain") or "").strip() if include_capability_theme else ""
                facts_summary.append(f"- {prefix} {txt}" + (f" | capability theme: {theme}" if theme else ""))
        elif isinstance(f, str) and f.strip():
            facts_summary.append(f"- {f.strip()}")
    return facts_summary


def _role_needs_text(section_id: str) -> str:
    """The section's fixed role needs, so a repair keeps what the judges' omission check asks for."""
    from apps_rg.runtime.judges.section_role_needs_block import render_writer_role_needs_block, section_role_needs

    block = render_writer_role_needs_block(section_id, section_role_needs(section_id))
    return f"\n{block}\n" if block else ""


def _build_executive_summary_repair_prompt(
    current_text: str,
    diagnostic: dict[str, Any],
    allowed_facts: list[dict[str, Any]] | None,
    targeting_context: dict[str, Any] | None,
) -> str:
    sentences = _split_into_sentences(current_text)
    flagged_idx = diagnostic.get("cited_sentence_indexes") or []
    findings = diagnostic.get("findings") or []
    suggestions = diagnostic.get("remediation_suggestions") or []

    facts_summary = _format_allowed_facts_for_prompt(allowed_facts, limit=15)

    t_role = (targeting_context or {}).get("target_role", "Executive")
    t_company = (targeting_context or {}).get("target_company", "Enterprise")

    numbered_sentences = "\n".join(f"[{i + 1}] {s}" for i, s in enumerate(sentences))

    prompt = f"""You are an elite executive resume editor. Your task is to surgically repair an Executive Summary draft based on strict review feedback.

TARGET:
- Role: {t_role}
- Company: {t_company}

CURRENT DRAFT (Numbered by sentence):
{numbered_sentences}

DIAGNOSTIC FEEDBACK FROM ADVERSARIAL JUDGES:
- Findings: {json.dumps(findings)}
- Flagged Sentence Numbers (1-based): {[i + 1 for i in flagged_idx] if flagged_idx else "General voice/flow"}
- Suggested Remediation: {json.dumps(suggestions)}

ALLOWED GROUNDED FACTS (Do NOT introduce external ungrounded metrics or facts):
{chr(10).join(facts_summary) if facts_summary else "Preserve all facts already present in the draft."}

CRITICAL RULES:
1. PRESERVE THE VISUAL LAYOUT BAND: Output 4 to 5 crisp, spoken C-suite sentences totaling 520 to 980 characters (95 to 145 words, max 250 chars per sentence) in a single cohesive paragraph.
2. SURGICAL EDIT: Modify ONLY the sentences that were flagged or require alignment with the diagnostic. Keep unflagged sentences unchanged.
3. ELIMINATE VOICE & AI-SLOP ISSUES:
   - Remove ALL AI bridge crutches ("In parallel,", "Building on that", "From that commercial base", "Against that", "Across enterprise programs,", "The same platform discipline", "That governed...") and abstract noun soup ("operating-model framing", "governed activation", "durable economics").
   - Vary sentence lengths (>= 4 words spread) and start each sentence with a distinct concrete opener; at most one trailing `-ing` clause.
   - S1: Sharp C-suite thesis identity uniting AI commercialization, regulatory governance, and quantitative rigor.
   - S2-S3: Cross-career enterprise transformation & engineering org scale + governed platform IP productization & business outcomes (grounded numbers only; no consulting charter/SOW lists or runtime plumbing metrics).
   - S4-S5: Woven Fellow of the Society of Actuaries (FSA) & model-risk depth (zero AWS cert labels or cert dumps) and crisp forward-looking C-suite mandate close.
4. ABSOLUTELY NO HALLUCINATIONS: Do not introduce company names, numbers, or technologies not present in the draft or allowed facts.

OUTPUT FORMAT:
Return a JSON object with this exact schema:
{{
  "repaired_text": "Complete 4-to-5 sentence paragraph here (520 to 980 chars).",
  "changes_made": [
    {{"sentence_number": 3, "rationale": "Replaced AI bridge crutch and abstract noun soup with grounded executive outcome"}}
  ]
}}
"""
    return prompt + _role_needs_text("executive_summary")


def _headline_reply_ledger(resp: dict[str, Any]) -> list[dict[str, Any]]:
    """The rewrite's own claim rows: segment text, cited facts, and the statement each pillar names.

    Only what the reply declares is carried. A pillar without a declaration stays without one, so the
    statement gate refuses it; the draft's rows described other text and are never reused for it.
    """
    rows: list[dict[str, Any]] = []
    for raw in resp.get("claim_ledger") or []:
        if not isinstance(raw, dict) or not isinstance(raw.get("source_fact_ids"), list):
            continue
        row = {
            "claim_text": str(raw.get("claim_text") or "").strip(),
            "source_fact_ids": [str(x).strip() for x in raw["source_fact_ids"] if str(x).strip()],
        }
        declared = str(raw.get(HEADLINE_PILLAR_STATEMENT_KEY) or "").strip()
        if declared:
            row[HEADLINE_PILLAR_STATEMENT_KEY] = declared
        if row["claim_text"] and row["source_fact_ids"]:
            rows.append(row)
    return rows


def _joined_headline_reply(resp: Any, judged_headline: str, judged_rows: Any) -> Any:
    """A reply of flagged segments joined to the judged headline, in the shape a whole-headline reply has."""
    segments = resp.get("repaired_segments") if isinstance(resp, dict) else None
    if not isinstance(segments, list):
        return resp
    parts = split_headline(judged_headline)
    rows = [dict(r) for r in judged_rows or [] if isinstance(r, dict)]
    for entry in segments:
        number = str(entry.get("segment") or "").strip() if isinstance(entry, dict) else ""
        text = str(entry.get("text") or "").strip() if number else ""
        if not text or not number.isdigit() or not 1 <= int(number) <= len(parts):
            continue
        parts[int(number) - 1] = text
        rows.append({**{k: v for k, v in entry.items() if k not in ("segment", "text")}, "claim_text": text})
    return {**resp, "repaired_headline": " | ".join(parts), "claim_ledger": rows}


def _build_headline_repair_prompt(
    current_headline: str,
    diagnostic: dict[str, Any],
    allowed_facts: list[dict[str, Any]] | None,
    targeting_context: dict[str, Any] | None,
    evidence_block: str = "",
) -> str:
    findings = diagnostic.get("findings") or []
    suggestions = diagnostic.get("remediation_suggestions") or []
    tc = dict(targeting_context or {})
    t_role = str(tc.get("target_title") or tc.get("target_role") or "Executive").strip()
    t_company = str(tc.get("target_company") or "Enterprise").strip()
    jd_text = str(tc.get("jd_text") or "").strip()
    briefing = str(tc.get("briefing") or "").strip()
    facts_summary = _format_allowed_facts_for_prompt(allowed_facts, limit=20, include_capability_theme=True)

    approved_prefixes_str = ", ".join(APPROVED_HEADLINE_SENIORITY_PREFIXES)
    forbidden_plumbing_str = ", ".join(f"'{lbl}'" for lbl in HEADLINE_FORBIDDEN_PLUMBING_LABELS)
    abstraction_nouns_str = ", ".join(HEADLINE_EXECUTIVE_ABSTRACTION_NOUNS[:-1]) + f", or {HEADLINE_EXECUTIVE_ABSTRACTION_NOUNS[-1]}"
    platform_floor_str = ", ".join(f"'{tok}'" for tok in HEADLINE_SIGNAL_FLOOR_PLATFORM_TOKENS[:-1]) + f", or '{HEADLINE_SIGNAL_FLOOR_PLATFORM_TOKENS[-1]}'"
    governance_floor_str = ", ".join(f"'{tok}'" for tok in HEADLINE_SIGNAL_FLOOR_GOVERNANCE_TOKENS[:-1]) + f", or '{HEADLINE_SIGNAL_FLOOR_GOVERNANCE_TOKENS[-1]}'"

    prompt = f"""You are an elite executive resume editor. Your task is to repair a Headline draft.

TARGETING CONTEXT ONLY — NOT PROOF (evaluate alignment, never cite JD/briefing as candidate experience):
- Target Role: {t_role}
- Target Company: {t_company}
- Job Description: {jd_text or "(none)"}
- Briefing: {briefing or "(none)"}

ALLOWED GROUNDED FACTS (Every headline claim must trace to these verified candidate facts):
{chr(10).join(facts_summary) if facts_summary else "Preserve only facts already supported in the current draft."}

CURRENT HEADLINE:
"{current_headline}"

DIAGNOSTIC FEEDBACK:
- Findings: {json.dumps(findings)}
- Suggestions: {json.dumps(suggestions)}

RULES:
1. Exact format: "<Executive Value-Proposition Lead> | <Core Pillar 1> | <Core Pillar 2> | <Differentiating Impact>" (capability-first Segment 1 examples: {approved_prefixes_str}; NEVER use inflated/unverified corporate job titles such as SVP Engineering, Senior Vice President, VP, Chief AI Officer, or CTO).
2. Must contain exactly 4 pipe-delimited segments (2 to 5 words in Segment 1). {headline_pillar_revision_rule()}
3. Word count must be strictly between 10 and 14 words total.
4. Avoid noun stacks, buzzword salads, narrow hardware/plumbing labels ({forbidden_plumbing_str}), and clichés.
5. Every X/Y/Z segment (segments 2, 3, and 4) MUST include an executive operating abstraction noun ({abstraction_nouns_str}), with zero digits, $, %, or employer/company names.
6. HARD SIGNAL FLOOR: At least ONE segment MUST contain {platform_floor_str}, AND at least ONE segment MUST contain {governance_floor_str}. These words alone do not make a pillar: rule 9 asks for the specific word beside them.
7. Do NOT repeat the token 'AI' in more than 2 of the 4 segments, never invert English modifier ordering (e.g., write 'AI Partner Ecosystems' or 'Platform Commercialization', never 'Licensing AI Platform' or 'Partner AI Ecosystem'), and align segments to the Target Role (e.g., for Applied AI Architecture & Partnerships, pair AI Platform Architecture + Partner Ecosystems + Runtime Governance rather than off-target financial vertical modernization).
8. Ground all terms in the ALLOWED GROUNDED FACTS above (claim text or capability theme) and executive engineering leadership.
9. {HEADLINE_PILLAR_STATEMENT_RULE}. claim_ledger has one row per segment, claim_text copied exactly from your repaired headline; the first segment's row cites the facts it rests on and carries no statement_id.

OUTPUT FORMAT:
Return a JSON object. self_check reports YOUR repaired headline exactly as written (count every
whitespace-separated word across all four segments, pipes excluded); a deterministic check compares it
with the text:
{{
  "repaired_headline": "Enterprise AI Transformation Leader | ... | ... | ...",
  "rationale": "Explanation of fixes",
  "claim_ledger": [
    {{"claim_text": "<segment 1>", "source_fact_ids": ["<fact_id>"]}},
    {{"claim_text": "<X>", "source_fact_ids": ["<fact_id>"], "{HEADLINE_PILLAR_STATEMENT_KEY}": "<fact_id>#<n>"}},
    {{"claim_text": "<Y>", "source_fact_ids": ["<fact_id>"], "{HEADLINE_PILLAR_STATEMENT_KEY}": "<fact_id>#<n>"}},
    {{"claim_text": "<Z>", "source_fact_ids": ["<fact_id>"], "{HEADLINE_PILLAR_STATEMENT_KEY}": "<fact_id>#<n>"}}
  ],
  "self_check": {{"word_count": 0, "segment_count": 4, "separator_count": 3, "word_count_in_range": true,
    "fixed_prefix": true, "no_metrics": true, "no_employer_names": true, "no_company_names": true}}
}}
"""
    if citable := diagnostic.get("citable_fact_ids"):
        prompt += (
            f"\nCITABLE_FACT_IDS (source_fact_ids and the fact of every {HEADLINE_PILLAR_STATEMENT_KEY} come from this list "
            f"only; a statement of any other fact is background and is refused): {json.dumps(sorted(citable))}\n"
        )
    if kept := diagnostic.get("must_stay_cited_fact_ids"):
        prompt += (
            f"\nMUST_STAY_CITED (no fixed segment cites these facts, so word a changed segment from each one and keep it in "
            f"that segment's source_fact_ids; a headline that drops one is refused): {json.dumps(list(kept))}\n"
        )
    if scope_block := str(diagnostic.get("repair_scope_block") or "").strip():
        prompt += f"""
{scope_block}
This replaces the output format above. Return one JSON object with the listed segments alone; code joins them to the
other segments of CURRENT HEADLINE, and rules 1 to 9 apply to the joined headline (self_check reports it):
{{
  "repaired_segments": [
    {{"segment": 2, "text": "<the revised segment>", "source_fact_ids": ["<fact_id>"], "{HEADLINE_PILLAR_STATEMENT_KEY}": "<fact_id>#<n>"}}
  ],
  "rationale": "Explanation of fixes",
  "self_check": {{"word_count": 0, "segment_count": 4, "separator_count": 3, "word_count_in_range": true,
    "fixed_prefix": true, "no_metrics": true, "no_employer_names": true, "no_company_names": true}}
}}
"""
    # The evidence block carries the fixed needs and every statement with the id a pillar declares.
    return prompt + (f"\n{evidence_block}\n" if evidence_block else _role_needs_text("headline"))


def _build_competencies_repair_prompt(
    current_competencies: list[dict[str, Any] | str],
    diagnostic: dict[str, Any],
    allowed_facts: list[dict[str, Any]] | None,
    targeting_context: dict[str, Any] | None,
) -> str:
    findings = diagnostic.get("findings") or []
    suggestions = diagnostic.get("remediation_suggestions") or []
    tc = dict(targeting_context or {})
    t_role = str(tc.get("target_title") or tc.get("target_role") or "Executive").strip()
    t_company = str(tc.get("target_company") or "Enterprise").strip()
    jd_text = str(tc.get("jd_text") or "").strip()
    briefing = str(tc.get("briefing") or "").strip()
    from apps_rg.runtime.reasoning.competencies_graph_pool import REQUIRED_COMPETENCY_BUNDLE_BY_FAMILY

    role_bundle_map = tc.get("required_competency_bundle_by_family")
    required_bundle_ids = list(
        (role_bundle_map if isinstance(role_bundle_map, dict) and role_bundle_map else REQUIRED_COMPETENCY_BUNDLE_BY_FAMILY).values()
    )
    n_required_bundles = len(required_bundle_ids)
    n_alloc_units = sum(
        1
        for cat in current_competencies
        if isinstance(cat, dict)
        for term in cat.get("terms") or []
        if isinstance(term, dict) and str(term.get("allocation_claim_unit_id") or "").strip()
    )
    n_terms = sum(len(cat.get("terms") or []) for cat in current_competencies if isinstance(cat, dict))
    required_bundles_csv = ", ".join(required_bundle_ids)
    commercial_header_clause = (
        ', and "Commercial AI Delivery & Business Impact" on ccb_partner_applied_ai_architecture'
        if "ccb_partner_applied_ai_architecture" in required_bundle_ids
        else ""
    )
    facts_summary = _format_allowed_facts_for_prompt(allowed_facts, limit=30)

    comps_str = json.dumps(current_competencies, indent=2)
    forbidden_cred_str = ", ".join(f"'{tok.capitalize()}'" for tok in COMPETENCIES_FORBIDDEN_CREDENTIAL_TOKENS)

    prompt = f"""You are an elite executive resume editor. Your task is to repair the Core Competencies grid.

TARGETING CONTEXT ONLY — NOT PROOF (use for ATS/label prioritization only, never treat JD/briefing as candidate experience):
- Target Role: {t_role}
- Target Company: {t_company}
- Job Description: {jd_text or "(none)"}
- Briefing: {briefing or "(none)"}

ALLOWED GROUNDED FACTS (All competency terms MUST remain strictly grounded in these facts):
{chr(10).join(facts_summary) if facts_summary else "Preserve only capabilities grounded in the current competencies."}

CURRENT COMPETENCIES:
{comps_str}

DIAGNOSTIC FEEDBACK:
- Findings: {json.dumps(findings)}
- Suggestions: {json.dumps(suggestions)}

RULES:
1. PRESERVE ALL {n_required_bundles} CAPABILITY FAMILIES & BUNDLE IDS: Keep ALL {n_required_bundles} required competency_bundle_id categories ({required_bundles_csv}; NEVER drop one and NEVER add a category for a bundle outside that list) in target-relevance order (keep Cloud & Partner Ecosystems / Partner Applied AI Architecture FIRST for partnerships/alliances roles; for non-partner enterprise AI leadership roles, place internal CIO / Head-of-AI / CAIO engineering, AI governance, enterprise AI/knowledge systems, executive IT/AI leadership, reusable AI platforms, evaluation/observability, and cloud/streaming/DevSecOps capabilities FIRST using resume_display_label "Governed Agentic AI Platform Architecture" on ccb_agentic_platforms, "AI Governance, Model Risk & Compliance" ONLY when that category's own terms name model risk or model explainability else "AI Governance, Enterprise Risk & Compliance" on ccb_runtime_governance, "Enterprise AI, Analytics & Knowledge Systems" on ccb_retrieval_context_engineering, "Executive AI & Engineering Leadership" on ccb_engineering_leadership, "Reusable AI Platforms & Workflow Automation" when no actuarial facts exist else "Actuarial, Quantitative & Risk Analytics" on ccb_platform_productization, "AI Evaluation, Observability & Production Reliability" on ccb_llmops_reliability, "Cloud Architecture, Streaming & High-Performance Compute" ONLY when that category's own terms name high-performance or stochastic compute else "Cloud Architecture, Streaming & DevSecOps" on ccb_distributed_systems_engineering{commercial_header_clause} — NEVER emit pre-sales/RevOps/subsystem jargon like 'commercial pilots', 'CRM-harmonized', 'revenue forecasting', 'Executive architecture workshops', 'client portfolio stewardship', 'advisory copilot deployment', 'verifiable receipt', or 'physical data integrity proofs' on internal CIO/CAIO mandates, and NEVER repeat 'hybrid-cloud' or 'knowledge graph' twice inside the same category).
2. Each category must have a crisp category label and {COMPETENCIES_TERMS_PER_CATEGORY_MIN} to {COMPETENCIES_TERMS_PER_CATEGORY_MAX} specific grounded competency noun phrases, and EVERY competency term MUST be {COMPETENCIES_TERM_MIN_WORDS} to {COMPETENCIES_TERM_MAX_WORDS} words (STRICT HARD MAX: {COMPETENCIES_TERM_MAX_WORDS} words per term — any {COMPETENCIES_TERM_MAX_WORDS + 1}+ word phrase fails x2_competency_term_compact_word_count!).
3. STRICT <= {COMPETENCY_MAX_CONTENT_WORD_REPEAT}x WORD REPETITION CAP: No em-dashes (—) in labels; use clean colons or commas, NEVER use certification words ({forbidden_cred_str}), NEVER emit repeated word-root tautologies (such as 'Policy-bound bounded'), and STRICTLY enforce <= {COMPETENCY_MAX_CONTENT_WORD_REPEAT} occurrences of ANY non-stopword content word across ALL {n_terms} competency terms in the entire table (e.g., do not repeat 'insurance', 'insurer', 'regulatory', 'cloud', 'risk', 'agentic', 'workflow', or 'model' {COMPETENCY_MAX_CONTENT_WORD_REPEAT + 1}+ times across terms!).
4. ZERO UNVERIFIED ARCHITECTURE BUZZWORDS, ZERO TARGET-BRIEFING LEAKAGE, ZERO EPISODE DESCRIPTIONS, ZERO INTERNAL JARGON:
   - NEVER invent unverified infrastructure/data-architecture terms, unverified header tokens, or regulatory-authority claims absent from ALLOWED GROUNDED FACTS (such as 'Data Science', 'board-level', 'board technology vision', 'lakehouse', 'data mesh', 'data fabric', 'data warehouse', 'supervisory governance', 'regulatory supervision', literal 'MLOps', 'Production reliability lifecycle for machine learning', literal 'P&L', or 'across regulated lines').
   - NEVER copy target-company operating vocabulary from the JD or briefing (such as 'field adoption', 'agent distribution', 'advisor copilot', or 'field force') into candidate competency claims unless explicitly grounded in ALLOWED GROUNDED FACTS.
   - Express EVERY term as a crisp executive capability noun phrase ({COMPETENCIES_TERM_MIN_WORDS}-{COMPETENCIES_TERM_MAX_WORDS} words), NEVER a narrative episode description (NEVER end a term with 'engagement', 'initiative', or 'project' — e.g., express insurer cloud adoption cleanly as 'Cloud-native AWS modernization for regulated insurers' or 'Real-time ingestion and streaming underwriting analytics' under ccb_distributed_systems_engineering).
   - Frame ccb_retrieval_context_engineering under resume_display_label "Enterprise AI, Analytics & Knowledge Systems" and NEVER emit 'Data Science', 'prompt assembly', 'relationship grounding for knowledge synthesis', 'indexing', 'search indexing', 'Hybrid semantic and lexical search indexing', or 'chunking'.
   - Frame ccb_partner_applied_ai_architecture on non-partner profiles under resume_display_label "Commercial AI Delivery & Business Impact" with verified commercial AI productization, enterprise delivery, operating model and margin expansion, value-modeled AI product lifecycle/ROI, and reusable business-line adoption — NEVER emit 'Joint partner solution architecture and advisory', 'partner advisory', 'licensing expansion', 'hyperscaler alliance', 'monetization', 'co-sell', 'vendor licensing', literal 'P&L', 'blueprint accelerators', or 'reference blueprints'.
5. Keep categories mutually distinct with ZERO overlap and ZERO internal pipeline/runtime jargon: keep model-risk, operating governance, BCBS 239, insurer security/standards readiness, and regulatory risk strictly in "AI Governance, Model Risk & Compliance" and keep cloud-infrastructure strategy ('Public-versus-private cloud strategy', 'cloud strategy') in "Cloud Architecture, Streaming & High-Performance Compute" (NEVER emit 'Runtime Control Gates' and NEVER place cloud-infrastructure strategy or insurer security/standards readiness in "Executive AI & Engineering Leadership", which stays strictly on scaling ML/AI and data engineering organizations, enterprise AI operating models, executive technology strategy/advisory, and portfolio/operating-model delivery with ZERO 'board-level', ZERO 'board technology vision', and ZERO 'across regulated lines'); NEVER emit opaque internal runtime shorthand such as 'direct durable writes', 'Bounded execution without direct durable writes', 'Bounded L2 execution', literal 'MLOps', 'Production reliability lifecycle for machine learning', 'LLM judge rubric', 'Automated LLM judge rubric quality assurance', 'exit enforcement', 'exit control', 'x1/x2/x3', or 'runtime spine' (use executive plain-English terms like 'Tool-sandboxed agent execution', 'Governed agentic execution boundaries', 'Automated AI evaluation and quality assurance', 'AI CI/CD, observability, and production reliability', and 'Confidence-calibrated human oversight workflows').
6. In every term, {COMPETENCY_PLAIN_TERM_RULE}. Within each category, {COMPETENCY_SIBLING_PHRASE_RULE}. Across the grid, {COMPETENCY_ECHO_RULE}. Replace generic table-stakes phrases (like 'stakeholder alignment across delivery teams') with concrete executive AI/cloud/risk mechanisms grounded in ALLOWED GROUNDED FACTS.
7. PRESERVE ALL {n_alloc_units} ALLOCATED UNITS: Keep EVERY existing allocation_claim_unit_id, source_skill_ids, source_fact_id, competency_bundle_id, resume_display_label, and frozen graph binding intact in your output (you may reword a term's text from the verified evidence shown, never its ids); never add a term without an allocation_claim_unit_id.

OUTPUT FORMAT:
Return a JSON object:
{{
  "repaired_competencies": [
    {{
      "category_label": "Agentic Control Plane & Orchestration",
      "competency_bundle_id": "ccb_agentic_platforms",
      "terms": [
        {{"term": "<{COMPETENCIES_TERM_MIN_WORDS}-{COMPETENCIES_TERM_MAX_WORDS} word capability noun phrase>", "source_fact_id": "<the term's existing source_fact_id>", "source_fact_ids": ["<the term's existing source_fact_id>"], "allocation_claim_unit_id": "<the term's existing allocation_claim_unit_id, when it has one>"}}
      ]
    }}
  ],
  "rationale": "Explanation of fixes"
}}
"""
    return prompt + _role_needs_text("competencies")


def _build_competency_unit_rewrite_prompt(
    request: dict[str, Any],
    diagnostic: dict[str, Any],
    targeting_context: dict[str, Any] | None,
) -> str:
    """Bounded Skills rewrite: only the failing allocated units, each with the evidence it may use.

    ``request`` comes from ``competency_unit_rewrite_request``. Frozen units are shown read-only so
    the model can avoid repeating their words and the rare signature terms they already name; it
    returns text for the listed units only.
    """
    tc = dict(targeting_context or {})
    t_role = str(tc.get("target_title") or tc.get("target_role") or "Executive").strip()
    t_company = str(tc.get("target_company") or "Enterprise").strip()
    jd_text = str(tc.get("jd_text") or "").strip()
    findings = [str(f) for f in diagnostic.get("findings") or []][:12]
    suggestions = [str(s) for s in diagnostic.get("remediation_suggestions") or []][:6]
    forbidden_cred_str = ", ".join(f"'{tok.capitalize()}'" for tok in COMPETENCIES_FORBIDDEN_CREDENTIAL_TOKENS)
    frozen_lines = [
        f'- {u.get("allocation_claim_unit_id")} ({u.get("competency_bundle_id")}): "{u.get("term")}"'
        for u in request.get("frozen_units") or []
        if isinstance(u, dict)
    ]
    reword_blocks: list[str] = []
    for u in request.get("units_to_reword") or []:
        if not isinstance(u, dict):
            continue
        current = str(u.get("current_term") or "")
        block = [
            f'- allocation_claim_unit_id="{u.get("allocation_claim_unit_id")}", competency_bundle_id="{u.get("competency_bundle_id")}"',
            f'  current term: "{current}"' if current else "  current term: (none yet; the section has no term for this unit)",
            "  fails: " + ("; ".join(str(r) for r in u.get("failing_reasons") or []) or "see DIAGNOSTIC FEEDBACK"),
            f'  skill wording: "{u.get("skill_wording") or ""}"',
        ]
        if str(u.get("category_heading") or "").strip():
            block.insert(1, f'  printed under the heading: "{u.get("category_heading")}"')
        if str(u.get("verified_evidence") or "").strip():
            block.append(f'  verified evidence: "{u.get("verified_evidence")}"')
        reword_blocks.append("\n".join(block))
    heading_lines = [f'- "{h}"' for h in request.get("category_headings") or [] if str(h).strip()]
    budgets = request.get("word_budgets") or {}
    budget_lines = [
        f"- '{w}': at most {n} more use(s) across all reworded terms" for w, n in sorted(budgets.items())
    ]
    signature_rule = competency_signature_term_rule(int(request.get("max_signature_term_uses") or 1))
    taken_signatures = [str(t) for t in request.get("signature_terms_in_frozen_units") or [] if str(t).strip()]
    n_reword = len(reword_blocks)
    return f"""You are an elite executive resume editor. Reword ONLY the {n_reword} Core Competencies terms listed under TERMS_TO_REWORD; every other term is frozen and stays exactly as written.

TARGETING CONTEXT ONLY (NOT PROOF; use for relevance, never as candidate experience):
- Target Role: {t_role}
- Target Company: {t_company}
- Job Description: {jd_text or "(none)"}

FROZEN TERMS (read-only context: they stay exactly as written; never return them):
{chr(10).join(frozen_lines) if frozen_lines else "(none)"}

CATEGORY HEADINGS (printed above the terms; fixed, never return them):
{chr(10).join(heading_lines) if heading_lines else "(none)"}

TERMS_TO_REWORD:
{chr(10).join(reword_blocks)}

WORD BUDGETS (words the section already repeats too often, after counting the frozen terms):
{chr(10).join(budget_lines) if budget_lines else "(none)"}

DIAGNOSTIC FEEDBACK:
- Findings: {json.dumps(findings)}
- Suggestions: {json.dumps(suggestions)}

RULES:
1. {COMPETENCY_TERM_EVIDENCE_RULE}: reword from the verified evidence shown for that unit (its skill wording and, where present, its verified evidence); add no scope, scale, tools, domains, industries, employers or metrics they do not state.
2. Each term is ONE {COMPETENCIES_TERM_MIN_WORDS} to {COMPETENCIES_TERM_MAX_WORDS} word executive capability noun phrase: no sentence, no leading article, no trailing period, no bullet marker, no em dash, no first person, no credential names ({forbidden_cred_str}), and no restated experience bullet.
3. In each unit, {COMPETENCY_PLAIN_TERM_RULE}; {COMPETENCY_INTERNAL_NAME_RULE}.
4. No non-stopword may appear more than {COMPETENCY_MAX_CONTENT_WORD_REPEAT} times across the whole section, frozen terms included: stay within WORD BUDGETS and do not reuse a frozen term's wording.
5. Keep every allocation_claim_unit_id exactly as given and return exactly one entry per unit in TERMS_TO_REWORD, nothing else.
6. {signature_rule}, frozen terms included. Rare signature terms the frozen terms already name: {", ".join(taken_signatures) if taken_signatures else "(none)"}.
7. Within each competency_bundle_id, {COMPETENCY_SIBLING_PHRASE_RULE}; frozen terms of the same competency_bundle_id count as siblings.
8. {COMPETENCY_ECHO_RULE}; frozen terms and every heading in CATEGORY HEADINGS count.

OUTPUT FORMAT:
Return a JSON object:
{{
  "reworded_terms": [
    {{"allocation_claim_unit_id": "<a unit id from TERMS_TO_REWORD>", "term": "<{COMPETENCIES_TERM_MIN_WORDS}-{COMPETENCIES_TERM_MAX_WORDS} word capability noun phrase>"}}
  ],
  "rationale": "What changed for each unit"
}}
"""


def _repair_competency_units(
    *,
    candidate_data: dict[str, Any],
    diagnostic: dict[str, Any],
    request: dict[str, Any],
    targeting_context: dict[str, Any] | None,
    use_mock: bool,
    original_snippet: str,
    artifact_dir: Path | None,
) -> tuple[dict[str, Any], ExecutiveVoiceRepairReceipt]:
    """Bounded Skills rewrite: the drafter rewords the failing units; the section is composed by unit id.

    Frozen units keep their text verbatim. With no live drafter (mock or test harness) nothing is
    reworded and the repair reports failure, so the caller keeps its section.
    """
    from apps_rg.runtime.sections.competency_term_slots import compose_competencies_from_unit_rewrites

    comps_in = [c for c in candidate_data.get("competencies") or [] if isinstance(c, dict)]
    n_sent = len(request.get("units_to_reword") or [])
    n_frozen = len(request.get("frozen_units") or [])
    updated_data = dict(candidate_data)
    applied: list[str] = []
    if not n_sent:
        mech = "none"
        notes = "bounded unit rewrite: no unit to reword"
    elif use_mock:
        mech = "none"
        notes = f"bounded unit rewrite: no live drafter, {n_sent} unit(s) left unchanged"
    else:
        prompt = _build_competency_unit_rewrite_prompt(request, diagnostic, targeting_context)
        resp = _call_llm_repair("competencies", prompt, model=DEFAULT_REPAIR_MODEL)
        composed, applied = compose_competencies_from_unit_rewrites(
            comps_in,
            request,
            resp.get("reworded_terms") if isinstance(resp, dict) else None,
        )
        mech = "llm_unit_rewrite" if applied else "llm_unit_rewrite_unresolved"
        if applied:
            updated_data["competencies"] = composed
        notes = f"bounded unit rewrite: {len(applied)}/{n_sent} sent unit(s) reworded, {n_frozen} frozen"
    receipt = ExecutiveVoiceRepairReceipt(
        section_id="competencies",
        repair_attempted=True,
        repair_succeeded=bool(applied),
        repair_mechanism=mech,
        diagnostic_summary=diagnostic,
        repaired_fields=("competencies",),
        original_snippet=original_snippet,
        repaired_snippet=", ".join(applied)[:200],
        notes=notes,
    )
    from apps_rg.runtime.providers.wallclock_http_guard import is_lane_or_dir_cancelled

    if artifact_dir and not is_lane_or_dir_cancelled(artifact_dir):
        try:
            (artifact_dir / "x1_repair_receipt.json").write_text(json.dumps(receipt.to_dict(), indent=2), encoding="utf-8")
        except OSError:
            pass
    return updated_data, receipt


def _mock_repair(
    section_id: str,
    candidate_data: dict[str, Any],
    diagnostic: dict[str, Any],
) -> tuple[dict[str, Any], bool, str]:
    """Deterministic fast-path repair when LLM is unavailable or for testing."""
    sec = section_id.lower()
    updated = dict(candidate_data)

    if sec == "executive_summary":
        text = str(candidate_data.get("resume_display_text") or "").strip()
        sentences = _split_into_sentences(text)
        flagged = diagnostic.get("cited_sentence_indexes") or []
        findings_str = " ".join(diagnostic.get("findings") or []).lower()

        while len(sentences) < 3:
            sentences.append(
                "Delivered measurable engineering leverage and operational velocity across enterprise platforms."
            )
        sentences = sentences[:4]

        if (3 in flagged or 4 in flagged or "credential dump" in findings_str) and len(sentences) >= 3:
            sentences[-1] = (
                "Orchestrated cross-functional operational improvements delivering measurable savings and resilience across enterprise platforms."
            )
        if 0 in flagged or 1 in flagged or "dynamic" in sentences[0].lower() or "generic" in findings_str:
            sentences[0] = (
                "Technology strategy executive who aligns large-scale platform engineering with enterprise business objectives."
            )

        updated["resume_display_text"] = " ".join(sentences)
        return updated, True, "deterministic_fast_path"

    elif sec == "headline":
        repaired = "Enterprise AI Platform Leader | Enterprise Platform Architecture | Cloud Systems | Regulated Delivery"
        updated["headline_line"] = repaired
        return updated, True, "deterministic_fast_path"

    elif sec == "competencies":
        comps = candidate_data.get("competencies")
        if isinstance(comps, list) and comps:
            cleaned = []
            for item in comps:
                if isinstance(item, dict):
                    disp_label = str(item.get("resume_display_label") or "").replace("—", ":").strip()
                    cat = str(
                        item.get("category_label")
                        or item.get("display_label")
                        or item.get("category")
                        or item.get("name")
                        or ""
                    ).replace("—", ":").strip()
                    cleaned_item = dict(item)
                    cleaned_item["category"] = cat
                    cleaned_item["category_label"] = cat
                    if "resume_display_label" in cleaned_item:
                        cleaned_item["resume_display_label"] = disp_label or cat
                    raw_terms = item.get("terms") or item.get("skills") or item.get("items") or []
                    cleaned_terms = []
                    for t in raw_terms:
                        if isinstance(t, dict):
                            t_copy = dict(t)
                            if "term" in t_copy:
                                t_copy["term"] = str(t_copy["term"]).replace("—", ":").strip()
                            if "text" in t_copy:
                                t_copy["text"] = str(t_copy["text"]).replace("—", ":").strip()
                            cleaned_terms.append(t_copy)
                        else:
                            cleaned_terms.append(str(t).replace("—", ":").strip())
                    cleaned_item["terms"] = cleaned_terms
                    cleaned_item["skills"] = [
                        str(t.get("term") or t.get("text") if isinstance(t, dict) else t)
                        .replace("—", ":")
                        .strip()
                        for t in cleaned_terms
                    ]
                    cleaned.append(cleaned_item)
                elif isinstance(item, str):
                    cleaned.append(item.replace("—", ":").strip())
            while len(cleaned) < 6:
                cleaned.append({"category": "Strategic Leadership", "category_label": "Strategic Leadership", "terms": ["Executive Alignment", "Talent Governance"], "skills": ["Executive Alignment", "Talent Governance"]})
            cleaned = cleaned[:8]
            updated["competencies"] = cleaned
        else:
            updated["competencies"] = [
                {"category": "Enterprise Architecture", "category_label": "Enterprise Architecture", "skills": ["Cloud Infrastructure", "Distributed Systems"], "terms": ["Cloud Infrastructure", "Distributed Systems"]},
                {"category": "Strategic AI Delivery", "category_label": "Strategic AI Delivery", "skills": ["LLM Evaluation", "Agentic Systems"], "terms": ["LLM Evaluation", "Agentic Systems"]},
                {"category": "Engineering Operations", "category_label": "Engineering Operations", "skills": ["DevOps Governance", "FinOps Optimization"], "terms": ["DevOps Governance", "FinOps Optimization"]},
                {"category": "Executive Leadership", "category_label": "Executive Leadership", "skills": ["Talent Density", "Board Communications"], "terms": ["Talent Density", "Board Communications"]},
                {"category": "Security & Resilience", "category_label": "Security & Resilience", "skills": ["Zero-Trust Posture", "SOC2 Governance"], "terms": ["Zero-Trust Posture", "SOC2 Governance"]},
                {"category": "Product Alignment", "category_label": "Product Alignment", "skills": ["Technical Roadmapping", "Commercial Velocity"], "terms": ["Technical Roadmapping", "Commercial Velocity"]},
            ]
        return updated, True, "deterministic_fast_path"

    return candidate_data, False, "none"


def _parse_ide_cli_json_response(cli_res: Any) -> dict[str, Any] | None:
    """Parse a JSON object from a CLI result (structured_output, fenced, or prose-wrapped)."""
    structured = getattr(cli_res, "structured_output", None)
    if isinstance(structured, dict):
        return structured
    raw = str(getattr(cli_res, "response", None) or "").strip()
    if not raw:
        return None
    fenced = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", raw, flags=re.DOTALL)
    candidates = [fenced.group(1).strip()] if fenced else []
    clean = re.sub(r"^```(?:json)?\s*", "", raw)
    clean = re.sub(r"\s*```$", "", clean).strip()
    candidates.append(clean)
    first_brace = raw.find("{")
    last_brace = raw.rfind("}")
    if first_brace != -1 and last_brace > first_brace:
        candidates.append(raw[first_brace : last_brace + 1].strip())
    for candidate in candidates:
        try:
            parsed = json.loads(candidate)
            if isinstance(parsed, dict):
                return parsed
        except (ValueError, TypeError):
            continue
    return None


REPAIR_CLI_TIMEOUT_S = 120


def _call_llm_repair(
    section_id: str,
    prompt: str,
    model: str = DEFAULT_REPAIR_MODEL,
) -> dict[str, Any] | None:
    """Run one bounded repair pass: Claude drafts via the headless Claude CLI, OpenAI CLI audits.

    The drafter is an approved Claude model on the operator's signed-in, keyless Claude CLI; the
    cross-family factual auditor (``DEFAULT_AUDITOR_MODEL``) runs on the keyless headless OpenAI CLI with
    the section's Slot 2 judge model and effort. There is no keyed HTTP fallback: an unavailable CLI or an
    unparsable answer returns ``None`` and the caller keeps the original section.
    """
    is_auditor = model == DEFAULT_AUDITOR_MODEL
    if is_auditor:
        from apps_rg.runtime.judges.section_judge_profile import judge_tier_label
        from apps_rg.runtime.judges.x1d_ide_cli import (
            ide_cli_unavailable_reason,
            judge_slot_effort,
            second_judge_model,
            uses_ide_cli_judges,
        )

        if not uses_ide_cli_judges(get_runtime_environ()) or ide_cli_unavailable_reason(get_runtime_environ()):
            return None
        try:
            from apps_rg.runtime.providers.openai_cli_transport import run_openai_cli
            from apps_rg.runtime.providers.ide_cli_generation import (
                _resolved_openai_cli_bin,
                assert_openai_cli_reasoning_model,
            )

            auditor_slug, _ = second_judge_model(section_id)
            auditor_slug = assert_openai_cli_reasoning_model(auditor_slug, context="executive_voice_repair.auditor")
            cli_res = run_openai_cli(
                f"{prompt}\n\nReturn ONLY valid JSON with no markdown fences and no tool calls.",
                auditor_slug,
                effort=judge_slot_effort("openai_chatgpt", judge_tier_label(section_id)),
                timeout_s=REPAIR_CLI_TIMEOUT_S,
                openai_cli_bin=_resolved_openai_cli_bin(),
            )
            return _parse_ide_cli_json_response(cli_res)
        except Exception:  # guardian: allow-broad-exception -- optional voice repair auditor returns None on CLI or parse failure
            return None

    from apps_rg.runtime.providers.ide_cli_generation import (
        _resolved_claude_bin,
        cli_drafting_desktop_bundle_allowed,
        cli_drafting_unavailable_reason,
        uses_cli_drafting,
    )

    environ = get_runtime_environ()
    if not uses_cli_drafting(environ, model=model) or cli_drafting_unavailable_reason(environ):
        return None
    try:
        from infrastructure.sdks_mcps.host_cli_drafting_transport import run_claude

        effort = str(resolve("repair.executive_voice").params.get("effort") or "").strip().lower() or None
        cli_res = run_claude(
            prompt,
            model=model,
            effort=effort,
            system_prompt="Return ONLY valid JSON with no markdown fences and no commentary.",
            timeout_s=REPAIR_CLI_TIMEOUT_S,
            claude_bin=_resolved_claude_bin(environ),
            allow_desktop_bundle=cli_drafting_desktop_bundle_allowed(),
        )
        return _parse_ide_cli_json_response(cli_res)
    except Exception:  # guardian: allow-broad-exception -- optional voice repair returns None on CLI or parse failure
        return None


class ExecutiveVoiceRepairAgent:
    """Autonomous agent that diagnoses and repairs semantic voice flaws in key resume sections."""

    def __init__(self, model: str = DEFAULT_REPAIR_MODEL) -> None:
        self.model = model

    def repair(
        self,
        *,
        section_id: str,
        candidate_data: dict[str, Any],
        diagnostic: dict[str, Any],
        allowed_facts: list[dict[str, Any]] | None = None,
        targeting_context: dict[str, Any] | None = None,
        mock_mode: bool = False,
        artifact_dir: Path | None = None,
        evidence_block: str = "",
    ) -> tuple[dict[str, Any], ExecutiveVoiceRepairReceipt]:
        return repair_section_with_executive_voice_agent(
            section_id=section_id,
            candidate_data=candidate_data,
            diagnostic=diagnostic,
            allowed_facts=allowed_facts,
            targeting_context=targeting_context,
            mock_mode=mock_mode,
            artifact_dir=artifact_dir,
            evidence_block=evidence_block,
        )


def repair_section_with_executive_voice_agent(
    *,
    section_id: str,
    candidate_data: dict[str, Any],
    diagnostic: dict[str, Any],
    allowed_facts: list[dict[str, Any]] | None = None,
    targeting_context: dict[str, Any] | None = None,
    mock_mode: bool = False,
    artifact_dir: Path | None = None,
    evidence_block: str = "",
) -> tuple[dict[str, Any], ExecutiveVoiceRepairReceipt]:
    """Execute bounded executive voice repair for executive_summary, headline, or competencies.

    ``evidence_block`` (headline) is the statement view the headline judges read, each statement with the
    id a pillar must declare."""
    sec = str(section_id).strip().lower()
    if sec not in {"executive_summary", "headline", "competencies"}:
        return candidate_data, ExecutiveVoiceRepairReceipt(
            section_id=sec, repair_attempted=False, repair_succeeded=False,
            repair_mechanism="none", diagnostic_summary=diagnostic,
            notes=f"section {sec!r} not in Executive Voice repair scope",
        )
    if not executive_voice_repair_enabled():
        return candidate_data, ExecutiveVoiceRepairReceipt(
            section_id=sec, repair_attempted=False, repair_succeeded=False,
            repair_mechanism="none", diagnostic_summary=diagnostic,
            notes="Executive voice repair disabled via configuration",
        )
    if not diagnostic.get("repair_needed", False):
        return candidate_data, ExecutiveVoiceRepairReceipt(
            section_id=sec, repair_attempted=False, repair_succeeded=True,
            repair_mechanism="none", diagnostic_summary=diagnostic,
            notes="Section already passes X1D; no repair needed",
        )

    original_snippet = ""
    if sec == "executive_summary":
        original_snippet = str(candidate_data.get("resume_display_text") or "")[:200]
    elif sec == "headline":
        original_snippet = str(candidate_data.get("headline_line") or "")
    elif sec == "competencies":
        comps = candidate_data.get("competencies") or []
        original_snippet = f"{len(comps)} categories"

    from apps_rg.runtime.env_bootstrap import is_pytest_or_test_harness_env
    from apps_rg.runtime.providers.ide_cli_generation import (
        cli_drafting_unavailable_reason,
        uses_cli_drafting,
    )

    is_test = is_pytest_or_test_harness_env() or ("pytest" in sys.modules)
    is_cli_ready = uses_cli_drafting(model=DEFAULT_REPAIR_MODEL) and not cli_drafting_unavailable_reason()

    if not mock_mode and not is_cli_ready and not is_test:
        raise RuntimeError(
            f"LIVE_REPAIR_CLI_REQUIRED: the headless Claude CLI drafter is unavailable for "
            f"ExecutiveVoiceRepairAgent on '{sec}'; run `python -m apps_rg doctor` and fix ide_cli_generation. "
            "No provider API key is used. Silent mock degradation is strictly forbidden in production runtime."
        )

    unit_request = diagnostic.get("competency_unit_rewrite") if sec == "competencies" else None
    if isinstance(unit_request, dict):
        return _repair_competency_units(
            candidate_data=candidate_data,
            diagnostic=diagnostic,
            request=unit_request,
            targeting_context=targeting_context,
            use_mock=bool(mock_mode or (not is_cli_ready and is_test)),
            original_snippet=original_snippet,
            artifact_dir=artifact_dir,
        )

    if mock_mode or (not is_cli_ready and is_test):
        updated_data, ok, mech = _mock_repair(sec, candidate_data, diagnostic)
        repaired_snippet = ""
        if sec == "executive_summary":
            repaired_snippet = str(updated_data.get("resume_display_text") or "")[:200]
        elif sec == "headline":
            repaired_snippet = str(updated_data.get("headline_line") or "")
        elif sec == "competencies":
            comps = updated_data.get("competencies") or []
            repaired_snippet = f"{len(comps)} categories"

        receipt = ExecutiveVoiceRepairReceipt(
            section_id=sec,
            repair_attempted=True,
            repair_succeeded=ok,
            repair_mechanism=mech,
            diagnostic_summary=diagnostic,
            repaired_fields=(
                ("resume_display_text",)
                if sec == "executive_summary"
                else ("headline_line",)
                if sec == "headline"
                else ("competencies",)
            ),
            original_snippet=original_snippet,
            repaired_snippet=repaired_snippet,
            notes="Deterministic mock repair executed successfully",
        )
        from apps_rg.runtime.providers.wallclock_http_guard import is_lane_or_dir_cancelled
        if artifact_dir and not is_lane_or_dir_cancelled(artifact_dir):
            try:
                (artifact_dir / "x1_repair_receipt.json").write_text(
                    json.dumps(receipt.to_dict(), indent=2), encoding="utf-8"
                )
            except OSError:
                pass
        return updated_data, receipt

    updated_data = dict(candidate_data)
    ok = False
    mech = "llm_repair_agent"
    failure = ""

    if sec == "executive_summary":
        prompt = _build_executive_summary_repair_prompt(
            str(candidate_data.get("resume_display_text") or ""), diagnostic, allowed_facts, targeting_context,
        )
        resp = _call_llm_repair(sec, prompt, model=DEFAULT_REPAIR_MODEL)
        if resp and isinstance(resp.get("repaired_text"), str):
            proposed_text = resp["repaired_text"].strip()
            auditor_prompt = (
                f"You are a strict cross-family factual auditor. Audit the candidate revision against ALLOWED FACTS: {json.dumps(allowed_facts or [])}.\n"
                f"Candidate Draft:\n{proposed_text}\n\n"
                'Return ONLY a JSON object with this exact schema:\n{"disposition": "PASS" | "FAIL", "violated_facts": [], "repair_hint": ""}'
            )
            audit_resp = _call_llm_repair(sec, auditor_prompt, model=DEFAULT_AUDITOR_MODEL)
            if isinstance(audit_resp, dict) and str(audit_resp.get("disposition", "")).upper() == "PASS" and not audit_resp.get("violated_facts"):
                repaired_sents = _split_into_sentences(proposed_text)
                if 3 <= len(repaired_sents) <= 4:
                    updated_data["resume_display_text"] = proposed_text
                    prior_ledger = updated_data.get("claim_ledger")
                    if isinstance(prior_ledger, list) and prior_ledger:
                        all_prior_ids: list[str] = []
                        for row in prior_ledger:
                            if isinstance(row, dict):
                                for fid in row.get("source_fact_ids") or []:
                                    s = str(fid).strip()
                                    if s and s not in all_prior_ids:
                                        all_prior_ids.append(s)
                        synced_ledger: list[dict[str, Any]] = []
                        for idx, sent in enumerate(repaired_sents):
                            base_row = (
                                dict(prior_ledger[idx])
                                if idx < len(prior_ledger) and isinstance(prior_ledger[idx], dict)
                                else {"source_fact_ids": list(all_prior_ids)}
                            )
                            base_row["claim_text"] = sent
                            base_row["claim"] = sent[:80]
                            synced_ledger.append(base_row)
                        updated_data["claim_ledger"] = synced_ledger
                    ok = True
                    mech = "a2a_socratic_repair_loop"
            else:
                mech = "a2a_socratic_repair_loop_failed_audit"

    elif sec == "headline":
        from apps_rg.runtime.validators.headline_x2 import (
            HEADLINE_WORD_MAX,
            HEADLINE_WORD_MIN,
            has_valid_headline_prefix,
            headline_word_count,
        )

        prompt = _build_headline_repair_prompt(
            str(candidate_data.get("headline_line") or ""), diagnostic, allowed_facts, targeting_context, evidence_block,
        )
        resp = _joined_headline_reply(
            _call_llm_repair(sec, prompt, model=DEFAULT_REPAIR_MODEL),
            str(candidate_data.get("headline_line") or ""),
            candidate_data.get("claim_ledger"),
        )
        if resp and isinstance(resp.get("repaired_headline"), str):
            hl = resp["repaired_headline"].strip()
            parts = [p.strip() for p in hl.split("|")]
            wc = headline_word_count(hl)
            if (
                len(parts) == 4
                and has_valid_headline_prefix(hl)
                and HEADLINE_WORD_MIN <= wc <= HEADLINE_WORD_MAX
            ):
                updated_data["headline_line"] = hl
                updated_data["claim_ledger"] = _headline_reply_ledger(resp)
                # The repaired headline's own self-report; the draft's self_check described other text.
                if isinstance(resp.get("self_check"), dict):
                    updated_data["self_check"] = dict(resp["self_check"])
                ok = True
            else:
                failure = (
                    f"the reply {hl!r} is not a valid headline: {len(parts)} segments (4 needed), {wc} words "
                    f"({HEADLINE_WORD_MIN} to {HEADLINE_WORD_MAX} needed), or an opening segment that is not accepted"
                )
        else:
            failure = "the writer gave no usable reply"

    elif sec == "competencies":
        comps_in = list(candidate_data.get("competencies") or [])
        prompt = _build_competencies_repair_prompt(comps_in, diagnostic, allowed_facts, targeting_context)
        resp = _call_llm_repair(sec, prompt, model=DEFAULT_REPAIR_MODEL)
        repaired_list = resp.get("repaired_competencies") if isinstance(resp, dict) else None
        if isinstance(repaired_list, list) and 6 <= len(repaired_list) <= 8:
            has_structured_terms = any(
                isinstance(t, dict)
                for c in comps_in
                if isinstance(c, dict)
                for t in (c.get("terms") or [])
            )
            if has_structured_terms:
                def _norm_label(val: Any) -> str:
                    return re.sub(r"[^a-z0-9]+", " ", str(val or "").lower()).strip()

                orig_dicts = [c for c in comps_in if isinstance(c, dict)]
                allowed_fact_id_pool: list[str] = []
                for af in allowed_facts or []:
                    if isinstance(af, dict):
                        fid = str(af.get("fact_id") or af.get("assertion_id") or "").strip()
                        if fid and fid not in allowed_fact_id_pool:
                            allowed_fact_id_pool.append(fid)
                all_orig_fact_ids: list[str] = []
                for oc in orig_dicts:
                    for fid in oc.get("source_fact_ids") or []:
                        sf = str(fid).strip()
                        if sf and sf not in all_orig_fact_ids:
                            all_orig_fact_ids.append(sf)
                    for ot in oc.get("terms") or []:
                        if isinstance(ot, dict):
                            for fid in ot.get("source_fact_ids") or ([ot.get("source_fact_id")] if ot.get("source_fact_id") else []):
                                sf = str(fid or "").strip()
                                if sf and sf not in all_orig_fact_ids:
                                    all_orig_fact_ids.append(sf)
                allowed_ids_set = set(allowed_fact_id_pool) | set(all_orig_fact_ids)
                fallback_fact_pool = all_orig_fact_ids or allowed_fact_id_pool

                by_bundle_id: dict[str, tuple[int, dict[str, Any]]] = {}
                by_label: dict[str, tuple[int, dict[str, Any]]] = {}
                for o_idx, oc in enumerate(orig_dicts):
                    for k in ("competency_bundle_id", "category_id"):
                        v = str(oc.get(k) or "").strip()
                        if v and v not in by_bundle_id:
                            by_bundle_id[v] = (o_idx, oc)
                    for k in ("category_label", "category", "resume_display_label", "label"):
                        nl = _norm_label(oc.get(k))
                        if nl and nl not in by_label:
                            by_label[nl] = (o_idx, oc)

                used_orig_indices: set[int] = set()
                merged_comps: list[dict[str, Any]] = []
                if not all(isinstance(rep_cat, dict) for rep_cat in repaired_list):
                    repaired_list_valid = False
                else:
                    repaired_list_valid = True
                if repaired_list_valid:
                    matched_indices: list[int | None] = [None] * len(repaired_list)
                    matched_identity_flags: list[bool] = [False] * len(repaired_list)
                    # Pass 1a: match by explicit competency_bundle_id / category_id first
                    for idx_c, rep_cat in enumerate(repaired_list):
                        for k in ("competency_bundle_id", "category_id"):
                            v = str(rep_cat.get(k) or "").strip()
                            if v and v in by_bundle_id and by_bundle_id[v][0] not in used_orig_indices:
                                m_idx = by_bundle_id[v][0]
                                matched_indices[idx_c] = m_idx
                                matched_identity_flags[idx_c] = True
                                used_orig_indices.add(m_idx)
                                break
                    # Pass 1b: match remaining entries by normalized category label
                    for idx_c, rep_cat in enumerate(repaired_list):
                        if matched_indices[idx_c] is not None:
                            continue
                        for k in ("category_label", "category", "resume_display_label", "label"):
                            nl = _norm_label(rep_cat.get(k))
                            if nl and nl in by_label and by_label[nl][0] not in used_orig_indices:
                                m_idx = by_label[nl][0]
                                matched_indices[idx_c] = m_idx
                                matched_identity_flags[idx_c] = True
                                used_orig_indices.add(m_idx)
                                break
                    # Pass 2: positional fallback only over remaining unused orig_dicts (matched_identity=False)
                    remaining_unused = [i for i in range(len(orig_dicts)) if i not in used_orig_indices]
                    for idx_c in range(len(repaired_list)):
                        if matched_indices[idx_c] is not None:
                            continue
                        if idx_c < len(orig_dicts) and idx_c not in used_orig_indices:
                            matched_indices[idx_c] = idx_c
                            remaining_unused.remove(idx_c)
                            used_orig_indices.add(idx_c)
                        elif remaining_unused:
                            pick = remaining_unused.pop(0)
                            matched_indices[idx_c] = pick
                            used_orig_indices.add(pick)
                for idx_c, rep_cat in enumerate(repaired_list if repaired_list_valid else []):
                    m_idx = matched_indices[idx_c]
                    orig_cat = orig_dicts[m_idx] if m_idx is not None else {}
                    matched_identity = matched_identity_flags[idx_c]

                    cat_label = (
                        str(
                            rep_cat.get("category")
                            or rep_cat.get("category_label")
                            or rep_cat.get("label")
                            or orig_cat.get("category_label")
                            or orig_cat.get("category")
                            or ""
                        )
                        .replace("—", ":")
                        .strip()
                    )
                    parsed_skills: list[tuple[str, dict[str, Any] | None]] = []
                    for s in (rep_cat.get("skills") or rep_cat.get("terms") or []):
                        raw_txt = (s.get("term") or s.get("text") or "") if isinstance(s, dict) else s
                        cleaned_txt = str(raw_txt or "").replace("—", ":").strip()
                        if cleaned_txt:
                            parsed_skills.append((cleaned_txt, s if isinstance(s, dict) else None))
                    orig_terms = [t for t in (orig_cat.get("terms") or []) if isinstance(t, dict)]

                    from apps_rg.runtime.reasoning.competencies_graph_pool import (
                        is_forbidden_partner_root_id,
                    )

                    _eff_bid_pre = str(
                        rep_cat.get("competency_bundle_id")
                        or (orig_cat.get("competency_bundle_id") if matched_identity else "")
                        or ""
                    ).strip()
                    _is_partner_cat = (
                        _eff_bid_pre == "ccb_partner_applied_ai_architecture"
                        or "partner" in cat_label.lower()
                    )
                    rep_cat_fact_ids = [
                        str(fid).strip()
                        for fid in (rep_cat.get("source_fact_ids") or [])
                        if str(fid).strip()
                        and (not allowed_ids_set or str(fid).strip() in allowed_ids_set)
                        and not (_is_partner_cat and is_forbidden_partner_root_id(str(fid).strip()))
                    ]
                    orig_cat_fact_ids: list[str] = []
                    for ot in orig_terms:
                        for fid in ot.get("source_fact_ids") or ([ot.get("source_fact_id")] if ot.get("source_fact_id") else []):
                            sf = str(fid or "").strip()
                            if (
                                sf
                                and sf not in orig_cat_fact_ids
                                and not (_is_partner_cat and is_forbidden_partner_root_id(sf))
                            ):
                                orig_cat_fact_ids.append(sf)
                    for fid in orig_cat.get("source_fact_ids") or []:
                        sf = str(fid).strip()
                        if (
                            sf
                            and sf not in orig_cat_fact_ids
                            and not (_is_partner_cat and is_forbidden_partner_root_id(sf))
                        ):
                            orig_cat_fact_ids.append(sf)

                    _safe_fallback_pool = (
                        [f for f in fallback_fact_pool if not is_forbidden_partner_root_id(f)]
                        if _is_partner_cat
                        else list(fallback_fact_pool)
                    ) or list(fallback_fact_pool)
                    cat_fact_ids = rep_cat_fact_ids or orig_cat_fact_ids or list(_safe_fallback_pool[:2])
                    if not cat_label or not parsed_skills or not cat_fact_ids:
                        merged_comps = []
                        break

                    from apps_rg.runtime.sections.competencies_rigor import MAX_ITEMS_PER_CATEGORY

                    orig_term_by_unit = {
                        str(t.get("allocation_claim_unit_id") or "").strip(): t
                        for t in orig_terms
                        if isinstance(t, dict) and str(t.get("allocation_claim_unit_id") or "").strip()
                    }
                    rebuilt_terms: list[dict[str, Any]] = []
                    for idx_t, (skill_str, rep_term_dict) in enumerate(parsed_skills[:MAX_ITEMS_PER_CATEGORY]):
                        rep_unit = str((rep_term_dict or {}).get("allocation_claim_unit_id") or "").strip()
                        if rep_unit and rep_unit in orig_term_by_unit:
                            # Bind a repaired term to its original unit by id, never by position.
                            template_t = dict(orig_term_by_unit[rep_unit])
                        else:
                            template_t = dict(orig_terms[idx_t]) if (matched_identity and idx_t < len(orig_terms)) else {}
                        template_t["term"] = skill_str
                        template_t["text"] = skill_str
                        rep_t_sids: list[str] = []
                        if rep_term_dict is not None:
                            rep_alloc_uid = str(rep_term_dict.get("allocation_claim_unit_id") or "").strip()
                            if rep_alloc_uid:
                                template_t["allocation_claim_unit_id"] = rep_alloc_uid
                            if isinstance(rep_term_dict.get("source_skill_ids"), list) and rep_term_dict.get("source_skill_ids"):
                                template_t["source_skill_ids"] = [str(x) for x in rep_term_dict["source_skill_ids"] if str(x).strip()]
                            raw_t_sids = list(rep_term_dict.get("source_fact_ids") or [])
                            if rep_term_dict.get("source_fact_id"):
                                raw_t_sids = [rep_term_dict.get("source_fact_id"), *raw_t_sids]
                            for fid in raw_t_sids:
                                sf = str(fid or "").strip()
                                if (
                                    sf
                                    and (not allowed_ids_set or sf in allowed_ids_set)
                                    and not (_is_partner_cat and is_forbidden_partner_root_id(sf))
                                    and sf not in rep_t_sids
                                ):
                                    rep_t_sids.append(sf)
                        if rep_t_sids:
                            t_sids = rep_t_sids
                        else:
                            t_sids = [
                                str(fid).strip()
                                for fid in (template_t.get("source_fact_ids") or [])
                                if str(fid).strip()
                                and not (_is_partner_cat and is_forbidden_partner_root_id(str(fid).strip()))
                            ]
                            if not t_sids:
                                t_sids = list(cat_fact_ids[:2])
                        template_t["source_fact_ids"] = t_sids
                        template_t["source_fact_id"] = t_sids[0]
                        rebuilt_terms.append(template_t)

                    from apps_rg.runtime.sections.competencies_v3_contract import (
                        resolve_approved_category_label,
                    )
                    from apps_rg.runtime.sections.competency_capability_evidence import (
                        visible_graph_surface_taxonomy_for_bundle,
                    )

                    updated_cat = dict(orig_cat) if (orig_cat and matched_identity) else {}
                    if not matched_identity:
                        for id_key in ("competency_bundle_id", "category_id"):
                            id_val = str(rep_cat.get(id_key) or "").strip()
                            if id_val:
                                updated_cat[id_key] = id_val
                    eff_bundle_id = str(
                        updated_cat.get("competency_bundle_id")
                        or rep_cat.get("competency_bundle_id")
                        or orig_cat.get("competency_bundle_id")
                        or ""
                    ).strip()
                    tax_id, tax_lbl = (
                        visible_graph_surface_taxonomy_for_bundle(eff_bundle_id)
                        if eff_bundle_id
                        else ("", "")
                    )
                    approved_lbl = (
                        resolve_approved_category_label(cat_label)
                        or tax_lbl
                        or resolve_approved_category_label(str(orig_cat.get("category_label") or ""))
                        or cat_label
                    )
                    if eff_bundle_id:
                        updated_cat["competency_bundle_id"] = eff_bundle_id
                    if tax_id and not updated_cat.get("category_id"):
                        updated_cat["category_id"] = tax_id
                    if tax_id and not updated_cat.get("taxonomy_category_id"):
                        updated_cat["taxonomy_category_id"] = tax_id
                    updated_cat["category"] = approved_lbl
                    updated_cat["category_label"] = approved_lbl
                    explicit_disp_lbl = str(
                        rep_cat.get("resume_display_label")
                        or (orig_cat.get("resume_display_label") if matched_identity else "")
                        or ""
                    ).replace("—", ":").strip()
                    if explicit_disp_lbl:
                        updated_cat["resume_display_label"] = explicit_disp_lbl
                    elif "resume_display_label" in updated_cat or cat_label != approved_lbl:
                        updated_cat["resume_display_label"] = cat_label
                    updated_cat["terms"] = rebuilt_terms
                    updated_cat["skills"] = [t["term"] for t in rebuilt_terms]
                    updated_cat["source_fact_ids"] = list(cat_fact_ids)
                    merged_comps.append(updated_cat)
                if merged_comps:
                    updated_data["competencies"] = merged_comps
                    ok = True
                    mech = "llm_repair_agent"
            elif not has_structured_terms:
                updated_data["competencies"] = repaired_list
                ok = True
                mech = "llm_repair_agent"

    if not ok:
        if mock_mode or is_test:
            updated_data, ok, mech = _mock_repair(sec, candidate_data, diagnostic)
        else:
            mech, updated_data = "llm_repair_unresolved", dict(candidate_data)

    repaired_snippet = (
        str(updated_data.get("resume_display_text") or "")[:200] if sec == "executive_summary"
        else str(updated_data.get("headline_line") or "") if sec == "headline"
        else f"{len(updated_data.get('competencies') or [])} categories"
    )
    receipt = ExecutiveVoiceRepairReceipt(
        section_id=sec, repair_attempted=True, repair_succeeded=ok, repair_mechanism=mech,
        diagnostic_summary=diagnostic,
        repaired_fields=(("resume_display_text",) if sec == "executive_summary" else ("headline_line",) if sec == "headline" else ("competencies",)),
        original_snippet=original_snippet, repaired_snippet=repaired_snippet,
        notes=failure or ("LLM repair pass executed" if mech == "llm_repair_agent" else "Fallback repair executed"),
    )
    from apps_rg.runtime.providers.wallclock_http_guard import is_lane_or_dir_cancelled
    if artifact_dir and not is_lane_or_dir_cancelled(artifact_dir):
        try:
            (artifact_dir / "x1_repair_receipt.json").write_text(json.dumps(receipt.to_dict(), indent=2), encoding="utf-8")
        except OSError:
            pass
    return updated_data, receipt


X1RepairAgent, X1RepairReceipt = ExecutiveVoiceRepairAgent, ExecutiveVoiceRepairReceipt
repair_section_with_x1_agent, x1_repair_enabled = repair_section_with_executive_voice_agent, executive_voice_repair_enabled
X1_REPAIR_MAX_ATTEMPTS, X1_REPAIR_AGENT_ENABLED_DEFAULT = EXECUTIVE_VOICE_REPAIR_MAX_ATTEMPTS, EXECUTIVE_VOICE_REPAIR_AGENT_ENABLED_DEFAULT

__all__ = [
    "DEFAULT_AUDITOR_MODEL", "DEFAULT_REPAIR_MODEL", "ExecutiveVoiceRepairAgent", "ExecutiveVoiceRepairReceipt",
    "EXECUTIVE_VOICE_REPAIR_AGENT_ENABLED_DEFAULT", "EXECUTIVE_VOICE_REPAIR_MAX_ATTEMPTS",
    "repair_section_with_executive_voice_agent", "executive_voice_repair_enabled", "_split_into_sentences",
    "X1RepairAgent", "X1RepairReceipt", "X1_REPAIR_AGENT_ENABLED_DEFAULT", "X1_REPAIR_MAX_ATTEMPTS",
    "repair_section_with_x1_agent", "x1_repair_enabled",
]

