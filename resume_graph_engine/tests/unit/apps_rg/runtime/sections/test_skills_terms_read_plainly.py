"""apps-test-model: LAW. The Skills writer is told to unpack a stacked row wording into a plain phrase.

On 12/23 both whole-resume judges failed one Skills term for its string of nouns. The row's own wording was such a
string, and the only rule the writer had about wording was to stay inside it.
"""
from __future__ import annotations

from apps_rg.runtime.contracts import prompt_validator_vocab_ssot as ssot
from apps_rg.runtime.sections import ExecutiveVoiceRepairAgent as evra
from apps_rg.runtime.sections.competency_term_slots import allocated_competency_term_table
from apps_rg.runtime.contracts.prompt_validator_vocab_ssot import COMPETENCIES_TERM_MAX_WORDS, COMPETENCIES_TERM_MIN_WORDS
from apps_rg.runtime.validators.competencies_x2 import find_opaque_internal_shorthand, unsupported_term_tokens

ROW = {
    "section_id": "competencies", "claim_unit_id": "competencies:skill:01", "competency_bundle_id": "ccb_agentic_platforms",
    "skill_id": "skill_deterministic_route_selection", "fact_id": "fact_a",
}
BEFORE, AFTER = "supplier invoice exception approval workflow", "approval workflow for supplier invoice exceptions"


def test_the_example_keeps_the_rows_words_and_the_shape_rule() -> None:
    assert f"'{BEFORE}' reads '{AFTER}'" in ssot.COMPETENCY_PLAIN_TERM_RULE
    assert "claiming no more than the row states" in ssot.COMPETENCY_PLAIN_TERM_RULE
    assert COMPETENCIES_TERM_MIN_WORDS <= len(AFTER.split()) <= COMPETENCIES_TERM_MAX_WORDS
    assert unsupported_term_tokens(AFTER, BEFORE) == []
    assert find_opaque_internal_shorthand(AFTER) is None


def test_the_draft_and_the_whole_section_repair_state_the_rule() -> None:
    table = allocated_competency_term_table([ROW], ["ccb_agentic_platforms"])
    section = [{"category_label": "AI", "competency_bundle_id": "ccb_agentic_platforms",
                "terms": [{"term": "Approval queue escalation design", "source_fact_id": "fact_a", "allocation_claim_unit_id": ROW["claim_unit_id"]}]}]
    diagnostic = {"findings": ["Hard to read."], "remediation_suggestions": []}
    whole = evra._build_competencies_repair_prompt(section, diagnostic, [], {"jd_text": "JD"})
    for prompt in (table, whole):
        assert ssot.COMPETENCY_PLAIN_TERM_RULE in prompt
