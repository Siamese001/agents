"""Every figure a section draft states reaches the coherence judge with the verified words that state it.

Run 44 (a7df330a02c9): the whole-resume coherence packet carried each section's plan fact rows as a
claim and metric values only, and the IBM bullet and narrative plans carry no fact rows at all (they
are keyed by bullet slot, or name role-episode bundles and a scope metric). So the judge was handed a
Unify bullet stating "18 architecture violation patterns" and IBM sections stating $10M, 20%, $1B,
BCBS 239 and 99.9% with no candidate proof for any of them. ``section_figure_evidence`` reads every
figure the section's claims state and finds the verified sentence that states it in what the section
was built from: its plan fact rows, the approved metric outcome nodes and role-episode bundles its plan
and claims cite. ``coherence_packet_unbacked_figures`` is the completeness check: a figure a draft
states that the prompt packet never states.
"""
from __future__ import annotations

import json
import re
from collections.abc import Iterable, Mapping
from typing import Any

# A stated figure: money ("$5M", "$1 billion"), a percentage ("99.9%"), or a count ("18", "20-member").
_FIGURE_RE = re.compile(
    r"(?<![\w.])(\$)?(\d[\d,]*(?:\.\d+)?)(?:\s?(%|percent\b|million\b|billion\b|thousand\b|[mbk]\b))?",
    re.IGNORECASE,
)
_UNIT = {"%": "%", "percent": "%", "million": "m", "billion": "b", "thousand": "k", "m": "m", "b": "b", "k": "k"}
_SENTENCE_BREAK_RE = re.compile(r"(?<=[.;])\s+|\n+|\s\|\s")
# Longest evidence sentence carried per figure (characters).
MAX_FIGURE_EVIDENCE_CHARS = 320
# Fact-row fields whose text a section's writer was given.
_FACT_TEXT_FIELDS = ("claim_text", "bullet_proof_text", "metric_raw", "raw_chunk")
# Role-episode bundle fields that state verified evidence (``claim_outcome`` only when it states a result).
_BUNDLE_TEXT_FIELDS = ("claim_text", "claim_action", "claim_scope", "operating_context")
_BUNDLE_LIST_FIELDS = ("executive_scope_signals", "architecture_scope_signals")


def figure_keys(text: str) -> list[str]:
    """The figures ``text`` states, normalized ("$5M" -> "$5m", "99.9 percent" -> "99.9%", "18")."""
    out: list[str] = []
    for match in _FIGURE_RE.finditer(str(text or "")):
        dollar, number, unit = match.group(1), match.group(2).replace(",", "").rstrip("."), match.group(3)
        unit_key = _UNIT.get(str(unit or "").lower(), "")
        if not dollar and not unit_key and len(number) == 4 and number[:2] in {"19", "20"}:
            continue  # a year, not a figure
        if dollar:
            key = f"${number}{unit_key if unit_key != '%' else ''}"
        elif unit_key == "%":
            key = f"{number}%"
        else:
            key = f"{number}{unit_key}"
        if key not in out:
            out.append(key)
    return out


def _referenced_ids(value: Any, prefixes: tuple[str, ...]) -> list[str]:
    found: list[str] = []
    stack = [value]
    while stack:
        item = stack.pop()
        if isinstance(item, str):
            token = item.strip()
            if token.startswith(prefixes) and " " not in token and token not in found:
                found.append(token)
        elif isinstance(item, Mapping):
            stack.extend(item.keys())
            stack.extend(item.values())
        elif isinstance(item, (list, tuple)):
            stack.extend(item)
    return found


def _fact_row_texts(row: Mapping[str, Any]) -> list[str]:
    anchor = row.get("fact_anchor") if isinstance(row.get("fact_anchor"), Mapping) else {}
    texts = [str(row.get(name) or "") for name in _FACT_TEXT_FIELDS]
    texts.append(str(anchor.get("resolved_raw_chunk") or ""))
    texts.extend(str(v) for v in row.get("metric_values") or ())
    return [t for t in texts if t.strip()]


def _bundle_texts(bundle: Mapping[str, Any]) -> list[str]:
    from apps_rg.runtime.contracts.prompt_validator_vocab_ssot import business_outcome_proof_text

    texts = [str(bundle.get(name) or "") for name in _BUNDLE_TEXT_FIELDS]
    for name in _BUNDLE_LIST_FIELDS:
        texts.extend(str(v) for v in bundle.get(name) or ())
    texts.append(business_outcome_proof_text(str(bundle.get("claim_outcome") or "")))
    return [t for t in texts if t.strip()]


def _metric_texts(node: Mapping[str, Any]) -> list[str]:
    return [str(node.get(name) or "") for name in ("metric", "claim_text") if str(node.get(name) or "").strip()]


def _evidence_texts(
    snapshot: Mapping[str, Any],
    metric_index: Mapping[str, Mapping[str, Any]],
    find_bundle: Any,
) -> list[tuple[str, str]]:
    """(source id, text) for every verified text the section was built from, in trust order."""
    plan = snapshot.get("selected_fact_plan") if isinstance(snapshot.get("selected_fact_plan"), Mapping) else {}
    out: list[tuple[str, str]] = []
    for row in plan.get("facts") or ():
        if isinstance(row, Mapping):
            fid = str(row.get("fact_id") or row.get("candidate_fact_id") or "")
            out.extend((fid, text) for text in _fact_row_texts(row))
    for row in plan.get("allocation_assignments") or ():
        if isinstance(row, Mapping) and str(row.get("bullet_proof_text") or "").strip():
            out.append((str(row.get("claim_unit_id") or ""), str(row["bullet_proof_text"])))
    cited = [snapshot.get("claim_ledger"), plan]
    for mid in _referenced_ids(cited, ("metric_",)):
        node = metric_index.get(mid)
        if node is not None:
            out.extend((mid, text) for text in _metric_texts(node))
    for bid in _referenced_ids(cited, ("reb_",)):
        bundle = find_bundle(bid)
        if isinstance(bundle, Mapping):
            out.extend((bid, text) for text in _bundle_texts(bundle))
    return out


def section_figure_evidence(
    snapshot: Mapping[str, Any],
    stated_texts: Iterable[str],
    metric_index: Mapping[str, Mapping[str, Any]],
    *,
    find_bundle: Any = None,
) -> tuple[list[dict[str, str]], list[str]]:
    """(figure_evidence rows, figures no verified text states) for one section's stated claims."""
    if find_bundle is None:
        from apps_rg.runtime.sections.role_episode_bundle_registry import find_role_episode_bundle as find_bundle
    stated: list[str] = []
    for text in stated_texts:
        stated.extend(key for key in figure_keys(text) if key not in stated)
    if not stated:
        return [], []
    sentences = [
        (source_id, " ".join(part.split()))
        for source_id, text in _evidence_texts(snapshot, metric_index, find_bundle)
        for part in _SENTENCE_BREAK_RE.split(text)
        if part.strip()
    ]
    rows: list[dict[str, str]] = []
    unbacked: list[str] = []
    for figure in stated:
        hit = next(((sid, s) for sid, s in sentences if figure in figure_keys(s)), None)
        if hit is None:
            unbacked.append(figure)
            continue
        rows.append({"figure": figure, "source_id": hit[0], "evidence": hit[1][:MAX_FIGURE_EVIDENCE_CHARS]})
    return rows, unbacked


def coherence_packet_unbacked_figures(evidence_packet: Mapping[str, Any], prompt_packet: Mapping[str, Any]) -> dict[str, list[str]]:
    """Section id -> figures its visible claims state that its prompt-packet section never states."""
    sent = {
        str(sec.get("section_id") or ""): json.dumps(sec, ensure_ascii=False)
        for sec in prompt_packet.get("sections") or ()
        if isinstance(sec, Mapping)
    }
    missing: dict[str, list[str]] = {}
    for sec in evidence_packet.get("sections") or ():
        if not isinstance(sec, Mapping):
            continue
        sid = str(sec.get("section_id") or "")
        sent_figures = set(figure_keys(sent.get(sid, "")))
        stated: list[str] = []
        for claim in sec.get("visible_claims") or ():
            if isinstance(claim, Mapping):
                stated.extend(k for k in figure_keys(str(claim.get("claim_text") or "")) if k not in stated)
        gaps = [figure for figure in stated if figure not in sent_figures]
        if gaps:
            missing[sid] = gaps
    return missing


__all__ = [
    "MAX_FIGURE_EVIDENCE_CHARS",
    "coherence_packet_unbacked_figures",
    "figure_keys",
    "section_figure_evidence",
]
