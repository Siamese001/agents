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
    # No proof-boundary field drift is accepted: every boundary a writer is told (JD, briefing and
    # companion sections are not proof; targeting context is targeting only) is stated to its judge, so a
    # judge-side boundary that drifts away fails test_audit_reports_exactly_the_known_drift.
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
    from apps_rg.runtime.sections.section_prompt_authority_ssot import lane_sends_reference_blocks

    # A role-episode writer is never sent the PRODUCT_SHAPE block, so it is not in its corpus.
    assert ("PRODUCT_SHAPE" in corpus) == lane_sends_reference_blocks(section_id) or section_id == "headline"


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
    # The grade-only frame states the JD, briefing and companion boundaries whatever the rubric says.
    for field in ("jd_used_as_proof", "briefing_used_as_proof", "companion_used_as_proof", "targeting_only"):
        assert not alignment.judge_field_missing("headline", "CHECKS:\n- a_check: ok?", field), field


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


# --------------------------------------------------------------------------- the four closed judge-side gaps
# Each (section, writer contract field) was pinned in KNOWN_DRIFT: the writer is told the boundary, the
# judge was not. The prompt below is the one the judge panel is handed (captured at the panel call),
# built by the section's real judge runner and packet renderer.
_CLOSED_GAPS = (
    ("competencies", "companion_context_used_as_proof"),
    ("headline", "companion_used_as_proof"),
    ("executive_summary", "jd_used_as_proof"),
    ("executive_summary", "targeting_only"),
)
_TARGETING = {
    "target_title": "SVP Engineering",
    "target_company": "Example Co",
    "jd_text": "Lead the platform group.",
    "briefing": "The board wants scale.",
    # A judged section is only graded with its fixed role-needs list.
    "section_role_needs": [
        {"source": "job_posting", "ask": "Lead the platform group.", "answered_part": ["Lead the platform group"], "statement": "Led the platform group."}
    ],
}


def _judge_panel_prompt(section_id: str, monkeypatch: pytest.MonkeyPatch) -> str:
    from apps_rg.runtime.judges import x1d_panel_bridge

    captured: list[str] = []

    def _capture(**kwargs):
        captured.append(kwargs["user_prompt"])
        return []

    monkeypatch.setattr(x1d_panel_bridge, "run_grade_only_judges_via_core_panel", _capture)
    if section_id == "competencies":
        from apps_rg.runtime.judges.competencies_x1d import run_competencies_judges

        run_competencies_judges(
            competency_categories=[{"category_label": "Platform Engineering", "terms": []}],
            claim_ledger=[],
            judge_keys=["slot1_judge"],
            targeting_context=dict(_TARGETING),
        )
    elif section_id == "headline":
        from apps_rg.runtime.judges.headline_x1d import run_headline_judges

        run_headline_judges(
            headline_line="Platform Leader | Cloud Delivery | Data Products | Reliability",
            claim_ledger=[],
            judge_keys=["slot1_judge"],
            companion_context="Built the delivery platform for four regions.",
            targeting_context=dict(_TARGETING),
        )
    else:
        from apps_rg.runtime.judges.executive_summary_judge_packet import build_executive_summary_judge_packet
        from apps_rg.runtime.judges.executive_summary_x1d import run_llm_judges

        packet = build_executive_summary_judge_packet(
            resume_display_text="Led the platform group.",
            claim_ledger=[],
            allowed_fact_packet=[],
            allowed_fact_ids=set(),
            target_title=_TARGETING["target_title"],
            target_company=_TARGETING["target_company"],
            jd_text=_TARGETING["jd_text"],
            briefing_text=_TARGETING["briefing"],
            targeting_context=dict(_TARGETING),
        )
        run_llm_judges(
            resume_display_text="Led the platform group.",
            claim_ledger=[],
            judge_keys=["slot1_judge"],
            judge_packet=packet,
            section_id="executive_summary",
        )
    assert len(captured) == 1, captured
    return captured[0]


@pytest.mark.parametrize(("section_id", "field"), _CLOSED_GAPS)
def test_each_closed_gap_is_stated_in_the_prompt_the_judge_reads(
    section_id: str, field: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    import json

    from apps_rg.runtime.judges.grade_only_judge_packet import targeting_context_only_flag
    from apps_rg.runtime.sections.section_product_shape_ssot import JD_ALIGNMENT_PROOF_FIELDS

    prompt = _judge_panel_prompt(section_id, monkeypatch)
    assert field in section_product_shape(section_id).required_all_text_patterns
    assert not alignment._patterns_missing(prompt, alignment.CONTRACT_FIELD_JUDGE_ALIASES[field]), field
    boundary = json.loads(prompt.split("PROOF_BOUNDARY:\n", 1)[1])
    if field == "targeting_only":
        # Targeting context is emphasis only: every non-proof source is named, and claims need facts.
        sources = [f for f in JD_ALIGNMENT_PROOF_FIELDS if f.endswith("_used_as_proof")]
        assert all(boundary[targeting_context_only_flag(f)] is True for f in sources), boundary
        assert boundary["claims_must_be_supported_by_allowed_fact_packet"] is True
    else:
        assert boundary[targeting_context_only_flag(field)] is True, boundary


def test_the_judge_boundary_names_every_source_the_writer_keeps_out_of_proof() -> None:
    """One list: a source added to the writer's jd_alignment fields reaches every judge's PROOF_BOUNDARY."""
    from apps_rg.runtime.judges.grade_only_judge_packet import PROOF_BOUNDARY, targeting_context_only_flag
    from apps_rg.runtime.sections.section_product_shape_ssot import JD_ALIGNMENT_PROOF_FIELDS

    sources = [f for f in JD_ALIGNMENT_PROOF_FIELDS if f.endswith("_used_as_proof")]
    assert {"jd_used_as_proof", "briefing_used_as_proof", "companion_used_as_proof"} <= set(sources)
    assert all(PROOF_BOUNDARY[targeting_context_only_flag(f)] is True for f in sources)
    assert targeting_context_only_flag("jd_used_as_proof") == "jd_is_targeting_context_only"


def test_a_summary_packet_keeps_the_shared_boundary_and_cannot_relax_it() -> None:
    from apps_rg.runtime.judges.executive_summary_judge_packet import build_executive_summary_judge_packet
    from apps_rg.runtime.judges.grade_only_judge_packet import PROOF_BOUNDARY

    default = build_executive_summary_judge_packet(candidate_output={}, claim_ledger=[], allowed_fact_packet=[])
    assert default["proof_boundary"]["jd_used_as_proof"] is False
    assert all(default["proof_boundary"][flag] is value for flag, value in PROOF_BOUNDARY.items())
    relaxed = build_executive_summary_judge_packet(
        candidate_output={},
        claim_ledger=[],
        allowed_fact_packet=[],
        proof_boundary={"jd_is_targeting_context_only": False, "extra_flag": True},
    )
    assert relaxed["proof_boundary"]["jd_is_targeting_context_only"] is True
    assert relaxed["proof_boundary"]["extra_flag"] is True


def test_a_judge_frame_that_drops_a_boundary_fails_the_audit(monkeypatch: pytest.MonkeyPatch) -> None:
    """The four gaps cannot come back silently: the audit reports each one when its boundary is gone."""
    from apps_rg.runtime.judges import executive_summary_judge_packet, grade_only_judge_packet

    no_companion = {k: v for k, v in grade_only_judge_packet.PROOF_BOUNDARY.items() if "companion" not in k}
    monkeypatch.setattr(grade_only_judge_packet, "PROOF_BOUNDARY", no_companion)
    monkeypatch.setattr(executive_summary_judge_packet, "render_proof_boundary", lambda boundary: "")
    found = {
        (v.section_id, v.detail.split("/")[1])
        for section in ("competencies", "headline", "executive_summary")
        for v in audit_section_prompt_judge_alignment(section_product_shape(section))
        if v.kind == "product_shape_required_missing_in_judge"
    }
    assert found == set(_CLOSED_GAPS)


def test_the_summary_judge_is_sent_its_grade_only_instruction(monkeypatch: pytest.MonkeyPatch) -> None:
    """The summary's grading instruction (grade only, the display-override proof union, no rewrite)
    reaches the judge from the one constant, ahead of its rubric, as it does for every section judge."""
    from apps_rg.runtime.judges.executive_summary_judge_packet import GRADE_ONLY_INSTRUCTION

    prompt = _judge_panel_prompt("executive_summary", monkeypatch)
    assert prompt.startswith(GRADE_ONLY_INSTRUCTION)
    assert "DISPLAY_OVERRIDE PARITY" in prompt
    assert prompt.index(GRADE_ONLY_INSTRUCTION) < prompt.index("BLIND_EVALUATION_PACKET:")


def test_the_audit_never_reads_judge_module_text_the_judge_is_not_sent(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A rubric-looking constant no renderer sends is not judge text: it can neither pass nor fail
    the audit."""
    import importlib

    for _family, lane, mod_path in LANE_RUBRIC_MODULES:
        if lane == "executive_summary":
            monkeypatch.setattr(
                importlib.import_module(mod_path),
                "PLANTED_RUBRIC",
                "CHECKS:\n- planted_unsent_check: is the planted check met?",
                raising=False,
            )
    assert "planted_unsent_check" not in collect_section_judge_corpus("executive_summary")
    found = _keys(audit_section_prompt_judge_alignment(section_product_shape("executive_summary")))
    assert not any("planted_unsent_check" in detail for _s, _k, detail in found), found
    assert found == {key for key in KNOWN_DRIFT if key[0] == "executive_summary"}


@pytest.mark.parametrize("section_id", ["executive_summary", "headline", "slalom_bullets"])
def test_the_audit_checks_the_prompt_the_judge_renders(
    section_id: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The judge text the audit checks is the section's real renderer around the rubric its runner sends."""
    seen: list[tuple[str, str]] = []
    real_frame = alignment.judge_prompt_frame

    def _spy(section: str, rubric_text: str) -> str:
        seen.append((section, rubric_text))
        return real_frame(section, rubric_text)

    monkeypatch.setattr(alignment, "judge_prompt_frame", _spy)
    audit_section_prompt_judge_alignment(section_product_shape(section_id))
    assert seen and all(rubric == collect_section_judge_corpus(section_id) for _s, rubric in seen)
    assert "PROOF_BOUNDARY:" in real_frame(section_id, seen[0][1])


def test_role_episode_bullet_lanes_are_audited_with_the_rubric_their_judge_runs() -> None:
    from apps_rg.runtime.judges.role_episode_x1d import ROLE_EPISODE_RUBRIC, judge_rubric_for
    from apps_rg.runtime.judges.v3_section_judge import render_section_v3_rubric

    for section_id in ("slalom_bullets", "insurtech_bullets"):
        sent = render_section_v3_rubric(section_id)
        assert judge_rubric_for(section_id) == sent
        assert collect_section_judge_corpus(section_id) == sent.strip()
        assert collect_section_judge_corpus(section_id) != ROLE_EPISODE_RUBRIC.strip()
    assert collect_section_judge_corpus("slalom_narrative") == ROLE_EPISODE_RUBRIC.strip()


# --------------------------------------------------------------------------- the writer is taught its judges' checks
_BULLET_LANES = ("slalom_bullets", "insurtech_bullets", "unify_bullets", "ibm_bullets")
_ROLE_EPISODE_NARRATIVE_LANES = ("slalom_narrative", "insurtech_narrative")
# The Unify and IBM narrative writers are graded by the same role-narrative profile (run 44's live
# rehearsal: neither was told the checks its judges ask).
_NARRATIVE_LANES = (*_ROLE_EPISODE_NARRATIVE_LANES, "unify_narrative", "ibm_narrative")


def _taught_checks(section_id: str):
    from apps_rg.runtime.contracts.prompt_validator_vocab_ssot import (
        EMPLOYMENT_BULLET_TAUGHT_JUDGE_CHECKS,
        ROLE_NARRATIVE_TAUGHT_JUDGE_CHECKS,
    )

    return EMPLOYMENT_BULLET_TAUGHT_JUDGE_CHECKS if section_id.endswith("_bullets") else ROLE_NARRATIVE_TAUGHT_JUDGE_CHECKS


def test_the_audit_reads_the_prompt_the_role_episode_writer_is_sent(monkeypatch: pytest.MonkeyPatch) -> None:
    """A role-episode lane's corpus is its compiled writer prompt alone: no unsent YAML template, PA core
    law, or PRODUCT_SHAPE block, and the bullet slot ids the live writer cites."""
    from apps_rg.runtime.reasoning.employment_bullet_pool import REQUIRED_BULLET_IDS
    from apps_rg.runtime.sections import section_prompt_authority_ssot as authority
    from apps_rg.runtime.sections.role_episode import prompt_compiler

    compiled: list[str] = []
    real_compile = prompt_compiler._compiled_prompt

    def _spy(cfg, payload):
        compiled.append(real_compile(cfg, payload))
        return compiled[-1]

    monkeypatch.setattr(prompt_compiler, "_compiled_prompt", _spy)
    lanes = sorted(authority.role_episode_writer_lanes())
    assert lanes == sorted((*_BULLET_LANES[:2], *_ROLE_EPISODE_NARRATIVE_LANES))
    for section_id in lanes:
        compiled.clear()
        corpus = collect_section_prompt_corpus(section_id)
        assert len(compiled) == 1, section_id
        sent = prompt_compiler._prompt_object(compiled[0], run_id="r", prompt_hash="").prompt_blocks
        assert corpus == "\n".join(str(block.content) for block in sent), section_id
        for unsent in ("unique_source_fact_ids_required", "PRODUCT_SHAPE"):
            assert unsent not in corpus, (section_id, unsent)
        assert not authority.lane_sends_reference_blocks(section_id), section_id
        bullet_lane = section_id.replace("_narrative", "_bullets")
        for slot in REQUIRED_BULLET_IDS[bullet_lane]:
            assert f"- {slot}: " in corpus, (section_id, slot)
    assert authority.lane_sends_reference_blocks("unify_bullets")


def test_each_taught_check_rule_teaches_every_concept_its_check_needs() -> None:
    """The writer's rule alone states what the audit requires for the check, with no help from other text."""
    assert {c.check_id for c in _taught_checks("slalom_bullets")} == {
        "episode_fact_grounding",
        "cross_employer_scope_purity",
        "crisp_active_bullet_voice",
        "cross_bullet_outcome_diversity",
    }
    assert {c.check_id for c in _taught_checks("slalom_narrative")} == {
        "narrative_episode_grounding",
        "episode_boundary_isolation",
        "natural_narrative_flow",
    }
    for check in (*_taught_checks("slalom_bullets"), *_taught_checks("slalom_narrative")):
        assert missing_dimension_concepts(check.rule, check.check_id) == (), check.check_id


@pytest.mark.parametrize("section_id", (*_BULLET_LANES, *_NARRATIVE_LANES))
def test_every_writer_is_told_each_taught_check_and_the_question_its_judge_asks(section_id: str) -> None:
    from apps_rg.runtime.judges.writer_taught_judge_checks import judge_check_questions

    corpus = collect_section_prompt_corpus(section_id)
    rubric = collect_section_judge_corpus(section_id)
    questions = judge_check_questions(section_id)
    for check in _taught_checks(section_id):
        assert check.rule in corpus, (section_id, check.check_id)
        # The question the writer is shown is the line the judge reads, from the one profile.
        assert f'The judges ask: "{questions[check.check_id]}"' in corpus, (section_id, check.check_id)
        assert f"- {check.check_id}: {questions[check.check_id]}" in rubric, (section_id, check.check_id)


@pytest.mark.parametrize(
    "section_id,expected",
    [
        (
            "slalom_bullets",
            {
                "judge check 'cross_bullet_outcome_diversity': the prompt never teaches ['mechanism']",
                "judge check 'cross_employer_scope_purity': the prompt never teaches ['episode_isolation']",
            },
        ),
        (
            "insurtech_narrative",
            {
                "judge check 'episode_boundary_isolation': the prompt never teaches ['episode_isolation']",
                "judge check 'narrative_episode_grounding': the prompt never teaches ['episode_isolation']",
            },
        ),
    ],
)
def test_a_role_episode_prompt_without_the_taught_rules_is_flagged(
    monkeypatch: pytest.MonkeyPatch, section_id: str, expected: set[str]
) -> None:
    """The taught rules are what teach the checks: drop them and the audit names the checks again."""
    from apps_rg.runtime.sections.role_episode import prompt_compiler

    monkeypatch.setattr(prompt_compiler, "taught_judge_checks_rule", lambda checks, questions: "")
    details = {v.detail for v in audit_section_prompt_judge_alignment(section_product_shape(section_id))}
    assert expected <= details, sorted(details)


def test_a_taught_check_no_judge_asks_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    from apps_rg.runtime.contracts.prompt_validator_vocab_ssot import (
        EMPLOYMENT_BULLET_TAUGHT_JUDGE_CHECKS,
        ROLE_NARRATIVE_TAUGHT_JUDGE_CHECKS,
        WriterTaughtJudgeCheck,
        taught_judge_checks_rule,
    )
    from apps_rg.runtime.judges import role_episode_x1d, writer_taught_judge_checks

    with pytest.raises(ValueError, match="crisp_active_bullet_voice"):
        taught_judge_checks_rule(EMPLOYMENT_BULLET_TAUGHT_JUDGE_CHECKS, {"cross_bullet_outcome_diversity": "q?"})
    planted = WriterTaughtJudgeCheck("planted_unjudged_check", "Do x.")
    with pytest.raises(ValueError, match="planted_unjudged_check"):
        writer_taught_judge_checks.assert_writer_taught_checks_are_judged(
            "slalom_bullets", (*EMPLOYMENT_BULLET_TAUGHT_JUDGE_CHECKS, planted)
        )
    # A bullet check is not a narrative one: the narrative profile refuses it.
    with pytest.raises(ValueError, match="crisp_active_bullet_voice"):
        writer_taught_judge_checks.assert_writer_taught_checks_are_judged("slalom_narrative", EMPLOYMENT_BULLET_TAUGHT_JUDGE_CHECKS)
    monkeypatch.setattr(role_episode_x1d, "EMPLOYMENT_BULLET_TAUGHT_JUDGE_CHECKS", (*EMPLOYMENT_BULLET_TAUGHT_JUDGE_CHECKS, planted))
    monkeypatch.setattr(role_episode_x1d, "ROLE_NARRATIVE_TAUGHT_JUDGE_CHECKS", (*ROLE_NARRATIVE_TAUGHT_JUDGE_CHECKS, planted))
    for section_id in ("insurtech_bullets", "slalom_narrative"):
        with pytest.raises(ValueError, match="planted_unjudged_check"):
            role_episode_x1d.judge_rubric_for(section_id)


# --------------------------------------------------------------------------- summary and headline taught checks
# Both were pinned above until run 44's live rehearsal: the summary judge asks each sentence for a
# distinct mechanism and the headline judge rejects opaque jargon, and neither writer was told.
_SUMMARY_AND_HEADLINE_TAUGHT = {
    "executive_summary": "EXECUTIVE_SUMMARY_TAUGHT_JUDGE_CHECKS",
    "headline": "HEADLINE_TAUGHT_JUDGE_CHECKS",
}


@pytest.mark.parametrize("section_id", sorted(_SUMMARY_AND_HEADLINE_TAUGHT))
def test_summary_and_headline_writers_are_told_their_taught_checks(section_id: str) -> None:
    from apps_rg.runtime.contracts import prompt_validator_vocab_ssot as vocab
    from apps_rg.runtime.judges.writer_taught_judge_checks import (
        assert_writer_taught_checks_are_judged,
        judge_check_questions,
    )

    checks = getattr(vocab, _SUMMARY_AND_HEADLINE_TAUGHT[section_id])
    assert_writer_taught_checks_are_judged(section_id, checks)
    corpus = collect_section_prompt_corpus(section_id)
    questions = judge_check_questions(section_id)
    for check in checks:
        assert missing_dimension_concepts(check.rule, check.check_id) == (), check.check_id
        assert check.rule in corpus, (section_id, check.check_id)
        assert f'The judges ask: "{questions[check.check_id]}"' in corpus, (section_id, check.check_id)


def test_the_summary_writer_is_sent_its_system_prompt_with_every_slot_filled() -> None:
    from apps_rg.runtime.sections.executive_summary_v2 import prompt_and_generate as pg

    sent = pg.build_v2_prompt_messages(
        target_company="Acme", target_title="Chief AI Officer", jd_text="", briefing_text="",
        allowed_fact_ids_ordered=["f1"], compact_verified_facts=[{"fact_id": "f1", "citable_ids": ["f1"]}],
    )[0]["content"]
    assert "{" + "taught_judge_checks_rule}" not in sent and "{" + "purpose_clause_rule}" not in sent
    assert sent in collect_section_prompt_corpus("executive_summary")


@pytest.mark.parametrize(
    "section_id,detail",
    [
        ("executive_summary", "judge check 'distinct_mechanism_to_outcome': the prompt never teaches ['mechanism']"),
        ("headline", "judge check 'natural_executive_clarity': the prompt never teaches ['natural_prose']"),
    ],
)
def test_summary_or_headline_prompt_without_the_taught_rule_is_flagged(
    monkeypatch: pytest.MonkeyPatch, section_id: str, detail: str
) -> None:
    from apps_rg.runtime.sections import headline_pa
    from apps_rg.runtime.sections.executive_summary_v2 import prompt_and_generate as pg

    monkeypatch.setitem(pg.SYSTEM_PROMPT_SSOT_SLOTS, "{taught_judge_checks_rule}", lambda: "")
    monkeypatch.setattr(headline_pa, "taught_judge_checks_rule", lambda checks, questions: "")
    details = {v.detail for v in audit_section_prompt_judge_alignment(section_product_shape(section_id))}
    assert detail in details, sorted(details)
