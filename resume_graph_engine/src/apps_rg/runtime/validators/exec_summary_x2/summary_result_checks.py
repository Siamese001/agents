"""X2 gate: a summary sentence that states scope and no result where the plan's evidence has a result to state.

The writer is told ``executive_summary_stated_result_rule`` and which claims state a result
(``executive_summary_claim_results_block``); this gate sends the draft back to it before any judge is called.
A sentence fails when

* it gives a team's size and states no approved result of the claim that team belongs to. A result word is not enough
  ("led 105 engineers and kept the sales pipeline"), and neither is the result of other work told in the same
  sentence: both judges refused every draft that joined a team to work it did not do. Nor is the team's growth, where
  its claim has another result to state;
* it gives a team's size and no claim it cites has an approved result, while another claim of the plan has one;
* it cites the claim an earlier sentence cites and tells again that work was turned into a product: the claim has two
  results to tell, and both judges refused two sentences that reach them by the same mechanism; or
* it names no team, comes after the opening sentence, and states no result at all while a fact it cites has an
  approved one. A result may be put in the writer's own words there, so any stated result passes.

A sentence whose cited claims state no result and that names no team is left alone: there is no approved result
to ask for, and the writer must not make one up.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Mapping, Sequence

from apps_rg.runtime.contracts.prompt_validator_vocab_ssot import (
    EXEC_SUMMARY_GROWTH_RE,
    EXEC_SUMMARY_HEAD_COUNT_RE,
    EXEC_SUMMARY_PRODUCTIZED_RE,
    EXEC_SUMMARY_RESULT_SIGNAL_RE,
    ROLE_SCOPE_GROUP_NOUNS,
    ROLE_SCOPE_PEOPLE_HEADS,
    executive_summary_claim_result,
    executive_summary_stated_result_rule,
    executive_summary_text_states_result,
)
from apps_rg.runtime.contracts.stopword_vocab_ssot import ENGLISH_STOPWORDS

EXEC_SUMMARY_STATED_RESULT_GATE_ID = "x2_v2_sentence_states_result"
# A figure that measures a result: money, a share, or a multiple. A plain count is a size.
_RESULT_FIGURE_RE = re.compile(
    r"(?P<money>\$)?\s?(?P<value>\d[\d,]*(?:\.\d+)?)\s?(?P<unit>%|percent\b|x\b|million\b|billion\b|[mbk]\b)?(?P<floor>\+)?", re.I
)
_UNIT_NAMES = {"percent": "%", "million": "m", "billion": "b"}
_SEGMENT_RE = re.compile(r"[,;:]\s+(?:and\s+|while\s+)?|\s+and\s+", re.I)
_WHILE_RE = re.compile(r"\s+(?:while|as|when)\s+", re.I)
_TEAM_NOUN_RE = re.compile(rf"\b(?:{'|'.join(sorted(ROLE_SCOPE_PEOPLE_HEADS | ROLE_SCOPE_GROUP_NOUNS))}|practice)\b", re.I)
_DELIVER = "deliv"  # "delivered" and "delivery" name an activity as often as a result


@dataclass(frozen=True)
class _Claim:
    """One allocated summary claim as the writer sees it: ``result`` is its line in CLAIM_RESULTS."""

    result: str
    results: tuple[str, ...]  # every approved text that states one: the allocated metric, the episode's outcome
    claim_text: str
    head_counts: frozenset[str]


def _floor(value: float) -> int:
    """``value`` rounded down to one significant digit, the only rounding the writer may use (as "N+")."""
    step = 10 ** (len(str(int(value))) - 1)
    return int(value) // step * step


def _head_counts(text: str) -> frozenset[str]:
    """Each head count of ``text`` as written: "105", or "100+" for a floor."""
    return frozenset(m.group(0).split()[0].split("-")[0].replace(",", "") for m in EXEC_SUMMARY_HEAD_COUNT_RE.finditer(text))


def _growth(text: str) -> set[tuple[str, str]]:
    """Each (start, end) of ``text`` that grew: ("8", "28")."""
    return {(m[1].replace(",", ""), m[2].replace(",", "")) for m in EXEC_SUMMARY_GROWTH_RE.finditer(text)}


def _team_sizes(text: str) -> frozenset[str]:
    """The head counts of ``text`` and both ends of each growth between two whole numbers."""
    return _head_counts(text) | {size for pair in _growth(text) for size in pair if size.isdigit()}


def _names_team(claim: _Claim, counts: frozenset[str]) -> bool:
    """True when a head count of a sentence is one ``claim`` gives, exact or as its "N+" floor."""
    own = {int(c.rstrip("+")) for c in claim.head_counts}
    return bool(own & {int(c.rstrip("+")) for c in counts} or {_floor(n) for n in own} & {int(c[:-1]) for c in counts if c.endswith("+")})


def _stems(text: str) -> set[str]:
    words = re.findall(r"[a-z][a-z0-9]+", text.lower())
    return {w[:5] for w in words if w not in ENGLISH_STOPWORDS and len(w) > 2} - {_DELIVER}


def _signal_stems(text: str) -> set[str]:
    return set().union(*(_stems(m.group(0)) for m in EXEC_SUMMARY_RESULT_SIGNAL_RE.finditer(text)))


def _figures(text: str) -> list[tuple[str, float, bool]]:
    """(unit, value, whether it is an "N+" floor) for each figure of ``text`` that measures a result."""
    out = []
    for m in _RESULT_FIGURE_RE.finditer(text):
        unit = (m["unit"] or "").lower()
        if m["money"] or unit in {"%", "percent", "x"}:
            out.append(((m["money"] or "") + _UNIT_NAMES.get(unit, unit), float(m["value"].replace(",", "")), bool(m["floor"])))
    return out


def _states_figure(text: str, approved: Sequence[tuple[str, float, bool]]) -> bool:
    """An approved figure as stated, or its "N+" floor at one significant digit ($22M as $20M+)."""
    for unit, value, floor in _figures(text):
        for own_unit, own, _ in approved:
            if unit == own_unit and (value == own or (floor and value == _floor(own))):
                return True
    return False


def _claims_by_id(selected_fact_plan: Mapping[str, Any] | None) -> dict[str, list[_Claim]]:
    """Every id a sentence can cite an allocated claim by -> the claims it names."""
    from apps_rg.runtime.judges.judge_evidence_statements import section_redactor
    from apps_rg.runtime.sections.executive_summary_allocated_claims import SUMMARY_SECTION_ID, summary_assignments

    out: dict[str, list[_Claim]] = {}
    rows = summary_assignments(selected_fact_plan)
    redact = section_redactor(SUMMARY_SECTION_ID, selected_fact_plan) if rows else None
    for row in rows:
        # A figure the writer was not shown is not asked for.
        results = tuple(
            redact(str(row.get("root_id") or row.get("fact_id") or ""), result) if redact is not None else result
            for result in dict.fromkeys((executive_summary_claim_result(row), executive_summary_claim_result({**row, "metric_text": ""})))
            if result
        )
        stated = " ".join(str(row.get(key) or "") for key in ("root_claim_text", "root_claim_outcome", "metric_text"))
        sizes = _team_sizes(stated)
        claim = _Claim(next(iter(results), ""), results, str(row.get("root_claim_text") or ""), sizes)
        for cid in {str(row.get(key) or "").strip() for key in ("root_id", "fact_id", "metric_outcome_id")} - {""}:
            out.setdefault(cid, []).append(claim)
    return out


def _team_growth(text: str) -> re.Match[str] | None:
    """The first growth of a head count in ``text``: "from 8 to 28", where the text names the people or the group."""
    if not _TEAM_NOUN_RE.search(text):
        return None
    return next((m for m in EXEC_SUMMARY_GROWTH_RE.finditer(text) if not set("$%") & set(text[m.start() : m.end() + 2])), None)


def _without_team_growth(segment: str) -> str:
    """``segment`` less each clause's words up to its team growth: the "grew" of a team is no other result's."""
    clauses = _WHILE_RE.split(segment)
    return " while ".join(clause[m.end() :] if (m := _team_growth(clause)) else clause for clause in clauses)


def _states_approved_result(sentence: str, claim: _Claim) -> bool:
    """True when a head-count sentence states an approved result of ``claim``.

    A team's own growth is a size at two dates, so it counts only for a claim that has no other result.
    """
    parts = [part for result in claim.results for part in _result_parts(result)]
    other = [part for part in parts if not _team_growth(part)]
    if not other:
        return bool(_growth(sentence) & _growth(" ".join((claim.claim_text, *claim.results))))
    segments = [EXEC_SUMMARY_HEAD_COUNT_RE.sub(" ", _without_team_growth(segment)) for segment in _SEGMENT_RE.split(sentence)]
    return any(_states_part(segments, part) for part in other)


def _result_parts(result: str) -> list[str]:
    """The clauses of an approved result that each state one ("$25M+ in client work", "zero red escalations")."""
    parts = [part for part in _SEGMENT_RE.split(result) if _figures(part) or _signal_stems(part)]
    return parts or [result]


def _states_part(segments: Sequence[str], part: str) -> bool:
    if approved := _figures(part):
        return any(_states_figure(segment, approved) for segment in segments)
    signal = next((m for m in EXEC_SUMMARY_RESULT_SIGNAL_RE.finditer(part) if _stems(m.group(0))), None)
    own = _stems(part[signal.start() :] if signal else part)
    return any(_signal_stems(segment) and _stems(segment) & own for segment in segments)


def _cited_claims(
    sentences: Sequence[str], claim_ledger: Sequence[Mapping[str, Any]], by_id: Mapping[str, list[_Claim]]
) -> list[list[_Claim]]:
    """The allocated claims each sentence cites, by its own ledger row, else the row in its place."""
    rows = [row for row in claim_ledger if isinstance(row, Mapping)]
    out = []
    for i, sentence in enumerate(sentences):
        norm = " ".join(sentence.split())
        row = next((r for r in rows if " ".join(str(r.get("claim_text") or "").split()) == norm), rows[i] if i < len(rows) else {})
        out.append([claim for sid in row.get("source_fact_ids") or () for claim in by_id.get(str(sid), ())])
    return out


def _team_states_result(sentence: str, cited: Sequence[_Claim]) -> bool:
    """True when the sentence states an approved result of the cited claim that gives its head count."""
    counts = _team_sizes(sentence)
    return any(_names_team(claim, counts) and _states_approved_result(sentence, claim) for claim in cited)


def sentences_without_a_stated_result(
    sentences: Sequence[str], claim_ledger: Sequence[Mapping[str, Any]], selected_fact_plan: Mapping[str, Any] | None,
) -> list[dict[str, Any]]:
    by_id = _claims_by_id(selected_fact_plan)
    if not any(claim.result for claims in by_id.values() for claim in claims):
        return []
    found: list[dict[str, Any]] = []
    productized: dict[_Claim, int] = {}
    for i, (sentence, cited) in enumerate(zip(sentences, _cited_claims(sentences, claim_ledger, by_id), strict=True)):
        if not cited:
            continue
        if EXEC_SUMMARY_PRODUCTIZED_RE.search(sentence):
            if earlier := next((productized[claim] for claim in cited if claim in productized), None):
                found.append({"sentence": i + 1, "problem": "repeats_how_the_work_was_productized", "earlier_sentence": earlier})
            productized.update({claim: i + 1 for claim in cited if claim not in productized})
        team = EXEC_SUMMARY_HEAD_COUNT_RE.search(sentence) or _team_growth(sentence)
        head_count = team.group(0).removeprefix("from ") if team else ""
        approved = list(dict.fromkeys(claim.result for claim in cited if claim.result))
        if head_count and not approved:
            found.append({"sentence": i + 1, "problem": "team_alone_without_an_approved_result", "head_count": head_count})
        elif head_count and not _team_states_result(sentence, cited):
            found.append({"sentence": i + 1, "problem": "team_sentence_omits_the_approved_result", "head_count": head_count, "approved_result": approved[0]})
        elif approved and i > 0 and not head_count and not executive_summary_text_states_result(sentence):
            found.append({"sentence": i + 1, "problem": "states_no_result", "approved_result": approved[0]})
    return found


def _reason(f: Mapping[str, Any]) -> str:
    if f["problem"] == "states_no_result":
        return f'sentence {f["sentence"]} states no result, and a fact it cites has one to state'
    if f["problem"] == "repeats_how_the_work_was_productized":
        return (
            f'sentences {f["earlier_sentence"]} and {f["sentence"]} cite one claim and both tell that work was converted, '
            "packaged or made reusable; the team sentence tells how the team was grown and run instead"
        )
    if f["problem"] == "team_sentence_omits_the_approved_result":
        return (
            f'sentence {f["sentence"]} gives a team of {f["head_count"]} and states no approved result of that team\'s own '
            f'claim; a result it cites is "{f["approved_result"]}", which counts only when that claim gives the team'
        )
    return f'sentence {f["sentence"]} tells the team of {f["head_count"]} by itself, and its claim states no result'


def summary_stated_result_gate(
    sentences: Sequence[str], claim_ledger: Sequence[Mapping[str, Any]], selected_fact_plan: Mapping[str, Any] | None,
) -> dict[str, Any]:
    found = sentences_without_a_stated_result(sentences, claim_ledger, selected_fact_plan)
    return {
        "gate_id": EXEC_SUMMARY_STATED_RESULT_GATE_ID, "gate_type": "DETERMINISTIC_V2", "pass": not found,
        "observed_value": found or "clean",
        "threshold": "a head-count sentence states an approved result of the claim that team belongs to, each other sentence after the first states a result where its cited facts have one, and one claim's productization is told once",
        "failure_reason": f"{'; '.join(map(_reason, found))}. {executive_summary_stated_result_rule()}" if found else None,
        "evidence_ref": "l2_output.json",
    }


__all__ = [
    "EXEC_SUMMARY_STATED_RESULT_GATE_ID",
    "sentences_without_a_stated_result",
    "summary_stated_result_gate",
]
