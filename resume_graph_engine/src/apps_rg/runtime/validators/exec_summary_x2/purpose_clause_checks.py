"""X2 gate: an executive-summary purpose or result clause its cited facts do not state.

The writer is told ``executive_summary_purpose_clause_rule`` (``executive_summary_v2`` system prompt)
and this gate fails the clause closed before any judge is called.
"""
from __future__ import annotations

import re
from typing import Any, Mapping, Sequence

from apps_rg.runtime.contracts.metric_lexical_primitives import STOPWORDS, WORD_TOKEN_RE, stem_token
from apps_rg.runtime.contracts.prompt_validator_vocab_ssot import (
    EXEC_SUMMARY_PURPOSE_CLAUSE_MIN_SUPPORT,
    EXEC_SUMMARY_PURPOSE_CLAUSE_MIN_WORDS,
    EXEC_SUMMARY_PURPOSE_CONNECTORS,
    executive_summary_purpose_clause_rule,
)

EXEC_SUMMARY_PURPOSE_CLAUSE_GATE_ID = "x2_v2_no_unstated_purpose_clause"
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


def unstated_purpose_clauses(
    sentences: Sequence[str], claim_ledger: Sequence[Mapping[str, Any]], selected_fact_plan: Mapping[str, Any] | None,
) -> list[dict[str, Any]]:
    """Purpose or result clauses (``EXEC_SUMMARY_PURPOSE_CONNECTORS``: "so ...", "ensuring ...") whose
    words the sentence's cited facts mostly do not state. Run 44: "... sandboxed tool execution so
    autonomous agents act only within defined boundaries", where the cited fact says nothing of
    boundaries or autonomous agents. A sentence whose ledger row cites no fact in the plan is left to
    the ledger gates."""
    facts: dict[str, Mapping[str, Any]] = {}
    for fact in (selected_fact_plan or {}).get("facts") or ():
        if isinstance(fact, Mapping):
            for key in ("fact_id", "candidate_fact_id", "role_episode_bundle_id"):
                if fid := str(fact.get(key) or "").strip():
                    facts.setdefault(fid, fact)
    rows = [row for row in claim_ledger if isinstance(row, Mapping)]
    found: list[dict[str, Any]] = []
    for i, sentence in enumerate(sentences):
        norm = " ".join(sentence.split())
        row = next((r for r in rows if " ".join(str(r.get("claim_text") or "").split()) == norm), rows[i] if i < len(rows) else None)
        cited = [facts[sid] for sid in ((row or {}).get("source_fact_ids") or ()) if str(sid) in facts]
        if not cited:
            continue
        support = {stem for _w, stem in _purpose_words(" ".join(_cited_fact_text(f) for f in cited))}
        for match in _PURPOSE_CONNECTOR_RE.finditer(sentence):
            words = _purpose_words(sentence[match.end():])
            if len(words) < EXEC_SUMMARY_PURPOSE_CLAUSE_MIN_WORDS:
                continue
            missing = [w for w, stem in words if stem not in support]
            share = 1 - len(missing) / len(words)
            if share < EXEC_SUMMARY_PURPOSE_CLAUSE_MIN_SUPPORT:
                found.append({
                    "sentence": i + 1, "connector": match.group(1).lower(),
                    "clause": sentence[match.start(1):].strip(" ."), "unstated_words": missing,
                    "support_share": round(share, 2),
                })
    return found


def executive_summary_purpose_clause_gates(
    sentences: Sequence[str], claim_ledger: Sequence[Mapping[str, Any]], selected_fact_plan: Mapping[str, Any] | None,
) -> list[dict[str, Any]]:
    """The X2 row for ``executive_summary_purpose_clause_rule``: fails closed before any judge."""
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
    }]


__all__ = [
    "EXEC_SUMMARY_PURPOSE_CLAUSE_GATE_ID",
    "executive_summary_purpose_clause_gates",
    "unstated_purpose_clauses",
]
