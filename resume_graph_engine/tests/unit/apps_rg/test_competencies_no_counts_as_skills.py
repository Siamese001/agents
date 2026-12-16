"""A skills term must not carry a role's head count or growth range.

Run f2123e9f6f43 listed "Engineering organization scaling from 8 to 28" as a skill while a
role bullet stated the same growth, so the whole-resume review failed both judges on a
repeated figure. Counts belong to the role section that owns them.
"""
from __future__ import annotations

import pytest

from apps_rg.runtime.sections.competencies_rigor import (
    check_competencies_no_metrics_as_skills_without_capability_context,
)


def _grid(term: str) -> list[dict[str, object]]:
    return [{"category_label": "Executive AI & Engineering Leadership", "terms": [term]}]


@pytest.mark.parametrize(
    "term",
    [
        "Engineering organization scaling from 8 to 28",
        "Leadership of 105 software engineers",
        "Directing 100+ engineers",
        "Delivery for 12 insurers across 40 clients",
    ],
)
def test_counts_and_growth_ranges_are_rejected(term: str) -> None:
    ok, reason = check_competencies_no_metrics_as_skills_without_capability_context(_grid(term))
    assert ok is False and reason and "metric_value_as_competency" in reason


@pytest.mark.parametrize(
    "term",
    [
        "SOC 2 and ISO 27001 control alignment",
        "GPT-4 and Python 3 evaluation services",
        "3-tier architecture modernization",
        "24x7 production operations",
        "Maturity uplift from level 4 to level 5 governance",
    ],
)
def test_versioned_names_and_standards_still_pass(term: str) -> None:
    ok, reason = check_competencies_no_metrics_as_skills_without_capability_context(_grid(term))
    assert ok is True, reason
