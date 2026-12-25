"""Unit tests for the three-part headline: its shape, its lead and the labels it may not carry."""

from __future__ import annotations

import pytest

from apps_rg.runtime.validators.headline_quality_x2 import (
    check_headline_no_narrowing_it_labels,
    check_headline_positioning_families,
    check_headline_seniority_floor,
)
from apps_rg.runtime.validators.headline_x2 import has_valid_headline_prefix, headline_shape_issues, headline_word_count

PILLARS = "Agentic AI Platforms | Insurance Governance"


def test_three_part_value_prop_headline_passes() -> None:
    hl = "Agentic AI Platform Leader | Autonomous Software Delivery | Regulated AI Governance"
    assert check_headline_seniority_floor(hl).passed is True
    assert check_headline_no_narrowing_it_labels(hl).passed is True
    assert check_headline_positioning_families(hl).passed is True
    assert headline_shape_issues(hl) == []


def test_capability_value_prop_terms_permitted_and_inflated_job_titles_rejected() -> None:
    for seg0 in ("Enterprise AI Transformation Leader", "Regulated Agentic AI Architect", "Production AI Platform Leader"):
        hl = f"{seg0} | {PILLARS}"
        assert has_valid_headline_prefix(hl) is True
        assert check_headline_seniority_floor(hl).passed is True
        assert check_headline_no_narrowing_it_labels(hl).passed is True
        assert headline_shape_issues(hl) == []

    for inflated in ("SVP Engineering", "SVP Enterprise Architecture", "Chief AI Officer", "CTO", "Senior Vice President"):
        hl = f"{inflated} | {PILLARS}"
        assert has_valid_headline_prefix(hl) is False
        assert check_headline_seniority_floor(hl).passed is False
        assert headline_shape_issues(hl)


@pytest.mark.parametrize(
    ("headline", "problem"),
    [
        (f"Production AI Platform Leader | {PILLARS} | Cloud Data Modernization", "segments=4"),
        ("Production AI Platform Leader | Agentic AI Platforms", "segments=2"),
        ("Enterprise AI Transformation Leader | Governed Agentic AI Platforms | Regulated Insurance Governance", "word_count=11"),
        ("AI Architect | Agentic Platforms | Runtime Governance", "word_count=6"),
        ("Enterprise AI Transformation Leader | Infrastructure Modernization | Telecommunications Orchestration", "characters="),
        ("AI Platform Leader | Human Governance | Multi-Agent Orchestration", "hyphenated words ['Multi-Agent']"),
    ],
)
def test_each_shape_fault_is_named(headline: str, problem: str) -> None:
    assert problem in str(headline_shape_issues(headline))


def test_a_hyphenated_pair_counts_as_two_words() -> None:
    assert headline_word_count("Multi-Agent Orchestration") == headline_word_count("Multi Agent Orchestration") == 3
