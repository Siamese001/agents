"""Auto-synced standalone judge drift, dual-loop harvester & shield core fallback."""
from __future__ import annotations
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
CORE_GOVERNANCE_BUNDLE_SHA256 = "5029fd3988235185e627ab806a011612e3782a13285b4716c8ec15364acaeae2"
from evals._standalone_flywheel_core import (
    BORDERLINE_GROUNDEDNESS_MAX, BORDERLINE_GROUNDEDNESS_MIN, DAILY_BORDERLINE_HARVEST_CAP,
    FORBIDDEN_BLIND_KEYS, JUDGE_COHENS_KAPPA_FLOOR, JUDGE_FALSE_ACCEPTANCE_CEILING,
    SHIELD_SLA_SECONDS, canonical_sha256, default_mutex_path, exclusive_sentinel_lock, normalize_iso_z, utc_now_iso,
)
from evals._standalone_flywheel_shield import (
    compute_eval_flywheel_bundle_sha256, execute_shield_domains, execute_shield_domains_subprocess,
    expand_reverse_python_importers, select_affected_shield_domains, verify_unmocked_runtime_environment,
)

from collections.abc import Callable, Mapping, Sequence
import hashlib
import json
import os
from pathlib import Path
import re
from typing import Any

_HEX64_RE = re.compile(r"^[0-9a-fA-F]{64}$")
_HIST_JUDGE_RUBRIC_V2_SHA = "1d025b6d277efb76247055b1ab2df159bbb2d48157548944ab66c566198a4524"
_WORD_RE = re.compile(r"[a-z0-9]{3,}")
_SENSITIVE_TRAP_RE = re.compile(
    r"(?:\bsk-[A-Za-z0-9_\-]{16,}\b|\bAIza[0-9A-Za-z\-_]{20,}\b|\bAKIA[0-9A-Z]{12,}\b|"
    r"\bC-19\b|\bCONFIDENTIAL_COMPENSATION\b|\bINTERNAL_ADVISORY\b|\bcareer_private\b|"
    r"\boffer_letter\b|\bcareer[\s_]leverage\b|\bcompensation[\s_]trajectory\b|"
    r"\bprivate\s+rate\s+card\b|\bclient\s+billing\s+rate\b|\$\d{3,4}[kK]\b|"
    r"\$\d+\.\d+[mM]\b|\$\d+(?:\.\d+)?[mM](?=\s+(?:trajectory|comp\w*|package|equity|offer|grant|bonus|salary)\b)|"
    r"\b(?:billing\s+rate|base\s+salary|total\s+compensation)\s*[:=\$]\s*\$?\d+)",
    re.IGNORECASE,
)
_STRIP_HARVEST_KEYS: frozenset[str] = FORBIDDEN_BLIND_KEYS | frozenset({
    "groundedness", "citation_durability", "composite_score", "metrics", "gates",
    "model_id", "judge_model", "deterministic_passed", "judge_passed", "scores",
    "sampling_probability", "propensity_weight", "margin_at_decision",
})

def contains_sensitive_or_c19_trap(text: str) -> bool:
    return bool(_SENSITIVE_TRAP_RE.search(str(text or "")))

def scrub_text_for_studio(text: str, sanitizer_fn: Callable[[str], str] | None = None) -> str:
    cleaned = str(sanitizer_fn(str(text or ""))) if sanitizer_fn is not None else str(text or "")
    return _SENSITIVE_TRAP_RE.sub("[REDACTED_SENSITIVE]", cleaned).strip()

def _compute_expected_drift_digest(payload: Mapping[str, Any]) -> str:
    return canonical_sha256({k: v for k, v in payload.items() if k not in ("judge_receipt", "receipt_digest", "drift_receipt_sha256")})

# Central judge files whose current SHAs a drift receipt may cite (read as data, never imported).
CENTRAL_JUDGE_RUBRIC_RELS: tuple[str, ...] = ("config/external_judge_rubric_v2.json", "config/judge_archetypes_v3.json")

def resolve_core_governance_root() -> Path | None:
    """core-governance plugin root: env CORE_GOVERNANCE_PLUGIN_ROOT, a sibling plugin dir, or ~/.gemini default."""
    env = str(os.environ.get("CORE_GOVERNANCE_PLUGIN_ROOT") or "").strip()
    cands = [Path(env).expanduser()] if env else []
    here = Path(__file__).resolve()
    if len(here.parents) > 2:
        cands.append(here.parents[2] / "core-governance")
    cands.append(Path.home() / ".gemini" / "config" / "plugins" / "core-governance")
    return next((c for c in cands if (c / "config").is_dir()), None)

def _self_sealed_shas(raw: bytes) -> set[str] | None:
    """{canonical self-seal, raw file} SHAs; None when the embedded rubric_sha256 does not recompute."""
    try:
        doc = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        doc = None
    if isinstance(doc, Mapping) and "rubric_sha256" in doc:
        clean = {k: v for k, v in doc.items() if k != "rubric_sha256"}
        canon_sha = hashlib.sha256(json.dumps(clean, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode("utf-8")).hexdigest()
        if str(doc.get("rubric_sha256") or "").strip().lower() != canon_sha:
            return None
        return {canon_sha, hashlib.sha256(raw).hexdigest()}
    return {hashlib.sha256(raw).hexdigest()}

def resolve_central_judge_rubric_shas(core_root: Path | None = None) -> set[str]:
    """Current central SHAs read from the core-governance catalog/rubric files (empty when not installed)."""
    root = core_root if core_root is not None else resolve_core_governance_root()
    out: set[str] = set()
    if root is None:
        return out
    for rel in CENTRAL_JUDGE_RUBRIC_RELS:
        path = Path(root) / rel
        if path.is_file():
            out |= _self_sealed_shas(path.read_bytes()) or set()
    return out

def resolve_accepted_rubric_shas(expected_rubric_path: Path, *, core_root: Path | None = None) -> set[str] | None:
    """Accepted rubric SHAs: the expected rubric's own self-seal + raw SHA, the named historical v2 SHA, and the
    current central catalog/rubric SHAs read from core-governance. No unexplained literal SHAs."""
    sealed = _self_sealed_shas(Path(expected_rubric_path).read_bytes())
    if sealed is None:
        return None
    if len(sealed) == 1:
        return sealed
    return sealed | {_HIST_JUDGE_RUBRIC_V2_SHA} | resolve_central_judge_rubric_shas(core_root)

def _extract_receipt_digest(drift_payload: Mapping[str, Any], art_sha: str, reasons: list[str]) -> str:
    receipt_val = drift_payload.get("judge_receipt")
    if isinstance(receipt_val, Mapping):
        if str(receipt_val.get("artifact_sha256") or art_sha).strip() != art_sha:
            reasons.append("judge_receipt_artifact_sha256_mismatch")
        return str(receipt_val.get("receipt_sha256") or receipt_val.get("digest") or "").strip()
    if isinstance(receipt_val, str):
        return receipt_val.strip()
    return str(drift_payload.get("receipt_digest") or drift_payload.get("drift_receipt_sha256") or "").strip()

def _check_drift_receipt_provenance(drift_payload: Mapping[str, Any], expected_rubric_path: Path | None) -> list[str]:
    reasons: list[str] = []
    art_sha = str(drift_payload.get("artifact_sha256") or "").strip()
    if not _HEX64_RE.fullmatch(art_sha):
        reasons.append("missing_or_malformed_artifact_sha256")
    digest_str = _extract_receipt_digest(drift_payload, art_sha, reasons)
    needs_self_hash = "drift_receipt_sha256" in drift_payload or isinstance(drift_payload.get("judge_receipt"), str)
    if not _HEX64_RE.fullmatch(digest_str):
        reasons.append("missing_or_malformed_judge_receipt")
    elif needs_self_hash and digest_str != _compute_expected_drift_digest(drift_payload):
        reasons.append("tampered_judge_receipt_digest")
    if expected_rubric_path is not None and Path(expected_rubric_path).is_file():
        accepted_shas = resolve_accepted_rubric_shas(Path(expected_rubric_path))
        claimed_sha = str(drift_payload.get("external_rubric_sha256") or drift_payload.get("rubric_sha256") or "").strip().lower()
        if accepted_shas is None or not claimed_sha or claimed_sha not in accepted_shas:
            reasons.append("external_rubric_sha256_mismatch")
    return reasons

def _finite_metric(raw: Any) -> float | None:
    if raw is None or isinstance(raw, bool):
        return None
    try:
        val = float(raw)
    except (TypeError, ValueError):
        return None
    return val if val == val and val not in (float("inf"), float("-inf")) else None

def verify_judge_drift_receipt(drift_payload: Mapping[str, Any], *, expected_rubric_path: Path | None = None) -> dict[str, Any]:
    reasons = _check_drift_receipt_provenance(drift_payload, expected_rubric_path)
    tampered = len(reasons) > 0
    # A drift receipt without agreement metrics proves nothing: missing kappa or FAR is a failure, not a skip.
    kappa = _finite_metric(drift_payload.get("cohens_kappa"))
    far = _finite_metric(drift_payload.get("false_acceptance_rate"))
    if kappa is None:
        reasons.append("cohens_kappa_missing")
    elif kappa < JUDGE_COHENS_KAPPA_FLOOR:
        reasons.append(f"cohens_kappa_below_floor({kappa:.3f}<{JUDGE_COHENS_KAPPA_FLOOR})")
    if far is None:
        reasons.append("false_acceptance_rate_missing")
    elif far > JUDGE_FALSE_ACCEPTANCE_CEILING:
        reasons.append(f"false_acceptance_rate_above_ceiling({far:.3f}>{JUDGE_FALSE_ACCEPTANCE_CEILING})")
    if bool(drift_payload.get("drift_detected")) and not reasons:
        reasons.append("explicit_judge_drift_flag")
    passed = len(reasons) == 0
    return {"passed": passed, "tampered": tampered, "priority": "P0" if tampered else ("P1" if not passed else "P2"), "reasons": reasons}

def collect_judge_and_aux_drift_findings(
    queue_upsert_fn: Callable[..., Any], *, judge_drift_path: Path | None = None, expected_rubric_path: Path | None = None,
    speaker_drift_path: Path | None = None, aux_alert_paths: Sequence[tuple[str, Path]] = (), cutoff_utc: str | None = None, now_utc: str | None = None,
) -> dict[str, Any]:
    now_str = normalize_iso_z(now_utc) or utc_now_iso()
    upserted_ids: list[str] = []
    tamper_detected = False

    if judge_drift_path is not None and Path(judge_drift_path).is_file():
        try:
            payload = json.loads(Path(judge_drift_path).read_text(encoding="utf-8"))
        except ValueError:
            payload = {}
        verdict = verify_judge_drift_receipt(payload, expected_rubric_path=expected_rubric_path)
        if not verdict["passed"]:
            tamper_detected = bool(verdict["tampered"])
            seen_ts = normalize_iso_z(payload.get("evaluated_at_utc") or payload.get("timestamp")) or now_str
            row = queue_upsert_fn(
                source_surface="ide_judge_drift", failed_gate_signature="judge_receipt_tamper" if tamper_detected else "judge_calibration_drift",
                root_cause_bucket="external_judge_rubric_v2_drift", track="TRACK_2_CODE_FIX" if tamper_detected else "TRACK_1_CALIBRATION",
                priority=verdict["priority"],
                title="LLM-as-a-Judge Receipt Tamper or Rubric Drift" if tamper_detected else "LLM-as-a-Judge Human Calibration Drift",
                summary="; ".join(verdict["reasons"]),
                recommended_action="Re-run blind Studio calibration under external_judge_rubric_v2.json and seal fresh drift receipt.",
                occurrence_count=len(verdict["reasons"]), sample_ids=[str(payload.get("run_id") or "ide_judge_drift_latest")],
                metadata={"reasons": verdict["reasons"], "tampered": tamper_detected}, last_seen_utc=seen_ts, cutoff_utc=cutoff_utc,
            )
            if isinstance(row, Mapping) and row.get("finding_id"):
                upserted_ids.append(str(row["finding_id"]))

    alerts = list(aux_alert_paths) + ([("speaker_bank_drift", Path(speaker_drift_path))] if speaker_drift_path else [])
    for surface_name, alert_file in alerts:
        if not Path(alert_file).is_file():
            continue
        try:
            doc = json.loads(Path(alert_file).read_text(encoding="utf-8"))
        except ValueError:
            continue
        if not (bool(doc.get("alert_active")) or str(doc.get("status") or "").upper() in ("FAIL", "DRIFT_ALERT")):
            continue
        seen_ts = normalize_iso_z(doc.get("updated_at_utc") or doc.get("timestamp")) or now_str
        row = queue_upsert_fn(
            source_surface=surface_name, failed_gate_signature=str(doc.get("reason_code") or f"{surface_name}_active"),
            root_cause_bucket=f"{surface_name}_collision_or_erosion", track="TRACK_1_CALIBRATION", priority=str(doc.get("priority") or "P1"),
            title=f"Active {surface_name.replace('_', ' ').title()} Alert", summary=str(doc.get("summary") or f"{surface_name} reported alert_active=true."),
            recommended_action=f"Inspect {Path(alert_file).name} and recalibrate embeddings or thresholds.",
            occurrence_count=max(1, int(doc.get("collision_count") or doc.get("violation_count") or 1)),
            sample_ids=[str(doc.get("alert_id") or Path(alert_file).stem)], metadata={"alert_path": str(alert_file)}, last_seen_utc=seen_ts, cutoff_utc=cutoff_utc,
        )
        if isinstance(row, Mapping) and row.get("finding_id"):
            upserted_ids.append(str(row["finding_id"]))
    return {"upserted_finding_ids": upserted_ids, "tamper_detected": tamper_detected}

def _classify_harvest_priority(cand: Mapping[str, Any]) -> tuple[int, str] | None:
    if cand.get("deterministic_passed") is not None and cand.get("judge_passed") is not None and bool(cand["deterministic_passed"]) != bool(cand["judge_passed"]):
        return 0, "deterministic_vs_judge_disagreement"
    metrics = cand.get("metrics") if isinstance(cand.get("metrics"), Mapping) else {}
    grnd_raw = cand.get("groundedness", metrics.get("groundedness"))
    if grnd_raw is not None and BORDERLINE_GROUNDEDNESS_MIN <= float(grnd_raw) < BORDERLINE_GROUNDEDNESS_MAX:
        return 1, "borderline_groundedness"
    return None

def _load_existing_day_harvest_state(target_path: Path, day_str: str) -> tuple[set[str], set[str], int]:
    existing_ids, existing_day_topics, existing_day_count = set(), set(), 0
    if not target_path.is_file():
        return existing_ids, existing_day_topics, 0
    for raw in target_path.read_text(encoding="utf-8").splitlines():
        if not raw.strip():
            continue
        try:
            obj = json.loads(raw)
        except ValueError:
            continue
        if obj.get("case_id") or obj.get("query_id"):
            existing_ids.add(str(obj.get("case_id") or obj.get("query_id")))
        if str(obj.get("harvest_utc_day") or "") == day_str:
            existing_day_count += 1
            existing_day_topics.add(str(obj.get("topic_family") or ""))
    return existing_ids, existing_day_topics, existing_day_count

def _build_harvest_packet(cid: str, day_str: str, reason_tag: str, topic: str, cand: Mapping[str, Any], sanitizer_fn: Callable[[str], str] | None) -> dict[str, Any]:
    prompt_str = str(cand.get("prompt_text") or cand.get("query_text") or cand.get("query") or "")
    excerpts = [
        {"source": scrub_text_for_studio(str(ex.get("source") or "Source"), sanitizer_fn), "date": str(ex.get("date") or ""), "excerpt": scrub_text_for_studio(str(ex.get("excerpt") or ex.get("text") or ""), sanitizer_fn)}
        for ex in (cand.get("source_evidence_excerpts") or [])
        if isinstance(ex, Mapping) and not contains_sensitive_or_c19_trap(str(ex.get("excerpt") or ex.get("text") or ""))
    ]
    pkt = {
        "case_id": cid, "harvest_utc_day": day_str, "harvest_reason": reason_tag, "topic_family": topic,
        "surface": str(cand.get("surface") or cand.get("pipeline") or "decision_intelligence"),
        "prompt_text": scrub_text_for_studio(prompt_str, sanitizer_fn),
        "output_text": scrub_text_for_studio(str(cand.get("output_text") or cand.get("response_text") or cand.get("core_answer_text") or ""), sanitizer_fn),
        "source_evidence_excerpts": excerpts,
    }
    for bad_key in _STRIP_HARVEST_KEYS:
        pkt.pop(bad_key, None)
    return pkt

def _append_ranked_packets(
    ranked: list[tuple[int, str, str, Mapping[str, Any]]], target_path: Path, day_str: str, daily_cap: int,
    sanitizer_fn: Callable[[str], str] | None, *, id_key: str = "case_id",
) -> tuple[list[dict[str, Any]], int]:
    target_path.parent.mkdir(parents=True, exist_ok=True)
    with exclusive_sentinel_lock(default_mutex_path(target_path)):
        existing_ids, existing_day_topics, existing_day_count = _load_existing_day_harvest_state(target_path, day_str)
        remaining = max(0, int(daily_cap) - existing_day_count)
        harvested: list[dict[str, Any]] = []
        for _, reason_tag, cid, cand in ranked:
            if len(harvested) >= remaining:
                break
            prompt_str = str(cand.get("prompt_text") or cand.get("query_text") or cand.get("query") or "")
            topic = str(cand.get("topic_family") or cand.get("topic_id") or "").strip().lower() or "_".join(sorted(set(_WORD_RE.findall(prompt_str.lower())))[:5]) or "general"
            if cid in existing_ids or topic in existing_day_topics:
                continue
            pkt = _build_harvest_packet(cid, day_str, reason_tag, topic, cand, sanitizer_fn)
            if id_key == "query_id":
                pkt.update({"query_id": cid, "query_text": pkt["prompt_text"], "target_studio": "qrels_4up"})
            harvested.append(pkt)
            existing_ids.add(cid)
            existing_day_topics.add(topic)
        if harvested:
            with target_path.open("a", encoding="utf-8") as fh:
                fh.write("".join(json.dumps(p, sort_keys=True, ensure_ascii=False) + "\n" for p in harvested))
                fh.flush()
        return harvested, existing_day_count + len(harvested)

def harvest_borderline_candidates(
    candidates: Sequence[Mapping[str, Any]], queue_jsonl_path: Path, *,
    daily_cap: int = DAILY_BORDERLINE_HARVEST_CAP, utc_day: str | None = None, sanitizer_fn: Callable[[str], str] | None = None,
) -> dict[str, Any]:
    day_str = str(utc_day or utc_now_iso()[:10])
    ranked: list[tuple[int, str, str, Mapping[str, Any]]] = []
    blocked = 0
    for idx, cand in enumerate(candidates):
        cls = _classify_harvest_priority(cand)
        if cls is None:
            continue
        raw_p = str(cand.get("prompt_text") or cand.get("query_text") or "")
        raw_o = str(cand.get("output_text") or cand.get("response_text") or cand.get("core_answer_text") or "")
        if contains_sensitive_or_c19_trap(raw_p) or contains_sensitive_or_c19_trap(raw_o):
            blocked += 1
            continue
        ranked.append((cls[0], cls[1], str(cand.get("case_id") or cand.get("answer_id") or cand.get("run_id") or f"harv-{day_str}-{idx:03d}"), cand))
    ranked.sort(key=lambda item: (item[0], item[2]))
    target = Path(queue_jsonl_path).resolve()
    harvested, total_day = _append_ranked_packets(ranked, target, day_str, daily_cap, sanitizer_fn)
    return {"utc_day": day_str, "daily_cap": int(daily_cap), "harvested_count": len(harvested), "total_day_count": total_day, "blocked_sensitive_count": blocked, "harvested_case_ids": [p["case_id"] for p in harvested], "queue_path": str(target)}

def harvest_failed_retrieval_queries(
    candidates: Sequence[Mapping[str, Any]], qrels_staging_jsonl_path: Path, *,
    daily_cap: int = 5, utc_day: str | None = None, sanitizer_fn: Callable[[str], str] | None = None,
) -> dict[str, Any]:
    """Loop 1 (Flywheel -> QRELS Studio): stage failed/zero-hit search queries for 3-2-1-0 human QRELS labeling."""
    day_str = str(utc_day or utc_now_iso()[:10])
    ranked: list[tuple[int, str, str, Mapping[str, Any]]] = []
    blocked = 0
    for idx, cand in enumerate(candidates):
        q_txt = str(cand.get("query_text") or cand.get("query") or cand.get("prompt_text") or "").strip()
        if not q_txt:
            continue
        if contains_sensitive_or_c19_trap(q_txt) or contains_sensitive_or_c19_trap(str(cand.get("output_text") or "")):
            blocked += 1
            continue
        gates = cand.get("gates") if isinstance(cand.get("gates"), Mapping) else {}
        reasons = cand.get("friction_reasons") if isinstance(cand.get("friction_reasons"), Sequence) else ()
        is_zero_hit = any(r in ("zero_hit_query", "zero_hit_valid_query") for r in [str(x) for x in reasons]) or cand.get("total_results") == 0 or cand.get("zero_hit_valid_query") is True
        is_ret_fail = str(cand.get("status") or "").upper() == "FAIL" or (cand.get("passed") is False and any(k in gates and not gates[k] for k in ("citation_durability", "groundedness", "ndcg_at_10", "recall_at_10")))
        if not (is_zero_hit or is_ret_fail or cand.get("retrieval_failed") is True):
            continue
        qid = str(cand.get("query_id") or cand.get("case_id") or cand.get("evaluation_id") or cand.get("answer_id") or f"qrel-harv-{day_str}-{idx:03d}")
        ranked.append((0 if is_zero_hit else 1, "zero_hit_search" if is_zero_hit else "failed_retrieval_gate", qid, cand))
    ranked.sort(key=lambda item: (item[0], item[2]))
    target = Path(qrels_staging_jsonl_path).resolve()
    harvested, total_day = _append_ranked_packets(ranked, target, day_str, daily_cap, sanitizer_fn, id_key="query_id")
    return {"utc_day": day_str, "daily_cap": int(daily_cap), "harvested_count": len(harvested), "total_day_count": total_day, "blocked_sensitive_count": blocked, "harvested_query_ids": [p["query_id"] for p in harvested], "queue_path": str(target)}

def harvest_judge_disagreement_candidates(
    candidates: Sequence[Mapping[str, Any]], judge_staging_jsonl_path: Path, *,
    daily_cap: int = DAILY_BORDERLINE_HARVEST_CAP, utc_day: str | None = None, sanitizer_fn: Callable[[str], str] | None = None,
) -> dict[str, Any]:
    """Loop 2 (Flywheel -> Judge Calibration Studio): stage deterministic-vs-Judge disagreements for 6-check calibration."""
    disagreements = [
        c for c in candidates
        if (c.get("deterministic_passed") is not None and c.get("judge_passed") is not None and bool(c["deterministic_passed"]) != bool(c["judge_passed"]))
        or bool(c.get("judge_disagreement"))
    ]
    res = harvest_borderline_candidates(disagreements or candidates, judge_staging_jsonl_path, daily_cap=daily_cap, utc_day=utc_day, sanitizer_fn=sanitizer_fn)
    res["target_studio"] = "judge_v3_6check"
    return res
