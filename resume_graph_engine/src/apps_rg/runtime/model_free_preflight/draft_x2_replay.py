"""Replay each lane's deterministic X2 gates against the drafts a saved live run kept.

The preflight's drafts track asks one question: if today's X2 code had judged the drafts a past
live run produced, would every lane still reach the same verdicts? This module answers it for one
lane at a time with ``replay_lane_x2``. It never drafts, judges or embeds anything; every replay
must run inside ``transport_guard.model_free_guard()`` and refuses to start outside it.

What is replayed, per lane, with today's code:

* the lane's own X2 runner, called with the keyword arguments the live lane passed, rebuilt only
  from files the lane saved (the parsed draft, its claim ledger, the runtime payload, the judge
  rows the live run recorded, the provider request and response, the companion context);
* the coverage and parsed-output enrichment helpers the lane calls just before X2, when the lane
  calls them on saved values (bullets, both narratives, headline);
* the section writer's augmentation (C0 metrics gates, canonical evidence invariants and the rigor
  convergence rows) for every lane that writes through ``write_section_x2_gate_outputs``;
* ``x2_resume_graph_claim_binding``, which ``finalize_section_lane_x3`` stamps after the lane, run
  on a scratch copy of the lane files it reads. Large JSON inputs (the runtime payload, L2, the
  evidence contract and the compiled prompt artifact) are written trimmed to the keys the binding
  code reads. When L2 carries no display text (competencies) the binding reads the lane's
  ``*_output.txt`` files instead, so the raw draft is written too; ``command_output.txt`` is left
  out because competencies writes that transcript only after its binding ran.

What is not replayed:

* the dense BGE channel of the overlap engine: inside the guard every dense cosine is 0, so the
  lexical channels decide (``transport_guard.DENSE_CHANNEL_NOTE``);
* anything a model produced: the drafts, repair turns and the X1D judge rows are read as recorded
  and fed to X2 unchanged (one rename: a saved Slot 1 row's old provider key, see
  ``LEGACY_SAVED_SLOT1_JUDGE_KEY``), so judge-presence gates check the recorded rows;
* gates whose inputs the run did not save. Each lane reports them in ``not_replayed`` with the
  reason (for example the headline's pre-normalize snapshot after an accepted repair turn).

Archived runs may hold redacted diagnostics: the closeout replaces ``raw_model_output.txt`` and
``command_output.txt`` with a ``REDACTED_PRODUCT_DIAGNOSTIC`` stub carrying the original SHA-256,
and blanks ``raw_model_output`` in ``provider_response.json`` the same way. A redacted text is used
only when a rebuild from saved files (the lane's own serialization of its parsed draft) reproduces
the recorded SHA-256 exactly. Otherwise the lane's X2 runner is run twice, once with that rebuild and
once with the stub; every gate whose verdict, reason or observed value changes between the two
depends on the lost text and is reported as not replayed. A gate that reads the text but happens to
score both probes alike stays replayed, so the probe is a lower bound on what the redaction hid.

Saved runs are read-only. Every ``artifacts_dir`` handed to today's code is a fresh workspace under
``scratch_dir``; files are copied in (never linked), so a write by the code under test can only
land in scratch. The workspace may not sit inside the saved run.
"""

from __future__ import annotations

import hashlib
import json
import re
import shutil
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Mapping

from apps_rg.runtime.contracts.x2_gate_ids import canonical_gate_id, canonical_gate_rows, is_retired_gate_id
from apps_rg.runtime.model_free_preflight.saved_run import X2_OUTPUTS_FILE

BINDING_GATE_ID = "x2_resume_graph_claim_binding"
WORKSPACE_SUFFIX = "_x2_replay_workspace"

ROLE_EPISODE_SECTIONS: tuple[str, ...] = (
    "slalom_bullets",
    "slalom_narrative",
    "insurtech_bullets",
    "insurtech_narrative",
)

# Files today's validators read from ``artifacts_dir`` (found by tracing their file opens), copied
# whole into the scratch workspace before the lane's X2 runner runs. All of them are small.
_VALIDATOR_DIR_INPUTS: dict[str, tuple[str, ...]] = {
    "role_episode": (),
    "unify_bullets": ("section_input_usage_ledger.json",),
    "ibm_bullets": ("section_input_usage_ledger.json",),
    "unify_narrative": ("section_input_usage_ledger.json",),
    "ibm_narrative": ("section_input_usage_ledger.json",),
    "executive_summary": (),
    "headline": ("section_input_usage_ledger.json",),
    "competencies": ("section_input_usage_ledger.json",),
}

# The section writer reads these two from ``artifact_dir`` (C0 metrics and the claim ledger).
_WRITER_DIR_INPUTS: tuple[str, ...] = ("c0_metrics.json", "claim_ledger.json")

# Small files the claim binding reads whole. Large ones are written trimmed (see _bind_claims).
_BINDING_WHOLE_INPUTS: tuple[str, ...] = (
    "claim_ledger.json",
    "canonical_claim_ledger_v2.json",
    "competencies_allocation_claim_reconciliation_receipt.json",
)
_BINDING_SELECTED_PLAN = "selected_fact_plan.json"
_BINDING_DIGEST_ONLY_INPUTS: tuple[str, ...] = (
    "final_evidence_contract.json",
    "compiled_prompt_artifact.json",
)
_BINDING_L2_KEYS: tuple[str, ...] = (
    "claim_ledger",
    "bullets",
    "selected_fact_plan",
    "resume_display_text",
    "headline_line",
    "narrative_sentence",
)
RAW_OUTPUT_FILE = "raw_model_output.txt"
#: Runs saved before 12/20/2026 name the Slot 1 judge by its retired key. Read-only legacy alias: only rows read
#: back from a saved run are renamed to ``slot1_judge``; the live path never emits or accepts this key.
LEGACY_SAVED_SLOT1_JUDGE_KEY = "gemini_pro"  # ssot: exempt(HARDCODED_MODEL_LITERAL)
# command_output.txt is the lane's closeout transcript. Competencies writes it after
# finalize_section_lane_x3 has bound its claims, so the live binding never saw it; it is not copied.
_BINDING_EXCLUDED_TEXT = frozenset({"command_output.txt", RAW_OUTPUT_FILE})
_REDACTION_STUB_RE = re.compile(r"^REDACTED_PRODUCT_DIAGNOSTIC\nsha256=([0-9a-f]{64})\nbyte_length=(\d+)\n?$")


def _with_live_slot1_key(row: dict[str, Any]) -> dict[str, Any]:
    """A saved judge row, with the Slot 1 provider key under its live name (the saved file is not changed)."""
    if row.get("provider_key") != LEGACY_SAVED_SLOT1_JUDGE_KEY:
        return row
    return {**row, "provider_key": "slot1_judge"}


class LaneReplayUnavailable(RuntimeError):
    """A saved input this lane's X2 replay needs is missing; the message names it."""


@dataclass(frozen=True)
class LaneX2Replay:
    """Replayed gates (as the lane's x2_gate_outputs.json would list them), the saved gate ids that
    could not be replayed with the reason, and notes on what the replay substituted."""

    gates: list[dict[str, Any]]
    not_replayed: dict[str, str] = field(default_factory=dict)
    notes: list[str] = field(default_factory=list)
    # Retired ids (``contracts/x2_gate_ids.py``) today's code emitted for this draft: an alias that
    # maps a live gate's id onto another id would merge two live gates (NEW-5).
    emitted_retired_ids: tuple[str, ...] = ()


class _RedactedText(Exception):
    """A diagnostic text was redacted at archive time and no saved rebuild reproduces its SHA-256."""

    def __init__(self, label: str, sha256: str) -> None:
        super().__init__(f"{label} was redacted when the run was archived (sha256 {sha256[:12]})")
        self.label = label
        self.sha256 = sha256


def _sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _read_json_file(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def _write_json_file(path: Path, value: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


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
        raise RuntimeError("replay_lane_x2 must run inside transport_guard.model_free_guard()")


class _SavedLane:
    """Lazy, read-only access to one saved lane plus its scratch workspace."""

    def __init__(self, section_id: str, lane_dir: Path, workspace: Path) -> None:
        self.section_id = section_id
        self.lane_dir = lane_dir
        self.workspace = workspace
        self.notes: list[str] = []
        self.not_replayed: dict[str, str] = {}
        self._json_cache: dict[str, Any] = {}
        self.resolved_raw: str | None = None

    def has(self, name: str) -> bool:
        return (self.lane_dir / name).is_file()

    def json(self, name: str, *, required: bool = True) -> Any:
        if name not in self._json_cache:
            path = self.lane_dir / name
            if not path.is_file():
                if required:
                    raise LaneReplayUnavailable(f"{self.section_id}: saved lane has no {name}")
                return None
            self._json_cache[name] = _read_json_file(path)
        return self._json_cache[name]

    def text(self, name: str, *, required: bool = True) -> str:
        path = self.lane_dir / name
        if not path.is_file():
            if required:
                raise LaneReplayUnavailable(f"{self.section_id}: saved lane has no {name}")
            return ""
        return path.read_text(encoding="utf-8")

    def _verified_rebuild(self, label: str, sha256: str, rebuilds: Mapping[str, Callable[[], str]]) -> str:
        for how, build in rebuilds.items():
            candidate = build()
            if _sha256_text(candidate) == sha256:
                self.notes.append(
                    f"{label} was redacted when the run was archived; rebuilt as {how} (sha256 verified)"
                )
                return candidate
        raise _RedactedText(label, sha256)

    def diagnostic_text(self, name: str, rebuilds: Mapping[str, Callable[[], str]]) -> str:
        """A saved diagnostic text, or its SHA-verified rebuild when the archive redacted it."""
        text = self.text(name)
        match = _REDACTION_STUB_RE.match(text)
        if match is None:
            return text
        return self._verified_rebuild(name, match.group(1), rebuilds)

    def provider_raw_text(self, rebuilds: Mapping[str, Callable[[], str]]) -> str:
        """``provider_response.json`` raw draft, or its SHA-verified rebuild when redacted."""
        raw = self.mapping("provider_response.json").get("raw_model_output")
        if isinstance(raw, dict) and raw.get("redacted") is True:
            return self._verified_rebuild(
                "provider_response.json raw_model_output", str(raw.get("sha256") or ""), rebuilds
            )
        return str(raw or "")

    def mapping(self, name: str) -> dict[str, Any]:
        value = self.json(name)
        if not isinstance(value, dict):
            raise LaneReplayUnavailable(f"{self.section_id}: {name} is not a JSON object")
        return value

    @property
    def runtime_payload(self) -> dict[str, Any]:
        return self.mapping("runtime_payload.json")

    @property
    def l2(self) -> dict[str, Any]:
        return self.mapping("l2_output.json")

    def parsed(self) -> dict[str, Any]:
        doc = self.mapping("parsed_output.json")
        if "parsed" in doc and set(doc) <= {"parsed", "parse_error", "parse_status"}:
            inner = doc.get("parsed")
            if not isinstance(inner, dict):
                raise LaneReplayUnavailable(
                    f"{self.section_id}: parsed_output.json holds no parsed draft (parse_status="
                    f"{doc.get('parse_status')!r})"
                )
            return inner
        return doc

    def allowed_fact_ids(self) -> set[str]:
        ids = self.runtime_payload.get("allowed_fact_ids")
        if not isinstance(ids, list):
            raise LaneReplayUnavailable(
                f"{self.section_id}: runtime_payload.json has no allowed_fact_ids list"
            )
        return {str(x) for x in ids if str(x).strip()}

    def x1d_judges(self) -> list[dict[str, Any]]:
        doc = self.json("x1d_llm_judge_outputs.json")
        judges = doc.get("judges") if isinstance(doc, dict) else doc
        if not isinstance(judges, list):
            raise LaneReplayUnavailable(f"{self.section_id}: x1d_llm_judge_outputs.json has no judges list")
        return [_with_live_slot1_key(row) for row in judges if isinstance(row, dict)]

    def provider_requested(self) -> str:
        request = self.mapping("provider_request.json")
        provider = str(request.get("provider_requested") or "").strip()
        if not provider:
            raise LaneReplayUnavailable(
                f"{self.section_id}: provider_request.json names no provider_requested"
            )
        return provider

    def model_name(self) -> str | None:
        from apps_rg.runtime.sections.executive_summary_lane import resolve_provider_model_name

        response = self.json("provider_response.json", required=False)
        return resolve_provider_model_name(
            self.mapping("provider_request.json"), response if isinstance(response, dict) else None
        )

    def proof_pool(self) -> tuple[dict[str, Any], str, str]:
        """Proof pool metadata plus the ref and digest the lane passed to X2 (``pool`` fields)."""
        metadata = self.runtime_payload.get("proof_pool_metadata")
        if not isinstance(metadata, dict):
            raise LaneReplayUnavailable(f"{self.section_id}: runtime_payload.json has no proof_pool_metadata")
        for name in ("section_input_usage_ledger.json", "x2_source_fact_pool_receipt.json"):
            doc = self.json(name, required=False)
            if isinstance(doc, dict) and str(doc.get("proof_pool_ref") or "").strip():
                return metadata, str(doc.get("proof_pool_ref") or ""), str(doc.get("proof_pool_digest") or "")
        raise LaneReplayUnavailable(
            f"{self.section_id}: neither section_input_usage_ledger.json nor "
            "x2_source_fact_pool_receipt.json records the proof pool ref"
        )

    def srfs_slice_gate_active(self, metadata: Mapping[str, Any]) -> bool:
        from apps_rg.runtime.product_evidence_authority import x2_proof_pool_gate_flags

        return bool(x2_proof_pool_gate_flags(metadata)[1])

    def base_resume(self) -> dict[str, Any]:
        """Today's canonical base resume, checked against the hash the live lane recorded."""
        from apps_rg.runtime.resume_resolution import load_lane_base_resume_json

        saved_ref = str(self.runtime_payload.get("base_resume_json_ref") or "").strip()
        base, _path, digest = load_lane_base_resume_json(source_resume_ref=None)
        saved_hash = str(self.runtime_payload.get("base_resume_json_hash") or "").strip()
        if saved_hash and saved_hash != digest:
            self.notes.append(
                f"base resume changed since the run: saved hash {saved_hash[:12]} "
                f"(ref {saved_ref or 'n/a'}), today {digest[:12]}; header-derived inputs use today's file"
            )
        return base

    def companion_text(self, name: str) -> str:
        """A companion transcript the lane saved; ``(none)`` means the lane saw an empty context."""
        text = self.text(name)
        return "" if text.strip() == "(none)" else text

    def pool_bullet_rows(self) -> list[dict[str, Any]]:
        from apps_rg.runtime.sections.graph_evidence_contract import plan_fact_to_employment_bullet_row

        plan = self.runtime_payload.get("selected_graph_evidence_plan")
        facts = plan.get("facts") if isinstance(plan, dict) else None
        if not isinstance(facts, list):
            raise LaneReplayUnavailable(
                f"{self.section_id}: runtime_payload.json has no selected_graph_evidence_plan facts"
            )
        return [plan_fact_to_employment_bullet_row(f) for f in facts if isinstance(f, dict)]

    def copy_into_workspace(self, names: tuple[str, ...]) -> None:
        for name in names:
            source = self.lane_dir / name
            if source.is_file():
                shutil.copyfile(source, self.workspace / name)

    def repair_ops(self) -> list[dict[str, Any]]:
        ledger = self.json("section_repair_ledger.json", required=False)
        rows = ledger.get("repairs") if isinstance(ledger, dict) else None
        return [row for row in rows or [] if isinstance(row, dict)]


def _as_dicts(rows: list[Any]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for row in rows:
        out.append(dict(row) if isinstance(row, dict) else row.to_dict())
    return out


def _fenced_raw_for_x2(raw: str, parsed_for_x2: Any) -> str:
    """The narrative and headline lanes hand X2 the enriched JSON when the raw draft was fenced."""
    if "```" in raw and isinstance(parsed_for_x2, dict):
        return json.dumps(parsed_for_x2, ensure_ascii=False, separators=(",", ":"))
    return raw


def _parsed_rebuilds(
    lane: _SavedLane, *, extra: Mapping[str, Any] | None = None, extra_label: str = ""
) -> dict[str, Callable[[], str]]:
    """The serializations lanes use when they re-dump a parsed draft as their raw output."""
    def dump(**kwargs: Any) -> Callable[[], str]:
        return lambda: json.dumps({**lane.parsed(), **(extra or {})}, **kwargs)

    suffix = f" {extra_label}" if extra_label else ""
    compact = (",", ":")
    return {
        f"the sorted compact JSON of the parsed draft{suffix}": dump(sort_keys=True, separators=compact),
        f"the compact JSON of the parsed draft{suffix}": dump(separators=compact),
        f"the compact non-ASCII JSON of the parsed draft{suffix}": dump(
            ensure_ascii=False, separators=compact
        ),
    }


def _gate_signature(gate: Mapping[str, Any]) -> str:
    return json.dumps(
        [bool(gate.get("pass")), gate.get("failure_reason"), gate.get("observed_value")],
        sort_keys=True,
        default=str,
    )


def _run_with_raw(
    lane: _SavedLane,
    rebuilds: Mapping[str, Callable[[], str]],
    run: Callable[[str], list[dict[str, Any]]],
) -> list[dict[str, Any]]:
    """Run the lane's X2 with its saved raw draft, probing which gates need it when it was redacted."""
    try:
        raw = lane.diagnostic_text(RAW_OUTPUT_FILE, rebuilds)
    except _RedactedText as redacted:
        first = next(iter(rebuilds.values()), None)
        with_rebuild = run(first() if first is not None else "{}")
        with_stub = run(lane.text(RAW_OUTPUT_FILE))
        stub_by_slot: dict[tuple[str, int], dict[str, Any]] = {}
        seen: dict[str, int] = {}
        for gate in with_stub:
            gid = str(gate.get("gate_id") or "")
            stub_by_slot[(gid, seen.get(gid, 0))] = gate
            seen[gid] = seen.get(gid, 0) + 1
        seen = {}
        for gate in with_rebuild:
            gid = str(gate.get("gate_id") or "")
            other = stub_by_slot.get((gid, seen.get(gid, 0)))
            seen[gid] = seen.get(gid, 0) + 1
            if other is None or _gate_signature(other) != _gate_signature(gate):
                lane.not_replayed[gid] = f"reads the raw draft: {redacted}; no saved file reproduces it"
        # Every gate still goes to the section writer, whose rigor convergence would otherwise add a
        # BLOCK row for a missing rigor-critical gate; replay_lane_x2 drops the not-replayed ids last.
        return with_rebuild
    lane.resolved_raw = raw
    return run(raw)


def _note_coverage_drift(
    lane: _SavedLane, rebuilt: Any, saved_name: str = "text_claim_coverage.json"
) -> None:
    saved = lane.json(saved_name, required=False)
    if saved is not None and json.dumps(saved, sort_keys=True) != json.dumps(rebuilt, sort_keys=True):
        lane.notes.append(
            f"text claim coverage rebuilt with today's code differs from the saved {saved_name}"
        )


# Lane adapters. Each returns the lane runner's gates and whether the lane writes through the
# augmenting section writer (True) or writes its raw gates (False).

AdapterResult = tuple[list[dict[str, Any]], bool]


def _role_episode_adapter(lane: _SavedLane) -> AdapterResult:
    from apps_rg.runtime.sections.role_episode.x2_gates import run_role_episode_x2_gates

    l2 = lane.l2
    gates = run_role_episode_x2_gates(
        section_id=lane.section_id,
        l2=l2,
        allowed=sorted(lane.allowed_fact_ids()),
        runtime_generation_status=str(l2.get("runtime_generation_status") or ""),
    )
    return _as_dicts(list(gates)), False


def _unify_bullets_adapter(lane: _SavedLane) -> AdapterResult:
    from apps_rg.runtime.sections.unify_bullets.normalization import active_unify_bullet_slot_ids
    from apps_rg.runtime.sections.unify_bullets.provider_io import enrich_unify_parsed_for_x2
    from apps_rg.runtime.validators.unify_bullets_x2 import (
        build_unify_bullets_text_claim_coverage,
        run_unify_bullets_x2_gates,
    )

    rp, parsed = lane.runtime_payload, lane.parsed()
    allowed = lane.allowed_fact_ids()
    bullets = list(parsed.get("bullets") or [])
    claim_ledger = list(parsed.get("claim_ledger") or [])
    coverage = build_unify_bullets_text_claim_coverage(
        bullets, claim_ledger, allowed, active_bullet_ids=active_unify_bullet_slot_ids(rp)
    )
    _note_coverage_drift(lane, coverage)
    parsed_for_x2 = enrich_unify_parsed_for_x2(
        parsed,
        coverage=coverage,
        input_payload_hash=str(lane.l2.get("input_payload_hash") or ""),
        allowed_fact_ids=allowed,
    )
    metadata, ref, digest = lane.proof_pool()
    provider = lane.provider_requested()
    model_name, x1d, base = lane.model_name(), lane.x1d_judges(), lane.base_resume()

    def run(raw: str) -> list[dict[str, Any]]:
        return _as_dicts(
            list(
                run_unify_bullets_x2_gates(
                    bullets=bullets,
                    parsed_output=parsed_for_x2,
                    claim_ledger=claim_ledger,
                    allowed_fact_ids=allowed,
                    jd_text=rp["jd_text"],
                    runtime_generation_status=str(lane.l2.get("runtime_generation_status") or ""),
                    artifacts_dir=lane.workspace,
                    provider_requested=provider,
                    provider_attempted=provider,
                    model_name=model_name,
                    raw_output=raw,
                    x1d_judges=x1d,
                    srfs_source_fact_slice_gate_active=lane.srfs_slice_gate_active(metadata),
                    proof_pool_metadata=metadata,
                    proof_pool_ref=ref,
                    proof_pool_digest=digest,
                    base_resume=base,
                    runtime_payload=rp,
                )
            )
        )

    return _run_with_raw(lane, _parsed_rebuilds(lane), run), True


def _ibm_active_bullet_ids(rp: Mapping[str, Any]) -> tuple[str, ...]:
    from apps_rg.runtime.validators.ibm_bullets_x2 import IBM_BULLET_IDS

    plan = rp.get("selected_fact_plan") or {}
    if isinstance(plan, dict) and "facts" in plan:
        ids = [
            str(f.get("fact_id", "")).strip()
            for f in plan.get("facts") or []
            if isinstance(f, dict) and str(f.get("fact_id", "")).strip().startswith("bul_ibm_")
        ]
    elif isinstance(plan, dict):
        ids = [str(k).strip() for k in plan if str(k).strip().startswith("bul_ibm_")]
    else:
        ids = []
    return tuple(ids) if ids else tuple(IBM_BULLET_IDS)


def _ibm_bullets_adapter(lane: _SavedLane) -> AdapterResult:
    from apps_rg.runtime.reasoning.employment_bullet_output_sanitize import (
        strip_employment_bullet_intensity_model,
    )
    from apps_rg.runtime.validators.ibm_bullets_x2 import (
        build_ibm_bullets_text_claim_coverage,
        run_ibm_bullets_x2_gates,
    )

    rp, parsed = lane.runtime_payload, lane.parsed()
    allowed = lane.allowed_fact_ids()
    bullets = list(parsed.get("bullets") or [])
    claim_ledger = list(parsed.get("claim_ledger") or [])
    coverage = build_ibm_bullets_text_claim_coverage(
        bullets, claim_ledger, allowed, active_bullet_ids=_ibm_active_bullet_ids(rp)
    )
    _note_coverage_drift(lane, coverage)
    parsed_for_x2 = strip_employment_bullet_intensity_model({**parsed, "text_claim_coverage": coverage}) or {
        "text_claim_coverage": coverage
    }
    metadata, ref, digest = lane.proof_pool()
    provider = lane.provider_requested()
    model_name, x1d, base = lane.model_name(), lane.x1d_judges(), lane.base_resume()

    def run(raw: str) -> list[dict[str, Any]]:
        return _as_dicts(
            list(
                run_ibm_bullets_x2_gates(
                    bullets=bullets,
                    parsed_output=parsed_for_x2,
                    claim_ledger=claim_ledger,
                    allowed_fact_ids=allowed,
                    jd_text=rp["jd_text"],
                    runtime_generation_status=str(lane.l2.get("runtime_generation_status") or ""),
                    artifacts_dir=lane.workspace,
                    provider_requested=provider,
                    provider_attempted=provider,
                    model_name=model_name,
                    raw_output=raw,
                    x1d_judges=x1d,
                    srfs_source_fact_slice_gate_active=lane.srfs_slice_gate_active(metadata),
                    proof_pool_metadata=metadata,
                    proof_pool_ref=ref,
                    proof_pool_digest=digest,
                    base_resume=base,
                    runtime_payload=rp,
                )
            )
        )

    # The IBM lane dumps its pre-alignment draft as raw output; that draft is not saved, so a
    # redacted raw output has no verified rebuild here and the raw-dependence probe decides.
    return _run_with_raw(lane, _parsed_rebuilds(lane), run), True


def _candidate_name(lane: _SavedLane) -> str:
    name = str(lane.runtime_payload.get("candidate_name") or "").strip()
    if name:
        return name
    base = lane.base_resume()
    return str(base.get("candidate_name") or (base.get("header") or {}).get("name") or "").strip()


def _companion_context(lane: _SavedLane, employer_key: str) -> dict[str, Any]:
    """The companion bullets context the narrative lane saved (text, status and reason)."""
    return lane.mapping(f"companion_{employer_key}_bullets_context.json")


def _unify_narrative_adapter(lane: _SavedLane) -> AdapterResult:
    from apps_rg.runtime.sections.role_narrative_v2.x2_invariants import enrich_unify_narrative_parsed_for_x2
    from apps_rg.runtime.validators.executive_summary_x2 import build_sentence_claim_coverage
    from apps_rg.runtime.validators.unify_narrative_x2 import run_unify_narrative_x2_gates

    rp, parsed = lane.runtime_payload, lane.parsed()
    allowed = lane.allowed_fact_ids()
    narrative = str(parsed.get("narrative_sentence") or "").strip()
    claim_ledger = list(parsed.get("claim_ledger") or [])
    coverage = build_sentence_claim_coverage(narrative, claim_ledger, allowed)
    _note_coverage_drift(lane, coverage)
    parsed_for_x2 = enrich_unify_narrative_parsed_for_x2(
        parsed,
        coverage=coverage,
        input_payload_hash=str(lane.l2.get("input_payload_hash") or ""),
        allowed_fact_ids=allowed,
    )
    companion = _companion_context(lane, "unify")
    companion_text = str(companion.get("text") or "")
    metadata, ref, digest = lane.proof_pool()
    provider = lane.provider_requested()
    model_name, x1d, candidate_name = lane.model_name(), lane.x1d_judges(), _candidate_name(lane)

    def run(raw: str) -> list[dict[str, Any]]:
        return _as_dicts(
            list(
                run_unify_narrative_x2_gates(
                    narrative_sentence=narrative,
                    parsed_output=parsed_for_x2,
                    claim_ledger=claim_ledger,
                    jd_text=rp["jd_text"],
                    briefing_text=str(rp.get("briefing") or ""),
                    runtime_generation_status=str(lane.l2.get("runtime_generation_status") or ""),
                    companion_bullet_texts=companion_text or None,
                    companion_bullets_status=str(companion.get("status") or "UNKNOWN"),
                    companion_bullets_reason=str(companion.get("reason") or ""),
                    candidate_name=candidate_name,
                    provider_requested=provider,
                    provider_attempted=provider,
                    model_name=model_name,
                    raw_output=_fenced_raw_for_x2(raw, parsed_for_x2),
                    x1d_judges=x1d,
                    allowed_fact_ids=allowed,
                    artifacts_dir=lane.workspace,
                    srfs_source_fact_slice_gate_active=lane.srfs_slice_gate_active(metadata),
                    proof_pool_metadata=metadata,
                    proof_pool_ref=ref,
                    proof_pool_digest=digest,
                )
            )
        )

    return _run_with_raw(lane, _parsed_rebuilds(lane), run), True


def _ibm_narrative_adapter(lane: _SavedLane) -> AdapterResult:
    from apps_rg.runtime.validators.executive_summary_x2 import build_sentence_claim_coverage
    from apps_rg.runtime.validators.ibm_narrative_x2 import run_ibm_narrative_x2_gates

    rp, parsed = lane.runtime_payload, lane.parsed()
    allowed = lane.allowed_fact_ids()
    narrative = str(parsed.get("narrative_sentence") or "").strip()
    claim_ledger = list(parsed.get("claim_ledger") or [])
    coverage = build_sentence_claim_coverage(narrative, claim_ledger, allowed)
    _note_coverage_drift(lane, coverage)
    parsed_for_x2 = {**parsed, "text_claim_coverage": coverage}
    companion = _companion_context(lane, "ibm")
    companion_text = str(companion.get("text") or "")
    metadata, ref, digest = lane.proof_pool()
    provider = lane.provider_requested()
    test_only_mock = provider.strip().lower() == "mock"
    if test_only_mock:
        lane.notes.append(
            "mock provider run: the live mock-hatch flags are not saved, replayed as a mock run"
        )
    model_name, x1d, candidate_name = lane.model_name(), lane.x1d_judges(), _candidate_name(lane)

    def run(raw: str) -> list[dict[str, Any]]:
        return _as_dicts(
            list(
                run_ibm_narrative_x2_gates(
                    narrative_sentence=narrative,
                    parsed_output=parsed_for_x2,
                    claim_ledger=claim_ledger,
                    jd_text=rp["jd_text"],
                    runtime_generation_status=str(lane.l2.get("runtime_generation_status") or ""),
                    companion_bullet_texts=companion_text or None,
                    companion_bullets_status=str(companion.get("status") or "UNKNOWN"),
                    companion_bullets_reason=str(companion.get("reason") or ""),
                    companion_aware=not test_only_mock,
                    candidate_name=candidate_name,
                    provider_requested=provider,
                    provider_attempted=provider,
                    model_name=model_name,
                    raw_output=_fenced_raw_for_x2(raw, parsed_for_x2),
                    x1d_judges=x1d,
                    allowed_fact_ids=list(rp.get("allowed_fact_ids") or []),
                    test_only_mock_provider=test_only_mock,
                    artifacts_dir=lane.workspace,
                    text_claim_coverage=coverage,
                    srfs_source_fact_slice_gate_active=lane.srfs_slice_gate_active(metadata),
                    proof_pool_metadata=metadata,
                    proof_pool_ref=ref,
                    proof_pool_digest=digest,
                )
            )
        )

    return _run_with_raw(lane, _parsed_rebuilds(lane), run), True


def _executive_summary_adapter(lane: _SavedLane) -> AdapterResult:
    from apps_rg.runtime.sections.executive_summary_v2.evidence_firewall import verify_and_compact_fact_slice
    from apps_rg.runtime.sections.executive_summary_v2.x2_invariants import run_executive_summary_v2_x2_gates

    rp = lane.runtime_payload
    selected_fact_plan = lane.mapping("selected_fact_plan.json")
    allowed = lane.allowed_fact_ids()
    display_text = str(lane.l2.get("resume_display_text") or "").strip()
    if not display_text:
        display_text = lane.text("resume_display_text.txt").strip()
    claim_ledger = lane.json("claim_ledger.json")
    if not isinstance(claim_ledger, list):
        raise LaneReplayUnavailable("executive_summary: claim_ledger.json is not a list")
    _compact, verified_numbers, verified_corpus_lower = verify_and_compact_fact_slice(
        selected_fact_plan, allowed, lane.base_resume()
    )
    route = selected_fact_plan.get("mandate_route") or {}
    cred_source = (
        selected_fact_plan.get("credential_elevation_ids") or route.get("credential_elevation_ids") or ()
    )
    cred_ids = tuple(str(c) for c in cred_source if str(c).strip())
    gates = run_executive_summary_v2_x2_gates(
        resume_display_text=display_text,
        claim_ledger=claim_ledger,
        parsed_output=lane.parsed(),
        allowed_fact_ids=allowed,
        verified_numbers=verified_numbers,
        verified_corpus_lower=verified_corpus_lower,
        target_company=str(rp.get("target_company") or ""),
        jd_text=str(rp.get("jd_text") or ""),
        target_role=str(rp.get("target_title") or ""),
        briefing_text=str(rp.get("briefing") or ""),
        credential_elevation_ids=cred_ids,
        x1d_judges=lane.x1d_judges(),
        selected_fact_plan=selected_fact_plan,
    )
    return _as_dicts(list(gates)), True


def _headline_adapter(lane: _SavedLane) -> AdapterResult:
    from apps_rg.runtime.claim_ledger.headline_claim_ledger import build_headline_text_claim_coverage
    from apps_rg.runtime.sections.companion_lane_context import build_resume_support_blob
    from apps_rg.runtime.sections.headline_v2.evidence_firewall import (
        collect_employer_names_lower,
        extract_candidate_name_tokens,
    )
    from apps_rg.runtime.sections.headline_v2.prompt_and_generate import parse_model_json
    from apps_rg.runtime.validators.headline_x2 import run_headline_x2_gates

    pre_normalize_gate = "x2_headline_raw_model_schema_valid"
    rp, parsed, l2 = lane.runtime_payload, lane.parsed(), lane.l2
    allowed = lane.allowed_fact_ids()
    headline_line = str(l2.get("headline_line") or parsed.get("headline_line") or "").strip()
    claim_ledger = lane.json("claim_ledger.json")
    if not isinstance(claim_ledger, list):
        raise LaneReplayUnavailable("headline: claim_ledger.json is not a list")
    coverage = build_headline_text_claim_coverage(headline_line, claim_ledger, allowed)
    _note_coverage_drift(lane, coverage)
    parsed_for_x2 = {**parsed, "text_claim_coverage": coverage}
    companion_context = lane.companion_text("companion_generated_sections.txt")
    base = lane.base_resume()
    response = lane.mapping("provider_response.json")
    # The lane snapshots the first parse of the provider's raw draft before normalizing it; only an
    # accepted repair turn replaces that snapshot, and repair turns do not save theirs.
    pre_normalize: dict[str, Any] | None = None
    pre_normalize_lost = ""
    replaced = [op for op in lane.repair_ops() if op.get("replaced_l2") or op.get("kind") == "regen_llm"]
    if replaced:
        ops = ", ".join(sorted({str(op.get("operation") or "?") for op in replaced}))
        pre_normalize_lost = (
            f"accepted repair turn(s) ({ops}) replaced the pre-normalize snapshot, "
            "which the lane does not save"
        )
    else:
        try:
            pre_normalize, _err = parse_model_json(lane.provider_raw_text(_parsed_rebuilds(lane)))
        except _RedactedText as redacted:
            pre_normalize_lost = (
                f"checks the first parse of the provider draft: {redacted}; no saved file reproduces it"
            )
    # After normalizing, the lane dumps the parsed draft as its raw output and only then pops the
    # fact id resolution receipt into its own file, so the rebuild puts the receipt back.
    receipt = lane.json("headline_fact_id_resolution_receipt.json", required=False)
    rebuilds = {
        **(
            _parsed_rebuilds(
                lane,
                extra={"fact_id_resolution_receipt": receipt},
                extra_label="with its fact id resolution receipt",
            )
            if isinstance(receipt, dict)
            else {}
        ),
        **_parsed_rebuilds(lane),
    }
    metadata, ref, digest = lane.proof_pool()
    provider = lane.provider_requested()
    model_name, x1d = lane.model_name(), lane.x1d_judges()
    support_blob = build_resume_support_blob(lane.pool_bullet_rows(), companion_context)
    reasoning = response.get("reasoning_execution_receipt")

    def run(raw: str) -> list[dict[str, Any]]:
        return _as_dicts(
            list(
                run_headline_x2_gates(
                    headline_line=headline_line,
                    parsed_output=parsed_for_x2,
                    claim_ledger=claim_ledger,
                    jd_text=rp["jd_text"],
                    target_company=str(rp.get("target_company") or ""),
                    target_title=str(rp.get("target_title") or ""),
                    resume_support_blob=support_blob,
                    employer_names_lower=collect_employer_names_lower(base),
                    allowed_fact_ids=allowed,
                    runtime_generation_status=str(l2.get("runtime_generation_status") or ""),
                    provider_requested=provider,
                    provider_attempted=provider,
                    model_name=model_name,
                    raw_output=_fenced_raw_for_x2(raw, parsed_for_x2),
                    x1d_judges=x1d,
                    companion_context=companion_context,
                    candidate_name_tokens=extract_candidate_name_tokens(base),
                    raw_model_parsed_before_normalize=pre_normalize,
                    reasoning_execution_receipt=reasoning if isinstance(reasoning, dict) else None,
                    artifacts_dir=lane.workspace,
                    text_claim_coverage=coverage,
                    srfs_source_fact_slice_gate_active=lane.srfs_slice_gate_active(metadata),
                    proof_pool_metadata=metadata,
                    proof_pool_ref=ref,
                    proof_pool_digest=digest,
                )
            )
        )

    gates = _run_with_raw(lane, rebuilds, run)
    if pre_normalize_lost:
        lane.not_replayed[pre_normalize_gate] = pre_normalize_lost
    return gates, True


def _competencies_adapter(lane: _SavedLane) -> AdapterResult:
    from apps_rg.runtime.sections.companion_lane_context import (
        build_c0_proof_support_blob,
        build_resume_support_blob,
    )
    from apps_rg.runtime.validators.competencies_x2 import run_competencies_x2_gates
    from apps_rg.runtime.validators.x2_severity import soften_warn_only

    rp, parsed = lane.runtime_payload, lane.parsed()
    competencies = lane.json("competencies_output.json")
    claim_ledger = lane.json("claim_ledger.json")
    coverage = lane.json("text_claim_coverage.json")
    shapes_ok = (
        isinstance(competencies, list) and isinstance(claim_ledger, list) and isinstance(coverage, dict)
    )
    if not shapes_ok:
        raise LaneReplayUnavailable(
            "competencies: competencies_output.json, claim_ledger.json or text_claim_coverage.json has an "
            "unexpected shape"
        )
    pool_rows = lane.pool_bullet_rows()
    companion_context = lane.companion_text("companion_generated_sections.txt")
    plan = rp.get("selected_fact_plan") or {}
    plan_facts = plan.get("facts") if isinstance(plan, dict) else None
    plan_rows = [dict(r) for r in plan_facts or [] if isinstance(r, dict)]
    bullet_lowers = [str(r.get("claim_text") or "").lower() for r in (plan_rows or pool_rows)]
    metadata, ref, digest = lane.proof_pool()
    provider = lane.provider_requested()
    model_name, x1d, allowed = lane.model_name(), lane.x1d_judges(), lane.allowed_fact_ids()
    support_blob = build_resume_support_blob(pool_rows, companion_context)
    proof_blob = build_c0_proof_support_blob(pool_rows)

    def run(raw: str) -> list[dict[str, Any]]:
        rows = run_competencies_x2_gates(
            competencies=competencies,
            parsed_output=parsed,
            claim_ledger=claim_ledger,
            jd_text=rp["jd_text"],
            briefing_text=str(rp.get("briefing") or ""),
            bullet_texts_lower=bullet_lowers,
            resume_support_blob=support_blob,
            c0_proof_blob=proof_blob,
            allowed_fact_ids=allowed,
            runtime_generation_status=str(lane.l2.get("runtime_generation_status") or ""),
            cli_provider=provider,
            live_preflight_blocked=lane.has("competencies_live_provider_gate.json"),
            provider_requested=provider,
            provider_attempted=provider,
            model_name=model_name,
            raw_output=raw,
            x1d_judges=x1d,
            artifacts_dir=lane.workspace,
            text_claim_coverage=coverage,
            srfs_source_fact_slice_gate_active=lane.srfs_slice_gate_active(metadata),
            proof_pool_metadata=metadata,
            proof_pool_ref=ref,
            proof_pool_digest=digest,
        )
        return _as_dicts(soften_warn_only([g.to_dict() for g in rows]))

    return _run_with_raw(lane, _parsed_rebuilds(lane), run), True


@dataclass(frozen=True)
class LaneAdapter:
    family: str
    run: Callable[[_SavedLane], AdapterResult]


LANE_ADAPTERS: dict[str, LaneAdapter] = {
    **{sid: LaneAdapter("role_episode", _role_episode_adapter) for sid in ROLE_EPISODE_SECTIONS},
    "unify_bullets": LaneAdapter("unify_bullets", _unify_bullets_adapter),
    "ibm_bullets": LaneAdapter("ibm_bullets", _ibm_bullets_adapter),
    "unify_narrative": LaneAdapter("unify_narrative", _unify_narrative_adapter),
    "ibm_narrative": LaneAdapter("ibm_narrative", _ibm_narrative_adapter),
    "executive_summary": LaneAdapter("executive_summary", _executive_summary_adapter),
    "headline": LaneAdapter("headline", _headline_adapter),
    "competencies": LaneAdapter("competencies", _competencies_adapter),
}


def _write_lane_x2(lane: _SavedLane, gates: list[dict[str, Any]], *, augmenting: bool) -> None:
    """Write the lane's X2 file into the workspace the way the live lane did."""
    if not augmenting:
        _write_json_file(lane.workspace / X2_OUTPUTS_FILE, {"gates": gates})
        return
    from apps_rg.runtime.sections.section_x2_gate_outputs import write_section_x2_gate_outputs

    lane.copy_into_workspace(_WRITER_DIR_INPUTS)
    # runtime_payload.json is passed in, not written, so the writer's second pass (which re-reads it
    # from disk) sees nothing new and leaves the first pass's gates as they are.
    write_section_x2_gate_outputs(
        lane.workspace, lane.section_id, gates, runtime_payload=lane.runtime_payload
    )


class _BindingInputLost(Exception):
    """The claim binding's visible-text input was redacted and cannot be rebuilt."""


def _binding_reads_text_files(l2: Mapping[str, Any]) -> bool:
    """True when the binding's visible text is not in L2 and comes from the lane's text files."""
    text_keys = ("resume_display_text", "headline_line", "narrative_sentence")
    if any(str(l2.get(key) or "").strip() for key in text_keys):
        return False
    return not any(
        isinstance(row, Mapping) and str(row.get("bullet_text") or "").strip()
        for row in l2.get("bullets") or []
    )


def _bind_claims(lane: _SavedLane) -> dict[str, Any]:
    """Run the post-lane claim binding on a trimmed scratch copy of what it reads."""
    from apps_rg.runtime.c0.resume_graph_claim_binding import bind_final_claims_to_resume_graph_allocation

    ws = lane.workspace
    rp = lane.runtime_payload
    _write_json_file(
        ws / "runtime_payload.json",
        {
            key: rp[key]
            for key in ("blocked_before_provider", "runtime_generation_status", "selected_fact_plan")
            if key in rp
        },
    )
    _write_json_file(ws / "l2_output.json", {key: lane.l2[key] for key in _BINDING_L2_KEYS if key in lane.l2})
    lane.copy_into_workspace((*_BINDING_WHOLE_INPUTS, _BINDING_SELECTED_PLAN))
    for name in _BINDING_DIGEST_ONLY_INPUTS:
        doc = lane.json(name, required=False)
        if isinstance(doc, dict):
            _write_json_file(
                ws / name,
                {"resume_graph_allocation_plan_digest": doc.get("resume_graph_allocation_plan_digest")},
            )
    if not _binding_reads_text_files(lane.l2):
        return bind_final_claims_to_resume_graph_allocation(
            ws, section_id=lane.section_id, persist_l2_envelope=False
        )
    # No display text in L2 (competencies): the binding falls back to the lane's *_output.txt files,
    # which at bind time hold the raw draft and the lane's display transcript.
    if lane.resolved_raw is None:
        try:
            lane.resolved_raw = lane.diagnostic_text(RAW_OUTPUT_FILE, _parsed_rebuilds(lane))
        except _RedactedText as redacted:
            raise _BindingInputLost(
                f"reads the lane's visible text from {RAW_OUTPUT_FILE}: {redacted}; "
                "no saved file reproduces it"
            ) from redacted
    (ws / RAW_OUTPUT_FILE).write_text(lane.resolved_raw, encoding="utf-8")
    for source in sorted(lane.lane_dir.glob("*_output.txt")):
        if source.name not in _BINDING_EXCLUDED_TEXT and source.is_file():
            shutil.copyfile(source, ws / source.name)
    return bind_final_claims_to_resume_graph_allocation(
        ws, section_id=lane.section_id, persist_l2_envelope=False
    )


def replay_lane_x2(section_id: str, lane_dir: Path, scratch_dir: Path) -> LaneX2Replay:
    """Re-run one lane's deterministic X2 gates on its saved draft with today's code.

    Raises ``LaneReplayUnavailable`` when a saved input the lane's X2 needs is missing, and
    ``RuntimeError`` when called outside ``model_free_guard()``.
    """
    _require_guard_active()
    adapter = LANE_ADAPTERS.get(section_id)
    if adapter is None:
        raise LaneReplayUnavailable(f"{section_id}: no X2 replay adapter for this lane")
    lane_path = Path(lane_dir).expanduser().resolve()
    if not lane_path.is_dir():
        raise LaneReplayUnavailable(f"{section_id}: saved lane directory {lane_path} does not exist")
    workspace = _fresh_workspace(section_id, lane_path, Path(scratch_dir))
    lane = _SavedLane(section_id, lane_path, workspace)
    lane.copy_into_workspace(_VALIDATOR_DIR_INPUTS[adapter.family])

    gates, augmenting = adapter.run(lane)
    _write_lane_x2(lane, gates, augmenting=augmenting)
    binding_lost = ""
    try:
        contract = _bind_claims(lane)
    except _BindingInputLost as lost:
        binding_lost = str(lost)
        contract = {"active": False, "status": "NOT_REPLAYED"}
    if contract.get("active") is not True and not binding_lost:
        lane.notes.append(
            f"claim binding inactive for this lane ({contract.get('status') or 'no status'}); "
            "no binding gate stamped"
        )
    final = _read_json_file(workspace / X2_OUTPUTS_FILE)
    final_gates = [dict(g) for g in (final.get("gates") or []) if isinstance(g, dict)]
    if binding_lost:
        # The lane's own gates may carry a pre-X2 binding gate under the same id that the live
        # binding later replaced; with the binding not replayed, neither version is reported.
        lane.not_replayed[BINDING_GATE_ID] = binding_lost
    final_gates = [g for g in final_gates if str(g.get("gate_id") or "") not in lane.not_replayed]
    emitted_retired = tuple(
        sorted({str(g.get("gate_id") or "") for g in final_gates if is_retired_gate_id(str(g.get("gate_id") or ""))})
    )
    # Today's ids: a base checkout replaying its own validators reports the same ids as the branch.
    final_gates = canonical_gate_rows(final_gates)
    gate_ids = [str(g.get("gate_id") or "") for g in final_gates]
    if any("overlap" in gid or "cosine" in gid for gid in gate_ids):
        from apps_rg.runtime.model_free_preflight.transport_guard import DENSE_CHANNEL_NOTE

        lane.notes.append(DENSE_CHANNEL_NOTE)
    not_replayed = {canonical_gate_id(gid): reason for gid, reason in lane.not_replayed.items()}
    return LaneX2Replay(
        gates=final_gates, not_replayed=not_replayed, notes=list(lane.notes), emitted_retired_ids=emitted_retired
    )


__all__ = [
    "BINDING_GATE_ID",
    "LANE_ADAPTERS",
    "LaneAdapter",
    "LaneReplayUnavailable",
    "LaneX2Replay",
    "replay_lane_x2",
]
