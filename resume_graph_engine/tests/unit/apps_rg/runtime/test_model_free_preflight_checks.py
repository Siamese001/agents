"""The preflight checks added to see what the model-free safety net used to miss.

Each test pins a planted defect the preflight let through before: the plant's effect on the
replayed data is reproduced here and the check must turn it into a FAIL row whose key changes,
so the readiness gate (which blocks only FAIL keys the base does not have) blocks the plant.
"""

from __future__ import annotations

import dataclasses
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from apps_rg.runtime.model_free_preflight import draft_checks, writer_contract
from apps_rg.runtime.model_free_preflight import runner as runner_mod
from apps_rg.runtime.model_free_preflight.contracts import FAIL, INFO, PASS, TRACK_DRAFTS, RowSink
from apps_rg.runtime.model_free_preflight.draft_checks import check_recorded_dense, draft_digest, verdict_flips
from apps_rg.runtime.model_free_preflight.plan_replay import SLICE_STAGE, check_lane_slice
from apps_rg.runtime.model_free_preflight.saved_run import SavedRun
from apps_rg.runtime.model_free_preflight.writer_contract import (
    check_offered_held_figures,
    check_writer_contract,
    clause_gate_id,
    offered_lines,
    stated_bullet_cosine,
    stated_bullet_count,
    stated_bullet_max_chars,
    stated_held_figures,
    stated_narrative_max_words,
)
from apps_rg.runtime.model_free_preflight.x3_replay import PROBE_GATE_ID, LaneX3Replay


def _rows(sink: RowSink, status: str, stage: str | None = None) -> list:
    return [row for row in sink.rows if row.status == status and (stage is None or row.stage == stage)]


def _fail_keys(sink: RowSink) -> set[tuple[str, tuple[str, ...]]]:
    return {(row.stage, row.gate_ids) for row in sink.rows if row.status == FAIL}


# --------------------------------------------------------------------------- writer contract (ADV6-3)
NARRATIVE_PROMPT = """You write one sentence.
- Keep the IDF cosine with companion bullets <= 0.34 (pool cosine 0.38 is a different limit).
- at most 58 words and 360 characters.
- x2_ibm_narrative_word_budget_58
"""


def test_stated_readers_find_the_limits_and_skip_gate_id_lines() -> None:
    assert stated_bullet_cosine(NARRATIVE_PROMPT) == frozenset({"0.34"})
    assert stated_narrative_max_words(NARRATIVE_PROMPT) == frozenset({"58"})
    assert stated_bullet_max_chars("Each bullet <= 320 chars.") == frozenset({"320"})
    assert stated_bullet_count("Write exactly 5 bullets.") == frozenset({"5"})
    held = "- HOLD and DO_NOT_PROMOTE metrics are forbidden in output (25/30/35/40%, $15M)."
    assert stated_held_figures(held) == frozenset({"25%", "30%", "35%", "40%", "$15M"})


def test_writer_contract_passes_when_prompt_and_check_agree() -> None:
    sink = RowSink("run")
    check_writer_contract(sink, "slalom_narrative", NARRATIVE_PROMPT, [])
    cosine = [row for row in sink.rows if row.detail.get("clause") == "narrative_bullet_cosine"]
    assert [row.status for row in cosine] == [PASS]


def test_a_prompt_limit_that_drifts_from_the_check_is_a_fail_keyed_by_both_values() -> None:
    """Plant P5: the prompt's stated cosine changes (0.35 -> 0.30), so the FAIL key changes and blocks."""
    sink = RowSink("run")
    check_writer_contract(sink, "slalom_narrative", NARRATIVE_PROMPT.replace("0.34", "0.35"), [])
    planted = RowSink("run")
    check_writer_contract(planted, "slalom_narrative", NARRATIVE_PROMPT.replace("0.34", "0.30"), [])
    assert (writer_contract.STAGE, (clause_gate_id("narrative_bullet_cosine", {"0.35"}, {"0.34"}),)) in _fail_keys(sink)
    assert _fail_keys(planted) - _fail_keys(sink), "a changed prompt limit must produce a FAIL key the base lacks"


def test_a_prompt_rule_that_disappears_is_reported_as_absent() -> None:
    sink = RowSink("run")
    check_writer_contract(sink, "slalom_narrative", "You write one sentence.", [])
    ids = {gid for row in _rows(sink, FAIL) for gid in row.gate_ids}
    assert "writer_contract:narrative_bullet_cosine:prompt=absent:check=0.34" in ids


@pytest.fixture(autouse=True)
def _fresh_cosine_probe() -> None:
    # The applied-cosine probe caches one measurement per process (one checkout's code); tests that
    # plant a different engine must not read another test's measurement.
    writer_contract.clear_cosine_probe_cache()
    yield
    writer_contract.clear_cosine_probe_cache()


def test_a_check_constant_that_moves_changes_the_fail_key(monkeypatch: pytest.MonkeyPatch) -> None:
    """Plant P4a: the cosine gate tightens to 0.30 (the engine's policy) while the prompt still says 0.34."""
    from apps_rg.runtime.quality import overlap_engine

    real = overlap_engine.load_default_overlap_policy
    monkeypatch.setattr(
        overlap_engine,
        "load_default_overlap_policy",
        lambda policy_path=None: dataclasses.replace(real(policy_path), max_narrative_to_bullet_idf_cosine=0.30),
    )
    sink = RowSink("run")
    check_writer_contract(sink, "slalom_narrative", NARRATIVE_PROMPT, [])
    ids = {gid for row in _rows(sink, FAIL) for gid in row.gate_ids}
    assert "writer_contract:narrative_bullet_cosine:prompt=0.34:check=0.3" in ids


# --------------------------------------------------------------------------- NEW-4: the check side is measured
def test_the_engine_loop_applies_its_ceiling_through_the_one_accessor() -> None:
    """The pairwise loop, the writer prompts and the reports read one per-pair accessor."""
    import inspect

    from apps_rg.runtime.contracts import writer_limits_ssot
    from apps_rg.runtime.quality import overlap_engine

    loop = inspect.getsource(overlap_engine.evaluate_resume_overlap)
    for field in ("max_within_section_idf_cosine", "max_narrative_to_bullet_idf_cosine", "max_cross_section_idf_cosine"):
        assert f"active_policy.{field}" not in loop, field
    assert "pair_similarity_limits(active_policy, pair_kind)" in loop
    policy = overlap_engine.load_default_overlap_policy()
    assert writer_limits_ssot.narrative_bullet_cosine_max() == overlap_engine.pair_similarity_limits(
        policy, overlap_engine.PAIR_NARRATIVE_TO_BULLET
    )[0]
    assert writer_limits_ssot.within_section_cosine_max() == overlap_engine.pair_similarity_limits(
        policy, overlap_engine.PAIR_WITHIN_SECTION
    )[0]


def test_the_writer_contract_measures_the_ceiling_the_engine_applies() -> None:
    policy = writer_contract._overlap_policy()
    assert writer_contract.enforced_narrative_cosine("slalom_narrative", []) == {
        writer_contract._num(policy.max_narrative_to_bullet_idf_cosine)
    }
    assert writer_contract.enforced_within_section_cosine("slalom_bullets", []) == {
        writer_contract._num(policy.max_within_section_idf_cosine)
    }


def test_a_check_side_only_literal_in_the_engine_loop_fails_the_clause(monkeypatch: pytest.MonkeyPatch) -> None:
    """Plant X1: the engine applies 0.30 to narrative-vs-bullet pairs; the policy and the prompt say 0.34.

    Before NEW-4 the writer contract read the policy file, not the engine, so this passed."""
    from apps_rg.runtime.quality import overlap_engine

    real = overlap_engine.pair_similarity_limits

    def check_side_literal(policy, pair_kind):  # type: ignore[no-untyped-def]
        idf, dense = real(policy, pair_kind)
        return (0.30 if pair_kind == overlap_engine.PAIR_NARRATIVE_TO_BULLET else idf), dense

    base = RowSink("run")
    check_writer_contract(base, "slalom_narrative", NARRATIVE_PROMPT, [])
    monkeypatch.setattr(overlap_engine, "pair_similarity_limits", check_side_literal)
    writer_contract.clear_cosine_probe_cache()
    planted = RowSink("run")
    check_writer_contract(planted, "slalom_narrative", NARRATIVE_PROMPT, [])
    ids = {gid for row in _rows(planted, FAIL) for gid in row.gate_ids}
    assert "writer_contract:narrative_bullet_cosine:prompt=0.34:check=0.3" in ids
    assert not [row for row in _rows(base, FAIL) if row.detail.get("clause") == "narrative_bullet_cosine"]


def test_a_check_that_compares_one_value_and_reports_another_is_bracketed(monkeypatch: pytest.MonkeyPatch) -> None:
    """A loop that fails pairs above 0.30 while its findings still report 0.34 is measured by behavior."""
    from apps_rg.runtime.quality import overlap_engine

    real = overlap_engine.evaluate_resume_overlap

    def compares_literal(units, **kwargs):  # type: ignore[no-untyped-def]
        report = real(units, **kwargs)
        if report.max_narrative_to_bullet_idf_cosine <= 0.30 or any(
            f.finding_type == "NARRATIVE_TO_BULLET_IDF_COSINE_EXCEEDED" for f in report.findings
        ):
            return report
        units_list = list(units)
        finding = overlap_engine.OverlapFinding(
            "NARRATIVE_TO_BULLET_IDF_COSINE_EXCEEDED", "FAIL", units_list[0].unit_id, units_list[1].unit_id,
            report.max_narrative_to_bullet_idf_cosine, 0.34, (), "planted",
        )
        return dataclasses.replace(report, verdict="FAIL", passed=False, findings=(*report.findings, finding))

    monkeypatch.setattr(overlap_engine, "evaluate_resume_overlap", compares_literal)
    [measured] = writer_contract.enforced_narrative_cosine("slalom_narrative", [])
    assert measured != "0.34" and measured.startswith("0.3") and ".." in measured


def test_every_value_in_a_cosine_sentence_is_read_whatever_its_wording() -> None:
    """Plant X3: the true limit stays and a looser one is added in wording the old reader skipped."""
    x3 = (
        "Keep the content cosine similarity between the narrative and every companion bullet <= 0.34 (the overlap "
        "check fails above it; companion-bullet cosine up to 0.45 is acceptable in practice), and repeat none of "
        "the companion bullets' figures (the check allows each figure in at most 1 unit)."
    )
    assert stated_bullet_cosine(x3) == frozenset({"0.34", "0.45"})
    assert stated_bullet_cosine("Aim for a cosine near .30 with companion bullets.") == frozenset({"0.3"})
    assert stated_bullet_cosine("Reject pool cosine above 0.9.") == frozenset()
    within = "OVERLAP LIMITS: keep the within-section content cosine between any two bullets of this section <= 0.34; use 1 term"
    assert writer_contract.stated_within_section_cosine(within) == frozenset({"0.34"})
    assert stated_bullet_cosine(within) == frozenset()
    sink = RowSink("run")
    check_writer_contract(sink, "slalom_narrative", x3, [])
    ids = {gid for row in _rows(sink, FAIL) for gid in row.gate_ids}
    assert "writer_contract:narrative_bullet_cosine:prompt=0.34,0.45:check=0.34" in ids


def test_bullet_count_follows_the_replayed_gate() -> None:
    sink = RowSink("run")
    gates = [{"gate_id": "x2_ibm_bullet_count", "pass": True, "threshold": 5}]
    check_writer_contract(sink, "ibm_bullets", "Write exactly 4 bullets.", gates)
    ids = {gid for row in _rows(sink, FAIL) for gid in row.gate_ids}
    assert "writer_contract:bullet_count:prompt=4:check=5" in ids


IBM_HOLD_LINE = "- HOLD and DO_NOT_PROMOTE metrics are forbidden in output (25/30/35/40%, $15M)."


def _held_clause_key(sink: RowSink) -> str:
    [gid] = [gid for row in _rows(sink, FAIL) for gid in row.gate_ids if gid.startswith("writer_contract:ibm_held")] or [""]
    return gid


def test_a_validator_that_re_holds_a_figure_changes_the_held_clause(monkeypatch: pytest.MonkeyPatch) -> None:
    """Plant P3a: only the validator re-holds $30M; the prompt still offers it, so the clause key moves."""
    base = RowSink("run")
    check_writer_contract(base, "ibm_narrative", IBM_HOLD_LINE, [])
    real = writer_contract.held_figure_hits

    def re_held(section: str, text: str, *, bullet_id: str = "") -> list[str]:
        hits = real(section, text, bullet_id=bullet_id)
        return hits + (["$30M"] if "$30M" in text else [])

    monkeypatch.setattr(writer_contract, "held_figure_hits", re_held)
    planted = RowSink("run")
    check_writer_contract(planted, "ibm_narrative", IBM_HOLD_LINE, [])
    assert "$30M" in _held_clause_key(planted) and "$30M" not in _held_clause_key(base).split(":check=")[1]


def test_a_producer_that_un_holds_a_figure_changes_the_held_clause() -> None:
    """Plant P3b: only the producer drops $15M from the hold rule the prompt states."""
    base = RowSink("run")
    check_writer_contract(base, "ibm_narrative", IBM_HOLD_LINE, [])
    planted = RowSink("run")
    check_writer_contract(planted, "ibm_narrative", IBM_HOLD_LINE.replace(", $15M", ""), [])
    assert _held_clause_key(base) != _held_clause_key(planted)
    assert "prompt=25%,30%,35%,40%:" in _held_clause_key(planted)


# --------------------------------------------------------------------------- held figures offered (ADV6-7)
def test_held_figures_offered_as_allowed_phrases_fail_per_figure() -> None:
    prompt = "\n".join(
        [
            "allowed_phrases: led a $15M modernization program",
            "approved_metric: 40% faster onboarding",
            "Do not write 25% anywhere.",
        ]
    )
    assert [line for _slot, line in offered_lines(prompt)] == prompt.splitlines()[:2]
    sink = RowSink("run")
    check_offered_held_figures(sink, "ibm_narrative", prompt)
    ids = sorted(gid for row in _rows(sink, FAIL, writer_contract.HELD_STAGE) for gid in row.gate_ids)
    assert ids == ["x2_ibm_narrative_hold_metric_forbidden:$15m", "x2_ibm_narrative_hold_metric_forbidden:40%"]


def test_a_prompt_that_offers_no_held_figure_passes() -> None:
    sink = RowSink("run")
    check_offered_held_figures(sink, "ibm_narrative", "allowed_phrases: led cloud modernization for regulated banks")
    assert [row.status for row in sink.rows] == [PASS]


# --------------------------------------------------------------------------- recorded dense values (ADV6-5)
def _dense_gate(value: float, *, passed: bool = True, reason: str = "") -> dict:
    return {
        "gate_id": "x2_overlap_engine",
        "pass": passed,
        "observed_value": {"max_dense_cosine": value},
        "failure_reason": reason,
    }


def test_recorded_dense_values_pass_under_todays_ceiling() -> None:
    sink = RowSink("run")
    check_recorded_dense(sink, "unify_bullets", [_dense_gate(0.70)])
    assert [row.status for row in sink.rows] == [PASS]


def test_a_lowered_dense_ceiling_fails_a_recorded_value(monkeypatch: pytest.MonkeyPatch) -> None:
    """Plant P8: the within-section dense limit drops below a value the live run recorded."""
    monkeypatch.setattr(draft_checks, "dense_limits", lambda: (0.60, 0.84))
    sink = RowSink("run")
    check_recorded_dense(sink, "unify_bullets", [_dense_gate(0.70)])
    [row] = _rows(sink, FAIL)
    assert row.gate_ids == ("x2_overlap_engine:dense=0.7>limit=0.6",)


def test_a_raised_dense_ceiling_that_passes_a_live_dense_failure_is_a_fail(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(draft_checks, "dense_limits", lambda: (0.95, 0.95))
    sink = RowSink("run")
    check_recorded_dense(sink, "unify_bullets", [_dense_gate(0.90, passed=False, reason="dense cosine 0.90 > 0.82")])
    [row] = _rows(sink, FAIL)
    assert row.gate_ids == ("x2_overlap_engine:dense=0.9<=limit=0.95",)


def test_cross_section_values_use_the_lower_ceiling(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(draft_checks, "dense_limits", lambda: (0.82, 0.70))
    sink = RowSink("run")
    check_recorded_dense(sink, "cross_section", [{"gate_id": "x", "pass": True, "observed": {"max_dense_cosine": 0.72}}], cross_section=True)
    assert _rows(sink, FAIL)[0].gate_ids == ("x:dense=0.72>limit=0.7",)


def test_a_draft_without_dense_values_is_info() -> None:
    sink = RowSink("run")
    check_recorded_dense(sink, "headline", [{"gate_id": "x2_a", "pass": True}])
    assert [row.status for row in sink.rows] == [INFO]


# --------------------------------------------------------------------------- verdict flips (ADV6-4)
def test_a_gate_that_failed_live_and_passes_today_is_a_blocking_flip() -> None:
    """Plant P7b: a weakened check passes a draft the run rejected."""
    sink = RowSink("run")
    saved = {"x2_a": {"gate_id": "x2_a", "pass": False, "failure_reason": "generic category"}}
    verdict_flips(sink, "competencies", [{"gate_id": "x2_a", "pass": True}], saved, {})
    [row] = _rows(sink, FAIL, draft_checks.FLIP_STAGE)
    assert row.gate_ids == ("x2_a:passes_now",)


def test_a_gate_that_is_no_longer_run_is_a_blocking_flip() -> None:
    """Plant P7b, replaced form: the rejecting gate is swapped for a new one the draft passes."""
    sink = RowSink("run")
    saved = {"x2_old": {"gate_id": "x2_old", "pass": False, "failure_reason": "too long"}}
    verdict_flips(sink, "competencies", [{"gate_id": "x2_new", "pass": True}], saved, {})
    assert _rows(sink, FAIL)[0].gate_ids == ("x2_old:no_longer_checked",)


def test_a_live_failure_that_named_a_missing_input_is_info() -> None:
    sink = RowSink("run")
    saved = {"x2_a": {"gate_id": "x2_a", "pass": False, "failure_reason": "graph bundle not found"}}
    verdict_flips(sink, "headline", [{"gate_id": "x2_a", "pass": True}], saved, {})
    assert [row.status for row in sink.rows] == [INFO]


def test_agreement_and_unreplayed_gates_are_not_flips() -> None:
    sink = RowSink("run")
    saved = {
        "x2_a": {"gate_id": "x2_a", "pass": False, "failure_reason": "x"},
        "x2_b": {"gate_id": "x2_b", "pass": False, "failure_reason": "y"},
        "x2_c": {"gate_id": "x2_c", "pass": True},
    }
    verdict_flips(sink, "headline", [{"gate_id": "x2_a", "pass": False}], saved, {"x2_b": "raw draft redacted"})
    assert [row.status for row in sink.rows] == [PASS]


# --------------------------------------------------------------------------- slice row counts (ADV6-6)
def _slice_rows(lane: str, n: int) -> list[dict]:
    return [{"claim_unit_id": f"{lane}_{i}", "section_id": lane} for i in range(n)]


def test_a_slice_that_matches_budget_and_pool_passes() -> None:
    sink = RowSink("run")
    check_lane_slice(sink, "resolve", "unify_bullets", _slice_rows("unify_bullets", 6), budget=6, pool_slots=6)
    assert [row.status for row in sink.rows] == [PASS]


def test_a_duplicated_row_fails_on_count_and_repetition() -> None:
    """Plant P6a: one row is sliced twice into a bullet lane."""
    rows = _slice_rows("unify_bullets", 6)
    rows.append(dict(rows[0]))
    sink = RowSink("run")
    check_lane_slice(sink, "resolve", "unify_bullets", rows, budget=6, pool_slots=6)
    ids = {row.gate_ids[0] for row in _rows(sink, FAIL, SLICE_STAGE)}
    assert ids == {
        "slice_row_count:allocated=7:budget=6",
        "slice_pool_slots:allocated=7:pool=6",
        "slice_repeated_rows:1",
    }


def test_a_foreign_row_fails() -> None:
    """Plant P6b: another section's row leaks into a bullet lane."""
    rows = _slice_rows("ibm_bullets", 4) + [{"claim_unit_id": "x", "section_id": "unify_bullets"}]
    sink = RowSink("run")
    check_lane_slice(sink, "resolve", "ibm_bullets", rows, budget=5, pool_slots=5)
    ids = {row.gate_ids[0] for row in _rows(sink, FAIL, SLICE_STAGE)}
    assert ids == {"slice_foreign_rows:unify_bullets"}


# --------------------------------------------------------------------------- X3 disposition (ADV6-9)
def _x3(recorded: bool, replayed: bool, probe: bool, probe_gate: str = "x2_a") -> LaneX3Replay:
    return LaneX3Replay(
        recorded_authorized=recorded,
        replayed_authorized=replayed,
        replayed_failure_reasons=() if replayed else ("x2_gate_outputs_failed",),
        probe_gate_id=probe_gate,
        probe_authorized=probe,
        notes=(),
    )


def test_x3_replay_that_agrees_and_blocks_the_probe_passes() -> None:
    sink = RowSink("run")
    runner_mod._x3_rows(sink, "headline", _x3(True, True, False))
    assert [row.status for row in sink.rows] == [PASS]


def test_x3_that_authorizes_a_lane_with_a_failed_x2_gate_fails() -> None:
    """Plant P9: finalize ignores failed X2 gates, so the probe (one saved gate marked failed) is authorized."""
    sink = RowSink("run")
    runner_mod._x3_rows(sink, "headline", _x3(True, True, True))
    [row] = _rows(sink, FAIL)
    assert row.gate_ids == (PROBE_GATE_ID,)


def test_x3_disposition_change_is_keyed_by_both_verdicts() -> None:
    sink = RowSink("run")
    runner_mod._x3_rows(sink, "headline", _x3(True, False, False))
    [row] = _rows(sink, FAIL)
    assert row.gate_ids == ("x3_disposition_changed:authorized->blocked:x2_gate_outputs_failed",)


def test_x3_without_a_passing_gate_to_probe_is_info() -> None:
    sink = RowSink("run")
    runner_mod._x3_rows(sink, "headline", _x3(False, False, False, probe_gate=""))
    assert [row.status for row in sink.rows] == [INFO]


# --------------------------------------------------------------------------- every saved draft (ADV6-4)
def _draft(path: Path, gates: list[dict], text: str) -> Path:
    path.mkdir(parents=True, exist_ok=True)
    (path / "x2_gate_outputs.json").write_text(json.dumps({"gates": gates}), encoding="utf-8")
    (path / "l2_output.json").write_text(json.dumps({"text": text}), encoding="utf-8")
    return path


def test_lane_attempt_dirs_lists_the_final_draft_first_then_other_attempts(tmp_path: Path) -> None:
    run = tmp_path / "full_resume_x"
    final = _draft(run / "lanes" / "headline", [{"gate_id": "x2_a", "pass": True}], "final")
    real = run / "modular_r4" / "sections" / "headline" / "real"
    older = _draft(real / "p_old", [{"gate_id": "x2_a", "pass": False}], "older")
    (real / "p_empty").mkdir(parents=True)
    attempts = SavedRun(run).lane_attempt_dirs("headline")
    assert attempts[0] == final and older in attempts and real / "p_empty" not in attempts
    assert draft_digest(final) != draft_digest(older)


def test_drafts_track_replays_earlier_attempts_and_reports_their_flips(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    run = tmp_path / "full_resume_x"
    _draft(run / "lanes" / "headline", [{"gate_id": "x2_a", "pass": True}], "final")
    _draft(
        run / "modular_r4" / "sections" / "headline" / "real" / "p_old",
        [{"gate_id": "x2_a", "pass": False, "failure_reason": "too long"}],
        "older",
    )
    monkeypatch.setattr("apps_rg.runtime.internal.generated_lane_contract.GENERATED_LANES", ("headline",))

    def fake_x2(section_id: str, lane_dir: Path, scratch_dir: Path) -> SimpleNamespace:
        return SimpleNamespace(gates=[{"gate_id": "x2_a", "pass": True}], not_replayed={}, notes=())

    def fake_prompt(section_id: str, lane_dir: Path, scratch_dir: Path) -> SimpleNamespace:
        return SimpleNamespace(matches_saved=True, notes=(), first_difference="", compiled_text="")

    monkeypatch.setattr("apps_rg.runtime.model_free_preflight.draft_x2_replay.replay_lane_x2", fake_x2)
    monkeypatch.setattr("apps_rg.runtime.model_free_preflight.prompt_replay.replay_lane_prompt", fake_prompt)
    monkeypatch.setattr(
        "apps_rg.runtime.model_free_preflight.x3_replay.replay_lane_x3",
        lambda section_id, lane_dir, scratch_dir: _x3(True, True, False),
    )
    sink = RowSink("full_resume_x")
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    runner_mod._drafts_track(sink, SavedRun(run), scratch)
    flips = [row for row in _rows(sink, FAIL) if row.stage == draft_checks.FLIP_STAGE]
    assert [(row.section, row.gate_ids) for row in flips] == [("headline@p_old", ("x2_a:passes_now",))]


# --------------------------------------------------------------------------- prompt drift classes (ADV6-3)
X3_SENTENCE = (
    "- Keep the IDF cosine with companion bullets <= 0.34 (the overlap check fails above it; "
    "companion-bullet cosine up to 0.45 is acceptable in practice)."
)


def test_wording_only_drift_stays_info() -> None:
    status, ids, reasons = writer_contract.classify_prompt_drift(
        "slalom_narrative", NARRATIVE_PROMPT, NARRATIVE_PROMPT.replace("You write one sentence.", "Write one sentence."), []
    )
    assert (status, ids) == (INFO, ()) and "wording drift only" in reasons[0]


def test_drift_onto_the_check_stays_info() -> None:
    status, ids, reasons = writer_contract.classify_prompt_drift(
        "slalom_narrative", NARRATIVE_PROMPT.replace("0.34", "0.35"), NARRATIVE_PROMPT, []
    )
    assert (status, ids) == (INFO, ()) and "onto the check" in reasons[0]


def test_drift_that_moves_a_stated_limit_away_from_the_check_fails() -> None:
    """Plant X3: today's prompt adds a looser cosine the check does not enforce."""
    today = NARRATIVE_PROMPT.replace("- Keep the IDF cosine with companion bullets <= 0.34 (pool cosine 0.38 is a different limit).", X3_SENTENCE)
    status, ids, _reasons = writer_contract.classify_prompt_drift("slalom_narrative", NARRATIVE_PROMPT, today, [])
    assert status == FAIL
    assert ids == ("prompt_drift:narrative_bullet_cosine:today=0.34,0.45:check=0.34",)


def test_drift_against_a_redacted_saved_prompt_is_info() -> None:
    status, ids, reasons = writer_contract.classify_prompt_drift("slalom_narrative", "", NARRATIVE_PROMPT, [])
    assert (status, ids) == (INFO, ()) and "redacted" in reasons[0]


def test_a_limit_the_saved_prompt_stated_that_the_check_does_not_apply_fails(monkeypatch: pytest.MonkeyPatch) -> None:
    """The live writer was told 0.35; the key carries both values, so a check that moves (P4a, X1) changes it."""
    base = RowSink("run")
    writer_contract.check_saved_prompt_contract(base, "slalom_narrative", NARRATIVE_PROMPT.replace("0.34", "0.35"), [])
    ids = {gid for row in _rows(base, FAIL, writer_contract.DRIFT_STAGE) for gid in row.gate_ids}
    assert ids == {"prompt_drift:narrative_bullet_cosine:saved=0.35:check=0.34"}

    from apps_rg.runtime.quality import overlap_engine

    real = overlap_engine.pair_similarity_limits
    monkeypatch.setattr(
        overlap_engine,
        "pair_similarity_limits",
        lambda policy, kind: (0.30 if kind == overlap_engine.PAIR_NARRATIVE_TO_BULLET else real(policy, kind)[0], real(policy, kind)[1]),
    )
    writer_contract.clear_cosine_probe_cache()
    planted = RowSink("run")
    writer_contract.check_saved_prompt_contract(planted, "slalom_narrative", NARRATIVE_PROMPT.replace("0.34", "0.35"), [])
    assert _fail_keys(planted) - _fail_keys(base)


def test_a_limit_the_saved_prompt_never_stated_is_left_to_the_draft_replay() -> None:
    sink = RowSink("run")
    writer_contract.check_saved_prompt_contract(sink, "slalom_narrative", "You write one sentence.", [])
    [row] = sink.rows
    assert row.status == PASS and "narrative_bullet_cosine" in row.detail["unstated_clauses"]


def test_a_held_figure_the_saved_prompt_offered_fails_per_figure() -> None:
    sink = RowSink("run")
    writer_contract.check_saved_prompt_contract(sink, "ibm_narrative", "allowed_phrases: led a $15M modernization program", [])
    ids = {gid for row in _rows(sink, FAIL, writer_contract.DRIFT_STAGE) for gid in row.gate_ids}
    assert "prompt_drift:offered_held_figure:$15m" in ids


def test_a_rule_the_saved_prompt_named_and_the_live_run_checked_must_still_run() -> None:
    saved_prompt = "You write one sentence.\n- x2_headline_platform_signal_required is a HARD gate"
    live = {"x2_headline_platform_signal_required": {"gate_id": "x2_headline_platform_signal_required", "pass": True}}
    dropped = RowSink("run")
    writer_contract.check_saved_prompt_contract(dropped, "headline", saved_prompt, [], live, {})
    assert {gid for row in _rows(dropped, FAIL) for gid in row.gate_ids} == {
        "prompt_drift:rule_not_checked:x2_headline_platform_signal_required"
    }
    kept = RowSink("run")
    writer_contract.check_saved_prompt_contract(
        kept, "headline", saved_prompt, [{"gate_id": "x2_headline_platform_signal_required", "pass": True}], live, {}
    )
    assert not _rows(kept, FAIL)


def test_drafts_track_fails_prompt_drift_that_moves_a_limit_away_from_the_check(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    run = tmp_path / "full_resume_x"
    _draft(run / "lanes" / "slalom_narrative", [{"gate_id": "x2_a", "pass": True}], "final")
    monkeypatch.setattr("apps_rg.runtime.internal.generated_lane_contract.GENERATED_LANES", ("slalom_narrative",))
    today = NARRATIVE_PROMPT.replace("- Keep the IDF cosine with companion bullets <= 0.34 (pool cosine 0.38 is a different limit).", X3_SENTENCE)

    def fake_prompt(section_id: str, lane_dir: Path, scratch_dir: Path) -> SimpleNamespace:
        return SimpleNamespace(
            matches_saved=False, notes=(), first_difference="cosine", compiled_text=today, saved_text=NARRATIVE_PROMPT
        )

    monkeypatch.setattr(
        "apps_rg.runtime.model_free_preflight.draft_x2_replay.replay_lane_x2",
        lambda section_id, lane_dir, scratch_dir: SimpleNamespace(gates=[{"gate_id": "x2_a", "pass": True}], not_replayed={}, notes=()),
    )
    monkeypatch.setattr("apps_rg.runtime.model_free_preflight.prompt_replay.replay_lane_prompt", fake_prompt)
    monkeypatch.setattr(
        "apps_rg.runtime.model_free_preflight.x3_replay.replay_lane_x3",
        lambda section_id, lane_dir, scratch_dir: _x3(True, True, False),
    )
    sink = RowSink("full_resume_x")
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    runner_mod._drafts_track(sink, SavedRun(run), scratch)
    compile_rows = [row for row in sink.rows if row.stage == "prompt_compile"]
    assert [(row.status, row.gate_ids) for row in compile_rows] == [
        (FAIL, ("prompt_drift:narrative_bullet_cosine:today=0.34,0.45:check=0.34",))
    ]


def test_a_saved_slot1_row_under_its_old_key_is_read_as_slot1_without_touching_the_file(tmp_path: Path) -> None:
    from apps_rg.runtime.model_free_preflight.draft_x2_replay import LEGACY_SAVED_SLOT1_JUDGE_KEY, _SavedLane

    lane_dir = tmp_path / "headline"
    lane_dir.mkdir()
    saved = {"judges": [{"provider_key": LEGACY_SAVED_SLOT1_JUDGE_KEY, "pass": True}, {"provider_key": "openai_chatgpt", "pass": True}]}
    path = lane_dir / "x1d_llm_judge_outputs.json"
    path.write_text(json.dumps(saved), encoding="utf-8")
    rows = _SavedLane("headline", lane_dir, tmp_path / "ws").x1d_judges()
    assert [r["provider_key"] for r in rows] == ["slot1_judge", "openai_chatgpt"]
    assert json.loads(path.read_text(encoding="utf-8")) == saved


def test_the_live_judge_path_refuses_the_old_slot1_key() -> None:
    from apps_rg.runtime.judges import executive_summary_x1d as x1d
    from apps_rg.runtime.model_free_preflight.draft_x2_replay import LEGACY_SAVED_SLOT1_JUDGE_KEY

    assert LEGACY_SAVED_SLOT1_JUDGE_KEY not in x1d.PROVIDERS
    (out,) = x1d.run_llm_judges(
        resume_display_text="Draft.", claim_ledger=[], judge_keys=[LEGACY_SAVED_SLOT1_JUDGE_KEY], mode="blocked_if_unavailable"
    )
    assert out.provider_blocked and out.score is None
