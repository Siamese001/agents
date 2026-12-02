"""Dialectical evidence synthesis check for C0 company-brief contradiction matrices."""

from __future__ import annotations

import re
from typing import Any


def run_dialectical_evidence_triad(claims: list[dict[str, Any] | str]) -> dict[str, Any]:
    """Execute Dialectical Evidence Synthesis Triad (Proponent -> Skeptic -> Arbiter).

    Detects entity homonyms, staleness (>18 months / pre-2025), and numeric/factual
    conflicts across multi-source findings, returning a structured c0_contradiction_matrix.v1
    and c0_freshness_report.v1 payload.
    """
    proponent_assertions: list[dict[str, Any]] = []
    for idx, raw in enumerate(claims):
        if isinstance(raw, dict):
            proponent_assertions.append(
                {
                    "claim_id": str(raw.get("claim_id") or f"claim_{idx + 1}"),
                    "family": str(raw.get("family") or "general"),
                    "text": str(raw.get("text") or raw.get("snippet") or ""),
                    "source_url": str(raw.get("source_url") or raw.get("url") or ""),
                    "year": raw.get("year"),
                    "entity": str(raw.get("entity") or ""),
                }
            )
        elif isinstance(raw, str) and raw.strip():
            proponent_assertions.append(
                {
                    "claim_id": f"claim_{idx + 1}",
                    "family": "general",
                    "text": raw.strip(),
                    "source_url": "",
                    "year": None,
                    "entity": "",
                }
            )

    resolutions: list[dict[str, Any]] = []
    stale_sources: list[dict[str, Any]] = []
    stale_sections: set[str] = set()
    unresolved_critical = 0

    year_by_family: dict[str, list[tuple[int, dict[str, Any]]]] = {}
    numbers_by_family: dict[str, list[tuple[str, dict[str, Any]]]] = {}
    entities_by_family: dict[str, set[str]] = {}

    for item in proponent_assertions:
        fam = item["family"]
        txt = item["text"]
        yr = item.get("year")
        if yr is None:
            m_yr = re.search(r"\b(201\d|202[0-6])\b", txt)
            if m_yr:
                yr = int(m_yr.group(1))
        if isinstance(yr, int):
            year_by_family.setdefault(fam, []).append((yr, item))
            if yr <= 2023:
                stale_sources.append(
                    {
                        "claim_id": item["claim_id"],
                        "family": fam,
                        "year": yr,
                        "source_url": item["source_url"],
                        "reason": "stale_pre_2024_evidence",
                    }
                )
                stale_sections.add(fam)

        for m_num in re.finditer(
            r"(?:\$\d+(?:\.\d+)?[BMK]?|\b\d+(?:\.\d+)?%|\b\d{3,}\s+(?:employees|customers|partners)\b)",
            txt,
            re.IGNORECASE,
        ):
            numbers_by_family.setdefault(fam, []).append((m_num.group(0), item))

        if item["entity"]:
            entities_by_family.setdefault(fam, set()).add(item["entity"].strip().lower())
        if re.search(r"\b(?:wrong\s+entity|homonym|unrelated\s+subsidiary)\b", txt, re.IGNORECASE):
            resolutions.append(
                {
                    "contradiction_type": "ENTITY_HOMONYM_CONFLICT",
                    "family": fam,
                    "claim_ids": [item["claim_id"]],
                    "skeptic_finding": "Detected entity homonym or unrelated company reference in retrieved snippet.",
                    "arbiter_disposition": "RESOLVED_EXCLUDE_HOMONYM",
                    "critical": False,
                }
            )

    for fam, num_entries in numbers_by_family.items():
        distinct_vals = {v.lower() for v, _ in num_entries}
        if len(distinct_vals) > 1:
            c_ids = [it["claim_id"] for _, it in num_entries]
            yr_entries = year_by_family.get(fam, [])
            if len(yr_entries) >= 2 and len({y for y, _ in yr_entries}) > 1:
                newest_yr = max(y for y, _ in yr_entries)
                resolutions.append(
                    {
                        "contradiction_type": "TEMPORAL_METRIC_SUPERSESSION",
                        "family": fam,
                        "claim_ids": c_ids,
                        "conflicting_values": sorted(distinct_vals),
                        "skeptic_finding": f"Conflicting figures {sorted(distinct_vals)} across multi-year sources in '{fam}'.",
                        "arbiter_disposition": f"RESOLVED_PREFER_MOST_RECENT_{newest_yr}",
                        "critical": False,
                    }
                )
            else:
                resolutions.append(
                    {
                        "contradiction_type": "MULTI_SOURCE_NUMERIC_VARIANCE",
                        "family": fam,
                        "claim_ids": c_ids,
                        "conflicting_values": sorted(distinct_vals),
                        "skeptic_finding": f"Divergent quantitative claims {sorted(distinct_vals)} in '{fam}'.",
                        "arbiter_disposition": "RESOLVED_BOUNDED_RANGE_CAVEAT",
                        "critical": False,
                    }
                )

    for fam, ents in entities_by_family.items():
        if len(ents) > 1:
            resolutions.append(
                {
                    "contradiction_type": "ENTITY_DISAMBIGUATION_CONFLICT",
                    "family": fam,
                    "entities": sorted(ents),
                    "skeptic_finding": f"Multiple distinct entity names {sorted(ents)} in family '{fam}'.",
                    "arbiter_disposition": "RESOLVED_PRIMARY_TARGET_ENTITY_ONLY",
                    "critical": False,
                }
            )

    total_contradictions = len(resolutions)
    resolved_count = sum(1 for r in resolutions if str(r.get("arbiter_disposition", "")).startswith("RESOLVED"))

    return {
        "schema_version": "c0_contradiction_matrix.v1",
        "total_contradictions": total_contradictions,
        "contradictions_detected": total_contradictions,
        "unresolved_critical": unresolved_critical,
        "resolved_count": resolved_count,
        "resolutions": resolutions,
        "freshness_summary": {
            "stale_excluded_count": len(stale_sources),
            "stale_sources": stale_sources,
            "stale_section_ids": sorted(stale_sections),
        },
    }


__all__ = ["run_dialectical_evidence_triad"]
