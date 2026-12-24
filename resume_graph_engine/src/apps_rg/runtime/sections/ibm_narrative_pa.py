"""IBM narrative: PA compile via section_prompt_adapter (W7 mechanical).

Prompt semantics: accepted companion IBM bullets are the primary synthesis input for the
role capstone; C0 remains proof/provenance, and JD requirements remain targeting only.

Section-specific instructions are sourced from ``ibm_position_narrative_v1.yaml`` (design SSOT).
Generic shell slots remain ``strategic_tailor_v1`` via ``w7_strategic_tailor_shell_slots.yaml``.

W11-M4B SSOT: apps_rg.runtime.sections.ibm_narrative_pa."""

from __future__ import annotations

from pathlib import Path
import re
from typing import Any

import yaml

from apps_rg.prompt_assembly.contracts import EvidenceSource, PromptAssemblyInput
from apps_rg.runtime.bindings.section_prompt_adapter import SectionCompiledPrompt, compile_section_prompt
from apps_rg.runtime.contracts.prompt_validator_vocab_ssot import (
    ROLE_NARRATIVE_TAUGHT_JUDGE_CHECKS,
    companion_bullet_opening_verbs,
    employer_team_relation_rule,
    narrative_opener_examples,
    reserved_details_prompt_block,
    taught_judge_checks_rule,
)
from apps_rg.runtime.judges.section_role_needs_block import plan_with_role_needs, section_role_needs, writer_role_needs_text
from apps_rg.runtime.judges.writer_taught_judge_checks import judge_check_questions
from apps_rg.runtime.contracts.writer_limits_ssot import role_narrative_comma_rule, narrative_bullet_cosine_rule, narrative_length_rule
from apps_rg.runtime.dispatch.input_authority_prompt_block import finalize_section_compiled_with_proof_pool
from apps_rg.runtime.dispatch.unify_ibm_pa_common import (
    NARRATIVE_R0,
    jd_non_proof_block,
    load_w7_shell_slot_bodies,
)

_SPEC_PATH = (
    Path(__file__).resolve().parent.parent.parent / "prompt_assembly" / "templates" / "ibm_position_narrative_v1.yaml"
)
_SPEC_DOC: dict[str, Any] | None = None
_SPEC_PATH_MTIME: float | None = None


def _ibm_position_narrative_spec() -> dict[str, Any]:
    """Load spec from disk (reload when template file changes — pytest / dev iteration)."""
    global _SPEC_DOC, _SPEC_PATH_MTIME
    mtime = _SPEC_PATH.stat().st_mtime
    if _SPEC_DOC is None or _SPEC_PATH_MTIME != mtime:
        with _SPEC_PATH.open(encoding="utf-8") as handle:
            loaded = yaml.safe_load(handle)
        _SPEC_DOC = loaded if isinstance(loaded, dict) else {}
        _SPEC_PATH_MTIME = mtime
    return _SPEC_DOC


def _fact_lines(runtime_payload: dict[str, Any]) -> str:
    """Deprecated for C0 — narrative uses role episode bundles, not claim_text fact lines."""
    from apps_rg.runtime.sections.ibm_role_episode_evidence import (
        format_ibm_role_episode_evidence_pack,
    )

    return format_ibm_role_episode_evidence_pack(runtime_payload, section_id="ibm_narrative")


def _format_allowed_fact_ids(runtime_payload: dict[str, Any]) -> str:
    ids = list(runtime_payload.get("allowed_fact_ids") or [])
    lines = "\n".join(f"- {fid}" for fid in ids)
    return (
        "ALLOWED_SOURCE_FACT_IDS (deterministic gate surface; every token in claim_ledger[].source_fact_ids "
        "MUST be copied exactly from this list — no invented IDs):\n"
        f"{lines}\n"
    )


def _theme_family_summary(phrases: tuple[str, ...]) -> str:
    """Few-word summary of a theme's trigger vocabulary class (prefix-deduped, max 3 terms)."""
    picked: list[str] = []
    for phrase in phrases:
        p = str(phrase).strip()
        if not p or any(p.startswith(q) or q.startswith(p) for q in picked):
            continue
        picked.append(p)
        if len(picked) == 3:
            break
    return " / ".join(picked)


def _companion_mechanism_terms(companion_text: str) -> list[str]:
    from apps_rg.runtime.validators.narrative_quality_x2 import MECHANISM_VOCAB

    tokens = set(re.findall(r"[a-z0-9]+", str(companion_text or "").lower()))
    return sorted(tokens.intersection(MECHANISM_VOCAB))


def _companion_opening_verbs(companion_text: str) -> list[str]:
    """Sorted opening words of the finalized companion bullets, read as the overlap check reads them."""
    return sorted(companion_bullet_opening_verbs(companion_text))


_IBM_PREFERRED_OPENERS: tuple[str, ...] = (
    "Anchored",
    "Owned",
    "Steered",
    "Guided",
    "Drove",
    "Stewarded",
    "Championed",
    "Directed",
)


def _theme_budget_block(companion_text: str = "") -> str:
    """Structural theme budget the deterministic X2 ledger math enforces.

    Derived from ``IBM_NARRATIVE_THEME_TRIGGERS`` (the X2 theme-detection SSOT) so the prompt
    and the gate share provenance: the clause decomposer splits on ', establishing'
    (max 2 ledger rows) and each row may cite at most 2 bul_ibm_* roots, so a sentence that
    materially trips 5 theme families can NEVER satisfy both theme-coverage and
    clause-decomposition gates (live flap postW4fix_20260610_2200).

    PRODUCT_SHAPE exposes x2_ibm_narrative_forbidden_opener and
    x2_narrative_technical_specificity_floor; runtime I0 names the laws without
    enumerating X2 gate IDs.
    """
    mechanism_terms = _companion_mechanism_terms(companion_text)
    used_openers = set(_companion_opening_verbs(companion_text))
    allowed_openers = list(narrative_opener_examples(_IBM_PREFERRED_OPENERS, companion_text)) or [
        "Stewarded",
        "Championed",
        "Anchored",
        "Guided",
    ]
    used_openers_clause = (
        f" FORBIDDEN COMPANION OPENERS (already used by ACCEPTED_IBM_BULLETS — NEVER open with these): "
        f"{', '.join(v.capitalize() for v in sorted(used_openers))}."
        if used_openers
        else ""
    )
    thesis_guidance = (
        "- THESIS SHAPE & NATURAL EXECUTIVE VOICE (follow this intent, not a fixed string): frame "
        "the IBM regulated banking and insurance architecture and delivery remit concretely in ONE crisp executive sentence "
        "grounded in the C0 IBM role-episode evidence bundles (for partner/alliance target roles, foreground executive workshops, "
        "commercial pilot validation, and reusable AWS/AI accelerators; for internal enterprise technology, CIO/CTO/CAIO, banking, "
        "or insurance mandates, foreground enterprise cloud-platform modernization, data governance and regulatory auditability "
        "foundations, and reusable cloud/ML delivery assets across regulated banking and insurance accounts — NEVER center internal "
        "CIO/CAIO narratives on pre-sales workshops or pilot validation, NEVER inflate into corporate-wide 'IBM's ... mandate', "
        "NEVER open with 'Anchored ... engagements in', and NEVER echo 'connect/connected X with/to Y'), anchoring on at least one "
        "concrete mechanism token already present in the cited finalized ACCEPTED_IBM_BULLETS "
        "below (for example, AWS or cloud when present below, or DevSecOps release resilience / "
        "ML or NLP/ML decision support ONLY when framing higher-level remit without echoing bullet "
        "implementations). NEVER inject ungrounded mechanisms or themes such as 'executive BI "
        "advisory', 'NLP/ML decision support', 'cloud modernization', 'streaming', 'co-sell', or "
        "the literal word 'partner' / 'Partner' / 'alliance' / 'ecosystem' (do NOT echo the job "
        "title word 'Partner' in narrative_sentence) unless those exact mechanisms/themes appear "
        "in the finalized companion bullets below. Leave granular ML decision-support, compliance "
        "pipeline, and architecture implementations and metrics to the companion bullets. Keep it "
        f"crisp and readable on first pass ({narrative_length_rule()}). FORBIDDEN PHRASES: NEVER write "
        "\"client leadership\", \"Stewarded IBM client leadership\", \"guide compliant enterprise "
        "decisions\", \"establishing governed decision visibility\", \"connect adoption with enterprise value\", "
        "redundant \"AWS and cloud architecture\", \"Owned IBM's Partner remit\", "
        "\"Partner remit\", \"IBM's Lead Client Partner remit\", or \"Owned IBM's Partner role\" "
        "(auto-rejected by deterministic gates), and NEVER end with vague AI filler such as "
        "\"durable operating outcomes\", \"toward durable operating outcomes\", "
        "\"across complex transformation mandates\", \"complex transformation mandates\", or "
        "\"accountable enterprise decisions\". Do not duplicate companion ML decision-support or "
        "three-item "
        "companion bullet mechanism lists. Write one crisp, fluid executive sentence framing the "
        "role's client-account scope at IBM as the allowed facts state it (never add a mandate, purpose, or driver no allowed fact states) without repeating bullet lists or stacking "
        "comma-separated participial clauses (', uniting ..., establishing ...'). Do NOT force "
        "robotic ', establishing ... that converted ...' clause pileups and do NOT stack abstract "
        "consulting buzzwords ('traceable operating choices', 'executive buyer alignment'). Do not "
        "enumerate four program families in the opening clause.\n"
        if str(companion_text or "").strip()
        else "- THESIS SHAPE & NATURAL EXECUTIVE VOICE (follow this intent, not a fixed string): frame "
        "the IBM regulated banking and insurance architecture and delivery remit concretely in ONE crisp executive sentence "
        "grounded in the allowed C0 IBM role-episode evidence bundles (for partner/alliance target roles, foreground executive "
        "workshops, commercial pilot validation, and reusable AWS/AI accelerators; for internal enterprise technology, CIO/CTO/CAIO, "
        "banking, or insurance mandates, foreground enterprise cloud-platform modernization, data governance and regulatory "
        "auditability foundations, and reusable cloud/ML delivery assets across regulated banking and insurance accounts, anchoring "
        "on AWS/cloud or NLP/ML decision support only where grounded), leaving granular bullet "
        "implementations to the companion bullets. Keep it crisp and readable on first pass "
        f"({narrative_length_rule()}). FORBIDDEN PHRASES: NEVER write \"client leadership\", "
        "\"Stewarded IBM client leadership\", \"guide compliant enterprise decisions\", \"establishing governed decision visibility\", "
        "\"connect adoption with enterprise value\", redundant "
        "\"AWS and cloud architecture\", \"Owned IBM's Partner remit\", \"Partner remit\", or "
        "\"Owned IBM's Partner role\", and NEVER end with vague AI filler such as \"durable "
        "operating outcomes\", \"toward durable operating outcomes\", \"across complex "
        "transformation mandates\", or \"complex transformation mandates\". Write one crisp, fluid "
        "executive sentence framing the role's client-account scope at IBM as the allowed facts state it (never add a mandate, purpose, or driver no allowed fact states) without repeating "
        "bullet lists or stacking comma-separated participial clauses (', uniting ..., "
        "establishing ...'). Do NOT force robotic ', establishing ... that converted ...' "
        "clause pileups and do NOT stack abstract consulting buzzwords ('traceable operating "
        "choices', 'executive buyer alignment'). Do not enumerate four program families in the "
        "opening clause.\n"
    )
    lines = [
        "THEME BUDGET (STRUCTURAL — deterministic X2 ledger math, not style advice):",
        "- narrative_sentence may materially express AT MOST 4 of the 5 IBM bullet theme "
        "families currently finalized below, with AT MOST 2 theme families per clause; every "
        "theme family must cite its current bullet id.",
        "- The ', establishing' clause split yields at most 2 claim_ledger rows and each row "
        "may cite at most 2 bul_ibm_* roots, so a sentence tripping all 5 families can never "
        "pass both theme-coverage and clause-decomposition gates.",
        "- Choose the STRONGEST themes present in the finalized companion bullets; leave absent "
        "families completely unexpressed (do not even allude to their trigger vocabulary).",
        "- PER-CLAUSE LIMIT IS THE HARD PART (live failure 4x): packing a third family's "
        "vocabulary into the opening clause makes that family impossible to ledger-cover. "
        "Each clause names AT MOST TWO families - move the third family's vocabulary into "
        "the ', establishing' clause or drop it entirely.",
        thesis_guidance
        + "- GRAPH-ROOT CAUSALITY LAW: a claim_ledger row that cites two bul_ibm_* roots must use "
        "descriptive leadership wording such as 'Led' or 'Owned', never causal/result verbs such as "
        "drove, driving, yielded, resulted, increased, reduced, generated, or delivered. If a causal "
        "verb is essential, that row may cite exactly one bullet root.\n"
        "- OPENER LAW (deterministic opener gate; PRODUCT_SHAPE carries the gate ID): the sentence "
        "MUST begin with a past-tense action verb that is NOT used to open any companion bullet. "
        "NEVER open with a preposition or scene-setting lead-in (At/In/As/With/During/While/"
        "Throughout/Across/Within/From/Upon/Amid) - 'At IBM, ...' is auto-rejected. Avoid mechanical "
        "openers led/successfully/also/built/delivered/designed/implemented/architected/scaled/"
        "productized and avoid robotic AI filler openers like 'Operationalized'; "
        f"prefer {', '.join(allowed_openers)}.{used_openers_clause} "
        "Keep the employer anchor 'IBM' mid-sentence, never as the opener.",
    ]
    if mechanism_terms:
        lines.append(
            "- MECHANISM LAW: name at least one concrete mechanism/technology token that is "
            "actually present in a cited finalized bullet (never invent 'AWS' or 'pipeline' unless "
            "it appears in that list). Current supported tokens: "
            + ", ".join(mechanism_terms)
            + "."
        )
    else:
        lines.append(
            "- MECHANISM LAW: name at least one concrete mechanism/technology token from the "
            "cited proof, never from a generic example or targeting context."
        )
    lines.append(
        "- ANTI-ECHO COSINE LAW: synthesize the executive role thesis at a higher altitude without "
        "copying multi-word noun phrases from ACCEPTED_IBM_BULLETS, and never share a bullet's opening verb. "
        f"{narrative_bullet_cosine_rule()}"
    )
    companion_rows = [
        line.strip()
        for line in str(companion_text or "").splitlines()
        if re.search(r"\bbul_ibm_\d{3}\b", line)
    ]
    if companion_rows:
        lines.append("Current finalized bullet families (runtime authority):")
        lines.extend(f"- {line.lstrip('- ').strip()}" for line in companion_rows[:5])
    else:
        from apps_rg.runtime.validators.ibm_narrative_x2 import IBM_NARRATIVE_THEME_TRIGGERS

        lines.append("Legacy theme families (used only when finalized companion text is absent):")
        for fid, phrases in IBM_NARRATIVE_THEME_TRIGGERS:
            lines.append(f"- {fid}: {_theme_family_summary(phrases)}")
    return "\n".join(lines)


def _yaml_instruction_layers(
    spec: dict[str, Any],
    *,
    dynamic_companion: bool = False,
) -> str:
    chunks: list[str] = []
    purpose = str(spec.get("purpose") or "").strip()
    if purpose and not dynamic_companion:
        chunks.append(purpose)
    oath = str(spec.get("sovereign_oath") or "").strip()
    if oath:
        chunks.append(oath)

    ns = spec.get("north_star_semantic_contract")
    if isinstance(ns, str) and ns.strip() and not dynamic_companion:
        chunks.append("IBM NARRATIVE NORTH STAR (STYLE TARGET — PARAPHRASE ALLOWED):\n" + ns.strip())

    cc = spec.get("claim_ledger_coverage_contract")
    if isinstance(cc, str) and cc.strip() and not dynamic_companion:
        chunks.append("CLAIM_LEDGER THEME COVERAGE (DETERMINISTIC X2 GATE):\n" + cc.strip())

    sah = spec.get("source_authority_hierarchy")
    if isinstance(sah, dict):
        lines = ["SOURCE AUTHORITY (proof vs targeting):"]
        ps = sah.get("proof_sources")
        if isinstance(ps, list):
            lines.append("Proof sources: " + "; ".join(str(x) for x in ps))
        tc = sah.get("targeting_context_only")
        if isinstance(tc, list):
            lines.append("Targeting context only: " + ", ".join(str(x) for x in tc))
        ar = sah.get("authority_rules")
        if isinstance(ar, list):
            lines.append("Rules: " + " | ".join(str(x) for x in ar))
        chunks.append("\n".join(lines))

    ng = spec.get("narrative_complement_guidance")
    if isinstance(ng, dict) and not dynamic_companion:
        np = str(ng.get("purpose") or "").strip()
        if np:
            chunks.append(np)
        angles = ng.get("angle_options") or []
        if isinstance(angles, list) and angles:
            chunks.append("ANGLE OPTIONS:\n" + "\n".join(f"- {a}" for a in angles))
        avoid = ng.get("avoid") or []
        if isinstance(avoid, list) and avoid:
            chunks.append("AVOID:\n" + "\n".join(f"- {a}" for a in avoid))
        examples = ng.get("example_anti_patterns") or []
        if isinstance(examples, list) and examples:
            chunks.append(
                "EXAMPLE ANTI-PATTERNS:\n"
                + "\n".join(str(x) for x in examples if str(x).strip())
            )

    pe = spec.get("prompt_engineering_hardening")
    if isinstance(pe, dict) and not dynamic_companion:
        proc = pe.get("private_process")
        if isinstance(proc, list) and proc:
            chunks.append(
                "GENERATION DISCIPLINE (private; do not echo as instructions in JSON fields):\n"
                + "\n".join(f"- {str(p).strip()}" for p in proc if str(p).strip())
            )

    mh = spec.get("metric_handling_rules")
    if isinstance(mh, dict) and not dynamic_companion:
        lines: list[str] = ["METRIC HANDLING (from IBM narrative spec):"]
        dp = mh.get("default_policy")
        if isinstance(dp, str) and dp.strip():
            lines.append(f"DEFAULT POLICY: {dp.strip()}")
        fb = mh.get("from_bullets")
        if isinstance(fb, list):
            for row in fb:
                if isinstance(row, dict):
                    lines.append(f"- {row}")
        cra = mh.get("conceptual_references_allowed")
        if isinstance(cra, list):
            lines.append("CONCEPTUAL REFERENCES ALLOWED:")
            for item in cra:
                lines.append(f"  - {item}")
        chunks.append("\n".join(lines))

    ft = spec.get("forbidden_terms_in_narrative")
    if isinstance(ft, list) and ft:
        chunks.append(
            "FORBIDDEN TERMS (narrative):\n"
            + "\n".join(
                f"- {item.get('term', item)}" if isinstance(item, dict) else f"- {item}"
                for item in ft
            )
        )

    fp = spec.get("forbidden_patterns")
    if isinstance(fp, list) and fp:
        chunks.append(
            "FORBIDDEN PATTERNS:\n"
            + "\n".join(
                (
                    f"- {entry.get('pattern')}: {entry.get('action')}"
                    if isinstance(entry, dict)
                    else f"- {entry}"
                )
                for entry in fp
            )
        )

    return "\n\n".join(c for c in chunks if c.strip())


def _i0_from_spec(runtime_payload: dict[str, Any], companion_text: str = "") -> str:
    spec = _ibm_position_narrative_spec()
    header = runtime_payload["ibm_header"]
    layers = _yaml_instruction_layers(
        spec,
        dynamic_companion=bool(str(companion_text or "").strip()),
    )
    mechanical = (
        "<!-- UNIFY_IBM_PROMPT_CORE_LAW_V3 — section I0; X2 gate IDs in PRODUCT_SHAPE only -->\n\n"
        "ROLE:\n"
        "Write exactly ONE IBM role capstone sentence above five finalized bullets. "
        "This is a lightweight synthesis step: turn the accepted bullet themes into a higher-level role thesis. "
        "Do not redo first-principles graph selection; the finalized bullets already carry the hard proof work. "
        "The narrative states why the role mattered; the bullets prove what was delivered.\n\n"
        "OUTPUT MECHANICS:\n"
        "- Return RAW JSON only: first character {, last character }. No markdown fences.\n"
        "- Required JSON keys: narrative_sentence, selected_fact_plan, claim_ledger, jd_alignment, "
        "gap_notes, change_log, self_check.\n"
        "- narrative_sentence: exactly one crisp executive sentence; third person or implied subject; include the employer anchor "
        f"\"IBM\" once; no em dash; no inline source tags; {narrative_length_rule()}; {role_narrative_comma_rule()}.\n"
        "- claim_ledger: rows {claim_text, source_fact_ids}; claim_text non-empty after trim; "
        "source_fact_ids non-empty, ALLOWED_SOURCE_FACT_IDS only: cite the id whose statement tells that work, and for a "
        "finished bullet's theme that bullet's bul_ibm_* id.\n"
        "- Proof/targeting: pa_proof_binding_v1 + pa_targeting_only_v1 (pa_core_law_v1.yaml).\n"
        "- JD and briefing are targeting context only — never treated as résumé proof.\n"
        "- When ACCEPTED_IBM_BULLETS companion context exists (U-tier): use it as primary synthesis context "
        "for a role thesis — align strategically, never contradict, never paste companion lines.\n"
        "- gap_notes, change_log, self_check, claim_ledger text fields MUST avoid plumbing/test scaffolding "
        "phrases such as mocked_runtime_slice, 'provider not requested', mock_fallback, mocked_judge, "
        "\"plumbing only\", plumbing_only, or test-only (deterministic gates reject).\n\n"
        "IDENTITY (mandatory):\n"
        "- Do not include the candidate's given name, surname, initials, or full name — the résumé header "
        "already identifies them.\n"
        "- Use implied subject or role-first framing without naming the person.\n\n"
        "SCOPE:\n"
        "- Proof binds strictly to the IBM facts in ALLOWED_SOURCE_FACT_IDS.\n"
        "- No Unify / InsurTech / EY / education / certification / early-career facts.\n"
        f"- {employer_team_relation_rule('ibm_narrative')}\n"
        f"- {taught_judge_checks_rule(ROLE_NARRATIVE_TAUGHT_JUDGE_CHECKS, judge_check_questions('ibm_narrative'))}\n\n"
        f"READ-ONLY EMPLOYMENT CONTEXT (not copy-paste openers): employer={header['employer']}, "
        f"title={header['title']}, location={header['location']}, dates={header['start_date']} to "
        f"{header['end_date']}.\n\n"
        f"{_format_allowed_fact_ids(runtime_payload)}\n"
        f"{_theme_budget_block(companion_text)}\n\n"
        "COMPANION SYNTHESIS:\n"
        "- ACCEPTED_IBM_BULLETS are primary synthesis context after finalization; C0 remains proof/provenance.\n"
        "- Synthesize the higher-level IBM regulated banking and insurance role scope that the C0 IBM role-episode bundles state "
        "(for partner/alliance target roles: executive workshops, commercial pilot validation, and reusable AWS/AI accelerators; "
        "for internal enterprise technology, CIO/CTO/CAIO, banking, fintech, or insurance mandates: enterprise cloud-platform modernization, "
        "governed data and risk-model auditability foundations, and production ML decision-support execution across regulated financial-services "
        "and insurance accounts — NEVER center internal CIO/CAIO narratives on pre-sales workshops or pilot validation, and NEVER trail off "
        "into generic AI filler like 'advance adoption and enterprise value' or 'enterprise value realization'), without repeating companion bullet metrics.\n"
        "- Anchor on at least one concrete mechanism token already present in the cited current companion "
        "bullets (such as AWS, cloud, ML, CCAR, HPC, or microservices); NEVER use the literal word 'Partner' / 'partner', 'BI', 'streaming', "
        "or 'co-sell' unless present in ACCEPTED_IBM_BULLETS.\n"
        "- Prefer one clean executive sentence over a comma-packed mechanism list; bullets carry detailed proof.\n"
        "- Do not summarize all five bullets, repeat the KPI set, or spin a different role story not entailed by "
        "bul_ibm_* facts and the C0 IBM role-episode bundles.\n\n"
        f"{layers}"
    )
    ownership = reserved_details_prompt_block((runtime_payload.get("proof_pool_metadata") or {}).get("selected_graph_evidence_plan"))
    return mechanical.strip() + writer_role_needs_text("ibm_narrative", runtime_payload) + ibm_need_wording_rule(runtime_payload, companion_text) + ownership


def _is_partner_alliance_target(runtime_payload: dict[str, Any] | None) -> bool:
    if not isinstance(runtime_payload, dict):
        return False
    title_low = str(runtime_payload.get("target_title") or "").strip().lower()
    return any(tok in title_low for tok in ("partner", "alliance", "ecosystem", "channel", "gtm"))


def _listed_needs(runtime_payload: dict[str, Any] | None) -> list[dict[str, Any]]:
    return section_role_needs("ibm_narrative", plan_with_role_needs(runtime_payload or {}))


def ibm_need_wording_rule(runtime_payload: dict[str, Any] | None, companion_text: str) -> str:
    """How a listed need is told when no finished bullet tells it ("" for a section with no list).

    The rules above and below hold the sentence to the bullets' themes, mechanisms and ids. A need is often work the
    bullets leave to this sentence, so a writer that followed them hid what the work was, and both judges marked the
    need as missing.
    """
    from apps_rg.runtime.validators.narrative_quality_x2 import MECHANISM_VOCAB

    if not (needs := _listed_needs(runtime_payload)):
        return ""
    named = {w for need in needs for w in re.findall(r"[a-z0-9]+", str(need.get("statement") or "").lower())}
    refused = sorted(named & MECHANISM_VOCAB - set(_companion_mechanism_terms(companion_text)))
    return (
        "THE LISTED NEEDS COME FIRST: every instruction that holds this sentence to the finished bullets' themes, "
        "mechanisms or bul_ibm_* ids is about the rest of the sentence. The work a FIXED ROLE NEED names is told even "
        "when no bullet tells it, with the kind of technology its statement names, and it cites the id whose statement "
        "tells it."
        + (
            f" Do not write these short words for it, which the mechanism check accepts only from a cited bullet: "
            f"{', '.join(refused)}. Use the everyday or full name of that technology."
            if refused
            else ""
        )
    )


def ibm_remit_focus(runtime_payload: dict[str, Any] | None) -> str:
    """The IBM remit the narrative foregrounds for this target role, read by the first draft and by the judge rewrite."""
    if _listed_needs(runtime_payload):
        return (
            "the work the FIXED ROLE NEEDS name comes first; add at most one more piece of this role's scope, from the "
            "evidence, that serves the target role"
        )
    if _is_partner_alliance_target(runtime_payload):
        return "executive workshops, commercial pilot validation, and reusable AWS/AI accelerators grounded in C0 IBM role-episode evidence"
    return (
        "enterprise AWS/cloud modernization, governed data and regulatory auditability foundations, and ML risk-analytics / "
        "decision-support delivery grounded in C0 IBM role-episode evidence (do NOT frame around pre-sales workshops, pilot "
        "validation, or generic 'advance adoption and enterprise value' filler)"
    )


def _u0(companion_text: str, runtime_payload: dict[str, Any] | None = None) -> str:
    companion_nonempty = bool(str(companion_text or "").strip())
    mech_terms = _companion_mechanism_terms(companion_text)
    used_openers = _companion_opening_verbs(companion_text)
    need_rule = ibm_need_wording_rule(runtime_payload, companion_text)
    mech_clause = (
        f" (using ONLY supported companion mechanisms from [{', '.join(mech_terms)}] — NEVER invent "
        "absent tokens such as 'BI', 'NLP', or 'cloud modernization' if not in the finalized bullets)"
        if companion_nonempty and mech_terms
        else " (grounded strictly in allowed IBM facts and supported companion mechanisms)"
    )
    opener_clause = (
        f" NEVER start with any companion bullet opening verb ({', '.join(v.capitalize() for v in used_openers)})."
        if used_openers
        else ""
    )
    closing = (
        "Write exactly one crisp narrative_sentence: frame the IBM regulated banking and insurance "
        f"architecture and delivery remit ({ibm_remit_focus(runtime_payload)}){mech_clause}, polished SVP-level "
        "executive prose readable on first pass, third person or implied subject, "
        f"IBM as employer anchor once, one period, {narrative_length_rule()}, {role_narrative_comma_rule()}."
        f"{opener_clause} {need_rule + ' ' if need_rule else ''}"
        "NEVER write the literal word \"Partner\" / \"partner\" in narrative_sentence when absent "
        "from ACCEPTED_IBM_BULLETS (no \"Lead Client Partner remit\", \"Partner remit\", or "
        "\"Owned IBM's Partner remit\"), and NEVER write \"client leadership\", \"Stewarded IBM "
        "client leadership\", \"guide compliant enterprise decisions\", \"advance adoption and enterprise value\", "
        "redundant \"AWS and cloud "
        "architecture\", comma-stacked participial bullet mashups (', uniting ..., establishing "
        "...'), or vague AI filler such as \"durable operating outcomes\". Do not repeat three-item companion "
        "bullet lists, compress companion bullet fragments, "
        "or use AI filler ('Operationalized', robotic ', establishing ... that converted ...' "
        "clause chains); do not write a five-bullet summary or inject literal 'BI' / 'streaming' "
        "tokens absent from ACCEPTED_IBM_BULLETS. Do not restate companion metrics in "
        "narrative_sentence; use conceptual language while preserving exact source attribution "
        "in claim_ledger."
    )
    if companion_nonempty:
        return closing
    return "(No companion ibm_bullets artifact; still avoid repeating every metric in one list.)\n\n" + closing


def compile_ibm_narrative_prompt(
    runtime_payload: dict[str, Any],
    companion_text: str,
    *,
    run_id: str,
) -> SectionCompiledPrompt:
    slots = load_w7_shell_slot_bodies()
    fact_lines = _fact_lines(runtime_payload)
    companion_nonempty = bool(companion_text.strip())
    tier = (
        f"ACCEPTED_IBM_BULLETS (read-only; synthesize these themes without copying line phrasing):\n{companion_text.strip()}"
        if companion_nonempty
        else None
    )
    assembly = PromptAssemblyInput(
        template_id="strategic_tailor_v1",
        request_id=run_id,
        run_id=run_id,
        trace_root=f"ibm_narrative:{run_id}",
        s0_system_preamble=slots["S0"],
        d0_fences=slots["D0"],
        e0_examples=slots["E0"],
        y0_style_preferences=slots["Y0"],
        i0_instructions=_i0_from_spec(runtime_payload, companion_text),
        c0_candidate_facts=EvidenceSource(
            source_type="candidate_facts",
            content=fact_lines,
            confidence=1.0,
            source_tag="candidate_facts",
        ),
        c0_jd_requirements=EvidenceSource(
            source_type="jd_requirements",
            content=jd_non_proof_block(runtime_payload),
            confidence=0.0,
            source_tag="jd_requirements",
        ),
        u0_user_task=_u0(companion_text, runtime_payload=runtime_payload),
        r0_response_schema=NARRATIVE_R0,
        render_context={
            "section_id": "ibm_narrative",
            "target_title": str(runtime_payload.get("target_title") or ""),
            "target_company": str(runtime_payload.get("target_company") or ""),
            "apps_rg_prompt_spec_ref": "apps_rg/prompt_assembly/templates/ibm_position_narrative_v1.yaml",
        },
    )
    compiled = compile_section_prompt(
        assembly,
        section_id="ibm_narrative",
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


__all__ = ["compile_ibm_narrative_prompt"]
