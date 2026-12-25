"""The operator's voice sign-off command: show the flagged lines, apply decisions, verify a result.

The launcher is ``ops_scripts/resume_voice_signoff.py``. The command never writes a decisions file and
never fills one in; it reads the one it is given and records where it came from. Each use gets its own
numbered attempt folder beside the run, so no attempt can be hidden or overwritten, and the same
decisions cannot be tried again for a better score.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import shutil
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Mapping, Sequence

from apps_rg.runtime.aggregation.preflight import AggregationPreflightError
from apps_rg.runtime.assembly.full_resume_text import flatten_final_resume_to_text
from apps_rg.runtime.assembly.final_resume_x2 import canonical_json_sorted, sha256_utf8
from apps_rg.runtime.c0.resume_graph_allocation import ResumeGraphAllocationError
from apps_rg.runtime.final_resume_outputs import emit_final_resume_product_outputs
from apps_rg.runtime.model_free_preflight.transport_guard import source_tree_stamp, stamp_delta
from apps_rg.runtime.operator_voice_signoff import revision as revisions
from apps_rg.runtime.operator_voice_signoff.rules import (
    ASSEMBLY_REL,
    DECISIONS_SCHEMA,
    VOICE_CHECK,
    Decision,
    JudgeReading,
    SignoffCase,
    SignoffRefused,
    check_assembly,
    check_resume_hash,
    open_case,
    other_failed_checks,
    place_quote,
    printed_lines,
    read_decisions,
    read_object,
    read_review,
    result_folder,
    voice_lines,
)
from apps_rg.runtime.orchestration.patch_run import PatchRunInputError
from apps_rg.runtime.run_output_contract import FINAL_RESUME_DOCX_RELPATH, FINAL_RESUME_OUTPUT_TXT

RESULT_SCHEMA = "apps_rg.voice_signoff_result.v1"
RESULT_FILE = "voice_signoff_result.json"
DEFAULT_MAX_JUDGE_CALLS = 4

# Never named like a judge pass or an X3 code: no reader of those can take one for the other.
CLEARED_BY_USER = "VOICE_CLEARED_BY_USER"
JUDGES_PASSED_EDIT = "JUDGES_PASSED_THE_USER_EDITED_TEXT"
STOPPED_NEW_VOICE_LINE = "STOPPED_VOICE_NO_ON_ANOTHER_LINE"
STOPPED_OTHER_CHECK = "STOPPED_REVIEW_NO_BEYOND_VOICE"
REFUSED = "REFUSED"
RELEASED_STATUSES = frozenset({CLEARED_BY_USER, JUDGES_PASSED_EDIT})

EXIT_RELEASED, EXIT_REFUSED, EXIT_STOPPED = 0, 2, 3
_ASSEMBLY_ERRORS = (AggregationPreflightError, ResumeGraphAllocationError, PatchRunInputError, OSError, ValueError)
_LIMITS = (
    "This record cannot prove that a person wrote the decisions file; it shows only where the file was, what it said and when it changed.",
    "The digests show whether the text, the decisions or the review changed later; someone who can edit these files can also rewrite this record.",
    "A section whose line was edited keeps its judges' verdicts on the earlier wording; only its deterministic checks and the whole-resume review read the new line.",
)


def _scores(readings: Sequence[JudgeReading]) -> str:
    return ", ".join(f"{r.provider_key} {r.score:.2f}" for r in readings)


def _plain_status(status: str, readings: Sequence[JudgeReading], decisions: Sequence[Decision]) -> str:
    mark = readings[0].mark if readings else None
    who = ", ".join(dict.fromkeys(d.decided_by for d in decisions))
    if status == CLEARED_BY_USER:
        return f"The voice check was cleared by the user ({who}), not passed by the judges: {_scores(readings)}, mark {mark}. Every other check passed."
    if status == JUDGES_PASSED_EDIT:
        return f"Both judges passed the text the user ({who}) edited: {_scores(readings)}, mark {mark}."
    if status == STOPPED_NEW_VOICE_LINE:
        return f"Not released: a judge answered NO to writing voice on a line the user has not decided. {_scores(readings)}, mark {mark}."
    return f"Not released: a judge answered NO to more than writing voice. {_scores(readings)}, mark {mark}."


def _attempts(run_dir: Path) -> list[Path]:
    return sorted(result_folder(run_dir).glob("attempt_*"), key=lambda path: int(path.name.removeprefix("attempt_")))


def _earlier(run_dir: Path) -> tuple[tuple[str, ...], list[Any]]:
    """Lines an earlier attempt stopped on, and the decisions whose review the judges already gave."""
    flagged: list[str] = []
    judged: list[Any] = []
    for attempt in _attempts(run_dir):
        if not (attempt / RESULT_FILE).is_file():
            raise SignoffRefused(f"an earlier attempt did not finish; look at it before trying again: {attempt}")
        result = read_object(attempt / RESULT_FILE)
        flagged += [str(line) for line in result.get("voice_lines_not_decided") or []]
        if result.get("both_judges_answered") or result.get("released"):
            judged.append(sorted((d["original_text"], d["approved_text"]) for d in result["decisions"]))
    return tuple(flagged), judged


def _result_digest(result: Mapping[str, Any]) -> str:
    return sha256_utf8(canonical_json_sorted({key: value for key, value in result.items() if key != "result_sha256"}))


def _check_record(result: Mapping[str, Any]) -> None:
    if result.get("schema") != RESULT_SCHEMA or result.get("result_sha256") != _result_digest(result):
        raise SignoffRefused("VOID: the sign-off record was changed after it was written")


def _release(run_dir: Path, attempt: Path) -> dict[str, str]:
    """The resume files, made the way every run makes them, and copied to the top of the attempt."""
    contract = emit_final_resume_product_outputs(run_dir, repo_root=attempt, required=True)
    if contract.get("status") != "PASS":
        raise SignoffRefused(f"the resume files failed their checks: {contract.get('failed_gate_ids')}")
    shutil.copyfile(run_dir / FINAL_RESUME_OUTPUT_TXT, attempt / "resume.txt")
    shutil.copyfile(run_dir / FINAL_RESUME_DOCX_RELPATH, attempt / "resume.docx")
    return {"text": "resume.txt", "document": "resume.docx"}


def _bound_files(attempt: Path, names: Sequence[str]) -> dict[str, str]:
    return {name: hashlib.sha256((attempt / name).read_bytes()).hexdigest() for name in names}


def _reviewed_already(case: SignoffCase, decisions: Sequence[Decision], this_attempt: Path) -> Path | None:
    """The run folder of an earlier attempt whose judges already answered on exactly this text, if any.

    Deciding one more line as printed changes no text, so the judges are not asked again: a second
    answer on the same words would be a retry for a better score.
    """
    edits = sorted((d.original_text, d.approved_text) for d in decisions if d.edits)
    for attempt in _attempts(case.run_dir):
        if attempt == this_attempt:
            continue
        result = read_object(attempt / RESULT_FILE)
        same = sorted((d["original_text"], d["approved_text"]) for d in result["decisions"] if d["original_text"] != d["approved_text"])
        if result.get("status") != STOPPED_NEW_VOICE_LINE or same != edits:
            continue
        _check_record(result)
        if _bound_files(attempt, list(result["bound_files"])) != result["bound_files"]:
            raise SignoffRefused(f"the earlier review of this text was changed after it was written: {attempt}")
        return attempt / Path(str(result["assembly_folder"])).parents[1]
    return None


def _text_to_judge(case: SignoffCase, decisions: Sequence[Decision], attempt: Path, max_calls: int, result: dict[str, Any]) -> Path:
    """The run folder in this attempt that holds the decided text and both judges' review of it."""
    reviewed = _reviewed_already(case, decisions, attempt) if any(d.edits for d in decisions) else case.run_dir
    if reviewed is not None:
        run = attempt / "revised" / case.run_dir.name
        shutil.copytree(reviewed / ASSEMBLY_REL, run / ASSEMBLY_REL)
        result["review_reused_from"] = str(reviewed)
        return run
    revision = revisions.build_revision(case, decisions, attempt)
    result["checks_on_the_new_text"] = revision.checks
    try:
        revisions.review_again(revision, result["judge_calls"], max_calls=max_calls)
    finally:
        result["both_judges_answered"] = revisions.both_judges_answered(revision.paths.output_dir)
    return revision.run_dir


def _outcome(assembly: Path, decisions: Sequence[Decision], result: dict[str, Any]) -> str:
    """What the judges' review of this text, beside the user's decisions, allows."""
    review, readings = read_review(assembly)
    result["final_review"] = [r.to_dict() for r in readings]
    final_resume = read_object(assembly / "final_resume.json")
    check_resume_hash(final_resume, str(review.get("final_resume_hash") or ""), "the review")
    if other_failed_checks(readings):
        status = STOPPED_OTHER_CHECK
    elif review.get("full_resume_coherence_pass") is True and not any(r.failed_checks for r in readings):
        check_assembly(assembly, review_gate_failed=False)
        status = JUDGES_PASSED_EDIT
    else:
        check_assembly(assembly, review_gate_failed=True)
        decided = {d.approved_text for d in decisions}
        flagged = voice_lines(readings, printed_lines(final_resume))
        result["voice_lines_not_decided"] = [line for line in flagged if line not in decided]
        status = STOPPED_NEW_VOICE_LINE if result["voice_lines_not_decided"] else CLEARED_BY_USER
    result["plain_status"] = _plain_status(status, readings, decisions)
    return status


def apply_signoff(run_dir: Path, decisions_path: Path, *, max_judge_calls: int = DEFAULT_MAX_JUDGE_CALLS) -> dict[str, Any]:
    """Apply the operator's decisions to a saved run and write the result beside it.

    Raises ``SignoffRefused`` before anything is written when the run or the file does not qualify.
    A refusal found later, while re-checking, is written as this attempt's result.
    """
    case = open_case(run_dir)
    also_flagged, judged = _earlier(case.run_dir)
    decisions, source = read_decisions(decisions_path, case, also_flagged=also_flagged)
    if sorted((d.original_text, d.approved_text) for d in decisions) in judged:
        raise SignoffRefused("these decisions were already applied to this run; a review is not repeated for a better score")
    before = source_tree_stamp(case.run_dir)
    attempt = result_folder(case.run_dir) / f"attempt_{len(_attempts(case.run_dir)) + 1}"
    attempt.mkdir(parents=True, exist_ok=False)
    shutil.copyfile(source["path"], attempt / "decisions_as_read.json")

    result: dict[str, Any] = {
        "schema": RESULT_SCHEMA,
        "status": REFUSED,
        "released": False,
        "judge_pass": False,
        "plain_status": "",
        "written_utc": "",
        "source_run": str(case.run_dir),
        "source_final_resume_hash": case.final_resume_hash,
        "first_review": [r.to_dict() for r in case.readings],
        "flagged_lines": list(case.flagged_lines),
        "decisions": [d.to_dict() for d in decisions],
        "decisions_file": source,
        "final_review": [],
        "voice_lines_not_decided": [],
        "judge_calls": [],
        "both_judges_answered": False,
        "review_reused_from": "",
        "limits": list(_LIMITS),
    }
    try:
        released_run = _text_to_judge(case, decisions, attempt, max_judge_calls, result)
        status = _outcome(released_run / ASSEMBLY_REL, decisions, result)
        if moved := {kind: names for kind, names in stamp_delta(before, source_tree_stamp(case.run_dir)).items() if names}:
            raise SignoffRefused(f"the saved run changed while it was being signed off: {moved}")
        assembly = (released_run / ASSEMBLY_REL).relative_to(attempt)
        bound = ["decisions_as_read.json", *(str(assembly / name) for name in _REVIEW_FILES)]
        if status in RELEASED_STATUSES:
            result["resume_files"] = _release(released_run, attempt)
            bound += ["resume.txt", "resume.docx"]
        final_resume = read_object(attempt / assembly / "final_resume.json")
        result.update(
            final_resume_hash=final_resume["final_resume_hash"],
            printed_text_sha256=sha256_utf8(flatten_final_resume_to_text(final_resume)),
            assembly_folder=str(assembly),
            bound_files=_bound_files(attempt, bound),
            status=status,
            released=status in RELEASED_STATUSES,
            judge_pass=status == JUDGES_PASSED_EDIT,
        )
    except (SignoffRefused, *_ASSEMBLY_ERRORS) as exc:
        result["plain_status"] = f"Refused: {exc}"
    result["written_utc"] = datetime.now(timezone.utc).isoformat()
    result["result_sha256"] = _result_digest(result)
    (attempt / RESULT_FILE).write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return {**result, "attempt_folder": str(attempt)}


_REVIEW_FILES = ("final_resume.json", "full_resume_llm_coherence_review.json", "x1d_full_resume_judge_outputs.json")


def verify_signoff(attempt_dir: Path) -> dict[str, Any]:
    """Re-check a released result against its files. Raises ``SignoffRefused`` when the approval is void."""
    attempt = Path(attempt_dir).expanduser().resolve()
    result = read_object(attempt / RESULT_FILE)
    _check_record(result)
    if result.get("status") not in RELEASED_STATUSES or result.get("released") is not True:
        raise SignoffRefused(f"nothing was released: {result.get('plain_status')}")
    if (result.get("judge_pass") is True) != (result["status"] == JUDGES_PASSED_EDIT):
        raise SignoffRefused("VOID: the record does not say plainly who cleared the voice check")
    try:
        current = _bound_files(attempt, list(result.get("bound_files") or {}))
        text = (attempt / "resume.txt").read_text(encoding="utf-8")
    except OSError as exc:
        raise SignoffRefused(f"VOID: a file the approval covers is missing ({exc.filename})") from exc
    if changed := sorted(name for name, digest in current.items() if digest != result["bound_files"][name]):
        raise SignoffRefused(f"VOID: changed since the approval: {', '.join(changed)}")
    assembly = attempt / str(result["assembly_folder"])
    final_resume = read_object(assembly / "final_resume.json")
    check_resume_hash(final_resume, result["final_resume_hash"], "the approval")
    if text != flatten_final_resume_to_text(final_resume) or sha256_utf8(text) != result["printed_text_sha256"]:
        raise SignoffRefused("VOID: the resume file is not the approved text")
    _, readings = read_review(assembly)
    if [r.to_dict() for r in readings] != result["final_review"]:
        raise SignoffRefused("VOID: the judges' answers are not the ones the approval was given beside")
    if other_failed_checks(readings) or any(VOICE_CHECK in r.failed_checks for r in readings) == result["judge_pass"]:
        raise SignoffRefused("VOID: the judges' answers do not support this status")
    approved = {str(d["approved_text"]) for d in result["decisions"]}
    if any(line not in approved for line in voice_lines(readings, printed_lines(final_resume))):
        raise SignoffRefused("VOID: a judge flagged a line the user did not decide")
    return result


def _show(run_dir: Path) -> int:
    case = open_case(run_dir)
    print(f"Run {case.run_dir.name}: voice is the only problem. {_scores(case.readings)}, mark {case.readings[0].mark}.")
    for number, line in enumerate(case.flagged_lines, start=1):
        print(f"\nFlagged line {number}:\n  {line}")
        for reading in case.readings:
            if reading.voice_quote and place_quote(reading.voice_quote, printed_lines(case.final_resume)) == line:
                print(f"  {reading.provider_key} quoted: {reading.voice_quote}")
    print(
        f"\nThe decisions file must name schema {DECISIONS_SCHEMA}, run_id {case.run_dir.name},"
        f"\nfinal_resume_hash {case.final_resume_hash}, recorded_by, and for each flagged line:"
        "\noriginal_text, approved_text, decided_by, decided_at and how. This command does not write it."
    )
    return EXIT_RELEASED


def add_arguments(parser: argparse.ArgumentParser) -> argparse.ArgumentParser:
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--show", metavar="RUN_DIR", help="print the lines the judges flagged for voice; writes nothing")
    mode.add_argument("--apply", metavar="RUN_DIR", help="apply --decisions to this saved run; the result goes beside it")
    mode.add_argument("--verify", metavar="ATTEMPT_DIR", help="check that a released result still covers its files")
    parser.add_argument("--decisions", metavar="PATH", help="the user's decisions file (read, never written)")
    parser.add_argument(
        "--max-judge-calls", type=int, default=DEFAULT_MAX_JUDGE_CALLS, help="hard limit for the second review (default: %(default)s)"
    )
    return parser


def run(args: argparse.Namespace) -> int:
    try:
        if args.show:
            return _show(Path(args.show))
        if args.verify:
            print("Still valid. " + verify_signoff(Path(args.verify))["plain_status"])
            return EXIT_RELEASED
        if not args.decisions:
            raise SignoffRefused("--apply needs --decisions; this command never makes a decision itself")
        result = apply_signoff(Path(args.apply), Path(args.decisions), max_judge_calls=args.max_judge_calls)
    except SignoffRefused as exc:
        print(f"{REFUSED}: {exc}")
        return EXIT_REFUSED
    print(f"{result['status']}: {result['plain_status']}")
    for line in result["voice_lines_not_decided"]:
        print(f"  Not decided yet: {line}")
    print(f"Judge calls: {len(result['judge_calls'])}. Result: {result['attempt_folder']}")
    if result["released"]:
        return EXIT_RELEASED
    return EXIT_REFUSED if result["status"] == REFUSED else EXIT_STOPPED
