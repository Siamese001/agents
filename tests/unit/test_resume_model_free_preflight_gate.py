"""Readiness stage 13 runs the resume model-free preflight for resume changes and never passes on nothing."""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

import pytest

from tools import resume_model_free_preflight_gate as gate


def _finished_run(root: Path, name: str, mtime: float, *, authorized: bool = True) -> Path:
    run = root / "resume_graph_engine/artifacts/apps_rg/runtime_proofs" / name
    for marker in gate.REQUIRED_MARKERS:
        (run / marker).parent.mkdir(parents=True, exist_ok=True)
        (run / marker).write_text("{}", encoding="utf-8")
    summary = {"result_summary": {"outcome_authorized": authorized}}
    (run / gate.REQUIRED_MARKERS[0]).write_text(json.dumps(summary), encoding="utf-8")
    os.utime(run / gate.REQUIRED_MARKERS[0], (mtime, mtime))
    return run


@pytest.fixture
def isolated(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    monkeypatch.delenv(gate.RUN_DIRS_ENV, raising=False)
    monkeypatch.setattr(gate, "main_checkout_root", lambda repo_root: tmp_path)
    return tmp_path


def test_applies_only_to_resume_code() -> None:
    assert gate.applies(["resume_graph_engine/src/apps_rg/runtime/c0/c0_fact_anchor.py"])
    assert gate.applies(["docs/x.md", "resume_engine/cli.py"])
    assert not gate.applies(["outreach_engine/x.py", "tools/verify_commit.py"])
    assert not gate.applies([])


def test_not_applicable_branch_passes_with_an_explicit_message(
    isolated: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(gate, "changed_paths", lambda repo_root: ["outreach_engine/x.py"])
    assert gate.main(["--repo-root", str(isolated)]) == 0
    assert "NOT_APPLICABLE" in capsys.readouterr().out


def test_no_saved_runs_fails_closed(isolated: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    monkeypatch.setattr(gate, "changed_paths", lambda repo_root: ["resume_engine/cli.py"])
    assert gate.main(["--repo-root", str(isolated)]) == gate.EXIT_NO_SAVED_RUNS
    assert "fail closed" in capsys.readouterr().err


def test_discovery_keeps_finished_runs_with_an_allocation_newest_first(isolated: Path) -> None:
    old = _finished_run(isolated, "full_resume_old", 1_000)
    new = _finished_run(isolated, "full_resume_new", 2_000)
    unfinished = isolated / "resume_graph_engine/artifacts/apps_rg/runtime_proofs/full_resume_running"
    unfinished.mkdir(parents=True)
    runs, source = gate.discover_run_dirs(isolated, limit=4)
    assert runs == [new.resolve(), old.resolve()]
    assert "discovery" in source
    assert gate.discover_run_dirs(isolated, limit=1)[0] == [new.resolve()]


def test_discovery_skips_runs_that_failed_live(isolated: Path) -> None:
    """A run that failed live fails on its own saved outputs whatever the code does, so the gate skips it."""
    authorized = _finished_run(isolated, "full_resume_authorized", 1_000)
    _finished_run(isolated, "full_resume_blocked", 2_000, authorized=False)
    runs, _ = gate.discover_run_dirs(isolated, limit=4)
    assert runs == [authorized.resolve()]


def test_env_override_wins_and_runs_the_preflight(isolated: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[list[str]] = []

    def fake_run(argv, **kwargs):
        calls.append(list(argv))
        assert kwargs["shell"] is False and kwargs["timeout"] == gate.PREFLIGHT_TIMEOUT_S
        return subprocess.CompletedProcess(argv, 1)

    monkeypatch.setenv(gate.RUN_DIRS_ENV, os.pathsep.join(["/runs/a", "/runs/b"]))
    monkeypatch.setattr(gate.subprocess, "run", fake_run)
    assert gate.main(["--repo-root", str(isolated), "--all"]) == 1
    [argv] = calls
    assert argv[1].endswith("ops_scripts/resume_model_free_preflight.py")
    assert argv[2:] == ["--run-dir", "/runs/a", "--run-dir", "/runs/b"]
