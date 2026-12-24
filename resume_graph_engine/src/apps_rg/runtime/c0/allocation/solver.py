"""Deterministic backtracking and narrative allocation solver for C0.3 resume allocation."""

from __future__ import annotations

import math
from collections import Counter, defaultdict
from typing import Any, Mapping, Sequence

from apps_rg.runtime.contracts.prompt_validator_vocab_ssot import (
    bullet_result_figures,
    executive_summary_measured_results,
    row_states_result,
)

from apps_rg.runtime.c0.allocation.candidate_normalization import (
    _assignment_view,
    _candidate_sort_key,
    _normalize_candidate,
    _selection_margin_receipt,
)
from apps_rg.runtime.c0.allocation.contracts_and_validation import (
    ALL_CLAIM_BEARING_SECTIONS,
    ALLOCATION_SCOPES,
    DEFAULT_MAX_CANDIDATES_PER_SLOT,
    NARRATIVE_DERIVATION_POLICY,
    WHOLE_RESUME_SCOPE,
    ResumeGraphAllocationError,
    _Slot,
    _constraint_receipt,
    _slot_from_row,
    uniqueness_scope_for_section,
    _validate_assignment_uniqueness,
    finalize_resume_graph_allocation_plan,
    validate_resume_graph_allocation_plan,
)
from apps_rg.runtime.c0.allocation.jd_requirement_coverage import (
    COMPETENCIES_COVERAGE_ALIGNMENT_FLOOR,
    JD_REQUIREMENT_GAP_FILL_POLICY,
    JD_REQUIREMENT_GAP_FILL_RULE,
    LEADERSHIP_FOURTH_CLAIM_RULE,
    JD_REQUIREMENT_SOLVER_PREFERENCE,
    credential_ids_named_by_row,
)
from apps_rg.runtime.c0.c03_resume_graph_contracts import (
    ALLOCATION_PLAN_SCHEMA_VERSION,
    stable_digest,
)
from apps_rg.runtime.c0.c0_fact_anchor import select_disjoint_narrative_candidates

# A competencies section is a capability index: at most this many terms of one category may come
# from one role-episode root, so one strongly aligned episode cannot crowd out a category. The cap
# is per category for bundle-bound term slots (a root may still evidence several categories).
COMPETENCIES_MAX_TERMS_PER_ROOT = 2
# Bullets: a row that repeats a result its section already states ranks after new-result rows only
# when the best of those reaches this share of its alignment, so the preference never trades a
# well-fitting root for a weak one.
RESULT_REPEAT_MIN_ALIGNMENT_SHARE = 0.5

# Across the whole competencies section, at most this many terms may share one theme: one cited
# source fact, or one theme word of the skill wording the writer is shown (``competency_row_theme_words``).
# Terms that cite one fact are written from the same verified evidence, so a third reads as the
# same theme again (run f2123e9f6f43: three Skills terms cited fact_slalom_010 and all restated
# human-review escalation); terms whose wording shares a theme word do the same from different facts
# (run 53623f556818: "risk-weighted routing with human review escalation", "structured human
# approval and escalation workflows", "confidence-based escalation of unverified findings"). The per-root
# cap above works inside one category, and ``_completes_one_mechanism_category`` only inside one
# category, so neither sees a theme spread over several categories. The cap is the first
# competencies preference: a row that would break it is taken only when no other feasible row
# fills the slot, so it never makes an allocation unsatisfiable; a theme left over the cap is recorded
# in ``solver_metadata["competencies_theme_cap"]["relaxed_themes"]``.
COMPETENCIES_MAX_TERMS_PER_THEME = 2
COMPETENCIES_THEME_KEYS = "cited_fact+skill_wording_theme_word"

# Two competencies terms whose skills' own evidence wording means the same thing (the row's
# ``competency_meaning_neighbor_skill_ids``, see competency_term_slots.COMPETENCY_MEANING_SIMILARITY_FLOOR)
# are one term said twice, even when they cite different facts and share no theme word (runs
# ea8f794a4f80 and 53623f556818: "Automated release pipelines with code scanning" next to "DevSecOps
# security scanning within development pipelines"). The section keeps one term per close-meaning pair.
# Like the theme cap it is a preference ranked first: a row that repeats a picked term's meaning is
# taken only when no other feasible row fills the slot, and such pairs are recorded in
# ``solver_metadata["competencies_meaning_cap"]["relaxed_pairs"]``.
COMPETENCIES_MAX_TERMS_PER_MEANING = 1

# A Skills section for an executive role leads with capabilities an executive would claim (runs
# 53623f556818, ea8f794a4f80 and 89fb00004417 held Skills at the judge's pass line while several
# terms dropped from executive altitude into internal system mechanics). A competencies row whose
# skill the operator confirmed as an executive capability (``COMPETENCY_SKILL_SENIORITY_KEY``, written
# only through the graph hygiene studio's governed apply step) ranks ahead of hands-on and untagged
# rows while it is competitive: its target alignment is at least COMPETENCIES_COVERAGE_ALIGNMENT_FLOOR
# of the slot's best. The preference ranks right after the theme and meaning caps, so it never
# brings back a repeated theme or meaning. It is never a filter: a slot with no competitive executive
# row that fits takes its best other row, and ``solver_metadata["competencies_seniority_preference"]``
# records that slot. Only confirmed tags count, so a graph with none ranks exactly as before.
COMPETENCIES_SENIORITY_PREFERENCE_POLICY = "operator_confirmed_executive_terms_first_v1"

# For an executive-level role the competencies slots carry the Skills seniority layout
# (competency_term_slots.COMPETENCIES_SENIORITY_LAYOUT_EXECUTIVE). The preference above only reorders
# a slot's rows, so a category whose pool holds no competitive executive skill still filled all three
# slots with hands-on terms (runs ea8f794a4f80 and 89fb00004417, replayed with every proposed tag
# confirmed: four of seven categories). The layout makes the seniority mix a property of the plan.
# It is active when a competencies slot carries it and the competencies pool holds at least one
# operator-confirmed tag, and then:
#   - a category holds at most COMPETENCY_HANDS_ON_TERMS_PER_EXECUTIVE_CATEGORY confirmed hands-on
#     term (a hard constraint, like the per-root cap); executive and untagged rows are not capped;
#   - a slot of a category whose hands-on term is taken is dropped when no executive or untagged row
#     fills it in a full solution. The drop is tried last, after every feasible row, so a category
#     shrinks to its executive terms plus the one hands-on term only when it has no more executive
#     terms to show. A dropped slot is owed no assignment; the budget receipt and
#     ``solver_metadata["competencies_seniority_layout"]`` record it;
#   - a category never shrinks below its term floor (the slot's ``competency_category_term_floor``:
#     the fewest terms the competencies X2 accepts under the category's governed label, e.g.
#     GENERIC_CATEGORY_MIN_GRAPH_TERMS for "Technology Strategy & Innovation"). Run 45 (c8fc36874cb9)
#     shrank that generic category to its one hands-on term and X2 blocked it, in the run and again in
#     the clean-up round, which re-dispatches against the same allocation;
#   - before the search, a category whose floor exceeds the hands-on cap is checked alone, from the
#     empty state, under the solver's own hard constraints. When it cannot reach its floor with the
#     cap in force but could without it, it is dropped whole: its slots are released and owed no
#     assignment, and the section shows its other categories. The cap is never raised, and a
#     category is never filled with a second hands-on term. The drop is allowed only while the
#     section keeps competencies_rigor.MIN_CATEGORY_COUNT categories; otherwise the allocation
#     fails closed with a receipt naming the categories.
# With no confirmed tag in the pool the layout is inactive and the search is unchanged.
COMPETENCIES_SENIORITY_LAYOUT_POLICY = "executive_role_one_hands_on_term_per_category_floor_v2"
# Steps one category's floor check may take before it counts the floor as reachable (the full
# search then decides). Keeps the check linear in practice on large pools.
COMPETENCIES_CATEGORY_FLOOR_CHECK_MAX_STEPS = 20000

# A mandate-alignment-first slot (an executive-summary claim slot on a single-track-dominant mandate,
# flagged by slot_candidates._executive_summary_slot_specs) that does not require a metric is anchored
# by mandate fit first. The quantified-metric preference may only reorder candidates whose target
# alignment is within this fraction of the best feasible alignment for the slot; a weakly aligned
# episode that happens to carry a number must not displace the mandate's strongest episode (e.g. an
# agentic-platform root on an agentic-AI mandate losing to an off-mandate quantified root).
# The same fraction is the competitive floor of an optional gap-fill claim, measured against the mean
# alignment of its section's required picks (see gap_fill_options in allocate_candidate_sets).
EXEC_SUMMARY_MANDATE_ALIGNMENT_FLOOR = 0.8
# An optional claim no requirement gap fills may tell a second approved figure of a required claim's episode.
SECOND_RESULT_FILL_REASON = "second_result_of_a_required_claim"


def _competencies_root_key(slot: _Slot, root_id: str) -> str:
    return f"{slot.competency_bundle_id}|{root_id}" if slot.competency_bundle_id else root_id


def allocate_candidate_sets(
    *,
    candidate_sets: Mapping[str, Sequence[Mapping[str, Any]]],
    slot_specs: Sequence[Mapping[str, Any]],
    graph_digest: str,
    policy_digest: str,
    allocation_scope: str = WHOLE_RESUME_SCOPE,
    representation_policy: Mapping[str, Any] | None = None,
    section_plan_digests: Mapping[str, str] | None = None,
    max_fact_reuse: int = 2,
    max_source_family_share: float = 0.75,
    max_candidates_per_slot: int = DEFAULT_MAX_CANDIDATES_PER_SLOT,
    max_search_states: int = 250000,
) -> dict[str, Any]:
    """Allocate one candidate per slot under immutable hard constraints.

    Candidate input order and slot dispatch order are normalized before search.
    The solver uses deterministic minimum-remaining-values backtracking with the
    policy objective tuple as its candidate order.  It returns only a complete
    feasible assignment of the required slots; search-budget exhaustion and
    impossibility are sealed failures, never partial plans.  Optional slots stay
    outside the search: each is resolved afterwards by its fill rule and is
    dropped (with a recorded decision) when no candidate satisfies it.
    """
    scope = str(allocation_scope or "").strip().upper()
    if scope not in ALLOCATION_SCOPES:
        raise ValueError(f"invalid allocation_scope: {allocation_scope!r}")
    # The per-category root cap shapes a choice among candidates; a section-only allocation
    # freezes one selected candidate per slot, so the cap would only make it unsatisfiable.
    enforce_competencies_root_cap = scope == WHOLE_RESUME_SCOPE
    slots = sorted((_slot_from_row(row) for row in slot_specs), key=lambda slot: slot.slot_id)
    if not slots or len({slot.slot_id for slot in slots}) != len(slots):
        raise ValueError("allocation slots must be non-empty with unique slot_id values")
    required_slots = [slot for slot in slots if not slot.optional]
    optional_slots = [slot for slot in slots if slot.optional]
    if not required_slots:
        raise ValueError("allocation needs at least one required slot")
    if not str(graph_digest or "").strip() or not str(policy_digest or "").strip():
        raise ValueError("graph_digest and policy_digest are required")
    max_fact_reuse = max(1, int(max_fact_reuse))
    max_family_uses = max(1, int(math.ceil(len(slots) * float(max_source_family_share))))
    slots_per_scope = Counter(uniqueness_scope_for_section(slot.section_id) for slot in slots)
    max_family_uses_by_scope: dict[str, int] = defaultdict(
        lambda: max_family_uses,
        {
            scope_id: max(1, int(math.ceil(count * float(max_source_family_share))))
            for scope_id, count in slots_per_scope.items()
        },
    )

    eligible_by_slot: dict[str, list[dict[str, Any]]] = {}
    predecisions: list[dict[str, Any]] = []
    for slot in slots:
        normalized: list[dict[str, Any]] = []
        seen_candidates: set[str] = set()
        for raw in candidate_sets.get(slot.slot_id) or ():
            row, reasons = _normalize_candidate(raw, slot=slot)
            candidate_id = str(row["candidate_id"])
            if candidate_id in seen_candidates:
                reasons.append("duplicate_candidate_id_in_slot")
            seen_candidates.add(candidate_id)
            if reasons:
                predecisions.append(
                    {
                        "candidate_id": candidate_id,
                        "section_id": slot.section_id,
                        "claim_unit_id": slot.slot_id,
                        "decision": "rejected",
                        "reason_codes": sorted(set(reasons)),
                    }
                )
                continue
            normalized.append(row)
        normalized.sort(key=_candidate_sort_key)
        # The candidate budget bounds the backtracking search; an optional slot is resolved outside it.
        if not slot.optional and len(normalized) > max_candidates_per_slot:
            for row in normalized[max_candidates_per_slot:]:
                predecisions.append(
                    {
                        "candidate_id": row["candidate_id"],
                        "section_id": slot.section_id,
                        "claim_unit_id": slot.slot_id,
                        "decision": "rejected",
                        "reason_codes": ["allocation_candidate_budget"],
                    }
                )
            normalized = normalized[:max_candidates_per_slot]
        eligible_by_slot[slot.slot_id] = normalized

    if any(not eligible_by_slot[slot.slot_id] for slot in required_slots):
        receipt = _constraint_receipt(
            slots=required_slots,
            eligible_by_slot=eligible_by_slot,
            reason="empty_eligible_candidate_pool",
        )
        raise ResumeGraphAllocationError(
            "resume graph allocation unsatisfied: empty eligible candidate pool",
            receipt=receipt,
        )
    chosen: dict[str, dict[str, Any]] = {}
    used_skills: set[str] = set()
    used_metrics: set[str] = set()
    used_signatures: set[str] = set()
    used_fingerprint_tokens: Counter[str] = Counter()
    used_section_roots: dict[str, set[str]] = defaultdict(set)
    # Bullet sections: the result figures picked rows already state (see _row_result_figures).
    used_section_result_figures: dict[str, Counter[str]] = defaultdict(Counter)
    fact_counts: Counter[str] = Counter()
    family_counts: Counter[str] = Counter()
    competencies_root_counts: Counter[str] = Counter()
    competencies_theme_counts: Counter[str] = Counter()
    competencies_skill_counts: Counter[str] = Counter()
    requirement_decisions: dict[str, dict[str, Any]] = {}
    # Optional slots resolved in the current search branch: the filled row and the decision record.
    optional_chosen: dict[str, dict[str, Any]] = {}
    optional_decisions: dict[str, dict[str, Any]] = {}
    search_states = 0
    budget_exhausted = False
    # Off once every bullet is picked: figures nobody stated then go back (see restore_unstated_figures).
    bullets_leave_figures = True
    from apps_rg.runtime.c0.c0_perf_sync_helpers import compute_distinct_root_sections, slot_priority_tier
    from apps_rg.fact_inventory.skills_graph.constants import (
        SKILL_SENIORITY_TIER_EXECUTIVE,
        SKILL_SENIORITY_TIER_HANDS_ON,
    )
    from apps_rg.runtime.sections.competency_term_slots import (
        COMPETENCY_HANDS_ON_TERMS_PER_EXECUTIVE_CATEGORY,
        COMPETENCY_MEANING_NEIGHBORS_KEY,
        COMPETENCY_MEANING_SIMILARITY,
        COMPETENCY_MEANING_SIMILARITY_FLOOR,
        COMPETENCY_SKILL_SENIORITY_KEY,
        competency_row_mechanism_label,
        competency_row_theme_words,
        competency_terms_restate_one_mechanism,
    )
    from apps_rg.runtime.sections.competencies_rigor import MIN_CATEGORY_COUNT
    from apps_rg.runtime.contracts.metric_lexical_primitives import (
        is_quantified_metric_outcome_text,
        states_only_configured_shares,
    )
    # Distinct roots are decided by the required slots; a gap-fill slot needs an unused root anyway.
    distinct_root_sections = compute_distinct_root_sections(required_slots, eligible_by_slot)
    bullet_slot_counts_by_lane: Counter[str] = Counter(
        slot.employer_lane
        for slot in slots
        if slot.section_id.endswith("_bullets") and slot.employer_lane
    )
    quantified_roots_by_lane: dict[str, set[str]] = defaultdict(set)
    root_fp_options_by_lane: dict[str, dict[str, list[frozenset[str]]]] = defaultdict(lambda: defaultdict(list))
    # Roots that also hold an approved metric with no figure: they can state a result without their figure.
    unfigured_metric_roots: set[str] = set()
    # Every bullet row that states a figure, by root: who could still tell a figure another bullet leaves out.
    figured_bullet_rows_by_root: dict[str, list[tuple[_Slot, dict[str, Any]]]] = defaultdict(list)
    # Roots whose only shares are settings of what was built (a confidence margin), not achieved results.
    setting_only_roots: set[str] = set()
    for slot in slots:
        if not slot.section_id.endswith("_bullets") or not slot.employer_lane:
            continue
        for row in eligible_by_slot[slot.slot_id]:
            rid = str(row.get("root_id") or "")
            mid = str(row.get("metric_outcome_id") or "")
            if mid and is_quantified_metric_outcome_text(str(row.get("metric_text") or "")):
                quantified_roots_by_lane[slot.employer_lane].add(rid)
            if mid and rid:
                fp_set = frozenset(row.get("metric_fingerprint_tokens") or ())
                if fp_set:
                    figured_bullet_rows_by_root[rid].append((slot, row))
                    if states_only_configured_shares(str(row.get("metric_text") or "")):
                        setting_only_roots.add(rid)
                    opts = root_fp_options_by_lane[slot.employer_lane][rid]
                    if fp_set not in opts:
                        opts.append(fp_set)
                else:
                    unfigured_metric_roots.add(rid)
    # How well the posting fits the leadership episode the summary tells beside its open claim.
    leadership_alignment_by_root: dict[str, float] = {
        root_id: max(
            (
                float(row.get("target_alignment_score") or 0.0)
                for slot in required_slots
                if slot.section_id == "executive_summary"
                for row in eligible_by_slot[slot.slot_id]
                if str(row.get("root_id") or "") == root_id
            ),
            default=0.0,
        )
        for root_id in {slot.leadership_root_id for slot in required_slots if slot.leadership_root_id}
    }
    sole_fingerprints_by_lane: dict[str, set[str]] = defaultdict(set)
    sole_fps_by_lane_root: dict[str, dict[str, frozenset[str]]] = defaultdict(dict)
    multi_option_roots_by_lane: dict[str, set[str]] = defaultdict(set)
    for lane, root_map in root_fp_options_by_lane.items():
        for rid, fp_list in root_map.items():
            if not fp_list:
                continue
            if len(fp_list) > 1:
                multi_option_roots_by_lane[lane].add(rid)
            common_tokens = frozenset(set(fp_list[0]).intersection(*fp_list[1:])) if fp_list else frozenset()
            if common_tokens:
                sole_fps_by_lane_root[lane][rid] = common_tokens
                sole_fingerprints_by_lane[lane].update(common_tokens)

    _AWS_MIGRATION_EXEC_SUMMARY_ROOTS = frozenset({
        "reb_insurtech_aws_migration_execution", "reb_ibm_aws_modernization_architecture",
    })

    def _fact_reuse_key(row: Mapping[str, Any]) -> str:
        fact_id = str(row.get("fact_id") or "")
        root_id = str(row.get("root_id") or "")
        if fact_id.startswith("exp_") and root_id.startswith("reb_"):
            return f"{fact_id}:{root_id}"
        return fact_id

    def _is_row_feasible(row: Mapping[str, Any], slot: _Slot) -> bool:
        visible = slot.counts_toward_global_uniqueness
        skill_id = str(row["skill_id"])
        metric_id = str(row.get("metric_outcome_id") or "")
        signature = str(row.get("normalized_metric_signature") or "")
        fp_tokens = tuple(row.get("metric_fingerprint_tokens") or ())
        fact_key = _fact_reuse_key(row)
        family = str(row["source_family"])
        root_id = str(row["root_id"])
        scope = uniqueness_scope_for_section(slot.section_id)
        if (visible and f"{scope}|{skill_id}" in used_skills) or (visible and metric_id and metric_id in used_metrics) or (visible and signature and signature in used_signatures):
            return False
        if visible and fp_tokens and any(used_fingerprint_tokens[tok] > 0 for tok in fp_tokens):
            return False
        if (
            slot.section_id in distinct_root_sections
            and root_id
            and root_id in used_section_roots[slot.section_id]
            and root_id != slot.second_result_root_id
        ):
            return False
        if (
            enforce_competencies_root_cap
            and slot.section_id == "competencies"
            and root_id
            and competencies_root_counts[_competencies_root_key(slot, root_id)] >= COMPETENCIES_MAX_TERMS_PER_ROOT
        ):
            return False
        if slot.section_id == "executive_summary" and root_id in _AWS_MIGRATION_EXEC_SUMMARY_ROOTS and (used_section_roots["executive_summary"] & _AWS_MIGRATION_EXEC_SUMMARY_ROOTS):
            return False
        if seniority_layout_active and not hands_on_cap_waived and _is_hands_on_row(row) and _category_hands_on_full(slot):
            return False
        if (visible and fact_counts[f"{scope}|{fact_key}"] >= max_fact_reuse) or (
            visible and family_counts[f"{scope}|{family}"] >= max_family_uses_by_scope[scope]
        ):
            return False
        return True

    competencies_slots = [slot for slot in slots if slot.section_id == "competencies"]
    competencies_bundle_slot_counts: Counter[str] = Counter(
        slot.competency_bundle_id for slot in competencies_slots if slot.competency_bundle_id
    )
    seniority_tagged_rows = sum(
        1
        for slot in competencies_slots
        for row in eligible_by_slot[slot.slot_id]
        if str(row.get(COMPETENCY_SKILL_SENIORITY_KEY) or "")
    )
    # COMPETENCIES_SENIORITY_LAYOUT_POLICY: the layout the slots carry, active only with confirmed tags.
    seniority_layout = next(
        (slot.competency_seniority_layout for slot in competencies_slots if slot.competency_seniority_layout), ""
    )
    seniority_layout_active = bool(seniority_layout) and seniority_tagged_rows > 0
    competencies_hands_on_counts: Counter[str] = Counter()
    seniority_layout_dropped: set[str] = set()
    # Set only while the category floor check asks whether a category could reach its floor uncapped.
    hands_on_cap_waived = False

    def _is_hands_on_row(row: Mapping[str, Any]) -> bool:
        return str(row.get(COMPETENCY_SKILL_SENIORITY_KEY) or "") == SKILL_SENIORITY_TIER_HANDS_ON

    def _is_layout_slot(slot: _Slot) -> bool:
        return (
            seniority_layout_active
            and slot.section_id == "competencies"
            and bool(slot.competency_seniority_layout)
            and bool(slot.competency_bundle_id)
        )

    # Category term floors (COMPETENCIES_SENIORITY_LAYOUT_POLICY): planned slots and floor per layout
    # category. A spec without a floor keeps the shrink floor at one term.
    layout_category_planned: Counter[str] = Counter(
        slot.competency_bundle_id for slot in required_slots if _is_layout_slot(slot)
    )
    layout_category_floor: dict[str, int] = {}
    for slot in required_slots:
        if _is_layout_slot(slot):
            bundle_id = slot.competency_bundle_id
            layout_category_floor[bundle_id] = max(
                layout_category_floor.get(bundle_id, 1), slot.competency_category_term_floor
            )
    for bundle_id, planned in layout_category_planned.items():
        layout_category_floor[bundle_id] = min(planned, layout_category_floor[bundle_id])
    layout_dropped_per_category: Counter[str] = Counter()
    # Layout categories dropped whole before the search: bundle id -> floor check record.
    seniority_layout_dropped_categories: dict[str, dict[str, Any]] = {}

    def _category_hands_on_full(slot: _Slot) -> bool:
        """True for a layout slot whose category already holds its hands-on term."""
        return (
            _is_layout_slot(slot)
            and competencies_hands_on_counts[slot.competency_bundle_id] >= COMPETENCY_HANDS_ON_TERMS_PER_EXECUTIVE_CATEGORY
        )

    def _may_drop_layout_slot(slot: _Slot) -> bool:
        """A layout slot may drop: its category holds its hands-on term and stays at its term floor."""
        bundle_id = slot.competency_bundle_id
        return _category_hands_on_full(slot) and (
            layout_category_planned[bundle_id] - layout_dropped_per_category[bundle_id] - 1
            >= layout_category_floor[bundle_id]
        )

    theme_keys_by_candidate: dict[str, tuple[str, ...]] = {}
    result_figures_by_candidate: dict[str, frozenset[str]] = {}

    def _row_result_figures(row: Mapping[str, Any]) -> frozenset[str]:
        """The result figures a bullet row lets the writer state: its metric and its root's stated outcome.

        Two bullets of one section that state the same figure are one result told twice (both
        resting on the same $10M), whatever their metric ids say.
        """
        candidate_id = str(row.get("candidate_id") or "")
        figures = result_figures_by_candidate.get(candidate_id)
        if figures is None:
            text = f"{row.get('metric_text') or ''} {row.get('root_claim_outcome') or ''}"
            figures = frozenset(bullet_result_figures(text))
            result_figures_by_candidate[candidate_id] = figures
        return figures

    def _repeats_section_result(row: Mapping[str, Any], slot: _Slot) -> int:
        """1 for a bullet row whose result figure a picked row of the same section already states."""
        if not slot.section_id.endswith("_bullets"):
            return 0
        used = used_section_result_figures[slot.section_id]
        return 1 if any(used[fig] > 0 for fig in _row_result_figures(row)) else 0

    def _competencies_theme_keys(row: Mapping[str, Any]) -> tuple[str, ...]:
        """The themes a competencies row spends: its cited fact and its wording's theme words."""
        candidate_id = str(row.get("candidate_id") or "")
        keys = theme_keys_by_candidate.get(candidate_id)
        if keys is None:
            fact_key = _fact_reuse_key(row)
            keys = tuple(
                ([f"fact:{fact_key}"] if fact_key else [])
                + [f"word:{stem}" for stem in sorted(competency_row_theme_words(row))]
            )
            theme_keys_by_candidate[candidate_id] = keys
        return keys

    def _breaks_competencies_theme_cap(row: Mapping[str, Any], slot: _Slot) -> int:
        """1 when taking this row would give a theme more than COMPETENCIES_MAX_TERMS_PER_THEME terms."""
        if slot.section_id != "competencies":
            return 0
        return 1 if any(
            competencies_theme_counts[key] >= COMPETENCIES_MAX_TERMS_PER_THEME for key in _competencies_theme_keys(row)
        ) else 0

    def _repeats_competencies_meaning(row: Mapping[str, Any], slot: _Slot) -> int:
        """1 when a picked competencies term's skill means the same thing as this row's skill."""
        if slot.section_id != "competencies":
            return 0
        return 1 if any(
            competencies_skill_counts[str(skill)] >= COMPETENCIES_MAX_TERMS_PER_MEANING
            for skill in row.get(COMPETENCY_MEANING_NEIGHBORS_KEY) or ()
        ) else 0

    def _completes_one_mechanism_category(row: Mapping[str, Any], slot: _Slot) -> int:
        """1 when this row would fill a category's last slot with a third restatement of one mechanism.

        A preference, not a constraint: such a row is still taken when nothing else fits.
        """
        bundle_id = slot.competency_bundle_id
        if slot.section_id != "competencies" or not bundle_id:
            return 0
        peers = [chosen[other.slot_id] for other in competencies_slots if other.competency_bundle_id == bundle_id and other.slot_id in chosen]
        if len(peers) + 1 != competencies_bundle_slot_counts[bundle_id]:
            return 0
        labels = [competency_row_mechanism_label(peer) for peer in peers] + [competency_row_mechanism_label(row)]
        return 1 if competency_terms_restate_one_mechanism(labels) else 0

    # A competencies row earns the JD-requirement coverage preference only while it is competitive:
    # its target alignment is at least COMPETENCIES_COVERAGE_ALIGNMENT_FLOOR of the slot's best
    # eligible alignment. The floor is fixed per slot, so it does not sink as the slot's strongest
    # rows are spent on other slots of the same category.
    coverage_alignment_floor_by_slot = {
        slot.slot_id: COMPETENCIES_COVERAGE_ALIGNMENT_FLOOR
        * max((float(row.get("target_alignment_score") or 0.0) for row in eligible_by_slot[slot.slot_id]), default=0.0)
        for slot in competencies_slots
    }

    def _is_competitive_executive_row(row: Mapping[str, Any], slot: _Slot) -> bool:
        """True for a competencies row whose skill is a confirmed executive capability and whose
        alignment clears the slot's competitive floor (see COMPETENCIES_SENIORITY_PREFERENCE_POLICY)."""
        return (
            slot.section_id == "competencies"
            and str(row.get(COMPETENCY_SKILL_SENIORITY_KEY) or "") == SKILL_SENIORITY_TIER_EXECUTIVE
            and float(row.get("target_alignment_score") or 0.0) >= coverage_alignment_floor_by_slot[slot.slot_id]
        )

    def _outside_category_field(row: Mapping[str, Any], slot: _Slot) -> int:
        """1 for a competencies row whose skill reaches the slot's category only through a bound root,
        or whose home category is another category of this section."""
        if slot.section_id != "competencies":
            return 0
        bundle_id = str(row.get("competency_bundle_id") or "")
        if not bundle_id:
            return 0
        from apps_rg.runtime.sections.competency_term_slots import competency_bundle_fit

        return competency_bundle_fit(bundle_id, str(row.get("skill_id") or ""), competencies_bundle_slot_counts)

    def _defers_to_executive_term(row: Mapping[str, Any], slot: _Slot) -> int:
        """1 for a competencies row ranked behind competitive confirmed-executive rows; 0 otherwise.

        With no confirmed tag in the graph every competencies row gets 1, so the ranking is unchanged.
        """
        if slot.section_id != "competencies":
            return 0
        return 0 if _is_competitive_executive_row(row, slot) else 1

    def pending_jd_requirements(slot: _Slot, rows: Sequence[Mapping[str, Any]]) -> tuple[frozenset[str], int, float]:
        """JD requirement lines in this competencies slot's reach that have no competencies pick yet.

        One pick per line: a line in reach with no pick makes its covering rows rank first, so the
        terms reach every line the slot can serve. Once each line in reach has a pick nothing is
        pending and the objective (alignment, then retrieval relevance) decides; a line that already
        has a pick never pulls a second one, so lines that many skills cover (often generic or trait
        lines) do not absorb the late picks. Only competitive rows (see
        COMPETENCIES_COVERAGE_ALIGNMENT_FLOOR) put a line in reach. Returns the pending ids, the
        number of lines in reach and the slot's alignment floor.
        """
        picked_lines: set[str] = set()
        for other in competencies_slots:
            picked = chosen.get(other.slot_id)
            if picked is not None:
                picked_lines.update(str(req) for req in picked.get("jd_requirement_ids") or ())
        alignment_floor = coverage_alignment_floor_by_slot[slot.slot_id]
        in_reach = {
            str(req)
            for row in rows
            if float(row.get("target_alignment_score") or 0.0) >= alignment_floor
            for req in row.get("jd_requirement_ids") or ()
        }
        return frozenset(in_reach - picked_lines), len(in_reach), alignment_floor

    def requirement_rank_similarity(
        row: Mapping[str, Any], pending: frozenset[str], alignment_floor: float
    ) -> float | None:
        """Similarity to the best pending requirement a competitive row covers (None otherwise)."""
        if float(row.get("target_alignment_score") or 0.0) < alignment_floor:
            return None
        sims = row.get("jd_requirement_similarities") or {}
        hits = [float(sims[req]) for req in pending if req in sims]
        return max(hits) if hits else None

    def occupy(row: Mapping[str, Any], slot: _Slot) -> None:
        if slot.section_id.endswith("_bullets"):
            used_section_result_figures[slot.section_id].update(_row_result_figures(row))
        root_id = str(row["root_id"])
        if slot.section_id in distinct_root_sections and root_id:
            used_section_roots[slot.section_id].add(root_id)
        if slot.section_id == "competencies" and root_id:
            competencies_root_counts[_competencies_root_key(slot, root_id)] += 1
        if slot.section_id == "competencies":
            competencies_theme_counts.update(_competencies_theme_keys(row))
            competencies_skill_counts[str(row["skill_id"])] += 1
            if _is_layout_slot(slot) and _is_hands_on_row(row):
                competencies_hands_on_counts[slot.competency_bundle_id] += 1
        if slot.counts_toward_global_uniqueness:
            scope = uniqueness_scope_for_section(slot.section_id)
            used_skills.add(f"{scope}|{row['skill_id']}")
            metric_id = str(row.get("metric_outcome_id") or "")
            signature = str(row.get("normalized_metric_signature") or "")
            if metric_id:
                used_metrics.add(metric_id)
            if signature:
                used_signatures.add(signature)
            for fp_tok in tuple(row.get("metric_fingerprint_tokens") or ()):
                used_fingerprint_tokens[fp_tok] += 1
            fact_counts[f"{scope}|{_fact_reuse_key(row)}"] += 1
            family_counts[f"{scope}|{row['source_family']}"] += 1

    def release(row: Mapping[str, Any], slot: _Slot) -> None:
        if slot.section_id.endswith("_bullets"):
            used_section_result_figures[slot.section_id].subtract(_row_result_figures(row))
        root_id = str(row["root_id"])
        if slot.section_id in distinct_root_sections and root_id:
            if root_id != slot.second_result_root_id:  # the claim that required it still holds it
                used_section_roots[slot.section_id].discard(root_id)
        if slot.section_id == "competencies" and root_id:
            competencies_root_counts[_competencies_root_key(slot, root_id)] -= 1
        if slot.section_id == "competencies":
            competencies_theme_counts.subtract(_competencies_theme_keys(row))
            competencies_skill_counts[str(row["skill_id"])] -= 1
            if _is_layout_slot(slot) and _is_hands_on_row(row):
                competencies_hands_on_counts[slot.competency_bundle_id] -= 1
        if slot.counts_toward_global_uniqueness:
            scope = uniqueness_scope_for_section(slot.section_id)
            used_skills.remove(f"{scope}|{row['skill_id']}")
            metric_id = str(row.get("metric_outcome_id") or "")
            signature = str(row.get("normalized_metric_signature") or "")
            if metric_id:
                used_metrics.remove(metric_id)
            if signature:
                used_signatures.remove(signature)
            for fp_tok in tuple(row.get("metric_fingerprint_tokens") or ()):
                used_fingerprint_tokens[fp_tok] -= 1
                if used_fingerprint_tokens[fp_tok] <= 0:
                    del used_fingerprint_tokens[fp_tok]
            fact_counts[f"{scope}|{_fact_reuse_key(row)}"] -= 1
            family_counts[f"{scope}|{row['source_family']}"] -= 1

    def has_feasible_row(slot: _Slot) -> bool:
        return any(_is_row_feasible(row, slot) for row in eligible_by_slot[slot.slot_id])

    def can_resolve(slot: _Slot) -> bool:
        """A required slot can still be resolved: some row fits, or the seniority layout may drop it."""
        return has_feasible_row(slot) or _may_drop_layout_slot(slot)

    def count_feasible_rows(slot: _Slot) -> int:
        return sum(1 for row in eligible_by_slot[slot.slot_id] if _is_row_feasible(row, slot))

    def other_employer_needs_figure(slot: _Slot, fps: frozenset[str] | set[str]) -> bool:
        """Another employer's work has only this figure to state, and an open bullet can still state it.

        Leaving the figure to work that is not picked would drop it from the resume.
        """
        return bullets_leave_figures and any(
            other_rid not in unfigured_metric_roots
            and bool(fps & other_fps)
            and any(
                other.slot_id not in chosen
                and bool(fps & set(row.get("metric_fingerprint_tokens") or ()))
                and _is_row_feasible(row, other)
                for other, row in figured_bullet_rows_by_root[other_rid]
                if other.employer_lane == lane
            )
            for lane, root_fps in sole_fps_by_lane_root.items()
            if lane != slot.employer_lane
            for other_rid, other_fps in root_fps.items()
        )

    def restore_unstated_figures() -> None:
        """A bullet that left a figure to other work takes it back when no picked bullet states it.

        The bullet changes only to the row it would have ranked first had it not left the figure, and
        only when that row keeps every figure the bullet already states.
        """
        nonlocal bullets_leave_figures
        bullets_leave_figures = False
        for slot in required_slots:
            row = chosen.get(slot.slot_id)
            if row is None or not slot.section_id.endswith("_bullets"):
                continue
            stated = set(row.get("metric_fingerprint_tokens") or ())
            left_to_others = {
                fp
                for lane, root_fps in sole_fps_by_lane_root.items()
                if lane != slot.employer_lane
                for other_rid, other_fps in root_fps.items()
                if other_rid not in unfigured_metric_roots
                for fp in other_fps
                if not used_fingerprint_tokens[fp]
            }
            if not left_to_others:
                continue
            release(row, slot)
            best = next(iter(feasible_rows(slot)[0]), None)
            best_figures = set((best or {}).get("metric_fingerprint_tokens") or ())
            if (
                best is not None
                and stated <= best_figures
                and left_to_others & best_figures
                # A real result only: "BCBS 239" carries digits but is a rule's name.
                and is_quantified_metric_outcome_text(str(best.get("metric_text") or ""))
            ):
                row = chosen[slot.slot_id] = best
            occupy(row, slot)

    def feasible_rows(slot: _Slot) -> tuple[list[dict[str, Any]], frozenset[str], int]:
        rows: list[dict[str, Any]] = [
            row for row in eligible_by_slot[slot.slot_id] if _is_row_feasible(row, slot)
        ]
        pending, lines_in_reach, alignment_floor = (
            pending_jd_requirements(slot, rows) if slot.section_id == "competencies" else (frozenset(), 0, 0.0)
        )

        exec_roots = used_section_roots.get("executive_summary", set())
        is_bullet_section = slot.section_id.endswith("_bullets")
        has_lane_metric_headroom = (
            not slot.employer_lane
            or len(quantified_roots_by_lane.get(slot.employer_lane, set()))
            > bullet_slot_counts_by_lane.get(slot.employer_lane, 0) + 1
        )
        is_metric_preferred_section = is_bullet_section or (
            slot.section_id == "executive_summary"
            and (slot.metric_required or has_lane_metric_headroom)
        )
        prefer_non_exec = is_bullet_section and not slot.required_root_id and any(str(r.get("root_id") or "") not in exec_roots for r in rows)
        max_non_exec_align = max(
            (float(r.get("target_alignment_score") or 0.0) for r in rows if str(r.get("root_id") or "") not in exec_roots),
            default=0.0,
        )
        lane_sole_fps = sole_fingerprints_by_lane.get(slot.employer_lane, set())
        lane_root_sole_fps = sole_fps_by_lane_root.get(slot.employer_lane, {})
        lane_multi_roots = multi_option_roots_by_lane.get(slot.employer_lane, set())
        leadership_alignment = leadership_alignment_by_root.get(slot.leadership_root_id, 0.0)

        def _states_a_setting(r: Mapping[str, Any]) -> bool:
            return is_bullet_section and states_only_configured_shares(str(r.get("metric_text") or ""))

        def _collides_with_other_root_sole_fp(r: Mapping[str, Any]) -> bool:
            rid = str(r.get("root_id") or "")
            r_fps = set(r.get("metric_fingerprint_tokens") or ())
            if not r_fps:
                return False
            if slot.section_id == "executive_summary":
                if slot.employer_lane:
                    return bool(r_fps & lane_sole_fps)
                # The summary's writer is not shown a figure no approved claim states, so an open claim that takes
                # such a row takes the figure out of the resume. Only work that fits the posting at least as well as
                # the leadership claim is worth that; other work leaves the figure to a bullet, which can state it.
                if (
                    str(r.get("metric_outcome_id") or "") in slot.masked_figure_metric_ids
                    and rid in figured_bullet_rows_by_root
                    and float(r.get("target_alignment_score") or 0.0) < leadership_alignment
                ):
                    return True
                # A claim open to several roles leaves another employer's bullets their only achieved figure.
                own_lane = str(r.get("employer_lane") or "")
                return any(
                    r_fps & other_fps
                    for lane, root_fps in sole_fps_by_lane_root.items()
                    if lane != own_lane
                    for other_rid, other_fps in root_fps.items()
                    if other_rid not in setting_only_roots
                )
            # A share that is only a setting of what was built (a confidence margin) leaves the figure to
            # another employer's achieved result.
            if _states_a_setting(r) and other_employer_needs_figure(slot, r_fps):
                return True
            # Work that can also state a result without a figure leaves the figure to another employer's
            # work that has nothing else to state.
            if rid in unfigured_metric_roots and other_employer_needs_figure(slot, r_fps):
                return True
            if rid not in lane_multi_roots:
                return False
            own_req = set(lane_root_sole_fps.get(rid) or ())
            extra_fps = r_fps - own_req
            if not extra_fps:
                return False
            # A figure is stated once in the whole resume, so taking another employer's only figure
            # leaves that employer's bullet with none.
            return any(
                other_rid != rid and bool(extra_fps & other_fps) for other_rid, other_fps in lane_root_sole_fps.items()
            ) or other_employer_needs_figure(slot, extra_fps)

        mandate_alignment_floor = (
            EXEC_SUMMARY_MANDATE_ALIGNMENT_FLOOR
            * max((float(r.get("target_alignment_score") or 0.0) for r in rows), default=0.0)
            if slot.mandate_alignment_first and not slot.metric_required
            else None
        )

        def _below_mandate_floor(r: Mapping[str, Any]) -> int:
            if mandate_alignment_floor is None or mandate_alignment_floor <= 0.0:
                return 0
            return 1 if float(r.get("target_alignment_score") or 0.0) < mandate_alignment_floor else 0

        rank_similarity = {
            str(row["candidate_id"]): requirement_rank_similarity(row, pending, alignment_floor) for row in rows
        } if pending else {}
        # A repeated result yields only to a new-result row of comparable fit: the best new-result row
        # must reach RESULT_REPEAT_MIN_ALIGNMENT_SHARE of the repeating row's alignment.
        best_new_result_alignment = max(
            (float(r.get("target_alignment_score") or 0.0) for r in rows if not _repeats_section_result(r, slot)),
            default=0.0,
        )

        def _defers_repeated_result(r: Mapping[str, Any]) -> int:
            if not _repeats_section_result(r, slot):
                return 0
            own = float(r.get("target_alignment_score") or 0.0)
            return 1 if best_new_result_alignment >= RESULT_REPEAT_MIN_ALIGNMENT_SHARE * own else 0

        rows.sort(
            key=lambda row: (
                # Competencies: a term that would give a theme a third term, or repeat the meaning
                # of a picked term, comes last (see COMPETENCIES_MAX_TERMS_PER_THEME and
                # COMPETENCIES_MAX_TERMS_PER_MEANING); one that does both comes after either.
                _breaks_competencies_theme_cap(row, slot) + _repeats_competencies_meaning(row, slot),
                # Competencies: a term in the category's own field comes before one that reaches the
                # category only through a bound root or whose home is another category shown here
                # (a preference: the category keeps its floor).
                _outside_category_field(row, slot),
                # Bullets: a row that would tell a result another bullet already tells comes after
                # rows that add a new one (a preference, so no section becomes unsatisfiable).
                _defers_repeated_result(row),
                # Competencies: a competitive term the operator confirmed as an executive capability
                # comes before hands-on and untagged terms (COMPETENCIES_SENIORITY_PREFERENCE_POLICY).
                _defers_to_executive_term(row, slot),
                # Competencies: a competitive term that covers a JD requirement line with no pick yet
                # comes first; inside the objective it is then ranked by its similarity to that line.
                0 if (not pending or rank_similarity.get(str(row["candidate_id"])) is not None) else 1,
                _completes_one_mechanism_category(row, slot),
                1 if (slot.section_id == "headline" and str(row.get("skill_id") or "") in {"skill_risk_three_lines_of_defense", "skill_p2_tech_adoption_derisking"}) else 0,
                1
                if (
                    prefer_non_exec
                    and str(row.get("root_id") or "") in exec_roots
                    and not (
                        slot.section_id == "ibm_bullets"
                        and str(row.get("root_id") or "") == "reb_ibm_aws_alliance_partner_cosell_gtm"
                    )
                )
                else 0,
                1
                if (
                    (not slot.metric_required or str(row.get("root_id") or "") in lane_multi_roots or _states_a_setting(row))
                    and _collides_with_other_root_sole_fp(row)
                )
                else 0,
                _below_mandate_floor(row),
                0 if (
                    not (
                        is_metric_preferred_section
                        and (
                            slot.metric_required
                            or not is_bullet_section
                        )
                    )
                    or (
                        bool(row.get("metric_outcome_id"))
                        and (
                            is_quantified_metric_outcome_text(str(row.get("metric_text") or ""))
                            or (slot.section_id == "executive_summary" and not slot.metric_required and bool(lane_sole_fps))
                        )
                    )
                    or (
                        slot.section_id == "executive_summary"
                        and not slot.metric_required
                        and bool(lane_sole_fps)
                    )
                ) else 1,
                # Competencies rank on the objective (mandate alignment); per-root caps carry
                # their diversity instead of fact spreading, which preferred unused off-mandate facts.
                0 if (is_bullet_section or slot.section_id == "competencies") else fact_counts[f"whole_resume|{_fact_reuse_key(row)}"],
                *_candidate_sort_key(row, jd_requirement_similarity=rank_similarity.get(str(row["candidate_id"]))),
                fact_counts[f"whole_resume|{_fact_reuse_key(row)}"] if is_bullet_section else 0,
            )
        )
        return rows, pending, lines_in_reach

    def gap_fill_options(slot: _Slot) -> tuple[list[tuple[dict[str, Any], dict[str, Any]]], dict[str, Any]]:
        """The ranked rows that may fill an optional gap-fill slot, and the decision if it is dropped.

        The search resolves the slot as soon as its section's required slots are chosen, so the
        summary's fourth claim still precedes lower-priority sections. It tries these rows in order
        and drops the slot last, so the slot never displaces a required pick.

        A row qualifies when it is feasible under every hard constraint, comes from an employer lane
        and a role episode that none of the section's required picks uses, and either:

        - names a credential the slot carries from the mandate route that no required pick names.
          The route elevates a credential only when the JD asks for it, and the section's X2
          credential gate then requires the summary to surface it, so this claim is not optional and
          takes no alignment floor; or
        - states an approved result (``row_states_result``: the summary's writer has to state one in
          every sentence, so work without one gives it a claim it can only fail or invent), and
          covers a JD requirement line the required picks leave uncovered, with target alignment at
          least EXEC_SUMMARY_MANDATE_ALIGNMENT_FLOOR of the mean alignment of the section's required
          picks. The mean, not the weakest pick, is the reference: a required pick can be held for a
          structural reason (the leadership-scale claim) rather than for alignment.

        Qualifying rows rank credential rows first, then by similarity to the uncovered line, then
        by the objective.
        """
        decision: dict[str, Any] = {
            "slot_id": slot.slot_id,
            "section_id": slot.section_id,
            "fill_rule": slot.fill_rule,
            "policy": JD_REQUIREMENT_GAP_FILL_POLICY,
        }
        picks = [
            chosen[other.slot_id]
            for other in required_slots
            if other.section_id == slot.section_id and other.slot_id in chosen
        ]
        if slot.fill_rule != JD_REQUIREMENT_GAP_FILL_RULE:
            decision.update(decision="dropped", reason="unsupported_fill_rule")
            return [], decision
        if not picks:
            decision.update(decision="dropped", reason="no_required_pick_in_section")
            return [], decision
        pick_alignments = [round(float(pick.get("target_alignment_score") or 0.0), 6) for pick in picks]
        reference = round(sum(pick_alignments) / len(pick_alignments), 6)
        floor = round(EXEC_SUMMARY_MANDATE_ALIGNMENT_FLOOR * reference, 6)
        used_lanes = {str(pick.get("employer_lane") or "") for pick in picks}
        used_roots = {str(pick.get("root_id") or "") for pick in picks}
        covered_lines = {str(req) for pick in picks for req in pick.get("jd_requirement_ids") or ()}
        carried = {cid for pick in picks for cid in credential_ids_named_by_row(pick, slot.gap_fill_credential_ids)}
        uncovered_credentials = [cid for cid in slot.gap_fill_credential_ids if cid not in carried]
        section_rows = [
            row for other in slots if other.section_id == slot.section_id for row in eligible_by_slot[other.slot_id]
        ]
        coverage_active = any("jd_requirement_ids" in row for row in section_rows)
        uncovered_lines = sorted(
            {str(req) for row in section_rows for req in row.get("jd_requirement_ids") or ()} - covered_lines
        )
        decision.update(
            required_pick_alignments=pick_alignments,
            reference_alignment=reference,
            alignment_floor_fraction=EXEC_SUMMARY_MANDATE_ALIGNMENT_FLOOR,
            alignment_floor=floor,
            used_employer_lanes=sorted(used_lanes),
            used_root_ids=sorted(used_roots),
            requirement_coverage_active=coverage_active,
            required_pick_requirement_ids=sorted(covered_lines),
            uncovered_requirement_ids=uncovered_lines,
            elevated_credential_ids=list(slot.gap_fill_credential_ids),
            uncovered_credential_ids=uncovered_credentials,
        )
        funnel = {"eligible": len(eligible_by_slot[slot.slot_id]), "feasible": 0, "unused_lane_and_root": 0,
                  "covers_uncovered_requirement": 0, "carries_uncovered_credential": 0, "clears_alignment_floor": 0,
                  "states_a_result": 0}
        qualifying: list[tuple[dict[str, Any], dict[str, float], list[str]]] = []
        strongest_below_floor: dict[str, Any] | None = None
        without_result: dict[str, dict[str, Any]] = {}
        for row in eligible_by_slot[slot.slot_id]:
            if not _is_row_feasible(row, slot):
                continue
            funnel["feasible"] += 1
            if str(row.get("employer_lane") or "") in used_lanes or str(row.get("root_id") or "") in used_roots:
                continue
            funnel["unused_lane_and_root"] += 1
            gap_lines = {
                str(req): round(float(sim), 6)
                for req, sim in (row.get("jd_requirement_similarities") or {}).items()
                if str(req) not in covered_lines
            }
            gap_credentials = credential_ids_named_by_row(row, uncovered_credentials)
            if not gap_lines and not gap_credentials:
                continue
            funnel["covers_uncovered_requirement"] += 1
            if gap_credentials:
                funnel["carries_uncovered_credential"] += 1
                qualifying.append((row, gap_lines, gap_credentials))
                continue
            alignment = round(float(row.get("target_alignment_score") or 0.0), 6)
            if alignment < floor:
                if strongest_below_floor is None or alignment > strongest_below_floor["target_alignment_score"]:
                    strongest_below_floor = {
                        "candidate_id": str(row["candidate_id"]),
                        "root_id": str(row.get("root_id") or ""),
                        "skill_id": str(row.get("skill_id") or ""),
                        "target_alignment_score": alignment,
                    }
                continue
            funnel["clears_alignment_floor"] += 1
            if not row_states_result(row):
                root_id = str(row.get("root_id") or "")
                refused = without_result.setdefault(
                    root_id,
                    {
                        "root_id": root_id,
                        "employer_lane": str(row.get("employer_lane") or ""),
                        "requirement_similarity": 0.0,
                        "requirement_ids": [],
                    },
                )
                refused["requirement_similarity"] = max(refused["requirement_similarity"], *gap_lines.values())
                refused["requirement_ids"] = sorted({*refused["requirement_ids"], *gap_lines})
                continue
            funnel["states_a_result"] += 1
            qualifying.append((row, gap_lines, gap_credentials))
        decision["candidate_funnel"] = funnel
        if strongest_below_floor is not None:
            decision["strongest_candidate_below_floor"] = strongest_below_floor
        if without_result:
            decision["refused_without_a_stated_result"] = sorted(
                without_result.values(), key=lambda item: (-item["requirement_similarity"], item["root_id"])
            )
        if qualifying:
            # Reached only when every qualifying row would leave a required slot without a candidate.
            reason = "every_qualifying_candidate_blocks_a_required_slot"
        elif not coverage_active and not uncovered_credentials:
            reason = "requirement_coverage_unavailable"
        elif not uncovered_lines and not uncovered_credentials:
            reason = "required_picks_cover_every_requirement"
        elif not funnel["feasible"]:
            reason = "no_feasible_candidate"
        elif not funnel["unused_lane_and_root"]:
            reason = "every_candidate_shares_a_used_lane_or_root"
        elif not funnel["covers_uncovered_requirement"]:
            reason = "no_candidate_covers_an_uncovered_requirement"
        elif not funnel["clears_alignment_floor"]:
            reason = "no_candidate_clears_alignment_floor"
        else:
            reason = "no_candidate_states_a_result"
        dropped = {**decision, "decision": "dropped", "reason": reason}
        qualifying.sort(
            key=lambda item: (
                0 if item[2] else 1,
                -max(item[1].values(), default=0.0),
                *_candidate_sort_key(item[0]),
            )
        )
        options = [
            (
                row,
                {
                    **decision,
                    "decision": "filled",
                    "reason": "covers_uncovered_credential" if gap_credentials else "covers_uncovered_jd_requirement",
                    "alignment_floor_applied": not gap_credentials,
                    "qualifying_rank": rank,
                    "candidate_id": str(row["candidate_id"]),
                    "root_id": str(row.get("root_id") or ""),
                    "employer_lane": str(row.get("employer_lane") or ""),
                    "target_alignment_score": round(float(row.get("target_alignment_score") or 0.0), 6),
                    "covered_uncovered_requirement_ids": sorted(gap_lines),
                    "covered_uncovered_credential_ids": gap_credentials,
                    "requirement_similarity": max(gap_lines.values()) if gap_lines else 0.0,
                },
            )
            for rank, (row, gap_lines, gap_credentials) in enumerate(qualifying, start=1)
        ]
        return options, dropped

    def fill_second_results() -> None:
        """After the search, let a dropped optional slot tell a second approved figure of the role episode it
        names (``second_result_root_id``): one that episode's claim text and picks do not state.

        It runs once every required slot has its pick and takes only a row that still fits every hard
        constraint, so it costs no search and never changes another pick.
        """
        for slot in optional_slots:
            if slot.slot_id in optional_chosen or not slot.second_result_root_id:
                continue
            told = [
                pick
                for other in required_slots
                if other.section_id == slot.section_id
                and (pick := chosen.get(other.slot_id)) is not None
                and str(pick.get("root_id") or "") == slot.second_result_root_id
            ]
            if not told:
                continue
            stated = set().union(
                *(executive_summary_measured_results(str(pick.get(key) or "")) for pick in told for key in ("metric_text", "root_claim_text"))
            )
            row = next(
                (
                    row
                    for row in sorted(eligible_by_slot[slot.slot_id], key=_candidate_sort_key)
                    if str(row.get("root_id") or "") == slot.second_result_root_id
                    and _is_row_feasible(row, slot)
                    and executive_summary_measured_results(str(row.get("metric_text") or "")) - stated
                ),
                None,
            )
            if row is None:
                continue
            occupy(row, slot)
            optional_chosen[slot.slot_id] = row
            optional_decisions[slot.slot_id] = {
                **optional_decisions[slot.slot_id],
                "decision": "filled",
                "reason": SECOND_RESULT_FILL_REASON,
                "candidate_id": str(row["candidate_id"]),
                "root_id": slot.second_result_root_id,
                "employer_lane": str(row.get("employer_lane") or ""),
                "metric_outcome_id": str(row.get("metric_outcome_id") or ""),
            }

    def resolve_ready_optional_slot() -> bool | None:
        """Branch on the first optional slot whose section's required slots are all chosen.

        Returns None when no optional slot is ready; otherwise the outcome of the search below it.
        """
        ready = next(
            (
                slot
                for slot in optional_slots
                if slot.slot_id not in optional_decisions
                and all(
                    other.slot_id in chosen or other.slot_id in seniority_layout_dropped
                    for other in required_slots
                    if other.section_id == slot.section_id
                )
            ),
            None,
        )
        if ready is None:
            return None
        options, dropped = gap_fill_options(ready)
        for row, decision in options:
            optional_chosen[ready.slot_id] = row
            optional_decisions[ready.slot_id] = decision
            occupy(row, ready)
            if all(
                can_resolve(other)
                for other in required_slots
                if other.slot_id not in chosen and other.slot_id not in seniority_layout_dropped
            ) and search():
                return True
            release(row, ready)
            del optional_chosen[ready.slot_id]
            del optional_decisions[ready.slot_id]
        optional_decisions[ready.slot_id] = dropped
        if search():
            return True
        del optional_decisions[ready.slot_id]
        return False

    def drop_layout_slot(slot: _Slot) -> bool:
        """Drop a slot whose category holds its hands-on term and stays at its term floor
        (COMPETENCIES_SENIORITY_LAYOUT_POLICY)."""
        if not _may_drop_layout_slot(slot):
            return False
        seniority_layout_dropped.add(slot.slot_id)
        layout_dropped_per_category[slot.competency_bundle_id] += 1
        if search():
            return True
        layout_dropped_per_category[slot.competency_bundle_id] -= 1
        seniority_layout_dropped.discard(slot.slot_id)
        return False

    def category_floor_reachable(bundle_id: str, *, waive_cap: bool) -> tuple[bool, int]:
        """Can the layout category alone fill its term floor from the empty state?

        Uses the solver's own row feasibility (skill uniqueness, per-root cap, fact reuse and, unless
        ``waive_cap``, the hands-on cap). Returns (reachable, steps); a check that runs out of
        COMPETENCIES_CATEGORY_FLOOR_CHECK_MAX_STEPS counts as reachable, so the full search decides.
        """
        nonlocal hands_on_cap_waived
        bundle_slots = [slot for slot in required_slots if _is_layout_slot(slot) and slot.competency_bundle_id == bundle_id]
        need = layout_category_floor[bundle_id]
        steps = 0

        def fill(index: int, filled: int) -> bool:
            nonlocal steps
            if filled >= need or steps > COMPETENCIES_CATEGORY_FLOOR_CHECK_MAX_STEPS:
                return True
            if filled + len(bundle_slots) - index < need:
                return False
            slot = bundle_slots[index]
            for row in eligible_by_slot[slot.slot_id]:
                if not _is_row_feasible(row, slot):
                    continue
                steps += 1
                occupy(row, slot)
                reached = fill(index + 1, filled + 1)
                release(row, slot)
                if reached:
                    return True
            return fill(index + 1, filled)

        hands_on_cap_waived = waive_cap
        try:
            reachable = fill(0, 0)
        finally:
            hands_on_cap_waived = False
        return reachable, steps

    def drop_categories_below_floor() -> None:
        """Drop, before the search, each layout category the hands-on cap keeps below its term floor."""
        for bundle_id in sorted(layout_category_planned):
            floor = layout_category_floor[bundle_id]
            if floor <= COMPETENCY_HANDS_ON_TERMS_PER_EXECUTIVE_CATEGORY:
                continue
            capped, capped_steps = category_floor_reachable(bundle_id, waive_cap=False)
            if capped:
                continue
            uncapped, uncapped_steps = category_floor_reachable(bundle_id, waive_cap=True)
            if not uncapped:
                # The pool cannot fill the category even without the cap: the search fails as before.
                continue
            seniority_layout_dropped_categories[bundle_id] = {
                "competency_bundle_id": bundle_id,
                "term_floor": floor,
                "planned_slot_count": layout_category_planned[bundle_id],
                "reason": "category_floor_unreachable_under_hands_on_cap",
                "floor_check_steps": capped_steps + uncapped_steps,
            }
        competencies_categories = {
            slot.competency_bundle_id for slot in required_slots if slot.section_id == "competencies" and slot.competency_bundle_id
        }
        kept = len(competencies_categories) - len(seniority_layout_dropped_categories)
        if seniority_layout_dropped_categories and kept < MIN_CATEGORY_COUNT:
            receipt = _constraint_receipt(
                slots=slots,
                eligible_by_slot=eligible_by_slot,
                reason="competencies_category_floor_unreachable_under_hands_on_cap",
            )
            receipt["unsatisfied_constraints"] = ["competencies_category_term_floor", "competencies_min_category_count"]
            receipt["competencies_seniority_layout"] = {
                "policy": COMPETENCIES_SENIORITY_LAYOUT_POLICY,
                "categories_below_floor": [seniority_layout_dropped_categories[b] for b in sorted(seniority_layout_dropped_categories)],
                "planned_category_count": len(competencies_categories),
                "min_category_count": MIN_CATEGORY_COUNT,
            }
            raise ResumeGraphAllocationError(
                "resume graph allocation unsatisfied: competencies categories below their term floor under the "
                f"hands-on cap would leave {kept} categories (minimum {MIN_CATEGORY_COUNT})",
                receipt=receipt,
            )
        for slot in required_slots:
            if _is_layout_slot(slot) and slot.competency_bundle_id in seniority_layout_dropped_categories:
                seniority_layout_dropped.add(slot.slot_id)
                layout_dropped_per_category[slot.competency_bundle_id] += 1

    def search() -> bool:
        nonlocal search_states, budget_exhausted
        optional_outcome = resolve_ready_optional_slot()
        if optional_outcome is not None:
            return optional_outcome
        if len(chosen) + len(seniority_layout_dropped) == len(required_slots):
            return True
        search_states += 1
        if search_states > max_search_states:
            budget_exhausted = True
            return False
        unresolved = [
            slot for slot in required_slots if slot.slot_id not in chosen and slot.slot_id not in seniority_layout_dropped
        ]
        ranked = [(count_feasible_rows(slot), slot) for slot in unresolved]
        ranked.sort(key=lambda pair: (0 if pair[0] <= 1 else 1, slot_priority_tier(pair[1]), pair[0], pair[1].slot_id))
        row_count, slot = ranked[0]
        if row_count == 0:
            return drop_layout_slot(slot)
        rows, pending, lines_in_reach = feasible_rows(slot)
        for row in rows:
            chosen[slot.slot_id] = row
            if slot.section_id == "competencies" and "jd_requirement_ids" in row:
                covered = sorted({str(req) for req in row.get("jd_requirement_ids") or ()})
                covered_pending = sorted(pending.intersection(covered))
                if covered_pending:
                    basis = "covers_pending_jd_requirement"
                elif pending:
                    basis = "pending_requirement_rows_infeasible"
                elif lines_in_reach:
                    basis = "every_requirement_in_reach_has_a_pick"
                else:
                    basis = "no_competitive_requirement_in_reach"
                requirement_decisions[slot.slot_id] = {
                    # 1 = the pick gave a line its first pick; 0 = the objective chose it.
                    "coverage_round": 1 if covered_pending else 0,
                    "covered_pending_requirement_ids": covered_pending,
                    # Every line the pick covers, whether or not the line already had a pick.
                    "covered_requirement_ids": covered,
                    "covers_requirement_line": bool(covered),
                    "pending_requirement_count": len(pending),
                    "requirements_in_reach_count": lines_in_reach,
                    "basis": basis,
                }
            occupy(row, slot)
            remaining_feasible = all(
                can_resolve(other)
                for other in unresolved
                if other.slot_id != slot.slot_id
            )
            if remaining_feasible and search():
                return True
            release(row, slot)
            requirement_decisions.pop(slot.slot_id, None)
            del chosen[slot.slot_id]
        # Under the seniority layout a slot whose category holds its hands-on term is dropped last.
        return drop_layout_slot(slot)

    if seniority_layout_active:
        drop_categories_below_floor()
    if not search():
        conflicting_resources = sorted(
            {
                "skill_id",
                *(
                    ["metric_outcome_id", "normalized_metric_signature"]
                    if any(slot.metric_required for slot in slots)
                    else []
                ),
                "fact_id_concentration",
                "source_family_concentration",
            }
        )
        receipt = _constraint_receipt(
            slots=slots,
            eligible_by_slot=eligible_by_slot,
            reason="search_budget_exhausted" if budget_exhausted else "hard_constraints_unsatisfied",
        )
        receipt["unsatisfied_constraints"] = conflicting_resources
        receipt["search_states"] = search_states
        receipt["max_search_states"] = max_search_states
        if seniority_layout_active:
            receipt["competencies_seniority_layout"] = {
                "policy": COMPETENCIES_SENIORITY_LAYOUT_POLICY,
                "category_term_floors": dict(sorted(layout_category_floor.items())),
                "dropped_category_bundle_ids": sorted(seniority_layout_dropped_categories),
            }
        raise ResumeGraphAllocationError(
            "resume graph allocation unsatisfied: " + ", ".join(conflicting_resources),
            receipt=receipt,
        )

    # Bullets take their figures first: the summary's second result is only a figure no other pick states.
    restore_unstated_figures()
    fill_second_results()
    optional_slot_decisions = [optional_decisions[slot.slot_id] for slot in optional_slots]
    # The fourth summary claim a partnerships role spends on the leadership episode is decided with its slot.
    optional_slot_decisions += [
        {
            "slot_id": slot.slot_id,
            "section_id": slot.section_id,
            "fill_rule": slot.fill_rule,
            "decision": "filled",
            "reason": slot.fill_rule,
            "candidate_id": str(chosen[slot.slot_id]["candidate_id"]),
            "root_id": str(chosen[slot.slot_id].get("root_id") or ""),
            "employer_lane": str(chosen[slot.slot_id].get("employer_lane") or ""),
        }
        for slot in required_slots
        if slot.fill_rule == LEADERSHIP_FOURTH_CLAIM_RULE and slot.slot_id in chosen
    ]
    for slot in optional_slots:
        if slot.slot_id in optional_chosen:
            chosen[slot.slot_id] = optional_chosen[slot.slot_id]
            requirement_decisions[slot.slot_id] = optional_decisions[slot.slot_id]
    dropped_slot_reasons = {
        str(row["slot_id"]): str(row["reason"]) for row in optional_slot_decisions if row.get("decision") == "dropped"
    }
    allocated_slots = [slot for slot in slots if slot.slot_id in chosen]

    assignments = []
    for slot in allocated_slots:
        selected = dict(chosen[slot.slot_id])
        selected.update(
            _selection_margin_receipt(selected, eligible_by_slot[slot.slot_id])
        )
        if slot.slot_id in requirement_decisions:
            selected["jd_requirement_decision"] = dict(requirement_decisions[slot.slot_id])
        assignments.append(_assignment_view(selected, slot=slot))
    selected_candidate_ids = {str(row["candidate_id"]) for row in assignments}
    candidate_decisions = list(predecisions)
    for slot in slots:
        for row in eligible_by_slot[slot.slot_id]:
            selected = str(row["candidate_id"]) in selected_candidate_ids
            if selected:
                reason_codes = ["selected_by_global_allocation"]
            elif slot.slot_id in dropped_slot_reasons:
                reason_codes = ["optional_slot_dropped", dropped_slot_reasons[slot.slot_id]]
            elif slot.competency_bundle_id in seniority_layout_dropped_categories and slot.slot_id in seniority_layout_dropped:
                reason_codes = ["seniority_layout_category_dropped", "category_floor_unreachable_under_hands_on_cap"]
            elif slot.slot_id in seniority_layout_dropped:
                reason_codes = ["seniority_layout_slot_dropped", "category_holds_its_hands_on_term_no_executive_row_fits"]
            else:
                reason_codes = ["global_constraint_or_objective_not_selected"]
            candidate_decisions.append(
                {
                    "candidate_id": str(row["candidate_id"]),
                    "section_id": slot.section_id,
                    "claim_unit_id": slot.slot_id,
                    "decision": "selected" if selected else "rejected",
                    "reason_codes": reason_codes,
                }
            )
    candidate_decisions.sort(
        key=lambda row: (
            str(row.get("section_id") or ""),
            str(row.get("claim_unit_id") or ""),
            str(row.get("candidate_id") or ""),
        )
    )
    uniqueness = _validate_assignment_uniqueness(assignments)
    if uniqueness["pass"] is not True:
        raise AssertionError("allocator emitted a resource-reuse violation")
    section_counts = Counter(str(row["section_id"]) for row in assignments)
    # A dropped optional slot, and a slot the seniority layout dropped, is not owed an assignment.
    required_counts = Counter(
        slot.section_id
        for slot in slots
        if slot.slot_id not in dropped_slot_reasons and slot.slot_id not in seniority_layout_dropped
    )
    budget_receipt = {
        "schema_version": "resume_graph_allocation_budget_receipt_v1",
        "required_assignment_count_by_section": dict(sorted(required_counts.items())),
        "actual_assignment_count_by_section": dict(sorted(section_counts.items())),
        "dropped_optional_slot_ids": sorted(dropped_slot_reasons),
        "seniority_layout_dropped_slot_ids": sorted(seniority_layout_dropped),
        "seniority_layout_dropped_category_bundle_ids": sorted(seniority_layout_dropped_categories),
        "pass": section_counts == required_counts,
    }
    final_theme_counts: Counter[str] = Counter(
        key
        for slot in competencies_slots
        if slot.slot_id in chosen
        for key in _competencies_theme_keys(chosen[slot.slot_id])
    )
    competencies_picks = [(slot.slot_id, chosen[slot.slot_id]) for slot in competencies_slots if slot.slot_id in chosen]
    seniority_picks_by_tier: Counter[str] = Counter(
        str(row.get(COMPETENCY_SKILL_SENIORITY_KEY) or "") or "untagged" for _slot_id, row in competencies_picks
    )
    # A competencies slot that took a hands-on or untagged term: either no competitive executive row
    # was in its pool, or every such row was infeasible or ranked behind by the theme and meaning caps.
    seniority_fallback_slots: list[dict[str, Any]] = []
    for slot in competencies_slots:
        picked = chosen.get(slot.slot_id)
        if picked is None or str(picked.get(COMPETENCY_SKILL_SENIORITY_KEY) or "") == SKILL_SENIORITY_TIER_EXECUTIVE:
            continue
        executive_alternatives = sorted(
            {str(row["skill_id"]) for row in eligible_by_slot[slot.slot_id] if _is_competitive_executive_row(row, slot)}
        )
        seniority_fallback_slots.append(
            {
                "slot_id": slot.slot_id,
                "picked_skill_id": str(picked["skill_id"]),
                "picked_tier": str(picked.get(COMPETENCY_SKILL_SENIORITY_KEY) or "") or "untagged",
                "reason": (
                    "competitive_executive_rows_infeasible_or_capped"
                    if executive_alternatives
                    else "no_competitive_executive_row_in_pool"
                ),
                "competitive_executive_skill_ids": executive_alternatives,
            }
        )
    layout_categories: list[dict[str, Any]] = []
    if seniority_layout_active:
        for bundle_id in dict.fromkeys(slot.competency_bundle_id for slot in competencies_slots if slot.competency_bundle_id):
            bundle_slots = [slot for slot in competencies_slots if slot.competency_bundle_id == bundle_id]
            bundle_tiers: Counter[str] = Counter(
                str(chosen[slot.slot_id].get(COMPETENCY_SKILL_SENIORITY_KEY) or "") or "untagged"
                for slot in bundle_slots
                if slot.slot_id in chosen
            )
            layout_categories.append(
                {
                    "competency_bundle_id": bundle_id,
                    "planned_slot_count": len(bundle_slots),
                    "filled_slot_count": sum(1 for slot in bundle_slots if slot.slot_id in chosen),
                    "picks_by_tier": dict(sorted(bundle_tiers.items())),
                    "dropped_slot_ids": sorted(slot.slot_id for slot in bundle_slots if slot.slot_id in seniority_layout_dropped),
                    "term_floor": layout_category_floor.get(bundle_id, 0),
                    "category_dropped": bundle_id in seniority_layout_dropped_categories,
                    "category_drop_reason": str(
                        (seniority_layout_dropped_categories.get(bundle_id) or {}).get("reason") or ""
                    ),
                }
            )
    relaxed_meaning_pairs = [
        {
            "skill_ids": sorted([str(left["skill_id"]), str(right["skill_id"])]),
            "slot_ids": [left_slot, right_slot],
        }
        for index, (left_slot, left) in enumerate(competencies_picks)
        for right_slot, right in competencies_picks[index + 1 :]
        if str(right["skill_id"]) in {str(skill) for skill in left.get(COMPETENCY_MEANING_NEIGHBORS_KEY) or ()}
    ]
    plan: dict[str, Any] = {
        "schema_version": ALLOCATION_PLAN_SCHEMA_VERSION,
        "allocation_scope": scope,
        "global_uniqueness_claimed": scope == WHOLE_RESUME_SCOPE,
        "graph_digest": str(graph_digest),
        "policy_digest": str(policy_digest),
        "section_plan_digests": dict(sorted((section_plan_digests or {}).items())),
        "representation_policy": dict(
            representation_policy
            or {
                "canonical_role_representation": "bullets",
                "narratives_are_derived_alternatives": True,
                "alternative_assignments_count_toward_global_uniqueness": False,
            }
        ),
        "assignments": assignments,
        "candidate_decisions": candidate_decisions,
        "solver_metadata": {
            "solver": "deterministic_mrv_constraint_search_v1",
            "stable_tie_break": "candidate_id_ascending",
            "objective_order": [
                "proof_strength_raw",
                "path_confidence_raw",
                "source_independence_score",
                "target_alignment_score",
                "embedding_similarity",
                "stable_candidate_id",
            ],
            "competencies_jd_requirement_preference": {
                "policy": JD_REQUIREMENT_SOLVER_PREFERENCE,
                "competitive_alignment_floor": COMPETENCIES_COVERAGE_ALIGNMENT_FLOOR,
                "similarity_rank_position": "after_source_independence_score_for_rows_covering_a_requirement_without_a_pick",
                "after_every_requirement_in_reach_has_a_pick": "objective_order",
            },
            "competencies_theme_cap": {
                "max_terms_per_theme": COMPETENCIES_MAX_TERMS_PER_THEME,
                "theme_keys": COMPETENCIES_THEME_KEYS,
                "rank_position": "first_competencies_preference_with_meaning_cap",
                "relaxed_themes": {
                    key: count
                    for key, count in sorted(final_theme_counts.items())
                    if count > COMPETENCIES_MAX_TERMS_PER_THEME
                },
            },
            "competencies_meaning_cap": {
                "max_terms_per_meaning": COMPETENCIES_MAX_TERMS_PER_MEANING,
                "similarity": COMPETENCY_MEANING_SIMILARITY,
                "similarity_floor": COMPETENCY_MEANING_SIMILARITY_FLOOR,
                "rank_position": "first_competencies_preference_with_theme_cap",
                "rows_annotated": any(
                    COMPETENCY_MEANING_NEIGHBORS_KEY in row
                    for slot in competencies_slots
                    for row in eligible_by_slot[slot.slot_id]
                ),
                "relaxed_pairs": relaxed_meaning_pairs,
            },
            "competencies_seniority_preference": {
                "policy": COMPETENCIES_SENIORITY_PREFERENCE_POLICY,
                "preferred_tier": SKILL_SENIORITY_TIER_EXECUTIVE,
                "tier_source": "operator_confirmed_ledger_tags_only",
                "rank_position": "after_theme_and_meaning_caps_before_jd_requirement_coverage",
                "competitive_alignment_floor": COMPETENCIES_COVERAGE_ALIGNMENT_FLOOR,
                "tagged_candidate_rows": seniority_tagged_rows,
                "active": seniority_tagged_rows > 0,
                "picks_by_tier": dict(sorted(seniority_picks_by_tier.items())),
                "slots_without_executive_pick": seniority_fallback_slots if seniority_tagged_rows else [],
            },
            "competencies_seniority_layout": {
                "policy": COMPETENCIES_SENIORITY_LAYOUT_POLICY,
                "layout": seniority_layout,
                "active": seniority_layout_active,
                "inactive_reason": (
                    ""
                    if seniority_layout_active
                    else ("role_level_sets_no_layout" if not seniority_layout else "no_confirmed_seniority_tag_in_pool")
                ),
                "max_hands_on_terms_per_category": COMPETENCY_HANDS_ON_TERMS_PER_EXECUTIVE_CATEGORY,
                "slot_drop_order": "after_every_feasible_row",
                "category_term_floor_rule": "x2_floor_of_governed_category_label",
                "min_category_count": MIN_CATEGORY_COUNT,
                "categories": layout_categories,
                "dropped_slot_ids": sorted(seniority_layout_dropped),
                "dropped_categories": [
                    seniority_layout_dropped_categories[bundle_id]
                    for bundle_id in sorted(seniority_layout_dropped_categories)
                ],
            },
            "optional_slot_policy": {
                "fill_rule": JD_REQUIREMENT_GAP_FILL_RULE,
                "policy": JD_REQUIREMENT_GAP_FILL_POLICY,
                "resolved_after_section_required_slots": True,
                "dropped_only_when_no_qualifying_row_fits": True,
                "alignment_floor_fraction": EXEC_SUMMARY_MANDATE_ALIGNMENT_FLOOR,
                "alignment_reference": "mean_target_alignment_of_the_section_required_picks",
                "alignment_floor_exempt": "row_names_an_uncovered_elevated_credential",
                "stated_result_required": True,
                "stated_result_exempt": "row_names_an_uncovered_elevated_credential",
                "rank": [
                    "covers_an_uncovered_elevated_credential",
                    "similarity_to_an_uncovered_requirement_line",
                    "objective_order",
                ],
            },
            "selection_margin_policy": (
                "signed_first_differing_lexicographic_component_vs_"
                "best_locally_eligible_rejected_v1"
            ),
            "search_states": search_states,
            "max_search_states": max_search_states,
            "max_candidates_per_slot": max_candidates_per_slot,
            "candidate_input_order_independent": True,
            "section_dispatch_order_independent": True,
        },
        "hard_constraints": {
            "skill_id_zero_reuse": True,
            "skill_id_zero_reuse_scopes": {
                "competencies": "within_section",
                "all_other_visible_sections": "whole_resume",
            },
            "max_source_family_uses_by_scope": dict(sorted(max_family_uses_by_scope.items())),
            "metric_outcome_id_zero_reuse": True,
            "normalized_metric_signature_zero_reuse": True,
            "max_fact_reuse": max_fact_reuse,
            "max_source_family_uses": max_family_uses,
            "employer_locality": True,
            "authority_pass_required": True,
            "complete_path_required": True,
        },
        "uniqueness_receipt": uniqueness,
        "budget_receipt": budget_receipt,
        "optional_slot_decisions": optional_slot_decisions,
        "candidate_conservation_receipt": {
            "candidate_count": len(candidate_decisions),
            "terminal_decision_count": sum(
                1 for row in candidate_decisions if row.get("decision") in {"selected", "rejected"}
            ),
            "pass": all(
                row.get("decision") in {"selected", "rejected"} for row in candidate_decisions
            ),
        },
        "durable_graph_state_mutated": False,
    }
    return finalize_resume_graph_allocation_plan(plan)


def _append_derived_narrative_assignments(
    plan: Mapping[str, Any],
    *,
    section_plans: Mapping[str, Mapping[str, Any]] | None = None,
) -> dict[str, Any]:
    out = dict(plan)
    assignments = [dict(row) for row in plan.get("assignments") or []]
    decisions = [dict(row) for row in plan.get("candidate_decisions") or []]
    for narrative_section, bullet_section in sorted(NARRATIVE_DERIVATION_POLICY.items()):
        upstream = [row for row in assignments if row.get("section_id") == bullet_section]
        derived_rows = select_disjoint_narrative_candidates(
            narrative_section=narrative_section,
            bullet_section=bullet_section,
            upstream_bullet_assignments=upstream,
            all_assignments=assignments,
            section_plans=section_plans,
        )
        for derived in derived_rows:
            assignments.append(derived)
            decisions.append(
                {
                    "candidate_id": derived["candidate_id"],
                    "section_id": narrative_section,
                    "claim_unit_id": derived["claim_unit_id"],
                    "decision": "selected",
                    "reason_codes": ["derived_alternative_from_frozen_bullet_allocation"],
                }
            )
    out["assignments"] = assignments
    out["candidate_decisions"] = sorted(
        decisions,
        key=lambda row: (
            str(row.get("section_id") or ""),
            str(row.get("claim_unit_id") or ""),
            str(row.get("candidate_id") or ""),
        ),
    )
    required = Counter(str(row.get("section_id") or "") for row in assignments)
    out["budget_receipt"] = {
        "schema_version": "resume_graph_allocation_budget_receipt_v1",
        "required_assignment_count_by_section": dict(sorted(required.items())),
        "actual_assignment_count_by_section": dict(sorted(required.items())),
        "dropped_optional_slot_ids": list((plan.get("budget_receipt") or {}).get("dropped_optional_slot_ids") or []),
        "seniority_layout_dropped_slot_ids": list(
            (plan.get("budget_receipt") or {}).get("seniority_layout_dropped_slot_ids") or []
        ),
        "seniority_layout_dropped_category_bundle_ids": list(
            (plan.get("budget_receipt") or {}).get("seniority_layout_dropped_category_bundle_ids") or []
        ),
        "pass": True,
    }
    out["candidate_conservation_receipt"] = {
        "candidate_count": len(out["candidate_decisions"]),
        "terminal_decision_count": len(out["candidate_decisions"]),
        "pass": True,
    }
    return finalize_resume_graph_allocation_plan(out)


def build_section_final_evidence_contracts(
    *,
    allocation_plan: Mapping[str, Any],
    section_plans: Mapping[str, Mapping[str, Any]],
) -> dict[str, dict[str, Any]]:
    failures = validate_resume_graph_allocation_plan(allocation_plan)
    if failures:
        raise ValueError("allocation plan invalid: " + ", ".join(failures))
    contracts: dict[str, dict[str, Any]] = {}
    for section_id in ALL_CLAIM_BEARING_SECTIONS:
        if section_id not in section_plans:
            continue
        source_plan = section_plans.get(section_id) or {}
        traversal = (
            source_plan.get("graph_traversal_receipt")
            if isinstance(source_plan.get("graph_traversal_receipt"), Mapping)
            else {}
        )
        assignments = [
            dict(row)
            for row in allocation_plan.get("assignments") or []
            if isinstance(row, Mapping) and row.get("section_id") == section_id
        ]
        derived_from = NARRATIVE_DERIVATION_POLICY.get(section_id, "")
        contract: dict[str, Any] = {
            "schema_version": "section_final_graph_evidence_contract_v1",
            "section_id": section_id,
            "allocation_scope": str(allocation_plan.get("allocation_scope") or ""),
            "allocation_plan_digest": str(
                allocation_plan.get("allocation_plan_digest") or ""
            ),
            "source_section_plan_id": str(source_plan.get("plan_id") or ""),
            "source_section_plan_digest": str(source_plan.get("plan_digest") or ""),
            "graph_digest": str(allocation_plan.get("graph_digest") or ""),
            "assignments": assignments,
            "assignment_count": len(assignments),
            "representation_mode": "DERIVED_ALTERNATIVE" if derived_from else "CANONICAL_VISIBLE",
            "derived_from_section_id": derived_from,
            "counts_toward_global_uniqueness": not bool(derived_from),
            "traversal_receipt_digest": str(traversal.get("events_digest") or ""),
            "traversal_conservation_pass": traversal.get("pass") is True,
            "pass": (
                bool(assignments)
                or section_id in ("ey_bullets", "ey_narrative", "early_career_bullets", "early_career_narrative")
            )
            and bool(source_plan.get("plan_digest"))
            and traversal.get("pass") is True,
        }
        contract["contract_digest"] = stable_digest(contract)
        contracts[section_id] = contract
    return contracts
