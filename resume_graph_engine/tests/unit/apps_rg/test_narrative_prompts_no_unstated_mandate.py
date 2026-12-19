"""Narrative writers are never told to state a mandate no allowed fact states (W5 re-attack ADV3-10).

The role-episode narrative prompt said "state the concrete business or regulatory readiness mandate";
the IBM narrative prompt said to frame "the client-account operating mandate at IBM"; the Unify
prompts said to open with "remit and mandate ownership". When no allocated fact states a mandate the
writer had to invent one (the run 43 judge rejected such a clause). The prompts now frame the role
scope the facts state and forbid adding a mandate, purpose, or driver no allowed fact states.
"""
from __future__ import annotations

from pathlib import Path

import pytest

from apps_rg.runtime.sections import ibm_narrative_pa, unify_narrative_pa
from apps_rg.runtime.sections.role_episode.lane_config import _ROLE_LANES
from apps_rg.runtime.sections.role_episode.prompt_compiler import _compiled_prompt
from apps_rg.runtime.sections.role_narrative_v2 import blind_judge_and_loop

DEMANDS = (
    "readiness mandate",
    "operating mandate",
    "mandate ownership",
    "REMIT & MANDATE FRAMING",
    "SVP Engineering mandate",
)
NO_INVENTION_RULE = "never add a mandate, purpose, or driver that no allowed fact states"

NARRATIVE_LANES = [key for key, cfg in _ROLE_LANES.items() if not cfg.is_bullet_lane]


def _payload(cfg) -> dict:
    return {
        cfg.header_key: {"title": "Co-Founder & VP of Engineering", "employer": "Example Co", "start_date": "2014-04", "end_date": "2017-03"},
        "selected_fact_plan": {"facts": [{"fact_id": "exp_example_001", "claim_text": "Built cloud claims workflows for carriers."}]},
        "allowed_fact_ids": ["exp_example_001"],
        "companion_bullet_texts": "- bul_example_001: Implemented SOC 2 controls.",
    }


@pytest.mark.parametrize("lane", NARRATIVE_LANES)
def test_role_episode_narrative_prompt_never_demands_a_mandate(lane: str) -> None:
    cfg = _ROLE_LANES[lane]
    prompt = _compiled_prompt(cfg, _payload(cfg))
    for demand in DEMANDS:
        assert demand not in prompt
    assert "ROLE SCOPE FRAMING" in prompt
    assert "target role" in prompt


@pytest.mark.parametrize("module", [ibm_narrative_pa, unify_narrative_pa, blind_judge_and_loop])
def test_ibm_and_unify_narrative_prompts_never_demand_a_mandate(module) -> None:
    source = Path(module.__file__).read_text(encoding="utf-8")
    for demand in DEMANDS:
        assert demand not in source


def test_writers_are_told_not_to_invent_one() -> None:
    cfg = _ROLE_LANES[NARRATIVE_LANES[0]]
    assert NO_INVENTION_RULE in _compiled_prompt(cfg, _payload(cfg)).replace("\n", " ")
    ibm_source = Path(ibm_narrative_pa.__file__).read_text(encoding="utf-8")
    assert "never add a mandate, purpose, or driver no allowed fact states" in ibm_source
