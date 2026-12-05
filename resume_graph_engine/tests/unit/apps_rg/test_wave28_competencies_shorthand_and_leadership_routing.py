"""Wave 28 regression tests: opaque internal runtime shorthand guard & ccb_engineering_leadership category routing."""
from __future__ import annotations

from apps_rg.runtime.reasoning.competencies_graph_pool import (
    has_forbidden_competency_jargon,
    is_engineering_leadership_misrouted_cloud_security_term,
    preserve_allocated_competency_terms_in_merged,
)
from apps_rg.runtime.sections.competencies_pa import load_competencies_template_slots
from apps_rg.runtime.validators.competencies_x2 import (
    check_engineering_leadership_category_routing,
    find_opaque_internal_shorthand,
    run_competencies_x2_gates,
)


def _sample_categories(
    *,
    agentic_term_3: str = "Tool-sandboxed agent execution controls",
    leadership_terms: list[dict] | None = None,
) -> list[dict]:
    lead = leadership_terms or [
        {
            "text": "Founder-led cloud-native engineering firm creation",
            "source_fact_id": "exp_insurtech_001",
            "source_fact_ids": ["exp_insurtech_001"],
            "allocation_claim_unit_id": "competencies:skill:07",
            "source_skill_ids": ["skill_sr_insurtech_cto_it_enablement"],
        },
        {
            "text": "Scaling ML and AI engineering organizations",
            "source_fact_id": "fact_governance_005",
            "source_fact_ids": ["fact_governance_005"],
        },
        {
            "text": "C-suite AI strategy and stakeholder alignment",
            "source_fact_id": "fact_consulting_002",
            "source_fact_ids": ["fact_consulting_002"],
        },
    ]
    return [
        {
            "category_id": "ai_platform_leadership",
            "category_label": "AI Platform Leadership",
            "resume_display_label": "Governed Agentic AI Platform Architecture",
            "competency_bundle_id": "ccb_agentic_platforms",
            "source_fact_ids": ["fact_governance_005", "reb_unify_regulated_enterprise_ai_governance"],
            "terms": [
                {
                    "text": "Multi-agent orchestration with managed checkpoints",
                    "source_fact_id": "fact_governance_005",
                    "source_fact_ids": ["fact_governance_005"],
                },
                {
                    "text": "Deterministic policy-gated agentic routing",
                    "source_fact_id": "reb_unify_regulated_enterprise_ai_governance",
                    "source_fact_ids": ["reb_unify_regulated_enterprise_ai_governance"],
                },
                {
                    "text": agentic_term_3,
                    "source_fact_id": "fact_governance_005",
                    "source_fact_ids": ["fact_governance_005"],
                },
            ],
        },
        {
            "category_id": "governance_risk_compliance",
            "category_label": "Governance, Risk & Compliance",
            "resume_display_label": "AI Governance, Model Risk & Compliance",
            "competency_bundle_id": "ccb_runtime_governance",
            "source_fact_ids": ["fact_governance_005"],
            "terms": [
                {
                    "text": "Executive AI governance councils and accountability",
                    "source_fact_id": "fact_governance_005",
                    "source_fact_ids": ["fact_governance_005"],
                },
                {
                    "text": "Three-lines-of-defense ERM and BCBS 239 oversight",
                    "source_fact_id": "fact_consulting_002",
                    "source_fact_ids": ["fact_consulting_002"],
                },
                {
                    "text": "Fail-closed policy gates and compliance verification",
                    "source_fact_id": "fact_governance_005",
                    "source_fact_ids": ["fact_governance_005"],
                },
            ],
        },
        {
            "category_id": "data_analytics_modernization",
            "category_label": "Data & Analytics Modernization",
            "resume_display_label": "Cloud Architecture, Streaming & High-Performance Compute",
            "competency_bundle_id": "ccb_distributed_systems_engineering",
            "source_fact_ids": ["exp_insurtech_001"],
            "terms": [
                {
                    "text": "AWS shared-responsibility infrastructure controls",
                    "source_fact_id": "exp_insurtech_001",
                    "source_fact_ids": ["exp_insurtech_001"],
                },
                {
                    "text": "Microservices migration for high availability",
                    "source_fact_id": "exp_insurtech_001",
                    "source_fact_ids": ["exp_insurtech_001"],
                },
                {
                    "text": "Real-time AWS Kinesis streaming ingestion",
                    "source_fact_id": "exp_insurtech_001",
                    "source_fact_ids": ["exp_insurtech_001"],
                },
            ],
        },
        {
            "category_id": "engineering_delivery_leadership",
            "category_label": "Engineering & Delivery Leadership",
            "resume_display_label": "Executive AI & Engineering Leadership",
            "competency_bundle_id": "ccb_engineering_leadership",
            "source_fact_ids": ["exp_insurtech_001", "fact_governance_005", "fact_consulting_002"],
            "terms": lead,
        },
    ]


def test_fix_a_opaque_internal_shorthand_blocked_in_x2_and_graph_pool() -> None:
    assert find_opaque_internal_shorthand("Bounded execution without direct durable writes") == "direct durable writes"
    assert find_opaque_internal_shorthand("Bounded L2 execution for agent workflows") == "bounded l2 execution"
    assert find_opaque_internal_shorthand("Tool-sandboxed agent execution") is None
    assert find_opaque_internal_shorthand("Governed agentic execution boundaries") is None

    assert has_forbidden_competency_jargon("Bounded execution without direct durable writes") is True
    assert has_forbidden_competency_jargon("Bounded L2 execution without direct durable writes") is True
    assert has_forbidden_competency_jargon("Governed agentic execution platform boundaries") is False

    bad_cats = _sample_categories(agentic_term_3="Bounded execution without direct durable writes")
    gates = {
        g.gate_id: g
        for g in run_competencies_x2_gates(
            competencies=bad_cats,
            parsed_output={"categories": bad_cats, "selected_fact_plan": {}, "claim_ledger": [], "jd_alignment": {"targeting_only": True}},
            claim_ledger=[],
            jd_text="VP Head of AI",
            bullet_texts_lower=[],
            resume_support_blob="agent execution orchestration governance aws",
            allowed_fact_ids={"fact_governance_005", "reb_unify_regulated_enterprise_ai_governance", "exp_insurtech_001", "fact_consulting_002"},
            runtime_generation_status="REAL_LLM",
        )
    }
    assert gates["x2_competencies_no_opaque_internal_shorthand"].pass_ is False
    assert "direct durable writes" in str(gates["x2_competencies_no_opaque_internal_shorthand"].observed_value).lower()

    good_cats = _sample_categories(agentic_term_3="Governed agentic execution boundaries")
    good_gates = {
        g.gate_id: g
        for g in run_competencies_x2_gates(
            competencies=good_cats,
            parsed_output={"categories": good_cats, "selected_fact_plan": {}, "claim_ledger": [], "jd_alignment": {"targeting_only": True}},
            claim_ledger=[],
            jd_text="VP Head of AI",
            bullet_texts_lower=[],
            resume_support_blob="agent execution orchestration governance aws",
            allowed_fact_ids={"fact_governance_005", "reb_unify_regulated_enterprise_ai_governance", "exp_insurtech_001", "fact_consulting_002"},
            runtime_generation_status="REAL_LLM",
        )
    }
    assert good_gates["x2_competencies_no_opaque_internal_shorthand"].pass_ is True


def test_fix_b_engineering_leadership_routing_blocks_cloud_strategy_and_security_readiness() -> None:
    misrouted_lead = [
        {
            "text": "Founder-led cloud-native engineering firm creation",
            "source_fact_id": "exp_insurtech_001",
            "source_fact_ids": ["exp_insurtech_001"],
            "allocation_claim_unit_id": "competencies:skill:07",
            "source_skill_ids": ["skill_sr_insurtech_cto_it_enablement"],
        },
        {
            "text": "Public-versus-private cloud strategy for insurers",
            "source_fact_id": "reb_insurtech_public_vs_private_cloud_strategy",
            "source_fact_ids": ["reb_insurtech_public_vs_private_cloud_strategy"],
        },
        {
            "text": "Insurer security and standards readiness",
            "source_fact_id": "reb_insurtech_insurance_regulatory_cloud_adoption_standards",
            "source_fact_ids": ["reb_insurtech_insurance_regulatory_cloud_adoption_standards"],
        },
    ]
    bad_cats = _sample_categories(leadership_terms=misrouted_lead)
    ok, reason = check_engineering_leadership_category_routing(bad_cats)
    assert ok is False
    assert reason is not None
    assert "ccb_engineering_leadership" in reason

    assert is_engineering_leadership_misrouted_cloud_security_term(misrouted_lead[1]) == (
        True,
        "ccb_distributed_systems_engineering",
    )
    assert is_engineering_leadership_misrouted_cloud_security_term(misrouted_lead[2]) == (
        True,
        "ccb_runtime_governance",
    )
    assert is_engineering_leadership_misrouted_cloud_security_term(misrouted_lead[0]) == (False, "")

    # Verify preserve_allocated_competency_terms_in_merged strips opaque shorthand from ccb_agentic_platforms
    # and strips unallocated cloud/security terms from ccb_engineering_leadership while replenishing cleanly.
    merged = preserve_allocated_competency_terms_in_merged(
        paths=[],
        merged_parsed={
            "categories": _sample_categories(
                agentic_term_3="Bounded execution without direct durable writes",
                leadership_terms=misrouted_lead,
            )
        },
        allowed_fact_ids={
            "exp_insurtech_001",
            "fact_governance_005",
            "fact_consulting_002",
            "reb_unify_regulated_enterprise_ai_governance",
            "reb_insurtech_public_vs_private_cloud_strategy",
            "reb_insurtech_insurance_regulatory_cloud_adoption_standards",
        },
        allocation_assignments=[
            {
                "section_id": "competencies",
                "claim_unit_id": "competencies:skill:07",
                "skill_id": "skill_sr_insurtech_cto_it_enablement",
                "fact_id": "exp_insurtech_001",
                "root_id": "reb_insurtech_founder_led_market_creation",
            }
        ],
        target_role_profile="insurance_agentic_ai",
    )
    out_cats = merged["categories"]
    agentic_cat = next(c for c in out_cats if c["competency_bundle_id"] == "ccb_agentic_platforms")
    agentic_texts = [t["text"] for t in agentic_cat["terms"]]
    assert all(find_opaque_internal_shorthand(txt) is None for txt in agentic_texts)
    assert len(agentic_texts) >= 3

    lead_cat = next(c for c in out_cats if c["competency_bundle_id"] == "ccb_engineering_leadership")
    lead_ok, lead_reason = check_engineering_leadership_category_routing(out_cats)
    assert lead_ok is True, lead_reason
    assert len(lead_cat["terms"]) >= 3
    assert any(t.get("allocation_claim_unit_id") == "competencies:skill:07" for t in lead_cat["terms"])


def test_pa_slots_template_bans_opaque_shorthand_and_enforces_leadership_routing() -> None:
    slots = load_competencies_template_slots()
    s0 = slots["S0"].lower()
    assert "direct durable writes" in s0
    assert "bounded l2 execution" in s0
    assert "tool-sandboxed agent execution" in s0
    assert "public-versus-private cloud" in s0
    assert "insurer security/standards readiness" in s0
