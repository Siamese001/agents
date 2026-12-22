"""The executive summary writer and its agency gate share one definition of an accepted sentence opener.

``x2_v2_no_inanimate_subject_openers`` rejects a sentence unless the candidate is its actor. The writer
prompt used to describe S1 only by what it must not start with, so first drafts opened S1 on the work
("Builds agentic AI systems that ...") and were sent back. These tests pin that the prompt states the
gate's accepted shapes from the vocab SSOT, that every opener the prompt offers passes the gate, and
that the gate accepts the present tense of every opening verb it lists (it already accepted "Leads",
"Owns", "Combines" and "Grounds", and "Built" but not "Builds").
"""

from __future__ import annotations

from typing import Any

import pytest

from apps_rg.runtime.contracts.prompt_validator_vocab_ssot import (
    EXEC_SUMMARY_HUMAN_ROLE_NOUNS,
    EXEC_SUMMARY_INANIMATE_SUBJECT_OPENERS,
    EXEC_SUMMARY_LEAD_PHRASE_STARTERS,
    EXEC_SUMMARY_LEAD_VERB_FORMS,
    EXEC_SUMMARY_LEAD_VERBS,
    EXEC_SUMMARY_LEAD_VERBS_NOT_SHOWN,
    executive_summary_s1_opener_rule,
    executive_summary_sentence_human_agency,
    executive_summary_sentence_opener_rule,
)
from apps_rg.runtime.sections.executive_summary_v2.prompt_and_generate import (
    build_v2_prompt_messages,
    load_v2_prompt_template,
    render_v2_system_prompt,
)
from apps_rg.runtime.sections.executive_summary_v2.x2_invariants import evaluate_executive_summary_v2_x2

# The first draft run 35 sent back on x2_v2_no_inanimate_subject_openers (S1 only); the rewrite opened
# "Technology executive who builds ..." and passed. Runs 32 and 33 failed the same way.
RUN35_REJECTED_FIRST_DRAFT = (
    "Builds agentic AI systems that perform real business work reliably, combining hands-on platform "
    "architecture with regulated governance discipline and the leadership range to scale the engineering "
    "organization behind them. Led 100+ software engineers and data leaders through outcome-led pods and "
    "embedded co-delivery teams for a Fortune 200 energy and utility enterprise and sustained core workstreams "
    "with zero workstreams escalated as off track. Architected and owned a multi-layer agentic AI platform control plane whose "
    "deterministic route policy and sandboxed tool execution keep agent behavior predictable and safe. "
    "Instituted regulated financial-services AI governance, model-risk controls, and automated compliance "
    "verification workflows that cut regulatory findings 35% across banking AI rollouts."
)


def _agency_gate(text: str) -> dict[str, Any]:
    gates = evaluate_executive_summary_v2_x2(
        resume_display_text=text,
        claim_ledger=[],
        parsed_output={"resume_display_text": text},
        allowed_fact_ids=set(),
        verified_numbers=frozenset(),
        verified_corpus_lower="",
        target_company="",
        jd_text="",
    )
    return next(g for g in gates if g["gate_id"] == "x2_v2_no_inanimate_subject_openers")


def _plural_variants(phrase: str) -> list[str]:
    if phrase.endswith("(es)"):
        return [phrase[:-4], phrase[:-4] + "es"]
    if phrase.endswith("(s)"):
        return [phrase[:-3], phrase[:-3] + "s"]
    return [phrase]


def test_run35_rejected_first_draft_passes_the_agency_gate() -> None:
    gate = _agency_gate(RUN35_REJECTED_FIRST_DRAFT)
    assert gate["pass"] is True, gate["failure_reason"]


@pytest.mark.parametrize("past,present", EXEC_SUMMARY_LEAD_VERB_FORMS)
def test_every_opening_verb_passes_in_both_tenses(past: str, present: str) -> None:
    for verb in (past, present):
        ok, reason = executive_summary_sentence_human_agency(f"{verb.capitalize()} governed AI platforms across regulated programs.")
        assert ok and reason == "active_lead_verb", (verb, reason)


def test_prompt_shows_every_accepted_verb_except_the_banned_filler_opener() -> None:
    rule = executive_summary_sentence_opener_rule()
    assert EXEC_SUMMARY_LEAD_VERBS_NOT_SHOWN <= EXEC_SUMMARY_LEAD_VERBS
    for past, _ in EXEC_SUMMARY_LEAD_VERB_FORMS:
        shown = f" {past.capitalize()}," in rule or f" {past.capitalize()};" in rule
        assert shown is (past not in EXEC_SUMMARY_LEAD_VERBS_NOT_SHOWN), past
    assert "present-tense form of each listed verb is equally accepted" in rule


@pytest.mark.parametrize("noun", EXEC_SUMMARY_HUMAN_ROLE_NOUNS)
def test_every_role_noun_the_prompt_offers_passes_as_an_s1_identity(noun: str) -> None:
    sentence = f"AI and technology {noun} who builds governed agentic platforms for regulated enterprises."
    ok, reason = executive_summary_sentence_human_agency(sentence)
    assert ok and reason == "human_role_noun_lead", (noun, reason)
    assert noun.upper() in executive_summary_s1_opener_rule().upper()


@pytest.mark.parametrize("starter", EXEC_SUMMARY_LEAD_PHRASE_STARTERS)
def test_every_lead_phrase_starter_passes_before_a_verb(starter: str) -> None:
    ok, reason = executive_summary_sentence_human_agency(f"{starter.capitalize()} regulated banking, instituted model-risk controls.")
    assert ok and reason == "prepositional_human_verb", (starter, reason)
    assert starter.capitalize() in executive_summary_sentence_opener_rule()


@pytest.mark.parametrize("phrase", EXEC_SUMMARY_INANIMATE_SUBJECT_OPENERS)
def test_every_forbidden_opener_the_prompt_lists_is_rejected_even_before_a_role_noun(phrase: str) -> None:
    assert f'"{phrase}"' in executive_summary_sentence_opener_rule()
    for variant in _plural_variants(phrase):
        ok, reason = executive_summary_sentence_human_agency(f"{variant} executive who led governed delivery.")
        assert not ok and reason.startswith("inanimate_datasheet_opener"), (variant, reason)


@pytest.mark.parametrize(
    "sentence",
    [
        "Agentic AI systems that perform real business work reliably for regulated enterprises.",
        "Production AI platforms carry the governance load across banking rollouts.",
        "Turns agentic AI into dependable business operators for regulated enterprises.",
    ],
)
def test_openers_the_s1_rule_says_are_sent_back_fail_the_gate(sentence: str) -> None:
    ok, reason = executive_summary_sentence_human_agency(sentence)
    assert not ok and reason.startswith("non_human_grammatical_opener"), reason


def test_writer_system_prompt_states_both_opener_rules_with_no_unfilled_slot() -> None:
    messages = build_v2_prompt_messages(
        target_company="Example Co",
        target_title="Chief AI Officer",
        jd_text="Lead agentic AI platform strategy.",
        briefing_text="",
        allowed_fact_ids_ordered=["fact_a"],
        compact_verified_facts=[{"fact_id": "fact_a", "claim": "Led a governed agentic AI platform build."}],
    )
    system = messages[0]["content"]
    assert "{s1_opener_rule}" not in system and "{sentence_opener_rule}" not in system
    s1_line = next(line for line in system.splitlines() if line.lstrip().startswith("- S1 (C-Suite Thesis Identity)"))
    assert executive_summary_s1_opener_rule() in s1_line
    assert executive_summary_sentence_opener_rule() in system


def test_template_without_an_opener_slot_fails_closed() -> None:
    tpl = dict(load_v2_prompt_template())
    tpl["system_prompt"] = str(tpl["system_prompt"]).replace("{s1_opener_rule}", "")
    with pytest.raises(ValueError, match="s1_opener_rule"):
        render_v2_system_prompt(tpl)
