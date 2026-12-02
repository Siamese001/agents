"""End-to-end construct validity tests for 54-card career/outreach pool and per-check critical veto drift."""
from __future__ import annotations

import json
from pathlib import Path

from apps_eval.graders.judge._core_governance_bridge import get_studio_session_contract
from apps_eval.graders.judge.external_rubric_store import (
    DEFAULT_EXTERNAL_RUBRIC_V2_REL_PATH,
    ExternalRubricHumanStore,
    compute_payload_sha256,
    load_and_verify_external_rubric_v2,
)
from apps_eval.graders.judge.gold_corpus import build_combined_54_studio_pools
from apps_eval.graders.judge.ide_judge_drift_evaluator import IDEJudgeDriftEvaluator
from ops_scripts.curate_ide_judge_gold_corpus import (
    build_outreach_gold_candidates,
    build_resume_gold_candidates,
)

REPO_ROOT = Path(__file__).resolve().parents[2]


def test_54_card_pool_repeat_spacing_and_partition_store_isolation_e2e(tmp_path: Path) -> None:
    """Verify standardized 30-card (3x10) Studio cohort and 54-card full corpus preserve repeat spacing & isolation."""
    pool_30_path = REPO_ROOT / "evals" / "blind_holdout_pool_v2.json"
    dev_16_path = REPO_ROOT / "evals" / "blind_dev_pool_v2.json"
    pool_30 = json.loads(pool_30_path.read_text(encoding="utf-8"))
    dev_16 = json.loads(dev_16_path.read_text(encoding="utf-8"))

    assert pool_30["external_rubric_id"] == "external_judge_rubric_v2"
    assert pool_30["sample_count"] == 30
    assert pool_30["canonical_count"] == 24
    assert pool_30["dev_count"] == 8
    assert pool_30["final_holdout_count"] == 16
    assert pool_30["repeat_anchor_count"] == 6
    assert pool_30["canonical_target_cases"] == 30
    assert pool_30["stratified_from_count"] == 54
    assert len(pool_30["items"]) == 30
    assert dev_16["sample_count"] == 16

    pos_by_id = {it["case_id"]: idx for idx, it in enumerate(pool_30["items"])}
    repeats = [it for it in pool_30["items"] if it.get("is_repeat_anchor")]
    assert len(repeats) == 6
    for rep in repeats:
        orig_pos = pos_by_id[rep["canonical_case_id"]]
        rep_pos = pos_by_id[rep["case_id"]]
        assert abs(rep_pos - orig_pos) >= 20

    pool_54, _ = build_combined_54_studio_pools(
        build_resume_gold_candidates(),
        build_outreach_gold_candidates(),
        presentation_seed=20260417,
        repo_root=REPO_ROOT,
    )
    assert pool_54["sample_count"] == 54
    assert pool_54["canonical_count"] == 48
    assert pool_54["dev_count"] == 16
    assert pool_54["final_holdout_count"] == 32
    assert pool_54["repeat_anchor_count"] == 6

    sc = get_studio_session_contract()
    store_path = tmp_path / "full_30_store.json"
    st0 = sc.build_judge_v3_6check_ui_state(pool_30_path, store_path, batch_index=1, repo_label="agents")
    assert st0["total_batches"] == 3
    all_yes = {chk["id"]: True for chk in st0["atomic_check_specs"]}
    for b_idx in range(1, int(st0["total_batches"]) + 1):
        st = sc.build_judge_v3_6check_ui_state(pool_30_path, store_path, batch_index=b_idx, repo_label="agents")
        for case in list(st["cases"]):
            st = sc.persist_judge_v3_6check_label(
                pool_30_path,
                store_path,
                batch_index=b_idx,
                session_sha256=st["session_sha256"],
                case_id=case["case_id"],
                atomic_checks=all_yes,
                verdict="PASS",
                note="Grounded executive claim.",
                annotator_id="amit.ayer",
            )

    store = ExternalRubricHumanStore(store_path=store_path)
    assert len(store.load_records(partition="dev")) == 8
    assert len(store.load_records(partition="final_holdout")) == 16
    assert len(store.load_records(partition="final_holdout", include_repeat_anchors=True)) == 22


def test_drift_evaluator_blocks_critical_fact_veto_swap_and_warns_style_only_e2e(tmp_path: Path) -> None:
    """Verify IDEJudgeDriftEvaluator blocks opposite-reason critical fails and emits advisory warnings on style."""
    rubric_v2_path = REPO_ROOT / DEFAULT_EXTERNAL_RUBRIC_V2_REL_PATH
    rubric_v2 = load_and_verify_external_rubric_v2(rubric_v2_path)
    rubric_sha = str(rubric_v2["rubric_sha256"])
    store = ExternalRubricHumanStore(store_path=tmp_path / "veto_store.json", rubric_path=rubric_v2_path)

    crit_swap_judge: dict[str, dict[str, object]] = {}
    style_warn_judge: dict[str, dict[str, object]] = {}

    for idx in range(20):
        is_pass = idx < 10
        cid = f"veto_case_{idx:02d}"
        text = f"Verified executive delivery Case-{idx} reducing latency by {20 + idx}%."
        art_sha = compute_payload_sha256(text)
        h_jargon_ok = idx not in {0, 2, 4, 10, 12, 14}
        h_checks = {
            "unsupported_claim_absent": is_pass,
            "source_contradiction_absent": is_pass,
            "core_question_fully_answered": is_pass,
            "scope_constraints_covered": is_pass,
            "cold_reader_jargon_free": h_jargon_ok,
            "concrete_owner_and_next_step": is_pass,
        }
        rec = store.append_label(
            {
                "case_id": cid,
                "judge_surface": "resume_engine:executive_summary",
                "topic_family": f"veto_topic_{idx:02d}",
                "partition": "final_holdout",
                "artifact_sha256": art_sha,
                "external_rubric_id": "external_judge_rubric_v2",
                "external_rubric_sha256": rubric_sha,
                "atomic_checks": h_checks,
                "failure_tags": [] if is_pass else ["HALLUCINATED_FACT"],
                "critique_rationale": "Clean summary." if is_pass else "Unsupported revenue claim.",
                "human_verdict": "PASS" if is_pass else "FAIL",
                "annotator_id": "amit.ayer",
                "graded_at_utc": "2026-11-27T12:00:00Z",
            },
            candidate_text=text,
            require_fail_critique=True,
        )
        h_score = rec.normalized_human_score()
        # Judge A agrees on overall PASS/FAIL (kappa=1.0) but misses unsupported_claim_absent and blames contradiction
        crit_swap_judge[cid] = {
            "evaluator_kind": "blind_subagent_judge",
            "judge_model_family": "google",
            "external_http_call_count": 0,
            "bundle_digest": "a" * 64,
            "artifact_sha256": art_sha,
            "normalized_unit_score": h_score,
            "verdict": "PASS" if is_pass else "FAIL",
            "atomic_checks": {
                **h_checks,
                "unsupported_claim_absent": True,
                "source_contradiction_absent": is_pass,
            },
        }
        # Judge B agrees on critical checks and verdict, with balanced style disagreement on 6 of 20 items
        j_jargon = (not h_jargon_ok) if idx in {0, 1, 2, 10, 11, 12} else h_jargon_ok
        j_score = round(h_score + (0.15 if j_jargon and not h_jargon_ok else (-0.15 if h_jargon_ok and not j_jargon else 0.0)), 4)
        style_warn_judge[cid] = {
            "evaluator_kind": "blind_subagent_judge",
            "judge_model_family": "google",
            "external_http_call_count": 0,
            "bundle_digest": "b" * 64,
            "artifact_sha256": art_sha,
            "normalized_unit_score": max(0.0, min(1.0, j_score)),
            "verdict": "PASS" if is_pass else "FAIL",
            "atomic_checks": {
                **h_checks,
                "cold_reader_jargon_free": j_jargon,
            },
        }

    records = store.load_records(partition="final_holdout")
    evaluator = IDEJudgeDriftEvaluator()

    rep_blocked = evaluator.evaluate(
        records, crit_swap_judge, judge_surface="resume_engine:executive_summary", partition="final_holdout"
    )
    assert rep_blocked.cohens_kappa == 1.0
    assert rep_blocked.passed is False
    assert rep_blocked.drift_detected is True
    assert any("CRITICAL_CHECK_FAR_EXCEEDED:unsupported_claim_absent" in r for r in rep_blocked.drift_codes)

    rep_warn = evaluator.evaluate(
        records, style_warn_judge, judge_surface="resume_engine:executive_summary", partition="final_holdout"
    )
    assert rep_warn.passed is True
    assert rep_warn.drift_detected is False
    assert any("ADVISORY_CHECK_KAPPA_LOW:cold_reader_jargon_free" in w for w in rep_warn.advisory_check_warnings)
