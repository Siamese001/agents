"""The Skills writer leaves out qualifiers that describe how the candidate's own engine is built.

Run 44's live OpenAI CLI rehearsal: both judges failed the Skills term "single authoritative exit
disposition governance", built from an engine row's own design description ("Exit disposition
governance with single authoritative X3 outcome."). A stricter coined-name rule (an engine row's own
prose never certifies its names) was measured: it would hold 28 more skills, most of them plain
capabilities ("audit grade observability", "agentic platform productization"), so the writer is told
instead, through the one rule the Skills writer and the voice repair agent both read.
"""
from __future__ import annotations

from apps_rg.runtime.contracts.prompt_validator_vocab_ssot import COMPETENCY_INTERNAL_NAME_RULE


def test_the_skills_writer_leaves_out_engine_design_qualifiers() -> None:
    assert "'single authoritative'" in COMPETENCY_INTERNAL_NAME_RULE
    assert "'exit disposition'" in COMPETENCY_INTERNAL_NAME_RULE
    from apps_rg.runtime.sections import ExecutiveVoiceRepairAgent, competency_term_slots

    assert competency_term_slots.COMPETENCY_INTERNAL_NAME_RULE is COMPETENCY_INTERNAL_NAME_RULE
    assert ExecutiveVoiceRepairAgent.COMPETENCY_INTERNAL_NAME_RULE is COMPETENCY_INTERNAL_NAME_RULE


def test_the_skills_writer_leaves_out_engine_parts_and_nouns_made_from_verbs() -> None:
    """Run 51's whole-resume review refused "productization of agentic capabilities ... reusable IP with app-specific overlays"."""
    from apps_rg.runtime.contracts.prompt_validator_vocab_ssot import COMPETENCY_PLAIN_TERM_RULE

    assert "'app overlay'" in COMPETENCY_INTERNAL_NAME_RULE and "'core engine'" in COMPETENCY_INTERNAL_NAME_RULE
    assert "never an abstract noun for the act" in COMPETENCY_PLAIN_TERM_RULE
