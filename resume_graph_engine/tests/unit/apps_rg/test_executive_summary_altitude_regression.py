"""Unmocked regression ratchet for Executive Summary Altitude, Allocation, X2 Gates, and Judge v3 Rubric."""

from __future__ import annotations

import json
import math
from pathlib import Path
from typing import Any

import yaml

from apps_eval.graders.judge.v3_registry import JudgeRubricRegistryV3
from apps_rg.runtime.c0.mandate_routing_engine import (
    resolve_mandate_route,
    strip_negated_non_central_clauses,
)
from apps_rg.runtime.c0.resume_graph_allocation import (
    build_whole_resume_graph_allocation,
    validate_resume_graph_allocation_plan,
)
from apps_rg.runtime.judges.executive_summary_judge_packet import (
    build_executive_summary_judge_packet,
    render_judge_prompt_from_packet,
)
from apps_rg.runtime.judges.executive_summary_x1d import classify_judge_family_orthogonality
from apps_rg.runtime.sections.executive_summary_v2 import (
    EXEC_SUMMARY_V2_CORE_GATE_IDS,
    GenerationTurnOutput,
    evaluate_executive_summary_v2_x2,
    run_bounded_v2_generation_and_judge_loop,
)

REPO_ROOT = Path(__file__).resolve().parents[4]
RGE_ROOT = REPO_ROOT / "resume_graph_engine"
TEMPLATE_PATH = RGE_ROOT / "src/apps_rg/prompt_assembly/templates/executive_summary_v2.yaml"
EXAMPLES_PATH = RGE_ROOT / "src/apps_rg/prompt_assembly/examples/executive_summary_examples.yaml"

# Exact p_2d0751 cold-start regression text observed in full_resume_3035b45d35a6.
PINNED_P_2D0751_BAD_SUMMARY = (
    "Enterprise AI and cloud executive who moves regulated banking and insurance workloads from on-prem "
    "constraints into cloud-native AWS delivery. "
    "Engineered fail-closed validation meshes and OpenTelemetry lineage to enforce 100% deterministic gate "
    "conformance across safety-critical agentic workflows. "
    "Delivered 9 real-time Kinesis and S3 ingestion feeds to power underwriting analytics and pricing "
    "decision support for insurer operations. "
    "Established financial-services AI governance and model-risk controls through automated compliance "
    "verification workflows."
)

VERIFIED_EXECUTIVE_ALTITUDE_SUMMARY = (
    "Enterprise AI and insurance transformation executive guiding governed multi-agent platforms from "
    "strategy into regulated production. "
    "Directed 105 software engineers and data leaders across 33 enterprise AI charters, stewarding $25M+ "
    "in cumulative portfolio value with zero red escalations. "
    "Established enterprise AI governance and model-risk controls that cut banking regulatory audit "
    "findings by 35% across core operating units. "
    "Combines Fellow of the Society of Actuaries (FSA) depth with cloud platform leadership to scale "
    "trusted advisor-facing AI."
)

VERIFIED_CORPUS = (
    "105 software engineers and data leaders 33 enterprise ai charters $25m+ cumulative sow portfolio value "
    "zero red escalations 35% regulatory audit findings reduction fellow of the society of actuaries fsa "
    "columbia biostatistics aws certified solutions architect professional "
    "9 real-time kinesis s3 100% deterministic gate conformance opentelemetry validation meshes "
    "slalom unify consulting ibm insurtech ey"
)
VERIFIED_NUMBERS = frozenset({"105", "33", "$25m", "25m", "35%", "9", "100%"})
ALLOWED_IDS = {
    "reb_slalom_governed_runtime_scaling",
    "reb_slalom_engineering_practice_leadership",
    "reb_unify_regulated_enterprise_ai_governance",
    "reb_early_career_credentials_quantitative_pedigree",
    "reb_ibm_aws_modernization_architecture",
    "reb_insurtech_insurance_data_bi_decisioning",
}

NYL_TARGET_ROLE = "VP, Head of Artificial Intelligence"
NYL_JD_TEXT = (
    "Company: New York Life Insurance Company\n"
    "Role: VP, Head of Artificial Intelligence\n"
    "Reporting to the SVP, Chief Data & Analytics Officer, lead a team of 50+ spanning Generative AI, "
    "data science, machine learning, and analytics engineering across a 180-year-old Fortune 100 life "
    "insurer. Own enterprise AI strategy, Gen AI and applied AI platforms, MLOps, governance, and P&L "
    "impact across core insurance and investment lines."
)
NYL_BRIEFING_TEXT = (
    "# New York Life Insurance Company - VP, Head of Artificial Intelligence briefing packet\n\n"
    "## Partnership / Ecosystem Motion\n"
    "External software co-sell, cloud marketplace channels, and developer ecosystem monetization are "
    "not the primary operating motion for New York Life.\n"
    "- Internal field enablement through NYL360 functions as the primary adoption channel, placing "
    "workflow usability and advisor trust ahead of external commercial alliances.\n"
    "- Executive positioning should emphasize cross-unit internal partnership across operations, "
    "product lines, and field leadership rather than external vendor ecosystems.\n"
)


def _gate_map(gates: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    return {g["gate_id"]: g for g in gates}


def test_pinned_p_2d0751_bad_summary_fails_three_altitude_gates_before_judge() -> None:
    bad_ledger = [
        {"claim_text": "S1", "source_fact_ids": ["reb_ibm_aws_modernization_architecture"]},
        {"claim_text": "S2", "source_fact_ids": ["reb_slalom_governed_runtime_scaling"]},
        {"claim_text": "S3", "source_fact_ids": ["reb_insurtech_insurance_data_bi_decisioning"]},
        {"claim_text": "S4", "source_fact_ids": ["reb_unify_regulated_enterprise_ai_governance"]},
    ]
    gates = evaluate_executive_summary_v2_x2(
        resume_display_text=PINNED_P_2D0751_BAD_SUMMARY,
        claim_ledger=bad_ledger,
        parsed_output={"resume_display_text": PINNED_P_2D0751_BAD_SUMMARY, "jd_alignment": {"jd_used_as_proof": False}},
        allowed_fact_ids=ALLOWED_IDS,
        verified_numbers=VERIFIED_NUMBERS,
        verified_corpus_lower=VERIFIED_CORPUS,
        target_company="New York Life Insurance Company",
        jd_text=NYL_JD_TEXT,
        target_role=NYL_TARGET_ROLE,
        briefing_text=NYL_BRIEFING_TEXT,
        credential_elevation_ids=("cert_fsa_001", "edu_columbia_ms_001", "cert_aws_sa_pro_001"),
    )
    by_id = _gate_map(gates)
    assert by_id["x2_executive_summary_leadership_scope_present"]["pass"] is False
    assert by_id["x2_executive_summary_implementation_jargon_cap"]["pass"] is False
    assert by_id["x2_executive_summary_credential_elevation"]["pass"] is False


def test_p_2d0751_fails_closed_in_bounded_loop_with_zero_judge_calls(tmp_path: Path) -> None:
    judge_calls: list[int] = []
    bad_ledger = [
        {"claim_text": "S1", "source_fact_ids": ["reb_ibm_aws_modernization_architecture"]},
        {"claim_text": "S2", "source_fact_ids": ["reb_slalom_governed_runtime_scaling"]},
        {"claim_text": "S3", "source_fact_ids": ["reb_insurtech_insurance_data_bi_decisioning"]},
        {"claim_text": "S4", "source_fact_ids": ["reb_unify_regulated_enterprise_ai_governance"]},
    ]

    def _always_bad_turn(**kwargs: Any) -> GenerationTurnOutput:
        return GenerationTurnOutput(
            attempt=int(kwargs["attempt"]),
            messages=[{"role": "user", "content": "p"}],
            compiled_prompt="p",
            prompt_hash="h",
            model_name="test",
            temperature=0.45,
            runtime_generation_status="REAL_LLM",
            raw_output=json.dumps({"resume_display_text": PINNED_P_2D0751_BAD_SUMMARY, "claim_ledger": bad_ledger}),
            parsed_output={"resume_display_text": PINNED_P_2D0751_BAD_SUMMARY, "claim_ledger": bad_ledger},
            resume_display_text=PINNED_P_2D0751_BAD_SUMMARY,
            claim_ledger=bad_ledger,
            parse_error="",
            provider_request_data={},
            provider_result_data={"provider_available": True},
        )

    def _forbidden_judge(**kwargs: Any) -> tuple[list[dict[str, Any]], dict[str, Any]]:
        judge_calls.append(int(kwargs["attempt"]))
        return [], {}

    outcome = run_bounded_v2_generation_and_judge_loop(
        provider_name="external_claude",
        judge_mode="live",
        temperature=0.45,
        input_payload_hash="in",
        run_id="r_p2d0751",
        artifact_dir=tmp_path,
        target_company="New York Life Insurance Company",
        target_title=NYL_TARGET_ROLE,
        jd_text=NYL_JD_TEXT,
        briefing_text=NYL_BRIEFING_TEXT,
        selected_fact_plan={
            "facts": [],
            "credential_elevation_ids": ["cert_fsa_001", "edu_columbia_ms_001", "cert_aws_sa_pro_001"],
        },
        allowed_fact_ids=ALLOWED_IDS,
        allowed_fact_ids_ordered=sorted(ALLOWED_IDS),
        compact_verified_facts=[],
        verified_numbers=VERIFIED_NUMBERS,
        verified_corpus_lower=VERIFIED_CORPUS,
        proof_pool_metadata={},
        generate_turn_fn=_always_bad_turn,
        evaluate_judges_fn=_forbidden_judge,
    )
    assert judge_calls == [], "p_2d0751 must fail X2 deterministically before any judge call"
    assert all(h["stage"] == "x2_failed_fast" for h in outcome.attempt_history)


def test_verified_executive_altitude_summary_passes_all_core_and_altitude_gates() -> None:
    good_ledger = [
        {"claim_text": "S1", "source_fact_ids": ["reb_slalom_governed_runtime_scaling"]},
        {"claim_text": "S2", "source_fact_ids": ["reb_slalom_engineering_practice_leadership"]},
        {"claim_text": "S3", "source_fact_ids": ["reb_unify_regulated_enterprise_ai_governance"]},
        {"claim_text": "S4", "source_fact_ids": ["reb_early_career_credentials_quantitative_pedigree"]},
    ]
    gates = evaluate_executive_summary_v2_x2(
        resume_display_text=VERIFIED_EXECUTIVE_ALTITUDE_SUMMARY,
        claim_ledger=good_ledger,
        parsed_output={"resume_display_text": VERIFIED_EXECUTIVE_ALTITUDE_SUMMARY, "jd_alignment": {"jd_used_as_proof": False}},
        allowed_fact_ids=ALLOWED_IDS,
        verified_numbers=VERIFIED_NUMBERS,
        verified_corpus_lower=VERIFIED_CORPUS,
        target_company="New York Life Insurance Company",
        jd_text=NYL_JD_TEXT,
        target_role=NYL_TARGET_ROLE,
        briefing_text=NYL_BRIEFING_TEXT,
        credential_elevation_ids=("cert_fsa_001", "edu_columbia_ms_001", "cert_aws_sa_pro_001"),
    )
    by_id = _gate_map(gates)
    for gid in EXEC_SUMMARY_V2_CORE_GATE_IDS:
        assert by_id[gid]["pass"] is True, f"{gid} failed: {by_id[gid]}"


def test_template_copy_guard_rejects_copied_opener_and_template_has_no_copy_bait() -> None:
    copied_draft = (
        "Enterprise AI and cloud platform executive who takes agentic systems and regulated workloads "
        "from prototype into production. "
        "Directed 105 software engineers and data leaders across 33 enterprise AI charters, stewarding "
        "$25M+ in cumulative portfolio value. "
        "Established enterprise AI governance cutting regulatory audit findings by 35% with Fellow of "
        "the Society of Actuaries (FSA) depth."
    )
    ledger_3 = [
        {"claim_text": "S1", "source_fact_ids": ["reb_slalom_governed_runtime_scaling"]},
        {"claim_text": "S2", "source_fact_ids": ["reb_slalom_engineering_practice_leadership"]},
        {"claim_text": "S3", "source_fact_ids": ["reb_early_career_credentials_quantitative_pedigree"]},
    ]
    by_id = _gate_map(
        evaluate_executive_summary_v2_x2(
            resume_display_text=copied_draft,
            claim_ledger=ledger_3,
            parsed_output={"resume_display_text": copied_draft},
            allowed_fact_ids=ALLOWED_IDS,
            verified_numbers=VERIFIED_NUMBERS,
            verified_corpus_lower=VERIFIED_CORPUS,
            target_company="New York Life Insurance Company",
            jd_text=NYL_JD_TEXT,
            credential_elevation_ids=("cert_fsa_001",),
        )
    )
    assert by_id["x2_executive_summary_template_copy_guard"]["pass"] is False

    tpl = yaml.safe_load(TEMPLATE_PATH.read_text(encoding="utf-8"))
    sys_prompt = str(tpl.get("system_prompt") or "")
    assert "takes agentic systems and regulated workloads from prototype into production" not in sys_prompt
    assert "unites platform architecture with embedded client delivery to scale production adoption" not in sys_prompt
    assert "Foreground decisive field, commercial, and customer-deployment leadership" not in sys_prompt

    examples_raw = EXAMPLES_PATH.read_text(encoding="utf-8")
    assert "Databricks Lakehouse Fundamentals" not in examples_raw


def test_wave1_allocator_strips_partner_signals_caps_ibm_and_allocates_scale_and_fsa() -> None:
    stripped = strip_negated_non_central_clauses(NYL_BRIEFING_TEXT)
    assert "co-sell" not in stripped.lower()
    assert "commercial alliances" not in stripped.lower()

    route = resolve_mandate_route(
        target_role=NYL_TARGET_ROLE,
        jd_text=NYL_JD_TEXT,
        briefing_text=NYL_BRIEFING_TEXT,
    )
    assert route.selector_profile == "insurance_agentic_ai"
    assert "cert_fsa_001" in route.credential_elevation_ids

    bundle = build_whole_resume_graph_allocation(
        repo_root=RGE_ROOT,
        target_role=NYL_TARGET_ROLE,
        jd_text=NYL_JD_TEXT,
        briefing_text=NYL_BRIEFING_TEXT,
    )
    plan = bundle["allocation_plan"]
    assert validate_resume_graph_allocation_plan(plan) == []
    es_plan = bundle["section_plans"]["executive_summary"]

    reqs = set(es_plan.get("canonical_jd_requirement_ids") or ())
    assert "partner_cosell" not in reqs
    assert "partner_gtm" not in reqs

    ibm_roots = es_plan.get("selected_employer_roots", {}).get("ibm", [])
    assert len(ibm_roots) <= 2, f"Lowest-weight IBM roots exceeded cap 2: {ibm_roots}"

    exec_by_slot = {
        r["claim_unit_id"]: r
        for r in plan["assignments"]
        if r["section_id"] == "executive_summary"
    }
    exec_roots = {r["root_id"] for r in exec_by_slot.values()}
    assert "reb_slalom_engineering_practice_leadership" in exec_roots
    assert "reb_early_career_credentials_quantitative_pedigree" in exec_roots


def test_wave3_judge_v3_rubric_high_stakes_packet_context_and_orthogonality() -> None:
    reg = JudgeRubricRegistryV3.load()
    prof = reg.get_profile("resume_sections:executive_summary")
    assert prof.assurance_tier == "high_stakes"
    assert math.isclose(prof.pass_threshold, 0.85, abs_tol=1e-6)
    assert len(prof.checks) == 6
    assert math.isclose(sum(c.weight for c in prof.checks), 1.0, abs_tol=1e-6)

    checks_by_id = {c.id: c for c in prof.checks}
    assert "executive_altitude_and_scope" in checks_by_id
    assert checks_by_id["executive_altitude_and_scope"].critical is True
    assert checks_by_id["executive_altitude_and_scope"].failure_tag == "OMITTED_CONSTRAINT"
    assert checks_by_id["mandate_fit_without_clutter"].critical is True

    pkt = build_executive_summary_judge_packet(
        resume_display_text=VERIFIED_EXECUTIVE_ALTITUDE_SUMMARY,
        claim_ledger=[{"claim_text": "S1", "source_fact_ids": ["reb_slalom_engineering_practice_leadership"]}],
        allowed_fact_packet=[{"fact_id": "reb_slalom_engineering_practice_leadership", "claim_text": "105 engineers"}],
        allowed_fact_ids={"reb_slalom_engineering_practice_leadership"},
        target_title=NYL_TARGET_ROLE,
        target_company="New York Life Insurance Company",
        jd_text=NYL_JD_TEXT,
        briefing_text=NYL_BRIEFING_TEXT,
        headline="Enterprise AI Transformation Leader | Regulated Multi-Agent Platforms | FSA",
    )
    assert pkt["targeting_context"]["target_role"] == NYL_TARGET_ROLE
    assert pkt["targeting_context"]["target_title"] == NYL_TARGET_ROLE
    assert "Enterprise AI Transformation Leader" in pkt["targeting_context"]["headline"]
    rendered = render_judge_prompt_from_packet(pkt)
    assert "executive_altitude_and_scope" in rendered
    assert NYL_TARGET_ROLE in rendered
    assert "Enterprise AI Transformation Leader" in rendered

    same_family = [
        {"model_actual": "gemini-4-carbon-high", "provider_blocked": False},
        {"model_actual": "gemini-4-hydrogen-medium", "provider_blocked": False},
    ]
    cross_family = [
        {"model_actual": "claude-sonnet-4-5", "provider_blocked": False},
        {"model_actual": "gemini-4-carbon-high", "provider_blocked": False},
    ]
    assert classify_judge_family_orthogonality(same_family) == "degraded"
    assert classify_judge_family_orthogonality(cross_family) == "orthogonal"


def test_wave24_exec_summary_attempt1_commercial_scale_and_900s_headroom(monkeypatch: Any) -> None:
    from apps_rg.runtime.orchestration.patch_run import (
        DEFAULT_PATCH_LANE_TIMEOUT_SECONDS,
        DEFAULT_PATCH_RUN_TIMEOUT_SECONDS,
        resolve_patch_lane_timeout_s,
        resolve_patch_run_timeout_s,
    )
    from apps_rg.runtime.providers.wallclock_http_guard import WHOLE_RUN_DEADLINE_ENV
    from apps_rg.runtime.sections.executive_summary_v2.evidence_firewall import (
        verify_and_compact_fact_slice,
    )

    tpl = yaml.safe_load(TEMPLATE_PATH.read_text(encoding="utf-8"))
    sys_prompt = str(tpl.get("system_prompt") or "")
    assert "Enterprise AI executive leads..." in sys_prompt
    assert "$25M+" in sys_prompt
    assert "zero red escalations" in sys_prompt
    assert "energy and utility" in sys_prompt
    assert "6 outcome-led pods" in sys_prompt
    assert "same-episode verified business or regulatory outcome" in sys_prompt
    assert "35% fewer regulatory findings" in sys_prompt
    assert "40% faster regulatory compliance submissions" in sys_prompt

    # Evidence firewall preserves full commercial scale (>220 chars) and hydrates approved allowed_graph_evidence_ids metrics.
    slalom_full_claim = (
        "Led 105 software engineers and data leaders across 33 enterprise AI and analytics charters "
        "(29 active across 6 outcome-led pods and 26 embedded co-delivery charters) for a Fortune 200 "
        "energy and utility company, stewarding $25M+ in cumulative SOW portfolio value and sustaining "
        "11 core workstreams with zero red escalations"
    )
    compact_rows, verified_nums, _ = verify_and_compact_fact_slice(
        selected_fact_plan={
            "facts": [
                {
                    "fact_id": "reb_slalom_engineering_practice_leadership",
                    "employer": "Slalom",
                    "claim_text": slalom_full_claim,
                    "metric_outcome_ids": [],
                    "allowed_graph_evidence_ids": ["reb_slalom_engineering_practice_leadership"],
                },
                {
                    "fact_id": "reb_unify_regulated_enterprise_ai_governance",
                    "employer": "Unify Consulting",
                    "claim_text": "Established regulated financial-services AI governance, model-risk controls, and automated compliance verification workflows",
                    "metric_outcome_ids": [],
                    "allowed_graph_evidence_ids": [
                        "reb_unify_regulated_enterprise_ai_governance",
                        "metric_unify_banking_regulatory_findings_reduction_35pct",
                        "metric_unify_compliance_submission_acceleration_40pct",
                    ],
                },
            ]
        },
        allowed_fact_ids={
            "reb_slalom_engineering_practice_leadership",
            "reb_unify_regulated_enterprise_ai_governance",
        },
        base_resume={"facts": {}},
    )
    by_fid = {row["fact_id"]: row for row in compact_rows}
    assert "$25M+" in by_fid["reb_slalom_engineering_practice_leadership"]["claim"]
    assert "zero red escalations" in by_fid["reb_slalom_engineering_practice_leadership"]["claim"]
    unify_metrics_joined = " ".join(by_fid["reb_unify_regulated_enterprise_ai_governance"]["verified_metrics"])
    assert "35%" in unify_metrics_joined
    assert "40%" in unify_metrics_joined
    assert "35%" in verified_nums
    assert "40%" in verified_nums
    assert "$25m" in verified_nums

    # Both mirrored provider_profiles.yaml copies are byte-identical with 900s lane / 1800s run headroom.
    root_cfg_path = REPO_ROOT / "config" / "provider_profiles.yaml"
    app_cfg_path = RGE_ROOT / "src" / "apps_rg" / "config" / "provider_profiles.yaml"
    assert root_cfg_path.read_bytes() == app_cfg_path.read_bytes()
    sd = yaml.safe_load(app_cfg_path.read_text(encoding="utf-8"))["runtime_limits"]["section_dispatch"]
    assert sd["patch_lane_timeout_seconds"] == 900
    assert sd["patch_run_timeout_seconds"] == 1800

    for env_key in (
        "APPS_RG_PATCH_LANE_TIMEOUT_SECONDS",
        "APPS_RG_PATCH_RUN_TIMEOUT_SECONDS",
        "APPS_RG_SECTION_LANE_TIMEOUT_SECONDS",
        "APPS_RG_SECTION_RUN_TIMEOUT_SECONDS",
        WHOLE_RUN_DEADLINE_ENV,
    ):
        monkeypatch.delenv(env_key, raising=False)
    assert DEFAULT_PATCH_LANE_TIMEOUT_SECONDS == 900.0
    assert DEFAULT_PATCH_RUN_TIMEOUT_SECONDS == 1800.0
    assert resolve_patch_lane_timeout_s() == 900.0
    assert resolve_patch_run_timeout_s() == 1800.0

    # IBM narrative prompt & PA guard against awkward 'Stewarded IBM client leadership' comma-stacked mashups.
    ibm_tpl_text = (RGE_ROOT / "src/apps_rg/prompt_assembly/templates/ibm_position_narrative_v1.yaml").read_text(encoding="utf-8")
    ibm_pa_text = (RGE_ROOT / "src/apps_rg/runtime/sections/ibm_narrative_pa.py").read_text(encoding="utf-8")
    assert "Stewarded IBM client leadership" in ibm_tpl_text
    assert "comma-stacked participial bullet mashups" in ibm_tpl_text
    assert "Stewarded IBM client leadership" in ibm_pa_text
    assert "comma-stacked participial bullet mashups" in ibm_pa_text
