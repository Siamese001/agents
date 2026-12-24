"""The one fact packet a job intro's writer, its citation check and its judges all read.

An intro may cite its own plan facts, the ids those facts bind, and the finished bullets below it. Each of those
ids has to arrive with the words it stands for. When it did not, the writer cited work its judges had no text for
("led AWS architecture ...", cited to a bullet id with no row) and both refused it as unsupported; another employer's
bullet ids arrived with the text of a different piece of work. So the packet is built once, before the writer is
called: a finished bullet's row is the evidence its own run was written from, and an id that has no text is taken off
the allowed list instead of being offered to the writer.

``attach_episode_evidence`` masks the held figures of every row, for the writer's block and the judges alike.
"""
from __future__ import annotations

from collections.abc import Collection, Mapping, Sequence
from typing import Any

from apps_rg.runtime.judges.judge_evidence_statements import SELECTOR_EVIDENCE_PACKET_KEY, judge_evidence_block

COMPANION_SOURCE_FACTS_KEY = "source_facts"
_ROW_KEYS = ("fact_id", "role_episode_bundle_id", "claim_text", "domain", "allowed_graph_evidence_ids", "raw_chunk")

INTRO_NEEDS_POINTER = (
    "WHAT TO SAY: the FIXED ROLE NEEDS list in this prompt names what this sentence must show, and the statements "
    "below are its only proof. A statement under a finished bullet's id (bul_*) is the evidence that bullet was "
    "written from: name that work only as part of the role's scope and leave its results and figures to the bullet."
)


def companion_source_facts(plan: Any, bullet_ids: Collection[str]) -> list[dict[str, Any]]:
    """The rows of a finished bullet run's own plan, one per bullet: the evidence each bullet was written from."""
    facts = plan.get("facts") if isinstance(plan, Mapping) else None
    return [
        {key: row.get(key) for key in _ROW_KEYS}
        for row in facts or ()
        if isinstance(row, Mapping) and str(row.get("fact_id") or "") in bullet_ids
    ]


def fact_ids_with_text(facts: Sequence[Any]) -> frozenset[str]:
    """The ids whose row says something: a claim or a source passage that is more than the id itself."""
    return frozenset(
        fact_id
        for row in facts
        if isinstance(row, Mapping) and (fact_id := str(row.get("fact_id") or "").strip())
        and any(text and text != fact_id for text in (str(row.get(key) or "").strip() for key in ("claim_text", "raw_chunk")))
    )


def citable_only(packet: Mapping[str, Any]) -> dict[str, Any]:
    """``packet`` with its allowed list cut to the ids that arrive with their text."""
    stated = fact_ids_with_text(packet.get("facts") or ())
    return {**packet, "allowed_fact_ids": [i for i in packet.get("allowed_fact_ids") or () if str(i) in stated]}


def build_intro_judge_fact_packet(
    selected_fact_plan: Mapping[str, Any],
    *,
    companion_facts: Sequence[Mapping[str, Any]],
    allowed_fact_ids: Collection[str],
    role_header: Mapping[str, Any] | None = None,
    role_scope_evidence: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """The intro's plan rows and its finished bullets' source rows, in the packet every role section's judges read.

    A skill or a linked fact the plan binds is not a row of its own: its text in the career data can come from another
    employer's work, and what it states for this one is already in the row of the work that binds it.
    """
    from apps_rg.runtime.sections.role_episode.judge_fact_packet import role_episode_judge_fact_packet

    allowed = {str(i).strip() for i in allowed_fact_ids}
    rows = [row for row in (*(selected_fact_plan.get("facts") or ()), *companion_facts) if isinstance(row, Mapping)]
    kept = {str(row.get("fact_id") or ""): row for row in reversed(rows) if str(row.get("fact_id") or "") in allowed}
    packet = role_episode_judge_fact_packet({**selected_fact_plan, "facts": list(reversed(kept.values()))}, sorted(allowed), role_header)
    if role_scope_evidence:
        packet["role_scope_evidence"] = dict(role_scope_evidence)
    return citable_only(packet)


def intro_writer_evidence_block(runtime_payload: Mapping[str, Any]) -> str:
    """The writer's word-for-word copy of the packet its judges read ("" when the run carries none)."""
    packet = runtime_payload.get(SELECTOR_EVIDENCE_PACKET_KEY)
    if not isinstance(packet, Mapping):
        return ""
    return judge_evidence_block(
        packet, role_needs_block=INTRO_NEEDS_POINTER, citable_fact_ids=frozenset(packet.get("allowed_fact_ids") or ())
    )


__all__ = [
    "COMPANION_SOURCE_FACTS_KEY",
    "INTRO_NEEDS_POINTER",
    "build_intro_judge_fact_packet",
    "citable_only",
    "companion_source_facts",
    "fact_ids_with_text",
    "intro_writer_evidence_block",
]
