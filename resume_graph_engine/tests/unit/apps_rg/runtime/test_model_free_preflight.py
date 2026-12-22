"""The model-free preflight reports, never crashes, never passes on nothing, and never reaches a model.

These tests use small synthetic inputs only; the large saved runs are not needed.
"""

from __future__ import annotations

import socket
import subprocess
from pathlib import Path

import pytest

from apps_rg.runtime.model_free_preflight import runner as runner_mod
from apps_rg.runtime.model_free_preflight.cli import EXIT_FAIL, EXIT_NO_RUNS, RUN_DIRS_ENV, add_arguments, run

from apps_rg.runtime.model_free_preflight.contracts import (
    FAIL,
    INFO,
    NOT_REPLAYED,
    PASS,
    TRACK_DRAFTS,
    TRACK_GUARD,
    RowSink,
    run_verdict,
)
from apps_rg.runtime.model_free_preflight.plan_replay import (
    DERIVED_REASON,
    check_planned_competencies,
    check_planned_held_figures,
    strip_derived_narratives,
)
from apps_rg.runtime.model_free_preflight.runner import NoSavedRunsError, compare_x2, preflight_run, preflight_runs
from apps_rg.runtime.model_free_preflight.transport_guard import (
    guard_attempts,
    model_free_guard,
    orthogonal_dense_vectors,
    source_tree_stamp,
    stamp_delta,
)
from apps_rg.runtime.post_runtime_replay import NetworkExecutionBlocked, SubprocessExecutionBlocked


def main(argv: list[str]) -> int:
    """Parse ``argv`` the way the entry points do and run the preflight."""
    import argparse

    return run(add_arguments(argparse.ArgumentParser()).parse_args(argv))


def _rows(sink: RowSink, status: str) -> list:
    return [row for row in sink.rows if row.status == status]


# --------------------------------------------------------------------------- a raising stage
def test_stage_that_raises_becomes_a_fail_row_not_a_crash() -> None:
    sink = RowSink("run_x")

    def stage() -> None:
        raise ValueError("unify_narrative: allocation cannot project authority paths")

    ok, result = sink.run("recorded", "lane_proof_slice_authority", "unify_narrative", stage)

    assert (ok, result) == (False, None)
    [row] = sink.rows
    assert row.status == FAIL
    assert row.section == "unify_narrative"
    assert row.gate_ids == ("stage_raised:ValueError",)
    assert "allocation cannot project authority paths" in row.reasons[0]
    assert row.detail["traceback_tail"]
    assert run_verdict(sink.rows) == FAIL


def test_stage_that_returns_records_no_row_and_its_time() -> None:
    sink = RowSink("run_x")
    ok, result = sink.run("resolve", "plans_and_allocation", "*", lambda: 7)
    assert (ok, result) == (True, 7)
    assert sink.rows == []
    assert "resolve:plans_and_allocation" in sink.stage_seconds


# --------------------------------------------------------------------------- empty input fails closed
def test_no_saved_runs_fails_closed() -> None:
    with pytest.raises(NoSavedRunsError, match="fails closed"):
        preflight_runs([])


def test_cli_without_runs_exits_non_zero(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    monkeypatch.delenv(RUN_DIRS_ENV, raising=False)
    assert main([]) == EXIT_NO_RUNS
    assert "FAIL (fail closed)" in capsys.readouterr().err


def test_missing_or_empty_run_dir_is_a_fail_row(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    empty = tmp_path / "full_resume_empty"
    empty.mkdir()
    for path in (empty, tmp_path / "full_resume_missing"):
        result = preflight_run(path, repo_root=tmp_path, scratch_root=tmp_path / "scratch")
        assert result.verdict == FAIL
        assert result.rows[0].gate_ids == ("saved_run_unusable",)
    assert main(["--run-dir", str(empty), "--scratch-dir", str(tmp_path / "scratch")]) == EXIT_FAIL
    assert "MODEL-FREE PREFLIGHT: FAIL" in capsys.readouterr().out


def test_run_without_targeting_inputs_fails_closed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    run_dir = tmp_path / "full_resume_noinputs"
    run_dir.mkdir()
    (run_dir / "u0_receipt.json").write_text('{"target_role": "Chief AI Officer"}', encoding="utf-8")
    monkeypatch.setattr(runner_mod, "_drafts_track", lambda sink, run, scratch, **_: None)
    monkeypatch.setattr(runner_mod, "_check_graph_projection", lambda sink, repo_root: None)

    result = preflight_run(run_dir, repo_root=tmp_path, scratch_root=tmp_path / "scratch")

    assert result.verdict == FAIL
    failed = [row for row in result.rows if row.status == FAIL]
    assert [row.stage for row in failed] == ["targeting_inputs"]
    assert "job_description_text" in failed[0].reasons[0]
    skipped = {(row.track, row.stage) for row in result.rows if row.status == NOT_REPLAYED}
    assert ("recorded", "allocation") in skipped and ("resolve", "allocation") in skipped
    # Model-backed stages are listed with the reason, never skipped silently.
    assert ("inputs", "x1d_judges") in skipped and ("inputs", "drafting") in skipped


# --------------------------------------------------------------------------- scratch cleanup
def _temp_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    home = tmp_path / "temp_home"
    home.mkdir()
    monkeypatch.setattr(runner_mod.tempfile, "tempdir", str(home))
    return home


def _scratch_writer(seen: list[Path], error: Exception | None = None):
    def fake_run(path: Path, *, repo_root: Path, scratch_root: Path, drafts_only: bool = False) -> str:
        (scratch_root / path.name).mkdir()
        (scratch_root / path.name / "bundle.json").write_text("{}", encoding="utf-8")
        seen.append(scratch_root)
        if error is not None:
            raise error
        return path.name

    return fake_run


def test_own_scratch_folder_is_shared_by_the_runs_then_deleted(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    home, seen = _temp_home(tmp_path, monkeypatch), []
    monkeypatch.setattr(runner_mod, "preflight_run", _scratch_writer(seen))

    assert preflight_runs([Path("run_a"), Path("run_b")], repo_root=tmp_path) == ["run_a", "run_b"]

    assert len(seen) == 2 and seen[0] == seen[1] and seen[0].parent == home
    assert list(home.iterdir()) == []


def test_own_scratch_folder_is_deleted_when_a_replay_raises(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    home, seen = _temp_home(tmp_path, monkeypatch), []
    monkeypatch.setattr(runner_mod, "preflight_run", _scratch_writer(seen, ValueError("replay broke")))

    with pytest.raises(ValueError, match="replay broke"):
        preflight_runs([Path("run_a")], repo_root=tmp_path)

    assert len(seen) == 1
    assert list(home.iterdir()) == []


def test_a_scratch_folder_the_caller_names_is_kept(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(runner_mod, "preflight_run", _scratch_writer([]))

    preflight_runs([Path("run_a")], repo_root=tmp_path, scratch_root=tmp_path / "mine")

    assert (tmp_path / "mine" / "run_a" / "bundle.json").is_file()


# --------------------------------------------------------------------------- gate ids are reported
def test_saved_draft_comparison_names_each_gate_and_its_live_verdict() -> None:
    sink = RowSink("run_x")
    replayed = [
        {"gate_id": "x2_a", "pass": False, "failure_reason": "now fails"},
        {"gate_id": "x2_b", "pass": False, "failure_reason": "still fails"},
        {"gate_id": "x2_c", "pass": True},
        {"gate_id": "x2_new", "pass": False, "failure_reason": "added since"},
    ]
    saved = {
        "x2_a": {"gate_id": "x2_a", "pass": True},
        "x2_b": {"gate_id": "x2_b", "pass": False},
        "x2_c": {"gate_id": "x2_c", "pass": False},
        "x2_lost": {"gate_id": "x2_lost", "pass": True},
        "x2_redacted": {"gate_id": "x2_redacted", "pass": True},
    }

    compare_x2(sink, "headline", replayed, saved, {"x2_redacted": "raw draft redacted"})

    [failed] = _rows(sink, FAIL)
    assert failed.track == TRACK_DRAFTS and failed.section == "headline"
    assert failed.gate_ids == ("x2_a", "x2_b", "x2_new")
    assert "passed live: validator drift" in failed.reasons[0]
    assert "failed live too" in failed.reasons[1]
    assert "new gate since the run" in failed.reasons[2]
    # A gate that failed live and passes today is a verdict flip (draft_checks.verdict_flips), not INFO here.
    assert _rows(sink, INFO) == []
    [unreplayed] = _rows(sink, NOT_REPLAYED)
    assert unreplayed.gate_ids == ("x2_lost", "x2_redacted")


def test_a_draft_row_names_each_failed_gates_origin_and_every_gate_it_replayed() -> None:
    """Readiness stage 13 reads these to prove a FAIL comes from a check the saved run never had."""
    from apps_rg.runtime.model_free_preflight.runner import (
        GATE_ORIGIN_DRIFT,
        GATE_ORIGIN_FAILED_LIVE,
        GATE_ORIGIN_NEW,
    )

    sink = RowSink("run_x")
    replayed = [
        {"gate_id": "x2_a", "pass": False, "failure_reason": "drifted"},
        {"gate_id": "x2_b", "pass": False, "failure_reason": "still"},
        {"gate_id": "x2_c", "pass": True},
        {"gate_id": "x2_new", "pass": False, "failure_reason": "added since"},
    ]
    saved = {g: {"gate_id": g, "pass": g != "x2_b"} for g in ("x2_a", "x2_b", "x2_c")}
    compare_x2(sink, "headline", replayed, saved, {})
    [failed] = _rows(sink, FAIL)
    assert failed.detail["gate_origins"] == {
        "x2_a": GATE_ORIGIN_DRIFT,
        "x2_b": GATE_ORIGIN_FAILED_LIVE,
        "x2_new": GATE_ORIGIN_NEW,
    }
    assert failed.detail["replayed_gate_ids"] == ["x2_a", "x2_b", "x2_c", "x2_new"]


def test_a_rejected_draft_that_still_fails_agrees_with_its_live_verdict() -> None:
    """Replaying a draft the run rejected, a gate that failed live and fails today is agreement, not a FAIL."""
    sink = RowSink("run_x")
    replayed = [
        {"gate_id": "x2_b", "pass": False, "failure_reason": "still fails"},
        {"gate_id": "x2_a", "pass": False, "failure_reason": "now fails"},
    ]
    saved = {"x2_b": {"gate_id": "x2_b", "pass": False}, "x2_a": {"gate_id": "x2_a", "pass": True}}
    compare_x2(sink, "headline@p_1", replayed, saved, {}, stage="x2_saved_draft_attempts", rejected_draft=True)
    [failed] = _rows(sink, FAIL)
    assert failed.stage == "x2_saved_draft_attempts" and failed.gate_ids == ("x2_a",)
    assert failed.detail["rejected_live_and_today"] == ["x2_b"]


def _competency_rows(counts: dict[str, int]) -> list[dict]:
    rows = []
    index = 0
    for bundle, count in counts.items():
        for _ in range(count):
            index += 1
            rows.append(
                {
                    "section_id": "competencies",
                    "claim_unit_id": f"competencies:skill:{index:02d}",
                    "competency_bundle_id": bundle,
                    "skill_id": f"skill_{index:02d}",
                    "skill_label": f"capability {index}",
                    "fact_id": f"fact_{index:02d}",
                }
            )
    return rows


_BUNDLES = (
    "ccb_agentic_platforms",
    "ccb_runtime_governance",
    "ccb_retrieval_context_engineering",
    "ccb_llmops_reliability",
    "ccb_distributed_systems_engineering",
    "ccb_platform_productization",
    "ccb_engineering_leadership",
)


def test_planned_competencies_report_the_generic_category_gate() -> None:
    # The run 45 shape: the seniority layout planned one term under a generic taxonomy label.
    counts = {bundle: 3 for bundle in _BUNDLES} | {"ccb_retrieval_context_engineering": 1}
    sink = RowSink("run_x")
    check_planned_competencies(sink, "recorded", _competency_rows(counts), seniority_dropped=["competencies:skill:03"])

    [failed] = _rows(sink, FAIL)
    assert failed.gate_ids == ("x2_competencies_generic_category_blocked_without_graph",)
    assert "technology strategy & innovation" in failed.reasons[0]
    assert "competencies:skill:03" in failed.reasons[-1]
    assert failed.detail["planned_layout"]["ccb_retrieval_context_engineering"] == "Technology Strategy & Innovation (1)"


def test_planned_competencies_pass_when_every_category_is_full() -> None:
    counts = {bundle: 3 for bundle in _BUNDLES}
    sink = RowSink("run_x")
    check_planned_competencies(sink, "recorded", _competency_rows(counts))
    assert [row.status for row in sink.rows if row.status != INFO] == [PASS]


def test_planned_held_figure_reports_the_ibm_hold_gate() -> None:
    sink = RowSink("run_x")
    rows = [
        {"section_id": "ibm_narrative", "claim_unit_id": "ibm_narrative:derived:01", "metric_text": "cut cycle time 50%"},
        {"section_id": "ibm_narrative", "claim_unit_id": "ibm_narrative:derived:02", "metric_text": ""},
    ]
    check_planned_held_figures(sink, "recorded", "ibm_narrative", rows)
    [failed] = sink.rows
    assert failed.status == FAIL
    assert failed.gate_ids == ("x2_ibm_narrative_hold_metric_forbidden",)
    assert failed.reasons == ("ibm_narrative:derived:01: 50%",)


def test_strip_derived_narratives_keeps_the_solver_picks() -> None:
    plan = {
        "assignments": [
            {"section_id": "unify_bullets", "candidate_id": "a"},
            {"section_id": "unify_narrative", "candidate_id": "b"},
        ],
        "candidate_decisions": [
            {"candidate_id": "a", "reason_codes": ["selected"]},
            {"candidate_id": "b", "reason_codes": [DERIVED_REASON]},
        ],
    }
    out = strip_derived_narratives(plan)
    assert [row["candidate_id"] for row in out["assignments"]] == ["a"]
    assert [row["candidate_id"] for row in out["candidate_decisions"]] == ["a"]
    assert len(plan["assignments"]) == 2  # the recorded plan is not mutated


# --------------------------------------------------------------------------- the model tripwire
def test_guard_blocks_child_processes_and_sockets_and_counts_them() -> None:
    from apps_rg.runtime.quality import overlap_engine

    original = overlap_engine._default_dense_embedder
    with model_free_guard() as guard:
        assert overlap_engine._default_dense_embedder is orthogonal_dense_vectors
        with pytest.raises(SubprocessExecutionBlocked):
            subprocess.run(["claude", "-p", "hi"], shell=False, timeout=5, check=False)
        with pytest.raises(NetworkExecutionBlocked):
            socket.getaddrinfo("api.anthropic.com", 443)
        attempts = guard_attempts(guard)
    assert attempts == {"subprocess_attempts": 1, "network_attempts": 1}
    assert overlap_engine._default_dense_embedder is original


def test_touching_a_model_transport_fails_the_run(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    run_dir = tmp_path / "full_resume_tripwire"
    run_dir.mkdir()
    (run_dir / "u0_receipt.json").write_text('{"target_role": "Chief AI Officer"}', encoding="utf-8")

    def drafts_track_that_calls_a_model(sink: RowSink, run, scratch: Path, **_: object) -> None:
        # A stage that swallows the block still cannot hide it: the guard counted the attempt.
        sink.run(TRACK_DRAFTS, "x2_saved_drafts", "headline", lambda: subprocess.run(["agy", "judge"], shell=False, timeout=5, check=False))

    monkeypatch.setattr(runner_mod, "_drafts_track", drafts_track_that_calls_a_model)
    result = preflight_run(run_dir, repo_root=tmp_path, scratch_root=tmp_path / "scratch")

    [tripwire] = [row for row in result.rows if row.track == TRACK_GUARD and row.stage == "model_transport_tripwire"]
    assert tripwire.status == FAIL
    assert tripwire.gate_ids == ("model_transport_touched",)
    assert tripwire.reasons == ("subprocess_attempts=1",)


def test_dense_stand_in_vectors_are_orthogonal() -> None:
    vectors = orthogonal_dense_vectors(["a", "b", "c"])
    for i, left in enumerate(vectors):
        for j, right in enumerate(vectors):
            assert sum(x * y for x, y in zip(left, right)) == (1.0 if i == j else 0.0)


def test_source_stamp_detects_a_changed_saved_run(tmp_path: Path) -> None:
    (tmp_path / "x2_gate_outputs.json").write_text("{}", encoding="utf-8")
    before = source_tree_stamp(tmp_path)
    (tmp_path / "x2_gate_outputs.json").write_text('{"gates": []}', encoding="utf-8")
    (tmp_path / "new.json").write_text("{}", encoding="utf-8")
    delta = stamp_delta(before, source_tree_stamp(tmp_path))
    assert delta == {"added": ["new.json"], "removed": [], "changed": ["x2_gate_outputs.json"]}


def test_a_checkout_without_the_graph_projection_fails_the_guard(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Live runs read the projection, so replaying without it is an environment fault, never a pass."""
    monkeypatch.setenv("APPS_RG_AUGMENTED_SKILLS_GRAPH_SQLITE_PATH", str(tmp_path / "missing.sqlite"))
    sink = runner_mod.RowSink("full_resume_x")
    runner_mod._check_graph_projection(sink, tmp_path)
    [row] = sink.rows
    assert (row.track, row.stage, row.status) == ("guard", "graph_projection_present", "FAIL")
    assert row.gate_ids == ("graph_projection_missing",)


def test_a_projection_that_is_not_current_fails_the_guard(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A file at the path is not enough: a live run validates the projection, so the replay does too."""
    graph_db = tmp_path / "augmented_skills_graph.sqlite"
    graph_db.write_bytes(b"projection")
    monkeypatch.setenv("APPS_RG_AUGMENTED_SKILLS_GRAPH_SQLITE_PATH", str(graph_db))
    sink = runner_mod.RowSink("full_resume_x")
    runner_mod._check_graph_projection(sink, tmp_path)
    [row] = sink.rows
    assert (row.track, row.status, row.gate_ids) == ("guard", "FAIL", ("graph_projection_stale",))
    assert "not current" in row.reasons[0]


def test_a_current_projection_passes_the_guard(monkeypatch: pytest.MonkeyPatch) -> None:
    from apps_rg.fact_inventory.skills_graph.storage import default_graph_sqlite_path
    from apps_rg.runtime.runtime_proof_layout import find_repo_root

    root = find_repo_root()
    if not default_graph_sqlite_path(root).is_file():
        pytest.skip(reason="this checkout has no seeded skills graph projection")
    validated: list[Path] = []
    monkeypatch.setattr(
        "apps_rg.runtime.c03_graph_sqlite_context.require_c03_graph_sqlite",
        lambda repo_root, db_path: validated.append(db_path),
    )
    sink = runner_mod.RowSink("full_resume_x")
    runner_mod._check_graph_projection(sink, root)
    assert [row.status for row in sink.rows] == ["PASS"]
    assert validated == [default_graph_sqlite_path(root)]
