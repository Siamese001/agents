"""apps-test-model: LAW. A shared team growth is told in an ordinary sentence, with both figures and this team.

The Unify intro writer was told three things at once: write "engineering organization from 8 to 28" exactly,
make the group the object of "led" or "directed", and end the clause at the group. It wrote "Directed Unify
Consulting's engineering organization from 8 to 28", which both judges refused as unreadable, and its rewrite
turn then asked for "zero digits". The writer rule, the check and the rewrite turn now agree.
"""
from __future__ import annotations

from typing import Any

import pytest

from apps_rg.runtime.c0.allocation.detail_ownership import decide_detail_ownership
from apps_rg.runtime.contracts.prompt_validator_vocab_ssot import (
    ROLE_SCOPE_GATE_ID,
    narrative_figure_rule,
    reserved_detail_gates,
    reserved_details_prompt_block,
    shared_team_size_exact_rule,
)

_GREW = "Productized the platform and scaled the engineering organization from 8 to 28."


def _plan() -> dict[str, Any]:
    rows = [
        {"section_id": "executive_summary", "root_id": "reb_grew", "root_claim_text": _GREW},
        {"section_id": "acme_bullets", "root_id": "reb_build", "root_claim_text": "Built a runtime."},
        {"section_id": "acme_narrative", "root_id": "reb_grew", "counts_toward_global_uniqueness": False, "root_claim_text": _GREW},
    ]
    return {"detail_ownership": decide_detail_ownership({"assignments": rows})["acme_narrative"]}


def _gate(text: str) -> dict[str, Any]:
    row, = [r for r in reserved_detail_gates(text, _plan()) if r["gate_id"] == ROLE_SCOPE_GATE_ID]
    return row


@pytest.mark.parametrize(
    "text",
    [
        "Led an engineering organization that grew from 8 to 28 people, with a mandate for governed AI.",
        "Directed an engineering organization that grew from 8 to 28 people and set the platform roadmap.",
        "Grew the engineering organization from 8 to 28, and set the platform roadmap.",
        "Grew the engineering organization from 8 to 28 people and owned the AI roadmap for regulated clients.",
        "Grew the team from 8 to 28 engineers while owning the platform roadmap.",
        "Led an engineering organization, growing it from 8 to 28 people, and set the roadmap.",
        "Built the engineering organization, scaling from 8 to 28 people.",
        "Led the engineering organization, which grew from 8 to 28 people.",
        "Led an engineering organization that more than tripled, from 8 to 28 people.",
        "Led an engineering organization that grew from 8 people to 28 people.",
        "Directed the engineering organization as it grew from 8 to 28 people, and set the platform roadmap.",
        "Directed the engineering organization as it grew from 8 to 28 engineers.",
        "Led an engineering organization that grew from 8 to 28 people in two years, serving 12 clients in 2023.",
        "Led an engineering organization that grew to 28 people, up from 8, on one platform.",
        "Grew the engineering organization from 8 to 28 people and moved its agents to GPT-4 and Llama 3.",
        "Grew the engineering organization from 8 to 28 people on a GPT-4 engineering platform.",
    ],
)
def test_a_natural_growth_sentence_passes_and_counts_as_the_shared_figure(text: str) -> None:
    row = _gate(text)
    assert row["pass"] is True, row["failure_reason"]
    assert row["observed_value"]["shared_scale_figures_stated"]


@pytest.mark.parametrize(
    ("text", "reason"),
    [
        ("Led an engineering organization that grew from 8 to 38 people.", "does not state 8 to 28"),
        ("Led an engineering organization that grew from 8 to 38.", "head count of 38, which does not state 8 to 28"),
        ("Led an engineering organization that grew from 8 to 28 people and later to 40.", "head count of 40"),
        ("Led an engineering organization that grew from eight to thirty-eight people.", "head count of 38"),
        ("Led an engineering organization that grew from 8 to 28+ people.", "head count of 28+"),
        ("Led an engineering organization that grew from 28 to 8 people.", "backwards"),
        ("Directed the engineering organization as it grew from 28 to 8 people.", "backwards"),
        ("Directed the engineering organization as it grew from 8 to 38 people.", "head count of 38"),
        ("Directed the engineering organization as it grew by 28 people.", "gives 28 without the other figure"),
        ("Directed the engineering organization as it grew from 8 to 28 managers.", "from 8 to 28 to managers"),
        ("Directed an engineering organization that grew from 8 to 28 managers.", "from 8 to 28 to managers"),
        ("Directed the engineering organization as it grew from 8 leaders to 28 leaders.", "from 8 to 28 to leaders"),
        ("Directed the engineering organization as it grew from 8 to 28 banking clients.", "from 8 to 28 to clients"),
        ("Directed the engineering organization as it grew regulated banking clients from 8 to 28.", "from 8 to 28 to clients"),
        ("Took the engineering organization from twenty-eight engineers to eight.", "backwards"),
        ("Led the engineering organization of Unify, a 40-person team.", "head count of 40"),
        ("Grew the engineering organization to 28 people.", "gives 28 without the other figure"),
        ("Led a 28-person engineering organization.", "gives 28 without the other figure"),
        ("Led the engineering organization and grew the sales organization from 8 to 28 people.", "to another group"),
    ],
)
def test_wrong_figures_one_figure_or_another_team_are_refused(text: str, reason: str) -> None:
    row = _gate(text)
    assert row["pass"] is False
    assert reason in row["failure_reason"]


def test_the_writer_rule_gives_the_sentences_the_check_accepts_and_no_instruction_against_them() -> None:
    block = reserved_details_prompt_block(_plan())
    for sentence in (
        "grew the engineering organization from 8 to 28 people",
        "directed the engineering organization as it grew from 8 to 28 people",
    ):
        assert f'"{sentence}"' in block
        assert _gate(sentence.capitalize() + ".")["pass"] is True
    assert "exactly as the evidence states it" not in block
    assert "end that clause at the group" not in block
    assert "end that clause at the growth" in block
    assert "naming the whole group as written" not in block
    assert "never a rounded" not in shared_team_size_exact_rule(_plan()) and "20+" in block


def test_the_rewrite_turn_allows_the_figures_the_plan_gives_and_no_others() -> None:
    rule = narrative_figure_rule(_plan())
    assert "from 8 to 28" in rule and "except" in rule and "zero digits" not in rule
    assert narrative_figure_rule({}) == "zero digits/$/%"


def test_an_unrelated_figure_beside_no_team_word_is_not_read_as_a_partial_growth() -> None:
    assert _gate("Led the engineering organization, shipping 8 releases for regulated clients.")["pass"] is True
