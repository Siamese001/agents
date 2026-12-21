"""Replay each lane's deterministic prompt compile against the inputs a saved live run kept.

The preflight's prompt track asks one question: if today's code compiled the prompt for a past live
run's lane, would it still compile, and would it send the model the same text? This module answers
it for one lane at a time with ``replay_lane_prompt``. It never drafts, judges or embeds anything;
every replay must run inside ``transport_guard.model_free_guard()`` and refuses to start outside it.

What is replayed, per lane, with today's code: the compile call the live lane makes right before it
writes ``compiled_prompt.txt``, with keyword arguments rebuilt only from files the lane saved.

* unify_bullets, ibm_bullets: ``compile_*_bullets_prompt(runtime_payload, run_id=...)``.
* unify_narrative, ibm_narrative: ``compile_narrative_v2_prompt(section_id, runtime_payload,
  companion_text, run_id=...)``; the companion text is the ``text`` of the saved
  ``companion_<employer>_bullets_context.json``.
* headline: ``compile_headline_prompt`` with the saved companion transcript, the fact lines of the
  proof pool's bullet rows (rebuilt from the payload's selected graph evidence plan) and the
  employer lines of the base resume.
* competencies: ``compile_competencies_prompt`` with the saved companion transcript and the fact
  lines of the payload's selected fact plan.
* role-episode lanes (Slalom, InsurTech, EY, early career): ``role_episode.prompt_compiler.
  _compiled_prompt(lane_config, runtime_payload)``.
* executive_summary: ``build_v2_prompt_messages`` with the payload's targeting strings, the saved
  ``selected_fact_plan.json`` and the fact slice ``verify_and_compact_fact_slice`` rebuilds from it.

Every lane saves ``runtime_payload.json`` from the same in-memory payload right after the compile
(the executive summary saves it just before), so the saved payload is the compile input. A compile
that rebuilds a derived key from today's code (the IBM lanes rebuild their role-episode packet)
overwrites it as live, and a note names every key whose rebuilt value differs from the saved one.

The replayed text is serialized exactly as the lane writes ``compiled_prompt.txt``: the message list
as ``json.dumps(messages, indent=2, ensure_ascii=False)`` plus a newline, or for the role-episode
lanes the prompt string plus a newline. Its SHA-256 is compared with the saved file's bytes.

Inputs the lanes do not save, and how the replay treats them (each one is named in ``notes``):

* the process environment. The bullet lanes' shape line states the self-consistency path counts,
  which depend on whether a frozen whole-resume allocation plan is bound
  (``APPS_RG_RESUME_GRAPH_ALLOCATION_PLAN``). When the payload records
  ``frozen_allocation_materialized`` the replay binds that variable to the run's own saved
  allocation plan (read only) for the compile, as the live run did, and unsets it otherwise. Other
  variables (the generation transport, ``APPS_RG_SELF_CONSISTENCY_PATHS`` and its cap) are read from
  this process; a note flags any lane whose replayed path count differs from the payload's;
* the base resume (headline employer lines, executive summary fact slice): today's canonical file,
  checked against the hash the payload recorded;
* the executive summary's ``diagnostic_focus`` argument, which the lane does not save: the replay
  assumes none and says so when the saved prompt shows a focus block.

Archived runs may hold a redacted ``compiled_prompt.txt``: the closeout replaces it with a
``REDACTED_PRODUCT_DIAGNOSTIC`` stub carrying the original SHA-256 and byte length. The replay then
compares hashes only; no excerpt of the first difference is possible.

A saved L1 cognitive plan stamped by a retired planner pin (a model of a retired vendor family,
``RETIRED_PLANNER_VENDOR_FAMILIES``) is refused by today's binding (``L1_COGNITIVE_BINDING_INVALID``
caused by ``L1PlannerPinMismatchError``). That refusal stands; the replay reports the lane's
prompt compile as not replayable, naming the pin, because the saved input is unusable rather than
today's code being wrong. Every other binding defect, and a plan with no pin stamp, stays a failure.

Saved runs are read-only. The only file written is the replayed prompt, into a fresh folder under
``scratch_dir`` (refused when it sits inside the saved run) so a mismatch can be diffed by hand.
"""

from __future__ import annotations

import hashlib
import json
import re
import shutil
from contextlib import contextmanager
from dataclasses import dataclass, field
from itertools import zip_longest
from pathlib import Path
from typing import Any, Callable, Iterator, Mapping

COMPILED_PROMPT_FILE = "compiled_prompt.txt"
RUNTIME_PAYLOAD_FILE = "runtime_payload.json"
WORKSPACE_SUFFIX = "_prompt_replay"
RUN_ALLOCATION_PLAN = ("modular_r4", "resume_graph_allocation", "resume_graph_allocation_plan.json")
HEADLINE_COMPANION_FILE = "companion_generated_sections.txt"
COMPETENCIES_COMPANION_FILE = "companion_generated_sections.txt"
EXEC_SUMMARY_PLAN_FILE = "selected_fact_plan.json"
EXEC_SUMMARY_REWRITE_OPERATION = "v2_bounded_fresh_turn_rewrite"
_EXCERPT_RADIUS = 70
_REDACTION_STUB_RE = re.compile(r"^REDACTED_PRODUCT_DIAGNOSTIC\nsha256=([0-9a-f]{64})\nbyte_length=(\d+)\n?$")


class PromptReplayUnavailable(RuntimeError):
    """A saved input this lane's prompt compile needs is missing or unusable; the message names it."""


#: Vendor families retired from every model role (operator ruling 12/20/2026: no Gemini model runs here).
RETIRED_PLANNER_VENDOR_FAMILIES: frozenset[str] = frozenset({"google"})
L1_BINDING_INVALID_CODE = "L1_COGNITIVE_BINDING_INVALID"
RETIRED_PLANNER_PIN_REASON = "saved plan stamped by a retired planner pin"


def retired_planner_pin(exc: BaseException) -> str:
    """The retired planner pin that made ``exc`` an L1 binding refusal, or "".

    Only this cause qualifies: a ``PromptAssemblyError`` with code ``L1_COGNITIVE_BINDING_INVALID``
    whose cause chain holds an ``L1PlannerPinMismatchError`` stamped with a model of a retired vendor
    family. Any other binding defect, an unstamped plan and a stamp of a live vendor family give "".
    """
    from apps_rg.prompt_assembly.contracts import PromptAssemblyError
    from apps_rg.runtime.bindings.l1_cognitive_planner_v3 import L1PlannerPinMismatchError
    from infrastructure.sdks_mcps.drafting_model_ssot import model_family

    if not isinstance(exc, PromptAssemblyError) or getattr(exc, "code", "") != L1_BINDING_INVALID_CODE:
        return ""
    seen: set[int] = set()
    link: BaseException | None = exc.__cause__
    while link is not None and id(link) not in seen:
        seen.add(id(link))
        if isinstance(link, L1PlannerPinMismatchError):
            stamped = link.stamped_model.strip()
            return stamped if stamped and model_family(stamped) in RETIRED_PLANNER_VENDOR_FAMILIES else ""
        link = link.__cause__
    return ""


@dataclass(frozen=True)
class LanePromptReplay:
    """The replayed compiled prompt's hash against the saved one, with notes on substitutions.

    ``compiled_text`` is the prompt today's code compiles (the message list as JSON for the lanes
    that send messages); the writer-contract checks read the limits it states from it.
    ``saved_text`` is the prompt the live writer got ("" when the lane saved none or the archive
    redacted it); the prompt-drift checks compare its contract content with today's checks.
    """

    compiled_sha256: str
    saved_sha256: str
    matches_saved: bool
    first_difference: str
    notes: list[str] = field(default_factory=list)
    compiled_text: str = ""
    saved_text: str = ""


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _saved_run_root(lane_dir: Path) -> Path:
    for parent in (lane_dir, *lane_dir.parents):
        if parent.name.startswith("full_resume_"):
            return parent
    return lane_dir.parent


def _fresh_workspace(section_id: str, lane_dir: Path, scratch_dir: Path) -> Path:
    scratch = Path(scratch_dir).expanduser().resolve()
    run_root = _saved_run_root(lane_dir)
    if scratch == run_root or run_root in scratch.parents:
        raise ValueError(
            f"scratch_dir {scratch} sits inside the saved run {run_root}; saved runs are read-only"
        )
    if scratch == lane_dir or scratch in lane_dir.parents:
        raise ValueError(
            f"scratch_dir {scratch} contains the saved lane {lane_dir}; pick a separate scratch folder"
        )
    workspace = scratch / f"{section_id}{WORKSPACE_SUFFIX}"
    if workspace.exists():
        shutil.rmtree(workspace)
    workspace.mkdir(parents=True)
    return workspace


def _require_guard_active() -> None:
    from apps_rg.runtime.model_free_preflight.transport_guard import orthogonal_dense_vectors
    from apps_rg.runtime.quality import overlap_engine

    if overlap_engine._default_dense_embedder is not orthogonal_dense_vectors:
        raise RuntimeError("replay_lane_prompt must run inside transport_guard.model_free_guard()")


class _SavedLane:
    """Read-only access to one saved lane; every payload read is a fresh parse."""

    def __init__(self, section_id: str, lane_dir: Path) -> None:
        self.section_id = section_id
        self.lane_dir = lane_dir
        self.notes: list[str] = []
        self.compile_payload: dict[str, Any] | None = None

    def path(self, name: str) -> Path:
        return self.lane_dir / name

    def json(self, name: str) -> Any:
        path = self.path(name)
        if not path.is_file():
            raise PromptReplayUnavailable(f"{self.section_id}: saved input {name} is missing")
        try:
            return json.loads(path.read_bytes().decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise PromptReplayUnavailable(
                f"{self.section_id}: saved input {name} is not valid JSON ({exc})"
            ) from exc

    def mapping(self, name: str) -> dict[str, Any]:
        value = self.json(name)
        if not isinstance(value, dict):
            raise PromptReplayUnavailable(f"{self.section_id}: {name} is not a JSON object")
        return value

    def text(self, name: str) -> str:
        """A saved text exactly as written (no newline translation)."""
        path = self.path(name)
        if not path.is_file():
            raise PromptReplayUnavailable(f"{self.section_id}: saved input {name} is missing")
        text = path.read_bytes().decode("utf-8")
        if _REDACTION_STUB_RE.match(text):
            raise PromptReplayUnavailable(
                f"{self.section_id}: saved input {name} was redacted when the run was archived"
            )
        return text

    def payload(self) -> dict[str, Any]:
        """A fresh parse of the saved payload; the last one handed out is kept to spot compile mutations."""
        self.compile_payload = self.mapping(RUNTIME_PAYLOAD_FILE)
        return self.compile_payload

    def run_id(self, payload: Mapping[str, Any]) -> str:
        run_id = str(payload.get("run_id") or "").strip()
        if not run_id:
            raise PromptReplayUnavailable(f"{self.section_id}: {RUNTIME_PAYLOAD_FILE} has no run_id")
        return run_id

    def companion_transcript(self, name: str) -> str:
        """The companion text the lane saw; the lane writes ``(none)`` for an empty context."""
        text = self.text(name)
        return "" if text == "(none)\n" else text

    def base_resume(self, payload: Mapping[str, Any]) -> dict[str, Any]:
        """Today's canonical base resume, checked against the hash the live lane recorded."""
        from apps_rg.runtime.resume_resolution import load_lane_base_resume_json

        base, _path, digest = load_lane_base_resume_json(source_resume_ref=None)
        saved_hash = str(payload.get("base_resume_json_hash") or "").strip()
        if saved_hash and saved_hash != digest:
            self.notes.append(
                f"base resume changed since the run (saved hash {saved_hash[:12]}, today {digest[:12]}); "
                "the resume-derived inputs use today's file"
            )
        elif not saved_hash:
            self.notes.append(
                "payload records no base resume hash; the resume-derived inputs use today's file"
            )
        return base

    def pool_bullet_rows(self, payload: Mapping[str, Any]) -> list[dict[str, Any]]:
        """The proof pool's bullet rows, rebuilt from the selected graph evidence plan as the loader does."""
        from apps_rg.runtime.sections.graph_evidence_contract import plan_fact_to_employment_bullet_row

        plan = payload.get("selected_graph_evidence_plan")
        facts = plan.get("facts") if isinstance(plan, dict) else None
        if not isinstance(facts, list):
            raise PromptReplayUnavailable(
                f"{self.section_id}: {RUNTIME_PAYLOAD_FILE} has no selected_graph_evidence_plan facts"
            )
        return [plan_fact_to_employment_bullet_row(f) for f in facts if isinstance(f, dict)]


def _messages_file_text(messages: Any) -> str:
    """``compiled_prompt.txt`` as the message-list lanes write it."""
    return json.dumps(list(messages), indent=2, ensure_ascii=False) + "\n"


# --------------------------------------------------------------------------- process environment
@contextmanager
def _run_environment(lane: _SavedLane, payload: Mapping[str, Any]) -> Iterator[None]:
    """Bind the allocation-plan variable the way the live lane had it, for the compile only."""
    from apps_rg.runtime.c0.allocation.contracts_and_validation import ALLOCATION_PLAN_ENV
    from apps_rg.runtime.model_free_preflight.transport_guard import _env_override

    meta = payload.get("proof_pool_metadata")
    frozen = isinstance(meta, dict) and meta.get("frozen_allocation_materialized") is True
    value: str | None = None
    if frozen:
        plan = _saved_run_root(lane.lane_dir).joinpath(*RUN_ALLOCATION_PLAN)
        if not plan.is_file():
            raise PromptReplayUnavailable(
                f"{lane.section_id}: the lane ran from a frozen allocation but the run saved no "
                f"{'/'.join(RUN_ALLOCATION_PLAN)}"
            )
        value = str(plan)
        lane.notes.append(
            f"process env not saved: {ALLOCATION_PLAN_ENV} bound to the run's saved allocation plan "
            "(payload records frozen_allocation_materialized); other variables come from this process"
        )
    else:
        lane.notes.append(
            f"process env not saved: {ALLOCATION_PLAN_ENV} unset (payload records no frozen allocation); "
            "other variables come from this process"
        )
    with _env_override({ALLOCATION_PLAN_ENV: value}):
        _note_path_count_drift(lane, payload, frozen)
        yield


def _note_path_count_drift(lane: _SavedLane, payload: Mapping[str, Any], frozen: bool) -> None:
    """Flag a lane whose self-consistency path count under this env differs from the payload's."""
    from apps_rg.runtime.reasoning.employment_bullet_pool import sc_path_count_for_lane

    saved = payload.get("pool_path_count")
    if not isinstance(saved, int) or isinstance(saved, bool):
        return
    today = sc_path_count_for_lane(lane.section_id, frozen_allocation_materialized=frozen)
    if today != saved:
        lane.notes.append(
            f"self-consistency path count differs from the run (payload {saved}, this process {today}); "
            "prompt lines that state it reflect this process's env"
        )


# --------------------------------------------------------------------------- lane adapters
def _compile_unify_bullets(lane: _SavedLane) -> str:
    from apps_rg.runtime.sections.unify_bullets_pa import compile_unify_bullets_prompt

    payload = lane.payload()
    with _run_environment(lane, payload):
        compiled = compile_unify_bullets_prompt(payload, run_id=lane.run_id(payload))
    return _messages_file_text(compiled.artifact.messages)


def _compile_ibm_bullets(lane: _SavedLane) -> str:
    from apps_rg.runtime.sections.ibm_bullets_pa import compile_ibm_bullets_prompt

    payload = lane.payload()
    with _run_environment(lane, payload):
        compiled = compile_ibm_bullets_prompt(payload, run_id=lane.run_id(payload))
    return _messages_file_text(compiled.artifact.messages)


def _compile_role_narrative(lane: _SavedLane) -> str:
    from apps_rg.runtime.sections.role_narrative_v2.employer_specs import get_employer_narrative_spec
    from apps_rg.runtime.sections.role_narrative_v2.prompt_and_generate import compile_narrative_v2_prompt

    spec = get_employer_narrative_spec(lane.section_id)
    companion = lane.mapping(f"companion_{spec.employer_key}_bullets_context.json")
    companion_text = str(companion.get("text") or "")
    payload = lane.payload()
    with _run_environment(lane, payload):
        compiled = compile_narrative_v2_prompt(
            lane.section_id, payload, companion_text, run_id=lane.run_id(payload)
        )
    return _messages_file_text(compiled.artifact.messages)


def _compile_headline(lane: _SavedLane) -> str:
    from apps_rg.runtime.sections.headline_pa import compile_headline_prompt, format_headline_fact_lines
    from apps_rg.runtime.sections.headline_v2.evidence_firewall import collect_employer_names_lower

    companion_context = lane.companion_transcript(HEADLINE_COMPANION_FILE)
    payload = lane.payload()
    fact_lines = format_headline_fact_lines(lane.pool_bullet_rows(payload))
    base = lane.base_resume(payload)
    employer_blob = "\n".join(f"- {name}" for name in collect_employer_names_lower(base))
    lane.notes.append("forbidden employer lines rebuilt from the base resume (the lane does not save them)")
    with _run_environment(lane, payload):
        compiled = compile_headline_prompt(
            payload,
            companion_context=companion_context,
            fact_lines=fact_lines,
            forbidden_employer_lines=employer_blob,
            run_id=lane.run_id(payload),
        )
    return _messages_file_text(compiled.artifact.messages)


def _compile_competencies(lane: _SavedLane) -> str:
    from apps_rg.runtime.sections.competencies_pa import compile_competencies_prompt

    companion_context = lane.companion_transcript(COMPETENCIES_COMPANION_FILE)
    payload = lane.payload()
    plan = payload.get("selected_fact_plan")
    facts = plan.get("facts") if isinstance(plan, dict) else None
    if isinstance(facts, list) and facts:
        bullet_rows = [dict(row) for row in facts if isinstance(row, dict)]
    else:
        bullet_rows = lane.pool_bullet_rows(payload)
        lane.notes.append(
            "payload selected_fact_plan has no facts; fact lines use the proof pool's bullet rows"
        )
    fact_lines = "\n".join(
        f"- {row['fact_id']}: {row['claim_text']}"
        + (f" | tech: {', '.join(row['technologies'])}" if row.get("technologies") else "")
        for row in bullet_rows
    )
    with _run_environment(lane, payload):
        compiled = compile_competencies_prompt(
            payload,
            companion_context=companion_context,
            fact_lines=fact_lines,
            run_id=lane.run_id(payload),
        )
    return _messages_file_text(compiled.artifact.messages)


def _compile_role_episode(lane: _SavedLane) -> str:
    from apps_rg.runtime.sections.role_episode.lane_config import _ROLE_LANES
    from apps_rg.runtime.sections.role_episode.prompt_compiler import _compiled_prompt

    payload = lane.payload()
    with _run_environment(lane, payload):
        prompt_text = _compiled_prompt(_ROLE_LANES[lane.section_id], payload)
    return prompt_text + "\n"


def _compile_executive_summary(lane: _SavedLane) -> str:
    from apps_rg.runtime.sections.executive_summary_v2.evidence_firewall import verify_and_compact_fact_slice
    from apps_rg.runtime.sections.executive_summary_v2.prompt_and_generate import build_v2_prompt_messages

    payload = lane.payload()
    plan = lane.mapping(EXEC_SUMMARY_PLAN_FILE)
    ordered = payload.get("allowed_graph_evidence_ids")
    if not isinstance(ordered, list):
        raise PromptReplayUnavailable(
            f"{lane.section_id}: {RUNTIME_PAYLOAD_FILE} has no allowed_graph_evidence_ids"
        )
    allowed_ordered = [str(x) for x in ordered]
    base = lane.base_resume(payload)
    compact_facts, _numbers, _corpus = verify_and_compact_fact_slice(plan, set(allowed_ordered), base)
    mandate = plan.get("mandate_route") if isinstance(plan.get("mandate_route"), dict) else {}
    cred_ids = tuple(
        str(c)
        for c in (plan.get("credential_elevation_ids") or mandate.get("credential_elevation_ids") or ())
        if str(c).strip()
    )
    lane.notes.append("diagnostic_focus is a lane argument the run does not save; replay assumes none")
    for repair in _repair_rows(lane):
        if repair.get("operation") == EXEC_SUMMARY_REWRITE_OPERATION:
            lane.notes.append(
                "the run accepted a rewrite turn, so the saved prompt may carry a prior draft and feedback "
                "(model output); the replay compiles the first turn only"
            )
            break
    with _run_environment(lane, payload):
        messages = build_v2_prompt_messages(
            target_company=str(payload.get("target_company") or ""),
            target_title=str(payload.get("target_title") or ""),
            jd_text=str(payload.get("jd_text") or ""),
            briefing_text=str(payload.get("briefing") or ""),
            allowed_fact_ids_ordered=allowed_ordered,
            compact_verified_facts=compact_facts,
            diagnostic_focus="",
            credential_elevation_ids=cred_ids,
            selected_fact_plan=plan,
        )
    return _messages_file_text(messages)


def _repair_rows(lane: _SavedLane) -> list[dict[str, Any]]:
    path = lane.path("section_repair_ledger.json")
    if not path.is_file():
        return []
    ledger = lane.json("section_repair_ledger.json")
    rows = ledger.get("repairs") if isinstance(ledger, dict) else None
    return [row for row in rows or [] if isinstance(row, dict)]


def _role_episode_sections() -> tuple[str, ...]:
    from apps_rg.runtime.sections.role_episode.lane_config import _ROLE_LANES

    return tuple(_ROLE_LANES)


LANE_COMPILERS: dict[str, Callable[[_SavedLane], str]] = {
    "unify_bullets": _compile_unify_bullets,
    "ibm_bullets": _compile_ibm_bullets,
    "unify_narrative": _compile_role_narrative,
    "ibm_narrative": _compile_role_narrative,
    "headline": _compile_headline,
    "competencies": _compile_competencies,
    "executive_summary": _compile_executive_summary,
}


def _compiler_for(section_id: str) -> Callable[[_SavedLane], str]:
    if section_id in LANE_COMPILERS:
        return LANE_COMPILERS[section_id]
    if section_id in _role_episode_sections():
        return _compile_role_episode
    raise PromptReplayUnavailable(f"{section_id}: no prompt compile adapter for this section")


# --------------------------------------------------------------------------- comparison
def _excerpt(line: str, column: int) -> str:
    start = max(0, column - _EXCERPT_RADIUS)
    return line[start : column + _EXCERPT_RADIUS]


def _first_difference(saved: str, replayed: str) -> str:
    """Line and column of the first differing character, with a short excerpt from each side."""
    for number, (left, right) in enumerate(zip_longest(saved.split("\n"), replayed.split("\n")), start=1):
        if left == right:
            continue
        if left is None:
            return f"line {number}: only in replay: {_excerpt(str(right), 0)!r}"
        if right is None:
            return f"line {number}: only in saved: {_excerpt(left, 0)!r}"
        column = next(
            (i for i, (a, b) in enumerate(zip(left, right)) if a != b),
            min(len(left), len(right)),
        )
        return (
            f"line {number} col {column + 1}: saved {_excerpt(left, column)!r} | "
            f"replay {_excerpt(right, column)!r}"
        )
    return ""


def _note_payload_mutation(lane: _SavedLane, before: Mapping[str, Any], payload_after: Any) -> None:
    """Name payload keys the compile rebuilt with today's code to values the saved payload lacks.

    Some compiles write derived keys back (the IBM lanes rebuild their role-episode packet). The
    live lane saved its payload after the compile, so a key that differs after a JSON round trip
    was rebuilt differently today; tuples versus lists alone are not a difference.
    """
    if not isinstance(payload_after, dict):
        return
    try:
        after = json.loads(json.dumps(payload_after, ensure_ascii=False, default=str))
    except (TypeError, ValueError) as exc:
        lane.notes.append(f"the compile left a payload that does not serialize to JSON ({exc})")
        return
    changed = sorted(str(k) for k in set(before) | set(after) if before.get(k) != after.get(k))
    if changed:
        lane.notes.append(
            "the compile rebuilt payload keys with today's code that differ from the saved payload "
            f"(keys: {', '.join(changed[:8])})"
        )


def replay_lane_prompt(section_id: str, lane_dir: Path, scratch_dir: Path) -> LanePromptReplay:
    """Compile ``section_id``'s prompt with today's code from the saved lane and compare it with the
    saved ``compiled_prompt.txt``. Raises ``PromptReplayUnavailable`` when a saved input the compile
    needs is missing, or when today's binding refuses the saved L1 plan because a retired planner pin
    stamped it (``retired_planner_pin``); any other exception the compile code raises propagates
    unchanged."""
    _require_guard_active()
    sid = str(section_id or "").strip().lower()
    lane_path = Path(lane_dir).expanduser().resolve()
    if not lane_path.is_dir():
        raise PromptReplayUnavailable(f"{sid}: lane directory {lane_path} does not exist")
    compiler = _compiler_for(sid)
    lane = _SavedLane(sid, lane_path)
    if not lane.path(RUNTIME_PAYLOAD_FILE).is_file():
        raise PromptReplayUnavailable(
            f"{sid}: saved input {RUNTIME_PAYLOAD_FILE} is missing (the lane never compiled)"
        )
    workspace = _fresh_workspace(sid, lane_path, scratch_dir)

    before = lane.mapping(RUNTIME_PAYLOAD_FILE)
    try:
        replayed = compiler(lane)
    except Exception as exc:  # guardian: allow-broad-exception -- re-raised unchanged unless it is the retired-pin refusal
        pin = retired_planner_pin(exc)
        if not pin:
            raise
        raise PromptReplayUnavailable(f"{sid}: {RETIRED_PLANNER_PIN_REASON}: {pin}") from exc
    _note_payload_mutation(lane, before, lane.compile_payload)
    replayed_bytes = replayed.encode("utf-8")
    (workspace / COMPILED_PROMPT_FILE).write_bytes(replayed_bytes)
    compiled_sha = _sha256(replayed_bytes)

    saved_path = lane.path(COMPILED_PROMPT_FILE)
    if not saved_path.is_file():
        lane.notes.append(f"the lane saved no {COMPILED_PROMPT_FILE}; nothing to compare")
        return LanePromptReplay(compiled_sha, "", False, "", lane.notes, replayed)
    saved_bytes = saved_path.read_bytes()
    saved_text = saved_bytes.decode("utf-8")
    stub = _REDACTION_STUB_RE.match(saved_text)
    if stub is not None:
        saved_sha, saved_length = stub.group(1), int(stub.group(2))
        matches = compiled_sha == saved_sha
        lane.notes.append(
            f"saved {COMPILED_PROMPT_FILE} was redacted when the run was archived; compared by SHA-256 only "
            f"(saved {saved_length} bytes, replay {len(replayed_bytes)} bytes)"
        )
        difference = "" if matches else "saved prompt redacted; hashes differ, no excerpt possible"
        return LanePromptReplay(compiled_sha, saved_sha, matches, difference, lane.notes, replayed)
    saved_sha = _sha256(saved_bytes)
    if sid == "executive_summary" and "<RECOVERY_DIAGNOSTIC_FOCUS>" in saved_text:
        lane.notes.append("the saved prompt shows a diagnostic focus block the replay could not rebuild")
    matches = compiled_sha == saved_sha
    difference = "" if matches else _first_difference(saved_text, replayed)
    return LanePromptReplay(compiled_sha, saved_sha, matches, difference, lane.notes, replayed, saved_text)


__all__ = [
    "LANE_COMPILERS",
    "LanePromptReplay",
    "PromptReplayUnavailable",
    "RETIRED_PLANNER_PIN_REASON",
    "RETIRED_PLANNER_VENDOR_FAMILIES",
    "replay_lane_prompt",
    "retired_planner_pin",
]
