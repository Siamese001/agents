"""A role bullet slot prefers work whose approved text states a result.

The evidence-density check refuses an experience bullet that states no outcome, and the writer may
state only what the slot's approved text holds. A slot given work with no stated result therefore
drafts a bullet the check refuses, however often it is rewritten.

After the allocation is solved this pass looks at every role-bullet slot whose pick states no result
in its claim, its outcome or its allocated metric (``experience_bullet_states_outcome``, the check's
own predicate) and solves the allocation again with that slot offered only the work in its pool that
does, and every other slot held to the pick it has. Left free, the other slots reshuffle: on one plan
the resultless work only moved to the next slot and pushed out the work that answered a role need.
Work that carries the slot's mandatory proof (``experience_bullet_mandatory_proof``) is offered first:
other work can meet the predicate on a single word ("practice scaling") and still give the writer no
result to state. The solver's own ranking picks among the offered work. Work that another bullet of the section or
the executive summary already tells is not offered. A pick is refused, and the next one tried, when it would lose

* a posting ask or brief fact that a section's role needs carry by a clause match, or
* a section's only people-leadership bullet (``role_scope_coverage``).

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
    business_outcome_proof_text,
    experience_bullet_mandatory_proof,
    experience_bullet_states_outcome,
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


def row_states_result(row: Mapping[str, Any]) -> bool:
    """The row's approved claim, outcome or allocated metric states a result by the density check's test.

    The outcome goes through ``business_outcome_proof_text``, the same test for a field that some
    episodes fill with writing guidance instead of a result."""
    return bool(
        experience_bullet_states_outcome(str(row.get("root_claim_text") or ""))
        or experience_bullet_states_outcome(str(row.get("metric_text") or ""))
        or business_outcome_proof_text(str(row.get("root_claim_outcome") or ""))
    )


def _bullet_picks(plan: Mapping[str, Any]) -> dict[str, Mapping[str, Any]]:
    return {
        str(row.get("claim_unit_id") or ""): row
        for row in plan.get("assignments") or ()
        if isinstance(row, Mapping) and str(row.get("section_id") or "").endswith(BULLET_SECTION_SUFFIX)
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
    return sorted(slot_id for slot_id, row in _bullet_picks(plan).items() if not row_states_result(row))


def _scope_sections(plan: Mapping[str, Any]) -> set[str]:
    return {str(row.get("section_id") or "") for row in _bullet_picks(plan).values() if row_states_role_scope(row)}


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
    pending = _resultless(plan)
    if not pending:
        return plan, receipt
    specs = [dict(spec) for spec in slot_specs]
    offered = {**candidate_sets, **(pools or {})}
    needs = answered_needs(role_needs(plan.get("assignments") or []))
    for slot_id in pending:
        picks = _bullet_picks(plan)
        section_id, current = str(picks[slot_id].get("section_id") or ""), str(picks[slot_id].get("root_id") or "")
        told = {str(r.get("root_id") or "") for sid, r in picks.items() if sid != slot_id and r.get("section_id") == section_id}
        summary = {str(r.get("root_id") or "") for r in plan.get("assignments") or () if r.get("section_id") == SUMMARY_SECTION_ID}
        told |= summary - {current}
        required = next((str(spec.get("required_root_id") or "") for spec in specs if spec.get("slot_id") == slot_id), "")
        stating = [
            dict(row)
            for row in offered.get(slot_id) or ()
            if row_states_result(row) and str(row.get("root_id") or "") not in told and (not required or str(row.get("root_id") or "") == required)
        ]
        entry: dict[str, Any] = {"slot_id": slot_id, "root_id": current, "decision": "no_candidate_states_a_result", "refused": []}
        receipt["slots"].append(entry)
        proven = [row for row in stating if experience_bullet_mandatory_proof(row)[0]]
        tiers = [proven, [row for row in stating if row not in proven]]
        while any(tiers):
            entry["decision"] = "resultless_work_kept"
            stating = tiers[0]
            if not stating:
                tiers.pop(0)
                continue
            try:
                solved = solve(specs, {**offered, **_held_to_picks(plan, offered, slot_id), slot_id: stating})
                kept = answered_needs(role_needs(solved.get("assignments") or []))
            except ResumeGraphAllocationError:
                entry["refused"].append({"root_ids": sorted({str(r["root_id"]) for r in stating}), "reason": "no_solution"})
                tiers.pop(0)
                continue
            root_id = str(_bullet_picks(solved)[slot_id].get("root_id") or "")
            lost = sorted(needs - kept)
            if lost:
                entry["refused"].append({"root_ids": [root_id], "reason": "a_role_need_would_be_lost", "lost_needs": [list(n) for n in lost]})
            elif _scope_sections(plan) - _scope_sections(solved):
                entry["refused"].append({"root_ids": [root_id], "reason": "a_people_leadership_bullet_would_be_lost"})
            else:
                plan, needs = solved, kept
                entry.update(decision="slot_takes_work_that_states_a_result", new_root_id=root_id)
                break
            tiers[0] = [row for row in stating if row["root_id"] != root_id]
    receipt["slots_without_a_stated_result"] = _resultless(plan)
    return plan, receipt


__all__ = [
    "BULLET_RESULT_PREFERENCE_KEY",
    "BULLET_RESULT_PREFERENCE_RULE",
    "BULLET_RESULT_PREFERENCE_SCHEMA_VERSION",
    "answered_needs",
    "prefer_bullets_with_results",
    "row_states_result",
]
