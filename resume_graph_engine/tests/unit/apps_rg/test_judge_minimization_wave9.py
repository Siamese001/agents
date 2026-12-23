"""Wave 9 judge minimization and compact-packet policy tests."""
from __future__ import annotations

from apps_rg.runtime.judges.grade_only_judge_packet import (
    build_grade_only_judge_packet,
    render_judge_prompt_from_packet,
)
from apps_rg.runtime.section_cli_defaults import (
    resolve_cli_x1d_judges,
    resolve_section_default_x1d_judges,
    summarize_section_x1d_minimization_policy,
)


def test_wave9_minimized_defaults_match_lane_x2_requirements(monkeypatch) -> None:
    monkeypatch.delenv("APPS_RG_E2E_X1D_JUDGES", raising=False)

    assert resolve_section_default_x1d_judges("competencies") == "slot1_judge,openai_chatgpt"
    assert resolve_section_default_x1d_judges("unify_bullets") == "slot1_judge"
    assert resolve_section_default_x1d_judges("ibm_bullets") == "slot1_judge"

    # All bullets + all narratives -> single cross-provider judge.
    for section_id in (
        "slalom_bullets",
        "insurtech_bullets",
        "slalom_narrative",
        "unify_narrative",
        "ibm_narrative",
        "insurtech_narrative",
    ):
        assert resolve_section_default_x1d_judges(section_id) == "slot1_judge"

    # Summaries / headline / aggregate -> dual cross-provider panel.
    dual_panel = "slot1_judge,openai_chatgpt"
    for section_id in ("headline", "executive_summary", "final_aggregate_resume"):
        assert resolve_section_default_x1d_judges(section_id) == dual_panel


def test_wave9_overrides_preserve_diagnostic_full_panel(monkeypatch) -> None:
    cli_panel = "slot1_judge,openai_chatgpt,anthropic_claude"
    env_panel = "slot1_judge,anthropic_claude"

    monkeypatch.setenv("APPS_RG_E2E_X1D_JUDGES", env_panel)
    assert resolve_cli_x1d_judges(None, section_id="ibm_bullets") == "slot1_judge"
    assert resolve_cli_x1d_judges(cli_panel, section_id="ibm_bullets") == "slot1_judge,openai_chatgpt"
    assert resolve_cli_x1d_judges(cli_panel, section_id="competencies") == "slot1_judge,openai_chatgpt"
    assert resolve_cli_x1d_judges("anthropic_claude", section_id="competencies") == "slot1_judge,openai_chatgpt"
    assert resolve_cli_x1d_judges(cli_panel, section_id="executive_summary") == "slot1_judge,openai_chatgpt"
    assert resolve_cli_x1d_judges(cli_panel, section_id="headline") == "slot1_judge,openai_chatgpt"


def test_wave9_policy_summary_is_rare_non_repairing_and_compact(monkeypatch) -> None:
    monkeypatch.delenv("APPS_RG_E2E_X1D_JUDGES", raising=False)
    summary = summarize_section_x1d_minimization_policy()

    assert summary["competencies"]["judge_required_for_proof"] is True
    assert summary["competencies"]["default_x1d_judges"] == ["slot1_judge", "openai_chatgpt"]
    # Recalibrated: cross-provider single judge for bullets (no anthropic_claude self-judge).
    assert summary["unify_bullets"]["default_x1d_judges"] == ["slot1_judge"]
    assert summary["ibm_bullets"]["default_x1d_judges"] == ["slot1_judge"]
    # No judge roster includes the generator family (anthropic_claude).
    assert all(
        "anthropic_claude" not in row["default_x1d_judges"] for row in summary.values()
    )

    minimized = [
        sid
        for sid, row in summary.items()
        if row["default_judge_count"] == 1
    ]
    # Single-judge lanes: all 4 bullets + all 4 narratives.
    assert set(minimized) == {
        "slalom_bullets",
        "unify_bullets",
        "ibm_bullets",
        "insurtech_bullets",
        "slalom_narrative",
        "unify_narrative",
        "ibm_narrative",
        "insurtech_narrative",
    }
    assert all(row["repair_allowed"] is False for row in summary.values())
    assert all(row["packet_scope"] == "compact_grade_only" for row in summary.values())


def test_grade_only_packet_keeps_judges_compact_and_non_repairing() -> None:
    packet = build_grade_only_judge_packet(
        section_id="headline",
        candidate_output={"headline_line": "SVP Engineering | Platform | AI | Reliability"},
        section_rubric="Score only against the rubric.",
        rubric_ref="tests/wave9/headline",
        targeting_context={"jd_text": "targeting only", "briefing": "targeting only"},
        deterministic_gate_summary={"x2_no_repair": True},
    )

    boundary = packet["proof_boundary"]
    assert boundary["judges_must_not_rewrite"] is True
    assert boundary["jd_is_targeting_context_only"] is True
    assert boundary["briefing_is_targeting_context_only"] is True
    assert packet["judge_task"] == "GRADE_ONLY"
    assert "Do NOT write replacement" in packet["grading_only_instructions"]
    # Gate results ride along for the receipt but the judge never sees them.
    assert packet["deterministic_gate_summary"]["x2_no_repair"] is True
    assert "x2_" not in render_judge_prompt_from_packet(packet)


def test_grade_only_packet_projects_large_selected_fact_plan_to_proof_fields() -> None:
    fact = {
        "fact_id": "bul_insurtech_001",
        "claim_text": "Delivered a regulated platform outcome.",
        "role_episode_bundle_id": "reb_insurtech_platform_delivery",
        "graph_skill_node_ids": ["skill_platform_delivery"],
    }
    packet = build_grade_only_judge_packet(
        section_id="insurtech_bullets",
        candidate_output={
            "bullets": [
                {
                    "bullet_text": "Delivered a regulated platform outcome.",
                    "source_fact_ids": ["bul_insurtech_001"],
                }
            ],
            "selected_fact_plan": {
                "section_id": "insurtech_bullets",
                "plan_digest": "plan-digest",
                "required_fact_ids": ["bul_insurtech_001"],
                "facts": [fact],
                "graph_candidate_decision_ledger": [{"diagnostic": "x" * 700_000}],
                "allocation_source_traversal_evidence": {"trace": "y" * 700_000},
                "graph_traversal_receipt": {"trace": "z" * 700_000},
            },
        },
        claim_ledger=[
            {
                "claim_text": "Delivered a regulated platform outcome.",
                "source_fact_ids": ["bul_insurtech_001"],
            }
        ],
        allowed_fact_packet={"allowed_fact_ids": ["bul_insurtech_001"]},
        section_rubric="Grade proof and product shape only.",
        rubric_ref="tests/wave9/role_episode",
    )

    projected = packet["candidate_output"]["selected_fact_plan"]
    assert projected["facts"] == [fact]
    assert projected["required_fact_ids"] == ["bul_insurtech_001"]
    assert projected["plan_digest"] == "plan-digest"
    assert set(projected["judge_projection"]["omitted_non_authoritative_fields"]) == {
        "allocation_source_traversal_evidence",
        "graph_candidate_decision_ledger",
        "graph_traversal_receipt",
    }
    assert len(projected["judge_projection"]["source_sha256"]) == 64
    assert "graph_candidate_decision_ledger" not in projected
    assert len(render_judge_prompt_from_packet(packet)) < 25_000
