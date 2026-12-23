"""What the whole-resume review reads from the run's sealed allocation plan.

Run 49 passed every section and was refused by this review for three things the plan already answered:
the IBM narrative's team fact reached the section's writer and judges but not this packet, which called
its figure unbacked; one percentage that measures two different results was read as a repeat; and the
review picked its own list of what the role needs. The plan is digest-checked against the plan the
assembled sections were written from, so nothing a draft says can add evidence here.
"""
from __future__ import annotations

import re
from collections.abc import Iterable, Mapping, Sequence
from itertools import combinations
from pathlib import Path
from typing import Any

from apps_rg.config.runtime_env import get_runtime_env_str
from apps_rg.runtime.c0.allocation.contracts_and_validation import (
    ALLOCATION_PLAN_ENV,
    ResumeGraphAllocationError,
    load_resume_graph_allocation_plan,
)
from apps_rg.runtime.c0.allocation.detail_ownership import section_detail_ownership
from apps_rg.runtime.c0.allocation.section_role_needs import is_narrative_section
from apps_rg.runtime.contracts.prompt_validator_vocab_ssot import (
    DETAIL_OWNERSHIP_SLICE_KEY,
    role_scope_judge_evidence,
)
from apps_rg.runtime.contracts.metric_lexical_primitives import redact_ibm_held_figures
from apps_rg.runtime.quality.resume_details import ResumeDetail, extract_details, prose_units
from apps_rg.runtime.quality.text_units import extract_content_stems
from apps_rg.runtime.sections.section_evidence_texts import section_evidence_texts

ALLOCATION_PLAN_UNAVAILABLE = "coherence_review_allocation_plan_unavailable"
# Verified statements carried per claim.
MAX_STATEMENTS_PER_CLAIM = 6
MAX_STATEMENT_CHARS = 420
MIN_STATEMENT_WORDS = 4  # shorter text is a label, not a statement of work
_STATEMENT_BREAK_RE = re.compile(r"(?<=[.;])\s+|\n+|\s\|\s")
# Words that mark a sentence as guidance to a writer, not a statement of work.
_WRITING_GUIDANCE_RE = re.compile(r"metric_outcome_id|^(?:Frame|Surface)\b")
# A bare number ("8", "28", "20-member"): no currency, percentage or decimal part, and not a year.
_BARE_NUMBER_RE = re.compile(r"(?<![\w$.,/])(?!(?:19|20)\d\d\b)(\d{1,6})(?![\d,.]*\d|\s?(?:%|percent\b)|\w)")
_NUMBER_CONTEXT_WORDS = 4
_SAVED_PLAN = Path("resume_graph_allocation") / "resume_graph_allocation_plan.json"


def section_plan_digests(final_resume: Mapping[str, Any]) -> list[str]:
    """The allocation plan digests the assembled sections record, each once."""
    found: list[str] = []
    for section in final_resume.get("sections") or ():
        snapshot = section.get("l2_output_snapshot") if isinstance(section, Mapping) else None
        digest = str(snapshot.get("resume_graph_allocation_plan_digest") or "").strip() if isinstance(snapshot, Mapping) else ""
        if digest and digest not in found:
            found.append(digest)
    return found


def bound_allocation_plan(final_resume: Mapping[str, Any], final_resume_path: Path | None) -> tuple[dict[str, Any] | None, str]:
    """(the sealed plan the sections were written from, why it is missing).

    Read beside the assembled resume, else from the plan this process is bound to. Sections that record no
    plan need none; sections that record one and cannot be matched to it leave the review without the role
    needs and evidence it grades against, which is a reason, never a silent pass.
    """
    digests = section_plan_digests(final_resume)
    if not digests:
        return None, ""
    if len(digests) > 1:
        return None, f"{ALLOCATION_PLAN_UNAVAILABLE}: the sections record {len(digests)} different plans"
    refs = [final_resume_path.parent.parent / _SAVED_PLAN] if final_resume_path is not None else []
    if bound := str(get_runtime_env_str(ALLOCATION_PLAN_ENV) or "").strip():
        refs.append(Path(bound))
    problem = "no saved plan found"
    for ref in refs:
        if not ref.is_file():
            continue
        try:
            plan = load_resume_graph_allocation_plan(ref)
        except ResumeGraphAllocationError as exc:
            problem = str(exc)
            continue
        if str(plan.get("allocation_plan_digest") or "") == digests[0]:
            return plan, ""
        problem = "the saved plan is not the one the sections record"
    return None, f"{ALLOCATION_PLAN_UNAVAILABLE}: {problem}"


def _assignments(plan: Mapping[str, Any], section_id: str) -> list[Mapping[str, Any]]:
    return [a for a in plan.get("assignments") or () if isinstance(a, Mapping) and a.get("section_id") == section_id]


def allocated_facts(plan: Mapping[str, Any], section_id: str) -> list[dict[str, Any]]:
    """The section's allocated facts as packet fact rows, one per work statement."""
    out: dict[str, dict[str, Any]] = {}
    for row in _assignments(plan, section_id):
        claim = str(row.get("root_claim_text") or "").strip()
        if not claim:
            continue
        entry = out.setdefault(
            claim,
            {
                "fact_id": str(row.get("fact_id") or ""),
                "claim_text": claim,
                "employer_lane": str(row.get("employer_lane") or ""),
                "source_fact_ids": [],
                "graph_skill_node_ids": [],
                "metric_outcome_ids": [],
                "metric_values": [],
                "allocation_claim_unit_ids": [],
                "verification_status": "SEALED_ALLOCATION_PLAN",
            },
        )
        for key, value in (
            ("source_fact_ids", row.get("fact_id")),
            ("graph_skill_node_ids", row.get("skill_id")),
            ("metric_outcome_ids", row.get("metric_outcome_id")),
            ("metric_outcome_ids", row.get("root_scope_metric_outcome_id")),
            ("metric_values", row.get("metric_text")),
            ("metric_values", row.get("bullet_proof_text")),
            ("metric_values", row.get("root_scope_metric_text")),
            ("allocation_claim_unit_ids", row.get("claim_unit_id")),
        ):
            text = str(value or "").strip()
            if text and text not in entry[key]:
                entry[key].append(text)
    return list(out.values())


def section_role_scope_evidence(plan: Mapping[str, Any], section_id: str) -> dict[str, Any] | None:
    """The role-scope evidence a role narrative's own writer and judges had (None when it names no group)."""
    if not is_narrative_section(section_id):
        return None
    ownership = section_detail_ownership(plan, section_id=section_id)
    return role_scope_judge_evidence({DETAIL_OWNERSHIP_SLICE_KEY: ownership}) if ownership else None


def plan_evidence_texts(facts: Iterable[Mapping[str, Any]], role_scope: Mapping[str, Any] | None) -> list[tuple[str, str]]:
    """(source id, verified text) pairs the figure check reads after the section's own plan."""
    out = [
        (str(row.get("fact_id") or ""), str(text))
        for row in facts
        for text in (row.get("claim_text"), *(row.get("metric_values") or ()))
        if str(text or "").strip()
    ]
    for group in (role_scope or {}).get("groups") or ():
        source = ", ".join(group.get("source_ids") or ())
        out.extend((source, str(text)) for text in group.get("evidence") or ())
    return out


def section_verified_statements(
    snapshot: Mapping[str, Any],
    claims: Sequence[Mapping[str, Any]],
    metric_index: Mapping[str, Mapping[str, Any]],
    *,
    section_id: str,
    allocated_texts: Iterable[tuple[str, str]] = (),
) -> list[dict[str, str]]:
    """The verified sentences behind each claim, from everything the section was built from.

    A packet fact row holds one claim line, so run 49's packet named neither the client nor the platform move
    of a bullet its writer took whole from the slot's proof text, and the review called it invented. For each
    claim, the sentences that cover most of its words are carried, until none covers another word. The text
    is always the evidence's own: a claim with nothing behind it gets no statement that says what it says.
    """
    plan = snapshot.get("selected_fact_plan")
    plan = plan if isinstance(plan, Mapping) else {}
    if plan.get("facts"):
        # Only what the section's own facts name: a sliced plan also names other employers' candidates.
        plan = {key: plan.get(key) for key in ("facts", "allocation_assignments")}
    sentences: dict[str, str] = {}
    for source, text in (
        *section_evidence_texts(plan, snapshot.get("claim_ledger"), metric_index=metric_index),
        *allocated_texts,
    ):
        for part in _STATEMENT_BREAK_RE.split(text):
            sentence = " ".join(part.split())
            if section_id.startswith("ibm_"):  # a held figure is no evidence for any reader
                sentence = redact_ibm_held_figures(sentence)
            if len(sentence.split()) >= MIN_STATEMENT_WORDS and not _WRITING_GUIDANCE_RE.search(sentence):
                sentences.setdefault(sentence, source)
    stems = {sentence: set(extract_content_stems(sentence)) for sentence in sentences}
    kept: dict[str, str] = {}
    for claim in claims:
        open_words = set(extract_content_stems(str(claim.get("claim_text") or "")))
        for _ in range(MAX_STATEMENTS_PER_CLAIM):
            best = max(stems, key=lambda s: (len(stems[s] & open_words), -len(s)), default="")
            if not stems.get(best, set()) & open_words:
                break
            open_words -= stems[best]
            kept.setdefault(best, sentences[best])
    return [{"source_id": source, "statement": sentence[:MAX_STATEMENT_CHARS]} for sentence, source in kept.items()]


def _bare_numbers(unit: str) -> list[ResumeDetail]:
    """Each bare number a unit states, with the words around it as its context."""
    out = []
    for match in _BARE_NUMBER_RE.finditer(unit):
        near = [*unit[: match.start()].split()[-_NUMBER_CONTEXT_WORDS:], *unit[match.end() :].split()[:_NUMBER_CONTEXT_WORDS]]
        words = tuple(stem for stem in extract_content_stems(" ".join(near)) if not stem.isdigit())
        out.append(ResumeDetail(key=f"bare:{match.group(1)}", context=words))
    return out


def _different_results(left: ResumeDetail, right: ResumeDetail) -> bool:
    if left.key.startswith("bare:"):
        return bool(left.context and right.context) and not set(left.context) & set(right.context)
    return not left.same_detail(right)


def _figure_uses(section_evidence: Sequence[Mapping[str, Any]]) -> list[tuple[str, str, frozenset[str], ResumeDetail]]:
    uses = []
    for section in section_evidence:
        for claim in section.get("visible_claims") or ():
            sources = frozenset(str(s) for s in claim.get("source_fact_ids") or ())
            for unit in prose_units(str(claim.get("claim_text") or "")):
                details = [d for d in extract_details(unit) if d.is_percentage] + _bare_numbers(unit)
                uses.extend((str(section.get("section_id") or ""), unit, sources, d) for d in details)
    return uses


def same_number_different_results(section_evidence: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """Percentages and bare numbers two sections state for different things, each use with its words.

    Uses are listed only when they measure different things (for a percentage, the overlap check's own
    comparison ``ResumeDetail.same_detail``; for a bare number, no word in common around it) and their claims
    cite no evidence in common. A money figure is never listed. A figure with any use that does
    collide with another section's, or that cites the same evidence, is left out whole: it may be a repeat.
    """
    by_figure: dict[str, list[tuple[str, str, frozenset[str], ResumeDetail]]] = {}
    for use in _figure_uses(section_evidence):
        by_figure.setdefault(use[3].key, []).append(use)
    rows: list[dict[str, Any]] = []
    for key, uses in by_figure.items():
        if len({u[0] for u in uses}) < 2:
            continue
        distinct = all(
            a[2] and b[2] and not a[2] & b[2] and _different_results(a[3], b[3]) for a, b in combinations(uses, 2)
        )
        if distinct:
            rows.append(
                {"figure": key.split(":", 1)[1], "uses": [{"section_id": sid, "states": unit} for sid, unit, _, _ in uses]}
            )
    return rows


__all__ = [
    "ALLOCATION_PLAN_UNAVAILABLE",
    "allocated_facts",
    "bound_allocation_plan",
    "plan_evidence_texts",
    "same_number_different_results",
    "section_plan_digests",
    "section_role_scope_evidence",
    "section_verified_statements",
]
