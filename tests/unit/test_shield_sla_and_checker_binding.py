"""Shield SLA tolerates host load; the checker-lock approval is bound to the merged branch."""
from __future__ import annotations

import json
import shutil
import sqlite3
import subprocess
import sys
import time
from pathlib import Path

import pytest

import tools.run_diff_scoped_eval_shield as shield
from tools.pr_governance_core.common import slugify_branch
from tools.pr_governance_core.lifecycle import verify_checker_lock_human_approval

REPO_ROOT = Path(__file__).resolve().parents[2]
BRANCH = "feat/two-sided"


def _run_fake_domain(monkeypatch: pytest.MonkeyPatch, work, sla: float) -> dict:
    def runner(_root: Path, *, inject_fault: bool = False) -> dict:
        work()
        return {"domain": "fake", "status": "PASS", "checks_run": 1, "failures": []}

    monkeypatch.setattr(shield, "DOMAIN_RUNNERS", {"fake": runner})
    # Other suites leave mocks in protected modules; that guard has its own tests.
    monkeypatch.setattr(shield, "verify_unmocked_runtime_environment", lambda: (True, ""))
    return shield.run_eval_shield(REPO_ROOT, paths=["README.md"], run_all=True, per_domain_sla_seconds=sla)


def _burn(seconds: float):
    def work() -> None:
        end = time.process_time() + seconds
        while time.process_time() < end:
            pass

    return work


def test_wall_time_spent_waiting_does_not_breach_the_sla(monkeypatch: pytest.MonkeyPatch) -> None:
    report = _run_fake_domain(monkeypatch, lambda: time.sleep(0.6), sla=0.3)
    assert report["status"] == "PASS", report
    assert report["results"][0]["cpu_seconds"] < 0.3 < report["results"][0]["elapsed_seconds"]


def test_cpu_time_over_the_sla_fails(monkeypatch: pytest.MonkeyPatch) -> None:
    report = _run_fake_domain(monkeypatch, _burn(0.5), sla=0.3)
    assert report["slow_domains"] == ["fake"]
    assert "per_domain_sla_exceeded" in report["results"][0]["failures"][0]


def test_child_process_cpu_counts_toward_the_sla(monkeypatch: pytest.MonkeyPatch) -> None:
    code = "import time\nend = time.process_time() + 0.8\nwhile time.process_time() < end: pass"
    report = _run_fake_domain(
        monkeypatch, lambda: subprocess.run([sys.executable, "-c", code], check=True, timeout=60), sla=0.4
    )
    assert report["slow_domains"] == ["fake"]


def test_hang_beyond_the_wall_backstop_fails(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(shield, "WALL_BACKSTOP_SLA_MULTIPLE", 2.0, raising=False)
    report = _run_fake_domain(monkeypatch, lambda: time.sleep(0.6), sla=0.2)
    assert "per_domain_wall_backstop_exceeded" in report["results"][0]["failures"][0]


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(repo), *args], check=True, capture_output=True, text=True, timeout=30
    ).stdout.strip()


@pytest.fixture()
def repo(tmp_path: Path) -> Path:
    root = (tmp_path / "gov_repo").resolve()
    policy = root / "config" / "governance" / "risk_lanes_policy.json"
    policy.parent.mkdir(parents=True)
    shutil.copy(REPO_ROOT / "config" / "governance" / "risk_lanes_policy.json", policy)
    subprocess.run(["git", "init", "-b", "main", str(root)], check=True, capture_output=True, timeout=30)
    _git(root, "config", "user.name", "Test")
    _git(root, "config", "user.email", "test@example.com")
    _git(root, "config", "commit.gpgsign", "false")
    _git(root, "add", ".")
    _git(root, "commit", "-m", "chore: init")
    _git(root, "checkout", "-b", BRANCH)
    for rel in ("tools/ssot_hardcoding_scanner.py", "agents/consumer.py"):
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_text("X = 1\n", encoding="utf-8")
    _git(root, "add", "tools", "agents")
    _git(root, "commit", "-m", "feat: two-sided edit")
    return root


def _record(
    db: Path,
    repo: Path,
    question: str,
    answer: str,
    *,
    recorded_at: str = "2099-01-01T00:00:00Z",
    branch: str = "main",
    tree_sha: str = "",
    repo_root: str = "",
    action: str = "APPROVED",
    label_only: bool = False,
    provenance: str = "{}",
) -> None:
    """A row shaped like the core-governance AskUserQuestion hook writes it (older rows hold the whole response)."""
    labels = ["(Recommended) Merge it now. Confidence: HIGH (80%)", "Hold it. Confidence: LOW (20%)"]
    response = {
        "questions": [{"question": question, "options": [{"label": x, "description": ""} for x in labels]}],
        "answers": {question: answer},
    }
    with sqlite3.connect(db) as conn:
        conn.execute(
            "CREATE TABLE IF NOT EXISTS central_hitl_decisions (decision_id, repo_root, category, operator_id,"
            " operator_class, operator_action, prompt, selected_option, recorded_at, branch, tree_sha,"
            " operator_provenance_json)"
        )
        conn.execute(
            "INSERT INTO central_hitl_decisions VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
            (f"dec_{recorded_at}", repo_root or str(repo), "pr_merge_authorization", "human_operator",
             "human_operator", action, question, answer if label_only else str(response), recorded_at, branch,
             tree_sha, provenance),
        )
    conn.close()


YES = "(Recommended) Merge it now. Confidence: HIGH (80%)"
NO = "Hold it. Confidence: LOW (20%)"
ASK = f"Merge {BRANCH} into main?"


def _check(repo: Path, db: Path) -> tuple[bool, str]:
    return verify_checker_lock_human_approval(repo, BRANCH, hitl_db_path=db)


def test_approval_naming_the_branch_passes(repo: Path, tmp_path: Path) -> None:
    _record(tmp_path / "h.sqlite", repo, ASK, YES)
    ok, message = _check(repo, tmp_path / "h.sqlite")
    assert ok is True, message


@pytest.mark.parametrize(
    "question",
    ["Merge feat/other-work into main?", f"Merge {BRANCH}-v2 into main?", "Merge the two polish fixes into main?"],
)
def test_approval_for_something_else_is_rejected(repo: Path, tmp_path: Path, question: str) -> None:
    _record(tmp_path / "h.sqlite", repo, question, YES)
    ok, message = _check(repo, tmp_path / "h.sqlite")
    assert ok is False
    assert "CHECKER_LOCK_HUMAN_APPROVAL_REQUIRED" in message


def test_another_repo_with_the_same_branch_name_is_rejected(repo: Path, tmp_path: Path) -> None:
    _record(tmp_path / "h.sqlite", repo, ASK, YES, repo_root="/somewhere/else")
    assert _check(repo, tmp_path / "h.sqlite")[0] is False


def test_newer_hold_answer_overrides_an_older_approval(repo: Path, tmp_path: Path) -> None:
    db = tmp_path / "h.sqlite"
    _record(db, repo, ASK, YES)
    _record(db, repo, ASK, NO, recorded_at="2099-01-02T00:00:00Z")
    ok, message = _check(repo, db)
    assert ok is False and "declined" in message


def _answers(db: Path, repo: Path, *rows: tuple[str, str]) -> None:
    """Record ``(action, label)`` rows one day apart; only the question names the branch."""
    for day, (action, label) in enumerate(rows, start=1):
        _record(db, repo, ASK, label, action=action, label_only=True, recorded_at=f"2099-01-{day:02d}T00:00:00Z")


def test_label_only_approval_passes(repo: Path, tmp_path: Path) -> None:
    _answers(tmp_path / "h.sqlite", repo, ("APPROVED", YES))
    ok, message = _check(repo, tmp_path / "h.sqlite")
    assert ok is True, message


def test_a_stored_response_without_an_answer_keeps_the_earlier_yes(repo: Path, tmp_path: Path) -> None:
    _answers(tmp_path / "h.sqlite", repo, ("APPROVED", YES), ("APPROVED", "{'questions': [], 'answers': {}}"))
    ok, message = _check(repo, tmp_path / "h.sqlite")
    assert ok is True, message


def test_a_yes_after_another_pick_approves_again(repo: Path, tmp_path: Path) -> None:
    _answers(tmp_path / "h.sqlite", repo, ("APPROVED", YES), ("APPROVED", "Fix the tests first (Recommended)"), ("APPROVED", YES))
    ok, message = _check(repo, tmp_path / "h.sqlite")
    assert ok is True, message


def test_another_pick_about_another_branch_changes_nothing(repo: Path, tmp_path: Path) -> None:
    db = tmp_path / "h.sqlite"
    _record(db, repo, ASK, YES)
    _record(db, repo, f"Merge {BRANCH}-v2 into main?", "Fix the tests first (Recommended)", label_only=True,
            recorded_at="2099-01-02T00:00:00Z")
    ok, message = _check(repo, db)
    assert ok is True, message


def test_newest_of_approve_and_overridden_hold_wins(repo: Path, tmp_path: Path) -> None:
    held, approved = tmp_path / "held.sqlite", tmp_path / "approved.sqlite"
    _answers(held, repo, ("APPROVED", YES), ("OVERRIDDEN", NO))
    ok, message = _check(repo, held)
    assert ok is False and "declined" in message
    _answers(approved, repo, ("OVERRIDDEN", NO), ("APPROVED", YES))
    ok, message = _check(repo, approved)
    assert ok is True, message


@pytest.mark.parametrize("action,label_only", [("OVERRIDDEN", True), ("OVERRIDDEN", False), ("ANSWERED", True)])
def test_other_pick_or_typed_answer_approves_only_on_a_plain_yes(
    repo: Path, tmp_path: Path, action: str, label_only: bool
) -> None:
    cases = {
        "yes": True,
        "Yes, approved.": True,
        "yes, merge it": True,
        "LOW (20%): Land this branch now": True,
        f"Merge {BRANCH} into main. Confidence: LOW (25%)": True,
        f"Promote {slugify_branch(BRANCH)} to main": True,
        "Merge?": False,
        "Merge it? (LOW 20%)": False,
        "Yes, cancel it": False,
        "Merge neither branch": False,
        "Merge only the 3 small ones. Confidence: LOW (15%)": False,
        "Merge tomorrow": False,
        "Merge and keep the worktree": False,
        "Merge nothing yet": False,
        "Merge fix/other-thing": False,
        f"Merge {BRANCH}-v2": False,
        "Run the full tests first, then merge": False,
    }
    for n, (answer, approves) in enumerate(cases.items()):
        db = tmp_path / f"{n}.sqlite"
        _record(db, repo, ASK, NO if approves else YES)
        _record(db, repo, ASK, answer, action=action, label_only=label_only, recorded_at="2099-01-02T00:00:00Z")
        ok, message = _check(repo, db)
        assert ok is approves, f"{answer}: {message}"
        assert ("declined" in message) is not approves, f"{answer}: {message}"


def test_a_note_holds_and_broken_provenance_is_ignored(repo: Path, tmp_path: Path) -> None:
    note = json.dumps({"recorder_version": 1, "note": "only after the full tests pass"})
    cases = [
        ("ANSWERED", "Merge it now", note, False),
        ("OVERRIDDEN", "Merge it now", note, False),
        ("ANSWERED", "[No preference] ", note, False),
        ("ANSWERED", "Merge it now", json.dumps({"recorder_version": 1, "note": " "}), True),
        ("ANSWERED", "Merge it now", '{"note": "cut of', True),
        ("ANSWERED", "Merge it now", "[]", True),
    ]
    for n, (action, answer, provenance, approves) in enumerate(cases):
        db = tmp_path / f"{n}.sqlite"
        _record(db, repo, ASK, NO if approves else YES)
        _record(db, repo, ASK, answer, action=action, label_only=True, provenance=provenance,
                recorded_at="2099-01-02T00:00:00Z")
        ok, message = _check(repo, db)
        assert ok is approves, f"{cases[n]}: {message}"


def test_branch_named_only_in_the_picked_description_is_seen(repo: Path, tmp_path: Path) -> None:
    db, picked = tmp_path / "h.sqlite", json.dumps({"picked_description": f"About {BRANCH}."})
    for day, (action, answer) in enumerate((("APPROVED", YES), ("OVERRIDDEN", NO)), start=1):
        _record(db, repo, "Merge it?", answer, action=action, label_only=True, provenance=picked,
                recorded_at=f"2099-01-{day:02d}T00:00:00Z")
        ok, message = _check(repo, db)
        assert ok is (action == "APPROVED"), message
    assert "declined" in message


@pytest.mark.parametrize(
    "action,answer",
    [
        ("OVERRIDDEN", "{'questions': [{'question': 'Merg"),
        ("ANSWERED", "{'questions': [{'question': 'Merg"),
        ("ANSWERED", "hold off"),
        ("ANSWERED", "[No preference] hold"),
        ("APPROVED", "[User dismissed this question] don't merge yet"),
        ("APPROVED", "{'questions': [{'question': 'Merg"),
        ("APPROVED", "{'questions': [], 'answers': {}, 'response': 'merge it after lunch'}"),
        ("APPROVED", "Fix the tests first (Recommended)"),
        ("HUMAN_SELECTED", "(Recommended) Measure with a live run first. Confidence: HIGH (70%)"),
        ("APPROVED", "[No preference, hold it]"),
        ("ANSWERED", "[No preference, wait for Dana]"),
        ("OVERRIDDEN", "Run the full tests first, then merge"),
    ],
)
def test_unreadable_or_declining_answer_after_an_approval_is_a_hold(
    repo: Path, tmp_path: Path, action: str, answer: str
) -> None:
    _answers(tmp_path / "h.sqlite", repo, ("APPROVED", YES), (action, answer))
    ok, message = _check(repo, tmp_path / "h.sqlite")
    assert ok is False and "declined" in message


@pytest.mark.parametrize("action", ["APPROVED", "HUMAN_SELECTED", "ANSWERED", "OVERRIDDEN"])
@pytest.mark.parametrize(
    "placeholder",
    [
        "[User did not answer this question: they sent a message instead. Merge status unknown.]",
        "[User dismissed the merge question; do not merge on it]",
        "[No preference] ",
    ],
)
def test_unanswered_placeholder_is_neither_a_yes_nor_a_hold(
    repo: Path, tmp_path: Path, placeholder: str, action: str
) -> None:
    for name, earlier, expected in (("none", None, False), ("yes", YES, True), ("no", NO, False)):
        db = tmp_path / f"{name}.sqlite"
        if earlier:
            _record(db, repo, ASK, earlier)
        _record(db, repo, ASK, placeholder, action=action, label_only=True, recorded_at="2099-01-02T00:00:00Z")
        ok, message = _check(repo, db)
        assert ok is expected, f"{name}: {message}"
        assert ("declined" in message) is (name == "no"), f"{name}: {message}"


def test_approval_older_than_the_branch_head_is_stale(repo: Path, tmp_path: Path) -> None:
    _record(tmp_path / "h.sqlite", repo, ASK, YES, recorded_at="2000-01-01T00:00:00Z")
    ok, message = _check(repo, tmp_path / "h.sqlite")
    assert ok is False and "older than the newest commit" in message


def test_record_taken_on_the_branch_is_bound_to_its_tree(repo: Path, tmp_path: Path) -> None:
    good, bad = tmp_path / "good.sqlite", tmp_path / "bad.sqlite"
    question = "Merge this work into main?"
    _record(good, repo, question, YES, branch=BRANCH, tree_sha=_git(repo, "rev-parse", "HEAD^{tree}"))
    _record(bad, repo, question, YES, branch=BRANCH, tree_sha="0" * 40)
    assert _check(repo, good)[0] is True
    assert _check(repo, bad)[0] is False


def test_legacy_ledger_approval_for_another_branch_is_rejected(repo: Path, tmp_path: Path) -> None:
    from tools.hitl_governance import HITLDecisionStore

    db = tmp_path / "legacy.sqlite"
    store = HITLDecisionStore(db_path=db)
    try:
        store.record_decision(
            decision_id="dec_other", task_id="t", category="pr_merge_authorization", options=["approve"],
            selected_option="approve", operator_action="APPROVED", margin=0.9, calibrated_confidence=0.99,
            context_summary="Human operator approved merge of feat/other-work",
        )
    finally:
        store.close()
    assert _check(repo, db)[0] is False
