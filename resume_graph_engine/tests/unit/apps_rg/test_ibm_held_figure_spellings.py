"""The held-figure scanner normalizes money and percent spellings (W5 re-attack NEW-3).

The hold matched "$15M" / "$15 million" / "30%" / "30 percent" only, so "$15MM", "USD 15M",
"$15,000,000", "fifteen million dollars", "thirty percent" or "30 pct" walked past the producer
filter, the pre-drafting plan check and the IBM X2 hold gates. The one scanner now reads each
spelling as its canonical figure; a different number never matches.
"""
from __future__ import annotations

import pytest

from apps_rg.runtime.c0.allocation.slot_candidates import slot_may_offer_metric
from apps_rg.runtime.contracts.metric_lexical_primitives import (
    IBM_HELD_FIGURE_PLACEHOLDER,
    redact_ibm_held_figures,
    scan_held_figures,
    scan_ibm_held_figures,
    strip_held_figures,
)
from apps_rg.runtime.sections.ibm_role_episode_evidence import scan_forbidden_metrics_in_text

HELD_SPELLINGS = (
    ("$15MM in alliance revenue", "$15M"),
    ("USD 15M in alliance revenue", "$15M"),
    ("US$15 million in alliance revenue", "$15M"),
    ("$15,000,000 in alliance revenue", "$15M"),
    ("15,000,000 dollars in alliance revenue", "$15M"),
    ("15 million in alliance revenue", "$15M"),
    ("fifteen million dollars in alliance revenue", "$15M"),
    ("Fifteen-million in alliance revenue", "$15M"),
    ("$15-million alliance revenue", "$15M"),
    ("15M USD alliance revenue", "$15M"),
    ("$15 M alliance revenue", "$15M"),
    ("15MM alliance revenue", "$15M"),
    ("cut run cost thirty percent", "30%"),
    ("a 30-percent cost cut", "30%"),
    ("cut run cost 30 pct", "30%"),
    ("cut run cost 30 per cent", "30%"),
    ("Thirty Percent lower run cost", "30%"),
    ("twenty-five percent faster", "25%"),
    ("twenty five per cent faster", "25%"),
    ("thirty-five percent fewer findings", "35%"),
    ("forty percent faster submissions", "40%"),
    ("fifty percent faster onboarding", "50%"),
    ("50-percent faster onboarding", "50%"),
    ("30-45% lower cost", "30%"),
    ("20 to 30% lower cost", "30%"),
)

NOT_HELD = (
    "$150M portfolio",
    "150% pipeline growth",
    "$30M cloud and AI transformation portfolio",
    "1.5M users",
    "$1.5M savings",
    "13% lift",
    "$15.5M program",
    "$15,000 grant",
    "$15,000,000,000 market",
    "0.50% error rate",
    "50.5% share",
    "one hundred thirty percent growth",
    "thirty-one percent growth",
    "fifteen percent growth",
    "115 million records",
    "USD 150M fund",
    "Modernization Deals 15m",
    "$10-150M budget",
    "$115-120M fund",
    "$20-30M portfolio",
    "skill_customer_satisfaction_nps_25pct",
)


@pytest.mark.parametrize(
    "span",
    ["30-40%", "30 to 40%", "30\u201345 percent", "20-30%", "thirty to forty percent",
     "$10-15M", "$15\u201320M", "$10M-$15M", "$10 to $15 million", "USD 10-15M", "15 to 20 million"],
)
def test_a_range_with_a_held_end_is_masked_whole(span: str) -> None:
    assert redact_ibm_held_figures(f"cut run cost by {span} in a year") == "cut run cost by [held figure] in a year"


@pytest.mark.parametrize("text,figure", HELD_SPELLINGS)
def test_each_spelling_is_its_held_figure(text: str, figure: str) -> None:
    assert scan_ibm_held_figures(text) == [figure]
    assert scan_held_figures(text, section_id="ibm_narrative") == [figure]
    # The IBM X2 hold gates and the producers read the same scanner.
    assert scan_forbidden_metrics_in_text(text) == [figure]
    assert slot_may_offer_metric("ibm_bullets", "ibm_bullets:bul_ibm_001", text) is False


@pytest.mark.parametrize("text", NOT_HELD)
def test_other_numbers_are_not_held(text: str) -> None:
    assert scan_ibm_held_figures(text) == []
    assert scan_forbidden_metrics_in_text(text) == []
    assert slot_may_offer_metric("ibm_bullets", "ibm_bullets:bul_ibm_001", text) is True


@pytest.mark.parametrize("text,figure", HELD_SPELLINGS)
def test_redaction_and_strip_cover_every_spelling(text: str, figure: str) -> None:
    assert IBM_HELD_FIGURE_PLACEHOLDER in redact_ibm_held_figures(text)
    assert scan_ibm_held_figures(strip_held_figures(text, section_id="ibm_bullets")) == []


def test_executive_summary_keeps_fifty_percent() -> None:
    assert scan_held_figures("fifty percent faster onboarding", section_id="executive_summary") == []
    assert scan_held_figures("thirty percent lower cost", section_id="executive_summary") == ["30%"]
