"""When the operator may clear the writing-voice check, and what one of their decisions covers.

Everything here reads files and refuses; nothing calls a model or writes. A sign-off is possible only
when both judges returned a full verdict on the exact resume in the run, the only NO is the voice check,
and every other check of the run passed. Whatever is missing, blocked, mocked or unclear is a refusal
that names its reason.

What this cannot prove: that a person wrote the decisions file. It records where the file came from and
what it says; it cannot tell the operator's own typing from a program's.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Mapping, Sequence

from apps_rg.runtime.assembly.final_resume_x2 import LOCKED_INVARIANT_IDS, canonical_json_sorted, sha256_utf8
from apps_rg.runtime.assembly.full_resume_llm_coherence import DEFAULT_PASS_THRESHOLD
from apps_rg.runtime.assembly.full_resume_text import flatten_final_resume_to_text
from apps_rg.runtime.authority_reconciliation import derive_lane_authority
from apps_rg.runtime.internal.generated_lane_contract import GENERATED_LANES
from apps_rg.runtime.judges.v3_section_judge import get_apps_rg_v3_profile, verify_verbatim_evidence_span
from apps_rg.runtime.section_judge_policy import REQUIRED_JUDGE_PROVIDER_KEYS
from apps_rg.runtime.spine.section_x3_finalize import FINAL_MATERIALIZED_ACCEPTANCE_CONTRACT

VOICE_CHECK = "consistent_executive_voice"
REVIEW_GATE = "x2_full_resume_llm_coherence_aggregation"
COHERENCE_SECTION = "full_resume_coherence"
DECISIONS_SCHEMA = "apps_rg.voice_signoff_decisions.v1"
ASSEMBLY_REL = Path("modular_r4") / "final_resume_assembly"
RESULT_FOLDER_PREFIX = "voice_signoff_"
_BULLET = "• "
_CLOCK_SKEW = timedelta(minutes=5)
_DECISION_FIELDS = ("original_text", "approved_text", "decided_by", "decided_at", "how")

# The run's own exit signals that must hold whatever the review said (whole_run_exit).
_EMPTY_SIGNALS = (
    "authoritative_lane_contract_failed_lanes",
    "core_x3_non_authorizing_lanes",
    "duplicate_lane_ids",
    "final_materialized_acceptance_failed_lanes",
    "final_resume_output_failed_gate_ids",
    "l2_handoff_failed_lanes",
    "l2_spine_failed_lanes",
    "mirror_authority_violation_lanes",
)
_FIXED_SIGNALS: Mapping[str, Any] = {
    "authoritative_lane_contracts_pass": True,
    "c0_support_status": "PASS",
    "cross_app_leakage": False,
    "direct_l4_write_bypass": False,
    "final_resume_output_status": "PASS",
    "locked_sections_preserved": True,
    "mock_provider_pass": False,
    "required_generated_sections_present": True,
    "section_gates_overall": "PASS",
}


class SignoffRefused(Exception):
    """The run, the decisions file or the approved wording cannot be signed off; the message says why."""


@dataclass(frozen=True)
class JudgeReading:
    """One judge's own verdict, as recorded: its score, the checks it answered NO, and its voice quote."""

    provider_key: str
    model: str
    score: float
    mark: float
    failed_checks: tuple[str, ...]
    voice_quote: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "judge": self.provider_key,
            "model": self.model,
            "score": self.score,
            "pass_mark": self.mark,
            "answered_no": list(self.failed_checks),
            "voice_quote": self.voice_quote,
        }


@dataclass(frozen=True)
class Decision:
    original_text: str
    approved_text: str
    decided_by: str
    decided_at: str
    how: str

    @property
    def edits(self) -> bool:
        return self.original_text != self.approved_text

    def to_dict(self) -> dict[str, Any]:
        return {
            "original_text": self.original_text,
            "original_sha256": sha256_utf8(self.original_text),
            "approved_text": self.approved_text,
            "approved_sha256": sha256_utf8(self.approved_text),
            "wording": "edited" if self.edits else "approved as printed",
            "decided_by": self.decided_by,
            "decided_at": self.decided_at,
            "how": self.how,
        }


@dataclass(frozen=True)
class SignoffCase:
    """A run that may be signed off: the resume, both judges' readings and the lines they quoted."""

    run_dir: Path
    final_resume: dict[str, Any]
    review: dict[str, Any]
    readings: tuple[JudgeReading, ...]
    flagged_lines: tuple[str, ...]

    @property
    def final_resume_hash(self) -> str:
        return str(self.final_resume["final_resume_hash"])


def read_object(path: Path) -> dict[str, Any]:
    """A JSON object, or a refusal naming the file."""
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError as exc:
        raise SignoffRefused(f"{path.name} is missing: {path}") from exc
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise SignoffRefused(f"{path.name} cannot be read ({type(exc).__name__}): {path}") from exc
    if not isinstance(doc, dict):
        raise SignoffRefused(f"{path.name} does not hold a JSON object: {path}")
    return doc


def printed_lines(final_resume: Mapping[str, Any]) -> list[str]:
    """The resume's printed lines, without bullet marks or blank lines."""
    lines = [line.strip() for line in flatten_final_resume_to_text(dict(final_resume)).splitlines()]
    return [line.removeprefix(_BULLET).strip() for line in lines if line]


def recomputed_resume_hash(final_resume: Mapping[str, Any]) -> str:
    """The assembler's resume hash, computed from the content instead of read from the file."""
    rows: list[str] = []
    for section in final_resume.get("sections") or []:
        snapshot, copied = section.get("l2_output_snapshot"), section.get("copied_text_exact")
        if isinstance(snapshot, dict):
            content = canonical_json_sorted(snapshot)
        elif isinstance(copied, str):
            content = copied
        else:
            raise SignoffRefused(f"section {section.get('section_id')!r} holds no text to hash")
        rows.append(f"{section.get('section_id')}:{sha256_utf8(content)}")
    invariants = final_resume.get("locked_copy_invariants") or {}
    for key in LOCKED_INVARIANT_IDS:
        copied = (invariants.get(key) or {}).get("copied_text_exact")
        if not isinstance(copied, str):
            raise SignoffRefused(f"locked text {key!r} is missing from the resume")
        rows.append(f"invariant_{key}:{sha256_utf8(copied)}")
    return sha256_utf8("\n".join(rows))


def check_resume_hash(final_resume: Mapping[str, Any], expected: str, where: str) -> None:
    stored, actual = str(final_resume.get("final_resume_hash") or ""), recomputed_resume_hash(final_resume)
    if not stored or stored != actual:
        raise SignoffRefused(f"the resume text does not match its own hash (stored {stored[:12]}, computed {actual[:12]})")
    if stored != str(expected or ""):
        raise SignoffRefused(f"{where} is about another resume ({str(expected)[:12]}, this one is {stored[:12]})")


# --------------------------------------------------------------------------------- what the judges said
def _raw_answer(providers_dir: Path, key: str, conversation_id: str) -> Mapping[str, Any]:
    """The judge's saved answer for this verdict: matched by slot and conversation, exactly one."""
    found = []
    for path in sorted(providers_dir.glob("*_provider_response_raw_*.json")):
        doc = read_object(path)
        if doc.get("provider_key") == key and str(doc.get("thread_id") or "") == conversation_id:
            found.append(doc)
    if not conversation_id or len(found) != 1:
        raise SignoffRefused(f"{key}: {len(found)} saved answers match this verdict; exactly one is needed")
    answer = found[0].get("structured_output")
    checks = answer.get("checks") if isinstance(answer, Mapping) else None
    if not isinstance(checks, Mapping):
        raise SignoffRefused(f"{key}: the saved answer holds no checks")
    return checks


def _read_judge(row: Mapping[str, Any], providers_dir: Path) -> JudgeReading:
    key = str(row.get("provider_key") or "?")
    status, mode = str(row.get("provider_status") or ""), str(row.get("evaluator_mode") or "")
    if row.get("mocked") or "MOCK" in mode.upper() or "MOCK" in status.upper():
        raise SignoffRefused(f"{key}: a mocked judge is not a verdict")
    if row.get("provider_blocked") or not row.get("provider_available") or status not in ("MODEL_BACKED_PASS", "MODEL_BACKED_FAIL"):
        raise SignoffRefused(f"{key}: the judge was blocked or did not answer ({status or 'no status'})")
    if mode != "MODEL_BACKED" or row.get("dimension_verdicts_inferred") is not False:
        raise SignoffRefused(f"{key}: the verdict was not returned by the model itself")
    score, mark = row.get("normalized_score"), row.get("normalized_threshold")
    if isinstance(score, bool) or not isinstance(score, (int, float)) or mark != DEFAULT_PASS_THRESHOLD:
        raise SignoffRefused(f"{key}: no score against today's pass mark of {DEFAULT_PASS_THRESHOLD}")

    wanted = {spec.id for spec in get_apps_rg_v3_profile(COHERENCE_SECTION).checks}
    verdicts = row.get("dimension_verdicts")
    if not isinstance(verdicts, Mapping) or set(verdicts) != wanted or VOICE_CHECK not in wanted:
        raise SignoffRefused(f"{key}: the verdict does not answer exactly the review's checks {sorted(wanted)}")
    answers = _raw_answer(providers_dir, key, str(row.get("conversation_id") or ""))
    failed: list[str] = []
    for check in sorted(wanted):
        verdict = verdicts[check]
        if not isinstance(verdict, Mapping) or not isinstance(verdict.get("pass"), bool):
            raise SignoffRefused(f"{key}: no verdict on {check}")
        if verdict.get("unsupported_yes"):
            raise SignoffRefused(f"{key}: the YES on {check} came without proof, so it counts as a NO")
        said = str((answers.get(check) or {}).get("verdict") or "").strip().upper()
        if said != ("YES" if verdict["pass"] else "NO"):
            raise SignoffRefused(f"{key}: the review records {check} differently from the judge's saved answer ({said or 'none'})")
        if not verdict["pass"]:
            failed.append(check)
    if row.get("unsupported_claims") and set(failed) <= {VOICE_CHECK}:
        raise SignoffRefused(f"{key}: the judge named claims it could not support")
    if (row.get("pass") is True) != (not failed):
        raise SignoffRefused(f"{key}: the judge's overall answer does not match its checks")
    quote = str((answers.get(VOICE_CHECK) or {}).get("evidence_span") or "").strip() if VOICE_CHECK in failed else ""
    return JudgeReading(key, str(row.get("model_actual") or row.get("model_name") or ""), float(score), float(mark), tuple(failed), quote)


def read_review(assembly_dir: Path) -> tuple[dict[str, Any], tuple[JudgeReading, ...]]:
    """The whole-resume review and both judges' verdicts, or a refusal when either is not a full verdict."""
    review = read_object(assembly_dir / "full_resume_llm_coherence_review.json")
    outputs = read_object(assembly_dir / "x1d_full_resume_judge_outputs.json")
    rows = review.get("judge_verdicts")
    if review.get("skipped") or not isinstance(rows, list) or not rows:
        raise SignoffRefused("the whole-resume review did not run")
    if outputs.get("judges") != rows or outputs.get("final_resume_hash") != review.get("final_resume_hash"):
        raise SignoffRefused("the review and the judges' own output file disagree")
    keys = [str(row.get("provider_key") or "") if isinstance(row, Mapping) else "" for row in rows]
    roster = list(REQUIRED_JUDGE_PROVIDER_KEYS)
    if sorted(keys) != sorted(roster) or sorted(review.get("judge_roster") or []) != sorted(roster):
        raise SignoffRefused(f"both judges {roster} must have answered once each; the review holds {keys}")
    if review.get("pass_threshold") != DEFAULT_PASS_THRESHOLD or review.get("quorum_required") != len(roster):
        raise SignoffRefused("the review was not run against today's pass mark with both judges required")
    readings = tuple(_read_judge(row, assembly_dir / "coherence_judge_providers") for row in rows)
    others = [str(b) for b in review.get("blockers") or [] if not str(b).startswith("judge_fail:")]
    if others:
        raise SignoffRefused("the review was also blocked by: " + "; ".join(others))
    return review, readings


def other_failed_checks(readings: Sequence[JudgeReading]) -> list[str]:
    """Every NO that is not the voice check: facts, repetition and role fit still block."""
    return [f"{r.provider_key}: {check}" for r in readings for check in r.failed_checks if check != VOICE_CHECK]


def place_quote(quote: str, lines: Sequence[str]) -> str:
    """The one printed line that holds the judge's quote word for word, or a refusal."""
    holds = [
        line
        for line in lines
        if quote and verify_verbatim_evidence_span(quote, candidate_text=line, allow_omission_prefix=False)
    ]
    if len(holds) != 1:
        found = "no printed line" if not holds else f"{len(holds)} printed lines"
        raise SignoffRefused(f"a voice quote is on {found}, so it is not clear which line it is about: {quote!r}")
    return holds[0]


def voice_lines(readings: Sequence[JudgeReading], lines: Sequence[str]) -> tuple[str, ...]:
    """Each printed line a judge's voice NO quotes, once, in reading order."""
    placed = {place_quote(r.voice_quote, lines) for r in readings if VOICE_CHECK in r.failed_checks}
    return tuple(line for line in dict.fromkeys(lines) if line in placed)


# --------------------------------------------------------------------------------- may this run be signed off
def _check_sections(run_dir: Path, final_resume: Mapping[str, Any]) -> None:
    printed = {s.get("section_id"): s.get("section_digest") for s in final_resume.get("sections") or []}
    for lane in GENERATED_LANES:
        authority = derive_lane_authority(run_dir, lane)
        if authority.get("authorized") is not True:
            raise SignoffRefused(f"section {lane} did not pass its own checks: {authority.get('failed_checks')}")
        lane_dir = run_dir / "lanes" / lane
        if sha256_utf8((lane_dir / "l2_output.json").read_text(encoding="utf-8")) != printed.get(lane):
            raise SignoffRefused(f"section {lane}'s saved text is not the text in the resume")
        gates = read_object(lane_dir / "x2_gate_outputs.json").get("gates")
        if not isinstance(gates, list) or not gates or not all(isinstance(g, dict) and g.get("pass") is True for g in gates):
            raise SignoffRefused(f"section {lane} has a failed or missing deterministic check")
        code = str(read_object(lane_dir / "x3_disposition.json").get("x3_code") or "")
        if code != "X3_ALLOW":
            raise SignoffRefused(f"section {lane} was not allowed ({code or 'no decision'})")
        contract = read_object(lane_dir / FINAL_MATERIALIZED_ACCEPTANCE_CONTRACT)
        judges = set(contract.get("x1d_model_backed_pass_provider_keys") or [])
        if contract.get("pass") is not True or not set(REQUIRED_JUDGE_PROVIDER_KEYS) <= judges:
            raise SignoffRefused(f"section {lane} does not have a pass from both of its judges")


def _check_run_exit(run_dir: Path) -> None:
    packet = read_object(run_dir / "apps_rg_whole_run_exit_review_packet.json")
    signals = packet.get("signals")
    if not isinstance(signals, Mapping) or packet.get("signal_source_errors"):
        raise SignoffRefused("the run's exit record is incomplete")
    bad = [name for name in _EMPTY_SIGNALS if signals.get(name) != []]
    bad += [name for name, value in _FIXED_SIGNALS.items() if signals.get(name) != value]
    if bad:
        raise SignoffRefused(f"the run also failed on: {', '.join(sorted(bad))}")


def check_assembly(assembly_dir: Path, *, review_gate_failed: bool) -> None:
    """Every whole-resume check except the judges' review passed; the review gate reads as expected."""
    allowed = [REVIEW_GATE] if review_gate_failed else []
    x2 = read_object(assembly_dir / "final_resume_x2_gate_outputs.json")
    gates = x2.get("gates")
    if not isinstance(gates, list) or not gates:
        raise SignoffRefused("the whole-resume checks are missing")
    failed = [str(g.get("gate_id")) for g in gates if not isinstance(g, dict) or g.get("pass") is not True]
    if failed != allowed or x2.get("failed_gate_ids") != allowed:
        raise SignoffRefused(f"whole-resume checks failed: {failed or x2.get('failed_gate_ids')}")
    cross = read_object(assembly_dir / "cross_section_x2_gate_outputs.json")
    if cross.get("all_pass") is not True or cross.get("failed_gate_ids") or not cross.get("gates"):
        raise SignoffRefused(f"cross-section checks failed: {cross.get('failed_gate_ids')}")
    if read_object(assembly_dir / "aggregation_preflight.json").get("all_pass") is not True:
        raise SignoffRefused("the assembly's own preflight did not pass")
    receipt = read_object(assembly_dir / "final_resume_receipt.json")
    if receipt.get("failed_gate_ids") != allowed or receipt.get("whole_resume_graph_evidence_release_pass") is not True:
        raise SignoffRefused("the assembly receipt records another failure or unproven evidence")


def open_case(run_dir: Path) -> SignoffCase:
    """Read a saved run and return its sign-off case, or refuse with the reason."""
    run = Path(run_dir).expanduser().resolve()
    assembly = run / ASSEMBLY_REL
    final_resume = read_object(assembly / "final_resume.json")
    review, readings = read_review(assembly)
    check_resume_hash(final_resume, str(review.get("final_resume_hash") or ""), "the review")
    if others := other_failed_checks(readings):
        raise SignoffRefused("a judge answered NO to more than writing voice: " + "; ".join(others))
    if review.get("full_resume_coherence_pass") is not False or not any(r.failed_checks for r in readings):
        raise SignoffRefused("the whole-resume review did not fail on writing voice; there is nothing to sign off")
    check_assembly(assembly, review_gate_failed=True)
    _check_sections(run, final_resume)
    _check_run_exit(run)
    return SignoffCase(run, final_resume, review, readings, voice_lines(readings, printed_lines(final_resume)))


# --------------------------------------------------------------------------------- the operator's decisions
def _moment(raw: Any, what: str) -> datetime:
    try:
        moment = datetime.fromisoformat(str(raw))
    except ValueError as exc:
        raise SignoffRefused(f"{what} is not a date and time: {raw!r}") from exc
    if moment.tzinfo is None:
        raise SignoffRefused(f"{what} has no time zone: {raw!r}")
    return moment


def read_decisions(
    path: Path, case: SignoffCase, *, also_flagged: Sequence[str] = ()
) -> tuple[tuple[Decision, ...], dict[str, Any]]:
    """The operator's decisions for this case and where the file came from.

    ``also_flagged`` holds lines an earlier attempt's review stopped on; a decision on any other
    unflagged line is refused, so the file cannot be used to change the rest of the resume.
    """
    source = Path(path).expanduser().resolve()
    if case.run_dir == source or case.run_dir in source.parents or result_folder(case.run_dir) in source.parents:
        raise SignoffRefused("the decisions file must come from outside the run and its sign-off results")
    try:
        raw = source.read_bytes()
        stat = source.stat()
    except OSError as exc:
        raise SignoffRefused(f"the decisions file cannot be read: {source}") from exc
    doc = read_object(source)
    if doc.get("schema") != DECISIONS_SCHEMA:
        raise SignoffRefused(f"the decisions file must say schema {DECISIONS_SCHEMA}")
    if doc.get("run_id") != case.run_dir.name or doc.get("final_resume_hash") != case.final_resume_hash:
        raise SignoffRefused("the decisions file is about another run or another text; the approval does not carry over")
    recorded_by, rows = str(doc.get("recorded_by") or "").strip(), doc.get("decisions")
    if not recorded_by or not isinstance(rows, list) or not rows:
        raise SignoffRefused("the decisions file needs recorded_by and at least one decision")

    reviewed = _moment(case.review.get("emitted_at_utc"), "the review's time")
    decisions: list[Decision] = []
    for row in rows:
        values = {name: row.get(name) if isinstance(row, Mapping) else None for name in _DECISION_FIELDS}
        blank = [name for name, value in values.items() if not isinstance(value, str) or not value.strip()]
        if blank:
            raise SignoffRefused(f"a decision is missing {', '.join(blank)}")
        decision = Decision(**values)
        when = _moment(decision.decided_at, "decided_at")
        if when < reviewed or when > datetime.now(timezone.utc) + _CLOCK_SKEW:
            raise SignoffRefused(f"decided_at {decision.decided_at} is before the review or in the future")
        approved = decision.approved_text
        if approved != approved.strip() or approved.splitlines() != [approved] or approved.startswith(_BULLET.strip()):
            raise SignoffRefused("an approved wording must be one line with no bullet mark or outer spaces")
        decisions.append(decision)

    originals = [d.original_text for d in decisions]
    if len(set(originals)) != len(originals):
        raise SignoffRefused("a line has more than one decision")
    if missing := [line for line in case.flagged_lines if line not in originals]:
        raise SignoffRefused(f"no decision on a flagged line: {missing[0]!r}")
    lines = printed_lines(case.final_resume)
    for original in originals:
        if original not in case.flagged_lines and original not in also_flagged:
            raise SignoffRefused(f"a decision is about a line no judge flagged: {original!r}")
        if lines.count(original) != 1:
            raise SignoffRefused(f"a decided line is not printed exactly once: {original!r}")
    return tuple(decisions), {
        "path": str(source),
        "sha256": hashlib.sha256(raw).hexdigest(),
        "bytes": len(raw),
        "modified_utc": datetime.fromtimestamp(stat.st_mtime, tz=timezone.utc).isoformat(),
        "recorded_by": recorded_by,
    }


def result_folder(run_dir: Path) -> Path:
    """Where a run's sign-off results go: beside the run, never inside it."""
    run = Path(run_dir).expanduser().resolve()
    return run.parent / f"{RESULT_FOLDER_PREFIX}{run.name}"
