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
    "Enterprise AI and insurance transformation executive lifting platform gross margins by 20% "
    "across regulated financial and commercial markets. "
    "Directed 105 software engineers and data leaders across complex enterprise modernization portfolios "
    "to standardize governed multi-agent execution at scale. "
    "Established enterprise AI governance and model-risk controls that cut banking regulatory audit "
    "findings by 35%. "
    "Combines Fellow of the Society of Actuaries (FSA) depth with cloud platform leadership to scale "
    "trusted advisor-facing AI."
)

VERIFIED_CORPUS = (
    "105 software engineers and data leaders $22m ip-led revenue 20% gross margin "
    "35% regulatory audit findings reduction fellow of the society of actuaries fsa "
    "columbia biostatistics slalom unify consulting ibm insurtech ey"
)
VERIFIED_NUMBERS = frozenset({"105", "$22m", "22m", "20%", "35%"})
ALLOWED_IDS = {
    "reb_unify_platform_commercialization_leadership",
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
        {"claim_text": "S1", "source_fact_ids": ["reb_unify_platform_commercialization_leadership"]},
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
        credential_elevation_ids=("cert_fsa_001", "edu_columbia_ms_001"),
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
    # The leadership claim is the Unify team's (operator decision of 12/22/2026); the 105-person team stays in the Slalom section.
    assert "reb_unify_platform_commercialization_leadership" in exec_roots
    assert "reb_slalom_engineering_practice_leadership" not in exec_roots
    # The elevated FSA is carried by the summary's JD-driven fourth claim: a claim whose own evidence
    # names the credential (any early-career episode that does), not a pinned credentials root.
    from apps_rg.runtime.c0.allocation.jd_requirement_coverage import credential_ids_named_by_row

    (gap_decision,) = plan["optional_slot_decisions"]
    assert gap_decision["reason"] == "covers_uncovered_credential"
    assert credential_ids_named_by_row(exec_by_slot["executive_summary:claim:04"], ["cert_fsa_001"]) == ["cert_fsa_001"]


def test_wave3_judge_v3_rubric_high_stakes_packet_context_and_orthogonality() -> None:
    reg = JudgeRubricRegistryV3.load()
    prof = reg.get_profile("resume_sections:executive_summary")
    assert prof.assurance_tier == "release_critical"
    assert prof.pass_threshold == 1.0  # operator mark 0.95: any missed check fails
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

    # Slot 1 and Slot 2 are two independent OpenAI CLI calls that may share the model (operator decision 12/20/2026):
    # the report names that, and it gates nothing.
    from infrastructure.sdks_mcps.openai_cli_judge_pairing import load_openai_cli_judge_pairing

    pairing = load_openai_cli_judge_pairing()
    same_family = [
        {"model_actual": pairing.slot1("enhanced").model, "provider_blocked": False},
        {"model_actual": pairing.slot2().model, "provider_blocked": False},
    ]
    cross_family = [
        {"model_actual": "claude-sonnet-4-5", "provider_blocked": False},
        {"model_actual": pairing.slot2().model, "provider_blocked": False},
    ]
    assert classify_judge_family_orthogonality(same_family) == "independent_calls"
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
    from apps_rg.runtime.sections.executive_summary_v2.prompt_and_generate import render_v2_system_prompt

    # The bands are rendered from the X2 shape constants into the {length_rule} slot (audit ADV4-10).
    assert "{length_rule}" in str(tpl.get("system_prompt") or "")
    sys_prompt = render_v2_system_prompt(tpl)
    assert "executive_strategy_thesis" in sys_prompt
    assert "4 to 5 sentences" in sys_prompt
    assert "520 to 980 characters" in sys_prompt
    assert "at most 145 words in total" in sys_prompt
    assert "Fellow of the Society of Actuaries (FSA)" in sys_prompt
    assert "abstention precision" not in sys_prompt.lower()
    assert "sow portfolio" not in sys_prompt.lower()
    assert "aws solutions architect" not in sys_prompt.lower()

    # Evidence firewall preserves full commercial scale (>220 chars) and hydrates approved allowed_graph_evidence_ids metrics.
    slalom_full_claim = (
        "Led 105 software engineers and data leaders across 33 enterprise AI and analytics charters "
        "(29 active across 6 outcome-led pods and 26 embedded co-delivery charters) for a Fortune 200 "
        "energy and utility company, stewarding $25M+ in cumulative SOW portfolio value and sustaining "
        "11 core workstreams with zero workstreams escalated as off track"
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
    assert "zero workstreams escalated as off track" in by_fid["reb_slalom_engineering_practice_leadership"]["claim"]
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


def test_wave25_exec_summary_claim01_allocation_binding(tmp_path: Path) -> None:
    from apps_rg.runtime.sections.executive_summary_v2.prompt_and_generate import (
        build_v2_prompt_messages,
    )

    frozen_plan: dict[str, Any] = {
        "allocation_plan_digest": "fc2547589b9e90af27b936c335c28a911ffbda170fc1c676f30ae3b3c3719b04",
        "credential_elevation_ids": ["cert_fsa_001", "edu_columbia_ms_001", "cert_aws_sa_pro_001"],
        "facts": [
            {
                "fact_id": "reb_unify_platform_commercialization_leadership",
                "role_episode_bundle_id": "reb_unify_platform_commercialization_leadership",
                "allowed_graph_evidence_ids": [
                    "reb_unify_platform_commercialization_leadership",
                    "fact_unify_002",
                    "metric_unify_22m_ip_led_revenue",
                ],
            },
            {
                "fact_id": "reb_slalom_engineering_practice_leadership",
                "role_episode_bundle_id": "reb_slalom_engineering_practice_leadership",
                "allowed_graph_evidence_ids": [
                    "reb_slalom_engineering_practice_leadership",
                    "fact_slalom_006",
                    "metric_slalom_consulting_engineering_footprint_scale",
                ],
            },
            {
                "fact_id": "reb_unify_regulated_enterprise_ai_governance",
                "role_episode_bundle_id": "reb_unify_regulated_enterprise_ai_governance",
                "allowed_graph_evidence_ids": [
                    "reb_unify_regulated_enterprise_ai_governance",
                    "fact_governance_002",
                    "metric_unify_banking_regulatory_findings_reduction_35pct",
                ],
            },
            {
                "fact_id": "reb_early_career_credentials_quantitative_pedigree",
                "role_episode_bundle_id": "reb_early_career_credentials_quantitative_pedigree",
                "allowed_graph_evidence_ids": [
                    "reb_early_career_credentials_quantitative_pedigree",
                    "exp_early_career_001",
                    "metric_early_career_fsa_biostat_credential_elevation",
                ],
            },
        ],
        "allocation_assignments": [
            {
                "section_id": "executive_summary",
                "claim_unit_id": "executive_summary:claim:01",
                "root_id": "reb_unify_platform_commercialization_leadership",
                "fact_id": "fact_unify_002",
                "skill_id": "skill_agentic_platform_commercialization",
                "metric_outcome_id": "metric_unify_20pct_gross_margin_expansion",
                "metric_value": "20",
                "metric_unit": "PERCENT",
                "counts_toward_global_uniqueness": True,
                "graph_path_ids": ["root:reb_unify_platform_commercialization_leadership"],
                "edge_ids": ["edge:1"],
                "citation_refs": ["fact_unify_002"],
            },
            {
                "section_id": "executive_summary",
                "claim_unit_id": "executive_summary:claim:02",
                "root_id": "reb_slalom_engineering_practice_leadership",
                "fact_id": "fact_slalom_006",
                "skill_id": "skill_operating_model_for_agentic_ai",
                "root_claim_text": "Directed 105 software engineers and data leaders across complex enterprise modernization initiatives.",
                "counts_toward_global_uniqueness": True,
                "graph_path_ids": ["root:reb_slalom_engineering_practice_leadership"],
                "edge_ids": ["edge:2"],
                "citation_refs": ["fact_slalom_006"],
            },
            {
                "section_id": "executive_summary",
                "claim_unit_id": "executive_summary:claim:03",
                "root_id": "reb_unify_regulated_enterprise_ai_governance",
                "fact_id": "fact_governance_002",
                "skill_id": "skill_llm_judge_packet_design",
                "metric_outcome_id": "metric_unify_banking_regulatory_findings_reduction_35pct",
                "metric_value": "35",
                "metric_unit": "PERCENT",
                "root_claim_text": "Cut banking regulatory audit findings by 35%.",
                "counts_toward_global_uniqueness": True,
                "graph_path_ids": ["root:reb_unify_regulated_enterprise_ai_governance"],
                "edge_ids": ["edge:3"],
                "citation_refs": ["fact_governance_002"],
            },
            {
                "section_id": "executive_summary",
                "claim_unit_id": "executive_summary:claim:04",
                "root_id": "reb_early_career_credentials_quantitative_pedigree",
                "fact_id": "exp_early_career_001",
                "skill_id": "skill_insurance_solvency_regimes",
                "counts_toward_global_uniqueness": True,
                "graph_path_ids": ["root:reb_early_career_credentials_quantitative_pedigree"],
                "edge_ids": ["edge:4"],
                "citation_refs": ["exp_early_career_001"],
            },
        ],
    }

    # 1. Prompt explicitly lists REQUIRED_ALLOCATION_FACT_IDS (claim:01..04) and filters AWS cert IDs
    msgs = build_v2_prompt_messages(
        target_company="New York Life Insurance Company",
        target_title=NYL_TARGET_ROLE,
        jd_text=NYL_JD_TEXT,
        briefing_text=NYL_BRIEFING_TEXT,
        allowed_fact_ids_ordered=sorted(ALLOWED_IDS),
        compact_verified_facts=[],
        credential_elevation_ids=("cert_fsa_001", "edu_columbia_ms_001", "cert_aws_sa_pro_001"),
        selected_fact_plan=frozen_plan,
    )
    user_msg = msgs[1]["content"]
    assert "REQUIRED_ALLOCATION_FACT_IDS" in user_msg
    assert "executive_summary:claim:01" in user_msg
    assert "reb_unify_platform_commercialization_leadership" in user_msg
    assert "cert_aws_sa_pro_001" not in user_msg
    assert "executive_summary:claim:04" in user_msg

    # 2. Pre-judge X2 catches orphan claim:01 (reproducing p_7e62c2) and passes once S1 binds claim:01
    orphan_ledger = [
        {"claim_text": "Enterprise AI and insurance transformation executive lifting platform gross margins by 20% across regulated financial and commercial markets.", "source_fact_ids": ["reb_unify_regulated_enterprise_ai_governance", "reb_early_career_credentials_quantitative_pedigree"]},
        {"claim_text": "Directed 105 software engineers and data leaders across complex enterprise modernization portfolios to standardize governed multi-agent execution at scale.", "source_fact_ids": ["reb_slalom_engineering_practice_leadership"]},
        {"claim_text": "Established enterprise AI governance and model-risk controls that cut banking regulatory audit findings by 35%.", "source_fact_ids": ["reb_unify_regulated_enterprise_ai_governance"]},
        {"claim_text": "Combines Fellow of the Society of Actuaries (FSA) depth with cloud platform leadership to scale trusted advisor-facing AI.", "source_fact_ids": ["reb_early_career_credentials_quantitative_pedigree"]},
    ]
    bound_ledger = [
        {**orphan_ledger[0], "source_fact_ids": ["reb_unify_platform_commercialization_leadership", "reb_unify_regulated_enterprise_ai_governance"]},
        *orphan_ledger[1:],
    ]
    fail_gates = _gate_map(
        evaluate_executive_summary_v2_x2(
            resume_display_text=VERIFIED_EXECUTIVE_ALTITUDE_SUMMARY,
            claim_ledger=orphan_ledger,
            parsed_output={"resume_display_text": VERIFIED_EXECUTIVE_ALTITUDE_SUMMARY, "jd_alignment": {"jd_used_as_proof": False}},
            allowed_fact_ids=ALLOWED_IDS,
            verified_numbers=VERIFIED_NUMBERS,
            verified_corpus_lower=VERIFIED_CORPUS,
            target_company="New York Life Insurance Company",
            jd_text=NYL_JD_TEXT,
            target_role=NYL_TARGET_ROLE,
            briefing_text=NYL_BRIEFING_TEXT,
            credential_elevation_ids=("cert_fsa_001",),
            selected_fact_plan=frozen_plan,
        )
    )
    assert fail_gates["x2_resume_graph_claim_binding"]["pass"] is False
    assert "executive_summary:claim:01" in str(fail_gates["x2_resume_graph_claim_binding"]["failure_reason"])
    assert "reb_unify_platform_commercialization_leadership" in str(fail_gates["x2_resume_graph_claim_binding"]["failure_reason"])

    pass_gates = _gate_map(
        evaluate_executive_summary_v2_x2(
            resume_display_text=VERIFIED_EXECUTIVE_ALTITUDE_SUMMARY,
            claim_ledger=bound_ledger,
            parsed_output={"resume_display_text": VERIFIED_EXECUTIVE_ALTITUDE_SUMMARY, "jd_alignment": {"jd_used_as_proof": False}},
            allowed_fact_ids=ALLOWED_IDS,
            verified_numbers=VERIFIED_NUMBERS,
            verified_corpus_lower=VERIFIED_CORPUS,
            target_company="New York Life Insurance Company",
            jd_text=NYL_JD_TEXT,
            target_role=NYL_TARGET_ROLE,
            briefing_text=NYL_BRIEFING_TEXT,
            credential_elevation_ids=("cert_fsa_001",),
            selected_fact_plan=frozen_plan,
        )
    )
    assert pass_gates["x2_resume_graph_claim_binding"]["pass"] is True

    # 3. Bounded loop skips judge on Attempt 1 orphan claim:01 and forwards exact feedback to Attempt 2
    judge_attempts: list[int] = []
    seen_feedback: list[str] = []

    def _gen_turn(**kwargs: Any) -> GenerationTurnOutput:
        att = int(kwargs["attempt"])
        seen_feedback.append(str(kwargs.get("rejection_feedback") or ""))
        led = orphan_ledger if att == 1 else bound_ledger
        return GenerationTurnOutput(
            attempt=att,
            messages=[{"role": "user", "content": "p"}],
            compiled_prompt="p",
            prompt_hash=f"h{att}",
            model_name="test-model",
            temperature=0.45,
            runtime_generation_status="REAL_LLM",
            raw_output=json.dumps({"resume_display_text": VERIFIED_EXECUTIVE_ALTITUDE_SUMMARY, "claim_ledger": led}),
            parsed_output={"resume_display_text": VERIFIED_EXECUTIVE_ALTITUDE_SUMMARY, "claim_ledger": led},
            resume_display_text=VERIFIED_EXECUTIVE_ALTITUDE_SUMMARY,
            claim_ledger=led,
            parse_error="",
            provider_request_data={},
            provider_result_data={"provider_available": True},
        )

    def _pass_judges(**kwargs: Any) -> tuple[list[dict[str, Any]], dict[str, Any]]:
        judge_attempts.append(int(kwargs["attempt"]))
        return [
            {
                "provider_key": k,
                "provider_name": k,
                "evaluator_mode": "MODEL_BACKED",
                "provider_status": "MODEL_BACKED_PASS",
                "score_scale": "0_to_1",
                "score": 1.0,
                "threshold": 0.85,
                "pass": True,
                "decisive_failure": False,
            }
            for k in ("slot1_judge", "openai_chatgpt")
        ], {}

    outcome = run_bounded_v2_generation_and_judge_loop(
        provider_name="external_claude",
        judge_mode="live",
        temperature=0.45,
        input_payload_hash="in",
        run_id="r_wave25",
        artifact_dir=tmp_path,
        target_company="New York Life Insurance Company",
        target_title=NYL_TARGET_ROLE,
        jd_text=NYL_JD_TEXT,
        briefing_text=NYL_BRIEFING_TEXT,
        selected_fact_plan=frozen_plan,
        allowed_fact_ids=ALLOWED_IDS,
        allowed_fact_ids_ordered=sorted(ALLOWED_IDS),
        compact_verified_facts=[],
        verified_numbers=VERIFIED_NUMBERS,
        verified_corpus_lower=VERIFIED_CORPUS,
        proof_pool_metadata={},
        generate_turn_fn=_gen_turn,
        evaluate_judges_fn=_pass_judges,
    )
    assert judge_attempts == [2]
    assert "x2_resume_graph_claim_binding" in seen_feedback[1]
    assert "reb_unify_platform_commercialization_leadership" in seen_feedback[1]
    assert outcome.winning_attempt == 2

    # 4. Light polish assertions for ibm_narrative and unify_bullets
    ibm_tpl_text = (RGE_ROOT / "src/apps_rg/prompt_assembly/templates/ibm_position_narrative_v1.yaml").read_text(encoding="utf-8")
    ibm_pa_text = (RGE_ROOT / "src/apps_rg/runtime/sections/ibm_narrative_pa.py").read_text(encoding="utf-8")
    assert "across complex transformation mandates" in ibm_tpl_text
    assert "across complex transformation mandates" in ibm_pa_text

    unify_pa_text = (RGE_ROOT / "src/apps_rg/runtime/sections/unify_bullets_pa.py").read_text(encoding="utf-8")
    unify_tpl_text = (RGE_ROOT / "src/apps_rg/prompt_assembly/templates/unify_bullet_tailor_v1.yaml").read_text(encoding="utf-8")
    assert "to accelerate commercial value realization" in unify_pa_text
    assert "team-scaling" in unify_pa_text
    assert "IP-led revenue" in unify_pa_text
    assert "8 to 28 specialists" in unify_tpl_text
    assert "to accelerate commercial value realization" in unify_tpl_text


def _ibm_judge_rewrite_prompt(
    monkeypatch: pytest.MonkeyPatch, artifact_dir: Path, companion_text: str, runtime_payload: dict[str, str]
) -> str:
    """The rewrite turn the IBM narrative lane sends after a failing judge, captured at the model boundary."""
    from types import SimpleNamespace

    from apps_rg.runtime.sections.role_narrative_v2 import blind_judge_and_loop as loop

    sent: list[str] = []

    def _capture(payload: dict, **_kwargs: object) -> SimpleNamespace:
        sent.append(str(payload["messages"][-1]["content"]))
        return SimpleNamespace(runtime_generation_status="PROVIDER_BLOCKED", raw_model_output="")

    monkeypatch.setattr(loop, "generate_section", _capture)
    artifact_dir.mkdir()
    loop.apply_ibm_narrative_judge_feedback_rewrite(
        messages=[{"role": "user", "content": "draft"}],
        provider_payload={"model": "writer"},
        raw_output="{}",
        parsed={"narrative_sentence": "Led AWS modernization for regulated insurers at IBM."},
        x1d=[{"pass": False, "score": 0.6, "rationale": "Too generic.", "findings": ["generic scope"]}],
        runtime_payload=dict(runtime_payload),
        artifact_dir=artifact_dir,
        runtime_generation_status="REAL_LLM",
        companion_text=companion_text,
        judge_keys=["slot1_judge"],
        judge_mode="blocked_if_unavailable",
    )
    assert sent
    return sent[0]


def test_wave26_ibm_narrative_remit_framing_and_synthetic_phrase_guards(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Wave 26: IBM Lead Client Partner narrative prompt, rewrite loop, and X2 guard forbid
    synthetic 'client leadership' / 'guide compliant enterprise decisions' / redundant
    'AWS and cloud architecture' recaps and frame the concrete operating remit cleanly."""
    from apps_rg.runtime.sections.ibm_narrative_pa import _theme_budget_block, _u0
    from apps_rg.runtime.validators.ibm_narrative_x2 import (
        IBM_RESUME_JARGON_BANNED_PHRASES,
        ibm_narrative_material_fact_ids_for_sentence,
        ibm_narrative_mechanism_support_observation,
    )
    from apps_rg.runtime.validators.narrative_quality_x2 import (
        check_narrative_bullet_cosine_similarity,
        check_narrative_seniority_floor,
        check_narrative_technical_specificity,
    )

    ibm_tpl_text = (
        RGE_ROOT / "src/apps_rg/prompt_assembly/templates/ibm_position_narrative_v1.yaml"
    ).read_text(encoding="utf-8")
    ibm_pa_text = (
        RGE_ROOT / "src/apps_rg/runtime/sections/ibm_narrative_pa.py"
    ).read_text(encoding="utf-8")
    companion_text = (
        "- bul_ibm_001: Architected enterprise NLP and ML decision-support pipelines with IBM Watson Studio "
        "and data lineage governance to convert unstructured regulatory and risk signals into actionable "
        "compliance workflows and auditable model explainability across banking and insurance institutions.\n"
        "- bul_ibm_002: Directed portfolio analytics and ML-enabled decision support workflows that connected "
        "scenario analysis, business rules, and containerized HPC stress testing across regulated insurers "
        "and financial institutions, compressing CCAR and derivative stress-test cycles from weeks to hours.\n"
        "- bul_ibm_003: Led enterprise AWS modernization architecture for regulated insurers and financial "
        "institutions by decomposing legacy on-prem workloads into cloud-native microservices and BCBS "
        "239-aligned cloud reference architectures, sustaining 99.9% production uptime."
    )

    budget_block = _theme_budget_block(companion_text)
    partner, internal = {"target_title": "Head of AI Partnerships"}, {"target_title": "Chief AI Officer"}
    u0_text = _u0(companion_text, partner)
    rewrite_text = _ibm_judge_rewrite_prompt(monkeypatch, tmp_path / "partner", companion_text, partner)

    for surface in (ibm_tpl_text, ibm_pa_text, budget_block, u0_text, rewrite_text):
        assert "client leadership" in surface
        assert "guide compliant enterprise decisions" in surface
        assert "AWS and cloud architecture" in surface
        assert "executive workshops" in surface
        assert "commercial pilot validation" in surface
        assert "reusable AWS/AI accelerators" in surface

    # The writer is told "enterprise value realization" is filler, so no surface may also ask for it.
    for surface in (ibm_tpl_text, budget_block, u0_text, rewrite_text):
        assert "enterprise value realization" not in surface
    assert "generic AI filler like 'advance adoption and enterprise value' or 'enterprise value realization'" in ibm_pa_text

    # An internal CIO/CAIO target is never steered to the partner remit, in the draft or in the rewrite.
    for surface in (
        _u0(companion_text, internal),
        _ibm_judge_rewrite_prompt(monkeypatch, tmp_path / "internal", companion_text, internal),
    ):
        assert "enterprise AWS/cloud modernization" in surface
        assert "do NOT frame around pre-sales workshops, pilot validation" in surface
        assert "executive workshops" not in surface
        assert "commercial pilot validation" not in surface

    # Stale rewrite instructions that tripped X2 theme/mechanism gates are removed.
    assert "analytics/BI governance" not in rewrite_text
    assert "partner solution advisory" not in rewrite_text

    # Deterministic X2 jargon guard rejects both p_388180 synthetic filler and p_acb830 Partner remit echo.
    bad_sentence = (
        "Championed regulated banking and insurance client leadership at IBM, connecting ML decision "
        "support with AWS and cloud architecture to guide compliant enterprise decisions."
    )
    bad_hits = [p for p in IBM_RESUME_JARGON_BANNED_PHRASES if p in bad_sentence.lower()]
    assert "client leadership" in bad_hits
    assert "guide compliant enterprise decisions" in bad_hits

    bad_partner_remit = (
        "Anchored IBM’s Lead Client Partner remit in AWS modernization and ML-informed decision "
        "support for regulated financial institutions."
    )
    assert "partner remit" in [
        p for p in IBM_RESUME_JARGON_BANNED_PHRASES if p in bad_partner_remit.lower()
    ]
    assert "frame the Lead Client Partner operating remit" not in u0_text
    assert "frame the IBM Lead Client Partner operating remit" not in budget_block

    # Concrete Lead Client Partner operating remit sentence passes all core deterministic checks.
    good_sentence = (
        "Anchored executive workshops, commercial pilot validation, and reusable AWS and AI "
        "accelerators at IBM to drive enterprise adoption and value realization across regulated "
        "banking and insurance accounts."
    )
    assert not [p for p in IBM_RESUME_JARGON_BANNED_PHRASES if p in good_sentence.lower()]
    assert check_narrative_seniority_floor(good_sentence).passed
    assert check_narrative_technical_specificity(good_sentence).passed
    themes = ibm_narrative_material_fact_ids_for_sentence(good_sentence, companion_text)
    assert not any(t.startswith("unsupported_companion_theme:") for t in themes), themes
    ledger = [{"claim_text": good_sentence, "source_fact_ids": ["bul_ibm_003"]}]
    mech = ibm_narrative_mechanism_support_observation(good_sentence, ledger, companion_text)
    assert mech["unsupported_mechanisms"] == []
    assert "aws" in mech["mechanisms"]
    cosine_res = check_narrative_bullet_cosine_similarity(good_sentence, companion_text)
    assert cosine_res.passed, cosine_res.failure_reason



def test_hyphenated_headcount_surfaces_leadership_scope_like_prompt_exemplar() -> None:
    """A run drafted the prompt exemplar's '[A]-person engineering and data organizations' shape with a
    real headcount and X2 rejected it as missing leadership scale, burning the turn reserved for judge
    feedback. Hyphenated headcounts and 'engineering and data organization' must count as scale."""
    from apps_rg.runtime.contracts.prompt_validator_vocab_ssot import (
        evaluate_executive_summary_leadership_scope,
    )

    ledger = [{"claim_text": "S2", "source_fact_ids": ["metric_slalom_consulting_engineering_footprint_scale"]}]
    hyphenated = (
        "Directed a 105-person engineering and data organization across complex enterprise AI and "
        "analytics portfolios, cutting regulatory findings by 35%."
    )
    ok, reason = evaluate_executive_summary_leadership_scope(hyphenated, ledger)
    assert ok, reason
    assert evaluate_executive_summary_leadership_scope(
        "Led an engineering and data organization that cut release cycle time by 40%.", ledger
    )[0]
    # The scale sentence must also carry an outcome or mechanism: the strict judge failed this exact
    # "... with sustained operational discipline" shape as filler, so X2 now rejects it up front.
    filler_ok, filler_reason = evaluate_executive_summary_leadership_scope(
        "Directed a 105-person engineering and data organization across complex enterprise AI and "
        "analytics portfolios with sustained operational discipline.",
        ledger,
    )
    assert not filler_ok and filler_reason.startswith("scale_sentence_filler:")
    # Placeholder exemplars and non-headcount hyphenations still do not count as verified scale.
    assert not evaluate_executive_summary_leadership_scope(
        "Directed [A]-person engineering and data organizations across cloud transformations.", ledger
    )[0]
    assert not evaluate_executive_summary_leadership_scope("Delivered a 2-week pilot across three teams.", ledger)[0]

    summary = VERIFIED_EXECUTIVE_ALTITUDE_SUMMARY.replace(
        "105 software engineers and data leaders", "a 105-person engineering and data organization"
    )
    assert summary != VERIFIED_EXECUTIVE_ALTITUDE_SUMMARY
    gates = evaluate_executive_summary_v2_x2(
        resume_display_text=summary,
        claim_ledger=[{"claim_text": "S2", "source_fact_ids": ["reb_slalom_engineering_practice_leadership"]}],
        parsed_output={"resume_display_text": summary, "jd_alignment": {"jd_used_as_proof": False}},
        allowed_fact_ids=ALLOWED_IDS,
        verified_numbers=VERIFIED_NUMBERS,
        verified_corpus_lower=VERIFIED_CORPUS,
        target_company="New York Life Insurance Company",
        jd_text=NYL_JD_TEXT,
        target_role=NYL_TARGET_ROLE,
        briefing_text=NYL_BRIEFING_TEXT,
        credential_elevation_ids=("cert_fsa_001", "edu_columbia_ms_001"),
    )
    assert _gate_map(gates)["x2_executive_summary_leadership_scope_present"]["pass"] is True
