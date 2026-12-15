"""Which section may state each cross-section detail, decided once from the frozen C0.3 allocation.

The executive summary and the role sections are written in parallel from role-episode prose that
overlaps across roots. The allocation makes roots and allocated metrics unique, but every writer
also sees its rows' theme, claim, scope, and outcome prose and can restate a detail from it, so
the whole-resume overlap check and the coherence judges catch the same figure, signature term, or
zero outcome in two sections. Ownership between the summary and each role section:

1. allocated to a role section -> that section's; the summary must not state it;
2. allocated to the summary -> the summary's; a role section whose own evidence names it must not;
3. named in the summary's evidence and a role section's evidence, allocated to neither -> the role
   section's; the summary must not state it;
4. allocated to both sides -> reserved for neither (the allocation itself conflicts).

Allocated details come from rows that count toward global uniqueness: their fingerprint tokens,
plus, for the summary, the counted noun phrases its own rows' prose states ("11 core
workstreams"). Counts are not in the fingerprint, and the summary writes its scale sentence from
its own root, so it owns those counts and a role section whose evidence names one is told to
leave it out (its X2 gate and the bullet selector filter then apply). Run 304bc3cfe5fd shows the
other choice failing: told to drop its own count, the summary invented a scope. Derived narrative rows
mirror their companion bullets' facts (every derived token is allocated to a counting row on the
archived plans), so they add their prose to the section's evidence but own no detail.

The final resume also prints the early-career block as locked copy, known before any lane runs.
The summary must not restate a locked detail its own evidence names (unless the summary was
allocated it), and it receives the locked sentences whose wording its evidence shares, which its
X2 checks for restatement. Every writer and its X2 read the result from the C0 slice key
``detail_ownership``; prompts and gates live in ``prompt_validator_vocab_ssot``.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from apps_rg.runtime.quality.resume_details import (
    ResumeDetail,
    details_for_fingerprint,
    extract_details,
    names_detail,
)

_LOG = logging.getLogger(__name__)

DETAIL_OWNERSHIP_KEY = "detail_ownership"
SUMMARY_SECTION_ID = "executive_summary"
ROLE_SECTION_SUFFIXES = ("_bullets", "_narrative")
LOCKED_COPY_OWNER = "locked_copy"
# Writer-visible prose of one allocation row; ``metric_text`` first so allocated figures take
# their context from the allocated metric wording.
EVIDENCE_FIELDS: tuple[str, ...] = (
    "metric_text",
    "root_bundle_theme",
    "root_claim_text",
    "root_claim_action",
    "root_claim_scope",
    "root_claim_outcome",
)
# A locked sentence goes to the summary when this share of its word 3-grams appears in the
# summary's evidence (the shared stochastic-capital early-career root scores 0.39 on every
# archived plan; every other locked sentence scores 0.0).
LOCKED_SENTENCE_EVIDENCE_SHARE = 0.10


@dataclass
class _SectionDetails:
    texts: list[str] = field(default_factory=list)
    evidence: list[ResumeDetail] = field(default_factory=list)
    allocated: list[ResumeDetail] = field(default_factory=list)


def _duplicate(a_key: str, a_context: Sequence[str], b_key: str, b_context: Sequence[str]) -> bool:
    """Same entry: same key, and for a percentage the same context (other figures ignore context)."""
    return a_key == b_key and (not a_key.endswith("%") or tuple(a_context) == tuple(b_context))


def _add(target: list[ResumeDetail], details: Sequence[ResumeDetail]) -> None:
    for detail in details:
        if not any(_duplicate(d.key, d.context, detail.key, detail.context) for d in target):
            target.append(detail)


def _is_ownership_section(section_id: str) -> bool:
    return section_id == SUMMARY_SECTION_ID or section_id.endswith(ROLE_SECTION_SUFFIXES)


def _collect(allocation_plan: Mapping[str, Any]) -> dict[str, _SectionDetails]:
    out: dict[str, _SectionDetails] = {}
    for row in allocation_plan.get("assignments") or ():
        if not isinstance(row, Mapping):
            continue
        section_id = str(row.get("section_id") or "").strip()
        if not _is_ownership_section(section_id):
            continue
        texts = [text for name in EVIDENCE_FIELDS if (text := " ".join(str(row.get(name) or "").split()))]
        bucket = out.setdefault(section_id, _SectionDetails())
        bucket.texts.extend(texts)
        for text in texts:
            _add(bucket.evidence, extract_details(text))
        if row.get("counts_toward_global_uniqueness", True) is not False:
            _add(bucket.allocated, details_for_fingerprint(row.get("metric_fingerprint_tokens") or (), texts))
            if section_id == SUMMARY_SECTION_ID:  # counts the summary's own allocated root states
                _add(bucket.allocated, [d for text in texts for d in extract_details(text) if d.kind == "count"])
    return out


def _reserve(target: list[dict[str, Any]], detail: ResumeDetail, *, owner: str, rule: str) -> None:
    if any(_duplicate(row["key"], row["context"], detail.key, detail.context) for row in target):
        return
    target.append({**detail.to_dict(), "owner_section_id": owner, "rule": rule})


def _locked_sentences_sharing_evidence(locked_lines: Sequence[str], evidence_texts: Sequence[str]) -> list[str]:
    from apps_rg.runtime.validators.bullet_ngram_overlap_x2 import compute_max_ngram_overlap_multi_reference

    from apps_rg.runtime.contracts.prompt_validator_vocab_ssot import LOCKED_COPY_NGRAM_SIZE

    if not evidence_texts:
        return []
    return [
        line
        for line in locked_lines
        if compute_max_ngram_overlap_multi_reference(line, evidence_texts, n=LOCKED_COPY_NGRAM_SIZE)
        >= LOCKED_SENTENCE_EVIDENCE_SHARE
    ]


def locked_copy_lines() -> tuple[str, ...]:
    """Visible sentences of the locked role blocks the final resume embeds verbatim.

    Same source and rendering as assembly: the canonical base resume through
    ``build_locked_sections`` and ``render_locked`` (role narrative plus bullets).
    """
    from apps_rg.runtime.assembly.full_resume_text import bullets_from_list
    from apps_rg.runtime.locked_copy.locked_copy_manifest import (
        LOCKED_EMBEDDED_ORDER_IDS,
        build_locked_sections,
        find_repo_root,
        load_base_resume,
    )

    base, _path, _digest = load_base_resume(find_repo_root())
    lines: list[str] = []
    for entry in build_locked_sections(base):
        if entry.section_id not in LOCKED_EMBEDDED_ORDER_IDS:
            continue
        block = json.loads(entry.copied_text)
        if not isinstance(block, Mapping):
            continue
        narrative = " ".join(str(block.get("role_narrative") or "").split())
        if narrative:
            lines.append(narrative)
        lines.extend(row.removeprefix("• ").strip() for row in bullets_from_list(list(block.get("bullets") or [])))
    return tuple(line for line in lines if line)


def decide_detail_ownership(
    allocation_plan: Mapping[str, Any],
    *,
    locked_lines: Sequence[str] = (),
) -> dict[str, dict[str, Any]]:
    """Return the ``detail_ownership`` payload for every summary and role section in the plan."""
    by_section = _collect(allocation_plan)
    summary = by_section.get(SUMMARY_SECTION_ID, _SectionDetails())
    roles = {sid: by_section[sid] for sid in sorted(by_section) if sid != SUMMARY_SECTION_ID}
    role_allocated = [(sid, d) for sid, bucket in roles.items() for d in bucket.allocated]

    def allocated_to_role(detail: ResumeDetail) -> bool:
        return any(d.same_detail(detail) for _, d in role_allocated)

    summary_reserved: list[dict[str, Any]] = []
    for owner, detail in role_allocated:  # rules 1 and 4
        if not names_detail(summary.allocated, detail):
            _reserve(summary_reserved, detail, owner=owner, rule="allocated_to_role_section")
    for detail in summary.evidence:  # rule 3
        if names_detail(summary.allocated, detail) or allocated_to_role(detail):
            continue
        owner = next((sid for sid, bucket in roles.items() if names_detail(bucket.evidence, detail)), "")
        if owner:
            _reserve(summary_reserved, detail, owner=owner, rule="named_by_both_allocated_to_neither")
    locked_details = [d for line in locked_lines for d in extract_details(line)]
    for detail in locked_details:
        if names_detail(summary.evidence, detail) and not names_detail(summary.allocated, detail):
            _reserve(summary_reserved, detail, owner=LOCKED_COPY_OWNER, rule="stated_by_locked_copy")

    out: dict[str, dict[str, Any]] = {
        SUMMARY_SECTION_ID: {
            "section_id": SUMMARY_SECTION_ID,
            "reserved_details": summary_reserved,
            "locked_copy_sentences": _locked_sentences_sharing_evidence(locked_lines, summary.texts),
        }
    }
    for sid, bucket in roles.items():  # rules 2 and 4
        reserved: list[dict[str, Any]] = []
        for detail in summary.allocated:
            if names_detail(bucket.evidence, detail) and not names_detail(bucket.allocated, detail):
                _reserve(reserved, detail, owner=SUMMARY_SECTION_ID, rule="allocated_to_summary")
        out[sid] = {"section_id": sid, "reserved_details": reserved}
    return out


def section_detail_ownership(
    allocation_plan: Mapping[str, Any],
    *,
    section_id: str,
    locked_lines: Sequence[str] | None = None,
) -> dict[str, Any] | None:
    """The ``detail_ownership`` slice payload for ``section_id`` (None outside summary/role lanes).

    The summary's payload records ``locked_copy_status``. When the locked resume text cannot be
    loaded the summary still gets its role-section ownership, without the locked-copy checks, and
    the status names the reason instead of failing the allocation.
    """
    if not _is_ownership_section(section_id):
        return None
    lines: Sequence[str] = locked_lines or ()
    status = "given"
    if locked_lines is None and section_id == SUMMARY_SECTION_ID:
        try:
            lines, status = locked_copy_lines(), "loaded"
        except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
            lines, status = (), f"unavailable: {type(exc).__name__}: {exc}"
            _LOG.warning("detail ownership: locked resume text not loaded (%s)", status)
    decided = decide_detail_ownership(allocation_plan, locked_lines=lines)
    payload = decided.get(section_id) or {"section_id": section_id, "reserved_details": []}
    if section_id == SUMMARY_SECTION_ID:
        payload = {**payload, "locked_copy_status": status}
    return payload


__all__ = [
    "DETAIL_OWNERSHIP_KEY",
    "EVIDENCE_FIELDS",
    "LOCKED_COPY_OWNER",
    "LOCKED_SENTENCE_EVIDENCE_SHARE",
    "ROLE_SECTION_SUFFIXES",
    "SUMMARY_SECTION_ID",
    "decide_detail_ownership",
    "locked_copy_lines",
    "section_detail_ownership",
]
