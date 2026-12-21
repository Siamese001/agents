"""L1 plans the coverage families of the request's own depth profile (and job description).

Before this fix ``GovernedAppRunner._l1_plan`` called ``decompose_coverage_families`` without its
required depth profile, so every run fell back to the bare topic: each record said ``l1_fallback``,
carried the TypeError in ``l1_error``, and divided its retrieved documents by one family, so any
grounded run reported ``support_coverage`` 1.0. Coverage is now documents over the planned families.
"""

from __future__ import annotations

from typing import Any

import pytest

import apps_research.integrations.search_retrieval as search_retrieval
from apps_research.engines.query_decomposer import decompose_coverage_families
from apps_research.integrations.governed_app_runner import GovernedAppRunner
from apps_research.integrations.governed_research_run import GovernedResearchRun
from apps_research.integrations.research_c0_adapter import ResearchC0Adapter
from apps_research.types.research_types import ResearchRequest

TOPIC = "Acme Co"
JD_CONTEXT = {"company_name": TOPIC, "content": "Own the partner platform roadmap and co-sell motion."}
CHUNKS = [
    {"text": "Acme Co builds a cloud policy platform.", "source": "https://acme.example/about"},
    {"text": "Acme Co partners with hyperscalers.", "source": "https://acme.example/partners"},
]


def test_l1_plans_the_coverage_families_of_the_depth_profile() -> None:
    plan = GovernedAppRunner()._l1_plan(TOPIC, depth_profile="COMPANY_BRIEF_STANDARD")
    expected = tuple(p.query for p in decompose_coverage_families(TOPIC, "COMPANY_BRIEF_STANDARD"))
    assert plan.fallback_used is False and plan.error == ""
    assert plan.sub_queries == expected and len(expected) == 5


def test_l1_plans_the_job_description_families_too() -> None:
    plan = GovernedAppRunner()._l1_plan(TOPIC, depth_profile="standard", jd_context=JD_CONTEXT)
    expected = tuple(p.query for p in decompose_coverage_families(TOPIC, "standard", dict(JD_CONTEXT)))
    assert plan.fallback_used is False and plan.sub_queries == expected
    assert len(expected) > len(decompose_coverage_families(TOPIC, "standard"))


def _forbid_model_paths(monkeypatch: pytest.MonkeyPatch) -> None:
    """Any brief generation or model CLI call in these tests is a defect: fail loudly instead."""
    from apps_research.engines.company_brief_engine import CompanyBriefEngine
    from apps_research.integrations import ide_cli_research_gateway as gateway

    def _forbidden(*_args: Any, **_kwargs: Any) -> None:
        raise AssertionError("a model path ran in a hermetic L1 test")

    monkeypatch.setattr(CompanyBriefEngine, "execute", _forbidden)
    # The research gateway looks its runners up at call time: the Claude CLI drafts, the OpenAI CLI judges.
    for runner in ("run_claude", "run_openai_cli", "run_openai_cli_structured"):
        monkeypatch.setattr(gateway, runner, _forbidden)
    monkeypatch.setattr(search_retrieval, "is_retrieval_configured", lambda: False)


def test_a_fresh_run_reports_honest_l1_and_coverage(monkeypatch: pytest.MonkeyPatch) -> None:
    _forbid_model_paths(monkeypatch)
    sealed_brief = {
        "company_brief_text": "Acme Co brief.",
        "_c0_bundle": {"source_portfolio_summary": {"source_urls": [chunk["source"] for chunk in CHUNKS]}},
    }
    monkeypatch.setattr(
        GovernedResearchRun,
        "_run_hop_pipeline",
        lambda self, **_kwargs: {
            "fec_context": {"company_brief": sealed_brief},
            "checkpoints": (),
            "terminal_error": "",
        },
    )
    request = ResearchRequest(topic=TOPIC, mode="brief", depth_profile="COMPANY_BRIEF_STANDARD")
    record = GovernedResearchRun().run_governed_e2e(request, inject_chunks=list(CHUNKS))
    families = len(decompose_coverage_families(TOPIC, "COMPANY_BRIEF_STANDARD"))
    assert record.l1_fallback is False and record.l1_error == ""
    assert "TypeError" not in record.error
    assert len(record.l1_sub_queries) == families
    assert record.support_coverage == round(len(CHUNKS) / families, 4)


def test_the_c0_adapter_states_its_depth_to_the_runner(monkeypatch: pytest.MonkeyPatch) -> None:
    _forbid_model_paths(monkeypatch)
    seen: list[dict[str, Any]] = []

    def _record_call(self, query: str, **kwargs: Any):
        seen.append({"query": query, **kwargs})
        return type("_Result", (), {"c0_chunks": []})()

    monkeypatch.setattr(GovernedAppRunner, "run_governed_core", _record_call)
    request = ResearchRequest(topic=TOPIC, mode="brief", jd_context=dict(JD_CONTEXT))
    ResearchC0Adapter().retrieve_briefing_bundle(request, depth_profile="deep")
    assert seen, "the adapter delegated no retrieval"
    assert {call["depth_profile"] for call in seen} == {"COMPANY_BRIEF_DEEP"}
    assert all(call["jd_context"] == JD_CONTEXT for call in seen)
