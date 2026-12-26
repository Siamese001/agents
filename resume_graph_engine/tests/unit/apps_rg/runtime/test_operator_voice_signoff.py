"""The operator's voice sign-off: what it refuses, what it stops on, and who may call it.

The second review is stood in for here (``_second_review_says``), because it needs judges and a real
career graph. The re-check of an edited line on real files is held by the tests at the end, which need
a saved run whose final review failed on voice only (``APPS_RG_VOICE_SIGNOFF_RUN_DIR``).
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import pytest

from apps_rg.runtime.assembly.final_resume_manifest import FinalResumePaths
from apps_rg.runtime.assembly.final_resume_x2 import gate_x2_full_resume_llm_coherence_aggregation
from apps_rg.runtime.judges import x1d_ide_cli
from apps_rg.runtime.model_free_preflight.transport_guard import source_tree_stamp
from apps_rg.runtime.operator_voice_signoff import command, revision, rules
from infrastructure.sdks_mcps.openai_cli_transport import OpenAICliResult
from tests.helpers.voice_signoff_run import (
    FLAGGED,
    OTHER_LINE,
    answer,
    build_run,
    edit,
    final_resume,
    write,
    write_decisions,
    write_review,
)

REPO_ROOT = Path(__file__).resolve().parents[5]
NEW = "Built a review desk that gave claims teams one place to check each file."
FACTS, REPEATS, ROLE_FIT = "end_to_end_factual_consistency", "zero_cross_section_metric_echo", "unified_mandate_arc"
VOICE = rules.VOICE_CHECK
JUDGES = rules.REQUIRED_JUDGE_PROVIDER_KEYS
SAVED_RUN = os.environ.get("APPS_RG_VOICE_SIGNOFF_RUN_DIR", "")


def _refuses(run: Path, reason: str) -> None:
    with pytest.raises(rules.SignoffRefused, match=reason):
        rules.open_case(run)


def _edit_judge(run: Path, **changes: Any) -> None:
    """Change one judge's row the same way in both files that hold it."""
    assembly = run / rules.ASSEMBLY_REL
    for name, key in (("full_resume_llm_coherence_review.json", "judge_verdicts"), ("x1d_full_resume_judge_outputs.json", "judges")):
        rows = json.loads((assembly / name).read_text(encoding="utf-8"))[key]
        edit(assembly / name, **{key: [{**rows[0], **changes}, *rows[1:]]})


# --------------------------------------------------------------------------------- which runs qualify
def test_a_voice_only_miss_opens_a_case_with_the_flagged_line(tmp_path: Path) -> None:
    case = rules.open_case(build_run(tmp_path))
    assert case.flagged_lines == (FLAGGED,)
    assert [(r.score, r.mark, r.failed_checks) for r in case.readings] == [(0.8, 0.85, (VOICE,))] * 2


@pytest.mark.parametrize("check", [FACTS, REPEATS, ROLE_FIT])
def test_any_other_no_is_refused(tmp_path: Path, check: str) -> None:
    _refuses(build_run(tmp_path, {VOICE: FLAGGED, check: OTHER_LINE}), f"more than writing voice.*{check}")


def test_a_run_the_judges_passed_has_nothing_to_sign_off(tmp_path: Path) -> None:
    _refuses(build_run(tmp_path, {}), "nothing to sign off")


@pytest.mark.parametrize(
    ("changes", "reason"),
    [
        ({"mocked": True}, "mocked"),
        ({"evaluator_mode": "MOCK"}, "mocked"),
        ({"provider_blocked": True, "provider_status": "BLOCKED_TIMEOUT"}, "blocked"),
        ({"provider_available": False}, "blocked"),
        ({"dimension_verdicts_inferred": True}, "not returned by the model"),
        ({"normalized_threshold": 0.75}, "pass mark"),
        ({"normalized_score": None}, "no score"),
        ({"dimension_verdicts": {VOICE: {"pass": False}}}, "does not answer exactly"),
        ({"unsupported_claims": ["a claim"]}, "could not support"),
        ({"pass": True}, "does not match its checks"),
        ({"conversation_id": "another"}, "0 saved answers"),
        ({"provider_key": "someone_else"}, "must have answered once each"),
    ],
)
def test_a_judge_without_a_full_verdict_is_refused(tmp_path: Path, changes: dict[str, Any], reason: str) -> None:
    run = build_run(tmp_path)
    _edit_judge(run, **changes)
    _refuses(run, reason)


def test_a_missing_judge_is_refused(tmp_path: Path) -> None:
    run, assembly = build_run(tmp_path), rules.ASSEMBLY_REL
    rows = json.loads((run / assembly / "x1d_full_resume_judge_outputs.json").read_text(encoding="utf-8"))["judges"][:1]
    edit(run / assembly / "x1d_full_resume_judge_outputs.json", judges=rows)
    edit(run / assembly / "full_resume_llm_coherence_review.json", judge_verdicts=rows)
    _refuses(run, "must have answered once each")


def test_a_yes_without_proof_counts_as_a_no(tmp_path: Path) -> None:
    run, resume = build_run(tmp_path), final_resume()
    unproved = answer(resume)
    unproved["checks"][FACTS]["evidence_span"] = "words the resume does not hold"
    write_review(run / rules.ASSEMBLY_REL, resume, {JUDGES[0]: unproved, JUDGES[1]: answer(resume)})
    _refuses(run, "without proof")


def test_a_verdict_that_differs_from_the_saved_answer_is_refused(tmp_path: Path) -> None:
    run, resume = build_run(tmp_path), final_resume()
    said = answer(resume, {VOICE: FLAGGED, FACTS: OTHER_LINE})
    raw = sorted((run / rules.ASSEMBLY_REL / "coherence_judge_providers").glob(f"{JUDGES[0]}_*"))[0]
    edit(raw, structured_output=said)
    _refuses(run, "differently from the judge's saved answer")


@pytest.mark.parametrize(
    ("relative", "changes", "reason"),
    [
        ("lanes/ibm_bullets/x2_gate_outputs.json", {"gates": [{"gate_id": "x2_example", "pass": False}]}, "section ibm_bullets"),
        ("lanes/ibm_bullets/x3_disposition.json", {"x3_code": "X3_BLOCK"}, "section ibm_bullets"),
        ("lanes/headline/final_materialized_acceptance_contract.json", {"x1d_model_backed_pass_provider_keys": [JUDGES[0]]}, "both of its judges"),
        ("lanes/headline/l2_output.json", {"headline_line": "Another"}, "not the text in the resume"),
        ("modular_r4/final_resume_assembly/cross_section_x2_gate_outputs.json", {"all_pass": False, "failed_gate_ids": ["x"]}, "cross-section"),
        ("modular_r4/final_resume_assembly/aggregation_preflight.json", {"all_pass": False}, "preflight"),
        ("modular_r4/final_resume_assembly/final_resume_receipt.json", {"whole_resume_graph_evidence_release_pass": False}, "unproven evidence"),
        ("modular_r4/final_resume_assembly/full_resume_llm_coherence_review.json", {"blockers": ["evidence_incomplete"]}, "also blocked by"),
        ("modular_r4/final_resume_assembly/full_resume_llm_coherence_review.json", {"pass_threshold": 0.7}, "pass mark"),
        ("modular_r4/final_resume_assembly/full_resume_llm_coherence_review.json", {"skipped": True}, "did not run"),
        ("apps_rg_whole_run_exit_review_packet.json", {"signals": {}}, "also failed on"),
    ],
)
def test_a_failed_or_missing_check_anywhere_else_is_refused(tmp_path: Path, relative: str, changes: dict[str, Any], reason: str) -> None:
    run = build_run(tmp_path)
    edit(run / relative, **changes)
    _refuses(run, reason)


def test_a_second_failed_whole_resume_check_is_refused(tmp_path: Path) -> None:
    run = build_run(tmp_path)
    gates = [{"gate_id": g, "pass": False} for g in ("x2_sections", rules.REVIEW_GATE)]
    edit(run / rules.ASSEMBLY_REL / "final_resume_x2_gate_outputs.json", gates=gates, failed_gate_ids=["x2_sections", rules.REVIEW_GATE])
    _refuses(run, "whole-resume checks failed")


def test_a_resume_changed_after_the_review_is_refused(tmp_path: Path) -> None:
    run = build_run(tmp_path)
    write(run / rules.ASSEMBLY_REL / "final_resume.json", final_resume({OTHER_LINE: "Cut the close to one day."}))
    _refuses(run, "about another resume")
    write(run / rules.ASSEMBLY_REL / "final_resume.json", {**final_resume({OTHER_LINE: "x"}), "final_resume_hash": final_resume()["final_resume_hash"]})
    _refuses(run, "does not match its own hash")


@pytest.mark.parametrize(("quote", "lines", "found"), [("not there", ["a line"], "no printed line"), ("same words", ["same words", "the same words again"], "2 printed lines")])
def test_a_quote_that_cannot_be_placed_on_one_line_is_refused(quote: str, lines: list[str], found: str) -> None:
    with pytest.raises(rules.SignoffRefused, match=found):
        rules.place_quote(quote, lines)


# --------------------------------------------------------------------------------- the decisions file
@pytest.mark.parametrize(
    ("changes", "reason"),
    [
        ({"schema": "other"}, "must say schema"),
        ({"run_id": "full_resume_other"}, "another run or another text"),
        ({"final_resume_hash": "0" * 64}, "another run or another text"),
        ({"recorded_by": ""}, "recorded_by"),
        ({"decisions": []}, "at least one decision"),
    ],
)
def test_a_file_that_is_not_for_this_text_is_refused(tmp_path: Path, changes: dict[str, Any], reason: str) -> None:
    run = build_run(tmp_path)
    path = write_decisions(tmp_path / "d.json", run, {FLAGGED: NEW}, **changes)
    with pytest.raises(rules.SignoffRefused, match=reason):
        rules.read_decisions(path, rules.open_case(run))


@pytest.mark.parametrize(
    ("changes", "reason"),
    [
        ({"decided_by": ""}, "missing decided_by"),
        ({"how": None}, "missing how"),
        ({"decided_at": "2020-01-01T00:00:00+00:00"}, "before the review"),
        ({"decided_at": "2999-01-01T00:00:00+00:00"}, "in the future"),
        ({"decided_at": "2026-12-24T10:00:00"}, "no time zone"),
        ({"approved_text": "two\nlines"}, "one line"),
        ({"approved_text": "• marked"}, "no bullet mark"),
        ({"original_text": OTHER_LINE}, "no decision on a flagged line"),
    ],
)
def test_an_incomplete_decision_is_refused(tmp_path: Path, changes: dict[str, Any], reason: str) -> None:
    run = build_run(tmp_path)
    path = write_decisions(tmp_path / "d.json", run, {FLAGGED: NEW})
    row = json.loads(path.read_text(encoding="utf-8"))["decisions"][0]
    edit(path, decisions=[{**row, **changes}])
    with pytest.raises(rules.SignoffRefused, match=reason):
        rules.read_decisions(path, rules.open_case(run))


def test_the_file_cannot_change_a_line_nobody_flagged_or_come_from_the_run(tmp_path: Path) -> None:
    run = build_run(tmp_path)
    case = rules.open_case(run)
    with pytest.raises(rules.SignoffRefused, match="no judge flagged"):
        rules.read_decisions(write_decisions(tmp_path / "d.json", run, {FLAGGED: NEW, OTHER_LINE: "x"}), case)
    for folder in (run, rules.result_folder(run)):
        with pytest.raises(rules.SignoffRefused, match="outside the run"):
            rules.read_decisions(write_decisions(folder / "d.json", run, {FLAGGED: NEW}), case)


# --------------------------------------------------------------------------------- what the second review decides
def _second_review_says(monkeypatch: pytest.MonkeyPatch, *answers_no: dict[str, str]) -> None:
    """Stand in for the re-check and both judges; each call to the command uses the next answer."""
    queue = list(answers_no)

    def build(case: rules.SignoffCase, decisions: Any, attempt: Path) -> revision.Revision:
        run = attempt / "revised" / case.run_dir.name
        resume = final_resume({d.original_text: d.approved_text for d in decisions})
        unused = Path("unused")
        return revision.Revision(run, FinalResumePaths(attempt, unused, unused, unused, unused, run / rules.ASSEMBLY_REL, unused), resume, {}, "")

    def review(made: revision.Revision, started: list[str], *, max_calls: int) -> None:
        no = queue.pop(0)
        started += ["a", "b"]
        write_review(made.paths.output_dir, made.final_resume, {key: answer(made.final_resume, no) for key in JUDGES}, reviewed=datetime.now(timezone.utc))

    monkeypatch.setattr(revision, "build_revision", build)
    monkeypatch.setattr(revision, "review_again", review)


def _apply(tmp_path: Path, run: Path, wording: dict[str, str]) -> dict[str, Any]:
    return command.apply_signoff(run, write_decisions(tmp_path / "d.json", run, wording))


def test_voice_no_again_on_the_decided_line_is_covered(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    run = build_run(tmp_path)
    before = source_tree_stamp(run)
    _second_review_says(monkeypatch, {VOICE: NEW[6:]})
    result = _apply(tmp_path, run, {FLAGGED: NEW})
    assert (result["status"], result["released"], result["judge_pass"]) == (command.CLEARED_BY_USER, True, False)
    assert [r["score"] for r in result["final_review"]] == [0.8, 0.8], "scores are recorded as given"
    assert "slot1_judge 0.80" in result["plain_status"] and "mark 0.85" in result["plain_status"]
    assert source_tree_stamp(run) == before
    attempt = Path(result["attempt_folder"])
    command.verify_signoff(attempt)
    review = rules.read_object(attempt / result["assembly_folder"] / "full_resume_llm_coherence_review.json")
    assert review["full_resume_coherence_pass"] is False, "the engine's own review still reads as a miss"


def test_a_judge_pass_on_the_edited_text_has_its_own_status(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _second_review_says(monkeypatch, {})
    result = _apply(tmp_path, build_run(tmp_path), {FLAGGED: NEW})
    assert (result["status"], result["judge_pass"]) == (command.JUDGES_PASSED_EDIT, True)
    command.verify_signoff(Path(result["attempt_folder"]))


@pytest.mark.parametrize("check", [FACTS, REPEATS, ROLE_FIT])
def test_a_second_review_with_any_other_no_releases_nothing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, check: str) -> None:
    _second_review_says(monkeypatch, {VOICE: NEW, check: OTHER_LINE})
    result = _apply(tmp_path, build_run(tmp_path), {FLAGGED: NEW})
    assert (result["status"], result["released"]) == (command.STOPPED_OTHER_CHECK, False)
    assert not (Path(result["attempt_folder"]) / "resume.docx").exists()


def test_voice_no_on_another_line_stops_and_the_user_can_then_decide_it(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    run = build_run(tmp_path)
    _second_review_says(monkeypatch, {VOICE: OTHER_LINE})  # one answer only: asking twice would fail
    stopped = _apply(tmp_path, run, {FLAGGED: NEW})
    assert (stopped["status"], stopped["released"]) == (command.STOPPED_NEW_VOICE_LINE, False)
    assert stopped["voice_lines_not_decided"] == [OTHER_LINE]
    with pytest.raises(rules.SignoffRefused, match="nothing was released"):
        command.verify_signoff(Path(stopped["attempt_folder"]))
    with pytest.raises(rules.SignoffRefused, match="not repeated for a better score"):
        _apply(tmp_path, run, {FLAGGED: NEW})
    cleared = _apply(tmp_path, run, {FLAGGED: NEW, OTHER_LINE: OTHER_LINE})
    assert cleared["status"] == command.CLEARED_BY_USER and cleared["attempt_folder"].endswith("attempt_2")
    assert cleared["judge_calls"] == [] and "attempt_1" in cleared["review_reused_from"]
    assert cleared["final_review"] == stopped["final_review"]
    command.verify_signoff(Path(cleared["attempt_folder"]))


def test_editing_the_second_line_is_new_text_and_is_reviewed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    run = build_run(tmp_path)
    _second_review_says(monkeypatch, {VOICE: OTHER_LINE}, {})
    _apply(tmp_path, run, {FLAGGED: NEW})
    passed = _apply(tmp_path, run, {FLAGGED: NEW, OTHER_LINE: "Cut the monthly close from nine days to four."})
    assert (passed["status"], len(passed["judge_calls"]), passed["review_reused_from"]) == (command.JUDGES_PASSED_EDIT, 2, "")


def test_an_earlier_review_changed_on_disk_is_not_reused(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    run = build_run(tmp_path)
    _second_review_says(monkeypatch, {VOICE: OTHER_LINE})
    stopped = _apply(tmp_path, run, {FLAGGED: NEW})
    edit(Path(stopped["attempt_folder"]) / stopped["assembly_folder"] / "full_resume_llm_coherence_review.json", target_role="Another")
    result = _apply(tmp_path, run, {FLAGGED: NEW, OTHER_LINE: OTHER_LINE})
    assert (result["status"], result["released"]) == (command.REFUSED, False)


def test_an_ordinary_run_still_blocks_whether_or_not_a_decision_exists(tmp_path: Path) -> None:
    run = build_run(tmp_path)
    review = rules.ASSEMBLY_REL / "full_resume_llm_coherence_review.json"
    assert gate_x2_full_resume_llm_coherence_aggregation(rules.read_object(run / review), required=True).pass_ is False
    result = _apply(tmp_path, run, {FLAGGED: FLAGGED})
    assert result["released"] is True
    for where in (run / review, Path(result["attempt_folder"]) / result["assembly_folder"] / review.name):
        assert gate_x2_full_resume_llm_coherence_aggregation(rules.read_object(where), required=True).pass_ is False


# --------------------------------------------------------------------------------- the approval covers one text
def test_any_change_after_the_approval_voids_it(tmp_path: Path) -> None:
    result = _apply(tmp_path, build_run(tmp_path), {FLAGGED: FLAGGED})
    attempt = Path(result["attempt_folder"])
    for name in result["bound_files"]:
        path = attempt / name
        kept = path.read_bytes()
        path.write_bytes(kept + b" ")
        with pytest.raises(rules.SignoffRefused, match="VOID"):
            command.verify_signoff(attempt)
        path.write_bytes(kept)
    command.verify_signoff(attempt)
    edit(attempt / command.RESULT_FILE, judge_pass=True)
    with pytest.raises(rules.SignoffRefused, match="VOID: the sign-off record was changed"):
        command.verify_signoff(attempt)


def test_the_status_names_are_not_codes_any_reader_takes_for_a_pass() -> None:
    names = {command.CLEARED_BY_USER, command.STOPPED_NEW_VOICE_LINE, command.STOPPED_OTHER_CHECK, command.REFUSED}
    assert not [n for n in names if re.search(r"ALLOW|SUCCESS|MODEL_BACKED|^PASS", n)]


# --------------------------------------------------------------------------------- limits on the command itself
def test_nothing_else_calls_the_command_or_names_its_decisions_file() -> None:
    own = {REPO_ROOT / "ops_scripts/resume_voice_signoff.py"}
    package = REPO_ROOT / "resume_graph_engine/src/apps_rg/runtime/operator_voice_signoff"
    marks = ("operator_voice_signoff", "resume_voice_signoff", rules.DECISIONS_SCHEMA)
    # The assurance agents' catalogs (which agent owns each production file, and which test files its preflight runs) and the
    # merge stage that lists the test files it runs.
    catalogs = {
        "tools/resume_regression_tests_gate.py",
        "tools/prompt_scope_isolation.py",
        "tools/run_sidecar.py",
        "tools/validate_sidecar_separation.py",
        "automations/prompts/agents_domain_synthesis_pipelines_agent.md",
    }
    listed_paths = (
        "ops_scripts/resume_voice_signoff.py",
        "resume_graph_engine/tests/unit/apps_rg/runtime/test_operator_voice_signoff.py",
        "resume_graph_engine/tests/end_to_end/test_operator_voice_signoff_e2e.py",
    )
    found = []
    roots = ("agents", "apps_eval", "apps_model_telemetry", "apps_research", "outreach_engine", "resume_engine", "resume_graph_engine", "infrastructure", "ops_scripts", "scripts", "tools", "automations", ".githooks")
    for root in roots:
        for path in (REPO_ROOT / root).rglob("*"):
            if path.suffix not in {".py", ".sh", ".yaml", ".yml", ".json", ".md", ""} or not path.is_file():
                continue
            relative = path.relative_to(REPO_ROOT)
            if path in own or package in path.parents or {"tests", "artifacts", "__pycache__", ".pytest_cache"} & set(relative.parts):
                continue
            text = path.read_text(encoding="utf-8", errors="replace")
            if relative.as_posix() in catalogs:
                # An ownership or check list may name the command and its two test files by path; it still may not import, call or
                # name anything else of it, and never its decisions file.
                for listed in listed_paths:
                    text = text.replace(listed, "")
            if any(mark in text for mark in marks):
                found.append(str(relative))
    assert found == []


def test_the_judge_call_limit_stops_the_next_call(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(x1d_ide_cli, "run_openai_cli_structured", lambda prompt, **_: prompt)
    started: list[str] = []
    with revision._limited_judge_calls(1, started):
        assert x1d_ide_cli.run_openai_cli_structured("q") == "q"
        with pytest.raises(revision.JudgeCallLimit):
            x1d_ide_cli.run_openai_cli_structured("q")
    assert started == [hashlib.sha256(b"q").hexdigest()]


@pytest.mark.parametrize("line", ["Leads small teams that ship working tools.", "Operations and Platform Leader", "Early roles in accounting."])
def test_a_line_that_is_not_one_claim_can_be_approved_but_not_edited(tmp_path: Path, line: str) -> None:
    with pytest.raises(rules.SignoffRefused, match="only a job bullet"):
        revision._edited_section(rules.open_case(build_run(tmp_path)), line)


# --------------------------------------------------------------------------------- the re-check on a real saved run
needs_saved_run = pytest.mark.skipif(not SAVED_RUN, reason="needs APPS_RG_VOICE_SIGNOFF_RUN_DIR: a saved run (private, not in git) that failed on voice only")


@pytest.fixture(name="saved_run")
def _saved_run(tmp_path: Path) -> Path:
    copy = tmp_path / Path(SAVED_RUN).name
    shutil.copytree(SAVED_RUN, copy, symlinks=True)
    return copy


@needs_saved_run
@pytest.mark.parametrize("added", [" and saved $987 million in year one", " — with a dash"])
def test_an_edit_that_fails_a_drafted_lines_checks_is_refused_before_any_judge(saved_run: Path, monkeypatch: pytest.MonkeyPatch, added: str) -> None:
    calls: list[str] = []
    monkeypatch.setattr(x1d_ide_cli, "run_openai_cli_structured", lambda prompt, **_: calls.append(prompt))
    line = rules.open_case(saved_run).flagged_lines[0]
    path = write_decisions(saved_run.parent / "d.json", saved_run, {line: line.rstrip(".") + added + "."})
    row = json.loads(path.read_text(encoding="utf-8"))["decisions"][0]
    edit(path, decisions=[{**row, "decided_at": datetime.now(timezone.utc).isoformat()}])
    result = command.apply_signoff(saved_run, path)
    assert (result["status"], result["released"]) == (command.REFUSED, False), result["plain_status"]
    assert "new wording" in result["plain_status"]
    assert calls == []


@needs_saved_run
def test_a_sound_edit_is_rechecked_and_the_judges_see_only_that_line_change(saved_run: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    case = rules.open_case(saved_run)
    line = case.flagged_lines[0]
    new = line.replace("holistic ground-truth and deterministic", "ground-truth and deterministic")
    assert new != line
    raw = sorted((saved_run / rules.ASSEMBLY_REL / "coherence_judge_providers").glob("*_raw_*.json"))[0]
    said = rules.read_object(raw)["structured_output"]
    said["checks"][VOICE]["evidence_span"] = new[:80]
    prompts: list[str] = []

    def judge(prompt: str, *, model: str, effort: str | None = None, **_: Any) -> OpenAICliResult:
        prompts.append(prompt)
        return OpenAICliResult(
            model_requested=model, judge_model_label=model, effort=effort, status="completed",
            response=json.dumps(said), structured_output=said, thread_id=f"thread-{len(prompts)}",
        )  # fmt: skip

    monkeypatch.setattr(x1d_ide_cli, "run_openai_cli_structured", judge)
    monkeypatch.setattr(x1d_ide_cli, "openai_cli_ready", lambda _binary=None: (True, ""))
    before = source_tree_stamp(saved_run)
    path = write_decisions(saved_run.parent / "d.json", saved_run, {line: new})
    row = json.loads(path.read_text(encoding="utf-8"))["decisions"][0]
    edit(path, decisions=[{**row, "decided_at": datetime.now(timezone.utc).isoformat()}])
    result = command.apply_signoff(saved_run, path)
    assert result["status"] == command.CLEARED_BY_USER, result["plain_status"]
    assert len(prompts) == 2 and new in prompts[0] and line not in prompts[0]
    old_text = rules.printed_lines(case.final_resume)
    assert [entry for entry in old_text if entry not in prompts[0]] == [line]
    assert source_tree_stamp(saved_run) == before
    command.verify_signoff(Path(result["attempt_folder"]))
