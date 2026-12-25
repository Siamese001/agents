"""Full-resume LLM coherence review + X2 aggregation gate (apps_rg assembly)."""
from __future__ import annotations

from apps_rg.config.runtime_env import get_runtime_env_str, get_runtime_environ
import hashlib
import json
import os
import sys
from apps_rg.runtime.assembly import coherence_plan_evidence as _plan_evidence
from apps_rg.runtime.assembly.coherence_figure_evidence import section_figure_evidence
from apps_rg.runtime.assembly.coherence_prompt_compact import (
    compact_evidence_packet_for_prompt as _compact_evidence_packet_for_prompt,
    dispatch_coherence_judges,
    finding_is_negative_assertion as _finding_is_negative_assertion,
    resolve_coherence_judge_effort,
)
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from apps_rg.runtime.assembly.full_resume_text import (
    base_role_header_lines_from_final_resume,
    flatten_final_resume_to_text,
    format_cert,
    format_edu,
)
from apps_rg.runtime.judges.ibm_held_source_mask import mask_ibm_held_figures
from apps_rg.runtime.judges.v3_section_judge import judge_evidence_texts
from apps_rg.runtime.judges.executive_summary_x1d import (
    DEFAULT_THRESHOLD,
    JUDGE_COMPACT_OUTPUT,
    PROVIDERS,
    JudgeOutput,
    _call_openai,
    _invoke_judge_with_bounded_retries,
    _make_blocked_output,
    resolve_x1d_provider_credentials,
)
from apps_rg.runtime.judges.section_judge_profile import resolve_section_proof_judge_model
from apps_rg.runtime.judges.section_role_needs_block import (
    render_whole_resume_role_needs_block,
    whole_resume_role_needs,
)
from apps_rg.runtime.judges.v3_section_judge import get_apps_rg_v3_profile
from apps_rg.runtime.section_judge_policy import REQUIRED_JUDGE_PROVIDER_KEYS
from apps_rg.runtime.contracts.prompt_validator_vocab_ssot import ROLE_SCOPE_RELATION_JUDGE_RULE
from apps_rg.runtime.sections.competencies_certification_contract import (
    check_competencies_no_reserved_certification_category,
)

from apps_rg.runtime.assembly.full_resume_llm_coherence_rubric import (
    FULL_RESUME_COHERENCE_RUBRIC,
    FULL_RESUME_COHERENCE_RUBRIC_VERSION,
    LENS_DEFINITIONS,
    _categorize_finding_by_lens,
    build_lens_analysis,
    build_recruitment_readiness_scorecard,
)
# Judge panel SSOT = section_judge_policy.REQUIRED_JUDGE_PROVIDER_KEYS (the recalibrated cross-provider
# dual panel slot1_judge + openai_chatgpt; anthropic_claude dropped as a self-judge since Claude is the
# generator). Sourced from the SSOT — NOT a separate hardcoded roster that can silently diverge.
DEFAULT_JUDGE_ROSTER: tuple[str, ...] = REQUIRED_JUDGE_PROVIDER_KEYS
DEFAULT_QUORUM = int(get_runtime_env_str("APPS_RG_FULL_RESUME_COHERENCE_QUORUM", "2"))
DEFAULT_PASS_THRESHOLD = float(get_apps_rg_v3_profile("full_resume_coherence").pass_threshold)
DEFAULT_PASS_THRESHOLD_0_TO_5 = round(DEFAULT_PASS_THRESHOLD * 5.0, 2)


def full_resume_coherence_review_enabled() -> bool:
    if assembly_structural_only_mode():
        return False
    raw = get_runtime_env_str("APPS_RG_FULL_RESUME_LLM_COHERENCE_REVIEW", "1").strip().lower()
    return raw not in ("0", "false", "no", "off", "disabled")


def assembly_structural_only_mode() -> bool:
    """Structural package: lane copy + deterministic X2 only — no aggregate LLM judge."""
    from apps_rg.runtime.product_output_policy import product_fail_closed_runtime

    if product_fail_closed_runtime():
        return False
    raw = get_runtime_env_str("APPS_RG_ASSEMBLY_STRUCTURAL_ONLY", "0").strip().lower()
    return raw in ("1", "true", "yes", "on")


def assembly_product_release_mode() -> bool:
    return full_resume_coherence_review_enabled()


def _strings(value: Any) -> list[str]:
    if not isinstance(value, (list, tuple, set)):
        return []
    return [str(item).strip() for item in value if str(item).strip()]


def _mapping_rows(value: Any) -> list[dict[str, Any]]:
    if isinstance(value, list):
        return [dict(row) for row in value if isinstance(row, dict)]
    if isinstance(value, dict):
        return [dict(row) for row in value.values() if isinstance(row, dict)]
    return []


_BLOCKED_METRIC_SUPPORT = frozenset(
    {"quarantined_unverified_synthetic", "approved_by_graph_presence", "blocked"}
)


def _load_approved_metric_outcome_nodes() -> dict[str, dict[str, Any]]:
    """Load approved role-episode metric_outcome_nodes for verified candidate proof hydration."""
    apps_rg_root = Path(__file__).resolve().parents[2]
    fact_dir = apps_rg_root / "fact_inventory"
    if not fact_dir.is_dir():
        return {}
    out: dict[str, dict[str, Any]] = {}
    for p in sorted(fact_dir.glob("*_role_episode_bundles.json")):
        try:
            payload = json.loads(p.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        nodes = payload.get("metric_outcome_nodes") or {}
        items = (
            nodes.items()
            if isinstance(nodes, dict)
            else [(m.get("metric_outcome_id"), m) for m in nodes if isinstance(m, dict)]
        )
        for mid, node in items:
            if not mid or not isinstance(node, dict):
                continue
            if node.get("approved") is not True:
                continue
            if str(node.get("support_level") or "").strip().lower() in _BLOCKED_METRIC_SUPPORT:
                continue
            out[str(mid).strip()] = node
    return out


def build_full_resume_evidence_packet(
    final_resume: dict[str, Any], allocation_plan: dict[str, Any] | None = None
) -> dict[str, Any]:
    """Compact candidate-proof context for the whole-resume coherence panel.

    This projection intentionally excludes traversal, ranking, and candidate-pool
    diagnostics. It carries visible claims, their candidate fact/graph bindings,
    and approved graph metric_outcome_nodes so the judge can verify every metric
    (including single-section Executive Summary metrics) against candidate proof
    without requiring body-section repetition that would violate zero_cross_section_metric_echo.
    ``allocation_plan`` is the sealed plan the sections were written from (``bound_allocation_plan``).
    """
    metric_index = _load_approved_metric_outcome_nodes()
    section_evidence: list[dict[str, Any]] = []
    sources = _plan_evidence.EvidenceSources(allocation_plan, metric_index)
    evidence_by_section: dict[str, list[tuple[str, str]]] = {}
    for section in final_resume.get("sections") or []:
        if not isinstance(section, dict):
            continue
        sid = str(section.get("section_id") or "").strip()
        snapshot = section.get("l2_output_snapshot")
        if isinstance(snapshot, dict):
            claims = [
                {
                    "claim_text": str(row.get("claim_text") or row.get("claim") or "").strip(),
                    "source_fact_ids": _strings(row.get("source_fact_ids")),
                    "claim_unit_id": str(row.get("claim_unit_id") or "").strip(),
                }
                for row in _mapping_rows(snapshot.get("claim_ledger"))
                if str(row.get("claim_text") or row.get("claim") or "").strip()
            ]
            cited_metric_ids_in_section: list[str] = []
            for cl in claims:
                for sfid in cl.get("source_fact_ids") or []:
                    if sfid.startswith("metric_") and sfid not in cited_metric_ids_in_section:
                        cited_metric_ids_in_section.append(sfid)

            plan = snapshot.get("selected_fact_plan")
            plan = plan if isinstance(plan, dict) else {}
            facts: list[dict[str, Any]] = []
            for row in _mapping_rows(plan.get("facts")):
                mids = _strings(
                    row.get("metric_outcome_ids") or row.get("selected_metric_ids")
                )
                for gid in _strings(row.get("allowed_graph_evidence_ids")):
                    if gid.startswith("metric_") and gid in metric_index and gid not in mids:
                        mids.append(gid)
                mvals = _strings(row.get("metric_values"))
                for mid in mids:
                    mnode = metric_index.get(mid)
                    if mnode is None:
                        continue
                    mtext = str(mnode.get("metric") or mnode.get("claim_text") or "").strip()
                    if mtext and mtext not in mvals:
                        mvals.append(mtext)
                facts.append(
                    {
                        "fact_id": str(row.get("fact_id") or row.get("candidate_fact_id") or "").strip(),
                        "claim_text": str(row.get("claim_text") or "").strip(),
                        "employer_lane": str(
                            row.get("employer_lane") or row.get("source_employment") or ""
                        ).strip(),
                        "source_fact_ids": _strings(
                            row.get("source_fact_ids") or row.get("linked_source_fact_ids")
                        ),
                        "graph_skill_node_ids": _strings(row.get("graph_skill_node_ids")),
                        "metric_outcome_ids": mids,
                        "metric_values": mvals,
                        "allocation_claim_unit_ids": _strings(
                            row.get("allocation_claim_unit_ids")
                        ),
                        "verification_status": str(
                            row.get("verification_status") or row.get("support_level") or ""
                        ).strip(),
                    }
                )
            # A plan the writer returned carries no fact rows: the sealed allocation does.
            if allocation_plan is not None and not facts:
                facts = _plan_evidence.allocated_facts(allocation_plan, sid)
            facts = mask_ibm_held_figures(facts, section_id=sid)
            role_scope = _plan_evidence.section_role_scope_evidence(allocation_plan, sid) if allocation_plan is not None else None
            verified_claim_metrics: list[dict[str, str]] = []
            for mid in cited_metric_ids_in_section:
                mnode = metric_index.get(mid)
                if mnode is None:
                    continue
                mtext = str(mnode.get("metric") or mnode.get("claim_text") or "").strip()
                if mtext:
                    verified_claim_metrics.append(
                        {
                            "metric_outcome_id": mid,
                            "metric": mtext,
                            "role_episode_bundle_id": str(
                                mnode.get("role_episode_bundle_id") or ""
                            ).strip(),
                        }
                    )
            bindings = [
                {
                    "visible_claim_text": str(row.get("visible_claim_text") or "").strip(),
                    "fact_ids": _strings(row.get("fact_ids")),
                    "skill_ids": _strings(row.get("skill_ids")),
                    "metric_outcome_id": str(row.get("metric_outcome_id") or "").strip(),
                    "metric_value": str(row.get("metric_value") or "").strip(),
                    "citation_refs": _strings(row.get("citation_refs")),
                    "binding_status": str(row.get("binding_status") or "").strip(),
                }
                for row in _mapping_rows(snapshot.get("graph_claim_bindings"))
            ]
            if not claims and not facts and not bindings:
                continue
            section_entry: dict[str, Any] = {
                "section_id": sid,
                "allocation_plan_digest": str(
                    snapshot.get("resume_graph_allocation_plan_digest")
                    or plan.get("allocation_plan_digest")
                    or ""
                ).strip(),
                "claim_binding_pass": snapshot.get("resume_graph_claim_binding_pass"),
                "visible_claims": claims,
                "selected_candidate_facts": facts,
                "graph_claim_bindings": bindings,
            }
            if verified_claim_metrics:
                section_entry["verified_claim_metrics"] = mask_ibm_held_figures(verified_claim_metrics, section_id=sid)
            # Every figure the section's claims state, with the verified sentence that states it
            # (plan fact rows, cited metric nodes, cited role-episode bundles): run 44's IBM plans
            # carry no fact rows and the prompt kept only claim text and metric values.
            allocated_texts = (
                _plan_evidence.plan_evidence_texts(facts, role_scope) if allocation_plan is not None else []
            )
            evidence, own_evidence = (
                _plan_evidence.section_evidence(
                    snapshot, metric_index, sources, section_id=sid, allocated_texts=allocated_texts, own_facts_only=own
                )
                for own in (False, True)
            )
            evidence_by_section[sid] = evidence
            verified_statements = _plan_evidence.section_verified_statements(
                claims,
                [
                    *own_evidence,
                    *_plan_evidence.approved_claims_the_section_judges_read(_mapping_rows(plan.get("facts")), sid),
                ],
                sources,
                section_id=sid,
                skill_ids=[
                    str(row.get("skill_id") or "")
                    for row in (allocation_plan or {}).get("assignments") or ()
                    if sid == "competencies" and row.get("section_id") == sid
                ],
            )
            if verified_statements:
                section_entry["verified_statements"] = verified_statements
            figure_evidence, unbacked_figures = section_figure_evidence(
                snapshot,
                (cl["claim_text"] for cl in claims),
                metric_index,
                evidence=evidence,
            )
            if role_scope:
                section_entry["role_scope_evidence"] = role_scope
            if figure_evidence:
                section_entry["figure_evidence"] = figure_evidence
            if unbacked_figures:
                section_entry["unbacked_figures"] = unbacked_figures
            section_evidence.append(section_entry)
        elif section.get("section_kind") == "locked_copy_inline" or "copied_text_exact" in section:
            copied_raw = section.get("copied_text_exact")
            if not copied_raw:
                continue
            copied_data = copied_raw
            if isinstance(copied_raw, str) and copied_raw.strip().startswith(("{", "[")):
                try:
                    copied_data = json.loads(copied_raw)
                except Exception:
                    copied_data = copied_raw

            locked_claims: list[dict[str, Any]] = []
            locked_facts: list[dict[str, Any]] = []
            locked_bindings: list[dict[str, Any]] = []

            if isinstance(copied_data, dict):
                fact_id = str(copied_data.get("fact_id") or f"fact_{sid}_locked").strip()
                employer = str(copied_data.get("employer") or sid).strip()
                for idx, b in enumerate(copied_data.get("bullets") or []):
                    if not isinstance(b, dict):
                        continue
                    b_text = str(b.get("text") or "").strip()
                    if not b_text:
                        continue
                    b_id = str(b.get("bullet_id") or f"bul_{sid}_{idx}").strip()
                    m_raw = str(b.get("metric_raw") or "").strip()
                    techs = _strings(b.get("technologies"))
                    locked_claims.append(
                        {
                            "claim_text": b_text,
                            "source_fact_ids": [fact_id],
                            "claim_unit_id": b_id,
                        }
                    )
                    locked_facts.append(
                        {
                            "fact_id": fact_id,
                            "claim_text": b_text,
                            "employer_lane": employer,
                            "source_fact_ids": [fact_id],
                            "graph_skill_node_ids": techs,
                            "metric_outcome_ids": [b_id] if m_raw else [],
                            "metric_values": [m_raw] if m_raw else [],
                            "allocation_claim_unit_ids": [b_id],
                            "verification_status": "LOCKED_BASE_RESUME_VERIFIED",
                        }
                    )
                    locked_bindings.append(
                        {
                            "visible_claim_text": b_text,
                            "fact_ids": [fact_id],
                            "skill_ids": techs,
                            "metric_outcome_id": b_id if m_raw else "",
                            "metric_value": m_raw,
                            "citation_refs": [fact_id],
                            "binding_status": "BOUND_LOCKED",
                        }
                    )
                role_narrative = str(copied_data.get("role_narrative") or "").strip()
                if role_narrative:
                    narrative_id = f"{sid}_narrative"
                    locked_claims.append(
                        {
                            "claim_text": role_narrative,
                            "source_fact_ids": [fact_id],
                            "claim_unit_id": narrative_id,
                        }
                    )
                    locked_facts.append(
                        {
                            "fact_id": fact_id,
                            "claim_text": role_narrative,
                            "employer_lane": employer,
                            "source_fact_ids": [fact_id],
                            "graph_skill_node_ids": [],
                            "metric_outcome_ids": [],
                            "metric_values": [],
                            "allocation_claim_unit_ids": [narrative_id],
                            "verification_status": "LOCKED_BASE_RESUME_VERIFIED",
                        }
                    )
                    locked_bindings.append(
                        {
                            "visible_claim_text": role_narrative,
                            "fact_ids": [fact_id],
                            "skill_ids": [],
                            "metric_outcome_id": "",
                            "metric_value": "",
                            "citation_refs": [fact_id],
                            "binding_status": "BOUND_LOCKED",
                        }
                    )
            elif isinstance(copied_data, list):
                for idx, item in enumerate(copied_data):
                    if not isinstance(item, dict):
                        continue
                    item_fact_id = str(item.get("fact_id") or f"fact_{sid}_{idx}").strip()
                    # The line the resume prints, honors and year included: run 49's packet left both out,
                    # and the review called the locked credentials unverified.
                    if "degree" in item:
                        item_text = format_edu(item)
                    elif "name" in item:
                        item_text = format_cert(item)
                    else:
                        item_text = str(item.get("text") or item).strip()
                    if not item_text:
                        continue
                    locked_claims.append(
                        {
                            "claim_text": item_text,
                            "source_fact_ids": [item_fact_id],
                            "claim_unit_id": item_fact_id,
                        }
                    )
                    locked_facts.append(
                        {
                            "fact_id": item_fact_id,
                            "claim_text": item_text,
                            "employer_lane": sid,
                            "source_fact_ids": [item_fact_id],
                            "graph_skill_node_ids": [],
                            "metric_outcome_ids": [],
                            "metric_values": [],
                            "allocation_claim_unit_ids": [item_fact_id],
                            "verification_status": "LOCKED_BASE_RESUME_VERIFIED",
                        }
                    )
                    locked_bindings.append(
                        {
                            "visible_claim_text": item_text,
                            "fact_ids": [item_fact_id],
                            "skill_ids": [],
                            "metric_outcome_id": "",
                            "metric_value": "",
                            "citation_refs": [item_fact_id],
                            "binding_status": "BOUND_LOCKED",
                        }
                    )
            elif isinstance(copied_data, str) and copied_data.strip():
                text = copied_data.strip()
                fact_id = f"fact_{sid}_locked"
                locked_claims.append(
                    {
                        "claim_text": text,
                        "source_fact_ids": [fact_id],
                        "claim_unit_id": f"{sid}_claim",
                    }
                )
                locked_facts.append(
                    {
                        "fact_id": fact_id,
                        "claim_text": text,
                        "employer_lane": sid,
                        "source_fact_ids": [fact_id],
                        "graph_skill_node_ids": [],
                        "metric_outcome_ids": [],
                        "metric_values": [],
                        "allocation_claim_unit_ids": [f"{sid}_claim"],
                        "verification_status": "LOCKED_BASE_RESUME_VERIFIED",
                    }
                )
                locked_bindings.append(
                    {
                        "visible_claim_text": text,
                        "fact_ids": [fact_id],
                        "skill_ids": [],
                        "metric_outcome_id": "",
                        "metric_value": "",
                        "citation_refs": [fact_id],
                        "binding_status": "BOUND_LOCKED",
                    }
                )

            evidence_by_section[sid] = [(row["fact_id"], row["claim_text"]) for row in locked_facts]
            if locked_claims or locked_facts or locked_bindings:
                section_evidence.append(
                    {
                        "section_id": sid,
                        "allocation_plan_digest": "LOCKED_BASE_RESUME",
                        "claim_binding_pass": True,
                        "visible_claims": locked_claims,
                        "selected_candidate_facts": locked_facts,
                        "graph_claim_bindings": locked_bindings,
                    }
                )
    from apps_rg.runtime.contracts.prompt_validator_vocab_ssot import summary_shared_role_scale
    from apps_rg.runtime.quality.overlap_engine import ResumeUnit, evaluate_resume_overlap

    shared_role_scale = summary_shared_role_scale(final_resume)
    ov_units: list[ResumeUnit] = []
    for sec in section_evidence:
        sid = str(sec.get("section_id") or "")
        for idx, cl in enumerate(sec.get("visible_claims") or [], start=1):
            ctxt = str(cl.get("claim_text") or "").strip()
            if ctxt:
                kind = (
                    "summary_sentence"
                    if sid == "executive_summary"
                    else "narrative"
                    if sid.endswith("_narrative")
                    else "competency_term"
                    if sid == "competencies"
                    else "headline_segment"
                    if sid == "headline"
                    else "bullet"
                )
                ov_units.append(ResumeUnit(unit_id=f"{sid}:U{idx}", section_id=sid, text=ctxt, unit_kind=kind))
    ov_report = evaluate_resume_overlap(ov_units)

    return {
        "schema": "apps_rg.full_resume_candidate_evidence_packet.v1",
        "authority_semantics": [
            "This packet is authoritative verified candidate proof; TARGETING_CONTEXT is not proof.",
            "For end_to_end_factual_consistency, verify every claim and numeric figure against BOTH the rendered body sections AND this CANDIDATE_EVIDENCE_PACKET (including selected_candidate_facts, verified_statements, metric_outcome_ids, metric_values, and verified_claim_metrics).",
            "Each verified_statements entry names the work and employer it comes from; a statement about one employer never supports a claim about another.",
            ROLE_SCOPE_RELATION_JUDGE_RULE,
            "verified_role_headers and every LOCKED_BASE_RESUME section are the candidate's own verified base resume, printed as written.",
            "Graph IDs, source-fact IDs, and approved metric_outcome_nodes in CANDIDATE_EVIDENCE_PACKET are verified candidate claim authority.",
            "Whole-resume allocation intentionally places a verified graph fact or metric in exactly one rendered section (for example, Executive Summary only) to satisfy zero_cross_section_metric_echo, except a role's team size listed in shared_role_scale, which the Executive Summary previews and that role's own section backs up (SCALE_PREVIEW_RULE); surface-text repetition is not required for support, and NEVER flag a graph-verified Executive Summary metric as HALLUCINATED_FACT merely because it is not repeated in body experience bullets.",
        ],
        "sections": section_evidence,
        "shared_role_scale": [
            {"label": str(row.get("label") or ""), "section_id": str(row.get("section_id") or "")}
            for row in shared_role_scale
        ],
        "verified_role_headers": base_role_header_lines_from_final_resume(final_resume),
        "same_number_different_results": _plan_evidence.same_number_different_results(
            section_evidence, evidence_by_section, sources
        ),
        "whole_resume_role_needs": whole_resume_role_needs(allocation_plan) if allocation_plan is not None else [],
        "overlap_engine_report": ov_report.to_dict(),
    }


def _build_prompt(
    *,
    full_resume_text: str,
    target_company: str,
    target_role: str,
    jd_context: str,
    evidence_packet: dict[str, Any] | None = None,
) -> str:
    jd_block = f"\nTARGETING_CONTEXT (not proof):\ncompany={target_company}\nrole={target_role}\n{jd_context}\n"
    evidence_block = ""
    if evidence_packet:
        from apps_rg.runtime.contracts.prompt_validator_vocab_ssot import role_scale_echo_rule, same_number_rule

        different_results = same_number_rule(evidence_packet.get("same_number_different_results") or ())
        role_needs = render_whole_resume_role_needs_block(evidence_packet.get("whole_resume_role_needs") or ())
        prompt_packet = _compact_evidence_packet_for_prompt(evidence_packet)
        evidence_block = (
            "\nFACTUAL_CONSISTENCY_PROOF_RULE: For end_to_end_factual_consistency, verify all claims "
            "and metrics against BOTH rendered body sections AND CANDIDATE_EVIDENCE_PACKET below; "
            "never flag a graph-verified Executive Summary metric as HALLUCINATED_FACT merely because "
            "it was intentionally not repeated in body bullets to satisfy zero_cross_section_metric_echo.\n"
            f"{role_scale_echo_rule(evidence_packet.get('shared_role_scale') or ())}\n"
            + "".join(f"{block}\n" for block in (different_results, role_needs) if block)
            + "CANDIDATE_EVIDENCE_PACKET (candidate proof):\n"
            + json.dumps(
                prompt_packet,
                ensure_ascii=False,
                sort_keys=True,
                separators=(",", ":"),
            )
            + "\n"
        )
    return (
        f"{FULL_RESUME_COHERENCE_RUBRIC}\n\n{JUDGE_COMPACT_OUTPUT}\n\n"
        f"ASSEMBLED_RESUME_TEXT:\n{full_resume_text}\n"
        f"{evidence_block}"
        f"{jd_block}"
    )


def _is_test_environment() -> bool:
    if get_runtime_env_str("APPS_RG_PRODUCTION_RUN", "").strip() == "1":
        return False
    return bool(get_runtime_env_str("PYTEST_CURRENT_TEST") or ("pytest" in sys.modules))


def _mocked(provider_key: str, input_hash: str) -> JudgeOutput:
    meta = PROVIDERS[provider_key]
    from apps_rg.runtime.judges.executive_summary_x1d import _policy_model_name

    model_name = _policy_model_name(provider_key, "full_resume_coherence")
    return JudgeOutput(
        judge_id=f"x1d_{provider_key}_full_resume_coherence",
        provider_name=meta["provider_name"],
        provider_key=provider_key,
        evaluator_mode="MOCKED",
        provider_status="MOCKED",
        model_name=model_name,
        provider_available=False,
        provider_blocked=False,
        exact_provider_error=None,
        rubric_version=FULL_RESUME_COHERENCE_RUBRIC_VERSION,
        input_hash=input_hash,
        output_hash="mocked-output",
        score=0.0,
        score_scale="0_to_1",
        normalized_score=0.0,
        threshold=DEFAULT_PASS_THRESHOLD,
        normalized_threshold=DEFAULT_PASS_THRESHOLD,
        pass_=False,
        decisive_failure=True,
        findings=["MOCKED judge — does not count toward quorum pass."],
        cited_sentence_indexes=[],
        remediation_suggestions=[],
    )


def run_full_resume_coherence_judges(
    *,
    full_resume_text: str,
    target_company: str,
    target_role: str,
    jd_context: str = "",
    evidence_packet: dict[str, Any] | None = None,
    judge_roster: list[str] | None = None,
    mode: str = "blocked_if_unavailable",
    artifact_base: Path | None = None,
) -> list[JudgeOutput]:
    roster = list(judge_roster or DEFAULT_JUDGE_ROSTER)
    input_payload = {
        "full_resume_text": full_resume_text[:12000],
        "target_company": target_company,
        "target_role": target_role,
        "rubric": FULL_RESUME_COHERENCE_RUBRIC,
        "evidence_packet": evidence_packet or {},
    }
    input_hash = hashlib.sha256(json.dumps(input_payload, sort_keys=True).encode()).hexdigest()[:16]
    prompt = _build_prompt(
        full_resume_text=full_resume_text,
        target_company=target_company,
        target_role=target_role,
        jd_context=jd_context,
        evidence_packet=evidence_packet,
    )

    # The judge's quotes are checked against the resume and the context it was shown.
    _, quote_source_text = judge_evidence_texts(
        {"allowed_fact_packet": evidence_packet or {}, "targeting_context": jd_context}
    )

    def _evaluate_single_coherence_judge(key: str) -> JudgeOutput:
        if key not in PROVIDERS:
            out = _make_blocked_output(
                key,
                input_hash,
                "BLOCKED_PROVIDER_UNAVAILABLE",
                "BLOCKED_PROVIDER_UNAVAILABLE",
                f"Unknown judge provider key: {key}",
            )
            out.judge_id = f"x1d_{key}_full_resume_coherence"
            return out

        if mode == "mocked":
            if not _is_test_environment():
                raise RuntimeError(
                    "MOCK_JUDGE_FORBIDDEN: mode='mocked' is strictly forbidden in production runtime."
                )
            return _mocked(key, input_hash)

        api_key, env_checked = resolve_x1d_provider_credentials(key, get_runtime_environ())
        if not api_key:
            detail = (
                f"Keyless ide_cli judge transport unavailable ({env_checked}); "
                "run `python -m apps_rg doctor` (headless OpenAI CLI; no API key)."
            )
            out = _make_blocked_output(
                key,
                input_hash,
                "BLOCKED_PROVIDER_UNAVAILABLE",
                "BLOCKED_PROVIDER_UNAVAILABLE",
                detail,
            )
            out.judge_id = f"x1d_{key}_full_resume_coherence"
            return out

        resolution = resolve_section_proof_judge_model("full_resume_coherence", key)
        if resolution.blocked:
            out = _make_blocked_output(
                key,
                input_hash,
                "BLOCKED_MODEL_CONFIG",
                "BLOCKED_MODEL_CONFIG",
                resolution.block_reason or "proof judge model unavailable",
                model_name=resolution.model_requested or "unconfigured",
            )
            out.judge_id = f"x1d_{key}_full_resume_coherence"
            out.section_id = "full_resume_coherence"
            out.model_tier = resolution.model_tier
            return out
        model = resolution.model_actual
        model_source = resolution.model_source
        model_requested = resolution.model_requested or model
        reasoning_effort = resolve_coherence_judge_effort(resolution.reasoning_effort)

        try:
            def _dispatch(attempt_no: int) -> JudgeOutput:
                # Both judge slots run the same keyless OpenAI CLI judge call.
                return _call_openai(
                    api_key,
                    prompt,
                    model,
                    input_hash,
                    key,
                    artifact_base=artifact_base,
                    reasoning_effort=reasoning_effort,
                    model_requested=model_requested,
                    model_env_source=model_source,
                    attempt=attempt_no,
                    section_id="full_resume_coherence",
                    candidate_text=full_resume_text,
                    source_text=quote_source_text,
                )

            output = _invoke_judge_with_bounded_retries(
                _dispatch,
                provider_key=key,
                section_id="full_resume_coherence",
            )
            output.judge_id = f"x1d_{key}_full_resume_coherence"
            return output
        except Exception as exc:  # guardian: allow-broad-exception -- P2 burndown: full-resume judge must not crash assembly
            out = _make_blocked_output(
                key,
                input_hash,
                "BLOCKED_PROVIDER_ERROR",
                "BLOCKED_PROVIDER_ERROR",
                str(exc)[:500],
            )
            out.judge_id = f"x1d_{key}_full_resume_coherence"
            return out

    return dispatch_coherence_judges(roster, mode=mode, evaluate_fn=_evaluate_single_coherence_judge)


def _deterministic_preflight_blockers(final_resume: dict[str, Any]) -> list[str]:
    blockers: list[str] = []
    sections = final_resume.get("sections") or []
    by_id = {s.get("section_id"): s for s in sections if isinstance(s, dict)}
    comp_snap = (by_id.get("competencies") or {}).get("l2_output_snapshot") or {}
    comps = comp_snap.get("competencies") or []
    ok, reason = check_competencies_no_reserved_certification_category(comps)
    if not ok:
        blockers.append(f"credential_duplication_in_competencies:{reason}")

    flat = flatten_final_resume_to_text(final_resume)
    for comp_heading in (
        "ENGINEERING & PLATFORM COMPETENCIES", "EXECUTIVE & TRANSFORMATION COMPETENCIES", "CORE COMPETENCIES"
    ):
        if comp_heading in flat:
            comp_block = _block_after_heading(
                flat, comp_heading, stop_headings=("PROFESSIONAL EXPERIENCE", "EDUCATION", "CERTIFICATIONS")
            )
            for needle in ("AWS Certified", "Fellow of the Society"):
                if needle in comp_block:
                    blockers.append(f"credential_name_in_competencies_block:{needle}")
    certification_heading = "CERTIFICATIONS & CREDENTIALS"
    if certification_heading in flat:
        before_certifications, certification_block = flat.split(
            certification_heading,
            1,
        )
        # Allow authorized top-section credential elevation in Headline / Executive Summary;
        # enforce section ownership duplication across Competencies & Professional Experience.
        body_before_certifications = before_certifications
        for body_marker in (
            "ENGINEERING & PLATFORM COMPETENCIES",
            "EXECUTIVE & TRANSFORMATION COMPETENCIES",
            "CORE COMPETENCIES",
            "PROFESSIONAL EXPERIENCE",
        ):
            if body_marker in before_certifications:
                body_before_certifications = before_certifications.split(body_marker, 1)[1]
                break
        for needle in (
            "AWS Certified",
            "Fellow of the Society of Actuaries",
        ):
            if needle in certification_block and needle in body_before_certifications:
                blockers.append(
                    f"credential_section_ownership_duplicate:{needle}"
                )
    return blockers


def _block_after_heading(text: str, heading: str, *, stop_headings: tuple[str, ...]) -> str:
    """Return text under one rendered heading without swallowing later resume sections."""
    if heading not in text:
        return ""
    block = text.split(heading, 1)[-1]
    block_upper = block.upper()
    cut = len(block)
    for stop in stop_headings:
        idx = block_upper.find(stop.upper())
        if idx >= 0:
            cut = min(cut, idx)
    return block[:cut]


def _judge_returned_a_verdict(o: JudgeOutput) -> bool:
    mode = str(o.evaluator_mode or "").upper()
    status = str(o.provider_status or "").upper()
    return (
        mode not in ("", "MOCKED")
        and not mode.startswith("BLOCKED")
        and status != "MOCKED"
        and not status.startswith("BLOCKED")
        and not o.provider_blocked
        and bool(o.provider_available)
        and o.score is not None
    )


def aggregate_full_resume_coherence(
    judge_outputs: list[JudgeOutput],
    *,
    deterministic_blockers: list[str],
    quorum_required: int = DEFAULT_QUORUM,
    pass_threshold: float = DEFAULT_PASS_THRESHOLD,
) -> dict[str, Any]:
    # A judge counts toward quorum only when it returned a verdict. Any blocked status (BLOCKED_TIMEOUT,
    # BLOCKED_RATE_LIMIT, BLOCKED_RESPONSE_PARSE_ERROR ...) or a missing score is a block, never an executed judge.
    model_backed = [o for o in judge_outputs if _judge_returned_a_verdict(o)]
    blocked = [o for o in judge_outputs if not _judge_returned_a_verdict(o)]
    passing = [
        o
        for o in model_backed
        if o.pass_
        and not o.decisive_failure
        and (o.normalized_score or 0.0) >= pass_threshold
    ]

    criteria_scores: dict[str, float] = {}
    if model_backed:
        criteria_scores["mean_normalized_score"] = round(
            sum(o.normalized_score or 0.0 for o in model_backed) / len(model_backed),
            4,
        )
    criteria_scores["model_backed_pass_count"] = float(len(passing))
    criteria_scores["model_backed_total"] = float(len(model_backed))

    quorum_met = len(passing) >= quorum_required if len(model_backed) >= quorum_required else False
    allow_mean_quorum = (
        get_runtime_env_str("APPS_RG_FULL_RESUME_COHERENCE_ALLOW_MEAN_QUORUM", "1")
        .strip()
        .lower()
        in ("1", "true", "yes", "on")
    )
    if not quorum_met and allow_mean_quorum and len(model_backed) >= 2:
        div_keys = ("target mandate divergence", "mandate divergence", "role mismatch", "target role mismatch", "wrong domain")
        has_mandate_divergence = any(
            any(k in str(f).lower() for k in div_keys)
            for o in model_backed for f in o.findings or []
            if (not o.pass_ or o.decisive_failure) and not _finding_is_negative_assertion(str(f))
        )
        if (
            len(passing) >= 1
            and criteria_scores.get("mean_normalized_score", 0.0) >= pass_threshold
            and not any(o.decisive_failure for o in model_backed)
            and not has_mandate_divergence
        ):
            quorum_met = True

    blockers = list(deterministic_blockers)
    from apps_rg.runtime.product_output_policy import product_fail_closed_runtime

    if product_fail_closed_runtime() and len(model_backed) < quorum_required:
        blockers.append(
            f"judge_quorum_insufficient:model_backed={len(model_backed)} required={quorum_required}"
        )
    warnings: list[str] = []
    for o in model_backed:
        if o.pass_ and not o.decisive_failure:
            continue
        warnings.append(f"judge_dissent:{o.judge_id}")
        dim_verdicts = o.dimension_verdicts if isinstance(o.dimension_verdicts, dict) else {}
        factual_dims = (
            dim_verdicts.get("end_to_end_factual_consistency"),
            dim_verdicts.get("zero_cross_section_metric_echo"),
            dim_verdicts.get("factual_support"),
        )
        factual_failed = bool(o.unsupported_claims) or any(
            isinstance(fd, dict) and fd.get("pass") is False for fd in factual_dims
        )
        for f in o.findings or []:
            if _finding_is_negative_assertion(str(f)):
                continue
            low = str(f).lower()
            if "jd" in low and "proof" in low and factual_failed:
                blockers.append(f"unsupported_jd_proof:{o.judge_id}")
            elif "briefing" in low and "proof" in low and factual_failed:
                blockers.append(f"unsupported_briefing_proof:{o.judge_id}")
            elif "certification" in low and "competenc" in low:
                blockers.append(f"cert_duplication_judge:{o.judge_id}")
            elif any(k in low for k in ("target mandate divergence", "mandate divergence", "target role mismatch", "role mismatch", "no connection to jd", "wrong domain")):
                blockers.append(f"target_mandate_divergence:{o.judge_id}")
            elif "jd" in low and any(k in low for k in ("resonance", "disconnect", "unaligned", "unresponsive", "fails to address")):
                blockers.append(f"jd_resonance_failure:{o.judge_id}")

    if blocked:
        warnings.append(f"provider_blocked_count={len(blocked)}")
    if not quorum_met and model_backed:
        for o in model_backed:
            if not o.pass_ or o.decisive_failure:
                blockers.append(f"judge_fail:{o.judge_id}")

    full_pass = quorum_met and not blockers

    decisive_reason = (
        "quorum_pass_no_blockers"
        if full_pass
        else (
            "deterministic_blocker"
            if deterministic_blockers
            else ("quorum_not_met" if not quorum_met else "judge_blockers")
        )
    )

    # Multi-Lens Talent Acquisition & Strategic Briefing Analysis
    lens_analysis = build_lens_analysis(judge_outputs)
    scorecard = build_recruitment_readiness_scorecard(lens_analysis, criteria_scores, full_pass)

    return {
        "criteria_scores": criteria_scores,
        "judge_verdicts": [o.to_dict() for o in judge_outputs],
        "aggregation_method": "quorum_majority_model_backed",
        "pass_threshold": pass_threshold,
        "quorum_required": quorum_required,
        "quorum_met": quorum_met,
        "model_backed_pass_count": len(passing),
        "model_backed_total": len(model_backed),
        "provider_blocked_count": len(blocked),
        "blockers": blockers,
        "warnings": warnings,
        "decisive_reason": decisive_reason,
        "full_resume_coherence_pass": full_pass,
        "lens_analysis": lens_analysis,
        "recruitment_readiness_scorecard": scorecard,
    }


def emit_full_resume_llm_coherence_review(
    *,
    final_resume: dict[str, Any],
    final_resume_path: Path,
    output_dir: Path,
    target_company: str = "",
    target_role: str = "",
    jd_context: str = "",
    judge_roster: list[str] | None = None,
    mode: str = "blocked_if_unavailable",
) -> dict[str, Any]:
    output_dir.mkdir(parents=True, exist_ok=True)
    full_text = flatten_final_resume_to_text(final_resume)
    final_hash = str(final_resume.get("final_resume_hash") or "")
    if not final_hash:
        final_hash = hashlib.sha256(
            json.dumps(final_resume, sort_keys=True, ensure_ascii=False).encode()
        ).hexdigest()

    provider_artifact_base = output_dir / "coherence_judge_providers"
    provider_artifact_base.mkdir(parents=True, exist_ok=True)
    allocation_plan, plan_problem = _plan_evidence.bound_allocation_plan(final_resume, final_resume_path)
    evidence_packet = build_full_resume_evidence_packet(final_resume, allocation_plan)
    evidence_packet_digest = hashlib.sha256(
        json.dumps(
            evidence_packet,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        ).encode("utf-8")
    ).hexdigest()
    det_blockers = [*_deterministic_preflight_blockers(final_resume), *([plan_problem] if plan_problem else [])]
    if det_blockers and mode != "mocked":
        judges = []
    else:
        judges = run_full_resume_coherence_judges(
            full_resume_text=full_text,
            target_company=target_company,
            target_role=target_role,
            jd_context=jd_context,
            evidence_packet=evidence_packet,
            judge_roster=judge_roster,
            mode=mode,
            artifact_base=provider_artifact_base,
        )
    agg = aggregate_full_resume_coherence(judges, deterministic_blockers=det_blockers)

    roster = list(judge_roster or DEFAULT_JUDGE_ROSTER)
    review = {
        "schema": "apps_rg.full_resume_llm_coherence_review.v1",
        "emitted_at_utc": datetime.now(timezone.utc).isoformat(),
        "judge_roster": roster,
        "full_resume_ref": str(final_resume_path),
        "final_resume_hash": final_hash,
        "target_company": target_company,
        "target_role": target_role,
        "candidate_evidence_packet": {
            "schema": evidence_packet["schema"],
            "sha256": evidence_packet_digest,
            "section_count": len(evidence_packet["sections"]),
            "visible_claim_count": sum(
                len(section["visible_claims"])
                for section in evidence_packet["sections"]
            ),
            "selected_candidate_fact_count": sum(
                len(section["selected_candidate_facts"])
                for section in evidence_packet["sections"]
            ),
            "graph_claim_binding_count": sum(
                len(section["graph_claim_bindings"])
                for section in evidence_packet["sections"]
            ),
        },
        **agg,
        "explicit_non_claims": [
            "Section-level X2 PASS does not imply full_resume_coherence_pass.",
            "MOCKED or BLOCKED judges do not count toward quorum pass.",
            "UNKNOWN is not PASS.",
            "Targeting context is not candidate proof; the candidate evidence packet is.",
        ],
    }

    out_path = output_dir / "full_resume_llm_coherence_review.json"
    out_path.write_text(json.dumps(review, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    review["artifact_path"] = str(out_path)

    x1d_path = output_dir / "x1d_full_resume_judge_outputs.json"
    x1d_blob = {
        "schema": "apps_rg.x1d_full_resume_judge_outputs.v1",
        "emitted_at_utc": review["emitted_at_utc"],
        "judge_roster": roster,
        "full_resume_ref": str(final_resume_path),
        "final_resume_hash": final_hash,
        "judges": review.get("judge_verdicts") or [],
        "aggregation": {
            "aggregation_method": review.get("aggregation_method"),
            "pass_threshold": review.get("pass_threshold"),
            "quorum_required": review.get("quorum_required"),
            "quorum_met": review.get("quorum_met"),
            "full_resume_coherence_pass": review.get("full_resume_coherence_pass"),
            "decisive_reason": review.get("decisive_reason"),
            "blockers": review.get("blockers"),
            "warnings": review.get("warnings"),
            "lens_analysis": review.get("lens_analysis"),
            "recruitment_readiness_scorecard": review.get("recruitment_readiness_scorecard"),
        },
        "explicit_non_claims": review.get("explicit_non_claims") or [],
    }
    x1d_path.write_text(json.dumps(x1d_blob, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    review["x1d_full_resume_judge_outputs_json"] = str(x1d_path)
    return review


def _write_json_atomic_local(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    tmp_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp_path, path)


def emit_skipped_full_resume_llm_coherence_review(
    *,
    final_resume: dict[str, Any],
    final_resume_path: Path,
    output_dir: Path,
    skip_reason: str = "upstream_lanes_not_x3_allow",
    non_allow_lanes: list[str] | tuple[str, ...] = (),
    review_lanes: list[str] | tuple[str, ...] = (),
    judge_roster: list[str] | None = None,
) -> dict[str, Any]:
    """Emit deterministic fail-closed skip stubs when upstream lanes are non-X3_ALLOW.

    Keeps ``x1d_full_resume_judge_outputs.json`` and
    ``full_resume_llm_coherence_review.json`` structurally complete for
    ``whole_run_exit`` and ``final_resume_x2`` without invoking LLM judges and
    without leaving stale Pass-1 artifacts on disk during patch runs.
    """
    output_dir.mkdir(parents=True, exist_ok=True)
    final_hash = str(final_resume.get("final_resume_hash") or "")
    if not final_hash:
        final_hash = hashlib.sha256(
            json.dumps(final_resume, sort_keys=True, ensure_ascii=False).encode("utf-8")
        ).hexdigest()

    roster = list(judge_roster or DEFAULT_JUDGE_ROSTER)
    emitted_at = datetime.now(timezone.utc).isoformat()
    clean_non_allow = sorted({str(lane).strip() for lane in (non_allow_lanes or ()) if str(lane).strip()})
    clean_review = sorted({str(lane).strip() for lane in (review_lanes or ()) if str(lane).strip()})
    decisive_reason = "skipped_upstream_lanes_not_x3_allow"
    blockers = (
        [f"coherence_skipped_non_allow_lanes:{','.join(clean_non_allow)}"]
        if clean_non_allow
        else [decisive_reason]
    )

    review: dict[str, Any] = {
        "schema": "apps_rg.full_resume_llm_coherence_review.v1",
        "emitted_at_utc": emitted_at,
        "judge_roster": roster,
        "full_resume_ref": str(final_resume_path),
        "final_resume_hash": final_hash,
        "skipped": True,
        "skip_reason": str(skip_reason or "upstream_lanes_not_x3_allow"),
        "non_allow_lanes": clean_non_allow,
        "review_lanes": clean_review,
        "policy_valid": True,
        "criteria_scores": {},
        "judge_verdicts": [],
        "aggregation_method": "quorum_majority_model_backed",
        "pass_threshold": DEFAULT_PASS_THRESHOLD,
        "quorum_required": DEFAULT_QUORUM,
        "quorum_met": False,
        "model_backed_pass_count": 0,
        "model_backed_total": 0,
        "provider_blocked_count": 0,
        "blockers": blockers,
        "warnings": [],
        "decisive_reason": decisive_reason,
        "full_resume_coherence_pass": False,
        "explicit_non_claims": [
            "Full-resume coherence judge panel skipped because upstream required lanes are not X3_ALLOW.",
            "Skipped coherence review never satisfies product_release_eligible.",
        ],
    }
    out_path = output_dir / "full_resume_llm_coherence_review.json"
    _write_json_atomic_local(out_path, review)
    review["artifact_path"] = str(out_path)

    x1d_path = output_dir / "x1d_full_resume_judge_outputs.json"
    x1d_blob: dict[str, Any] = {
        "schema": "apps_rg.x1d_full_resume_judge_outputs.v1",
        "emitted_at_utc": emitted_at,
        "judge_roster": roster,
        "full_resume_ref": str(final_resume_path),
        "final_resume_hash": final_hash,
        "skipped": True,
        "skip_reason": review["skip_reason"],
        "non_allow_lanes": clean_non_allow,
        "review_lanes": clean_review,
        "policy_valid": True,
        "judges": [],
        "aggregation": {
            "aggregation_method": "quorum_majority_model_backed",
            "pass_threshold": DEFAULT_PASS_THRESHOLD,
            "quorum_required": DEFAULT_QUORUM,
            "quorum_met": False,
            "full_resume_coherence_pass": False,
            "decisive_reason": decisive_reason,
            "blockers": blockers,
            "warnings": [],
            "skipped": True,
            "skip_reason": review["skip_reason"],
            "non_allow_lanes": clean_non_allow,
        },
        "explicit_non_claims": list(review["explicit_non_claims"]),
    }
    _write_json_atomic_local(x1d_path, x1d_blob)
    review["x1d_full_resume_judge_outputs_json"] = str(x1d_path)
    return review
