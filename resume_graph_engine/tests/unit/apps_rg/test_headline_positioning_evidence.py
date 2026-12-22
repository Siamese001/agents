"""Unit tests for headline title anchor derivation and positioning evidence (Wave 2)."""

from __future__ import annotations

from apps_rg.runtime.sections.headline_lane import _rewrite_machine_headline_segments
from apps_rg.runtime.sections.headline_pa import _format_allocation_authority_block
from apps_rg.runtime.sections.headline_positioning_evidence import (
    derive_headline_title_anchor,
    infer_headline_prefix,
)
from apps_rg.runtime.sections.headline_v2 import candidate_3word_subsequences


def test_derive_headline_title_anchor_returns_capability_value_prop() -> None:
    anchor = derive_headline_title_anchor("Senior Vice President, Enterprise Architecture")
    assert anchor == "Enterprise AI Platform Architect"
    assert not anchor.startswith(("SVP", "Senior Vice President", "VP", "CTO", "Chief"))
    assert 2 <= len(anchor.split()) <= 5
    assert infer_headline_prefix("Senior Vice President, Enterprise Architecture") == anchor


def test_derive_headline_title_anchor_variants() -> None:
    assert derive_headline_title_anchor("Senior Vice President, AI Strategy") == "Enterprise AI Transformation Leader"
    assert derive_headline_title_anchor("VP, Head of Artificial Intelligence") == "Enterprise AI Transformation Leader"
    assert derive_headline_title_anchor("SVP Enterprise Architecture") == "Enterprise AI Platform Architect"
    assert derive_headline_title_anchor("Senior Vice President") == "Enterprise AI Platform Leader"
    assert derive_headline_title_anchor("Head of Forward Deployed Engineering") == "Applied AI Platform Leader"
    assert derive_headline_title_anchor("VP of AI Engineering") == "Production AI Platform Leader"


def test_allocation_authority_block_and_repairs_forbid_backoffice_labels() -> None:
    plan = {
        "allocation_assignments": [
            {
                "section_id": "headline",
                "claim_unit_id": "headline:skill:01",
                "root_id": "reb_unify_agentic_platform_architecture",
            },
            {
                "section_id": "headline",
                "claim_unit_id": "headline:skill:02",
                "root_id": "reb_ibm_aws_modernization_architecture",
            },
            {
                "section_id": "headline",
                "claim_unit_id": "headline:skill:03",
                "root_id": "reb_ey_erm_risk_governance",
            },
        ]
    }
    block = _format_allocation_authority_block(plan, prefix="Enterprise AI Platform Leader")
    # Only generic capability words: the pillar statement gate refuses it, so the prompt never recommends it.
    assert "Agentic AI Platforms" not in block
    assert "Cloud Data Modernization" in block
    assert "Regulated Insurance Governance" in block
    assert "Three Lines Governance" in block
    assert "Client Adoption Systems" in block

    rewritten, changes = _rewrite_machine_headline_segments(
        "Enterprise AI Platform Leader | Three Lines Governance | Hyperscaler Alliance Ecosystem | Client Adoption Systems"
    )
    assert rewritten == (
        "Enterprise AI Platform Leader | Regulated Insurance Governance "
        "| Hyperscaler Partner Ecosystem | Cloud Data Modernization"
    )
    assert len(changes) == 3
    assert candidate_3word_subsequences("Three Lines Risk Governance") == [
        "Regulated Insurance Governance"
    ]
