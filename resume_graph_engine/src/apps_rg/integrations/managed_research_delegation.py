"""Managed apps_research delegation for apps_rg R3R4 whole-run briefing."""

from __future__ import annotations

import hashlib
import json
import time
import uuid
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path
from typing import Any

from apps_rg.integrations.apps_research_bridge import ResearchResult
from apps_rg.prerequisites.apps_research_exit_validator import (
    validate_canonical_apps_research_exit,
)


class ResearchFailureReason(str, Enum):
    APPS_RESEARCH_FAILED = "APPS_RESEARCH_FAILED"
    APPS_RESEARCH_EMPTY = "APPS_RESEARCH_EMPTY"
    APPS_RESEARCH_BLOCKED = "APPS_RESEARCH_BLOCKED"
    APPS_RESEARCH_STALE = "APPS_RESEARCH_STALE"
    APPS_RESEARCH_WEAK_SUPPORT = "APPS_RESEARCH_WEAK_SUPPORT"
    APPS_RESEARCH_ARTIFACT_MISSING = "APPS_RESEARCH_ARTIFACT_MISSING"


@dataclass(frozen=True)
class RequestForResumeBriefing:
    request_id: str
    run_id: str
    trace_id: str
    company_name: str
    job_title: str
    research_authorized: bool
    tenant_id: str = "default"
    research_capability_ref: str = "apps_research.v1"
    freshness_ttl_days: int = 7
    min_confidence_threshold: float = 0.60
    job_description_ref: str = ""
    job_description_text: str = ""
    allow_static_brief_opt_in: bool = False
    operator_briefing_text: str = ""


@dataclass(frozen=True)
class ResumeBriefingReady:
    request_id: str
    run_id: str
    trace_id: str
    briefing_text: str
    research_run_id: str
    research_evidence_count: int
    confidence_score: float
    research_artifact_dir: str
    result_hash: str
    evidence_lineage: tuple[dict[str, Any], ...]
    apps_research_handoff_envelope: dict[str, Any]
    dispatch_duration_ms: float
    research_briefing_path: str = ""
    brief_sha256: str = ""
    result_metadata_digest: str = ""
    bundle_manifest_digest: str = ""
    research_brief_freeze: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class ResearchDispatchFailure:
    request_id: str
    run_id: str
    trace_id: str
    r5_reason_code: str
    detail: str
    dispatch_duration_ms: float
    tenant_id: str = "default"


def _utc_ms() -> float:
    return time.time() * 1000.0


def _is_within(path: Path, root: Path) -> bool:
    try:
        path.resolve().relative_to(root.resolve())
    except (OSError, ValueError):
        return False
    return True


def _validate_persisted_research_artifacts(
    result: ResearchResult,
) -> tuple[bool, str, dict[str, str]]:
    raw_dir = str(result.research_artifact_dir or "").strip()
    if not raw_dir:
        return False, "missing research_artifact_dir", {}
    run_dir = Path(raw_dir)
    if not run_dir.is_dir():
        return False, f"research_artifact_dir is not a directory: {raw_dir}", {}
    raw_brief = str(result.briefing_artifact_path or "").strip()
    if not raw_brief:
        return False, "missing briefing_artifact_path", {}
    briefing_path = Path(raw_brief)
    company_brief_path = run_dir / "company_brief.json"
    metadata_path = run_dir / "run_metadata.json"
    handoff_v2_path = run_dir / "apps_research_apps_rg_handoff_v2.json"
    commit_manifest_path = run_dir / "bundle_commit_manifest.json"
    u0_receipt_path = run_dir / "apps_research_u0_receipt.json"
    required = (
        briefing_path,
        company_brief_path,
        metadata_path,
        handoff_v2_path,
        commit_manifest_path,
        u0_receipt_path,
    )
    for path in required:
        if not _is_within(path, run_dir):
            return False, f"producer artifact escapes research_artifact_dir: {path}", {}
        if not path.is_file() or path.stat().st_size <= 0:
            return False, f"missing persisted apps_research artifact: {path}", {}
    try:
        persisted_text = briefing_path.read_text(encoding="utf-8").strip()
        persisted_handoff = json.loads(handoff_v2_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        return False, f"unreadable persisted apps_research artifact: {type(exc).__name__}", {}
    if persisted_text != str(result.company_brief_text or "").strip():
        return False, "persisted briefing text does not match bridge result", {}
    if not isinstance(persisted_handoff, dict):
        return False, "persisted apps_research handoff v2 is not an object", {}
    if persisted_handoff.get("schema_version") != "apps_research.apps_rg_handoff.v2":
        return False, "persisted apps_research handoff is not v2", {}
    if persisted_handoff != (result.apps_research_handoff_envelope or {}):
        return False, "bridge handoff differs from persisted producer manifest", {}
    exact_brief_sha = "sha256:" + hashlib.sha256(briefing_path.read_bytes()).hexdigest()
    identity = persisted_handoff.get("identity")
    identity = identity if isinstance(identity, dict) else {}
    if identity.get("brief_sha256") != exact_brief_sha:
        return False, "persisted apps_research briefing digest mismatch", {}
    metadata_sha = "sha256:" + hashlib.sha256(metadata_path.read_bytes()).hexdigest()
    manifest_sha = "sha256:" + hashlib.sha256(handoff_v2_path.read_bytes()).hexdigest()
    if result.brief_sha256 != exact_brief_sha:
        return False, "bridge brief_sha256 differs from committed bytes", {}
    if result.result_metadata_digest != metadata_sha:
        return False, "bridge result_metadata_digest differs from committed bytes", {}
    if result.bundle_manifest_digest != manifest_sha:
        return False, "bridge bundle_manifest_digest differs from committed bytes", {}
    return True, "ok", {
        "run_dir": str(run_dir.resolve()),
        "briefing_path": str(briefing_path.resolve()),
        "company_brief_path": str(company_brief_path.resolve()),
        "envelope_path": str(handoff_v2_path.resolve()),
        "metadata_path": str(metadata_path.resolve()),
        "handoff_v2_path": str(handoff_v2_path.resolve()),
        "commit_manifest_path": str(commit_manifest_path.resolve()),
        "u0_receipt_path": str(u0_receipt_path.resolve()),
    }


def research_brief_freeze_state(
    producer_run_dir: Path | str,
    *,
    operator_briefing_text: str,
    freeze: bool,
) -> dict[str, Any]:
    """Whether this run reused its job's frozen brief, and (when ``freeze``) freeze a fresh one.

    A reused brief skipped retrieval and both judges; the state says so (``judges_skipped``) and
    carries the reuse record's plain ``provenance_note`` citing the frozen verdicts. A run that wrote
    a fresh, exit-authorized brief freezes it for its job with both judge verdicts (an existing entry
    is kept unless a refresh was asked for). Freezing is a model-free copy of the sealed producer
    bundle; a failure leaves the job unfrozen and is reported, never repaired.
    """
    from apps_research.engines.company_brief.frozen_brief import (
        FrozenBriefError,
        freeze_brief_from_producer_run,
        refresh_requested,
    )

    run_dir = Path(producer_run_dir)
    state: dict[str, Any] = {"schema_version": "apps_rg.research_brief_freeze_state.v1"}
    try:
        evidence = json.loads((run_dir / "provider_attempt_evidence.json").read_text(encoding="utf-8"))
        handoff = json.loads((run_dir / "apps_research_apps_rg_handoff_v2.json").read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        return {**state, "status": "UNREADABLE", "detail": f"{type(exc).__name__}: {exc}"}
    identity = handoff.get("identity") if isinstance(handoff.get("identity"), dict) else {}
    reuse = evidence.get("frozen_brief_reuse") if isinstance(evidence, dict) else None
    state["brief_sha256"] = str(identity.get("brief_sha256") or "")
    state["reused"] = bool(reuse)
    state["refresh_requested"] = refresh_requested()
    if reuse:
        return {
            **state,
            "status": "REUSED",
            "judges_skipped": reuse.get("judges_skipped") is True,
            "provenance_note": str(reuse.get("provenance_note") or ""),
            "frozen_brief": dict(reuse),
        }
    if not freeze:
        return {**state, "status": "NOT_FROZEN"}
    try:
        receipt = freeze_brief_from_producer_run(
            run_dir,
            operator_briefing_text=operator_briefing_text,
            replace=refresh_requested(),
        )
    except (FrozenBriefError, OSError, ValueError) as exc:
        return {**state, "status": "FREEZE_FAILED", "detail": f"{type(exc).__name__}: {exc}"}
    return {**state, "status": "FROZEN" if receipt.get("written") else "ALREADY_FROZEN", "frozen_brief": receipt}


def dispatch_resume_research_briefing(
    request: RequestForResumeBriefing,
    *,
    bridge: Any,
) -> ResumeBriefingReady | ResearchDispatchFailure:
    """Dispatch apps_research and admit only a canonical Exit-authorized bundle."""

    t_start = _utc_ms()
    if not request.research_authorized:
        return ResearchDispatchFailure(
            request_id=request.request_id,
            run_id=request.run_id,
            trace_id=request.trace_id,
            tenant_id=request.tenant_id,
            r5_reason_code=ResearchFailureReason.APPS_RESEARCH_BLOCKED.value,
            detail="research_authorized=False",
            dispatch_duration_ms=_utc_ms() - t_start,
        )
    try:
        import inspect

        fetch_kwargs: dict[str, Any] = {
            "company_name": request.company_name,
            "job_title": request.job_title,
            "capability_ref": request.research_capability_ref,
            "request_id": request.request_id,
            "run_id": request.run_id,
            "trace_id": request.trace_id,
            "job_description_ref": request.job_description_ref,
            "job_description_text": request.job_description_text,
        }
        if "allow_static_brief_opt_in" in inspect.signature(bridge.fetch).parameters:
            fetch_kwargs["allow_static_brief_opt_in"] = request.allow_static_brief_opt_in
        if request.operator_briefing_text and (
            "operator_briefing_text" in inspect.signature(bridge.fetch).parameters
        ):
            fetch_kwargs["operator_briefing_text"] = request.operator_briefing_text
        research_result = bridge.fetch(**fetch_kwargs)
    except Exception as exc:  # noqa: BLE001
        return ResearchDispatchFailure(
            request_id=request.request_id,
            run_id=request.run_id,
            trace_id=request.trace_id,
            r5_reason_code=ResearchFailureReason.APPS_RESEARCH_FAILED.value,
            detail=f"{type(exc).__name__}: {exc}",
            dispatch_duration_ms=_utc_ms() - t_start,
        )

    if not isinstance(research_result, ResearchResult):
        return ResearchDispatchFailure(
            request_id=request.request_id,
            run_id=request.run_id,
            trace_id=request.trace_id,
            r5_reason_code=ResearchFailureReason.APPS_RESEARCH_FAILED.value,
            detail="bridge returned unexpected type",
            dispatch_duration_ms=_utc_ms() - t_start,
        )

    if research_result.is_blocked:
        return ResearchDispatchFailure(
            request_id=request.request_id,
            run_id=request.run_id,
            trace_id=request.trace_id,
            r5_reason_code=ResearchFailureReason.APPS_RESEARCH_BLOCKED.value,
            detail=research_result.block_reason or "blocked",
            dispatch_duration_ms=_utc_ms() - t_start,
        )
    artifacts_valid, artifact_detail, artifact_refs = _validate_persisted_research_artifacts(
        research_result
    )
    if not artifacts_valid:
        return ResearchDispatchFailure(
            request_id=request.request_id,
            run_id=request.run_id,
            trace_id=request.trace_id,
            r5_reason_code=ResearchFailureReason.APPS_RESEARCH_ARTIFACT_MISSING.value,
            detail=artifact_detail,
            dispatch_duration_ms=_utc_ms() - t_start,
        )

    jd_ref = str(
        request.job_description_ref or request.job_description_text or ""
    ).strip()
    canonical_exit = validate_canonical_apps_research_exit(
        brief_ref=artifact_refs["briefing_path"],
        jd_ref=jd_ref,
        require_observed=True,
    )
    if not canonical_exit.valid:
        return ResearchDispatchFailure(
            request_id=request.request_id,
            run_id=request.run_id,
            trace_id=request.trace_id,
            r5_reason_code=ResearchFailureReason.APPS_RESEARCH_BLOCKED.value,
            detail=f"canonical_exit_validation_failed:{canonical_exit.reason}",
            dispatch_duration_ms=_utc_ms() - t_start,
        )

    if not research_result.evidence_items:
        return ResearchDispatchFailure(
            request_id=request.request_id,
            run_id=request.run_id,
            trace_id=request.trace_id,
            r5_reason_code=ResearchFailureReason.APPS_RESEARCH_EMPTY.value,
            detail="zero evidence_items",
            dispatch_duration_ms=_utc_ms() - t_start,
        )
    if research_result.is_stale:
        return ResearchDispatchFailure(
            request_id=request.request_id,
            run_id=request.run_id,
            trace_id=request.trace_id,
            r5_reason_code=ResearchFailureReason.APPS_RESEARCH_STALE.value,
            detail=f"stale age_days={research_result.age_days}",
            dispatch_duration_ms=_utc_ms() - t_start,
        )
    if research_result.confidence_score < request.min_confidence_threshold:
        return ResearchDispatchFailure(
            request_id=request.request_id,
            run_id=request.run_id,
            trace_id=request.trace_id,
            r5_reason_code=ResearchFailureReason.APPS_RESEARCH_WEAK_SUPPORT.value,
            detail=(
                f"confidence={research_result.confidence_score:.2f} "
                f"< {request.min_confidence_threshold:.2f}"
            ),
            dispatch_duration_ms=_utc_ms() - t_start,
        )

    briefing_text = str(research_result.company_brief_text or "").strip()
    if not briefing_text:
        return ResearchDispatchFailure(
            request_id=request.request_id,
            run_id=request.run_id,
            trace_id=request.trace_id,
            r5_reason_code=ResearchFailureReason.APPS_RESEARCH_EMPTY.value,
            detail="missing company_brief_text (no valid delegated briefing)",
            dispatch_duration_ms=_utc_ms() - t_start,
        )
    handoff_v2 = research_result.apps_research_handoff_envelope
    if not isinstance(handoff_v2, dict) or not handoff_v2:
        return ResearchDispatchFailure(
            request_id=request.request_id,
            run_id=request.run_id,
            trace_id=request.trace_id,
            r5_reason_code=ResearchFailureReason.APPS_RESEARCH_BLOCKED.value,
            detail="missing_apps_research_handoff_v2",
            dispatch_duration_ms=_utc_ms() - t_start,
        )
    gate_receipts = handoff_v2.get("mandatory_gate_receipts")
    gate_receipts = gate_receipts if isinstance(gate_receipts, dict) else {}
    expected_gates = {"G5", "G6", "G7", "G21", "G24", "G26"}
    if set(gate_receipts) != expected_gates or any(
        not isinstance(receipt, dict) or receipt.get("status") != "PASS"
        for receipt in gate_receipts.values()
    ):
        return ResearchDispatchFailure(
            request_id=request.request_id,
            run_id=request.run_id,
            trace_id=request.trace_id,
            r5_reason_code=ResearchFailureReason.APPS_RESEARCH_BLOCKED.value,
            detail="apps_research_mandatory_gate_receipts_not_pass",
            dispatch_duration_ms=_utc_ms() - t_start,
        )
    exit_authorization = handoff_v2.get("exit_authorization")
    exit_authorization = (
        exit_authorization if isinstance(exit_authorization, dict) else {}
    )
    if exit_authorization.get("x3_code") != "X3D_ALLOW_FINISH":
        return ResearchDispatchFailure(
            request_id=request.request_id,
            run_id=request.run_id,
            trace_id=request.trace_id,
            r5_reason_code=ResearchFailureReason.APPS_RESEARCH_BLOCKED.value,
            detail="apps_research_x3_not_exact_X3D_ALLOW_FINISH",
            dispatch_duration_ms=_utc_ms() - t_start,
        )

    lineage = tuple(
        {
            "source_id": getattr(ev, "source_id", ""),
            "label": getattr(ev, "label", ""),
            "uri": getattr(ev, "uri", ""),
            "source_type": getattr(ev, "source_type", ""),
            "field_ref": getattr(ev, "field_ref", ""),
            "confidence": float(getattr(ev, "confidence", 0.0)),
        }
        for ev in research_result.evidence_items
    )
    return ResumeBriefingReady(
        request_id=request.request_id,
        run_id=request.run_id,
        trace_id=request.trace_id,
        briefing_text=briefing_text,
        research_run_id=str(research_result.run_id or uuid.uuid4()),
        research_evidence_count=len(research_result.evidence_items),
        confidence_score=research_result.confidence_score,
        research_artifact_dir=str(research_result.research_artifact_dir or ""),
        result_hash=research_result.result_hash,
        evidence_lineage=lineage,
        apps_research_handoff_envelope=handoff_v2,
        dispatch_duration_ms=_utc_ms() - t_start,
        research_briefing_path=artifact_refs["briefing_path"],
        brief_sha256=research_result.brief_sha256,
        result_metadata_digest=research_result.result_metadata_digest,
        bundle_manifest_digest=research_result.bundle_manifest_digest,
        research_brief_freeze=research_brief_freeze_state(
            artifact_refs["run_dir"],
            operator_briefing_text=request.operator_briefing_text,
            freeze=True,
        ),
    )


__all__ = [
    "RequestForResumeBriefing",
    "ResearchDispatchFailure",
    "ResearchFailureReason",
    "ResumeBriefingReady",
    "dispatch_resume_research_briefing",
    "research_brief_freeze_state",
]
