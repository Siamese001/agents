"""Tests for Companion Agents PR Governance, Overnight Staging, and 7-Agent Lifecycle Parity."""

from __future__ import annotations

import argparse
import json
import os
import subprocess
from pathlib import Path

import pytest

from tools.bounded_execution import HOLDER_PID_ENV, HOST_GATE_DIR_ENV, LEASE_ID_ENV
from tools.pr_governance import CONVENTIONAL_BRANCH_RE, build_parser
from tools.pr_governance_core.promotion import (
    cmd_submit,
    derive_branch_merge_title,
)


def _git(args: list[str], cwd: Path) -> subprocess.CompletedProcess[str]:
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env["GIT_TERMINAL_PROMPT"] = "0"
    return subprocess.run(
        ["git", *args],
        cwd=str(cwd),
        env=env,
        capture_output=True,
        text=True,
        check=True,
        timeout=20,
    )


def _init_temp_repo(base_dir: Path) -> Path:
    repo = base_dir / "companion_repo"
    repo.mkdir(parents=True, exist_ok=True)
    _git(["init", "-b", "main"], cwd=repo)
    _git(["config", "user.email", "test@example.com"], cwd=repo)
    _git(["config", "user.name", "Companion Tester"], cwd=repo)
    (repo / "README.md").write_text("# Companion Repo\n", encoding="utf-8")
    _git(["add", "README.md"], cwd=repo)
    _git(["commit", "-m", "chore(init): seed companion repository"], cwd=repo)
    return repo


_READINESS_STUB = """\
import argparse
import subprocess
import sys
from pathlib import Path

parser = argparse.ArgumentParser()
parser.add_argument("--repo-root", required=True)
parser.add_argument("--branch", required=True)
args, _ = parser.parse_known_args()


def git(*argv):
    return subprocess.run(
        ["git", *argv], cwd=args.repo_root, capture_output=True, text=True, check=True, timeout=20
    ).stdout.strip()


common = Path(git("rev-parse", "--path-format=absolute", "--git-common-dir"))
(common / "readiness_ran_on.txt").write_text(git("rev-parse", args.branch), encoding="utf-8")
sys.exit({exit_code})
"""


def _commit_readiness_stub(repo: Path, exit_code: int) -> None:
    """Give the temp repo a readiness script; without one, review runs nothing and still records a pass."""
    script = repo / "tools" / "verify_main_readiness.py"
    script.parent.mkdir(parents=True, exist_ok=True)
    script.write_text(_READINESS_STUB.format(exit_code=exit_code), encoding="utf-8")
    _git(["add", "tools/verify_main_readiness.py"], cwd=repo)
    _git(["commit", "-m", "chore(tools): add readiness stub"], cwd=repo)


def _readiness_ran_on(repo: Path) -> str | None:
    """The commit the readiness stub was run on, or None when it never ran."""
    marker = repo / ".git" / "readiness_ran_on.txt"
    return marker.read_text(encoding="utf-8") if marker.is_file() else None


def _write_readiness_receipt(repo: Path, slug: str, head_sha: str, outcome: str = "PASS") -> None:
    receipt = repo / "reports" / "readiness" / f"local_main_readiness_{slug}_receipt.json"
    receipt.parent.mkdir(parents=True, exist_ok=True)
    receipt.write_text(json.dumps({"terminal_outcome": outcome, "head_sha": head_sha}), encoding="utf-8")


@pytest.fixture
def own_gate_queue(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep the test out of the real queue for heavy gates, and from inheriting a real gate's place in it."""
    monkeypatch.setenv(HOST_GATE_DIR_ENV, str(tmp_path / "lease"))
    monkeypatch.delenv(LEASE_ID_ENV, raising=False)
    monkeypatch.delenv(HOLDER_PID_ENV, raising=False)


@pytest.mark.usefixtures("own_gate_queue")
def test_submit_stage_only_rebases_behind_main_without_mutating_main(tmp_path: Path) -> None:
    """Verify --stage-only rebases a behind-main branch, writes review + morning manifest, and leaves main untouched."""
    repo = _init_temp_repo(tmp_path)
    _commit_readiness_stub(repo, exit_code=0)
    wt_dir = repo / ".worktrees" / "fix_sample_bug"
    wt_dir.parent.mkdir(parents=True, exist_ok=True)
    _git(["worktree", "add", str(wt_dir), "-b", "fix/sample-bug", "main"], cwd=repo)

    (wt_dir / "feature_fix.py").write_text("VALUE = 42\n", encoding="utf-8")
    _git(["add", "feature_fix.py"], cwd=wt_dir)
    _git(["commit", "-m", "fix(outreach): harden empty payload handling"], cwd=wt_dir)
    submitted_sha = _git(["rev-parse", "fix/sample-bug"], cwd=repo).stdout.strip()

    # Advance main independently so fix/sample-bug is 1 commit behind main
    (repo / "main_advance.txt").write_text("main moved\n", encoding="utf-8")
    _git(["add", "main_advance.txt"], cwd=repo)
    _git(["commit", "-m", "chore(main): advance trunk"], cwd=repo)
    main_sha_before = _git(["rev-parse", "main"], cwd=repo).stdout.strip()

    args = argparse.Namespace(
        branch="fix/sample-bug",
        title=None,
        stage_only=True,
        delete_branch=True,
        skip_readiness_run=False,
        fail_fast=False,
        recheck_failed_only=False,
        full=False,
        worktree=str(wt_dir),
        repo_root=str(repo),
    )
    rc = cmd_submit(args)
    assert rc == 0

    main_sha_after = _git(["rev-parse", "main"], cwd=repo).stdout.strip()
    assert main_sha_after == main_sha_before, "--stage-only must never mutate main"

    manifest_file = repo / ".local" / "merge_queue" / "staged_morning_approvals" / "fix_sample_bug.json"
    assert manifest_file.is_file()
    manifest = json.loads(manifest_file.read_text(encoding="utf-8"))
    assert manifest["status"] == "STAGED_FOR_MORNING_APPROVAL"
    assert manifest["branch"] == "fix/sample-bug"
    assert manifest["base_commit_sha"] == main_sha_before
    assert manifest["title"] == "fix(outreach): harden empty payload handling"

    # Readiness ran on the rebased commit that was staged, not on the commit that was submitted.
    assert manifest["head_sha"] == _git(["rev-parse", "fix/sample-bug"], cwd=repo).stdout.strip() != submitted_sha
    assert _readiness_ran_on(repo) == manifest["head_sha"]


@pytest.mark.usefixtures("own_gate_queue")
def test_submit_interactive_rebases_merges_and_tears_down_worktree(tmp_path: Path) -> None:
    """Verify interactive submit auto-derives title, rebases behind-main branch, merges --no-ff, and prunes worktree."""
    repo = _init_temp_repo(tmp_path)
    _commit_readiness_stub(repo, exit_code=0)
    wt_dir = repo / ".worktrees" / "chore_agents_hygiene"
    wt_dir.parent.mkdir(parents=True, exist_ok=True)
    _git(["worktree", "add", str(wt_dir), "-b", "chore/agents-hygiene", "main"], cwd=repo)

    (wt_dir / "hygiene_note.txt").write_text("cleaned\n", encoding="utf-8")
    _git(["add", "hygiene_note.txt"], cwd=wt_dir)
    _git(["commit", "-m", "chore(hygiene): checkpoint sqlite journals"], cwd=wt_dir)
    submitted_sha = _git(["rev-parse", "chore/agents-hygiene"], cwd=repo).stdout.strip()

    (repo / "other.txt").write_text("other\n", encoding="utf-8")
    _git(["add", "other.txt"], cwd=repo)
    _git(["commit", "-m", "docs(readme): update notes"], cwd=repo)

    args = argparse.Namespace(
        branch="chore/agents-hygiene",
        title=None,
        stage_only=False,
        delete_branch=True,
        skip_readiness_run=False,
        fail_fast=False,
        recheck_failed_only=False,
        full=False,
        worktree=str(wt_dir),
        repo_root=str(repo),
    )
    rc = cmd_submit(args)
    assert rc == 0
    assert (repo / "hygiene_note.txt").is_file()
    assert not wt_dir.exists()
    log_subject = _git(["log", "-1", "--format=%s", "main"], cwd=repo).stdout.strip()
    assert "Merge branch 'chore/agents-hygiene' into main" in log_subject

    # The commit that was merged is the rebased one that readiness ran on.
    merged_sha = _git(["rev-parse", "main^2"], cwd=repo).stdout.strip()
    assert _readiness_ran_on(repo) == merged_sha != submitted_sha


@pytest.mark.usefixtures("own_gate_queue")
@pytest.mark.parametrize("stage_only", [True, False], ids=["stage_only", "merge"])
@pytest.mark.parametrize("refusal", ["readiness_fails", "skip_without_receipt", "skip_with_receipt_from_before_rebase"])
def test_submit_refuses_a_branch_that_readiness_did_not_pass(tmp_path: Path, refusal: str, stage_only: bool) -> None:
    """A failed readiness run, or a skip with no passing receipt for the rebased commit, stops the submit."""
    repo = _init_temp_repo(tmp_path)
    _commit_readiness_stub(repo, exit_code=1 if refusal == "readiness_fails" else 0)
    wt_dir = repo / ".worktrees" / "fix_sample_bug"
    _git(["worktree", "add", str(wt_dir), "-b", "fix/sample-bug", "main"], cwd=repo)
    (wt_dir / "feature_fix.py").write_text("VALUE = 42\n", encoding="utf-8")
    _git(["add", "feature_fix.py"], cwd=wt_dir)
    _git(["commit", "-m", "fix(outreach): harden empty payload handling"], cwd=wt_dir)
    submitted_sha = _git(["rev-parse", "fix/sample-bug"], cwd=repo).stdout.strip()
    (repo / "main_advance.txt").write_text("main moved\n", encoding="utf-8")
    _git(["add", "main_advance.txt"], cwd=repo)
    _git(["commit", "-m", "chore(main): advance trunk"], cwd=repo)
    main_before = _git(["rev-parse", "main"], cwd=repo).stdout.strip()
    if refusal == "skip_with_receipt_from_before_rebase":
        _write_readiness_receipt(repo, "fix_sample_bug", submitted_sha)

    rc = cmd_submit(
        argparse.Namespace(
            branch="fix/sample-bug",
            title=None,
            stage_only=stage_only,
            delete_branch=True,
            skip_readiness_run=refusal != "readiness_fails",
            fail_fast=False,
            recheck_failed_only=False,
            full=False,
            worktree=str(wt_dir),
            repo_root=str(repo),
        )
    )

    assert rc == 1
    assert _git(["rev-parse", "main"], cwd=repo).stdout.strip() == main_before
    assert (wt_dir / "feature_fix.py").is_file()
    assert not (repo / ".local" / "merge_queue" / "staged_morning_approvals" / "fix_sample_bug.json").exists()
    # The submit got as far as readiness: the branch was rebased, and only the failing case ran the script.
    rebased_sha = _git(["rev-parse", "fix/sample-bug"], cwd=repo).stdout.strip()
    assert rebased_sha != submitted_sha
    assert _readiness_ran_on(repo) == (rebased_sha if refusal == "readiness_fails" else None)


@pytest.mark.usefixtures("own_gate_queue")
@pytest.mark.parametrize("outcome", ["PASS", "FAIL"])
def test_submit_skip_flag_works_only_with_a_passing_receipt_for_the_same_commit(tmp_path: Path, outcome: str) -> None:
    """On a branch level with main, only a passing receipt for its exact commit replaces the readiness run."""
    repo = _init_temp_repo(tmp_path)
    _commit_readiness_stub(repo, exit_code=1)  # A run would fail, so only the receipt can let this through.
    wt_dir = repo / ".worktrees" / "fix_sample_bug"
    _git(["worktree", "add", str(wt_dir), "-b", "fix/sample-bug", "main"], cwd=repo)
    (wt_dir / "feature_fix.py").write_text("VALUE = 42\n", encoding="utf-8")
    _git(["add", "feature_fix.py"], cwd=wt_dir)
    _git(["commit", "-m", "fix(outreach): harden empty payload handling"], cwd=wt_dir)
    head_sha = _git(["rev-parse", "fix/sample-bug"], cwd=repo).stdout.strip()
    _write_readiness_receipt(repo, "fix_sample_bug", head_sha, outcome)

    rc = cmd_submit(
        argparse.Namespace(
            branch="fix/sample-bug",
            title=None,
            stage_only=True,
            delete_branch=True,
            skip_readiness_run=True,
            fail_fast=False,
            recheck_failed_only=False,
            full=False,
            worktree=str(wt_dir),
            repo_root=str(repo),
        )
    )

    manifest_file = repo / ".local" / "merge_queue" / "staged_morning_approvals" / "fix_sample_bug.json"
    assert _git(["rev-parse", "fix/sample-bug"], cwd=repo).stdout.strip() == head_sha
    assert _readiness_ran_on(repo) is None
    if outcome == "PASS":
        assert rc == 0
        assert json.loads(manifest_file.read_text(encoding="utf-8"))["head_sha"] == head_sha
    else:
        assert rc == 1
        assert not manifest_file.exists()


def test_submit_zero_commit_clean_branch_auto_prunes_noop(tmp_path: Path) -> None:
    """Verify zero-commit clean worktrees auto-prune cleanly without creating empty merge commits."""
    repo = _init_temp_repo(tmp_path)
    main_before = _git(["rev-parse", "main"], cwd=repo).stdout.strip()
    wt_dir = repo / ".worktrees" / "chore_noop_run"
    wt_dir.parent.mkdir(parents=True, exist_ok=True)
    _git(["worktree", "add", str(wt_dir), "-b", "chore/noop-run", "main"], cwd=repo)

    args = argparse.Namespace(
        branch="chore/noop-run",
        title=None,
        stage_only=True,
        delete_branch=True,
        skip_readiness_run=True,
        fail_fast=False,
        recheck_failed_only=False,
        full=False,
        worktree=str(wt_dir),
        repo_root=str(repo),
    )
    rc = cmd_submit(args)
    assert rc == 0
    assert not wt_dir.exists()
    assert _git(["rev-parse", "main"], cwd=repo).stdout.strip() == main_before


def test_parser_supports_stateless_worktree_flag_and_optional_submit_title() -> None:
    """Verify CLI parser accepts -C before/after subcommand, consolidate-host, --stage-only, and optional --title."""
    parser = build_parser()
    ns1 = parser.parse_args(["-C", "/tmp/wt", "submit", "chore/agents-test", "--stage-only"])
    assert ns1.command == "submit"
    assert ns1.stage_only is True
    assert ns1.title is None
    assert CONVENTIONAL_BRANCH_RE.match("chore/agents-test")

    ns2 = parser.parse_args(["consolidate-host", "fix/sample"])
    assert ns2.command == "consolidate-host"
    assert ns2.branch == "fix/sample"


def test_derive_branch_merge_title_fallback(tmp_path: Path) -> None:
    repo = _init_temp_repo(tmp_path)
    _git(["checkout", "-b", "fix/nonconv"], cwd=repo)
    (repo / "a.txt").write_text("x\n", encoding="utf-8")
    _git(["add", "a.txt"], cwd=repo)
    _git(["commit", "-m", "plain commit message"], cwd=repo)
    _git(["checkout", "main"], cwd=repo)

    derived = derive_branch_merge_title("fix/nonconv", repo)
    assert derived == "fix(companion): plain commit message"


def test_all_four_consolidated_agent_prompts_enforce_conventional_branch_and_governed_submit() -> None:
    """Verify all 7 consolidated agent prompts + shared contract enforce chore/ branches via run_sidecar.py, --stage-only, and zero raw merge."""
    import re
    import shlex
    from tools.validate_sidecar_separation import EXPECTED_AGENTS_SIDECARS, REPO_ROOT

    parser = build_parser()
    prompts_dir = REPO_ROOT / "automations" / "prompts"
    shared_text = (prompts_dir / "_shared_governance_contract.md").read_text(encoding="utf-8")
    run_sidecar_text = (REPO_ROOT / "tools" / "run_sidecar.py").read_text(encoding="utf-8")
    branch_re = re.compile(r"(chore/[a-z0-9<>_-]+-<YYYYMMDDTHHMMSSZ>-<6hex>)")
    pr_gov_re = re.compile(r'pr_governance\.py"?\s+([^\n`]+)')

    m_branch = branch_re.search(shared_text)
    assert m_branch is not None
    concrete_branch = (
        m_branch.group(1)
        .replace("<agent-slug>", "architecture-cost")
        .replace("<YYYYMMDDTHHMMSSZ>", "20261102T060000Z")
        .replace("<6hex>", "abc123")
    )
    assert CONVENTIONAL_BRANCH_RE.match(concrete_branch)
    assert "--stage-only" in shared_text
    assert "tools/run_sidecar.py" in shared_text
    assert "--timeout=60" in shared_text
    assert "--timeout=60" in run_sidecar_text
    assert '"-p"' in run_sidecar_text and '"no:cacheprovider"' in run_sidecar_text
    assert "--stage-only" in run_sidecar_text

    for sidecar_id, spec in EXPECTED_AGENTS_SIDECARS.items():
        prompt_path = prompts_dir / spec["prompt_file"]
        text = prompt_path.read_text(encoding="utf-8")

        assert 'BRANCH_NAME="automation/' not in text, f"{sidecar_id} still uses forbidden automation/ prefix"
        assert "merge --no-ff" not in text, f"{sidecar_id} still invokes raw git merge --no-ff"
        assert f"--agent {sidecar_id}" in text, f"{sidecar_id} missing run_sidecar.py --agent flag"
        assert "--stage-only" in text, f"{sidecar_id} missing --stage-only governance contract"

        matches = pr_gov_re.findall(text)
        assert len(matches) >= 1, f"{sidecar_id} must declare pr_governance.py submit command"
        for raw_tail in matches:
            cleaned = raw_tail.strip().rstrip(".,;").replace("<branch>", concrete_branch)
            tokens = shlex.split(cleaned)
            ns = parser.parse_args(tokens)
            assert ns.command == "submit"
            assert ns.stage_only is True


def test_sidecar_validator_rejects_automation_branch_and_raw_merge(tmp_path: Path) -> None:
    """Negative control: validate_sidecar_separation fails closed on automation/ branch prefix or raw merge --no-ff."""
    from tools.validate_sidecar_separation import (
        DEFAULT_SIDECARS_ROOT,
        REPO_ROOT,
        validate_sidecar_separation,
    )

    fake_repo = tmp_path / "repo"
    prompts_dir = fake_repo / "automations" / "prompts"
    prompts_dir.mkdir(parents=True)
    for md_file in (REPO_ROOT / "automations" / "prompts").glob("*.md"):
        content = md_file.read_text(encoding="utf-8")
        if md_file.name == "agents_evals_flywheel_assurance_agent.md":
            content += '\nexport BRANCH_NAME="automation/bad"\ngit merge --no-ff bad\n'
        (prompts_dir / md_file.name).write_text(content, encoding="utf-8")

    result = validate_sidecar_separation(repo_root=fake_repo, sidecars_root=DEFAULT_SIDECARS_ROOT)
    assert result["status"] == "FAIL"
    joined = "\n".join(result["violations"])
    assert "non-conventional branch prefix" in joined
    assert "raw unreviewed 'merge --no-ff'" in joined

