"""The live pre-drafting plan check stops a run whose frozen plan breaks a plan-side X2 gate.

Run 45 (``c8fc36874cb9``) froze a Skills layout whose generic "technology strategy & innovation"
category held 1 graph term against a floor of 3, drafted every lane for 17 minutes, then stopped
on the competencies X2 gate. The check runs the model-free preflight's plan-level checks right
after Phase 1 freezes the allocation, at PRE_RUN and before any model call, and stops the run in
seconds with a receipt naming the failing gate. A healthy plan passes and the run goes on.

Real allocations from the production builder, no model or network call.
"""

from __future__ import annotations

import copy
import json
from pathlib import Path
from typing import Any

import pytest

from apps_rg.runtime.c0.resume_graph_allocation import (
    build_whole_resume_graph_allocation,
    finalize_resume_graph_allocation_plan,
)
from apps_rg.runtime.orchestration.pre_drafting_plan_check import (
    PRE_DRAFTING_PLAN_CHECK_FILENAME,
    PreDraftingPlanCheckError,
    enforce_pre_drafting_plan_check,
    run_pre_drafting_plan_check,
)
from apps_rg.runtime.validators.competencies_quality_x2 import (
    generic_category_label_requires_graph_terms,
)
from tests.helpers.research_brief import USABLE_RESEARCH_BRIEF as _RESEARCH_BRIEF

RGE_ROOT = Path(__file__).resolve().parents[5]
_GENERIC_GATE = "x2_competencies_generic_category_blocked_without_graph"
_TARGETING = {
    "target_role": "Chief AI Officer",
    "jd_text": "Chief AI Officer. Lead enterprise AI strategy, agentic platforms, cloud modernization and engineering teams in regulated insurance.",
}


@pytest.fixture(scope="module")
def healthy_bundle() -> dict[str, Any]:
    return build_whole_resume_graph_allocation(
        repo_root=RGE_ROOT, briefing_text=_TARGETING["jd_text"], **_TARGETING
    )


def _thin_generic_skills_category(bundle: dict[str, Any]) -> tuple[dict[str, Any], str]:
    """The run 45 class: a generic Skills category left with 1 graph term (floor 3).

    Drops all but one of the category's allocated terms and reseals the plan and the contract
    digests, as a plan frozen that way would carry them.
    """
    from apps_rg.runtime.model_free_preflight.plan_replay import planned_competencies

    out = copy.deepcopy(bundle)
    plan = out["allocation_plan"]
    competencies = [row for row in plan["assignments"] if row["section_id"] == "competencies"]
    generic = next(
        cat
        for cat in planned_competencies(competencies)
        if generic_category_label_requires_graph_terms(str(cat.get("category_label") or ""))
        and len(cat.get("terms") or []) >= 2
    )
    bundle_id = generic["competency_bundle_id"]
    in_category = [row["claim_unit_id"] for row in competencies if row.get("competency_bundle_id") == bundle_id]
    dropped = set(in_category[1:])
    plan["assignments"] = [row for row in plan["assignments"] if row["claim_unit_id"] not in dropped]
    sealed = finalize_resume_graph_allocation_plan(plan)
    out["allocation_plan"] = sealed
    for contract in out["section_final_evidence_contracts"].values():
        contract["allocation_plan_digest"] = sealed["allocation_plan_digest"]
    return out, str(generic["category_label"])


def test_healthy_plan_passes_before_any_model_call(healthy_bundle: dict[str, Any]) -> None:
    receipt = run_pre_drafting_plan_check(healthy_bundle, run_id="healthy")
    assert receipt["verdict"] == "PASS"
    assert receipt["failing_gate_ids"] == []
    assert receipt["stage"] == "PRE_RUN"
    assert receipt["provider_call_attempted"] is False
    assert receipt["allocation_plan_digest"] == healthy_bundle["allocation_plan"]["allocation_plan_digest"]
    stages = {row["stage"] for row in receipt["rows"]}
    assert {"allocation_coverage", "plan_x2_competencies_layout"} <= stages
    assert receipt["elapsed_seconds"] < 30


def test_run45_class_skills_layout_fails_naming_the_gate(healthy_bundle: dict[str, Any]) -> None:
    broken, category = _thin_generic_skills_category(healthy_bundle)
    receipt = run_pre_drafting_plan_check(broken, run_id="run45_class")
    assert receipt["verdict"] == "FAIL"
    assert _GENERIC_GATE in receipt["failing_gate_ids"]
    layout = next(row for row in receipt["failures"] if _GENERIC_GATE in row["gate_ids"])
    assert layout["section"] == "competencies"
    assert category.lower() in " ".join(layout["reasons"]).lower()


def test_enforce_writes_the_receipt_and_stops_the_run(
    healthy_bundle: dict[str, Any], tmp_path: Path
) -> None:
    broken, _category = _thin_generic_skills_category(healthy_bundle)
    with pytest.raises(PreDraftingPlanCheckError) as excinfo:
        enforce_pre_drafting_plan_check(broken, output_dir=tmp_path, run_id="run45_class")
    receipt_path = tmp_path / PRE_DRAFTING_PLAN_CHECK_FILENAME
    written = json.loads(receipt_path.read_text(encoding="utf-8"))
    assert written["verdict"] == "FAIL"
    assert _GENERIC_GATE in str(excinfo.value)
    assert str(receipt_path) in str(excinfo.value)
    assert excinfo.value.receipt["unsatisfied_constraints"] == ["pre_drafting_plan_x2"]
    assert _GENERIC_GATE in excinfo.value.receipt["failing_gate_ids"]

    passed = enforce_pre_drafting_plan_check(healthy_bundle, output_dir=tmp_path / "ok", run_id="ok")
    assert passed["verdict"] == "PASS"
    assert (tmp_path / "ok" / PRE_DRAFTING_PLAN_CHECK_FILENAME).is_file()


def test_incomplete_bundle_fails_closed(healthy_bundle: dict[str, Any]) -> None:
    partial = {key: value for key, value in healthy_bundle.items() if key != "section_plans"}
    receipt = run_pre_drafting_plan_check(partial)
    assert receipt["verdict"] == "FAIL"
    assert receipt["failing_gate_ids"] == ["allocation_bundle_incomplete"]


# --------------------------------------------------------------- full-run wiring (Phase 1)




class _StopAfterCheck(Exception):
    """Ends Phase 1 at the first step after the check; the lanes after it are out of scope."""


def _run_phase1(repo: Path, events: list[str]) -> Path:
    from apps_rg.l2_recipe import section_generation_service as sgs
    from apps_rg.l2_recipe.modular_lane_adapter import ModularLaneTargeting
    from apps_rg.l2_recipe.modular_resume_generation import (
        ModularResumeInputPackage,
        ModularResumeProfile,
    )

    art = repo / "pre_drafting_run"
    art.mkdir(parents=True, exist_ok=True)
    modular_root = art / "modular_r4"
    sgs.SectionGenerationService.execute_phase1_lanes(
        repo=repo,
        art=art,
        modular_root=modular_root,
        run_id="pytest_pre_drafting",
        input_package=ModularResumeInputPackage(repo_root=repo, briefing_text=_RESEARCH_BRIEF),
        profile=ModularResumeProfile(
            phase1_invoke_real_lanes=True,
            parallel_phase1_lanes=False,
            run_phase0_synthetic_assembly=False,
            validate_rg_output_fixture=False,
        ),
        lane_targeting=ModularLaneTargeting(),
        dispatch_fn=lambda **_kw: events.append("dispatch") or {"exit_status": "error"},
    )
    return modular_root


@pytest.fixture
def phase1_repo(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    from apps_rg.l2_recipe import section_generation_service as sgs
    from apps_rg.runtime.runtime_proof_layout import MODULAR_R4_SECTIONS_ROOT_ENV
    from tests.helpers.standalone_repo_view import materialize_standalone_repo_view

    # Phase 1 binds the sections root before the allocation and restores it after dispatch;
    # these runs stop at the check, so monkeypatch owns the restore.
    monkeypatch.setenv(MODULAR_R4_SECTIONS_ROOT_ENV, str(tmp_path / "unused_sections_root"))
    monkeypatch.setenv("APPS_RG_GRAPH_SKILL_EMBEDDINGS_REQUIRED", "0")
    monkeypatch.setattr(sgs, "prewarm_lane_runtime", lambda *_a, **_k: {})
    # The standalone view carries no skills graph projection and its builder (prewarm) is stubbed,
    # so the pre-drafting projection check is stubbed with it: the projection reads as current.
    from apps_rg.runtime.model_free_preflight import graph_projection

    monkeypatch.setattr(graph_projection, "graph_projection_fault", lambda *_a, **_k: None)
    return materialize_standalone_repo_view(tmp_path)


def _stop_at_career_thesis(monkeypatch: pytest.MonkeyPatch, events: list[str]) -> None:
    from apps_rg.runtime.reasoning import CareerThesisAlignmentAgent

    def _career_thesis(*_a: Any, **_k: Any) -> Any:
        events.append("career_thesis")
        raise _StopAfterCheck

    monkeypatch.setattr(CareerThesisAlignmentAgent, "execute_career_thesis_alignment", _career_thesis)


def test_full_run_stops_at_the_check_before_any_lane_or_model_call(
    phase1_repo: Path, monkeypatch: pytest.MonkeyPatch, healthy_bundle: dict[str, Any]
) -> None:
    from apps_rg.l2_recipe import section_generation_service as sgs

    broken, _category = _thin_generic_skills_category(healthy_bundle)
    events: list[str] = []
    monkeypatch.setattr(
        sgs, "build_whole_resume_graph_allocation", lambda **_kw: events.append("allocate") or broken
    )
    _stop_at_career_thesis(monkeypatch, events)

    with pytest.raises(PreDraftingPlanCheckError) as excinfo:
        _run_phase1(phase1_repo, events)

    assert events == ["allocate"]
    receipt_path = (
        phase1_repo / "pre_drafting_run" / "modular_r4" / "resume_graph_allocation" / PRE_DRAFTING_PLAN_CHECK_FILENAME
    )
    receipt = json.loads(receipt_path.read_text(encoding="utf-8"))
    assert receipt["verdict"] == "FAIL"
    assert receipt["run_id"] == "pytest_pre_drafting"
    assert _GENERIC_GATE in receipt["failing_gate_ids"]
    assert _GENERIC_GATE in str(excinfo.value)


def test_full_run_with_a_healthy_plan_passes_the_check_and_goes_on(
    phase1_repo: Path, monkeypatch: pytest.MonkeyPatch, healthy_bundle: dict[str, Any]
) -> None:
    from apps_rg.l2_recipe import section_generation_service as sgs

    events: list[str] = []
    monkeypatch.setattr(
        sgs,
        "build_whole_resume_graph_allocation",
        lambda **_kw: events.append("allocate") or copy.deepcopy(healthy_bundle),
    )
    _stop_at_career_thesis(monkeypatch, events)

    with pytest.raises(_StopAfterCheck):
        _run_phase1(phase1_repo, events)

    assert events == ["allocate", "career_thesis"]
    receipt_path = (
        phase1_repo / "pre_drafting_run" / "modular_r4" / "resume_graph_allocation" / PRE_DRAFTING_PLAN_CHECK_FILENAME
    )
    assert json.loads(receipt_path.read_text(encoding="utf-8"))["verdict"] == "PASS"


def test_full_run_without_a_current_projection_stops_before_any_lane(
    phase1_repo: Path, monkeypatch: pytest.MonkeyPatch, healthy_bundle: dict[str, Any]
) -> None:
    """W5 re-attack ADV5-1: a missing projection stops the run here, with the preflight's gate id."""
    from apps_rg.l2_recipe import section_generation_service as sgs
    from apps_rg.runtime.model_free_preflight import graph_projection
    from apps_rg.runtime.model_free_preflight.graph_projection import GRAPH_PROJECTION_MISSING_GATE_ID

    events: list[str] = []
    monkeypatch.setattr(
        sgs,
        "build_whole_resume_graph_allocation",
        lambda **_kw: events.append("allocate") or copy.deepcopy(healthy_bundle),
    )
    monkeypatch.setattr(
        graph_projection,
        "graph_projection_fault",
        lambda repo_root, *_a, **_k: (
            GRAPH_PROJECTION_MISSING_GATE_ID,
            Path(repo_root) / "augmented_skills_graph.sqlite",
            "no projection file",
        ),
    )
    _stop_at_career_thesis(monkeypatch, events)

    with pytest.raises(PreDraftingPlanCheckError, match=GRAPH_PROJECTION_MISSING_GATE_ID):
        _run_phase1(phase1_repo, events)

    assert events == ["allocate"]
    receipt_path = (
        phase1_repo / "pre_drafting_run" / "modular_r4" / "resume_graph_allocation" / PRE_DRAFTING_PLAN_CHECK_FILENAME
    )
    receipt = json.loads(receipt_path.read_text(encoding="utf-8"))
    assert receipt["verdict"] == "FAIL"
    assert receipt["failing_gate_ids"] == [GRAPH_PROJECTION_MISSING_GATE_ID]
