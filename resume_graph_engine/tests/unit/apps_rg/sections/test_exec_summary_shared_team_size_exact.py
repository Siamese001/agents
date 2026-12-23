"""apps-test-model: LAW. A team size the summary shares with a role section is written exactly in both.

Run 519a2dfdd69d (run 40): the summary wrote "Led 100+ software engineers and data leaders" while
the Slalom narrative wrote "105 software engineers and data leaders", the same team two ways. The
summary prompt's lower-bound rule used "105 -> 100+" as its example, the summary was never told the
shared team size, and the number gate accepted the rounded floor. Operator decision (run
ea8f794a4f80): "In both. Summary keeps 'Led 105', the Slalom section says it too." A shared team
size now has no sanctioned lower bound; every other figure keeps today's rules.
"""
from __future__ import annotations

import copy

from apps_rg.runtime.c0.resume_graph_claim_binding import validate_claim_rows_against_resume_graph_allocation
from apps_rg.runtime.contracts.prompt_validator_vocab_ssot import (
    evaluate_executive_summary_leadership_scope,
    executive_summary_lower_bound_rule,
    find_unsupported_exec_summary_quantifiers,
    reserved_details_prompt_block,
    role_scope_prompt_block,
    shared_role_scale_head_counts,
    shared_team_size_exact_rule,
)
from apps_rg.runtime.sections.executive_summary_v2.blind_judge_and_loop import format_x2_failure_feedback
from apps_rg.runtime.sections.executive_summary_v2.prompt_and_generate import (
    load_v2_prompt_template,
    render_v2_system_prompt,
)

# Run 40 executive_summary selected_fact_plan.json detail_ownership.shared_role_scale.
SHARED_ROW = {
    "key": "count:105 engineers",
    "context": [],
    "label": "105 software engineers and data leaders",
    "section_id": "slalom_narrative",
    "owner_section_id": "executive_summary",
    "rule": "role_scale_shared_with_own_role_narrative",
}
SUMMARY_PLAN = {"detail_ownership": {"section_id": "executive_summary", "reserved_details": [], "shared_role_scale": [SHARED_ROW]}}
# Run 40 executive summary claim 2, as written, and as the shared team size requires.
RUN40_ROUNDED = (
    "Led 100+ software engineers and data leaders for a Fortune 200 energy and utility company through "
    "outcome-led pods and embedded co-delivery teams, with zero workstreams escalated as off track across core workstreams."
)
RUN40_EXACT = RUN40_ROUNDED.replace("100+", "105")
VERIFIED = frozenset({"105", "200", "35%", "$22m", "22m", "20%"})
CORPUS = "105 software engineers and data leaders fortune 200 35% $22m 20%"


def _quantifier_hits(text: str, plan: dict | None) -> list[str]:
    return find_unsupported_exec_summary_quantifiers(
        text, verified_numbers=VERIFIED, verified_corpus_lower=CORPUS, selected_fact_plan=plan
    )


def test_the_shared_head_count_is_read_from_the_summary_slice() -> None:
    assert shared_role_scale_head_counts(SUMMARY_PLAN) == frozenset({105})
    assert shared_role_scale_head_counts({}) == frozenset()


def test_number_gate_rejects_the_rounded_shared_team_size_and_passes_the_exact_one() -> None:
    assert "rounded_shared_team_size:100+" in _quantifier_hits(RUN40_ROUNDED, SUMMARY_PLAN)
    assert _quantifier_hits(RUN40_EXACT, SUMMARY_PLAN) == []
    for loose in ("Led over 100 software engineers.", "Led more than 100 software engineers."):
        assert _quantifier_hits(loose, SUMMARY_PLAN), loose


def test_other_figures_keep_their_sanctioned_floor() -> None:
    # No shared team size: "100+" for a verified 105 stays the sanctioned floor, as before.
    assert _quantifier_hits(RUN40_ROUNDED, {}) == []
    # A shared team size does not change the money floor ($22M -> $20M+).
    assert _quantifier_hits("Grew platform revenue to $20M+ across regulated clients.", SUMMARY_PLAN) == []


def _binding_plan(section_id: str = "executive_summary") -> dict:
    return {
        "allocation_plan_digest": "a" * 64,
        "allocation_assignments": [
            {
                "section_id": section_id,
                "claim_unit_id": f"{section_id}:01",
                "root_id": "reb_slalom_engineering_practice_leadership",
                "fact_id": "reb_slalom_engineering_practice_leadership",
                "citation_refs": ["reb_slalom_engineering_practice_leadership"],
                "metric_outcome_id": "metric_slalom_consulting_engineering_footprint_scale",
                "metric_text": "105 engineers",
                "metric_value": "105",
                "metric_unit": "COUNT_ENGINEERS",
            }
        ],
        "facts": [{"fact_id": "reb_slalom_engineering_practice_leadership"}],
    }


def _binding_failures(text: str, plan: dict) -> list[str]:
    return validate_claim_rows_against_resume_graph_allocation(
        section_id="executive_summary",
        claim_rows=[{"claim_text": text, "source_fact_ids": ["reb_slalom_engineering_practice_leadership"]}],
        selected_fact_plan=plan,
    )


def test_claim_binding_gives_a_shared_team_size_no_lower_bound() -> None:
    text = "Directed 100+ engineers across outcome-led pods with zero workstreams escalated as off track."
    assert _binding_failures(text, _binding_plan()) == []  # not shared: the floor binds, as before
    shared = {**_binding_plan(), **copy.deepcopy(SUMMARY_PLAN)}
    assert any("rendered_metric_exact_value_unit_binding_failed" in f for f in _binding_failures(text, shared))
    assert _binding_failures(text.replace("100+", "105"), shared) == []


def test_summary_prompt_names_the_shared_team_size_verbatim_and_drops_the_rounding_example() -> None:
    block = reserved_details_prompt_block(SUMMARY_PLAN)
    assert "<SHARED_TEAM_SIZE>" in block
    assert '"105 software engineers and data leaders" exactly as the evidence states it' in block
    assert '"100+"' in block and "never a rounded or lower-bound form" in block
    system = render_v2_system_prompt(load_v2_prompt_template())
    assert "105 -> 100+" not in system
    assert executive_summary_lower_bound_rule() in system
    assert "{lower_bound_rule}" not in system


def test_role_narrative_backing_up_the_team_size_gets_the_same_rule() -> None:
    narrative_plan = {
        "detail_ownership": {
            "section_id": "slalom_narrative",
            "reserved_details": [],
            "shared_role_scale": [SHARED_ROW],
            "role_scope": {
                "led": ["105 software engineers and data leaders"],
                "statements": [
                    {"statement": "105 software engineers and data leaders", "led": "software engineers and data leaders",
                     "allocated_to_summary": True, "shared_with_summary": True}
                ],
                "summary_fact_sentences": ["Led 105 software engineers and data leaders across outcome-led pods."],
            },
        }
    }
    assert shared_team_size_exact_rule(narrative_plan) in role_scope_prompt_block(narrative_plan)


def test_rewrite_feedback_after_a_number_check_names_the_exact_team_size() -> None:
    gates = [{"gate_id": "x2_v2_zero_unverified_numbers", "failure_reason": "unverified_numbers:['rounded_shared_team_size:100+']",
              "observed_value": ["rounded_shared_team_size:100+"], "threshold": "0"}]
    text = format_x2_failure_feedback(gates, selected_fact_plan=SUMMARY_PLAN)
    assert shared_team_size_exact_rule(SUMMARY_PLAN) in text
    assert "105 -> 100+" not in text


def test_true_tenure_passes_when_the_plan_also_has_a_figure_with_the_same_digits() -> None:
    """A "20%" result next to "20+ years" once made the number gate refuse the verified tenure."""
    def check(text: str) -> list[str]:
        return find_unsupported_exec_summary_quantifiers(
            text, verified_numbers={"20", "20%"}, verified_corpus_lower="20+ years scaling platforms. cut errors by 20%."
        )

    assert check("Technology executive with 20+ years scaling platforms.") == []
    assert check("Technology executive with 25+ years scaling platforms.") == ["unsupported_tenure:25+ years"]
    assert check("Technology executive leading 20+ engineers.") == ["unsupported_quantifier:20+"]


def test_partner_revenue_is_leadership_scale_only_with_how_it_was_earned() -> None:
    earned = "Generated $3M in partner-derived revenue from a global AI channel program, pairing cloud alliances with joint blueprints."
    assert evaluate_executive_summary_leadership_scope(earned)[0] is True
    assert evaluate_executive_summary_leadership_scope("Owned $3M in partner-derived revenue.")[0] is False


def test_a_bare_figure_in_the_opener_does_not_hide_a_complete_scale_sentence() -> None:
    text = (
        "AI partnerships executive with $3M in partner-derived revenue across global cloud alliances. "
        "Led 105 software engineers and data leaders across an energy and utility company, cutting release time by 20%."
    )
    assert evaluate_executive_summary_leadership_scope(text) == (True, "scale_signal:105 software engineers")


def test_a_second_bare_figure_is_not_the_outcome_of_the_first() -> None:
    text = "Technology executive with $22M in revenue and 105 engineers across banking and insurance."
    assert evaluate_executive_summary_leadership_scope(text) == (
        False,
        "scale_without_outcome_or_mechanism:$22M in revenue",
    )
