"""Unit tests for centralized `core-governance` Pure-White 14px `judge_v3_6check` Studio binding and CLI."""
from __future__ import annotations

import json
from pathlib import Path
import pytest

from apps_eval.graders.judge._core_governance_bridge import get_studio_session_contract
from apps_eval.graders.judge.gold_corpus import build_studio_blind_pool_dict, load_gold_candidates_jsonl
from apps_eval.graders.judge.studio_session_binder import (
    bind_centralized_judge_v3_studio,
    load_centralized_studio_html,
    sync_studio_store_to_human_provenance,
)
from ops_scripts.blind_human_grading_cli import (
    format_one_by_one_blind_chat_card,
    main as cli_main,
    parse_compact_human_grades,
)
from ops_scripts.curate_ide_judge_gold_corpus import (
    build_outreach_gold_candidates,
    build_resume_gold_candidates,
)
from ops_scripts.run_ide_judge_drift import (
    DEFAULT_RECEIPT_PATH,
    LIVE_DRIFT_SCORE_SCHEMA,
    build_live_drift_score_schema,
    compute_mechanical_drift_score_and_pass,
    score_candidate_cached,
)

REPO_ROOT = Path(__file__).resolve().parents[3]


def _write_studio_pool(tmp_path: Path, engine: str) -> Path:
    prefix = "resume" if engine == "resume_engine" else "outreach"
    cands = load_gold_candidates_jsonl(REPO_ROOT / "data" / "judge_calibration" / f"{prefix}_gold_candidates.v1.jsonl")
    pool_doc = build_studio_blind_pool_dict(cands, engine=engine, repo_root=REPO_ROOT)
    assert pool_doc["external_rubric_id"] == "external_judge_rubric_v2"
    pool_p = tmp_path / f"{prefix}_blind_pool.v1.json"
    pool_p.write_text(json.dumps(pool_doc, indent=2) + "\n", encoding="utf-8")
    return pool_p


def test_pure_white_centralized_studio_bundle_invariants() -> None:
    studio_html = load_centralized_studio_html()
    assert 'meta name="color-scheme" content="light only"' in studio_html
    assert "--bg-pure: #ffffff" in studio_html
    assert "judge_v3_6check" in studio_html
    assert "INV-JUDGE-CALIBRATION-STUDIO-UI-V2" in studio_html
    assert 'data-studio-theme="judge-royal"' in studio_html
    assert not (REPO_ROOT / "apps_eval" / "graders" / "judge" / "calibration_studio_server.py").exists()
    assert not (REPO_ROOT / "apps_eval" / "graders" / "judge" / "calibration_studio_template.py").exists()

    rg_items = build_resume_gold_candidates()
    lic_items = build_outreach_gold_candidates()
    assert len(rg_items) == 24
    assert len(lic_items) == 24
    assert LIVE_DRIFT_SCORE_SCHEMA["type"] == "object"
    assert DEFAULT_RECEIPT_PATH.name == "ide_judge_drift_receipt.json"

    for r in rg_items:
        tcard = r.target_job_card()
        assert tcard["target_company"]
        assert tcard["target_role"]
        assert tcard["target_mandate"]
        assert tcard["section_label"]

    from apps_eval.graders.judge.gold_corpus import load_external_stakeholder_rubric

    rg_rubric, _ = load_external_stakeholder_rubric("resume_engine", repo_root=REPO_ROOT)
    bound_schema = build_live_drift_score_schema(rg_rubric)
    assert bound_schema["required"][0] == "rationale"

    mech_score, mech_pass, _, _ = compute_mechanical_drift_score_and_pass(
        {
            "rationale": "Stretched metric detected despite high holistic score.",
            "dimension_scores": {
                "role_mandate_fit": 5,
                "claim_credibility_and_grounding": 5,
                "executive_signal_density": 5,
                "authentic_human_voice": 5,
                "decision_usefulness": 5,
            },
            "hard_fail_flags": {
                "fabricated_or_stretched_metric": True,
                "jd_parrot_mimicry": False,
                "ai_slop_or_filler": False,
                "scope_or_employer_distortion": False,
            },
            "judge_score_1_5": 4.9,
            "judge_pass": True,
        },
        rg_rubric,
    )
    assert mech_score == 5.0
    assert mech_pass is False


def test_compact_human_grades_parser_and_chat_card(tmp_path: Path) -> None:
    parsed = parse_compact_human_grades("F=5, C=4, R=4, A=4, Verdict=PASS")
    assert parsed == {
        "factual_faithfulness": 5,
        "completeness_and_relevance": 4,
        "cold_reader_clarity": 4,
        "actionability_and_proportion": 4,
    }
    pool_path = _write_studio_pool(tmp_path, "resume_engine")
    pool_doc = json.loads(pool_path.read_text(encoding="utf-8"))
    rubric_doc = json.loads(
        (REPO_ROOT / "config" / "governance" / "external_judge_rubric_v2.json").read_text(encoding="utf-8")
    )
    card = format_one_by_one_blind_chat_card(pool_doc["items"][0], rubric_doc)
    assert "Blind Human Calibration Item" in card
    assert "Source Evidence Excerpts" in card

    rg_item = build_resume_gold_candidates()[0]
    from apps_eval.graders.judge.gold_corpus import canonical_sha256

    # The cache is keyed by the judge model AND its effort: a pairing effort change re-scores instead of
    # silently reusing verdicts produced at another effort.
    ck = canonical_sha256(
        {"item_digest": rg_item.item_digest(), "rubric_sha256": "rsha", "model_slug": "gpt-5.6-luna", "effort": "medium"}
    )
    cache = {ck: {"item_id": rg_item.item_id, "judge_score_1_5": 4.8, "judge_pass": True}}
    cached_res = score_candidate_cached(
        rg_item,
        model_slug="gpt-5.6-luna",
        effort="medium",
        rubric_doc=rubric_doc,
        rubric_sha256="rsha",
        cache=cache,
    )
    assert cached_res["judge_pass"] is True


def test_centralized_studio_session_binding_save_and_quarantine(tmp_path: Path) -> None:
    pool_path = _write_studio_pool(tmp_path, "resume_engine")
    store_path = tmp_path / "studio_labels.json"
    data_dir = tmp_path / "plugin_data"

    bound = bind_centralized_judge_v3_studio(
        pool_path,
        store_path=store_path,
        annotator_id="human-exec-rater",
        seed=20260417,
        data_dir=data_dir,
    )
    assert bound["status"] == "PASS"
    assert bound["mode"] == "judge_v3_6check"
    state = bound["state"]
    assert state["global_passages_target"] == 24
    assert state["total_batches"] == 3
    assert len(state["cases"]) == 10
    first_item = state["cases"][0]
    second_item = state["cases"][1]

    sc = get_studio_session_contract()
    all_yes = {chk["id"]: True for chk in state["atomic_check_specs"]}
    state_after_1 = sc.persist_judge_v3_6check_label(
        pool_path,
        store_path,
        session_sha256=state["session_sha256"],
        case_id=first_item["case_id"],
        atomic_checks=all_yes,
        verdict="PASS",
        note="Strong grounded executive section.",
        annotator_id="human-exec-rater",
    )
    c1 = next(c for c in state_after_1["cases"] if c["case_id"] == first_item["case_id"])
    assert c1["verdict"] == "PASS"
    assert c1["normalized_human_score"] == 1.0

    state_after_2 = sc.persist_judge_v3_6check_label(
        pool_path,
        store_path,
        session_sha256=state_after_1["session_sha256"],
        case_id=second_item["case_id"],
        verdict="Q",
        quarantine_reason="ABSTAIN_INSUFFICIENT_EVIDENCE",
        note="Need extra contract context.",
        annotator_id="human-exec-rater",
    )
    c2 = next(c for c in state_after_2["cases"] if c["case_id"] == second_item["case_id"])
    assert c2["verdict"] == "Q"
    assert c2["quarantine_reason"] == "ABSTAIN_INSUFFICIENT_EVIDENCE"


def test_cli_judge_calibrate_ui_check_only_and_grade(tmp_path: Path) -> None:
    pool_path = _write_studio_pool(tmp_path, "outreach_engine")
    store_path = tmp_path / "cli_labels.json"
    with pytest.raises(SystemExit):
        cli_main(["judge-calibrate-ui", "--pool", str(pool_path), "--port", "8765"])
    rc_ui = cli_main(
        [
            "judge-calibrate-ui",
            "--pool",
            str(pool_path),
            "--store-path",
            str(store_path),
            "--annotator",
            "human-exec-rater",
            "--check-only",
        ]
    )
    assert rc_ui == 0

    pool_doc = json.loads(pool_path.read_text(encoding="utf-8"))
    item = pool_doc["items"][0]
    rc_grade = cli_main(
        [
            "judge-calibrate-grade",
            "--case-id",
            item["case_id"],
            "--surface",
            item["judge_surface"],
            "--partition",
            item["partition"],
            "--topic-family",
            item["topic_family"],
            "--artifact-sha256",
            item["artifact_sha256"],
            "--grades",
            "F=4,C=4,R=4,A=4",
            "--verdict",
            "PASS",
            "--annotator",
            "human-exec-rater",
            "--store-path",
            str(store_path),
        ]
    )
    assert rc_grade == 0
    q_item = pool_doc["items"][1]
    rc_q = cli_main(
        [
            "judge-calibrate-grade",
            "--case-id",
            q_item["case_id"],
            "--surface",
            q_item["judge_surface"],
            "--partition",
            q_item["partition"],
            "--topic-family",
            q_item["topic_family"],
            "--artifact-sha256",
            q_item["artifact_sha256"],
            "--quarantine",
            "STRAWMAN_BENCHMARK_ITEM",
            "--annotator",
            "human-exec-rater",
            "--store-path",
            str(store_path),
        ]
    )
    assert rc_q == 0
    saved = json.loads(store_path.read_text(encoding="utf-8"))
    assert len(saved["records"]) == 1
    assert saved["records"][0]["external_rubric_id"] == "external_judge_rubric_v2"
    assert len(saved["quarantined_records"]) == 1
    assert saved["quarantined_records"][0]["reason"] == "STRAWMAN_BENCHMARK_ITEM"


def test_studio_sync_to_human_provenance_and_real_multibullet_blocks(tmp_path: Path) -> None:
    rg_items = {r.item_id: r for r in build_resume_gold_candidates()}
    assert rg_items["rg_gold_015"].candidate_text.count("BCBS 239") == 2
    assert rg_items["rg_gold_015"].candidate_text.count("$10M") == 2
    assert "DevSecOps" in rg_items["rg_gold_019"].candidate_text
    assert rg_items["rg_gold_023"].candidate_text.count("20% joint revenue growth") == 2

    store_path = tmp_path / "studio_labels.json"
    pool_path = _write_studio_pool(tmp_path, "resume_engine")
    pool_doc = json.loads(pool_path.read_text(encoding="utf-8"))
    first_item = pool_doc["items"][0]
    rc_grade = cli_main(
        [
            "judge-calibrate-grade",
            "--case-id",
            first_item["case_id"],
            "--surface",
            first_item["judge_surface"],
            "--partition",
            first_item["partition"],
            "--topic-family",
            first_item["topic_family"],
            "--artifact-sha256",
            first_item["artifact_sha256"],
            "--grades",
            "F=5,C=5,R=5,A=5",
            "--verdict",
            "PASS",
            "--annotator",
            "amit.ayer",
            "--store-path",
            str(store_path),
        ]
    )
    assert rc_grade == 0
    ledger_path = tmp_path / "resume_human_gold.v1.jsonl"
    adjudicated_path = tmp_path / "resume_human_adjudicated.v1.json"
    sync_res = sync_studio_store_to_human_provenance(
        store_path,
        engine="resume_engine",
        ledger_path=ledger_path,
        adjudicated_path=adjudicated_path,
        repo_root=REPO_ROOT,
    )
    assert sync_res["ok"] is True
    assert sync_res["adjudicated_count"] == 1
    assert sync_res["intra_rater_repeat_kappa"] == 0.0
    assert sync_res["repeat_pairs_evaluated"] == 0


def test_ungraded_null_checks_partial_save_guard_unhinted_prompts_and_repeat_kappa(tmp_path: Path) -> None:
    from apps_eval.graders.judge.gold_corpus import GoldCandidateRecord, validate_unhinted_blind_prompts

    rg_items = build_resume_gold_candidates()
    lic_items = build_outreach_gold_candidates()
    assert validate_unhinted_blind_prompts([*rg_items, *lic_items]) == []

    bad_rec = GoldCandidateRecord(
        item_id="bad_hint_001",
        engine="outreach_engine",
        judge_family="executive_judge_panel",
        expected_tier="subtle_defect",
        expected_pass=False,
        target_context="Evaluate whether this email fabricates a prior conference meeting?",
        candidate_text=lic_items[0].candidate_text,
        allowed_facts=lic_items[0].allowed_facts,
    )
    assert len(validate_unhinted_blind_prompts([bad_rec])) == 1

    pool_30 = REPO_ROOT / "evals" / "blind_holdout_pool_v2.json"
    store_path = tmp_path / "studio_30_labels.json"
    data_dir = tmp_path / "judge_plugin_data"
    bound = bind_centralized_judge_v3_studio(pool_30, store_path=store_path, data_dir=data_dir)
    assert bound["resource_uri"] == "ui://judge-calibration/app.html"
    assert (data_dir / "active_judge_session.json").exists()
    state = bound["state"]
    assert state["global_passages_target"] == 30
    assert state["total_batches"] == 3
    first_case = state["cases"][0]
    assert all(v is None for v in first_case["atomic_checks"].values())
    assert first_case["normalized_human_score"] is None
    for forbidden_ui_key in ("partition", "is_repeat_anchor", "canonical_case_id"):
        assert forbidden_ui_key not in first_case

    sc = get_studio_session_contract()
    partial_checks = {chk["id"]: True for chk in state["atomic_check_specs"]}
    partial_checks[state["atomic_check_specs"][-1]["id"]] = None
    with pytest.raises(ValueError, match="INCOMPLETE_ATOMIC_CHECKS"):
        sc.persist_judge_v3_6check_label(
            pool_30,
            store_path,
            session_sha256=state["session_sha256"],
            case_id=first_case["case_id"],
            atomic_checks=partial_checks,
            verdict="PASS",
            annotator_id="amit.ayer",
        )

    pool_doc = json.loads(pool_30.read_text(encoding="utf-8"))
    rep_anchor = next(it for it in pool_doc["items"] if it.get("is_repeat_anchor") and it["case_id"].startswith("rg_"))
    canon_id = rep_anchor["canonical_case_id"]
    all_yes = {chk["id"]: True for chk in state["atomic_check_specs"]}
    for target_cid in (canon_id, rep_anchor["case_id"]):
        idx = next(i for i, it in enumerate(pool_doc["items"]) if it["case_id"] == target_cid)
        b_idx = (idx // 10) + 1
        st = sc.build_judge_v3_6check_ui_state(pool_30, store_path, batch_index=b_idx, repo_label="agents")
        sc.persist_judge_v3_6check_label(
            pool_30,
            store_path,
            batch_index=b_idx,
            session_sha256=st["session_sha256"],
            case_id=target_cid,
            atomic_checks=all_yes,
            verdict="PASS",
            note="Consistent repeat verification.",
            annotator_id="amit.ayer",
        )
    sync_res = sync_studio_store_to_human_provenance(
        store_path,
        engine="resume_engine",
        ledger_path=tmp_path / "rg_ledger.jsonl",
        adjudicated_path=tmp_path / "rg_adj.json",
        repo_root=REPO_ROOT,
    )
    assert sync_res["adjudicated_count"] == 1
    assert sync_res["repeat_pairs_evaluated"] == 1
    assert sync_res["intra_rater_repeat_kappa"] == 1.0

