"""A QRELS label shortfall may park a run only when it is the sole failure; missing inputs never read as verified.

Every fixture is built under `tmp_path`; no real label queue or `data/` file is read or written.
"""
from __future__ import annotations

import json
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys
from typing import Any, Callable

import pytest

from apps_eval.qrels.qrels_blind_grader import compute_grader_source_sha256
from apps_eval.qrels.qrels_calibration_stats import (
    compute_cohens_kappa,
    compute_kappa_receipt_hashes,
    compute_quadratic_weighted_kappa,
)
from tools.audit_qrels_coverage import (
    LABEL_SHORTFALL_FAILURE,
    MIN_ANCHORS_FOR_AGREEMENT_VERDICT,
    audit_qrels_coverage,
)
from tools.audit_resume_fact_provenance import audit_fact_provenance
from tools.graph_hygiene_action_contract import FullAuditCheckSpec, load_full_audit_spec
from tools.retrieval_surface_auditor import _probe_fact_provenance_and_qrels_calibration, summarize_pillars
from tools.run_graph_hygiene_full_audit import _classify_check_outcome, _overall_status, _summarize_groups

WORKTREE_ROOT = Path(__file__).resolve().parents[2]
STRICT_200 = {"min_total_human_labels": 200, "min_holdout_passages": 60, "ci95_lower_floor": 0.70}


def _write_qrels_fixture(
    out_dir: Path,
    *,
    human_labels: int,
    leak_dev_topic_into_holdout: bool = False,
    tamper_receipt_hash: bool = False,
    drop_grader_grades: int = 0,
) -> dict[str, Path]:
    """Write a small partitions / ground-truth / pool triple with a correctly hash-bound receipt."""
    out_dir.mkdir(parents=True, exist_ok=True)
    evaluated_queries: list[dict[str, Any]] = []
    for qi in range(50):
        evaluated_queries.append(
            {
                "query_id": f"q{qi:03d}",
                "answerable": qi >= 6,
                "judged_candidates": [
                    {"record_id": f"rec_{qi:03d}_{ci:02d}", "grade": (qi + ci) % 4} for ci in range(20)
                ],
            }
        )
    human = [i % 4 for i in range(human_labels)]
    grader = list(human)
    ck = compute_cohens_kappa(human, grader) if human else 0.0
    qwk = compute_quadratic_weighted_kappa(human, grader) if human else 0.0
    eq_sha, art_sha = compute_kappa_receipt_hashes(evaluated_queries, human, grader, ck, qwk)
    receipt = {
        "external_api_cost_usd": 0.0,
        "grader_source_sha256": compute_grader_source_sha256(),
        "total_human_passage_labels": human_labels,
        "human_gold_grades": human,
        "blind_grader_grades": grader[: len(grader) - drop_grader_grades],
        "cohens_kappa": ck,
        "quadratic_weighted_kappa": qwk,
        "evaluated_queries_sha256": eq_sha,
        "artifact_sha256": ("0" * 64) if tamper_receipt_hash else art_sha,
    }
    holdout_topics = [f"topic_hold_{i}" for i in range(10)]
    if leak_dev_topic_into_holdout:
        holdout_topics.append("topic_dev_0")
    partitions = {
        "topic_assignments": {
            "dev": [f"topic_dev_{i}" for i in range(20)],
            "calibration": [f"topic_cal_{i}" for i in range(10)],
            "final_holdout": holdout_topics,
        },
        "query_partitions": {
            "dev": [f"q{i:03d}" for i in range(0, 30)],
            "calibration": [f"q{i:03d}" for i in range(30, 40)],
            "final_holdout": [f"q{i:03d}" for i in range(40, 50)],
        },
    }
    paths = {
        "partitions": out_dir / "partitions.json",
        "ground_truth": out_dir / "ground_truth.json",
        "pool": out_dir / "pool.json",
    }
    paths["partitions"].write_text(json.dumps(partitions), encoding="utf-8")
    paths["ground_truth"].write_text(
        json.dumps({"corpus_digest": "fixture", "evaluated_queries": evaluated_queries, "kappa_calibration_receipt": receipt}),
        encoding="utf-8",
    )
    # A small clean label queue: two four-passage panels, one surface, no shared wording. The `resume_` name selects the surface.
    paths["queue"] = out_dir / "resume_fixture_queue.json"
    paths["queue"].write_text(
        json.dumps(
            [
                {
                    "qrel_id": f"fixture_q{qi}",
                    "query_id": f"fixture_q{qi}",
                    "query_text": query_text,
                    "surface": "resume_graph_engine",
                    "answerable": True,
                    "target_record_id": None,
                    "candidates": [
                        {"record_id": f"fixture_q{qi}_c{ci}", "core_statement": text, "relevance_label": None}
                        for ci, text in enumerate(texts)
                    ],
                }
                for qi, (query_text, texts) in enumerate(
                    (
                        (
                            "harbor crane scheduling",
                            ["alpha bravo charlie", "delta echo foxtrot", "golf hotel india", "juliet kilo lima"],
                        ),
                        (
                            "orchard irrigation timing",
                            ["mike november oscar", "papa quebec romeo", "sierra tango uniform", "victor whiskey xray"],
                        ),
                    )
                )
            ]
        ),
        encoding="utf-8",
    )
    # The pool lists every judged record and every passage on the queue, as a real pool does.
    pool_queries = [{"query_id": q["query_id"], "candidates": q["judged_candidates"]} for q in evaluated_queries]
    pool_queries += json.loads(paths["queue"].read_text(encoding="utf-8"))
    paths["pool"].write_text(json.dumps({"corpus_digest": "fixture", "queries": pool_queries}), encoding="utf-8")
    return paths


def _audit(paths: dict[str, Path], **overrides: Any) -> dict[str, Any]:
    kwargs: dict[str, Any] = {
        "expected_grader_sha256": compute_grader_source_sha256(),
        "queue_path": paths["queue"],
        **STRICT_200,
        **overrides,
    }
    return audit_qrels_coverage(paths["partitions"], paths["ground_truth"], paths["pool"], **kwargs)


def _rewrite_receipt(paths: dict[str, Path], mutate: Callable[[dict[str, Any], dict[str, Any]], None], *, reseal: bool) -> None:
    """Edit the fixture receipt in place; `reseal` recomputes both hashes so only the edited condition is wrong."""
    gt = json.loads(paths["ground_truth"].read_text(encoding="utf-8"))
    receipt = gt["kappa_calibration_receipt"]
    mutate(receipt, gt)
    if reseal:
        human, grader = receipt["human_gold_grades"], receipt["blind_grader_grades"]
        ck = compute_cohens_kappa(human, grader) if human else 0.0
        qwk = compute_quadratic_weighted_kappa(human, grader) if human else 0.0
        receipt["evaluated_queries_sha256"], receipt["artifact_sha256"] = compute_kappa_receipt_hashes(
            gt["evaluated_queries"], human, grader, ck, qwk
        )
    paths["ground_truth"].write_text(json.dumps(gt), encoding="utf-8")


def _disagree(receipt: dict[str, Any], _gt: dict[str, Any]) -> None:
    receipt["blind_grader_grades"] = [(g + 2) % 4 for g in receipt["human_gold_grades"]]
    receipt["cohens_kappa"] = compute_cohens_kappa(receipt["human_gold_grades"], receipt["blind_grader_grades"])
    receipt["quadratic_weighted_kappa"] = compute_quadratic_weighted_kappa(
        receipt["human_gold_grades"], receipt["blind_grader_grades"]
    )


def _disagree_but_claim_perfect(receipt: dict[str, Any], gt: dict[str, Any]) -> None:
    _disagree(receipt, gt)
    receipt["cohens_kappa"], receipt["quadratic_weighted_kappa"] = 1.0, 1.0


def _grades_all_nine(receipt: dict[str, Any], _gt: dict[str, Any]) -> None:
    count = len(receipt["human_gold_grades"])
    receipt["human_gold_grades"], receipt["blind_grader_grades"] = [9] * count, [9] * count
    receipt["cohens_kappa"], receipt["quadratic_weighted_kappa"] = 1.0, 1.0


def _qrels_check() -> FullAuditCheckSpec:
    spec = load_full_audit_spec(WORKTREE_ROOT)
    return next(c for c in spec.checks if c.id == "qrels_coverage")


def _classify(report: dict[str, Any]) -> tuple[str, dict[str, Any]]:
    return _classify_check_outcome(
        _qrels_check(),
        returncode=0 if report["gate_status"] == "PASS" else 1,
        stdout=json.dumps(report),
        stderr="",
        timed_out=False,
    )


def test_label_short_pool_with_leaked_holdout_topic_fails_and_lists_the_leak(tmp_path: Path) -> None:
    report = _audit(_write_qrels_fixture(tmp_path, human_labels=85, leak_dev_topic_into_holdout=True))
    assert report["family_leakage_audit"]["overlap_dev_holdout"] == ["topic_dev_0"]
    assert LABEL_SHORTFALL_FAILURE in report["failures"]
    assert report["label_gap"]["is_label_shortfall"] is True
    assert report["label_gap"]["is_only_failure"] is False
    assert report["label_gap"]["other_failures"] == ["topic_or_query_partition_leakage"]

    status, details = _classify(report)
    assert status == "FAIL"
    assert details["failures"] == ["topic_or_query_partition_leakage"]
    # The label gap is reported alongside the leak, not instead of it.
    assert details["label_gap"] is True
    assert (details["labels_have"], details["labels_need"]) == (85, 200)

    rows = [{"group": "retrieval_qrels", "status": status, "details": details}]
    group = _summarize_groups(rows, running=False)["retrieval_qrels"]
    assert group["status"] == "FAIL"
    assert group["needs_labels"] == 0
    assert group["qrels_failures"] == ["topic_or_query_partition_leakage"]
    assert (group["label_gap"], group["labels_have"], group["labels_need"]) == (True, 85, 200)


def test_label_short_pool_with_no_other_defect_is_needs_labels(tmp_path: Path) -> None:
    report = _audit(_write_qrels_fixture(tmp_path, human_labels=85))
    assert report["failures"] == [LABEL_SHORTFALL_FAILURE]
    assert report["label_gap"]["is_only_failure"] is True

    status, details = _classify(report)
    assert status == "NEEDS_LABELS"
    assert (details["labels_have"], details["labels_need"]) == (85, 200)
    assert "failures" not in details


def test_full_clean_pool_passes(tmp_path: Path) -> None:
    report = _audit(_write_qrels_fixture(tmp_path, human_labels=200))
    assert report["gate_status"] == "PASS", report["failures"]
    assert report["label_gap"]["is_label_shortfall"] is False
    status, details = _classify(report)
    assert status == "PASS"
    assert details["labels_have"] == 200


def test_receipt_defects_hidden_behind_the_shortfall_verdict_surface_as_failures(tmp_path: Path) -> None:
    tampered = _audit(_write_qrels_fixture(tmp_path / "tamper", human_labels=85, tamper_receipt_hash=True))
    assert "kappa_receipt_hash_tamper_detected" in tampered["failures"]
    assert _classify(tampered)[0] == "FAIL"

    # 200 labels but one grader grade missing: the verifier's reason is the shortfall one, yet no label is short.
    mismatched = _audit(_write_qrels_fixture(tmp_path / "mismatch", human_labels=200, drop_grader_grades=1))
    assert mismatched["kappa_calibration_audit"]["reason"] == "insufficient_or_mismatched_anchor_grades"
    assert mismatched["label_gap"]["is_label_shortfall"] is False
    status, details = _classify(mismatched)
    assert status == "FAIL"
    assert "kappa_receipt_anchor_grade_length_mismatch:200!=199" in details["failures"]


@pytest.mark.parametrize(
    ("case", "labels", "mutate", "reseal", "expected_prefix"),
    [
        # Each case is a short pool with exactly one more thing wrong; none may park as a harmless label gap.
        ("agreement_far_below_floor", 22, _disagree, True, "kappa_receipt_agreement_below_floor:"),
        ("recorded_agreement_contradicts_grades", 22, _disagree_but_claim_perfect, True, "kappa_receipt_recorded_agreement_mismatch:"),
        (
            "zero_anchors_hashes_zeroed",
            0,
            lambda r, _gt: r.update(evaluated_queries_sha256="0" * 64, artifact_sha256="0" * 64),
            False,
            "kappa_receipt_hash_tamper_detected",
        ),
        (
            "zero_anchors_judged_grades_edited_after_sealing",
            0,
            lambda _r, gt: gt["evaluated_queries"][10]["judged_candidates"][0].update(grade=3),
            False,
            "kappa_receipt_hash_tamper_detected",
        ),
        (
            "label_total_disagrees_with_anchor_count",
            22,
            lambda r, _gt: r.update(total_human_passage_labels=5000),
            False,
            "kappa_receipt_label_total_mismatch:5000!=22",
        ),
        ("anchor_grades_outside_0_to_3", 22, _grades_all_nine, True, "kappa_receipt_grade_out_of_range:human=22,grader=22"),
        (
            "anchor_grades_not_integers",
            22,
            lambda r, _gt: r.update(human_gold_grades=["high"] * 22),
            False,
            "kappa_receipt_anchor_grades_not_integers",
        ),
        (
            "label_total_is_text",
            22,
            lambda r, _gt: r.update(total_human_passage_labels="many"),
            False,
            "kappa_receipt_label_total_not_a_count",
        ),
    ],
)
def test_short_pool_with_one_more_receipt_defect_fails_instead_of_parking(
    tmp_path: Path,
    case: str,
    labels: int,
    mutate: Callable[[dict[str, Any], dict[str, Any]], None],
    reseal: bool,
    expected_prefix: str,
) -> None:
    paths = _write_qrels_fixture(tmp_path / case, human_labels=labels)
    # Control: the untouched fixture is a pure label gap, so the defect below is the only thing that changes.
    assert _classify(_audit(paths))[0] == "NEEDS_LABELS"

    _rewrite_receipt(paths, mutate, reseal=reseal)
    report = _audit(paths)
    assert report["gate_status"] == "FAIL"
    assert any(f.startswith(expected_prefix) for f in report["failures"]), report["failures"]
    assert report["label_gap"]["is_only_failure"] is False
    assert any(f.startswith(expected_prefix) for f in report["label_gap"]["other_failures"])

    status, details = _classify(report)
    assert status == "FAIL"
    assert any(f.startswith(expected_prefix) for f in details["failures"])
    # The shortfall is still reported beside the defect.
    assert report["label_gap"]["is_label_shortfall"] is True
    assert LABEL_SHORTFALL_FAILURE in report["failures"]


def test_inflated_label_total_is_not_counted_toward_the_requirement(tmp_path: Path) -> None:
    paths = _write_qrels_fixture(tmp_path, human_labels=22)
    _rewrite_receipt(paths, lambda r, _gt: r.update(total_human_passage_labels=5000), reseal=False)
    gap = _audit(paths)["label_gap"]
    assert (gap["labels_have"], gap["labels_claimed"], gap["anchors_have"]) == (22, 5000, 22)
    assert gap["is_label_shortfall"] is True

    # A recorded 70/30 split is an accounted-for total: 140 calibration labels plus 60 anchors is 200.
    split = _write_qrels_fixture(tmp_path / "split", human_labels=60)
    _rewrite_receipt(
        split, lambda r, _gt: r.update(total_human_passage_labels=200, calibration_70pct_passages=140), reseal=False
    )
    split_report = _audit(split)
    assert split_report["gate_status"] == "PASS", split_report["failures"]
    assert split_report["label_gap"]["labels_have"] == 200


def test_low_agreement_is_a_warning_below_the_anchor_minimum_and_a_failure_from_it(tmp_path: Path) -> None:
    below = MIN_ANCHORS_FOR_AGREEMENT_VERDICT - 1
    few = _write_qrels_fixture(tmp_path / "few", human_labels=below)
    _rewrite_receipt(few, _disagree, reseal=True)
    few_report = _audit(few)
    assert few_report["failures"] == [LABEL_SHORTFALL_FAILURE]
    warning = few_report["label_gap"]["agreement_warning"]
    assert warning["reason"] == "too_few_anchors_for_a_verdict"
    assert (warning["anchors"], warning["min_anchors_for_verdict"]) == (below, MIN_ANCHORS_FOR_AGREEMENT_VERDICT)
    assert warning["cohens_kappa"] < 0.0
    status, details = _classify(few_report)
    assert status == "NEEDS_LABELS"
    # The warning travels with the parked run and into the group summary; it is never dropped.
    assert details["agreement_warning"]["reason"] == "too_few_anchors_for_a_verdict"
    group = _summarize_groups([{"group": "retrieval_qrels", "status": status, "details": details}], running=False)
    assert group["retrieval_qrels"]["agreement_warning"]["anchors"] == below

    enough = _write_qrels_fixture(tmp_path / "enough", human_labels=MIN_ANCHORS_FOR_AGREEMENT_VERDICT)
    _rewrite_receipt(enough, _disagree, reseal=True)
    enough_report = _audit(enough)
    assert any(f.startswith("kappa_receipt_agreement_below_floor:") for f in enough_report["failures"])
    assert enough_report["label_gap"]["agreement_warning"] is None
    assert _classify(enough_report)[0] == "FAIL"

    # Just under the floor with the 95% interval reaching it: sampling noise, so a warning and a label gap.
    def _five_misses_in_thirty(receipt: dict[str, Any], _gt: dict[str, Any]) -> None:
        for idx in range(5):
            receipt["blind_grader_grades"][idx] = (receipt["human_gold_grades"][idx] + 1) % 4
        receipt["cohens_kappa"] = compute_cohens_kappa(receipt["human_gold_grades"], receipt["blind_grader_grades"])
        receipt["quadratic_weighted_kappa"] = compute_quadratic_weighted_kappa(
            receipt["human_gold_grades"], receipt["blind_grader_grades"]
        )

    noisy = _write_qrels_fixture(tmp_path / "noisy", human_labels=30)
    _rewrite_receipt(noisy, _five_misses_in_thirty, reseal=True)
    noisy_report = _audit(noisy)
    noisy_warning = noisy_report["label_gap"]["agreement_warning"]
    assert noisy_warning["reason"] == "within_sampling_noise_of_the_floor"
    assert noisy_warning["cohens_kappa"] < 0.80 <= noisy_warning["kappa_ci95_high"]
    assert noisy_report["failures"] == [LABEL_SHORTFALL_FAILURE]


def test_missing_queue_is_not_checked_and_never_a_pass_or_a_label_gap(tmp_path: Path) -> None:
    absent = tmp_path / "resume_no_such_queue.json"

    full = _write_qrels_fixture(tmp_path / "full", human_labels=200)
    assert _audit(full)["queue_checks"]["checks_run"] == [
        "cross_panel_repeats",
        "family_repeats",
        "surface_isolation",
        "mutual_exclusivity",
        "pool_coverage",
    ]
    full_report = _audit(full, queue_path=absent)
    assert full_report["gate_status"] == "NOT_CHECKED"
    assert full_report["failures"] == ["not_checked:missing_input:queue"]
    assert full_report["missing_inputs"] == [{"input": "queue", "path": str(absent), "reason": "file_missing"}]
    assert full_report["queue_checks"]["status"] == "NOT_CHECKED"
    status, details = _classify(full_report)
    assert status == "NOT_CHECKED"
    assert details["reason"] == "MISSING_INPUT"
    assert details["missing_inputs"][0]["input"] == "queue"

    # Short labels beside an unread queue: the shortfall is not provably the only problem, so no parking.
    short = _write_qrels_fixture(tmp_path / "short", human_labels=85)
    short_report = _audit(short, queue_path=absent)
    assert short_report["label_gap"]["is_label_shortfall"] is True
    assert short_report["label_gap"]["is_only_failure"] is False
    status, details = _classify(short_report)
    assert status == "NOT_CHECKED"
    assert details["label_gap"] is True

    # A real defect outranks the unread queue, which stays listed.
    leaked = _write_qrels_fixture(tmp_path / "leaked", human_labels=85, leak_dev_topic_into_holdout=True)
    status, details = _classify(_audit(leaked, queue_path=absent))
    assert status == "FAIL"
    assert details["failures"] == ["topic_or_query_partition_leakage"]
    assert details["missing_inputs"][0]["input"] == "queue"

    # A caller that never asked for queue checks is recorded as such, not as checked.
    assert _audit(full, queue_path=None)["queue_checks"]["status"] == "NOT_REQUESTED"


def test_a_queue_defect_beside_a_label_shortfall_fails(tmp_path: Path) -> None:
    paths = _write_qrels_fixture(tmp_path, human_labels=85)
    queue = json.loads(paths["queue"].read_text(encoding="utf-8"))
    queue[1]["surface"] = "outreach_engine"
    paths["queue"].write_text(json.dumps(queue), encoding="utf-8")
    report = _audit(paths)
    assert any(f.startswith("surface_isolation_violation:") for f in report["failures"])
    assert _classify(report)[0] == "FAIL"


def test_missing_core_input_is_a_not_checked_report_with_its_own_exit_code(tmp_path: Path) -> None:
    paths = _write_qrels_fixture(tmp_path, human_labels=200)
    paths["pool"].unlink()
    report = _audit(paths)
    assert report["gate_status"] == "NOT_CHECKED"
    assert report["missing_inputs"] == [{"input": "candidate_pool", "path": str(paths["pool"]), "reason": "file_missing"}]
    assert report["label_gap"]["is_only_failure"] is False

    proc = subprocess.run(
        [
            sys.executable,
            str(WORKTREE_ROOT / "tools" / "audit_qrels_coverage.py"),
            "--partitions", str(paths["partitions"]),
            "--ground-truth", str(paths["ground_truth"]),
            "--pool", str(paths["pool"]),
            "--queue", str(paths["queue"]),
            "--strict-200",
        ],
        capture_output=True,
        text=True,
        shell=False,
        timeout=300,
        check=False,
    )
    assert proc.returncode == 3, proc.stderr[-2000:]
    cli_report = json.loads(proc.stdout)
    assert cli_report["gate_status"] == "NOT_CHECKED"
    status, details = _classify_check_outcome(
        _qrels_check(), returncode=proc.returncode, stdout=proc.stdout, stderr=proc.stderr, timed_out=False
    )
    assert (status, details["reason"]) == ("NOT_CHECKED", "MISSING_INPUT")
    assert details["missing_inputs"][0]["input"] == "candidate_pool"


def test_not_checked_outranks_a_label_gap_and_a_failure_outranks_both() -> None:
    def groups(graph: str, qrels: str) -> dict[str, dict[str, Any]]:
        rows = [
            {"id": "fact_provenance", "group": "graph_hygiene", "status": graph, "details": {"missing_inputs": [{"input": "graph_db"}]}},
            {"id": "qrels_coverage", "group": "retrieval_qrels", "status": qrels, "details": {"labels_have": 85}},
        ]
        return _summarize_groups(rows, running=False)

    blocked = groups("NOT_CHECKED", "NEEDS_LABELS")
    assert blocked["graph_hygiene"]["status"] == "NOT_CHECKED"
    assert blocked["graph_hygiene"]["missing_inputs"] == [{"check": "fact_provenance", "input": "graph_db"}]
    assert _overall_status(blocked) == "NOT_CHECKED"
    assert _overall_status(groups("NOT_CHECKED", "PASS")) == "NOT_CHECKED"
    assert _overall_status(groups("NOT_CHECKED", "FAIL")) == "FAIL"
    assert _overall_status(groups("PASS", "NEEDS_LABELS")) == "PASS_WITH_LABEL_GAP"
    assert _overall_status(groups("PASS", "PASS")) == "PASS"

    # A generic check that reports NOT_CHECKED is never a pass, whatever its exit code.
    generic = next(c for c in load_full_audit_spec(WORKTREE_ROOT).checks if c.id == "fact_provenance")
    payload = json.dumps({"status": "NOT_CHECKED", "missing_inputs": [{"input": "graph_db", "path": "/x", "reason": "graph_db_missing"}]})
    for rc in (0, 1, 3):
        status, details = _classify_check_outcome(generic, returncode=rc, stdout=payload, stderr="", timed_out=False)
        assert (status, details["reason"]) == ("NOT_CHECKED", "MISSING_INPUT")
    assert _classify_check_outcome(generic, returncode=1, stdout=json.dumps({"status": "FAIL"}), stderr="", timed_out=False)[0] == "FAIL"

    # The QRELS check exiting 0 without a report, or with a report that contradicts the exit code, is not a pass.
    assert _classify_check_outcome(_qrels_check(), returncode=0, stdout="", stderr="", timed_out=False)[0] == "FAIL"
    contradicted = json.dumps({"gate_status": "PASS", "failures": ["topic_or_query_partition_leakage"]})
    assert _classify_check_outcome(_qrels_check(), returncode=0, stdout=contradicted, stderr="", timed_out=False)[0] == "FAIL"


def test_classifier_fails_closed_without_a_failures_list_or_label_gap_block() -> None:
    kappa = {"is_valid": False, "reason": "insufficient_or_mismatched_anchor_grades", "total_human_passage_labels": 22}
    # The exact payload the old classifier parked on: a kappa block and nothing else.
    status, details = _classify({"gate_status": "FAIL", "kappa_calibration_audit": kappa})
    assert status == "FAIL"
    assert details["reason"] == "qrels_failures_list_missing"

    # A failures list with no label_gap block cannot prove the shortfall is real.
    status, details = _classify(
        {"gate_status": "FAIL", "kappa_calibration_audit": kappa, "failures": [LABEL_SHORTFALL_FAILURE]}
    )
    assert status == "FAIL"
    assert details["failures"] == [LABEL_SHORTFALL_FAILURE]


def _build_runner_repo(tmp_path: Path, fixture: dict[str, Path], *, queue: Path | None = None) -> Path:
    """Temp repo running the real runner and the real QRELS audit (over tmp fixtures) with stub sibling checks."""
    repo = tmp_path / "repo"
    for sub in ("tools", "tests", "config/governance", "automations/prompts"):
        (repo / sub).mkdir(parents=True)
    (repo / "tools" / "__init__.py").write_text("", encoding="utf-8")
    for rel in (
        "tools/run_graph_hygiene_full_audit.py",
        "tools/graph_hygiene_action_contract.py",
        "config/governance/graph_hygiene_action_contract.json",
        "automations/prompts/agents_graph_retrieval_qrels_agent.md",
    ):
        shutil.copyfile(WORKTREE_ROOT / rel, repo / rel)
    hygiene_stub = (
        "import argparse, json, pathlib\n"
        "p = argparse.ArgumentParser(); p.add_argument('--output')\n"
        "a, _ = p.parse_known_args()\n"
        "doc = {'status': 'PASS', 'is_clean': True, 'total_clusters': 0, 'total_actionable_items': 0}\n"
        "if a.output:\n"
        "    pathlib.Path(a.output).parent.mkdir(parents=True, exist_ok=True)\n"
        "    pathlib.Path(a.output).write_text(json.dumps(doc), encoding='utf-8')\n"
        "print(json.dumps(doc))\n"
    )
    (repo / "tools" / "audit_graph_hygiene_and_consolidation.py").write_text(hygiene_stub, encoding="utf-8")
    for ok_script in (
        "tools/retrieval_surface_auditor.py",
        "tools/audit_resume_fact_provenance.py",
        "tools/verify_graph_integrity_and_embeddings.py",
        "tools/run_resume_graph_traversal_probe.py",
        "tools/verify_pipeline_latency_caching.py",
        "tools/apply_graph_hygiene_remediation.py",
        "tools/pr_governance.py",
        "tools/graph_hygiene_judge_v3.py",
    ):
        (repo / ok_script).write_text("import json\nprint(json.dumps({'status': 'PASS'}))\n", encoding="utf-8")
    for tfile in ("tests/test_graph_hygiene_and_consolidation.py", "tests/test_sidecar_resume_graph_traversal.py"):
        (repo / tfile).write_text("def test_stub_ok():\n    assert True\n", encoding="utf-8")
    # The real audit, pointed at the tmp fixture; the runner still passes its own `--strict-200`.
    (repo / "tools" / "audit_qrels_coverage.py").write_text(
        "import sys\n"
        f"sys.path.insert(0, {str(WORKTREE_ROOT)!r})\n"
        "from tools.audit_qrels_coverage import main\n"
        "raise SystemExit(main([*sys.argv[1:],\n"
        f"    '--partitions', {str(fixture['partitions'])!r},\n"
        f"    '--ground-truth', {str(fixture['ground_truth'])!r},\n"
        f"    '--pool', {str(fixture['pool'])!r},\n"
        f"    '--queue', {str(queue or fixture['queue'])!r}]))\n",
        encoding="utf-8",
    )
    return repo


def _run_runner(repo: Path) -> tuple[int, dict[str, Any]]:
    proc = subprocess.run(
        [sys.executable, str(repo / "tools" / "run_graph_hygiene_full_audit.py"), "--repo-root", str(repo), "--quiet", "--json"],
        capture_output=True,
        text=True,
        shell=False,
        timeout=300,
        check=False,
    )
    return proc.returncode, json.loads(proc.stdout)


def test_runner_never_parks_a_label_short_run_that_also_leaks_the_holdout(tmp_path: Path) -> None:
    leaked = _build_runner_repo(
        tmp_path / "leak", _write_qrels_fixture(tmp_path / "leak_fx", human_labels=85, leak_dev_topic_into_holdout=True)
    )
    rc, receipt = _run_runner(leaked)
    assert rc == 1
    assert receipt["overall_status"] == "FAIL"
    group = receipt["groups"]["retrieval_qrels"]
    assert group["status"] == "FAIL"
    assert group["qrels_failures"] == ["topic_or_query_partition_leakage"]
    assert (group["label_gap"], group["labels_have"]) == (True, 85)
    assert {c["id"]: c["status"] for c in receipt["checks"]}["qrels_coverage"] == "FAIL"

    short = _build_runner_repo(tmp_path / "short", _write_qrels_fixture(tmp_path / "short_fx", human_labels=85))
    rc, receipt = _run_runner(short)
    assert rc == 0
    assert receipt["overall_status"] == "PASS_WITH_LABEL_GAP"
    assert receipt["groups"]["retrieval_qrels"]["status"] == "NEEDS_LABELS"
    assert receipt["groups"]["retrieval_qrels"]["labels_have"] == 85

    clean = _build_runner_repo(tmp_path / "clean", _write_qrels_fixture(tmp_path / "clean_fx", human_labels=200))
    rc, receipt = _run_runner(clean)
    assert rc == 0, receipt["checks"]
    assert receipt["overall_status"] == "PASS"


def test_runner_reports_a_missing_input_as_not_checked_with_its_own_exit_code(tmp_path: Path) -> None:
    # Short labels and a queue file that is not there: blocked, neither parked as a label gap nor a code defect.
    absent = tmp_path / "resume_absent_queue.json"
    blocked = _build_runner_repo(
        tmp_path / "blocked", _write_qrels_fixture(tmp_path / "blocked_fx", human_labels=85), queue=absent
    )
    rc, receipt = _run_runner(blocked)
    assert rc == 3
    assert receipt["overall_status"] == "NOT_CHECKED"
    group = receipt["groups"]["retrieval_qrels"]
    assert (group["status"], group["reason"], group["needs_labels"], group["failed"]) == ("NOT_CHECKED", "MISSING_INPUT", 0, 0)
    assert group["label_gap"] is True
    assert receipt["missing_inputs"] == [
        {"check": "qrels_coverage", "input": "queue", "path": str(absent), "reason": "file_missing"}
    ]
    by_id = {c["id"]: c for c in receipt["checks"]}
    assert by_id["qrels_coverage"]["status"] == "NOT_CHECKED"
    assert by_id["qrels_coverage"]["exit_code"] == 1

    # The same absent queue beside a leaked holdout is a failure: a missing input never hides a real defect.
    leaked = _build_runner_repo(
        tmp_path / "leaked",
        _write_qrels_fixture(tmp_path / "leaked_fx", human_labels=85, leak_dev_topic_into_holdout=True),
        queue=absent,
    )
    rc, receipt = _run_runner(leaked)
    assert rc == 1
    assert receipt["overall_status"] == "FAIL"
    assert receipt["groups"]["retrieval_qrels"]["qrels_failures"] == ["topic_or_query_partition_leakage"]
    assert receipt["missing_inputs"][0]["input"] == "queue"

    # Agreement far below the floor on 22 anchors, through the real audit CLI and the real runner.
    low_fx = _write_qrels_fixture(tmp_path / "low_fx", human_labels=22)
    _rewrite_receipt(low_fx, _disagree, reseal=True)
    rc, receipt = _run_runner(_build_runner_repo(tmp_path / "low", low_fx))
    assert rc == 1
    assert receipt["overall_status"] == "FAIL"
    assert receipt["groups"]["retrieval_qrels"]["qrels_failures"][0].startswith("kappa_receipt_agreement_below_floor:")


def _build_fact_provenance_sandbox(tmp_path: Path) -> Path:
    """Synthetic repo with a base resume and no bundles, so the only open question is the graph DB."""
    sandbox = tmp_path / "prov_sandbox"
    apps_rg = sandbox / "resume_graph_engine" / "src" / "apps_rg"
    (apps_rg / "resume" / "base").mkdir(parents=True)
    (apps_rg / "fact_inventory").mkdir(parents=True)
    (apps_rg / "resume" / "base" / "amit_ayer_base_resume_v1.json").write_text(
        json.dumps({"base_resume_id": "fixture_base_resume", "facts": {}}), encoding="utf-8"
    )
    return sandbox


def _run_fact_provenance_strict(sandbox: Path) -> tuple[int, dict[str, Any]]:
    proc = subprocess.run(
        [
            sys.executable,
            str(WORKTREE_ROOT / "tools" / "audit_resume_fact_provenance.py"),
            "--repo-root",
            str(sandbox),
            "--strict",
            "--json",
        ],
        capture_output=True,
        text=True,
        shell=False,
        timeout=300,
        check=False,
    )
    return proc.returncode, json.loads(proc.stdout)


def test_fact_provenance_strict_fails_when_the_graph_db_was_not_checked(tmp_path: Path) -> None:
    sandbox = _build_fact_provenance_sandbox(tmp_path)
    lenient = audit_fact_provenance(sandbox)
    assert lenient["status"] == "PASS", lenient["violations"]
    assert lenient["sqlite_provenance"]["checked"] is False
    assert lenient["unchecked_inputs"] == ["sqlite_provenance"]

    db_path = sandbox / "resume_graph_engine" / "artifacts" / "apps_rg" / "fact_inventory" / "augmented_skills_graph.sqlite"
    expected_missing = [{"input": "graph_db", "path": str(db_path.resolve()), "reason": "graph_db_missing"}]
    assert lenient["missing_inputs"] == expected_missing

    # Strict never passes an unread graph, and says it is a missing input rather than a violation.
    strict = audit_fact_provenance(sandbox, strict=True)
    assert strict["status"] == "NOT_CHECKED"
    assert strict["violations"] == []
    assert strict["missing_inputs"] == expected_missing

    rc, summary = _run_fact_provenance_strict(sandbox)
    assert rc == 3
    assert summary["status"] == "NOT_CHECKED"
    assert summary["missing_inputs"] == expected_missing
    assert summary["sqlite_provenance"]["checked"] is False
    assert summary["sqlite_provenance"]["not_checked_reason"] == "graph_db_missing"
    generic = next(c for c in load_full_audit_spec(WORKTREE_ROOT).checks if c.id == "fact_provenance")
    status, details = _classify_check_outcome(generic, returncode=rc, stdout=json.dumps(summary), stderr="", timed_out=False)
    assert (status, details["missing_inputs"]) == ("NOT_CHECKED", expected_missing)

    # A DB file that is present but holds none of the graph tables is a defect, not a missing input.
    db_path.parent.mkdir(parents=True)
    conn = sqlite3.connect(str(db_path))
    conn.execute("CREATE TABLE unrelated (x TEXT)")
    conn.commit()
    conn.close()
    rc, summary = _run_fact_provenance_strict(sandbox)
    assert rc == 1
    assert summary["status"] == "FAIL"
    assert summary["missing_inputs"] == []
    assert [v["code"] for v in summary["violations"]] == ["SQLITE_GRAPH_PROVENANCE_NOT_CHECKED"]
    assert summary["sqlite_provenance"]["not_checked_reason"] == "graph_db_missing_tables:graph_edges,graph_nodes"

    # Once the graph tables exist and hold no violation, strict passes and reports the DB as checked.
    conn = sqlite3.connect(str(db_path))
    conn.execute("CREATE TABLE graph_nodes (node_id TEXT, node_type TEXT, support_level TEXT, confidence_score REAL)")
    conn.execute("CREATE TABLE graph_edges (source_node_id TEXT, target_node_id TEXT, traversable INTEGER)")
    conn.commit()
    conn.close()
    rc, summary = _run_fact_provenance_strict(sandbox)
    assert rc == 0, summary
    assert summary["status"] == "PASS"
    assert summary["sqlite_provenance"]["checked"] is True
    assert summary["unchecked_inputs"] == []
    assert summary["missing_inputs"] == []


def test_retrieval_pillar_8_reports_missing_inputs_as_not_checked_not_verified(tmp_path: Path) -> None:
    empty = _probe_fact_provenance_and_qrels_calibration(tmp_path / "empty_repo")
    assert empty["passed"] is False
    assert (empty["qrels_checked"], empty["qrels_verified"]) == (False, False)
    assert (empty["provenance_checked"], empty["provenance_verified"]) == (False, False)
    # Nothing was read, so nothing is a defect: every line is a named missing input.
    assert empty["gaps"] == []
    assert sorted(m["input"] for m in empty["missing_inputs"]) == [
        "fact_inventory_role_episode_bundles",
        "qrels_candidate_pool",
        "qrels_ground_truth",
        "qrels_partitions",
    ]

    # Partitions and ground truth present, candidate pool absent: the reviewer's vacuous-pass case.
    repo = tmp_path / "no_pool_repo"
    fx = _write_qrels_fixture(tmp_path / "fx", human_labels=200)
    qrels_dir = repo / "data" / "qrels"
    qrels_dir.mkdir(parents=True)
    shutil.copyfile(fx["partitions"], qrels_dir / "qrels_partitions.v1.json")
    shutil.copyfile(fx["ground_truth"], qrels_dir / "qrels_independent_ground_truth.v1.json")
    pool_path = qrels_dir / "qrels_authentic_candidate_pool.v1.json"
    no_pool = _probe_fact_provenance_and_qrels_calibration(repo)
    assert no_pool["passed"] is False
    assert (no_pool["qrels_checked"], no_pool["qrels_verified"]) == (False, False)
    assert {"input": "qrels_candidate_pool", "path": str(pool_path), "reason": "file_missing"} in no_pool["missing_inputs"]

    # With the pool present the same fixture is checked and verified.
    shutil.copyfile(fx["pool"], pool_path)
    with_pool = _probe_fact_provenance_and_qrels_calibration(repo)
    assert (with_pool["qrels_checked"], with_pool["qrels_verified"]) == (True, True)
    assert not [m for m in with_pool["missing_inputs"] if m["input"].startswith("qrels_")]

    # A pool that is present and fails its gate is a defect in `gaps`, never a missing input.
    leaked = _write_qrels_fixture(tmp_path / "leak_fx", human_labels=200, leak_dev_topic_into_holdout=True)
    shutil.copyfile(leaked["partitions"], qrels_dir / "qrels_partitions.v1.json")
    with_leak = _probe_fact_provenance_and_qrels_calibration(repo)
    assert (with_leak["qrels_checked"], with_leak["qrels_verified"]) == (True, False)
    assert any("topic_or_query_partition_leakage" in g for g in with_leak["gaps"])


def test_retrieval_audit_verdict_is_not_checked_only_when_no_pillar_reports_a_defect() -> None:
    missing = {"input": "qrels_candidate_pool", "path": "/nowhere/pool.json", "reason": "file_missing"}
    clean = {"passed": True, "gaps": []}
    absent = {"passed": False, "gaps": [], "missing_inputs": [missing]}
    broken = {"passed": False, "gaps": ["duplicate entity label clusters"]}

    only_missing = summarize_pillars({"p1": clean, "p8": absent})
    assert (only_missing["status"], only_missing["is_clean"]) == ("NOT_CHECKED", False)
    assert only_missing["defect_gaps"] == []
    assert only_missing["missing_inputs"] == [{"pillar": "p8", **missing}]
    # Readers of `gaps` alone still see that something is open.
    assert only_missing["total_gaps"] == 1 and "qrels_candidate_pool" in only_missing["gaps"][0]

    with_defect = summarize_pillars({"p3": broken, "p8": absent})
    assert with_defect["status"] == "FAIL"
    assert with_defect["defect_gaps"] == ["[p3] duplicate entity label clusters"]
    assert with_defect["missing_inputs"] == [{"pillar": "p8", **missing}]

    assert summarize_pillars({"p1": clean})["status"] == "PASS"
    # A pillar that fails without saying why is a defect, not a pass and not a missing input.
    silent = summarize_pillars({"p1": {"passed": False, "gaps": []}})
    assert silent["status"] == "FAIL" and silent["defect_gaps"]


@pytest.mark.parametrize("cost", [float("nan"), float("inf"), -1.0, -0.01, 0.01])
def test_a_cost_that_is_not_exactly_zero_fails_including_one_that_is_not_a_number(tmp_path: Path, cost: float) -> None:
    """Previously only `cost > 0` failed, so NaN and a negative cost passed the zero-cost check."""
    paths = _write_qrels_fixture(tmp_path, human_labels=200)
    assert _audit(paths)["failures"] == []
    _rewrite_receipt(paths, lambda receipt, _gt: receipt.__setitem__("external_api_cost_usd", cost), reseal=True)
    assert "kappa_receipt_nonzero_external_api_cost" in _audit(paths)["failures"]
