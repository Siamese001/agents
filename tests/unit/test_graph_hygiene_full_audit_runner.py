"""Unmocked subprocess unit tests for `tools/run_graph_hygiene_full_audit.py` and prompt parity."""
from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys

from tools.graph_hygiene_action_contract import (
    ACTION_CONTRACT_SCHEMA,
    load_full_audit_spec,
    verify_full_audit_matches_prompt,
)

WORKTREE_ROOT = Path(__file__).resolve().parents[2]
RUNNER_SCRIPT = WORKTREE_ROOT / "tools" / "run_graph_hygiene_full_audit.py"


def _build_temp_repo(
    tmp_path: Path,
    *,
    qrels_mode: str = "pass",
    slow_retrieval_s: float = 0.0,
    retrieval_timeout_s: int = 30,
) -> Path:
    repo = tmp_path / "repo"
    (repo / "tools").mkdir(parents=True)
    (repo / "tests").mkdir(parents=True)
    (repo / "config" / "governance").mkdir(parents=True)
    (repo / "automations" / "prompts").mkdir(parents=True)
    (repo / "resume_graph_engine" / "artifacts" / "apps_rg" / "fact_inventory").mkdir(parents=True)

    db_file = repo / "resume_graph_engine" / "artifacts" / "apps_rg" / "fact_inventory" / "augmented_skills_graph.sqlite"
    db_file.write_bytes(b"sqlite-stub-bytes")

    # Copy real runner and contract loader into temp repo so subprocess CLI runs unmocked
    (repo / "tools" / "__init__.py").write_text("", encoding="utf-8")
    for rel in ("tools/run_graph_hygiene_full_audit.py", "tools/graph_hygiene_action_contract.py"):
        (repo / rel).write_text((WORKTREE_ROOT / rel).read_text(encoding="utf-8"), encoding="utf-8")

    # Stub scripts for each of the 7 script checks + 2 pytest files
    (repo / "tools" / "audit_graph_hygiene_and_consolidation.py").write_text(
        "import argparse, json, pathlib\n"
        "p = argparse.ArgumentParser()\n"
        "p.add_argument('--repo-root'); p.add_argument('--read-only', action='store_true')\n"
        "p.add_argument('--strict-hygiene', action='store_true'); p.add_argument('--output')\n"
        "p.add_argument('--json', action='store_true')\n"
        "a, _ = p.parse_known_args()\n"
        "doc = {'status': 'PASS', 'is_clean': True, 'total_clusters': 0, 'total_actionable_items': 0, 'hitl_clusters': []}\n"
        "if a.output:\n"
        "    pathlib.Path(a.output).parent.mkdir(parents=True, exist_ok=True)\n"
        "    pathlib.Path(a.output).write_text(json.dumps(doc), encoding='utf-8')\n"
        "print(json.dumps(doc))\n",
        encoding="utf-8",
    )

    (repo / "tools" / "retrieval_surface_auditor.py").write_text(
        f"import json, time\ntime.sleep({slow_retrieval_s})\nprint(json.dumps({{'status': 'PASS'}}))\n",
        encoding="utf-8",
    )

    if qrels_mode == "label_gap":
        qrels_src = (
            "import json, sys\n"
            "print(json.dumps({'kappa_calibration_audit': {'is_valid': False, "
            "'reason': 'insufficient_or_mismatched_anchor_grades', 'total_human_passage_labels': 22}}))\n"
            "sys.exit(1)\n"
        )
    elif qrels_mode == "hard_fail":
        qrels_src = (
            "import json, sys\n"
            "print(json.dumps({'kappa_calibration_audit': {'is_valid': False, "
            "'reason': 'partition_leakage_detected', 'total_human_passage_labels': 210}}))\n"
            "sys.exit(1)\n"
        )
    else:
        qrels_src = (
            "import json\n"
            "print(json.dumps({'kappa_calibration_audit': {'is_valid': True, "
            "'reason': 'ok', 'total_human_passage_labels': 205}}))\n"
        )
    (repo / "tools" / "audit_qrels_coverage.py").write_text(qrels_src, encoding="utf-8")

    for ok_script in (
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

    contract = json.loads(
        (WORKTREE_ROOT / "config" / "governance" / "graph_hygiene_action_contract.json").read_text(encoding="utf-8")
    )
    assert contract["schema"] == ACTION_CONTRACT_SCHEMA
    for chk in contract["optional_actions"]["full_audit"]["checks"]:
        if chk["id"] == "retrieval_surface":
            chk["timeout_s"] = retrieval_timeout_s
    (repo / "config" / "governance" / "graph_hygiene_action_contract.json").write_text(
        json.dumps(contract, indent=2),
        encoding="utf-8",
    )

    prompt_src = (WORKTREE_ROOT / "automations" / "prompts" / "agents_graph_retrieval_qrels_agent.md").read_text(
        encoding="utf-8"
    )
    (repo / "automations" / "prompts" / "agents_graph_retrieval_qrels_agent.md").write_text(
        prompt_src,
        encoding="utf-8",
    )
    return repo


def _run_cli(repo: Path, *extra_args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(repo / "tools" / "run_graph_hygiene_full_audit.py"), "--repo-root", str(repo), "--quiet", *extra_args],
        capture_output=True,
        text=True,
        shell=False,
        timeout=60,
        check=False,
    )


def test_runner_all_pass_skips_optional_tests_by_default_and_runs_when_requested(tmp_path: Path) -> None:
    repo = _build_temp_repo(tmp_path, qrels_mode="pass")
    res = _run_cli(repo, "--producer", "button", "--json")
    assert res.returncode == 0, res.stderr
    receipt = json.loads(res.stdout)
    assert receipt["overall_status"] == "PASS"
    assert len(receipt["checks"]) == 8
    by_id = {c["id"]: c for c in receipt["checks"]}
    assert by_id["hygiene_tests"]["status"] == "SKIPPED"
    assert by_id["graph_hygiene"]["status"] == "PASS"
    assert receipt["groups"]["graph_hygiene"]["status"] == "PASS"
    assert receipt["groups"]["retrieval_qrels"]["status"] == "PASS"
    assert (repo / ".local" / "graph_hygiene" / "full_audit" / "latest.json").is_file()
    assert (repo / ".local" / "graph_hygiene" / "full_audit" / "hygiene_audit.json").is_file()

    # With --include-tests -> hygiene_tests runs and PASSes
    res_with_tests = _run_cli(repo, "--producer", "button", "--include-tests", "--json")
    assert res_with_tests.returncode == 0, res_with_tests.stderr
    rec2 = json.loads(res_with_tests.stdout)
    by_id2 = {c["id"]: c for c in rec2["checks"]}
    assert by_id2["hygiene_tests"]["status"] == "PASS"


def test_runner_classifies_qrels_label_gap_as_needs_labels_vs_hard_failure(tmp_path: Path) -> None:
    repo_gap = _build_temp_repo(tmp_path / "gap", qrels_mode="label_gap")
    res_gap = _run_cli(repo_gap, "--producer", "button", "--json")
    assert res_gap.returncode == 0, res_gap.stderr
    rec_gap = json.loads(res_gap.stdout)
    assert rec_gap["overall_status"] == "PASS_WITH_LABEL_GAP"
    assert rec_gap["groups"]["graph_hygiene"]["status"] == "PASS"
    assert rec_gap["groups"]["retrieval_qrels"]["status"] == "NEEDS_LABELS"
    assert rec_gap["groups"]["retrieval_qrels"]["labels_have"] == 22
    assert rec_gap["groups"]["retrieval_qrels"]["labels_need"] == 200
    by_id = {c["id"]: c for c in rec_gap["checks"]}
    assert by_id["qrels_coverage"]["status"] == "NEEDS_LABELS"

    # --fail-on-label-gap returns exit 1 when strict caller requests it
    res_strict = _run_cli(repo_gap, "--producer", "button", "--fail-on-label-gap", "--json")
    assert res_strict.returncode == 1

    # Hard failure in QRELS (different reason) -> FAIL and exit 1
    repo_fail = _build_temp_repo(tmp_path / "fail", qrels_mode="hard_fail")
    res_fail = _run_cli(repo_fail, "--producer", "button", "--json")
    assert res_fail.returncode == 1
    rec_fail = json.loads(res_fail.stdout)
    assert rec_fail["overall_status"] == "FAIL"
    assert rec_fail["groups"]["retrieval_qrels"]["status"] == "FAIL"


def test_runner_enforces_per_check_timeout_and_continues_remaining_checks(tmp_path: Path) -> None:
    repo = _build_temp_repo(tmp_path, qrels_mode="pass", slow_retrieval_s=3.5, retrieval_timeout_s=1)
    res = _run_cli(repo, "--producer", "button", "--json")
    assert res.returncode == 1
    rec = json.loads(res.stdout)
    by_id = {c["id"]: c for c in rec["checks"]}
    assert by_id["retrieval_surface"]["status"] == "TIMEOUT"
    # Downstream checks still completed!
    assert by_id["fact_provenance"]["status"] == "PASS"
    assert by_id["graph_integrity"]["status"] == "PASS"
    assert by_id["traversal_probe"]["status"] == "PASS"
    assert by_id["latency_caching"]["status"] == "PASS"


def test_runner_lock_blocks_live_holder_and_recovers_stale_dead_pid(tmp_path: Path) -> None:
    repo = _build_temp_repo(tmp_path, qrels_mode="pass")
    lock_file = repo / ".local" / "graph_hygiene" / "full_audit" / "run.lock"
    lock_file.parent.mkdir(parents=True, exist_ok=True)

    # Live PID (current pytest process) holds lock -> runner must exit 2 ALREADY_RUNNING
    lock_file.write_text(json.dumps({"pid": os.getpid(), "job_id": "active-123"}), encoding="utf-8")
    blocked = _run_cli(repo, "--producer", "button", "--json")
    assert blocked.returncode == 2
    payload = json.loads(blocked.stdout)
    assert payload["status"] == "ALREADY_RUNNING"
    assert payload["holder"]["job_id"] == "active-123"

    # Stale PID (guaranteed non-existent large PID) -> runner reclaims lock and succeeds
    lock_file.write_text(json.dumps({"pid": 99999999, "job_id": "dead-lock"}), encoding="utf-8")
    reclaimed = _run_cli(repo, "--producer", "button", "--json")
    assert reclaimed.returncode == 0
    assert not lock_file.exists()


def test_producer_file_isolation_button_vs_agent(tmp_path: Path) -> None:
    repo = _build_temp_repo(tmp_path, qrels_mode="pass")
    # 1. Button run must NEVER create latest_agent_audit.json or agent_runs/
    res_btn = _run_cli(repo, "--producer", "button", "--json")
    assert res_btn.returncode == 0
    assert (repo / ".local" / "graph_hygiene" / "full_audit" / "latest.json").is_file()
    assert not (repo / ".local" / "graph_hygiene" / "latest_agent_audit.json").exists()
    assert not (repo / ".local" / "graph_hygiene" / "agent_runs").exists()

    # 2. Agent run writes latest_agent_audit.json + agent_runs/{latest,<run_id>}.json without touching full_audit2
    repo2 = _build_temp_repo(tmp_path / "agent_only", qrels_mode="pass")
    res_ag = _run_cli(repo2, "--producer", "agent", "--job-id", "agent-test-run", "--json")
    assert res_ag.returncode == 0
    assert (repo2 / ".local" / "graph_hygiene" / "latest_agent_audit.json").is_file()
    assert (repo2 / ".local" / "graph_hygiene" / "agent_runs" / "latest.json").is_file()
    assert (repo2 / ".local" / "graph_hygiene" / "agent_runs" / "agent-test-run.json").is_file()
    assert not (repo2 / ".local" / "graph_hygiene" / "full_audit").exists()


def test_full_audit_spec_and_counterfactual_prompt_parity(tmp_path: Path) -> None:
    spec = load_full_audit_spec(WORKTREE_ROOT)
    assert len(spec.checks) == 8
    nominal = verify_full_audit_matches_prompt(WORKTREE_ROOT)
    assert nominal["passed"] is True, nominal["violations"]

    # Counterfactual tamper: remove `run_resume_graph_traversal_probe.py` from a prompt copy -> must fail parity
    orig_prompt = (WORKTREE_ROOT / "automations" / "prompts" / "agents_graph_retrieval_qrels_agent.md").read_text(
        encoding="utf-8"
    )
    tampered_prompt = tmp_path / "tampered_agent_prompt.md"
    tampered_prompt.write_text(
        orig_prompt.replace("run_resume_graph_traversal_probe.py", "removed_probe_placeholder.py"),
        encoding="utf-8",
    )
    bad = verify_full_audit_matches_prompt(WORKTREE_ROOT, prompt_override=tampered_prompt)
    assert bad["passed"] is False
    assert any("run_resume_graph_traversal_probe.py" in v for v in bad["violations"])
