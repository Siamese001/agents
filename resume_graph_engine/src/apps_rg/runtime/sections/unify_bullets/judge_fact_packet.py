"""The allowed-fact packet the Unify bullet judges and the bullet pool selector both read."""
from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import Any


def unify_bullets_judge_fact_packet(
    selected_fact_plan: Mapping[str, Any] | None,
    allowed_fact_ids: Iterable[Any],
) -> dict[str, Any]:
    plan = selected_fact_plan if isinstance(selected_fact_plan, Mapping) else {}
    return {
        "allowed_fact_ids": sorted(str(x) for x in allowed_fact_ids),
        "facts": [
            {
                "fact_id": f.get("fact_id"),
                "role_episode_bundle_id": f.get("role_episode_bundle_id"),
                "claim_text": f.get("claim_text"),
                "domain": f.get("domain"),
                "allowed_graph_evidence_ids": f.get("allowed_graph_evidence_ids"),
                "raw_chunk": str(f.get("raw_chunk") or ""),
            }
            for f in list(plan.get("facts") or [])
            if isinstance(f, Mapping)
        ],
    }


__all__ = ["unify_bullets_judge_fact_packet"]
