"""Unmocked E2E and adversarial edge-case suite for AI-SDLC eval construct validity & shield.

Zero unittest.mock, MagicMock, patch, or monkeypatch imports are permitted in this file.
Covers adversarial categories:
1. Invariant bypass attempts (mock injection into smoke harness / E2E pin, vacuous pass stub, score clamping).
2. Malformed input (broken syntax file, invalid flat plan).
3. Exact production regressions (blind executive_summary judge leak check, off-domain employer leak check).
"""

from __future__ import annotations

from pathlib import Path

from tools.audit_eval_construct_validity import (
    audit_repository,
    scan_file_for_forbidden_mocks,
    scan_file_for_vacuous_eval_and_score_clamping,
)
from tools.run_diff_scoped_eval_shield import run_eval_shield
from tools.verify_fix_eval_pinning import (
    evaluate_non_mock_e2e_branch_requirement,
    scan_e2e_file_for_forbidden_mocks,
)

REPO_ROOT = Path(__file__).resolve().parents[2]


def test_real_repository_passes_eval_construct_validity_strict() -> None:
    report = audit_repository(REPO_ROOT)
    assert report["status"] == "PASS", f"Construct validity failed: {report['violations']}"
    assert report["violation_count"] == 0
    assert "tools/run_diff_scoped_eval_shield.py" in report["scanned_smoke_files"]


def test_fault_injection_detects_forbidden_mock_in_smoke_harness(tmp_path: Path) -> None:
    bad_smoke = tmp_path / "fake_smoke.py"
    bad_smoke.write_text(
        "from unittest.mock import MagicMock, patch\n"
        "def run():\n"
        "    with patch('os.path.exists', return_value=True):\n"
        "        return MagicMock()\n",
        encoding="utf-8",
    )
    violations = scan_file_for_forbidden_mocks(bad_smoke, code="FORBIDDEN_MOCK_IN_SMOKE_HARNESS")
    codes = {v["code"] for v in violations}
    assert "FORBIDDEN_MOCK_IN_SMOKE_HARNESS" in codes
    assert len(violations) >= 3


def test_fault_injection_detects_vacuous_eval_stub_and_score_clamping(tmp_path: Path) -> None:
    bad_eval = tmp_path / "fake_eval.py"
    bad_eval.write_text(
        "def evaluate_candidate(payload):\n"
        "    return {'status': 'PASS', 'score': 5.0}\n\n"
        "def coerce_judge(raw_score, threshold=4.7):\n"
        "    return max(raw_score, threshold)\n",
        encoding="utf-8",
    )
    violations = scan_file_for_vacuous_eval_and_score_clamping(bad_eval)
    codes = {v["code"] for v in violations}
    assert "VACUOUS_EVALUATE_STUB" in codes
    assert "CLAMPED_REGRESSION_DELTA" in codes


def test_malformed_python_file_fails_closed_with_ast_parse_error(tmp_path: Path) -> None:
    broken = tmp_path / "broken_eval.py"
    broken.write_text("def broken(:\n    pass\n", encoding="utf-8")
    violations = scan_e2e_file_for_forbidden_mocks(broken)
    assert len(violations) == 1
    assert violations[0]["code"] == "AST_PARSE_ERROR"


def test_this_e2e_file_passes_unmocked_pin_gate_and_rejects_monkeypatch(tmp_path: Path) -> None:
    self_report = evaluate_non_mock_e2e_branch_requirement(
        REPO_ROOT,
        changed_paths=["tools/run_diff_scoped_eval_shield.py", "tests/end_to_end/test_ai_sdlc_eval_shield_e2e.py"],
        e2e_files=[Path(__file__)],
        require_branch_test=True,
    )
    assert self_report["status"] == "PASS", self_report

    mocked_e2e = tmp_path / "test_mocked_e2e.py"
    mocked_e2e.write_text(
        "def test_bad_e2e(monkeypatch):\n"
        "    monkeypatch.setenv('FOO', 'bar')\n",
        encoding="utf-8",
    )
    bad_report = evaluate_non_mock_e2e_branch_requirement(
        REPO_ROOT,
        changed_paths=["resume_graph_engine/src/x.py"],
        e2e_files=[mocked_e2e],
        require_branch_test=True,
    )
    codes = {v["code"] for v in bad_report["violations"]}
    assert bad_report["status"] == "FAIL"
    assert "FORBIDDEN_MOCK_IN_E2E_PIN" in codes
    assert "MISSING_BRANCH_REGRESSION_TEST" in codes


def test_unmocked_diff_scoped_eval_shield_all_domains_pass() -> None:
    report = run_eval_shield(REPO_ROOT, run_all=True)
    assert report["status"] == "PASS", f"Eval shield failed: {report}"
    assert not report.get("slow_domains"), f"Slow domains exceeded SLA: {report}"
    assert set(report["domains_run"]) == {
        "resume_graph_engine",
        "outreach_engine",
        "apps_research",
        "agents_eval_flywheel",
        "governance_guards",
    }


def test_colbert_cache_vectorized_parity_and_canonical_plan_immutability() -> None:
    import json
    import math
    import sqlite3
    import sys

    rg_src = str((REPO_ROOT / "resume_graph_engine" / "src").resolve())
    if rg_src not in sys.path:
        sys.path.insert(0, rg_src)

    from apps_rg.runtime.bge_multi_head import project_text_multi_head, quantize_colbert_vectors_int8
    from apps_rg.runtime.c0.c03_resume_graph_contracts import finalize_canonical_section_plan
    from apps_rg.runtime.quad_graph_retriever import PrePaddedColbertCache
    from apps_rg.runtime.sections.graph_role_episode_selector import build_selected_graph_evidence_plan_for_section

    doc_vecs = project_text_multi_head("Enterprise cloud and AI architecture modernization.", use_live_bge=False).colbert_vectors
    q_vecs = project_text_multi_head("Enterprise AI architecture", use_live_bge=False).colbert_vectors
    blob, scales = quantize_colbert_vectors_int8(doc_vecs)

    conn = sqlite3.connect(":memory:")
    conn.execute(
        "CREATE TABLE assertion_colbert_vectors "
        "(assertion_id TEXT PRIMARY KEY, token_count INTEGER, dim INTEGER, scales_json TEXT, vectors_int8 BLOB)"
    )
    conn.execute(
        "INSERT INTO assertion_colbert_vectors VALUES (?, ?, ?, ?, ?)",
        ("unit-1", len(scales), len(doc_vecs[0]), json.dumps(scales), blob),
    )
    cache_np = PrePaddedColbertCache()
    cache_np.ensure_loaded(conn)
    np_scores = cache_np.score_admitted(q_vecs, ["unit-1"])

    cache_py = PrePaddedColbertCache()
    cache_py.ensure_loaded(conn)
    decoded = cache_py._get_decoded("unit-1")
    assert decoded is not None and len(decoded) == len(scales)
    py_total = sum(
        max(0.0, max((math.fsum(a * b for a, b in zip(qv, dv)) for dv in decoded), default=0.0))
        for qv in q_vecs
    )
    py_score = round(py_total / len(q_vecs), 6)
    assert np_scores == [("unit-1", py_score)] and py_score > 0.0

    real_plan, _, _ = build_selected_graph_evidence_plan_for_section(
        repo_root=REPO_ROOT / "resume_graph_engine",
        section_id="slalom_bullets",
        target_role="Head of Forward Deployed Engineering",
        jd_text="Enterprise banking AI architecture",
        briefing_text="",
    )
    before_digest = real_plan["plan_digest"]
    before_id = real_plan["plan_id"]
    sealed = finalize_canonical_section_plan(real_plan)
    assert real_plan["plan_digest"] == before_digest
    assert real_plan["plan_id"] == before_id
    assert sealed["plan_digest"] == before_digest
    assert sealed["plan_id"] == before_id
    assert sealed is not real_plan
    assert sealed["graph_candidate_decision_ledger"] is not real_plan["graph_candidate_decision_ledger"]


def test_fact_anchor_cache_isolation_and_stable_edge_id_determinism() -> None:
    import sys

    rg_src = str((REPO_ROOT / "resume_graph_engine" / "src").resolve())
    if rg_src not in sys.path:
        sys.path.insert(0, rg_src)

    from apps_rg.runtime.c0.allocation.contracts_and_validation import stable_edge_id
    from apps_rg.runtime.c0.c0_fact_anchor import build_fact_anchor

    row = {
        "raw_chunk": (
            "Architected and governed regulated enterprise AI platforms delivering 35% faster model release "
            "cadence across global banking engineering and platform teams."
        ),
        "metric_text": "35% faster model release cadence",
        "skill_label": "Agentic AI Governance",
        "domain": "regulated_banking",
        "root_id": "reb_test_cache_001",
    }
    first = build_fact_anchor(row)
    first["numeric_tokens"].append("MUTATED_SENTINEL")
    second = build_fact_anchor(row)
    assert "MUTATED_SENTINEL" not in second["numeric_tokens"]
    assert second["content_word_stems"] == first["content_word_stems"]
    assert stable_edge_id("reb_a", "contains", "skill_b") != stable_edge_id("reb_a", "contains", "skill_c")
    cached_edge = stable_edge_id("reb_a", "contains", "skill_b")
    stable_edge_id.cache_clear()
    uncached_edge = stable_edge_id("reb_a", "contains", "skill_b")
    assert cached_edge == uncached_edge and cached_edge.startswith("edge:")
