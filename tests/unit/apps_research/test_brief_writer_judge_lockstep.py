"""The brief writer is told every check its two judges grade, in the judges' own words.

These tests read the prompts the writer is really sent (first draft, correction, and judge repair), and
fail when a judge check has no writer instruction. They also hold the bounds: one correction per answer,
one repair, and no answer that repeats the brief a judge rejected.
"""
from __future__ import annotations

import copy
import dataclasses
import hashlib
import json
from types import SimpleNamespace
from typing import Any

import pytest

from apps_eval.graders.judge.v3_registry import JudgeRubricRegistryV3
from apps_research.config.model_pins import apps_rg_handoff_judge_pin
from apps_research.engines.company_brief import targeting_brief as tb
from apps_research.engines.company_brief_engine import (
    CompanyBriefEngine,
    CompanyBriefUnavailableError,
    _enforce_company_brief_prompt_budget,
)
from apps_research.integrations.apps_rg_handoff import (
    build_apps_rg_handoff_gate_mesh,
    build_apps_rg_targeting_brief_x2_prompt,
)
from apps_research.prompt_assembly import apps_rg_targeting_brief as writer
from apps_research.types import apps_rg_targeting_brief_contract as contract

pytestmark = pytest.mark.timeout(60)

_JOB_PAGE = "https://jobs.example.com/view/1"
_PRODUCT_PAGE = "https://www.example.com/product"
_FINDINGS = {
    "financials_and_growth": (
        f"- Operator briefing: Acme targets closing its funding round by the end of Q1 2027 ({_JOB_PAGE})\n{_JOB_PAGE}"
    ),
    "tech_stack_and_tools": (
        "- Operator briefing: Acme agents are reachable by phone, with smart glasses planned for Q1 2027 "
        f"({_PRODUCT_PAGE})\n{_PRODUCT_PAGE}\n\n"
        f"- Operator briefing: Acme records every step with data and reasoning ({_PRODUCT_PAGE})\n{_PRODUCT_PAGE}"
    ),
}
_JD = "Acme is preparing a funding round targeted to close by end of Q1 2027.\nOwn the agent platform roadmap."
_FUNDING, _PHONE, _RECORDS = 1, 2, 3
_FACT = {
    _FUNDING: "Acme targets closing its funding round by the end of Q1 2027.",
    _PHONE: "Acme agents are reachable by phone, with smart glasses planned for Q1 2027.",
    _RECORDS: "Acme records every step with data and reasoning.",
}
_REJECTED_TOPIC = "how agents record a step with data"
_ANSWER: dict[str, Any] = {
    "company_identified": True,
    "metadata": {"role_title": "", "compensation": "", "reports_to": ""},
    "sections": {
        "beyond_the_job_description": [_RECORDS],
        "company_dna": [],
        "strategy_and_pressure": [_FUNDING],
        "leadership": [],
        "technology": [_PHONE],
        "partnerships": [],
        "recent_events": [],
    },
    "resume_emphasis": [{"topic": _REJECTED_TOPIC, "fact_ids": [_RECORDS]}],
    "outreach_angles": [{"action": "ask about", "topic": "smart glasses planned for 2027", "fact_ids": [_PHONE]}],
    "glosses": [],
}


def _answer(**changes: Any) -> dict[str, Any]:
    return {**copy.deepcopy(_ANSWER), **changes}


_BAD_TOPIC = _answer(resume_emphasis=[{"topic": "agent self-improvement loops", "fact_ids": [_RECORDS]}])
_OTHER_TOPIC = _answer(resume_emphasis=[{"topic": "data and reasoning for a step", "fact_ids": [_RECORDS]}])


class _Writer(tb._CompanyBriefTargetingBriefMixin):
    """The real path with the two model calls replaced: queued answers, and a handoff judge that passes."""

    def __init__(self, answers: list[dict[str, Any]]) -> None:
        self._answers = list(answers)
        self._last_targeting_generation_model_observed = "stub-writer"
        self.prompts: list[str] = []
        self.judged: list[str] = []

    def _call_llm_brief_plan(self, prompt: str) -> Any:
        self.prompts.append(prompt)
        return self._answers.pop(0)

    def _run_apps_rg_handoff_x2_judge(self, *, brief_text: str, **_kwargs: Any) -> dict[str, Any]:
        self.judged.append(brief_text)
        pin = apps_rg_handoff_judge_pin()
        return {
            "status": "PASS",
            "verdict": "PASS",
            "provider_status": "MODEL_BACKED_PASS",
            "model_backed": True,
            "judge_provider": pin.provider,
            "judge_model": pin.model,
            "judge_model_requested": pin.model,
            "judge_name": pin.provider_key,
            "model_observation_status": "OBSERVED_PROVIDER_RESPONSE",
            "thinking_level": pin.reasoning_effort,
            "threshold": 0.75,
            "score": 0.9,
        }

    def write(self, **changes: Any) -> dict[str, Any]:
        kwargs: dict[str, Any] = {
            "topic": "Acme",
            "findings": _FINDINGS,
            "jd_context": {"company_name": "Acme", "content": _JD},
            "jd_anchor": None,
            **changes,
        }
        return self._synthesize_apps_rg_targeting_brief(**kwargs)


def _first_draft_prompt() -> str:
    stub = _Writer([_answer()])
    stub.write()
    return stub.prompts[0]


def _correction_prompt() -> str:
    stub = _Writer([_BAD_TOPIC, _answer()])
    stub.write()
    return stub.prompts[1]


def _repair(answers: list[dict[str, Any]], **spans: str) -> tuple[_Writer, dict[str, Any], str]:
    """A rejected first draft and its judge repair: (the writer, the rejected result, the guidance)."""
    rejected = _Writer([_answer()]).write()
    guidance = CompanyBriefEngine._build_judge_v3_repair_guidance(
        _failed_card(**(spans or {"verified_signal_provenance": _REJECTED_TOPIC})),
        brief_plan=rejected["apps_rg_targeting_brief_plan"],
        handoff_judge_reason="It presents inferred competitive claims as facts.",
    )
    return _Writer(answers), rejected, guidance


def _run_repair(answers: list[dict[str, Any]], **spans: str) -> tuple[_Writer, dict[str, Any], dict[str, Any], str]:
    stub, rejected, guidance = _repair(answers, **spans)
    result = stub.write(
        judge_v3_repair_guidance=guidance, prior_brief_plan=rejected["apps_rg_targeting_brief_plan"]
    )
    return stub, rejected, result, guidance


def _repair_prompt() -> str:
    return _run_repair([_OTHER_TOPIC])[0].prompts[0]


_EVERY_PROMPT = pytest.mark.parametrize(
    "prompt_of", [_first_draft_prompt, _correction_prompt, _repair_prompt], ids=["first_draft", "correction", "repair"]
)


def _profile() -> Any:
    return JudgeRubricRegistryV3.load().get_profile(writer.BRIEF_JUDGE_PROFILE)


def _failed_card(**spans: str) -> SimpleNamespace:
    return SimpleNamespace(
        profile_id=writer.BRIEF_JUDGE_PROFILE,
        failed_check_ids=tuple(spans),
        preflight_failed_gates=(),
        failure_tags=("UNSUPPORTED_EXTRAPOLATION",),
        cold_read_takeaway="The brief overstates the funding timeline.",
        checks={check_id: {"verdict": "NO", "evidence_span": span} for check_id, span in spans.items()},
    )


# ---------------------------------------------------------------- lockstep over the prompts really sent
@_EVERY_PROMPT
def test_writer_is_told_every_brief_judge_check_in_the_judges_words(prompt_of: Any) -> None:
    prompt = prompt_of()
    profile = _profile()
    rules = writer.brief_judge_check_rules()
    assert profile.cold_read_question in prompt
    for check in profile.checks:
        assert f'{rules[check.id]} The reviewer asks: "{check.question}"' in prompt, check.id


@_EVERY_PROMPT
def test_writer_is_told_every_handoff_judge_condition(prompt_of: Any) -> None:
    prompt = prompt_of()
    judge_system, _user = build_apps_rg_targeting_brief_x2_prompt(brief_text="b", jd_text="j", research_notes="n")
    rules = {check.check_id: check.rule for check in writer.HANDOFF_JUDGE_TAUGHT_CHECKS}
    for criterion in contract.APPS_RG_HANDOFF_X2_PASS_CRITERIA:
        assert criterion.passes_when in judge_system, criterion.criterion_id
        assert f'{rules[criterion.criterion_id]} The condition: the brief "{criterion.passes_when}".' in prompt


def _with_profile_checks(monkeypatch: pytest.MonkeyPatch, checks: tuple[Any, ...]) -> None:
    changed = dataclasses.replace(_profile(), checks=checks)
    monkeypatch.setattr(writer.JudgeRubricRegistryV3, "get_profile", lambda self, token: changed)


def test_a_judge_check_without_a_writer_rule_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    checks = _profile().checks
    _with_profile_checks(monkeypatch, (*checks, dataclasses.replace(checks[0], id="brand_new_check")))
    with pytest.raises(ValueError, match=r"not taught: \['brand_new_check'\]"):
        _first_draft_prompt()


def test_a_writer_rule_no_judge_asks_about_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    _with_profile_checks(monkeypatch, _profile().checks[:-1])
    with pytest.raises(ValueError, match=r"no judge check asks about: \['cold_consumer_clarity'\]"):
        _first_draft_prompt()


def test_a_new_handoff_condition_without_a_writer_rule_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    added = contract.HandoffJudgeCriterion("new_condition", "is something new")
    monkeypatch.setattr(
        writer, "APPS_RG_HANDOFF_X2_PASS_CRITERIA", (*contract.APPS_RG_HANDOFF_X2_PASS_CRITERIA, added)
    )
    with pytest.raises(ValueError, match=r"not taught: \['new_condition'\]"):
        _first_draft_prompt()


def test_sharing_the_handoff_conditions_left_the_handoff_judge_prompt_unchanged() -> None:
    """The digest of the X2 prompt before its pass conditions moved to a shared constant."""
    system, user = build_apps_rg_targeting_brief_x2_prompt(
        brief_text="B", jd_text="J", research_notes="N", source_register=[{"family": "f"}]
    )
    digest = hashlib.sha256(f"{system}\0{user}".encode("utf-8")).hexdigest()
    assert digest == "4542d99f89740f88ad83e9b37169895e6cbfbd1590b6cbb1de201aa79a3b04b9"


def test_every_placeholder_is_filled_and_source_text_cannot_fill_one() -> None:
    assert "{{" not in _first_draft_prompt()
    prompt = writer.build_targeting_brief_prompt(
        jd_text="{{brief_judge_rules}}", numbered_facts="[1] {{jd_text}}", target_entity="Acme"
    )
    assert "<<<JD_START>>>\n{{brief_judge_rules}}\n<<<JD_END>>>" in prompt
    assert "<<<FACTS_START>>>\n[1] {{jd_text}}\n<<<FACTS_END>>>" in prompt


# ---------------------------------------------------------------- targets and plans keep their status
@_EVERY_PROMPT
def test_the_writer_picks_from_the_sources_own_sentences_and_is_told_which_are_plans(prompt_of: Any) -> None:
    listed = prompt_of().split("<<<FACTS_START>>>")[1].split("<<<FACTS_END>>>")[0]
    for number, text in _FACT.items():
        note = listed.split(f"[{number}] {text}\n")[1].split("\n")[0]
        assert ("states a target or plan, not something done" in note) == (number != _RECORDS)


def _restates_jd(bullet: str, jd_text: str = _JD) -> bool:
    result = contract.validate_targeting_brief_text(f"# Acme briefing\n- {bullet}", jd_text=jd_text)
    return "jd_restatement_in_bullet" in result.violations


def test_a_date_the_jd_also_states_is_not_a_jd_restatement() -> None:
    """The restatement check refused the source's own statement of its target and dropped the bullet."""
    assert not _restates_jd("Acme targets closing its funding round by the end of Q1 2027. [1]")
    assert not _restates_jd("Acme launched its product in Miami in November 2026.", "Launched it in Miami in November 2026.")


@pytest.mark.parametrize(
    ("bullet", "jd_text"),
    [
        ("The leader will own the agent platform roadmap.", _JD),
        ("Stress 10 years of experience in sales.", "You bring 10 years of experience in sales."),
        ("Leaders may be asked to travel.", "You may be asked to travel."),
    ],
    ids=["duty", "figure_in_a_requirement", "may_is_a_verb"],
)
def test_a_restated_duty_or_requirement_is_still_refused(bullet: str, jd_text: str) -> None:
    assert _restates_jd(bullet, jd_text)


def test_every_later_check_of_a_sealed_brief_agrees_with_the_seal() -> None:
    """The exit gate, the freeze, and the reuse of a brief have its text and the JD, and no research notes."""
    brief = _Writer([_answer()]).write()["apps_rg_targeting_brief_markdown"]
    resealed = contract.seal_targeting_brief(brief, company_name="Acme", jd_text=_JD)
    assert resealed.is_sealed and resealed.company_brief_text == brief
    mesh = build_apps_rg_handoff_gate_mesh(
        run_id="run", trace_root="trace", briefing_text=brief, jd_text=_JD, sidecar={}
    )
    gate = next(verdict for verdict in mesh.verdicts if verdict.gate_id == "G21_OUTPUT_SCHEMA")
    assert (gate.result, gate.reason_codes) == ("PASS", ("targeting_brief_contract_valid",))


def test_a_brief_is_checked_against_the_part_of_a_long_jd_the_prompt_cuts_off() -> None:
    """The freeze and the reuse of a brief read the whole JD; the writer and the judges read a shorter copy."""
    jd = "Plan the work of the harbor team. " * 500 + "Own the ledger that records every step with data and reasoning."
    findings = {
        "leadership": f"- Operator briefing: Rosalind Quill leads the Acme pilots ({_PRODUCT_PAGE}/team)\n{_PRODUCT_PAGE}",
        **_FINDINGS,
    }
    stub = _Writer(
        [
            _answer(
                sections={**_ANSWER["sections"], "beyond_the_job_description": [1], "strategy_and_pressure": [2], "technology": [3]},
                resume_emphasis=[{"topic": "work with pilots", "fact_ids": [1]}],
                outreach_angles=[{"action": "ask about", "topic": "smart glasses", "fact_ids": [3]}],
            )
        ]
    )
    result = stub.write(findings=findings, jd_context={"company_name": "Acme", "content": jd})
    assert "records every step" not in stub.prompts[0], "neither the cut JD nor the offered facts hold it"
    left_out = result["apps_rg_targeting_brief_sidecar"]["facts_left_out"]["restates_the_job_description"]
    assert [item["text"] for item in left_out] == [_FACT[_RECORDS].rstrip(".")]
    assert contract.validate_targeting_brief_text(result["apps_rg_targeting_brief_markdown"], jd_text=jd).valid


def test_no_section_asks_the_writer_for_a_conclusion_the_judge_rejects() -> None:
    sections = writer.load_targeting_brief_prompt_template().split("THE JSON OBJECT", 1)[1]
    for asked in ("likely", "must solve", "meant to solve", "implies", "create urgency"):
        assert asked not in sections, asked


@_EVERY_PROMPT
def test_the_writer_is_told_the_restatement_check_the_contract_runs(prompt_of: Any) -> None:
    rule = contract.jd_restatement_rule()
    assert f"{contract.JD_RESTATEMENT_WINDOW_WORDS} or more JD words in a row" in rule
    assert rule in prompt_of()


# ---------------------------------------------------------------- one correction, then the run stops
def test_a_refused_answer_gets_one_correction_that_names_the_problem() -> None:
    stub = _Writer([_BAD_TOPIC, _answer()])
    result = stub.write()
    first, correction = stub.prompts
    assert correction.startswith(first)
    assert json.dumps(_BAD_TOPIC, ensure_ascii=False) in correction
    assert '- resume_emphasis item 1, topic "agent self-improvement loops": "self", "improvement", "loops": not a word' in correction
    assert len(stub.judged) == 1, "no judge reads a refused answer"
    assert result["apps_rg_targeting_brief_plan"]["answer"] == _answer()
    (attempt,) = stub._attempt_log().to_dict()["attempts"]
    assert [call["step"] for call in attempt["writer_calls"]] == ["draft", "draft_correction"]
    assert [bool(check["violations"]) for check in attempt["contract_checks"]] == [True, False]


def test_a_second_refused_answer_stops_the_run_before_any_judge() -> None:
    stub = _Writer([_BAD_TOPIC, _BAD_TOPIC, _answer()])
    with pytest.raises(CompanyBriefUnavailableError, match="contract_validation_failed.*self-improvement loops"):
        stub.write()
    assert len(stub.prompts) == 2 and stub.judged == []


def test_notes_without_one_usable_sentence_stop_the_run_before_the_writer() -> None:
    stub = _Writer([_answer()])
    with pytest.raises(CompanyBriefUnavailableError, match="no_usable_fact_with_a_source_page"):
        stub.write(findings={"overview": "- Operator briefing: Acme sells software"})
    assert stub.prompts == []


# ---------------------------------------------------------------- what the one repair is told
def test_repair_gets_the_rejected_text_the_judges_question_and_where_it_came_from() -> None:
    wrapped = "Acme records every step\nwith data and reasoning."
    stub, rejected, result, guidance = _run_repair(
        [_OTHER_TOPIC], verified_signal_provenance=_REJECTED_TOPIC, cold_consumer_clarity=wrapped
    )
    (prompt,) = stub.prompts
    questions = {check.id: check.question for check in _profile().checks}
    rules = writer.brief_judge_check_rules()
    topic_part, clarity_part = guidance.split("FAILED CHECK cold_consumer_clarity")
    for check_id, span, part in (
        ("verified_signal_provenance", _REJECTED_TOPIC, topic_part),
        ("cold_consumer_clarity", wrapped, clarity_part),
    ):
        assert f"<<<REJECTED_START>>>\n{span}\n<<<REJECTED_END>>>" in part  # line wraps kept, not escaped
        assert f'"{questions[check_id]}" and answered NO' in part
        assert f"The rule it breaks: {rules[check_id]}" in part
    assert f'It was printed from: resume_emphasis item 1 (topic "{_REJECTED_TOPIC}", fact {_RECORDS})' in topic_part
    assert f'It was printed from: fact {_RECORDS} in section "beyond_the_job_description"' in clarity_part
    assert "The brief overstates the funding timeline." in guidance
    assert "What the second reviewer said of the same draft: It presents inferred" in guidance
    assert "not only the quoted one" in guidance
    assert guidance in prompt
    assert rejected["apps_rg_targeting_brief_markdown"] in prompt
    assert json.dumps(_answer(), ensure_ascii=False) in prompt
    # The repair changed a topic; every fact still stands in its source's words.
    repaired = " ".join(result["apps_rg_targeting_brief_markdown"].split())
    assert _REJECTED_TOPIC not in repaired
    assert all(text in repaired for text in _FACT.values())


def test_a_repair_that_prints_the_rejected_brief_again_is_corrected_once() -> None:
    stub, _rejected, result, _guidance = _run_repair([_answer(), _OTHER_TOPIC])
    assert "prints the same briefing the reviewers rejected" in stub.prompts[1]
    assert "data and reasoning for a step" in result["apps_rg_targeting_brief_markdown"]
    (attempt,) = stub._attempt_log().to_dict()["attempts"]
    assert attempt["kind"] == "judge_repair"
    assert [call["step"] for call in attempt["writer_calls"]] == ["judge_repair", "judge_repair_correction"]


def test_a_repair_that_changes_nothing_twice_never_reaches_a_judge() -> None:
    stub, rejected, guidance = _repair([_answer(), _answer()])
    with pytest.raises(CompanyBriefUnavailableError, match="prints the same briefing"):
        stub.write(judge_v3_repair_guidance=guidance, prior_brief_plan=rejected["apps_rg_targeting_brief_plan"])
    assert stub.judged == []


def test_repair_guidance_never_cuts_a_long_rejected_passage() -> None:
    span = "Acme says " + " ".join(f"word{i}" for i in range(120))
    guidance = CompanyBriefEngine._build_judge_v3_repair_guidance(
        _failed_card(verified_signal_provenance=span),
        brief_plan=_Writer([_answer()]).write()["apps_rg_targeting_brief_plan"],
    )
    assert span in guidance
    assert "It was printed from" not in guidance, "no printed line holds this passage"


def _fits_input_cap(prompt: str) -> bool:
    try:
        _enforce_company_brief_prompt_budget(prompt)
    except CompanyBriefUnavailableError:
        return False
    return True


def test_the_longest_job_can_still_be_written_corrected_and_repaired(monkeypatch: pytest.MonkeyPatch) -> None:
    """Notes and job description at their limits, four failed checks: every prompt fits the input cap."""
    line = f"- Operator briefing: Acme plans to ship product line {{0}} for buyers in 2027 {'harbormasters ' * 19}({_JOB_PAGE}/{{0}})"
    findings = {f"family_{n}": "\n".join(line.format(f"{n}{i:02d}") for i in range(20)) for n in range(10)}
    jd_context = {"company_name": "Acme", "content": "Own the roadmap for the agent platform. " * 600}
    shown = _answer(
        sections={**_ANSWER["sections"], "beyond_the_job_description": [2], "strategy_and_pressure": [3, *range(8, 30)], "technology": [4]},
        resume_emphasis=[{"topic": "product lines for buyers", "fact_ids": [n]} for n in range(1, 7)],
        outreach_angles=[{"action": "mention", "topic": "product lines for buyers", "fact_ids": [n]} for n in range(1, 6)],
    )
    refused = {**shown, "resume_emphasis": [{"topic": "synergy", "fact_ids": [n]} for n in range(1, 7)]}
    first = _Writer([shown])
    rejected = first.write(findings=findings, jd_context=jd_context)
    assert len(rejected["apps_rg_targeting_brief_markdown"]) > 7_000
    guidance = CompanyBriefEngine._build_judge_v3_repair_guidance(
        _failed_card(**{check.id: "Acme plans to ship product line" for check in _profile().checks}),
        brief_plan=rejected["apps_rg_targeting_brief_plan"],
    )
    repair = _Writer([refused, refused])
    with pytest.raises(CompanyBriefUnavailableError, match="synergy"):
        repair.write(
            findings=findings,
            jd_context=jd_context,
            judge_v3_repair_guidance=guidance,
            prior_brief_plan=rejected["apps_rg_targeting_brief_plan"],
        )
    prompts = [*first.prompts, *repair.prompts]
    assert len(prompts) == 3 and all(_fits_input_cap(prompt) for prompt in prompts)
    monkeypatch.setenv("APPS_RESEARCH_MAX_INPUT_TOKENS", str(len(prompts[-1]) // 40))
    assert not _fits_input_cap(prompts[-1]), "the cap is read at each call"
