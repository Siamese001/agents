"""The engine reads the candidate's employment identity from the base résumé, never from a restatement.

Operator rulings (12/20/2026) the base résumé already states and the engine must follow:
Unify Consulting ended (no "to present"); the IBM title is the base résumé's; Ernst & Young and
the early-career roles are one combined entry.
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest
import yaml

from apps_rg.repository_layout import apps_rg_package_root
from apps_rg.runtime.base_resume_employment import (
    BaseResumeEmploymentError,
    base_resume_employment,
    employment_header,
    employment_identity,
    employment_node_id,
    employment_time_window,
)

REPO = Path(__file__).resolve().parents[3]
APP_ROOT = apps_rg_package_root(REPO)
BASE_RESUME = APP_ROOT / "resume" / "base" / "amit_ayer_base_resume_v1.json"
FACT_INVENTORY = APP_ROOT / "fact_inventory"
TEMPLATES = APP_ROOT / "prompt_assembly" / "templates"


def _base_rows() -> dict[str, dict]:
    doc = json.loads(BASE_RESUME.read_text(encoding="utf-8"))
    return {str(e["fact_id"]): e for e in doc["facts"]["employment"]}


def _window(row: dict) -> str:
    end = "present" if row.get("is_current") else row["end_date"]
    return f"{row['start_date']} to {end}"


def test_helper_returns_the_base_resume_rows_verbatim() -> None:
    rows = _base_rows()
    assert [r["fact_id"] for r in base_resume_employment()] == list(rows)
    for fact_id, row in rows.items():
        ident = employment_identity(fact_id)
        assert ident == employment_identity(employment_node_id(fact_id))
        for field in ("employer", "title", "location", "start_date", "end_date", "is_current"):
            assert ident[field] == row[field]
        assert employment_time_window(fact_id) == _window(row)
        header = employment_header(fact_id)
        assert header["title"] == row["title"] and header["employer"] == row["employer"]


def test_unknown_employment_id_fails_closed() -> None:
    with pytest.raises(BaseResumeEmploymentError):
        employment_identity("exp_not_in_base_001")


def test_unify_window_is_the_base_resume_window_not_present() -> None:
    row = _base_rows()["exp_unify_001"]
    assert row["is_current"] is False and row["end_date"] != "present"
    assert employment_time_window("employment_exp_unify_001") == _window(row)
    assert not employment_time_window("employment_exp_unify_001").endswith("present")


@pytest.mark.parametrize("employer", ["unify", "ibm", "slalom", "insurtech"])
def test_role_episode_bundle_files_restate_no_dates(employer: str) -> None:
    doc = json.loads((FACT_INVENTORY / f"{employer}_role_episode_bundles.json").read_text(encoding="utf-8"))
    assert "time_window" not in doc
    assert all("time_window" not in b for b in doc["bundles"])
    employment_identity(doc["employer_node_id"])  # the bundle file names a base-resume entry


@pytest.mark.parametrize(
    "section_id,builder",
    [
        ("unify_bullets", "apps_rg.runtime.sections.unify_role_episode_evidence"),
        ("ibm_bullets", "apps_rg.runtime.sections.ibm_role_episode_evidence"),
    ],
)
def test_role_episode_evidence_stamps_the_base_resume_window(section_id: str, builder: str) -> None:
    import importlib

    mod = importlib.import_module(builder)
    packet_fn = next(
        getattr(mod, name)
        for name in dir(mod)
        if name.startswith("build_") and name.endswith("_role_episode_section_packet")
    )
    packet = packet_fn(section_id)
    assert packet["time_window"] == employment_time_window(packet["employer_node_id"])
    for record in packet["role_episode_bundles"]:
        assert record["time_window"] == packet["time_window"]


def test_c0_fact_anchor_employment_rows_are_the_base_resume_rows() -> None:
    from apps_rg.runtime.c0.c0_fact_anchor import _load_full_judge_evidence_corpora

    employment = _load_full_judge_evidence_corpora(str(REPO))["employment_by_id"]
    for fact_id, row in _base_rows().items():
        anchored = employment[fact_id]
        assert "time_window" not in anchored
        for field in ("employer", "title", "start_date", "end_date", "is_current"):
            assert anchored[field] == row[field]


@pytest.mark.parametrize(
    "template",
    [
        "unify_bullet_tailor_v1.yaml",
        "unify_position_narrative_v1.yaml",
        "ibm_bullet_tailor_v1.yaml",
        "ibm_position_narrative_v1.yaml",
    ],
)
def test_template_role_headers_name_the_base_resume_field_and_restate_no_value(template: str) -> None:
    doc = yaml.safe_load((TEMPLATES / template).read_text(encoding="utf-8"))
    fields = doc["role_header_fields"]
    assert set(fields) == {"company", "location", "historical_title", "dates"}
    for spec in fields.values():
        assert "value" not in spec
        assert str(spec["source"]).startswith("canonical_json.employment[")


def test_prompt_authority_stub_headers_are_the_base_resume_headers() -> None:
    from apps_rg.runtime.sections.section_prompt_authority_ssot import _legacy_i0_stub

    assert _legacy_i0_stub("unify_bullets")["unify_header"] == employment_header("exp_unify_001")
    assert _legacy_i0_stub("unify_narrative")["unify_header"] == employment_header("exp_unify_001")
    assert _legacy_i0_stub("ibm_bullets")["ibm_header"] == employment_header("exp_ibm_001")


def test_ibm_title_is_the_base_resume_title_everywhere_it_is_rendered() -> None:
    from apps_rg.runtime.base_resume_employment import role_episode_bundle_title
    from apps_rg.runtime.sections.ibm_role_episode_evidence import build_ibm_role_episode_section_packet

    title = _base_rows()["exp_ibm_001"]["title"]
    doc = json.loads((FACT_INVENTORY / "ibm_role_episode_bundles.json").read_text(encoding="utf-8"))
    assert all("title" not in b for b in doc["bundles"])  # the bundle file restates no title
    assert {role_episode_bundle_title(b) for b in doc["bundles"]} == {title}
    packet = build_ibm_role_episode_section_packet("ibm_bullets")
    assert {r["title"] for r in packet["role_episode_bundles"]} == {title}
    for name in ("ibm_bullet_tailor_v1.yaml", "ibm_position_narrative_v1.yaml"):
        assert "Lead Client Partner operating remit" not in (TEMPLATES / name).read_text(encoding="utf-8")


def test_bundle_without_title_and_unknown_employer_fails_closed() -> None:
    from apps_rg.runtime.base_resume_employment import role_episode_bundle_title

    assert role_episode_bundle_title({"title": "Own role label", "employer_node_id": "x"}) == "Own role label"
    with pytest.raises(BaseResumeEmploymentError):
        role_episode_bundle_title({"employer_node_id": "employment_exp_not_in_base_001"})
