"""The research brief's numbered source facts, read by the plan as asks ranked below the posting's.

The plan targets the job posting (``mandate_routing_engine.plan_targeting_text``). The research brief
may add priorities, but only through its numbered source facts: sentences research copied word for
word from a cited web page (``apps_research`` prints them in the brief unchanged and records them in
the brief record's ``apps_rg_targeting_brief_sidecar.facts_shown``). The brief's advice lines, plain
meanings and other prose are never read here, so rewording them cannot move the plan.

Ranking rules:

- A fact adds only priorities the posting does not already state: its words that the posting also
  uses are left out, so it never counts twice what the posting asks.
- A fact's raise is capped below one posting target term (``FACT_ASK_BONUS_CAP`` < 1.0), so a
  candidate answering a posting ask is never displaced by one answering only a fact.
- Stems common across the section's candidate pool are left out of every ask (document frequency,
  ``FACT_ASK_COMMON_STEM_SHARE``): they name the domain, not a priority.
- A fact raises a pick only when the pick's delivered work shares at least ``FACT_ASK_MIN_SHARED_STEMS``
  of the fact's words and the pick's own name carries one of them; the raise counts only words that the pick's own delivered-work statements (its root's
  claim text, action, scope and outcome) also state. A capability label (a skill name, a scope
  signal) names a capability; it is not proof of delivered work and cannot carry a fact ask alone.
- Denied clauses are cut from each fact as they are from the posting. A record with no such facts
  contributes nothing; the run's brief-usability gate still stops a run whose brief is empty or
  blocked before any plan is built.

Words are compared on their first ``FACT_ASK_STEM_LEN`` letters, the stem length the fact anchors use,
so "escalate" meets "escalation" and "approval" meets "approved".
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping, Sequence

from apps_rg.runtime.c0.jd_requirement_ids import normalized_requirement_text
from apps_rg.runtime.c0.mandate_routing_engine import affirmed_job_text
from apps_rg.runtime.contracts.stopword_vocab_ssot import TOKEN_OVERLAP_STOPWORDS

BRIEF_RECORD_FILENAME = "company_brief.json"
RESEARCH_BRIDGE_RESPONSE_FILENAME = "research_bridge_response.json"
FACT_ASK_STEM_LEN = 6
FACT_ASK_MIN_WORD_LEN = 4
FACT_ASK_WEIGHT_PER_STEM = 0.3
# One shared word ("data", "model") is chance overlap; an ask a pick answers shares at least two.
FACT_ASK_MIN_SHARED_STEMS = 2
# A stem that at least this share of the section's candidates carry ("data", "model") names the
# domain, not an ask: it would raise most of the pool alike, so it is left out of every fact's ask.
FACT_ASK_COMMON_STEM_SHARE = 0.10
# Below one posting target term (1.0 in score_domain_aware_target_alignment): a fact adds a
# priority, it never outranks a candidate for a term the posting states.
FACT_ASK_BONUS_CAP = 0.9
BRIEF_FACT_ASK_SCHEMA = "apps_rg.brief_source_fact_asks.v1"


@dataclass(frozen=True)
class BriefSourceFact:
    """One numbered fact of the research brief, in its source's words, with the page it came from."""

    fact_id: int
    text: str
    url: str

    def as_dict(self) -> dict[str, Any]:
        return {"fact_id": self.fact_id, "text": self.text, "url": self.url}


def _sidecar(record: Mapping[str, Any]) -> Mapping[str, Any]:
    """The targeting-brief sidecar of a company brief record, wherever the record nests it."""
    fec = record.get("fec_run_context") if isinstance(record.get("fec_run_context"), Mapping) else {}
    for holder in (
        (fec or {}).get("company_brief"),
        record.get("company_brief"),
        record,
    ):
        if isinstance(holder, Mapping):
            sidecar = holder.get("apps_rg_targeting_brief_sidecar")
            if isinstance(sidecar, Mapping):
                return sidecar
    return {}


def brief_source_facts_from_record(record: Any) -> tuple[BriefSourceFact, ...]:
    """The numbered source facts of a company brief record: each with a cited web page, denied clauses cut."""
    if not isinstance(record, Mapping):
        return ()
    shown = _sidecar(record).get("facts_shown")
    facts: dict[int, BriefSourceFact] = {}
    for row in shown if isinstance(shown, (list, tuple)) else ():
        if not isinstance(row, Mapping):
            continue
        url = str(row.get("url") or "").strip()
        if not url.lower().startswith(("http://", "https://")):
            continue
        try:
            fact_id = int(row.get("fact_id"))
        except (TypeError, ValueError):
            continue
        affirmed, _cut = affirmed_job_text(str(row.get("text") or ""))
        text = " ".join(affirmed.split())
        if text and fact_id not in facts:
            facts[fact_id] = BriefSourceFact(fact_id, text, url)
    return tuple(facts[k] for k in sorted(facts))


def load_brief_source_facts(run_dir: Path) -> tuple[BriefSourceFact, ...]:
    """The brief source facts of a run: the brief record of the research run its bridge response names."""
    run_dir = Path(run_dir)
    try:
        response = json.loads((run_dir / RESEARCH_BRIDGE_RESPONSE_FILENAME).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return ()
    artifact_dir = str((response or {}).get("research_artifact_dir") or "").strip() if isinstance(response, Mapping) else ""
    if not artifact_dir:
        return ()
    for candidate in (run_dir / "apps_research" / "runs" / Path(artifact_dir).name, Path(artifact_dir)):
        path = candidate / BRIEF_RECORD_FILENAME
        try:
            record = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        return brief_source_facts_from_record(record)
    return ()


def coerce_brief_source_facts(values: Sequence[Any] | None) -> tuple[BriefSourceFact, ...]:
    """Facts given as ``BriefSourceFact`` or as their dicts, ordered by fact id."""
    out: dict[int, BriefSourceFact] = {}
    for value in values or ():
        if isinstance(value, BriefSourceFact):
            out.setdefault(value.fact_id, value)
        elif isinstance(value, Mapping):
            for fact in brief_source_facts_from_record({"apps_rg_targeting_brief_sidecar": {"facts_shown": [value]}}):
                out.setdefault(fact.fact_id, fact)
    return tuple(out[k] for k in sorted(out))


def brief_source_facts_digest(facts: Sequence[BriefSourceFact]) -> str:
    """sha256 of the facts the plan read (empty when it read none)."""
    if not facts:
        return ""
    payload = json.dumps([f.as_dict() for f in facts], sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _stems(text: str) -> frozenset[str]:
    words = normalized_requirement_text(str(text or "")).split()
    return frozenset(
        w[:FACT_ASK_STEM_LEN]
        for w in words
        if len(w) >= FACT_ASK_MIN_WORD_LEN and w not in TOKEN_OVERLAP_STOPWORDS and w.isalpha()
    )


@dataclass(frozen=True)
class FactAskRaise:
    """How far one fact raised one pick, and through which shared stems."""

    fact_id: int
    bonus: float
    stems: tuple[str, ...]

    def as_dict(self) -> dict[str, Any]:
        return {"fact_id": self.fact_id, "bonus": self.bonus, "stems": list(self.stems)}


class BriefFactAsks:
    """The brief's facts as asks, each holding only the stems the posting does not already state."""

    def __init__(
        self, facts: Sequence[BriefSourceFact], posting_text: str, candidate_texts: Sequence[str] = ()
    ) -> None:
        posting = _stems(posting_text)
        self.facts = tuple(facts)
        self.common_stems = common_stems(candidate_texts)
        self._asks = tuple((f.fact_id, _stems(f.text) - posting - self.common_stems) for f in self.facts)

    def __bool__(self) -> bool:
        return any(stems for _fid, stems in self._asks)

    def raise_for(self, candidate_text: str, delivered_text: str) -> FactAskRaise | None:
        """The strongest raise any fact gives a pick. The pick's delivered work must state the ask
        (at least ``FACT_ASK_MIN_SHARED_STEMS`` of the fact's stems) and the pick's own words must
        carry one of those stems. Ties go to the lower fact id."""
        if not self:
            return None
        delivered = _stems(delivered_text)
        named = _stems(candidate_text)
        best: FactAskRaise | None = None
        for fact_id, stems in self._asks:
            stated = stems & delivered
            if len(stated) < FACT_ASK_MIN_SHARED_STEMS or not (stated & named):
                continue
            shared = tuple(sorted(stated))
            bonus = round(min(FACT_ASK_BONUS_CAP, FACT_ASK_WEIGHT_PER_STEM * len(shared)), 6)
            if best is None or bonus > best.bonus:
                best = FactAskRaise(fact_id, bonus, shared)
        return best


def common_stems(candidate_texts: Sequence[str]) -> frozenset[str]:
    """Stems carried by at least ``FACT_ASK_COMMON_STEM_SHARE`` of the candidates (none for an empty pool)."""
    docs = [_stems(t) for t in candidate_texts if str(t or "").strip()]
    if not docs:
        return frozenset()
    counts: dict[str, int] = {}
    for doc in docs:
        for stem in doc:
            counts[stem] = counts.get(stem, 0) + 1
    floor = FACT_ASK_COMMON_STEM_SHARE * len(docs)
    return frozenset(stem for stem, n in counts.items() if n >= floor)


def delivered_work_text(bundle: Mapping[str, Any]) -> str:
    """A root's delivered-work statements: its claim and the claim's action, scope and outcome."""
    return " ".join(
        str(bundle.get(key) or "") for key in ("claim_text", "claim_action", "claim_scope", "claim_outcome")
    )


__all__ = [
    "BRIEF_FACT_ASK_SCHEMA",
    "BriefFactAsks",
    "BriefSourceFact",
    "FACT_ASK_BONUS_CAP",
    "FactAskRaise",
    "brief_source_facts_digest",
    "common_stems",
    "brief_source_facts_from_record",
    "coerce_brief_source_facts",
    "delivered_work_text",
    "load_brief_source_facts",
]
