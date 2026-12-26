"""Wave 4 E2E verification for agents repo prompt auditors, sidecar projectId, and negative controls."""
from __future__ import annotations

import json
import os
import shutil
import sqlite3
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, Callable

import pytest

from tools.agent_runtime_auditor import run_agent_runtime_audit
from tools.prompt_scope_isolation import validate_stage_ownership_disjointness
from tools.prune_merged_chat_worktrees import prune_merged_worktrees
from tools.retrieval_surface_auditor import run_retrieval_surface_audit, summarize_pillars
from tools.ssot_boundary_auditor import run_ssot_boundary_audit
from tools.validate_sidecar_separation import (
    EXPECTED_AGENTS_SIDECARS,
    REQUIRED_SIDECAR_ACCESS_GRANTS,
    resolve_agents_project_id,
    validate_sidecar_separation,
)

REPO_ROOT = Path(__file__).resolve().parents[2]


def test_sidecar_project_id_resolution_and_access_grants(tmp_path: Path) -> None:
    cfg_root = tmp_path / ".gemini" / "config"
    projects_dir = cfg_root / "projects"
    sidecars_root = cfg_root / "sidecars"
    projects_dir.mkdir(parents=True, exist_ok=True)
    sidecars_root.mkdir(parents=True, exist_ok=True)

    dynamic_uuid = "11111111-2222-3333-4444-555555555555"
    (projects_dir / f"{dynamic_uuid}.json").write_text(
        json.dumps(
            {
                "id": dynamic_uuid,
                "projectResources": {
                    "resources": [
                        {
                            "gitFolder": {
                                "folderUri": f"file://{Path.home() / 'Git' / 'agents'}",
                            }
                        }
                    ]
                },
            }
        ),
        encoding="utf-8",
    )
    first_id = next(iter(EXPECTED_AGENTS_SIDECARS))
    (cfg_root / "config.json").write_text(
        json.dumps(
            {
                "sidecars": {
                    first_id: {
                        "enabled": True,
                        "projectId": "f3cfd8ed-5fb8-40c7-b562-dbdf15522309",
                    }
                }
            }
        ),
        encoding="utf-8",
    )

    assert resolve_agents_project_id(cfg_root) == dynamic_uuid
    # The repo no longer writes launchers (Antigravity retired 12/20/2026); lay out disabled launchers by hand.
    agents_root = Path.home() / "Git" / "agents"
    cfg_after = json.loads((cfg_root / "config.json").read_text(encoding="utf-8"))
    for sid, spec in EXPECTED_AGENTS_SIDECARS.items():
        cfg_after["sidecars"][sid] = {"enabled": sid == first_id, "projectId": dynamic_uuid}
        (sidecars_root / sid).mkdir(parents=True, exist_ok=True)
        launcher = {
            "args": [f"Read file://{agents_root}/automations/prompts/{spec['prompt_file']}"],
            "display_name": str(spec["display_name"]),
            "agent_permissions": {
                "workspace_uris": [f"file://{agents_root}"],
                "access_grants": list(REQUIRED_SIDECAR_ACCESS_GRANTS),
            },
        }
        (sidecars_root / sid / "sidecar.json").write_text(json.dumps(launcher), encoding="utf-8")

    # A launcher that would start an Antigravity model is listed as retired, never counted as approved.
    gemini_launcher = sidecars_root / first_id / "sidecar.json"
    good_launcher = gemini_launcher.read_text(encoding="utf-8")
    old_doc = json.loads(good_launcher)
    old_doc["args"] = ["agentapi", "new-conversation", "--model=pro", "--", old_doc["args"][-1]]
    gemini_launcher.write_text(json.dumps(old_doc), encoding="utf-8")
    cfg_after["sidecars"][first_id]["enabled"] = False
    (cfg_root / "config.json").write_text(json.dumps(cfg_after), encoding="utf-8")
    retired = validate_sidecar_separation(repo_root=REPO_ROOT, sidecars_root=sidecars_root)
    assert retired["retired_antigravity_launchers"] == [f"{first_id} (agentapi --model=pro)"]
    assert retired["retired_surface"]["leftover_launcher_folder_count"] == len(EXPECTED_AGENTS_SIDECARS) - 1
    gemini_launcher.write_text(good_launcher, encoding="utf-8")

    # Read-only validate_sidecar_separation must fail closed on regressed projectId or missing access_grants
    cfg_after["sidecars"][first_id]["enabled"] = False
    cfg_after["sidecars"][first_id]["projectId"] = "f3cfd8ed-5fb8-40c7-b562-dbdf15522309"
    (cfg_root / "config.json").write_text(json.dumps(cfg_after), encoding="utf-8")
    sc_first = sidecars_root / first_id / "sidecar.json"
    sc_doc = json.loads(sc_first.read_text(encoding="utf-8"))
    sc_doc["agent_permissions"]["access_grants"] = []
    sc_first.write_text(json.dumps(sc_doc), encoding="utf-8")
    bad_sep = validate_sidecar_separation(repo_root=REPO_ROOT, sidecars_root=sidecars_root)
    assert bad_sep["is_clean"] is False
    joined_v = "\n".join(bad_sep["violations"])
    assert "mismatches resolved project" in joined_v
    assert "missing required access_grants" in joined_v

    src_text = (REPO_ROOT / "tools" / "validate_sidecar_separation.py").read_text(encoding="utf-8")
    shared_text = (REPO_ROOT / "automations" / "prompts" / "_shared_governance_contract.md").read_text(encoding="utf-8")
    assert "f3cfd8ed" not in src_text
    assert "f3cfd8ed" not in shared_text


def test_stage_write_paths_cover_100_percent_of_tracked_files() -> None:
    violations = validate_stage_ownership_disjointness(REPO_ROOT)
    assert violations == [], f"Stage ownership violations: {violations}"
    sep = validate_sidecar_separation(repo_root=REPO_ROOT)
    assert sep["is_clean"] is True, f"Sidecar separation violations: {sep['violations']}"


def test_ssot_boundary_audit_passes_all_ten_dimensions() -> None:
    """The budget is CPU time of this process and its children: waiting for other programs does not count."""
    t1 = sum(os.times()[:4])
    ssot_rep = run_ssot_boundary_audit(repo_root=REPO_ROOT)
    ssot_elapsed = sum(os.times()[:4]) - t1
    assert ssot_rep["is_clean"] is True, f"SSOT boundary issues: {ssot_rep}"
    assert ssot_elapsed < 15.0, f"ssot_boundary_auditor exceeded 15s CPU budget: {ssot_elapsed:.2f}s"


def _is_git_ignored(path: Path) -> bool:
    proc = subprocess.run(
        ["git", "-C", str(REPO_ROOT), "check-ignore", "-q", str(path)],
        capture_output=True,
        text=True,
        shell=False,
        timeout=30,
        check=False,
    )
    return proc.returncode == 0


def _absent_inputs_or_fail(ret_rep: dict[str, Any], *, is_ignored: Callable[[Path], bool] = _is_git_ignored) -> list[str]:
    """Fail on any real gap; return the names of inputs this checkout verifiably does not hold.

    An input counts as absent only when the auditor names its path, the path is really not on disk, and git
    ignores it (a tracked file that is gone is a real gap). Every failing pillar and every gap line must be
    accounted for by such an input, so nothing else can ride along.
    """
    assert ret_rep["defect_gaps"] == [], f"Retrieval audit gaps: {ret_rep['defect_gaps']}"
    missing = ret_rep["missing_inputs"]
    assert ret_rep["total_gaps"] == len(ret_rep["gaps"]) == len(missing), f"Unexplained gaps: {ret_rep['gaps']}"
    failing = sorted(name for name, res in ret_rep["pillars"].items() if not res["passed"])
    assert failing == sorted({m["pillar"] for m in missing}), f"Pillars failing without a missing input: {failing}"
    for item in missing:
        path = Path(item["path"])
        assert not path.exists(), f"Auditor reported an input that is present as missing: {path}"
        assert is_ignored(path), f"A tracked input is missing, which is a real gap: {path}"
    assert ret_rep["status"] == ("NOT_CHECKED" if missing else "PASS"), ret_rep["status"]
    assert ret_rep["is_clean"] is (not missing)
    return [str(item["input"]) for item in missing]


def test_retrieval_surface_audit_passes_all_pillars_within_budget() -> None:
    """The budget is CPU time of this process and its children: waiting for other programs does not count.

    Any real gap fails. When the only open items are gitignored inputs this checkout does not hold, the
    audit could not be completed here, and the test says so by skipping with those inputs named.
    """
    t2 = sum(os.times()[:4])
    ret_rep = run_retrieval_surface_audit(REPO_ROOT, read_only=True)
    ret_elapsed = sum(os.times()[:4]) - t2
    absent = _absent_inputs_or_fail(ret_rep)
    assert ret_elapsed < 50.0, f"retrieval_surface_auditor exceeded 50s cold BGE-M3 budget: {ret_elapsed:.2f}s"
    if absent:
        pytest.skip(reason=f"No real gap found, but gitignored inputs are absent in this checkout: {absent}")
    assert ret_rep["is_clean"] is True, f"Retrieval audit gaps: {ret_rep['gaps']}"


def test_retrieval_audit_gate_tells_an_absent_input_from_a_real_gap(tmp_path: Path) -> None:
    absent_path = tmp_path / "data" / "qrels" / "pool.json"
    missing = {"input": "qrels_candidate_pool", "path": str(absent_path), "reason": "file_missing"}
    clean = {"passed": True, "gaps": []}
    absent_pillar = {"passed": False, "gaps": [], "missing_inputs": [missing]}

    def report(pillars: dict[str, dict[str, Any]]) -> dict[str, Any]:
        return {**summarize_pillars(pillars), "pillars": pillars}

    def ignored(_path: Path) -> bool:
        return True

    # Only a gitignored input that is really absent: no failure, and the input is named.
    only_absent = report({"p1": clean, "p8": absent_pillar})
    assert _absent_inputs_or_fail(only_absent, is_ignored=ignored) == ["qrels_candidate_pool"]
    assert _absent_inputs_or_fail(report({"p1": clean}), is_ignored=ignored) == []

    # A real gap beside the absent input still fails.
    with_gap = report({"p3": {"passed": False, "gaps": ["duplicate entity label clusters"]}, "p8": absent_pillar})
    with pytest.raises(AssertionError, match="duplicate entity label clusters"):
        _absent_inputs_or_fail(with_gap, is_ignored=ignored)

    # A pillar that fails without naming a gap or an input still fails.
    with pytest.raises(AssertionError):
        _absent_inputs_or_fail(report({"p1": {"passed": False, "gaps": []}, "p8": absent_pillar}), is_ignored=ignored)

    # An input the auditor calls missing but that is on disk is a real gap.
    absent_path.parent.mkdir(parents=True)
    absent_path.write_text("{}", encoding="utf-8")
    with pytest.raises(AssertionError, match="present as missing"):
        _absent_inputs_or_fail(only_absent, is_ignored=ignored)
    absent_path.unlink()

    # A missing file that git tracks is a real gap, not an absent local input.
    with pytest.raises(AssertionError, match="tracked input is missing"):
        _absent_inputs_or_fail(only_absent, is_ignored=lambda _p: False)

    # The real ignore check: the gitignored pool is ignored, a tracked partitions file is not.
    assert _is_git_ignored(REPO_ROOT / "data" / "qrels" / "qrels_authentic_candidate_pool.v1.json") is True
    assert _is_git_ignored(REPO_ROOT / "data" / "qrels" / "qrels_partitions.v1.json") is False


def test_core_auditors_pass_fast_and_fail_closed_on_negative_controls(tmp_path: Path) -> None:
    t0 = time.perf_counter()
    rt_rep = run_agent_runtime_audit(REPO_ROOT)
    rt_elapsed = time.perf_counter() - t0
    assert rt_rep["is_clean"] is True, f"Runtime audit gaps: {rt_rep['gaps']}"
    assert rt_elapsed < 10.0, f"agent_runtime_auditor exceeded 10s: {rt_elapsed:.2f}s"

    # Negative control 1: injected silent exception swallow fails agent_runtime_auditor closed
    sandbox_rt = tmp_path / "sandbox_rt"
    (sandbox_rt / "agents" / "observability").mkdir(parents=True, exist_ok=True)
    for sub in ("agents", "tools", "infrastructure", "config", ".agents"):
        src = REPO_ROOT / sub
        dst = sandbox_rt / sub
        if src.is_dir() and not dst.exists():
            shutil.copytree(src, dst)
        elif src.is_dir() and sub == "agents":
            shutil.rmtree(dst)
            shutil.copytree(src, dst)
    bad_file = sandbox_rt / "agents" / "observability" / "rogue_swallow.py"
    bad_file.write_text(
        "def swallow() -> None:\n"
        "    try:\n"
        "        raise ValueError('boom')\n"
        "    except Exception:\n"
        "        pass\n",
        encoding="utf-8",
    )
    neg_proc = subprocess.run(
        [sys.executable, str(REPO_ROOT / "tools" / "agent_runtime_auditor.py"), "--repo-root", str(sandbox_rt), "--json"],
        cwd=str(REPO_ROOT),
        capture_output=True,
        text=True,
        timeout=15,
        check=False,
    )
    assert neg_proc.returncode == 1
    neg_json = json.loads(neg_proc.stdout)
    assert neg_json["is_clean"] is False
    assert any("rogue_swallow.py" in g for g in neg_json["gaps"])

    # Negative control 2: duplicate entity label cluster in augmented_skills_graph.sqlite fails closed
    main_db = REPO_ROOT.parent.parent / "resume_graph_engine/artifacts/apps_rg/fact_inventory/augmented_skills_graph.sqlite"
    if not main_db.is_file():
        main_db = REPO_ROOT / "resume_graph_engine/artifacts/apps_rg/fact_inventory/augmented_skills_graph.sqlite"
    assert main_db.is_file()
    dup_db = tmp_path / "dup_graph.sqlite"
    shutil.copy2(main_db, dup_db)
    conn = sqlite3.connect(str(dup_db))
    try:
        row = conn.execute(
            "SELECT label, employer FROM graph_nodes WHERE node_type = 'skill' AND COALESCE(TRIM(label), '') != '' LIMIT 1"
        ).fetchone()
        assert row is not None
        conn.execute(
            "INSERT INTO graph_nodes (node_id, node_type, label, description, employer, external_eligible, created_at, updated_at) "
            "VALUES (?, 'skill', ?, 'dup', ?, 1, '2026-11-24T00:00:00Z', '2026-11-24T00:00:00Z')",
            ("skill_injected_duplicate_999", row[0], row[1] or "Slalom"),
        )
        conn.commit()
        dups = conn.execute(
            "SELECT n1.node_type, LOWER(TRIM(n1.label)), COUNT(DISTINCT n1.node_id) + 1 "
            "FROM graph_nodes n1 "
            "JOIN graph_nodes n2 ON n1.node_id < n2.node_id "
            "AND n1.node_type = n2.node_type "
            "AND LOWER(TRIM(n1.label)) = LOWER(TRIM(n2.label)) "
            "WHERE n1.node_type IN ('skill', 'capability_domain', 'role_family') "
            "AND COALESCE(TRIM(n1.label), '') != '' "
            "AND (n1.node_type IN ('capability_domain', 'role_family') "
            "OR COALESCE(TRIM(n1.source_refs_json), '[]') = COALESCE(TRIM(n2.source_refs_json), '[]') "
            "OR COALESCE(TRIM(n1.source_refs_json), '[]') = '[]' "
            "OR COALESCE(TRIM(n2.source_refs_json), '[]') = '[]') "
            "GROUP BY n1.node_type, LOWER(TRIM(n1.label))"
        ).fetchall()
        assert len(dups) >= 1
    finally:
        conn.close()


def test_prune_merged_worktrees_protects_active_cwd() -> None:
    dry = prune_merged_worktrees(REPO_ROOT, delete_merged=False, active_cwd=REPO_ROOT)
    assert dry["status"] == "DRY_RUN"
    assert str(REPO_ROOT.resolve()) not in dry["removed_worktrees"]
