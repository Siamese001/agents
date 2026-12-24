"""The few words the brief writer still writes itself are held to the sources before any judge reads them.

The refused examples are the kinds of sentences live briefs were rejected for, retold about an invented
company: a label no source uses, a figure read as a customer count, a process improvement read as agents
improving themselves, a funding target read as a commitment.
"""
from __future__ import annotations

import pytest

from apps_research.engines.company_brief.brief_wording import (
    acronyms_to_explain,
    advice_topic_problems,
    gloss_problems,
    metadata_problems,
    unexplained_acronyms,
    uses_term,
    word_root,
)

pytestmark = pytest.mark.timeout(60)

_TEAMS = "Harbor Desk is a berth planner built for teams of 1 to 10."
_REVIEW = "A Run Quality agent reviews each run and proposes improved versions."
_APPROVAL = "Nothing leaves the port without human approval, and agents can escalate to a human expert."
_TARGET = "Larkfield targets closing its funding round by the end of Q1 2027."
_SERVICES = "Larkfield offers rollout services (assessment, planning) and custom development."
_JD = (
    "Head of Port AI at Larkfield. Reports to the Chief Product Officer. Base salary $180,000 to $210,000.\n"
    "Improve our agents and evaluate models. You must explain trade-offs so customers trust the product.\n"
    "Lead the partner engineering group across two regions."
)


def _topic(topic: str, *facts: str) -> list[str]:
    return advice_topic_problems(topic, {n: fact for n, fact in enumerate(facts, 1)}, jd_text=_JD, company_name="Larkfield")


@pytest.mark.parametrize(
    ("topic", "facts"),
    [
        ("human approval and escalation design", (_APPROVAL,)),
        ("Human approval and escalation design.", (_APPROVAL,)),
        ("reviewing agent runs and proposing improvements", (_REVIEW,)),
        ("how the Run Quality agent reviews a run", (_REVIEW,)),
        ("the funding round Larkfield targets for the end of Q1 2027", (_TARGET,)),
        ("experience building for teams of 1 to 10", (_TEAMS,)),
        ("model evaluation work with agents that escalate to a human expert", (_APPROVAL,)),
        ("planning and custom development work", (_SERVICES,)),
        ("agents designed for human approval", (_APPROVAL,)),
        ("the US port teams", ("Larkfield runs a US office for port teams.",)),
    ],
)
def test_a_topic_in_the_words_of_its_fact_or_the_jd_passes(topic: str, facts: tuple[str, ...]) -> None:
    assert _topic(topic, *facts) == []


@pytest.mark.parametrize(
    ("topic", "facts", "named"),
    [
        ("agent self-improvement loops", (_REVIEW,), ("self", "loops")),
        ("selling to teams of 1 to 10 people", (_TEAMS,), ("selling", "people")),
        ("two dated commitments in Q1 2027", (_TARGET,), ("dated", "commitments")),
        ("a product-led company with a services line", (_SERVICES,), ("company", "line")),
        ("work for teams of 1 to 50", (_TEAMS,), ("50",)),
        ("running agents without human approval for all requests", (_APPROVAL,), ("all", "requests")),
    ],
)
def test_a_word_no_source_uses_is_refused_and_named(topic: str, facts: tuple[str, ...], named: tuple[str, ...]) -> None:
    (problem,) = _topic(topic, *facts)
    assert all(f'"{word}"' in problem for word in named), problem


def test_words_that_draw_a_conclusion_are_refused_even_when_the_jd_uses_them() -> None:
    (problem,) = _topic("development services so customers must trust the product", _SERVICES)
    assert '"so"' in problem and '"must"' in problem


def test_a_target_may_not_be_written_as_done() -> None:
    (problem,) = _topic("the funding round closed in Q1 2027", _TARGET)
    assert '"closed"' in problem and "target or a plan" in problem
    assert _topic("the funding round close in Q1 2027", _TARGET) == []


def test_a_topic_must_share_a_word_with_every_fact_it_is_tied_to() -> None:
    (problem,) = _topic("human approval design", _APPROVAL, _TARGET)
    assert "fact 2" in problem


@pytest.mark.parametrize(
    "topic", ["", "stress human approval", "human approval. Agents escalate", "human approval " * 12, "your human approval"]
)
def test_a_topic_is_one_short_phrase_that_addresses_nobody(topic: str) -> None:
    assert _topic(topic, _APPROVAL)


def test_a_topic_may_not_repeat_the_jd() -> None:
    problems = _topic("work with the partner engineering group across human approval", _APPROVAL)
    assert any('"the partner engineering group across"' in problem for problem in problems)


def test_inflections_share_a_root_and_different_words_do_not() -> None:
    for same in (("escalation", "escalate"), ("approvals", "approve"), ("policies", "policy"), ("planned", "planning"),
                 ("improvement", "improved"), ("evaluate", "evaluation"), ("processes", "process"), ("built", "build")):
        assert len({word_root(word) for word in same}) == 1, same
    for different in (("customer", "custom"), ("operator", "operation"), ("process", "product"), ("sell", "service")):
        assert len({word_root(word) for word in different}) == 2, different


# ---------------------------------------------------------------- terms explained in plain words
_DPA = "Stored data stays in Norway apart from DPA exceptions, and Harbor Desk logs each access (patent pending, NIPO)."


def _gloss(term: str, meaning: str) -> list[str]:
    return gloss_problems(
        term, meaning, source_text=f"{_DPA} {_TEAMS} {_APPROVAL} {_SERVICES}", jd_text=_JD, company_name="Larkfield"
    )


@pytest.mark.parametrize(
    ("term", "meaning"),
    [
        ("DPA", "data processing agreement, a contract on how a supplier may handle personal data"),
        ("DPA", "Data Processing Agreement, a contract about personal data"),
        ("GDPR", "a European Union law on personal data"),
        ("NIPO", "the Norwegian Industrial Property Office, which grants patents"),
        ("Harbor Desk", "Larkfield's berth planner"),
        ("LFX", "Larkfield's rollout and planning product"),  # its own acronym, in the sources' words
    ],
)
def test_a_plain_meaning_of_a_printed_term_passes(term: str, meaning: str) -> None:
    assert _gloss(term, meaning) == []


@pytest.mark.parametrize(
    ("term", "meaning", "named"),
    [
        ("Harbor Desk", "Larkfield's leading berth planner", '"leading"'),
        ("Harbor Desk", "the most popular berth planner", '"popular"'),
        ("DPA", "the contract Larkfield signs with its clients", "Larkfield"),
        ("DPA", "a contract that 40 suppliers sign", '"40"'),
        ("DPA", "a contract modeled on the Tidewater template", '"Tidewater"'),
        ("DPA", "a contract. It is strict", "one phrase"),
        ("DPA", "", "one phrase"),
    ],
)
def test_a_meaning_that_adds_a_claim_is_refused(term: str, meaning: str, named: str) -> None:
    problems = _gloss(term, meaning)
    assert problems and named in " ".join(problems)


def test_the_meaning_of_a_name_only_the_jd_describes_uses_its_words_in_another_order() -> None:
    jd = "Larkfield Tides is a shared calendar where harbor pilots book tugs."
    fact = "Larkfield Tides costs 40 dollars a month."

    def check(meaning: str) -> list[str]:
        return gloss_problems("Tides", meaning, source_text=fact, jd_text=jd, company_name="Larkfield")

    (problem,) = check("a shared calendar where harbor pilots book tugs")
    assert '"a shared calendar where harbor pilots book tugs"' in problem and "another word order" in problem
    assert check("the name of a calendar harbor pilots share to book tugs") == []
    assert check("the product Larkfield sells, a calendar that handles how pilots book tugs") == []
    assert '"trusted"' in check("a calendar trusted by harbor pilots")[0]
    assert '"leading"' in gloss_problems("Tides", "a leading calendar", source_text="Pilots lead.", jd_text="", company_name="L")[0]
    assert '"thousands"' in check("a calendar thousands of pilots share")[0]


def test_acronyms_a_reader_may_not_know_need_a_meaning() -> None:
    assert acronyms_to_explain(_DPA) == ["DPA", "NIPO"]
    assert acronyms_to_explain("The Port Data Exchange (PDX) runs in Miami, FL, for the EU and its CEO since Q4 2026.") == []
    assert unexplained_acronyms([_DPA, "DPA terms apply."], terms=["DPA exceptions"]) == ["NIPO"]


# ---------------------------------------------------------------- the metadata line comes from the JD
def _metadata(**values: str) -> list[str]:
    given = {"role_title": "Head of Port AI", "compensation": "", "reports_to": "", **values}
    return metadata_problems(**given, jd_text=_JD, job_title="")


def test_metadata_found_in_the_jd_passes() -> None:
    assert _metadata(compensation="$180,000 to $210,000", reports_to="Chief Product Officer") == []
    assert _metadata(role_title="head of  port AI") == []
    assert _metadata(role_title="") == []
    assert metadata_problems(role_title="VP Ports", compensation="", reports_to="", jd_text="", job_title="VP Ports") == []


@pytest.mark.parametrize(
    "values",
    [
        {"role_title": "Chief AI Officer"},
        {"compensation": "$200,000 to $250,000"},
        {"reports_to": "CEO"},
        {"reports_to": "partner engineering group"},  # in the JD, but not as who the role reports to
        {"role_title": "Head of Port AI | Larkfield"},
    ],
)
def test_metadata_the_jd_does_not_state_is_refused(values: dict[str, str]) -> None:
    assert len(_metadata(**values)) == 1


@pytest.mark.parametrize(
    ("term", "fact", "used"),
    [
        ("agent control plane", "Larkfield compares Harbor Desk with Tidewell as agent control planes.", True),
        ("agent control planes", "Harbor Desk is an agent control plane.", True),
        ("audit registry", "Harbor Desk keeps audit registries.", True),
        ("audit registries", "Harbor Desk keeps an audit registry.", True),
        ("API", "Harbor Desk connects through open APIs.", True),
        ("Teams", "Harbor Desk gives small firms a team on demand.", False),
        ("Slack", "Port slacks off in winter.", False),
        ("business process", "Harbor Desk runs a business proces.", False),
        ("control plane", "Harbor Desk controls planes.", False),
        ("berth plan", "Harbor Desk is a berth planner.", False),
    ],
)
def test_a_term_is_used_in_either_grammatical_number_and_a_name_only_as_written(term: str, fact: str, used: bool) -> None:
    assert uses_term(fact, term) is used
