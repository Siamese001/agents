"""A role narrative states a plain mandate, and never gives the whole team one project's purpose.

Run 44's live OpenAI CLI rehearsal:
- Slalom narrative: the whole 105-person team was given "a mandate to turn enterprise AI and analytics
  work into production systems that executives could trust for high-stakes decisions"; only one
  knowledge-graph system's facts speak of high-stakes executive briefings. X2 now fails the mandate
  (``x2_narrative_team_mandate_scope``; across 91 distinct saved narratives it fires on this one only).
- Unify narrative: the mandate was stacked metaphors ("set the course of the agentic AI platform
  roadmap, steward the commercial charter behind it, and anchor runtime governance").
Every narrative writer, the Unify and IBM narrative writers included, is told ``NARRATIVE_MANDATE_RULE``
as the ``natural_narrative_flow`` check its judges ask.
"""
from __future__ import annotations

import pytest

from apps_rg.runtime.contracts.prompt_validator_vocab_ssot import NARRATIVE_MANDATE_RULE
from apps_rg.runtime.sections.section_prompt_authority_ssot import collect_executable_prompt_corpus
from apps_rg.runtime.validators.narrative_mandate_scope_x2 import (
    NARRATIVE_TEAM_MANDATE_SCOPE_GATE_ID,
    narrative_team_mandate_scope_gates,
)

RUN_44_SLALOM_NARRATIVE = (
    "Directed 105 software engineers and data leaders serving an energy and utility company, with a mandate "
    "to turn enterprise AI and analytics work into production systems that executives could trust for "
    "high-stakes decisions."
)
RUN_44_LEDGER = [
    {
        "claim_text": RUN_44_SLALOM_NARRATIVE,
        "source_fact_ids": [
            "reb_slalom_engineering_practice_leadership",
            "reb_slalom_bitemporal_graphrag_uwg",
            "reb_slalom_live_copilot_acoustic_airgap",
        ],
    }
]


def _gate(text: str) -> dict:
    ledger = [{**RUN_44_LEDGER[0], "claim_text": text}]
    (row,) = [r for r in narrative_team_mandate_scope_gates(text, {"facts": []}, ledger) if r["gate_id"] == NARRATIVE_TEAM_MANDATE_SCOPE_GATE_ID]
    assert row["gate_id"] == NARRATIVE_TEAM_MANDATE_SCOPE_GATE_ID and row["gate_type"] == "DETERMINISTIC_V2"
    return row


def test_run_44_team_mandate_borrowed_from_one_project_fails_closed() -> None:
    row = _gate(RUN_44_SLALOM_NARRATIVE)
    assert row["pass"] is False
    (found,) = row["observed_value"]
    assert found["scope_fact_ids"] == ["reb_slalom_engineering_practice_leadership"]
    assert {"executives", "trust", "high", "stakes", "decisions"} <= set(found["unstated_words"])
    assert NARRATIVE_MANDATE_RULE in row["failure_reason"]


def test_a_mandate_the_team_fact_states_passes() -> None:
    row = _gate(
        "Directed 105 software engineers and data leaders serving an energy and utility company, with a mandate "
        "to convert fixed-capacity staffing into outcome-governed AI and analytics delivery."
    )
    assert row["pass"] is True, row["observed_value"]


def test_a_team_sentence_without_a_mandate_clause_is_not_judged() -> None:
    row = _gate("Directed 105 software engineers and data leaders across 33 enterprise AI and analytics charters.")
    assert row["pass"] is True


@pytest.mark.parametrize("section_id", ("slalom_narrative", "insurtech_narrative", "unify_narrative", "ibm_narrative"))
def test_every_narrative_writer_is_told_to_write_a_plain_true_mandate(section_id: str) -> None:
    assert NARRATIVE_MANDATE_RULE in collect_executable_prompt_corpus(section_id)
    assert "steward the commercial charter" in NARRATIVE_MANDATE_RULE
