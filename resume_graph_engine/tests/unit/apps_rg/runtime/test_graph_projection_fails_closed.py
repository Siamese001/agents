"""A live run never drafts without the skills graph projection (W5 re-attack ADV5-1).

The model-free preflight already failed on a missing or stale projection, but the live lane turned
the same fault into ``c03_sqlite_attach_status = DEGRADED`` and drafted on
(``enrich_c03_bound_with_sqlite_context``; ``proof_pool_resolver`` only copied the status). Now the
attach raises, and the live pre-drafting plan check stops the run before any model call with a
receipt naming ``graph_projection_missing`` / ``graph_projection_stale``, the gate ids the
preflight's guard row uses, from the same ``model_free_preflight.graph_projection``.
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from apps_rg.runtime.c0.c03_errors import C03GraphProjectionUnavailableError
from apps_rg.runtime.c03_graph_sqlite_context import enrich_c03_bound_with_sqlite_context
from apps_rg.runtime.model_free_preflight.contracts import FAIL, RowSink
from apps_rg.runtime.model_free_preflight.graph_projection import (
    GRAPH_PROJECTION_MISSING_GATE_ID,
    GRAPH_PROJECTION_STALE_GATE_ID,
    graph_projection_fault,
)
from apps_rg.runtime.model_free_preflight.runner import _check_graph_projection as preflight_guard
from apps_rg.runtime.orchestration.pre_drafting_plan_check import (
    PRE_DRAFTING_PLAN_CHECK_FILENAME,
    PreDraftingPlanCheckError,
    enforce_pre_drafting_plan_check,
    run_pre_drafting_plan_check,
)


def test_lane_attach_raises_instead_of_degrading(tmp_path: Path) -> None:
    with pytest.raises(C03GraphProjectionUnavailableError, match="ibm_bullets: the C0.3 skills graph"):
        enrich_c03_bound_with_sqlite_context(
            {"section_id": "ibm_bullets"},
            section_id="ibm_bullets",
            repo_root=tmp_path,
            db_path=tmp_path / "missing.sqlite",
        )


def test_projection_fault_names_missing_and_stale(tmp_path: Path) -> None:
    gate, path, _detail = graph_projection_fault(tmp_path, tmp_path / "missing.sqlite")
    assert gate == GRAPH_PROJECTION_MISSING_GATE_ID and path.name == "missing.sqlite"
    junk = tmp_path / "junk.sqlite"
    junk.write_bytes(b"not a sqlite projection")
    gate, _path, _detail = graph_projection_fault(tmp_path, junk)
    assert gate == GRAPH_PROJECTION_STALE_GATE_ID


_PROJECTION_GATES = {GRAPH_PROJECTION_MISSING_GATE_ID, GRAPH_PROJECTION_STALE_GATE_ID}


def test_live_plan_check_stops_before_drafting_with_a_receipt(tmp_path: Path) -> None:
    # tmp_path is no checkout: its projection is missing or (under the test artifacts root) stale.
    out = tmp_path / "allocation"
    with pytest.raises(PreDraftingPlanCheckError, match="graph_projection_present") as raised:
        enforce_pre_drafting_plan_check({}, output_dir=out, run_id="r1", repo_root=tmp_path)
    receipt = json.loads((out / PRE_DRAFTING_PLAN_CHECK_FILENAME).read_text(encoding="utf-8"))
    assert receipt["verdict"] == FAIL
    assert _PROJECTION_GATES & set(receipt["failing_gate_ids"])
    assert receipt["provider_call_attempted"] is False
    assert raised.value.receipt_path == out / PRE_DRAFTING_PLAN_CHECK_FILENAME


def test_live_check_and_preflight_guard_agree(tmp_path: Path) -> None:
    live = run_pre_drafting_plan_check({}, run_id="r1", repo_root=tmp_path)
    live_row = next(row for row in live["rows"] if row["stage"] == "graph_projection_present")
    sink = RowSink("r1")
    preflight_guard(sink, tmp_path)
    (guard_row,) = sink.rows
    assert live_row["status"] == guard_row.status == FAIL
    assert tuple(live_row["gate_ids"]) == guard_row.gate_ids
    assert set(guard_row.gate_ids) <= _PROJECTION_GATES


def test_plan_check_without_repo_root_keeps_its_plan_only_rows() -> None:
    receipt = run_pre_drafting_plan_check({}, run_id="r1")
    assert all(row["stage"] != "graph_projection_present" for row in receipt["rows"])
