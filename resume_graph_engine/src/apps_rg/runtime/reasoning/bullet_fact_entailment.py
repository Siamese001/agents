"""Selection-time numeric fact-entailment (W4.3, G15/G17) — deterministic, zero LLM calls.

A pool candidate can cite the correct ``source_fact_id`` while claiming a numeric
magnitude (e.g. "$10M ARR") absent from that fact. The id-level validity filter
(``_selector_valid_bullet_paths``) cannot see this — the drift historically surfaced only
at the X1D judge / X2 wall, after the Claude selector had already merged the candidate.
This module compares each bullet's NUMERIC TOKENS against a per-slot evidence corpus and
lets the selector exclude non-entailed candidates BEFORE pool formatting.

Corpus provenance: strictly ``runtime_payload["selected_fact_plan"]`` (C0-pool facts via
``load_section_proof_for_lane`` — NOT base-resume ``extract_*_employment`` rows) plus the
slot's role-episode-bundle NON-metric text.

Shared-bundle metric-leak restriction (closeout2 evidence): ibm slots bul_ibm_001-003
share ``reb_ibm_technical_presales_gtm``, whose ``linked_metric_outcome_ids``
carry "$10M ARR"-class tokens. Including those bundle metric
fields in every sharing slot's corpus would entail cross-slot metric drift — the exact
failure this filter exists to stop. Metric-magnitude authority is therefore restricted to
the slot's OWN fact ``claim_text`` + ``metric_raw`` + the slot's own mandatory proof (the C0.3
allocation's ``bullet_proof_text``: its quantified metric, or its own role episode's stated
result when the metric is not quantified, which the writer is told to state); bundle text
contributes only the non-metric fields (title, time_window, operating_context, bullet_intent,
scope signals).
Unify needs no equivalent: ``UNIFY_BULLET_SLOT_BUNDLE_MAP`` binds a distinct bundle per
slot (regression-tested).

Exclusion only — bullet text is never rewritten. Fail-open per slot when the corpus is
missing (recorded in the receipt). Kill-switch: ``APPS_RG_SELECTOR_FACT_ENTAILMENT_BYPASS=1``.
"""

from __future__ import annotations

import re
from typing import Any

from apps_rg.runtime.contracts.prompt_validator_vocab_ssot import (
    BULLET_PROOF_BUSINESS_OUTCOME,
    METRIC_PHRASE_MIN_STEM_RATIO,
    experience_bullet_mandatory_proof,
)
from apps_rg.runtime.contracts.metric_lexical_primitives import (
    ENTAILMENT_NORMALIZE_RE as _NORMALIZE_RE,
    ENTAILMENT_NUMERIC_TOKEN_RE as _NUMERIC_TOKEN_RE,
    ENTAILMENT_SCALE_SUFFIXES as _SCALE_SUFFIXES,
    METRIC_STEM_STOPWORDS as _METRIC_STEM_STOPWORDS,
    extract_entailment_numeric_tokens,
    normalize_numeric_token,
)

ENTAILMENT_BYPASS_ENV = "APPS_RG_SELECTOR_FACT_ENTAILMENT_BYPASS"
ENTAILMENT_RECEIPT_FILENAME = "bullet_pool_fact_entailment.json"
ENTAILMENT_REJECTION_REASON = "numeric_token_not_entailed"
CORPUS_SOURCE_LABEL = "selected_fact_plan_c0_pool_facts_plus_bundle_non_metric_text"

# Plain integers below this are list ordinals / small counts, not metric claims.
_MIN_BARE_NUMBER = 10

# Bundle fields admitted into the slot corpus. Deliberately EXCLUDES the metric-bearing
# fields (linked_metric_outcome_ids, held_metrics, excluded_metrics,
# notes) — see shared-bundle metric-leak restriction in the module docstring.
_BUNDLE_NON_METRIC_TEXT_FIELDS = ("title", "time_window", "operating_context", "bullet_intent")
_BUNDLE_NON_METRIC_LIST_FIELDS = ("executive_scope_signals", "architecture_scope_signals")


def extract_numeric_tokens(text: str) -> list[str]:
    """Extract metric-bearing numeric tokens (currency, percent, multiplier, worded scale,
    bare integers >= 10) from ``text`` in document order."""
    return extract_entailment_numeric_tokens(text, min_bare_number=_MIN_BARE_NUMBER)


def _entailment_units_compatible(bullet_unit: str, corpus_unit: str) -> bool:
    """pct<->pct, x<->x, usd<->usd-or-count, count<->any (intentional under-exclusion)."""
    if bullet_unit == "pct":
        return corpus_unit == "pct"
    if bullet_unit == "x":
        return corpus_unit == "x"
    if bullet_unit == "usd":
        return corpus_unit in ("usd", "count")
    return True


def _normalized_token_set(text: str) -> list[tuple[str, str]]:
    out: list[tuple[str, str]] = []
    for raw in extract_numeric_tokens(text):
        norm = normalize_numeric_token(raw)
        if norm is not None and norm not in out:
            out.append(norm)
    return out


def numeric_entailment_check(bullet_text: str, corpus_text: str) -> tuple[bool, list[str]]:
    """Return ``(entailed, missing_tokens)`` for ``bullet_text`` against ``corpus_text``.

    Entailed when every numeric token in the bullet matches a corpus token with the same
    magnitude and a compatible unit. A bullet with no numeric tokens is entailed.
    """
    corpus_norms = _normalized_token_set(corpus_text)
    missing: list[str] = []
    for raw in extract_numeric_tokens(bullet_text):
        norm = normalize_numeric_token(raw)
        if norm is None:
            continue
        magnitude, unit = norm
        entailed = any(
            magnitude == c_mag and _entailment_units_compatible(unit, c_unit)
            for c_mag, c_unit in corpus_norms
        )
        if not entailed and raw not in missing:
            missing.append(raw)
    return (not missing, missing)


def _metric_content_stems(text: str) -> set[str]:
    stems: set[str] = set()
    for m in re.finditer(r"[a-zA-Z][a-zA-Z0-9+-]*", str(text or "").lower()):
        tok = m.group(0).strip("+-")
        if len(tok) < 3 or tok in _METRIC_STEM_STOPWORDS or tok.isdigit():
            continue
        for suffix in ("izations", "ization", "ments", "ment", "ings", "ing", "ed", "es", "s"):
            if len(tok) > len(suffix) + 3 and tok.endswith(suffix):
                tok = tok[: -len(suffix)]
                break
        stems.add(tok)
    return stems


def metric_phrase_entailed_in_text(
    metric: str,
    text: str,
    *,
    min_stem_ratio: float = METRIC_PHRASE_MIN_STEM_RATIO,
    fact_anchor: dict[str, Any] | None = None,
) -> bool:
    """Return True when ``text`` contains ``metric`` verbatim OR entails all numeric
    magnitudes in ``metric`` and at least ``min_stem_ratio`` of ``metric``'s content stems
    (or ``fact_anchor.content_word_stems`` when supplied).
    """
    m_clean = str(metric or "").strip()
    t_clean = str(text or "").strip()
    if not m_clean:
        if isinstance(fact_anchor, dict) and fact_anchor.get("content_word_stems"):
            anchor_stems = {str(s).lower() for s in (fact_anchor.get("content_word_stems") or []) if str(s).strip()}
            t_stems = _metric_content_stems(t_clean)
            matched_a = sum(1 for a in anchor_stems if any(ts.startswith(a) or a.startswith(ts) for ts in t_stems))
            return bool(anchor_stems) and (matched_a / min(len(anchor_stems), 5)) >= min_stem_ratio
        return True
    if not t_clean:
        return False
    if m_clean.casefold() in t_clean.casefold():
        return True
    nums_ok, _ = numeric_entailment_check(m_clean, t_clean)
    if not nums_ok:
        return False
    m_stems = _metric_content_stems(m_clean)
    if not m_stems:
        return True
    t_stems = _metric_content_stems(t_clean)
    matched = sum(1 for ms in m_stems if any(ts == ms or ts.startswith(ms[:5]) or ms.startswith(ts[:5]) for ts in t_stems))
    min_required = min(2, len(m_stems))
    return matched >= min_required and (matched / len(m_stems)) >= min_stem_ratio



def _slot_bundle_lookup_for_lane(section_lane: str) -> tuple[dict[str, str], Any]:
    """Lazy per-lane (slot->bundle map, get_bundle_by_id) — empty map for other lanes."""
    lane = str(section_lane or "").strip().lower()
    if lane == "unify_bullets":
        from apps_rg.runtime.sections.unify_graph_role_episode_registry import get_bundle_by_id
        from apps_rg.runtime.sections.unify_role_episode_evidence import (
            UNIFY_BULLET_SLOT_BUNDLE_MAP,
        )

        return dict(UNIFY_BULLET_SLOT_BUNDLE_MAP), get_bundle_by_id
    if lane == "ibm_bullets":
        from apps_rg.runtime.sections.ibm_graph_role_episode_registry import get_bundle_by_id
        from apps_rg.runtime.sections.ibm_role_episode_evidence import (
            IBM_BULLET_SLOT_BUNDLE_MAP,
        )

        return dict(IBM_BULLET_SLOT_BUNDLE_MAP), get_bundle_by_id
    return {}, None


def _bundle_non_metric_text(bundle: dict[str, Any]) -> str:
    parts: list[str] = []
    for field in _BUNDLE_NON_METRIC_TEXT_FIELDS:
        value = str(bundle.get(field) or "").strip()
        if value:
            parts.append(value)
    for field in _BUNDLE_NON_METRIC_LIST_FIELDS:
        for entry in bundle.get(field) or []:
            value = str(entry or "").strip()
            if value:
                parts.append(value)
    return " ".join(parts)


def _outcome_proof_text(row: Any) -> str:
    """The slot's stated-result proof (a quantified-metric proof is already the row's metric text)."""
    kind, text = experience_bullet_mandatory_proof(row)
    return text if kind == BULLET_PROOF_BUSINESS_OUTCOME else ""


def build_slot_entailment_corpus(
    section_lane: str,
    selected_fact_plan: dict[str, Any] | None,
) -> dict[str, str]:
    """Per-slot entailment corpus keyed by ``fact_id`` (== bullet slot id).

    Corpus per slot = the slot's OWN plan fact ``claim_text`` + ``metric_raw`` and the slot's
    own mandatory proof (the only metric-magnitude authority) + the slot's bundle non-metric
    text. Returns ``{}`` when the plan is absent/malformed (downstream filter fails open).
    """
    plan = selected_fact_plan if isinstance(selected_fact_plan, dict) else {}
    facts = plan.get("facts")
    if not isinstance(facts, list):
        return {}
    bundle_map, get_bundle = _slot_bundle_lookup_for_lane(section_lane)
    alloc_by_slot: dict[str, str] = {}
    for row in (plan.get("allocation_assignments") or plan.get("assignments") or []):
        if isinstance(row, dict):
            cid = str(row.get("claim_unit_id") or "").strip().rsplit(":", 1)[-1]
            mtxt = " ".join(
                str(value or "").strip()
                for value in (
                    *(row.get(k) for k in ("metric_text", "root_claim_text", "root_claim_action")),
                    _outcome_proof_text(row),
                )
                if str(value or "").strip()
            )
            if cid and mtxt:
                alloc_by_slot[cid] = mtxt
    corpus: dict[str, str] = {}
    for fact in facts:
        if not isinstance(fact, dict):
            continue
        slot_id = str(fact.get("fact_id") or "").strip()
        if not slot_id:
            continue
        anchor = fact.get("fact_anchor") if isinstance(fact.get("fact_anchor"), dict) else {}
        parts = [
            str(fact.get("claim_text") or "").strip(),
            str(fact.get("metric_raw") or "").strip(),
            _outcome_proof_text(fact),
            str(anchor.get("resolved_raw_chunk") or fact.get("raw_chunk") or "").strip(),
            " ".join(str(x) for x in (anchor.get("numeric_tokens") or [])),
            alloc_by_slot.get(slot_id, ""),
        ]
        bundle_id = bundle_map.get(slot_id, "")
        if bundle_id and get_bundle is not None:
            try:
                bundle = get_bundle(bundle_id)
            except (OSError, ValueError, KeyError):
                bundle = None
            if isinstance(bundle, dict):
                parts.append(_bundle_non_metric_text(bundle))
        text = " ".join(p for p in parts if p).strip()
        if text:
            corpus[slot_id] = text
    return corpus


__all__ = [
    "CORPUS_SOURCE_LABEL",
    "ENTAILMENT_BYPASS_ENV",
    "ENTAILMENT_RECEIPT_FILENAME",
    "ENTAILMENT_REJECTION_REASON",
    "build_slot_entailment_corpus",
    "extract_numeric_tokens",
    "metric_phrase_entailed_in_text",
    "normalize_numeric_token",
    "numeric_entailment_check",
]
