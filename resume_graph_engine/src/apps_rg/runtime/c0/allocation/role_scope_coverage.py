"""A JD line that asks for leading people gets a role bullet where a verified fact shows it.

The competencies section covers the JD's requirement lines through its skills
(``jd_requirement_coverage``). Role bullets are chosen by mandate alignment alone, and one bullet
root can lose its slot only because sections solved earlier (the summary, the headline) used up its
skills: on run 8a744287d9b6 the one role episode that states a team's growth lost its bullet that
way, and no bullet under any employer showed the candidate leading people.

After the allocation is solved this pass looks, per role-bullet section, for a role episode that

* states who the role led in its scope prose or allocated metric (``detail_ownership.row_role_scope``,
  the definition the role narrative's prompt and gate use), and
* is linked in the section's source plan to a verified skill that covers a matchable JD requirement
  line in the plan's requirement-coverage receipt,

and is allocated neither to that section's bullets nor to the executive summary (a summary-allocated
episode reaches the role through its narrative instead). It then solves the allocation again with
one of the section's slots required to take that episode, trying the slot whose current pick has
the lowest target alignment first, and keeps the first solution the hard constraints allow. The
required slot is offered the episode's rows whose skill covers the line, taken from the unranked
pool: pool ranking keeps a few skills per episode, and on that run all three kept skills were
already used by the summary and the headline, so without the covering skill the headline would
have had to give one up. Nothing changes when the JD has no such line, requirement coverage did not run, a section already shows a
people-leadership episode, or no slot can take the episode.

Applying the skills coverage rule to bullets as it stands was rejected on the same run: scored
against bullet rows, the line "Lead technical partners and the development team" is covered only
by the episode the summary already owns and by three reference-architecture rows that share the
word "technical" with it.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from typing import Any

from apps_rg.runtime.c0.allocation.contracts_and_validation import ResumeGraphAllocationError
from apps_rg.runtime.c0.allocation.detail_ownership import SUMMARY_SECTION_ID, row_role_scope

ROLE_SCOPE_COVERAGE_KEY = "role_scope_requirement_coverage"
ROLE_SCOPE_COVERAGE_SCHEMA_VERSION = "role_scope_requirement_coverage_v1"
ROLE_SCOPE_COVERAGE_RULE = (
    "per_bullet_section_one_slot_takes_the_people_leadership_episode_whose_verified_skill_covers_a_"
    "jd_requirement_line_lowest_alignment_slot_first_v1"
)
BULLET_SECTION_SUFFIX = "_bullets"

# (slot specs, {slot id: candidate rows that replace the slot's pool}) -> solved plan
Solver = Callable[[Sequence[Mapping[str, Any]], Mapping[str, Sequence[Mapping[str, Any]]]], dict[str, Any]]


def _line_skills(coverage_receipt: Mapping[str, Any]) -> dict[str, set[str]]:
    """Matchable requirement line id -> the skills that cover it (empty when coverage did not run)."""
    if str(coverage_receipt.get("status") or "") != "active":
        return {}
    out: dict[str, set[str]] = {}
    for line in coverage_receipt.get("requirement_lines") or ():
        if not isinstance(line, Mapping) or line.get("matchable") is not True:
            continue
        skills = {str(row.get("skill_id") or "") for row in line.get("covering_skills") or () if isinstance(row, Mapping)} - {""}
        if skills:
            out[str(line.get("requirement_id") or "")] = skills
    return out


def _verified_root_skills(section_plan: Mapping[str, Any]) -> dict[str, set[str]]:
    """Role episode id -> its verified skills in one section's source plan."""
    out: dict[str, set[str]] = {}
    for row in section_plan.get("graph_candidate_decision_ledger") or ():
        if not isinstance(row, Mapping) or str(row.get("candidate_type") or "") != "leaf_skill":
            continue
        authority = row.get("authority")
        if row.get("authority_pass") is True or (isinstance(authority, Mapping) and authority.get("authority_pass") is True):
            root_id, skill_id = str(row.get("root_id") or ""), str(row.get("candidate_id") or "")
            if root_id and skill_id:
                out.setdefault(root_id, set()).add(skill_id)
    return out


def row_states_role_scope(row: Mapping[str, Any]) -> bool:
    return bool(row_role_scope(row) or row_role_scope({"root_claim_scope": row.get("metric_text")}))


def cover_role_scope_requirements(
    plan: dict[str, Any],
    *,
    candidate_sets: Mapping[str, Sequence[Mapping[str, Any]]],
    slot_specs: Sequence[Mapping[str, Any]],
    section_plans: Mapping[str, Mapping[str, Any]],
    coverage_receipt: Mapping[str, Any],
    solve: Solver,
    unranked_candidate_sets: Mapping[str, Sequence[Mapping[str, Any]]] | None = None,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Return ``(plan, receipt)``; the plan is re-solved once per section the rule applies to."""
    receipt: dict[str, Any] = {
        "schema_version": ROLE_SCOPE_COVERAGE_SCHEMA_VERSION,
        "rule": ROLE_SCOPE_COVERAGE_RULE,
        "status": "active",
        "sections": [],
    }
    line_skills = _line_skills(coverage_receipt)
    if not line_skills:
        receipt["status"] = "no_matchable_requirement_lines"
        return plan, receipt
    specs = [dict(spec) for spec in slot_specs]
    pools: dict[str, list[dict[str, Any]]] = {}
    sections = sorted({str(spec.get("section_id") or "") for spec in specs if str(spec.get("section_id") or "").endswith(BULLET_SECTION_SUFFIX)})
    for section_id in sections:
        slot_ids = [str(spec["slot_id"]) for spec in specs if spec.get("section_id") == section_id]
        root_skills = _verified_root_skills(section_plans.get(section_id) or {})
        scope_roots: dict[str, list[str]] = {}
        for slot_id in slot_ids:
            for row in candidate_sets.get(slot_id) or ():
                root_id = str(row.get("root_id") or "")
                if root_id and root_id not in scope_roots and row_states_role_scope(row):
                    lines = sorted(req for req, skills in line_skills.items() if skills & root_skills.get(root_id, set()))
                    if lines:
                        scope_roots[root_id] = lines
        if not scope_roots:
            continue
        assignments = [row for row in plan.get("assignments") or () if isinstance(row, Mapping)]
        picks = {str(row.get("claim_unit_id") or ""): row for row in assignments if row.get("section_id") == section_id}
        summary_roots = {str(row.get("root_id") or "") for row in assignments if row.get("section_id") == SUMMARY_SECTION_ID}
        entry: dict[str, Any] = {"section_id": section_id, "candidate_root_ids": sorted(scope_roots)}
        receipt["sections"].append(entry)
        shown = sorted(str(row.get("root_id") or "") for row in picks.values() if row_states_role_scope(row))
        if shown:
            entry.update({"decision": "already_allocated", "root_ids": shown})
            continue
        open_roots = [root_id for root_id in sorted(scope_roots) if root_id not in summary_roots]
        if not open_roots:
            entry.update({"decision": "allocated_to_executive_summary", "root_ids": sorted(scope_roots)})
            continue

        def _best_alignment(root_id: str) -> float:
            return max(
                (float(row.get("target_alignment_score") or 0.0) for slot_id in slot_ids for row in candidate_sets.get(slot_id) or () if str(row.get("root_id") or "") == root_id),
                default=0.0,
            )

        root_id = sorted(open_roots, key=lambda rid: (-len(scope_roots[rid]), -_best_alignment(rid), rid))[0]
        reachable = [
            slot_id
            for slot_id in slot_ids
            if any(str(row.get("root_id") or "") == root_id and row_states_role_scope(row) for row in candidate_sets.get(slot_id) or ())
        ] or [
            slot_id for slot_id in slot_ids if any(str(row.get("root_id") or "") == root_id for row in candidate_sets.get(slot_id) or ())
        ]
        reachable.sort(key=lambda slot_id: (float((picks.get(slot_id) or {}).get("target_alignment_score") or 0.0), slot_id))
        entry.update({"decision": "no_slot_can_take_the_episode", "root_id": root_id, "covered_requirement_ids": scope_roots[root_id], "tried_slot_ids": []})
        for slot_id in reachable:
            trial = [({**spec, "required_root_id": root_id} if spec.get("slot_id") == slot_id else spec) for spec in specs]
            covering = {skill for req in scope_roots[root_id] for skill in line_skills[req]}
            episode_rows = [
                dict(row)
                for row in (unranked_candidate_sets or {}).get(slot_id) or ()
                if str(row.get("root_id") or "") == root_id and str(row.get("skill_id") or "") in covering
            ]
            trial_pools = {**pools, slot_id: episode_rows} if episode_rows else pools
            entry["tried_slot_ids"].append(slot_id)
            try:
                solved = solve(trial, trial_pools)
            except ResumeGraphAllocationError:
                continue
            displaced = str((picks.get(slot_id) or {}).get("root_id") or "")
            plan, specs, pools = solved, trial, dict(trial_pools)
            entry.update({"decision": "slot_required_to_take_the_episode", "slot_id": slot_id, "displaced_root_id": displaced})
            break
    return plan, receipt


__all__ = [
    "ROLE_SCOPE_COVERAGE_KEY",
    "ROLE_SCOPE_COVERAGE_RULE",
    "ROLE_SCOPE_COVERAGE_SCHEMA_VERSION",
    "cover_role_scope_requirements",
    "row_states_role_scope",
]
