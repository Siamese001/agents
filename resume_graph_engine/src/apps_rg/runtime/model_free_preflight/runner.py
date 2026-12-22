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
| lane slice row counts | deterministic | each lane's slice against its budget and pool slots, both bundles |
| prompt and contract compile | deterministic | replayed per lane from the lane's saved inputs |
| prompt drift | deterministic | the saved prompt's limits, offered figures and named rules against today's checks |
| writer contract | deterministic | each limit the compiled prompt states against the limit the check enforces |
| held figures offered to the IBM writer | deterministic | the compiled IBM prompts' offered lines through the hold gates |
| drafting, repair turns | model | saved drafts read as input |
| X2 gates | deterministic | replayed on every saved draft attempt; plan-level gates on both bundles |
| X2 verdict flips | deterministic | a gate that failed live and passes today (or no longer runs) is a FAIL |
| X2 overlap dense channel | embedding model | recorded dense values re-checked against today's ceilings |
| X1D judges, coherence judge | model | not replayed |
| X3 lane finalize | deterministic over judge verdicts | replayed from the recorded judge disposition, plus a failed-X2 probe |
| X3 cross-section aggregation | model-backed coherence judge | not replayed |

``drafts_only`` replays only the drafts track. The readiness gate uses it for runs that were
blocked live: their rejected drafts are the corpus for verdict flips.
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
    (
        "research_brief",
        "model-backed (apps_research) unless the job's frozen brief is reused (retrieval and both "
        "judges skipped, frozen verdicts cited); the saved brief is the input",
    ),
    ("jd_relevance_embeddings", "embedding model; the resolve track takes the code's no-embedding route"),
    ("drafting", "model-backed (Claude CLI); the saved drafts are the input"),
    (
        "x2_overlap_dense_channel",
        f"{DENSE_CHANNEL_NOTE}; recorded dense values are re-checked against today's ceilings (x2_dense_recorded)",
    ),
    ("x1d_judges", "model-backed (OpenAI CLI judges)"),
    (
        "x3_aggregation",
        "the cross-section aggregation needs the coherence judge (model-backed); each lane's X3 finalize "
        "is replayed from its recorded judge disposition (x3_disposition)",
    ),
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
    """A live run reads the skills graph projection; a missing or stale one sends the replay down a route no live run takes.

    Allocation's JD relevance and every section's graph context read the gitignored projection, and a
    live run refuses a projection that is not current. The replay applies the same validation
    (``require_c03_graph_sqlite``: schema, authority, materializer version, input manifest and ledger
    digest), so a projection built from another ledger or materializer fails here instead of quietly
    degrading the lane context. That is an environment fault, not a code finding, so it is a guard
    row: it fails the run whatever the base does.
    """
    from apps_rg.fact_inventory.skills_graph.storage import default_graph_sqlite_path
    from apps_rg.runtime.model_free_preflight.graph_projection import (
        GRAPH_PROJECTION_MISSING_GATE_ID,
        graph_projection_fault,
    )

    graph_db = default_graph_sqlite_path(repo_root)
    fault = graph_projection_fault(repo_root, graph_db)
    if fault is not None and fault[0] == GRAPH_PROJECTION_MISSING_GATE_ID:
        sink.add(
            TRACK_GUARD,
            "graph_projection_present",
            "*",
            FAIL,
            gate_ids=(fault[0],),
            reasons=(
                f"the skills graph projection is missing at {graph_db}; live runs read it. Seed the checkout "
                "(tools/pr_governance.py bootstrap) or materialize the projection, then replay again",
            ),
        )
        return
    if fault is not None:
        sink.add(
            TRACK_GUARD,
            "graph_projection_present",
            "*",
            FAIL,
            gate_ids=(fault[0],),
            reasons=(
                f"the skills graph projection at {graph_db} is not current for this checkout's ledger and "
                f"materializer: {fault[2]}. Rebuild it (python -m apps_rg.fact_inventory.run_materialize_augmented_skills_graph_sqlite) or let the readiness "
                "gate rebuild it for this side, then replay again",
            ),
        )
        return
    sink.add(TRACK_GUARD, "graph_projection_present", "*", PASS, detail={"path": str(graph_db), "validated": True})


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
    """The lane's recorded X2 gates by today's id: a saved run keeps the ids it ran with, and a retired
    id (``x2_ibm_bullet_count_5``) maps to the one that replaced it (``contracts/x2_gate_ids.py``)."""
    from apps_rg.runtime.contracts.x2_gate_ids import canonical_gate_rows

    doc = read_json(lane_dir / X2_OUTPUTS_FILE)
    return {
        str(gate.get("gate_id") or ""): gate
        for gate in canonical_gate_rows(g for g in (doc.get("gates") or []) if isinstance(g, Mapping))
        if str(gate.get("gate_id") or "")
    }


# Where a FAIL on a saved draft comes from, named in the row's reasons and its ``gate_origins`` detail.
GATE_ORIGIN_NEW = "new gate since the run"
GATE_ORIGIN_DRIFT = "passed live: validator drift"
GATE_ORIGIN_FAILED_LIVE = "failed live too"


def _gate_passed(gate: Mapping[str, Any]) -> bool:
    return bool(gate.get("pass", gate.get("passed")))


def compare_x2(
    sink: RowSink,
    section: str,
    replayed: Iterable[Mapping[str, Any]],
    saved: Mapping[str, Mapping[str, Any]],
    not_replayed: Mapping[str, str],
    *,
    stage: str = "x2_saved_drafts",
    rejected_draft: bool = False,
) -> None:
    """One row per draft: FAIL when today's X2 fails it, with each gate's live verdict.

    For a draft the run rejected (``rejected_draft``), a gate that failed live and fails today agrees
    with the recorded verdict, so it is listed in the row's detail, not failed again. The other
    direction (failed live, passes today) is reported by ``draft_checks.verdict_flips``.

    The row's detail names each failed gate's origin (``gate_origins``: ``GATE_ORIGIN_NEW``,
    ``GATE_ORIGIN_DRIFT`` or ``GATE_ORIGIN_FAILED_LIVE``) and every gate id today's X2 produced for the
    draft (``replayed_gate_ids``), so readiness stage 13 can prove a FAIL comes from a check the saved
    run never had and that the base code does not define.
    """
    failed: list[tuple[str, str]] = []
    origins: dict[str, str] = {}
    still_failing: list[str] = []
    seen: set[str] = set()
    for gate in replayed:
        gate_id = str(gate.get("gate_id") or "")
        seen.add(gate_id)
        live = saved.get(gate_id)
        if _gate_passed(gate):
            continue
        if live is None:
            origin = GATE_ORIGIN_NEW
        elif _gate_passed(live):
            origin = GATE_ORIGIN_DRIFT
        else:
            origin = GATE_ORIGIN_FAILED_LIVE
            if rejected_draft:
                still_failing.append(gate_id)
                continue
        origins[gate_id] = origin
        failed.append((gate_id, f"{gate_id} ({origin}): {gate.get('failure_reason') or gate.get('observed_value')}"))
    unreplayed = {gate_id: reason for gate_id, reason in not_replayed.items()}
    for gate_id in saved:
        if gate_id not in seen and gate_id not in unreplayed:
            unreplayed[gate_id] = "saved gate the replay did not produce"
    sink.add(
        TRACK_DRAFTS,
        stage,
        section,
        FAIL if failed else PASS,
        gate_ids=[gate_id for gate_id, _ in failed],
        reasons=[reason for _, reason in failed],
        detail={
            "replayed": len(seen),
            "saved": len(saved),
            "rejected_live_and_today": still_failing,
            "gate_origins": origins,
            "replayed_gate_ids": sorted(gate_id for gate_id in seen if gate_id),
        },
    )
    if unreplayed:
        sink.add(
            TRACK_DRAFTS,
            stage,
            section,
            NOT_REPLAYED,
            gate_ids=sorted(unreplayed),
            reasons=[f"{gate_id}: {reason}" for gate_id, reason in sorted(unreplayed.items())],
        )


def _x3_rows(sink: RowSink, lane: str, replay: Any) -> None:
    from apps_rg.runtime.model_free_preflight.x3_replay import PROBE_GATE_ID, STAGE

    def verdict(authorized: bool) -> str:
        return "authorized" if authorized else "blocked"

    rows = 0
    if replay.recorded_authorized != replay.replayed_authorized:
        rows += 1
        sink.add(
            TRACK_DRAFTS,
            STAGE,
            lane,
            FAIL,
            gate_ids=(
                f"x3_disposition_changed:{verdict(replay.recorded_authorized)}->{verdict(replay.replayed_authorized)}"
                + (f":{','.join(sorted(replay.replayed_failure_reasons))}" if replay.replayed_failure_reasons else ""),
            ),
            reasons=(
                f"the live X3 {verdict(replay.recorded_authorized)} this lane; today's finalize, given the same "
                f"judge disposition and files, {verdict(replay.replayed_authorized)} it "
                f"({', '.join(replay.replayed_failure_reasons) or 'no acceptance failure'})",
                *replay.notes,
            ),
        )
    if replay.probe_authorized:
        rows += 1
        sink.add(
            TRACK_DRAFTS,
            STAGE,
            lane,
            FAIL,
            gate_ids=(PROBE_GATE_ID,),
            reasons=(
                f"with saved X2 gate {replay.probe_gate_id} marked failed, today's finalize still authorizes the lane",
                *replay.notes,
            ),
        )
    if rows:
        return
    if not replay.probe_gate_id:
        sink.add(TRACK_DRAFTS, STAGE, lane, INFO, reasons=("no passing saved X2 gate to probe with", *replay.notes))
        return
    sink.add(
        TRACK_DRAFTS,
        STAGE,
        lane,
        PASS,
        reasons=replay.notes,
        detail={"authorized": replay.replayed_authorized, "probe_gate_id": replay.probe_gate_id},
    )


RETIRED_IDS_STAGE = "retired_gate_id_emitted"


def _retired_ids_guard(sink: RowSink, lane: str, replay: Any) -> None:
    """A guard row (always blocking): today's code emitted an id the alias map retires.

    The alias map may name only retired ids. An alias whose key a live lane still emits maps that live
    gate onto another id, and the merged row hides one of the two gates on the saved and the replayed
    side alike, so no comparison row can see it (plant X2).
    """
    emitted = tuple(getattr(replay, "emitted_retired_ids", ()) or ())
    sink.add(
        TRACK_GUARD,
        RETIRED_IDS_STAGE,
        lane,
        FAIL if emitted else PASS,
        gate_ids=tuple(f"alias_map_hides_live_gate:{gid}" for gid in emitted),
        reasons=tuple(
            f"today's {lane} X2 emitted {gid}, which contracts/x2_gate_ids.py retires; an alias key must never be a live id"
            for gid in emitted
        ),
    )


def _prompt_drift_rows(
    sink: RowSink,
    lane: str,
    prompt: Any,
    replayed_gates: list[Mapping[str, Any]],
    saved: Mapping[str, Mapping[str, Any]],
    not_replayed: Mapping[str, str],
) -> None:
    """The prompt_compile row, and the saved prompt's contract against today's checks (ADV6-3).

    PASS when today's prompt is byte-identical to the saved one. Otherwise the drift is classified
    (``writer_contract.classify_prompt_drift``): FAIL when it moves a stated limit or held figure away
    from what the check enforces, INFO for wording-only drift or drift onto the check. Whenever the saved
    prompt is readable, each limit, offered held figure and checked rule it told the live writer that
    today's checks do not apply is a FAIL row (``prompt_drift``).
    """
    from apps_rg.runtime.model_free_preflight.writer_contract import (
        DRIFT_STAGE,
        check_saved_prompt_contract,
        classify_prompt_drift,
    )

    saved_text = str(getattr(prompt, "saved_text", "") or "")
    if prompt.matches_saved:
        sink.add(TRACK_DRAFTS, "prompt_compile", lane, PASS, reasons=prompt.notes)
    else:
        ok, verdict = sink.run(
            TRACK_DRAFTS,
            "prompt_compile",
            lane,
            lambda: classify_prompt_drift(lane, saved_text, prompt.compiled_text, replayed_gates),
        )
        if ok:
            status, gate_ids, reasons = verdict
            sink.add(
                TRACK_DRAFTS,
                "prompt_compile",
                lane,
                status,
                gate_ids=gate_ids,
                reasons=(f"today's compiled prompt differs from the saved one: {prompt.first_difference}", *reasons, *prompt.notes),
            )
    if saved_text:
        sink.run(
            TRACK_DRAFTS,
            DRIFT_STAGE,
            lane,
            lambda: check_saved_prompt_contract(sink, lane, saved_text, replayed_gates, saved, not_replayed),
        )


def _drafts_track(sink: RowSink, run: SavedRun, scratch: Path, *, rejected_run: bool = False) -> None:
    from apps_rg.runtime.internal.generated_lane_contract import GENERATED_LANES
    from apps_rg.runtime.model_free_preflight.draft_checks import (
        CROSS_SECTION_X2,
        check_recorded_dense,
        draft_digest,
        verdict_flips,
    )
    from apps_rg.runtime.model_free_preflight.draft_x2_replay import LaneReplayUnavailable, replay_lane_x2
    from apps_rg.runtime.model_free_preflight.prompt_replay import PromptReplayUnavailable, replay_lane_prompt
    from apps_rg.runtime.model_free_preflight.writer_contract import (
        HELD_STAGE,
        IBM_HOLD_GATE_BY_SECTION,
        STAGE as WRITER_STAGE,
        check_offered_held_figures,
        check_writer_contract,
    )
    from apps_rg.runtime.model_free_preflight.x3_replay import STAGE as X3_STAGE
    from apps_rg.runtime.model_free_preflight.x3_replay import X3ReplayUnavailable, replay_lane_x3

    for lane in GENERATED_LANES:
        attempts = run.lane_attempt_dirs(lane)
        if not attempts:
            fault = run.lane_pre_run_failure(lane)
            reason = f"the live lane stopped before drafting: {fault}" if fault else "the run saved no X2 output for this lane"
            for stage in ("prompt_compile", "x2_saved_drafts"):
                sink.add(TRACK_DRAFTS, stage, lane, NOT_REPLAYED, reasons=(reason,))
            continue
        lane_dir = attempts[0]
        lane_scratch = Path(tempfile.mkdtemp(prefix=f"{lane}_", dir=scratch))
        ok_prompt, prompt = sink.run(TRACK_DRAFTS, "prompt_compile", lane, lambda: replay_lane_prompt(lane, lane_dir, lane_scratch))
        saved = _saved_gates(lane_dir)
        ok, replay = sink.run(TRACK_DRAFTS, "x2_saved_drafts", lane, lambda: replay_lane_x2(lane, lane_dir, lane_scratch))
        replayed_gates = list(replay.gates) if ok else []
        if ok:
            _retired_ids_guard(sink, lane, replay)
            compare_x2(sink, lane, replay.gates, saved, replay.not_replayed, rejected_draft=rejected_run)
            verdict_flips(sink, lane, replay.gates, saved, replay.not_replayed)
        if ok_prompt:
            _prompt_drift_rows(sink, lane, prompt, replayed_gates, saved, dict(replay.not_replayed) if ok else {})
            sink.run(
                TRACK_DRAFTS,
                WRITER_STAGE,
                lane,
                lambda: check_writer_contract(sink, lane, prompt.compiled_text, replayed_gates),
            )
            if lane in IBM_HOLD_GATE_BY_SECTION:
                sink.run(TRACK_DRAFTS, HELD_STAGE, lane, lambda: check_offered_held_figures(sink, lane, prompt.compiled_text))
        check_recorded_dense(sink, lane, list(saved.values()))
        ok, x3 = sink.run(TRACK_DRAFTS, X3_STAGE, lane, lambda: replay_lane_x3(lane, lane_dir, lane_scratch))
        if ok:
            _x3_rows(sink, lane, x3)

        seen = {draft_digest(lane_dir)}
        for attempt in attempts[1:]:
            digest = draft_digest(attempt)
            if digest in seen:
                continue
            seen.add(digest)
            label = f"{lane}@{attempt.name}"
            attempt_scratch = Path(tempfile.mkdtemp(prefix=f"{lane}_{attempt.name}_", dir=scratch))
            attempt_saved = _saved_gates(attempt)
            ok, earlier = sink.run(
                TRACK_DRAFTS,
                "x2_saved_draft_attempts",
                label,
                lambda attempt=attempt, attempt_scratch=attempt_scratch: replay_lane_x2(lane, attempt, attempt_scratch),
            )
            if ok:
                compare_x2(
                    sink,
                    label,
                    earlier.gates,
                    attempt_saved,
                    earlier.not_replayed,
                    stage="x2_saved_draft_attempts",
                    rejected_draft=True,
                )
                verdict_flips(sink, label, earlier.gates, attempt_saved, earlier.not_replayed)
            check_recorded_dense(sink, label, list(attempt_saved.values()))
    cross = run.run_dir / CROSS_SECTION_X2
    if cross.is_file():
        doc = read_json(cross)
        check_recorded_dense(
            sink,
            "cross_section",
            [gate for gate in doc.get("gates") or [] if isinstance(gate, Mapping)],
            cross_section=True,
        )
    _reclassify_unavailable(sink, (LaneReplayUnavailable, PromptReplayUnavailable, X3ReplayUnavailable))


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
def preflight_run(run_dir: Path, *, repo_root: Path, scratch_root: Path, drafts_only: bool = False) -> RunResult:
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
        if drafts_only:
            for track in (TRACK_RECORDED, TRACK_RESOLVE):
                sink.add(
                    track,
                    "allocation",
                    "*",
                    NOT_REPLAYED,
                    reasons=("drafts-only replay: the run is used for its saved drafts (it was blocked live)",),
                )
        elif _check_inputs(sink, run):
            _recorded_track(sink, run, repo_root, scratch)
            _resolve_track(sink, run, repo_root, scratch)
        else:
            for track in (TRACK_RECORDED, TRACK_RESOLVE):
                sink.add(track, "allocation", "*", NOT_REPLAYED, reasons=("the saved targeting inputs are unusable (see inputs)",))
        _drafts_track(sink, run, scratch, rejected_run=drafts_only)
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


def preflight_runs(
    run_dirs: Iterable[Path],
    *,
    repo_root: Path | None = None,
    scratch_root: Path | None = None,
    drafts_only: bool = False,
) -> list[RunResult]:
    """Replay each saved run. A ``scratch_root`` the caller names is kept; one made here is deleted on the way out."""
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
        # One replay writes hundreds of megabytes, so the folder goes even when a replay raises.
        with tempfile.TemporaryDirectory(prefix="apps_rg_model_free_preflight_") as own_scratch:
            return preflight_runs(dirs, repo_root=repo_root, scratch_root=Path(own_scratch), drafts_only=drafts_only)
    scratch_root.mkdir(parents=True, exist_ok=True)
    return [preflight_run(path, repo_root=repo_root, scratch_root=scratch_root, drafts_only=drafts_only) for path in dirs]


__all__ = [
    "GATE_ORIGIN_DRIFT",
    "GATE_ORIGIN_FAILED_LIVE",
    "GATE_ORIGIN_NEW",
    "MODEL_BACKED_STAGES",
    "NoSavedRunsError",
    "RunResult",
    "compare_x2",
    "preflight_run",
    "preflight_runs",
]
