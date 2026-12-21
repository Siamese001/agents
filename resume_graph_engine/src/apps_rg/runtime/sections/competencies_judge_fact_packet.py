"""The allowed-fact packet the competencies judges read, built once for writer and judge.

The plan's fact rows with their full chunks, then every allowed fact, rendered category skill and
competency-bundle source fact hydrated from the inventory. The lane builds it for the judges from the
rendered categories; the writer prompt builds it before drafting from the allocation alone
(``competencies=()``: every bundle, a superset of what any draft renders) and renders it word for word.
"""
from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from typing import Any

from apps_rg.runtime.c0.c0_fact_anchor import hydrate_judge_allowed_fact_packet_rows
from apps_rg.runtime.sections.competencies_lane_defaults import REPO_ROOT


def competencies_judge_fact_packet(
    *,
    plan_facts: Sequence[Mapping[str, Any]],
    allowed_fact_ids: Iterable[str],
    competencies: Sequence[Mapping[str, Any]] = (),
    proof_pool_metadata: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    allowed_fact_ids = {str(x) for x in allowed_fact_ids or ()}
    proof_pool_metadata = proof_pool_metadata if isinstance(proof_pool_metadata, Mapping) else {}
    comp_plan_facts = list(plan_facts or [])
    comp_base_facts = [
        {
            "fact_id": f.get("fact_id"),
            "role_episode_bundle_id": f.get("role_episode_bundle_id"),
            "claim_text": f.get("claim_text"),
            "domain": f.get("domain"),
            "allowed_graph_evidence_ids": f.get("allowed_graph_evidence_ids"),
            "raw_chunk": str(f.get("raw_chunk") or ""),
        }
        for f in comp_plan_facts
        if isinstance(f, dict)
    ]
    comp_target_ids: list[str] = []
    rendered_bundle_ids = {
        str(cat.get("competency_bundle_id") or "").strip()
        for cat in competencies
        if isinstance(cat, dict) and str(cat.get("competency_bundle_id") or "").strip()
    }
    for cat in competencies:
        if not isinstance(cat, dict):
            continue
        for sid in cat.get("graph_skill_node_ids") or []:
            s = str(sid or "").strip()
            if s and (not allowed_fact_ids or s in allowed_fact_ids) and s not in comp_target_ids:
                comp_target_ids.append(s)
        for sfid in cat.get("source_fact_ids") or []:
            s = str(sfid or "").strip()
            if s and (not allowed_fact_ids or s in allowed_fact_ids) and s not in comp_target_ids:
                comp_target_ids.append(s)
    for x in sorted(str(v) for v in allowed_fact_ids if str(v).strip()):
        if x not in comp_target_ids:
            comp_target_ids.append(x)
    for bundle in proof_pool_metadata.get("competency_capability_bundles") or []:
        if not isinstance(bundle, dict):
            continue
        bid = str(bundle.get("competency_bundle_id") or "").strip()
        if rendered_bundle_ids and bid and bid not in rendered_bundle_ids:
            continue
        for sfid in bundle.get("linked_source_fact_ids") or []:
            s = str(sfid or "").strip()
            if s and (not allowed_fact_ids or s in allowed_fact_ids) and s not in comp_target_ids:
                comp_target_ids.append(s)
    has_explicit_bundles_in_allowed = any(
        str(x).strip().startswith("reb_") for x in (allowed_fact_ids or set())
    )
    comp_hydrated_facts = hydrate_judge_allowed_fact_packet_rows(
        existing_facts=comp_base_facts,
        target_ids=comp_target_ids,
        repo_root=REPO_ROOT,
        compact_schema=True,
        include_backing_bundles=not has_explicit_bundles_in_allowed,
        max_backing_bundles_per_id=0 if has_explicit_bundles_in_allowed else 1,
        max_total_backing_bundles=0 if has_explicit_bundles_in_allowed else 8,
    )
    return {
        "allowed_fact_ids": sorted(
            {
                *(str(x) for x in allowed_fact_ids if str(x).strip()),
                *(
                    str(row.get("fact_id") or "").strip()
                    for row in comp_hydrated_facts
                    if isinstance(row, dict) and str(row.get("fact_id") or "").strip()
                ),
            }
        ),
        "facts": comp_hydrated_facts,
    }


__all__ = ["competencies_judge_fact_packet"]
