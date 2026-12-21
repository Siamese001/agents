"""The writer's plan for a targeting brief, and the brief the program prints from it.

The writer answers with numbers and a few words: which facts go in which section and in what order,
advice topics tied to facts, plain meanings for terms, and the metadata line. The program checks the
answer and prints it: each fact in its source's own words with the marker of its page, then the source
list. An answer that cannot be printed is refused with every problem named; no text is changed here.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Iterable, Mapping, Sequence

from jsonschema import Draft202012Validator  # type: ignore

from apps_research.engines.company_brief.brief_facts import BriefFact, FactSheet
from apps_research.engines.company_brief.brief_wording import (
    JD_REPETITION_PROBLEM,
    acronyms_to_explain,
    advice_topic_problems,
    contains_term,
    gloss_problems,
    metadata_problems,
    states_a_plan,
    unexplained_acronyms,
)
from apps_research.types.apps_rg_targeting_brief_contract import (
    BRIEFING_PROFILES,
    AppsRgTargetingBrief,
    normalize_targeting_brief_text,
    seal_targeting_brief,
)

# Plan key -> the header the brief prints. The headers are the ones the brief contract requires.
FACT_SECTIONS: dict[str, str] = {
    "beyond_the_job_description": "Beyond the Job Description",
    "company_dna": "Company DNA & Operating Model",
    "strategy_and_pressure": "Company Strategy & Operating Pressure",
    "leadership": "Leadership & Stakeholder Map",
    "technology": "AI, Data, Platform, Architecture Signals",
    "partnerships": "Partnership / Ecosystem Motion",
    "recent_events": "Recent Events & Urgency",
}
ASK_ABOUT = "ask about"
MENTION = "mention"
MAX_ADVICE_ITEMS = 8
MAX_FACTS_PER_ADVICE_ITEM = 3
NO_FACT_LINE = "No fact from the sources is listed in this section."
_NOT_PROOF_LINE = (
    "The job description and this briefing are targeting inputs only. Candidate claims must come from the "
    "candidate's own verified work history."
)
_BUDGET_STRATEGY = "drop_last_fact_of_longest_section"


def _object(**properties: Any) -> dict[str, Any]:
    return {"type": "object", "additionalProperties": False, "required": list(properties), "properties": properties}


def _list_of(items: dict[str, Any]) -> dict[str, Any]:
    return {"type": "array", "items": items}


_TEXT = {"type": "string"}
_FACT_IDS = _list_of({"type": "integer"})
BRIEF_PLAN_SCHEMA: dict[str, Any] = _object(
    company_identified={"type": "boolean"},
    metadata=_object(role_title=_TEXT, compensation=_TEXT, reports_to=_TEXT),
    sections=_object(**{key: _FACT_IDS for key in FACT_SECTIONS}),
    resume_emphasis=_list_of(_object(topic=_TEXT, fact_ids=_FACT_IDS)),
    outreach_angles=_list_of(
        _object(action={"type": "string", "enum": [ASK_ABOUT, MENTION]}, topic=_TEXT, fact_ids=_FACT_IDS)
    ),
    glosses=_list_of(_object(term=_TEXT, meaning=_TEXT)),
)


@dataclass(frozen=True)
class BriefInputs:
    """What one brief is written from; the same for the first draft and for its repair.

    ``topic`` is the name the judge payload carries, which counts toward the judge's word limit.
    """

    topic: str
    company_name: str
    job_title: str
    jd_text: str
    research_notes: str
    sheet: FactSheet


@dataclass(frozen=True)
class BriefItem:
    """One printed line of the brief, and what in the plan it comes from."""

    place: str
    text: str


@dataclass(frozen=True)
class ComposedBrief:
    """The printed brief, or the reasons there is none (``problems``)."""

    text: str = ""
    items: tuple[BriefItem, ...] = ()
    facts_shown: tuple[dict[str, Any], ...] = ()
    problems: tuple[str, ...] = ()
    budget_repair: dict[str, Any] = field(default_factory=dict)
    sealed: AppsRgTargetingBrief | None = None


@dataclass(frozen=True)
class _Advice:
    list_name: str
    number: int
    lead: str
    topic: str
    fact_ids: tuple[int, ...]


def numbered_facts(sheet: FactSheet) -> str:
    """The facts as the writer sees them: number, words, publisher, and what to watch for in each."""
    blocks: list[str] = []
    family = None
    for fact in sheet.facts:
        if fact.family != family:
            family = fact.family
            blocks.append(f"\nTopic searched: {family}")
        notes = [f"from {fact.publisher}"]
        if states_a_plan(fact.text):
            notes.append("states a target or plan, not something done")
        acronyms = acronyms_to_explain(fact.text)
        if acronyms:
            notes.append(f"explain if shown: {', '.join(acronyms)}")
        blocks.append(f"[{fact.fact_id}] {fact.statement}\n    ({'; '.join(notes)})")
    return "\n".join(blocks).strip()


def _unique(values: Iterable[int]) -> list[int]:
    return list(dict.fromkeys(values))


def _advice_items(answer: Mapping[str, Any]) -> list[_Advice]:
    emphasis = [
        _Advice("resume_emphasis", number, "Stress", item["topic"].strip(), tuple(_unique(item["fact_ids"])))
        for number, item in enumerate(answer["resume_emphasis"], 1)
    ]
    outreach = [
        _Advice(
            "outreach_angles",
            number,
            item["action"].capitalize(),
            item["topic"].strip(),
            tuple(_unique(item["fact_ids"])),
        )
        for number, item in enumerate(answer["outreach_angles"], 1)
    ]
    return emphasis + outreach


def _section_facts(answer: Mapping[str, Any]) -> dict[str, list[int]]:
    """Fact numbers per section; a fact listed twice is printed where it is listed first."""
    seen: set[int] = set()
    placed: dict[str, list[int]] = {}
    for key in FACT_SECTIONS:
        placed[key] = [number for number in _unique(answer["sections"][key]) if number not in seen]
        seen.update(placed[key])
    return placed


def _shape_problems(answer: Any) -> list[str]:
    errors = sorted(Draft202012Validator(BRIEF_PLAN_SCHEMA).iter_errors(answer), key=lambda error: list(error.path))
    return [
        f"the JSON has the wrong shape at {'/'.join(str(part) for part in error.path) or 'the top level'}: "
        f"{error.message[:200]}"
        for error in errors
    ]


def _reference_problems(answer: Mapping[str, Any], sheet: FactSheet) -> list[str]:
    problems: list[str] = []
    lists = {f"sections.{key}": numbers for key, numbers in answer["sections"].items()}
    advice = _advice_items(answer)
    lists.update({f"{item.list_name} item {item.number}": list(item.fact_ids) for item in advice})
    for place, numbers in lists.items():
        unknown = [str(number) for number in numbers if number not in sheet.by_id]
        if unknown:
            problems.append(f"{place}: there is no fact {', '.join(unknown)}")
    for item in advice:
        if not item.fact_ids:
            problems.append(f"{item.list_name} item {item.number}: it is tied to no fact")
        elif len(item.fact_ids) > MAX_FACTS_PER_ADVICE_ITEM:
            problems.append(
                f"{item.list_name} item {item.number}: it is tied to {len(item.fact_ids)} facts, and at most "
                f"{MAX_FACTS_PER_ADVICE_ITEM} are allowed"
            )
    for name in ("resume_emphasis", "outreach_angles"):
        if not 1 <= len(answer[name]) <= MAX_ADVICE_ITEMS:
            problems.append(f"{name}: it has {len(answer[name])} items; give 1 to {MAX_ADVICE_ITEMS}")
    if not any(answer["sections"].values()):
        problems.append("sections: no fact is shown in any section")
    return problems


def _wording_problems(answer: Mapping[str, Any], inputs: BriefInputs) -> list[str]:
    problems = [
        f"metadata: {problem}"
        for problem in metadata_problems(
            **answer["metadata"], jd_text=inputs.jd_text, job_title=inputs.job_title
        )
    ]
    by_id = inputs.sheet.by_id
    advice = _advice_items(answer)
    for item in advice:
        facts = {number: by_id[number].text for number in item.fact_ids}
        problems += [
            f'{item.list_name} item {item.number}, topic "{item.topic}": {problem}'
            for problem in advice_topic_problems(
                item.topic, facts, jd_text=inputs.jd_text, company_name=inputs.company_name
            )
        ]
    # A publisher's name ("Headline in WXYZ") says what it is; only the facts' own words need meanings.
    printed = _printed_texts(_section_facts(answer), advice, by_id)
    texts = [*printed, *(item.topic for item in advice)]
    glosses = [gloss for gloss in answer["glosses"] if any(contains_term(text, gloss["term"]) for text in printed)]
    for gloss in glosses:
        problems += [
            f'glosses, term "{gloss["term"]}": {problem}'
            for problem in gloss_problems(
                gloss["term"],
                gloss["meaning"],
                source_text=inputs.research_notes,
                jd_text=inputs.jd_text,
                company_name=inputs.company_name,
            )
        ]
    problems += [
        f'glosses: "{acronym}" is printed and never explained; give its plain meaning, or show no fact that uses it'
        for acronym in unexplained_acronyms(texts, terms=[gloss["term"] for gloss in glosses])
    ]
    return problems


def _printed_texts(
    sections: Mapping[str, Sequence[int]], advice: Sequence[_Advice], by_id: Mapping[int, BriefFact]
) -> list[str]:
    numbers = [number for listed in sections.values() for number in listed]
    numbers += [number for item in advice for number in item.fact_ids]
    return [by_id[number].text for number in _unique(numbers)]


class _Printer:
    """Prints one plan; markers are numbered, and meanings given, in the order a reader meets them."""

    def __init__(self, answer: Mapping[str, Any], inputs: BriefInputs) -> None:
        self._inputs = inputs
        self._markers: dict[str, int] = {}
        self._first_fact: dict[str, BriefFact] = {}
        self._pending = [(gloss["term"].strip(), gloss["meaning"].strip().rstrip(".")) for gloss in answer["glosses"]]
        self.items: list[BriefItem] = []
        self.shown: dict[int, dict[str, Any]] = {}

    def fact(self, number: int) -> tuple[str, str]:
        """(the fact with its marker, the meanings of the terms it is the first to use)."""
        fact = self._inputs.sheet.by_id[number]
        marker = self._markers.setdefault(fact.url, len(self._markers) + 1)
        self._first_fact.setdefault(fact.url, fact)
        self.shown.setdefault(number, {**fact.as_dict(), "marker": marker})
        used = [gloss for gloss in self._pending if contains_term(fact.text, gloss[0])]
        self._pending = [gloss for gloss in self._pending if gloss not in used]
        for term, meaning in used:
            self.items.append(BriefItem(f'the meaning given for "{term}"', f"{term}: {meaning}"))
        meanings = "; ".join(f"{term}: {meaning}" for term, meaning in used)
        return f"{fact.statement} [{marker}]", f" ({meanings})" if meanings else ""

    def fact_line(self, number: int, *, section: str) -> str:
        statement, meanings = self.fact(number)
        self.items.append(BriefItem(f'fact {number} in section "{section}"', statement))
        return f"- {statement}{meanings}"

    def advice_line(self, item: _Advice) -> str:
        printed = [self.fact(number) for number in item.fact_ids]
        # The colon lets the topic start with a capital or a small letter, as the writer gave it.
        statements = " ".join(statement for statement, _ in printed)
        line = f"{item.lead}: {item.topic.rstrip('.')}. The sources say: {statements}"
        facts = ", ".join(f"fact {number}" for number in item.fact_ids)
        self.items.append(
            BriefItem(f'{item.list_name} item {item.number} (topic "{item.topic}", {facts})', line)
        )
        return f"- {line}{''.join(meanings for _, meanings in printed)}"

    def program_line(self, text: str) -> str:
        self.items.append(BriefItem("text printed by the program in every brief", text))
        return text

    def source_lines(self) -> list[str]:
        lines = []
        for url, marker in self._markers.items():
            fact = self._first_fact[url]
            lines.append(f"- [{marker}] {fact.publisher}, {fact.published or 'undated'}. {url}")
        return lines


def _print_brief(
    answer: Mapping[str, Any], sections: Mapping[str, Sequence[int]], advice: Sequence[_Advice], inputs: BriefInputs
) -> tuple[str, _Printer]:
    printer = _Printer(answer, inputs)
    metadata = {key: value.strip() for key, value in answer["metadata"].items()}
    role = metadata["role_title"] or inputs.job_title or "target role"
    pay = metadata["compensation"] or "Compensation not stated"
    reports_to = f"Reports to {metadata['reports_to']}" if metadata["reports_to"] else "Reporting line not stated"
    metadata_line = f"| {role} | {pay} | {reports_to} |"
    printer.items.append(BriefItem("the metadata line", metadata_line))
    lines = [f"# {inputs.company_name} - {role} briefing packet", metadata_line]
    for key, header in FACT_SECTIONS.items():
        lines += ["", f"## {header}"]
        lines += [printer.fact_line(number, section=key) for number in sections[key]] or [
            printer.program_line(NO_FACT_LINE)
        ]
    for name, header in (("resume_emphasis", "Resume Emphasis Themes"), ("outreach_angles", "Outreach Angles")):
        lines += ["", f"## {header} (targeting only, not proof)"]
        lines += [printer.advice_line(item) for item in advice if item.list_name == name]
    lines += ["", "## Do Not Use As Proof", printer.program_line(_NOT_PROOF_LINE)]
    lines += ["", "## Sources", *printer.source_lines()]
    return normalize_targeting_brief_text("\n".join(lines), jd_text=inputs.jd_text, profile="apps_rg"), printer


def _over_length(text: str, topic: str) -> str:
    """How the printed brief exceeds a length limit of the contract or of the judge's preflight, or ""."""
    from apps_research.engines.judges.v3_brief_judge import RESEARCH_BRIEF_MAX_WORDS  # noqa: PLC0415

    profile = BRIEFING_PROFILES["apps_rg"]
    words = len(f"{topic} {text}".split())
    bullets = sum(line.startswith("- ") for line in text.split("\n## Sources", 1)[0].splitlines())
    if len(text) > profile.max_total_chars:
        return f"{len(text)} of at most {profile.max_total_chars} characters"
    if words > RESEARCH_BRIEF_MAX_WORDS:
        return f"{words} of at most {RESEARCH_BRIEF_MAX_WORDS} words"
    return f"{bullets} of at most {profile.max_bullets} bullets" if bullets > profile.max_bullets else ""


def _gate_problems(text: str, inputs: BriefInputs) -> tuple[list[str], AppsRgTargetingBrief]:
    """Every check the finished brief meets before a judge model reads it."""
    from apps_research.engines.judges.v3_brief_judge import run_research_brief_preflight  # noqa: PLC0415
    from apps_research.integrations.apps_rg_handoff import (  # noqa: PLC0415
        targeting_brief_adversarial_directive_reason,
    )

    sealed = seal_targeting_brief(
        text,
        company_name=inputs.company_name,
        jd_text=inputs.jd_text,
        profile="apps_rg",
        research_notes=inputs.research_notes,
        require_sources=True,
    )
    problems = [f"the printed brief breaks its contract: {violation}" for violation in sealed.violations]
    preflight = run_research_brief_preflight({"company_name": inputs.topic, "targeting_brief_text": text})
    if not preflight.passed:
        failed = ", ".join(preflight.failed_gates)
        words = preflight.gate_details.get("buzzwords") or ""
        problems.append(f"the printed brief fails the style check: {failed} {words}".strip())
    directive = targeting_brief_adversarial_directive_reason(text)
    if directive:
        problems.append(f"the printed brief reads as an instruction to a reviewer: {directive}")
    return problems, sealed


def compose_brief(answer: Any, inputs: BriefInputs) -> ComposedBrief:
    """Check the writer's answer and print the brief from it, or say what is wrong with the answer."""
    problems = _shape_problems(answer)
    if problems:
        return ComposedBrief(problems=tuple(problems))
    if not answer["company_identified"]:
        return ComposedBrief(
            problems=(
                "company_identified is false, and the research notes passed the check that they cover the company",
            )
        )
    problems = _reference_problems(answer, inputs.sheet)
    if problems:
        return ComposedBrief(problems=tuple(problems))
    problems = _wording_problems(answer, inputs)
    sections = _section_facts(answer)
    advice = _advice_items(answer)
    text, printer = _print_brief(answer, sections, advice, inputs)
    full_length = len(text)
    dropped: list[int] = []
    over = _over_length(text, inputs.topic)
    while over:
        longest = max(sections, key=lambda key: len(sections[key]))
        if len(sections[longest]) < 2:
            problems.append(f"the printed brief is too long ({over}); tie fewer facts to the advice items")
            break
        dropped.append(sections[longest].pop())
        text, printer = _print_brief(answer, sections, advice, inputs)
        over = _over_length(text, inputs.topic)
    gate_problems, sealed = _gate_problems(text, inputs) if not over else ([], None)
    if any(JD_REPETITION_PROBLEM in problem for problem in problems):
        # The wording checks have named the exact words; the contract names the same lines again.
        gate_problems = [problem for problem in gate_problems if "jd_restatement" not in problem]
    problems += gate_problems
    return ComposedBrief(
        text=text,
        items=tuple(printer.items),
        facts_shown=tuple(printer.shown.values()),
        problems=tuple(problems),
        budget_repair={
            "applied": bool(dropped),
            "strategy": _BUDGET_STRATEGY,
            "before_char_count": full_length,
            "after_char_count": len(text),
            "dropped_fact_ids": dropped,
        },
        sealed=sealed,
    )


def _collapsed(text: str) -> str:
    return re.sub(r"\s+", " ", str(text or "")).strip().removeprefix("- ").casefold()


def locate_passage(passage: str, items: Sequence[BriefItem]) -> list[BriefItem]:
    """The printed lines a judge's quote stands in, or that stand in the quote.

    A quote that skips words, or runs from one line into the next, is traced to the line that holds the
    most of its words, when that is more than half of them.
    """
    quote = _collapsed(passage).rstrip(".")
    if not quote:
        return []
    exact = [item for item in items if quote in _collapsed(item.text) or _collapsed(item.text) in quote]
    if exact or not items:
        return exact
    words = set(re.findall(r"\w+", quote))
    shared, closest = max(
        ((len(words & set(re.findall(r"\w+", _collapsed(item.text)))), item) for item in items),
        key=lambda scored: scored[0],
    )
    return [closest] if shared * 2 > len(words) else []


__all__ = [
    "ASK_ABOUT",
    "BRIEF_PLAN_SCHEMA",
    "BriefInputs",
    "BriefItem",
    "ComposedBrief",
    "FACT_SECTIONS",
    "MAX_ADVICE_ITEMS",
    "MAX_FACTS_PER_ADVICE_ITEM",
    "MENTION",
    "NO_FACT_LINE",
    "compose_brief",
    "locate_passage",
    "numbered_facts",
]
