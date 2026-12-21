"""The headline, executive summary and Skills writers read the whole job description and briefing.

Each of these prompts once carried a cut of the target (a fixed number of leading characters, or only
the lines holding one of a few keywords). Qualifications sit late in a job description, so the writer
never saw them; the keyword filter kept nothing at all for some roles. The judge that grades a headline
and the repair turns that rewrite these sections read the same whole texts.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

#: Neutral wording: none of these lines holds a word the retired Skills filter looked for.
JD_LINES = [f"Duty {i:03d}: run the regional logistics program and report results to the board." for i in range(1, 101)]
BRIEF_LINES = [f"Note {i:03d}: the company is replacing its warehouse systems over three years." for i in range(1, 101)]
JD_TEXT = "\n".join(JD_LINES)
BRIEFING = "\n".join(BRIEF_LINES)


def _assert_whole_target(prompt: str) -> None:
    assert [line for line in JD_LINES if line not in prompt] == []
    assert [line for line in BRIEF_LINES if line not in prompt] == []


def test_sample_target_is_longer_than_every_retired_cut() -> None:
    assert len(JD_TEXT) > 7000 and len(BRIEFING) > 7000


def test_executive_summary_writer_reads_the_whole_target() -> None:
    from apps_rg.runtime.sections.executive_summary_v2.prompt_and_generate import build_v2_prompt_messages

    messages = build_v2_prompt_messages(
        target_company="Example Freight",
        target_title="VP Operations Technology",
        jd_text=JD_TEXT,
        briefing_text=BRIEFING,
        allowed_fact_ids_ordered=["fact_1"],
        compact_verified_facts=[{"fact_id": "fact_1", "claim_text": "Ran a 40 person engineering team."}],
    )
    user = messages[1]["content"]
    _assert_whole_target(user)
    # Line breaks survive, so headings and list items stay readable.
    assert JD_TEXT in user and BRIEFING in user


def test_executive_summary_prompt_says_so_when_there_is_no_target_text() -> None:
    from apps_rg.runtime.sections.executive_summary_v2.prompt_and_generate import build_v2_prompt_messages

    user = build_v2_prompt_messages(
        target_company="Example Freight",
        target_title="VP Operations Technology",
        jd_text="",
        briefing_text="  ",
        allowed_fact_ids_ordered=["fact_1"],
        compact_verified_facts=[{"fact_id": "fact_1", "claim_text": "Ran a 40 person engineering team."}],
    )[1]["content"]
    assert user.count("None provided.") == 2


def test_headline_writer_reads_the_whole_target(monkeypatch: pytest.MonkeyPatch) -> None:
    from apps_rg.runtime.sections import headline_pa

    monkeypatch.setattr(
        "apps_rg.runtime.sections.headline_positioning_evidence.format_headline_positioning_evidence_pack",
        lambda payload, section_id="headline": "POSITIONING",
    )
    assembly = headline_pa.build_headline_assembly_input(
        {
            "target_title": "VP Operations Technology",
            "target_company": "Example Freight",
            "jd_text": JD_TEXT,
            "briefing": BRIEFING,
            "selected_fact_plan": {},
            "proof_pool_metadata": {"headline_positioning_bundle_consumption": True},
        },
        "- fact_1: Ran a 40 person engineering team.",
        "- Example Employer",
        request_id="r",
        run_id="r",
        trace_root="t",
    )
    _assert_whole_target(assembly.c0_jd_requirements.content)


@pytest.mark.parametrize("escaped_newlines", [False, True], ids=["plain", "escaped"])
def test_skills_drafting_paths_read_the_whole_target(escaped_newlines: bool) -> None:
    from apps_rg.runtime.sections.competency_capability_evidence import (
        append_competencies_path_diversity_to_messages,
    )

    system = "\n".join(
        [
            "<candidate_facts>",
            "CANONICAL_EMPLOYMENT_BULLETS:",
            "- bul_1: Ran a 40 person engineering team.",
            "</candidate_facts>",
            "<jd_requirements>",
            "TARGET_TITLE (NOT PROOF): VP Operations Technology",
            f"JD_TEXT (ranking/targeting only): {JD_TEXT}",
            f"BRIEFING (NOT PROOF): {BRIEFING}",
            "Do not use the JD or briefing as proof.",
            "</jd_requirements>",
            '<example id="1">EXAMPLE_BODY</example>',
        ]
    )
    if escaped_newlines:
        system = system.replace("\n", "\\n")
    for path_index in range(2):
        compact = append_competencies_path_diversity_to_messages(
            [{"role": "system", "content": system}], path_index=path_index, temperature=0.4
        )[0]["content"]
        _assert_whole_target(compact)
        assert "TARGET_TITLE (NOT PROOF): VP Operations Technology" in compact
        assert "Do not use the JD or briefing as proof." in compact
        assert "EXAMPLE_BODY" not in compact


def test_headline_judge_reads_the_target_the_writer_read(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    from apps_rg.runtime.sections import lane_perf_sync_helpers as helpers

    monkeypatch.setattr(helpers, "evaluate_final_headline_pre_judge_contract", lambda **_kw: {"pass": True, "issues": []})
    seen: list[dict[str, Any]] = []

    def _judges(**kwargs: Any) -> list[Any]:
        seen.append(kwargs["targeting_context"])
        return []

    unused = dict.fromkeys(
        (
            "word_count_fn", "has_valid_prefix_fn", "clarity_report_fn", "evaluate_grounding_fn",
            "coerce_segment_ledger_fn", "recite_bundle_fn", "repair_grounding_fn", "normalize_ledger_fn",
            "build_canon_fn", "build_coverage_fn",
        )
    )
    helpers.execute_headline_judges_with_final_display_gate(
        headline_line="A | B | C | D", parsed={}, parsed_for_x2={}, claim_ledger=[], canon_doc={}, coverage={},
        allowed_fact_ids=set(), proof_pool_metadata=None,
        runtime_payload={"jd_text": JD_TEXT, "briefing": BRIEFING, "selected_fact_plan": {}},
        judge_keys=["slot1_judge"], companion_context="", judge_mode="mocked", judge_allowed_mock=True,
        artifact_dir=tmp_path, allowed_fact_packet=[], target_title="VP Operations Technology",
        target_company="Example Freight", word_min=10, word_max=14, run_judges_fn=_judges,
        write_json_fn=lambda *_a, **_kw: None, **unused,
    )
    assert [(c["jd_text"], c["briefing"]) for c in seen] == [(JD_TEXT, BRIEFING)]


def test_repair_turns_read_the_whole_target() -> None:
    from apps_rg.runtime.sections import ExecutiveVoiceRepairAgent as repair

    target = {"target_title": "VP Operations Technology", "target_company": "Example Freight", "jd_text": JD_TEXT, "briefing": BRIEFING}
    findings = {"findings": ["generic wording"]}
    _assert_whole_target(repair._build_headline_repair_prompt("A | B | C | D", findings, [], target))
    _assert_whole_target(repair._build_competencies_repair_prompt([], findings, [], target))
    unit_prompt = repair._build_competency_unit_rewrite_prompt({"units_to_reword": []}, findings, target)
    assert JD_TEXT in unit_prompt


def test_executive_summary_template_names_the_texts_it_carries() -> None:
    from apps_rg.runtime.sections.executive_summary_v2.prompt_and_generate import load_v2_prompt_template

    text = json.dumps(load_v2_prompt_template())
    for retired in ("JD_TARGETING_SUMMARY", "BRIEFING_NOTES", "JD_SUMMARY", "jd_excerpt", "briefing_excerpt"):
        assert retired not in text, retired
