"""V10 initial-generation prompt: display metric weave (S3–S5) aligned with judge executive_signal."""

from __future__ import annotations

from pathlib import Path

from apps_rg.repository_layout import resolve_apps_rg_path
from apps_rg.runtime.sections.executive_summary_composition import (
    build_executive_summary_composition_plan,
    format_composition_plan_for_pa,
)
from apps_rg.runtime.sections.executive_summary_generation_grade_contract import (
    generation_law_digest_text,
)
from apps_rg.runtime.sections.executive_summary_pa import (
    compile_executive_summary_prompt,
)
from apps_rg.runtime.sections.executive_summary_synthesis_contract import (
    FSA_CREDENTIAL_FACT_ID,
    QUANT_METRIC_DISPLAY_FACT_ID,
    SENTENCE_ARC_SVP_STRATEGY,
    format_s6_briefing_forward_targeting_anchor,
)

REPO = Path(__file__).resolve().parents[3]
TEMPLATE = resolve_apps_rg_path(
    REPO, "prompt_assembly", "templates", "executive_summary.generate_scratch_v1.yaml"
)


def test_template_v10_metric_weave_slots():
    raw = TEMPLATE.read_text(encoding="utf-8")
    assert "EXEC_SUMMARY_PROMPT_JUDGE_ALIGNED_V10" in raw
    assert 'version: "2.0"' in raw
    assert "display_metric_weave_contract" in raw
    assert "skeptical hiring committee reads the summary in six seconds" in raw
    assert "material_metrics_surfaced_in_display" in raw
    assert "not metric inventory coverage" not in raw


def test_svp_sentence_arc_requires_display_metrics():
    assert [row["arc_role"] for row in SENTENCE_ARC_SVP_STRATEGY] == [
        "strategy_thesis",
        "platform_and_scale_proof",
        "governance_and_quant_proof",
        "enterprise_capstone",
    ]
    _thesis, platform, governance, capstone = (row["guidance"] for row in SENTENCE_ARC_SVP_STRATEGY)
    assert "$22m" not in platform.lower()
    assert "revenue/margin outcomes from allowed facts" in platform
    assert "allowed percentage metrics woven naturally into prose" in governance
    assert "stress-testing" in governance
    assert "grounded in cited source_fact_ids" in capstone
    assert "never open with 'Looking ahead,'" in capstone


def test_brown_composition_plan_s5_metric_and_s6_forward_binding():
    facts = [
        {
            "fact_id": "fact_quant_hpc_001",
            "claim_text": "Trimmed stress-testing cycles by 40%.",
        },
        {
            "fact_id": "fact_quant_hpc_003",
            "claim_text": "FSA credential and capital modeling foundation.",
        },
        {
            "fact_id": "fact_engineering_platform_006",
            "claim_text": "$22M IP-led revenue.",
        },
    ]
    plan = build_executive_summary_composition_plan(
        selected_facts=facts,
        allowed_fact_ids={
            "fact_quant_hpc_001",
            "fact_quant_hpc_003",
            "fact_engineering_platform_006",
        },
        target_role="SVP IT Strategy & Innovation",
        target_company="Brown & Brown",
        briefing_text="decentralized business units and innovation mandate for brokerage IT",
        jd_text="enterprise architecture and multi-year IT strategy roadmap",
    )
    binding = plan.get("s5_metric_binding") or {}
    assert binding.get("metric_display_fact_id") == QUANT_METRIC_DISPLAY_FACT_ID
    assert binding.get("credential_fact_id") == FSA_CREDENTIAL_FACT_ID
    assert "leadership-first" in str(plan.get("target_picture") or "").lower()
    assert len(plan["sentence_arc"]) == len(SENTENCE_ARC_SVP_STRATEGY)
    role_fit = next(b for b in plan["brushstrokes"] if b["brushstroke_id"] == "B4_business_role_fit")
    assert QUANT_METRIC_DISPLAY_FACT_ID in role_fit["required_fact_ids"]
    assert "decentralized" in str(plan.get("s6_targeting_forward_anchor") or "").lower()
    block = format_composition_plan_for_pa(plan)
    assert "s5_metric_binding" in block
    assert "TARGETING_FORWARD_ANCHOR" in block


def test_s6_briefing_forward_targeting_anchor_brown_themes():
    anchor = format_s6_briefing_forward_targeting_anchor(
        briefing_text="decentralized operating units innovation incubation",
        jd_text="enterprise architecture governance",
    )
    assert "jd_used_as_proof=false" in anchor
    assert "decentralized" in anchor.lower()
    assert "innovation" in anchor.lower()


def test_strategy_compile_includes_display_ledger_parity_and_metric_weave():
    payload = {
        "run_id": "v10_metric_weave_run",
        "target_title": "SVP, IT Strategy & Innovation",
        "target_company": "Brown & Brown",
        "jd_text": "enterprise architecture innovation",
        "briefing": "insurance brokerage IT strategy",
        "allowed_fact_ids": [
            "fact_engineering_platform_006",
            "fact_governance_003",
            "fact_quant_hpc_001",
        ],
        "proof_pool_metadata": {
            "proof_pool_type": "augmented_skills_graph",
            "graph_skills_proof_pool": True,
        },
        "selected_fact_plan": {
            "facts": [
                {
                    "fact_id": "fact_engineering_platform_006",
                    "claim_text": "Productized platform services, $22M IP-led revenue, 20% margin.",
                },
                {
                    "fact_id": "fact_governance_003",
                    "claim_text": "Cut regulatory reporting errors by 40%.",
                },
                {
                    "fact_id": "fact_quant_hpc_001",
                    "claim_text": "Trimmed stress-testing cycles by 40%.",
                },
            ],
        },
    }
    out = compile_executive_summary_prompt(payload, run_id=payload["run_id"])
    content = "\n".join(str(m.get("content") or "") for m in out.artifact.messages)
    assert "display_metric_weave_contract" in content
    assert "DISPLAY_LEDGER_PARITY" in content
    assert "material dollar/percent" in content.lower() or "dollar/percent" in content


def test_composition_plan_block_includes_display_ledger_parity():
    plan = build_executive_summary_composition_plan(
        selected_facts=[
            {"fact_id": "fact_engineering_platform_006", "claim_text": "$22M revenue."},
        ],
        allowed_fact_ids={"fact_engineering_platform_006"},
        target_role="SVP IT Strategy & Innovation",
        target_company="Brown & Brown",
        proof_pool_metadata={"graph_skills_proof_pool": True},
    )
    block = format_composition_plan_for_pa(plan)
    assert "DISPLAY_LEDGER_PARITY" in block


def test_generation_law_digest_mentions_display_metric_weave():
    digest = generation_law_digest_text()
    assert "Display metric weave" in digest or "display metric weave" in digest.lower()
    assert "leadership first" in digest.lower() or "leadership-first" in digest.lower()
    assert "appear directly in display prose" in digest
