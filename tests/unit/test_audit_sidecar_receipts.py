"""Behavioral tests for tools/audit_sidecar_receipts.py against receipts written by the real launcher into tmp_path."""

from __future__ import annotations

import json
import os
import subprocess
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from tools import audit_sidecar_receipts as audit
from tools import run_sidecar

AGENT = "agents-core-runtime-orchestration"
OTHER_AGENT = "agents-research-intelligence-handoff"
LAUNCH = {"launch": "pasted", "sidecar_id": None}


def _git(args: list[str], cwd: Path) -> str:
    proc = subprocess.run(
        ["git", *args], cwd=str(cwd), capture_output=True, text=True, shell=False, timeout=30, check=True
    )
    return proc.stdout.strip()


def _init_repo(base_dir: Path) -> Path:
    repo = base_dir / "agents"
    (repo / "automations" / "prompts").mkdir(parents=True)
    (repo / "automations" / "prompts" / "keep.md").write_text("x\n", encoding="utf-8")
    _git(["init", "-b", "main"], cwd=repo)
    _git(["config", "user.email", "test@example.com"], cwd=repo)
    _git(["config", "user.name", "Test Runner"], cwd=repo)
    _git(["add", "."], cwd=repo)
    _git(["commit", "-m", "init"], cwd=repo)
    return repo.resolve()


def _commit(repo: Path, name: str) -> None:
    (repo / name).write_text("x\n", encoding="utf-8")
    _git(["add", "."], cwd=repo)
    _git(["commit", "-m", name], cwd=repo)


def _preflight(repo: Path, root: Path, run_id: str, *, agent: str = AGENT, fail: bool = False) -> dict[str, Any]:
    def _run(chk: run_sidecar.CheckSpec, exec_root: Path, py_bin: str, env: dict[str, str]) -> dict[str, Any]:
        if fail:
            return {"name": chk.name, "exit_code": 1, "status": "FAIL", "payload": {"is_clean": False, "gaps": ["broken"]}}
        if chk.kind == "pytest":
            return {"name": chk.name, "exit_code": 0, "status": "PASS", "stdout_text": "2 passed in 0.10s\n"}
        return {"name": chk.name, "exit_code": 0, "status": "PASS", "payload": {"is_clean": True}}

    return run_sidecar.run_preflight(
        agent, exec_root=repo, primary_root=repo, launch_info=LAUNCH, run_id=run_id,
        check_executor=_run, receipts_root=root,
    )


def _restamp(root: Path, run_id: str, *, days_ago: float, agent: str = AGENT, receipt_days_ago: float | None = None) -> None:
    """Move a run back in time the way its own writer would have stamped it: both files re-sealed, digests agreeing.

    The preflight record is stamped ``days_ago``; the receipt (when there is one) ``receipt_days_ago``, by default
    the same moment.
    """
    run_dir = root / agent / run_id

    def stamp(days: float) -> str:
        at = datetime.now(timezone.utc) - timedelta(days=days)
        return at.replace(microsecond=0).isoformat().replace("+00:00", "Z")

    pre = run_dir / "preflight.json"
    if pre.is_file():
        record = json.loads(pre.read_text(encoding="utf-8"))
        record["timestamp_utc"] = stamp(days_ago)
        pre.write_text(json.dumps(audit.seal(record)), encoding="utf-8")
    receipt_file = run_dir / "receipt.json"
    if receipt_file.is_file():
        receipt = json.loads(receipt_file.read_text(encoding="utf-8"))
        receipt["timestamp_utc"] = stamp(days_ago if receipt_days_ago is None else receipt_days_ago)
        if pre.is_file() and isinstance(receipt.get("preflight"), dict):
            receipt["preflight"]["sha256"] = audit.sha256_file(pre)
        receipt_file.write_text(json.dumps(audit.seal(receipt)), encoding="utf-8")


def _types(report: dict[str, Any], agent: str = AGENT) -> list[str]:
    return [f["type"] for f in report["findings"] if f["agent_id"] == agent]


def _snapshot(root: Path) -> dict[str, bytes]:
    return {str(p.relative_to(root)): p.read_bytes() for p in sorted(root.rglob("*")) if p.is_file()}


def _rewrite(path: Path, **changes: Any) -> None:
    doc = json.loads(path.read_text(encoding="utf-8"))
    doc.update(changes)
    path.write_text(json.dumps(doc, indent=2), encoding="utf-8")


def test_valid_receipt_reports_outcome_commit_commits_behind_and_age(tmp_path: Path) -> None:
    repo, root = _init_repo(tmp_path), tmp_path / "receipts"
    judged_sha = _git(["rev-parse", "HEAD"], cwd=repo)
    _preflight(repo, root, "run-1")
    _commit(repo, "later_one.txt")
    _commit(repo, "later_two.txt")
    before = _snapshot(root)

    now = datetime.now(timezone.utc) + timedelta(days=3)
    report = audit.audit_receipts(root, repo_root=repo, agent_ids=[AGENT], now=now)

    assert report["status"] == "PASS" and report["findings"] == []
    assert report["totals"] == {"receipts": 1, "valid": 1, "legacy": 0, "invalid": 0, "open_runs": 0}
    newest = report["agents"][AGENT]["newest"]
    assert newest["kind"] == "valid" and newest["outcome"] == "COMPLETE" and newest["run_id"] == "run-1"
    assert newest["commit"] == judged_sha and newest["tree_state"] == "clean"
    assert newest["commits_behind_head"] == 2
    assert 2.9 < newest["age_days"] < 3.1
    assert report["head_sha"] == _git(["rev-parse", "HEAD"], cwd=repo)
    assert _snapshot(root) == before  # read-only


_BEFORE_CUTOVER = datetime(2026, 12, 1, tzinfo=timezone.utc)


def _legacy_doc(run_id: str, stamp: str = "2026-12-01T00:00:00Z") -> dict[str, Any]:
    return {
        "schema_version": "agents.sidecar_run_receipt.v1", "agent_id": AGENT, "run_id": run_id,
        "launch": "pasted", "sidecar_id": None, "outcome": "COMPLETE", "worktree": None, "branch": None,
        "parked": [], "skipped": [], "checks": [], "timestamp_utc": stamp,
    }


def _write_receipt(root: Path, run_id: str, doc: dict[str, Any], *, modified: datetime | None = None) -> Path:
    run_dir = root / AGENT / run_id
    run_dir.mkdir(parents=True, exist_ok=True)
    path = run_dir / "receipt.json"
    path.write_text(json.dumps(doc), encoding="utf-8")
    if modified is not None:
        os.utime(path, (modified.timestamp(), modified.timestamp()))
    return run_dir


def test_legacy_receipts_are_reported_as_legacy_not_as_failures(tmp_path: Path) -> None:
    root = tmp_path / "receipts"
    run_dir = _write_receipt(root, "20261201T000000Z-abc123", _legacy_doc("20261201T000000Z-abc123"),
                             modified=_BEFORE_CUTOVER)
    report = audit.audit_receipts(root, repo_root=None, agent_ids=[AGENT])
    assert report["status"] == "PASS" and report["findings"] == []
    assert report["totals"]["legacy"] == 1 and report["totals"]["valid"] == 0
    row = report["agents"][AGENT]
    assert row["newest"]["kind"] == "legacy" and row["newest"]["commit"] is None and row["newest_valid"] is None
    assert audit.main([str(root)]) == 0

    # A legacy receipt is not proof: it does not satisfy the freshness limit.
    stale = audit.audit_receipts(root, repo_root=None, agent_ids=[AGENT], max_age_days=10000)
    assert [f["type"] for f in stale["findings"]] == ["STALE_OR_MISSING_RECEIPT"]


def test_edited_unbacked_and_misfiled_receipts_are_findings(tmp_path: Path) -> None:
    repo, root = _init_repo(tmp_path), tmp_path / "receipts"

    # Outcome edited by hand after the fact (PARKED/BLOCKED/NEEDS_WORKTREE turned into COMPLETE).
    _preflight(repo, root, "run-edited", fail=True)
    run_sidecar.record_terminal_receipt(
        AGENT, exec_root=repo, primary_root=repo, launch_info=LAUNCH, run_id="run-edited",
        outcome="PARKED", reason="waiting on a decision", receipts_root=root,
    )
    _rewrite(root / AGENT / "run-edited" / "receipt.json", outcome="COMPLETE")

    # A hand-written v2 COMPLETE with a self-consistent digest but no preflight record behind it.
    forged_dir = root / AGENT / "run-forged"
    forged_dir.mkdir(parents=True)
    forged = audit.seal({
        "schema_version": audit.RECEIPT_SCHEMA_VERSION, "agent_id": AGENT, "run_id": "run-forged", "launch": "pasted",
        "outcome": "COMPLETE", "reason": None, "judged": {"head_sha": "a" * 40, "tree_state": "clean"},
        "preflight": None, "checks": [{"name": "trust_me", "status": "PASS", "output_sha256": "b" * 64}],
        "timestamp_utc": "2026-12-25T00:00:00Z",
    })
    (forged_dir / "receipt.json").write_text(json.dumps(forged), encoding="utf-8")

    # A genuine receipt copied into another run's folder, and one whose preflight record was swapped afterwards.
    _preflight(repo, root, "run-real")
    copied_dir = root / AGENT / "run-copied"
    copied_dir.mkdir()
    for name in ("receipt.json", "preflight.json"):
        (copied_dir / name).write_bytes((root / AGENT / "run-real" / name).read_bytes())
    _preflight(repo, root, "run-swapped")
    _rewrite(root / AGENT / "run-swapped" / "preflight.json", outcome="COMPLETE", dry_run=False)

    # PARKED without a reason, and a check row without an output digest.
    bare_dir = root / AGENT / "run-bare"
    bare_dir.mkdir()
    bare = audit.seal({
        "schema_version": audit.RECEIPT_SCHEMA_VERSION, "agent_id": AGENT, "run_id": "run-bare", "launch": "pasted",
        "outcome": "PARKED", "reason": "", "judged": {"head_sha": "a" * 40, "tree_state": "clean"},
        "preflight": None, "checks": [{"name": "no_digest", "status": "PASS"}], "timestamp_utc": "2026-12-25T00:00:00Z",
    })
    (bare_dir / "receipt.json").write_text(json.dumps(bare), encoding="utf-8")
    (root / AGENT / "run-garbage").mkdir()
    (root / AGENT / "run-garbage" / "receipt.json").write_text("{not json", encoding="utf-8")

    report = audit.audit_receipts(root, repo_root=repo, agent_ids=[AGENT])
    by_run: dict[str, str] = {}
    for f in report["findings"]:
        by_run[f["run_id"]] = by_run.get(f["run_id"], "") + " | " + f["detail"]

    assert report["status"] == "FAIL" and report["totals"]["valid"] == 1 and report["totals"]["invalid"] == 6
    assert "binding digest does not match" in by_run["run-edited"]
    assert "preflight record outcome is 'NEEDS_WORKTREE'" in by_run["run-edited"]
    assert "cites no preflight record" in by_run["run-forged"] and "no preflight record on disk" in by_run["run-forged"]
    assert "does not match its folder 'run-copied'" in by_run["run-copied"]
    assert "not the one this receipt was written against" in by_run["run-swapped"]
    assert "PARKED receipt carries no reason" in by_run["run-bare"] and "no SHA-256 digest" in by_run["run-bare"]
    assert "unreadable" in by_run["run-garbage"]
    assert "run-real" not in by_run
    assert audit.main([str(root), "--repo-root", str(repo)]) == 1


def test_max_age_days_fails_for_missing_and_stale_agents(tmp_path: Path) -> None:
    repo, root = _init_repo(tmp_path), tmp_path / "receipts"
    _preflight(repo, root, "run-open", fail=True)  # preflight only: an open run, not a receipt
    _restamp(root, "run-open", days_ago=1)  # the clean run below answers it
    _preflight(repo, root, "run-1")
    agents = [AGENT, OTHER_AGENT]

    fresh = audit.audit_receipts(root, repo_root=repo, agent_ids=agents, max_age_days=7)
    assert [(f["type"], f["agent_id"]) for f in fresh["findings"]] == [("STALE_OR_MISSING_RECEIPT", OTHER_AGENT)]
    assert fresh["agents"][AGENT]["open_runs"] == 1 and fresh["agents"][OTHER_AGENT]["newest"] is None

    _preflight(repo, root, "run-2", agent=OTHER_AGENT)
    assert audit.audit_receipts(root, repo_root=repo, agent_ids=agents, max_age_days=7)["status"] == "PASS"

    later = datetime.now(timezone.utc) + timedelta(days=8)
    stale = audit.audit_receipts(root, repo_root=repo, agent_ids=agents, max_age_days=7, now=later)
    assert sorted(f["agent_id"] for f in stale["findings"]) == sorted(agents)
    assert all("days old (limit 7" in f["detail"] for f in stale["findings"])
    assert audit.audit_receipts(root, repo_root=repo, agent_ids=agents, now=later)["status"] == "PASS"


def test_missing_receipts_root_is_not_checked_unless_explicitly_allowed(tmp_path: Path, capsys: Any) -> None:
    root = tmp_path / "no_receipts_yet"

    # Previously: status PASS and exit 0, an unread input reported as clean.
    assert audit.main([str(root), "--json"]) == audit.EXIT_NOT_CHECKED == 2
    report = json.loads(capsys.readouterr().out)
    assert report["status"] == "NOT_CHECKED" and report["is_clean"] is False
    assert report["receipts_root"] == str(root) and report["receipts_root_exists"] is False
    assert "does not exist" in report["not_checked_reason"] and report["agents"] == {}
    assert audit.main([str(root), "--json", "--max-age-days", "7"]) == 2
    assert json.loads(capsys.readouterr().out)["status"] == "NOT_CHECKED"

    # Explicitly allowed: an absent root is "no receipts yet", audited for all seven agents.
    assert audit.main([str(root), "--json", "--allow-missing-root"]) == 0
    allowed = json.loads(capsys.readouterr().out)
    assert allowed["status"] == "PASS" and allowed["receipts_root_exists"] is False
    assert sorted(allowed["agents"]) == sorted(run_sidecar.AGENT_SPECS) and len(allowed["agents"]) == 7
    assert audit.main([str(root), "--json", "--allow-missing-root", "--max-age-days", "7"]) == 1
    stale = json.loads(capsys.readouterr().out)
    assert stale["finding_count"] == 7 and {f["type"] for f in stale["findings"]} == {"STALE_OR_MISSING_RECEIPT"}
    assert not root.exists()

    # An existing, empty root is a checked root.
    root.mkdir()
    assert audit.main([str(root), "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["status"] == "PASS"


def test_freshness_counts_only_receipts_in_which_checks_were_judged(tmp_path: Path) -> None:
    """Previously any valid receipt satisfied --max-age-days, including BLOCKED ones and bare PARKED claims."""
    repo, root = _init_repo(tmp_path), tmp_path / "receipts"
    agents = [AGENT, OTHER_AGENT]

    # AGENT: a launch that was blocked before anything was judged. OTHER_AGENT: a bare PARKED claim.
    run_sidecar.write_run_receipt(
        primary_root=repo, agent_id=AGENT, run_id="run-wrong-dir", launch="pasted", outcome="BLOCKED",
        reason="REPO_CONTAINMENT_ERROR: launched from the wrong directory",
        judged={"checkout": "/elsewhere", "head_sha": None, "tree_state": "unknown"}, receipts_root=root,
    )
    run_sidecar.record_terminal_receipt(
        OTHER_AGENT, exec_root=repo, primary_root=repo, launch_info=LAUNCH, run_id="run-claim",
        outcome="PARKED", reason="will look later", receipts_root=root,
    )
    report = audit.audit_receipts(root, repo_root=repo, agent_ids=agents, max_age_days=1)
    assert report["totals"]["valid"] == 2 and report["totals"]["invalid"] == 0
    stale = {f["agent_id"]: f["detail"] for f in report["findings"] if f["type"] == "STALE_OR_MISSING_RECEIPT"}
    assert sorted(stale) == sorted(agents)
    assert "BLOCKED: the run reached no verdict" in stale[AGENT]
    assert "no check in it reached a verdict" in stale[OTHER_AGENT]
    for agent in agents:
        row = report["agents"][agent]
        assert row["newest_valid"] is not None and row["newest_judged"] is None
        assert row["newest_valid"]["counts_as_fresh"] is False

    # A preflight that was BLOCKED on one check judged the others, but the run reached no verdict: still not fresh.
    def _one_blocked(chk: run_sidecar.CheckSpec, exec_root: Path, py_bin: str, env: dict[str, str]) -> dict[str, Any]:
        return {"name": chk.name, "exit_code": 124, "status": "BLOCKED", "detail": "timed out"}

    run_sidecar.run_preflight(AGENT, exec_root=repo, primary_root=repo, launch_info=LAUNCH, run_id="run-blocked",
                              check_executor=_one_blocked, receipts_root=root)
    again = audit.audit_receipts(root, repo_root=repo, agent_ids=agents, max_age_days=1)
    assert _types(again) == ["LATEST_RUN_NO_VERDICT", "STALE_OR_MISSING_RECEIPT"]
    assert again["agents"][AGENT]["newest_judged"] is None
    assert again["agents"][AGENT]["receipt_counts"]["valid"] == 2

    # Checks judged at a commit git can find: that, and only that, is fresh.
    for earlier in ("run-wrong-dir", "run-blocked"):
        _restamp(root, earlier, days_ago=0.5)
    _preflight(repo, root, "run-judged")
    fresh = audit.audit_receipts(root, repo_root=repo, agent_ids=agents, max_age_days=1)
    assert [f for f in fresh["findings"] if f["agent_id"] == AGENT] == []
    assert fresh["agents"][AGENT]["newest_judged"]["run_id"] == "run-judged"
    assert fresh["agents"][AGENT]["newest_judged"]["judged_checks"] == len(run_sidecar.AGENT_SPECS[AGENT].checks)


def _forged_complete(repo: Path, root: Path, run_id: str, *, head_sha: str, stamp: str) -> None:
    """A hand-written, self-consistent COMPLETE pair (both files re-sealed): the binding digests all agree."""
    run_dir = root / AGENT / run_id
    run_dir.mkdir(parents=True)
    checks = [{"name": "c", "status": "PASS", "output_sha256": "1" * 64}]
    judged = {"head_sha": head_sha, "tree_state": "clean"}
    record = audit.seal({"schema_version": audit.PREFLIGHT_SCHEMA_VERSION, "agent_id": AGENT, "run_id": run_id,
                         "launch": "pasted", "outcome": "COMPLETE", "judged": judged, "checks": checks,
                         "timestamp_utc": stamp})
    (run_dir / "preflight.json").write_text(json.dumps(record), encoding="utf-8")
    receipt = audit.seal({
        "schema_version": audit.RECEIPT_SCHEMA_VERSION, "agent_id": AGENT, "run_id": run_id, "outcome": "COMPLETE",
        "launch": "pasted", "checks": checks, "judged": judged, "timestamp_utc": stamp,
        "preflight": {"file": "preflight.json", "sha256": audit.sha256_file(run_dir / "preflight.json"), "outcome": "COMPLETE"},
    })
    (run_dir / "receipt.json").write_text(json.dumps(receipt), encoding="utf-8")


def test_future_timestamps_and_commits_git_cannot_find_are_findings(tmp_path: Path) -> None:
    """Previously both audited PASS: age -3650 days satisfied any limit and commits_behind was simply None."""
    repo, root = _init_repo(tmp_path), tmp_path / "receipts"
    head = _git(["rev-parse", "HEAD"], cwd=repo)
    now = datetime.now(timezone.utc)
    iso = lambda moment: moment.replace(microsecond=0).isoformat().replace("+00:00", "Z")  # noqa: E731

    _forged_complete(repo, root, "run-future", head_sha=head, stamp=iso(now + timedelta(days=3650)))
    future = audit.audit_receipts(root, repo_root=repo, agent_ids=[AGENT], max_age_days=7)
    assert future["totals"]["valid"] == 1
    assert sorted(f["type"] for f in future["findings"]) == ["FUTURE_TIMESTAMP", "STALE_OR_MISSING_RECEIPT"]
    newest = future["agents"][AGENT]["newest_valid"]
    assert newest["timestamp_in_future"] is True and newest["age_days"] < 0 and newest["counts_as_fresh"] is False
    assert audit.audit_receipts(root, repo_root=repo, agent_ids=[AGENT])["status"] == "FAIL"  # without --max-age-days too

    root2 = tmp_path / "receipts2"
    _forged_complete(repo, root2, "run-ghost", head_sha="e" * 40, stamp=iso(now))
    ghost = audit.audit_receipts(root2, repo_root=repo, agent_ids=[AGENT], max_age_days=7)
    assert sorted(f["type"] for f in ghost["findings"]) == ["STALE_OR_MISSING_RECEIPT", "UNRESOLVABLE_COMMIT"]
    row = ghost["agents"][AGENT]["newest_valid"]
    assert row["commit_resolvable"] is False and row["commits_behind_head"] is None
    assert "git cannot find its commit" in row["not_fresh_reason"]

    # Control: the same pair at a real commit, stamped now, is clean and fresh.
    root3 = tmp_path / "receipts3"
    _forged_complete(repo, root3, "run-real", head_sha=head, stamp=iso(now))
    assert audit.audit_receipts(root3, repo_root=repo, agent_ids=[AGENT], max_age_days=7)["status"] == "PASS"
    # A few seconds of clock skew is not "the future".
    root4 = tmp_path / "receipts4"
    _forged_complete(repo, root4, "run-skew", head_sha=head, stamp=iso(now + timedelta(seconds=60)))
    assert audit.audit_receipts(root4, repo_root=repo, agent_ids=[AGENT], max_age_days=7)["status"] == "PASS"


def test_legacy_means_written_before_the_cutover_not_any_file_without_the_schema(tmp_path: Path) -> None:
    """Previously any file with schema v1 or no schema field at all was legacy with no finding, whatever its date."""
    repo, root = _init_repo(tmp_path), tmp_path / "receipts"
    cutover = audit.legacy_cutover()
    assert cutover == datetime(2026, 12, 26, tzinfo=timezone.utc)
    after = cutover + timedelta(days=2)
    stamp_after = after.isoformat().replace("+00:00", "Z")

    def kind(run_id: str, doc: dict[str, Any], *, modified: datetime) -> tuple[str, str]:
        run_dir = _write_receipt(root, run_id, doc, modified=modified)
        verdict, problems = audit.validate_receipt(doc, run_dir)
        return verdict, " | ".join(problems)

    assert kind("old", _legacy_doc("old"), modified=_BEFORE_CUTOVER) == ("legacy", "")
    assert kind("old-no-schema", {"outcome": "COMPLETE", "timestamp_utc": "2026-11-30T00:00:00Z"},
                modified=_BEFORE_CUTOVER) == ("legacy", "")

    verdict, why = kind("new-v1", _legacy_doc("new-v1", stamp_after), modified=after)
    assert verdict == "invalid" and "on or after the binding cutover" in why
    verdict, why = kind("new-no-schema", {"outcome": "COMPLETE", "timestamp_utc": stamp_after}, modified=after)
    assert verdict == "invalid" and "on or after the binding cutover" in why
    # Backdating the stamp inside a file written after the cutover does not make it legacy.
    verdict, why = kind("backdated", _legacy_doc("backdated"), modified=after)
    assert verdict == "invalid" and "written or modified at" in why
    verdict, why = kind("undated", {"outcome": "COMPLETE"}, modified=_BEFORE_CUTOVER)
    assert verdict == "invalid" and "no readable timestamp" in why

    # A bound receipt edited, relabelled v1 and stripped of its digest is not legacy either.
    done = _preflight(repo, root, "run-real")
    path = Path(done["receipt_path"])
    doc = json.loads(path.read_text(encoding="utf-8"))
    doc["schema_version"] = "agents.sidecar_run_receipt.v1"
    doc.pop("binding_sha256")
    doc["judged"]["head_sha"] = "0" * 40
    doc["timestamp_utc"] = "2026-12-01T00:00:00Z"
    verdict, why = kind("run-real", doc, modified=_BEFORE_CUTOVER)
    assert verdict == "invalid" and "relabelled as legacy" in why and "preflight record" in why

    report = audit.audit_receipts(root, repo_root=repo, agent_ids=[AGENT])
    assert report["status"] == "FAIL" and report["totals"]["legacy"] == 2 and report["totals"]["invalid"] == 5
    # The cutover is the date recorded in the tool; a caller may pin another one, and it is applied the same way.
    earlier = audit.audit_receipts(root, repo_root=repo, agent_ids=[AGENT], cutover=datetime(2026, 11, 1, tzinfo=timezone.utc))
    assert earlier["totals"]["legacy"] == 0 and earlier["legacy_cutover_utc"] == "2026-11-01T00:00:00Z"


def test_staged_needs_its_manifests_and_a_branch_that_exists_or_a_merged_commit(tmp_path: Path) -> None:
    """Previously a sealed STAGED receipt was valid with no stage_result, no manifest and a branch that never existed."""
    repo, root = _init_repo(tmp_path), tmp_path / "receipts"
    head = _git(["rev-parse", "HEAD"], cwd=repo)
    _preflight(repo, root, "run-s", fail=True)
    run_dir = root / AGENT / "run-s"
    now = datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")

    def staged(**changes: Any) -> tuple[str, str]:
        doc = {
            "schema_version": audit.RECEIPT_SCHEMA_VERSION, "agent_id": AGENT, "run_id": "run-s", "outcome": "STAGED",
            "launch": "pasted", "branch": "chore/fix", "worktree": "/w/fix", "checks": [],
            "judged": {"head_sha": head, "tree_state": "clean"}, "timestamp_utc": now,
            "preflight": {"file": "preflight.json", "sha256": audit.sha256_file(run_dir / "preflight.json"),
                          "outcome": "NEEDS_WORKTREE"},
            "stage_result": "STAGED",
            "staged_manifest_evidence": {"path": "/m/chore_fix.json", "sha256": "2" * 64, "head_sha": head},
        }
        doc.update(changes)
        verdict, problems = audit.validate_receipt(audit.seal(doc), run_dir, repo_root=repo)
        return verdict, " | ".join(problems)

    bare = staged(stage_result=None, staged_manifest_evidence=None, branch="no/such-branch")
    assert bare[0] == "invalid"
    for needle in ("stage_result None", "no staged manifest evidence", "no usable provision manifest",
                   "does not exist, and its staged commit is not merged"):
        assert needle in bare[1], needle

    # With the run's provision manifest and a branch git knows, the same receipt is valid.
    (run_dir / "manifest.json").write_text(json.dumps(audit.seal(
        {"agent_id": AGENT, "run_id": "run-s", "branch": "chore/fix", "worktree": "/w/fix"})), encoding="utf-8")
    _git(["branch", "chore/fix"], cwd=repo)
    assert staged() == ("valid", "")
    assert "judged commit" in staged(judged={"head_sha": "3" * 40, "tree_state": "clean"})[1]
    assert "names branch 'chore/fix', not 'chore/other'" in staged(branch="chore/other")[1]
    assert "names worktree" in staged(worktree="/w/elsewhere")[1]

    # The branch was deleted after its commit was merged: the merged commit is the record.
    _git(["branch", "-D", "chore/fix"], cwd=repo)
    assert staged() == ("valid", "")
    # Deleted and never merged: nothing is left of what the receipt says was staged.
    ghost = "4" * 40
    verdict, why = staged(judged={"head_sha": ghost, "tree_state": "clean"},
                          staged_manifest_evidence={"path": "/m/x.json", "sha256": "2" * 64, "head_sha": ghost})
    assert verdict == "invalid" and "does not exist, and its staged commit is not merged" in why


# --------------------------------------------------------------- what counts as fresh, and what the latest run said


def _park_over_defects(repo: Path, root: Path, run_id: str) -> None:
    """A preflight that found defects, closed by the real receipt phase as PARKED: nothing fixed, nothing staged."""
    assert _preflight(repo, root, run_id, fail=True)["outcome"] == "NEEDS_WORKTREE"
    done = run_sidecar.record_terminal_receipt(
        AGENT, exec_root=repo, primary_root=repo, launch_info=LAUNCH, run_id=run_id, outcome="PARKED",
        reason="will fix later", receipts_root=root,
    )
    assert done["outcome"] == "PARKED" and done["park_basis"] == audit.PARK_DEFECTS_UNRESOLVED


def _blocked(repo: Path, root: Path, run_id: str) -> None:
    run_sidecar.record_terminal_receipt(
        AGENT, exec_root=repo, primary_root=repo, launch_info=LAUNCH, run_id=run_id, outcome="BLOCKED",
        reason="tooling unavailable", receipts_root=root,
    )


def test_a_park_over_unresolved_defects_is_never_fresh_and_stays_a_finding_after_a_blocked_receipt(tmp_path: Path) -> None:
    """Previously one BLOCKED receipt under a new run id turned this into PASS, with the park counted as fresh."""
    repo, root = _init_repo(tmp_path), tmp_path / "receipts"
    _park_over_defects(repo, root, "run-defects")
    _restamp(root, "run-defects", days_ago=0.01)

    alone = audit.audit_receipts(root, repo_root=repo, agent_ids=[AGENT], max_age_days=7)
    assert _types(alone) == ["PARKED_NOT_A_CLEAN_CLOSE", "STALE_OR_MISSING_RECEIPT"]
    row = alone["agents"][AGENT]["newest_valid"]
    assert row["counts_as_fresh"] is False and row["clean_close"] is False
    assert "found defects" in row["not_fresh_reason"] and alone["agents"][AGENT]["newest_judged"] is None

    _blocked(repo, root, "run-later-blocked")
    for limit in (7, None):
        after = audit.audit_receipts(root, repo_root=repo, agent_ids=[AGENT], max_age_days=limit)
        assert after["status"] == "FAIL" and after["totals"]["valid"] == 2
        found = {f["type"]: f["run_id"] for f in after["findings"]}
        assert found["PARKED_NOT_A_CLEAN_CLOSE"] == "run-defects"
        assert found["LATEST_RUN_NO_VERDICT"] == "run-later-blocked"
        assert ("STALE_OR_MISSING_RECEIPT" in found) is (limit is not None)

    # A later run that judges again and closes cleanly answers all of it.
    _restamp(root, "run-later-blocked", days_ago=0.005)
    _preflight(repo, root, "run-clean")
    assert audit.audit_receipts(root, repo_root=repo, agent_ids=[AGENT], max_age_days=7)["status"] == "PASS"


def test_age_is_counted_from_when_the_checks_ran_not_from_when_the_receipt_was_written(tmp_path: Path) -> None:
    """Previously a preflight from 60 days ago, closed today, read as 0 days old."""
    repo, root = _init_repo(tmp_path), tmp_path / "receipts"
    _preflight(repo, root, "run-old-checks")
    _restamp(root, "run-old-checks", days_ago=60, receipt_days_ago=0)

    report = audit.audit_receipts(root, repo_root=repo, agent_ids=[AGENT], max_age_days=7)
    row = report["agents"][AGENT]["newest_valid"]
    assert row["kind"] == "valid" and row["problems"] == []
    assert 59.9 < row["age_days"] < 60.1 and row["checks_ran_at_utc"] != row["timestamp_utc"]
    assert _types(report) == ["STALE_OR_MISSING_RECEIPT"] and "days old (limit 7" in report["findings"][0]["detail"]
    assert audit.audit_receipts(root, repo_root=repo, agent_ids=[AGENT], max_age_days=90)["status"] == "PASS"

    # A preflight record stamped in the future makes its receipt a future one, whatever the receipt's own stamp.
    _preflight(repo, root, "run-future-checks")
    _restamp(root, "run-future-checks", days_ago=-30, receipt_days_ago=0)
    future = audit.audit_receipts(root, repo_root=repo, agent_ids=[AGENT], max_age_days=7)
    assert "FUTURE_TIMESTAMP" in _types(future)
    assert future["agents"][AGENT]["newest_judged"]["run_id"] == "run-old-checks"


def test_an_open_run_that_found_defects_after_the_last_clean_close_is_a_finding(tmp_path: Path) -> None:
    """Previously: COMPLETE three days ago, today's preflight found defects and was left open -> PASS."""
    repo, root = _init_repo(tmp_path), tmp_path / "receipts"
    _preflight(repo, root, "run-clean")
    _restamp(root, "run-clean", days_ago=3)
    assert audit.audit_receipts(root, repo_root=repo, agent_ids=[AGENT], max_age_days=7)["status"] == "PASS"

    assert _preflight(repo, root, "run-open-defects", fail=True)["receipt_path"] is None
    report = audit.audit_receipts(root, repo_root=repo, agent_ids=[AGENT], max_age_days=7)
    assert _types(report) == ["OPEN_RUN_NOT_CLOSED"] and report["findings"][0]["run_id"] == "run-open-defects"
    assert "found defects" in report["findings"][0]["detail"] and "run-clean" in report["findings"][0]["detail"]
    assert report["agents"][AGENT]["open_run_details"][0]["outcome"] == "NEEDS_WORKTREE"
    assert audit.audit_receipts(root, repo_root=repo, agent_ids=[AGENT])["status"] == "FAIL"  # no age limit needed

    # The same open run, older than the clean close, was answered by it.
    _restamp(root, "run-open-defects", days_ago=5)
    assert audit.audit_receipts(root, repo_root=repo, agent_ids=[AGENT], max_age_days=7)["status"] == "PASS"

    # An open run whose record cannot be read is said so, not counted and forgotten.
    (root / AGENT / "run-open-defects" / "preflight.json").write_text("{not json", encoding="utf-8")
    assert _types(audit.audit_receipts(root, repo_root=repo, agent_ids=[AGENT])) == ["OPEN_RUN_UNREADABLE"]


def test_a_blocked_run_after_the_last_clean_close_is_a_finding_and_names_how_far_head_moved(tmp_path: Path) -> None:
    """Previously: COMPLETE six days ago, a new commit, BLOCKED today -> PASS."""
    repo, root = _init_repo(tmp_path), tmp_path / "receipts"
    _preflight(repo, root, "run-clean")
    _restamp(root, "run-clean", days_ago=6)
    _commit(repo, "later.txt")
    _blocked(repo, root, "run-blocked-today")

    report = audit.audit_receipts(root, repo_root=repo, agent_ids=[AGENT], max_age_days=7)
    assert _types(report) == ["LATEST_RUN_NO_VERDICT"]
    assert "run-clean, 1 commit(s) behind HEAD" in report["findings"][0]["detail"]

    # The other order is no finding: the blocked run came first and the clean close answered it.
    _restamp(root, "run-clean", days_ago=0)
    _restamp_blocked = root / AGENT / "run-blocked-today" / "receipt.json"
    doc = json.loads(_restamp_blocked.read_text(encoding="utf-8"))
    doc["timestamp_utc"] = "2026-12-01T00:00:00Z"
    _restamp_blocked.write_text(json.dumps(audit.seal(doc)), encoding="utf-8")
    assert audit.validate_receipt(doc and json.loads(_restamp_blocked.read_text(encoding="utf-8")), _restamp_blocked.parent)[0] == "valid"
    assert audit.audit_receipts(root, repo_root=repo, agent_ids=[AGENT], max_age_days=7)["status"] == "PASS"


def test_checks_judged_on_uncommitted_changes_are_not_fresh_evidence_for_the_commit(tmp_path: Path) -> None:
    repo, root = _init_repo(tmp_path), tmp_path / "receipts"
    (repo / "uncommitted.txt").write_text("not in any commit\n", encoding="utf-8")
    assert _preflight(repo, root, "run-dirty")["judged"]["tree_state"] == "dirty"

    report = audit.audit_receipts(root, repo_root=repo, agent_ids=[AGENT], max_age_days=7)
    row = report["agents"][AGENT]["newest_valid"]
    assert row["outcome"] == "COMPLETE" and row["kind"] == "valid" and row["tree_state"] == "dirty"
    assert row["counts_as_fresh"] is False and "uncommitted changes" in row["not_fresh_reason"]
    assert _types(report) == ["STALE_OR_MISSING_RECEIPT"] and "uncommitted changes" in report["findings"][0]["detail"]

    (repo / "uncommitted.txt").unlink()
    _preflight(repo, root, "run-clean-tree")
    assert audit.audit_receipts(root, repo_root=repo, agent_ids=[AGENT], max_age_days=7)["status"] == "PASS"


def test_a_clean_receipt_from_an_unmerged_branch_is_not_fresh_until_the_branch_lands(tmp_path: Path) -> None:
    repo, root = _init_repo(tmp_path), tmp_path / "receipts"
    _git(["checkout", "-b", "feature"], cwd=repo)
    _commit(repo, "branch_only.txt")
    _preflight(repo, root, "run-1")
    _git(["checkout", "main"], cwd=repo)

    def newest() -> dict[str, Any]:
        return audit.audit_receipts(root, repo_root=repo, agent_ids=[AGENT], max_age_days=7)

    report = newest()
    row = report["agents"][AGENT]["newest"]
    assert row["counts_as_fresh"] is False and "neither HEAD nor main" in row["not_fresh_reason"]
    assert "STALE_OR_MISSING_RECEIPT" in _types(report)

    _git(["merge", "--no-ff", "-m", "land", "feature"], cwd=repo)
    assert newest()["agents"][AGENT]["newest"]["counts_as_fresh"] is True
