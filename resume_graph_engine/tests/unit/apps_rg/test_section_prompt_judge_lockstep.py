"""Lockstep: PA prompt corpus vs X1D judge rubric criteria per generated resume section.

The audit reads every Judge v3 check id and requires the section prompt to teach each concept the
check needs, in specific instruction vocabulary (a generic word such as "proof" or "executive"
no longer counts). Drift that exists today is pinned in ``KNOWN_DRIFT`` with its owner: the audit
must report exactly that set, so new drift fails here and a fix fails until its entry is removed.
"""

from __future__ import annotations

import re

import pytest

from apps_rg.runtime.internal.generated_lane_rollup import GENERATED_LANES
from apps_rg.runtime.judges.graph_skills_x1d_rubric_contract import LANE_RUBRIC_MODULES
from apps_rg.runtime.sections import section_prompt_judge_alignment as alignment
from apps_rg.runtime.sections.section_prompt_judge_alignment import (
    DIMENSION_PROMPT_CONCEPTS,
    audit_all_generated_sections_prompt_judge,
    audit_section_prompt_judge_alignment,
    collect_section_judge_corpus,
    collect_section_prompt_corpus,
    extract_rubric_dimensions,
    generic_only_concepts,
    missing_dimension_concepts,
)
from apps_rg.runtime.sections.section_product_shape_ssot import section_product_shape

_DECISIVE = "markers absent in judge: ['group_{}:decisive_failure']"
# (section, violation kind, detail) -> why it is pinned. Owners fix the prompt or rubric, then delete the entry.
KNOWN_DRIFT: dict[tuple[str, str, str], str] = {
    **{
        (section, "family_marker_missing_judge", f"{family} " + _DECISIVE.format(group)): (
            "Judge v3 rubrics dropped the decisive-failure wording FAMILY_MARKER_GROUPS still requires "
            "(graph_skills_x1d_rubric_contract; test_graph_skills_x1d_rubric_w4 fails the same way)"
        )
        for section, family, group in (
            ("competencies", "competencies", 5),
            ("slalom_bullets", "role_episode", 4),
            ("unify_bullets", "bullets", 5),
            ("ibm_bullets", "bullets", 5),
            ("insurtech_bullets", "role_episode", 4),
            ("slalom_narrative", "role_episode", 4),
            ("unify_narrative", "narrative", 4),
            ("ibm_narrative", "narrative", 4),
            ("insurtech_narrative", "role_episode", 4),
            ("executive_summary", "executive_summary", 5),
            ("headline", "headline", 5),
        )
    },
    **{
        (section, "judge_dimension_missing_in_prompt", detail): (
            "the Slalom and InsurTech bullet lanes are judged with the narrative rubric, but their bullet "
            "prompt never teaches seniority framing, natural prose or a length budget"
        )
        for section in ("slalom_bullets", "insurtech_bullets")
        for detail in (
            "judge check 'remit_and_mandate_framing': the prompt never teaches ['seniority_altitude']",
            "judge check 'natural_narrative_flow': the prompt never teaches ['natural_prose', 'length_budget']",
        )
    },
    (
        "executive_summary",
        "judge_dimension_missing_in_prompt",
        "judge check 'distinct_mechanism_to_outcome': the prompt never teaches ['mechanism']",
    ): "the judge asks each sentence for a distinct mechanism; the summary prompt never asks for one",
    (
        "headline",
        "judge_dimension_missing_in_prompt",
        "judge check 'natural_executive_clarity': the prompt never teaches ['natural_prose']",
    ): "the judge rejects opaque jargon; the headline prompt names no plain-language or anti-jargon rule",
    # ADV3-9: the judge-side field check used to search the rubric plus a hand-written suffix holding
    # every alias word, so it always passed. Against the real judge prompt (rubric + packet frame) these
    # boundaries the writer is told are never stated to the judge.
    **{
        (
            section,
            "product_shape_required_missing_in_judge",
            f"required_all /{field}/ not in judge rubric (aliases={alignment.CONTRACT_FIELD_JUDGE_ALIASES[field]})",
        ): why
        for section, field, why in (
            (
                "competencies",
                "companion_context_used_as_proof",
                "the competencies prompt says companion context is not proof; its judge frame never says so",
            ),
            (
                "headline",
                "companion_used_as_proof",
                "the headline prompt says companion sections are not proof; its judge frame never says so",
            ),
            (
                "executive_summary",
                "jd_used_as_proof",
                "the summary judge packet carries no proof boundary: its rubric asks to keep history apart "
                "from target aspirations but never says the JD is targeting context, not proof",
            ),
            (
                "executive_summary",
                "targeting_only",
                "the summary judge packet labels nothing as targeting-only (the grade-only frame the other "
                "lanes use does)",
            ),
        )
    },
}


def _keys(violations) -> set[tuple[str, str, str]]:
    return {(v.section_id, v.kind, v.detail) for v in violations}


def test_audit_reports_exactly_the_known_drift() -> None:
    found = _keys(audit_all_generated_sections_prompt_judge())
    new = sorted(found - set(KNOWN_DRIFT))
    fixed = sorted(set(KNOWN_DRIFT) - found)
    assert not new, "new prompt/judge drift:\n" + "\n".join(map(str, new))
    assert not fixed, "drift fixed; remove its KNOWN_DRIFT entry:\n" + "\n".join(map(str, fixed))


@pytest.mark.parametrize("section_id", list(GENERATED_LANES))
def test_per_section_alignment_drift_is_only_the_known_drift(section_id: str) -> None:
    found = _keys(audit_section_prompt_judge_alignment(section_product_shape(section_id)))
    expected = {key for key in KNOWN_DRIFT if key[0] == section_id}
    assert found == expected


@pytest.mark.parametrize("section_id", list(GENERATED_LANES))
def test_every_judge_check_is_mapped_to_prompt_concepts(section_id: str) -> None:
    dims = extract_rubric_dimensions(collect_section_judge_corpus(section_id))
    assert [dim for dim in dims if dim not in DIMENSION_PROMPT_CONCEPTS] == []


def test_no_prompt_concept_rests_on_a_generic_word() -> None:
    assert generic_only_concepts() == []


def test_generic_words_alone_do_not_satisfy_a_check() -> None:
    """The old audit passed any prompt containing 'proof' or 'executive'; the concepts need instructions."""
    generic_prompt = "Write an executive proof of scale for the role with a metric, outcome and concise prose."
    missing = missing_dimension_concepts(generic_prompt, "distinct_mechanism_to_outcome")
    assert missing == ("mechanism", "measured_outcome", "non_duplication")
    assert missing_dimension_concepts(generic_prompt, "proof_boundary_integrity") == ("target_not_proof",)
    taught = "Name the mechanism and the measured business outcome; never repeat a metric. JD is targeting only, not proof."
    assert missing_dimension_concepts(taught, "distinct_mechanism_to_outcome") == ()
    assert missing_dimension_concepts(taught, "proof_boundary_integrity") == ()


def test_a_prompt_missing_a_checks_vocabulary_is_flagged(monkeypatch: pytest.MonkeyPatch) -> None:
    """A section whose prompt stops teaching what its judge checks gets a violation naming the concept."""
    stripped = alignment.collect_section_prompt_corpus("headline")
    for pattern in alignment.PROMPT_CONCEPTS["target_not_proof"]:
        stripped = re.sub(pattern, "context", stripped, flags=re.IGNORECASE)
    monkeypatch.setattr(alignment, "collect_section_prompt_corpus", lambda section_id: stripped)
    details = {v.detail for v in audit_section_prompt_judge_alignment(section_product_shape("headline"))}
    assert "judge check 'no_target_as_experience': the prompt never teaches ['target_not_proof']" in details


def test_an_unmapped_judge_check_is_flagged(monkeypatch: pytest.MonkeyPatch) -> None:
    rubric = alignment.collect_section_judge_corpus("headline") + "\n"
    rubric = rubric.replace("CHECKS:\n", "CHECKS:\n- brand_new_check: Is it new?\n", 1)
    monkeypatch.setattr(alignment, "collect_section_judge_corpus", lambda section_id: rubric)
    kinds = {v.kind for v in audit_section_prompt_judge_alignment(section_product_shape("headline"))}
    assert "judge_dimension_unmapped" in kinds


def test_extract_reads_judge_v3_checks_and_older_layouts() -> None:
    v3 = "Intro\nCHECKS:\n- alpha_check: Is it?\n- beta_check: Is it too?\nReturn ONLY JSON: {}"
    assert extract_rubric_dimensions(v3) == ("alpha_check", "beta_check")
    assert extract_rubric_dimensions("- gamma [CRITICAL] x\n- delta [WEIGHTED] y") == ("gamma", "delta")
    assert extract_rubric_dimensions("1. epsilon: x\n2. zeta: y") == ("epsilon", "zeta")
    assert extract_rubric_dimensions("no checks here") == ()


@pytest.mark.parametrize("section_id", list(GENERATED_LANES))
def test_section_prompt_corpus_non_empty(section_id: str) -> None:
    corpus = collect_section_prompt_corpus(section_id)
    assert len(corpus) > 200, section_id
    assert "PRODUCT_SHAPE" in corpus or section_id == "headline"


@pytest.mark.parametrize("section_id", list(GENERATED_LANES))
def test_section_judge_corpus_has_dimensions(section_id: str) -> None:
    rubric = collect_section_judge_corpus(section_id)
    dims = extract_rubric_dimensions(rubric)
    assert len(dims) >= 4, f"{section_id} dimensions={dims}"


def test_lane_rubric_modules_cover_all_generated_lanes() -> None:
    covered = {lane for _f, lane, _m in LANE_RUBRIC_MODULES}
    assert covered == set(GENERATED_LANES)


def test_executive_summary_prompt_includes_judge_alignment_marker() -> None:
    corpus = collect_section_prompt_corpus("executive_summary")
    assert "EXEC_SUMMARY_PROMPT_JUDGE_ALIGNED" in corpus or "judge_alignment" in corpus.lower()
    assert "fit_to_evidence" in corpus
    assert "targeting_only" in corpus


# --------------------------------------------------------------------------- ADV3-9: real values, real judge prompt
def test_an_empty_rubric_is_told_no_contract_field() -> None:
    for field in alignment.CONTRACT_FIELD_JUDGE_ALIASES:
        for section in ("headline", "executive_summary", "ibm_narrative"):
            assert alignment.judge_field_missing(section, "", field), (section, field)
            assert alignment.judge_field_missing(section, "   \n", field), (section, field)


def test_a_topic_word_is_not_a_proof_boundary() -> None:
    """The old aliases accepted any rubric that said 'briefing', 'companion' or 'targeting'."""
    topic = "CHECKS:\n- tone_check: Does it read well next to the briefing, the companion bullets and the targeting?"
    stated = topic + "\nThe briefing and the companion bullets are targeting context, not proof."
    for field in ("briefing_used_as_proof", "companion_used_as_proof", "companion_context_used_as_proof"):
        assert alignment._patterns_missing(topic, alignment.CONTRACT_FIELD_JUDGE_ALIASES[field]), field
        assert not alignment._patterns_missing(stated, alignment.CONTRACT_FIELD_JUDGE_ALIASES[field]), field


def test_the_judge_frame_is_the_packet_the_judge_reads() -> None:
    from apps_rg.runtime.judges.grade_only_judge_packet import PROOF_BOUNDARY

    frame = alignment.judge_prompt_frame("headline", "CHECKS:\n- a_check: ok?")
    assert "a_check" in frame and "PROOF_BOUNDARY" in frame
    assert all(key in frame for key in PROOF_BOUNDARY)
    # The grade-only frame states the JD and briefing boundary; it says nothing about companions.
    assert not alignment.judge_field_missing("headline", "CHECKS:\n- a_check: ok?", "jd_used_as_proof")
    assert alignment.judge_field_missing("headline", "CHECKS:\n- a_check: ok?", "companion_used_as_proof")


def test_a_prompt_must_state_the_narrative_limits_the_check_enforces() -> None:
    """The old aliases took any 'word' for '58 words' and any 'char' for '360' (probe adv39_alignment)."""
    from apps_rg.runtime.sections.section_product_shape_ssot import (
        NARRATIVE_MAX_CHARS,
        NARRATIVE_MAX_WORDS,
        narrative_max_chars_pattern,
        narrative_max_words_pattern,
    )

    words, chars = narrative_max_words_pattern(), narrative_max_chars_pattern()
    assert alignment.stated_limit_mismatch("Keep it to roughly 95 words.", words) == ("narrative_max_words", frozenset(), NARRATIVE_MAX_WORDS)
    assert alignment.stated_limit_mismatch("Write <= 95 words.", words) == ("narrative_max_words", frozenset({"95"}), NARRATIVE_MAX_WORDS)
    assert alignment.stated_limit_mismatch("Stay under 900 characters.", chars) is not None
    assert alignment.stated_limit_mismatch(f"<= {NARRATIVE_MAX_WORDS} words; <= {NARRATIVE_MAX_CHARS} chars", words) is None
    assert alignment.stated_limit_mismatch(f"<= {NARRATIVE_MAX_WORDS} words; <= {NARRATIVE_MAX_CHARS} chars", chars) is None
    assert alignment.stated_limit_mismatch("<= 58 words; <= 300 chars; <= 360 chars", chars) is not None


def test_a_narrative_prompt_that_drifts_from_the_word_ceiling_is_flagged(monkeypatch: pytest.MonkeyPatch) -> None:
    from apps_rg.runtime.sections.section_product_shape_ssot import NARRATIVE_MAX_WORDS

    corpus = alignment.collect_section_prompt_corpus("ibm_narrative").replace(f"{NARRATIVE_MAX_WORDS} words", "95 words")
    monkeypatch.setattr(alignment, "collect_section_prompt_corpus", lambda section_id: corpus)
    details = {v.detail for v in audit_section_prompt_judge_alignment(section_product_shape("ibm_narrative"))}
    assert f"narrative_max_words: the prompt states ['95']; the check enforces {NARRATIVE_MAX_WORDS}" in details
