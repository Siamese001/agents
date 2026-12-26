"""The shared career record reader offers what the resume engine offers, and fails closed."""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

import pytest

from infrastructure.config import career_record_reader
from infrastructure.config.base_resume_reader import active_base_resume_path, load_base_resume
from infrastructure.config.career_record_reader import CareerRecordError, HeldCareerFigureError, load_career_records

REPO_ROOT = Path(__file__).resolve().parents[3]


def test_both_engines_offer_the_same_records_and_results(monkeypatch: pytest.MonkeyPatch) -> None:
    """Every career record matches; only the early career job differs in the finished resume record.

    The operator ruled on 12/25/2026 that the resume states the Ernst & Young / early career job with the base
    resume's own bullets. Outreach still offers that job's career records and never a base resume bullet.
    """
    monkeypatch.setattr(sys, "path", [str(REPO_ROOT / "resume_graph_engine" / "src"), *sys.path])
    from apps_rg.runtime.candidate_record import _accomplishments_by_employment, build_candidate_record
    from apps_rg.runtime.resume_resolution import EARLY_CAREER_EMPLOYMENT_ID

    ours = {r.record_id: (r.job.job_id, r.statement, r.results) for r in load_career_records().records}
    theirs = {
        row["fact_id"]: (job_id, row["text"], tuple(row["approved_results"]))
        for job_id, rows in _accomplishments_by_employment().items() for row in rows
    }
    assert ours == theirs and ours

    base = json.loads(active_base_resume_path().read_text(encoding="utf-8"))
    finished = {
        row["fact_id"]: (job["fact_id"], row["text"], tuple(row["approved_results"]))
        for job in build_candidate_record(base)["facts"]["employment"] for row in job["bullets"]
    }
    base_early_career = {
        row["bullet_id"]: (EARLY_CAREER_EMPLOYMENT_ID, row["text"], ())
        for job in base["facts"]["employment"] if job["fact_id"] == EARLY_CAREER_EMPLOYMENT_ID
        for row in job["bullets"]
    }
    other_jobs = {key: value for key, value in ours.items() if value[0] != EARLY_CAREER_EMPLOYMENT_ID}
    assert base_early_career and other_jobs and len(other_jobs) < len(ours)
    assert finished == {**other_jobs, **base_early_career}
    assert not ours.keys() & {row["bullet_id"] for job in base["facts"]["employment"] for row in job["bullets"]}


def _use(monkeypatch: pytest.MonkeyPatch, folder: Path, *bundles: dict[str, Any], results: dict[str, Any] | None = None) -> None:
    document = {"bundles": list(bundles), "metric_outcome_nodes": results or {}}
    (folder / "x_role_episode_bundles.json").write_text(json.dumps(document), encoding="utf-8")
    monkeypatch.setattr(career_record_reader, "_RECORDS_REL", folder)


def _bundle(**changes: Any) -> dict[str, Any]:
    return {
        "role_episode_bundle_id": "reb_a", "employer_node_id": "employment_exp_ibm_001", "claim_text": "Led the work",
        "activation_status": "ACTIVE_CONFIRMED", "support_level": "verified_operator_confirmed", **changes,
    }


def test_held_ibm_figures_unapproved_results_and_inactive_records_never_load(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    results = {
        "ok": {"metric": "$10M won", "approved": True}, "held": {"metric": "30% growth", "approved": True},
        "draft": {"metric": "$1M", "approved": False},
        "blocked": {"metric": "$2M", "approved": True, "support_level": "blocked"},
    }
    _use(
        monkeypatch, tmp_path, _bundle(linked_metric_outcome_ids=["ok", "held", "draft", "blocked", "unknown"]),
        _bundle(role_episode_bundle_id="reb_held", claim_text="Won $15M"),
        _bundle(role_episode_bundle_id="reb_off", activation_status="DRAFT"), results=results,
    )
    records = load_career_records()
    assert [r.record_id for r in records.records] == ["reb_a"]
    assert records.find("reb_a").results == ("$10M won",)
    assert records.find("reb_a").job in load_base_resume().jobs
    with pytest.raises(HeldCareerFigureError):
        records.find("reb_held")
    with pytest.raises(CareerRecordError, match="no record"):
        records.find("reb_off")


def test_missing_broken_or_unmatched_records_fail_closed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _use(monkeypatch, tmp_path, _bundle(employer_node_id="employment_exp_nowhere"))
    with pytest.raises(CareerRecordError, match="does not list"):
        load_career_records()
    path = tmp_path / "x_role_episode_bundles.json"
    path.write_text("{", encoding="utf-8")
    with pytest.raises(CareerRecordError, match="Cannot read"):
        load_career_records()
    path.unlink()
    with pytest.raises(CareerRecordError, match="No career records"):
        load_career_records()
