"""Source facts shown on an Executive Summary calibration card: the same statements the judge reads.

A card that shows only a fact's ``claim_text`` hides figures the judge's packet states in the same
fact's metrics or source sentences, so a labeler marks supported figures as unsupported. Every card
producer (run closeout, the pool harvester and the rebalance command) builds its excerpts here.
"""
from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
import json
from pathlib import Path
import re
from typing import Any

# Notes to the writer or judge that sit in a fact's raw chunk (they name internal graph ids).
_INTERNAL_NOTE_RE = re.compile(r"\b[a-z]+(?:_[a-z]+)+\b")
# Such a note can still quote a verified result the judge reads: "(e.g., ... sustaining 99.9% uptime)".
_NOTE_EXAMPLE_RE = re.compile(r"\(e\.g\.,\s*(.+?)\)(?:\s+paired|[.\s]*$)")
# Chunk wording around a fact, not part of it: a run-on "delivering <result>" and an inventory preface.
_RUN_ON_RE = re.compile(r"(?<=[.!?])\s+(?=delivering\b)")
_INVENTORY_PREFACE_RE = re.compile(r"^(?:\w+ )?graph evidence supports (?:an? )?", re.IGNORECASE)
_FIGURE_RE = re.compile(r"\$?\d[\d,]*(?:\.\d+)?\s?(?:[MBK]\b|%|\+)*")
_WORD_RE = re.compile(r"[a-z0-9]+")
# A sentence that adds no figure and whose words are nearly all on the card already is a restatement.
RESTATEMENT_WORD_OVERLAP = 0.7
# The studio shows the mandate inside the card's prompt, which the pool checks cap at 280 characters.
MAX_MANDATE_CHARS = 150


def claim_key(text: str) -> str:
    """Case, punctuation and spacing-insensitive form used to match a card excerpt to a saved fact."""
    return " ".join(_WORD_RE.findall(str(text or "").lower()))


def _figures(text: str) -> set[str]:
    return {re.sub(r"\s", "", m).rstrip(",") for m in _FIGURE_RE.findall(text)}


def _adds_nothing(sentence: str, shown: Sequence[str]) -> bool:
    shown_text = " ".join(shown)
    if not _figures(sentence) <= _figures(shown_text):
        return False
    words = {w for w in _WORD_RE.findall(sentence.lower()) if len(w) > 3}
    return not words or len(words & set(_WORD_RE.findall(shown_text.lower()))) / len(words) >= RESTATEMENT_WORD_OVERLAP


def _readable(sentence: str) -> str:
    """The sentence without its preface; for an internal note, only the verified result it quotes ('' if none)."""
    if _INTERNAL_NOTE_RE.search(sentence):
        example = _NOTE_EXAMPLE_RE.search(sentence)
        sentence = example.group(1) if example and not _INTERNAL_NOTE_RE.search(example.group(1)) else ""
    return _INVENTORY_PREFACE_RE.sub("", sentence.strip(" \";"))


def _without_claim(sentence: str, claim: str) -> str:
    """A raw chunk often runs the claim straight into the context that follows it; keep the context."""
    claim = claim.rstrip(".")
    return sentence[len(claim):].lstrip(" .,;") if claim and sentence.startswith(claim) else sentence


def full_fact_excerpt(fact: Mapping[str, Any], *, lead: str = "") -> str:
    """``lead`` (default: the fact's claim) followed by each judge-visible sentence that adds to it."""
    from apps_rg.runtime.judges.judge_evidence_statements import is_capability_label, judge_evidence_statements

    claim = str(fact.get("claim_text") or "").strip()
    lead = str(lead or claim).strip()
    # The employer is the excerpt's source label, and the claim is the lead: neither is a new statement.
    row = {k: v for k, v in fact.items() if k not in {"employer", "source_employment", "claim_text"}}
    extra: list[str] = []
    for statement in judge_evidence_statements([row]):
        if is_capability_label(statement):
            continue
        for sentence in _RUN_ON_RE.split(statement.text.strip(" \";")):
            text = _readable(_without_claim(sentence, claim))
            if text and not _adds_nothing(text, [lead, *extra]):
                extra.append(text[0].upper() + text[1:])
    for text in list(extra):  # a later, fuller sentence can make an earlier one a restatement
        rest = [lead, *(e for e in extra if e is not text)]
        if _adds_nothing(text, rest):
            extra.remove(text)
    return " ".join(s if s.endswith((".", "!", "?")) else f"{s}." for s in (lead, *extra) if s)


def packet_facts(judge_packet: Mapping[str, Any]) -> list[Mapping[str, Any]]:
    """The fact rows of a judge packet (a list, or a mapping with a ``facts`` list)."""
    raw = judge_packet.get("allowed_fact_packet")
    if isinstance(raw, Mapping):
        raw = raw.get("facts")
    return [f for f in raw if isinstance(f, Mapping)] if isinstance(raw, list) else []


def excerpts_from_facts(facts: Iterable[Mapping[str, Any]]) -> list[dict[str, str]]:
    """One excerpt per distinct claim, with every supporting statement the judge reads for it."""
    excerpts: list[dict[str, str]] = []
    seen: set[str] = set()
    for fact in facts:
        key = claim_key(str(fact.get("claim_text") or ""))
        if not key or key in seen:
            continue
        seen.add(key)
        employer = str(fact.get("employer") or fact.get("source_employment") or "Base Resume").strip()
        excerpts.append({"source": f"resume_engine:{employer}", "date": "", "excerpt": full_fact_excerpt(fact)})
    return excerpts


def excerpts_from_judge_packet(judge_packet: Mapping[str, Any]) -> list[dict[str, str]]:
    return excerpts_from_facts(packet_facts(judge_packet))


def role_asks_from_judge_packet(judge_packet: Mapping[str, Any]) -> str:
    """The posting's asks this summary is graded on, as whole phrases that fit a card's prompt ('' when none)."""
    mandate = ""
    for need in judge_packet.get("section_role_needs") or ():
        for part in (need.get("answered_part") or ()) if isinstance(need, Mapping) else ():
            phrase = str(part).strip().rstrip(".")
            longer = f"{mandate}; {phrase}" if mandate else phrase
            if phrase and phrase not in mandate and len(longer) <= MAX_MANDATE_CHARS:
                mandate = longer
    return mandate


class SavedFacts:
    """Full fact rows from saved runs and the career inventory, looked up for a card that lost them."""

    def __init__(self, saved_run_dirs: Iterable[Path], inventory_dir: Path) -> None:
        self._by_summary: dict[str, list[Mapping[str, Any]]] = {}
        self._by_claim: dict[str, Mapping[str, Any]] = {}
        packets = {p.resolve() for d in saved_run_dirs if Path(d).is_dir() for p in Path(d).rglob("judge_packet.json")}
        for path in sorted(packets, key=lambda p: (p.stat().st_mtime, str(p)), reverse=True):
            display = path.with_name("resume_display_text.txt")
            if "executive_summary" not in path.parts or not display.is_file():
                continue
            facts = packet_facts(json.loads(path.read_text(encoding="utf-8")))
            if facts:
                self._by_summary.setdefault(claim_key(display.read_text(encoding="utf-8")), facts)
            for fact in facts:
                self._by_claim.setdefault(claim_key(str(fact.get("claim_text") or "")), fact)
        for path in sorted(Path(inventory_dir).glob("*_role_episode_bundles.json")):
            self._add_inventory(json.loads(path.read_text(encoding="utf-8")))

    def _add_inventory(self, doc: Mapping[str, Any]) -> None:
        outcomes = doc.get("metric_outcome_nodes") or {}
        for bundle in doc.get("bundles") or ():
            linked = [outcomes.get(m) or {} for m in bundle.get("linked_metric_outcome_ids") or ()]
            fact = {
                "employer": bundle.get("employer"),
                "claim_text": bundle.get("claim_text"),
                "claim_outcome": bundle.get("claim_outcome"),
                "metric_outcomes": [str(o.get("claim_text") or "") for o in linked],
            }
            self._by_claim.setdefault(claim_key(str(bundle.get("claim_text") or "")), fact)

    def full_excerpts(self, item: Mapping[str, Any]) -> list[dict[str, str]] | None:
        """The card's excerpts with full source statements; None when any of its facts cannot be found."""
        facts = self._by_summary.get(claim_key(str(item.get("core_answer_text") or "")))
        if facts:
            return excerpts_from_facts(facts)
        out: list[dict[str, str]] = []
        for row in item.get("source_evidence_excerpts") or ():
            lead = str(row.get("excerpt") or "").strip()
            key = claim_key(lead)
            # An older card may append the fact's metric to its claim, so the claim is a prefix.
            match = max((c for c in self._by_claim if c and f"{key} ".startswith(f"{c} ")), key=len, default="")
            if not match:
                return None
            out.append({**row, "excerpt": full_fact_excerpt(self._by_claim[match], lead=lead)})
        return out or None
