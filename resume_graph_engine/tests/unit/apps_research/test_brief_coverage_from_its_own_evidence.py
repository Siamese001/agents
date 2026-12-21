"""A fresh record reports how well the brief's own evidence covers its topics, not how many pages a search kept."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest

import apps_research.integrations.search_retrieval as search_retrieval
from apps_research.integrations.evidence_lineage import company_brief_coverage, materialize_research_evidence
from apps_research.integrations.governed_research_run import GovernedResearchRun
from apps_research.types.research_types import ResearchRequest
from apps_rg.integrations.managed_research_delegation import RequestForResumeBriefing

FLOOR = RequestForResumeBriefing.__dataclass_fields__["min_confidence_threshold"].default
TOPIC = "Acme Co"
FAMILIES = [f"family_{n}" for n in range(10)]


def _brief(covered: int | None) -> dict[str, Any]:
    bundle: dict[str, Any] = {"source_portfolio_summary": {"source_urls": ["https://acme.example/about"]}}
    if covered is not None:
        bundle["briefing_coverage_matrix"] = {
            "families": [{"family": name, "covered": n < covered} for n, name in enumerate(FAMILIES)],
            "overall_coverage_score": covered / len(FAMILIES),
        }
    return {"company_brief_text": "Acme Co brief.", "_c0_bundle": bundle}


def _record(monkeypatch: pytest.MonkeyPatch, *, pages: int, covered: int | None, terminal_error: str = "") -> Any:
    monkeypatch.setattr(search_retrieval, "is_retrieval_configured", lambda: True)
    monkeypatch.setattr(
        search_retrieval,
        "retrieve",
        lambda _query, top_k=10: [
            SimpleNamespace(url=f"https://other.example/{n}", text="x") for n in range(min(pages, top_k))
        ],
    )
    monkeypatch.setattr(
        GovernedResearchRun,
        "_run_hop_pipeline",
        lambda self, **_kwargs: {
            "fec_context": {"company_brief": _brief(covered)},
            "checkpoints": (),
            "terminal_error": terminal_error,
        },
    )
    request = ResearchRequest(topic=TOPIC, mode="brief", depth_profile="COMPANY_BRIEF_DOSSIER")
    return GovernedResearchRun().run_governed_e2e(request)


@pytest.mark.parametrize("pages", [0, 1, 3, 5, 50])
def test_a_covered_brief_passes_the_floor_however_many_pages_the_bare_search_kept(
    monkeypatch: pytest.MonkeyPatch, pages: int
) -> None:
    record = _record(monkeypatch, pages=pages, covered=10)
    assert (record.support_coverage, record.confidence_score) == (1.0, 1.0)
    assert record.grounded is True and record.disposition == "proceed"
    assert record.gate_disposition == "allow_response"


@pytest.mark.parametrize("pages", [0, 1, 3, 5, 50])
def test_a_thin_brief_stays_under_the_floor_however_many_pages_the_bare_search_kept(
    monkeypatch: pytest.MonkeyPatch, pages: int
) -> None:
    record = _record(monkeypatch, pages=pages, covered=5)
    assert (record.support_coverage, record.confidence_score) == (0.5, 0.5)
    assert record.confidence_score < FLOOR
    assert {item.confidence for item in record.evidence_items} == {0.5}


def test_a_brief_that_covers_nothing_is_not_grounded_by_unrelated_pages(monkeypatch: pytest.MonkeyPatch) -> None:
    record = _record(monkeypatch, pages=5, covered=0)
    assert (record.support_coverage, record.confidence_score) == (0.0, 0.0)
    assert record.grounded is False and record.disposition == "abstain"
    assert record.gate_disposition == "abstain_ungrounded_research"


def test_a_failed_brief_run_has_no_confidence(monkeypatch: pytest.MonkeyPatch) -> None:
    record = _record(monkeypatch, pages=5, covered=10, terminal_error="company_brief: refused")
    assert (record.support_coverage, record.confidence_score) == (0.0, 0.0)
    assert record.grounded is False and record.disposition == "abstain"


def test_an_unmeasured_brief_without_pages_gets_no_passing_confidence(monkeypatch: pytest.MonkeyPatch) -> None:
    record = _record(monkeypatch, pages=0, covered=None)
    assert record.evidence_items
    assert record.confidence_score == 0.0 < FLOOR


def test_evidence_without_a_score_carries_the_measured_support() -> None:
    items = materialize_research_evidence(
        bundle=None, request=object(), support_coverage=0.0, company_brief=_brief(None)
    )
    assert [item.confidence for item in items] == [0.0]


@pytest.mark.parametrize(
    "brief",
    [None, {}, {"_c0_bundle": None}, _brief(None), {"_c0_bundle": {"briefing_coverage_matrix": {}}},
     {"_c0_bundle": {"briefing_coverage_matrix": {"overall_coverage_score": True}}},
     {"_c0_bundle": {"briefing_coverage_matrix": {"overall_coverage_score": "1.0"}}}],
)
def test_a_brief_that_states_no_coverage_reports_none(brief: Any) -> None:
    assert company_brief_coverage(brief) is None
