"""Unit tests for Wave 3 Dual-Engine E2E Smoke and Retrieval Surface Parity (Agents 3 & 4)."""

from __future__ import annotations

import inspect
import json
from pathlib import Path
from typing import Any

import pytest

from apps_eval.qrels.qrels_calibration_stats import (
    compute_cohens_kappa,
    compute_kappa_receipt_hashes,
    compute_quadratic_weighted_kappa,
)
from ops_scripts.run_e2e_authoritative_smoke import run_smoke
from tools.audit_qrels_coverage import audit_qrels_coverage
from tools.e2e_functionality_auditor import (
    AUDITED_PACKAGES,
    run_e2e_functionality_audit,
    scan_unguarded_silent_swallows,
)
from tools.retrieval_surface_auditor import (
    RETRIEVAL_PACKAGES,
    run_retrieval_surface_audit,
    scan_untyped_public_retrieval_callables,
)

REPO_ROOT = Path(__file__).resolve().parents[2]
QRELS_DIR = REPO_ROOT / "data" / "qrels"
FULL_HUMAN_LABEL_COUNT = 200


def test_authoritative_smoke_defaults_to_dual_engine_without_skip_resume(tmp_path: Path) -> None:
    sig = inspect.signature(run_smoke)
    assert sig.parameters["skip_resume"].default is False

    receipt_path = tmp_path / "smoke_receipt.json"
    rc = run_smoke(
        read_only=True,
        receipt_out=receipt_path,
        repo_root=REPO_ROOT,
        quiet=True,
    )
    assert rc == 0
    receipt = json.loads(receipt_path.read_text(encoding="utf-8"))
    assert receipt["status"] == "PASSED"
    assert receipt["skip_resume"] is False
    assert receipt["stages"]["resume_tailoring"]["status"] == "PASSED"
    assert receipt["stages"]["executive_outreach"]["status"] == "PASSED"
    assert receipt["deterministic_resume_pipeline"]["graph_fts5_and_write_proof_verified"] is True
    verified = receipt["verified_artifacts"]
    assert "final_resume" in verified
    assert "outreach_campaign" in verified
    assert "resume_pipeline::resume.md" in verified
    assert "resume_pipeline::resume.docx" in verified


def test_e2e_auditor_scans_all_11_roots_for_silent_swallows(tmp_path: Path) -> None:
    expected = {
        "agents",
        "apps_eval",
        "apps_model_telemetry",
        "apps_research",
        "infrastructure",
        "ops_scripts",
        "outreach_engine",
        "resume_engine",
        "resume_graph_engine",
        "scripts",
        "tools",
    }
    assert set(AUDITED_PACKAGES) == expected
    assert scan_unguarded_silent_swallows(REPO_ROOT) == []

    # Synthetic unguarded silent swallow inside ops_scripts/ and tools/ must fail closed
    ops_dir = tmp_path / "ops_scripts"
    ops_dir.mkdir(parents=True)
    (ops_dir / "bad_ops.py").write_text(
        "def run_job() -> dict:\n"
        "    try:\n"
        "        return {'ok': True}\n"
        "    except Exception:\n"
        "        return {}\n",
        encoding="utf-8",
    )
    findings = scan_unguarded_silent_swallows(tmp_path)
    assert len(findings) == 1
    assert findings[0]["file"] == "ops_scripts/bad_ops.py"

    # Multi-statement silent swallow or bare `# guardian:` without `-- <rationale>` must also fail closed
    (ops_dir / "multi_stmt_swallow.py").write_text(
        "def run_multi() -> list:\n"
        "    try:\n"
        "        return [1]\n"
        "    except Exception:  # guardian: allow-silent-swallow\n"
        "        x = 0\n"
        "        return []\n",
        encoding="utf-8",
    )
    findings_multi = scan_unguarded_silent_swallows(tmp_path)
    assert len(findings_multi) == 2


def test_e2e_auditor_skips_only_digest_signed_standalone_bundles(tmp_path: Path) -> None:
    tools_dir = tmp_path / "tools"
    tools_dir.mkdir(parents=True)
    (tools_dir / "bad_tool.py").write_text(
        "def run_check() -> dict:\n"
        "    try:\n"
        "        return {'ok': True}\n"
        "    except Exception:\n"
        "        return {}\n",
        encoding="utf-8",
    )
    (tools_dir / "_standalone_fake.py").write_text(
        "def spoofed_bundle() -> None:\n"
        "    try:\n"
        "        return None\n"
        "    except Exception:\n"
        "        pass\n",
        encoding="utf-8",
    )
    (tools_dir / "_standalone_synced.py").write_text(
        'CORE_GOVERNANCE_TEST_SHA256 = "' + ("a" * 64) + '"\n'
        "def synced_fallback() -> dict:\n"
        "    try:\n"
        "        return {'ok': True}\n"
        "    except Exception:\n"
        "        return {}\n",
        encoding="utf-8",
    )
    findings = scan_unguarded_silent_swallows(tmp_path)
    assert {f["file"] for f in findings} == {"tools/bad_tool.py", "tools/_standalone_fake.py"}


def test_retrieval_auditor_enforces_return_types_without_filename_regex_bypass(tmp_path: Path) -> None:
    assert set(RETRIEVAL_PACKAGES) == set(AUDITED_PACKAGES)
    assert len(RETRIEVAL_PACKAGES) == 11
    assert scan_untyped_public_retrieval_callables(REPO_ROOT) == []

    # File with non-retrieval name inside infrastructure/ and tools/ must NOT be skipped
    infra_dir = tmp_path / "infrastructure" / "utils"
    infra_dir.mkdir(parents=True)
    (infra_dir / "plain_helper_module.py").write_text(
        "def compute_metric(x: int):\n"
        "    return x + 1\n",
        encoding="utf-8",
    )
    tools_dir = tmp_path / "tools"
    tools_dir.mkdir(parents=True)
    (tools_dir / "untyped_tool.py").write_text(
        "def run_check(flag: bool):\n"
        "    return flag\n",
        encoding="utf-8",
    )
    missing = scan_untyped_public_retrieval_callables(tmp_path)
    assert len(missing) == 2
    assert {m["callable"] for m in missing} == {"compute_metric", "run_check"}


def test_live_e2e_auditor_passes_all_pillars() -> None:
    e2e_report = run_e2e_functionality_audit(REPO_ROOT, read_only=True)
    assert e2e_report["is_clean"] is True, e2e_report["gaps"]
    assert e2e_report["passing_pillars"] == 7
    assert e2e_report["pillars"]["pillar_1_research_to_outreach_handoff"]["unauthorized_outreach_dispatch_blocked"] is True
    assert e2e_report["pillars"]["pillar_3_authoritative_e2e_smoke"]["skip_resume"] is False
    assert e2e_report["pillars"]["pillar_7_vocab_symmetry_overlap_and_v2_sealing"]["vocab_symmetry_and_v2_sealing_verified"] is True


def test_live_retrieval_auditor_passes_all_pillars() -> None:
    ret_report = run_retrieval_surface_audit(REPO_ROOT, read_only=True)
    assert ret_report["is_clean"] is True, ret_report["gaps"]
    assert ret_report["passing_pillars"] == 8
    assert ret_report["pillars"]["pillar_5_empty_result_fail_closed_abstention"]["outreach_failure_reason"] != ""
    assert ret_report["pillars"]["pillar_7_cross_subsystem_typing_contract"]["untyped_public_callable_count"] == 0
    assert ret_report["pillars"]["pillar_8_fact_provenance_and_qrels_calibration"]["provenance_verified"] is True
    assert ret_report["pillars"]["pillar_8_fact_provenance_and_qrels_calibration"]["qrels_verified"] is True
    _require_grader_agreement(ret_report["pillars"]["pillar_8_fact_provenance_and_qrels_calibration"])


def _require_grader_agreement(pillar: dict[str, Any]) -> None:
    """Agreement must reach 0.80 once the human labels are collected (owner decision, 12/25/2026).

    Only a verified receipt that says collection is in progress, with fewer labels than the full set, defers the
    floor. Reaching the full count brings the floor back even if nobody updates the status.
    """
    assert pillar["kappa_receipt_valid"] is True
    collecting = pillar["human_label_collection_status"] == "IN_PROGRESS_HUMAN_LABELING"
    if collecting and pillar["total_human_passage_labels"] < FULL_HUMAN_LABEL_COUNT:
        gt = json.loads((QRELS_DIR / "qrels_independent_ground_truth.v1.json").read_text(encoding="utf-8"))
        assert pillar["cohens_kappa"] == pytest.approx(gt["kappa_calibration_receipt"]["cohens_kappa"], abs=1e-4)
        return
    assert pillar["cohens_kappa"] >= 0.80


@pytest.mark.parametrize(
    "change",
    [
        {"human_label_collection_status": "COMPLETED"},
        {"human_label_collection_status": ""},
        {"total_human_passage_labels": 200},
        {"kappa_receipt_valid": False},
        {"cohens_kappa": 0.99},
    ],
)
def test_low_grader_agreement_is_deferred_only_while_labels_are_missing(change: dict[str, Any]) -> None:
    gt = json.loads((QRELS_DIR / "qrels_independent_ground_truth.v1.json").read_text(encoding="utf-8"))
    recorded = gt["kappa_calibration_receipt"]["cohens_kappa"]
    pillar = {
        "kappa_receipt_valid": True,
        "human_label_collection_status": "IN_PROGRESS_HUMAN_LABELING",
        "total_human_passage_labels": 85,
        "cohens_kappa": min(recorded, 0.79),
    }
    if recorded < 0.80:
        _require_grader_agreement(pillar)
    with pytest.raises(AssertionError):
        _require_grader_agreement({**pillar, **change})


def test_finished_labels_below_the_floor_fail_the_coverage_gate(tmp_path: Path) -> None:
    """The gate itself, not only this file, must refuse low agreement once collection is marked finished."""
    gt = json.loads((QRELS_DIR / "qrels_independent_ground_truth.v1.json").read_text(encoding="utf-8"))
    receipt = gt["kappa_calibration_receipt"]
    receipt["human_gold_grades"] = [3, 0] * 100
    receipt["blind_grader_grades"] = [0, 3] * 100
    receipt.update(collection_status="COMPLETED", total_human_passage_labels=200, remaining_passage_labels_to_collect=0)
    receipt["cohens_kappa"] = compute_cohens_kappa(receipt["human_gold_grades"], receipt["blind_grader_grades"])
    receipt["quadratic_weighted_kappa"] = compute_quadratic_weighted_kappa(
        receipt["human_gold_grades"], receipt["blind_grader_grades"]
    )
    receipt["evaluated_queries_sha256"], receipt["artifact_sha256"] = compute_kappa_receipt_hashes(
        gt["evaluated_queries"],
        receipt["human_gold_grades"],
        receipt["blind_grader_grades"],
        receipt["cohens_kappa"],
        receipt["quadratic_weighted_kappa"],
    )
    low = tmp_path / "ground_truth.json"
    low.write_text(json.dumps(gt), encoding="utf-8")
    report = audit_qrels_coverage(
        QRELS_DIR / "qrels_partitions.v1.json", low, QRELS_DIR / "qrels_authentic_candidate_pool.v1.json"
    )
    assert report["gate_status"] == "FAIL"
    assert any("kappa" in failure for failure in report["failures"]), report["failures"]
