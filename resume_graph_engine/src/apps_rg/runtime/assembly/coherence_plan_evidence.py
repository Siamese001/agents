"""What the whole-resume review reads from the run's sealed allocation plan.

Run 49 passed every section and was refused by this review for three things the plan already answered:
the IBM narrative's team fact reached the section's writer and judges but not this packet, which called
its figure unbacked; one percentage that measures two different results was read as a repeat; and the
review picked its own list of what the role needs. The plan is digest-checked against the plan the
assembled sections were written from. Ids a draft cites can only point at verified evidence, and in a role
section only at evidence of that role's own employer.
"""
from __future__ import annotations

import re
from collections.abc import Iterable, Mapping, Sequence
from functools import lru_cache
from itertools import combinations
from pathlib import Path
from typing import Any, NamedTuple

from apps_rg.config.runtime_env import get_runtime_env_str
from apps_rg.runtime.assembly.coherence_figure_evidence import figure_keys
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
from apps_rg.runtime.judges.ibm_held_source_mask import mask_ibm_held_figures
from apps_rg.runtime.quality.resume_details import ResumeDetail, extract_details, prose_units
from apps_rg.runtime.quality.text_units import extract_content_stems
from apps_rg.runtime.sections.role_episode_bundle_registry import role_episode_bundles_by_id
from apps_rg.runtime.sections.section_evidence_texts import bundle_texts, section_evidence_texts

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
# "bul_ibm_001_metric_0efc6f9a" is the metric row of slot "bul_ibm_001".
_SLOT_SATELLITE_RE = re.compile(r"(?<=\d)_metric_[0-9a-f]+$")
_ROLE_SECTION_SUFFIXES = ("_bullets", "_narrative")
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


@lru_cache(maxsize=1)
def _skill_rows_by_id() -> dict[str, dict[str, Any]]:
    from apps_rg.fact_inventory.augmented_skills_graph import load_augmented_skills_graph

    return {str(r.get("skill_id") or ""): r for r in load_augmented_skills_graph().get("skill_rows") or () if isinstance(r, dict)}


class EvidenceSources:
    """Which role episode, and so which employer, each evidence id belongs to.

    A claim cites a bullet slot (``bul_*``), a metric node, a ledger fact or a role episode bundle for the same
    piece of work, so ids are compared by the bundles they resolve to. Slots and facts are resolved from the
    sealed plan's assignments, metric nodes and facts from the bundles themselves.
    """

    def __init__(self, plan: Mapping[str, Any] | None, metric_index: Mapping[str, Mapping[str, Any]]) -> None:
        self._bundles = role_episode_bundles_by_id()
        self._roots: dict[str, set[str]] = {}
        self._section_employers: dict[str, set[str]] = {}
        for root, bundle in self._bundles.items():
            for source in (*(bundle.get("linked_metric_outcome_ids") or ()), *(bundle.get("linked_source_fact_ids") or ())):
                self._roots.setdefault(str(source), set()).add(root)
        for metric_id, node in metric_index.items():
            if root := str(node.get("role_episode_bundle_id") or ""):
                self._roots.setdefault(metric_id, set()).add(root)
        for row in (plan or {}).get("assignments") or ():
            root = str(row.get("root_id") or "") if isinstance(row, Mapping) else ""
            if not root:
                continue
            unit = str(row.get("claim_unit_id") or "")
            for source in (unit, unit.rsplit(":", 1)[-1], str(row.get("fact_id") or "")):
                if source:
                    self._roots.setdefault(source, set()).add(root)
            if employer := self._employer(root):
                self._section_employers.setdefault(str(row.get("section_id") or ""), set()).add(employer)

    def _employer(self, root: str) -> str:
        return str((self._bundles.get(root) or {}).get("employer") or "")

    def roots(self, source_id: str) -> frozenset[str]:
        """The bundles ``source_id`` belongs to, or the id itself when no bundle names it."""
        found: set[str] = set()
        for part in (p.strip() for p in str(source_id or "").split(",")):
            slot = _SLOT_SATELLITE_RE.sub("", part)
            if part:
                found |= self._roots.get(part) or self._roots.get(slot) or {slot}
        return frozenset(found)

    def employers(self, source_id: str) -> list[str]:
        return sorted({employer for root in self.roots(source_id) if (employer := self._employer(root))})

    def approved_texts(self, source_id: str) -> list[tuple[str, str]]:
        """(role episode id, text) for the work ``source_id`` names, as its section's own judges read it.

        Only a role episode the career inventory marks active: one held back is no evidence for any reader.
        """
        return [
            (root, text)
            for root in sorted(self.roots(source_id))
            if str((bundle := self._bundles.get(root) or {}).get("activation_status") or "").startswith("ACTIVE")
            for text in bundle_texts(bundle)
        ]

    @staticmethod
    def skill_texts(skill_id: str) -> list[str]:
        """The source sentences of a skill row the Skills section's own packet shows, by that packet's own test.

        A sentence with a figure is left out: a figure is proved by the fact or metric that states it, never by
        a skill's wording.
        """
        from apps_rg.runtime.sections.competency_capability_evidence import skills_section_source_sentences

        row = _skill_rows_by_id().get(str(skill_id or "").strip()) or {}
        return [text for text in skills_section_source_sentences(skill_id, row) if not re.search(r"\d", text)]

    def allowed_in(self, section_id: str, source_id: str) -> bool:
        """False when a role section's draft names evidence of work done for another employer.

        Only the draft's own ids can bring such evidence in, and shown beside the claim it would read as proof
        of it. A section that covers the whole career (headline, summary, skills) may use any employer's.
        """
        if not section_id.endswith(_ROLE_SECTION_SUFFIXES):
            return True
        own, named = self._section_employers.get(section_id), self.employers(source_id)
        return not own or not named or bool(own & set(named))


def approved_claims_the_section_judges_read(facts: Sequence[Mapping[str, Any]], section_id: str) -> list[tuple[str, str]]:
    """(source id, approved claim) the summary's own judge packet puts beside its fact rows.

    A summary fact cites a role episode, and the approved claims behind it stand in ``display_override_text``, which
    only the summary's writer and judges were given. This review called the insurance-assistant sentence and "in the
    first year" unsupported while the section judges had read the approved claim for each. Same producer, same text.
    """
    if section_id != "executive_summary":
        return []
    from apps_rg.runtime.judges.executive_summary_judge_packet import enrich_allowed_fact_packet_for_judges

    return [
        (str(row.get("fact_id") or ""), text)
        for row in enrich_allowed_fact_packet_for_judges(list(facts))
        if (text := str(row.get("display_override_text") or "").strip())
    ]


def section_evidence(
    snapshot: Mapping[str, Any],
    metric_index: Mapping[str, Mapping[str, Any]],
    sources: EvidenceSources,
    *,
    section_id: str,
    allocated_texts: Iterable[tuple[str, str]] = (),
    own_facts_only: bool = False,
) -> list[tuple[str, str]]:
    """(source id, verified text) for one section: what its plan and claims cite, then its sealed allocation.

    ``own_facts_only`` reads a plan that has fact rows by those rows alone: a sliced plan also names the
    candidates its section was not given.
    """
    plan = snapshot.get("selected_fact_plan")
    plan = plan if isinstance(plan, Mapping) else {}
    if own_facts_only and plan.get("facts"):
        plan = {key: plan.get(key) for key in ("facts", "allocation_assignments")}
    return [
        (source, str(mask_ibm_held_figures(text, source_id=source, section_id=section_id)))
        for source, text in (
            *section_evidence_texts(plan, snapshot.get("claim_ledger"), metric_index=metric_index),
            *allocated_texts,
        )
        if sources.allowed_in(section_id, source)
    ]


def section_verified_statements(
    claims: Sequence[Mapping[str, Any]],
    evidence: Iterable[tuple[str, str]],
    sources: EvidenceSources,
    *,
    section_id: str,
    skill_ids: Iterable[str] = (),
) -> list[dict[str, str]]:
    """The verified sentences behind each claim, each with its source and employer.

    A packet fact row holds one claim line, so run 49's packet named neither the client nor the platform move
    of a bullet its writer took whole from the slot's proof text, and the review called it invented. For each
    claim, the sentences that cover most of its words are carried, until none covers another word. The text
    is always the evidence's own: a claim with nothing behind it gets no statement that says what it says.
    Every statement of the sources the claim itself cites is carried too: a Slalom bullet was called unsupported
    on personal data because its source's one sentence about it covered no word another had not. ``skill_ids``
    are the skills the plan gave a Skills section, whose rows cite a skill and not only a fact: a row on data
    catalogs was called unsupported while its skill's own sentence stayed out of the packet.
    """
    sentences: dict[str, str] = {}

    def add(source: str, text: str) -> list[str]:
        added = []
        for part in _STATEMENT_BREAK_RE.split(text):
            # A held figure is no evidence for any reader, in whichever section cites the work.
            sentence = " ".join(str(mask_ibm_held_figures(part, source_id=source, section_id=section_id)).split())
            if len(sentence.split()) >= MIN_STATEMENT_WORDS and not _WRITING_GUIDANCE_RE.search(sentence):
                sentences.setdefault(sentence, source)
                added.append(sentence)
        return added

    given = [(source, sentence) for source, text in evidence for sentence in add(source, text)]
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
    for claim in claims:
        for cited in (str(c) for c in claim.get("source_fact_ids") or ()):
            if not sources.allowed_in(section_id, cited):
                continue
            own = [sentence for source, sentence in given if source == cited]
            for sentence in (*own, *(s for root, text in sources.approved_texts(cited) for s in add(root, text))):
                kept.setdefault(sentence, sentences[sentence])
    for skill_id in skill_ids:
        for sentence in (s for text in sources.skill_texts(skill_id) for s in add(skill_id, text)):
            kept.setdefault(sentence, sentences[sentence])
    return [
        {
            "source_id": source,
            "employer": ", ".join(sources.employers(source)),
            "statement": sentence[:MAX_STATEMENT_CHARS],
        }
        for sentence, source in kept.items()
    ]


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


class _FigureUse(NamedTuple):
    """One figure one section states: its words, and the verified evidence that states the figure."""

    section_id: str
    unit: str
    figures: frozenset[str]
    roots: frozenset[str]
    sentences: frozenset[str]
    detail: ResumeDetail


def _figure_source(
    figure: str, cited: Iterable[str], evidence: Sequence[tuple[str, str]], sources: EvidenceSources
) -> tuple[frozenset[str], frozenset[str]]:
    """(role episodes, sentences) of the evidence that states ``figure``: what the claim cites, else the section's."""
    stating = [
        (sources.roots(source), " ".join(sentence.lower().split()))
        for source, text in evidence
        for sentence in _STATEMENT_BREAK_RE.split(text)
        if figure in figure_keys(sentence)
    ]
    cited_roots = {root for source in cited for root in sources.roots(source)}
    rows = [row for row in stating if row[0] & cited_roots] or stating
    return frozenset(root for roots, _ in rows for root in roots), frozenset(sentence for _, sentence in rows)


def _figure_uses(
    section_evidence_rows: Sequence[Mapping[str, Any]],
    evidence_by_section: Mapping[str, Sequence[tuple[str, str]]],
    sources: EvidenceSources,
) -> list[_FigureUse]:
    uses = []
    for section in section_evidence_rows:
        section_id = str(section.get("section_id") or "")
        evidence = evidence_by_section.get(section_id) or ()
        stated = {figure for _, text in evidence for figure in figure_keys(text)}
        for claim in section.get("visible_claims") or ():
            cited = [str(s) for s in claim.get("source_fact_ids") or ()]
            for unit in prose_units(str(claim.get("claim_text") or "")):
                figures = frozenset(figure_keys(unit))
                for detail in [d for d in extract_details(unit) if d.is_percentage] + _bare_numbers(unit):
                    figure = next(iter(figure_keys(detail.key.split(":", 1)[1])), "")
                    # A sentence with any figure its evidence does not state has no known source for the rest.
                    found = _figure_source(figure, cited, evidence, sources) if figures <= stated else (frozenset(), frozenset())
                    uses.append(_FigureUse(section_id, unit, figures, *found, detail))
    return uses


def _known_to_differ(left: _FigureUse, right: _FigureUse) -> bool:
    """True only when verified evidence shows two uses of a figure are two results."""
    return bool(
        left.roots
        and right.roots
        and not left.roots & right.roots
        and not left.sentences & right.sentences
        and len(left.figures & right.figures) == 1  # "from 8 to 28" twice is one change, whatever is cited
        and _different_results(left.detail, right.detail)
    )


def same_number_different_results(
    section_evidence_rows: Sequence[Mapping[str, Any]],
    evidence_by_section: Mapping[str, Sequence[tuple[str, str]]],
    sources: EvidenceSources,
) -> list[dict[str, Any]]:
    """Percentages and bare numbers two sections state for different things, each use with its words.

    Uses are listed only when the verified evidence that states the figure belongs to different role episodes
    and their words measure different things (for a percentage, the overlap check's own comparison
    ``ResumeDetail.same_detail``; for a bare number, no word in common around it). Words alone never decide: a
    repeat can be reworded. A money figure is never listed. A figure with any use whose evidence is shared or
    not found is left out whole: it may be a repeat.
    """
    by_figure: dict[str, list[_FigureUse]] = {}
    for use in _figure_uses(section_evidence_rows, evidence_by_section, sources):
        by_figure.setdefault(use.detail.key, []).append(use)
    return [
        {"figure": key.split(":", 1)[1], "uses": [{"section_id": use.section_id, "states": use.unit} for use in uses]}
        for key, uses in by_figure.items()
        if len({use.section_id for use in uses}) > 1 and all(_known_to_differ(a, b) for a, b in combinations(uses, 2))
    ]


__all__ = [
    "ALLOCATION_PLAN_UNAVAILABLE",
    "EvidenceSources",
    "approved_claims_the_section_judges_read",
    "allocated_facts",
    "bound_allocation_plan",
    "plan_evidence_texts",
    "same_number_different_results",
    "section_evidence",
    "section_plan_digests",
    "section_role_scope_evidence",
    "section_verified_statements",
]
