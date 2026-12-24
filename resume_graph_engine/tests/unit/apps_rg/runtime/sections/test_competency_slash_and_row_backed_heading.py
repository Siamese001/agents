"""apps-test-model: LAW. A Skills term spells its words out, and a heading fits every row under it.

The 12/23 redraft of the Skills section was refused twice by both judges: "Propose/execute agent handoff
contract design" reads as shorthand, and "Cloud Architecture" stood over data catalogs and governance.
"""
from __future__ import annotations

import pytest

from apps_rg.runtime.contracts.prompt_validator_vocab_ssot import COMPETENCY_INTERNAL_NAME_RULE, COMPETENCY_SIBLING_PHRASE_RULE
from apps_rg.runtime.reasoning.competencies_graph_pool import allocated_competency_category_headers
from apps_rg.runtime.sections.competency_category_labels import header_covers_every_row
from apps_rg.runtime.validators.competencies_x2 import find_opaque_internal_shorthand


@pytest.mark.parametrize(
    ("term", "hit"),
    [
        ("Propose/execute agent handoff contract design", "Propose/execute"),
        ("GraphRAG grounding with dense/sparse/exact retrieval", "dense/sparse/exact"),
        ("Agent-to-human/tool handoffs", "Agent-to-human/tool"),
        ("AI/ML engineering leadership", None),
        ("Hybrid-cloud CI/CD and release security", None),
        ("Propose and execute agent handoff contract design", None),
        ("OAuth/OIDC access design", None),
        ("AWS/Azure platform migration", None),
        ("Kafka/Flink event pipelines", None),
        ("GenAI/ML product delivery", None),
        ("MLOps/LLMOps release controls", None),
        ("dbt/Airflow data pipelines", None),
    ],
)
def test_two_ordinary_words_joined_by_a_slash_are_shorthand(term: str, hit: str | None) -> None:
    assert find_opaque_internal_shorthand(term) == hit


def test_the_writer_is_told_the_slash_rule_and_shown_no_slash_term_as_an_example() -> None:
    assert "'propose/execute' is shorthand" in COMPETENCY_INTERNAL_NAME_RULE
    assert "dense/sparse" not in COMPETENCY_SIBLING_PHRASE_RULE


def _headers(*skills: str, bundle: str = "ccb_distributed_systems_engineering") -> dict[str, str]:
    return allocated_competency_category_headers(
        [
            {"section_id": "competencies", "claim_unit_id": f"competencies:skill:{i:02d}", "competency_bundle_id": bundle, "skill_id": s}
            for i, s in enumerate(skills, 13)
        ]
    )


def test_a_heading_one_row_does_not_back_gives_way_to_the_broader_label() -> None:
    cloud = ("skill_sr_cloud_data_platform_engineering", "skill_p2_tech_reference_architecture")
    assert _headers(*cloud) == {"ccb_distributed_systems_engineering": "Cloud Architecture"}
    assert _headers(*cloud, "skill_sr_enterprise_portfolio_data_governance") == {"ccb_distributed_systems_engineering": ""}


def test_a_row_fits_a_heading_by_the_pillar_the_ledger_files_it_under() -> None:
    """These rows never say "agent"; all 20 postings lost the agentic heading for it."""
    rows = ("skill_governed_agentic_systems_architecture", "skill_deterministic_route_selection", "skill_sandboxed_execution_design")
    assert _headers(*rows, bundle="ccb_agentic_platforms") == {"ccb_agentic_platforms": "Governed Agentic AI Platform Architecture"}
    assert not header_covers_every_row("Governed Agentic AI Platform Architecture", [["skill_engineering_organization_leadership"]])


def test_each_row_needs_only_one_of_the_areas_a_heading_names() -> None:
    header = "AI Governance, Model Risk & Compliance"
    assert header_covers_every_row(header, [["skill_hitl_escalation_architecture"], ["skill_risk_model_risk"]])
    assert not header_covers_every_row(header, [["skill_risk_model_risk"], ["skill_reusable_ai_ip_design"]])
    assert header_covers_every_row("A Header The Producer Never Writes", [["skill_reusable_ai_ip_design"]])
