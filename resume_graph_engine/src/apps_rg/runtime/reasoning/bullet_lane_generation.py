"""Bullet-pool generation: self-consistency paths + per-slot selection."""

from __future__ import annotations

from apps_rg.config.runtime_env import get_runtime_env_str
from dataclasses import replace
import copy
from datetime import datetime, timezone
import json
import os
import time
from pathlib import Path
from typing import Any, Callable

from apps_rg.runtime.core_io import write_gateway as _wg

from apps_rg.runtime.contracts.metric_lexical_primitives import IBM_HELD_FIGURE_PLACEHOLDER
from apps_rg.runtime.judges.bullet_pool_claude_selector import (
    PoolSelectionResult,
    pool_slot_rejections,
    run_claude_bullet_pool_selection,
)
from apps_rg.runtime.judges.ibm_held_source_mask import mask_ibm_held_figures
from apps_rg.runtime.providers.provider_contract import ProviderResult
from apps_rg.runtime.quality.recovery_base import WRITER_RETRY_KEY
from apps_rg.runtime.reasoning.bullet_lane_self_consistency import (
    SelfConsistencyPath,
    bullet_lane_sc_enabled,
    patch_receipt_samples_executed,
    run_provider_self_consistency_paths,
    self_consistency_path_count,
)
from apps_rg.runtime.reasoning.competencies_graph_pool import (
    COMPETENCIES_CANDIDATE_CATEGORY_COUNT,
    COMPETENCIES_FINAL_CATEGORY_COUNT,
    COMPETENCIES_MAX_CATEGORY_COUNT,
    COMPETENCIES_MIN_CATEGORY_COUNT,
    e2e_closeout_mode_active,
    evaluate_competencies_selection_quality,
    high_signal_competencies_selection_score,
    max_competencies_regen_rounds,
    min_competencies_selection_score,
    write_competencies_regen_artifact,
)
from apps_rg.runtime.reasoning.employment_bullet_pool import (
    REQUIRED_BULLET_IDS,
    EmploymentSelectionGate,
    adaptive_sc_enabled_for_lane,
    evaluate_employment_selection_quality,
    is_employment_bullet_lane,
    max_sc_path_count_for_lane,
    max_employment_regen_rounds,
    min_selection_score_for_lane,
    regen_extra_path_count_for_lane,
    sc_path_count_for_lane,
)

NormalizeFn = Callable[[dict[str, Any]], dict[str, Any]]
ParseFn = Callable[[str], tuple[dict[str, Any] | None, str]]
GOVERNED_COMPETENCIES_BASELINE_PATH_INDEX = 10_000


def _normalize_selector_paths(
    paths: list[SelfConsistencyPath],
    normalize_parsed: NormalizeFn,
) -> list[SelfConsistencyPath]:
    """Canonicalize parsed path payloads before selector ranking sees them."""
    normalized: list[SelfConsistencyPath] = []
    for path in paths:
        if isinstance(path.parsed, dict):
            normalized.append(replace(path, parsed=normalize_parsed(dict(path.parsed))))
        else:
            normalized.append(path)
    return normalized


def _selector_paths_with_governed_competencies_baseline(
    paths: list[SelfConsistencyPath],
    targeting_context: dict[str, Any] | None,
) -> list[SelfConsistencyPath]:
    """Add a non-provider candidate path containing the eight governed bundles.

    Provider self-consistency paths remain the source of model-authored variants.
    This baseline guarantees that stochastic generation cannot make a required
    graph bundle absent from the selector's candidate universe. It does not
    auto-authorize the rows: selector completion still requires deterministic
    graph/fact support and final X1D/X2/X3 evaluation remains unchanged.
    """
    candidates = list(
        (targeting_context or {}).get("governed_required_bundle_candidates") or []
    )
    if not candidates:
        return list(paths)
    parsed = {
        "categories": copy.deepcopy(candidates),
        "competencies": copy.deepcopy(candidates),
        "claim_ledger": [],
        "candidate_origin": "governed_required_bundle_baseline",
    }
    baseline = SelfConsistencyPath(
        path_index=GOVERNED_COMPETENCIES_BASELINE_PATH_INDEX,
        temperature=0.0,
        runtime_generation_status="GOVERNED_GRAPH_BASELINE",
        raw_output="",
        parsed=parsed,
        parse_error="",
        provider_result=None,
    )
    return [*paths, baseline]


SELECTOR_EMPTY_BLOCK_REASON = "selector_returned_no_candidates_above_threshold"


def truthful_block_reason(
    result: ProviderResult | None,
    runtime_generation_status: str,
    parse_error: str,
) -> str:
    """Truthful block reason that does NOT claim 'provider blocked' when the provider actually
    produced output (REAL_LLM).

    E2E-09/10: an empty selector result or a parse failure on REAL_LLM output was being labeled
    'provider blocked', which is false — the provider succeeded; the block is downstream
    (selector returned no candidates above threshold, or JSON parse failed).
    """
    if result is not None and getattr(result, "exact_provider_error", None):
        return str(result.exact_provider_error)
    status = str(runtime_generation_status or "").upper()
    if status == "REAL_LLM":
        return str(parse_error or "") or "selector_returned_no_candidates_or_parse_failed"
    return str(parse_error or "") or "provider blocked"


def summarize_selector_emptiness(*, pool: PoolSelectionResult, gate: Any) -> dict[str, Any]:
    """Detect an empty bullet/competency selection and capture the sub-threshold scores so a
    downstream block is truthful and the < 0.72 selector scores are observable (W5 containment).

    Returns meta fields (not a control-flow change): ``selector_empty`` flags the empty case,
    ``selector_block_reason`` names it, ``subthreshold_scores`` records the scores that failed
    the gate so the deferred content-quality follow-up has data.
    """
    selections = list(getattr(pool, "selections", []) or [])
    selection_mode = str(getattr(pool, "selection_mode", "") or "")
    bullets_in_merged = int(getattr(gate, "bullets_in_merged", 0) or 0)
    empty = (not selections) or bullets_in_merged == 0 or selection_mode == "fallback_empty"
    subthreshold_scores: list[float] = []
    for s in selections:
        if isinstance(s, dict) and s.get("score") is not None:
            try:
                subthreshold_scores.append(round(float(s.get("score") or 0.0), 4))
            except (TypeError, ValueError):  # guardian: allow-silent-swallow -- non-numeric score is skipped, not fatal
                continue
    out: dict[str, Any] = {
        "selector_empty": bool(empty),
        "selector_selection_mode": selection_mode,
        "selector_bullets_in_merged": bullets_in_merged,
        "selector_selection_count": len(selections),
        "selector_subthreshold_scores": subthreshold_scores,
    }
    if empty:
        out["selector_block_reason"] = SELECTOR_EMPTY_BLOCK_REASON
    return out


EMPTY_SELECTION_SHORT_CIRCUIT_BYPASS_ENV = "APPS_RG_EMPTY_SELECTION_SHORT_CIRCUIT_BYPASS"
EMPTY_SELECTION_MIN_BULLETS_ENV = "APPS_RG_EMPTY_SELECTION_MIN_BULLETS"
EMPTY_SELECTION_REASON_PREFIX = "EMPTY_SELECTION_PRE_X2"


def empty_selection_min_bullets() -> int:
    """Short-circuit floor: merged-bullet count below this fires SEAM B (default 1 = empty
    only; raiseable toward FINAL_BULLET_COUNT via env)."""
    raw = get_runtime_env_str(EMPTY_SELECTION_MIN_BULLETS_ENV, "1").strip()
    try:
        return max(0, int(raw))
    except ValueError:
        return 1


def _count_validity_rejections(artifact_dir: Path | None, *, reason: str) -> int:
    """Count one typed candidate rejection from the validity receipt (fail-soft)."""
    if artifact_dir is None:
        return 0
    path = artifact_dir / "bullet_pool_candidate_validity.json"
    if not path.is_file():
        return 0
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        return 0
    count = 0
    for path_row in doc.get("paths") or [] if isinstance(doc, dict) else []:
        if not isinstance(path_row, dict):
            continue
        for rej in path_row.get("rejections") or []:
            if isinstance(rej, dict) and str(rej.get("reason") or "") == reason:
                count += 1
    return count


def _count_entailment_exclusions(artifact_dir: Path | None) -> int:
    """numeric_token_not_entailed exclusions across all rounds of the SEAM A receipt (fail-soft)."""
    if artifact_dir is None:
        return 0
    from apps_rg.runtime.reasoning.bullet_fact_entailment import ENTAILMENT_RECEIPT_FILENAME

    path = artifact_dir / ENTAILMENT_RECEIPT_FILENAME
    if not path.is_file():
        return 0
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        return 0
    total = 0
    for round_doc in doc.get("rounds") or [] if isinstance(doc, dict) else []:
        if isinstance(round_doc, dict):
            try:
                total += int(round_doc.get("excluded_total") or 0)
            except (TypeError, ValueError):
                continue
    return total


def should_short_circuit_empty_selection(
    gen_meta: dict[str, Any] | None,
    bullets: list[Any] | None,
    runtime_generation_status: str,
    *,
    artifact_dir: Path | None = None,
) -> tuple[bool, str]:
    """W4.4 (G16): pre-X2 empty-selection short-circuit predicate + single true-reason string.

    Fires ONLY when ALL hold: the provider genuinely produced output
    (``runtime_generation_status == "REAL_LLM"`` — provider-BLOCKED runs keep today's
    path), the run is employment-pool generation, the merged bullet count is below
    ``APPS_RG_EMPTY_SELECTION_MIN_BULLETS`` (default 1 = empty only), and the
    ``APPS_RG_EMPTY_SELECTION_SHORT_CIRCUIT_BYPASS`` kill-switch is off. The reason names
    the true causes (pool/selection counts + per-filter exclusion counts + missing slots)
    so one honest blocking row replaces the ~15-gate X2 cascade. Pure aside from the
    fail-soft optional receipt reads under ``artifact_dir``.
    """
    from apps_rg.runtime.reasoning.employment_bullet_pool import is_employment_pool_generation

    if get_runtime_env_str(EMPTY_SELECTION_SHORT_CIRCUIT_BYPASS_ENV, "").strip() == "1":
        return False, ""
    if str(runtime_generation_status or "").upper() != "REAL_LLM":
        return False, ""
    if not is_employment_pool_generation(gen_meta):
        return False, ""
    merged_count = len(bullets or [])
    if merged_count >= empty_selection_min_bullets():
        return False, ""

    meta = gen_meta or {}
    gate = dict(meta.get("selection_gate") or {})
    min_score = float(meta.get("min_selection_score") or 0.0)
    scores = [s for s in (meta.get("selector_subthreshold_scores") or []) if isinstance(s, (int, float))]
    below_min_score = sum(1 for s in scores if float(s) < min_score)
    slots_missing = [str(x) for x in (gate.get("slots_missing") or [])]
    reason = (
        f"{EMPTY_SELECTION_REASON_PREFIX}: "
        f"paths={int(meta.get('total_paths_executed') or 0)} "
        f"selections={int(meta.get('claude_selection_count') or 0)} "
        f"merged={merged_count}; "
        f"excluded_by=[source_fact_id_not_allowed:{_count_validity_rejections(artifact_dir, reason='source_fact_id_not_allowed')}, "
        f"experience_bullet_evidence_density_required:{_count_validity_rejections(artifact_dir, reason='experience_bullet_evidence_density_required')}, "
        f"numeric_token_not_entailed:{_count_entailment_exclusions(artifact_dir)}, "
        f"below_min_score:{below_min_score}]; "
        f"slots_missing=[{', '.join(slots_missing)}]"
    )
    return True, reason


def _write_employment_regen_artifact(artifact_dir: Path, doc: dict[str, Any]) -> None:
    path = artifact_dir / "employment_bullet_regen.json"
    prior: list[dict[str, Any]] = []
    if path.is_file():
        try:
            loaded = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(loaded.get("rounds"), list):
                prior = loaded["rounds"]
        except (json.JSONDecodeError, OSError):
            prior = []
    _wg.write_text(
        path,
        json.dumps(
            {
                "schema_version": "employment_bullet_regen.v2",
                "artifact_contract": "bounded_round_receipt",
                "rounds": prior + [doc],
            },
            indent=2,
            ensure_ascii=False,
        )
        + "\n",
        encoding="utf-8",
    )


def bullet_retry_note(
    *,
    section_lane: str,
    paths: list[SelfConsistencyPath],
    pool: PoolSelectionResult,
    gate: EmploymentSelectionGate,
    required_bullet_ids: tuple[str, ...],
    targeting_context: dict[str, Any] | None,
    overlap_diagnostic: str = "",
) -> str:
    """What the next draft is told about the last one: each slot without a winner, its last text, the check that
    refused it and what was missing.

    The recovery draft used to get the first prompt again, unchanged, and made the same mistake: bul_slalom_004 was
    refused twice for the same missing element. Drafts, reasons and diagnostics pass the section's held-figure mask
    first: a draft that states a held figure would otherwise hand it back to the writer.
    """

    def shown(text: str, source_id: str = section_lane) -> str:
        return str(mask_ibm_held_figures(text, source_id=source_id, section_id=section_lane))

    rejected = pool_slot_rejections(paths, required_bullet_ids=required_bullet_ids, targeting_context=targeting_context)
    rationale = {
        str(row.get("bullet_id") or ""): f"the selector scored it {row.get('score')}: {row.get('rationale')}"
        for row in pool.selections
        if row.get("path_index") is not None and row.get("rationale")
    }
    last_text: dict[str, str] = {}
    for path in paths:
        for bullet in (path.parsed or {}).get("bullets") or ():
            if isinstance(bullet, dict) and str(bullet.get("bullet_text") or "").strip():
                last_text[str(bullet.get("bullet_id") or "")] = " ".join(str(bullet["bullet_text"]).split())
    lines = [
        f"- section: a draft could not be read as JSON: {shown(path.parse_error)[:300]}"
        for path in paths[-1:]
        if path.parsed is None and path.parse_error
    ]
    failed = dict.fromkeys((*gate.slots_missing, *gate.slots_below_threshold, *gate.slots_missing_source_fact_ids))
    for slot in failed:
        why = [*rejected.get(slot, ()), *([rationale[slot]] if slot in rationale else ())]
        if not why:
            why = ["no draft of this slot was selected" if slot in last_text else "the draft held no bullet for this slot"]
        reasons, draft = " | ".join(why), last_text.get(slot, "")
        lines.append(f"- {slot}: " + shown(reasons, slot)[:600])
        if draft:
            lines.append(f'    last draft: "{shown(draft, slot)}"')
        if shown(draft, slot) != draft or shown(reasons, slot) != reasons:
            lines.append(
                f"    the last draft used a held figure, shown here as {IBM_HELD_FIGURE_PLACEHOLDER}: state no held "
                "figure, in digits or in words"
            )
    if gate.duplicate_source_fact_ids:
        lines.append(f"- section: more than one bullet cites {', '.join(gate.duplicate_source_fact_ids)}")
    if overlap_diagnostic:
        lines.append(f"- section overlap check: {shown(overlap_diagnostic)[:600]}")
    if not lines:
        lines.append(f"- section: the selection held {gate.bullets_in_merged} of {gate.final_bullet_count} bullets")
    return (
        "RETRY: the last draft did not fill this section. What failed, by slot:\n"
        + "\n".join(lines)
        + "\nReturn the whole section again under every rule above. Fix exactly what each line names from that slot's "
        "own evidence, and never add a result, figure or tool its evidence does not state."
    )


def _generate_employment_bullet_lane(
    *,
    section_lane: str,
    provider_payload: dict[str, Any],
    parse_model_json: ParseFn,
    normalize_parsed: NormalizeFn,
    artifact_dir: Path | None,
    run_id: str | None,
    temperature_bounds: tuple[float, float],
    base_temperature: float | None,
    required_bullet_ids: tuple[str, ...],
    targeting_context: dict[str, Any] | None,
    judge_mode: str,
    provider_profile: str | None,
) -> tuple[ProviderResult | None, str, dict[str, Any] | None, str, dict[str, Any]]:
    from apps_rg.runtime.reasoning.bullet_pool_sync_helpers import resolve_employment_lane_sc_budgets
    min_score = min_selection_score_for_lane(section_lane)
    initial_path_count, max_path_count, adaptive_sc, configured_max_regen, max_regen = resolve_employment_lane_sc_budgets(
        section_lane=section_lane, targeting_context=targeting_context, judge_mode=judge_mode,
        sc_path_count_fn=sc_path_count_for_lane, max_sc_path_count_fn=max_sc_path_count_for_lane,
        adaptive_sc_fn=adaptive_sc_enabled_for_lane, max_regen_fn=max_employment_regen_rounds,
    )
    all_paths: list[SelfConsistencyPath] = []
    last_result: ProviderResult | None = None
    pool: PoolSelectionResult | None = None
    gate = evaluate_employment_selection_quality(
        section_lane=section_lane, required_bullet_ids=required_bullet_ids,
        selections=[], merged_parsed={}, min_score=min_score,
    )
    regen_round = 0
    stop_reason = ""
    expansion_events: list[dict[str, Any]] = []
    last_overlap_diagnostic = ""
    retry_note = ""
    draft_payload = provider_payload

    while True:
        if regen_round == 0:
            sample_fast_path = (
                judge_mode != "mocked"
                and get_runtime_env_str("APPS_RG_SAMPLE_FAST_PATH", "0").strip().lower() in ("1", "true", "yes")
            )
            requested_batch = 1 if sample_fast_path else initial_path_count
            batch = requested_batch
            batch_reason = "sample_1_fast_path" if sample_fast_path else "initial"
        elif regen_round == 1 and gate.slots_missing and max_regen == 0:
            requested_batch = 1
            batch = 1
            batch_reason = "missing_slot_single_path_recovery"
        elif adaptive_sc:
            requested_batch = regen_extra_path_count_for_lane(section_lane)
            remaining_budget = max(0, max_path_count - len(all_paths))
            batch = min(requested_batch, remaining_budget)
            batch_reason = "slot_coverage_or_min_score_failed"
        else:
            requested_batch = regen_extra_path_count_for_lane(section_lane)
            batch = requested_batch
            batch_reason = "regen"

        if batch <= 0:
            stop_reason = "path_budget_exhausted"
            break

        if pool is not None:
            retry_note = bullet_retry_note(
                section_lane=section_lane,
                paths=all_paths,
                pool=pool,
                gate=gate,
                required_bullet_ids=required_bullet_ids,
                targeting_context=targeting_context,
                overlap_diagnostic=last_overlap_diagnostic,
            )
            draft_payload = {
                **provider_payload,
                WRITER_RETRY_KEY: True,
                "messages": [*(provider_payload.get("messages") or ()), {"role": "user", "content": retry_note}],
            }

        new_paths, last_result = run_provider_self_consistency_paths(
            section_lane=section_lane,
            provider_payload=draft_payload,
            parse_model_json=parse_model_json,
            artifact_dir=artifact_dir,
            run_id=run_id,
            temperature_bounds=temperature_bounds,
            base_temperature=base_temperature,
            path_count=batch,
            path_index_start=len(all_paths),
            append_artifacts=regen_round > 0,
            provider_profile=provider_profile,
        )
        new_paths = _normalize_selector_paths(new_paths, normalize_parsed)
        all_paths.extend(new_paths)
        if regen_round > 0:
            expansion_events.append(
                {
                    "regen_round": regen_round,
                    "reason": batch_reason,
                    "requested_batch_paths": requested_batch,
                    "batch_paths": batch,
                    "total_paths_after_batch": len(all_paths),
                    "slots_below_threshold_before_batch": list(gate.slots_below_threshold),
                    "slots_missing_before_batch": list(gate.slots_missing),
                }
            )

        regen_note = ""
        if regen_round > 0 and (not gate.ok or last_overlap_diagnostic):
            failed = list(gate.slots_below_threshold) + list(gate.slots_missing)
            regen_note = (
                "REGEN ROUND: prior selection did not meet minimum score, slot coverage, or overlap bounds. "
                f"Re-score pool including new paths. Slots needing stronger winners: {', '.join(failed) or 'overlap_conflict'}. "
                f"Overlap diagnostic: {last_overlap_diagnostic or 'none'}. "
                f"Only select variants with score >= {min_score:.2f} and passes=true and zero repeated signature terms or numbers."
            )

        pool = run_claude_bullet_pool_selection(
            section_id=section_lane,
            slot_kind="bullets",
            paths=all_paths,
            required_bullet_ids=required_bullet_ids,
            targeting_context=targeting_context,
            artifact_dir=artifact_dir,
            mode=judge_mode,
            min_score_threshold=min_score,
            regen_note=regen_note,
        )
        gate = evaluate_employment_selection_quality(
            section_lane=section_lane,
            required_bullet_ids=required_bullet_ids,
            selections=pool.selections,
            merged_parsed=pool.merged_parsed,
            min_score=min_score,
        )
        from apps_rg.runtime.quality.overlap_engine import evaluate_bullets_section_overlap

        ov_rep = evaluate_bullets_section_overlap(
            (pool.merged_parsed or {}).get("bullets") or [],
            section_id=section_lane,
        )
        last_overlap_diagnostic = "" if ov_rep.passed else ov_rep.diagnostic_summary(section_id=section_lane)

        if artifact_dir is not None:
            _write_employment_regen_artifact(
                artifact_dir,
                {
                    "regen_round": regen_round,
                    "batch_paths": batch,
                    "requested_batch_paths": requested_batch,
                    "total_paths": len(all_paths),
                    "initial_path_count": initial_path_count,
                    "max_path_count": max_path_count,
                    "adaptive_sc_enabled": adaptive_sc,
                    "batch_reason": batch_reason,
                    "retry_note": retry_note,
                    "gate": gate.to_dict(),
                    "selection_mode": pool.selection_mode,
                },
            )

        if gate.ok and (ov_rep.passed or judge_mode == "mocked"):
            stop_reason = "selection_gate_passed"
            break
        if regen_round == 0 and gate.slots_missing and judge_mode != "mocked":
            regen_round += 1
            continue
        if regen_round >= max_regen:
            stop_reason = "regen_round_cap_reached"
            break
        if adaptive_sc and len(all_paths) >= max_path_count:
            stop_reason = "path_budget_exhausted"
            break
        regen_round += 1

    completed = sum(1 for p in all_paths if p.parsed is not None)
    patch_receipt_samples_executed(
        last_result,
        paths_requested=len(all_paths),
        paths_completed=completed,
    )

    assert pool is not None
    merged = normalize_parsed(dict(pool.merged_parsed))
    meta: dict[str, Any] = {
        "generation_mode": "model_employment_pool_claude_top_n_regen",
        "section_lane": section_lane,
        "initial_path_count": initial_path_count,
        "total_paths_executed": len(all_paths),
        "regen_rounds_executed": regen_round,
        "adaptive_sc_enabled": adaptive_sc,
        "max_path_count": max_path_count,
        "stop_reason": stop_reason or ("selection_gate_passed" if gate.ok else "unknown"),
        "configured_max_regen_rounds": configured_max_regen,
        "max_regen_rounds_allowed": max_regen,
        "expansion_events": expansion_events,
        "min_selection_score": min_score,
        "selection_gate": gate.to_dict(),
        "selection_mode": pool.selection_mode,
        "source_path_by_slot": pool.source_path_by_slot,
        "claude_selection_count": len(pool.selections),
        "pool_selection": {"selections": list(pool.selections)},
    }
    meta.update(summarize_selector_emptiness(pool=pool, gate=gate))
    if artifact_dir is not None:
        _wg.write_text(
            artifact_dir / "bullet_pool_selection.json",
            json.dumps(
                {
                    "selection_mode": pool.selection_mode,
                    "selections": pool.selections,
                    "source_path_by_slot": pool.source_path_by_slot,
                    "selection_gate": gate.to_dict(),
                },
                indent=2,
                ensure_ascii=False,
            )
            + "\n",
            encoding="utf-8",
        )

    raw = json.dumps(merged, sort_keys=True, separators=(",", ":"))
    return last_result, raw, merged, "", meta


def _generate_competencies_graph_pool_lane(
    *,
    provider_payload: dict[str, Any],
    parse_model_json: ParseFn,
    normalize_parsed: NormalizeFn,
    artifact_dir: Path | None,
    run_id: str | None,
    temperature_bounds: tuple[float, float],
    base_temperature: float | None,
    targeting_context: dict[str, Any] | None,
    judge_mode: str,
    provider_profile: str | None,
    single_path_override: bool = False,
) -> tuple[ProviderResult | None, str, dict[str, Any] | None, str, dict[str, Any]]:
    section_lane = "competencies"
    min_score = min_competencies_selection_score()
    all_paths: list[SelfConsistencyPath] = []
    last_result: ProviderResult | None = None
    pool: PoolSelectionResult | None = None
    gate = evaluate_competencies_selection_quality(selections=[], merged_parsed={}, min_score=min_score)
    from apps_rg.runtime.reasoning.bullet_pool_sync_helpers import resolve_competencies_lane_sc_budgets, resolve_competencies_round_batch
    regen_round = 0
    max_paths, max_regen = resolve_competencies_lane_sc_budgets(
        section_lane=section_lane, targeting_context=targeting_context, judge_mode=judge_mode,
        max_sc_path_count_fn=max_sc_path_count_for_lane, max_regen_fn=max_competencies_regen_rounds,
        single_path_override=single_path_override,
    )
    phase_timings: list[dict[str, Any]] = []
    stop_reason = ""

    while True:
        requested_batch = resolve_competencies_round_batch(
            section_lane=section_lane, regen_round=regen_round, judge_mode=judge_mode,
            sc_path_count_fn=sc_path_count_for_lane, regen_extra_fn=regen_extra_path_count_for_lane,
            single_path_override=single_path_override,
        )
        remaining_budget = max(0, max_paths - len(all_paths))
        batch = min(requested_batch, remaining_budget)
        if batch <= 0:
            stop_reason = "path_budget_exhausted"
            break
        _gen_started = datetime.now(timezone.utc).isoformat()
        _gen_t0 = time.monotonic()
        new_paths, last_result = run_provider_self_consistency_paths(
            section_lane=section_lane,
            provider_payload=provider_payload,
            parse_model_json=parse_model_json,
            artifact_dir=artifact_dir,
            run_id=run_id,
            temperature_bounds=temperature_bounds,
            base_temperature=base_temperature,
            path_count=batch,
            path_index_start=len(all_paths),
            append_artifacts=regen_round > 0,
            provider_profile=provider_profile,
        )
        phase_timings.append(
            {
                "phase": f"self_consistency_generation_round_{regen_round}",
                "started_at": _gen_started,
                "duration_s": round(time.monotonic() - _gen_t0, 4),
                "batch_paths": batch,
                "requested_batch_paths": requested_batch,
                "remaining_path_budget_before_batch": remaining_budget,
            }
        )
        new_paths = _normalize_selector_paths(new_paths, normalize_parsed)
        all_paths.extend(new_paths)

        regen_note = ""
        if regen_round > 0 and not gate.ok:
            failed = list(gate.categories_below_threshold) + list(gate.categories_missing)
            identity_issues = [
                *(f"missing_bundle:{label}" for label in gate.bundle_ids_missing),
                *(f"duplicate_bundle:{bundle_id}" for bundle_id in gate.duplicate_bundle_ids),
                *(
                    f"missing_taxonomy:{label}"
                    for label in gate.taxonomy_category_ids_missing
                ),
                *(
                    f"duplicate_taxonomy:{taxonomy_id}"
                    for taxonomy_id in gate.duplicate_taxonomy_category_ids
                ),
                *(
                    f"missing_capability_family:{family}"
                    for family in gate.missing_capability_families
                ),
            ]
            regen_note = (
                "REGEN ROUND: prior selection did not meet minimum score or category coverage. "
                f"Re-score pool including new paths. Categories needing stronger winners: {', '.join(failed)}. "
                f"Identity diversity defects: {', '.join(identity_issues) or 'none'}. "
                f"Select {COMPETENCIES_MIN_CATEGORY_COUNT}-{COMPETENCIES_MAX_CATEGORY_COUNT} categories "
                f"with score >= {min_score:.2f} and passes=true, using distinct competency_bundle_id "
                "and taxonomy_category_id values."
            )

        _sel_started = datetime.now(timezone.utc).isoformat()
        _sel_t0 = time.monotonic()
        from apps_rg.runtime.reasoning.bullet_pool_sync_helpers import build_mocked_single_path_competencies_pool
        selector_paths = _selector_paths_with_governed_competencies_baseline(all_paths, targeting_context)
        pool = (
            build_mocked_single_path_competencies_pool(all_paths, min_score=min_score)
            if (single_path_override and judge_mode == "mocked")
            else run_claude_bullet_pool_selection(
                section_id=section_lane, slot_kind="competencies", paths=selector_paths,
                required_bullet_ids=None, targeting_context=targeting_context,
                artifact_dir=artifact_dir, mode=judge_mode, min_score_threshold=min_score, regen_note=regen_note,
            )
        )
        phase_timings.append(
            {
                "phase": f"selector_round_{regen_round}",
                "started_at": _sel_started,
                "duration_s": round(time.monotonic() - _sel_t0, 4),
                "selection_mode": pool.selection_mode,
            }
        )
        gate = evaluate_competencies_selection_quality(
            selections=pool.selections,
            merged_parsed=pool.merged_parsed,
            min_score=min_score,
            required_bundle_by_family=(targeting_context or {}).get("required_competency_bundle_by_family"),
        )
        from apps_rg.runtime.quality.overlap_engine import evaluate_competencies_section_overlap

        ov_rep = evaluate_competencies_section_overlap(
            (pool.merged_parsed or {}).get("competencies")
            or (pool.merged_parsed or {}).get("categories")
            or [],
        )

        if artifact_dir is not None:
            write_competencies_regen_artifact(
                artifact_dir,
                {
                    "regen_round": regen_round,
                    "batch_paths": batch,
                    "requested_batch_paths": requested_batch,
                    "total_paths": len(all_paths),
                    "max_paths": max_paths,
                    "gate": gate.to_dict(),
                    "selection_mode": pool.selection_mode,
                },
            )

        if gate.ok and (ov_rep.passed or judge_mode == "mocked"):
            stop_reason = "selection_gate_passed"
            break
        if regen_round >= max_regen:
            stop_reason = "regen_round_cap_reached"
            break
        if len(all_paths) >= max_paths:
            stop_reason = "path_budget_exhausted"
            break
        regen_round += 1

    completed = sum(1 for p in all_paths if p.parsed is not None)
    patch_receipt_samples_executed(
        last_result,
        paths_requested=len(all_paths),
        paths_completed=completed,
    )

    assert pool is not None
    merged = normalize_parsed(dict(pool.merged_parsed))
    if pool.rejected_neighbor_audit:
        merged["competencies_rejected_neighbor_audit"] = pool.rejected_neighbor_audit
    meta: dict[str, Any] = {
        "generation_mode": "model_competencies_graph_pool_adaptive_6_8_regen",
        "section_lane": section_lane,
        "initial_path_count": 1 if single_path_override else sc_path_count_for_lane(section_lane),
        "total_paths_executed": len(all_paths),
        "regen_rounds_executed": regen_round,
        "adaptive_sc_enabled": not single_path_override,
        "single_path_mode": bool(single_path_override),
        "max_path_count": max_paths,
        "stop_reason": stop_reason or ("selection_gate_passed" if gate.ok else "unknown"),
        "min_selection_score": min_score,
        "high_signal_selection_score": high_signal_competencies_selection_score(),
        "selection_gate": gate.to_dict(),
        "selection_mode": pool.selection_mode,
        "source_path_by_slot": pool.source_path_by_slot,
        "claude_selection_count": len(pool.selections),
        "candidate_category_count": COMPETENCIES_CANDIDATE_CATEGORY_COUNT,
        "min_category_count": COMPETENCIES_MIN_CATEGORY_COUNT,
        "max_category_count": COMPETENCIES_MAX_CATEGORY_COUNT,
        "final_category_count": int(gate.categories_in_merged or COMPETENCIES_FINAL_CATEGORY_COUNT),
        "phase_timings": phase_timings,
        "e2e_closeout_mode": e2e_closeout_mode_active(),
        "max_regen_rounds_allowed": max_regen,
    }
    if pool.rejected_neighbor_audit:
        meta["competencies_rejected_neighbor_audit"] = {
            "schema_version": pool.rejected_neighbor_audit.get("schema_version"),
            "audit_status": pool.rejected_neighbor_audit.get("audit_status"),
            "candidate_label_count": pool.rejected_neighbor_audit.get("candidate_label_count"),
            "candidate_variant_count": pool.rejected_neighbor_audit.get("candidate_variant_count"),
            "selected_count": pool.rejected_neighbor_audit.get("selected_count"),
            "rejected_neighbor_count": pool.rejected_neighbor_audit.get("rejected_neighbor_count"),
        }
    meta.update(summarize_selector_emptiness(pool=pool, gate=gate))
    if artifact_dir is not None:
        if pool.rejected_neighbor_audit:
            audit_path = artifact_dir / "competencies_rejected_neighbor_audit.json"
            _wg.write_text(
                audit_path,
                json.dumps(pool.rejected_neighbor_audit, indent=2, ensure_ascii=False) + "\n",
                encoding="utf-8",
            )
            meta["competencies_rejected_neighbor_audit_ref"] = str(audit_path)
        _wg.write_text(
            artifact_dir / "bullet_pool_selection.json",
            json.dumps(
                {
                    "selection_mode": pool.selection_mode,
                    "selections": pool.selections,
                    "source_path_by_slot": pool.source_path_by_slot,
                    "selection_gate": gate.to_dict(),
                    "competencies_rejected_neighbor_audit": pool.rejected_neighbor_audit,
                },
                indent=2,
                ensure_ascii=False,
            )
            + "\n",
            encoding="utf-8",
        )

    raw = json.dumps(merged, sort_keys=True, separators=(",", ":"))
    return last_result, raw, merged, "", meta


def generate_bullet_lane_with_sc_and_claude(
    *,
    section_lane: str,
    slot_kind: str,
    provider_payload: dict[str, Any],
    parse_model_json: ParseFn,
    normalize_parsed: NormalizeFn,
    artifact_dir: Path | None = None,
    run_id: str | None = None,
    temperature_bounds: tuple[float, float] = (0.0, 0.99),
    base_temperature: float | None = None,
    required_bullet_ids: tuple[str, ...] | None = None,
    targeting_context: dict[str, Any] | None = None,
    judge_mode: str = "blocked_if_unavailable",
    use_sc_path: bool | None = None,
    provider_profile: str | None = "external_claude",
) -> tuple[ProviderResult | None, str, dict[str, Any] | None, str, dict[str, Any]]:
    """
    Returns (provider_result, raw_output, parsed, parse_error, generation_meta).

    When SC path is active: raw_output is JSON of merged selection; meta includes pool receipt.
    """
    from apps_rg.runtime.providers.section_provider_call import call_section_model_provider
    from apps_rg.runtime.sections.section_generation import tag_reasoning_lane

    sc_on = bullet_lane_sc_enabled(section_lane) if use_sc_path is None else bool(use_sc_path)
    lane = str(section_lane or "").strip().lower()
    bullet_ids = required_bullet_ids or REQUIRED_BULLET_IDS.get(lane, ())

    if lane == "competencies" and (slot_kind == "competencies" or not sc_on):
        return _generate_competencies_graph_pool_lane(
            provider_payload=provider_payload,
            parse_model_json=parse_model_json,
            normalize_parsed=normalize_parsed,
            artifact_dir=artifact_dir,
            run_id=run_id,
            temperature_bounds=temperature_bounds,
            base_temperature=base_temperature,
            targeting_context=targeting_context,
            judge_mode=judge_mode,
            provider_profile=provider_profile,
            single_path_override=not sc_on,
        )

    if not sc_on:
        meta: dict[str, Any] = {"generation_mode": "singleton", "section_lane": section_lane}
        tagged = tag_reasoning_lane(dict(provider_payload), section_lane)
        result = call_section_model_provider(
            provider_profile,
            tagged,
            artifact_dir=artifact_dir,
            run_id=run_id,
        )
        raw = result.raw_model_output or ""
        parsed, err = (None, "")
        if result.runtime_generation_status == "REAL_LLM":
            parsed, err = parse_model_json(raw)
            if parsed is not None:
                parsed = normalize_parsed(parsed)
        else:
            err = result.exact_provider_error or "provider blocked"
        return result, raw, parsed, err, meta

    if is_employment_bullet_lane(lane) and slot_kind == "bullets":
        if not bullet_ids:
            # Short-circuit 0-bullet lanes (e.g. ey_bullets consolidated into Early Career)
            raw = json.dumps({"bullets": [], "claim_ledger": [], "jd_alignment": {"targeting_only": True}})
            res = ProviderResult(
                provider_requested=provider_profile,
                provider_attempted=False,
                provider_available=True,
                exact_provider_error=None,
                runtime_generation_status="REAL_LLM",
                model="zero_bullet_consolidation",
                raw_model_output=raw,
                provider_response={"status": "zero_bullet_consolidated", "section_lane": lane},
            )
            parsed = {"bullets": [], "claim_ledger": [], "jd_alignment": {"targeting_only": True}}
            meta = {
                "generation_mode": "zero_bullet_consolidated",
                "section_lane": lane,
                "required_bullet_ids": (),
                "initial_path_count": 0,
                "total_paths_executed": 0,
                "regen_rounds_executed": 0,
                "selection_gate": "zero_bullet_pass",
                "producer_selection_gate": "zero_bullet_pass",
                "final_materialized_selection_gate": "zero_bullet_pass",
                "selection_mode": "zero_bullet_consolidated",
                "source_path_by_slot": {},
            }
            return res, raw, parsed, "", meta
        return _generate_employment_bullet_lane(
            section_lane=lane,
            provider_payload=provider_payload,
            parse_model_json=parse_model_json,
            normalize_parsed=normalize_parsed,
            artifact_dir=artifact_dir,
            run_id=run_id,
            temperature_bounds=temperature_bounds,
            base_temperature=base_temperature,
            required_bullet_ids=bullet_ids,
            targeting_context=targeting_context,
            judge_mode=judge_mode,
            provider_profile=provider_profile,
        )

    meta = {
        "generation_mode": "model_sc_claude_pool",
        "section_lane": section_lane,
    }
    paths, last_result = run_provider_self_consistency_paths(
        section_lane=section_lane,
        provider_payload=provider_payload,
        parse_model_json=parse_model_json,
        artifact_dir=artifact_dir,
        run_id=run_id,
        temperature_bounds=temperature_bounds,
        base_temperature=base_temperature,
        provider_profile=provider_profile,
    )
    paths = _normalize_selector_paths(paths, normalize_parsed)
    completed = sum(1 for p in paths if p.parsed is not None)
    patch_receipt_samples_executed(
        last_result,
        paths_requested=self_consistency_path_count(section_lane),
        paths_completed=completed,
    )
    meta["self_consistency_paths_requested"] = self_consistency_path_count(section_lane)
    meta["self_consistency_paths_completed"] = completed

    pool: PoolSelectionResult = run_claude_bullet_pool_selection(
        section_id=section_lane,
        slot_kind="bullets" if slot_kind == "bullets" else "competencies",
        paths=paths,
        required_bullet_ids=required_bullet_ids,
        targeting_context=targeting_context,
        artifact_dir=artifact_dir,
        mode=judge_mode,
    )
    merged = normalize_parsed(dict(pool.merged_parsed))
    meta.update(
        {
            "selection_mode": pool.selection_mode,
            "source_path_by_slot": pool.source_path_by_slot,
            "claude_selection_count": len(pool.selections),
        }
    )
    if artifact_dir is not None:
        _wg.write_text(
            artifact_dir / "bullet_pool_selection.json",
            json.dumps(
                {
                    "selection_mode": pool.selection_mode,
                    "selections": pool.selections,
                    "source_path_by_slot": pool.source_path_by_slot,
                },
                indent=2,
                ensure_ascii=False,
            )
            + "\n",
            encoding="utf-8",
        )

    raw = json.dumps(merged, sort_keys=True, separators=(",", ":"))
    return last_result, raw, merged, "", meta


__all__ = [
    "EMPTY_SELECTION_MIN_BULLETS_ENV",
    "EMPTY_SELECTION_REASON_PREFIX",
    "EMPTY_SELECTION_SHORT_CIRCUIT_BYPASS_ENV",
    "empty_selection_min_bullets",
    "generate_bullet_lane_with_sc_and_claude",
    "should_short_circuit_empty_selection",
]
