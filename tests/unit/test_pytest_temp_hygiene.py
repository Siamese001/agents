"""Temp folders of killed pytest runs are released to pytest's own cleanup; anything possibly in use is not."""

from __future__ import annotations

import os
import signal
import subprocess
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from infrastructure.runtime import pytest_temp_hygiene as hygiene

_REPO_ROOT = Path(__file__).resolve().parents[2]
_LONG_AGO = time.time() - 10 * 60 * 60


def _dead_pid() -> int:
    child = subprocess.Popen([sys.executable, "-c", "pass"])
    child.wait(timeout=30)
    return child.pid


def _run_folder(root: Path, name: str, pid: object, *, when: float = _LONG_AGO) -> Path:
    folder = root / name
    (folder / "popen-gw0").mkdir(parents=True)
    (folder / "popen-gw0" / "big.bin").write_text("x", encoding="utf-8")
    (folder / ".lock").write_text(str(pid), encoding="utf-8")
    for path in (folder / ".lock", folder / "popen-gw0", folder):
        os.utime(path, (when, when))
    return folder


def test_only_the_lock_of_a_dead_quiet_run_is_released(tmp_path: Path) -> None:
    dead = _dead_pid()
    released = _run_folder(tmp_path, "pytest-1", dead)
    garbage = _run_folder(tmp_path, "garbage-12345678-1234-1234-1234-123456789abc", dead)
    kept = [
        _run_folder(tmp_path, "pytest-2", os.getpid()),
        _run_folder(tmp_path, "pytest-3", dead, when=time.time()),
        _run_folder(tmp_path, "pytest-4", "not a pid"),
        _run_folder(tmp_path, "pytest-5", ""),
        _run_folder(tmp_path, "pytest-6", -1),
        _run_folder(tmp_path, "someone-elses-folder", dead),
    ]

    assert set(hygiene.release_dead_run_locks(tmp_path)) == {released, garbage}

    assert not (released / ".lock").exists()
    assert (released / "popen-gw0" / "big.bin").exists(), "deleting the folder is pytest's job"
    assert all((folder / ".lock").exists() for folder in kept)


def test_a_worker_still_writing_keeps_its_dead_runs_lock(tmp_path: Path) -> None:
    folder = _run_folder(tmp_path, "pytest-1", _dead_pid())
    os.utime(folder / "popen-gw0", None)
    assert hygiene.release_dead_run_locks(tmp_path) == []


def test_symlinks_are_never_followed(tmp_path: Path) -> None:
    real_root = tmp_path / "real"
    target = _run_folder(real_root, "pytest-1", _dead_pid())
    linked_root = tmp_path / "root"
    linked_root.mkdir()
    (linked_root / "pytest-1").symlink_to(target)
    (tmp_path / "root_link").symlink_to(real_root)

    assert hygiene.release_dead_run_locks(linked_root) == []
    assert hygiene.release_dead_run_locks(tmp_path / "root_link") == []
    assert (target / ".lock").exists()


def test_a_backlog_is_spread_over_runs_oldest_first(tmp_path: Path) -> None:
    dead = _dead_pid()
    folders = [_run_folder(tmp_path, f"pytest-{n}", dead, when=_LONG_AGO + n) for n in range(5)]
    assert hygiene.release_dead_run_locks(tmp_path) == folders[: hygiene.MAX_RELEASED_PER_RUN]
    assert hygiene.release_dead_run_locks(tmp_path) == folders[hygiene.MAX_RELEASED_PER_RUN :]


def test_a_missing_root_is_fine(tmp_path: Path) -> None:
    assert hygiene.release_dead_run_locks(tmp_path / "absent") == []


@pytest.mark.parametrize(
    "config",
    [
        SimpleNamespace(option=SimpleNamespace(basetemp=None), workerinput={}),
        SimpleNamespace(option=SimpleNamespace(basetemp="/somewhere")),
    ],
    ids=["xdist-worker", "caller-named-folder"],
)
def test_workers_and_caller_named_folders_do_nothing(
    config: SimpleNamespace, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(hygiene, "_already_ran", False)
    monkeypatch.setattr(hygiene, "release_dead_run_locks", lambda *_a, **_k: pytest.fail("must not run"))
    assert hygiene.release_dead_run_locks_once(config) == []


@pytest.mark.parametrize(
    ("cwd", "target"),
    [
        (".", "tests/unit/test_pytest_temp_hygiene.py"),
        ("resume_graph_engine", "tests/unit/apps_rg/runtime/test_model_free_preflight.py"),
        ("outreach_engine", "tests/test_audit_hardening_regression.py"),
    ],
)
def test_a_killed_runs_folder_is_deleted_by_a_later_run(cwd: str, target: str, tmp_path: Path) -> None:
    """End to end with real pytest processes, from each folder that has its own pytest settings."""
    env = {**os.environ, "PYTEST_DEBUG_TEMPROOT": str(tmp_path)}
    slow = tmp_path / "test_slow.py"
    slow.write_text("import time\ndef test_slow(tmp_path):\n    time.sleep(60)\n", encoding="utf-8")
    killed = subprocess.Popen(
        [sys.executable, "-m", "pytest", "-q", "-c", os.devnull, "--rootdir", str(tmp_path), str(slow)],
        env=env, cwd=tmp_path, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )
    try:
        deadline = time.monotonic() + 40
        while not (locks := list(tmp_path.glob("pytest-of-*/pytest-0/test_slow0"))):
            assert time.monotonic() < deadline and killed.poll() is None, "the run to be killed never started"
            time.sleep(0.1)
    finally:
        killed.send_signal(signal.SIGKILL)
        killed.wait(timeout=30)
    folder = locks[0].parent
    root = folder.parent
    assert (folder / ".lock").exists(), "a killed run leaves its lock behind"
    for path in (*folder.iterdir(), folder):
        os.utime(path, (_LONG_AGO, _LONG_AGO), follow_symlinks=False)
    for n in range(1, 5):  # pytest always keeps the newest three
        (root / f"pytest-{n}").mkdir()

    probe = "import pytest\nclass P:\n    def pytest_collection_finish(self, session):\n        session.config._tmp_path_factory.getbasetemp()\n"
    result = subprocess.run(
        [sys.executable, "-c", f"{probe}import sys\nsys.exit(pytest.main(sys.argv[1:], plugins=[P()]))",
         "-q", "--collect-only", "-p", "no:cacheprovider", target],
        env=env, cwd=_REPO_ROOT / cwd, capture_output=True, text=True, timeout=120,
    )
    assert result.returncode == 0, result.stdout[-2000:] + result.stderr[-2000:]
    assert not folder.exists()
