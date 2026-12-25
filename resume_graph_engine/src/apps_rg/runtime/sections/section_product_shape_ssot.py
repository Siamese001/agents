"""Canonical product-shape numbers for generated lanes (SSOT for prompts + drift audit).

Values are imported from existing X2 validators / rigor modules — do not duplicate magic numbers here.
Drift audit and PRODUCT_SHAPE compile blocks read this module only; extend patterns/gates here.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from apps_rg.runtime.internal.generated_lane_rollup import GENERATED_LANES
from apps_rg.runtime.contracts.prompt_validator_vocab_ssot import competencies_term_word_rule
from apps_rg.runtime.sections.competencies_rigor import (
    CANDIDATE_CATEGORY_COUNT,
    MAX_CATEGORY_COUNT,
    MAX_ITEMS_PER_CATEGORY,
    MIN_CATEGORY_COUNT,
    MIN_ITEMS_PER_CATEGORY,
)
from apps_rg.runtime.validators.executive_summary_x2 import (
    EXEC_SUMMARY_MAX_CHARS,
    EXEC_SUMMARY_MAX_CHARS_PER_SENTENCE,
    EXEC_SUMMARY_MAX_SENTENCES,
    EXEC_SUMMARY_MAX_WORDS,
    EXEC_SUMMARY_MAX_WORDS_PER_SENTENCE,
    EXEC_SUMMARY_MIN_CHARS,
    EXEC_SUMMARY_MIN_SENTENCES,
    EXPECTED_PROMPT_ID as EXEC_SUMMARY_PROMPT_ID,
)
from apps_rg.runtime.contracts.prompt_validator_vocab_ssot import HEADLINE_PIPE_SEPARATORS, HEADLINE_SEGMENT_COUNT
from apps_rg.runtime.reasoning.employment_bullet_pool import (
    FINAL_BULLET_COUNT,
    SC_PATH_COUNT_BY_LANE,
    adaptive_sc_enabled_for_lane,
    max_sc_path_count_for_lane,
)
from apps_rg.runtime.validators.bullet_line_discipline_x2 import DEFAULT_BULLET_MAX_CHARS
from apps_rg.runtime.validators.competencies_quality_x2 import GENERIC_CATEGORY_MIN_GRAPH_TERMS

# Headline (aligned with headline_x2 headline_runtime_self_check_truth)
# 8 to 10 words in 85 characters keeps the line on one row of the page at the role-header size.
HEADLINE_WORD_MIN = 8
HEADLINE_WORD_MAX = 10
HEADLINE_MAX_CHARS = 85
HEADLINE_SEGMENT_PREFIX = "Enterprise AI Platform Leader"

NARRATIVE_MAX_WORDS, NARRATIVE_MAX_CHARS = 58, 360


def narrative_max_words_pattern() -> str:
    """The required-text pattern for the narrative word ceiling (follows ``NARRATIVE_MAX_WORDS``)."""
    return rf"{NARRATIVE_MAX_WORDS}\s+words"


def narrative_max_chars_pattern() -> str:
    """The required-text pattern for the narrative character ceiling (follows ``NARRATIVE_MAX_CHARS``)."""
    return rf"\b{NARRATIVE_MAX_CHARS}\s*(?:chars|characters)\b"
# The one preferred word band every role-narrative prompt states (writer_limits_ssot.narrative_length_rule).
# Saved runs' narratives ran 21 to 39 words at about 8 characters a word (170 to 306 characters); the
# prompts had stated five bands (20-34, 22-36, 24-38, 28-52, 34-48), and 48 words at that rate is
# about 384 characters, past the 360-character gate. 36 words stays inside it with room to spare.
NARRATIVE_PREFERRED_WORD_MIN, NARRATIVE_PREFERRED_WORD_MAX = 22, 36
# The role-episode narrative gate's floor for the Slalom and InsurTech narratives (role_episode/x2_gates.py).
ROLE_EPISODE_NARRATIVE_MIN_WORDS = 15
_ROLE_EPISODE_NARRATIVE_FLOOR_LANES: frozenset[str] = frozenset({"slalom_narrative", "insurtech_narrative"})


def role_episode_narrative_min_words(section_id: str) -> int | None:
    """The word floor the role-episode narrative gate applies to ``section_id`` (None: no 15-word floor)."""
    return ROLE_EPISODE_NARRATIVE_MIN_WORDS if section_id in _ROLE_EPISODE_NARRATIVE_FLOOR_LANES else None
CSUITE_VALUE_BAR_COLUMN_COUNT, CSUITE_CAPABILITY_CATEGORY_COUNT, CSUITE_FIVE_SECTION_COUNT = 4, 6, 5

JD_ALIGNMENT_PROOF_FIELDS: tuple[str, ...] = (
    "targeting_only",
    "jd_used_as_proof",
    "briefing_used_as_proof",
    "companion_context_used_as_proof",
    "companion_used_as_proof",
)

# SECTION_CONSTRAINTS — per-lane numeric SSOT referencing canonical constants imported above.
_BULLET_LANES: tuple[str, ...] = ("slalom_bullets", "unify_bullets", "ibm_bullets", "insurtech_bullets", "ey_bullets", "early_career_bullets")
_NARRATIVE_LANES: tuple[str, ...] = ("slalom_narrative", "unify_narrative", "ibm_narrative", "insurtech_narrative", "ey_narrative", "early_career_narrative")

SECTION_CONSTRAINTS: dict[str, dict[str, int]] = {
    "executive_summary": {
        "min_sentences": EXEC_SUMMARY_MIN_SENTENCES,
        "max_sentences": EXEC_SUMMARY_MAX_SENTENCES,
        "min_chars": EXEC_SUMMARY_MIN_CHARS,
        "max_chars": EXEC_SUMMARY_MAX_CHARS,
        "max_chars_per_sentence": EXEC_SUMMARY_MAX_CHARS_PER_SENTENCE,
        "max_words": EXEC_SUMMARY_MAX_WORDS,
        "max_words_per_sentence": EXEC_SUMMARY_MAX_WORDS_PER_SENTENCE,
        # W0-C invariant: x2_claim_ledger_row_count_matches_sentence_count -> one row per sentence (EXEC_SUMMARY_MIN_SENTENCES to EXEC_SUMMARY_MAX_SENTENCES, today 4-5; the
        # gate id x2_v2_sentence_band names the rule; contracts/x2_gate_ids.py maps the retired x2_v2_sentence_band_3_to_4).
        "claim_ledger_rows": EXEC_SUMMARY_MAX_SENTENCES,
    },
    "headline": {
        "word_min": HEADLINE_WORD_MIN,
        "word_max": HEADLINE_WORD_MAX,
        "max_chars": HEADLINE_MAX_CHARS,
        "segment_count": HEADLINE_SEGMENT_COUNT,
        "pipe_separators": HEADLINE_PIPE_SEPARATORS,
    },
    "competencies": {
        "category_min": MIN_CATEGORY_COUNT,
        "category_max": MAX_CATEGORY_COUNT,
        "candidate_category_count": CANDIDATE_CATEGORY_COUNT,
        "items_min": MIN_ITEMS_PER_CATEGORY,
        "items_max": MAX_ITEMS_PER_CATEGORY,
        "generic_min_graph_terms": GENERIC_CATEGORY_MIN_GRAPH_TERMS,
    },
    **{
        lane: {
            "final_count": FINAL_BULLET_COUNT.get(lane, 0),
            "sc_pool_paths": SC_PATH_COUNT_BY_LANE.get(lane, 0),
            "sc_max_paths": max_sc_path_count_for_lane(lane),
            "adaptive_sc_enabled": adaptive_sc_enabled_for_lane(lane),
        }
        for lane in _BULLET_LANES
    },
    **{
        lane: {
            "max_words": NARRATIVE_MAX_WORDS,
            "max_chars": NARRATIVE_MAX_CHARS,
            "preferred_word_min": NARRATIVE_PREFERRED_WORD_MIN,
            "preferred_word_max": NARRATIVE_PREFERRED_WORD_MAX,
        }
        for lane in _NARRATIVE_LANES
    },
}


def section_numeric_constraints(section_id: str) -> dict[str, int]:
    """Per-lane numeric constraints from the SSOT map (W1).

    The single programmatic entry point for the prompt generator (W3) and the
    numeric-equality drift gate (W4). Returns a copy so callers cannot mutate the
    SSOT. Locked-deterministic / unknown sections return an empty dict.
    """
    return dict(SECTION_CONSTRAINTS.get(str(section_id or "").strip(), {}))

# Shared template drift guards (forbidden in PA YAML — not model output)
FORBIDDEN_LEGACY_EXEC_SUMMARY: tuple[str, ...] = (
    r"2\s*[-–]\s*3\s+dense\s+sentences\s+by\s+default",
    r"default\s+2\s+or\s+3\s+sentences",
    r"2\s*[-–]\s*3\s+sentences\s+\(sovereign",
    r"Hold to\s+2\s+or\s+3\s+sentences",
    r"section budget explicitly allows",
    r"95-160 words",
    r"hard minimum 95",
    r"max\s+220\s+words",
)
FORBIDDEN_LEGACY_HEADLINE: tuple[str, ...] = (
    r"8\s*[-–]\s*11",
    r"8 to 11",
)
FORBIDDEN_LEGACY_COMPETENCIES: tuple[str, ...] = (
    r"exactly\s+6\s+(?:executive\s+capability\s+)?categor",
    r"emit\s+exactly\s+6",
    r"across\s+the\s+6\s+categories",
    r"graph_10x6",
)
FORBIDDEN_LEGACY_NARRATIVE: tuple[str, ...] = (
    r"250-character",
    r"max 250",
    r"two\s+sentences",
)

# Retired X2 gate IDs — must not appear in run_x2_gates output (old proof bundles may still list them).
RETIRED_EXEC_SUMMARY_X2_GATE_IDS: frozenset[str] = frozenset(
    {
        "x2_exec_summary_sentence_count_2_3",
        "x2_exec_summary_srfs_density_word_count",
        "x2_exec_summary_sentence_count_4_5",
        "x2_exec_summary_sentence_count_5_6",
        "x2_exec_summary_srfs_sentence_count_4_5",
        "x2_exec_summary_srfs_sentence_responsibility_shape",
        "x2_exec_summary_paragraph_word_bounds",
    }
)

RETIRED_UNIFY_BULLETS_X2_GATE_IDS: frozenset[str] = frozenset(
    {
        "x2_unify_max_heavy_3",
        "x2_unify_rewrite_distribution_valid",
        "x2_unify_min_light_protected_1",
        "x2_unify_intensity_per_bullet_ssot",
        "x2_unify_metric_bullets_not_heavy",
        "x2_unify_protected_bullet_preserved_or_justified",
    }
)

RETIRED_IBM_BULLETS_X2_GATE_IDS: frozenset[str] = frozenset(
    {
        "x2_ibm_rewrite_distribution_valid",
        "x2_ibm_heavy_rewrites_zero",
    }
)

# W3: legacy SRFS slice membership gate IDs — superseded by *_active_proof_pool_source_fact_ids.
RETIRED_PROOF_POOL_SLICE_X2_GATE_IDS: frozenset[str] = frozenset(
    {
        f"x2_{section_id}_source_fact_ids_within_srfs_slice"
        for section_id in (
            "headline",
            "executive_summary",
            "unify_bullets",
            "unify_narrative",
            "ibm_bullets",
            "ibm_narrative",
            "competencies",
        )
    }
)


def is_retired_exec_summary_x2_gate(gate_id: str) -> bool:
    return str(gate_id or "").strip() in RETIRED_EXEC_SUMMARY_X2_GATE_IDS


def _merge_gate_ids(*groups: tuple[str, ...]) -> tuple[str, ...]:
    seen: set[str] = set()
    out: list[str] = []
    for group in groups:
        for gate_id in group:
            if gate_id not in seen:
                seen.add(gate_id)
                out.append(gate_id)
    return tuple(out)


@dataclass(frozen=True)
class SectionProductShape:
    section_id: str
    template_ref: str
    x2_module_ref: str
    display_field: str
    shape_summary: str
    bounds_gate_ids: tuple[str, ...]
    proof_gate_ids: tuple[str, ...]
    style_gate_ids: tuple[str, ...]
    required_any_text_patterns: tuple[str, ...]
    required_all_text_patterns: tuple[str, ...]
    forbidden_text_patterns: tuple[str, ...]
    jd_alignment_proof_fields: tuple[str, ...]
    compile_hints: tuple[str, ...]

    @property
    def required_gate_ids(self) -> tuple[str, ...]:
        return _merge_gate_ids(self.bounds_gate_ids, self.proof_gate_ids, self.style_gate_ids)


def _exec_summary_shape() -> SectionProductShape:
    return SectionProductShape(
        section_id="executive_summary",
        template_ref="apps_rg/prompt_assembly/templates/executive_summary_v2.yaml",
        x2_module_ref="apps_rg/runtime/sections/executive_summary_v2/x2_invariants.py",
        display_field="resume_display_text",
        shape_summary=(
            f"{EXEC_SUMMARY_MIN_SENTENCES}-{EXEC_SUMMARY_MAX_SENTENCES} sentences; "
            f"{EXEC_SUMMARY_MIN_CHARS}-{EXEC_SUMMARY_MAX_CHARS} chars (4-6 wrapped lines); "
            f"max {EXEC_SUMMARY_MAX_CHARS_PER_SENTENCE} chars/sentence; "
            f"max {EXEC_SUMMARY_MAX_WORDS} words overflow cap; "
            "fit_to_evidence; human executive actor in all sentences; claim_ledger required (one row per sentence); zero post-LLM prose mutation"
        ),
        bounds_gate_ids=(
            "x2_v2_non_empty_display_text",
            "x2_v2_sentence_band",
            "x2_v2_visual_char_band",
        ),
        proof_gate_ids=(
            "x2_v2_claim_ledger_parity",
            "x2_v2_zero_unverified_numbers",
            "x2_v2_zero_unverified_vendors_or_employers",
            "x2_v2_no_jd_phrase_copy",
        ),
        style_gate_ids=(
            "x2_v2_no_first_person_pronouns",
            "x2_v2_no_em_dash_or_ai_punctuation",
            "x2_v2_no_ai_bridge_crutches",
            "x2_v2_no_abstract_noun_soup",
            "x2_v2_no_inanimate_subject_openers",
            "x2_v2_cadence_and_opener_variety",
            "x2_v2_no_undefined_mga_acronym",
        ),
        required_any_text_patterns=(
            r"4\s*(?:to|-|–)\s*5\s+(?:crisp\s+|period-delimited\s+)?sentences",
            r"520\s*(?:to|-|–)\s*980\s+char",
            # The writer template takes its band from this module when it is rendered.
            r"\{length_rule\}",
        ),
        required_all_text_patterns=(
            "fit_to_evidence",
            "jd_used_as_proof",
            "targeting_only",
            EXEC_SUMMARY_PROMPT_ID,
        ),
        forbidden_text_patterns=FORBIDDEN_LEGACY_EXEC_SUMMARY + (
            r"exactly\s+6\s+(?:period-delimited\s+)?sentences",
            r"exactly\s+six\s+(?:period-delimited\s+)?sentences",
        ),
        jd_alignment_proof_fields=JD_ALIGNMENT_PROOF_FIELDS,
        compile_hints=(
            f"template_id={EXEC_SUMMARY_PROMPT_ID}",
            f"sentence_band={EXEC_SUMMARY_MIN_SENTENCES}-{EXEC_SUMMARY_MAX_SENTENCES}",
            f"char_band={EXEC_SUMMARY_MIN_CHARS}-{EXEC_SUMMARY_MAX_CHARS}",
            f"max_words={EXEC_SUMMARY_MAX_WORDS}",
            "x2_v2_visual_char_band",
            "x2_v2_no_inanimate_subject_openers",
            "x2_v2_zero_unverified_numbers",
            "legacy 6-sentence wall-of-text retired",
        ),
    )


def _headline_shape() -> SectionProductShape:
    return SectionProductShape(
        section_id="headline",
        template_ref="apps_rg/prompt_assembly/templates/headline_tailor_v1.yaml",
        x2_module_ref="apps_rg/runtime/validators/headline_x2.py",
        display_field="headline_line",
        shape_summary=(
            f"{HEADLINE_SEGMENT_COUNT} segments; capability-first value-proposition Segment 1 "
            f"(e.g. {HEADLINE_SEGMENT_PREFIX!r}, zero inflated job titles); "
            f"{HEADLINE_PIPE_SEPARATORS} pipe separators; "
            f"{HEADLINE_WORD_MIN}-{HEADLINE_WORD_MAX} words total; one line only; "
            ">=1 segment MUST carry a governance/regulated-AI signal (e.g. 'Governed', "
            "'AI Governance', 'Regulated AI') AND >=1 a platform/runtime signal "
            "(x2_headline_governance_or_regulated_ai_signal_required + "
            "x2_headline_platform_or_runtime_signal_required are HARD gates)"
        ),
        bounds_gate_ids=(
            "x2_headline_exactly_one_line",
            "x2_headline_pipe_segments",
            "x2_headline_word_count",
            "x2_headline_no_hyphenated_words",
            "x2_headline_executive_length",
        ),
        proof_gate_ids=(
            "x2_headline_claim_ledger_rows_present",
            "x2_headline_claim_ledger_segment_decomposition",
            "x2_headline_text_claim_coverage_integrity",
            "x2_headline_source_supported",
        ),
        style_gate_ids=(
            "x2_headline_segments_quality",
            "x2_headline_self_check_consistent",
            "x2_headline_raw_model_schema_valid",
        ),
        required_any_text_patterns=(
            rf"{HEADLINE_WORD_MIN}\s*[-–]\s*{HEADLINE_WORD_MAX}",
            rf"{HEADLINE_WORD_MIN} to {HEADLINE_WORD_MAX}",
        ),
        required_all_text_patterns=(
            "value proposition",
            "jd_used_as_proof",
            "briefing_used_as_proof",
            "companion_used_as_proof",
            "targeting_only",
        ),
        forbidden_text_patterns=FORBIDDEN_LEGACY_HEADLINE,
        jd_alignment_proof_fields=JD_ALIGNMENT_PROOF_FIELDS,
        compile_hints=(
            f"word_band={HEADLINE_WORD_MIN}-{HEADLINE_WORD_MAX}",
            f"segments={HEADLINE_SEGMENT_COUNT}",
            f"pipes={HEADLINE_PIPE_SEPARATORS}",
            "X/Y are fresh phrases not JD/briefing copy",
        ),
    )


def _competencies_shape() -> SectionProductShape:
    return SectionProductShape(
        section_id="competencies",
        template_ref="apps_rg/prompt_assembly/templates/competency_selector_v2.yaml",
        x2_module_ref="apps_rg/runtime/validators/competencies_x2.py",
        display_field="competencies",
        shape_summary=(
            f"graph_8x8: adaptive {MIN_CATEGORY_COUNT}-{MAX_CATEGORY_COUNT} of {CANDIDATE_CATEGORY_COUNT} categories; "
            f"{MIN_ITEMS_PER_CATEGORY}-{MAX_ITEMS_PER_CATEGORY} terms/category "
            "(an ALLOCATED_TERM_TABLE, when present, fixes the exact shape); "
            f"{competencies_term_word_rule()} compact noun phrases; augmented_skills_graph authority"
        ),
        bounds_gate_ids=(
            "x2_competencies_min_category_count",
            "x2_competencies_min_items_per_category",
            "x2_competencies_approved_category_labels",
        ),
        proof_gate_ids=(
            "x2_competency_companion_context_not_proof",
            "x2_competencies_term_support_ids_present",
            "x2_competency_term_grounded_in_cited_evidence",
            "x2_claim_ledger_claim_text_non_empty",
            "x2_gate_rows_are_internally_consistent",
        ),
        style_gate_ids=(
            "x2_competencies_no_fragment_or_one_word_terms",
            "x2_competencies_no_low_rigor_two_word_items",
            "x2_competencies_no_credential_relisting",
            "x2_competencies_no_reserved_certification_category",
            "x2_competencies_no_metrics_as_skills_without_capability_context",
            "x2_competencies_role_alignment_terms",
            "x2_competencies_no_all_generic_skill_phrase",
            "x2_competencies_keyword_repetition_limit",
        ),
        required_any_text_patterns=(
            r"graph_8x8",
            r"VERIFIED_SKILL_INVENTORY_PROJECTION",
            "augmented_skills_graph",
            str(CANDIDATE_CATEGORY_COUNT),
        ),
        required_all_text_patterns=(
            str(MIN_CATEGORY_COUNT),
            str(MAX_CATEGORY_COUNT),
            str(MIN_ITEMS_PER_CATEGORY),
            str(MAX_ITEMS_PER_CATEGORY),
            "companion_context_used_as_proof",
            "targeting_only",
            "source_fact_ids",
        ),
        forbidden_text_patterns=FORBIDDEN_LEGACY_COMPETENCIES,
        jd_alignment_proof_fields=JD_ALIGNMENT_PROOF_FIELDS,
        compile_hints=(
            "terms are objects with text + source_fact_id + source_fact_ids[]",
            "no_full_sentences in competency display",
            "no inline citation tags in display text",
        ),
    )


def _unify_bullets_shape() -> SectionProductShape:
    pool_n = SC_PATH_COUNT_BY_LANE["unify_bullets"]
    max_pool_n = max_sc_path_count_for_lane("unify_bullets")
    return SectionProductShape(
        section_id="unify_bullets",
        template_ref="apps_rg/prompt_assembly/templates/unify_bullet_tailor_v1.yaml",
        x2_module_ref="apps_rg/runtime/validators/unify_bullets_x2.py",
        display_field="bullets",
        shape_summary=(
            f"6 bullets from adaptive {pool_n}->{max_pool_n}-path self-consistency pool; "
            "Claude pool selector picks top-6 passing score; "
            "bul_unify_* fact ids only; "
            f"each bullet_text exactly 1 sentence, single line, <= {DEFAULT_BULLET_MAX_CHARS} chars"
        ),
        bounds_gate_ids=(
            "x2_unify_bullet_count",
            "x2_unify_bullet_single_thought",
            "x2_unify_bullet_no_embedded_newline",
            "x2_unify_bullet_no_paragraph_block",
            "x2_unify_at_most_one_mechanism_dense_bullet",
            "x2_unify_protected_bullet_metrics_preserved",
            "x2_unify_metric_outcomes_distributed_by_slot",
        ),
        proof_gate_ids=(
            "x2_text_claim_coverage_integrity",
            "x2_unify_metric_anchor_bullet_ownership",
            "x2_unify_each_bullet_approved_metric_outcome_lineage",
            "x2_unify_each_bullet_metric_outcome_surface_visible",
            "x2_unify_graph_traversal_sufficiency",
            "x2_unify_graph_granularity_gates",
            "x2_claim_ledger_claim_text_non_empty",
            "x2_unify_no_rewrite_intensity_model",
            "x2_unify_track_ranked_selection_method",
            "x2_unify_not_legacy_six_pack_allocation",
            "x2_unify_no_archive_claim_verbatim",
        ),
        style_gate_ids=(),
        required_any_text_patterns=(
            r"exactly\s+6",
            r"pool",
            r"self[- ]consistency",
            r"Claude.*select",
        ),
        required_all_text_patterns=(
            "bul_unify_",
            "min_selection_score",
            "metric_outcome_id",
        ),
        forbidden_text_patterns=(
            r"exactly\s+5\s+bullets",
            r"7\s+bullets",
            r"bul_ibm_",
            r"HEAVY:\s*2",
            r"rewrite_intensity",
            r"LIGHT_PROTECTED",
        ),
        jd_alignment_proof_fields=("targeting_only", "jd_used_as_proof"),
        compile_hints=(
            f"sc_pool_paths={pool_n}; sc_max_paths={max_pool_n}; adaptive_sc=true; claude_top_n=6; min_score gate",
            "each bullet binds role_episode_bundle_id + approved metric_outcome_ids[]",
            "graph traversal receipt proves roots->skills->metric outcomes with rejected sibling frontier",
            "companion_context_allowed=false",
        ),
    )


def _unify_narrative_shape() -> SectionProductShape:
    return SectionProductShape(
        section_id="unify_narrative",
        template_ref="apps_rg/prompt_assembly/templates/unify_position_narrative_v1.yaml",
        x2_module_ref="apps_rg/runtime/validators/unify_narrative_x2.py",
        display_field="narrative_sentence",
        shape_summary=(
            f"exactly 1 sentence; <= {NARRATIVE_MAX_WORDS} words; <= {NARRATIVE_MAX_CHARS} chars; "
            f"preferred {NARRATIVE_PREFERRED_WORD_MIN}-{NARRATIVE_PREFERRED_WORD_MAX} words; "
            "requires finalized unify bullets"
        ),
        bounds_gate_ids=(
            "x2_unify_narrative_exactly_one_sentence",
            "x2_unify_narrative_exactly_one_sentence_mechanical",
            "x2_unify_narrative_forbidden_opener",
            "x2_unify_narrative_metric_cap",
            "x2_unify_narrative_bullet_overlap_threshold",
            "x2_unify_narrative_word_budget",
        ),
        proof_gate_ids=(
            "x2_unify_narrative_requires_finalized_bullets",
            "x2_claim_ledger_claim_text_non_empty",
        ),
        style_gate_ids=(),
        required_any_text_patterns=(
            r"Exactly\s+one\s+sentence",
            r"exactly one sentence",
            r"exactly\s+one\s+(?:[a-z,]+\s+){0,6}sentence",
        ),
        required_all_text_patterns=(
            narrative_max_words_pattern(),
            narrative_max_chars_pattern(),
            "bul_unify_",
            "targeting only",
        ),
        forbidden_text_patterns=FORBIDDEN_LEGACY_NARRATIVE + (r"bul_ibm_", r"bul_insurtech_", r"bul_ey_"),
        jd_alignment_proof_fields=("targeting_only", "jd_used_as_proof"),
        compile_hints=(
            f"word_max={NARRATIVE_MAX_WORDS}",
            f"char_max={NARRATIVE_MAX_CHARS}",
            "no bullet characters in narrative_sentence",
        ),
    )


def _ibm_bullets_shape() -> SectionProductShape:
    pool_n = SC_PATH_COUNT_BY_LANE["ibm_bullets"]
    max_pool_n = max_sc_path_count_for_lane("ibm_bullets")
    return SectionProductShape(
        section_id="ibm_bullets",
        template_ref="apps_rg/prompt_assembly/templates/ibm_bullet_tailor_v1.yaml",
        x2_module_ref="apps_rg/runtime/validators/ibm_bullets_x2.py",
        display_field="bullets",
        shape_summary=(
            f"5 bullets from adaptive {pool_n}->{max_pool_n}-path self-consistency pool; "
            "Claude pool selector picks top-5 passing score; "
            "bul_ibm_* only; "
            f"each bullet_text exactly 1 sentence, single line, <= {DEFAULT_BULLET_MAX_CHARS} chars"
        ),
        bounds_gate_ids=(
            "x2_ibm_bullet_count",
            "x2_ibm_bullet_single_thought",
            "x2_ibm_bullet_no_embedded_newline",
            "x2_ibm_bullet_no_paragraph_block",
            "x2_ibm_narrative_slot_reservation",
        ),
        proof_gate_ids=(
            "x2_text_claim_coverage_integrity",
            "x2_ibm_metric_anchor_bullet_ownership",
            "x2_claim_ledger_claim_text_non_empty",
            "x2_ibm_no_rewrite_intensity_model",
        ),
        style_gate_ids=("x2_no_unify_runtime_terms",),
        required_any_text_patterns=(
            r"exactly\s+5",
            r"pool",
            r"self[- ]consistency",
        ),
        required_all_text_patterns=(
            "bul_ibm_",
            "min_selection_score",
        ),
        forbidden_text_patterns=(
            r"exactly\s+6",
            r"bul_unify_",
            r"rewrite_intensity",
            r"\bHEAVY\b",
            r"LIGHT_PROTECTED",
        ),
        jd_alignment_proof_fields=("targeting_only", "jd_used_as_proof"),
        compile_hints=(
            f"sc_pool_paths={pool_n}; sc_max_paths={max_pool_n}; adaptive_sc=true; claude_top_n=5; min_score gate",
            "IBM_BULLETS_FOUNDATION slice",
        ),
    )


def _ibm_narrative_shape() -> SectionProductShape:
    return SectionProductShape(
        section_id="ibm_narrative",
        template_ref="apps_rg/prompt_assembly/templates/ibm_position_narrative_v1.yaml",
        x2_module_ref="apps_rg/runtime/validators/ibm_narrative_x2.py",
        display_field="narrative_sentence",
        shape_summary=(
            f"exactly 1 sentence; <= {NARRATIVE_MAX_WORDS} words; <= {NARRATIVE_MAX_CHARS} chars; "
            "requires finalized ibm bullets; no meta disclaimer in display"
        ),
        bounds_gate_ids=(
            "x2_ibm_narrative_exactly_one_sentence",
            "x2_ibm_narrative_exactly_one_sentence_mechanical",
            "x2_ibm_narrative_forbidden_opener",
            "x2_ibm_narrative_metric_cap",
            "x2_ibm_narrative_bullet_overlap_threshold",
            "x2_ibm_narrative_word_budget",
        ),
        proof_gate_ids=(
            "x2_ibm_narrative_requires_finalized_bullets",
            "x2_ibm_narrative_claim_ledger_clause_decomposition",
            "x2_claim_ledger_claim_text_non_empty",
        ),
        style_gate_ids=("x2_ibm_narrative_no_meta_disclaimer_in_display",),
        required_any_text_patterns=(
            r"Exactly\s+one\s+sentence",
            r"exactly one sentence",
            r"exactly\s+one\s+(?:[a-z,]+\s+){0,6}sentence",
        ),
        required_all_text_patterns=(narrative_max_words_pattern(), narrative_max_chars_pattern(), "bul_ibm_"),
        forbidden_text_patterns=FORBIDDEN_LEGACY_NARRATIVE + (r"bul_unify_", r"bul_insurtech_", r"bul_ey_"),
        jd_alignment_proof_fields=("targeting_only", "jd_used_as_proof"),
        compile_hints=(
            f"word_max={NARRATIVE_MAX_WORDS}",
            f"char_max={NARRATIVE_MAX_CHARS}",
            "companion optional; never proof",
        ),
    )


def _role_bullets_shape(
    section_id: str,
    *,
    employer_label: str,
    bullet_prefix: str,
    final_count: int = 3,
) -> SectionProductShape:
    pool_n = SC_PATH_COUNT_BY_LANE.get(section_id, 4)
    return SectionProductShape(
        section_id=section_id,
        template_ref=f"apps_rg/prompt_assembly/templates/{section_id}_tailor_v1.yaml",
        x2_module_ref="apps_rg/runtime/sections/role_episode_lane.py",
        display_field="bullets",
        shape_summary=(
            f"{final_count} {employer_label} bullets from {pool_n}-path pool when proof exists; "
            f"{bullet_prefix}_* source ids only; {final_count} unique source_fact_ids; "
            "one final bullet per unique proof fact; fail closed on missing upstream evidence"
        ),
        bounds_gate_ids=(
            f"x2_{section_id}_bullet_count_{final_count}",
            f"x2_{section_id}_bullet_single_thought",
            f"x2_{section_id}_bullet_no_embedded_newline",
            f"x2_{section_id}_graph_role_episode_bundle_consumed",
        ),
        proof_gate_ids=(
            f"x2_{section_id}_allowed_fact_ids_non_empty",
            f"x2_{section_id}_source_fact_ids_supported",
            f"x2_{section_id}_display_text_proof_authorized",
            "x2_claim_ledger_claim_text_non_empty",
            f"x2_{section_id}_runtime_real_llm",
        ),
        style_gate_ids=("x2_no_first_person", "x2_no_em_dash"),
        required_any_text_patterns=(rf"exactly\s+{final_count}", rf"{final_count}\s+bullets"),
        required_all_text_patterns=(bullet_prefix, "targeting_only", "source_fact_ids"),
        forbidden_text_patterns=(r"JD_ONLY", r"BRIEFING_ONLY", r"TARGET_ONLY"),
        jd_alignment_proof_fields=("targeting_only", "jd_used_as_proof"),
        compile_hints=(
            f"sc_pool_paths={pool_n}; final_bullets={final_count}",
            f"selector must choose {final_count} unique source_fact_ids; duplicate selections are not a pass",
            "upstream evidence required; retries cannot repair missing proof",
        ),
    )


def _role_narrative_shape(section_id: str, *, employer_label: str, bullet_prefix: str) -> SectionProductShape:
    return SectionProductShape(
        section_id=section_id,
        template_ref=f"apps_rg/prompt_assembly/templates/{section_id}_v1.yaml",
        x2_module_ref="apps_rg/runtime/sections/role_episode_lane.py",
        display_field="narrative_sentence",
        shape_summary=(
            f"exactly 1 {employer_label} sentence; <= {NARRATIVE_MAX_WORDS} words; "
            f"<= {NARRATIVE_MAX_CHARS} chars; requires finalized {bullet_prefix} bullets"
        ),
        bounds_gate_ids=(
            f"x2_{section_id}_exactly_one_sentence",
            f"x2_{section_id}_word_budget",
            f"x2_{section_id}_char_budget",
        ),
        proof_gate_ids=(
            f"x2_{section_id}_allowed_fact_ids_non_empty",
            f"x2_{section_id}_source_fact_ids_supported",
            f"x2_{section_id}_display_text_proof_authorized",
            "x2_claim_ledger_claim_text_non_empty",
            f"x2_{section_id}_runtime_real_llm",
        ),
        style_gate_ids=("x2_no_first_person", "x2_no_em_dash"),
        required_any_text_patterns=(
            r"Exactly\s+one\s+sentence",
            r"exactly one sentence",
            r"exactly\s+one\s+(?:[a-z,]+\s+){0,6}sentence",
        ),
        required_all_text_patterns=(bullet_prefix, "targeting_only"),
        forbidden_text_patterns=FORBIDDEN_LEGACY_NARRATIVE,
        jd_alignment_proof_fields=("targeting_only", "jd_used_as_proof"),
        compile_hints=(f"word_max={NARRATIVE_MAX_WORDS}", f"char_max={NARRATIVE_MAX_CHARS}"),
    )


_SECTION_BUILDERS: dict[str, Any] = {
    "executive_summary": _exec_summary_shape,
    "headline": _headline_shape,
    "competencies": _competencies_shape,
    "slalom_bullets": lambda: _role_bullets_shape(
        "slalom_bullets",
        employer_label="Slalom",
        bullet_prefix="bul_slalom",
        final_count=4,
    ),
    "slalom_narrative": lambda: _role_narrative_shape(
        "slalom_narrative",
        employer_label="Slalom",
        bullet_prefix="bul_slalom",
    ),
    "unify_bullets": _unify_bullets_shape,
    "unify_narrative": _unify_narrative_shape,
    "ibm_bullets": _ibm_bullets_shape,
    "ibm_narrative": _ibm_narrative_shape,
    "insurtech_bullets": lambda: _role_bullets_shape(
        "insurtech_bullets",
        employer_label="InsurTech",
        bullet_prefix="bul_insurtech",
        final_count=2,
    ),
    "ey_bullets": lambda: _role_bullets_shape(
        "ey_bullets",
        employer_label="EY",
        bullet_prefix="bul_ey",
        final_count=2,
    ),
    "early_career_bullets": lambda: _role_bullets_shape(
        "early_career_bullets",
        employer_label="Early Career",
        bullet_prefix="bul_early_career",
        final_count=2,
    ),
    "insurtech_narrative": lambda: _role_narrative_shape(
        "insurtech_narrative",
        employer_label="InsurTech",
        bullet_prefix="bul_insurtech",
    ),
    "ey_narrative": lambda: _role_narrative_shape(
        "ey_narrative",
        employer_label="EY",
        bullet_prefix="bul_ey",
    ),
    "early_career_narrative": lambda: _role_narrative_shape(
        "early_career_narrative",
        employer_label="Early Career",
        bullet_prefix="bul_early_career",
    ),
}


def section_product_shape(section_id: str) -> SectionProductShape:
    if section_id not in _SECTION_BUILDERS:
        raise KeyError(f"no product shape SSOT for section_id={section_id!r}")
    return _SECTION_BUILDERS[section_id]()


def all_generated_lane_shapes() -> tuple[SectionProductShape, ...]:
    return tuple(section_product_shape(lane) for lane in GENERATED_LANES)


def product_shape_gate_ids_for_lane(section_id: str) -> frozenset[str]:
    """Gate IDs owned by product-shape SSOT (bounds + proof + style)."""
    return frozenset(section_product_shape(section_id).required_gate_ids)


def product_shape_gate_ids_by_lane() -> dict[str, frozenset[str]]:
    return {lane: product_shape_gate_ids_for_lane(lane) for lane in GENERATED_LANES}


def _format_gate_group(label: str, gate_ids: tuple[str, ...]) -> str:
    if not gate_ids:
        return ""
    lines = "\n".join(f"  - {gid}" for gid in gate_ids)
    return f"{label}:\n{lines}\n"


def format_product_shape_prompt_block(section_id: str) -> str:
    """Runtime compile appendix: same numbers and gate IDs as deterministic X2."""
    shape = section_product_shape(section_id)
    jd_fields = ", ".join(shape.jd_alignment_proof_fields)
    hints = "\n".join(f"- hint: {h}" for h in shape.compile_hints) if shape.compile_hints else ""
    forbidden = (
        "\n".join(f"- forbidden in prompts: /{p}/" for p in shape.forbidden_text_patterns[:6])
        if shape.forbidden_text_patterns
        else ""
    )
    return (
        "PRODUCT_SHAPE (deterministic X2 authority — match these bounds; prompts must not contradict):\n"
        f"- section: {shape.section_id}\n"
        f"- display_field: {shape.display_field}\n"
        f"- shape: {shape.shape_summary}\n"
        f"- x2_profile: {shape.x2_module_ref}\n"
        f"- template_ssot: {shape.template_ref}\n"
        f"- jd_alignment fields (when object present): {jd_fields}\n"
        f"{_format_gate_group('Bounds gates', shape.bounds_gate_ids)}"
        f"{_format_gate_group('Proof gates', shape.proof_gate_ids)}"
        f"{_format_gate_group('Style gates', shape.style_gate_ids)}"
        f"{hints}\n"
        f"{forbidden}"
    )


def shape_to_dict(shape: SectionProductShape) -> dict[str, Any]:
    return {
        "section_id": shape.section_id,
        "template_ref": shape.template_ref,
        "x2_module_ref": shape.x2_module_ref,
        "display_field": shape.display_field,
        "shape_summary": shape.shape_summary,
        "bounds_gate_ids": list(shape.bounds_gate_ids),
        "proof_gate_ids": list(shape.proof_gate_ids),
        "style_gate_ids": list(shape.style_gate_ids),
        "required_gate_ids": list(shape.required_gate_ids),
        "required_any_text_patterns": list(shape.required_any_text_patterns),
        "required_all_text_patterns": list(shape.required_all_text_patterns),
        "forbidden_text_patterns": list(shape.forbidden_text_patterns),
        "jd_alignment_proof_fields": list(shape.jd_alignment_proof_fields),
        "compile_hints": list(shape.compile_hints),
    }


__all__ = [
    "FORBIDDEN_LEGACY_COMPETENCIES",
    "FORBIDDEN_LEGACY_EXEC_SUMMARY",
    "FORBIDDEN_LEGACY_HEADLINE",
    "FORBIDDEN_LEGACY_NARRATIVE",
    "HEADLINE_MAX_CHARS",
    "HEADLINE_PIPE_SEPARATORS",
    "HEADLINE_SEGMENT_COUNT",
    "HEADLINE_SEGMENT_PREFIX",
    "HEADLINE_WORD_MAX",
    "HEADLINE_WORD_MIN",
    "RETIRED_UNIFY_BULLETS_X2_GATE_IDS",
    "JD_ALIGNMENT_PROOF_FIELDS",
    "NARRATIVE_MAX_CHARS",
    "NARRATIVE_MAX_WORDS",
    "narrative_max_chars_pattern",
    "narrative_max_words_pattern",
    "NARRATIVE_PREFERRED_WORD_MAX",
    "NARRATIVE_PREFERRED_WORD_MIN",
    "ROLE_EPISODE_NARRATIVE_MIN_WORDS",
    "role_episode_narrative_min_words",
    "RETIRED_EXEC_SUMMARY_X2_GATE_IDS",
    "SectionProductShape",
    "is_retired_exec_summary_x2_gate",
    "all_generated_lane_shapes",
    "format_product_shape_prompt_block",
    "product_shape_gate_ids_by_lane",
    "product_shape_gate_ids_for_lane",
    "section_product_shape",
    "shape_to_dict",
]
