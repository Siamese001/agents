"""The mandate route scores industry and function on separate axes, on affirmed text, with stated margins.

Each job description here is a generic shape (no employer names). Every case routed differently before
the axes were separated: a denied partner motion counted as a partner signal, an exact tie went to
whichever branch came first, a bank's strategy role fell through to engineering because it names the
bank but no regulation, and an enterprise AI strategy role routed as platform engineering on two
incidental platform words.
"""
from __future__ import annotations

import pytest

from apps_rg.runtime.c0.mandate_routing_engine import (
    FUNCTION_SIGNAL_MARGIN,
    INDUSTRY_TIE_PRECEDENCE,
    ROUTE_SCORING_VERSION,
    affirmed_job_text,
    resolve_mandate_route,
)

_PLATFORM_DUTIES = (
    "What you'll do\n"
    "- Own the agent architecture: multi-agent orchestration, tools, evaluation and quality.\n"
    "- Take LLM products into production and write code yourself.\n"
)

_PARTNER_AND_PLATFORM_JD = (
    "What you'll do\n"
    "- Build the multi-agent orchestration layer and the LLM evaluation harness.\n"
    "- Run co-sell with hyperscaler and ISV partners and own the joint account plan.\n"
)

_BANK_STRATEGY_JD = (
    "The Head of AI Strategy sets the firm-wide AI strategy for a global bank and connects it to every "
    "business line.\n"
    "Responsibilities\n"
    "- Own the firm-wide AI strategy and multi-year roadmap, and the investment thesis behind it.\n"
    "- Carry the narrative to the Board, regulators and investors.\n"
    "- Curate strategic partnerships with model providers and vendors.\n"
    "Qualifications\n"
    "- 15+ years in strategy or technology leadership with material exposure to financial services.\n"
    "- Credible understanding of LLMs and agentic systems, and of how a global bank makes money, "
    "manages risk and is regulated.\n"
)

_ENTERPRISE_AI_STRATEGY_JD = (
    "The Chief AI Officer provides executive leadership for enterprise AI strategy, adoption and governance. "
    "Reports to the Chief Executive Officer or Chief Technology Officer.\n"
    "Key responsibilities\n"
    "- Define the enterprise AI vision, AI strategy and multi-year roadmap.\n"
    "- Establish the operating model for building, buying and integrating AI.\n"
    "- Establish responsible AI principles and chair the AI governance committee.\n"
    "- Identify and scale high-value use cases; build AI literacy and change management.\n"
    "- Set direction for AI platform architecture and model lifecycle management.\n"
    "- Present progress to executive leadership and the Board of Directors.\n"
)


def _evidence(route) -> dict:
    return route.as_dict()["route_evidence"]


def test_a_denied_partner_motion_is_not_a_partner_signal() -> None:
    """ "Is not running a co-sell motion" and an out-of-scope list must not route the job to partnerships."""
    denied = (
        _PLATFORM_DUTIES
        + "The company is not running a GSI co-sell motion or a hyperscaler marketplace listing today.\n"
        + "Channel partner programs and alliances are out of scope for this role.\n"
    )
    route = resolve_mandate_route(target_role="Chief AI Officer", jd_text=denied)
    assert route.selector_profile == "svp_agentic_engineering"
    assert not any(sig.startswith("partnerships_gtm:") for sig in route.detected_domain_signals)
    assert _evidence(route)["denied_sentences_cut"] == 2

    # The same motions stated affirmatively are a partner mandate, so the cut is what changed the route.
    affirmed = (
        _PLATFORM_DUTIES
        + "The company runs a GSI co-sell motion and a hyperscaler marketplace listing today.\n"
        + "Channel partner programs and alliances are central to this role.\n"
    )
    assert resolve_mandate_route(target_role="Chief AI Officer", jd_text=affirmed).selector_profile == "ai_partnerships_gtm"


def test_items_under_an_exclusion_heading_are_cut_with_it() -> None:
    text = (
        "Required emphasis:\n"
        "- Enterprise platform modernization\n"
        "De-emphasize:\n"
        "- Co-sell and marketplace listing\n"
        "- Partner engineering\n"
        "\n"
        "- Cloud delivery governance\n"
    )
    affirmed, cut = affirmed_job_text(text)
    assert "marketplace" not in affirmed and "Partner engineering" not in affirmed
    assert "Enterprise platform modernization" in affirmed and "Cloud delivery governance" in affirmed
    assert cut == 3


def test_two_functions_inside_the_margin_are_decided_by_the_title_not_by_branch_order() -> None:
    """Partner and platform signals inside the margin: the title decides; a silent title gets the generalist."""
    neutral = resolve_mandate_route(target_role="Senior Vice President", jd_text=_PARTNER_AND_PLATFORM_JD)
    function = _evidence(neutral)["function"]
    assert function["scores"]["partnerships_gtm"] == function["scores"]["agentic_platform"] == 3
    assert function["margin"] == FUNCTION_SIGNAL_MARGIN
    assert set(function["qualified"]) >= {"partnerships_gtm", "agentic_platform"}
    assert neutral.selector_profile == "balanced_enterprise_ai"
    assert function["decided_by"] == "inside_margin_title_names_neither_generalist_fallback"

    engineering = resolve_mandate_route(target_role="SVP Engineering", jd_text=_PARTNER_AND_PLATFORM_JD)
    assert engineering.selector_profile == "svp_agentic_engineering"
    assert _evidence(engineering)["function"]["decided_by"] == "inside_margin_role_title_names_function"

    partner = resolve_mandate_route(target_role="Head of Partnerships", jd_text=_PARTNER_AND_PLATFORM_JD)
    assert partner.selector_profile == "ai_partnerships_gtm"
    assert _evidence(partner)["function"]["decided_by"] == "role_title_names_function"


def test_a_function_that_leads_by_the_margin_wins_whatever_the_order() -> None:
    partner_led = (
        "- Run co-sell with hyperscaler, GSI and ISV partners; own the joint GTM plan, the marketplace "
        "listing, channel partner programs and alliances.\n"
        "- Work with the team that builds LLM orchestration.\n"
    )
    route = resolve_mandate_route(target_role="Senior Vice President", jd_text=partner_led)
    assert route.selector_profile == "ai_partnerships_gtm"
    assert _evidence(route)["function"]["decided_by"] == "signal_lead_at_least_margin"


def test_a_bank_strategy_role_routes_as_banking_from_the_job_description_alone() -> None:
    """The job names the employer as a bank and asks for financial-services fluency, but no regulation."""
    route = resolve_mandate_route(target_role="Head of AI Strategy", jd_text=_BANK_STRATEGY_JD)
    assert route.selector_profile == "banking_model_risk_ai"
    evidence = _evidence(route)
    assert evidence["decided_axis"] == "industry"
    assert evidence["industry"]["winner"] == "banking_mrm"
    assert evidence["industry"]["decided_by"] == "most_distinct_signal_terms"
    assert {"global bank", "financial services"} <= set(evidence["matched_terms"]["banking_mrm"])
    assert evidence["signal_source"] == "role_and_job_description"
    # Function is still scored and recorded: strategy leadership, not platform engineering.
    assert evidence["function"]["scores"]["enterprise_ai_leadership"] >= 2

    partner_brief = "Growth runs through hyperscaler co-sell, GSI and ISV alliances and joint GTM partnerships."
    assert resolve_mandate_route(
        target_role="Head of AI Strategy", jd_text=_BANK_STRATEGY_JD, briefing_text=partner_brief
    ) == route


def test_a_forward_deployed_role_at_a_bank_keeps_its_function_and_records_the_industry() -> None:
    jd = (
        "Lead the forward deployed engineering team that lands AI capabilities in the business lines of a "
        "regulated financial institution. Experience in financial services is preferred."
    )
    route = resolve_mandate_route(target_role="Head of Forward Deployed Engineering", jd_text=jd)
    assert route.selector_profile == "svp_agentic_engineering"
    evidence = _evidence(route)
    assert evidence["industry"]["winner"] == "banking_mrm"
    assert evidence["function"]["decided_by"] == "explicit_forward_deployed_mandate"
    assert evidence["decided_axis"] == "function"


def test_enterprise_ai_strategy_is_not_platform_engineering_on_two_incidental_words() -> None:
    route = resolve_mandate_route(target_role="Chief AI Officer", jd_text=_ENTERPRISE_AI_STRATEGY_JD)
    function = _evidence(route)["function"]
    assert "agentic_platform" in function["qualified"]
    assert route.selector_profile == "balanced_enterprise_ai"
    assert route.canonical_projection_role == "CHIEF_AI_OFFICER"
    assert function["winner"] == "enterprise_ai_leadership"
    assert function["decided_by"] == "signal_lead_at_least_margin"

    # A hands-on platform job with the same title and one strategy line stays engineering.
    hands_on = resolve_mandate_route(
        target_role="Chief AI Officer", jd_text=_PLATFORM_DUTIES + "- Own the AI strategy with the CEO.\n"
    )
    assert hands_on.selector_profile == "svp_agentic_engineering"

    # An engineering title keeps a strategy-heavy job description on the engineering route.
    titled = resolve_mandate_route(target_role="SVP Engineering, AI Platform", jd_text=_ENTERPRISE_AI_STRATEGY_JD)
    assert titled.selector_profile == "svp_agentic_engineering"


def test_a_direct_sales_role_routes_to_the_commercial_profile() -> None:
    jd = (
        "Own a portfolio of strategic accounts and the full sales cycle for upsell and renewals.\n"
        "Build relationships with the technical leaders (CTO, VP Engineering) who own LLM decisions.\n"
        "Track record of exceeding quota. Work closely with GTM and product teams.\n"
    )
    route = resolve_mandate_route(target_role="Strategic Account Executive", jd_text=jd)
    assert route.selector_profile == "ai_partnerships_gtm"
    assert _evidence(route)["function"]["decided_by"] == "role_title_names_function"


def test_an_insurer_it_strategy_title_is_not_read_as_a_technology_chief() -> None:
    jd = (
        "Insurer seeking a leader for enterprise IT strategy, portfolio governance and AI enablement, with "
        "cloud and data platform modernization for a regulated insurance environment."
    )
    route = resolve_mandate_route(target_role="SVP IT Strategy & AI Enablement", jd_text=jd)
    assert route.selector_profile == "insurance_it_strategy"
    assert route.canonical_projection_role == "INSURER_IT_AI_ENABLEMENT"

    cto = resolve_mandate_route(target_role="Chief Technology Officer", jd_text=jd)
    assert cto.selector_profile == "insurance_agentic_ai"


@pytest.mark.parametrize(
    ("target_role", "expected_profile", "expected_rule"),
    (
        ("Chief Technology Officer", "insurance_agentic_ai", "tie_broken_by_configured_precedence"),
        ("Head of Banking Technology", "banking_model_risk_ai", "tie_broken_by_role_title"),
        ("Head of Insurance Technology", "insurance_agentic_ai", "tie_broken_by_role_title"),
    ),
)
def test_an_industry_tie_is_broken_by_the_title_then_by_the_stated_precedence(
    target_role: str, expected_profile: str, expected_rule: str
) -> None:
    jd = "Technology leader for a group with an insurance carrier and a banking arm offering lending."
    route = resolve_mandate_route(target_role=target_role, jd_text=jd)
    industry = _evidence(route)["industry"]
    assert industry["scores"]["insurance"] == industry["scores"]["banking_mrm"] == 2
    assert industry["decided_by"] == expected_rule
    assert industry["tie_precedence"] == list(INDUSTRY_TIE_PRECEDENCE)
    assert route.selector_profile == expected_profile


def test_the_route_record_explains_the_decision_and_is_stable() -> None:
    first = resolve_mandate_route(target_role="Chief AI Officer", jd_text=_ENTERPRISE_AI_STRATEGY_JD).as_dict()
    second = resolve_mandate_route(target_role="Chief AI Officer", jd_text=_ENTERPRISE_AI_STRATEGY_JD).as_dict()
    assert first == second
    evidence = first["route_evidence"]
    assert evidence["scoring"] == ROUTE_SCORING_VERSION
    assert set(evidence) >= {"signal_source", "denied_sentences_cut", "decided_axis", "industry", "function", "matched_terms"}
    assert evidence["industry"]["decided_by"] == "no_eligible_industry"
    assert "ai governance" in evidence["matched_terms"]["enterprise_ai_leadership"]

    # A job with no signal takes the default route; the briefing is never a routing input (ADV2-4).
    unfilled = resolve_mandate_route(
        target_role="Senior Leader",
        jd_text="",
        briefing_text="A partner-led role: hyperscaler co-sell, channel partner programs and joint GTM alliances.",
    )
    assert unfilled.route_evidence["signal_source"] == "role_and_job_description"
    assert unfilled == resolve_mandate_route(target_role="Senior Leader", jd_text="")
