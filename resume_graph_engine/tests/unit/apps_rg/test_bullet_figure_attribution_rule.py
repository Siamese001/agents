"""Every employment-bullet writer keeps each figure on the work its fact credits it to.

Run 44's live OpenAI CLI rehearsal: a Unify bullet credited a $5M ACV to licensing (its fact credits
CFO-aligned workflow adoption) and an IBM bullet credited 99.9% uptime to "migration sequences", a
mechanism no IBM fact names. A deterministic check of either was measured and is not reliable (the
figure-to-antecedent test flagged 16 of 24 figure bullets of runs 42 and 44; novel mechanism bigrams
appear in 33 of 34 saved bullets), so the writer is told the rule its grounding judge grades.
"""
from __future__ import annotations

import pytest

from apps_rg.runtime.contracts.prompt_validator_vocab_ssot import (
    BULLET_EPISODE_GROUNDING_CHECK,
    BULLET_FIGURE_ATTRIBUTION_RULE,
)
from apps_rg.runtime.sections.section_prompt_authority_ssot import collect_executable_prompt_corpus


def test_the_rule_is_part_of_the_grounding_check_the_judges_grade() -> None:
    assert BULLET_FIGURE_ATTRIBUTION_RULE in BULLET_EPISODE_GROUNDING_CHECK.rule
    assert "its fact's own words" in BULLET_FIGURE_ATTRIBUTION_RULE


@pytest.mark.parametrize("section_id", ("slalom_bullets", "insurtech_bullets", "unify_bullets", "ibm_bullets"))
def test_every_bullet_writer_keeps_each_figure_on_the_work_its_fact_credits(section_id: str) -> None:
    assert BULLET_FIGURE_ATTRIBUTION_RULE in collect_executable_prompt_corpus(section_id)
