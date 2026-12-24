"""The executive-summary claims the C0.3 allocation slice really carries.

The summary has three required claims (four for a partnerships role) and an optional fourth one that the allocator fills when it covers
a JD requirement the others leave open (``jd_requirement_coverage.JD_REQUIREMENT_GAP_FILL_RULE``), else with a
second approved figure of the leadership claim (``_Slot.second_result_root_id``), else not at all.
The writer prompt and the judge packet read the claim count, the claim that carries an elevated
credential, and the career eras the claims span from here, so neither assumes a fourth claim.
"""
from __future__ import annotations

import json
from typing import Any, Mapping, Sequence

from apps_rg.runtime.c0.allocation.jd_requirement_coverage import credential_ids_named_by_row
from apps_rg.runtime.c0.resume_graph_claim_binding import required_allocation_fact_bindings
from apps_rg.runtime.contracts.prompt_validator_vocab_ssot import EXEC_SUMMARY_EXTRA_SENTENCE_LABEL, filter_executive_summary_credential_elevation_ids

SUMMARY_SECTION_ID = "executive_summary"

# Employer lane -> career track (era). Mirrors the graph's employment_in_career_track edges
# (fact_inventory/skills_graph/topology_hierarchy.build_employment_hierarchy_edges); a test keeps
# the two in step. The ey lane's role episodes sit under the combined Ernst & Young / Early Career
# Roles employment entry, so it shares that entry's era.
EMPLOYER_LANE_CAREER_TRACK: dict[str, str] = {
    "early_career": "track_actuarial_risk_derivatives",
    "ey": "track_actuarial_risk_derivatives",
    "insurtech": "track_data_tech_cloud_ml",
    "ibm": "track_data_tech_cloud_ml",
    "unify": "track_genai_agentic",
    "slalom": "track_genai_agentic",
}
CAREER_TRACKS: frozenset[str] = frozenset(EMPLOYER_LANE_CAREER_TRACK.values())


def summary_assignments(selected_fact_plan: Mapping[str, Any] | None) -> list[dict[str, Any]]:
    """The summary's allocated claims, in claim order."""
    plan = selected_fact_plan if isinstance(selected_fact_plan, Mapping) else {}
    rows = [
        dict(row)
        for row in (plan.get("allocation_assignments") or plan.get("assignments") or [])
        if isinstance(row, Mapping)
        and str(row.get("section_id") or "") == SUMMARY_SECTION_ID
        and row.get("counts_toward_global_uniqueness") is not False
    ]
    return sorted(rows, key=lambda row: str(row.get("claim_unit_id") or ""))


def extra_sentence_prompt_line(selected_fact_plan: Mapping[str, Any] | None) -> str:
    """The writer's line for the sentence no allocated claim fills, or "": the claim its judges are given for it."""
    from apps_rg.runtime.c0.c0_fact_anchor import approved_claim_for_the_extra_sentence

    fact_id, claim = approved_claim_for_the_extra_sentence((selected_fact_plan or {}).get("facts") or ())
    return f"\n{EXEC_SUMMARY_EXTRA_SENTENCE_LABEL} (the approved statement the extra sentence tells; cite {fact_id}): {claim}\n" if claim else ""


def summary_claim_career_tracks(selected_fact_plan: Mapping[str, Any] | None) -> list[str]:
    """Career tracks (eras) the summary's allocated claims come from."""
    return sorted(
        {
            EMPLOYER_LANE_CAREER_TRACK[lane]
            for row in summary_assignments(selected_fact_plan)
            if (lane := str(row.get("employer_lane") or "")) in EMPLOYER_LANE_CAREER_TRACK
        }
    )


def summary_spans_three_eras(selected_fact_plan: Mapping[str, Any] | None) -> bool:
    """True only when the allocated claims come from every career track."""
    return set(summary_claim_career_tracks(selected_fact_plan)) >= CAREER_TRACKS


def credential_claim(
    selected_fact_plan: Mapping[str, Any] | None, credential_elevation_ids: Sequence[str]
) -> dict[str, Any] | None:
    """The first allocated claim whose own evidence names an elevated credential, if any."""
    credential_ids = list(filter_executive_summary_credential_elevation_ids(credential_elevation_ids))
    if not credential_ids:
        return None
    for row in summary_assignments(selected_fact_plan):
        named = credential_ids_named_by_row(row, credential_ids)
        if named:
            return {
                "claim_unit_id": str(row.get("claim_unit_id") or ""),
                "fact_id": str(row.get("root_id") or row.get("fact_id") or ""),
                "credential_ids": named,
            }
    return None


def allocated_claim_prompt_fields(
    selected_fact_plan: Mapping[str, Any] | None,
    credential_elevation_ids: Sequence[str],
    required_bindings: Sequence[Mapping[str, Any]],
) -> dict[str, str]:
    """Template fields that tell the writer how many claims it has and which carries the credential."""
    # Two claim units may tell two figures of one episode; the writer binds sentences to the episodes it is listed.
    rows = summary_assignments(selected_fact_plan)
    count = len({str(row.get("root_id") or row.get("fact_id") or "") for row in rows}) or len(required_bindings)
    return {
        "allocated_claim_count": str(count),
        "credential_claim_json": json.dumps(credential_claim(selected_fact_plan, credential_elevation_ids), ensure_ascii=False),
    }


def required_claim_rows_first(
    compact_rows: Sequence[dict[str, Any]], selected_fact_plan: Mapping[str, Any] | None
) -> list[dict[str, Any]]:
    """Compact fact rows with the allocation's required claims first, in claim order, then the rest.

    The packet keeps six rows, or every required row when the allocation requires more than six.
    """
    req_order = {r["fact_id"]: idx for idx, r in enumerate(required_allocation_fact_bindings(selected_fact_plan, section_id=SUMMARY_SECTION_ID))}
    req_rows = sorted(
        [r for r in compact_rows if r["fact_id"] in req_order or any(c in req_order for c in r["citable_ids"])],
        key=lambda r: min([req_order.get(c, 999) for c in [r["fact_id"], *r["citable_ids"]]]),
    )
    req_seen = {id(r) for r in req_rows}
    return (req_rows + [r for r in compact_rows if id(r) not in req_seen])[: max(6, len(req_rows))]


__all__ = [
    "CAREER_TRACKS",
    "EMPLOYER_LANE_CAREER_TRACK",
    "allocated_claim_prompt_fields",
    "credential_claim",
    "extra_sentence_prompt_line",
    "required_claim_rows_first",
    "summary_assignments",
    "summary_claim_career_tracks",
    "summary_spans_three_eras",
]
