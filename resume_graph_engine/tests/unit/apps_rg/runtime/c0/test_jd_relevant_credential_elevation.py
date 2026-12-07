"""JD-relevance-aware credential elevation: actuarial/biostat credentials elevate only for matching JD requirements."""
from __future__ import annotations

from pathlib import Path

from apps_rg.runtime.c0 import jd_requirement_ids as ssot
from apps_rg.runtime.c0.jd_requirement_ids import (
    canonical_requirement_ids,
    jd_relevant_credential_elevation_ids,
)
from apps_rg.runtime.c0.mandate_routing_engine import resolve_mandate_route
from apps_rg.runtime.sections import graph_role_episode_selector as selector
from apps_rg.runtime.sections.graph_role_episode_selector import (
    build_selected_graph_evidence_plan_for_section,
)

REPO = Path(__file__).resolve().parents[5]

_LENDING_ROLE = "Chief Information & AI Officer"
_LENDING_JD = (
    "Small-business lending fintech. Own software engineering, data, infrastructure, security and IT, "
    "the technology and AI budget, model risk management, fair-lending regulation (ECOA / Regulation B), "
    "explainability and audit standards for AI output, and an AI Center of Excellence."
)
_LENDING_BRIEFING = (
    "## Company DNA\n"
    "Its dominant motion combines capital deployment, underwriting speed, and relationship lending.\n"
    "Value engine: moving capital to owners rapidly while defending underwriting accuracy and claims of fairness.\n"
)
_ACTUARIAL_IDS = ("cert_fsa_001", "edu_columbia_ms_001")


def test_credit_underwriting_and_bare_claims_do_not_map_to_insurance() -> None:
    reqs = canonical_requirement_ids(f"{_LENDING_ROLE}\n{_LENDING_JD}\n{_LENDING_BRIEFING}")
    assert "insurance_core_modernization" not in reqs
    assert "regulated_ai_governance" in reqs
    assert "insurance_core_modernization" in canonical_requirement_ids("P&C carrier insurance underwriting workbench")


def test_lending_executive_mandate_does_not_elevate_actuarial_credentials() -> None:
    route = resolve_mandate_route(target_role=_LENDING_ROLE, jd_text=_LENDING_JD, briefing_text=_LENDING_BRIEFING)
    assert not set(_ACTUARIAL_IDS) & set(route.credential_elevation_ids)


def test_generic_ai_executive_fallback_no_longer_elevates_fsa() -> None:
    route = resolve_mandate_route(target_role="Chief AI Officer", jd_text="Enterprise AI strategy and governance.")
    assert "cert_fsa_001" not in route.credential_elevation_ids


def test_bank_model_risk_without_actuarial_requirement_routes_s4_to_governance() -> None:
    route = resolve_mandate_route(
        target_role="Chief Risk Officer",
        jd_text="Global bank CCAR stress testing, Basel capital, SR 11-7 model risk governance for AI.",
    )
    assert not set(_ACTUARIAL_IDS) & set(route.credential_elevation_ids)
    quant_route = resolve_mandate_route(
        target_role="Chief Risk Officer",
        jd_text="Global bank CCAR stress testing, economic capital and stochastic derivatives model risk governance.",
    )
    assert "cert_fsa_001" in quant_route.credential_elevation_ids


def test_insurance_and_payer_mandates_keep_domain_credentials() -> None:
    ins = resolve_mandate_route(
        target_role="Chief AI Officer, Regulated Insurance",
        jd_text="Solvency II capital modeling, reserving, Guidewire claims modernization, and actuarial risk oversight.",
    )
    assert {"cert_fsa_001", "edu_columbia_ms_001"} <= set(ins.credential_elevation_ids)
    payer = resolve_mandate_route(
        target_role="Chief Data & AI Officer (CDAO)",
        jd_text="National healthcare payer optimizing medical loss ratio (MLR), HIPAA analytics, and biostatistics.",
    )
    assert "edu_columbia_ms_001" in payer.credential_elevation_ids


def test_relevance_gate_passes_ungated_ids_and_dedupes() -> None:
    kept = jd_relevant_credential_elevation_ids(
        ["cert_fsa_001", "cert_aws_sa_pro_001", "cert_aws_sa_pro_001", "edu_columbia_ms_001"],
        ("regulated_ai_governance",),
    )
    assert kept == ("cert_aws_sa_pro_001",)
    assert jd_relevant_credential_elevation_ids(["cert_fsa_001"], ("actuarial_quant_hpc",)) == ("cert_fsa_001",)


def test_selector_and_router_share_one_requirement_vocabulary() -> None:
    assert selector._canonical_requirement_ids is ssot.canonical_requirement_ids
    assert selector._CANONICAL_REQUIREMENT_PATTERNS is ssot.CANONICAL_REQUIREMENT_PATTERNS


def test_lending_executive_summary_plan_drops_credential_root_and_elevation() -> None:
    plan, _ordered, _allowed = build_selected_graph_evidence_plan_for_section(
        repo_root=REPO,
        section_id="executive_summary",
        target_role=_LENDING_ROLE,
        jd_text=_LENDING_JD,
        briefing_text=_LENDING_BRIEFING,
    )
    assert plan["credential_elevation_ids"] == []
    assert "insurance_core_modernization" not in plan["canonical_jd_requirement_ids"]
    assert "reb_early_career_credentials_quantitative_pedigree" not in plan["selected_nodes"]
