"""The target role and job description decide the mandate route; a briefing can only fill an empty decision.

A briefing describes the employer and is rewritten by the research step on every run, so its wording
must never move a route that the role and job description already decide.
"""
from __future__ import annotations

import json
from dataclasses import asdict
from pathlib import Path

import pytest

from apps_rg.fact_inventory.track_weighted_graph_expansion import infer_projection_role_family_key
from apps_rg.runtime.c0.mandate_routing_engine import resolve_mandate_route
from apps_rg.runtime.judges.executive_summary_judge_packet import build_executive_summary_judge_packet
from apps_rg.runtime.reasoning.CareerThesisAlignmentAgent import execute_career_thesis_alignment
from apps_rg.runtime.sections.graph_role_episode_selector import _infer_target_role_profile

# Duties and requirements of the job whose two consecutive live runs routed differently.
_AGENT_PLATFORM_ROLE = "Chief AI Officer"
_AGENT_PLATFORM_JD = (
    "The role\n"
    "As Chief AI Officer you make sure the agents do real work reliably and that the company stays ahead "
    "on technology. Part of the executive team, seat on the Board of Directors, reports to the CEO.\n"
    "What you'll do\n"
    "- Own the AI strategy and agent architecture of the product.\n"
    "- Build and improve agents: orchestration, tools and connectors, evaluation, quality.\n"
    "- Help shape the security, privacy and compliance of our AI systems (EU AI Act, ISO 27001).\n"
    "- Lead technical partners and the development team, and assess new models and methods quickly.\n"
    "What you bring\n"
    "- You've taken LLM-based products or agents into production.\n"
    "- You write code yourself and make architecture decisions.\n"
    "Nice to have\n"
    "- Experience with Azure, model provider APIs, or multi-agent systems.\n"
)
_SHARED_BRIEF_LINES = (
    "## Product and technology\n"
    "- The company positions its product as an agent control plane for small teams.\n"
    "- A founding engineer most recently worked on RAG and LLM workflow products.\n"
)
# Run one: the research step wrote about the product's agent marketplace only.
_GENERATED_BRIEF_RUN_ONE = _SHARED_BRIEF_LINES + (
    "- Services motion funds early learning and enterprise access, creating constant tension between custom "
    "client delivery and reusable marketplace agents.\n"
    "- Marketplace design: one-click agents bundle their own tools and escalate to human experts per "
    "conversation.\n"
)
# Run two: same job, same operator inputs; these four sentences added three partner hits and one PE hit.
_GENERATED_BRIEF_RUN_TWO = _SHARED_BRIEF_LINES + (
    "- Central operating tension is keeping one-click marketplace agents standardized for micro-teams while "
    "supporting custom enterprise hosting and client engagements.\n"
    "The company is not running a traditional enterprise GSI co-sell motion today.\n"
    "- Ongoing reliance on external technical partners and advisory mandates creates a natural path toward "
    "specialized implementation and ISV ecosystem channels.\n"
    "- Hands-on player-coach leadership scaling lean founding teams, technical partners, and board-level "
    "fundraising narratives.\n"
)

# A briefing carrying strong signal for every profile family at once.
_EVERY_FAMILY_BRIEF = (
    "The company sells life insurance and annuity products with underwriting, claims and actuarial teams. "
    "Its banking arm runs SR 11-7 model risk, CCAR stress testing, Basel capital and credit risk programs. "
    "A healthcare payer unit handles HIPAA, Medicare, Medicaid, clinical and population health data. "
    "Private equity owners track EBITDA value creation, due diligence and M&A across portfolio companies. "
    "Growth runs through hyperscaler marketplace co-sell, GSI and ISV alliances, channel partner and "
    "joint GTM partnerships with partner engineering and reference architecture work in applied AI. "
    "A quantitative trading desk prices derivatives with Monte Carlo stochastic models on HPC for hedging. "
    "Engineering ships an agentic multi-agent LLM orchestration control plane on a cloud platform with "
    "microservices and distributed systems. Forward deployed engineers embed with clients. "
    "The CFO leads strategic finance and synergy tracking; brokerage distribution technology and "
    "enterprise architecture and IT strategy are active programs on AWS."
)

_JOBS_BY_PROFILE: tuple[tuple[str, str, str, str], ...] = (
    (
        "insurance_agentic_ai",
        "Lead Engineer CTO",
        "Digital life insurer CTO leading underwriting, actuarial reserving, policy systems, and agentic AI.",
        "insurance_agentic_ai",
    ),
    (
        "insurance_it_strategy",
        "SVP IT Strategy",
        "Insurance brokerage technology leader owning IT strategy and enterprise architecture for a "
        "property and casualty distribution business.",
        "insurance_it_strategy",
    ),
    (
        "banking_model_risk_ai",
        "Chief AI Officer",
        "Global bank Chief AI Officer owning SR 11-7 model risk management, BCBS 239 risk aggregation, "
        "and AI governance.",
        "banking_model_risk_ai",
    ),
    (
        "healthcare_payer_data_ai",
        "Chief Data & AI Officer",
        "Healthcare payer CDAO leading biostatistics, claims analytics, medical loss ratio forecasting, "
        "and clinical AI.",
        "healthcare_payer_data_ai",
    ),
    (
        "pe_operating_partner",
        "Operating Partner, AI Transformation",
        "Private equity operating partner driving EBITDA value creation across portfolio companies.",
        "executive_agentic_transformation",
    ),
    (
        "ai_partnerships_gtm",
        "Head of Partnerships",
        "Lead hyperscaler co-sell, channel partner programs and joint GTM with systems integrator alliances.",
        "ai_partnerships_gtm",
    ),
    (
        "data_analytics_leadership",
        "Chief Data Officer",
        "Lead enterprise data strategy, stewardship and reporting for the business.",
        "balanced_enterprise_ai",
    ),
    (
        "strategic_finance",
        "VP Corporate Development",
        "Partner with the CFO on strategic finance planning and synergy tracking.",
        "executive_agentic_transformation",
    ),
    (
        "quant_risk_hpc",
        "Head of Modeling",
        "Lead quantitative derivatives pricing with Monte Carlo stochastic models on HPC grids.",
        "quant_risk_hpc",
    ),
    (
        "svp_agentic_engineering",
        "SVP Engineering",
        "Own the agentic AI platform: multi-agent orchestration, LLM evaluation, and the control plane.",
        "svp_agentic_engineering",
    ),
    (
        "forward_deployed",
        "Head of Forward Deployed Engineering",
        "Lead forward deployed engineers who embed with customers and ship production systems.",
        "svp_agentic_engineering",
    ),
    (
        "generalist_with_one_signal",
        "Senior Vice President, Technology Innovation",
        "Shape the long-term technology direction of the enterprise and enable value creation.",
        "balanced_enterprise_ai",
    ),
)


def test_same_job_with_two_generated_briefs_resolves_one_route() -> None:
    """The live pair: identical role and job description, two research briefs, one route."""
    job_only = resolve_mandate_route(target_role=_AGENT_PLATFORM_ROLE, jd_text=_AGENT_PLATFORM_JD)
    run_one = resolve_mandate_route(
        target_role=_AGENT_PLATFORM_ROLE, jd_text=_AGENT_PLATFORM_JD, briefing_text=_GENERATED_BRIEF_RUN_ONE
    )
    run_two = resolve_mandate_route(
        target_role=_AGENT_PLATFORM_ROLE, jd_text=_AGENT_PLATFORM_JD, briefing_text=_GENERATED_BRIEF_RUN_TWO
    )
    assert job_only.selector_profile == "svp_agentic_engineering"
    assert job_only.canonical_projection_role == "SVP_ENGINEERING_AI_PLATFORM"
    assert run_one == job_only
    assert run_two == job_only
    assert not any(sig.startswith("partnerships_gtm:") for sig in run_two.detected_domain_signals)


@pytest.mark.parametrize(
    ("case_id", "target_role", "jd_text", "expected_profile"),
    _JOBS_BY_PROFILE,
    ids=[row[0] for row in _JOBS_BY_PROFILE],
)
def test_briefing_never_changes_a_route_the_job_decides(
    case_id: str, target_role: str, jd_text: str, expected_profile: str
) -> None:
    """Every profile branch: a briefing naming every other family leaves the whole decision untouched."""
    job_only = resolve_mandate_route(target_role=target_role, jd_text=jd_text)
    assert job_only.selector_profile == expected_profile, case_id
    for briefing in (_EVERY_FAMILY_BRIEF, _GENERATED_BRIEF_RUN_ONE, _GENERATED_BRIEF_RUN_TWO):
        with_briefing = resolve_mandate_route(target_role=target_role, jd_text=jd_text, briefing_text=briefing)
        assert with_briefing == job_only, case_id


def test_briefing_never_decides_the_route_even_when_role_and_job_carry_no_signal() -> None:
    """ADV2-4: a briefing describes the employer and is reworded per research run; it never routes."""
    partner_brief = (
        "The operator notes this is a partner-led role: hyperscaler co-sell, channel partner programs and "
        "joint GTM with systems integrator alliances."
    )
    no_signal = resolve_mandate_route(target_role="Senior Leader", jd_text="")
    assert no_signal.selector_profile == "balanced_enterprise_ai"
    assert no_signal.detected_domain_signals == ()

    unfilled = resolve_mandate_route(target_role="Senior Leader", jd_text="", briefing_text=partner_brief)
    assert unfilled == no_signal

    signal_free_jd = "Lead the team, set priorities, and report progress to the executive committee."
    plain = resolve_mandate_route(target_role="Senior Leader", jd_text=signal_free_jd, briefing_text=partner_brief)
    assert plain == resolve_mandate_route(target_role="Senior Leader", jd_text=signal_free_jd)
    assert plain.selector_profile == "balanced_enterprise_ai"

    # One routing keyword in the job description is a signal: the briefing is no longer read.
    one_signal_jd = signal_free_jd + " Experience with LLM products is a plus."
    decided = resolve_mandate_route(target_role="Senior Leader", jd_text=one_signal_jd, briefing_text=partner_brief)
    assert decided == resolve_mandate_route(target_role="Senior Leader", jd_text=one_signal_jd)
    assert decided.selector_profile == "balanced_enterprise_ai"


def test_every_route_consumer_agrees_for_one_job_whatever_briefing_it_holds(tmp_path: Path) -> None:
    """Consumers hold different briefing text (none, operator, generated, bounded); the route must match."""
    expected = resolve_mandate_route(target_role=_AGENT_PLATFORM_ROLE, jd_text=_AGENT_PLATFORM_JD)
    briefings = ("", _GENERATED_BRIEF_RUN_ONE, _GENERATED_BRIEF_RUN_TWO, _EVERY_FAMILY_BRIEF)
    for briefing in briefings:
        assert (
            _infer_target_role_profile(
                target_role=_AGENT_PLATFORM_ROLE, jd_text=_AGENT_PLATFORM_JD, briefing_text=briefing
            )
            == expected.selector_profile
        )
        assert (
            infer_projection_role_family_key(
                target_role=_AGENT_PLATFORM_ROLE, jd_text=_AGENT_PLATFORM_JD, briefing_text=briefing
            )
            == expected.canonical_projection_role
        )
        packet = build_executive_summary_judge_packet(
            resume_display_text="Technology executive who ships agent platforms.",
            claim_ledger=[],
            allowed_fact_packet=[],
            allowed_fact_ids=set(),
            target_title=_AGENT_PLATFORM_ROLE,
            jd_text=_AGENT_PLATFORM_JD,
            briefing_text=briefing,
            parsed_output={"resume_display_text": "Technology executive who ships agent platforms."},
        )
        differentiators = _find_mandate_differentiators(packet)
        assert differentiators["mandate_profile"] == expected.selector_profile
        assert differentiators["canonical_projection_role"] == expected.canonical_projection_role

    # The thesis step reads the route the allocation already resolved instead of resolving its own.
    allocation_route = {**expected.as_dict(), "credential_elevation_ids": ["cert_fsa_001"]}
    handed_route = execute_career_thesis_alignment(
        tmp_path / "handed",
        target_company="",
        target_role=_AGENT_PLATFORM_ROLE,
        job_description_text=_AGENT_PLATFORM_JD,
        mandate_route=allocation_route,
    )
    own_route = execute_career_thesis_alignment(
        tmp_path / "own",
        target_company="",
        target_role=_AGENT_PLATFORM_ROLE,
        job_description_text=_AGENT_PLATFORM_JD,
    )
    assert "Fellow of the Society of Actuaries" in json.dumps(asdict(handed_route.career_thesis))
    assert "Fellow of the Society of Actuaries" not in json.dumps(asdict(own_route.career_thesis))


def _find_mandate_differentiators(node: object) -> dict:
    if isinstance(node, dict):
        if "mandate_profile" in node and "canonical_projection_role" in node:
            return node
        for value in node.values():
            found = _find_mandate_differentiators(value)
            if found:
                return found
    elif isinstance(node, list):
        for value in node:
            found = _find_mandate_differentiators(value)
            if found:
                return found
    return {}
