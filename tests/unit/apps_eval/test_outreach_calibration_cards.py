"""The outreach calibration cards: only proven model-written messages, true facts, and the live judge's questions."""
from __future__ import annotations

import copy
from dataclasses import replace
from functools import lru_cache
import json
from pathlib import Path
import random
import re
from typing import Any

import pytest

from apps_eval.graders.judge._core_governance_bridge import get_judge_v3_rigor_engine, get_studio_session_contract
from apps_eval.graders.judge.external_rubric_store import DEFAULT_EXTERNAL_RUBRIC_V2_REL_PATH, ExternalRubricHumanStore
from apps_eval.graders.judge.v3_registry import JudgeRubricRegistryV3
from tools import harvest_outreach_judge_calibration_pool as cards

ROOT = Path(__file__).resolve().parents[3]
RECRUITER, MANAGER, EXECUTIVE, BOARD = cards.RECIPIENT_SURFACES.values()
COMPANIES = ("Truist", "Truist Financial", "Citi", "AIG", "Brown & Brown", "Anthropic")
TITLES = {
    "talent_partner": "Senior Talent Partner",
    "hiring_manager": "Chief Information and Technology Officer",
    "executive_peer": "SVP, Consumer Technology",
    "board_member": "Independent Director, Risk Committee",
}
CHANNELS = (("inmail", 1), ("connection_note", 1), ("email", 1), ("follow_up", 2), ("follow_up", 3), ("email", 1))


@lru_cache(maxsize=1)
def _resume() -> cards.ResumeFacts:
    return cards.ResumeFacts(ROOT)


def _fact(bullet_id: str) -> dict[str, Any]:
    job, bullet = _resume().by_reference[f"base_resume:{bullet_id}"]
    return {
        "id": bullet_id,
        "employer": job.employer,
        "title": job.title,
        "dates": job.dates,
        "statement": bullet.statement,
        "source_reference": f"base_resume:{bullet_id}",
    }


def _messages() -> list[dict[str, Any]]:
    """24 made-up test messages: shuffled resume words, so no two bodies are alike."""
    vocabulary = sorted({w for _, b in _resume().by_reference.values() for w in re.findall(r"[a-z]{5,}", b.text)})
    bullets = [b.bullet_id for _, b in _resume().by_reference.values()]
    rng, messages = random.Random(7), []
    for kind in cards.RECIPIENT_SURFACES:
        for n, (channel, touch) in enumerate(CHANNELS):
            company = COMPANIES[n]
            words = " ".join(rng.sample(vocabulary, 34))
            messages.append(
                {
                    "message_id": f"{kind}_{n}",
                    "company": company,
                    "role_sought": "Head of AI Enablement",
                    "recipient_type": kind,
                    "recipient_title": TITLES[kind],
                    "recipient_name": "Dana",
                    "channel": channel,
                    "touch_number": touch,
                    "subject": "" if channel == "connection_note" else f"Risk sign-off {n}",
                    "body": f"Hi Dana,\n\nFaster approvals for 41 branches: {words}. Which slows you more?",
                    "cited_facts": [_fact(bullets[(len(messages)) % len(bullets)])],
                    "briefing_lines": [f"{company} is moving 41 branches to one platform", "Its annual meeting is in May"],
                    "drafting_provenance": {
                        "transport": "claude_cli",
                        "model_reported": "claude-sonnet-5-6",
                        "model_drafted": True,
                        "recipient_class": kind,
                        "touch_number": touch,
                        "session_id": f"session-{kind}-{n}",
                        "prompt_hash": f"{len(messages):064x}",
                        "usage": {"input_tokens": 900, "output_tokens": 210},
                    },
                }
            )
    return messages


def _paths(base: Path, messages: list[dict[str, Any]] | None = None) -> cards.Paths:
    manifest = base / "messages.json"
    manifest.write_text(json.dumps({"messages": messages or _messages()}), encoding="utf-8")
    return cards.Paths(
        root=ROOT,
        manifest=manifest,
        tracked_pool=base / "evals" / "pool.json",
        studio_pool=base / "artifacts" / "pool.json",
        ledger=base / "evals" / "labels.json",
        primary_studio_pool=base / "primary" / "artifacts" / "pool.json",
        primary_ledger=base / "primary" / "evals" / "labels.json",
    )


@pytest.fixture(autouse=True)
def _studio_reads_this_repos_questions(monkeypatch: pytest.MonkeyPatch) -> None:
    """The studio reads its questions from the plugin; use this repo's copy, as after the two are synced."""
    monkeypatch.setattr(
        get_judge_v3_rigor_engine(), "DEFAULT_SURFACE_HUMAN_RUBRICS_V3_PATH", ROOT / cards.SURFACE_RUBRICS_REL
    )


@pytest.fixture
def built(tmp_path: Path) -> cards.Paths:
    paths = _paths(tmp_path)
    cards.build(paths)
    return paths


def _pool(paths: cards.Paths) -> dict[str, Any]:
    return json.loads(paths.tracked_pool.read_text(encoding="utf-8"))


def _label(paths: cards.Paths, answers: dict[str, dict[str, bool]], *, ledger: Path | None = None) -> None:
    """Save labels exactly as the studio does. ``answers`` is case id to the checks answered NO (as False)."""
    studio = get_studio_session_contract()
    order = [it["case_id"] for it in _pool(paths)["items"]]
    for case_id, given in answers.items():
        batch = order.index(case_id) // cards.STUDIO_BATCH_SIZE + 1
        target = ledger or paths.ledger
        target.parent.mkdir(parents=True, exist_ok=True)
        state = studio.build_judge_v3_6check_ui_state(paths.tracked_pool, target, batch_index=batch, project_id=cards.PROJECT_ID)
        studio.persist_judge_v3_6check_label(
            paths.tracked_pool,
            target,
            batch_index=batch,
            session_sha256=state["session_sha256"],
            case_id=case_id,
            atomic_checks={c["id"]: given.get(c["id"], True) for c in state["atomic_check_specs"]},
            project_id=cards.PROJECT_ID,
        )


def test_build_writes_thirty_cards_grouped_by_recipient(built: cards.Paths) -> None:
    assert cards.verify(built) == []
    assert built.tracked_pool.read_bytes() == built.studio_pool.read_bytes()
    pool = _pool(built)
    items = pool["items"]
    surfaces = [it["judge_surface"] for it in items]
    assert surfaces[:10] == [RECRUITER] * 5 + [MANAGER] * 5
    assert surfaces[10:20] == [EXECUTIVE] * 5 + [BOARD] * 5
    assert surfaces[20:24] == [RECRUITER, MANAGER, EXECUTIVE, BOARD]
    repeats = items[24:]
    assert all(it["is_repeat_anchor"] for it in repeats) and not any("is_repeat_anchor" in it for it in items[:24])
    assert {it["judge_surface"] for it in repeats} == set(cards.RECIPIENT_SURFACES.values())
    place = {it["case_id"]: n for n, it in enumerate(items)}
    assert all(place[it["case_id"]] - place[it["canonical_case_id"]] >= 10 for it in repeats)
    assert len({it["canonical_case_id"] for it in repeats}) == 6


def test_whole_companies_are_held_out_even_under_two_names(built: cards.Paths) -> None:
    halves: dict[str, set[str]] = {}
    for item in _pool(built)["items"]:
        halves.setdefault(item["target_job_card"]["target_company"], set()).add(item["partition"])
    assert all(len(parts) == 1 for parts in halves.values())
    assert halves["Truist"] == halves["Truist Financial"]
    assert set().union(*halves.values()) == {"dev", "final_holdout"}


def test_card_shows_the_raw_message_a_neutral_prompt_and_facts_before_background(built: cards.Paths) -> None:
    by_text = {it["core_answer_text"]: it for it in _pool(built)["items"][:24]}
    for message in _messages():
        subject = f"Subject: {message['subject']}\n\n" if message["subject"] else ""
        item = by_text[subject + message["body"]]
        prompt = item["prompt_text"]
        assert all(part in prompt for part in ("Dana", message["recipient_title"], message["company"]))
        assert ("follow-up" in prompt) == (message["touch_number"] > 1)
        assert ("Head of AI Enablement" in prompt) == (message["recipient_type"] in cards.ROLE_MATTERS_TO)
        fact, used, rest = item["source_evidence_excerpts"]
        cited = message["cited_facts"][0]
        assert fact["source"] == f"{cited['employer']}, {cited['title']}" and fact["excerpt"] == cited["statement"]
        assert re.fullmatch(r"[A-Z][a-z]{2} \d{4} to ([A-Z][a-z]{2} \d{4}|present)", fact["date"])
        assert used == {"source": f"Company background: {message['company']}", "date": "", "excerpt": message["briefing_lines"][0]}
        assert rest["source"].endswith("(rest of the briefing)") and rest["excerpt"] == "Its annual meeting is in May."


def test_prompt_names_the_role_by_recipient_type_and_never_by_what_the_note_did() -> None:
    for message in _messages():
        plain = cards.card_prompt(message)
        message["body"] += " I am also a candidate for the Head of AI Enablement role."
        assert cards.card_prompt(message) == plain
        assert ("Head of AI Enablement" in plain) == (message["recipient_type"] in {"talent_partner", "hiring_manager"})


BRIEFINGS = {
    "Truist Financial": ("truist_pascal_briefing.md", "Head of Agentic Engineering"),
    "Citi": ("citi_head_of_ai_strategy_briefing.md", "Head of AI Strategy - Firmwide AI"),
    "AIG": ("aig_svp_enterprise_architecture_briefing.md", "SVP Enterprise Architecture"),
    "Brown & Brown": ("brown_brown_chief_ai_architect_briefing.md", "Chief AI Architect"),
    "Anthropic": (
        "anthropic_manager_applied_ai_architecture_partnerships_briefing.md",
        "Manager of Applied AI Architecture, Partnerships",
    ),
}


def _real_briefing(company: str) -> list[str]:
    path = ROOT / "outreach_engine/config/targeting" / BRIEFINGS[company][0]
    return path.read_text(encoding="utf-8").splitlines()


def _evidence(
    company: str, body: str, *cited: str, subject: str = "", reader: str = "talent_partner"
) -> list[dict[str, str]]:
    message = next(m for m in _messages() if m["recipient_type"] == reader)
    message.update(company=company, role_sought=BRIEFINGS[company][1], subject=subject, body=body)
    message.update(briefing_lines=_real_briefing(company), cited_facts=[_fact(bullet) for bullet in cited])
    return cards.card_evidence(message, _resume())


@pytest.mark.parametrize(
    ("company", "cited", "subject", "body", "support"),
    [
        (
            "Citi",
            "bul_unify_004",
            "Re: Fifty processes",
            "Hi Dana,\n\nA second thought on the first 50 processes you reviewed. In my experience the review is quick and the "
            "handover to operations is slow; fixing that handover is what took us from six months to three weeks.\n\n"
            "Is that where your teams lose time too?",
            ["AI reviewed first 50 internal processes"],
        ),
        (
            "Truist Financial",
            "bul_unify_001",
            "Re: Agents under audit",
            "Hi Dana,\n\nFollowing up with one example. At Unify Consulting I designed a platform for regulated workflows "
            "where every agent run could be replayed step by step, so audit questions had an answer the same day.\n\n"
            "Could we compare notes on what your examiners ask for?",
            ["NIST AI RMF"],
        ),
        (
            "Citi",
            "bul_unify_004",
            "Proof before scale",
            "Hi Dana,\n\nCiti has tools in 84 countries, so the harder problem now is showing which ones move RoTCE. At Unify "
            "Consulting new systems reached production in three weeks instead of six months.\n\nWhich would you fund first?",
            ["Citi AI tools active in 84 countries", "2025 RoTCE"],
        ),
        (
            "Brown & Brown",
            "bul_ibm_003",
            "Twenty deals a year",
            "Hi Dana,\n\nTwenty to thirty acquisitions a year means the integration pattern matters more than any single "
            "system. At IBM I turned one-off regulatory workflows into reusable platforms, and renewals rose 25%.\n\n"
            "How much local choice are you willing to give up to make the next deal cheaper to absorb?",
            ["20-30 acquisitions/year", "Federated EA"],
        ),
        (
            "AIG",
            "bul_insurtech_002",
            "Claims speed and bias review",
            "Hi Dana,\n\nFNOL in hours is a real win, and it moves the bottleneck to model review state by state. I mapped 78 "
            "cloud controls to SOC 2 and NYDFS rules.\n\nWould you rather hold one national standard or several?",
            ["AIG Assist cut FNOL claims processing", "NAIC Model Bulletin"],
        ),
        (
            "Truist Financial",
            "bul_ibm_001",
            "Receivables first",
            "Hi Dana,\n\nStarting with receivables was a careful choice: errors are visible and the owner is clear. My IBM "
            "platforms held 99.9% uptime because we picked work with an owner first.\n\nWhat has to be true before lending?",
            ["AI-enabled receivables platform"],
        ),
        (
            "Truist Financial",
            "bul_ibm_001",
            "Who writes the agent standard",
            "Hi Dana,\n\nSR 26-2 leaves agentic systems outside the model risk rules, so your team writes the standard before "
            "the examiners do.\n\nWhich part would you settle first?",
            ["SR 26-2 / OCC Bulletin 2026-13"],
        ),
    ],
)
def test_the_supporting_briefing_line_is_visible_before_a_click(
    company: str, cited: str, subject: str, body: str, support: list[str]
) -> None:
    """The studio opens with three rows; the person judges "Nothing Made Up About Them" from those."""
    rows = _evidence(company, body, cited, subject=subject)
    background = [row for row in rows[1:3] if row["source"] == f"Company background: {company}"]
    assert len(background) == len(support), [row["excerpt"] for row in background]
    for line in support:
        assert any(row["excerpt"].startswith(line) for row in background), [row["excerpt"] for row in background]


def _seen_first(rows: list[dict[str, str]]) -> str:
    return " | ".join(row["excerpt"] for row in rows[: cards.VISIBLE_ROWS])


def _with_lines(body: str, *lines: str) -> str:
    """The linked rows of a card for a made-up company whose briefing holds these lines and six unrelated ones."""
    others = ["Parking moved underground", "Lunch is served daily", "Offices stay open late", "Badges changed colour"]
    message = _messages()[0]
    message.update(company="Acme", recipient_title="Recruiter", body=body, subject="", cited_facts=[_fact("bul_ibm_004")])
    message["briefing_lines"] = [*lines, *others, "Snow closed the garage", "Carpets were cleaned"]
    return " | ".join(r["excerpt"] for r in cards.card_evidence(message, _resume()) if r["source"].endswith(": Acme"))


def test_named_deals_and_figures_are_seen_before_lines_that_share_ordinary_words() -> None:
    """The Brown & Brown board card: its opening rests on Accession, 20 to 30 deals a year and slower growth."""
    body = (
        "Hi Chris,\n\nWith Accession now being integrated and 20 to 30 acquisitions a year behind it, the oversight question "
        "I would press is whether each deal makes the combined firm better at growing organically. The softening in organic "
        "growth in Q1 2026 makes that distinction matter.\n\nSynergy capture can show that costs came out without showing "
        "that clients stay.\n\nWhat would the board need to see?"
    )
    rows = _evidence("Brown & Brown", body, "bul_ibm_003", reader="board_member")
    assert rows[0]["source"] == "IBM, Partner"
    assert rows[1]["source"] == rows[2]["source"] == "Company background: Brown & Brown"
    seen = _seen_first(rows)
    for line in ("20-30 acquisitions/year creates", "$9.83B Accession deal", "Organic growth softening in Q1 2026"):
        assert line in seen
    assert "Post-deal integration pattern" not in seen


def test_a_spelled_out_acronym_beats_a_line_that_shares_common_words() -> None:
    """The AIG board card says "first notice of loss"; a hiring line also speaks of underwriting and claims."""
    body = (
        "Hi Sam,\n\nAIG's move from days to hours on first notice of loss is a real gain. It also changes the oversight "
        "question: when work moves that quickly, a weak control can touch many files before a periodic review finds it.\n\n"
        "AI in underwriting and claims raises a harder test, because the concern extends from where data sits to how "
        "judgments are shaped.\n\nWhat would the board need to see?"
    )
    subject = "What evidence should follow AI into claims and underwriting?"
    rows = _evidence("AIG", body, "bul_insurtech_002", subject=subject, reader="board_member")
    assert "FNOL" in rows[1]["excerpt"] and rows[1]["source"] == "Company background: AIG"
    linked = [row["excerpt"] for row in rows if row["source"] == "Company background: AIG"]
    assert not any("Atlanta engineering hub" in line for line in linked), linked


def test_every_cited_fact_comes_before_three_linked_lines() -> None:
    body = (
        "Hi Dana,\n\nPowell Brown wants clean data first. With 20 to 30 acquisitions a year and Accession still being "
        "integrated, that is a moving target. Where do you start?"
    )
    facts = ("bul_ibm_003", "bul_ibm_004", "bul_unify_004", "bul_slalom_004")
    for count in (1, 2, 3, 4):
        rows = _evidence("Brown & Brown", body, *facts[:count])
        assert [row["excerpt"] for row in rows[:count]] == [_fact(bullet)["statement"] for bullet in facts[:count]]
        linked = [row for row in rows[count:] if row["source"] == "Company background: Brown & Brown"]
        assert rows[count : count + len(linked)] == linked and len(linked) == max(1, cards.VISIBLE_ROWS - count)
        told = " ".join(row["excerpt"] for row in linked)
        assert all(line in told for line in ("20-30 acquisitions/year", "Accession deal", "CEO Powell Brown on record"))


@pytest.mark.parametrize("reader", ["executive_peer", "board_member"])
@pytest.mark.parametrize("company", list(BRIEFINGS))
def test_senior_readers_cards_label_lines_about_the_job_and_show_them_last(company: str, reader: str) -> None:
    body = (
        "Hi Reese,\n\nThe partner-led motion raises a tension: model quality creates the pull, but adoption only compounds if "
        "partners can put Claude into production. If each GSI engagement starts from scratch, demand stalls. Agentic systems "
        "need audit telemetry, and process redesign needs an architecture.\n\nWhere would you draw that line?"
    )
    rows = _evidence(company, body, "bul_unify_006", reader=reader)
    assert rows[-1]["source"] == f"Company background: {company} (our reading of the job ad)"
    assert "Reports to" in rows[-1]["excerpt"]
    about_job = re.compile(r"\bJD\b|\bthis role\b|\bThe job is\b|\bThe role\b")
    for row in rows[:-1]:
        assert "pitch guidance, not facts" in row["source"] or not about_job.search(row["excerpt"]), row
        assert "JD" not in row["source"] and "(Role)" not in row["source"]
    if company == "Anthropic":
        assert "For this JD, the right working model is partner-led adoption" in rows[-1]["excerpt"]
        assert rows[1]["source"] == "Company background: Anthropic" and "GSI enablement" in _seen_first(rows)


def test_a_recruiter_may_see_a_line_about_the_job_first_but_labeled() -> None:
    body = "Hi Dana,\n\nThe search asks for 20+ years in InfoSec and 12+ years in AI engineering. Which weighs more?"
    rows = _evidence("Truist Financial", body, "bul_ibm_004")
    assert rows[1]["excerpt"].startswith("JD paradox: 20+ years InfoSec")
    assert rows[1]["source"] == "Company background: Truist Financial (our reading of the job ad)"


def test_a_message_only_about_the_sender_still_becomes_a_card() -> None:
    message = _messages()[0]
    message.update(subject="", body="I built lineage at IBM. My work cut delays.", cited_facts=[_fact("bul_ibm_004")])
    rows = cards.card_evidence(message, _resume())
    assert rows[0]["source"] == "IBM, Partner"
    assert "Its annual meeting is in May" in " ".join(row["excerpt"] for row in rows)


@pytest.mark.parametrize(
    ("body", "line", "is_linked"),
    [
        # A word that merely opens a sentence is no name, and two words are not one because they start alike.
        ("Generative tools spread. What do you see?", "General counsel left", False),
        ("Generally, costs rise. What do you see?", "General counsel left", False),
        ("Revenue is hard to protect. What do you see?", "Revenue fell 4% in the first quarter", False),
        ("Protecting revenue is hard. What do you see?", "Revenue fell 4% in the first quarter", False),
        ("The Lexington launch went well. What do you see?", "Lexington opened a second office", True),
        ("Lexington went well. What do you see?", "Growth at Lexington doubled", True),
        # Rule numbers are read with any dash; ranges are not rule numbers.
        ("SR 26-2 matters. What do you see?", "SR 26-2 covers model risk", True),
        ("SR 26\u20132 matters. What do you see?", "SR 26-2 covers model risk", True),
        ("SR 26-2 matters. What do you see?", "SR 26\u20112 covers model risk", True),
        ("SR 26-2 matters. What do you see?", "Staff reached 26 floors", False),
        ("A 2026 plan matters. What do you see?", "Kitchens reopened in 2026", False),
    ],
)
def test_only_a_real_name_or_rule_number_links_a_line_by_itself(body: str, line: str, is_linked: bool) -> None:
    assert _with_lines(f"Hi Dana, hello.\n\n{body}", line) == (line if is_linked else "")


@pytest.mark.parametrize(
    ("text", "rules"),
    [
        ("SR 26-2 and OCC Bulletin 2026-13", {"rule 26-2", "rule 2026-13"}),
        ("SR 26\u20132, SR 11\u20117 and OCC 2026\u201413", {"rule 26-2", "rule 11-7", "rule 2026-13"}),
        ("SR Letter 26-2", {"rule 26-2"}),
        ("FY 2027-28 targets, EPS 10-12, NPS 40-45", set()),
        ("RoTCE 11-13%, ROTCE 11-13 percent and OCC 10-15% lower", set()),
    ],
)
def test_ranges_are_not_rule_numbers(text: str, rules: set[str]) -> None:
    assert cards._rule_numbers(text) == rules


def test_the_numbers_inside_a_rule_number_count_nothing() -> None:
    assert cards._figures("SR 26-2 / OCC Bulletin 2026-13 covers 41 branches").keys() == {"41"}


@pytest.mark.parametrize(
    ("text", "figure"),
    [
        ("ninety-nine point ninety-nine percent uptime", "99.99%"),
        ("ninety-nine point nine nine percent uptime", "99.99%"),
        ("ninety-nine point nine percent uptime", "99.9%"),
        ("ninety nine point nine-nine per cent uptime", "99.99%"),
        ("twelve point twenty-five percent", "12.25%"),
        ("four point zero five percent", "4.05%"),
        ("zero point five percent", "0.5%"),
        ("one hundred and five point two percent", "105.2%"),
        ("ninety-nine percent", "99%"),
    ],
)
def test_decimals_in_words_are_read_in_full(text: str, figure: str) -> None:
    assert list(cards._figures(text)) == [figure]


def test_words_from_the_role_and_figures_from_the_fact_link_no_briefing_line() -> None:
    body = (
        "Hi Dana,\n\nThe Head of AI Strategy role at Citi caught my eye. Margins rose 20% and the team grew from 8 to 28 "
        "specialists.\n\nIs it still open?"
    )
    rows = _evidence("Citi", body, "bul_unify_006")
    assert "toward ~20% of tech workforce" in " ".join(row["excerpt"] for row in rows)
    assert not [row for row in rows if row["source"] == "Company background: Citi"]


def test_rest_of_the_briefing_is_one_clean_row_per_section() -> None:
    rows = _evidence("Citi", "Hi Dana, the consent order makes lineage a design matter. Do you agree?", "bul_ibm_004")
    by_source = {row["source"]: row["excerpt"] for row in rows}
    assert by_source["Company background: Citi"].startswith("Citi remains under 2020 Fed and OCC consent orders")
    assert by_source["Company background: Citi (Role)"] == "Reports to Group Head of AI (May 2026)."
    assert "Jane Fraser: CEO" in by_source["Company background: Citi (Leadership)"]
    assert "SR 26-2" in by_source["Company background: Citi (Regulatory & Governance Context)"]
    assert by_source["Company background: Citi (pitch guidance, not facts)"].startswith("Lead angle:")
    assert all("Lead angle" not in text for source, text in by_source.items() if "pitch guidance" not in source)
    shown = " ".join(by_source.values())
    assert "===" not in shown and "|" not in shown and "$250,000" not in shown and "targeting brief" not in shown


@pytest.mark.parametrize("company", list(BRIEFINGS))
def test_every_briefing_fact_stays_on_the_card_and_reads_the_same_without_bullet_marks(company: str) -> None:
    raw = _real_briefing(company)
    briefing = cards.Briefing.read(raw)
    assert briefing.title == raw[0] and briefing.facts and briefing.guidance
    assert cards.Briefing.read([line.removeprefix("- ") for line in raw if line.strip()]) == briefing
    shown = " ".join(row["excerpt"] for row in _evidence(company, "Hi Dana, does this fit?", "bul_ibm_001"))
    assert all(line in shown for _section, line in briefing.facts)
    assert "Do Not Use As Proof" not in shown and "governed resume proof graph" not in shown


def test_wrapped_prose_is_joined_into_whole_sentences() -> None:
    lines = [line for _section, line in cards.Briefing.read(_real_briefing("Anthropic")).facts]
    assert "The role solves the gap between interest and repeatable deployment." in lines
    assert all(line[0].isupper() for line in lines)


def test_studio_names_the_recipient_and_asks_the_outreach_questions(built: cards.Paths) -> None:
    state = get_studio_session_contract().build_judge_v3_6check_ui_state(
        built.studio_pool, built.ledger, batch_index=2, project_id=cards.PROJECT_ID
    )
    labels = [c["surface_label"] for c in state["cases"]]
    assert labels == ["Executive Outreach · Senior Executive"] * 5 + ["Executive Outreach · Board Member"] * 5
    assert state["surface_rubric_id"] == cards.SURFACE_RUBRIC_ID
    assert not {"partition", "is_repeat_anchor", "canonical_case_id"} & set(state["cases"][0])


@pytest.mark.parametrize(
    ("change", "reason"),
    [
        ({"transport": "offline_template"}, "Claude CLI"),
        ({"model_drafted": False}, "Claude CLI"),
        ({"model_reported": ""}, "no model"),
        ({"prompt_hash": None}, "prompt hash"),
        ({"prompt_hash": "x"}, "prompt hash"),
        ({"session_id": None}, "no session_id"),
        # A real receipt, but for another reader or another touch than the card shows.
        ({"recipient_class": "board_member"}, "written for recipient_class 'board_member'"),
        ({"recipient_class": ""}, "written for recipient_class"),
        ({"touch_number": 3}, "written for touch_number 3"),
        ({"usage": {"input_tokens": 0, "output_tokens": 0}}, "token usage"),
        ({"usage": {}}, "token usage"),
    ],
)
def test_message_not_proven_model_written_is_refused(tmp_path: Path, change: dict[str, Any], reason: str) -> None:
    messages = _messages()
    messages[3]["drafting_provenance"].update(change)
    with pytest.raises(ValueError, match=rf"talent_partner_3: .*{reason}"):
        cards.build(_paths(tmp_path, messages))
    assert not (tmp_path / "evals").exists()


def test_one_receipt_cannot_vouch_for_two_messages(tmp_path: Path) -> None:
    messages = _messages()
    messages[2]["body"] = "Hi Dana, I typed this one by hand and pasted a receipt beside it. Does the receipt notice?"
    messages[2]["drafting_provenance"] = dict(messages[0]["drafting_provenance"])
    with pytest.raises(ValueError, match="talent_partner_0, talent_partner_2: share session_id"):
        cards.load_messages(_paths(tmp_path, messages).manifest, _resume())


def _claim_problems(body: str, *cited: str, touch: int = 1) -> str:
    message = _messages()[0]
    message.update(body=body, touch_number=touch, channel="email", cited_facts=[_fact(bullet) for bullet in cited])
    message["drafting_provenance"]["touch_number"] = touch
    return "; ".join(cards._message_problems(message, _resume()))


@pytest.mark.parametrize(
    ("body", "reason"),
    [
        ("I brought in $22M of revenue. Does that fit?", "$22M' from base_resume:bul_unify_006"),
        ("I brought in $22 million of revenue. Does that fit?", "base_resume:bul_unify_006"),
        ("Margins rose by twenty percent. Does that fit?", "base_resume:bul_unify_006"),
        ("The team grew from eight to twenty-eight specialists. Does that fit?", "28 specialists' from base_resume:bul_unify_006"),
        ("My team halved response times. Does that fit?", "50%' from base_resume:bul_ibm_004"),
        ("We cut the path to production from six months to three weeks. Does that fit?", "base_resume:bul_unify_004"),
        ("I moved three carriers to the cloud. Does that fit?", "3 carriers' from base_resume:bul_insurtech_001"),
        ("I lead one hundred and five engineers. Does that fit?", "105' from base_resume:bul_slalom_001"),
        ("My platforms held ninety-nine point nine percent uptime. Does that fit?", "base_resume:bul_ibm_001"),
        ("I achieved ninety-nine point ninety-nine percent uptime. Does that fit?", "base_resume:bul_insurtech_003"),
        ("I achieved ninety-nine point nine nine percent uptime. Does that fit?", "base_resume:bul_insurtech_003"),
        ("At IBM I ran platforms for banks. Does that fit?", "names IBM"),
        ("I did this at Unify for years. Does that fit?", "names Unify Consulting"),
        ("At EY I priced models. Does that fit?", "names Ernst & Young"),
    ],
)
def test_claim_the_card_could_not_support_is_refused(body: str, reason: str) -> None:
    """The live judge is given every fact, so a claim from an uncited one would divide it from the person."""
    assert reason in _claim_problems(body, "bul_slalom_004")


@pytest.mark.parametrize(
    ("body", "cited"),
    [
        ("At Unify Consulting I took the team from 8 to 28 specialists and brought in $22M. Does that fit?", "bul_unify_006"),
        ("At IBM response times fell by half. Does that fit?", "bul_ibm_004"),
        # Figures the briefing gives, plans to write again, and everyday numbers are not claims from another fact.
        ("You run 41 branches at 99.9% uptime. Could we talk again in six months?", "bul_slalom_004"),
        ("Unify the data first, or the 7 teams? One of those two halves comes first.", "bul_slalom_004"),
        # A figure found nowhere stays: the person and the judge can both see that nothing supports it.
        ("I saved 37% there. Does that fit?", "bul_slalom_004"),
    ],
)
def test_supported_and_harmless_figures_are_accepted(body: str, cited: str) -> None:
    message = _messages()[0]
    message["briefing_lines"].append("Its platform runs at 99.9% uptime")
    message.update(body=body, cited_facts=[_fact(cited)])
    assert cards._message_problems(message, _resume()) == []


BORROWED = (
    "At IBM, I engineered data tracking and monitoring for regulated financial environments that cut regulatory response "
    "latency by 50% while making operations more transparent. What does the board need to see?"
)


def test_a_phrase_from_an_uncited_bullet_of_the_same_job_is_refused(tmp_path: Path) -> None:
    """The card would show only the cited bullet, while the live judge reads both."""
    problem = _claim_problems(BORROWED, "bul_ibm_004")
    assert "'regulated financial environments'" in problem
    assert "in base_resume:bul_ibm_001, not in the cited base_resume:bul_ibm_004; pick another message" in problem
    messages = _messages()
    messages[0].update(body=BORROWED, cited_facts=[_fact("bul_ibm_004")])
    with pytest.raises(ValueError, match="talent_partner_0: says 'regulated financial environments'"):
        cards.build(_paths(tmp_path, messages))


@pytest.mark.parametrize(
    ("body", "cited"),
    [
        (BORROWED, ("bul_ibm_004", "bul_ibm_001")),  # both bullets are on the card
        ("Your regulated financial environments need this. Does that fit?", ("bul_ibm_004",)),  # not about the sender
        ("At IBM I served regulated financial firms. Does that fit?", ("bul_ibm_004",)),  # two words are everyday language
        ("At IBM I knew regulated work, financial teams, environments. Does that fit?", ("bul_ibm_004",)),  # no one phrase
        ("As SVP Engineering, Agentic AI Platforms, I did this. Does that fit?", ("bul_unify_004",)),  # the title shown
    ],
)
def test_a_phrase_the_card_shows_or_the_sender_does_not_claim_is_accepted(body: str, cited: tuple[str, ...]) -> None:
    assert _claim_problems(body, *cited) == ""


def test_only_a_third_note_without_claims_may_cite_nothing(tmp_path: Path) -> None:
    messages = _messages()
    messages[0]["cited_facts"] = []
    with pytest.raises(ValueError, match="talent_partner_0: cites no fact"):
        cards.build(_paths(tmp_path, messages))
    assert _claim_problems("The timing may be wrong. May I write again in three months?", touch=3) == ""
    assert _claim_problems("The timing may be wrong. May I write again in 2027?", touch=3) == ""
    assert "cites no fact, but states ['37%']" in _claim_problems("I saved 37% there. May I write again?", touch=3)
    assert "names IBM" in _claim_problems("My IBM years may still help. May I write again?", touch=3)


@pytest.mark.parametrize(
    ("field", "value", "reason"),
    [
        ("statement", "Generated $4.2B in revenue.", "statement differs"),
        ("title", "Chief Agentic AI Officer", "title"),
        ("employer", "Google", "employer"),
        ("dates", "2019-01 to 2020-01", "dates"),
        ("source_reference", "candidate_profile:fact_1", "not a usable base resume bullet"),
        # A real bullet that states a figure the user holds back.
        ("source_reference", "base_resume:bul_ibm_005", "not a usable base resume bullet"),
    ],
)
def test_fact_that_is_not_in_the_base_resume_is_refused(tmp_path: Path, field: str, value: str, reason: str) -> None:
    messages = _messages()
    messages[0]["cited_facts"][0][field] = value
    with pytest.raises(ValueError, match=reason):
        cards.build(_paths(tmp_path, messages))


def test_fact_may_keep_its_label_and_name_its_months() -> None:
    fact = _fact("bul_unify_004")
    _, bullet = _resume().by_reference["base_resume:bul_unify_004"]
    assert bullet.text.startswith("Production Adoption: ") and fact["statement"].startswith("Standardized ")
    assert _resume().problem({**fact, "statement": bullet.text, "dates": "Feb 2023 to June 2026"}) == ""
    assert _resume().problem({**_fact("bul_slalom_001"), "dates": "June 2026 - Present"}) == ""


def test_wrong_counts_and_copied_messages_are_refused(tmp_path: Path) -> None:
    messages = _messages()
    with pytest.raises(ValueError, match="board_member: 5 messages, expected exactly 6"):
        cards.build(_paths(tmp_path, messages[:-1]))
    messages[1]["body"] = messages[0]["body"].replace("Which slows you more?", "Which one slows you?")
    with pytest.raises(ValueError, match="talent_partner_1"):
        cards.build(_paths(tmp_path, messages))


def test_rebuild_is_refused_once_labels_exist_here_or_in_the_primary_checkout(built: cards.Paths) -> None:
    cards.build(built)  # nothing labeled yet
    _label(built, {"out_set_01": {}}, ledger=built.primary_ledger)
    with pytest.raises(ValueError, match="already holds labels"):
        cards.build(built)


def test_verify_reports_edits_and_stale_facts_but_keeps_labeled_evidence(built: cards.Paths) -> None:
    pool = _pool(built)
    pool["items"][0]["source_evidence_excerpts"][0]["excerpt"] = "An older wording of this fact."
    sha = cards._canonical_sha256(pool["items"][0]["source_evidence_excerpts"])
    pool["items"][0]["evidence_context_sha256"] = sha
    pool["items"][24:] = [_same_as_original(pool, it) for it in pool["items"][24:]]
    for path in (built.tracked_pool, built.studio_pool):
        path.write_text(json.dumps(pool), encoding="utf-8")
    assert any("out_set_01: not in today's base resume" in e for e in cards.verify(built))
    _label(built, {"out_set_02": {}})
    assert cards.verify(built) == []

    pool["items"][5]["core_answer_text"] += " Edited."
    built.tracked_pool.write_text(json.dumps(pool), encoding="utf-8")
    errors = cards.verify(built)
    assert any("out_set_06: the message does not match its hash" in e for e in errors)
    assert any("differs from the tracked pool" in e for e in errors)


def _same_as_original(pool: dict[str, Any], repeat: dict[str, Any]) -> dict[str, Any]:
    original = next(it for it in pool["items"] if it["case_id"] == repeat["canonical_case_id"])
    own = {k: repeat[k] for k in ("case_id", "canonical_case_id", "is_repeat_anchor")}
    return {**copy.deepcopy(original), **own}


def test_verify_says_when_the_studio_still_asks_the_old_questions(
    built: cards.Paths, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    doc = json.loads((ROOT / cards.SURFACE_RUBRICS_REL).read_text(encoding="utf-8"))
    engine = get_judge_v3_rigor_engine()
    old = doc["surfaces"][cards.SURFACE_RUBRIC_ID]
    old["checks"][0]["question"] = "Is this an older question?"
    old["rubric_sha256"] = engine.compute_rubric_doc_sha256(old)
    doc["rubric_sha256"] = engine.compute_rubric_doc_sha256(doc)
    stale = tmp_path / "old_questions.json"
    stale.write_text(json.dumps(doc), encoding="utf-8")
    monkeypatch.setattr(engine, "DEFAULT_SURFACE_HUMAN_RUBRICS_V3_PATH", stale)
    (error,) = cards.verify(built)
    assert "copy config/governance/surface_human_rubrics_v3.json to core-governance" in error


def test_install_copies_the_tracked_pool_and_never_replaces_labeled_cards(built: cards.Paths) -> None:
    built.primary_studio_pool.parent.mkdir(parents=True)
    built.primary_studio_pool.write_text("{}", encoding="utf-8")
    assert cards.install(built).startswith("installed")
    assert built.primary_studio_pool.read_bytes() == built.tracked_pool.read_bytes()
    _label(built, {"out_set_01": {}}, ledger=built.primary_ledger)
    assert cards.install(built).startswith("already installed")
    built.primary_studio_pool.write_text("{}", encoding="utf-8")
    with pytest.raises(ValueError, match="were not replaced"):
        cards.install(built)


def test_install_refuses_a_pool_that_fails_its_checks(built: cards.Paths) -> None:
    built.tracked_pool.write_text(json.dumps({**_pool(built), "items": _pool(built)["items"][:20]}), encoding="utf-8")
    with pytest.raises(ValueError, match="20 cards, expected 30"):
        cards.install(built)
    assert not built.primary_studio_pool.exists()


VOICE = "cold_reader_jargon_free"
JUDGE_VOICE = "non_generic_peer_voice"


def _verdicts(paths: cards.Paths, judge_no: dict[str, str], *, card_count: int = cards.CANONICAL_COUNT) -> Path:
    """Live-judge verdicts for the first cards; ``judge_no`` is case id to the judge check it fails."""
    judge_ids = json.loads((ROOT / cards.SURFACE_RUBRICS_REL).read_text())["surfaces"][cards.SURFACE_RUBRIC_ID]["judge_check_ids"]
    rows = [
        {
            "artifact_sha256": it["artifact_sha256"],
            "checks": {j: {"verdict": "NO" if judge_no.get(it["case_id"]) == j else "YES"} for j in judge_ids.values()},
        }
        for it in _pool(paths)["items"][:card_count]
    ]
    out = paths.manifest.with_name("verdicts.json")
    out.write_text(json.dumps({"verdicts": rows}), encoding="utf-8")
    return out


def test_compare_counts_agreement_per_check_and_recipient(built: cards.Paths) -> None:
    labeled = {f"out_set_{n:02d}": {} for n in range(1, 12)}
    labeled["out_set_01"] = {VOICE: False}
    repeat = _pool(built)["items"][24]
    labeled[repeat["canonical_case_id"]] = labeled.get(repeat["canonical_case_id"], {})
    labeled[repeat["case_id"]] = dict(labeled[repeat["canonical_case_id"]])
    _label(built, labeled)
    verdicts = _verdicts(built, {"out_set_06": JUDGE_VOICE})
    report = cards.compare(built, verdicts, labels=built.ledger)
    assert report["compared"] == 11 and (report["repeats_same_answers"], report["repeats_scored"]) == (1, 1)
    for check in (VOICE, "overall"):
        assert report["agreement"][check]["all"] == {"n": 11, "agree": 9, "too_easy": 1, "too_strict": 1}
        assert report["agreement"][check]["recruiter"] == {"n": 5, "agree": 4, "too_easy": 1, "too_strict": 0}
        assert report["agreement"][check]["hiring_manager"] == {"n": 5, "agree": 4, "too_easy": 0, "too_strict": 1}
        assert report["agreement"][check]["senior_executive"]["agree"] == 1
    assert report["agreement"]["unsupported_claim_absent"]["all"]["agree"] == 11
    text = cards.format_comparison(report)
    assert "Sounds Like One Peer to Another" in text and "9/11" in text and "Overall pass or fail" in text


def test_compare_takes_a_verdict_for_every_card_but_not_two_that_disagree(built: cards.Paths) -> None:
    """Judging all 30 cards gives each repeated message two verdicts under one hash."""
    _label(built, {f"out_set_{n:02d}": {} for n in range(1, 12)})
    every_card = _verdicts(built, {}, card_count=cards.SAMPLE_COUNT)
    assert cards.compare(built, every_card, labels=built.ledger)["compared"] == 11
    with pytest.raises(ValueError, match="two different verdicts for message .* repeat card"):
        cards.compare(built, _verdicts(built, {"out_set_30": JUDGE_VOICE}, card_count=cards.SAMPLE_COUNT), labels=built.ledger)


def test_compare_refuses_fewer_than_ten_labels(built: cards.Paths) -> None:
    _label(built, {f"out_set_{n:02d}": {} for n in range(1, 10)})
    with pytest.raises(ValueError, match="at least 10"):
        cards.compare(built, _verdicts(built, {}), labels=built.ledger)
    _label(built, {"out_set_10": {}})
    assert cards.compare(built, _verdicts(built, {}), labels=built.ledger)["compared"] == 10


def test_compare_refuses_verdicts_that_answer_other_checks(built: cards.Paths) -> None:
    path = _verdicts(built, {})
    doc = json.loads(path.read_text(encoding="utf-8"))
    doc["verdicts"][0]["checks"].pop(JUDGE_VOICE)
    path.write_text(json.dumps(doc), encoding="utf-8")
    with pytest.raises(ValueError, match="answers"):
        cards.compare(built, path, labels=built.ledger)


def test_inspect_prints_every_card_in_order_with_the_rows_seen_first(
    built: cards.Paths, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(cards.Paths, "for_repo", staticmethod(lambda _root, _manifest=None: built))
    before = built.tracked_pool.read_bytes()
    assert cards.main(["--inspect"]) == 0
    printed = capsys.readouterr().out
    items = _pool(built)["items"]
    blocks = re.split(r"^===== (out_set_\d\d) =====$", printed, flags=re.MULTILINE)
    assert blocks[1::2] == [it["case_id"] for it in items]
    for block, item in zip(blocks[2::2], items):
        assert f"Recipient: {item['judge_surface'].partition(':')[2].replace('_', ' ')}\n" in block
        assert f"Prompt: {item['prompt_text']}\n" in block
        subject, _, body = item["core_answer_text"].rpartition("\n\nHi Dana,")
        assert f"Hi Dana,{body}" in block or item["core_answer_text"] in block
        assert (f"Subject: {subject.removeprefix('Subject: ')}\n" if subject else "Subject: (none)\n") in block
        assert all(row["excerpt"] in block for row in item["source_evidence_excerpts"][:3])
    # A repeat must not be marked: the reader may also be the one who labels the cards.
    assert not any(mark in printed for mark in ("repeat_anchor", "canonical_case_id", "Repeat of", "final_holdout"))
    assert built.tracked_pool.read_bytes() == before

    many = {"items": [{**items[0], "source_evidence_excerpts": [{"source": "S", "excerpt": f"row {n}."} for n in range(5)]}]}
    text = cards.format_cards(many)
    assert "first 3 of 5 rows" in text and "row 2." in text and "row 3." not in text


def test_command_line_builds_verifies_installs_and_reports_errors(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    paths = _paths(tmp_path)
    monkeypatch.setattr(cards.Paths, "for_repo", staticmethod(lambda _root, _manifest=None: paths))
    assert cards.main(["--verify"]) == 1 and "missing pool" in capsys.readouterr().err
    assert cards.main(["--build"]) == 0 and '"sample_count": 30' in capsys.readouterr().out
    assert cards.main(["--install"]) == 0 and capsys.readouterr().out.startswith("installed: ")
    assert cards.main(["--compare", str(_verdicts(paths, {}))]) == 1
    assert "at least 10 are needed" in capsys.readouterr().err


def test_split_companies_needs_two_companies_and_balances_the_halves() -> None:
    messages = _messages()
    halves = cards.split_companies(messages, seed=cards.PRESENTATION_SEED)
    assert set(halves) == set(COMPANIES) and halves == cards.split_companies(messages, seed=cards.PRESENTATION_SEED)
    dev = sum(halves[m["company"]] == "dev" for m in messages)
    assert dev == 12
    with pytest.raises(ValueError, match="at least two companies"):
        cards.split_companies([{**m, "company": "Citi"} for m in messages], seed=1)


def test_check_pool_names_a_wrong_order_a_split_company_and_a_near_repeat() -> None:
    pool = cards.build_pool_document(_messages(), _resume(), manifest_sha256="0" * 64)
    assert cards.check_pool(pool, _resume()) == []

    swapped = copy.deepcopy(pool)
    swapped["items"][0], swapped["items"][5] = swapped["items"][5], swapped["items"][0]
    errors = cards.check_pool(swapped, _resume())
    assert "case ids are not numbered in file order" in errors
    assert "cards are not grouped by recipient in the agreed order" in errors

    split = copy.deepcopy(pool)
    first = split["items"][0]
    first["partition"] = "dev" if first["partition"] == "final_holdout" else "final_holdout"
    assert any("sits in more than one partition" in e for e in cards.check_pool(split, _resume()))

    close = copy.deepcopy(pool)
    close["items"][24]["canonical_case_id"] = "out_set_21"
    assert any("not at least 10 cards earlier" in e for e in cards.check_pool(close, _resume()))


def test_check_in_studio_reports_cards_the_studio_would_show_differently(built: cards.Paths) -> None:
    rubric = cards.surface_rubric_sha256(ROOT)
    assert cards.check_in_studio(built.tracked_pool, built.ledger, rubric) == []
    (error,) = cards.check_in_studio(built.tracked_pool, built.ledger, "0" * 64)
    assert "the studio asks question set" in error


def test_labels_for_every_recipient_load_in_the_label_store(built: cards.Paths) -> None:
    _label(built, {f"out_set_{n:02d}": {} for n in (1, 6, 11, 16)})
    store = ExternalRubricHumanStore(built.ledger, ROOT / DEFAULT_EXTERNAL_RUBRIC_V2_REL_PATH)
    assert {r.judge_surface for r in store.load_records()} == set(cards.RECIPIENT_SURFACES.values())


def test_human_questions_match_the_live_judge() -> None:
    """The studio asks a person exactly what the live single-message outreach judge is asked, check for check."""
    human = json.loads((ROOT / cards.SURFACE_RUBRICS_REL).read_text(encoding="utf-8"))["surfaces"][cards.SURFACE_RUBRIC_ID]
    assert human["aligned_judge_profile_id"] == "outreach_sequence:outreach_single_draft"
    profile = JudgeRubricRegistryV3.load().get_profile(human["aligned_judge_profile_id"])
    assert human["pass_threshold"] == profile.pass_threshold
    assert human["cold_read_question"] == profile.cold_read_question
    judge = {c.external_check_id: (c.id, c.question, c.critical, c.weight, c.failure_tag) for c in profile.checks}
    assert len(judge) == len(profile.checks), "two judge checks share one human question"
    asked = {
        c["id"]: (human["judge_check_ids"][c["id"]], c["question"], c["critical"], c["weight"], c["failure_tag"])
        for c in human["checks"]
    }
    assert asked == judge


def test_real_messages_build_with_everything_the_judge_reads_on_each_card(tmp_path: Path) -> None:
    """Built in a temporary folder from the tracked messages, so a rewritten message is covered too."""
    manifest = ROOT / cards.MANIFEST_REL
    if not manifest.is_file():
        pytest.skip(reason="evals/outreach_calibration_messages_v1.json has not been generated yet")
    messages = json.loads(manifest.read_text(encoding="utf-8"))["messages"]
    refused = {m["message_id"]: cards._borrowed_phrases(m, _resume()) for m in messages}
    # The first version of this one message borrowed a phrase; no other message may be refused for that.
    assert {message_id for message_id, problems in refused.items() if problems} <= {"anthropic_board_member_t1"}
    for message in messages:
        if refused[message["message_id"]]:
            message["body"] = message["body"].replace("for regulated financial environments ", "")
    paths = _paths(tmp_path, messages)
    cards.build(paths)
    assert cards.verify(paths) == []
    first = paths.tracked_pool.read_bytes()
    cards.build(paths)
    assert paths.tracked_pool.read_bytes() == first
    by_text = {it["core_answer_text"].split("\n\n", 1)[-1]: it for it in _pool(paths)["items"][:24]}
    for message in messages:
        rows = by_text[message["body"].split("\n\n", 1)[-1] if not message["subject"].strip() else message["body"]]
        shown = " ".join(row["excerpt"] for row in rows["source_evidence_excerpts"])
        briefing = cards.Briefing.read(message["briefing_lines"])
        assert all(line in shown for line in [*(line for _section, line in briefing.facts), *briefing.guidance])


def test_tracked_cards_are_current_once_real_messages_exist() -> None:
    paths = cards.Paths.for_repo(ROOT)
    if not paths.manifest.is_file():
        pytest.skip(reason="evals/outreach_calibration_messages_v1.json has not been generated yet")
    # The git-ignored studio copy does not exist in a fresh checkout, so check the tracked pool alone.
    assert cards.verify(replace(paths, studio_pool=paths.tracked_pool)) == []


def test_curating_the_test_corpus_leaves_the_outreach_cards_alone(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from ops_scripts import curate_ide_judge_gold_corpus as curate

    for rel in ("config/governance", "apps_eval/rubrics"):
        (tmp_path / rel).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / rel).symlink_to(ROOT / rel, target_is_directory=True)
    targets = [tmp_path / cards.TRACKED_POOL_REL, tmp_path / cards.STUDIO_POOL_REL]
    older = tmp_path / cards.STUDIO_POOL_REL.with_name("outreach_blind_pool.v1.json")
    for path in targets:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("real cards", encoding="utf-8")
    monkeypatch.setattr(curate, "REPO_ROOT", tmp_path)
    assert curate.main() == 0
    assert [p.read_text(encoding="utf-8") for p in targets] == ["real cards"] * 2
    assert (tmp_path / "data/judge_calibration/outreach_gold_candidates.v1.jsonl").is_file()
    # The studio opens this older file when the real cards are missing, so nothing may leave test cases there.
    assert not older.exists() and older.with_name("resume_blind_pool.v1.json").is_file()
