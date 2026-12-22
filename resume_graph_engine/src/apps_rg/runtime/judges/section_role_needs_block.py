"""One text for the fixed role-needs list, read by a section's writer and by both of its judges.

The list is built and sealed with the allocation plan (``c0/allocation/section_role_needs.py``). This
module says what the list means for the section's omission check and renders it. The shared judge
archetypes keep the check's own question, weight and pass mark; this text only fixes what "the target
role needs" refers to, so a fact outside the list is not an omission and a listed need left out is.
"""
from __future__ import annotations

from pathlib import Path
from typing import Any, Mapping, Sequence

from apps_rg.config.runtime_env import get_runtime_env_str
from apps_rg.runtime.c0.allocation.section_role_needs import (
    BRIEF_SOURCE,
    CLOSEST_TIER,
    SECTION_NEED_LIMITS,
    SECTION_ROLE_NEEDS_KEY,
    role_needs_for_section,
)

ROLE_NEEDS_HEADING = "FIXED ROLE NEEDS"
# The check of each judge profile that asks whether the section covers what the role needs.
OMISSION_CHECK_BY_SECTION: Mapping[str, str] = {
    "headline": "target_mandate_alignment",
    "executive_summary": "mandate_fit_without_clutter",
    "competencies": "target_role_relevance",
}
BULLETS_OMISSION_CHECK = "mandate_relevant_selection"
_SOURCE_LABEL = {BRIEF_SOURCE: "company research, source's own words"}
_HOW_SHOWN = {
    "headline": "a pillar names that work specifically enough to recognize it",
    "competencies": "a listed term names that work specifically enough to recognize it",
}
_HOW_SHOWN_DEFAULT = "a sentence or bullet states that work specifically enough to recognize it"


class SectionRoleNeedsMissing(ValueError):
    """A section whose judges grade omissions against the fixed list has no list."""


def takes_role_needs(section_id: str) -> bool:
    """True for a section whose omission check is graded against the fixed list."""
    return section_id in SECTION_NEED_LIMITS or section_id.endswith("_bullets")


def omission_check_id(section_id: str) -> str:
    return OMISSION_CHECK_BY_SECTION.get(section_id, BULLETS_OMISSION_CHECK)


def section_role_needs(section_id: str, source: Mapping[str, Any] | None = None) -> list[dict[str, Any]]:
    """The section's sealed list: the one ``source`` carries (a sliced section plan, or a judge packet's
    targeting context), else the allocation plan this run is bound to, whose digest is checked on load."""
    if not takes_role_needs(section_id):
        return []
    carried = source.get(SECTION_ROLE_NEEDS_KEY) if isinstance(source, Mapping) else None
    if carried:
        return [dict(entry) for entry in carried]
    from apps_rg.runtime.c0.allocation.contracts_and_validation import (
        ALLOCATION_PLAN_ENV,
        load_resume_graph_allocation_plan,
    )

    ref = str(get_runtime_env_str(ALLOCATION_PLAN_ENV) or "").strip()
    return role_needs_for_section(load_resume_graph_allocation_plan(Path(ref)), section_id) if ref else []


def require_section_role_needs(section_id: str, needs: Sequence[Mapping[str, Any]]) -> None:
    """Refuse a live judge call for a section whose omission check has no list to grade against."""
    if takes_role_needs(section_id) and not needs:
        raise SectionRoleNeedsMissing(f"{section_id}: no fixed role-needs list; the omission check cannot be graded")


# A section whose evidence states no ask outright lists the nearest one: the work is what it must show.
_CLOSEST_ASK_JUDGE_RULE = (
    "- A need marked 'Closest part of the ask' is shown when the named work itself is recognizable; the draft must "
    "not claim more than that work to reach the ask."
)
_CLOSEST_ASK_WRITER_RULE = (
    "- For a need marked 'Closest part of the ask', state the named work itself plainly; do not claim the ask."
)


def _has_closest_ask(needs: Sequence[Mapping[str, Any]]) -> bool:
    return any(need.get("match_tier") == CLOSEST_TIER for need in needs)


def _render_needs(needs: Sequence[Mapping[str, Any]]) -> list[str]:
    lines: list[str] = []
    for number, need in enumerate(needs, start=1):
        label = _SOURCE_LABEL.get(str(need.get("source") or ""), "job posting")
        lines.append(f'{number}. Ask ({label}): "{need.get("ask")}"')
        label = "Closest part of the ask" if need.get("match_tier") == CLOSEST_TIER else "Part this section must show"
        lines.append(f"   {label}: {'; '.join(need.get('answered_part') or ())}")
        lines.append(f"   Verified work that answers it: {need.get('statement')}")
        if need.get("shown_by_terms"):
            lines.append(f"   Allocated terms that can show it: {'; '.join(need['shown_by_terms'])}")
        for other in need.get("also_answers") or ():
            lines.append(f"   The same work also answers (no separate check): {'; '.join(other.get('answered_part') or ())}")
    return lines


def render_judge_role_needs_block(section_id: str, needs: Sequence[Mapping[str, Any]]) -> str:
    """The judge's reading of the list for this section's omission check ("" when it has none)."""
    if not needs:
        return ""
    check = omission_check_id(section_id)
    return "\n".join(
        [
            f"{ROLE_NEEDS_HEADING} (set before this draft was written; the writer had the same list):",
            f"For check {check}, what the target role needs from this section is exactly the numbered needs below.",
            f"- A need is shown when {_HOW_SHOWN.get(section_id, _HOW_SHOWN_DEFAULT)} as an answer to the part named. "
            "Other wording counts. Its figures, each word of the part named, and the rest of the ask are not required.",
            *([_CLOSEST_ASK_JUDGE_RULE] if _has_closest_ask(needs) else []),
            f"- Answer NO on {check} when any listed need is absent or cannot be recognized, and start the evidence "
            "span with 'OMISSION: need <number>'.",
            f"- Also answer NO on {check} when the draft's content is off-role, or so generic that it could describe "
            "any candidate; quote those words.",
            "- No other ask or fact adds a need: one that the job description, the briefing, the fact packet or any "
            f"other packet field mentions, and this list does not, is not an omission on {check}.",
            "- The list is not proof of a claim. Every other check is graded as written.",
            *_render_needs(needs),
        ]
    )


def render_writer_role_needs_block(section_id: str, needs: Sequence[Mapping[str, Any]]) -> str:
    """The writer's copy of the same list ("" when the section has none)."""
    if not needs:
        return ""
    return "\n".join(
        [
            f"{ROLE_NEEDS_HEADING} (fixed for this section; both reviewers grade omissions against exactly this list, "
            f"in check {omission_check_id(section_id)}):",
            f"- Show every numbered need: {_HOW_SHOWN.get(section_id, _HOW_SHOWN_DEFAULT)}. State it from the "
            "verified work named with it, in plain words, and never stretch that work to fit the ask.",
            "- When a need is to own, lead or set something and a statement of the named work says the candidate owned, "
            "led or set it, say that: naming only what was built does not show who owned it. A need about strategy is shown by "
            "the roadmap, direction or standards the statement says the candidate owned or set, named as such.",
            *([_CLOSEST_ASK_WRITER_RULE] if _has_closest_ask(needs) else []),
            "- Leaving out a fact that answers no listed need is not an omission. Add one only when it strengthens "
            "the section for this role.",
            *_render_needs(needs),
        ]
    )


__all__ = [
    "BULLETS_OMISSION_CHECK",
    "OMISSION_CHECK_BY_SECTION",
    "ROLE_NEEDS_HEADING",
    "SectionRoleNeedsMissing",
    "omission_check_id",
    "render_judge_role_needs_block",
    "render_writer_role_needs_block",
    "require_section_role_needs",
    "section_role_needs",
    "takes_role_needs",
]
