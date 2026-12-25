"""Resolve apps_rg base resume material from ref, inline text, pointer merge, or default SSOT.

U0 passes through ``source_resume_ref`` / ``source_resume_text`` only; this module performs
file I/O for downstream lanes, R4 raw_request shaping, and optional ingress enrichment helpers
(see :func:`apps_rg.runtime.dispatch.apps_rg_dispatch.enrich_ingress_resume_inline_text`).
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from typing import Any

from apps_rg.repository_layout import repository_root, resolve_apps_rg_path

# apps_rg package root (directory containing ``runtime/``, ``resume/``, …)
_APPS_RG_ROOT = Path(__file__).resolve().parent.parent
_DEFAULT_RESUME_REL_TO_PKG = Path("resume") / "base" / "amit_ayer_base_resume_v1.json"
_DEFAULT_STATIC_PROFILE_REL_TO_PKG = Path("resume") / "base" / "candidate_static_profile.json"
_DEFAULT_RESUME_FILE = _APPS_RG_ROOT / _DEFAULT_RESUME_REL_TO_PKG
_DEFAULT_STATIC_PROFILE_FILE = _APPS_RG_ROOT / _DEFAULT_STATIC_PROFILE_REL_TO_PKG

DEFAULT_RESUME_SSOT_PATH: Path = _DEFAULT_RESUME_FILE
DEFAULT_RESUME_REPO_RELPATH: Path = Path("apps_rg") / _DEFAULT_RESUME_REL_TO_PKG
DEFAULT_STATIC_PROFILE_SSOT_PATH: Path = _DEFAULT_STATIC_PROFILE_FILE
DEFAULT_STATIC_PROFILE_REPO_RELPATH: Path = Path("apps_rg") / _DEFAULT_STATIC_PROFILE_REL_TO_PKG
ALLOWED_RESUME_SUFFIXES: frozenset[str] = frozenset({".json", ".txt", ".md", ".markdown"})


class ResumeSource(StrEnum):
    RUN_SPECIFIC = "RUN_SPECIFIC"
    DEFAULT_SSOT = "DEFAULT_SSOT"


class ResumeResolutionError(RuntimeError):
    """Fail-closed resume load (missing file, empty material, plain text where JSON required)."""


@dataclass(frozen=True, slots=True)
class ResolvedResume:
    """Single resolved resume material for lanes, R4, and digest stamping."""

    resume_source: ResumeSource
    resume_digest: str
    resume_ref_used: str
    resume_payload: dict[str, Any]
    resume_dict: dict[str, Any] | None
    resolved_path: Path
    raw_utf8: str


def _sha256_utf8(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _canonical_json(obj: Any) -> str:
    return json.dumps(obj, sort_keys=True, ensure_ascii=False, separators=(",", ":"))


def build_canonical_resume_payload(raw: str) -> dict[str, Any]:
    """Normalize resume material into a deterministic payload dict for digesting."""
    s = str(raw).strip()
    if s.startswith("{"):
        try:
            obj = json.loads(s)
            if isinstance(obj, dict):
                return {"material_kind": "json", "document": obj}
        except json.JSONDecodeError:  # guardian: allow-silent-swallow -- P2 burndown: fail-soft optional boundary
            pass
    return {"material_kind": "plain", "text": s}


def canonical_resume_digest(resume_payload: dict[str, Any]) -> str:
    """SHA-256 of canonical JSON for ``resume_payload``."""
    blob = _canonical_json(resume_payload)
    return _sha256_utf8(blob)


def u0_inline_text_from_payload(resume_payload: dict[str, Any]) -> str:
    """Serialization aligned with :func:`canonical_resume_digest` (for U0 ``source_resume_text``)."""
    return _canonical_json(resume_payload)


# What the base résumé supplies: who the candidate is, how to reach them, education, certifications and
# where they worked. Accomplishments, figures, skills and role wording come from the career records.
# One exception, by the operator's ruling of 12/25/2026: the Ernst & Young / early career job is printed
# with the base résumé's own narrative and bullets.
EARLY_CAREER_EMPLOYMENT_ID = "exp_early_career_001"
EARLY_CAREER_WORDING_FIELDS: tuple[str, ...] = ("role_narrative", "bullets")
BASE_RESUME_JOB_FIELDS: tuple[str, ...] = (
    "fact_id",
    "employer",
    "title",
    "location",
    "start_date",
    "end_date",
    "is_current",
)
BASE_RESUME_FACT_FIELDS: tuple[str, ...] = ("employment", "education", "certifications")


def fixed_details_only(document: dict[str, Any]) -> dict[str, Any]:
    """``document`` with nothing under ``facts`` but the details the base résumé supplies.

    The early career job also keeps its narrative and bullets, which the résumé prints as they are.

    A document without a ``facts`` object is not a base résumé record and is returned as it is.
    """
    facts = document.get("facts")
    if not isinstance(facts, dict):
        return document
    kept = {key: facts[key] for key in BASE_RESUME_FACT_FIELDS if key in facts}
    if isinstance(kept.get("employment"), list):
        kept["employment"] = [
            {
                field: job[field]
                for field in BASE_RESUME_JOB_FIELDS
                + (EARLY_CAREER_WORDING_FIELDS if job.get("fact_id") == EARLY_CAREER_EMPLOYMENT_ID else ())
                if field in job
            }
            for job in kept["employment"]
            if isinstance(job, dict)
        ]
    return {**document, "facts": kept}


def base_resume_wording_for_comparison(*, repo_root: Path | None = None) -> dict[str, Any]:
    """The whole active base résumé file, only to check that a draft does not copy its wording.

    Never pass this to a writer, a judge or an assembler: they read :func:`load_lane_base_resume_json`.
    """
    path, _ref = _default_path_from_pointer(repo_root=repo_root or _repo_root())
    raw, _disk_ref = _load_file_body(path)
    document = build_canonical_resume_payload(raw).get("document")
    if not isinstance(document, dict):
        raise ResumeResolutionError(f"base resume is not a JSON object: {path}")
    return document


def _repo_root() -> Path:
    return repository_root(Path(__file__))


def _allowed_suffix(path: Path) -> None:
    suf = path.suffix.lower()
    if suf not in ALLOWED_RESUME_SUFFIXES:
        raise ResumeResolutionError(
            f"resume artifact extension {suf!r} not in allowed set {sorted(ALLOWED_RESUME_SUFFIXES)}"
        )


def _resolve_resume_path(ref: str, *, repo_root: Path) -> Path:
    p = Path(ref)
    if p.is_absolute():
        return p.resolve()
    if p.parts and p.parts[0] == "apps_rg":
        return resolve_apps_rg_path(repo_root, *p.parts[1:]).resolve()
    return (repo_root / ref).resolve()


def _default_path_from_pointer(*, repo_root: Path) -> tuple[Path, str]:
    ptr_path = resolve_apps_rg_path(
        repo_root,
        "resume",
        "base",
        "active_base_resume_pointer.json",
    )
    default = resolve_apps_rg_path(repo_root, *_DEFAULT_RESUME_REL_TO_PKG.parts)
    if ptr_path.is_file():
        ref_obj = json.loads(ptr_path.read_text(encoding="utf-8"))
        active = ref_obj.get("active_base_resume")
        active_fp = ""
        if isinstance(active, dict):
            active_fp = str(active.get("file_path") or "").strip()
        ref = str(
            ref_obj.get("active_resume_path")
            or ref_obj.get("base_resume_json_ref")
            or active_fp
            or "apps_rg/resume/base/amit_ayer_base_resume_v1.json",
        )
        return _resolve_resume_path(ref, repo_root=repo_root), ref
    return default.resolve(), "apps_rg/resume/base/amit_ayer_base_resume_v1.json"


def _load_file_body(path: Path) -> tuple[str, str]:
    _allowed_suffix(path)
    if not path.is_file():
        raise ResumeResolutionError(f"resume path does not exist or is not a file: {path}")
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as exc:
        raise ResumeResolutionError(f"cannot read resume file {path}: {exc}") from exc
    if not str(text).strip():
        raise ResumeResolutionError(f"resume file is empty: {path}")
    return text, str(path.resolve())


import threading

_RESUME_CACHE_LOCK = threading.Lock()
_RESOLVED_RESUME_CACHE: dict[tuple[str, int, bool], ResolvedResume] = {}
_STATIC_PROFILE_CACHE: dict[tuple[str, int], tuple[dict[str, Any], Path, str]] = {}


def clear_resume_cache() -> None:
    """Clear in-memory resume and profile caches (for testing, hot reload, or cache busting)."""
    with _RESUME_CACHE_LOCK:
        _RESOLVED_RESUME_CACHE.clear()
        _STATIC_PROFILE_CACHE.clear()


def resolve_resume_for_lanes(
    *,
    source_resume_text: str | None = None,
    source_resume_ref: str | None = None,
    require_run_specific: bool = False,
    require_json_document: bool = True,
    repo_root: Path | None = None,
) -> ResolvedResume:
    """Load resume body for modular lanes / R4 / digest.

    Precedence: inline ``source_resume_text`` > ``source_resume_ref`` > pointer merge >
    canonical default JSON under ``apps_rg/resume/base/``.

    Parameters
    ----------
    require_run_specific:
        When True, no pointer/default fallbacks (must have inline or ref).
    require_json_document:
        When True, fail if material is plain text (JSON object required for dict consumers).
    """
    root = repo_root or _repo_root()
    inline = str(source_resume_text or "").strip()
    ref = str(source_resume_ref or "").strip()

    if require_run_specific and not (inline or ref):
        raise ResumeResolutionError(
            "required resume material is empty (source_resume_ref and source_resume_text)"
        )

    raw: str
    ref_used: str
    source: ResumeSource
    path_for_meta: Path

    if inline:
        raw = inline
        ref_used = "inline:source_resume_text"
        source = ResumeSource.RUN_SPECIFIC
        path_for_meta = Path("inline:source_resume_text")
    elif ref:
        path = _resolve_resume_path(ref, repo_root=root)
        if path.is_file():
            mtime = path.stat().st_mtime_ns
            ck = (str(path), mtime, require_json_document)
            with _RESUME_CACHE_LOCK:
                cached = _RESOLVED_RESUME_CACHE.get(ck)
                if cached is not None:
                    return cached
        raw, ref_used = _load_file_body(path)
        source = ResumeSource.RUN_SPECIFIC
        path_for_meta = path
    elif require_run_specific:
        raise ResumeResolutionError("required resume material is empty (ref-only chain exhausted)")
    else:
        path, ptr_note = _default_path_from_pointer(repo_root=root)
        if path.is_file():
            mtime = path.stat().st_mtime_ns
            ck = (f"DEFAULT_SSOT:{str(path)}", mtime, require_json_document)
            with _RESUME_CACHE_LOCK:
                cached = _RESOLVED_RESUME_CACHE.get(ck)
                if cached is not None:
                    return cached
        raw, disk_ref = _load_file_body(path)
        ref_used = f"DEFAULT_SSOT:{ptr_note}:{disk_ref}"
        source = ResumeSource.DEFAULT_SSOT
        path_for_meta = path

    payload = build_canonical_resume_payload(raw)
    if payload.get("material_kind") == "json":
        payload = {**payload, "document": fixed_details_only(payload["document"])}
    digest = canonical_resume_digest(payload)

    doc: dict[str, Any] | None = None
    if payload.get("material_kind") == "json":
        doc = payload["document"]
        if not isinstance(doc, dict):
            raise ResumeResolutionError("resolved JSON resume root must be an object")
    elif require_json_document:
        raise ResumeResolutionError(
            "resume material is plain text; JSON resume document required for this consumer"
        )

    resolved = ResolvedResume(
        resume_source=source,
        resume_digest=digest,
        resume_ref_used=ref_used,
        resume_payload=payload,
        resume_dict=doc,
        resolved_path=path_for_meta,
        raw_utf8=raw,
    )

    if not inline and path_for_meta.is_file():
        mtime = path_for_meta.stat().st_mtime_ns
        ck_key = (
            f"DEFAULT_SSOT:{str(path_for_meta)}"
            if source == ResumeSource.DEFAULT_SSOT
            else str(path_for_meta)
        )
        with _RESUME_CACHE_LOCK:
            _RESOLVED_RESUME_CACHE[(ck_key, mtime, require_json_document)] = resolved

    return resolved


def load_lane_base_resume_json(
    *,
    source_resume_text: str | None = None,
    source_resume_ref: str | None = None,
    require_run_specific: bool = False,
    repo_root: Path | None = None,
) -> tuple[dict[str, Any], Path, str]:
    """Return ``(resume_dict, resolved_path, canonical_resume_digest)`` for JSON lane consumers."""
    rr = resolve_resume_for_lanes(
        source_resume_text=source_resume_text,
        source_resume_ref=source_resume_ref,
        require_run_specific=require_run_specific,
        require_json_document=True,
        repo_root=repo_root,
    )
    if rr.resume_dict is None:
        raise ResumeResolutionError("internal: JSON resume required for lane base load")
    return rr.resume_dict, rr.resolved_path, rr.resume_digest


def verified_credential_labels(
    credential_ids: Any,
    *,
    resume: dict[str, Any] | None = None,
    repo_root: Path | None = None,
) -> list[str]:
    """Display labels for credential fact ids, read from the verified base resume's own entries.

    A certification reads as its issuing organization and name, an education entry as its degree and
    institution. An id the base resume does not carry gets no label: a label is never written in code.
    ``resume`` is a base resume the caller already loaded; otherwise the lanes' base resume is read.
    """
    ids = [str(cid).strip() for cid in (credential_ids or ()) if str(cid).strip()]
    if not ids:
        return []
    if resume is None:
        resume, _, _ = load_lane_base_resume_json(repo_root=repo_root)
    facts = resume.get("facts") if isinstance(resume.get("facts"), dict) else {}
    labels: dict[str, str] = {}
    for row in facts.get("certifications") or ():
        if not isinstance(row, dict):
            continue
        name = str(row.get("name") or "").strip()
        org = str(row.get("issuing_organization") or "").strip()
        label = f"{org} {name}" if org and org.lower() not in name.lower() else name
        if str(row.get("fact_id") or "").strip() and label:
            labels[str(row["fact_id"]).strip()] = label
    for row in facts.get("education") or ():
        if not isinstance(row, dict):
            continue
        label = ", ".join(str(row.get(k) or "").strip() for k in ("degree", "institution") if str(row.get(k) or "").strip())
        if str(row.get("fact_id") or "").strip() and label:
            labels[str(row["fact_id"]).strip()] = label
    return list(dict.fromkeys(labels[cid] for cid in ids if cid in labels))


def load_candidate_static_profile_json(
    *,
    source_static_profile_ref: str | None = None,
    repo_root: Path | None = None,
) -> tuple[dict[str, Any], Path, str]:
    """Return ``(profile_dict, resolved_path, canonical_digest)`` for static identity anchors."""
    root = repo_root or _repo_root()
    ref = str(source_static_profile_ref or "").strip()
    path = (
        _resolve_resume_path(ref, repo_root=root)
        if ref
        else resolve_apps_rg_path(root, *_DEFAULT_STATIC_PROFILE_REL_TO_PKG.parts).resolve()
    )
    if path.is_file():
        mtime = path.stat().st_mtime_ns
        ck = (str(path), mtime)
        with _RESUME_CACHE_LOCK:
            cached = _STATIC_PROFILE_CACHE.get(ck)
            if cached is not None:
                return cached
    raw, _disk_ref = _load_file_body(path)
    payload = build_canonical_resume_payload(raw)
    if payload.get("material_kind") != "json" or not isinstance(payload.get("document"), dict):
        raise ResumeResolutionError("candidate static profile must be a JSON object")
    digest = canonical_resume_digest(payload)
    out = (payload["document"], path, digest)
    if path.is_file():
        mtime = path.stat().st_mtime_ns
        with _RESUME_CACHE_LOCK:
            _STATIC_PROFILE_CACHE[(str(path), mtime)] = out
    return out


__all__ = [
    "ALLOWED_RESUME_SUFFIXES",
    "DEFAULT_RESUME_REPO_RELPATH",
    "DEFAULT_RESUME_SSOT_PATH",
    "DEFAULT_STATIC_PROFILE_REPO_RELPATH",
    "DEFAULT_STATIC_PROFILE_SSOT_PATH",
    "ResumeResolutionError",
    "ResumeSource",
    "ResolvedResume",
    "BASE_RESUME_FACT_FIELDS",
    "BASE_RESUME_JOB_FIELDS",
    "EARLY_CAREER_EMPLOYMENT_ID",
    "EARLY_CAREER_WORDING_FIELDS",
    "base_resume_wording_for_comparison",
    "build_canonical_resume_payload",
    "canonical_resume_digest",
    "clear_resume_cache",
    "fixed_details_only",
    "load_candidate_static_profile_json",
    "load_lane_base_resume_json",
    "resolve_resume_for_lanes",
    "u0_inline_text_from_payload",
    "verified_credential_labels",
]
