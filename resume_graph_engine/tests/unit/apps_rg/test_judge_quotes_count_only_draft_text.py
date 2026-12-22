"""A judge's quote counts as a draft quote only when it comes from the draft being graded.

Companion sections (the bullets a role narrative sits on, the sections a headline is read with) are
shown to the judge as labelled targeting context, never inside the candidate it grades. Before this
fix the headline and narrative runners put companion text inside ``candidate_output``, so a YES
quoting only companion words passed the quote check as if the draft had said them.
"""
from __future__ import annotations

import json
from typing import Any, Callable

import pytest

from apps_rg.runtime.judges import x1d_panel_bridge
from apps_rg.runtime.judges.grade_only_judge_packet import (
    build_grade_only_judge_packet,
    render_judge_prompt_from_packet,
)
from apps_rg.runtime.judges.v3_section_judge import (
    UNSUPPORTED_YES_CODE,
    evaluate_v3_judge_response_to_dict,
    get_apps_rg_v3_profile,
    judge_evidence_texts,
)

_DRAFT = "Directed the regional delivery platform rebuild across claims and billing."
_COMPANION = "Cut month-end close from nine days to four with a reconciled ledger service."
_COMPANION_ONLY_QUOTE = "month-end close from nine days to four"
_TARGETING = {
    "target_title": "VP Engineering",
    "target_company": "",
    "jd_text": "",
    "briefing": "",
    # A judged section is only graded with its fixed role-needs list.
    "section_role_needs": [
        {"source": "job_posting", "ask": "Lead the platform group.", "answered_part": ["Lead the platform group"], "statement": "Led the platform group."}
    ],
}


def _headline() -> None:
    from apps_rg.runtime.judges.headline_x1d import run_headline_judges

    run_headline_judges(
        headline_line=_DRAFT,
        claim_ledger=[],
        judge_keys=["slot1_judge"],
        companion_context=_COMPANION,
        targeting_context=dict(_TARGETING),
    )


def _ibm_narrative() -> None:
    from apps_rg.runtime.judges.ibm_narrative_x1d import run_ibm_narrative_judges

    run_ibm_narrative_judges(
        narrative_sentence=_DRAFT,
        claim_ledger=[],
        judge_keys=["slot1_judge"],
        companion_bullets_context=_COMPANION,
        targeting_context=dict(_TARGETING),
    )


def _unify_narrative() -> None:
    from apps_rg.runtime.judges.unify_narrative_x1d import run_unify_narrative_judges

    run_unify_narrative_judges(
        narrative_sentence=_DRAFT,
        claim_ledger=[],
        judge_keys=["slot1_judge"],
        companion_bullets_context=_COMPANION,
        targeting_context=dict(_TARGETING),
    )


def _role_episode_narrative() -> None:
    # The role-episode lanes hand their whole draft record to the judge; it carries the companion
    # bullets under companion_bullet_texts (role_episode/lane_generation.py).
    from apps_rg.runtime.judges.role_episode_x1d import run_role_episode_judges

    run_role_episode_judges(
        section_id="slalom_narrative",
        candidate_output={
            "narrative_sentence": _DRAFT,
            "resume_display_text": _DRAFT,
            "companion_bullet_texts": _COMPANION,
        },
        claim_ledger=[],
        judge_keys=["slot1_judge"],
        targeting_context=dict(_TARGETING),
    )


_RUNNERS: dict[str, tuple[str, Callable[[], None]]] = {
    "headline": ("headline", _headline),
    "ibm_narrative": ("ibm_narrative", _ibm_narrative),
    "unify_narrative": ("unify_narrative", _unify_narrative),
    "slalom_narrative": ("slalom_narrative", _role_episode_narrative),
}


def _packet_the_judge_reads(name: str, monkeypatch: pytest.MonkeyPatch) -> tuple[dict[str, Any], str]:
    """(packet, prompt) the real runner hands the judge panel, captured where the panel is called."""
    captured: list[dict[str, Any]] = []

    def _capture(**kwargs: Any) -> list[Any]:
        captured.append(kwargs)
        return []

    monkeypatch.setattr(x1d_panel_bridge, "run_grade_only_judges_via_core_panel", _capture)
    _RUNNERS[name][1]()
    assert len(captured) == 1, name
    return captured[0]["judge_packet"], captured[0]["user_prompt"]


def _all_yes_quoting(section_id: str, span: str) -> dict[str, Any]:
    return {
        "cold_read_takeaway": "Reads as a clear, specific line.",
        "checks": {
            spec.id: {
                "verdict": "YES",
                "evidence_span": span,
                "reason": "The quoted words show this check is met.",
            }
            for spec in get_apps_rg_v3_profile(section_id).checks
        },
        "failure_tags": [],
    }


@pytest.mark.parametrize("name", list(_RUNNERS))
def test_a_quote_taken_only_from_companion_text_is_not_a_draft_quote(
    name: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    packet, _prompt = _packet_the_judge_reads(name, monkeypatch)
    candidate_text, source_text = judge_evidence_texts(packet)
    assert _COMPANION not in candidate_text, f"{name}: companion text is graded as draft text"
    assert _DRAFT in candidate_text
    # The judge still reads the companion text, as targeting context it may cite when failing a check.
    assert _COMPANION in source_text

    section_id = _RUNNERS[name][0]
    verdict = evaluate_v3_judge_response_to_dict(
        _all_yes_quoting(section_id, _COMPANION_ONLY_QUOTE),
        section_id=section_id,
        candidate_text=candidate_text,
        source_text=source_text,
    )
    assert verdict["pass"] is False
    for check_id, row in verdict["dimension_verdicts"].items():
        assert row.get("unsupported_yes") is True, (name, check_id)
        assert UNSUPPORTED_YES_CODE in row["codes"], (name, check_id)


@pytest.mark.parametrize("name", list(_RUNNERS))
def test_companion_text_reaches_the_judge_only_as_labelled_targeting_context(
    name: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    from apps_rg.runtime.judges.grade_only_judge_packet import COMPANION_CONTEXT_KEYS

    packet, prompt = _packet_the_judge_reads(name, monkeypatch)
    assert not set(COMPANION_CONTEXT_KEYS) & set(packet["candidate_output"]), name
    assert packet["targeting_context"]["companion_context"] == _COMPANION
    candidate_block, rest = prompt.split("CANDIDATE_OUTPUT:", 1)[1].split("ALLOWED_FACT_PACKET:", 1)
    assert _COMPANION not in candidate_block, name
    targeting_block = rest.split("TARGETING_CONTEXT (not proof):", 1)[1].split("PROOF_BOUNDARY:", 1)[0]
    assert json.loads(targeting_block)["companion_context"] == _COMPANION
    boundary = json.loads(prompt.split("PROOF_BOUNDARY:", 1)[1])
    assert boundary["companion_context_is_targeting_context_only"] is True


def test_a_quote_from_the_draft_itself_still_counts(monkeypatch: pytest.MonkeyPatch) -> None:
    packet, _prompt = _packet_the_judge_reads("ibm_narrative", monkeypatch)
    candidate_text, source_text = judge_evidence_texts(packet)
    verdict = evaluate_v3_judge_response_to_dict(
        _all_yes_quoting("ibm_narrative", "regional delivery platform rebuild"),
        section_id="ibm_narrative",
        candidate_text=candidate_text,
        source_text=source_text,
    )
    assert not any(row.get("unsupported_yes") for row in verdict["dimension_verdicts"].values())


def test_the_overlap_check_still_compares_the_narrative_with_its_companion_bullets() -> None:
    packet = build_grade_only_judge_packet(
        section_id="ibm_narrative",
        candidate_output={"narrative_sentence": _COMPANION, "companion_bullets_context": _COMPANION},
        section_rubric="CHECKS:\n- a_check: ok?",
        rubric_ref="ref",
        targeting_context=dict(_TARGETING),
    )
    # A narrative that repeats its companion bullet still fails the overlap engine: moving the
    # companion text out of the draft did not hide it from the narrative-to-bullet comparison.
    overlap = packet["deterministic_gate_summary"]["x2_overlap_engine"]
    assert overlap["pass"] is False, overlap
    assert overlap["max_narrative_to_bullet_idf_cosine"] == pytest.approx(1.0)
    assert packet["candidate_output"] == {"narrative_sentence": _COMPANION}
    assert "TARGETING_CONTEXT (not proof)" in render_judge_prompt_from_packet(packet)
