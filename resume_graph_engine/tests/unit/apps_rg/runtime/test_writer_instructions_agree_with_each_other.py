"""The writer's instructions do not pull against each other, or against what the reviewers ask.

Each case is a first draft that followed one instruction and was marked down under another.
"""
from __future__ import annotations

from typing import Any

from apps_rg.runtime.c0.allocation.detail_ownership import decide_detail_ownership
from apps_rg.runtime.contracts.prompt_validator_vocab_ssot import (
    BULLET_FINISHED_WORK_RULE,
    bullet_metric_detail_note,
    bullet_resultless_slots_rule,
    reserved_details_prompt_block,
)
from apps_rg.runtime.judges.section_role_needs_block import SECTION_ROLE_NEEDS_KEY, render_writer_role_needs_block
from apps_rg.runtime.sections.ibm_narrative_pa import ibm_need_wording_rule, ibm_remit_focus

NEED = {"requirement_id": "jdreq:1", "requirement": "Build AI products", "statement": "Built NLP systems that read claims files.", "source": "job_posting"}


def _scope(theme: str) -> str:
    led = {"root_bundle_theme": theme, "root_claim_outcome": "Generated $9M in revenue and grew margins 12%."}
    plan = {
        "assignments": [
            {"section_id": "executive_summary", "root_id": "reb_led", **led},
            {"section_id": "acme_narrative", "root_id": "reb_led", "counts_toward_global_uniqueness": False, **led},
        ]
    }
    block = reserved_details_prompt_block({"detail_ownership": decide_detail_ownership(plan)["acme_narrative"]})
    return block.split("<ROLE_SCOPE>")[1]


def test_the_word_run_limit_quotes_the_wording_it_is_measured_on() -> None:
    theme = "Turned platform services into repeatable products and led 40 software engineers"
    scope = _scope(theme)
    assert f'which includes: "{theme}"' in scope and "role-needs list or the evidence prints the same words" in scope
    assert "$9M" not in scope and "12%" not in scope


def test_a_wording_that_carries_the_summarys_own_figures_is_not_quoted() -> None:
    scope = _scope("Led 40 software engineers across 17 enterprise AI charters")
    assert "17 enterprise" not in scope and "which includes" not in scope and "consecutive words of that fact's wording." in scope


def _payload(needs: list[dict[str, Any]]) -> dict[str, Any]:
    return {"proof_pool_metadata": {"selected_graph_evidence_plan": {SECTION_ROLE_NEEDS_KEY: needs}}}


def test_a_listed_need_is_told_even_when_no_finished_bullet_tells_it() -> None:
    rule = ibm_need_wording_rule(_payload([NEED]), "- bul_ibm_001: Moved reporting to shared services.")
    assert "THE LISTED NEEDS COME FIRST" in rule and "cites the id whose statement tells it" in rule
    assert "nlp" in rule, "the short name the mechanism check would refuse is named before the draft"
    assert "nlp" not in ibm_need_wording_rule(_payload([NEED]), "- bul_ibm_001: Built NLP readers.")
    assert "FIXED ROLE NEEDS" in ibm_remit_focus(_payload([NEED]))


def test_a_section_with_no_listed_need_keeps_its_own_focus() -> None:
    assert ibm_need_wording_rule({}, "") == "" and "FIXED ROLE NEEDS" not in ibm_remit_focus({})


def test_plain_words_keep_the_kind_of_technology() -> None:
    assert "work with AI that is told as plain software" in render_writer_role_needs_block("ibm_narrative", [NEED])


def test_work_without_a_result_is_not_told_with_a_tail() -> None:
    note = bullet_metric_detail_note(slot_has_result=False)
    assert "then what it was delivered with" not in note and "never as an add-on" in note
    assert "not as one more part hung on" in BULLET_FINISHED_WORK_RULE
    assert "who uses it and what they do with it" in bullet_resultless_slots_rule(["bul_x_001"])
