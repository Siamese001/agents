"""The summary has at least four sentences. With fewer claims, the fourth tells one approved claim that both the writer
and its judges are given: in the raw notes alone, one judge took that claim as proof and the other refused the draft."""
from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from apps_rg.runtime.c0.c0_fact_anchor import approved_claim_for_the_extra_sentence
from apps_rg.runtime.c0.resume_graph_allocation import build_whole_resume_graph_allocation
from apps_rg.runtime.c0.section_proof_loader import load_section_proof_for_lane
from apps_rg.runtime.judges.executive_summary_judge_packet import enrich_allowed_fact_packet_for_judges
from apps_rg.runtime.model_free_preflight.plan_replay import bundle_bound
from apps_rg.runtime.sections.executive_summary_allocated_claims import extra_sentence_prompt_line

GOVERNANCE = "reb_unify_regulated_enterprise_ai_governance"
GOVERNANCE_ROW: dict[str, Any] = {
    "fact_id": GOVERNANCE,
    "claim_text": "Established regulated financial-services AI governance, model-risk controls, and automated compliance verification workflows",
    "metric_values": ["40% faster regulatory compliance submissions via LLM document intelligence"],
    "linked_source_fact_ids": ["fact_governance_001", "fact_governance_002", "fact_governance_005", "fact_rag_insurance_001"],
    "allocation_claim_unit_ids": ["executive_summary:claim:01"],
}
PLATFORM_ROW: dict[str, Any] = {
    "fact_id": "reb_unify_agentic_platform_architecture",
    "claim_text": "Architected and owned a multi-layer agentic AI platform control plane",
    "metric_values": [],
    "linked_source_fact_ids": ["fact_engineering_platform_001"],
    "allocation_claim_unit_ids": ["executive_summary:claim:02", "executive_summary:claim:03"],
}


def test_the_writer_and_the_judges_get_the_same_approved_claim() -> None:
    rows = [GOVERNANCE_ROW, PLATFORM_ROW]
    fact_id, claim = approved_claim_for_the_extra_sentence(rows)
    assert fact_id == GOVERNANCE and "insurance use cases" in claim
    line = extra_sentence_prompt_line({"facts": rows})
    assert claim in line and f"cite {GOVERNANCE}" in line
    governance, platform = enrich_allowed_fact_packet_for_judges(rows)
    assert governance["display_override_text"].endswith(claim) and "40%" in governance["display_override_text"]
    assert "display_override_text" not in platform
    assert enrich_allowed_fact_packet_for_judges([governance, platform])[0] == governance


def test_a_plan_with_a_claim_for_every_sentence_changes_nothing() -> None:
    full = [GOVERNANCE_ROW, {**PLATFORM_ROW, "allocation_claim_unit_ids": [f"executive_summary:claim:0{n}" for n in (2, 3, 4)]}]
    assert approved_claim_for_the_extra_sentence(full) == ("", "")
    assert extra_sentence_prompt_line({"facts": full}) == ""
    assert "insurance" not in enrich_allowed_fact_packet_for_judges(full)[0]["display_override_text"]


def test_a_claim_with_an_unallocated_figure_or_no_result_is_never_the_extra_one() -> None:
    row = {**GOVERNANCE_ROW, "linked_source_fact_ids": ["fact_governance_001", "fact_governance_005"]}  # 35%; states no result
    assert approved_claim_for_the_extra_sentence([row]) == ("", "")
    assert approved_claim_for_the_extra_sentence([{**GOVERNANCE_ROW, "allocation_claim_unit_ids": []}]) == ("", "")


RG_ROOT = Path(__file__).resolve().parents[3]
ADOPTION_ROW: dict[str, Any] = {
    "fact_id": "reb_unify_enterprise_adoption_revenue",
    "claim_text": "",
    "metric_values": [],
    "allocation_claim_unit_ids": ["executive_summary:claim:01"],
}


@pytest.mark.parametrize(
    "claim",
    [
        "Scaled ML engineering organization from 8 to 28 specialists, including senior engineers and platform leads.",
        "Led 40 engineers and reduced the time a release takes.",
    ],
)
def test_a_claim_that_gives_a_team_size_is_never_the_extra_one(monkeypatch: pytest.MonkeyPatch, claim: str) -> None:
    from apps_rg.runtime.c0 import c0_fact_anchor

    def claim_for(text: str) -> str:
        ledger = {"fact_x": {"claim_text": text, "allowed_resume_use": "allowed"}}
        monkeypatch.setattr(c0_fact_anchor, "_load_canonical_fact_corpora", lambda _root: ({}, ledger))
        return approved_claim_for_the_extra_sentence([{**ADOPTION_ROW, "linked_source_fact_ids": ["fact_x"]}])[1]

    assert claim_for(claim) == ""
    other_work = "Automated release checks and reduced the time a release takes."
    assert claim_for(other_work) == other_work


@pytest.mark.parametrize("semantic", [False, True], ids=["semantic_match_off", "semantic_match_on"])
def test_the_summary_of_a_private_equity_posting_is_asked_for_the_team_once(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, semantic: bool
) -> None:
    """The adoption episode links the claim that the team grew from 8 to 28, which the leadership claim tells."""
    if semantic and not (RG_ROOT / "artifacts/apps_rg/fact_inventory/augmented_skills_graph.sqlite").is_file():
        pytest.skip(reason="the generated skills graph the semantic match reads is not in this checkout")
    for name in ("APPS_RG_EMBEDDING_ENABLED", "EMBEDDING_ENABLED"):
        monkeypatch.setenv(name, "1" if semantic else "0")
    monkeypatch.delenv("CHROMA_PERSIST_DIR", raising=False)  # set by another test, it refuses a run without the match
    role = "Operating Partner, AI & Cloud Transformation"
    posting = (
        "Private equity Operating Partner driving portfolio EBITDA growth, gross margin expansion, "
        "P&L value creation, AWS cloud modernization, and governed AI transformation across financial companies."
    )
    bundle = build_whole_resume_graph_allocation(repo_root=RG_ROOT, target_role=role, jd_text=posting)
    args = SimpleNamespace(
        jd_text=posting, briefing="A private equity firm.", target_company="Example Capital", target_title=role, target_role=role, base_resume_ref=""
    )
    with bundle_bound(SimpleNamespace(as_mapping=lambda: bundle), tmp_path):
        plan = dict(load_section_proof_for_lane(section_id="executive_summary", args=args, repo_root=RG_ROOT)[0].selected_fact_plan)
    facts = plan["facts"]
    assert {"reb_unify_enterprise_adoption_revenue", "reb_unify_platform_commercialization_leadership"} <= {f["fact_id"] for f in facts}
    assert "8 to 28" not in extra_sentence_prompt_line(plan)
    adoption = next(f for f in enrich_allowed_fact_packet_for_judges(facts) if f["fact_id"] == "reb_unify_enterprise_adoption_revenue")
    assert "8 to 28" not in str(adoption.get("display_override_text") or "")
