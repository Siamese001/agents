"""apps-test-model: LAW. A held IBM figure reaches no writer and no judge, in any section.

The 12/23 Skills packets showed "drive 30% cost optimization" (held for IBM) to the writer and both judges: only
the IBM bullets' own packet masked it. The number alone decides nothing: Unify's own 30% upsell stays.
"""
from __future__ import annotations

import json

import pytest

from apps_rg.runtime.contracts.metric_lexical_primitives import IBM_HELD_FIGURE_PLACEHOLDER, redact_ibm_held_figures
from apps_rg.runtime.judges.executive_summary_judge_packet import enrich_allowed_fact_packet_for_judges
from apps_rg.runtime.judges.grade_only_judge_packet import attach_episode_evidence, compact_candidate_output_for_judge
from apps_rg.runtime.judges.ibm_held_source_mask import mask_ibm_held_figures, states_ibm_work
from apps_rg.runtime.judges.judge_evidence_statements import judge_evidence_block, rows_with_authorized_figures

IBM_RESULT = "Deployed transparent budget dashboards that drive 30% cost optimization for senior finance teams."
UNIFY_RESULT = "Bundled AI and data services with cloud partners, increasing upsell opportunities by 30%."
ROWS = [
    {"fact_id": "fact_revenue_ops_004", "claim_text": IBM_RESULT, "raw_chunk": IBM_RESULT},
    {"fact_id": "reb_ibm_data_modeling_bi_decision_support", "role_episode_bundle_id": "reb_ibm_data_modeling_bi_decision_support", "raw_chunk": IBM_RESULT},
    {"fact_id": "fact_sales_accounts_005", "claim_text": UNIFY_RESULT},
]


def _held(text: str) -> bool:
    return redact_ibm_held_figures(text) != text


@pytest.mark.parametrize(
    "shown",
    [
        lambda: attach_episode_evidence(ROWS),
        lambda: attach_episode_evidence({"facts": ROWS})["facts"],
        lambda: enrich_allowed_fact_packet_for_judges(ROWS),
        lambda: compact_candidate_output_for_judge({"selected_fact_plan": {"facts": ROWS}})["selected_fact_plan"]["facts"],
        lambda: rows_with_authorized_figures(ROWS, {"facts": ROWS}),
    ],
    ids=["section_judges", "section_judges_mapping", "summary_judges", "judge_copy_of_the_plan", "summary_writer"],
)
def test_every_packet_masks_the_held_figure_in_ibm_work_only(shown) -> None:
    ibm, bundle, unify = shown()
    for row in (ibm, bundle):
        text = json.dumps(row, ensure_ascii=False)
        assert not _held(text)
        assert IBM_HELD_FIGURE_PLACEHOLDER in text
    assert unify["claim_text"] == UNIFY_RESULT


def test_the_writer_reads_the_same_masked_statement_as_its_judges() -> None:
    block = judge_evidence_block(ROWS)
    assert "transparent budget dashboards" in block and "30% cost optimization" not in block
    assert "upsell opportunities by 30%" in block


def test_whose_work_it_is_comes_from_the_source_never_from_the_figure() -> None:
    assert states_ibm_work("fact_revenue_ops_004") is True
    assert states_ibm_work("metric_unify_cosell_bundling_upsell_30pct") is False
    assert states_ibm_work("no_such_source") is None
    assert mask_ibm_held_figures(IBM_RESULT, source_id="no_such_source") == IBM_RESULT
    assert "20%" in mask_ibm_held_figures("Cut costs by 20% and 30%.", source_id="fact_revenue_ops_004")
    # A row inside an IBM row follows its own source.
    nested = {"fact_id": "bul_ibm_001", "rows": [{"fact_id": "fact_sales_accounts_005", "claim_text": UNIFY_RESULT}, "saved 40%"]}
    masked = mask_ibm_held_figures(nested)["rows"]
    assert masked[0]["claim_text"] == UNIFY_RESULT and "40%" not in masked[1]
