"""Replay the deterministic allocation stages and check the plan itself against X2.

Two allocation bundles feed the same downstream stages:

* recorded: the live run's own solver picks (``modular_r4/resume_graph_allocation``), which used the
  embedding model. The derived narrative rows are removed and derived again with today's code,
  then the plan is re-finalized and the usage ledger and section evidence contracts are rebuilt.
  This is the bundle the live lanes would see if the run started today with the same picks.
* resolve: section plans and the whole allocation rebuilt from the saved JD, briefing and target
  role with today's code. Embeddings are off inside the guard, so the allocation takes the code's
  own no-embedding route; its picks can differ from a live run that had the embedding model.

Downstream of each bundle, with today's code:

* career thesis alignment over the allocation, as the live run calls it after writing the bundle;
* every generated lane's proof stage (``load_section_proof_for_lane``): the frozen source-plan
  checks, the slice of the allocation for the lane and its authority projection, the front spine
  and the product evidence authority. A lane whose proof stage raises is a FAIL row; this is where
  run 43's unify_narrative failed live. The slice itself is checked: as many rows as the lane's
  budget (and, for bullet lanes, its pool slots), none repeated, none from another section;
* plan-level X2: the competencies layout the allocation plans (one category per bundle, the
  taxonomy label, one graph-bound term per allocated unit) through the structural competencies
  gates, the IBM held-figure gates over every figure an IBM row asks the writer to state, and the
  allocation's own validation and evidence-contract coverage.
"""

from __future__ import annotations

import tempfile
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Iterator, Mapping

from apps_rg.runtime.model_free_preflight.contracts import FAIL, INFO, NOT_REPLAYED, PASS, RowSink
from apps_rg.runtime.model_free_preflight.saved_run import SavedRun
from apps_rg.runtime.model_free_preflight.transport_guard import _env_override

DERIVED_REASON = "derived_alternative_from_frozen_bullet_allocation"
IBM_HOLD_GATE_BY_SECTION: Mapping[str, str] = {
    "ibm_bullets": "x2_ibm_hold_metric_forbidden_in_output",
    "ibm_narrative": "x2_ibm_narrative_hold_metric_forbidden",
}


@dataclass
class AllocationBundle:
    allocation_plan: dict[str, Any]
    usage_ledger: dict[str, Any]
    section_final_evidence_contracts: dict[str, Any]
    section_plans: dict[str, Any]

    def as_mapping(self) -> dict[str, Any]:
        return {
            "allocation_plan": self.allocation_plan,
            "usage_ledger": self.usage_ledger,
            "section_final_evidence_contracts": self.section_final_evidence_contracts,
            "section_plans": self.section_plans,
        }


# --------------------------------------------------------------------------- bundles
def strip_derived_narratives(plan: Mapping[str, Any]) -> dict[str, Any]:
    """The recorded plan as the solver left it, before narrative rows were derived from it."""
    from apps_rg.runtime.c0.allocation.contracts_and_validation import NARRATIVE_DERIVATION_POLICY

    out = dict(plan)
    out["assignments"] = [
        dict(row)
        for row in plan.get("assignments") or []
        if isinstance(row, Mapping) and str(row.get("section_id") or "") not in NARRATIVE_DERIVATION_POLICY
    ]
    out["candidate_decisions"] = [
        dict(row)
        for row in plan.get("candidate_decisions") or []
        if isinstance(row, Mapping) and DERIVED_REASON not in (row.get("reason_codes") or [])
    ]
    return out


def rederive_recorded_bundle(run: SavedRun) -> AllocationBundle:
    from apps_rg.runtime.c0.allocation.contracts_and_validation import (
        build_resume_graph_usage_ledger,
        finalize_resume_graph_allocation_plan,
    )
    from apps_rg.runtime.c0.allocation.section_role_needs import (
        SECTION_ROLE_NEEDS_KEY,
        add_narrative_role_needs,
        build_section_role_needs,
    )
    from apps_rg.runtime.c0.brief_source_facts import load_brief_source_facts
    from apps_rg.runtime.c0.allocation.solver import (
        _append_derived_narrative_assignments,
        build_section_final_evidence_contracts,
    )

    section_plans = dict(run.recorded_section_plans)
    solved = strip_derived_narratives(run.recorded_plan)
    # Today's code fixes the role needs from the run's own posting and brief facts, whatever the
    # recorded plan holds (an older run's plan holds none).
    brief_facts = load_brief_source_facts(run.run_dir)
    solved[SECTION_ROLE_NEEDS_KEY] = build_section_role_needs(
        solved["assignments"], jd_text=run.jd_text, brief_source_facts=brief_facts
    )
    plan = _append_derived_narrative_assignments(solved, section_plans=section_plans)
    plan[SECTION_ROLE_NEEDS_KEY] = add_narrative_role_needs(
        plan[SECTION_ROLE_NEEDS_KEY], plan["assignments"], jd_text=run.jd_text, brief_source_facts=brief_facts
    )
    plan = finalize_resume_graph_allocation_plan(plan)
    return AllocationBundle(
        allocation_plan=plan,
        usage_ledger=build_resume_graph_usage_ledger(plan),
        section_final_evidence_contracts=build_section_final_evidence_contracts(
            allocation_plan=plan, section_plans=section_plans
        ),
        section_plans=section_plans,
    )


def resolve_bundle(run: SavedRun, repo_root: Path) -> AllocationBundle:
    from apps_rg.runtime.c0.allocation.orchestration import build_whole_resume_graph_allocation
    from apps_rg.runtime.c0.brief_source_facts import load_brief_source_facts

    bundle = build_whole_resume_graph_allocation(
        repo_root=repo_root,
        target_role=run.target_role,
        jd_text=run.jd_text,
        briefing_text=run.briefing_text,
        embedding_skill_scores_by_section=None,
        brief_source_facts=load_brief_source_facts(run.run_dir),
    )
    return AllocationBundle(
        allocation_plan=dict(bundle["allocation_plan"]),
        usage_ledger=dict(bundle["usage_ledger"]),
        section_final_evidence_contracts=dict(bundle["section_final_evidence_contracts"]),
        section_plans=dict(bundle["section_plans"]),
    )


def _assignments_by_section(plan: Mapping[str, Any]) -> dict[str, list[tuple[str, str]]]:
    out: dict[str, list[tuple[str, str]]] = {}
    for row in plan.get("assignments") or []:
        if isinstance(row, Mapping):
            out.setdefault(str(row.get("section_id") or ""), []).append(
                (str(row.get("claim_unit_id") or ""), str(row.get("candidate_id") or ""))
            )
    return {section: sorted(rows) for section, rows in out.items()}


def changed_sections(before: Mapping[str, Any], after: Mapping[str, Any]) -> list[str]:
    left, right = _assignments_by_section(before), _assignments_by_section(after)
    return sorted(section for section in set(left) | set(right) if left.get(section) != right.get(section))


# --------------------------------------------------------------------------- downstream stages
@contextmanager
def bundle_bound(bundle: AllocationBundle, scratch: Path) -> Iterator[dict[str, str]]:
    """Write the bundle with the production writer and bind the lane env to it, as the live run does."""
    from apps_rg.runtime.c0.allocation.contracts_and_validation import (
        ALLOCATION_PLAN_ENV,
        ALLOCATION_USAGE_LEDGER_ENV,
        SECTION_EVIDENCE_CONTRACTS_ENV,
        SECTION_SOURCE_PLANS_ENV,
    )
    from apps_rg.runtime.c0.allocation.orchestration import write_whole_resume_graph_allocation_bundle
    from apps_rg.runtime.c0.graph_skill_embedding_allocation import GRAPH_SKILL_EMBEDDING_ALLOWLISTS_ENV

    out_dir = Path(tempfile.mkdtemp(prefix="allocation_", dir=scratch))
    refs = write_whole_resume_graph_allocation_bundle(bundle.as_mapping(), output_dir=out_dir)
    env = {
        ALLOCATION_PLAN_ENV: refs["allocation_plan"],
        ALLOCATION_USAGE_LEDGER_ENV: refs["usage_ledger"],
        SECTION_EVIDENCE_CONTRACTS_ENV: refs["section_final_evidence_contracts"],
        SECTION_SOURCE_PLANS_ENV: refs["section_plans"],
        GRAPH_SKILL_EMBEDDING_ALLOWLISTS_ENV: None,
    }
    with _env_override(env):
        yield refs


def run_career_thesis(sink: RowSink, track: str, run: SavedRun, bundle: AllocationBundle, refs: Mapping[str, str]) -> None:
    from apps_rg.runtime.reasoning.CareerThesisAlignmentAgent import execute_career_thesis_alignment

    plan = bundle.allocation_plan
    ok, _ = sink.run(
        track,
        "career_thesis_alignment",
        "*",
        lambda: execute_career_thesis_alignment(
            Path(refs["allocation_plan"]).parent,
            target_company=run.target_company,
            target_role=run.target_role,
            c0_evidence_items=plan.get("assignments", []),
            job_description_text=run.jd_text,
            mandate_route=plan.get("mandate_route"),
        ),
    )
    if ok:
        sink.add(track, "career_thesis_alignment", "*", PASS)


SLICE_STAGE = "lane_slice_rows"


def check_lane_slice(
    sink: RowSink,
    track: str,
    lane: str,
    rows: list[Mapping[str, Any]],
    *,
    budget: int | None,
    pool_slots: int | None,
) -> None:
    """The rows a lane's slice hands the writer: as many as its budget (and its pool's slots), each once, all its own.

    The slice is what the lane's prompt and X2 are built from, so an extra, repeated or foreign row
    reaches the writer even when the allocation itself is sound.
    """
    failures: list[tuple[str, str]] = []
    count = len(rows)
    if budget is not None and count != budget:
        failures.append((f"slice_row_count:allocated={count}:budget={budget}", f"{count} rows sliced for a budget of {budget}"))
    if pool_slots is not None and count != pool_slots:
        failures.append(
            (f"slice_pool_slots:allocated={count}:pool={pool_slots}", f"{count} rows sliced for {pool_slots} pool slots")
        )
    units = [str(row.get("claim_unit_id") or "") for row in rows]
    repeated = sorted({unit for unit in units if unit and units.count(unit) > 1})
    if repeated:
        failures.append((f"slice_repeated_rows:{len(repeated)}", f"rows sliced more than once: {', '.join(repeated[:6])}"))
    foreign = sorted(
        {str(row.get("section_id")) for row in rows if str(row.get("section_id") or "") not in ("", lane)}
    )
    if foreign:
        failures.append((f"slice_foreign_rows:{','.join(foreign)}", f"rows of other sections in the {lane} slice: {', '.join(foreign)}"))
    detail = {"allocated": count, "budget": budget, "pool_slots": pool_slots}
    if not failures:
        sink.add(track, SLICE_STAGE, lane, PASS, detail=detail)
        return
    for gate_id, reason in failures:
        sink.add(track, SLICE_STAGE, lane, FAIL, gate_ids=(gate_id,), reasons=(reason,), detail=detail)


def run_lane_proof_stages(
    sink: RowSink, track: str, run: SavedRun, repo_root: Path, bundle: AllocationBundle | None = None
) -> dict[str, dict[str, Any]]:
    """Each generated lane's proof stage against the bound bundle; returns the sliced plans."""
    from apps_rg.runtime.c0.section_proof_loader import load_section_proof_for_lane
    from apps_rg.runtime.internal.generated_lane_contract import GENERATED_LANES

    args = SimpleNamespace(
        jd_text=run.jd_text,
        briefing=run.briefing_text,
        target_company=run.target_company,
        target_title=run.target_role,
        target_role=run.target_role,
        base_resume_ref="",
    )
    receipt = (bundle.allocation_plan.get("budget_receipt") or {}) if bundle is not None else {}
    budgets = receipt.get("required_assignment_count_by_section") if isinstance(receipt, Mapping) else None
    budgets = budgets if isinstance(budgets, Mapping) else {}
    sliced: dict[str, dict[str, Any]] = {}
    for lane in GENERATED_LANES:
        ok, result = sink.run(
            track,
            "lane_proof_slice_authority",
            lane,
            lambda lane=lane: load_section_proof_for_lane(section_id=lane, args=args, repo_root=repo_root),
        )
        if not ok:
            continue
        pool = result[0]
        plan = dict(pool.selected_fact_plan or {})
        sliced[lane] = plan
        rows = [row for row in plan.get("allocation_assignments") or [] if isinstance(row, Mapping)]
        sink.add(
            track,
            "lane_proof_slice_authority",
            lane,
            PASS,
            detail={"allocation_assignments": len(rows)},
        )
        budget = budgets.get(lane)
        check_lane_slice(
            sink,
            track,
            lane,
            rows,
            budget=int(budget) if isinstance(budget, int) else None,
            pool_slots=len(pool.bullet_rows or []) if lane.endswith("_bullets") else None,
        )
    return sliced


# --------------------------------------------------------------------------- plan-level X2
def check_allocation_coverage(sink: RowSink, track: str, bundle: AllocationBundle) -> None:
    from apps_rg.runtime.c0.allocation.contracts_and_validation import validate_resume_graph_allocation_plan
    from apps_rg.runtime.internal.generated_lane_contract import GENERATED_LANES

    failures = validate_resume_graph_allocation_plan(bundle.allocation_plan)
    sink.add(
        track,
        "allocation_coverage",
        "*",
        FAIL if failures else PASS,
        gate_ids=("allocation_plan_validation",) if failures else (),
        reasons=failures[:8],
    )
    contracts = bundle.section_final_evidence_contracts
    for lane in GENERATED_LANES:
        contract = contracts.get(lane)
        if not isinstance(contract, Mapping):
            sink.add(
                track,
                "allocation_coverage",
                lane,
                FAIL,
                gate_ids=("section_final_evidence_contract_missing",),
                reasons=(f"no final evidence contract for {lane}",),
            )
        elif contract.get("pass") is not True:
            sink.add(
                track,
                "allocation_coverage",
                lane,
                FAIL,
                gate_ids=("section_final_evidence_contract_pass",),
                reasons=(
                    f"{lane}: contract does not pass (assignments={contract.get('assignment_count')}, "
                    f"traversal_pass={contract.get('traversal_conservation_pass')})",
                ),
            )


def planned_competencies(assignments: list[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """The competencies section the allocation plans, before any wording.

    The production assembler builds it: one category per allocated bundle with its taxonomy label,
    one graph-bound term per allocated unit. Each term carries the unit's skill wording as a
    stand-in for the writer's phrase, so only structure is meaningful here.
    """
    from apps_rg.runtime.reasoning.competencies_graph_pool import assemble_allocated_only_competencies
    from apps_rg.runtime.sections.competency_term_slots import competency_unit_skill_wording

    rows = [dict(row) for row in assignments if isinstance(row, Mapping)]
    placeholder = {
        "competencies": [
            {
                "terms": [
                    {
                        "term": competency_unit_skill_wording(row) or str(row.get("skill_label") or row.get("skill_id") or ""),
                        "allocation_claim_unit_id": str(row.get("claim_unit_id") or ""),
                    }
                    for row in rows
                ]
            }
        ]
    }
    assembled = assemble_allocated_only_competencies([], placeholder, rows)
    return [dict(cat) for cat in assembled.get("competencies") or []]


def check_planned_competencies(
    sink: RowSink,
    track: str,
    assignments: list[Mapping[str, Any]],
    *,
    seniority_dropped: list[str] | None = None,
) -> None:
    from apps_rg.runtime.sections.competencies_rigor import (
        allocated_competency_term_counts,
        check_competencies_category_count,
        check_competencies_min_items_per_category,
    )
    from apps_rg.runtime.validators.competencies_quality_x2 import (
        check_competencies_capability_family_coverage,
        check_competencies_generic_category_has_graph_terms,
    )

    planned = planned_competencies(assignments)
    layout = {
        str(cat.get("competency_bundle_id") or ""): f"{cat.get('category_label')} ({len(cat.get('terms') or [])})"
        for cat in planned
    }
    failures: list[tuple[str, str]] = []
    ok, reason = check_competencies_category_count(planned)
    if not ok:
        failures.append(("x2_competencies_min_category_count", str(reason)))
    ok, reason = check_competencies_min_items_per_category(
        planned, allocated_term_counts=allocated_competency_term_counts(assignments)
    )
    if not ok:
        failures.append(("x2_competencies_min_items_per_category", str(reason)))
    generic = check_competencies_generic_category_has_graph_terms(planned)
    if not generic.passed:
        failures.append((generic.gate_id, str(generic.failure_reason)))
    reasons = [reason for _, reason in failures]
    if failures and seniority_dropped:
        reasons.append(
            "the executive seniority layout dropped these planned Skills slots: " + ", ".join(seniority_dropped)
        )
    sink.add(
        track,
        "plan_x2_competencies_layout",
        "competencies",
        FAIL if failures else PASS,
        gate_ids=[gate for gate, _ in failures],
        reasons=reasons,
        detail={"planned_layout": layout, "seniority_layout_dropped_slot_ids": list(seniority_dropped or [])},
    )
    families = check_competencies_capability_family_coverage(planned, min_families=5)
    if not families.passed:
        # The lane runs this gate in WARN mode (always passes), so the plan check mirrors it as INFO.
        sink.add(
            track,
            "plan_x2_competencies_layout",
            "competencies",
            INFO,
            gate_ids=(families.gate_id,),
            reasons=(f"WARN-mode gate in the lane: {families.failure_reason}",),
        )


def check_planned_held_figures(sink: RowSink, track: str, section: str, assignments: list[Mapping[str, Any]]) -> None:
    """IBM rows may not ask the writer to state a held figure the IBM X2 hold gate forbids.

    The allocator filters candidate metrics with the scanner this gate calls
    (``metric_lexical_primitives.planned_ibm_held_figures``) and derives the slot id as below
    (``ibm_held_figure_slot_id``). The slot id is derived inline because the readiness gate replays
    the base commit with this package copied onto it, so the package imports only names the base has.
    """
    from apps_rg.runtime.validators.ibm_x2.gate_evals import _eval_hold_metrics

    gate_id = IBM_HOLD_GATE_BY_SECTION[section]
    hits: list[str] = []
    for row in assignments:
        if not isinstance(row, Mapping):
            continue
        text = str(row.get("metric_text") or "").strip()
        if not text:
            continue
        unit = str(row.get("claim_unit_id") or "")
        # The bullets gate exempts by bullet id; the narrative gate exempts none.
        bullet_id = unit.split(":", 1)[-1] if section == "ibm_bullets" else ""
        found, _ = _eval_hold_metrics([{"bullet_id": bullet_id, "bullet_text": text}])
        hits.extend(f"{unit}: {figure}" for figure in found)
    sink.add(
        track,
        "plan_x2_held_figures",
        section,
        FAIL if hits else PASS,
        gate_ids=(gate_id,) if hits else (),
        reasons=hits,
    )


def run_plan_checks(
    sink: RowSink,
    track: str,
    bundle: AllocationBundle,
    sliced: Mapping[str, Mapping[str, Any]],
) -> None:
    check_allocation_coverage(sink, track, bundle)
    competencies = sliced.get("competencies")
    if competencies is None:
        sink.add(
            track,
            "plan_x2_competencies_layout",
            "competencies",
            NOT_REPLAYED,
            reasons=("the competencies proof stage failed, so there is no sliced plan to lay out",),
        )
    else:
        sink.run(
            track,
            "plan_x2_competencies_layout",
            "competencies",
            lambda: check_planned_competencies(
                sink,
                track,
                list(competencies.get("allocation_assignments") or []),
                seniority_dropped=list(
                    (bundle.allocation_plan.get("budget_receipt") or {}).get("seniority_layout_dropped_slot_ids") or []
                ),
            ),
        )
    for section in IBM_HOLD_GATE_BY_SECTION:
        rows = [
            row
            for row in bundle.allocation_plan.get("assignments") or []
            if isinstance(row, Mapping) and row.get("section_id") == section
        ]
        sink.run(track, "plan_x2_held_figures", section, lambda section=section, rows=rows: check_planned_held_figures(sink, track, section, rows))


def run_bundle_downstream(
    sink: RowSink, track: str, run: SavedRun, bundle: AllocationBundle, repo_root: Path, scratch: Path
) -> None:
    with bundle_bound(bundle, scratch) as refs:
        run_career_thesis(sink, track, run, bundle, refs)
        sliced = run_lane_proof_stages(sink, track, run, repo_root, bundle)
    run_plan_checks(sink, track, bundle, sliced)


__all__ = [
    "AllocationBundle",
    "SLICE_STAGE",
    "changed_sections",
    "check_lane_slice",
    "planned_competencies",
    "rederive_recorded_bundle",
    "resolve_bundle",
    "run_bundle_downstream",
    "strip_derived_narratives",
]
