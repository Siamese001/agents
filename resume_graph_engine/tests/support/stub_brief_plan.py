"""A stand-in for the targeting-brief writer: it answers the real prompt with a plan built from its numbered facts."""

from __future__ import annotations

import json
import re
from typing import Any

_FACT_RE = re.compile(r"(?m)^\[(\d+)\] (.+)\n    \((.+)\)$")
_SECTIONS = (
    "beyond_the_job_description",
    "company_dna",
    "strategy_and_pressure",
    "leadership",
    "technology",
    "partnerships",
    "recent_events",
)


def stub_brief_plan(prompt: str, **changes: Any) -> str:
    """Show the first facts, one per section; the advice topics are the last two words of a fact."""
    listed = prompt.split("<<<FACTS_START>>>", 1)[1].split("<<<FACTS_END>>>", 1)[0]
    facts = [(int(number), text, notes) for number, text, notes in _FACT_RE.findall(listed)][: len(_SECTIONS)]
    sections: dict[str, list[int]] = {key: [] for key in _SECTIONS}
    for key, (number, _text, _notes) in zip(_SECTIONS, facts, strict=False):
        sections[key].append(number)
    number, text, _notes = facts[0]
    advice = {"topic": " ".join(re.findall(r"\w+", text)[-2:]), "fact_ids": [number]}
    acronyms = {
        acronym
        for _number, _text, notes in facts
        for listed_terms in re.findall(r"explain if shown: ([^;]+)", notes)
        for acronym in listed_terms.split(", ")
    }
    answer: dict[str, Any] = {
        "company_identified": True,
        "metadata": {"role_title": "", "compensation": "", "reports_to": ""},
        "sections": sections,
        "resume_emphasis": [advice],
        "outreach_angles": [{"action": "ask about", **advice}],
        "glosses": [{"term": acronym, "meaning": "a short form people in this trade use"} for acronym in sorted(acronyms)],
    }
    return json.dumps({**answer, **changes})
