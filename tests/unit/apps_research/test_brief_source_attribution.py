"""Targeting brief source attribution: markers, the Sources section, and what the X2 judge is sent."""

from __future__ import annotations

import pytest

from apps_research.integrations.public_web_sources import _extract_article, _rank_newsroom_urls
from apps_research.types.apps_rg_targeting_brief_contract import (
    assess_targeting_brief_semantics,
    fit_targeting_brief_to_budget,
    normalize_targeting_brief_text,
    validate_targeting_brief_text,
)

pytestmark = pytest.mark.timeout(30)

_URL = "https://www.example.com/news/acme-partner-network-" + "x" * 230
_RESEARCH = (
    "### partner_ecosystem\n<document>Acme Partner Network (example.com, 2026-03-12)</document>\n"
    "<chunk_context>q</chunk_context>\n"
    f"- Acme Partner Network: Acme committed 100 million dollars to partner training and certification. ({_URL})\n"
    f"{_URL}\n"
)
_BRIEF = (
    "# Acme - Manager briefing packet\n| Manager | n/a | Reports to Sales |\n\n"
    "## Partnership / Ecosystem Motion\n- Acme committed 100 million dollars to partner training. [1]\n\n"
    f"## Sources\n- [1] example.com, 2026-03-12: Acme Partner Network. {_URL}"
)


def _violations(text: str, **kwargs: object) -> tuple[str, ...]:
    return validate_targeting_brief_text(text, **kwargs).violations


def test_sourced_brief_passes_attribution_rules_and_keeps_long_url_whole() -> None:
    found = _violations(_BRIEF, research_notes=_RESEARCH, require_sources=True)
    assert not {v.split(":")[0] for v in found} & {
        "link_present", "citation_present", "line_too_long", "undefined_source_marker",
        "source_url_not_in_research", "source_attribution_missing", "malformed_source_entry",
    }
    assert _URL in normalize_targeting_brief_text(_BRIEF).splitlines()[-1]
    assert _URL in fit_targeting_brief_to_budget(_BRIEF + "\n", profile="apps_lic")


@pytest.mark.parametrize(
    ("text", "violation"),
    [
        (_BRIEF.replace("training. [1]", "training. [2]"), "undefined_source_marker"),
        (_BRIEF.replace("training. [1]", "training."), "source_attribution_missing"),
        (_BRIEF.replace("training. [1]", f"training. {_URL}"), "link_present"),
        (_BRIEF.replace("example.com/news", "example.org/invented"), "source_url_not_in_research"),
        (_BRIEF + "\n- see the annual report", "malformed_source_entry"),
    ],
)
def test_attribution_fails_closed(text: str, violation: str) -> None:
    assert violation in _violations(text, research_notes=_RESEARCH, require_sources=True)


def test_plain_and_older_headings_both_satisfy_required_sections() -> None:
    new = assess_targeting_brief_semantics("## Beyond the Job Description\n- a\n## Resume Emphasis Themes\n- b")
    old = assess_targeting_brief_semantics("## JD Complement\n- a\n## apps_rg Positioning Themes\n- b")
    assert new.required_sections_present == old.required_sections_present == (
        "beyond the job description",
        "resume emphasis themes",
    )


def test_newsroom_ranking_and_article_text() -> None:
    entries = [("https://a.com/news/acme-appoints-chief", "2026-01-01"), ("https://a.com/news/acme-partner-network", "")]
    assert _rank_newsroom_urls("acme partners alliances", entries) == [entries[1][0]]
    headline, published, body = _extract_article(
        "<html><head><meta property='article:published_time' content='2026-03-12T00:00:00Z'></head><body><article>"
        "<h1>Partner network</h1><p>Acme is launching a partner network for organizations that help enterprises.</p>"
        "<ul><li><a href='/x'><p>An unrelated story card that is long enough to be mistaken for text.</p></a></li></ul>"
        "</article></body></html>"
    )
    assert (headline, published) == ("Partner network", "2026-03-12")
    assert "unrelated story" not in body and "launching a partner network" in body
