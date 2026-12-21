"""The brief writer is told every check its two judges grade, in the judges' own words.

A live brief was rejected twice for a funding target and a planned launch written as "dated
commitments", and for a sentence whose "both" named nothing. Its writer had been told neither check.
These tests read the prompts the writer is really sent (first draft and repair), and fail when a judge
check has no writer instruction.
"""
from __future__ import annotations

import dataclasses
import hashlib
from types import SimpleNamespace
from typing import Any

import pytest

from apps_eval.graders.judge.v3_registry import JudgeRubricRegistryV3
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
_NOTES = "\n\n".join(f"### {family}\n{blob}" for family, blob in _FINDINGS.items())
_JD = "Acme is preparing a funding round targeted to close by end of Q1 2027.\nOwn the agent platform roadmap."
_REJECTED_STATUS = "Q1 2027 carries two dated commitments: the funding round close and the planned smart glasses access. [1][2]"
_REJECTED_PRONOUN = "The leader likely has to keep both\nhonest, so custom work becomes repeatable product."
_DRAFT = "\n".join(
    [
        "# Acme - Chief AI Officer briefing packet",
        "## Beyond the Job Description",
        _REJECTED_PRONOUN,
        "",
        "## Recent Events & Urgency",
        f"- {_REJECTED_STATUS}",
        "",
        "## Sources",
        f"- [1] Jobs, 2026: Chief AI Officer. {_JOB_PAGE}",
        f"- [2] Acme, 2026: Product. {_PRODUCT_PAGE}",
    ]
)


def _first_draft_prompt() -> str:
    return writer.build_targeting_brief_prompt(jd_text=_JD, research_notes=_NOTES, target_entity="Acme")


def _repair_prompt(**overrides: Any) -> str:
    sent: list[str] = []

    class _Writer(tb._CompanyBriefTargetingBriefMixin):
        def _call_llm_plain_markdown(self, prompt: str) -> str:
            sent.append(prompt)
            return "# Acme brief"

    kwargs: dict[str, Any] = {
        "company_name": "Acme",
        "draft_markdown": _DRAFT,
        "jd_text": _JD,
        "research_notes": _NOTES,
        "gate_verdict": "PASS",
        "gate_reason": "judge_v3_repair",
        "violations": ("judge_v3_failed",),
        **overrides,
    }
    _Writer()._repair_apps_rg_targeting_brief_markdown(**kwargs)
    return sent[0]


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
@pytest.mark.parametrize("prompt_of", [_first_draft_prompt, _repair_prompt], ids=["first_draft", "repair"])
def test_writer_is_told_every_brief_judge_check_in_the_judges_words(prompt_of: Any) -> None:
    prompt = prompt_of()
    profile = _profile()
    rules = writer.brief_judge_check_rules()
    assert profile.cold_read_question in prompt
    for check in profile.checks:
        assert f'{rules[check.id]} The reviewer asks: "{check.question}"' in prompt, check.id


@pytest.mark.parametrize("prompt_of", [_first_draft_prompt, _repair_prompt], ids=["first_draft", "repair"])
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
        jd_text="{{brief_judge_rules}}", research_notes=_NOTES, target_entity="Acme"
    )
    assert "<<<JD_START>>>\n{{brief_judge_rules}}\n<<<JD_END>>>" in prompt


# ---------------------------------------------------------------- targets and plans keep their status
def test_targets_and_plans_in_the_notes_are_listed_word_for_word() -> None:
    statements = writer.source_status_statements(_NOTES)
    assert [s.split(" (http")[0] for s in statements] == [
        "Operator briefing: Acme targets closing its funding round by the end of Q1 2027",
        "Operator briefing: Acme agents are reachable by phone, with smart glasses planned for Q1 2027",
    ]
    for prompt in (_first_draft_prompt(), _repair_prompt()):
        assert all(f"- {statement}" in prompt for statement in statements)
    assert writer.source_status_block("- Acme sells software (https://a.example)\nhttps://a.example").startswith("(none")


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
    """A live brief both judges passed was then refused by the exit gate, which has no research notes."""
    brief = "\n".join(
        [
            "# Acme - Chief AI Officer briefing packet",
            "",
            "## Company Strategy & Operating Pressure",
            "- Acme targets closing its funding round by the end of Q1 2027. [1]",
            "",
            "## AI, Data, Platform, Architecture Signals",
            "- Acme agents are reachable by phone, with smart glasses planned for Q1 2027. [2]",
            "",
            "## Recent Events & Urgency",
            "- Acme records every step with data and reasoning. [2]",
            "",
            "## Sources",
            f"- [1] Jobs, 2026: Chief AI Officer. {_JOB_PAGE}",
            f"- [2] Acme, 2026: Product. {_PRODUCT_PAGE}",
        ]
    )
    sealed = contract.seal_targeting_brief(
        brief, company_name="Acme", jd_text=_JD, research_notes=_NOTES, require_sources=True
    )
    assert sealed.is_sealed, sealed.violations
    # The freeze and the reuse of a brief seal it again without the notes.
    resealed = contract.seal_targeting_brief(sealed.company_brief_text, company_name="Acme", jd_text=_JD)
    assert resealed.is_sealed and resealed.company_brief_text == sealed.company_brief_text
    mesh = build_apps_rg_handoff_gate_mesh(
        run_id="run", trace_root="trace", briefing_text=sealed.company_brief_text, jd_text=_JD, sidecar={}
    )
    gate = next(verdict for verdict in mesh.verdicts if verdict.gate_id == "G21_OUTPUT_SCHEMA")
    assert (gate.result, gate.reason_codes) == ("PASS", ("targeting_brief_contract_valid",))


def test_no_section_asks_the_writer_for_a_conclusion_the_judge_rejects() -> None:
    """The sections used to ask for the tension the role exists to solve, which no source states."""
    sections = writer.load_targeting_brief_prompt_template().split("REQUIRED FORMAT", 1)[1]
    for asked in ("likely", "must solve", "meant to solve", "implies", "create urgency"):
        assert asked not in sections, asked


def test_the_writer_is_told_the_restatement_check_the_contract_runs() -> None:
    rule = contract.jd_restatement_rule()
    assert f"{contract.JD_RESTATEMENT_WINDOW_WORDS} or more consecutive words of the JD" in rule
    assert rule in _first_draft_prompt() and rule in _repair_prompt()


# ---------------------------------------------------------------- what the one repair is told
def test_repair_gets_the_rejected_text_the_judges_question_and_the_source_sentences() -> None:
    guidance = CompanyBriefEngine._build_judge_v3_repair_guidance(
        _failed_card(verified_signal_provenance=_REJECTED_STATUS, cold_consumer_clarity=_REJECTED_PRONOUN),
        draft_markdown=_DRAFT,
        findings=_FINDINGS,
        company_name="Acme",
    )
    prompt = _repair_prompt(extra_guidance=guidance)
    questions = {check.id: check.question for check in _profile().checks}
    rules = writer.brief_judge_check_rules()
    status_part, clarity_part = guidance.split("FAILED CHECK cold_consumer_clarity")
    for check_id, span, part in (
        ("verified_signal_provenance", _REJECTED_STATUS, status_part),
        ("cold_consumer_clarity", _REJECTED_PRONOUN, clarity_part),
    ):
        assert f"<<<REJECTED_START>>>\n{span}\n<<<REJECTED_END>>>" in part  # line wraps kept, not escaped
        assert f'"{questions[check_id]}" and answered NO' in part
        assert f"The rule it breaks: {rules[check_id]}" in part
    assert "- Operator briefing: Acme targets closing its funding round by the end of Q1 2027" in status_part
    assert "with smart glasses planned for Q1 2027" in status_part
    assert "records every step" not in status_part  # shares nothing with the rejected passage
    assert "The brief overstates the funding timeline." in guidance
    assert "not only the quoted one" in guidance
    assert guidance in prompt


def test_repair_is_pointed_at_every_sentence_that_draws_a_conclusion() -> None:
    """The judge quotes one example per check; the repair fixed that one and left the next one standing."""
    draft = _DRAFT.replace(
        "## Recent Events & Urgency",
        "Acme records every step. Governance is therefore a\nstated competitive claim.\n\n## Recent Events & Urgency",
    )
    found = writer.conclusion_sentences(draft)
    assert found == [" ".join(_REJECTED_PRONOUN.split()), "Governance is therefore a stated competitive claim."]
    guidance = CompanyBriefEngine._build_judge_v3_repair_guidance(
        _failed_card(verified_signal_provenance=_REJECTED_STATUS),
        draft_markdown=draft,
        findings=_FINDINGS,
        company_name="Acme",
        handoff_judge_reason="It presents inferred competitive claims as facts.",
    )
    checklist = guidance.split("SENTENCES THAT MAY DRAW THEIR OWN CONCLUSION")[1]
    assert all(f"- {sentence}" in checklist for sentence in found)
    assert "What the second reviewer said of the same draft: It presents inferred" in guidance


def test_repair_guidance_never_cuts_a_long_rejected_passage() -> None:
    span = "Acme says " + " ".join(f"word{i}" for i in range(120))
    guidance = CompanyBriefEngine._build_judge_v3_repair_guidance(
        _failed_card(verified_signal_provenance=span),
        draft_markdown=f"- {span}",
        findings=_FINDINGS,
        company_name="Acme",
    )
    assert span in guidance
    assert "No research note says anything close to this passage" in guidance


def test_the_passage_around_a_span_is_its_own_bullet_or_paragraph() -> None:
    assert tb._passage_around(_DRAFT, _REJECTED_PRONOUN) == " ".join(_REJECTED_PRONOUN.split())
    assert tb._passage_around(_DRAFT, "two dated commitments") == _REJECTED_STATUS
    assert tb._passage_around(_DRAFT, "not in the draft") == ""


def _fits_input_cap(prompt: str) -> bool:
    try:
        _enforce_company_brief_prompt_budget(prompt)
    except CompanyBriefUnavailableError:
        return False
    return True


def test_the_longest_job_can_still_be_written_and_repaired(monkeypatch: pytest.MonkeyPatch) -> None:
    """Notes and job description at their limits, four failed checks: both prompts fit the input cap."""
    line = f"- Operator briefing: Acme plans to ship product line {{}} for buyers in 2027 {'x' * 300} ({_JOB_PAGE})"
    notes = "\n".join(line.format(i) for i in range(200))[:48_000]
    jd = "Own the roadmap for the agent platform. " * 300
    assert _fits_input_cap(writer.build_targeting_brief_prompt(jd_text=jd, research_notes=notes, target_entity="Acme"))
    draft = ("- Acme plans to ship product lines for buyers in 2027. [1]\n" * 140)[:8_000]
    span = "Acme plans to ship product lines for buyers in 2027. [1]"
    guidance = CompanyBriefEngine._build_judge_v3_repair_guidance(
        _failed_card(**{check.id: span for check in _profile().checks}),
        draft_markdown=draft,
        findings={"product": notes},
        company_name="Acme",
    )
    repair = _repair_prompt(draft_markdown=draft, jd_text=jd, research_notes=notes, extra_guidance=guidance)
    assert _fits_input_cap(repair)
    monkeypatch.setenv("APPS_RESEARCH_MAX_INPUT_TOKENS", "24000")  # the earlier default refused this repair
    assert not _fits_input_cap(repair)


# ---------------------------------------------------------------- scrubs no longer cut sentences in half
def test_a_dropped_restatement_bullet_takes_its_wrapped_lines_with_it() -> None:
    markdown = "- Own the agent platform\n  roadmap across regions\n- Acme sells to insurers\n  in two countries\n\nText."
    out = CompanyBriefEngine._drop_jd_restatement_bullets(
        markdown, ("jd_restatement_in_bullet_text:Own the agent platform",)
    )
    assert out == "- Acme sells to insurers\n  in two countries\n\nText."
