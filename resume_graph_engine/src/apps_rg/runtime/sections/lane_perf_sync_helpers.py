"""Companion helpers for Competencies, Headline, Role Episode, and Graph Selector lanes."""
from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from typing import Any, Mapping

from apps_rg.runtime.contracts.stopword_vocab_ssot import TOKEN_OVERLAP_STOPWORDS

_STOPWORDS = TOKEN_OVERLAP_STOPWORDS
_INSURANCE_CONTEXT_TOKENS = frozenset(
    {"insurance", "brokerage", "underwriting", "claims", "guidewire", "actuarial", "carrier", "solvency"}
)
_AI_GOVERNANCE_CONTEXT_TOKENS = frozenset(
    {"agentic", "llm", "frontier", "safety", "anthropic", "guardrail", "sandbox", "route", "model"}
)


def mark_frozen_competencies_targeting(
    targeting_context: dict[str, Any],
    pp_meta: dict[str, Any],
) -> bool:
    graph_plan = pp_meta.get("selected_graph_evidence_plan")
    has_frozen = bool(isinstance(graph_plan, dict) and graph_plan.get("allocation_assignments"))
    if has_frozen:
        targeting_context["frozen_allocation_materialized"] = True
    return has_frozen


def extract_lane_targeting_kwargs(args: Any) -> dict[str, str]:
    return {
        "target_role": str(getattr(args, "target_title", "") or getattr(args, "target_role", "") or ""),
        "target_company": str(getattr(args, "target_company", "") or ""),
        "jd_text": str(getattr(args, "jd_text", "") or ""),
        "briefing": str(getattr(args, "briefing", "") or ""),
    }


def build_blocked_pre_judge_rows(
    *,
    section_id: str,
    judge_keys: list[str] | tuple[str, ...],
    failed_gate_ids: list[str],
    rubric_version: str = "",
    default_judge_keys: tuple[str, ...] = ("slot1_judge", "openai_chatgpt"),
) -> list[dict[str, Any]]:
    """Build schema-valid BLOCKED_PRE_JUDGE_GATE JudgeOutput rows when deterministic X2 fails."""
    from apps_rg.runtime.judges.executive_summary_x1d import JudgeOutput

    keys = [str(k).strip() for k in (judge_keys or default_judge_keys) if str(k).strip()]
    if not keys:
        keys = list(default_judge_keys)
    summary = ", ".join(str(g) for g in failed_gate_ids[:5] if str(g)) or "pre_x2_failed"
    return [
        JudgeOutput(
            judge_id=f"x1d_{jk}_{section_id}",
            provider_name=jk,
            provider_key=jk,
            evaluator_mode="BLOCKED_PRE_JUDGE_GATE",
            provider_status="BLOCKED_PRE_JUDGE_DETERMINISTIC_GATE",
            model_name="deterministic_pre_judge_gate",
            provider_available=False,
            provider_blocked=True,
            exact_provider_error=f"Skipped LLM judge due to X2 failure: {summary}",
            rubric_version=rubric_version or f"{section_id}_x1d_v1",
            pass_=False,
            decisive_failure=True,
            findings=list(failed_gate_ids),
            fail_reasons=list(failed_gate_ids),
            proof_eligible_judge=False,
            advisory_only=False,
            section_id=section_id,
        ).to_dict()
        for jk in keys
    ]


def select_non_colliding_competency_synonym(
    worst: str,
    words: list[str],
    synonym_map: dict[str, str],
) -> str:
    sub = synonym_map.get(worst.lower(), "delivery")
    lower_words = [w.lower() for w in words]
    if sub.lower() in lower_words:
        return "operational" if "operational" not in lower_words else "enterprise"
    return sub


@lru_cache(maxsize=64)
def _index_target_alignment_terms(
    target: str,
    target_terms: tuple[str, ...],
) -> tuple[frozenset[str], frozenset[str], tuple[str, ...], bool, bool]:
    """Precompute target word sets and matched domain terms once per unique target JD."""
    from apps_rg.runtime.c0.mandate_routing_engine import has_word_signal

    target_words = frozenset(target.split())
    target_content = target_words - _STOPWORDS
    matched_terms: list[str] = []
    for term in target_terms:
        clean_term = str(term or "").strip()
        if clean_term and has_word_signal(target, clean_term):
            matched_terms.append(clean_term)
    has_insurance_ctx = bool(target_words & _INSURANCE_CONTEXT_TOKENS)
    has_ai_gov_ctx = bool(target_words & _AI_GOVERNANCE_CONTEXT_TOKENS)
    return target_words, target_content, tuple(matched_terms), has_insurance_ctx, has_ai_gov_ctx


def score_domain_aware_target_alignment(
    target: str,
    candidate: str,
    target_terms: tuple[str, ...] | list[str],
) -> float:
    from apps_rg.runtime.c0.mandate_routing_engine import has_word_signal

    if not target or not candidate:
        return 0.0
    terms_key = target_terms if isinstance(target_terms, tuple) else tuple(target_terms)
    _, target_content, matched_terms, target_has_ins, target_has_ai = _index_target_alignment_terms(
        target,
        terms_key,
    )
    candidate_words = set(candidate.split())
    score = 0.0
    for clean_term in matched_terms:
        if not has_word_signal(candidate, clean_term):
            continue
        if clean_term == "policy":
            same_domain = bool(
                (target_has_ins and candidate_words & _INSURANCE_CONTEXT_TOKENS)
                or (target_has_ai and candidate_words & _AI_GOVERNANCE_CONTEXT_TOKENS)
            )
            if not same_domain:
                continue
        score += 1.0
    overlap = len(target_content & (candidate_words - _STOPWORDS))
    score += min(overlap, 8) * 0.1
    return round(score, 6)


def format_headline_clarity_reason(clarity_pre: dict[str, Any]) -> str:
    reasons = list(clarity_pre.get("opaque_segments") or []) + list(
        clarity_pre.get("semantic_overlap_issues") or []
    )
    return "headline_pre_x1d_resume_native_clarity:" + "|".join(reasons)


def remap_trimmed_headline_claim_ledger(
    fixed_parsed: dict[str, Any],
    old_segments: tuple[str, ...],
    new_segments: list[str],
) -> None:
    ledger = fixed_parsed.get("claim_ledger")
    if not isinstance(ledger, list):
        return
    seg_map = {
        old.strip().lower(): new.strip()
        for old, new in zip(old_segments, new_segments)
        if old.strip() and new.strip()
    }
    rebuilt: list[Any] = []
    for idx, row in enumerate(ledger):
        if not isinstance(row, dict):
            rebuilt.append(row)
            continue
        nr = dict(row)
        cur = str(nr.get("claim_text") or "").strip()
        mapped = seg_map.get(cur.lower())
        if mapped:
            nr["claim_text"] = mapped
        elif idx < len(new_segments):
            nr["claim_text"] = new_segments[idx]
        rebuilt.append(nr)
    fixed_parsed["claim_ledger"] = rebuilt


def _headline_rewrite_binding_issues(
    headline_line: str, claim_ledger: list[dict[str, Any]], evidence: Mapping[str, Any]
) -> list[str]:
    """The final statement gate and graph-claim binding, read on a rewritten headline's own claim rows."""
    from apps_rg.runtime.c0.resume_graph_claim_binding import validate_claim_rows_against_resume_graph_allocation
    from apps_rg.runtime.contracts.prompt_validator_vocab_ssot import HEADLINE_PILLAR_STATEMENT_GATE_ID
    from apps_rg.runtime.validators.headline_x2 import check_headline_pillar_statement_binding

    issues: list[str] = []
    if evidence.get("allowed_fact_packet") is not None:
        ok, _observed, reason = check_headline_pillar_statement_binding(
            headline_line=headline_line, claim_ledger=claim_ledger, allowed_fact_packet=evidence["allowed_fact_packet"]
        )
        if not ok:
            issues.append(f"{HEADLINE_PILLAR_STATEMENT_GATE_ID}:{reason}")
    issues.extend(
        f"x2_resume_graph_claim_binding:{failure}"
        for failure in validate_claim_rows_against_resume_graph_allocation(
            section_id="headline", claim_rows=claim_ledger, selected_fact_plan=evidence.get("selected_fact_plan")
        )
    )
    return issues


def evaluate_final_headline_pre_judge_contract(
    *,
    headline_line: str,
    parsed_output: dict[str, Any] | None,
    claim_ledger: list[dict[str, Any]],
    allowed_fact_ids: set[str],
    proof_pool_metadata: dict[str, Any] | None,
    fallback_facts: list[dict[str, Any]] | None,
    word_min: int,
    word_max: int,
    word_count_fn: Any,
    has_valid_prefix_fn: Any,
    clarity_report_fn: Any,
    evaluate_grounding_fn: Any,
    rewrite_evidence: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """The checks a headline passes before it is judged.

    ``rewrite_evidence`` (``allowed_fact_packet`` and ``selected_fact_plan``) is given for a rewrite made
    after judging: it also answers the statement and allocation checks the final gates run, so a rewrite
    that lost a declaration is sent back instead of judged, accepted and then blocked."""
    hl = str(headline_line or "").strip()
    pipe_ok = hl.count(" | ") == 3 and "\n" not in hl
    prefix_ok = bool(hl) and bool(has_valid_prefix_fn(hl))
    wc = int(word_count_fn(hl)) if hl else 0
    wc_ok = word_min <= wc <= word_max
    from apps_rg.runtime.sections.section_product_shape_ssot import HEADLINE_MAX_CHARS

    chars_ok = len(hl) <= HEADLINE_MAX_CHARS
    clarity = clarity_report_fn(hl) if hl else {"pass": False, "opaque_segments": [], "semantic_overlap_issues": ["empty_headline"]}
    pairwise_overlaps: list[str] = []
    if pipe_ok:
        tail_segs = [p.strip() for p in hl.split(" | ")[1:4]]
        seg_stems = [
            {
                w[:-1] if len(w) > 4 and w.endswith("s") else w
                for w in seg.lower().replace("-", " ").split()
                if len(w) >= 4 and w not in _STOPWORDS
            }
            for seg in tail_segs
        ]
        for i in range(len(seg_stems)):
            for j in range(i + 1, len(seg_stems)):
                shared = sorted(seg_stems[i] & seg_stems[j])
                if len(shared) >= 2 or tail_segs[i].lower() == tail_segs[j].lower():
                    pairwise_overlaps.append(f"seg{i + 2}_seg{j + 2}:{','.join(shared or ['duplicate'])}")
    if pairwise_overlaps:
        clarity = dict(clarity)
        clarity["semantic_overlap_issues"] = list(clarity.get("semantic_overlap_issues") or []) + pairwise_overlaps
        clarity["pass"] = False
    clarity_ok = bool(clarity.get("pass"))
    grounding_ok, grounding_obs, grounding_failure = evaluate_grounding_fn(
        headline_line=hl,
        parsed_output=parsed_output or {},
        claim_ledger=claim_ledger,
        proof_pool_metadata=proof_pool_metadata,
        allowed_fact_ids=allowed_fact_ids,
        fallback_facts=fallback_facts,
    )
    dict_rows = [r for r in (claim_ledger or []) if isinstance(r, dict)]
    ledger_rows_ok = bool(dict_rows) and all(
        bool(str(r.get("claim_text") or "").strip())
        and str(r.get("claim_text") or "").strip() != hl
        and any(str(fid) in allowed_fact_ids for fid in (r.get("source_fact_ids") or []))
        for r in dict_rows
    )
    from apps_rg.runtime.validators.headline_positioning_x2 import (
        governance_signal_families_matched,
        headline_positioning_consumption_active,
        platform_or_runtime_signal_families_matched,
    )
    from apps_rg.runtime.validators.headline_x2 import headline_executive_abstraction_report

    abs_report = headline_executive_abstraction_report(hl) if pipe_ok else {}
    missing_abs = list(abs_report.get("segments_missing_executive_abstraction") or [])
    standalone_vendor = list(abs_report.get("standalone_vendor_architecture_segments") or [])
    vendor_no_abs = list(abs_report.get("vendor_terms_without_executive_abstraction") or [])
    issues: list[str] = []
    if not pipe_ok:
        issues.append("invalid_pipe_segment_count")
    if not prefix_ok:
        issues.append("invalid_executive_prefix")
    if not wc_ok:
        issues.append(f"word_count_out_of_range:{wc}")
    if not chars_ok:
        issues.append(f"character_count_over_max:{len(hl)}")
    if not clarity_ok:
        for op in clarity.get("opaque_segments") or []:
            issues.append(f"opaque_segment:{op}")
        for ov in clarity.get("semantic_overlap_issues") or []:
            issues.append(f"segment_overlap:{ov}")
        if not (clarity.get("opaque_segments") or clarity.get("semantic_overlap_issues")):
            issues.append("clarity_gate_failed")
    for seg_m in missing_abs:
        issues.append(f"missing_executive_abstraction:{seg_m}")
    for seg_v in standalone_vendor:
        issues.append(f"standalone_vendor_architecture:{seg_v}")
    for seg_v2 in vendor_no_abs:
        issues.append(f"vendor_without_abstraction:{seg_v2}")
    if pipe_ok and headline_positioning_consumption_active(proof_pool_metadata):
        if not platform_or_runtime_signal_families_matched(hl):
            issues.append("missing_platform_or_runtime_signal_in_segments_2_to_4")
        if not governance_signal_families_matched(hl):
            issues.append("missing_governance_or_regulated_signal_in_segments_2_to_4")
    if not ledger_rows_ok:
        issues.append("claim_ledger_ungrounded_or_malformed")
    if not grounding_ok:
        issues.append(f"literal_grounding_failed:{grounding_failure or 'ungrounded_segment'}")
    if pipe_ok and rewrite_evidence is not None:
        issues.extend(_headline_rewrite_binding_issues(hl, claim_ledger, rewrite_evidence))
    return {
        "pass": not issues,
        "headline_line": hl,
        "word_count": wc,
        "word_count_in_range": wc_ok,
        "valid_prefix": prefix_ok,
        "pipe_count_valid": pipe_ok,
        "clarity_report": clarity,
        "grounding_ok": bool(grounding_ok),
        "grounding_failure": str(grounding_failure or ""),
        "grounding_observation": grounding_obs,
        "ledger_rows_grounded": ledger_rows_ok,
        "issues": issues,
    }


def execute_headline_judges_with_final_display_gate(
    *,
    headline_line: str,
    parsed: dict[str, Any] | None,
    parsed_for_x2: dict[str, Any],
    claim_ledger: list[dict[str, Any]],
    canon_doc: dict[str, Any],
    coverage: dict[str, Any],
    allowed_fact_ids: set[str],
    proof_pool_metadata: dict[str, Any] | None,
    runtime_payload: dict[str, Any],
    judge_keys: list[str],
    companion_context: str,
    judge_mode: str,
    judge_allowed_mock: bool,
    artifact_dir: Path,
    allowed_fact_packet: Any,
    target_title: str,
    target_company: str,
    word_min: int,
    word_max: int,
    word_count_fn: Any,
    has_valid_prefix_fn: Any,
    clarity_report_fn: Any,
    evaluate_grounding_fn: Any,
    coerce_segment_ledger_fn: Any,
    recite_bundle_fn: Any,
    repair_grounding_fn: Any,
    normalize_ledger_fn: Any,
    build_canon_fn: Any,
    build_coverage_fn: Any,
    run_judges_fn: Any,
    write_json_fn: Any,
) -> tuple[str, list[dict[str, Any]], dict[str, Any], dict[str, Any], list[dict[str, Any]]]:
    from apps_rg.runtime.judges.executive_summary_x1d import JudgeOutput
    from apps_rg.runtime.judges.headline_x1d import JUDGE_RUBRIC_VERSION
    from apps_rg.runtime.judges.x1d_panel_harness import extract_x1d_diagnostic
    from apps_rg.runtime.sections.ExecutiveVoiceRepairAgent import (
        repair_section_with_executive_voice_agent,
    )

    sfp = runtime_payload.get("selected_fact_plan")
    fallback_facts = sfp.get("facts") if isinstance(sfp, dict) else None
    pre_gate = evaluate_final_headline_pre_judge_contract(
        headline_line=headline_line,
        parsed_output=parsed,
        claim_ledger=claim_ledger,
        allowed_fact_ids=allowed_fact_ids,
        proof_pool_metadata=proof_pool_metadata,
        fallback_facts=fallback_facts,
        word_min=word_min,
        word_max=word_max,
        word_count_fn=word_count_fn,
        has_valid_prefix_fn=has_valid_prefix_fn,
        clarity_report_fn=clarity_report_fn,
        evaluate_grounding_fn=evaluate_grounding_fn,
    )
    write_json_fn(artifact_dir / "headline_final_display_pre_judge_gate.json", pre_gate)

    if not pre_gate["pass"]:
        blocked = [
            JudgeOutput(
                judge_id=f"x1d_{jk}_headline",
                provider_name=jk,
                provider_key=jk,
                evaluator_mode="BLOCKED_PRE_JUDGE_GATE",
                provider_status="BLOCKED_PRE_JUDGE_DETERMINISTIC_GATE",
                model_name="deterministic_pre_judge_gate",
                provider_available=False,
                provider_blocked=True,
                exact_provider_error="; ".join(pre_gate["issues"]),
                rubric_version=JUDGE_RUBRIC_VERSION,
                pass_=False,
                decisive_failure=True,
                findings=list(pre_gate["issues"]),
                fail_reasons=list(pre_gate["issues"]),
                section_id="headline",
            ).to_dict()
            for jk in (judge_keys or ["slot1_judge", "openai_chatgpt", "anthropic_claude"])
        ]
        return headline_line, claim_ledger, canon_doc, coverage, blocked

    hl_targeting_context = {
        "target_title": target_title,
        "target_company": target_company,
        # The judge and the repair writer read the same whole texts the headline writer read.
        "jd_text": str(runtime_payload.get("jd_text") or "").strip(),
        "briefing": str(runtime_payload.get("briefing") or "").strip(),
        "targeting_only": True,
    }
    x1d = [
        j.to_dict()
        for j in run_judges_fn(
            headline_line=headline_line,
            claim_ledger=claim_ledger,
            judge_keys=judge_keys,
            companion_context=companion_context,
            mode=judge_mode,
            artifact_base=artifact_dir,
            deterministic_gate_summary=pre_gate,
            allowed_fact_packet=allowed_fact_packet,
            targeting_context=hl_targeting_context,
        )
    ]
    hl_diag = extract_x1d_diagnostic(x1d, "headline")
    from apps_rg.runtime.section_repair_ledger import KIND_REGEN_LLM, record_repair

    def _not_used(reason: str, **detail: Any) -> None:
        """A repair try that did not replace the draft still leaves a record, with why."""
        pre_gate["voice_repair_rejected"] = {"reason": reason, **detail}
        write_json_fn(artifact_dir / "headline_final_display_pre_judge_gate.json", pre_gate)
        record_repair(
            artifact_dir,
            kind=KIND_REGEN_LLM,
            operation="headline_x1d_voice_repair",
            reason=reason,
            replaced_l2=False,
            detail={"section_id": "headline", **detail},
        )

    if hl_diag.get("repair_needed"):
        hl_allowed_facts = (
            list(allowed_fact_packet)
            if isinstance(allowed_fact_packet, list)
            else list((allowed_fact_packet or {}).get("facts") or fallback_facts or [])
        )
        from apps_rg.runtime.judges.judge_evidence_statements import judge_evidence_block
        from apps_rg.runtime.judges.section_role_needs_block import headline_needs_by_segment, render_writer_role_needs_block, section_role_needs
        from apps_rg.runtime.sections.headline_v2.evidence_firewall import sync_selected_fact_plan_required_ids

        hl_evidence_block = judge_evidence_block(
            allowed_fact_packet,
            role_needs_block=render_writer_role_needs_block(
                "headline", section_role_needs("headline", sfp if isinstance(sfp, dict) else None)
            ),
            citable_fact_ids=allowed_fact_ids,
        )
        from apps_rg.runtime.quality.flagged_unit_repair import (
            repair_scope,
            repair_scope_block,
            splice_headline,
            split_headline,
            text_units,
        )

        # Only the segments a failing judge flagged may change; every try starts from the judged headline.
        hl_units = text_units(headline_line, split_headline, claim_ledger)
        hl_scope = repair_scope(
            hl_units, x1d, role_needs=headline_needs_by_segment(section_role_needs("headline", sfp if isinstance(sfp, dict) else None))
        )
        # Each allocated fact stays cited somewhere; one no fixed segment cites rests on the segments that change.
        allocated = {str(a["claim_unit_id"]): str(a["root_id"]) for a in extract_all_headline_graph_allocations(parsed, runtime_payload)}
        fixed_ids = {fid for u in hl_units if u.unit_id not in hl_scope.open_ids for fid in u.fact_ids}
        must_stay_cited = sorted({root for root in allocated.values() if root in allowed_fact_ids} - fixed_ids)
        hl_diag = {
            **hl_diag,
            "must_stay_cited_fact_ids": must_stay_cited,
            "repair_scope_block": repair_scope_block(hl_scope, hl_units, unit_noun="segment"),
            "citable_fact_ids": sorted(allowed_fact_ids),
        }
        pre_gate["voice_repair_scope"] = hl_scope.to_receipt()
        cur_diag = dict(hl_diag)
        if not hl_scope.open_ids:
            _not_used("no judge verdict names a part of the headline to repair")
        for _hl_rep_attempt in range(2 if hl_scope.open_ids else 0):
            repaired_data, hl_repair_receipt = repair_section_with_executive_voice_agent(
                section_id="headline",
                candidate_data={"headline_line": headline_line, "claim_ledger": claim_ledger},
                diagnostic=cur_diag,
                allowed_facts=hl_allowed_facts,
                targeting_context=hl_targeting_context,
                mock_mode=judge_allowed_mock,
                artifact_dir=artifact_dir,
                evidence_block=hl_evidence_block,
            )
            cand_hl, cand_rows = splice_headline(
                headline_line,
                [r for r in claim_ledger if isinstance(r, dict)],
                str(repaired_data.get("headline_line") or "").strip(),
                [r for r in repaired_data.get("claim_ledger") or claim_ledger if isinstance(r, dict)],
                hl_scope.open_ids,
            )
            if not (hl_repair_receipt.repair_succeeded and cand_hl and cand_hl != headline_line):
                why = (
                    "the reply changed none of the listed segments"
                    if hl_repair_receipt.repair_succeeded
                    else str(hl_repair_receipt.notes or "the writer gave no usable reply")
                )
                _not_used(why)
                cur_diag = {
                    **hl_diag,
                    "findings": [*(hl_diag.get("findings") or []), f"Your last reply was not used: {why}"],
                }
                continue
            all_ids = [
                str(fid)
                for row in claim_ledger
                if isinstance(row, dict)
                for fid in (row.get("source_fact_ids") or [])
                if str(fid) in allowed_fact_ids
            ]
            # The rewrite's own rows, on allowed facts only; a segment it left out, or cited nothing allowed for,
            # cites the draft's facts. A declared statement stays on its row, so the checks below read what the
            # writer declared, and a pillar resting on a fact this headline may not cite is refused as that.
            reply_rows = [
                {
                    **row,
                    "source_fact_ids": [str(f) for f in row.get("source_fact_ids") or [] if str(f) in allowed_fact_ids]
                    or list(all_ids),
                }
                for row in cand_rows
            ]
            citation_issues = [
                f"{row.get('claim_text')!r} rests on {fact}, a fact this headline may not cite; use a statement of a "
                "citable fact"
                for row in cand_rows
                if (fact := str(row.get("statement_id") or "").partition("#")[0]) and fact not in allowed_fact_ids
            ]
            cand_ledger = coerce_segment_ledger_fn(cand_hl, all_ids, reply_rows)
            # A replaced headline carries the repair's own self_check; the draft's described different text.
            cand_self_check = repaired_data.get("self_check") if isinstance(repaired_data.get("self_check"), dict) else None
            cand_parsed = {
                **(parsed or {}),
                "headline_line": cand_hl,
                "claim_ledger": cand_ledger,
                "self_check": cand_self_check,
            }
            if isinstance(sfp, dict):
                sync_selected_fact_plan_required_ids(cand_parsed, runtime_payload, allowed_fact_ids)
            bundles = proof_pool_metadata.get("headline_positioning_bundles") if isinstance(proof_pool_metadata, dict) else None
            if isinstance(bundles, list) and cand_ledger:
                recited, b_rec = recite_bundle_fn(
                    headline_line=cand_hl,
                    claim_ledger=cand_ledger,
                    positioning_bundles=bundles,
                    allowed_fact_ids=allowed_fact_ids,
                )
                if b_rec.get("any_changed"):
                    cand_ledger = recited
                    cand_parsed["claim_ledger"] = cand_ledger
            if cand_ledger:
                rep_led, g_rec = repair_grounding_fn(
                    headline_line=cand_hl,
                    parsed_output=cand_parsed,
                    claim_ledger=cand_ledger,
                )
                if g_rec.get("any_changed"):
                    cand_ledger = rep_led
                    cand_parsed["claim_ledger"] = cand_ledger
            if isinstance(sfp, dict):
                sync_selected_fact_plan_required_ids(cand_parsed, runtime_payload, allowed_fact_ids)
            rep_gate = evaluate_final_headline_pre_judge_contract(
                headline_line=cand_hl,
                parsed_output=cand_parsed,
                claim_ledger=cand_ledger,
                allowed_fact_ids=allowed_fact_ids,
                proof_pool_metadata=proof_pool_metadata,
                fallback_facts=fallback_facts,
                word_min=word_min,
                word_max=word_max,
                word_count_fn=word_count_fn,
                has_valid_prefix_fn=has_valid_prefix_fn,
                clarity_report_fn=clarity_report_fn,
                evaluate_grounding_fn=evaluate_grounding_fn,
                rewrite_evidence={"allowed_fact_packet": allowed_fact_packet, "selected_fact_plan": sfp},
            )
            if citation_issues:
                rep_gate["issues"] = [*citation_issues, *rep_gate["issues"]]
                rep_gate["pass"] = False
            if rep_gate["pass"]:
                hl_packet_path = artifact_dir / "headline_judge_packet.json"
                hl_packet_snap = hl_packet_path.read_bytes() if hl_packet_path.is_file() else None
                cand_x1d = [
                    j.to_dict()
                    for j in run_judges_fn(
                        headline_line=cand_hl,
                        claim_ledger=cand_ledger,
                        judge_keys=judge_keys,
                        companion_context=companion_context,
                        mode=judge_mode,
                        artifact_base=artifact_dir,
                        deterministic_gate_summary=rep_gate,
                        allowed_fact_packet=allowed_fact_packet,
                        targeting_context=hl_targeting_context,
                    )
                ]
                old_rank = (
                    sum(1 for j in x1d if j.get("pass")),
                    min((float(j.get("score") or 0.0) for j in x1d), default=0.0),
                )
                new_rank = (
                    sum(1 for j in cand_x1d if j.get("pass")),
                    min((float(j.get("score") or 0.0) for j in cand_x1d), default=0.0),
                )
                if new_rank > old_rank:
                    headline_line = cand_hl
                    claim_ledger = cand_ledger
                    if isinstance(parsed, dict):
                        parsed["headline_line"] = headline_line
                        parsed["claim_ledger"] = claim_ledger
                        parsed["self_check"] = cand_self_check
                    parsed_for_x2["self_check"] = cand_self_check
                    # The facts the accepted headline cites, not the ones the replaced draft cited.
                    if isinstance(cand_parsed.get("selected_fact_plan"), dict):
                        parsed_for_x2["selected_fact_plan"] = cand_parsed["selected_fact_plan"]
                        if isinstance(parsed, dict):
                            parsed["selected_fact_plan"] = cand_parsed["selected_fact_plan"]
                    norm_rows = normalize_ledger_fn(claim_ledger)
                    canon_doc = build_canon_fn(norm_rows, parse_status="OK", invalid_reason=None)
                    coverage = build_coverage_fn(headline_line, claim_ledger, allowed_fact_ids)
                    parsed_for_x2["headline_line"] = headline_line
                    parsed_for_x2["claim_ledger"] = claim_ledger
                    parsed_for_x2["text_claim_coverage"] = coverage
                    write_json_fn(artifact_dir / "canonical_claim_ledger_v2.json", canon_doc)
                    write_json_fn(artifact_dir / "text_claim_coverage.json", coverage)
                    record_repair(
                        artifact_dir,
                        kind=KIND_REGEN_LLM,
                        operation="headline_x1d_voice_repair",
                        reason="x1d_judge_feedback",
                        replaced_l2=True,
                    )
                    rep_gate["voice_repair_accepted"] = True
                    rep_gate["old_rank"] = list(old_rank)
                    rep_gate["new_rank"] = list(new_rank)
                    write_json_fn(artifact_dir / "headline_final_display_pre_judge_gate.json", rep_gate)
                    x1d = cand_x1d
                else:
                    if hl_packet_snap is not None:
                        hl_packet_path.write_bytes(hl_packet_snap)
                    _not_used(
                        "rejudge_not_improved",
                        candidate_headline=cand_hl,
                        old_rank=list(old_rank),
                        new_rank=list(new_rank),
                    )
                break
            dropped = [
                f"no segment cites {root} any more; word one changed segment from it and cite it there"
                for unit_id, root in sorted(allocated.items())
                if any("orphan_allocation_claim_units:" in str(i) and unit_id in str(i) for i in rep_gate["issues"])
            ]
            rep_gate["issues"] = [*rep_gate["issues"], *dict.fromkeys(dropped)]
            _not_used(
                "refused before judging",
                candidate_headline=cand_hl,
                issues=list(rep_gate["issues"]),
                reply_claim_rows=[dict(r) for r in cand_rows],
            )
            if _hl_rep_attempt == 0:
                cur_diag = {
                    **hl_diag,
                    "findings": list(hl_diag.get("findings") or [])
                    + [f"Deterministic headline check failed on '{cand_hl}': {iss}" for iss in rep_gate["issues"]],
                }
    return headline_line, claim_ledger, canon_doc, coverage, x1d


def invoke_role_episode_gateway_with_usage_scope(
    *,
    artifact_dir: Path,
    run_id: str,
    sid: str,
    provider: str,
    gateway_fn: Any,
    compiled_obj: Any,
    max_output_tokens: int,
    temperature: float,
) -> Any:
    from apps_model_telemetry.external_model_usage import external_model_usage_scope

    with external_model_usage_scope(
        artifact_dir=artifact_dir,
        run_id=run_id,
        stage="L2.section_generation",
        section_id=sid,
        trace_id=run_id,
        app_id="apps_rg",
    ):
        return gateway_fn(sid, provider).generate(
            provider,
            compiled_obj,
            token_budget=max_output_tokens,
            temperature=temperature,
        )


def extract_all_headline_graph_allocations(
    parsed: dict[str, Any] | None,
    runtime_payload: dict[str, Any],
) -> list[dict[str, Any]]:
    """Return all mandatory whole-resume allocation rows assigned to headline."""
    plan = (
        parsed.get("selected_fact_plan")
        if isinstance(parsed, dict) and isinstance(parsed.get("selected_fact_plan"), dict)
        else runtime_payload.get("selected_fact_plan")
    )
    if not isinstance(plan, dict):
        return []
    out: list[dict[str, Any]] = []
    for row in plan.get("allocation_assignments") or []:
        if not isinstance(row, dict) or str(row.get("section_id") or "") != "headline":
            continue
        out.append(
            {
                "claim_unit_id": str(row.get("claim_unit_id") or ""),
                "root_id": str(row.get("root_id") or ""),
                "skill_id": str(row.get("skill_id") or ""),
                "root_claim_text": str(row.get("root_claim_text") or ""),
            }
        )
    return out


def compact_overlong_headline_and_ledger(
    headline_line: str,
    parsed_out: dict[str, Any],
    *,
    clarity_report_fn: Any,
) -> str:
    """Deterministically compact >=14-word 4-segment headlines into the 10..13 word window."""
    from apps_rg.runtime.claim_ledger.headline_claim_ledger import _headline_positioning_segments
    from apps_rg.runtime.sections.section_product_shape_ssot import (
        HEADLINE_MAX_CHARS,
        HEADLINE_WORD_MAX,
        HEADLINE_WORD_MIN,
    )
    from apps_rg.runtime.validators.headline_positioning_x2 import (
        POSITIONING_FAMILY_FLOOR,
        governance_signal_families_matched,
        positioning_families_matched,
    )
    from apps_rg.runtime.validators.headline_x2 import (
        has_valid_headline_prefix,
        headline_executive_abstraction_report,
        headline_word_count,
    )

    hl = str(headline_line or "").strip()
    wc = headline_word_count(hl)
    if wc <= HEADLINE_WORD_MAX or not has_valid_headline_prefix(hl) or hl.count(" | ") != 3:
        return hl
    segments = _headline_positioning_segments(hl)
    if segments is None or len(segments) != 3:
        return hl

    prefix = hl.split(" | ")[0].strip()
    had_gov = bool(governance_signal_families_matched(hl))
    had_spec = len(positioning_families_matched(hl)) >= POSITIONING_FAMILY_FLOOR
    opaque0 = set((clarity_report_fn(hl) or {}).get("opaque_segments") or [])
    new_segs = list(segments)
    modified = False
    ordered_indices = [i for i, s in enumerate(new_segs) if s in opaque0] + [
        i for i, s in enumerate(new_segs) if s not in opaque0
    ]
    for idx in ordered_indices:
        cur_line = f"{prefix} | {' | '.join(new_segs)}"
        cur_wc = headline_word_count(cur_line)
        cur_opaque = set((clarity_report_fn(cur_line) or {}).get("opaque_segments") or [])
        if cur_wc <= HEADLINE_WORD_MAX and len(cur_line) <= HEADLINE_MAX_CHARS and new_segs[idx] not in cur_opaque:
            continue
        words = new_segs[idx].split()
        if len(words) < 4:
            continue
        from apps_rg.runtime.sections.headline_v2 import candidate_3word_subsequences

        for candidate_seg in candidate_3word_subsequences(new_segs[idx]):
            trial_segs = list(new_segs)
            trial_segs[idx] = candidate_seg
            trial_line = f"{prefix} | {' | '.join(trial_segs)}"
            if headline_word_count(trial_line) < HEADLINE_WORD_MIN:
                continue
            if headline_executive_abstraction_report(trial_line).get("segments_missing_executive_abstraction"):
                continue
            if had_gov and not governance_signal_families_matched(trial_line):
                continue
            if had_spec and len(positioning_families_matched(trial_line)) < POSITIONING_FAMILY_FLOOR:
                continue
            trial_opaque = set((clarity_report_fn(trial_line) or {}).get("opaque_segments") or [])
            if candidate_seg in trial_opaque:
                continue
            new_segs = trial_segs
            modified = True
            break

    if not modified:
        return hl
    final_line = f"{prefix} | {' | '.join(new_segs)}"
    if not (HEADLINE_WORD_MIN <= headline_word_count(final_line) <= HEADLINE_WORD_MAX):
        return hl
    remap_trimmed_headline_claim_ledger(parsed_out, segments, new_segs)
    change_log = parsed_out.setdefault("change_log", [])
    if isinstance(change_log, list):
        change_log.append(
            {
                "operation": "headline_word_count_deterministic_compact",
                "reason": f"word_count={wc} above {HEADLINE_WORD_MAX}",
                "from": hl,
                "to": final_line,
            }
        )
    return final_line

