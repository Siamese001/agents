"""A saved L1 plan stamped by a retired planner pin is not replayable; every other binding defect fails.

The plans here are built and sealed by the real L1 v3 planner and bound by the real section prompt
adapter, so the refusal each test sees is the one a saved run meets in the model-free preflight.
"""

from __future__ import annotations

import copy
import json
from pathlib import Path
from typing import Any, Mapping

import pytest

from apps_rg.prompt_assembly.contracts import EvidenceSource, PromptAssemblyError, PromptAssemblyInput
from apps_rg.runtime.bindings import l1_cognitive_planner_v3 as planner
from apps_rg.runtime.bindings.l1_cognitive_consumption import (
    build_l1_cognitive_consumer_advisory_from_cognitive_plan,
    cognitive_consumer_advisory_digest,
)
from apps_rg.runtime.bindings.section_prompt_adapter import compile_section_prompt
from apps_rg.runtime.bindings.u0_profile_manifest import l1_planning_profile_digest, l1_planning_profile_ref
from apps_rg.runtime.dispatch.unify_ibm_pa_common import load_w7_shell_slot_bodies
from apps_rg.runtime.model_free_preflight import prompt_replay
from apps_rg.runtime.model_free_preflight import runner as runner_mod
from apps_rg.runtime.model_free_preflight.contracts import FAIL, NOT_REPLAYED, TRACK_DRAFTS, RowSink
from apps_rg.runtime.model_free_preflight.transport_guard import model_free_guard

SECTION = "ibm_bullets"
RETIRED_STAMP = {"provider": "external_claude", "model": "gemini-4-neon-high"}


def _sealed_plan() -> dict[str, Any]:
    payload = {
        "target_company": "Acme Corp",
        "target_role": "VP Engineering",
        "target_level": "EXECUTIVE",
        "job_description_text": "Requirements\n- Must have 10+ years of AI platform leadership.",
        "source_resume_text": "Built governed AI infrastructure.",
        "generation_mode": "strategic_tailor",
        "task_spec": {"generation_mode": "strategic_tailor"},
        "query_spec": {"jd_hash": "a" * 64, "resume_hash": "b" * 64},
        "support_expectation": {},
        "output_expectation": {},
        "user_constraints": {},
        "output_preferences": {},
    }
    return dict(
        planner.build_l1_cognitive_plan_v3(
            app_payload=payload,
            request_id="retired-pin-request",
            run_id="retired-pin-run",
            trace_id="retired-pin-trace",
            replay_key="retired-pin-replay",
            planning_profile_ref=l1_planning_profile_ref(),
            planning_profile_digest=l1_planning_profile_digest(allow_missing=False),
        )
    )


def _restamped(plan: Mapping[str, Any], stamp: Mapping[str, Any] | None) -> dict[str, Any]:
    """``plan`` with its ledger's model provenance replaced (``None`` removes it), resealed."""
    ledger = copy.deepcopy(dict(plan["goal_decomposition_ledger"]))
    if stamp is None:
        ledger.pop("model_provenance", None)
    else:
        ledger["model_provenance"] = {**ledger["model_provenance"], **stamp}
    ledger.pop("ledger_digest", None)
    ledger["ledger_digest"] = planner._sha256(ledger)
    out = copy.deepcopy(dict(plan))
    out["goal_decomposition_ledger"] = ledger
    out["plan_digest"] = planner.cognitive_plan_digest(out)
    return out


def _assembly_input() -> PromptAssemblyInput:
    slots = load_w7_shell_slot_bodies()
    return PromptAssemblyInput(
        template_id="strategic_tailor_v1",
        request_id="retired-pin-request",
        run_id="retired-pin-run",
        trace_root="retired-pin-trace",
        s0_system_preamble=slots["S0"],
        d0_fences=slots["D0"],
        e0_examples=slots["E0"],
        y0_style_preferences=slots["Y0"],
        i0_instructions="Use only C0 candidate facts for claims.",
        c0_candidate_facts=EvidenceSource(
            source_type="candidate_facts",
            source_tag="candidate_facts",
            content="Candidate has platform leadership evidence.",
        ),
        c0_jd_requirements=EvidenceSource(
            source_type="jd_requirements",
            source_tag="jd_requirements",
            content="Targeting only; not claim proof.",
            confidence=0.0,
        ),
        u0_user_task="Create one grounded employment bullet.",
        r0_response_schema='{"type":"object"}',
    )


def _prompt_compile_row(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    plan: Mapping[str, Any],
    advisory: Mapping[str, Any],
) -> Any:
    """The lane's prompt_compile row after the runner's reclassification, for a saved lane bound to ``plan``."""
    lane_dir = tmp_path / "full_resume_000000000000" / "lanes" / SECTION
    lane_dir.mkdir(parents=True)
    (lane_dir / prompt_replay.RUNTIME_PAYLOAD_FILE).write_text(json.dumps({"run_id": "retired-pin-run"}), encoding="utf-8")
    scratch = tmp_path / "scratch"

    def _compile(_lane: Any) -> str:
        compiled = compile_section_prompt(
            _assembly_input(),
            section_id=SECTION,
            l1_cognitive_advisory=advisory,
            l1_cognitive_plan=plan,
        )
        return json.dumps(compiled.artifact.messages)

    monkeypatch.setattr(prompt_replay, "_compiler_for", lambda _sid: _compile)
    sink = RowSink("retired-pin-run")
    with model_free_guard():
        sink.run(TRACK_DRAFTS, "prompt_compile", SECTION, lambda: prompt_replay.replay_lane_prompt(SECTION, lane_dir, scratch))
    runner_mod._reclassify_unavailable(sink, (prompt_replay.PromptReplayUnavailable,))
    (row,) = [r for r in sink.rows if r.stage == "prompt_compile"]
    return row


def test_the_planner_names_the_stamped_and_expected_pin_on_a_mismatch() -> None:
    plan = _sealed_plan()
    expected = plan["goal_decomposition_ledger"]["model_provenance"]
    with pytest.raises(planner.L1PlannerPinMismatchError) as caught:
        planner.validate_l1_cognitive_plan_v3(_restamped(plan, RETIRED_STAMP))
    assert isinstance(caught.value, planner.L1CognitivePlanError)
    assert caught.value.stamped_model == RETIRED_STAMP["model"]
    assert caught.value.stamped_provider == RETIRED_STAMP["provider"]
    assert caught.value.expected_model == expected["model"]
    assert caught.value.expected_provider == expected["provider"]


def test_a_plan_stamped_by_a_retired_planner_pin_is_not_replayed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    plan = _sealed_plan()
    advisory = build_l1_cognitive_consumer_advisory_from_cognitive_plan(plan)
    row = _prompt_compile_row(tmp_path, monkeypatch, plan=_restamped(plan, RETIRED_STAMP), advisory=advisory)
    assert row.status == NOT_REPLAYED
    assert any(reason.startswith("PromptReplayUnavailable: ") for reason in row.reasons)
    assert any("saved plan stamped by a retired planner pin: gemini-4-neon-high" in reason for reason in row.reasons)


def test_an_approved_pin_plan_with_a_real_binding_defect_still_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    plan = _sealed_plan()
    tampered = copy.deepcopy(build_l1_cognitive_consumer_advisory_from_cognitive_plan(plan))
    tampered["mapped_requirement_count"] = 99
    tampered["advisory_digest"] = cognitive_consumer_advisory_digest(tampered)
    row = _prompt_compile_row(tmp_path, monkeypatch, plan=plan, advisory=tampered)
    assert row.status == FAIL
    assert row.gate_ids == ("stage_raised:PromptAssemblyError",)
    assert any("L1_COGNITIVE_BINDING_INVALID" in reason for reason in row.reasons)


def test_a_saved_plan_with_no_pin_stamp_still_fails(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    plan = _sealed_plan()
    advisory = build_l1_cognitive_consumer_advisory_from_cognitive_plan(plan)
    row = _prompt_compile_row(tmp_path, monkeypatch, plan=_restamped(plan, None), advisory=advisory)
    assert row.status == FAIL
    assert row.gate_ids == ("stage_raised:PromptAssemblyError",)


def test_a_stamp_from_a_live_vendor_family_that_is_not_todays_pin_still_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    plan = _sealed_plan()
    advisory = build_l1_cognitive_consumer_advisory_from_cognitive_plan(plan)
    rogue = {"provider": "external_openai", "model": "gpt-9-rogue"}
    row = _prompt_compile_row(tmp_path, monkeypatch, plan=_restamped(plan, rogue), advisory=advisory)
    assert row.status == FAIL
    assert row.gate_ids == ("stage_raised:PromptAssemblyError",)


def test_only_the_binding_code_with_a_retired_pin_cause_qualifies() -> None:
    mismatch = planner.L1PlannerPinMismatchError(
        "goal decomposition ledger model provenance is unapproved",
        stamped_provider=RETIRED_STAMP["provider"],
        stamped_model=RETIRED_STAMP["model"],
        expected_provider="external_openai",
        expected_model="approved-planner-model",
    )

    def _raised(code: str) -> PromptAssemblyError:
        try:
            try:
                raise mismatch
            except planner.L1PlannerPinMismatchError as cause:
                raise PromptAssemblyError(code=code, message="bound to a stale plan") from cause
        except PromptAssemblyError as exc:
            return exc

    assert prompt_replay.retired_planner_pin(_raised("L1_COGNITIVE_BINDING_INVALID")) == "gemini-4-neon-high"
    assert prompt_replay.retired_planner_pin(_raised("L1_COGNITIVE_BINDING_INCOMPLETE")) == ""
    assert prompt_replay.retired_planner_pin(PromptAssemblyError(code="L1_COGNITIVE_BINDING_INVALID", message="x")) == ""
    assert prompt_replay.retired_planner_pin(mismatch) == ""
