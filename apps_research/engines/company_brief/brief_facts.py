"""The research notes as a numbered list of facts, each in the words of its source.

The targeting brief prints these facts word for word; the writer model only picks them by number. A
fact is an operator claim, a news headline, or one sentence of a web passage. The only change made to
source text is typographic: long dashes become hyphens and runs of spaces collapse.

A fact that would make the finished brief fail a later check (the brief contract, the judges' style and
directive checks) or that restates the job description is taken off the list here, with its reason, so
nothing the writer can pick by number can fail those checks.
"""
from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass, field
from email.utils import parsedate_to_datetime
from typing import Any, Iterator
from urllib.parse import urlparse

from apps_eval.graders.judge.preflight_lint import run_preflight_lint
from apps_research.engines.company_brief.operator_briefing import OPERATOR_BRIEFING_CLAIM_PREFIX
from apps_research.engines.company_brief.source_provenance import (
    EvidenceRecord,
    parse_evidence_records,
    plain_dashes,
)
from apps_research.types.apps_rg_targeting_brief_contract import (
    jd_restatement_phrases,
    normalize_targeting_brief_text,
    validate_targeting_brief_text,
)

REASON_RESTATES_JD = "restates_the_job_description"
REASON_CONTRACT = "breaks_the_brief_contract"
REASON_STYLE = "uses_a_word_the_judge_lint_rejects"
REASON_DIRECTIVE = "reads_as_an_instruction_to_a_reviewer"
REASON_NO_SOURCE = "has_no_source_page"
REASON_FRAGMENT = "is_not_a_complete_sentence"
REASON_TOO_LONG = "is_too_long_for_one_bullet"
REASON_ADDRESSES_READER = "speaks_to_its_own_reader"
REASON_NEEDS_CONTEXT = "needs_the_sentence_before_it"

_MIN_SENTENCE_WORDS = 5
_MAX_SENTENCE_CHARS = 420
_MAX_TITLE_CHARS = 220

_FAMILY_HEADING_RE = re.compile(r"^### (?P<family>\S.*)$")
# News items: "Headline - Publisher: Source: Publisher. (Article published DATE.) Headline Publisher".
_NEWS_ITEM_RE = re.compile(
    r"^(?P<title>.+?): Source: (?P<publisher>.+?)\. "
    r"(?:\(Article published (?P<published>[^)]+?)\.?\)|Published: (?P<published_plain>[^.]+)\.)"
)
_ENCYCLOPEDIA_TITLE_RE = re.compile(r"^.{1,220}? - (?P<publisher>Wikipedia): (?=\S)")
# Company newsroom pages: "Headline (host, DATE): article text".
_DATED_TITLE_RE = re.compile(r"^.{1,220}? \((?P<host>[a-z0-9.-]+\.[a-z]{2,}), (?P<published>[^)]+)\): (?=\S)")
_SENTENCE_END_RE = re.compile(r"[.!?][\"'\u201d\u2019)\]]*\s+(?=[\"'\u201c\u2018(\[]?[A-Z0-9])")
_ABBREVIATION_END_RE = re.compile(
    r"(?:^|[\s(])(?:Mr|Mrs|Ms|Dr|Prof|Sr|Jr|St|Inc|Corp|Co|Ltd|No|vs|Art|Gen|Sen|Rep|Gov|approx|"
    r"e\.g|i\.e|(?:[A-Z]\.)*[A-Z])\.$"
)
_COMPLETE_END_RE = re.compile(r"[.!][\"'\u201d\u2019)\]]*$")
_CLOSING_PUNCTUATION_RE = re.compile(r"[.!?][\"'\u201d\u2019)\]]*$")
_TRUNCATED_RE = re.compile(r"\u2026|\.\.\.")
_ADDRESSES_READER_RE = re.compile(r"\b(?:we|our|ours|us|you|your|yours|my|me)\b|\bI\b(?!\.)|\?$", re.IGNORECASE)
_NEEDS_CONTEXT_RE = re.compile(
    r"^[\"'\u201c\u2018(]?(?:it|its|they|their|he|his|she|her|this|these|those|that|such|both|also|but|and|"
    r"however|instead|meanwhile|then|there)\b",
    re.IGNORECASE,
)
# A brief with nothing wrong in it, to test one fact at a time against the real contract.
_CONTRACT_FRAME = (
    "# Company briefing packet\n## Company Strategy\n{bullet}\n## Leadership\n## Outreach\n"
    "## Sources\n- [1] Publisher. https://source.example/page"
)


@dataclass(frozen=True)
class BriefFact:
    """One statement of a source, in the source's words."""

    fact_id: int
    text: str
    url: str
    family: str
    publisher: str
    published: str = ""
    is_headline: bool = False

    @property
    def statement(self) -> str:
        """The fact as the brief prints it: a headline says whose it is; a claim gets its full stop."""
        lead = ""
        if self.is_headline:
            lead = f"Headline in {self.publisher}{', ' + self.published if self.published else ''}: "
        stop = "" if _CLOSING_PUNCTUATION_RE.search(self.text) else "."
        return f"{lead}{self.text}{stop}"

    def as_dict(self) -> dict[str, Any]:
        return {"fact_id": self.fact_id, "family": self.family, "url": self.url, "text": self.text}


@dataclass(frozen=True)
class LeftOutFact:
    """A statement of a source that the brief cannot use, and why."""

    text: str
    url: str
    family: str
    reason: str

    def as_dict(self) -> dict[str, str]:
        return {"family": self.family, "url": self.url, "text": self.text, "reason": self.reason}


@dataclass(frozen=True)
class FactSheet:
    """The facts the writer may pick from, and the statements that were taken off the list."""

    facts: tuple[BriefFact, ...] = ()
    left_out: tuple[LeftOutFact, ...] = ()
    by_id: dict[int, BriefFact] = field(init=False, repr=False, compare=False)

    def __post_init__(self) -> None:
        object.__setattr__(self, "by_id", {fact.fact_id: fact for fact in self.facts})

    def left_out_summary(self) -> dict[str, Any]:
        """How many statements were left out per reason, and each one that repeats the job description."""
        return {
            "counts": dict(sorted(Counter(item.reason for item in self.left_out).items())),
            REASON_RESTATES_JD: [item.as_dict() for item in self.left_out if item.reason == REASON_RESTATES_JD],
        }


@dataclass(frozen=True)
class _Statement:
    text: str
    publisher: str
    published: str = ""
    is_headline: bool = False
    refusal: str = ""


def _host(url: str) -> str:
    return (urlparse(url).hostname or "").removeprefix("www.")


def _display_date(raw: str) -> str:
    try:
        parsed = parsedate_to_datetime(raw)
    except (TypeError, ValueError):
        return raw.strip()
    return f"{parsed.day} {parsed:%B %Y}"


def split_sentences(text: str) -> list[str]:
    """``text`` cut after each full sentence; "Inc.", initials and titles such as "Dr." end none."""
    sentences: list[str] = []
    start = 0
    for match in _SENTENCE_END_RE.finditer(text):
        head = text[start : match.end()].rstrip()
        if _ABBREVIATION_END_RE.search(head):
            continue
        sentences.append(head)
        start = match.end()
    sentences.append(text[start:].strip())
    return [sentence for sentence in sentences if sentence]


def _sentence_refusal(sentence: str) -> str:
    """Why a sentence cut out of a web passage cannot stand alone in the brief, or ""."""
    if _ADDRESSES_READER_RE.search(sentence):
        return REASON_ADDRESSES_READER
    if (
        _TRUNCATED_RE.search(sentence)
        or not _COMPLETE_END_RE.search(sentence)
        or sentence[:1].islower()
        or len(sentence.split()) < _MIN_SENTENCE_WORDS
    ):
        return REASON_FRAGMENT
    if _NEEDS_CONTEXT_RE.match(sentence):
        return REASON_NEEDS_CONTEXT
    return REASON_TOO_LONG if len(sentence) > _MAX_SENTENCE_CHARS else ""


def _passage_body(text: str, url: str) -> tuple[str, str, str]:
    """(article text, publisher, date) of a web record, with its page title taken off the front."""
    encyclopedia = _ENCYCLOPEDIA_TITLE_RE.match(text)
    if encyclopedia:
        return text[encyclopedia.end() :], encyclopedia.group("publisher"), ""
    dated = _DATED_TITLE_RE.match(text)
    if dated:
        return text[dated.end() :], dated.group("host"), dated.group("published")
    title, colon, body = text.partition(": ")
    if colon and body and len(title) <= _MAX_TITLE_CHARS and not _SENTENCE_END_RE.search(title):
        return body, _host(url), ""
    return text, _host(url), ""


def _statements(record: EvidenceRecord) -> Iterator[_Statement]:
    text = plain_dashes(record.text)
    if text.startswith(OPERATOR_BRIEFING_CLAIM_PREFIX):
        # One claim is one statement: the operator wrote and cited it as a unit.
        yield _Statement(text.removeprefix(OPERATOR_BRIEFING_CLAIM_PREFIX).strip(), _host(record.url))
        return
    news = _NEWS_ITEM_RE.match(text)
    if news:
        publisher = news.group("publisher").strip()
        headline = news.group("title").removesuffix(f" - {publisher}").strip()
        date = _display_date(news.group("published") or news.group("published_plain") or "")
        refusal = REASON_FRAGMENT if _TRUNCATED_RE.search(headline) else ""
        yield _Statement(headline, publisher.removeprefix("www."), date, is_headline=True, refusal=refusal)
        return
    body, publisher, published = _passage_body(text, record.url)
    for sentence in split_sentences(body):
        yield _Statement(sentence, publisher, published, refusal=_sentence_refusal(sentence))


def _brief_refusal(statement: str, *, jd_text: str) -> str:
    """Why this statement, printed as a bullet, would fail a check the whole brief must pass, or ""."""
    from apps_research.integrations.apps_rg_handoff import (  # noqa: PLC0415
        targeting_brief_adversarial_directive_reason,
    )

    # The contract reads a bullet's first wrapped line; a restatement further on is one all the same.
    if jd_restatement_phrases(statement, jd_text):
        return REASON_RESTATES_JD
    lint = run_preflight_lint(statement)
    if targeting_brief_adversarial_directive_reason(statement) or (
        "prompt_injection_directive_detected" in lint.failed_gates
    ):
        return REASON_DIRECTIVE
    if not lint.passed:
        return REASON_STYLE
    bullet = normalize_targeting_brief_text(f"- {statement} [1]")
    if not validate_targeting_brief_text(_CONTRACT_FRAME.format(bullet=bullet), jd_text=jd_text).valid:
        return REASON_CONTRACT
    # "[12]" in a source is a footnote there; in the brief it would read as one of the brief's own markers.
    return REASON_CONTRACT if re.search(r"\[\d{1,2}\]", statement) else ""


def _findings_from_notes(research_notes: str) -> dict[str, str]:
    """The notes back in families; read from the notes so a fact is always in the text the judges get."""
    families: dict[str, list[str]] = {}
    current = families.setdefault("", [])
    for line in str(research_notes or "").splitlines():
        heading = _FAMILY_HEADING_RE.match(line)
        if heading:
            current = families.setdefault(heading.group("family").strip(), [])
        else:
            current.append(line)
    return {family: "\n".join(lines) for family, lines in families.items() if any(lines)}


def collect_brief_facts(research_notes: str, *, jd_text: str) -> FactSheet:
    """Number every usable statement of the notes; record every other one with the reason it is out.

    Retrieval returns the same page for several topics; a statement counts once, where it first stands.
    """
    facts: list[BriefFact] = []
    left_out: list[LeftOutFact] = []
    seen: set[str] = set()
    for record in parse_evidence_records(_findings_from_notes(research_notes)):
        for found in _statements(record) if record.text else ():
            key = found.text.casefold().rstrip(".")
            if key in seen:
                continue
            fact = BriefFact(
                fact_id=len(facts) + 1,
                text=found.text,
                url=record.url,
                family=record.family,
                publisher=found.publisher,
                published=found.published,
                is_headline=found.is_headline,
            )
            if not record.url:
                # Not marked as seen: the same statement may follow with a page a reader can open.
                left_out.append(LeftOutFact(found.text, "", record.family, REASON_NO_SOURCE))
                continue
            seen.add(key)
            reason = found.refusal or _brief_refusal(fact.statement, jd_text=jd_text)
            if reason:
                left_out.append(LeftOutFact(found.text, record.url, record.family, reason))
            else:
                facts.append(fact)
    return FactSheet(facts=tuple(facts), left_out=tuple(left_out))


__all__ = [
    "BriefFact",
    "FactSheet",
    "LeftOutFact",
    "REASON_ADDRESSES_READER",
    "REASON_CONTRACT",
    "REASON_DIRECTIVE",
    "REASON_FRAGMENT",
    "REASON_NEEDS_CONTEXT",
    "REASON_NO_SOURCE",
    "REASON_RESTATES_JD",
    "REASON_STYLE",
    "REASON_TOO_LONG",
    "collect_brief_facts",
    "split_sentences",
]
