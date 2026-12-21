"""The brief's invented-leader filter removes invented names, and only those, with their source markers.

A live brief on 12/21/2026 lost a true sentence: "Ask Julian Rosen, CEO ..." was read as a person called
"Ask Julian Rosen", who is in no source. The sentence went, its markers "[9][14]" stayed as loose text, and the
brief judge rejected the draft for them.
"""
from __future__ import annotations

import pytest

from apps_research.engines.company_brief.targeting_brief import _CompanyBriefTargetingBriefMixin as Brief

NOTES = "- Operator briefing: Dana Rivers is CEO of Northwind Labs. Omar Haddad is a founder."


def _filter(markdown: str) -> str:
    return Brief._drop_unsupported_named_leadership_claims(markdown, research_notes=NOTES)


@pytest.mark.parametrize("opening", sorted(Brief._ADVICE_OPENING_WORDS))
def test_an_advice_line_about_a_real_leader_is_kept_exactly(opening: str) -> None:
    line = f"- {opening} Dana Rivers, CEO of the company, about the launch in November 2026. [9][14]"
    assert _filter(line) == line


@pytest.mark.parametrize(
    "line",
    [
        "- Ask Jordan Blake, CEO of the company, about the launch. [9][14]",
        "- Ask Dana Blake, CEO of the company, about the launch. [9][14]",
        "- Jordan Blake is CEO of the company. [9]",
        "Jordan Blake is CEO of the company. [9][14]",
    ],
)
def test_an_invented_leader_is_removed_with_its_source_markers(line: str) -> None:
    assert _filter(f"- Kept line. [1]\n{line}\n- Second kept line. [2]") == "- Kept line. [1]\n- Second kept line. [2]"


def test_the_true_sentences_around_an_invented_one_keep_their_bullet_and_markers() -> None:
    line = "- Jordan Blake is CEO. [3] Dana Rivers is CEO. [9][14] The office is in Oslo. [2]"
    assert _filter(line) == "- Dana Rivers is CEO. [9][14] The office is in Oslo. [2]"


def test_an_opening_word_before_a_product_is_not_a_person() -> None:
    line = "- Stress Azure hosting work, because the chief executive names it as the platform. [1]"
    assert _filter(line) == line
