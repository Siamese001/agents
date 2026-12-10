"""Auto-synced standalone HITL confidence calibration & 6-metric scorecard fallback."""
from __future__ import annotations
from collections.abc import Mapping, Sequence
import contextlib
import json
from pathlib import Path
import re
import shutil
import sqlite3
import tempfile
from typing import Any
from evals._standalone_flywheel_core import UNIVERSAL_FLYWHEEL_POLICY, canonical_sha256, utc_now_iso

CORE_GOVERNANCE_BUNDLE_SHA256 = "9e28ef175c3e0f41d9f9d173a2ef13980cb029df2b10411c4abe4dcebfa81e66"
SCORECARD_SUITE_NAME = 'Human_Labeling_Flywheel_Scorecard'
_HEX64_RE = re.compile(r'^[0-9a-fA-F]{64}$')
DEFAULT_HITL_OVERRIDE_THRESHOLD: float = float(UNIVERSAL_FLYWHEEL_POLICY["hitl_override_rate_threshold"])
DEFAULT_HITL_MIN_DECISIONS: int = int(UNIVERSAL_FLYWHEEL_POLICY["hitl_min_category_decisions"])
APPROVAL_CATEGORIES: frozenset[str] = frozenset({'pr_merge_authorization', 'release_activation', 'tier_0_irreversible', 'destructive', 'tool_approval_required', 'mutation_authorization', 'ingestion_approval', 'active_ingestion_approval', 'write_authorization', 'promotion_authorization'})
GROUND_TRUTH_CATEGORIES: frozenset[str] = frozenset({'speaker_attribution', 'entity_resolution', 'role_clarification', 'graph_hygiene_cluster_approval', 'quarantine_reversal', 'entity_merge', 'entity_disambiguation', 'speaker_resolution', 'fact_verification', 'ground_truth', 'disputed_quote_scrutiny'})

def classify_hitl_semantics(
    category: str | None,
    operator_class: str | None = None,
    action_or_outcome: str | None = None,
    *,
    explicit_semantics: str | None = None,
) -> str:
    explicit = str(explicit_semantics or "").strip().upper()
    if explicit in {"APPROVAL", "GROUND_TRUTH", "PREFERENCE", "AUTONOMOUS_PENDING"}:
        return explicit
    cat = str(category or "").strip().lower()
    if cat in APPROVAL_CATEGORIES or (
        cat.endswith(("_authorization", "_approval")) and cat not in GROUND_TRUTH_CATEGORIES
    ):
        return "APPROVAL"
    op_cls = str(operator_class or "").strip().lower()
    act = str(action_or_outcome or "").strip().upper()
    if op_cls in {"autonomous_gate", "autonomous", "auto"} or act in {"PROCEED_AUTONOMOUSLY", "AUTONOMOUS"}:
        return "AUTONOMOUS_PENDING"
    return "GROUND_TRUTH" if cat in GROUND_TRUTH_CATEGORIES else "PREFERENCE"

def _parse_meta(raw_meta: Any) -> dict[str, Any]:
    if isinstance(raw_meta, Mapping):
        return dict(raw_meta)
    if isinstance(raw_meta, str) and raw_meta.strip().startswith("{"):
        try:
            parsed = json.loads(raw_meta)
            return parsed if isinstance(parsed, dict) else {}
        except ValueError:
            return {}
    return {}

def merge_autonomous_hitl_outcomes(
    hitl_rows: Sequence[Mapping[str, Any]],
    runtime_root: Path | None,
) -> list[dict[str, Any]]:
    """Bind independent downstream outcomes (`autonomous_hitl_outcomes.jsonl`) onto autonomous HITL rows across all 4 paths."""
    if runtime_root is None or not hitl_rows:
        return [dict(r) for r in hitl_rows]
    rt = Path(runtime_root).expanduser().resolve()
    cand_files = [
        rt / "learning" / "autonomous_hitl_outcomes.jsonl",
        rt / ".local" / "dual_pipeline" / "learning" / "autonomous_hitl_outcomes.jsonl",
        rt / ".local" / "eval_flywheel" / "learning" / "autonomous_hitl_outcomes.jsonl",
        rt / ".local" / "learning" / "autonomous_hitl_outcomes.jsonl",
    ]
    by_dec: dict[str, dict[str, Any]] = {}
    for bf in cand_files:
        if bf.is_file():
            for ln in bf.read_text(encoding="utf-8").splitlines():
                if ln.strip():
                    with contextlib.suppress(ValueError):
                        obj = json.loads(ln)
                        if isinstance(obj, dict) and obj.get("decision_id"):
                            by_dec[str(obj["decision_id"])] = obj
    if not by_dec:
        return [dict(r) for r in hitl_rows]
    merged: list[dict[str, Any]] = []
    for row in hitl_rows:
        did = str(row.get("decision_id") or "")
        if did in by_dec:
            meta = _parse_meta(row.get("metadata"))
            meta["independent_outcome_status"] = by_dec[did].get("independent_outcome_status")
            merged.append({**dict(row), "metadata": meta})
        else:
            merged.append(dict(row))
    return merged

def _extract_explicit_confidence(rec: Mapping[str, Any], meta: Mapping[str, Any]) -> float | None:
    for raw_conf in (rec.get("top_confidence"), meta.get("recommended_confidence"), rec.get("confidence")):
        if raw_conf is not None and not isinstance(raw_conf, bool):
            with contextlib.suppress(TypeError, ValueError):
                return float(raw_conf)
    return None

def _extract_scored_observation(rec: Mapping[str, Any]) -> tuple[str, float, float, str, str] | None:
    meta = _parse_meta(rec.get("metadata"))
    cat = str(rec.get("category") or meta.get("category") or "general").strip().lower() or "general"
    op_cls = str(rec.get("operator_class") or meta.get("operator_class") or "human_operator")
    act = str(rec.get("operator_action") or rec.get("outcome_type") or meta.get("outcome_type") or "").strip().upper()
    sem = classify_hitl_semantics(
        cat,
        op_cls,
        act,
        explicit_semantics=str(rec.get("label_semantics") or meta.get("label_semantics") or ""),
    )
    if sem == "APPROVAL":
        return None
    raw_conf = _extract_explicit_confidence(rec, meta)
    if raw_conf is None:
        return None
    if sem == "AUTONOMOUS_PENDING":
        ind_status = str(meta.get("independent_outcome_status") or "").strip().upper()
        if ind_status not in {"SUCCESS", "FAILURE"}:
            return None
        y_obs = 1.0 if ind_status == "SUCCESS" else 0.0
    elif act in {"APPROVED", "AFFIRMED"}:
        y_obs = 1.0
    elif act == "OVERRIDDEN":
        y_obs = 0.0
    else:
        return None

    p_pred = max(0.05, min(0.99, raw_conf / 100.0 if raw_conf > 1.0 else raw_conf))
    dec_id = str(rec.get("decision_id") or rec.get("entry_id") or "hitl_row")
    ts = str(rec.get("recorded_at") or rec.get("timestamp") or utc_now_iso())
    return cat, p_pred, y_obs, dec_id, ts

def compute_ece_10bin(pairs: Sequence[tuple[float, float]]) -> float:
    if not pairs:
        return 0.0
    n_total = len(pairs)
    ece = 0.0
    for b_idx in range(10):
        lo, hi = b_idx / 10.0, (b_idx + 1) / 10.0
        bucket = [p_y for p_y in pairs if (lo <= p_y[0] < hi) or (b_idx == 9 and p_y[0] == 1.0)]
        if not bucket:
            continue
        avg_p = sum(p for p, _ in bucket) / len(bucket)
        avg_y = sum(y for _, y in bucket) / len(bucket)
        ece += (len(bucket) / n_total) * abs(avg_p - avg_y)
    return round(ece, 4)

def evaluate_hitl_confidence_calibration(
    rows: Sequence[Mapping[str, Any]],
    *,
    override_threshold: float = DEFAULT_HITL_OVERRIDE_THRESHOLD,
    min_decisions: int = DEFAULT_HITL_MIN_DECISIONS,
) -> dict[str, Any]:
    by_cat: dict[str, list[tuple[float, float, str, str]]] = {}
    all_pairs: list[tuple[float, float]] = []
    excluded_approval = 0
    unscored_historical = 0

    for rec in rows:
        meta = _parse_meta(rec.get("metadata"))
        sem = classify_hitl_semantics(
            str(rec.get("category") or meta.get("category") or ""),
            str(rec.get("operator_class") or meta.get("operator_class") or ""),
            str(rec.get("operator_action") or rec.get("outcome_type") or meta.get("outcome_type") or ""),
            explicit_semantics=str(rec.get("label_semantics") or meta.get("label_semantics") or ""),
        )
        if sem == "APPROVAL":
            excluded_approval += 1
            continue
        if _extract_explicit_confidence(rec, meta) is None:
            unscored_historical += 1
            continue
        obs = _extract_scored_observation(rec)
        if obs is None:
            continue
        cat, p_pred, y_obs, dec_id, ts = obs
        by_cat.setdefault(cat, []).append((p_pred, y_obs, dec_id, ts))
        all_pairs.append((p_pred, y_obs))

    instance_brier = round(sum((p - y) ** 2 for p, y in all_pairs) / len(all_pairs), 4) if all_pairs else 0.0
    ece = compute_ece_10bin(all_pairs)
    cat_brier: dict[str, float] = {}
    cat_stats: dict[str, dict[str, Any]] = {}
    spike_categories: list[str] = []

    for cat, items in sorted(by_cat.items()):
        total = len(items)
        affirmed = sum(1 for _, y, _, _ in items if y >= 0.5)
        overridden = total - affirmed
        rate = round(overridden / total, 4) if total > 0 else 0.0
        brier = round(sum((p - y) ** 2 for p, y, _, _ in items) / total, 4)
        spike = total >= int(min_decisions) and rate >= float(override_threshold)
        cat_brier[cat] = brier
        cat_stats[cat] = {
            "total": total,
            "affirmed": affirmed,
            "overridden": overridden,
            "override_rate": rate,
            "brier": brier,
            "posterior_approval_rate": round((affirmed + 1.0) / (total + 2.0), 4),
            "spike_detected": spike,
            "sample_decision_ids": [d for _, _, d, _ in items[-10:]],
            "last_seen_utc": max((ts for _, _, _, ts in items if ts), default=utc_now_iso()),
        }
        if spike:
            spike_categories.append(cat)

    macro_category_brier = round(sum(cat_brier.values()) / len(cat_brier), 4) if cat_brier else 0.0
    return {
        "scored_decisions": len(all_pairs),
        "excluded_approval_decisions": excluded_approval,
        "unscored_historical_decisions": unscored_historical,
        "unscored_historical_bucket": "UNSCORED_HISTORICAL",
        "category_brier": macro_category_brier,
        "instance_brier": instance_brier,
        "ece_10bin": ece,
        "category_brier_breakdown": cat_brier,
        "category_stats": cat_stats,
        "spike_categories": spike_categories,
    }

def _read_jsonl(path: Path) -> list[dict[str, Any]]:
    if not path.is_file():
        return []
    out: list[dict[str, Any]] = []
    for ln in path.read_text(encoding="utf-8").splitlines():
        if ln.strip():
            try:
                obj = json.loads(ln)
                if isinstance(obj, dict):
                    out.append(obj)
            except ValueError:
                continue
    return out

def _load_studio_verdicts(evals_dir: Path, ledger_path: Path | None = None) -> list[dict[str, Any]]:
    cands = (Path(ledger_path),) if ledger_path is not None else (evals_dir / "flywheel_audit_ledger.json", evals_dir / "judge_calibration_ledger.json")
    target = next((p for p in cands if p.is_file()), None)
    if target is None:
        return []
    raw = json.loads(target.read_text(encoding="utf-8"))
    if isinstance(raw, list):
        return [r for r in raw if isinstance(r, dict)]
    if isinstance(raw, dict):
        items = raw.get("verdicts") or raw.get("labels") or raw.get("entries") or raw.get("records") or []
        return [dict(r) for r in (items.values() if isinstance(items, Mapping) else items) if isinstance(r, Mapping)]
    return []

def compute_ht_fdr_quarantine_and_48h(
    verdicts: Sequence[Mapping[str, Any]],
    audit_idx: Mapping[str, Mapping[str, Any]],
    *,
    fail_closed: bool = True,
) -> tuple[float, float, int, int, int, int]:
    ht_num = ht_den = 0.0
    hc_n = quar_total = quar_fp = out48_hits = out48_total = 0
    for v in verdicts:
        cid = str(v.get("case_id") or "")
        idx_row = audit_idx.get(cid)
        if idx_row is not None or "artifact_sha256" in v:
            claimed = str(v.get("artifact_sha256") or "").strip()
            exp = str(idx_row.get("artifact_sha256") or "").strip() if idx_row else ""
            bad = (not _HEX64_RE.fullmatch(claimed)) or (bool(exp) and claimed.lower() != exp.lower())
            if bad:
                if fail_closed:
                    raise ValueError(f"TAMPERED_SCORECARD_RECEIPT({cid}): invalid or mismatched artifact_sha256")
                continue
        verdict = str(v.get("verdict") or v.get("label") or "").strip().upper()
        kind = str((idx_row or {}).get("audit_kind") or "")
        if kind == "high_confidence_audit" and verdict in {"PASS", "FAIL"}:
            p_i = float((idx_row or {}).get("sampling_probability") or 1.0)
            if not (0.0 < p_i <= 1.0):
                raise ValueError(f"INVALID_PROPENSITY_WEIGHT({cid}): {p_i}")
            w_i = 1.0 / p_i
            ht_den += w_i
            ht_num += w_i if verdict == "FAIL" else 0.0
            hc_n += 1
        elif kind == "sanitizer_quarantine" and verdict in {"PASS", "FAIL"}:
            quar_total += 1
            tags = [str(t).lower() for t in (v.get("defect_tags") or [])]
            if verdict == "FAIL" or any("false_positive_quarantine" in t or "false-positive quarantine" in t for t in tags):
                quar_fp += 1
        elif kind == "48h_outcome_realization" and verdict in {"PASS", "FAIL"}:
            out48_total += 1
            out48_hits += 1 if verdict == "PASS" else 0
    hc_fdr = round(ht_num / ht_den, 4) if ht_den > 0.0 else 0.0
    quar_fp_rate = round(quar_fp / quar_total, 4) if quar_total > 0 else 0.0
    return hc_fdr, quar_fp_rate, hc_n, quar_total, out48_hits, out48_total

def load_hitl_decision_rows(repo_root: Path | None = None, *, explicit_ledger_path: Path | None = None) -> tuple[list[dict[str, Any]], Path | None]:
    cands = [Path(explicit_ledger_path).resolve()] if explicit_ledger_path else ([Path(repo_root) / '.local/governance/hitl_decisions.sqlite', Path(repo_root) / '.local/ledger/hitl_decision_ledger.sqlite', Path(repo_root) / '.local/governance/hitl_decisions.json'] if repo_root else [])
    target = next((p for p in cands if p.is_file()), None)
    if target is None:
        return [], None
    if target.suffix.lower() in {'.sqlite', '.sqlite3', '.db'}:
        wal_p = target.parent / f'{target.name}-wal'
        if wal_p.is_file() and wal_p.stat().st_size > 0:
            with tempfile.TemporaryDirectory(prefix='fw_sc_wal_') as td:
                snap = Path(td) / target.name
                shutil.copy2(target, snap)
                shutil.copy2(wal_p, Path(td) / wal_p.name)
                con = sqlite3.connect(str(snap), timeout=5.0)  # noqa: TID251
                con.row_factory = sqlite3.Row
                try:
                    tbls = {str(r[0]) for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
                    tbl = 'central_hitl_decisions' if 'central_hitl_decisions' in tbls else ('hitl_decisions' if 'hitl_decisions' in tbls else '')
                    return ([dict(r) for r in con.execute('SELECT * FROM central_hitl_decisions' if tbl == 'central_hitl_decisions' else 'SELECT * FROM hitl_decisions').fetchall()] if tbl else []), target
                finally:
                    con.close()
        con = sqlite3.connect(f'file:{target.resolve()}?mode=ro&immutable=1', uri=True, timeout=5.0)  # noqa: TID251
        con.row_factory = sqlite3.Row
        try:
            tbls = {str(r[0]) for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
            tbl = 'central_hitl_decisions' if 'central_hitl_decisions' in tbls else ('hitl_decisions' if 'hitl_decisions' in tbls else '')
            return ([dict(r) for r in con.execute('SELECT * FROM central_hitl_decisions' if tbl == 'central_hitl_decisions' else 'SELECT * FROM hitl_decisions').fetchall()] if tbl else []), target
        finally:
            con.close()
    raw = json.loads(target.read_text(encoding='utf-8'))
    rows = raw if isinstance(raw, list) else (raw.get('decisions') or raw.get('records') or [])
    return [dict(r) for r in rows if isinstance(r, Mapping)], target

def compute_native_flywheel_scorecard(runtime_root: Path, *, repo_root: Path | None = None, hitl_ledger_path: Path | None = None, extra_observed_outcomes: tuple[int, int] = (0, 0), write_longitudinal: bool = False, fail_closed: bool = True) -> dict[str, Any]:
    rt = Path(runtime_root).expanduser().resolve()
    evals_dir = rt if rt.name == 'evals' else (rt / 'evals')
    idx = {str(r['case_id']): r for r in _read_jsonl(evals_dir / 'high_confidence_audit_index.jsonl') if r.get('case_id')}
    hc_fdr, quar_fp, hc_n, quar_n, out48_h, out48_t = compute_ht_fdr_quarantine_and_48h(_load_studio_verdicts(evals_dir), idx, fail_closed=fail_closed)
    h_rows, _ = load_hitl_decision_rows(repo_root or rt, explicit_ledger_path=hitl_ledger_path)
    h_cal = evaluate_hitl_confidence_calibration(merge_autonomous_hitl_outcomes(h_rows, rt))
    traces = [t for t in _read_jsonl(evals_dir / 'lifecycle_traces.jsonl') if t.get('trace_kind') == 'turn_trajectory' and t.get('deterministic_passed', True)]
    r_ovr = round(sum(1 for t in traces if 'user_reask_or_override' in (t.get('friction_reasons') or [])) / len(traces), 4) if traces else 0.0
    thrash = round(sum(1 for t in traces if any(x in (t.get('friction_reasons') or []) for x in ('tool_thrash_retries', 'zero_hit_valid_query'))) / len(traces), 4) if traces else 0.0
    obs = [r for r in {str(r['case_id']): r for r in _read_jsonl(evals_dir / 'outcome_realization_ledger.jsonl') if r.get('case_id')}.values() if r.get('realization_state') == 'observed']
    hits = sum(1 for r in obs if r.get('outcome_realized') is True) + out48_h + int(extra_observed_outcomes[0])
    tot_obs = len(obs) + out48_t + int(extra_observed_outcomes[1])
    obj_rate = round(hits / tot_obs, 4) if tot_obs > 0 else 1.0
    ratios = [float(r['edit_distance_ratio']) for r in _read_jsonl(evals_dir / 'sent_edit_distance_metrics.jsonl') if r.get('edit_distance_ratio') is not None]
    metrics = {'hc_fdr': hc_fdr, 'category_brier': h_cal['category_brier'], 'route_override_rate': r_ovr, 'tool_thrash_rate': thrash, 'quarantine_fp_rate': quar_fp, 'objective_realization_rate': obj_rate, 'mean_sent_edit_distance': round(sum(ratios) / len(ratios), 4) if ratios else 0.0}
    gates = {'hc_fdr_under_3pct': hc_fdr < 0.03, 'objective_realization_ge_85pct': obj_rate >= 0.85}
    return {'status': 'PASS', 'generated_at': utc_now_iso(), 'metrics': metrics, 'gates': gates, 'category_brier_breakdown': h_cal['category_brier_breakdown'], 'instance_brier': h_cal['instance_brier'], 'ece_10bin': h_cal['ece_10bin'], 'sample_counts': {'high_confidence_audits': hc_n, 'quarantine_audits': quar_n, 'observed_outcomes': tot_obs, 'scored_hitl_decisions': h_cal['scored_decisions'], 'unscored_historical_hitl_decisions': h_cal['unscored_historical_decisions']}}
