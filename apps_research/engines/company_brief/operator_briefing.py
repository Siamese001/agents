"""Operator-briefing fallback for company-brief retrieval.

When public-web retrieval yields zero grounded findings (typical for companies
founded or launched too recently to appear in news, encyclopedias, or filings),
the operator may supply a briefing whose claims each cite a source URL. This
module converts that briefing into per-family findings in the same line format
the v2 retriever emits, so the normal synthesis, C0 bundle, judge, and
persistence path runs unchanged.

Fail-closed rules:
- Only lines that carry an explicit ``http(s)://`` citation become evidence.
  Uncited prose is dropped and counted in the receipt.
- The fallback only fills families that retrieval left empty; it never
  overwrites retrieved evidence.
- If no cited line survives, no findings are produced and the caller keeps
  its original fail-closed error.
"""

from __future__ import annotations

import hashlib
import re
from typing import Any, Dict, Iterable, List, Tuple

OPERATOR_BRIEFING_SUPPORT_KIND = "operator_briefing_cited"
OPERATOR_BRIEFING_STATUS = "OPERATOR_BRIEFING_FALLBACK"
# Marks each evidence line taken from the operator briefing; source scoping keys on it.
OPERATOR_BRIEFING_CLAIM_PREFIX = "Operator briefing:"

_URL_RE = re.compile(r"https?://[^\s)\]>,;]+")
_HEADING_RE = re.compile(r"^\s{0,3}#{1,6}\s+(?P<title>.+?)\s*#*\s*$")

# Heading keywords → coverage family. Exact family ids always win.
_FAMILY_KEYWORDS: Tuple[Tuple[str, Tuple[str, ...]], ...] = (
    ("role_context", ("role", "position", "job")),
    ("regulatory_and_legal", ("regulat", "legal", "compliance", "privacy", "gdpr")),
    ("leadership_and_org", ("leadership", "founder", "team", "org", "people")),
    ("competitive_landscape", ("competit", "landscape", "market position", "alternative")),
    ("financials_and_growth", ("financ", "funding", "growth", "investor", "valuation")),
    ("commercial_motion", ("commercial", "pricing", "revenue", "business model", "monetiz")),
    ("recent_news_and_signals", ("news", "signal", "event", "recent")),
    ("adoption_motion", ("adoption", "customer", "go-to-market", "gtm")),
    ("tech_stack_and_tools", ("tech", "stack", "product", "platform", "architecture", "tool")),
    ("company_basics", ("basic", "overview", "about", "company", "profile")),
)

_DEFAULT_FAMILY = "company_basics"


def _family_for_heading(title: str, families: Iterable[str]) -> str:
    normalized = title.strip().lower().replace(" ", "_")
    family_set = set(families)
    if normalized in family_set:
        return normalized
    lowered = title.strip().lower()
    for family, keywords in _FAMILY_KEYWORDS:
        if any(keyword in lowered for keyword in keywords):
            return family
    return _DEFAULT_FAMILY


def _clean_claim(line: str) -> str:
    text = _URL_RE.sub("", line)
    text = re.sub(r"\(\s*\)|\[\s*\]", "", text)
    text = re.sub(r"\b[Ss]ources?:\s*[,.;\s]*$", "", text.strip())
    text = text.strip().lstrip("-*•").strip().rstrip(".,;: ")
    return text


def operator_briefing_findings(
    briefing_text: str,
    *,
    families: Iterable[str],
    existing_findings: Dict[str, str],
) -> Tuple[Dict[str, str], Dict[str, Any]]:
    """Return ``(added_findings, receipt)`` for families retrieval left empty.

    ``added_findings`` maps family -> blob (only families that were empty in
    ``existing_findings``). ``receipt`` records provenance for the retrieval
    receipt. Both are empty/inert when the briefing has no cited lines.
    """

    family_list = [str(f) for f in families]
    text = str(briefing_text or "")
    current_family = _DEFAULT_FAMILY
    per_family: Dict[str, List[str]] = {}
    cited_urls: List[str] = []
    uncited_dropped = 0
    cited_lines = 0

    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        heading = _HEADING_RE.match(raw_line)
        if heading:
            current_family = _family_for_heading(heading.group("title"), family_list)
            continue
        urls = _URL_RE.findall(line)
        if not urls:
            uncited_dropped += 1
            continue
        claim = _clean_claim(line)
        if not claim:
            continue
        cited_lines += 1
        primary = urls[0].rstrip(".")
        cited_urls.extend(u.rstrip(".") for u in urls)
        per_family.setdefault(current_family, []).append(
            f"- {OPERATOR_BRIEFING_CLAIM_PREFIX} {claim} ({primary})\n{primary}"
        )

    added: Dict[str, str] = {}
    for family, chunks in per_family.items():
        if family not in existing_findings and family not in family_list:
            continue
        if str(existing_findings.get(family) or "").strip():
            continue
        added[family] = "\n\n".join(chunks)

    receipt: Dict[str, Any] = {
        "applied": bool(added),
        "support_kind": OPERATOR_BRIEFING_SUPPORT_KIND,
        "briefing_sha256": "sha256:" + hashlib.sha256(text.encode("utf-8")).hexdigest(),
        "cited_line_count": cited_lines,
        "uncited_lines_dropped": uncited_dropped,
        "families_filled": sorted(added),
        "source_urls": sorted(set(cited_urls))[:50],
    }
    return added, receipt


__all__ = [
    "OPERATOR_BRIEFING_CLAIM_PREFIX",
    "OPERATOR_BRIEFING_STATUS",
    "OPERATOR_BRIEFING_SUPPORT_KIND",
    "operator_briefing_findings",
]
