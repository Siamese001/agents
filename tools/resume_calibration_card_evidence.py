"""Source facts shown on an Executive Summary calibration card: the same statements the judge reads.

A card that shows only a fact's ``claim_text`` hides figures the judge's packet states in the same
fact's metrics or source sentences, so a labeler marks supported figures as unsupported. Every card
producer (run closeout, the pool harvester, and the rebalance and refresh commands) builds its
excerpts here, and tracked cards show each fact in today's career wording, never a saved run's.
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
_RUN_ON_RE = re.compile(r"(?<=[.!?])\s+(?=[a-z]+ing\b)")
_RESULT_LEAD_IN = "delivering"
_INVENTORY_PREFACE_RE = re.compile(r"^(?:\w+ )?graph evidence supports (?:an? )?", re.IGNORECASE)
_FIGURE_RE = re.compile(r"\$?\d[\d,]*(?:\.\d+)?\s?(?:[MBK]\b|%|\+)*")
_WORD_RE = re.compile(r"[a-z0-9]+")
# A sentence that adds no figure and whose words are nearly all on the card already is a restatement.
RESTATEMENT_WORD_OVERLAP = 0.7
# The studio shows the mandate inside the card's prompt, which the pool checks cap at 280 characters.
MAX_MANDATE_CHARS = 150
_SENTENCE_RE = re.compile(r"(?<=[.!?;])\s+")
# Career data files, under the resume engine's root.
BUNDLES_REL = Path("src/apps_rg/fact_inventory")
LEDGER_REL = Path("artifacts/apps_rg/fact_inventory/master_candidate_skills_fact_ledger_20260518T1100Z.json")


def claim_key(text: str) -> str:
    """Case, punctuation and spacing-insensitive form used to match a card excerpt to a saved fact."""
    return " ".join(_WORD_RE.findall(str(text or "").lower()))


def _figures(text: str) -> set[str]:
    return {re.sub(r"\s", "", m).rstrip(",") for m in _FIGURE_RE.findall(text)}


def _adds_nothing(sentence: str, shown: Sequence[str]) -> bool:
    shown_text = " ".join(shown)
    if not _figures(sentence) <= _figures(shown_text):
        return False
    words = {w for w in _WORD_RE.findall(sentence.lower()) if len(w) > 3 and w != _RESULT_LEAD_IN}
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


def full_fact_excerpt(fact: Mapping[str, Any]) -> str:
    """The fact's claim followed by each judge-visible sentence that adds to it."""
    from apps_rg.runtime.judges.judge_evidence_statements import is_capability_label, judge_evidence_statements

    claim = str(fact.get("claim_text") or "").strip()
    # The employer is the excerpt's source label, and the claim leads it: neither is a new statement.
    row = {k: v for k, v in fact.items() if k not in {"employer", "source_employment", "claim_text"}}
    extra: list[str] = []
    for statement in judge_evidence_statements([row]):
        if is_capability_label(statement):
            continue
        for sentence in _RUN_ON_RE.split(statement.text.strip(" \";")):
            text = _readable(_without_claim(sentence, claim))
            if text and not _adds_nothing(text, [claim, *extra]):
                extra.append(text[0].upper() + text[1:])
    for text in list(extra):  # a later, fuller sentence can make an earlier one a restatement
        rest = [claim, *(e for e in extra if e is not text)]
        if _adds_nothing(text, rest):
            extra.remove(text)
    return " ".join(s if s.endswith((".", "!", "?")) else f"{s}." for s in (claim, *extra) if s)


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


def _fact_id(fact: Mapping[str, Any]) -> str:
    return str(fact.get("role_episode_bundle_id") or fact.get("fact_id") or fact.get("candidate_fact_id") or "")


class CareerData:
    """Today's career facts by id: the only wording a card may show as source evidence.

    A saved run keeps the wording of its day, and the operator later holds or corrects some of it. A
    card therefore takes from a saved run only which facts and results it used, and their text from here.
    """

    def __init__(self, resume_root: Path) -> None:
        self._root = Path(resume_root)
        self._bundles: dict[str, Mapping[str, Any]] = {}
        self._metrics: dict[str, Mapping[str, Any]] = {}  # approved results only
        for path in sorted((self._root / BUNDLES_REL).glob("*_role_episode_bundles.json")):
            doc = json.loads(path.read_text(encoding="utf-8"))
            self._bundles.update({str(b["role_episode_bundle_id"]): b for b in doc.get("bundles") or ()})
            nodes = doc.get("metric_outcome_nodes") or {}
            self._metrics.update({k: m for k, m in nodes.items() if m.get("approved") is True and m.get("metric")})
        ledger = json.loads((self._root / LEDGER_REL).read_text(encoding="utf-8"))
        self._ledger = {str(f["candidate_fact_id"]): f for f in ledger["candidate_facts"]}
        self.id_by_claim = {
            claim_key(str(row.get("claim_text") or "")): fact_id
            for fact_id, row in [*self._ledger.items(), *self._bundles.items()]
        }

    def fact(self, fact_id: str, metric_ids: Iterable[str] | None = None) -> dict[str, Any] | None:
        """The fact as a judge reads it today, with the named approved results (default: all it owns)."""
        from apps_rg.runtime.c0.c0_fact_anchor import resolve_raw_chunk_text
        from apps_rg.runtime.judges.executive_summary_judge_packet import enrich_allowed_fact_packet_for_judges

        if row := self._ledger.get(fact_id):
            return {
                "fact_id": fact_id,
                "employer": row.get("company"),
                "claim_text": row.get("claim_text"),
                "proof_text": row.get("proof_text"),
            }
        bundle = self._bundles.get(fact_id)
        if bundle is None:
            return None
        if metric_ids is None:
            linked = bundle.get("linked_metric_outcome_ids") or ()
            metric_ids = [m for m in linked if fact_id in (self._metrics.get(m, {}).get("bundle_bindings") or ())]
        fact = {
            "fact_id": fact_id,
            "role_episode_bundle_id": fact_id,
            "employer": bundle.get("employer"),
            "claim_text": bundle.get("claim_text"),
            "linked_source_fact_ids": list(bundle.get("linked_source_fact_ids") or ()),
            "metric_values": [str(self._metrics[m]["metric"]) for m in metric_ids if m in self._metrics],
        }
        fact["raw_chunk"] = resolve_raw_chunk_text(fact, repo_root=self._root)
        return enrich_allowed_fact_packet_for_judges([fact])[0]

    def _stated(self) -> str:
        texts = [str(m["metric"]) for m in self._metrics.values()]
        for fact_id in (*self._ledger, *self._bundles):
            row = self.fact(fact_id) or {}
            texts += [str(row.get(k) or "") for k in ("claim_text", "proof_text", "raw_chunk", "display_override_text")]
        return " | ".join(f" {claim_key(text)} " for text in texts)

    def sentences_not_stated(self, items: Iterable[Mapping[str, Any]]) -> dict[str, list[str]]:
        """Per card, each evidence sentence that today's career data does not state."""
        stated: str = self._stated()
        found: dict[str, list[str]] = {}
        for item in items:
            for row in item.get("source_evidence_excerpts") or ():
                for sentence in _SENTENCE_RE.split(str(row.get("excerpt") or "")):
                    key = claim_key(sentence).removeprefix(f"{_RESULT_LEAD_IN} ")
                    if f" {key} " not in stated:
                        found.setdefault(str(item.get("case_id") or ""), []).append(sentence)
        return found


class SavedFacts:
    """Which facts each summary was written from, taken from saved runs and shown in today's wording."""

    def __init__(
        self,
        saved_run_dirs: Iterable[Path],
        career: CareerData,
        hand_reviewed: Iterable[Mapping[str, Any]] = (),
    ) -> None:
        """``hand_reviewed``: cards older than any saved run, each naming its ``source_fact_ids``."""
        self._career = career
        self._id_by_claim = dict(career.id_by_claim)
        self._by_summary: dict[str, list[tuple[str, list[str] | None]]] = {}
        packets = {p.resolve() for d in saved_run_dirs if Path(d).is_dir() for p in Path(d).rglob("judge_packet.json")}
        for path in sorted(packets, key=lambda p: (p.stat().st_mtime, str(p)), reverse=True):
            display = path.with_name("resume_display_text.txt")
            if "executive_summary" not in path.parts or not display.is_file():
                continue
            facts = packet_facts(json.loads(path.read_text(encoding="utf-8")))
            if facts:
                used = [(_fact_id(f), [str(m) for m in f.get("selected_metric_ids") or ()]) for f in facts]
                self._by_summary.setdefault(claim_key(display.read_text(encoding="utf-8")), used)
            for fact in facts:
                self._id_by_claim.setdefault(claim_key(str(fact.get("claim_text") or "")), _fact_id(fact))
        for card in hand_reviewed:
            if ids := card.get("source_fact_ids"):
                self._by_summary[claim_key(str(card.get("core_answer_text") or ""))] = [(str(i), None) for i in ids]

    def full_excerpts(self, item: Mapping[str, Any]) -> list[dict[str, str]] | None:
        """The card's facts in today's wording; None when any of them cannot be found."""
        used = self._by_summary.get(claim_key(str(item.get("core_answer_text") or "")))
        if used is None:
            used = []
            for row in item.get("source_evidence_excerpts") or ():
                key = claim_key(str(row.get("excerpt") or ""))
                # An excerpt opens with its fact's claim, so the claim is a prefix.
                claim = max((c for c in self._id_by_claim if c and f"{key} ".startswith(f"{c} ")), key=len, default="")
                used.append((self._id_by_claim.get(claim, ""), None))
        facts = [self._career.fact(fact_id, metric_ids) for fact_id, metric_ids in used]
        return excerpts_from_facts(facts) or None if all(facts) else None
