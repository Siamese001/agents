"""X2 gates: an executive-summary purpose clause, or a live-use claim, its cited facts do not state.

The writer is told ``executive_summary_purpose_clause_rule`` (``executive_summary_v2`` system prompt)
``executive_summary_live_use_rule`` and ``executive_summary_growth_rule``; these gates fail the clause closed before any judge is called.
"""
from __future__ import annotations

import re
from typing import Any, Iterator, Mapping, Sequence

from apps_rg.runtime.contracts.metric_lexical_primitives import STOPWORDS, WORD_TOKEN_RE, stem_token
from apps_rg.runtime.contracts.prompt_validator_vocab_ssot import (
    EXEC_SUMMARY_GROWTH_VERBS,
    EXEC_SUMMARY_LIVE_USE_CLAIM_RE,
    EXEC_SUMMARY_LIVE_USE_SUPPORT_RE,
    EXEC_SUMMARY_PURPOSE_CLAUSE_MIN_SUPPORT,
    EXEC_SUMMARY_PURPOSE_CLAUSE_MIN_WORDS,
    EXEC_SUMMARY_PURPOSE_CONNECTORS,
    executive_summary_growth_rule,
    executive_summary_live_use_rule,
    executive_summary_purpose_clause_rule,
)

EXEC_SUMMARY_PURPOSE_CLAUSE_GATE_ID = "x2_v2_no_unstated_purpose_clause"
EXEC_SUMMARY_LIVE_USE_GATE_ID = "x2_v2_no_unstated_live_use"
EXEC_SUMMARY_GROWTH_GATE_ID = "x2_v2_no_unstated_growth"
_GROWTH_VERB_RE = re.compile(rf"\b(?:{'|'.join(EXEC_SUMMARY_GROWTH_VERBS)})\b", re.IGNORECASE)
# What grew is the noun phrase right after the verb: it stops at punctuation or the next small word.
_GROWN_THING_RE = re.compile(
    r"\s+([^,.;:]+?)(?=\s+(?:and|or|by|from|to|for|with|within|across|through|at|in|into|on|of|over|while|as|per)\b|[,.;:]|$)",
    re.IGNORECASE,
)
# A size or a change ("$4M", "20%", "from 8"); a bare count may belong to another thing in the clause.
_GROWTH_FIGURE_RE = re.compile(r"\$\s?\d|\d\s?%|\bfrom\s+\d", re.IGNORECASE)
_CLAUSE_BREAK_RE = re.compile(r"[,;:]|\.(?=\s|$)")
_PURPOSE_CONNECTOR_RE = re.compile(
    r"(?:,\s*|\s)("
    + "|".join(re.escape(c).replace(r"\ ", r"\s+") for c in sorted(EXEC_SUMMARY_PURPOSE_CONNECTORS, key=len, reverse=True))
    + r")\s+(?=[a-z])",
    re.IGNORECASE,
)


def _purpose_words(text: str) -> list[tuple[str, str]]:
    words = (m.group(0) for m in WORD_TOKEN_RE.finditer(str(text or "").lower()))
    return [(w, stem_token(w)) for w in words if w not in STOPWORDS and not w.isdigit() and len(stem_token(w)) >= 3]


def _cited_fact_text(fact: Mapping[str, Any]) -> str:
    anchor = fact.get("fact_anchor") if isinstance(fact.get("fact_anchor"), Mapping) else {}
    parts = [
        fact.get("claim_text"), fact.get("raw_chunk"), anchor.get("resolved_raw_chunk"), fact.get("domain"),
        fact.get("achievement_summary"), fact.get("claim_outcome"), fact.get("claim_scope"),
        " ".join(str(x) for x in fact.get("metric_values") or ()), " ".join(str(x) for x in fact.get("technologies") or ()),
    ]
    return " ".join(str(p) for p in parts if p)


def _sentences_with_cited_text(
    sentences: Sequence[str], claim_ledger: Sequence[Mapping[str, Any]], selected_fact_plan: Mapping[str, Any] | None,
) -> Iterator[tuple[int, str, str]]:
    """``(number, sentence, text of its cited plan facts)`` for every sentence that cites one."""
    facts: dict[str, Mapping[str, Any]] = {}
    for fact in (selected_fact_plan or {}).get("facts") or ():
        if isinstance(fact, Mapping):
            for key in ("fact_id", "candidate_fact_id", "role_episode_bundle_id"):
                if fid := str(fact.get(key) or "").strip():
                    facts.setdefault(fid, fact)
    rows = [row for row in claim_ledger if isinstance(row, Mapping)]
    for i, sentence in enumerate(sentences):
        norm = " ".join(sentence.split())
        row = next((r for r in rows if " ".join(str(r.get("claim_text") or "").split()) == norm), rows[i] if i < len(rows) else None)
        cited = [facts[sid] for sid in ((row or {}).get("source_fact_ids") or ()) if str(sid) in facts]
        if cited:
            yield i + 1, sentence, " ".join(_cited_fact_text(f) for f in cited)


def unstated_live_use_claims(
    sentences: Sequence[str], claim_ledger: Sequence[Mapping[str, Any]], selected_fact_plan: Mapping[str, Any] | None,
) -> list[dict[str, Any]]:
    """Claims that a system is running or in use (``EXEC_SUMMARY_LIVE_USE_CLAIM_RE``) in a sentence whose
    cited facts say nothing of the kind."""
    return [
        {"sentence": number, "clause": match.group(0).strip()}
        for number, sentence, cited_text in _sentences_with_cited_text(sentences, claim_ledger, selected_fact_plan)
        if not EXEC_SUMMARY_LIVE_USE_SUPPORT_RE.search(cited_text)
        for match in EXEC_SUMMARY_LIVE_USE_CLAIM_RE.finditer(sentence)
    ]


def unstated_growth_claims(
    sentences: Sequence[str], claim_ledger: Sequence[Mapping[str, Any]], selected_fact_plan: Mapping[str, Any] | None,
) -> list[dict[str, Any]]:
    """Claims that a thing grew ("grew the sales pipeline") whose cited facts name that thing and nowhere
    say, in one clause, that it grew or by what figure. A thing the cited facts do not name is left to the
    entailment check."""
    found: list[dict[str, Any]] = []
    for number, sentence, cited_text in _sentences_with_cited_text(sentences, claim_ledger, selected_fact_plan):
        clauses = [
            ({stem for _w, stem in _purpose_words(c)}, bool(_GROWTH_VERB_RE.search(c) or _GROWTH_FIGURE_RE.search(c)))
            for c in _CLAUSE_BREAK_RE.split(cited_text)
        ]
        for verb in _GROWTH_VERB_RE.finditer(sentence):
            thing = _GROWN_THING_RE.match(sentence, verb.end())
            words = _purpose_words(thing.group(1)) if thing else []
            naming = [states_growth for stems, states_growth in clauses if words and words[-1][1] in stems]
            if naming and not any(naming):
                found.append({"sentence": number, "clause": sentence[verb.start() : thing.end()].strip()})
    return found


def unstated_purpose_clauses(
    sentences: Sequence[str], claim_ledger: Sequence[Mapping[str, Any]], selected_fact_plan: Mapping[str, Any] | None,
) -> list[dict[str, Any]]:
    """Purpose or result clauses (``EXEC_SUMMARY_PURPOSE_CONNECTORS``: "so ...", "ensuring ...") whose
    words the sentence's cited facts mostly do not state. Run 44: "... sandboxed tool execution so
    autonomous agents act only within defined boundaries", where the cited fact says nothing of
    boundaries or autonomous agents. A sentence whose ledger row cites no fact in the plan is left to
    the ledger gates."""
    found: list[dict[str, Any]] = []
    for number, sentence, cited_text in _sentences_with_cited_text(sentences, claim_ledger, selected_fact_plan):
        support = {stem for _w, stem in _purpose_words(cited_text)}
        for match in _PURPOSE_CONNECTOR_RE.finditer(sentence):
            words = _purpose_words(sentence[match.end():])
            if len(words) < EXEC_SUMMARY_PURPOSE_CLAUSE_MIN_WORDS:
                continue
            missing = [w for w, stem in words if stem not in support]
            share = 1 - len(missing) / len(words)
            if share < EXEC_SUMMARY_PURPOSE_CLAUSE_MIN_SUPPORT:
                found.append({
                    "sentence": number, "connector": match.group(1).lower(),
                    "clause": sentence[match.start(1):].strip(" ."), "unstated_words": missing,
                    "support_share": round(share, 2),
                })
    return found


def executive_summary_purpose_clause_gates(
    sentences: Sequence[str], claim_ledger: Sequence[Mapping[str, Any]], selected_fact_plan: Mapping[str, Any] | None,
) -> list[dict[str, Any]]:
    """The X2 rows for ``executive_summary_purpose_clause_rule``, ``executive_summary_live_use_rule`` and
    ``executive_summary_growth_rule``: each fails closed before any judge."""
    grown = unstated_growth_claims(sentences, claim_ledger, selected_fact_plan)
    grown_reason = "; ".join(
        f'sentence {f["sentence"]} says "{f["clause"]}", a growth its cited facts do not state' for f in grown
    )
    live = unstated_live_use_claims(sentences, claim_ledger, selected_fact_plan)
    live_reason = "; ".join(
        f'sentence {f["sentence"]} says "{f["clause"]}", a live use its cited facts do not state' for f in live
    )
    found = unstated_purpose_clauses(sentences, claim_ledger, selected_fact_plan)
    reason = "; ".join(
        f'sentence {f["sentence"]} adds "{f["clause"]}", which its cited facts do not state '
        f'(unstated: {", ".join(f["unstated_words"])})'
        for f in found
    )
    return [{
        "gate_id": EXEC_SUMMARY_PURPOSE_CLAUSE_GATE_ID, "gate_type": "DETERMINISTIC_V2", "pass": not found,
        "observed_value": found or "clean",
        "threshold": f"every purpose or result clause has >= {EXEC_SUMMARY_PURPOSE_CLAUSE_MIN_SUPPORT:.0%} of its words in its cited facts",
        "failure_reason": f"{reason}. {executive_summary_purpose_clause_rule()}" if found else None,
        "evidence_ref": "l2_output.json",
    }, {
        "gate_id": EXEC_SUMMARY_LIVE_USE_GATE_ID, "gate_type": "DETERMINISTIC_V2", "pass": not live,
        "observed_value": live or "clean",
        "threshold": "a system is said to run or be in use only where a cited fact says so",
        "failure_reason": f"{live_reason}. {executive_summary_live_use_rule()}" if live else None,
        "evidence_ref": "l2_output.json",
    }, {
        "gate_id": EXEC_SUMMARY_GROWTH_GATE_ID, "gate_type": "DETERMINISTIC_V2", "pass": not grown,
        "observed_value": grown or "clean",
        "threshold": "a thing is said to have grown only where a cited fact says so or gives the figure",
        "failure_reason": f"{grown_reason}. {executive_summary_growth_rule()}" if grown else None,
        "evidence_ref": "l2_output.json",
    }]


__all__ = [
    "EXEC_SUMMARY_GROWTH_GATE_ID",
    "EXEC_SUMMARY_LIVE_USE_GATE_ID",
    "EXEC_SUMMARY_PURPOSE_CLAUSE_GATE_ID",
    "executive_summary_purpose_clause_gates",
    "unstated_growth_claims",
    "unstated_live_use_claims",
    "unstated_purpose_clauses",
]
