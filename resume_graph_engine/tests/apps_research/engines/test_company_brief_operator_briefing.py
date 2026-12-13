"""apps-test-model: APP CONTRACT.

Cited operator-briefing fallback for company-brief v2 retrieval: used only when
public-web retrieval grounds zero families, and only for cited lines.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from apps_research.engines.company_brief.operator_briefing import operator_briefing_findings
from apps_research.engines.company_brief_engine import (
    CompanyBriefEngine,
    CompanyBriefUnavailableError,
)

_FAMILIES = [
    "company_basics",
    "tech_stack_and_tools",
    "adoption_motion",
    "regulatory_and_legal",
    "recent_news_and_signals",
    "competitive_landscape",
    "leadership_and_org",
    "role_context",
]

_BRIEFING = """# NewCo briefing

## Company basics
- NewCo is a Miami C-corp founded in 2026. Source: https://newco.example/about
- Uncited claim that must be dropped.

## Product
- NewCo HQ runs AI agents with human approval (https://newco.example/hq)

## Leadership and team
- Jane Doe is CEO. Source: https://newco.example/team
"""


def test_findings_only_from_cited_lines_mapped_to_families() -> None:
    added, receipt = operator_briefing_findings(
        _BRIEFING, families=_FAMILIES, existing_findings={f: "" for f in _FAMILIES}
    )
    assert set(added) == {"company_basics", "tech_stack_and_tools", "leadership_and_org"}
    assert "Uncited" not in "".join(added.values())
    assert "https://newco.example/about" in added["company_basics"].splitlines()
    assert receipt["applied"] is True
    assert receipt["cited_line_count"] == 3
    assert receipt["uncited_lines_dropped"] == 1
    assert receipt["support_kind"] == "operator_briefing_cited"


def test_never_overwrites_retrieved_evidence() -> None:
    existing = {f: "" for f in _FAMILIES}
    existing["company_basics"] = "- retrieved: real web doc (https://news.example/a)"
    added, _ = operator_briefing_findings(_BRIEFING, families=_FAMILIES, existing_findings=existing)
    assert "company_basics" not in added


def test_uncited_briefing_produces_nothing() -> None:
    added, receipt = operator_briefing_findings(
        "## About\nNewCo is great.\n", families=_FAMILIES, existing_findings={}
    )
    assert added == {}
    assert receipt["applied"] is False


@pytest.fixture
def offline_v2(monkeypatch: pytest.MonkeyPatch) -> None:
    for k in ("SEARXNG_BASE_URL", "TAVILY_API_KEY", "ANTHROPIC_API_KEY", "OPENAI_API_KEY"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("APPS_RESEARCH_SEARCH_PROVIDER", "disabled")
    monkeypatch.setenv("APPS_RESEARCH_RETRIEVAL_V2", "1")


def test_v2_uses_cited_operator_briefing_when_web_grounds_nothing(
    offline_v2: None, tmp_path: Path
) -> None:
    (tmp_path / "runs").mkdir()
    receipt_path = tmp_path / "retrieval_receipt.json"
    findings = CompanyBriefEngine()._run_research_v2(
        topic="NewCo",
        depth="shallow",
        jd_context={"company_name": "NewCo", "operator_briefing_text": _BRIEFING},
        retrieval_receipt_path=receipt_path,
    )
    grounded = {k for k, v in findings.items() if v.strip()}
    assert grounded and grounded <= {"company_basics", "tech_stack_and_tools", "leadership_and_org"}
    receipt = json.loads(receipt_path.read_text(encoding="utf-8"))
    assert receipt["summary"]["status"] == "OPERATOR_BRIEFING_FALLBACK"
    assert receipt["summary"]["grounded_family_count"] == 0
    assert receipt["operator_briefing_fallback"]["applied"] is True


def test_v2_still_fails_closed_with_uncited_briefing(offline_v2: None) -> None:
    with pytest.raises(CompanyBriefUnavailableError, match="no grounded findings"):
        CompanyBriefEngine()._run_research_v2(
            topic="NewCo",
            depth="shallow",
            jd_context={"company_name": "NewCo", "operator_briefing_text": "NewCo is great."},
        )


def test_commercial_and_financial_headings_map_to_their_families() -> None:
    briefing = (
        "## Pricing and business model\n- $99 per user. Source: https://newco.example/pricing\n"
        "## Funding and growth\n- Round closes Q1. Source: https://newco.example/jobs\n"
    )
    fams = [*_FAMILIES, "commercial_motion", "financials_and_growth"]
    added, _ = operator_briefing_findings(briefing, families=fams, existing_findings={})
    assert set(added) == {"commercial_motion", "financials_and_growth"}
