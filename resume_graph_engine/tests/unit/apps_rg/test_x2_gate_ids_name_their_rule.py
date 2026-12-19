"""ADV4-2 / ADV1-5: X2 gate ids name their rule, not a stale value, and each gate is emitted once.

Pins: the IBM bullet-count gate was emitted twice (``x2_ibm_bullet_count_<n>`` and
``x2_ibm_bullet_count_5``) whenever the allocated count was not 5, so one failure counted as two; the
executive summary and headline ids embedded bands they no longer checked. Saved runs keep the retired
ids, and the model-free preflight reads them through the one alias map in ``contracts/x2_gate_ids``.
"""

from __future__ import annotations

import json
from pathlib import Path

from apps_rg.runtime.contracts.x2_gate_ids import (
    EXEC_SUMMARY_V2_SENTENCE_BAND_GATE_ID,
    EXEC_SUMMARY_V2_VISUAL_CHAR_BAND_GATE_ID,
    HEADLINE_WORD_COUNT_GATE_ID,
    IBM_BULLET_COUNT_GATE_ID,
    RETIRED_GATE_ID_ALIASES,
    UNIFY_BULLET_COUNT_GATE_ID,
    canonical_gate_id,
    canonical_gate_rows,
)
from apps_rg.runtime.model_free_preflight import runner as runner_mod
from apps_rg.runtime.model_free_preflight.contracts import FAIL, PASS, RowSink
from apps_rg.runtime.model_free_preflight.draft_checks import verdict_flips
from apps_rg.runtime.model_free_preflight.writer_contract import check_writer_contract
from apps_rg.runtime.sections.executive_summary_v2 import x2_invariants
from apps_rg.runtime.sections.section_product_shape_ssot import section_product_shape
from apps_rg.runtime.sections.section_x2_x1d_contract import retired_gate_ids_for_section
from apps_rg.runtime.validators import headline_x2
from apps_rg.runtime.validators.ibm_bullets_x2 import run_ibm_bullets_x2_gates

_DIGITS_IN_ID = ("_3_to_4", "_420_to_680", "_10_to_13", "_count_5", "_count_6")


def _ibm_draft(n: int) -> tuple[list[dict], dict]:
    ids = [f"bul_ibm_{i:03d}" for i in range(1, n + 1)]
    bullets = [
        {"bullet_id": bid, "bullet_text": f"Delivered governed platform outcome {i} for regulated clients.", "source_fact_ids": [bid]}
        for i, bid in enumerate(ids, start=1)
    ]
    ledger = [{"claim_text": b["bullet_text"], "source_fact_ids": [b["bullet_id"]]} for b in bullets]
    plan = {"facts": [{"fact_id": bid} for bid in ids]}
    return bullets, {"bullets": bullets, "claim_ledger": ledger, "selected_fact_plan": plan}


def _ibm_gates(n_allocated: int, n_written: int) -> list:
    _, parsed = _ibm_draft(n_allocated)
    written, _ = _ibm_draft(n_written)
    return run_ibm_bullets_x2_gates(
        bullets=written,
        parsed_output=parsed,
        claim_ledger=parsed["claim_ledger"],
        allowed_fact_ids={b["bullet_id"] for b in written},
        jd_text="",
        runtime_generation_status="MOCKED",
        x1d_judges=[],
    )


def test_ibm_bullet_count_is_one_gate_whatever_the_allocated_count() -> None:
    for allocated, written in ((4, 3), (5, 4), (6, 6)):
        count_gates = [g for g in _ibm_gates(allocated, written) if "bullet_count" in g.gate_id]
        assert [g.gate_id for g in count_gates] == [IBM_BULLET_COUNT_GATE_ID]
        [gate] = count_gates
        assert gate.threshold == allocated
        assert gate.pass_ is (written == allocated)


def test_one_ibm_count_failure_counts_once() -> None:
    failed = [g.gate_id for g in _ibm_gates(4, 3) if not g.pass_ and "bullet_count" in g.gate_id]
    assert failed == [IBM_BULLET_COUNT_GATE_ID]


def test_exec_summary_and_headline_ids_carry_no_band_value() -> None:
    gates = x2_invariants.EXEC_SUMMARY_V2_CORE_GATE_IDS
    assert EXEC_SUMMARY_V2_SENTENCE_BAND_GATE_ID in gates
    assert EXEC_SUMMARY_V2_VISUAL_CHAR_BAND_GATE_ID in gates
    for section_id in ("executive_summary", "headline", "ibm_bullets", "unify_bullets"):
        shape = section_product_shape(section_id)
        for gid in (*shape.required_gate_ids, *shape.compile_hints):
            assert not any(token in gid for token in _DIGITS_IN_ID), (section_id, gid)
    assert HEADLINE_WORD_COUNT_GATE_ID in section_product_shape("headline").bounds_gate_ids
    assert UNIFY_BULLET_COUNT_GATE_ID in section_product_shape("unify_bullets").bounds_gate_ids
    assert IBM_BULLET_COUNT_GATE_ID in section_product_shape("ibm_bullets").bounds_gate_ids
    # The headline band the id once claimed (10 to 13) is not the band the gate applies.
    assert (headline_x2.HEADLINE_WORD_MIN, headline_x2.HEADLINE_WORD_MAX) != (10, 13)


def test_retired_ids_map_to_todays_and_are_never_emitted() -> None:
    assert canonical_gate_id("x2_ibm_bullet_count_5") == IBM_BULLET_COUNT_GATE_ID
    assert canonical_gate_id("x2_ibm_bullet_count_4") == IBM_BULLET_COUNT_GATE_ID
    assert canonical_gate_id("x2_unify_bullet_count_6") == UNIFY_BULLET_COUNT_GATE_ID
    assert canonical_gate_id("x2_v2_sentence_band_3_to_4") == EXEC_SUMMARY_V2_SENTENCE_BAND_GATE_ID
    assert canonical_gate_id("x2_headline_word_count_10_to_13") == HEADLINE_WORD_COUNT_GATE_ID
    # Role-episode count ids carry the allocated count and are not retired.
    assert canonical_gate_id("x2_slalom_bullets_bullet_count_4") == "x2_slalom_bullets_bullet_count_4"
    assert canonical_gate_id("x2_overlap_engine") == "x2_overlap_engine"
    for section_id in ("executive_summary", "headline", "ibm_bullets", "unify_bullets"):
        assert set(RETIRED_GATE_ID_ALIASES) <= retired_gate_ids_for_section(section_id)


def test_canonical_rows_keep_one_row_for_a_check_recorded_twice() -> None:
    rows = canonical_gate_rows(
        [
            {"gate_id": "x2_ibm_bullet_count_4", "pass": False, "threshold": 4},
            {"gate_id": "x2_ibm_bullet_count_5", "pass": False, "threshold": 4},
            {"gate_id": "x2_overlap_engine", "pass": True},
        ]
    )
    assert [r["gate_id"] for r in rows] == [IBM_BULLET_COUNT_GATE_ID, "x2_overlap_engine"]


def _write_saved_x2(lane_dir: Path, gates: list[dict]) -> None:
    lane_dir.mkdir(parents=True)
    (lane_dir / "x2_gate_outputs.json").write_text(json.dumps({"gates": gates}), encoding="utf-8")


def test_preflight_reads_a_saved_run_with_retired_ids_as_the_same_gates(tmp_path: Path) -> None:
    """A rejected saved draft that failed the IBM count live (under two retired ids) and fails it today
    (under one id) agrees with its recorded verdict: no FAIL row, no verdict flip, no unreplayed gate."""
    lane_dir = tmp_path / "ibm_bullets"
    _write_saved_x2(
        lane_dir,
        [
            {"gate_id": "x2_ibm_bullet_count_4", "pass": False, "threshold": 4, "failure_reason": "3 of 4"},
            {"gate_id": "x2_ibm_bullet_count_5", "pass": False, "threshold": 4, "failure_reason": "3 of 4"},
            {"gate_id": "x2_headline_word_count_10_to_13", "pass": True},
        ],
    )
    saved = runner_mod._saved_gates(lane_dir)
    assert set(saved) == {IBM_BULLET_COUNT_GATE_ID, HEADLINE_WORD_COUNT_GATE_ID}
    replayed = [
        {"gate_id": IBM_BULLET_COUNT_GATE_ID, "pass": False, "threshold": 4},
        {"gate_id": HEADLINE_WORD_COUNT_GATE_ID, "pass": True},
    ]
    sink = RowSink("run")
    runner_mod.compare_x2(sink, "ibm_bullets", replayed, saved, {}, rejected_draft=True)
    verdict_flips(sink, "ibm_bullets", replayed, saved, {})
    assert [row.status for row in sink.rows] == [PASS, PASS]
    assert not [row for row in sink.rows if row.status == FAIL]


def test_writer_contract_reads_the_count_from_the_rule_named_gate() -> None:
    sink = RowSink("run")
    gates = [{"gate_id": IBM_BULLET_COUNT_GATE_ID, "pass": True, "threshold": 4}]
    check_writer_contract(sink, "ibm_bullets", "Write exactly 5 bullets.", gates)
    ids = {gid for row in sink.rows if row.status == FAIL for gid in row.gate_ids}
    assert "writer_contract:bullet_count:prompt=5:check=4" in ids
