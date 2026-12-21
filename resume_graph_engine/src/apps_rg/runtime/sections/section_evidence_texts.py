"""The verified texts one section was built from: its plan fact rows and the evidence its plan and claims cite.

A section plan carries verified evidence in several shapes: fact rows (``facts``), allocation rows with
their proof text, and ids of approved metric outcome nodes (``metric_*``) and role-episode bundles
(``reb_*``) named anywhere in the plan or the claim ledger. ``section_evidence_texts`` reads all of them
as ``(source id, text)`` pairs, in trust order. A bundle's ``claim_outcome`` is read only when it states
a result (``business_outcome_proof_text``), never when it is writing guidance.
"""
from __future__ import annotations

from collections.abc import Callable, Mapping
from typing import Any

# Fact-row fields whose text a section's writer was given.
FACT_TEXT_FIELDS: tuple[str, ...] = ("claim_text", "bullet_proof_text", "metric_raw", "raw_chunk")
# Role-episode bundle fields that state verified evidence (``claim_outcome`` only when it states a result).
BUNDLE_TEXT_FIELDS: tuple[str, ...] = ("claim_text", "claim_action", "claim_scope", "operating_context")
BUNDLE_LIST_FIELDS: tuple[str, ...] = ("executive_scope_signals", "architecture_scope_signals")


def referenced_ids(value: Any, prefixes: tuple[str, ...]) -> list[str]:
    """Every id with one of ``prefixes`` named anywhere in ``value`` (keys and values, nested)."""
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


def fact_row_texts(row: Mapping[str, Any]) -> list[str]:
    anchor = row.get("fact_anchor") if isinstance(row.get("fact_anchor"), Mapping) else {}
    texts = [str(row.get(name) or "") for name in FACT_TEXT_FIELDS]
    texts.append(str(anchor.get("resolved_raw_chunk") or ""))
    texts.extend(str(v) for v in row.get("metric_values") or ())
    return [t for t in texts if t.strip()]


def bundle_texts(bundle: Mapping[str, Any]) -> list[str]:
    from apps_rg.runtime.contracts.prompt_validator_vocab_ssot import business_outcome_proof_text

    texts = [str(bundle.get(name) or "") for name in BUNDLE_TEXT_FIELDS]
    for name in BUNDLE_LIST_FIELDS:
        texts.extend(str(v) for v in bundle.get(name) or ())
    texts.append(business_outcome_proof_text(str(bundle.get("claim_outcome") or "")))
    return [t for t in texts if t.strip()]


def metric_node_texts(node: Mapping[str, Any]) -> list[str]:
    return [str(node.get(name) or "") for name in ("metric", "claim_text") if str(node.get(name) or "").strip()]


def section_evidence_texts(
    selected_fact_plan: Any,
    claim_ledger: Any = None,
    *,
    metric_index: Mapping[str, Mapping[str, Any]] | None = None,
    find_bundle: Callable[[str], Any] | None = None,
) -> list[tuple[str, str]]:
    """(source id, text) for every verified text the section was built from, in trust order."""
    if find_bundle is None:
        from apps_rg.runtime.sections.role_episode_bundle_registry import find_role_episode_bundle as find_bundle
    plan = selected_fact_plan if isinstance(selected_fact_plan, Mapping) else {}
    out: list[tuple[str, str]] = []
    for row in plan.get("facts") or ():
        if isinstance(row, Mapping):
            fid = str(row.get("fact_id") or row.get("candidate_fact_id") or "")
            out.extend((fid, text) for text in fact_row_texts(row))
    for row in plan.get("allocation_assignments") or ():
        if isinstance(row, Mapping) and str(row.get("bullet_proof_text") or "").strip():
            out.append((str(row.get("claim_unit_id") or ""), str(row["bullet_proof_text"])))
    cited = [claim_ledger, plan]
    for mid in referenced_ids(cited, ("metric_",)):
        node = (metric_index or {}).get(mid)
        if node is not None:
            out.extend((mid, text) for text in metric_node_texts(node))
    for bid in referenced_ids(cited, ("reb_",)):
        bundle = find_bundle(bid)
        if isinstance(bundle, Mapping):
            out.extend((bid, text) for text in bundle_texts(bundle))
    return out


__all__ = [
    "bundle_texts",
    "fact_row_texts",
    "metric_node_texts",
    "referenced_ids",
    "section_evidence_texts",
]
