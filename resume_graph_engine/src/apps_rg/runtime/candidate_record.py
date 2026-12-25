"""The candidate record the one-pass writer drafts from and its judge grades against.

The operator ruled on 12/23/2026 that the base résumé supplies only fixed details: name, contact
details and links, education, certifications, and each job's employer, title, dates and location.
What the candidate did, and every figure, comes from the career records: the approved role-episode
bundles and their approved results. This module joins the two, so no writer reads an accomplishment
from the base résumé, with one exception the operator set on 12/25/2026: the Ernst & Young / early
career job is stated with the base résumé's own bullets.

It adds no approval list and no hold list of its own. A result is offered only when the shared
approval check admits it (``_load_approved_metric_outcome_nodes``), and an IBM statement only when the
shared held-figure check finds nothing in it (``scan_ibm_held_figures``). A bundle's ``claim_outcome``
is not read: in several bundles it holds instructions to the writer, not a statement of fact.
"""

from __future__ import annotations

from typing import Any, Mapping

from apps_rg.runtime.base_resume_employment import IDENTITY_FIELDS, employment_fact_id
from apps_rg.runtime.contracts.metric_lexical_primitives import scan_ibm_held_figures
from apps_rg.runtime.resume_resolution import EARLY_CAREER_EMPLOYMENT_ID

CANDIDATE_RECORD_SCHEMA = "apps_rg.candidate_record.v1"
_IBM_EMPLOYMENT_ID = "exp_ibm_001"


class CandidateRecordError(ValueError):
    """The base résumé and the career records cannot be joined into one candidate record."""


def _states_held_figure(employment_id: str, text: str) -> bool:
    return employment_id == _IBM_EMPLOYMENT_ID and bool(scan_ibm_held_figures(text))


def _bundle_is_approved(bundle: Mapping[str, Any]) -> bool:
    return (
        str(bundle.get("activation_status") or "").strip().upper() == "ACTIVE_CONFIRMED"
        and str(bundle.get("support_level") or "").strip().lower().startswith("verified_")
    )


def _accomplishments_by_employment() -> dict[str, list[dict[str, Any]]]:
    """Approved career statements, each with its approved results, grouped by employment fact id."""
    from apps_rg.runtime.assembly.full_resume_llm_coherence import _load_approved_metric_outcome_nodes
    from apps_rg.runtime.sections.role_episode_bundle_registry import (
        ROLE_EPISODE_BUNDLE_DIR,
        get_all_role_episode_bundles,
    )

    approved_results = _load_approved_metric_outcome_nodes()
    by_employment: dict[str, list[dict[str, Any]]] = {}
    for path in sorted(ROLE_EPISODE_BUNDLE_DIR.glob("*_role_episode_bundles.json")):
        for bundle in get_all_role_episode_bundles(path):
            employment_id = employment_fact_id(str(bundle.get("employer_node_id") or ""))
            text = str(bundle.get("claim_text") or "").strip()
            if not text or not _bundle_is_approved(bundle) or _states_held_figure(employment_id, text):
                continue
            results: list[str] = []
            for metric_id in bundle.get("linked_metric_outcome_ids") or ():
                result = str((approved_results.get(str(metric_id)) or {}).get("metric") or "").strip()
                if result and result not in results and not _states_held_figure(employment_id, result):
                    results.append(result)
            by_employment.setdefault(employment_id, []).append(
                {"fact_id": str(bundle["role_episode_bundle_id"]), "text": text, "approved_results": results}
            )
    return by_employment


def capability_groups() -> list[dict[str, Any]]:
    """The Skills section's capability groups and their display-ready terms, in registry order."""
    from apps_rg.runtime.sections.competency_capability_evidence import VISIBLE_GRAPH_SURFACE_TERM_OVERRIDES
    from apps_rg.runtime.sections.competency_capability_registry import get_bundle_by_id

    rows: list[dict[str, Any]] = []
    for bundle_id, terms in VISIBLE_GRAPH_SURFACE_TERM_OVERRIDES.items():
        category = str((get_bundle_by_id(bundle_id) or {}).get("display_label_candidate") or "").strip()
        if category:
            rows.append({"fact_id": bundle_id, "category": category, "terms": list(terms)})
    return rows


def build_candidate_record(base_resume: Mapping[str, Any]) -> dict[str, Any]:
    """Join the base résumé's fixed details with the approved career records.

    Raises :class:`CandidateRecordError` when a job has no approved career record. The writer is never
    given the base résumé's own bullets to fill the gap.
    """
    facts = base_resume.get("facts")
    header = base_resume.get("header")
    if not isinstance(facts, Mapping) or not isinstance(header, Mapping):
        raise CandidateRecordError("base resume is missing header or facts")
    jobs = [job for job in facts.get("employment") or () if isinstance(job, Mapping)]
    if not jobs:
        raise CandidateRecordError("base resume has no employment entries")
    accomplishments = _accomplishments_by_employment()
    accomplishments[EARLY_CAREER_EMPLOYMENT_ID] = [
        {"fact_id": str(row["bullet_id"]), "text": str(row["text"]), "approved_results": []}
        for job in jobs
        if job.get("fact_id") == EARLY_CAREER_EMPLOYMENT_ID
        for row in job.get("bullets") or ()
    ]
    employment: list[dict[str, Any]] = []
    for job in jobs:
        rows = accomplishments.get(str(job.get("fact_id") or ""))
        if not rows:
            raise CandidateRecordError(
                f"no approved career record for {job.get('employer')!r} ({job.get('fact_id')!r}); "
                "the base resume does not supply accomplishments"
            )
        employment.append({**{field: job.get(field) for field in IDENTITY_FIELDS}, "bullets": rows})
    return {
        "schema_version": CANDIDATE_RECORD_SCHEMA,
        "candidate_name": base_resume.get("candidate_name"),
        "header": dict(header),
        "facts": {
            "employment": employment,
            "skills": capability_groups(),
            "education": list(facts.get("education") or ()),
            "certifications": list(facts.get("certifications") or ()),
        },
    }


__all__ = [
    "CANDIDATE_RECORD_SCHEMA",
    "CandidateRecordError",
    "build_candidate_record",
    "capability_groups",
]
