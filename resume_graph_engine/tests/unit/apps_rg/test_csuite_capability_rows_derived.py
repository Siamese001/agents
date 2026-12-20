"""The C-suite capability rows come from the verified base resume, never canned prose (W5 re-attack NEW-7).

``csuite_capability_display_rows`` returned two blocks of prose written into the code when the role
or the graph profile matched a keyword; one stated the held "$15M AWS/Azure/Databricks alliances".
The synthesized final-resume path (reached by ops_scripts/run_e2e_authoritative_smoke.py) printed it.
The canned branches are deleted; every row is the candidate's own base-resume data.
"""
from __future__ import annotations

import inspect
import json
from pathlib import Path

import pytest

from apps_rg.runtime.assembly import competencies_display
from apps_rg.runtime.assembly.competencies_display import csuite_capability_display_rows

BASE_RESUME = (
    Path(__file__).resolve().parents[3] / "src" / "apps_rg" / "resume" / "base" / "amit_ayer_base_resume_v1.json"
)


def _base() -> dict:
    return json.loads(BASE_RESUME.read_text(encoding="utf-8"))


def _base_rows(base: dict) -> list[tuple[str, str]]:
    return [(c["category"], c["summary"]) for c in base["facts"]["csuite_capability_categories"]][:6]


@pytest.mark.parametrize("profile", ["insurance_agentic_ai", "insurance_it_strategy", "svp_agentic_engineering"])
def test_rows_are_the_base_resume_categories_for_every_profile(profile: str) -> None:
    base = _base()
    snapshot = {**base, "_selected_graph_evidence_plan": {"target_role_profile": profile}}
    assert csuite_capability_display_rows(snapshot) == _base_rows(base)


def test_no_role_or_company_keyed_canned_text() -> None:
    assert list(inspect.signature(csuite_capability_display_rows).parameters) == ["base_or_snapshot"]
    source = inspect.getsource(competencies_display)
    assert "AWS/Azure/Databricks alliances" not in source
    assert "$82M+ P&L" not in source


def test_without_base_categories_rows_fall_back_to_the_snapshot_clusters() -> None:
    snapshot = {
        "competencies": [
            {"category_label": "Agentic AI Platforms", "terms": [{"text": "Multi-Agent Orchestration"}]},
        ]
    }
    rows = csuite_capability_display_rows(snapshot)
    assert all("$15M" not in summary for _, summary in rows)
