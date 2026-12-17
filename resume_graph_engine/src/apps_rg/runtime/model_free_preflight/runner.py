"""Run the model-free preflight over saved runs and collect one row per stage, section and gate.

Stage map of a live run (``python -m apps_rg run``) and what the preflight does with each:

| Stage | Kind | Preflight |
|---|---|---|
| research brief (apps_research) | model | saved brief read as input |
| C0.3 section plans | deterministic | rebuilt (resolve track) |
| JD relevance annotation | embedding model | resolve track takes the no-embedding route |
| allocation solve, seniority layout, role-scope coverage | deterministic | rebuilt (resolve track) |
| narrative derivation | deterministic | re-derived on the recorded picks and on the rebuilt ones |
| usage ledger, section evidence contracts | deterministic | rebuilt on both bundles |
| career thesis alignment | deterministic | replayed on both bundles |
| lane proof stage: slice, authority projection | deterministic | replayed per lane on both bundles |
| competencies layout | deterministic | planned layout checked by the structural X2 gates |
| prompt and contract compile | deterministic | replayed per lane from the lane's saved inputs |
| drafting, repair turns | model | saved drafts read as input |
| X2 gates | deterministic | replayed on the saved drafts; plan-level gates on both bundles |
| X2 overlap dense channel | embedding model | not replayed (lexical channels are) |
| X1D judges, coherence judge | model | not replayed |
| X3 disposition, aggregation | deterministic over judge verdicts | not replayed (needs the judges) |
"""

from __future__ import annotations

import tempfile
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable, Mapping

from apps_rg.runtime.model_free_preflight.contracts import (
    FAIL,
    INFO,
    NOT_REPLAYED,
    PASS,
    TRACK_DRAFTS,
    TRACK_GUARD,
    TRACK_INPUTS,
    TRACK_RECORDED,
    TRACK_RESOLVE,
    PreflightRow,
    RowSink,
    run_verdict,
)
from apps_rg.runtime.model_free_preflight.saved_run import (
    X2_OUTPUTS_FILE,
    SavedRun,
    SavedRunInputError,
    read_json,
    validate_run_dir,
)
from apps_rg.runtime.model_free_preflight.transport_guard import (
    DENSE_CHANNEL_NOTE,
    guard_attempts,
    model_free_guard,
    source_tree_stamp,
    stamp_delta,
)

MODEL_BACKED_STAGES: tuple[tuple[str, str], ...] = (
    ("research_brief", "model-backed (apps_research); the saved brief is the input"),
    ("jd_relevance_embeddings", "embedding model; the resolve track takes the code's no-embedding route"),
    ("drafting", "model-backed (Claude CLI); the saved drafts are the input"),
    ("x2_overlap_dense_channel", DENSE_CHANNEL_NOTE),
    ("x1d_judges", "model-backed (agy judges)"),
    ("x3_disposition_and_aggregation", "decided from judge verdicts and the coherence judge (model-backed)"),
)


class NoSavedRunsError(ValueError):
    """The preflight was given nothing to replay; it fails closed instead of passing."""


@dataclass
class RunResult:
    run_id: str
    run_dir: str
    rows: list[PreflightRow]
    seconds: float
    stage_seconds: dict[str, float] = field(default_factory=dict)
    notes: list[str] = field(default_factory=list)

    @property
    def verdict(self) -> str:
        return run_verdict(self.rows)


# --------------------------------------------------------------------------- inputs
def _check_inputs(sink: RowSink, run: SavedRun) -> bool:
    ok, _ = sink.run(TRACK_INPUTS, "targeting_inputs", "*", lambda: (run.target_role, run.jd_text, run.briefing_text))
    if not ok:
        return False
    if not run.jd_text or not run.briefing_text or not run.target_role:
        sink.add(
            TRACK_INPUTS,
            "targeting_inputs",
            "*",
            FAIL,
            gate_ids=("targeting_input_empty",),
            reasons=("the saved JD, briefing or target role is empty",),
        )
        return False
    sink.add(TRACK_INPUTS, "targeting_inputs", "*", PASS, reasons=run.notes, detail={"target_role": run.target_role})
    return True


def _check_graph_projection(sink: RowSink, repo_root: Path) -> None:
    """A live run reads the skills graph projection; without it the replay takes a route no live run takes.

    Allocation's JD relevance and every section's graph context read the gitignored projection, so a
    checkout that lacks it replays different picks and context than any live run. That is an
    environment fault, not a code finding, so it is a guard row: it fails the run whatever the base does.
    """
    from apps_rg.fact_inventory.skills_graph.storage import default_graph_sqlite_path

    graph_db = default_graph_sqlite_path(repo_root)
    if graph_db.is_file():
        sink.add(TRACK_GUARD, "graph_projection_present", "*", PASS, detail={"path": str(graph_db)})
        return
    sink.add(
        TRACK_GUARD,
        "graph_projection_present",
        "*",
        FAIL,
        gate_ids=("graph_projection_missing",),
        reasons=(
            f"the skills graph projection is missing at {graph_db}; live runs read it. Seed the checkout "
            "(tools/pr_governance.py bootstrap) or materialize the projection, then replay again",
        ),
    )


# --------------------------------------------------------------------------- allocation tracks
def _recorded_track(sink: RowSink, run: SavedRun, repo_root: Path, scratch: Path) -> None:
    from apps_rg.runtime.model_free_preflight.plan_replay import (
        changed_sections,
        rederive_recorded_bundle,
        run_bundle_downstream,
    )

    if not run.has_recorded_allocation():
        sink.add(
            TRACK_RECORDED,
            "narrative_derivation",
            "*",
            NOT_REPLAYED,
            reasons=("the run kept no recorded allocation (modular_r4/resume_graph_allocation)",),
        )
        return
    ok, bundle = sink.run(TRACK_RECORDED, "narrative_derivation", "*", lambda: rederive_recorded_bundle(run))
    if not ok:
        return
    recorded = run.recorded_plan
    if bundle.allocation_plan.get("allocation_plan_digest") == recorded.get("allocation_plan_digest"):
        sink.add(TRACK_RECORDED, "narrative_derivation", "*", PASS, reasons=("re-derived plan equals the recorded plan",))
    else:
        moved = changed_sections(recorded, bundle.allocation_plan)
        sink.add(
            TRACK_RECORDED,
            "narrative_derivation",
            "*",
            INFO,
            reasons=(f"today's derivation changes the recorded rows of: {', '.join(moved) or 'no section (receipts only)'}",),
        )
    run_bundle_downstream(sink, TRACK_RECORDED, run, bundle, repo_root, scratch)


def _resolve_track(sink: RowSink, run: SavedRun, repo_root: Path, scratch: Path) -> None:
    from apps_rg.runtime.model_free_preflight.plan_replay import changed_sections, resolve_bundle, run_bundle_downstream

    ok, bundle = sink.run(TRACK_RESOLVE, "plans_and_allocation", "*", lambda: resolve_bundle(run, repo_root))
    if not ok:
        return
    sink.add(
        TRACK_RESOLVE,
        "plans_and_allocation",
        "*",
        PASS,
        reasons=("built on the no-embedding route; picks can differ from a live run with embeddings",),
        detail={"allocation_plan_digest": bundle.allocation_plan.get("allocation_plan_digest")},
    )
    if run.has_recorded_allocation():
        recorded_plans = run.recorded_section_plans
        drifted = sorted(
            section
            for section, plan in bundle.section_plans.items()
            if str((recorded_plans.get(section) or {}).get("plan_digest") or "") != str(plan.get("plan_digest") or "")
        )
        moved = changed_sections(run.recorded_plan, bundle.allocation_plan)
        sink.add(
            TRACK_RESOLVE,
            "plans_and_allocation",
            "*",
            INFO,
            reasons=(
                f"C0.3 section plans that differ from the recorded ones: {', '.join(drifted) or 'none'}",
                f"sections whose picks differ from the recorded allocation: {', '.join(moved) or 'none'}",
            ),
        )
    run_bundle_downstream(sink, TRACK_RESOLVE, run, bundle, repo_root, scratch)


# --------------------------------------------------------------------------- saved drafts
def _saved_gates(lane_dir: Path) -> dict[str, Mapping[str, Any]]:
    doc = read_json(lane_dir / X2_OUTPUTS_FILE)
    return {
        str(gate.get("gate_id") or ""): gate
        for gate in (doc.get("gates") or [])
        if isinstance(gate, Mapping) and str(gate.get("gate_id") or "")
    }


def _gate_passed(gate: Mapping[str, Any]) -> bool:
    return bool(gate.get("pass", gate.get("passed")))


def compare_x2(
    sink: RowSink,
    section: str,
    replayed: Iterable[Mapping[str, Any]],
    saved: Mapping[str, Mapping[str, Any]],
    not_replayed: Mapping[str, str],
) -> None:
    """One row per section: FAIL when today's X2 fails the saved draft, with each gate's live verdict."""
    failed: list[tuple[str, str]] = []
    now_passing: list[str] = []
    seen: set[str] = set()
    for gate in replayed:
        gate_id = str(gate.get("gate_id") or "")
        seen.add(gate_id)
        live = saved.get(gate_id)
        if _gate_passed(gate):
            if live is not None and not _gate_passed(live):
                now_passing.append(gate_id)
            continue
        if live is None:
            origin = "new gate since the run"
        elif _gate_passed(live):
            origin = "passed live: validator drift"
        else:
            origin = "failed live too"
        failed.append((gate_id, f"{gate_id} ({origin}): {gate.get('failure_reason') or gate.get('observed_value')}"))
    unreplayed = {gate_id: reason for gate_id, reason in not_replayed.items()}
    for gate_id in saved:
        if gate_id not in seen and gate_id not in unreplayed:
            unreplayed[gate_id] = "saved gate the replay did not produce"
    sink.add(
        TRACK_DRAFTS,
        "x2_saved_drafts",
        section,
        FAIL if failed else PASS,
        gate_ids=[gate_id for gate_id, _ in failed],
        reasons=[reason for _, reason in failed],
        detail={"replayed": len(seen), "saved": len(saved)},
    )
    if now_passing:
        sink.add(
            TRACK_DRAFTS,
            "x2_saved_drafts",
            section,
            INFO,
            gate_ids=now_passing,
            reasons=("failed live, passes with today's code",),
        )
    if unreplayed:
        sink.add(
            TRACK_DRAFTS,
            "x2_saved_drafts",
            section,
            NOT_REPLAYED,
            gate_ids=sorted(unreplayed),
            reasons=[f"{gate_id}: {reason}" for gate_id, reason in sorted(unreplayed.items())],
        )


def _drafts_track(sink: RowSink, run: SavedRun, scratch: Path) -> None:
    from apps_rg.runtime.internal.generated_lane_contract import GENERATED_LANES
    from apps_rg.runtime.model_free_preflight.draft_x2_replay import LaneReplayUnavailable, replay_lane_x2
    from apps_rg.runtime.model_free_preflight.prompt_replay import PromptReplayUnavailable, replay_lane_prompt

    for lane in GENERATED_LANES:
        lane_dir = run.lane_dir(lane)
        if lane_dir is None:
            fault = run.lane_pre_run_failure(lane)
            reason = f"the live lane stopped before drafting: {fault}" if fault else "the run saved no X2 output for this lane"
            for stage in ("prompt_compile", "x2_saved_drafts"):
                sink.add(TRACK_DRAFTS, stage, lane, NOT_REPLAYED, reasons=(reason,))
            continue
        lane_scratch = Path(tempfile.mkdtemp(prefix=f"{lane}_", dir=scratch))
        ok, prompt = sink.run(TRACK_DRAFTS, "prompt_compile", lane, lambda: replay_lane_prompt(lane, lane_dir, lane_scratch))
        if ok:
            if prompt.matches_saved:
                sink.add(TRACK_DRAFTS, "prompt_compile", lane, PASS, reasons=prompt.notes)
            else:
                sink.add(
                    TRACK_DRAFTS,
                    "prompt_compile",
                    lane,
                    INFO,
                    reasons=(f"today's compiled prompt differs from the saved one: {prompt.first_difference}", *prompt.notes),
                )
        ok, replay = sink.run(TRACK_DRAFTS, "x2_saved_drafts", lane, lambda: replay_lane_x2(lane, lane_dir, lane_scratch))
        if not ok:
            continue
        compare_x2(sink, lane, replay.gates, _saved_gates(lane_dir), replay.not_replayed)
    _reclassify_unavailable(sink, (LaneReplayUnavailable, PromptReplayUnavailable))


def _reclassify_unavailable(sink: RowSink, unavailable: tuple[type[BaseException], ...]) -> None:
    """A stage that could not start because a saved input is missing is NOT_REPLAYED, not FAIL."""
    names = {f"stage_raised:{cls.__name__}" for cls in unavailable}
    for index, row in enumerate(sink.rows):
        if row.status == FAIL and row.track == TRACK_DRAFTS and set(row.gate_ids) & names:
            sink.rows[index] = PreflightRow(
                run_id=row.run_id,
                track=row.track,
                stage=row.stage,
                section=row.section,
                status=NOT_REPLAYED,
                reasons=row.reasons,
                detail=row.detail,
            )


# --------------------------------------------------------------------------- one run
def preflight_run(run_dir: Path, *, repo_root: Path, scratch_root: Path) -> RunResult:
    started = time.perf_counter()
    sink = RowSink(Path(run_dir).name)
    try:
        run = validate_run_dir(Path(run_dir))
    except SavedRunInputError as missing:
        sink.add(TRACK_INPUTS, "run_directory", "*", FAIL, gate_ids=("saved_run_unusable",), reasons=(str(missing),))
        return RunResult(sink.run_id, str(run_dir), sink.rows, time.perf_counter() - started)
    Path(scratch_root).mkdir(parents=True, exist_ok=True)
    scratch = Path(tempfile.mkdtemp(prefix=f"{run.run_id}_", dir=scratch_root))
    if scratch.resolve() == run.run_dir or run.run_dir in scratch.resolve().parents:
        raise ValueError("the scratch folder may not sit inside a saved run")
    before = source_tree_stamp(run.run_dir)
    for stage, reason in MODEL_BACKED_STAGES:
        sink.add(TRACK_INPUTS, stage, "*", NOT_REPLAYED, reasons=(reason,))
    _check_graph_projection(sink, repo_root)
    with model_free_guard() as guard:
        if _check_inputs(sink, run):
            _recorded_track(sink, run, repo_root, scratch)
            _resolve_track(sink, run, repo_root, scratch)
        else:
            for track in (TRACK_RECORDED, TRACK_RESOLVE):
                sink.add(track, "allocation", "*", NOT_REPLAYED, reasons=("the saved targeting inputs are unusable (see inputs)",))
        _drafts_track(sink, run, scratch)
        attempts = guard_attempts(guard)
    sink.add(
        TRACK_GUARD,
        "model_transport_tripwire",
        "*",
        FAIL if attempts else PASS,
        gate_ids=("model_transport_touched",) if attempts else (),
        reasons=[f"{name}={count}" for name, count in sorted(attempts.items())],
    )
    delta = stamp_delta(before, source_tree_stamp(run.run_dir))
    changed = [f"{kind}: {path}" for kind, paths in delta.items() for path in paths]
    sink.add(
        TRACK_GUARD,
        "saved_run_unchanged",
        "*",
        FAIL if changed else PASS,
        gate_ids=("saved_run_mutated",) if changed else (),
        reasons=changed[:10],
    )
    return RunResult(run.run_id, str(run.run_dir), sink.rows, time.perf_counter() - started, dict(sink.stage_seconds), list(run.notes))


def preflight_runs(run_dirs: Iterable[Path], *, repo_root: Path | None = None, scratch_root: Path | None = None) -> list[RunResult]:
    dirs = [Path(path) for path in run_dirs]
    if not dirs:
        raise NoSavedRunsError(
            "no saved runs to replay: pass --run-dir (or set APPS_RG_PREFLIGHT_RUN_DIRS); "
            "the preflight fails closed instead of passing on nothing"
        )
    if repo_root is None:
        from apps_rg.runtime.runtime_proof_layout import find_repo_root

        repo_root = find_repo_root()
    if scratch_root is None:
        scratch_root = Path(tempfile.mkdtemp(prefix="apps_rg_model_free_preflight_"))
    scratch_root.mkdir(parents=True, exist_ok=True)
    return [preflight_run(path, repo_root=repo_root, scratch_root=scratch_root) for path in dirs]


__all__ = [
    "MODEL_BACKED_STAGES",
    "NoSavedRunsError",
    "RunResult",
    "compare_x2",
    "preflight_run",
    "preflight_runs",
]
