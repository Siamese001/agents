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
        Path(argv[-1]).write_text(json.dumps(_report([])), encoding="utf-8")
        return subprocess.CompletedProcess(argv, 0)

    monkeypatch.setenv(gate.RUN_DIRS_ENV, os.pathsep.join(["/runs/a", "/runs/b"]))
    monkeypatch.setattr(gate.subprocess, "run", fake_run)
    assert gate.main(["--repo-root", str(isolated), "--all"]) == 0
    assert len(calls) == 2, "one replay process per run"
    assert all(argv[1].endswith(gate.RUNNER) and argv[4] == "--json" for argv in calls)
    assert sorted(argv[3] for argv in calls) == ["/runs/a", "/runs/b"]
    assert len({argv[5] for argv in calls}) == 2, "each run writes its own report"


def test_a_run_whose_replay_writes_no_report_fails_the_side_closed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def fake_replay(checkout, run, json_path):
        return (0, _report([])) if run.name == "full_resume_a" else (124, None)

    monkeypatch.setattr(gate, "_replay_one", fake_replay)
    rc, report = gate.run_preflight(tmp_path, [tmp_path / "full_resume_a", tmp_path / "full_resume_b"], tmp_path / "b.json")
    assert (rc, report) == (124, None)


def _row(run_id: str, stage: str, gate_id: str, *, track: str = "recorded", status: str = "FAIL") -> dict:
    return {
        "run_id": run_id,
        "track": track,
        "stage": stage,
        "section": "competencies",
        "status": status,
        "gate_ids": [gate_id],
        "reasons": [f"{gate_id} failed"],
    }


def _report(rows: list[dict]) -> dict:
    by_run: dict[str, list[dict]] = {}
    for row in rows:
        by_run.setdefault(row["run_id"], []).append(row)
    return {"runs": [{"run_id": run_id, "rows": run_rows} for run_id, run_rows in by_run.items()]}


def test_classify_blocks_only_rows_the_branch_introduced() -> None:
    old = _row("full_resume_a", "plan_x2_competencies_layout", "x2_old_gate")
    new = _row("full_resume_a", "plan_x2_competencies_layout", "x2_generic_category")
    gone = _row("full_resume_a", "prompt_compile", "stage_raised:PromptAssemblyError")
    tripwire = _row("full_resume_a", "model_transport_tripwire", "model_transport_touched", track="guard")
    branch = gate.fail_rows(_report([old, new, tripwire]))
    base = gate.fail_rows(_report([old, gone, tripwire]))
    introduced, pre_existing, fixed = gate.classify(branch, base)
    assert [key[4] for key in introduced] == [("model_transport_touched",), ("x2_generic_category",)]
    assert [key[4] for key in pre_existing] == [("x2_old_gate",)]
    assert [key[4] for key in fixed] == [("stage_raised:PromptAssemblyError",)]


def test_fail_rows_ignore_pass_and_not_replayed() -> None:
    rows = [
        _row("full_resume_a", "x2_saved_drafts", "x2_a", status="PASS"),
        _row("full_resume_a", "drafting", "", status="NOT_REPLAYED"),
    ]
    assert gate.fail_rows(_report(rows)) == {}


def _flow(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    branch_rows: list[dict] | None,
    base_rows: list[dict] | None,
    *,
    branch_rc: int = 1,
) -> list[list[str]]:
    """Run main() with the replay and the base checkout faked; return the run ids each replay was given."""
    replays: list[list[str]] = []
    run_a, run_b = tmp_path / "full_resume_a", tmp_path / "full_resume_b"
    monkeypatch.setattr(gate, "discover_run_dirs", lambda repo_root: ([run_a, run_b], "test"))
    monkeypatch.setattr(gate, "base_commit", lambda repo_root: "b" * 40)
    monkeypatch.setattr(gate, "materialize_base", lambda repo_root, commit, dest: True)
    removed: list[Path] = []
    monkeypatch.setattr(gate, "remove_base", lambda repo_root, dest: removed.append(dest))

    def fake_preflight(checkout, runs, json_path):
        replays.append([run.name for run in runs])
        rows = branch_rows if len(replays) == 1 else base_rows
        if rows is None:
            return 1, None
        return (branch_rc if len(replays) == 1 else 1), _report(rows)

    monkeypatch.setattr(gate, "run_preflight", fake_preflight)
    _flow.removed = removed  # type: ignore[attr-defined]
    return replays


def test_branch_with_no_fail_row_passes_without_replaying_the_base(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    replays = _flow(monkeypatch, tmp_path, [_row("full_resume_a", "x2_saved_drafts", "x2_a", status="PASS")], None, branch_rc=0)
    assert gate.main(["--repo-root", str(tmp_path), "--all"]) == 0
    assert replays == [["full_resume_a", "full_resume_b"]]


def test_pre_existing_fail_rows_do_not_block(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    stale = _row("full_resume_b", "x2_saved_drafts", "x2_new_gate_since_the_run")
    replays = _flow(monkeypatch, tmp_path, [stale], [stale])
    assert gate.main(["--repo-root", str(tmp_path), "--all"]) == 0
    assert replays == [["full_resume_a", "full_resume_b"], ["full_resume_b"]]
    assert _flow.removed  # type: ignore[attr-defined]


def test_a_fail_row_the_base_passes_blocks(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    regression = _row("full_resume_a", "plan_x2_competencies_layout", "x2_generic_category")
    _flow(monkeypatch, tmp_path, [regression], [])
    assert gate.main(["--repo-root", str(tmp_path), "--all"]) == 1


def test_a_replay_with_no_report_fails_closed(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    _flow(monkeypatch, tmp_path, None, None)
    assert gate.main(["--repo-root", str(tmp_path), "--all"]) == 1


def test_a_base_that_cannot_be_replayed_fails_closed(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    stale = _row("full_resume_b", "x2_saved_drafts", "x2_new_gate_since_the_run")
    _flow(monkeypatch, tmp_path, [stale], None)
    assert gate.main(["--repo-root", str(tmp_path), "--all"]) == 1


def test_a_non_zero_exit_with_no_fail_row_fails_closed(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    _flow(monkeypatch, tmp_path, [], None, branch_rc=2)
    assert gate.main(["--repo-root", str(tmp_path), "--all"]) == 1


def test_materialize_base_copies_the_branch_harness_and_the_graph_projection(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    main, repo, dest = tmp_path / "main", tmp_path / "repo", tmp_path / "base"
    for rel in gate.HARNESS_PATHS:
        target = repo / rel / "runner.py" if not rel.endswith(".py") else repo / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text("branch harness", encoding="utf-8")
    (main / gate.GRAPH_PROJECTION_REL).parent.mkdir(parents=True)
    (main / gate.GRAPH_PROJECTION_REL).write_bytes(b"main projection")
    (repo / gate.GRAPH_PROJECTION_REL).parent.mkdir(parents=True)
    (repo / gate.GRAPH_PROJECTION_REL).write_bytes(b"branch projection")

    def fake_git(repo_root, *args):
        if args[:2] == ("worktree", "add"):
            dest.mkdir(parents=True, exist_ok=True)
            (dest / gate.RUNNER).parent.mkdir(parents=True, exist_ok=True)
            (dest / gate.RUNNER).write_text("base harness", encoding="utf-8")
        return subprocess.CompletedProcess(["git", *args], 0, "", "")

    monkeypatch.setattr(gate, "_git", fake_git)
    monkeypatch.setattr(gate, "main_checkout_root", lambda repo_root: main)
    assert gate.materialize_base(repo, "c" * 40, dest)
    assert (dest / gate.RUNNER).read_text(encoding="utf-8") == "branch harness"
    assert (dest / gate.HARNESS_PATHS[0] / "runner.py").read_text(encoding="utf-8") == "branch harness"
    assert (dest / gate.GRAPH_PROJECTION_REL).read_bytes() == b"main projection"


def test_seed_graph_projection_falls_back_to_the_branch_copy(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    repo, dest = tmp_path / "repo", tmp_path / "base"
    (repo / gate.GRAPH_PROJECTION_REL).parent.mkdir(parents=True)
    (repo / gate.GRAPH_PROJECTION_REL).write_bytes(b"branch projection")
    monkeypatch.setattr(gate, "main_checkout_root", lambda repo_root: tmp_path / "no_main")
    assert gate.seed_graph_projection(repo, dest) == repo / gate.GRAPH_PROJECTION_REL
    assert (dest / gate.GRAPH_PROJECTION_REL).read_bytes() == b"branch projection"


def test_the_ops_runner_parses_arguments_and_fails_closed_on_no_runs(monkeypatch: pytest.MonkeyPatch) -> None:
    """The runner the gate launches builds the parser apps_rg may not own, and never passes on nothing."""
    from ops_scripts import resume_model_free_preflight as ops_runner
    from apps_rg.runtime.model_free_preflight.cli import EXIT_NO_RUNS

    monkeypatch.delenv(gate.RUN_DIRS_ENV, raising=False)
    assert ops_runner.main([]) == EXIT_NO_RUNS
    with pytest.raises(SystemExit):
        ops_runner.main(["--help"])
