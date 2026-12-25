"""Unit and adversarial edge-case tests for tools/change_lane_classifier.py."""

from __future__ import annotations

from pathlib import Path

from tools.change_lane_classifier import classify_paths, load_risk_lanes_policy

REPO_ROOT = Path(__file__).resolve().parents[2]


def test_lane0_docs_and_tests_only() -> None:
    report = classify_paths(
        ["docs/architecture/overview.md", "tests/unit/test_example.py"],
        repo_root=REPO_ROOT,
    )
    assert report["effective_lane"] == 0
    assert report["lanes_touched"] == [0]
    assert report["unrecognized_paths"] == []
    assert report["self_referential_lock"] is False
    assert report["advisories"] == []


def test_lane1_standard_application_module() -> None:
    report = classify_paths(
        ["outreach_engine/src/campaign.py", "apps_research/src/search.py"],
        repo_root=REPO_ROOT,
    )
    assert report["effective_lane"] == 1
    assert report["lanes_touched"] == [1]
    assert report["unrecognized_paths"] == []


def test_lane2_critical_fact_inventory_and_judges() -> None:
    report = classify_paths(
        [
            "resume_graph_engine/src/apps_rg/fact_inventory/ibm_role_episode_bundles.json",
            "resume_graph_engine/src/apps_rg/runtime/judges/executive_summary_x1d.py",
        ],
        repo_root=REPO_ROOT,
    )
    assert report["effective_lane"] == 2
    assert report["lanes_touched"] == [2]
    import json

    lane2_stages = json.loads((REPO_ROOT / "config/governance/risk_lanes_policy.json").read_text(encoding="utf-8"))["lanes"]["2"]["readiness_stages"]
    assert report["required_readiness_stages"] == lane2_stages


def test_unrecognized_path_escalates_fail_closed_to_lane2() -> None:
    report = classify_paths(
        ["mystery_top_level_dir/unmapped_script.py"],
        repo_root=REPO_ROOT,
    )
    assert report["effective_lane"] == 2
    assert report["unrecognized_paths"] == ["mystery_top_level_dir/unmapped_script.py"]
    codes = {a["code"] for a in report["advisories"]}
    assert "UNRECOGNIZED_PATH_ESCALATED" in codes


def test_mixed_lane_escalates_to_highest_lane_with_advisories() -> None:
    report = classify_paths(
        [
            "docs/readme_note.md",
            "outreach_engine/src/campaign.py",
            ".agents/rules/risk-tiered-change-lanes.md",
        ],
        repo_root=REPO_ROOT,
    )
    assert report["effective_lane"] == 2
    assert report["lanes_touched"] == [0, 1, 2]
    codes = {a["code"] for a in report["advisories"]}
    assert "MIXED_RISK_LANES" in codes
    assert "LANE2_GOVERNANCE_ESCALATION" in codes


def test_self_referential_policy_and_classifier_cannot_downgrade() -> None:
    tampered_policy = dict(load_risk_lanes_policy(REPO_ROOT))
    tampered_policy["default_unrecognized_lane"] = 0
    tampered_policy["self_referential_immutable_paths"] = []
    report = classify_paths(
        ["config/governance/risk_lanes_policy.json", "tools/change_lane_classifier.py"],
        repo_root=REPO_ROOT,
        policy=tampered_policy,
    )
    assert report["effective_lane"] == 2
    assert report["self_referential_lock"] is True
    assert set(report["self_referential_paths"]) == {
        "config/governance/risk_lanes_policy.json",
        "tools/change_lane_classifier.py",
    }


def test_soft_batch_advisories_are_non_blocking() -> None:
    many_files = [f"outreach_engine/src/mod_{i}.py" for i in range(25)]
    report = classify_paths(many_files, repo_root=REPO_ROOT, churn_loc=750)
    assert report["effective_lane"] == 1
    assert report["two_sided_author_checker_diff"] is False
    assert report["requires_human_approval"] is False
    codes = {a["code"] for a in report["advisories"]}
    assert "SOFT_BATCH_PROD_FILES" not in codes
    assert "SOFT_BATCH_CHURN_LOC" in codes
    assert all(a["severity"] == "advisory" for a in report["advisories"])

    explicit_pol = dict(load_risk_lanes_policy(REPO_ROOT))
    explicit_pol["soft_caps"] = {**dict(explicit_pol.get("soft_caps") or {}), "advisory_max_production_files": 8}
    report_explicit = classify_paths(many_files[:10], repo_root=REPO_ROOT, policy=explicit_pol)
    assert "SOFT_BATCH_PROD_FILES" in {a["code"] for a in report_explicit["advisories"]}


def test_checker_lock_and_two_sided_author_checker_diff_detection() -> None:
    # One-sided consumer diff is NOT flagged
    one_sided = classify_paths(
        ["resume_graph_engine/src/apps_rg/runtime/sections/executive_summary_v2/x2_invariants.py"],
        repo_root=REPO_ROOT,
    )
    assert one_sided["checker_lock"] is False
    assert one_sided["two_sided_author_checker_diff"] is False
    assert one_sided["requires_human_approval"] is False

    # Planted-defect test file alone is checker-locked to Lane 2 and requires human approval
    planted_only = classify_paths(
        ["tests/unit/test_drift_gate_planted_defects.py"],
        repo_root=REPO_ROOT,
    )
    assert planted_only["effective_lane"] == 2
    assert planted_only["checker_lock"] is True
    assert planted_only["requires_human_approval"] is True
    assert planted_only["two_sided_author_checker_diff"] is False

    # Two-sided diff touching both scanner/checker and consumer code is flagged
    two_sided = classify_paths(
        [
            "tools/ssot_hardcoding_scanner.py",
            "resume_graph_engine/src/apps_rg/runtime/sections/executive_summary_v2/x2_invariants.py",
        ],
        repo_root=REPO_ROOT,
    )
    assert two_sided["effective_lane"] == 2
    assert two_sided["checker_lock"] is True
    assert two_sided["two_sided_author_checker_diff"] is True
    assert two_sided["requires_human_approval"] is True
    codes = {a["code"] for a in two_sided["advisories"]}
    assert "TWO_SIDED_AUTHOR_CHECKER_DIFF" in codes


def test_resume_preflight_gate_and_its_acknowledgments_are_checker_locked() -> None:
    """Stage 13 judges the résumé engine; it, its runner and its new-check acknowledgments are locked.

    A branch that changes the replay gate, its runner or the acknowledgment list (alone or together
    with the engine code the gate replays) needs a human yes, so a branch can never quietly widen
    what the gate forgives for its own code.
    """
    locked = (
        "tools/resume_model_free_preflight_gate.py",
        "ops_scripts/resume_model_free_preflight.py",
        "config/governance/resume_preflight_new_gate_acknowledgments.json",
        "config/governance/resume_preflight_corrected_check_acknowledgments.json",
        "config/governance/resume_preflight_withdrawn_result_acknowledgments.json",
        "config/governance/resume_preflight_changed_headline_limit_acknowledgments.json",
    )
    policy = load_risk_lanes_policy(REPO_ROOT)
    for path in locked:
        assert path in policy["checker_locked_paths"], path
        alone = classify_paths([path], repo_root=REPO_ROOT)
        assert alone["effective_lane"] == 2, path
        assert alone["checker_lock"] is True, path
        assert alone["requires_human_approval"] is True, path

    with_engine = classify_paths(
        [
            "config/governance/resume_preflight_new_gate_acknowledgments.json",
            "resume_graph_engine/src/apps_rg/runtime/sections/executive_summary_v2/x2_invariants.py",
        ],
        repo_root=REPO_ROOT,
    )
    assert with_engine["checker_lock"] is True
    assert with_engine["two_sided_author_checker_diff"] is True
    assert with_engine["requires_human_approval"] is True
