"""A pool selection no model made is recorded as skipped, and every reader treats it as skipped.

Run 44 wrote ``MODEL_BACKED_PASS`` with a model name for five lanes whose selector never ran (one candidate
each, 0.0 s). These tests drive the producer without any model call and then each reader of its artifacts.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from apps_rg.l2_recipe.attempt_witness import build_runtime_execution_witness
from apps_rg.runtime import full_run_section_status, output_bisect, x1d_lane_judge_diagnostics
from apps_rg.runtime.contracts.selector_skip_contract import (
    SELECTOR_NO_VERDICT,
    SELECTOR_SKIPPED,
    SKIP_MOCKED_MODE,
    SKIP_NO_RECEIPT,
    SKIP_REHYDRATED_TEXT,
    SKIP_SELECTOR_CALL_FAILED,
    SKIP_SELECTOR_UNAVAILABLE,
    SKIP_SINGLE_CANDIDATE,
    is_skipped_selection_row,
    judge_row_key,
    judge_row_verdict,
    selector_skip_receipt,
)
from apps_rg.runtime.exit.ibm_bullets_x3 import aggregate_x3
from apps_rg.runtime.internal.generated_lane_rollup import _judge_triple
from apps_rg.runtime.judges import bullet_pool_claude_selector as selector
from apps_rg.runtime.judges.v3_section_judge import JudgeOutput
from apps_rg.runtime.outputs.judge_parsers import _normalize_judge_record
from apps_rg.runtime.reasoning.bullet_lane_self_consistency import SelfConsistencyPath
from apps_rg.runtime.reasoning.bullet_pool_reselection import load_pool_alternates
from apps_rg.runtime.reasoning.bullet_pool_sync_helpers import apply_selector_mean_and_min_scores
from apps_rg.runtime.reasoning.employment_bullet_pool import (
    competencies_pool_x1d_judge_rows,
    employment_pool_x1d_judge_rows,
    evaluate_employment_selection_quality,
)
from apps_rg.runtime.section_judge_policy import REQUIRED_JUDGE_PROVIDER_KEYS
from apps_rg.runtime.sections.ibm_bullets.frozen_allocation import (
    reconcile_ibm_frozen_materialized_selection_gate,
)
from apps_rg.runtime.shadow.l6_handoff_packet import summarize_x1d
from apps_rg.runtime.spine.exit_artifacts import build_section_exit_x1_result
from tools.audit_model_provenance import audit_run_provenance

LANE = "ibm_bullets"
SLOT = "bul_ibm_001"
TEXT = (
    "Architected automated DevSecOps release pipelines and Kubernetes governance controls across "
    "regulated banking cloud platforms, accelerating enterprise deployment velocity by 30%."
)
RECEIPT = "bullet_pool_claude_selector_judge.json"
TIMING = "bullet_pool_claude_selector_timing.json"


@pytest.fixture(autouse=True)
def _no_selector_call(monkeypatch: pytest.MonkeyPatch) -> None:
    """No test here may reach a CLI: a call fails the test unless the test replaces it."""

    def _boom(*_a: Any, **_k: Any) -> Any:
        raise AssertionError("the selector must not be called")

    monkeypatch.setattr(selector, "_call_anthropic_pool_selector", _boom)
    monkeypatch.setattr(selector, "_call_openai_pool_selector", _boom)
    monkeypatch.delenv("APPS_RG_ALLOW_SINGLE_PATH_SELECTOR_BYPASS", raising=False)
    monkeypatch.delenv("APPS_RG_PRODUCTION_RUN", raising=False)


def _path(index: int) -> SelfConsistencyPath:
    bullet = {"bullet_id": SLOT, "bullet_text": TEXT, "source_fact_ids": [SLOT]}
    parsed = {"bullets": [bullet], "claim_ledger": [{"claim_text": TEXT, "source_fact_ids": [SLOT]}]}
    return SelfConsistencyPath(
        path_index=index,
        temperature=0.35,
        runtime_generation_status="REAL_LLM",
        raw_output=json.dumps(parsed),
        parsed=parsed,
        parse_error="",
        provider_result=None,
    )


def _select(tmp_path: Path, *, paths: int = 1, mode: str = "blocked_if_unavailable") -> selector.PoolSelectionResult:
    return selector.run_claude_bullet_pool_selection(
        section_id=LANE,
        slot_kind="bullets",
        paths=[_path(i) for i in range(paths)],
        required_bullet_ids=(SLOT,),
        targeting_context={"frozen_allocation_materialized": True, "allowed_fact_ids": [SLOT]},
        artifact_dir=tmp_path,
        mode=mode,
    )


def _read(path: Path) -> dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8"))


def _write(path: Path, doc: Any) -> None:
    path.write_text(json.dumps(doc), encoding="utf-8")


def _assert_claims_nothing(row: dict[str, Any]) -> None:
    """No model, provider, score or verdict anywhere in the row."""
    assert not row.get("model_name") and not row.get("model_actual") and not row.get("model_requested")
    assert not row.get("provider_name") and not row.get("provider_key")
    assert row.get("pass") is None and "pass_" not in row
    assert row.get("score") is None and row.get("normalized_score") is None
    assert "MODEL_BACKED" not in json.dumps(row)


def _cli(monkeypatch: pytest.MonkeyPatch, reason: str) -> None:
    from apps_rg.runtime.providers import ide_cli_generation

    monkeypatch.setattr(ide_cli_generation, "ide_cli_generation_unavailable_reason", lambda *_a, **_k: reason)
    monkeypatch.setattr(ide_cli_generation, "uses_ide_cli_generation", lambda **_k: True)
    monkeypatch.setattr(ide_cli_generation, "uses_cli_drafting", lambda **_k: False)


def _proof_judge(provider_key: str, *, passed: bool = True) -> dict[str, Any]:
    return {
        "judge_id": f"x1d_{provider_key}_{LANE}",
        "provider_name": provider_key,
        "provider_key": provider_key,
        "evaluator_mode": "MODEL_BACKED",
        "provider_status": "MODEL_BACKED_PASS" if passed else "MODEL_BACKED_FAIL",
        "model_name": "judge-model",
        "pass": passed,
        "score": 0.9 if passed else 0.4,
        "threshold": 0.8,
        "normalized_score": 0.9 if passed else 0.4,
        "normalized_threshold": 0.8,
        "decisive_failure": not passed,
        "advisory_only": False,
        "proof_eligible_judge": True,
    }


def _skipped_row() -> dict[str, Any]:
    return selector_skip_receipt(
        section_id=LANE,
        judge_role="employment_bullet_pool_selector",
        reason=SKIP_SINGLE_CANDIDATE,
        candidate_paths=1,
    )


# ------------------------------------------------------------------ the producer


@pytest.mark.parametrize(
    ("paths", "mode", "cli_reason", "reason"),
    [
        (1, "blocked_if_unavailable", None, SKIP_SINGLE_CANDIDATE),
        (1, "mocked", None, SKIP_MOCKED_MODE),
        (2, "mocked", None, SKIP_MOCKED_MODE),
        (2, "blocked_if_unavailable", "not signed in", SKIP_SELECTOR_UNAVAILABLE),
    ],
)
def test_a_selection_without_a_call_records_a_skip_and_names_no_model(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    paths: int,
    mode: str,
    cli_reason: str | None,
    reason: str,
) -> None:
    if cli_reason is not None:
        _cli(monkeypatch, cli_reason)
    result = _select(tmp_path, paths=paths, mode=mode)

    assert result.judge_output is None
    receipt = _read(tmp_path / RECEIPT)
    assert receipt == result.selector_skip
    assert receipt["selection_status"] == "skipped"
    assert receipt["provider_status"] == receipt["evaluator_mode"] == SELECTOR_SKIPPED
    assert receipt["skip_reason"] == reason
    assert "no model call" in receipt["skip_reason_text"]
    assert receipt["candidate_paths"] == paths
    assert receipt["skip_detail"] == (cli_reason or "")
    _assert_claims_nothing(receipt)

    timing = _read(tmp_path / TIMING)
    assert timing["model_called"] is False and timing["skip_reason"] == reason

    (row,) = result.selections
    assert is_skipped_selection_row(row) and row["skip_reason"] == reason
    assert row["score"] is None and row["passes"] is None
    assert result.merged_parsed["bullets"][0]["bullet_text"] == TEXT


def test_a_skip_replaces_the_receipt_of_an_earlier_round(tmp_path: Path) -> None:
    _write(tmp_path / RECEIPT, {"provider_status": "MODEL_BACKED_PASS", "model_name": "older-round", "pass": True})
    _select(tmp_path)
    _assert_claims_nothing(_read(tmp_path / RECEIPT))


def test_a_failed_call_keeps_its_own_receipt_and_scores_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _cli(monkeypatch, "")
    blocked = JudgeOutput(
        judge_id="x1d_pool_selector",
        provider_name="Selector",
        provider_key="selector",
        evaluator_mode="BLOCKED_SELECTOR_TIMEOUT",
        provider_status="BLOCKED_SELECTOR_TIMEOUT",
        model_name="asked-model",
        provider_available=False,
        provider_blocked=True,
        exact_provider_error="timed out",
        pass_=False,
    )
    monkeypatch.setattr(selector, "_call_anthropic_pool_selector", lambda **_k: (blocked, None))
    monkeypatch.setattr(selector, "_call_openai_pool_selector", lambda **_k: (blocked, None))
    result = _select(tmp_path, paths=2)

    assert result.judge_output is blocked and result.selector_skip is None
    (slot,) = result.selections
    assert slot["skip_reason"] == SKIP_SELECTOR_CALL_FAILED and slot["score"] is None

    _write(tmp_path / "bullet_pool_selection.json", {"selections": result.selections})
    (row,) = employment_pool_x1d_judge_rows(
        artifact_dir=tmp_path, section_id=LANE, gen_meta={"selection_gate": {"ok": True}}
    )
    assert judge_row_verdict(row) == "NO_VERDICT"
    assert row["provider_status"] == row["evaluator_mode"] == SELECTOR_NO_VERDICT
    assert row["selector_call_status"] == "BLOCKED_SELECTOR_TIMEOUT"
    assert row["model_name"] == "asked-model" and row["exact_provider_error"] == "timed out"
    assert row["pass"] is None and row["score"] is None and row["decisive_failure"] is False


# ------------------------------------------------------------------ the selector's X1D row and gate


def test_x1d_row_of_a_skipped_selection_is_a_skip(tmp_path: Path) -> None:
    result = _select(tmp_path)
    _write(tmp_path / "bullet_pool_selection.json", {"selections": result.selections})
    (row,) = employment_pool_x1d_judge_rows(
        artifact_dir=tmp_path,
        section_id=LANE,
        gen_meta={"selection_gate": {"ok": True}, "selection_mode": result.selection_mode},
    )
    _assert_claims_nothing(row)
    assert judge_row_verdict(row) == "SKIPPED"
    assert row["advisory_only"] is True and row["proof_eligible_judge"] is False
    assert row["selection_gate_ok"] is True
    assert "single candidate, no model call" in row["findings"][0]


@pytest.mark.parametrize("builder", [employment_pool_x1d_judge_rows, competencies_pool_x1d_judge_rows])
def test_x1d_row_without_a_receipt_never_reads_a_pass_off_the_routing_pin(tmp_path: Path, builder: Any) -> None:
    _write(
        tmp_path / "bullet_pool_selection.json",
        {"selections": [{"bullet_id": SLOT, "category_label": "c", "path_index": 0, "score": 1.0, "passes": True}]},
    )
    (row,) = builder(artifact_dir=tmp_path, section_id=LANE, gen_meta={"selection_gate": {"ok": True}})
    _assert_claims_nothing(row)
    assert row["skip_reason"] == SKIP_NO_RECEIPT


def test_x1d_row_of_a_real_call_keeps_the_receipts_model_and_verdict(tmp_path: Path) -> None:
    _write(
        tmp_path / RECEIPT,
        {"evaluator_mode": "MODEL_BACKED", "provider_status": "MODEL_BACKED_PASS", "model_name": "answered", "pass": True},
    )
    _write(
        tmp_path / "bullet_pool_selection.json",
        {"selections": [{"bullet_id": SLOT, "path_index": 0, "score": 0.9, "passes": True}]},
    )
    (row,) = employment_pool_x1d_judge_rows(
        artifact_dir=tmp_path, section_id=LANE, gen_meta={"selection_gate": {"ok": True}}
    )
    assert (row["provider_status"], row["model_name"], row["pass"], row["score"]) == (
        "MODEL_BACKED_PASS",
        "answered",
        True,
        0.9,
    )


def test_the_lane_gate_fills_a_skipped_slot_without_calling_it_passing(tmp_path: Path) -> None:
    result = _select(tmp_path)
    gate = evaluate_employment_selection_quality(
        section_lane=LANE,
        required_bullet_ids=(SLOT,),
        selections=result.selections,
        merged_parsed=result.merged_parsed,
    )
    assert gate.ok is True
    assert gate.slots_selector_skipped == (SLOT,)
    assert gate.slots_passing == ()


def test_reselection_never_picks_a_slot_by_a_selector_score_that_does_not_exist(tmp_path: Path) -> None:
    result = _select(tmp_path)
    scored = {"bullet_id": "bul_ibm_002", "path_index": 0, "score": 0.7, "passes": True}
    _write(tmp_path / "bullet_pool_selection.json", {"selections": [*result.selections, scored]})
    pool = load_pool_alternates(tmp_path, required_bullet_ids=(SLOT, "bul_ibm_002"))
    assert pool.selection_scores_by_slot == {"bul_ibm_002": 0.7}


def test_skipped_rows_count_in_no_mean_or_minimum() -> None:
    row: dict[str, Any] = {}
    skipped = {"selection_status": "skipped", "score": 1.0, "passes": True}
    apply_selector_mean_and_min_scores(row, [skipped, {"score": 0.8, "passes": True}])
    assert row["score"] == 0.8 and row["min_slot_score"] == 0.8
    apply_selector_mean_and_min_scores(row, [skipped])
    assert row["score"] is None


def test_restored_ibm_text_loses_the_rejected_texts_score_instead_of_gaining_a_pass(tmp_path: Path) -> None:
    _write(
        tmp_path / "bullet_pool_selection.json",
        {"selections": [{"bullet_id": SLOT, "path_index": 0, "score": 0.31, "passes": False}]},
    )
    gate = reconcile_ibm_frozen_materialized_selection_gate(
        artifact_dir=tmp_path,
        parsed={
            "bullets": [{"bullet_id": SLOT, "bullet_text": TEXT, "source_fact_ids": [SLOT]}],
            "frozen_allocation_rehydrated_bullet_ids": [SLOT],
        },
        gen_meta={},
        active_bullet_ids=(SLOT,),
    )
    (row,) = _read(tmp_path / "bullet_pool_selection.json")["selections"]
    assert row["skip_reason"] == SKIP_REHYDRATED_TEXT
    assert row["score"] is None and row["passes"] is None
    assert row["replaced_text_selector_score"] == 0.31 and row["replaced_text_selector_passes"] is False
    assert gate is not None and gate["slots_passing"] in ((), [])


# ------------------------------------------------------------------ every reader


def test_x3_and_the_attempt_witness_never_count_a_skipped_selector(tmp_path: Path) -> None:
    judges = [_proof_judge(key) for key in REQUIRED_JUDGE_PROVIDER_KEYS]
    kwargs: dict[str, Any] = dict(
        runtime_generation_status="REAL_LLM",
        x2_gates=[],
        product_quality_status="PASS",
        resume_display_text=TEXT,
        claim_ledger=[],
    )
    without = aggregate_x3(x1d_judges=judges, **kwargs).to_dict()
    with_skip = aggregate_x3(x1d_judges=[*judges, _skipped_row()], **kwargs).to_dict()
    assert with_skip == without
    alone = aggregate_x3(x1d_judges=[_skipped_row()], **kwargs).to_dict()
    assert alone["x3_code"] != "X3_ALLOW"

    _write(tmp_path / RECEIPT, _skipped_row())
    witness = build_runtime_execution_witness(artifact_dir=tmp_path, step_results=[], context={})
    assert "selector" not in json.dumps(witness).lower()


def test_exit_rollup_counts_a_skipped_selector_apart_from_the_judges(tmp_path: Path) -> None:
    path = tmp_path / "x1d_llm_judge_outputs.json"
    _write(path, {"judges": [_proof_judge("slot1_judge"), _skipped_row()]})
    result = build_section_exit_x1_result(section_id=LANE, artifact_dir=tmp_path)
    assert (result["judge_count"], result["blocked_judge_count"]) == (1, 0)
    assert result["selector_without_verdict_count"] == 1 and result["checkout_status"] == "PASS"

    _write(path, {"judges": [_skipped_row()]})
    result = build_section_exit_x1_result(section_id=LANE, artifact_dir=tmp_path)
    assert result["judge_count"] == 0 and result["checkout_status"] == "UNKNOWN"


def test_reports_print_the_skip_and_its_reason(tmp_path: Path) -> None:
    _write(tmp_path / "x1d_llm_judge_outputs.json", {"judges": [_skipped_row()]})
    details = full_run_section_status._lane_judge_details(tmp_path)
    summary = full_run_section_status._judge_summary([dict(row) for row in details])
    assert "SKIPPED (single candidate, no model call)" in summary
    assert "PASS" not in summary and "FAIL" not in summary
    assert judge_row_verdict(_normalize_judge_record(_skipped_row())) == "SKIPPED"


def test_a_selector_row_never_replaces_the_judge_that_shares_its_provider_label() -> None:
    """Appended last under a judge's provider key, the selector's pass used to hide that judge's failure."""
    key = REQUIRED_JUDGE_PROVIDER_KEYS[0]
    judge = _proof_judge(key, passed=False)
    advisory = {
        **_proof_judge(key),
        "judge_id": "x1d_pool_selector",
        "judge_role": "employment_bullet_pool_selector",
        "advisory_only": True,
    }
    rows = [judge, advisory]
    assert _judge_triple(rows)[key] == _judge_triple([judge])[key]
    assert x1d_lane_judge_diagnostics._judge_blob_by_key(rows) == {key: judge}
    assert judge_row_key(judge) == key and judge_row_key(advisory) == "x1d_pool_selector"

    summary = summarize_x1d({"judges": [judge, {**advisory, "provider_blocked": True}, _skipped_row()]})
    assert summary["judge_provider_statuses"][key] == "MODEL_BACKED_FAIL"
    assert summary["judge_scores"][key] == 0.4
    assert summary["blocked_judges"] == []
    assert summary["decisive_failures"] == [judge["judge_id"]]


def test_run_comparison_lists_the_selector_apart_and_prints_its_skip(tmp_path: Path) -> None:
    lanes = {}
    for name in ("prior", "current"):
        lane = tmp_path / name
        lane.mkdir()
        _write(lane / "x1d_llm_judge_outputs.json", {"judges": [_proof_judge("slot1_judge"), _skipped_row()]})
        lanes[name] = lane
    matrix = json.dumps(output_bisect._judge_matrix(lanes["prior"], lanes["current"]))
    assert "SKIPPED" in matrix and "slot1_judge" in matrix
    assert "None/None FAIL" not in matrix


# ------------------------------------------------------------------ the provenance audit


def _audit_codes(run: Path) -> list[str]:
    return [v["code"] for v in audit_run_provenance(run)["violations"]]


def test_provenance_audit_flags_a_verdict_for_a_call_nobody_made(tmp_path: Path) -> None:
    """The first case is what run 44 left on disk: a pass, a model, and a timing receipt that shows no call."""
    code = "SELECTOR_VERDICT_WITHOUT_CALL"
    lane = tmp_path / LANE
    lane.mkdir()
    _write(lane / RECEIPT, {"provider_status": "MODEL_BACKED_PASS", "model_name": "m", "pass": True})
    _write(lane / TIMING, {"passthrough": True, "elapsed_s": 0.0})
    assert code in _audit_codes(tmp_path)

    _write(lane / RECEIPT, {**_skipped_row(), "model_name": "m"})
    (lane / TIMING).unlink()
    assert code in _audit_codes(tmp_path)

    _select(lane)
    assert code not in _audit_codes(tmp_path)

    _write(lane / "x1d_llm_judge_outputs.json", {"judges": [{**_skipped_row(), "pass": True}]})
    assert code in _audit_codes(tmp_path)
