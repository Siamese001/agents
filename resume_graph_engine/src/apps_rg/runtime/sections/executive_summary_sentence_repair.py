"""Judge-driven summary repairs: the best judged draft with only its flagged sentences rewritten.

``SentenceRepair`` holds the best judged turn for the bounded summary loop. Once judges have read a draft, every
later writer turn is asked for the flagged sentences alone, and ``apply`` puts them into that draft; every other
sentence and its claim row come from the judged draft byte for byte.
"""
from __future__ import annotations

import json
from collections.abc import Callable, Mapping, Sequence
from dataclasses import asdict, dataclass, field, is_dataclass, replace
from typing import Any

from apps_rg.runtime.contracts.prompt_validator_vocab_ssot import executive_summary_number_rewrite_rule, judge_quoted_failure_spans
from apps_rg.runtime.judges.section_role_needs_block import section_role_needs
from apps_rg.runtime.quality.flagged_unit_repair import (
    RepairScope,
    RepairUnit,
    repair_scope,
    repair_scope_block,
    splice_ledger,
    splice_text,
    text_units,
    units_holding,
)

SECTION_ID = "executive_summary"

# Braces are doubled: the text goes through str.format.
SENTENCE_REPAIR_APPENDIX = """
JUDGED_DRAFT (the reviewers read this; it stands except for the sentences listed below):
{prior_draft}

{repair_block}

REVIEW DETAIL:
{feedback}

This turn replaces the output contract above: do not return the whole summary. Return one JSON object only,
{{"repaired_sentences": [{{"sentence": <number listed above>, "text": "<the whole revised sentence>", "source_fact_ids": ["<fact id>"]}}]}}
with one entry per listed sentence, each a single sentence. The finished summary, with your sentences in place, must still meet {length_rule} and every rule above."""


def judge_row_to_dict(row: Any) -> dict[str, Any]:
    if isinstance(row, dict):
        return dict(row)
    if hasattr(row, "to_dict") and callable(row.to_dict):
        return dict(row.to_dict())
    if is_dataclass(row) and not isinstance(row, type):
        d = asdict(row)
        if "pass_" in d and "pass" not in d:
            d["pass"] = d.pop("pass_")
        return d
    return dict(row)


# Checks whose failure gets the rewrite turn's rule on numbers (exact figures, sanctioned floors).
_NUMBER_GATE_IDS: frozenset[str] = frozenset({"x2_resume_graph_claim_binding", "x2_v2_zero_unverified_numbers"})


def format_x2_failure_feedback(failed_gates: Sequence[Mapping[str, Any]], *, selected_fact_plan: Mapping[str, Any] | None = None) -> str:
    obs = [", ".join(map(str, o.get("failure_reasons") or [])) if isinstance(o := g.get("observed_value"), Mapping) else o for g in failed_gates]
    lines = ["Deterministic X2 invariants failed. Revise the prior draft minimally: fix ONLY these checks and keep every other sentence, figure, and fact unchanged (a full rewrite re-breaks checks that already pass):"] + [f"- {g.get('gate_id')}: {g.get('failure_reason')}" + (f"; observed: {str(o)[:240]}" if o not in (None, "", [], {}, False, 0) else "") + f" (required: {g.get('threshold')})" for g, o in zip(failed_gates, obs)]
    surfaces = sorted({" ".join(str(a.get("metric_text") or "").split()) for a in (selected_fact_plan or {}).get("allocation_assignments") or [] if isinstance(a, Mapping) and str(a.get("section_id") or "executive_summary") == "executive_summary" and str(a.get("metric_text") or "").strip()})
    return "\n".join(lines + ([f"- {executive_summary_number_rewrite_rule(selected_fact_plan)} Verified metric surfaces: " + ("; ".join(surfaces) or "only figures stated verbatim in the verified facts")] if any(g.get("gate_id") in _NUMBER_GATE_IDS for g in failed_gates) else []))


def sentence_repair_appendix(prior_draft: str, repair_block: str, feedback: str, length_rule: str) -> str:
    return "\n" + SENTENCE_REPAIR_APPENDIX.format(
        prior_draft=prior_draft.strip(), repair_block=repair_block.strip(), feedback=feedback.strip(), length_rule=length_rule
    )


def splice_repaired_sentences(judged: Any, reply: Any, scope: RepairScope, split: Callable[[str], list[str]]) -> Any | None:
    """``judged`` with only the open sentences taken from ``reply``; None when the reply changes none of them."""
    units = text_units(judged.resume_display_text, split, judged.claim_ledger)
    doc = reply.parsed_output or {}
    offered = {str(r.get("sentence") or "").strip(): r for r in doc.get("repaired_sentences") or [] if isinstance(r, dict)}
    if not offered:
        # A writer that returned the whole summary: its sentences count only where the draft's may change.
        whole = text_units(reply.resume_display_text, split, reply.claim_ledger)
        if len(whole) == len(units):
            offered = {u.unit_id: {"text": u.text, "source_fact_ids": list(u.fact_ids)} for u in whole}
    old = {u.unit_id: u for u in units}
    rows: dict[str, dict[str, Any]] = {}
    for uid in scope.open_ids:
        entry = offered.get(uid) or {}
        text = " ".join(str(entry.get("text") or "").split())
        if text and text != old[uid].text:
            facts = [str(f).strip() for f in entry.get("source_fact_ids") or [] if str(f).strip()]
            rows[uid] = {"claim_text": text, "source_fact_ids": facts or list(old[uid].fact_ids)}
    if not rows:
        return None
    text = splice_text(judged.resume_display_text, units, {uid: row["claim_text"] for uid, row in rows.items()})
    if text is None:
        return None
    prior_rows = [dict(r) for r in judged.claim_ledger if isinstance(r, dict)]
    if len(prior_rows) == len(units):
        # One row per sentence, in order: a row that paraphrases its sentence is still that sentence's row.
        for row, unit in zip(prior_rows, units):
            if unit.unit_id in rows and not any(str(row.get("claim_text") or "") in u.text for u in units):
                row["claim_text"] = unit.text
    ledger = splice_ledger(prior_rows, {uid: old[uid].text for uid in rows}, rows)
    parsed = {**(judged.parsed_output or {}), "resume_display_text": text, "claim_ledger": ledger}
    return replace(
        reply,
        raw_output=json.dumps(parsed, ensure_ascii=False),
        parsed_output=parsed,
        resume_display_text=text,
        claim_ledger=ledger,
        parse_error="",
    )


@dataclass
class SentenceRepair:
    split: Callable[[str], list[str]]
    selected_fact_plan: Mapping[str, Any] | None = None
    judged: Any = None
    scope: RepairScope = field(default_factory=RepairScope)
    notes: list[str] = field(default_factory=list)

    @property
    def active(self) -> bool:
        return self.judged is not None and bool(self.scope.open_ids)

    def _units(self) -> list[RepairUnit]:
        return text_units(self.judged.resume_display_text, self.split, self.judged.claim_ledger)

    def start_from(self, turn: Any, x1d_rows: Sequence[Mapping[str, Any]], passes: Callable[[Mapping[str, Any]], bool]) -> dict[str, Any]:
        """Repair ``turn``, the best judged draft; ``passes`` is the section's own pass bar for a judge row."""
        if turn is not self.judged:
            self.notes = []
        self.judged = turn
        self.scope = repair_scope(
            self._units(),
            [{**row, "pass": passes(row)} for row in x1d_rows],
            role_needs=section_role_needs(SECTION_ID, self.selected_fact_plan),
        )
        return self.scope.to_receipt()

    def improves_on_base(self, turn: Any, x1d_rows: Sequence[Mapping[str, Any]], passes: Callable[[Mapping[str, Any]], bool]) -> bool:
        """True when a repaired draft that did not score better is still the one to repair next.

        Its judges found nothing in the sentences the repair changed, and every finding sits in a sentence the
        base draft has word for word. The base then holds those same faults and its own as well, so repairing
        the base again would answer findings already answered and leave the new ones unread.
        """
        if self.judged is None:
            return False
        before = {u.text for u in self._units()}
        units = text_units(turn.resume_display_text, self.split, turn.claim_ledger)
        rows = [{**row, "pass": passes(row)} for row in x1d_rows]
        spans = [str(r["span"]) for r in judge_quoted_failure_spans([r for r in rows if not r["pass"]])]
        held = [units_holding(span, units) for span in spans]
        same = {u.unit_id for u in units if u.text in before}
        return bool(held) and len(same) < len(units) and all(h and set(h) <= same for h in held)

    def block(self) -> str:
        return repair_scope_block(self.scope, self._units(), unit_noun="sentence")

    def apply(self, reply: Any) -> Any | None:
        spliced = splice_repaired_sentences(self.judged, reply, self.scope, self.split)
        if spliced is None:
            self.notes = ["Your last reply changed none of the listed sentences; return each of them revised."]
        return spliced

    def not_used(self, turn: Any, why: str, detail: str) -> None:
        self.notes = [f"Your last repair was not used: {why}. The summary then read: {turn.resume_display_text}", detail]
