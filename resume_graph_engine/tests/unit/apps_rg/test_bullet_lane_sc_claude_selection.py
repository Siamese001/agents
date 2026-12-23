"""Bullet-pool lanes: model self-consistency paths + Claude per-slot selection."""

from __future__ import annotations

import json
from unittest.mock import patch

import pytest

from apps_rg.runtime.judges.bullet_pool_claude_selector import (
    POOL_SELECTOR_SYSTEM_PROMPT,
    PoolSelectionResult,
    _call_anthropic_pool_selector,
    _parse_selections,
    merge_bullet_selections,
    run_claude_bullet_pool_selection,
)
from apps_rg.runtime.providers.provider_contract import ProviderResult
from apps_rg.runtime.reasoning.bullet_lane_self_consistency import (
    BULLET_POOL_LANES,
    SelfConsistencyPath,
    bullet_lane_sc_enabled,
    self_consistency_path_count,
    self_consistency_max_parallel,
    self_consistency_parallel_enabled,
    temperature_ladder,
)
# apps-test-model: APP CONTRACT
from apps_rg.runtime.reasoning.employment_bullet_pool import (
    EMPLOYMENT_BULLET_JUDGE_PROVIDERS,
    SC_PATH_COUNT_BY_LANE,
    adaptive_sc_enabled_for_lane,
    build_employment_targeting_context,
    employment_pool_x1d_judge_rows,
    evaluate_employment_selection_quality,
    is_employment_pool_generation,
    max_sc_path_count_for_lane,
    min_selection_score_for_lane,
)
from apps_rg.runtime.reasoning.bullet_lane_generation import generate_bullet_lane_with_sc_and_claude
from apps_rg.runtime.reasoning.section_reasoning_intensity import (
    ReasoningIntensityTier,
    section_reasoning_profile,
)
from apps_rg.runtime.validators.unify_bullets_x2 import UNIFY_BULLET_IDS
from apps_rg.runtime.validators.ibm_bullets_x2 import IBM_BULLET_IDS


def test_bullet_pool_lanes_use_distinct_profile_from_narrative() -> None:
    assert section_reasoning_profile("unify_bullets").tier is ReasoningIntensityTier.T2_QUALITY_SECTION
    assert section_reasoning_profile("unify_narrative").tier is ReasoningIntensityTier.T3_CRITICAL_SECTION
    # Variance-class redesign: bullet lanes use an adaptive Claude pool selector. They start
    # below narrative SC, but retain 4-path headroom when selector quality/coverage fails.
    assert section_reasoning_profile("unify_bullets").self_consistency_samples == 2.0
    assert max_sc_path_count_for_lane("unify_bullets") >= int(
        section_reasoning_profile("unify_narrative").self_consistency_samples
    )


def test_narrative_lanes_declare_single_path_sc() -> None:
    # Variance-class redesign: exec summary SC=5 stays dominant; narrative SC floored at 4.0
    # (was 1.0) so single-path narratives still get minimal self-consistency headroom.
    assert section_reasoning_profile("executive_summary").self_consistency_samples == 5.0
    assert section_reasoning_profile("unify_narrative").self_consistency_samples == 4.0


def test_temperature_ladder_respects_bounds() -> None:
    n_paths = SC_PATH_COUNT_BY_LANE["unify_bullets"]
    # Base temp sourced from the reasoning SSOT (section_reasoning_intensity), not a hardcoded 0.38.
    base_temp = section_reasoning_profile("unify_bullets").temperature
    ladder = temperature_ladder(base_temp, n_paths, bounds=(0.35, 0.55))
    # Variance-class alignment (2026-06): ladder length tracks the (reduced) SC path count.
    assert len(ladder) == n_paths
    assert all(0.35 <= t <= 0.55 for t in ladder)
    assert ladder[0] < ladder[-1]


def test_bullet_lane_sc_disable_env() -> None:
    with patch.dict("os.environ", {"APPS_RG_BULLET_SC_DISABLE": "1"}):
        assert bullet_lane_sc_enabled("unify_bullets") is False


def test_bullet_lane_sc_enabled_for_registered_role_bullet_lanes() -> None:
    assert {"unify_bullets", "ibm_bullets"} <= set(BULLET_POOL_LANES)
    for lane in ("unify_bullets", "ibm_bullets"):
        assert bullet_lane_sc_enabled(lane) is True


def test_merge_bullet_selections_enforces_min_score() -> None:
    paths = [
        SelfConsistencyPath(
            0,
            0.38,
            "REAL_LLM",
            "{}",
            {"bullets": [{"bullet_id": "bul_unify_001", "bullet_text": "low"}], "claim_ledger": []},
            "",
            None,
        ),
        SelfConsistencyPath(
            1,
            0.42,
            "REAL_LLM",
            "{}",
            {"bullets": [{"bullet_id": "bul_unify_001", "bullet_text": "high"}], "claim_ledger": []},
            "",
            None,
        ),
    ]
    merged, source = merge_bullet_selections(
        paths,
        [
            {"bullet_id": "bul_unify_001", "path_index": 0, "score": 0.5, "passes": True},
            {"bullet_id": "bul_unify_001", "path_index": 1, "score": 0.88, "passes": True},
        ],
        required_bullet_ids=("bul_unify_001",),
        min_score_threshold=0.72,
    )
    assert merged["bullets"][0]["bullet_text"] == "high"
    assert source["bul_unify_001"] == 1


def test_evaluate_employment_gate_requires_score_floor() -> None:
    selections = [
        {"bullet_id": bid, "path_index": 0, "score": 0.9, "passes": True}
        for bid in UNIFY_BULLET_IDS
    ]
    merged = {
        "bullets": [{"bullet_id": bid, "bullet_text": f"text {bid}"} for bid in UNIFY_BULLET_IDS],
        "claim_ledger": [],
    }
    gate = evaluate_employment_selection_quality(
        section_lane="unify_bullets",
        required_bullet_ids=UNIFY_BULLET_IDS,
        selections=selections,
        merged_parsed=merged,
        min_score=0.72,
    )
    assert gate.ok is True

    low_sel = [{"bullet_id": UNIFY_BULLET_IDS[0], "path_index": 0, "score": 0.5, "passes": True}]
    gate_fail = evaluate_employment_selection_quality(
        section_lane="unify_bullets",
        required_bullet_ids=UNIFY_BULLET_IDS,
        selections=low_sel,
        merged_parsed={"bullets": [{"bullet_id": UNIFY_BULLET_IDS[0], "bullet_text": "x"}]},
        min_score=0.72,
    )
    assert gate_fail.ok is False
    assert UNIFY_BULLET_IDS[0] in gate_fail.slots_below_threshold or UNIFY_BULLET_IDS[0] in gate_fail.slots_missing


def test_role_episode_employment_gate_requires_three_unique_source_facts() -> None:
    required = ("bul_ey_001", "bul_ey_002", "bul_ey_003")
    selections = [
        {"bullet_id": bid, "path_index": 0, "score": 0.9, "passes": True}
        for bid in required
    ]
    duplicate_fact = {
        "bullets": [
            {"bullet_id": "bul_ey_001", "bullet_text": "a", "source_fact_ids": ["reb_ey_a"]},
            {"bullet_id": "bul_ey_002", "bullet_text": "b", "source_fact_ids": ["reb_ey_a"]},
            {"bullet_id": "bul_ey_003", "bullet_text": "c", "source_fact_ids": ["reb_ey_c"]},
        ]
    }
    gate = evaluate_employment_selection_quality(
        section_lane="ey_bullets",
        required_bullet_ids=required,
        selections=selections,
        merged_parsed=duplicate_fact,
        min_score=0.72,
    )

    assert gate.ok is False
    assert gate.proof_unique_source_fact_gate_active is True
    assert gate.unique_source_fact_ids == ("reb_ey_a", "reb_ey_c")
    assert gate.duplicate_source_fact_ids == ("reb_ey_a",)

    unique_facts = {
        "bullets": [
            {"bullet_id": "bul_ey_001", "bullet_text": "a", "source_fact_ids": ["reb_ey_a"]},
            {"bullet_id": "bul_ey_002", "bullet_text": "b", "source_fact_ids": ["reb_ey_b"]},
            {"bullet_id": "bul_ey_003", "bullet_text": "c", "source_fact_ids": ["reb_ey_c"]},
        ]
    }
    gate_ok = evaluate_employment_selection_quality(
        section_lane="ey_bullets",
        required_bullet_ids=required,
        selections=selections,
        merged_parsed=unique_facts,
        min_score=0.72,
    )

    assert gate_ok.ok is True
    assert gate_ok.unique_source_fact_ids == ("reb_ey_a", "reb_ey_b", "reb_ey_c")


def test_generate_singleton_when_sc_disabled(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("APPS_RG_BULLET_SC_DISABLE", "1")

    def _stub(*_a: object, **_: object) -> ProviderResult:
        return ProviderResult(
            provider_requested="external_claude",
            provider_attempted=True,
            provider_available=True,
            exact_provider_error=None,
            runtime_generation_status="REAL_LLM",
            model="m",
            raw_model_output='{"bullets":[{"bullet_id":"bul_unify_001","bullet_text":"x"}]}',
            provider_response={},
        )

    with patch(
        "apps_rg.runtime.providers.section_provider_call.call_section_model_provider",
        side_effect=_stub,
    ):
        result, raw, parsed, err, meta = generate_bullet_lane_with_sc_and_claude(
            section_lane="unify_bullets",
            slot_kind="bullets",
            provider_payload={"model": "m", "messages": []},
            parse_model_json=lambda r: (json.loads(r), ""),
            normalize_parsed=lambda p: p,
        )
    assert meta["generation_mode"] == "singleton"
    assert parsed is not None
    assert result is not None


def test_claude_selection_mocked_falls_back(monkeypatch: pytest.MonkeyPatch) -> None:
    ibm_ids = IBM_BULLET_IDS
    paths = [
        SelfConsistencyPath(
            0,
            0.38,
            "REAL_LLM",
            "",
            {
                "bullets": [
                    {"bullet_id": bid, "bullet_text": f"IBM bullet {bid}"}
                    for bid in ibm_ids
                ],
                "claim_ledger": [],
            },
            "",
            None,
        ),
    ]
    pool: PoolSelectionResult = run_claude_bullet_pool_selection(
        section_id="ibm_bullets",
        slot_kind="bullets",
        paths=paths,
        required_bullet_ids=ibm_ids,
        mode="mocked",
    )
    assert pool.selection_mode == "fallback_first_complete_path"
    assert len(pool.merged_parsed.get("bullets") or []) == len(IBM_BULLET_IDS)
    assert [s["bullet_id"] for s in pool.selections] == list(ibm_ids)
    assert all(s["score"] is None and s["passes"] is None for s in pool.selections)
    assert pool.selector_skip is not None and pool.selector_skip["skip_reason"] == "mocked_mode_no_model_call"
    gate = evaluate_employment_selection_quality(
        section_lane="ibm_bullets",
        required_bullet_ids=ibm_ids,
        selections=pool.selections,
        merged_parsed=pool.merged_parsed,
        min_score=0.72,
    )
    assert gate.ok is True
    assert gate.slots_passing == () and gate.slots_selector_skipped == tuple(ibm_ids)


def test_self_consistency_path_count_for_competencies() -> None:
    # HBS/SVP alignment (2026-06): initial competencies pool starts at 4 and can expand to 8.
    assert self_consistency_path_count("competencies") == 4


def test_live_path_cap_bounds_every_lane(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("APPS_RG_SELF_CONSISTENCY_PATH_CAP", "1")

    for lane in (
        "competencies",
        "unify_bullets",
        "ibm_bullets",
        "insurtech_bullets",
        "ey_bullets",
        "unify_narrative",
        "executive_summary",
    ):
        assert self_consistency_path_count(lane) == 1
        assert max_sc_path_count_for_lane(lane) == 1


def test_employment_bullet_path_counts() -> None:
    # Variance-class alignment (2026-06): wider Unify/IBM lanes start at 2 and adapt
    # to 4 only if selector slot coverage or min score fails; role-episode lanes stay 2.
    # Selection rigor (Claude pool selector + min_score + X2) unchanged.
    assert self_consistency_path_count("unify_bullets") == 2
    assert self_consistency_path_count("ibm_bullets") == 2
    assert self_consistency_path_count("insurtech_bullets") == 2
    assert self_consistency_path_count("ey_bullets") == 2
    assert SC_PATH_COUNT_BY_LANE["unify_bullets"] == 2
    assert SC_PATH_COUNT_BY_LANE["ibm_bullets"] == 2
    assert SC_PATH_COUNT_BY_LANE["insurtech_bullets"] == 2
    assert SC_PATH_COUNT_BY_LANE["ey_bullets"] == 2
    assert adaptive_sc_enabled_for_lane("unify_bullets") is True
    assert adaptive_sc_enabled_for_lane("ibm_bullets") is True
    assert adaptive_sc_enabled_for_lane("insurtech_bullets") is False
    assert adaptive_sc_enabled_for_lane("ey_bullets") is False
    assert max_sc_path_count_for_lane("unify_bullets") == 4
    assert max_sc_path_count_for_lane("ibm_bullets") == 4
    assert max_sc_path_count_for_lane("insurtech_bullets") == 2
    assert max_sc_path_count_for_lane("ey_bullets") == 2


def test_sc_parallel_policy_for_competencies_unify_ibm_only(monkeypatch) -> None:
    monkeypatch.delenv("APPS_RG_COMPETENCIES_SC_PARALLEL", raising=False)
    monkeypatch.delenv("APPS_RG_COMPETENCIES_SC_MAX_PARALLEL", raising=False)
    monkeypatch.delenv("APPS_RG_EMPLOYMENT_BULLET_SC_PARALLEL", raising=False)
    monkeypatch.delenv("APPS_RG_EMPLOYMENT_BULLET_SC_MAX_PARALLEL", raising=False)

    assert self_consistency_parallel_enabled("competencies") is True
    assert self_consistency_max_parallel("competencies", 8) == 2
    assert self_consistency_parallel_enabled("unify_bullets") is True
    assert self_consistency_parallel_enabled("ibm_bullets") is True
    assert self_consistency_max_parallel("unify_bullets", 4) == 3
    assert self_consistency_max_parallel("ibm_bullets", 2) == 2

    assert self_consistency_parallel_enabled("insurtech_bullets") is True
    assert self_consistency_parallel_enabled("slalom_bullets") is True
    assert self_consistency_parallel_enabled("ey_bullets") is False
    assert self_consistency_max_parallel("insurtech_bullets", 2) == 2
    assert self_consistency_max_parallel("ey_bullets", 2) == 1


def test_employment_bullet_sc_parallel_env_disable_and_cap(monkeypatch) -> None:
    monkeypatch.setenv("APPS_RG_EMPLOYMENT_BULLET_SC_PARALLEL", "0")
    assert self_consistency_parallel_enabled("unify_bullets") is False
    assert self_consistency_parallel_enabled("ibm_bullets") is False

    monkeypatch.setenv("APPS_RG_EMPLOYMENT_BULLET_SC_PARALLEL", "1")
    monkeypatch.setenv("APPS_RG_EMPLOYMENT_BULLET_SC_MAX_PARALLEL", "9")
    assert self_consistency_max_parallel("unify_bullets", 2) == 2

    monkeypatch.setenv("APPS_RG_EMPLOYMENT_BULLET_SC_MAX_PARALLEL", "1")
    assert self_consistency_max_parallel("ibm_bullets", 4) == 1

    monkeypatch.setenv("APPS_RG_EMPLOYMENT_BULLET_SC_MAX_PARALLEL", "not-an-int")
    assert self_consistency_max_parallel("unify_bullets", 4) == 3


def test_unify_bullets_adaptive_sc_stops_after_two_paths_when_selector_passes(tmp_path) -> None:
    calls: list[int] = []

    def _stub(*_a: object, **_: object) -> ProviderResult:
        calls.append(1)
        return ProviderResult(
            provider_requested="external_claude",
            provider_attempted=True,
            provider_available=True,
            exact_provider_error=None,
            runtime_generation_status="REAL_LLM",
            model="m",
            raw_model_output=json.dumps(
                {
                    "bullets": [
                        {
                            "bullet_id": bid,
                            "bullet_text": f"Unify bullet {bid}",
                            "source_fact_ids": [bid],
                        }
                        for bid in UNIFY_BULLET_IDS
                    ],
                    "claim_ledger": [],
                }
            ),
            provider_response={},
        )

    with patch(
        "apps_rg.runtime.reasoning.bullet_lane_self_consistency.call_section_model_provider",
        side_effect=_stub,
    ):
        result, _raw, parsed, err, meta = generate_bullet_lane_with_sc_and_claude(
            section_lane="unify_bullets",
            slot_kind="bullets",
            provider_payload={"model": "m", "messages": []},
            parse_model_json=lambda r: (json.loads(r), ""),
            normalize_parsed=lambda p: p,
            artifact_dir=tmp_path,
            required_bullet_ids=UNIFY_BULLET_IDS,
            judge_mode="mocked",
            use_sc_path=True,
        )

    assert len(calls) == 2
    assert result is not None
    assert err == ""
    assert parsed is not None
    assert meta["adaptive_sc_enabled"] is True
    assert meta["initial_path_count"] == 2
    assert meta["max_path_count"] == 4
    assert meta["total_paths_executed"] == 2
    assert meta["regen_rounds_executed"] == 0
    assert meta["stop_reason"] == "selection_gate_passed"
    assert meta["expansion_events"] == []
    paths_doc = json.loads((tmp_path / "self_consistency_paths.json").read_text(encoding="utf-8"))
    assert paths_doc["section_lane"] == "unify_bullets"
    assert paths_doc["batch_path_count"] == 2
    assert paths_doc["path_count"] == 2
    assert paths_doc["execution_mode"] == "parallel"
    assert paths_doc["max_parallel"] == 2
    assert [p["path_index"] for p in paths_doc["paths"]] == [0, 1]
    progress_doc = json.loads((tmp_path / "self_consistency_progress.json").read_text(encoding="utf-8"))
    assert progress_doc["execution_mode"] == "parallel"
    assert progress_doc["max_parallel"] == 2
    assert progress_doc["paths_completed"] == 2


def test_ibm_bullets_adaptive_sc_expands_to_four_when_selector_gate_fails(tmp_path) -> None:
    calls: list[int] = []
    selector_calls = {"count": 0}

    def _provider_stub(*_a: object, **_: object) -> ProviderResult:
        calls.append(1)
        return ProviderResult(
            provider_requested="external_claude",
            provider_attempted=True,
            provider_available=True,
            exact_provider_error=None,
            runtime_generation_status="REAL_LLM",
            model="m",
            raw_model_output=json.dumps(
                {
                    "bullets": [
                        {
                            "bullet_id": bid,
                            "bullet_text": f"IBM bullet {bid}",
                            "source_fact_ids": [bid],
                        }
                        for bid in IBM_BULLET_IDS
                    ],
                    "claim_ledger": [],
                }
            ),
            provider_response={},
        )

    # A winning set also has to pass the overlap check, so the bullets must differ from each other.
    distinct_bullets = (
        "Grew joint AWS alliance revenue through banking co-sell pursuits.",
        "Built executive dashboards that exposed underused budget pools.",
        "Modeled merger synergies for insurance buyers weighing integration costs.",
        "Replaced monolithic risk engines with containerized microservices.",
        "Mentored solution architects on discovery workshops and pricing.",
    )

    def _selector_stub(*_a: object, **_: object) -> PoolSelectionResult:
        selector_calls["count"] += 1
        if selector_calls["count"] == 1:
            first = IBM_BULLET_IDS[0]
            return PoolSelectionResult(
                merged_parsed={
                    "bullets": [{"bullet_id": first, "bullet_text": "IBM partial", "source_fact_ids": [first]}],
                    "claim_ledger": [],
                },
                selections=[{"bullet_id": first, "path_index": 0, "score": 0.9, "passes": True}],
                judge_output=None,
                selection_mode="test_missing_slots",
                source_path_by_slot={first: 0},
            )
        return PoolSelectionResult(
            merged_parsed={
                "bullets": [
                    {"bullet_id": bid, "bullet_text": text, "source_fact_ids": [bid]}
                    for bid, text in zip(IBM_BULLET_IDS, distinct_bullets, strict=True)
                ],
                "claim_ledger": [],
            },
            selections=[
                {"bullet_id": bid, "path_index": 2, "score": 0.9, "passes": True}
                for bid in IBM_BULLET_IDS
            ],
            judge_output=None,
            selection_mode="test_pass_after_expansion",
            source_path_by_slot={bid: 2 for bid in IBM_BULLET_IDS},
        )

    with (
        patch(
            "apps_rg.runtime.reasoning.bullet_lane_self_consistency.call_section_model_provider",
            side_effect=_provider_stub,
        ),
        patch(
            "apps_rg.runtime.reasoning.bullet_lane_generation.run_claude_bullet_pool_selection",
            side_effect=_selector_stub,
        ),
    ):
        result, _raw, parsed, err, meta = generate_bullet_lane_with_sc_and_claude(
            section_lane="ibm_bullets",
            slot_kind="bullets",
            provider_payload={"model": "m", "messages": []},
            parse_model_json=lambda r: (json.loads(r), ""),
            normalize_parsed=lambda p: p,
            artifact_dir=tmp_path,
            required_bullet_ids=IBM_BULLET_IDS,
            judge_mode="blocked_if_unavailable",
            use_sc_path=True,
        )

    assert len(calls) == 4
    assert selector_calls["count"] == 2
    assert result is not None
    assert err == ""
    assert parsed is not None
    assert meta["adaptive_sc_enabled"] is True
    assert meta["initial_path_count"] == 2
    assert meta["max_path_count"] == 4
    assert meta["total_paths_executed"] == 4
    assert meta["regen_rounds_executed"] == 1
    assert meta["stop_reason"] == "selection_gate_passed"
    assert meta["expansion_events"][0]["batch_paths"] == 2
    assert set(meta["expansion_events"][0]["slots_missing_before_batch"]) == set(IBM_BULLET_IDS[1:])
    paths_doc = json.loads((tmp_path / "self_consistency_paths.json").read_text(encoding="utf-8"))
    assert paths_doc["section_lane"] == "ibm_bullets"
    assert paths_doc["batch_path_count"] == 2
    assert paths_doc["path_count"] == 4
    assert paths_doc["execution_mode"] == "parallel"
    assert paths_doc["max_parallel"] == 2
    assert [p["path_index"] for p in paths_doc["paths"]] == [0, 1, 2, 3]
    progress_doc = json.loads((tmp_path / "self_consistency_progress.json").read_text(encoding="utf-8"))
    assert progress_doc["execution_mode"] == "parallel"
    assert progress_doc["max_parallel"] == 2
    assert progress_doc["paths_completed"] == 4


def test_insurtech_bullets_execute_two_sc_paths_in_pool_mode(tmp_path) -> None:
    required_ids = tuple(f"bul_insurtech_{idx:03d}" for idx in range(1, 3))
    calls = {"count": 0}

    def _stub(*_a: object, **_: object) -> ProviderResult:
        calls["count"] += 1
        return ProviderResult(
            provider_requested="external_claude",
            provider_attempted=True,
            provider_available=True,
            exact_provider_error=None,
            runtime_generation_status="REAL_LLM",
            model="m",
            raw_model_output=json.dumps(
                {
                    "bullets": [
                        {
                            "bullet_id": bid,
                            "bullet_text": f"InsurTech bullet {bid}",
                            "source_fact_ids": [bid],
                        }
                        for bid in required_ids
                    ],
                    "claim_ledger": [],
                }
            ),
            provider_response={},
        )

    with patch(
        "apps_rg.runtime.reasoning.bullet_lane_self_consistency.call_section_model_provider",
        side_effect=_stub,
    ):
        result, _raw, parsed, err, meta = generate_bullet_lane_with_sc_and_claude(
            section_lane="insurtech_bullets",
            slot_kind="bullets",
            provider_payload={"model": "m", "messages": []},
            parse_model_json=lambda r: (json.loads(r), ""),
            normalize_parsed=lambda p: p,
            artifact_dir=tmp_path,
            required_bullet_ids=required_ids,
            judge_mode="mocked",
            use_sc_path=True,
        )

    assert calls["count"] == 2
    assert result is not None
    assert err == ""
    assert parsed is not None
    assert [b["bullet_id"] for b in parsed["bullets"]] == list(required_ids)
    assert meta["initial_path_count"] == 2
    assert meta["total_paths_executed"] == 2
    assert meta["selection_gate"]["ok"] is True


def test_employment_targeting_includes_jd_briefing_and_pool_contract() -> None:
    ctx = build_employment_targeting_context(
        {
            "jd_text": "SVP agentic role",
            "briefing": "emphasize platform",
            "target_title": "SVP",
            "target_company": "Acme",
            "proof_pool_metadata": {"graph_ref": "skills/graph.json"},
            "selected_fact_plan": {"selection_method": "augmented_skills_graph"},
            "allowed_fact_ids": ["fact_alpha"],
        },
        section_lane="unify_bullets",
    )
    assert "jd_text" in ctx and "briefing" in ctx
    assert "rewrite_intensity" not in ctx
    # Variance-class alignment (2026-06): start at 2 and expand to 4 only if selector gates fail.
    assert ctx["pool_path_count"] == 2
    assert ctx["max_pool_path_count"] == 4
    assert ctx["adaptive_sc_enabled"] is True
    assert ctx["final_bullet_count"] == 6
    assert ctx["min_selection_score"] == pytest.approx(min_selection_score_for_lane("unify_bullets"))
    assert ctx["allowed_fact_ids"] == ["fact_alpha"]
    assert ctx["selector_requires_valid_candidates"] is True


def test_selector_filters_candidates_outside_allowed_fact_set(tmp_path) -> None:
    paths = [
        SelfConsistencyPath(
            0,
            0.38,
            "REAL_LLM",
            "",
            {
                "bullets": [
                    {
                        "bullet_id": "bul_unify_001",
                        "bullet_text": "Led AWS deployment planning, improving delivery throughput by 20%.",
                        "source_fact_ids": ["fact_good"],
                    },
                    {
                        "bullet_id": "bul_unify_002",
                        "bullet_text": "Unsupported candidate.",
                        "source_fact_ids": ["fact_bad"],
                    },
                ],
                "claim_ledger": [
                    {"claim_text": "good", "source_fact_ids": ["fact_good"]},
                    {"claim_text": "bad", "source_fact_ids": ["fact_bad"]},
                ],
            },
            "",
            None,
        )
    ]
    pool = run_claude_bullet_pool_selection(
        section_id="unify_bullets",
        slot_kind="bullets",
        paths=paths,
        required_bullet_ids=("bul_unify_001", "bul_unify_002"),
        targeting_context={
            "allowed_fact_ids": ["fact_good"],
            "selector_requires_valid_candidates": True,
        },
        artifact_dir=tmp_path,
        mode="mocked",
    )
    assert pool.selection_mode == "fallback_empty"
    bullets = pool.merged_parsed.get("bullets") or []
    assert [b["bullet_id"] for b in bullets] == ["bul_unify_001"]
    receipt = json.loads((tmp_path / "bullet_pool_candidate_validity.json").read_text(encoding="utf-8"))
    assert receipt["strict"] is True
    assert receipt["paths"][0]["eligible_bullet_count"] == 1
    assert any(r["reason"] == "source_fact_id_not_allowed" for r in receipt["paths"][0]["rejections"])


def test_selector_excludes_capability_only_candidate_before_pool_scoring(tmp_path) -> None:
    paths = [
        SelfConsistencyPath(
            0,
            0.38,
            "REAL_LLM",
            "",
            {
                "bullets": [
                    {
                        "bullet_id": "bul_unify_001",
                        "bullet_text": "Forged co-selling frameworks with SIs and ISVs around reusable AI platform services.",
                        "source_fact_ids": ["fact_good"],
                    }
                ],
                "claim_ledger": [{"claim_text": "good", "source_fact_ids": ["fact_good"]}],
            },
            "",
            None,
        ),
        SelfConsistencyPath(
            1,
            0.42,
            "REAL_LLM",
            "",
            {
                "bullets": [
                    {
                        "bullet_id": "bul_unify_001",
                        "bullet_text": "Led SI co-sell enablement through reusable AI platform services, accelerating partner opportunity progression.",
                        "source_fact_ids": ["fact_good"],
                    }
                ],
                "claim_ledger": [{"claim_text": "good", "source_fact_ids": ["fact_good"]}],
            },
            "",
            None,
        ),
    ]
    pool = run_claude_bullet_pool_selection(
        section_id="unify_bullets",
        slot_kind="bullets",
        paths=paths,
        required_bullet_ids=("bul_unify_001",),
        targeting_context={"allowed_fact_ids": ["fact_good"], "selector_requires_valid_candidates": True},
        artifact_dir=tmp_path,
        mode="mocked",
    )
    assert [b["bullet_text"] for b in pool.merged_parsed["bullets"]] == [
        "Led SI co-sell enablement through reusable AI platform services, accelerating partner opportunity progression."
    ]
    receipt = json.loads((tmp_path / "bullet_pool_candidate_validity.json").read_text(encoding="utf-8"))
    assert any(
        r["reason"] == "experience_bullet_evidence_density_required"
        for r in receipt["paths"][0]["rejections"]
    )


def _entailment_path(idx: int, temperature: float, bullets: list[dict]) -> SelfConsistencyPath:
    return SelfConsistencyPath(
        idx,
        temperature,
        "REAL_LLM",
        "",
        {"bullets": bullets, "claim_ledger": []},
        "",
        None,
    )


_ENTAILMENT_CTX = {
    "allowed_fact_ids": ["bul_unify_001"],
    "selector_requires_valid_candidates": True,
    "slot_entailment_corpus": {
        "bul_unify_001": "Cut AWS platform delivery from six months to three weeks via platform reuse."
    },
}


def test_selector_excludes_non_entailed_candidate_and_entailed_alternate_wins(tmp_path) -> None:
    """W4.3: a candidate citing the right fact_id but claiming a magnitude absent from the
    slot corpus is excluded BEFORE pool formatting; the entailed alternate wins the slot."""
    paths = [
        _entailment_path(
            0,
            0.38,
            [
                {
                    "bullet_id": "bul_unify_001",
                    "bullet_text": "Drove $25M platform revenue.",
                    "source_fact_ids": ["bul_unify_001"],
                }
            ],
        ),
        _entailment_path(
            1,
            0.42,
            [
                {
                    "bullet_id": "bul_unify_001",
                    "bullet_text": "Cut AWS platform delivery time from six months to three weeks.",
                    "source_fact_ids": ["bul_unify_001"],
                }
            ],
        ),
    ]
    pool = run_claude_bullet_pool_selection(
        section_id="unify_bullets",
        slot_kind="bullets",
        paths=paths,
        required_bullet_ids=("bul_unify_001",),
        targeting_context=dict(_ENTAILMENT_CTX),
        artifact_dir=tmp_path,
        mode="mocked",
    )
    bullets = pool.merged_parsed.get("bullets") or []
    assert [b["bullet_text"] for b in bullets] == ["Cut AWS platform delivery time from six months to three weeks."]
    assert pool.source_path_by_slot == {"bul_unify_001": 1}

    receipt = json.loads((tmp_path / "bullet_pool_fact_entailment.json").read_text(encoding="utf-8"))
    rounds = receipt["rounds"]
    assert len(rounds) == 1
    assert rounds[0]["operation"] == "selector_fact_entailment_exclusion"
    assert rounds[0]["bypass"] is False
    assert rounds[0]["corpus_present"] is True
    assert rounds[0]["excluded_total"] == 1
    rejection = rounds[0]["paths"][0]["rejections"][0]
    assert rejection["bullet_id"] == "bul_unify_001"
    assert rejection["reason"] == "numeric_token_not_entailed"
    assert rejection["missing_tokens"] == ["$25M"]
    assert rejection["bullet_sha16"]


def test_selector_entailment_emptied_pool_hits_strict_emptiness_return(tmp_path) -> None:
    """W4.3 required change: when exclusion empties every path's bullets, parsed=None makes
    the existing strict-emptiness return fire — no Claude call against a zero-candidate pool."""
    paths = [
        _entailment_path(
            0,
            0.38,
            [
                {
                    "bullet_id": "bul_unify_001",
                    "bullet_text": "Drove $25M platform revenue.",
                    "source_fact_ids": ["bul_unify_001"],
                }
            ],
        ),
    ]
    pool = run_claude_bullet_pool_selection(
        section_id="unify_bullets",
        slot_kind="bullets",
        paths=paths,
        required_bullet_ids=("bul_unify_001",),
        targeting_context=dict(_ENTAILMENT_CTX),
        artifact_dir=tmp_path,
        mode="mocked",
    )
    assert pool.selection_mode == "blocked_no_selector_eligible_candidates"
    assert pool.merged_parsed == {}
    assert pool.selections == []


def test_selector_entailment_emptied_slot_lands_in_selection_gate_slots_missing(tmp_path) -> None:
    ctx = {
        "allowed_fact_ids": ["bul_unify_001", "bul_unify_002"],
        "selector_requires_valid_candidates": True,
        "slot_entailment_corpus": {
            "bul_unify_001": "Platform spine delivery across enterprise programs.",
            "bul_unify_002": "Dependency graph accelerator adoption.",
        },
    }
    paths = [
        _entailment_path(
            0,
            0.38,
            [
                {
                    "bullet_id": "bul_unify_001",
                    "bullet_text": "Delivered reusable platform spine services across enterprise programs, accelerating partner adoption.",
                    "source_fact_ids": ["bul_unify_001"],
                },
                {
                    "bullet_id": "bul_unify_002",
                    "bullet_text": "Built a dependency graph accelerator for platform teams, driving $99M in revenue.",
                    "source_fact_ids": ["bul_unify_002"],
                },
            ],
        ),
    ]
    pool = run_claude_bullet_pool_selection(
        section_id="unify_bullets",
        slot_kind="bullets",
        paths=paths,
        required_bullet_ids=("bul_unify_001", "bul_unify_002"),
        targeting_context=ctx,
        artifact_dir=tmp_path,
        mode="mocked",
    )
    merged_ids = [b["bullet_id"] for b in (pool.merged_parsed.get("bullets") or [])]
    assert merged_ids == ["bul_unify_001"]
    gate = evaluate_employment_selection_quality(
        section_lane="unify_bullets",
        required_bullet_ids=("bul_unify_001", "bul_unify_002"),
        selections=[
            {"bullet_id": "bul_unify_001", "path_index": 0, "score": 0.9, "passes": True},
            {"bullet_id": "bul_unify_002", "path_index": 0, "score": 0.9, "passes": True},
        ],
        merged_parsed=pool.merged_parsed,
        min_score=0.72,
    )
    assert "bul_unify_002" in gate.slots_missing


def test_selector_entailment_bypass_env_restores_pass_through(
    tmp_path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("APPS_RG_SELECTOR_FACT_ENTAILMENT_BYPASS", "1")
    paths = [
        _entailment_path(
            0,
            0.38,
            [
                {
                    "bullet_id": "bul_unify_001",
                    "bullet_text": "Drove $25M platform revenue.",
                    "source_fact_ids": ["bul_unify_001"],
                }
            ],
        ),
    ]
    pool = run_claude_bullet_pool_selection(
        section_id="unify_bullets",
        slot_kind="bullets",
        paths=paths,
        required_bullet_ids=("bul_unify_001",),
        targeting_context=dict(_ENTAILMENT_CTX),
        artifact_dir=tmp_path,
        mode="mocked",
    )
    bullets = pool.merged_parsed.get("bullets") or []
    assert [b["bullet_text"] for b in bullets] == ["Drove $25M platform revenue."]
    receipt = json.loads((tmp_path / "bullet_pool_fact_entailment.json").read_text(encoding="utf-8"))
    assert receipt["rounds"][0]["bypass"] is True
    assert receipt["rounds"][0]["excluded_total"] == 0


def test_selector_entailment_fail_open_when_corpus_missing(tmp_path) -> None:
    paths = [
        _entailment_path(
            0,
            0.38,
            [
                {
                    "bullet_id": "bul_unify_001",
                    "bullet_text": "Drove $25M platform revenue.",
                    "source_fact_ids": ["bul_unify_001"],
                }
            ],
        ),
    ]
    pool = run_claude_bullet_pool_selection(
        section_id="unify_bullets",
        slot_kind="bullets",
        paths=paths,
        required_bullet_ids=("bul_unify_001",),
        targeting_context={
            "allowed_fact_ids": ["bul_unify_001"],
            "selector_requires_valid_candidates": True,
        },
        artifact_dir=tmp_path,
        mode="mocked",
    )
    bullets = pool.merged_parsed.get("bullets") or []
    assert [b["bullet_text"] for b in bullets] == ["Drove $25M platform revenue."]
    receipt = json.loads((tmp_path / "bullet_pool_fact_entailment.json").read_text(encoding="utf-8"))
    assert receipt["rounds"][0]["corpus_present"] is False
    assert receipt["rounds"][0]["excluded_total"] == 0


def test_targeting_context_carries_slot_entailment_corpus() -> None:
    ctx = build_employment_targeting_context(
        {
            "jd_text": "SVP agentic role",
            "briefing": "emphasize platform",
            "allowed_fact_ids": ["bul_unify_001"],
            "selected_fact_plan": {
                "selection_method": "augmented_skills_graph",
                "facts": [
                    {
                        "fact_id": "bul_unify_001",
                        "claim_text": "Cut bespoke delivery from six months to three weeks.",
                        "metric_raw": "",
                    }
                ],
            },
        },
        section_lane="unify_bullets",
    )
    corpus = ctx["slot_entailment_corpus"]
    assert "bul_unify_001" in corpus
    assert "Cut bespoke delivery from six months to three weeks." in corpus["bul_unify_001"]


def test_section_profiles_unify_ibm_start_at_two_paths() -> None:
    # Variance-class alignment (2026-06): profile SC starts at 2. Adaptive max 4 is
    # lane-generation evidence, not a flat requested sample count.
    assert section_reasoning_profile("unify_bullets").self_consistency_samples == 2.0
    assert section_reasoning_profile("ibm_bullets").self_consistency_samples == 2.0


def test_employment_pool_generation_mode_detected() -> None:
    assert is_employment_pool_generation({"generation_mode": "model_employment_pool_claude_top_n_regen"})
    retired_mode = "qw" + "en_employment_pool_claude_top_n_regen"
    assert not is_employment_pool_generation({"generation_mode": retired_mode})
    assert not is_employment_pool_generation({"generation_mode": "singleton"})


def test_employment_bullet_rubric_not_exec_summary_dimensions() -> None:
    from apps_rg.runtime.judges.employment_bullet_judge_rubric import (
        FORBIDDEN_EXEC_SUMMARY_DIMENSION_IDS,
        assert_no_exec_summary_dimensions,
        employment_bullet_dimensions,
        pool_selector_dimension_ids,
    )
    from apps_rg.runtime.judges.ibm_bullets_x1d import IBM_RUBRIC
    from apps_rg.runtime.judges.unify_bullets_x1d import UNIFY_RUBRIC

    assert_no_exec_summary_dimensions("unify_bullets")
    assert_no_exec_summary_dimensions("ibm_bullets")
    unify_ids = {d.dimension_id for d in employment_bullet_dimensions("unify_bullets")}
    ibm_ids = {d.dimension_id for d in employment_bullet_dimensions("ibm_bullets")}
    assert not unify_ids & FORBIDDEN_EXEC_SUMMARY_DIMENSION_IDS
    assert not ibm_ids & FORBIDDEN_EXEC_SUMMARY_DIMENSION_IDS
    shared_checks = {
        "episode_fact_grounding",
        "crisp_active_bullet_voice",
        "cross_bullet_outcome_diversity",
        "cross_employer_scope_purity",
        "mandate_relevant_selection",
    }
    assert unify_ids == ibm_ids == shared_checks
    assert "executive_signal" not in UNIFY_RUBRIC
    assert "synthesis_quality" not in IBM_RUBRIC
    assert set(pool_selector_dimension_ids("unify_bullets")) == shared_checks


def test_employment_pool_x1d_is_single_claude_judge(tmp_path) -> None:
    gen_meta = {
        "generation_mode": "model_employment_pool_claude_top_n_regen",
        "selection_gate": {"ok": True},
        "selection_mode": "claude_employment_top_n_pass",
    }
    (tmp_path / "bullet_pool_selection.json").write_text(
        json.dumps(
            {
                "selections": [
                    {"bullet_id": bid, "score": 0.90, "passes": True, "path_index": i}
                    for i, bid in enumerate(UNIFY_BULLET_IDS)
                ]
            }
        ),
        encoding="utf-8",
    )
    (tmp_path / "bullet_pool_claude_selector_judge.json").write_text(
        json.dumps(
            {
                "provider_key": "anthropic_claude",
                "evaluator_mode": "MODEL_BACKED",
                "provider_status": "MODEL_BACKED_PASS",
                "model_name": "selector-model",
                "pass": True,
            }
        ),
        encoding="utf-8",
    )
    rows = employment_pool_x1d_judge_rows(
        artifact_dir=tmp_path,
        section_id="unify_bullets",
        gen_meta=gen_meta,
    )
    assert len(rows) == 1
    assert rows[0]["provider_key"] == "anthropic_claude"
    assert rows[0]["pass"] is True
    assert rows[0]["judge_role"] == "employment_bullet_pool_selector"
    assert list(EMPLOYMENT_BULLET_JUDGE_PROVIDERS) == ["anthropic_claude"]


def test_final_ey_materialization_reconciles_stale_duplicate_selector_gate(tmp_path) -> None:
    from apps_rg.runtime.sections.role_episode_lane import (
        _reconcile_final_materialized_selection_gate,
    )

    required = ("bul_ey_001", "bul_ey_002", "bul_ey_003")
    (tmp_path / "bullet_pool_selection.json").write_text(
        json.dumps(
            {
                "selections": [
                    {"bullet_id": bid, "score": score, "passes": True}
                    for bid, score in zip(required, (0.90, 0.89, 0.88), strict=True)
                ]
            }
        ),
        encoding="utf-8",
    )
    generation_meta = {
        "selection_gate": {
            "ok": False,
            "duplicate_source_fact_ids": ["bul_ey_002"],
        }
    }
    bullets = [
        {"bullet_id": bid, "bullet_text": bid, "source_fact_ids": [bid]}
        for bid in required
    ]

    final_gate = _reconcile_final_materialized_selection_gate(
        artifact_dir=tmp_path,
        section_id="ey_bullets",
        bullets=bullets,
        generation_meta=generation_meta,
    )

    assert final_gate is not None and final_gate["ok"] is True
    assert final_gate["duplicate_source_fact_ids"] == []
    assert generation_meta["producer_selection_gate"]["ok"] is False
    assert generation_meta["selection_gate"]["ok"] is True
    (tmp_path / "bullet_pool_claude_selector_judge.json").write_text(
        json.dumps(
            {
                "provider_key": "anthropic_claude",
                "evaluator_mode": "MODEL_BACKED",
                "provider_status": "MODEL_BACKED_PASS",
                "model_name": "selector-model",
                "pass": True,
            }
        ),
        encoding="utf-8",
    )
    rows = employment_pool_x1d_judge_rows(
        artifact_dir=tmp_path,
        section_id="ey_bullets",
        gen_meta=generation_meta,
    )
    assert rows[0]["pass"] is True


def test_role_episode_normalization_uses_proof_fact_id_for_out_of_order_ey_rows() -> None:
    from apps_rg.runtime.sections.role_episode_lane import _ROLE_LANES, _normalize_bullets

    parsed = {
        "bullets": [
            {
                "bullet_id": "b1",
                "bullet_text": "Architected ERM operating models and auditable risk metrics.",
                "source_fact_ids": ["bul_ey_003"],
            },
            {
                "bullet_id": "b2",
                "bullet_text": "Led CCAR stress testing and model-validation governance.",
                "source_fact_ids": ["bul_ey_002"],
            },
            {
                "bullet_id": "b3",
                "bullet_text": "Led quantitative derivatives and liability hedge design.",
                "source_fact_ids": ["bul_ey_001"],
            },
        ]
    }

    normalized = _normalize_bullets(
        parsed,
        cfg=_ROLE_LANES["ey_bullets"],
        allowed=["bul_ey_001", "bul_ey_002", "bul_ey_003"],
    )

    assert [row["bullet_id"] for row in normalized] == [
        "bul_ey_003",
        "bul_ey_002",
        "bul_ey_001",
    ]
    assert all(row["bullet_id"] == row["source_fact_ids"][0] for row in normalized)


# ---------------------------------------------------------------------------
# Bug:BulletPoolSelectorDualJsonObjects — regression coverage (2026-06-11)
#
# Live failure (reproduced twice: AIG full-run attempt4 + patch-run 2, ibm_bullets):
# Claude obeyed the old X1D rubric system prompt IN ADDITION to the pool-selection
# user prompt and returned TWO top-level JSON objects (rubric verdict, blank line, selections).
# _extract_json_from_text raised "Extra data" on every strategy -> _parse_selections returned
# None -> BLOCKED_RESPONSE_PARSE_ERROR "Pool selector JSON missing selections array" ->
# selection_mode=fallback_first_complete_path -> selections=0 -> selection gate
# all-slots-missing -> synthetic decisive judge fail -> X3_BLOCK.
# ---------------------------------------------------------------------------

# EXACT live assistant text from
# artifacts/apps_rg/e2e_aig_verify/attempt4_20260610_2329/modular_r4/sections/ibm_bullets/real/
#   ibm_bullets_20260611_125552/x1d_anthropic_claude_provider_response_raw_20260611_130358_394.json
# (content[0].text verbatim; stop_reason=end_turn, output_tokens=1360 — NOT truncation).
_LIVE_DUAL_OBJECT_SELECTOR_RESPONSE = """{"score_scale":"0_to_5","score":0.0,"threshold":4.0,"pass":true,"decisive_failure":false,"findings":["bul_ibm_001 best variant is PATH 2/4/5 (Salesforce pipeline analytics, $10M ARR, no unify/runtime vocab, clean outcome)","bul_ibm_002 best variant is PATH 4 (budget dashboards, microservices, cost optimization, no stuffing, clean discipline)","bul_ibm_003 best variant is PATH 4/5 (M&A due diligence, synergy models, CFO-level, integration costs/revenue, grounded)","bul_ibm_004 best variant is PATH 4 (Fortune 500, monolithic to containerized microservices, AWS/Kubernetes, risk/compliance/data, cloud-native governed analytics)","bul_ibm_005 best variant is PATH 4 (IBM-AWS alliance P&L, AI co-sell frameworks, 20% joint revenue, concise, no stuffing)"],"cited_sentence_indexes":[],"remediation_suggestions":[],"dimension_verdicts":{"claim_ledger_grounding":{"pass":true,"severity":"none","codes":["all five bullets grounded in skills-graph facts: Salesforce GTM, budget dashboards, M&A due diligence, legacy modernization, IBM-AWS alliance"]},"bullet_line_discipline":{"pass":true,"severity":"none","codes":["all selected variants are single-line, action-verb-led, outcome-terminated, no run-on constructions"]},"jd_briefing_targeting_discipline":{"pass":true,"severity":"none","codes":["JD phrases not copied verbatim; bullets emphasize financial-services transformation, cloud-native, AI co-sell, M&A — aligned to AIG targeting"]},"keyword_discipline_without_stuffing":{"pass":true,"severity":"none","codes":["Salesforce, microservices, Kubernetes, AWS, containerized, ARR, P&L — relevant and not over-stacked"]},"cross_bullet_outcome_diversity":{"pass":true,"severity":"none","codes":["GTM revenue, cost optimization, M&A investment thesis, cloud modernization, alliance P&L — five distinct outcome types"]},"foundation_enterprise_credibility":{"pass":true,"severity":"none","codes":["Fortune 500 financial institutions, CFO-level buyers, IBM-AWS alliance, enterprise-scope M&A — credible enterprise signals"]},"no_unify_runtime_vocabulary":{"pass":true,"severity":"none","codes":["no unify, runtime, agentic, or disallowed vocabulary present in any selected variant"]}}}

{"selections":[{"bullet_id":"bul_ibm_001","path_index":4,"score":0.84,"passes":true,"rationale":"PATH 4 is clean and concise: 'Architected Salesforce-driven pipeline analytics to systematically prioritize high-potential enterprise deals, refining GTM strategies across the financial-services portfolio and generating $10M in new annual recurring revenue.' Strong claim_ledger_grounding ($10M ARR, Salesforce), no stuffing, no unify/runtime vocab, single tight line, outcome-terminated. Scores PATH 2 and 5 equally but PATH 4 hyphenates financial-services consistently and avoids the slightly weaker 'refining GTM strategies' placement of PATH 5."},{"bullet_id":"bul_ibm_002","path_index":4,"score":0.83,"passes":true,"rationale":"PATH 4: 'Deployed transparent budget dashboards and microservices architecture for senior finance teams to surface underused resource pools, enabling data-driven reallocation decisions and measurable cost optimization across enterprise cloud investments.' Best balance of claim grounding (dashboards, microservices, cost optimization), no keyword stuffing, clean line discipline, CFO/finance stakeholder credibility, and no disallowed vocabulary."},{"bullet_id":"bul_ibm_003","path_index":4,"score":0.85,"passes":true,"rationale":"PATH 4: 'Led enterprise-scope M&A technology due diligence and built synergy models quantifying integration costs and revenue opportunities, equipping CFO-level buyers with executive value propositions to support go-to-market investment decisions.' Tightest construction across paths — dual outcomes (costs + revenue), CFO-level credibility, no JD phrase copying, no stuffing, grounded in skills-graph M&A due diligence fact."},{"bullet_id":"bul_ibm_004","path_index":4,"score":0.86,"passes":true,"rationale":"PATH 4: 'Directed large-scale legacy modernization programs for Fortune 500 financial institutions, replacing monolithic risk calculation engines with containerized microservices on AWS and Kubernetes to enable cloud-native governed analytics across risk, compliance, and data domains.' Strongest variant — Fortune 500 credibility, specific technical transformation (monolithic→containerized), named platforms (AWS, Kubernetes), governed analytics outcome, no unify/runtime vocab, no stuffing."},{"bullet_id":"bul_ibm_005","path_index":4,"score":0.84,"passes":true,"rationale":"PATH 4: 'Owned P&L accountability for the IBM-AWS financial services alliance and designed AI-driven co-sell frameworks that expanded joint revenue by 20% across cloud transformation pursuits.' Most concise variant — P&L accountability, named alliance (IBM-AWS), quantified outcome (20%), AI co-sell grounded in skills graph, no disallowed vocabulary, no stuffing, clean line discipline."}],"pool_summary":{"paths_scored":7,"final_bullet_count":5,"min_score_threshold":0.72,"selector":"anthropic_claude"}}"""

def test_parse_selections_recovers_selections_from_live_dual_object_response() -> None:
    """The exact live raw response (rubric object + selections object) must parse."""
    doc = _parse_selections(_LIVE_DUAL_OBJECT_SELECTOR_RESPONSE)
    assert isinstance(doc, dict)
    selections = doc.get("selections")
    assert isinstance(selections, list) and len(selections) == 5
    assert [s["bullet_id"] for s in selections] == [
        "bul_ibm_001",
        "bul_ibm_002",
        "bul_ibm_003",
        "bul_ibm_004",
        "bul_ibm_005",
    ]
    # Every live selection met the 0.72 floor — the block was purely a parse failure.
    assert all(float(s["score"]) >= 0.72 and s["passes"] is True for s in selections)
    assert doc["pool_summary"]["selector"] == "anthropic_claude"
    assert doc["pool_summary"]["min_score_threshold"] == pytest.approx(0.72)
    # The rubric verdict object must NOT be the doc the selector consumes.
    assert "dimension_verdicts" not in doc


def test_parse_selections_single_object_and_brace_bearing_rationales_still_parse() -> None:
    single = (
        '{"selections":[{"bullet_id":"bul_ibm_001","path_index":1,"score":0.8,"passes":true,'
        '"rationale":"keeps {braces} and \\"quotes\\" inside strings"}],'
        '"pool_summary":{"selector":"anthropic_claude"}}'
    )
    doc = _parse_selections(single)
    assert isinstance(doc, dict)
    assert doc["selections"][0]["bullet_id"] == "bul_ibm_001"
    # Dual-object variant with braces/escapes inside string values exercises the
    # balanced-span scanner directly (direct json.loads fails with Extra data).
    dual = '{"score_scale":"0_to_5","pass":true}\n\n' + single
    doc2 = _parse_selections(dual)
    assert isinstance(doc2, dict)
    assert doc2["selections"][0]["rationale"] == 'keeps {braces} and "quotes" inside strings'


def test_parse_selections_recovers_from_fenced_dual_objects() -> None:
    fenced = "```json\n" + _LIVE_DUAL_OBJECT_SELECTOR_RESPONSE + "\n```"
    doc = _parse_selections(fenced)
    assert isinstance(doc, dict)
    assert isinstance(doc.get("selections"), list) and len(doc["selections"]) == 5


def test_parse_selections_repairs_quoted_path_index_assignment_key() -> None:
    fenced = """```json
{"selections":[{"category_label":"Partner-Led AI Solution Enablement","path_index=3","score":0.83,"passes":true,"rationale":"valid candidate"}]}
```"""

    doc = _parse_selections(fenced)

    assert isinstance(doc, dict)
    assert doc["selections"][0]["path_index"] == 3
    assert doc["selector_parse_repairs"] == [
        "path_index_assignment_key_to_integer_field:1"
    ]


def test_parse_selections_rubric_only_object_keeps_legacy_dict_result() -> None:
    """Shape A (rubric-only, zero selections — 034411 both rounds): legacy behavior is to
    return the parsed dict; upstream then sees selections=[] and the selection gate stays
    the honest arbiter. This test pins that we did not silently change Shape A semantics."""
    rubric_only = _LIVE_DUAL_OBJECT_SELECTOR_RESPONSE.split("\n\n", 1)[0]
    doc = _parse_selections(rubric_only)
    assert isinstance(doc, dict)
    assert "selections" not in doc
    assert doc["score_scale"] == "0_to_5"


def test_parse_selections_fails_closed_on_unusable_text() -> None:
    assert _parse_selections("") is None
    assert _parse_selections("I cannot evaluate this pool.") is None
    assert _parse_selections("{not json at all") is None


def test_pool_selector_system_prompt_is_selection_schema_not_rubric() -> None:
    """Root-cause guard: the selector call must never re-anchor on the X1D rubric schema."""
    import inspect

    assert '"selections"' in POOL_SELECTOR_SYSTEM_PROMPT
    assert '"pool_summary"' in POOL_SELECTOR_SYSTEM_PROMPT
    for rubric_token in ("score_scale", "dimension_verdicts"):
        # Named only as forbidden output, never as the mandated shape.
        assert f"no {rubric_token}" in POOL_SELECTOR_SYSTEM_PROMPT
    src = inspect.getsource(_call_anthropic_pool_selector)
    assert "POOL_SELECTOR_SYSTEM_PROMPT" in src
    assert "build_x1d_judge_system_prompt" not in src
    assert "apply_anthropic_adaptive_thinking_config" in src
    assert "Pool selector returned empty text" in src
