"""The allowed-fact packet a role-episode section's judges read, built once for writer and judge.

The X1D judges of a role-episode lane (bullets and narrative) read the selected plan's fact rows with
their full raw chunks, the role header, and the verified role-scope evidence; ``attach_episode_evidence``
adds each bundle's scope signals, operating context and bound skill phrases. The writer prompt renders
the same packet (``judge_evidence_block``), so the writer is shown every statement it is graded on.
"""
from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from apps_rg.runtime.contracts.prompt_validator_vocab_ssot import role_scope_judge_evidence


def role_episode_judge_fact_packet(
    selected_fact_plan: Mapping[str, Any] | None,
    allowed_fact_ids: list[str],
    role_header: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    sfp = selected_fact_plan if isinstance(selected_fact_plan, Mapping) else {}
    plan_facts = [
        {
            "fact_id": f.get("fact_id"),
            "role_episode_bundle_id": f.get("role_episode_bundle_id"),
            "claim_text": f.get("claim_text"),
            "domain": f.get("domain"),
            "allowed_graph_evidence_ids": f.get("allowed_graph_evidence_ids"),
            "raw_chunk": str(f.get("raw_chunk") or ""),
        }
        for f in list(sfp.get("facts") or [])
        if isinstance(f, Mapping)
    ]
    # The verified words naming each group the role led or worked across.
    role_scope_evidence = role_scope_judge_evidence(dict(sfp))
    return {
        "allowed_fact_ids": list(allowed_fact_ids),
        "facts": plan_facts,
        **({"role_header": dict(role_header)} if isinstance(role_header, Mapping) else {}),
        **({"role_scope_evidence": role_scope_evidence} if role_scope_evidence else {}),
    }


__all__ = ["role_episode_judge_fact_packet"]
