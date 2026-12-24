"""The judge checks a writer is taught, held against the Judge v3 profile that grades its section.

Each taught check is one constant in ``contracts/prompt_validator_vocab_ssot.py``. A writer states the
check's rule next to the question this module reads from the section's judge profile, and the
contract refuses a profile that stops asking a taught check: a writer is never taught a check no
judge runs, and a judge never grades a check its writer was not told.
"""
from __future__ import annotations

from typing import Any, Mapping, Sequence

from apps_rg.runtime.contracts.prompt_validator_vocab_ssot import (
    BULLET_ONE_POINT_CHECK,
    COMPETENCIES_TAUGHT_JUDGE_CHECKS,
    EMPLOYMENT_BULLET_TAUGHT_JUDGE_CHECKS,
    EXECUTIVE_SUMMARY_TAUGHT_JUDGE_CHECKS,
    HEADLINE_TAUGHT_JUDGE_CHECKS,
    ROLE_NARRATIVE_TAUGHT_JUDGE_CHECKS,
    SOURCE_WORDING_RESTATEMENT_RULE,
    WriterTaughtJudgeCheck,
    taught_judge_checks_rule,
)
from apps_rg.runtime.judges.v3_section_judge import get_apps_rg_v3_profile

# The section ids whose judge profile each group of taught checks is held against: every bullet lane
# runs the employment-bullets profile and every role-episode narrative the role-narrative profile; the executive summary and the headline
# run their own profiles.
EMPLOYMENT_BULLETS_PROFILE_SECTION = "employment_bullets"
ROLE_NARRATIVE_PROFILE_SECTION = "role_episode"


def judge_check_questions(section_id: str) -> dict[str, str]:
    """Check id -> the question the judges of ``section_id`` ask (the profile that section runs)."""
    return {chk.id: chk.question for chk in get_apps_rg_v3_profile(section_id).checks}


# The judge profile pillar of a cold-reader voice check (jargon, noun stacks, opaque shorthand).
JUDGE_VOICE_PILLAR = "cold_reader_clarity"


def judge_voice_check_ids(section_id: str) -> frozenset[str]:
    """The checks the judges of ``section_id`` grade as cold-reader voice (their profile's pillar)."""
    return frozenset(chk.id for chk in get_apps_rg_v3_profile(section_id).checks if chk.pillar == JUDGE_VOICE_PILLAR)


def assert_taught_check_ids_are_asked(section_id: str, checks: Sequence[WriterTaughtJudgeCheck]) -> None:
    """Every check in ``checks`` is one the judges of ``section_id`` ask."""
    asked = judge_check_questions(section_id)
    unjudged = [check.check_id for check in checks if check.check_id not in asked]
    if unjudged:
        raise ValueError(f"{section_id}: the writer is taught checks no judge of this section asks: {unjudged}")


def assert_writer_taught_checks_are_judged(
    section_id: str,
    checks: Sequence[WriterTaughtJudgeCheck],
) -> None:
    """Every check in ``checks`` is one the judges of ``section_id`` ask, and every taught voice check
    carries the source-wording restatement rule (the voice checks fail copied insider wording)."""
    assert_taught_check_ids_are_asked(section_id, checks)
    voice = judge_voice_check_ids(section_id)
    untaught = [c.check_id for c in checks if c.check_id in voice and SOURCE_WORDING_RESTATEMENT_RULE not in c.rule]
    if untaught:
        raise ValueError(f"{section_id}: voice checks taught without the source-wording restatement rule: {untaught}")


assert_writer_taught_checks_are_judged(EMPLOYMENT_BULLETS_PROFILE_SECTION, EMPLOYMENT_BULLET_TAUGHT_JUDGE_CHECKS)
assert_writer_taught_checks_are_judged(ROLE_NARRATIVE_PROFILE_SECTION, ROLE_NARRATIVE_TAUGHT_JUDGE_CHECKS)

WHOLE_RESUME_PROFILE_SECTION = "full_resume_coherence"
# Its source-wording rule is already in every bullet prompt, with the section's own voice check.
assert_taught_check_ids_are_asked(WHOLE_RESUME_PROFILE_SECTION, (BULLET_ONE_POINT_CHECK,))


def whole_resume_bullet_voice_rule() -> str:
    """The one-point rule every bullet writer is told, with the voice question the whole-resume review asks.
    A review that stops asking it is refused at import, above."""
    return taught_judge_checks_rule((BULLET_ONE_POINT_CHECK,), judge_check_questions(WHOLE_RESUME_PROFILE_SECTION))


def executive_summary_taught_checks_rule() -> str:
    """The executive summary writer's taught checks, each with the question its judges ask."""
    return taught_judge_checks_rule(EXECUTIVE_SUMMARY_TAUGHT_JUDGE_CHECKS, judge_check_questions("executive_summary"))


assert_writer_taught_checks_are_judged("executive_summary", EXECUTIVE_SUMMARY_TAUGHT_JUDGE_CHECKS)
assert_writer_taught_checks_are_judged("headline", HEADLINE_TAUGHT_JUDGE_CHECKS)
assert_writer_taught_checks_are_judged("competencies", COMPETENCIES_TAUGHT_JUDGE_CHECKS)


def competencies_taught_checks_rule() -> str:
    """The competencies writer's taught checks, each with the question its judges ask."""
    return taught_judge_checks_rule(COMPETENCIES_TAUGHT_JUDGE_CHECKS, judge_check_questions("competencies"))


def executive_summary_judge_evidence_block(selected_fact_plan: Mapping[str, Any] | None, allowed_fact_ids: Any) -> str:
    """The summary writer's copy of every statement its judges read (the plan's fact rows with full
    chunks and display overrides, as ``build_executive_summary_judge_packet`` enriches them), with every
    figure the judges are not told is authorized masked, as a prompt section; "" when the plan has no facts."""
    from apps_rg.runtime.judges.executive_summary_judge_packet import enrich_allowed_fact_packet_for_judges
    from apps_rg.runtime.judges.judge_evidence_statements import judge_evidence_block, section_redactor
    from apps_rg.runtime.judges.section_role_needs_block import render_writer_role_needs_block, section_role_needs

    plan_facts = [dict(f) for f in ((selected_fact_plan or {}).get("facts") or []) if isinstance(f, Mapping)]
    block = judge_evidence_block(
        enrich_allowed_fact_packet_for_judges(plan_facts, {str(x) for x in allowed_fact_ids or ()}),
        redact=section_redactor("executive_summary", selected_fact_plan),
        role_needs_block=render_writer_role_needs_block(
            "executive_summary", section_role_needs("executive_summary", selected_fact_plan)
        ),
    )
    return f"\n\n{block}\n" if block else ""


__all__ = [
    "JUDGE_VOICE_PILLAR",
    "competencies_taught_checks_rule",
    "judge_voice_check_ids",
    "executive_summary_judge_evidence_block",
    "EMPLOYMENT_BULLETS_PROFILE_SECTION",
    "ROLE_NARRATIVE_PROFILE_SECTION",
    "WHOLE_RESUME_PROFILE_SECTION",
    "whole_resume_bullet_voice_rule",
    "assert_writer_taught_checks_are_judged",
    "executive_summary_taught_checks_rule",
    "judge_check_questions",
]
