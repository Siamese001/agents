"""apps-test-model: LAW. The bullet pool selector scores candidates against the evidence the section's judges read.

From its first version it was told to require verified facts and shown only candidate texts and fact ids. On 12/23 it
refused every IBM candidate with 0 ("no authoritative IBM episode fact was supplied"), so the pick meant nothing.
"""
from __future__ import annotations

import importlib
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from apps_rg.runtime.contracts.metric_lexical_primitives import IBM_HELD_FIGURE_PLACEHOLDER, scan_ibm_held_figures
from apps_rg.runtime.judges.bullet_pool_claude_selector import (
    _format_bullet_pool,
    _format_competency_pool,
    _selection_prompt,
)
from apps_rg.runtime.judges.grade_only_judge_packet import attach_episode_evidence
from apps_rg.runtime.judges.judge_evidence_statements import (
    JUDGE_EVIDENCE_BLOCK_END,
    JUDGE_EVIDENCE_BLOCK_MARKER,
    SELECTOR_EVIDENCE_PACKET_KEY,
    judge_evidence_statements,
)
from apps_rg.runtime.reasoning.bullet_lane_self_consistency import SelfConsistencyPath
from apps_rg.runtime.sections.competencies_judge_fact_packet import competencies_judge_fact_packet
from apps_rg.runtime.sections.role_episode.lane_config import _ROLE_LANES

LANES = {
    "ibm_bullets": "ibm_bullets",
    "unify_bullets": "unify_bullets",
    "slalom_bullets": "role_episode",
    "insurtech_bullets": "role_episode",
}
PLATFORM = "Rebuilt the claims intake platform so adjusters close routine cases on the first call."
ALLIANCE = "Closed cloud alliances worth $15M and grew the partner pipeline across nine regional teams."


class _Reached(Exception):
    """The lane handed its context to the draft pool; nothing after it runs."""


def _facts(lane: str) -> list[dict[str, Any]]:
    slot = f"bul_{lane.removesuffix('_bullets')}_00"
    return [
        {"fact_id": f"{slot}1", "claim_text": PLATFORM, "raw_chunk": PLATFORM, "domain": "Claims"},
        {"fact_id": f"{slot}2", "claim_text": ALLIANCE, "raw_chunk": ALLIANCE, "domain": "Alliances"},
    ]


def _context_the_lane_builds(lane: str, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> dict[str, Any]:
    package = LANES[lane]
    stage = importlib.import_module(
        f"apps_rg.runtime.sections.{package}.{'lane_generation' if package == 'role_episode' else 'stage_generation'}"
    )
    parent = importlib.import_module(importlib.import_module(f"apps_rg.runtime.sections.{package}._parent").PARENT_MODULE)
    seen: dict[str, Any] = {}

    def _capture(**kwargs: Any) -> None:
        seen.update(kwargs["targeting_context"])
        raise _Reached

    for module in (stage, parent):
        monkeypatch.setattr(module, "generate_bullet_lane_with_sc_and_claude", _capture, raising=False)
    facts = _facts(lane)
    ids = [f["fact_id"] for f in facts]
    plan = {"facts": facts}
    header = {"fact_id": "exp_x", "employer": "Example Co", "title": "Partner"}
    ctx: dict[str, Any] = {
        "artifact_dir": tmp_path, "base": {}, "pool": SimpleNamespace(proof_pool_ref="", proof_pool_digest=""),
        "allowed_fact_ids": ids, "selected_fact_plan": plan,
        "runtime_payload": {"run_id": "r1", "jd_text": "JD", "selected_fact_plan": plan, "allowed_fact_ids": ids},
        "input_payload_hash": "iph", "section_compiled": SimpleNamespace(), "messages": [{"role": "user", "content": "u"}],
        "prompt_hash": "ph" * 10, "section_model": "claude-sonnet-5-5-medium",
        "provider_payload": {"model": "claude-sonnet-5-5-medium"}, "provider_request_data": {}, "tagged": {},
        "ibm_header": header, "unify_header": header, "ibm_facts": facts,
        "sid": lane, "cfg": _ROLE_LANES.get(lane), "max_output_tokens": 1200, "run_id": "r1", "facts": facts,
        "companion_text": "", "prompt_text": "Write bullets", "compiled_obj": SimpleNamespace(system_preamble="sys"),
        "generation_model": "claude-sonnet-5-5-medium",
    }
    args = SimpleNamespace(provider="external_claude", temperature=0.35, mock_judges=False, jd_text="JD")
    run = {
        "ibm_bullets": "run_ibm_generation_and_x2_stage",
        "unify_bullets": "run_unify_generation_and_x2_stage",
        "role_episode": "run_role_episode_generation_stage",
    }[package]
    with pytest.raises(_Reached):
        if package == "role_episode":
            getattr(stage, run)(args, ctx, provider_gateway_fn=lambda *_a, **_k: None)
        else:
            getattr(stage, run)(args, ctx)
    return seen


def _prompt(lane: str, context: dict[str, Any]) -> str:
    ids = tuple(f["fact_id"] for f in _facts(lane))
    paths = [
        SelfConsistencyPath(
            path_index=i, temperature=0.3, raw_output="", parse_error="", runtime_generation_status="REAL_LLM", provider_result=None,
            parsed={"bullets": [{"bullet_id": b, "bullet_text": f"Draft {i} of {b}.", "source_fact_ids": [b]} for b in ids]},
        )
        for i in (0, 1)
    ]
    return _selection_prompt(
        section_id=lane, slot_kind="bullets", pool_text=_format_bullet_pool(paths, ids),
        required_bullet_ids=ids, targeting_context=context,
    )


@pytest.mark.parametrize("lane", sorted(LANES))
def test_every_bullet_section_shows_the_selector_each_candidates_evidence(
    lane: str, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    context = _context_the_lane_builds(lane, monkeypatch, tmp_path)
    prompt = _prompt(lane, context)
    evidence = prompt.split(JUDGE_EVIDENCE_BLOCK_MARKER, 1)[1].split(JUDGE_EVIDENCE_BLOCK_END, 1)[0]
    for fact in _facts(lane):
        assert f"[{fact['fact_id']}]" in evidence
    assert PLATFORM in evidence
    assert "grew the partner pipeline across nine regional teams" in evidence
    # Word for word what the judges read, from the packet the lane gives them.
    for statement in judge_evidence_statements(attach_episode_evidence(context[SELECTOR_EVIDENCE_PACKET_KEY])):
        assert statement.text in evidence
    assert prompt.index(JUDGE_EVIDENCE_BLOCK_END) < prompt.index("CANDIDATE POOL:")


def test_the_selector_is_never_shown_a_held_figure(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    prompt = _prompt("ibm_bullets", _context_the_lane_builds("ibm_bullets", monkeypatch, tmp_path))
    assert IBM_HELD_FIGURE_PLACEHOLDER in prompt
    assert not scan_ibm_held_figures(prompt)


def test_the_packet_is_never_dumped_raw_into_another_pools_prompt() -> None:
    prompt = _selection_prompt(
        section_id="early_career_bullets", slot_kind="bullets", pool_text="pool", required_bullet_ids=None,
        targeting_context={"jd_text": "JD", SELECTOR_EVIDENCE_PACKET_KEY: [{"fact_id": "bul_ibm_002", "claim_text": ALLIANCE}]},
    )
    assert "$15M" not in prompt and SELECTOR_EVIDENCE_PACKET_KEY not in prompt


def test_the_skills_selector_reads_the_evidence_its_terms_cite_and_no_held_figure() -> None:
    packet = competencies_judge_fact_packet(
        plan_facts=[
            {"fact_id": "bul_unify_001", "claim_text": PLATFORM, "raw_chunk": PLATFORM},
            {"fact_id": "bul_ibm_002", "claim_text": ALLIANCE, "raw_chunk": ALLIANCE},
        ],
        allowed_fact_ids=["bul_unify_001", "bul_ibm_002"],
    )
    terms = [
        {"text": "Claims intake platform delivery", "source_fact_id": "bul_unify_001"},
        {"text": "Cloud alliance growth", "source_fact_ids": ["bul_ibm_002"]},
    ]
    path = SelfConsistencyPath(
        path_index=0, temperature=0.3, raw_output="", parse_error="", runtime_generation_status="REAL_LLM", provider_result=None,
        parsed={"competencies": [{"category_label": "Delivery", "competency_bundle_id": "ccb_agentic_platforms", "terms": terms}]},
    )
    prompt = _selection_prompt(
        section_id="competencies", slot_kind="competencies", pool_text=_format_competency_pool([path]),
        required_bullet_ids=None, targeting_context={"jd_text": "JD", SELECTOR_EVIDENCE_PACKET_KEY: packet},
    )
    assert JUDGE_EVIDENCE_BLOCK_MARKER in prompt
    evidence = prompt.split(JUDGE_EVIDENCE_BLOCK_MARKER, 1)[1].split(JUDGE_EVIDENCE_BLOCK_END, 1)[0]
    pool = prompt.split("CANDIDATE POOL:", 1)[1]
    for fact_id in ("bul_unify_001", "bul_ibm_002"):
        assert f"[{fact_id}]" in evidence and fact_id in pool
    for statement in judge_evidence_statements(attach_episode_evidence(packet)):
        assert statement.text in evidence
    assert PLATFORM in evidence and IBM_HELD_FIGURE_PLACEHOLDER in evidence
    assert not scan_ibm_held_figures(prompt)
