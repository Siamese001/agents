"""A role bullet slot prefers work whose approved text states a result; role needs still lead."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from apps_rg.runtime.c0.allocation.bullet_result_preference import (
    BULLET_RESULT_PREFERENCE_KEY,
    prefer_bullets_with_results,
    row_states_result,
)
from apps_rg.runtime.c0.allocation.contracts_and_validation import ResumeGraphAllocationError
from apps_rg.runtime.c0.allocation.role_scope_coverage import row_states_role_scope
from apps_rg.runtime.c0.allocation.section_role_needs import CLAUSE_TIER
from apps_rg.runtime.contracts.prompt_validator_vocab_ssot import (
    experience_bullet_mandatory_proof,
    experience_bullet_states_outcome,
)

SLOT, OTHER = "acme_bullets:01", "acme_bullets:02"


def _row(slot: str, root: str, score: float, *, claim: str = "Built an agent platform.", outcome: str = "", metric: str = "", scope: str = "") -> dict[str, Any]:
    return {
        "claim_unit_id": slot, "section_id": slot.split(":")[0], "root_id": root, "candidate_id": f"{slot}|{root}",
        "target_alignment_score": score, "root_claim_text": claim, "root_claim_outcome": outcome, "metric_text": metric,
        "root_claim_scope": scope,
    }  # fmt: skip


def _solver(calls: list[dict[str, Any]], *, infeasible: frozenset[str] = frozenset()) -> Any:
    """Best row per slot, no root twice, slots with one candidate first."""

    def solve(specs: Any, pools: Any) -> dict[str, Any]:
        calls.append(pools)
        used: set[str] = set()
        rows = []
        for spec in sorted(specs, key=lambda s: len(pools[s["slot_id"]])):
            free = [r for r in pools[spec["slot_id"]] if r["root_id"] not in used | infeasible]
            if not free:
                raise ResumeGraphAllocationError("infeasible", receipt={})
            rows.append(max(free, key=lambda r: r["target_alignment_score"]))
            used.add(rows[-1]["root_id"])
        return {"assignments": rows}

    return solve


def _needs(by_root: dict[str, str]) -> Any:
    def role_needs(rows: Any) -> dict[str, Any]:
        sections: dict[str, list[dict[str, Any]]] = {}
        for r in rows:
            if r["root_id"] in by_root:
                sections.setdefault(r["section_id"], []).append(
                    {"source": "job_posting", "source_id": by_root[r["root_id"]], "match_tier": "clause", "also_answers": []}
                )
        return {"sections": sections}

    return role_needs


def _run(pool: list[dict[str, Any]], *, needs: dict[str, str] | None = None, infeasible: frozenset[str] = frozenset()) -> tuple[Any, Any, Any, Any]:
    other = [_row(OTHER, "reb_other", 4.0, outcome="Reduced release time across teams."), *({**r, "claim_unit_id": OTHER, "candidate_id": f"{OTHER}|{r['root_id']}"} for r in pool)]
    candidates = {SLOT: pool, OTHER: other}
    before = {"assignments": [pool[0], other[0]]}
    calls: list[dict[str, Any]] = []
    plan, receipt = prefer_bullets_with_results(
        before,
        candidate_sets=candidates,
        slot_specs=[{"slot_id": SLOT}, {"slot_id": OTHER}],
        solve=_solver(calls, infeasible=infeasible),
        role_needs=_needs(needs or {}),
    )
    return before, plan, receipt, calls


def _picked(plan: Any) -> dict[str, str]:
    return {r["claim_unit_id"]: r["root_id"] for r in plan["assignments"]}


def test_the_slot_takes_the_best_work_that_states_a_result_and_the_other_slots_keep_theirs() -> None:
    pool = [
        _row(SLOT, "reb_plain", 5.0),
        _row(SLOT, "reb_weaker", 1.0, outcome="Reduced audit effort for reviewers."),
        _row(SLOT, "reb_result", 3.0, outcome="Built accelerators that compressed client adoption from months to weeks."),
    ]
    _, plan, receipt, _ = _run(pool)
    assert _picked(plan) == {SLOT: "reb_result", OTHER: "reb_other"}
    (entry,) = receipt["slots"]
    assert (entry["decision"], entry["root_id"], entry["new_root_id"]) == ("slot_takes_work_that_states_a_result", "reb_plain", "reb_result")
    assert receipt["slots_without_a_stated_result"] == []


def test_one_piece_of_work_without_a_result_is_never_traded_for_another() -> None:
    """A word that only reads like a result ("practice scaling") once won the slot, and both reviewers marked the bullet down."""
    word = _row(SLOT, "reb_word", 4.0, metric="practice scaling for agent solutions")
    assert not row_states_result(word)
    proof = _row(SLOT, "reb_result", 1.0, outcome="Reduced audit effort for reviewers.")
    assert _picked(_run([_row(SLOT, "reb_plain", 5.0), word, proof])[1])[SLOT] == "reb_result"
    before, plan, receipt, calls = _run([_row(SLOT, "reb_plain", 5.0), word])
    assert plan is before and calls == []
    assert receipt["slots"][0]["decision"] == "no_candidate_states_a_result"


def test_with_no_candidate_that_states_a_result_the_plan_stands_and_the_receipt_says_so() -> None:
    before, plan, receipt, calls = _run([_row(SLOT, "reb_plain", 5.0), _row(SLOT, "reb_plain_too", 4.0)])
    assert plan is before and calls == []
    assert receipt["slots"][0]["decision"] == "no_candidate_states_a_result"
    assert receipt["slots_without_a_stated_result"] == [SLOT]


def test_a_role_need_only_the_resultless_work_answers_keeps_it() -> None:
    pool = [_row(SLOT, "reb_plain", 5.0), _row(SLOT, "reb_result", 3.0, outcome="Reduced audit effort for reviewers.")]
    before, plan, receipt, _ = _run(pool, needs={"reb_plain": "jdreq:only"})
    assert plan is before
    (entry,) = receipt["slots"]
    assert entry["decision"] == "resultless_work_kept"
    assert entry["refused"] == [
        {"root_ids": ["reb_result"], "reason": "a_role_need_would_be_lost", "lost_needs": [["acme_bullets", "job_posting", "jdreq:only"]]}
    ]


def test_the_next_work_is_tried_when_the_first_would_lose_a_role_need() -> None:
    pool = [
        _row(SLOT, "reb_plain", 5.0),
        _row(SLOT, "reb_result", 3.0, outcome="Reduced audit effort for reviewers."),
        _row(SLOT, "reb_answers", 1.0, outcome="Improved release quality for clients."),
    ]
    _, plan, receipt, _ = _run(pool, needs={"reb_plain": "jdreq:x", "reb_answers": "jdreq:x"})
    assert _picked(plan)[SLOT] == "reb_answers"
    assert [r["root_ids"] for r in receipt["slots"][0]["refused"]] == [["reb_result"]]


def test_an_infeasible_solution_keeps_the_plan() -> None:
    pool = [_row(SLOT, "reb_plain", 5.0), _row(SLOT, "reb_result", 3.0, outcome="Reduced audit effort for reviewers.")]
    before, plan, receipt, _ = _run(pool, infeasible=frozenset({"reb_result"}))
    assert plan is before
    assert receipt["slots"][0]["refused"] == [{"root_ids": ["reb_result"], "reason": "no_solution"}]


def test_the_only_people_leadership_bullet_is_not_replaced() -> None:
    pool = [
        _row(SLOT, "reb_plain", 5.0, scope="Scaled the engineering organization from 8 to 28."),
        _row(SLOT, "reb_result", 3.0, outcome="Reduced audit effort for reviewers."),
    ]
    assert row_states_role_scope(pool[0]) and not row_states_result(pool[0])
    before, plan, receipt, _ = _run(pool)
    assert plan is before
    assert receipt["slots"][0]["refused"][0]["reason"] == "a_people_leadership_bullet_would_be_lost"


def test_work_the_executive_summary_already_tells_is_not_offered() -> None:
    pool = [
        _row(SLOT, "reb_plain", 5.0),
        _row(SLOT, "reb_told", 4.0, outcome="Reduced audit effort for reviewers."),
        _row(SLOT, "reb_result", 1.0, outcome="Improved release quality for clients."),
    ]
    summary, other = _row("executive_summary:claim:01", "reb_told", 9.0), _row(OTHER, "reb_other", 4.0, outcome="Reduced release time.")

    def solve_with(rows: list[dict[str, Any]]) -> tuple[Any, Any]:
        candidates = {summary["claim_unit_id"]: [summary], SLOT: rows, OTHER: [other]}

        def solve(specs: Any, pools: Any) -> dict[str, Any]:
            return {"assignments": [max(pools[s["slot_id"]], key=lambda r: r["target_alignment_score"]) for s in specs]}

        return prefer_bullets_with_results(
            {"assignments": [summary, rows[0], other]},
            candidate_sets=candidates,
            slot_specs=[{"slot_id": slot} for slot in candidates],
            solve=solve,
            role_needs=_needs({}),
        )

    assert _picked(solve_with(pool)[0])[SLOT] == "reb_result"
    plan, receipt = solve_with(pool[:2])
    assert _picked(plan)[SLOT] == "reb_plain"
    assert receipt["slots"][0]["decision"] == "no_candidate_states_a_result"


def test_writing_guidance_in_the_outcome_field_is_not_a_stated_result() -> None:
    guidance = "Surface the slot's allocated verified graph metric_outcome_id (e.g., scanning sustaining 99.9% uptime)."
    assert experience_bullet_states_outcome(guidance)
    assert not row_states_result(_row(SLOT, "reb_x", 1.0, outcome=guidance))


def test_a_slot_that_only_reads_as_a_result_takes_work_that_states_one() -> None:
    word = _row(SLOT, "reb_word", 5.0, metric="workflow boundary validation")
    _, plan, receipt, _ = _run([word, _row(SLOT, "reb_result", 3.0, outcome="Reduced audit effort for reviewers.")])
    assert _picked(plan)[SLOT] == "reb_result"
    assert receipt["slots_without_a_stated_result"] == []


@pytest.mark.parametrize(
    ("role", "posting"),
    [
        ("Head of AI Strategy", "Firmwide AI strategy, model risk governance, capital allocation, strategic partnerships."),
        ("Chief AI Officer", "Own the AI strategy and agent architecture. Build and improve agents: orchestration, tools, evaluation. Lead the development team."),
    ],
)
def test_the_real_allocation_leaves_no_bullet_slot_resultless_while_its_pool_holds_a_result(role: str, posting: str) -> None:
    from apps_rg.runtime.c0.resume_graph_allocation import build_whole_resume_graph_allocation

    root = Path(__file__).resolve().parents[5]
    plan = build_whole_resume_graph_allocation(repo_root=root, target_role=role, jd_text=posting, briefing_text="")["allocation_plan"]
    receipt = plan[BULLET_RESULT_PREFERENCE_KEY]
    bullets = [r for r in plan["assignments"] if r["section_id"].endswith("_bullets")]
    assert receipt["slots_without_a_stated_result"] == sorted(r["claim_unit_id"] for r in bullets if not row_states_result(r))
    resultless = [r["claim_unit_id"] for r in bullets if not row_states_result(r)]
    explained = {e["slot_id"] for e in receipt["slots"] if e["decision"] != "slot_takes_work_that_states_a_result"}
    assert set(resultless) <= explained
    assert any(e["decision"] == "slot_takes_work_that_states_a_result" for e in receipt["slots"])


HEAD_COUNT = "Led 105 software engineers and data leaders across a utility company."


def _summary_run(pool: list[dict[str, Any]], *, optional: bool = False) -> tuple[Any, Any, Any]:
    before = {"assignments": [pool[0]]}
    plan, receipt = prefer_bullets_with_results(
        before, candidate_sets={pool[0]["claim_unit_id"]: pool}, slot_specs=[{"slot_id": pool[0]["claim_unit_id"], "optional": optional}],
        solve=_solver([]), role_needs=_needs({}),
    )  # fmt: skip
    return before, plan, receipt


def test_a_summary_claim_takes_equally_fitting_work_that_states_a_result() -> None:
    slot = "executive_summary:claim:03"
    pool = [_row(slot, "reb_plain", 2.0), _row(slot, "reb_result", 2.0, outcome="Reduced audit effort for reviewers.")]
    before, plan, _ = _summary_run(pool)
    assert _picked(plan) == {slot: "reb_result"}
    assert _summary_run(pool, optional=True)[1]["assignments"] == before["assignments"]


def test_a_summary_claim_never_trades_role_fit_for_a_result() -> None:
    slot = "executive_summary:claim:03"
    before, plan, receipt = _summary_run([_row(slot, "reb_fits", 3.0), _row(slot, "reb_result", 2.0, outcome="Reduced audit effort for reviewers.")])
    assert plan is before and receipt["summary_claims_without_a_stated_result"] == [slot]


def test_a_summary_claim_stays_with_its_own_role() -> None:
    slot = "executive_summary:claim:03"
    older = {**_row(slot, "reb_older", 5.0, outcome="Reduced audit effort for reviewers."), "employer_lane": "older"}
    before, plan, _ = _summary_run([{**_row(slot, "reb_recent", 3.0), "employer_lane": "recent"}, older])
    assert plan is before


def test_a_head_count_is_not_a_result_for_a_summary_claim() -> None:
    slot = "executive_summary:claim:02"
    row = _row(slot, "reb_team", 3.0, claim=HEAD_COUNT, outcome=HEAD_COUNT)
    before, plan, receipt = _summary_run([row])
    assert plan is before and receipt["slots"][0]["decision"] == "no_candidate_states_a_result"


REVENUE = "sales analytics that generated $10M in new recurring revenue"


def _run_beside_revenue(pool: list[dict[str, Any]], **kwargs: Any) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any]]:
    """The sibling bullet states the $10M, so work that rests on the same figure is refused its own copy."""
    sibling = _row(OTHER, "reb_sibling", 4.0, metric="executive alignment driving $10M in net-new revenue")
    before = {"assignments": [pool[0], sibling]}
    needs = kwargs.pop("role_needs", None) or _needs(kwargs.pop("needs", {}))
    solve = _solver([], infeasible=frozenset(kwargs.pop("infeasible", ())))

    def one_figure_once(specs: Any, pools: Any) -> dict[str, Any]:
        return solve(specs, {k: [r for r in v if k == OTHER or "$10M" not in r["metric_text"]] for k, v in pools.items()})

    plan, receipt = prefer_bullets_with_results(
        before, candidate_sets={SLOT: pool, OTHER: [sibling]}, slot_specs=[{"slot_id": SLOT}, {"slot_id": OTHER}],
        solve=one_figure_once, role_needs=needs,
    )  # fmt: skip
    return before, plan, receipt


def test_work_whose_only_result_a_sibling_states_gives_way_to_other_work() -> None:
    pool = [_row(SLOT, "reb_sales", 5.0), _row(SLOT, "reb_sales", 5.5, metric=REVENUE), _row(SLOT, "reb_models", 3.0)]
    _, plan, receipt = _run_beside_revenue(pool)
    assert _picked(plan) == {SLOT: "reb_models", OTHER: "reb_sibling"}
    assert receipt["slots"][0]["decision"] == "slot_takes_work_that_repeats_no_sibling_result"
    assert receipt["slots_without_a_stated_result"] == [SLOT]


def test_the_work_that_fits_the_role_best_is_tried_first() -> None:
    """Without a figure to rank by, the solver took work close to a sibling's over work that fits the role far better."""
    pool = [_row(SLOT, "reb_sales", 5.0), _row(SLOT, "reb_workshops", 0.6, metric="workshops"), _row(SLOT, "reb_models", 2.4)]
    pool.append(_row(SLOT, "reb_sales", 5.5, metric=REVENUE))
    _, plan, receipt = _run_beside_revenue(pool)
    assert _picked(plan)[SLOT] == "reb_models"
    assert [r["root_ids"] for r in receipt["slots"][0]["refused"]] == [["reb_sales"]]  # its $10M is a sibling's
    # The best fit has no solution: the next one is tried.
    _, plan, receipt = _run_beside_revenue(pool, infeasible={"reb_models"})
    assert _picked(plan)[SLOT] == "reb_workshops"
    assert [r["root_ids"] for r in receipt["slots"][0]["refused"]] == [["reb_sales"], ["reb_models"]]


@pytest.mark.parametrize(("moves_from", "taken"), [("other_bullets", "reb_models"), ("executive_summary", "reb_workshops")])
def test_a_need_may_move_from_another_jobs_bullets_to_this_one_and_from_nowhere_else(moves_from: str, taken: str) -> None:
    def role_needs(assignments: Any) -> dict[str, Any]:
        section = "acme_bullets" if any(r["root_id"] == "reb_models" for r in assignments) else moves_from
        return {"sections": {section: [{"source": "job_posting", "source_id": "ask", "match_tier": CLAUSE_TIER}]}}

    pool = [
        _row(SLOT, "reb_sales", 5.0), _row(SLOT, "reb_sales", 5.5, metric=REVENUE),
        _row(SLOT, "reb_models", 2.4), _row(SLOT, "reb_workshops", 0.6),
    ]  # fmt: skip
    assert _picked(_run_beside_revenue(pool, role_needs=role_needs)[1])[SLOT] == taken


def test_repeating_work_stays_when_it_is_the_only_answer_to_a_role_need_or_all_there_is() -> None:
    sales = [_row(SLOT, "reb_sales", 5.0), _row(SLOT, "reb_sales", 5.5, metric=REVENUE)]
    before, plan, receipt = _run_beside_revenue([*sales, _row(SLOT, "reb_models", 3.0)], needs={"reb_sales": "sell"})
    assert plan is before and receipt["slots"][0]["decision"] == "work_that_only_repeats_a_sibling_result_kept"
    twin = [_row(SLOT, "reb_twin", 3.0), _row(SLOT, "reb_twin", 3.5, metric="pipeline that added $10M in revenue")]
    before, plan, _ = _run_beside_revenue([*sales, *twin])
    assert plan is before


def test_resultless_work_is_kept_when_it_has_another_result_no_sibling_states() -> None:
    pool = [_row(SLOT, "reb_sales", 5.0), _row(SLOT, "reb_sales", 5.5, metric=REVENUE), _row(SLOT, "reb_sales", 5.4, metric="20% joint revenue growth"), _row(SLOT, "reb_models", 3.0)]
    before, plan, _ = _run_beside_revenue(pool, infeasible={"reb_sales"})
    assert plan is before
