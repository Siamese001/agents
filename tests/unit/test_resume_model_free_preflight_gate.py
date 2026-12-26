"""Readiness stage 13 runs the resume model-free preflight for resume changes and never passes on nothing."""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

import pytest

from tools import resume_model_free_preflight_gate as gate


def _finished_run(
    root: Path,
    name: str,
    mtime: float,
    *,
    authorized: bool = True,
    location: str = "resume_graph_engine/artifacts/apps_rg/runtime_proofs",
    lanes: dict[str, bool] | None = None,
) -> Path:
    """A finished run; ``lanes`` maps lane -> whether its saved X2 passed (each lane keeps payload and X3)."""
    run = root / location / name
    for marker in gate.REQUIRED_MARKERS:
        (run / marker).parent.mkdir(parents=True, exist_ok=True)
        (run / marker).write_text("{}", encoding="utf-8")
    summary = {"result_summary": {"outcome_authorized": authorized}}
    (run / gate.REQUIRED_MARKERS[0]).write_text(json.dumps(summary), encoding="utf-8")
    for lane, passed in (lanes or {}).items():
        lane_dir = run / "lanes" / lane
        lane_dir.mkdir(parents=True, exist_ok=True)
        (lane_dir / "x2_gate_outputs.json").write_text(json.dumps({"gates": [{"gate_id": "x2_a", "pass": passed}]}), encoding="utf-8")
        (lane_dir / "runtime_payload.json").write_text("{}", encoding="utf-8")
        (lane_dir / "x3_disposition.json").write_text("{}", encoding="utf-8")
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


def test_applies_to_shared_code_the_engine_imports() -> None:
    """Plant P10: the engine's overlap stopwords live under infrastructure/, outside the old path filter."""
    assert gate.applies(["infrastructure/types/metric_lexical_primitives.py"])


def test_import_closure_follows_absolute_relative_and_from_imports(tmp_path: Path) -> None:
    gate.engine_import_closure.cache_clear()
    files = {
        "resume_engine/__init__.py": "",
        "resume_engine/cli.py": "from infrastructure.types import words\nfrom . import helpers\n",
        "resume_engine/helpers.py": "import apps_eval.scoring as scoring\n",
        "resume_graph_engine/src/apps_rg/__init__.py": "",
        "resume_graph_engine/src/apps_rg/x.py": "from apps_rg.y import z\n",
        "resume_graph_engine/src/apps_rg/y.py": "z = 1\n",
        "infrastructure/__init__.py": "",
        "infrastructure/types/__init__.py": "",
        "infrastructure/types/words.py": "STOP = {'a'}\n",
        "infrastructure/types/stopwords.json": "[]",
        "apps_eval/__init__.py": "",
        "apps_eval/scoring.py": "",
        "outreach_engine/unrelated.py": "",
    }
    for rel, text in files.items():
        (tmp_path / rel).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / rel).write_text(text, encoding="utf-8")
    closure = gate.engine_import_closure(tmp_path)
    assert {"infrastructure/types/words.py", "apps_eval/scoring.py", "resume_graph_engine/src/apps_rg/y.py"} <= closure
    assert "outreach_engine/unrelated.py" not in closure
    assert gate.applies(["apps_eval/scoring.py"], tmp_path)
    assert gate.applies(["infrastructure/types/stopwords.json"], tmp_path), "data beside an imported module"
    assert not gate.applies(["outreach_engine/unrelated.py"], tmp_path)
    gate.engine_import_closure.cache_clear()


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


def test_discovery_searches_every_run_location_once_per_run(isolated: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """Runs made in worktrees and saved-run archives count; the old globs never found them."""
    lanes = {"headline": True}
    wt = _finished_run(isolated, "full_resume_wt", 3_000, location=".worktrees/a/resume_graph_engine/artifacts/apps_rg/runtime_proofs", lanes=lanes)
    archived = _finished_run(isolated, "full_resume_arch", 2_000, location=".worktrees/b/.run_inputs/run_archive", lanes=lanes)
    saved = _finished_run(isolated, "full_resume_saved", 1_000, location="artifacts/archives/saved_runs/x/y/z", lanes=lanes)
    _finished_run(isolated, "full_resume_wt", 500, location="artifacts/archives/saved_runs/copy")
    runs, _ = gate.discover_run_dirs(isolated, limit=5)
    assert runs == [wt.resolve(), archived.resolve(), saved.resolve()]
    out = capsys.readouterr().out
    assert "picked 3 live-authorized" in out and "1 duplicate copies" in out


def test_discovery_prefers_runs_whose_saved_inputs_replay(isolated: Path, capsys: pytest.CaptureFixture[str]) -> None:
    complete = _finished_run(isolated, "full_resume_complete", 1_000, lanes={"headline": True})
    _finished_run(isolated, "full_resume_newer_but_empty", 2_000)
    runs, _ = gate.discover_run_dirs(isolated, limit=1)
    assert runs == [complete.resolve()]
    assert "skipped full_resume_newer_but_empty" in capsys.readouterr().out


def test_blocked_runs_with_rejected_drafts_form_the_drafts_only_corpus(isolated: Path) -> None:
    rejected = _finished_run(isolated, "full_resume_rejected", 2_000, authorized=False, lanes={"competencies": False})
    _finished_run(isolated, "full_resume_blocked_clean", 3_000, authorized=False, lanes={"competencies": True})
    assert gate.discover_rejected_draft_runs(isolated) == [rejected.resolve()]


def _git_repo(path: Path) -> None:
    def git(*args: str) -> None:
        subprocess.run(["git", "-C", str(path), *args], shell=False, timeout=30, check=True, capture_output=True)

    path.mkdir()
    git("init", "-q", "-b", "main")
    git("config", "user.email", "t@example.invalid")
    git("config", "user.name", "t")
    for index in range(2):
        (path / "f.txt").write_text(str(index), encoding="utf-8")
        git("add", "f.txt")
        git("commit", "-q", "-m", f"c{index}")
    _git_repo.git = git  # type: ignore[attr-defined]


def _rev(path: Path, ref: str) -> str:
    return subprocess.run(["git", "-C", str(path), "rev-parse", ref], shell=False, timeout=30, capture_output=True, text=True).stdout.strip()


def test_base_commit_on_a_clean_main_is_the_first_parent(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    _git_repo(repo)
    assert gate.base_commit(repo) == _rev(repo, "HEAD^1")


def test_base_commit_with_uncommitted_changes_and_no_commit_ahead_is_head(tmp_path: Path) -> None:
    """ADV6-1: judging a dirty tree against HEAD^1 let a working-tree revert of HEAD's fix pass."""
    repo = tmp_path / "repo"
    _git_repo(repo)
    (repo / "f.txt").write_text("reverted", encoding="utf-8")
    assert gate.base_commit(repo) == _rev(repo, "HEAD")


def test_base_commit_for_a_branch_with_commits_ahead_is_the_merge_base(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    _git_repo(repo)
    fork = _rev(repo, "HEAD")
    _git_repo.git("checkout", "-q", "-b", "feature")  # type: ignore[attr-defined]
    (repo / "g.txt").write_text("x", encoding="utf-8")
    _git_repo.git("add", "g.txt")  # type: ignore[attr-defined]
    _git_repo.git("commit", "-q", "-m", "ahead")  # type: ignore[attr-defined]
    (repo / "g.txt").write_text("dirty too", encoding="utf-8")
    assert gate.base_commit(repo) == fork


def test_env_override_wins_and_runs_the_preflight(isolated: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[list[str]] = []

    def fake_run(argv, **kwargs):
        calls.append(list(argv))
        assert kwargs["shell"] is False and kwargs["timeout"] == gate.PREFLIGHT_TIMEOUT_S
        Path(argv[argv.index("--json") + 1]).write_text(json.dumps(_report([])), encoding="utf-8")
        return subprocess.CompletedProcess(argv, 0)

    def values(flag: str) -> list[str]:
        return [argv[argv.index(flag) + 1] for argv in calls]

    monkeypatch.setenv(gate.RUN_DIRS_ENV, os.pathsep.join(["/runs/a", "/runs/b"]))
    monkeypatch.setattr(gate.subprocess, "run", fake_run)
    monkeypatch.setattr(gate, "prepare_projection", lambda checkout, scratch, label: {})
    assert gate.main(["--repo-root", str(isolated), "--all"]) == 0
    assert len(calls) == 2, "one replay process per run"
    assert all(argv[1].endswith(gate.RUNNER) for argv in calls)
    assert sorted(values("--run-dir")) == ["/runs/a", "/runs/b"]
    assert len(set(values("--json"))) == 2, "each run writes its own report"
    assert len(set(values("--scratch-dir"))) == 2, "each run has its own scratch folder"


def test_a_run_whose_replay_writes_no_report_fails_the_side_closed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def fake_replay(checkout, run, json_path, **_kwargs):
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
    monkeypatch.setattr(gate, "discover_rejected_draft_runs", lambda repo_root: [])
    monkeypatch.setattr(gate, "prepare_projection", lambda checkout, scratch, label: {})
    monkeypatch.setattr(gate, "base_commit", lambda repo_root: "b" * 40)
    monkeypatch.setattr(gate, "materialize_base", lambda repo_root, commit, dest: True)
    removed: list[Path] = []
    monkeypatch.setattr(gate, "remove_base", lambda repo_root, dest: removed.append(dest))

    def fake_preflight(checkout, runs, json_path, **_kwargs):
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


def test_drafts_only_runs_replay_with_the_flag_on_both_sides(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    calls: list[tuple[str, frozenset[str]]] = []
    run_a, rejected = tmp_path / "full_resume_a", tmp_path / "full_resume_rejected"
    monkeypatch.setattr(gate, "discover_run_dirs", lambda repo_root: ([run_a], "test"))
    monkeypatch.setattr(gate, "discover_rejected_draft_runs", lambda repo_root: [rejected])
    monkeypatch.setattr(gate, "prepare_projection", lambda checkout, scratch, label: {})
    monkeypatch.setattr(gate, "base_commit", lambda repo_root: "b" * 40)
    monkeypatch.setattr(gate, "materialize_base", lambda repo_root, commit, dest: True)
    monkeypatch.setattr(gate, "remove_base", lambda repo_root, dest: None)
    flip = _row("full_resume_rejected", "x2_verdict_flip", "x2_a:passes_now", track="drafts")

    def fake_preflight(checkout, runs, json_path, *, env=None, drafts_only=frozenset()):
        calls.append(("|".join(run.name for run in runs), drafts_only))
        return 1, _report([flip] if len(calls) == 1 else [])

    monkeypatch.setattr(gate, "run_preflight", fake_preflight)
    assert gate.main(["--repo-root", str(tmp_path), "--all"]) == 1, "a flip the base lacks blocks"
    assert calls == [
        ("full_resume_a|full_resume_rejected", frozenset({"full_resume_rejected"})),
        ("full_resume_rejected", frozenset({"full_resume_rejected"})),
    ]


def test_replay_one_passes_the_drafts_only_flag_and_the_side_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    seen: dict = {}

    def fake_run(argv, **kwargs):
        seen["argv"], seen["env"] = list(argv), kwargs["env"]
        Path(argv[argv.index("--json") + 1]).write_text(json.dumps(_report([])), encoding="utf-8")
        return subprocess.CompletedProcess(argv, 0)

    monkeypatch.setattr(gate.subprocess, "run", fake_run)
    rc, _ = gate._replay_one(tmp_path, tmp_path / "full_resume_x", tmp_path / "r.json", env={gate.PROJECTION_ENV: "/p.sqlite"}, drafts_only=True)
    assert rc == 0 and seen["argv"][-1] == "--drafts-only" and seen["env"][gate.PROJECTION_ENV] == "/p.sqlite"


def _fake_projection_runs(monkeypatch: pytest.MonkeyPatch, status_rc: int, build_rc: int | None) -> list[list[str]]:
    calls: list[list[str]] = []

    def fake_run(argv, **kwargs):
        calls.append(list(argv))
        assert kwargs["shell"] is False and kwargs["timeout"]
        if "--projection-status" in argv:
            return subprocess.CompletedProcess(argv, status_rc, "PROJECTION: NOT CURRENT x: ledger digest" if status_rc else "PROJECTION: CURRENT x", "")
        target = Path(argv[argv.index("--materialize-projection") + 1])
        assert kwargs["env"]["HF_HUB_OFFLINE"] == "1"
        if build_rc == 0:
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(b"rebuilt")
        return subprocess.CompletedProcess(argv, build_rc, "", "materializer failed")

    monkeypatch.setattr(gate.subprocess, "run", fake_run)
    return calls


@pytest.mark.parametrize("timed_out", [False, True])
def test_replay_one_deletes_the_replay_scratch_even_after_a_timeout(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, timed_out: bool
) -> None:
    seen: list[Path] = []

    def fake_run(argv: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
        scratch = Path(argv[argv.index("--scratch-dir") + 1])
        (scratch / "bundle.json").write_text("{}", encoding="utf-8")
        seen.append(scratch)
        if timed_out:
            raise subprocess.TimeoutExpired(argv, 1)
        return subprocess.CompletedProcess(argv, 0)

    monkeypatch.setattr(gate.subprocess, "run", fake_run)
    rc, _ = gate._replay_one(tmp_path, tmp_path / "full_resume_x", tmp_path / "r.json")

    assert rc == (124 if timed_out else 0)
    assert len(seen) == 1 and seen[0].parent == tmp_path
    assert not seen[0].exists()


def test_a_current_projection_needs_no_rebuild(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    calls = _fake_projection_runs(monkeypatch, 0, None)
    assert gate.prepare_projection(tmp_path, tmp_path, "branch") == {}
    assert len(calls) == 1


def test_a_stale_projection_is_rebuilt_for_that_side(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """ADV5-1: a branch that changes the ledger or materializer replays on its own rebuilt projection."""
    _fake_projection_runs(monkeypatch, 1, 0)
    env = gate.prepare_projection(tmp_path, tmp_path, "branch")
    assert env == {gate.PROJECTION_ENV: str(tmp_path / "branch_projection" / "augmented_skills_graph.sqlite")}


def test_a_projection_that_cannot_be_rebuilt_fails_closed(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _fake_projection_runs(monkeypatch, 1, 1)
    assert gate.prepare_projection(tmp_path, tmp_path, "base") is None
    assert "fail closed" in capsys.readouterr().err
    monkeypatch.setattr(gate, "discover_run_dirs", lambda repo_root: ([tmp_path / "full_resume_a"], "test"))
    monkeypatch.setattr(gate, "discover_rejected_draft_runs", lambda repo_root: [])
    assert gate.main(["--repo-root", str(tmp_path), "--all"]) == 1


def test_a_lane_whose_branch_fixes_one_of_two_co_failing_gates_is_not_introduced() -> None:
    both = _row("full_resume_a", "x2_saved_drafts", "x2_density")
    both["gate_ids"] = ["x2_density", "x2_judges_present"]
    density_only = _row("full_resume_a", "x2_saved_drafts", "x2_density")
    other_gate = _row("full_resume_a", "x2_saved_drafts", "x2_new_gate")
    other_place = _row("full_resume_b", "x2_saved_drafts", "x2_density")
    branch = gate.fail_rows(_report([density_only, other_gate, other_place]))
    base = gate.fail_rows(_report([both]))
    introduced, pre_existing, fixed = gate.classify(branch, base)
    assert [(key[0], key[4]) for key in pre_existing] == [("full_resume_a", ("x2_density",))]
    assert [(key[0], key[4]) for key in introduced] == [
        ("full_resume_a", ("x2_new_gate",)),
        ("full_resume_b", ("x2_density",)),
    ]
    assert [key[4] for key in fixed] == [("x2_density", "x2_judges_present")]


# --- acknowledged rows: a new X2 check that rightly fails an older saved draft -----------------------

_QUOTE = "directed a 20-member distributed global team"


def _draft_row(
    gate_id: str = "x2_new_ruling",
    *,
    origin: str = gate.NEW_GATE_ORIGIN,
    status: str = "FAIL",
    replayed: list[str] | None = None,
) -> dict:
    failed = status == "FAIL"
    return {
        "run_id": "full_resume_a",
        "track": "drafts",
        "stage": "x2_saved_drafts",
        "section": "ibm_narrative",
        "status": status,
        "gate_ids": [gate_id] if failed else [],
        "reasons": [f'{gate_id} ({origin}): names a team this role guided as one it led: "{_QUOTE}"'] if failed else [],
        "detail": {
            "gate_origins": {gate_id: origin} if failed else {},
            "replayed_gate_ids": replayed if replayed is not None else ["x2_a", gate_id],
        },
    }


def _base_row(replayed: list[str] | None = ("x2_a",)) -> dict:  # type: ignore[assignment]
    row = _draft_row(status="PASS")
    if replayed is None:
        row["detail"].pop("replayed_gate_ids")
    else:
        row["detail"]["replayed_gate_ids"] = list(replayed)
    return row


def _ledger(tmp_path: Path, entries: list[dict] | None = None, *, raw: object = None) -> None:
    path = tmp_path / gate.ACK_LEDGER_REL
    path.parent.mkdir(parents=True, exist_ok=True)
    doc = raw if raw is not None else {"schema": gate.ACK_SCHEMA, "acknowledgments": entries or []}
    path.write_text(json.dumps(doc), encoding="utf-8")


def _ack(gate_id: str = "x2_new_ruling", **overrides: str) -> dict:
    entry = {
        "run_id": "full_resume_a",
        "track": "drafts",
        "stage": "x2_saved_drafts",
        "section": "ibm_narrative",
        "gate_id": gate_id,
        "defect": f'the IBM team ruling is guided: the draft says "{_QUOTE}"',
    }
    entry.update(overrides)
    return entry


@pytest.fixture
def base_defines_nothing(monkeypatch: pytest.MonkeyPatch) -> list[set[str]]:
    asked: list[set[str]] = []

    def fake(base_dir: Path, gate_ids):
        asked.append(set(gate_ids))
        return set()

    monkeypatch.setattr(gate, "base_defined_gate_ids", fake)
    return asked


def test_an_unacknowledged_new_check_row_blocks(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, base_defines_nothing: list[set[str]]
) -> None:
    _flow(monkeypatch, tmp_path, [_draft_row()], [_base_row()])
    assert gate.main(["--repo-root", str(tmp_path), "--all"]) == 1


def test_an_acknowledged_new_check_row_passes_and_is_reported_on_its_own(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    base_defines_nothing: list[set[str]],
    capsys: pytest.CaptureFixture[str],
) -> None:
    _ledger(tmp_path, [_ack()])
    _flow(monkeypatch, tmp_path, [_draft_row()], [_base_row()])
    assert gate.main(["--repo-root", str(tmp_path), "--all"]) == 0
    out = capsys.readouterr().out
    assert "acknowledged, not blocking: a new check catches a saved-draft defect (1;" in out
    assert _QUOTE in out
    assert base_defines_nothing == [{"x2_new_ruling"}]


def test_drift_on_a_gate_the_run_had_cannot_be_acknowledged(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    base_defines_nothing: list[set[str]],
    capsys: pytest.CaptureFixture[str],
) -> None:
    _ledger(tmp_path, [_ack()])
    _flow(monkeypatch, tmp_path, [_draft_row(origin="passed live: validator drift")], [_base_row()])
    assert gate.main(["--repo-root", str(tmp_path), "--all"]) == 1
    assert "only a check the saved run never had can be acknowledged" in capsys.readouterr().err


def test_a_stale_acknowledgment_fails_the_stage(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, base_defines_nothing: list[set[str]], capsys: pytest.CaptureFixture[str]
) -> None:
    _ledger(tmp_path, [_ack(), _ack("x2_gone_gate")])
    _flow(monkeypatch, tmp_path, [_draft_row()], [_base_row()])
    assert gate.main(["--repo-root", str(tmp_path), "--all"]) == 1
    err = capsys.readouterr().err
    assert "match no FAIL row on the branch" in err and "x2_gone_gate" in err


def test_a_stale_acknowledgment_fails_even_when_the_branch_has_no_fail_row(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _ledger(tmp_path, [_ack()])
    _flow(monkeypatch, tmp_path, [_draft_row(status="PASS")], None, branch_rc=0)
    assert gate.main(["--repo-root", str(tmp_path), "--all"]) == 1


def test_an_acknowledgment_for_a_run_not_replayed_is_reported_not_failed(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _ledger(tmp_path, [_ack(run_id="full_resume_elsewhere")])
    _flow(monkeypatch, tmp_path, [_draft_row(status="PASS")], None, branch_rc=0)
    assert gate.main(["--repo-root", str(tmp_path), "--all"]) == 0
    assert "not checked: their run was not replayed" in capsys.readouterr().out


def test_a_gate_the_base_replay_produced_cannot_be_acknowledged(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, base_defines_nothing: list[set[str]], capsys: pytest.CaptureFixture[str]
) -> None:
    _ledger(tmp_path, [_ack()])
    _flow(monkeypatch, tmp_path, [_draft_row()], [_base_row(["x2_a", "x2_new_ruling"])])
    assert gate.main(["--repo-root", str(tmp_path), "--all"]) == 1
    assert "the base replay produced it here, so the base defines it" in capsys.readouterr().err


def test_a_gate_a_base_engine_source_spells_cannot_be_acknowledged(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _ledger(tmp_path, [_ack()])
    monkeypatch.setattr(gate, "base_defined_gate_ids", lambda base_dir, gate_ids: {"x2_new_ruling"})
    _flow(monkeypatch, tmp_path, [_draft_row()], [_base_row()])
    assert gate.main(["--repo-root", str(tmp_path), "--all"]) == 1
    assert "a base engine source spells it" in capsys.readouterr().err


@pytest.mark.parametrize(
    ("base_row", "defined", "message"),
    [
        (None, set(), "the base replay names no gate it ran at this place"),
        ("no_ids", set(), "the base replay names no gate it ran at this place"),
        ("ok", None, "engine sources could not be read"),
    ],
)
def test_a_base_that_cannot_be_shown_not_to_define_the_gate_blocks(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    base_row: str | None,
    defined: set[str] | None,
    message: str,
) -> None:
    _ledger(tmp_path, [_ack()])
    monkeypatch.setattr(gate, "base_defined_gate_ids", lambda base_dir, gate_ids: defined)
    base_rows = [] if base_row is None else [_base_row(None if base_row == "no_ids" else ["x2_a"])]
    _flow(monkeypatch, tmp_path, [_draft_row()], base_rows)
    assert gate.main(["--repo-root", str(tmp_path), "--all"]) == 1
    assert message in capsys.readouterr().err


def test_an_acknowledgment_must_quote_words_the_row_states(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, base_defines_nothing: list[set[str]], capsys: pytest.CaptureFixture[str]
) -> None:
    _ledger(tmp_path, [_ack(defect='the draft says "something the replay never reported"')])
    _flow(monkeypatch, tmp_path, [_draft_row()], [_base_row()])
    assert gate.main(["--repo-root", str(tmp_path), "--all"]) == 1
    assert "is not in the row's failure reasons" in capsys.readouterr().err


@pytest.mark.parametrize(
    "ledger",
    [
        {"schema": "wrong", "acknowledgments": []},
        {"schema": gate.ACK_SCHEMA, "acknowledgments": [_ack(track="guard")]},
        {"schema": gate.ACK_SCHEMA, "acknowledgments": [_ack(defect="no quoted words")]},
        {"schema": gate.ACK_SCHEMA, "acknowledgments": [_ack(), _ack()]},
        {"schema": gate.ACK_SCHEMA, "acknowledgments": [{**_ack(), "note": "extra field"}]},
        {"schema": gate.ACK_SCHEMA, "acknowledgments": [{k: v for k, v in _ack().items() if k != "section"}]},
    ],
)
def test_an_invalid_ledger_fails_the_stage(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, base_defines_nothing: list[set[str]], ledger: dict
) -> None:
    _ledger(tmp_path, raw=ledger)
    _flow(monkeypatch, tmp_path, [_draft_row()], [_base_row()])
    assert gate.main(["--repo-root", str(tmp_path), "--all"]) == 1


def test_a_guard_row_blocks_even_beside_an_acknowledged_row(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, base_defines_nothing: list[set[str]]
) -> None:
    _ledger(tmp_path, [_ack()])
    tripwire = _row("full_resume_a", "model_transport_tripwire", "model_transport_touched", track="guard")
    _flow(monkeypatch, tmp_path, [_draft_row(), tripwire], [_base_row()])
    assert gate.main(["--repo-root", str(tmp_path), "--all"]) == 1


def test_a_changed_ledger_makes_the_stage_apply() -> None:
    assert gate.applies([gate.ACK_LEDGER_REL])


def test_base_defined_gate_ids_reads_base_sources_but_not_the_copied_harness(tmp_path: Path) -> None:
    assert gate.base_defined_gate_ids(tmp_path, {"x2_new_ruling"}) is None
    src = tmp_path / "resume_graph_engine/src/apps_rg/runtime/validators"
    src.mkdir(parents=True)
    (src / "old.py").write_text('GATE = "x2_old_gate"\n', encoding="utf-8")
    harness = tmp_path / "resume_graph_engine/src/apps_rg/runtime/contracts"
    harness.mkdir(parents=True)
    (harness / "x2_gate_ids.py").write_text('ALIASES = {"x2_new_ruling": "x2_new_ruling"}\n', encoding="utf-8")
    assert gate.base_defined_gate_ids(tmp_path, {"x2_new_ruling", "x2_old_gate"}) == {"x2_old_gate"}


def test_the_new_gate_origin_is_the_replay_harness_origin() -> None:
    from apps_rg.runtime.model_free_preflight.runner import GATE_ORIGIN_NEW

    assert gate.NEW_GATE_ORIGIN == GATE_ORIGIN_NEW


def test_the_repository_ledger_is_valid() -> None:
    acks, errors = gate.load_acknowledgments(gate._REPO_ROOT)
    assert errors == []
    for ack in acks:
        assert ack.gate_id.startswith("x2_") and ack.run_id.startswith("full_resume_")


# --- corrected checks: a gate that refused a correct saved draft live and passes it today -------------

_DRAFT_WORDS = "from 8 to 28 engineers"
_TEST_FILE = "resume_graph_engine/tests/unit/test_corrected.py"
_PROOF = "import pytest\n\ndef test_wrong_figure_refused():\n    assert True\n"


def _flip_row(gate_id: str = "x2_binding", change: str = "passes_now", **overrides: object) -> dict:
    row = _row("full_resume_a", gate.FLIP_STAGE, f"{gate_id}:{change}", track="drafts")
    row["section"] = "unify_bullets"
    row.update(overrides)
    return row


def _replay_row(gates: tuple[str, ...] = ("x2_a", "x2_binding")) -> dict:
    row = _draft_row(status="PASS", replayed=list(gates))
    row["section"] = "unify_bullets"
    return row


def _entry(**overrides: str) -> dict:
    return {
        "run_id": "full_resume_a",
        "section": "unify_bullets",
        "gate_id": "x2_binding",
        "draft_quote": _DRAFT_WORDS,
        "why_the_refusal_was_wrong": "the verified statement gives this range",
        "still_refuses_test": f"{_TEST_FILE}::test_wrong_figure_refused",
        **overrides,
    }


def _corrections(tmp_path: Path, *entries: dict, raw: object = None) -> None:
    path = tmp_path / gate.CORRECTION_LEDGER_REL
    path.parent.mkdir(parents=True, exist_ok=True)
    doc = raw if raw is not None else {"schema": gate.CORRECTION_SCHEMA, "corrected_checks": list(entries)}
    path.write_text(json.dumps(doc), encoding="utf-8")


@pytest.fixture
def corrected(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    """A saved draft, an engine source defining the gate and the test that proves it still refuses."""
    lane = tmp_path / "full_resume_a" / "lanes" / "unify_bullets"
    lane.mkdir(parents=True)
    (lane / "x2_gate_outputs.json").write_text("{}", encoding="utf-8")
    (lane / "parsed_output.json").write_text(json.dumps({"bullets": [{"bullet_text": f"Grew the team {_DRAFT_WORDS}."}]}), encoding="utf-8")
    # Source facts travel in l2_output.json; words found only there are not the draft's.
    (lane / "l2_output.json").write_text(json.dumps({"facts": ["words only a source states"]}), encoding="utf-8")
    source = tmp_path / "resume_graph_engine/src/apps_rg/binding.py"
    source.parent.mkdir(parents=True)
    source.write_text('GATE = "x2_binding"\n', encoding="utf-8")
    proof = tmp_path / _TEST_FILE
    proof.parent.mkdir(parents=True)
    proof.write_text(_PROOF, encoding="utf-8")
    return tmp_path


def _correction_verdict(monkeypatch: pytest.MonkeyPatch, root: Path, rows: list[dict] | None = None) -> int:
    _flow(monkeypatch, root, rows if rows is not None else [_flip_row(), _replay_row()], [_replay_row()])
    return gate.main(["--repo-root", str(root), "--all"])


def test_a_proven_corrected_check_passes_and_is_reported_on_its_own(
    monkeypatch: pytest.MonkeyPatch, corrected: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _corrections(corrected, _entry())
    assert _correction_verdict(monkeypatch, corrected) == 0
    out = capsys.readouterr().out
    assert "corrected check, not blocking" in out and _DRAFT_WORDS in out


def test_a_flip_without_an_entry_blocks(monkeypatch: pytest.MonkeyPatch, corrected: Path) -> None:
    assert _correction_verdict(monkeypatch, corrected) == 1


def test_a_second_flipped_gate_blocks_beside_a_proven_one(
    monkeypatch: pytest.MonkeyPatch, corrected: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _corrections(corrected, _entry())
    assert _correction_verdict(monkeypatch, corrected, [_flip_row(), _flip_row("x2_a"), _replay_row()]) == 1
    assert "x2_a:passes_now" in capsys.readouterr().err


def test_a_row_carrying_two_flips_is_not_covered_by_one_entry(monkeypatch: pytest.MonkeyPatch, corrected: Path) -> None:
    _corrections(corrected, _entry())
    both = _flip_row(gate_ids=["x2_a:passes_now", "x2_binding:passes_now"])
    assert _correction_verdict(monkeypatch, corrected, [both, _replay_row()]) == 1


def test_a_gate_no_longer_run_cannot_be_accepted(monkeypatch: pytest.MonkeyPatch, corrected: Path) -> None:
    _corrections(corrected, _entry())
    assert _correction_verdict(monkeypatch, corrected, [_flip_row(change="no_longer_checked"), _replay_row(("x2_a",))]) == 1


@pytest.mark.parametrize("rows", [[_flip_row()], [_flip_row(), _replay_row(("x2_a",))]])
def test_the_replay_must_show_the_gate_still_runs(
    monkeypatch: pytest.MonkeyPatch, corrected: Path, capsys: pytest.CaptureFixture[str], rows: list[dict]
) -> None:
    _corrections(corrected, _entry())
    assert _correction_verdict(monkeypatch, corrected, rows) == 1
    assert "the replay does not run this gate on this draft" in capsys.readouterr().err


def test_a_gate_deleted_from_the_engine_cannot_be_accepted(
    monkeypatch: pytest.MonkeyPatch, corrected: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _corrections(corrected, _entry())
    (corrected / "resume_graph_engine/src/apps_rg/binding.py").write_text("GATE = None\n", encoding="utf-8")
    assert _correction_verdict(monkeypatch, corrected) == 1
    assert "no engine source defines this gate" in capsys.readouterr().err


@pytest.mark.parametrize("quote", ["from 8 to 38 engineers", "words only a source states"])
def test_the_quote_must_be_in_the_saved_draft(
    monkeypatch: pytest.MonkeyPatch, corrected: Path, capsys: pytest.CaptureFixture[str], quote: str
) -> None:
    _corrections(corrected, _entry(draft_quote=quote))
    assert _correction_verdict(monkeypatch, corrected) == 1
    assert "is not in the saved draft" in capsys.readouterr().err


def test_a_missing_saved_draft_cannot_be_quoted(monkeypatch: pytest.MonkeyPatch, corrected: Path) -> None:
    _corrections(corrected, _entry())
    (corrected / "full_resume_a/lanes/unify_bullets/parsed_output.json").unlink()
    assert _correction_verdict(monkeypatch, corrected) == 1


@pytest.mark.parametrize("rows", [[_replay_row()], [_flip_row(section="ibm_bullets"), _replay_row()]])
def test_a_stale_or_unmatched_correction_fails(
    monkeypatch: pytest.MonkeyPatch, corrected: Path, capsys: pytest.CaptureFixture[str], rows: list[dict]
) -> None:
    _corrections(corrected, _entry())
    branch_rc = 1 if len(rows) > 1 else 0
    _flow(monkeypatch, corrected, rows, [_replay_row()], branch_rc=branch_rc)
    assert gate.main(["--repo-root", str(corrected), "--all"]) == 1
    assert "matches no such verdict flip" in capsys.readouterr().err


def test_a_correction_for_a_run_not_replayed_forgives_nothing(
    monkeypatch: pytest.MonkeyPatch, corrected: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _corrections(corrected, _entry(run_id="full_resume_elsewhere"))
    assert _correction_verdict(monkeypatch, corrected) == 1
    assert "corrected check not replayed" in capsys.readouterr().out


def test_a_guard_row_is_never_accepted_as_a_correction(monkeypatch: pytest.MonkeyPatch, corrected: Path) -> None:
    _corrections(corrected, _entry())
    assert _correction_verdict(monkeypatch, corrected, [_flip_row(), _flip_row(track="guard"), _replay_row()]) == 1


def test_a_corrected_check_does_not_cover_a_new_failure_of_the_same_gate(monkeypatch: pytest.MonkeyPatch, corrected: Path) -> None:
    _corrections(corrected, _entry())
    failing = _draft_row("x2_binding", replayed=["x2_a", "x2_binding"])
    assert _correction_verdict(monkeypatch, corrected, [_flip_row(), _replay_row(), failing]) == 1


@pytest.mark.parametrize(
    ("source", "reference"),
    [
        (_PROOF, f"{_TEST_FILE}::test_gone"),
        (_PROOF, "resume_graph_engine/tests/unit/test_gone.py::test_wrong_figure_refused"),
        (_PROOF, "tests/unit/test_corrected.py::test_wrong_figure_refused"),
        (_PROOF, "resume_graph_engine/tests/../tests/unit/test_corrected.py::test_wrong_figure_refused"),
        (_PROOF, _TEST_FILE),
        (_PROOF.replace("def ", '@pytest.mark.skip(reason="x")\ndef '), f"{_TEST_FILE}::test_wrong_figure_refused"),
        (_PROOF.replace("def ", 'pytestmark = pytest.mark.skip(reason="x")\n\ndef '), f"{_TEST_FILE}::test_wrong_figure_refused"),
        (_PROOF.replace("assert True", "pass"), f"{_TEST_FILE}::test_wrong_figure_refused"),
    ],
)
def test_the_named_test_must_exist_and_assert(
    monkeypatch: pytest.MonkeyPatch, corrected: Path, source: str, reference: str
) -> None:
    (corrected / _TEST_FILE).write_text(source, encoding="utf-8")
    _corrections(corrected, _entry(still_refuses_test=reference))
    assert _correction_verdict(monkeypatch, corrected) == 1


@pytest.mark.parametrize(
    "ledger",
    [
        [],
        {"schema": gate.ACK_SCHEMA, "corrected_checks": []},
        {"schema": gate.CORRECTION_SCHEMA, "corrected_checks": [_entry(), _entry()]},
        {"schema": gate.CORRECTION_SCHEMA, "corrected_checks": [{**_entry(), "track": "guard"}]},
        *(
            {"schema": gate.CORRECTION_SCHEMA, "corrected_checks": [{k: v for k, v in _entry().items() if k != field}]}
            for field in gate.CORRECTION_FIELDS
        ),
        *({"schema": gate.CORRECTION_SCHEMA, "corrected_checks": [_entry(**{field: " "})]} for field in gate.CORRECTION_FIELDS),
        *({"schema": gate.CORRECTION_SCHEMA, "corrected_checks": [_entry(**{field: "*"})]} for field in ("run_id", "section", "gate_id")),
        {"schema": gate.CORRECTION_SCHEMA, "corrected_checks": [_entry(gate_id="x2_a,x2_binding")]},
        {"schema": gate.CORRECTION_SCHEMA, "corrected_checks": [_entry(draft_quote="8 to 28")]},
    ],
)
def test_an_invalid_corrected_check_ledger_fails_even_with_no_fail_row(
    monkeypatch: pytest.MonkeyPatch, corrected: Path, capsys: pytest.CaptureFixture[str], ledger: object
) -> None:
    _corrections(corrected, raw=ledger)
    _flow(monkeypatch, corrected, [_replay_row()], None, branch_rc=0)
    assert gate.main(["--repo-root", str(corrected), "--all"]) == 1
    assert "invalid corrected-check ledger" in capsys.readouterr().err


def test_an_earlier_attempt_is_quoted_from_its_own_draft(corrected: Path) -> None:
    attempt = corrected / "full_resume_a/modular_r4/sections/unify_bullets/real/p_1"
    attempt.mkdir(parents=True)
    (attempt / "x2_gate_outputs.json").write_text("{}", encoding="utf-8")
    (attempt / "parsed_output.json").write_text(json.dumps({"text": "an earlier draft"}), encoding="utf-8")
    run = corrected / "full_resume_a"
    assert gate.draft_states(run, "unify_bullets@p_1", "an earlier draft")
    assert not gate.draft_states(run, "unify_bullets@p_1", _DRAFT_WORDS)
    assert not gate.draft_states(run, "unify_bullets", "an earlier draft")


def test_a_changed_correction_ledger_makes_the_stage_apply() -> None:
    assert gate.applies([gate.CORRECTION_LEDGER_REL])


def test_the_flip_names_match_the_replay_harness() -> None:
    from apps_rg.runtime.model_free_preflight import draft_checks
    from apps_rg.runtime.model_free_preflight.contracts import FAIL, TRACK_DRAFTS, RowSink

    sink = RowSink("full_resume_a")
    draft_checks.verdict_flips(sink, "unify_bullets", [{"gate_id": "x2_binding", "pass": True}], {"x2_binding": {"pass": False}}, {})
    (row,) = sink.rows
    entry = gate.CorrectedCheck(**_entry())
    assert row.status == FAIL and (TRACK_DRAFTS, draft_checks.FLIP_STAGE) == (gate.FLIP_TRACK, gate.FLIP_STAGE)
    assert (row.run_id, row.track, row.stage, row.section, tuple(row.gate_ids)) == entry.key


def test_the_repository_corrected_check_ledger_is_valid() -> None:
    entries, errors = gate.load_corrected_checks(gate._REPO_ROOT)
    assert errors == []
    assert [(entry.run_id, entry.section, entry.gate_id) for entry in entries] == [
        ("full_resume_a452a17305bc", "unify_bullets", "x2_resume_graph_claim_binding")
    ]


# --- withdrawn results: the operator took a result away after a saved draft stated it -----------------

_WITHDRAWN_QUOTE = "reduced false positives by 20%"
_RULING = "The operator ruled on 12/23/2026 that this result is not IBM's."
_METRIC_GATE = "x2_ibm_metric_outcome_id_required_when_has_metric"


def _withdrawn_row(*bullets: str, **overrides: object) -> dict:
    row = _row("full_resume_a", "x2_saved_drafts", _METRIC_GATE, track="drafts")
    named = [f"{bullet}:invalid_metric_outcome_ids" for bullet in bullets or ("bul_ibm_003",)]
    row.update(section="ibm_bullets", reasons=[f"{_METRIC_GATE} (validator drift): Unsupported metric outcome binding: {named}"])
    row.update(overrides)
    return row


def _withdrawn_entry(**overrides: str) -> dict:
    return {
        "run_id": "full_resume_a",
        "section": "ibm_bullets",
        "gate_id": _METRIC_GATE,
        "bullet_id": "bul_ibm_003",
        "metric_id": "metric_taken_back",
        "draft_quote": _WITHDRAWN_QUOTE,
        "ruling": _RULING,
        **overrides,
    }


def _withdrawn_ledger(root: Path, *entries: dict, raw: object = None) -> None:
    path = root / gate.WITHDRAWN_LEDGER_REL
    path.parent.mkdir(parents=True, exist_ok=True)
    doc = raw if raw is not None else {"schema": gate.WITHDRAWN_SCHEMA, "withdrawn_results": list(entries)}
    path.write_text(json.dumps(doc), encoding="utf-8")


def _career_facts(checkout: Path, *, approved: bool, reason: str = _RULING) -> None:
    path = checkout / gate.CAREER_BUNDLE_GLOB.replace("*", "ibm")
    path.parent.mkdir(parents=True, exist_ok=True)
    node = {"approved": True} if approved else {"approved": False, "quarantine_reason": reason}
    ids = {"metric_taken_back": "result"} if approved else {}
    path.write_text(json.dumps({"metric_outcome_nodes": {"metric_taken_back": node}, "approved_metric_outcome_ids": ids}), encoding="utf-8")


def _saved_bullet(root: Path, *, text: str = f"Models that {_WITHDRAWN_QUOTE}.", metrics: tuple[str, ...] = ("metric_taken_back",)) -> None:
    lane = root / "full_resume_a/lanes/ibm_bullets"
    lane.mkdir(parents=True, exist_ok=True)
    (lane / "x2_gate_outputs.json").write_text("{}", encoding="utf-8")
    draft = {
        "bullets": [{"bullet_id": "bul_ibm_003", "bullet_text": text}, {"bullet_id": "bul_ibm_001", "bullet_text": "Another bullet."}],
        "change_log": [{"bullet_id": "bul_ibm_003", "metric_outcome_ids": list(metrics)}],
    }
    (lane / "parsed_output.json").write_text(json.dumps(draft), encoding="utf-8")


def _withdrawn_verdict(
    monkeypatch: pytest.MonkeyPatch, root: Path, rows: list[dict] | None = None, *, base_approved: bool = True
) -> int:
    _flow(monkeypatch, root, rows or [_withdrawn_row()], [])

    def base_checkout(repo_root: Path, commit: str, dest: Path) -> bool:
        _career_facts(dest, approved=base_approved)
        return True

    monkeypatch.setattr(gate, "materialize_base", base_checkout)
    return gate.main(["--repo-root", str(root), "--all"])


@pytest.fixture
def withdrawn(tmp_path: Path) -> Path:
    _career_facts(tmp_path, approved=False)
    _saved_bullet(tmp_path)
    _withdrawn_ledger(tmp_path, _withdrawn_entry())
    return tmp_path


def test_a_proven_withdrawn_result_passes_and_is_reported_on_its_own(
    monkeypatch: pytest.MonkeyPatch, withdrawn: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert _withdrawn_verdict(monkeypatch, withdrawn) == 0
    out = capsys.readouterr().out
    assert "withdrawn result, not blocking" in out and _RULING in out


def test_a_withdrawn_result_without_an_entry_blocks(monkeypatch: pytest.MonkeyPatch, withdrawn: Path) -> None:
    (withdrawn / gate.WITHDRAWN_LEDGER_REL).unlink()
    assert _withdrawn_verdict(monkeypatch, withdrawn) == 1


@pytest.mark.parametrize(
    "row",
    [
        _withdrawn_row("bul_ibm_001"),
        _withdrawn_row("bul_ibm_001", "bul_ibm_003"),
        _withdrawn_row(gate_ids=[_METRIC_GATE, "x2_other"]),
        _withdrawn_row(reasons=["one fault", "another fault"]),
        _withdrawn_row(section="ibm_narrative"),
        _withdrawn_row(track="guard"),
        _withdrawn_row(run_id="full_resume_b"),
    ],
)
def test_any_other_fault_in_the_row_blocks(monkeypatch: pytest.MonkeyPatch, withdrawn: Path, row: dict) -> None:
    assert _withdrawn_verdict(monkeypatch, withdrawn, [row]) == 1


def test_another_failing_row_blocks_beside_a_withdrawn_result(
    monkeypatch: pytest.MonkeyPatch, withdrawn: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    other = _row("full_resume_a", "x2_saved_drafts", "x2_other", track="drafts")
    assert _withdrawn_verdict(monkeypatch, withdrawn, [_withdrawn_row(), other]) == 1
    assert "x2_other" in capsys.readouterr().err


@pytest.mark.parametrize(
    "draft", [{"text": "Models that helped banks."}, {"metrics": ("metric_taken_back", "metric_unknown")}, {"metrics": ()}]
)
def test_the_saved_bullet_must_state_the_quote_and_bind_only_that_metric(
    monkeypatch: pytest.MonkeyPatch, withdrawn: Path, capsys: pytest.CaptureFixture[str], draft: dict
) -> None:
    _saved_bullet(withdrawn, **draft)
    assert _withdrawn_verdict(monkeypatch, withdrawn) == 1
    assert "the saved bullet does not state the quote and bind this metric alone" in capsys.readouterr().err


@pytest.mark.parametrize("facts", [{"approved": True}, {"approved": False, "reason": "Unverified synthetic count."}])
def test_the_career_facts_must_hold_the_metric_back_under_that_ruling(
    monkeypatch: pytest.MonkeyPatch, withdrawn: Path, capsys: pytest.CaptureFixture[str], facts: dict
) -> None:
    _career_facts(withdrawn, **facts)
    assert _withdrawn_verdict(monkeypatch, withdrawn) == 1
    assert "do not hold this metric back under that ruling" in capsys.readouterr().err


def test_a_metric_the_base_never_approved_was_not_withdrawn(
    monkeypatch: pytest.MonkeyPatch, withdrawn: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert _withdrawn_verdict(monkeypatch, withdrawn, base_approved=False) == 1
    assert "the base's career facts did not approve this metric" in capsys.readouterr().err


def test_a_stale_withdrawn_result_fails_the_stage(
    monkeypatch: pytest.MonkeyPatch, withdrawn: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _flow(monkeypatch, withdrawn, [_row("full_resume_a", "x2_saved_drafts", "x2_a", status="PASS")], None, branch_rc=0)
    assert gate.main(["--repo-root", str(withdrawn), "--all"]) == 1
    assert "withdrawn result matches no FAIL row" in capsys.readouterr().err


@pytest.mark.parametrize(
    "ledger",
    [
        [],
        {"schema": gate.ACK_SCHEMA, "withdrawn_results": []},
        *(
            {"schema": gate.WITHDRAWN_SCHEMA, "withdrawn_results": [entry]}
            for entry in (
                {**_withdrawn_entry(), "track": "guard"},
                {k: v for k, v in _withdrawn_entry().items() if k != "ruling"},
                _withdrawn_entry(gate_id="*"),
                _withdrawn_entry(bullet_id="bul_ibm_001,bul_ibm_003"),
                _withdrawn_entry(draft_quote="by 20%"),
                _withdrawn_entry(ruling="Not in the ledger."),
            )
        ),
        {"schema": gate.WITHDRAWN_SCHEMA, "withdrawn_results": [_withdrawn_entry(), _withdrawn_entry(bullet_id="bul_ibm_001")]},
    ],
)
def test_an_invalid_withdrawn_result_ledger_fails_the_stage(
    monkeypatch: pytest.MonkeyPatch, withdrawn: Path, capsys: pytest.CaptureFixture[str], ledger: object
) -> None:
    _withdrawn_ledger(withdrawn, raw=ledger)
    assert _withdrawn_verdict(monkeypatch, withdrawn) == 1
    assert "invalid withdrawn-result ledger" in capsys.readouterr().err


def test_a_changed_withdrawn_result_ledger_makes_the_stage_apply() -> None:
    assert gate.applies([gate.WITHDRAWN_LEDGER_REL])


def test_the_repository_withdrawn_result_ledger_holds_one_ruled_entry() -> None:
    (entry,), errors = gate.load_withdrawn_results(gate._REPO_ROOT)
    assert errors == []
    assert (entry.run_id, entry.section, entry.bullet_id) == ("full_resume_a7df330a02c9", "ibm_bullets", "bul_ibm_003")
    node, approved = gate.career_metric(gate._REPO_ROOT, entry.metric_id) or ({}, True)
    assert not approved and node["quarantine_reason"] == entry.ruling


# --- changed headline limits: the operator changed them after a headline was drafted -------------------

_OLD_LIMITS = {"HEADLINE_SEGMENT_COUNT": 4, "HEADLINE_WORD_MIN": 10, "HEADLINE_WORD_MAX": 14, "HEADLINE_MAX_CHARS": 140}
_NEW_LIMITS = {"HEADLINE_SEGMENT_COUNT": 3, "HEADLINE_WORD_MIN": 8, "HEADLINE_WORD_MAX": 10, "HEADLINE_MAX_CHARS": 85}
_OLD_HEADLINE = "Enterprise AI Leader | Agentic Delivery Platforms | Decision Intelligence Systems | Regulated AI Governance"
_LIMIT_GATES = ["x2_headline_pipe_segments", "x2_headline_word_count"]
_DRIFT_GATE = "prompt_drift:headline_max_chars:saved=140:check=85"


def _limit_row(*gates: str, **overrides: object) -> dict:
    row = _row("full_resume_a", "x2_saved_drafts", "", track="drafts")
    row.update(section="headline", gate_ids=list(gates or _LIMIT_GATES), reasons=["the headline breaks a limit"])
    return {**row, **overrides}


_DRIFT_ROW = _limit_row(_DRIFT_GATE, stage="prompt_drift")


def _limit_ledger(root: Path, **overrides: object) -> None:
    path = root / gate.CHANGED_LIMIT_LEDGER_REL
    path.parent.mkdir(parents=True, exist_ok=True)
    entry = {"run_id": "full_resume_a", "saved_headline": _OLD_HEADLINE, "gate_ids": [*_LIMIT_GATES, _DRIFT_GATE]}
    doc = {
        "schema": gate.CHANGED_LIMIT_SCHEMA,
        "ruling": "The operator ruled on 12/25/2026 that a headline has three parts.",
        "old_limits": _OLD_LIMITS,
        "new_limits": _NEW_LIMITS,
        "saved_headlines": [{**entry, **overrides.pop("entry", {})}],  # type: ignore[dict-item]
        **overrides,
    }
    path.write_text(json.dumps(doc), encoding="utf-8")


def _limit_sources(checkout: Path, limits: dict[str, int]) -> None:
    for rel, names in zip(gate.HEADLINE_LIMIT_SOURCES, (list(limits)[1:], list(limits)[:1]), strict=True):
        path = checkout / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("".join(f"{name}: int = {limits[name]}\n" for name in names), encoding="utf-8")


def _old_headline(root: Path, text: str = _OLD_HEADLINE) -> None:
    lane = root / "full_resume_a/lanes/headline"
    lane.mkdir(parents=True, exist_ok=True)
    (lane / "x2_gate_outputs.json").write_text("{}", encoding="utf-8")
    (lane / "parsed_output.json").write_text(json.dumps({"parsed": {"headline_line": text}, "parse_status": "ok"}), encoding="utf-8")


def _limit_verdict(
    monkeypatch: pytest.MonkeyPatch, root: Path, rows: list[dict] | None = None, *, base: dict[str, int] = _OLD_LIMITS
) -> int:
    _flow(monkeypatch, root, rows or [_limit_row(), _DRIFT_ROW], [])

    def base_checkout(repo_root: Path, commit: str, dest: Path) -> bool:
        _limit_sources(dest, base)
        return True

    monkeypatch.setattr(gate, "materialize_base", base_checkout)
    return gate.main(["--repo-root", str(root), "--all"])


@pytest.fixture
def old_headline(tmp_path: Path) -> Path:
    _limit_sources(tmp_path, _NEW_LIMITS)
    _old_headline(tmp_path)
    _limit_ledger(tmp_path)
    return tmp_path


def test_a_listed_headline_written_to_the_old_limits_passes_and_is_reported(
    monkeypatch: pytest.MonkeyPatch, old_headline: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert _limit_verdict(monkeypatch, old_headline) == 0
    out = capsys.readouterr().out
    assert "changed headline limits, not blocking" in out and _OLD_HEADLINE in out


def test_an_old_headline_without_the_ledger_blocks(monkeypatch: pytest.MonkeyPatch, old_headline: Path) -> None:
    (old_headline / gate.CHANGED_LIMIT_LEDGER_REL).unlink()
    assert _limit_verdict(monkeypatch, old_headline) == 1


@pytest.mark.parametrize(
    "row",
    [
        _limit_row(*_LIMIT_GATES, "x2_headline_pillar_names_its_statement"),
        _limit_row(*_LIMIT_GATES, "x2_headline_no_hyphenated_words"),
        _limit_row(section="executive_summary"),
        _limit_row(track="guard"),
        _limit_row(stage="x2_verdict_flip"),
        _limit_row(run_id="full_resume_b"),
    ],
)
def test_a_headline_exception_covers_no_other_check_section_or_run(
    monkeypatch: pytest.MonkeyPatch, old_headline: Path, row: dict
) -> None:
    assert _limit_verdict(monkeypatch, old_headline, [_limit_row(), _DRIFT_ROW, row]) == 1


@pytest.mark.parametrize(
    "text",
    [
        "Enterprise AI Leader | Another Saved Headline | Decision Intelligence Systems | Regulated AI Governance",
        "AI Leader | Agentic Delivery Platforms | Regulated AI Governance",
        "Enterprise AI Leader | Agentic Delivery | Decision Systems | Governed Platforms | Regulated AI Governance",
    ],
)
def test_only_the_quoted_headline_that_kept_the_old_limits_is_excepted(
    monkeypatch: pytest.MonkeyPatch, old_headline: Path, text: str
) -> None:
    _old_headline(old_headline, text)
    assert _limit_verdict(monkeypatch, old_headline) == 1
    if text.count(" | ") != 3:  # quoting it does not help: it never met the old limits, or it meets the new ones
        _limit_ledger(old_headline, entry={"saved_headline": text})
        assert _limit_verdict(monkeypatch, old_headline) == 1


def test_the_quote_is_the_final_headline_the_replay_checks_not_an_earlier_draft(
    monkeypatch: pytest.MonkeyPatch, old_headline: Path
) -> None:
    final = "Enterprise AI Leader | Orchestration Systems | Production Agentic Architecture | Governed Decision Systems"
    path = old_headline / "full_resume_a/lanes/headline/l2_output.json"
    path.write_text(json.dumps({"headline_line": final}), encoding="utf-8")
    assert _limit_verdict(monkeypatch, old_headline) == 1
    _limit_ledger(old_headline, entry={"saved_headline": final})
    assert _limit_verdict(monkeypatch, old_headline) == 0


def test_the_limits_must_really_have_changed_between_the_base_and_the_branch(
    monkeypatch: pytest.MonkeyPatch, old_headline: Path
) -> None:
    assert _limit_verdict(monkeypatch, old_headline, base=_NEW_LIMITS) == 1
    _limit_sources(old_headline, {**_NEW_LIMITS, "HEADLINE_MAX_CHARS": 60})
    assert _limit_verdict(monkeypatch, old_headline) == 1


def test_an_exception_for_a_check_that_no_longer_fails_must_be_removed(
    monkeypatch: pytest.MonkeyPatch, old_headline: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert _limit_verdict(monkeypatch, old_headline, [_limit_row()]) == 1
    assert "does not fail on the branch (remove it)" in capsys.readouterr().err
    _flow(monkeypatch, old_headline, [_limit_row(status="PASS")], None, branch_rc=0)
    assert gate.main(["--repo-root", str(old_headline), "--all"]) == 1


@pytest.mark.parametrize(
    "change",
    [
        {"schema": gate.ACK_SCHEMA},
        {"ruling": "Shorter is better."},
        {"new_limits": _OLD_LIMITS},
        {"old_limits": {"HEADLINE_SEGMENT_COUNT": 4}},
        {"entry": {"run_id": "full_resume_*"}},
        {"entry": {"saved_headline": "AI"}},
        {"entry": {"gate_ids": []}},
        {"entry": {"gate_ids": ["x2_headline_pillar_names_its_statement"]}},
        {"entry": {"gate_ids": ["prompt_drift:held_figure"]}},
        {"entry": {"track": "guard"}},
    ],
)
def test_an_invalid_headline_limit_ledger_fails_the_stage(
    monkeypatch: pytest.MonkeyPatch, old_headline: Path, capsys: pytest.CaptureFixture[str], change: dict
) -> None:
    _limit_ledger(old_headline, **json.loads(json.dumps(change)))
    assert _limit_verdict(monkeypatch, old_headline) == 1
    assert "invalid changed-headline-limit ledger" in capsys.readouterr().err


def test_a_changed_headline_limit_ledger_makes_the_stage_apply() -> None:
    assert gate.applies([gate.CHANGED_LIMIT_LEDGER_REL])


def test_the_repository_ledger_names_todays_headline_limits() -> None:
    ledger, errors = gate.load_changed_limits(gate._REPO_ROOT)
    assert errors == [] and ledger.headlines
    assert gate.headline_limits(gate._REPO_ROOT) == ledger.new
    for entry in ledger.headlines:
        assert gate.keeps_limits(entry.saved_headline, ledger.old or {}) and not gate.keeps_limits(entry.saved_headline, ledger.new or {})
