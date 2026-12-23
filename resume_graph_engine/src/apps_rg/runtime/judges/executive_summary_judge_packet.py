"""Blind Executive-Summary JudgePacket Builder (`<= 210L`, Judge v3 Clean-Slate).

Strips all `deterministic_gate_summary` and internal allocation fields before
rendering the `<= 300`-word Judge v3 prompt, and never coerces failing judge
verdicts upward.
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any, Mapping

from apps_rg.runtime.judges.grade_only_judge_packet import PROOF_BOUNDARY, render_proof_boundary
from apps_rg.runtime.c0.allocation.section_role_needs import SECTION_ROLE_NEEDS_KEY
from apps_rg.runtime.judges.ibm_held_source_mask import mask_ibm_held_figures
from apps_rg.runtime.judges.section_role_needs_block import render_judge_role_needs_block, section_role_needs
from apps_rg.runtime.judges.v3_section_judge import render_section_v3_rubric

JUDGE_PACKET_VERSION = "executive_summary_judge_packet_v3_blind"
JUDGE_RUBRIC_REF = "config/governance/judge_rubrics_v3.json#resume_sections:executive_summary"
GRAPH_ONLY_JUDGE_RUBRIC_REF = JUDGE_RUBRIC_REF

GRADE_ONLY_INSTRUCTION = (
    "Blind hiring-committee evaluation (GRADE_ONLY). Evaluate candidate_output strictly against "
    "allowed_fact_packet and targeting_context using atomic YES/NO checks and verbatim failure spans. "
    "DISPLAY_OVERRIDE PARITY: treat the union of claim_text and display_override_text as authorized proof. "
    "Do NOT write replacement prose."
)
SRFS_GRADE_ONLY_RUBRIC = render_section_v3_rubric("executive_summary")
GRAPH_ONLY_GRADE_ONLY_RUBRIC = SRFS_GRADE_ONLY_RUBRIC
REQUIRED_JUDGE_OUTPUT_SCHEMA = (
    '{"cold_read_takeaway":"...","checks":{"<check_id>":{"verdict":"YES|NO","evidence_span":"..."}},"failure_tags":[]}'
)


def enrich_allowed_fact_packet_for_judges(
    allowed_fact_packet: Any,
    allowed_fact_ids: set[str] | frozenset[str] | list[str] | None = None,
) -> Any:
    from apps_rg.runtime.c0.c0_fact_anchor import approved_claim_for_the_extra_sentence, approved_claim_stating_allocated_figures
    from apps_rg.runtime.sections.executive_summary_synthesis_contract import (
        FACT_C0_DISPLAY_OVERRIDES,
    )

    allowed_set = {str(x) for x in allowed_fact_ids} if allowed_fact_ids is not None else None

    fact_rows = allowed_fact_packet.get("facts") if isinstance(allowed_fact_packet, Mapping) else allowed_fact_packet
    extra_fact_id, extra_claim = approved_claim_for_the_extra_sentence(fact_rows if isinstance(fact_rows, list) else ())

    def _enrich_row(row: Any) -> Any:
        if not isinstance(row, Mapping):
            return row
        out = dict(row)
        fid = str(out.get("fact_id") or "").strip()
        if fid and fid in FACT_C0_DISPLAY_OVERRIDES and (allowed_set is None or fid in allowed_set):
            out["display_override_text"] = FACT_C0_DISPLAY_OVERRIDES[fid]
            out["display_substrate_authority"] = "union_claim_text_and_display_override_text"
        elif not out.get("display_override_text") and (approved := approved_claim_stating_allocated_figures(out)):
            # The plan allocated this fact a figure its claim_text does not state. The approved claim that
            # states it stands in the authorized field, so the writer may use the figure (its view masks any
            # figure outside the authorized fields) and both judges read the same proof for it.
            out["display_override_text"] = approved
            out["display_substrate_authority"] = "union_claim_text_and_display_override_text"
        if extra_claim and fid == extra_fact_id and extra_claim not in str(out.get("display_override_text") or ""):
            # The summary owes one sentence more than the plan has claims. The approved claim that sentence tells
            # stands beside the others: in the raw notes alone, one judge took it as proof and the other refused it.
            out["display_override_text"] = " ".join(filter(None, (str(out.get("display_override_text") or ""), extra_claim)))
            out["display_substrate_authority"] = "union_claim_text_and_display_override_text"
        return out

    if isinstance(allowed_fact_packet, Mapping):
        clean = {k: v for k, v in allowed_fact_packet.items() if k not in {"allocation_assignments", "selection_rationale"}}
        if isinstance(clean.get("facts"), list):
            clean["facts"] = [_enrich_row(r) for r in clean["facts"]]
        return mask_ibm_held_figures(clean)
    if isinstance(allowed_fact_packet, list):
        return mask_ibm_held_figures([_enrich_row(row) for row in allowed_fact_packet])
    return allowed_fact_packet


def packet_forbids_generator_prompt_reuse(packet: Mapping[str, Any], compiled_prompt: str | None = None) -> bool:
    if not compiled_prompt:
        return True
    rendered = json.dumps(dict(packet), sort_keys=True)
    probe = compiled_prompt.strip()[:240]
    return not (probe and probe in rendered)


def build_executive_summary_judge_packet(
    *,
    candidate_output: Mapping[str, Any] | None = None,
    parsed_output: Mapping[str, Any] | None = None,
    resume_display_text: str = "",
    claim_ledger: list[dict[str, Any]] | None = None,
    allowed_fact_packet: Any = None,
    allowed_fact_ids: set[str] | frozenset[str] | list[str] | None = None,
    targeting_context: Mapping[str, Any] | None = None,
    deterministic_gate_summary: Mapping[str, Any] | None = None,
    rubric_ref: str = JUDGE_RUBRIC_REF,
    section_rubric: str | None = None,
    proof_boundary: Mapping[str, Any] | None = None,
    target_title: str = "",
    target_role: str = "",
    target_company: str = "",
    jd_text: str = "",
    briefing_text: str = "",
    headline: str = "",
    selected_fact_plan: Mapping[str, Any] | None = None,
    **_extra: Any,
) -> dict[str, Any]:
    """Construct blind Executive Summary judge packet (strips deterministic gate priming from rendered prompt)."""
    from apps_rg.runtime.validators.exec_summary_x2.surface_checks import (
        check_judge_packet_display_override_parity,
    )

    cand = dict(candidate_output or parsed_output or {})
    if resume_display_text and not cand.get("resume_display_text"):
        cand["resume_display_text"] = resume_display_text
    ledger_rows = list(claim_ledger or [])
    enriched_facts = enrich_allowed_fact_packet_for_judges(allowed_fact_packet, allowed_fact_ids)
    cited_ids: list[str] = [
        str(fid)
        for row in ledger_rows
        if isinstance(row, Mapping)
        for fid in (row.get("source_fact_ids") or ())
    ]
    fact_rows = enriched_facts if isinstance(enriched_facts, list) else (enriched_facts.get("facts") if isinstance(enriched_facts, Mapping) else [])
    parity_ok, parity_detail = check_judge_packet_display_override_parity(
        judge_allowed_fact_packet=fact_rows if isinstance(fact_rows, list) else [],
        cited_fact_ids=cited_ids,
    )
    gate_summary = dict(deterministic_gate_summary or {})
    gate_summary["x2_executive_summary_judge_packet_display_override_parity"] = {
        "pass": parity_ok,
        "detail": parity_detail or "ok",
    }
    targeting = dict(targeting_context or {})
    resolved_title = str(target_title or target_role or targeting.get("target_title") or targeting.get("target_role") or "").strip()
    resolved_role = str(target_role or target_title or targeting.get("target_role") or targeting.get("target_title") or "").strip()
    resolved_company = str(target_company or targeting.get("target_company") or "").strip()
    resolved_jd = str(jd_text if jd_text != "" else (targeting.get("jd_text") or targeting.get("jd") or ""))
    resolved_brief = str(briefing_text if briefing_text != "" else (targeting.get("briefing") or targeting.get("briefing_text") or ""))
    resolved_headline = str(headline or targeting.get("headline") or "").strip()
    if not resolved_headline and isinstance(_extra.get("proof_pool_metadata"), Mapping):
        resolved_headline = str(_extra["proof_pool_metadata"].get("headline") or "").strip()
    if resolved_role and not targeting.get("target_role"):
        targeting["target_role"] = resolved_role
    if resolved_title and not targeting.get("target_title"):
        targeting["target_title"] = resolved_title
    if resolved_company and not targeting.get("target_company"):
        targeting["target_company"] = resolved_company
    if resolved_jd and "jd_text" not in targeting:
        targeting["jd_text"] = resolved_jd
    if resolved_brief and "briefing" not in targeting:
        targeting["briefing"] = resolved_brief
    if resolved_headline:
        targeting["headline"] = resolved_headline
    if isinstance(_extra.get("graph_targeting_capsule"), Mapping) and "graph_targeting_capsule" not in targeting:
        targeting["graph_targeting_capsule"] = dict(_extra["graph_targeting_capsule"])

    # The section's fixed role needs: the plan's list, or the one a rehearsal hands in as targeting.
    role_needs = section_role_needs(
        "executive_summary",
        selected_fact_plan if (selected_fact_plan or {}).get(SECTION_ROLE_NEEDS_KEY) else targeting,
    )
    targeting.pop(SECTION_ROLE_NEEDS_KEY, None)
    differentiators: dict[str, Any] = {}
    t_role = str(targeting.get("target_role") or targeting.get("target_title") or "").strip()
    t_jd = str(targeting.get("jd_text") or targeting.get("jd") or "").strip()
    if t_role or t_jd:
        from apps_rg.runtime.c0.mandate_routing_engine import resolve_mandate_route

        from apps_rg.runtime.sections.executive_summary_allocated_claims import (
            summary_claim_career_tracks,
            summary_spans_three_eras,
        )

        _route = resolve_mandate_route(target_role=t_role, jd_text=t_jd, briefing_text=resolved_brief)
        differentiators = {
            "mandate_profile": _route.selector_profile,
            "canonical_projection_role": _route.canonical_projection_role,
            # The summary is judged on the eras its allocated claims really span: a summary whose
            # optional fourth claim was dropped is not asked for a sentence it has no claim for.
            "required_three_era_coverage": summary_spans_three_eras(selected_fact_plan),
            "allocated_claim_career_tracks": summary_claim_career_tracks(selected_fact_plan),
            "credential_elevation_ids": list(_route.credential_elevation_ids),
            "requires_commercial_pairing": _route.requires_commercial_pairing,
            "track_weights": dict(_route.track_weights),
        }
    return {
        "judge_packet_version": JUDGE_PACKET_VERSION,
        "section": "executive_summary",
        "judge_task": "GRADE_ONLY",
        "rubric_ref": rubric_ref,
        "section_rubric": section_rubric or SRFS_GRADE_ONLY_RUBRIC,
        "candidate_output": cand,
        "claim_ledger": ledger_rows,
        "allowed_fact_packet": enriched_facts,
        "targeting_context": targeting,
        "candidate_mandate_differentiators": differentiators,
        SECTION_ROLE_NEEDS_KEY: role_needs,
        "deterministic_gate_summary": gate_summary,
        # The summary judge reads the same PROOF_BOUNDARY the other section judges do (JD, briefing and
        # companion sections are targeting context only; claims need the allowed fact packet). It is
        # merged last, so a caller's boundary can add flags but never relax one.
        "proof_boundary": {
            **dict(
                proof_boundary
                or {
                    "jd_used_as_proof": False,
                    "briefing_used_as_proof": False,
                    "companion_used_as_proof": False,
                }
            ),
            **PROOF_BOUNDARY,
        },
    }


def judge_packet_hash(packet: Mapping[str, Any]) -> str:
    clean = {k: v for k, v in packet.items() if k != "deterministic_gate_summary"}
    encoded = json.dumps(clean, sort_keys=True, separators=(",", ":"), default=str).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()[:16]


def judge_contract_hash(packet: Mapping[str, Any]) -> str:
    clean = {
        "section": packet.get("section", "executive_summary"),
        "rubric_ref": packet.get("rubric_ref", JUDGE_RUBRIC_REF),
        "candidate_output": packet.get("candidate_output"),
        "allowed_fact_packet": packet.get("allowed_fact_packet"),
        "targeting_context": packet.get("targeting_context"),
        SECTION_ROLE_NEEDS_KEY: packet.get(SECTION_ROLE_NEEDS_KEY),
    }
    encoded = json.dumps(clean, sort_keys=True, separators=(",", ":"), default=str).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def render_judge_prompt_from_packet(packet: Mapping[str, Any]) -> str:
    """Render concise blind Judge v3 prompt (`<= 300`-word rubric + clean evidence JSON, zero gate priming).

    The grading instructions (GRADE_ONLY_INSTRUCTION: grade only, the display-override proof union, no
    rewrite) lead the prompt, as they lead every grade-only section judge's. The rubric is the one the
    packet records (the builder defaults it to the Judge v3 profile), so packet and prompt agree.
    """
    rubric = str(packet.get("section_rubric") or "").strip() or render_section_v3_rubric(
        str(packet.get("section") or "executive_summary")
    )
    needs_block = render_judge_role_needs_block("executive_summary", packet.get(SECTION_ROLE_NEEDS_KEY) or ())
    needs_block = f"{needs_block}\n\n" if needs_block else ""
    blind_payload = {
        "candidate_output": packet.get("candidate_output"),
        "claim_ledger": packet.get("claim_ledger"),
        "allowed_fact_packet": packet.get("allowed_fact_packet"),
        "targeting_context": packet.get("targeting_context"),
        **(
            {"candidate_mandate_differentiators": packet.get("candidate_mandate_differentiators")}
            if packet.get("candidate_mandate_differentiators")
            else {}
        ),
    }
    return (
        f"{GRADE_ONLY_INSTRUCTION}\n\n{rubric}\n\n{needs_block}"
        f"BLIND_EVALUATION_PACKET:\n{json.dumps(blind_payload, ensure_ascii=False, sort_keys=True)}"
        f"\n\n{render_proof_boundary(packet.get('proof_boundary'))}"
    )


def render_judge_frame(section_rubric: str | None = None) -> str:
    """The prompt the summary judge reads around an empty candidate, built by the real packet builder
    and renderer (with ``section_rubric``, or the packet's default rubric). Audits that ask what the
    judge is told read this, never a hand-written stand-in."""
    return render_judge_prompt_from_packet(
        build_executive_summary_judge_packet(
            candidate_output={}, claim_ledger=[], allowed_fact_packet=[], section_rubric=section_rubric
        )
    )


def write_executive_summary_judge_packet(path: Path, packet: Mapping[str, Any]) -> str:
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    clean = {k: v for k, v in packet.items() if k != "deterministic_gate_summary"}
    target.write_text(json.dumps(clean, indent=2, sort_keys=True, default=str) + "\n", encoding="utf-8")
    return str(target)


def reconcile_judge_result_against_deterministic_gate_closures(
    result: Mapping[str, Any],
    deterministic_gate_summary: Mapping[str, Any] | None = None,
    *,
    section_id: str | None = None,
) -> dict[str, Any]:
    """Strictly preserve Stage B LLM judge verdicts without upward score coercion."""
    _ = (deterministic_gate_summary, section_id)
    return dict(result)


reconcile_grade_only_judge_result = reconcile_judge_result_against_deterministic_gate_closures
