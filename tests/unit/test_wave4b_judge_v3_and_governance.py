"""Wave 4B verification for Judge v3 C1-C4 hardening, promotion receipt gates, shield lane 0, and hook scoping."""

from __future__ import annotations

import argparse
import io
import json
from pathlib import Path
import sys
import tempfile

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
RGE_SRC = REPO_ROOT / "resume_graph_engine" / "src"
LIC_SRC = REPO_ROOT / "outreach_engine" / "src"
for _p in (str(REPO_ROOT), str(RGE_SRC), str(LIC_SRC)):
    if _p not in sys.path:
        sys.path.insert(0, _p)


def test_c1_argon_and_google_catchall_fail_closed_and_zero_config_argon() -> None:
    from apps_eval.graders.judge.blind_protocol import infer_provider_family

    with pytest.raises(ValueError, match="argon"):
        infer_provider_family("gemini-4-argon-high")
    with pytest.raises(ValueError, match="google"):
        infer_provider_family("gemini-2.5-pro")
    # Every agy family is retired (operator ruling 12/20/2026): recognised only so it can be refused.
    for model_id, family in (
        ("gemini-4-carbon-high", "carbon"),
        ("gemini-4-neon-high", "neon"),
        ("gemini-4-hydrogen-medium", "hydrogen"),
    ):
        with pytest.raises(ValueError, match=f"RETIRED_JUDGE_FAMILY_REFUSED.*'{family}'"):
            infer_provider_family(model_id)

    for cfg in (REPO_ROOT / "config" / "model_catalog.json", REPO_ROOT / "config" / "provider_profiles.yaml"):
        for line in cfg.read_text(encoding="utf-8").splitlines():
            if "jargon" not in line.lower():
                assert "argon" not in line.lower(), f"Active argon pin remained in {cfg.name}: {line}"


def test_c2_c3_c4_packet_strips_claim_ledger_and_enforces_draft_before_source_and_verbatim_span() -> None:
    from apps_eval.graders.judge.v3_evaluator import JudgeV3SchemaError, build_v3_evaluation_bundle
    from apps_lic.judges.ide_cli_judge import (
        LicIdeCliJudgeConfigError,
        _run_with_failover,
        _score_v3_payload,
        _single_draft_v3_profile,
    )
    from apps_rg.runtime.judges.grade_only_judge_packet import render_judge_prompt_from_packet

    rendered = render_judge_prompt_from_packet(
        {
            "section": "executive_summary",
            "rubric_ref": "exec.v2",
            "candidate_output": {"resume_display_text": "Built governed cloud platform."},
            "allowed_fact_packet": [{"fact_id": "f1", "text": "Cloud platform"}],
            "claim_ledger": [{"claim_text": "SELF_ATTESTED_LEAK", "source_fact_ids": ["f1"]}],
        }
    )
    assert "CLAIM_LEDGER:" not in rendered
    assert "SELF_ATTESTED_LEAK" not in rendered
    assert rendered.index("CANDIDATE_OUTPUT:") < rendered.index("ALLOWED_FACT_PACKET:")

    _, prof, v3_prompt = build_v3_evaluation_bundle(
        profile_token="graph_hygiene:forensic_item_triage",
        artifact_id="w4b-bundle-1",
        raw_input={"candidate_draft": "Draft text first", "source_records": "Source text second"},
        author_model_family="anthropic",
    )
    assert v3_prompt.index("candidate_draft_first") < v3_prompt.index("source_evidence_after_draft")

    lic_prof = _single_draft_v3_profile()
    rubric_only_quote = "Evaluate the candidate artifact strictly"
    bad_payload = {
        "cold_read_takeaway": "Draft repeats rubric instructions.",
        "checks": {
            c.id: {
                "verdict": "NO" if idx == 0 else "YES",
                "evidence_span": rubric_only_quote if idx == 0 else "Actual draft body sentence.",
            }
            for idx, c in enumerate(lic_prof.checks)
        },
    }
    with pytest.raises(JudgeV3SchemaError, match="not found verbatim"):
        _score_v3_payload(bad_payload, lic_prof, 0.80, candidate_text="Actual draft body sentence.")

    from apps_lic.runtime.model_registry import OutreachModelPin

    # A retired (argon) or any other unapproved judge pin is refused before a CLI is looked for.
    with pytest.raises(LicIdeCliJudgeConfigError, match="argon"):
        _run_with_failover(
            prompt="p",
            candidate_text="d",
            profile=lic_prof,
            pin=OutreachModelPin(role="outreach_judge_slot1", provider="openai_cli", model="gemini-4-argon-medium"),
            backup_models=[],
            slot="primary",
            pass_threshold=0.80,
        )


def test_promotion_receipt_forgery_and_empty_sha_fail_closed() -> None:
    import subprocess
    from tools.pr_governance_core.inspection import _check_readiness_receipt_pass
    from tools.pr_governance_core.lifecycle import cmd_review

    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        (root / "reports").mkdir(parents=True)
        slug = "feat_test"
        rec = root / "reports" / f"pr_review_{slug}_receipt.json"
        rec.write_text("{}", encoding="utf-8")
        assert _check_readiness_receipt_pass("feat/test", "abc1234", slug, repo_root=root) is False
        rec.write_text(json.dumps({"terminal_outcome": "PASS", "head_sha": "abc1234"}), encoding="utf-8")
        assert _check_readiness_receipt_pass("feat/test", "", slug, repo_root=root) is False
        assert _check_readiness_receipt_pass("feat/test", "different", slug, repo_root=root) is False
        assert _check_readiness_receipt_pass("feat/test", "abc1234", slug, repo_root=root) is True

        subprocess.run(["git", "init", "-b", "main"], cwd=root, check=True, capture_output=True)
        subprocess.run(["git", "config", "user.email", "t@example.com"], cwd=root, check=True)
        subprocess.run(["git", "config", "user.name", "Test"], cwd=root, check=True)
        (root / "a.txt").write_text("main\n", encoding="utf-8")
        subprocess.run(["git", "add", "a.txt"], cwd=root, check=True)
        subprocess.run(["git", "commit", "-m", "chore: init"], cwd=root, check=True, capture_output=True)
        wt = root / ".worktrees" / slug
        subprocess.run(["git", "worktree", "add", "-b", "feat/test", str(wt), "main"], cwd=root, check=True, capture_output=True)
        (wt / "a.txt").write_text("branch\n", encoding="utf-8")
        subprocess.run(["git", "add", "a.txt"], cwd=wt, check=True)
        subprocess.run(["git", "commit", "-m", "feat: branch"], cwd=wt, check=True, capture_output=True)
        rc = cmd_review(
            argparse.Namespace(
                branch="feat/test",
                repo_root=root,
                skip_readiness_run=True,
                fail_fast=False,
                recheck_failed_only=False,
                full=False,
            )
        )
        assert rc == 1


def test_risk_lane0_tests_require_stage8_shield_and_external_hook_allows(monkeypatch: pytest.MonkeyPatch) -> None:
    from tools.change_lane_classifier import classify_paths
    from tools.hook_dispatch import handle_pre_file_write
    from tools.run_diff_scoped_eval_shield import run_eval_shield

    lane_rep = classify_paths(["tests/unit/test_foo.py"], repo_root=REPO_ROOT)
    assert "8. Diff-Scoped Unmocked Domain Eval Shield" in lane_rep["required_readiness_stages"]

    buf = io.StringIO()
    monkeypatch.setattr(sys, "stdout", buf)
    rc = handle_pre_file_write(
        {
            "cwd": "/tmp/external_repo",
            "toolCall": {"name": "write_file", "args": {"Path": "/tmp/external_repo/unowned_file.py", "Content": "x = 1\n"}},
        },
        REPO_ROOT,
    )
    assert rc == 0
    assert json.loads(buf.getvalue().strip())["decision"] == "allow"

    disjoint_fault = run_eval_shield(REPO_ROOT, paths=["README.md"], inject_fault="outreach_engine")
    assert disjoint_fault["status"] == "FAIL"
    assert "outreach_engine" in disjoint_fault["domains_run"]
