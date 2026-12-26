"""The merge-end step backs up ledgers, checks the hooks wiring and can never fail, undo or hold a merge.

Every ledger, state folder and repository here lives under ``tmp_path``; no real ledger is opened.
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import sqlite3
import subprocess
import threading
import time
from pathlib import Path

import pytest

from tools.pr_governance_core import lifecycle
from tools.pr_governance_core.common import slugify_branch

TODAY = dt.date(2026, 12, 25)


def _git(args: list[str], cwd: Path) -> str:
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env["GIT_TERMINAL_PROMPT"] = "0"
    proc = subprocess.run(["git", *args], cwd=cwd, env=env, capture_output=True, text=True, check=True, shell=False, timeout=30)
    return proc.stdout.strip()


def _repo(tmp_path: Path, name: str = "repo") -> Path:
    root = tmp_path / name
    root.mkdir(parents=True)
    _git(["init", "-b", "main"], root)
    _git(["config", "user.name", "Agents Tester"], root)
    _git(["config", "user.email", "agents@example.com"], root)
    _git(["config", "commit.gpgsign", "false"], root)
    (root / ".githooks").mkdir()
    (root / ".githooks" / "reference-transaction").write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    (root / "README.md").write_text("# scratch\n", encoding="utf-8")
    _git(["add", "-A"], root)
    _git(["commit", "-m", "chore: initial commit"], root)
    _git(["config", "core.hooksPath", ".githooks"], root)
    return root


def _ledger(path: Path, rows: int = 40, *, wal: bool = True) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path)
    try:
        if wal:
            conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("CREATE TABLE decisions (id INTEGER PRIMARY KEY, answer TEXT)")
        conn.execute("CREATE TABLE notes (id INTEGER PRIMARY KEY, body TEXT)")
        conn.executemany("INSERT INTO decisions (answer) VALUES (?)", [(f"answer {i}",) for i in range(rows)])
        conn.executemany("INSERT INTO notes (body) VALUES (?)", [(f"note {i}",) for i in range(3)])
        conn.commit()
    finally:
        conn.close()
    return path


def _counts(path: Path) -> dict[str, int]:
    conn = sqlite3.connect(path)
    try:
        return lifecycle.sqlite_table_row_counts(conn)
    finally:
        conn.close()


def _receipt(folder: Path, name: str, status: str, finished: dt.date, rows: list[tuple[str, str | None]] | None = None) -> None:
    """A run receipt shaped like tools/assurance_run.py writes it. ``rows`` are (ran, result) per check.

    By default a PASS or FAIL receipt holds three checks that all ran; any other status holds checks that did not.
    """
    folder.mkdir(parents=True, exist_ok=True)
    if rows is None:
        last = "FAIL" if status == "FAIL" else "PASS"
        rows = [("RUN", "PASS"), ("RUN", "PASS"), ("RUN", last)] if status in ("PASS", "FAIL") else [("NOT_RUN", None)] * 3
    checks = [{"id": f"check_{n}", "ran": ran, "result": result} for n, (ran, result) in enumerate(rows)]
    tally = {key: sum(1 for ran, _ in rows if ran == word) for key, word in (("run", "RUN"), ("not_run", "NOT_RUN"), ("not_checked", "NOT_CHECKED"))}
    doc = {"status": status, "finished_at_utc": f"{finished.isoformat()}T10:00:00+00:00", "tally": tally, "checks": checks}
    (folder / f"{name}.json").write_text(json.dumps(doc), encoding="utf-8")


def _fresh_receipts(tmp_path: Path) -> Path:
    """Receipts of both owner-started runs, completed the day before TODAY."""
    root = tmp_path / "owner-run-receipts"
    _receipt(root / "state_runs", "fresh", "PASS", TODAY - dt.timedelta(days=1))
    _receipt(root / "suite_runs", "fresh", "FAIL", TODAY - dt.timedelta(days=1))
    return root


def _seed_ok_day(state: Path, day: dt.date) -> Path:
    day_dir = state / "backups" / day.isoformat()
    day_dir.mkdir(parents=True)
    (day_dir / "manifest.json").write_text(json.dumps({"status": "ok", "day": day.isoformat()}), encoding="utf-8")
    return day_dir


# ----------------------------------------------------------------------------------------------- backup and restore


def test_a_ledger_restored_from_the_backup_has_the_same_row_counts_as_the_original(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    source = _ledger(tmp_path / "ledgers" / "hitl.sqlite", rows=57)
    state = tmp_path / "state"

    manifest = lifecycle.run_daily_ledger_backup(repo, state, ledger_sources={"hitl_decisions": source}, today=TODAY)

    assert manifest["status"] == "ok" and manifest["problems"] == []
    copy = state / "backups" / "2026-12-25" / "hitl_decisions.sqlite"
    entry = manifest["ledgers"]["hitl_decisions"]
    assert entry["integrity_check"] == "ok"
    assert entry["row_counts"] == {"decisions": 57, "notes": 3} == _counts(source)
    # The source is write-ahead-log mode; the copy is one plain-journal file (header bytes 18 and 19 are 1).
    assert source.read_bytes()[18:20] == b"\x02\x02"
    assert copy.read_bytes()[18:20] == b"\x01\x01"
    assert sorted(p.name for p in copy.parent.iterdir()) == ["hitl_decisions.sqlite", "manifest.json"]

    restored = tmp_path / "restored" / "hitl.sqlite"
    assert lifecycle.restore_ledger_from_backup(copy, restored) == _counts(source)
    conn = sqlite3.connect(restored)
    try:
        assert conn.execute("SELECT answer FROM decisions WHERE id = 57").fetchone() == ("answer 56",)
        assert [row[0] for row in conn.execute("PRAGMA integrity_check")] == ["ok"]
    finally:
        conn.close()
    with pytest.raises(FileExistsError):
        lifecycle.restore_ledger_from_backup(copy, restored)


def test_the_copy_is_one_moment_of_a_ledger_another_process_is_writing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    source = _ledger(tmp_path / "live.sqlite", rows=10)
    real_counts = lifecycle.sqlite_table_row_counts
    wrote: list[int] = []

    def counts_then_a_writer_commits(conn: sqlite3.Connection) -> dict[str, int]:
        result = real_counts(conn)
        if not wrote:  # the first call is the source's count, inside the backup's read transaction
            other = sqlite3.connect(source)
            other.execute("INSERT INTO decisions (answer) VALUES ('late row')")
            other.commit()
            other.close()
            wrote.append(1)
        return result

    monkeypatch.setattr(lifecycle, "sqlite_table_row_counts", counts_then_a_writer_commits)
    entry = lifecycle.backup_sqlite_ledger(source, tmp_path / "out" / "copy.sqlite")

    assert entry["row_counts"]["decisions"] == 10  # the late row is not in the copy, and the copy still verified
    assert _counts(source)["decisions"] == 11


def test_a_damaged_ledger_fails_the_backup_and_leaves_no_copy_behind(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    good = _ledger(tmp_path / "ledgers" / "good.sqlite")
    bad = tmp_path / "ledgers" / "bad.sqlite"
    bad.write_bytes(b"this is not a database at all" * 200)
    state = tmp_path / "state"

    manifest = lifecycle.run_daily_ledger_backup(repo, state, ledger_sources={"good": good, "bad": bad}, today=TODAY)

    assert manifest["status"] == "failed"
    assert manifest["ledgers"]["good"]["status"] == "ok" and manifest["ledgers"]["bad"]["status"] == "failed"
    assert any(problem.startswith("bad:") for problem in manifest["problems"])
    names = sorted(p.name for p in (state / "backups" / "2026-12-25").iterdir())
    assert names == ["good.sqlite", "manifest.json"]
    assert lifecycle.latest_verified_backup_day(state / "backups") is None


def test_a_copy_whose_row_counts_differ_is_rejected(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    source = _ledger(tmp_path / "s.sqlite", rows=5)
    real_counts = lifecycle.sqlite_table_row_counts
    calls: list[int] = []

    def second_count_is_short(conn: sqlite3.Connection) -> dict[str, int]:
        calls.append(1)
        result = real_counts(conn)
        if len(calls) == 2:
            result["decisions"] -= 1
        return result

    monkeypatch.setattr(lifecycle, "sqlite_table_row_counts", second_count_is_short)
    dest = tmp_path / "out" / "copy.sqlite"
    with pytest.raises(RuntimeError, match="row counts of the copy differ.*decisions"):
        lifecycle.backup_sqlite_ledger(source, dest)
    assert list(dest.parent.iterdir()) == []


def test_a_copy_that_fails_its_integrity_check_is_rejected(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    source = _ledger(tmp_path / "s.sqlite", rows=5)

    class _Reporting:
        """A connection that answers the integrity check with a damage report and passes everything else through."""

        def __init__(self, conn: sqlite3.Connection) -> None:
            self._conn = conn

        def execute(self, sql: str, *args: object):  # type: ignore[no-untyped-def]
            if "integrity_check" in sql:
                return iter([("row 3 missing from index decisions_idx",), ("wrong # of entries in index decisions_idx",)])
            return self._conn.execute(sql, *args)

        def __getattr__(self, name: str) -> object:
            return getattr(self._conn, name)

    class _Sqlite:
        Error = sqlite3.Error
        Connection = sqlite3.Connection

        @staticmethod
        def connect(target: object, **kwargs: object):  # type: ignore[no-untyped-def]
            conn = sqlite3.connect(target, **kwargs)  # type: ignore[arg-type]
            return _Reporting(conn) if ".partial" in str(target) and kwargs.get("uri") else conn

    monkeypatch.setattr(lifecycle, "sqlite3", _Sqlite)
    dest = tmp_path / "out" / "copy.sqlite"
    with pytest.raises(RuntimeError, match="integrity check of the copy failed: row 3 missing from index"):
        lifecycle.backup_sqlite_ledger(source, dest)
    assert list(dest.parent.iterdir()) == []


def test_the_backup_runs_once_a_day_and_keeps_fourteen_days(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    source = _ledger(tmp_path / "ledgers" / "l.sqlite")
    state = tmp_path / "state"
    old = [_seed_ok_day(state, TODAY - dt.timedelta(days=n)) for n in (30, 15, 14)]
    kept = [_seed_ok_day(state, TODAY - dt.timedelta(days=n)) for n in (13, 1)]
    stray = state / "backups" / "notes-from-the-owner"
    stray.mkdir()

    first = lifecycle.run_daily_ledger_backup(repo, state, ledger_sources={"l": source}, today=TODAY)
    assert first["status"] == "ok"
    assert sorted(first["pruned_days"]) == sorted(d.name for d in old)
    assert all(not d.exists() for d in old) and all(d.is_dir() for d in kept) and stray.is_dir()

    copy = state / "backups" / TODAY.isoformat() / "l.sqlite"
    stamp = copy.stat().st_mtime_ns
    second = lifecycle.run_daily_ledger_backup(repo, state, ledger_sources={"l": source}, today=TODAY)
    assert second["status"] == "already_done" and copy.stat().st_mtime_ns == stamp

    tomorrow = TODAY + dt.timedelta(days=1)
    assert lifecycle.run_daily_ledger_backup(repo, state, ledger_sources={"l": source}, today=tomorrow)["status"] == "ok"
    assert (state / "backups" / tomorrow.isoformat() / "l.sqlite").is_file()


def test_the_newest_verified_backup_is_kept_however_old_when_a_new_one_fails(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    state = tmp_path / "state"
    last_good = _seed_ok_day(state, TODAY - dt.timedelta(days=40))
    older = _seed_ok_day(state, TODAY - dt.timedelta(days=50))
    bad = tmp_path / "bad.sqlite"
    bad.write_bytes(b"not a database" * 400)

    assert lifecycle.run_daily_ledger_backup(repo, state, ledger_sources={"bad": bad}, today=TODAY)["status"] == "failed"
    assert last_good.is_dir() and older.is_dir()  # a failed day prunes nothing

    assert lifecycle.prune_old_backups(state / "backups", TODAY) == [older.name]
    assert last_good.is_dir()


def test_uncommitted_human_label_files_are_copied_and_the_originals_are_untouched(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    (repo / "data" / "qrels").mkdir(parents=True)
    tracked = repo / "data" / "qrels" / "resume_human_label_ledger.v1.json"
    tracked.write_text('{"labels": 1}\n', encoding="utf-8")
    queue = repo / "data" / "qrels" / "hitl_qrels_queue.v1.json"
    queue.write_text("[]\n", encoding="utf-8")
    _git(["add", "-A"], repo)
    _git(["commit", "-m", "chore: label files"], repo)
    tracked.write_text('{"labels": 2}\n', encoding="utf-8")  # graded, not committed
    queue.write_text("[1]\n", encoding="utf-8")  # changed, but not a label file
    (repo / "evals").mkdir()
    untracked = repo / "evals" / "ide_judge_external_human_labels_v2.json"
    untracked.write_text('{"labels": 9}\n', encoding="utf-8")
    before = {p: p.read_bytes() for p in (tracked, untracked)}
    source = _ledger(tmp_path / "l.sqlite")
    state = tmp_path / "state"

    manifest = lifecycle.run_daily_ledger_backup(repo, state, ledger_sources={"l": source}, today=TODAY)

    assert manifest["uncommitted_label_files"] == [
        "data/qrels/resume_human_label_ledger.v1.json",
        "evals/ide_judge_external_human_labels_v2.json",
    ]
    copies = state / "backups" / TODAY.isoformat() / "label_files"
    assert (copies / "data/qrels/resume_human_label_ledger.v1.json").read_text(encoding="utf-8") == '{"labels": 2}\n'
    assert (copies / "evals/ide_judge_external_human_labels_v2.json").is_file()
    assert not (copies / "data/qrels/hitl_qrels_queue.v1.json").exists()
    assert {p: p.read_bytes() for p in before} == before


# -------------------------------------------------------------------------------------------------------- owner lines


def test_a_sound_machine_prints_nothing_and_the_status_file_says_so(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    repo = _repo(tmp_path)
    source = _ledger(tmp_path / "l.sqlite")
    state = tmp_path / "state"

    lines = lifecycle.run_merge_end_step(repo, state_dir=state, ledger_sources={"l": source}, today=TODAY, run_receipts_dir=_fresh_receipts(tmp_path))

    assert lines == [] and capsys.readouterr().out == ""
    assert (state / "backups" / TODAY.isoformat() / "l.sqlite").is_file()
    assert "No owner action is waiting." in (state / "owner_lines.txt").read_text(encoding="utf-8")


def test_a_failed_backup_and_a_stale_one_reach_the_owner_in_one_line_and_the_file_is_replaced(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    repo = _repo(tmp_path)
    state = tmp_path / "state"
    _seed_ok_day(state, TODAY - dt.timedelta(days=3))
    bad = tmp_path / "bad.sqlite"
    bad.write_bytes(b"not a database" * 400)

    lines = lifecycle.run_merge_end_step(repo, state_dir=state, ledger_sources={"bad": bad}, today=TODAY, run_receipts_dir=_fresh_receipts(tmp_path))

    assert len(lines) == 1 and lines[0].startswith("OWNER ACTION: today's ledger backup failed: bad:")
    assert "newest verified ledger backup is 3 days old" in lines[0]
    assert capsys.readouterr().out.strip().splitlines() == lines
    status_file = state / "owner_lines.txt"
    assert lines[0] in status_file.read_text(encoding="utf-8")

    good = _ledger(tmp_path / "good.sqlite")
    again = lifecycle.run_merge_end_step(repo, state_dir=state, ledger_sources={"good": good}, today=TODAY, run_receipts_dir=_fresh_receipts(tmp_path))
    assert again == []
    text = status_file.read_text(encoding="utf-8")
    assert "OWNER ACTION" not in text and "No owner action is waiting." in text  # replaced, never appended


def test_a_backup_two_days_old_is_not_yet_stale(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    repo = _repo(tmp_path)
    state = tmp_path / "state"
    _seed_ok_day(state, TODAY - dt.timedelta(days=2))
    monkeypatch.setattr(lifecycle, "run_daily_ledger_backup", lambda *a, **k: {"status": "already_done", "problems": []})
    assert lifecycle.merge_end_owner_lines(repo, state, today=TODAY, run_receipts_dir=_fresh_receipts(tmp_path)) == []
    assert lifecycle.merge_end_owner_lines(repo, state, today=TODAY + dt.timedelta(days=1), run_receipts_dir=_fresh_receipts(tmp_path)) != []


def test_at_most_three_lines_are_printed_whatever_the_step_returns(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(lifecycle, "merge_end_owner_lines", lambda *a, **k: [f"OWNER ACTION: problem {n}" for n in range(7)])
    lines = lifecycle.run_merge_end_step(tmp_path, state_dir=tmp_path / "state")
    assert lines == ["OWNER ACTION: problem 0", "OWNER ACTION: problem 1", "OWNER ACTION: problem 2"]
    assert capsys.readouterr().out.strip().splitlines() == lines
    assert len((tmp_path / "state" / "owner_lines.txt").read_text(encoding="utf-8").strip().splitlines()) == 4  # stamp + 3


def test_many_wiring_problems_collapse_into_one_bounded_line(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(lifecycle, "check_hooks_wiring", lambda *a, **k: [f"worktree 'w{n}' runs hooks from elsewhere " + "x" * 300 for n in range(9)])
    monkeypatch.setattr(lifecycle, "check_fact_freeze", lambda *a, **k: ["main matches no accepted state"])
    monkeypatch.setattr(lifecycle, "run_daily_ledger_backup", lambda *a, **k: {"status": "failed", "problems": ["p1", "p2"]})
    lines = lifecycle.merge_end_owner_lines(tmp_path, tmp_path / "state", today=TODAY, run_receipts_dir=tmp_path / "no-receipts")
    assert len(lines) == 3  # wiring, backup, overdue owner runs: the most there can ever be
    assert lines[2].startswith("OWNER ACTION: owner-started checks are overdue")
    assert lines[0].startswith("OWNER ACTION: freeze or hooks wiring is wrong: worktree 'w0'")
    assert all(len(line) <= lifecycle.MERGE_END_OWNER_LINE_MAX_CHARS for line in lines)
    assert "p1 (and 1 more)" in lines[1]


def test_owner_started_runs_that_never_completed_or_are_old_get_one_line(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    source = _ledger(tmp_path / "l.sqlite")
    receipts = tmp_path / "receipts"

    def lines() -> list[str]:
        return lifecycle.merge_end_owner_lines(repo, tmp_path / "state", ledger_sources={"l": source}, run_receipts_dir=receipts, today=TODAY)

    first = lines()
    assert len(first) == 1 and "graph audit never completed; full test run never completed" in first[0]
    assert "tools/assurance_run.py" in first[0]

    _receipt(receipts / "state_runs", "old", "PASS", TODAY - dt.timedelta(days=15))
    _receipt(receipts / "suite_runs", "edge", "FAIL", TODAY - dt.timedelta(days=14))  # ran to the end; 14 days is not yet overdue
    second = lines()
    assert len(second) == 1 and "graph audit last completed 15 days ago" in second[0] and "full test run" not in second[0]

    # A run that was blocked, left checks unchecked or was cut short does not reset the age.
    for n, status in enumerate(("BLOCKED", "NOT_CHECKED", "INCOMPLETE")):
        _receipt(receipts / "state_runs", f"recent{n}", status, TODAY)
    (receipts / "state_runs" / "torn.json").write_text("{not json", encoding="utf-8")
    assert lines() == second

    # A FAIL receipt in which the graph audit never ran, was not checked, was cut at its time limit or was stopped
    # by the child rule is not a completed graph audit, whatever its status word says.
    for n, rows in enumerate(
        (
            [("RUN", "FAIL"), ("NOT_RUN", None), ("NOT_RUN", None)],
            [("RUN", "FAIL"), ("RUN", "PASS"), ("NOT_CHECKED", None)],
            [("RUN", "PASS"), ("RUN", "FAIL"), ("RUN", "TIMEOUT")],
            [("RUN", "FAIL"), ("RUN", "PASS"), ("RUN", "BLOCKED")],
            [],
        )
    ):
        _receipt(receipts / "state_runs", f"partial{n}", "FAIL", TODAY, rows=rows)
    (receipts / "state_runs" / "status_only.json").write_text(
        json.dumps({"status": "FAIL", "finished_at_utc": f"{TODAY.isoformat()}T10:00:00+00:00"}), encoding="utf-8"
    )
    assert lines() == second

    _receipt(receipts / "state_runs", "done", "FAIL", TODAY)  # every check ran; one of them failed
    assert lines() == []


def test_with_no_receipts_folder_named_the_primary_checkouts_own_is_read(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    source = _ledger(tmp_path / "l.sqlite")
    assert len(lifecycle.merge_end_owner_lines(repo, tmp_path / "state", ledger_sources={"l": source}, today=TODAY)) == 1
    _receipt(repo / ".local" / "assurance_run" / "state_runs", "r", "PASS", TODAY)
    _receipt(repo / ".local" / "assurance_run" / "suite_runs", "r", "PASS", TODAY)
    assert lifecycle.merge_end_owner_lines(repo, tmp_path / "state", ledger_sources={"l": source}, today=TODAY) == []


# ------------------------------------------------------------------------------------------- never blocks, never raises


def test_a_step_that_hangs_is_left_behind_at_the_ceiling(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    release = threading.Event()

    def hang(*_a: object, **_k: object) -> list[str]:
        release.wait(120)
        return []

    monkeypatch.setattr(lifecycle, "merge_end_owner_lines", hang)
    started = time.monotonic()
    try:
        lines = lifecycle.run_merge_end_step(tmp_path, state_dir=tmp_path / "state", ceiling_s=0.5)
        waited = time.monotonic() - started
    finally:
        release.set()
    assert waited < 10
    assert len(lines) == 1 and "did not finish inside" in lines[0] and lines[0].startswith("OWNER ACTION:")


def test_the_ceiling_can_be_lowered_but_never_raised_past_sixty_seconds(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    seen: dict[str, float] = {}

    def record(*_a: object, **kwargs: object) -> list[str]:
        seen["left"] = float(kwargs["deadline"]) - time.monotonic()  # type: ignore[arg-type]
        return []

    monkeypatch.setattr(lifecycle, "merge_end_owner_lines", record)
    assert lifecycle.MERGE_END_CEILING_S == 60.0
    lifecycle.run_merge_end_step(tmp_path, state_dir=tmp_path / "state", ceiling_s=9999)
    assert 50.0 < seen["left"] <= 55.0  # the worker's own deadline sits inside the 60 second ceiling


@pytest.mark.parametrize("error", [RuntimeError("disk on fire"), sqlite3.OperationalError("locked"), SystemExit(3), KeyError("x")])
def test_any_failure_inside_the_step_becomes_one_line_and_never_an_exception(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, error: BaseException
) -> None:
    def boom(*_a: object, **_k: object) -> list[str]:
        raise error

    monkeypatch.setattr(lifecycle, "merge_end_owner_lines", boom)
    lines = lifecycle.run_merge_end_step(tmp_path, state_dir=tmp_path / "state")
    assert len(lines) == 1 and lines[0].startswith("OWNER ACTION: the merge-end step failed:")


def test_a_backup_past_its_deadline_stops_itself_and_removes_the_partial_copy(tmp_path: Path) -> None:
    source = _ledger(tmp_path / "big.sqlite", rows=20000)
    dest = tmp_path / "out" / "copy.sqlite"
    with pytest.raises(lifecycle.MergeEndDeadline):
        lifecycle.backup_sqlite_ledger(source, dest, deadline=time.monotonic() - 1)
    assert list(dest.parent.iterdir()) == []


def test_with_no_folder_named_a_scratch_repository_writes_nothing_anywhere(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    repo = _repo(tmp_path)
    monkeypatch.delenv(lifecycle.ASSURANCE_STATE_DIR_ENV, raising=False)
    home_state = tmp_path / "would-be-home-state"
    monkeypatch.setattr(lifecycle, "default_assurance_state_dir", lambda: home_state)
    monkeypatch.setattr(lifecycle, "merge_end_owner_lines", lambda *a, **k: pytest.fail("the step ran for a scratch repository"))
    assert lifecycle.run_merge_end_step(repo) == []
    assert not home_state.exists() and capsys.readouterr().out == ""


def test_the_real_default_folder_is_under_the_owners_state_folder_and_is_not_created_here(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(lifecycle.ASSURANCE_STATE_DIR_ENV, raising=False)
    assert lifecycle.default_assurance_state_dir() == Path.home() / ".local" / "state" / "agents-assurance"
    monkeypatch.setenv(lifecycle.ASSURANCE_STATE_DIR_ENV, "/somewhere/else")
    assert lifecycle.default_assurance_state_dir() == Path("/somewhere/else")


# ---------------------------------------------------------------------------------------------------- the governed merge


def _branch_with_passing_review(repo: Path, branch: str) -> None:
    base = _git(["rev-parse", "main"], repo)
    _git(["checkout", "-b", branch], repo)
    (repo / "feature.py").write_text("value = 1\n", encoding="utf-8")
    _git(["add", "feature.py"], repo)
    _git(["commit", "-m", "feat: add feature"], repo)
    head = _git(["rev-parse", "HEAD"], repo)
    _git(["checkout", "main"], repo)
    receipt = {
        "pr_type": "LOCAL_FEATURE_BRANCH_REVIEW", "branch": branch, "head_sha": head, "base": "main",
        "base_commit_sha": base, "clean_merge": True, "readiness_verified": True, "terminal_outcome": "PASS",
    }  # fmt: skip
    (repo / "reports").mkdir(exist_ok=True)
    (repo / "reports" / f"pr_review_{slugify_branch(branch)}_receipt.json").write_text(json.dumps(receipt), encoding="utf-8")


def _merge(repo: Path, branch: str) -> int:
    args = argparse.Namespace(branch=branch, title="feat: add feature", repo_root=repo, skip_readiness_run=True, delete_branch=True)
    return lifecycle.cmd_merge(args)


@pytest.mark.timeout(170)
def test_a_governed_merge_backs_up_its_ledgers_at_the_end(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    repo = _repo(tmp_path)
    (repo / ".gitignore").write_text("reports/\n", encoding="utf-8")
    _git(["add", ".gitignore"], repo)
    _git(["commit", "-m", "chore: ignore reports"], repo)
    _branch_with_passing_review(repo, "feat/with-backup")
    source = _ledger(tmp_path / "ledgers" / "l.sqlite", rows=12)
    state = tmp_path / "state"
    monkeypatch.setenv(lifecycle.ASSURANCE_STATE_DIR_ENV, str(state))
    monkeypatch.setattr(lifecycle, "CHECKOUT_ROOT", repo)  # the step runs for its own repository only
    monkeypatch.setattr(lifecycle, "merge_end_ledger_sources", lambda _root: {"l": source})

    assert _merge(repo, "feat/with-backup") == 0

    day_dirs = list((state / "backups").iterdir())
    assert len(day_dirs) == 1
    assert _counts(day_dirs[0] / "l.sqlite") == {"decisions": 12, "notes": 3}
    assert (repo / "feature.py").is_file()


@pytest.mark.timeout(170)
@pytest.mark.parametrize("failure", ["raises", "hangs"])
def test_a_failure_inside_the_merge_end_step_leaves_the_merge_result_unchanged(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], failure: str
) -> None:
    repo = _repo(tmp_path)
    (repo / ".gitignore").write_text("reports/\n", encoding="utf-8")
    _git(["add", ".gitignore"], repo)
    _git(["commit", "-m", "chore: ignore reports"], repo)
    _branch_with_passing_review(repo, "feat/step-breaks")
    main_before = _git(["rev-parse", "main"], repo)
    monkeypatch.setenv(lifecycle.ASSURANCE_STATE_DIR_ENV, str(tmp_path / "state"))
    monkeypatch.setattr(lifecycle, "CHECKOUT_ROOT", repo)  # the step runs for its own repository only

    release = threading.Event()

    def broken(*_a: object, **_k: object) -> list[str]:
        if failure == "hangs":
            release.wait(120)
        raise RuntimeError("the backup disk is gone")

    monkeypatch.setattr(lifecycle, "merge_end_owner_lines", broken)
    monkeypatch.setattr(lifecycle, "MERGE_END_CEILING_S", 1.0)

    try:
        assert _merge(repo, "feat/step-breaks") == 0
    finally:
        release.set()

    out = capsys.readouterr().out
    assert "OWNER ACTION: the merge-end step" in out
    assert "completed successfully" in out
    main_after = _git(["rev-parse", "main"], repo)
    assert main_after != main_before
    assert _git(["log", "-1", "--format=%s", "main"], repo).startswith("Merge branch 'feat/step-breaks' into main")
    assert (repo / "feature.py").read_text(encoding="utf-8") == "value = 1\n"
    assert _git(["branch", "--list", "feat/step-breaks"], repo) == ""  # teardown still ran after the broken step


# ------------------------------------------------------------------------------------------------- hooks wiring check


def test_sound_hooks_wiring_reports_nothing(tmp_path: Path) -> None:
    assert lifecycle.check_hooks_wiring(_repo(tmp_path)) == []


def test_a_primary_that_runs_hooks_from_elsewhere_is_reported(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    _git(["config", "core.hooksPath", str(tmp_path / "other-hooks")], repo)
    problems = lifecycle.check_hooks_wiring(repo)
    assert len(problems) == 1 and "the primary checkout runs hooks from" in problems[0]

    _git(["config", "--unset", "core.hooksPath"], repo)
    assert any("no hooks folder set" in problem for problem in lifecycle.check_hooks_wiring(repo))


def test_an_uncommitted_edit_of_a_hook_file_is_reported(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    (repo / ".githooks" / "reference-transaction").write_text("#!/bin/sh\n# check removed\nexit 0\n", encoding="utf-8")
    problems = lifecycle.check_hooks_wiring(repo)
    assert len(problems) == 1 and "differ from main without a commit: .githooks/reference-transaction" in problems[0]


def test_a_worktree_whose_own_setting_beats_the_shared_one_is_reported(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    _git(["config", "extensions.worktreeConfig", "true"], repo)
    pinned_wt = tmp_path / "wt-pinned"
    stray_wt = tmp_path / "wt-stray"
    _git(["worktree", "add", "-b", "feat/pinned", str(pinned_wt)], repo)
    _git(["worktree", "add", "-b", "feat/stray", str(stray_wt)], repo)
    _git(["config", "--worktree", "core.hooksPath", str(repo / ".githooks")], pinned_wt)  # the app-created shape: same folder
    _git(["config", "--worktree", "core.hooksPath", str(tmp_path / "empty-hooks")], stray_wt)

    problems = lifecycle.check_hooks_wiring(repo)
    assert len(problems) == 1 and "worktree 'wt-stray' runs hooks from" in problems[0]
    assert lifecycle.check_hooks_wiring(stray_wt) == problems  # same answer wherever the merge runs

    _git(["config", "--worktree", "core.hooksPath", ".githooks"], stray_wt)  # relative: the worktree's own copy
    assert any("wt-stray" in problem for problem in lifecycle.check_hooks_wiring(repo))


# ------------------------------------------------------------------------------------------------------- fact freeze

# A stand-in for the owner's installed check, with the real one's interface: "rev <state> <commit>" and
# "worktree <state> <checkout>", exit 3 to refuse. It refuses a commit while <state>/refuse_rev exists and a
# checkout whose files under facts/ are modified, deleted or newly untracked.
STUB_CHECK = """#!/bin/sh
MODE="$1"; STATE="$2"; TARGET="$3"
case "$MODE" in
  rev) [ -f "$STATE/refuse_rev" ] && { echo "[career-fact-freeze] REFUSED: $TARGET matches no accepted state" >&2; exit 3; }; exit 0 ;;
  worktree) CHANGED=$(git -C "$TARGET" status --porcelain --untracked-files=all -- facts) || exit 3
            [ -n "$CHANGED" ] && { echo "[career-fact-freeze] REFUSED: $CHANGED" >&2; exit 3; }; exit 0 ;;
esac
exit 3
"""


def _install_freeze(repo: Path, state: Path) -> None:
    """Build the layout the owner's install command leaves: tracked source, state folder, hooks folder, marker."""
    (repo / "tools").mkdir(exist_ok=True)
    (repo / "tools" / "career_fact_freeze.sh").write_text(STUB_CHECK, encoding="utf-8")
    (repo / "facts").mkdir(exist_ok=True)
    (repo / "facts" / "ibm_role_episode_bundles.json").write_text('{"claims": 1}\n', encoding="utf-8")
    _git(["add", "-A"], repo)
    _git(["commit", "-m", "chore: freeze source and facts"], repo)
    (state / "hooks").mkdir(parents=True)
    (state / "hooks" / "reference-transaction").write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    (state / "freeze_check.sh").write_bytes((repo / "tools" / "career_fact_freeze.sh").read_bytes())
    (state / "paths").write_text("facts/*\n", encoding="utf-8")
    (state / "accepted").write_text("abc123 baseline\n", encoding="utf-8")
    _git(["config", "core.hooksPath", str(state / "hooks")], repo)
    (repo / ".git" / lifecycle.FACT_FREEZE_MARKER_NAME).write_text(f"{state}\n", encoding="utf-8")


def test_a_freeze_that_was_never_installed_reports_nothing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from tools.pr_governance_core import inspection

    monkeypatch.setattr(inspection, "career_fact_freeze_precheck", lambda *a, **k: pytest.fail("ran with no marker"))
    assert lifecycle.check_fact_freeze(_repo(tmp_path)) == []


def test_a_sound_installed_freeze_reports_nothing_and_its_hooks_folder_is_sound_wiring(tmp_path: Path) -> None:
    repo, state = _repo(tmp_path), tmp_path / "freeze-state"
    _install_freeze(repo, state)
    assert lifecycle.check_fact_freeze(repo) == []
    assert lifecycle.check_hooks_wiring(repo) == []  # the primary now runs the installed hooks outside the repo


def test_frozen_files_changed_in_the_primary_without_a_commit_are_reported_until_the_owner_lifts(tmp_path: Path) -> None:
    repo, state = _repo(tmp_path), tmp_path / "freeze-state"
    _install_freeze(repo, state)
    (repo / "facts" / "ibm_role_episode_bundles.json").write_text('{"claims": 2}\n', encoding="utf-8")  # edited
    (repo / "facts" / "zz_role_episode_bundles.json").write_text('{"claims": 3}\n', encoding="utf-8")  # newly untracked
    (repo / "README.md").write_text("# not frozen\n", encoding="utf-8")

    problems = lifecycle.check_fact_freeze(repo)
    assert len(problems) == 1
    assert "uncommitted changes to frozen files" in problems[0] and "ibm_role_episode_bundles.json" in problems[0]

    (state / "lifted").write_text("lifted by the owner\n", encoding="utf-8")
    assert lifecycle.check_fact_freeze(repo) == []


def test_a_main_that_matches_no_accepted_state_is_reported_without_any_hook_having_run(tmp_path: Path) -> None:
    repo, state = _repo(tmp_path), tmp_path / "freeze-state"
    _install_freeze(repo, state)
    (state / "refuse_rev").write_text("1\n", encoding="utf-8")  # as if an update of main had skipped the hook
    problems = lifecycle.check_fact_freeze(repo)
    assert len(problems) == 1 and "matches no accepted state" in problems[0]


def test_a_changed_or_missing_installed_check_is_reported(tmp_path: Path) -> None:
    repo, state = _repo(tmp_path), tmp_path / "freeze-state"
    _install_freeze(repo, state)
    (state / "freeze_check.sh").write_text("#!/bin/sh\nexit 0  # weakened\n", encoding="utf-8")
    assert any("installed check differs from main" in problem for problem in lifecycle.check_fact_freeze(repo))

    (state / "freeze_check.sh").unlink()
    assert any("is missing" in problem for problem in lifecycle.check_fact_freeze(repo))


def test_a_worktree_that_bypasses_the_installed_hooks_is_reported_by_both_checks(tmp_path: Path) -> None:
    repo, state = _repo(tmp_path), tmp_path / "freeze-state"
    _install_freeze(repo, state)
    _git(["config", "extensions.worktreeConfig", "true"], repo)
    stray_wt = tmp_path / "wt-stray"
    _git(["worktree", "add", "-b", "feat/stray", str(stray_wt)], repo)
    _git(["config", "--worktree", "core.hooksPath", str(tmp_path / "empty-hooks")], stray_wt)
    assert any("wt-stray" in problem and "skips the career fact freeze check" in problem for problem in lifecycle.check_fact_freeze(repo))
    assert any("wt-stray" in problem for problem in lifecycle.check_hooks_wiring(repo))


def test_a_freeze_problem_becomes_the_first_owner_line_and_nothing_is_undone(tmp_path: Path) -> None:
    repo, state = _repo(tmp_path), tmp_path / "freeze-state"
    _install_freeze(repo, state)
    (repo / "facts" / "ibm_role_episode_bundles.json").write_text('{"claims": 2}\n', encoding="utf-8")
    head = _git(["rev-parse", "main"], repo)
    source = _ledger(tmp_path / "l.sqlite")
    lines = lifecycle.run_merge_end_step(repo, state_dir=tmp_path / "state", ledger_sources={"l": source}, today=TODAY, run_receipts_dir=_fresh_receipts(tmp_path))
    assert len(lines) == 1
    assert lines[0].startswith("OWNER ACTION: freeze or hooks wiring is wrong: the primary checkout has uncommitted changes to frozen files")
    assert _git(["rev-parse", "main"], repo) == head
    assert (repo / "facts" / "ibm_role_episode_bundles.json").read_text(encoding="utf-8") == '{"claims": 2}\n'


# ------------------------------------------------------------------------- one folder, one repository; honest manifests


def test_owner_run_receipt_completeness_is_read_from_the_rows_not_the_status_word() -> None:
    def doc(status: str, rows: list[tuple[str, str | None]]) -> dict:
        checks = [{"id": str(n), "ran": ran, "result": result} for n, (ran, result) in enumerate(rows)]
        tally = {"run": sum(r == "RUN" for r, _ in rows), "not_run": sum(r == "NOT_RUN" for r, _ in rows), "not_checked": sum(r == "NOT_CHECKED" for r, _ in rows)}
        return {"status": status, "tally": tally, "checks": checks}

    assert lifecycle.owner_run_receipt_is_complete(doc("PASS", [("RUN", "PASS")] * 3))
    assert lifecycle.owner_run_receipt_is_complete(doc("FAIL", [("RUN", "PASS"), ("RUN", "FAIL")]))
    # The receipt of a real state run whose secrets scan failed and whose graph database was missing.
    assert not lifecycle.owner_run_receipt_is_complete(doc("FAIL", [("RUN", "FAIL"), ("NOT_RUN", None), ("NOT_RUN", None)]))
    assert not lifecycle.owner_run_receipt_is_complete(doc("FAIL", [("RUN", "PASS"), ("RUN", "PASS"), ("RUN", "TIMEOUT")]))
    assert not lifecycle.owner_run_receipt_is_complete(doc("INCOMPLETE", [("RUN", "PASS")] * 3))
    assert not lifecycle.owner_run_receipt_is_complete({"status": "PASS"})
    assert not lifecycle.owner_run_receipt_is_complete({"status": "PASS", "tally": {"run": 1, "not_run": 0, "not_checked": 0}, "checks": []})
    assert not lifecycle.owner_run_receipt_is_complete(["PASS"])


def test_the_assurance_run_itself_calls_such_a_run_fail_so_the_rows_are_what_must_be_read() -> None:
    from tools import assurance_run

    rows = [
        {"id": "secrets_scan", "ran": assurance_run.RAN_RUN, "result": "FAIL"},
        {"id": "explorer_gate", "ran": assurance_run.RAN_NOT_RUN, "result": None},
        {"id": "graph_audit", "ran": assurance_run.RAN_NOT_RUN, "result": None},
    ]
    receipt = {"status": assurance_run.overall_status(rows), "tally": assurance_run._tally(rows), "checks": rows}
    assert receipt["status"] == "FAIL"
    assert not lifecycle.owner_run_receipt_is_complete(receipt)


def test_another_repositorys_merge_does_nothing_even_when_the_state_folder_is_named_by_the_variable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    other = _repo(tmp_path, "other")
    state = tmp_path / "state"
    monkeypatch.setenv(lifecycle.ASSURANCE_STATE_DIR_ENV, str(state))
    assert lifecycle.run_merge_end_step(other) == []
    assert not state.exists() and capsys.readouterr().out == ""


def test_a_day_backed_up_for_another_repository_is_backed_up_again_for_this_one(tmp_path: Path) -> None:
    other, mine = _repo(tmp_path, "other"), _repo(tmp_path, "mine")
    state = tmp_path / "state"
    shared = _ledger(tmp_path / "global" / "global_hitl_decisions.sqlite", rows=5)
    own = _ledger(mine / "artifacts" / "learning" / "learning_ledger.sqlite", rows=9)

    first = lifecycle.run_daily_ledger_backup(other, state, ledger_sources={"global_hitl_decisions": shared}, today=TODAY)
    assert first["status"] == "ok" and first["repo_root"] == str(other.resolve())

    second = lifecycle.run_daily_ledger_backup(
        mine, state, ledger_sources={"learning_ledger": own, "global_hitl_decisions": shared}, today=TODAY
    )
    assert second["status"] == "ok" and second["repo_root"] == str(mine.resolve())
    assert _counts(state / "backups" / TODAY.isoformat() / "learning_ledger.sqlite") == {"decisions": 9, "notes": 3}
    again = lifecycle.run_daily_ledger_backup(mine, state, ledger_sources={"learning_ledger": own, "global_hitl_decisions": shared}, today=TODAY)
    assert again["status"] == "already_done"


def test_a_backup_holding_none_of_this_repositorys_own_ledgers_is_a_failure(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    state = tmp_path / "state"
    shared = _ledger(tmp_path / "global" / "global_hitl_decisions.sqlite", rows=5)
    sources = {
        "hitl_decisions": repo / "artifacts" / "governance" / "hitl_decisions.sqlite",
        "learning_ledger": repo / "artifacts" / "learning" / "learning_ledger.sqlite",
        "global_hitl_decisions": shared,
    }
    manifest = lifecycle.run_daily_ledger_backup(repo, state, ledger_sources=sources, today=TODAY)
    assert manifest["status"] == "failed"
    assert manifest["problems"] == ["none of this repository's own ledgers was found (hitl_decisions, learning_ledger)"]
    assert lifecycle.latest_verified_backup_day(state / "backups") is None
    lines = lifecycle.merge_end_owner_lines(repo, state, ledger_sources=sources, today=TODAY, run_receipts_dir=_fresh_receipts(tmp_path))
    assert len(lines) == 1 and "none of this repository's own ledgers was found" in lines[0]

    _ledger(sources["learning_ledger"], rows=4)
    assert lifecycle.run_daily_ledger_backup(repo, state, ledger_sources=sources, today=TODAY)["status"] == "ok"


def test_an_uncommitted_label_file_with_accents_or_spaces_in_its_name_is_copied(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    (repo / "evals").mkdir()
    names = ["evals/étiquettes_human_labels.json", "evals/second pass human labels.json", "evals/plain_human_labels.json"]
    for rel in names:
        (repo / rel).write_text('{"labels": 1}\n', encoding="utf-8")
    source = _ledger(tmp_path / "l.sqlite")
    state = tmp_path / "state"

    manifest = lifecycle.run_daily_ledger_backup(repo, state, ledger_sources={"l": source}, today=TODAY)

    assert manifest["status"] == "ok" and manifest["uncommitted_label_files"] == sorted(names)
    for rel in names:
        assert (state / "backups" / TODAY.isoformat() / "label_files" / rel).read_text(encoding="utf-8") == '{"labels": 1}\n'


def test_a_renamed_label_file_is_copied_under_its_new_name_only(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    (repo / "evals").mkdir()
    (repo / "evals" / "old_human_labels.json").write_text('{"labels": [1, 2, 3, 4, 5, 6, 7, 8]}\n', encoding="utf-8")
    _git(["add", "-A"], repo)
    _git(["commit", "-m", "chore: labels"], repo)
    _git(["mv", "evals/old_human_labels.json", "evals/new_human_labels.json"], repo)
    assert lifecycle._uncommitted_human_label_files(repo, time.monotonic() + 30) == ["evals/new_human_labels.json"]


# ------------------------------------------------------------------- worktrees that run their own copy of the hooks


def test_a_worktree_with_no_setting_of_its_own_whose_branch_dropped_a_hook_is_reported(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    same_wt, dropped_wt, edited_wt = tmp_path / "wt-same", tmp_path / "wt-dropped", tmp_path / "wt-edited"
    for path, branch in ((same_wt, "feat/same"), (dropped_wt, "feat/dropped"), (edited_wt, "feat/edited")):
        _git(["worktree", "add", "-b", branch, str(path)], repo)
    assert lifecycle.check_hooks_wiring(repo) == []  # every worktree's own copy is main's

    _git(["rm", "-q", ".githooks/reference-transaction"], dropped_wt)
    _git(["commit", "-m", "chore: drop the hook on a side branch"], dropped_wt)
    (edited_wt / ".githooks" / "reference-transaction").write_text("#!/bin/sh\n# checks removed, not committed\nexit 0\n", encoding="utf-8")

    problems = lifecycle.check_hooks_wiring(repo)
    assert len(problems) == 2
    assert all("runs its own copy of the hooks (.githooks)" in problem and ".githooks/reference-transaction" in problem for problem in problems)
    assert "worktree 'wt-dropped'" in problems[0] and "worktree 'wt-edited'" in problems[1]
    assert lifecycle.check_hooks_wiring(same_wt) == problems  # same answer wherever the merge runs

    # An absolute shared folder is one folder for every worktree, so nothing differs per worktree any more.
    _git(["config", "core.hooksPath", str(repo / ".githooks")], repo)
    assert lifecycle.check_hooks_wiring(repo) == []


def test_a_worktree_whose_folder_is_gone_is_not_reported(tmp_path: Path) -> None:
    import shutil as _shutil

    repo = _repo(tmp_path)
    gone = tmp_path / "wt-gone"
    _git(["worktree", "add", "-b", "feat/gone", str(gone)], repo)
    _shutil.rmtree(gone)
    assert lifecycle.check_hooks_wiring(repo) == []


@pytest.mark.parametrize("loss", ["gone", "zero_bytes", "recreated_empty", "mostly_deleted"])
def test_a_lost_or_emptied_ledger_fails_the_day_and_keeps_the_old_backups(tmp_path: Path, loss: str) -> None:
    repo = _repo(tmp_path)
    ledger = _ledger(repo / "a.sqlite", wal=False)
    other = _ledger(repo / "b.sqlite", wal=False)
    state, sources = tmp_path / "state", {"a": ledger, "b": other}
    first = TODAY - dt.timedelta(days=20)
    assert lifecycle.run_daily_ledger_backup(repo, state, ledger_sources=sources, today=first)["status"] == "ok"
    ledger.unlink()
    if loss == "zero_bytes":
        ledger.touch()
    elif loss == "recreated_empty":
        _ledger(ledger, rows=0, wal=False)
    elif loss == "mostly_deleted":
        _ledger(ledger, rows=5, wal=False)
    for offset in (0, 1):  # the loss is not taken as the new normal a day later
        manifest = lifecycle.run_daily_ledger_backup(repo, state, ledger_sources=sources, today=TODAY + dt.timedelta(days=offset))
        assert manifest["status"] == "failed"
        assert any(problem.startswith("a ") for problem in manifest["problems"]), manifest["problems"]
        assert not any(problem.startswith("b ") for problem in manifest["problems"])
    old_day = state / lifecycle.ASSURANCE_BACKUPS_DIRNAME / first.isoformat()
    assert old_day.is_dir()
    old_day.rename(old_day.with_name(f"{old_day.name}-accepted"))
    assert lifecycle.run_daily_ledger_backup(repo, state, ledger_sources=sources, today=TODAY)["status"] == "ok"


def test_a_partial_copy_another_merge_is_still_writing_is_left_alone(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    ledger = _ledger(repo / "a.sqlite", wal=False)
    day = tmp_path / "state" / lifecycle.ASSURANCE_BACKUPS_DIRNAME / TODAY.isoformat()
    day.mkdir(parents=True)
    young, dead = day / "a.sqlite.1-1.partial", day / "a.sqlite.2-2.partial"
    young.write_bytes(b"x")
    dead.write_bytes(b"x")
    os.utime(dead, (1, 1))
    assert lifecycle.run_daily_ledger_backup(repo, tmp_path / "state", ledger_sources={"a": ledger}, today=TODAY)["status"] == "ok"
    assert young.exists() and not dead.exists()
