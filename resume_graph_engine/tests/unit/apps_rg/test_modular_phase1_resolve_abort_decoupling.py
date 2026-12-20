"""W2 — Phase-1 resolve attempts every lane even when dispatch reported error / prior abort."""

from __future__ import annotations

import json
import os
import uuid
from pathlib import Path
from unittest.mock import patch

import pytest

from apps_rg.l2_recipe.modular_lane_adapter import ModularLaneTargeting
from apps_rg.l2_recipe.modular_resume_generation import (
    ModularResumeInputPackage,
    ModularResumeProfile,
    run_modular_resume_generation,
)
from apps_rg.l2_recipe.section_generation_service import SectionGenerationService
from apps_rg.runtime.internal.generated_lane_rollup import GENERATED_LANES
from apps_rg.runtime.runtime_proof_layout import MODULAR_R4_SECTIONS_ROOT_ENV
from tests.helpers.standalone_repo_view import materialize_standalone_repo_view
from tests.helpers.research_brief import USABLE_RESEARCH_BRIEF as _RESEARCH_BRIEF




def _write_lane_product_bundle(
    repo: Path,
    sections_root: Path,
    lane: str,
) -> None:
    repo_resolved = repo.resolve()
    run_dir = (sections_root / lane).resolve()
    run_dir.mkdir(parents=True, exist_ok=True)
    run_rel = run_dir.relative_to(repo_resolved).as_posix()
    l2 = {
        "section_id": lane,
        "runtime_generation_status": "REAL_LLM",
        "product_quality_status": "PASS",
    }
    (run_dir / "l2_output.json").write_text(json.dumps(l2), encoding="utf-8")
    (run_dir / "provider_request.json").write_text(
        json.dumps({"provider_requested": "external_claude", "provider_attempted": True}),
        encoding="utf-8",
    )
    (run_dir / "x3_disposition.json").write_text(
        json.dumps({"x3_code": "X3_ALLOW", "pass": True}),
        encoding="utf-8",
    )
    ptr = sections_root / lane / "latest_successful_real_run.json"
    ptr.parent.mkdir(parents=True, exist_ok=True)
    ptr.write_text(json.dumps({"run_dir": run_rel.replace("\\", "/")}), encoding="utf-8")


@pytest.fixture(autouse=True)
def _standalone_view_projection_reads_current(monkeypatch: pytest.MonkeyPatch) -> None:
    """The standalone view carries no skills graph projection and prewarm (its builder) is skipped
    under pytest; these tests are about lane dispatch, so the pre-drafting projection check reads
    the projection as current."""
    from apps_rg.runtime.model_free_preflight import graph_projection

    monkeypatch.setattr(graph_projection, "graph_projection_fault", lambda *_a, **_k: None)


def test_phase1_resolves_executive_summary_despite_dispatch_exit_error(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """RC-2: on-disk exec_summary pointer must materialize even if dispatch dict says error."""
    monkeypatch.setenv("APPS_RG_TEST_HARNESS", "1")
    monkeypatch.setenv("APPS_RG_PARALLEL_PHASE1_LANES", "0")
    repo = materialize_standalone_repo_view(tmp_path)
    art = repo / f"phase1_resolve_{uuid.uuid4().hex[:10]}"
    art.mkdir(parents=True, exist_ok=True)

    def _stub_lane_dispatch(**kwargs: object) -> dict[str, object]:
        lane = str(kwargs.get("section") or "")
        sections_root = Path(os.environ[MODULAR_R4_SECTIONS_ROOT_ENV])
        if lane == "executive_summary":
            _write_lane_product_bundle(repo, sections_root, lane)
        return {
            "exit_status": "error",
            "outcome_authorized": False,
            "x3_disposition": "",
            "fault": "",
        }

    with (
        patch("apps_rg.runtime.bindings.l2_envelope_adapter.run_apps_rg_l2_envelope") as env_call,
        patch(
            "apps_rg.l2_recipe.modular_resume_generation.run_canonical_apps_rg_from_cli_primitives",
            side_effect=_stub_lane_dispatch,
        ),
    ):
        res = run_modular_resume_generation(
            ModularResumeInputPackage(repo_root=repo, briefing_text=_RESEARCH_BRIEF),
            art,
            "pytest_resolve_abort",
            ModularResumeProfile(
                phase1_invoke_real_lanes=True,
                parallel_phase1_lanes=False,
                run_phase0_synthetic_assembly=False,
                validate_rg_output_fixture=False,
            ),
        )
    env_call.assert_not_called()
    calls_path = art / res.section_provider_calls_ref
    raw = json.loads(calls_path.read_text(encoding="utf-8"))
    records = {r["section_lane"]: r for r in raw["records"]}
    assert records["executive_summary"]["generation_status"] != "MISSING_LANE_RUN"
    assert records["executive_summary"].get("provider_call_attempted") is True
    assert records["headline"]["generation_status"] == "MISSING_LANE_RUN"
    assert int(res.extras.get("lanes_executed") or 0) == 1


def test_phase1_materialize_runs_all_lanes_when_first_missing_pointer(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """First-lane missing pointer must not skip a later lane's (executive_summary) resolve.

    Order-agnostic: asserts the *first* lane in GENERATED_LANES gets PHASE1_NO_RUN_DIR while a
    later lane that wrote its bundle still materializes — the invariant the dependency-ordered
    serial loop must preserve regardless of which lane is first.
    """
    monkeypatch.setenv("APPS_RG_TEST_HARNESS", "1")
    monkeypatch.setenv("APPS_RG_PARALLEL_PHASE1_LANES", "0")
    repo = materialize_standalone_repo_view(tmp_path)
    art = repo / f"phase1_resolve_{uuid.uuid4().hex[:10]}"
    art.mkdir(parents=True, exist_ok=True)

    def _stub_lane_dispatch(**kwargs: object) -> dict[str, object]:
        lane = str(kwargs.get("section") or "")
        sections_root = Path(os.environ[MODULAR_R4_SECTIONS_ROOT_ENV])
        if lane == "executive_summary":
            _write_lane_product_bundle(repo, sections_root, lane)
        return {"exit_status": "success", "fault": ""}

    with patch(
        "apps_rg.l2_recipe.modular_resume_generation.run_canonical_apps_rg_from_cli_primitives",
        side_effect=_stub_lane_dispatch,
    ):
        res = run_modular_resume_generation(
            ModularResumeInputPackage(repo_root=repo, briefing_text=_RESEARCH_BRIEF),
            art,
            "pytest_order",
            ModularResumeProfile(
                phase1_invoke_real_lanes=True,
                parallel_phase1_lanes=False,
                run_phase0_synthetic_assembly=False,
                validate_rg_output_fixture=False,
            ),
        )
    first_lane = GENERATED_LANES[0]
    assert first_lane != "executive_summary"  # exec_summary is the lane that writes its bundle
    raw = json.loads((art / res.section_provider_calls_ref).read_text(encoding="utf-8"))
    records = {r["section_lane"]: r for r in raw["records"]}
    # The lane that wrote its bundle materializes despite the first lane having no run dir.
    assert records["executive_summary"].get("provider_call_attempted") is True
    # The first lane in the order (no bundle written) surfaces PHASE1_NO_RUN_DIR — proving the
    # serial loop does not abort at the first missing lane.
    assert records[first_lane]["decisive_reason_code"] == "PHASE1_NO_RUN_DIR"


def test_serial_phase1_isolates_hard_fault_to_dag_dependents(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """In serial Phase-1 mode, a hard fault in ibm_bullets blocks ibm_narrative but lets independent lanes run."""
    monkeypatch.setenv("APPS_RG_TEST_HARNESS", "1")
    monkeypatch.setenv("APPS_RG_PARALLEL_PHASE1_LANES", "0")
    repo = materialize_standalone_repo_view(tmp_path)
    art = repo / f"phase1_serial_dep_{uuid.uuid4().hex[:10]}"
    art.mkdir(parents=True, exist_ok=True)
    dispatched: list[str] = []

    def _stub_lane_dispatch(**kwargs: object) -> dict[str, object]:
        lane = str(kwargs.get("section") or "")
        dispatched.append(lane)
        sections_root = Path(os.environ[MODULAR_R4_SECTIONS_ROOT_ENV])
        if lane == "ibm_bullets":
            return {
                "exit_status": "error",
                "outcome_authorized": False,
                "x3_disposition": "X3_BLOCK",
                "fault": "provider_timeout",
            }
        _write_lane_product_bundle(repo, sections_root, lane)
        return {"exit_status": "success", "outcome_authorized": True, "x3_disposition": "X3_ALLOW", "fault": ""}

    with (
        patch("apps_rg.runtime.bindings.l2_envelope_adapter.run_apps_rg_l2_envelope"),
        patch(
            "apps_rg.l2_recipe.modular_resume_generation.run_canonical_apps_rg_from_cli_primitives",
            side_effect=_stub_lane_dispatch,
        ),
        patch(
            "apps_rg.runtime.validators.companion_bullet_finalization.companion_accepted_in_modular_sections_root",
            side_effect=lambda _r, _sr, *, upstream_section_id, **k: upstream_section_id != "ibm_bullets",
        ),
    ):
        res = run_modular_resume_generation(
            ModularResumeInputPackage(repo_root=repo, briefing_text=_RESEARCH_BRIEF),
            art,
            "pytest_serial_dep",
            ModularResumeProfile(
                phase1_invoke_real_lanes=True,
                parallel_phase1_lanes=False,
                run_phase0_synthetic_assembly=False,
                validate_rg_output_fixture=False,
            ),
        )
    assert "ibm_bullets" in dispatched
    assert "ibm_narrative" not in dispatched
    for independent in ("unify_bullets", "unify_narrative", "executive_summary", "headline"):
        assert independent in dispatched
    raw = json.loads((art / res.section_provider_calls_ref).read_text(encoding="utf-8"))
    records = {r["section_lane"]: r for r in raw["records"]}
    assert records["ibm_narrative"].get("provider_call_attempted") is False
    pre_fail = json.loads(
        (art / "modular_r4" / "sections" / "ibm_narrative" / "integrated_lane_pre_run_failure.json").read_text(
            encoding="utf-8"
        )
    )
    assert pre_fail["blocker"] == "MISSING_NOT_ATTEMPTED"
    assert pre_fail["lane_exec_status"] == "pre_run_blocked:PHASE1_PRIOR_LANE_FAILED"
    assert pre_fail["dispatch_result"]["blocked_by"] == ["ibm_bullets"]


def test_serial_phase1_exit_error_without_fault_blocks_direct_dag_dependent(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """In serial Phase-1 mode, exit_status='error' without fault must still block DAG dependents."""
    monkeypatch.setenv("APPS_RG_TEST_HARNESS", "1")
    monkeypatch.setenv("APPS_RG_PARALLEL_PHASE1_LANES", "0")
    monkeypatch.setenv("APPS_RG_SECTION_CACHE_DISABLE", "1")
    repo = materialize_standalone_repo_view(tmp_path)
    art = repo / f"phase1_serial_x3_block_{uuid.uuid4().hex[:10]}"
    modular_root = art / "modular_r4"
    art.mkdir(parents=True, exist_ok=True)
    dispatched: list[str] = []

    def _stub_lane_dispatch(**kwargs: object) -> dict[str, object]:
        lane = str(kwargs.get("section") or "")
        dispatched.append(lane)
        sections_root = Path(os.environ[MODULAR_R4_SECTIONS_ROOT_ENV])
        if lane == "ibm_bullets":
            return {
                "exit_status": "error",
                "outcome_authorized": False,
                "x3_disposition": "X3_BLOCK",
                "fault": "",
            }
        _write_lane_product_bundle(repo, sections_root, lane)
        return {
            "exit_status": "success",
            "outcome_authorized": True,
            "x3_disposition": "X3_ALLOW",
            "fault": "",
        }

    with patch(
        "apps_rg.runtime.validators.companion_bullet_finalization.companion_accepted_in_modular_sections_root",
        return_value=True,
    ):
        _run_dirs, lane_exec_status, _records, *_rest = SectionGenerationService.execute_phase1_lanes(
            repo=repo,
            art=art,
            modular_root=modular_root,
            run_id="pytest_serial_x3_block",
            input_package=ModularResumeInputPackage(repo_root=repo, briefing_text=_RESEARCH_BRIEF),
            profile=ModularResumeProfile(
                phase1_invoke_real_lanes=True,
                parallel_phase1_lanes=False,
                run_phase0_synthetic_assembly=False,
                validate_rg_output_fixture=False,
            ),
            lane_targeting=ModularLaneTargeting(),
            dispatch_fn=_stub_lane_dispatch,
        )

    assert "ibm_bullets" in dispatched
    assert "ibm_narrative" not in dispatched
    assert lane_exec_status["ibm_bullets"] == "dispatch_error:lane_exit_error"
    assert lane_exec_status["ibm_narrative"] == "pre_run_blocked:PHASE1_PRIOR_LANE_FAILED"
    for independent in ("competencies", "unify_bullets", "unify_narrative", "executive_summary", "headline"):
        assert independent in dispatched
        assert lane_exec_status[independent] == "ok"


def test_serial_phase1_exit_error_without_fault_blocks_transitive_dag_chain(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Serial Phase-1 orders lanes topologically and propagates exit_status='error' transitively A -> B -> C."""
    monkeypatch.setenv("APPS_RG_TEST_HARNESS", "1")
    monkeypatch.setenv("APPS_RG_PARALLEL_PHASE1_LANES", "0")
    monkeypatch.setenv("APPS_RG_SECTION_CACHE_DISABLE", "1")
    repo = materialize_standalone_repo_view(tmp_path)
    art = repo / f"phase1_serial_transitive_{uuid.uuid4().hex[:10]}"
    modular_root = art / "modular_r4"
    art.mkdir(parents=True, exist_ok=True)
    dispatched: list[str] = []

    custom_deps = {lane: () for lane in GENERATED_LANES}
    # Inverted relative to GENERATED_LANES order (headline -> executive_summary -> competencies)
    custom_deps["executive_summary"] = ("headline",)
    custom_deps["competencies"] = ("executive_summary",)

    def _stub_lane_dispatch(**kwargs: object) -> dict[str, object]:
        lane = str(kwargs.get("section") or "")
        dispatched.append(lane)
        sections_root = Path(os.environ[MODULAR_R4_SECTIONS_ROOT_ENV])
        if lane == "headline":
            return {
                "exit_status": "error",
                "outcome_authorized": False,
                "x3_disposition": "X3_BLOCK",
                "fault": "",
            }
        _write_lane_product_bundle(repo, sections_root, lane)
        return {
            "exit_status": "success",
            "outcome_authorized": True,
            "x3_disposition": "X3_ALLOW",
            "fault": "",
        }

    with (
        patch(
            "apps_rg.l2_recipe.section_generation_service.section_dag_dependencies",
            return_value=custom_deps,
        ),
        patch(
            "apps_rg.runtime.validators.companion_bullet_finalization.companion_accepted_in_modular_sections_root",
            return_value=True,
        ),
    ):
        _run_dirs, lane_exec_status, _records, *_rest = SectionGenerationService.execute_phase1_lanes(
            repo=repo,
            art=art,
            modular_root=modular_root,
            run_id="pytest_serial_transitive",
            input_package=ModularResumeInputPackage(repo_root=repo, briefing_text=_RESEARCH_BRIEF),
            profile=ModularResumeProfile(
                phase1_invoke_real_lanes=True,
                parallel_phase1_lanes=False,
                run_phase0_synthetic_assembly=False,
                validate_rg_output_fixture=False,
            ),
            lane_targeting=ModularLaneTargeting(),
            dispatch_fn=_stub_lane_dispatch,
        )

    assert "headline" in dispatched
    assert "executive_summary" not in dispatched
    assert "competencies" not in dispatched
    assert lane_exec_status["headline"] == "dispatch_error:lane_exit_error"
    assert lane_exec_status["executive_summary"] == "pre_run_blocked:PHASE1_PRIOR_LANE_FAILED"
    assert lane_exec_status["competencies"] == "pre_run_blocked:PHASE1_PRIOR_LANE_FAILED"
    for independent in ("ibm_bullets", "ibm_narrative", "unify_bullets", "unify_narrative"):
        assert independent in dispatched
        assert lane_exec_status[independent] == "ok"
