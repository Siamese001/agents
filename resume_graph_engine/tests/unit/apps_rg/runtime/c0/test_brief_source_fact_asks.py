"""The research brief's numbered source facts add plan asks ranked below the posting's.

Operator decision (12/21): research may help pick facts, but only facts copied word for word from
sources; the posting still leads. The brief's advice lines and other prose never move the plan.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from apps_rg.runtime.c0.brief_source_facts import (
    FACT_ASK_BONUS_CAP,
    BriefFactAsks,
    BriefSourceFact,
    brief_source_facts_from_record,
    load_brief_source_facts,
)
from apps_rg.runtime.c0.resume_graph_allocation import build_whole_resume_graph_allocation


def _repo_root() -> Path:
    return Path(__file__).resolve().parents[5]


_ROLE = "Chief AI Officer"
_JD = (
    "About the role\n" + " ".join(["We are a growing software company that serves insurers and banks."] * 12)
    + "\n\nWhat you will do\n- Define and own the enterprise AI strategy and roadmap.\n"
    "- Build and lead the AI platform engineering team that ships agentic systems to production.\n"
    "- Stand up AI governance and model risk controls for regulated products.\n"
)
_FACT = {
    "fact_id": 6,
    "family": "tech_stack_and_tools",
    "marker": 1,
    "text": "Nothing leaves the company without human approval, and agents can escalate to a human expert "
    "scoped to one conversation; every step is recorded with data and reasoning",
    "url": "https://example.com/product",
}


def _record(facts: list[dict[str, Any]]) -> dict[str, Any]:
    return {"fec_run_context": {"company_brief": {"apps_rg_targeting_brief_sidecar": {"facts_shown": facts}}}}


def _brief(advice: str) -> str:
    return (
        "# Company briefing\n## Beyond the Job Description\n- " + _FACT["text"] + ". [1]\n"
        "## Advice\n- " + advice + "\n" + " ".join(["The company sells software to mid-size firms."] * 10)
    )


def test_only_cited_numbered_facts_are_read() -> None:
    facts = brief_source_facts_from_record(
        _record(
            [
                _FACT,
                {"fact_id": 7, "text": "An operator note with no page.", "url": ""},
                {"fact_id": "x", "text": "No usable number.", "url": "https://example.com"},
            ]
        )
    )
    assert [f.fact_id for f in facts] == [6]


def test_a_record_with_no_facts_contributes_nothing(tmp_path: Path) -> None:
    assert brief_source_facts_from_record({"company_brief_text": "prose only"}) == ()
    assert load_brief_source_facts(tmp_path) == ()


def test_load_reads_the_record_the_bridge_response_names(tmp_path: Path) -> None:
    research = tmp_path / "apps_research" / "runs" / "r-1"
    research.mkdir(parents=True)
    (research / "company_brief.json").write_text(json.dumps(_record([_FACT])), encoding="utf-8")
    (tmp_path / "research_bridge_response.json").write_text(
        json.dumps({"research_artifact_dir": "/elsewhere/apps_research/runs/r-1"}), encoding="utf-8"
    )
    assert [f.fact_id for f in load_brief_source_facts(tmp_path)] == [6]


def test_a_fact_adds_only_what_the_posting_does_not_state_and_stays_below_one_posting_term() -> None:
    fact = BriefSourceFact(6, _FACT["text"], _FACT["url"])
    delivered = "Built confidence-calibrated human-in-the-loop escalation with every step recorded and reasoning kept"
    asks = BriefFactAsks([fact], posting_text="human escalation")
    raised = asks.raise_for("escalation architecture", delivered)
    # "human" and "escalation" are posting words, so they add nothing; "record", "reason", "every" remain.
    assert raised is None or not {"human", "escala"} & set(raised.stems)
    open_asks = BriefFactAsks([fact], posting_text="")
    raised = open_asks.raise_for("human escalation architecture", delivered)
    assert raised is not None and raised.fact_id == 6
    assert raised.bonus <= FACT_ASK_BONUS_CAP < 1.0


def test_a_capability_label_alone_never_carries_a_fact_ask() -> None:
    fact = BriefSourceFact(6, _FACT["text"], _FACT["url"])
    asks = BriefFactAsks([fact], posting_text="")
    # The pick names the ask, but its delivered work does not state it.
    assert asks.raise_for("human override escalation paths", "Led platform engineering for insurers") is None


@pytest.fixture(scope="module")
def plans() -> dict[str, dict[str, Any]]:
    facts = brief_source_facts_from_record(_record([_FACT]))

    def build(briefing_text: str, brief_facts: Any) -> dict[str, Any]:
        return build_whole_resume_graph_allocation(
            repo_root=_repo_root(), target_role=_ROLE, jd_text=_JD, briefing_text=briefing_text, brief_source_facts=brief_facts
        )

    return {
        "a": build(_brief("Ask about the approval flow."), facts),
        "a_again": build(_brief("Ask about the approval flow."), facts),
        "advice_changed": build(_brief("Mention escalation, human review and approval chains."), facts),
    }


def _picks(bundle: dict[str, Any]) -> list[tuple[str, str, str]]:
    return sorted(
        (row["claim_unit_id"], str(row.get("candidate_id")), str(row.get("root_id")))
        for row in bundle["allocation_plan"]["assignments"]
    )


def _raised(bundle: dict[str, Any]) -> dict[str, Any]:
    return {sid: plan.get("brief_source_fact_asks") for sid, plan in bundle["section_plans"].items()}


def test_same_posting_and_same_frozen_brief_give_the_same_plan_digest(plans: dict[str, dict[str, Any]]) -> None:
    assert plans["a"]["allocation_plan"]["allocation_plan_digest"] == plans["a_again"]["allocation_plan"]["allocation_plan_digest"]


def test_changing_only_advice_lines_leaves_the_plan_unchanged(plans: dict[str, dict[str, Any]]) -> None:
    # The digest records the brief's own sha256 (targeting provenance), so the picks and the fact
    # raises are compared, as in test_same_job_same_plan_b4.
    assert _picks(plans["advice_changed"]) == _picks(plans["a"])
    assert _raised(plans["advice_changed"]) == _raised(plans["a"])


def test_the_plan_records_the_facts_it_read(plans: dict[str, dict[str, Any]]) -> None:
    record = plans["a"]["allocation_plan"]["targeting_provenance"]
    assert record["brief_source_facts_digest"]
    asks = _raised(plans["a"])["competencies"]
    assert asks["fact_ids"] == [6]
    assert all(row["fact_id"] == 6 for row in asks["raised"])
