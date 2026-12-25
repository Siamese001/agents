"""One headline proof answers the posting, whenever the headline's own candidates include work that does.

The headline is graded against the asks its allocated work answers (``section_role_needs``), and a headline
whose work answers none fails the plan. Its slots are filled by target alignment alone. With two of them
(the lead is a value proposition, not an assigned root) both can go to well-aligned work that shares no
word with a short posting, while the next candidate answers it.

After the allocation is solved this pass solves it again with one headline slot required to take work that
answers an ask: the slot whose pick has the lowest target alignment first, work that states a clause of an
ask before work that only shares its closest words, better aligned work first within each. It keeps the
first solution the hard constraints allow. Nothing changes when the headline already answers an ask, the
posting asks for nothing, or no candidate answers; the needs list then fails the plan as before.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from typing import Any

from apps_rg.runtime.c0.allocation.contracts_and_validation import ResumeGraphAllocationError
from apps_rg.runtime.c0.allocation.role_scope_coverage import Solver
from apps_rg.runtime.c0.allocation.section_role_needs import CLAUSE_TIER

HEADLINE_ROLE_NEED_COVERAGE_KEY = "headline_role_need_coverage"
HEADLINE_ROLE_NEED_COVERAGE_SCHEMA_VERSION = "headline_role_need_coverage_v1"
HEADLINE_SECTION_ID = "headline"

# headline rows -> the needs they answer; empty when they answer none
HeadlineNeeds = Callable[[Sequence[Mapping[str, Any]]], Sequence[Mapping[str, Any]]]


def cover_headline_role_need(
    plan: dict[str, Any],
    *,
    candidate_sets: Mapping[str, Sequence[Mapping[str, Any]]],
    slot_specs: Sequence[Mapping[str, Any]],
    solve: Solver,
    headline_needs: HeadlineNeeds,
    pools: Mapping[str, Sequence[Mapping[str, Any]]] | None = None,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Return ``(plan, receipt)``. ``slot_specs`` and ``pools`` are the ones ``plan`` was solved from."""
    receipt: dict[str, Any] = {"schema_version": HEADLINE_ROLE_NEED_COVERAGE_SCHEMA_VERSION, "decision": "already_answers_an_ask"}

    def _headline(solved: Mapping[str, Any]) -> list[Mapping[str, Any]]:
        return [row for row in solved.get("assignments") or () if row.get("section_id") == HEADLINE_SECTION_ID]

    picks = _headline(plan)
    if not picks or headline_needs(picks):
        return plan, receipt
    offered = {**candidate_sets, **(pools or {})}
    ranked: list[tuple[int, float, str, str]] = []
    alignment = {str(r.get("claim_unit_id") or ""): float(r.get("target_alignment_score") or 0.0) for r in picks}
    slot_order = sorted(alignment, key=lambda slot_id: (alignment[slot_id], slot_id))
    for slot_id in slot_order:
        by_root: dict[str, list[Mapping[str, Any]]] = {}
        for row in offered.get(slot_id) or ():
            by_root.setdefault(str(row.get("root_id") or ""), []).append(row)
        for root_id, rows in by_root.items():
            answered = headline_needs(rows)
            if answered:
                closest_only = 0 if any(need.get("match_tier") == CLAUSE_TIER for need in answered) else 1
                ranked.append((closest_only, -max(float(r.get("target_alignment_score") or 0.0) for r in rows), root_id, slot_id))
    receipt["tried"] = []
    receipt["decision"] = "no_slot_can_take_work_that_answers" if ranked else "no_candidate_answers_an_ask"
    for _tier, _fit, root_id, slot_id in sorted(ranked, key=lambda r: (*r[:3], slot_order.index(r[3]))):
        receipt["tried"].append({"slot_id": slot_id, "root_id": root_id})
        trial = [({**spec, "required_root_id": root_id} if spec.get("slot_id") == slot_id else dict(spec)) for spec in slot_specs]
        try:
            solved = solve(trial, pools or {})
        except ResumeGraphAllocationError:
            continue
        if headline_needs(_headline(solved)):
            receipt.update(decision="slot_required_to_take_work_that_answers", slot_id=slot_id, root_id=root_id)
            return solved, receipt
    return plan, receipt


__all__ = [
    "HEADLINE_ROLE_NEED_COVERAGE_KEY",
    "HEADLINE_ROLE_NEED_COVERAGE_SCHEMA_VERSION",
    "cover_headline_role_need",
]
