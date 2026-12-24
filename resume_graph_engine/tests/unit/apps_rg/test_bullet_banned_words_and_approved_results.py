"""apps-test-model: LAW. A bullet writer is told every word its checks refuse, and an approved result may read as a sentence.

The IBM bullets of the 12/23 redraft: the check refused "synergies", a word no writer prompt named, so a paid
draft was spent finding out. And a result with no figure was written "delivering CCAR and derivative
stress-test cycles compressed from weeks to hours", because the writer had to copy the metric's label word for
word, although the graph holds an approved sentence for the same result.
"""
from __future__ import annotations

from typing import Any

import pytest

from apps_rg.runtime.contracts.prompt_validator_vocab_ssot import (
    IBM_BANNED_RUNTIME_TERMS,
    approved_result_wordings,
    bullet_banned_words_rule,
    bullet_quantified_proof_note,
)
from apps_rg.runtime.sections.cross_section_signal_guards import GENERIC_CONSULTING_PHRASES
from apps_rg.runtime.sections.ibm_role_episode_evidence import ibm_approved_result_wordings
from apps_rg.runtime.validators.bullet_quality_floor_x2 import (
    GENERIC_CONSULTING_SUBSTITUTIONS,
    INTERNAL_PLUMBING_AND_STUTTER_BANNED_SUBSTRINGS,
    run_bullet_quality_floor_gates,
)
from apps_rg.runtime.validators.exec_summary_x2.constants import GENERIC_FILLER
from apps_rg.runtime.validators.ibm_x2 import UNIFY_RUNTIME_TERM_PATTERNS, _ibm_metric_anchors_on_assigned_bullets
from tests.unit.apps_rg.test_bullet_cliche_opener import _bullet_prompts

_LABEL = "bank capital and derivative stress tests cut from weeks to hours on containerized high-performance computing"
_SENTENCE = "Modernized risk systems with containerized high-performance computing, cutting bank capital and derivative stress tests from weeks to hours"


@pytest.mark.parametrize("section_id", ["ibm_bullets", "unify_bullets", "slalom_bullets", "insurtech_bullets"])
def test_every_word_a_bullet_check_refuses_is_in_the_writers_prompt(section_id: str) -> None:
    prompt = _bullet_prompts()[section_id]
    refused = {
        *GENERIC_CONSULTING_SUBSTITUTIONS,
        *GENERIC_CONSULTING_PHRASES,
        *GENERIC_FILLER,
        *INTERNAL_PLUMBING_AND_STUTTER_BANNED_SUBSTRINGS,
    }
    assert {"synergies", "best practices", "passionate"} <= refused
    assert not sorted(word for word in refused if f"'{word}'" not in prompt)
    if section_id == "ibm_bullets":
        assert "'agentic' in any use" in prompt
        assert len(UNIFY_RUNTIME_TERM_PATTERNS) == len(IBM_BANNED_RUNTIME_TERMS)
        assert all(f"'{term}'" in prompt for term, _pattern in IBM_BANNED_RUNTIME_TERMS)
    else:
        assert "'judge mesh'" not in bullet_banned_words_rule(section_id)


def test_the_writer_is_given_the_approved_sentence_of_a_result_with_no_figure() -> None:
    assert ibm_approved_result_wordings(_LABEL) == (_SENTENCE, _LABEL)
    note = bullet_quantified_proof_note(_LABEL, _SENTENCE + ".")
    # Offered the label too, a writer joined it on with "and" and three judges called the bullet hard to read.
    assert f'"{_SENTENCE}"' in note and _LABEL not in note and "word for word" in note
    assert "opens with this approved sentence" in note
    # A sentence that does not open with a verb cannot open a bullet, so the writer is told to give it its own sentence.
    noun_led = "Risk modernization cut bank capital stress tests from weeks to hours"
    assert "ordinary sentence" in bullet_quantified_proof_note(_LABEL, noun_led + ".")


def test_a_result_with_a_figure_has_no_word_for_word_text_and_an_unknown_one_only_its_own() -> None:
    assert ibm_approved_result_wordings("20% joint revenue growth") == ()
    assert approved_result_wordings("$22M in new revenue", "Generated $22M.") == ()
    assert ibm_approved_result_wordings("cycles cut from weeks to hours by magic") == ("cycles cut from weeks to hours by magic",)


@pytest.mark.parametrize(
    ("text", "passes"),
    [
        (f"Modernized risk computing for US banks: {_SENTENCE[0].lower()}{_SENTENCE[1:]}.", True),
        (f"Modernized AWS risk computing for US banks, with {_LABEL}.", True),
        ("Modernized AWS risk computing so stress tests ran in hours instead of weeks.", False),
        (f"Modernized risk computing for US banks: {_SENTENCE.replace('cutting', 'trimming')}.", False),
    ],
)
def test_the_check_takes_either_approved_wording_and_nothing_else(text: str, passes: bool) -> None:
    fact = {"fact_id": "bul_ibm_004", "metric_raw": _LABEL, "has_metric": True}
    ok, failures = _ibm_metric_anchors_on_assigned_bullets([{"bullet_id": "bul_ibm_004", "bullet_text": text}], [fact])
    assert ok is passes, failures


def test_a_banned_word_passes_only_inside_the_approved_text_the_writer_was_told_to_copy() -> None:
    approved = "due diligence and synergies models that quantified integration costs"

    def run(text: str, slots: dict[str, Any] | None) -> bool:
        return run_bullet_quality_floor_gates(
            [{"bullet_id": "bul_ibm_002", "bullet_text": text}], section_id="ibm_bullets", approved_wordings_by_slot=slots
        )[4]

    slots = {"bul_ibm_002": (approved,)}
    copied = f"Built AWS {approved[0].upper()}{approved[1:]}."
    assert run(copied, None) is False
    assert run(copied, slots) is True
    assert run(f"{copied[:-1]}, driving synergies.", slots) is False
    assert run("Built AWS models that found synergies.", slots) is False
    assert "copy word for word: copy it unchanged" in bullet_banned_words_rule("ibm_bullets")
