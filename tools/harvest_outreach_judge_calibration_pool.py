"""Build, check, install and compare the outreach calibration cards.

A person scores 30 cards with the live outreach judge's six questions: 24 real model-written messages,
six for each kind of recipient, plus 6 repeats that show how steady the scoring is. The cards come from a
JSON manifest of generated messages; nothing here writes or edits a message, and nothing in the pool says
how good a message is expected to be.

    python -m tools.harvest_outreach_judge_calibration_pool --build      # manifest -> both pool copies
    python -m tools.harvest_outreach_judge_calibration_pool --verify     # read-only checks, studio included
    python -m tools.harvest_outreach_judge_calibration_pool --install    # after a merge: the copy the studio opens
    python -m tools.harvest_outreach_judge_calibration_pool --compare verdicts.json
    python -m tools.harvest_outreach_judge_calibration_pool --inspect    # print every card, for a read-through

Manifest (``evals/outreach_calibration_messages_v1.json``): ``{"messages": [...]}``, each with ``message_id``,
``company``, ``role_sought``, ``recipient_type``, ``recipient_title``, ``recipient_name`` (a stand-in first
name), ``channel``, ``touch_number``, ``subject``, ``body`` (the writer's raw text), ``cited_facts`` (``id``,
``employer``, ``title``, ``dates``, ``statement``, ``source_reference`` = ``base_resume:<bullet id>``),
``briefing_lines`` (the briefing file's lines as written, headings and bullet marks kept) and
``drafting_provenance`` (the writer's own receipt: ``transport``, ``model_drafted``, ``model_reported``,
``recipient_class``, ``touch_number``, ``session_id``, ``prompt_hash`` and ``usage``).

A message is refused when its receipt was made for another card, when it states a resume figure or an employer
that none of its cited facts or briefing lines hold, or when a sentence about the sender borrows the words of an
uncited bullet from a job it does cite: the card would show no support for a claim the live judge can check,
because the judge is given every fact.

Verdict file for ``--compare``: ``{"verdicts": [...]}``, each with the card's ``artifact_sha256`` and the live
judge's ``checks`` (judge check id to YES/NO, a boolean, or the judge receipt's ``{"verdict": ...}``). A repeat
shares its original's hash, so it may be left out or given the same answers; two different answers are refused.
"""
from __future__ import annotations

import argparse
from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from decimal import Decimal
import json
import math
from pathlib import Path
import random
import re
import sys
from typing import Any

from infrastructure.config.base_resume_reader import BaseResumeBullet, BaseResumeError, BaseResumeJob, load_base_resume
from tools.atomic_concurrency import (
    atomic_copy_file,
    atomic_write_json,
    default_mutex_path,
    exclusive_sentinel_lock,
)
from tools.harvest_resume_judge_calibration_pool import (
    BASE_FORBIDDEN_BLIND_KEYS,
    EXTERNAL_RUBRIC_ID,
    EXTERNAL_RUBRIC_SHA256,
    REPEAT_ANCHOR_META_KEYS,
    SCHEMA_VERSION_LEDGER,
    SCHEMA_VERSION_POOL,
    STUDIO_BATCH_SIZE,
    SURFACE_RUBRICS_REL,
    _canonical_sha256,
    _collect_forbidden_keys,
    _primary_checkout_root,
    _read_json,
    _sha256_file,
    _sha256_text,
)

SURFACE_RUBRIC_ID = "outreach_human_rubric_v3"
PROJECT_ID = "agents-outreach"
MANIFEST_REL = Path("evals/outreach_calibration_messages_v1.json")
TRACKED_POOL_REL = Path("evals/outreach_blind_pool_v2.json")
# Git-ignored; the studio opens this copy in the primary checkout.
STUDIO_POOL_REL = Path("artifacts/eval_harness/blind_packets/outreach_blind_pool_v2.json")
LEDGER_REL = Path("evals/ide_judge_outreach_human_labels_v2.json")

# Recipient types in card order, and the case-line name the studio shows for each.
RECIPIENT_SURFACES: dict[str, str] = {
    "talent_partner": "outreach_engine:recruiter",
    "hiring_manager": "outreach_engine:hiring_manager",
    "executive_peer": "outreach_engine:senior_executive",
    "board_member": "outreach_engine:board_member",
}
MESSAGES_PER_TYPE = 6
FIRST_BATCHES_PER_TYPE = 5  # the sixth of each type opens batch 3
# The types shown first repeat twice, so every repeat sits at least one full batch from its original.
REPEATS_PER_TYPE = {"talent_partner": 2, "hiring_manager": 2, "executive_peer": 1, "board_member": 1}
CANONICAL_COUNT = MESSAGES_PER_TYPE * len(RECIPIENT_SURFACES)
SAMPLE_COUNT = CANONICAL_COUNT + sum(REPEATS_PER_TYPE.values())
PARTITIONS: tuple[str, str] = ("dev", "final_holdout")
PRESENTATION_SEED = 20261222
CASE_PREFIX = "out_set_"
MAX_BODY_OVERLAP = 0.35
MIN_LABELS_TO_COMPARE = 10
VISIBLE_ROWS = 3  # the studio hides later evidence rows until the person asks for them
MAX_LINKED_LINES = 3
MAX_LOOSE_LINES = 2  # lines tied to the message by ordinary words only, with no figure or name in common
MIN_PHRASE_WORDS = 3  # this many meaningful words in a row point to one resume bullet

CHANNEL_NAMES = {
    "inmail": "LinkedIn InMail",
    "connection_note": "LinkedIn connection note",
    "email": "email",
    "follow_up": "message",  # always a later touch, so it reads "follow-up message"
}
TOUCH_NAMES = {1: "a first note", 2: "sent after one earlier note", 3: "sent after two earlier notes"}
# These readers judge the note against a job. Notes to the others must not mention it, so on their cards every
# briefing fact about the job is labeled as such and comes last. Pitch guidance keeps its own label on every card.
ROLE_MATTERS_TO = frozenset({"talent_partner", "hiring_manager"})
JOB_AD_LABEL = "our reading of the job ad"

_MONTHS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")
_DATE_RE = re.compile(r"\b(\d{4})-(\d{2})\b|\b([A-Z][a-z]{2})[a-z]*\.?\s+(\d{4})\b|\b(present|current)\b", re.IGNORECASE)
# Words too common in these messages and briefings to show that one draws on the other.
_COMMON_WORDS = frozenset(
    "about accept across adding after again alongside already also always another answer asked asks back been before "
    "being best better "
    "between board both bring brings brought build built business came candidate change changed come comes company "
    "compare conversation could deliver delivery does down each earlier even every experience faster firm first four from full "
    "gave give gives good hard harder have help helps here hiring into just keep kept know last late lead leader "
    "leaders leading leave less like line lines look made make makes manager many matter matters more most move moved "
    "moves much must need needs never next note often once only open operator other over own part path people place "
    "point problem put question questions ready really record report reporting reports right role same second seen "
    "should show some still such system systems take taken team teams than that their them then there these they "
    "thing things this those three through time today took toward turn turned turns under used using very want week "
    "weigh well were what when where whether which while whole will with without work worked working works would year years "
    "your".split()
)
_JOB_TITLES = frozenset("CAIDO CAO CDO CEO CFO CIO CISO CITO COO CPO CRO CTO EVP SVP".split())
# Words that may stand inside a phrase without ending it.
_LINK_WORDS = frozenset("a ai an and across at by for in of on or the to".split())
_TIME_WORDS = frozenset({"minut", "hour", "day", "week", "month", "quarte", "year"})
_UNITS = "one two three four five six seven eight nine".split()
_TEENS = "ten eleven twelve thirteen fourteen fifteen sixteen seventeen eighteen nineteen".split()
_TENS = "twenty thirty forty fifty sixty seventy eighty ninety".split()
_NUMBER_WORDS = {
    **{w: n for n, w in enumerate(_UNITS + _TEENS, start=1)},
    **{w: n for n, w in zip(range(20, 100, 10), _TENS)},
    **{f"{ten}-{unit}": n + m for n, ten in zip(range(20, 100, 10), _TENS) for m, unit in enumerate(_UNITS, start=1)},
}
_DIGIT_WORD = "|".join(["zero", *_UNITS])
_BELOW_HUNDRED = rf"(?:(?:{'|'.join(_TENS)})[- ](?:{'|'.join(_UNITS)})|{'|'.join(_UNITS + _TEENS + _TENS)})"
_NUMBER_WORD_RE = re.compile(
    rf"\b(?:(?P<hundreds>an?|{'|'.join(_UNITS)})[- ]hundred(?:(?:[- ]and)?[- ](?P<rest>{_BELOW_HUNDRED}))?"
    rf"|(?P<small>{_BELOW_HUNDRED}|zero(?=[- ]point\b)))"
    # "point nine nine" is said digit by digit; "point ninety-nine" is one number.
    rf"(?:[- ]point[- ](?P<decimals>(?:{_DIGIT_WORD})(?:[- ](?:{_DIGIT_WORD}))+|{_BELOW_HUNDRED}|zero))?\b",
    re.IGNORECASE,
)
_DASHES = dict.fromkeys(map(ord, "\u2010\u2011\u2012\u2013\u2014\u2212"), "-")
# "SR 26-2" or "OCC 2026-13": a rule number points to one thing, unlike the plain numbers inside it. Only known
# issuers count, so "FY 2027-28" and "RoTCE 11-13%" stay ranges.
_RULE_NUMBER_RE = re.compile(
    r"\b(?:SR|OCC|FIL|SP|(?i:bulletins?|letters?|circulars?))[\s-](\d{2,4}-\d{1,3})\b(?!\s?%|[\s-]per\s?cent\b)"
)
_WORD_RE = re.compile(r"[A-Za-z][A-Za-z&]*[A-Za-z]")
# What a briefing says about the open job, as against about the company.
_JOB_AD_RE = re.compile(
    r"\bJD\b|\bjob (?:ad|advert|description|posting)\b|\bthe job is\b|\bthis (?:job|role|position)\b"
    r"|\bthe (?:role|position)\b(?! of\b)|\brole newly created\b|\bdirect manager\b",
    re.IGNORECASE,
)
_SENDER_RE = re.compile(r"\b(?:I|my|we|our)\b", re.IGNORECASE)
_HALVED_RE = re.compile(r"\b(?:(?:by|in) (?:a )?half|halved|halving)\b", re.IGNORECASE)
_MAGNITUDES = {
    **dict.fromkeys(("k", "thousand"), 10**3),
    **dict.fromkeys(("m", "mm", "million"), 10**6),
    **dict.fromkeys(("b", "bn", "billion"), 10**9),
}
_FIGURE_RE = re.compile(
    r"(?<![\w.])(?P<dollar>\$\s?)?(?P<number>\d[\d,]*(?:\.\d+)?)"
    r"(?:(?P<short>k|mm|m|bn|b)\b|[\s-](?P<long>thousand|million|billion)\b)?"
    r"(?![A-Za-z\d])(?P<dollars>\s+dollars\b)?(?P<percent>\s?%|[\s-]per\s?cent\b)?",
    re.IGNORECASE,
)
_HEADING_RE = re.compile(r"^(?:=+\s*(?P<bars>.*?)\s*=+|#+\s+(?P<hashes>.+?))$")
_BULLET_RE = re.compile(r"^[-*\u2022]\s+")


def _squash(text: Any) -> str:
    return re.sub(r"\s+", " ", str(text or "")).strip()


@dataclass(frozen=True)
class Paths:
    """Every file the tool touches; tests point these at a temporary folder."""

    root: Path
    manifest: Path
    tracked_pool: Path
    studio_pool: Path
    ledger: Path
    primary_studio_pool: Path
    primary_ledger: Path

    @classmethod
    def for_repo(cls, root: Path, manifest: Path | None = None) -> Paths:
        primary = _primary_checkout_root(root)
        return cls(
            root=root,
            manifest=manifest or root / MANIFEST_REL,
            tracked_pool=root / TRACKED_POOL_REL,
            studio_pool=root / STUDIO_POOL_REL,
            ledger=root / LEDGER_REL,
            primary_studio_pool=primary / STUDIO_POOL_REL,
            primary_ledger=primary / LEDGER_REL,
        )


# --- Facts -------------------------------------------------------------------------------------------


def _month_name(value: str) -> str:
    match = re.fullmatch(r"(\d{4})-(\d{2})", value)
    return f"{_MONTHS[int(match.group(2)) - 1]} {match.group(1)}" if match else value


def _date_marks(value: Any) -> list[tuple[int, int]]:
    """The months a date range names, however it is written; the present is (9999, 0)."""
    text = " to ".join(str(v) for v in value.values()) if isinstance(value, Mapping) else str(value or "")
    marks: list[tuple[int, int]] = []
    for year, month, name, name_year, now in _DATE_RE.findall(text):
        if now:
            marks.append((9999, 0))
        elif year:
            marks.append((int(year), int(month)))
        elif name.title() in _MONTHS:
            marks.append((int(name_year), _MONTHS.index(name.title()) + 1))
    return marks


def _wordings(bullet: BaseResumeBullet) -> tuple[str, str]:
    """A bullet may be quoted with or without its leading "Label:"."""
    return _squash(bullet.text), _squash(bullet.statement)


def _evidence_row(job: BaseResumeJob, statement: str) -> dict[str, str]:
    dates = " to ".join(_month_name(d) for d in (job.start_date, job.end_date))
    return {"source": f"{job.employer}, {job.title}", "date": dates, "excerpt": statement}


class ResumeFacts:
    """Every usable bullet of the approved base resume, by the reference a message cites it with.

    The shared reader leaves out bullets that state a figure the user holds, so citing one is refused here too.
    """

    def __init__(self, repo_root: Path) -> None:
        self.by_reference: dict[str, tuple[BaseResumeJob, BaseResumeBullet]] = {
            bullet.source_reference: (job, bullet) for job in load_base_resume(repo_root).jobs for bullet in job.bullets
        }

    def problem(self, fact: Mapping[str, Any]) -> str:
        """Why a cited fact is not what the base resume says today ('' when it is)."""
        reference = str(fact.get("source_reference") or "")
        if reference not in self.by_reference:
            return f"source_reference {reference!r} is not a usable base resume bullet"
        job, bullet = self.by_reference[reference]
        if _squash(fact.get("statement")) not in _wordings(bullet):
            return f"{reference}: the statement differs from the base resume"
        for field in ("employer", "title"):
            if _squash(fact.get(field)) != getattr(job, field):
                return f"{reference}: {field} {fact.get(field)!r} is not {getattr(job, field)!r}"
        if _date_marks(fact.get("dates")) != _date_marks(job.dates):
            return f"{reference}: dates {fact.get('dates')!r} are not {job.dates!r}"
        return ""

    def row(self, fact: Mapping[str, Any]) -> dict[str, str]:
        job, _bullet = self.by_reference[str(fact["source_reference"])]
        return _evidence_row(job, _squash(fact["statement"]))

    def states(self, row: Mapping[str, str]) -> bool:
        return any(row == _evidence_row(job, text) for job, bullet in self.by_reference.values() for text in _wordings(bullet))


# --- Reading text ------------------------------------------------------------------------------------


def _stem(word: str) -> str:
    """A rough word root, so "processes" meets "process" and "agentic" meets "agents"."""
    word = word.lower()
    for ending in ("ings", "ing", "ions", "ion", "able", "ies", "ic", "ed", "es", "s", "e", "y"):
        if word.endswith(ending) and len(word) - len(ending) >= 3:
            word = word[: -len(ending)]
            break
    return word[:6]


def _number_from_words(match: re.Match[str]) -> str:
    """ "one hundred and five" as "105"; "ninety-nine point ninety-nine" and "... point nine nine" as "99.99"."""

    def _value(words: str | None) -> int:
        return _NUMBER_WORDS.get(words.lower().replace(" ", "-"), 0) if words else 0

    hundreds = match["hundreds"]
    whole = _value(match["small"]) + _value(match["rest"])
    if hundreds:
        whole += 100 * (1 if hundreds.lower() in ("a", "an") else _value(hundreds))
    if not (decimals := match["decimals"]):
        return str(whole)
    said = re.split(r"[- ]", decimals)
    one_by_one = len(said) > 1 and all(_value(word) < 10 for word in said)
    return f"{whole}." + ("".join(str(_value(word)) for word in said) if one_by_one else str(_value(decimals)))


def _rule_numbers(text: str) -> set[str]:
    return {f"rule {number}" for number in _RULE_NUMBER_RE.findall(text.translate(_DASHES))}


def _without_rule_numbers(text: str) -> str:
    """The 26 of "SR 26-2" counts nothing, so it must not meet another 26."""
    return _RULE_NUMBER_RE.sub("the rule", text.translate(_DASHES))


def _name_key(word: str) -> str:
    """A name as one whole word, an acronym in capitals: "GSIs" is "GSI", and "General" never meets "Generative"."""
    word = word[:-1] if re.fullmatch(r"[A-Z]{2,}s", word) else word
    return word.upper() if any(c.isupper() for c in word[1:]) else word.lower()


def _names_in(*texts: str) -> set[str]:
    """Words that name something: an acronym, or a word with a capital that no sentence start explains.

    A word also seen in lower case is not a name, and neither is a trade term such as M&A or a job title such as
    CEO. A word that opens a sentence is one only before another capital: "Investor Day", not "Revenue fell".
    """
    names: set[str] = set()
    plain = set(_COMMON_WORDS)
    for text in texts:
        for match in _WORD_RE.finditer(text):
            word, key = match.group(), _name_key(match.group())
            if word.islower():
                plain.add(word)
            elif key.isupper():
                names |= {key} if len(key) > 2 and "&" not in key and key not in _JOB_TITLES else set()
            elif len(word) > 3:
                before = text[: match.start()].rstrip(" \t\"'\u201c\u2018([*-\u2013\u2014")
                opens = not before or before[-1] in ".!?:;|\n"
                if not opens or re.match(r" [A-Z][a-z]", text[match.end() :]):
                    names.add(key)
    return {name for name in names if name.lower() not in plain}


def _names_used(text: str, names: set[str]) -> set[str]:
    """Which of ``names`` the text uses, "first notice of loss" for FNOL included."""
    words = _WORD_RE.findall(text)
    initials = "".join(w[0] for w in words).upper()
    spelled = {name for name in names if name.isupper() and len(name) > 3 and name in initials}
    return {_name_key(w) for w in words} & names | spelled


def _words(text: str) -> set[str]:
    """Roots of the words that carry meaning: four letters or more, or an acronym such as KYC."""
    found = re.findall(r"[A-Za-z][A-Za-z&]*[A-Za-z]", text)
    return {_stem(w) for w in found if w.lower() not in _COMMON_WORDS and (len(w) > 3 or (len(w) == 3 and w.isupper()))}


@dataclass(frozen=True)
class _Figure:
    text: str
    is_strong: bool  # clear on its own: money, a percentage, or three digits and more
    nouns: frozenset[str]  # what a plain small number counts
    is_year: bool = False

    @property
    def is_time_span(self) -> bool:
        return not self.is_strong and bool(self.nouns & _TIME_WORDS)


def _figures(text: str) -> dict[str, _Figure]:
    """Figures by value, however they are written: "$22 million" is "$22M", "fifty" is "50", "halved" is "50%"."""
    text = _without_rule_numbers(text)
    plain = _NUMBER_WORD_RE.sub(_number_from_words, text)
    plain = _HALVED_RE.sub("by 50%", plain)
    found: dict[str, _Figure] = {}
    for match in _FIGURE_RE.finditer(plain):
        magnitude = _MAGNITUDES.get((match["short"] or match["long"] or "").lower(), 1)
        value = Decimal(match["number"].replace(",", "")) * magnitude
        money, percent = bool(match["dollar"] or match["dollars"]), bool(match["percent"])
        if value < 3 and not money and not percent:
            continue
        after = re.split(r"[.;:?!](?:\s|$)", plain[match.end() : match.end() + 60])[0]
        counted = [w for w in re.findall(r"[A-Za-z]{3,}", after)[:4] if w.lower() not in {"and", "the", "for", "from", "with"}]
        nouns = frozenset(map(_stem, counted))
        if counted and _stem(counted[0]) in _TIME_WORDS:  # "3 days per week" counts days
            nouns = frozenset({_stem(counted[0])})
        is_year = not money and not percent and re.fullmatch(r"(?:19|20)\d\d", match["number"]) is not None
        strong = money or (percent and value not in (0, 100)) or (value >= 100 and not percent)
        key = f"{'$' if money else ''}{value.normalize():f}{'%' if percent else ''}"
        if earlier := found.get(key):
            nouns |= earlier.nouns
        shown = match.group(0).strip()
        found[key] = _Figure(shown if strong or not counted else f"{shown} {counted[0]}", strong, nouns, is_year)
    return found


def _same_figure(one: _Figure, other: _Figure | None) -> bool:
    """Two mentions of one value agree when the value is clear on its own or counts the same thing."""
    return other is not None and (one.is_strong or bool(one.nouns & other.nouns))


def _names_employer(text: str, employer: str) -> bool:
    """Whether ``text`` names this employer, in full or by the short name people use for it."""
    full = employer.partition(" / ")[0]
    first, *others = full.split()
    if "&" in others:  # Ernst & Young is EY
        initials = "".join(w[0] for w in full.split() if w != "&")
        pattern = rf"\b(?:{re.escape(full)}|{re.escape(full.replace('&', 'and'))}|{initials})\b"
    elif others:  # "Unify" is also a verb, so the short name counts only where a place of work would stand
        pattern = rf"\b{re.escape(full)}\b|\b(?:[Aa]t|[Mm]y|[Ff]rom|[Ww]ith|[Oo]ur) {re.escape(first)}\b"
    else:
        pattern = rf"\b{re.escape(full)}\b"
    return re.search(pattern, text) is not None


# --- Briefing ----------------------------------------------------------------------------------------


def _section_name(heading: str) -> str:
    """"BUSINESS CONTEXT (JD alignment hooks)" as "Business Context"."""
    name = re.sub(r"\s*\(.*?\)", "", heading).strip()
    return " ".join(w.capitalize() if len(w) > 3 else w for w in name.split()) if name.isupper() else name


def _section_lines(lines: Sequence[str]) -> list[str]:
    """One entry per bullet, or per sentence where the section is prose wrapped over several lines."""
    marked = any(_BULLET_RE.match(line) for line in lines)
    prose = not marked and any(line[0].islower() for line in lines)
    joined: list[str] = []
    for line in lines:
        if joined and not _BULLET_RE.match(line) and (prose or line[0].islower()):
            joined[-1] += f" {line}"
        else:
            joined.append(_BULLET_RE.sub("", line))
    return [part for text in joined for part in re.split(r"(?<=[.!?])\s+(?=[A-Z])", text)] if prose else joined


@dataclass(frozen=True)
class Briefing:
    """What a company briefing says, without its title, its job-number line and its section marks."""

    title: str
    facts: tuple[tuple[str, str], ...]  # (section name, line), lines about the open job included
    guidance: tuple[str, ...]  # how to pitch; the briefing itself says it is not proof

    @classmethod
    def read(cls, raw_lines: Sequence[str]) -> Briefing:
        parts = [_squash(part) for raw in raw_lines for part in str(raw or "").splitlines()]
        lines = [part for part in parts if re.search(r"\w", part)]
        sections: list[tuple[str, list[str]]] = [("", [])]
        for line in lines:
            if heading := _HEADING_RE.match(line):
                sections.append((heading["bars"] or heading["hashes"] or "", []))
            else:
                sections[-1][1].append(line)
        title, opening = "", sections[0][1]
        if len(sections) > 1 and opening:
            title = opening.pop(0)
            # The "| job number | salary | Reports to ... |" line keeps only who the role reports to.
            cells = [c.strip() for line in opening if line.startswith("|") for c in line.strip("|").split("|")]
            opening[:] = [line for line in opening if not line.startswith("|")]
            opening += [c for c in cells if c.lower().startswith("reports to")]
            sections[0] = ("Role", opening)
        facts: list[tuple[str, str]] = []
        guidance: list[str] = []
        for heading, body in sections:
            if re.search(r"\bdo not use\b", heading, re.IGNORECASE):
                continue
            if re.search(r"\bnot proof\b", heading, re.IGNORECASE):
                guidance += _section_lines(body)
            else:
                facts += [(_section_name(heading), line) for line in _section_lines(body)]
        return cls(title, tuple(dict.fromkeys(facts)), tuple(dict.fromkeys(guidance)))


def _briefing_text(raw_lines: Sequence[str]) -> list[str]:
    briefing = Briefing.read(raw_lines)
    return [briefing.title, *(line for _section, line in briefing.facts), *briefing.guidance]


# --- Messages ----------------------------------------------------------------------------------------


def _provenance_problem(message: Mapping[str, Any]) -> str:
    """Why a message is not proven to be model-written for this very card ('' when it is)."""
    provenance = message.get("drafting_provenance")
    if not isinstance(provenance, Mapping):
        return "no drafting provenance"
    if provenance.get("transport") != "claude_cli" or provenance.get("model_drafted") is not True:
        return "not drafted by the model through the Claude CLI"
    if not _squash(provenance.get("model_reported")):
        return "the CLI reported no model"
    if not re.fullmatch(r"[0-9a-f]{64}", str(provenance.get("prompt_hash") or "")):
        return "no prompt hash (64 hex characters)"
    if not _squash(provenance.get("session_id")):
        return "no session_id"
    for told, own in (("recipient_class", "recipient_type"), ("touch_number", "touch_number")):
        if provenance.get(told) != message.get(own):
            return f"written for {told} {provenance.get(told)!r}, but the message says {message.get(own)!r}"
    usage = provenance.get("usage")
    tokens = [v for k, v in usage.items() if k.endswith("_tokens")] if isinstance(usage, Mapping) else []
    if not sum(v for v in tokens if isinstance(v, (int, float)) and not isinstance(v, bool)) > 0:
        return "no token usage"
    return ""


def _sentences(message: Mapping[str, Any]) -> list[str]:
    parts = re.split(r"(?<=[.?!])\s+|\n+", f"{message.get('subject')}\n{message.get('body')}")
    return [part for part in parts if part.strip()]


def _phrases(text: str) -> dict[tuple[str, ...], str]:
    """Every run of ``MIN_PHRASE_WORDS`` meaningful words, by its word roots; small words between them are kept.

    Punctuation, a figure or a common word such as "work" ends a run, so a phrase is always one the text says.
    """
    found: dict[tuple[str, ...], str] = {}
    run: list[re.Match[str]] = []
    for match in re.finditer(r"[A-Za-z][A-Za-z&-]*|\d[\d,.]*|[^\w\s]", text):
        word = match.group()
        if word.lower() in _LINK_WORDS:
            continue
        if not _words(word):
            run = []
            continue
        run = [*run, match][-MIN_PHRASE_WORDS:]
        if len(run) == MIN_PHRASE_WORDS:
            found.setdefault(tuple(_stem(m.group()) for m in run), text[run[0].start() : run[-1].end()])
    return found


def _borrowed_phrases(message: Mapping[str, Any], resume: ResumeFacts) -> list[str]:
    """Phrases about the sender's work that an uncited bullet of a cited employer holds and no cited fact does."""
    references = [str(fact.get("source_reference")) for fact in message.get("cited_facts") or ()]
    cited = {ref: resume.by_reference[ref] for ref in references if ref in resume.by_reference}
    shown = {phrase for job, bullet in cited.values() for text in (bullet.text, job.title) for phrase in _phrases(text)}
    said: dict[tuple[str, ...], str] = {}
    for sentence in _sentences(message):
        if _SENDER_RE.search(sentence) or any(_names_employer(sentence, job.employer) for job, _bullet in cited.values()):
            said.update(_phrases(sentence))
    problems: list[str] = []
    for reference, (job, bullet) in resume.by_reference.items():
        same_job = [ref for ref, (cited_job, _bullet) in cited.items() if cited_job.employer == job.employer]
        if reference in cited or not same_job:
            continue
        held = _phrases(bullet.statement)
        if borrowed := [words for phrase, words in said.items() if phrase in held and phrase not in shown]:
            problems.append(
                f"says {', '.join(map(repr, borrowed))}, which is in {reference}, not in the cited {', '.join(same_job)}; "
                "pick another message"
            )
    return problems


def _unshown_claims(message: Mapping[str, Any], resume: ResumeFacts) -> list[str]:
    """Candidate claims the card could not support: resume figures and employers that nothing on it states."""
    text = f"{message.get('subject')}\n{message.get('body')}"
    cited = {str(f.get("source_reference")) for f in message.get("cited_facts") or ()}
    known = [resume.by_reference[ref] for ref in cited if ref in resume.by_reference]
    briefing = "\n".join(_briefing_text(message.get("briefing_lines") or ()))
    shown = _figures("\n".join([briefing, *(bullet.text for _job, bullet in known)]))
    figures = {key: figure for key, figure in _figures(text).items() if not _same_figure(figure, shown.get(key))}
    shown_employers = {job.employer for job, _bullet in known}
    problems = [
        f"names {employer}, but cites no fact from that job"
        for employer in dict.fromkeys(job.employer for job, _bullet in resume.by_reference.values())
        if employer not in shown_employers and _names_employer(text, employer) and not _names_employer(briefing, employer)
    ]
    for reference, (_job, bullet) in resume.by_reference.items():
        theirs = _figures(bullet.text)
        matched = [figure for key, figure in figures.items() if _same_figure(figure, theirs.get(key))]
        # "six months" alone may be a plan to write again; "six months to three weeks" is the resume's result.
        if len(matched) > 1 or any(not figure.is_time_span for figure in matched):
            problems.append(f"states {', '.join(repr(f.text) for f in matched)} from {reference}, which it does not cite")
    if not cited:
        claims = [figure.text for figure in figures.values() if not figure.is_time_span and not figure.is_year]
        if message.get("touch_number") != 3:
            problems.append("cites no fact; only a third note that makes no claim may do that")
        elif claims:
            problems.append(f"cites no fact, but states {claims}")
    return problems


def _message_problems(message: Mapping[str, Any], resume: ResumeFacts) -> list[str]:
    problems = [_provenance_problem(message)]
    for field in ("company", "role_sought", "recipient_title", "recipient_name"):
        if not _squash(message.get(field)):
            problems.append(f"{field} is missing")
    if len(_squash(message.get("recipient_name")).split()) > 1:
        problems.append("recipient_name must be a stand-in first name only")
    if message.get("recipient_type") not in RECIPIENT_SURFACES:
        problems.append(f"recipient_type {message.get('recipient_type')!r} is not one of {list(RECIPIENT_SURFACES)}")
    if message.get("channel") not in CHANNEL_NAMES:
        problems.append(f"channel {message.get('channel')!r} is not one of {list(CHANNEL_NAMES)}")
    if message.get("touch_number") not in TOUCH_NAMES:
        problems.append(f"touch_number {message.get('touch_number')!r} is not one of {list(TOUCH_NAMES)}")
    if message.get("channel") == "follow_up" and message.get("touch_number") == 1:
        problems.append("a follow_up message cannot be the first touch")
    if not isinstance(message.get("body"), str) or not message["body"].strip():
        problems.append("body is empty")
    if not isinstance(message.get("subject"), str):
        problems.append("subject must be text (empty for a connection note)")
    if not Briefing.read(message.get("briefing_lines") or ()).facts:
        problems.append("no briefing lines")
    problems += [resume.problem(fact) for fact in message.get("cited_facts") or ()]
    problems += _unshown_claims(message, resume)
    problems += _borrowed_phrases(message, resume)
    return [p for p in problems if p]


def load_messages(manifest: Path, resume: ResumeFacts) -> list[dict[str, Any]]:
    """The manifest's messages, or an error listing every reason they cannot become cards."""
    messages = _read_json(manifest).get("messages") or []
    ids = [_squash(m.get("message_id")) for m in messages]
    problems = [f"message_id {i!r} is missing or used twice" for i, n in Counter(ids).items() if n > 1 or not i]
    for message_id, message in zip(ids, messages):
        problems += [f"{message_id}: {p}" for p in _message_problems(message, resume)]
    drafts: dict[str, list[str]] = {}
    for message_id, message in zip(ids, messages):
        receipt = message.get("drafting_provenance")
        if session := _squash(receipt.get("session_id")) if isinstance(receipt, Mapping) else "":
            drafts.setdefault(session, []).append(message_id)
    problems += [
        f"{', '.join(users)}: share session_id {session!r}; each message needs its own receipt"
        for session, users in drafts.items()
        if len(users) > 1
    ]
    counts = Counter(m.get("recipient_type") for m in messages)
    for kind in RECIPIENT_SURFACES:
        if counts[kind] != MESSAGES_PER_TYPE:
            problems.append(f"{kind}: {counts[kind]} messages, expected exactly {MESSAGES_PER_TYPE}")
    if problems:
        raise ValueError("Cannot build cards from this manifest:\n- " + "\n- ".join(problems))
    return messages


def _channel_name(message: Mapping[str, Any]) -> str:
    return ("follow-up " if message["touch_number"] > 1 else "") + CHANNEL_NAMES[message["channel"]]


def card_prompt(message: Mapping[str, Any]) -> str:
    """One neutral line: who receives it, their title, the company, the channel, the touch.

    Whether the role is named depends on the recipient type alone, so the line never hints at what the note did.
    """
    company, title, role = (_squash(message[k]) for k in ("company", "recipient_title", "role_sought"))
    where = "" if company.lower() in title.lower() else f" at {company}"
    about = f" about the {role} role" if message["recipient_type"] in ROLE_MATTERS_TO else ""
    return (
        f"Evaluate this {_channel_name(message)} to {_squash(message['recipient_name'])}, {title}{where}, "
        f"{TOUCH_NAMES[message['touch_number']]}{about}, against the evidence shown."
    )


def _is_about_them(sentence: str, company: str) -> bool:
    """False for a sentence in which the sender speaks of themselves and names neither the reader nor the company."""
    theirs = rf"\b(?:you|your|{re.escape(_squash(company).split()[0])})\b"
    return bool(re.search(theirs, sentence, re.IGNORECASE)) or not _SENDER_RE.search(sentence)


def _is_about_the_job(section: str, line: str, message: Mapping[str, Any]) -> bool:
    """Whether a briefing line speaks of the open job. Who the job reports to is plain background only for the
    readers whose card names the job anyway."""
    if section == "Role":
        return message["recipient_type"] not in ROLE_MATTERS_TO
    if _squash(message["role_sought"]).lower() in line.lower():
        return True
    return re.match(r"JD\b", section) is not None or _JOB_AD_RE.search(line) is not None


def _linked_lines(message: Mapping[str, Any], briefing: Briefing) -> list[str]:
    """The briefing lines this message most clearly draws on, best first; none when nothing clearly matches.

    A figure, a rule number or a name in common outranks any number of ordinary words, and each counts for more
    the fewer briefing lines use it. The company's name, the role, the briefing's title and whatever a cited fact
    says prove nothing. After each pick, what that line explains is set aside, so the next line has to explain
    something else. A sentence about the sender's own work counts only for the figures and names in it. A reader
    who is not told of the job is never shown a line about it here.
    """
    names_the_job = message["recipient_type"] in ROLE_MATTERS_TO
    lines = [
        line
        for section, line in briefing.facts
        if names_the_job or not _is_about_the_job(section, line, message)
    ]
    sentences = _sentences(message)
    cited = " ".join(str(f["statement"]) for f in message.get("cited_facts") or ())
    known = " ".join([cited, *(str(message[k]) for k in ("company", "recipient_name", "recipient_title"))])
    if names_the_job:
        known += f" {message['role_sought']} {briefing.title}"
    fact_figures = _figures(cited)
    names = _names_in("\n".join(lines), "\n".join(sentences)) - {_name_key(w) for w in _WORD_RE.findall(known)}

    def _read(text: str) -> tuple[set[str], set[str], dict[str, _Figure]]:
        used, figures = _names_used(text, names), _figures(text)
        years = {key for key, figure in figures.items() if figure.is_year}  # a year alone points to nothing
        # "partner-led" says more than its two halves, one of which may only repeat the role.
        compounds = {w.lower() for w in re.findall(r"\b[A-Za-z]{3,}-[A-Za-z]{3,}\b", text)}
        loose = _words(text) - {_stem(name) for name in used} | years | compounds
        return loose, used | _rule_numbers(text), {k: f for k, f in figures.items() if k not in years}

    told = [_read(line) for line in lines]
    skip = _read(known)[0]
    asked = [
        (
            words - skip if _is_about_them(sentence, message["company"]) else set(),
            marks,
            {k: f for k, f in figures.items() if k not in fact_figures},
        )
        for sentence in sentences
        for words, marks, figures in [_read(sentence)]
    ]
    uses = Counter(mark for words, marks, figures in told for mark in (*words, *marks, *figures))

    def _weight(marks: set[str]) -> float:
        # fsum does not depend on set order, so a rebuild picks the same lines every time.
        return math.fsum(math.log(1 + len(lines) / uses[m]) / math.log(1 + len(lines)) for m in marks)

    def _match(n: int, explained: set[str]) -> tuple[tuple[bool, float], set[str]]:
        """How well line ``n`` explains the message (named things first), and which marks it explains."""
        told_words, told_marks, told_figures = told[n]
        anchors: set[str] = set()
        shared: list[set[str]] = []
        for words, marks, figures in asked:
            anchors |= marks & told_marks | {k for k, f in figures.items() if _same_figure(f, told_figures.get(k))}
            shared.append(words & told_words - explained)
        anchors -= explained
        # Ordinary words link a line only when one of them is rare here or a compound. One word alone may be a
        # chance meeting: it has to be a word the briefing returns to, and never adds a line to one already found.
        rare = max(2, len(lines) // 10)
        clear = any(
            any(uses[w] <= rare or "-" in w for w in found)
            and (len(found) > 1 or (not explained and uses[min(found)] > 1))
            for found in shared
            if found
        )
        if not anchors and not clear:
            return (False, 0.0), set()
        per_sentence = [_weight(found) for found in shared]
        best = max(per_sentence)
        total = 3 * _weight(anchors) + best + 0.3 * (math.fsum(per_sentence) - best)
        return (bool(anchors), total), anchors.union(*shared)

    picked: list[int] = []
    loose = 0
    explained: set[str] = set()
    while asked and len(picked) < MAX_LINKED_LINES:
        scores = {n: _match(n, explained) for n in range(len(lines)) if n not in picked}
        best = max(scores, key=lambda n: scores[n][0], default=None)
        if best is None:
            break
        (is_anchored, total), marks = scores[best]
        if not total or (not is_anchored and loose >= MAX_LOOSE_LINES):
            break
        picked.append(best)
        loose += not is_anchored
        explained |= marks
    return [lines[n] for n in picked]


def _joined(lines: Sequence[str]) -> str:
    return " ".join(line if line.endswith((".", "!", "?")) else f"{line}." for line in lines)


def card_evidence(message: Mapping[str, Any], resume: ResumeFacts) -> list[dict[str, str]]:
    """Cited facts, then the briefing lines the message draws on, then the rest by briefing section.

    The studio opens with ``VISIBLE_ROWS`` rows, so the lines that answer "is this made up?" come right after
    the facts, and share the last visible row when there are more lines than rows. The later rows keep the person
    level with the judge, which reads the whole briefing. Lines about the open job come last, labeled as such.
    """
    rows: list[dict[str, str]] = []
    for fact in message.get("cited_facts") or ():
        if (row := resume.row(fact)) not in rows:
            rows.append(row)
    briefing = Briefing.read(message["briefing_lines"])
    label = f"Company background: {_squash(message['company'])}"
    about_job = {line for section, line in briefing.facts if _is_about_the_job(section, line, message)}
    linked = _linked_lines(message, briefing)
    room = max(1, VISIBLE_ROWS - len(rows))
    plain = [line for line in linked if line not in about_job]
    from_ad = [line for line in linked if line in about_job]
    if from_ad and len(linked) > room:
        room = max(1, room - 1)
    if len(plain) > room:
        plain[room - 1 :] = [_joined(plain[room - 1 :])]
    rows += [{"source": label, "date": "", "excerpt": line} for line in plain]
    if from_ad:
        rows.append({"source": f"{label} ({JOB_AD_LABEL})", "date": "", "excerpt": _joined(from_ad)})
    sections: dict[str, list[str]] = {}
    for section, line in briefing.facts:
        if line not in linked and line not in about_job:
            sections.setdefault(section or "rest of the briefing", []).append(line)
    if briefing.guidance:
        sections["pitch guidance, not facts"] = list(briefing.guidance)
    if rest := [line for _section, line in briefing.facts if line in about_job and line not in linked]:
        sections[JOB_AD_LABEL] = rest
    rows += [{"source": f"{label} ({section})", "date": "", "excerpt": _joined(lines)} for section, lines in sections.items()]
    return rows


# --- Pool --------------------------------------------------------------------------------------------


def _company_groups(messages: Sequence[Mapping[str, Any]]) -> dict[str, str]:
    """Company name to one key per company, so "Truist" and "Truist Financial" are never held apart."""
    keys = {str(m["company"]): " ".join(re.findall(r"[a-z0-9]+", str(m["company"]).lower())) for m in messages}
    by_length = sorted(set(keys.values()), key=lambda k: (len(k), k))
    return {name: next(k for k in by_length if f"{key} ".startswith(f"{k} ")) for name, key in keys.items()}


def split_companies(messages: Sequence[Mapping[str, Any]], *, seed: int) -> dict[str, str]:
    """Company name to partition: whole companies, with each recipient type as evenly split as they allow."""
    groups = _company_groups(messages)
    companies = sorted(set(groups.values()))
    if len(companies) < 2:
        raise ValueError("Messages from at least two companies are needed to hold a company out")
    rng = random.Random(seed)
    rng.shuffle(companies)
    per_type = {c: Counter(m["recipient_type"] for m in messages if groups[str(m["company"])] == c) for c in companies}

    def _imbalance(mask: int) -> tuple[int, int]:
        dev = sum((per_type[c] for i, c in enumerate(companies) if mask >> i & 1), Counter())
        uneven = sum(abs(2 * dev[kind] - MESSAGES_PER_TYPE) for kind in RECIPIENT_SURFACES)
        return uneven, abs(2 * sum(dev.values()) - len(messages))

    full = 2 ** len(companies) - 1
    masks = range(1, full) if len(companies) <= 12 else [rng.randrange(1, full) for _ in range(4000)]
    best = min(masks, key=_imbalance)
    dev = {c for i, c in enumerate(companies) if best >> i & 1}
    return {name: PARTITIONS[0] if key in dev else PARTITIONS[1] for name, key in groups.items()}


def _card(message: Mapping[str, Any], resume: ResumeFacts, partition: str) -> dict[str, Any]:
    subject, body = message["subject"], message["body"]
    text = f"Subject: {subject}\n\n{body}" if subject.strip() else body
    evidence = card_evidence(message, resume)
    surface = RECIPIENT_SURFACES[message["recipient_type"]]
    slug = "_".join(re.findall(r"[a-z0-9]+", str(message["company"]).lower()))
    sha = _sha256_text(text)
    return {
        "judge_surface": surface,
        "partition": partition,
        "topic_family": f"outreach_{slug}_{surface.partition(':')[2]}_{sha[:8]}",
        "prompt_text": card_prompt(message),
        "target_job_card": {
            "target_company": _squash(message["company"]),
            "target_role": _squash(message["role_sought"]),
            "target_mandate": f"{_channel_name(message)}, {TOUCH_NAMES[message['touch_number']]}",
            "section_label": "Outreach Message",
        },
        "core_answer_text": text,
        "lineage_footer_text": "",
        "source_evidence_excerpts": evidence,
        "evidence_context_sha256": _canonical_sha256(evidence),
        "artifact_sha256": sha,
        "blinded_text": text,
        "core_answer_sha256": sha,
    }


def _refuse_duplicates(messages: Sequence[Mapping[str, Any]], cards: Sequence[Mapping[str, Any]]) -> None:
    """The shared duplicate check. These prompts share one sentence pattern by design, so for this pool two
    prompts collide only when they are the same; message bodies keep the shared overlap limit."""
    from apps_eval.graders.judge.blind_pool_deduplicator import deduplicate_blind_candidates

    kept, stats = deduplicate_blind_candidates(cards, max_prompt_jaccard=1.0, max_body_jaccard=MAX_BODY_OVERLAP)
    kept_shas = {c["artifact_sha256"] for c in kept}
    dropped = [str(m["message_id"]) for m, c in zip(messages, cards) if c["artifact_sha256"] not in kept_shas]
    if len(kept) != len(cards):
        reasons = {k: v for k, v in stats.items() if k.startswith("dropped_") and v}
        raise ValueError(f"Messages too close to an earlier one: {dropped or 'exact copies'} {reasons}")


def build_pool_document(messages: Sequence[Mapping[str, Any]], resume: ResumeFacts, *, manifest_sha256: str) -> dict[str, Any]:
    placed = split_companies(messages, seed=PRESENTATION_SEED)
    cards = [_card(m, resume, placed[str(m["company"])]) for m in messages]
    _refuse_duplicates(messages, cards)
    rng = random.Random(PRESENTATION_SEED)
    by_type = {
        kind: rng.sample([c for c in cards if c["judge_surface"] == surface], MESSAGES_PER_TYPE)
        for kind, surface in RECIPIENT_SURFACES.items()
    }
    ordered = [c for rows in by_type.values() for c in rows[:FIRST_BATCHES_PER_TYPE]]
    ordered += [rows[FIRST_BATCHES_PER_TYPE] for rows in by_type.values()]
    items = [{"case_id": f"{CASE_PREFIX}{n:02d}", **card} for n, card in enumerate(ordered, start=1)]
    case_ids = {it["artifact_sha256"]: it["case_id"] for it in items}
    for kind, count in REPEATS_PER_TYPE.items():
        for card in rng.sample(by_type[kind][:FIRST_BATCHES_PER_TYPE], count):
            repeat = {"canonical_case_id": case_ids[card["artifact_sha256"]], "is_repeat_anchor": True}
            items.append({"case_id": f"{CASE_PREFIX}{len(items) + 1:02d}", **card, **repeat})
    return {
        "schema_version": SCHEMA_VERSION_POOL,
        "external_rubric_id": EXTERNAL_RUBRIC_ID,
        "external_rubric_sha256": EXTERNAL_RUBRIC_SHA256,
        "surface_rubric_id": SURFACE_RUBRIC_ID,
        "judge_surface": "outreach_engine",
        "presentation_seed": PRESENTATION_SEED,
        "source_manifest_sha256": manifest_sha256,
        "partition": "mixed_dev_and_final_holdout",
        "canonical_count": len(cards),
        "dev_count": sum(1 for c in cards if c["partition"] == PARTITIONS[0]),
        "final_holdout_count": sum(1 for c in cards if c["partition"] == PARTITIONS[1]),
        "repeat_anchor_count": len(items) - len(cards),
        "sample_count": len(items),
        "canonical_target_cases": SAMPLE_COUNT,
        "items": items,
    }


def surface_rubric_sha256(repo_root: Path) -> str:
    return str(_read_json(repo_root / SURFACE_RUBRICS_REL)["surfaces"][SURFACE_RUBRIC_ID]["rubric_sha256"])


def _empty_ledger(repo_root: Path) -> dict[str, Any]:
    body: dict[str, Any] = {
        "schema_version": SCHEMA_VERSION_LEDGER,
        "external_rubric_id": EXTERNAL_RUBRIC_ID,
        "external_rubric_sha256": EXTERNAL_RUBRIC_SHA256,
        "surface_rubric_id": SURFACE_RUBRIC_ID,
        "surface_rubric_sha256": surface_rubric_sha256(repo_root),
        "record_count": 0,
        "records": [],
        "quarantined_count": 0,
        "quarantined_records": [],
    }
    return {**body, "store_digest": _canonical_sha256(body)}


def _is_labeled(ledger: Path) -> bool:
    saved = _read_json(ledger) if ledger.is_file() else {}
    return bool(saved.get("records") or saved.get("quarantined_records"))


def build(paths: Paths) -> dict[str, Any]:
    """Write both pool copies and an empty label file. Refuses once any card has been labeled.

    The studio saves labels in the primary checkout, so a build in a worktree checks that label file too.
    """
    resume = ResumeFacts(paths.root)
    messages = load_messages(paths.manifest, resume)
    pool = build_pool_document(messages, resume, manifest_sha256=_sha256_file(paths.manifest))
    errors = check_pool(pool, resume)
    if errors:
        raise ValueError("The built cards fail their own checks:\n- " + "\n- ".join(errors))
    with exclusive_sentinel_lock(default_mutex_path(paths.ledger.resolve())):
        for ledger in (paths.ledger, paths.primary_ledger):
            if _is_labeled(ledger):
                raise ValueError(f"{ledger} already holds labels; rebuilding would leave them pointing at other cards")
        for path in (paths.tracked_pool, paths.studio_pool):
            path.parent.mkdir(parents=True, exist_ok=True)
        atomic_write_json(paths.tracked_pool, pool, indent=2, sort_keys=False)
        atomic_copy_file(paths.tracked_pool, paths.studio_pool)
        atomic_write_json(paths.ledger, _empty_ledger(paths.root), indent=2, sort_keys=False)
    return {k: pool[k] for k in ("sample_count", "canonical_count", "dev_count", "final_holdout_count", "repeat_anchor_count")}


# --- Checks ------------------------------------------------------------------------------------------


def _expected_surfaces() -> list[str]:
    surfaces = list(RECIPIENT_SURFACES.values())
    first = [s for s in surfaces for _ in range(FIRST_BATCHES_PER_TYPE)]
    return first + surfaces + [RECIPIENT_SURFACES[kind] for kind, n in REPEATS_PER_TYPE.items() for _ in range(n)]


def _check_repeats(items: Sequence[Mapping[str, Any]]) -> list[str]:
    errors: list[str] = []
    position = {str(it.get("case_id")): n for n, it in enumerate(items)}
    own = {"case_id", *REPEAT_ANCHOR_META_KEYS}
    for n, item in enumerate(items):
        if bool(item.get("is_repeat_anchor")) != (n >= CANONICAL_COUNT):
            errors.append(f"{item.get('case_id')}: repeats must fill the last {SAMPLE_COUNT - CANONICAL_COUNT} cards only")
        if not item.get("is_repeat_anchor"):
            continue
        original = position.get(str(item.get("canonical_case_id")), n)
        if n - original < STUDIO_BATCH_SIZE:
            errors.append(f"{item.get('case_id')}: its original is not at least {STUDIO_BATCH_SIZE} cards earlier")
        elif {k: v for k, v in item.items() if k not in own} != {k: v for k, v in items[original].items() if k not in own}:
            errors.append(f"{item.get('case_id')}: differs from its original {item.get('canonical_case_id')}")
    return errors


def _check_card(item: Mapping[str, Any]) -> list[str]:
    from apps_eval.graders.judge import blind_pool_deduplicator, gold_corpus
    from apps_eval.graders.judge.external_rubric_store import VALID_JUDGE_SURFACES

    errors: list[str] = []
    text, evidence = item.get("core_answer_text"), item.get("source_evidence_excerpts") or []
    sha = _sha256_text(str(text))
    if any(item.get(k) != sha for k in ("artifact_sha256", "core_answer_sha256")) or item.get("blinded_text") != text:
        errors.append("the message does not match its hash")
    if item.get("evidence_context_sha256") != _canonical_sha256(evidence):
        errors.append("the evidence does not match its hash")
    if item.get("judge_surface") not in VALID_JUDGE_SURFACES:
        errors.append(f"labels for {item.get('judge_surface')!r} could not be loaded")
    ok, reasons = blind_pool_deduplicator.validate_query_input_quality(str(item.get("prompt_text") or ""), evidence)
    if not ok:
        errors.append(f"prompt: {reasons}")
    forbidden = BASE_FORBIDDEN_BLIND_KEYS | gold_corpus.FORBIDDEN_BLIND_KEYS
    allowed = REPEAT_ANCHOR_META_KEYS if item.get("is_repeat_anchor") else frozenset()
    if leaked := _collect_forbidden_keys(item, forbidden=frozenset(forbidden | REPEAT_ANCHOR_META_KEYS) - allowed):
        errors.append(f"says something the labeler must not see: {leaked}")
    return [f"{item.get('case_id')}: {e}" for e in errors]


def check_pool(pool: Mapping[str, Any], resume: ResumeFacts | None) -> list[str]:
    """Counts, order, hashes, hold-out, prompts and (with ``resume``) facts of one pool document."""
    from apps_eval.graders.judge.studio_pool_partitioner import validate_unhinted_blind_prompts

    items = pool.get("items") or []
    if len(items) != SAMPLE_COUNT:
        return [f"{len(items)} cards, expected {SAMPLE_COUNT}"]
    errors: list[str] = []
    if pool.get("surface_rubric_id") != SURFACE_RUBRIC_ID or pool.get("external_rubric_sha256") != EXTERNAL_RUBRIC_SHA256:
        errors.append("the pool names another question set")
    if [it.get("case_id") for it in items] != [f"{CASE_PREFIX}{n:02d}" for n in range(1, SAMPLE_COUNT + 1)]:
        errors.append("case ids are not numbered in file order")
    if [it.get("judge_surface") for it in items] != _expected_surfaces():
        errors.append("cards are not grouped by recipient in the agreed order")
    originals = items[:CANONICAL_COUNT]
    if len({it.get("artifact_sha256") for it in originals}) != CANONICAL_COUNT:
        errors.append(f"expected {CANONICAL_COUNT} different messages")
    counts = Counter(str(it.get("partition")) for it in originals)
    told = {PARTITIONS[0]: pool.get("dev_count"), PARTITIONS[1]: pool.get("final_holdout_count")}
    if set(counts) != set(PARTITIONS) or dict(counts) != told:
        errors.append(f"partitions hold {dict(counts)}, the pool says {told}")
    cards = [{"company": it["target_job_card"]["target_company"], "partition": it["partition"]} for it in items]
    groups = _company_groups(cards)
    halves: dict[str, set[str]] = {}
    for card in cards:
        halves.setdefault(groups[card["company"]], set()).add(card["partition"])
    errors += [f"{company}: sits in more than one partition" for company, parts in halves.items() if len(parts) > 1]
    errors += _check_repeats(items)
    errors += validate_unhinted_blind_prompts(items)
    for item in items:
        errors += _check_card(item)
        rows = item.get("source_evidence_excerpts") or []
        facts = [r for r in rows if not str(r["source"]).startswith("Company background: ")]
        if rows[: len(facts)] != facts:
            errors.append(f"{item['case_id']}: facts must come before company background")
        if resume is not None:
            errors += [f"{item['case_id']}: not in today's base resume: {r['excerpt'][:80]!r}" for r in facts if not resume.states(r)]
    return errors


def check_in_studio(pool_path: Path, ledger: Path, rubric_sha256: str) -> list[str]:
    """Render every batch with the studio's own code, without saving anything."""
    from apps_eval.graders.judge._core_governance_bridge import get_studio_session_contract

    try:
        studio = get_studio_session_contract()
    except FileNotFoundError as exc:
        return [f"studio code not found, batches not rendered: {exc}"]
    items, errors, asked = _read_json(pool_path)["items"], [], set()
    for start in range(0, len(items), STUDIO_BATCH_SIZE):
        state = studio.build_judge_v3_6check_ui_state(
            pool_path, ledger, batch_index=start // STUDIO_BATCH_SIZE + 1, repo_label="Agents · Outreach", project_id=PROJECT_ID
        )
        asked.add((state["surface_rubric_id"], state["surface_rubric_sha256"]))
        batch = items[start : start + STUDIO_BATCH_SIZE]
        shown = [
            (c["case_id"], c["raw_judge_surface"], c["prompt_text"], c["output_text"], len(c["source_evidence_excerpts"]))
            for c in state["cases"]
        ]
        expected = [
            (i["case_id"], i["judge_surface"], i["prompt_text"], i["core_answer_text"], len(i["source_evidence_excerpts"]))
            for i in batch
        ]
        if shown != expected:
            errors.append(f"studio batch {state['batch_index']} does not show the pool's cards as written")
    if asked != {(SURFACE_RUBRIC_ID, rubric_sha256)}:
        errors.append(
            f"the studio asks question set {sorted(asked)}, this repo's is {(SURFACE_RUBRIC_ID, rubric_sha256)}: "
            f"copy {SURFACE_RUBRICS_REL} to core-governance's config folder and update its hash lock"
        )
    return errors


def _content_errors(paths: Paths, ledger: Path) -> list[str]:
    """Everything wrong with the tracked pool, apart from where its copies are."""
    from apps_eval.graders.judge.external_rubric_store import (
        DEFAULT_EXTERNAL_RUBRIC_V2_REL_PATH,
        ExternalRubricHumanStore,
    )

    if not paths.tracked_pool.is_file():
        return [f"missing pool: {paths.tracked_pool}"]
    pool, labeled = _read_json(paths.tracked_pool), _is_labeled(ledger)
    # A labeled card keeps the evidence its label answered for, so later resume edits do not fail it.
    errors = check_pool(pool, None if labeled else ResumeFacts(paths.root))
    if not labeled and paths.manifest.is_file() and pool.get("source_manifest_sha256") != _sha256_file(paths.manifest):
        errors.append(f"{paths.manifest.name} changed after the cards were built; run --build")
    rubric_sha = surface_rubric_sha256(paths.root)
    if ledger.is_file():
        if _read_json(ledger).get("surface_rubric_sha256") != rubric_sha:
            errors.append(f"{ledger.name} was made for another version of the questions")
        try:
            ExternalRubricHumanStore(ledger, paths.root / DEFAULT_EXTERNAL_RUBRIC_V2_REL_PATH).load_records()
        except ValueError as exc:
            errors.append(f"{ledger.name} cannot be loaded: {exc}")
    return errors or check_in_studio(paths.tracked_pool, ledger, rubric_sha)


def verify(paths: Paths) -> list[str]:
    errors = _content_errors(paths, paths.ledger)
    if not paths.studio_pool.is_file():
        errors.append(f"missing the copy the studio opens: {paths.studio_pool} (run --install)")
    elif paths.tracked_pool.is_file() and paths.studio_pool.read_bytes() != paths.tracked_pool.read_bytes():
        errors.append(f"{paths.studio_pool} differs from the tracked pool (run --install)")
    return errors


def install(paths: Paths) -> str:
    """Copy the tracked pool to the git-ignored path the studio opens in the primary checkout."""
    if errors := _content_errors(paths, paths.primary_ledger):
        raise ValueError("Not installed, the tracked pool fails its checks:\n- " + "\n- ".join(errors))
    target = paths.primary_studio_pool
    with exclusive_sentinel_lock(default_mutex_path(paths.primary_ledger.resolve())):
        if target.is_file() and target.read_bytes() == paths.tracked_pool.read_bytes():
            return f"already installed: {target}"
        if _is_labeled(paths.primary_ledger):
            raise ValueError(f"{paths.primary_ledger} holds labels for the cards at {target}; they were not replaced")
        target.parent.mkdir(parents=True, exist_ok=True)
        atomic_copy_file(paths.tracked_pool, target)
    return f"installed: {target}"


# --- Comparison --------------------------------------------------------------------------------------


def _is_yes(answer: Any) -> bool:
    value = answer.get("verdict") if isinstance(answer, Mapping) else answer
    if isinstance(value, bool):
        return value
    if str(value).strip().upper() in {"YES", "NO"}:
        return str(value).strip().upper() == "YES"
    raise ValueError(f"a judge answer must be YES or NO, got {value!r}")


def _load_verdicts(path: Path, human_ids: Mapping[str, str]) -> dict[str, dict[str, bool]]:
    """Judge answers by message hash, keyed by the human check each one matches."""
    found: dict[str, dict[str, bool]] = {}
    for row in _read_json(path)["verdicts"]:
        sha, checks = str(row["artifact_sha256"]), row.get("checks") or {}
        if not checks:  # the judge was blocked, so there is nothing to compare
            continue
        if set(checks) != set(human_ids):
            raise ValueError(f"verdict for {sha[:12]} answers {sorted(checks)}, expected {sorted(human_ids)}")
        answers = {human_ids[judge_id]: _is_yes(answer) for judge_id, answer in checks.items()}
        if found.setdefault(sha, answers) != answers:
            raise ValueError(f"two different verdicts for message {sha[:12]}; keep one (a repeat card is the same message)")
    return found


def compare(paths: Paths, verdicts_path: Path, *, labels: Path | None = None, partition: str | None = None) -> dict[str, Any]:
    """Agreement between the saved human labels and live judge verdicts, per check and per recipient type.

    ``too_easy`` counts cards the judge passed and the person did not; ``too_strict`` the reverse. Repeats
    are left out of the agreement and used only to show how often the person gave the same answers twice.
    """
    from apps_eval.graders.judge.external_rubric_store import (
        DEFAULT_EXTERNAL_RUBRIC_V2_REL_PATH,
        ExternalRubricHumanStore,
        load_surface_scoring,
    )

    rubric = _read_json(paths.root / SURFACE_RUBRICS_REL)["surfaces"][SURFACE_RUBRIC_ID]
    verdicts = _load_verdicts(verdicts_path, {judge: human for human, judge in rubric["judge_check_ids"].items()})
    store = ExternalRubricHumanStore(labels or paths.primary_ledger, paths.root / DEFAULT_EXTERNAL_RUBRIC_V2_REL_PATH)
    records = store.load_records(partition=partition, include_repeat_anchors=True)
    if any(r.surface_rubric_sha256 != rubric["rubric_sha256"] for r in records):
        raise ValueError("some labels answered another version of the questions")
    originals = [r for r in records if not r.is_repeat_anchor]
    pairs = [(r, verdicts[r.artifact_sha256]) for r in originals if r.artifact_sha256 in verdicts]
    if len(pairs) < MIN_LABELS_TO_COMPARE:
        raise ValueError(
            f"{len(originals)} labeled messages, {len(pairs)} with a judge verdict; "
            f"at least {MIN_LABELS_TO_COMPARE} are needed to compare"
        )
    scoring = load_surface_scoring()[SURFACE_RUBRIC_ID]

    def _judge_passes(answers: Mapping[str, bool]) -> bool:
        score = sum(w for check, w in scoring.weights.items() if answers[check])
        return all(answers[c] for c in scoring.critical) and score >= scoring.pass_threshold - 1e-9

    types = {surface: surface.partition(":")[2] for surface in RECIPIENT_SURFACES.values()}
    table: dict[str, dict[str, dict[str, int]]] = {}
    for record, answers in pairs:
        both = {check: (record.atomic_checks[check], answers[check]) for check in scoring.weights}
        both["overall"] = (record.human_verdict == "PASS", _judge_passes(answers))
        for check, (human, judge) in both.items():
            for column in ("all", types[record.judge_surface]):
                cell = table.setdefault(check, {}).setdefault(column, dict.fromkeys(("n", "agree", "too_easy", "too_strict"), 0))
                cell["n"] += 1
                cell["agree" if human == judge else "too_easy" if judge else "too_strict"] += 1
    first = {r.case_id: r for r in originals}
    twice = [(first[r.canonical_case_id], r) for r in records if r.is_repeat_anchor and r.canonical_case_id in first]
    return {
        "labeled": len(originals),
        "compared": len(pairs),
        "names": {**{c["id"]: c["label"] for c in rubric["checks"]}, "overall": "Overall pass or fail"},
        "agreement": table,
        "repeats_scored": len(twice),
        "repeats_same_answers": sum(a.atomic_checks == b.atomic_checks for a, b in twice),
    }


def format_comparison(report: Mapping[str, Any]) -> str:
    columns = ["all", *(s.partition(":")[2] for s in RECIPIENT_SURFACES.values())]
    heads = [c.replace("_", " ") for c in columns]
    lines = [f"Judge and human agree (cards agreed / cards compared), {report['compared']} messages", ""]
    lines.append(f"{'':<36}" + "".join(f"{h:>18}" for h in heads) + f"{'judge too easy':>18}{'too strict':>12}")
    for check, cells in report["agreement"].items():
        counts = [f"{cells[c]['agree']}/{cells[c]['n']}" if c in cells else "-" for c in columns]
        misses = f"{cells['all']['too_easy']:>18}{cells['all']['too_strict']:>12}"
        lines.append(f"{report['names'][check]:<36}" + "".join(f"{c:>18}" for c in counts) + misses)
    lines += ["", f"Repeats given the same six answers both times: {report['repeats_same_answers']}/{report['repeats_scored']}"]
    return "\n".join(lines)


# --- Read-through ------------------------------------------------------------------------------------


def format_cards(pool: Mapping[str, Any]) -> str:
    """Every card in file order as plain text, with the evidence rows the studio shows before a click."""
    blocks: list[str] = []
    for item in pool.get("items") or ():
        recipient = str(item["judge_surface"]).partition(":")[2].replace("_", " ")
        subject, body = "", str(item["core_answer_text"])
        if body.startswith("Subject: "):
            subject, _, body = body.removeprefix("Subject: ").partition("\n")
        rows = item.get("source_evidence_excerpts") or []
        lines = [
            f"===== {item['case_id']} =====",
            f"Recipient: {recipient}",
            f"Prompt: {item['prompt_text']}",
            f"Subject: {subject.strip() or '(none)'}",
            "",
            body.strip(),
            "",
            f"Evidence, first {min(VISIBLE_ROWS, len(rows))} of {len(rows)} rows:",
        ]
        for n, row in enumerate(rows[:VISIBLE_ROWS], start=1):
            dates = f" ({row['date']})" if row.get("date") else ""
            lines.append(f"  {n}. {row['source']}{dates}: {row['excerpt']}")
        blocks.append("\n".join(lines))
    return "\n\n".join(blocks)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Build, check, install and compare the outreach calibration cards.")
    action = parser.add_mutually_exclusive_group(required=True)
    action.add_argument("--build", action="store_true", help="Write both pool copies from the message manifest.")
    action.add_argument("--verify", action="store_true", help="Check the pool and render every batch; writes nothing.")
    action.add_argument("--install", action="store_true", help="Copy the tracked pool to where the studio opens it.")
    action.add_argument("--compare", type=Path, metavar="VERDICTS", help="Compare saved labels with judge verdicts.")
    action.add_argument("--inspect", action="store_true", help="Print every card of the tracked pool; writes nothing.")
    parser.add_argument("--manifest", type=Path, help=f"Message manifest (default {MANIFEST_REL}).")
    parser.add_argument("--labels", type=Path, help="Label file for --compare (default: the primary checkout's).")
    parser.add_argument("--partition", choices=PARTITIONS, help="Limit --compare to one half of the companies.")
    args = parser.parse_args(argv)
    paths = Paths.for_repo(Path(__file__).resolve().parents[1], args.manifest)
    try:
        if args.compare:
            print(format_comparison(compare(paths, args.compare, labels=args.labels, partition=args.partition)))
            return 0
        if args.inspect:
            print(format_cards(_read_json(paths.tracked_pool)))
            return 0
        if args.install:
            print(install(paths))
            return 0
        if args.build:
            print(json.dumps(build(paths)))
        errors = verify(paths)
    except (OSError, ValueError, KeyError, BaseResumeError) as exc:
        print(f"{type(exc).__name__}: {exc}", file=sys.stderr)
        return 1
    for error in errors:
        print(f"VERIFY_FAIL: {error}", file=sys.stderr)
    if not errors:
        print("Outreach calibration cards verified.")
    return 1 if errors else 0


if __name__ == "__main__":
    raise SystemExit(main())
