"""The base résumé supplies fixed details only; accomplishments come from approved career records."""

from __future__ import annotations

import copy
import json
from pathlib import Path

import pytest

import apps_rg.bare_pipeline as bare_pipeline
import apps_rg.runtime.candidate_record as candidate_record
from apps_rg.runtime.candidate_record import CandidateRecordError, build_candidate_record
from apps_rg.runtime.contracts.metric_lexical_primitives import scan_ibm_held_figures
from apps_rg.runtime.resume_resolution import EARLY_CAREER_EMPLOYMENT_ID, base_resume_wording_for_comparison
from apps_rg.runtime.sections.role_episode_bundle_registry import (
    ROLE_EPISODE_BUNDLE_DIR,
    load_role_episode_bundle_doc,
)

MARK = "ZZBASEONLY"
FIXED_JOB_FIELDS = ("employer", "title", "location", "start_date", "end_date")


@pytest.fixture()
def base_resume() -> dict:
    return copy.deepcopy(base_resume_wording_for_comparison())


def _mark_every_accomplishment(base: dict) -> dict:
    """Put a marker in every base résumé field the operator ruled out as a source."""
    for job in base["facts"]["employment"]:
        if job["fact_id"] == EARLY_CAREER_EMPLOYMENT_ID:
            continue  # the one job the operator has the résumé word from the base résumé
        for field in ("mandate_line", "role_narrative", "capsule_bullet", "earlier_quantitative_foundation"):
            job[field] = f"{MARK} {field}"
        for bullet in job["bullets"]:
            bullet["text"] = f"{MARK} saved $999M"
    for field in ("skills", "metrics_summary", "value_bar", "csuite_capability_categories", "csuite_credentials_footer"):
        base["facts"][field] = [{"category": MARK, "terms": [MARK]}]
    return base


def test_fixed_details_come_from_the_base_resume(base_resume: dict) -> None:
    record = build_candidate_record(base_resume)
    assert record["header"] == base_resume["header"]
    assert record["facts"]["education"] == base_resume["facts"]["education"]
    assert record["facts"]["certifications"] == base_resume["facts"]["certifications"]
    assert [[job[f] for f in FIXED_JOB_FIELDS] for job in record["facts"]["employment"]] == [
        [job[f] for f in FIXED_JOB_FIELDS] for job in base_resume["facts"]["employment"]
    ]


def test_no_base_resume_accomplishment_reaches_the_record(base_resume: dict) -> None:
    plain = build_candidate_record(copy.deepcopy(base_resume))
    marked = build_candidate_record(_mark_every_accomplishment(base_resume))
    assert MARK not in json.dumps(marked)
    assert marked == plain


def test_the_early_career_job_is_stated_with_the_base_resume_bullets(base_resume: dict) -> None:
    def early(document: dict) -> dict:
        return next(j for j in document["facts"]["employment"] if j["fact_id"] == EARLY_CAREER_EMPLOYMENT_ID)

    stated = [row["text"] for row in early(build_candidate_record(base_resume))["bullets"]]
    assert stated == [bullet["text"] for bullet in early(base_resume)["bullets"]]
    early(base_resume)["bullets"] = []
    with pytest.raises(CandidateRecordError, match="does not supply accomplishments"):
        build_candidate_record(base_resume)


def test_every_result_offered_is_approved_and_no_ibm_statement_holds_a_held_figure(base_resume: dict) -> None:
    approved: set[str] = set()
    refused: set[str] = set()
    for path in ROLE_EPISODE_BUNDLE_DIR.glob("*_role_episode_bundles.json"):
        for node in load_role_episode_bundle_doc(path)["metric_outcome_nodes"].values():
            (approved if node.get("approved") is True else refused).add(str(node["metric"]).strip())
    jobs = {job["fact_id"]: job for job in build_candidate_record(base_resume)["facts"]["employment"]}
    offered = {result for job in jobs.values() for row in job["bullets"] for result in row["approved_results"]}
    assert offered
    assert offered <= approved
    assert refused and not offered & (refused - approved)
    for row in jobs["exp_ibm_001"]["bullets"]:
        assert not scan_ibm_held_figures(" ".join([row["text"], *row["approved_results"]]))


def test_a_held_ibm_figure_in_a_career_record_is_left_out(monkeypatch) -> None:
    monkeypatch.setattr(
        "apps_rg.runtime.assembly.full_resume_llm_coherence._load_approved_metric_outcome_nodes",
        lambda: {"m_held": {"metric": "cut cost by thirty percent"}, "m_ok": {"metric": "20% joint revenue growth"}},
    )
    bundle = {
        "role_episode_bundle_id": "reb",
        "employer_node_id": "employment_exp_ibm_001",
        "claim_text": "Led alliance work",
        "activation_status": "ACTIVE_CONFIRMED",
        "support_level": "verified_operator_confirmed",
        "linked_metric_outcome_ids": ["m_held", "m_ok", "m_unapproved"],
    }
    rows = [
        bundle,
        {**bundle, "role_episode_bundle_id": "held", "claim_text": "Closed $15M in deals"},
        {**bundle, "role_episode_bundle_id": "quarantined", "support_level": "quarantined_unverified_synthetic"},
        {**bundle, "role_episode_bundle_id": "retired", "activation_status": "RETIRED"},
    ]
    monkeypatch.setattr(
        "apps_rg.runtime.sections.role_episode_bundle_registry.get_all_role_episode_bundles",
        lambda path: rows if path.name.startswith("ibm_") else [],
    )
    assert candidate_record._accomplishments_by_employment() == {
        "exp_ibm_001": [{"fact_id": "reb", "text": "Led alliance work", "approved_results": ["20% joint revenue growth"]}]
    }


def test_a_job_without_a_career_record_stops_the_run(base_resume: dict) -> None:
    base_resume["facts"]["employment"][0]["fact_id"] = "exp_unknown_001"
    with pytest.raises(CandidateRecordError, match="does not supply accomplishments"):
        build_candidate_record(base_resume)
    with pytest.raises(bare_pipeline.BarePipelineError, match="cannot build the candidate record"):
        bare_pipeline._candidate_record_source(json.dumps(base_resume))


def test_the_one_pass_resume_and_email_print_career_records_only(base_resume: dict) -> None:
    source = bare_pipeline._candidate_record_source(json.dumps(_mark_every_accomplishment(base_resume)))
    resume = bare_pipeline._render_deterministic_resume(resume_source=source, company="Acme", role="VP")
    email = bare_pipeline._render_deterministic_email(resume_source=source, company="Acme", role="VP")
    assert MARK not in resume + email
    jobs = json.loads(source)["facts"]["employment"]
    assert all(f"- {job['bullets'][0]['text']}" in resume for job in jobs)


def test_the_judge_sees_the_whole_record(monkeypatch, tmp_path: Path, base_resume: dict) -> None:
    source = bare_pipeline._candidate_record_source(json.dumps(base_resume))
    seen: dict[str, str] = {}

    def capture(*, prompt: str, **_kwargs):
        seen["prompt"] = prompt
        raise bare_pipeline.AppsResearchProviderGatewayError("stop after capture")

    monkeypatch.setattr(bare_pipeline, "invoke_ide_cli_judge", capture)
    with pytest.raises(bare_pipeline.BarePipelineError):
        bare_pipeline._run_x3_evaluation(
            run_dir=tmp_path, jd_text="jd", resume_source=source, research_brief="brief",
            tailored_resume="resume", outreach_email="email", sources=[],
        )
    assert source in seen["prompt"]
