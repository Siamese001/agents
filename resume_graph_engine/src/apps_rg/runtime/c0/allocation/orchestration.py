"""Top-level whole-resume C0.3 graph allocation orchestrator.

There is no section-only allocation: a lane drafts only against the whole-resume allocation a
full run froze (``resume_graph_proof_pool.bind_proof_pool_to_resume_graph_allocation``).
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any, Mapping, Sequence

from apps_rg.runtime.c0.brief_source_facts import brief_source_facts_digest, coerce_brief_source_facts

from apps_rg.runtime.c0.allocation.bullet_result_preference import (
    BULLET_RESULT_PREFERENCE_KEY,
    prefer_bullets_with_results,
)
from apps_rg.runtime.c0.allocation.contracts_and_validation import (
    finalize_resume_graph_allocation_plan,
    ALL_CLAIM_BEARING_SECTIONS,
    LEGACY_CLAIM_BEARING_SECTIONS,
    NARRATIVE_DERIVATION_POLICY,
    ResumeGraphAllocationError,
    build_resume_graph_usage_ledger,
)
from apps_rg.runtime.c0.allocation.jd_relevance import annotate_jd_relevance
from apps_rg.runtime.c0.allocation.jd_requirement_coverage import record_requirement_coverage_picks
from apps_rg.runtime.c0.allocation.headline_role_need_coverage import (
    HEADLINE_ROLE_NEED_COVERAGE_KEY,
    HEADLINE_SECTION_ID,
    cover_headline_role_need,
)
from apps_rg.runtime.c0.allocation.role_scope_coverage import (
    ROLE_SCOPE_COVERAGE_KEY,
    cover_role_scope_requirements,
)
from apps_rg.runtime.c0.allocation.section_role_needs import SECTION_ROLE_NEEDS_KEY, add_narrative_role_needs, build_section_role_needs
from apps_rg.runtime.c0.allocation.slot_candidates import (
    _bind_assignment_embedding_scores,
    _bind_embedding_candidates,
    _default_slot_specs,
    _raw_candidate_sets_from_section_plans,
    rank_candidate_pools,
)
from apps_rg.runtime.c0.allocation.solver import (
    _append_derived_narrative_assignments,
    allocate_candidate_sets,
    build_section_final_evidence_contracts,
)


def build_whole_resume_graph_allocation(
    *,
    repo_root: Path,
    target_role: str = "",
    jd_text: str = "",
    briefing_text: str = "",
    section_order: Sequence[str] | None = None,
    embedding_skill_scores_by_section: Mapping[str, Mapping[str, float]] | None = None,
    brief_source_facts: Sequence[Any] = (),
) -> dict[str, Any]:
    """Traverse all claim-bearing lanes, allocate once, and freeze section slices.

    ``brief_source_facts``: the research brief's numbered source facts (word for word from cited
    pages), which add asks ranked below the posting's (``apps_rg.runtime.c0.brief_source_facts``)."""
    if briefing_text and ("\n" not in briefing_text) and len(briefing_text) < 500:
        try:
            _bp = Path(briefing_text)
            if _bp.is_file():
                briefing_text = _bp.read_text(encoding="utf-8")
        except (OSError, ValueError):
            pass
    if jd_text and ("\n" not in jd_text) and len(jd_text) < 500:
        try:
            _jp = Path(jd_text)
            if _jp.is_file():
                jd_text = _jp.read_text(encoding="utf-8")
        except (OSError, ValueError):
            pass

    from apps_rg.runtime.c0.c03_resume_graph_contracts import ResumeGraphSelectionPolicyV2, finalize_canonical_section_plan
    from apps_rg.runtime.c0.mandate_routing_engine import resolve_mandate_route
    from apps_rg.runtime.sections.graph_role_episode_selector import (
        build_selected_graph_evidence_plan_for_section,
    )

    mandate_route = resolve_mandate_route(
        target_role=target_role,
        jd_text=jd_text,
        briefing_text=briefing_text,
    )
    mandate_route_dict = mandate_route.as_dict()

    requested = list(section_order or ALL_CLAIM_BEARING_SECTIONS)
    requested_set = set(requested)
    if requested_set not in (set(ALL_CLAIM_BEARING_SECTIONS), set(LEGACY_CLAIM_BEARING_SECTIONS)):
        raise ValueError("whole-resume allocation requires all canonical claim-bearing sections")
    section_plans: dict[str, dict[str, Any]] = {}
    for section_id in requested:
        plan, _ordered, _allowed = build_selected_graph_evidence_plan_for_section(
            repo_root=repo_root,
            section_id=section_id,
            target_role=target_role,
            jd_text=jd_text,
            briefing_text=briefing_text,
            brief_source_facts=brief_source_facts,
        )
        section_plans[section_id] = plan
    graph_digests = {
        str((plan.get("source_authority_contract") or {}).get("graph_digest") or "")
        for plan in section_plans.values()
    }
    graph_versions = {
        str((plan.get("source_authority_contract") or {}).get("graph_version") or "")
        for plan in section_plans.values()
    }
    if len(graph_digests) != 1 or "" in graph_digests:
        raise ResumeGraphAllocationError(
            "section graph source digests disagree",
            receipt={
                "schema_version": "resume_graph_allocation_failure_v1",
                "unsatisfied_constraints": ["graph_source_digest_parity"],
                "observed_graph_digests": sorted(graph_digests),
            },
        )
    if len(graph_versions) != 1:
        raise ResumeGraphAllocationError(
            "section graph versions disagree",
            receipt={
                "schema_version": "resume_graph_allocation_failure_v1",
                "unsatisfied_constraints": ["graph_version_parity"],
                "observed_graph_versions": sorted(graph_versions),
            },
        )
    graph_digest = next(iter(graph_digests))
    graph_version = next(iter(graph_versions))
    slot_specs = _default_slot_specs(section_plans, mandate_route=mandate_route_dict)
    section_budgets: dict[str, dict[str, int]] = {}
    for slot in slot_specs:
        section_id = str(slot["section_id"])
        section_budgets.setdefault(section_id, {"min_assignments": 0, "max_assignments": 0})
        # An optional slot may be dropped by its fill rule, so it raises only the maximum.
        section_budgets[section_id]["min_assignments"] += 0 if slot.get("optional") else 1
        section_budgets[section_id]["max_assignments"] += 1
    policy = ResumeGraphSelectionPolicyV2(
        graph_snapshot_digest=graph_digest,
        graph_version=graph_version,
        section_budgets=section_budgets,
    )
    # JD relevance is attached to the unranked pools, so the pool ranking and trimming below (and
    # the solver) see it: retrieval relevance on every row, requirement coverage on the competencies
    # and executive-summary rows.
    raw_candidates = _raw_candidate_sets_from_section_plans(
        section_plans, slot_specs, mandate_route=mandate_route_dict
    )
    annotated_candidates, quad_retrieval_receipt, jd_requirement_coverage = annotate_jd_relevance(
        candidate_sets=raw_candidates,
        slot_specs=slot_specs,
        repo_root=repo_root,
        target_role=target_role,
        jd_text=jd_text,
        run_live_retrieval=embedding_skill_scores_by_section is None,
    )
    candidates = rank_candidate_pools(annotated_candidates, slot_specs)

    if embedding_skill_scores_by_section is not None:
        candidates = _bind_embedding_candidates(
            candidates,
            slot_specs,
            embedding_skill_scores_by_section,
        )
    solved_from: dict[str, Any] = {}

    def _solve(
        specs: Sequence[Mapping[str, Any]],
        pools: Mapping[str, Sequence[Mapping[str, Any]]] | None = None,
    ) -> dict[str, Any]:
        solved = allocate_candidate_sets(
            candidate_sets={**candidates, **pools} if pools else candidates,
            slot_specs=specs,
            graph_digest=graph_digest,
            policy_digest=policy.policy_digest,
            representation_policy={
                "canonical_role_representation": "bullets",
                "narratives_are_derived_alternatives": True,
                "narrative_derivation_map": dict(sorted(NARRATIVE_DERIVATION_POLICY.items())),
                "alternative_assignments_count_toward_global_uniqueness": False,
            },
            section_plan_digests={
                section_id: str(section_plan.get("plan_digest") or "")
                for section_id, section_plan in section_plans.items()
            },
            max_fact_reuse=policy.max_fact_reuse,
            max_source_family_share=policy.max_source_family_share,
        )
        solved_from.update(specs=specs, pools=dict(pools or {}))
        return solved

    plan = _solve(slot_specs)
    # A JD line that asks for leading people gets a role bullet where a verified fact shows it.
    plan, role_scope_coverage = cover_role_scope_requirements(
        plan,
        candidate_sets=candidates,
        slot_specs=slot_specs,
        section_plans=section_plans,
        coverage_receipt=jd_requirement_coverage,
        solve=_solve,
        # Externally bound embedding scores are attached to the ranked pools only.
        unranked_candidate_sets=annotated_candidates if embedding_skill_scores_by_section is None else None,
    )

    def _headline_needs(rows: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
        try:
            record = build_section_role_needs(rows, jd_text=jd_text, brief_source_facts=brief_source_facts)
        except ResumeGraphAllocationError:
            return []  # the work answers no ask of the posting
        return list(record["sections"].get(HEADLINE_SECTION_ID) or ())

    # The headline is graded on the asks its work answers, so one of its proofs answers one where it can.
    before_headline, before_plan = dict(solved_from), plan
    plan, headline_role_need_coverage = cover_headline_role_need(
        plan,
        candidate_sets=candidates,
        slot_specs=solved_from["specs"],
        pools=solved_from["pools"],
        solve=_solve,
        headline_needs=_headline_needs,
    )
    if plan is before_plan:
        solved_from.update(before_headline)  # a trial it did not keep is not what this plan was solved from
    # A bullet slot prefers work that states a result: the density check refuses a bullet without one.
    # The passes above keep their last solution, so ``solved_from`` holds what this plan was solved from.
    plan, bullet_result_preference = prefer_bullets_with_results(
        plan,
        candidate_sets=candidates,
        slot_specs=solved_from["specs"],
        pools=solved_from["pools"],
        solve=_solve,
        role_needs=lambda rows: build_section_role_needs(rows, jd_text=jd_text, brief_source_facts=brief_source_facts),
    )
    plan[ROLE_SCOPE_COVERAGE_KEY] = role_scope_coverage
    plan[HEADLINE_ROLE_NEED_COVERAGE_KEY] = headline_role_need_coverage
    plan[BULLET_RESULT_PREFERENCE_KEY] = bullet_result_preference
    plan["selection_policy"] = policy.to_dict()
    plan["mandate_route"] = mandate_route_dict
    plan["quad_retrieval_receipt"] = quad_retrieval_receipt
    plan["credential_elevation_ids"] = list(mandate_route.credential_elevation_ids)
    plan["two_page_slot_budget"] = dict(mandate_route.slot_budget_profile)
    try:
        from apps_rg.fact_inventory.augmented_skills_graph import load_augmented_skills_graph
        from apps_rg.fact_inventory.track_weighted_graph_expansion import build_track_weighted_expansion

        _graph = load_augmented_skills_graph(repo_root=repo_root)
        _exp = build_track_weighted_expansion(
            graph=_graph,
            role_family_key=mandate_route.canonical_projection_role,
            jd_text=jd_text or target_role,
            enforce_hybrid_contract=False,
            bind_c03=False,
            repo_root=repo_root,
        )
        plan["track_expansion_summary"] = {
            "role_family_key": _exp.get("role_family_key"),
            "track_weights": _exp.get("track_weights"),
            "tracks_with_facts": _exp.get("tracks_with_facts"),
            "selected_skill_count": len(_exp.get("selected_skills") or ()),
            "graph_hop_edge_types_used": _exp.get("graph_hop_edge_types_used"),
        }
    except (OSError, ValueError, KeyError, FileNotFoundError):
        plan["track_expansion_summary"] = {
            "role_family_key": mandate_route.canonical_projection_role,
            "track_weights": dict(mandate_route.track_weights),
        }
    unify_alloc = {str(r["claim_unit_id"]).split(":", 1)[-1]: str(r["root_id"]) for r in plan.get("assignments") or [] if str(r.get("section_id") or "") == "unify_bullets" and ":" in str(r.get("claim_unit_id") or "")}
    if unify_alloc and section_plans.get("unify_bullets", {}).get("unify_bullet_slot_bundle_map_resolved") != unify_alloc:
        u_plan = {k: v for k, v in section_plans["unify_bullets"].items() if k not in ("plan_id", "plan_digest")}
        section_plans["unify_bullets"] = finalize_canonical_section_plan({**u_plan, "unify_bullet_slot_bundle_map_resolved": dict(unify_alloc)})
        plan["section_plan_digests"]["unify_bullets"] = str(section_plans["unify_bullets"].get("plan_digest") or "")
    ibm_alloc = {str(r["claim_unit_id"]).split(":", 1)[-1]: str(r["root_id"]) for r in plan.get("assignments") or [] if str(r.get("section_id") or "") == "ibm_bullets" and ":" in str(r.get("claim_unit_id") or "")}
    if ibm_alloc and section_plans.get("ibm_bullets", {}).get("ibm_bullet_slot_bundle_map_resolved") != ibm_alloc:
        i_plan = {k: v for k, v in section_plans["ibm_bullets"].items() if k not in ("plan_id", "plan_digest")}
        section_plans["ibm_bullets"] = finalize_canonical_section_plan({**i_plan, "ibm_bullet_slot_bundle_map_resolved": dict(ibm_alloc)})
        plan["section_plan_digests"]["ibm_bullets"] = str(section_plans["ibm_bullets"].get("plan_digest") or "")
    plan["targeting_provenance"] = {
        "target_role": str(target_role or "").strip(),
        "jd_sha256": hashlib.sha256(str(jd_text or "").encode("utf-8")).hexdigest() if jd_text else "",
        "briefing_sha256": hashlib.sha256(str(briefing_text or "").encode("utf-8")).hexdigest() if briefing_text else "",
        "brief_source_facts_digest": brief_source_facts_digest(coerce_brief_source_facts(brief_source_facts)),
    }
    # The role needs each judged section must show, fixed here so the digest below seals them.
    plan[SECTION_ROLE_NEEDS_KEY] = build_section_role_needs(
        plan.get("assignments") or [], jd_text=jd_text, brief_source_facts=brief_source_facts
    )
    from apps_rg.runtime.c0.allocation.plan_input_provenance import build_plan_input_provenance

    plan["plan_input_provenance"] = build_plan_input_provenance(Path(repo_root))
    plan["section_traversal_receipts"] = {
        section_id: {
            "plan_digest": str(section_plan.get("plan_digest") or ""),
            "events_digest": str(
                (section_plan.get("graph_traversal_receipt") or {}).get("events_digest")
                or ""
            ),
            "candidate_conservation_pass": bool(
                (section_plan.get("graph_candidate_receipt") or {}).get(
                    "candidate_conservation_pass"
                )
            ),
            "traversal_pass": bool(
                (section_plan.get("graph_traversal_receipt") or {}).get("pass")
            ),
        }
        for section_id, section_plan in sorted(section_plans.items())
    }
    plan = _append_derived_narrative_assignments(plan, section_plans=section_plans)
    # After the job intros have their rows: the receipt names every section that covers a line.
    plan["jd_requirement_coverage"] = record_requirement_coverage_picks(
        jd_requirement_coverage, plan.get("assignments") or []
    )
    plan[SECTION_ROLE_NEEDS_KEY] = add_narrative_role_needs(
        plan[SECTION_ROLE_NEEDS_KEY], plan["assignments"], jd_text=jd_text, brief_source_facts=brief_source_facts
    )
    plan = finalize_resume_graph_allocation_plan(plan)
    if embedding_skill_scores_by_section is not None:
        plan = _bind_assignment_embedding_scores(
            plan,
            embedding_skill_scores_by_section,
        )
    ledger = build_resume_graph_usage_ledger(plan)
    contracts = build_section_final_evidence_contracts(
        allocation_plan=plan,
        section_plans=section_plans,
    )
    return {
        "allocation_plan": plan,
        "usage_ledger": ledger,
        "section_final_evidence_contracts": contracts,
        "section_plans": section_plans,
    }


def write_whole_resume_graph_allocation_bundle(
    bundle: Mapping[str, Any],
    *,
    output_dir: Path,
) -> dict[str, str]:
    """Persist current-run artifacts only; no canonical graph or SQLite mutation."""
    output_dir.mkdir(parents=True, exist_ok=True)
    refs: dict[str, str] = {}
    artifacts = {
        "allocation_plan": "resume_graph_allocation_plan.json",
        "usage_ledger": "resume_graph_usage_ledger.json",
        "section_final_evidence_contracts": "section_final_graph_evidence_contracts.json",
        "section_plans": "c03_section_graph_plans.json",
    }
    for key, filename in artifacts.items():
        path = output_dir / filename
        path.write_text(
            json.dumps(bundle.get(key), ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        refs[key] = str(path)
    return refs
