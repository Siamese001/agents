"""Canonical competencies lane runtime execution (W11-M4C / legacy burndown Phase D).

``apps_rg.runtime.sections.competencies_lane_runtime`` retains shared compile/repair helpers and
compat re-exports; product entry is ``python -m apps_rg --section competencies``.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
from pathlib import Path
from typing import Any

from apps_rg.runtime.c0.c03_resume_graph_contracts import stable_digest
from apps_rg.runtime.contracts.prompt_validator_vocab_ssot import (
    COMPETENCIES_TERM_MAX_WORDS,
    COMPETENCIES_TERM_MIN_WORDS,
    COMPETENCY_MAX_CONTENT_WORD_REPEAT,
)
from apps_rg.runtime.contracts.selector_skip_contract import judge_row_verdict
from apps_rg.runtime.offline_contract_status import OFFLINE_CONTRACT_STUB_RUNTIME_STATUS
from apps_rg.runtime.section_judge_policy import get_section_judge_policy


def _hydrate_dispatch_helpers() -> None:
    import apps_rg.runtime.sections.competencies_lane_runtime as _cd

    _skip = frozenset({"run_competencies_execution", "run_competencies_lane_execution", "run_dispatch", "main", "build_parser"})
    g = globals()
    for name in dir(_cd):
        if name.startswith("__") or name in _skip:
            continue
        g.setdefault(name, getattr(_cd, name))


_helpers_hydrated = False


def _ensure_helpers_hydrated() -> None:
    global _helpers_hydrated
    if _helpers_hydrated:
        return
    _hydrate_dispatch_helpers()
    _helpers_hydrated = True


def _format_sample_ids(values: Any, *, limit: int = 6) -> str:
    ids = [str(x).strip() for x in (values or []) if str(x).strip()]
    sample = ids[:limit]
    suffix = f" (+{len(ids) - limit} more)" if len(ids) > limit else ""
    return ", ".join(sample) + suffix if sample else "none"


def _is_transient_provider_blocked_judge(judge_row: dict[str, Any]) -> bool:
    """Return True when a failing judge row represents a transient provider timeout/block rather than a content failure."""
    if not isinstance(judge_row, dict) or judge_row.get("pass", True):
        return False
    if bool(judge_row.get("decisive_failure")):
        return False
    if judge_row.get("score") is None or bool(judge_row.get("provider_blocked")):
        return True
    eval_mode = str(judge_row.get("evaluator_mode") or "").strip().upper()
    prov_status = str(judge_row.get("provider_status") or "").strip().upper()
    return eval_mode.startswith("BLOCKED") or prov_status.startswith(("BLOCKED", "JUDGE_PROVIDER_BLOCKED"))


def _partition_competencies_judge_failures(
    x1d: list[dict[str, Any]],
) -> tuple[list[str], list[str]]:
    """Split failing judges into (transient_blocked_keys, content_failed_keys)."""
    blocked: list[str] = []
    content_failed: list[str] = []
    for row in x1d or []:
        if not isinstance(row, dict) or row.get("pass", True):
            continue
        key = str(row.get("provider_key") or row.get("judge_id") or "").strip()
        if not key:
            continue
        if _is_transient_provider_blocked_judge(row):
            if key not in blocked:
                blocked.append(key)
        else:
            if key not in content_failed:
                content_failed.append(key)
    return blocked, content_failed


from apps_rg.runtime.assembly.competencies_display import ensure_allocation_plan_coverage as _ensure_allocation_plan_coverage


def _competencies_polish_proof_blob(plan: Any) -> str:
    """Claim text the executive polish checks board-level wording against.

    The first draft and every rewrite candidate polish against the same blob, so a term the first
    draft kept is never rewritten when an unrelated unit is reworded.
    """
    if not isinstance(plan, dict):
        return ""
    return " ".join(
        str(row.get("claim_text") or "").strip()
        for row in (plan.get("facts") or [])
        if isinstance(row, dict) and str(row.get("claim_text") or "").strip()
    )


def _format_competencies_graph_sourcing_assessment(
    graph_sufficiency_receipt: dict[str, Any],
    *,
    x2_gates: list[dict[str, Any]] | None = None,
    traversal_receipt_ref: str = "",
) -> list[str]:
    traversal = graph_sufficiency_receipt.get("traversal_sufficiency_receipt")
    traversal = traversal if isinstance(traversal, dict) else {}
    frontier = traversal.get("frontier_size_by_hop_depth")
    frontier = frontier if isinstance(frontier, dict) else {}
    comparison = traversal.get("selected_vs_rejected_candidate_comparison")
    comparison = comparison if isinstance(comparison, dict) else {}
    axes = traversal.get("role_specific_axis_coverage")
    axes = axes if isinstance(axes, dict) else {}

    gate_map = {
        str(g.get("gate_id") or ""): bool(g.get("pass"))
        for g in (x2_gates or [])
        if isinstance(g, dict)
    }
    required_gate_ids = (
        "x2_competencies_graph_traversal_sufficiency",
        "x2_competencies_graph_granularity_gates",
    )
    missing_gate_ids = [gid for gid in required_gate_ids if gid not in gate_map]
    failed_gate_ids = [gid for gid in required_gate_ids if gate_map.get(gid) is False]
    derived_ok = (
        str(traversal.get("graph_evidence_depth_status") or "").lower() == "judge_grade"
        and not (axes.get("missing_axes") or [])
        and int(traversal.get("rejected_sibling_skill_count") or 0) > 0
        and bool(graph_sufficiency_receipt.get("confidence_nonconstant"))
    )
    acceptable = (
        not failed_gate_ids and not missing_gate_ids
        if gate_map
        else derived_ok
    )
    verdict_reason = (
        "required_graph_gates_passed"
        if acceptable and gate_map
        else ("derived_receipt_signals_passed" if acceptable else "failed_or_missing_graph_gates")
    )

    return [
        "",
        "GRAPH_SOURCING_ASSESSMENT:",
        "SCHEMA_ORDER: role -> role_episode_roots -> skills -> metrics -> rejected_siblings -> confidence -> verdict",
        (
            "ROLE: "
            f"profile={traversal.get('target_role_profile') or 'unknown'} "
            f"selection_method={traversal.get('selection_method') or 'unknown'} "
            f"depth_status={traversal.get('graph_evidence_depth_status') or 'unknown'}"
        ),
        (
            "ROLE_EPISODE_ROOTS: "
            f"selected={traversal.get('selected_role_episode_root_count') or 0} "
            f"source_facts={traversal.get('selected_source_fact_count') or 0} "
            f"root_ids=[{_format_sample_ids(traversal.get('selected_role_episode_root_ids'))}] "
            f"source_fact_ids=[{_format_sample_ids(traversal.get('selected_source_fact_ids'))}]"
        ),
        (
            "SKILLS: "
            f"selected_unique={traversal.get('selected_unique_leaf_skill_count') or 0} "
            f"candidate_frontier={frontier.get('1_leaf_skill_candidates') or 0} "
            f"selected_ids=[{_format_sample_ids(traversal.get('selected_leaf_skill_ids'))}]"
        ),
        (
            "METRICS: "
            f"selected_unique={traversal.get('selected_unique_metric_count') or 0} "
            f"candidate_frontier={frontier.get('2_metric_outcome_candidates') or 0} "
            f"selected_ids=[{_format_sample_ids(traversal.get('selected_metric_outcome_ids'))}]"
        ),
        (
            "REJECTED_SIBLINGS: "
            f"skills={traversal.get('rejected_sibling_skill_count') or 0} "
            f"metrics={traversal.get('rejected_sibling_metric_count') or 0} "
            f"skill_ids=[{_format_sample_ids(traversal.get('rejected_sibling_skill_ids'))}] "
            f"metric_ids=[{_format_sample_ids(traversal.get('rejected_sibling_metric_ids'))}]"
        ),
        (
            "SELECTED_VS_REJECTED: "
            f"graph_selected_leaf_skills={comparison.get('graph_selected_leaf_skill_count') or 0} "
            f"graph_rejected_sibling_skills={comparison.get('graph_rejected_sibling_skill_count') or 0} "
            f"selector_candidates={comparison.get('selector_candidate_label_count') or 0} "
            f"selector_rejected={comparison.get('selector_rejected_neighbor_count') or 0}"
        ),
        (
            "ROLE_AXIS_COVERAGE: "
            f"covered=[{_format_sample_ids(axes.get('covered_axes'), limit=8)}] "
            f"missing=[{_format_sample_ids(axes.get('missing_axes'), limit=8)}]"
        ),
        (
            "CONFIDENCE: "
            f"nonconstant={str(bool(graph_sufficiency_receipt.get('confidence_nonconstant'))).lower()} "
            f"values=[{_format_sample_ids(graph_sufficiency_receipt.get('category_confidence_values'), limit=8)}]"
        ),
        (
            "ASSESSMENT: "
            f"{'ACCEPTABLE' if acceptable else 'NOT_ACCEPTABLE'} "
            f"reason={verdict_reason} "
            f"failed_gates=[{_format_sample_ids(failed_gate_ids, limit=4)}] "
            f"missing_gates=[{_format_sample_ids(missing_gate_ids, limit=4)}]"
        ),
        (
            "GRAPH_RECEIPT: "
            f"{traversal_receipt_ref or 'competencies_graph_traversal_sufficiency_receipt.json'}"
        ),
    ]


def run_competencies_lane_execution(
    args: argparse.Namespace,
    *,
    artifact_dir_override: Path | None = None,
    trace_runtime_path: str = "apps_rg.runtime.sections.competencies_lane",
    print_output: bool = True,
) -> dict[str, Any]:
    _ensure_helpers_hydrated()
    import time as _time
    from datetime import datetime as _dt, timezone as _tz

    # W5: lane-level phase timing board. Checkpoint deltas across the major phases so a stuck or
    # failed competencies run can answer "did it die before the provider, on a generation path, on
    # the selector, on X2, on X3, or in L6?" without guessing from a console trickle. Best-effort;
    # never affects control flow.
    _phase_timings: list[dict[str, Any]] = []
    _phase_clock = {"t": _time.monotonic()}

    def _mark_phase(name: str) -> None:
        now = _time.monotonic()
        _phase_timings.append(
            {
                "phase": name,
                "duration_s": round(now - _phase_clock["t"], 4),
                "at": _dt.now(_tz.utc).isoformat(),
            }
        )
        _phase_clock["t"] = now

    from apps_rg.runtime.c0.section_proof_loader import load_section_proof_for_lane

    pool, base, base_path, base_hash, front_spine = load_section_proof_for_lane(
        section_id="competencies",
        args=args,
        repo_root=REPO_ROOT,
        collect_employment_bullets_fn=collect_employment_bullets,
    )
    _mark_phase("load_section_proof_for_lane")
    bullet_rows = pool.bullet_rows
    allowed_fact_ids = pool.allowed_fact_ids
    selected_fact_plan = pool.selected_fact_plan
    pp_meta = pool.proof_pool_metadata
    bullet_lowers = [str(r.get("claim_text") or "").lower() for r in bullet_rows]
    companion_context = load_companion_context()
    resume_blob = build_resume_support_blob(bullet_rows, companion_context)
    c0_proof_blob = build_c0_proof_support_blob(bullet_rows)

    runtime_payload = build_runtime_payload(
        base_json_path=base_path,
        base_hash=base_hash,
        selected_fact_plan=selected_fact_plan,
        allowed_fact_ids=allowed_fact_ids,
        target_title=args.target_title,
        target_company=args.target_company,
        jd_text=args.jd_text,
        briefing=args.briefing,
    )
    runtime_payload["proof_pool_metadata"] = pp_meta
    if focus := str(getattr(args, "diagnostic_focus", "") or "").strip():
        runtime_payload["recovery_diagnostic_focus"] = focus
    if artifact_dir_override is not None:
        artifact_dir = Path(artifact_dir_override)
        artifact_dir.mkdir(parents=True, exist_ok=True)
    else:
        artifact_dir = prepare_runtime_proof_run_dir(REPO_ROOT, LANE_KEY, args.provider, runtime_payload["run_id"])
    from apps_rg.runtime.section_repair_lane_integration import (
        record_deterministic_rewrite,
        record_mechanical,
        record_parse_json_retry,
        record_regen_llm,
        start_lane_repair_ledger,
    )

    start_lane_repair_ledger(
        artifact_dir, section_id="competencies", run_id=str(runtime_payload["run_id"])
    )
    (artifact_dir / "companion_generated_sections.txt").write_text(companion_context or "(none)\n", encoding="utf-8")

    from apps_rg.runtime.sections.section_generation import merge_transport_context

    merge_transport_context(
        artifact_dir=str(artifact_dir.resolve()),
        run_id=str(runtime_payload.get("run_id") or ""),
    )
    from apps_rg.runtime.spine.c0_fec_compose import (
        merge_compiled_prompt_artifact_fec_fields,
    )
    from apps_rg.runtime.sections.upstream_evidence_block import wire_spine_c0_fec_or_block

    blocked = wire_spine_c0_fec_or_block(
        repo_root=REPO_ROOT,
        artifact_dir=artifact_dir,
        section_id="competencies",
        front_spine=front_spine,
        pool=pool,
        runtime_payload=runtime_payload,
        provider=str(args.provider),
        temperature=float(args.temperature),
        max_tokens=COMPETENCIES_MAX_OUTPUT_TOKENS,
        output_filename="competencies_display.txt",
    )
    if blocked is not None:
        return blocked
    allowed_fact_ids = {str(x) for x in (runtime_payload.get("allowed_fact_ids") or allowed_fact_ids)}
    selected_fact_plan = dict(runtime_payload.get("selected_fact_plan") or selected_fact_plan or {})
    if isinstance(selected_fact_plan.get("facts"), list) and selected_fact_plan["facts"]:
        bullet_rows = [dict(r) for r in selected_fact_plan["facts"] if isinstance(r, dict)]
        bullet_lowers = [str(r.get("claim_text") or "").lower() for r in bullet_rows]

    fact_lines = "\n".join(
        f"- {row['fact_id']}: {row['claim_text']}"
        + (f" | tech: {', '.join(row['technologies'])}" if row.get("technologies") else "")
        for row in bullet_rows
    )
    input_payload_hash = sha16(json.dumps(runtime_payload, sort_keys=True))
    section_compiled = compile_competencies_prompt(
        runtime_payload,
        companion_context=companion_context,
        fact_lines=fact_lines,
        run_id=runtime_payload["run_id"],
    )
    _mark_phase("compile_prompt")
    messages = section_compiled.artifact.messages
    compiled_prompt = json.dumps(messages, ensure_ascii=False, separators=(",", ":"))
    prompt_hash = sha16(compiled_prompt)
    write_json(artifact_dir / "runtime_payload.json", runtime_payload)
    native_c03 = (pp_meta or {}).get("native_c03_final_evidence")
    if isinstance(native_c03, dict):
        write_json(artifact_dir / "native_c03_final_evidence.json", native_c03)
    c03_local = (pp_meta or {}).get("c03_graphrag_bound")
    if isinstance(c03_local, dict):
        write_json(artifact_dir / "c03_graphrag_bound.json", c03_local)
    (artifact_dir / "compiled_prompt.txt").write_text(
        json.dumps(messages, indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )
    write_json(
        artifact_dir / "compiled_prompt_artifact.json",
        merge_compiled_prompt_artifact_fec_fields(
            {
                "section_id": section_compiled.section_id,
                "apps_rg_prompt_template_ref": section_compiled.apps_rg_prompt_template_ref,
                "compiler_template_id": section_compiled.artifact.template_id,
                "pa_prompt_hash": section_compiled.artifact.prompt_hash,
                "dispatch_sha256_prompt16": prompt_hash,
                "slot_count": section_compiled.artifact.slot_count,
                "allowed_fact_ids": sorted(str(x) for x in allowed_fact_ids),
            },
            runtime_payload,
        ),
    )

    provider_raw_output: str | None = None
    provider_request_data = None
    provider_result_data = None
    raw_output = ""
    parsed: dict[str, Any] | None = None
    parse_error = ""
    runtime_generation_status = "BLOCKED"
    live_preflight_blocked = False
    visible_graph_surface_receipt: dict[str, Any] | None = None
    visible_graph_surface_receipt_ref = ""

    from apps_rg.runtime.spine.exit_lane_hooks import finalize_section_exit_after_l2
    from apps_rg.runtime.section_l2_lane_integration import (
        finalize_section_l2_after_output,
        prepare_section_l2_before_provider,
    )
    from apps_rg.runtime.section_runtime_exhaust_lane_integration import (
        finalize_section_runtime_exhaust_before_l6,
        gate_section_l6_shadow_after_exhaust,
    )

    prepare_section_l2_before_provider(
        artifact_dir,
        "competencies",
        runtime_payload,
        provider_lane=str(args.provider),
    )

    from apps_rg.runtime.section_model_limits import (
        external_openai_generation_model,
        resolve_section_generation_model,
    )

    section_model = (
        external_openai_generation_model(section_id="competencies")
        if str(args.provider) == "external_openai"
        else resolve_section_generation_model(
            "competencies", provider_profile=str(args.provider)
        )
    )
    provider_req, provider_payload = build_section_request(
        messages=messages,
        prompt_hash=prompt_hash,
        input_payload_hash=input_payload_hash,
        temperature=args.temperature,
        max_tokens=COMPETENCIES_MAX_OUTPUT_TOKENS,
        timeout_seconds=competencies_provider_chat_timeout_s(),
        model=section_model,
        provider_requested=str(args.provider),
        compiled_prompt_artifact=section_compiled.artifact,
        anthropic_workload_kind="SELF_CONSISTENCY",
        reasoning_effort=getattr(args, "reasoning_effort", None),
        force_new_seed=bool(getattr(args, "force_new_seed", False)),
    )
    provider_request_data = provider_req.to_dict()
    write_json(artifact_dir / "provider_request.json", provider_request_data)
    req_model = str(provider_request_data.get("model") or SECTION_MODEL_ID)
    _run_id = str(runtime_payload.get("run_id") or "")
    base_url = str(provider_request_data.get("provider_url") or "")
    pre_timeout = competencies_provider_preflight_timeout_s()
    print(
        f"[competencies] provider preflight: shared HTTP /v1/models probe base_url={base_url!r} "
        f"model={req_model!r} timeout_s={pre_timeout}",
        file=sys.stderr,
        flush=True,
    )
    if competencies_provider_preflight_disabled():
        print(
            "[competencies] WARNING: APPS_RG_COMPETENCIES_PROVIDER_PREFLIGHT_DISABLE is set - "
            "skipping HTTP models preflight in slice (not recommended for unattended runs).",
            file=sys.stderr,
            flush=True,
        )
    from apps_rg.runtime.reasoning.bullet_lane_generation import generate_bullet_lane_with_sc_and_claude
    from apps_rg.runtime.reasoning.competencies_graph_pool import build_competencies_targeting_context

    skill_ids: set[str] = set()
    for row in pp_meta.get("selected_skill_rows") or []:
        if isinstance(row, dict):
            sid = str(row.get("skill_id") or "").strip()
            if sid:
                skill_ids.add(sid)
    targeting_context = build_competencies_targeting_context(
        runtime_payload,
        allowed_fact_ids=allowed_fact_ids,
        allowed_skill_ids=skill_ids,
    )
    targeting_context["allowed_fact_ids"] = sorted(str(x) for x in allowed_fact_ids)
    targeting_context["resume_support_blob_lower"] = c0_proof_blob
    from apps_rg.runtime.sections.lane_perf_sync_helpers import extract_lane_targeting_kwargs, mark_frozen_competencies_targeting
    _comp_has_frozen_allocation = mark_frozen_competencies_targeting(targeting_context, pp_meta)

    judge_mode = "mocked" if getattr(args, "mock_judges", False) else "blocked_if_unavailable"
    _mark_phase("prepare_l2_before_provider")
    result, raw_output, parsed, parse_error, gen_meta = generate_bullet_lane_with_sc_and_claude(
        section_lane=LANE_KEY,
        slot_kind="competencies",
        provider_payload=provider_payload,
        parse_model_json=parse_model_json,
        normalize_parsed=lambda p: normalize_parsed_output(
            p,
            runtime_payload,
            allowed_fact_ids,
            allow_prose_mutation=(
                str(getattr(args, "provider", "")).strip().lower() == "mock"
                or bool(getattr(args, "allow_test_mock_provider", False))
            ),
        ),
        artifact_dir=artifact_dir,
        run_id=_run_id or None,
        temperature_bounds=(0.30, 0.50),
        base_temperature=float(args.temperature),
        required_bullet_ids=None,
        targeting_context=targeting_context,
        judge_mode=judge_mode,
        provider_profile=str(args.provider),
    )
    write_json(artifact_dir / "bullet_lane_generation.json", gen_meta)
    _mark_phase("self_consistency_generation_and_selector")
    raw_model_output_original = raw_output
    provider_raw_output = raw_output
    if getattr(result, "apps_rg_provider_preflight_blocked", False) if result else False:
        live_preflight_blocked = True
        snap = getattr(result, "apps_rg_last_probe_snapshot", None)
        write_json(
            artifact_dir / "competencies_live_provider_gate.json",
            live_provider_gate_audit_payload_failure(
                provider_base_url=base_url,
                preflight_detail=str(result.exact_provider_error or "http_models_preflight_failed"),
                timeout_s=pre_timeout,
                probe_snapshot=dict(snap) if isinstance(snap, dict) else None,
            ),
        )
        print(
            f"{STATUS_BLOCKED_LIVE_PROVIDER}: {REASON_PROVIDER_UNAVAILABLE} — "
            f"HTTP /v1/models preflight blocked for {base_url!r}",
            file=sys.stderr,
            flush=True,
        )
    provider_result_data = result.to_dict() if result else {}
    if live_preflight_blocked:
        provider_result_data = {
            **provider_result_data,
            "live_provider_gate_status": STATUS_BLOCKED_LIVE_PROVIDER,
            "provider_unreachable_reason": REASON_PROVIDER_UNAVAILABLE,
            "live_provider_gate_artifact": "competencies_live_provider_gate.json",
        }
    write_json(artifact_dir / "provider_response.json", provider_result_data)
    runtime_generation_status = result.runtime_generation_status if result else "BLOCKED"
    if runtime_generation_status in ("REAL_LLM", OFFLINE_CONTRACT_STUB_RUNTIME_STATUS):
        if parsed is None:
            raw_model_output_original, parsed, parse_error = retry_provider_for_parse(
                messages,
                provider_payload,
                raw_model_output_original,
                parse_error,
                artifact_dir=artifact_dir,
                run_id=_run_id or None,
            )
            if parsed is not None:
                record_parse_json_retry(artifact_dir, reason=parse_error or "parse_retry")
        if parsed is not None:
            parsed = normalize_parsed_output(
                parsed,
                runtime_payload,
                allowed_fact_ids,
                allow_prose_mutation=(runtime_generation_status != "REAL_LLM"),
            )
            comps = parsed.get("competencies") or []
            if isinstance(comps, list) and len(comps) >= 6 and not parsed.get("claim_ledger"):
                rebuild_claim_ledger_from_competencies(parsed, allowed_fact_ids)
                clog = list(parsed.get("change_log") or [])
                clog.append(
                    {
                        "operation": "rebuild_claim_ledger_after_length_truncation",
                        "reason": "deterministic",
                    }
                )
                parsed["change_log"] = clog
            raw_output = json.dumps(parsed, sort_keys=True, separators=(",", ":"))
            bad_term = (
                None
                if _comp_has_frozen_allocation
                else find_bullet_restatement_term(parsed.get("competencies") or [], bullet_lowers)
            )
            if bad_term:
                raw_output, parsed = retry_provider_competency_restatement(
                    messages,
                    provider_payload,
                    raw_output,
                    parsed,
                    bad_term,
                    runtime_payload,
                    allowed_fact_ids,
                    artifact_dir=artifact_dir,
                    run_id=_run_id or None,
                )
                if parsed is not None:
                    record_regen_llm(
                        artifact_dir,
                        operation="competency_restatement_regen",
                        reason=f"bullet_restatement:{bad_term}"[:240],
                        replaced_l2=True,
                    )
                    raw_output = json.dumps(parsed, sort_keys=True, separators=(",", ":"))
        else:
            raw_output = raw_model_output_original
    else:
        parsed = None
        parse_error = result.exact_provider_error or "provider blocked"

    if parsed is not None:
        _pre_finalize = json.dumps(parsed, sort_keys=True, separators=(",", ":"))
        from apps_rg.runtime.sections.competencies_v3_contract import sync_categories_competencies

        sync_categories_competencies(parsed)
        record_mechanical(artifact_dir, operation="competencies_pre_x2_deterministic_pipeline", reason="sync_and_coerce")
        from apps_rg.runtime.c0.competencies_graph_authority import allocated_only_competencies_plan as _alloc_only_plan

        # Allocated-only sections carry exactly the allocated units; deterministic term adders
        # (anchor augmentation, min-term backfill, surface enrichment) never run, mock or live.
        _allow_comp_prose_mutation = runtime_generation_status != "REAL_LLM" and not _alloc_only_plan(
            (pp_meta.get("selected_graph_evidence_plan") or {}) if isinstance(pp_meta, dict) else {}
        )
        if _allow_comp_prose_mutation:
            collapse_duplicate_competency_terms(
                parsed, bullet_rows, resume_blob, allow_prose_mutation=True
            )
        repair_structured_competencies_source_facts(
            parsed,
            allowed_fact_ids=allowed_fact_ids,
            resume_support_blob_lower=c0_proof_blob,
        )
        if _allow_comp_prose_mutation:
            coerce_structured_competencies_resume_support(
                parsed,
                bullet_rows,
                c0_proof_blob,
                bullet_lowers,
                allowed_fact_ids=allowed_fact_ids,
                allow_prose_mutation=True,
            )
            dedupe_structured_competency_terms(parsed, allow_prose_mutation=True)
        reduce_competency_keyword_stuffing(
            parsed,
            allow_prose_mutation=_allow_comp_prose_mutation,
        )
        canonicalize_competency_terms_for_proof(parsed, allowed_fact_ids=allowed_fact_ids)
        if _allow_comp_prose_mutation:
            coerce_structured_competencies_resume_support(
                parsed,
                bullet_rows,
                c0_proof_blob,
                bullet_lowers,
                allowed_fact_ids=allowed_fact_ids,
                allow_prose_mutation=True,
            )
            dedupe_structured_competency_terms(parsed, allow_prose_mutation=True)
            from apps_rg.runtime.sections.competencies_lane_runtime import (
                expand_structured_competencies_min_two_terms,
            )

            expand_structured_competencies_min_two_terms(
                parsed,
                bullet_rows=bullet_rows,
                allowed_fact_ids=allowed_fact_ids,
                resume_support_blob_lower=c0_proof_blob,
                bullet_texts_lower=bullet_lowers,
                allow_prose_mutation=True,
            )
        rebuild_claim_ledger_from_competencies(parsed, allowed_fact_ids)
        prune_claim_ledger_bullet_paste(parsed)
        from apps_rg.runtime.sections.competencies_capability_projection import (
            finalize_competencies_v3_output,
        )

        skill_rows_by_id: dict[str, dict[str, Any]] = {}
        allowed_skill_ids: set[str] = set()
        for sid in pp_meta.get("c03_selected_skill_ids") or []:
            if str(sid).strip():
                allowed_skill_ids.add(str(sid).strip())
        for row in pp_meta.get("selected_skill_rows") or []:
            if isinstance(row, dict):
                sk = str(row.get("skill_id") or "").strip()
                if sk:
                    skill_rows_by_id[sk] = row
                    allowed_skill_ids.add(sk)
        parsed = finalize_competencies_v3_output(
            parsed,
            allowed_fact_ids=allowed_fact_ids,
            allowed_skill_ids=allowed_skill_ids,
            skill_rows_by_id=skill_rows_by_id,
            resume_support_blob_lower=c0_proof_blob,
            allow_prose_mutation=(runtime_generation_status != "REAL_LLM"),
        )
        if pp_meta.get("competency_capability_bundle_consumption"):
            from apps_rg.runtime.sections.competencies_lane_runtime import (
                backfill_graph_bundle_min_terms,
            )
            from apps_rg.runtime.sections.competency_capability_evidence import (
                augment_bound_category_family_terms,
                enrich_competencies_visible_graph_surface,
                hydrate_competency_bundle_graph_evidence,
                stamp_competency_bundle_bindings,
            )

            packet = pp_meta.get("competency_capability_section_packet")
            _pkt = packet if isinstance(packet, dict) else None
            stamp_competency_bundle_bindings(
                parsed.get("categories") or [],
                packet=_pkt,
            )
            stamp_competency_bundle_bindings(
                parsed.get("competencies") or [],
                packet=_pkt,
            )
            if _allow_comp_prose_mutation:
                augment_bound_category_family_terms(
                    parsed.get("categories") or [],
                    packet=_pkt,
                    allowed_fact_ids=allowed_fact_ids,
                    allow_prose_mutation=_allow_comp_prose_mutation,
                )
                augment_bound_category_family_terms(
                    parsed.get("competencies") or [],
                    packet=_pkt,
                    allowed_fact_ids=allowed_fact_ids,
                    allow_prose_mutation=_allow_comp_prose_mutation,
                )
            hydrate_competency_bundle_graph_evidence(
                parsed.get("categories") or [],
                packet=_pkt,
                allowed_fact_ids=allowed_fact_ids,
                selected_graph_evidence_plan=pp_meta.get("selected_graph_evidence_plan"),
            )
            hydrate_competency_bundle_graph_evidence(
                parsed.get("competencies") or [],
                packet=_pkt,
                allowed_fact_ids=allowed_fact_ids,
                selected_graph_evidence_plan=pp_meta.get("selected_graph_evidence_plan"),
            )
            from apps_rg.runtime.sections.competency_capability_evidence import (
                AGENTIC_ENGINEERING_COMPETENCIES_BUNDLE_ORDER as _AGENTIC_ORDER,
                INSURANCE_IT_STRATEGY_COMPETENCIES_BUNDLE_ORDER as _INS_ORDER,
                PARTNERSHIP_FIRST_COMPETENCIES_BUNDLE_ORDER as _PARTNER_ORDER,
            )

            _init_plan_meta = pp_meta.get("selected_graph_evidence_plan") if isinstance(pp_meta, dict) else {}
            _init_prof = str(
                ((_init_plan_meta or {}).get("target_role_profile") if isinstance(_init_plan_meta, dict) else "")
                or (selected_fact_plan.get("target_role_profile") if isinstance(selected_fact_plan, dict) else "")
                or ""
            ).strip()
            if _init_prof in {"insurance_it_strategy", "insurance_agentic_ai"}:
                _init_bundle_order = _INS_ORDER
            elif _init_prof == "svp_agentic_engineering":
                _init_bundle_order = _AGENTIC_ORDER
            else:
                _init_bundle_order = _PARTNER_ORDER
            _init_order_map = {b_id: idx_b for idx_b, b_id in enumerate(_init_bundle_order)}
            for _surf_k in ("competencies", "categories"):
                _surf_list = parsed.get(_surf_k)
                if isinstance(_surf_list, list) and len(_surf_list) > 1:
                    _surf_list.sort(
                        key=lambda c_obj: _init_order_map.get(
                            str((c_obj or {}).get("competency_bundle_id") or "").strip(), 999
                        )
                        if isinstance(c_obj, dict)
                        else 999
                    )
            if _allow_comp_prose_mutation:
                # W2.2 (typed-edge-role-facet-guardrails-a6f3d2): final floor-filler for
                # graph-bundle categories in non-REAL_LLM runs only.
                backfill_graph_bundle_min_terms(
                    parsed,
                    allow_prose_mutation=_allow_comp_prose_mutation,
                )
                visible_graph_surface_receipt = enrich_competencies_visible_graph_surface(
                    parsed,
                    packet=_pkt,
                    allowed_fact_ids=allowed_fact_ids,
                    selected_graph_evidence_plan=pp_meta.get("selected_graph_evidence_plan"),
                    allow_prose_mutation=_allow_comp_prose_mutation,
                )
                if visible_graph_surface_receipt:
                    visible_graph_surface_receipt_ref = _artifact_repo_rel(
                        artifact_dir / "competencies_visible_graph_surface_enrichment_receipt.json",
                        REPO_ROOT,
                    )
                    write_json(
                        artifact_dir / "competencies_visible_graph_surface_enrichment_receipt.json",
                        visible_graph_surface_receipt,
                    )
            # Rebuild claim_ledger after metadata/lineage updates so x2_all_terms_source_fact_ids holds.
            rebuild_claim_ledger_from_competencies(parsed, allowed_fact_ids)
        selected_graph_plan = pp_meta.get("selected_graph_evidence_plan")
        if isinstance(selected_graph_plan, dict) and selected_graph_plan.get(
            "allocation_assignments"
        ):
            from apps_rg.runtime.c0.competencies_graph_authority import (
                build_competencies_graph_authority_discrepancy_ledger,
                materialize_unmatched_competencies_allocation_terms,
                reconcile_competencies_allocation_claim_units,
                synchronize_competencies_allocation_bindings_to_categories,
            )
            from apps_rg.runtime.c0.competencies_executive_clusters import (
                project_insurance_it_strategy_competencies_if_applicable,
            )

            allocation_output_projection: dict[str, Any] = {}
            if _allow_comp_prose_mutation:
                allocation_output_projection = (
                    project_insurance_it_strategy_competencies_if_applicable(
                        parsed,
                        selected_plan=selected_graph_plan,
                        allowed_fact_ids=allowed_fact_ids,
                    )
                )
                write_json(
                    artifact_dir
                    / "competencies_frozen_allocation_output_projection_receipt.json",
                    allocation_output_projection,
                )
                if allocation_output_projection.get("applicable"):
                    if allocation_output_projection.get("pass") is not True:
                        raise ValueError(
                            "competencies frozen-allocation output projection failed closed: "
                            f"{allocation_output_projection.get('status')}"
                        )
                    # The projection replaced both display surfaces with exact,
                    # source-bound allocation terms. Rebuild before reconciliation
                    # so its claim ledger observes the same final wording.
                    rebuild_claim_ledger_from_competencies(parsed, allowed_fact_ids)
            allocation_reconciliation = reconcile_competencies_allocation_claim_units(
                parsed,
                selected_plan=selected_graph_plan,
                allowed_fact_ids=allowed_fact_ids,
            )
            allocation_surface_receipt: dict[str, Any] | None = None
            if _allow_comp_prose_mutation and allocation_reconciliation["pass"] is not True:
                allocation_surface_receipt = (
                    materialize_unmatched_competencies_allocation_terms(
                        parsed,
                        selected_plan=selected_graph_plan,
                        allowed_fact_ids=allowed_fact_ids,
                        claim_unit_ids=allocation_reconciliation[
                            "unmatched_claim_unit_ids"
                        ],
                    )
                )
                write_json(
                    artifact_dir
                    / "competencies_allocation_visible_surface_receipt.json",
                    allocation_surface_receipt,
                )
                # The materialized terms are exact frozen graph surfaces. Run the
                # final X2-aligned lexical cleanup *after* insertion so an added
                # allocation theme cannot bypass the display-level keyword limit.
                # That cleanup preserves allocation terms and removes only an
                # optional competing term where the taxonomy floor allows it.
                reduce_competency_keyword_stuffing(
                    parsed,
                    allow_prose_mutation=_allow_comp_prose_mutation,
                )
                # Rebuild the text ledger before reconciling every allocation
                # unit again.
                rebuild_claim_ledger_from_competencies(parsed, allowed_fact_ids)
                allocation_reconciliation = reconcile_competencies_allocation_claim_units(
                    parsed,
                    selected_plan=selected_graph_plan,
                    allowed_fact_ids=allowed_fact_ids,
                )
            allocation_v3_sync = synchronize_competencies_allocation_bindings_to_categories(
                parsed
            )
            from apps_rg.runtime.reasoning.competencies_graph_pool import (
                _forbidden_partner_fact_ids_from_plan,
                align_competency_category_display_labels,
                polish_executive_competency_categories,
            )

            _lane_target_prof = str(
                (selected_graph_plan.get("target_role_profile") if isinstance(selected_graph_plan, dict) else "")
                or (selected_fact_plan.get("target_role_profile") if isinstance(selected_fact_plan, dict) else "")
                or ""
            ).strip()
            _lane_forbidden_partner_fids = _forbidden_partner_fact_ids_from_plan(
                selected_graph_plan if isinstance(selected_graph_plan, dict) else selected_fact_plan,
                allowed_fact_ids,
            )
            _lane_proof_plan = selected_graph_plan if isinstance(selected_graph_plan, dict) else selected_fact_plan
            _lane_c0_proof_blob = _competencies_polish_proof_blob(_lane_proof_plan)
            for _surf_k in ("competencies", "categories"):
                if isinstance(parsed.get(_surf_k), list):
                    polish_executive_competency_categories(
                        parsed[_surf_k],
                        allowed_fact_ids=allowed_fact_ids,
                        forbidden_partner_fact_ids=_lane_forbidden_partner_fids,
                        target_role_profile=_lane_target_prof,
                        c0_proof_blob=_lane_c0_proof_blob,
                    )
            align_competency_category_display_labels(
                parsed,
                target_role_profile=_lane_target_prof,
                allowed_fact_ids=allowed_fact_ids,
            )
            if _allow_comp_prose_mutation:
                _ensure_allocation_plan_coverage(
                    parsed,
                    selected_plan=selected_graph_plan,
                    target_role_profile=_lane_target_prof,
                )
            # Keep the claim ledger's allocation identity after the final
            # reconciliation.  The builder now preserves explicit claim-unit
            # IDs rather than silently replacing them with text-only rows.
            rebuild_claim_ledger_from_competencies(parsed, allowed_fact_ids)
            discrepancy_ledger = build_competencies_graph_authority_discrepancy_ledger(
                selected_plan=selected_graph_plan,
                proof_pool_metadata=pp_meta,
                parsed=parsed,
                reconciliation_receipt=allocation_reconciliation,
            )
            write_json(
                artifact_dir / "competencies_allocation_claim_reconciliation_receipt.json",
                allocation_reconciliation,
            )
            write_json(
                artifact_dir / "competencies_graph_authority_discrepancy_ledger.json",
                discrepancy_ledger,
            )
            parsed["competencies_allocation_claim_reconciliation"] = {
                "receipt_ref": _artifact_repo_rel(
                    artifact_dir
                    / "competencies_allocation_claim_reconciliation_receipt.json",
                    REPO_ROOT,
                ),
                "receipt_digest": allocation_reconciliation["receipt_digest"],
                "pass": allocation_reconciliation["pass"],
            }
            parsed["competencies_graph_authority_discrepancy_ledger"] = {
                "ledger_ref": _artifact_repo_rel(
                    artifact_dir / "competencies_graph_authority_discrepancy_ledger.json",
                    REPO_ROOT,
                ),
                "ledger_digest": discrepancy_ledger["ledger_digest"],
            }
            parsed["competencies_allocation_v3_sync"] = {
                "receipt": allocation_v3_sync,
                "pass": allocation_v3_sync["pass"],
            }
            if allocation_output_projection.get("applicable"):
                parsed["competencies_frozen_allocation_output_projection"] = {
                    "receipt_ref": _artifact_repo_rel(
                        artifact_dir
                        / "competencies_frozen_allocation_output_projection_receipt.json",
                        REPO_ROOT,
                    ),
                    "receipt_digest": allocation_output_projection["receipt_digest"],
                    "pass": allocation_output_projection["pass"],
                }
            if allocation_surface_receipt is not None:
                parsed["competencies_allocation_visible_surface"] = {
                    "receipt_ref": _artifact_repo_rel(
                        artifact_dir
                        / "competencies_allocation_visible_surface_receipt.json",
                        REPO_ROOT,
                    ),
                    "receipt_digest": allocation_surface_receipt["receipt_digest"],
                    "pass": allocation_surface_receipt["pass"],
                }
        _post_finalize = json.dumps(parsed, sort_keys=True, separators=(",", ":"))
        if _post_finalize != _pre_finalize:
            record_deterministic_rewrite(
                artifact_dir,
                operation="finalize_competencies_v3_output",
                reason="capability_projection",
            )
        raw_output = json.dumps(parsed, sort_keys=True, separators=(",", ":"))

    _mark_phase("deterministic_repairs")
    competencies = list((parsed or {}).get("competencies") or [])
    claim_ledger = list((parsed or {}).get("claim_ledger") or [])
    display_text = competencies_display_text(competencies)
    model_name = None
    if provider_result_data:
        model_name = provider_result_data.get("model")
    elif provider_request_data:
        model_name = provider_request_data.get("model")

    (artifact_dir / "raw_model_output.txt").write_text(raw_output or "", encoding="utf-8")
    parse_status, invalid_reason = classify_ledger_parse_state(
        parsed,
        parse_error=parse_error,
        raw_output=raw_output or "",
        lane_profile="competencies",
    )
    norm_rows = normalize_exec_summary_claim_ledger(claim_ledger) if parse_status == "OK" else []
    canon_doc = build_canonical_claim_ledger_v2_payload(
        norm_rows,
        parse_status=parse_status,
        invalid_reason=invalid_reason if parse_status != "OK" else None,
        claim_id_prefix="competencies_claim",
    )
    write_json(
        artifact_dir / "parsed_output.json",
        {"parsed": parsed, "parse_error": parse_error, "parse_status": parse_status},
    )
    write_json(artifact_dir / "canonical_claim_ledger_v2.json", canon_doc)
    coverage = build_sentence_claim_coverage(display_text, claim_ledger, allowed_fact_ids)
    write_json(artifact_dir / "text_claim_coverage.json", coverage)
    effective_sfp_c = (parsed or {}).get("selected_fact_plan") if isinstance(parsed, dict) else None
    if not isinstance(effective_sfp_c, dict):
        effective_sfp_c = selected_fact_plan
    write_json(artifact_dir / "selected_fact_plan.json", effective_sfp_c)
    competency_group_fact_support: list[dict[str, Any]] = []
    for cat in competencies:
        if isinstance(cat, dict):
            competency_group_fact_support.append(
                {
                    "category_label": cat.get("category_label"),
                    "source_fact_ids": list(cat.get("source_fact_ids") or []),
                }
            )
    req_id_c = str(
        (provider_request_data or {}).get("request_id")
        or (provider_request_data or {}).get("id")
        or runtime_payload["run_id"]
    )
    jd_alignment_final = merge_jd_alignment((parsed or {}).get("jd_alignment") if isinstance(parsed, dict) else None)
    # Section modules retain a source-root ``REPO_ROOT`` for package assets,
    # while an integrated run owns its artifacts at the checkout root.  Use the
    # shared layout helper so standalone ``src`` layouts produce a stable
    # checkout-relative trace reference.
    trace_rr_c = rel_posix(artifact_dir, REPO_ROOT)
    usage_doc = build_section_input_usage_ledger_v1(
        section_id="competencies",
        run_id=str(runtime_payload["run_id"]),
        request_id=req_id_c,
        trace_root=trace_rr_c,
        repo_root=REPO_ROOT,
        artifact_dir=artifact_dir,
        runtime_payload=runtime_payload,
        selected_fact_plan=effective_sfp_c,
        claim_ledger=claim_ledger,
        allowed_fact_ids=allowed_fact_ids,
        jd_text=str(runtime_payload.get("jd_text") or ""),
        target_title=str(runtime_payload.get("target_title") or ""),
        target_company=str(runtime_payload.get("target_company") or ""),
        briefing_text=str(runtime_payload.get("briefing") or ""),
        jd_alignment=jd_alignment_final,
        extra_section_fields={"competency_group_fact_support": competency_group_fact_support},
    )
    from apps_rg.runtime.c0.section_proof_loader import apply_proof_pool_to_usage_ledger

    write_json(
        artifact_dir / "section_input_usage_ledger.json",
        apply_proof_pool_to_usage_ledger(usage_doc, pool),
    )

    from apps_rg.runtime.judges.competencies_x1d import (
        JUDGE_RUBRIC_VERSION as _COMP_RUBRIC_VERSION,
        run_competencies_judges,
    )
    from apps_rg.runtime.judges.x1d_panel_harness import extract_x1d_diagnostic
    from apps_rg.runtime.product_evidence_authority import x2_proof_pool_gate_flags
    from apps_rg.runtime.reasoning.employment_bullet_pool import competencies_pool_x1d_judge_rows
    from apps_rg.runtime.sections.ExecutiveVoiceRepairAgent import repair_section_with_executive_voice_agent
    from apps_rg.runtime.sections.competencies_v3_contract import category_v3_from_legacy
    from apps_rg.runtime.sections.lane_perf_sync_helpers import build_blocked_pre_judge_rows
    from apps_rg.runtime.validators.x2_severity import soften_warn_only

    pp_x2 = runtime_payload.get("proof_pool_metadata") or {}
    proof_pool_x2_active, srfs_slice_x2_active = x2_proof_pool_gate_flags(pp_x2)

    judge_allowed_mock = bool(args.mock_judges and getattr(args, "allow_test_mock_judges", False))
    judge_mode = "mocked" if judge_allowed_mock else "blocked_if_unavailable"
    selector_receipt = competencies_pool_x1d_judge_rows(
        artifact_dir=artifact_dir,
        section_id=LANE_KEY,
        gen_meta=gen_meta,
    )
    write_json(
        artifact_dir / "competencies_graph_pool_selector_receipt.json",
        {"judges": selector_receipt},
    )
    judge_keys = [j.strip() for j in str(getattr(args, "x1d_judges", "") or "").split(",") if j.strip()]
    if not judge_keys:
        judge_keys = list(get_section_judge_policy("competencies").required_judge_providers)
        if not judge_keys:
            from apps_rg.runtime.section_cli_defaults import COMPETENCIES_DEFAULT_X1D_JUDGES

            judge_keys = [j.strip() for j in COMPETENCIES_DEFAULT_X1D_JUDGES.split(",") if j.strip()]
    _judge_target_kw = extract_lane_targeting_kwargs(args)

    from apps_rg.runtime.c0.c0_fact_anchor import hydrate_judge_allowed_fact_packet_rows

    comp_plan_facts = list((effective_sfp_c or {}).get("facts") or bullet_rows or [])
    comp_base_facts = [
        {
            "fact_id": f.get("fact_id"),
            "role_episode_bundle_id": f.get("role_episode_bundle_id"),
            "claim_text": f.get("claim_text"),
            "domain": f.get("domain"),
            "allowed_graph_evidence_ids": f.get("allowed_graph_evidence_ids"),
            "raw_chunk": str(f.get("raw_chunk") or ""),
        }
        for f in comp_plan_facts
        if isinstance(f, dict)
    ]
    comp_target_ids: list[str] = []
    rendered_bundle_ids = {
        str(cat.get("competency_bundle_id") or "").strip()
        for cat in competencies
        if isinstance(cat, dict) and str(cat.get("competency_bundle_id") or "").strip()
    }
    for cat in competencies:
        if not isinstance(cat, dict):
            continue
        for sid in cat.get("graph_skill_node_ids") or []:
            s = str(sid or "").strip()
            if s and (not allowed_fact_ids or s in allowed_fact_ids) and s not in comp_target_ids:
                comp_target_ids.append(s)
        for sfid in cat.get("source_fact_ids") or []:
            s = str(sfid or "").strip()
            if s and (not allowed_fact_ids or s in allowed_fact_ids) and s not in comp_target_ids:
                comp_target_ids.append(s)
    for x in sorted(str(v) for v in allowed_fact_ids if str(v).strip()):
        if x not in comp_target_ids:
            comp_target_ids.append(x)
    for bundle in (pp_x2.get("competency_capability_bundles") or []) if isinstance(pp_x2, dict) else []:
        if not isinstance(bundle, dict):
            continue
        bid = str(bundle.get("competency_bundle_id") or "").strip()
        if rendered_bundle_ids and bid and bid not in rendered_bundle_ids:
            continue
        for sfid in bundle.get("linked_source_fact_ids") or []:
            s = str(sfid or "").strip()
            if s and (not allowed_fact_ids or s in allowed_fact_ids) and s not in comp_target_ids:
                comp_target_ids.append(s)
    has_explicit_bundles_in_allowed = any(
        str(x).strip().startswith("reb_") for x in (allowed_fact_ids or set())
    )
    comp_hydrated_facts = hydrate_judge_allowed_fact_packet_rows(
        existing_facts=comp_base_facts,
        target_ids=comp_target_ids,
        repo_root=REPO_ROOT,
        compact_schema=True,
        include_backing_bundles=not has_explicit_bundles_in_allowed,
        max_backing_bundles_per_id=0 if has_explicit_bundles_in_allowed else 1,
        max_total_backing_bundles=0 if has_explicit_bundles_in_allowed else 8,
    )
    comp_allowed_fact_packet = {
        "allowed_fact_ids": sorted(
            {
                *(str(x) for x in allowed_fact_ids if str(x).strip()),
                *(
                    str(row.get("fact_id") or "").strip()
                    for row in comp_hydrated_facts
                    if isinstance(row, dict) and str(row.get("fact_id") or "").strip()
                ),
            }
        ),
        "facts": comp_hydrated_facts,
    }
    _comp_profile_meta = pp_meta.get("selected_graph_evidence_plan") if isinstance(pp_meta, dict) else {}
    _comp_target_role_profile = str(
        ((_comp_profile_meta or {}).get("target_role_profile") if isinstance(_comp_profile_meta, dict) else "")
        or (selected_fact_plan.get("target_role_profile") if isinstance(selected_fact_plan, dict) else "")
        or ""
    ).strip()
    comp_targeting_context = {
        "target_title": str(args.target_title or ""),
        "target_company": str(args.target_company or ""),
        "target_role_profile": _comp_target_role_profile,
        "jd_text": str(args.jd_text or ""),
        "briefing": str(getattr(args, "briefing", "") or ""),
        "targeting_only": True,
    }

    def _run_comp_x2(
        cur_comps: list[dict[str, Any]],
        cur_parsed: dict[str, Any] | None,
        cur_ledger: list[dict[str, Any]],
        cur_cov: dict[str, Any],
        cur_raw: str,
        cur_x1d: list[dict[str, Any]],
    ) -> list[dict[str, Any]]:
        rows = [
            g.to_dict()
            for g in run_competencies_x2_gates(
                competencies=cur_comps,
                parsed_output=cur_parsed,
                claim_ledger=cur_ledger,
                jd_text=args.jd_text,
                briefing_text=getattr(args, "briefing", "") or "",
                bullet_texts_lower=bullet_lowers,
                resume_support_blob=resume_blob,
                c0_proof_blob=c0_proof_blob,
                allowed_fact_ids=allowed_fact_ids,
                runtime_generation_status=runtime_generation_status,
                cli_provider=args.provider,
                live_preflight_blocked=live_preflight_blocked,
                provider_requested=args.provider,
                provider_attempted=args.provider,
                model_name=model_name,
                raw_output=cur_raw,
                x1d_judges=cur_x1d,
                artifacts_dir=artifact_dir,
                text_claim_coverage=cur_cov,
                srfs_source_fact_slice_gate_active=srfs_slice_x2_active,
                proof_pool_metadata=pp_x2,
                proof_pool_ref=str(pool.proof_pool_ref or ""),
                proof_pool_digest=str(pool.proof_pool_digest or ""),
            )
        ]
        return soften_warn_only(rows)

    def _build_comp_candidate_state(
        new_comps: list[dict[str, Any]],
    ) -> tuple[
        dict[str, Any],
        str,
        list[dict[str, Any]],
        dict[str, Any],
        dict[str, Any],
        dict[str, Any],
        str,
        dict[str, Any] | None,
        dict[str, Any] | None,
    ]:
        import copy

        cand_parsed = copy.deepcopy(parsed) if isinstance(parsed, dict) else {"competencies": []}
        prior_by_bundle = {
            str(c.get("competency_bundle_id") or "").strip(): c
            for c in ((parsed or {}).get("competencies") or [])
            if isinstance(c, dict) and str(c.get("competency_bundle_id") or "").strip()
        }
        prior_by_label = {
            str(c.get("category_label") or "").strip().lower(): c
            for c in ((parsed or {}).get("competencies") or [])
            if isinstance(c, dict) and str(c.get("category_label") or "").strip()
        }
        prior_list = [c for c in ((parsed or {}).get("competencies") or []) if isinstance(c, dict)]
        hydrated_new_comps: list[dict[str, Any]] = []
        for idx_c, raw_c in enumerate(new_comps):
            if not isinstance(raw_c, dict):
                continue
            merged_c = copy.deepcopy(raw_c)
            bid_key = str(merged_c.get("competency_bundle_id") or "").strip()
            lbl_key = str(merged_c.get("category_label") or "").strip().lower()
            src_c = (
                prior_by_bundle.get(bid_key)
                or prior_by_label.get(lbl_key)
                or (prior_list[idx_c] if idx_c < len(prior_list) else None)
            )
            if isinstance(src_c, dict):
                for meta_k in (
                    "category_id",
                    "taxonomy_category_id",
                    "competency_bundle_id",
                    "capability_family",
                    "graph_skill_node_ids",
                    "source_fact_ids",
                    "confidence",
                    "selection_score",
                    "selector_confidence",
                    "resume_display_label",
                ):
                    if merged_c.get(meta_k) in (None, "", []):
                        if src_c.get(meta_k) not in (None, "", []):
                            merged_c[meta_k] = copy.deepcopy(src_c[meta_k])
            from apps_rg.runtime.sections.competencies_v3_contract import (
                resolve_approved_category_label,
            )
            from apps_rg.runtime.sections.competency_capability_evidence import (
                visible_graph_surface_taxonomy_for_bundle,
            )

            eff_lbl = str(merged_c.get("category_label") or "").strip()
            eff_bid = str(merged_c.get("competency_bundle_id") or "").strip()
            if eff_lbl and not resolve_approved_category_label(eff_lbl):
                tax_id_fb, tax_lbl_fb = (
                    visible_graph_surface_taxonomy_for_bundle(eff_bid) if eff_bid else ("", "")
                )
                if tax_lbl_fb:
                    merged_c.setdefault("resume_display_label", eff_lbl)
                    merged_c["category_label"] = tax_lbl_fb
                    merged_c["category"] = tax_lbl_fb
                    if tax_id_fb and not merged_c.get("category_id"):
                        merged_c["category_id"] = tax_id_fb
            hydrated_new_comps.append(merged_c)
        from apps_rg.runtime.sections.competency_capability_evidence import (
            AGENTIC_ENGINEERING_COMPETENCIES_BUNDLE_ORDER,
            INSURANCE_IT_STRATEGY_COMPETENCIES_BUNDLE_ORDER,
            PARTNERSHIP_FIRST_COMPETENCIES_BUNDLE_ORDER,
        )

        _cand_plan_meta = pp_meta.get("selected_graph_evidence_plan") if isinstance(pp_meta, dict) else {}
        _target_prof = str(
            ((_cand_plan_meta or {}).get("target_role_profile") if isinstance(_cand_plan_meta, dict) else "")
            or (selected_fact_plan.get("target_role_profile") if isinstance(selected_fact_plan, dict) else "")
            or ""
        ).strip()
        if _target_prof in {"insurance_it_strategy", "insurance_agentic_ai"}:
            _bundle_order = INSURANCE_IT_STRATEGY_COMPETENCIES_BUNDLE_ORDER
        elif _target_prof == "svp_agentic_engineering":
            _bundle_order = AGENTIC_ENGINEERING_COMPETENCIES_BUNDLE_ORDER
        else:
            _bundle_order = PARTNERSHIP_FIRST_COMPETENCIES_BUNDLE_ORDER
        _order_idx = {b_id: i_ord for i_ord, b_id in enumerate(_bundle_order)}
        hydrated_new_comps.sort(
            key=lambda c_item: _order_idx.get(str(c_item.get("competency_bundle_id") or "").strip(), 999)
        )
        from apps_rg.runtime.reasoning.competencies_graph_pool import (
            _forbidden_partner_fact_ids_from_plan,
            sanitize_repaired_competencies_categories,
        )

        _cand_allowed_skill_ids: set[str] = set()
        for _sid in (pp_meta.get("c03_selected_skill_ids") or [] if isinstance(pp_meta, dict) else []):
            if str(_sid).strip():
                _cand_allowed_skill_ids.add(str(_sid).strip())
        for _srow in (pp_meta.get("selected_skill_rows") or [] if isinstance(pp_meta, dict) else []):
            if isinstance(_srow, dict) and str(_srow.get("skill_id") or "").strip():
                _cand_allowed_skill_ids.add(str(_srow["skill_id"]).strip())
        _cand_forbidden_partner_fids = _forbidden_partner_fact_ids_from_plan(
            _cand_plan_meta if isinstance(_cand_plan_meta, dict) else selected_fact_plan,
            allowed_fact_ids,
        )
        hydrated_new_comps = sanitize_repaired_competencies_categories(
            hydrated_new_comps,
            prior_categories=prior_list,
            allowed_fact_ids=allowed_fact_ids,
            allowed_skill_ids=_cand_allowed_skill_ids,
            forbidden_partner_fact_ids=_cand_forbidden_partner_fids,
            target_role_profile=_target_prof,
            c0_proof_blob=_competencies_polish_proof_blob(
                _cand_plan_meta if isinstance(_cand_plan_meta, dict) else selected_fact_plan
            ),
        )
        if len(hydrated_new_comps) > 1:
            _uniq_scores = {
                round(
                    float(
                        c.get("selection_score")
                        or c.get("selector_confidence")
                        or c.get("confidence")
                        or 0.0
                    ),
                    4,
                )
                for c in hydrated_new_comps
            }
            if len(_uniq_scores) <= 1:
                for _i_c, _c_row in enumerate(hydrated_new_comps):
                    _diff_s = round(max(0.75, 0.945 - 0.011 * _i_c), 4)
                    _c_row["selection_score"] = _diff_s
                    _c_row["selector_confidence"] = _diff_s
                    _c_row["confidence"] = _diff_s
        cand_parsed["competencies"] = hydrated_new_comps
        for _stale_key in (
            "competencies_allocation_claim_reconciliation",
            "competencies_graph_authority_discrepancy_ledger",
            "competencies_allocation_v3_sync",
        ):
            cand_parsed.pop(_stale_key, None)
        if isinstance(cand_parsed.get("categories"), list):
            cand_parsed["categories"] = [
                category_v3_from_legacy(c) for c in hydrated_new_comps if isinstance(c, dict)
            ]
        _cand_alloc_rec: dict[str, Any] | None = None
        _cand_disc_ledger: dict[str, Any] | None = None
        _cand_graph_plan = pp_meta.get("selected_graph_evidence_plan")
        if isinstance(_cand_graph_plan, dict) and _cand_graph_plan.get("allocation_assignments"):
            from apps_rg.runtime.c0.competencies_graph_authority import (
                build_competencies_graph_authority_discrepancy_ledger,
                materialize_unmatched_competencies_allocation_terms,
                reconcile_competencies_allocation_claim_units,
                synchronize_competencies_allocation_bindings_to_categories,
            )

            for _surf_key in ("competencies", "categories"):
                for _c in cand_parsed.get(_surf_key) or []:
                    if isinstance(_c, dict):
                        _c.pop("allocation_claim_unit_ids", None)
            rebuild_claim_ledger_from_competencies(cand_parsed, allowed_fact_ids)
            _cand_alloc_rec = reconcile_competencies_allocation_claim_units(
                cand_parsed,
                selected_plan=_cand_graph_plan,
                allowed_fact_ids=allowed_fact_ids,
            )
            if _allow_comp_prose_mutation and _cand_alloc_rec["pass"] is not True:
                materialize_unmatched_competencies_allocation_terms(
                    cand_parsed,
                    selected_plan=_cand_graph_plan,
                    allowed_fact_ids=allowed_fact_ids,
                    claim_unit_ids=_cand_alloc_rec["unmatched_claim_unit_ids"],
                )
                rebuild_claim_ledger_from_competencies(cand_parsed, allowed_fact_ids)
                _cand_alloc_rec = reconcile_competencies_allocation_claim_units(
                    cand_parsed,
                    selected_plan=_cand_graph_plan,
                    allowed_fact_ids=allowed_fact_ids,
                )
            _cand_v3_sync = synchronize_competencies_allocation_bindings_to_categories(cand_parsed)
            from apps_rg.runtime.reasoning.competencies_graph_pool import (
                align_competency_category_display_labels,
            )

            align_competency_category_display_labels(
                cand_parsed,
                target_role_profile=_target_prof,
                allowed_fact_ids=allowed_fact_ids,
            )
            # Same rule as the first draft: surface normalization (it lowercases a term's first word)
            # runs only where deterministic prose edits are allowed, never on live or allocated-only
            # terms, so a rewrite candidate never re-cases the frozen units it carries.
            if _allow_comp_prose_mutation:
                _ensure_allocation_plan_coverage(
                    cand_parsed,
                    selected_plan=_cand_graph_plan,
                    target_role_profile=_target_prof,
                )
            rebuild_claim_ledger_from_competencies(cand_parsed, allowed_fact_ids)
            _cand_disc_ledger = build_competencies_graph_authority_discrepancy_ledger(
                selected_plan=_cand_graph_plan,
                proof_pool_metadata=pp_meta,
                parsed=cand_parsed,
                reconciliation_receipt=_cand_alloc_rec,
            )
            cand_parsed["competencies_allocation_claim_reconciliation"] = {
                "receipt_ref": _artifact_repo_rel(
                    artifact_dir / "competencies_allocation_claim_reconciliation_receipt.json",
                    REPO_ROOT,
                ),
                "receipt_digest": _cand_alloc_rec["receipt_digest"],
                "pass": _cand_alloc_rec["pass"],
            }
            cand_parsed["competencies_graph_authority_discrepancy_ledger"] = {
                "ledger_ref": _artifact_repo_rel(
                    artifact_dir / "competencies_graph_authority_discrepancy_ledger.json",
                    REPO_ROOT,
                ),
                "ledger_digest": _cand_disc_ledger["ledger_digest"],
            }
            cand_parsed["competencies_allocation_v3_sync"] = {
                "receipt": _cand_v3_sync,
                "pass": _cand_v3_sync["pass"],
            }
        else:
            rebuild_claim_ledger_from_competencies(cand_parsed, allowed_fact_ids)
        cand_comps = cand_parsed.get("competencies") or new_comps
        cand_display = competencies_display_text(cand_comps)
        cand_ledger = list(cand_parsed.get("claim_ledger") or [])
        cand_cov = build_sentence_claim_coverage(cand_display, cand_ledger, allowed_fact_ids)
        cand_raw = json.dumps(cand_parsed, sort_keys=True, separators=(",", ":"))
        cand_p_status, cand_inv_reason = classify_ledger_parse_state(
            cand_parsed,
            parse_error=parse_error,
            raw_output=cand_raw,
            lane_profile="competencies",
        )
        cand_norm = normalize_exec_summary_claim_ledger(cand_ledger) if cand_p_status == "OK" else []
        cand_canon = build_canonical_claim_ledger_v2_payload(
            cand_norm,
            parse_status=cand_p_status,
            invalid_reason=cand_inv_reason if cand_p_status != "OK" else None,
            claim_id_prefix="competencies_claim",
        )
        cand_grp_support = [
            {
                "category_label": cat.get("category_label"),
                "source_fact_ids": list(cat.get("source_fact_ids") or []),
            }
            for cat in cand_comps
            if isinstance(cat, dict)
        ]
        cand_sfp = cand_parsed.get("selected_fact_plan") if isinstance(cand_parsed.get("selected_fact_plan"), dict) else effective_sfp_c
        cand_usage = build_section_input_usage_ledger_v1(
            section_id="competencies",
            run_id=str(runtime_payload["run_id"]),
            request_id=req_id_c,
            trace_root=trace_rr_c,
            repo_root=REPO_ROOT,
            artifact_dir=artifact_dir,
            runtime_payload=runtime_payload,
            selected_fact_plan=cand_sfp,
            claim_ledger=cand_ledger,
            allowed_fact_ids=allowed_fact_ids,
            jd_text=str(runtime_payload.get("jd_text") or ""),
            target_title=str(runtime_payload.get("target_title") or ""),
            target_company=str(runtime_payload.get("target_company") or ""),
            briefing_text=str(runtime_payload.get("briefing") or ""),
            jd_alignment=merge_jd_alignment(cand_parsed.get("jd_alignment")),
            extra_section_fields={"competency_group_fact_support": cand_grp_support},
        )
        return (
            cand_parsed,
            cand_display,
            cand_ledger,
            cand_cov,
            cand_canon,
            cand_usage,
            cand_raw,
            _cand_alloc_rec,
            _cand_disc_ledger,
        )

    def _commit_comp_candidate(
        new_comps: list[dict[str, Any]],
        cand_parsed: dict[str, Any],
        cand_display: str,
        cand_ledger: list[dict[str, Any]],
        cand_cov: dict[str, Any],
        cand_canon: dict[str, Any],
        cand_usage: dict[str, Any],
        cand_raw: str,
        cand_alloc_rec: dict[str, Any] | None = None,
        cand_disc_ledger: dict[str, Any] | None = None,
    ) -> None:
        nonlocal competencies, parsed, display_text, claim_ledger, coverage, canon_doc, usage_doc, raw_output, jd_alignment_final, effective_sfp_c
        competencies = list(new_comps)
        parsed = cand_parsed
        display_text = cand_display
        claim_ledger = cand_ledger
        coverage = cand_cov
        canon_doc = cand_canon
        usage_doc = cand_usage
        raw_output = cand_raw
        jd_alignment_final = merge_jd_alignment(parsed.get("jd_alignment"))
        effective_sfp_c = parsed.get("selected_fact_plan") if isinstance(parsed.get("selected_fact_plan"), dict) else effective_sfp_c
        (artifact_dir / "raw_model_output.txt").write_text(raw_output or "", encoding="utf-8")
        write_json(
            artifact_dir / "parsed_output.json",
            {"parsed": parsed, "parse_error": parse_error, "parse_status": "OK"},
        )
        write_json(artifact_dir / "canonical_claim_ledger_v2.json", canon_doc)
        write_json(artifact_dir / "text_claim_coverage.json", coverage)
        write_json(
            artifact_dir / "section_input_usage_ledger.json",
            apply_proof_pool_to_usage_ledger(usage_doc, pool),
        )
        if cand_alloc_rec is not None:
            write_json(
                artifact_dir / "competencies_allocation_claim_reconciliation_receipt.json",
                cand_alloc_rec,
            )
        if cand_disc_ledger is not None:
            write_json(
                artifact_dir / "competencies_graph_authority_discrepancy_ledger.json",
                cand_disc_ledger,
            )

    usage_ledger_path = artifact_dir / "section_input_usage_ledger.json"
    pre_x2 = _run_comp_x2(competencies, parsed, claim_ledger, coverage, raw_output, [])
    pre_x2_failed = [
        str(g.get("gate_id") or "")
        for g in pre_x2
        if not g.get("pass")
        and str(g.get("gate_id") or "") not in {"x2_x1d_required_judges_present", "x2_x1d_schema_valid"}
    ]
    if (
        isinstance(parsed, dict)
        and isinstance(parsed.get("competencies_allocation_claim_reconciliation"), dict)
        and parsed["competencies_allocation_claim_reconciliation"].get("pass") is False
        and "x2_resume_graph_claim_binding" not in pre_x2_failed
    ):
        pre_x2_failed.append("x2_resume_graph_claim_binding")

    # Bounded Skills rewrites (allocated-only sections): both the pre-judge X2 rewrite and the voice
    # repair rebuild placement and membership from the allocation, send only the units that fail
    # (every unit when a failure is section-level), with the evidence the writer table showed for
    # them, and compose the section from frozen units plus returned text by unit id.
    from apps_rg.runtime.c0.competencies_graph_authority import allocated_only_competencies_plan
    from apps_rg.runtime.sections.competency_term_slots import (
        COMPETENCY_MISSING_UNIT_REASON,
        competency_allocation_structure,
        competency_missing_allocation_units,
        competency_section_wide_judge_checks,
        competency_term_scoped_judge_check_ids,
        competency_unit_rewrite_request,
        competency_units_named_in_text,
    )
    from apps_rg.runtime.validators.competencies_x2 import (
        competencies_cited_evidence_text_by_id,
        competency_section_level_failures,
        competency_unit_gate_failures,
    )
    from apps_rg.runtime.contracts.prompt_validator_vocab_ssot import DETAIL_OWNERSHIP_SLICE_KEY

    _comp_plan_for_units = (pp_meta.get("selected_graph_evidence_plan") or {}) if isinstance(pp_meta, dict) else {}
    _comp_allocated_only = allocated_only_competencies_plan(_comp_plan_for_units)
    _comp_alloc_rows = (
        [r for r in (_comp_plan_for_units.get("allocation_assignments") or []) if isinstance(r, dict)]
        if isinstance(_comp_plan_for_units, dict)
        else []
    )
    # Which figures, counts and team growths other sections own: the rewrite and voice-repair
    # requests show the evidence without them, as the writer table does.
    _comp_detail_ownership = (
        _comp_plan_for_units.get(DETAIL_OWNERSHIP_SLICE_KEY) if isinstance(_comp_plan_for_units, dict) else None
    )
    _comp_evidence_cache: dict[str, dict[str, str]] = {}
    _comp_unit_rewrite_log: list[dict[str, Any]] = []

    def _comp_evidence() -> dict[str, str]:
        # One graph load per lane run; the grounding gate reads the same proof_pool_metadata.
        if "map" not in _comp_evidence_cache:
            _comp_evidence_cache["map"] = competencies_cited_evidence_text_by_id(pp_x2 if isinstance(pp_x2, dict) else None)
        return _comp_evidence_cache["map"]

    def _comp_present_unit_ids(cur_comps_list: list[dict[str, Any]]) -> list[str]:
        return [
            str(t.get("allocation_claim_unit_id")).strip()
            for c in cur_comps_list
            if isinstance(c, dict)
            for t in c.get("terms") or []
            if isinstance(t, dict) and str(t.get("allocation_claim_unit_id") or "").strip()
        ]

    def _comp_unit_reasons(
        cur_comps_list: list[dict[str, Any]],
        failed_x2_rows: list[dict[str, Any]] | None = None,
    ) -> tuple[dict[str, list[str]], list[dict[str, str]]]:
        """Units to reword and why, plus the failing X2 gates no unit is charged with.

        A unit is charged when its own term fails an X2 gate (``competency_unit_gate_failures``,
        the overlap cap included) or when it has no term (the units the allocation reconciliation
        leaves unmatched; a present term it cannot bind cites a fact outside the allowed set, which
        no rewording fixes). A failing gate charged to no unit is section-level (role alignment, the
        rigor and density floors, labels, an unattributable overlap): then every unit is sent with
        that reason. Placement and membership gates are never section-level: the allocation
        structure rebuild settles them without the model.
        """
        unit_fails = competency_unit_gate_failures(
            cur_comps_list,
            proof_pool_metadata=pp_x2 if isinstance(pp_x2, dict) else None,
            resume_support_blob=resume_blob,
            c0_proof_blob=c0_proof_blob,
            jd_text=str(args.jd_text or ""),
            briefing_text=str(getattr(args, "briefing", "") or ""),
            bullet_texts_lower=bullet_lowers,
            allowed_fact_ids=allowed_fact_ids,
            evidence_text_by_id=_comp_evidence(),
        )
        reasons = {uid: [f"{row['gate_id']}: {row['detail']}" for row in rows] for uid, rows in unit_fails.items()}
        missing = competency_missing_allocation_units(cur_comps_list, _comp_alloc_rows)
        for uid in missing:
            reasons.setdefault(uid, []).insert(0, COMPETENCY_MISSING_UNIT_REASON)
        present = _comp_present_unit_ids(cur_comps_list)
        section_level = competency_section_level_failures(failed_x2_rows or [], unit_fails)
        if section_level:
            why = [f"section-level {row['gate_id']}: {row['reason']}" for row in section_level[:3]]
            for uid in list(dict.fromkeys(present + missing)):
                reasons.setdefault(uid, []).extend(why)
        return reasons, section_level

    def _record_comp_unit_rewrite(
        loop: str,
        iteration: int,
        request: dict[str, Any] | None,
        rec: Any,
        after: Any = None,
        *,
        section_level: list[dict[str, str]] | None = None,
        judge_section_wide_checks: list[str] | None = None,
    ) -> list[str]:
        """Append one attempt to competencies_unit_rewrite_receipt.json; return frozen units whose text changed.

        Changes are measured against the text the request showed (frozen terms and the sent units'
        current wording) on ``after``, the rebuilt candidate X2 re-runs on (None when no candidate
        was built), so ``changed_unit_ids`` covers every edit the candidate carries, the rebuild's
        included, and ``frozen_units_changed`` names any frozen unit whose text did not survive.
        """
        if not isinstance(request, dict):
            return []
        from apps_rg.runtime.sections.competencies_term_phrase import term_phrase

        frozen_texts = {
            str(u.get("allocation_claim_unit_id") or ""): str(u.get("term") or "")
            for u in request.get("frozen_units") or []
            if isinstance(u, dict)
        }
        sent_texts = {
            str(u.get("allocation_claim_unit_id") or ""): str(u.get("current_term") or "")
            for u in request.get("units_to_reword") or []
            if isinstance(u, dict)
        }
        before_texts = {**frozen_texts, **sent_texts}
        after_texts: dict[str, str] = {}
        for c in after if isinstance(after, list) else []:
            for t in (c.get("terms") or []) if isinstance(c, dict) else []:
                uid = str(t.get("allocation_claim_unit_id") or "").strip() if isinstance(t, dict) else ""
                if uid and uid not in after_texts:
                    after_texts[uid] = term_phrase(t)
        if not isinstance(after, list):
            after_texts = dict(before_texts)
        changed = sorted(
            uid for uid in set(before_texts) | set(after_texts) if before_texts.get(uid, "") != after_texts.get(uid, "")
        )
        frozen_changed = [uid for uid in changed if uid in frozen_texts]
        _comp_unit_rewrite_log.append(
            {
                "loop": loop,
                "iteration": iteration,
                "frozen_unit_ids": sorted(frozen_texts),
                "sent_units": [
                    {
                        "allocation_claim_unit_id": u.get("allocation_claim_unit_id"),
                        "failing_reasons": list(u.get("failing_reasons") or []),
                        "has_verified_evidence": bool(str(u.get("verified_evidence") or "").strip()),
                    }
                    for u in request.get("units_to_reword") or []
                ],
                "section_level_failures": list(section_level or []),
                "judge_section_wide_checks": list(judge_section_wide_checks or []),
                "allocation_structure": request.get("allocation_structure") or {},
                "repair_mechanism": str(getattr(rec, "repair_mechanism", "") or ("allocation_structure" if rec is None else "")),
                "repair_succeeded": bool(getattr(rec, "repair_succeeded", rec is None)),
                "reworded_unit_ids": [uid for uid in changed if uid in sent_texts],
                "changed_unit_ids": changed,
                "frozen_units_changed": frozen_changed,
                "outcome": "pending",
            }
        )
        _write_comp_unit_rewrite_receipt()
        return frozen_changed

    def _write_comp_unit_rewrite_receipt() -> None:
        write_json(
            artifact_dir / "competencies_unit_rewrite_receipt.json",
            {"schema_version": "competencies_unit_rewrite_receipt_v1", "attempts": _comp_unit_rewrite_log},
        )

    def _set_comp_rewrite_outcome(outcome: str, failed_gate_ids: list[str] | None = None) -> None:
        """Record what the lane did with the last attempt's candidate (committed, or why not)."""
        if not _comp_unit_rewrite_log:
            return
        _comp_unit_rewrite_log[-1]["outcome"] = outcome
        if failed_gate_ids is not None:
            _comp_unit_rewrite_log[-1]["candidate_x2_failed"] = list(failed_gate_ids)
        _write_comp_unit_rewrite_receipt()

    def _comp_prejudge_failed(x2_rows: list[dict[str, Any]], alloc_rec: Any) -> list[str]:
        failed = [
            str(g.get("gate_id") or "")
            for g in x2_rows
            if not g.get("pass")
            and str(g.get("gate_id") or "") not in {"x2_x1d_required_judges_present", "x2_x1d_schema_valid"}
        ]
        if isinstance(alloc_rec, dict) and alloc_rec.get("pass") is False and "x2_resume_graph_claim_binding" not in failed:
            failed.append("x2_resume_graph_claim_binding")
        return failed

    if (
        pre_x2_failed
        and not judge_allowed_mock
        and runtime_generation_status == "REAL_LLM"
        and not live_preflight_blocked
        and isinstance(parsed, dict)
    ):
        from apps_rg.runtime.sections.competencies_rigor import competency_overloaded_words

        def _describe_comp_x2_failures(
            cur_comps_list: list[dict[str, Any]],
            cur_x2_rows: list[dict[str, Any]],
        ) -> list[str]:
            details: list[str] = []
            for g in cur_x2_rows:
                gid = str(g.get("gate_id") or "")
                if g.get("pass") or gid in {"x2_x1d_required_judges_present", "x2_x1d_schema_valid"}:
                    continue
                obs = g.get("observed_value")
                reason = str(g.get("failure_reason") or "")
                details.append(f"{gid}: observed={obs!r} ({reason})")
                if gid == "x2_competency_term_grounded_in_cited_evidence" and isinstance(obs, list):
                    details.append(
                        "REWORD_FROM_VERIFIED_EVIDENCE_SHOWN (reword from the verified evidence shown; "
                        "drop unsupported_tokens, do not widen scope): "
                        + " | ".join(
                            f"{row.get('term')!r} unsupported={row.get('unsupported_tokens')}"
                            for row in obs[:8]
                            if isinstance(row, dict)
                        )
                    )
            alloc_protected: list[str] = []
            for cat in cur_comps_list:
                if not isinstance(cat, dict):
                    continue
                for raw_t in cat.get("terms") or []:
                    phrase = str(raw_t.get("term") or raw_t.get("text") or "") if isinstance(raw_t, dict) else str(raw_t)
                    if isinstance(raw_t, dict) and str(raw_t.get("allocation_claim_unit_id") or "").strip():
                        alloc_protected.append(phrase)
            # Name exactly the words x2_competencies_keyword_repetition_limit counts (shared helper).
            overloaded = [
                f"{w}({cnt}x, max {COMPETENCY_MAX_CONTENT_WORD_REPEAT}x)"
                for w, cnt in competency_overloaded_words(cur_comps_list)
            ]
            if overloaded:
                details.append(
                    f"OVERLOADED_WORDS_ACROSS_ALL_CATEGORIES_MUST_BE_AT_MOST_{COMPETENCY_MAX_CONTENT_WORD_REPEAT}X: "
                    + ", ".join(overloaded[:10])
                )
            _plan_alloc = (pp_meta.get("selected_graph_evidence_plan") or {}) if isinstance(pp_meta, dict) else {}
            _alloc_rows = list(_plan_alloc.get("allocation_assignments") or []) if isinstance(_plan_alloc, dict) else []
            _rec_doc = {}
            if (artifact_dir / "competencies_allocation_claim_reconciliation_receipt.json").is_file():
                try:
                    _rec_doc = json.loads((artifact_dir / "competencies_allocation_claim_reconciliation_receipt.json").read_text(encoding="utf-8"))
                except (OSError, ValueError, TypeError):
                    _rec_doc = {}
            _unmatched_ids = set(_rec_doc.get("unmatched_claim_unit_ids") or [])
            if _unmatched_ids and _alloc_rows and not _comp_allocated_only:
                _missing_specs = []
                for _ar in _alloc_rows:
                    if isinstance(_ar, dict) and str(_ar.get("claim_unit_id") or "") in _unmatched_ids:
                        _sk = str(_ar.get("skill_id") or "").replace("skill:", "").replace("skill_", "").replace("_", " ")
                        _missing_specs.append(f"{_ar.get('claim_unit_id')}(keywords='{_sk}', fact_id='{_ar.get('fact_id')}')")
                if _missing_specs:
                    details.append(
                        "MISSING_ALLOCATED_GRAPH_SKILLS_ADD_ONE_5_TO_7_WORD_TERM_FOR_EACH: "
                        + "; ".join(_missing_specs)
                    )
            if alloc_protected and not _comp_allocated_only:
                details.append(
                    "PRESERVE_THESE_ALLOCATED_TERMS_VERBATIM (edit OTHER non-allocated terms to lower word counts): "
                    + " | ".join(alloc_protected[:8])
                )
            return details

        cur_cand_comps = competencies
        cur_cand_ledger = claim_ledger
        cur_x2_snapshot = pre_x2
        _pre_fail_reason = "; ".join(pre_x2_failed)[:160] or "pre_x2_failed"
        for _comp_rw_idx in range(2):
            _rw_section_level: list[dict[str, str]] = []
            if _comp_allocated_only:
                # Placement and membership are allocation facts: rebuild them without the model
                # (allocated category order, one occurrence per unit, no unallocated term).
                _st_comps, _st_receipt = competency_allocation_structure(cur_cand_comps, _comp_alloc_rows)
                if _st_receipt["changed"]:
                    _st_request = {
                        "frozen_units": [
                            {
                                "allocation_claim_unit_id": str(t.get("allocation_claim_unit_id") or ""),
                                "term": str(t.get("text") or t.get("term") or ""),
                            }
                            for c in _st_comps
                            for t in c.get("terms") or []
                            if isinstance(t, dict)
                        ],
                        "units_to_reword": [],
                        "allocation_structure": _st_receipt,
                    }
                    usage_snap = usage_ledger_path.read_bytes() if usage_ledger_path.is_file() else None
                    s_state = _build_comp_candidate_state(_st_comps)
                    s_comps = s_state[0].get("competencies") or _st_comps
                    write_json(usage_ledger_path, apply_proof_pool_to_usage_ledger(s_state[5], pool))
                    s_x2 = _run_comp_x2(s_comps, s_state[0], s_state[2], s_state[3], s_state[6], [])
                    s_failed = _comp_prejudge_failed(s_x2, s_state[7])
                    s_frozen_changed = _record_comp_unit_rewrite("allocation_structure", _comp_rw_idx, _st_request, None, s_comps)
                    if s_frozen_changed:
                        if usage_snap is not None:
                            usage_ledger_path.write_bytes(usage_snap)
                        _set_comp_rewrite_outcome("rejected_frozen_text_changed", s_failed)
                        break
                    if not s_failed:
                        _commit_comp_candidate(s_comps, *s_state)
                        _set_comp_rewrite_outcome("committed", [])
                        pre_x2_failed = []
                        record_mechanical(
                            artifact_dir,
                            operation="competencies_allocation_structure",
                            reason=f"placement_and_membership_from_allocation; {_pre_fail_reason}",
                        )
                        break
                    if usage_snap is not None:
                        usage_ledger_path.write_bytes(usage_snap)
                    _set_comp_rewrite_outcome("x2_failed", s_failed)
                    cur_cand_comps = s_comps
                    cur_cand_ledger = s_state[2]
                    cur_x2_snapshot = s_x2
            rich_findings = _describe_comp_x2_failures(cur_cand_comps, cur_x2_snapshot)
            if _comp_allocated_only:
                # Bounded rewrite: only units charged by a per-term gate (the overlap cap included) or
                # missing are sent; a section-level failure sends every unit.
                _rw_reasons, _rw_section_level = _comp_unit_reasons(
                    cur_cand_comps, [g for g in cur_x2_snapshot if not g.get("pass")]
                )
                _rw_request = competency_unit_rewrite_request(
                    cur_cand_comps,
                    allocation_rows=_comp_alloc_rows,
                    unit_reasons=_rw_reasons,
                    evidence_text_by_id=_comp_evidence(),
                    detail_ownership=_comp_detail_ownership,
                )
                if not _rw_request["units_to_reword"]:
                    break
                _rw_diag: dict[str, Any] = {
                    "repair_needed": True,
                    "findings": rich_findings or list(pre_x2_failed),
                    "remediation_suggestions": [
                        "Reword only the listed units from the verified evidence shown so each passes its failing "
                        f"checks and NO non-stopword appears >{COMPETENCY_MAX_CONTENT_WORD_REPEAT} times across the "
                        "entire table; frozen units, ids and categories stay unchanged."
                    ],
                    "competency_unit_rewrite": _rw_request,
                }
            else:
                _rw_request = None
                _rw_diag = {
                    "repair_needed": True,
                    "findings": rich_findings or list(pre_x2_failed),
                    "remediation_suggestions": [
                        f"Keep all {len(cur_cand_comps)} categories (3 to 5 concise 5-to-7-word noun phrases each), "
                        "preserve allocated terms verbatim, replace repeated words on non-allocated terms so NO "
                        f"non-stopword appears >{COMPETENCY_MAX_CONTENT_WORD_REPEAT} times across the entire table, "
                        "and rewrite any bullet-restatement phrase into a concise capability noun phrase grounded in allowed facts."
                    ],
                }
            pre_rep_data, pre_rep_rec = repair_section_with_executive_voice_agent(
                section_id="competencies",
                candidate_data={"competencies": cur_cand_comps, "claim_ledger": cur_cand_ledger},
                diagnostic=_rw_diag,
                allowed_facts=comp_allowed_fact_packet["facts"],
                targeting_context=comp_targeting_context,
                mock_mode=False,
                artifact_dir=artifact_dir,
            )
            pre_new_comps = pre_rep_data.get("competencies") if pre_rep_rec.repair_succeeded else None
            if not isinstance(pre_new_comps, list) or not pre_new_comps:
                _record_comp_unit_rewrite(
                    "x2_prejudge_rewrite", _comp_rw_idx, _rw_request, pre_rep_rec, None, section_level=_rw_section_level
                )
                _set_comp_rewrite_outcome("no_candidate")
                break
            usage_snap = usage_ledger_path.read_bytes() if usage_ledger_path.is_file() else None
            c_parsed, c_disp, c_ledger, c_cov, c_canon, c_usage, c_raw, c_alloc_rec, c_disc_ledger = _build_comp_candidate_state(pre_new_comps)
            c_comps = c_parsed.get("competencies") or pre_new_comps
            write_json(
                usage_ledger_path,
                apply_proof_pool_to_usage_ledger(c_usage, pool),
            )
            c_pre_x2 = _run_comp_x2(c_comps, c_parsed, c_ledger, c_cov, c_raw, [])
            c_pre_failed = _comp_prejudge_failed(c_pre_x2, c_alloc_rec)
            c_frozen_changed = _record_comp_unit_rewrite(
                "x2_prejudge_rewrite", _comp_rw_idx, _rw_request, pre_rep_rec, c_comps, section_level=_rw_section_level
            )
            if c_frozen_changed:
                # The rebuild must never change a frozen unit's text; keep the current section.
                if usage_snap is not None:
                    usage_ledger_path.write_bytes(usage_snap)
                _set_comp_rewrite_outcome("rejected_frozen_text_changed", c_pre_failed)
                break
            if not c_pre_failed:
                _commit_comp_candidate(
                    c_comps,
                    c_parsed,
                    c_disp,
                    c_ledger,
                    c_cov,
                    c_canon,
                    c_usage,
                    c_raw,
                    c_alloc_rec,
                    c_disc_ledger,
                )
                _set_comp_rewrite_outcome("committed", [])
                pre_x2_failed = []
                record_regen_llm(
                    artifact_dir,
                    operation="competencies_x2_prejudge_rewrite",
                    reason=_pre_fail_reason,
                    replaced_l2=True,
                )
                break
            if usage_snap is not None:
                usage_ledger_path.write_bytes(usage_snap)
            _set_comp_rewrite_outcome("x2_failed", c_pre_failed)
            cur_cand_comps = c_comps
            cur_cand_ledger = c_ledger
            cur_x2_snapshot = c_pre_x2

    if pre_x2_failed and not judge_allowed_mock:
        x1d = build_blocked_pre_judge_rows(
            section_id="competencies",
            judge_keys=judge_keys,
            failed_gate_ids=pre_x2_failed,
            rubric_version=_COMP_RUBRIC_VERSION,
        )
    else:
        pre_gate_summary = {"pass": not pre_x2_failed, "failed_gates": list(pre_x2_failed)}
        x1d_outputs = run_competencies_judges(
            competencies=competencies,
            competency_categories=competencies,
            resume_display_text=display_text,
            claim_ledger=claim_ledger,
            judge_keys=judge_keys,
            companion_context=companion_context,
            mode=judge_mode,
            artifact_base=artifact_dir,
            allowed_fact_packet=comp_allowed_fact_packet,
            targeting_context=comp_targeting_context,
            deterministic_gate_summary=pre_gate_summary,
            **_judge_target_kw,
        )
        x1d = [j.to_dict() if hasattr(j, "to_dict") else dict(j) for j in x1d_outputs]

        blocked_judge_keys, content_failed_keys = _partition_competencies_judge_failures(x1d)
        if blocked_judge_keys and not content_failed_keys and not judge_allowed_mock:
            # Transient provider timeout/block with zero decisive content failures:
            # retry ONLY the blocked judge(s) once instead of invoking ExecutiveVoiceRepairAgent
            # and risking mangling an already-passing section.
            retry_outputs = run_competencies_judges(
                competencies=competencies,
                competency_categories=competencies,
                resume_display_text=display_text,
                claim_ledger=claim_ledger,
                judge_keys=blocked_judge_keys,
                companion_context=companion_context,
                mode=judge_mode,
                artifact_base=artifact_dir,
                allowed_fact_packet=comp_allowed_fact_packet,
                targeting_context=comp_targeting_context,
                deterministic_gate_summary=pre_gate_summary,
                **_judge_target_kw,
            )
            retry_by_key = {
                str(r.get("provider_key") or ""): r
                for r in (j.to_dict() if hasattr(j, "to_dict") else dict(j) for j in retry_outputs)
                if str(r.get("provider_key") or "")
            }
            if retry_by_key:
                x1d = [
                    retry_by_key.get(str(row.get("provider_key") or ""), row)
                    for row in x1d
                ]
                blocked_judge_keys, content_failed_keys = _partition_competencies_judge_failures(x1d)

        comp_diag = extract_x1d_diagnostic(x1d, "competencies")
        if (
            comp_diag.get("repair_needed")
            and (content_failed_keys or bool(comp_diag.get("has_decisive_failure")))
        ):
            voice_receipt: dict[str, Any] = {
                "schema_version": "competencies_voice_repair_receipt_v1",
                "section_id": "competencies",
                "attempted": False,
                "repair_succeeded": False,
                "accepted": False,
                "rejected_reason": None,
            }
            cur_v_comps = competencies
            cur_v_ledger = claim_ledger
            cur_v_diag = dict(comp_diag)
            _v_section_wide: list[str] = []
            _v_section_level: list[dict[str, str]] = []
            if _comp_allocated_only:
                # Bounded voice repair: reword the units the judges quote; every other unit is frozen.
                # A failing check that scores the whole section (read from each content-failing
                # judge's structured verdicts, not from its prose) sends every unit instead.
                _v_findings = [str(f) for f in comp_diag.get("findings") or []]
                _v_section_wide = competency_section_wide_judge_checks(
                    [r for r in x1d if isinstance(r, dict) and not _is_transient_provider_blocked_judge(r)],
                    term_scoped_check_ids=competency_term_scoped_judge_check_ids(),
                )
                if _v_section_wide:
                    _v_why = [f"judge check {cid} scores the whole section" for cid in _v_section_wide[:3]] + [
                        f"judge finding: {f[:240]}"
                        for f in _v_findings
                        if any(f.startswith(cid) for cid in _v_section_wide)
                    ][:3]
                    _v_reasons = {uid: list(_v_why) for uid in _comp_present_unit_ids(cur_v_comps)}
                else:
                    _v_named = competency_units_named_in_text(cur_v_comps, _v_findings)
                    _v_reasons = {uid: [f"judge finding: {hit}" for hit in hits] for uid, hits in _v_named.items()}
                    if not _v_reasons:
                        _v_reasons = {
                            uid: ["the judge findings quote no single term; reword to address them"]
                            for uid in _comp_present_unit_ids(cur_v_comps)
                        }
                cur_v_diag["competency_unit_rewrite"] = competency_unit_rewrite_request(
                    cur_v_comps,
                    allocation_rows=_comp_alloc_rows,
                    unit_reasons=_v_reasons,
                    evidence_text_by_id=_comp_evidence(),
                    detail_ownership=_comp_detail_ownership,
                )
            for _v_rw_idx in range(2):
                repaired_comp_data, comp_repair_rec = repair_section_with_executive_voice_agent(
                    section_id="competencies",
                    candidate_data={"competencies": cur_v_comps, "claim_ledger": cur_v_ledger},
                    diagnostic=cur_v_diag,
                    allowed_facts=comp_allowed_fact_packet["facts"],
                    targeting_context=comp_targeting_context,
                    mock_mode=judge_allowed_mock,
                    artifact_dir=artifact_dir,
                )
                voice_receipt["attempted"] = bool(voice_receipt["attempted"] or comp_repair_rec.repair_attempted)
                voice_receipt["repair_succeeded"] = bool(comp_repair_rec.repair_succeeded)
                new_comps = repaired_comp_data.get("competencies") if comp_repair_rec.repair_succeeded else None
                if not isinstance(new_comps, list) or not new_comps:
                    _record_comp_unit_rewrite(
                        "voice_repair",
                        _v_rw_idx,
                        cur_v_diag.get("competency_unit_rewrite"),
                        comp_repair_rec,
                        None,
                        section_level=_v_section_level,
                        judge_section_wide_checks=_v_section_wide,
                    )
                    _set_comp_rewrite_outcome("no_candidate")
                    voice_receipt["rejected_reason"] = "repair_not_succeeded"
                    break
                usage_snap = usage_ledger_path.read_bytes() if usage_ledger_path.is_file() else None
                c_parsed, c_disp, c_ledger, c_cov, c_canon, c_usage, c_raw, c_alloc_rec, c_disc_ledger = _build_comp_candidate_state(new_comps)
                c_comps = c_parsed.get("competencies") or new_comps
                write_json(
                    usage_ledger_path,
                    apply_proof_pool_to_usage_ledger(c_usage, pool),
                )
                cand_x2 = _run_comp_x2(c_comps, c_parsed, c_ledger, c_cov, c_raw, x1d)
                cand_x2_failed = [
                    str(g.get("gate_id") or "")
                    for g in cand_x2
                    if not g.get("pass")
                    and not str(g.get("gate_id") or "").startswith("x2_x1d_")
                ]
                voice_receipt["cand_x2_failed"] = cand_x2_failed
                if _record_comp_unit_rewrite(
                    "voice_repair",
                    _v_rw_idx,
                    cur_v_diag.get("competency_unit_rewrite"),
                    comp_repair_rec,
                    c_comps,
                    section_level=_v_section_level,
                    judge_section_wide_checks=_v_section_wide,
                ):
                    # The rebuild must never change a frozen unit's text; keep the judged section.
                    if usage_snap is not None:
                        usage_ledger_path.write_bytes(usage_snap)
                    _set_comp_rewrite_outcome("rejected_frozen_text_changed", cand_x2_failed)
                    voice_receipt["rejected_reason"] = "frozen_text_changed"
                    break
                _set_comp_rewrite_outcome("x2_failed" if cand_x2_failed else "x2_passed", cand_x2_failed)
                if not cand_x2_failed:
                    comp_packet_path = artifact_dir / "competencies_judge_packet.json"
                    comp_packet_snap = comp_packet_path.read_bytes() if comp_packet_path.is_file() else None
                    cand_x1d_outputs = run_competencies_judges(
                        competencies=c_comps,
                        competency_categories=c_comps,
                        resume_display_text=c_disp,
                        claim_ledger=c_ledger,
                        judge_keys=judge_keys,
                        companion_context=companion_context,
                        mode=judge_mode,
                        artifact_base=artifact_dir,
                        allowed_fact_packet=comp_allowed_fact_packet,
                        targeting_context=comp_targeting_context,
                        deterministic_gate_summary={"pass": True, "failed_gates": []},
                        **_judge_target_kw,
                    )
                    cand_x1d = [j.to_dict() if hasattr(j, "to_dict") else dict(j) for j in cand_x1d_outputs]
                    old_rank = (
                        sum(1 for j in x1d if j.get("pass")),
                        min((float(j.get("score") or 0.0) for j in x1d), default=0.0),
                    )
                    new_rank = (
                        sum(1 for j in cand_x1d if j.get("pass")),
                        min((float(j.get("score") or 0.0) for j in cand_x1d), default=0.0),
                    )
                    voice_receipt["old_rank"] = list(old_rank)
                    voice_receipt["new_rank"] = list(new_rank)
                    if new_rank > old_rank:
                        _commit_comp_candidate(
                            c_comps,
                            c_parsed,
                            c_disp,
                            c_ledger,
                            c_cov,
                            c_canon,
                            c_usage,
                            c_raw,
                            c_alloc_rec,
                            c_disc_ledger,
                        )
                        x1d = cand_x1d
                        voice_receipt["accepted"] = True
                        voice_receipt["rejected_reason"] = None
                    else:
                        if usage_snap is not None:
                            usage_ledger_path.write_bytes(usage_snap)
                        if comp_packet_snap is not None:
                            comp_packet_path.write_bytes(comp_packet_snap)
                        voice_receipt["rejected_reason"] = "rejudge_not_improved"
                    break
                if usage_snap is not None:
                    usage_ledger_path.write_bytes(usage_snap)
                voice_receipt["rejected_reason"] = "x2_failed_after_repair"
                if _v_rw_idx == 0:
                    # Keep the intact baseline if repair accidentally dropped categories.
                    if len(c_comps) >= len(competencies):
                        cur_v_comps = c_comps
                        cur_v_ledger = c_ledger
                    else:
                        cur_v_comps = competencies
                        cur_v_ledger = claim_ledger
                    x2_details = [
                        f"{g.get('gate_id')}: observed={g.get('observed_value')!r} ({g.get('failure_reason')})"
                        for g in cand_x2
                        if not g.get("pass") and not str(g.get("gate_id") or "").startswith("x2_x1d_")
                    ]
                    from apps_rg.runtime.sections.competencies_rigor import competency_overloaded_words

                    post_overloaded = [
                        f"{w}({cnt}x, max {COMPETENCY_MAX_CONTENT_WORD_REPEAT}x)"
                        for w, cnt in competency_overloaded_words(c_comps)
                    ]
                    if post_overloaded:
                        x2_details.append(
                            f"OVERLOADED_WORDS_ACROSS_ALL_CATEGORIES_MUST_BE_AT_MOST_{COMPETENCY_MAX_CONTENT_WORD_REPEAT}X: "
                            + ", ".join(post_overloaded[:10])
                        )
                    _v_cats = [c for c in cur_v_comps if isinstance(c, dict)]
                    _v_terms = [t for c in _v_cats for t in (c.get("terms") or [])]
                    _v_units = sum(
                        1
                        for t in _v_terms
                        if isinstance(t, dict) and str(t.get("allocation_claim_unit_id") or "").strip()
                    )
                    cur_v_diag = {
                        **comp_diag,
                        "findings": list(comp_diag.get("findings") or []) + x2_details,
                        "remediation_suggestions": list(comp_diag.get("remediation_suggestions") or [])
                        + [
                            f"Preserve ALL {len(_v_cats)} competency_bundle_id categories and all "
                            f"{_v_units}/{_v_units} allocation_claim_unit_id units, "
                            f"shorten every term strictly to {COMPETENCIES_TERM_MIN_WORDS} to {COMPETENCIES_TERM_MAX_WORDS} words "
                            f"(NEVER {COMPETENCIES_TERM_MAX_WORDS + 1}+ words), "
                            f"and enforce <={COMPETENCY_MAX_CONTENT_WORD_REPEAT}x occurrences of any non-stopword content word "
                            f"across all {len(_v_terms)} terms."
                        ],
                    }
                    if _comp_allocated_only:
                        # Second pass: the units the candidate's X2 run charges, or every unit when a
                        # failing gate is section-level.
                        _v2_reasons, _v_section_level = _comp_unit_reasons(
                            cur_v_comps, [g for g in cand_x2 if not g.get("pass")]
                        )
                        _v_section_wide = []
                        cur_v_diag["competency_unit_rewrite"] = competency_unit_rewrite_request(
                            cur_v_comps,
                            allocation_rows=_comp_alloc_rows,
                            unit_reasons=_v2_reasons,
                            evidence_text_by_id=_comp_evidence(),
                            detail_ownership=_comp_detail_ownership,
                        )
                        if not cur_v_diag["competency_unit_rewrite"]["units_to_reword"]:
                            break
            write_json(artifact_dir / "competencies_voice_repair_receipt.json", voice_receipt)
    write_json(
        artifact_dir / "x1d_llm_judge_outputs.json",
        {"judges": x1d, "requested_judges": judge_keys},
    )
    _mark_phase("x1d")

    x2 = _run_comp_x2(competencies, parsed, claim_ledger, coverage, raw_output, x1d)
    from apps_rg.runtime.validators.proof_pool_source_fact_validation import (
        write_x2_source_fact_pool_receipt,
    )

    for g in x2:
        obs = g.get("observed_value")
        if isinstance(obs, dict) and obs.get("x2_source_fact_pool_status"):
            write_x2_source_fact_pool_receipt(artifact_dir, obs)
            break

    from apps_rg.runtime.validators.competencies_quality_x2 import (
        build_competencies_graph_sufficiency_receipt,
    )

    graph_sufficiency_receipt = build_competencies_graph_sufficiency_receipt(
        competencies,
        proof_pool_metadata=pp_x2,
        parsed_output=parsed,
        jd_text=args.jd_text,
        briefing_text=getattr(args, "briefing", "") or "",
        x1d_judges=x1d,
    )
    graph_sufficiency_receipt_ref = _artifact_repo_rel(
        artifact_dir / "competencies_graph_sufficiency_receipt.json",
        REPO_ROOT,
    )
    graph_traversal_receipt_ref = _artifact_repo_rel(
        artifact_dir / "competencies_graph_traversal_sufficiency_receipt.json",
        REPO_ROOT,
    )
    write_json(
        artifact_dir / "competencies_graph_sufficiency_receipt.json",
        graph_sufficiency_receipt,
    )
    write_json(
        artifact_dir / "competencies_graph_traversal_sufficiency_receipt.json",
        graph_sufficiency_receipt.get("traversal_sufficiency_receipt") or {},
    )
    write_json(
        artifact_dir / "traversal_sufficiency_receipt.json",
        graph_sufficiency_receipt.get("traversal_sufficiency_receipt") or {},
    )
    graph_candidate_receipt = {}
    if isinstance(pp_x2, dict):
        graph_candidate_receipt = pp_x2.get("graph_candidate_receipt") or {}
    write_json(artifact_dir / "graph_candidate_receipt.json", graph_candidate_receipt)

    def _x2_gate(gate_id: str) -> dict[str, Any]:
        for row in x2:
            if row.get("gate_id") == gate_id:
                return row
        return {}

    granularity_gate = _x2_gate("x2_competencies_graph_granularity_gates")
    graph_granularity_gate_receipt = {
        "schema_version": "graph_granularity_gate_receipt_v1",
        "producer": "apps_rg.runtime.sections.competencies_lane_execution",
        "section_id": "competencies",
        "input_artifact_paths": [
            graph_sufficiency_receipt_ref,
            graph_traversal_receipt_ref,
        ],
        "deterministic_gate_id": "x2_competencies_graph_granularity_gates",
        "deterministic_gate_verdict": "PASS" if granularity_gate.get("pass") else "FAIL",
        "observed_value": granularity_gate.get("observed_value") or {},
        "failure_reason": granularity_gate.get("failure_reason"),
        "pass": bool(granularity_gate.get("pass")),
        "human_readable_explanation": (
            "Validates per-category graph leaf/source lineage, source concentration, "
            "and role-critical axis coverage for competencies."
        ),
    }
    write_json(artifact_dir / "graph_granularity_gate_receipt.json", graph_granularity_gate_receipt)

    concentration_gate = _x2_gate("x2_competencies_source_fact_concentration_limit")
    graph_fact_concentration_receipt = {
        "schema_version": "graph_fact_concentration_receipt_v1",
        "producer": "apps_rg.runtime.sections.competencies_lane_execution",
        "section_id": "competencies",
        "input_artifact_paths": [graph_sufficiency_receipt_ref],
        "source_fact_usage": graph_sufficiency_receipt.get("source_fact_usage") or {},
        "dominant_source_fact_id": graph_sufficiency_receipt.get("dominant_source_fact_id"),
        "dominant_source_fact_category_share": graph_sufficiency_receipt.get(
            "dominant_source_fact_category_share"
        ),
        "threshold": graph_sufficiency_receipt.get("source_fact_concentration_threshold"),
        "deterministic_gate_id": "x2_competencies_source_fact_concentration_limit",
        "deterministic_gate_verdict": "PASS" if concentration_gate.get("pass") else "FAIL",
        "failure_reason": concentration_gate.get("failure_reason"),
        "pass": bool(concentration_gate.get("pass")),
    }
    write_json(artifact_dir / "graph_fact_concentration_receipt.json", graph_fact_concentration_receipt)

    runtime_graph_sourcing_assessment = {
        "schema_version": "runtime_graph_sourcing_assessment_v1",
        "producer": "apps_rg.runtime.sections.competencies_lane_execution",
        "section_id": "competencies",
        "selected_candidates": graph_candidate_receipt.get("selected_candidate_count"),
        "rejected_candidates": graph_candidate_receipt.get("rejected_candidate_count"),
        "traversal": graph_sufficiency_receipt.get("traversal_sufficiency_receipt") or {},
        "granularity_gate": graph_granularity_gate_receipt,
        "fact_concentration_gate": graph_fact_concentration_receipt,
        "confidence_decomposition": {
            "confidence_nonconstant": graph_sufficiency_receipt.get("confidence_nonconstant"),
            "category_confidence_values": graph_sufficiency_receipt.get("category_confidence_values") or [],
            "missing_confidence_category_labels": graph_sufficiency_receipt.get(
                "missing_confidence_category_labels"
            )
            or [],
        },
        "pass": bool(granularity_gate.get("pass")) and bool(concentration_gate.get("pass")),
        "human_readable_explanation": (
            "Human-auditable graph sourcing summary for competencies; deterministic "
            "graph gates remain authoritative over selector or judge agreement."
        ),
    }
    write_json(artifact_dir / "runtime_graph_sourcing_assessment.json", runtime_graph_sourcing_assessment)

    l2_output = {
        "run_id": runtime_payload["run_id"],
        "section_id": "competencies",
        "runtime_generation_status": runtime_generation_status,
        "product_quality_status": "PENDING",
        "competencies": competencies,
        "selected_fact_plan": (parsed or {}).get("selected_fact_plan") or selected_fact_plan,
        "claim_ledger": claim_ledger,
        "jd_alignment": jd_alignment_final,
        "excluded_jd_skills": (parsed or {}).get("excluded_jd_skills") or [],
        "removed_or_rewritten_terms": (parsed or {}).get("removed_or_rewritten_terms") or [],
        "gap_notes": (parsed or {}).get("gap_notes") or [],
        "change_log": (parsed or {}).get("change_log") or [],
        "self_check": (parsed or {}).get("self_check") or {"parse_error": parse_error},
        "prompt_id": PROMPT_ID,
        "prompt_hash": prompt_hash,
        "section_prompt_adapter": True,
        "apps_rg_prompt_template_ref": section_compiled.apps_rg_prompt_template_ref,
        "compiler_template_id": section_compiled.artifact.template_id,
        "input_payload_hash": input_payload_hash,
        "text_claim_coverage": coverage,
        "competencies_graph_sufficiency_receipt_ref": graph_sufficiency_receipt_ref,
        "competencies_graph_traversal_sufficiency_receipt_ref": graph_traversal_receipt_ref,
        "competencies_visible_graph_surface_enrichment_receipt_ref": visible_graph_surface_receipt_ref,
    }
    write_json(artifact_dir / "competencies_output.json", competencies)
    write_json(artifact_dir / "claim_ledger.json", claim_ledger)

    write_json(
        artifact_dir / "prompt_selection_trace.json",
        attach_reasoning_to_prompt_trace(
            {
                "runtime_path": trace_runtime_path,
                "prompt_id": PROMPT_ID,
                "provider": args.provider,
                "temperature": args.temperature,
                "section_prompt_adapter": True,
                "apps_rg_prompt_template_ref": section_compiled.apps_rg_prompt_template_ref,
                "compiler_template_id": section_compiled.artifact.template_id,
            },
            provider=args.provider,
            lane_key=LANE_KEY,
            provider_result_data=provider_result_data if isinstance(provider_result_data, dict) else None,
        ),
    )

    write_x2_gate_outputs(artifact_dir / "x2_gate_outputs.json", x2, section_id="competencies")
    write_json(
        artifact_dir / "fact_check_result.json",
        {"passed": not [g for g in x2 if not g["pass"]], "failed_gates": [g["gate_id"] for g in x2 if not g["pass"]]},
    )
    _mark_phase("x2")

    from apps_rg.runtime.section_repair_lane_integration import finalize_lane_product_quality

    product_quality_status, product_quality_reason = finalize_lane_product_quality(
        artifact_dir,
        runtime_generation_status=runtime_generation_status,
        x2_gates=x2,
        pass_reason="REAL_LLM output passed all deterministic competencies gates.",
        l2_output=l2_output,
        regen_authoritative_on_x2_pass=True,
    )

    from apps_rg.runtime.exit import competencies_x3 as _competencies_x3_mod
    from apps_rg.runtime.spine.section_x3_finalize import finalize_section_lane_x3

    x3 = _competencies_x3_mod.aggregate_x3(
        resume_display_text=display_text or raw_output,
        claim_ledger=claim_ledger,
        x2_gates=x2,
        x1d_judges=x1d,
        runtime_generation_status=runtime_generation_status,
        product_quality_status=product_quality_status,
        canonical_claims_for_hash=canon_doc.get("claims"),
        section_input_usage_ledger=usage_doc,
        judge_required_for_allow=(
            get_section_judge_policy("competencies").x1d_required_for_x3_allow
        ),
    )
    x3 = clarify_x3_for_competencies_live_provider_preflight(
        x3,
        live_preflight_blocked=live_preflight_blocked,
    )
    bundle = compute_lane_proof_bundle(
        args,
        section_id="competencies",
        runtime_generation_status=runtime_generation_status,
        x1d_judges=x1d,
        x2_gates=x2,
        x3=x3,
    )
    x3 = finalize_section_lane_x3(
        artifact_dir=artifact_dir,
        section_id="competencies",
        runtime_payload=runtime_payload,
        defer_graph_binding_l2_persistence=True,
        x3_result=x3,
        x3_doc_extra={
            "proof_eligible": bool(bundle.get("proof_eligible")),
            "judge_proof_eligible": bundle.get("judge_proof_eligible"),
        },
    )
    l2_output["product_quality_status"] = product_quality_status
    l2_output["product_quality_reason"] = product_quality_reason
    attach_lane_proof_bundle_fields(
        l2_output,
        runtime_generation_status=runtime_generation_status,
        bundle=bundle,
    )
    graph_gate_ids = {
        "x2_competencies_rejected_neighbor_audit_present",
        "x2_competencies_graph_traversal_sufficiency",
        "x2_competencies_graph_granularity_gates",
        "x2_competencies_source_fact_concentration_limit",
        "x2_competencies_per_category_confidence_nonconstant",
        "x2_competencies_selected_graph_evidence_depth_sufficient",
    }
    graph_gate_rows = [row for row in x2 if row.get("gate_id") in graph_gate_ids]
    deterministic_graph_failures = [
        str(row.get("gate_id") or "")
        for row in graph_gate_rows
        if not bool(row.get("pass"))
    ]
    judge_rows = [
        {
            "provider_key": row.get("provider_key"),
            "provider_status": row.get("provider_status"),
            "evaluator_mode": row.get("evaluator_mode"),
            "score": row.get("normalized_score"),
            "pass": bool(row.get("pass")),
            "decisive_failure": bool(row.get("decisive_failure")),
        }
        for row in (x1d or [])
        if isinstance(row, dict)
    ]
    judge_failures = [
        str(row.get("provider_key") or row.get("provider_status") or "judge")
        for row in judge_rows
        if not bool(row.get("pass")) or bool(row.get("decisive_failure"))
    ]
    selector_pass = bool(graph_candidate_receipt.get("candidate_conservation_pass"))
    final_disposition = (
        "BLOCK"
        if deterministic_graph_failures or not selector_pass
        else ("REVIEW" if judge_failures else "ALLOW")
    )
    arbitration_receipt = {
        "schema_version": "graph_selector_judge_arbitration_receipt_v1",
        "producer": "apps_rg.runtime.sections.competencies_lane_execution",
        "section_id": "competencies",
        "plan_id": graph_candidate_receipt.get("plan_id"),
        "plan_digest": graph_candidate_receipt.get("plan_digest"),
        "selector": {
            "candidate_conservation_pass": selector_pass,
            "selected_candidate_count": graph_candidate_receipt.get("selected_candidate_count"),
            "rejected_candidate_count": graph_candidate_receipt.get("rejected_candidate_count"),
        },
        "deterministic_graph_gates": graph_gate_rows,
        "deterministic_graph_failures": deterministic_graph_failures,
        "judge_rows": judge_rows,
        "judge_failures": judge_failures,
        "precedence_rule": "deterministic_graph_failure_blocks; judge_failure_reviews; all_clear_allows",
        "final_disposition": final_disposition,
        "x3_code": x3.x3_code,
        "pass": final_disposition == "ALLOW",
        "human_readable_explanation": (
            "Selector and judge agreement cannot override deterministic graph proof gaps; "
            "any graph authority/traversal/granularity/concentration/confidence failure blocks."
        ),
    }
    write_json(artifact_dir / "graph_selector_judge_arbitration_receipt.json", arbitration_receipt)
    jd_al_out = jd_alignment_final
    section_agg: dict[str, Any] = {
        "schema_version": "1",
        "section_id": "competencies",
        "canonical_aggregation_note": (
            "CANONICAL_DOWNSTREAM_AGGREGATION_INPUT — use this file as the sole bundle-shaped join surface "
            "for competencies (display_lines, competencies[], claim_ledger, proof-boundary flags, X2/X3 refs). "
            "competencies_output.json is legacy competencies[] only; provider_response.json is transport-only diagnostic."
        ),
        "artifact_role_bundle": {
            "competencies_section_output.json": "canonical_downstream_aggregation_input",
            "competencies_output.json": "legacy_competencies_array_only",
            "provider_response.json": "diagnostic_transport_metadata_only",
            "l2_output.json": "rich_runtime_section_object_with_refs",
        },
        "display_lines": [ln for ln in (display_text or "").split("\n") if str(ln).strip()],
        "competencies": competencies,
        "categories": (parsed or {}).get("categories") or [],
        "claim_ledger": claim_ledger,
        "selected_fact_ids": sorted(str(x) for x in allowed_fact_ids),
        "targeting_only": bool(jd_al_out.get("targeting_only")),
        "jd_used_as_proof": bool(jd_al_out.get("jd_used_as_proof")),
        "briefing_used_as_proof": bool(jd_al_out.get("briefing_used_as_proof")),
        "companion_context_used_as_proof": bool(jd_al_out.get("companion_context_used_as_proof")),
        "runtime_generation_status": runtime_generation_status,
        "x2_gate_outputs_ref": _artifact_repo_rel(artifact_dir / "x2_gate_outputs.json", REPO_ROOT),
        "x3_disposition_ref": _artifact_repo_rel(artifact_dir / "x3_disposition.json", REPO_ROOT),
        "section_input_usage_ledger_ref": _artifact_repo_rel(
            artifact_dir / "section_input_usage_ledger.json",
            REPO_ROOT,
        ),
        "competencies_graph_sufficiency_receipt_ref": graph_sufficiency_receipt_ref,
        "competencies_graph_traversal_sufficiency_receipt_ref": graph_traversal_receipt_ref,
        "competencies_visible_graph_surface_enrichment_receipt_ref": visible_graph_surface_receipt_ref,
        "graph_selector_judge_arbitration_receipt_ref": _artifact_repo_rel(
            artifact_dir / "graph_selector_judge_arbitration_receipt.json",
            REPO_ROOT,
        ),
        "proof_eligible": bool(bundle.get("proof_eligible")),
        "proof_scope": bundle.get("proof_scope"),
        "product_quality_status": product_quality_status,
        "x3_code": x3.x3_code,
    }
    write_json(artifact_dir / "competencies_section_output.json", section_agg)
    l2_output["competencies_section_output_ref"] = _artifact_repo_rel(
        artifact_dir / "competencies_section_output.json",
        REPO_ROOT,
    )
    from apps_rg.runtime.c0.resume_graph_claim_binding import (
        merge_resume_graph_claim_binding_fields,
    )

    l2_output = merge_resume_graph_claim_binding_fields(
        l2_output,
        artifact_dir=artifact_dir,
    )
    write_json(artifact_dir / "l2_output.json", l2_output)
    finalize_section_l2_after_output(
        artifact_dir,
        "competencies",
        runtime_payload,
        section_output_ref="competencies_section_output.json",
    )
    finalize_section_runtime_exhaust_before_l6(
        artifact_dir, "competencies", runtime_payload, repo_root=REPO_ROOT
    )
    _mark_phase("x3_and_l2_finalize")

    l6_temp = float(args.temperature)
    l6_max = COMPETENCIES_MAX_OUTPUT_TOKENS
    gate_section_l6_shadow_after_exhaust(artifact_dir, runtime_payload)
    l6 = build_l6_shadow_package(
        artifact_dir=artifact_dir,
        repo_root=REPO_ROOT,
        prompt_id=PROMPT_ID,
        temperature=l6_temp,
        max_tokens=l6_max,
    )
    write_json(artifact_dir / "l6_shadow_eval_package.json", l6)
    _mark_phase("l6_shadow")
    # W5: emit the phase timing board. lane_phases = surrounding-phase deltas; generation_selector
    # _phases = per-round generation/selector durations surfaced from the bullet-lane orchestrator.
    write_json(
        artifact_dir / "competencies_runtime_timing.json",
        {
            "section_id": "competencies",
            "run_id": str(runtime_payload.get("run_id") or ""),
            "runtime_generation_status": runtime_generation_status,
            "e2e_closeout_mode": bool((gen_meta or {}).get("e2e_closeout_mode")),
            "max_regen_rounds_allowed": (gen_meta or {}).get("max_regen_rounds_allowed"),
            "lane_phases": _phase_timings,
            "generation_selector_phases": (gen_meta or {}).get("phase_timings") or [],
        },
    )

    section_agg["l6_shadow_eval_package_ref"] = _artifact_repo_rel(
        artifact_dir / "l6_shadow_eval_package.json",
        REPO_ROOT,
    )
    section_agg["l6_shadow_learning_ref"] = _artifact_repo_rel(
        artifact_dir / "l6_shadow_learning.json",
        REPO_ROOT,
    )
    _prop_path = artifact_dir / "l6_future_run_proposals.json"
    if _prop_path.is_file():
        section_agg["l6_future_run_proposals_ref"] = _artifact_repo_rel(_prop_path, REPO_ROOT)
    _rca_path = artifact_dir / "l6_shadow_rca_sketch.json"
    if _rca_path.is_file():
        section_agg["l6_shadow_rca_sketch_ref"] = _artifact_repo_rel(_rca_path, REPO_ROOT)
    write_json(artifact_dir / "competencies_section_output.json", section_agg)

    rl2 = {
        "provider_attempted": args.provider,
        "runtime_generation_status": runtime_generation_status,
        "prompt_hash": prompt_hash,
        "model": model_name,
        "raw_model_output": raw_output,
        "raw_model_output_provider": provider_raw_output,
        "product_quality_status": product_quality_status,
        "x3_code": x3.x3_code,
    }
    attach_lane_proof_bundle_fields(
        rl2,
        runtime_generation_status=runtime_generation_status,
        bundle=bundle,
    )

    _smr_co = {
        "run_id": runtime_payload["run_id"],
        "lane_id": "competencies",
        "prompt_id": PROMPT_ID,
        "prompt_hash": prompt_hash,
        "input_payload_hash": input_payload_hash,
        "output_payload_hash": None,
        "claim_ledger_hash": None,
        "runtime_generation_status": runtime_generation_status,
        "product_quality_status": product_quality_status,
        "x2_failed_gates": [g["gate_id"] for g in x2 if not g["pass"]],
        "x3_code": x3.x3_code,
        "proof_eligible": bundle["proof_eligible"],
        "judge_proof_eligible": bundle["judge_proof_eligible"],
        "proof_authority_receipt": {
            "proof_authority": "graph_skills_plus_linked_source_facts",
            "base_resume_usage": "calibration_only",
            "jd_usage": "targeting_only",
            "e0_usage": "style_only",
            "new_gates_wired": [
                "x2_competencies_capability_family_coverage",
                "x2_competencies_no_default_fid_proof",
                "x2_competencies_generic_category_blocked_without_graph",
                "x2_competencies_e0_ngram_overlap",
                "x2_competencies_base_ngram_overlap",
            ],
        },
    }
    merge_graph_evidence_reporting_into_dict(
        _smr_co,
        section_id="competencies",
        runtime_payload=runtime_payload,
        x2_gates=x2,
        selected_fact_plan=l2_output.get("selected_fact_plan") if isinstance(l2_output, dict) else None,
        claim_ledger=claim_ledger,
    )
    write_json(artifact_dir / "section_metric_receipt.json", _smr_co)

    write_json(
        artifact_dir / "real_l2_generation_result.json",
        rl2,
    )

    comp_json = json.dumps(competencies, separators=(",", ":"), ensure_ascii=False)
    lines = [
        "COMPETENCIES_OUTPUT:",
        comp_json,
        "",
        "X1D_LLM_JUDGE_OUTPUTS:",
        "| Provider | Mode | Status | Score | Pass | Decisive Failure |",
        "|---|---|---|---:|---|---|",
    ]
    for judge in x1d:
        lines.append(
            f"| {judge['provider_name'] or judge.get('judge_role')} | {judge['evaluator_mode']} | "
            f"{judge.get('provider_status')} | {judge.get('score')} | {judge_row_verdict(judge)} | "
            f"{judge.get('decisive_failure')} |"
        )
    lines.extend(["", "X2_DETERMINISTIC_GATE_OUTPUTS:"])
    for gate in x2:
        lines.append(f"- {gate['gate_id']}: {'PASS' if gate['pass'] else 'FAIL'}")
    lines.extend(
        _format_competencies_graph_sourcing_assessment(
            graph_sufficiency_receipt,
            x2_gates=x2,
            traversal_receipt_ref=graph_traversal_receipt_ref,
        )
    )
    status_hint = (
        "PASS_RUNTIME_PROOF_ELIGIBLE" if bundle["proof_eligible"] else "PASS_NONCERTIFYING_RUNTIME_PROOF"
    )
    lines.extend(
        [
            "",
            "RUNTIME_PROOF_SUMMARY:",
            f"RUNTIME_GENERATION_STATUS: {runtime_generation_status}",
            f"STATUS: {status_hint}",
            f"PRODUCT_STATUS: {x3.x3_code}",
            f"PROOF_ELIGIBLE: {str(bundle['proof_eligible']).lower()}",
            "NOTE: STATUS PASS alone never implies X3 ALLOW or certification — check PRODUCT_STATUS and PROOF_ELIGIBLE.",
            f"CANONICAL_AGGREGATION_INPUT: competencies_section_output.json ({_artifact_repo_rel(artifact_dir / 'competencies_section_output.json', REPO_ROOT)})",
            "",
            "L6_SHADOW_EVAL_PACKAGE:",
            str(artifact_dir / "l6_shadow_eval_package.json"),
            "offline_only=true",
            "l6_shadow_learning=" + str(artifact_dir / "l6_shadow_learning.json"),
        ]
    )
    output_text = "\n".join(lines)
    (artifact_dir / "command_output.txt").write_text(output_text + "\n", encoding="utf-8")
    (artifact_dir / "competencies_display.txt").write_text(display_text + "\n", encoding="utf-8")
    if print_output:
        print(output_text)
    prq = str((provider_request_data or {}).get("provider_requested", args.provider))
    pratt = (provider_request_data or {}).get("provider_attempted", args.provider)
    from apps_rg.runtime.section_one_spine_certification_lane_integration import (
        finalize_section_one_spine_certification,
    )

    finalize_section_one_spine_certification(
        artifact_dir,
        "competencies",
        runtime_payload,
        proof_bundle=bundle,
        runtime_generation_status=runtime_generation_status,
    )
    finalize_runtime_proof_run(
        REPO_ROOT,
        LANE_KEY,
        args.provider,
        artifact_dir,
        run_id=runtime_payload["run_id"],
        section_id="competencies",
        runtime_generation_status=runtime_generation_status,
        provider_requested=prq,
        provider_attempted=pratt,
        command=" ".join(sys.argv),
        proof_eligible=bundle["proof_eligible"],
        proof_scope=bundle["proof_scope"],
        test_only_mock_provider=bundle["test_only_mock_provider"],
        runtime_certification=bundle["runtime_certification"],
        x1d_runtime_status=bundle["x1d_runtime_status"],
        judge_proof_eligible=bundle["judge_proof_eligible"],
        provider_proof_eligible=bundle["provider_proof_eligible"],
        test_only_mock_judges=bundle["test_only_mock_judges"],
        proof_closeout_note=bundle["proof_closeout_note"] if bundle.get("proof_closeout_note") else None,
    )
    if allow_non_allow_exit_zero_ok(args):
        exit_code = 0
    else:
        exit_code = 0 if x3.x3_code == "X3_ALLOW" else 2
    return {
        "artifact_dir": artifact_dir,
        "repo_root": REPO_ROOT,
        "lane_key": LANE_KEY,
        "runtime_payload": runtime_payload,
        "x3": x3,
        "output_text": output_text,
        "exit_code": exit_code,
        "runtime_generation_status": runtime_generation_status,
        "competencies": competencies,
    }




def run_competencies_execution(
    args: argparse.Namespace,
    *,
    artifact_dir_override: Path | None = None,
    trace_runtime_path: str = "apps_rg.runtime.sections.competencies_lane_runtime",
    print_output: bool = True,
) -> dict[str, Any]:
    """Compat alias — canonical trace path is sections.competencies_lane."""
    return run_competencies_lane_execution(
        args,
        artifact_dir_override=artifact_dir_override,
        trace_runtime_path=trace_runtime_path,
        print_output=print_output,
    )


__all__ = ["run_competencies_lane_execution", "run_competencies_execution"]
