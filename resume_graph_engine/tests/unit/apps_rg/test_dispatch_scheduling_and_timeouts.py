"""Phase-1 / patch_run scheduling: longest-critical-path-first dispatch and per-lane timeouts.

Regression for the FairSquare CIAO run (2026-12-06): executive_summary was dispatched 10th of 11
with a 600s lane timeout shorter than its own carbon-high regen loop, so every Phase-1 run timed
it out and forced an X3 recovery round, and recovery ran only 2 lanes at a time.
"""
from __future__ import annotations

import threading
import time
from pathlib import Path
from typing import Any

import pytest


@pytest.fixture
def _no_timeout_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for key in (
        "APPS_RG_SECTION_LANE_TIMEOUT_SECONDS",
        "APPS_RG_PATCH_LANE_TIMEOUT_SECONDS",
        "APPS_RG_WHOLE_RUN_DEADLINE_MONOTONIC",
        "APPS_RG_PATCH_MAX_PARALLEL",
        "APPS_RG_PHASE1_MAX_PARALLEL",
    ):
        monkeypatch.delenv(key, raising=False)


def test_phase1_dispatch_order_puts_slowest_lanes_first_and_keeps_rest_stable() -> None:
    from apps_rg.runtime.internal.generated_lane_contract import GENERATED_LANES
    from apps_rg.runtime.orchestration.managed_section_lane_dispatcher import phase1_dispatch_order

    ordered = phase1_dispatch_order(GENERATED_LANES)
    assert ordered[:3] == ("executive_summary", "headline", "competencies")
    rest = [lane for lane in GENERATED_LANES if lane not in ordered[:3]]
    assert list(ordered[3:]) == rest
    assert sorted(ordered) == sorted(GENERATED_LANES)


def test_section_lane_timeout_per_lane_override_and_precedence(
    _no_timeout_env: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    from apps_rg.runtime.providers.wallclock_http_guard import resolve_section_lane_timeout_s

    assert resolve_section_lane_timeout_s(lane="executive_summary") == 1260.0
    assert resolve_section_lane_timeout_s(lane="headline") == 600.0
    assert resolve_section_lane_timeout_s() == 600.0
    # explicit override beats everything; env beats the per-lane SSOT entry
    assert resolve_section_lane_timeout_s(42.0, lane="executive_summary") == 42.0
    monkeypatch.setenv("APPS_RG_SECTION_LANE_TIMEOUT_SECONDS", "300")
    assert resolve_section_lane_timeout_s(lane="executive_summary") == 300.0


def test_section_lane_timeout_still_clamped_by_whole_run_budget(
    _no_timeout_env: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    from apps_rg.runtime.providers.wallclock_http_guard import resolve_section_lane_timeout_s

    monkeypatch.setenv("APPS_RG_WHOLE_RUN_DEADLINE_MONOTONIC", f"{time.monotonic() + 100.0:.6f}")
    assert resolve_section_lane_timeout_s(lane="executive_summary") <= 100.0


def test_patch_lane_timeout_per_lane_override(_no_timeout_env: None) -> None:
    from apps_rg.runtime.orchestration.patch_run import resolve_patch_lane_timeout_s

    assert resolve_patch_lane_timeout_s(lane="executive_summary") == 1260.0
    assert resolve_patch_lane_timeout_s(lane="headline") == 900.0
    assert resolve_patch_lane_timeout_s(120.0, lane="executive_summary") == 120.0


def test_phase1_cap_reads_ssot(_no_timeout_env: None) -> None:
    from apps_rg.runtime.orchestration.managed_section_lane_dispatcher import (
        resolve_ide_cli_phase1_max_parallel,
    )

    assert resolve_ide_cli_phase1_max_parallel() == 3


def _ctx(tmp_path: Path) -> Any:
    from apps_rg.runtime.orchestration.section_lane_executor import LaneExecutionContext

    return LaneExecutionContext(
        sections_root=str(tmp_path / "lanes"),
        target_company="Acme",
        target_role="CIO",
        job_description_ref="",
        job_description_text="Lead enterprise AI.",
        manual_brief="",
        lane_provider=lambda _lane: "external_claude",
        lane_x1d_judges="slot1_judge,openai_chatgpt",
        lane_mock_judges=False,
    )


def test_dispatcher_submits_priority_lanes_first_under_worker_cap(
    _no_timeout_env: None, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from apps_rg.runtime.orchestration.managed_section_lane_dispatcher import (
        dispatch_phase1_lanes_managed,
    )

    monkeypatch.setenv("APPS_RG_MODULAR_R4_SECTIONS_ROOT", "")
    monkeypatch.setenv("APPS_RG_PHASE1_MAX_PARALLEL", "1")
    started: list[str] = []
    lock = threading.Lock()

    def _dispatch(**kwargs: Any) -> dict[str, Any]:
        with lock:
            started.append(str(kwargs.get("section") or kwargs.get("lane") or ""))
        return {"exit_status": "success"}

    lanes = ("competencies", "slalom_bullets", "unify_bullets", "executive_summary", "headline")
    outcomes = dispatch_phase1_lanes_managed(
        lanes, _ctx(tmp_path), dispatch_fn=_dispatch, parallel=True, max_parallel=1
    )
    assert set(outcomes) == set(lanes)
    assert started[:3] == ["executive_summary", "headline", "competencies"]


def test_dispatcher_applies_per_lane_deadline(
    _no_timeout_env: None, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from apps_rg.runtime.orchestration import managed_section_lane_dispatcher as mod

    monkeypatch.setenv("APPS_RG_MODULAR_R4_SECTIONS_ROOT", "")
    monkeypatch.setenv("APPS_RG_PHASE1_MAX_PARALLEL", "2")
    monkeypatch.setattr(
        mod,
        "resolve_section_lane_timeout_s",
        lambda override=None, *, lane=None: 2.0 if lane == "executive_summary" else 0.2,
    )

    def _dispatch(**_kwargs: Any) -> dict[str, Any]:
        time.sleep(0.6)
        return {"exit_status": "success"}

    outcomes = mod.dispatch_phase1_lanes_managed(
        ("executive_summary", "competencies"),
        _ctx(tmp_path),
        dispatch_fn=_dispatch,
        parallel=True,
        max_parallel=2,
    )
    assert not str(outcomes["executive_summary"].exec_status).startswith("pre_run_blocked:")
    assert "LANE_TIMEOUT" in str(outcomes["competencies"].exec_status)


def test_next_patch_round_index() -> None:
    from apps_rg.runtime.orchestration.patch_run import next_patch_round_index

    assert next_patch_round_index(None) == 1
    assert next_patch_round_index({}) == 1
    assert next_patch_round_index({"decisive_status": "FAIL"}) == 2  # legacy receipt = round 1
    assert next_patch_round_index({"patch_round_index": 3}) == 4


def test_patch_run_max_rounds_resolution() -> None:
    from apps_rg.runtime.orchestration.patch_run import resolve_patch_run_max_rounds

    assert resolve_patch_run_max_rounds() == 3
    assert resolve_patch_run_max_rounds(0) == 0
    assert resolve_patch_run_max_rounds(5) == 5


def test_patch_round_refusal_reason_strict_count() -> None:
    from apps_rg.runtime.orchestration.patch_run import patch_round_refusal_reason

    assert patch_round_refusal_reason(None, 3) is None  # auto-recovery / first round
    assert patch_round_refusal_reason({"patch_round_index": 1}, 3) is None  # round 2
    assert patch_round_refusal_reason({"patch_round_index": 2}, 3) is None  # round 3
    reason = patch_round_refusal_reason({"patch_round_index": 3}, 3)
    assert reason and "round 4" in reason and "patch_run_max_rounds=3" in reason
    assert patch_round_refusal_reason({"decisive_status": "FAIL"}, 1)  # legacy receipt = round 1
    assert patch_round_refusal_reason({"patch_round_index": 50}, 0) is None  # 0 = unlimited


def test_remaining_lane_budget_follows_bound_cancel_event() -> None:
    from apps_rg.runtime.providers.wallclock_http_guard import (
        bind_lane_deadline,
        lane_cancellation_scope,
        remaining_lane_budget_s,
    )

    assert remaining_lane_budget_s() is None
    ev = bind_lane_deadline(threading.Event(), time.monotonic() + 100.0)
    with lane_cancellation_scope(ev):
        remaining = remaining_lane_budget_s()
        assert remaining is not None and 95.0 < remaining <= 100.0
    assert remaining_lane_budget_s() is None


def test_lane_budget_allows_regen(monkeypatch: pytest.MonkeyPatch) -> None:
    from apps_rg.runtime.providers import wallclock_http_guard as guard
    from apps_rg.runtime.providers.wallclock_http_guard import lane_budget_allows_regen as regen_budget_allows_attempt

    monkeypatch.setattr(guard, "remaining_lane_budget_s", lambda: None)
    assert regen_budget_allows_attempt([500.0], [])  # unbounded lane
    monkeypatch.setattr(guard, "remaining_lane_budget_s", lambda: 373.0)
    assert not regen_budget_allows_attempt([366.0, 521.0], [])  # FairSquare live run numbers
    monkeypatch.setattr(guard, "remaining_lane_budget_s", lambda: 894.0)
    assert regen_budget_allows_attempt([366.0], [])
    assert not regen_budget_allows_attempt([366.0], [600.0])  # measured judge time raises reserve


def _run_loop_with_failing_x2(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, *, budget_ok: bool) -> tuple[Any, list[int]]:
    from apps_rg.runtime.sections.executive_summary_v2 import blind_judge_and_loop as loop
    from apps_rg.runtime.sections.executive_summary_v2.prompt_and_generate import GenerationTurnOutput

    calls: list[int] = []

    def _turn(**kwargs: Any) -> Any:
        calls.append(int(kwargs["attempt"]))
        return GenerationTurnOutput(
            attempt=int(kwargs["attempt"]), messages=[], compiled_prompt="p", prompt_hash="h",
            model_name="claude-sonnet-5-5", temperature=0.4, runtime_generation_status="REAL_LLM",
            raw_output="draft", parsed_output={}, resume_display_text="draft", claim_ledger=[],
            parse_error="", provider_request_data={}, provider_result_data={},
        )

    monkeypatch.setattr(loop, "evaluate_executive_summary_v2_x2", lambda **_k: [{"gate_id": "g", "pass": False}])
    monkeypatch.setattr(loop, "format_x2_failure_feedback", lambda _gates, **_k: "fix g")
    from apps_rg.runtime.providers.wallclock_http_guard import LaneRegenBudget

    def _allows(self: LaneRegenBudget) -> bool:
        self.exhausted = self.exhausted or not budget_ok
        return budget_ok

    monkeypatch.setattr(LaneRegenBudget, "allows", _allows)
    outcome = loop.run_bounded_v2_generation_and_judge_loop(
        provider_name="external_claude", judge_mode="live", temperature=0.4, input_payload_hash="x", run_id="r",
        artifact_dir=tmp_path, target_company="Acme", target_title="CIO", jd_text="jd", briefing_text="b",
        selected_fact_plan={}, allowed_fact_ids=set(), allowed_fact_ids_ordered=[], compact_verified_facts=[],
        verified_numbers=frozenset(), verified_corpus_lower="", proof_pool_metadata={}, generate_turn_fn=_turn,
        evaluate_judges_fn=lambda **_k: pytest.fail("judges must not run on X2 fail-fast"),
    )
    return outcome, calls


def test_exec_summary_loop_stops_regen_when_lane_budget_exhausted(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    outcome, calls = _run_loop_with_failing_x2(monkeypatch, tmp_path, budget_ok=False)
    assert calls == [1]
    assert outcome.attempts_used == 1 and outcome.winning_attempt == 1
    assert outcome.final_turn.resume_display_text == "draft"  # draft kept, not lost to LANE_TIMEOUT
    assert outcome.attempt_history[-1]["regen_budget_exhausted"] is True


def test_exec_summary_loop_uses_all_attempts_when_budget_allows(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    outcome, calls = _run_loop_with_failing_x2(monkeypatch, tmp_path, budget_ok=True)
    assert calls == [1, 2, 3]
    assert "regen_budget_exhausted" not in outcome.attempt_history[-1]


def test_lane_regen_budget_times_calls_and_latches_exhaustion(monkeypatch: pytest.MonkeyPatch) -> None:
    from apps_rg.runtime.providers import wallclock_http_guard as guard

    budget = guard.LaneRegenBudget()
    assert budget.turn(lambda **kw: kw["x"], x=7) == 7 and len(budget.turn_seconds) == 1
    with pytest.raises(ValueError):
        budget.judge(lambda: (_ for _ in ()).throw(ValueError("boom")))
    assert len(budget.judge_seconds) == 1  # timed even when the call raises
    monkeypatch.setattr(guard, "remaining_lane_budget_s", lambda: 0.0)
    assert not budget.allows() and budget.exhausted
    history: list[dict[str, Any]] = [{"attempt": 1}]
    budget.annotate(history)
    assert history[-1]["regen_budget_exhausted"] is True
