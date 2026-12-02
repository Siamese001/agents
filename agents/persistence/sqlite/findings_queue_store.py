"""Thin typed adapter delegating `agents` findings storage to centralized `eval-flywheel` SSOT."""
from __future__ import annotations

from datetime import datetime
import json
import os
from pathlib import Path
from typing import Any, Mapping, Sequence

from apps_eval._core_governance_bridge import (
    CentralizedFindingsQueue,
    collect_stale_approved_findings,
    compute_finding_fingerprint,
    core_compute_impact_score,
)
from apps_eval.contracts.digests import canonical_sha256
from apps_eval.contracts.schemas import FindingRecord, utc_now_iso

FINDINGS_QUEUE_CONTRACT_ID = "urn:agents:learning:eval-findings-queue:1.0.0"
_PRIORITY_RANK = {"P0": 0, "P1": 1, "P2": 2}


def compute_impact_score(
    priority: str, occurrence_count: int, last_seen_utc: str, *, now_utc: datetime | None = None
) -> float:
    """Compute priority * log-frequency * 14-day recency-decay score via centralized SSOT."""
    return core_compute_impact_score(priority, occurrence_count, last_seen_utc, now_utc=now_utc)


def _dict_to_finding_record(d: Mapping[str, Any]) -> FindingRecord:
    return FindingRecord(
        finding_id=str(d["finding_id"]),
        fingerprint_sha256=str(d["fingerprint_sha256"]),
        source_surface=str(d["source_surface"]),
        app_id=str(d.get("app_id") or "default"),
        failed_gate_signature=str(d["failed_gate_signature"]),
        root_cause_bucket=str(d["root_cause_bucket"]),
        owner_subsystem=str(d.get("owner_subsystem") or "core"),
        track=str(d["track"]),  # type: ignore[arg-type]
        priority=str(d["priority"]),  # type: ignore[arg-type]
        status=str(d["status"]),  # type: ignore[arg-type]
        title=str(d["title"]),
        summary=str(d["summary"]),
        recommended_action=str(d["recommended_action"]),
        occurrence_count=int(d.get("occurrence_count") or 1),
        impact_score=float(d.get("impact_score") or 0.0),
        target_files=list(d.get("target_files") or []),
        sample_trace_ids=list(d.get("sample_trace_ids") or d.get("sample_ids") or []),
        metadata=dict(d.get("metadata") or {}),
        first_seen_utc=str(d["first_seen_utc"]),
        last_seen_utc=str(d["last_seen_utc"]),
        snoozed_until_utc=d.get("snoozed_until_utc"),
        hitl_decision_id=d.get("hitl_decision_id"),
        finding_digest=str(d["finding_digest"]),
    )


class SqliteFindingsQueueStore:
    """Thin `<150L` typed wrapper over `eval_flywheel_store.CentralizedFindingsQueue`."""

    def __init__(self, db_path: str | Path) -> None:
        self.db_path = Path(db_path).resolve()
        self._delegate = CentralizedFindingsQueue(self.db_path)

    def close(self) -> None:
        self._delegate.close()

    def upsert_finding(
        self,
        *,
        source_surface: str,
        app_id: str,
        failed_gate_signature: str,
        root_cause_bucket: str,
        owner_subsystem: str,
        track: str,
        priority: str,
        title: str,
        summary: str,
        recommended_action: str,
        occurrence_count: int = 1,
        target_files: Sequence[str] = (),
        sample_trace_ids: Sequence[str] = (),
        metadata: Mapping[str, Any] | None = None,
        seen_at_utc: str | None = None,
        cutoff_utc: str | None = None,
    ) -> FindingRecord:
        fp = compute_finding_fingerprint(source_surface, failed_gate_signature, root_cause_bucket)
        fid = f"find-{fp[:12]}"
        existing = self._delegate.get_finding(fid)
        prev_files = list(existing.get("target_files") or []) if existing else []
        prev_samples = list(existing.get("sample_trace_ids") or []) if existing else []
        merged_files = sorted(set(prev_files) | {str(f) for f in target_files if f})[:20]
        merged_samples = list(dict.fromkeys([*prev_samples, *(str(s) for s in sample_trace_ids if s)]))[:12]
        eff_prio = priority
        if existing and _PRIORITY_RANK.get(str(existing["priority"]), 2) < _PRIORITY_RANK.get(priority, 2):
            eff_prio = str(existing["priority"])
        eff_occ = max(int(existing.get("occurrence_count", 0)) if existing else 0, int(occurrence_count), len(merged_samples), 1)
        seen_iso = seen_at_utc or utc_now_iso()
        row = self._delegate.upsert_finding(
            finding_id=fid,
            source_surface=source_surface,
            app_id=app_id,
            failed_gate_signature=failed_gate_signature,
            root_cause_bucket=root_cause_bucket,
            owner_subsystem=owner_subsystem,
            track=track,
            priority=eff_prio,
            title=title,
            summary=summary,
            recommended_action=recommended_action,
            occurrence_count=eff_occ,
            target_files=merged_files,
            sample_ids=merged_samples,
            metadata=metadata,
            first_seen_utc=seen_iso,
            last_seen_utc=seen_iso,
            cutoff_utc=cutoff_utc,
        )
        return _dict_to_finding_record(row)

    def transition_status(
        self, finding_id: str, to_status: str, *, actor: str, rationale: str,
        hitl_decision_id: str | None = None, snoozed_until_utc: str | None = None,
        extra_metadata: Mapping[str, Any] | None = None, now_utc: str | None = None,
    ) -> FindingRecord:
        row = self._delegate.transition_status(
            finding_id, to_status, actor=actor, rationale=rationale,
            hitl_decision_id=hitl_decision_id, snoozed_until_utc=snoozed_until_utc,
            extra_metadata=extra_metadata, now_iso=now_utc,
        )
        return _dict_to_finding_record(row)

    def get_finding(self, finding_id: str) -> FindingRecord | None:
        row = self._delegate.get_finding(finding_id)
        return _dict_to_finding_record(row) if row is not None else None

    def list_findings(self, *, status: str | None = None, track: str | None = None, limit: int = 500) -> list[FindingRecord]:
        rows = self._delegate.list_findings(status=status)
        if track is not None:
            rows = [r for r in rows if r.get("track") == track]
        rows.sort(key=lambda r: (-float(r.get("impact_score") or 0.0), -int(r.get("occurrence_count") or 0), str(r.get("finding_id") or "")))
        return [_dict_to_finding_record(r) for r in rows[: int(limit)]]

    def list_events(self, finding_id: str) -> list[dict[str, Any]]:
        return self._delegate.list_events(finding_id)

    def export_snapshot(self, snapshot_path: Path | str, *, now_utc: str | None = None) -> dict[str, Any]:
        target = Path(snapshot_path).resolve()
        target.parent.mkdir(parents=True, exist_ok=True)
        now_iso = now_utc or utc_now_iso()
        findings = self.list_findings(limit=5000)
        by_status: dict[str, int] = {}
        by_track: dict[str, int] = {}
        serialized = [f.to_dict() for f in findings]
        for f in findings:
            by_status[f.status] = by_status.get(f.status, 0) + 1
            by_track[f.track] = by_track.get(f.track, 0) + 1
        stale = collect_stale_approved_findings(serialized, now_iso=now_iso)
        payload = {
            "contract_id": FINDINGS_QUEUE_CONTRACT_ID, "schema_version": "1.0.0", "exported_at_utc": now_iso,
            "total_findings": len(findings), "counts_by_status": by_status, "counts_by_track": by_track,
            "stale_approved_count": stale["stale_approved_count"], "stale_approved_ids": stale["stale_approved_ids"], "findings": serialized,
        }
        payload["snapshot_digest"] = canonical_sha256(payload)
        tmp = target.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        os.replace(tmp, target)
        alert_path = target.parent / "active_drift_alert.json"
        alert_tmp = alert_path.with_suffix(".json.tmp")
        alert_tmp.write_text(json.dumps({"alert_active": by_status.get("OPEN", 0) > 0, "open_count": by_status.get("OPEN", 0), "stale_approved_count": stale["stale_approved_count"], "stale_approved_ids": stale["stale_approved_ids"], "updated_at_utc": now_iso}, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        os.replace(alert_tmp, alert_path)
        return payload
