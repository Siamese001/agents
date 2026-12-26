"""One of the headline's two proofs answers the posting, whenever its candidates include work that does."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from apps_rg.runtime.c0.allocation.contracts_and_validation import ResumeGraphAllocationError
from apps_rg.runtime.c0.allocation.headline_role_need_coverage import HEADLINE_ROLE_NEED_COVERAGE_KEY, cover_headline_role_need
from apps_rg.runtime.c0.allocation.section_role_needs import CLAUSE_TIER, CLOSEST_TIER, role_needs_for_section

SLOTS = ("headline:skill:01", "headline:skill:02")


def _pool(slot: str, **fit: float) -> list[dict[str, Any]]:
    return [{"claim_unit_id": slot, "section_id": "headline", "root_id": root, "target_alignment_score": score} for root, score in fit.items()]


def _solve(infeasible: frozenset[str], pools: dict[str, Any]) -> Any:
    def solve(specs: Any, _pools: Any) -> dict[str, Any]:
        rows: list[dict[str, Any]] = []
        for spec in sorted(specs, key=lambda s: "required_root_id" not in s):
            want, used = spec.get("required_root_id"), {r["root_id"] for r in rows}
            free = [r for r in pools[spec["slot_id"]] if r["root_id"] not in used and (not want or r["root_id"] == want)]
            if not free or want in infeasible:
                raise ResumeGraphAllocationError("infeasible", receipt={})
            rows.append(max(free, key=lambda r: r["target_alignment_score"]))
        return {"assignments": rows}

    return solve


def _run(tiers: dict[str, str], *, infeasible: frozenset[str] = frozenset(), **fit: float) -> tuple[Any, Any, Any]:
    pools = {slot: _pool(slot, **fit) for slot in SLOTS}
    solve, specs = _solve(infeasible, pools), [{"slot_id": slot} for slot in SLOTS]
    before = solve(specs, {})
    plan, receipt = cover_headline_role_need(
        before,
        candidate_sets=pools,
        slot_specs=specs,
        solve=solve,
        headline_needs=lambda rows: [{"match_tier": tiers[r["root_id"]]} for r in rows if r["root_id"] in tiers],
    )
    return before, plan, receipt


def _roots(plan: Any) -> set[str]:
    return {r["root_id"] for r in plan["assignments"]}


def test_the_weaker_slot_gives_way_to_the_best_fitting_work_that_answers() -> None:
    _, plan, receipt = _run({"answers": CLAUSE_TIER, "answers_too": CLAUSE_TIER}, best=5.0, second=4.0, answers=3.0, answers_too=2.0)
    assert _roots(plan) == {"best", "answers"}
    assert (receipt["decision"], receipt["slot_id"]) == ("slot_required_to_take_work_that_answers", SLOTS[1])


def test_work_that_states_a_clause_goes_before_better_fitting_work_that_only_shares_a_word() -> None:
    _, plan, _ = _run({"near": CLOSEST_TIER, "states": CLAUSE_TIER}, best=5.0, second=4.0, near=3.0, states=2.0)
    assert _roots(plan) == {"best", "states"}


def test_work_no_slot_can_hold_is_passed_over_for_the_next() -> None:
    _, plan, receipt = _run({"answers": CLAUSE_TIER, "next": CLAUSE_TIER}, infeasible=frozenset({"answers"}), best=5.0, second=4.0, answers=3.0, next=2.0)
    assert _roots(plan) == {"best", "next"}
    assert [t["root_id"] for t in receipt["tried"]] == ["answers", "answers", "next"]


@pytest.mark.parametrize(
    ("answers", "decision"), [({"second": CLOSEST_TIER}, "already_answers_an_ask"), ({}, "no_candidate_answers_an_ask")]
)
def test_the_plan_stands_when_it_already_answers_or_nothing_can(answers: dict[str, str], decision: str) -> None:
    before, plan, receipt = _run(answers, best=5.0, second=4.0, third=3.0)
    assert plan is before and receipt["decision"] == decision


def test_a_one_line_posting_still_gets_a_headline_that_answers_it() -> None:
    from apps_rg.runtime.c0.resume_graph_allocation import build_whole_resume_graph_allocation

    plan = build_whole_resume_graph_allocation(
        repo_root=Path(__file__).resolve().parents[5],
        target_role="Head of AI Strategy",
        jd_text="Firmwide AI strategy, model risk governance, capital allocation, strategic partnerships.",
        briefing_text="",
    )["allocation_plan"]
    assert plan[HEADLINE_ROLE_NEED_COVERAGE_KEY]["decision"] == "slot_required_to_take_work_that_answers"
    assert role_needs_for_section(plan, "headline")
