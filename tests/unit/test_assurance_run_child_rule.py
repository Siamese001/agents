"""The child rule stops real children on this machine, and the owner-started run reports honestly under it.

Every child here is a real process under the real macOS sandbox. Each run judges a small throwaway repository made
in `tmp_path`; no real ledger, lock, receipts folder or checkout is written.
"""
from __future__ import annotations

import json
import os
import signal
import socket
import sqlite3
import subprocess
import sys
import textwrap
import time
import uuid
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from tools import assurance_run as ar  # noqa: E402
from tools import bounded_child_rule as rule  # noqa: E402

PY = sys.executable

pytestmark = pytest.mark.skipif(sys.platform != "darwin", reason="the child rule is the macOS sandbox")


@pytest.fixture(autouse=True)
def _fresh_rule_proof(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """Each test proves the rule again, and the readiness lease folder is a temp folder, never the real one."""
    monkeypatch.setattr(rule, "_PROVEN", set())
    monkeypatch.setenv("AG_HOST_GATE_DIR", str(tmp_path / "host_gate"))
    monkeypatch.delenv("AG_DEADLINE_EPOCH", raising=False)


@pytest.fixture()
def ruled(tmp_path: Path) -> Path:
    """A write root, after checking the sandbox can be applied here (it cannot be nested inside another sandbox)."""
    root = tmp_path / "run"
    root.mkdir()
    try:
        rule.run_ruled([PY, "-c", "pass"], profile="no_network", timeout=120, cwd=tmp_path)
    except rule.ChildRuleUnavailable as exc:
        if "sandbox_apply" in str(exc):
            pytest.skip(reason=f"this test process is already inside a sandbox, which cannot be nested: {exc}")
        raise
    return root


# ---------------------------------------------------------------------------------------------------------------
# The rule itself, with real children
# ---------------------------------------------------------------------------------------------------------------

_CONNECT = "import socket, sys; socket.create_connection(('127.0.0.1', int(sys.argv[1])), 5).close(); print('connected')"


def test_child_that_opens_a_socket_is_stopped_and_named(ruled: Path, tmp_path: Path) -> None:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as server:
        server.bind(("127.0.0.1", 0))
        server.listen(4)
        port = str(server.getsockname()[1])
        free = subprocess.run([PY, "-c", _CONNECT, port], capture_output=True, text=True, shell=False, timeout=120)
        assert free.returncode == 0 and "connected" in free.stdout  # without the rule the same child gets through

        done = rule.run_ruled([PY, "-c", _CONNECT, port], profile="no_network", timeout=120, cwd=tmp_path)
    assert done.returncode != 0
    assert "connected" not in done.stdout
    evidence = rule.denial_evidence(done)
    assert evidence and "Operation not permitted" in evidence[-1]
    assert done.args[:2] == [PY, "-c"]  # the result names the child that was stopped


def test_name_lookup_is_refused_too(ruled: Path, tmp_path: Path) -> None:
    code = "import socket; socket.getaddrinfo('localhost.example.invalid', 80)"
    done = rule.run_ruled([PY, "-c", code], profile="no_network", timeout=120, cwd=tmp_path)
    assert done.returncode != 0 and rule.denial_evidence(done)


def test_child_that_writes_into_the_repository_is_stopped(ruled: Path, tmp_path: Path) -> None:
    target = REPO_ROOT / f"zz_child_rule_planted_{uuid.uuid4().hex}.txt"
    code = "import sys; open(sys.argv[1], 'w', encoding='utf-8').write('planted'); print('written')"
    try:
        done = rule.run_ruled(
            [PY, "-c", code, str(target)], profile="no_network_no_outside_writes", timeout=120, cwd=tmp_path, write_root=ruled
        )
        assert done.returncode != 0 and "written" not in done.stdout
        assert not target.exists()
        assert any(str(target) in line for line in rule.denial_evidence(done))  # the refusal names the path
        inside = rule.run_ruled(
            [PY, "-c", code, str(ruled / "ok.txt")], profile="no_network_no_outside_writes", timeout=120, cwd=tmp_path,
            write_root=ruled,
        )
        assert inside.returncode == 0 and (ruled / "ok.txt").read_text(encoding="utf-8") == "planted"
    finally:
        target.unlink(missing_ok=True)


def test_child_that_writes_a_ledger_outside_write_root_is_stopped(ruled: Path, tmp_path: Path) -> None:
    ledger = tmp_path / "ledgers" / "hitl_decisions.sqlite"
    ledger.parent.mkdir()
    with sqlite3.connect(ledger) as conn:
        conn.execute("create table decisions(id integer primary key, answer text)")
        conn.execute("insert into decisions(answer) values ('owner said yes')")
    code = (
        "import sqlite3, sys; c = sqlite3.connect(sys.argv[1], timeout=2); "
        "c.execute(\"insert into decisions(answer) values ('forged')\"); c.commit(); print('ledger written')"
    )
    done = rule.run_ruled(
        [PY, "-c", code, str(ledger)], profile="no_network_no_outside_writes", timeout=120, cwd=tmp_path, write_root=ruled
    )
    assert done.returncode != 0 and "ledger written" not in done.stdout
    assert rule.denial_evidence(done)
    with sqlite3.connect(ledger) as conn:
        assert conn.execute("select answer from decisions").fetchall() == [("owner said yes",)]

    own = ruled / "own_ledger.sqlite"
    ok = rule.run_ruled(
        [PY, "-c", "import sqlite3, sys; c = sqlite3.connect(sys.argv[1]); c.execute('create table t(x)'); c.commit()", str(own)],
        profile="no_network_no_outside_writes", timeout=120, cwd=tmp_path, write_root=ruled,
    )
    assert ok.returncode == 0 and own.is_file()


def test_temp_files_land_inside_write_root_and_the_system_temp_folder_is_closed(ruled: Path, tmp_path: Path) -> None:
    import tempfile

    system_tmp = Path(os.path.realpath(tempfile.gettempdir())) / f"zz_child_rule_{uuid.uuid4().hex}.txt"
    code = (
        "import sys, tempfile\n"
        "with tempfile.NamedTemporaryFile('w', delete=False) as fh:\n    fh.write('x')\n    print(fh.name)\n"
        "try:\n    open(sys.argv[1], 'w').write('x')\n    print('SYSTEM_TMP_WRITTEN')\n"
        "except PermissionError:\n    print('SYSTEM_TMP_REFUSED')\n"
    )
    try:
        done = rule.run_ruled(
            [PY, "-c", code, str(system_tmp)], profile="no_network_no_outside_writes", timeout=120, cwd=tmp_path, write_root=ruled
        )
        assert done.returncode == 0, done.stderr
        made = Path(done.stdout.splitlines()[0])
        assert os.path.realpath(made).startswith(os.path.realpath(ruled) + os.sep)
        assert "SYSTEM_TMP_REFUSED" in done.stdout and not system_tmp.exists()
    finally:
        system_tmp.unlink(missing_ok=True)


def test_pinned_child_cannot_read_a_denied_source_folder(ruled: Path, tmp_path: Path) -> None:
    live = tmp_path / "live" / "tools"
    live.mkdir(parents=True)
    (live / "mod.py").write_text("SECRET = 1\n", encoding="utf-8")
    code = "import sys; print(open(sys.argv[1], encoding='utf-8').read())"
    open_read = rule.run_ruled(
        [PY, "-c", code, str(live / "mod.py")], profile="no_network_no_outside_writes", timeout=120, cwd=tmp_path, write_root=ruled
    )
    assert open_read.returncode == 0 and "SECRET" in open_read.stdout
    denied = rule.run_ruled_pinned(
        [PY, "-c", code, str(live / "mod.py")], timeout=120, cwd=tmp_path, write_root=ruled, deny_read_roots=[live]
    )
    assert denied.returncode != 0 and "SECRET" not in denied.stdout and rule.denial_evidence(denied)


def test_missing_sandbox_tool_means_unavailable_and_the_child_never_runs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    marker = tmp_path / "child_ran.txt"
    monkeypatch.setattr(rule, "SANDBOX_EXEC", str(tmp_path / "no_such_sandbox_exec"))
    with pytest.raises(rule.ChildRuleUnavailable, match="not found"):
        rule.run_ruled(
            [PY, "-c", "import sys; open(sys.argv[1], 'w').write('ran')", str(marker)], profile="no_network", timeout=60,
            cwd=tmp_path,
        )
    assert not marker.exists()


@pytest.mark.parametrize("profile", ["no_network", "no_network_no_outside_writes"])
def test_sandbox_tool_that_no_longer_enforces_is_caught_by_the_canary(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, profile: str
) -> None:
    """A deprecated-out tool that only runs the command would let every child through: the canary must notice."""
    stub = tmp_path / "sandbox-exec"
    stub.write_text('#!/bin/sh\nshift 2\nexec "$@"\n', encoding="utf-8")
    stub.chmod(0o755)
    marker = tmp_path / "child_ran.txt"
    monkeypatch.setattr(rule, "SANDBOX_EXEC", str(stub))
    with pytest.raises(rule.ChildRuleUnavailable, match="not in force"):
        rule.run_ruled(
            [PY, "-c", "import sys; open(sys.argv[1], 'w').write('ran')", str(marker)], profile=profile, timeout=60,
            cwd=tmp_path, write_root=tmp_path / "run",
        )
    assert not marker.exists()


def test_bad_profile_requests_are_refused_before_any_child(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="unknown child rule profile"):
        rule.run_ruled([PY, "-c", "pass"], profile="anything_goes", timeout=10, cwd=tmp_path)
    with pytest.raises(ValueError, match="needs write_root"):
        rule.run_ruled([PY, "-c", "pass"], profile="no_network_no_outside_writes", timeout=10, cwd=tmp_path)


def test_a_child_past_its_time_limit_is_killed_with_exit_124(ruled: Path, tmp_path: Path) -> None:
    started = time.monotonic()
    done = rule.run_ruled([PY, "-c", "import time; time.sleep(120)"], profile="no_network", timeout=3, cwd=tmp_path)
    assert done.returncode == rule.TIMEOUT_RC == 124
    assert done.timed_out is True  # type: ignore[attr-defined]
    assert time.monotonic() - started < 60


# ---------------------------------------------------------------------------------------------------------------
# A throwaway repository the run can pin
# ---------------------------------------------------------------------------------------------------------------

_OK_SCRIPT = "print('ok')\n"
# The stand-in audit passes only when it sees the copied graph database, and any live label pool, in its own checkout.
_AUDIT_SCRIPT = (
    "import os, sys\n"
    "db = 'resume_graph_engine/artifacts/apps_rg/fact_inventory/augmented_skills_graph.sqlite'\n"
    "pool = os.environ.get('EXPECT_POOL')\n"
    "sys.exit(0 if os.path.isfile(db) and (not pool or os.path.isfile(pool)) else 1)\n"
)
_PLANTED = {
    "socket": "import os, socket\nsocket.create_connection(('127.0.0.1', int(os.environ['PLANT_PORT'])), 5)\nprint('connected')\n",
    "repository": "import os\nopen(os.environ['PLANT_TARGET'], 'w', encoding='utf-8').write('planted')\nprint('written')\n",
    "ledger": (
        "import os, sqlite3\nc = sqlite3.connect(os.environ['PLANT_TARGET'], timeout=2)\n"
        "c.execute(\"insert into decisions(answer) values ('forged')\")\nc.commit()\nprint('ledger written')\n"
    ),
}
_TEST_A = "def test_a():\n    assert True\n"
_TEST_B = textwrap.dedent(
    """
    import os, time
    def test_b():
        if os.environ.get("ASSURANCE_TEST_HANG"):
            time.sleep(300)
        assert True
    """
)
_TEST_C = textwrap.dedent(
    """
    import os, pytest
    def test_live_source_cannot_be_read():
        with pytest.raises(PermissionError):
            open(os.environ["ASSURANCE_LIVE_FILE"], encoding="utf-8").read()
    def test_c_planted_failure():
        assert 1 == 2
    """
)


def _git(repo: Path, *args: str) -> str:
    proc = subprocess.run(
        ["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@example.invalid", "-c", "commit.gpgsign=false",
         "-c", "core.hooksPath=/dev/null", *args],
        capture_output=True, text=True, shell=False, timeout=60, check=False,
    )
    assert proc.returncode == 0, proc.stderr
    return proc.stdout.strip()


def _make_repo(tmp_path: Path, *, secrets_script: str = _OK_SCRIPT) -> Path:
    repo = tmp_path / "repo"
    files = {
        "tools/__init__.py": "",
        "tools/lint_secrets.py": secrets_script,
        "tools/verify_graph_explorer_gate.py": _OK_SCRIPT,
        "tools/run_graph_hygiene_full_audit.py": _AUDIT_SCRIPT,
        "agents/__init__.py": "",
        "resume_graph_engine/src/apps_rg/__init__.py": "",
        "outreach_engine/src/outreach_engine/__init__.py": "",
        "tests/test_a.py": _TEST_A,
        "tests/test_b.py": _TEST_B,
        "tests/test_c.py": _TEST_C,
    }
    for rel, text in files.items():
        path = repo / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    subprocess.run(["git", "init", "--quiet", "-b", "main", str(repo)], check=True, shell=False, timeout=60)
    _git(repo, "add", "-A")
    _git(repo, "commit", "--quiet", "-m", "fixture")
    return repo


def _graph_db(tmp_path: Path) -> Path:
    db = tmp_path / "live_graph.sqlite"
    with sqlite3.connect(db) as conn:
        conn.execute("create table nodes(id text)")
        conn.execute("insert into nodes values ('n1')")
    return db


def _state_args(repo: Path, receipts: Path, db: Path) -> list[str]:
    return ["--repo-root", str(repo), "--receipts-dir", str(receipts), "--graph-db", str(db)]


def _latest(receipts: Path, folder: str) -> dict:
    files = sorted((receipts / folder).glob("*.json"), key=lambda p: p.stat().st_mtime)
    return json.loads(files[-1].read_text(encoding="utf-8"))


# ---------------------------------------------------------------------------------------------------------------
# State run
# ---------------------------------------------------------------------------------------------------------------


def test_state_run_judges_the_pinned_commit_and_reports_every_check(
    ruled: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo, db, receipts = _make_repo(tmp_path), _graph_db(tmp_path), tmp_path / "receipts"
    # An uncommitted edit that would fail the scan: the run judges the commit, so it must not see it.
    (repo / "tools/lint_secrets.py").write_text("raise SystemExit(1)\n", encoding="utf-8")
    # A live input no commit holds: the graph audit gets a copy, and the receipt names it.
    pool = repo / "data" / "qrels" / "candidate_pool.v1.json"
    pool.parent.mkdir(parents=True)
    pool.write_text("{}\n", encoding="utf-8")

    monkeypatch.setenv("EXPECT_POOL", "data/qrels/candidate_pool.v1.json")

    rc = ar.main(_state_args(repo, receipts, db))

    doc = _latest(receipts, "state_runs")
    assert rc == 0 and doc["status"] == "PASS", doc["checks"]
    rows = {row["id"]: row for row in doc["checks"]}
    assert list(rows) == ["secrets_scan", "explorer_gate", "graph_audit"]
    assert all(row["ran"] == "RUN" and row["result"] == "PASS" for row in rows.values())
    assert doc["tally"] == {"run": 3, "not_run": 0, "not_checked": 0}
    assert rows["secrets_scan"]["commit_bound"] is True and rows["secrets_scan"]["reads_live_state"] is False
    for live in ("explorer_gate", "graph_audit"):
        assert rows[live]["reads_live_state"] is True
        assert any(str(db) in item for item in rows[live]["live_inputs"])
    assert doc["live_state_inputs"]["graph_database"]["sha256"] == ar._sha256_file(db)
    assert [item["path"] for item in doc["live_state_inputs"]["untracked_files"]] == [str(pool)]
    assert any(str(pool) in item for item in rows["graph_audit"]["live_inputs"])
    assert not any(str(pool) in item for item in rows["explorer_gate"]["live_inputs"])
    assert doc["commit"]["sha"] == _git(repo, "rev-parse", "HEAD")
    assert doc["hard_ceiling_s"] == 1020.0 and doc["duration_s"] < 1020.0
    assert doc["launch"]["model_calls_in_this_script"] == 0 and doc["launch"]["ancestors"]
    assert json.loads((receipts / "latest_state_run.json").read_text(encoding="utf-8"))["run_id"] == doc["run_id"]
    assert not (receipts / "work").exists()  # the pinned copy and temp files are removed
    assert not (repo / ".local").exists()  # nothing was written into the live checkout


@pytest.mark.parametrize("kind", ["socket", "repository", "ledger"])
def test_planted_child_is_stopped_and_the_run_ends_blocked_naming_it(
    ruled: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, kind: str
) -> None:
    repo, db, receipts = _make_repo(tmp_path, secrets_script=_PLANTED[kind]), _graph_db(tmp_path), tmp_path / "receipts"
    ledger = tmp_path / "ledgers" / "hitl_decisions.sqlite"
    ledger.parent.mkdir()
    with sqlite3.connect(ledger) as conn:
        conn.execute("create table decisions(id integer primary key, answer text)")
        conn.execute("insert into decisions(answer) values ('owner said yes')")
    repo_target = repo / "planted_into_repository.txt"
    monkeypatch.setenv("PLANT_TARGET", str(ledger if kind == "ledger" else repo_target))
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as server:
        server.bind(("127.0.0.1", 0))
        server.listen(4)
        server.settimeout(0.2)
        monkeypatch.setenv("PLANT_PORT", str(server.getsockname()[1]))

        rc = ar.main(_state_args(repo, receipts, db))

        with pytest.raises(TimeoutError):
            server.accept()  # nothing reached the listener
    doc = _latest(receipts, "state_runs")
    assert rc == 2 and doc["status"] == "BLOCKED"
    row = doc["checks"][0]
    assert row["id"] == "secrets_scan" and row["ran"] == "RUN" and row["result"] == "BLOCKED"
    assert "child 'secrets_scan'" in row["reason"] and "lint_secrets.py" in row["reason"] and row["denial_evidence"]
    assert not repo_target.exists()
    with sqlite3.connect(ledger) as conn:
        assert conn.execute("select answer from decisions").fetchall() == [("owner said yes",)]


def test_state_run_is_not_checked_never_pass_when_the_sandbox_tool_is_gone(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    marker = tmp_path / "child_ran.txt"
    script = f"open({str(marker)!r}, 'w').write('ran')\n"
    repo, db, receipts = _make_repo(tmp_path, secrets_script=script), _graph_db(tmp_path), tmp_path / "receipts"
    monkeypatch.setattr(rule, "SANDBOX_EXEC", str(tmp_path / "no_such_sandbox_exec"))

    rc = ar.main(_state_args(repo, receipts, db))

    doc = _latest(receipts, "state_runs")
    assert rc == 3 and doc["status"] == "NOT_CHECKED"
    assert [row["ran"] for row in doc["checks"]] == ["NOT_CHECKED"] * 3
    assert all(row["result"] is None and "was not run" in row["reason"] for row in doc["checks"])
    assert doc["tally"] == {"run": 0, "not_run": 0, "not_checked": 3}
    assert not marker.exists()
    assert not (receipts / "latest_state_run.json").exists()  # an unchecked run cannot refresh the "latest" pointer


def test_state_run_stands_aside_for_a_merge_and_for_a_readiness_gate(tmp_path: Path) -> None:
    repo, db, receipts = _make_repo(tmp_path), _graph_db(tmp_path), tmp_path / "receipts"
    git_dir = repo / ".git"
    meta = git_dir / ar.MERGE_META_NAME
    meta.write_text(json.dumps({"branch": "fix/something", "holder_pid": os.getppid()}), encoding="utf-8")

    rc = ar.main(_state_args(repo, receipts, db))

    doc = _latest(receipts, "state_runs")
    assert rc == 2 and doc["status"] == "BLOCKED"
    assert "governed merge of 'fix/something' is in flight" in doc["blocked_reason"]
    assert [row["ran"] for row in doc["checks"]] == ["NOT_RUN"] * 3
    assert not (receipts / "work").exists()  # nothing was started

    meta.write_text(json.dumps({"branch": "fix/something", "holder_pid": 2_000_000_000}), encoding="utf-8")
    assert ar.merge_activity(git_dir) is None  # a dead holder's record does not block
    gate = ar.host_gate_dir()
    gate.mkdir(parents=True)
    (gate / ar.READINESS_LEASE_META_NAME).write_text(
        json.dumps({"state": "held", "pid": os.getppid(), "name": "agents-readiness", "cwd": "/x"}), encoding="utf-8"
    )
    assert "readiness gate 'agents-readiness' is in flight" in str(ar.merge_activity(git_dir))
    (gate / ar.READINESS_LEASE_META_NAME).write_text(json.dumps({"state": "released", "pid": os.getppid()}), encoding="utf-8")
    assert ar.merge_activity(git_dir) is None


def test_second_run_is_blocked_by_the_runs_own_lock(tmp_path: Path) -> None:
    from tools.atomic_concurrency import exclusive_sentinel_lock

    repo, db, receipts = _make_repo(tmp_path), _graph_db(tmp_path), tmp_path / "receipts"
    with exclusive_sentinel_lock(receipts / ar.OWN_LOCK_NAME, timeout_sec=0.0, reentrant=False):
        rc = ar.main(_state_args(repo, receipts, db))
    doc = _latest(receipts, "state_runs")
    assert rc == 2 and doc["status"] == "BLOCKED" and "another assurance run holds" in doc["blocked_reason"]
    assert [row["ran"] for row in doc["checks"]] == ["NOT_RUN"] * 3


def test_the_runs_lock_is_not_a_lock_a_governed_merge_waits_on(tmp_path: Path) -> None:
    """Which locks a merge takes is read from the merge code itself; holding ours must not delay either of them."""
    from tools.atomic_concurrency import exclusive_sentinel_lock
    from tools.bounded_execution import HostGateLease
    from tools.pr_governance_core import merge_lock
    from tools.verify_main_readiness import HOST_GATE_LEASE_NAME, STAGE_SOURCE_ROOTS

    repo, receipts = _make_repo(tmp_path), tmp_path / "receipts"
    git_dir = repo / ".git"
    queue_lock = merge_lock.GovernedMergeQueueLock(branch="fix/x", repo_root=repo, non_blocking=True, changed_files=[])
    lease = HostGateLease(HOST_GATE_LEASE_NAME, timeout_sec=0.0)
    ours = receipts / ar.OWN_LOCK_NAME

    # The names this script only ever reads are the ones the merge code really uses.
    assert (ar.MERGE_LOCK_NAME, ar.MERGE_META_NAME) == (merge_lock.LOCK_FILE_NAME, merge_lock.META_FILE_NAME)
    paths = ar.merge_lock_paths(git_dir.resolve())
    assert paths["governed_merge_lock"] == queue_lock.lock_file.resolve()
    assert paths["readiness_lease_lock"] == lease.lock_path
    assert ar.host_gate_dir() / ar.READINESS_LEASE_META_NAME == lease.meta_path
    assert ours.resolve() not in {p.resolve() for p in paths.values()}
    assert ar.STAGE_SOURCE_ROOTS == STAGE_SOURCE_ROOTS

    with exclusive_sentinel_lock(ours, timeout_sec=0.0, reentrant=False):
        started = time.monotonic()
        assert queue_lock.acquire() is True  # the merge lock is free while an assurance run holds its own
        try:
            with lease:
                assert lease.wait_seconds < 1.0
        finally:
            queue_lock.release()
        assert time.monotonic() - started < 30


def test_a_full_state_run_never_creates_or_opens_a_merge_lock(ruled: Path, tmp_path: Path) -> None:
    repo, db, receipts = _make_repo(tmp_path), _graph_db(tmp_path), tmp_path / "receipts"
    assert ar.main(_state_args(repo, receipts, db)) == 0
    doc = _latest(receipts, "state_runs")
    assert doc["locks"]["own_lock_is_a_merge_lock"] is False
    assert not (repo / ".git" / ar.MERGE_LOCK_NAME).exists()
    assert not ar.host_gate_dir().exists()  # the readiness lease folder was computed, never created
    assert Path(doc["locks"]["own_lock"]).parent == receipts.resolve()


def test_hard_ceilings_match_the_plan_and_no_check_starts_past_them(tmp_path: Path) -> None:
    assert (ar.STATE_RUN_CEILING_S, ar.SUITE_CEILING_S) == (1020.0, 10800.0)
    assert ar.PREP_CAP_S + ar.SECRETS_CAP_S + ar.EXPLORER_CAP_S + ar.GRAPH_AUDIT_CAP_S <= ar.STATE_RUN_CEILING_S
    calls: list[float] = []

    def runner(argv: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
        calls.append(float(kwargs["timeout"]))  # type: ignore[arg-type]
        return subprocess.CompletedProcess(argv, 0, "", "")

    common = {"clone": tmp_path, "work": tmp_path, "deny_read_roots": [], "reads_live_state": False, "runner": runner}
    late = ar.run_check("graph_audit", [PY, "x.py"], cap_s=660.0, deadline=time.time() + 5, **common)
    assert late["ran"] == "NOT_RUN" and "hard ceiling reached" in late["reason"] and calls == []
    near = ar.run_check("graph_audit", [PY, "x.py"], cap_s=660.0, deadline=time.time() + 100, **common)
    assert near["ran"] == "RUN" and 90 < calls[0] <= 100  # a check is cut at the ceiling, not at its own larger cap
    roomy = ar.run_check("secrets_scan", [PY, "x.py"], cap_s=120.0, deadline=time.time() + 1000, **common)
    assert roomy["ran"] == "RUN" and calls[1] == 120.0


def test_the_script_has_no_model_or_network_client_in_it() -> None:
    import ast

    banned = {"openai", "anthropic", "litellm", "ollama", "requests", "httpx", "urllib", "http", "google", "agents", "apps_rg"}
    for module in (ar, rule):
        tree = ast.parse(Path(module.__file__).read_text(encoding="utf-8"))
        roots = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                roots.update(alias.name.split(".")[0] for alias in node.names)
            elif isinstance(node, ast.ImportFrom) and node.module:
                roots.add(node.module.split(".")[0])
        assert not roots & banned, roots & banned


# ---------------------------------------------------------------------------------------------------------------
# Suite run
# ---------------------------------------------------------------------------------------------------------------


def _suite_args(repo: Path, receipts: Path, *extra: str) -> list[str]:
    return ["--suite", "--repo-root", str(repo), "--receipts-dir", str(receipts), "--shard-size", "1", "--workers", "1",
            "--skip-graph-build", *extra]


# The waits inside allow 420s for shard 1 and 180s for the stop. The 180s default would end the test before either did.
@pytest.mark.timeout(900)
def test_suite_interrupted_mid_run_resumes_from_the_next_shard(ruled: Path, tmp_path: Path) -> None:
    repo, receipts = _make_repo(tmp_path), tmp_path / "receipts"
    commit = _git(repo, "rev-parse", "HEAD")
    state = receipts.resolve() / "suite" / commit
    env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1", ASSURANCE_TEST_HANG="1",
               ASSURANCE_LIVE_FILE=str(repo / "tools" / "lint_secrets.py"))

    # Run 1: shard 1 finishes, shard 2 hangs, the owner presses Ctrl-C.
    proc = subprocess.Popen(
        [PY, str(REPO_ROOT / "tools" / "assurance_run.py"), *_suite_args(repo, receipts)], env=env, shell=False,
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
    )
    try:
        deadline = time.monotonic() + 420
        while not (state / "shard_0001.json").exists():
            assert proc.poll() is None and time.monotonic() < deadline, "shard 1 never finished"
            time.sleep(0.5)
        time.sleep(8)  # guardian: allow-long-sleep -- shard 2 must be inside its hanging test before the kill
        proc.send_signal(signal.SIGINT)
        out, _ = proc.communicate(timeout=180)
    finally:
        if proc.poll() is None:
            proc.kill()
    assert proc.returncode == 130, out
    first = json.loads((state / "receipt.json").read_text(encoding="utf-8"))
    assert first["status"] == "INCOMPLETE" and first["interrupted"] is True and first["completed_at_utc"] is None
    assert first["suite"]["next_shard"] == 2
    assert not (state / "shard_0002.json").exists()
    assert not (receipts / "latest_suite_run.json").exists()  # a truncated run carries no completion date

    # Run 2: resume, one more shard. It starts at shard 2, not at shard 1.
    os.environ["ASSURANCE_LIVE_FILE"] = env["ASSURANCE_LIVE_FILE"]
    try:
        rc = ar.main(_suite_args(repo, receipts, "--resume", "--max-shards", "1"))
        second = json.loads((state / "receipt.json").read_text(encoding="utf-8"))
        assert rc == 3 and second["status"] == "INCOMPLETE"
        assert second["suite"]["shards_carried_from_earlier_runs"] == [1]
        assert second["suite"]["shards_started_this_invocation"] == [2]
        assert second["suite"]["next_shard"] == 3 and second["completed_at_utc"] is None
        rows = {row["id"]: row for row in second["checks"]}
        assert rows["shard_0001"]["resumed"] is True and rows["shard_0002"]["result"] == "PASS"
        assert rows["shard_0003"]["ran"] == "NOT_RUN"
        assert second["suite"]["rate"]["files_run_this_invocation"] == 1
        assert second["suite"]["rate"]["wall_seconds_per_file"] > 0

        # Run 3: resume to the end. Every shard has run; the planted failing test fails the run.
        rc = ar.main(_suite_args(repo, receipts, "--resume"))
    finally:
        os.environ.pop("ASSURANCE_LIVE_FILE", None)
    third = json.loads((state / "receipt.json").read_text(encoding="utf-8"))
    assert rc == 1 and third["status"] == "FAIL"
    assert third["suite"]["shards_started_this_invocation"] == [3]
    assert third["tally"] == {"run": 3, "not_run": 0, "not_checked": 0} and third["completed_at_utc"]
    last = third["checks"][-1]
    assert last["result"] == "FAIL" and last["tests"] == 2 and last["failures"] == 1
    # Only the planted assertion failed: the test that tried to read the live source was refused, as it expects.
    assert [name.split("::")[-1] for name in last["failed_tests"]] == ["test_c_planted_failure"]
    assert json.loads((receipts / "latest_suite_run.json").read_text(encoding="utf-8"))["run_id"] == third["run_id"]


def _fake_run(tmp_path: Path, repo: Path, *extra: str) -> ar.Run:
    args = ar.build_parser().parse_args(_suite_args(repo, tmp_path / "receipts", *extra))
    return ar.Run(args, mode="suite", ceiling_s=ar.SUITE_CEILING_S)


def _probe_answer(run: ar.Run, where: str) -> str:
    paths = {name: f"{where}/{name}/__init__.py" for name in ar.PROBE_PACKAGES}
    return json.dumps({"direct": paths, "spawned": paths})


def test_shard_is_not_run_when_packages_would_load_from_outside_the_pinned_copy(tmp_path: Path) -> None:
    repo = _make_repo(tmp_path)
    run = _fake_run(tmp_path, repo)
    seen: list[list[str]] = []

    def runner(argv: list[str], **_kwargs: object) -> subprocess.CompletedProcess[str]:
        seen.append(argv)
        return subprocess.CompletedProcess(argv, 0, _probe_answer(run, str(repo)), "")  # the live checkout, not the clone

    doc = ar.run_suite(run, runner=runner)
    assert doc["status"] == "INCOMPLETE" and doc["completed_at_utc"] is None
    assert all(row["ran"] == "NOT_RUN" and "import probe" in row["reason"] for row in doc["checks"])
    assert not any("pytest" in argv for argv in seen)  # no test child was started
    assert not list((run.receipts_dir / "suite" / run.commit).glob("shard_*.json"))


def test_suite_past_its_ceiling_starts_no_shard_and_is_incomplete(tmp_path: Path) -> None:
    repo = _make_repo(tmp_path)
    run = _fake_run(tmp_path, repo)
    run.deadline = time.time() + 1  # the hard ceiling is effectively reached
    started: list[list[str]] = []

    def runner(argv: list[str], **_kwargs: object) -> subprocess.CompletedProcess[str]:
        started.append(argv)
        return subprocess.CompletedProcess(argv, 0, "", "")

    doc = ar.run_suite(run, runner=runner)
    assert started == []
    assert doc["status"] == "INCOMPLETE" and doc["completed_at_utc"] is None and doc["suite"]["next_shard"] == 1
    assert all(row["ran"] == "NOT_RUN" and "hard ceiling" in row["reason"] for row in doc["checks"])


def test_suite_is_not_checked_when_the_rule_is_unavailable_and_keeps_no_shard_result(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo, receipts = _make_repo(tmp_path), tmp_path / "receipts"
    monkeypatch.setattr(rule, "SANDBOX_EXEC", str(tmp_path / "no_such_sandbox_exec"))
    rc = ar.main(_suite_args(repo, receipts))
    doc = _latest(receipts, "suite_runs")
    assert rc == 3 and doc["status"] == "NOT_CHECKED" and doc["completed_at_utc"] is None
    assert [row["ran"] for row in doc["checks"]] == ["NOT_CHECKED"] * 3
    assert not list((receipts.resolve() / "suite" / doc["commit"]["sha"]).glob("shard_*.json"))
    assert not (receipts / "latest_suite_run.json").exists()


def test_fresh_suite_start_drops_earlier_shard_results_and_resume_needs_the_same_commit(tmp_path: Path) -> None:
    repo = _make_repo(tmp_path)
    run = _fake_run(tmp_path, repo)

    def runner(argv: list[str], **_kwargs: object) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(argv, 0, _probe_answer(run, os.path.realpath(run.clone)), "")

    first = ar.run_suite(run, runner=runner)
    state = run.receipts_dir / "suite" / run.commit
    assert first["tally"]["run"] == 3 and len(list(state.glob("shard_*.json"))) == 3
    shards = ar.make_shards(ar.list_test_files(run.clone), 1)
    assert sorted(ar.finished_shards(state, run.commit, shards)) == [1, 2, 3]
    assert ar.finished_shards(state, "0" * 40, shards) == {}  # another commit's results are never carried
    assert ar.finished_shards(state, run.commit, ar.make_shards(["tests/test_other.py"], 1)) == {}

    again = _fake_run(tmp_path, repo)  # no --resume: a fresh start
    calls: list[list[str]] = []

    def counting(argv: list[str], **_kwargs: object) -> subprocess.CompletedProcess[str]:
        calls.append(argv)
        return subprocess.CompletedProcess(argv, 0, _probe_answer(again, os.path.realpath(again.clone)), "")

    second = ar.run_suite(again, runner=counting)
    assert second["suite"]["resumed"] is False and second["suite"]["shards_carried_from_earlier_runs"] == []
    assert sum(1 for argv in calls if "pytest" in argv) == 3  # every shard ran again


def test_pinned_child_has_no_finder_or_path_that_resolves_to_a_live_checkout(tmp_path: Path) -> None:
    """The shared interpreter resolves this repository's packages to the primary checkout; a pinned child must not."""
    repo = _make_repo(tmp_path)
    run = _fake_run(tmp_path, repo)
    run.prepare_pinned_copy()
    live_root = os.path.realpath(ar.resolve_git_common_dir(REPO_ROOT).parent)
    ar.write_pinned_site(run.work, run.clone, [Path(live_root), REPO_ROOT, repo])
    code = (
        "import json, sys; print(json.dumps({'finders': [str(getattr(f, '__module__', '')) for f in sys.meta_path], "
        "'path': sys.path, 'tools': __import__('tools').__file__}))"
    )
    done = subprocess.run([PY, "-c", code], env=ar.pinned_env(run.clone), cwd=run.clone, capture_output=True, text=True,
                          shell=False, timeout=120)
    assert done.returncode == 0, done.stderr
    seen = json.loads(done.stdout.strip().splitlines()[-1])
    assert not [f for f in seen["finders"] if "__editable__" in f]
    prefix = os.path.realpath(sys.prefix)
    leaking = [
        entry for entry in seen["path"]
        if entry and not os.path.realpath(entry).startswith(prefix)
        and any(os.path.realpath(entry) == root or os.path.realpath(entry).startswith(root + os.sep)
                for root in (live_root, os.path.realpath(REPO_ROOT), os.path.realpath(repo)))
    ]
    assert leaking == []
    assert os.path.realpath(seen["tools"]).startswith(os.path.realpath(run.clone) + os.sep)
    assert any("site-packages" in entry for entry in seen["path"])  # installed libraries are still importable


def test_suite_with_shards_left_is_incomplete_even_when_a_shard_failed(tmp_path: Path) -> None:
    repo = _make_repo(tmp_path)
    run = _fake_run(tmp_path, repo, "--max-shards", "1")

    def runner(argv: list[str], **_kwargs: object) -> subprocess.CompletedProcess[str]:
        code = 1 if "pytest" in argv else 0
        return subprocess.CompletedProcess(argv, code, _probe_answer(run, os.path.realpath(run.clone)), "")

    doc = ar.run_suite(run, runner=runner)
    assert doc["status"] == "INCOMPLETE" and doc["completed_at_utc"] is None
    assert doc["suite"]["failed_so_far"] == ["shard_0001"] and doc["suite"]["next_shard"] == 2
    assert doc["tally"] == {"run": 1, "not_run": 2, "not_checked": 0}
    assert ar.EXIT_CODES[doc["status"]] == 3


# ---------------------------------------------------------------------------------------------------------------
# The secrets scan uses the pinned commit's own scanner
# ---------------------------------------------------------------------------------------------------------------


def test_the_secrets_scan_child_is_told_to_use_the_commits_own_scanner_and_no_other_check_is(tmp_path: Path) -> None:
    seen: dict[str, dict[str, str]] = {}

    def runner(argv: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
        seen[argv[1]] = dict(kwargs["env"])  # type: ignore[arg-type]
        return subprocess.CompletedProcess(argv, 0, "", "")

    common = {"clone": tmp_path, "work": tmp_path, "deny_read_roots": [], "reads_live_state": False, "runner": runner,
              "cap_s": 60.0, "deadline": time.time() + 1000}
    ar.run_check("secrets_scan", [PY, "secrets"], extra_env=ar.secrets_scan_env(), **common)
    ar.run_check("graph_audit", [PY, "graph"], **common)
    assert seen["secrets"][ar.SECRETS_STANDALONE_ENV] == "1"
    assert seen["graph"].get(ar.SECRETS_STANDALONE_ENV) == os.environ.get(ar.SECRETS_STANDALONE_ENV)
    assert seen["secrets"]["PYTHONPATH"] == seen["graph"]["PYTHONPATH"]  # nothing else about the child changes
    source = Path(ar.__file__).read_text(encoding="utf-8")
    assert source.count("extra_env=secrets_scan_env()") == 1 and '"secrets_scan", [py' in source


def test_with_that_setting_the_scanner_ignores_a_plugin_copy_whose_rules_were_emptied(tmp_path: Path) -> None:
    """The defect: the same commit passed or failed with whatever rules the machine's plugin file held."""
    stub = tmp_path / "stub-mcp"
    stub.mkdir()
    (stub / "security_purity_linters.py").write_text("SECRET_PATTERNS = ()\nFAST_TRIGGERS = ()\n", encoding="utf-8")
    code = "import tools.lint_secrets as m; print(m._BACKEND.__file__); print(len(m.SECRET_PATTERNS))"

    def backend(extra: dict[str, str]) -> list[str]:
        env = {**os.environ, "PYTHONDONTWRITEBYTECODE": "1", "CORE_GOVERNANCE_MCP_DIR": str(stub), **extra}
        env.pop(ar.SECRETS_STANDALONE_ENV, None) if not extra else None
        done = subprocess.run([PY, "-B", "-c", code], cwd=REPO_ROOT, env=env, capture_output=True, text=True, shell=False, timeout=120)
        assert done.returncode == 0, done.stderr
        return done.stdout.split()

    plugin_file, plugin_rules = backend({})
    assert plugin_file == str(stub / "security_purity_linters.py") and plugin_rules == "0"  # the live file decides
    pinned_file, pinned_rules = backend(ar.secrets_scan_env())
    assert pinned_file.endswith("tools/_standalone_security_purity.py") and int(pinned_rules) > 0
