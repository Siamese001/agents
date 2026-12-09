"""Behavioral counterfactual tests for full-repository storage hygiene bloat detection and remediation."""

from __future__ import annotations

import json
import os
import subprocess
import time
from pathlib import Path

from tools.storage_worktree_hygiene import run_six_pillar_hygiene_audit
from tools.validate_sidecar_separation import DEFAULT_SIDECARS_ROOT, REPO_ROOT


def _init_sandbox(tmp_path: Path) -> Path:
    sandbox = tmp_path / "full_bloat_sandbox"
    (sandbox / "automations" / "prompts").mkdir(parents=True)
    for md_file in (REPO_ROOT / "automations" / "prompts").glob("*.md"):
        (sandbox / "automations" / "prompts" / md_file.name).write_text(
            md_file.read_text(encoding="utf-8"),
            encoding="utf-8",
        )
    subprocess.run(["git", "init", "-b", "main", str(sandbox)], check=True, capture_output=True, timeout=30)
    return sandbox


def test_storage_hygiene_deduplicates_models_and_prunes_unretained_runtime_proofs(tmp_path: Path) -> None:
    """Verify Pillar 4 detects and remediates duplicate model directories, unretained full_resume_* runs, and __pycache__."""
    sandbox = _init_sandbox(tmp_path)

    # 1. Seed identical canonical and duplicate model directories
    canon_model = sandbox / "artifacts" / "models" / "BAAI" / "bge-m3"
    dup_model = sandbox / "resume_graph_engine" / "artifacts" / "models" / "BAAI" / "bge-m3"
    canon_model.mkdir(parents=True)
    dup_model.mkdir(parents=True)
    weights_payload = b"w" * (256 * 1024)
    (canon_model / "model.safetensors").write_bytes(weights_payload)
    (dup_model / "model.safetensors").write_bytes(weights_payload)

    # 2. Seed 3 full_resume_* directories: 1 pointer-protected, 1 newest active, 1 stale unreferenced
    rp_dir = sandbox / "resume_graph_engine" / "artifacts" / "apps_rg" / "runtime_proofs"
    pointer_dir = rp_dir / "headline"
    pointer_dir.mkdir(parents=True)
    (pointer_dir / "latest_successful_real_run.json").write_text(
        json.dumps({"run_dir": "artifacts/apps_rg/runtime_proofs/full_resume_protected"}),
        encoding="utf-8",
    )

    now = time.time()
    for idx, (name, age_offset) in enumerate(
        [
            ("full_resume_protected", -3600),
            ("full_resume_stale_old", -7200),
            ("full_resume_newest", -60),
        ]
    ):
        r_dir = rp_dir / name
        r_dir.mkdir(parents=True)
        payload_fp = r_dir / "payload.json"
        payload_fp.write_bytes(b"x" * (200 * 1024))
        ts = now + age_offset
        os.utime(payload_fp, (ts, ts))
        os.utime(r_dir, (ts, ts))

    # 3. Seed 2 .runtime/tests runs (1 newest, 1 old) and a __pycache__ dir
    for name, age_offset in [("w8c_old", -5000), ("w8c_newest", -30)]:
        rt_dir = sandbox / "resume_graph_engine" / ".runtime" / "tests" / name
        rt_dir.mkdir(parents=True)
        f = rt_dir / "out.json"
        f.write_bytes(b"t" * (128 * 1024))
        ts = now + age_offset
        os.utime(f, (ts, ts))
        os.utime(rt_dir, (ts, ts))

    pycache = sandbox / "agents" / "__pycache__"
    pycache.mkdir(parents=True)
    (pycache / "mod.cpython-312.pyc").write_bytes(b"c" * 4096)

    pre = run_six_pillar_hygiene_audit(repo_root=sandbox, sidecars_root=DEFAULT_SIDECARS_ROOT, remediate=False)
    assert pre["status"] == "FINDINGS"
    assert pre["pillar_status"]["pillar_4_artifact_sprawl"] == "FINDINGS"
    assert pre["sprawl"]["duplicate_models_mb"] > 0.2
    assert pre["sprawl"]["unretained_full_resume_count"] == 1
    assert pre["sprawl"]["unretained_runtime_tests_count"] == 1
    assert pre["sprawl"]["pycache_dir_count"] == 1

    post = run_six_pillar_hygiene_audit(repo_root=sandbox, sidecars_root=DEFAULT_SIDECARS_ROOT, remediate=True)
    assert post["status"] == "PASS", post
    assert post["is_clean"] is True
    assert post["pillar_status"]["pillar_4_artifact_sprawl"] == "PASS"

    dup_models_root = sandbox / "resume_graph_engine" / "artifacts" / "models"
    assert dup_models_root.is_symlink()
    assert (dup_models_root / "BAAI" / "bge-m3" / "model.safetensors").is_file()
    assert (rp_dir / "full_resume_protected").is_dir()
    assert (rp_dir / "full_resume_newest").is_dir()
    assert not (rp_dir / "full_resume_stale_old").exists()
    assert (sandbox / "resume_graph_engine" / ".runtime" / "tests" / "w8c_newest").is_dir()
    assert not (sandbox / "resume_graph_engine" / ".runtime" / "tests" / "w8c_old").exists()
    assert not pycache.exists()


def test_storage_hygiene_flags_pycache_bloat_even_when_total_sprawl_below_500mb(tmp_path: Path) -> None:
    """Verify Pillar 4 flags __pycache__ directories even when total sprawl is under 500 MB."""
    sandbox = _init_sandbox(tmp_path)
    pycache = sandbox / "agents" / "__pycache__"
    pycache.mkdir(parents=True)
    (pycache / "mod.cpython-312.pyc").write_bytes(b"p" * 2048)

    pre = run_six_pillar_hygiene_audit(repo_root=sandbox, sidecars_root=DEFAULT_SIDECARS_ROOT, remediate=False)
    assert pre["sprawl"]["total_mb"] < 500.0
    assert pre["sprawl"]["pycache_dir_count"] == 1
    assert pre["pillar_status"]["pillar_4_artifact_sprawl"] == "FINDINGS"
    assert pre["status"] == "FINDINGS"

    post = run_six_pillar_hygiene_audit(repo_root=sandbox, sidecars_root=DEFAULT_SIDECARS_ROOT, remediate=True)
    assert post["pillar_status"]["pillar_4_artifact_sprawl"] == "PASS"
    assert post["status"] == "PASS"
    assert not pycache.exists()


def test_storage_hygiene_flags_and_removes_shadow_skills_graph_db(tmp_path: Path) -> None:
    """Verify Pillar 2 flags and removes shadow copies of augmented_skills_graph.sqlite outside resume_graph_engine."""
    import sqlite3

    sandbox = _init_sandbox(tmp_path)
    canon_db = sandbox / "resume_graph_engine" / "artifacts" / "apps_rg" / "fact_inventory" / "augmented_skills_graph.sqlite"
    shadow_db = sandbox / "artifacts" / "apps_rg" / "fact_inventory" / "augmented_skills_graph.sqlite"
    for db_path in (canon_db, shadow_db):
        db_path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(str(db_path))
        conn.execute("PRAGMA journal_mode=DELETE;")
        conn.execute("CREATE TABLE t (id INTEGER PRIMARY KEY);")
        conn.commit()
        conn.close()

    pre = run_six_pillar_hygiene_audit(repo_root=sandbox, sidecars_root=DEFAULT_SIDECARS_ROOT, remediate=False)
    assert pre["shadow_skills_graph_dbs"] == ["artifacts/apps_rg/fact_inventory/augmented_skills_graph.sqlite"]
    assert pre["pillar_status"]["pillar_2_sqlite_integrity_wal"] == "FINDINGS"
    assert pre["status"] == "FINDINGS"

    post = run_six_pillar_hygiene_audit(repo_root=sandbox, sidecars_root=DEFAULT_SIDECARS_ROOT, remediate=True)
    assert post["shadow_skills_graph_dbs"] == []
    assert post["removed_shadow_skills_graph_dbs"] == ["artifacts/apps_rg/fact_inventory/augmented_skills_graph.sqlite"]
    assert post["pillar_status"]["pillar_2_sqlite_integrity_wal"] == "PASS"
    assert post["status"] == "PASS"
    assert canon_db.is_file()
    assert not shadow_db.exists()


def test_post_merge_quick_hygiene_checkpoints_bloated_wal_and_removes_stale_locks(tmp_path: Path) -> None:
    """Verify --post-merge-quick checkpoints >32MB WAL sidecars and removes >24h stale locks cleanly."""
    import sqlite3
    from tools.storage_worktree_hygiene import run_post_merge_quick_hygiene

    sandbox = _init_sandbox(tmp_path)
    db_file = sandbox / "artifacts" / "governance" / "hitl_decisions.sqlite"
    db_file.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(db_file))
    conn.execute("PRAGMA journal_mode=WAL;")
    conn.execute("CREATE TABLE t (id INTEGER PRIMARY KEY);")
    conn.commit()
    conn.close()

    wal_file = Path(str(db_file) + "-wal")
    wal_file.write_bytes(b"\x00" * (33 * 1024 * 1024))

    stale_tmp = sandbox / "artifacts" / "stale_orphan.tmp"
    stale_tmp.write_text("stale", encoding="utf-8")
    old_ts = time.time() - 90000
    os.utime(stale_tmp, (old_ts, old_ts))

    fresh_tmp = sandbox / "artifacts" / "fresh_active.tmp"
    fresh_tmp.write_text("fresh", encoding="utf-8")

    res = run_post_merge_quick_hygiene(repo_root=sandbox)
    assert res["status"] == "PASS"
    assert "artifacts/governance/hitl_decisions.sqlite" in res["checkpointed_bloated_wals"]
    assert "artifacts/stale_orphan.tmp" in res["removed_stale_files"]
    assert not stale_tmp.exists()
    assert fresh_tmp.exists()


def test_post_merge_quick_hygiene_prunes_pycache_and_preserves_venv(tmp_path: Path) -> None:
    """Verify --post-merge-quick prunes workspace __pycache__ dirs while skipping .venv."""
    from tools.storage_worktree_hygiene import run_post_merge_quick_hygiene

    sandbox = _init_sandbox(tmp_path)
    pkg_pycache = sandbox / "tools" / "__pycache__"
    pkg_pycache.mkdir(parents=True)
    (pkg_pycache / "sample.cpython-312.pyc").write_bytes(b"p" * 1024)

    venv_pycache = sandbox / ".venv" / "lib" / "__pycache__"
    venv_pycache.mkdir(parents=True)
    (venv_pycache / "keep.cpython-312.pyc").write_bytes(b"v" * 512)

    res = run_post_merge_quick_hygiene(repo_root=sandbox)
    assert res["status"] == "PASS"
    assert res["pruned_pycache_count"] == 1
    assert not pkg_pycache.exists()
    assert venv_pycache.is_dir()


def test_storage_hygiene_prunes_stale_teamwork_and_temp_triage_while_preserving_live_state(tmp_path: Path) -> None:
    """Verify stale >24h .agents/teamwork files and tmp* triage leaks are remediated while preserving live packets."""
    sandbox = _init_sandbox(tmp_path)
    stale_tw = sandbox / ".agents" / "teamwork" / "ORIGINAL_REQUEST.md"
    stale_tw.parent.mkdir(parents=True)
    stale_tw.write_text("stale teamwork prompt\n", encoding="utf-8")
    old_ts = time.time() - 95000
    os.utime(stale_tw, (old_ts, old_ts))

    triage_dir = sandbox / "data" / "eval" / "triage" / "apps_lic"
    triage_dir.mkdir(parents=True)
    leaked_pkt = triage_dir / "apps_lic_triage_temp_leak.json"
    leaked_pkt.write_text(
        json.dumps({"app_id": "apps_lic", "candidate_id": "apps_lic_triage_temp_leak", "run_id": "tmpjw16at7g"}),
        encoding="utf-8",
    )
    real_pkt = triage_dir / "apps_lic_triage_prod_keep.json"
    real_pkt.write_text(
        json.dumps({"app_id": "apps_lic", "candidate_id": "apps_lic_triage_prod_keep", "run_id": "run_20261128_001"}),
        encoding="utf-8",
    )

    pre = run_six_pillar_hygiene_audit(repo_root=sandbox, sidecars_root=DEFAULT_SIDECARS_ROOT, remediate=False)
    assert pre["status"] == "FINDINGS"
    assert ".agents/teamwork/ORIGINAL_REQUEST.md" in pre["stale_files"]
    assert pre["sprawl"]["unretained_temp_triage_count"] == 1

    post = run_six_pillar_hygiene_audit(repo_root=sandbox, sidecars_root=DEFAULT_SIDECARS_ROOT, remediate=True)
    assert post["status"] == "PASS"
    assert post["is_clean"] is True
    assert not stale_tw.exists()
    assert not (sandbox / ".agents" / "teamwork").exists()
    assert not leaked_pkt.exists()
    assert real_pkt.is_file()


def test_pr_governance_and_validate_eval_rubrics_suppress_bytecode_and_triage_count_drift(tmp_path: Path) -> None:
    """Verify pr_governance emits zero __pycache__ and staged triage files do not inflate holdout data counts."""
    from tools.validate_eval_rubrics import _validate_data_holdout_surface, _validate_eval_harness_flywheel_health

    sandbox = _init_sandbox(tmp_path)
    (sandbox / "data" / "eval" / "golden").mkdir(parents=True)
    (sandbox / "data" / "eval" / "golden" / "sample.json").write_text('{"ok": true}\n', encoding="utf-8")
    triage_dir = sandbox / "data" / "eval" / "triage" / "apps_rg"
    triage_dir.mkdir(parents=True)
    (triage_dir / "staged_ok.json").write_text(
        json.dumps({"app_id": "apps_rg", "candidate_id": "apps_rg_triage_001", "run_id": "prod_001"}),
        encoding="utf-8",
    )

    f_cnt, counts, errs = _validate_data_holdout_surface(sandbox)
    assert errs == []
    assert f_cnt == 1
    assert counts["data"] == 1

    bad_pkt = triage_dir / "malformed.json"
    bad_pkt.write_text("{broken", encoding="utf-8")
    fw_errs = _validate_eval_harness_flywheel_health(sandbox)
    assert any("malformed.json: invalid triage JSON" in e for e in fw_errs)

    import sys

    env = {k: v for k, v in os.environ.items() if k != "PYTHONDONTWRITEBYTECODE"}
    proc = subprocess.run(
        [sys.executable, str(REPO_ROOT / "tools" / "pr_governance.py"), "-C", str(sandbox), "worktrees"],
        capture_output=True,
        text=True,
        env=env,
        timeout=30,
        check=False,
    )
    assert proc.returncode == 0
    assert not (REPO_ROOT / "tools" / "pr_governance_core" / "__pycache__").exists()
    assert not (sandbox / "tools" / "__pycache__").exists()




def _git_ok(args: list[str], cwd: Path) -> None:
    subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, timeout=30)


def test_claude_app_session_worktree_branch_is_not_merged_drift_but_feature_worktree_is(tmp_path: Path) -> None:
    """A clean live Claude-app session worktree (zero-commit branch at main) is not drift; a merged feature worktree is."""
    sandbox = _init_sandbox(tmp_path)
    for key, val in (("user.email", "test@example.com"), ("user.name", "Hygiene Tester"), ("commit.gpgsign", "false")):
        _git_ok(["config", key, val], sandbox)
    (sandbox / "README.md").write_text("# sandbox\n", encoding="utf-8")
    _git_ok(["add", "README.md"], sandbox)
    _git_ok(["commit", "-m", "chore: init"], sandbox)

    session_wt = sandbox / ".claude" / "worktrees" / "x"
    session_wt.parent.mkdir(parents=True)
    _git_ok(["worktree", "add", "-b", "claude/session-x", str(session_wt), "main"], sandbox)

    feature_wt = sandbox / ".worktrees" / "y"
    feature_wt.parent.mkdir(parents=True)
    _git_ok(["worktree", "add", "-b", "feat/y", str(feature_wt), "main"], sandbox)
    (feature_wt / "feature.txt").write_text("done\n", encoding="utf-8")
    _git_ok(["add", "feature.txt"], feature_wt)
    _git_ok(["commit", "-m", "feat: y"], feature_wt)
    _git_ok(["merge", "--no-ff", "-m", "merge feat/y", "feat/y"], sandbox)

    report = run_six_pillar_hygiene_audit(repo_root=sandbox, sidecars_root=DEFAULT_SIDECARS_ROOT, remediate=False)
    assert "claude/session-x" not in report["merged_branches"]
    assert "claude/session-x" in report["active_worktree_branches"]
    assert "feat/y" in report["merged_branches"], "a forgotten merged feature worktree must still be flagged"
    assert report["pillar_status"]["pillar_1_worktree_branch_drift"] == "FINDINGS"
