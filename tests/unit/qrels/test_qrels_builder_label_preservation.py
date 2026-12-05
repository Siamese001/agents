"""Builder label-preservation: live ledger is the source of truth and graded slots are pinned verbatim."""

from __future__ import annotations

import json
from pathlib import Path

from ops_scripts.build_qrels_benchmark import (
    _count_ledger_labels,
    _load_prior_human_sources,
    _pin_queue_with_ledger_grades,
)


def _write(path: Path, obj: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(obj), encoding="utf-8")


def test_load_prior_sources_prefers_live_resume_ledger(tmp_path: Path) -> None:
    d = tmp_path / "data/qrels"
    live = {"human_graded_queries": [{"query_id": "q1", "record_grades": {"r1": 2, "r2": 1}}]}
    legacy = {"human_graded_queries": [{"query_id": "q1", "record_grades": {"r1": 2}}]}
    _write(d / "resume_qrels_human_label_ledger.v1.json", live)
    _write(d / "qrels_human_label_ledger.v1.json", legacy)
    _write(d / "resume_hitl_qrels_queue.v1.json", [{"query_id": "q1", "candidates": []}])
    ledger, queue = _load_prior_human_sources(tmp_path)
    assert _count_ledger_labels(ledger) == 2
    assert queue and queue[0]["query_id"] == "q1"


def test_pin_queue_stamps_grades_and_quarantine() -> None:
    queue = [{"query_id": "q1", "candidates": [
        {"slot": "A", "record_id": "r1"}, {"slot": "B", "record_id": "r2"}, {"slot": "C", "record_id": "r3"}]}]
    ledger = {"human_graded_queries": [{
        "query_id": "q1", "record_grades": {"r1": 3}, "quarantined_records": {"r2": "x"},
        "failure_tags": {"r1": "Missing Proof+Role/Era Blur"}}]}
    pinned = _pin_queue_with_ledger_grades(queue, ledger)
    c = {x["record_id"]: x for x in pinned[0]["candidates"]}
    assert c["r1"]["relevance_label"] == 3
    assert c["r1"]["failure_tags"] == ["Missing Proof", "Role/Era Blur"]
    assert c["r2"]["relevance_label"] == "Q"
    assert "relevance_label" not in c["r3"]
    assert "relevance_label" not in queue[0]["candidates"][0]  # input not mutated
