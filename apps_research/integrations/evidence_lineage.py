"""Map governed research substrate outputs to bridge-facing evidence lineage."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class ResearchEvidenceLineageItem:
    """Single evidence row consumed by AppsResearchBridge._translate()."""

    source_id: str
    label: str
    uri: str
    source_type: str
    field_ref: str
    confidence: float = 0.0


def _chunk_lineage(chunk: Any, index: int, *, default_confidence: float) -> ResearchEvidenceLineageItem:
    meta = getattr(chunk, "metadata", {}) or {}
    chunk_id = str(getattr(chunk, "chunk_id", "") or f"chunk-{index}")
    uri = (
        str(meta.get("source_url") or "")
        or str(meta.get("canonical_digest") or "")
        or str(meta.get("file_path") or "")
        or f"chunk:{chunk_id}"
    )
    label = (
        str(meta.get("title") or "")
        or str(getattr(chunk, "content", "") or "")[:120]
        or chunk_id
    )
    source_type = str(meta.get("source_type") or meta.get("doc_type") or "web")
    field_ref = str(meta.get("field_ref") or "recipient_brief_ref")
    try:
        confidence = float(getattr(chunk, "combined_score", default_confidence) or default_confidence)
    except (TypeError, ValueError):
        confidence = default_confidence
    return ResearchEvidenceLineageItem(
        source_id=chunk_id,
        label=label,
        uri=uri,
        source_type=source_type,
        field_ref=field_ref,
        confidence=max(0.0, min(1.0, confidence)),
    )


def evidence_from_c0_bundle(bundle: Any, *, default_confidence: float = 0.0) -> tuple[ResearchEvidenceLineageItem, ...]:
    """Build lineage items from a shaped EvidenceBundle."""
    if bundle is None:
        return ()
    items: list[ResearchEvidenceLineageItem] = []
    for index, chunk in enumerate(getattr(bundle, "ranked_chunks", []) or []):
        items.append(_chunk_lineage(chunk, index, default_confidence=default_confidence))
    return tuple(items)


def company_brief_coverage(brief: Any) -> float | None:
    """The share of its required topics that the brief's own evidence covers, or None when it states none.

    ``CompanyBriefEngine`` seals this number with the brief and its own evidence gate reads it. It counts
    topics, so a search that returns many or few pages does not move it.
    """
    c0_bundle = brief.get("_c0_bundle") if isinstance(brief, dict) else None
    matrix = c0_bundle.get("briefing_coverage_matrix") if isinstance(c0_bundle, dict) else None
    score = matrix.get("overall_coverage_score") if isinstance(matrix, dict) else None
    if isinstance(score, bool) or not isinstance(score, (int, float)):
        return None
    return max(0.0, min(1.0, float(score)))


def evidence_from_company_brief(
    brief: dict[str, Any],
    *,
    default_confidence: float = 0.0,
) -> tuple[ResearchEvidenceLineageItem, ...]:
    """Build lineage items from CompanyBriefEngine ``_c0_bundle`` source portfolio."""
    c0_bundle = brief.get("_c0_bundle") if isinstance(brief, dict) else {}
    if not isinstance(c0_bundle, dict):
        return ()
    portfolio = c0_bundle.get("source_portfolio_summary") or {}
    urls = portfolio.get("source_urls") or []
    items: list[ResearchEvidenceLineageItem] = []
    for index, url in enumerate(urls):
        url_str = str(url or "").strip()
        if not url_str:
            continue
        items.append(
            ResearchEvidenceLineageItem(
                source_id=f"brief-url-{index}",
                label=url_str[:120],
                uri=url_str,
                source_type="web",
                field_ref="company_brief_ref",
                confidence=default_confidence,
            )
        )
    if items:
        return tuple(items)

    # Grounded content lines (non-URL) when web retrieval is offline but findings exist.
    claim_map = c0_bundle.get("claim_evidence_map") or {}
    supported = int(claim_map.get("supported_count", 0) or 0)
    if supported > 0:
        topic = str(brief.get("company_name") or brief.get("topic") or "company_brief")
        return (
            ResearchEvidenceLineageItem(
                source_id="brief-supported-claims",
                label=f"{topic} briefing claims ({supported} supported)",
                uri=f"brief://{topic.replace(' ', '_')[:64]}",
                source_type="company_brief",
                field_ref="company_brief_ref",
                confidence=default_confidence,
            ),
        )
    return ()


def materialize_research_evidence(
    *,
    bundle: Any,
    request: Any,
    support_coverage: float,
    company_brief: dict[str, Any] | None = None,
) -> tuple[ResearchEvidenceLineageItem, ...]:
    """Prefer C0 chunks, then the source portfolio already sealed with the brief.

    The governed substrate and the company-brief hop have distinct C0 paths.
    When the substrate's ``process_docs`` collection is empty, the hop can still
    have produced a source-grounded CompanyBriefEngine ``_c0_bundle``.  Reusing
    that sealed bundle preserves the exact sources that supported the brief;
    it must be preferred over issuing a second, unbound retrieval.

    An item without a score of its own carries ``support_coverage``, zero included: evidence nobody
    measured is never given a passing confidence.
    """
    default_conf = max(0.0, min(1.0, float(support_coverage or 0.0)))
    items = evidence_from_c0_bundle(bundle, default_confidence=default_conf)
    if items:
        return items

    if isinstance(company_brief, dict):
        sealed_brief_items = evidence_from_company_brief(
            company_brief,
            default_confidence=default_conf,
        )
        if sealed_brief_items:
            return sealed_brief_items
        if company_brief:
            # Non-empty company_brief already evaluated; avoid redundant CompanyBriefEngine re-execution.
            return ()

    topic = str(getattr(request, "topic", "") or "").strip()
    if not topic:
        return ()

    try:
        from apps_research.engines.company_brief_engine import CompanyBriefEngine  # noqa: PLC0415
        from apps_research.engines.query_decomposer import _resolve_depth_profile  # noqa: PLC0415
    except ImportError:
        return ()

    depth_profile = str(getattr(request, "depth_profile", "") or "COMPANY_BRIEF_STANDARD")
    resolved_profile = _resolve_depth_profile(depth_profile)
    _profile_to_depth = {
        "COMPANY_BRIEF_LIGHT": "shallow",
        "COMPANY_BRIEF_STANDARD": "standard",
        "COMPANY_BRIEF_DEEP": "deep",
        "COMPANY_BRIEF_DOSSIER": "dossier",
        "COMPANY_BRIEF_COMPETITIVE_SCAN": "competitive_scan",
        "COMPANY_BRIEF_FORENSIC": "forensic",
    }
    raw_depth = _profile_to_depth.get(resolved_profile, "standard")

    try:
        brief = CompanyBriefEngine().execute(
            {
                "topic": topic,
                "depth": raw_depth,
                "depth_profile": resolved_profile,
                "jd_context": getattr(request, "jd_context", None) or {},
            }
        )
    except (ImportError, RuntimeError, TypeError, ValueError, AttributeError, OSError):
        return ()

    if not isinstance(brief, dict):
        return ()
    return evidence_from_company_brief(brief, default_confidence=default_conf)
