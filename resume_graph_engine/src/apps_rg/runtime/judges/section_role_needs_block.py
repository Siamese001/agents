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
from apps_rg.runtime.contracts.prompt_validator_vocab_ssot import headline_pillar_can_hold
from apps_rg.runtime.c0.allocation.section_role_needs import (
    BRIEF_SOURCE,
    CLOSEST_TIER,
    OWN_WORK_TIER,
    SECTION_ROLE_NEEDS_KEY,
    is_narrative_section,
    needs_not_shown,
    role_needs_for_section,
    takes_role_needs,
)

ROLE_NEEDS_HEADING = "FIXED ROLE NEEDS"
# The check of each judge profile that asks whether the section covers what the role needs.
OMISSION_CHECK_BY_SECTION: Mapping[str, str] = {
    "headline": "target_mandate_alignment",
    "executive_summary": "mandate_fit_without_clutter",
    "competencies": "target_role_relevance",
}
BULLETS_OMISSION_CHECK = "mandate_relevant_selection"
NARRATIVE_OMISSION_CHECK = "remit_and_mandate_framing"
_SOURCE_LABEL = {BRIEF_SOURCE: "company research, source's own words"}
_HOW_SHOWN = {
    "headline": "a pillar names that work specifically enough to recognize it",
    "competencies": "a listed term names that work specifically enough to recognize it",
}
_HOW_SHOWN_DEFAULT = "a sentence or bullet states that work specifically enough to recognize it"
_HOW_SHOWN_NARRATIVE = "the sentence says the candidate led, owned or did that work, specifically enough to recognize it"


class SectionRoleNeedsMissing(ValueError):
    """A section whose judges grade omissions against the fixed list has no list."""


def omission_check_id(section_id: str) -> str:
    default = NARRATIVE_OMISSION_CHECK if is_narrative_section(section_id) else BULLETS_OMISSION_CHECK
    return OMISSION_CHECK_BY_SECTION.get(section_id, default)


def _how_shown(section_id: str) -> str:
    return _HOW_SHOWN.get(section_id, _HOW_SHOWN_NARRATIVE if is_narrative_section(section_id) else _HOW_SHOWN_DEFAULT)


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


# A role section whose work answers no ask still has one need: to say what that role itself was.
_OWN_WORK_JUDGE_RULE = (
    "- This role's verified work answers no part of the posting, so its one need is the role's own work named "
    "below. The section shows it by stating that work and its setting plainly. Not doing the posting's work in "
    "this role is not an omission; wording that presents this role as having done it is off-role, and is a NO."
)
_OWN_WORK_WRITER_RULE = (
    "- This role's verified work answers no part of the posting: state the role's own work named below and its "
    "setting plainly, and do not borrow the posting's words for work this role did not do."
)
# A skills list belongs to no one role, and shows work by naming it in a term.
_OWN_SKILLS_JUDGE_RULE = (
    "- The candidate's verified work answers no part of the posting, so this list's one need is the candidate's own "
    "work named below. The list shows it with a term that names that work plainly. Not listing the posting's work is "
    "not an omission; a term that presents the candidate as having done the posting's work is off-role, and is a NO."
)
_OWN_SKILLS_WRITER_RULE = (
    "- The candidate's verified work answers no part of the posting: name the candidate's own work given below in a "
    "plain term, and do not borrow the posting's words for work the candidate did not do."
)
# The check's own second half: a narrative frames the remit and leaves wins to the bullets.
_NARRATIVE_JUDGE_RULE = (
    "- Naming a listed need's work as part of the role's remit is not a granular win. Still answer NO on "
    f"{NARRATIVE_OMISSION_CHECK} when the sentence retells a companion bullet's result, figure or step-by-step detail; "
    "quote those words."
)
_NARRATIVE_WRITER_RULE = (
    "- Name each need's work as what the role was responsible for, in one plain clause a reader outside "
    "engineering follows at first pass (say what a system does rather than its technical name, but keep the kind of "
    "technology its statement names, in the everyday word for it: work with AI that is told as plain software is not "
    "recognized), and leave its results, figures and steps to the bullets."
)


# A headline is three short labels: a need whose words are split between two of them is read in neither.
_HEADLINE_WRITER_RULE = (
    "- Show each need inside one segment: put the words of the part named (or a plain equivalent) together in that "
    "segment. A part split across two segments, one word here and one there, is read as missing."
)


def _has_tier(needs: Sequence[Mapping[str, Any]], tier: str) -> bool:
    return any(need.get("match_tier") == tier for need in needs)


def _tier_rules(section_id: str, needs: Sequence[Mapping[str, Any]], *, judge: bool) -> list[str]:
    own_work = _has_tier(needs, OWN_WORK_TIER)
    rules = (
        (_has_tier(needs, CLOSEST_TIER), _CLOSEST_ASK_JUDGE_RULE, _CLOSEST_ASK_WRITER_RULE),
        (own_work and section_id != "competencies", _OWN_WORK_JUDGE_RULE, _OWN_WORK_WRITER_RULE),
        (own_work and section_id == "competencies", _OWN_SKILLS_JUDGE_RULE, _OWN_SKILLS_WRITER_RULE),
        (is_narrative_section(section_id), _NARRATIVE_JUDGE_RULE, _NARRATIVE_WRITER_RULE),
        (section_id == "headline" and not judge, "", _HEADLINE_WRITER_RULE),
    )
    lines = [for_judge if judge else for_writer for applies, for_judge, for_writer in rules if applies]
    if section_id == "headline" and not judge:
        lines.extend(
            f"- Need {number} goes in segment 1: its part, with the words every pillar must also have, is longer than a pillar. "
            "Write its words as describing words in a leader's title that reads naturally, never as the ask's own phrase."
            for number, need in enumerate(headline_needs_by_segment(needs), start=1)
            if need.get("unit_id")
        )
    return lines


def _render_needs(needs: Sequence[Mapping[str, Any]]) -> list[str]:
    lines: list[str] = []
    for number, need in enumerate(needs, start=1):
        if need.get("match_tier") == OWN_WORK_TIER:
            whose = "The candidate's" if need.get("shown_by_terms") else "This role's"
            lines.append(f"{number}. {whose} own verified work: {need.get('statement')}")
            if need.get("shown_by_terms"):
                lines.append(f"   Allocated terms that can show it: {'; '.join(need['shown_by_terms'])}")
            continue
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
            f"- A need is shown when {_how_shown(section_id)} as an answer to the part named. "
            "Other wording counts. Its figures, each word of the part named, and the rest of the ask are not required.",
            *_tier_rules(section_id, needs, judge=True),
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
            f"- Show every numbered need: {_how_shown(section_id)}. State it from the "
            "verified work named with it, in plain words, and never stretch that work to fit the ask.",
            "- When a need is to own, lead or set something and a statement of the named work says the candidate owned, "
            "led or set it, say that: naming only what was built does not show who owned it. A need about strategy is shown by "
            "the roadmap, direction or standards the statement says the candidate owned or set, named as such.",
            *_tier_rules(section_id, needs, judge=False),
            "- Leaving out a fact that answers no listed need is not an omission. Add one only when it strengthens "
            "the section for this role.",
            *_render_needs(needs),
        ]
    )


WHOLE_RESUME_OMISSION_CHECK = "unified_mandate_arc"


def whole_resume_role_needs(plan: Mapping[str, Any]) -> list[dict[str, Any]]:
    """The asks the sealed plan assigned to any section, one entry per ask, with the work each section answers it with.

    An ask the plan folded into another need (``also_answers``: the same work answers both) is an ask of its own
    here, answered by that need's work, so this review sees every ask the section judges were shown. A section's
    nearest-ask work counts only when no section answers that ask outright, and a role that answers no ask adds
    none: its section's own judges grade that. An ask no approved fact answers is on no section's list, so it is
    never an omission here.
    """
    record = plan.get(SECTION_ROLE_NEEDS_KEY)
    sections = record.get("sections") if isinstance(record, Mapping) else None
    asks: dict[tuple[str, str], dict[str, Any]] = {}
    for section_id, needs in (sections or {}).items():
        for need in needs or ():
            if need.get("match_tier") == OWN_WORK_TIER:
                continue
            # A folded ask was matched outright, whatever the tier of the need that carries it.
            for ask, closest in ((need, need.get("match_tier") == CLOSEST_TIER), *((a, False) for a in need.get("also_answers") or ())):
                key = (str(ask.get("source") or ""), str(ask.get("source_id") or ask.get("ask") or ""))
                entry = asks.setdefault(key, {"source": ask.get("source"), "ask": ask.get("ask"), "answers": []})
                entry["answers"].append(
                    {
                        "section_id": section_id,
                        "answered_part": list(ask.get("answered_part") or ()),
                        "statement": need.get("statement"),
                        "closest": closest,
                    }
                )
    for entry in asks.values():
        outright = [answer for answer in entry["answers"] if not answer["closest"]]
        # One line per piece of work, whichever sections were given it.
        by_work: dict[str, dict[str, Any]] = {}
        for answer in outright or entry["answers"]:
            kept = by_work.setdefault(str(answer["statement"]), {"statement": answer["statement"], "closest": answer["closest"], "section_ids": [], "answered_part": []})
            kept["section_ids"].append(answer["section_id"])
            kept["answered_part"].extend(p for p in answer["answered_part"] if p not in kept["answered_part"])
        entry["answers"] = list(by_work.values())
    return list(asks.values())


def render_whole_resume_role_needs_block(needs: Sequence[Mapping[str, Any]]) -> str:
    """The whole-resume reviewer's reading of the same list ("" when the plan assigned none)."""
    if not needs:
        return ""
    check = WHOLE_RESUME_OMISSION_CHECK
    lines = [
        f"{ROLE_NEEDS_HEADING} (set before this resume was written; its writers had the same list):",
        f"For check {check}, the target-role proof this resume must give is exactly the numbered needs below.",
        "- A need is shown when any section states work named under it, specifically enough to recognize it, as an "
        "answer to a part named with that work. Other wording counts, and it need not be repeated in another "
        "section. Its figures and the rest of the ask are not required.",
        f"- Answer NO on {check} when any listed need is shown nowhere in the resume, and start the evidence span with "
        "'OMISSION: need <number>'.",
        f"- Also answer NO on {check} when the headline and summary do not lead with proof of listed needs, when a "
        "section is off-role or so generic that it could describe any candidate, or when the roles do not read as an "
        "accurate chronological progression; quote those words.",
        "- No other ask adds a need: one that the job description, the briefing or any packet field mentions, and "
        f"this list does not, is not an omission on {check}. An earlier role that answers no listed need is not "
        "off-role when it states its own work plainly.",
        "- The list is not proof of a claim. Every other check is graded as written.",
    ]
    if any(answer.get("closest") for need in needs for answer in need.get("answers") or ()):
        lines.append(_CLOSEST_ASK_JUDGE_RULE.replace("the draft", "the resume"))
    for number, need in enumerate(needs, start=1):
        label = _SOURCE_LABEL.get(str(need.get("source") or ""), "job posting")
        lines.append(f'{number}. Ask ({label}): "{need.get("ask")}"')
        for answer in need.get("answers") or ():
            part = "Closest part of the ask" if answer.get("closest") else "Part"
            lines.append(f"   {part}: {'; '.join(answer.get('answered_part') or ())}. Verified work: {answer.get('statement')}")
    return "\n".join(lines)


def plan_with_role_needs(runtime_payload: Mapping[str, Any]) -> Any:
    """The plan of the payload that carries the fixed needs, wherever the lane keeps it (None when neither does)."""
    metadata = runtime_payload.get("proof_pool_metadata")
    plans = (
        runtime_payload.get("selected_fact_plan"),
        metadata.get("selected_graph_evidence_plan") if isinstance(metadata, Mapping) else None,
    )
    return next((p for p in plans if isinstance(p, Mapping) and p.get(SECTION_ROLE_NEEDS_KEY)), None)


def writer_role_needs_text(section_id: str, runtime_payload: Mapping[str, Any]) -> str:
    """The writer's block for a prompt that has no judge-evidence block to carry it, set off by blank
    lines. The list is the one of the plan the payload holds, wherever the lane keeps that plan."""
    block = render_writer_role_needs_block(section_id, section_role_needs(section_id, plan_with_role_needs(runtime_payload)))
    return f"\n\n{block}\n\n" if block else ""


def headline_needs_not_shown(headline: str, runtime_payload: Mapping[str, Any]) -> list[dict[str, Any]]:
    """The headline's listed needs that no one segment words, each with its number. A recovery round has none: its
    judged draft may change only where a judge flagged it, and that repair answers a missing need."""
    from apps_rg.runtime.quality.recovery_base import recovery_source_dir

    if recovery_source_dir("headline") is not None:
        return []
    plan = runtime_payload.get("selected_fact_plan")
    needs = section_role_needs("headline", plan if isinstance(plan, dict) else None)
    segments = [part for part in headline.split(" | ") if part.strip()]
    return [{"number": n, **needs[n - 1]} for n in needs_not_shown(segments, needs)]


def headline_needs_by_segment(needs: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """The needs, each one that no pillar has room for tied to segment 1 (``unit_id``), where a repair must put it."""
    return [
        dict(need) if any(headline_pillar_can_hold(p) for p in need.get("answered_part") or ("",)) else {**need, "unit_id": "1"}
        for need in needs
    ]


def role_need_revision_text(missing: Sequence[Mapping[str, Any]]) -> str:
    named = " ".join(f"Need {n['number']}: the part to show is '{'; '.join(n.get('answered_part') or ())}'; the verified work is: {n.get('statement')}" for n in missing)
    return f"ROLE_NEED_REVISION (reviewers grade each listed need): no single segment shows the need(s) below. {named} Revise one segment for each so that segment alone names that work as an answer to the part named, and keep every need the other segments already show."


__all__ = [
    "BULLETS_OMISSION_CHECK",
    "NARRATIVE_OMISSION_CHECK",
    "OMISSION_CHECK_BY_SECTION",
    "ROLE_NEEDS_HEADING",
    "SectionRoleNeedsMissing",
    "WHOLE_RESUME_OMISSION_CHECK",
    "headline_needs_by_segment",
    "headline_needs_not_shown",
    "omission_check_id",
    "render_judge_role_needs_block",
    "render_whole_resume_role_needs_block",
    "render_writer_role_needs_block",
    "require_section_role_needs",
    "role_need_revision_text",
    "section_role_needs",
    "takes_role_needs",
    "whole_resume_role_needs",
    "writer_role_needs_text",
]
