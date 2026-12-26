"""Slot spec derivation, candidate set generation, and embedding candidate binding."""

from __future__ import annotations

from typing import Any, Mapping, Sequence

from apps_rg.runtime.c0.allocator_employer_weights import allocator_employer_weights
from apps_rg.runtime.c0.c0_fact_anchor import approved_claim_states_figures
from apps_rg.runtime.c0.summary_leadership_claim import choose_summary_leadership_claim, money_metric_texts
from apps_rg.runtime.sections.unify_graph_role_episode_registry import load_unify_bullet_slot_contract
from apps_rg.runtime.contracts.metric_lexical_primitives import planned_ibm_held_figures
from apps_rg.runtime.contracts.prompt_validator_vocab_ssot import (
    HEADLINE_SEGMENT_COUNT,
    EXEC_SUMMARY_INTERNAL_PLUMBING_ROOTS,
    executive_summary_text_states_result,
    filter_executive_summary_credential_elevation_ids,
)
from apps_rg.runtime.c0.allocation.candidate_normalization import _candidate_sort_key
from apps_rg.runtime.c0.jd_requirement_ids import PARTNER_ONLY_REQUIREMENT_IDS
from apps_rg.runtime.c0.mandate_routing_engine import (
    COSELL_HEAVY_ROOT_IDS,
    COSELL_OFF_MANDATE_PROFILES,
)
from apps_rg.runtime.c0.allocation.jd_requirement_coverage import (
    JD_REQUIREMENT_GAP_FILL_RULE,
    LEADERSHIP_FOURTH_CLAIM_RULE,
    credential_ids_named_by_row,
)
from apps_rg.runtime.c0.allocation.contracts_and_validation import (
    ALL_CLAIM_BEARING_SECTIONS,
    CANONICAL_BULLET_CLAIM_UNITS,
    CANONICAL_VISIBLE_SECTIONS,
    EMPLOYER_LANE_BY_SECTION,
    ResumeGraphAllocationError,
    _slot_from_row,
    _strings,
    extract_exact_metric_value_unit,
    finalize_resume_graph_allocation_plan,
    normalize_metric_signature,
    stable_digest,
    stable_edge_id,
)


def _authority_rows_by_root(
    section_plan: Mapping[str, Any],
) -> dict[str, dict[str, list[dict[str, Any]]]]:
    grouped: dict[str, dict[str, list[dict[str, Any]]]] = {}
    for raw in section_plan.get("graph_candidate_decision_ledger") or []:
        if not isinstance(raw, Mapping):
            continue
        row = dict(raw)
        root_id = str(row.get("root_id") or row.get("candidate_id") or "").strip()
        if not root_id:
            continue
        candidate_type = str(row.get("candidate_type") or "")
        bucket = grouped.setdefault(
            root_id,
            {"root": [], "leaf_skill": [], "source_fact": [], "metric_outcome": []},
        )
        bucket_key = "root" if candidate_type == "role_episode_root" else candidate_type
        if bucket_key in bucket:
            bucket[bucket_key].append(row)
    for bucket in grouped.values():
        for rows in bucket.values():
            rows.sort(key=lambda row: str(row.get("candidate_path_id") or ""))
    return grouped


# The early-career track ladder by selector profile lives in
# apps_rg/config/allocator_employer_weights.json (track1_candidates_by_profile, ADV4-4).

# A mandate whose single strongest career track carries at least this share of the route's
# track weight is single-track-dominant: its executive-summary claim slots anchor on mandate
# alignment before quantified-metric availability (multi-track mandates keep metric-first order).
EXEC_SUMMARY_DOMINANT_TRACK_MIN_WEIGHT = 0.5


def _mandate_is_single_track_dominant(route: Mapping[str, Any]) -> bool:
    weights = [
        float(v)
        for v in dict(route.get("track_weights") or {}).values()
        if isinstance(v, (int, float)) and not isinstance(v, bool)
    ]
    total = sum(w for w in weights if w > 0.0)
    return bool(total > 0.0 and max(weights) / total >= EXEC_SUMMARY_DOMINANT_TRACK_MIN_WEIGHT)


def _executive_summary_slot_specs(
    exec_plan: Mapping[str, Any],
    *,
    mandate_route: Mapping[str, Any] | None = None,
) -> list[dict[str, Any]]:
    route = (
        dict(mandate_route)
        if isinstance(mandate_route, Mapping)
        else dict(exec_plan.get("mandate_route") or {})
    )
    exec_profile = str(route.get("selector_profile") or exec_plan.get("target_role_profile") or "").strip()
    exec_grouped_all = _authority_rows_by_root(exec_plan)
    has_non_plumbing_exec = any(
        rid not in EXEC_SUMMARY_INTERNAL_PLUMBING_ROOTS
        and any(r.get("authority_pass") is True for r in bkt["root"])
        for rid, bkt in exec_grouped_all.items()
    )
    exec_grouped = (
        {rid: bkt for rid, bkt in exec_grouped_all.items() if rid not in EXEC_SUMMARY_INTERNAL_PLUMBING_ROOTS}
        if has_non_plumbing_exec
        else exec_grouped_all
    )
    def _exec_root_eligible(rid: str) -> bool:
        bkt = exec_grouped.get(rid)
        return bool(
            bkt
            and any(r.get("authority_pass") is True for r in bkt["root"])
            and any(s.get("authority_pass") is True for s in bkt["leaf_skill"])
            and any(f.get("authority_pass") is True for f in bkt["source_fact"])
        )

    def _summary_metrics(rid: str) -> dict[str, str]:
        """The approved metrics the summary may state for ``rid``: id -> text."""
        return {
            str(m.get("candidate_id") or ""): str(m.get("metric") or "")
            for m in exec_grouped[rid]["metric_outcome"]
            if m.get("authority_pass") is True
            and m.get("approved", True) is True
            and (not m.get("section_eligibility") or "executive_summary" in m["section_eligibility"])
        }

    def _leadership_metric_ids(rid: str) -> tuple[str, ...]:
        """The figures the leadership claim may state: money earned, or else any exact figure that is a result."""
        exact = {
            mid: text
            for mid, text in _summary_metrics(rid).items()
            if executive_summary_text_states_result(text) and all(extract_exact_metric_value_unit(text))
        }
        money = set(money_metric_texts(list(exact.values())))
        return tuple(sorted(mid for mid, text in exact.items() if not money or text in money))

    leadership = choose_summary_leadership_claim(
        {
            rid: (
                next(r for r in bkt["root"] if r.get("authority_pass") is True),
                list(_summary_metrics(rid).values()),
            )
            for rid, bkt in exec_grouped.items()
            if _exec_root_eligible(rid)
        }
    )
    leadership_root_id, leadership_index = "", 2
    # A leadership episode with no approved result stays out of every summary (operator decision of 12/22/2026).
    yielded_root_ids = leadership.yielded_root_ids
    exec_grouped = {rid: bkt for rid, bkt in exec_grouped.items() if rid not in yielded_root_ids}
    available_exec_lanes = {
        str(r.get("employer_lane") or "")
        for bucket in exec_grouped.values()
        for r in bucket["root"]
        if r.get("authority_pass") is True
        and any(s.get("authority_pass") is True for s in bucket["leaf_skill"])
        and any(f.get("authority_pass") is True for f in bucket["source_fact"])
    }

    def _exec_lane_has_metric(lane: str, without: str = "") -> bool:
        return any(
            rid != without
            and any(r.get("authority_pass") is True and str(r.get("employer_lane") or "") == lane for r in bkt["root"])
            and any(s.get("authority_pass") is True for s in bkt["leaf_skill"])
            and any(f.get("authority_pass") is True for f in bkt["source_fact"])
            and any(
                m.get("authority_pass") is True
                and m.get("approved", True) is True
                and all(extract_exact_metric_value_unit(str(m.get("metric") or "")))
                for m in bkt["metric_outcome"]
            )
            for rid, bkt in exec_grouped.items()
        )

    gap_fill_credential_ids = list(
        filter_executive_summary_credential_elevation_ids(
            route.get("credential_elevation_ids") or exec_plan.get("credential_elevation_ids") or ()
        )
    )
    slalom_eligible_roots = [
        rid
        for rid, bkt in exec_grouped.items()
        if any(r.get("authority_pass") is True and str(r.get("employer_lane") or "") == "slalom" for r in bkt["root"])
        and any(s.get("authority_pass") is True for s in bkt["leaf_skill"])
        and any(f.get("authority_pass") is True for f in bkt["source_fact"])
    ]
    if exec_profile == "ai_partnerships_gtm":
        claim1_lane = "slalom" if _exec_lane_has_metric("slalom") else next(
            (l for l in ("unify", "ey", "ibm", "insurtech", "early_career") if _exec_lane_has_metric(l, leadership.root_id)),
            next((l for l in ("slalom", "unify", "ey", "ibm", "insurtech", "early_career") if l in available_exec_lanes), "slalom"),
        )
        claim2_lane = (
            "unify"
            if (claim1_lane != "unify" and "unify" in available_exec_lanes)
            else ("slalom" if "slalom" in available_exec_lanes else next((l for l in ("ey", "ibm", "insurtech", "early_career") if l in available_exec_lanes), "slalom"))
        )
        claim3_lanes: tuple[str, ...] = ("ibm",) if "ibm" in available_exec_lanes else (
            tuple(l for l in ("ey", "unify", "ibm") if l in available_exec_lanes)
            or tuple(l for l in ("insurtech", "slalom", "early_career") if l in available_exec_lanes)
        )
        # The three claims tell the partner work, so the leadership claim is a fourth one. A credential the
        # posting elevates needs that place; the leadership claim then takes the second.
        leadership_root_id = leadership.root_id
        leadership_index = 2 if gap_fill_credential_ids else 4
    else:
        # Claim 1 tells other work than the leadership claim: a figure first, else any eligible episode.
        other_lanes = {
            str(r.get("employer_lane") or "")
            for rid, bkt in exec_grouped.items()
            if _exec_root_eligible(rid) and rid != leadership.root_id
            for r in bkt["root"]
        }
        lane_order = ("unify", "slalom", "ey", "ibm", "insurtech", "early_career")
        claim1_lane = next(
            (l for l in lane_order if _exec_lane_has_metric(l, leadership.root_id)),
            next((l for l in lane_order if l in other_lanes), ""),
        )
        if leadership.root_id and claim1_lane:
            leadership_root_id = leadership.root_id
            claim2_lane = ""
        else:
            claim1_lane = claim1_lane or next((l for l in lane_order if l in available_exec_lanes), "unify")
            claim2_lane = (
                "slalom"
                if claim1_lane != "slalom" and slalom_eligible_roots
                else (
                    "unify"
                    if "unify" in available_exec_lanes
                    else next((l for l in ("ey", "ibm", "insurtech", "slalom", "early_career") if l in available_exec_lanes), "unify")
                )
            )
        claim3_lanes = (
            tuple(l for l in ("unify", "ey", "ibm") if l in available_exec_lanes)
            or tuple(l for l in ("insurtech", "slalom", "early_career") if l in available_exec_lanes)
            or ("ibm",)
        )
    exec_claim_specs: list[tuple[str, tuple[str, ...]]] = [
        (claim1_lane, ()),
        (claim2_lane, ()),
        ("", claim3_lanes) if len(claim3_lanes) > 1 else (claim3_lanes[0], ()),
    ]
    if leadership_root_id:
        leadership_lane = next(str(r.get("employer_lane") or "") for r in exec_grouped[leadership_root_id]["root"] if r.get("authority_pass") is True)
        exec_claim_specs[leadership_index - 1 : leadership_index] = [(leadership_lane, ())]
    mandate_alignment_first = _mandate_is_single_track_dominant(route)
    exec_slots: list[dict[str, Any]] = []
    for index, (employer_lane, allowed_lanes) in enumerate(exec_claim_specs, start=1):
        has_metric = any(_exec_lane_has_metric(l, leadership_root_id) for l in ((employer_lane,) if employer_lane else allowed_lanes))
        exec_slot: dict[str, Any] = {
            "slot_id": f"executive_summary:claim:{index:02d}",
            "section_id": "executive_summary",
            "metric_required": (index == 1) and has_metric,
            "employer_lane": employer_lane,
        }
        if allowed_lanes:
            exec_slot["allowed_employer_lanes"] = allowed_lanes
            if leadership_root_id:
                exec_slot["leadership_root_id"] = leadership_root_id
                exec_slot["masked_figure_metric_ids"] = [
                    mid
                    for rid in exec_grouped
                    for mid, text in _summary_metrics(rid).items()
                    if not approved_claim_states_figures(rid, text)
                ]
        if leadership_root_id and index == leadership_index:
            exec_slot["bound_root_id"] = leadership_root_id
            # The claim's figure is what its sentence states: the writer sees only an allocated one.
            exec_slot["required_metric_ids"] = _leadership_metric_ids(leadership_root_id)
            exec_slot["metric_required"] = bool(exec_slot["required_metric_ids"])
            if index > 3:
                exec_slot["fill_rule"] = LEADERSHIP_FOURTH_CLAIM_RULE
        elif leadership_root_id or yielded_root_ids:
            exec_slot["excluded_root_ids"] = tuple(rid for rid in (leadership_root_id, *yielded_root_ids) if rid)
        exec_slot["yielded_root_ids"] = yielded_root_ids
        if mandate_alignment_first and not exec_slot["metric_required"]:
            exec_slot["mandate_alignment_first"] = True
        exec_slots.append(exec_slot)
    if len(exec_slots) > 3:
        return exec_slots
    # The fourth claim is optional and JD-driven, with no lane or root preset: the solver fills it
    # after the required claims, only with a row from a lane and root the summary does not use yet
    # that covers a requirement the other claims leave uncovered (a JD requirement line, or a
    # credential the mandate route elevates from the JD) and whose alignment is competitive with
    # theirs. The summary has at least four sentences and each states its own result, so when no such row
    # qualifies the slot takes a second approved figure of the leadership claim (one figure is allocated per
    # claim unit, and only an allocated figure may be written), where no other work is left without its own figure
    # by it. Without one it is dropped.
    exec_slots.append(
        {
            "slot_id": "executive_summary:claim:04",
            "section_id": "executive_summary",
            "metric_required": False,
            "employer_lane": "",
            "optional": True,
            "fill_rule": JD_REQUIREMENT_GAP_FILL_RULE,
            "excluded_root_ids": yielded_root_ids,
            "second_result_root_id": leadership_root_id,
            "gap_fill_credential_ids": gap_fill_credential_ids,
        }
    )
    return exec_slots


def _cosell_work_left_out(
    sec_plan: Mapping[str, Any],
    route: Mapping[str, Any],
    buckets: Mapping[str, Mapping[str, Sequence[Mapping[str, Any]]]],
    slot_count: int,
    *,
    only_roots: Sequence[str] | set[str] | None = None,
) -> bool:
    """True when a section leaves its co-sell work out: the posting does not ask for it and enough other work is left."""
    requirement_ids = set(sec_plan.get("canonical_jd_requirement_ids") or ())
    if requirement_ids & PARTNER_ONLY_REQUIREMENT_IDS:
        return False
    fde_only = bool(route.get("fde_context")) or "forward_deployed_execution" in requirement_ids
    if not fde_only and str(sec_plan.get("target_role_profile") or "") not in COSELL_OFF_MANDATE_PROFILES:
        return False
    other_work = sum(
        1
        for rid, bucket in buckets.items()
        if rid not in COSELL_HEAVY_ROOT_IDS
        and (only_roots is None or rid in only_roots)
        and all(any(r.get("authority_pass") is True for r in bucket[kind]) for kind in ("root", "leaf_skill", "source_fact"))
    )
    return other_work >= slot_count


def _default_slot_specs(
    section_plans: Mapping[str, Mapping[str, Any]],
    *,
    mandate_route: Mapping[str, Any] | None = None,
) -> list[dict[str, Any]]:
    from apps_rg.runtime.sections.competency_term_slots import competencies_term_slot_specs

    # One allocated slot per visible competency term, grouped by role-adaptive required bundle.
    # The route's role level sets the Skills seniority layout (the competencies plan's own route
    # stands in when the caller passes none).
    slots: list[dict[str, Any]] = competencies_term_slot_specs(
        section_plans.get("competencies"),
        mandate_route if isinstance(mandate_route, Mapping) else None,
    )
    exec_plan = section_plans.get("executive_summary") or {}
    route = (
        dict(mandate_route)
        if isinstance(mandate_route, Mapping)
        else dict(exec_plan.get("mandate_route") or {})
    )
    slot_budget_profile = dict(
        route.get("slot_budget_profile")
        or exec_plan.get("slot_budget_profile")
        or {}
    )
    unify_slot_roots = section_plans.get("unify_bullets", {}).get("unify_bullet_slot_bundle_map_resolved")
    if not isinstance(unify_slot_roots, Mapping) or set(unify_slot_roots) != set(CANONICAL_BULLET_CLAIM_UNITS["unify_bullets"]):
        raise ResumeGraphAllocationError(
            "unify_bullets: frozen source plan lacks the complete slot-to-role-episode contract",
            receipt={
                "schema_version": "resume_graph_allocation_failure_v1",
                "unsatisfied_constraints": ["unify_slot_role_episode_contract"],
                "observed_slot_ids": sorted(unify_slot_roots) if isinstance(unify_slot_roots, Mapping) else [],
            },
        )
    if any(not str(root_id).strip() for root_id in unify_slot_roots.values()):
        raise ResumeGraphAllocationError(
            "unify_bullets: slot-to-role-episode contract contains an empty root",
            receipt={"schema_version": "resume_graph_allocation_failure_v1", "unsatisfied_constraints": ["unify_slot_role_episode_contract"]},
        )
    exec_slots = _executive_summary_slot_specs(exec_plan, mandate_route=route)
    # A leadership episode the summary passed over states no result, and a bullet without one is refused. Its
    # role's narrative tells it (``c0_fact_anchor.select_disjoint_narrative_candidates``), not a bullet.
    told_by_summary = {str(slot["bound_root_id"]) for slot in exec_slots if slot.get("bound_root_id")}
    told_by_narrative = {rid for slot in exec_slots for rid in slot.get("yielded_root_ids") or ()}
    for section_id, all_claim_units in CANONICAL_BULLET_CLAIM_UNITS.items():
        if section_id not in section_plans or not all_claim_units:
            continue
        section_roots_map = _authority_rows_by_root(section_plans.get(section_id, {}))
        excluded_root_ids = tuple(sorted(told_by_narrative & set(section_roots_map)))
        authorized_root_count = sum(
            1
            for bucket in section_roots_map.values()
            if any(r.get("authority_pass") is True for r in bucket["root"])
            and any(r.get("authority_pass") is True for r in bucket["leaf_skill"])
            and any(r.get("authority_pass") is True for r in bucket["source_fact"])
        )
        if authorized_root_count == 0:
            continue
        requested_count = slot_budget_profile.get(section_id)
        if requested_count is None:
            requested_count = (
                2 if section_id in {"insurtech_bullets", "ey_bullets"}
                else (1 if section_id == "early_career_bullets" else len(all_claim_units))
            )
        active_count = max(0, min(int(requested_count), len(all_claim_units), authorized_root_count))
        if active_count == 0:
            continue
        if active_count > authorized_root_count - len(excluded_root_ids):
            excluded_root_ids = ()
        if section_id == "unify_bullets" and active_count < len(all_claim_units):
            # Keep numeric-outcome tail slots (Unify slot contract) prioritized alongside leading slots.
            tail_numeric = [
                cid for cid in load_unify_bullet_slot_contract().numeric_tail_slot_ids if cid in all_claim_units
            ]
            head_slots = [cid for cid in all_claim_units if cid not in tail_numeric][: max(0, active_count - len(tail_numeric))]
            claim_units = tuple(sorted(head_slots + tail_numeric[:active_count]))
        else:
            claim_units = all_claim_units[:active_count]
        metric_available = any(
            extract_exact_metric_value_unit(str(row.get("metric") or ""))[0]
            for bucket in section_roots_map.values()
            for row in bucket["metric_outcome"]
            if row.get("authority_pass") is True
        )
        numeric_unify_roots_count = (
            sum(
                1
                for bucket in section_roots_map.values()
                if any(
                    extract_exact_metric_value_unit(str(row.get("metric") or ""))[0]
                    for row in bucket["metric_outcome"]
                    if row.get("authority_pass") is True
                )
            )
            if section_id == "unify_bullets"
            else 0
        )
        for index, claim_unit in enumerate(claim_units):
            unify_req_root = str(unify_slot_roots.get(claim_unit) or "").strip() if section_id == "unify_bullets" else ""
            unify_slot_numeric_eligible = (
                section_id == "unify_bullets"
                and (
                    (
                        bool(unify_req_root)
                        and any(
                            extract_exact_metric_value_unit(str(row.get("metric") or ""))[0]
                            for row in section_roots_map.get(unify_req_root, {}).get("metric_outcome", [])
                            if row.get("authority_pass") is True
                        )
                    )
                    or (
                        claim_unit in load_unify_bullet_slot_contract().numeric_tail_slot_ids
                        and numeric_unify_roots_count >= 2
                    )
                )
            )
            slots.append(
                {
                    "slot_id": f"{section_id}:{claim_unit}",
                    "section_id": section_id,
                    "metric_required": (
                        metric_available
                        and (
                            (
                                index == 0
                                and section_id not in (
                                    "unify_bullets",
                                    "ibm_bullets",
                                    "slalom_bullets",
                                    "insurtech_bullets",
                                    "ey_bullets",
                                    "early_career_bullets",
                                )
                            )
                            or (section_id == "unify_bullets" and unify_slot_numeric_eligible)
                            or (section_id == "ibm_bullets" and index == len(claim_units) - 1)
                            or (section_id == "slalom_bullets" and index == min(2, len(claim_units) - 1))
                        )
                    ),
                    "metric_outcome_required": section_id == "unify_bullets",
                    "employer_lane": EMPLOYER_LANE_BY_SECTION[section_id],
                    **({"excluded_root_ids": excluded_root_ids} if excluded_root_ids else {}),
                }
            )
    # The summary states the leadership episode's number, so the Unify bullets have one numbered episode less. A slot
    # outside the numeric tail gives up its number when there are more such slots than episodes left.
    unify_plan = section_plans.get("unify_bullets", {})
    unify_buckets = _authority_rows_by_root(unify_plan)
    unify_slot_count = sum(1 for slot in slots if slot["section_id"] == "unify_bullets")
    cosell_left_out = _cosell_work_left_out(unify_plan, route, unify_buckets, unify_slot_count)
    numbered_left = sum(
        1
        for root_id, bucket in unify_buckets.items()
        if root_id not in told_by_summary
        and not (cosell_left_out and root_id in COSELL_HEAVY_ROOT_IDS)
        and any(r.get("authority_pass") is True and str(r.get("employer_lane") or "") == EMPLOYER_LANE_BY_SECTION["unify_bullets"] for r in bucket["root"])
        and any(m.get("authority_pass") is True and extract_exact_metric_value_unit(str(m.get("metric") or ""))[0] for m in bucket["metric_outcome"])
    )
    numbered_slots = [slot for slot in slots if slot["section_id"] == "unify_bullets" and slot["metric_required"]]
    tail_slot_ids = {f"unify_bullets:{unit}" for unit in load_unify_bullet_slot_contract().numeric_tail_slot_ids}
    if told_by_summary and len(numbered_slots) > numbered_left:
        spare = [slot for slot in reversed(numbered_slots) if slot["slot_id"] not in tail_slot_ids]
        for slot in spare[: len(numbered_slots) - numbered_left]:
            slot["metric_required"] = False
    slots.extend(exec_slots)
    exec_profile = str(route.get("selector_profile") or exec_plan.get("target_role_profile") or "").strip()
    preferred_t1 = allocator_employer_weights().track1_candidates_for_profile(exec_profile)
    track_weights = dict(route.get("track_weights") or {})
    actuarial_weight = float(track_weights.get("track_actuarial_risk_derivatives") or 0.0)
    headline_grouped = _authority_rows_by_root(section_plans.get("headline") or {})
    available_headline_t1 = tuple(
        lane
        for lane in preferred_t1
        if any(
            str(r.get("employer_lane") or "") == lane and r.get("authority_pass") is True
            for bucket in headline_grouped.values()
            for r in bucket["root"]
            if any(s.get("authority_pass") is True for s in bucket["leaf_skill"])
            and any(f.get("authority_pass") is True for f in bucket["source_fact"])
        )
    )
    require_t1_headline_slot = bool(available_headline_t1) and (
        actuarial_weight >= 0.25
        or exec_profile in {
            "insurance_agentic_ai",
            "insurance_it_strategy",
            "banking_model_risk_ai",
            "healthcare_payer_data_ai",
            "quant_risk_hpc",
        }
    )
    pillar_count = HEADLINE_SEGMENT_COUNT - 1  # the lead is a value proposition, not an assigned root
    for index in range(1, pillar_count + 1):
        headline_slot: dict[str, Any] = {
            "slot_id": f"headline:skill:{index:02d}",
            "section_id": "headline",
            "metric_required": False,
        }
        if index == pillar_count and require_t1_headline_slot:
            headline_slot["allowed_employer_lanes"] = available_headline_t1
        slots.append(headline_slot)
    return slots


def _candidate_sets_from_section_plans(
    section_plans: Mapping[str, Mapping[str, Any]],
    slot_specs: Sequence[Mapping[str, Any]],
    *,
    mandate_route: Mapping[str, Any] | None = None,
) -> dict[str, list[dict[str, Any]]]:
    """Ranked, trimmed candidate pools per slot (no JD relevance annotation)."""
    return rank_candidate_pools(
        _raw_candidate_sets_from_section_plans(section_plans, slot_specs, mandate_route=mandate_route),
        slot_specs,
    )


def rank_candidate_pools(
    candidate_sets: Mapping[str, Sequence[Mapping[str, Any]]],
    slot_specs: Sequence[Mapping[str, Any]],
) -> dict[str, list[dict[str, Any]]]:
    """Sort each slot pool by the objective and trim large pools to a few skills per root.

    Competencies pools are kept whole: the solver's per-category root cap already carries their
    diversity, and trimming by the static objective would drop skills before JD requirement
    coverage can rank them. A gap-fill slot's pool keeps exactly the rows its fill rule can take:
    rows that cover a JD requirement line or name a credential the slot carries.
    """
    from apps_rg.runtime.c0.c0_perf_sync_helpers import diversify_slot_candidates

    specs = {str(spec.get("slot_id") or ""): spec for spec in slot_specs}
    out: dict[str, list[dict[str, Any]]] = {}
    for slot_id, rows in candidate_sets.items():
        ranked = sorted((dict(row) for row in rows), key=_candidate_sort_key)
        spec = specs.get(str(slot_id)) or {}
        section_id = str(spec.get("section_id") or "")
        if section_id == "competencies":
            out[slot_id] = ranked
            continue
        if str(spec.get("fill_rule") or "") == JD_REQUIREMENT_GAP_FILL_RULE:
            credential_ids = [str(cid) for cid in spec.get("gap_fill_credential_ids") or ()]
            second_root = str(spec.get("second_result_root_id") or "")
            out[slot_id] = [
                row
                for row in ranked
                if row.get("jd_requirement_ids")
                or credential_ids_named_by_row(row, credential_ids)
                or (second_root and str(row.get("root_id") or "") == second_root)
            ]
            continue
        out[slot_id] = diversify_slot_candidates(
            ranked,
            required_root_id=str(spec.get("required_root_id") or ""),
            section_id=section_id,
        )
    return out


def slot_may_offer_metric(section_id: str, slot_id: str, metric_text: str) -> bool:
    """False when ``metric_text`` states a figure the slot's section holds.

    The allocator offers a slot only metrics the pre-drafting plan check accepts: both decide with
    ``planned_ibm_held_figures`` (the IBM X2 hold gates' predicate), so a held figure in any spelling
    the gate rejects never reaches an IBM bullet or narrative plan row.
    """
    return not planned_ibm_held_figures(section_id, metric_text, claim_unit_id=slot_id)


def _raw_candidate_sets_from_section_plans(
    section_plans: Mapping[str, Mapping[str, Any]],
    slot_specs: Sequence[Mapping[str, Any]],
    *,
    mandate_route: Mapping[str, Any] | None = None,
) -> dict[str, list[dict[str, Any]]]:
    """Every authority-passing candidate row per slot, unranked."""
    from apps_rg.runtime.c0.c0_perf_sync_helpers import (
        compute_candidate_alignment_and_independence,
        compute_career_band_filter,
        competencies_skill_text,
    )
    from apps_rg.runtime.sections.competency_term_slots import (
        COMPETENCY_SKILL_SENIORITY_KEY,
        competency_bundle_eligible,
        confirmed_skill_seniority_tier_for,
        mandate_signal_families,
    )

    metric_alignment_boost = allocator_employer_weights().metric_alignment_boost
    out: dict[str, list[dict[str, Any]]] = {}
    grouped_by_section = {
        section_id: _authority_rows_by_root(plan)
        for section_id, plan in section_plans.items()
        if section_id in CANONICAL_VISIBLE_SECTIONS
    }
    for raw_slot in slot_specs:
        slot = _slot_from_row(raw_slot)
        sec_plan = section_plans.get(slot.section_id) or {}
        route = (
            dict(mandate_route)
            if isinstance(mandate_route, Mapping)
            else dict(sec_plan.get("mandate_route") or {})
        )
        requires_commercial = bool(route.get("requires_commercial_pairing"))
        employer_root_weights, employer_weights, enforce_career_band, primary_secondary_roots = compute_career_band_filter(
            section_id=slot.section_id, sec_plan=sec_plan, grouped_section_buckets=grouped_by_section[slot.section_id],
        )
        sec_slot_count = sum(1 for rs in slot_specs if str(rs.get("section_id") or "") == slot.section_id)
        cosell_left_out = _cosell_work_left_out(
            sec_plan, route, grouped_by_section[slot.section_id], sec_slot_count,
            only_roots=primary_secondary_roots if enforce_career_band else None,
        )
        excluded_root_ids = {str(rid) for rid in raw_slot.get("excluded_root_ids") or ()}
        required_metric_ids = {str(mid) for mid in raw_slot.get("required_metric_ids") or ()}
        exec_has_non_plumbing = (
            slot.section_id == "executive_summary"
            and any(
                rid not in EXEC_SUMMARY_INTERNAL_PLUMBING_ROOTS
                and any(r.get("authority_pass") is True for r in b["root"])
                for rid, b in grouped_by_section[slot.section_id].items()
            )
        )
        rows: list[dict[str, Any]] = []
        for root_id, bucket in grouped_by_section[slot.section_id].items():
            if exec_has_non_plumbing and root_id in EXEC_SUMMARY_INTERNAL_PLUMBING_ROOTS:
                continue
            if root_id in excluded_root_ids or (raw_slot.get("bound_root_id") and root_id != raw_slot["bound_root_id"]):
                continue
            if (
                enforce_career_band
                and not slot.employer_lane
                and not slot.allowed_employer_lanes
                # A gap-fill slot screens its rows by alignment against the section's other claims
                # (alignment already carries the employer weight), not by the static career band.
                and slot.fill_rule != JD_REQUIREMENT_GAP_FILL_RULE
                and root_id not in primary_secondary_roots
            ):
                continue
            if cosell_left_out and not slot.required_root_id and root_id in COSELL_HEAVY_ROOT_IDS:
                continue
            roots = [row for row in bucket["root"] if row.get("authority_pass") is True]
            skills = [row for row in bucket["leaf_skill"] if row.get("authority_pass") is True]
            facts = [row for row in bucket["source_fact"] if row.get("authority_pass") is True]
            metrics = [
                row
                for row in bucket["metric_outcome"]
                if row.get("authority_pass") is True
                and row.get("approved", True) is True
                and (
                    not row.get("section_eligibility")
                    or slot.section_id in {str(v).strip() for v in (row.get("section_eligibility") or []) if str(v).strip()}
                )
                and (not required_metric_ids or str(row.get("candidate_id") or "") in required_metric_ids)
            ]
            if not roots or not skills or not facts:
                continue
            root = roots[0]
            employer_lane = str(root.get("employer_lane") or "")
            root_weight = float(employer_root_weights.get(root_id, employer_weights.get(employer_lane, 1.0)))
            if slot.employer_lane and employer_lane != slot.employer_lane:
                continue
            if slot.allowed_employer_lanes and employer_lane not in slot.allowed_employer_lanes:
                continue
            if slot.required_root_id and root_id != slot.required_root_id:
                continue
            if slot.competency_bundle_id:
                skills = [
                    s
                    for s in skills
                    if competency_bundle_eligible(
                        slot.competency_bundle_id,
                        root_id=root_id,
                        skill_id=str(s.get("candidate_id") or ""),
                        skill_text=competencies_skill_text(s),
                        mandate_signals=mandate_signal_families(route),
                    )
                ]
                if not skills:
                    continue
            metric_options: list[dict[str, Any] | None] = [None]
            if slot.metric_required or slot.metric_outcome_required:
                metric_options = []
                for metric in metrics:
                    metric_raw_text = str(metric.get("metric") or "")
                    if not slot_may_offer_metric(slot.section_id, slot.slot_id, metric_raw_text):
                        continue
                    value, unit = extract_exact_metric_value_unit(metric_raw_text)
                    if slot.metric_required and not (value and unit):
                        continue
                    metric_options.append({**metric, "metric_value": value, "metric_unit": unit})
                if not metric_options:
                    continue
            elif (
                slot.section_id.endswith("_bullets")
                or slot.section_id == "executive_summary"
            ) and metrics:
                populated: list[dict[str, Any] | None] = []
                for metric in metrics:
                    metric_raw_text = str(metric.get("metric") or "")
                    if not slot_may_offer_metric(slot.section_id, slot.slot_id, metric_raw_text):
                        continue
                    value, unit = extract_exact_metric_value_unit(metric_raw_text)
                    populated.append({**metric, "metric_value": value, "metric_unit": unit})
                if populated:
                    # Prefer bound graph metrics while preserving a low-scoring None fallback
                    # for minimal synthetic fixtures whose single metric is already claimed.
                    metric_options = [*populated, None]
            for skill in skills:
                for fact in facts:
                    for metric in metric_options:
                        skill_id = str(skill.get("candidate_id") or "")
                        fact_id = str(fact.get("candidate_id") or "")
                        metric_id = str((metric or {}).get("candidate_id") or "")
                        graph_path_ids = [
                            str(root.get("candidate_path_id") or f"root:{root_id}"),
                            str(skill.get("candidate_path_id") or ""),
                            str(fact.get("candidate_path_id") or ""),
                        ]
                        edge_ids = [
                            stable_edge_id(root_id, "role_episode_contains_skill", skill_id),
                            stable_edge_id(root_id, "role_episode_supported_by_fact", fact_id),
                        ]
                        if metric is not None:
                            graph_path_ids.append(str(metric.get("candidate_path_id") or ""))
                            edge_ids.append(stable_edge_id(root_id, "role_episode_has_metric_outcome", metric_id))
                        citation_refs = _strings(list(fact.get("source_refs") or []) + list((fact.get("authority") or {}).get("source_refs") or []) + [fact_id])
                        skill_sources = _strings(list(skill.get("source_refs") or []) + list((skill.get("authority") or {}).get("source_refs") or []))
                        metric_text = str((metric or {}).get("metric") or "")
                        proof_score, align_score, indep_score = compute_candidate_alignment_and_independence(
                            root=root, skill=skill, metric=metric, root_weight=root_weight,
                            citation_refs=citation_refs, skill_sources=skill_sources,
                            sec_plan=section_plans.get(slot.section_id) or {},
                        )
                        metric_boost = metric_alignment_boost(
                            section_id=slot.section_id, metric_outcome_id=metric_id, target_role_profile=str(sec_plan.get("target_role_profile") or "")
                        )
                        if metric_boost:
                            align_score = round(align_score + metric_boost, 6)
                        candidate: dict[str, Any] = {
                            "section_id": slot.section_id, "claim_unit_id": slot.slot_id,
                            "skill_id": skill_id, "skill_label": str(skill.get("skill_label") or ""),
                            "fact_id": fact_id, "metric_outcome_id": metric_id,
                            "metric_text": metric_text, "metric_value": str((metric or {}).get("metric_value") or ""),
                            "metric_unit": str((metric or {}).get("metric_unit") or ""),
                            "normalized_metric_signature": normalize_metric_signature(metric_text),
                            "root_id": root_id, "employer_lane": employer_lane, "source_family": employer_lane,
                            "authority_pass": True, "proof_strength_raw": proof_score,
                            "target_alignment_score": align_score, "claim_entailment_score": 1.0,
                            "metric_binding_score": 1.0 if metric is not None else 0.0,
                            "path_confidence_raw": 1.0, "source_independence_score": indep_score,
                            "graph_path_ids": _strings(graph_path_ids), "edge_ids": edge_ids, "citation_refs": citation_refs,
                            "root_bundle_theme": str(root.get("bundle_theme") or ""),
                            "root_claim_text": str(root.get("claim_text") or ""),
                            "root_claim_action": str(root.get("claim_action") or ""),
                            "root_claim_scope": str(root.get("claim_scope") or ""),
                            "root_claim_outcome": str(root.get("claim_outcome") or ""),
                        }
                        if slot.competency_bundle_id:
                            candidate["competency_bundle_id"] = slot.competency_bundle_id
                            candidate["skill_text"] = str(skill.get("skill_text") or "")
                        candidate["candidate_id"] = "alloc-cand:" + stable_digest(candidate)[:24]
                        # Attached after the identity digest, like the tier below: the type says what the metric is.
                        if metric_type := str((metric or {}).get("metric_type") or ""):
                            candidate["metric_type"] = metric_type
                        # The operator-confirmed seniority tier is attached after the identity digest,
                        # so tagging a skill never changes a candidate's id; untagged rows carry no key.
                        seniority_tier = (
                            confirmed_skill_seniority_tier_for(skill_id) if slot.section_id == "competencies" else ""
                        )
                        if seniority_tier:
                            candidate[COMPETENCY_SKILL_SENIORITY_KEY] = seniority_tier
                        rows.append(candidate)
        out[slot.slot_id] = rows
    return out


def _bind_embedding_candidates(
    candidate_sets: Mapping[str, Sequence[Mapping[str, Any]]],
    slot_specs: Sequence[Mapping[str, Any]],
    skill_scores_by_section: Mapping[str, Mapping[str, float]],
) -> dict[str, list[dict[str, Any]]]:
    """Narrow graph candidates to exact assertion eligibility before allocation."""
    missing_sections = sorted(
        set(ALL_CLAIM_BEARING_SECTIONS) - set(skill_scores_by_section)
    )
    if missing_sections:
        raise ResumeGraphAllocationError(
            "embedding candidate authority is incomplete",
            receipt={
                "schema_version": "resume_graph_allocation_failure_v1",
                "unsatisfied_constraints": ["embedding_section_candidate_coverage"],
                "missing_sections": missing_sections,
            },
        )
    slot_section = {
        str(row.get("slot_id") or ""): str(row.get("section_id") or "")
        for row in slot_specs
    }
    narrowed: dict[str, list[dict[str, Any]]] = {}
    for slot_id, raw_rows in candidate_sets.items():
        section_id = slot_section.get(slot_id, "")
        scores = skill_scores_by_section.get(section_id) or {}
        rows: list[dict[str, Any]] = []
        for raw in raw_rows:
            skill_id = str(raw.get("skill_id") or "")
            if skill_id not in scores:
                continue
            row = dict(raw)
            row["embedding_similarity"] = round(float(scores[skill_id]), 9)
            rows.append(row)
        rows.sort(key=_candidate_sort_key)
        if not rows:
            raise ResumeGraphAllocationError(
                f"{slot_id}: no graph candidates remain after assertion eligibility",
                receipt={
                    "schema_version": "resume_graph_allocation_failure_v1",
                    "unsatisfied_constraints": ["embedding_candidate_intersection"],
                    "slot_id": slot_id,
                    "section_id": section_id,
                },
            )
        narrowed[slot_id] = rows
    return narrowed


def _bind_assignment_embedding_scores(
    plan: Mapping[str, Any],
    skill_scores_by_section: Mapping[str, Mapping[str, float]],
) -> dict[str, Any]:
    out = dict(plan)
    assignments: list[dict[str, Any]] = []
    for raw in plan.get("assignments") or []:
        if not isinstance(raw, Mapping):
            continue
        row = dict(raw)
        section_id = str(row.get("section_id") or "")
        skill_id = str(row.get("skill_id") or "")
        scores = skill_scores_by_section.get(section_id) or {}
        if skill_id not in scores:
            raise ResumeGraphAllocationError(
                f"{section_id}: allocated skill lacks an exact embedding candidate",
                receipt={
                    "schema_version": "resume_graph_allocation_failure_v1",
                    "unsatisfied_constraints": ["embedding_assignment_coverage"],
                    "section_id": section_id,
                    "skill_id": skill_id,
                },
            )
        row["embedding_similarity"] = round(float(scores[skill_id]), 9)
        assignments.append(row)
    out["assignments"] = assignments
    out["embedding_candidate_authority"] = {
        "schema_version": "resume_graph_embedding_candidate_authority_v1",
        "section_candidate_counts": {
            section_id: len(scores)
            for section_id, scores in sorted(skill_scores_by_section.items())
        },
        "similarity_is_claim_authority": False,
        "allocation_narrowing_only": True,
        "pass": True,
    }
    return finalize_resume_graph_allocation_plan(out)
