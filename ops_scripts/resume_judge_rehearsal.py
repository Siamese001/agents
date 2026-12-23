#!/usr/bin/env python3
"""Rehearse the résumé judges on a saved run's accepted drafts before spending a live run.

For every section of a saved run (a ``full_resume_<id>`` folder) this rebuilds the section's judge packet with
this checkout's own section judge runner and packet builder, from the draft and the inputs the run saved, and
(with ``--live``) hands it to the production judge dispatch: Slot 1 and Slot 2 for each section, then the
full-resume coherence review. Nothing here grades, rewrites or waves anything through; verdicts are the judges'.

Where the inputs come from (all read-only):

* the saved run is read through ``apps_rg.runtime.model_free_preflight.saved_run`` (lane folders, the JD,
  the target role and company);
* each section's draft, claim ledger, allowed facts, targeting context and deterministic gate summary come
  from the judge packet the run saved for its final draft (``lanes/<section>/<section>_judge_packet.json``,
  ``judge_packet.json`` for the executive summary); the section's own runner (``run_headline_judges``,
  ``run_role_episode_judges``, ``run_competencies_judges`` ...) then builds today's packet from them, so
  today's rubric, projection and proof boundary apply;
* the coherence review reads the run's assembled ``final_resume.json`` and is sent through
  ``emit_full_resume_llm_coherence_review``, the assembler's own entry point.

Dry mode (the default) builds every packet and prints token estimates with zero model calls: the build runs
inside the model-free preflight's tripwire (``model_free_guard``), which counts any socket, child process or
model import, and a non-zero count fails the rehearsal. Live mode first passes the judge sign-in gate
(``check_openai_cli_sign_in``; a refused sign-in stops before any call), builds the same packets the same way,
then dispatches with a hard call budget (``--max-calls``) metered at the one function every résumé judge call
goes through (``x1d_ide_cli.run_openai_cli_structured``). Every call's prompt must hash to the prompt the build
produced, and its input tokens are checked against ``OPENAI_CLI_TRIMMED_INPUT_TOKEN_CEILING`` plus the
prompt's own size.

The saved run is stamped (size and mtime of every file) before and after; any change fails the rehearsal.

    python ops_scripts/resume_judge_rehearsal.py --run-dir <full_resume_dir> --out-dir <folder> [--live]
"""

from __future__ import annotations

import argparse
import copy
import difflib
import hashlib
import traceback
import importlib.util
import json
import sys
import threading
import time
from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]
for _path in (REPO_ROOT, REPO_ROOT / "resume_graph_engine" / "src"):
    if str(_path) not in sys.path:
        sys.path.insert(0, str(_path))

from apps_model_telemetry.token_counter import count_tokens  # noqa: E402
from apps_rg.runtime.assembly import full_resume_llm_coherence as coherence  # noqa: E402
from apps_rg.runtime.assembly.coherence_plan_evidence import bound_allocation_plan  # noqa: E402
from apps_rg.runtime.assembly.full_resume_text import flatten_final_resume_to_text  # noqa: E402
from apps_rg.runtime.contracts.prompt_validator_vocab_ssot import role_scope_judge_evidence  # noqa: E402
from apps_rg.runtime.judges import policy_backed_section_judges, x1d_ide_cli  # noqa: E402
from apps_rg.runtime.judges.competencies_x1d import run_competencies_judges  # noqa: E402
from apps_rg.runtime.judges.executive_summary_judge_packet import (  # noqa: E402
    build_executive_summary_judge_packet,
    render_judge_prompt_from_packet as render_exec_summary_prompt,
    write_executive_summary_judge_packet,
)
from apps_rg.runtime.judges.executive_summary_x1d import run_llm_judges  # noqa: E402
from apps_rg.runtime.judges.grade_only_judge_packet import (  # noqa: E402
    render_judge_prompt_from_packet as render_grade_only_prompt,
    split_companion_context,
)
from apps_rg.runtime.judges.headline_x1d import run_headline_judges  # noqa: E402
from apps_rg.runtime.judges.ibm_bullets_x1d import run_ibm_bullets_judges  # noqa: E402
from apps_rg.runtime.judges.ibm_narrative_x1d import run_ibm_narrative_judges  # noqa: E402
from apps_rg.runtime.judges.role_episode_x1d import run_role_episode_judges  # noqa: E402
from apps_rg.runtime.judges.section_judge_profile import resolve_section_proof_judge_model  # noqa: E402
from apps_rg.runtime.judges.unify_bullets_x1d import run_unify_bullets_judges  # noqa: E402
from apps_rg.runtime.judges.unify_narrative_x1d import run_unify_narrative_judges  # noqa: E402
from apps_rg.runtime.judges.v3_section_judge import (  # noqa: E402
    V3_JUDGE_SYSTEM_PROMPT,
    build_section_v3_response_schema,
)
from apps_rg.runtime.c0.allocation.section_role_needs import SECTION_ROLE_NEEDS_KEY, role_needs_for_section  # noqa: E402
from apps_rg.runtime.judges.section_role_needs_block import takes_role_needs  # noqa: E402
from apps_rg.runtime.model_free_preflight.plan_replay import rederive_recorded_bundle  # noqa: E402
from apps_rg.runtime.model_free_preflight.saved_run import (  # noqa: E402
    SavedRun,
    SavedRunInputError,
    read_json,
    validate_run_dir,
)
from apps_rg.runtime.model_free_preflight.transport_guard import (  # noqa: E402
    guard_attempts,
    model_free_guard,
    source_tree_stamp,
    stamp_delta,
)
from apps_rg.runtime.assembly.coherence_prompt_compact import resolve_coherence_judge_effort  # noqa: E402
from apps_rg.runtime.section_judge_policy import get_section_judge_policy  # noqa: E402
from infrastructure.sdks_mcps.drafting_model_ssot import UnapprovedJudgeModelError  # noqa: E402
from infrastructure.sdks_mcps.openai_cli_transport import (  # noqa: E402
    OPENAI_CLI_TRIMMED_INPUT_TOKEN_CEILING,
    OpenAICliSignInRefused,
    OpenAICliTransportError,
    check_openai_cli_sign_in,
    openai_cli_identity,
    openai_cli_ready,
)

EXIT_OK = 0
EXIT_REJECTIONS = 1
EXIT_BAD_INPUT = 2
EXIT_SIGN_IN_REFUSED = 3
EXIT_INTEGRITY = 4

DEFAULT_MAX_CALLS = 30
COHERENCE_SECTION = "full_resume_coherence"
#: The eleven generated sections of a full run, in the order a reader meets them.
SECTION_ORDER: tuple[str, ...] = (
    "headline",
    "executive_summary",
    "competencies",
    "slalom_bullets",
    "slalom_narrative",
    "unify_bullets",
    "unify_narrative",
    "ibm_bullets",
    "ibm_narrative",
    "insurtech_bullets",
    "insurtech_narrative",
)
ROLE_EPISODE_SECTIONS = frozenset({"slalom_bullets", "slalom_narrative", "insurtech_bullets", "insurtech_narrative"})
SLOT_LABELS = {"slot1_judge": "Slot 1", "openai_chatgpt": "Slot 2"}
#: Keys the packet builder adds itself; passing them back in would double them.
BUILDER_GATE_KEYS = frozenset({"x2_overlap_engine", "x2_judge_snapshot_pending"})
FINAL_RESUME_CANDIDATES = (
    Path("modular_r4") / "final_resume_assembly" / "final_resume.json",
    Path("modular_r4") / "outputs" / "final_resume.json",
)


class RehearsalBudgetExhausted(OpenAICliTransportError):
    """The rehearsal's call budget is spent: the call is refused before any CLI starts."""


# --------------------------------------------------------------------------------------------- token sizes
def token_method() -> str:
    if importlib.util.find_spec("tiktoken") is not None:
        return "o200k_base (tiktoken, exact)"
    return "o200k_base estimate (no tiktoken: 3.8 characters per token)"


def tokens(text: str) -> int:
    return count_tokens(text or "", tokenizer_family="o200k_base")


def sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def full_judge_prompt(user_prompt: str) -> str:
    """The exact text ``call_ide_cli_judge`` sends on stdin: system prompt, a blank line, the user prompt."""
    return f"{V3_JUDGE_SYSTEM_PROMPT}\n\n{user_prompt}\n"


# --------------------------------------------------------------------------------------------- jobs
@dataclass
class JudgeJob:
    """One judged unit: a section (both slots) or the coherence review."""

    section_id: str
    runner: str
    sources: list[str]
    full_prompt: str
    schema: dict[str, Any]
    judge_keys: list[str]
    slots: dict[str, dict[str, Any]]
    dispatch: Callable[[], list[dict[str, Any]]] | None = None
    packet_path: str = ""
    draft_text: str = ""
    saved_draft_text: str = ""
    rubric_changed: bool | None = None
    notes: list[str] = field(default_factory=list)
    extra: dict[str, Any] = field(default_factory=dict)

    @property
    def prompt_sha256(self) -> str:
        return sha256_text(self.full_prompt)

    @property
    def prompt_tokens(self) -> int:
        return tokens(self.full_prompt)

    @property
    def schema_tokens(self) -> int:
        return tokens(json.dumps(self.schema, sort_keys=True))

    @property
    def input_ceiling(self) -> int:
        return OPENAI_CLI_TRIMMED_INPUT_TOKEN_CEILING + self.prompt_tokens + self.schema_tokens

    def token_row(self) -> dict[str, Any]:
        return {
            "section": self.section_id,
            "runner": self.runner,
            "prompt_chars": len(self.full_prompt),
            "prompt_tokens_est": self.prompt_tokens,
            "schema_tokens_est": self.schema_tokens,
            "harness_ceiling": OPENAI_CLI_TRIMMED_INPUT_TOKEN_CEILING,
            "input_token_ceiling": self.input_ceiling,
            "prompt_sha256": self.prompt_sha256,
            "slots": self.slots,
            "draft_unchanged": (self.draft_text == self.saved_draft_text) if self.saved_draft_text else None,
            "rubric_changed_since_run": self.rubric_changed,
            "packet_path": self.packet_path,
            "sources": self.sources,
            "notes": self.notes,
        }


def slot_routes(section_id: str, judge_keys: Sequence[str]) -> dict[str, dict[str, Any]]:
    """Model and effort per slot, from the same resolution the panel uses (no CLI is consulted)."""
    routes: dict[str, dict[str, Any]] = {}
    for key in judge_keys:
        res = resolve_section_proof_judge_model(section_id, key)
        effort = res.reasoning_effort
        if section_id == COHERENCE_SECTION:
            effort = resolve_coherence_judge_effort(effort)
        routes[key] = {
            "slot": SLOT_LABELS.get(key, key),
            "model": res.model_actual or res.model_requested,
            "effort": effort,
            "blocked": bool(res.blocked),
            "block_reason": res.block_reason or "",
        }
    return routes


@contextmanager
def captured_section_dispatch() -> Iterator[list[dict[str, Any]]]:
    """Run a section runner up to its judge dispatch and keep the dispatch arguments instead of calling.

    Section runners build their packet and then call ``run_llm_judges``; this swaps that one name inside
    ``policy_backed_section_judges`` for a recorder, so the packet is the runner's own. Live mode later calls
    the real ``run_llm_judges`` with exactly these arguments.
    """
    captured: list[dict[str, Any]] = []

    def _record(**kwargs: Any) -> list[Any]:
        captured.append(kwargs)
        return []

    original = policy_backed_section_judges.run_llm_judges
    policy_backed_section_judges.run_llm_judges = _record
    try:
        yield captured
    finally:
        policy_backed_section_judges.run_llm_judges = original


def _draft_text(candidate: Mapping[str, Any]) -> str:
    """The words the reader sees, from any section's candidate output."""
    for key in ("headline_line", "narrative_sentence"):
        if str(candidate.get(key) or "").strip():
            return str(candidate[key]).strip()
    bullets = candidate.get("bullets")
    if isinstance(bullets, list) and bullets:
        return "\n".join(str((b or {}).get("bullet_text") or "").strip() for b in bullets if isinstance(b, Mapping))
    return str(candidate.get("resume_display_text") or "").strip()


def _saved_packet_path(run: SavedRun, section_id: str) -> Path:
    lane = run.lane_dir(section_id)
    if lane is None:
        raise SavedRunInputError(f"{section_id}: the saved run has no lane folder with X2 outputs")
    name = "judge_packet.json" if section_id == "executive_summary" else f"{section_id}_judge_packet.json"
    path = lane / name
    if not path.is_file():
        raise SavedRunInputError(f"{section_id}: {path.relative_to(run.run_dir)} is missing")
    return path


def _lane_json(run: SavedRun, section_id: str, name: str) -> dict[str, Any]:
    lane = run.lane_dir(section_id)
    path = lane / name if lane else None
    if path is None or not path.is_file():
        return {}
    doc = read_json(path)
    return doc if isinstance(doc, dict) else {}


def _targeting(saved: Mapping[str, Any]) -> dict[str, Any]:
    tc = saved.get("targeting_context") or {}
    needs = saved.get(SECTION_ROLE_NEEDS_KEY)
    return {
        **{k: tc.get(k, "") for k in ("target_title", "target_company", "jd_text", "briefing")},
        **({SECTION_ROLE_NEEDS_KEY: needs} if needs else {}),
    }


def _gate_summary(saved: Mapping[str, Any]) -> dict[str, Any] | None:
    gates = {k: v for k, v in dict(saved.get("deterministic_gate_summary") or {}).items() if k not in BUILDER_GATE_KEYS}
    return gates or None


def _with_role_scope(allowed: Any, evidence: dict[str, Any] | None, notes: list[str]) -> Any:
    if isinstance(allowed, dict) and evidence and "role_scope_evidence" not in allowed:
        notes.append("role_scope_evidence added from the lane's saved plan, as this checkout's lane does")
        return {**allowed, "role_scope_evidence": evidence}
    return allowed


def build_section_job(run: SavedRun, section_id: str, out_dir: Path) -> JudgeJob:
    """Rebuild one section's judge packet with this checkout's section runner (no judge is called)."""
    packet_path = _saved_packet_path(run, section_id)
    saved = read_json(packet_path)
    rel = str(packet_path.relative_to(run.run_dir))
    sources = [rel]
    notes: list[str] = []
    artifact_base = out_dir / "sections" / section_id
    artifact_base.mkdir(parents=True, exist_ok=True)
    judge_keys = list(get_section_judge_policy(section_id).required_judge_providers)
    candidate = dict(saved.get("candidate_output") or {})
    claim_ledger = list(saved.get("claim_ledger") or [])
    allowed = copy.deepcopy(saved.get("allowed_fact_packet"))
    if takes_role_needs(section_id) and not saved.get(SECTION_ROLE_NEEDS_KEY):
        # A run saved before the plan fixed role needs: this checkout's list for the run's own picks,
        # posting and brief facts, as the preflight derives it.
        saved = {**saved, SECTION_ROLE_NEEDS_KEY: role_needs_for_section(rederive_recorded_bundle(run).allocation_plan, section_id)}
        notes.append("fixed role needs derived from the saved run's allocation; the saved packet holds none")
    targeting = _targeting(saved)
    gates = _gate_summary(saved)
    saved_rubric = str(saved.get("section_specific_rubric") or saved.get("section_rubric") or "")

    if section_id == "executive_summary":
        plan = _lane_json(run, section_id, "selected_fact_plan.json")
        sources.append(f"lanes/{section_id}/selected_fact_plan.json")
        fact_rows = allowed if isinstance(allowed, list) else list((allowed or {}).get("facts") or [])
        packet = build_executive_summary_judge_packet(
            candidate_output=candidate,
            claim_ledger=claim_ledger,
            allowed_fact_packet=fact_rows,
            allowed_fact_ids=[str(r.get("fact_id")) for r in fact_rows if isinstance(r, Mapping) and r.get("fact_id")],
            targeting_context={
                **dict(saved.get("targeting_context") or {}),
                SECTION_ROLE_NEEDS_KEY: saved.get(SECTION_ROLE_NEEDS_KEY),
            },
            selected_fact_plan=plan or None,
        )
        out_packet = artifact_base / "judge_packet.json"
        write_executive_summary_judge_packet(out_packet, packet)
        dispatch_kwargs: dict[str, Any] = {
            "resume_display_text": str(candidate.get("resume_display_text") or ""),
            "claim_ledger": claim_ledger,
            "judge_keys": judge_keys,
            "mode": "blocked_if_unavailable",
            "artifact_base": artifact_base,
            "judge_packet": packet,
            "judge_packet_ref": str(out_packet),
            "section_id": section_id,
        }
        runner = "build_executive_summary_judge_packet + run_llm_judges"
        user_prompt = render_exec_summary_prompt(packet)
        rebuilt_rubric = str(packet.get("section_rubric") or "")
    else:
        with captured_section_dispatch() as captured:
            runner = _call_section_runner(
                run, section_id, saved, candidate, claim_ledger, allowed, targeting, gates, judge_keys, artifact_base, notes, sources
            )
        if len(captured) != 1:
            raise RuntimeError(f"{section_id}: the section runner dispatched {len(captured)} times, expected 1")
        dispatch_kwargs = captured[0]
        packet = dispatch_kwargs["judge_packet"]
        judge_keys = list(dispatch_kwargs["judge_keys"])
        user_prompt = render_grade_only_prompt(packet)
        rebuilt_rubric = str(packet.get("section_specific_rubric") or "")
        out_packet = Path(str(dispatch_kwargs.get("judge_packet_ref") or artifact_base))

    draft_now, draft_saved = _draft_text(packet.get("candidate_output") or {}), _draft_text(candidate)
    if draft_now != draft_saved:
        diff = list(difflib.unified_diff(draft_saved.splitlines(), draft_now.splitlines(), "saved", "rebuilt", lineterm="", n=0))
        notes.append("this checkout's runner shows the judge different draft lines than the saved packet: " + " || ".join(diff[2:14]))
    job = JudgeJob(
        section_id=section_id,
        runner=runner,
        sources=sources,
        full_prompt=full_judge_prompt(user_prompt),
        schema=build_section_v3_response_schema(section_id),
        judge_keys=judge_keys,
        slots=slot_routes(section_id, judge_keys),
        packet_path=str(out_packet),
        draft_text=draft_now,
        saved_draft_text=draft_saved,
        rubric_changed=(saved_rubric.strip() != rebuilt_rubric.strip()) if saved_rubric else None,
        notes=notes,
    )

    def _dispatch() -> list[dict[str, Any]]:
        return [out.to_dict() for out in run_llm_judges(**dispatch_kwargs)]

    job.dispatch = _dispatch
    return job


def _call_section_runner(
    run: SavedRun,
    section_id: str,
    saved: Mapping[str, Any],
    candidate: dict[str, Any],
    claim_ledger: list[dict[str, Any]],
    allowed: Any,
    targeting: dict[str, Any],
    gates: dict[str, Any] | None,
    judge_keys: list[str],
    artifact_base: Path,
    notes: list[str],
    sources: list[str],
) -> str:
    """Call the section's own judge runner the way this checkout's lane does; returns the runner's name."""
    draft, companion = split_companion_context(candidate, dict(saved.get("targeting_context") or {}))
    common: dict[str, Any] = {
        "claim_ledger": claim_ledger,
        "judge_keys": judge_keys,
        "artifact_base": artifact_base,
        "targeting_context": targeting,
    }
    if section_id == "headline":
        run_headline_judges(
            headline_line=str(draft.get("headline_line") or ""),
            companion_context=companion,
            deterministic_gate_summary=gates,
            allowed_fact_packet=allowed,
            **common,
        )
        return "run_headline_judges"
    if section_id == "competencies":
        plan = _lane_json(run, section_id, "selected_fact_plan.json")
        sources.append(f"lanes/{section_id}/selected_fact_plan.json")
        cats = list(draft.get("competency_categories") or draft.get("competencies") or [])
        run_competencies_judges(
            competencies=cats,
            competency_categories=cats,
            resume_display_text=str(draft.get("resume_display_text") or ""),
            claim_ledger=claim_ledger,
            judge_keys=judge_keys,
            artifact_base=artifact_base,
            allowed_fact_packet=allowed,
            targeting_context={**targeting, "target_role_profile": str(plan.get("target_role_profile") or ""), "targeting_only": True},
            deterministic_gate_summary=gates,
        )
        return "run_competencies_judges"
    if section_id in ("ibm_bullets", "unify_bullets"):
        runner = run_ibm_bullets_judges if section_id == "ibm_bullets" else run_unify_bullets_judges
        runner(bullets=list(draft.get("bullets") or []), allowed_fact_packet=allowed, **common)
        return runner.__name__
    if section_id in ("ibm_narrative", "unify_narrative"):
        payload = _lane_json(run, section_id, "runtime_payload.json")
        sources.append(f"lanes/{section_id}/runtime_payload.json")
        plan = (payload.get("proof_pool_metadata") or {}).get("selected_graph_evidence_plan")
        allowed = _with_role_scope(allowed, role_scope_judge_evidence(plan) if plan else None, notes)
        runner = run_ibm_narrative_judges if section_id == "ibm_narrative" else run_unify_narrative_judges
        runner(
            narrative_sentence=str(draft.get("narrative_sentence") or ""),
            companion_bullets_context=companion,
            allowed_fact_packet=allowed,
            **common,
        )
        return runner.__name__
    if section_id in ROLE_EPISODE_SECTIONS:
        plan = _lane_json(run, section_id, "selected_fact_plan.json")
        sources.append(f"lanes/{section_id}/selected_fact_plan.json")
        allowed = _with_role_scope(allowed, role_scope_judge_evidence(plan) if plan else None, notes)
        if companion:
            draft = {**draft, "companion_context": companion}
        run_role_episode_judges(
            section_id=section_id,
            candidate_output={k: v for k, v in draft.items() if k != "selected_fact_plan"},
            deterministic_gate_summary=gates,
            allowed_fact_packet=allowed,
            **common,
        )
        return "run_role_episode_judges"
    raise SavedRunInputError(f"{section_id}: no judge runner is known for this section")


def _final_resume_path(run: SavedRun) -> Path:
    for rel in FINAL_RESUME_CANDIDATES:
        path = run.run_dir / rel
        if path.is_file():
            return path
    raise SavedRunInputError("final_resume.json is missing (modular_r4/final_resume_assembly or modular_r4/outputs)")


def coherence_context(run: SavedRun) -> tuple[str, str]:
    """The targeting text the assembler gives the coherence judge, and where it came from.

    The assembler (``_resolve_full_resume_jd_context``) joins the whole job description and the whole
    briefing ``ingress_raw.json`` names. A saved run was moved after it ran, so a path inside the original
    run folder is looked up at the same place inside the saved one.
    """
    ingress_path = run.run_dir / "ingress_raw.json"
    ingress = read_json(ingress_path) if ingress_path.is_file() else {}
    recorded = str((ingress or {}).get("manual_brief") or "").strip()
    briefing, sources = "", ["saved JD"] if run.jd_text.strip() else []
    marker = f"/{run.run_id}/"
    candidates = [Path(recorded)] if recorded else []
    if marker in recorded:
        candidates.insert(0, run.run_dir / recorded.split(marker, 1)[1])
    for path in candidates:
        if path.is_file() and (briefing := path.read_text(encoding="utf-8").strip()):
            shown = path.relative_to(run.run_dir) if path.is_relative_to(run.run_dir) else path
            sources.append(f"ingress_raw.json manual_brief -> {shown}")
            break
    blocks = [f"{label}:\n{text}" for label, text in (("JOB_DESCRIPTION", run.jd_text.strip()), ("BRIEFING", briefing)) if text]
    return "\n\n".join(blocks), " + ".join(sources) or "none found"


def build_coherence_job(run: SavedRun, out_dir: Path) -> JudgeJob:
    path = _final_resume_path(run)
    final_resume = read_json(path)
    context, context_source = coherence_context(run)
    target_company, target_role = run.target_company, run.target_role
    full_text = flatten_final_resume_to_text(final_resume)
    allocation_plan, _ = bound_allocation_plan(final_resume, path)  # the emitter blocks on a missing plan itself
    evidence_packet = coherence.build_full_resume_evidence_packet(final_resume, allocation_plan)
    # The same builder run_full_resume_coherence_judges uses, so the token count is the real prompt's.
    user_prompt = coherence._build_prompt(  # noqa: SLF001 - the coherence runner's own prompt builder
        full_resume_text=full_text,
        target_company=target_company,
        target_role=target_role,
        jd_context=context,
        evidence_packet=evidence_packet,
    )
    blockers = coherence._deterministic_preflight_blockers(final_resume)  # noqa: SLF001 - the emitter's own gate
    roster = list(coherence.DEFAULT_JUDGE_ROSTER)
    output_dir = out_dir / "coherence"
    job = JudgeJob(
        section_id=COHERENCE_SECTION,
        runner="emit_full_resume_llm_coherence_review",
        sources=[str(path.relative_to(run.run_dir)), "ingress_raw.json"],
        full_prompt=full_judge_prompt(user_prompt),
        schema=build_section_v3_response_schema(COHERENCE_SECTION),
        judge_keys=roster,
        slots=slot_routes(COHERENCE_SECTION, roster),
        packet_path=str(output_dir),
        notes=[f"targeting context: {context_source}", *(f"deterministic blocker: {b}" for b in blockers)],
        extra={"deterministic_blockers": blockers, "target_company_set": bool(target_company), "target_role": target_role},
    )

    def _dispatch() -> list[dict[str, Any]]:
        review = coherence.emit_full_resume_llm_coherence_review(
            final_resume=copy.deepcopy(final_resume),
            final_resume_path=path,
            output_dir=output_dir,
            target_company=target_company,
            target_role=target_role,
            jd_context=context,
            mode="blocked_if_unavailable",
        )
        job.extra["review"] = {
            k: review.get(k)
            for k in ("full_resume_coherence_pass", "decisive_reason", "quorum_met", "blockers", "warnings", "artifact_path")
        }
        return list(review.get("judge_verdicts") or [])

    job.dispatch = _dispatch
    return job


def build_jobs(run: SavedRun, out_dir: Path, sections: Sequence[str], with_coherence: bool) -> tuple[list[JudgeJob], dict[str, int]]:
    """Build every job inside the model tripwire; returns the jobs and the tripwire's attempt counts."""
    jobs: list[JudgeJob] = []
    with model_free_guard() as guard:
        for sid in sections:
            jobs.append(build_section_job(run, sid, out_dir))
        if with_coherence:
            jobs.append(build_coherence_job(run, out_dir))
    return jobs, guard_attempts(guard)


# --------------------------------------------------------------------------------------------- live meter
@dataclass
class CallRecord:
    index: int
    section: str
    model: str
    effort: str | None
    prompt_sha256: str
    prompt_matches_build: bool
    started_utc: str
    wall_seconds: float = 0.0
    cli_seconds: float | None = None
    queue_wait_seconds: float | None = None
    usage: dict[str, Any] = field(default_factory=dict)
    thread_id: str = ""
    structured_output: Any = None
    error_type: str = ""
    error: str = ""
    refused_by_budget: bool = False


class CallMeter:
    """Counts and records every OpenAI CLI judge call; refuses calls past the budget before any CLI starts."""

    def __init__(self, max_calls: int, prompt_index: Mapping[str, str]) -> None:
        self.max_calls = int(max_calls)
        self.prompt_index = dict(prompt_index)
        self.records: list[CallRecord] = []
        self.started = 0
        self._lock = threading.Lock()

    @property
    def remaining(self) -> int:
        with self._lock:
            return self.max_calls - self.started

    def wrap(self, real: Callable[..., Any]) -> Callable[..., Any]:
        def metered(prompt: str, *, model: str, json_schema: dict[str, Any], effort: str | None = None, **kwargs: Any) -> Any:
            digest = sha256_text(prompt)
            section = self.prompt_index.get(digest, "unknown")
            with self._lock:
                refused = self.started >= self.max_calls
                if not refused:
                    self.started += 1
                record = CallRecord(
                    index=len(self.records) + 1,
                    section=section,
                    model=model,
                    effort=effort,
                    prompt_sha256=digest,
                    prompt_matches_build=digest in self.prompt_index,
                    started_utc=datetime.now(timezone.utc).isoformat(),
                    refused_by_budget=refused,
                )
                self.records.append(record)
            if refused:
                record.error_type = RehearsalBudgetExhausted.__name__
                record.error = f"call budget of {self.max_calls} spent; no CLI started"
                raise RehearsalBudgetExhausted(record.error)
            t0 = time.monotonic()
            try:
                result = real(prompt, model=model, json_schema=json_schema, effort=effort, **kwargs)
            except (OpenAICliTransportError, UnapprovedJudgeModelError) as exc:
                record.wall_seconds = round(time.monotonic() - t0, 3)
                record.error_type, record.error = type(exc).__name__, str(exc)[:2000]
                raise
            record.wall_seconds = round(time.monotonic() - t0, 3)
            record.cli_seconds = getattr(result, "duration_seconds", None)
            record.queue_wait_seconds = getattr(result, "queue_wait_seconds", None)
            record.usage = dict(getattr(result, "usage", {}) or {})
            record.thread_id = str(getattr(result, "thread_id", "") or "")
            record.structured_output = getattr(result, "structured_output", None)
            return result

        return metered


@contextmanager
def metered_transport(meter: CallMeter) -> Iterator[CallMeter]:
    original = x1d_ide_cli.run_openai_cli_structured
    x1d_ide_cli.run_openai_cli_structured = meter.wrap(original)
    try:
        yield meter
    finally:
        x1d_ide_cli.run_openai_cli_structured = original


# --------------------------------------------------------------------------------------------- verdict rows
def _failed_checks(verdict: Mapping[str, Any], raw: Any) -> list[dict[str, Any]]:
    """Each check the judge answered NO (or a YES it could not support), with the judge's own words."""
    checks = (raw or {}).get("checks") if isinstance(raw, Mapping) else None
    rows: list[dict[str, Any]] = []
    for cid, dv in sorted((verdict.get("dimension_verdicts") or {}).items()):
        if not isinstance(dv, Mapping) or dv.get("pass", True):
            continue
        entry = (checks or {}).get(cid) if isinstance(checks, Mapping) else None
        entry = entry if isinstance(entry, Mapping) else {}
        rows.append(
            {
                "check_id": cid,
                "critical": bool(dv.get("critical")),
                "codes": list(dv.get("codes") or []),
                "verdict": entry.get("verdict"),
                "evidence_span": entry.get("evidence_span"),
                "reason": entry.get("reason"),
            }
        )
    return rows


def verdict_rows(job: JudgeJob, verdicts: Sequence[Mapping[str, Any]], records: Sequence[CallRecord]) -> list[dict[str, Any]]:
    by_thread = {r.thread_id: r for r in records if r.thread_id}
    # Both slots get the same prompt; when their efforts differ, the effort tells a failed call's slot.
    efforts_tell_slots = len({str(s.get("effort")) for s in job.slots.values()}) == len(job.slots)
    rows: list[dict[str, Any]] = []
    for verdict in verdicts:
        key = str(verdict.get("provider_key") or "")
        route = job.slots.get(key, {})
        effort = verdict.get("reasoning_effort") or route.get("effort")
        mine = [r for r in records if r.section == job.section_id and efforts_tell_slots and r.effort == route.get("effort")]
        rec = by_thread.get(str(verdict.get("conversation_id") or "")) or (mine[-1] if mine else None)
        usage = dict(verdict.get("usage") or (rec.usage if rec else {}) or {})
        input_tokens = usage.get("input_tokens")
        blocked = bool(verdict.get("provider_blocked")) or str(verdict.get("provider_status") or "").startswith("BLOCKED")
        rows.append(
            {
                "section": job.section_id,
                "slot": route.get("slot") or SLOT_LABELS.get(key, key),
                "provider_key": key,
                "model": verdict.get("model_name") or route.get("model"),
                "effort": effort,
                "latency_s": rec.wall_seconds if rec else None,
                "cli_seconds": rec.cli_seconds if rec else None,
                "calls": len(mine) if efforts_tell_slots else None,
                "input_tokens": input_tokens,
                "cached_input_tokens": usage.get("cached_input_tokens"),
                "output_tokens": usage.get("output_tokens"),
                "reasoning_tokens": usage.get("reasoning_output_tokens"),
                "input_token_ceiling": job.input_ceiling,
                "within_ceiling": (input_tokens <= job.input_ceiling) if isinstance(input_tokens, int) else None,
                "prompt_matches_build": rec.prompt_matches_build if rec else None,
                "outcome": "BLOCKED" if blocked else ("PASS" if verdict.get("pass") else "FAIL"),
                "score": verdict.get("score"),
                "threshold": verdict.get("threshold"),
                "decisive_failure": bool(verdict.get("decisive_failure")),
                "provider_status": verdict.get("provider_status"),
                "refusal": verdict.get("exact_provider_error") if blocked else None,
                "failed_checks": _failed_checks(verdict, rec.structured_output if rec else None),
                "takeaway": verdict.get("rationale"),
                "thread_id": verdict.get("conversation_id") or (rec.thread_id if rec else None),
            }
        )
    return rows


def not_run_rows(job: JudgeJob, reason: str) -> list[dict[str, Any]]:
    return [
        {
            "section": job.section_id,
            "slot": route["slot"],
            "provider_key": key,
            "model": route["model"],
            "effort": route["effort"],
            "outcome": "NOT_RUN",
            "refusal": reason,
            "failed_checks": [],
            "input_token_ceiling": job.input_ceiling,
        }
        for key, route in job.slots.items()
    ]


# --------------------------------------------------------------------------------------------- reports
def _cell(value: Any) -> str:
    return str("" if value is None else value).replace("|", "/").replace("\n", " ")


def token_table_markdown(jobs: Sequence[JudgeJob]) -> str:
    lines = [
        f"Token sizes: {token_method()}. Per-call ceiling = harness ceiling {OPENAI_CLI_TRIMMED_INPUT_TOKEN_CEILING} "
        "(OPENAI_CLI_TRIMMED_INPUT_TOKEN_CEILING) + prompt + schema.",
        "",
        "| Section | Runner | Prompt tokens | Schema tokens | Per-call ceiling | Slots (model/effort) | Draft unchanged | Rubric changed since run |",
        "|---|---|---:|---:|---:|---|---|---|",
    ]
    for job in jobs:
        row = job.token_row()
        slots = "; ".join(f"{s['slot']} {s['model']}/{s['effort']}" for s in job.slots.values())
        lines.append(
            "| "
            + " | ".join(
                _cell(v)
                for v in (
                    job.section_id,
                    job.runner,
                    row["prompt_tokens_est"],
                    row["schema_tokens_est"],
                    row["input_token_ceiling"],
                    slots,
                    row["draft_unchanged"],
                    row["rubric_changed_since_run"],
                )
            )
            + " |"
        )
    return "\n".join(lines) + "\n"


def verdict_table_markdown(rows: Sequence[Mapping[str, Any]]) -> str:
    lines = [
        "| Section | Slot | Model | Effort | Latency s | In tok | Out tok | Within ceiling | Verdict | Score | Failed checks | Judge reasons |",
        "|---|---|---|---|---:|---:|---:|---|---|---:|---|---|",
    ]
    for row in rows:
        failed = row.get("failed_checks") or []
        ids = ", ".join(str(f["check_id"]) for f in failed)
        reasons = " / ".join(
            f"{f['check_id']}: {str(f.get('reason') or '').strip()[:220]} [span: {str(f.get('evidence_span') or '').strip()[:120]}]"
            for f in failed
        )
        if row.get("refusal"):
            reasons = f"{reasons} refusal: {str(row['refusal'])[:300]}".strip()
        lines.append(
            "| "
            + " | ".join(
                _cell(v)
                for v in (
                    row.get("section"),
                    row.get("slot"),
                    row.get("model"),
                    row.get("effort"),
                    row.get("latency_s"),
                    row.get("input_tokens"),
                    row.get("output_tokens"),
                    row.get("within_ceiling"),
                    row.get("outcome"),
                    row.get("score"),
                    ids,
                    reasons,
                )
            )
            + " |"
        )
    return "\n".join(lines) + "\n"


def _write_json(path: Path, payload: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, indent=2, ensure_ascii=False, default=str) + "\n", encoding="utf-8")


def _slug(text: str) -> str:
    return "".join(ch if ch.isalnum() or ch in "-_" else "_" for ch in text)


# --------------------------------------------------------------------------------------------- main flow
def run_live(jobs: Sequence[JudgeJob], out_dir: Path, max_calls: int, section_workers: int) -> tuple[list[dict[str, Any]], CallMeter]:
    meter = CallMeter(max_calls, {job.prompt_sha256: job.section_id for job in jobs})
    rows_by_section: dict[str, list[dict[str, Any]]] = {}
    verdicts_by_section: dict[str, list[dict[str, Any]]] = {}

    def _one(job: JudgeJob) -> None:
        if job.extra.get("deterministic_blockers"):
            rows_by_section[job.section_id] = not_run_rows(job, "the assembler's deterministic blockers stop the coherence review")
            return
        if meter.remaining < len(job.judge_keys):
            rows_by_section[job.section_id] = not_run_rows(job, f"call budget: {meter.remaining} left, {len(job.judge_keys)} needed")
            return
        assert job.dispatch is not None
        try:
            verdicts = job.dispatch()
        except Exception as exc:  # guardian: allow-broad-exception -- one section's dispatch crash becomes an ERROR row with its traceback so the other budgeted sections still run and report
            rows_by_section[job.section_id] = not_run_rows(job, f"dispatch raised {type(exc).__name__}: {exc}")
            for row in rows_by_section[job.section_id]:
                row["outcome"] = "ERROR"
                row["traceback_tail"] = traceback.format_exc()[-1500:]
            return
        verdicts_by_section[job.section_id] = verdicts
        rows_by_section[job.section_id] = verdict_rows(job, verdicts, list(meter.records))

    sections = [j for j in jobs if j.section_id != COHERENCE_SECTION]
    tail = [j for j in jobs if j.section_id == COHERENCE_SECTION]
    with metered_transport(meter):
        from concurrent.futures import ThreadPoolExecutor

        with ThreadPoolExecutor(max_workers=max(1, section_workers), thread_name_prefix="judge-rehearsal") as pool:
            for future in [pool.submit(_one, job) for job in sections]:
                future.result()
        for job in tail:
            _one(job)

    rows = [row for job in jobs for row in rows_by_section.get(job.section_id, [])]
    raw_dir = out_dir / "raw"
    by_thread = {
        str(v.get("conversation_id")): (sid, v)
        for sid, vs in verdicts_by_section.items()
        for v in vs
        if v.get("conversation_id")
    }
    for rec in meter.records:
        sid, verdict = by_thread.get(rec.thread_id, (rec.section, None))
        slot = SLOT_LABELS.get(str((verdict or {}).get("provider_key") or ""), f"effort-{rec.effort}")
        _write_json(
            raw_dir / f"{rec.index:02d}_{_slug(sid)}_{_slug(slot)}.json",
            {"call": rec.__dict__, "judge_output": verdict},
        )
    return rows, meter


def parse_args(argv: Sequence[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(prog="resume_judge_rehearsal", description=__doc__.split("\n\n")[0])
    parser.add_argument("--run-dir", required=True, help="saved full_resume_<id> run folder (read-only)")
    parser.add_argument("--out-dir", required=True, help="folder for the token table, verdict table and raw verdicts")
    parser.add_argument("--live", action="store_true", help="call the judges (default: dry, zero model calls)")
    parser.add_argument("--max-calls", type=int, default=DEFAULT_MAX_CALLS, help="hard cap on OpenAI CLI calls (live)")
    parser.add_argument("--section", action="append", default=[], choices=SECTION_ORDER, help="only these sections (repeatable)")
    parser.add_argument("--no-coherence", action="store_true", help="skip the full-resume coherence review")
    parser.add_argument("--section-workers", type=int, default=2, help="sections judged at once (live); each runs both slots")
    return parser.parse_args(list(argv) if argv is not None else None)


def main(argv: Sequence[str] | None = None) -> int:
    args = parse_args(argv)
    try:
        run = validate_run_dir(Path(args.run_dir))
    except SavedRunInputError as exc:
        print(f"REHEARSAL: bad run folder: {exc}", file=sys.stderr)
        return EXIT_BAD_INPUT
    out_dir = Path(args.out_dir).expanduser().resolve()
    if out_dir == run.run_dir or out_dir.is_relative_to(run.run_dir):
        print("REHEARSAL: the output folder may not be inside the saved run (saved runs are read-only)", file=sys.stderr)
        return EXIT_BAD_INPUT
    if args.max_calls < 1:
        print("REHEARSAL: --max-calls must be at least 1", file=sys.stderr)
        return EXIT_BAD_INPUT
    # The rehearsal stands in for a production run, whose judges are the keyless OpenAI CLI. Any other
    # transport routes the slots differently, so both the token table and the verdicts would be someone else's.
    transport = x1d_ide_cli.judge_transport()
    if transport != "ide_cli":
        print(
            f"REHEARSAL: refused, the judge transport is {transport!r}; production judges run on the keyless "
            f"OpenAI CLI ({x1d_ide_cli.JUDGE_TRANSPORT_ENV}=ide_cli)",
            file=sys.stderr,
        )
        return EXIT_BAD_INPUT
    out_dir.mkdir(parents=True, exist_ok=True)
    receipt: dict[str, Any] = {
        "schema": "resume_judge_rehearsal.v1",
        "started_utc": datetime.now(timezone.utc).isoformat(),
        "run_dir": str(run.run_dir),
        "run_id": run.run_id,
        "mode": "live" if args.live else "dry",
        "code_root": str(REPO_ROOT),
        "token_method": token_method(),
        "harness_input_token_ceiling": OPENAI_CLI_TRIMMED_INPUT_TOKEN_CEILING,
        "max_calls": args.max_calls,
    }

    if args.live:
        try:
            receipt["sign_in"] = check_openai_cli_sign_in()
        except OpenAICliSignInRefused as exc:
            receipt["sign_in"] = {"refused": True, "code": exc.code, **dict(exc.sign_in)}
            _write_json(out_dir / "rehearsal_receipt.json", receipt)
            print(f"REHEARSAL: refused, the judge sign-in gate said {exc.code}: {exc}", file=sys.stderr)
            return EXIT_SIGN_IN_REFUSED
        ready, why = openai_cli_ready()
        if not ready:
            receipt["cli_ready"] = why
            _write_json(out_dir / "rehearsal_receipt.json", receipt)
            print(f"REHEARSAL: refused, the OpenAI CLI is not ready: {why}", file=sys.stderr)
            return EXIT_SIGN_IN_REFUSED
        receipt["cli_identity"] = openai_cli_identity()

    sections = [s for s in SECTION_ORDER if not args.section or s in args.section]
    before = source_tree_stamp(run.run_dir)
    try:
        jobs, attempts = build_jobs(run, out_dir, sections, with_coherence=not args.no_coherence)
    except SavedRunInputError as exc:
        print(f"REHEARSAL: the saved run lacks an input: {exc}", file=sys.stderr)
        return EXIT_BAD_INPUT
    receipt["build_tripwire_attempts"] = attempts
    receipt["notes"] = list(run.notes)
    token_rows = [job.token_row() for job in jobs]
    _write_json(out_dir / "dry_token_table.json", {"token_method": token_method(), "rows": token_rows})
    (out_dir / "dry_token_table.md").write_text(token_table_markdown(jobs), encoding="utf-8")
    print(token_table_markdown(jobs))

    status = EXIT_OK
    if attempts:
        print(f"REHEARSAL: the build tried to reach a model or the network: {attempts}", file=sys.stderr)
        status = EXIT_INTEGRITY
    elif args.live:
        rows, meter = run_live(jobs, out_dir, args.max_calls, args.section_workers)
        receipt["calls_started"] = meter.started
        receipt["calls_refused_by_budget"] = sum(1 for r in meter.records if r.refused_by_budget)
        receipt["calls_with_unbuilt_prompt"] = sum(1 for r in meter.records if not r.prompt_matches_build)
        receipt["coherence_review"] = next((j.extra.get("review") for j in jobs if j.section_id == COHERENCE_SECTION), None)
        _write_json(out_dir / "verdict_table.json", {"rows": rows, "calls_started": meter.started, "max_calls": args.max_calls})
        (out_dir / "verdict_table.md").write_text(verdict_table_markdown(rows), encoding="utf-8")
        print(verdict_table_markdown(rows))
        print(f"calls started: {meter.started} of {args.max_calls}")
        if receipt["calls_with_unbuilt_prompt"]:
            status = EXIT_INTEGRITY
        elif any(r.get("outcome") != "PASS" for r in rows):
            status = EXIT_REJECTIONS

    delta = stamp_delta(before, source_tree_stamp(run.run_dir))
    receipt["saved_run_changed"] = {k: v for k, v in delta.items() if v}
    if receipt["saved_run_changed"]:
        print(f"REHEARSAL: the saved run changed: {receipt['saved_run_changed']}", file=sys.stderr)
        status = EXIT_INTEGRITY
    receipt["finished_utc"] = datetime.now(timezone.utc).isoformat()
    receipt["exit_code"] = status
    _write_json(out_dir / "rehearsal_receipt.json", receipt)
    return status


if __name__ == "__main__":
    raise SystemExit(main())
