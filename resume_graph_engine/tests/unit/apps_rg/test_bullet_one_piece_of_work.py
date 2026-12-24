"""apps-test-model: LAW. A bullet tells one piece of work, and never opens and continues on the same verb.

The Slalom redraft of 12/23/2026 read "Architected a fully local audio path ..., and architected multimodal AI
advisory workflows ...", which a whole-resume judge failed. Three producer texts led there: the slot's mandatory
result named other work than its first statement, the writer was told to join another statement's work "with
'and' in its own clause", and the repair note for the first draft said the same.
"""
from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest

from apps_rg.runtime.contracts.prompt_validator_vocab_ssot import (
    bullet_business_outcome_proof_rule,
    bullet_metric_detail_note,
    bullet_one_work_rule,
    bullet_quantified_proof_note,
    bullet_repeated_opening_verbs,
)
from apps_rg.runtime.contracts.metric_lexical_primitives import is_quantified_metric_outcome_text
from apps_rg.runtime.judges.judge_evidence_statements import judge_evidence_block
from apps_rg.runtime.quality.result_binding import result_binding_gate_row
from apps_rg.runtime.reasoning.bullet_pool_reselection import _bullet_line_limits
from apps_rg.runtime.sections.role_episode import lane_generation
from apps_rg.runtime.sections.role_episode.prompt_compiler import _allocated_proof_lines
from apps_rg.runtime.sections.role_episode.x2_gates import run_slalom_bullets_x2_gates
from apps_rg.runtime.validators.bullet_quality_floor_x2 import (
    check_bullet_technical_specificity_floor,
    check_experience_bullet_evidence_density,
)
from apps_rg.runtime.validators.narrative_quality_x2 import check_narrative_technical_specificity
from apps_rg.runtime.validators.ibm_bullets_x2 import run_ibm_bullets_x2_gates
from apps_rg.runtime.validators.unify_bullets_x2 import run_unify_bullets_x2_gates
from tests.unit.apps_rg.test_bullet_cliche_opener import _bullet_prompts

_TWO_PROJECTS = (
    "Architected a fully local, isolated audio path with startup under 200 milliseconds, and architected "
    "multimodal AI advisory workflows for executive decisions."
)
_ONE_WORK = (
    "Architected a fully local audio path that started in under 200 milliseconds and delivered streamed advisory "
    "responses for executive decisions."
)


@pytest.mark.parametrize("section_id", ["ibm_bullets", "unify_bullets", "slalom_bullets", "insurtech_bullets"])
def test_every_bullet_writer_is_told_one_piece_of_work_and_no_repeated_verb(section_id: str) -> None:
    prompt = _bullet_prompts()[section_id]
    assert bullet_one_work_rule() in prompt
    assert "join work from another statement only with 'and'" not in prompt


@pytest.mark.parametrize("section_id", ["ibm_bullets", "unify_bullets", "slalom_bullets", "insurtech_bullets"])
def test_every_bullet_writer_is_told_one_point_once_with_the_whole_resume_question(section_id: str) -> None:
    from apps_rg.runtime.judges.v3_section_judge import render_section_v3_rubric
    from apps_rg.runtime.judges.writer_taught_judge_checks import judge_check_questions

    prompt = _bullet_prompts()[section_id]
    question = judge_check_questions("full_resume_coherence")["consistent_executive_voice"]
    assert prompt.count("ONE PIECE OF WORK, ONE POINT PER BULLET:") == 1
    assert f'{bullet_one_work_rule()} The judges ask: "{question}"' in prompt
    assert question in render_section_v3_rubric("full_resume_coherence")
    # Nothing beside it asks for every listed part, or allows one bullet a part list.
    for text in ("state every one of them", "Dense mechanism inventory", "stays credited to all of them"):
        assert text not in prompt, (section_id, text)


def test_a_review_that_stops_asking_the_voice_check_refuses_the_rule(monkeypatch: pytest.MonkeyPatch) -> None:
    from apps_rg.runtime.judges import writer_taught_judge_checks as taught

    real = taught.judge_check_questions
    monkeypatch.setattr(
        taught, "judge_check_questions",
        lambda s: {k: v for k, v in real(s).items() if k != "consistent_executive_voice"},
    )
    with pytest.raises(ValueError, match="consistent_executive_voice"):
        taught.whole_resume_bullet_voice_rule()


def test_every_bullet_rewrite_turn_is_told_the_rule() -> None:
    assert bullet_one_work_rule() in _bullet_line_limits()
    assert lane_generation.bullet_one_work_rule is bullet_one_work_rule


def test_only_bullet_writers_are_told_to_leave_other_work_out() -> None:
    packet = [{"fact_id": "f1", "claim_text": "Built governed underwriting analytics for insurer operations."}]
    assert "leave work only another statement tells out of the bullet" in judge_evidence_block(packet, bullet_lane=True)
    assert "join work from another statement only with 'and' in its own clause" in judge_evidence_block(packet)


def test_the_repair_note_never_asks_a_bullet_for_a_second_project() -> None:
    packet = [
        {"fact_id": "f1", "claim_text": "Built governed underwriting analytics for insurer operations."},
        {"fact_id": "f2", "claim_text": "Compressed commercial underwriting turnaround by 52% across carriers."},
    ]
    row = {"bullet_id": "b", "bullet_text": "Compressed underwriting turnaround by 52%.", "result_statement_id": "f1#1"}
    bullet_note = result_binding_gate_row("slalom_bullets", [row], packet)["failure_reason"]
    assert "never as the cause or as a second project" in bullet_note and "joined with 'and'" not in bullet_note
    assert "joined with 'and'" in result_binding_gate_row("executive_summary", [row], packet)["failure_reason"]


def test_a_result_line_that_names_what_was_built_is_the_bullets_own_work() -> None:
    rule = bullet_business_outcome_proof_rule("Architected a 100% local audio airgap (<200ms startup)")
    assert "never X as a second clause of a bullet about other work" in rule


@pytest.mark.parametrize(
    ("text", "repeated"),
    [
        (_TWO_PROJECTS, ["architected"]),
        ("Architected and led client delivery for a utility, and led its platform move.", ["led"]),
        (_ONE_WORK, []),
        ("Built a purpose-built review tool that delivered faster audits.", []),
        ("Delivered a claims platform, delivering faster settlement.", []),
        ("Led delivery and sales, and sales grew.", []),
        ("Built", []),
        ("Automated controls with automated tests.", []),
        ("Automated controls and automated tests for cloud releases.", []),
        ("Automated controls, automated tests, and automated reviews.", []),
        ("Led an initiative led by the board.", []),
        ("Automated controls and automated the release tests.", ["automated"]),
        ("Built pipelines and built models.", ["built"]),
        ("", []),
    ],
)
def test_the_check_reads_only_an_opening_verb_written_again(text: str, repeated: list[str]) -> None:
    assert bullet_repeated_opening_verbs(text) == repeated


@pytest.mark.parametrize("section_id", ["slalom_bullets", "ibm_bullets", "unify_bullets"])
@pytest.mark.parametrize(("text", "passes"), [(_TWO_PROJECTS, False), (_ONE_WORK, True)])
def test_every_bullet_section_runs_the_check(section_id: str, text: str, passes: bool) -> None:
    bid = f"bul_{section_id.removesuffix('_bullets')}_001"
    bullets = [{"bullet_id": bid, "bullet_text": text, "source_fact_ids": [bid]}]
    if section_id == "slalom_bullets":
        gates: list[dict[str, Any]] = run_slalom_bullets_x2_gates(
            l2={"bullets": bullets, "claim_ledger": []}, allowed=[bid], runtime_generation_status="REAL_LLM"
        )
    else:
        run = run_ibm_bullets_x2_gates if section_id == "ibm_bullets" else run_unify_bullets_x2_gates
        rows = run(
            bullets=bullets, parsed_output={"bullets": bullets}, claim_ledger=[], allowed_fact_ids={bid}, jd_text="",
            runtime_generation_status="REAL_LLM",
        )
        gates = [{"gate_id": g.gate_id, "pass": g.pass_, "failure_reason": g.failure_reason} for g in rows]
    gate = next(g for g in gates if g["gate_id"] == f"x2_{section_id}_bullet_repeated_opening_verb")
    assert gate["pass"] is passes
    assert passes or f"{bid}: architected" in gate["failure_reason"]
    assert passes or "where its slot has an approved result, keep that result" in gate["failure_reason"]


def test_a_fortune_rank_counts_nothing() -> None:
    """Read as "200 ... client", it passed a slot whose approved text states no result as a slot that states one."""
    assert not is_quantified_metric_outcome_text("Architected a runtime for a Fortune 200 utility client")
    assert is_quantified_metric_outcome_text("Led engagements for Fortune 500 enterprises and 12 clients")
    assert is_quantified_metric_outcome_text("Served 200 clients")


@pytest.mark.parametrize(
    "rank",
    ["Fortune 500 clients", "a Fortune-500 client", "Global 2000 clients", "Forbes Global 2000 customers", "S&P 500 clients",
     "Fortune 100/500 clients", "Fortune 500 and Global 2000 customers", "FTSE 100 institutions"],
)
def test_a_published_company_list_is_a_rank_and_no_result(rank: str) -> None:
    text = f"Architected a runtime on AWS Bedrock for {rank}"
    assert not is_quantified_metric_outcome_text(text)
    assert not check_experience_bullet_evidence_density("b", text).passed
    assert is_quantified_metric_outcome_text(f"{text} and 12 platforms")


def test_a_slot_whose_approved_text_states_no_result_is_never_asked_for_a_result_verb() -> None:
    detail = "typed contracts for inter-agent communication and workflow boundary validation"
    alloc = {"metric_outcome_id": "metric_x", "metric_text": detail, "proof_kind": "", "proof_text": ""}
    (line,) = _allocated_proof_lines(alloc, bullet_lane=True)
    assert detail in line and bullet_metric_detail_note(slot_has_result=False) in line and "mandatory_result" not in line
    assert "not said to be eliminated" in line
    stated = {**alloc, "proof_kind": "business_outcome", "proof_text": "Moved agents to a shared runtime, cutting latency."}
    assert bullet_metric_detail_note() in _allocated_proof_lines(stated, bullet_lane=True)[0]


def test_a_result_verb_says_only_what_the_evidence_says_happened() -> None:
    assert "never becomes old code 'eliminated'" in bullet_business_outcome_proof_rule("Migrated wrappers to a new runtime")


def test_an_approved_sentence_that_opens_with_its_action_is_the_whole_bullet() -> None:
    whole = "Modernized cloud risk systems with grid computing, cutting stress tests from weeks to hours"
    label = "stress tests cut from weeks to hours with grid computing"
    assert "whole bullet by itself" in bullet_quantified_proof_note(label, whole)
    # Without a named technology the bullet check refuses the sentence alone, so the writer is not told to end there.
    note = bullet_quantified_proof_note(label, whole.replace("cloud ", ""))
    assert "opens with this approved sentence" in note
    assert "whole bullet by itself" not in note and "needs a named technology" in note
    assert "tell the work first" in bullet_quantified_proof_note(label, "Risk modernization compressed stress tests from weeks to hours")


APPROVED_STRESS_TEST_SENTENCE = (
    "Modernized risk systems with containerized high-performance computing, cutting bank capital and derivative "
    "stress tests from weeks to hours."
)


@pytest.mark.parametrize("term", ["non-cloud", "ML-free", "API-less"])
def test_a_technology_said_to_be_absent_is_not_a_named_one(term: str) -> None:
    text = "Rebuilt the {} intake process with branch managers, cutting handoffs for the claims group."
    assert not check_bullet_technical_specificity_floor("B1", text.format(term)).passed
    assert check_bullet_technical_specificity_floor("B1", text.format("cloud")).passed
    intro = "Directed the {} intake program for the claims group."
    assert not check_narrative_technical_specificity(intro.format(term)).passed
    assert check_narrative_technical_specificity(intro.format("hybrid-cloud")).passed


def test_the_approved_result_is_never_a_part_to_leave_out() -> None:
    rule = bullet_one_work_rule()
    assert "approved result, with its figure or in words, is never a part to leave out" in rule
    assert "only a bullet whose slot has no approved result may state how the work was achieved instead" in rule
    assert "result or how it was achieved" not in rule and rule in _bullet_line_limits()


def test_a_whole_resume_review_that_stops_asking_the_taught_question_fails_at_import(monkeypatch: pytest.MonkeyPatch) -> None:
    import importlib

    from apps_rg.runtime.judges import v3_section_judge, writer_taught_judge_checks as taught

    real = v3_section_judge.get_apps_rg_v3_profile

    def without_the_question(section_id: str) -> Any:
        profile = real(section_id)
        if section_id != taught.WHOLE_RESUME_PROFILE_SECTION:
            return profile
        return SimpleNamespace(checks=[c for c in profile.checks if c.id != "consistent_executive_voice"])

    with monkeypatch.context() as patched:
        patched.setattr(v3_section_judge, "get_apps_rg_v3_profile", without_the_question)
        with pytest.raises(ValueError, match="consistent_executive_voice"):
            importlib.reload(taught)
    importlib.reload(taught)


@pytest.mark.parametrize("check", [check_experience_bullet_evidence_density, check_bullet_technical_specificity_floor])
def test_hpc_spelled_out_is_the_technology_the_checks_already_accept(check: Any) -> None:
    assert check("b", APPROVED_STRESS_TEST_SENTENCE).passed
    for spelling in ("HPC", "High Performance Computing"):
        assert check("b", APPROVED_STRESS_TEST_SENTENCE.replace("high-performance computing", spelling)).passed, spelling
    for vague in ("high performance", "computing", "high-performance teams"):
        assert not check("b", APPROVED_STRESS_TEST_SENTENCE.replace("containerized high-performance computing", vague)).passed, vague
