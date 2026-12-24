"""A role bullet slot prefers work whose approved text states a result.

The evidence-density check refuses an experience bullet that states no outcome, and the writer may
state only what the slot's approved text holds. A slot given work with no stated result therefore
drafts a bullet the check refuses, however often it is rewritten.

After the allocation is solved this pass looks at every role-bullet slot whose pick has no approved result
(``row_states_result``, the test its prompt, its candidate filter and its check read) and solves the allocation
again with that slot offered only the work in its pool that has one, and every other slot held to the pick it has.
Left free, the other slots reshuffle: on one plan the resultless work only moved to the next slot and pushed out the
work that answered a role need. The pass once searched by whether the words read like a result ("practice scaling",
"value realization") and traded one piece of work without a result for another, and both reviewers marked the bullet
down; such a trade is no longer possible. The solver's own ranking picks among the offered work. Work that another bullet of the section or
the executive summary already tells is not offered. A pick is refused, and the next one tried, when it would lose

* a posting ask or brief fact that a section's role needs carry by a clause match, or
* a section's only people-leadership bullet (``role_scope_coverage``).

The executive summary's required claims get the same pass (its optional claim keeps its own fill rule), with
the summary's test of a result (``executive_summary_claim_result``): a head count is a size, not a result.
Work a bullet or another summary claim already tells is not offered to a summary claim. Neither is work from another
role, nor work that fits the target role less well than the claim's own pick: the summary has three claims, and a
partnerships posting would otherwise trade its alliance work for data modeling with a figure. The summary's only people-leadership claim is not replaced. A claim that stays without a result is named in the receipt, and
the summary writer is told so.

A bullet slot that still has no result is looked at once more. When every figured result its work has shares a
figure with a sibling bullet, the bullet can only tell the sibling's result again without its number, or tell none:
on one plan both reviewers refused it each way. Such a slot takes work from its pool that would not repeat a sibling;
resultless work whose results no sibling tells is still never traded. None of this work brings a figure of its own to
rank by, so it is tried one piece at a time, the best fit to the target role first. Left to the solver, a slot took
partner workshops beside a sibling about partner workshops, over language and machine learning work that fits the
posting four times better. The same refusals hold, but for one: a posting ask that moves from another job's bullets to
the bullet that now answers it is still answered, so it is not lost.

Posting relevance leads: when only the resultless work answers a role need the slot keeps it, and
when the pool holds no work with a stated result the plan stands. The receipt records either case.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from typing import Any

from apps_rg.runtime.c0.allocation.contracts_and_validation import ResumeGraphAllocationError
from apps_rg.runtime.c0.allocation.role_scope_coverage import (
    BULLET_SECTION_SUFFIX,
    SUMMARY_SECTION_ID,
    Solver,
    row_states_role_scope,
)
from apps_rg.runtime.c0.allocation.section_role_needs import CLAUSE_TIER
from apps_rg.runtime.contracts.prompt_validator_vocab_ssot import (
    BULLET_PROOF_QUANTIFIED_METRIC,
    bullet_result_figures,
    executive_summary_claim_result,
    experience_bullet_mandatory_proof,
    row_states_result,
)

BULLET_RESULT_PREFERENCE_KEY = "bullet_result_preference"
BULLET_RESULT_PREFERENCE_SCHEMA_VERSION = "bullet_result_preference_v1"
BULLET_RESULT_PREFERENCE_RULE = (
    "bullet_slot_whose_work_states_no_result_takes_pool_work_that_does_unless_a_role_need_would_be_lost_v1"
)

# assignments -> the plan's role needs record (``build_section_role_needs`` bound to the posting)
RoleNeeds = Callable[[Sequence[Mapping[str, Any]]], Mapping[str, Any]]
# (section id, source, source id) of one ask a section's list carries
Need = tuple[str, str, str]


def _states_result(row: Mapping[str, Any]) -> bool:
    """``row_states_result`` for a bullet; the summary's own test for a summary claim."""
    if str(row.get("section_id") or "") == SUMMARY_SECTION_ID:
        return bool(executive_summary_claim_result(row))
    return row_states_result(row)


def _summary_may_take(row: Mapping[str, Any], pick: Mapping[str, Any]) -> bool:
    """Same role as the claim's own pick, and at least its fit to the target role."""
    fit, floor = (float(r.get("target_alignment_score") or 0.0) for r in (row, pick))
    return fit >= floor and str(row.get("employer_lane") or "") == str(pick.get("employer_lane") or "")


def _judged_picks(plan: Mapping[str, Any]) -> dict[str, Mapping[str, Any]]:
    """The role bullets' and the executive summary's picks, by slot."""
    return {
        str(row.get("claim_unit_id") or ""): row
        for row in plan.get("assignments") or ()
        if isinstance(row, Mapping)
        and (str(row.get("section_id") or "").endswith(BULLET_SECTION_SUFFIX) or row.get("section_id") == SUMMARY_SECTION_ID)
    }


def _held_to_picks(
    plan: Mapping[str, Any], pools: Mapping[str, Sequence[Mapping[str, Any]]], open_slot_id: str
) -> dict[str, list[dict[str, Any]]]:
    """Each filled slot but the open one, with only its current pick to choose from."""
    out: dict[str, list[dict[str, Any]]] = {}
    for row in plan.get("assignments") or ():
        slot_id = str(row.get("claim_unit_id") or "")
        if slot_id != open_slot_id:
            picked = [dict(c) for c in pools.get(slot_id) or () if str(c.get("candidate_id") or "") == str(row.get("candidate_id") or "")]
            if picked:
                out[slot_id] = picked
    return out


def _resultless(plan: Mapping[str, Any]) -> list[str]:
    return sorted(slot_id for slot_id, row in _judged_picks(plan).items() if not _states_result(row))


def _quantified_figures(row: Mapping[str, Any]) -> frozenset[str]:
    """The figures of the row's quantified result; empty when it has none."""
    kind, text = experience_bullet_mandatory_proof(row)
    return frozenset(bullet_result_figures(text)) if kind == BULLET_PROOF_QUANTIFIED_METRIC else frozenset()


def _figured_results(offered: Mapping[str, Sequence[Mapping[str, Any]]], section_id: str) -> dict[str, set[frozenset[str]]]:
    """Each root's approved figured results in a section's pools, as sets of figures."""
    out: dict[str, set[frozenset[str]]] = {}
    for rows in offered.values():
        for row in rows:
            if row.get("section_id") == section_id and (figures := _quantified_figures(row)):
                out.setdefault(str(row.get("root_id") or ""), set()).add(figures)
    return out


def _only_repeats(results: set[frozenset[str]], sibling_figures: set[str]) -> bool:
    """The work has figured results, and a sibling bullet already states a figure of each one."""
    return bool(results) and all(figures & sibling_figures for figures in results)


def _by_fit(rows: Sequence[dict[str, Any]]) -> list[list[dict[str, Any]]]:
    """The rows of each piece of work, the best fit to the target role first."""
    by_root: dict[str, list[dict[str, Any]]] = {}
    for row in rows:
        by_root.setdefault(str(row.get("root_id") or ""), []).append(row)
    fit = {root: max(float(r.get("target_alignment_score") or 0.0) for r in work) for root, work in by_root.items()}
    return [by_root[root] for root in sorted(by_root, key=lambda root: (-fit[root], root))]


def _moved_to(section_id: str, need: Need, kept: set[Need]) -> bool:
    """Another job's bullets carried the ask, and this section's bullets now do."""
    return need[0] != section_id and need[0].endswith(BULLET_SECTION_SUFFIX) and (section_id, *need[1:]) in kept


def _scope_sections(plan: Mapping[str, Any]) -> set[str]:
    return {str(row.get("section_id") or "") for row in _judged_picks(plan).values() if row_states_role_scope(row)}


def answered_needs(record: Mapping[str, Any]) -> set[Need]:
    """Every ask a section's list carries by a clause match. A closest-ask or own-work entry is the
    list's fallback when nothing matched, so it is no answer to protect."""
    return {
        (str(section_id), str(ask.get("source") or ""), str(ask.get("source_id") or ""))
        for section_id, listed in (record.get("sections") or {}).items()
        for need in listed
        if need.get("match_tier") == CLAUSE_TIER
        for ask in (need, *(need.get("also_answers") or ()))
    }


def prefer_bullets_with_results(
    plan: dict[str, Any],
    *,
    candidate_sets: Mapping[str, Sequence[Mapping[str, Any]]],
    slot_specs: Sequence[Mapping[str, Any]],
    solve: Solver,
    role_needs: RoleNeeds,
    pools: Mapping[str, Sequence[Mapping[str, Any]]] | None = None,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Return ``(plan, receipt)``. ``slot_specs`` and ``pools`` are the ones ``plan`` was solved from."""
    receipt: dict[str, Any] = {
        "schema_version": BULLET_RESULT_PREFERENCE_SCHEMA_VERSION,
        "rule": BULLET_RESULT_PREFERENCE_RULE,
        "slots": [],
    }
    specs = [dict(spec) for spec in slot_specs]
    optional = {str(spec.get("slot_id") or "") for spec in specs if spec.get("optional")}
    pending = [slot_id for slot_id in _resultless(plan) if slot_id not in optional]
    offered = {**candidate_sets, **(pools or {})}
    needs = answered_needs(role_needs(plan.get("assignments") or [])) if pending else set()
    for slot_id in pending:
        picks = _judged_picks(plan)
        section_id, current = str(picks[slot_id].get("section_id") or ""), str(picks[slot_id].get("root_id") or "")
        for_summary = section_id == SUMMARY_SECTION_ID
        told = {str(r.get("root_id") or "") for sid, r in picks.items() if sid != slot_id and (for_summary or r.get("section_id") == section_id)}
        summary = {str(r.get("root_id") or "") for r in plan.get("assignments") or () if r.get("section_id") == SUMMARY_SECTION_ID}
        told |= summary - {current}
        required = next((str(spec.get("required_root_id") or "") for spec in specs if spec.get("slot_id") == slot_id), "")
        open_rows = [
            dict(row)
            for row in offered.get(slot_id) or ()
            if str(row.get("root_id") or "") not in told and (not required or str(row.get("root_id") or "") == required)
            and (not for_summary or _summary_may_take(row, picks[slot_id]))
        ]
        entry: dict[str, Any] = {"slot_id": slot_id, "root_id": current, "decision": "no_candidate_states_a_result", "refused": []}
        receipt["slots"].append(entry)

        def _take(rows: list[dict[str, Any]], decision: str, *, needs_result: bool, may_move: bool = False) -> bool:
            nonlocal plan, needs
            while rows:
                try:
                    solved = solve(specs, {**offered, **_held_to_picks(plan, offered, slot_id), slot_id: rows})
                    kept = answered_needs(role_needs(solved.get("assignments") or []))
                except ResumeGraphAllocationError:
                    entry["refused"].append({"root_ids": sorted({str(r["root_id"]) for r in rows}), "reason": "no_solution"})
                    return False
                root_id = str(_judged_picks(solved)[slot_id].get("root_id") or "")
                lost = sorted(n for n in needs - kept if not (may_move and _moved_to(section_id, n, kept)))
                if needs_result and not _states_result(_judged_picks(solved)[slot_id]):
                    entry["refused"].append({"root_ids": [root_id], "reason": "the_solved_slot_states_no_result"})
                elif lost:
                    entry["refused"].append({"root_ids": [root_id], "reason": "a_role_need_would_be_lost", "lost_needs": [list(n) for n in lost]})
                elif _scope_sections(plan) - _scope_sections(solved):
                    entry["refused"].append({"root_ids": [root_id], "reason": "a_people_leadership_bullet_would_be_lost"})
                else:
                    plan, needs = solved, kept
                    entry.update(decision=decision, new_root_id=root_id)
                    return True
                rows = [row for row in rows if row["root_id"] != root_id]
            return False

        stating = [row for row in open_rows if _states_result(row)]
        if stating:
            entry["decision"] = "resultless_work_kept"
        if _take(stating, "slot_takes_work_that_states_a_result", needs_result=True) or for_summary:
            continue
        results = _figured_results(offered, section_id)
        sibling_figures = {f for sid, r in picks.items() if sid != slot_id and r.get("section_id") == section_id for f in _quantified_figures(r)}
        if _only_repeats(results.get(current, set()), sibling_figures):
            entry["decision"] = "work_that_only_repeats_a_sibling_result_kept"
            fresh = [r for r in open_rows if not _only_repeats(results.get(str(r.get("root_id") or ""), set()), sibling_figures)]
            for work in _by_fit(fresh):
                if _take(work, "slot_takes_work_that_repeats_no_sibling_result", needs_result=False, may_move=True):
                    break
    summary_claims = [slot_id for slot_id in _resultless(plan) if slot_id.startswith(f"{SUMMARY_SECTION_ID}:")]
    receipt["slots_without_a_stated_result"] = sorted(
        slot_id
        for slot_id, row in _judged_picks(plan).items()
        if row.get("section_id") != SUMMARY_SECTION_ID and not row_states_result(row)
    )
    receipt["summary_claims_without_a_stated_result"] = summary_claims
    return plan, receipt


__all__ = [
    "BULLET_RESULT_PREFERENCE_KEY",
    "BULLET_RESULT_PREFERENCE_RULE",
    "BULLET_RESULT_PREFERENCE_SCHEMA_VERSION",
    "answered_needs",
    "prefer_bullets_with_results",
    "row_states_result",
]
