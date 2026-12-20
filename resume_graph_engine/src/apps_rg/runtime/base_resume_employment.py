"""The candidate's employment identity, read from the base résumé (the single source).

Code that needs an employer name, a title, a location or employment dates reads them here, from
``facts.employment[]`` of the active base résumé (``resume_resolution.load_lane_base_resume_json``,
which follows ``active_base_resume_pointer.json``), instead of restating them as literals.

Lookups accept either an employment fact id (``exp_unify_001``) or its graph node id
(``employment_exp_unify_001``). An id the base résumé does not hold raises
:class:`BaseResumeEmploymentError`: a caller never falls back to a remembered value.
"""
from __future__ import annotations

from pathlib import Path
from typing import Any

EMPLOYMENT_NODE_PREFIX = "employment_"
PRESENT_END_LABEL = "present"
IDENTITY_FIELDS: tuple[str, ...] = (
    "fact_id",
    "employer",
    "title",
    "location",
    "start_date",
    "end_date",
    "is_current",
)


class BaseResumeEmploymentError(LookupError):
    """The base résumé holds no employment entry for the requested id."""


def employment_fact_id(employment_id: str) -> str:
    """``employment_exp_ibm_001`` or ``exp_ibm_001`` -> ``exp_ibm_001``."""
    clean = str(employment_id or "").strip()
    return clean[len(EMPLOYMENT_NODE_PREFIX):] if clean.startswith(EMPLOYMENT_NODE_PREFIX) else clean


def employment_node_id(employment_id: str) -> str:
    """``exp_ibm_001`` or ``employment_exp_ibm_001`` -> ``employment_exp_ibm_001``."""
    return f"{EMPLOYMENT_NODE_PREFIX}{employment_fact_id(employment_id)}"


def base_resume_employment(*, repo_root: Path | None = None) -> tuple[dict[str, Any], ...]:
    """Every employment entry's identity fields, in base-résumé order (fresh copies)."""
    from apps_rg.runtime.resume_resolution import load_lane_base_resume_json

    base, _path, _digest = load_lane_base_resume_json(source_resume_ref=None, repo_root=repo_root)
    facts = base.get("facts") if isinstance(base.get("facts"), dict) else base
    rows: list[dict[str, Any]] = []
    for emp in facts.get("employment") or []:
        if isinstance(emp, dict) and str(emp.get("fact_id") or "").strip():
            rows.append({field: emp.get(field) for field in IDENTITY_FIELDS})
    return tuple(rows)


def base_resume_employment_fact_ids(*, repo_root: Path | None = None) -> tuple[str, ...]:
    """The employment fact ids the base résumé holds, in order."""
    return tuple(str(row["fact_id"]) for row in base_resume_employment(repo_root=repo_root))


def employment_identity(employment_id: str, *, repo_root: Path | None = None) -> dict[str, Any]:
    """One employment entry's identity fields; raises when the base résumé does not hold it."""
    fact_id = employment_fact_id(employment_id)
    rows = base_resume_employment(repo_root=repo_root)
    for row in rows:
        if row["fact_id"] == fact_id:
            return row
    raise BaseResumeEmploymentError(
        f"base resume has no employment entry {fact_id!r} (asked for {employment_id!r}); "
        f"it holds {[row['fact_id'] for row in rows]}"
    )


def employment_is_current(row: dict[str, Any]) -> bool:
    end = str(row.get("end_date") or "").strip().lower()
    return bool(row.get("is_current")) or end in ("", PRESENT_END_LABEL)


def employment_time_window(employment_id: str, *, repo_root: Path | None = None) -> str:
    """``"<start> to <end>"`` with ``present`` for a current role (``"2023-02 to 2026-06"``)."""
    row = employment_identity(employment_id, repo_root=repo_root)
    start = str(row.get("start_date") or "").strip()
    end = PRESENT_END_LABEL if employment_is_current(row) else str(row.get("end_date") or "").strip()
    return f"{start} to {end}"


def employment_header(employment_id: str, *, repo_root: Path | None = None) -> dict[str, Any]:
    """The role header lanes print: employer, title, location, start and end dates."""
    row = employment_identity(employment_id, repo_root=repo_root)
    return {
        "employer": row.get("employer"),
        "title": row.get("title"),
        "location": row.get("location"),
        "start_date": row.get("start_date"),
        "end_date": PRESENT_END_LABEL if employment_is_current(row) else row.get("end_date"),
    }


def role_episode_bundle_title(bundle: dict[str, Any], *, repo_root: Path | None = None) -> str:
    """A role-episode bundle's title: its own role label, else the base résumé title of its employer.

    A bundle file names its employer (``employer_node_id``); it does not restate the employment
    title. Only a bundle that labels a distinct role inside one employment entry carries a title.
    """
    own = str(bundle.get("title") or "").strip()
    if own:
        return own
    return str(employment_identity(str(bundle.get("employer_node_id") or ""), repo_root=repo_root)["title"])


__all__ = [
    "EMPLOYMENT_NODE_PREFIX",
    "IDENTITY_FIELDS",
    "PRESENT_END_LABEL",
    "BaseResumeEmploymentError",
    "base_resume_employment",
    "base_resume_employment_fact_ids",
    "employment_fact_id",
    "employment_header",
    "employment_identity",
    "employment_is_current",
    "employment_node_id",
    "employment_time_window",
    "role_episode_bundle_title",
]
