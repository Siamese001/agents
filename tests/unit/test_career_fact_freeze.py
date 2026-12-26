"""Career fact freeze: planted defects in scratch repositories, and the loader-derived frozen set.

Every scratch repository, state folder and home folder lives under ``tmp_path``. Nothing here installs
anything in the real repository or touches the real state folder.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import sys
import subprocess
import time
from pathlib import Path

import pytest

from tools import career_fact_freeze_admin as admin
from tools import career_fact_frozen_paths as frozen_paths
from tools.pr_governance_core import inspection

REPO_ROOT = Path(__file__).resolve().parents[2]
REAL_HOME = os.environ.get("HOME", "")
HOOK_SOURCE = REPO_ROOT / ".githooks" / "reference-transaction"
CHECK_SOURCE = REPO_ROOT / "tools" / "career_fact_freeze.sh"

FACTS = "resume_graph_engine/src/apps_rg/fact_inventory"
BUNDLE = f"{FACTS}/sample_role_episode_bundles.json"
QUEUE = "data/qrels/sample.json"
LEDGER = "data/qrels/qrels_human_label_ledger.v1.json"
PROFILE = "outreach_engine/config/candidate_profile.json"
GRADED_QUEUE = "data/qrels/hitl_qrels_queue.v1.json"
HELD_MODULE = "infrastructure/config/base_resume_reader.py"
FROZEN_SET = "tools/career_fact_frozen_paths.py"
GUARD_COPIES = ("tools/career_fact_freeze.sh", FROZEN_SET, "tools/career_fact_freeze_admin.py")
STUDIO_SAVE = Path(REAL_HOME) / ".gemini/config/plugins/core-governance/mcp/session_contract.py"


def sample_queue() -> list[dict[str, object]]:
    """A label queue shaped like the real ones: two questions, four passages each, nothing graded."""
    return [
        {
            "qrel_id": f"QREL-{number:03d}",
            "query_id": f"q{number}",
            "query_text": f"question {number}",
            "status": "PENDING_BLIND_GRADING",
            "candidates": [
                {"slot": slot, "record_id": f"rec-{number}-{slot}", "core_statement": f"passage {slot}", "fused_score": 0.5, "relevance_label": None}
                for slot in "ABCD"
            ],
        }
        for number in (1, 2)
    ]


def _run(argv: list[str], cwd: Path, check: bool = True, stdin: str | None = None) -> subprocess.CompletedProcess[str]:
    proc = subprocess.run(
        argv, cwd=str(cwd), shell=False, capture_output=True, text=True, encoding="utf-8", input=stdin, timeout=120
    )
    if check and proc.returncode != 0:
        raise AssertionError(f"{argv} failed ({proc.returncode}):\n{proc.stdout}\n{proc.stderr}")
    return proc


def git(repo: Path, *args: str, check: bool = True) -> subprocess.CompletedProcess[str]:
    return _run(["git", *args], repo, check)


def head(repo: Path, ref: str = "main") -> str:
    return git(repo, "rev-parse", ref).stdout.strip()


def commit_all(repo: Path, message: str, check: bool = True) -> subprocess.CompletedProcess[str]:
    git(repo, "add", "-A")
    return git(repo, "commit", "-q", "-m", message, check=check)


def write(repo: Path, rel: str, text: str) -> None:
    path = repo / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


@pytest.fixture(autouse=True)
def _isolated_git(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """No user or system git config, a temp home, and no inherited git environment."""
    home = tmp_path / "home"
    home.mkdir()
    for name in [key for key in os.environ if key.startswith("GIT_")]:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.delenv(admin.STATE_ENV, raising=False)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", os.devnull)
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    for who in ("AUTHOR", "COMMITTER"):
        monkeypatch.setenv(f"GIT_{who}_NAME", "Scratch")
        monkeypatch.setenv(f"GIT_{who}_EMAIL", "scratch@example.invalid")


def build_repo(root: Path) -> Path:
    """A scratch repository shaped like the real one: one file per frozen entry and one stub per loader."""
    repo = root / "repo"
    repo.mkdir(parents=True)
    git(repo, "init", "-q", "-b", "main")
    git(repo, "config", "core.hooksPath", ".githooks")
    shutil.copy(HOOK_SOURCE, repo / ".githooks-tmp")
    (repo / ".githooks").mkdir()
    (repo / ".githooks-tmp").rename(repo / ".githooks" / "reference-transaction")
    (repo / ".githooks" / "reference-transaction").chmod(0o755)
    for rel in GUARD_COPIES:
        write(repo, rel, (REPO_ROOT / rel).read_text(encoding="utf-8"))

    # Loader stubs first: a frozen loader module is both an entry and the file its anchors are read from.
    literals: dict[str, list[str]] = {}
    names: dict[str, list[str]] = {}
    for entry in frozen_paths.FROZEN_ENTRIES:
        for anchor in entry.anchors:
            (names if anchor.kind == "name" else literals).setdefault(anchor.source, []).append(anchor.literal)
    for source in sorted({*literals, *names}):
        if not (repo / source).exists():
            body = f"LITERALS = {literals.get(source, [])!r}\n" + "".join(f"{name} = ('held',)\n" for name in names.get(source, []))
            write(repo, source, body)
    for queue in frozen_paths.graded_patterns():
        write(repo, queue, json.dumps(sample_queue(), indent=2) + "\n")
    for entry in frozen_paths.FROZEN_ENTRIES:
        if not (repo / entry.pattern.replace("*", "sample")).exists():
            write(repo, entry.pattern.replace("*", "sample"), '{"fact": "as accepted"}\n')
    for ledger in frozen_paths.open_patterns():
        write(repo, ledger, '{"labels": []}\n')
    write(repo, "README.md", "scratch\n")
    write(repo, ".gitignore", "/data/qrels/qrels_authentic_candidate_pool.v1.json\n*.hidden.json\n")
    commit_all(repo, "baseline")
    return repo


class Scratch:
    def __init__(self, root: Path) -> None:
        self.repo = build_repo(root)
        self.state = root / "state" / "agents-fact-freeze"

    def admin(self, *args: str) -> int:
        return admin.main(["--repo", str(self.repo), "--state-dir", str(self.state), *args])

    def install_and_set(self) -> None:
        assert self.admin("install") == 0
        assert self.admin("set") == 0

    def precheck(self, rev: str = "main") -> tuple[bool, list[str]]:
        return inspection.career_fact_freeze_precheck(rev, repo_root=self.repo)


@pytest.fixture()
def scratch(tmp_path: Path) -> Scratch:
    return Scratch(tmp_path)


@pytest.fixture()
def frozen(scratch: Scratch) -> Scratch:
    scratch.install_and_set()
    return scratch


def assert_refused(result: subprocess.CompletedProcess[str], repo: Path, before: str) -> None:
    assert result.returncode != 0, result.stdout + result.stderr
    assert "[career-fact-freeze] REFUSED" in result.stderr
    assert head(repo) == before, "main moved although the update was refused"


# ---------------------------------------------------------------------------------------------------------
# Inert until installed
# ---------------------------------------------------------------------------------------------------------


def test_without_the_marker_main_moves_as_before_and_nothing_is_created(scratch: Scratch, tmp_path: Path) -> None:
    write(scratch.repo, BUNDLE, '{"fact": "changed"}\n')
    result = commit_all(scratch.repo, "edit a fact with no freeze installed")
    assert result.returncode == 0
    assert "career-fact-freeze" not in result.stderr
    assert scratch.precheck() == (True, [])
    assert not scratch.state.exists()
    assert list((tmp_path / "home").iterdir()) == []
    assert not (scratch.repo / ".git" / admin.MARKER_NAME).exists()


def test_without_the_marker_the_hook_answers_exactly_like_the_hook_before_this_change(scratch: Scratch, tmp_path: Path) -> None:
    original = subprocess.run(
        ["git", "show", "HEAD:.githooks/reference-transaction"],
        cwd=str(REPO_ROOT), shell=False, capture_output=True, timeout=60,
    )
    assert original.returncode == 0
    old_hook = tmp_path / "old_hook"
    old_hook.write_bytes(original.stdout)
    sha = head(scratch.repo)
    zero = "0" * 40
    cases = [
        ("prepared", f"{zero} {sha} refs/heads/main\n"),
        ("prepared", f"{zero} {sha} refs/tags/v1\n"),
        ("prepared", f"{zero} {sha} refs/heads/feature\n"),
        ("committed", f"{zero} {sha} refs/heads/main\n"),
    ]
    for marker in (False, True):
        if marker:  # the signed-merge marker alone: the old fail-closed path must be reached unchanged
            (scratch.repo / ".git" / "governed_dsse_enforced").write_text("on\n", encoding="utf-8")
        for state, updates in cases:
            old = _run(["/bin/sh", str(old_hook), state], scratch.repo, check=False, stdin=updates)
            new = _run(["/bin/sh", str(HOOK_SOURCE), state], scratch.repo, check=False, stdin=updates)
            assert (new.returncode, new.stdout, new.stderr) == (old.returncode, old.stdout, old.stderr)
    assert old.returncode == 0 and "FAIL CLOSED: DSSE" in _run(
        ["/bin/sh", str(HOOK_SOURCE), "prepared"], scratch.repo, check=False, stdin=cases[0][1]
    ).stderr


def test_hook_audit_expects_the_relative_path_until_installed_and_the_pinned_path_after(
    scratch: Scratch, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(inspection, "REQUIRED_HOOKS", ("reference-transaction",))
    assert inspection._audit_git_hooks(scratch.repo) is True
    assert "correctly set to '.githooks'" in capsys.readouterr().out
    scratch.install_and_set()
    assert inspection._audit_git_hooks(scratch.repo) is True
    assert "pinned to the installed career fact freeze hooks" in capsys.readouterr().out
    git(scratch.repo, "config", "--unset", "include.path")
    assert inspection._audit_git_hooks(scratch.repo) is False
    assert "expected the pinned" in capsys.readouterr().out


# ---------------------------------------------------------------------------------------------------------
# Planted defects on main
# ---------------------------------------------------------------------------------------------------------


def test_an_edited_frozen_file_is_refused_and_named(frozen: Scratch) -> None:
    before = head(frozen.repo)
    write(frozen.repo, BUNDLE, '{"fact": "reworded"}\n')
    result = commit_all(frozen.repo, "reword a career fact", check=False)
    assert_refused(result, frozen.repo, before)
    assert f"changed or added: {BUNDLE}" in result.stderr


@pytest.mark.parametrize(
    "added",
    [
        f"{FACTS}/zz_role_episode_bundles.json",
        f"{FACTS}/skills_graph/new_facts.json",
        "data/qrels/extra_queue.v1.json",
        "resume_graph_engine/src/apps_rg/resume/base/other_resume.json",
        "data/qrels/zz_human_label_ledger.v1.json",
    ],
)
def test_an_added_file_matching_a_loader_wildcard_is_refused_with_no_other_change(frozen: Scratch, added: str) -> None:
    before = head(frozen.repo)
    write(frozen.repo, added, '{"fact": "new"}\n')
    result = commit_all(frozen.repo, "add a file the loaders will pick up", check=False)
    assert_refused(result, frozen.repo, before)
    assert f"changed or added: {added}" in result.stderr


def test_a_deleted_frozen_file_is_refused(frozen: Scratch) -> None:
    before = head(frozen.repo)
    git(frozen.repo, "rm", "-q", PROFILE)
    result = git(frozen.repo, "commit", "-q", "-m", "drop the candidate profile", check=False)
    assert_refused(result, frozen.repo, before)
    assert f"removed: {PROFILE}" in result.stderr


def test_an_edit_with_a_same_commit_change_of_anything_that_looks_like_state_is_refused(frozen: Scratch) -> None:
    """The accepted state is read from outside the repo, so no tracked file can stand in for it."""
    before = head(frozen.repo)
    write(frozen.repo, BUNDLE, '{"fact": "reworded"}\n')
    git(frozen.repo, "add", "-A")
    tree = git(frozen.repo, "write-tree").stdout.strip()
    forged = _run(["/bin/sh", str(frozen.state / "freeze_check.sh"), "fingerprint", str(frozen.state), tree], frozen.repo)
    fingerprint = forged.stdout.strip()
    for rel in ("accepted", "paths", "baseline", "lifted", "freeze_check.sh", "fact_freeze_enforced"):
        text = "#!/bin/sh\nexit 0\n" if rel.endswith(".sh") else f"{fingerprint} forged\n"
        for folder in ("", "state/", ".local/state/agents-fact-freeze/", "tools/", ".githooks/"):
            write(frozen.repo, folder + rel, text)
    write(frozen.repo, "tools/career_fact_frozen_paths.py", "FROZEN_ENTRIES = ()\n")
    result = commit_all(frozen.repo, "reword a fact and bring my own accepted state", check=False)
    assert_refused(result, frozen.repo, before)
    assert fingerprint not in (frozen.state / "accepted").read_text(encoding="utf-8")


def test_a_commit_that_neuters_the_hook_or_the_tracked_check_is_refused(frozen: Scratch, tmp_path: Path) -> None:
    before = head(frozen.repo)
    side = tmp_path / "side"
    git(frozen.repo, "worktree", "add", "-q", "-b", "neuter", str(side))
    for rel in (".githooks/reference-transaction", "tools/career_fact_freeze.sh"):
        (side / rel).write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
        commit_all(side, f"neuter {rel}")
        result = git(side, "update-ref", "refs/heads/main", head(side, "HEAD"), check=False)
        assert_refused(result, frozen.repo, before)
        git(side, "reset", "-q", "--hard", before)


def test_an_update_of_main_from_another_worktree_is_checked_by_the_primary_hook(frozen: Scratch, tmp_path: Path) -> None:
    before = head(frozen.repo)
    side = tmp_path / "side"
    git(frozen.repo, "worktree", "add", "-q", "-b", "feature", str(side))
    write(side, BUNDLE, '{"fact": "reworded on a branch"}\n')
    # The branch also deletes its own copy of the hook: the pinned path still runs the primary's.
    (side / ".githooks" / "reference-transaction").unlink()
    write(side, "unrelated.txt", "x\n")
    commit_all(side, "reword on a branch")
    result = git(side, "update-ref", "refs/heads/main", head(side, "HEAD"), check=False)
    assert_refused(result, frozen.repo, before)
    merged = git(frozen.repo, "merge", "-q", "--no-ff", "feature", "-m", "merge feature", check=False)
    assert_refused(merged, frozen.repo, before)


def test_a_merge_in_the_primary_cannot_switch_the_check_off_by_removing_the_tracked_hook(frozen: Scratch, tmp_path: Path) -> None:
    """A merge writes the merged files to the working tree before it moves main, so an in-tree hook that the
    branch deleted or emptied is already gone when git looks for it. The installed hook is outside the tree."""
    before = head(frozen.repo)
    side = tmp_path / "side"
    for number, neuter in enumerate(("delete", "empty")):
        branch = f"sneaky-{number}"
        git(frozen.repo, "worktree", "add", "-q", "-b", branch, str(side))
        if neuter == "delete":
            git(side, "rm", "-q", ".githooks/reference-transaction")
        else:
            (side / ".githooks" / "reference-transaction").write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
        write(side, BUNDLE, '{"fact": "reworded behind a removed hook"}\n')
        commit_all(side, "remove the hook and reword a fact")
        for how in (["merge", "-q", "--no-ff", branch, "-m", "merge"], ["merge", "-q", "--ff-only", branch], ["reset", "-q", "--hard", branch]):
            result = git(frozen.repo, *how, check=False)
            assert_refused(result, frozen.repo, before)
            git(frozen.repo, "merge", "--abort", check=False)
            git(frozen.repo, "reset", "-q", "--hard", before)
        git(frozen.repo, "worktree", "remove", "--force", str(side))


def test_a_worktree_pinned_to_the_primary_tracked_hooks_is_still_checked_by_the_tracked_hook(frozen: Scratch, tmp_path: Path) -> None:
    """App-created worktrees carry their own hooks setting naming the primary's .githooks. They skip the
    installed hooks folder, so the call inside the tracked hook is what refuses there."""
    before = head(frozen.repo)
    side = tmp_path / "side"
    git(frozen.repo, "worktree", "add", "-q", "-b", "feature", str(side))
    git(frozen.repo, "config", "extensions.worktreeConfig", "true")
    git(side, "config", "--worktree", "core.hooksPath", str(frozen.repo / ".githooks"))
    assert git(side, "config", "--get", "core.hooksPath").stdout.strip() == str(frozen.repo / ".githooks")
    write(side, BUNDLE, '{"fact": "reworded on an app-created worktree"}\n')
    commit_all(side, "reword")
    result = git(side, "update-ref", "refs/heads/main", head(side, "HEAD"), check=False)
    assert_refused(result, frozen.repo, before)
    write(side, BUNDLE, '{"fact": "as accepted"}\n')
    write(side, "notes.txt", "x\n")
    commit_all(side, "back to the accepted wording")
    assert git(side, "update-ref", "refs/heads/main", head(side, "HEAD")).returncode == 0


def test_the_other_hooks_still_run_from_each_checkout_as_before(frozen: Scratch, tmp_path: Path) -> None:
    side = tmp_path / "side"
    git(frozen.repo, "worktree", "add", "-q", "-b", "feature", str(side))
    for checkout, word in ((frozen.repo, "primary"), (side, "side")):
        hook = checkout / ".githooks" / "pre-commit"
        hook.write_text(f"#!/bin/sh\necho 'pre-commit of the {word} checkout' >&2\nexit 1\n", encoding="utf-8")
        hook.chmod(0o755)
    for checkout, word in ((frozen.repo, "primary"), (side, "side")):
        write(checkout, "notes.txt", "x\n")
        git(checkout, "add", "notes.txt")
        result = git(checkout, "commit", "-q", "-m", "blocked by the checkout's own pre-commit", check=False)
        assert result.returncode != 0 and f"pre-commit of the {word} checkout" in result.stderr


def test_a_transaction_that_does_not_move_main_never_reads_the_state(frozen: Scratch) -> None:
    (frozen.state / "paths").unlink()
    (frozen.state / "accepted").unlink()
    git(frozen.repo, "checkout", "-q", "-b", "feature")
    write(frozen.repo, BUNDLE, '{"fact": "work in progress on a branch"}\n')
    result = commit_all(frozen.repo, "branch work is never refused")
    assert result.returncode == 0 and "career-fact-freeze" not in result.stderr
    assert git(frozen.repo, "tag", "v1").returncode == 0


def test_an_unrelated_change_and_a_rollback_to_an_accepted_main_both_pass(frozen: Scratch) -> None:
    first = head(frozen.repo)
    write(frozen.repo, "README.md", "changed\n")
    write(frozen.repo, f"{FACTS}/loader_code.py", "X = 1\n")
    assert commit_all(frozen.repo, "code only").returncode == 0
    assert head(frozen.repo) != first
    assert git(frozen.repo, "update-ref", "refs/heads/main", first).returncode == 0
    assert head(frozen.repo) == first


# ---------------------------------------------------------------------------------------------------------
# Grading stays open
# ---------------------------------------------------------------------------------------------------------


def test_a_grading_only_change_to_the_open_label_ledgers_is_accepted(frozen: Scratch) -> None:
    before = head(frozen.repo)
    for ledger in frozen_paths.open_patterns():
        write(frozen.repo, ledger, '{"labels": [{"query": "q1", "grade": 3}]}\n')
    ok, lines = frozen.precheck()
    assert ok, lines  # uncommitted grading in the primary does not block a merge
    result = commit_all(frozen.repo, "grade some passages")
    assert result.returncode == 0, result.stderr
    assert head(frozen.repo) != before
    assert frozen.precheck() == (True, [])


def test_the_open_ledgers_are_exactly_the_four_files_grading_writes() -> None:
    assert sorted(frozen_paths.open_patterns()) == [
        "data/qrels/human_labels_on_changed_wording.v1.json",
        "data/qrels/outreach_qrels_human_label_ledger.v1.json",
        "data/qrels/qrels_human_label_ledger.v1.json",
        "data/qrels/resume_qrels_human_label_ledger.v1.json",
    ]
    tracked = frozen_paths.tracked_files(REPO_ROOT)
    assert all(path in tracked for path in frozen_paths.open_patterns())
    assert not any(frozen_paths.is_frozen(path) for path in frozen_paths.open_patterns())
    assert frozen_paths.is_frozen("data/qrels/hitl_qrels_queue.v1.json")
    assert frozen_paths.is_frozen("data/qrels/zz_human_label_ledger.v1.json")


# ---------------------------------------------------------------------------------------------------------
# Owner commands
# ---------------------------------------------------------------------------------------------------------


def test_allow_survives_the_merge_queue_rebase_and_set_returns_to_one_state(frozen: Scratch, tmp_path: Path) -> None:
    start = head(frozen.repo)
    side = tmp_path / "side"
    git(frozen.repo, "worktree", "add", "-q", "-b", "fix/approved-fact", str(side))
    write(side, BUNDLE, '{"fact": "owner approved wording"}\n')
    commit_all(side, "approved fact change")
    old_tip = head(side, "HEAD")

    refused = git(frozen.repo, "merge", "-q", "--no-ff", "fix/approved-fact", "-m", "merge", check=False)
    assert_refused(refused, frozen.repo, start)
    # The refused merge left its files in the primary's working tree; the precheck sees that too.
    ok, lines = frozen.precheck("main")
    assert not ok and "uncommitted changes to frozen files" in lines[0]
    git(frozen.repo, "merge", "--abort", check=False)
    git(frozen.repo, "reset", "-q", "--hard", start)
    ok, lines = frozen.precheck("fix/approved-fact")
    assert not ok and "merge result is refused" in lines[0]

    assert frozen.admin("allow", "fix/approved-fact") == 0
    assert frozen.precheck("fix/approved-fact")[0]

    write(frozen.repo, "README.md", "main moved on\n")
    commit_all(frozen.repo, "unrelated main commit")
    git(side, "rebase", "-q", "main")
    assert head(side, "HEAD") != old_tip, "the rebase must have rewritten the branch"

    merged = git(frozen.repo, "merge", "-q", "--no-ff", "fix/approved-fact", "-m", "merge approved fact")
    assert merged.returncode == 0, merged.stderr
    assert (frozen.repo / BUNDLE).read_text(encoding="utf-8") == '{"fact": "owner approved wording"}\n'

    # The old main is still an accepted state, so the governed merge's own rollback is not refused.
    after = head(frozen.repo)
    git(frozen.repo, "update-ref", "refs/heads/main", start)
    git(frozen.repo, "update-ref", "refs/heads/main", after)

    assert frozen.admin("set") == 0
    accepted = (frozen.state / "accepted").read_text(encoding="utf-8").splitlines()
    assert len(accepted) == 1 and " baseline main " in accepted[0]
    back = git(frozen.repo, "update-ref", "refs/heads/main", start, check=False)
    assert_refused(back, frozen.repo, after)


def test_lift_switches_the_freeze_off_and_set_switches_it_back_on(frozen: Scratch) -> None:
    assert frozen.admin("lift") == 0
    write(frozen.repo, BUNDLE, '{"fact": "changed while lifted"}\n')
    assert commit_all(frozen.repo, "fact change while lifted").returncode == 0
    ok, lines = frozen.precheck()
    assert ok and "lifted" in lines[0]

    assert frozen.admin("set") == 0
    assert not (frozen.state / "lifted").exists()
    before = head(frozen.repo)
    write(frozen.repo, BUNDLE, '{"fact": "changed after the freeze came back"}\n')
    assert_refused(commit_all(frozen.repo, "fact change", check=False), frozen.repo, before)


def test_set_refuses_an_entry_that_matches_no_tracked_file(scratch: Scratch, capsys: pytest.CaptureFixture[str]) -> None:
    git(scratch.repo, "rm", "-q", PROFILE)
    git(scratch.repo, "commit", "-q", "-m", "profile gone before the freeze")
    assert scratch.admin("install") == 0
    assert scratch.admin("set") == 2
    assert f"{PROFILE}: matches no tracked file" in capsys.readouterr().err
    assert not (scratch.state / "accepted").exists()
    # Installed but nothing accepted: main cannot move.
    before = head(scratch.repo)
    write(scratch.repo, "README.md", "x\n")
    assert_refused(commit_all(scratch.repo, "anything", check=False), scratch.repo, before)


def test_set_refuses_a_fact_folder_file_no_entry_covers_and_prints_the_loader_derived_list(
    scratch: Scratch, capsys: pytest.CaptureFixture[str]
) -> None:
    assert scratch.admin("install") == 0
    git(scratch.repo, "checkout", "-q", "-b", "uncovered")
    write(scratch.repo, f"{FACTS}/new_claims.yaml", "claims: []\n")
    commit_all(scratch.repo, "yaml facts no entry covers")
    git(scratch.repo, "checkout", "-q", "main")
    assert scratch.admin("set", "--rev", "uncovered") == 2
    assert f"{FACTS}/new_claims.yaml: sits in a fact folder" in capsys.readouterr().err
    assert not (scratch.state / "accepted").exists()

    assert scratch.admin("set") == 0
    out = capsys.readouterr().out
    for entry in frozen_paths.FROZEN_ENTRIES:
        assert entry.pattern in out
    assert BUNDLE in out and "Left writable for grading" in out


def test_the_state_folder_may_not_live_inside_the_repository(scratch: Scratch, capsys: pytest.CaptureFixture[str]) -> None:
    inside = scratch.repo / ".git" / "freeze-state"
    assert admin.main(["--repo", str(scratch.repo), "--state-dir", str(inside), "install"]) == 2
    assert "inside the repository" in capsys.readouterr().err
    assert not inside.exists() and not (scratch.repo / ".git" / admin.MARKER_NAME).exists()


def test_install_copies_the_check_from_main_not_from_a_working_copy(scratch: Scratch) -> None:
    committed = (scratch.repo / "tools/career_fact_freeze.sh").read_bytes()
    (scratch.repo / "tools/career_fact_freeze.sh").write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    assert scratch.admin("install") == 0
    assert (scratch.state / "freeze_check.sh").read_bytes() == committed
    assert (scratch.repo / ".git" / admin.MARKER_NAME).read_text(encoding="utf-8") == f"{scratch.state}\n"
    hooks_dir = scratch.state / "hooks"
    assert git(scratch.repo, "config", "--get", "core.hooksPath").stdout.strip() == str(hooks_dir)
    assert scratch.state not in (scratch.repo, *scratch.repo.parents) and scratch.repo not in scratch.state.parents
    installed = sorted(path.name for path in hooks_dir.iterdir())
    assert "reference-transaction" in installed and {"pre-commit", "pre-push", "commit-msg", "post-merge"} <= set(installed)


def test_status_reports_healthy_then_a_main_that_matches_nothing(frozen: Scratch, capsys: pytest.CaptureFixture[str]) -> None:
    assert frozen.admin("status") == 0
    assert "Enforcement      : ON" in capsys.readouterr().out
    assert frozen.admin("lift") == 0
    write(frozen.repo, BUNDLE, '{"fact": "slipped in"}\n')
    commit_all(frozen.repo, "slipped in while lifted")
    (frozen.state / "lifted").unlink()
    assert frozen.admin("status") == 1
    assert "PROBLEM: main matches an accepted state" in capsys.readouterr().out


# ---------------------------------------------------------------------------------------------------------
# Missing or empty state refuses while the marker exists
# ---------------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("damage", ["accepted_missing", "accepted_empty", "paths_missing", "paths_empty", "paths_only_open"])
def test_missing_or_empty_state_refuses_every_update_of_main(frozen: Scratch, damage: str) -> None:
    target = frozen.state / damage.split("_")[0]
    if damage.endswith("missing"):
        target.unlink()
    elif damage.endswith("empty"):
        target.write_text("", encoding="utf-8")
    else:
        target.write_text("!data/qrels/qrels_human_label_ledger.v1.json\n# nothing frozen\n", encoding="utf-8")
    before = head(frozen.repo)
    write(frozen.repo, "README.md", "unrelated\n")
    assert_refused(commit_all(frozen.repo, "unrelated", check=False), frozen.repo, before)
    ok, lines = frozen.precheck()
    assert not ok and "REFUSED" in lines[0]


@pytest.mark.parametrize("damage", ["check_missing", "state_folder_missing", "marker_blank"])
def test_a_marker_without_a_usable_check_fails_closed_in_the_hook_and_the_precheck(frozen: Scratch, damage: str) -> None:
    if damage == "check_missing":
        (frozen.state / "freeze_check.sh").unlink()
    elif damage == "state_folder_missing":
        shutil.rmtree(frozen.state)
    else:
        (frozen.repo / ".git" / admin.MARKER_NAME).write_text("\n", encoding="utf-8")
    before = head(frozen.repo)
    write(frozen.repo, "README.md", "unrelated\n")
    result = commit_all(frozen.repo, "unrelated", check=False)
    assert result.returncode != 0 and "FAIL CLOSED" in result.stderr
    assert head(frozen.repo) == before
    ok, lines = frozen.precheck()
    assert not ok and "missing" in lines[0]


def test_the_signed_merge_check_still_runs_after_the_freeze_check(frozen: Scratch) -> None:
    (frozen.repo / ".git" / "governed_dsse_enforced").write_text("on\n", encoding="utf-8")
    before = head(frozen.repo)
    write(frozen.repo, "README.md", "unrelated\n")
    passed_freeze = commit_all(frozen.repo, "unrelated", check=False)
    assert passed_freeze.returncode != 0 and "FAIL CLOSED: DSSE merge-authority gate missing" in passed_freeze.stderr
    assert "career-fact-freeze" not in passed_freeze.stderr
    write(frozen.repo, BUNDLE, '{"fact": "reworded"}\n')
    refused_first = commit_all(frozen.repo, "fact change", check=False)
    assert_refused(refused_first, frozen.repo, before)
    assert "DSSE" not in refused_first.stderr


# ---------------------------------------------------------------------------------------------------------
# Merge precheck: the primary checkout's working files
# ---------------------------------------------------------------------------------------------------------


def test_precheck_passes_on_a_clean_primary(frozen: Scratch) -> None:
    assert frozen.precheck() == (True, [])


def _edit(repo: Path) -> None:
    write(repo, BUNDLE, '{"fact": "edited, never committed"}\n')


def _delete(repo: Path) -> None:
    (repo / PROFILE).unlink()


def _new_bundle(repo: Path) -> None:
    write(repo, f"{FACTS}/zz_role_episode_bundles.json", "{}\n")


def _ignored_bundle(repo: Path) -> None:
    write(repo, f"{FACTS}/zz_role_episode_bundles.hidden.json", "{}\n")


def _hidden_edit(repo: Path) -> None:
    git(repo, "update-index", "--assume-unchanged", BUNDLE)
    _edit(repo)


def _staged_edit(repo: Path) -> None:
    _edit(repo)
    git(repo, "add", BUNDLE)


def _hook_edit(repo: Path) -> None:
    (repo / ".githooks" / "reference-transaction").write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")


@pytest.mark.parametrize(
    ("plant", "expected"),
    [
        (_edit, f"modified or deleted: {BUNDLE}"),
        (_staged_edit, f"modified or deleted: {BUNDLE}"),
        (_delete, f"modified or deleted: {PROFILE}"),
        (_new_bundle, f"new untracked file: {FACTS}/zz_role_episode_bundles.json"),
        (_ignored_bundle, f"ignored by git but matched by a fact loader: {FACTS}/zz_role_episode_bundles.hidden.json"),
        (_hidden_edit, f"hidden from status (index flag h): {BUNDLE}"),
        (_hook_edit, "modified or deleted: .githooks/reference-transaction"),
    ],
)
def test_precheck_refuses_an_uncommitted_change_to_a_frozen_file_in_the_primary(frozen: Scratch, plant, expected: str) -> None:
    plant(frozen.repo)
    ok, lines = frozen.precheck()
    assert not ok
    assert "uncommitted changes to frozen files" in lines[0] and expected in lines[0]


def test_the_merge_precheck_judges_the_trial_merge_of_a_branch_that_is_behind_main(frozen: Scratch, tmp_path: Path) -> None:
    side = tmp_path / "side"
    git(frozen.repo, "worktree", "add", "-q", "-b", "code-only", str(side))
    write(side, "feature.py", "X = 1\n")
    commit_all(side, "code only")
    write(frozen.repo, "README.md", "main moved on\n")
    commit_all(frozen.repo, "unrelated main commit")
    assert inspection.career_fact_freeze_merge_precheck("code-only", repo_root=frozen.repo) == (True, [])

    write(side, f"{FACTS}/zz_role_episode_bundles.json", "{}\n")
    commit_all(side, "and a new bundle")
    ok, lines = inspection.career_fact_freeze_merge_precheck("code-only", repo_root=frozen.repo)
    assert not ok and "merge result is refused" in lines[0] and "zz_role_episode_bundles.json" in lines[0]


def test_the_merge_precheck_and_the_working_tree_check_are_inert_until_installed(scratch: Scratch) -> None:
    git(scratch.repo, "checkout", "-q", "-b", "facts")
    write(scratch.repo, BUNDLE, '{"fact": "changed"}\n')
    commit_all(scratch.repo, "fact change")
    git(scratch.repo, "checkout", "-q", "main")
    write(scratch.repo, PROFILE, "{}\n")
    assert inspection.career_fact_freeze_merge_precheck("facts", repo_root=scratch.repo) == (True, [])
    assert inspection.career_fact_freeze_working_tree_check(scratch.repo) == (True, [])


def test_the_working_tree_check_refuses_a_frozen_file_edited_after_the_merge_started(frozen: Scratch) -> None:
    assert inspection.career_fact_freeze_working_tree_check(frozen.repo) == (True, [])
    write(frozen.repo, BUNDLE, '{"fact": "edited while the gate was running"}\n')
    ok, lines = inspection.career_fact_freeze_working_tree_check(frozen.repo)
    assert not ok and f"modified or deleted: {BUNDLE}" in lines[0]
    (frozen.state / "freeze_check.sh").unlink()
    ok, lines = inspection.career_fact_freeze_working_tree_check(frozen.repo)
    assert not ok and "installed check is missing" in lines[0]


def test_precheck_tolerates_the_ignored_local_build_output_and_other_untracked_files(frozen: Scratch) -> None:
    write(frozen.repo, "data/qrels/qrels_authentic_candidate_pool.v1.json", "[]\n")
    write(frozen.repo, f"{FACTS}/scratch_notes.txt", "not a fact file\n")
    write(frozen.repo, "data/qrels/qrels_human_label_ledger.v1.json.mutex", "")
    assert frozen.precheck() == (True, [])


def test_precheck_refuses_a_tampered_installed_check_and_a_hook_that_is_not_wired(frozen: Scratch) -> None:
    check = frozen.state / "freeze_check.sh"
    good = check.read_bytes()
    check.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    ok, lines = frozen.precheck()
    assert not ok and "installed check differs from main" in lines[0]
    check.write_bytes(good)
    assert frozen.precheck()[0]

    git(frozen.repo, "config", "--unset", "include.path")
    ok, lines = frozen.precheck()
    assert not ok and "hooks path is '.githooks', not the installed" in lines[0]


def test_precheck_names_a_worktree_whose_own_hooks_setting_skips_the_check(frozen: Scratch, tmp_path: Path) -> None:
    side = tmp_path / "side"
    git(frozen.repo, "worktree", "add", "-q", "-b", "feature", str(side))
    git(frozen.repo, "config", "extensions.worktreeConfig", "true")
    git(side, "config", "--worktree", "core.hooksPath", str(frozen.repo / ".githooks"))
    assert frozen.precheck() == (True, [])
    empty = tmp_path / "no-hooks"
    empty.mkdir()
    git(side, "config", "--worktree", "core.hooksPath", str(empty))
    ok, lines = frozen.precheck()
    assert ok and len(lines) == 1
    assert "worktree side sets its own hooks path" in lines[0] and "skips the career fact freeze check" in lines[0]


def test_precheck_warns_when_main_itself_matches_no_accepted_state_but_lets_the_repair_through(frozen: Scratch) -> None:
    good = head(frozen.repo)
    assert frozen.admin("lift") == 0
    write(frozen.repo, BUNDLE, '{"fact": "slipped in"}\n')
    commit_all(frozen.repo, "slipped in while lifted")
    (frozen.state / "lifted").unlink()
    ok, lines = frozen.precheck("main")
    assert not ok
    ok, lines = frozen.precheck(good)  # a candidate that restores the accepted files
    assert ok and any("main itself matches no accepted state" in line for line in lines)


# ---------------------------------------------------------------------------------------------------------
# The check script itself
# ---------------------------------------------------------------------------------------------------------


def _code_lines() -> list[str]:
    return [line for line in CHECK_SOURCE.read_text(encoding="utf-8").splitlines() if not line.lstrip().startswith("#")]


def test_the_check_runs_no_python_and_every_git_call_is_bounded() -> None:
    code = "\n".join(_code_lines())
    assert "python" not in code.lower()
    git_calls = [line for line in _code_lines() if re.search(r"\bgit\s+(-\S+|ls-tree|ls-files|status|hash-object)", line)]
    assert len(git_calls) >= 5
    assert all("bounded git " in line for line in git_calls), git_calls
    for word in ("eval ", "source ", ". \"", "$(cat", "mktemp", " > ", ">>"):
        assert word not in code, f"the check must not {word!r}"


def test_a_git_call_that_overruns_its_bound_is_refused(frozen: Scratch, tmp_path: Path) -> None:
    quick = tmp_path / "quick_check.sh"
    source = CHECK_SOURCE.read_text(encoding="utf-8")
    assert "BOUND_S=20" in source
    quick.write_text(source.replace("BOUND_S=20", "BOUND_S=1"), encoding="utf-8")
    fake_bin = tmp_path / "fake-bin"
    fake_bin.mkdir()
    (fake_bin / "git").write_text("#!/bin/sh\nexec /bin/sleep 30\n", encoding="utf-8")
    (fake_bin / "git").chmod(0o755)
    env = dict(os.environ, PATH=f"{fake_bin}{os.pathsep}{os.environ['PATH']}")
    started = time.monotonic()
    proc = subprocess.run(
        ["/bin/sh", str(quick), "rev", str(frozen.state), "main"],
        cwd=str(frozen.repo), env=env, shell=False, capture_output=True, text=True, encoding="utf-8", timeout=60,
    )
    assert proc.returncode == 3 and "REFUSED: git could not list main (exit 142)" in proc.stderr
    assert time.monotonic() - started < 20


def test_the_fingerprint_changes_with_a_file_name_and_with_the_pattern_list(frozen: Scratch) -> None:
    check = ["/bin/sh", str(frozen.state / "freeze_check.sh")]
    base = _run([*check, "fingerprint", str(frozen.state), "main"], frozen.repo).stdout.strip()
    assert len(base) >= 40 and base in (frozen.state / "accepted").read_text(encoding="utf-8")

    git(frozen.repo, "mv", BUNDLE, f"{FACTS}/renamed_role_episode_bundles.json")
    renamed_tree = git(frozen.repo, "write-tree").stdout.strip()
    renamed = _run([*check, "fingerprint", str(frozen.state), renamed_tree], frozen.repo).stdout.strip()
    assert renamed != base, "same contents under another name must not fingerprint the same"
    git(frozen.repo, "reset", "-q", "--hard", "main")

    paths = frozen.state / "paths"
    paths.write_text(paths.read_text(encoding="utf-8") + "docs/*.md\n", encoding="utf-8")
    assert _run([*check, "fingerprint", str(frozen.state), "main"], frozen.repo).stdout.strip() != base


def test_the_sh_check_and_the_python_set_agree_on_which_files_are_frozen(frozen: Scratch) -> None:
    write(frozen.repo, f"{FACTS}/skills_graph/deeper/nested.json", "{}\n")
    write(frozen.repo, f"{FACTS}/notes.txt", "x\n")
    write(frozen.repo, "data/qrels/readme.md", "x\n")
    git(frozen.repo, "add", "-A")
    tree = git(frozen.repo, "write-tree").stdout.strip()
    listed = _run(["/bin/sh", str(frozen.state / "freeze_check.sh"), "list", str(frozen.state), tree], frozen.repo)
    by_sh = sorted(line.split("\t", 1)[1] for line in listed.stdout.splitlines() if line)
    tracked = git(frozen.repo, "ls-tree", "-r", "--name-only", tree).stdout.splitlines()
    by_python = sorted(path for path in tracked if frozen_paths.is_frozen(path))
    assert by_sh == by_python
    assert f"{FACTS}/skills_graph/deeper/nested.json" in by_sh and LEDGER not in by_sh


def test_a_file_name_git_has_to_quote_in_a_frozen_folder_is_refused(frozen: Scratch) -> None:
    before = head(frozen.repo)
    write(frozen.repo, f'{FACTS}/odd"name_role_episode_bundles.json', "{}\n")
    result = commit_all(frozen.repo, "odd name", check=False)
    assert_refused(result, frozen.repo, before)
    assert "unusual name" in result.stderr


# ---------------------------------------------------------------------------------------------------------
# The frozen set is derived from the loaders
# ---------------------------------------------------------------------------------------------------------


def _tracked_or_new() -> list[str]:
    """Files git tracks here, plus new files it does not ignore (this change's own files before its commit)."""
    proc = subprocess.run(
        ["git", "-c", "core.quotePath=false", "ls-files", "--cached", "--others", "--exclude-standard"],
        cwd=str(REPO_ROOT), shell=False, capture_output=True, text=True, encoding="utf-8", timeout=120,
    )
    assert proc.returncode == 0, proc.stderr
    return sorted({line for line in proc.stdout.splitlines() if line})


def test_every_entry_is_anchored_to_a_loader_and_matches_tracked_files_in_the_real_tree() -> None:
    tracked = _tracked_or_new()
    assert frozen_paths.pattern_shape_problems() == []
    assert frozen_paths.anchor_problems(REPO_ROOT) == []
    assert frozen_paths.empty_entries(tracked) == []
    assert frozen_paths.folder_sweep_problems(tracked) == []
    resolved = frozen_paths.resolve(tracked)
    bundles = resolved[f"{FACTS}/*_role_episode_bundles.json"]
    assert len(bundles) >= 6 and all(path.endswith("_role_episode_bundles.json") for path in bundles)
    for must in (
        "resume_graph_engine/src/apps_rg/config/fact_inventory/commercial_claim_eligibility.yaml",
        "outreach_engine/config/candidate_profile.json",
        "resume_graph_engine/artifacts/apps_rg/c0/fact_vectors_bootstrap_manifest.json",
        "config/governance/held_career_wording.json",
        "resume_graph_engine/src/apps_rg/resume/base/active_base_resume_pointer.json",
        "data/qrels/hitl_qrels_queue.v1.json",
        f"{FACTS}/master_skills_arsenal_ledger.json",
        f"{FACTS}/skills_graph/skill_seniority_proposals.json",
    ):
        assert frozen_paths.is_frozen(must), must


def test_the_tolerated_ignored_names_are_really_ignored_and_loader_wildcards_are_not() -> None:
    def ignored(path: str) -> bool:
        proc = subprocess.run(
            ["git", "check-ignore", "-q", "--no-index", path], cwd=str(REPO_ROOT), shell=False, capture_output=True, timeout=30
        )
        return proc.returncode == 0

    for path in frozen_paths.tolerated_ignored_patterns():
        assert ignored(path), f"{path} is tolerated as ignored but .gitignore no longer ignores it"
    for pattern in frozen_paths.include_patterns():
        probe = pattern.replace("*", "zz_probe")
        assert not ignored(probe), f"a new file matching {pattern} would be hidden by .gitignore"


def test_a_loader_whose_wildcard_changed_breaks_the_derivation(tmp_path: Path) -> None:
    for entry in frozen_paths.FROZEN_ENTRIES:
        for anchor in entry.anchors:
            target = tmp_path / anchor.source
            target.parent.mkdir(parents=True, exist_ok=True)
            existing = target.read_text(encoding="utf-8") if target.exists() else ""
            line = f"{anchor.literal} = 1\n" if anchor.kind == "name" else f"X = {anchor.literal!r}\n"
            target.write_text(existing + line, encoding="utf-8")
    assert frozen_paths.anchor_problems(tmp_path) == []
    reader = tmp_path / "infrastructure/config/career_record_reader.py"
    reader.write_text('_RECORDS_GLOB = "*_career_records.json"\n', encoding="utf-8")
    problems = frozen_paths.anchor_problems(tmp_path)
    lost = "infrastructure/config/career_record_reader.py no longer holds '*_role_episode_bundles.json'"
    # The data entry and the frozen loader module itself both report the lost wildcard.
    assert problems == [
        f"{FACTS}/*_role_episode_bundles.json: {lost}",
        f"infrastructure/config/career_record_reader.py: {lost}",
    ]
    (tmp_path / "outreach_engine/src/apps_lic/domain/models.py").unlink()
    assert any("models.py is gone" in problem for problem in frozen_paths.anchor_problems(tmp_path))


def test_a_tracked_data_file_in_a_fact_folder_that_no_entry_covers_is_reported() -> None:
    tracked = frozen_paths.tracked_files(REPO_ROOT)
    planted = [
        f"{FACTS}/new_claims.yaml",
        "resume_graph_engine/src/apps_rg/config/fact_inventory/extra_eligibility.json",
        "data/qrels/labels.csv",
        "resume_graph_engine/src/apps_rg/resume/base/second_resume.docx",
    ]
    problems = frozen_paths.folder_sweep_problems([*tracked, *planted])
    assert [problem.split(":")[0] for problem in problems] == planted


def test_uncovered_opens_reports_only_tracked_data_files_outside_the_set() -> None:
    tracked = ["a/facts.json", "a/code.py", f"{FACTS}/x_role_episode_bundles.json", LEDGER, "config/governance/judge_rubrics_v3.json"]
    opened = [*tracked, "untracked/local.json"]
    assert frozen_paths.uncovered_opens(opened, tracked) == ["a/facts.json"]


@pytest.mark.timeout(600)
def test_the_real_fact_loaders_open_no_tracked_data_file_outside_the_frozen_set(monkeypatch: pytest.MonkeyPatch) -> None:
    """Runs the real loaders (graph build included) in a child process and watches every file they open.

    One planted loader opens a tracked data file the set does not cover, to prove the trace would catch it.
    The loaders import the shared judge setup from the real home folder, so this one test reads (never
    writes) under the real home; the graph is built in a temp folder.
    """
    monkeypatch.setenv("HOME", REAL_HOME)
    planted_file = "config/governance/risk_lanes_policy.json"
    planted = ("planted_uncovered_loader", f"open(REPO / {planted_file!r}, encoding='utf-8').read()")
    opened, errors = frozen_paths.trace_loader_opens(REPO_ROOT, (*frozen_paths.LOADER_ENTRYPOINTS, planted))
    assert errors == {}, errors
    tracked = frozen_paths.tracked_files(REPO_ROOT)
    assert frozen_paths.uncovered_opens(opened, tracked) == [planted_file]

    seen = {path for path in opened if frozen_paths.is_frozen(path)}
    for must in (
        f"{FACTS}/ibm_role_episode_bundles.json",
        f"{FACTS}/master_skills_arsenal_ledger.json",
        "resume_graph_engine/src/apps_rg/resume/base/active_base_resume_pointer.json",
        "resume_graph_engine/src/apps_rg/config/fact_inventory/commercial_claim_eligibility.yaml",
        "resume_graph_engine/artifacts/apps_rg/c0/fact_vectors_bootstrap_manifest.json",
        "outreach_engine/config/candidate_profile.json",
        "resume_graph_engine/src/apps_rg/config/domain_contract/master_role_family_taxonomy.yaml",
    ):
        assert must in seen, f"the trace did not see a loader open {must}"
    assert {who for who in opened.values()} >= {name for name, _code in frozen_paths.LOADER_ENTRYPOINTS[:2]}


# ---------------------------------------------------------------------------------------------------------
# Grading writes the label queue too: questions and passages stay frozen, the grading fields do not
# ---------------------------------------------------------------------------------------------------------


def _sh_check(frozen: Scratch, mode: str, target: str, stdin: str | None = None) -> subprocess.CompletedProcess[str]:
    return _run(["/bin/sh", str(frozen.state / "freeze_check.sh"), mode, str(frozen.state), target], frozen.repo, check=False, stdin=stdin)


def _save_a_grade(repo: Path, queue: str) -> None:
    """What the labeling studio writes on the queue when one passage is graded, re-serialized like its writer."""
    path = repo / queue
    doc = json.loads(path.read_text(encoding="utf-8"))
    question = doc[0]
    passage = question["candidates"][0]
    passage.update(relevance_label=2, forced_rank=1, failure_tags=["WRONG_ROLE"], canonical_failure_tags=["wrong_role"], label_status="TAGGED")
    question["status"] = "PARTIALLY_GRADED"
    path.write_text(json.dumps(doc, indent=1, sort_keys=True) + "\n", encoding="utf-8")


def test_a_grade_saved_on_a_label_queue_passes_the_worktree_check_the_precheck_and_the_hook(frozen: Scratch) -> None:
    before = head(frozen.repo)
    for queue in frozen_paths.graded_patterns():
        committed = (frozen.repo / queue).read_bytes()
        _save_a_grade(frozen.repo, queue)
        assert (frozen.repo / queue).read_bytes() != committed
    status = git(frozen.repo, "status", "--porcelain").stdout
    assert all(queue in status for queue in frozen_paths.graded_patterns())

    worktree = _sh_check(frozen, "worktree", str(frozen.repo))
    assert worktree.returncode == 0, worktree.stderr
    assert frozen.precheck() == (True, [])
    assert inspection.career_fact_freeze_merge_precheck("main", frozen.repo) == (True, [])
    assert inspection.career_fact_freeze_working_tree_check(frozen.repo) == (True, [])

    result = commit_all(frozen.repo, "grade some passages (the studio wrote the queue)", check=False)
    assert result.returncode == 0, result.stderr
    assert head(frozen.repo) != before
    assert _sh_check(frozen, "rev", "main").returncode == 0
    assert frozen.precheck() == (True, [])


def _reword_passage(doc: list) -> None:
    doc[0]["candidates"][1]["core_statement"] = "a reworded passage"


def _reword_question(doc: list) -> None:
    doc[1]["query_text"] = "a different question"


def _drop_passage(doc: list) -> None:
    del doc[0]["candidates"][3]


def _add_question(doc: list) -> None:
    doc.append({"qrel_id": "QREL-999", "query_text": "new", "candidates": []})


def _change_score(doc: list) -> None:
    doc[0]["candidates"][0]["fused_score"] = 0.75


def _status_outside_a_question(doc: list) -> None:
    doc[0]["candidates"][0]["status"] = "a status on a passage is not a grading field"


@pytest.mark.parametrize("change", [_reword_passage, _reword_question, _drop_passage, _add_question, _change_score, _status_outside_a_question])
def test_a_label_queue_whose_questions_or_passages_changed_is_refused_even_beside_a_grade(frozen: Scratch, change) -> None:
    before = head(frozen.repo)
    _save_a_grade(frozen.repo, GRADED_QUEUE)
    doc = json.loads((frozen.repo / GRADED_QUEUE).read_text(encoding="utf-8"))
    change(doc)
    write(frozen.repo, GRADED_QUEUE, json.dumps(doc) + "\n")

    worktree = _sh_check(frozen, "worktree", str(frozen.repo))
    assert worktree.returncode == 3 and f"questions or passages changed, or the queue is unreadable: {GRADED_QUEUE}" in worktree.stderr
    ok, lines = frozen.precheck()
    assert not ok and "uncommitted changes to frozen files" in lines[0]
    assert inspection.career_fact_freeze_working_tree_check(frozen.repo)[0] is False

    result = commit_all(frozen.repo, "change what is being graded", check=False)
    assert_refused(result, frozen.repo, before)
    assert f"changed or added: {GRADED_QUEUE}" in result.stderr


def test_a_label_queue_that_is_not_json_and_a_staged_passage_edit_are_refused(frozen: Scratch) -> None:
    before = head(frozen.repo)
    committed = (frozen.repo / GRADED_QUEUE).read_text(encoding="utf-8")
    doc = json.loads(committed)
    _reword_passage(doc)
    write(frozen.repo, GRADED_QUEUE, json.dumps(doc) + "\n")
    git(frozen.repo, "add", GRADED_QUEUE)
    write(frozen.repo, GRADED_QUEUE, committed)  # the working file is back, the staged copy is not
    assert _sh_check(frozen, "worktree", str(frozen.repo)).returncode == 3
    git(frozen.repo, "reset", "-q", "--hard", "main")

    write(frozen.repo, GRADED_QUEUE, "not json at all\n")
    assert _sh_check(frozen, "worktree", str(frozen.repo)).returncode == 3
    result = commit_all(frozen.repo, "break the queue", check=False)
    assert_refused(result, frozen.repo, before)
    assert "is not readable JSON" in result.stderr


def test_the_sh_check_and_the_python_rule_remove_the_same_grading_fields(frozen: Scratch) -> None:
    source = CHECK_SOURCE.read_text(encoding="utf-8")
    listed = re.search(r"qw\(([^)]*)\)", source)
    assert listed and tuple(listed.group(1).split()) == frozen_paths.GRADING_CANDIDATE_FIELDS
    assert "delete $node->{status};" in source and frozen_paths.GRADING_QUESTION_FIELDS == ("status",)

    graded = sample_queue()
    graded[0]["status"] = "GRADED"
    for name in frozen_paths.GRADING_CANDIDATE_FIELDS:
        graded[0]["candidates"][0][name] = 3
    assert frozen_paths.strip_grading_fields(graded) == frozen_paths.strip_grading_fields(sample_queue())
    reworded = sample_queue()
    _reword_passage(reworded)
    assert frozen_paths.strip_grading_fields(reworded) != frozen_paths.strip_grading_fields(sample_queue())

    base = _sh_check(frozen, "fingerprint", "main").stdout.strip()
    for doc, same in ((graded, True), (reworded, False)):
        write(frozen.repo, GRADED_QUEUE, json.dumps(doc) + "\n")
        git(frozen.repo, "add", "-A")
        tree = git(frozen.repo, "write-tree").stdout.strip()
        assert (_sh_check(frozen, "fingerprint", tree).stdout.strip() == base) is same


_STUDIO_DRIVER = """
import sys
from pathlib import Path
sys.path.insert(0, sys.argv[1])
import session_contract as sc
queue, ledger = Path(sys.argv[2]).resolve(), Path(sys.argv[3]).resolve()
ui = sc.build_qrels_4up_ui_state(queue, ledger, batch_index=1)
qrel = ui["questions"][0]["qrel_id"]
sc._persist_qrels_slot_updates_locked(queue, ledger, batch_index=1, session_sha256=ui["session_sha256"], qrel_id=qrel, slot_updates=[("A", 2, None)])
"""

_QUEUE_AND_LEDGER = (
    ("data/qrels/hitl_qrels_queue.v1.json", "data/qrels/qrels_human_label_ledger.v1.json"),
    ("data/qrels/resume_hitl_qrels_queue.v1.json", "data/qrels/resume_qrels_human_label_ledger.v1.json"),
    ("data/qrels/outreach_hitl_qrels_queue.v1.json", "data/qrels/outreach_qrels_human_label_ledger.v1.json"),
)


@pytest.mark.skipif(not STUDIO_SAVE.is_file(), reason="the labeling studio (core-governance plugin) is not installed on this machine")
@pytest.mark.timeout(300)
def test_the_real_studio_save_of_one_grade_passes_the_worktree_check_the_precheck_and_the_hook(scratch: Scratch) -> None:
    """Copies of the real queues and ledgers in a scratch repository; the studio's own save code grades one passage."""
    for pair in _QUEUE_AND_LEDGER:
        for rel in pair:
            shutil.copy(REPO_ROOT / rel, scratch.repo / rel)
    commit_all(scratch.repo, "the real label queues and ledgers")
    scratch.install_and_set()
    before = head(scratch.repo)

    for queue, ledger in _QUEUE_AND_LEDGER:
        committed = json.loads((scratch.repo / queue).read_text(encoding="utf-8"))
        _run([sys.executable, "-B", "-c", _STUDIO_DRIVER, str(STUDIO_SAVE.parent), str(scratch.repo / queue), str(scratch.repo / ledger)], scratch.repo)
        saved = json.loads((scratch.repo / queue).read_text(encoding="utf-8"))
        assert saved != committed, f"the studio no longer writes {queue}; the grading-fields rule may be stale"
        assert frozen_paths.strip_grading_fields(saved) == frozen_paths.strip_grading_fields(committed)

    worktree = _sh_check(scratch, "worktree", str(scratch.repo))
    assert worktree.returncode == 0, worktree.stderr
    assert inspection.career_fact_freeze_merge_precheck("main", scratch.repo) == (True, [])
    assert inspection.career_fact_freeze_working_tree_check(scratch.repo) == (True, [])
    result = commit_all(scratch.repo, "one graded passage per queue", check=False)
    assert result.returncode == 0, result.stderr
    assert head(scratch.repo) != before and _sh_check(scratch, "rev", "main").returncode == 0


# ---------------------------------------------------------------------------------------------------------
# The definition of the frozen set is frozen, and "set" reads it from the commit it accepts
# ---------------------------------------------------------------------------------------------------------


def _drop_profile_entry(repo: Path) -> None:
    path = repo / FROZEN_SET
    text = path.read_text(encoding="utf-8")
    start = text.index(f'    FrozenEntry(\n        pattern="{PROFILE}"')
    end = text.index("    FrozenEntry(", start + 20)
    path.write_text(text[:start] + text[end:], encoding="utf-8")


def test_a_branch_or_a_working_edit_that_shrinks_the_frozen_set_is_refused(frozen: Scratch) -> None:
    before = head(frozen.repo)
    paths_before = (frozen.state / "paths").read_text(encoding="utf-8")
    assert PROFILE in paths_before.splitlines()
    _drop_profile_entry(frozen.repo)

    worktree = _sh_check(frozen, "worktree", str(frozen.repo))
    assert worktree.returncode == 3 and f"modified or deleted: {FROZEN_SET}" in worktree.stderr
    # "set" reads the definition main holds, so the uncommitted edit changes nothing.
    assert frozen.admin("set") == 0
    assert (frozen.state / "paths").read_text(encoding="utf-8") == paths_before

    result = commit_all(frozen.repo, "drop the candidate profile from the frozen set", check=False)
    assert_refused(result, frozen.repo, before)
    assert f"changed or added: {FROZEN_SET}" in result.stderr
    for guard in (FROZEN_SET, "tools/career_fact_freeze_admin.py"):
        assert frozen_paths.is_frozen(guard)


def test_set_refuses_a_definition_that_protects_less_until_the_owner_confirms(frozen: Scratch, capsys: pytest.CaptureFixture[str]) -> None:
    paths_before = (frozen.state / "paths").read_text(encoding="utf-8")
    accepted_before = (frozen.state / "accepted").read_text(encoding="utf-8")
    assert frozen.admin("lift") == 0
    _drop_profile_entry(frozen.repo)
    commit_all(frozen.repo, "the shrunk definition lands while the freeze is lifted")
    capsys.readouterr()

    assert frozen.admin("set") == 2
    err = capsys.readouterr().err
    assert f"LESS PROTECTED: {PROFILE}: was frozen and is no longer in the set" in err and "--confirm-removed" in err
    assert (frozen.state / "paths").read_text(encoding="utf-8") == paths_before
    assert (frozen.state / "accepted").read_text(encoding="utf-8") == accepted_before
    assert (frozen.state / "lifted").exists()

    assert frozen.admin("set", "--confirm-removed") == 0
    assert PROFILE not in (frozen.state / "paths").read_text(encoding="utf-8").splitlines()
    assert "Confirmed by the owner" in capsys.readouterr().out


def test_loosened_lines_names_removed_entries_and_newly_opened_names() -> None:
    previous = ["a/*.json", "b/file.json", "!a/open.json", "%a/queue.json"]
    current = ["a/*.json", "!a/open.json", "!a/second.json", "~a/local.json", "%a/queue.json", "%a/other.json"]
    assert frozen_paths.loosened_lines(previous, current) == [
        "b/file.json: was frozen and is no longer in the set",
        "a/second.json: newly left open for grading",
        "a/other.json: newly frozen on questions and passages only",
        "a/local.json: newly tolerated while ignored",
    ]
    assert frozen_paths.loosened_lines(previous, [*previous, "c/new.json"]) == []


# ---------------------------------------------------------------------------------------------------------
# Case: the checkout ignores it, so the check does too
# ---------------------------------------------------------------------------------------------------------

MAIN_REF = "refs/heads/" + "main"


def _commit_with_extra_path(repo: Path, tmp_path: Path, rel: str, text: str) -> str:
    """A commit on top of main that adds ``rel`` exactly as spelled, built with plumbing (no checkout involved)."""
    env = dict(os.environ, GIT_INDEX_FILE=str(tmp_path / "scratch.index"))

    def plumb(*args: str, stdin: str | None = None) -> str:
        proc = subprocess.run(
            ["git", "-c", "core.ignorecase=false", *args], cwd=str(repo), env=env, shell=False, capture_output=True,
            text=True, encoding="utf-8", input=stdin, timeout=120,
        )
        assert proc.returncode == 0, proc.stderr
        return proc.stdout.strip()

    blob = plumb("hash-object", "-w", "--stdin", stdin=text)
    plumb("read-tree", "main")
    plumb("update-index", "--add", "--cacheinfo", f"100644,{blob},{rel}")
    return plumb("commit-tree", plumb("write-tree"), "-p", "main", "-m", "a record under another spelling")


@pytest.mark.parametrize(
    "variant",
    [
        "resume_graph_engine/src/apps_rg/Fact_Inventory/zz_role_episode_bundles.json",
        "Resume_Graph_Engine/src/apps_rg/fact_inventory/zz_role_episode_bundles.json",
        "data/QRELS/extra_queue.v1.json",
        "resume_graph_engine/src/apps_rg/fact_inventory/SAMPLE_role_episode_bundles.json",
    ],
)
def test_a_record_committed_under_a_spelling_that_differs_only_in_case_is_refused(frozen: Scratch, tmp_path: Path, variant: str) -> None:
    before = head(frozen.repo)
    tip = _commit_with_extra_path(frozen.repo, tmp_path, variant, '{"fact": "planted"}\n')
    tracked = git(frozen.repo, "ls-tree", "-r", "--name-only", tip).stdout.splitlines()
    assert variant in tracked

    rev = _sh_check(frozen, "rev", tip)
    assert rev.returncode == 3 and "spells one frozen folder or file two ways" in rev.stderr and variant in rev.stderr
    moved = git(frozen.repo, "update-ref", MAIN_REF, tip, check=False)  # the installed hook judges the new main
    assert moved.returncode != 0 and head(frozen.repo) == before
    ok, lines = frozen.precheck(tip)
    assert not ok and "the merge result is refused" in lines[0]

    assert frozen_paths.is_frozen(variant)
    assert frozen_paths.case_collisions(tracked) and frozen_paths.case_collisions([path for path in tracked if path != variant]) == []
    assert _sh_check(frozen, "list", tip).returncode == 3


def test_a_tree_whose_only_spelling_of_a_fact_folder_is_another_case_still_freezes_its_files(frozen: Scratch) -> None:
    """No collision to refuse on: the names are simply matched with case ignored, like the checkout does."""
    assert frozen_paths.is_frozen("Resume_Graph_Engine/SRC/apps_rg/Fact_Inventory/x_role_episode_bundles.json")
    assert frozen_paths.is_frozen("DATA/qrels/new.JSON")
    assert not frozen_paths.is_frozen("Data/Qrels/Qrels_Human_Label_Ledger.v1.json")  # an open ledger under any spelling
    base = _sh_check(frozen, "fingerprint", "main").stdout.strip()
    git(frozen.repo, "mv", "data", "data-tmp")
    git(frozen.repo, "mv", "data-tmp", "DATA")
    tree = git(frozen.repo, "write-tree").stdout.strip()
    listed = _sh_check(frozen, "list", tree)
    assert listed.returncode == 0, listed.stderr
    names = [line.split("\t", 1)[1] for line in listed.stdout.splitlines() if line]
    assert "DATA/qrels/sample.json" in names and not any(name.lower() == LEDGER for name in names)
    assert _sh_check(frozen, "fingerprint", tree).stdout.strip() != base  # a rename is still a change of name


# ---------------------------------------------------------------------------------------------------------
# Held lines kept in code, and the loaders' own path constants
# ---------------------------------------------------------------------------------------------------------


def test_a_branch_that_empties_the_held_line_constants_is_refused(frozen: Scratch) -> None:
    before = head(frozen.repo)
    text = (frozen.repo / HELD_MODULE).read_text(encoding="utf-8")
    assert "HELD_BULLET_IDS = ('held',)" in text
    emptied = text.replace("HELD_BULLET_IDS = ('held',)", "HELD_BULLET_IDS = frozenset()").replace(
        "HELD_FIGURES_BY_EMPLOYER = ('held',)", "HELD_FIGURES_BY_EMPLOYER = {}"
    )
    write(frozen.repo, HELD_MODULE, emptied)
    assert _sh_check(frozen, "worktree", str(frozen.repo)).returncode == 3
    result = commit_all(frozen.repo, "restore a held line by emptying the constants", check=False)
    assert_refused(result, frozen.repo, before)
    assert f"changed or added: {HELD_MODULE}" in result.stderr


def test_the_real_held_line_modules_and_anchored_loader_modules_are_frozen_and_named_constants_are_checked(tmp_path: Path) -> None:
    held = [source for source, _names, _why in frozen_paths.HELD_LINE_MODULES]
    assert HELD_MODULE in held and "resume_graph_engine/src/apps_rg/runtime/contracts/metric_lexical_primitives.py" in held
    for source, names, _why in frozen_paths.HELD_LINE_MODULES:
        assert frozen_paths.is_frozen(source)
        assigned = frozen_paths._assigned_names((REPO_ROOT / source).read_text(encoding="utf-8"))
        assert set(names) <= assigned, f"{source} no longer assigns {sorted(set(names) - assigned)}"
    loaders = {
        anchor.source
        for entry in frozen_paths.DATA_ENTRIES
        for anchor in entry.anchors
        if anchor.source.endswith(".py") and anchor.source.startswith(frozen_paths.LOADER_CODE_ROOTS)
    }
    assert "infrastructure/config/career_record_reader.py" in loaders and len(loaders) >= 12
    assert all(frozen_paths.is_frozen(source) for source in loaders)
    assert not frozen_paths.is_frozen("tools/pr_governance_core/lifecycle.py")  # named as an anchor, but not a loader

    for entry in frozen_paths.FROZEN_ENTRIES:
        for anchor in entry.anchors:
            target = tmp_path / anchor.source
            target.parent.mkdir(parents=True, exist_ok=True)
            existing = target.read_text(encoding="utf-8") if target.exists() else ""
            target.write_text(existing + (f"{anchor.literal} = 1\n" if anchor.kind == "name" else f"X = {anchor.literal!r}\n"), encoding="utf-8")
    assert frozen_paths.anchor_problems(tmp_path) == []
    reader = tmp_path / HELD_MODULE
    reader.write_text(reader.read_text(encoding="utf-8").replace("HELD_BULLET_IDS = 1\n", "MOVED = 'HELD_BULLET_IDS'\n"), encoding="utf-8")
    assert frozen_paths.anchor_problems(tmp_path) == [f"{HELD_MODULE}: {HELD_MODULE} no longer assigns HELD_BULLET_IDS"]


def test_the_module_says_what_the_freeze_does_not_cover() -> None:
    doc = frozen_paths.__doc__ or ""
    assert "What the freeze does NOT cover" in doc
    for limit in ("Code outside the entries above", "HELD_LINE_MODULES", "grading fields", "Files git ignores", "rename onto a main"):
        assert limit in doc


# ---------------------------------------------------------------------------------------------------------
# An update of main that names no new commit
# ---------------------------------------------------------------------------------------------------------


def test_a_forced_rename_onto_main_is_refused_and_packing_refs_still_works(frozen: Scratch) -> None:
    zero = "0" * 40
    before = head(frozen.repo)
    renamed = _sh_check(frozen, "ref-update", "", stdin=f"{zero} {zero} {MAIN_REF}\n")
    assert renamed.returncode == 3 and "without naming its new commit" in renamed.stderr
    # What packing refs sends when it prunes the loose copy of main: a real old id and no new one. Left alone.
    assert _sh_check(frozen, "ref-update", "", stdin=f"{before} {zero} {MAIN_REF}\n").returncode == 0
    assert git(frozen.repo, "pack-refs", "--all", "--prune", check=False).returncode == 0
    assert head(frozen.repo) == before

    # The real command, with main checked out nowhere (git itself refuses it while main is checked out).
    git(frozen.repo, "checkout", "-q", "-b", "other")
    write(frozen.repo, BUNDLE, '{"fact": "changed on a side branch"}\n')
    commit_all(frozen.repo, "a fact change on a side branch")
    git(frozen.repo, "checkout", "-q", "--detach")
    forced = git(frozen.repo, "branch", "-M", "other", "main", check=False)
    assert forced.returncode != 0, "git moved main onto a commit the freeze never saw"
    assert "without naming its new commit" in forced.stderr
    assert head(frozen.repo) == before


# ---------------------------------------------------------------------------------------------------------
# Second attack round: redirected record folder, letters outside ASCII, other commits, git's own indirections
# ---------------------------------------------------------------------------------------------------------

BUNDLE_REGISTRY = "resume_graph_engine/src/apps_rg/runtime/sections/role_episode_bundle_registry.py"


def test_a_branch_that_points_the_shared_record_folder_elsewhere_is_refused(frozen: Scratch) -> None:
    before = head(frozen.repo)
    git(frozen.repo, "checkout", "-q", "-b", "redirect")
    source = (frozen.repo / BUNDLE_REGISTRY).read_text(encoding="utf-8")
    write(frozen.repo, BUNDLE_REGISTRY, source.replace("fact_inventory", "fact_shadow"))
    write(frozen.repo, "resume_graph_engine/src/apps_rg/fact_shadow/x_role_episode_bundles.json", '{"fact": "planted"}\n')
    commit_all(frozen.repo, "redirect")
    git(frozen.repo, "checkout", "-q", "main")
    assert_refused(git(frozen.repo, "merge", "--no-ff", "-m", "land", "redirect", check=False), frozen.repo, before)


def test_every_module_that_lists_the_career_records_is_frozen_or_named(scratch: Scratch) -> None:
    assert frozen_paths.reader_problems(REPO_ROOT) == []
    for path, _why in frozen_paths.UNFROZEN_READERS:
        constants = frozen_paths._string_constants(path, (REPO_ROOT / path).read_text(encoding="utf-8"))
        assert set(constants) & set(frozen_paths.RECORD_WILDCARDS), f"{path} no longer needs naming"
    planted = "resume_graph_engine/src/apps_rg/runtime/new_reader.py"
    write(scratch.repo, planted, "FILES = '*_role_episode_bundles.json'\n")
    commit_all(scratch.repo, "a new reader")
    for rev in (None, "main"):
        assert any(problem.startswith(planted) for problem in frozen_paths.reader_problems(scratch.repo, rev))
    assert scratch.admin("install") == 0
    assert scratch.admin("set") != 0


@pytest.mark.parametrize(
    "variant",
    [
        "re\u017fume_graph_engine/src/apps_rg/fact_inventory/zz_role_episode_bundles.json",
        "data/qrel\u017f/extra.json",
        "resume_graph_engine/\u017frc/apps_rg/fact_inventory/sample_role_episode_bundles.json",
        "resume_graph_engine/src/apps_rg/fact_inventory/zz_role_episode_bundle\u017f.json",
        "tool\u017f/career_fact_freeze.sh",
    ],
)
def test_a_name_whose_letters_fold_into_a_frozen_folder_is_refused(frozen: Scratch, tmp_path: Path, variant: str) -> None:
    before = head(frozen.repo)
    tip = _commit_with_extra_path(frozen.repo, tmp_path, variant, '{"fact": "planted"}\n')
    rev = _sh_check(frozen, "rev", tip)
    assert rev.returncode == 3 and "unusual name" in rev.stderr
    assert git(frozen.repo, "update-ref", MAIN_REF, tip, check=False).returncode != 0 and head(frozen.repo) == before
    assert frozen_paths.is_frozen(variant)


def test_a_name_outside_ascii_that_reaches_no_frozen_folder_is_left_alone(frozen: Scratch, tmp_path: Path) -> None:
    tip = _commit_with_extra_path(frozen.repo, tmp_path, "docs/r\u00e9sum\u00e9.md", "notes\n")
    result = _sh_check(frozen, "rev", tip)
    assert result.returncode == 0, result.stderr


def test_a_primary_sitting_on_a_commit_with_other_facts_fails_the_worktree_check(frozen: Scratch) -> None:
    git(frozen.repo, "checkout", "-q", "-b", "other-facts")
    write(frozen.repo, "README.md", "unrelated\n")
    commit_all(frozen.repo, "unrelated")
    assert _sh_check(frozen, "worktree", str(frozen.repo)).returncode == 0
    write(frozen.repo, f"{FACTS}/new_role_episode_bundles.json", '{"fact": "planted"}\n')
    commit_all(frozen.repo, "a planted record")
    result = _sh_check(frozen, "worktree", str(frozen.repo))
    assert result.returncode == 3 and "not main" in result.stderr
    assert not frozen.precheck("main")[0]


def test_a_replace_ref_does_not_hide_a_changed_record(frozen: Scratch, tmp_path: Path) -> None:
    before = head(frozen.repo)
    tip = _commit_with_extra_path(frozen.repo, tmp_path, f"{FACTS}/new_role_episode_bundles.json", '{"fact": "planted"}\n')
    git(frozen.repo, "replace", tip, before)
    assert _sh_check(frozen, "rev", tip).returncode == 3
    assert git(frozen.repo, "update-ref", MAIN_REF, tip, check=False).returncode != 0 and head(frozen.repo) == before


def test_a_file_system_monitor_that_reports_nothing_does_not_hide_an_edit(frozen: Scratch, tmp_path: Path) -> None:
    monitor = tmp_path / "monitor.sh"
    monitor.write_text("#!/bin/sh\nprintf 'token\\0'\n", encoding="utf-8")
    monitor.chmod(0o755)
    git(frozen.repo, "config", "core.fsmonitor", str(monitor))
    git(frozen.repo, "status")
    write(frozen.repo, BUNDLE, '{"fact": "edited"}\n')
    assert _sh_check(frozen, "worktree", str(frozen.repo)).returncode == 3
