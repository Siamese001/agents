"""Generic GRADE_ONLY JudgePacket builder for apps_rg section X1D judges."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any, Mapping

from apps_rg.runtime.c0.allocation.section_role_needs import SECTION_ROLE_NEEDS_KEY
from apps_rg.runtime.judges.ibm_held_source_mask import mask_ibm_held_figures
from apps_rg.runtime.judges.section_role_needs_block import render_judge_role_needs_block, section_role_needs
from apps_rg.runtime.section_judge_policy import get_section_judge_policy, normalize_section_id
from apps_rg.runtime.sections.section_product_shape_ssot import JD_ALIGNMENT_PROOF_FIELDS

JUDGE_PACKET_VERSION = "apps_rg_grade_only_judge_packet_v2"
_PRE_X2_PENDING_GATE_KEY = "x2_judge_snapshot_pending"

# ``selected_fact_plan`` is both a proof surface and an operational audit surface.
# Judges need the former, but traversal ledgers, ranking diagnostics, and internal
# slot/metric allocation plumbing must be stripped so judges read the section cold
# like a hiring manager and never excuse repeated metrics or acronyms because
# "each matches its allocated metric_outcome_id".
_SELECTED_FACT_PLAN_JUDGE_FIELDS = frozenset(
    {
        "allowed_graph_evidence_ids",
        "durable_graph_state_mutated",
        "facts",
        "global_uniqueness_claimed",
        "graph_evidence_depth_status",
        "graph_evidence_semantic_coverage_pct",
        "plan_digest",
        "plan_id",
        "required_fact_ids",
        "role_family_key",
        "schema_version",
        "section_id",
        "selected_competency_families",
        "selected_employer_lane_ids",
        "selected_employer_lanes",
        "selected_employer_roots",
        "selected_headline_positioning_families",
        "target_role_profile",
    }
)


def _canonical_json_bytes(value: Any) -> bytes:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), sort_keys=True).encode(
        "utf-8"
    )


def compact_candidate_output_for_judge(candidate_output: dict[str, Any]) -> dict[str, Any]:
    """Project candidate output to proof-bearing judge input.

    The complete candidate remains in its lane artifact.  This projection only
    removes non-authoritative traversal/ranking diagnostics nested under
    ``selected_fact_plan`` and records a digest plus exact omitted field names.
    """
    compact = dict(candidate_output)
    selected_fact_plan = candidate_output.get("selected_fact_plan")
    if not isinstance(selected_fact_plan, dict):
        return compact

    projected = {
        key: value
        for key, value in selected_fact_plan.items()
        if key in _SELECTED_FACT_PLAN_JUDGE_FIELDS
    }
    omitted_fields = sorted(set(selected_fact_plan) - set(projected))
    projected["judge_projection"] = {
        "projection_version": "selected_fact_plan_judge_projection_v1",
        "source_sha256": hashlib.sha256(_canonical_json_bytes(selected_fact_plan)).hexdigest(),
        "omitted_non_authoritative_fields": omitted_fields,
    }
    compact["selected_fact_plan"] = mask_ibm_held_figures(projected)
    return compact


_EPISODE_SKILL_PHRASE_LIMIT = 6  # role episode packets keep the first six phrases per bound skill for the writer


def attach_episode_evidence(
    allowed_fact_packet: dict[str, Any] | list[dict[str, Any]] | None,
    *,
    repo_root: Path | None = None,
) -> dict[str, Any] | list[dict[str, Any]] | None:
    """Give judges the same episode evidence the writer was bound to.

    The bullet and narrative writers compose each slot from its role episode bundle: the bound
    skills' verbatim allowed phrases, the executive and architecture scope signals and the
    operating context, and are told that this is the grading anchor. Judge fact rows carried
    only the bundle and skill IDs, so a writer that stayed inside its bound phrases (say
    "CRM data" from a bound sales-forecasting skill) was graded as inventing facts. Each fact
    row that names a role episode bundle now carries that bundle's evidence under
    ``episode_evidence``; rows without a bundle are unchanged. A held IBM figure is masked in every row
    of IBM work, so neither a section's writer nor its judges read it as proof.
    """
    rows = (
        allowed_fact_packet
        if isinstance(allowed_fact_packet, list)
        else (allowed_fact_packet or {}).get("facts") if isinstance(allowed_fact_packet, dict) else None
    )
    if not isinstance(rows, list) or not any(
        isinstance(r, dict) and r.get("role_episode_bundle_id") for r in rows
    ):
        return mask_ibm_held_figures(allowed_fact_packet)
    from apps_rg.runtime.sections.role_episode_bundle_registry import find_role_episode_bundle

    skill_rows: dict[str, dict[str, Any]] | None = None
    evidence_by_bundle: dict[str, dict[str, Any] | None] = {}
    enriched: list[Any] = []
    for row in rows:
        bid = str(row.get("role_episode_bundle_id") or "").strip() if isinstance(row, dict) else ""
        if not bid:
            enriched.append(row)
            continue
        if bid not in evidence_by_bundle:
            bundle = find_role_episode_bundle(bid)
            if bundle is None:
                evidence_by_bundle[bid] = None
            else:
                if skill_rows is None:
                    from apps_rg.fact_inventory.augmented_skills_graph import load_augmented_skills_graph

                    graph = load_augmented_skills_graph(repo_root=repo_root) if repo_root else load_augmented_skills_graph()
                    skill_rows = {
                        str(r.get("skill_id")): r for r in graph.get("skill_rows") or [] if isinstance(r, dict)
                    }
                phrases = {
                    str(sid): list(skill_rows[str(sid)].get("allowed_phrases") or [])[:_EPISODE_SKILL_PHRASE_LIMIT]
                    for sid in bundle.get("graph_skill_node_ids") or []
                    if str(sid) in skill_rows and skill_rows[str(sid)].get("allowed_phrases")
                }
                ev = {
                    "note": "Graph-verified evidence of this employer episode; the writer was bound to it.",
                    "bound_skill_phrases": phrases,
                    "executive_scope_signals": list(bundle.get("executive_scope_signals") or []),
                    "architecture_scope_signals": list(bundle.get("architecture_scope_signals") or []),
                    "operating_context": bundle.get("operating_context") or "",
                }
                evidence_by_bundle[bid] = {k: v for k, v in ev.items() if v}
        ev = evidence_by_bundle[bid]
        enriched.append({**row, "episode_evidence": ev} if ev else row)
    if isinstance(allowed_fact_packet, list):
        return mask_ibm_held_figures(enriched)
    return mask_ibm_held_figures({**allowed_fact_packet, "facts": enriched})


# Keys a section runner may use for another generated section shown to the judge (the bullets a
# narrative sits on, the sections a headline is read with). That text is never part of the draft being
# graded: the packet carries it only as labelled targeting context (targeting_context.companion_context),
# so a judge's quote counts as a draft quote only when it comes from the draft itself
# (v3_section_judge.judge_evidence_texts reads candidate_output as the draft).
COMPANION_CONTEXT_KEYS: tuple[str, ...] = (
    "companion_context",
    "companion_bullets_context",
    "companion_bullet_texts",
)


def _companion_text(value: Any) -> str:
    if isinstance(value, (list, tuple)):
        return "\n".join(str(item).strip() for item in value if str(item or "").strip())
    return str(value or "").strip()


def split_companion_context(
    candidate_output: dict[str, Any], targeting_context: dict[str, Any] | None = None
) -> tuple[dict[str, Any], str]:
    """(the draft without companion text, the companion text) for a judge packet.

    Companion text a runner put inside the candidate is moved out of it; companion text it passed as
    targeting context (``companion_context``) is kept there.
    """
    draft = {key: value for key, value in candidate_output.items() if key not in COMPANION_CONTEXT_KEYS}
    sources = [
        (targeting_context or {}).get("companion_context"),
        *(candidate_output.get(key) for key in COMPANION_CONTEXT_KEYS),
    ]
    companion = next((text for text in map(_companion_text, sources) if text), "")
    return draft, companion


def ensure_panel_gate_summary(
    deterministic_gate_summary: dict[str, Any] | None,
    *,
    section_id: str,
) -> dict[str, Any]:
    """Non-empty gate summary for core JudgePanelRunner when X2 runs after X1D."""
    summary = dict(deterministic_gate_summary or {})
    if summary:
        return summary
    sid = normalize_section_id(section_id)
    return {
        _PRE_X2_PENDING_GATE_KEY: {
            "pass": True,
            "detail": (
                f"Pre-X2 GRADE_ONLY for {sid}: lane runs X2 after judges; grade on rubric, "
                "allowed_fact_packet, and candidate_output only — do not fail on missing x2_* keys."
            ),
        }
    }

GRADE_ONLY_INSTRUCTION = (
    "Blind hiring-committee evaluation (GRADE_ONLY). Evaluate candidate_output strictly against "
    "allowed_fact_packet and targeting_context using atomic YES/NO checks and verbatim failure spans. "
    "Do NOT write replacement prose."
)

def targeting_context_only_flag(proof_field: str) -> str:
    """The judge's PROOF_BOUNDARY flag for a writer ``jd_alignment`` field the writer must keep false:
    ``jd_used_as_proof`` -> ``jd_is_targeting_context_only``."""
    return proof_field.removesuffix("_used_as_proof") + "_is_targeting_context_only"


# The proof boundary every section judge reads (rendered as PROOF_BOUNDARY in the prompt). Each source
# the writer's jd_alignment contract keeps out of proof (JD_ALIGNMENT_PROOF_FIELDS, the list every writer
# prompt names: JD, briefing, companion sections) is targeting context only for the judge, so writer and
# judge share one list of non-proof sources and a source added there reaches every judge.
PROOF_BOUNDARY: dict[str, bool] = {
    **{
        targeting_context_only_flag(field): True
        for field in JD_ALIGNMENT_PROOF_FIELDS
        if field.endswith("_used_as_proof")
    },
    "claims_must_be_supported_by_allowed_fact_packet": True,
    "judges_must_not_rewrite": True,
    "metadata_only_graph_context_is_insufficient": True,
}


def render_proof_boundary(boundary: Mapping[str, Any] | None) -> str:
    """The PROOF_BOUNDARY block of a section judge prompt (grade-only and executive-summary renderers).

    A packet that carries no boundary is shown the shared PROOF_BOUNDARY: no judge grades without it.
    """
    return "PROOF_BOUNDARY:\n" + json.dumps(dict(boundary or PROOF_BOUNDARY), ensure_ascii=False, indent=2)

REQUIRED_JUDGE_OUTPUT_SCHEMA = (
    '{"cold_read_takeaway":"...","checks":{"<check_id>":{"verdict":"YES|NO","evidence_span":"..."}},"failure_tags":[]}'
)


def build_grade_only_judge_packet(
    *,
    section_id: str,
    candidate_output: dict[str, Any],
    section_rubric: str,
    rubric_ref: str,
    claim_ledger: list[dict[str, Any]] | None = None,
    allowed_fact_packet: dict[str, Any] | list[dict[str, Any]] | None = None,
    targeting_context: dict[str, Any] | None = None,
    deterministic_gate_summary: dict[str, Any] | None = None,
    source_fact_ids: list[str] | None = None,
    proof_pool_metadata: dict[str, Any] | None = None,
    graph_binding_materiality_summary: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Build canonical GRADE_ONLY JudgePacket for any section."""
    sid = normalize_section_id(section_id)
    policy = get_section_judge_policy(sid)

    targeting = dict(targeting_context or {})
    candidate_output, companion = split_companion_context(candidate_output, targeting)
    materiality = dict(graph_binding_materiality_summary or {})
    if not materiality and isinstance(proof_pool_metadata, dict):
        from apps_rg.runtime.graph_skills_utilization_scorer import (
            build_graph_binding_materiality_summary,
        )

        materiality = build_graph_binding_materiality_summary(
            section_id=sid,
            proof_pool_metadata=proof_pool_metadata,
            candidate_output=candidate_output,
            claim_ledger=claim_ledger,
        )
    packet_gate_summary = ensure_panel_gate_summary(
        deterministic_gate_summary, section_id=sid
    )
    from apps_rg.runtime.quality.overlap_engine import (
        evaluate_bullets_section_overlap,
        evaluate_competencies_section_overlap,
        evaluate_exec_summary_section_overlap,
        evaluate_headline_section_overlap,
        evaluate_narrative_section_overlap,
    )

    if isinstance(candidate_output.get("bullets"), list):
        ov_rep = evaluate_bullets_section_overlap(candidate_output["bullets"], section_id=sid)
    elif candidate_output.get("narrative_sentence"):
        ov_rep = evaluate_narrative_section_overlap(
            str(candidate_output.get("narrative_sentence") or ""),
            companion,
            section_id=sid,
        )
    elif isinstance(candidate_output.get("competencies") or candidate_output.get("categories"), list):
        ov_rep = evaluate_competencies_section_overlap(
            candidate_output.get("competencies") or candidate_output.get("categories") or []
        )
    elif candidate_output.get("headline_line"):
        ov_rep = evaluate_headline_section_overlap(str(candidate_output.get("headline_line") or ""))
    else:
        ov_rep = evaluate_exec_summary_section_overlap(str(candidate_output.get("resume_display_text") or ""))
    packet_gate_summary["x2_overlap_engine"] = ov_rep.to_dict()

    packet = {
        "judge_packet_version": JUDGE_PACKET_VERSION,
        "section": sid,
        "judge_task": "GRADE_ONLY",
        "candidate_output": compact_candidate_output_for_judge(candidate_output),
        "claim_ledger": list(claim_ledger or []),
        "source_fact_ids": list(source_fact_ids or []),
        "allowed_fact_packet": attach_episode_evidence(allowed_fact_packet),
        "targeting_context": {
            "target_title": targeting.get("target_title", ""),
            "target_company": targeting.get("target_company", ""),
            "jd_text": targeting.get("jd_text", ""),
            "briefing": targeting.get("briefing", ""),
            **({"companion_context": companion} if companion else {}),
        },
        SECTION_ROLE_NEEDS_KEY: section_role_needs(sid, targeting),
        "proof_boundary": dict(PROOF_BOUNDARY),
        "graph_binding_materiality_summary": materiality,
        "deterministic_gate_summary": packet_gate_summary,
        "overlap_engine_report": ov_rep.to_dict(),
        "section_specific_rubric": section_rubric.strip(),
        "grading_only_instructions": GRADE_ONLY_INSTRUCTION,
        "required_judge_output_schema": REQUIRED_JUDGE_OUTPUT_SCHEMA,
        "rubric_ref": rubric_ref,
        "judge_tier": policy.judge_tier.value,
        "judge_packet_required": policy.judge_packet_required,
    }
    return packet


def judge_packet_hash(packet: dict[str, Any]) -> str:
    payload = {k: v for k, v in packet.items() if k != "judge_packet_hash"}
    return hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()[:16]


def write_judge_packet(path: Path, packet: dict[str, Any]) -> str:
    enriched = dict(packet)
    enriched["judge_packet_hash"] = judge_packet_hash(packet)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(enriched, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    try:
        from apps_rg.runtime.runtime_proof_layout import repo_relative_path

        return repo_relative_path(path)
    except Exception:  # noqa: BLE001  # guardian: allow-broad-exception -- P2 burndown: fail-soft optional boundary
        return path.as_posix()


def render_judge_frame(section_id: str, section_rubric: str) -> str:
    """The prompt a GRADE_ONLY judge of ``section_id`` reads around an empty candidate: the grading
    instructions, the rubric, the output schema, the targeting-context label and the proof boundary.
    Audits that ask what the judge is told read this, never a hand-written stand-in."""
    return render_judge_prompt_from_packet(
        {
            "section": normalize_section_id(section_id),
            "rubric_ref": "",
            "section_specific_rubric": section_rubric,
            "targeting_context": {"target_title": "", "target_company": "", "jd_text": "", "briefing": ""},
            "proof_boundary": dict(PROOF_BOUNDARY),
        }
    )


def render_judge_prompt_from_packet(packet: dict[str, Any]) -> str:
    """Render judge user message from JudgePacket — never the generator compiled_prompt.

    Frontier-lab grader separation: omit ``deterministic_gate_summary``, ``overlap_engine_report``,
    and ``graph_binding_materiality_summary`` from the rendered prompt so section LLM judges
    evaluate candidate text blind to deterministic pass/fail flags.
    """
    candidate = packet.get("candidate_output") or {}
    needs_block = render_judge_role_needs_block(
        str(packet.get("section") or ""), packet.get(SECTION_ROLE_NEEDS_KEY) or ()
    )
    return "\n\n".join(
        [
            packet.get("grading_only_instructions") or GRADE_ONLY_INSTRUCTION,
            f"SECTION: {packet.get('section')}",
            f"RUBRIC_REF: {packet.get('rubric_ref')}",
            (packet.get("section_specific_rubric") or "").strip(),
            *([needs_block] if needs_block else []),
            (packet.get("required_judge_output_schema") or REQUIRED_JUDGE_OUTPUT_SCHEMA).strip(),
            "CANDIDATE_OUTPUT:\n" + json.dumps(candidate, ensure_ascii=False, indent=2),
            "ALLOWED_FACT_PACKET:\n"
            + json.dumps(packet.get("allowed_fact_packet"), ensure_ascii=False, indent=2),
            "TARGETING_CONTEXT (not proof):\n"
            + json.dumps(packet.get("targeting_context") or {}, ensure_ascii=False, indent=2),
            render_proof_boundary(packet.get("proof_boundary")),
        ]
    )


__all__ = [
    "COMPANION_CONTEXT_KEYS",
    "GRADE_ONLY_INSTRUCTION",
    "PROOF_BOUNDARY",
    "render_judge_frame",
    "render_proof_boundary",
    "split_companion_context",
    "targeting_context_only_flag",
    "JUDGE_PACKET_VERSION",
    "attach_episode_evidence",
    "REQUIRED_JUDGE_OUTPUT_SCHEMA",
    "_PRE_X2_PENDING_GATE_KEY",
    "build_grade_only_judge_packet",
    "compact_candidate_output_for_judge",
    "ensure_panel_gate_summary",
    "judge_packet_hash",
    "render_judge_prompt_from_packet",
    "write_judge_packet",
]
