"""ADV4-7: the cross-section metric pattern carries no employer figure phrase.

``METRIC_PATTERN`` listed the Unify cycle-time figure ("6 months to 3 weeks") and "99.9%" as their
own alternatives. Both sat behind a general alternative that already matches at the same position
("6 months" via the duration alternative, "99.9%" via the percent alternative), so neither could
ever match: the phrases were dead employer literals. The pattern now holds only general shapes and
finds exactly what it found before.
"""

from __future__ import annotations

import re

from apps_rg.runtime.contracts.metric_lexical_primitives import METRIC_PATTERN

# The pattern as it stood before ADV4-7, kept here only to pin that the cleanup changed nothing.
_PATTERN_BEFORE = re.compile(
    r"(\d+(?:\.\d+)?%|\$[\d,.]+[MBK]?|\d+\s*(?:months?|weeks?|days?)|99\.9%|6 months to 3 weeks)",
    re.IGNORECASE,
)

_SAMPLES = (
    "Compressed lab-to-production cycles from 6 months to 3 weeks while holding 99.9% uptime.",
    "Cut release time from 16 MONTHS TO 3 WEEKS and raised availability to 99.95%.",
    "Generated $22M in IP-led revenue, expanded gross margins by 20%, scaled from 8 to 28.",
    "Delivered $1,200,000.50K savings in 30 days, 2 weeks ahead of a 6 month plan; 99.9 % SLA.",
    "six months to three weeks; 6months to 3weeks; 0.5% drift; $3.5M SOW; 105 engineers.",
    "",
)


def test_the_metric_pattern_names_no_employer_figure() -> None:
    assert "6 months to 3 weeks" not in METRIC_PATTERN.pattern
    assert "99\\.9%" not in METRIC_PATTERN.pattern
    assert METRIC_PATTERN.flags & re.IGNORECASE


def test_the_metric_pattern_finds_exactly_what_it_found_before() -> None:
    for sample in _SAMPLES:
        assert METRIC_PATTERN.findall(sample) == _PATTERN_BEFORE.findall(sample), sample
    assert METRIC_PATTERN.findall(_SAMPLES[0]) == ["6 months", "3 weeks", "99.9%"]
