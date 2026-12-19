"""Fail closed before drafting when the research brief is empty or unusable.

The writers read the research brief for the employer's context. A run without a usable brief used to
continue and seal plans and drafts built without it; it now stops before the allocation and the
lanes, with a receipt naming the reason. The check is deterministic and reads only the brief text.
"""

from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path
from typing import Any

from apps_rg.runtime.c0.allocation.contracts_and_validation import ResumeGraphAllocationError

RESEARCH_BRIEF_USABILITY_RECEIPT = "research_brief_usability_receipt.json"
RESEARCH_BRIEF_USABILITY_SCHEMA = "apps_rg.research_brief_usability.v1"
# A sealed targeting brief runs to several hundred words; a few headings or one line is not a brief.
MIN_SUBSTANTIVE_WORDS = 40

_HEADING_RE = re.compile(r"^\s{0,3}#{1,6}\s")
_LIST_MARK_RE = re.compile(r"^\s*(?:[-*+]|\d+[.)])\s+")
_WORD_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9'’&.-]*")


class ResearchBriefUnusableError(ResumeGraphAllocationError):
    """The research brief cannot steer the writers; the run stops before drafting."""


def assess_research_brief_usability(brief_text: str) -> dict[str, Any]:
    """Deterministic usability verdict for a research brief (no model, no network)."""
    text = str(brief_text or "")
    stripped = text.strip()
    body_words = 0
    for line in stripped.splitlines():
        if not line.strip() or _HEADING_RE.match(line):
            continue
        body_words += len(_WORD_RE.findall(_LIST_MARK_RE.sub("", line)))
    if not stripped:
        status, reason = "FAIL", "RESEARCH_BRIEF_EMPTY"
    elif stripped.upper().startswith("BLOCKED:"):
        status, reason = "FAIL", "RESEARCH_BRIEF_PRODUCER_BLOCKED"
    elif body_words < MIN_SUBSTANTIVE_WORDS:
        status, reason = "FAIL", "RESEARCH_BRIEF_NO_SUBSTANCE"
    else:
        status, reason = "PASS", "ok"
    return {
        "schema_version": RESEARCH_BRIEF_USABILITY_SCHEMA,
        "status": status,
        "reason_code": reason,
        "brief_sha256": hashlib.sha256(stripped.encode("utf-8")).hexdigest() if stripped else "",
        "brief_char_count": len(stripped),
        "substantive_word_count": body_words,
        "min_substantive_words": MIN_SUBSTANTIVE_WORDS,
    }


def require_usable_research_brief(brief_text: str, *, output_dir: Path) -> dict[str, Any]:
    """Write the usability receipt to ``output_dir``; raise when the brief is unusable."""
    receipt = assess_research_brief_usability(brief_text)
    out = Path(output_dir)
    out.mkdir(parents=True, exist_ok=True)
    (out / RESEARCH_BRIEF_USABILITY_RECEIPT).write_text(
        json.dumps(receipt, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )
    if receipt["status"] != "PASS":
        raise ResearchBriefUnusableError(
            f"research brief unusable ({receipt['reason_code']}): the run stops before drafting",
            receipt={
                "schema_version": "resume_graph_allocation_failure_v1",
                "unsatisfied_constraints": ["research_brief_usable"],
                "reason": receipt["reason_code"],
                "research_brief_usability": receipt,
            },
        )
    return receipt


__all__ = [
    "MIN_SUBSTANTIVE_WORDS",
    "RESEARCH_BRIEF_USABILITY_RECEIPT",
    "ResearchBriefUnusableError",
    "assess_research_brief_usability",
    "require_usable_research_brief",
]
