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
4. A result one statement credits to several pieces of work together stays credited to them together.
   "Councils, checkpoints, and document review that cut findings 35%" gives the 35% to the review
   alone; it is a violation when every statement of the figure credits a list and none credits that
   one item. A bullet that names two or more of the listed works passes. The executive summary does
   not: its judges read "that" as binding the nearest noun, so it must say "together cutting".

The executive summary is read the same way, one sentence at a time (``summary_result_binding_gate_row``).

A role narrative states no figure, so the figure checks above say nothing about it, yet it ties work
together the same way: run 47's InsurTech narrative read "meeting core carrier recovery targets with
standardized incident runbooks" where its source says "met targets AND standardized runbooks".
``narrative_work_binding_violations`` checks that tie by the same structure. When a link word says one
piece of work produced another, one clause of one statement must support both sides. It is a violation
when each side is stated by its own clause and no clause states them together. A clause that itself says
how a result came about supports all its work together, and a side no statement states is the judges' to
grade (benefit of the doubt).

A bullet with no figure, or whose figure no statement states (other gates own that), is not judged.
"""
from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from apps_rg.runtime.contracts.prompt_validator_vocab_ssot import (
    NARRATIVE_WORK_BINDING_GATE_ID,
    NARRATIVE_WORK_BINDING_RULE,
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


_RELATIVE_LINK_RE = re.compile(r"\b(?:that|which)\b", re.I)


def _relative_credit(text: str, figure: str) -> list[str] | None:
    """The listed work a relative clause ("A, B, and C that cut X 35%") credits ``figure`` to, in
    order; None when no relative clause of its sentence leads to the figure."""
    for sentence in re.split(r"(?<=[.;!?])\s+", text):
        at = next((m.start() for m in _NUMBER_RE.finditer(sentence) if figure in _figures(m.group(0))), -1)
        links = [m for m in _RELATIVE_LINK_RE.finditer(sentence) if m.start() < at]
        if not links:
            continue
        head = _LINK_RE.split(sentence[: links[-1].start()])[-1]
        return [seg.strip() for seg in re.split(r",\s+(?:and\s+)?|\s+and\s+", head) if _content(seg)]
    return None


def _covers(segment: str, item: str) -> bool:
    words = _content(segment)
    return len(words & _content(item)) / len(words) >= CAUSE_MIN_OWN_SUPPORT


def _narrowed_shared_result(
    text: str, figures: Sequence[str], statements: tuple[EvidenceStatement, ...], *, nearest_noun: bool
) -> tuple[str, EvidenceStatement] | None:
    """(the one piece of work the text credits, the statement) when the text gives a figure to one item
    of a list and every statement of that figure credits it to the whole list. With ``nearest_noun``
    "A, B, and C that cut X" credits C alone, as the summary's judges read it; else it credits all."""
    for figure in figures:
        credited = _relative_credit(text, figure)
        stating = [st for st in statements if figure in _figures(st.text)]
        if not credited or not stating:
            continue
        shared = None
        for statement in stating:
            listed = _relative_credit(statement.text, figure)
            if not listed or len(listed) < 2:
                shared = None
                break
            named = [item for item in listed if any(_covers(segment, item) for segment in credited)]
            if (nearest_noun or len(named) == 1) and any(_covers(credited[-1], item) for item in named):
                shared = statement
        if shared is not None:
            return credited[-1], shared
    return None


def result_binding_violations(
    bullets: Sequence[Mapping[str, Any]], statements: tuple[EvidenceStatement, ...], *, nearest_noun: bool = False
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
        narrowed = _narrowed_shared_result(text, figures, statements, nearest_noun=nearest_noun)
        if narrowed is not None:
            found.append(
                ResultBindingViolation(
                    bullet_id,
                    "a result the statement credits to several pieces of work together is given to one of them",
                    ids[id(narrowed[1])],
                    narrowed[0],
                    ids[id(narrowed[1])],
                )
            )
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


# Words that say the work after them produced the work before them. After a comma "with" only adds a
# remark ("..., with a mandate to"), and "pairing A with B" puts two things side by side.
_MEANS_LINK_RE = re.compile(r"(?<![,;])\s+(with|through|by|using|via)\s+", re.I)
_PRODUCED_LINK_RE = re.compile(r"\s+(?:that|which)\s+(?=[a-z]+)", re.I)
_STATEMENT_TIE_RE = re.compile(r"\b(?:with|through|by|using|via|that|which)\b", re.I)
_SIDE_BY_SIDE_RE = re.compile(r"\b(?:pair|unit|combin|align|match|integrat|balanc|connect)\w*", re.I)
_NARRATIVE_PAST_VERBS = (*RESULT_BINDING_IRREGULAR_PAST_VERBS, "met", "kept", "held", "gave", "brought")
_COORDINATE_RE = re.compile(r"[,;:]\s+(?:and\s+|while\s+)?|\s+and\s+", re.I)


def _opens_with_past_verb(segment: str) -> bool:
    return _opens_with_verb(segment) or (segment.split() or [""])[0].lower() in _NARRATIVE_PAST_VERBS


def _opens_with_action(segment: str) -> bool:
    first = (segment.split() or [""])[0].lower().strip("(\"'")
    return _opens_with_past_verb(segment) or (first.endswith("ing") and len(first) > 5)


def _work_clauses(text: str) -> list[str]:
    """``text`` as its coordinate clauses, each opening with a verb; list items stay with their verb."""
    clauses: list[str] = []
    for segment in (s.strip(" .") for s in _COORDINATE_RE.split(text)):
        if clauses and segment and not _opens_with_action(segment):
            clauses[-1] = f"{clauses[-1]}, {segment}"
        elif segment:
            clauses.append(segment)
    return clauses


def _statement_clauses(text: str) -> list[str]:
    out: list[str] = []
    for sentence in re.split(r"(?<=[.;!?])\s+", text):
        out.extend([sentence] if _STATEMENT_TIE_RE.search(sentence) or _LINK_RE.search(sentence) else _work_clauses(sentence))
    return out


def _tied_work(sentence: str) -> list[tuple[str, str, str]]:
    """(result, means, the sentence's own words for the tie) for every link of ``sentence`` that says one
    piece of work produced another."""
    ties: list[tuple[str, str, str]] = []
    for clause in _work_clauses(sentence):
        means = _MEANS_LINK_RE.search(clause)
        if means and _opens_with_action(clause) and not _SIDE_BY_SIDE_RE.search(sentence.partition(clause[means.start() :])[0]):
            ties.append((clause[: means.start()], clause[means.end() :], clause.strip()))
        for link in _PRODUCED_LINK_RE.finditer(clause):
            after = _PRODUCED_LINK_RE.split(clause[link.end() :])[0]
            if _opens_with_past_verb(after):
                cause = re.split(r",\s+|\s+(?:with|through|by|using|via|for|of|at|in|on)\s+", clause[: link.start()])[-1]
                ties.append((after, cause, clause[link.start() - len(cause) : link.end() + len(after)].strip()))
    return ties


def _whole_figures(text: str) -> set[str]:
    """Every number of ``text`` as a whole, with its sign or unit: "28" is not in "128", "2.8" or "28%"."""
    return {m.group(0).rstrip(".,").lower() for m in re.finditer(r"\$?\d[\d.,]*(?:%|x\b|[kmb]\b)?", text, re.I)}


def _tells_one_figured_statement(result: str, means: str, figures: set[str], clause: str) -> bool:
    """Whether ``clause`` alone states a tie in other words: "Directed an organization that grew from 8 to 28 people"
    for "scaled the engineering organization from 8 to 28". It holds every figure and most of the work, and it states
    what the figure counts: past the result's opening verb, each word is the clause's own, or names the people of its
    head count; the thing the result is told of is the clause's own too. "Grew banking clients from 8 to 28" is not it."""
    from apps_rg.runtime.quality.resume_details import head_counts, is_people_word

    own, counted = _content(clause), _WORD_RE.findall(result.lower().replace("-", " "))
    told_of = _WORD_RE.findall(means.lower().replace("-", " "))
    if not (_whole_figures(result) and figures <= _whole_figures(clause) and told_of and _content(told_of[-1]) <= own):
        return False
    people = _whole_figures(result) <= set(head_counts(clause))
    if any(not _content(word) <= own and not (people and is_people_word(word)) for word in counted[1:]):
        return False
    words = _content(means)
    return len(words & own) / len(words) >= CAUSE_MIN_OTHER_SUPPORT


def narrative_work_binding_violations(sentence: str, evidence_texts: Sequence[tuple[str, str]]) -> list[ResultBindingViolation]:
    """The ties of a narrative between two pieces of work its evidence, as (fact id, text) pairs, states
    only separately."""
    worded = [(fact_id, clause) for fact_id, text in evidence_texts for clause in _statement_clauses(text)]
    clauses = [(fact_id, _content(clause)) for fact_id, clause in worded]
    figures = _whole_figures(sentence)
    found: list[ResultBindingViolation] = []

    def _share(words: set[str], clause: set[str]) -> float:
        return len(words & clause) / len(words)

    for result, means, words in _tied_work(sentence):
        sides = _content(result), _content(means)
        if min(len(s) for s in sides) < 2:
            continue
        # A clause vouches for the tie only when it also states the result's own figures.
        if any(
            _whole_figures(result) <= _whole_figures(clause)
            and all(_share(side, _content(clause)) >= CAUSE_MIN_OWN_SUPPORT for side in sides)
            for _sid, clause in worded
        ):
            continue
        if any(_tells_one_figured_statement(result, means, figures, clause) for _sid, clause in worded):
            continue
        owners = [max(clauses, key=lambda c, side=side: _share(side, c[1]), default=None) for side in sides]
        if all(own is not None and _share(side, own[1]) >= CAUSE_MIN_OTHER_SUPPORT for own, side in zip(owners, sides, strict=True)):
            found.append(
                ResultBindingViolation(
                    "narrative",
                    "one piece of work is given as the means of another, and the evidence states them only as separate work",
                    owners[0][0],
                    words,
                    owners[1][0],
                )
            )
    return found


def result_binding_failure_reason(violations: Sequence[ResultBindingViolation], *, bullet_lane: bool = False) -> str:
    if not violations:
        return ""
    parts = [
        f"{v.bullet_id}: {v.reason} (figure from {v.figure_statement_id}"
        + (f"; cause '{v.cause_clause}' is stated by {v.cause_statement_id}" if v.cause_clause else "")
        + ")"
        for v in violations
    ]
    return (
        "a figure must stay with the work its own statement credits it to; "
        + (
            "leave work only another statement tells out of the bullet, never as the cause or as a second project"
            if bullet_lane
            else "give work from another statement as a separate fact joined with 'and', never as the cause"
        )
        + ", and keep a result shared by several pieces of "
        "work credited to all of them: " + "; ".join(parts)
    )


def result_binding_gate_row(
    section_id: str, bullets: Sequence[Mapping[str, Any]], allowed_fact_packet: Any, *, nearest_noun: bool = False
) -> dict[str, Any]:
    """The X2 gate row for ``bullets`` against the statements the section's judges read."""
    from apps_rg.runtime.judges.grade_only_judge_packet import attach_episode_evidence
    from apps_rg.runtime.judges.judge_evidence_statements import judge_evidence_statements

    statements = judge_evidence_statements(attach_episode_evidence(allowed_fact_packet))
    rows = [b for b in bullets if isinstance(b, Mapping)]
    return _gate_row(section_id, result_binding_violations(rows, statements, nearest_noun=nearest_noun))


def summary_result_binding_gate_row(
    sentences: Sequence[str], selected_fact_plan: Mapping[str, Any] | None, allowed_fact_ids: Any = None
) -> dict[str, Any]:
    """The same check for the executive summary, one sentence at a time, against the fact rows its
    judges read (the plan's facts with their display overrides)."""
    from apps_rg.runtime.judges.executive_summary_judge_packet import enrich_allowed_fact_packet_for_judges

    facts = [dict(f) for f in ((selected_fact_plan or {}).get("facts") or []) if isinstance(f, Mapping)]
    rows = enrich_allowed_fact_packet_for_judges(facts, allowed_fact_ids)
    return result_binding_gate_row(
        "executive_summary",
        [{"bullet_id": f"S{n}", "bullet_text": sentence} for n, sentence in enumerate(sentences, start=1)],
        rows,
        nearest_noun=True,
    )


def _gate_row(section_id: str, violations: Sequence[ResultBindingViolation]) -> dict[str, Any]:
    return {
        "gate_id": f"x2_{section_id}_{RESULT_BINDING_GATE_SUFFIX}",
        "pass": not violations,
        "observed_value": [v.to_dict() for v in violations],
        "threshold": {"cause_min_own_support": CAUSE_MIN_OWN_SUPPORT, "cause_min_other_support": CAUSE_MIN_OTHER_SUPPORT},
        "failure_reason": result_binding_failure_reason(violations, bullet_lane=section_id.endswith("_bullets")) or None,
    }


def narrative_work_binding_gate_row(sentence: str, evidence_texts: Sequence[tuple[str, str]]) -> dict[str, Any]:
    """The X2 gate row for a role narrative against the verified text its section was built from."""
    violations = narrative_work_binding_violations(sentence, evidence_texts)
    parts = [f"'{v.cause_clause}' (stated separately by {v.figure_statement_id} and {v.cause_statement_id})" for v in violations]
    return {
        "gate_id": NARRATIVE_WORK_BINDING_GATE_ID,
        "gate_type": "DETERMINISTIC_V2",
        "pass": not violations,
        "observed_value": [v.to_dict() for v in violations],
        "threshold": {"cause_min_own_support": CAUSE_MIN_OWN_SUPPORT, "cause_min_other_support": CAUSE_MIN_OTHER_SUPPORT},
        "failure_reason": f"{NARRATIVE_WORK_BINDING_RULE}: " + "; ".join(parts) if violations else None,
    }


__all__ = [
    "narrative_work_binding_gate_row",
    "narrative_work_binding_violations",
    "result_binding_gate_row",
    "summary_result_binding_gate_row",
    "CAUSAL_LINKS",
    "RESULT_BINDING_GATE_SUFFIX",
    "RESULT_STATEMENT_KEY",
    "ResultBindingViolation",
    "result_binding_failure_reason",
    "result_binding_violations",
]
