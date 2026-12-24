"""Six real postings from six industries, with the plan checks two tests share.

The pinned end-to-end benchmark (tests/end_to_end/test_exec_summary_v2_multi_jd_e2e.py) runs them in the environment it is
given; test_six_postings_semantic_match.py runs them with the semantic match off and on.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from apps_rg.runtime.c0.resume_graph_allocation import build_whole_resume_graph_allocation
from apps_rg.runtime.contracts.prompt_validator_vocab_ssot import row_states_result

RG_ROOT = Path(__file__).resolve().parents[2]
TARGETING_DIR = RG_ROOT / "src" / "apps_rg" / "config" / "targeting"

SIX_CANONICAL_JDS: tuple[dict[str, Any], ...] = (
    {
        "case_id": "truist_fde",
        "company": "Truist Financial Corporation",
        "role": "Head of Forward Deployed Engineering",
        "jd_file": "truist_head_forward_deployed_engineering_jd.txt",
        "brief_file": "truist_head_forward_deployed_engineering_briefing.md",
        "is_insurance": False,
    },
    {
        "case_id": "citi_ai_strategy",
        "company": "Citigroup",
        "role": "Head of AI Strategy",
        "jd_file": "citi_head_of_ai_strategy_jd.txt",
        "brief_file": "citi_head_of_ai_strategy_briefing.md",
        "is_insurance": False,
    },
    {
        "case_id": "anthropic_partnerships",
        "company": "Anthropic",
        "role": "Manager, Applied AI Architecture & Partnerships",
        "jd_file": "anthropic_manager_applied_ai_architecture_partnerships_jd.txt",
        "brief_file": "anthropic_manager_applied_ai_architecture_partnerships_briefing.md",
        "is_insurance": False,
    },
    {
        "case_id": "brown_brown_insurance",
        "company": "Brown & Brown",
        "role": "SVP IT Strategy & Innovation",
        "jd_file": "brown_brown_svp_it_strategy_innovation_jd.txt",
        "brief_file": "brown_brown_svp_it_strategy_innovation_briefing.md",
        "is_insurance": True,
    },
    {
        "case_id": "neo4j_vp_product",
        "company": "Neo4j",
        "role": "VP Product Management, Agentic AI",
        "jd_file": "neo4j_vp_product_management_agentic_ai_jd.txt",
        "brief_file": "neo4j_vp_product_management_agentic_ai_briefing.md",
        "is_insurance": False,
    },
    {
        "case_id": "invesco_advanced_eng",
        "company": "Invesco",
        "role": "Global Head of Advanced Engineering",
        "jd_file": "invesco_global_head_advanced_engineering_jd.txt",
        "brief_file": "invesco_global_head_advanced_engineering_briefing.md",
        "is_insurance": False,
    },
)

# Every plan gives the summary one verified scale statement: the Unify team and its revenue (operator decision of
# 12/22/2026; the 105-person team stays in the Slalom section), or the partner channel and its revenue.
SUMMARY_SCALE_SENTENCES: dict[str, str] = {
    "reb_unify_platform_commercialization_leadership": "Scaled the engineering organization from 8 to 28 around reusable agentic IP, generating $22M in revenue.",
    "reb_unify_partner_channel_cosell": "Generated $3M in partner-derived revenue from a global AI channel program, pairing cloud alliances with joint solution blueprints.",
}


def posting_texts(case: dict[str, Any]) -> tuple[str, str]:
    """(job description, company briefing) of one case."""
    return tuple((TARGETING_DIR / case[key]).read_text(encoding="utf-8") for key in ("jd_file", "brief_file"))  # type: ignore[return-value]


def plan_for_posting(case: dict[str, Any]) -> dict[str, Any]:
    """The production whole-resume plan for one case, in the current environment."""
    jd_text, brief_text = posting_texts(case)
    bundle = build_whole_resume_graph_allocation(
        repo_root=RG_ROOT, target_role=case["role"], jd_text=jd_text, briefing_text=brief_text
    )
    return bundle["allocation_plan"]


def summary_rows(plan: dict[str, Any], case_id: str) -> list[dict[str, Any]]:
    """The plan's summary claims, checked for what holds with the semantic match off or on."""
    rows = [r for r in plan["assignments"] if r["section_id"] == "executive_summary"]
    assert len(rows) >= 3
    fourth = next((r for r in rows if r["claim_unit_id"] == "executive_summary:claim:04"), None)
    assert fourth is None or row_states_result(fourth), f"a fourth claim without a result on {case_id}"
    roots = {str(r["root_id"]) for r in rows}
    assert "reb_slalom_engineering_practice_leadership" not in roots
    assert roots & set(SUMMARY_SCALE_SENTENCES), f"no verified leadership-scale work in the summary on {case_id}"
    return rows
