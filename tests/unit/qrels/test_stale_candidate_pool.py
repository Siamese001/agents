"""The candidate pools are local, untracked files, so an old one can outlive the tracked files built from it.

These tests use a pool rebuilt from the tracked ground truth, so they do not depend on the pool files on this machine.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
import shutil
from typing import Any

import pytest

from ops_scripts import build_qrels_benchmark as builder
from ops_scripts import qrels_batch_runner as runner
from tools.audit_qrels_coverage import audit_pool_coverage, audit_qrels_coverage

QRELS_DIR = Path(__file__).resolve().parents[3] / "data" / "qrels"
GROUND_TRUTH = "qrels_independent_ground_truth.v1.json"
QUEUE = "hitl_qrels_queue.v1.json"
TRACKED = (
    GROUND_TRUTH,
    QUEUE,
    "resume_hitl_qrels_queue.v1.json",
    "qrels_human_label_ledger.v1.json",
    "resume_qrels_human_label_ledger.v1.json",
    "qrels_partitions.v1.json",
    "qrels_weight_calibration_results.v1.json",
)


def _load(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def _matching_pool() -> dict[str, Any]:
    queries = [
        {**q, "candidates": q["judged_candidates"], "candidate_count": len(q["judged_candidates"]), "reserve_candidates": []}
        for q in _load(QRELS_DIR / GROUND_TRUTH)["evaluated_queries"]
    ]
    return {
        "corpus_digest": "rebuilt",
        "surface": "multi_surface",
        "total_queries": len(queries),
        "total_candidates": sum(q["candidate_count"] for q in queries),
        "queries": queries,
    }


def _drop(pool: dict[str, Any], query_id: str, record_id: str) -> dict[str, Any]:
    return {
        **pool,
        "queries": [
            {**q, "candidates": [c for c in q["candidates"] if c["record_id"] != record_id]} if q["query_id"] == query_id else q
            for q in pool["queries"]
        ],
    }


def _digests(root: Path) -> dict[str, str]:
    return {str(p.relative_to(root)): hashlib.sha256(p.read_bytes()).hexdigest() for p in root.rglob("*") if p.is_file()}


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    qdir = tmp_path / "data" / "qrels"
    qdir.mkdir(parents=True)
    for name in TRACKED:
        shutil.copyfile(QRELS_DIR / name, qdir / name)
    return tmp_path


def _use_pool(monkeypatch: pytest.MonkeyPatch, pool: dict[str, Any]) -> None:
    run = builder._PooledGraph("rebuilt", {}, [], {}, {}, pool["queries"], pool)
    monkeypatch.setattr(builder, "_pool_current_career_graph", lambda _root: run)


def test_a_complete_pool_covers_the_ground_truth_and_the_queue() -> None:
    judged = _load(QRELS_DIR / GROUND_TRUTH)["evaluated_queries"]
    report = audit_pool_coverage(_matching_pool(), evaluated_queries=judged, queue=_load(QRELS_DIR / QUEUE))
    assert report["failures"] == []
    assert report["ground_truth_records"]["checked"] == sum(len(q["judged_candidates"]) for q in judged) > 9000
    assert report["queue_passages"]["checked"] == 200


def test_reserve_passages_count_for_the_queue_but_not_for_the_ground_truth() -> None:
    """Judged records are copied from `candidates`; a record that slipped to the reserve list means another build."""
    row = [{"query_id": "q1", "judged_candidates": [{"record_id": "r1"}], "candidates": [{"record_id": "r1"}]}]
    pool = {"queries": [{"query_id": "q1", "candidates": [], "reserve_candidates": [{"record_id": "r1"}]}]}
    assert audit_pool_coverage(pool, queue=row)["failures"] == []
    assert audit_pool_coverage(pool, evaluated_queries=row)["failures"] == ["candidate_pool_stale:ground_truth_records_missing=1/1"]
    # The same record under another question does not count.
    other = {"queries": [{"query_id": "q2", "candidates": [{"record_id": "r1"}]}]}
    assert audit_pool_coverage(other, queue=row)["failures"] == ["candidate_pool_stale:queue_passages_missing=1/1"]


@pytest.mark.parametrize("pool", [{}, {"queries": None}, {"queries": []}, []])
def test_a_pool_without_questions_never_reads_as_covering_anything(pool: Any) -> None:
    row = [{"query_id": "q1", "judged_candidates": [{"record_id": "r1"}]}]
    assert audit_pool_coverage(pool, evaluated_queries=row)["failures"] == ["candidate_pool_stale:ground_truth_records_missing=1/1"]


def test_the_audit_rejects_a_pool_missing_one_record_with_or_without_a_queue(repo: Path) -> None:
    qdir = repo / "data" / "qrels"
    pool_path = repo / "pool.json"

    def _stale_failures(pool: dict[str, Any], queue_path: Path | None) -> tuple[str, list[str], dict[str, Any]]:
        pool_path.write_text(json.dumps(pool), encoding="utf-8")
        report = audit_qrels_coverage(
            qdir / "qrels_partitions.v1.json", qdir / GROUND_TRUTH, pool_path, queue_path=queue_path
        )
        return report["gate_status"], [f for f in report["failures"] if f.startswith("candidate_pool_stale:")], report

    page = _load(qdir / QUEUE)[0]
    full = _matching_pool()
    stale = _drop(full, page["query_id"], page["candidates"][0]["record_id"])
    judged = full["total_candidates"]

    status, failures, report = _stale_failures(full, qdir / QUEUE)
    assert (status, failures) == ("PASS", []), report["failures"]
    assert "pool_coverage" in report["queue_checks"]["checks_run"]

    ground_truth_failure = f"candidate_pool_stale:ground_truth_records_missing=1/{judged}"
    assert _stale_failures(stale, None)[:2] == ("FAIL", [ground_truth_failure])
    status, failures, report = _stale_failures(stale, qdir / QUEUE)
    assert status == "FAIL"
    assert sorted(failures) == [ground_truth_failure, "candidate_pool_stale:queue_passages_missing=1/200"]
    # A stale pool is a real defect, so it can never be parked as a mere shortage of labels.
    assert set(failures) <= set(report["label_gap"]["other_failures"])


def test_finalize_refuses_a_stale_pool_and_changes_no_file(repo: Path) -> None:
    qdir = repo / "data" / "qrels"
    page = _load(qdir / QUEUE)[0]
    stale = _drop(_matching_pool(), page["query_id"], page["candidates"][0]["record_id"])
    (qdir / builder.POOL_FILENAMES[0]).write_text(json.dumps(stale), encoding="utf-8")
    before = _digests(repo)
    with pytest.raises(ValueError, match=r"QRELS_STALE_CANDIDATE_POOL: .*queue_passages_missing=1/200"):
        runner.finalize_wave2_and_wave3(repo)
    assert _digests(repo) == before


def test_finalize_refuses_a_pool_that_would_drop_a_human_grade(repo: Path) -> None:
    """The passage is not on the queue, so only the grade already in the ground truth can reveal the loss."""
    qdir = repo / "data" / "qrels"
    on_queue = {(q["query_id"], c["record_id"]) for q in _load(qdir / QUEUE) for c in q["candidates"]}
    graded = {
        (q["query_id"], c["record_id"])
        for q in _load(qdir / GROUND_TRUTH)["evaluated_queries"]
        for c in q["judged_candidates"]
        if c["grade_source"] == "human_gold_blind_panel"
    }
    query_id, record_id = sorted(graded - on_queue)[0]
    (qdir / builder.POOL_FILENAMES[0]).write_text(json.dumps(_drop(_matching_pool(), query_id, record_id)), encoding="utf-8")
    before = _digests(repo)
    with pytest.raises(ValueError, match=rf"ground_truth_records_missing=1/{len(graded)}"):
        runner.finalize_wave2_and_wave3(repo)
    assert _digests(repo) == before


def test_finalize_goes_on_past_the_check_with_a_matching_pool(repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    class _PastTheCheck(Exception):
        pass

    def _stop() -> str:
        raise _PastTheCheck

    (repo / "data" / "qrels" / builder.POOL_FILENAMES[0]).write_text(json.dumps(_matching_pool()), encoding="utf-8")
    monkeypatch.setattr(runner, "compute_grader_source_sha256", _stop)
    with pytest.raises(_PastTheCheck):
        runner.finalize_wave2_and_wave3(repo)


def test_pool_only_mode_writes_the_two_pools_and_nothing_else(repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _use_pool(monkeypatch, _matching_pool())
    before = _digests(repo)
    receipt = builder.refresh_candidate_pools(repo)
    after = _digests(repo)

    pools = {f"data/qrels/{name}" for name in builder.POOL_FILENAMES}
    assert set(after) - set(before) == pools
    assert {k: v for k, v in after.items() if k not in pools} == before
    assert {f"data/qrels/{k}": v for k, v in receipt["pools_written"].items()} == {k: after[k] for k in pools}
    assert all(check["leverage_gates"]["passed"] for check in receipt["checks"].values())
    resume = _load(repo / "data" / "qrels" / builder.POOL_FILENAMES[1])
    assert {q["surface"] for q in resume["queries"]} == {"resume_graph_engine"}
    assert resume["total_queries"] == len(resume["queries"]) < receipt["total_queries"]


@pytest.mark.parametrize("defect", ["missing_passage", "leverage_gate"])
def test_pool_only_mode_keeps_the_old_pools_when_a_check_fails(
    repo: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], defect: str
) -> None:
    qdir = repo / "data" / "qrels"
    for name in builder.POOL_FILENAMES:
        (qdir / name).write_text("old pool", encoding="utf-8")
    pool = _matching_pool()
    if defect == "missing_passage":
        # On the resume queue only, so the first pool has already passed when the second one is refused.
        main_pairs = {(q["query_id"], c["record_id"]) for q in _load(qdir / QUEUE) for c in q["candidates"]}
        resume_queue = _load(qdir / "resume_hitl_qrels_queue.v1.json")
        pairs = [(q["query_id"], c["record_id"]) for q in resume_queue for c in q["candidates"]]
        query_id, record_id = next(p for p in pairs if p not in main_pairs)
        pool = _drop(pool, query_id, record_id)
        expected = "QRELS_POOL_DOES_NOT_MATCH_COMMITTED_FILES"
    else:
        # Every record is present but ranked far down, so no weighting ever brings it into view.
        ranks = ("dense_rank", "sparse_rank", "colbert_rank", "bm25_rank")
        low_ids = {(q["query_id"], c["record_id"]) for q in _load(qdir / QUEUE) for c in q["candidates"]}
        for q in pool["queries"]:
            q["candidates"] = [
                {**c, **dict.fromkeys(ranks, 900)} if (q["query_id"], c["record_id"]) in low_ids else c for c in q["candidates"]
            ]
        expected = "QRELS_LEVERAGE_GATE_VIOLATION"
    _use_pool(monkeypatch, pool)
    before = _digests(repo)
    with pytest.raises(ValueError, match=expected):
        builder.refresh_candidate_pools(repo)
    assert _digests(repo) == before

    monkeypatch.setattr(builder, "REPO_ROOT", repo)
    monkeypatch.setattr(builder.sys, "argv", ["build_qrels_benchmark.py", "--pools-only"])
    assert builder.main() == 1
    printed = json.loads(capsys.readouterr().out)
    assert (printed["status"], printed["pools_written"]) == ("FAIL", {})
    assert expected in printed["reason"]
    assert _digests(repo) == before
