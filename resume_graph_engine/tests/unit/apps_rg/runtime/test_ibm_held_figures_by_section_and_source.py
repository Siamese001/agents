"""apps-test-model: LAW. A held IBM figure is masked by the section it is shown for and by whose work its source is.

The first mask knew four kinds of id and read every other as "not IBM": a skill whose only sources are IBM still
showed "$15M" to the Skills and headline writers and judges, and rows cited as "ibm_bullets:bul_ibm_002" or
"exp_ibm_001" showed "30%" to the whole-resume review.
"""
from __future__ import annotations

import json
from typing import Any

import pytest

from apps_rg.runtime.assembly import full_resume_llm_coherence as coherence
from apps_rg.runtime.contracts.metric_lexical_primitives import IBM_HELD_FIGURE_PLACEHOLDER as HIDDEN
from apps_rg.runtime.judges import ibm_held_source_mask as mask
from apps_rg.runtime.judges.executive_summary_judge_packet import enrich_allowed_fact_packet_for_judges
from apps_rg.runtime.judges.grade_only_judge_packet import attach_episode_evidence
from apps_rg.runtime.judges.ibm_held_source_mask import mask_ibm_held_figures

ALLIANCE = "Structured multi-year hyperscaler alliances generating $15M in incremental revenue through co-sell motions."
UPSELL = "Bundled AI and data services with cloud partners, increasing upsell opportunities by 30%."


@pytest.mark.parametrize(
    "source",
    [
        "skill_sr_w12_hyperscaler_alliance_co_sell",
        "skill_finance_cost_optimization_dashboards",
        "skill_sales_modernization_deals_15m",
        "ibm_bullets:bul_ibm_002",
        "bul_ibm_002",
        "exp_ibm_001",
        "fact_revenue_ops_004",
        "an_id_nothing_knows",
    ],
)
def test_ibm_work_and_work_nobody_can_place_hide_the_held_figures(source: str) -> None:
    shown = mask_ibm_held_figures("Closed $15M and cut cost by 40%, with 20%, $30M, $10M and 99.9% beside it.", source_id=source)
    assert shown == f"Closed {HIDDEN} and cut cost by {HIDDEN}, with 20%, $30M, $10M and 99.9% beside it."


@pytest.mark.parametrize("source", ["fact_sales_accounts_005", "bul_unify_002", "exp_unify_001", "an_id_nothing_knows"])
def test_another_employers_own_figure_stays(source: str) -> None:
    text = next(t for t in mask._inventory().texts["fact_sales_accounts_005"].split(" | ") if "30%" in t and len(t.split()) > 4)
    assert mask_ibm_held_figures(text, source_id=source) == text


def test_a_joint_label_never_hides_an_employers_own_figure_in_its_own_section() -> None:
    """``fact_partnerships_gtm_003`` is labeled "IBM / Unify Consulting"; the 30% upsell is Unify's approved metric."""
    own = "30% upsell increase via cloud and streaming vendor co-sell bundling"
    source = "fact_partnerships_gtm_003"
    assert mask._owners(source)[0] == {True, False}
    assert mask_ibm_held_figures(own, source_id=source, section_id="unify_bullets") == own
    # A figure Unify's own text does not state stays hidden there, and an IBM section hides them all.
    other = "Cut the cost of the run by 40% for a regulated financial client"
    assert HIDDEN in mask_ibm_held_figures(other, source_id=source, section_id="unify_bullets")
    for section_id in ("ibm_bullets", "ibm_narrative", "competencies"):
        assert HIDDEN in mask_ibm_held_figures(own, source_id=source, section_id=section_id)


@pytest.mark.parametrize("packet_for", [attach_episode_evidence, enrich_allowed_fact_packet_for_judges], ids=["skills_headline", "summary"])
def test_a_skill_row_is_read_by_the_facts_its_skill_is_bound_to(packet_for: Any) -> None:
    rows = [
        {"fact_id": "competencies:skill:19", "skill_id": "skill_sr_w12_hyperscaler_alliance_co_sell", "claim_text": ALLIANCE},
        {"fact_id": "headline:skill:03", "skill_id": "skill_sr_w12_hyperscaler_alliance_co_sell", "raw_chunk": ALLIANCE},
        {"fact_id": "fact_sales_accounts_005", "claim_text": UPSELL},
    ]
    skills, headline, unify = packet_for(rows)
    assert "$15M" not in json.dumps([skills, headline]) and HIDDEN in skills["claim_text"] and HIDDEN in headline["raw_chunk"]
    assert unify["claim_text"] == UPSELL


def test_an_employer_label_the_inventory_corrects_moves_the_mask_with_it(monkeypatch: pytest.MonkeyPatch) -> None:
    """``fact_governance_003`` said "EY / IBM" until 12/23/2026; the mask follows the label, not the id."""
    text = "Implemented data lineage that cut regulatory reporting errors by 40%."
    assert mask_ibm_held_figures(text, source_id="fact_governance_003") == text
    inventory = mask._inventory()
    names, words = mask._known_employers()
    old_label = inventory._replace(employers={**inventory.employers, "fact_governance_003": mask._employers("EY / IBM", words, names)})
    monkeypatch.setattr(mask, "_inventory", lambda: old_label)
    mask._owners.cache_clear()
    try:
        assert HIDDEN in mask_ibm_held_figures(text, source_id="fact_governance_003")
    finally:
        mask._owners.cache_clear()


def test_the_whole_resume_packet_hides_them_in_every_part_of_an_ibm_section(monkeypatch: pytest.MonkeyPatch) -> None:
    metric = {"metric": "30% cost optimization", "claim_text": ALLIANCE, "approved": True, "role_episode_bundle_id": "reb_x"}
    monkeypatch.setattr(coherence, "_load_approved_metric_outcome_nodes", lambda: {"metric_x": metric})

    def packet(section_id: str, fact_id: str) -> dict[str, Any]:
        snapshot = {
            "claim_ledger": [{"claim_text": "Structured hyperscaler alliances through co-sell motions.", "source_fact_ids": [fact_id, "metric_x"]}],
            "selected_fact_plan": {"facts": [{"fact_id": fact_id, "claim_text": ALLIANCE, "metric_values": ["30% cost optimization"]}]},
        }
        return coherence.build_full_resume_evidence_packet({"sections": [{"section_id": section_id, "l2_output_snapshot": snapshot}]})

    for fact_id in ("ibm_bullets:bul_ibm_002", "exp_ibm_001", "unlisted_row"):
        section = json.dumps(packet("ibm_bullets", fact_id)["sections"][0])
        assert "$15M" not in section and "30%" not in section, fact_id
        assert "verified_claim_metrics" in section and HIDDEN in section
