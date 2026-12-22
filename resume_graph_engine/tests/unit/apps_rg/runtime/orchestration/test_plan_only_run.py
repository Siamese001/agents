"""A plan-only run stops right after the pre-drafting plan check, before any drafting or judge call.

``resume_engine run --plan-only`` runs the live pipeline through the whole-resume allocation and the
pre-drafting plan check, then stops (``apps_rg.runtime.plan_only``). These tests drive the real Phase 1
code with a real allocation, inside the model-call tripwire, and prove the stop: no lane dispatch,
no career thesis alignment, no drafting transport call, no model call. They also pin the exit status
of every outcome and the CLI wiring.

Real allocations from the production builder; no model, network or child process.
"""

from __future__ import annotations

import argparse
import copy
import json
import os
import subprocess
from pathlib import Path
from typing import Any
from unittest import mock

import pytest

from apps_rg.runtime.c0.resume_graph_allocation import (
    build_whole_resume_graph_allocation,
    finalize_resume_graph_allocation_plan,
)
from apps_rg.runtime.cli_exit_codes import (
    EXIT_PLAN_ONLY_MODEL_CALL_BLOCKED,
    EXIT_PLAN_ONLY_PLAN_BUILD_FAILED,
    EXIT_PLAN_ONLY_PLAN_CHECK_FAILED,
    EXIT_PLAN_ONLY_SETUP_FAILED,
)
from apps_rg.runtime.orchestration.pre_drafting_plan_check import (
    PRE_DRAFTING_PLAN_CHECK_FILENAME,
    PreDraftingPlanCheckError,
)
from apps_rg.runtime.plan_only import cli as plan_only_cli
from apps_rg.runtime.plan_only.mode import (
    PLAN_ONLY_ENV,
    PLAN_ONLY_RUNS_SUBPATH,
    PLAN_ONLY_STOP_FILENAME,
    PlanOnlyStop,
    STATUS_PLAN_BUILD_FAIL,
    STATUS_PLAN_CHECK_FAIL,
    STATUS_PLAN_CHECK_PASS,
    STATUS_SETUP_FAIL,
    stop_on_planning_error,
)
from apps_rg.runtime.plan_only.model_call_tripwire import (
    KIND_LOCAL_CONNECTION,
    KIND_MODEL_CALL,
    KIND_MODEL_CLI_PROBE,
    KIND_NETWORK,
    KIND_SUBPROCESS,
    POLICY_BLOCK_ALL,
    ModelCallBlocked,
    ModelCallTripwire,
    classify_address,
    classify_command,
    classify_host,
    describe_argv,
    research_phase,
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


def _thin_generic_skills_category(bundle: dict[str, Any]) -> dict[str, Any]:
    """A frozen plan whose generic Skills category keeps 1 graph term (floor 3): the check fails it."""
    from apps_rg.runtime.model_free_preflight.plan_replay import planned_competencies
    from apps_rg.runtime.validators.competencies_quality_x2 import generic_category_label_requires_graph_terms

    out = copy.deepcopy(bundle)
    plan = out["allocation_plan"]
    competencies = [row for row in plan["assignments"] if row["section_id"] == "competencies"]
    generic = next(
        cat
        for cat in planned_competencies(competencies)
        if generic_category_label_requires_graph_terms(str(cat.get("category_label") or ""))
        and len(cat.get("terms") or []) >= 2
    )
    in_category = [
        row["claim_unit_id"] for row in competencies if row.get("competency_bundle_id") == generic["competency_bundle_id"]
    ]
    dropped = set(in_category[1:])
    plan["assignments"] = [row for row in plan["assignments"] if row["claim_unit_id"] not in dropped]
    sealed = finalize_resume_graph_allocation_plan(plan)
    out["allocation_plan"] = sealed
    for contract in out["section_final_evidence_contracts"].values():
        contract["allocation_plan_digest"] = sealed["allocation_plan_digest"]
    return out


# --------------------------------------------------------------- Phase 1 stop (real code path)
@pytest.fixture
def phase1_repo(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    from apps_rg.l2_recipe import section_generation_service as sgs
    from apps_rg.runtime.runtime_proof_layout import MODULAR_R4_SECTIONS_ROOT_ENV
    from tests.helpers.standalone_repo_view import materialize_standalone_repo_view

    monkeypatch.setenv(MODULAR_R4_SECTIONS_ROOT_ENV, str(tmp_path / "unused_sections_root"))
    monkeypatch.setenv("APPS_RG_GRAPH_SKILL_EMBEDDINGS_REQUIRED", "0")
    monkeypatch.setattr(sgs, "prewarm_lane_runtime", lambda *_a, **_k: {})
    # The standalone view carries no skills graph projection and its builder (prewarm) is stubbed,
    # so the pre-drafting projection check is stubbed with it: the projection reads as current.
    from apps_rg.runtime.model_free_preflight import graph_projection

    monkeypatch.setattr(graph_projection, "graph_projection_fault", lambda *_a, **_k: None)
    return materialize_standalone_repo_view(tmp_path)


def _guard_drafting_and_career_thesis(monkeypatch: pytest.MonkeyPatch, events: list[str]) -> None:
    """Every step after the check, and the drafting transport itself, records that it ran."""
    from apps_rg.runtime.reasoning import CareerThesisAlignmentAgent
    from infrastructure.sdks_mcps import host_cli_drafting_transport

    def _career_thesis(*_a: Any, **_k: Any) -> Any:
        events.append("career_thesis")
        raise AssertionError("career thesis alignment ran in a plan-only run")

    def _draft(*_a: Any, **_k: Any) -> Any:
        events.append("claude_draft")
        raise AssertionError("the drafting transport was called in a plan-only run")

    monkeypatch.setattr(CareerThesisAlignmentAgent, "execute_career_thesis_alignment", _career_thesis)
    monkeypatch.setattr(host_cli_drafting_transport, "run_claude", _draft, raising=False)


def _run_phase1(repo: Path, events: list[str]) -> Path:
    from apps_rg.l2_recipe import section_generation_service as sgs
    from apps_rg.l2_recipe.modular_lane_adapter import ModularLaneTargeting
    from apps_rg.l2_recipe.modular_resume_generation import ModularResumeInputPackage, ModularResumeProfile

    art = repo / "plan_only_run"
    art.mkdir(parents=True, exist_ok=True)
    sgs.SectionGenerationService.execute_phase1_lanes(
        repo=repo,
        art=art,
        modular_root=art / "modular_r4",
        run_id="pytest_plan_only",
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
    return art


def test_plan_only_stops_right_after_a_passing_check_with_zero_model_calls(
    phase1_repo: Path, monkeypatch: pytest.MonkeyPatch, healthy_bundle: dict[str, Any]
) -> None:
    from apps_rg.l2_recipe import section_generation_service as sgs

    events: list[str] = []
    monkeypatch.setattr(
        sgs, "build_whole_resume_graph_allocation", lambda **_kw: events.append("allocate") or copy.deepcopy(healthy_bundle)
    )
    _guard_drafting_and_career_thesis(monkeypatch, events)
    monkeypatch.setenv(PLAN_ONLY_ENV, "1")

    with ModelCallTripwire(policy=POLICY_BLOCK_ALL) as tripwire:
        with pytest.raises(PlanOnlyStop) as excinfo:
            _run_phase1(phase1_repo, events)

    outcome = excinfo.value.outcome
    assert events == ["allocate"], "nothing after the check ran: no career thesis, no lane, no draft"
    assert outcome["status"] == STATUS_PLAN_CHECK_PASS
    assert outcome["plan_check_verdict"] == "PASS"
    assert outcome["allocation_plan_digest"] == healthy_bundle["allocation_plan"]["allocation_plan_digest"]
    alloc_dir = phase1_repo / "plan_only_run" / "modular_r4" / "resume_graph_allocation"
    assert json.loads((alloc_dir / PRE_DRAFTING_PLAN_CHECK_FILENAME).read_text(encoding="utf-8"))["verdict"] == "PASS"
    assert (alloc_dir / "resume_graph_allocation_plan.json").is_file(), "the plan itself is written"
    stop = json.loads((phase1_repo / "plan_only_run" / PLAN_ONLY_STOP_FILENAME).read_text(encoding="utf-8"))
    assert stop["status"] == STATUS_PLAN_CHECK_PASS
    ledger = tripwire.ledger()
    assert ledger["model_calls_total"] == 0
    assert ledger["blocked_total"] == 0
    assert not [row for row in ledger["attempts"] if row["kind"] in {KIND_MODEL_CALL, KIND_NETWORK}]


def test_plan_only_failing_check_stops_with_its_gates_and_no_lane(
    phase1_repo: Path, monkeypatch: pytest.MonkeyPatch, healthy_bundle: dict[str, Any]
) -> None:
    from apps_rg.l2_recipe import section_generation_service as sgs

    broken = _thin_generic_skills_category(healthy_bundle)
    events: list[str] = []
    monkeypatch.setattr(sgs, "build_whole_resume_graph_allocation", lambda **_kw: events.append("allocate") or broken)
    _guard_drafting_and_career_thesis(monkeypatch, events)
    monkeypatch.setenv(PLAN_ONLY_ENV, "1")

    with pytest.raises(PreDraftingPlanCheckError) as raised:
        _run_phase1(phase1_repo, events)
    with pytest.raises(PlanOnlyStop) as excinfo:
        stop_on_planning_error(art=phase1_repo / "plan_only_run", run_id="pytest_plan_only", error=raised.value)

    assert events == ["allocate"]
    outcome = excinfo.value.outcome
    assert outcome["status"] == STATUS_PLAN_CHECK_FAIL
    assert _GENERIC_GATE in outcome["failing_gate_ids"]
    assert outcome["failures"] and _GENERIC_GATE in outcome["failures"][0]["gate_ids"]
    assert outcome["plan_check_receipt_path"].endswith(PRE_DRAFTING_PLAN_CHECK_FILENAME)


def test_outside_plan_only_the_stop_hooks_do_nothing(
    phase1_repo: Path, monkeypatch: pytest.MonkeyPatch, healthy_bundle: dict[str, Any]
) -> None:
    from apps_rg.l2_recipe import section_generation_service as sgs
    from apps_rg.runtime.c0.allocation.contracts_and_validation import ResumeGraphAllocationError

    monkeypatch.delenv(PLAN_ONLY_ENV, raising=False)
    events: list[str] = []
    monkeypatch.setattr(sgs, "build_whole_resume_graph_allocation", lambda **_kw: copy.deepcopy(healthy_bundle))
    from apps_rg.runtime.reasoning import CareerThesisAlignmentAgent

    class _Stop(Exception):
        pass

    def _career_thesis(*_a: Any, **_k: Any) -> Any:
        events.append("career_thesis")
        raise _Stop

    monkeypatch.setattr(CareerThesisAlignmentAgent, "execute_career_thesis_alignment", _career_thesis)
    with pytest.raises(_Stop):
        _run_phase1(phase1_repo, events)
    assert events == ["career_thesis"], "a live run goes on past a passing check"
    assert stop_on_planning_error(art=phase1_repo, run_id="x", error=ResumeGraphAllocationError("x", receipt={})) is None


def test_planning_errors_map_to_build_and_setup_failures(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from apps_rg.prerequisites.research_brief_usability import ResearchBriefUnusableError
    from apps_rg.runtime.c0.allocation.contracts_and_validation import ResumeGraphAllocationError

    monkeypatch.setenv(PLAN_ONLY_ENV, "1")
    with pytest.raises(PlanOnlyStop) as build:
        stop_on_planning_error(
            art=tmp_path,
            run_id="r",
            error=ResumeGraphAllocationError("no feasible plan", receipt={"unsatisfied_constraints": ["ibm_slot_floor"]}),
        )
    assert build.value.outcome["status"] == STATUS_PLAN_BUILD_FAIL
    assert build.value.outcome["failing_gate_ids"] == ["ibm_slot_floor"]
    with pytest.raises(PlanOnlyStop) as setup:
        stop_on_planning_error(art=tmp_path, run_id="r", error=ResearchBriefUnusableError("thin", receipt={}))
    assert setup.value.outcome["status"] == STATUS_SETUP_FAIL
    assert stop_on_planning_error(art=tmp_path, run_id="r", error=ValueError("other")) is None


def test_coordinator_turns_a_planning_error_into_the_plan_only_stop(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from apps_rg.l2_recipe import workflow_coordinator as wc
    from apps_rg.l2_recipe.modular_resume_generation import ModularResumeInputPackage, ModularResumeProfile

    receipt = {"verdict": "FAIL", "failing_gate_ids": [_GENERIC_GATE], "failures": [], "allocation_plan_digest": "d"}

    def _raise(**_kw: Any) -> Any:
        raise PreDraftingPlanCheckError(receipt, receipt_path=tmp_path / "art" / PRE_DRAFTING_PLAN_CHECK_FILENAME)

    monkeypatch.setattr(wc.SectionGenerationService, "execute_phase1_lanes", staticmethod(_raise))
    monkeypatch.setenv(PLAN_ONLY_ENV, "1")
    profile = ModularResumeProfile(
        phase1_invoke_real_lanes=True,
        parallel_phase1_lanes=False,
        run_phase0_synthetic_assembly=False,
        validate_rg_output_fixture=False,
    )
    with pytest.raises(PlanOnlyStop) as excinfo:
        wc.ResumeWorkflowCoordinator().run(
            input_package=ModularResumeInputPackage(repo_root=tmp_path),
            artifact_dir=tmp_path / "art",
            run_id="coord",
            profile=profile,
        )
    assert excinfo.value.outcome["status"] == STATUS_PLAN_CHECK_FAIL
    assert excinfo.value.outcome["failing_gate_ids"] == [_GENERIC_GATE]


# --------------------------------------------------------------- tripwire
def test_tripwire_classifies_commands_hosts_and_addresses() -> None:
    assert classify_command(["/Applications/Gemini.app/Contents/Helpers/agy", "-p", "x", "--model", "m"]) == KIND_MODEL_CALL
    assert classify_command(["/usr/local/bin/claude", "-p", "--model", "m"]) == KIND_MODEL_CALL
    assert classify_command(["agy", "models"]) == KIND_MODEL_CLI_PROBE
    assert classify_command(["claude", "--version"]) == KIND_MODEL_CLI_PROBE
    assert classify_command(["git", "rev-parse", "HEAD"]) == KIND_SUBPROCESS
    assert classify_host("api.anthropic.com") == KIND_MODEL_CALL
    assert classify_host("en.wikipedia.org") == KIND_NETWORK
    assert classify_host("localhost") == KIND_LOCAL_CONNECTION
    assert classify_address(("127.0.0.1", 11434)) == KIND_MODEL_CALL
    assert classify_address(("127.0.0.1", 6379)) == KIND_LOCAL_CONNECTION
    assert classify_address("/tmp/socket") == KIND_LOCAL_CONNECTION
    described = describe_argv(["agy", "-p", "secret prompt text", "--model", "m"])
    assert "secret" not in described and "<prompt omitted>" in described


def test_tripwire_allows_research_calls_and_blocks_every_other_model_call() -> None:
    probe = ["/nonexistent/bin/claude", "-p", "--model", "m"]
    with ModelCallTripwire() as tripwire:
        with pytest.raises(ModelCallBlocked):
            subprocess.run(probe, capture_output=True, timeout=5, check=False)
        with research_phase():
            with pytest.raises(FileNotFoundError):  # allowed through: the binary itself is missing
                subprocess.run(["/nonexistent/bin/agy", "-p", "x"], capture_output=True, timeout=5, check=False)
        with pytest.raises(ModelCallBlocked):
            import socket

            socket.getaddrinfo("example.org", 443)
    ledger = tripwire.ledger()
    assert ledger["model_calls_by_phase"] == {"research": 1, "apps_rg": 1}
    assert ledger["blocked_total"] == 2
    assert [row["phase"] for row in ledger["attempts"] if row["blocked"]] == ["apps_rg", "apps_rg"]


def test_tripwire_block_all_blocks_research_model_calls_too() -> None:
    with ModelCallTripwire(policy=POLICY_BLOCK_ALL) as tripwire:
        with research_phase():
            with pytest.raises(ModelCallBlocked):
                subprocess.run(["/nonexistent/bin/agy", "-p", "x"], capture_output=True, timeout=5, check=False)
    assert tripwire.ledger()["model_calls_by_phase"]["research"] == 1
    assert tripwire.ledger()["blocked_total"] == 1


# --------------------------------------------------------------- CLI outcome and exit status
def _args(**overrides: Any) -> argparse.Namespace:
    base = {
        "target_company": "ExampleCo",
        "target_role": "Chief AI Officer",
        "jd": "",
        "briefing": "",
        "artifact_dir": "",
        "json": True,
        "no_cache": False,
        "forbid_model_calls": False,
        "timeout": None,
    }
    base.update(overrides)
    return argparse.Namespace(**base)


@pytest.fixture
def plan_only_repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    from apps_rg.runtime import runtime_proof_layout

    monkeypatch.setattr(runtime_proof_layout, "find_repo_root", lambda *_a, **_k: tmp_path)
    monkeypatch.setattr(
        plan_only_cli, "_brief_state", lambda run_dir: {"status": "REUSED", "reused": True, "key": "k" * 64}
    )
    return tmp_path


def _run_with_dispatch(monkeypatch: pytest.MonkeyPatch, dispatch: Any, **overrides: Any) -> tuple[int, dict[str, Any]]:
    import apps_rg.__main__ as apps_main

    monkeypatch.setattr(apps_main, "_dispatch_product_from_cli", dispatch)
    args = _args(**overrides)
    code = plan_only_cli.run_plan_only(args)
    receipt = json.loads((Path(args.artifact_dir) / plan_only_cli.PLAN_ONLY_RECEIPT_FILENAME).read_text(encoding="utf-8"))
    return code, receipt


def test_run_plan_only_pass_receipt_and_exit_zero(plan_only_repo: Path, monkeypatch: pytest.MonkeyPatch, capsys: Any) -> None:
    seen: dict[str, Any] = {}

    def _dispatch(args: argparse.Namespace) -> dict[str, Any]:
        seen["env"] = os.environ.get(PLAN_ONLY_ENV)
        seen["no_cache"] = args.no_cache
        seen["artifact_dir"] = args.artifact_dir
        Path(args.artifact_dir).mkdir(parents=True)  # the live run creates its run directory
        raise PlanOnlyStop(
            {"status": STATUS_PLAN_CHECK_PASS, "allocation_plan_digest": "abc", "plan_check_verdict": "PASS"}
        )

    code, receipt = _run_with_dispatch(monkeypatch, _dispatch)
    assert code == 0
    assert seen["env"] == "1" and seen["no_cache"] is True
    assert Path(seen["artifact_dir"]).is_relative_to(plan_only_repo / PLAN_ONLY_RUNS_SUBPATH)
    assert os.environ.get(PLAN_ONLY_ENV) is None, "the plan-only flag does not leak past the run"
    assert receipt["status"] == STATUS_PLAN_CHECK_PASS and receipt["exit_code"] == 0
    assert receipt["plan"]["allocation_plan_digest"] == "abc"
    assert receipt["research_brief"]["reused"] is True
    assert receipt["model_calls"]["before_check_outside_research"] == 0
    assert json.loads(capsys.readouterr().out)["status"] == STATUS_PLAN_CHECK_PASS


@pytest.mark.parametrize(
    ("outcome", "expected"),
    [
        ({"status": STATUS_PLAN_CHECK_FAIL, "failing_gate_ids": [_GENERIC_GATE]}, EXIT_PLAN_ONLY_PLAN_CHECK_FAILED),
        ({"status": STATUS_PLAN_BUILD_FAIL, "error": "no plan"}, EXIT_PLAN_ONLY_PLAN_BUILD_FAILED),
        ({"status": STATUS_SETUP_FAIL, "setup_stage": "research_brief_usability"}, EXIT_PLAN_ONLY_SETUP_FAILED),
    ],
)
def test_run_plan_only_exit_status_per_stop(
    plan_only_repo: Path, monkeypatch: pytest.MonkeyPatch, outcome: dict[str, Any], expected: int
) -> None:
    def _dispatch(_args: argparse.Namespace) -> dict[str, Any]:
        raise PlanOnlyStop(outcome)

    code, receipt = _run_with_dispatch(monkeypatch, _dispatch)
    assert code == expected == receipt["exit_code"]


def test_run_that_never_reaches_planning_is_a_setup_failure(plan_only_repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def _dispatch(_args: argparse.Namespace) -> dict[str, Any]:
        return {"exit_status": "error", "fault": "APPS_RESEARCH_BLOCKED", "execution_status": "failed"}

    code, receipt = _run_with_dispatch(monkeypatch, _dispatch)
    assert code == EXIT_PLAN_ONLY_SETUP_FAILED
    assert receipt["setup"]["fault"] == "APPS_RESEARCH_BLOCKED"
    assert receipt["plan"]["allocation_plan_digest"] == ""


def test_a_drafting_call_before_the_check_is_blocked_and_fails_the_run(
    plan_only_repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    attempted: list[str] = []

    def _dispatch(_args: argparse.Namespace) -> dict[str, Any]:
        try:
            subprocess.run(["/nonexistent/bin/claude", "-p", "--model", "m"], input="draft", timeout=5, check=False)
        except FileNotFoundError:
            attempted.append("reached the exec: not blocked")
        raise PlanOnlyStop({"status": STATUS_PLAN_CHECK_PASS, "plan_check_verdict": "PASS"})

    code, receipt = _run_with_dispatch(monkeypatch, _dispatch)
    assert attempted == []
    assert code == EXIT_PLAN_ONLY_MODEL_CALL_BLOCKED
    blocked = [row for row in receipt["model_call_ledger"]["attempts"] if row["blocked"]]
    assert len(blocked) == 1 and blocked[0]["phase"] == "apps_rg" and "claude -p" in blocked[0]["target"]


def test_explicit_run_dir_must_be_under_the_plan_only_root(plan_only_repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import apps_rg.__main__ as apps_main

    monkeypatch.setattr(apps_main, "_dispatch_product_from_cli", lambda _a: pytest.fail("must not run"))
    code = plan_only_cli.run_plan_only(_args(artifact_dir=str(plan_only_repo / "artifacts" / "apps_rg" / "runtime_proofs" / "x")))
    assert code == EXIT_PLAN_ONLY_SETUP_FAILED


def test_product_artifact_dir_accepts_the_plan_only_root_only_in_plan_only_mode(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from apps_rg.runtime.runtime_proof_layout import allocate_product_full_resume_artifact_dir

    candidate = tmp_path / PLAN_ONLY_RUNS_SUBPATH / "full_resume_abc"
    monkeypatch.delenv(PLAN_ONLY_ENV, raising=False)
    with pytest.raises(ValueError):
        allocate_product_full_resume_artifact_dir(tmp_path, str(candidate))
    monkeypatch.setenv(PLAN_ONLY_ENV, "1")
    assert allocate_product_full_resume_artifact_dir(tmp_path, str(candidate)) == candidate.resolve()


def test_resume_engine_cli_routes_plan_only_without_the_provider_preflight(
    plan_only_repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import apps_rg.__main__ as apps_main
    from resume_engine import cli

    monkeypatch.setattr(apps_main, "_run_preflight", lambda *_a, **_k: pytest.fail("provider preflight ran"))
    monkeypatch.setattr(
        apps_main,
        "_dispatch_product_from_cli",
        lambda _a: (_ for _ in ()).throw(PlanOnlyStop({"status": STATUS_PLAN_CHECK_FAIL, "failing_gate_ids": ["g"]})),
    )
    with mock.patch.dict(os.environ, {}, clear=False):
        code = cli.main(["run", "--plan-only", "--target-company", "ExampleCo", "--json"])
    assert code == EXIT_PLAN_ONLY_PLAN_CHECK_FAILED
    with pytest.raises(SystemExit):
        cli.main(["run", "--forbid-model-calls"])
