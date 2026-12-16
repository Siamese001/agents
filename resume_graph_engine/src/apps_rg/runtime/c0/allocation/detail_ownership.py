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

Role scope is typed apart from those details. A role narrative whose own rows state who the role
led (a count of people, or a led group's growth: ``resume_details.role_scope_statements``) gets a
``role_scope`` entry: the people led, and, for a row whose fact is also allocated to the summary,
that fact's sentences. The narrative must say who the role led (``role_scope_gates``). The allocation
admits such a fact to the narrative of its own employer (``select_disjoint_narrative_candidates``),
so a role whose leadership fact went to the summary still reads as leading people. That derived
row lends the narrative the role's scope and nothing else: it is not evidence for rules 2 and 3
(the summary keeps every detail it had) and its wording is not reused. Its team size (the led
group's head count, as ``row_role_scope`` states it: "105 software engineers and data leaders",
or a led group's growth) is shared: the summary previews it and this one narrative backs it up,
once each (operator decision on run ea8f794a4f80, "In both. Summary keeps 'Led 105', the Slalom
section says it too"). Both payloads list it under ``shared_role_scale``. Every other section, the
role's own bullets included, still leaves it to the summary (rule 2), so it appears at most once
within the role; a count the summary must itself leave to a role section (rules 1 and 3) is not
shared. Every other detail the derived row's prose states, its charter or program counts and its
budget, portfolio, or SOW money included, is reserved for the summary unless the narrative's other
evidence already makes the narrative the owner.

The final resume also prints the early-career block as locked copy, known before any lane runs.
The summary must not restate a locked detail its own evidence names (unless the summary was
allocated it), and it receives the locked sentences whose wording its evidence shares, which its
X2 checks for restatement. Every writer and its X2 read the result from the C0 slice key
``detail_ownership``; prompts and gates live in ``prompt_validator_vocab_ssot``.

The Skills (competencies) section is a capability index: its terms name capabilities, never
figures, and it owns no detail. Its writer still sees each allocated row's evidence and the skill's
own wording, which can state a figure, count, zero outcome, or team growth another section owns
(run f2123e9f6f43 printed "Engineering organization scaling from 8 to 28" in Skills while a Unify
bullet stated the same growth). Its payload therefore reserves every such detail its rows' prose
names for the section that owns it: a summary or role section allocated it, then a role section or
the summary whose evidence names it, then the locked copy that prints it; a team's growth belongs
to the summary or role section whose rows state it. Signature terms stay out: the overlap check
counts the Skills section's signature terms in their own pool. The Skills writer is shown its
evidence without those details (``competencies_writer_text``), so no owned figure reaches a term.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from apps_rg.runtime.contracts.prompt_validator_vocab_ssot import (
    ROLE_SCALE_SHARE_RULE,
    ROLE_SCOPE_SLICE_KEY,
    SHARED_ROLE_SCALE_KEY,
)
from apps_rg.runtime.quality.resume_details import (
    ResumeDetail,
    details_for_fingerprint,
    extract_counts,
    extract_details,
    names_detail,
    prose_units,
    role_scope_statements,
    scope_statement_figures,
    without_details,
)

_LOG = logging.getLogger(__name__)

DETAIL_OWNERSHIP_KEY = "detail_ownership"
SUMMARY_SECTION_ID = "executive_summary"
COMPETENCIES_SECTION_ID = "competencies"
# Team-growth statements ("engineering organization from 8 to 28") another section owns, in the
# competencies payload. A separate key from ``role_scope``, which tells a narrative who it led.
RESERVED_ROLE_SCOPE_KEY = "reserved_role_scope"
ROLE_SECTION_SUFFIXES = ("_bullets", "_narrative")
NARRATIVE_SECTION_SUFFIX = "_narrative"
ROLE_SCOPE_KEY = ROLE_SCOPE_SLICE_KEY
# Row prose that says what a role covered. The outcome and the allocated metric are achievements.
ROLE_SCOPE_FIELDS: tuple[str, ...] = ("root_bundle_theme", "root_claim_text", "root_claim_action", "root_claim_scope")
# A role narrative's scope may also come from an approved metric outcome of one of its own role
# episodes that no section is allocated. Run 519a2dfdd69d: none of the IBM narrative's five role
# episodes stated a team size in its scope prose, while the approved metric on its own
# customer-success episode ("... across a 20-member distributed global team spanning EMEA, APAC,
# and North America") did; the narrative was never told who the role led and the role judge
# answered remit_and_mandate_framing NO. ``select_disjoint_narrative_candidates`` stamps that
# metric's text and id on the derived narrative row. Like a summary-lent row, it lends the
# narrative its scope only: it is not part of the row's evidence (``EVIDENCE_FIELDS``) and is not
# a team size the summary shares (``_shared_role_scale`` reads ``row_role_scope`` alone).
ROLE_SCOPE_METRIC_TEXT_FIELD = "root_scope_metric_text"
ROLE_SCOPE_METRIC_ID_FIELD = "root_scope_metric_outcome_id"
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
# What the Skills writer sees of one allocated row: its evidence prose and the skill's own wording.
COMPETENCIES_TEXT_FIELDS: tuple[str, ...] = (*EVIDENCE_FIELDS, "skill_label", "skill_text")
# A locked sentence goes to the summary when this share of its word 3-grams appears in the
# summary's evidence (the shared stochastic-capital early-career root scores 0.39 on every
# archived plan; every other locked sentence scores 0.0).
LOCKED_SENTENCE_EVIDENCE_SHARE = 0.10


@dataclass
class _SectionDetails:
    texts: list[str] = field(default_factory=list)
    evidence: list[ResumeDetail] = field(default_factory=list)
    allocated: list[ResumeDetail] = field(default_factory=list)
    # Details stated by derived rows whose fact is allocated to the summary (role scope only).
    summary_fact_details: list[ResumeDetail] = field(default_factory=list)


def _duplicate(a_key: str, a_context: Sequence[str], b_key: str, b_context: Sequence[str]) -> bool:
    """Same entry: same key, and for a percentage the same context (other figures ignore context)."""
    return a_key == b_key and (not a_key.endswith("%") or tuple(a_context) == tuple(b_context))


def _add(target: list[ResumeDetail], details: Sequence[ResumeDetail]) -> None:
    for detail in details:
        if not any(_duplicate(d.key, d.context, detail.key, detail.context) for d in target):
            target.append(detail)


def _is_ownership_section(section_id: str) -> bool:
    return section_id == SUMMARY_SECTION_ID or section_id.endswith(ROLE_SECTION_SUFFIXES)


def _summary_root_ids(allocation_plan: Mapping[str, Any]) -> set[str]:
    return {
        str(row.get("root_id") or "")
        for row in allocation_plan.get("assignments") or ()
        if isinstance(row, Mapping) and str(row.get("section_id") or "").strip() == SUMMARY_SECTION_ID
    } - {""}


def _lends_role_scope_only(row: Mapping[str, Any], summary_roots: set[str]) -> bool:
    """A derived (non-counting) role row whose fact is allocated to the executive summary."""
    return (
        row.get("counts_toward_global_uniqueness", True) is False
        and str(row.get("section_id") or "").strip() != SUMMARY_SECTION_ID
        and str(row.get("root_id") or "") in summary_roots
    )


def _collect(allocation_plan: Mapping[str, Any]) -> dict[str, _SectionDetails]:
    out: dict[str, _SectionDetails] = {}
    summary_roots = _summary_root_ids(allocation_plan)
    for row in allocation_plan.get("assignments") or ():
        if not isinstance(row, Mapping):
            continue
        section_id = str(row.get("section_id") or "").strip()
        if not _is_ownership_section(section_id):
            continue
        texts = [text for name in EVIDENCE_FIELDS if (text := " ".join(str(row.get(name) or "").split()))]
        bucket = out.setdefault(section_id, _SectionDetails())
        if _lends_role_scope_only(row, summary_roots):
            for text in texts:
                _add(bucket.summary_fact_details, extract_details(text))
            continue
        bucket.texts.extend(texts)
        for text in texts:
            _add(bucket.evidence, extract_details(text))
        if row.get("counts_toward_global_uniqueness", True) is not False:
            _add(bucket.allocated, details_for_fingerprint(row.get("metric_fingerprint_tokens") or (), texts))
            if section_id == SUMMARY_SECTION_ID:  # counts the summary's own allocated root states
                _add(bucket.allocated, [d for text in texts for d in extract_details(text) if d.kind == "count"])
    return out


def row_role_scope(row: Mapping[str, Any]) -> list[tuple[str, str]]:
    """(statement, who was led) pairs one allocation or candidate row's scope prose states."""
    out: list[tuple[str, str]] = []
    for name in ROLE_SCOPE_FIELDS:
        for pair in role_scope_statements(" ".join(str(row.get(name) or "").split())):
            if all(pair[0].lower() != seen[0].lower() for seen in out):
                out.append(pair)
    return out


def _metric_approved_for_section(metric: Mapping[str, Any], section_id: str) -> bool:
    authority = metric.get("authority") if isinstance(metric.get("authority"), Mapping) else {}
    eligibility = metric.get("section_eligibility")
    return (
        (metric.get("authority_pass") is True or authority.get("authority_pass") is True)
        and (metric.get("approved") is True or authority.get("approved") is True)
        and str(authority.get("approval_status") or "").upper().startswith("APPROVED")
        and authority.get("section_allowed") is True
        and authority.get("claim_eligible") is not False
        and (not isinstance(eligibility, (list, tuple)) or section_id in eligibility)
    )


def scope_metric_for_root(
    metrics: Sequence[Mapping[str, Any]],
    *,
    section_id: str,
    allocated_metric_ids: set[str] | frozenset[str],
) -> dict[str, str] | None:
    """The approved metric outcome of one role episode that states who the role led and that no
    section is allocated, as ``ROLE_SCOPE_METRIC_*`` row fields (None when there is none)."""
    ranked = sorted(
        (m for m in metrics if isinstance(m, Mapping)),
        key=lambda m: (-float(m.get("ranking_score") or 0.0), str(m.get("candidate_id") or "")),
    )
    for metric in ranked:
        metric_id = str(metric.get("candidate_id") or metric.get("metric_outcome_id") or "").strip()
        if not metric_id or metric_id in allocated_metric_ids or not _metric_approved_for_section(metric, section_id):
            continue
        for raw in (metric.get("metric"), metric.get("metric_text"), metric.get("metric_claim_text")):
            text = " ".join(str(raw or "").split())
            if text and role_scope_statements(text):
                return {ROLE_SCOPE_METRIC_ID_FIELD: metric_id, ROLE_SCOPE_METRIC_TEXT_FIELD: text}
    return None


def row_scope_metric_role_scope(row: Mapping[str, Any]) -> list[tuple[str, str]]:
    """(statement, who was led) pairs the row's stamped scope metric states (``ROLE_SCOPE_METRIC_TEXT_FIELD``)."""
    return role_scope_statements(" ".join(str(row.get(ROLE_SCOPE_METRIC_TEXT_FIELD) or "").split()))


_SCOPE_KEY_PREFIX = "scope:"


def _team_size_key(statement: str) -> str:
    """A role-scope statement's identity: its people count's detail key, or ``scope:`` for a growth."""
    counts = extract_counts(statement)
    return counts[0][0] if counts else f"{_SCOPE_KEY_PREFIX}{statement.lower()}"


def _shares_statement(statement: str, shared: Sequence[Mapping[str, Any]]) -> bool:
    """True when the shared team-size rows carry this role-scope statement."""
    return _team_size_key(statement) in {str(row.get("key") or "") for row in shared}


def _shared_role_scale(
    lent_rows: Sequence[Mapping[str, Any]], summary_reserved: Sequence[ResumeDetail]
) -> list[dict[str, Any]]:
    """The team size a narrative's summary-lent rows state (``row_role_scope``: a people count with
    its whole group, or a led group's growth): the summary previews it, the narrative backs it up.
    A count the summary must leave to a role section is not the summary's to share; no other figure
    of the fact is shared."""
    out: list[dict[str, Any]] = []
    for row in lent_rows:
        for statement, _who in row_role_scope(row):
            key = _team_size_key(statement)
            if key.startswith("count:") and names_detail(summary_reserved, ResumeDetail(key=key)):
                continue
            if all(entry["key"] != key for entry in out):
                out.append({"key": key, "context": [], "label": statement})
    return out


def _narrative_role_scope(
    allocation_plan: Mapping[str, Any],
    section_id: str,
    reserved: Sequence[Mapping[str, Any]] = (),
    shared_scale: Sequence[Mapping[str, Any]] = (),
) -> dict[str, Any] | None:
    """Who the narrative's own rows say the role led (None when no row states it)."""
    reserved_labels = {str(row.get("label") or "").lower() for row in reserved}
    rows = [row for row in allocation_plan.get("assignments") or () if isinstance(row, Mapping)]
    summary_roots = _summary_root_ids(allocation_plan)
    led: list[str] = []
    statements: list[dict[str, Any]] = []
    sentences: list[str] = []
    for row in rows:
        if str(row.get("section_id") or "").strip() != section_id:
            continue
        pairs = row_role_scope(row)
        for pair in row_scope_metric_role_scope(row):
            if all(pair[0].lower() != seen[0].lower() for seen in pairs):
                pairs.append(pair)
        if not pairs:
            continue
        root_id = str(row.get("root_id") or "")
        shared = _lends_role_scope_only(row, summary_roots)
        for statement, who in pairs:
            with_figure = not shared or _shares_statement(statement, shared_scale)
            if all(statement.lower() != seen["statement"].lower() for seen in statements):
                statements.append({
                    "statement": statement, "led": who, "root_id": root_id, "allocated_to_summary": shared,
                    "shared_with_summary": shared and with_figure,
                })
            # A summary-allocated fact's team size is shared with this narrative; a team size it
            # does not share stays reserved, so those people are named without it.
            shown = statement if with_figure and statement.lower() not in reserved_labels else who
            if shown.lower() not in {entry.lower() for entry in led}:
                led.append(shown)
        if shared:
            for name in EVIDENCE_FIELDS:
                for sentence in prose_units(" ".join(str(row.get(name) or "").split())):
                    if sentence not in sentences:
                        sentences.append(sentence)
    if not statements:
        return None
    return {"led": led, "statements": statements, "summary_fact_sentences": sentences}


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
    # The team size each narrative backs up for the summary.
    summary_roots = _summary_root_ids(allocation_plan)
    summary_reserved_details = [d for row in summary_reserved if (d := ResumeDetail.from_mapping(row)) is not None]
    shared_by_narrative: dict[str, list[dict[str, Any]]] = {}
    for sid in roles:
        if sid.endswith(NARRATIVE_SECTION_SUFFIX):
            lent = [
                row
                for row in allocation_plan.get("assignments") or ()
                if isinstance(row, Mapping)
                and str(row.get("section_id") or "").strip() == sid
                and _lends_role_scope_only(row, summary_roots)
            ]
            if rows := _shared_role_scale(lent, summary_reserved_details):
                shared_by_narrative[sid] = [
                    {**row, "section_id": sid, "owner_section_id": SUMMARY_SECTION_ID, "rule": ROLE_SCALE_SHARE_RULE}
                    for row in rows
                ]

    for sid, bucket in roles.items():  # rules 2 and 4
        shared = shared_by_narrative.get(sid, [])
        shared_details = [d for row in shared if (d := ResumeDetail.from_mapping(row)) is not None]
        reserved: list[dict[str, Any]] = []
        for detail in summary.allocated:
            if names_detail(shared_details, detail):
                continue
            if names_detail(bucket.evidence, detail) and not names_detail(bucket.allocated, detail):
                _reserve(reserved, detail, owner=SUMMARY_SECTION_ID, rule="allocated_to_summary")
        owned_here = [
            ResumeDetail.from_mapping(row) for row in summary_reserved if row["owner_section_id"] == sid
        ]
        for detail in bucket.summary_fact_details:
            if names_detail(shared_details, detail):
                continue
            if not names_detail(bucket.allocated, detail) and not names_detail([d for d in owned_here if d], detail):
                _reserve(reserved, detail, owner=SUMMARY_SECTION_ID, rule="stated_by_summary_allocated_fact")
        out[sid] = {"section_id": sid, "reserved_details": reserved}
        if shared:
            out[sid][SHARED_ROLE_SCALE_KEY] = shared
        role_scope = (
            _narrative_role_scope(allocation_plan, sid, reserved, shared) if sid.endswith(NARRATIVE_SECTION_SUFFIX) else None
        )
        if role_scope:
            out[sid][ROLE_SCOPE_KEY] = role_scope
    if shared_by_narrative:
        out[SUMMARY_SECTION_ID][SHARED_ROLE_SCALE_KEY] = [row for rows in shared_by_narrative.values() for row in rows]
    return out


def _row_texts(row: Mapping[str, Any], fields: Sequence[str]) -> list[str]:
    return [text for name in fields if (text := " ".join(str(row.get(name) or "").split()))]


def _clauses(text: str) -> list[str]:
    """The " | "-joined clauses of a skill's wording (capability, phrases, source snippets): each is
    its own unit of prose, so a snippet's leading verb reads as a sentence start."""
    return [part for raw in str(text or "").split("|") if (part := " ".join(raw.split()))]


def decide_competencies_detail_ownership(
    allocation_plan: Mapping[str, Any],
    *,
    locked_lines: Sequence[str] = (),
) -> dict[str, Any]:
    """The competencies payload: details its rows' prose names that another section owns.

    A detail goes to the first owner in this order: a summary or role section allocated it; a role
    section, then the summary, whose evidence names it (the role section wins a shared unallocated
    detail, as rule 3 decides); the locked copy that prints it. A team-growth statement goes to the
    summary or role section whose rows state the same figures, then to the locked copy.
    """
    by_section = _collect(allocation_plan)
    summary = by_section.get(SUMMARY_SECTION_ID, _SectionDetails())
    roles = [(sid, by_section[sid]) for sid in sorted(by_section) if sid != SUMMARY_SECTION_ID]
    allocated_owners = [(SUMMARY_SECTION_ID, summary), *roles]
    evidence_owners = [*roles, (SUMMARY_SECTION_ID, summary)]
    locked_details = [d for line in locked_lines for d in extract_details(line)]

    rows = [
        row
        for row in allocation_plan.get("assignments") or ()
        if isinstance(row, Mapping) and str(row.get("section_id") or "").strip() == COMPETENCIES_SECTION_ID
    ]
    texts = [clause for row in rows for text in _row_texts(row, COMPETENCIES_TEXT_FIELDS) for clause in _clauses(text)]

    reserved: list[dict[str, Any]] = []
    for detail in (d for text in texts for d in extract_details(text) if d.kind != "sig"):
        owner = next((sid for sid, bucket in allocated_owners if names_detail(bucket.allocated, detail)), "")
        rule = "allocated_to_section"
        if not owner:
            owner = next((sid for sid, bucket in evidence_owners if names_detail(bucket.evidence, detail)), "")
            rule = "named_by_section_evidence"
        if not owner and names_detail(locked_details, detail):
            owner, rule = LOCKED_COPY_OWNER, "stated_by_locked_copy"
        if owner:
            _reserve(reserved, detail, owner=owner, rule=rule)

    scope_owner: dict[tuple[str, ...], str] = {}
    other_rows = [
        row
        for row in allocation_plan.get("assignments") or ()
        if isinstance(row, Mapping) and _is_ownership_section(str(row.get("section_id") or "").strip())
    ]
    other_rows.sort(key=lambda row: (str(row.get("section_id") or "").strip() != SUMMARY_SECTION_ID, str(row.get("section_id") or "")))
    for row in other_rows:
        for text in _row_texts(row, EVIDENCE_FIELDS):
            for statement, _who in role_scope_statements(text):
                scope_owner.setdefault(scope_statement_figures(statement), str(row.get("section_id") or "").strip())
    for line in locked_lines:
        for statement, _who in role_scope_statements(line):
            scope_owner.setdefault(scope_statement_figures(statement), LOCKED_COPY_OWNER)
    reserved_scope: list[dict[str, Any]] = []
    for text in texts:
        for statement, who in role_scope_statements(text):
            owner = scope_owner.get(scope_statement_figures(statement), "")
            if owner and all(statement.lower() != row["statement"].lower() for row in reserved_scope):
                reserved_scope.append({"statement": statement, "led": who, "owner_section_id": owner})
    return {
        "section_id": COMPETENCIES_SECTION_ID,
        "reserved_details": reserved,
        RESERVED_ROLE_SCOPE_KEY: reserved_scope,
    }


def section_detail_ownership(
    allocation_plan: Mapping[str, Any],
    *,
    section_id: str,
    locked_lines: Sequence[str] | None = None,
) -> dict[str, Any] | None:
    """The ``detail_ownership`` slice payload for ``section_id`` (None outside summary, role, and
    competencies lanes).

    The summary's and the competencies payloads record ``locked_copy_status``. When the locked
    resume text cannot be loaded they still get their section ownership, without the locked-copy
    checks, and the status names the reason instead of failing the allocation.
    """
    is_competencies = section_id == COMPETENCIES_SECTION_ID
    if not (_is_ownership_section(section_id) or is_competencies):
        return None
    lines: Sequence[str] = locked_lines or ()
    status = "given"
    reads_locked_copy = section_id == SUMMARY_SECTION_ID or is_competencies
    if locked_lines is None and reads_locked_copy:
        try:
            lines, status = locked_copy_lines(), "loaded"
        except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
            lines, status = (), f"unavailable: {type(exc).__name__}: {exc}"
            _LOG.warning("detail ownership: locked resume text not loaded (%s)", status)
    if is_competencies:
        payload = decide_competencies_detail_ownership(allocation_plan, locked_lines=lines)
    else:
        decided = decide_detail_ownership(allocation_plan, locked_lines=lines)
        payload = decided.get(section_id) or {"section_id": section_id, "reserved_details": []}
    if reads_locked_copy:
        payload = {**payload, "locked_copy_status": status}
    return payload


def competencies_writer_text(text: str, ownership: Mapping[str, Any] | None) -> str:
    """``text`` as the Skills writer is shown it: without the details another section owns.

    ``ownership`` is the competencies slice's ``detail_ownership`` payload. Prompt input only: the
    grounding gate still scores terms against the full verified text, and removing words keeps the
    shown text a subset of it.
    """
    body = " ".join(str(text or "").split())
    if not isinstance(ownership, Mapping) or not body:
        return body
    details = [d for raw in ownership.get("reserved_details") or () if (d := ResumeDetail.from_mapping(raw)) is not None]
    statements = [
        str(row.get("statement") or "")
        for row in ownership.get(RESERVED_ROLE_SCOPE_KEY) or ()
        if isinstance(row, Mapping) and row.get("statement")
    ]
    return " | ".join(without_details(clause, details, scope_statements=statements) for clause in _clauses(body))


__all__ = [
    "COMPETENCIES_SECTION_ID",
    "COMPETENCIES_TEXT_FIELDS",
    "DETAIL_OWNERSHIP_KEY",
    "EVIDENCE_FIELDS",
    "NARRATIVE_SECTION_SUFFIX",
    "ROLE_SCOPE_FIELDS",
    "ROLE_SCOPE_KEY",
    "ROLE_SCOPE_METRIC_ID_FIELD",
    "ROLE_SCOPE_METRIC_TEXT_FIELD",
    "LOCKED_COPY_OWNER",
    "LOCKED_SENTENCE_EVIDENCE_SHARE",
    "RESERVED_ROLE_SCOPE_KEY",
    "ROLE_SECTION_SUFFIXES",
    "SHARED_ROLE_SCALE_KEY",
    "SUMMARY_SECTION_ID",
    "competencies_writer_text",
    "decide_competencies_detail_ownership",
    "decide_detail_ownership",
    "locked_copy_lines",
    "row_role_scope",
    "row_scope_metric_role_scope",
    "scope_metric_for_root",
    "section_detail_ownership",
]
