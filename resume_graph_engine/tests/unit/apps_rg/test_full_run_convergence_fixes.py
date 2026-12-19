"""Unit tests for Full 11/11 E2E Resume Convergence fixes (Waves 1 to 4)."""
from __future__ import annotations

import json
import threading
import time
from pathlib import Path
from typing import Any

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parents[4]


# ---------------------------------------------------------------------------
# Wave 1: Keyless IDE CLI Single-Draft Passthrough & Scaled Repair Budgets
# ---------------------------------------------------------------------------


def test_wave1_ide_cli_frozen_allocation_defaults_self_consistency_to_single_draft(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from apps_rg.runtime.c0.allocation.contracts_and_validation import ALLOCATION_PLAN_ENV
    from apps_rg.runtime.reasoning.bullet_lane_self_consistency import self_consistency_path_count
    from apps_rg.runtime.reasoning.bullet_pool_sync_helpers import (
        resolve_competencies_lane_sc_budgets,
        resolve_employment_lane_sc_budgets,
    )
    from apps_rg.runtime.reasoning.employment_bullet_pool import (
        adaptive_sc_enabled_for_lane,
        build_employment_targeting_context,
        ide_cli_frozen_single_draft_active,
        max_employment_regen_rounds,
        max_sc_path_count_for_lane,
        sc_path_count_for_lane,
    )
    from apps_rg.runtime.validators.executive_summary_x2 import required_judges_for_section

    monkeypatch.delenv("APPS_RG_SELF_CONSISTENCY_PATHS", raising=False)
    monkeypatch.delenv("APPS_RG_SELF_CONSISTENCY_PATH_CAP", raising=False)
    monkeypatch.setenv("APPS_RG_GENERATION_TRANSPORT", "ide_cli")

    # Without a frozen allocation, explicit multi-path defaults remain intact
    monkeypatch.delenv(ALLOCATION_PLAN_ENV, raising=False)
    assert ide_cli_frozen_single_draft_active() is False
    assert self_consistency_path_count("unify_bullets") == 2
    assert self_consistency_path_count("ibm_bullets") == 2
    assert self_consistency_path_count("competencies") == 4

    # With ide_cli + frozen whole-resume graph allocation, every bullet/competencies lane defaults to 1
    monkeypatch.setenv(ALLOCATION_PLAN_ENV, "/tmp/fake_frozen_allocation_plan.json")
    assert ide_cli_frozen_single_draft_active() is True
    for lane in (
        "slalom_bullets",
        "unify_bullets",
        "ibm_bullets",
        "insurtech_bullets",
        "ey_bullets",
        "competencies",
    ):
        assert self_consistency_path_count(lane) == 1, lane
        assert max_sc_path_count_for_lane(lane) == 1, lane

    ctx = build_employment_targeting_context(
        {
            "allowed_fact_ids": ["bul_unify_001"],
            "selected_fact_plan": {"facts": [], "allocation_assignments": [{"section_id": "unify_bullets"}]},
        },
        section_lane="unify_bullets",
    )
    assert ctx["frozen_allocation_materialized"] is True
    init_p, max_p, adap, cfg_r, max_r = resolve_employment_lane_sc_budgets(
        section_lane="unify_bullets",
        targeting_context=ctx,
        judge_mode="blocked_if_unavailable",
        sc_path_count_fn=sc_path_count_for_lane,
        max_sc_path_count_fn=max_sc_path_count_for_lane,
        adaptive_sc_fn=adaptive_sc_enabled_for_lane,
        max_regen_fn=max_employment_regen_rounds,
    )
    assert (init_p, max_p, adap, cfg_r, max_r) == (1, 1, False, 0, 0)

    comp_max_p, comp_max_r = resolve_competencies_lane_sc_budgets(
        section_lane="competencies",
        targeting_context={"frozen_allocation_materialized": True},
        judge_mode="blocked_if_unavailable",
        max_sc_path_count_fn=max_sc_path_count_for_lane,
        max_regen_fn=lambda: 2,
    )
    assert (comp_max_p, comp_max_r) == (1, 0)

    # Explicit env override wins over single-draft default
    monkeypatch.setenv("APPS_RG_SELF_CONSISTENCY_PATHS", "3")
    assert ide_cli_frozen_single_draft_active() is False
    assert self_consistency_path_count("unify_bullets") == 3
    assert max_sc_path_count_for_lane("unify_bullets") == 3

    # External API transport keeps normal multi-path defaults even when allocation plan is set
    monkeypatch.delenv("APPS_RG_SELF_CONSISTENCY_PATHS", raising=False)
    monkeypatch.setenv("APPS_RG_GENERATION_TRANSPORT", "external_api")
    assert ide_cli_frozen_single_draft_active() is False
    assert self_consistency_path_count("unify_bullets") == 2

    # Cross-family blind Judge v3 evaluators remain required and untouched
    for section in ("headline", "executive_summary"):
        judges = required_judges_for_section(section)
        assert len(judges) == 2
        assert set(judges) == {"gemini_pro", "openai_chatgpt"}
    for section in ("unify_bullets", "competencies"):
        assert len(required_judges_for_section(section)) >= 1


def test_wave1_mirrored_provider_profiles_and_scaled_timeout_resolvers(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from apps_rg.runtime.orchestration.patch_run import (
        DEFAULT_PATCH_LANE_TIMEOUT_SECONDS,
        DEFAULT_PATCH_RUN_TIMEOUT_SECONDS,
        resolve_patch_lane_timeout_s,
        resolve_patch_run_timeout_s,
    )
    from apps_rg.runtime.providers.wallclock_http_guard import (
        DEFAULT_WHOLE_RESUME_TIMEOUT_SECONDS,
        WHOLE_RUN_DEADLINE_ENV,
        resolve_reserved_patch_budget_s,
        resolve_section_lane_timeout_s,
        resolve_section_run_timeout_s,
    )

    root_cfg_path = REPO_ROOT / "config" / "provider_profiles.yaml"
    app_cfg_path = REPO_ROOT / "resume_graph_engine" / "src" / "apps_rg" / "config" / "provider_profiles.yaml"
    assert root_cfg_path.read_text(encoding="utf-8") == app_cfg_path.read_text(encoding="utf-8")

    cfg = yaml.safe_load(app_cfg_path.read_text(encoding="utf-8"))
    sd = cfg["runtime_limits"]["section_dispatch"]
    assert sd["lane_timeout_seconds"] == 600
    assert sd["run_timeout_seconds"] == 1500
    assert sd["patch_run_timeout_seconds"] == 1800
    assert sd["patch_lane_timeout_seconds"] == 900

    for env_key in (
        "APPS_RG_SECTION_LANE_TIMEOUT_SECONDS",
        "APPS_RG_SECTION_RUN_TIMEOUT_SECONDS",
        "APPS_RG_SECTION_RUN_BUDGET_SECONDS",
        "APPS_RG_PATCH_LANE_TIMEOUT_SECONDS",
        "APPS_RG_PATCH_RUN_TIMEOUT_SECONDS",
        WHOLE_RUN_DEADLINE_ENV,
    ):
        monkeypatch.delenv(env_key, raising=False)

    assert DEFAULT_WHOLE_RESUME_TIMEOUT_SECONDS == 1500.0
    assert DEFAULT_PATCH_LANE_TIMEOUT_SECONDS == 900.0
    assert DEFAULT_PATCH_RUN_TIMEOUT_SECONDS == 1800.0
    assert resolve_section_lane_timeout_s() == 600.0
    assert resolve_section_run_timeout_s() == 1500.0
    assert resolve_reserved_patch_budget_s() == 1800.0
    assert resolve_patch_run_timeout_s() == 1800.0
    assert resolve_patch_lane_timeout_s() == 900.0


def test_wave1_phase1_dispatcher_caps_ide_cli_parallelism_to_3_unless_pinned(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    from apps_rg.runtime.orchestration.managed_section_lane_dispatcher import (
        IDE_CLI_DEFAULT_PHASE1_MAX_PARALLEL,
        dispatch_phase1_lanes_managed,
        resolve_effective_phase1_max_parallel,
    )
    from apps_rg.runtime.orchestration.section_lane_executor import LaneExecutionContext

    live_ctx = LaneExecutionContext(
        sections_root=str(tmp_path / "lanes"),
        target_company="New York Life",
        target_role="VP, Head of Artificial Intelligence",
        job_description_ref="",
        job_description_text="Lead enterprise AI platforms.",
        manual_brief="",
        lane_provider=lambda _lane: "external_claude",
        lane_x1d_judges="gemini_pro,openai_chatgpt",
        lane_mock_judges=False,
    )

    monkeypatch.delenv("APPS_RG_PHASE1_MAX_PARALLEL", raising=False)
    monkeypatch.setenv("APPS_RG_MODULAR_R4_SECTIONS_ROOT", "")
    monkeypatch.setenv("APPS_RG_GENERATION_TRANSPORT", "ide_cli")
    assert IDE_CLI_DEFAULT_PHASE1_MAX_PARALLEL == 3
    assert resolve_effective_phase1_max_parallel(7, ctx=live_ctx, selected_count=11) == 3

    # Runtime concurrency proof across 7 independent Stage-0 lanes
    active = 0
    peak = 0
    lock = threading.Lock()

    def _dispatch(**kwargs: Any) -> dict[str, Any]:
        nonlocal active, peak
        with lock:
            active += 1
            peak = max(peak, active)
        time.sleep(0.05)
        with lock:
            active -= 1
        return {"section": str(kwargs.get("section") or ""), "exit_status": "success"}

    stage0_lanes = (
        "competencies",
        "slalom_bullets",
        "unify_bullets",
        "ibm_bullets",
        "insurtech_bullets",
        "executive_summary",
        "headline",
    )
    outcomes = dispatch_phase1_lanes_managed(
        stage0_lanes,
        live_ctx,
        dispatch_fn=_dispatch,
        parallel=True,
        max_parallel=7,
    )
    assert len(outcomes) == 7
    assert peak <= 3

    # Explicit operator pin overrides the ide_cli cap
    monkeypatch.setenv("APPS_RG_PHASE1_MAX_PARALLEL", "7")
    assert resolve_effective_phase1_max_parallel(7, ctx=live_ctx, selected_count=11) == 7

    # External API transport keeps requested parallelism
    monkeypatch.delenv("APPS_RG_PHASE1_MAX_PARALLEL", raising=False)
    monkeypatch.setenv("APPS_RG_GENERATION_TRANSPORT", "external_api")
    assert resolve_effective_phase1_max_parallel(7, ctx=live_ctx, selected_count=11) == 7


# ---------------------------------------------------------------------------
# Wave 2: Value-Proposition Headline (Capabilities First, Zero Title Inflation)
# ---------------------------------------------------------------------------


def _headline_gate_kwargs(headline: str, **overrides: Any) -> dict[str, Any]:
    parts = [p.strip() for p in headline.split(" | ")]
    claim_ledger = (
        [{"claim_text": seg, "source_fact_ids": ["bul_1"]} for seg in parts[1:4]]
        if len(parts) == 4
        else [{"claim_text": headline, "source_fact_ids": ["bul_1"]}]
    )
    parsed = {
        "headline_line": headline,
        "selected_fact_plan": {
            "section_id": "headline",
            "required_fact_ids": ["bul_1"],
            "facts": [
                {
                    "fact_id": "bul_1",
                    "claim_text": (
                        "Architected Regulated Agentic Platforms, Production Model Governance, "
                        "Financial Risk Systems, Distributed AI Infrastructure, Runtime Governance Controls, "
                        "Regulated Enterprise Systems, Cloud Data Platforms, and Regulated Delivery Platforms."
                    ),
                }
            ],
        },
        "claim_ledger": claim_ledger,
        "jd_alignment": {
            "targeting_only": True,
            "jd_used_as_proof": False,
            "briefing_used_as_proof": False,
            "selected_theme": "regulated_agentic_ai",
            "anti_stuffing_check": "passed",
        },
        "gap_notes": [],
        "change_log": [],
        "self_check": {},
    }
    base: dict[str, Any] = {
        "parsed_output": parsed,
        "claim_ledger": claim_ledger,
        "jd_text": "Lead enterprise artificial intelligence platforms and governance.",
        "target_company": "New York Life Insurance Company",
        "target_title": "VP, Head of Artificial Intelligence",
        "resume_support_blob": json.dumps({"employment": [], "header": {"name": "Amit Ayer"}}),
        "employer_names_lower": ["slalom", "unify consulting", "ibm"],
        "allowed_fact_ids": {"bul_1"},
        "runtime_generation_status": "MOCKED",
        "provider_requested": "mock",
        "provider_attempted": "mock",
        "raw_output": json.dumps(parsed),
        "x1d_judges": [
            {"provider_key": "gemini_pro", "evaluator_mode": "MOCKED", "provider_blocked": False},
            {"provider_key": "openai_chatgpt", "evaluator_mode": "MOCKED", "provider_blocked": False},
        ],
        "companion_context": "",
        "text_claim_coverage": {
            "schema": "headline_text_claim_coverage_v1",
            "overall_pass": True,
            "segments": [],
        },
    }
    base.update(overrides)
    return base


@pytest.mark.parametrize(
    "headline",
    [
        "Enterprise AI Transformation Leader | Regulated Agentic Platforms | Production Model Governance | Financial Risk Systems",
        "Regulated Agentic AI Architect | Distributed AI Infrastructure | Runtime Governance Controls | Financial Risk Systems",
        "Production AI Platform Leader | Regulated Agentic Platforms | Runtime Governance Controls | Financial Risk Systems",
        "Enterprise AI & Risk Executive | Regulated Agentic Platforms | Runtime Governance Controls | Cloud Data Platforms",
        "Agentic AI Systems Leader | Enterprise AI Architecture | Runtime Governance Controls | Regulated Delivery Platforms",
    ],
)
def test_wave2_capability_first_value_prop_headlines_pass_all_gates(headline: str) -> None:
    from apps_rg.runtime.claim_ledger.headline_claim_ledger import _headline_positioning_segments
    from apps_rg.runtime.validators.headline_quality_x2 import (
        check_headline_compact_four_segment_format,
        check_headline_no_narrowing_it_labels,
        check_headline_positioning_families,
        check_headline_seniority_floor,
    )
    from apps_rg.runtime.validators.headline_x2 import (
        has_valid_headline_prefix,
        run_headline_x2_gates,
    )

    assert has_valid_headline_prefix(headline) is True
    assert _headline_positioning_segments(headline) is not None
    assert check_headline_seniority_floor(headline).passed is True
    assert check_headline_no_narrowing_it_labels(headline).passed is True
    assert check_headline_positioning_families(headline, min_families=2).passed is True
    assert check_headline_compact_four_segment_format(headline).passed is True

    gates = run_headline_x2_gates(headline_line=headline, **_headline_gate_kwargs(headline))
    failed = [g.gate_id for g in gates if not g.pass_]
    assert failed == [], f"Unexpected X2 failures for {headline!r}: {failed}"


@pytest.mark.parametrize(
    "inflated_headline",
    [
        "SVP Engineering | Regulated Agentic Platforms | Production ML Governance | Financial Risk Systems",
        "SVP Enterprise Architecture | Regulated Agentic Platforms | Production ML Governance | Financial Risk Systems",
        "Senior Vice President AI | Regulated Agentic Platforms | Production ML Governance | Financial Risk Systems",
        "Chief AI Officer | Regulated Agentic Platforms | Production ML Governance | Financial Risk Systems",
        "CTO | Regulated Agentic Platforms | Production ML Governance | Financial Risk Systems",
        "VP Artificial Intelligence | Regulated Agentic Platforms | Production ML Governance | Financial Risk Systems",
    ],
)
def test_wave2_inflated_job_titles_fail_closed(inflated_headline: str) -> None:
    from apps_rg.runtime.validators.headline_quality_x2 import check_headline_seniority_floor
    from apps_rg.runtime.validators.headline_x2 import (
        has_valid_headline_prefix,
        run_headline_x2_gates,
    )

    assert has_valid_headline_prefix(inflated_headline) is False
    assert check_headline_seniority_floor(inflated_headline).passed is False
    gates = run_headline_x2_gates(
        headline_line=inflated_headline,
        **_headline_gate_kwargs(inflated_headline),
    )
    failed = {g.gate_id for g in gates if not g.pass_}
    assert "x2_headline_pipe_four_segments" in failed
    assert "x2_headline_no_title_inflation" in failed


def test_wave2_narrowing_labels_name_leaks_metrics_and_duplicates_fail_closed() -> None:
    from apps_rg.runtime.validators.headline_quality_x2 import (
        check_headline_no_narrowing_it_labels,
        check_headline_seniority_floor,
    )
    from apps_rg.runtime.validators.headline_x2 import run_headline_x2_gates

    # Narrowing IT label in Segment 1
    narrow = "IT Modernization Leader | Regulated Agentic Platforms | Production ML Governance | Financial Risk Systems"
    assert check_headline_seniority_floor(narrow).passed is False
    assert check_headline_no_narrowing_it_labels(narrow).passed is False

    # Candidate personal name leak
    name_leak = "Amit Ayer AI Leader | Regulated Agentic Platforms | Production ML Governance | Financial Risk Systems"
    gates_name = run_headline_x2_gates(headline_line=name_leak, **_headline_gate_kwargs(name_leak))
    assert "x2_headline_no_candidate_name_tokens" in {g.gate_id for g in gates_name if not g.pass_}

    # Metric token leak
    metric_hl = "Enterprise AI Platform Leader | $22M Agentic Platforms | Production ML Governance | Financial Risk Systems"
    gates_metric = run_headline_x2_gates(headline_line=metric_hl, **_headline_gate_kwargs(metric_hl))
    assert "x2_headline_no_metrics" in {g.gate_id for g in gates_metric if not g.pass_}

    # Duplicate segment themes
    dup_hl = "Enterprise AI Platform Leader | Regulated Agentic Platforms | Regulated Agentic Platforms | Financial Risk Systems"
    gates_dup = run_headline_x2_gates(headline_line=dup_hl, **_headline_gate_kwargs(dup_hl))
    assert "x2_headline_segments_quality" in {g.gate_id for g in gates_dup if not g.pass_}


def test_wave2_anchor_derivation_and_template_have_zero_svp_title_contradictions() -> None:
    from apps_rg.runtime.sections.headline_positioning_evidence import derive_headline_title_anchor
    from apps_rg.runtime.validators.headline_x2 import has_valid_headline_prefix

    for role in (
        "VP, Head of Artificial Intelligence",
        "SVP Engineering",
        "Senior Vice President, Enterprise Architecture",
        "Chief AI Officer",
        "Head of Forward Deployed Engineering",
    ):
        anchor = derive_headline_title_anchor(role)
        assert has_valid_headline_prefix(f"{anchor} | Agentic AI Platforms | Runtime Governance | Regulated Systems"), anchor
        assert not anchor.startswith(("SVP", "Senior Vice President", "VP", "Chief", "CTO")), anchor

    template_text = (
        REPO_ROOT
        / "resume_graph_engine"
        / "src"
        / "apps_rg"
        / "prompt_assembly"
        / "templates"
        / "headline_tailor_v1.yaml"
    ).read_text(encoding="utf-8")
    assert "exact prefix SVP Engineering" not in template_text
    assert "must start with an approved SVP" not in template_text
    assert "value proposition" in template_text.lower()


# ---------------------------------------------------------------------------
# Wave 3: Unify 5-Slot Parity, Slalom Display Authority, & InsurTech 3-Slot
# ---------------------------------------------------------------------------


def test_wave3_unify_5slot_traversal_receipt_has_zero_empty_axes() -> None:
    from apps_rg.runtime.sections.unify_role_episode_evidence import (
        build_unify_graph_traversal_sufficiency_receipt,
        build_unify_role_episode_section_packet,
    )

    packet = build_unify_role_episode_section_packet("unify_bullets")
    slot_map_5 = {
        "bul_unify_001": "reb_unify_agentic_platform_architecture",
        "bul_unify_002": "reb_unify_hyperscaler_joint_solution_architecture",
        "bul_unify_003": "reb_unify_distributed_ecosystem_engineering",
        "bul_unify_005": "reb_unify_partner_channel_cosell",
        "bul_unify_006": "reb_unify_platform_commercialization_leadership",
    }
    receipt = build_unify_graph_traversal_sufficiency_receipt(
        section_id="unify_bullets",
        target_role_profile="insurance_it_strategy",
        slot_bundle_map=slot_map_5,
        packet=packet,
    )
    axis_cov = receipt["role_specific_axis_coverage"]
    assert "" not in axis_cov["required_axes"]
    assert axis_cov["missing_axes"] == []
    assert len(axis_cov["required_axes"]) == 5
    assert receipt["selected_role_episode_root_count"] == 5
    assert receipt["candidate_conservation"]["pass"] is True


def test_wave3_unify_5slot_normalization_drops_unallocated_004_and_strips_graph_ids() -> None:
    from apps_rg.runtime.sections.unify_bullets.normalization import active_unify_bullet_slot_ids
    from apps_rg.runtime.sections.unify_bullets.repairs import normalize_unify_parsed_without_ledger_synthesis
    from apps_rg.runtime.sections.unify_bullets_pa import _legacy_i0
    from apps_rg.runtime.validators.unify_x2.gate_evals import _eval_unify_scope_and_leakage

    allocated_slots = ("bul_unify_001", "bul_unify_002", "bul_unify_003", "bul_unify_005", "bul_unify_006")
    plan_facts = [
        {"fact_id": "bul_unify_001", "candidate_fact_id": "fact_engineering_platform_001", "claim_text": "Architected governed agentic AI platform."},
        {"fact_id": "bul_unify_002", "candidate_fact_id": "fact_partnerships_gtm_004", "claim_text": "Directed hyperscaler joint solution roadmaps."},
        {"fact_id": "bul_unify_003", "candidate_fact_id": "fact_engineering_platform_005", "claim_text": "Built distributed lakehouse and API services."},
        {"fact_id": "bul_unify_005", "candidate_fact_id": "fact_partnerships_gtm_001", "claim_text": "Built global AI partner co-sell channel program."},
        {"fact_id": "bul_unify_006", "candidate_fact_id": "fact_engineering_platform_006", "claim_text": "Commercialized AI platform generating $22M IP-led revenue."},
    ]
    allowed_ids = {
        "bul_unify_001", "bul_unify_002", "bul_unify_003", "bul_unify_005", "bul_unify_006",
        "fact_engineering_platform_001", "fact_partnerships_gtm_004", "fact_engineering_platform_005",
        "fact_partnerships_gtm_001", "fact_engineering_platform_006",
    }
    runtime_payload = {
        "unify_header": {
            "employer": "Unify Consulting",
            "title": "SVP Engineering, Agentic AI Platforms",
            "location": "Boca Raton, FL",
            "start_date": "2023-02",
            "end_date": "present",
        },
        "selected_fact_plan": {
            "section_id": "unify_bullets",
            "facts": plan_facts,
            "unify_bullet_slot_bundle_map_resolved": {
                "bul_unify_001": "reb_unify_agentic_platform_architecture",
                "bul_unify_002": "reb_unify_hyperscaler_joint_solution_architecture",
                "bul_unify_003": "reb_unify_distributed_ecosystem_engineering",
                "bul_unify_005": "reb_unify_partner_channel_cosell",
                "bul_unify_006": "reb_unify_platform_commercialization_leadership",
            },
        },
        "allowed_fact_ids": sorted(allowed_ids),
    }

    assert active_unify_bullet_slot_ids(runtime_payload) == allocated_slots
    i0 = _legacy_i0(runtime_payload)
    assert "Exactly 5 bullets" in i0
    assert "bul_unify_005" in i0
    assert "bul_unify_004" not in i0

    # Simulate model emitting unallocated bul_unify_004 AND leaking metric_*/reb_*/skill_* into source_fact_ids
    parsed_raw = {
        "bullets": [
            {
                "bullet_id": "bul_unify_001",
                "bullet_text": "Architected governed agentic control planes enforcing deterministic routing across enterprise workflows.",
                "source_fact_ids": ["bul_unify_001", "fact_engineering_platform_001", "reb_unify_agentic_platform_architecture", "skill_governed_agentic_systems_architecture"],
                "has_metric": False,
                "metric_raw": "",
            },
            {
                "bullet_id": "bul_unify_002",
                "bullet_text": "Directed hyperscaler joint solution roadmaps accelerating executive pre-sales alignment.",
                "source_fact_ids": ["bul_unify_002", "fact_partnerships_gtm_004", "metric_unify_presales_executive_architecture_alignment"],
                "has_metric": False,
                "metric_raw": "",
            },
            {
                "bullet_id": "bul_unify_003",
                "bullet_text": "Engineered distributed Databricks lakehouse services sustaining high-availability AI operations.",
                "source_fact_ids": ["bul_unify_003", "fact_engineering_platform_005", "skill_sr_cloud_data_platform_engineering"],
                "has_metric": False,
                "metric_raw": "",
            },
            {
                "bullet_id": "bul_unify_004",
                "bullet_text": "Unallocated duplicate bullet that must be dropped cleanly.",
                "source_fact_ids": ["fact_engineering_platform_006", "metric_unify_22m_ip_led_revenue", "reb_unify_platform_commercialization_leadership", "skill_agentic_platform_productization"],
                "has_metric": True,
                "metric_raw": "$22M",
            },
            {
                "bullet_id": "bul_unify_005",
                "bullet_text": "Established global AI partner co-sell motions driving 30% bundling expansion across enterprise accounts.",
                "source_fact_ids": ["bul_unify_005", "fact_partnerships_gtm_001", "metric_unify_cosell_bundling_upsell_30pct", "skill_partner_co_selling"],
                "has_metric": True,
                "metric_raw": "30%",
            },
            {
                "bullet_id": "bul_unify_006",
                "bullet_text": "Commercialized reusable agentic AI services producing $22M IP-led revenue and 20% gross-margin expansion.",
                "source_fact_ids": ["bul_unify_006", "fact_engineering_platform_006", "metric_unify_22m_ip_led_revenue", "reb_unify_platform_commercialization_leadership", "skill_ai_platform_commercialization"],
                "has_metric": True,
                "metric_raw": "$22M",
            },
        ],
        "change_log": [
            {"bullet_id": bid, "graph_skill_node_ids": [], "metric_outcome_ids": []}
            for bid in ("bul_unify_001", "bul_unify_002", "bul_unify_003", "bul_unify_004", "bul_unify_005", "bul_unify_006")
        ],
        "claim_ledger": [],
    }

    normalized = normalize_unify_parsed_without_ledger_synthesis(
        parsed_raw, runtime_payload, allow_prose_mutation=False
    )
    assert normalized is not None
    emitted_ids = [b["bullet_id"] for b in normalized["bullets"]]
    assert emitted_ids == list(allocated_slots)
    assert "bul_unify_004" not in emitted_ids
    for row in normalized["bullets"]:
        for sid in row["source_fact_ids"]:
            assert not sid.startswith(("metric_", "reb_", "skill_")), sid
    for cl in normalized["claim_ledger"]:
        for sid in cl["source_fact_ids"]:
            assert not sid.startswith(("metric_", "reb_", "skill_")), sid
    # Stripped graph provenance retained in change_log
    cl_006 = next(r for r in normalized["change_log"] if isinstance(r, dict) and r.get("bullet_id") == "bul_unify_006")
    assert "metric_unify_22m_ip_led_revenue" in cl_006["metric_outcome_ids"]
    assert "skill_ai_platform_commercialization" in cl_006["graph_skill_node_ids"]

    scope_ok, _sids, _thr, scope_fail, _ser, cov_ok, out_ids, _lr, _ct, _cm, _mg = _eval_unify_scope_and_leakage(
        bullets=normalized["bullets"],
        parsed_output=normalized,
        po_raw=normalized,
        claim_ledger=normalized["claim_ledger"],
        allowed_fact_ids=allowed_ids,
        proof_pool_metadata={"proof_pool_type": "augmented_skills_graph"},
        plan_raw=runtime_payload["selected_fact_plan"],
        plan_facts=plan_facts,
    )
    assert scope_ok is True, scope_fail
    assert cov_ok is True
    assert out_ids == set(allocated_slots)


@pytest.mark.parametrize("slot_count", [3, 4])
def test_wave3_slalom_passthrough_sets_display_text_authority_and_dynamic_count(slot_count: int) -> None:
    from apps_rg.runtime.sections.role_episode.lane_config import _ROLE_LANES
    from apps_rg.runtime.sections.role_episode.materialization import _materialize_bullet_generation
    from apps_rg.runtime.sections.role_episode.x2_gates import run_role_episode_x2_gates

    cfg = _ROLE_LANES["slalom_bullets"]
    base_facts = [
        {
            "fact_id": "bul_slalom_001",
            "claim_text": "Architected production multi-agent orchestration across utility AI engagements targeting 20% call-center deflection.",
        },
        {
            "fact_id": "bul_slalom_002",
            "claim_text": "Productized modular agentic architecture with strict boundary contracts compressing engineering turnaround with zero drift.",
        },
        {
            "fact_id": "bul_slalom_003",
            "claim_text": "Directed Google Cloud, Anthropic Claude, and OpenAI partner co-sell scaling Gemini Enterprise from 750 to 5,750+ seats.",
        },
        {
            "fact_id": "bul_slalom_004",
            "claim_text": "Engineered outcome-based agentic evaluation harnesses enforcing 100% gate conformance across enterprise workflows.",
        },
    ]
    facts = base_facts[:slot_count]
    allowed = [f["fact_id"] for f in facts]
    selected_plan = {
        "facts": facts,
        "allocation_assignments": [
            {"section_id": "slalom_bullets", "claim_unit_id": f"slalom_bullets:{fid}"}
            for fid in allowed
        ],
    }
    parsed = {
        "bullets": [
            {"bullet_id": f["fact_id"], "bullet_text": f["claim_text"], "source_fact_ids": [f["fact_id"]]}
            for f in facts
        ]
    }
    bullets, receipt = _materialize_bullet_generation(
        cfg=cfg,
        parsed=parsed,
        parse_error="",
        provider_runtime_generation_status="REAL_LLM",
        facts=facts,
        allowed=allowed,
        graph_packet_digest="digest://slalom",
        selected_fact_plan=selected_plan,
    )
    assert len(bullets) == slot_count
    assert receipt["final_materialized_acceptance_ok"] is True
    assert receipt["display_text_authority"] == "model_selected_graph_bound_surface"
    assert receipt["generation_method"] == "llm_selected_graph_bound_surface"

    l2 = {
        "bullets": bullets,
        "claim_ledger": [{"claim_text": b["bullet_text"], "source_fact_ids": b["source_fact_ids"]} for b in bullets],
        "selected_fact_plan": selected_plan,
        "role_episode_bundle_consumed": True,
        **receipt,
    }
    gates = {
        g["gate_id"]: g
        for g in run_role_episode_x2_gates(
            section_id="slalom_bullets",
            l2=l2,
            allowed=allowed,
            runtime_generation_status="REAL_LLM",
        )
    }
    assert gates["x2_slalom_bullets_display_text_proof_authorized"]["pass"] is True
    assert gates[f"x2_slalom_bullets_bullet_count_{slot_count}"]["pass"] is True

    # Negative witness: empty display_text_authority with paraphrased text must fail closed
    l2_bad = {
        **l2,
        "display_text_authority": "",
        "bullets": [{**bullets[0], "bullet_text": "Paraphrased bullet text not matching verbatim claim."}],
    }
    bad_gates = {
        g["gate_id"]: g
        for g in run_role_episode_x2_gates(
            section_id="slalom_bullets",
            l2=l2_bad,
            allowed=allowed,
            runtime_generation_status="REAL_LLM",
        )
    }
    assert bad_gates["x2_slalom_bullets_display_text_proof_authorized"]["pass"] is False


def test_wave3_insurtech_3slot_allocation_preserves_bul_insurtech_003() -> None:
    from apps_rg.runtime.sections.role_episode.lane_config import _ROLE_LANES
    from apps_rg.runtime.sections.role_episode.materialization import (
        _materialize_bullet_generation,
        _normalize_role_episode_bullet_pool_parsed,
    )
    from apps_rg.runtime.sections.role_episode.prompt_compiler import _compiled_prompt
    from apps_rg.runtime.sections.role_episode.x2_gates import run_role_episode_x2_gates

    cfg = _ROLE_LANES["insurtech_bullets"]
    facts = [
        {
            "fact_id": "bul_insurtech_001",
            "claim_text": "Directed AWS modernization of monolithic policy-administration workloads through 7 zero-rollback migration waves.",
        },
        {
            "fact_id": "bul_insurtech_002",
            "claim_text": "Implemented SOC 2-aligned AWS controls, audit logging, and KMS encryption securing regulated insurer analytics.",
        },
        {
            "fact_id": "bul_insurtech_003",
            "claim_text": "Established an AWS shared-responsibility safety operating model accelerating regulated carrier cloud adoption.",
        },
    ]
    allowed = [f["fact_id"] for f in facts]
    selected_plan = {
        "facts": facts,
        "slot_budget_profile": {"insurtech_bullets": 3},
        "allocation_assignments": [
            {"section_id": "insurtech_bullets", "claim_unit_id": f"insurtech_bullets:{fid}"}
            for fid in allowed
        ],
    }
    prompt_text = _compiled_prompt(
        cfg,
        {"selected_fact_plan": selected_plan, "allowed_fact_ids": allowed},
    )
    assert "exactly 3 bullets" in prompt_text

    # Model emits non-canonical bullet_id names (insurtech_bullet_1..3) just like full_resume_17e9f0d3089b
    raw_parsed = {
        "bullets": [
            {"bullet_id": f"insurtech_bullet_{i + 1}", "bullet_text": f["claim_text"], "source_fact_ids": [f["fact_id"]]}
            for i, f in enumerate(facts)
        ]
    }
    normalized = _normalize_role_episode_bullet_pool_parsed(
        raw_parsed,
        cfg=cfg,
        allowed=allowed,
        allow_prose_mutation=False,
        facts=facts,
        selected_fact_plan=selected_plan,
    )
    assert [b["bullet_id"] for b in normalized["bullets"]] == allowed

    bullets, receipt = _materialize_bullet_generation(
        cfg=cfg,
        parsed=normalized,
        parse_error="",
        provider_runtime_generation_status="REAL_LLM",
        facts=facts,
        allowed=allowed,
        graph_packet_digest="digest://insurtech",
        selected_fact_plan=selected_plan,
    )
    assert [b["bullet_id"] for b in bullets] == allowed
    assert receipt["display_text_authority"] == "model_selected_graph_bound_surface"
    assert receipt["final_materialized_acceptance_ok"] is True

    l2 = {
        "bullets": bullets,
        "claim_ledger": [{"claim_text": b["bullet_text"], "source_fact_ids": b["source_fact_ids"]} for b in bullets],
        "selected_fact_plan": selected_plan,
        "role_episode_bundle_consumed": True,
        **receipt,
    }
    gates = {
        g["gate_id"]: g
        for g in run_role_episode_x2_gates(
            section_id="insurtech_bullets",
            l2=l2,
            allowed=allowed,
            runtime_generation_status="REAL_LLM",
        )
    }
    assert gates["x2_insurtech_bullets_bullet_count_3"]["pass"] is True
    assert gates["x2_insurtech_bullets_display_text_proof_authorized"]["pass"] is True


# ---------------------------------------------------------------------------
# Wave 4: Competencies Allocation Reconciliation & IBM Grounding / Selector
# ---------------------------------------------------------------------------


def test_wave4_competencies_preserves_all_8_allocated_skills_under_governed_completion() -> None:
    from apps_rg.runtime.c0.competencies_graph_authority import (
        reconcile_competencies_allocation_claim_units,
        synchronize_competencies_allocation_bindings_to_categories,
    )
    from apps_rg.runtime.judges.bullet_pool_claude_selector import (
        _complete_governed_required_bundle_selections,
        _merge_competencies_graph_pool_with_audit,
    )
    from apps_rg.runtime.reasoning.bullet_lane_self_consistency import SelfConsistencyPath
    from apps_rg.runtime.reasoning.competencies_graph_pool import (
        REQUIRED_COMPETENCY_BUNDLE_BY_FAMILY,
        evaluate_competencies_selection_quality,
    )

    alloc_assignments = [
        {"section_id": "competencies", "claim_unit_id": "competencies:skill:01", "skill_id": "skill_insurance_regulator_cloud_adoption_engagement", "fact_id": "exp_insurtech_001", "root_id": "reb_insurtech_insurance_regulatory_cloud_adoption_standards"},
        {"section_id": "competencies", "claim_unit_id": "competencies:skill:02", "skill_id": "skill_public_vs_private_cloud_tco_framing", "fact_id": "exp_insurtech_001", "root_id": "reb_insurtech_public_vs_private_cloud_strategy"},
        {"section_id": "competencies", "claim_unit_id": "competencies:skill:03", "skill_id": "skill_credit_adjudication_default_risk", "fact_id": "exp_ey_001", "root_id": "reb_ey_erm_risk_governance"},
        {"section_id": "competencies", "claim_unit_id": "competencies:skill:04", "skill_id": "skill_sr_insurtech_cto_it_enablement", "fact_id": "exp_insurtech_001", "root_id": "reb_insurtech_founder_led_market_creation"},
        {"section_id": "competencies", "claim_unit_id": "competencies:skill:05", "skill_id": "skill_graph_aware_relationship_grounding", "fact_id": "fact_governance_002", "root_id": "reb_unify_regulated_enterprise_ai_governance"},
        {"section_id": "competencies", "claim_unit_id": "competencies:skill:06", "skill_id": "skill_sr_insurtech_regulated_insurer_controls", "fact_id": "exp_insurtech_001", "root_id": "reb_insurtech_regulated_aws_control_implementation"},
        {"section_id": "competencies", "claim_unit_id": "competencies:skill:07", "skill_id": "skill_quant_stochastic_modeling", "fact_id": "fact_certs_001", "root_id": "reb_early_career_credentials_quantitative_pedigree"},
        {"section_id": "competencies", "claim_unit_id": "competencies:skill:08", "skill_id": "skill_insurance_liabilities_insurance_liabilities", "fact_id": "fact_quant_act_003", "root_id": "reb_early_career_actuarial_pricing_reserving"},
    ]
    allowed_fact_ids = {row["fact_id"] for row in alloc_assignments} | {row["root_id"] for row in alloc_assignments}
    allowed_skill_ids = {row["skill_id"] for row in alloc_assignments}

    # Path 0 emits all 8 allocated skills (including 3 inside optional ccb_insurance_domain_erm)
    model_parsed = {
        "categories": [
            {
                "category_label": "Model Risk Governance & AI Runtime Control Gates",
                "competency_bundle_id": "ccb_runtime_governance",
                "source_fact_ids": ["exp_insurtech_001"],
                "graph_skill_node_ids": ["skill_sr_insurtech_regulated_insurer_controls"],
                "terms": [
                    {"text": "Regulated insurer security controls on AWS", "source_fact_id": "exp_insurtech_001", "source_fact_ids": ["exp_insurtech_001"], "source_skill_ids": ["skill_sr_insurtech_regulated_insurer_controls"], "allocation_claim_unit_id": "competencies:skill:06"},
                ],
            },
            {
                "category_label": "Retrieval & Context Engineering",
                "competency_bundle_id": "ccb_retrieval_context_engineering",
                "source_fact_ids": ["fact_governance_002"],
                "graph_skill_node_ids": ["skill_graph_aware_relationship_grounding"],
                "terms": [
                    {"text": "Graph-aware relationship grounding for enterprise retrieval", "source_fact_id": "fact_governance_002", "source_fact_ids": ["fact_governance_002"], "source_skill_ids": ["skill_graph_aware_relationship_grounding"], "allocation_claim_unit_id": "competencies:skill:05"},
                ],
            },
            {
                "category_label": "Distributed Systems & Cloud Data Engineering",
                "competency_bundle_id": "ccb_distributed_systems_engineering",
                "source_fact_ids": ["exp_insurtech_001"],
                "graph_skill_node_ids": ["skill_public_vs_private_cloud_tco_framing", "skill_sr_insurtech_cto_it_enablement"],
                "terms": [
                    {"text": "Public versus private cloud TCO framing", "source_fact_id": "exp_insurtech_001", "source_fact_ids": ["exp_insurtech_001"], "source_skill_ids": ["skill_public_vs_private_cloud_tco_framing"], "allocation_claim_unit_id": "competencies:skill:02"},
                    {"text": "Cloud-native insurtech modernization and IT enablement", "source_fact_id": "exp_insurtech_001", "source_fact_ids": ["exp_insurtech_001"], "source_skill_ids": ["skill_sr_insurtech_cto_it_enablement"], "allocation_claim_unit_id": "competencies:skill:04"},
                ],
            },
            {
                "category_label": "Insurance Domain & Enterprise Risk Management",
                "competency_bundle_id": "ccb_insurance_domain_erm",
                "source_fact_ids": ["fact_quant_act_003", "fact_certs_001", "exp_ey_001"],
                "graph_skill_node_ids": ["skill_insurance_liabilities_insurance_liabilities", "skill_quant_stochastic_modeling", "skill_credit_adjudication_default_risk"],
                "terms": [
                    {"text": "Actuarial pricing and insurance liability modeling", "source_fact_id": "fact_quant_act_003", "source_fact_ids": ["fact_quant_act_003"], "source_skill_ids": ["skill_insurance_liabilities_insurance_liabilities"], "allocation_claim_unit_id": "competencies:skill:08"},
                    {"text": "Quantitative stochastic modeling for solvency regimes", "source_fact_id": "fact_certs_001", "source_fact_ids": ["fact_certs_001"], "source_skill_ids": ["skill_quant_stochastic_modeling"], "allocation_claim_unit_id": "competencies:skill:07"},
                    {"text": "Credit adjudication and default risk analytics", "source_fact_id": "exp_ey_001", "source_fact_ids": ["exp_ey_001"], "source_skill_ids": ["skill_credit_adjudication_default_risk"], "allocation_claim_unit_id": "competencies:skill:03"},
                ],
            },
            {
                "category_label": "Partner Applied AI Architecture",
                "competency_bundle_id": "ccb_partner_applied_ai_architecture",
                "source_fact_ids": ["exp_insurtech_001"],
                "graph_skill_node_ids": ["skill_insurance_regulator_cloud_adoption_engagement"],
                "terms": [
                    {"text": "Insurance regulator cloud adoption standards engagement", "source_fact_id": "exp_insurtech_001", "source_fact_ids": ["exp_insurtech_001"], "source_skill_ids": ["skill_insurance_regulator_cloud_adoption_engagement"], "allocation_claim_unit_id": "competencies:skill:01"},
                ],
            },
        ],
    }

    # Governed baseline path (path_index=10000) carries all 8 required bundles WITHOUT allocated skill terms
    baseline_categories = []
    for fam, bundle_id in REQUIRED_COMPETENCY_BUNDLE_BY_FAMILY.items():
        baseline_categories.append(
            {
                "category_label": f"Label {fam}",
                "competency_bundle_id": bundle_id,
                "candidate_origin": "governed_required_bundle_baseline",
                "source_fact_ids": ["fact_governance_002"],
                "graph_skill_node_ids": ["skill_graph_aware_relationship_grounding"],
                "terms": [
                    {"text": f"Baseline anchor one for {fam}", "term": f"Baseline anchor one for {fam}", "source_fact_id": "fact_governance_002", "source_fact_ids": ["fact_governance_002"], "source_skill_ids": ["skill_graph_aware_relationship_grounding"]},
                    {"text": f"Baseline anchor two for {fam}", "term": f"Baseline anchor two for {fam}", "source_fact_id": "fact_governance_002", "source_fact_ids": ["fact_governance_002"], "source_skill_ids": ["skill_graph_aware_relationship_grounding"]},
                    {"text": f"Baseline anchor three for {fam}", "term": f"Baseline anchor three for {fam}", "source_fact_id": "fact_governance_002", "source_fact_ids": ["fact_governance_002"], "source_skill_ids": ["skill_graph_aware_relationship_grounding"]},
                ],
            }
        )

    paths = [
        SelfConsistencyPath(path_index=0, temperature=0.3, provider_result=None, raw_output="", parsed=model_parsed, parse_error="", runtime_generation_status="REAL_LLM"),
        SelfConsistencyPath(path_index=10000, temperature=0.0, provider_result=None, raw_output="", parsed={"categories": baseline_categories}, parse_error="", runtime_generation_status="REAL_LLM"),
    ]
    targeting_context = {
        "allowed_fact_ids": sorted(allowed_fact_ids),
        "allowed_skill_ids": sorted(allowed_skill_ids),
        "allocation_assignments": alloc_assignments,
    }
    # Even if every model category fails initial threshold and governed completion fills all 8 from baseline:
    selections, additions, _dropped = _complete_governed_required_bundle_selections(
        paths,
        [],
        min_score_threshold=0.72,
        targeting_context=targeting_context,
    )
    assert len(additions) == 8
    merged, _source_map, _audit = _merge_competencies_graph_pool_with_audit(
        paths,
        selections,
        base_parsed=model_parsed,
        targeting_context=targeting_context,
        min_score_threshold=0.72,
    )
    gate = evaluate_competencies_selection_quality(
        selections=selections,
        merged_parsed=merged,
        min_score=0.72,
    )
    assert gate.ok is True
    assert gate.missing_capability_families == ()

    selected_plan = {"allocation_assignments": alloc_assignments, "facts": []}
    rec = reconcile_competencies_allocation_claim_units(
        merged,
        selected_plan=selected_plan,
        allowed_fact_ids=allowed_fact_ids,
    )
    assert rec["pass"] is True
    assert rec["matched_claim_unit_count"] == 8
    assert rec["unmatched_claim_unit_ids"] == []
    assert rec["visible_wording_changed"] is False

    sync_rec = synchronize_competencies_allocation_bindings_to_categories(merged)
    assert sync_rec["pass"] is True
    assert sync_rec["copied_claim_unit_count"] == 8

    # Negative witness: removing a required fact from allowed_fact_ids must still fail closed
    rec_missing_fact = reconcile_competencies_allocation_claim_units(
        merged,
        selected_plan=selected_plan,
        allowed_fact_ids=allowed_fact_ids - {"fact_quant_act_003"},
    )
    assert rec_missing_fact["pass"] is False
    assert "competencies:skill:08" in rec_missing_fact["unmatched_claim_unit_ids"]


def test_wave4_ibm_3slot_selector_gate_density_and_episode_grounding(tmp_path: Path) -> None:
    from apps_rg.runtime.judges.bullet_pool_claude_selector import _employment_bullet_selection_prompt
    from apps_rg.runtime.reasoning.employment_bullet_pool import (
        build_employment_targeting_context,
        employment_pool_x1d_judge_rows,
        evaluate_employment_selection_quality,
    )
    from apps_rg.runtime.sections.ibm_bullets_pa import _legacy_i0
    from apps_rg.runtime.sections.ibm_role_episode_evidence import format_ibm_role_episode_evidence_pack
    from apps_rg.runtime.validators.bullet_quality_floor_x2 import check_experience_bullet_evidence_density

    # 1. 3-slot IBM selector prompt and quality gate must evaluate against 3 allocated slots, not 5
    required_3 = ("bul_ibm_001", "bul_ibm_002", "bul_ibm_003")
    sel_prompt = _employment_bullet_selection_prompt(
        section_id="ibm_bullets",
        pool_text="[bul_ibm_001] ...\n[bul_ibm_002] ...\n[bul_ibm_003] ...",
        required_bullet_ids=required_3,
        targeting_context={"jd_text": "Lead AI", "briefing": ""},
        min_score_threshold=0.86,
        selector_name="anthropic_claude",
    )
    assert "Pick the top 3 bullets" in sel_prompt
    assert '"final_bullet_count":3' in sel_prompt

    selections = [
        {"bullet_id": "bul_ibm_001", "path_index": 0, "score": 0.92, "passes": True},
        {"bullet_id": "bul_ibm_002", "path_index": 0, "score": 0.91, "passes": True},
        {"bullet_id": "bul_ibm_003", "path_index": 1, "score": 0.93, "passes": True},
    ]
    merged_3 = {
        "bullets": [
            {"bullet_id": bid, "bullet_text": f"Bullet {bid}", "source_fact_ids": [bid]}
            for bid in required_3
        ]
    }
    gate_ok = evaluate_employment_selection_quality(
        section_lane="ibm_bullets",
        required_bullet_ids=required_3,
        selections=selections,
        merged_parsed=merged_3,
        min_score=0.86,
    )
    assert gate_ok.ok is True
    assert gate_ok.final_bullet_count == 3

    (tmp_path / "bullet_pool_selection.json").write_text(
        json.dumps({"selections": selections}),
        encoding="utf-8",
    )
    judge_rows = employment_pool_x1d_judge_rows(
        artifact_dir=tmp_path,
        section_id="ibm_bullets",
        gen_meta={"selection_gate": gate_ok.to_dict()},
    )
    assert len(judge_rows) == 1
    assert judge_rows[0]["provider_status"] == "MODEL_BACKED_PASS"
    assert judge_rows[0]["pass"] is True

    # Negative witness: score below 0.86 still fails closed
    bad_selections = [
        *selections[:2],
        {"bullet_id": "bul_ibm_003", "path_index": 1, "score": 0.80, "passes": True},
    ]
    gate_bad = evaluate_employment_selection_quality(
        section_lane="ibm_bullets",
        required_bullet_ids=required_3,
        selections=bad_selections,
        merged_parsed=merged_3,
        min_score=0.86,
    )
    assert gate_bad.ok is False

    # Targeting context reflects allocated 3-slot count
    tctx = build_employment_targeting_context(
        {
            "selected_fact_plan": {
                "facts": [{"fact_id": bid} for bid in required_3],
                "allocation_assignments": [{"section_id": "ibm_bullets", "claim_unit_id": f"ibm_bullets:{bid}"} for bid in required_3],
            },
            "allowed_fact_ids": list(required_3),
        },
        section_lane="ibm_bullets",
    )
    assert tctx["final_bullet_count"] == 3

    # 2. Path 1 bul_ibm_001 infinitive outcome ("to accelerate modernization pipeline conversion") passes density
    density = check_experience_bullet_evidence_density(
        "bul_ibm_001",
        "Led enterprise IBM-AWS alliance co-sell motions, partner solution architecture, and SI/ISV joint go-to-market programs across regulated banking and insurance accounts by aligning cloud and predictive ML roadmaps to accelerate modernization pipeline conversion.",
    )
    assert density.passed is True

    # 3. IBM evidence pack suppresses unanchored dimensional/semantic-view/lineage jargon when absent from raw_chunk
    ibm_payload = {
        "ibm_header": {
            "employer": "IBM",
            "title": "Lead Client Partner",
            "location": "Edgewater, NJ",
            "start_date": "2017-04",
            "end_date": "2022-10",
        },
        "allowed_fact_ids": ["bul_ibm_003", "fact_governance_003"],
        "selected_fact_plan": {
            "section_id": "ibm_bullets",
            "role_family_key": "INSURER_IT_AI_ENABLEMENT",
            "facts": [
                {
                    "fact_id": "bul_ibm_003",
                    "role_episode_bundle_id": "reb_ibm_data_modeling_bi_decision_support",
                    "claim_text": "Built decision-support data models and BI views that connected modernization programs to executive operating decisions.",
                    "metric_raw": "traceable M&A technology-integration synergy and risk-model consolidation across a $1B regulated financial portfolio",
                    "metric_outcome_id": "metric_ibm_modeling_delivery_cost_assumption_traceability",
                    "fact_anchor": {
                        "resolved_raw_chunk": "Built decision-support data models and BI views that connected modernization programs to executive operating decisions. Converted fragmented financial-services data into governed models for portfolio, budget, and delivery visibility."
                    },
                }
            ],
        },
    }
    pack_text = format_ibm_role_episode_evidence_pack(ibm_payload, section_id="ibm_bullets")
    assert "verbatim_grounding_anchor (raw_chunk):" in pack_text
    assert "Dimensional modeling and executive BI semantic views" not in pack_text
    assert "Data-quality and lineage controls embedded in reporting workflows" not in pack_text
    assert "verbatim bound_skills.allowed_phrases" in _legacy_i0(ibm_payload, active_bullet_ids=("bul_ibm_003",))


def test_wave5_competencies_judge_packet_populates_categories_and_display_text(tmp_path: Path) -> None:
    """Fix 1: run_competencies_judges must serialize real categories + clean display text (never empty [])."""
    from apps_rg.runtime.judges import competencies_x1d

    sample_categories = [
        {
            "category_label": "Cloud & Partner Ecosystems",
            "terms": [
                {"text": "Hyperscaler partner alliance GTM solution execution", "term": "Hyperscaler partner alliance GTM solution execution"},
                {"text": "Joint cloud-native deployment blueprint co-architecture"},
            ],
            "source_fact_ids": ["fact_solutions_001"],
        },
        {
            "category_label": "AI Platform Leadership",
            "resume_display_label": "Governed Agentic AI Platform Architecture",
            "terms": [
                {"text": "governed multi-agent orchestration control planes"},
                {"text": "policy-bound execution architecture for AI agents"},
            ],
            "source_fact_ids": ["fact_solutions_001"],
        },
    ]

    # Legacy caller kwarg `competencies=` (used by competencies_lane_execution.py) must populate packet
    outputs = competencies_x1d.run_competencies_judges(
        competencies=sample_categories,
        claim_ledger=[{"claim_text": "Cloud & Partner Ecosystems", "source_fact_ids": ["fact_solutions_001"]}],
        judge_keys=["gemini_pro"],
        mode="mocked",
        artifact_base=tmp_path,
    )
    assert len(outputs) == 1
    packet = json.loads((tmp_path / "competencies_judge_packet.json").read_text(encoding="utf-8"))
    cand = packet["candidate_output"]
    assert len(cand["competency_categories"]) == 2
    display = cand["resume_display_text"]
    assert "Cloud & Partner Ecosystems: Hyperscaler partner alliance GTM solution execution" in display
    assert "Governed Agentic AI Platform Architecture: governed multi-agent orchestration control planes" in display
    assert "{'text':" not in display

    # Explicit `competencies_lane_execution.py` call sites must also forward competency_categories + resume_display_text
    lane_src = (
        REPO_ROOT
        / "resume_graph_engine"
        / "src"
        / "apps_rg"
        / "runtime"
        / "sections"
        / "competencies_lane_execution.py"
    ).read_text(encoding="utf-8")
    assert "competency_categories=competencies" in lane_src
    assert "resume_display_text=display_text" in lane_src
    assert "competency_categories=c_comps" in lane_src
    assert "resume_display_text=c_disp" in lane_src


def test_wave5_unify_ibm_insurtech_evidence_density_and_negative_witnesses() -> None:
    """Fix 2 & 3: legitimate graph-grounded bullets on Unify, IBM, and InsurTech pass density; capability-only still fail."""
    from apps_rg.runtime.validators.bullet_quality_floor_x2 import check_experience_bullet_evidence_density

    # Positive witnesses from full_resume_6b9088c46f8e real LLM outputs
    unify_res = check_experience_bullet_evidence_density(
        "bul_unify_006",
        "Lifted enterprise upsell rates by 30% through a global AI channel program that launched co-sell bundling motions with cloud and streaming vendors around partner-ready analytics frameworks.",
    )
    assert unify_res.passed is True, unify_res.failure_reason
    assert unify_res.score == 3
    assert "strong_verb:lifted" in unify_res.signals

    ibm_res = check_experience_bullet_evidence_density(
        "bul_ibm_001",
        "Led IBM-AWS alliance co-sell motions, partner solution architecture, and SI/ISV joint GTM programs across enterprise banking and insurance accounts to align AWS partner sales, solution architects, and C-suite sponsors on cloud, streaming data, and predictive ML modernization roadmaps.",
    )
    assert ibm_res.passed is True, ibm_res.failure_reason
    assert ibm_res.score == 3

    insurtech_res = check_experience_bullet_evidence_density(
        "bul_insurtech_002",
        "Connected AWS cloud modernization to policy administration, Guidewire-adjacent workflows, and core insurance data models by aligning core integration patterns across carrier systems to streamline operations.",
    )
    assert insurtech_res.passed is True, insurtech_res.failure_reason
    assert insurtech_res.score == 3
    assert "strong_verb:connected" in insurtech_res.signals

    # Negative witnesses MUST still fail closed (no weakening of capability-only or outcome-less floors)
    raw_insurtech_fact = check_experience_bullet_evidence_density(
        "bul_insurtech_002",
        "Connected AWS modernization to policy administration, Guidewire-adjacent workflows, and core insurance data models.",
    )
    assert raw_insurtech_fact.passed is False
    assert "business_or_delivery_outcome" in (raw_insurtech_fact.failure_reason or "")

    cap_only = check_experience_bullet_evidence_density(
        "bul_unify_001",
        "Forged co-selling frameworks with SIs and ISVs around reusable AI platform services.",
    )
    assert cap_only.passed is False
    assert "business_or_delivery_outcome" in (cap_only.failure_reason or "")

    ibm_no_outcome = check_experience_bullet_evidence_density(
        "bul_ibm_003",
        "Led AWS solution architecture mapping for enterprise financial-services pursuits.",
    )
    assert ibm_no_outcome.passed is False
    assert "business_or_delivery_outcome" in (ibm_no_outcome.failure_reason or "")


def test_wave5_headline_template_and_prompts_prevent_governance_narrowing() -> None:
    """Fix 4: headline template and prompt adapters prevent narrowing Segment 1 to a governance-only specialist."""
    template_text = (
        REPO_ROOT
        / "resume_graph_engine"
        / "src"
        / "apps_rg"
        / "prompt_assembly"
        / "templates"
        / "headline_tailor_v1.yaml"
    ).read_text(encoding="utf-8")
    assert "BREADTH RULE FOR SEGMENT 1" in template_text
    assert "Enterprise AI Governance Leader" in template_text
    assert "NEVER put an unverified or inflated corporate job title in Segment 1" in template_text

    headline_pa_src = (
        REPO_ROOT
        / "resume_graph_engine"
        / "src"
        / "apps_rg"
        / "runtime"
        / "sections"
        / "headline_pa.py"
    ).read_text(encoding="utf-8")
    assert "Enterprise AI Governance Leader" in headline_pa_src

    role_compiler_src = (
        REPO_ROOT
        / "resume_graph_engine"
        / "src"
        / "apps_rg"
        / "runtime"
        / "sections"
        / "role_episode"
        / "prompt_compiler.py"
    ).read_text(encoding="utf-8")
    assert "streamlining carrier operations" in role_compiler_src
    assert "anchor the role's concrete executive remit and operating context" in role_compiler_src


# ---------------------------------------------------------------------------
# Wave 7: Complete Judge Fact Packets, Unify 5-Slot Coverage, & Patch-Run Sync
# ---------------------------------------------------------------------------


def test_wave7_competencies_and_headline_allowed_fact_packet_hydration() -> None:
    """Fix 1 & 2: competencies and headline hydrate all allowed_fact_ids + verified AI platform evidence."""
    from apps_rg.runtime.c0.c0_fact_anchor import hydrate_judge_allowed_fact_packet_rows
    from apps_rg.runtime.sections.headline_v2.evidence_firewall import build_headline_allowed_fact_packet

    rge_root = REPO_ROOT / "resume_graph_engine"

    # 1. Competencies: existing plan has 1 bundle; allowed_fact_ids includes fact/skill/metric/exp IDs
    comp_existing = [
        {
            "fact_id": "reb_unify_regulated_enterprise_ai_governance",
            "role_episode_bundle_id": "reb_unify_regulated_enterprise_ai_governance",
            "claim_text": "Established regulated financial-services AI governance.",
            "domain": "Regulated AI Governance",
            "allowed_graph_evidence_ids": ["reb_unify_regulated_enterprise_ai_governance"],
            "raw_chunk": "Established regulated financial-services AI governance and model-risk controls.",
        }
    ]
    comp_targets = [
        "reb_unify_regulated_enterprise_ai_governance",
        "fact_solutions_001",
        "fact_governance_005",
        "exp_insurtech_001",
        "metric_slalom_cloud_partner_cosell_initiatives",
        "skill_context_engineering",
        "skill_dense_sparse_exact_retrieval_design",
        "skill_sr_microservices_integration_platform",
        "skill_confluent_streaming_platforms",
    ]
    hydrated_comp = hydrate_judge_allowed_fact_packet_rows(
        existing_facts=comp_existing,
        target_ids=comp_targets,
        repo_root=rge_root,
        compact_schema=True,
        include_backing_bundles=True,
        max_backing_bundles_per_id=1,
        max_total_backing_bundles=4,
    )
    comp_ids = {str(r.get("fact_id") or "") for r in hydrated_comp}
    for req_id in comp_targets:
        assert req_id in comp_ids, f"Missing hydrated competencies fact_id: {req_id}"
    for row in hydrated_comp:
        assert str(row.get("claim_text") or "").strip()
        assert str(row.get("raw_chunk") or "").strip()

    # 2. Headline: plan facts only have 3 insurance rows, while positioning bundles + employer roots hold AI Platform proof
    hl_plan = {
        "facts": [
            {
                "fact_id": "reb_insurtech_aws_guidewire_core_modernization",
                "claim_text": "Connected AWS modernization to Guidewire-adjacent workflows.",
                "raw_chunk": "Connected AWS modernization to policy administration and core insurance data models.",
            }
        ],
        "selected_employer_roots": {
            "slalom": ["reb_slalom_ecosystem_accelerators"],
            "unify": ["reb_unify_hyperscaler_joint_solution_architecture"],
        },
    }
    hl_meta = {
        "headline_positioning_bundles": [
            {
                "positioning_family": "agentic_ai_platforms",
                "linked_source_fact_ids": ["fact_engineering_platform_001"],
            },
            {
                "positioning_family": "enterprise_ai_architecture",
                "linked_source_fact_ids": ["fact_engineering_platform_002"],
            },
        ]
    }
    hl_packet = build_headline_allowed_fact_packet(
        selected_fact_plan=hl_plan,
        proof_pool_ref="apps_rg/fact_inventory/master_skills_arsenal_ledger.json",
        proof_pool_digest="deadbeef",
        allowed_fact_ids={
            "reb_insurtech_aws_guidewire_core_modernization",
            "exp_insurtech_001",
            "skill_guidewire_insurancesuite_modernization",
        },
        proof_pool_metadata=hl_meta,
        repo_root=rge_root,
    )
    hl_ids = {str(r.get("fact_id") or "") for r in hl_packet}
    assert "reb_insurtech_aws_guidewire_core_modernization" in hl_ids
    assert "exp_insurtech_001" in hl_ids
    assert "skill_guidewire_insurancesuite_modernization" in hl_ids
    assert "reb_slalom_ecosystem_accelerators" in hl_ids
    assert "reb_unify_hyperscaler_joint_solution_architecture" in hl_ids
    assert "fact_engineering_platform_001" in hl_ids
    assert "exp_slalom_001" in hl_ids
    assert "exp_unify_001" in hl_ids
    assert "__proof_pool_anchor__" in hl_ids


def test_wave7_unify_bullets_5_slot_text_claim_coverage_omits_unallocated_004() -> None:
    """Fix 3: 5-slot Unify budgets (001,002,003,005,006) pass coverage without requiring unallocated bul_unify_004."""
    from apps_rg.runtime.validators.unify_x2.coverage_checks import (
        build_unify_bullets_text_claim_coverage,
        check_unify_bullets_text_claim_coverage_integrity,
    )

    five_slots = ("bul_unify_001", "bul_unify_002", "bul_unify_003", "bul_unify_005", "bul_unify_006")
    bullets = [
        {"bullet_id": bid, "bullet_text": f"Delivered verified enterprise platform outcome for {bid}.", "source_fact_ids": [bid]}
        for bid in five_slots
    ]
    claim_ledger = [
        {"claim_text": f"Delivered verified enterprise platform outcome for {bid}.", "source_fact_ids": [bid]}
        for bid in five_slots
    ]
    allowed_5 = set(five_slots) | {"fact_engineering_platform_001", "fact_governance_002"}

    cov = build_unify_bullets_text_claim_coverage(bullets, claim_ledger, allowed_5, active_bullet_ids=five_slots)
    assert cov["overall_pass"] is True
    assert [row["bullet_id"] for row in cov["sentences"]] == list(five_slots)
    assert "bul_unify_004" not in [row["bullet_id"] for row in cov["sentences"]]

    ok, reason = check_unify_bullets_text_claim_coverage_integrity(
        bullets, claim_ledger, cov, allowed_5, active_bullet_ids=five_slots
    )
    assert ok is True, reason

    # Also works when active_bullet_ids is omitted and allowed_fact_ids reflects the 5-slot budget
    cov_inferred = build_unify_bullets_text_claim_coverage(bullets, claim_ledger, allowed_5)
    assert cov_inferred["overall_pass"] is True
    assert [row["bullet_id"] for row in cov_inferred["sentences"]] == list(five_slots)

    # Negative witness: when all 6 slots are allocated and bul_unify_004 is missing, coverage MUST still fail
    all_6_allowed = allowed_5 | {"bul_unify_004"}
    cov_missing = build_unify_bullets_text_claim_coverage(bullets, claim_ledger, all_6_allowed)
    assert cov_missing["overall_pass"] is False


def test_wave7_insurtech_3slot_companion_finalization_and_patch_run_sync(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Fix 4: 3-slot insurtech_bullets passes companion finalization and patch_run honors prior AUTHORIZED states."""
    from types import SimpleNamespace
    from apps_rg.runtime.orchestration.patch_run_wave_dispatch import dispatch_patch_lanes_wave_parallel
    from apps_rg.runtime.validators.companion_bullet_finalization import (
        ACCEPTED_FINALIZED_COMPANION_STATUS,
        evaluate_companion_bullet_lane_finalized,
    )

    # 1. Dynamic 3-slot insurtech_bullets passes evaluate_companion_bullet_lane_finalized
    l2_3slot = {
        "section_id": "insurtech_bullets",
        "product_quality_status": "PASS",
        "runtime_generation_status": "REAL_LLM",
        "bullets": [
            {"bullet_id": "bul_insurtech_001", "bullet_text": "A"},
            {"bullet_id": "bul_insurtech_002", "bullet_text": "B"},
            {"bullet_id": "bul_insurtech_003", "bullet_text": "C"},
        ],
        "selected_fact_plan": {
            "slot_budget_profile": {"insurtech_bullets": 3},
            "facts": [
                {"fact_id": "bul_insurtech_001"},
                {"fact_id": "bul_insurtech_002"},
                {"fact_id": "bul_insurtech_003"},
            ],
        },
    }
    status, reason = evaluate_companion_bullet_lane_finalized(
        upstream_section_id="insurtech_bullets",
        l2_data=l2_3slot,
        x3_code="X3_ALLOW",
        expected_bullet_ids=("bul_insurtech_001", "bul_insurtech_002"),
    )
    assert status == ACCEPTED_FINALIZED_COMPANION_STATUS, reason

    # Negative witness: wrong-employer bullet ID still fails closed
    l2_bad = {
        **l2_3slot,
        "bullets": [
            {"bullet_id": "bul_insurtech_001", "bullet_text": "A"},
            {"bullet_id": "bul_ibm_002", "bullet_text": "B"},
        ],
    }
    bad_status, bad_reason = evaluate_companion_bullet_lane_finalized(
        upstream_section_id="insurtech_bullets",
        l2_data=l2_bad,
        x3_code="X3_ALLOW",
        expected_bullet_ids=("bul_insurtech_001", "bul_insurtech_002"),
    )
    assert bad_status == "NOT_FINALIZED"
    assert "bullet_ids_mismatch" in bad_reason

    # 2. patch_run recognizes insurtech_bullets AUTHORIZED:X3_ALLOW in plan.lane_states and dispatches insurtech_narrative
    sections_root = tmp_path / "lanes"
    sections_root.mkdir(parents=True, exist_ok=True)
    dispatched: list[str] = []

    def _fake_dispatch(*, plan: Any, lane: str, lane_provider: str, cancel_event: Any = None) -> dict[str, Any]:
        dispatched.append(lane)
        return {"exit_status": "success", "x3_disposition": "X3_ALLOW", "artifact_dir": str(sections_root / lane)}

    plan = SimpleNamespace(
        repo=tmp_path,
        run_dir=tmp_path,
        target_lanes=["insurtech_narrative"],
        lane_states={
            "insurtech_bullets": {
                "lane": "insurtech_bullets",
                "authorized": True,
                "state": "AUTHORIZED:X3_ALLOW",
            }
        },
    )
    monkeypatch.setenv("APPS_RG_GENERATION_TRANSPORT", "ide_cli")
    res = dispatch_patch_lanes_wave_parallel(
        plan,
        lane_provider="external_openai",
        dispatch=_fake_dispatch,
        sections_root=sections_root,
        lane_timeout=30.0,
        run_timeout=60.0,
        clock_start=time.monotonic(),
    )
    assert dispatched == ["insurtech_narrative"]
    assert res["insurtech_narrative"]["exit_status"] == "success"
    assert res["insurtech_narrative"].get("fault") != "upstream_not_finalized"


def test_wave7b_unify_stage_generation_no_local_shadow_and_agy_transient_catalog_retry(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Wave 7b: no UnboundLocalError shadowing in stage_generation and bounded retry on transient agy catalog races."""
    import ast
    import subprocess
    from infrastructure.sdks_mcps import agy_cli_transport as agy_mod

    # 1. AST proof: stage_generation.py and reselection_helpers.py never re-import active_unify_bullet_slot_ids inside a def
    for rel in (
        "resume_graph_engine/src/apps_rg/runtime/sections/unify_bullets/stage_generation.py",
        "resume_graph_engine/src/apps_rg/runtime/sections/unify_bullets/reselection_helpers.py",
    ):
        tree = ast.parse((REPO_ROOT / rel).read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                for sub in ast.walk(node):
                    if isinstance(sub, ast.ImportFrom):
                        imported = {alias.name for alias in sub.names}
                        assert "active_unify_bullet_slot_ids" not in imported, f"Local shadow in {rel}:{node.name}"

    # 2. run_agy retries transient invalid model selection race and succeeds on retry
    calls = {"n": 0}
    ok_stdout = (
        json.dumps({"event": "init", "init": {"model": "gemini-4-neon-low"}})
        + "\n"
        + json.dumps(
            {
                "event": "result",
                "result": {
                    "status": "SUCCESS",
                    "response": "OK",
                    "conversation_id": "conv-wave7b",
                    "usage": {"total_tokens": 12},
                    "duration_seconds": 0.1,
                },
            }
        )
        + "\n"
    )

    def _fake_run(argv: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        calls["n"] += 1
        if calls["n"] == 1:
            return subprocess.CompletedProcess(
                argv,
                1,
                stdout="",
                stderr='ERROR: error: invalid model selection (--model "gemini-4-neon-low" --effort ""): model gemini-4-neon-low is not recognized as a known model or custom model in settings',
            )
        return subprocess.CompletedProcess(argv, 0, stdout=ok_stdout, stderr="")

    monkeypatch.setattr(agy_mod.subprocess, "run", _fake_run)
    result = agy_mod.run_agy("Say OK", model="gemini-4-neon-low", agy_bin="/fake/agy", _resolver=lambda _b: "/fake/agy")
    assert calls["n"] == 2
    assert result.response == "OK"
    assert result.model_reported == "gemini-4-neon-low"


def test_wave8_competencies_partner_root_isolation_and_relocation() -> None:
    """Wave 8: InsurTech/EY roots never enter ccb_partner_applied_ai_architecture while preserving all allocated claim units."""
    from apps_rg.runtime.c0.competencies_graph_authority import (
        reconcile_competencies_allocation_claim_units,
    )
    from apps_rg.runtime.judges.bullet_pool_claude_selector import (
        _complete_governed_required_bundle_selections,
        _merge_competencies_graph_pool_with_audit,
    )
    from apps_rg.runtime.reasoning.bullet_lane_self_consistency import SelfConsistencyPath
    from apps_rg.runtime.reasoning.competencies_graph_pool import (
        REQUIRED_COMPETENCY_BUNDLE_BY_FAMILY,
        build_competencies_targeting_context,
        is_forbidden_partner_root_id,
        preserve_allocated_competency_terms_in_merged,
    )
    from apps_rg.runtime.validators.competencies_quality_x2 import (
        check_partner_terms_source_roots,
    )

    assert is_forbidden_partner_root_id("exp_insurtech_001") is True
    assert is_forbidden_partner_root_id("reb_insurtech_insurance_regulatory_cloud_adoption_standards") is True
    assert is_forbidden_partner_root_id("reb_ey_erm_risk_governance") is True
    assert is_forbidden_partner_root_id("fact_consulting_001") is True
    assert is_forbidden_partner_root_id("reb_unify_regulated_enterprise_ai_governance") is False
    assert is_forbidden_partner_root_id("fact_governance_005") is False

    # 1. Targeting context baseline for ccb_partner_applied_ai_architecture skips InsurTech/EY even when alphabetically earlier
    runtime_payload = {
        "target_title": "VP, Head of Artificial Intelligence",
        "target_company": "New York Life Insurance Company",
        "jd_text": "Lead AI transformation.",
        "briefing": "Regulated carrier context.",
        "selected_fact_plan": {
            "facts": [
                {"fact_id": "exp_insurtech_001", "employer_lane": "insurtech"},
                {"fact_id": "fact_consulting_001", "employer_lane": "ey"},
                {"fact_id": "reb_unify_regulated_enterprise_ai_governance", "employer_lane": "unify"},
            ],
            "allocation_assignments": [
                {
                    "section_id": "competencies",
                    "claim_unit_id": "competencies:skill:02",
                    "skill_id": "skill_insurance_regulator_cloud_adoption_engagement",
                    "fact_id": "exp_insurtech_001",
                    "root_id": "reb_insurtech_insurance_regulatory_cloud_adoption_standards",
                }
            ],
        },
        "proof_pool_metadata": {
            "competency_capability_section_packet": {
                "competency_bundles": [
                    {
                        "competency_bundle_id": "ccb_partner_applied_ai_architecture",
                        "capability_family": "partner_applied_ai_architecture",
                        "display_label_candidate": "Partner Applied AI Architecture",
                        "graph_skill_node_ids": ["skill_partner_solution_architecture"],
                        "vocabulary_anchors": ["partner-ready AI reference architecture blueprints"],
                    }
                ]
            }
        },
    }
    allowed_set = {
        "exp_insurtech_001",
        "reb_insurtech_insurance_regulatory_cloud_adoption_standards",
        "fact_consulting_001",
        "reb_ey_erm_risk_governance",
        "reb_unify_regulated_enterprise_ai_governance",
        "fact_governance_005",
    }
    tctx = build_competencies_targeting_context(
        runtime_payload,
        allowed_fact_ids=allowed_set,
        allowed_skill_ids={"skill_insurance_regulator_cloud_adoption_engagement", "skill_partner_solution_architecture"},
    )
    partner_baseline = next(
        c for c in tctx["governed_required_bundle_candidates"]
        if c["competency_bundle_id"] == "ccb_partner_applied_ai_architecture"
    )
    assert partner_baseline["source_fact_ids"]
    assert all(not is_forbidden_partner_root_id(fid) for fid in partner_baseline["source_fact_ids"])
    assert "exp_insurtech_001" in tctx["forbidden_partner_fact_ids"]

    # 2. Selector rejects model-authored partner category bound to InsurTech and relocates allocated InsurTech skill
    alloc_assignments = [
        {
            "section_id": "competencies",
            "claim_unit_id": "competencies:skill:02",
            "skill_id": "skill_insurance_regulator_cloud_adoption_engagement",
            "fact_id": "exp_insurtech_001",
            "root_id": "reb_insurtech_insurance_regulatory_cloud_adoption_standards",
        }
    ]
    polluted_model_parsed = {
        "categories": [
            {
                "category_label": "Cloud & Partner Ecosystems",
                "competency_bundle_id": "ccb_partner_applied_ai_architecture",
                "source_fact_ids": ["exp_insurtech_001", "reb_insurtech_insurance_regulatory_cloud_adoption_standards"],
                "graph_skill_node_ids": ["skill_partner_solution_architecture"],
                "terms": [
                    {
                        "text": "Insurance regulator cloud adoption standards engagement",
                        "term": "Insurance regulator cloud adoption standards engagement",
                        "source_fact_id": "exp_insurtech_001",
                        "source_fact_ids": ["exp_insurtech_001"],
                        "source_skill_ids": ["skill_insurance_regulator_cloud_adoption_engagement"],
                        "allocation_claim_unit_id": "competencies:skill:02",
                    },
                    {
                        "text": "Regulated insurer security readiness for alliances",
                        "term": "Regulated insurer security readiness for alliances",
                        "source_fact_id": "reb_insurtech_insurance_regulatory_cloud_adoption_standards",
                        "source_fact_ids": ["reb_insurtech_insurance_regulatory_cloud_adoption_standards"],
                    },
                    {
                        "text": "Joint cloud reference patterns for ecosystems",
                        "term": "Joint cloud reference patterns for ecosystems",
                        "source_fact_id": "reb_insurtech_insurance_regulatory_cloud_adoption_standards",
                        "source_fact_ids": ["reb_insurtech_insurance_regulatory_cloud_adoption_standards"],
                    },
                ],
            },
        ]
    }
    baseline_categories = [
        {
            "category_label": "Cloud & Partner Ecosystems" if bid == "ccb_partner_applied_ai_architecture" else f"Label {fam}",
            "competency_bundle_id": bid,
            "candidate_origin": "governed_required_bundle_baseline",
            "source_fact_ids": ["reb_unify_regulated_enterprise_ai_governance"],
            "graph_skill_node_ids": ["skill_partner_solution_architecture"],
            "terms": [
                {
                    "text": f"Governed enterprise architecture capability {idx} for {fam}",
                    "term": f"Governed enterprise architecture capability {idx} for {fam}",
                    "source_fact_id": "reb_unify_regulated_enterprise_ai_governance",
                    "source_fact_ids": ["reb_unify_regulated_enterprise_ai_governance"],
                    "source_skill_ids": ["skill_partner_solution_architecture"],
                }
                for idx in (1, 2, 3)
            ],
        }
        for fam, bid in REQUIRED_COMPETENCY_BUNDLE_BY_FAMILY.items()
    ]
    paths = [
        SelfConsistencyPath(path_index=0, temperature=0.3, provider_result=None, raw_output="", parsed=polluted_model_parsed, parse_error="", runtime_generation_status="REAL_LLM"),
        SelfConsistencyPath(path_index=10000, temperature=0.0, provider_result=None, raw_output="", parsed={"categories": baseline_categories}, parse_error="", runtime_generation_status="REAL_LLM"),
    ]
    tctx_merge = {
        "allowed_fact_ids": sorted(allowed_set),
        "allowed_skill_ids": ["skill_insurance_regulator_cloud_adoption_engagement", "skill_partner_solution_architecture"],
        "forbidden_partner_fact_ids": ["exp_insurtech_001", "reb_insurtech_insurance_regulatory_cloud_adoption_standards"],
        "allocation_assignments": alloc_assignments,
    }
    raw_sel = [{"category_label": "Cloud & Partner Ecosystems", "competency_bundle_id": "ccb_partner_applied_ai_architecture", "path_index": 0, "score": 0.90, "passes": True}]
    kept, _additions, dropped = _complete_governed_required_bundle_selections(
        paths,
        raw_sel,
        min_score_threshold=0.72,
        targeting_context=tctx_merge,
    )
    assert any(d.get("drop_reason") == "partner_category_bound_to_forbidden_insurtech_ey_root" for d in dropped)
    merged, _smap, _audit = _merge_competencies_graph_pool_with_audit(
        paths,
        kept,
        base_parsed=polluted_model_parsed,
        targeting_context=tctx_merge,
        min_score_threshold=0.72,
    )
    partner_gate = check_partner_terms_source_roots(merged["competencies"], {})
    assert partner_gate.passed is True, partner_gate.failure_reason
    rec = reconcile_competencies_allocation_claim_units(
        merged,
        selected_plan={"allocation_assignments": alloc_assignments, "facts": []},
        allowed_fact_ids=allowed_set,
    )
    assert rec["pass"] is True
    assert rec["matched_claim_unit_count"] == 1
    assert rec["matches"][0]["category_id"] != "cloud_partner_ecosystems"

    # 3. Direct relocation safety when merged already contains an InsurTech allocated term inside partner category
    relocated = preserve_allocated_competency_terms_in_merged(
        paths,
        {"categories": [polluted_model_parsed["categories"][0], baseline_categories[1]]},
        allowed_fact_ids=allowed_set,
        allocation_assignments=alloc_assignments,
        forbidden_partner_fact_ids={"exp_insurtech_001"},
    )
    partner_after = next(c for c in relocated["categories"] if c["competency_bundle_id"] == "ccb_partner_applied_ai_architecture")
    assert all(t.get("allocation_claim_unit_id") != "competencies:skill:02" for t in partner_after["terms"])

    # 4. Negative witness: unfixed polluted partner category still fails x2_partner_terms_source_roots_forbid_insurtech_ey closed
    neg_gate = check_partner_terms_source_roots(polluted_model_parsed["categories"], {})
    assert neg_gate.passed is False
    assert neg_gate.gate_id == "x2_partner_terms_source_roots_forbid_insurtech_ey"


def test_wave8_narrative_remit_framing_natural_voice_and_ibm_clause_chunking() -> None:
    """Wave 8: narrative prompts enforce remit-first natural voice without AI filler and IBM ledger decomposes cleanly without forced ', establishing'."""
    from apps_rg.runtime.sections import ibm_narrative_pa, unify_narrative_pa
    from apps_rg.runtime.sections.role_episode.lane_config import _ROLE_LANES
    from apps_rg.runtime.sections.role_episode.prompt_compiler import _compiled_prompt
    from apps_rg.runtime.sections.role_narrative_v2.evidence_firewall import (
        decompose_ibm_narrative_claim_ledger_by_clause,
    )
    from apps_rg.runtime.validators.ibm_narrative_x2 import (
        check_ibm_narrative_claim_ledger_clause_decomposition,
    )

    # 1. Unify and IBM PA prompts drop 'Operationalized' from suggested openers and target crisp executive remit
    unify_src = Path(unify_narrative_pa.__file__).read_text(encoding="utf-8")
    ibm_src = Path(ibm_narrative_pa.__file__).read_text(encoding="utf-8")
    assert "REMIT & NATURAL VOICE LAW" in unify_src
    # One preferred band for every narrative, rendered from section_product_shape_ssot (audit ADV4-9).
    assert "narrative_length_rule()" in unify_src and "24–38" not in unify_src
    assert "THESIS SHAPE & NATURAL EXECUTIVE VOICE" in ibm_src
    assert "narrative_length_rule()" in ibm_src and "22–36" not in ibm_src

    # 2. InsurTech role_episode prompt includes ROLE_HEADER and bans 'Operationalized' / 'reducing barriers' AI filler
    ins_prompt = _compiled_prompt(
        _ROLE_LANES["insurtech_narrative"],
        {
            "insurtech_header": {
                "title": "Co-Founder & VP of Engineering",
                "employer": "InsurTech Cloud Solutions",
                "start_date": "2014-04",
                "end_date": "2017-03",
            },
            "selected_fact_plan": {"facts": [{"fact_id": "exp_insurtech_001", "claim_text": "Cloud economics for regulated carriers."}]},
            "allowed_fact_ids": ["exp_insurtech_001"],
            "companion_bullet_texts": "- bul_insurtech_001: Implemented SOC 2 controls.",
        },
    )
    assert "ROLE_HEADER" in ins_prompt
    assert "Co-Founder & VP of Engineering" in ins_prompt
    assert "REMIT & MANDATE FRAMING" in ins_prompt
    assert "NEVER open with 'Operationalized'" in ins_prompt

    # 3. IBM claim_ledger clause decomposer chunks 3 grounded bul_ibm_* themes cleanly without requiring ', establishing'
    companion = (
        "- bul_ibm_001: Architected executive BI dashboards across regulated financial services portfolios.\n"
        "- bul_ibm_002: Directed AWS Partner pre-sales solution architecture and alliance roadmaps.\n"
        "- bul_ibm_003: Led enterprise AWS cloud modernization and microservices architecture."
    )
    natural_sentence = (
        "Owned IBM's regulated financial services cloud modernization and AWS partner advisory charter "
        "across banking and insurance accounts."
    )
    parsed_ibm: dict[str, Any] = {"narrative_sentence": natural_sentence, "claim_ledger": []}
    decompose_ibm_narrative_claim_ledger_by_clause(
        parsed_ibm,
        narrative_sentence=natural_sentence,
        allowed_fact_ids={"bul_ibm_001", "bul_ibm_002", "bul_ibm_003"},
        companion_bullet_texts=companion,
    )
    cited_roots = {fid for row in parsed_ibm["claim_ledger"] for fid in row["source_fact_ids"]}
    assert cited_roots == {"bul_ibm_001", "bul_ibm_002", "bul_ibm_003"}
    assert all(len(row["source_fact_ids"]) <= 2 for row in parsed_ibm["claim_ledger"])
    ok_decomp, decomp_detail = check_ibm_narrative_claim_ledger_clause_decomposition(
        natural_sentence, parsed_ibm["claim_ledger"]
    )
    assert ok_decomp is True, decomp_detail

    # 4. Negative witness: a single ledger row packing 3 bul_ibm_* roots still fails closed
    bad_ok, bad_detail = check_ibm_narrative_claim_ledger_clause_decomposition(
        natural_sentence,
        [{"claim_text": natural_sentence, "source_fact_ids": ["bul_ibm_001", "bul_ibm_002", "bul_ibm_003"]}],
    )
    assert bad_ok is False
    assert bad_detail["reason"] == "loose_source_fact_id_union"


def test_wave8b_insurtech_header_fallback_ibm_cloud_mod_synonym_and_competencies_insurance_grounding() -> None:
    """Wave 8b: empty role header compiles safely, IBM 'cloud modernization' matches AWS modernization bullet, and insurance_agentic_ai competencies strip held C03 nodes and avoid early-career AI misbinding."""
    from apps_rg.runtime.reasoning.competencies_graph_pool import (
        build_competencies_targeting_context,
        preserve_allocated_competency_terms_in_merged,
    )
    from apps_rg.runtime.reasoning.bullet_lane_self_consistency import SelfConsistencyPath
    from apps_rg.runtime.sections.competency_capability_evidence import (
        HELD_INTERNAL_COMPETENCY_SKILL_IDS,
    )
    from apps_rg.runtime.sections.role_episode.lane_config import _ROLE_LANES
    from apps_rg.runtime.sections.role_episode.prompt_compiler import _compiled_prompt
    from apps_rg.runtime.validators.ibm_narrative_x2 import (
        ibm_narrative_material_fact_ids_for_sentence,
    )

    # 1. Empty header dict on insurtech_narrative must not raise AttributeError
    prompt = _compiled_prompt(
        _ROLE_LANES["insurtech_narrative"],
        {
            "selected_fact_plan": {"facts": [{"fact_id": "exp_insurtech_001", "claim_text": "AWS controls."}]},
            "allowed_fact_ids": ["exp_insurtech_001"],
        },
    )
    assert "employer=InsurTech" in prompt

    # 2. IBM 'AWS cloud modernization' matches bul_ibm_003 ('AWS modernization architecture and cloud-native microservices')
    comp_ibm = (
        "- bul_ibm_001: Architected enterprise BI dashboards across a $1B regulated financial portfolio.\n"
        "- bul_ibm_002: Directed AWS Partner pre-sales solution engineering across financial-services pursuits.\n"
        "- bul_ibm_003: Led enterprise AWS modernization architecture and cloud-native microservices for banking and insurance."
    )
    detected = ibm_narrative_material_fact_ids_for_sentence(
        "Owned IBM's Partner charter across regulated banking and insurance, aligning AWS cloud modernization and BI advisory.",
        comp_ibm,
    )
    assert not any(tok.startswith("unsupported_companion_theme:") for tok in detected), detected
    assert "bul_ibm_003" in detected

    # 3. Competencies baseline on insurance_agentic_ai strips held C03 skills, uses non-partner label, and binds modern AI bundles to Unify (not early_career)
    rp = {
        "target_title": "VP, Head of Artificial Intelligence",
        "target_company": "New York Life Insurance Company",
        "jd_text": "Lead enterprise AI.",
        "briefing": "Regulated carrier.",
        "selected_fact_plan": {
            "target_role_profile": "insurance_agentic_ai",
            "facts": [
                {"fact_id": "exp_early_career_001", "employer_lane": "early_career", "claim_text": "Actuarial capital pricing."},
                {"fact_id": "reb_unify_regulated_enterprise_ai_governance", "employer_lane": "unify", "claim_text": "Regulated enterprise AI governance and runtime control."},
            ],
        },
        "proof_pool_metadata": {
            "competency_capability_section_packet": {
                "competency_bundles": [
                    {
                        "competency_bundle_id": "ccb_partner_applied_ai_architecture",
                        "capability_family": "partner_applied_ai_architecture",
                        "display_label_candidate": "Partner Applied AI Architecture",
                        "graph_skill_node_ids": ["skill_partner_solution_architecture"],
                        "vocabulary_anchors": ["partner-ready applied AI reference architectures"],
                    },
                    {
                        "competency_bundle_id": "ccb_retrieval_context_engineering",
                        "capability_family": "retrieval_context_engineering",
                        "display_label_candidate": "Retrieval & Context Engineering",
                        "graph_skill_node_ids": ["skill_context_engineering", "skill_c03_metric_heterogeneity_selection", "skill_c03_reverse_traversal_receipts"],
                        "vocabulary_anchors": ["relationship-grounded context retrieval for enterprise workflows"],
                    },
                ]
            }
        },
    }
    tctx = build_competencies_targeting_context(
        rp,
        allowed_fact_ids={"exp_early_career_001", "reb_unify_regulated_enterprise_ai_governance", "fact_governance_005"},
    )
    by_bid = {c["competency_bundle_id"]: c for c in tctx["governed_required_bundle_candidates"]}
    # In-house profile: no "Commercial AI Delivery" repurposing of the partner bundle.
    assert "ccb_partner_applied_ai_architecture" not in by_bid
    assert "exp_early_career_001" not in by_bid["ccb_retrieval_context_engineering"]["source_fact_ids"]
    assert not (set(by_bid["ccb_retrieval_context_engineering"]["graph_skill_node_ids"]) & HELD_INTERNAL_COMPETENCY_SKILL_IDS)

    # 4. Actuarial/Greek derivatives allocated skill is routed out of ccb_llmops_reliability
    alloc = [{"section_id": "competencies", "claim_unit_id": "competencies:skill:01", "skill_id": "skill_risk_greek_stress_testing", "fact_id": "fact_quant_hpc_001", "root_id": "reb_early_career_derivatives_greeks_hedging"}]
    path_parsed = {
        "categories": [
            {
                "category_label": "LLMOps",
                "competency_bundle_id": "ccb_llmops_reliability",
                "terms": [{"text": "Multi-Greek derivatives stress testing and hedging", "source_fact_id": "fact_quant_hpc_001", "source_fact_ids": ["fact_quant_hpc_001"], "source_skill_ids": ["skill_risk_greek_stress_testing"], "allocation_claim_unit_id": "competencies:skill:01"}],
            }
        ]
    }
    merged_in = {
        "categories": [
            {"category_label": "LLMOps", "competency_bundle_id": "ccb_llmops_reliability", "source_fact_ids": ["fact_governance_005"], "terms": [{"text": "Model evaluation pipelines", "source_fact_id": "fact_governance_005", "source_fact_ids": ["fact_governance_005"]}]},
            {"category_label": "Distributed Systems", "competency_bundle_id": "ccb_distributed_systems_engineering", "source_fact_ids": ["fact_quant_hpc_001"], "terms": [{"text": "Cloud data pipelines", "source_fact_id": "fact_quant_hpc_001", "source_fact_ids": ["fact_quant_hpc_001"]}]},
        ]
    }
    out = preserve_allocated_competency_terms_in_merged(
        [SelfConsistencyPath(path_index=0, temperature=0.3, provider_result=None, raw_output="", parsed=path_parsed, parse_error="", runtime_generation_status="REAL_LLM")],
        merged_in,
        allowed_fact_ids={"fact_quant_hpc_001", "fact_governance_005"},
        allocation_assignments=alloc,
    )
    llmops = next(c for c in out["categories"] if c["competency_bundle_id"] == "ccb_llmops_reliability")
    dist = next(c for c in out["categories"] if c["competency_bundle_id"] == "ccb_distributed_systems_engineering")
    assert all(t.get("allocation_claim_unit_id") != "competencies:skill:01" for t in llmops["terms"])
    assert any(t.get("allocation_claim_unit_id") == "competencies:skill:01" for t in dist["terms"])


def test_wave9_ibm_narrative_prompt_forbids_partner_remit_and_ai_filler() -> None:
    """Wave 9: IBM narrative spec and PA prompt explicitly forbid 'Owned IBM's Partner remit' / 'Partner remit' and vague 'durable operating outcomes' filler while directing client/practice leadership grounded in IBM facts."""
    from apps_rg.runtime.sections import ibm_narrative_pa

    spec_text = (
        REPO_ROOT
        / "resume_graph_engine"
        / "src"
        / "apps_rg"
        / "prompt_assembly"
        / "templates"
        / "ibm_position_narrative_v1.yaml"
    ).read_text(encoding="utf-8")
    pa_src = Path(ibm_narrative_pa.__file__).read_text(encoding="utf-8")

    for text in (spec_text, pa_src):
        assert "Owned IBM's Partner remit" in text
        assert "Partner remit" in text
        assert "durable operating outcomes" in text
        assert "NLP/ML decision support" in text

    assert "open directly with the Partner executive remit" not in pa_src
    assert "open directly with Partner remit" not in spec_text


def test_wave9_insurtech_narrative_forbids_governed_decisioning_and_anchors_venture_charter() -> None:
    """Wave 9: InsurTech narrative spec and role_episode compiler forbid ungrounded 'governed decisioning' buzzword and anchor the Co-Founder & VP of Engineering charter without echoing companion bullets."""
    from apps_rg.runtime.sections.role_episode.lane_config import _ROLE_LANES
    from apps_rg.runtime.sections.role_episode.prompt_compiler import _compiled_prompt

    spec_text = (
        REPO_ROOT
        / "resume_graph_engine"
        / "src"
        / "apps_rg"
        / "prompt_assembly"
        / "templates"
        / "insurtech_narrative_v1.yaml"
    ).read_text(encoding="utf-8")
    assert "governed decisioning" in spec_text
    # The charter comes from ROLE_HEADER and the allocated facts, never from claims written into the spec.
    assert "ROLE_HEADER venture and platform" in spec_text
    assert "NYDFS/NAIC" not in spec_text

    prompt = _compiled_prompt(
        _ROLE_LANES["insurtech_narrative"],
        {
            "insurtech_header": {
                "title": "Co-Founder & VP of Engineering",
                "employer": "InsurTech Cloud Solutions",
                "start_date": "2014-04",
                "end_date": "2017-03",
            },
            "selected_fact_plan": {
                "facts": [
                    {
                        "fact_id": "reb_insurtech_aws_cloud_economics",
                        "claim_text": "Built insurer AWS modernization business cases around workload economics.",
                    }
                ]
            },
            "allowed_fact_ids": ["reb_insurtech_aws_cloud_economics"],
            "companion_bullet_texts": "- bul_insurtech_001: Directed AWS modernization of policy-administration workloads.",
        },
    )
    assert "governed decisioning" in prompt
    assert "Co-Founder & VP of Engineering" in prompt
    assert "Built insurer AWS modernization business cases around workload economics." in prompt
    assert "NYDFS/NAIC" not in prompt


def test_wave10_competencies_semantic_coherence_zero_jargon_and_8_of_8_allocation_parity() -> None:
    """Wave 10: actuarial/derivatives terms relocate out of LLMOps into Actuarial, Quantitative & Risk Analytics, BCBS 239 relocates to Governance, held C03 & unallowed vendor-roadmap skill IDs are stripped, retrieval avoids misbound fact_governance_005 & opaque jargon, and 8/8 allocation parity passes."""
    from apps_rg.runtime.c0.competencies_graph_authority import (
        reconcile_competencies_allocation_claim_units,
    )
    from apps_rg.runtime.judges.competencies_x1d import _sanitize_categories_for_judge_packet
    from apps_rg.runtime.reasoning.competencies_graph_pool import (
        build_competencies_targeting_context,
        preserve_allocated_competency_terms_in_merged,
    )
    from apps_rg.runtime.sections import competencies_pa
    from apps_rg.runtime.sections.competencies_rigor import (
        check_competencies_approved_category_labels,
        check_competencies_min_items_per_category,
    )
    from apps_rg.runtime.sections.competency_capability_evidence import (
        HELD_INTERNAL_COMPETENCY_SKILL_IDS,
        build_competency_capability_section_packet,
        is_held_internal_competency_skill_id,
        stamp_competency_bundle_bindings,
    )

    # 1. Bundle packet & JSON contain zero held C03 nodes, zero unallowed vendor-roadmap ID, and zero opaque retrieval jargon
    packet = build_competency_capability_section_packet("competencies")
    for rec in packet["competency_bundles"]:
        for sid in rec.get("graph_skill_node_ids") or []:
            assert not is_held_internal_competency_skill_id(sid), f"Held/unallowed skill leaked: {sid}"
        assert "skill_p2_gtm_joint_vendor_roadmaps" not in (rec.get("graph_skill_node_ids") or [])
        for anchor in rec.get("vocabulary_anchors") or []:
            low = anchor.lower()
            assert "authority-ordered prompt context assembly" not in low
            assert "dense-sparse retrieval with relationship-aware ranking" not in low
            assert "evaluation gauntlets" not in low

    # 2. Retrieval baseline prefers skill_graph_aware_relationship_grounding / reb_unify over fact_governance_005
    allowed_34 = {
        "exp_early_career_001",
        "exp_insurtech_001",
        "fact_consulting_001",
        "fact_governance_005",
        "fact_quant_act_002",
        "fact_quant_hpc_001",
        "reb_early_career_actuarial_pricing_reserving",
        "reb_early_career_credentials_quantitative_pedigree",
        "reb_early_career_derivatives_greeks_hedging",
        "reb_early_career_stochastic_capital_hpc",
        "reb_ey_erm_risk_governance",
        "reb_insurtech_insurance_regulatory_cloud_adoption_standards",
        "reb_insurtech_regulated_aws_control_implementation",
        "reb_unify_regulated_enterprise_ai_governance",
        "skill_capital_pricing_actuarial",
        "skill_capital_regulatory_capital",
        "skill_confidence_based_escalation",
        "skill_credit_adjudication_default_risk",
        "skill_graph_aware_relationship_grounding",
        "skill_hitl_escalation_architecture",
        "skill_insurance_liabilities_embedded_options",
        "skill_insurance_regulator_cloud_adoption_engagement",
        "skill_llm_judge_packet_design",
        "skill_risk_data_aggregation_bcbs239",
        "skill_risk_enterprise_risk_controls",
        "skill_risk_greek_stress_testing",
        "skill_risk_model_risk",
        "skill_risk_three_lines_of_defense",
        "skill_sr_insurtech_regulated_insurer_controls",
    }
    tctx = build_competencies_targeting_context(
        {
            "target_title": "VP, Head of Artificial Intelligence",
            "target_company": "New York Life Insurance Company",
            "jd_text": "Lead enterprise AI.",
            "briefing": "Regulated carrier.",
            "selected_fact_plan": {"target_role_profile": "insurance_agentic_ai", "facts": []},
            "proof_pool_metadata": {"competency_capability_section_packet": packet},
        },
        allowed_fact_ids=allowed_34,
    )
    by_bid = {c["competency_bundle_id"]: c for c in tctx["governed_required_bundle_candidates"]}
    ret_baseline = by_bid["ccb_retrieval_context_engineering"]
    assert ret_baseline["source_fact_ids"][0] == "skill_graph_aware_relationship_grounding"
    assert "fact_governance_005" not in ret_baseline["source_fact_ids"]
    assert all(not is_held_internal_competency_skill_id(s) for s in ret_baseline["graph_skill_node_ids"])
    # In-house profile: the partner/applied-AI family is optional, so no partner baseline exists.
    assert "ccb_partner_applied_ai_architecture" not in by_bid

    # 3. Reproduce exact p_14dcd8 misplacements (8/8 allocated units) and verify relocation, display label alignment, and 8/8 parity
    alloc_8 = [
        {"section_id": "competencies", "claim_unit_id": "competencies:skill:01", "skill_id": "skill_risk_greek_stress_testing", "fact_id": "fact_quant_hpc_001", "root_id": "reb_early_career_derivatives_greeks_hedging"},
        {"section_id": "competencies", "claim_unit_id": "competencies:skill:02", "skill_id": "skill_insurance_regulator_cloud_adoption_engagement", "fact_id": "exp_insurtech_001", "root_id": "reb_insurtech_insurance_regulatory_cloud_adoption_standards"},
        {"section_id": "competencies", "claim_unit_id": "competencies:skill:03", "skill_id": "skill_hitl_escalation_architecture", "fact_id": "fact_governance_005", "root_id": "reb_unify_regulated_enterprise_ai_governance"},
        {"section_id": "competencies", "claim_unit_id": "competencies:skill:04", "skill_id": "skill_insurance_liabilities_embedded_options", "fact_id": "fact_quant_act_002", "root_id": "reb_early_career_actuarial_pricing_reserving"},
        {"section_id": "competencies", "claim_unit_id": "competencies:skill:05", "skill_id": "skill_capital_regulatory_capital", "fact_id": "exp_early_career_001", "root_id": "reb_early_career_stochastic_capital_hpc"},
        {"section_id": "competencies", "claim_unit_id": "competencies:skill:06", "skill_id": "skill_sr_insurtech_regulated_insurer_controls", "fact_id": "exp_insurtech_001", "root_id": "reb_insurtech_regulated_aws_control_implementation"},
        {"section_id": "competencies", "claim_unit_id": "competencies:skill:07", "skill_id": "skill_capital_pricing_actuarial", "fact_id": "exp_early_career_001", "root_id": "reb_early_career_credentials_quantitative_pedigree"},
        {"section_id": "competencies", "claim_unit_id": "competencies:skill:08", "skill_id": "skill_risk_three_lines_of_defense", "fact_id": "fact_consulting_001", "root_id": "reb_ey_erm_risk_governance"},
    ]
    p_14dcd8_merged = {
        "categories": [
            {
                "category_id": "ai_platform_leadership",
                "category_label": "AI Platform Leadership",
                "competency_bundle_id": "ccb_agentic_platforms",
                "source_fact_ids": ["fact_governance_005", "reb_unify_regulated_enterprise_ai_governance", "skill_confidence_based_escalation"],
                "graph_skill_node_ids": ["skill_governed_agentic_systems_architecture"],
                "terms": [
                    {"text": "Governed multi-agent orchestration platforms", "source_fact_id": "fact_governance_005", "source_fact_ids": ["fact_governance_005"]},
                    {"text": "Policy-bound autonomous workflow routing engines", "source_fact_id": "reb_unify_regulated_enterprise_ai_governance", "source_fact_ids": ["reb_unify_regulated_enterprise_ai_governance"]},
                    {"text": "Policy-bounded AI execution for enterprise workflows", "source_fact_id": "skill_confidence_based_escalation", "source_fact_ids": ["skill_confidence_based_escalation"]},
                ],
            },
            {
                "category_id": "governance_risk_compliance",
                "category_label": "Governance, Risk & Compliance",
                "competency_bundle_id": "ccb_runtime_governance",
                "source_fact_ids": ["fact_governance_005", "fact_consulting_001", "skill_risk_model_risk"],
                "graph_skill_node_ids": ["skill_hitl_escalation_architecture", "skill_risk_three_lines_of_defense"],
                "terms": [
                    {"text": "Human-in-the-loop escalation architecture for regulated decisions", "allocation_claim_unit_id": "competencies:skill:03", "source_skill_ids": ["skill_hitl_escalation_architecture"], "source_fact_id": "fact_governance_005", "source_fact_ids": ["fact_governance_005"]},
                    {"text": "Three-lines-of-defense risk governance and accountability models", "allocation_claim_unit_id": "competencies:skill:08", "source_skill_ids": ["skill_risk_three_lines_of_defense"], "source_fact_id": "fact_consulting_001", "source_fact_ids": ["fact_consulting_001"]},
                    {"text": "Fail-closed runtime control gates with auditability", "source_fact_id": "skill_risk_model_risk", "source_fact_ids": ["skill_risk_model_risk"]},
                ],
            },
            {
                "category_id": "data_analytics_modernization",
                "category_label": "Data & Analytics Modernization",
                "competency_bundle_id": "ccb_distributed_systems_engineering",
                "source_fact_ids": ["exp_insurtech_001", "exp_early_career_001"],
                "graph_skill_node_ids": ["skill_sr_insurtech_regulated_insurer_controls", "skill_insurance_regulator_cloud_adoption_engagement", "skill_capital_regulatory_capital"],
                "terms": [
                    {"text": "Regulated AWS security controls for insurers", "allocation_claim_unit_id": "competencies:skill:06", "source_skill_ids": ["skill_sr_insurtech_regulated_insurer_controls"], "source_fact_id": "exp_insurtech_001", "source_fact_ids": ["exp_insurtech_001"]},
                    {"text": "Insurer cloud adoption and regulatory readiness", "allocation_claim_unit_id": "competencies:skill:02", "source_skill_ids": ["skill_insurance_regulator_cloud_adoption_engagement"], "source_fact_id": "exp_insurtech_001", "source_fact_ids": ["exp_insurtech_001"]},
                    {"text": "High-performance stochastic capital valuation compute frameworks", "allocation_claim_unit_id": "competencies:skill:05", "source_skill_ids": ["skill_capital_regulatory_capital"], "source_fact_id": "exp_early_career_001", "source_fact_ids": ["exp_early_career_001"]},
                ],
            },
            {
                "category_id": "tech_strategy_innovation",
                "category_label": "Technology Strategy & Innovation",
                "resume_display_label": "Retrieval & Context Engineering",
                "competency_bundle_id": "ccb_retrieval_context_engineering",
                "source_fact_ids": ["skill_graph_aware_relationship_grounding", "reb_unify_regulated_enterprise_ai_governance"],
                "graph_skill_node_ids": ["skill_context_engineering", "skill:c03:retrieval_quality_guardrails", "skill_c03_metric_heterogeneity_selection"],
                "terms": [
                    {"text": "Graph-grounded enterprise knowledge retrieval systems", "source_fact_id": "skill_graph_aware_relationship_grounding", "source_fact_ids": ["skill_graph_aware_relationship_grounding"], "source_skill_ids": ["skill_context_engineering", "skill:c03:retrieval_quality_guardrails"]},
                    {"text": "Hybrid semantic and lexical search architecture", "source_fact_id": "skill_graph_aware_relationship_grounding", "source_fact_ids": ["skill_graph_aware_relationship_grounding"], "source_skill_ids": ["skill_context_engineering"]},
                    {"text": "Evidence-grounded context assembly for AI workflows", "source_fact_id": "reb_unify_regulated_enterprise_ai_governance", "source_fact_ids": ["reb_unify_regulated_enterprise_ai_governance"], "source_skill_ids": ["skill_context_engineering"]},
                ],
            },
            {
                "category_id": "engineering_delivery_leadership",
                "category_label": "Engineering & Delivery Leadership",
                "competency_bundle_id": "ccb_engineering_leadership",
                "source_fact_ids": ["reb_early_career_credentials_quantitative_pedigree", "skill_risk_data_aggregation_bcbs239", "skill_risk_enterprise_risk_controls"],
                "graph_skill_node_ids": ["skill_svp_it_strategy_innovation"],
                "terms": [
                    {"text": "C-suite AI strategy and operating cadences", "source_fact_id": "reb_early_career_credentials_quantitative_pedigree", "source_fact_ids": ["reb_early_career_credentials_quantitative_pedigree"]},
                    {"text": "BCBS 239 metadata standards and lineage", "source_fact_id": "skill_risk_data_aggregation_bcbs239", "source_fact_ids": ["skill_risk_data_aggregation_bcbs239"]},
                    {"text": "Enterprise risk controls for regulated delivery", "source_fact_id": "skill_risk_enterprise_risk_controls", "source_fact_ids": ["skill_risk_enterprise_risk_controls"]},
                ],
            },
            {
                "category_id": "llmops_reliability",
                "category_label": "LLMOps & Reliability",
                "competency_bundle_id": "ccb_llmops_reliability",
                "source_fact_ids": ["fact_quant_hpc_001", "reb_early_career_derivatives_greeks_hedging", "skill_llm_judge_packet_design", "skill_confidence_based_escalation"],
                "graph_skill_node_ids": ["skill_audit_grade_observability", "skill_risk_greek_stress_testing"],
                "terms": [
                    {"text": "Multi-Greek derivative stress testing and hedging", "allocation_claim_unit_id": "competencies:skill:01", "source_skill_ids": ["skill_risk_greek_stress_testing"], "source_fact_id": "fact_quant_hpc_001", "source_fact_ids": ["fact_quant_hpc_001"]},
                    {"text": "Automated AI evaluation and quality assurance", "source_fact_id": "skill_llm_judge_packet_design", "source_fact_ids": ["skill_llm_judge_packet_design"]},
                    {"text": "Confidence-calibrated escalation thresholds for production reliability", "source_fact_id": "skill_confidence_based_escalation", "source_fact_ids": ["skill_confidence_based_escalation"]},
                ],
            },
            {
                "category_id": "commercial_operating_impact",
                "category_label": "Commercial & Operating Impact",
                "competency_bundle_id": "ccb_platform_productization",
                "source_fact_ids": ["fact_quant_act_002", "exp_early_career_001", "skill_credit_adjudication_default_risk"],
                "graph_skill_node_ids": ["skill_agentic_platform_productization", "skill_insurance_liabilities_embedded_options", "skill_capital_pricing_actuarial"],
                "terms": [
                    {"text": "Actuarial liability modeling with embedded options", "allocation_claim_unit_id": "competencies:skill:04", "source_skill_ids": ["skill_insurance_liabilities_embedded_options"], "source_fact_id": "fact_quant_act_002", "source_fact_ids": ["fact_quant_act_002"]},
                    {"text": "Quantitative actuarial pricing and solvency frameworks", "allocation_claim_unit_id": "competencies:skill:07", "source_skill_ids": ["skill_capital_pricing_actuarial"], "source_fact_id": "exp_early_career_001", "source_fact_ids": ["exp_early_career_001"]},
                    {"text": "Credit adjudication and default risk analytics", "source_fact_id": "skill_credit_adjudication_default_risk", "source_fact_ids": ["skill_credit_adjudication_default_risk"]},
                ],
            },
            {
                "category_id": "cloud_partner_ecosystems",
                "category_label": "Cloud & Partner Ecosystems",
                "resume_display_label": "Applied AI Reference Architecture & Enablement",
                "competency_bundle_id": "ccb_partner_applied_ai_architecture",
                "source_fact_ids": ["reb_unify_regulated_enterprise_ai_governance"],
                "graph_skill_node_ids": ["skill_partner_solution_architecture", "skill_p2_gtm_joint_vendor_roadmaps"],
                "terms": [
                    {"text": "Enterprise applied AI reference architectures", "source_fact_id": "reb_unify_regulated_enterprise_ai_governance", "source_fact_ids": ["reb_unify_regulated_enterprise_ai_governance"], "source_skill_ids": ["skill_partner_solution_architecture", "skill_p2_gtm_joint_vendor_roadmaps"]},
                    {"text": "Reusable AI solution accelerators for business lines", "source_fact_id": "reb_unify_regulated_enterprise_ai_governance", "source_fact_ids": ["reb_unify_regulated_enterprise_ai_governance"]},
                    {"text": "Production AI deployment enablement and assurance patterns", "source_fact_id": "reb_unify_regulated_enterprise_ai_governance", "source_fact_ids": ["reb_unify_regulated_enterprise_ai_governance"]},
                ],
            },
        ]
    }
    fixed = preserve_allocated_competency_terms_in_merged(
        [],
        p_14dcd8_merged,
        allowed_fact_ids=allowed_34,
        allocation_assignments=alloc_8,
    )
    stamp_competency_bundle_bindings(fixed["competencies"], packet=packet)
    stamp_competency_bundle_bindings(fixed["categories"], packet=packet)

    by_bundle = {c["competency_bundle_id"]: c for c in fixed["competencies"]}
    llmops = by_bundle["ccb_llmops_reliability"]
    assert all("greek" not in t["text"].lower() for t in llmops["terms"])
    assert "fact_quant_hpc_001" not in llmops["source_fact_ids"]
    assert len(llmops["terms"]) >= 3

    quant_cat = by_bundle["ccb_platform_productization"]
    assert quant_cat["category_label"] == "Commercial & Operating Impact"
    assert quant_cat["resume_display_label"] == "Actuarial, Quantitative & Risk Analytics"
    quant_uids = {t.get("allocation_claim_unit_id") for t in quant_cat["terms"]}
    assert {"competencies:skill:01", "competencies:skill:04", "competencies:skill:07"} <= quant_uids

    eng = by_bundle["ccb_engineering_leadership"]
    assert all("bcbs" not in t["text"].lower() for t in eng["terms"])
    assert all(t["source_fact_id"] != "reb_early_career_credentials_quantitative_pedigree" for t in eng["terms"])
    assert len(eng["terms"]) >= 3

    gov = by_bundle["ccb_runtime_governance"]
    assert any("bcbs 239" in t["text"].lower() for t in gov["terms"])

    # 4. Zero held C03 or unallowed vendor-roadmap IDs after stamping + judge packet sanitization
    for cat in fixed["competencies"]:
        assert not (set(cat.get("graph_skill_node_ids") or []) & HELD_INTERNAL_COMPETENCY_SKILL_IDS)
        for t in cat.get("terms") or []:
            assert not (set(t.get("source_skill_ids") or []) & HELD_INTERNAL_COMPETENCY_SKILL_IDS)

    judge_cats = _sanitize_categories_for_judge_packet(
        fixed["competencies"],
        allowed_fact_packet={"allowed_fact_ids": sorted(allowed_34 | {"skill_context_engineering", "skill_partner_solution_architecture"})},
    )
    judge_by_bundle = {c["competency_bundle_id"]: c for c in judge_cats}
    assert judge_by_bundle["ccb_platform_productization"]["category_label"] == "Actuarial, Quantitative & Risk Analytics"
    assert "skill_p2_gtm_joint_vendor_roadmaps" not in judge_by_bundle["ccb_partner_applied_ai_architecture"]["graph_skill_node_ids"]
    assert "skill:c03:retrieval_quality_guardrails" not in judge_by_bundle["ccb_retrieval_context_engineering"]["graph_skill_node_ids"]

    # 5. X2 approved labels, min items, and 8/8 allocation parity all PASS
    ok_lbl, err_lbl = check_competencies_approved_category_labels(fixed["competencies"])
    assert ok_lbl is True, err_lbl
    ok_min, err_min = check_competencies_min_items_per_category(fixed["competencies"])
    assert ok_min is True, err_min
    rec = reconcile_competencies_allocation_claim_units(
        fixed,
        selected_plan={"allocation_assignments": alloc_8, "facts": []},
        allowed_fact_ids=allowed_34,
    )
    assert rec["pass"] is True
    assert rec["matched_claim_unit_count"] == 8

    # 6. PA prompt explicitly forbids opaque internal pipeline jargon and misrouted derivatives/BCBS
    pa_src = Path(competencies_pa.__file__).read_text(encoding="utf-8")
    assert "Bounded execution spines" in pa_src
    assert "Actuarial, Quantitative & Risk Analytics" in pa_src
    assert "reb_early_career_credentials_quantitative_pedigree" in pa_src


def test_wave11_competencies_non_partner_display_label_overlap_jargon_and_selector_support() -> None:
    """Wave 11 regression guard:
    1. ccb_partner_applied_ai_architecture stamps resume_display_label='Applied AI Reference Architecture & Enablement'
       on non-partner profiles across align_competency_category_display_labels, preserve_allocated_competency_terms_in_merged,
       and _sanitize_categories_for_judge_packet while preserving category_label for X2 approval.
    2. Engineering & Delivery Leadership routes model-risk/operating-governance terms to Governance, Risk & Compliance
       (zero overlap) and LLMOps & Reliability preserves 'reliability' terms (no 'liability' substring collision) with
       zero 'exit enforcement' jargon.
    3. Raw Path 0 categories citing valid skill_* IDs in source_fact_ids or category-level graph_skill_node_ids pass
       competencies_candidate_support_score >= 0.72 without false replacement by synthetic baselines (eliminating the
       142s prejudge rewrite hotspot) while keeping 8/8 competencies:skill:01..08 allocation parity.
    """
    from apps_rg.runtime.c0.competencies_graph_authority import (
        reconcile_competencies_allocation_claim_units,
    )
    from apps_rg.runtime.judges.competencies_x1d import (
        _competencies_display_text,
        _sanitize_categories_for_judge_packet,
    )
    from apps_rg.runtime.reasoning.competencies_graph_pool import (
        align_competency_category_display_labels,
        competencies_candidate_support_score,
        is_actuarial_quant_risk_term,
        preserve_allocated_competency_terms_in_merged,
    )
    from apps_rg.runtime.sections import ExecutiveVoiceRepairAgent, competencies_pa
    from apps_rg.runtime.sections.competencies_rigor import (
        check_competencies_approved_category_labels,
    )
    from apps_rg.runtime.validators.competencies_x2 import (
        term_supports_resume_or_graph,
    )

    # 1. Word-boundary guard: 'reliability' must never match 'liability'
    assert not is_actuarial_quant_risk_term({"text": "Auditable compliance testing for production reliability"})
    assert is_actuarial_quant_risk_term({"text": "Embedded-option life and annuity liability valuation"})
    assert is_actuarial_quant_risk_term({"source_skill_ids": ["skill_insurance_liabilities_embedded_options"]})

    # 2. Selector support score: valid skill_* IDs in source_fact_ids + category graph_skill_node_ids pass >= 0.72
    allowed_facts = {
        "fact_governance_005",
        "fact_consulting_001",
        "fact_quant_hpc_001",
        "fact_quant_act_002",
        "exp_early_career_001",
        "exp_insurtech_001",
        "reb_unify_regulated_enterprise_ai_governance",
        "reb_ey_erm_risk_governance",
        "reb_insurtech_insurance_regulatory_cloud_adoption_standards",
        "reb_insurtech_regulated_aws_control_implementation",
        "reb_early_career_stochastic_capital_hpc",
        "reb_early_career_derivatives_greeks_hedging",
        "reb_early_career_actuarial_pricing_reserving",
        "reb_early_career_credentials_quantitative_pedigree",
        "skill_graph_aware_relationship_grounding",
        "skill_llm_judge_packet_design",
        "skill_confidence_based_escalation",
        "skill_risk_model_risk",
        "skill_risk_greek_stress_testing",
        "skill_insurance_regulator_cloud_adoption_engagement",
        "skill_hitl_escalation_architecture",
        "skill_insurance_liabilities_embedded_options",
        "skill_capital_regulatory_capital",
        "skill_sr_insurtech_regulated_insurer_controls",
        "skill_capital_pricing_actuarial",
        "skill_risk_three_lines_of_defense",
    }
    allowed_skills = {
        "skill_graph_aware_relationship_grounding",
        "skill_llm_judge_packet_design",
        "skill_confidence_based_escalation",
        "skill_partner_solution_architecture",
        "skill_risk_greek_stress_testing",
        "skill_insurance_regulator_cloud_adoption_engagement",
        "skill_hitl_escalation_architecture",
        "skill_insurance_liabilities_embedded_options",
        "skill_capital_regulatory_capital",
        "skill_sr_insurtech_regulated_insurer_controls",
        "skill_capital_pricing_actuarial",
        "skill_risk_three_lines_of_defense",
    }
    assert term_supports_resume_or_graph(
        {"text": "Graph-grounded knowledge retrieval for complex queries", "source_fact_ids": ["skill_graph_aware_relationship_grounding"]},
        allowed_fact_ids=allowed_facts,
        allowed_skill_ids=allowed_skills,
        resume_support_blob_lower="",
    )
    raw_retrieval_cat = {
        "category_label": "Technology Strategy & Innovation",
        "competency_bundle_id": "ccb_retrieval_context_engineering",
        "source_fact_ids": ["skill_graph_aware_relationship_grounding"],
        "graph_skill_node_ids": ["skill_graph_aware_relationship_grounding"],
        "terms": [
            {"text": "Graph-grounded knowledge retrieval for complex queries", "source_fact_ids": ["skill_graph_aware_relationship_grounding"]},
            {"text": "Evidence-backed context assembly for analytical precision", "source_fact_ids": ["skill_graph_aware_relationship_grounding"]},
            {"text": "Relationship-aware search grounding across institutional records", "source_fact_ids": ["skill_graph_aware_relationship_grounding"]},
        ],
    }
    assert competencies_candidate_support_score(
        raw_retrieval_cat,
        allowed_fact_ids=allowed_facts,
        allowed_skill_ids=allowed_skills,
        resume_support_blob_lower="",
    ) >= 0.72

    raw_partner_cat = {
        "category_label": "Cloud & Partner Ecosystems",
        "competency_bundle_id": "ccb_partner_applied_ai_architecture",
        "source_fact_ids": ["reb_unify_regulated_enterprise_ai_governance"],
        "graph_skill_node_ids": ["skill_partner_solution_architecture"],
        "terms": [
            {"text": "Enterprise applied AI reference blueprints", "source_fact_ids": ["reb_unify_regulated_enterprise_ai_governance"]},
            {"text": "Safe ecosystem integration patterns for distribution", "source_fact_ids": ["reb_unify_regulated_enterprise_ai_governance"]},
            {"text": "Reusable solution accelerators for commercial enablement", "source_fact_ids": ["reb_unify_regulated_enterprise_ai_governance"]},
        ],
    }
    assert competencies_candidate_support_score(
        raw_partner_cat,
        allowed_fact_ids=allowed_facts,
        allowed_skill_ids=allowed_skills,
        resume_support_blob_lower="",
    ) >= 0.72

    # 3. Full 8-category Path 0 pass: non-partner label + zero EngLead overlap + 8/8 allocation parity
    alloc_8 = [
        {"claim_unit_id": "competencies:skill:01", "section_id": "competencies", "fact_id": "fact_quant_hpc_001", "root_id": "reb_early_career_derivatives_greeks_hedging", "skill_id": "skill_risk_greek_stress_testing"},
        {"claim_unit_id": "competencies:skill:02", "section_id": "competencies", "fact_id": "exp_insurtech_001", "root_id": "reb_insurtech_insurance_regulatory_cloud_adoption_standards", "skill_id": "skill_insurance_regulator_cloud_adoption_engagement"},
        {"claim_unit_id": "competencies:skill:03", "section_id": "competencies", "fact_id": "fact_governance_005", "root_id": "reb_unify_regulated_enterprise_ai_governance", "skill_id": "skill_hitl_escalation_architecture"},
        {"claim_unit_id": "competencies:skill:04", "section_id": "competencies", "fact_id": "fact_quant_act_002", "root_id": "reb_early_career_actuarial_pricing_reserving", "skill_id": "skill_insurance_liabilities_embedded_options"},
        {"claim_unit_id": "competencies:skill:05", "section_id": "competencies", "fact_id": "exp_early_career_001", "root_id": "reb_early_career_stochastic_capital_hpc", "skill_id": "skill_capital_regulatory_capital"},
        {"claim_unit_id": "competencies:skill:06", "section_id": "competencies", "fact_id": "exp_insurtech_001", "root_id": "reb_insurtech_regulated_aws_control_implementation", "skill_id": "skill_sr_insurtech_regulated_insurer_controls"},
        {"claim_unit_id": "competencies:skill:07", "section_id": "competencies", "fact_id": "exp_early_career_001", "root_id": "reb_early_career_credentials_quantitative_pedigree", "skill_id": "skill_capital_pricing_actuarial"},
        {"claim_unit_id": "competencies:skill:08", "section_id": "competencies", "fact_id": "fact_consulting_001", "root_id": "reb_ey_erm_risk_governance", "skill_id": "skill_risk_three_lines_of_defense"},
    ]
    parsed_doc = {
        "selected_fact_plan": {"target_role_profile": "insurance_agentic_ai"},
        "competencies": [
            {
                "category_label": "AI Platform Leadership",
                "competency_bundle_id": "ccb_agentic_platforms",
                "source_fact_ids": ["reb_unify_regulated_enterprise_ai_governance"],
                "terms": [
                    {"text": "Multi-agent workflow orchestration across enterprise environments", "source_fact_id": "reb_unify_regulated_enterprise_ai_governance", "source_fact_ids": ["reb_unify_regulated_enterprise_ai_governance"]},
                    {"text": "Policy-bound autonomous agent control plane design", "source_fact_id": "reb_unify_regulated_enterprise_ai_governance", "source_fact_ids": ["reb_unify_regulated_enterprise_ai_governance"]},
                    {"text": "Reusable AI platform architecture for scale", "source_fact_id": "reb_unify_regulated_enterprise_ai_governance", "source_fact_ids": ["reb_unify_regulated_enterprise_ai_governance"]},
                ],
            },
            {
                "category_label": "Governance, Risk & Compliance",
                "competency_bundle_id": "ccb_runtime_governance",
                "source_fact_ids": ["fact_governance_005", "fact_consulting_001", "exp_insurtech_001"],
                "terms": [
                    {"text": "Human-in-the-loop escalation workflows for regulated AI", "allocation_claim_unit_id": "competencies:skill:03", "source_skill_ids": ["skill_hitl_escalation_architecture"], "source_fact_id": "fact_governance_005", "source_fact_ids": ["fact_governance_005"]},
                    {"text": "Three-lines-of-defense accountability and BCBS 239 oversight", "allocation_claim_unit_id": "competencies:skill:08", "source_skill_ids": ["skill_risk_three_lines_of_defense"], "source_fact_id": "fact_consulting_001", "source_fact_ids": ["fact_consulting_001"]},
                    {"text": "Insurance regulator cloud adoption readiness engagement", "allocation_claim_unit_id": "competencies:skill:02", "source_skill_ids": ["skill_insurance_regulator_cloud_adoption_engagement"], "source_fact_id": "exp_insurtech_001", "source_fact_ids": ["exp_insurtech_001"]},
                ],
            },
            raw_retrieval_cat,
            {
                "category_label": "LLMOps & Reliability",
                "competency_bundle_id": "ccb_llmops_reliability",
                "source_fact_ids": ["reb_unify_regulated_enterprise_ai_governance"],
                "terms": [
                    {"text": "Automated evaluation and production reliability standards", "source_fact_id": "skill_llm_judge_packet_design", "source_fact_ids": ["skill_llm_judge_packet_design"]},
                    {"text": "Confidence-calibrated human oversight for regulated workflows", "source_fact_id": "skill_confidence_based_escalation", "source_fact_ids": ["skill_confidence_based_escalation"]},
                    {"text": "Auditable compliance testing for production reliability", "source_fact_id": "reb_unify_regulated_enterprise_ai_governance", "source_fact_ids": ["reb_unify_regulated_enterprise_ai_governance"]},
                ],
            },
            {
                "category_label": "Data & Analytics Modernization",
                "competency_bundle_id": "ccb_distributed_systems_engineering",
                "source_fact_ids": ["exp_early_career_001", "exp_insurtech_001"],
                "terms": [
                    {"text": "High-performance stochastic compute for capital adequacy", "allocation_claim_unit_id": "competencies:skill:05", "source_skill_ids": ["skill_capital_regulatory_capital"], "source_fact_id": "exp_early_career_001", "source_fact_ids": ["exp_early_career_001"]},
                    {"text": "SOC 2 AWS security controls implementation", "allocation_claim_unit_id": "competencies:skill:06", "source_skill_ids": ["skill_sr_insurtech_regulated_insurer_controls"], "source_fact_id": "exp_insurtech_001", "source_fact_ids": ["exp_insurtech_001"]},
                    {"text": "Metadata-driven risk data aggregation modernization", "source_fact_id": "reb_ey_erm_risk_governance", "source_fact_ids": ["reb_ey_erm_risk_governance"]},
                ],
            },
            {
                "category_label": "Commercial & Operating Impact",
                "competency_bundle_id": "ccb_platform_productization",
                "source_fact_ids": ["fact_quant_hpc_001", "fact_quant_act_002", "exp_early_career_001"],
                "terms": [
                    {"text": "Multi-Greek derivatives hedging and sensitivity modeling", "allocation_claim_unit_id": "competencies:skill:01", "source_skill_ids": ["skill_risk_greek_stress_testing"], "source_fact_id": "fact_quant_hpc_001", "source_fact_ids": ["fact_quant_hpc_001"]},
                    {"text": "Embedded-option life and annuity liability valuation", "allocation_claim_unit_id": "competencies:skill:04", "source_skill_ids": ["skill_insurance_liabilities_embedded_options"], "source_fact_id": "fact_quant_act_002", "source_fact_ids": ["fact_quant_act_002"]},
                    {"text": "Statutory reserving and actuarial solvency pricing", "allocation_claim_unit_id": "competencies:skill:07", "source_skill_ids": ["skill_capital_pricing_actuarial"], "source_fact_id": "exp_early_career_001", "source_fact_ids": ["exp_early_career_001"]},
                ],
            },
            raw_partner_cat,
            {
                "category_label": "Engineering & Delivery Leadership",
                "competency_bundle_id": "ccb_engineering_leadership",
                "source_fact_ids": ["fact_governance_005", "reb_unify_regulated_enterprise_ai_governance"],
                "terms": [
                    {"text": "Executive AI councils and operating governance", "source_fact_id": "fact_governance_005", "source_fact_ids": ["fact_governance_005"]},
                    {"text": "Model-risk discipline across financial portfolios", "source_fact_id": "skill_risk_model_risk", "source_fact_ids": ["skill_risk_model_risk"]},
                    {"text": "Regulatory IT transformation and legacy modernization", "source_fact_id": "fact_consulting_001", "source_fact_ids": ["fact_consulting_001"]},
                ],
            },
        ],
    }

    merged = preserve_allocated_competency_terms_in_merged(
        [],
        parsed_doc,
        allowed_fact_ids=allowed_facts,
        allocation_assignments=alloc_8,
        target_role_profile="insurance_agentic_ai",
    )
    by_bid = {c["competency_bundle_id"]: c for c in merged["competencies"]}

    # ccb_partner_applied_ai_architecture preserves X2 approved category_label while stamping non-partner display label
    assert by_bid["ccb_partner_applied_ai_architecture"]["category_label"] == "Cloud & Partner Ecosystems"
    assert by_bid["ccb_partner_applied_ai_architecture"]["resume_display_label"] == "Commercial AI Delivery & Business Impact"

    # Engineering & Delivery Leadership has ZERO model-risk / governance overlap
    eng_texts = [t["text"].lower() for t in by_bid["ccb_engineering_leadership"]["terms"]]
    assert len(eng_texts) >= 3
    assert all("model-risk" not in txt and "model risk" not in txt and "governance" not in txt for txt in eng_texts)

    # LLMOps & Reliability keeps its reliability term and has zero 'exit enforcement' jargon
    llmops_texts = [t["text"].lower() for t in by_bid["ccb_llmops_reliability"]["terms"]]
    assert any("reliability" in txt for txt in llmops_texts)
    assert all("exit enforcement" not in txt and "exit control" not in txt for txt in llmops_texts)

    # Partner profile does NOT overwrite resume_display_label
    partner_profile_doc = {"competencies": [dict(raw_partner_cat)]}
    align_competency_category_display_labels(partner_profile_doc, target_role_profile="ai_partnerships_gtm")
    assert partner_profile_doc["competencies"][0].get("resume_display_label") is None

    # Judge packet sanitization renders the commercial header on non-partner profiles, keeping only the
    # facets the category backs: its terms say "commercial" but nothing backs a business-impact claim.
    sanitized = _sanitize_categories_for_judge_packet(
        [dict(raw_partner_cat)],
        allowed_fact_packet={"allowed_fact_ids": sorted(allowed_facts)},
        target_role_profile="insurance_agentic_ai",
    )
    assert sanitized[0]["category_label"] == "Commercial AI Delivery"
    assert "Commercial AI Delivery:" in _competencies_display_text(sanitized)
    assert "Business Impact" not in _competencies_display_text(sanitized)

    # X2 approved labels and 8/8 allocation parity preserved
    ok_lbl, err_lbl = check_competencies_approved_category_labels(merged["competencies"])
    assert ok_lbl is True, err_lbl
    rec = reconcile_competencies_allocation_claim_units(
        merged,
        selected_plan={"allocation_assignments": alloc_8, "facts": []},
        allowed_fact_ids=allowed_facts,
    )
    assert rec["pass"] is True
    assert rec["matched_claim_unit_count"] == 8

    # PA & Repair prompts enforce non-partner label, zero EngLead governance overlap, and zero exit-enforcement jargon
    pa_src = Path(competencies_pa.__file__).read_text(encoding="utf-8")
    assert "Commercial AI Delivery & Business Impact" in pa_src
    assert "exit enforcement" in pa_src
    repair_src = Path(ExecutiveVoiceRepairAgent.__file__).read_text(encoding="utf-8")
    assert "Commercial AI Delivery & Business Impact" in repair_src
    assert "exit enforcement" in repair_src


def test_wave12_competencies_engineering_leadership_selector_non_partner_and_repair_sanitization() -> None:
    """Wave 12 regression guard:
    1. ccb_engineering_leadership with 3/3 valid allowed_fact_ids + out-of-slice graph_skill_node_ids
       stays on Path 0 (>= 0.72, zero path: 10000 fallback) and bundles/overrides never emit
       consulting-pursuit anchors.
    2. Non-partner ccb_partner_applied_ai_architecture and ccb_platform_productization never emit
       'executive buyers' or 'demoable platform/AI accelerators' phrasing.
    3. Post-judge repair competencies sanitize out-of-slice graph_skill_node_ids / skill_* source_fact_ids
       and forbidden InsurTech/EY roots cleanly so X2 proof & partner-root gates pass.
    """
    from apps_rg.runtime.reasoning.competencies_graph_pool import (
        _BUNDLE_REPLENISH_TERMS,
        competencies_candidate_support_score,
        is_forbidden_partner_root_id,
        sanitize_competency_category_graph_skill_ids,
        sanitize_repaired_competencies_categories,
    )
    from apps_rg.runtime.sections import competencies_pa
    from apps_rg.runtime.sections.competency_capability_evidence import (
        VISIBLE_GRAPH_SURFACE_TERM_OVERRIDES,
        _NON_PARTNER_APPLIED_AI_TERMS,
    )
    from apps_rg.runtime.validators.competencies_x2 import term_supports_resume_or_graph

    allowed_facts = {
        "fact_governance_005",
        "fact_consulting_001",
        "reb_unify_regulated_enterprise_ai_governance",
        "reb_insurtech_regulated_aws_control_implementation",
    }
    allowed_skills = {
        "skill_hitl_escalation_architecture",
        "skill_risk_three_lines_of_defense",
        "skill_partner_solution_architecture",
    }

    # 1a. Path 0 ccb_engineering_leadership with 3/3 valid allowed_fact_ids + out-of-slice skills stays >= 0.72
    raw_eng_lead = {
        "category_label": "Engineering Leadership & Operating Model",
        "competency_bundle_id": "ccb_engineering_leadership",
        "graph_skill_node_ids": [
            "skill_svp_it_strategy_innovation",
            "skill_commercial_board_level_stakeholder_alignment",
        ],
        "source_fact_ids": [
            "reb_unify_regulated_enterprise_ai_governance",
            "fact_consulting_001",
            "reb_insurtech_regulated_aws_control_implementation",
        ],
        "terms": [
            {
                "text": "Executive organization scaling for AI delivery",
                "source_fact_id": "reb_unify_regulated_enterprise_ai_governance",
                "source_fact_ids": ["reb_unify_regulated_enterprise_ai_governance"],
            },
            {
                "text": "Cross-functional solution delivery operating cadences",
                "source_fact_id": "fact_consulting_001",
                "source_fact_ids": ["fact_consulting_001"],
            },
            {
                "text": "Regulated cloud transformation and platform engineering",
                "source_fact_id": "reb_insurtech_regulated_aws_control_implementation",
                "source_fact_ids": ["reb_insurtech_regulated_aws_control_implementation"],
            },
        ],
    }
    sanitize_competency_category_graph_skill_ids(
        raw_eng_lead,
        allowed_skill_ids=allowed_skills,
        allowed_fact_ids=allowed_facts,
    )
    score_eng = competencies_candidate_support_score(
        raw_eng_lead,
        allowed_fact_ids=allowed_facts,
        allowed_skill_ids=allowed_skills,
        resume_support_blob_lower="",
    )
    assert score_eng >= 0.72, f"Expected >= 0.72 for 3/3 valid allowed_fact_ids, got {score_eng}"
    assert raw_eng_lead["graph_skill_node_ids"], "Bundle skill lineage preserved for X2 non-empty gate"

    # Hallucinated/invalid source_fact_ids still fail (< 0.72)
    bad_eng_lead = {
        "category_label": "Engineering Leadership & Operating Model",
        "competency_bundle_id": "ccb_engineering_leadership",
        "graph_skill_node_ids": ["skill_svp_it_strategy_innovation"],
        "source_fact_ids": ["fact_not_in_slice_999"],
        "terms": [
            {"text": "Fake claim one", "source_fact_ids": ["fact_not_in_slice_999"]},
            {"text": "Fake claim two", "source_fact_ids": ["fact_not_in_slice_999"]},
            {"text": "Fake claim three", "source_fact_ids": ["fact_not_in_slice_999"]},
        ],
    }
    assert competencies_candidate_support_score(
        bad_eng_lead,
        allowed_fact_ids=allowed_facts,
        allowed_skill_ids=allowed_skills,
        resume_support_blob_lower="",
    ) < 0.72

    # 1b & 2. Bundles, overrides, replenish lists, and PA prompt have zero consulting-pursuit / vendor-buyer phrasing
    bundles_path = (
        Path(competencies_pa.__file__).resolve().parents[2]
        / "fact_inventory"
        / "competency_capability_bundles.json"
    )
    bundles_doc = json.loads(bundles_path.read_text(encoding="utf-8"))
    bundles_by_id = {
        row["competency_bundle_id"]: row
        for row in (bundles_doc.get("bundles") or bundles_doc.get("competency_bundles") or [])
        if isinstance(row, dict)
    }
    eng_anchors = " | ".join(bundles_by_id["ccb_engineering_leadership"]["vocabulary_anchors"]).lower()
    assert "technical discovery operating cadences" not in eng_anchors
    assert "enterprise pursuit operating model" not in eng_anchors
    assert "enterprise ai platform engineering" in eng_anchors

    prod_anchors = " | ".join(bundles_by_id["ccb_platform_productization"]["vocabulary_anchors"]).lower()
    assert "executive buyers" not in prod_anchors
    assert "demoable" not in prod_anchors

    non_partner_blob = " | ".join(_NON_PARTNER_APPLIED_AI_TERMS).lower()
    assert "executive buyers" not in non_partner_blob
    assert "demoable" not in non_partner_blob
    assert "enterprise ai commercialization and margin expansion" in non_partner_blob

    for bid in ("ccb_platform_productization", "ccb_engineering_leadership"):
        ov_blob = " | ".join(VISIBLE_GRAPH_SURFACE_TERM_OVERRIDES[bid]).lower()
        assert "executive buyers" not in ov_blob
        assert "demoable" not in ov_blob
        assert "enterprise pursuit" not in ov_blob

    replenish_blob = " | ".join(
        list(_BUNDLE_REPLENISH_TERMS["ccb_engineering_leadership"])
        + list(_BUNDLE_REPLENISH_TERMS["ccb_partner_applied_ai_architecture"])
    ).lower()
    assert "executive buyers" not in replenish_blob
    assert "demoable" not in replenish_blob
    assert "enterprise pursuit" not in replenish_blob

    pa_src = Path(competencies_pa.__file__).read_text(encoding="utf-8")
    assert "Enterprise AI commercialization and margin expansion" in pa_src
    assert "executive buyers" in pa_src and "NEVER emit" in pa_src

    # 3. Post-judge ExecutiveVoiceRepairAgent sanitization removes out-of-slice skill_* source_fact_ids & forbidden InsurTech roots
    prior_cats = [
        {
            "category_label": "Engineering & Delivery Leadership",
            "competency_bundle_id": "ccb_engineering_leadership",
            "graph_skill_node_ids": ["skill_svp_it_strategy_innovation"],
            "source_fact_ids": ["reb_unify_regulated_enterprise_ai_governance"],
            "terms": [
                {
                    "text": "Enterprise AI platform engineering and delivery leadership",
                    "source_fact_id": "reb_unify_regulated_enterprise_ai_governance",
                    "source_fact_ids": ["reb_unify_regulated_enterprise_ai_governance"],
                }
            ],
        },
        {
            "category_label": "Cloud & Partner Ecosystems",
            "competency_bundle_id": "ccb_partner_applied_ai_architecture",
            "resume_display_label": "Applied AI Reference Architecture & Enablement",
            "graph_skill_node_ids": ["skill_partner_solution_architecture"],
            "source_fact_ids": ["fact_governance_005", "reb_unify_regulated_enterprise_ai_governance"],
            "terms": [
                {
                    "text": "Reusable enterprise AI solution accelerators",
                    "source_fact_id": "fact_governance_005",
                    "source_fact_ids": ["fact_governance_005"],
                }
            ],
        },
    ]
    repaired_dirty = [
        {
            "category_label": "Engineering & Delivery Leadership",
            "competency_bundle_id": "ccb_engineering_leadership",
            "graph_skill_node_ids": [
                "skill_sr_cloud_data_platform_engineering",
                "skill_approval_gated_workflow_design",
            ],
            "source_fact_ids": [
                "skill_sr_cloud_data_platform_engineering",
                "skill_reusable_agentic_platform_architecture",
            ],
            "terms": [
                {
                    "text": "Cloud-native platform engineering delivery leadership",
                    "source_fact_id": "skill_sr_cloud_data_platform_engineering",
                    "source_fact_ids": [
                        "skill_sr_cloud_data_platform_engineering",
                        "skill_approval_gated_workflow_design",
                    ],
                    "source_skill_ids": ["skill_sr_cloud_data_platform_engineering"],
                }
            ],
        },
        {
            "category_label": "Cloud & Partner Ecosystems",
            "competency_bundle_id": "ccb_partner_applied_ai_architecture",
            "resume_display_label": "Applied AI Reference Architecture & Enablement",
            "graph_skill_node_ids": [
                "skill_partner_solution_architecture",
                "skill_reusable_agentic_platform_architecture",
            ],
            "source_fact_ids": [
                "reb_insurtech_regulated_aws_control_implementation",
                "skill_reusable_agentic_platform_architecture",
            ],
            "terms": [
                {
                    "text": "Reusable enterprise AI solution accelerators",
                    "source_fact_id": "reb_insurtech_regulated_aws_control_implementation",
                    "source_fact_ids": ["reb_insurtech_regulated_aws_control_implementation"],
                    "source_skill_ids": [
                        "skill_partner_solution_architecture",
                        "skill_reusable_agentic_platform_architecture",
                    ],
                }
            ],
        },
    ]
    sanitized_repaired = sanitize_repaired_competencies_categories(
        repaired_dirty,
        prior_categories=prior_cats,
        allowed_fact_ids=allowed_facts,
        allowed_skill_ids=allowed_skills,
        forbidden_partner_fact_ids={"reb_insurtech_regulated_aws_control_implementation"},
    )
    eng_clean, partner_clean = sanitized_repaired[0], sanitized_repaired[1]
    for cat_clean in sanitized_repaired:
        assert all(fid in allowed_facts for fid in cat_clean["source_fact_ids"])
        for t in cat_clean["terms"]:
            assert t["source_fact_id"] in allowed_facts
            assert all(fid in allowed_facts for fid in t["source_fact_ids"])
            assert term_supports_resume_or_graph(
                t,
                allowed_fact_ids=allowed_facts,
                allowed_skill_ids=allowed_skills,
                resume_support_blob_lower="",
            )
    assert all(not is_forbidden_partner_root_id(fid) for fid in partner_clean["source_fact_ids"])
    assert all(
        not is_forbidden_partner_root_id(fid)
        for t in partner_clean["terms"]
        for fid in t["source_fact_ids"]
    )
    assert partner_clean["graph_skill_node_ids"] == ["skill_partner_solution_architecture"]
    assert partner_clean["terms"][0]["source_skill_ids"] == ["skill_partner_solution_architecture"]
    assert eng_clean["terms"][0].get("source_skill_ids") is None
    assert eng_clean["terms"][0]["support_class"] == "FACT_ONLY"


def test_wave13_competencies_x2_vs_judge_v3_catch22_closer() -> None:
    """Wave 13 regression guard:
    1. Path 0 anchors/prompts remove unverified 'lakehouse' and low-level RAG indexing jargon,
       strip narrative episode 'engagement' suffix, and X2 blocks ungrounded 'lakehouse' +
       briefing-leaked 'field adoption' when absent from C0 proof.
    2. x2_required_capability_families_covered recognizes executive knowledge/grounding terms
       and bundle identity for retrieval_context with role-neutral failure messaging.
    3. Post-judge repair prompt enforces <=3x repetition + 8/8 bundle/allocation preservation,
       and transient provider-blocked judges are partitioned separately so ExecutiveVoiceRepairAgent
       is never wasted on a timeout-only judge failure.
    """
    from apps_rg.runtime.contracts.prompt_validator_vocab_ssot import (
        sanitize_allocated_skill_concept_hint,
    )
    import copy
    from apps_rg.runtime.sections import ExecutiveVoiceRepairAgent, competencies_pa
    from apps_rg.runtime.sections.competencies_lane_execution import (
        _is_transient_provider_blocked_judge,
        _partition_competencies_judge_failures,
    )
    from apps_rg.runtime.sections.competency_capability_evidence import (
        VISIBLE_GRAPH_SURFACE_TERM_OVERRIDES,
    )
    from apps_rg.runtime.validators.competencies_quality_x2 import (
        check_required_capability_families_covered,
    )
    from apps_rg.runtime.validators.competencies_x2 import run_competencies_x2_gates

    # 1a. Concept hint strips narrative episode suffix 'engagement'
    hint = sanitize_allocated_skill_concept_hint("skill_insurance_regulator_cloud_adoption_engagement")
    assert "engagement" not in hint.split()
    assert "cloud" in hint and "adoption" in hint

    # 1b. Bundles, overrides, and prompt templates eliminate lakehouse & low-level indexing anchors
    bundles_path = (
        Path(competencies_pa.__file__).resolve().parents[2]
        / "fact_inventory"
        / "competency_capability_bundles.json"
    )
    bundles_doc = json.loads(bundles_path.read_text(encoding="utf-8"))
    bundles_by_id = {
        row["competency_bundle_id"]: row
        for row in (bundles_doc.get("bundles") or [])
        if isinstance(row, dict)
    }
    ret_anchors = " | ".join(bundles_by_id["ccb_retrieval_context_engineering"]["vocabulary_anchors"]).lower()
    assert "enterprise knowledge graph and ai grounding" in ret_anchors
    assert "hybrid semantic and lexical" not in ret_anchors
    dist_anchors = " | ".join(bundles_by_id["ccb_distributed_systems_engineering"]["vocabulary_anchors"]).lower()
    assert "lakehouse" not in dist_anchors

    assert "lakehouse" not in " | ".join(VISIBLE_GRAPH_SURFACE_TERM_OVERRIDES["ccb_distributed_systems_engineering"]).lower()
    assert "hybrid semantic and lexical" not in " | ".join(VISIBLE_GRAPH_SURFACE_TERM_OVERRIDES["ccb_retrieval_context_engineering"]).lower()

    tmpl_dir = Path(competencies_pa.__file__).resolve().parents[2] / "prompt_assembly" / "templates"
    for fname in ("competency_selector_v2.yaml", "competency_selector_v2.pa_slots.yaml"):
        txt = (tmpl_dir / fname).read_text(encoding="utf-8").lower()
        assert "lakehouse" in txt and "field adoption" in txt and "engagement" in txt

    pa_src = Path(competencies_pa.__file__).read_text(encoding="utf-8")
    assert "Enterprise knowledge graph and AI grounding" in pa_src
    assert "field adoption" in pa_src

    # 1c. Deterministic X2 catches ungrounded 'lakehouse' and briefing-leaked 'field adoption'
    sample_cats = [
        {
            "category_label": "Data & Analytics Modernization",
            "source_fact_ids": ["exp_early_career_001"],
            "terms": [
                {
                    "text": "Cloud-native lakehouse and microservices integration patterns",
                    "source_fact_id": "exp_early_career_001",
                    "source_fact_ids": ["exp_early_career_001"],
                },
                {
                    "text": "Scalable platform enablement and field adoption",
                    "source_fact_id": "exp_early_career_001",
                    "source_fact_ids": ["exp_early_career_001"],
                },
                {
                    "text": "High-performance stochastic capital compute modeling",
                    "source_fact_id": "exp_early_career_001",
                    "source_fact_ids": ["exp_early_career_001"],
                },
            ],
        }
    ]
    gates_ungrounded = {
        g.gate_id: g
        for g in run_competencies_x2_gates(
            competencies=sample_cats,
            parsed_output={"categories": sample_cats, "selected_fact_plan": {}, "claim_ledger": [], "jd_alignment": {"targeting_only": True, "jd_used_as_proof": False, "briefing_used_as_proof": False, "companion_context_used_as_proof": False}},
            claim_ledger=[],
            jd_text="VP Head of AI",
            briefing_text="Accelerate field adoption across insurance agents.",
            bullet_texts_lower=[],
            resume_support_blob="Stochastic capital modeling and AWS microservices.",
            c0_proof_blob="Stochastic capital modeling and AWS microservices.",
            allowed_fact_ids={"exp_early_career_001"},
            runtime_generation_status="REAL_LLM",
        )
    }
    assert gates_ungrounded["x2_no_unsupported_tools_frameworks_models"].pass_ is False
    assert "lakehouse" in str(gates_ungrounded["x2_no_unsupported_tools_frameworks_models"].observed_value)
    assert gates_ungrounded["x2_no_briefing_only_skills"].pass_ is False
    assert "field adoption" in str(gates_ungrounded["x2_no_briefing_only_skills"].observed_value)

    # Positive witness: when 'lakehouse' IS in C0 proof and 'field adoption' is absent from terms, both pass
    grounded_cats = copy.deepcopy(sample_cats)
    grounded_cats[0]["terms"][1]["text"] = "Scalable AI platform enablement and adoption"
    gates_grounded = {
        g.gate_id: g
        for g in run_competencies_x2_gates(
            competencies=grounded_cats,
            parsed_output={"categories": grounded_cats, "selected_fact_plan": {}, "claim_ledger": [], "jd_alignment": {"targeting_only": True, "jd_used_as_proof": False, "briefing_used_as_proof": False, "companion_context_used_as_proof": False}},
            claim_ledger=[],
            jd_text="VP Head of AI",
            briefing_text="Accelerate field adoption across insurance agents.",
            bullet_texts_lower=[],
            resume_support_blob="Built cloud-native lakehouse and AWS microservices.",
            c0_proof_blob="Built cloud-native lakehouse and AWS microservices.",
            allowed_fact_ids={"exp_early_career_001"},
            runtime_generation_status="REAL_LLM",
        )
    }
    assert gates_grounded["x2_no_unsupported_tools_frameworks_models"].pass_ is True
    assert gates_grounded["x2_no_briefing_only_skills"].pass_ is True

    # 2. x2_required_capability_families_covered recognizes executive knowledge/grounding language + role-neutral error
    exec_cats = [
        {"category_label": "AI Platform Leadership", "terms": [{"text": "Multi-agent orchestration control planes"}]},
        {"category_label": "Governance, Risk & Compliance", "terms": [{"text": "Model risk governance and policy gates"}]},
        {"category_label": "Technology Strategy & Innovation", "terms": [{"text": "Enterprise knowledge graph and AI grounding"}]},
        {"category_label": "LLMOps & Reliability", "terms": [{"text": "Automated evaluation and production observability"}]},
        {"category_label": "Data & Analytics Modernization", "terms": [{"text": "Distributed cloud microservices architecture"}]},
        {"category_label": "Commercial & Operating Impact", "terms": [{"text": "Enterprise AI commercialization and roadmap"}]},
        {"category_label": "Cloud & Partner Ecosystems", "terms": [{"text": "Reusable enterprise AI solution accelerators"}]},
        {"category_label": "Engineering & Delivery Leadership", "terms": [{"text": "Executive engineering organization leadership"}]},
    ]
    fam_res = check_required_capability_families_covered(exec_cats, min_families=8)
    assert fam_res.passed is True, fam_res.failure_reason
    assert "retrieval_context" in fam_res.observed_value

    thin_res = check_required_capability_families_covered(exec_cats[:2], min_families=8)
    assert thin_res.passed is False
    assert "SVP Engineering" not in (thin_res.failure_reason or "")

    # 3. Transient provider-timeout guard & repair prompt rules
    timeout_panel = [
        {"provider_key": "openai_chatgpt", "pass": True, "score": 1.0, "decisive_failure": False, "provider_blocked": False, "evaluator_mode": "MODEL_BACKED"},
        {"provider_key": "gemini_pro", "pass": False, "score": None, "decisive_failure": False, "provider_blocked": True, "evaluator_mode": "BLOCKED_PROVIDER_UNAVAILABLE"},
    ]
    assert _is_transient_provider_blocked_judge(timeout_panel[1]) is True
    assert _is_transient_provider_blocked_judge(timeout_panel[0]) is False
    blocked_k, content_k = _partition_competencies_judge_failures(timeout_panel)
    assert blocked_k == ["gemini_pro"]
    assert content_k == []

    content_fail_panel = [
        {"provider_key": "openai_chatgpt", "pass": False, "score": 0.4, "decisive_failure": True, "provider_blocked": False, "evaluator_mode": "MODEL_BACKED"},
        {"provider_key": "gemini_pro", "pass": False, "score": 0.0, "decisive_failure": True, "provider_blocked": False, "evaluator_mode": "MODEL_BACKED"},
    ]
    blocked_k2, content_k2 = _partition_competencies_judge_failures(content_fail_panel)
    assert blocked_k2 == []
    assert content_k2 == ["openai_chatgpt", "gemini_pro"]

    repair_prompt = ExecutiveVoiceRepairAgent._build_competencies_repair_prompt(
        exec_cats,
        {"findings": ["test"], "remediation_suggestions": []},
        [],
        {"target_title": "VP, Head of Artificial Intelligence", "target_company": "Enterprise"},
    )
    assert "<= 3 occurrences" in repair_prompt
    assert "ALLOCATED UNITS: Keep EVERY existing allocation_claim_unit_id" in repair_prompt
    assert "lakehouse" in repair_prompt and "field adoption" in repair_prompt


def test_wave14_semantic_display_labels_indexing_ban_and_720s_patch_timeout(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Wave 14 regression guard:
    1. align_competency_category_display_labels() and _sanitize_categories_for_judge_packet()
       stamp coherent semantic resume_display_labels on ccb_retrieval_context_engineering
       ('Enterprise Knowledge & AI Grounding') and ccb_distributed_systems_engineering
       ('Cloud Architecture & Regulated Infrastructure') while preserving taxonomy-approved
       category_label for X2 gates and syncing category/resume_display_text for judges.
    2. Prompts, templates, bundles, overrides, and replenish pools ban low-level 'indexing' /
       'search indexing' phrasing inside ccb_retrieval_context_engineering.
    3. patch_run default lane timeout is 720s (and patch_run_timeout_seconds is 1200s) with
       both provider_profiles.yaml copies byte-identical.
    """
    from apps_rg.runtime.judges.competencies_x1d import (
        _competencies_display_text,
        _sanitize_categories_for_judge_packet,
    )
    from apps_rg.runtime.orchestration.patch_run import (
        DEFAULT_PATCH_LANE_TIMEOUT_SECONDS,
        DEFAULT_PATCH_RUN_TIMEOUT_SECONDS,
        resolve_patch_lane_timeout_s,
        resolve_patch_run_timeout_s,
    )
    from apps_rg.runtime.providers.wallclock_http_guard import WHOLE_RUN_DEADLINE_ENV
    from apps_rg.runtime.reasoning.competencies_graph_pool import (
        _BUNDLE_REPLENISH_TERMS,
        align_competency_category_display_labels,
    )
    from apps_rg.runtime.sections import ExecutiveVoiceRepairAgent, competencies_pa
    from apps_rg.runtime.sections.competencies_rigor import (
        check_competencies_approved_category_labels,
    )
    from apps_rg.runtime.sections.competency_capability_evidence import (
        VISIBLE_GRAPH_SURFACE_TERM_OVERRIDES,
    )

    sample_cats = [
        {
            "category_id": "tech_strategy_innovation",
            "category_label": "Technology Strategy & Innovation",
            "category": "Technology Strategy & Innovation",
            "competency_bundle_id": "ccb_retrieval_context_engineering",
            "source_fact_ids": ["reb_unify_regulated_enterprise_ai_governance"],
            "terms": [
                {"text": "Enterprise knowledge graph and AI grounding", "source_fact_ids": ["reb_unify_regulated_enterprise_ai_governance"]},
                {"text": "Context-aware enterprise knowledge architecture", "source_fact_ids": ["reb_unify_regulated_enterprise_ai_governance"]},
                {"text": "Evidence-grounded AI decision workflows", "source_fact_ids": ["reb_unify_regulated_enterprise_ai_governance"]},
            ],
        },
        {
            "category_id": "data_analytics_modernization",
            "category_label": "Data & Analytics Modernization",
            "category": "Data & Analytics Modernization",
            "competency_bundle_id": "ccb_distributed_systems_engineering",
            "source_fact_ids": ["exp_insurtech_001", "exp_early_career_001"],
            "terms": [
                {"text": "Regulated cloud adoption and compliance readiness", "source_fact_ids": ["exp_insurtech_001"]},
                {"text": "SOC 2 AWS security controls", "source_fact_ids": ["exp_insurtech_001"]},
                {"text": "Stochastic capital modeling and compute frameworks", "source_fact_ids": ["exp_early_career_001"]},
            ],
        },
    ]
    parsed = {"categories": [dict(c) for c in sample_cats], "competencies": [dict(c) for c in sample_cats]}
    align_competency_category_display_labels(parsed, target_role_profile="insurance_agentic_ai")

    by_bid = {c["competency_bundle_id"]: c for c in parsed["competencies"]}
    # Headers keep only the facets the category's own terms back (no analytics or streaming term here).
    assert by_bid["ccb_retrieval_context_engineering"]["category_label"] == "Technology Strategy & Innovation"
    assert by_bid["ccb_retrieval_context_engineering"]["resume_display_label"] == "Enterprise AI & Knowledge Systems"
    assert by_bid["ccb_distributed_systems_engineering"]["category_label"] == "Data & Analytics Modernization"
    assert by_bid["ccb_distributed_systems_engineering"]["resume_display_label"] == "Cloud Architecture & High-Performance Compute"

    # Taxonomy-approved category_label still passes X2 gate untouched
    ok_lbl, err_lbl = check_competencies_approved_category_labels(parsed["competencies"])
    assert ok_lbl is True, err_lbl

    # Judge packet renders semantic display labels across category_label, resume_display_label, category, and display text
    sanitized = _sanitize_categories_for_judge_packet(
        sample_cats,
        allowed_fact_packet={"allowed_fact_ids": ["reb_unify_regulated_enterprise_ai_governance", "exp_insurtech_001", "exp_early_career_001"]},
        target_role_profile="insurance_agentic_ai",
    )
    san_by_bid = {c["competency_bundle_id"]: c for c in sanitized}
    assert san_by_bid["ccb_retrieval_context_engineering"]["resume_display_label"] == "Enterprise AI & Knowledge Systems"
    assert san_by_bid["ccb_retrieval_context_engineering"]["category_label"] == "Enterprise AI & Knowledge Systems"
    assert san_by_bid["ccb_retrieval_context_engineering"]["category"] == "Enterprise AI & Knowledge Systems"
    assert san_by_bid["ccb_retrieval_context_engineering"]["taxonomy_category_label"] == "Technology Strategy & Innovation"

    assert san_by_bid["ccb_distributed_systems_engineering"]["resume_display_label"] == "Cloud Architecture & High-Performance Compute"
    assert san_by_bid["ccb_distributed_systems_engineering"]["category_label"] == "Cloud Architecture & High-Performance Compute"
    assert san_by_bid["ccb_distributed_systems_engineering"]["category"] == "Cloud Architecture & High-Performance Compute"
    assert san_by_bid["ccb_distributed_systems_engineering"]["taxonomy_category_label"] == "Data & Analytics Modernization"

    disp = _competencies_display_text(sanitized)
    assert "Enterprise AI & Knowledge Systems:" in disp
    assert "Cloud Architecture & High-Performance Compute:" in disp
    assert "Analytics & Knowledge" not in disp and "Streaming" not in disp
    assert "Technology Strategy & Innovation:" not in disp
    assert "Data & Analytics Modernization:" not in disp

    # Zero 'indexing' jargon in ccb_retrieval_context_engineering replenish pool, overrides, or bundles
    ret_replenish = " | ".join(_BUNDLE_REPLENISH_TERMS["ccb_retrieval_context_engineering"]).lower()
    assert "indexing" not in ret_replenish
    assert "enterprise knowledge graph and ai grounding" in ret_replenish
    assert "predictive ml and credit risk adjudication" in ret_replenish
    assert "evidence-grounded ai decision support workflows" in ret_replenish

    ret_overrides = " | ".join(VISIBLE_GRAPH_SURFACE_TERM_OVERRIDES["ccb_retrieval_context_engineering"]).lower()
    assert "indexing" not in ret_overrides

    tmpl_dir = Path(competencies_pa.__file__).resolve().parents[2] / "prompt_assembly" / "templates"
    for fname in ("competency_selector_v2.yaml", "competency_selector_v2.pa_slots.yaml"):
        txt = (tmpl_dir / fname).read_text(encoding="utf-8").lower()
        assert "search indexing" in txt

    pa_src = Path(competencies_pa.__file__).read_text(encoding="utf-8")
    assert "Enterprise AI, Analytics & Knowledge Systems" in pa_src
    assert "Cloud Architecture, Streaming & High-Performance Compute" in pa_src
    assert "Credit adjudication and default risk analytics" in pa_src

    repair_prompt = ExecutiveVoiceRepairAgent._build_competencies_repair_prompt(
        parsed["competencies"],
        {"findings": ["test"], "remediation_suggestions": []},
        [],
        {"target_title": "VP, Head of Artificial Intelligence", "target_company": "Enterprise"},
    )
    assert "Enterprise AI, Analytics & Knowledge Systems" in repair_prompt
    assert "Cloud Architecture, Streaming & High-Performance Compute" in repair_prompt
    assert "search indexing" in repair_prompt

    # Mirrored provider_profiles.yaml byte-identical & 720s patch_run solo lane timeout
    root_cfg_path = REPO_ROOT / "config" / "provider_profiles.yaml"
    app_cfg_path = REPO_ROOT / "resume_graph_engine" / "src" / "apps_rg" / "config" / "provider_profiles.yaml"
    assert root_cfg_path.read_bytes() == app_cfg_path.read_bytes()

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


def test_wave15_executive_competency_taxonomy_rebalance() -> None:
    """Wave 15 regression guard:
    1. Non-partner executive AI leadership profiles rebalance all 8 resume_display_label headers
       so only 1-2 focus on agentic platforms/governance while covering MLOps, ML/Data Science &
       Knowledge Systems, Commercial AI Delivery & P&L Impact, Distributed Cloud & HPC, Executive
       AI & Engineering Leadership, and Actuarial, Quantitative & Risk Analytics.
    2. Opaque internal jargon ('LLM judge rubric', 'relationship grounding for knowledge synthesis',
       'blueprint accelerators', 'reference blueprints', 'Runtime Control Gates') is banned across
       templates, PA/repair prompts, replenish pools, and filtered out during merge preservation.
    3. Taxonomy-approved category_label, x2_required_capability_families_covered (8/8), and 8/8
       allocation claim-unit parity stay 100% green, while ai_partnerships_gtm stays untouched.
    """
    from apps_rg.runtime.judges.competencies_x1d import (
        _competencies_display_text,
        _sanitize_categories_for_judge_packet,
    )
    from apps_rg.runtime.reasoning.competencies_graph_pool import (
        _BUNDLE_REPLENISH_TERMS,
        align_competency_category_display_labels,
        has_forbidden_competency_jargon,
        preserve_allocated_competency_terms_in_merged,
    )
    from apps_rg.runtime.sections import ExecutiveVoiceRepairAgent, competencies_pa
    from apps_rg.runtime.c0.competencies_graph_authority import (
        reconcile_competencies_allocation_claim_units,
    )
    from apps_rg.runtime.sections.competencies_rigor import (
        check_competencies_approved_category_labels,
    )
    from apps_rg.runtime.validators.competencies_quality_x2 import (
        check_required_capability_families_covered,
    )

    expected_labels = {
        "ccb_agentic_platforms": "Governed Agentic AI Platform Architecture",
        # Only facets the category's own skills back: no model-risk skill in governance, and no
        # streaming or HPC wording in the cloud skills (the HPC claim rides on a capital skill).
        "ccb_runtime_governance": "AI Governance & Compliance",
        "ccb_llmops_reliability": "AI Evaluation, Observability & Production Reliability",
        "ccb_retrieval_context_engineering": "Enterprise AI, Analytics & Knowledge Systems",
        "ccb_partner_applied_ai_architecture": "Commercial AI Delivery & Business Impact",
        "ccb_distributed_systems_engineering": "Cloud Architecture",
        "ccb_engineering_leadership": "Executive AI & Engineering Leadership",
        "ccb_platform_productization": "Actuarial, Quantitative & Risk Analytics",
    }

    allowed_facts = {
        "exp_early_career_001",
        "exp_insurtech_001",
        "fact_consulting_001",
        "fact_engineering_platform_001",
        "fact_engineering_platform_003",
        "fact_engineering_platform_004",
        "fact_engineering_platform_006",
        "fact_exec_001",
        "fact_governance_005",
        "fact_quant_act_002",
        "fact_quant_hpc_001",
        "fact_slalom_009",
        "fact_slalom_010",
        "fact_solutions_001",
        "fact_solutions_002",
        "reb_slalom_governed_runtime_scaling",
        "reb_unify_regulated_enterprise_ai_governance",
        "skill_confidence_based_escalation",
        "skill_credit_adjudication_default_risk",
        "skill_graph_aware_relationship_grounding",
        "skill_llm_judge_packet_design",
    }
    alloc_8 = [
        {"section_id": "competencies", "claim_unit_id": "competencies:skill:01", "skill_id": "skill_risk_greek_stress_testing", "fact_id": "fact_quant_hpc_001"},
        {"section_id": "competencies", "claim_unit_id": "competencies:skill:02", "skill_id": "skill_insurance_regulator_cloud_adoption_engagement", "fact_id": "exp_insurtech_001"},
        {"section_id": "competencies", "claim_unit_id": "competencies:skill:03", "skill_id": "skill_hitl_escalation_architecture", "fact_id": "fact_governance_005"},
        {"section_id": "competencies", "claim_unit_id": "competencies:skill:04", "skill_id": "skill_insurance_liabilities_embedded_options", "fact_id": "fact_quant_act_002"},
        {"section_id": "competencies", "claim_unit_id": "competencies:skill:05", "skill_id": "skill_capital_regulatory_capital", "fact_id": "exp_early_career_001"},
        {"section_id": "competencies", "claim_unit_id": "competencies:skill:06", "skill_id": "skill_sr_insurtech_regulated_insurer_controls", "fact_id": "exp_insurtech_001"},
        {"section_id": "competencies", "claim_unit_id": "competencies:skill:07", "skill_id": "skill_capital_pricing_actuarial", "fact_id": "exp_early_career_001"},
        {"section_id": "competencies", "claim_unit_id": "competencies:skill:08", "skill_id": "skill_risk_three_lines_of_defense", "fact_id": "fact_consulting_001"},
    ]

    raw_categories = [
        {
            "category_id": "ai_platform_leadership",
            "category_label": "AI Platform Leadership",
            "competency_bundle_id": "ccb_agentic_platforms",
            "capability_family": "agentic_platforms",
            "source_fact_ids": ["fact_engineering_platform_001"],
            "terms": [
                {"text": "Multi-agent orchestration control plane architecture", "source_fact_id": "fact_engineering_platform_001", "source_fact_ids": ["fact_engineering_platform_001"]},
                {"text": "Policy-bound autonomous workflow routing systems", "source_fact_id": "skill_confidence_based_escalation", "source_fact_ids": ["skill_confidence_based_escalation"]},
                {"text": "Bounded execution frameworks for intelligent agents", "source_fact_id": "fact_engineering_platform_001", "source_fact_ids": ["fact_engineering_platform_001"]},
            ],
        },
        {
            "category_id": "governance_risk_compliance",
            "category_label": "Governance, Risk & Compliance",
            "resume_display_label": "Model Risk Governance & AI Runtime Control Gates",
            "competency_bundle_id": "ccb_runtime_governance",
            "capability_family": "runtime_governance",
            "source_fact_ids": ["fact_governance_005", "fact_consulting_001"],
            "terms": [
                {"text": "Human-in-the-loop escalation architecture for AI decisions", "allocation_claim_unit_id": "competencies:skill:03", "source_skill_ids": ["skill_hitl_escalation_architecture"], "source_fact_id": "fact_governance_005", "source_fact_ids": ["fact_governance_005"]},
                {"text": "Three-lines-of-defense accountability and ERM operating structures", "allocation_claim_unit_id": "competencies:skill:08", "source_skill_ids": ["skill_risk_three_lines_of_defense"], "source_fact_id": "fact_consulting_001", "source_fact_ids": ["fact_consulting_001"]},
                {"text": "BCBS 239 risk-data aggregation and metadata", "source_fact_id": "reb_unify_regulated_enterprise_ai_governance", "source_fact_ids": ["reb_unify_regulated_enterprise_ai_governance"]},
            ],
        },
        {
            "category_id": "llmops_reliability",
            "category_label": "LLMOps & Reliability",
            "competency_bundle_id": "ccb_llmops_reliability",
            "capability_family": "llmops_reliability",
            "source_fact_ids": ["fact_engineering_platform_003", "skill_llm_judge_packet_design"],
            "terms": [
                {"text": "Automated LLM judge rubric quality assurance", "source_fact_id": "skill_llm_judge_packet_design", "source_fact_ids": ["skill_llm_judge_packet_design"]},
                {"text": "Audit-grade observability and production reliability lifecycles", "source_fact_id": "fact_engineering_platform_003", "source_fact_ids": ["fact_engineering_platform_003"]},
                {"text": "Confidence-calibrated human oversight workflows", "source_fact_id": "fact_slalom_010", "source_fact_ids": ["fact_slalom_010"]},
            ],
        },
        {
            "category_id": "tech_strategy_innovation",
            "category_label": "Technology Strategy & Innovation",
            "competency_bundle_id": "ccb_retrieval_context_engineering",
            "capability_family": "retrieval_context_engineering",
            "source_fact_ids": ["skill_graph_aware_relationship_grounding", "skill_credit_adjudication_default_risk"],
            "terms": [
                {"text": "Graph-aware relationship grounding for knowledge synthesis", "source_fact_id": "skill_graph_aware_relationship_grounding", "source_fact_ids": ["skill_graph_aware_relationship_grounding"]},
                {"text": "Predictive ML and credit risk adjudication", "source_fact_id": "skill_credit_adjudication_default_risk", "source_fact_ids": ["skill_credit_adjudication_default_risk"]},
                {"text": "Evidence-grounded AI decision support workflows", "source_fact_id": "fact_slalom_009", "source_fact_ids": ["fact_slalom_009"]},
            ],
        },
        {
            "category_id": "cloud_partner_ecosystems",
            "category_label": "Cloud & Partner Ecosystems",
            "competency_bundle_id": "ccb_partner_applied_ai_architecture",
            "capability_family": "partner_applied_ai_architecture",
            "source_fact_ids": ["fact_engineering_platform_006", "fact_solutions_001"],
            "terms": [
                {"text": "Reusable internal AI solution blueprint accelerators", "source_fact_id": "fact_engineering_platform_006", "source_fact_ids": ["fact_engineering_platform_006"]},
                {"text": "Production reference blueprints across business lines", "source_fact_id": "fact_solutions_001", "source_fact_ids": ["fact_solutions_001"]},
                {"text": "Enterprise AI portfolio adoption and delivery scale", "source_fact_id": "fact_engineering_platform_004", "source_fact_ids": ["fact_engineering_platform_004"]},
            ],
        },
        {
            "category_id": "data_analytics_modernization",
            "category_label": "Data & Analytics Modernization",
            "competency_bundle_id": "ccb_distributed_systems_engineering",
            "capability_family": "distributed_systems_engineering",
            "source_fact_ids": ["exp_insurtech_001", "exp_early_career_001"],
            "terms": [
                {"text": "Regulated cloud adoption and compliance readiness", "allocation_claim_unit_id": "competencies:skill:02", "source_skill_ids": ["skill_insurance_regulator_cloud_adoption_engagement"], "source_fact_id": "exp_insurtech_001", "source_fact_ids": ["exp_insurtech_001"]},
                {"text": "SOC 2 AWS security controls for insurers", "allocation_claim_unit_id": "competencies:skill:06", "source_skill_ids": ["skill_sr_insurtech_regulated_insurer_controls"], "source_fact_id": "exp_insurtech_001", "source_fact_ids": ["exp_insurtech_001"]},
                {"text": "High-performance stochastic capital compute", "allocation_claim_unit_id": "competencies:skill:05", "source_skill_ids": ["skill_capital_regulatory_capital"], "source_fact_id": "exp_early_career_001", "source_fact_ids": ["exp_early_career_001"]},
            ],
        },
        {
            "category_id": "engineering_delivery_leadership",
            "category_label": "Engineering & Delivery Leadership",
            "competency_bundle_id": "ccb_engineering_leadership",
            "capability_family": "engineering_leadership",
            "source_fact_ids": ["fact_exec_001", "fact_engineering_platform_006"],
            "terms": [
                {"text": "Scaling ML and AI engineering organizations", "source_fact_id": "fact_engineering_platform_006", "source_fact_ids": ["fact_engineering_platform_006"]},
                {"text": "C-suite AI strategy and stakeholder alignment", "source_fact_id": "fact_exec_001", "source_fact_ids": ["fact_exec_001"]},
                {"text": "Cross-functional enterprise technology modernization leadership", "source_fact_id": "fact_consulting_001", "source_fact_ids": ["fact_consulting_001"]},
            ],
        },
        {
            "category_id": "commercial_operating_impact",
            "category_label": "Commercial & Operating Impact",
            "competency_bundle_id": "ccb_platform_productization",
            "capability_family": "platform_productization",
            "source_fact_ids": ["fact_quant_hpc_001", "fact_quant_act_002", "exp_early_career_001"],
            "terms": [
                {"text": "Multi-Greek derivatives hedging and stress testing", "allocation_claim_unit_id": "competencies:skill:01", "source_skill_ids": ["skill_risk_greek_stress_testing"], "source_fact_id": "fact_quant_hpc_001", "source_fact_ids": ["fact_quant_hpc_001"]},
                {"text": "Embedded-option insurance liability and statutory reserving", "allocation_claim_unit_id": "competencies:skill:04", "source_skill_ids": ["skill_insurance_liabilities_embedded_options"], "source_fact_id": "fact_quant_act_002", "source_fact_ids": ["fact_quant_act_002"]},
                {"text": "Actuarial pricing and quantitative solvency leadership", "allocation_claim_unit_id": "competencies:skill:07", "source_skill_ids": ["skill_capital_pricing_actuarial"], "source_fact_id": "exp_early_career_001", "source_fact_ids": ["exp_early_career_001"]},
            ],
        },
    ]

    merged = preserve_allocated_competency_terms_in_merged(
        [],
        {"categories": raw_categories, "competencies": raw_categories},
        allowed_fact_ids=allowed_facts,
        allocation_assignments=alloc_8,
        target_role_profile="insurance_agentic_ai",
    )
    by_bid = {c["competency_bundle_id"]: c for c in merged["competencies"]}
    assert set(by_bid.keys()) == set(expected_labels.keys())

    # 1. All 8 executive resume_display_labels match and banned internal jargon is eliminated
    for bid, exp_label in expected_labels.items():
        assert by_bid[bid]["resume_display_label"] == exp_label, (bid, by_bid[bid].get("resume_display_label"))
        assert len(by_bid[bid]["terms"]) >= 3
        for term in by_bid[bid]["terms"]:
            assert not has_forbidden_competency_jargon(term["text"]), term["text"]

    # Credit risk ML term stays inside ccb_retrieval_context_engineering (not relocated out)
    ret_texts = [t["text"].lower() for t in by_bid["ccb_retrieval_context_engineering"]["terms"]]
    assert any("credit risk" in txt for txt in ret_texts), ret_texts

    # 2. X2 taxonomy-approved category_label, 8/8 capability family coverage, and 8/8 allocation parity stay green
    ok_lbl, err_lbl = check_competencies_approved_category_labels(merged["competencies"])
    assert ok_lbl is True, err_lbl
    fam_res = check_required_capability_families_covered(merged["competencies"], min_families=8)
    assert fam_res.passed is True, fam_res.failure_reason
    rec = reconcile_competencies_allocation_claim_units(
        merged,
        selected_plan={"allocation_assignments": alloc_8, "facts": []},
        allowed_fact_ids=allowed_facts,
    )
    assert rec["pass"] is True
    assert rec["matched_claim_unit_count"] == 8

    # 3. Judge packet sanitization renders all 8 executive display labels cleanly & zero banned phrases
    sanitized = _sanitize_categories_for_judge_packet(
        merged["competencies"],
        allowed_fact_packet={"allowed_fact_ids": sorted(allowed_facts)},
        target_role_profile="insurance_agentic_ai",
    )
    san_by_bid = {c["competency_bundle_id"]: c for c in sanitized}
    for bid, exp_label in expected_labels.items():
        assert san_by_bid[bid]["resume_display_label"] == exp_label
        assert san_by_bid[bid]["category_label"] == exp_label
    disp = _competencies_display_text(sanitized)
    for exp_label in expected_labels.values():
        assert f"{exp_label}:" in disp
    for banned in (
        "llm judge rubric",
        "relationship grounding for knowledge synthesis",
        "blueprint accelerators",
        "reference blueprints",
        "runtime control gates",
    ):
        assert banned not in disp.lower(), banned

    # 4. Partner profile preserves partner labels untouched
    partner_doc = {
        "competencies": [
            {
                "category_label": "Cloud & Partner Ecosystems",
                "competency_bundle_id": "ccb_partner_applied_ai_architecture",
                "terms": [{"text": "Partner-ready applied AI reference architectures"}],
            }
        ]
    }
    align_competency_category_display_labels(partner_doc, target_role_profile="ai_partnerships_gtm")
    assert partner_doc["competencies"][0].get("resume_display_label") is None

    # 5. Replenish pools and templates explicitly enforce the Wave 15 jargon bans
    for terms_tuple in _BUNDLE_REPLENISH_TERMS.values():
        for phrase in terms_tuple:
            assert not has_forbidden_competency_jargon(phrase), phrase
    tmpl_dir = Path(competencies_pa.__file__).resolve().parents[2] / "prompt_assembly" / "templates"
    for fname in ("competency_selector_v2.yaml", "competency_selector_v2.pa_slots.yaml"):
        txt = (tmpl_dir / fname).read_text(encoding="utf-8").lower()
        for banned in (
            "llm judge rubric",
            "relationship grounding for knowledge synthesis",
            "blueprint accelerators",
            "reference blueprints",
        ):
            assert banned in txt, (fname, banned)
    repair_prompt = ExecutiveVoiceRepairAgent._build_competencies_repair_prompt(
        merged["competencies"],
        {"findings": ["test"], "remediation_suggestions": []},
        [],
        {"target_title": "VP, Head of Artificial Intelligence", "target_company": "Enterprise"},
    )
    for exp_label in expected_labels.values():
        assert exp_label in repair_prompt, exp_label


def test_wave16_competencies_zero_ungrounded_mlops_pl_tokens() -> None:
    """Wave 16 regression guard:
    1. Zero literal 'MLOps', 'P&L', 'across regulated lines', or 'Production reliability lifecycle for machine learning'
       in non-partner executive display labels, replenish terms, bundle anchors, and surface overrides.
    2. Merge preservation filters ungrounded 'Scaling engineering organizations across regulated lines' and
       'Production reliability lifecycle for machine learning', replacing them with verified C0-grounded terms.
    3. Judge-packet sanitization aligns misbound governance/generic/bare-header citations in both
       candidate_output categories and claim_ledger to directly supporting facts in allowed_fact_packet.
    """
    from apps_rg.runtime.judges.competencies_x1d import (
        _competencies_display_text,
        _sanitize_categories_for_judge_packet,
        _sync_judge_claim_ledger_from_categories,
    )
    from apps_rg.runtime.reasoning.competencies_graph_pool import (
        _BUNDLE_REPLENISH_TERMS,
        _NON_PARTNER_EXECUTIVE_DISPLAY_LABELS,
        has_forbidden_competency_jargon,
        preserve_allocated_competency_terms_in_merged,
    )
    from apps_rg.runtime.sections.competency_capability_evidence import (
        VISIBLE_GRAPH_SURFACE_TERM_OVERRIDES,
    )
    from apps_rg.runtime.validators.competencies_quality_x2 import (
        check_required_capability_families_covered,
    )

    # 1. Display labels, replenish pools, and overrides contain zero ungrounded MLOps / P&L / regulated-lines strings
    for bid, lbl in _NON_PARTNER_EXECUTIVE_DISPLAY_LABELS.items():
        low = lbl.lower()
        assert "mlops" not in low, (bid, lbl)
        assert "p&l" not in low, (bid, lbl)
    for bid, phrases in _BUNDLE_REPLENISH_TERMS.items():
        for phrase in phrases:
            low = phrase.lower()
            assert "mlops" not in low, (bid, phrase)
            assert "p&l" not in low, (bid, phrase)
            assert "across regulated lines" not in low, (bid, phrase)
    for bid, phrases in VISIBLE_GRAPH_SURFACE_TERM_OVERRIDES.items():
        for phrase in phrases:
            low = phrase.lower()
            assert "mlops" not in low, (bid, phrase)
            assert "p&l" not in low, (bid, phrase)
            assert "across regulated lines" not in low, (bid, phrase)
    assert has_forbidden_competency_jargon("Scaling engineering organizations across regulated lines") is True
    assert has_forbidden_competency_jargon("Production reliability lifecycle for machine learning") is True

    # 2. Merge preservation filters out both Wave 15 Round 1 ungrounded phrases and keeps 8/8 capability families covered
    allowed_packet_ids = {
        "exp_early_career_001",
        "exp_insurtech_001",
        "fact_consulting_001",
        "fact_engineering_platform_001",
        "fact_engineering_platform_003",
        "fact_engineering_platform_004",
        "fact_engineering_platform_006",
        "fact_exec_001",
        "fact_governance_005",
        "fact_quant_act_002",
        "fact_quant_hpc_001",
        "fact_slalom_009",
        "fact_slalom_010",
        "fact_solutions_001",
        "fact_solutions_002",
        "reb_early_career_actuarial_pricing_reserving",
        "reb_early_career_derivatives_greeks_hedging",
        "reb_early_career_stochastic_capital_hpc",
        "reb_ey_erm_risk_governance",
        "reb_insurtech_insurance_regulatory_cloud_adoption_standards",
        "reb_insurtech_regulated_aws_control_implementation",
        "reb_slalom_nextgen_ai_solutions",
        "reb_unify_agentic_platform_architecture",
        "reb_unify_regulated_enterprise_ai_governance",
        "skill_audit_grade_observability",
        "skill_confidence_based_escalation",
        "skill_credit_adjudication_default_risk",
        "skill_dense_sparse_exact_retrieval_design",
        "skill_governed_agentic_systems_architecture",
        "skill_hitl_escalation_architecture",
        "skill_llm_judge_packet_design",
        "skill_risk_three_lines_of_defense",
    }
    raw_doc = {
        "competencies": [
            {
                "category_id": "ai_platform_leadership",
                "category_label": "AI Platform Leadership",
                "competency_bundle_id": "ccb_agentic_platforms",
                "source_fact_ids": ["reb_unify_regulated_enterprise_ai_governance", "fact_governance_005"],
                "terms": [
                    {"text": "Human-in-the-loop agentic escalation workflows", "source_fact_id": "fact_governance_005", "source_fact_ids": ["fact_governance_005"], "allocation_claim_unit_id": "competencies:skill:03"},
                    {"text": "Multi-agent orchestration control planes", "source_fact_id": "reb_unify_regulated_enterprise_ai_governance", "source_fact_ids": ["reb_unify_regulated_enterprise_ai_governance"]},
                    {"text": "Policy-bound autonomous platform routing", "source_fact_id": "reb_unify_regulated_enterprise_ai_governance", "source_fact_ids": ["reb_unify_regulated_enterprise_ai_governance"]},
                ],
            },
            {
                "category_id": "governance_risk_compliance",
                "category_label": "Governance, Risk & Compliance",
                "competency_bundle_id": "ccb_runtime_governance",
                "source_fact_ids": ["fact_consulting_001"],
                "terms": [
                    {"text": "Three-lines-of-defense risk operating models", "source_fact_id": "fact_consulting_001", "source_fact_ids": ["fact_consulting_001"], "allocation_claim_unit_id": "competencies:skill:08"},
                    {"text": "BCBS 239 data aggregation and lineage", "source_fact_id": "reb_ey_erm_risk_governance", "source_fact_ids": ["reb_ey_erm_risk_governance"]},
                    {"text": "Model explainability and compliance controls", "source_fact_id": "fact_governance_005", "source_fact_ids": ["fact_governance_005"]},
                ],
            },
            {
                "category_id": "llmops_reliability",
                "category_label": "LLMOps & Reliability",
                "competency_bundle_id": "ccb_llmops_reliability",
                "source_fact_ids": ["reb_unify_regulated_enterprise_ai_governance"],
                "terms": [
                    {"text": "Automated AI evaluation and quality assurance", "source_fact_id": "reb_unify_regulated_enterprise_ai_governance", "source_fact_ids": ["reb_unify_regulated_enterprise_ai_governance"]},
                    {"text": "Production reliability lifecycle for machine learning", "source_fact_id": "reb_unify_regulated_enterprise_ai_governance", "source_fact_ids": ["reb_unify_regulated_enterprise_ai_governance"]},
                    {"text": "Confidence-calibrated human oversight for AI workflows", "source_fact_id": "reb_unify_regulated_enterprise_ai_governance", "source_fact_ids": ["reb_unify_regulated_enterprise_ai_governance"]},
                ],
            },
            {
                "category_id": "technology_strategy_innovation",
                "category_label": "Technology Strategy & Innovation",
                "competency_bundle_id": "ccb_retrieval_context_engineering",
                "source_fact_ids": ["skill_credit_adjudication_default_risk"],
                "terms": [
                    {"text": "Predictive ML and credit risk adjudication", "source_fact_id": "skill_credit_adjudication_default_risk", "source_fact_ids": ["skill_credit_adjudication_default_risk"]},
                    {"text": "Knowledge graph grounding for decision support", "source_fact_id": "skill_credit_adjudication_default_risk", "source_fact_ids": ["skill_credit_adjudication_default_risk"]},
                    {"text": "Evidence-backed enterprise search and context delivery", "source_fact_id": "skill_credit_adjudication_default_risk", "source_fact_ids": ["skill_credit_adjudication_default_risk"]},
                ],
            },
            {
                "category_id": "cloud_partner_ecosystems",
                "category_label": "Cloud & Partner Ecosystems",
                "competency_bundle_id": "ccb_partner_applied_ai_architecture",
                "source_fact_ids": ["reb_unify_regulated_enterprise_ai_governance", "fact_governance_005"],
                "terms": [
                    {"text": "Enterprise AI commercialization and margin expansion", "source_fact_id": "reb_unify_regulated_enterprise_ai_governance", "source_fact_ids": ["reb_unify_regulated_enterprise_ai_governance"]},
                    {"text": "Value-modeled AI product lifecycle and ROI", "source_fact_id": "fact_governance_005", "source_fact_ids": ["fact_governance_005"]},
                    {"text": "Scalable commercial portfolio deployment and adoption", "source_fact_id": "reb_unify_regulated_enterprise_ai_governance", "source_fact_ids": ["reb_unify_regulated_enterprise_ai_governance"]},
                ],
            },
            {
                "category_id": "data_analytics_modernization",
                "category_label": "Data & Analytics Modernization",
                "competency_bundle_id": "ccb_distributed_systems_engineering",
                "source_fact_ids": ["exp_insurtech_001", "exp_early_career_001"],
                "terms": [
                    {"text": "Regulated insurer cloud adoption readiness", "source_fact_id": "exp_insurtech_001", "source_fact_ids": ["exp_insurtech_001"], "allocation_claim_unit_id": "competencies:skill:02"},
                    {"text": "SOC 2 AWS security controls implementation", "source_fact_id": "exp_insurtech_001", "source_fact_ids": ["exp_insurtech_001"], "allocation_claim_unit_id": "competencies:skill:06"},
                    {"text": "High-performance stochastic capital compute frameworks", "source_fact_id": "exp_early_career_001", "source_fact_ids": ["exp_early_career_001"], "allocation_claim_unit_id": "competencies:skill:05"},
                ],
            },
            {
                "category_id": "engineering_delivery_leadership",
                "category_label": "Engineering & Delivery Leadership",
                "competency_bundle_id": "ccb_engineering_leadership",
                "source_fact_ids": ["reb_unify_regulated_enterprise_ai_governance", "fact_consulting_001"],
                "terms": [
                    {"text": "Scaling engineering organizations across regulated lines", "source_fact_id": "reb_unify_regulated_enterprise_ai_governance", "source_fact_ids": ["reb_unify_regulated_enterprise_ai_governance"]},
                    {"text": "C-suite AI strategy and stakeholder alignment", "source_fact_id": "reb_unify_regulated_enterprise_ai_governance", "source_fact_ids": ["reb_unify_regulated_enterprise_ai_governance"]},
                    {"text": "Large-scale regulatory IT transformation leadership", "source_fact_id": "fact_consulting_001", "source_fact_ids": ["fact_consulting_001"]},
                ],
            },
            {
                "category_id": "commercial_operating_impact",
                "category_label": "Commercial & Operating Impact",
                "competency_bundle_id": "ccb_platform_productization",
                "source_fact_ids": ["fact_quant_hpc_001", "fact_quant_act_002", "exp_early_career_001"],
                "terms": [
                    {"text": "Multi-Greek derivatives hedging and stress testing", "source_fact_id": "fact_quant_hpc_001", "source_fact_ids": ["fact_quant_hpc_001"], "allocation_claim_unit_id": "competencies:skill:01"},
                    {"text": "Embedded-option insurance liability and reserving valuation", "source_fact_id": "fact_quant_act_002", "source_fact_ids": ["fact_quant_act_002"], "allocation_claim_unit_id": "competencies:skill:04"},
                    {"text": "Actuarial capital pricing and solvency analytics", "source_fact_id": "exp_early_career_001", "source_fact_ids": ["exp_early_career_001"], "allocation_claim_unit_id": "competencies:skill:07"},
                ],
            },
        ]
    }
    merged = preserve_allocated_competency_terms_in_merged(
        [],
        raw_doc,
        allowed_fact_ids={"reb_unify_regulated_enterprise_ai_governance", "fact_governance_005", "fact_consulting_001", "exp_insurtech_001", "exp_early_career_001", "fact_quant_hpc_001", "fact_quant_act_002", "skill_credit_adjudication_default_risk"},
        allocation_assignments=[],
        target_role_profile="insurance_agentic_ai",
    )
    fam_res = check_required_capability_families_covered(merged["competencies"], min_families=8)
    assert fam_res.passed is True, fam_res.failure_reason

    # 3. Judge packet sanitization eliminates ungrounded tokens & resolves every misbound governance/bare-header citation
    sanitized = _sanitize_categories_for_judge_packet(
        merged["competencies"],
        allowed_fact_packet={"allowed_fact_ids": sorted(allowed_packet_ids)},
        target_role_profile="insurance_agentic_ai",
    )
    disp = _competencies_display_text(sanitized)
    assert "mlops" not in disp.lower(), disp
    assert "p&l" not in disp.lower(), disp
    assert "across regulated lines" not in disp.lower(), disp
    assert "production reliability lifecycle for machine learning" not in disp.lower(), disp
    assert "AI Evaluation, Observability & Production Reliability:" in disp
    assert "Commercial AI Delivery & Business Impact:" in disp

    san_by_bid = {c["competency_bundle_id"]: c for c in sanitized}
    partner_fids = {t["source_fact_id"] for t in san_by_bid["ccb_partner_applied_ai_architecture"]["terms"]}
    assert "reb_unify_regulated_enterprise_ai_governance" not in partner_fids
    assert "fact_governance_005" not in partner_fids
    assert "fact_engineering_platform_006" in partner_fids
    assert "fact_solutions_001" in partner_fids

    eng_fids = {t["source_fact_id"] for t in san_by_bid["ccb_engineering_leadership"]["terms"]}
    assert "reb_unify_regulated_enterprise_ai_governance" not in eng_fids
    assert "fact_engineering_platform_006" in eng_fids
    assert "fact_exec_001" in eng_fids

    llmops_fids = {t["source_fact_id"] for t in san_by_bid["ccb_llmops_reliability"]["terms"]}
    assert "reb_unify_regulated_enterprise_ai_governance" not in llmops_fids
    assert "fact_engineering_platform_003" in llmops_fids

    ret_by_txt = {t["text"].lower(): t["source_fact_id"] for t in san_by_bid["ccb_retrieval_context_engineering"]["terms"]}
    for txt, fid in ret_by_txt.items():
        if "credit" in txt:
            assert fid == "skill_credit_adjudication_default_risk"
        else:
            assert fid == "fact_slalom_009", (txt, fid)

    agentic_fids = {t["source_fact_id"] for t in san_by_bid["ccb_agentic_platforms"]["terms"]}
    assert "fact_governance_005" not in agentic_fids
    assert "reb_unify_regulated_enterprise_ai_governance" not in agentic_fids
    assert "skill_hitl_escalation_architecture" in agentic_fids
    assert "reb_unify_agentic_platform_architecture" in agentic_fids

    dist_fids = {t["source_fact_id"] for t in san_by_bid["ccb_distributed_systems_engineering"]["terms"]}
    assert "exp_insurtech_001" not in dist_fids
    assert "exp_early_career_001" not in dist_fids

    # Claim ledger sync aligns ledger rows with sanitized categories
    raw_ledger = [
        {"claim_text": "Value-modeled AI product lifecycle and ROI", "source_fact_ids": ["fact_governance_005"]},
        {"claim_text": "Knowledge graph grounding for decision support", "source_fact_ids": ["skill_credit_adjudication_default_risk"]},
    ]
    synced_ledger = _sync_judge_claim_ledger_from_categories(raw_ledger, sanitized)
    assert synced_ledger[0]["source_fact_ids"][0] == "fact_solutions_001"
    assert synced_ledger[1]["source_fact_ids"][0] == "fact_slalom_009"


def test_wave17_competencies_credit_ml_no_partner_leak_and_security_header() -> None:
    """Wave 17 regression guard:
    1. Deterministically injects verified predictive credit-risk ML ('Credit adjudication and default
       risk analytics' -> skill_credit_adjudication_default_risk) into ccb_retrieval_context_engineering
       when non-partner output emits 3 pure retrieval/prompt-assembly terms, while keeping 8/8
       x2_required_capability_families_covered green.
    2. Deterministically replaces leaked 'Joint partner solution architecture and advisory' in
       non-partner ccb_partner_applied_ai_architecture with repetition-safe verified enterprise
       commercialization phrasing (keeping <=3x token repetition and zero InsurTech/EY roots).
    3. Renames ccb_distributed_systems_engineering display header to
       'Cloud Architecture, Security & High-Performance Compute' so SOC 2 AWS security controls fit
       literally, and cleans 'Policy-bound bounded ...' -> 'Policy-governed ...' tautologies.
    4. Works identically through both preserve_allocated_competency_terms_in_merged and
       sanitize_repaired_competencies_categories, preserves 8/8 allocation parity, and leaves
       ai_partnerships_gtm partner profiles untouched.
    """
    import copy

    from apps_rg.runtime.c0.competencies_graph_authority import (
        reconcile_competencies_allocation_claim_units,
    )
    from apps_rg.runtime.judges.competencies_x1d import (
        _competencies_display_text,
        _sanitize_categories_for_judge_packet,
    )
    from apps_rg.runtime.reasoning.competencies_graph_pool import (
        clean_competency_term_tautologies,
        has_non_partner_advisory_leak,
        polish_executive_competency_categories,
        preserve_allocated_competency_terms_in_merged,
        sanitize_repaired_competencies_categories,
    )
    from apps_rg.runtime.sections.competencies_rigor import (
        check_competencies_approved_category_labels,
        check_competencies_keyword_repetition_limit,
    )
    from apps_rg.runtime.validators.competencies_quality_x2 import (
        check_required_capability_families_covered,
    )

    assert clean_competency_term_tautologies("Policy-bound bounded agent runtime execution") == (
        "Policy-governed agent runtime execution"
    )
    assert clean_competency_term_tautologies("policy-bound bounded execution") == (
        "policy-governed execution"
    )
    assert has_non_partner_advisory_leak("Joint partner solution architecture and advisory") is True
    assert has_non_partner_advisory_leak("AI commercialization and gross margin expansion") is False

    allowed_srfs_ids = {
        "exp_early_career_001",
        "exp_insurtech_001",
        "fact_consulting_001",
        "fact_governance_005",
        "fact_quant_act_002",
        "fact_quant_hpc_001",
        "reb_early_career_actuarial_pricing_reserving",
        "reb_early_career_derivatives_greeks_hedging",
        "reb_early_career_stochastic_capital_hpc",
        "reb_ey_erm_risk_governance",
        "reb_insurtech_insurance_regulatory_cloud_adoption_standards",
        "reb_insurtech_regulated_aws_control_implementation",
        "reb_unify_regulated_enterprise_ai_governance",
        "skill_capital_pricing_actuarial",
        "skill_capital_regulatory_capital",
        "skill_confidence_based_escalation",
        "skill_credit_adjudication_default_risk",
        "skill_graph_aware_relationship_grounding",
        "skill_hitl_escalation_architecture",
        "skill_insurance_liabilities_embedded_options",
        "skill_insurance_regulator_cloud_adoption_engagement",
        "skill_llm_judge_packet_design",
        "skill_risk_greek_stress_testing",
        "skill_risk_three_lines_of_defense",
        "skill_sr_insurtech_regulated_insurer_controls",
    }
    allowed_judge_packet_ids = allowed_srfs_ids | {
        "fact_engineering_platform_001",
        "fact_engineering_platform_003",
        "fact_engineering_platform_004",
        "fact_engineering_platform_006",
        "fact_exec_001",
        "fact_slalom_009",
        "fact_slalom_010",
        "fact_solutions_001",
        "fact_solutions_002",
        "reb_slalom_nextgen_ai_solutions",
        "reb_unify_agentic_platform_architecture",
        "skill_bounded_agent_execution",
        "skill_dense_sparse_exact_retrieval_design",
        "skill_governed_agentic_systems_architecture",
        "skill_policy_bound_runtime_design",
        "skill_svp_it_strategy_innovation",
    }
    alloc_8 = [
        {"section_id": "competencies", "claim_unit_id": "competencies:skill:01", "skill_id": "skill_risk_greek_stress_testing", "fact_id": "fact_quant_hpc_001"},
        {"section_id": "competencies", "claim_unit_id": "competencies:skill:02", "skill_id": "skill_insurance_regulator_cloud_adoption_engagement", "fact_id": "exp_insurtech_001"},
        {"section_id": "competencies", "claim_unit_id": "competencies:skill:03", "skill_id": "skill_hitl_escalation_architecture", "fact_id": "fact_governance_005"},
        {"section_id": "competencies", "claim_unit_id": "competencies:skill:04", "skill_id": "skill_insurance_liabilities_embedded_options", "fact_id": "fact_quant_act_002"},
        {"section_id": "competencies", "claim_unit_id": "competencies:skill:05", "skill_id": "skill_capital_regulatory_capital", "fact_id": "exp_early_career_001"},
        {"section_id": "competencies", "claim_unit_id": "competencies:skill:06", "skill_id": "skill_sr_insurtech_regulated_insurer_controls", "fact_id": "exp_insurtech_001"},
        {"section_id": "competencies", "claim_unit_id": "competencies:skill:07", "skill_id": "skill_capital_pricing_actuarial", "fact_id": "exp_early_career_001"},
        {"section_id": "competencies", "claim_unit_id": "competencies:skill:08", "skill_id": "skill_risk_three_lines_of_defense", "fact_id": "fact_consulting_001"},
    ]

    # Exact Wave 16 p_06c4bf shape with all 3 defects present
    p06_cats = [
        {
            "category_id": "ai_platform_leadership",
            "category_label": "AI Platform Leadership",
            "competency_bundle_id": "ccb_agentic_platforms",
            "source_fact_ids": ["fact_governance_005", "reb_unify_regulated_enterprise_ai_governance"],
            "terms": [
                {"text": "Governed multi-agent orchestration control planes", "source_fact_id": "fact_governance_005", "source_fact_ids": ["fact_governance_005"]},
                {"text": "Deterministic agentic workflow routing architecture", "source_fact_id": "fact_governance_005", "source_fact_ids": ["fact_governance_005"]},
                {"text": "Policy-bound bounded agent runtime execution", "source_fact_id": "fact_governance_005", "source_fact_ids": ["fact_governance_005"]},
            ],
        },
        {
            "category_id": "governance_risk_compliance",
            "category_label": "Governance, Risk & Compliance",
            "competency_bundle_id": "ccb_runtime_governance",
            "source_fact_ids": ["fact_governance_005", "fact_consulting_001", "reb_unify_regulated_enterprise_ai_governance"],
            "terms": [
                {"text": "Human escalation workflows for regulated decisions", "allocation_claim_unit_id": "competencies:skill:03", "source_skill_ids": ["skill_hitl_escalation_architecture"], "source_fact_id": "fact_governance_005", "source_fact_ids": ["fact_governance_005"]},
                {"text": "Three-lines-of-defense enterprise accountability operating model", "allocation_claim_unit_id": "competencies:skill:08", "source_skill_ids": ["skill_risk_three_lines_of_defense"], "source_fact_id": "fact_consulting_001", "source_fact_ids": ["fact_consulting_001"]},
                {"text": "BCBS 239 metadata and audit compliance", "source_fact_id": "reb_unify_regulated_enterprise_ai_governance", "source_fact_ids": ["reb_unify_regulated_enterprise_ai_governance"]},
            ],
        },
        {
            "category_id": "data_analytics_modernization",
            "category_label": "Data & Analytics Modernization",
            "competency_bundle_id": "ccb_distributed_systems_engineering",
            "source_fact_ids": ["exp_insurtech_001", "exp_early_career_001"],
            "terms": [
                {"text": "Insurer cloud adoption and standards readiness", "allocation_claim_unit_id": "competencies:skill:02", "source_skill_ids": ["skill_insurance_regulator_cloud_adoption_engagement"], "source_fact_id": "exp_insurtech_001", "source_fact_ids": ["exp_insurtech_001"]},
                {"text": "SOC 2 AWS security control implementation", "allocation_claim_unit_id": "competencies:skill:06", "source_skill_ids": ["skill_sr_insurtech_regulated_insurer_controls"], "source_fact_id": "exp_insurtech_001", "source_fact_ids": ["exp_insurtech_001"]},
                {"text": "High-performance stochastic economic capital compute", "allocation_claim_unit_id": "competencies:skill:05", "source_skill_ids": ["skill_capital_regulatory_capital"], "source_fact_id": "exp_early_career_001", "source_fact_ids": ["exp_early_career_001"]},
            ],
        },
        {
            "category_id": "tech_strategy_innovation",
            "category_label": "Technology Strategy & Innovation",
            "competency_bundle_id": "ccb_retrieval_context_engineering",
            "source_fact_ids": ["fact_governance_005", "reb_unify_regulated_enterprise_ai_governance"],
            "terms": [
                {"text": "Enterprise knowledge graph and context grounding", "source_fact_id": "fact_governance_005", "source_fact_ids": ["fact_governance_005"]},
                {"text": "Context-aware retrieval and prompt assembly", "source_fact_id": "fact_governance_005", "source_fact_ids": ["fact_governance_005"]},
                {"text": "Evidence-grounded decision support systems", "source_fact_id": "fact_governance_005", "source_fact_ids": ["fact_governance_005"]},
            ],
        },
        {
            "category_id": "engineering_delivery_leadership",
            "category_label": "Engineering & Delivery Leadership",
            "competency_bundle_id": "ccb_engineering_leadership",
            "source_fact_ids": ["fact_consulting_001"],
            "terms": [
                {"text": "Executive AI strategy and board alignment", "source_fact_id": "fact_consulting_001", "source_fact_ids": ["fact_consulting_001"]},
                {"text": "Scaling ML and platform engineering teams", "source_fact_id": "fact_consulting_001", "source_fact_ids": ["fact_consulting_001"]},
                {"text": "Regulatory IT modernization and architecture leadership", "source_fact_id": "fact_consulting_001", "source_fact_ids": ["fact_consulting_001"]},
            ],
        },
        {
            "category_id": "llmops_reliability",
            "category_label": "LLMOps & Reliability",
            "competency_bundle_id": "ccb_llmops_reliability",
            "source_fact_ids": ["fact_governance_005"],
            "terms": [
                {"text": "Audit-grade observability and telemetry controls", "source_fact_id": "fact_governance_005", "source_fact_ids": ["fact_governance_005"]},
                {"text": "Automated AI evaluation and quality gates", "source_fact_id": "fact_governance_005", "source_fact_ids": ["fact_governance_005"]},
                {"text": "Fail-closed production resilience and schema validation", "source_fact_id": "fact_governance_005", "source_fact_ids": ["fact_governance_005"]},
            ],
        },
        {
            "category_id": "commercial_operating_impact",
            "category_label": "Commercial & Operating Impact",
            "competency_bundle_id": "ccb_platform_productization",
            "source_fact_ids": ["fact_quant_hpc_001", "fact_quant_act_002", "exp_early_career_001"],
            "terms": [
                {"text": "Exotic derivatives pricing and multi-Greek hedging", "allocation_claim_unit_id": "competencies:skill:01", "source_skill_ids": ["skill_risk_greek_stress_testing"], "source_fact_id": "fact_quant_hpc_001", "source_fact_ids": ["fact_quant_hpc_001"]},
                {"text": "Embedded-option liability valuation and statutory reserving", "allocation_claim_unit_id": "competencies:skill:04", "source_skill_ids": ["skill_insurance_liabilities_embedded_options"], "source_fact_id": "fact_quant_act_002", "source_fact_ids": ["fact_quant_act_002"]},
                {"text": "Actuarial solvency pricing and quantitative modeling", "allocation_claim_unit_id": "competencies:skill:07", "source_skill_ids": ["skill_capital_pricing_actuarial"], "source_fact_id": "exp_early_career_001", "source_fact_ids": ["exp_early_career_001"]},
            ],
        },
        {
            "category_id": "cloud_partner_ecosystems",
            "category_label": "Cloud & Partner Ecosystems",
            "competency_bundle_id": "ccb_partner_applied_ai_architecture",
            "source_fact_ids": ["reb_unify_regulated_enterprise_ai_governance", "fact_governance_005"],
            "terms": [
                {"text": "Joint partner solution architecture and advisory", "source_fact_id": "reb_unify_regulated_enterprise_ai_governance", "source_fact_ids": ["reb_unify_regulated_enterprise_ai_governance"]},
                {"text": "Commercial validation pilots and product lifecycle", "source_fact_id": "reb_unify_regulated_enterprise_ai_governance", "source_fact_ids": ["reb_unify_regulated_enterprise_ai_governance"]},
                {"text": "Enterprise AI portfolio adoption and scale", "source_fact_id": "reb_unify_regulated_enterprise_ai_governance", "source_fact_ids": ["reb_unify_regulated_enterprise_ai_governance"]},
            ],
        },
    ]

    # Path A: preserve_allocated_competency_terms_in_merged (Round 1)
    merged = preserve_allocated_competency_terms_in_merged(
        [],
        {"categories": copy.deepcopy(p06_cats), "competencies": copy.deepcopy(p06_cats)},
        allowed_fact_ids=allowed_srfs_ids,
        allocation_assignments=alloc_8,
        target_role_profile="insurance_agentic_ai",
    )
    by_bid = {c["competency_bundle_id"]: c for c in merged["competencies"]}

    # 1. Credit risk ML deterministically included & bound to skill_credit_adjudication_default_risk
    ret_terms = by_bid["ccb_retrieval_context_engineering"]["terms"]
    ret_texts = [t["text"] for t in ret_terms]
    assert "Credit adjudication and default risk analytics" in ret_texts, ret_texts
    assert not any("prompt assembly" in txt.lower() for txt in ret_texts), ret_texts
    credit_term = next(t for t in ret_terms if "credit adjudication" in t["text"].lower())
    assert credit_term["source_fact_id"] == "skill_credit_adjudication_default_risk"
    assert credit_term["source_fact_ids"] == ["skill_credit_adjudication_default_risk"]

    # 2. Joint partner advisory leak deterministically replaced with verified enterprise commercialization
    partner_texts = [t["text"] for t in by_bid["ccb_partner_applied_ai_architecture"]["terms"]]
    assert not any(has_non_partner_advisory_leak(txt) for txt in partner_texts), partner_texts
    assert "AI commercialization and gross margin expansion" in partner_texts, partner_texts

    # 3. Cloud header keeps only backed facets (no streaming or HPC skill wording) + Policy-governed tautology cleanup
    assert by_bid["ccb_distributed_systems_engineering"]["resume_display_label"] == "Cloud Architecture"
    agentic_texts = [t["text"] for t in by_bid["ccb_agentic_platforms"]["terms"]]
    assert "Policy-governed agent runtime execution" in agentic_texts, agentic_texts
    assert not any("policy-bound bounded" in txt.lower() for txt in agentic_texts), agentic_texts

    # 4. All X2 invariants hold: approved labels, 8/8 families, <=3x keyword repetition, 8/8 allocation parity
    ok_lbl, err_lbl = check_competencies_approved_category_labels(merged["competencies"])
    assert ok_lbl is True, err_lbl
    fam_res = check_required_capability_families_covered(merged["competencies"], min_families=8)
    assert fam_res.passed is True, fam_res.failure_reason
    rep_ok, rep_err = check_competencies_keyword_repetition_limit(merged["competencies"], max_token_repeat=3)
    assert rep_ok is True, rep_err
    rec = reconcile_competencies_allocation_claim_units(
        merged,
        selected_plan={"allocation_assignments": alloc_8, "facts": []},
        allowed_fact_ids=allowed_srfs_ids,
    )
    assert rec["pass"] is True
    assert rec["matched_claim_unit_count"] == 8

    # 5. Judge packet sanitization keeps credit ML bound to skill_credit_adjudication_default_risk,
    #    policy-governed runtime bound to agentic platform facts, zero MLOps/P&L/partner-leak/tautology
    sanitized = _sanitize_categories_for_judge_packet(
        merged["competencies"],
        allowed_fact_packet={"allowed_fact_ids": sorted(allowed_judge_packet_ids)},
        target_role_profile="insurance_agentic_ai",
    )
    disp = _competencies_display_text(sanitized)
    assert "Cloud Architecture:" in disp
    assert "Streaming" not in disp and "High-Performance Compute:" not in disp
    assert "Credit adjudication and default risk analytics" in disp
    assert "AI commercialization and gross margin expansion" in disp
    assert "Policy-governed agent runtime execution" in disp
    for forbidden in ("joint partner", "policy-bound bounded", "prompt assembly", "mlops", "p&l"):
        assert forbidden not in disp.lower(), (forbidden, disp)

    san_by_bid = {c["competency_bundle_id"]: c for c in sanitized}
    san_credit = next(
        t for t in san_by_bid["ccb_retrieval_context_engineering"]["terms"]
        if "credit" in t["text"].lower()
    )
    assert san_credit["source_fact_id"] == "skill_credit_adjudication_default_risk"
    san_policy = next(
        t for t in san_by_bid["ccb_agentic_platforms"]["terms"]
        if "policy-governed" in t["text"].lower()
    )
    assert san_policy["source_fact_id"] == "reb_unify_agentic_platform_architecture"
    assert "skill_policy_bound_runtime_design" in san_policy["source_fact_ids"]
    san_comm = next(
        t for t in san_by_bid["ccb_partner_applied_ai_architecture"]["terms"]
        if "commercialization" in t["text"].lower()
    )
    assert san_comm["source_fact_id"] == "fact_engineering_platform_006"

    # 6. Path B: sanitize_repaired_competencies_categories (Round 2 repair path) applies identical polish
    repaired = sanitize_repaired_competencies_categories(
        copy.deepcopy(p06_cats),
        prior_categories=copy.deepcopy(p06_cats),
        allowed_fact_ids=allowed_srfs_ids,
        allowed_skill_ids=set(),
        target_role_profile="insurance_agentic_ai",
    )
    rep_by_bid = {c["competency_bundle_id"]: c for c in repaired}
    assert any("credit adjudication" in t["text"].lower() for t in rep_by_bid["ccb_retrieval_context_engineering"]["terms"])
    assert not any(has_non_partner_advisory_leak(t["text"]) for t in rep_by_bid["ccb_partner_applied_ai_architecture"]["terms"])
    assert rep_by_bid["ccb_distributed_systems_engineering"]["resume_display_label"] == "Cloud Architecture"
    assert not any("policy-bound bounded" in t["text"].lower() for t in rep_by_bid["ccb_agentic_platforms"]["terms"])

    # 7. Partner profile (ai_partnerships_gtm) keeps partner phrasing untouched while still fixing tautologies
    partner_cats = copy.deepcopy(p06_cats)
    polish_executive_competency_categories(
        partner_cats,
        allowed_fact_ids=allowed_srfs_ids,
        target_role_profile="ai_partnerships_gtm",
    )
    p_by_bid = {c["competency_bundle_id"]: c for c in partner_cats}
    assert any("joint partner" in t["text"].lower() for t in p_by_bid["ccb_partner_applied_ai_architecture"]["terms"])
    assert any("policy-governed" in t["text"].lower() for t in p_by_bid["ccb_agentic_platforms"]["terms"])


# ---------------------------------------------------------------------------
# Wave 18: Final Assembly & DOCX Authorization (Coherence Timeout, Overlap
# Context Discrimination, & Slalom Gerund-Rhythm X2 Parity)
# ---------------------------------------------------------------------------


def test_wave18_ide_cli_coherence_timeout_480s_without_env_overrides(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from apps_rg.runtime.assembly.coherence_prompt_compact import resolve_coherence_panel_budget_s
    from apps_rg.runtime.judges.x1d_ide_cli import (
        DEFAULT_COHERENCE_JUDGE_TIMEOUT_S,
        DEFAULT_JUDGE_TIMEOUT_S,
        JUDGE_TIMEOUT_ENV,
        JUDGE_TRANSPORT_ENV,
        _timeout_s,
    )

    root_cfg_path = REPO_ROOT / "config" / "provider_profiles.yaml"
    app_cfg_path = REPO_ROOT / "resume_graph_engine" / "src" / "apps_rg" / "config" / "provider_profiles.yaml"
    assert root_cfg_path.read_text(encoding="utf-8") == app_cfg_path.read_text(encoding="utf-8")
    cfg = yaml.safe_load(app_cfg_path.read_text(encoding="utf-8"))
    assert cfg["ide_cli_judging"]["timeout_seconds"] == 420
    assert cfg["ide_cli_judging"]["coherence_timeout_seconds"] == 480

    for env_key in (
        JUDGE_TIMEOUT_ENV,
        JUDGE_TRANSPORT_ENV,
        "APPS_RG_JUDGE_TOTAL_BUDGET_SECONDS",
    ):
        monkeypatch.delenv(env_key, raising=False)

    assert DEFAULT_JUDGE_TIMEOUT_S == 420
    assert DEFAULT_COHERENCE_JUDGE_TIMEOUT_S == 480
    assert _timeout_s() == 420
    assert _timeout_s(section_id="slalom_bullets", reasoning_effort="medium") == 420
    assert _timeout_s(section_id="competencies", reasoning_effort="medium") == 420
    assert _timeout_s(section_id="full_resume_coherence", reasoning_effort="high") == 480
    assert _timeout_s(section_id="full_resume_coherence", reasoning_effort="medium") == 480
    assert _timeout_s(section_id="executive_summary", reasoning_effort="high") == 480

    # Zero-env default under ide_cli gives coherence panel >= 480s headroom
    assert resolve_coherence_panel_budget_s() >= 480.0

    # Explicit env overrides still take precedence
    monkeypatch.setenv("APPS_RG_JUDGE_TOTAL_BUDGET_SECONDS", "25")
    assert resolve_coherence_panel_budget_s() == 30.0
    monkeypatch.delenv("APPS_RG_JUDGE_TOTAL_BUDGET_SECONDS", raising=False)

    monkeypatch.setenv(JUDGE_TRANSPORT_ENV, "external_api")
    assert resolve_coherence_panel_budget_s() == 155.0


def test_wave18_overlap_engine_discriminates_disjoint_percent_contexts_while_blocking_real_duplicates() -> None:
    from apps_rg.runtime.quality.overlap_engine import ResumeUnit, evaluate_resume_overlap

    def _orthogonal_embedder(texts: list[str]) -> list[list[float]]:
        vecs: list[list[float]] = []
        for idx, _ in enumerate(texts):
            vec = [0.0] * max(len(texts), 4)
            vec[idx] = 1.0
            vecs.append(vec)
        return vecs

    # 1. Distinct business metrics across different employers/sections must PASS
    disjoint_units = [
        ResumeUnit(
            unit_id="executive_summary:S3",
            section_id="executive_summary",
            text="Engineered fail-closed validation meshes and OpenTelemetry lineage enforcing 100% deterministic gate conformance across safety-critical agentic workflows.",
            employer=None,
            unit_kind="summary_sentence",
        ),
        ResumeUnit(
            unit_id="slalom_bullets:B1",
            section_id="slalom_bullets",
            text="Architected production agentic AI client engagements across a $3.5M utility modernization charter that enabled 20% target call-center deflection.",
            employer="slalom",
            unit_kind="bullet",
        ),
        ResumeUnit(
            unit_id="slalom_bullets:B4",
            section_id="slalom_bullets",
            text="Engineered a multi-stage strategic decision intelligence platform achieving 99% policy-gate auditability, 100% abstention precision, and zero ungrounded claim releases.",
            employer="slalom",
            unit_kind="bullet",
        ),
        ResumeUnit(
            unit_id="unify_bullets:B4",
            section_id="unify_bullets",
            text="Drove 20% gross margin expansion across enterprise lines of business by converting bespoke consulting delivery into reusable agentic platform services.",
            employer="unify",
            unit_kind="bullet",
        ),
    ]
    clean_rep = evaluate_resume_overlap(disjoint_units, dense_embedder=_orthogonal_embedder)
    assert clean_rep.verdict == "PASS", clean_rep.diagnostic_summary()
    assert clean_rep.repeated_numbers == {}
    assert clean_rep.max_cross_section_idf_cosine <= 0.35

    # 2. Genuine duplicate percentage metric across sections MUST FAIL
    dup_pct_units = [
        ResumeUnit(
            unit_id="executive_summary:S2",
            section_id="executive_summary",
            text="Commercialized enterprise AI services delivering 20% gross margin expansion across regulated accounts.",
            employer=None,
            unit_kind="summary_sentence",
        ),
        ResumeUnit(
            unit_id="unify_bullets:B4",
            section_id="unify_bullets",
            text="Drove 20% gross margin expansion across enterprise lines of business through reusable platform services.",
            employer="unify",
            unit_kind="bullet",
        ),
    ]
    dup_pct_rep = evaluate_resume_overlap(dup_pct_units, dense_embedder=_orthogonal_embedder)
    assert dup_pct_rep.verdict == "FAIL"
    assert "20%" in dup_pct_rep.repeated_numbers

    # 3. Genuine duplicate percentage in post-nominal form ('upsell rates by 30%' vs '30% upsell') MUST FAIL
    dup_post_units = [
        ResumeUnit(
            unit_id="executive_summary:S2",
            section_id="executive_summary",
            text="Expanded global cloud co-sell channels generating 30% upsell across strategic accounts.",
            employer=None,
            unit_kind="summary_sentence",
        ),
        ResumeUnit(
            unit_id="unify_bullets:B5",
            section_id="unify_bullets",
            text="Lifted enterprise upsell rates by 30% through a global partner bundling program.",
            employer="unify",
            unit_kind="bullet",
        ),
    ]
    dup_post_rep = evaluate_resume_overlap(dup_post_units, dense_embedder=_orthogonal_embedder)
    assert dup_post_rep.verdict == "FAIL"
    assert "30%" in dup_post_rep.repeated_numbers

    # 4. Same-employer percentage collision and dollar figure collision MUST FAIL
    dup_dollar_units = [
        ResumeUnit(
            unit_id="executive_summary:S2",
            section_id="executive_summary",
            text="Stewarded $25M+ in cumulative utility modernization programs across multi-year charters.",
            employer=None,
            unit_kind="summary_sentence",
        ),
        ResumeUnit(
            unit_id="slalom_bullets:B2",
            section_id="slalom_bullets",
            text="Directed 105 engineers across enterprise analytics charters to steward $25M+ in SOW portfolio value.",
            employer="slalom",
            unit_kind="bullet",
        ),
    ]
    dup_dollar_rep = evaluate_resume_overlap(dup_dollar_units, dense_embedder=_orthogonal_embedder)
    assert dup_dollar_rep.verdict == "FAIL"
    assert "$25m" in dup_dollar_rep.repeated_numbers


def test_wave18_slalom_bullets_gerund_rhythm_x2_and_prompt_parity() -> None:
    from apps_rg.runtime.sections.role_episode.lane_config import _ROLE_LANES
    from apps_rg.runtime.sections.role_episode.prompt_compiler import _compiled_prompt
    from apps_rg.runtime.sections.role_episode.x2_gates import run_slalom_bullets_x2_gates

    cfg = _ROLE_LANES["slalom_bullets"]
    facts = [
        {
            "fact_id": "bul_slalom_001",
            "claim_text": "Architected production multi-agent orchestration across utility AI engagements targeting 20% call-center deflection.",
        },
        {
            "fact_id": "bul_slalom_002",
            "claim_text": "Directed 105 engineers across 33 enterprise AI charters to steward $25M+ in cumulative SOW portfolio value.",
        },
        {
            "fact_id": "bul_slalom_003",
            "claim_text": "Spearheaded Google Cloud, Anthropic Claude, and OpenAI co-sell scaling Gemini Enterprise from 750 to 5,750+ seats.",
        },
        {
            "fact_id": "bul_slalom_004",
            "claim_text": "Engineered a multi-stage strategic decision intelligence platform with cross-provider LLM judge panels that delivered 99% policy-gate auditability and 100% abstention precision.",
        },
    ]
    allowed = [f["fact_id"] for f in facts]
    selected_plan = {
        "facts": facts,
        "allocation_assignments": [
            {"section_id": "slalom_bullets", "claim_unit_id": f"slalom_bullets:{fid}"}
            for fid in allowed
        ],
    }

    prompt_text = _compiled_prompt(
        cfg,
        {
            "selected_fact_plan": selected_plan,
            "allowed_fact_ids": allowed,
            "proof_pool_metadata": {"role_episode_bundle_consumption": True, "role_episode_bundles": []},
        },
    )
    assert "HARD GERUND CAP" in prompt_text

    # Negative witness: 3+ stacked participial gerunds fails lane X2 (matching cross-section assembly gate)
    bad_bullets = [
        {"bullet_id": f["fact_id"], "bullet_text": f["claim_text"], "source_fact_ids": [f["fact_id"]]}
        for f in facts[:3]
    ] + [
        {
            "bullet_id": "bul_slalom_004",
            "bullet_text": (
                "Engineered a multi-stage strategic decision intelligence engine orchestrating 18 specialized "
                "reasoning roles across 6 analytical modalities, accelerating executive reviews by achieving 99% "
                "policy-gate auditability and 100% abstention precision."
            ),
            "source_fact_ids": ["bul_slalom_004"],
        }
    ]
    l2_bad = {
        "bullets": bad_bullets,
        "claim_ledger": [{"claim_text": b["bullet_text"], "source_fact_ids": b["source_fact_ids"]} for b in bad_bullets],
        "selected_fact_plan": selected_plan,
        "role_episode_bundle_consumed": True,
        "display_text_authority": "model_selected_graph_bound_surface",
    }
    bad_gates = {
        g["gate_id"]: g
        for g in run_slalom_bullets_x2_gates(l2=l2_bad, allowed=allowed, runtime_generation_status="REAL_LLM")
    }
    assert bad_gates["x2_slalom_bullets_bullet_gerund_rhythm_ceiling"]["pass"] is False

    # Positive witness: <=2 participial gerunds passes lane X2
    good_bullets = [
        {"bullet_id": f["fact_id"], "bullet_text": f["claim_text"], "source_fact_ids": [f["fact_id"]]}
        for f in facts
    ]
    l2_good = {
        **l2_bad,
        "bullets": good_bullets,
        "claim_ledger": [{"claim_text": b["bullet_text"], "source_fact_ids": b["source_fact_ids"]} for b in good_bullets],
    }
    good_gates = {
        g["gate_id"]: g
        for g in run_slalom_bullets_x2_gates(l2=l2_good, allowed=allowed, runtime_generation_status="REAL_LLM")
    }
    assert good_gates["x2_slalom_bullets_bullet_gerund_rhythm_ceiling"]["pass"] is True


# ---------------------------------------------------------------------------
# Wave 19: Optional EY Bullets DOCX Materialization Builder Validation
# ---------------------------------------------------------------------------


def test_wave19_optional_ey_bullets_builder_validation_and_nonempty_enforcement(
    tmp_path: Path,
) -> None:
    """Wave 19 regression: optional/empty ey_bullets succeeds while non-empty still validates bounds."""
    from types import SimpleNamespace

    from apps_rg.l2_recipe.modular_rg_output_builder import build_rg_output_from_modular_sections
    from apps_rg.runtime.locked_copy.locked_copy_manifest import find_repo_root

    repo = find_repo_root()
    base_path = repo / "src" / "apps_rg" / "resume" / "base" / "amit_ayer_base_resume_v1.json"
    base = json.loads(base_path.read_text(encoding="utf-8"))

    bullet = (
        "Delivered measurable platform outcomes including reliability, cost reductions, "
        "and revenue-facing modernization aligned to enterprise controls."
    )
    eleven_lanes: dict[str, dict[str, Any]] = {
        "headline": {
            "runtime_generation_status": "REAL_LLM",
            "headline_line": "VP, Head of Artificial Intelligence | Governed Agentic AI & Regulated Cloud Scale",
        },
        "executive_summary": {
            "runtime_generation_status": "REAL_LLM",
            "resume_display_text": (
                "Executive leader delivering agentic AI platforms, retrieval systems, and "
                "governed runtime controls for regulated enterprises with measurable outcomes."
            ),
        },
        "slalom_narrative": {
            "runtime_generation_status": "REAL_LLM",
            "narrative_sentence": (
                "At Slalom, scaled next-generation agentic AI practices and multi-agent orchestration "
                "platforms across enterprise client delivery with governed runtime controls."
            ),
        },
        "unify_narrative": {
            "runtime_generation_status": "REAL_LLM",
            "narrative_sentence": (
                "At Unify, scaled governed agentic platforms with deterministic routing and "
                "enterprise retrieval upgrades across regulated workflows."
            ),
        },
        "ibm_narrative": {
            "runtime_generation_status": "REAL_LLM",
            "narrative_sentence": (
                "At IBM, delivered cloud-native AI and analytics platforms with strong uptime "
                "and modernization outcomes across financial services clients."
            ),
        },
        "insurtech_narrative": {
            "runtime_generation_status": "REAL_LLM",
            "narrative_sentence": (
                "At InsurTech Cloud Solutions, modernized regulated insurance platforms with "
                "cloud controls, analytics enablement, and high-availability operations."
            ),
        },
        "slalom_bullets": {
            "runtime_generation_status": "REAL_LLM",
            "bullets": [
                {"text": bullet, "source_fact_id": f"bul_slalom_00{i}", "has_metric": True}
                for i in range(1, 5)
            ],
        },
        "unify_bullets": {
            "runtime_generation_status": "REAL_LLM",
            "bullets": [
                {"text": bullet, "source_fact_id": f"bul_u{i}", "has_metric": True}
                for i in range(1, 4)
            ],
        },
        "ibm_bullets": {
            "runtime_generation_status": "REAL_LLM",
            "bullets": [
                {"text": bullet, "source_fact_id": f"bul_i{i}", "has_metric": True}
                for i in range(1, 4)
            ],
        },
        "insurtech_bullets": {
            "runtime_generation_status": "REAL_LLM",
            "bullets": [
                {"text": bullet, "source_fact_id": f"bul_it{i}", "has_metric": True}
                for i in range(1, 3)
            ],
        },
        "competencies": {
            "runtime_generation_status": "REAL_LLM",
            "competencies": [
                {
                    "category_label": "Platforms",
                    "terms": [
                        {"text": "Agentic orchestration"},
                        {"text": "Retrieval and GraphRAG"},
                        {"text": "Policy gating"},
                    ],
                }
            ],
        },
    }
    pkg = SimpleNamespace(
        target_company="New York Life Insurance Company",
        target_role="VP, Head of Artificial Intelligence",
    )

    # 1) 11-lane resume with ey_bullets and ey_narrative omitted succeeds cleanly
    art1 = tmp_path / "run_omitted"
    mod1 = art1 / "modular_r4"
    mod1.mkdir(parents=True)
    res_omitted = build_rg_output_from_modular_sections(
        lane_l2_by_id=eleven_lanes,
        base_resume=base,
        input_package=pkg,
        modular_root=mod1,
        artifact_dir=art1,
        run_id="wave19_omitted",
        reject_mocked_lanes=True,
    )
    assert res_omitted.ok is True, res_omitted.failure_reason
    assert res_omitted.schema_valid is True, res_omitted.schema_error
    assert res_omitted.rg_output is not None
    assert not any(
        e.get("company") == "Ernst & Young"
        for e in res_omitted.rg_output["sections"]["experience"]
    )

    # 2) Present-but-empty ey_bullets succeeds cleanly
    art2 = tmp_path / "run_empty"
    mod2 = art2 / "modular_r4"
    mod2.mkdir(parents=True)
    lanes_empty = {
        **eleven_lanes,
        "ey_bullets": {"runtime_generation_status": "REAL_LLM", "bullets": []},
        "ey_narrative": {"runtime_generation_status": "REAL_LLM", "narrative_sentence": ""},
    }
    res_empty = build_rg_output_from_modular_sections(
        lane_l2_by_id=lanes_empty,
        base_resume=base,
        input_package=pkg,
        modular_root=mod2,
        artifact_dir=art2,
        run_id="wave19_empty",
        reject_mocked_lanes=True,
    )
    assert res_empty.ok is True, res_empty.failure_reason
    assert res_empty.schema_valid is True

    # 3) Non-empty ey_bullets with < min_bullets (1 < 2) STILL fails closed
    art3 = tmp_path / "run_under"
    mod3 = art3 / "modular_r4"
    mod3.mkdir(parents=True)
    lanes_under = {
        **eleven_lanes,
        "ey_bullets": {
            "runtime_generation_status": "REAL_LLM",
            "bullets": [{"text": bullet, "source_fact_id": "bul_ey1", "has_metric": True}],
        },
    }
    res_under = build_rg_output_from_modular_sections(
        lane_l2_by_id=lanes_under,
        base_resume=base,
        input_package=pkg,
        modular_root=mod3,
        artifact_dir=art3,
        run_id="wave19_under",
        reject_mocked_lanes=True,
    )
    assert res_under.ok is False
    assert res_under.failure_reason == "ey_bullets_invalid:insufficient_lane_bullets"

    # 4) Non-list ey_bullets payload STILL fails closed
    art4 = tmp_path / "run_nonlist"
    mod4 = art4 / "modular_r4"
    mod4.mkdir(parents=True)
    lanes_nonlist = {
        **eleven_lanes,
        "ey_bullets": {"runtime_generation_status": "REAL_LLM", "bullets": "invalid"},
    }
    res_nonlist = build_rg_output_from_modular_sections(
        lane_l2_by_id=lanes_nonlist,
        base_resume=base,
        input_package=pkg,
        modular_root=mod4,
        artifact_dir=art4,
        run_id="wave19_nonlist",
        reject_mocked_lanes=True,
    )
    assert res_nonlist.ok is False
    assert res_nonlist.failure_reason == "ey_bullets_invalid:lane_bullets_not_list"

    # 5) Valid non-empty ey_bullets (>= 2 bullets) succeeds and populates exp_ey_001 when present
    art5 = tmp_path / "run_valid_ey"
    mod5 = art5 / "modular_r4"
    mod5.mkdir(parents=True)
    base_with_ey = json.loads(json.dumps(base))
    base_with_ey["facts"]["employment"].append(
        {
            "fact_id": "exp_ey_001",
            "employer": "Ernst & Young",
            "title": "Principal",
            "location": "New York, NY",
            "start_date": "2009-01",
            "end_date": "2014-06",
            "is_current": False,
        }
    )
    lanes_valid_ey = {
        **eleven_lanes,
        "ey_bullets": {
            "runtime_generation_status": "REAL_LLM",
            "bullets": [
                {"text": bullet, "source_fact_id": "bul_ey1", "has_metric": True},
                {"text": bullet, "source_fact_id": "bul_ey2", "has_metric": True},
            ],
        },
        "ey_narrative": {
            "runtime_generation_status": "REAL_LLM",
            "narrative_sentence": (
                "At Ernst & Young, advised senior stakeholders on data, analytics, and "
                "technology modernization programs for regulated enterprise clients."
            ),
        },
    }
    res_valid = build_rg_output_from_modular_sections(
        lane_l2_by_id=lanes_valid_ey,
        base_resume=base_with_ey,
        input_package=pkg,
        modular_root=mod5,
        artifact_dir=art5,
        run_id="wave19_valid_ey",
        reject_mocked_lanes=True,
    )
    assert res_valid.ok is True, res_valid.failure_reason
    assert res_valid.schema_valid is True
    assert res_valid.rg_output is not None
    assert any(
        e.get("company") == "Ernst & Young" and len(e.get("bullets") or []) == 2
        for e in res_valid.rg_output["sections"]["experience"]
    )


def test_wave20_patch_run_ide_cli_concurrency_cap_and_timeout_margin(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Wave 20 Gap 2: patch_run caps ide_cli concurrency to the SSOT cap (4; overridable via
    APPS_RG_PATCH_MAX_PARALLEL) and mirrored provider_profiles.yaml raises Phase-1
    lane_timeout_seconds to 600s / run_timeout to 1500s."""
    import yaml
    from apps_rg.runtime.orchestration.patch_run import (
        IDE_CLI_DEFAULT_PATCH_MAX_PARALLEL,
        resolve_effective_patch_max_parallel,
        resolve_ide_cli_patch_max_parallel,
    )

    assert IDE_CLI_DEFAULT_PATCH_MAX_PARALLEL == 4
    assert resolve_ide_cli_patch_max_parallel() == 4
    monkeypatch.delenv("APPS_RG_PATCH_MAX_PARALLEL", raising=False)
    monkeypatch.setattr("apps_rg.runtime.judges.x1d_ide_cli.uses_ide_cli_judges", lambda: True)
    monkeypatch.setattr("apps_rg.runtime.providers.ide_cli_generation.uses_ide_cli_generation", lambda: True)
    assert resolve_effective_patch_max_parallel(6, selected_count=5) == 4
    assert resolve_effective_patch_max_parallel(6, selected_count=1) == 1
    assert resolve_effective_patch_max_parallel(6, selected_count=5, lane_provider="mock_provider") == 5

    monkeypatch.setenv("APPS_RG_PATCH_MAX_PARALLEL", "3")
    assert resolve_effective_patch_max_parallel(6, selected_count=5) == 3

    root_cfg = (REPO_ROOT / "config" / "provider_profiles.yaml").read_text(encoding="utf-8")
    app_cfg = (
        REPO_ROOT / "resume_graph_engine" / "src" / "apps_rg" / "config" / "provider_profiles.yaml"
    ).read_text(encoding="utf-8")
    assert root_cfg == app_cfg
    sd = yaml.safe_load(app_cfg)["runtime_limits"]["section_dispatch"]
    assert sd["lane_timeout_seconds"] == 600
    assert sd["run_timeout_seconds"] == 1500
    assert sd["patch_run_timeout_seconds"] == 1800
    assert sd["patch_lane_timeout_seconds"] == 900


def test_wave20_slalom_narrative_anti_boilerplate_and_domain_stop_ok() -> None:
    """Wave 20 Gap 3: slalom_narrative template, prompt compiler, and rewrite loop require concrete
    AI/data/governed production delivery scope and ban vague consulting boilerplate."""
    from apps_rg.runtime.sections.role_episode.lane_config import _ROLE_LANES
    from apps_rg.runtime.sections.role_episode.prompt_compiler import _compiled_prompt

    tpl_text = (
        REPO_ROOT
        / "resume_graph_engine"
        / "src"
        / "apps_rg"
        / "prompt_assembly"
        / "templates"
        / "slalom_narrative_v1.yaml"
    ).read_text(encoding="utf-8")
    for required_tok in (
        "an AI transformation charter",
        "demanding operating environments",
        "complex technology programs",
        "novel systems",
        "durable client value",
        "governed production",
    ):
        assert required_tok in tpl_text

    compiled = _compiled_prompt(
        _ROLE_LANES["slalom_narrative"],
        {
            "slalom_header": {"employer": "Slalom", "title": "Senior Director"},
            "selected_fact_plan": {"facts": [{"fact_id": "reb_slalom_agentic_client_delivery", "claim_text": "test"}]},
            "allowed_fact_ids": ["reb_slalom_agentic_client_delivery"],
            "proof_pool_metadata": {"role_episode_bundle_consumption": True, "role_episode_bundles": []},
        },
    )
    assert "an AI transformation charter" in compiled
    assert "demanding operating environments" in compiled
    assert "complex technology programs" in compiled
    assert "Senior Director" in compiled

    lane_gen_src = (
        REPO_ROOT
        / "resume_graph_engine"
        / "src"
        / "apps_rg"
        / "runtime"
        / "sections"
        / "role_episode"
        / "lane_generation.py"
    ).read_text(encoding="utf-8")
    for domain_tok in ('"agentic"', '"analytics"', '"governed"', '"production"', '"regulated"'):
        assert domain_tok in lane_gen_src
    assert "demanding operating environments" in lane_gen_src


def test_wave20_unify_data_ingestion_fix_and_negated_briefing_cosell_guard() -> None:
    """Wave 20 Gap 4: bul_unify_006 never emits ungrounded 'data-ingestion platforms', and negated
    briefing clauses ('co-sell ... are not central') never trigger partner_cosell / partner_gtm
    or push co-sell roots onto non-partner enterprise AI leadership profiles."""
    from apps_rg.runtime.c0.mandate_routing_engine import (
        resolve_mandate_route,
        strip_negated_non_central_clauses,
    )
    from apps_rg.runtime.sections.graph_role_episode_selector import _canonical_requirement_ids

    unify_json = (
        REPO_ROOT
        / "resume_graph_engine"
        / "src"
        / "apps_rg"
        / "fact_inventory"
        / "unify_role_episode_bundles.json"
    ).read_text(encoding="utf-8")
    assert "data-ingestion platforms" not in unify_json.lower()
    assert "data-ingestion" not in unify_json.lower()

    negated_briefing = (
        "## Partnership / Ecosystem Motion\n"
        "External software co-sell, GSI channel programs, and cloud marketplace motions are not central "
        "to this insurer's verified business model. The company operates as a regulated insurer rather "
        "than a B2B software vendor.\n"
        "- Production AI platforms serve advisors and underwriting governance.\n"
    )
    cleaned = strip_negated_non_central_clauses(negated_briefing)
    assert "co-sell" not in cleaned.lower()
    assert "marketplace" not in cleaned.lower()
    assert "underwriting governance" in cleaned.lower()

    reqs = _canonical_requirement_ids(
        f"VP, Head of Artificial Intelligence\nLead 50+ GenAI, ML, and data science teams for regulated insurance.\n{cleaned}"
    )
    assert "partner_cosell" not in reqs
    assert "partner_gtm" not in reqs

    route = resolve_mandate_route(
        target_role="VP, Head of Artificial Intelligence",
        jd_text="Lead 50+ GenAI, ML, MLOps, and data science teams for regulated life insurance modernization.",
        briefing_text=negated_briefing,
    )
    assert route.selector_profile == "insurance_agentic_ai"
    assert not any(sig.startswith("partnerships_gtm:") for sig in route.detected_domain_signals)

    unify_pa_src = (
        REPO_ROOT / "resume_graph_engine" / "src" / "apps_rg" / "runtime" / "sections" / "unify_bullets_pa.py"
    ).read_text(encoding="utf-8")
    ibm_pa_src = (
        REPO_ROOT / "resume_graph_engine" / "src" / "apps_rg" / "runtime" / "sections" / "ibm_bullets_pa.py"
    ).read_text(encoding="utf-8")
    assert "data-ingestion platforms" in unify_pa_src
    assert "99.9% production reliability" in ibm_pa_src


def test_wave20_competencies_baseline_citations_rebound_and_supervisory_ban() -> None:
    """Wave 20 Gap 5: baseline modern-AI competency categories never remain bound to exp_early_career_001
    or fact_quant_act_002 when valid AI/platform facts exist in allowed_fact_packet, and prompts ban
    unsupported 'supervisory governance' phrasing."""
    from apps_rg.runtime.judges.competencies_x1d import _sanitize_categories_for_judge_packet
    from apps_rg.runtime.reasoning.competencies_graph_pool import _bundle_direct_allowed_fallback_ids

    allowed_ids = {
        "exp_early_career_001",
        "fact_quant_act_002",
        "reb_early_career_actuarial_pricing_reserving",
        "fact_quant_hpc_003",
        "fact_engineering_platform_001",
        "fact_engineering_platform_003",
        "fact_engineering_platform_004",
        "fact_engineering_platform_006",
        "fact_exec_001",
        "fact_slalom_009",
        "fact_slalom_010",
        "fact_solutions_001",
        "fact_solutions_002",
        "reb_unify_agentic_platform_architecture",
        "reb_slalom_nextgen_ai_solutions",
        "reb_insurtech_regulated_aws_control_implementation",
        "skill_credit_adjudication_default_risk",
        "skill_governed_agentic_systems_architecture",
        "skill_audit_grade_observability",
        "skill_confidence_based_escalation",
        "skill_fail_closed_gate_semantics",
    }

    for bid in (
        "ccb_agentic_platforms",
        "ccb_retrieval_context_engineering",
        "ccb_llmops_reliability",
        "ccb_partner_applied_ai_architecture",
        "ccb_engineering_leadership",
    ):
        picked = _bundle_direct_allowed_fallback_ids(
            bid,
            {"graph_skill_node_ids": []},
            allowed=allowed_ids,
            fallback_allowed_facts=sorted(allowed_ids),
            forbidden_partner_fids={"reb_insurtech_regulated_aws_control_implementation"},
        )
        assert picked, f"expected non-empty fallback IDs for {bid}"
        assert "exp_early_career_001" not in picked
        assert "fact_quant_act_002" not in picked

    broken_cats = [
        {
            "competency_bundle_id": "ccb_agentic_platforms",
            "category_label": "Governed Agentic AI Platform Architecture",
            "source_fact_ids": ["exp_early_career_001", "fact_quant_act_002"],
            "terms": [
                {"text": "Governed multi-agent orchestration control planes", "source_fact_id": "exp_early_career_001", "source_fact_ids": ["exp_early_career_001", "fact_quant_act_002"]},
                {"text": "Policy-bound runtime execution for autonomous agents", "source_fact_id": "exp_early_career_001", "source_fact_ids": ["exp_early_career_001"]},
            ],
        },
        {
            "competency_bundle_id": "ccb_retrieval_context_engineering",
            "category_label": "Enterprise ML, Data Science & Knowledge Systems",
            "source_fact_ids": ["exp_early_career_001", "fact_quant_act_002"],
            "terms": [
                {"text": "Dynamic risk profiling and underwriting ML", "source_fact_id": "skill_credit_adjudication_default_risk", "source_fact_ids": ["skill_credit_adjudication_default_risk"]},
                {"text": "Evidence-grounded AI decision support workflows", "source_fact_id": "exp_early_career_001", "source_fact_ids": ["exp_early_career_001", "fact_quant_act_002"]},
            ],
        },
        {
            "competency_bundle_id": "ccb_llmops_reliability",
            "category_label": "AI Evaluation, Observability & Production Reliability",
            "source_fact_ids": ["exp_early_career_001", "reb_early_career_actuarial_pricing_reserving"],
            "terms": [
                {"text": "Fail-closed quality gates and schema enforcement", "source_fact_id": "exp_early_career_001", "source_fact_ids": ["exp_early_career_001"]},
                {"text": "Confidence-calibrated human oversight and escalation", "source_fact_id": "exp_early_career_001", "source_fact_ids": ["exp_early_career_001"]},
                {"text": "Production reliability for autonomous workflows", "source_fact_id": "reb_early_career_actuarial_pricing_reserving", "source_fact_ids": ["reb_early_career_actuarial_pricing_reserving"]},
            ],
        },
        {
            "competency_bundle_id": "ccb_partner_applied_ai_architecture",
            "category_label": "Commercial AI Delivery & Business Impact",
            "source_fact_ids": ["exp_early_career_001", "reb_insurtech_regulated_aws_control_implementation"],
            "terms": [
                {"text": "Financial-services AI and analytics solution delivery", "source_fact_id": "exp_early_career_001", "source_fact_ids": ["exp_early_career_001"]},
                {"text": "Value-modeled AI product lifecycle and ROI", "source_fact_id": "reb_insurtech_regulated_aws_control_implementation", "source_fact_ids": ["reb_insurtech_regulated_aws_control_implementation"]},
            ],
        },
    ]
    sanitized = _sanitize_categories_for_judge_packet(
        broken_cats,
        allowed_fact_packet={"allowed_fact_ids": sorted(allowed_ids), "facts": []},
        target_role_profile="insurance_agentic_ai",
    )
    for cat in sanitized:
        assert "exp_early_career_001" not in cat["source_fact_ids"]
        assert "fact_quant_act_002" not in cat["source_fact_ids"]
        assert "reb_early_career_actuarial_pricing_reserving" not in cat["source_fact_ids"]
        for term in cat["terms"]:
            assert term["source_fact_id"] not in {
                "exp_early_career_001",
                "fact_quant_act_002",
                "reb_early_career_actuarial_pricing_reserving",
                "reb_insurtech_regulated_aws_control_implementation",
            }

    comp_pa_src = (
        REPO_ROOT / "resume_graph_engine" / "src" / "apps_rg" / "runtime" / "sections" / "competencies_pa.py"
    ).read_text(encoding="utf-8")
    repair_src = (
        REPO_ROOT / "resume_graph_engine" / "src" / "apps_rg" / "runtime" / "sections" / "ExecutiveVoiceRepairAgent.py"
    ).read_text(encoding="utf-8")
    assert "supervisory governance" in comp_pa_src
    assert "supervisory governance" in repair_src


# ---------------------------------------------------------------------------
# Wave 21: Cold-Start Regression & Polish Closer
# ---------------------------------------------------------------------------


def test_wave21_unify_bullets_audit_proof_outcome_preserves_5_of_5_slots(
    tmp_path: Path,
) -> None:
    """Wave 21 Fix 1: bul_unify_001 with replayable audit proof bundles passes evidence density,
    keeps all 5 allocated Unify slots through strict pool selection, and passes X2 bullet count +
    claim ledger coverage on a non-partner NYL-style target."""
    from apps_rg.runtime.judges.bullet_pool_claude_selector import (
        run_claude_bullet_pool_selection,
    )
    from apps_rg.runtime.reasoning.bullet_lane_self_consistency import SelfConsistencyPath
    from apps_rg.runtime.validators.bullet_quality_floor_x2 import (
        check_experience_bullet_evidence_density,
    )

    unify_001_text = (
        "Delivered a policy-gated agent execution surface for governed enterprise AI workflows "
        "across regulated financial deployments by architecting multi-agent orchestration contracts, "
        "GraphRAG context-pack grounding, and human override escalation paths that produce "
        "replayable audit proof bundles."
    )
    density = check_experience_bullet_evidence_density("bul_unify_001", unify_001_text)
    assert density.passed is True, density.failure_reason
    assert "outcome_signal" in density.signals

    # Capability-only bullet without any business/audit outcome must still fail.
    weak_density = check_experience_bullet_evidence_density(
        "bul_unify_001",
        "Built a multi-agent orchestration framework for enterprise AI workflows.",
    )
    assert weak_density.passed is False
    assert "business_or_delivery_outcome" in (weak_density.failure_reason or "")

    required_ids = (
        "bul_unify_001",
        "bul_unify_002",
        "bul_unify_003",
        "bul_unify_005",
        "bul_unify_006",
    )
    five_bullets = [
        {
            "bullet_id": "bul_unify_001",
            "bullet_text": unify_001_text,
            "source_fact_ids": ["bul_unify_001", "fact_engineering_platform_001"],
        },
        {
            "bullet_id": "bul_unify_002",
            "bullet_text": (
                "Compressed lab-to-production AI deployment cycles from six months to three weeks "
                "by standardizing managed workflow orchestration across intake, validation, and "
                "monitoring governance with deterministic auditability."
            ),
            "source_fact_ids": ["bul_unify_002", "fact_engineering_platform_004"],
        },
        {
            "bullet_id": "bul_unify_003",
            "bullet_text": (
                "Eliminated silent runtime regressions and established audit-grade runtime "
                "observability coverage for regulated AI workflows through evaluation gates and "
                "rollback controls that protect production release stability."
            ),
            "source_fact_ids": ["bul_unify_003", "fact_engineering_platform_003"],
        },
        {
            "bullet_id": "bul_unify_005",
            "bullet_text": (
                "Delivered 20% gross margin expansion across enterprise lines of business by "
                "establishing an operating model for agentic AI that converted bespoke client "
                "engagements into reusable platform services."
            ),
            "source_fact_ids": ["bul_unify_005", "fact_engineering_platform_006"],
        },
        {
            "bullet_id": "bul_unify_006",
            "bullet_text": (
                "Achieved a 30% upsell increase via cloud and streaming vendor co-sell bundling "
                "after building a global AI channel program with joint analytics frameworks."
            ),
            "source_fact_ids": ["bul_unify_006", "fact_partnerships_gtm_001"],
        },
    ]
    claim_ledger = [
        {"claim_text": b["bullet_text"], "source_fact_ids": list(b["source_fact_ids"])}
        for b in five_bullets
    ]
    allowed_ids = [fid for b in five_bullets for fid in b["source_fact_ids"]]
    paths = [
        SelfConsistencyPath(
            0,
            0.25,
            "REAL_LLM",
            "",
            {"bullets": five_bullets, "claim_ledger": claim_ledger},
            "",
            None,
        ),
        SelfConsistencyPath(
            1,
            0.35,
            "REAL_LLM",
            "",
            {"bullets": five_bullets, "claim_ledger": claim_ledger},
            "",
            None,
        ),
    ]
    pool = run_claude_bullet_pool_selection(
        section_id="unify_bullets",
        slot_kind="bullets",
        paths=paths,
        required_bullet_ids=required_ids,
        targeting_context={
            "allowed_fact_ids": allowed_ids,
            "selector_requires_valid_candidates": True,
        },
        artifact_dir=tmp_path,
        mode="mocked",
    )
    selected_ids = tuple(b["bullet_id"] for b in pool.merged_parsed["bullets"])
    assert selected_ids == required_ids
    assert len(selected_ids) == 5
    validity = json.loads(
        (tmp_path / "bullet_pool_candidate_validity.json").read_text(encoding="utf-8")
    )
    assert all(p["eligible_bullet_count"] == 5 for p in validity["paths"])

    # Verify non-partner NYL JD + briefing graph selection preserves 5/5 Unify slots.
    from apps_rg.runtime.sections.graph_role_episode_selector import (
        build_selected_graph_evidence_plan_for_section,
    )
    from apps_rg.runtime.validators.unify_bullets_x2 import run_unify_bullets_x2_gates

    plan, _ordered_ids, _allowed_set = build_selected_graph_evidence_plan_for_section(
        repo_root=REPO_ROOT / "resume_graph_engine" / "src",
        section_id="unify_bullets",
        target_role="VP, Head of Artificial Intelligence",
        jd_text=(
            "Lead enterprise AI strategy, agentic AI platform architecture, regulated insurance "
            "model governance, and production MLOps across life insurance lines of business."
        ),
        briefing_text=(
            "Internal enterprise AI leadership mandate at a mutual life insurer. "
            "Partner co-sell and external software channel motions are not central."
        ),
    )
    slot_bundle_map = plan.get("unify_bullet_slot_bundle_map_resolved") or {}
    assert len(slot_bundle_map) >= 5
    assert "bul_unify_001" in slot_bundle_map
    unify_roots = (plan.get("selected_employer_roots") or {}).get("unify") or []
    assert len(unify_roots) >= 5

    selected_plan = {
        "facts": [{"fact_id": bid} for bid in required_ids],
        "allocation_assignments": [
            {"section_id": "unify_bullets", "claim_unit_id": f"unify_bullets:{bid}"}
            for bid in required_ids
        ],
    }
    x2_gates = run_unify_bullets_x2_gates(
        bullets=pool.merged_parsed["bullets"],
        claim_ledger=claim_ledger,
        jd_text="Lead enterprise AI strategy and production MLOps.",
        runtime_generation_status="REAL_LLM",
        x1d_judges=[],
        parsed_output={
            "bullets": pool.merged_parsed["bullets"],
            "claim_ledger": claim_ledger,
            "selected_fact_plan": selected_plan,
        },
        allowed_fact_ids=set(allowed_ids),
        runtime_payload={"selected_fact_plan": selected_plan},
    )
    gates_by_id = {g.gate_id: g for g in x2_gates}
    assert gates_by_id["x2_unify_bullet_count_6"].pass_ is True
    assert gates_by_id["x2_claim_ledger_coverage_100"].pass_ is True
    assert gates_by_id["x2_experience_bullet_evidence_density_required"].pass_ is True


def test_wave21_ibm_narrative_non_cosell_themes_mechanisms_and_opener_exclusion() -> None:
    """Wave 21 Fix 2: ibm_narrative PA excludes companion opening verbs and hardcoded BI/NLP
    examples when companion bullets cover ML decision support, AWS/hybrid-cloud, and DevSecOps;
    X2 theme coverage maps Wave 20 non-co-sell roots cleanly while still catching absent BI/NLP."""
    from apps_rg.runtime.sections.ibm_narrative_pa import (
        _companion_opening_verbs,
        _theme_budget_block,
        _u0,
    )
    from apps_rg.runtime.validators.ibm_narrative_x2 import (
        ibm_narrative_material_fact_ids_for_sentence,
        ibm_narrative_mechanism_support_observation,
    )

    companion_text = (
        "- bul_ibm_001: Directed enterprise ML-enabled decision support across regulated banking "
        "and insurance portfolios, compressing CCAR stress-test cycles on containerized HPC workflows.\n"
        "- bul_ibm_002: Drove AWS cloud modernization architecture across regulated enterprise "
        "accounts with predictive ML decision frameworks for executive sponsors.\n"
        "- bul_ibm_003: Architected DevSecOps release resilience frameworks and automated CI/CD "
        "security release-gate scanning across multi-tenant hybrid-cloud platforms sustaining 99.9% uptime."
    )
    assert _companion_opening_verbs(companion_text) == ["architected", "directed", "drove"]

    budget_block = _theme_budget_block(companion_text)
    assert "FORBIDDEN COMPANION OPENERS" in budget_block
    assert "Directed" in budget_block and "Drove" in budget_block and "Architected" in budget_block
    assert "Directed regulated banking and insurance cloud modernization" not in budget_block
    assert "NEVER inject ungrounded mechanisms" in budget_block

    u0_text = _u0(companion_text)
    assert "NEVER start with any companion bullet opening verb" in u0_text
    assert "pairing AWS cloud modernization and executive BI advisory" not in u0_text

    # Wave 20 non-co-sell companion bullets WITHOUT literal 'modernization' (hybrid-cloud + DevSecOps)
    companion_no_modernization_word = (
        "- bul_ibm_001: Directed enterprise ML-enabled decision support across regulated banking and insurance portfolios.\n"
        "- bul_ibm_002: Drove AWS Partner solution architecture across portfolio accounts using ML frameworks.\n"
        "- bul_ibm_003: Architected DevSecOps release resilience across multi-tenant hybrid-cloud platforms."
    )
    good_narrative = (
        "Stewarded client and practice leadership across regulated banking and insurance accounts "
        "at IBM, uniting AWS hybrid-cloud modernization, ML decision support, and DevSecOps release "
        "resilience for enterprise transformation."
    )
    themes = ibm_narrative_material_fact_ids_for_sentence(
        good_narrative, companion_no_modernization_word
    )
    assert not any(t.startswith("unsupported_companion_theme:") for t in themes), themes

    ledger = [
        {"claim_text": good_narrative, "source_fact_ids": ["bul_ibm_001", "bul_ibm_002"]},
        {"claim_text": "and DevSecOps release resilience", "source_fact_ids": ["bul_ibm_003"]},
    ]
    mech_ok = ibm_narrative_mechanism_support_observation(
        good_narrative, ledger, companion_no_modernization_word
    )
    assert mech_ok["unsupported_mechanisms"] == []

    # Absent mechanisms (bi, nlp) must still be caught deterministically.
    bad_narrative = (
        "Stewarded regulated banking accounts at IBM, pairing executive BI advisory with NLP decision support."
    )
    mech_bad = ibm_narrative_mechanism_support_observation(
        bad_narrative, ledger, companion_no_modernization_word
    )
    assert set(mech_bad["unsupported_mechanisms"]) >= {"bi", "nlp"}


def test_wave21_insurtech_bullet3_founded_verb_and_evidence_density_repair() -> None:
    """Wave 21 Fix 3: 'Founded'/'Co-founded' are strong action verbs in SSOT, founder bullets
    with AWS modernization + carrier conversion outcomes pass evidence density, and thin
    fallback bullets repair cleanly via _ROLE_EPISODE_EVIDENCE_DENSITY_REPAIRS."""
    from apps_rg.runtime.contracts.prompt_validator_vocab_ssot import (
        EXPERIENCE_STRONG_ACTION_VERBS,
        NARRATIVE_STRONG_VERBS,
    )
    from apps_rg.runtime.sections.role_episode.bullet_normalization import (
        _repair_role_episode_bullet_evidence_density,
    )
    from apps_rg.runtime.validators.bullet_quality_floor_x2 import (
        check_experience_bullet_evidence_density,
    )

    for verb in ("founded", "co-founded", "cofounded"):
        assert verb in EXPERIENCE_STRONG_ACTION_VERBS
        assert verb in NARRATIVE_STRONG_VERBS

    rich_founder_bullet = (
        "Founded a cloud-native engineering firm around early insurer AWS modernization demand "
        "that turned greenfield cloud-analytics concepts into contracted modernization programs "
        "at a 62% pilot-to-paid conversion rate (5 of 8 regional P&C carrier architecture assessments converted)."
    )
    res_rich = check_experience_bullet_evidence_density("bul_insurtech_003", rich_founder_bullet)
    assert res_rich.passed is True, res_rich.failure_reason
    assert "strong_verb:founded" in res_rich.signals

    # Thin 12-word bullet without outcome must still fail density gate, then repair cleanly.
    thin_founder_bullet = (
        "Founded and shaped a cloud-native engineering firm around early insurer AWS modernization demand."
    )
    res_thin = check_experience_bullet_evidence_density("bul_insurtech_003", thin_founder_bullet)
    assert res_thin.passed is False
    assert "business_or_delivery_outcome" in (res_thin.failure_reason or "")

    repaired, repairs = _repair_role_episode_bullet_evidence_density(
        [
            {
                "bullet_id": "bul_insurtech_003",
                "bullet_text": thin_founder_bullet,
                "source_fact_ids": ["bul_insurtech_003"],
            }
        ],
        facts=[
            {
                "fact_id": "bul_insurtech_003",
                "role_episode_bundle_id": "reb_insurtech_founder_led_market_creation",
            }
        ],
    )
    assert len(repairs) == 1
    res_repaired = check_experience_bullet_evidence_density(
        "bul_insurtech_003", repaired[0]["bullet_text"]
    )
    assert res_repaired.passed is True, res_repaired.failure_reason
    assert "62%" in repaired[0]["bullet_text"]


def test_wave21_slalom_narrative_anti_keyword_dump_header_grounding_and_420s_timeout() -> None:
    """Wave 21 Fix 4: slalom_narrative forbids comma-stacked keyword dumps and unexpanded
    SOW/HITL acronyms, wires canonical role_header into prompt and judge allowed_fact_packet,
    and raises ide_cli judge timeout to 420s across x1d_ide_cli and both provider_profiles.yaml."""
    from apps_rg.runtime.judges.x1d_ide_cli import DEFAULT_JUDGE_TIMEOUT_S, _timeout_s
    from apps_rg.runtime.sections.role_episode.lane_config import _ROLE_LANES
    from apps_rg.runtime.sections.role_episode.prompt_compiler import _compiled_prompt

    slalom_tpl = (
        REPO_ROOT
        / "resume_graph_engine"
        / "src"
        / "apps_rg"
        / "prompt_assembly"
        / "templates"
        / "slalom_narrative_v1.yaml"
    ).read_text(encoding="utf-8")
    assert "Anchored the Senior Director remit for" in slalom_tpl
    assert "unexpanded acronyms" in slalom_tpl
    assert "statement-of-work" in slalom_tpl
    assert "regulated model governance and HITL controls" not in slalom_tpl

    compiled = _compiled_prompt(
        _ROLE_LANES["slalom_narrative"],
        {
            "slalom_header": {
                "employer": "Slalom",
                "title": "Senior Director",
                "start_date": "2026-06",
                "end_date": "present",
            },
            "selected_fact_plan": {
                "facts": [{"fact_id": "reb_slalom_nextgen_ai_solutions", "claim_text": "test"}]
            },
            "allowed_fact_ids": ["reb_slalom_nextgen_ai_solutions"],
            "proof_pool_metadata": {"role_episode_bundle_consumption": True, "role_episode_bundles": []},
        },
    )
    assert "title=Senior Director; employer=Slalom; dates=2026-06 to present" in compiled
    assert "comma-stacked keyword list" in compiled
    assert "unexpanded acronyms" in compiled
    assert "regulated-enterprise model governance and HITL controls" not in compiled

    ingress_src = (
        REPO_ROOT
        / "resume_graph_engine"
        / "src"
        / "apps_rg"
        / "runtime"
        / "sections"
        / "role_episode"
        / "lane_ingress.py"
    ).read_text(encoding="utf-8")
    assert "runtime_payload[cfg.header_key] = parent_attr(\"_role_header\", _role_header)" in ingress_src

    x2_src = (
        REPO_ROOT
        / "resume_graph_engine"
        / "src"
        / "apps_rg"
        / "runtime"
        / "sections"
        / "role_episode"
        / "x2_gates.py"
    ).read_text(encoding="utf-8")
    assert '"role_header": dict(l2[cfg.header_key])' in x2_src

    root_cfg = (REPO_ROOT / "config" / "provider_profiles.yaml").read_text(encoding="utf-8")
    app_cfg = (
        REPO_ROOT / "resume_graph_engine" / "src" / "apps_rg" / "config" / "provider_profiles.yaml"
    ).read_text(encoding="utf-8")
    assert root_cfg == app_cfg
    parsed_cfg = yaml.safe_load(app_cfg)
    assert DEFAULT_JUDGE_TIMEOUT_S == 420
    assert parsed_cfg["ide_cli_judging"]["timeout_seconds"] == 420
    assert parsed_cfg["ide_cli_judging"]["coherence_timeout_seconds"] == 480
    assert _timeout_s(section_id="competencies", reasoning_effort="medium") == 420


def test_wave22_competencies_no_licensing_gtm_board_or_datascience_stretch() -> None:
    """Wave 22 regression guard against all 3 cold-start competencies gemini_pro vetoes:
    1. Bans vendor GTM / licensing / alliance / monetization leakage ('licensing expansion',
       'hyperscaler alliance', 'monetization', 'co-sell', 'vendor licensing') in non-partner
       ccb_partner_applied_ai_architecture (including allocated terms while preserving
       allocation_claim_unit_id and bound source_fact_id) and replaces with verified internal
       enterprise AI delivery / value-realization terms backed by allowed facts.
    2. Renames non-partner headers cleanly to 'Enterprise AI, Analytics & Knowledge Systems'
       (zero 'Data Science' stretch) and 'Cloud Architecture, Streaming & High-Performance Compute'
       (zero unverified cloud Security header).
    3. Bans unverified 'board-level' / 'board technology vision' claims unless explicitly present
       in c0_proof_blob, replacing deterministically with 'Executive AI strategy and platform delivery'
       backed by verified leadership facts, and aligns misbound ecosystem/partner citations in the
       judge packet.
    """
    import copy

    from apps_rg.runtime.c0.competencies_graph_authority import (
        reconcile_competencies_allocation_claim_units,
    )
    from apps_rg.runtime.judges.competencies_x1d import (
        _competencies_display_text,
        _sanitize_categories_for_judge_packet,
    )
    from apps_rg.runtime.reasoning.competencies_graph_pool import (
        has_non_partner_advisory_leak,
        has_ungrounded_board_level_claim,
        preserve_allocated_competency_terms_in_merged,
        sanitize_repaired_competencies_categories,
    )
    from apps_rg.runtime.sections import ExecutiveVoiceRepairAgent, competencies_pa
    from apps_rg.runtime.sections.competencies_rigor import (
        check_competencies_approved_category_labels,
        check_competencies_keyword_repetition_limit,
    )
    from apps_rg.runtime.validators.competencies_quality_x2 import (
        check_required_capability_families_covered,
    )

    # 1. Detector unit checks
    for leaked in (
        "Enterprise licensing expansion and commercialization",
        "Scalable AI productization and licensing expansion",
        "Hyperscaler alliance execution and commercial scaling",
        "AI platform commercialization and licensing expansion",
        "Productized enterprise AI adoption and monetization",
        "Partner co-sell and vendor licensing expansion",
    ):
        assert has_non_partner_advisory_leak(leaked) is True, leaked
    for clean in (
        "Commercial AI productization and enterprise delivery",
        "Enterprise AI operating model and margin expansion",
        "Reusable business-line AI platform adoption",
        "Enterprise AI solution roadmaps and adoption",
    ):
        assert has_non_partner_advisory_leak(clean) is False, clean

    assert has_ungrounded_board_level_claim("Board-level technology vision and delivery execution") is True
    assert has_ungrounded_board_level_claim("Board technology vision and delivery execution") is True
    assert (
        has_ungrounded_board_level_claim(
            "Board-level technology vision and delivery execution",
            c0_proof_blob="Delivered board-level technology vision for Fortune 100 carrier.",
        )
        is False
    )
    assert has_ungrounded_board_level_claim("Executive AI strategy and platform delivery") is False

    # 2. Exact cold-start full_resume_3035b45d35a6 Call 3 shape with all 3 defects + misbound citations
    allowed_ids = {
        "exp_early_career_001",
        "exp_ey_001",
        "exp_insurtech_001",
        "fact_engineering_platform_001",
        "fact_engineering_platform_003",
        "fact_engineering_platform_004",
        "fact_engineering_platform_006",
        "fact_exec_001",
        "fact_insurance_liabilities_001",
        "fact_insurtech_aws_001",
        "fact_partnerships_gtm_004",
        "fact_slalom_004",
        "fact_slalom_009",
        "fact_slalom_010",
        "fact_solutions_001",
        "fact_solutions_002",
        "reb_early_career_actuarial_pricing_reserving",
        "reb_early_career_credentials_quantitative_pedigree",
        "reb_early_career_stochastic_capital_hpc",
        "reb_ey_erm_risk_governance",
        "reb_insurtech_founder_led_market_creation",
        "reb_insurtech_insurance_data_bi_decisioning",
        "reb_slalom_ecosystem_accelerators",
        "reb_slalom_governed_runtime_scaling",
        "reb_slalom_nextgen_ai_solutions",
        "reb_unify_agentic_platform_architecture",
        "reb_unify_hyperscaler_joint_solution_architecture",
        "skill_audit_grade_observability",
        "skill_capital_pricing_actuarial",
        "skill_credit_adjudication_default_risk",
        "skill_graph_aware_relationship_grounding",
        "skill_insurance_liabilities_insurance_liabilities",
        "skill_partner_alliance_gtm_execution",
        "skill_reusable_agentic_platform_architecture",
        "skill_risk_model_risk",
        "skill_sr_insurtech_cto_it_enablement",
        "skill_svp_it_strategy_innovation",
        "skill_underwriting_analytics_enablement",
    }
    alloc_8 = [
        {"section_id": "competencies", "claim_unit_id": "competencies:skill:01", "skill_id": "skill_underwriting_analytics_enablement", "fact_id": "fact_insurtech_aws_001", "root_id": "reb_insurtech_insurance_data_bi_decisioning"},
        {"section_id": "competencies", "claim_unit_id": "competencies:skill:02", "skill_id": "skill_credit_adjudication_default_risk", "fact_id": "exp_ey_001", "root_id": "reb_ey_erm_risk_governance"},
        {"section_id": "competencies", "claim_unit_id": "competencies:skill:03", "skill_id": "skill_partner_alliance_gtm_execution", "fact_id": "fact_partnerships_gtm_004", "root_id": "reb_unify_hyperscaler_joint_solution_architecture"},
        {"section_id": "competencies", "claim_unit_id": "competencies:skill:04", "skill_id": "skill_reusable_agentic_platform_architecture", "fact_id": "fact_slalom_004", "root_id": "reb_slalom_ecosystem_accelerators"},
        {"section_id": "competencies", "claim_unit_id": "competencies:skill:05", "skill_id": "skill_insurance_liabilities_insurance_liabilities", "fact_id": "fact_insurance_liabilities_001", "root_id": "reb_early_career_actuarial_pricing_reserving"},
        {"section_id": "competencies", "claim_unit_id": "competencies:skill:06", "skill_id": "skill_capital_pricing_actuarial", "fact_id": "exp_early_career_001", "root_id": "reb_early_career_credentials_quantitative_pedigree"},
        {"section_id": "competencies", "claim_unit_id": "competencies:skill:07", "skill_id": "skill_risk_model_risk", "fact_id": "exp_early_career_001", "root_id": "reb_early_career_stochastic_capital_hpc"},
        {"section_id": "competencies", "claim_unit_id": "competencies:skill:08", "skill_id": "skill_sr_insurtech_cto_it_enablement", "fact_id": "exp_insurtech_001", "root_id": "reb_insurtech_founder_led_market_creation"},
    ]
    call3_cats = [
        {
            "category_id": "ai_platform_leadership",
            "category_label": "AI Platform Leadership",
            "competency_bundle_id": "ccb_agentic_platforms",
            "source_fact_ids": ["fact_slalom_004"],
            "terms": [
                {"text": "Reusable agentic platform architecture and accelerators", "allocation_claim_unit_id": "competencies:skill:04", "source_skill_ids": ["skill_reusable_agentic_platform_architecture"], "source_fact_id": "fact_slalom_004", "source_fact_ids": ["fact_slalom_004"]},
                {"text": "Governed multi-agent orchestration control plane design", "source_fact_id": "reb_slalom_ecosystem_accelerators", "source_fact_ids": ["reb_slalom_ecosystem_accelerators"]},
                {"text": "Policy-bound autonomous workflow routing across systems", "source_fact_id": "reb_slalom_ecosystem_accelerators", "source_fact_ids": ["reb_slalom_ecosystem_accelerators"]},
            ],
        },
        {
            "category_id": "governance_risk_compliance",
            "category_label": "Governance, Risk & Compliance",
            "competency_bundle_id": "ccb_runtime_governance",
            "source_fact_ids": ["exp_ey_001", "exp_early_career_001", "reb_ey_erm_risk_governance"],
            "terms": [
                {"text": "Credit adjudication controls and default oversight", "allocation_claim_unit_id": "competencies:skill:02", "source_skill_ids": ["skill_credit_adjudication_default_risk"], "source_fact_id": "exp_ey_001", "source_fact_ids": ["exp_ey_001"]},
                {"text": "Model risk governance and scenario discipline", "allocation_claim_unit_id": "competencies:skill:07", "source_skill_ids": ["skill_risk_model_risk"], "source_fact_id": "exp_early_career_001", "source_fact_ids": ["exp_early_career_001"]},
                {"text": "BCBS 239 three-lines-of-defense auditable accountability standards", "source_fact_id": "reb_ey_erm_risk_governance", "source_fact_ids": ["reb_ey_erm_risk_governance"]},
            ],
        },
        {
            "category_id": "data_analytics_modernization",
            "category_label": "Data & Analytics Modernization",
            "competency_bundle_id": "ccb_distributed_systems_engineering",
            "source_fact_ids": ["fact_insurtech_aws_001", "exp_insurtech_001", "reb_early_career_stochastic_capital_hpc"],
            "terms": [
                {"text": "Underwriting analytics enablement and pricing support", "allocation_claim_unit_id": "competencies:skill:01", "source_skill_ids": ["skill_underwriting_analytics_enablement"], "source_fact_id": "fact_insurtech_aws_001", "source_fact_ids": ["fact_insurtech_aws_001"]},
                {"text": "Cloud-native engineering modernization for regulated insurers", "allocation_claim_unit_id": "competencies:skill:08", "source_skill_ids": ["skill_sr_insurtech_cto_it_enablement"], "source_fact_id": "exp_insurtech_001", "source_fact_ids": ["exp_insurtech_001"]},
                {"text": "High-performance compute stochastic valuation framework scaling", "source_fact_id": "reb_early_career_stochastic_capital_hpc", "source_fact_ids": ["reb_early_career_stochastic_capital_hpc"]},
            ],
        },
        {
            "category_id": "tech_strategy_innovation",
            "category_label": "Technology Strategy & Innovation",
            "competency_bundle_id": "ccb_retrieval_context_engineering",
            "source_fact_ids": ["fact_insurtech_aws_001", "reb_slalom_ecosystem_accelerators"],
            "terms": [
                {"text": "Context-aware enterprise knowledge graph architecture design", "source_fact_id": "fact_insurtech_aws_001", "source_fact_ids": ["fact_insurtech_aws_001", "fact_slalom_004", "reb_slalom_ecosystem_accelerators"]},
                {"text": "Evidence-grounded decision support and workflow synthesis", "source_fact_id": "reb_slalom_ecosystem_accelerators", "source_fact_ids": ["reb_slalom_ecosystem_accelerators"]},
                {"text": "Real-time ingestion and business intelligence decisioning", "source_fact_id": "reb_insurtech_insurance_data_bi_decisioning", "source_fact_ids": ["reb_insurtech_insurance_data_bi_decisioning"]},
            ],
        },
        {
            "category_id": "engineering_delivery_leadership",
            "category_label": "Engineering & Delivery Leadership",
            "competency_bundle_id": "ccb_engineering_leadership",
            "source_fact_ids": ["reb_slalom_ecosystem_accelerators"],
            "terms": [
                {"text": "Executive AI strategy and operating transformation", "source_fact_id": "reb_slalom_ecosystem_accelerators", "source_fact_ids": ["reb_slalom_ecosystem_accelerators"]},
                {"text": "Scaling applied machine learning engineering organizations", "source_fact_id": "reb_slalom_ecosystem_accelerators", "source_fact_ids": ["reb_slalom_ecosystem_accelerators"]},
                {"text": "Board-level technology vision and delivery execution", "source_fact_id": "reb_slalom_ecosystem_accelerators", "source_fact_ids": ["reb_slalom_ecosystem_accelerators"]},
            ],
        },
        {
            "category_id": "llmops_reliability",
            "category_label": "LLMOps & Reliability",
            "competency_bundle_id": "ccb_llmops_reliability",
            "source_fact_ids": ["reb_slalom_ecosystem_accelerators"],
            "terms": [
                {"text": "Audit-ready observability and telemetry for workflows", "source_fact_id": "reb_slalom_ecosystem_accelerators", "source_fact_ids": ["reb_slalom_ecosystem_accelerators"]},
                {"text": "Automated quality assurance and schema validation", "source_fact_id": "reb_slalom_ecosystem_accelerators", "source_fact_ids": ["reb_slalom_ecosystem_accelerators"]},
                {"text": "Fail-closed resilience controls for production lifecycles", "source_fact_id": "reb_slalom_ecosystem_accelerators", "source_fact_ids": ["reb_slalom_ecosystem_accelerators"]},
            ],
        },
        {
            "category_id": "commercial_operating_impact",
            "category_label": "Commercial & Operating Impact",
            "competency_bundle_id": "ccb_platform_productization",
            "source_fact_ids": ["fact_insurance_liabilities_001", "exp_early_career_001"],
            "terms": [
                {"text": "Actuarial pricing, statutory reserving, and liabilities", "allocation_claim_unit_id": "competencies:skill:05", "source_skill_ids": ["skill_insurance_liabilities_insurance_liabilities"], "source_fact_id": "fact_insurance_liabilities_001", "source_fact_ids": ["fact_insurance_liabilities_001"]},
                {"text": "Quantitative capital adequacy and solvency modeling", "allocation_claim_unit_id": "competencies:skill:06", "source_skill_ids": ["skill_capital_pricing_actuarial"], "source_fact_id": "exp_early_career_001", "source_fact_ids": ["exp_early_career_001"]},
                {"text": "Embedded-option valuation across life and annuity", "source_fact_id": "reb_slalom_ecosystem_accelerators", "source_fact_ids": ["reb_slalom_ecosystem_accelerators"]},
            ],
        },
        {
            "category_id": "cloud_partner_ecosystems",
            "category_label": "Cloud & Partner Ecosystems",
            "competency_bundle_id": "ccb_partner_applied_ai_architecture",
            "source_fact_ids": ["fact_partnerships_gtm_004", "reb_unify_hyperscaler_joint_solution_architecture"],
            "terms": [
                {"text": "Hyperscaler alliance execution and commercial scaling", "allocation_claim_unit_id": "competencies:skill:03", "source_skill_ids": ["skill_partner_alliance_gtm_execution"], "source_fact_id": "fact_partnerships_gtm_004", "source_fact_ids": ["fact_partnerships_gtm_004"]},
                {"text": "AI platform commercialization and licensing expansion", "source_fact_id": "reb_unify_hyperscaler_joint_solution_architecture", "source_fact_ids": ["reb_unify_hyperscaler_joint_solution_architecture"]},
                {"text": "Productized enterprise AI adoption and monetization", "source_fact_id": "reb_unify_hyperscaler_joint_solution_architecture", "source_fact_ids": ["reb_unify_hyperscaler_joint_solution_architecture"]},
            ],
        },
    ]

    merged = preserve_allocated_competency_terms_in_merged(
        [],
        {"categories": copy.deepcopy(call3_cats), "competencies": copy.deepcopy(call3_cats)},
        allowed_fact_ids=allowed_ids,
        allocation_assignments=alloc_8,
        target_role_profile="insurance_agentic_ai",
        c0_proof_blob="Partnered with C-suite executives to align AI, analytics, cloud, risk, and financial strategies.",
    )
    by_bid = {c["competency_bundle_id"]: c for c in merged["competencies"]}

    # Header renames verified, keeping only the facets the category's own terms back
    assert by_bid["ccb_retrieval_context_engineering"]["resume_display_label"] == "Knowledge Systems"
    assert by_bid["ccb_distributed_systems_engineering"]["resume_display_label"] == "Cloud Architecture & High-Performance Compute"

    # Zero vendor GTM / licensing / alliance / monetization leaks in ccb_partner_applied_ai_architecture
    partner_terms = by_bid["ccb_partner_applied_ai_architecture"]["terms"]
    for t in partner_terms:
        assert not has_non_partner_advisory_leak(t["text"]), t["text"]
    alloc_t = next(t for t in partner_terms if t.get("allocation_claim_unit_id") == "competencies:skill:03")
    assert alloc_t["source_fact_id"] == "fact_partnerships_gtm_004"
    non_alloc_partner_fids = {
        t["source_fact_id"] for t in partner_terms if not t.get("allocation_claim_unit_id")
    }
    assert non_alloc_partner_fids.issubset({"fact_engineering_platform_006", "reb_slalom_nextgen_ai_solutions", "fact_solutions_001", "fact_solutions_002", "fact_engineering_platform_004"}), non_alloc_partner_fids

    # Zero board-level claim in ccb_engineering_leadership; replaced with verified executive leadership fact
    lead_terms = by_bid["ccb_engineering_leadership"]["terms"]
    for t in lead_terms:
        assert not has_ungrounded_board_level_claim(t["text"]), t["text"]
    assert any("Executive AI strategy and platform delivery" == t["text"] for t in lead_terms), lead_terms
    replaced_exec = next(t for t in lead_terms if t["text"] == "Executive AI strategy and platform delivery")
    assert replaced_exec["source_fact_id"] in {"fact_exec_001", "skill_svp_it_strategy_innovation", "fact_engineering_platform_006"}

    # All X2 invariants + 8/8 allocation parity hold
    ok_lbl, err_lbl = check_competencies_approved_category_labels(merged["competencies"])
    assert ok_lbl is True, err_lbl
    fam_res = check_required_capability_families_covered(merged["competencies"], min_families=8)
    assert fam_res.passed is True, fam_res.failure_reason
    rep_ok, rep_err = check_competencies_keyword_repetition_limit(merged["competencies"], max_token_repeat=3)
    assert rep_ok is True, rep_err
    rec = reconcile_competencies_allocation_claim_units(
        merged,
        selected_plan={"allocation_assignments": alloc_8, "facts": []},
        allowed_fact_ids=allowed_ids,
    )
    assert rec["pass"] is True
    assert rec["matched_claim_unit_count"] == 8

    # Judge packet sanitization verifies headers, zero leaked tokens, and repaired citations
    sanitized = _sanitize_categories_for_judge_packet(
        merged["competencies"],
        allowed_fact_packet={"allowed_fact_ids": sorted(allowed_ids)},
        target_role_profile="insurance_agentic_ai",
    )
    disp = _competencies_display_text(sanitized)
    assert "Knowledge Systems:" in disp and "Enterprise AI, Analytics & Knowledge Systems:" not in disp
    assert "Cloud Architecture & High-Performance Compute:" in disp
    for forbidden in ("data science", "cloud architecture, security", "licensing expansion", "hyperscaler alliance", "monetization", "board-level"):
        assert forbidden not in disp.lower(), (forbidden, disp)

    san_by_bid = {c["competency_bundle_id"]: c for c in sanitized}
    assert san_by_bid["ccb_platform_productization"]["terms"][2]["source_fact_id"] in {
        "reb_early_career_actuarial_pricing_reserving",
        "fact_insurance_liabilities_001",
    }
    assert all(
        t["source_fact_id"] != "reb_slalom_ecosystem_accelerators"
        for t in san_by_bid["ccb_engineering_leadership"]["terms"]
    )
    assert all(
        t["source_fact_id"] != "reb_slalom_ecosystem_accelerators"
        for t in san_by_bid["ccb_llmops_reliability"]["terms"]
    )

    # Round 2 repair path applies identical Wave 22 polish
    repaired = sanitize_repaired_competencies_categories(
        copy.deepcopy(call3_cats),
        prior_categories=copy.deepcopy(call3_cats),
        allowed_fact_ids=allowed_ids,
        allowed_skill_ids=set(),
        target_role_profile="insurance_agentic_ai",
    )
    rep_by_bid = {c["competency_bundle_id"]: c for c in repaired}
    assert rep_by_bid["ccb_retrieval_context_engineering"]["resume_display_label"] == "Knowledge Systems"
    assert rep_by_bid["ccb_distributed_systems_engineering"]["resume_display_label"] == "Cloud Architecture & High-Performance Compute"
    assert not any(has_non_partner_advisory_leak(t["text"]) for t in rep_by_bid["ccb_partner_applied_ai_architecture"]["terms"])
    assert not any(has_ungrounded_board_level_claim(t["text"]) for t in rep_by_bid["ccb_engineering_leadership"]["terms"])

    # Prompt & repair template bans verified
    pa_src = Path(competencies_pa.__file__).read_text(encoding="utf-8")
    for tok in ("Enterprise AI, Analytics & Knowledge Systems", "Cloud Architecture, Streaming & High-Performance Compute", "licensing expansion", "hyperscaler alliance", "monetization", "board-level"):
        assert tok in pa_src, tok
    tmpl_dir = Path(competencies_pa.__file__).resolve().parents[2] / "prompt_assembly" / "templates"
    for fname in ("competency_selector_v2.yaml", "competency_selector_v2.pa_slots.yaml"):
        txt = (tmpl_dir / fname).read_text(encoding="utf-8").lower()
        for tok in ("licensing expansion", "hyperscaler alliance", "monetization", "board-level", "data science"):
            assert tok in txt, (fname, tok)
    repair_prompt = ExecutiveVoiceRepairAgent._build_competencies_repair_prompt(
        merged["competencies"],
        {"findings": ["test"], "remediation_suggestions": []},
        [],
        {"target_title": "VP, Head of Artificial Intelligence", "target_company": "Enterprise"},
    )
    for tok in ("Enterprise AI, Analytics & Knowledge Systems", "Cloud Architecture, Streaming & High-Performance Compute", "licensing expansion", "hyperscaler alliance", "monetization", "board-level"):
        assert tok in repair_prompt, tok


def test_wave23_all_bullet_lanes_gerund_rhythm_parity(tmp_path: Path) -> None:
    """Wave 23: unify_bullets, ibm_bullets, insurtech_bullets, and slalom_bullets all enforce
    HARD GERUND CAP in compiled prompts, x2_<lane>_bullet_gerund_rhythm_ceiling in lane X2,
    pool-selector line-discipline preference, and exact threshold parity with
    x2_cross_section_section_intent_conflict."""
    from apps_rg.runtime.aggregation.cross_section.gate_runner import (
        run_cross_section_x2_gates,
    )
    from apps_rg.runtime.judges.bullet_pool_claude_selector import (
        _bullet_passes_line_discipline,
    )
    from apps_rg.runtime.sections.ibm_bullets_pa import _legacy_i0 as _ibm_i0
    from apps_rg.runtime.sections.role_episode.lane_config import _ROLE_LANES
    from apps_rg.runtime.sections.role_episode.prompt_compiler import _compiled_prompt
    from apps_rg.runtime.sections.role_episode.x2_gates import (
        run_insurtech_bullets_x2_gates,
        run_slalom_bullets_x2_gates,
    )
    from apps_rg.runtime.sections.unify_bullets_pa import _legacy_i0 as _unify_i0
    from apps_rg.runtime.validators.bullet_quality_floor_x2 import (
        BULLET_MAX_GERUNDS,
        count_participial_gerunds,
    )
    from apps_rg.runtime.validators.ibm_bullets_x2 import (
        IBM_BULLET_IDS,
        run_ibm_bullets_x2_gates,
    )
    from apps_rg.runtime.validators.unify_bullets_x2 import (
        UNIFY_BULLET_IDS,
        run_unify_bullets_x2_gates,
    )

    assert BULLET_MAX_GERUNDS == 2

    # 1. Prompt parity: HARD GERUND CAP present across all four bullet lanes
    unify_prompt = _unify_i0(
        {
            "unify_header": {
                "employer": "Unify Consulting",
                "title": "Managing Director",
                "location": "Seattle, WA",
                "start_date": "2022",
                "end_date": "2024",
            }
        },
        active_bullet_ids=("bul_unify_001", "bul_unify_002", "bul_unify_003", "bul_unify_005", "bul_unify_006"),
    )
    assert "HARD GERUND CAP" in unify_prompt

    ibm_prompt = _ibm_i0(
        {
            "ibm_header": {
                "employer": "IBM",
                "title": "Associate Partner",
                "location": "New York, NY",
                "start_date": "2017",
                "end_date": "2022",
            }
        },
        active_bullet_ids=("bul_ibm_001", "bul_ibm_002", "bul_ibm_003"),
    )
    assert "HARD GERUND CAP" in ibm_prompt

    for lane_id, prefix in (("slalom_bullets", "bul_slalom"), ("insurtech_bullets", "bul_insurtech")):
        cfg = _ROLE_LANES[lane_id]
        prompt_text = _compiled_prompt(
            cfg,
            {
                "selected_fact_plan": {
                    "facts": [{"fact_id": f"{prefix}_001", "claim_text": "Delivered production AWS cloud platform with 99.9% uptime."}],
                    "allocation_assignments": [{"section_id": lane_id, "claim_unit_id": f"{lane_id}:{prefix}_001"}],
                },
                "allowed_fact_ids": [f"{prefix}_001"],
                "proof_pool_metadata": {"role_episode_bundle_consumption": True, "role_episode_bundles": []},
            },
        )
        assert "HARD GERUND CAP" in prompt_text

    # 2. The full_resume_3035b45d35a6 witnesses counted "-ing" nouns ("streaming vendor", "co-sell
    # bundling", "Partner offering"); the gate no longer counts a noun use (audit ADV3-11), so they
    # pass, and the failing witnesses are true participle stacks.
    noun_use_unify_text = (
        "Lifted enterprise upsell rates by 30% through cloud and streaming vendor co-sell bundling "
        "to pair partner-ready AI solutions with reusable cloud and streaming analytics frameworks."
    )
    noun_use_ibm_text = (
        "Architected a cross-functional AWS Partner offering and accelerator portfolio packaging "
        "BCBS 239-aligned reference architectures, streaming microservices, and reusable migration "
        "accelerators to sustain 99.9% production uptime across regulated accounts."
    )
    assert len(count_participial_gerunds(noun_use_unify_text)) <= BULLET_MAX_GERUNDS
    assert len(count_participial_gerunds(noun_use_ibm_text)) <= BULLET_MAX_GERUNDS
    bad_unify_text = (
        "Lifted enterprise upsell rates by 30%, bundling partner-ready AI solutions, streamlining "
        "co-sell motions, and accelerating cloud analytics adoption."
    )
    good_unify_text = (
        "Lifted enterprise upsell rates by 30% through cloud and real-time data vendor co-sell bundles "
        "that paired partner-ready AI solutions with reusable analytics frameworks."
    )
    assert len(count_participial_gerunds(bad_unify_text)) > BULLET_MAX_GERUNDS
    assert len(count_participial_gerunds(good_unify_text)) <= BULLET_MAX_GERUNDS

    bad_ibm_text = (
        "Architected a cross-functional AWS Partner accelerator portfolio, packaging reference "
        "architectures, delivering event-driven microservices, and sustaining 99.9% production uptime "
        "across regulated accounts."
    )
    good_ibm_text = (
        "Architected a cross-functional AWS Partner accelerator portfolio with BCBS 239-aligned "
        "reference architectures, event-driven microservices, and reusable cloud migration kits "
        "that sustained 99.9% production uptime across regulated accounts."
    )
    assert len(count_participial_gerunds(bad_ibm_text)) > BULLET_MAX_GERUNDS
    assert len(count_participial_gerunds(good_ibm_text)) <= BULLET_MAX_GERUNDS

    # Pool selector prefers gerund-compliant candidates
    assert _bullet_passes_line_discipline({"bullet_id": "bul_unify_006", "bullet_text": bad_unify_text}) is False
    assert _bullet_passes_line_discipline({"bullet_id": "bul_unify_006", "bullet_text": good_unify_text}) is True
    assert _bullet_passes_line_discipline({"bullet_id": "bul_ibm_003", "bullet_text": bad_ibm_text}) is False
    assert _bullet_passes_line_discipline({"bullet_id": "bul_ibm_003", "bullet_text": good_ibm_text}) is True

    # 3. unify_bullets lane X2 + cross-section parity
    unify_bad_bullets = [
        {"bullet_id": bid, "bullet_text": bad_unify_text if bid == "bul_unify_006" else f"Delivered governed platform outcome for {bid}.", "source_fact_ids": [bid]}
        for bid in UNIFY_BULLET_IDS
    ]
    unify_bad_ledger = [{"claim_text": b["bullet_text"], "source_fact_ids": b["source_fact_ids"]} for b in unify_bad_bullets]
    unify_bad_gates = {
        g.gate_id: g
        for g in run_unify_bullets_x2_gates(
            bullets=unify_bad_bullets,
            parsed_output={"bullets": unify_bad_bullets, "claim_ledger": unify_bad_ledger},
            claim_ledger=unify_bad_ledger,
            allowed_fact_ids=set(UNIFY_BULLET_IDS),
            jd_text="",
            runtime_generation_status="REAL_LLM",
            x1d_judges=[],
        )
    }
    assert unify_bad_gates["x2_unify_bullets_bullet_gerund_rhythm_ceiling"].pass_ is False

    unify_good_bullets = [
        {"bullet_id": bid, "bullet_text": good_unify_text if bid == "bul_unify_006" else f"Delivered governed platform outcome for {bid}.", "source_fact_ids": [bid]}
        for bid in UNIFY_BULLET_IDS
    ]
    unify_good_ledger = [{"claim_text": b["bullet_text"], "source_fact_ids": b["source_fact_ids"]} for b in unify_good_bullets]
    unify_good_gates = {
        g.gate_id: g
        for g in run_unify_bullets_x2_gates(
            bullets=unify_good_bullets,
            parsed_output={"bullets": unify_good_bullets, "claim_ledger": unify_good_ledger},
            claim_ledger=unify_good_ledger,
            allowed_fact_ids=set(UNIFY_BULLET_IDS),
            jd_text="",
            runtime_generation_status="REAL_LLM",
            x1d_judges=[],
        )
    }
    assert unify_good_gates["x2_unify_bullets_bullet_gerund_rhythm_ceiling"].pass_ is True

    # 4. ibm_bullets lane X2 + cross-section parity
    ibm_bad_bullets = [
        {"bullet_id": bid, "bullet_text": bad_ibm_text if bid == "bul_ibm_003" else f"Delivered regulated cloud outcome for {bid}.", "source_fact_ids": [bid]}
        for bid in IBM_BULLET_IDS
    ]
    ibm_bad_ledger = [{"claim_text": b["bullet_text"], "source_fact_ids": b["source_fact_ids"]} for b in ibm_bad_bullets]
    ibm_bad_gates = {
        g.gate_id: g
        for g in run_ibm_bullets_x2_gates(
            bullets=ibm_bad_bullets,
            parsed_output={"bullets": ibm_bad_bullets, "claim_ledger": ibm_bad_ledger},
            claim_ledger=ibm_bad_ledger,
            allowed_fact_ids=set(IBM_BULLET_IDS),
            jd_text="",
            runtime_generation_status="REAL_LLM",
            x1d_judges=[],
        )
    }
    assert ibm_bad_gates["x2_ibm_bullets_bullet_gerund_rhythm_ceiling"].pass_ is False

    ibm_good_bullets = [
        {"bullet_id": bid, "bullet_text": good_ibm_text if bid == "bul_ibm_003" else f"Delivered regulated cloud outcome for {bid}.", "source_fact_ids": [bid]}
        for bid in IBM_BULLET_IDS
    ]
    ibm_good_ledger = [{"claim_text": b["bullet_text"], "source_fact_ids": b["source_fact_ids"]} for b in ibm_good_bullets]
    ibm_good_gates = {
        g.gate_id: g
        for g in run_ibm_bullets_x2_gates(
            bullets=ibm_good_bullets,
            parsed_output={"bullets": ibm_good_bullets, "claim_ledger": ibm_good_ledger},
            claim_ledger=ibm_good_ledger,
            allowed_fact_ids=set(IBM_BULLET_IDS),
            jd_text="",
            runtime_generation_status="REAL_LLM",
            x1d_judges=[],
        )
    }
    assert ibm_good_gates["x2_ibm_bullets_bullet_gerund_rhythm_ceiling"].pass_ is True

    # 5. insurtech_bullets & slalom_bullets role_episode X2 parity
    bad_role_bullet = (
        "Architected cloud controls orchestrating workload checks, automating carrier audits, "
        "and accelerating production cutovers across regional insurers."
    )
    good_role_bullet = (
        "Architected cloud controls that automated carrier audits and accelerated production "
        "cutovers across regional insurers."
    )
    for lane_id, prefix, runner in (
        ("insurtech_bullets", "bul_insurtech", run_insurtech_bullets_x2_gates),
        ("slalom_bullets", "bul_slalom", run_slalom_bullets_x2_gates),
    ):
        fid = f"{prefix}_001"
        plan = {
            "facts": [{"fact_id": fid, "claim_text": good_role_bullet}],
            "allocation_assignments": [{"section_id": lane_id, "claim_unit_id": f"{lane_id}:{fid}"}],
        }
        bad_g = {
            g["gate_id"]: g
            for g in runner(
                l2={
                    "bullets": [{"bullet_id": fid, "bullet_text": bad_role_bullet, "source_fact_ids": [fid]}],
                    "claim_ledger": [{"claim_text": bad_role_bullet, "source_fact_ids": [fid]}],
                    "selected_fact_plan": plan,
                    "role_episode_bundle_consumed": True,
                    "display_text_authority": "model_selected_graph_bound_surface",
                },
                allowed=[fid],
                runtime_generation_status="REAL_LLM",
            )
        }
        assert bad_g[f"x2_{lane_id}_bullet_gerund_rhythm_ceiling"]["pass"] is False

        good_g = {
            g["gate_id"]: g
            for g in runner(
                l2={
                    "bullets": [{"bullet_id": fid, "bullet_text": good_role_bullet, "source_fact_ids": [fid]}],
                    "claim_ledger": [{"claim_text": good_role_bullet, "source_fact_ids": [fid]}],
                    "selected_fact_plan": plan,
                    "role_episode_bundle_consumed": True,
                    "display_text_authority": "model_selected_graph_bound_surface",
                },
                allowed=[fid],
                runtime_generation_status="REAL_LLM",
            )
        }
        assert good_g[f"x2_{lane_id}_bullet_gerund_rhythm_ceiling"]["pass"] is True

    # 6. Cross-section gate_runner exact parity across all four bullet lanes
    bad_sections = [
        {"section_id": "slalom_bullets", "section_kind": "generated_lane", "copied_text_exact": f"- bul_slalom_001: {bad_role_bullet}"},
        {"section_id": "unify_bullets", "section_kind": "generated_lane", "copied_text_exact": f"- bul_unify_006: {bad_unify_text}"},
        {"section_id": "ibm_bullets", "section_kind": "generated_lane", "copied_text_exact": f"- bul_ibm_003: {bad_ibm_text}"},
        {"section_id": "insurtech_bullets", "section_kind": "generated_lane", "copied_text_exact": f"- bul_insurtech_001: {bad_role_bullet}"},
    ]
    bad_cross_gates, *_ = run_cross_section_x2_gates(
        repo=tmp_path,
        final_resume_blob={"sections": bad_sections},
        fingerprint={"sections": []},
        sealed_index={"sections": []},
    )
    bad_cross = {g.gate_id: g for g in bad_cross_gates}
    intent_bad = bad_cross["x2_cross_section_section_intent_conflict"]
    assert intent_bad.verdict == "FAIL"
    for lane_id in ("slalom_bullets", "unify_bullets", "ibm_bullets", "insurtech_bullets"):
        assert f"{lane_id}_gerund_rhythm_excess" in list(intent_bad.observed or [])

    good_sections = [
        {"section_id": "slalom_bullets", "section_kind": "generated_lane", "copied_text_exact": f"- bul_slalom_001: {good_role_bullet}"},
        {"section_id": "unify_bullets", "section_kind": "generated_lane", "copied_text_exact": f"- bul_unify_006: {good_unify_text}"},
        {"section_id": "ibm_bullets", "section_kind": "generated_lane", "copied_text_exact": f"- bul_ibm_003: {good_ibm_text}"},
        {"section_id": "insurtech_bullets", "section_kind": "generated_lane", "copied_text_exact": f"- bul_insurtech_001: {good_role_bullet}"},
    ]
    good_cross_gates, *_ = run_cross_section_x2_gates(
        repo=tmp_path,
        final_resume_blob={"sections": good_sections},
        fingerprint={"sections": []},
        sealed_index={"sections": []},
    )
    good_cross = {g.gate_id: g for g in good_cross_gates}
    intent_good = good_cross["x2_cross_section_section_intent_conflict"]
    assert not any(
        str(c).endswith("_gerund_rhythm_excess") for c in list(intent_good.observed or [])
    )




















def test_mandate_route_ignores_partner_keywords_in_denial_disclaimers() -> None:
    """A briefing that says the company does NOT run GSI co-sell or hyperscaler marketplace channels must not
    tip an agentic AI platform mandate into the partner GTM route (partner keywords sit only in the denial)."""
    from apps_rg.runtime.c0.mandate_routing_engine import (
        resolve_mandate_route,
        strip_negated_non_central_clauses,
    )

    disclaimers = (
        "## Partnership / Ecosystem Motion\n"
        "The company does not rely on traditional GSI co-sell or hyperscaler marketplace channels today; "
        "its ecosystem motion is founder-community led.\n"
        "It does not disclose a formal GSI, reseller, or cloud marketplace co-sell program.\n"
        "There is no formal partner program yet.\n"
        "- Builds a multi-agent orchestration control plane with LLM routing.\n"
    )
    cleaned = strip_negated_non_central_clauses(disclaimers).lower()
    for denied in ("co-sell", "hyperscaler", "marketplace", "gsi", "reseller", "partner program"):
        assert denied not in cleaned, denied
    assert "multi-agent orchestration control plane" in cleaned

    route = resolve_mandate_route(
        target_role="Chief AI Officer",
        jd_text=(
            "Own the agentic AI platform: multi-agent orchestration, LLM evaluation, and the control plane "
            "that runs agents in production."
        ),
        briefing_text=disclaimers,
    )
    assert route.selector_profile == "svp_agentic_engineering"
    assert not any(sig.startswith("partnerships_gtm:") for sig in route.detected_domain_signals)


def test_mandate_route_keeps_affirmed_partner_motion() -> None:
    """Only denials are stripped: an affirmed co-sell / marketplace motion still counts as partner signal."""
    from apps_rg.runtime.c0.mandate_routing_engine import strip_negated_non_central_clauses

    affirmed = "The company runs a hyperscaler marketplace co-sell motion with two GSI partners.\n"
    cleaned = strip_negated_non_central_clauses(affirmed).lower()
    assert "co-sell" in cleaned and "marketplace" in cleaned and "gsi" in cleaned


def test_mandate_route_drops_partner_motion_named_after_any_denial_cue() -> None:
    """Research writers word the same disclaimer differently each run; every denial cue drops the clause tail."""
    from apps_rg.runtime.c0.mandate_routing_engine import resolve_mandate_route, strip_negated_non_central_clauses

    phrasings = (
        "The ecosystem motion is community-led and integration-driven rather than built on formal GSI or "
        "hyperscaler co-sell channels.",
        "Growth comes from founder networks instead of hyperscaler marketplace or GSI co-sell programs.",
        "The company has no formal GSI, reseller, or co-sell partner program.",
        "It is not yet built on hyperscaler marketplace or co-sell channels.",
    )
    for sentence in phrasings:
        cleaned = strip_negated_non_central_clauses(sentence).lower()
        for denied in ("co-sell", "hyperscaler", "marketplace", "gsi", "reseller"):
            assert denied not in cleaned, (denied, sentence)

    kept = strip_negated_non_central_clauses(
        "The company does not just ship chatbots but runs multi-agent orchestration in production; "
        "it partners through a hyperscaler marketplace co-sell motion."
    ).lower()
    assert "multi-agent orchestration" in kept
    assert "hyperscaler marketplace co-sell" in kept

    route = resolve_mandate_route(
        target_role="Chief AI Officer",
        jd_text="Own the agentic AI platform: multi-agent orchestration, LLM evaluation, and the control plane.",
        briefing_text=phrasings[0] + "\n- Agent marketplace product with one-click agents.\n",
    )
    assert route.selector_profile == "svp_agentic_engineering"


def test_narrative_judge_packet_carries_role_header_and_every_allowed_fact() -> None:
    """Narrative judges see the same evidence the writer saw: role header plus a row for every allowed fact ID."""
    from apps_rg.runtime.c0.c0_fact_anchor import build_judge_allowed_fact_packet

    header = {
        "employer": "Unify Consulting",
        "title": "SVP Engineering, Agentic AI Platforms",
        "start_date": "2023-02",
        "end_date": "2026-06",
        "fact_id": "exp_unify_001",
        "location": None,
    }
    packet = build_judge_allowed_fact_packet(
        facts=[
            {
                "fact_id": "reb_unify_hyperscaler_joint_solution_architecture",
                "claim_text": "Co-architected joint reference solutions.",
                "raw_chunk": "Co-architected joint reference solutions and deployment blueprints.",
                "extra_field": "dropped",
            }
        ],
        allowed_fact_ids={"reb_unify_hyperscaler_joint_solution_architecture", "exp_unify_001"},
        role_header=header,
        repo_root=REPO_ROOT / "resume_graph_engine",
    )
    assert packet["role_header"]["employer"] == "Unify Consulting"
    assert packet["role_header"]["title"] == "SVP Engineering, Agentic AI Platforms"
    assert "location" not in packet["role_header"]
    rows = {r["fact_id"]: r for r in packet["facts"]}
    assert "extra_field" not in rows["reb_unify_hyperscaler_joint_solution_architecture"]
    employment = rows["exp_unify_001"]["raw_chunk"]
    assert "SVP Engineering, Agentic AI Platforms at Unify Consulting" in employment
    # The verified role narrative and mandate line reach the judge, so role-scope claims are checkable.
    assert "financial institutions" in employment
    assert "Mandate:" in employment


def test_derived_narrative_row_rebuilds_evidence_from_its_own_root() -> None:
    """A narrative row moved to an alternative role episode must not keep the source bullet's prose as evidence."""
    from apps_rg.runtime.c0.c0_fact_anchor import select_disjoint_narrative_candidates

    stale = (
        "Architected a production bi-temporal enterprise knowledge graph with hybrid semantic lexical GraphRAG "
        "retrieval across governed entities and workstreams for executive decision support."
    )
    upstream = [
        {
            "section_id": "slalom_bullets",
            "candidate_id": "c1",
            "claim_unit_id": "slalom_bullets:01",
            "root_id": "reb_slalom_knowledge_graph",
            "fact_id": "fact_slalom_kg",
            "raw_chunk": stale,
            "fact_anchor": {"resolved_raw_chunk": stale},
            "claim_text": stale,
        }
    ]
    alt_root = "reb_slalom_agentic_client_delivery"
    plans = {
        "slalom_narrative": {
            "target_role_profile": "svp_agentic_engineering",
            "canonical_jd_requirement_ids": [],
            "mandate_route": {},
            "graph_candidate_decision_ledger": [
                {"candidate_type": "role_episode_root", "root_id": alt_root, "candidate_id": alt_root, "authority_pass": True, "ranking_score": 1.0},
                {"candidate_type": "source_fact", "root_id": alt_root, "candidate_id": "fact_slalom_001", "authority_pass": True},
                {"candidate_type": "leaf_skill", "root_id": alt_root, "candidate_id": "skill_x", "skill_label": "multi-agent orchestration", "authority_pass": True},
            ],
        }
    }
    rows = select_disjoint_narrative_candidates(
        narrative_section="slalom_narrative",
        bullet_section="slalom_bullets",
        upstream_bullet_assignments=upstream,
        all_assignments=upstream,
        section_plans=plans,
    )
    assert rows and rows[0]["root_id"] == alt_root
    assert "knowledge graph" not in rows[0]["raw_chunk"]
    assert "fragmented AI pilots into governed production" in rows[0]["raw_chunk"]
    assert rows[0]["fact_anchor"]["resolved_raw_chunk"] == rows[0]["raw_chunk"]


def test_role_narrative_prompts_name_only_scope_the_allowed_facts_state() -> None:
    """Narrative prompts must not hard-code employer claims the allocated facts may not contain.

    A run whose Slalom packet held no AI-PDLC or compliance-workflow bundle still got "Owned the AI product
    delivery lifecycle operating model ... regulated compliance and decision-intelligence workflows" because the
    prompt dictated that content; the judge vetoed it as a hallucinated fact.
    """
    import yaml

    from apps_rg.runtime.sections.role_episode.lane_config import _ROLE_LANES
    from apps_rg.runtime.sections.role_episode.prompt_compiler import _compiled_prompt

    payload = {
        "slalom_header": {"title": "Senior Director", "employer": "Slalom", "start_date": "2026-06", "end_date": "present"},
        "insurtech_header": {"title": "Co-Founder & VP of Engineering", "employer": "InsurTech Cloud Solutions", "start_date": "2014-04", "end_date": "2017-03"},
        "selected_fact_plan": {"facts": [{"fact_id": "reb_x", "claim_text": "Directed partnership co-innovation."}]},
        "allowed_fact_ids": ["reb_x"],
        "companion_bullet_texts": "- bul_x_001: Built a governed platform.",
    }
    dictated = ("Product Delivery Lifecycle", "decision-intelligence workflow", "NYDFS/NAIC", "statement-of-work client execution")
    for lane in ("slalom_narrative", "insurtech_narrative"):
        prompt = _compiled_prompt(_ROLE_LANES[lane], payload)
        assert not [p for p in dictated if p in prompt], lane
        assert "never name an operating model, workflow type, regulator, or engagement form that none of them mentions" in prompt
        assert "that ROLE_HEADER, ROLE_EPISODE_CONTEXT, or an allowed fact states" in prompt
    templates = REPO_ROOT / "resume_graph_engine" / "src" / "apps_rg" / "prompt_assembly" / "templates"
    for name in ("slalom_narrative_v1.yaml", "insurtech_narrative_v1.yaml"):
        text = yaml.dump(yaml.safe_load((templates / name).read_text(encoding="utf-8")))
        assert not [p for p in dictated if p in text], name


def test_headline_character_cap_is_checked_before_the_judges() -> None:
    """The pre-judge contract enforces the same 140-character cap as x2_headline_executive_length."""
    from apps_rg.runtime.sections.lane_perf_sync_helpers import evaluate_final_headline_pre_judge_contract
    from apps_rg.runtime.sections.section_product_shape_ssot import HEADLINE_MAX_CHARS

    def _gate(line: str) -> dict:
        return evaluate_final_headline_pre_judge_contract(
            headline_line=line,
            parsed_output={},
            claim_ledger=[{"claim_text": "seg", "source_fact_ids": ["f1"]}],
            allowed_fact_ids={"f1"},
            proof_pool_metadata=None,
            fallback_facts=None,
            word_min=1,
            word_max=40,
            word_count_fn=lambda s: len(s.split()),
            has_valid_prefix_fn=lambda s: True,
            clarity_report_fn=lambda s: {"pass": True, "opaque_segments": [], "semantic_overlap_issues": []},
            evaluate_grounding_fn=lambda **_: (True, {}, ""),
        )

    long_line = "Enterprise AI Transformation Leader | Modular Agentic Architecture | Decision Intelligence Governance | Repeatable Platform Commercialization"
    assert len(long_line) == HEADLINE_MAX_CHARS + 1
    assert f"character_count_over_max:{len(long_line)}" in _gate(long_line)["issues"]
    assert not [i for i in _gate(long_line[:-1])["issues"] if i.startswith("character_count")]
