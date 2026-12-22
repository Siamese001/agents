"""Claim binding accepts exactly the prompt-sanctioned "N+" lower bound (1 significant digit floor)."""
from __future__ import annotations

import pytest

from apps_rg.runtime.c0.resume_graph_claim_binding import _binding_for_claim
from apps_rg.runtime.contracts.metric_lexical_primitives import (
    one_significant_digit_lower_bound,
    renders_sanctioned_lower_bound,
)

_ASSIGNMENTS = [
    {
        "section_id": "executive_summary",
        "claim_unit_id": "executive_summary:claim:02",
        "root_id": "reb_scale_root",
        "skill_id": "skill_scale",
        "fact_id": "fact_scale_001",
        "root_claim_scope": "stewarding $25M+ in cumulative SOW portfolio value across delivery pods of 105 engineers",
        "metric_outcome_id": "",
        "metric_value": "",
        "metric_unit": "",
        "graph_path_ids": ["root:reb_scale_root"],
        "edge_ids": [],
        "citation_refs": ["fact_scale_001"],
    }
]


@pytest.mark.parametrize(
    ("verified", "expected"),
    [("105", "100"), ("25", "20"), ("22", "20"), ("1,200", "1000"), ("7", "7"), ("2.5", "2"), ("", ""), ("abc", "")],
)
def test_one_significant_digit_lower_bound(verified: str, expected: str) -> None:
    assert one_significant_digit_lower_bound(verified) == expected


def test_lower_bound_requires_plus_marker_and_exact_floor() -> None:
    assert renders_sanctioned_lower_bound("a $20M+ client portfolio", "20", "25")
    assert not renders_sanctioned_lower_bound("a $20M client portfolio", "20", "25")
    assert not renders_sanctioned_lower_bound("a $10M+ client portfolio", "10", "25")


def _bind(text: str) -> list[str]:
    _binding, failures = _binding_for_claim(
        {"claim_text": text, "source_fact_ids": ["fact_scale_001"]},
        ordinal=2,
        section_id="executive_summary",
        allocation_digest="a" * 64,
        assignments=_ASSIGNMENTS,
    )
    return failures


@pytest.mark.parametrize(
    "text",
    [
        "Directed 105 engineers across a $25M+ client portfolio with zero workstreams escalated as off track.",
        "Directed 100+ engineers across a $20M+ client portfolio with zero workstreams escalated as off track.",
    ],
)
def test_verified_or_sanctioned_lower_bound_binds(text: str) -> None:
    assert "rendered_metric_exact_value_unit_binding_failed" not in _bind(text)


@pytest.mark.parametrize(
    "text",
    [
        "Directed 105 engineers across a $20M client portfolio with zero workstreams escalated as off track.",
        "Directed 105 engineers across a $10M+ client portfolio with zero workstreams escalated as off track.",
        "Directed 105 engineers across a $30M+ client portfolio with zero workstreams escalated as off track.",
    ],
)
def test_unsanctioned_dollar_figures_still_fail(text: str) -> None:
    assert "rendered_metric_exact_value_unit_binding_failed" in _bind(text)
