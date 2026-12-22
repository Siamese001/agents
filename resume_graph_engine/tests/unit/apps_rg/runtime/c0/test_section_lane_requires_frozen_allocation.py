"""A section lane drafts only against the frozen whole-resume allocation, in every mode.

Live patch runs 34 (``9e406d0b9908``) and 37 (``0ead0a8baefb``) ran role-episode lanes with no
frozen allocation bound. The proof pool fell back to a section-only plan with one slot per
selected skill, so the writer and the X2 count gate asked InsurTech for 24 bullets and Slalom for
29 or 30 while the pool fills 2 or 4. There is no such fallback now: an unbound lane stops at its
proof stage, before any prompt or model call, under the product path, the test harness and the
product-shortcut settings alike.

Every reader of a lane's slot list follows the allocated slots: the pool and the writer's count,
the rewrite note, the narrative's companion-bullet loader and the Unify reselection. Two real
allocations pin that: a CAIO plan (InsurTech 2 slots, Unify 5) and an insurance plan
(InsurTech 3 slots). Real graph, real allocator, no model or network call.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from apps_rg.runtime.c0.graph_skill_embedding_allocation import GRAPH_SKILL_EMBEDDING_ALLOWLISTS_ENV
from apps_rg.runtime.c0.resume_graph_allocation import (
    ALLOCATION_PLAN_ENV,
    ALLOCATION_USAGE_LEDGER_ENV,
    SECTION_EVIDENCE_CONTRACTS_ENV,
    SECTION_SOURCE_PLANS_ENV,
    WholeResumeAllocationUnboundError,
    build_whole_resume_graph_allocation,
    slice_section_plan_for_allocation,
    write_whole_resume_graph_allocation_bundle,
)
from apps_rg.runtime.proof_pool_resolver import resolve_section_proof_pool
from apps_rg.runtime.reasoning.employment_bullet_pool import REQUIRED_BULLET_IDS
from apps_rg.runtime.sections.role_episode.lane_config import (
    _ROLE_LANES,
    resolve_frozen_allocation_bullet_ids,
    resolve_role_episode_expected_bullet_count,
    resolve_role_episode_required_bullet_ids,
)
from apps_rg.runtime.sections.unify_role_episode_evidence import active_unify_bullet_slot_ids

RGE_ROOT = Path(__file__).resolve().parents[5]

# Two mandate routes the multi-JD benchmark covers: the allocator gives InsurTech 2 slots on the
# CAIO route and 3 on an insurance route (``mandate_routing_engine.SLOT_BUDGET_BY_PROFILE``).
_PROFILES: dict[str, dict[str, str]] = {
    "caio": {
        "target_role": "Chief AI Officer",
        "jd_text": "Chief AI Officer. Lead enterprise AI strategy, agentic platforms, cloud modernization and engineering teams in regulated insurance.",
    },
    "insurance": {
        "target_role": "SVP IT Strategy & Innovation",
        "jd_text": "Insurance carrier. Lead P&C core modernization, IT strategy and AI governance.",
    },
}
_EXPECTED_SLOTS = {
    ("caio", "insurtech_bullets"): 2,
    ("insurance", "insurtech_bullets"): 3,
}
_ALLOCATION_ENVS = (
    ALLOCATION_PLAN_ENV,
    ALLOCATION_USAGE_LEDGER_ENV,
    SECTION_EVIDENCE_CONTRACTS_ENV,
    SECTION_SOURCE_PLANS_ENV,
    GRAPH_SKILL_EMBEDDING_ALLOWLISTS_ENV,
)
_MODES = {
    "product": {},
    "test_harness": {"APPS_RG_TEST_HARNESS": "1"},
    "product_shortcuts": {"APPS_RG_ALLOW_PRODUCT_SHORTCUTS": "1"},
}


@pytest.fixture(scope="module")
def frozen_allocations(tmp_path_factory: pytest.TempPathFactory) -> dict[str, dict[str, Any]]:
    """Each profile's real whole-resume allocation, written by the production writer."""
    out: dict[str, dict[str, Any]] = {}
    for name, targeting in _PROFILES.items():
        bundle = build_whole_resume_graph_allocation(
            repo_root=RGE_ROOT,
            target_role=targeting["target_role"],
            jd_text=targeting["jd_text"],
            briefing_text=targeting["jd_text"],
        )
        refs = write_whole_resume_graph_allocation_bundle(
            bundle, output_dir=tmp_path_factory.mktemp(f"allocation_{name}")
        )
        out[name] = {"bundle": bundle, "refs": refs}
    return out


def _bind(monkeypatch: pytest.MonkeyPatch, refs: dict[str, str]) -> None:
    monkeypatch.setenv(ALLOCATION_PLAN_ENV, refs["allocation_plan"])
    monkeypatch.setenv(ALLOCATION_USAGE_LEDGER_ENV, refs["usage_ledger"])
    monkeypatch.setenv(SECTION_EVIDENCE_CONTRACTS_ENV, refs["section_final_evidence_contracts"])
    monkeypatch.setenv(SECTION_SOURCE_PLANS_ENV, refs["section_plans"])
    monkeypatch.delenv(GRAPH_SKILL_EMBEDDING_ALLOWLISTS_ENV, raising=False)


def _slice(bundle: dict[str, Any], section_id: str) -> dict[str, Any]:
    return slice_section_plan_for_allocation(
        section_plan=bundle["section_plans"][section_id],
        allocation_plan=bundle["allocation_plan"],
        final_evidence_contract=bundle["section_final_evidence_contracts"][section_id],
        section_id=section_id,
    )


def _plan_slots(bundle: dict[str, Any], section_id: str) -> list[str]:
    return [
        str(row["claim_unit_id"]).rsplit(":", 1)[-1]
        for row in bundle["allocation_plan"]["assignments"]
        if row["section_id"] == section_id
    ]


# --------------------------------------------------------------- no unbound section-only plan


@pytest.mark.parametrize("section_id", ("insurtech_bullets", "slalom_bullets"))
@pytest.mark.parametrize("mode", tuple(_MODES))
def test_unbound_lane_fails_closed_before_drafting_in_every_mode(
    monkeypatch: pytest.MonkeyPatch, section_id: str, mode: str
) -> None:
    for name in _ALLOCATION_ENVS:
        monkeypatch.delenv(name, raising=False)
    for name in ("APPS_RG_TEST_HARNESS", "APPS_RG_ALLOW_PRODUCT_SHORTCUTS"):
        monkeypatch.delenv(name, raising=False)
    for name, value in _MODES[mode].items():
        monkeypatch.setenv(name, value)

    with pytest.raises(WholeResumeAllocationUnboundError) as excinfo:
        resolve_section_proof_pool(
            section=section_id,
            repo_root=RGE_ROOT,
            product_visible=False,
            **_PROFILES["caio"],
        )

    receipt = excinfo.value.receipt
    assert receipt["unsatisfied_constraints"] == ["whole_resume_allocation_bound"]
    assert receipt["section_id"] == section_id
    assert receipt["stage"] == "PRE_DRAFTING"
    assert receipt["provider_call_attempted"] is False
    assert ALLOCATION_PLAN_ENV in receipt["unset_bindings"]
    assert "run the full résumé" in str(excinfo.value)


@pytest.mark.parametrize("profile", tuple(_PROFILES))
@pytest.mark.parametrize("section_id", ("insurtech_bullets", "slalom_bullets"))
def test_bound_lane_writer_count_matches_the_slots_the_pool_fills(
    monkeypatch: pytest.MonkeyPatch,
    frozen_allocations: dict[str, dict[str, Any]],
    profile: str,
    section_id: str,
) -> None:
    allocation = frozen_allocations[profile]
    _bind(monkeypatch, allocation["refs"])
    pool = resolve_section_proof_pool(
        section=section_id, repo_root=RGE_ROOT, product_visible=False, **_PROFILES[profile]
    )
    plan = dict(pool.selected_fact_plan or {})
    cfg = _ROLE_LANES[section_id]
    slots = resolve_role_episode_required_bullet_ids(cfg, selected_fact_plan=plan)
    expected = resolve_role_episode_expected_bullet_count(cfg, selected_fact_plan=plan)

    planned = _plan_slots(allocation["bundle"], section_id)
    assert list(slots) == planned
    assert expected == len(planned)
    assert pool.proof_pool_metadata.get("resume_graph_allocation_scope") == "WHOLE_RESUME"
    if (profile, section_id) in _EXPECTED_SLOTS:
        assert len(planned) == _EXPECTED_SLOTS[(profile, section_id)]


# --------------------------------------------------------------- slot readers follow the plan


@pytest.mark.parametrize("profile", tuple(_PROFILES))
def test_rewrite_note_slots_follow_the_allocation(
    frozen_allocations: dict[str, dict[str, Any]], profile: str
) -> None:
    """The rewrite note names the allocated slots, not the static per-employer tuple."""
    bundle = frozen_allocations[profile]["bundle"]
    sliced = _slice(bundle, "insurtech_bullets")
    slots = resolve_role_episode_required_bullet_ids(
        _ROLE_LANES["insurtech_bullets"],
        facts=[row for row in sliced.get("facts") or [] if isinstance(row, dict)],
        selected_fact_plan=sliced,
    )
    assert list(slots) == _plan_slots(bundle, "insurtech_bullets")
    assert len(slots) == _EXPECTED_SLOTS[(profile, "insurtech_bullets")]
    if profile == "insurance":
        assert len(slots) != len(REQUIRED_BULLET_IDS["insurtech_bullets"])


@pytest.mark.parametrize("profile", tuple(_PROFILES))
def test_narrative_companion_loader_reads_the_allocated_bullet_slots(
    monkeypatch: pytest.MonkeyPatch, frozen_allocations: dict[str, dict[str, Any]], profile: str
) -> None:
    """The InsurTech narrative loads its companion bullets from the slots the plan allocated."""
    allocation = frozen_allocations[profile]
    _bind(monkeypatch, allocation["refs"])
    slots = resolve_frozen_allocation_bullet_ids("insurtech_bullets")
    assert list(slots) == _plan_slots(allocation["bundle"], "insurtech_bullets")
    assert len(slots) == _EXPECTED_SLOTS[(profile, "insurtech_bullets")]


def test_companion_loader_without_an_allocation_keeps_the_static_tuple(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv(ALLOCATION_PLAN_ENV, raising=False)
    assert resolve_frozen_allocation_bullet_ids("insurtech_bullets") == tuple(
        REQUIRED_BULLET_IDS["insurtech_bullets"]
    )


@pytest.mark.parametrize("profile", tuple(_PROFILES))
def test_unify_reselection_slots_follow_the_allocation(
    frozen_allocations: dict[str, dict[str, Any]], profile: str
) -> None:
    """Reselection and the rewrite fill the slots generation filled (5 here), not the static six."""
    from apps_rg.runtime.validators.unify_bullets_x2 import UNIFY_BULLET_IDS

    bundle = frozen_allocations[profile]["bundle"]
    slots = active_unify_bullet_slot_ids({"selected_fact_plan": _slice(bundle, "unify_bullets")})
    planned = _plan_slots(bundle, "unify_bullets")
    assert list(slots) == planned
    assert len(slots) < len(UNIFY_BULLET_IDS)


def test_slot_readers_route_through_the_allocated_slot_helpers() -> None:
    """The three readers that used the static tuples now call the allocated-slot helpers."""
    import inspect

    from apps_rg.runtime.sections import unify_bullets_lane
    from apps_rg.runtime.sections.role_episode import lane_generation, lane_ingress

    generation_src = inspect.getsource(lane_generation)
    assert "REQUIRED_BULLET_IDS" not in generation_src
    assert "resolve_role_episode_required_bullet_ids" in generation_src
    ingress_src = inspect.getsource(lane_ingress)
    assert "REQUIRED_BULLET_IDS" not in ingress_src
    assert "resolve_frozen_allocation_bullet_ids" in ingress_src
    execution_src = inspect.getsource(unify_bullets_lane.run_unify_bullets_execution)
    assert "required_bullet_ids=UNIFY_BULLET_IDS" not in execution_src
    assert "tuple(UNIFY_BULLET_IDS)" not in execution_src
    assert "active_unify_bullet_slot_ids(runtime_payload)" in execution_src
