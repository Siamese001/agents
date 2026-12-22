"""Result binding: a bullet's figure keeps the work its own source statement credits it to.

Run 46's InsurTech bullet read "re-hosted legacy relational databases to AWS, establishing early
carrier traction that converted 5 of 8 ... (62%)": both facts are verified, in two different source
statements, and both judges failed the causal link no statement states. A prompt rule alone did not
stop it, so the link is checked here, by structure rather than a phrase list:

1. Every source statement the section's judges read carries an id (``fact_id#n``, see
   ``judge_evidence_statements.statement_ids``). A bullet may declare, in ``result_statement_id``,
   the one statement its figure comes from; otherwise the statement is the one that states every
   figure of the bullet.
2. A declared statement that does not state the bullet's figure is a violation.
3. When an explicit causal link ("establishing", "enabling", "which", ...) joins a clause to the
   figure's clause, that clause is the claimed cause. It is a violation when the figure's statement
   supports under ``CAUSE_MIN_OWN_SUPPORT`` of the cause clause's content words while another
   statement supports at least ``CAUSE_MIN_OTHER_SUPPORT`` of them: the cause comes from elsewhere.
   Any statement that states the figure and supports the cause passes (benefit of the doubt).

A bullet with no figure, or whose figure no statement states (other gates own that), is not judged.
"""
from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from apps_rg.runtime.contracts.prompt_validator_vocab_ssot import (
    RESULT_BINDING_CAUSAL_LINKS as CAUSAL_LINKS,
    RESULT_BINDING_IRREGULAR_PAST_VERBS,
    bullet_proof_figures,
)
from apps_rg.runtime.contracts.stopword_vocab_ssot import ENGLISH_STOPWORDS
from apps_rg.runtime.judges.judge_evidence_statements import EvidenceStatement, statement_ids

RESULT_BINDING_GATE_SUFFIX = "result_bound_to_its_statement"
RESULT_STATEMENT_KEY = "result_statement_id"
CAUSE_MIN_OWN_SUPPORT = 0.25
CAUSE_MIN_OTHER_SUPPORT = 0.5
_YEAR_RE = re.compile(r"(?:19|20)\d\d")
_WORD_RE = re.compile(r"[a-z][a-z0-9]+")
_LINK_RE = re.compile(r"(?:,\s*|\s)(" + "|".join(re.escape(w) for w in CAUSAL_LINKS) + r")\b", re.I)


@dataclass(frozen=True)
class ResultBindingViolation:
    bullet_id: str
    reason: str
    figure_statement_id: str
    cause_clause: str = ""
    cause_statement_id: str = ""

    def to_dict(self) -> dict[str, str]:
        return dict(self.__dict__)


_NUMBER_RE = re.compile(r"\$?\d[\d,]*(?:\.\d+)?\+?(?:\s?(?:%|[MBK]\b|x\b))?", re.I)


def _figures(text: str) -> list[str]:
    """The bullet's figures: the overlap engine's normalized figures plus every bare number (so a
    count such as "5 of 8" is a figure too), years excluded."""
    bare = [m.group(0).lower().replace(" ", "").rstrip(",.") for m in _NUMBER_RE.finditer(str(text or ""))]
    found = [f for f in [*bullet_proof_figures(text), *bare] if not _YEAR_RE.fullmatch(f.strip("$+"))]
    return list(dict.fromkeys(found))


def _content(text: str) -> set[str]:
    words = _WORD_RE.findall(str(text or "").lower().replace("-", " "))
    return {w[:5] for w in words if w not in ENGLISH_STOPWORDS and len(w) > 2}


def _opens_with_verb(segment: str) -> bool:
    first = (segment.split() or [""])[0].lower().strip("(\"'")
    return first.endswith("ed") or first in RESULT_BINDING_IRREGULAR_PAST_VERBS


def _support(clause: set[str], statement: EvidenceStatement) -> float:
    return len(clause & _content(statement.text)) / len(clause) if clause else 1.0


def _first_figure_at(text: str) -> int:
    """Where the bullet's first figure starts (its first digit that is not a year), or -1."""
    for match in re.finditer(r"\$?\d[\d,.]*", text):
        if not _YEAR_RE.fullmatch(match.group(0).strip("$,.")):
            return match.start()
    return -1


def _cause_clauses(text: str) -> list[str]:
    """Each clause an explicit causal link joins toward the bullet's first figure, nearest first."""
    at = _first_figure_at(text)
    if at < 0:
        return []
    clauses = []
    for link in reversed([m for m in _LINK_RE.finditer(text) if m.start() < at]):
        # The cause is the action before the link: its last clause that opens with a verb, with the
        # list items after it ("data models, BI views, and access controls" is one action).
        head = _LINK_RE.split(text[: link.start()])[-1]  # only the clause after the previous link
        segments = [seg.strip() for seg in re.split(r"[,;:]\s+|\s+and\s+", head) if seg.strip()]
        kept: list[str] = []
        for seg in reversed(segments):
            kept.insert(0, seg)
            if _opens_with_verb(seg):
                break
        if kept:
            clauses.append(", ".join(kept))
    return clauses


def result_binding_violations(
    bullets: Sequence[Mapping[str, Any]], statements: tuple[EvidenceStatement, ...]
) -> list[ResultBindingViolation]:
    """The bullets whose figure is tied to work its own statement does not credit it to."""
    by_id = statement_ids(statements)
    ids = {id(st): sid for sid, st in by_id.items()}
    found: list[ResultBindingViolation] = []
    for index, bullet in enumerate(bullets, start=1):
        text = str(bullet.get("bullet_text") or bullet.get("text") or "")
        bullet_id = str(bullet.get("bullet_id") or f"B{index}")
        figures = _figures(text)
        if not figures:
            continue
        declared = str(bullet.get(RESULT_STATEMENT_KEY) or "").strip()
        if declared:
            own = by_id.get(declared)
            if own is None or not set(figures) <= set(_figures(own.text)):
                found.append(ResultBindingViolation(bullet_id, "the declared result statement does not state the bullet's figure", declared))
                continue
            stating = [own]
        else:
            stating = [st for st in statements if set(figures) <= set(_figures(st.text))]
            if not stating:
                continue
        # Walk the causal chain from the figure back: each link's cause clause must be supported by a
        # statement that supports the clause it causes (for the nearest link, a statement stating the
        # figure). "A, which secured B driving $10M" holds when one statement ties A to B; "re-hosted A,
        # which converted B (62%)" fails when no statement ties re-hosting to the conversion.
        effect_statements = list(stating)
        for clause in _cause_clauses(text):
            words = _content(clause)
            if not words:
                continue
            # A cause that lists several pieces of work ("pre-sales engineering, executive workshops")
            # holds when one listed piece is what the effect's statement credits.
            items = [_content(item) for item in re.split(r",\s+|\s+and\s+", clause)]
            if any(
                _support(item, st) >= CAUSE_MIN_OWN_SUPPORT
                for item in [words, *[i for i in items if i]]
                for st in effect_statements
            ):
                # The next link's cause must come from a statement that states this clause, so a
                # statement joins the chain only when it supports at least half the clause's words.
                effect_statements = [st for st in statements if _support(words, st) >= CAUSE_MIN_OTHER_SUPPORT]
                continue
            other = max((st for st in statements if st not in effect_statements), key=lambda st: _support(words, st), default=None)
            if other is not None and _support(words, other) >= CAUSE_MIN_OTHER_SUPPORT:
                found.append(
                    ResultBindingViolation(
                        bullet_id,
                        "a causal link ties the figure to work another statement states",
                        ids[id(stating[0])],
                        clause,
                        ids[id(other)],
                    )
                )
            break
    return found


def result_binding_failure_reason(violations: Sequence[ResultBindingViolation]) -> str:
    if not violations:
        return ""
    parts = [
        f"{v.bullet_id}: {v.reason} (figure from {v.figure_statement_id}"
        + (f"; cause '{v.cause_clause}' is stated by {v.cause_statement_id}" if v.cause_clause else "")
        + ")"
        for v in violations
    ]
    return (
        "a figure must stay with the work its own statement credits it to; give work from another statement "
        "as a separate fact joined with 'and', never as the cause: " + "; ".join(parts)
    )


def result_binding_gate_row(
    section_id: str, bullets: Sequence[Mapping[str, Any]], allowed_fact_packet: Any
) -> dict[str, Any]:
    """The X2 gate row for ``bullets`` against the statements the section's judges read."""
    from apps_rg.runtime.judges.grade_only_judge_packet import attach_episode_evidence
    from apps_rg.runtime.judges.judge_evidence_statements import judge_evidence_statements

    statements = judge_evidence_statements(attach_episode_evidence(allowed_fact_packet))
    violations = result_binding_violations([b for b in bullets if isinstance(b, Mapping)], statements)
    return {
        "gate_id": f"x2_{section_id}_{RESULT_BINDING_GATE_SUFFIX}",
        "pass": not violations,
        "observed_value": [v.to_dict() for v in violations],
        "threshold": {"cause_min_own_support": CAUSE_MIN_OWN_SUPPORT, "cause_min_other_support": CAUSE_MIN_OTHER_SUPPORT},
        "failure_reason": result_binding_failure_reason(violations) or None,
    }


__all__ = [
    "result_binding_gate_row",
    "CAUSAL_LINKS",
    "RESULT_BINDING_GATE_SUFFIX",
    "RESULT_STATEMENT_KEY",
    "ResultBindingViolation",
    "result_binding_failure_reason",
    "result_binding_violations",
]
