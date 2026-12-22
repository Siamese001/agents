"""X2 gate: a role narrative never gives the whole team a mandate only one project's facts state.

Run 44 (a7df330a02c9), Slalom narrative: "Directed 105 software engineers and data leaders ..., with a
mandate to turn enterprise AI and analytics work into production systems that executives could trust
for high-stakes decisions." The fact that states the 105-person team says nothing of executives,
trust or high-stakes decisions; those words come from one knowledge-graph system's outcome. Both
judges failed the narrative for it.

The gate reads each narrative sentence that states a team or group size (``role_scope_statements``)
and opens a mandate clause (``NARRATIVE_MANDATE_CONNECTORS``). The scope fact is the verified text the
section was built from that states the same team size; the mandate clause must take at least
``NARRATIVE_MANDATE_MIN_SCOPE_SUPPORT`` of its content words from it. A sentence with no mandate
clause, or whose team size no verified text states, is not this gate's to judge. The writer is told
``NARRATIVE_MANDATE_RULE`` (taught as the ``natural_narrative_flow`` check).
"""
from __future__ import annotations

import re
from collections.abc import Callable, Mapping, Sequence
from typing import Any

from apps_rg.runtime.contracts.metric_lexical_primitives import STOPWORDS, WORD_TOKEN_RE, stem_token
from apps_rg.runtime.contracts.prompt_validator_vocab_ssot import (
    NARRATIVE_MANDATE_CONNECTORS,
    NARRATIVE_MANDATE_MIN_SCOPE_SUPPORT,
    NARRATIVE_MANDATE_MIN_WORDS,
    NARRATIVE_MANDATE_RULE,
)
from apps_rg.runtime.quality.resume_details import role_scope_statements
from apps_rg.runtime.sections.section_evidence_texts import section_evidence_texts

NARRATIVE_TEAM_MANDATE_SCOPE_GATE_ID = "x2_narrative_team_mandate_scope"
_CONNECTOR_RE = re.compile(
    r"\b(?:" + "|".join(re.escape(c) for c in sorted(NARRATIVE_MANDATE_CONNECTORS, key=len, reverse=True)) + r")\b",
    re.IGNORECASE,
)
_CLAUSE_END_RE = re.compile(r";|,\s+(?:and\s+|while\s+|where\s+)|\.\s*$|\.\s+")
_SENTENCE_RE = re.compile(r"(?<=[.!?])\s+")
_COUNT_RE = re.compile(r"\d[\d,]*")


def _content_words(text: str) -> list[str]:
    return [w for w in WORD_TOKEN_RE.findall(str(text or "").lower()) if w not in STOPWORDS and not w.isdigit() and len(w) > 2]


def team_mandate_scope_violations(
    text: str | Sequence[str],
    evidence_texts: Sequence[tuple[str, str]],
) -> list[dict[str, Any]]:
    """Each mandate clause a team-size sentence states that its scope fact mostly does not state."""
    body = " ".join(text) if isinstance(text, (list, tuple)) else str(text or "")
    found: list[dict[str, Any]] = []
    for sentence in _SENTENCE_RE.split(body):
        statements = role_scope_statements(sentence)
        match = _CONNECTOR_RE.search(sentence)
        if not statements or match is None:
            continue
        counts = {c.replace(",", "") for statement, _who in statements for c in _COUNT_RE.findall(statement)}
        scope = [
            (sid, t) for sid, t in evidence_texts
            if counts and any(re.search(rf"(?<![\d.]){re.escape(c)}(?![\d])", t.replace(",", "")) for c in counts)
        ]
        if not scope:
            continue
        clause = _CLAUSE_END_RE.split(sentence[match.end():], maxsplit=1)[0].strip()
        words = _content_words(clause)
        if len(words) < NARRATIVE_MANDATE_MIN_WORDS:
            continue
        scope_stems = {stem_token(w) for _sid, t in scope for w in _content_words(t)}
        unstated = [w for w in words if stem_token(w) not in scope_stems]
        if 1 - len(unstated) / len(words) < NARRATIVE_MANDATE_MIN_SCOPE_SUPPORT:
            found.append({
                "team": statements[0][0],
                "mandate": clause,
                "scope_fact_ids": sorted({sid for sid, _t in scope if sid}),
                "unstated_words": unstated,
            })
    return found


def narrative_team_mandate_scope_gates(
    text: str | Sequence[str],
    selected_fact_plan: Any,
    claim_ledger: Any = None,
    *,
    metric_index: Mapping[str, Mapping[str, Any]] | None = None,
    find_bundle: Callable[[str], Any] | None = None,
) -> list[dict[str, Any]]:
    """Two DETERMINISTIC_V2 rows, both read against the verified text the section was built from: no team-size
    sentence gives the team a mandate its scope fact does not state, and no sentence says one piece of work
    produced another when the evidence states them separately (``quality/result_binding.py``)."""
    from apps_rg.runtime.quality.result_binding import narrative_work_binding_gate_row

    evidence = section_evidence_texts(selected_fact_plan, claim_ledger, metric_index=metric_index, find_bundle=find_bundle)
    found = team_mandate_scope_violations(text, evidence)
    reason = None
    if found:
        reason = "; ".join(
            f'"{f["team"]}" is given the mandate "{f["mandate"]}", which the fact stating that team '
            f'({", ".join(f["scope_fact_ids"])}) does not state (unstated: {", ".join(f["unstated_words"])})'
            for f in found
        ) + f". {NARRATIVE_MANDATE_RULE}"
    return [{
        "gate_id": NARRATIVE_TEAM_MANDATE_SCOPE_GATE_ID,
        "gate_type": "DETERMINISTIC_V2",
        "pass": not found,
        "observed_value": found or "clean",
        "threshold": (
            f"a mandate clause on a team-size sentence takes >= {NARRATIVE_MANDATE_MIN_SCOPE_SUPPORT:.0%} of its "
            "words from the fact stating that team"
        ),
        "failure_reason": reason,
        "evidence_ref": "l2_output.json",
    }, {**narrative_work_binding_gate_row(" ".join(text) if isinstance(text, (list, tuple)) else str(text or ""), evidence), "evidence_ref": "l2_output.json"}]


__all__ = [
    "NARRATIVE_TEAM_MANDATE_SCOPE_GATE_ID",
    "narrative_team_mandate_scope_gates",
    "team_mandate_scope_violations",
]
