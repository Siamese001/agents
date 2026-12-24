"""The writer's answer names facts by number; the program prints them, and refuses an answer it cannot print."""
from __future__ import annotations

import copy
import re
from typing import Any

import pytest

from apps_research.engines.company_brief.brief_facts import FactSheet, collect_brief_facts
from apps_research.engines.company_brief.brief_plan import (
    BRIEF_PLAN_SCHEMA,
    NO_FACT_LINE,
    BriefInputs,
    compose_brief,
    locate_passage,
    numbered_facts,
)
from apps_research.types.apps_rg_targeting_brief_contract import (
    BRIEFING_PROFILES,
    validate_targeting_brief_text,
)

pytestmark = pytest.mark.timeout(60)

_JD = (
    "Head of Port AI at Larkfield. Reports to the Chief Product Officer. Base salary $180,000 to $210,000.\n"
    "Own the roadmap for the berth planning product and evaluate models before release."
)
_SITE = "https://larkfield.example"
_NOTES = f"""### company_basics
- Operator briefing: Harbor Desk is a berth planner built for teams of 1 to 10 ({_SITE}/desk)
- Operator briefing: Larkfield offers rollout services (assessment, planning) and custom development ({_SITE}/services)
- Operator briefing: Larkfield will own the roadmap for the berth planning product ({_SITE}/jobs)

### tech_stack_and_tools
- Operator briefing: Nothing leaves the port without human approval, and agents can escalate to a human expert ({_SITE}/desk)
- Operator briefing: A Run Quality agent reviews each run and proposes improved versions ({_SITE}/agents)
- Operator briefing: Stored data stays in Norway apart from DPA exceptions ({_SITE}/privacy)

### financials_and_growth
- Operator briefing: Larkfield targets closing its funding round by the end of Q1 2027 ({_SITE}/jobs)

### recent_news_and_signals
- Larkfield opens a Miami office - Port Weekly: Source: Port Weekly. (Article published Mon, 02 Nov 2026 08:00:00 GMT.) Larkfield opens a Miami office (https://news.example/larkfield-miami)
"""
_DESK, _SERVICES, _APPROVAL, _REVIEW, _DPA, _FUNDING, _MIAMI = range(1, 8)


def _inputs(notes: str = _NOTES, *, sheet: FactSheet | None = None) -> BriefInputs:
    return BriefInputs(
        topic="Larkfield",
        company_name="Larkfield",
        job_title="Head of Port AI",
        jd_text=_JD,
        research_notes=notes,
        sheet=sheet or collect_brief_facts(notes, jd_text=_JD),
    )


def _answer(**changes: Any) -> dict[str, Any]:
    answer: dict[str, Any] = {
        "company_identified": True,
        "metadata": {
            "role_title": "Head of Port AI",
            "compensation": "$180,000 to $210,000",
            "reports_to": "Chief Product Officer",
        },
        "sections": {
            "beyond_the_job_description": [_APPROVAL],
            "company_dna": [_DESK, _SERVICES],
            "strategy_and_pressure": [_FUNDING],
            "leadership": [],
            "technology": [_REVIEW, _DPA],
            "partnerships": [],
            "recent_events": [_MIAMI],
        },
        "resume_emphasis": [{"topic": "human approval and escalation design", "fact_ids": [_APPROVAL]}],
        "outreach_angles": [
            {"action": "ask about", "topic": "how the Run Quality agent reviews a run", "fact_ids": [_REVIEW]},
            {"action": "mention", "topic": "the new Miami office".replace("new ", ""), "fact_ids": [_MIAMI]},
        ],
        "glosses": [{"term": "DPA", "meaning": "data processing agreement, a contract on how a supplier may handle personal data"}],
    }
    answer.update(copy.deepcopy(changes))
    return answer


def _joined(text: str) -> str:
    return re.sub(r"\s+", " ", text)


def test_every_fact_is_printed_word_for_word_with_the_marker_of_its_own_page() -> None:
    inputs = _inputs()
    brief = compose_brief(_answer(), inputs)
    assert brief.problems == ()
    sources = dict(re.findall(r"(?m)^- \[(\d+)\] \S.*?\s(https?://\S+)$", brief.text))
    body = _joined(brief.text)
    for fact in inputs.sheet.facts:
        printed = re.search(re.escape(fact.statement) + r" \[(\d+)\]", body)
        assert printed, fact.statement
        assert sources[printed.group(1)] == fact.url
    assert len(set(sources.values())) == len(sources), "one page has one marker"
    assert {(shown["url"], shown["text"]) for shown in brief.facts_shown} == {
        (fact.url, fact.text) for fact in inputs.sheet.facts
    }


def test_the_brief_keeps_its_section_headers_and_says_when_a_section_has_no_fact() -> None:
    text = compose_brief(_answer(), _inputs()).text
    assert [line for line in text.splitlines() if line.startswith("#")] == [
        "# Larkfield - Head of Port AI briefing packet",
        "## Beyond the Job Description",
        "## Company DNA & Operating Model",
        "## Company Strategy & Operating Pressure",
        "## Leadership & Stakeholder Map",
        "## AI, Data, Platform, Architecture Signals",
        "## Partnership / Ecosystem Motion",
        "## Recent Events & Urgency",
        "## Resume Emphasis Themes (targeting only, not proof)",
        "## Outreach Angles (targeting only, not proof)",
        "## Do Not Use As Proof",
        "## Sources",
    ]
    assert text.splitlines()[1] == "| Head of Port AI | $180,000 to $210,000 | Reports to Chief Product Officer |"
    assert text.count(NO_FACT_LINE) == 2


def test_an_advice_line_is_the_writers_topic_and_the_facts_own_words() -> None:
    body = _joined(compose_brief(_answer(), _inputs()).text)
    assert (
        "- Stress: human approval and escalation design. The sources say: Nothing leaves the port without human "
        "approval, and agents can escalate to a human expert. [1]"
    ) in body
    assert "- Ask about: how the Run Quality agent reviews a run. The sources say: A Run Quality agent" in body
    assert (
        "- Mention: the Miami office. The sources say: Headline in Port Weekly, 2 November 2026: "
        "Larkfield opens a Miami office. ["
    ) in body


def test_a_meaning_stands_once_after_the_first_fact_that_uses_the_term() -> None:
    body = _joined(compose_brief(_answer(), _inputs()).text)
    assert "apart from DPA exceptions. [5] (DPA: data processing agreement, a contract" in body
    assert body.count("data processing agreement") == 1


def test_a_meaning_given_in_the_singular_is_printed_beside_a_fact_that_uses_the_plural() -> None:
    """A live brief printed "agent control planes" bare: the writer had explained "agent control plane"."""
    glosses = _answer()["glosses"] + [{"term": "rollout service", "meaning": "help with setting a tool up"}]
    brief = compose_brief(_answer(glosses=glosses), _inputs())
    assert brief.problems == ()
    assert "custom development. [2] (rollout service: help with setting a tool up)" in _joined(brief.text)


def test_a_meaning_for_a_term_no_printed_fact_uses_is_not_printed() -> None:
    glosses = _answer()["glosses"] + [{"term": "SLA", "meaning": "service level agreement"}]
    brief = compose_brief(_answer(glosses=glosses), _inputs())
    assert brief.problems == () and "service level agreement" not in brief.text


@pytest.mark.parametrize(
    ("changes", "named"),
    [
        ({"sections": {**_answer()["sections"], "leadership": [42]}}, "42"),
        ({"resume_emphasis": [{"topic": "human approval", "fact_ids": []}]}, "tied to no fact"),
        ({"resume_emphasis": [{"topic": "human approval", "fact_ids": [42]}]}, "42"),
        ({"resume_emphasis": []}, "resume_emphasis"),
        ({"outreach_angles": []}, "outreach_angles"),
        ({"resume_emphasis": [{"topic": "agent self-improvement loops", "fact_ids": [_REVIEW]}]}, '"loops"'),
        ({"glosses": []}, "DPA"),
        ({"glosses": [{"term": "DPA", "meaning": "a contract that 40 suppliers sign"}]}, '"40"'),
        ({"metadata": {"role_title": "Chief AI Officer", "compensation": "", "reports_to": ""}}, "Chief AI Officer"),
        ({"sections": {key: [] for key in _answer()["sections"]}}, "no fact"),
        ({"company_identified": False}, "company_identified"),
        ({"glosses": "DPA"}, "glosses"),
        ({"sections": {"leadership": []}}, "company_dna"),
    ],
)
def test_an_answer_that_cannot_be_printed_is_refused_with_the_exact_problem(changes: dict[str, Any], named: str) -> None:
    brief = compose_brief(_answer(**changes), _inputs())
    assert any(named in problem for problem in brief.problems), brief.problems


def test_a_word_the_judges_lint_bans_is_named_to_the_writer() -> None:
    glosses = [{"term": "DPA", "meaning": "a seamless contract on personal data"}]
    (problem,) = compose_brief(_answer(glosses=glosses), _inputs()).problems
    assert "style check" in problem and "seamless" in problem


def test_an_answer_that_is_not_an_object_is_refused() -> None:
    assert compose_brief(None, _inputs()).problems
    assert compose_brief([], _inputs()).problems


def test_a_fact_that_restates_the_jd_is_not_offered_and_is_recorded() -> None:
    sheet = _inputs().sheet
    (left_out,) = sheet.left_out
    assert left_out.reason == "restates_the_job_description" and "roadmap" in left_out.text
    assert "roadmap" not in numbered_facts(sheet)


def test_the_numbered_facts_say_what_the_writer_must_know_about_each() -> None:
    listed = numbered_facts(_inputs().sheet)
    assert "[1] Harbor Desk is a berth planner built for teams of 1 to 10." in listed
    funding = listed.split(f"[{_FUNDING}]")[1].split("\n[")[0]
    assert "target or plan" in funding
    assert "explain if shown: DPA" in listed.split(f"[{_DPA}]")[1].split("\n[")[0]
    assert "http" not in listed, "the program prints the links; the writer never needs one"


def test_a_publisher_written_in_capitals_needs_no_meaning() -> None:
    notes = _NOTES.replace("Port Weekly", "WXYZ")
    assert compose_brief(_answer(), _inputs(notes)).problems == ()
    assert "explain if shown: WXYZ" not in numbered_facts(_inputs(notes).sheet)


def test_a_brief_over_its_length_drops_whole_facts_from_the_end_of_the_longest_section() -> None:
    claims = "\n".join(
        f"- Operator briefing: Terminal {n} in the port of Bergen moved {n}00 containers through Harbor Desk "
        f"{'during the winter season ' * 6}and kept the berth plan ({_SITE}/terminals/{n})"
        for n in range(1, 41)
    )
    notes = f"{_NOTES}\n### adoption_motion\n{claims}\n"
    inputs = _inputs(notes)
    terminals = [fact.fact_id for fact in inputs.sheet.facts if fact.family == "adoption_motion"]
    sections = {**_answer()["sections"], "strategy_and_pressure": [_FUNDING, *terminals]}
    brief = compose_brief(_answer(sections=sections), inputs)
    assert brief.problems == ()
    assert len(brief.text) <= BRIEFING_PROFILES["apps_rg"].max_total_chars
    assert len(f"Larkfield {brief.text}".split()) <= 1200
    dropped = brief.budget_repair["dropped_fact_ids"]
    assert brief.budget_repair["applied"] is True and dropped
    assert dropped == list(reversed(terminals))[: len(dropped)], "the writer put the least important last"
    body = _joined(brief.text)
    for fact in inputs.sheet.facts:
        assert (fact.statement in body) == (fact.fact_id not in dropped)


def test_a_brief_the_seal_accepts_passes_every_later_gate_that_has_only_the_text_and_the_jd() -> None:
    brief = compose_brief(_answer(), _inputs())
    assert brief.sealed is not None and brief.sealed.is_sealed
    assert validate_targeting_brief_text(brief.text, jd_text=_JD).valid


@pytest.mark.parametrize("words_before", range(28, 40))
def test_a_dash_inside_a_fact_never_opens_a_wrapped_line(words_before: int) -> None:
    claim = f"Harbor Desk plans {'berths ' * words_before}- and tugs - for Bergen"
    notes = f"{_NOTES}\n### adoption_motion\n- Operator briefing: {claim} ({_SITE}/dash)\n"
    advice = [{"topic": "berths in Bergen", "fact_ids": [8]}]
    brief = compose_brief(_answer(resume_emphasis=advice), _inputs(notes))
    assert brief.problems == ()
    assert claim in _joined(brief.text)


def test_a_rejected_passage_is_traced_to_what_the_writer_can_change() -> None:
    brief = compose_brief(_answer(), _inputs())
    wrapped = "Nothing leaves the port\n  without human approval"
    assert [item.place for item in locate_passage(wrapped, brief.items)] == [
        f'fact {_APPROVAL} in section "beyond_the_job_description"',
        f'resume_emphasis item 1 (topic "human approval and escalation design", fact {_APPROVAL})',
    ]
    (gloss,) = locate_passage("a contract on how a supplier may handle personal data", brief.items)
    assert 'the meaning given for "DPA"' in gloss.place
    (program,) = locate_passage("targeting inputs only", brief.items)
    assert "printed by the program" in program.place
    (skipped,) = locate_passage("Harbor Desk is a planner ... for teams of 1 to 10", brief.items)
    assert skipped.place == f'fact {_DESK} in section "company_dna"'
    assert locate_passage("Tidewater sells tugboats to nobody", brief.items) == []


def test_the_schema_asks_for_every_field_and_no_other() -> None:
    def check(node: dict[str, Any]) -> None:
        if node.get("type") == "object":
            assert node["additionalProperties"] is False
            assert sorted(node["required"]) == sorted(node["properties"])
            for child in node["properties"].values():
                check(child)
        if node.get("type") == "array":
            check(node["items"])

    check(BRIEF_PLAN_SCHEMA)
