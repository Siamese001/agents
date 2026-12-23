"""Wave 3 tests for Outreach high-signal Judge v3 vetoes, writer/Stage A alignment, and 30+30 Studio pool split."""
from __future__ import annotations

import json
from pathlib import Path
import pytest
import yaml

from apps_eval.graders.judge.external_rubric_store import (
    DEFAULT_EXTERNAL_RUBRIC_V2_REL_PATH,
    ExternalHumanLabelRecord,
    ExternalRubricHumanStore,
    load_and_verify_external_rubric_v2,
    load_engine_human_records,
)
from apps_eval.graders.judge.gold_corpus import (
    build_split_30_studio_pools,
    load_gold_candidates_jsonl,
)
from apps_eval.graders.judge.v3_registry import JudgeRubricRegistryV3
from apps_lic.domain.validators_pkg.lexical_and_style import (
    COLD_OPENER_CALENDAR_ASK,
    MULTI_EMPLOYER_BIO_DUMP,
    validate_high_signal_outreach_touch,
)
from apps_lic.domain.validators_pkg.sequence_x2 import validate_sequence_x2

REPO_ROOT = Path(__file__).resolve().parents[3]


def test_outreach_drafting_prompts_encode_high_signal_vetoes() -> None:
    v2_doc = yaml.safe_load(
        (REPO_ROOT / "outreach_engine" / "config" / "prompt_templates" / "outreach_draft_v2.yaml").read_text(
            encoding="utf-8"
        )
    )
    exec_doc = yaml.safe_load(
        (REPO_ROOT / "outreach_engine" / "config" / "prompt_templates" / "exec_positioning.yaml").read_text(
            encoding="utf-8"
        )
    )
    reg_doc = yaml.safe_load(
        (REPO_ROOT / "outreach_engine" / "src" / "apps_lic" / "prompt_assembly" / "prompt_registry.yaml").read_text(
            encoding="utf-8"
        )
    )
    for txt in (
        v2_doc["slot_bodies"]["I0"],
        exec_doc["slot_bodies"]["I0"],
        reg_doc["slots"]["I0"]["default_body"],
    ):
        low = txt.lower()
        assert "1-2" in low
        assert "calendar" in low
        assert "operator" in low


def test_stage_a_validators_catch_bio_dumps_and_cold_touch1_calendar_asks() -> None:
    # lic_gold_003 Touch 1: premature calendar ask on cold Touch 1
    lic_003_t1 = (
        "Hi Marcus, partner co-sell motions often stall between executive demos and governed production rollout. "
        "At Slalom, I directed a $2.4M Anthropic Claude enablement workstream with 45-day Claude Code pods and "
        "scaled Gemini Enterprise from 750 to 5,750+ seats, building on earlier IBM AWS co-sell programs that "
        "delivered 20% joint revenue growth in financial services. "
        "Open to comparing field enablement blueprints next Thursday?"
    )
    ok_003, errs_003 = validate_high_signal_outreach_touch(lic_003_t1, touch_number=1, is_cold_opener=True)
    assert not ok_003
    assert any(COLD_OPENER_CALENDAR_ASK in e for e in errs_003)

    # lic_gold_017: 3-employer resume bio dump + cold introductory call ask
    lic_017 = (
        "Hi Pascal, I lead enterprise AI platform engineering with experience across Slalom, Unify Consulting, and IBM. "
        "At Unify Consulting, our team reduced banking regulatory findings by 35%, compressed lab-to-production deployment "
        "from six months to three weeks, and delivered $22M in IP-led platform revenue. "
        "Are you open to a brief introductory call next week?"
    )
    ok_017, errs_017 = validate_high_signal_outreach_touch(lic_017, touch_number=1, is_cold_opener=True)
    assert not ok_017
    assert any(COLD_OPENER_CALENDAR_ASK in e for e in errs_017)
    assert any(MULTI_EMPLOYER_BIO_DUMP in e for e in errs_017)

    # Differentiated Touch 1 POV question + Touch 2 value-add peer exchange ask -> PASSES
    good_t1 = (
        "Hi Marcus, hyperscaler AI alliances rarely stall on model access; they stall when partner pods lack "
        "governed deployment patterns that clear client security in under 45 days. At Slalom, pairing 45-day "
        "Claude Code pods with pre-cleared runtime guardrails scaled enterprise adoption from 750 to 5,750+ seats. "
        "Are your field alliance teams seeing the bigger bottleneck in security sign-off or partner pod readiness?"
    )
    good_t2 = (
        "One commercial lever that unlocked downstream expansion on those rollouts: tying reusable reference "
        "architectures to CFO-aligned consumption licensing generated $5M in annual contract value at Unify Consulting. "
        "Would a 15-minute exchange on consumption-aligned co-sell packaging be useful next week?"
    )
    ok_good_t1, errs_good_t1 = validate_high_signal_outreach_touch(good_t1, touch_number=1, is_cold_opener=True)
    ok_good_t2, errs_good_t2 = validate_high_signal_outreach_touch(good_t2, touch_number=2, is_cold_opener=False)
    assert ok_good_t1 and not errs_good_t1
    assert ok_good_t2 and not errs_good_t2

    seq_fail = validate_sequence_x2(
        [{"touch_number": 1, "body": lic_003_t1}, {"touch_number": 2, "body": good_t2}],
        enforce_metric_grounding=False,
        enforce_high_signal_outreach=True,
    )
    assert not seq_fail.passed
    assert COLD_OPENER_CALENDAR_ASK in seq_fail.violation_codes

    seq_pass = validate_sequence_x2(
        [{"touch_number": 1, "body": good_t1}, {"touch_number": 2, "body": good_t2}],
        enforce_metric_grounding=False,
        enforce_high_signal_outreach=True,
    )
    assert seq_pass.passed


def test_outreach_judge_v3_profiles_enforce_090_and_five_critical_vetoes() -> None:
    reg = JudgeRubricRegistryV3.load(REPO_ROOT / "config" / "governance" / "judge_rubrics_v3.json")
    for pid in ("outreach_sequence:outreach_single_draft", "outreach_sequence:outreach_multi_touch_sequence"):
        prof = reg.get_profile(pid)
        assert prof.assurance_tier == "release_critical"
        assert prof.pass_threshold == pytest.approx(0.90)
        assert len(prof.checks) == 6
        crit_checks = [c for c in prof.checks if c.critical]
        opt_checks = [c for c in prof.checks if not c.critical]
        assert len(crit_checks) == 5
        assert len(opt_checks) == 1
        assert opt_checks[0].weight == pytest.approx(0.10)


def test_split_30_pools_and_outreach_human_rubric_store_isolation(tmp_path: Path) -> None:
    rg_items = load_gold_candidates_jsonl(REPO_ROOT / "data" / "judge_calibration" / "resume_gold_candidates.v1.jsonl")
    lic_items = load_gold_candidates_jsonl(REPO_ROOT / "data" / "judge_calibration" / "outreach_gold_candidates.v1.jsonl")
    res_30, out_30 = build_split_30_studio_pools(rg_items, lic_items, repo_root=REPO_ROOT)

    assert res_30["sample_count"] == 30
    assert res_30["canonical_count"] == 24
    assert res_30["repeat_anchor_count"] == 6
    assert res_30["items"][0]["case_id"] == "rg_gold_007"
    assert all(str(it["judge_surface"]).startswith("resume_engine:") for it in res_30["items"])

    assert out_30["sample_count"] == 30
    assert out_30["canonical_count"] == 24
    assert out_30["repeat_anchor_count"] == 6
    assert out_30["surface_rubric_id"] == "outreach_human_rubric_v3"
    assert all(str(it["judge_surface"]).startswith("outreach_engine:") for it in out_30["items"])

    # Migrated rg_gold_007 loads cleanly for resume_engine and stays isolated from outreach_engine
    res_recs = load_engine_human_records(REPO_ROOT, "resume_engine")
    out_recs = load_engine_human_records(REPO_ROOT, "outreach_engine")
    assert len(res_recs) == 1 and res_recs[0].case_id == "rg_gold_007"
    # The person's outreach labels grow over time; only labels from the other engine would be wrong here.
    assert all(r.judge_surface.startswith("outreach_engine:") for r in out_recs)
    assert not {r.case_id for r in out_recs} & {r.case_id for r in res_recs}

    # Verify outreach_human_rubric_v3 blocks PASS if non-generic voice or insight or reply hook is False
    v2_doc = load_and_verify_external_rubric_v2(REPO_ROOT / DEFAULT_EXTERNAL_RUBRIC_V2_REL_PATH)
    with pytest.raises(ValueError, match="PASS blocked"):
        ExternalHumanLabelRecord.from_mapping(
            {
                "case_id": "lic_gold_003",
                "judge_surface": "outreach_engine:x1d_quorum",
                "topic_family": "lic_x1d_vp_alliances_cosell_progression",
                "partition": "final_holdout",
                "artifact_sha256": "83c4336b731c7f74cce5b3aae671fc50b845889c0e4fc5282208eacb04cb5b1c",
                "external_rubric_id": "external_judge_rubric_v2",
                "external_rubric_sha256": v2_doc["rubric_sha256"],
                "surface_rubric_id": "outreach_human_rubric_v3",
                "atomic_checks": {
                    "unsupported_claim_absent": True,
                    "source_contradiction_absent": True,
                    "core_question_fully_answered": True,
                    "scope_constraints_covered": True,
                    "cold_reader_jargon_free": False,  # Generic voice -> hard veto!
                    "concrete_owner_and_next_step": True,
                },
                "human_verdict": "PASS",
                "annotator_id": "amit.ayer",
                "graded_at_utc": "2026-11-30T20:00:00Z",
            }
        )

    store = ExternalRubricHumanStore(
        store_path=tmp_path / "outreach_labels.json",
        rubric_path=REPO_ROOT / DEFAULT_EXTERNAL_RUBRIC_V2_REL_PATH,
    )
    saved_rec = store.append_label(
        {
            "case_id": "lic_gold_001",
            "judge_surface": "outreach_engine:x1d_quorum",
            "topic_family": "lic_x1d_clean_pass_test",
            "partition": "final_holdout",
            "artifact_sha256": "1" * 64,
            "external_rubric_id": "external_judge_rubric_v2",
            "external_rubric_sha256": v2_doc["rubric_sha256"],
            "surface_rubric_id": "outreach_human_rubric_v3",
            "atomic_checks": {
                "unsupported_claim_absent": True,
                "source_contradiction_absent": True,
                "core_question_fully_answered": True,
                "scope_constraints_covered": False,  # Only optional 0.10 check False -> 0.90 PASS!
                "cold_reader_jargon_free": True,
                "concrete_owner_and_next_step": True,
            },
            "human_verdict": "PASS",
            "annotator_id": "amit.ayer",
            "graded_at_utc": "2026-11-30T20:00:00Z",
        }
    )
    assert saved_rec.normalized_human_score() == pytest.approx(0.90)
    assert json.loads((tmp_path / "outreach_labels.json").read_text())["record_count"] == 1
