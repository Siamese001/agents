"""Auto-synced standalone evaluation flywheel fallback for offline and public repositories."""
from __future__ import annotations
from collections.abc import Callable, Mapping, Sequence
from contextlib import contextmanager, suppress
from datetime import datetime, timezone
import hashlib, importlib, json, math, os, subprocess
from pathlib import Path
from typing import Any
try: fcntl = importlib.import_module('fcntl')
except ImportError: fcntl = None
try: msvcrt = importlib.import_module('msvcrt')
except ImportError: msvcrt = None
try:
    from tools.atomic_concurrency import default_mutex_path, exclusive_sentinel_lock
except ImportError:
    def default_mutex_path(target: Path | str) -> Path:
        p = Path(target).expanduser().resolve()
        return p if p.suffix == '.mutex' else p.with_name(f'{p.name}.mutex')
    @contextmanager
    def exclusive_sentinel_lock(sentinel_path: Path | str):
        p = Path(sentinel_path).expanduser().resolve()
        p.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(str(p), os.O_CREAT | os.O_RDWR, 0o644)
        try:
            if fcntl is not None: fcntl.flock(fd, fcntl.LOCK_EX)
            elif msvcrt is not None: msvcrt.locking(fd, msvcrt.LK_LOCK, 1)
            yield p
        finally:
            with suppress(OSError):
                if fcntl is not None: fcntl.flock(fd, fcntl.LOCK_UN)
                elif msvcrt is not None: msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
            with suppress(OSError): os.close(fd)

CORE_GOVERNANCE_BUNDLE_SHA256 = "f575f83f3ebcaa21214da832f7b7bf9b20746135e13e18802e48aae2b7ae0344"
FORBIDDEN_BLIND_KEYS: frozenset[str] = frozenset({
    "fused_rank", "fused_score", "dense_rank", "dense_score", "sparse_rank", "sparse_score",
    "colbert_rank", "colbert_score", "bm25_rank", "bm25_score", "is_verified_target",
    "target_record_id", "ground_truth_summary", "answerable", "tier", "judge_verdict",
    "judge_score", "expected_verdict",
})
PRIORITY_WEIGHTS: dict[str, float] = {'P0': 100.0, 'P1': 60.0, 'P2': 30.0}

def compute_finding_fingerprint(source_surface: str, failed_gate_signature: str, root_cause_bucket: str) -> str:
    raw = "|".join([str(source_surface or "").strip().lower(), str(failed_gate_signature or "").strip().lower(), str(root_cause_bucket or "").strip().lower()])
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()

def core_compute_impact_score(priority: str, occurrence_count: int, last_seen_utc: str, *, now_utc: datetime | None = None) -> float:
    base = PRIORITY_WEIGHTS.get(str(priority or "P2").upper(), 30.0)
    freq = 1.0 + math.log2(max(1, int(occurrence_count))) * 0.25
    now = now_utc or datetime.now(timezone.utc)
    norm_seen = normalize_iso_z(last_seen_utc)
    age_days = 0.0
    if norm_seen:
        try:
            seen_dt = datetime.fromisoformat(norm_seen.replace("Z", "+00:00"))
            age_days = max(0.0, (now - seen_dt).total_seconds() / 86400.0)
        except ValueError:
            age_days = 0.0
    return round(base * freq * max(0.35, 1.0 / (1.0 + age_days / 14.0)), 2)

def extract_correction_source_id(row: Mapping[str, Any]) -> str:
    return str(row.get("source_identifier") or row.get("original_identifier") or row.get("original") or "").strip()

from collections.abc import Callable, Mapping, Sequence
from datetime import datetime, timezone
import hashlib
import json
import math
import os
from pathlib import Path
import subprocess
from typing import Any
DEFAULT_POLICY_JSON_PATH: Path = Path(__file__).resolve().parent.parent / "config" / "eval_flywheel_policy_v1.json"
_EMBEDDED_UNIVERSAL_FLYWHEEL_POLICY: dict[str, Any] = {
    "borderline_groundedness_max": 0.9,
    "borderline_groundedness_min": 0.85,
    "daily_borderline_harvest_cap": 3,
    "daily_high_confidence_cap": 2,
    "daily_outcome_check_cap": 2,
    "hitl_min_category_decisions": 5,
    "hitl_override_rate_threshold": 0.2,
    "judge_cohens_kappa_floor": 0.82,
    "judge_false_acceptance_ceiling": 0.05,
    "peak_erosion_floor_pct": 2.0,
    "policy_id": "urn:core-governance:eval-flywheel-policy:2026.2",
    "policy_sha256": "c302235eea7435c4ff33292b24859df7137415c86ec5cf01956fd4f88530cc54",
    "post_fix_baseline_clean_streak": 5,
    "schema_version": "1.1.0",
    "shield_sla_seconds": 10.0,
    "stale_approved_hours": 48.0
}
def canonical_sha256(payload: Any) -> str:
    encoded = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()
def verify_sealed_flywheel_policy(doc: Mapping[str, Any]) -> dict[str, Any]:
    declared = str(doc.get("policy_sha256") or "").strip()
    computed = canonical_sha256({k: v for k, v in doc.items() if k != "policy_sha256"})
    if len(declared) != 64 or declared != computed:
        raise ValueError(f"Tampered eval_flywheel_policy_v1.json: declared={declared[:12] or 'MISSING'} != computed={computed[:12]}")
    return dict(doc)
def load_universal_flywheel_policy(config_path: Path | None = None) -> dict[str, Any]:
    if config_path is not None:
        target = Path(config_path).resolve()
        if not target.is_file():
            raise FileNotFoundError(f"Missing eval flywheel policy config: {target}")
        return verify_sealed_flywheel_policy(json.loads(target.read_text(encoding="utf-8")))
    if DEFAULT_POLICY_JSON_PATH.is_file():
        return verify_sealed_flywheel_policy(json.loads(DEFAULT_POLICY_JSON_PATH.read_text(encoding="utf-8")))
    return verify_sealed_flywheel_policy(_EMBEDDED_UNIVERSAL_FLYWHEEL_POLICY)
UNIVERSAL_FLYWHEEL_POLICY: dict[str, Any] = load_universal_flywheel_policy()
STALE_APPROVED_HOURS: float = float(UNIVERSAL_FLYWHEEL_POLICY["stale_approved_hours"])
POST_FIX_BASELINE_CLEAN_STREAK: int = int(UNIVERSAL_FLYWHEEL_POLICY["post_fix_baseline_clean_streak"])
PEAK_EROSION_FLOOR_PCT: float = float(UNIVERSAL_FLYWHEEL_POLICY["peak_erosion_floor_pct"])
DAILY_BORDERLINE_HARVEST_CAP: int = int(UNIVERSAL_FLYWHEEL_POLICY["daily_borderline_harvest_cap"])
BORDERLINE_GROUNDEDNESS_MIN: float = float(UNIVERSAL_FLYWHEEL_POLICY["borderline_groundedness_min"])
BORDERLINE_GROUNDEDNESS_MAX: float = float(UNIVERSAL_FLYWHEEL_POLICY["borderline_groundedness_max"])
JUDGE_COHENS_KAPPA_FLOOR: float = float(UNIVERSAL_FLYWHEEL_POLICY["judge_cohens_kappa_floor"])
JUDGE_FALSE_ACCEPTANCE_CEILING: float = float(UNIVERSAL_FLYWHEEL_POLICY["judge_false_acceptance_ceiling"])
SHIELD_SLA_SECONDS: float = float(UNIVERSAL_FLYWHEEL_POLICY["shield_sla_seconds"])
REOPEN_ELIGIBLE_STATUSES: frozenset[str] = frozenset({"VERIFIED", "REJECTED", "APPROVED"})
WATERMARK_STAMP_STATUSES: frozenset[str] = frozenset({"APPROVED", "VERIFIED", "REJECTED"})
def utc_now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
def normalize_iso_z(raw: Any) -> str:
    text = str(raw or "").strip()
    return text[:-6] + "Z" if text.endswith("+00:00") else text
def parse_iso_utc(raw: Any) -> datetime | None:
    text = normalize_iso_z(raw)
    if not text:
        return None
    try:
        dt = datetime.fromisoformat(text.replace("Z", "+00:00"))
        return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
    except ValueError:
        return None
def stamp_resolution_watermark(
    metadata: Mapping[str, Any] | None, *, status: str, watermark_utc: str | None = None, actor: str = "operator"
) -> dict[str, Any]:
    out = dict(metadata or {})
    stamp = normalize_iso_z(watermark_utc) or utc_now_iso()
    norm_status = str(status or "").upper()
    if norm_status in WATERMARK_STAMP_STATUSES:
        out["resolved_watermark_utc"] = stamp
        out["resolved_by"] = str(actor or "operator")
    if norm_status == "APPROVED":
        out["approved_at_utc"] = stamp
    elif norm_status == "VERIFIED":
        out["verified_at_utc"] = stamp
    return out
def filter_post_watermark_timestamps(timestamps: Sequence[str], resolved_watermark_utc: str | None) -> list[str]:
    wm = normalize_iso_z(resolved_watermark_utc)
    normed = [normalize_iso_z(t) for t in timestamps if normalize_iso_z(t)]
    return [t for t in normed if t > wm] if wm else normed
def resolve_lifecycle_transition(
    prev: Mapping[str, Any], incoming_last_seen_utc: str, *, cutoff_utc: str | None = None, now_iso: str | None = None
) -> tuple[str, str | None, str | None]:
    status = str(prev.get("status") or "OPEN").upper()
    meta = prev.get("metadata") if isinstance(prev.get("metadata"), Mapping) else {}
    watermark = normalize_iso_z(meta.get("resolved_watermark_utc") or prev.get("updated_at_utc"))
    inc_ts = normalize_iso_z(incoming_last_seen_utc)
    now_str = normalize_iso_z(now_iso) or utc_now_iso()
    cut_str = normalize_iso_z(cutoff_utc) if cutoff_utc else ""
    if status in REOPEN_ELIGIBLE_STATUSES and watermark and inc_ts and inc_ts > watermark:
        return "OPEN", f"Post-watermark regression ({inc_ts} > {watermark}).", "REOPENED_POST_WATERMARK"
    if cut_str and inc_ts and inc_ts < cut_str and status == "OPEN":
        return "ARCHIVED", "Archived pre-cutoff historical finding.", "ARCHIVED_PRE_CUTOFF"
    snoozed_until = normalize_iso_z(prev.get("snoozed_until_utc"))
    if status == "SNOOZED" and snoozed_until and snoozed_until <= now_str:
        return "OPEN", "Snooze window expired.", "SNOOZE_EXPIRED"
    if status == "ARCHIVED" and inc_ts and (not cut_str or inc_ts >= cut_str):
        return "OPEN", "Post-cutoff recurrence on archived finding.", "REOPENED_FROM_ARCHIVE"
    return status, None, None
def collect_stale_approved_findings(
    findings: Sequence[Mapping[str, Any]], *, now_iso: str | None = None, stale_hours: float = STALE_APPROVED_HOURS
) -> dict[str, Any]:
    now_dt = parse_iso_utc(now_iso) or datetime.now(timezone.utc)
    stale_ids: list[str] = []
    for row in findings:
        if str(row.get("status") or "").upper() != "APPROVED":
            continue
        meta = row.get("metadata") if isinstance(row.get("metadata"), Mapping) else {}
        anchor_dt = parse_iso_utc(meta.get("approved_at_utc") or meta.get("resolved_watermark_utc") or row.get("updated_at_utc"))
        if anchor_dt is not None and (now_dt - anchor_dt).total_seconds() / 3600.0 > float(stale_hours):
            stale_ids.append(str(row.get("finding_id") or ""))
    stale_ids = sorted(fid for fid in stale_ids if fid)
    return {"stale_approved_count": len(stale_ids), "stale_approved_ids": stale_ids, "stale_hours_threshold": float(stale_hours)}
def _seal_closeout_proof(mode: str, finding_id: str, detail: Mapping[str, Any]) -> dict[str, Any]:
    core = {"contract_id": "urn:core-governance:closeout-proof:1.0.0", "finding_id": str(finding_id), "mode": mode, "verified_at_utc": utc_now_iso(), "evidence": dict(detail)}
    core["proof_sha256"] = canonical_sha256(core)
    return core
def _scan_default_post_approval_runs(runtime_root: Path, finding: Mapping[str, Any], *, proof_run_id: str | None = None) -> dict[str, Any]:
    meta = finding.get("metadata") if isinstance(finding.get("metadata"), Mapping) else {}
    watermark = normalize_iso_z(meta.get("approved_at_utc") or meta.get("resolved_watermark_utc") or finding.get("updated_at_utc"))
    surface = str(finding.get("source_surface") or "").lower()
    for rel in ("online_eval_ledger.jsonl", "evals/online_eval_ledger.jsonl", "learning/online_eval_ledger.jsonl"):
        ledger = runtime_root / rel
        if not ledger.is_file():
            continue
        for raw in ledger.read_text(encoding="utf-8").splitlines():
            if not raw.strip():
                continue
            try:
                row = json.loads(raw)
            except ValueError:
                continue
            rid = str(row.get("run_id") or row.get("answer_id") or row.get("trace_id") or "")
            if proof_run_id and rid != proof_run_id:
                continue
            ts = normalize_iso_z(row.get("evaluated_at") or row.get("evaluated_at_utc") or row.get("answer_timestamp") or row.get("trace_finished_at_utc"))
            gates = row.get("gates") if isinstance(row.get("gates"), Mapping) else {}
            passed = bool(row.get("passed")) if "passed" in row else (bool(gates) and all(bool(v) for v in gates.values()))
            if passed and (not watermark or (ts and ts > watermark)):
                return {"passed": True, "run_id": rid or "post-fix-online", "timestamp": ts, "source": str(ledger)}
    eval_dir = runtime_root / "retrieval_evaluations"
    if eval_dir.is_dir() and ("retrieval" in surface or proof_run_id):
        for p in sorted(eval_dir.glob("*.json")):
            try:
                doc = json.loads(p.read_text(encoding="utf-8"))
            except ValueError:
                continue
            rid = str(doc.get("evaluation_id") or doc.get("run_id") or p.stem)
            if proof_run_id and rid != proof_run_id:
                continue
            ts = normalize_iso_z(doc.get("evaluated_at") or doc.get("created_at") or doc.get("timestamp"))
            passed = str(doc.get("status") or "").upper() in ("PASS", "PASSED") or bool(doc.get("passed"))
            if passed and (not watermark or (ts and ts > watermark)):
                return {"passed": True, "run_id": rid, "timestamp": ts, "source": str(p)}
    return {"passed": False, "reason": "no_passing_post_approval_surface_run"}
def verify_finding_closeout_proof(
    runtime_root: Path,
    finding: Mapping[str, Any],
    *,
    proof_run_id: str | None = None,
    sample_replay_fn: Callable[[Path, Mapping[str, Any]], Mapping[str, Any]] | None = None,
    post_fix_run_fn: Callable[[Path, Mapping[str, Any], str | None], Mapping[str, Any]] | None = None,
) -> dict[str, Any]:
    fid = str(finding.get("finding_id") or "unknown")
    replay_res: Mapping[str, Any] = {"passed": False, "reason": "sample_replay_not_configured"}
    if sample_replay_fn is not None and not proof_run_id:
        replay_res = sample_replay_fn(Path(runtime_root), finding)
        if bool(replay_res.get("passed")):
            return _seal_closeout_proof("SAMPLE_REPLAY", fid, replay_res)
    post_res = post_fix_run_fn(Path(runtime_root), finding, proof_run_id) if post_fix_run_fn is not None else _scan_default_post_approval_runs(Path(runtime_root), finding, proof_run_id=proof_run_id)
    if bool(post_res.get("passed")):
        return _seal_closeout_proof("POST_FIX_SURFACE_RUN", fid, post_res)
    raise ValueError(f"Closeout verification failed for {fid}: sample_replay={replay_res.get('reason', 'failed')}; post_fix_run={post_res.get('reason', 'failed')}")
def resolve_suite_verified_watermark(findings: Sequence[Mapping[str, Any]], benchmark_suite: str) -> str | None:
    suite_norm = str(benchmark_suite or "").strip().lower()
    if not suite_norm:
        return None
    pipe_suffix = suite_norm.removeprefix("online_answer_eval_") if suite_norm.startswith("online_answer_eval_") else ""
    is_retrieval_suite = "retrieval" in suite_norm
    candidates: list[str] = []
    for item in findings:
        if str(item.get("status") or "").upper() != "VERIFIED":
            continue
        meta = item.get("metadata") if isinstance(item.get("metadata"), Mapping) else {}
        wm = normalize_iso_z(meta.get("resolved_watermark_utc") or meta.get("verified_at_utc") or item.get("updated_at_utc"))
        if not wm:
            continue
        meta_suite = str(meta.get("suite_name") or meta.get("benchmark_suite") or "").strip().lower()
        surface = str(item.get("source_surface") or "").strip().lower()
        sig = str(item.get("failed_gate_signature") or "").strip().lower()
        bucket = str(item.get("root_cause_bucket") or "").strip().lower()
        matched = (
            (meta_suite and meta_suite == suite_norm)
            or (not meta_suite and suite_norm in f"{sig} {bucket}")
            or (not meta_suite and pipe_suffix and surface == f"online_{pipe_suffix}")
            or (not meta_suite and is_retrieval_suite and surface == "retrieval_release")
        )
        if matched:
            candidates.append(wm)
    return max(candidates) if candidates else None
def select_post_fix_baseline_scores(
    same_entries: Sequence[Any], base_n: int = POST_FIX_BASELINE_CLEAN_STREAK, verified_watermark_utc: str | None = None, metric_name: str = "composite_score"
) -> tuple[list[float], bool]:
    wm = normalize_iso_z(verified_watermark_utc)
    if wm:
        streak: list[float] = []
        for entry in same_entries:
            ts = normalize_iso_z(getattr(entry, "timestamp", None) or (entry.get("timestamp") if isinstance(entry, Mapping) else ""))
            if not ts or ts <= wm:
                continue
            gates = getattr(entry, "gates", None) if not isinstance(entry, Mapping) else entry.get("gates")
            metrics = getattr(entry, "metrics", None) if not isinstance(entry, Mapping) else entry.get("metrics")
            if isinstance(metrics, Mapping) and metric_name in metrics and isinstance(gates, Mapping) and gates and all(bool(v) for v in gates.values()):
                streak.append(float(metrics[metric_name]))
                if len(streak) == int(base_n):
                    return streak, True
            else:
                streak.clear()
    fallback = [float((getattr(e, "metrics", None) if not isinstance(e, Mapping) else e.get("metrics", {}))[metric_name]) for e in same_entries[: int(base_n)] if metric_name in (getattr(e, "metrics", None) if not isinstance(e, Mapping) else e.get("metrics", {}))]
    return fallback, False
def evaluate_dual_anchor_rolling_drift(
    entries: Sequence[Any], *, benchmark_suite: str, metric_name: str = "composite_score", baseline_window: int = POST_FIX_BASELINE_CLEAN_STREAK,
    recent_window: int = 3, max_drop_pct: float = 5.0, peak_erosion_pct: float = PEAK_EROSION_FLOOR_PCT, verified_watermark_utc: str | None = None,
) -> dict[str, Any]:
    scoped = [
        e for e in entries
        if (getattr(e, "benchmark_suite", None) if not isinstance(e, Mapping) else e.get("benchmark_suite")) == benchmark_suite
        and metric_name in ((getattr(e, "metrics", None) if not isinstance(e, Mapping) else e.get("metrics")) or {})
        and math.isfinite(float((getattr(e, "metrics", None) if not isinstance(e, Mapping) else e["metrics"])[metric_name]))
    ]
    if len(scoped) < max(2, int(recent_window) + 1):
        return {"status": "INSUFFICIENT_DATA", "alert": False, "benchmark_suite": benchmark_suite, "metric_name": metric_name, "entry_count": len(scoped), "baseline_advanced_post_fix": False, "peak_floor_breached": False}
    all_scores = [float((getattr(e, "metrics", None) if not isinstance(e, Mapping) else e["metrics"])[metric_name]) for e in scoped]
    base_scores, advanced = select_post_fix_baseline_scores(scoped, base_n=min(int(baseline_window), len(scoped)), verified_watermark_utc=verified_watermark_utc, metric_name=metric_name)
    recent_scores = all_scores[-int(recent_window) :]
    base_mean = sum(base_scores) / max(1, len(base_scores))
    recent_mean = sum(recent_scores) / max(1, len(recent_scores))
    peak_score = max(all_scores)
    signed_rolling_pct = ((recent_mean - base_mean) / max(1e-9, abs(base_mean))) * 100.0
    signed_peak_pct = ((recent_mean - peak_score) / max(1e-9, abs(peak_score))) * 100.0
    rolling_drop_pct = -signed_rolling_pct if signed_rolling_pct < 0.0 else 0.0
    peak_drop_pct = -signed_peak_pct if signed_peak_pct < 0.0 else 0.0
    rolling_breached = rolling_drop_pct > float(max_drop_pct)
    peak_breached = peak_drop_pct > float(peak_erosion_pct)
    return {
        "status": "DRIFT_ALERT" if (rolling_breached or peak_breached) else "PASS",
        "alert": rolling_breached or peak_breached,
        "benchmark_suite": benchmark_suite,
        "metric_name": metric_name,
        "entry_count": len(scoped),
        "baseline_mean": round(base_mean, 4),
        "recent_mean": round(recent_mean, 4),
        "historical_peak": round(peak_score, 4),
        "peak_floor_score": round(peak_score * (1.0 - float(peak_erosion_pct) / 100.0), 4),
        "drop_pct": round(rolling_drop_pct, 4),
        "peak_drop_pct": round(peak_drop_pct, 4),
        "rolling_score_drop": rolling_breached,
        "peak_floor_breached": peak_breached,
        "baseline_advanced_post_fix": advanced,
    }
def resolve_runtime_version_stamps(repo_root: Path, *, rubric_paths: Sequence[Path] = ()) -> dict[str, str]:
    root = Path(repo_root).resolve()
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    git_sha = "nogit0000000"
    try:
        proc = subprocess.run(["git", "-C", str(root), "rev-parse", "--short=12", "HEAD"], env=env, capture_output=True, text=True, check=False, timeout=5.0)
        if proc.returncode == 0 and proc.stdout.strip():
            git_sha = proc.stdout.strip()
    except (OSError, subprocess.SubprocessError):
        pass
    default_rubrics = list(rubric_paths) or [root / "config" / "governance" / "external_judge_rubric_v2.json", root / "config" / "judges" / "external_judge_rubric_v2.json", root / "apps_lg" / "config" / "assertion_health_v1.yaml"]
    rubric_digest = next((hashlib.sha256(Path(c).read_bytes()).hexdigest()[:8] for c in default_rubrics if Path(c).is_file()), "default0")
    return {"git_commit": git_sha, "pipeline_version": f"git-{git_sha}", "rubric_version": f"rubric-{rubric_digest}"}
