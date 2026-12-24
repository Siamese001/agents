"""Deterministic X2 gates for unify_bullets runtime slice."""
from __future__ import annotations

from pathlib import Path
from typing import Any

from apps_rg.runtime.contracts.writer_limits_ssot import within_section_cosine_max
from apps_rg.runtime.contracts.prompt_validator_vocab_ssot import reserved_detail_gates, resultless_bullet_slot_ids
from apps_rg.runtime.validators.executive_summary_x2 import (
    ALLOWED_MODELS,
    EM_DASH,
    FIRST_PERSON_PATTERN,
    GENERIC_FILLER,
    INLINE_SOURCE_PATTERN,
    REQUIRED_JUDGE_PROVIDERS,
    check_claim_ledger_claim_text_non_empty,
    check_json_parse_valid,
    check_judge_raw_responses_written,
    check_judge_rows_present,
    check_judge_schema_valid,
    has_jd_phrase_copy,
)
from apps_rg.runtime.validators.unify_x2 import (
    FORBIDDEN_FACT_PREFIXES,
    PROTECTED_BULLET_DEFAULT,
    REQUIRED_TOP_LEVEL,
    UNIFY_BULLET_IDS,
    UNIFY_MECHANISM_STACK_TERMS,
    UNIFY_METRIC_ANCHOR_RULES,
    X2GateResult,
    _COVERAGE_WS_RE,
    _all_source_fact_ids,
    _combined_bullet_text,
    _mechanism_dense_bullet_ids,
    _mechanism_term_hits_in_text,
    _metric_raw_values,
    _norm_claim_ws,
    _role_episode_metric_contract_active,
    _unify_metric_anchors_on_assigned_bullets,
    _unify_root_from_source_fact_ids,
    build_unify_bullets_text_claim_coverage,
    check_unify_bullets_text_claim_coverage_integrity,
)
from apps_rg.runtime.validators.unify_x2.gate_evals import (
    _eval_unify_blocked_judges,
    _eval_unify_ledger_claim_text,
    _eval_unify_plan_and_archive_overlap,
    _eval_unify_scope_and_leakage,
    _eval_unify_skill_ids_and_metric_source,
)

TEXT_COVERAGE_INTEGRITY_GATE_ID = "x2_text_claim_coverage_integrity"
UNIFY_ROLE_EPISODE_METRIC_LINEAGE_GATE_ID = "x2_unify_each_bullet_approved_metric_outcome_lineage"
UNIFY_ROLE_EPISODE_METRIC_VISIBLE_GATE_ID = "x2_unify_each_bullet_metric_outcome_surface_visible"
UNIFY_ROLE_EPISODE_METRIC_DISTRIBUTION_GATE_ID = "x2_unify_metric_outcomes_distributed_by_slot"
UNIFY_ROLE_EPISODE_GRAPH_TRAVERSAL_GATE_ID = "x2_unify_graph_traversal_sufficiency"
UNIFY_ROLE_EPISODE_GRAPH_GRANULARITY_GATE_ID = "x2_unify_graph_granularity_gates"


def run_unify_bullets_x2_gates(
    *,
    bullets: list[dict[str, Any]],
    parsed_output: dict[str, Any] | None,
    claim_ledger: list[dict[str, Any]],
    allowed_fact_ids: set[str],
    jd_text: str,
    runtime_generation_status: str,
    artifacts_dir: Path | None = None,
    provider_requested: str | None = None,
    provider_attempted: str | None = None,
    model_name: str | None = None,
    raw_output: str | None = None,
    x1d_judges: list[dict[str, Any]] | None = None,
    srfs_source_fact_slice_gate_active: bool = False,
    proof_pool_metadata: dict[str, Any] | None = None,
    proof_pool_ref: str = "",
    proof_pool_digest: str = "",
    base_resume: dict[str, Any] | None = None,
    runtime_payload: dict[str, Any] | None = None,
) -> list[X2GateResult]:
    """Run all deterministic X2 validation gates for the ``unify_bullets`` runtime slice."""
    gates: list[X2GateResult] = []

    def add(
        gate_id: str,
        passed: bool,
        observed: Any,
        threshold: Any = None,
        failure: str | None = None,
    ) -> None:
        gates.append(
            X2GateResult(
                gate_id=gate_id,
                gate_type="deterministic",
                pass_=passed,
                observed_value=observed,
                threshold=threshold,
                failure_reason=failure,
                evidence_ref=gate_id,
            )
        )

    combined = _combined_bullet_text(bullets)

    from apps_rg.runtime.c0.graph_story_authority import (
        x2_gate_base_resume_story_forbidden,
        x2_gate_graph_only_proof_pool,
    )

    graph_ok, graph_obs, graph_exp, graph_detail = x2_gate_graph_only_proof_pool(
        proof_pool_metadata, section_id="unify_bullets"
    )
    add("x2_unify_augmented_skills_graph_proof_pool_only", graph_ok, graph_obs, graph_exp, str(graph_detail))

    story_ok, story_obs, story_exp, story_detail = x2_gate_base_resume_story_forbidden(
        section_id="unify_bullets",
        parsed_output=parsed_output,
        base_resume=base_resume,
        runtime_payload=runtime_payload,
    )
    add("x2_unify_graph_only_no_base_resume_bullets", story_ok, story_obs, story_exp, str(story_detail))

    po_raw = parsed_output or {}
    missing_top_level = sorted(k for k in REQUIRED_TOP_LEVEL if k not in po_raw)
    add(
        "x2_required_top_level_json_keys",
        not missing_top_level,
        missing_top_level,
        sorted(REQUIRED_TOP_LEVEL),
        f"Missing required top-level JSON keys: {', '.join(missing_top_level)}" if missing_top_level else None,
    )

    from apps_rg.runtime.reasoning.employment_bullet_output_sanitize import (
        find_rewrite_intensity_model_violations,
    )

    intensity_violations = find_rewrite_intensity_model_violations(parsed_output=po_raw, bullets=bullets)
    add(
        "x2_unify_no_rewrite_intensity_model",
        not intensity_violations,
        intensity_violations or "absent",
        "no rewrite_distribution / rewrite_intensity fields",
        (
            f"Retired rewrite-intensity model fields present: {', '.join(intensity_violations)}"
            if intensity_violations
            else None
        ),
    )

    from apps_rg.runtime.sections.unify_bullets_graph_evidence import (
        TRACK_RANKED_SELECTION_METHOD,
        is_allowed_unify_selection_method,
        is_legacy_six_pack_ledger_order,
    )

    plan_raw, plan_facts, selection_method, ledger_ids, archive_hits = _eval_unify_plan_and_archive_overlap(
        bullets, po_raw, proof_pool_metadata
    )
    add(
        "x2_unify_track_ranked_selection_method",
        is_allowed_unify_selection_method(selection_method),
        selection_method or "(missing)",
        TRACK_RANKED_SELECTION_METHOD,
        "selected_fact_plan must use graph track-ranked allocation (not company_hint / hydrate).",
    )
    add(
        "x2_unify_not_legacy_six_pack_allocation",
        not is_legacy_six_pack_ledger_order(ledger_ids),
        ledger_ids,
        "not fact_engineering_platform_001..006 in order",
        "Proof pool reverted to legacy sorted six-pack ledger order.",
    )
    add(
        "x2_unify_no_archive_claim_verbatim",
        not archive_hits,
        archive_hits or "none",
        "max consecutive word overlap < 8 vs ledger claim_text",
        f"Bullet copies archive claim_text run: {', '.join(archive_hits)}",
    )

    ledger_text_ok, ledger_text_reason = _eval_unify_ledger_claim_text(claim_ledger)
    add(
        "x2_claim_ledger_claim_text_non_empty",
        ledger_text_ok,
        ledger_text_reason or ("ok" if ledger_text_ok else "failed"),
        "non-empty trimmed claim_text for every ledger row",
        ledger_text_reason,
    )

    allocated_unify_ids = {
        str(fact.get("fact_id") or "").split("_metric_")[0]
        for fact in plan_facts
        if isinstance(fact, dict) and str(fact.get("fact_id") or "").startswith("bul_unify_")
    }
    allocated_unify_slot_order = tuple(bid for bid in UNIFY_BULLET_IDS if bid in allocated_unify_ids) or None
    cov_gate_payload = po_raw.get("text_claim_coverage") if isinstance(po_raw.get("text_claim_coverage"), dict) else {}
    cov_ok, cov_reason = check_unify_bullets_text_claim_coverage_integrity(
        bullets=bullets,
        claim_ledger=claim_ledger,
        text_claim_coverage=cov_gate_payload,
        allowed_fact_ids=allowed_fact_ids,
        active_bullet_ids=allocated_unify_slot_order,
    )
    add(
        TEXT_COVERAGE_INTEGRITY_GATE_ID,
        cov_ok,
        cov_reason or "structural_alignment_ok",
        "matches structural rebuild",
        cov_reason,
    )
    expected_unify_count = len(allocated_unify_ids) if allocated_unify_ids else 6
    add(
        "x2_unify_bullet_count",
        len(bullets) == expected_unify_count,
        len(bullets),
        expected_unify_count,
        f"Must output exactly {expected_unify_count} bullets.",
    )

    from apps_rg.runtime.validators.bullet_line_discipline_x2 import (
        register_bullet_line_discipline_x2_gates,
    )

    register_bullet_line_discipline_x2_gates(
        add,
        bullets,
        lane_prefix="unify",
        section_id="unify_bullets",
    )

    if _role_episode_metric_contract_active(proof_pool_metadata):
        add(
            "x2_unify_protected_bullet_metrics_preserved",
            True,
            "delegated_to_role_episode_metric_outcome_contract",
            "x2_unify_each_bullet_approved_metric_outcome_lineage + x2_unify_each_bullet_metric_outcome_surface_visible",
            None,
        )
        add(
            "x2_unify_metrics_preserved",
            True,
            "delegated_to_role_episode_metric_outcome_contract",
            "slot-specific approved metric_outcome_ids visible across all bullets",
            None,
        )
        add(
            "x2_unify_metric_anchor_bullet_ownership",
            True,
            "delegated_to_role_episode_metric_outcome_contract",
            "metric_outcome_ids anchored by resolved slot->role_episode_bundle map",
            None,
        )
    else:
        protected = next((b for b in bullets if b.get("bullet_id") == PROTECTED_BULLET_DEFAULT), None)
        protected_text = (protected or {}).get("bullet_text", "")
        # The protected slot's figures are its anchor rules in Unify's slot contract.
        protected_rules = [r for r in UNIFY_METRIC_ANCHOR_RULES if r.slot_id == PROTECTED_BULLET_DEFAULT]
        metrics_ok = all(
            all(n in protected_text for n in r.needles) if r.match_all else r.needles[0] in protected_text
            for r in protected_rules
        )
        protected_figures = ", ".join(
            "-to-".join(r.needles) if r.match_all else r.needles[0] for r in protected_rules
        )
        add(
            "x2_unify_protected_bullet_metrics_preserved",
            bool(protected) and metrics_ok,
            {"bullet_id": PROTECTED_BULLET_DEFAULT, "metrics_present": metrics_ok},
            f"{protected_figures} on {PROTECTED_BULLET_DEFAULT} (legacy non-graph fallback)",
            f"Protected {PROTECTED_BULLET_DEFAULT} must preserve {protected_figures}.",
        )
        metrics_preserved = all(
            phrase in combined for phrase in ("$22M", "20%", "six months to three weeks")
        ) and ("8" in combined and "28" in combined)
        add(
            "x2_unify_metrics_preserved",
            metrics_preserved,
            combined[:200],
            "core metrics present (legacy non-graph fallback)",
            "Core metrics ($22M, 20%, 8 to 28, six months to three weeks) must appear in bullets.",
        )
        anchor_ok, anchor_fail = _unify_metric_anchors_on_assigned_bullets(bullets)
        add(
            "x2_unify_metric_anchor_bullet_ownership",
            anchor_ok,
            anchor_fail or "ok",
            f"REQUIRED_ANCHOR per {'/'.join(sorted({r.slot_id for r in UNIFY_METRIC_ANCHOR_RULES}))} (legacy non-graph fallback)",
            None if anchor_ok else f"Metric anchor ownership failed: {anchor_fail}",
        )

    dense_ids = _mechanism_dense_bullet_ids(bullets)
    mechanism_ok = len(dense_ids) <= 1
    add(
        "x2_unify_at_most_one_mechanism_dense_bullet",
        mechanism_ok,
        dense_ids or "none",
        "<=1 bullet with >=3 mechanism stack terms",
        None
        if mechanism_ok
        else "Multiple bullets carry mechanism-stack vocabulary; at most one bullet may be mechanism-dense.",
    )

    (
        scope_ok,
        source_ids,
        scope_threshold,
        scope_failure,
        serialized,
        coverage_ok,
        output_ids,
        ledger_ids,
        coverage_threshold,
        coverage_msg,
        metric_granular_ok,
    ) = _eval_unify_scope_and_leakage(
        bullets,
        parsed_output,
        po_raw,
        claim_ledger,
        allowed_fact_ids,
        proof_pool_metadata,
        plan_raw,
        plan_facts,
    )
    add("x2_unify_only_fact_scope", scope_ok, sorted(source_ids), scope_threshold, None if scope_ok else scope_failure)
    add("x2_no_ibm_fact_leakage", "bul_ibm_" not in serialized, "bul_ibm_", "absent", "IBM fact leakage detected.")
    add("x2_no_insurtech_fact_leakage", "bul_insurtech_" not in serialized, "bul_insurtech_", "absent", "InsurTech fact leakage detected.")
    add("x2_no_ey_fact_leakage", "bul_ey_" not in serialized, "bul_ey_", "absent", "EY fact leakage detected.")

    jd_copy, jd_phrase = has_jd_phrase_copy(combined, jd_text)
    add("x2_no_jd_only_claims", not jd_copy, jd_phrase or "none", "no JD copy as proof", "JD phrase copied into bullet proof.")
    add(
        "x2_claim_ledger_coverage_100",
        coverage_ok and len(claim_ledger) >= len(output_ids) and len(output_ids) >= 1,
        {"output_ids": sorted(output_ids), "ledger_roots": sorted(ledger_ids)},
        coverage_threshold,
        coverage_msg,
    )
    add(
        "x2_metric_fact_id_granularity",
        metric_granular_ok,
        len(claim_ledger),
        f"metric claims map to {'/'.join(sorted({r.slot_id for r in UNIFY_METRIC_ANCHOR_RULES}))}",
        "Metric claims lack granular source_fact_ids.",
    )
    add("x2_no_inline_source_tags", not INLINE_SOURCE_PATTERN.search(combined), "inline tags", "absent", "Inline source tags found in bullet text.")
    add("x2_no_first_person", not FIRST_PERSON_PATTERN.search(combined), "first person", "absent", "First-person pronoun found.")
    add("x2_no_em_dash", EM_DASH not in combined, "em dash", "absent", "Em dash found.")
    filler_hit = next((f for f in GENERIC_FILLER if f.lower() in combined.lower()), None)
    add("x2_no_generic_filler", filler_hit is None, filler_hit or "none", "absent", "Generic filler phrase found.")

    json_ok, json_reason = check_json_parse_valid(parsed_output, raw_output)
    add("x2_json_parse_valid", json_ok, json_reason, None, json_reason)

    provider_ok = provider_requested == provider_attempted if provider_requested else True
    add("x2_provider_requested_attempted", provider_ok, f"{provider_requested}->{provider_attempted}", "match", "Provider requested does not match attempted.")
    no_silent_mock = not (provider_requested == "external_claude" and runtime_generation_status == "MOCKED")
    add("x2_no_silent_mock_fallback", no_silent_mock, runtime_generation_status, "REAL_LLM when PROVIDER_MODEL requested", "Silent mock fallback detected.")

    from apps_rg.runtime.section_judge_policy import get_section_judge_policy

    required_judge_providers = list(get_section_judge_policy("unify_bullets").required_judge_providers)
    judges_ok, judges_reason = check_judge_rows_present(x1d_judges, required_providers=required_judge_providers)
    add("x2_x1d_required_judges_present", judges_ok, judges_reason, required_judge_providers, judges_reason)

    if x1d_judges:
        blocked_invalid = _eval_unify_blocked_judges(x1d_judges)
        add("x2_x1d_schema_valid", not blocked_invalid, blocked_invalid, [], f"Blocked judges with invalid schema: {blocked_invalid}")
    else:
        add("x2_x1d_schema_valid", False, "no judges", "present", "No X1D judges.")

    bullets_missing_skill_ids, bullets_metric_unsupported_u = _eval_unify_skill_ids_and_metric_source(
        bullets, po_raw, plan_raw, proof_pool_metadata
    )
    add(
        "x2_unify_bullet_graph_skill_node_ids_required",
        not bullets_missing_skill_ids,
        bullets_missing_skill_ids or "all_present",
        "non-empty skill_ids_used or graph_skill_node_ids per bul_unify_* in change_log",
        f"Missing skill_ids in change_log for: {bullets_missing_skill_ids}" if bullets_missing_skill_ids else None,
    )
    add(
        "x2_unify_metric_source_required",
        not bullets_metric_unsupported_u,
        bullets_metric_unsupported_u or "all_traceable",
        "metric_raw traces to plan_fact.metric_raw or approved metric_outcome_ids",
        f"Unsupported metric claims: {bullets_metric_unsupported_u}" if bullets_metric_unsupported_u else None,
    )

    from apps_rg.runtime.contracts.prompt_validator_vocab_ssot import (
        BULLET_FIGURE_STACKING_GATE_SUFFIX,
        BULLET_MAX_ABSOLUTE_OUTCOMES,
        BULLET_MAX_SAME_FIGURE_REPEATS,
        BULLET_REPEATED_OUTCOME_GATE_SUFFIX,
    )
    from apps_rg.runtime.validators.bullet_quality_floor_x2 import (
        BULLET_MAX_GERUNDS,
        check_experience_bullet_evidence_density,
        count_participial_gerunds,
        figure_stacking_failure_reason,
        figure_stacking_gate_rows,
        repeated_opening_verb_gate_row,
        repeated_outcome_failure_reason,
        run_bullet_quality_floor_gates,
    )

    sen_pass_u, sen_results_u, tech_pass_u, tech_results_u, cons_pass_u, cons_results_u = run_bullet_quality_floor_gates(
        bullets, section_id="unify_bullets"
    )
    sen_failures_u = [r.failure_reason for r in sen_results_u if r.failure_reason]
    add("x2_bullet_seniority_floor", sen_pass_u, sen_failures_u or "all_pass", "score >= 1 (strong_verb OR scale_signal + no weak_verb)", "; ".join(sen_failures_u) if sen_failures_u else None)
    tech_failures_u = [r.failure_reason for r in tech_results_u if r.failure_reason]
    add("x2_bullet_technical_specificity_floor", tech_pass_u, tech_failures_u or "all_pass", "at least one named mechanism/technology per bullet", "; ".join(tech_failures_u) if tech_failures_u else None)
    cons_failures_u = [r.failure_reason for r in cons_results_u if r.failure_reason]
    add("x2_no_generic_consulting_substitution", cons_pass_u, cons_failures_u or "all_pass", "zero consulting-speak substitution phrases per bullet", "; ".join(cons_failures_u) if cons_failures_u else None)

    gerund_violations_u = [
        {
            "bullet_id": str(b.get("bullet_id") or f"B{idx}"),
            "gerunds": g_hits,
        }
        for idx, b in enumerate(bullets, start=1)
        if isinstance(b, dict)
        and len(g_hits := count_participial_gerunds(str(b.get("bullet_text") or ""))) > BULLET_MAX_GERUNDS
    ]
    add(
        "x2_unify_bullets_bullet_gerund_rhythm_ceiling",
        not gerund_violations_u,
        gerund_violations_u or "all_within_ceiling",
        f"<= {BULLET_MAX_GERUNDS} participial -ing gerunds per bullet",
        (
            f"bullet exceeds max {BULLET_MAX_GERUNDS} participial -ing gerunds: {gerund_violations_u}"
            if gerund_violations_u
            else None
        ),
    )
    stacking_violations, repeated_outcomes = figure_stacking_gate_rows(bullets)
    add(
        f"x2_unify_bullets_{BULLET_FIGURE_STACKING_GATE_SUFFIX}",
        not stacking_violations,
        stacking_violations or "all_within_ceiling",
        f"<= {BULLET_MAX_SAME_FIGURE_REPEATS} repeats of one figure and <= {BULLET_MAX_ABSOLUTE_OUTCOMES} absolute outcomes per bullet",
        figure_stacking_failure_reason(stacking_violations) if stacking_violations else None,
    )
    add(
        f"x2_unify_bullets_{BULLET_REPEATED_OUTCOME_GATE_SUFFIX}",
        not repeated_outcomes,
        repeated_outcomes or "all_distinct",
        "each quantified outcome claimed by one bullet of the block",
        repeated_outcome_failure_reason(repeated_outcomes) if repeated_outcomes else None,
    )
    verb_row = repeated_opening_verb_gate_row("unify_bullets", bullets)
    add(verb_row["gate_id"], verb_row["pass"], verb_row["observed_value"], verb_row["threshold"], verb_row["failure_reason"])

    resultless_slots_u = resultless_bullet_slot_ids((runtime_payload or {}).get("selected_fact_plan"))
    evidence_density_results_u = [
        check_experience_bullet_evidence_density(
            str(bullet.get("bullet_id") or ""), str(bullet.get("bullet_text") or ""), resultless_slot_ids=resultless_slots_u
        )
        for bullet in bullets
        if isinstance(bullet, dict) and str(bullet.get("bullet_id") or "").startswith("bul_unify_")
    ]
    evidence_density_failures_u = [r.failure_reason for r in evidence_density_results_u if r.failure_reason]
    add(
        "x2_experience_bullet_evidence_density_required",
        not evidence_density_failures_u,
        evidence_density_failures_u or "all_pass",
        "every experience bullet has a specific action, concrete delivery detail, and bound outcome",
        "; ".join(evidence_density_failures_u) if evidence_density_failures_u else None,
    )

    from apps_rg.runtime.validators.bullet_ngram_overlap_x2 import (
        GATE_ID_BASE_RESUME,
        GATE_ID_E0_EXAMPLE,
        run_bullet_ngram_overlap_gates,
    )

    ngram_base_pass_u, ngram_base_results_u, ngram_e0_pass_u, ngram_e0_results_u = run_bullet_ngram_overlap_gates(
        bullets, section_id="unify_bullets", warn_only=True
    )
    ngram_base_violations_u = [r for r in ngram_base_results_u if r.failure_reason]
    add(
        GATE_ID_BASE_RESUME + "_unify",
        ngram_base_pass_u,
        [r.failure_reason for r in ngram_base_violations_u] or "all_below_threshold",
        f"<= {int(0.25 * 100)}% 4-gram overlap with base resume (WARN mode)",
        "; ".join(r.failure_reason for r in ngram_base_violations_u if r.failure_reason) or None,
    )
    ngram_e0_violations_u = [r for r in ngram_e0_results_u if r.failure_reason]
    add(
        GATE_ID_E0_EXAMPLE + "_unify",
        ngram_e0_pass_u,
        [r.failure_reason for r in ngram_e0_violations_u] or "all_below_threshold",
        f"<= {int(0.20 * 100)}% 4-gram overlap with E0 examples (WARN mode)",
        "; ".join(r.failure_reason for r in ngram_e0_violations_u if r.failure_reason) or None,
    )

    from apps_rg.runtime.validators.section_input_usage_x2 import append_section_input_usage_x2_gates

    if srfs_source_fact_slice_gate_active or proof_pool_metadata:
        from apps_rg.runtime.sections import graph_evidence_contract as _graph_evidence
        from apps_rg.runtime.validators.proof_pool_source_fact_validation import (
            evaluate_proof_pool_source_fact_gate,
            proof_pool_x2_gate_id,
        )

        coll = _graph_evidence.collect_source_fact_ids_from_bullets_and_ledger(parsed_output, claim_ledger)
        ok_sl, env_sl, fail_sl = evaluate_proof_pool_source_fact_gate(
            section_id="unify_bullets",
            collected_ids=coll,
            allowed_fact_ids=set(allowed_fact_ids),
            proof_pool_metadata=proof_pool_metadata,
            proof_pool_ref=proof_pool_ref,
            proof_pool_digest=proof_pool_digest,
        )
        add(
            proof_pool_x2_gate_id("unify_bullets", proof_pool_metadata=proof_pool_metadata, srfs_slice_gate_active=srfs_source_fact_slice_gate_active),
            ok_sl,
            env_sl,
            "active_proof_pool_allowlist_exact",
            fail_sl,
        )

    append_section_input_usage_x2_gates(
        gates,
        artifacts_dir=artifacts_dir or Path("artifacts/apps_rg/runtime_proofs/unify_bullets"),
        allowed_fact_ids=allowed_fact_ids,
        claim_ledger=claim_ledger,
        text_claim_coverage=(parsed_output or {}).get("text_claim_coverage") if isinstance(parsed_output, dict) else None,
    )

    from apps_rg.runtime.validators.unify_role_episode_x2 import (
        run_unify_bullets_role_episode_x2_gates,
        unify_role_episode_consumption_active,
    )

    if unify_role_episode_consumption_active(proof_pool_metadata):
        role_episode_rows = {
            er.gate_id: er
            for er in run_unify_bullets_role_episode_x2_gates(
                bullets=bullets,
                parsed_output=parsed_output,
                proof_pool_metadata=proof_pool_metadata,
                jd_text=jd_text,
            )
        }
        lineage = role_episode_rows.get(UNIFY_ROLE_EPISODE_METRIC_LINEAGE_GATE_ID)
        add(
            UNIFY_ROLE_EPISODE_METRIC_LINEAGE_GATE_ID,
            bool(lineage and lineage.passed),
            lineage.observed_value if lineage else "delegated_to_role_episode_metric_outcome_contract",
            lineage.threshold if lineage else "role_episode_metric_outcome_contract",
            lineage.failure_reason if lineage else "delegated metric lineage gate missing",
        )
        visible = role_episode_rows.get(UNIFY_ROLE_EPISODE_METRIC_VISIBLE_GATE_ID)
        add(
            UNIFY_ROLE_EPISODE_METRIC_VISIBLE_GATE_ID,
            bool(visible and visible.passed),
            visible.observed_value if visible else "delegated_to_role_episode_metric_outcome_contract",
            visible.threshold if visible else "role_episode_metric_outcome_contract",
            visible.failure_reason if visible else "delegated metric visibility gate missing",
        )
        distribution = role_episode_rows.get(UNIFY_ROLE_EPISODE_METRIC_DISTRIBUTION_GATE_ID)
        add(
            UNIFY_ROLE_EPISODE_METRIC_DISTRIBUTION_GATE_ID,
            bool(distribution and distribution.passed),
            distribution.observed_value if distribution else "delegated_to_role_episode_metric_outcome_contract",
            distribution.threshold if distribution else "role_episode_metric_outcome_contract",
            distribution.failure_reason if distribution else "delegated metric distribution gate missing",
        )
        traversal = role_episode_rows.get(UNIFY_ROLE_EPISODE_GRAPH_TRAVERSAL_GATE_ID)
        add(
            UNIFY_ROLE_EPISODE_GRAPH_TRAVERSAL_GATE_ID,
            bool(traversal and traversal.passed),
            traversal.observed_value if traversal else "delegated_to_role_episode_metric_outcome_contract",
            traversal.threshold if traversal else "role_episode_metric_outcome_contract",
            traversal.failure_reason if traversal else "delegated graph traversal gate missing",
        )
        granularity = role_episode_rows.get(UNIFY_ROLE_EPISODE_GRAPH_GRANULARITY_GATE_ID)
        add(
            UNIFY_ROLE_EPISODE_GRAPH_GRANULARITY_GATE_ID,
            bool(granularity and granularity.passed),
            granularity.observed_value if granularity else "delegated_to_role_episode_metric_outcome_contract",
            granularity.threshold if granularity else "role_episode_metric_outcome_contract",
            granularity.failure_reason if granularity else "delegated graph granularity gate missing",
        )

    from apps_rg.runtime.quality.overlap_engine import evaluate_bullets_section_overlap

    ub_ov = evaluate_bullets_section_overlap(
        bullets or [],
        section_id="unify_bullets",
        employer="unify",
    )
    add(
        "x2_overlap_engine",
        ub_ov.passed,
        ub_ov.to_dict(),
        "zero repeated signature terms/figures; pairwise IDF/dense/3-gram similarity within bounds",
        None if ub_ov.passed else ub_ov.diagnostic_summary(section_id="unify_bullets"),
    )
    add(
        "x2_within_section_bullet_overlap",
        ub_ov.passed,
        {
            "max_pairwise_content_cosine": ub_ov.max_within_section_idf_cosine,
            "verdict": ub_ov.verdict,
            "failing_channels": [] if ub_ov.passed else list(ub_ov.failing_channels(section_id="unify_bullets")),
        },
        {"max_pairwise_cosine": within_section_cosine_max()},
        None if ub_ov.passed else ub_ov.diagnostic_summary(section_id="unify_bullets"),
    )
    reserved_sig_terms = sorted(
        {
            str(t).strip().lower()
            for t in ((runtime_payload or {}).get("prior_lane_reserved_signature_terms") or ())
            if str(t).strip()
        }
    )
    if reserved_sig_terms:
        import re as _re

        from apps_rg.runtime.quality.rare_term_lexicon import RareTermLexicon

        _lex = RareTermLexicon.from_default_fact_inventory()
        _reserved_set = set(reserved_sig_terms)
        _sig_collisions: list[str] = []
        for idx, b in enumerate(bullets or [], start=1):
            if not isinstance(b, dict):
                continue
            bid = str(b.get("bullet_id") or f"B{idx}")
            btxt = str(b.get("bullet_text") or "")
            found = {t.lower() for t in _lex.extract_signature_terms(btxt)} & _reserved_set
            for term in reserved_sig_terms:
                if _re.search(rf"\b{_re.escape(term)}\b", btxt, _re.IGNORECASE):
                    found.add(term)
            for term in sorted(found):
                _sig_collisions.append(f"{bid}:{term}")
        add(
            "x2_unify_no_prior_lane_signature_term_collision",
            not _sig_collisions,
            _sig_collisions or "none",
            f"zero occurrences of prior-lane reserved signature terms {reserved_sig_terms}",
            (
                f"Unify bullets repeated prior-lane reserved signature term(s): {', '.join(_sig_collisions)}"
                if _sig_collisions
                else None
            ),
        )
    bullet_texts = [str(b.get("bullet_text") or "") for b in bullets or [] if isinstance(b, dict)]
    for row in reserved_detail_gates(bullet_texts, (runtime_payload or {}).get("selected_fact_plan")):
        add(row["gate_id"], row["pass"], row["observed_value"], row["threshold"], row["failure_reason"])
    return gates


__all__ = [
    "ALLOWED_MODELS",
    "EM_DASH",
    "FIRST_PERSON_PATTERN",
    "FORBIDDEN_FACT_PREFIXES",
    "GENERIC_FILLER",
    "INLINE_SOURCE_PATTERN",
    "PROTECTED_BULLET_DEFAULT",
    "REQUIRED_JUDGE_PROVIDERS",
    "REQUIRED_TOP_LEVEL",
    "TEXT_COVERAGE_INTEGRITY_GATE_ID",
    "UNIFY_BULLET_IDS",
    "UNIFY_MECHANISM_STACK_TERMS",
    "UNIFY_METRIC_ANCHOR_RULES",
    "UNIFY_ROLE_EPISODE_GRAPH_GRANULARITY_GATE_ID",
    "UNIFY_ROLE_EPISODE_GRAPH_TRAVERSAL_GATE_ID",
    "UNIFY_ROLE_EPISODE_METRIC_DISTRIBUTION_GATE_ID",
    "UNIFY_ROLE_EPISODE_METRIC_LINEAGE_GATE_ID",
    "UNIFY_ROLE_EPISODE_METRIC_VISIBLE_GATE_ID",
    "X2GateResult",
    "build_unify_bullets_text_claim_coverage",
    "check_claim_ledger_claim_text_non_empty",
    "check_json_parse_valid",
    "check_judge_raw_responses_written",
    "check_judge_rows_present",
    "check_judge_schema_valid",
    "check_unify_bullets_text_claim_coverage_integrity",
    "has_jd_phrase_copy",
    "run_unify_bullets_x2_gates",
]
