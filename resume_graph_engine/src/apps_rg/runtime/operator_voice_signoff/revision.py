"""Put the operator's wording into a working copy of the run and re-check it like a drafted line.

The saved run is only read. The edited section and every section that was checked against the old line
are copied; the line is replaced in the files their checks read; the section's own deterministic checks,
the fact and claim binding, the section decision and the whole-resume assembly (preflight, final checks,
cross-section overlap with the real embeddings, graph evidence) then run on the new text. Only after all
of that passes may the whole-resume review run again, once, with both judges.

The writer's and the section judges' own files keep the old wording: they are evidence of what was
written and graded, and each copy's section decision says its judges graded the earlier wording.
"""

from __future__ import annotations

import hashlib
import json
import shutil
import threading
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Iterator, Mapping, Sequence

from apps_rg.config.runtime_env import get_runtime_environ
from apps_rg.runtime.assembly import full_resume_llm_coherence as coherence
from apps_rg.runtime.assembly.final_resume_manifest import FinalResumePaths
from apps_rg.runtime.assembly.full_resume_text import flatten_final_resume_to_text
from apps_rg.runtime.internal.final_resume_assembler import _resolve_full_resume_jd_context, assemble_final_resume
from apps_rg.runtime.internal.generated_lane_contract import GENERATED_LANES
from apps_rg.runtime.internal.generated_lane_rollup import build_modular_lane_rollup
from apps_rg.runtime.judges import x1d_ide_cli
from apps_rg.runtime.judges.bullet_pool_claude_selector import pool_slot_rejections
from apps_rg.runtime.judges.v3_section_judge import V3_JUDGE_SYSTEM_PROMPT
from apps_rg.runtime.model_free_preflight.draft_x2_replay import WORKSPACE_SUFFIX, LaneReplayUnavailable, replay_lane_x2
from apps_rg.runtime.model_free_preflight.saved_run import SavedRun, SavedRunInputError
from apps_rg.runtime.model_free_preflight.transport_guard import guard_attempts, model_free_guard
from apps_rg.runtime.model_free_preflight.x3_replay import recorded_judge_disposition
from apps_rg.runtime.operator_voice_signoff.rules import (
    ASSEMBLY_REL,
    Decision,
    SignoffCase,
    SignoffRefused,
    check_assembly,
    check_resume_hash,
    printed_lines,
    read_object,
)
from apps_rg.runtime.orchestration.patch_run import _whole_resume_graph_rollup_authority
from apps_rg.runtime.reasoning.bullet_fact_entailment import ENTAILMENT_BYPASS_ENV
from apps_rg.runtime.reasoning.bullet_lane_self_consistency import SelfConsistencyPath
from apps_rg.runtime.reasoning.employment_bullet_pool import build_employment_targeting_context
from apps_rg.runtime.resume_resolution import load_candidate_static_profile_json, load_lane_base_resume_json
from apps_rg.runtime.runtime_proof_layout import find_repo_root
from apps_rg.runtime.section_judge_policy import REQUIRED_JUDGE_PROVIDER_KEYS
from apps_rg.runtime.sections.section_final_materialized_binding import augment_x2_payload_with_final_materialized_binding
from apps_rg.runtime.spine.section_x3_finalize import FINAL_MATERIALIZED_ACCEPTANCE_CONTRACT, finalize_section_lane_x3
from infrastructure.sdks_mcps.openai_cli_transport import OpenAICliTransportError

# The files the deterministic checks and the assembly read the section's text from.
_TEXT_FILES = (
    "l2_output.json",
    "parsed_output.json",
    "claim_ledger.json",
    "canonical_claim_ledger_v2.json",
    "text_claim_coverage.json",
    "runtime_payload.json",
    "command_output.txt",
)
_X3_FILE, _X2_FILE = "x3_disposition.json", "x2_gate_outputs.json"
_RUN_INPUTS = ("validated_inputs", "research", "modular_r4/resume_graph_allocation", "modular_r4/locked_copy")
# Settings that could change what is checked or asked are fixed, whatever the shell holds.
_FIXED_ENV: Mapping[str, str | None] = {
    "APPS_RG_ALLOW_PRODUCT_SHORTCUTS": None,
    "APPS_RG_ASSEMBLY_STRUCTURAL_ONLY": None,
    "APPS_RG_FULL_RESUME_COHERENCE_JUDGE_MODE": "blocked_if_unavailable",
    "APPS_RG_JD_TEXT": None,
    "APPS_RG_TEST_HARNESS": None,
    ENTAILMENT_BYPASS_ENV: None,
    x1d_ide_cli.JUDGE_TRANSPORT_ENV: "ide_cli",  # the counted, limited route
}


@dataclass
class Revision:
    """The re-checked working copy, before any judge has read it."""

    run_dir: Path
    paths: FinalResumePaths
    final_resume: dict[str, Any]
    env: dict[str, str | None]
    prompt_sha256: str
    checks: dict[str, Any] = field(default_factory=dict)


@contextmanager
def _environment(values: Mapping[str, str | None]) -> Iterator[None]:
    environ = get_runtime_environ()
    saved = {key: environ.get(key) for key in values}
    try:
        for key, value in values.items():
            environ.pop(key, None) if value is None else environ.__setitem__(key, value)
        yield
    finally:
        for key, value in saved.items():
            environ.pop(key, None) if value is None else environ.__setitem__(key, value)


def _write_json(path: Path, value: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


# --------------------------------------------------------------------------------- where a line comes from
def _edited_section(case: SignoffCase, line: str) -> str:
    """The section whose one claim is exactly this line. Any other line can be approved, not edited."""
    for section in case.final_resume["sections"]:
        lane, snapshot = str(section.get("section_id")), section.get("l2_output_snapshot") or {}
        texts = [str(b.get("bullet_text") or "").strip() for b in snapshot.get("bullets") or []]
        texts.append(str(snapshot.get("narrative_sentence") or "").strip())
        if line not in texts:
            continue
        claims = [str(row.get("claim_text") or "").strip() for row in snapshot.get("claim_ledger") or []]
        if lane.endswith(("_bullets", "_narrative")) and texts.count(line) == 1 and claims.count(line) == 1:
            return lane
    raise SignoffRefused(
        "only a job bullet or a job's opening sentence that is a single claim can be edited here; "
        f"this line can be approved as printed or sent back for a redraft: {line!r}"
    )


def _text_files(lane_dir: Path) -> list[Path]:
    named = [lane_dir / name for name in (*_TEXT_FILES, f"{lane_dir.name}_output.txt")]
    return [path for path in (*named, *sorted(lane_dir.glob("companion_*"))) if path.is_file()]


def _swap(value: Any, wording: Mapping[str, str]) -> Any:
    if isinstance(value, dict):
        return {key: _swap(item, wording) for key, item in value.items()}
    if isinstance(value, list):
        return [_swap(item, wording) for item in value]
    if isinstance(value, str):
        for old, new in wording.items():
            value = value.replace(old, new)
    return value


def _holds(path: Path, line: str) -> bool:
    text = path.read_text(encoding="utf-8")
    return line in text or json.dumps(line, ensure_ascii=False)[1:-1] in text or json.dumps(line)[1:-1] in text


def _reword(lane_dir: Path, wording: Mapping[str, str]) -> dict[str, list[str]]:
    changed: list[str] = []
    for path in _text_files(lane_dir):
        if not any(_holds(path, old) for old in wording):
            continue
        if path.suffix == ".json":
            _write_json(path, _swap(json.loads(path.read_text(encoding="utf-8")), wording))
        else:
            path.write_text(_swap(path.read_text(encoding="utf-8"), wording), encoding="utf-8")
        changed.append(path.name)
    kept = [
        path.name
        for path in sorted(lane_dir.iterdir())
        if path.is_file() and path.suffix in (".json", ".txt") and any(_holds(path, old) for old in wording)
    ]
    return {"files_with_the_new_wording": changed, "evidence_files_keeping_the_old_wording": kept}


# --------------------------------------------------------------------------------- the section's own checks
def _check_bullet_candidate(lane: str, lane_dir: Path) -> None:
    """The source, evidence and number checks a drafted bullet passes before it can be chosen."""
    parsed = {"bullets": read_object(lane_dir / "l2_output.json").get("bullets") or []}
    context = build_employment_targeting_context(read_object(lane_dir / "runtime_payload.json"), section_lane=lane)
    ids = tuple(str(b.get("bullet_id") or "") for b in parsed["bullets"])
    draft = SelfConsistencyPath(0, 0.0, "REAL_LLM", "", parsed, "", None)
    if refused := pool_slot_rejections([draft], required_bullet_ids=ids, targeting_context=context):
        raise SignoffRefused(f"the new wording fails the checks a drafted bullet must pass: {refused}")


def _recheck_section(lane: str, lane_dir: Path, scratch: Path, *, edited: bool) -> dict[str, Any]:
    if edited and lane.endswith("_bullets"):
        _check_bullet_candidate(lane, lane_dir)
    saved = read_object(lane_dir / _X2_FILE)
    with model_free_guard() as guard:
        try:
            replay = replay_lane_x2(lane, lane_dir, scratch)
        except LaneReplayUnavailable as exc:
            raise SignoffRefused(f"section {lane} cannot be re-checked: {exc}") from exc
    if attempts := guard_attempts(guard):
        raise SignoffRefused(f"re-checking section {lane} tried to reach a model: {attempts}")
    failed = [f"{g.get('gate_id')} ({g.get('failure_reason')})" for g in replay.gates if g.get("pass") is not True]
    if failed:
        raise SignoffRefused(f"the new wording fails section {lane}'s checks: {'; '.join(failed)}")
    lost = {str(g.get("gate_id")) for g in saved["gates"]} - {str(g.get("gate_id")) for g in replay.gates}
    if lost or replay.not_replayed:
        raise SignoffRefused(f"section {lane}'s checks could not all be repeated: {sorted(lost | set(replay.not_replayed))}")

    replayed = read_object(scratch / f"{lane}{WORKSPACE_SUFFIX}" / _X2_FILE)
    payload = {**saved, **replayed, "gates": replay.gates}
    _write_json(lane_dir / _X2_FILE, augment_x2_payload_with_final_materialized_binding(payload, artifact_dir=lane_dir, section_id=lane))
    recorded = read_object(lane_dir / _X3_FILE)
    if edited:  # hashes of the wording that was replaced
        recorded = {key: value for key, value in recorded.items() if key not in ("claim_ledger_hash", "final_summary_hash")}
    finalize_section_lane_x3(
        artifact_dir=lane_dir,
        section_id=lane,
        runtime_payload={},
        x3_result={**recorded, **recorded_judge_disposition(recorded)},
        x3_doc_extra={
            "rechecked_for_operator_voice_signoff": True,
            "section_text_edited_by_operator": edited,
            "section_judges_graded_the_earlier_wording": edited,
        },
        skip_exit_receipts=True,
    )
    contract, decision = read_object(lane_dir / FINAL_MATERIALIZED_ACCEPTANCE_CONTRACT), read_object(lane_dir / _X3_FILE)
    if contract.get("pass") is not True or decision.get("x3_code") != "X3_ALLOW" or decision.get("resume_graph_claim_binding_pass") is not True:
        raise SignoffRefused(f"section {lane} is not allowed with the new wording: {contract.get('failure_reasons')}")
    return {"deterministic_checks_passed": len(replay.gates), "fact_and_claim_binding": "pass", "section_decision": "X3_ALLOW"}


# --------------------------------------------------------------------------------- the question the judges get
def _prompt_sha256(final_resume: dict[str, Any], final_path: Path, company: str, role: str, context: str) -> str:
    """The hash of the exact prompt the review would send for this resume."""
    plan, problem = coherence._plan_evidence.bound_allocation_plan(final_resume, final_path)
    if problem:
        raise SignoffRefused(f"the review's evidence is incomplete: {problem}")
    prompt = coherence._build_prompt(
        full_resume_text=flatten_final_resume_to_text(final_resume),
        target_company=company,
        target_role=role,
        jd_context=context,
        evidence_packet=coherence.build_full_resume_evidence_packet(final_resume, plan),
    )
    return hashlib.sha256(f"{V3_JUDGE_SYSTEM_PROMPT}\n\n{prompt}\n".encode("utf-8")).hexdigest()


def _sent_prompts(assembly_dir: Path) -> set[str]:
    requests = sorted((assembly_dir / "coherence_judge_providers").glob("*_provider_request_*.json"))
    return {str(read_object(path).get("prompt_sha256") or "") for path in requests}


def _same_targeting(case: SignoffCase, revised: Path) -> str:
    """Give the working copy the targeting text the first review sent, proved by its saved prompt hash."""
    run, review = SavedRun(case.run_dir), case.review
    company, role = str(review.get("target_company") or ""), str(review.get("target_role") or "")
    sent = _sent_prompts(case.run_dir / ASSEMBLY_REL)
    try:
        inputs = {"jd": run.jd_text, "manual_brief": run.briefing_text}
    except SavedRunInputError as exc:
        raise SignoffRefused(f"the run's targeting text is not saved: {exc}") from exc
    for names in (("manual_brief",), ("jd", "manual_brief"), ("jd",), ()):
        ingress: dict[str, str] = {"target_company": company, "target_role": role}
        for name in names:
            source = revised / "review_inputs" / f"{name}.txt"
            source.parent.mkdir(parents=True, exist_ok=True)
            source.write_text(inputs[name], encoding="utf-8")
            ingress[name] = str(source)
        _write_json(revised / "ingress_raw.json", ingress)
        with _environment(_FIXED_ENV):
            context = _resolve_full_resume_jd_context(output_dir=revised / ASSEMBLY_REL)
        final_path = case.run_dir / ASSEMBLY_REL / "final_resume.json"
        if sent == {_prompt_sha256(case.final_resume, final_path, company, role, context)}:
            return context
    raise SignoffRefused(
        "the first review's question cannot be rebuilt from this run with today's code, so a second review "
        "would not differ by the approved wording alone; run the resume's review again first"
    )


# --------------------------------------------------------------------------------- the working copy
def build_revision(case: SignoffCase, decisions: Sequence[Decision], attempt_dir: Path) -> Revision:
    """Put the approved wording in a working copy and pass every deterministic check, or refuse."""
    wording = {d.original_text: d.approved_text for d in decisions if d.edits}
    edited = {_edited_section(case, line) for line in wording}
    if clash := [new for new in wording.values() if any(old in new for old in wording)]:
        raise SignoffRefused(f"an approved wording still holds an original line: {clash[0]!r}")
    revised = attempt_dir / "revised" / case.run_dir.name
    for name in _RUN_INPUTS:
        if (case.run_dir / name).is_dir():
            shutil.copytree(case.run_dir / name, revised / name)
    shutil.copyfile(case.run_dir / "modular_r4/phase1_lane_inventory.json", revised / "modular_r4/phase1_lane_inventory.json")
    context = _same_targeting(case, revised)

    sections: dict[str, Any] = {}
    lane_dirs: dict[str, Path] = {}
    for lane in GENERATED_LANES:
        lane_dirs[lane] = case.run_dir / "lanes" / lane
        if any(_holds(path, old) for path in _text_files(lane_dirs[lane]) for old in wording):
            copy = revised / "lanes" / lane
            shutil.copytree(lane_dirs[lane], copy)
            files = _reword(copy, wording)
            sections[lane] = {**_recheck_section(lane, copy, attempt_dir / "section_recheck", edited=lane in edited), **files}
            lane_dirs[lane] = copy
    if not edited <= set(sections):
        raise SignoffRefused(f"the edited line was not found in the saved section: {sorted(edited - set(sections))}")

    paths = _assembly_paths(attempt_dir, revised, lane_dirs)
    env = {**_FIXED_ENV, "APPS_RG_TARGET_COMPANY": str(case.review["target_company"]), "APPS_RG_TARGET_ROLE": str(case.review["target_role"])}
    with _environment({**env, "APPS_RG_FULL_RESUME_LLM_COHERENCE_REVIEW": "0"}):
        assemble_final_resume(paths)
    check_assembly(paths.output_dir, review_gate_failed=False)
    final_resume = read_object(paths.output_dir / "final_resume.json")
    check_resume_hash(final_resume, final_resume["final_resume_hash"], "the new assembly")
    _only_the_decided_lines_changed(case, wording, final_resume)
    gates = read_object(paths.output_dir / "cross_section_x2_gate_outputs.json")["gates"]
    overlap = next((g for g in gates if g.get("gate_id") == "x2_overlap_engine"), {})
    return Revision(
        run_dir=revised,
        paths=paths,
        final_resume=final_resume,
        env=env,
        prompt_sha256=_prompt_sha256(
            final_resume, paths.output_dir / "final_resume.json", env["APPS_RG_TARGET_COMPANY"] or "", env["APPS_RG_TARGET_ROLE"] or "", context
        ),
        checks={
            "sections_rechecked": sections,
            "whole_resume_checks_passed": len(read_object(paths.output_dir / "final_resume_x2_gate_outputs.json")["gates"]),
            "cross_section_checks": {str(g.get("gate_id")): g.get("verdict") for g in gates},
            "overlap_max_dense_cosine": (overlap.get("observed") or {}).get("max_dense_cosine"),
        },
    )


def _assembly_paths(root: Path, revised: Path, lane_dirs: Mapping[str, Path]) -> FinalResumePaths:
    """Assemble with the attempt folder as root, so every relative reference stays inside it."""
    modular, code_root = revised / "modular_r4", find_repo_root()
    rollup = build_modular_lane_rollup(root, dict(lane_dirs))
    rollup.update(_whole_resume_graph_rollup_authority(repo=root, run_dir=revised))
    _write_json(modular / "generated_lane_rollup" / "generated_lane_rollup.json", rollup)
    _, base_resume, _ = load_lane_base_resume_json(repo_root=code_root)
    _, profile, _ = load_candidate_static_profile_json(repo_root=code_root)
    return FinalResumePaths(
        repo_root=root,
        rollup_json=modular / "generated_lane_rollup" / "generated_lane_rollup.json",
        locked_manifest=modular / "locked_copy" / "locked_copy_manifest.json",
        locked_x2=modular / "locked_copy" / "locked_copy_x2_gate_outputs.json",
        base_resume=base_resume,
        output_dir=revised / ASSEMBLY_REL,
        candidate_static_profile=profile,
    )


def _only_the_decided_lines_changed(case: SignoffCase, wording: Mapping[str, str], final_resume: Mapping[str, Any]) -> None:
    expected = [wording.get(line, line) for line in printed_lines(case.final_resume)]
    if printed_lines(final_resume) != expected:
        raise SignoffRefused("the rebuilt resume differs from the original by more than the approved wording")


# --------------------------------------------------------------------------------- the second review
class JudgeCallLimit(OpenAICliTransportError):
    """The sign-off's judge-call budget is spent; no further call is started."""


@contextmanager
def _limited_judge_calls(limit: int, started: list[str]) -> Iterator[None]:
    real: Callable[..., Any] = x1d_ide_cli.run_openai_cli_structured
    lock = threading.Lock()

    def counted(prompt: str, **kwargs: Any) -> Any:
        with lock:
            if len(started) >= limit:
                raise JudgeCallLimit(f"the sign-off's budget of {limit} judge calls is spent")
            started.append(hashlib.sha256(prompt.encode("utf-8")).hexdigest())
        return real(prompt, **kwargs)

    x1d_ide_cli.run_openai_cli_structured = counted
    try:
        yield
    finally:
        x1d_ide_cli.run_openai_cli_structured = real


def both_judges_answered(assembly_dir: Path) -> bool:
    """Both judges returned an answer, whatever it says: this review counts and is not repeated."""
    answers = sorted((assembly_dir / "coherence_judge_providers").glob("*_provider_response_raw_*.json"))
    answered = {str(doc.get("provider_key")) for doc in map(read_object, answers) if doc.get("structured_output")}
    return set(REQUIRED_JUDGE_PROVIDER_KEYS) <= answered


def review_again(revision: Revision, started: list[str], *, max_calls: int) -> None:
    """Run the normal assembly with its normal review, once; ``started`` collects each call's prompt hash.

    The assembly's own files then read as any run's do: if a judge says NO to voice again, its review
    gate fails there, exactly as today. The operator's decision is recorded only in the sign-off result.
    """
    with _environment({**revision.env, "APPS_RG_FULL_RESUME_LLM_COHERENCE_REVIEW": "1"}), _limited_judge_calls(max_calls, started):
        assemble_final_resume(revision.paths)
    if set(started) - {revision.prompt_sha256}:
        raise SignoffRefused("the judges were not asked exactly the question that was prepared for this text")
    if not started:
        raise SignoffRefused("no judge could be asked; check the OpenAI CLI sign-in, then apply the decisions again")
    final_resume = read_object(revision.paths.output_dir / "final_resume.json")
    check_resume_hash(final_resume, str(revision.final_resume["final_resume_hash"]), "the prepared text")
