"""Planted-defect proof: every drift scanner must catch a known seeded bug, and stay quiet on clean input.

If a refactor makes any scanner blind, these tests fail and Tier 2 Stage 12 blocks the merge.
"""

from __future__ import annotations

import json
import os
import subprocess
import time
from pathlib import Path

from tools.render_automation_catalog import MANAGED_BLOCKS, audit_automation_catalog
from tools.ssot_hardcoding_scanner import scan_governed_surface_magic_literals, scan_hardcoded_threshold_literals
from tools.validate_sidecar_separation import EXPECTED_AGENTS_SIDECARS, REPO_ROOT

N = len(EXPECTED_AGENTS_SIDECARS)


def _copy(rel: str, dst_root: Path) -> Path:
    dst = dst_root / rel
    dst.parent.mkdir(parents=True, exist_ok=True)
    dst.write_text((REPO_ROOT / rel).read_text(encoding="utf-8"), encoding="utf-8")
    return dst


def _catalog_sandbox(tmp_path: Path) -> Path:
    root = tmp_path / "catalog_repo"
    for rel in ("AGENTS.md", "config/governance/risk_lanes_policy.json", *MANAGED_BLOCKS):
        _copy(rel, root)
    for spec in EXPECTED_AGENTS_SIDECARS.values():
        _copy(f"automations/prompts/{spec['prompt_file']}", root)
    return root


def test_clean_catalog_has_zero_findings(tmp_path: Path) -> None:
    rep = audit_automation_catalog(_catalog_sandbox(tmp_path))
    assert rep["is_clean"], rep["findings"]


def test_planted_stale_count_in_any_wording_is_caught(tmp_path: Path) -> None:
    root = _catalog_sandbox(tmp_path)
    agents_md = root / "AGENTS.md"
    stale = N - 2
    words = {5: "five", 6: "six", 4: "four"}
    agents_md.write_text(
        agents_md.read_text(encoding="utf-8")
        + f"\n- {stale} consolidated manual launchers exist.\n- We run {words.get(stale, 'three')} on-demand UI automations.\n",
        encoding="utf-8",
    )
    findings = "\n".join(audit_automation_catalog(root)["findings"])
    assert f"{stale} consolidated manual launchers" in findings
    assert "on-demand UI automations" in findings


def test_planted_hand_edit_in_generated_roster_is_caught(tmp_path: Path) -> None:
    root = _catalog_sandbox(tmp_path)
    routing = root / ".agents/rules/sidecar-automation-routing.md"
    routing.write_text(routing.read_text(encoding="utf-8").replace("`tools/agent_runtime_auditor.py`", "`tools/removed_by_hand.py`"), encoding="utf-8")
    assert any("stale or hand-edited" in f for f in audit_automation_catalog(root)["findings"])


def test_planted_wrong_prompt_ordinal_and_stage_count_are_caught(tmp_path: Path) -> None:
    root = _catalog_sandbox(tmp_path)
    first = next(iter(EXPECTED_AGENTS_SIDECARS.values()))
    prompt = root / "automations/prompts" / first["prompt_file"]
    prompt.write_text(prompt.read_text(encoding="utf-8").replace(f"(`1/{N}`)", f"(`1/{N - 1}`)", 1), encoding="utf-8")
    (root / "AGENTS.md").write_text("Tier 2 runs 3 risk-tiered stages.\n", encoding="utf-8")
    findings = "\n".join(audit_automation_catalog(root)["findings"])
    assert f"1/{N - 1}" in findings
    assert "3 risk-tiered stages" in findings


def _scanner_sandbox(tmp_path: Path) -> Path:
    root = tmp_path / "scanner_repo"
    (root / "config/governance").mkdir(parents=True)
    (root / "config/governance/centralization_registry.yaml").write_text(
        "domain_threshold_owners:\n"
        "  demo_shape:\n"
        "    owner_file: \"agents/owner_shape.py\"\n"
        "    canonical_symbols:\n"
        "      DEMO_MAX_WORDS: 110\n"
        "      DEMO_MIN_SENTENCES: 3\n"
        "    governed_surfaces:\n"
        "      - \"agents/consumer/\"\n",
        encoding="utf-8",
    )
    (root / "agents/consumer").mkdir(parents=True)
    (root / "agents/owner_shape.py").write_text("DEMO_MAX_WORDS = 110\nDEMO_MIN_SENTENCES = 3\n", encoding="utf-8")
    return root


def test_clean_consumer_importing_owner_has_zero_findings(tmp_path: Path) -> None:
    root = _scanner_sandbox(tmp_path)
    (root / "agents/consumer/ok.py").write_text(
        "from agents.owner_shape import DEMO_MAX_WORDS\nMAX_V2_ATTEMPTS = 3\n\n"
        "def check(words):\n    return len(words) <= DEMO_MAX_WORDS\n",
        encoding="utf-8",
    )
    assert scan_governed_surface_magic_literals(root) == []
    assert scan_hardcoded_threshold_literals(root) == []


def test_planted_alias_copy_and_inline_literal_are_caught(tmp_path: Path) -> None:
    root = _scanner_sandbox(tmp_path)
    (root / "agents/consumer/bad.py").write_text(
        "MIN_SENTENCES, MAX_WORDS = 3, 110\n\n"
        "def check(words):\n    return len(words) <= 110\n",
        encoding="utf-8",
    )
    cats = {(f["category"], f["symbol"]) for f in scan_governed_surface_magic_literals(root)}
    assert ("ALIASED_REGISTERED_THRESHOLD", "DEMO_MAX_WORDS") in cats
    assert ("ALIASED_REGISTERED_THRESHOLD", "DEMO_MIN_SENTENCES") in cats
    assert ("INLINE_REGISTERED_THRESHOLD_LITERAL", "DEMO_MAX_WORDS") in cats


def test_planted_same_name_redefinition_is_caught(tmp_path: Path) -> None:
    root = _scanner_sandbox(tmp_path)
    (root / "agents/consumer/dup.py").write_text("DEMO_MAX_WORDS = 120\n", encoding="utf-8")
    assert any(f["symbol"] == "DEMO_MAX_WORDS" for f in scan_hardcoded_threshold_literals(root))


def test_planted_bytecode_and_temp_triage_leaks_are_caught(tmp_path: Path) -> None:
    from tools.storage_worktree_hygiene import run_six_pillar_hygiene_audit
    from tools.validate_sidecar_separation import DEFAULT_SIDECARS_ROOT

    root = tmp_path / "hygiene_repo"
    for md in (REPO_ROOT / "automations" / "prompts").glob("*.md"):
        _copy(f"automations/prompts/{md.name}", root)
    subprocess.run(["git", "init", "-b", "main", str(root)], check=True, capture_output=True, timeout=30)
    (root / "agents/__pycache__").mkdir(parents=True)
    (root / "agents/__pycache__/m.cpython-312.pyc").write_bytes(b"x")
    triage = root / "data/eval/triage/apps_lic"
    triage.mkdir(parents=True)
    (triage / "leak.json").write_text(json.dumps({"app_id": "apps_lic", "candidate_id": "c", "run_id": "tmpabc"}), encoding="utf-8")
    stale = root / ".agents/teamwork/ORIGINAL_REQUEST.md"
    stale.parent.mkdir(parents=True)
    stale.write_text("old\n", encoding="utf-8")
    old = time.time() - 95000
    os.utime(stale, (old, old))

    rep = run_six_pillar_hygiene_audit(repo_root=root, sidecars_root=DEFAULT_SIDECARS_ROOT, remediate=False)
    assert rep["sprawl"]["pycache_dir_count"] == 1
    assert rep["sprawl"]["unretained_temp_triage_count"] == 1
    assert ".agents/teamwork/ORIGINAL_REQUEST.md" in rep["stale_files"]


def test_planted_non_wal_repo_db_is_caught_but_chroma_cache_is_not(tmp_path: Path) -> None:
    import sqlite3

    from tools.storage_worktree_hygiene import run_six_pillar_hygiene_audit
    from tools.validate_sidecar_separation import DEFAULT_SIDECARS_ROOT

    root = tmp_path / "wal_repo"
    for md in (REPO_ROOT / "automations" / "prompts").glob("*.md"):
        _copy(f"automations/prompts/{md.name}", root)
    subprocess.run(["git", "init", "-b", "main", str(root)], check=True, capture_output=True, timeout=30)

    def _mk(db: Path) -> None:
        db.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(str(db))
        conn.execute("PRAGMA journal_mode=DELETE;")
        conn.execute("CREATE TABLE t (id INTEGER PRIMARY KEY);")
        conn.commit()
        conn.close()

    _mk(root / "artifacts/cache/chromadb/chroma.sqlite3")
    clean = run_six_pillar_hygiene_audit(repo_root=root, sidecars_root=DEFAULT_SIDECARS_ROOT, remediate=False)
    assert clean["pillar_status"]["pillar_2_sqlite_integrity_wal"] == "PASS"

    # A rogue chroma.sqlite3 outside cache/chroma_snapshots directories must still fail WAL hygiene
    _mk(root / "artifacts/governance/chroma.sqlite3")
    rogue_chroma = run_six_pillar_hygiene_audit(repo_root=root, sidecars_root=DEFAULT_SIDECARS_ROOT, remediate=False)
    assert rogue_chroma["pillar_status"]["pillar_2_sqlite_integrity_wal"] == "FINDINGS"

    _mk(root / "artifacts/governance/ledger.sqlite")
    dirty = run_six_pillar_hygiene_audit(repo_root=root, sidecars_root=DEFAULT_SIDECARS_ROOT, remediate=False)
    assert dirty["pillar_status"]["pillar_2_sqlite_integrity_wal"] == "FINDINGS"


def test_planted_unaccounted_bound_literal_fails_100_percent_reach_ratchet(tmp_path: Path) -> None:
    from tools.ssot_hardcoding_scanner import run_hardcoding_scan

    root = _scanner_sandbox(tmp_path)
    (root / "agents/consumer/untracked.py").write_text(
        "def check_size(payload: str) -> bool:\n    return len(payload) <= 9876\n",
        encoding="utf-8",
    )
    rep = run_hardcoding_scan(root)
    assert rep["is_clean"] is False
    assert rep["registry_reach"]["accounted_coverage_pct"] < 100.0
    assert any(
        f["category"] == "UNACCOUNTED_BOUND_LITERAL" and f["observed"] == 9876
        for f in rep["hardcoded_threshold_literals"]
    )


def test_planted_self_approved_two_sided_checker_diff_blocks_merge(tmp_path: Path) -> None:
    from tools.hitl_governance import HITLDecisionStore
    from tools.pr_governance_core.lifecycle import verify_checker_lock_human_approval

    repo = tmp_path / "gov_repo"
    _copy("config/governance/risk_lanes_policy.json", repo)
    (repo / "README.md").write_text("# Sandbox\n", encoding="utf-8")
    subprocess.run(["git", "init", "-b", "main", str(repo)], check=True, capture_output=True, timeout=30)
    subprocess.run(["git", "-C", str(repo), "config", "user.name", "Test"], check=True, capture_output=True, timeout=30)
    subprocess.run(["git", "-C", str(repo), "config", "user.email", "test@example.com"], check=True, capture_output=True, timeout=30)
    subprocess.run(["git", "-C", str(repo), "config", "commit.gpgsign", "false"], check=True, capture_output=True, timeout=30)
    subprocess.run(["git", "-C", str(repo), "add", "."], check=True, capture_output=True, timeout=30)
    subprocess.run(["git", "-C", str(repo), "commit", "-m", "chore: init"], check=True, capture_output=True, timeout=30)

    subprocess.run(["git", "-C", str(repo), "checkout", "-b", "feat/two-sided"], check=True, capture_output=True, timeout=30)
    (repo / "tools").mkdir(parents=True, exist_ok=True)
    (repo / "tools/ssot_hardcoding_scanner.py").write_text("# scanner edit\n", encoding="utf-8")
    (repo / "agents").mkdir(parents=True, exist_ok=True)
    (repo / "agents/consumer.py").write_text("X = 1\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(repo), "add", "."], check=True, capture_output=True, timeout=30)
    subprocess.run(["git", "-C", str(repo), "commit", "-m", "feat: two-sided edit"], check=True, capture_output=True, timeout=30)

    db_path = tmp_path / "hitl.sqlite"
    ok_missing, msg_missing = verify_checker_lock_human_approval(repo, "feat/two-sided", hitl_db_path=db_path)
    assert ok_missing is False
    assert "CHECKER_LOCK_HUMAN_APPROVAL_REQUIRED" in msg_missing

    store = HITLDecisionStore(db_path=db_path)
    try:
        store.record_decision(
            decision_id="dec_self_auto",
            task_id="t1",
            category="pr_merge_authorization",
            options=["auto"],
            selected_option="auto",
            operator_action="PROCEED_AUTONOMOUSLY",
            margin=0.9,
            calibrated_confidence=0.95,
            context_summary="autonomous_gate self-approval",
        )
        ok_auto, _ = verify_checker_lock_human_approval(repo, "feat/two-sided", hitl_db_path=db_path)
        assert ok_auto is False

        store.record_decision(
            decision_id="dec_human_ok",
            task_id="t1",
            category="pr_merge_authorization",
            options=["approve"],
            selected_option="approve",
            operator_action="APPROVED",
            margin=0.9,
            calibrated_confidence=0.99,
            context_summary="Human operator approved merge of feat/two-sided after reviewing checker lock",
        )
        ok_human, msg_human = verify_checker_lock_human_approval(repo, "feat/two-sided", hitl_db_path=db_path)
        assert ok_human is True
        assert "dec_human_ok" in msg_human
    finally:
        store.close()


def test_merge_gate_runs_drift_stage_in_every_lane_and_matches_policy() -> None:
    policy = json.loads((REPO_ROOT / "config/governance/risk_lanes_policy.json").read_text(encoding="utf-8"))
    drift_stage = "12. Drift Scanners & Planted-Defect Proof"
    for lane_id, spec in policy["lanes"].items():
        assert drift_stage in spec["readiness_stages"], f"lane {lane_id} skips the drift stage"
    src = (REPO_ROOT / "tools/verify_main_readiness.py").read_text(encoding="utf-8")
    for stage in policy["lanes"]["2"]["readiness_stages"]:
        assert f'"{stage}"' in src, f"verify_main_readiness.py missing stage {stage}"
    gate_src = (REPO_ROOT / "tools/run_drift_gate.py").read_text(encoding="utf-8")
    assert Path(__file__).name in gate_src
    for tool in ("ssot_boundary_auditor.py", "validate_eval_rubrics.py", "storage_worktree_hygiene.py", "render_automation_catalog.py"):
        assert tool in gate_src
