"""The base résumé supplies fixed details, plus the wording of the Ernst & Young / early career job only."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

import apps_rg.runtime.candidate_record as candidate_record
from apps_rg.runtime import final_resume_outputs
from apps_rg.runtime.c0.allocation.detail_ownership import locked_copy_lines
from apps_rg.runtime.c0.c0_fact_anchor import hydrate_judge_allowed_fact_packet_rows
from apps_rg.runtime.c0.graph_story_authority import verbatim_base_resume_bullet_ids
from apps_rg.runtime.judges.intro_fact_packet import build_intro_judge_fact_packet
from apps_rg.runtime.locked_copy.locked_copy_manifest import build_locked_sections
from apps_rg.runtime.resume_resolution import (
    BASE_RESUME_FACT_FIELDS,
    BASE_RESUME_JOB_FIELDS,
    EARLY_CAREER_EMPLOYMENT_ID,
    EARLY_CAREER_WORDING_FIELDS,
    base_resume_wording_for_comparison,
    fixed_details_only,
    load_lane_base_resume_json,
    resolve_resume_for_lanes,
)
from apps_rg.runtime.sections.role_narrative_v2.contract_emitter import intro_allowed_fact_ids


def _loaded() -> dict:
    return load_lane_base_resume_json()[0]


def _base_only_wording() -> list[str]:
    """Every other job's accomplishment lines that the base résumé writes and no career record writes."""
    record = json.dumps(candidate_record.build_candidate_record(_loaded()), ensure_ascii=False)
    lines: list[str] = []
    for job in base_resume_wording_for_comparison()["facts"]["employment"]:
        if job["fact_id"] == EARLY_CAREER_EMPLOYMENT_ID:
            continue
        lines += [job[k] for k in ("mandate_line", "role_narrative", "capsule_bullet") if job.get(k)]
        lines += [bullet["text"] for bullet in job["bullets"]]
    kept = [line for line in lines if line not in record]
    assert len(kept) >= 10
    return kept


def _assert_no_base_wording(text: str) -> None:
    assert [line for line in _base_only_wording() if line in text] == []


def test_the_loader_returns_only_the_template_details() -> None:
    loaded, wording = _loaded(), base_resume_wording_for_comparison()
    assert set(loaded["facts"]) == set(BASE_RESUME_FACT_FIELDS)
    for job in loaded["facts"]["employment"]:
        own = EARLY_CAREER_WORDING_FIELDS if job["fact_id"] == EARLY_CAREER_EMPLOYMENT_ID else ()
        assert set(job) == {*BASE_RESUME_JOB_FIELDS, *own}
    assert loaded["header"] == wording["header"]
    for section in ("education", "certifications"):
        assert loaded["facts"][section] == wording["facts"][section]
    assert [job["employer"] for job in loaded["facts"]["employment"]] == [
        job["employer"] for job in wording["facts"]["employment"]
    ]


def test_a_named_or_inline_base_resume_is_reduced_the_same_way(tmp_path: Path) -> None:
    raw = json.dumps(base_resume_wording_for_comparison())
    path = tmp_path / "resume.json"
    path.write_text(raw, encoding="utf-8")
    for resolved in (
        resolve_resume_for_lanes(source_resume_text=raw),
        resolve_resume_for_lanes(source_resume_ref=str(path)),
    ):
        assert resolved.resume_dict == _loaded()
        _assert_no_base_wording(json.dumps(resolved.resume_payload, ensure_ascii=False))


def test_a_document_that_is_not_a_base_resume_record_is_unchanged() -> None:
    assert fixed_details_only({"name": "x", "experience": [1]}) == {"name": "x", "experience": [1]}


def test_the_early_career_section_prints_the_base_resume_bullets() -> None:
    wording = next(
        job for job in base_resume_wording_for_comparison()["facts"]["employment"]
        if job["fact_id"] == EARLY_CAREER_EMPLOYMENT_ID
    )
    sections = {s.section_id: json.loads(s.copied_text) for s in build_locked_sections(_loaded())}
    for section_id in ("early_career", "ey"):
        assert sections[section_id]["bullets"] == wording["bullets"]
    assert locked_copy_lines() == (wording["role_narrative"], *(b["text"] for b in wording["bullets"]))
    _assert_no_base_wording(json.dumps(list(sections.values()), ensure_ascii=False))


def test_the_fallback_resume_prints_no_base_wording(tmp_path: Path) -> None:
    blob = final_resume_outputs._fallback_final_resume_blob(tmp_path, None)
    _assert_no_base_wording(json.dumps(blob, ensure_ascii=False).replace('\\"', '"'))


def test_judges_see_a_job_as_its_fixed_details() -> None:
    ids = [job["fact_id"] for job in _loaded()["facts"]["employment"]]
    for compact in (False, True):
        rows = hydrate_judge_allowed_fact_packet_rows(existing_facts=[], target_ids=ids, compact_schema=compact)
        assert [r["fact_id"] for r in rows] == ids
        _assert_no_base_wording(json.dumps(rows, ensure_ascii=False))


def test_a_draft_that_copies_a_base_bullet_is_still_caught() -> None:
    unify = next(j for j in base_resume_wording_for_comparison()["facts"]["employment"] if j["fact_id"] == "exp_unify_001")
    draft = {"bullets": [{"bullet_id": "bul_unify_001", "bullet_text": unify["bullets"][0]["text"]}]}
    assert verbatim_base_resume_bullet_ids(draft, base_resume=_loaded(), section_id="unify_bullets") == ["bul_unify_001"]


@pytest.mark.parametrize("employer", ["unify", "ibm"])
def test_an_intro_can_cite_its_finished_bullets_and_only_those_with_evidence(employer: str) -> None:
    allowed = intro_allowed_fact_ids(["reb_x"], {"bullet_ids": [f"bul_{employer}_001", f"bul_{employer}_002"]})
    packet = build_intro_judge_fact_packet(
        {"facts": [{"fact_id": "reb_x", "claim_text": "Led work."}]},
        companion_facts=[{"fact_id": f"bul_{employer}_001", "claim_text": "Career record behind the bullet."}],
        allowed_fact_ids=allowed,
    )
    assert set(packet["allowed_fact_ids"]) == {"reb_x", f"bul_{employer}_001"}
