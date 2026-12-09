"""apps-test-model: LAW. An employer-lane leaf skill must be admitted by both the episode and its row.

The selector used to read only the episode's ``section_eligibility``, so a skill whose graph row
excluded an employer section still reached its bullet or narrative slots. Shared sections keep
their own gates (skill rows do not encode headline eligibility consistently).
"""
from __future__ import annotations

import json
from pathlib import Path

from apps_rg.fact_inventory.apply_skill_section_eligibility_from_facts_20261208 import widen_allowed_sections
from apps_rg.runtime.sections.graph_role_episode_selector import _skill_authority

_BUNDLE = {
    "role_episode_bundle_id": "reb_x",
    "section_eligibility": ["slalom_bullets", "slalom_narrative", "competencies", "executive_summary"],
    "graph_skill_node_ids": ["skill_x"],
}


def _row(allowed: list[str]) -> dict:
    return {
        "skill_id": "skill_x",
        "allowed_sections": allowed,
        "fact_id_links": ["fact_slalom_006"],
        "source_snippets": ["Directed 105 software engineers"],
        "activation_status": "ACTIVE",
        "support_level": "DIRECT_FROM_RESUME_ARCHIVE",
        "external_claim_policy": "derived_supported_with_fact",
    }


def test_skill_row_section_list_narrows_employer_lane_sections() -> None:
    blocked = _skill_authority(skill_id="skill_x", row=_row(["competencies"]), bundle=_BUNDLE, section_id="slalom_bullets")
    allowed = _skill_authority(skill_id="skill_x", row=_row(["slalom_bullets"]), bundle=_BUNDLE, section_id="slalom_bullets")
    assert "section_not_allowed" in blocked["reason_codes"]
    assert "section_not_allowed" not in allowed["reason_codes"]


def test_shared_sections_follow_episode_eligibility_only() -> None:
    auth = _skill_authority(skill_id="skill_x", row=_row(["slalom_bullets"]), bundle=_BUNDLE, section_id="executive_summary")
    assert "section_not_allowed" not in auth["reason_codes"]


def test_empty_skill_section_list_sets_no_restriction() -> None:
    auth = _skill_authority(skill_id="skill_x", row=_row([]), bundle=_BUNDLE, section_id="slalom_narrative")
    assert "section_not_allowed" not in auth["reason_codes"]


def test_episode_eligibility_still_applies() -> None:
    auth = _skill_authority(skill_id="skill_x", row=_row(["ibm_bullets"]), bundle=_BUNDLE, section_id="ibm_bullets")
    assert "section_not_allowed" in auth["reason_codes"]


def test_ledger_rows_admit_every_lane_section_their_verified_facts_support() -> None:
    """The widening script is a fixed point of the committed ledger: nothing left to derive."""
    ledger_path = Path(__file__).resolve().parents[5] / "src/apps_rg/fact_inventory/master_skills_arsenal_ledger.json"
    ledger = json.loads(ledger_path.read_text(encoding="utf-8"))
    assert widen_allowed_sections(ledger) == []
