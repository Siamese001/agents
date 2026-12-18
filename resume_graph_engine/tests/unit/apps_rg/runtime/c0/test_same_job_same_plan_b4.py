"""B4: the same job gives the same plan, whatever research brief the run holds.

The research brief is model-written and reworded on every run. It describes the employer, so it
must not decide the plan: no requirement, route, root or ranking score comes from it. Each finding
is pinned here: ADV2-1 (brief phrases pick roots), ADV2-2 (employer phrases become requirements),
ADV2-3 (brief verbs boost rows), ADV2-4 (the brief routes a job with no router keyword; denial text
counts), ADV2-5 (retrieval reads only the first 1500 JD characters) and ADV2-6 (an empty brief
yields a plan instead of failing closed). The metamorphic tests compare assignments, selected roots
and requirement ids, not the plan digest: the digest still records the brief's own sha256.
"""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from apps_rg.prerequisites.research_brief_usability import (
    RESEARCH_BRIEF_USABILITY_RECEIPT,
    ResearchBriefUnusableError,
    assess_research_brief_usability,
    require_usable_research_brief,
)
from apps_rg.runtime.c0.allocation import jd_relevance
from apps_rg.runtime.c0.allocation.jd_relevance import annotate_jd_relevance, retrieval_query_text
from apps_rg.runtime.c0.jd_requirement_ids import PARTNER_ONLY_REQUIREMENT_IDS, canonical_requirement_ids
from apps_rg.runtime.c0.mandate_routing_engine import plan_targeting_text, resolve_mandate_route
from apps_rg.runtime.c0.resume_graph_allocation import build_whole_resume_graph_allocation
from apps_rg.runtime.sections.graph_role_episode_selector import build_selected_graph_evidence_plan_for_section


def _repo_root() -> Path:
    return Path(__file__).resolve().parents[5]


_ROLE = "Chief AI Officer"
_LINES = (
    "Define and own the enterprise AI strategy and roadmap across every business line.",
    "Stand up AI governance, model risk controls and responsible AI review for regulated products.",
    "Build and lead the AI platform engineering team that ships agentic systems to production.",
    "Partner with the CFO to tie every AI investment to measured revenue or cost outcomes.",
    "Hands-on experience with AWS cloud architecture and large-scale platform modernization.",
    "Grow AI literacy across the executive team and coach senior leaders on adoption.",
    "Comfortable with occasional travel to client sites.",
)
_INTRO = "About the role\n" + " ".join(["We are a growing software company that serves insurers and banks."] * 12)
_TAIL = (
    "\n\nNice to have\n- Experience with multi-agent systems and frontier model APIs.\n"
    "- Experience with data platform migrations.\n\nWhat we offer\nCompetitive pay and benefits."
)


def _jd(lines: tuple[str, ...] = _LINES) -> str:
    return _INTRO + "\n\nWhat you will do\n" + "\n".join(f"- {line}" for line in lines) + _TAIL


# Three generated-brief shapes for one job: numbered requirement ids, the same ids renamed and
# reordered, the same content reworded, and a second brief that describes the employer differently.
_BRIEF = """# Company briefing
## Priorities
- R1: The company is scaling an agentic platform for insurers.
- R2: Leadership wants AI governance before expansion.
- R3: The CFO expects measured ROI on AI spend.
## Context
The company architected, scaled and commercialized a hyperscaler co-sell motion with channel partner
programs, joint GTM and systems integrator alliances.
"""
_BRIEF_RENAMED = """# Company briefing
## Priorities
- Req-C: The CFO expects measured ROI on AI spend.
- Req-A: Leadership wants AI governance before expansion.
- Req-B: The company is scaling an agentic platform for insurers.
## Context
The company architected, scaled and commercialized a hyperscaler co-sell motion with channel partner
programs, joint GTM and systems integrator alliances.
"""
_BRIEF_REWORDED = """# Employer notes
The firm is growing an agent platform for insurance carriers, wants governance in place first, and
its finance chief expects AI spend to show returns. It co-sells with cloud providers and integrators.
"""
_OTHER_BRIEF = """# Company briefing
Bank-focused model risk management, SR 11-7 validation and BCBS 239 data lineage dominate the agenda.
The company directed and delivered automation for underwriters and engineered healthcare payer claims.
"""


def _identity(bundle: dict[str, Any]) -> dict[str, Any]:
    plan = bundle["allocation_plan"]
    sections = {}
    for section_id, section_plan in sorted(bundle["section_plans"].items()):
        coverage = section_plan.get("requirement_coverage") or {}
        sections[section_id] = (
            tuple(sorted(coverage.get("required_requirement_ids") or ())),
            tuple(sorted(coverage.get("selected_root_ids") or ())),
        )
    return {
        "assignments": sorted(
            (row["claim_unit_id"], row.get("candidate_id"), row.get("root_id")) for row in plan["assignments"]
        ),
        "route": plan["mandate_route"],
        "credential_elevation_ids": plan.get("credential_elevation_ids"),
        "sections": sections,
    }


@pytest.fixture(scope="module")
def plans() -> dict[str, dict[str, Any]]:
    def build(jd_text: str, briefing_text: str) -> dict[str, Any]:
        return _identity(
            build_whole_resume_graph_allocation(
                repo_root=_repo_root(), target_role=_ROLE, jd_text=jd_text, briefing_text=briefing_text
            )
        )

    return {
        "brief": build(_jd(), _BRIEF),
        "renamed": build(_jd(), _BRIEF_RENAMED),
        "reworded": build(_jd(), _BRIEF_REWORDED),
        "other": build(_jd(), _OTHER_BRIEF),
        "no_travel": build(_jd(tuple(line for line in _LINES if "travel" not in line)), _BRIEF),
        "no_governance": build(_jd(tuple(line for line in _LINES if "governance" not in line)), _BRIEF),
    }


@pytest.mark.parametrize("variant", ["renamed", "reworded", "other"])
def test_brief_variants_of_one_job_give_the_same_plan(plans: dict[str, dict[str, Any]], variant: str) -> None:
    assert plans[variant] == plans["brief"]


def test_dropping_a_line_with_no_requirement_keeps_requirements_and_roots(plans: dict[str, dict[str, Any]]) -> None:
    assert plans["no_travel"]["sections"] == plans["brief"]["sections"]
    assert plans["no_travel"]["route"] == plans["brief"]["route"]


def test_dropping_a_requirement_changes_the_plan_only_through_that_requirement(
    plans: dict[str, dict[str, Any]],
) -> None:
    base, dropped = plans["brief"], plans["no_governance"]
    assert base["assignments"] != dropped["assignments"]
    for section_id, (required, _roots) in base["sections"].items():
        assert set(required) - set(dropped["sections"][section_id][0]) <= {"regulated_ai_governance"}
        assert set(dropped["sections"][section_id][0]) <= set(required)
    assert any("regulated_ai_governance" in required for required, _roots in base["sections"].values())


# --- ADV2-1 / ADV2-2 / ADV2-3: the brief adds no requirement, root or ranking score --------------


def _section(briefing_text: str, section_id: str = "executive_summary") -> dict[str, Any]:
    plan, _ordered, _allowed = build_selected_graph_evidence_plan_for_section(
        repo_root=_repo_root(),
        section_id=section_id,
        target_role=_ROLE,
        jd_text=_jd(),
        briefing_text=briefing_text,
    )
    return plan


def test_employer_phrases_in_the_brief_add_no_requirement_and_no_root() -> None:
    plain = _section("")
    briefed = _section(_BRIEF)
    assert briefed["requirement_coverage"] == plain["requirement_coverage"]
    assert (
        briefed["graph_candidate_receipt"]["decision_ledger_digest"]
        == plain["graph_candidate_receipt"]["decision_ledger_digest"]
    )
    # The brief's co-sell phrases carry requirement ids; the job does not ask for them.
    assert set(canonical_requirement_ids(_BRIEF)) & PARTNER_ONLY_REQUIREMENT_IDS
    job_ids = set(canonical_requirement_ids(plan_targeting_text(target_role=_ROLE, jd_text=_jd())))
    assert not job_ids & PARTNER_ONLY_REQUIREMENT_IDS
    assert set(plain["requirement_coverage"]["required_requirement_ids"]) <= set(
        canonical_requirement_ids(plan_targeting_text(target_role=_ROLE, jd_text=_jd()))
    )


def test_brief_verbs_give_no_ranking_boost() -> None:
    verbs = "Architected, scaled, commercialized, directed, delivered, engineered, launched and transformed."

    plain, boosted = _section(""), _section(verbs)
    # The decision ledger digest covers every candidate's alignment and ranking score.
    assert (
        boosted["graph_candidate_receipt"]["decision_ledger_digest"]
        == plain["graph_candidate_receipt"]["decision_ledger_digest"]
    )
    assert boosted["requirement_coverage"] == plain["requirement_coverage"]


# --- ADV2-4: the job routes; a brief never does, and denial text never counts ------------------


def test_a_brief_never_routes_a_job_with_no_router_keyword() -> None:
    plain_jd = "Lead the team, set priorities, and report progress to the executive committee."
    partner_brief = "A partner-led role: hyperscaler co-sell, channel partner programs and joint GTM alliances."
    expected = resolve_mandate_route(target_role="Senior Leader", jd_text=plain_jd)
    assert resolve_mandate_route(target_role="Senior Leader", jd_text=plain_jd, briefing_text=partner_brief) == expected


@pytest.mark.parametrize(
    "denial",
    [
        "You will not run channel partner programs or hyperscaler co-sell.",
        "This isn't a co-sell or channel partner role.",
        "The role never owns partner GTM or hyperscaler alliances.",
        "Excluding channel partner programs and hyperscaler co-sell.",
        "This role does not own channel partner programs or hyperscaler co-sell.",
    ],
)
def test_denial_text_never_counts_as_a_signal(denial: str) -> None:
    jd = "Lead enterprise AI strategy and AI governance for a regional bank. Build the AI platform team."
    with_denial = resolve_mandate_route(target_role=_ROLE, jd_text=f"{jd} {denial}")
    without = resolve_mandate_route(target_role=_ROLE, jd_text=jd)
    assert with_denial.selector_profile == without.selector_profile
    assert with_denial.detected_domain_signals == without.detected_domain_signals
    assert "co-sell" not in plan_targeting_text(target_role=_ROLE, jd_text=f"{jd} {denial}").lower()
    affirmed = resolve_mandate_route(
        target_role=_ROLE, jd_text=f"{jd} You will run channel partner programs and hyperscaler co-sell."
    )
    assert affirmed.selector_profile != without.selector_profile


# --- ADV2-5: retrieval reads the whole job description -----------------------------------------


def test_retrieval_query_reads_text_past_1500_characters(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    db = tmp_path / "graph.sqlite"
    conn = sqlite3.connect(db)
    conn.execute("CREATE TABLE semantic_unit (unit_id TEXT, unit_type TEXT, root_node_id TEXT, external_eligible INTEGER, text TEXT)")
    conn.execute("CREATE TABLE unit_vectors (unit_id TEXT, model_manifest_sha TEXT, vector BLOB)")
    conn.execute("CREATE TABLE graph_nodes (node_id TEXT, node_type TEXT, label TEXT, description TEXT, external_eligible INTEGER)")
    conn.commit()
    conn.close()
    monkeypatch.setenv("APPS_RG_AUGMENTED_SKILLS_GRAPH_SQLITE_PATH", str(db))
    queries: list[str] = []

    def fake_retrieval(conn: sqlite3.Connection, graph_db: Path, query_text: str, *, use_live_bge: bool) -> dict[str, Any]:
        queries.append(query_text)
        return {"results": [], "dense_executed": False, "bm25_executed": True}

    monkeypatch.setattr(jd_relevance, "_run_quad_retrieval", fake_retrieval)
    settings = SimpleNamespace(
        route_result="CONTINUE_WITH_NON_EMBEDDING_PATH",
        decisive_reason="embeddings_enabled=false",
        embeddings_enabled=False,
        embedding_model_resolved=False,
        embedding_model_path=None,
        embedding_required=False,
    )
    head = "x" * 1600
    receipts = []
    for tail in ("Own the Kubernetes platform.", "Own the actuarial reserving models."):
        jd_text = f"{head}\n- {tail}"
        assert len(jd_text) > 1500
        _sets, quad, _coverage = annotate_jd_relevance(
            candidate_sets={},
            slot_specs=[],
            repo_root=tmp_path,
            target_role=_ROLE,
            jd_text=jd_text,
            run_live_retrieval=True,
            settings=settings,
        )
        receipts.append(quad)
        assert queries[-1] == retrieval_query_text(target_role=_ROLE, jd_text=jd_text)
        assert queries[-1].endswith(tail)
    assert receipts[0]["query_sha256"] != receipts[1]["query_sha256"]
    assert receipts[0]["query_char_count"] == len(queries[0]) > 1600


# --- ADV2-6: an empty or unusable brief fails closed before drafting --------------------------


@pytest.mark.parametrize(
    ("text", "reason"),
    [
        ("", "RESEARCH_BRIEF_EMPTY"),
        ("   \n\n", "RESEARCH_BRIEF_EMPTY"),
        ("# Company briefing\n## Priorities\n- one\n", "RESEARCH_BRIEF_NO_SUBSTANCE"),
        ("BLOCKED: research produced no grounded brief. " + "word " * 60, "RESEARCH_BRIEF_PRODUCER_BLOCKED"),
    ],
)
def test_unusable_brief_fails_closed_with_a_receipt(tmp_path: Path, text: str, reason: str) -> None:
    assert assess_research_brief_usability(text)["status"] == "FAIL"
    with pytest.raises(ResearchBriefUnusableError) as caught:
        require_usable_research_brief(text, output_dir=tmp_path)
    receipt = json.loads((tmp_path / RESEARCH_BRIEF_USABILITY_RECEIPT).read_text(encoding="utf-8"))
    assert receipt["status"] == "FAIL" and receipt["reason_code"] == reason
    assert caught.value.receipt["unsatisfied_constraints"] == ["research_brief_usable"]
    assert caught.value.receipt["research_brief_usability"] == receipt


def test_usable_brief_passes_and_is_recorded(tmp_path: Path) -> None:
    receipt = require_usable_research_brief(_BRIEF + " ".join(["Context sentence about the company."] * 10), output_dir=tmp_path)
    assert receipt["status"] == "PASS"
    assert json.loads((tmp_path / RESEARCH_BRIEF_USABILITY_RECEIPT).read_text(encoding="utf-8"))["status"] == "PASS"


# --- With the brief out of targeting, the executive summary keeps the SVP depth floor ------------
# A shared root whose skills the roots picked before it already took would reach the executive
# summary with no skill of its own and fail the depth floor; the brief used to mask this by steering
# roots. The selector now passes such a root over while a rich root is still available.


def _fake_root(bundle_id: str, score: float, skills: tuple[str, ...], metrics: tuple[str, ...]) -> dict[str, Any]:
    def rows(ids: tuple[str, ...]) -> list[dict[str, Any]]:
        return [
            {"candidate_id": cid, "ranking_score": 1.0, "authority": {"authority_pass": True}} for cid in ids
        ]

    return {
        "bundle": {"role_episode_bundle_id": bundle_id},
        "employer_lane": "lane",
        "ranking_score": score,
        "canonical_requirement_ids": [],
        "skills": rows(skills),
        "metrics": rows(metrics),
    }


def _shared_selection(section_id: str, roots: list[dict[str, Any]], max_items: int) -> tuple[list[str], dict[str, Any]]:
    from apps_rg.runtime.sections.graph_role_episode_selector import _select_shared_roots_with_requirement_coverage

    selected, receipt = _select_shared_roots_with_requirement_coverage(
        eligible_roots=roots,
        required_requirement_ids=(),
        employer_weights={"lane": 1.0},
        max_items=max_items,
        section_id=section_id,
    )
    return [root["bundle"]["role_episode_bundle_id"] for root in selected], receipt


def _three_roots() -> list[dict[str, Any]]:
    return [
        _fake_root("reb_first", 3.0, ("skill_a", "skill_b"), ("metric_1",)),
        _fake_root("reb_shadowed", 2.0, ("skill_a", "skill_b"), ("metric_2",)),
        _fake_root("reb_own_skill", 1.0, ("skill_c",), ("metric_3",)),
    ]


def test_executive_summary_passes_over_a_root_left_without_a_skill_of_its_own() -> None:
    picked, receipt = _shared_selection("executive_summary", _three_roots(), 2)
    assert picked == ["reb_first", "reb_own_skill"]
    assert receipt["thin_root_ids_passed_over"] == ["reb_shadowed"]
    # Sections without the facts depth floor keep pure ranking.
    assert _shared_selection("headline", _three_roots(), 2)[0] == ["reb_first", "reb_shadowed"]


def test_executive_summary_still_fills_its_slots_when_only_thin_roots_remain() -> None:
    picked, receipt = _shared_selection("executive_summary", _three_roots()[:2], 2)
    assert picked == ["reb_first", "reb_shadowed"]  # the depth floor downstream fails closed
    assert receipt["thin_root_ids_passed_over"] == []


def test_every_executive_summary_root_keeps_a_skill_and_a_metric() -> None:
    plan = _section(_BRIEF)
    assert plan["graph_evidence_depth_status"] == "judge_grade"
    for fact in plan["facts"]:
        assert fact.get("graph_skill_node_ids"), fact["fact_id"]
        assert fact.get("metric_outcome_ids"), fact["fact_id"]
