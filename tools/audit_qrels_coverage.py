#!/usr/bin/env python3
"""Fail-Closed QRELS Coverage, Zero-Leakage, 0-3 Grade & Hash-Bound Kappa Gate (DIE Parity)."""

from __future__ import annotations

import argparse
import json
import os
import sys
from collections import Counter
from pathlib import Path
from typing import Any, Mapping, Sequence

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))
from infrastructure.config.core_governance_paths import core_governance_mcp_dir  # noqa: E402

from apps_eval.qrels.qrels_calibration_stats import (  # noqa: E402
    calculate_one_sided_upper_error_bound,
    compute_cohens_kappa,
    compute_kappa_receipt_hashes,
    compute_quadratic_weighted_kappa,
    verify_kappa_calibration_receipt,
)
from apps_eval.qrels.trec_pooling import validate_zero_leakage_partitions  # noqa: E402


def _is_interim_collection_receipt(receipt: Any, min_total_human_labels: int) -> bool:
    if not isinstance(receipt, Mapping) or min_total_human_labels != 0:
        return False
    return (
        receipt.get("collection_status") == "IN_PROGRESS_HUMAN_LABELING"
        and int(receipt.get("remaining_passage_labels_to_collect", 0)) > 0
    )


def _audit_interim_kappa_receipt(gt_data: Mapping[str, Any], receipt: Mapping[str, Any]) -> dict[str, Any]:
    human = [int(x) for x in (receipt.get("human_gold_grades") or ())]
    grader = [int(x) for x in (receipt.get("blind_grader_grades") or ())]
    total_labels = int(receipt.get("total_human_passage_labels", len(human)))
    if len(human) != len(grader) or float(receipt.get("external_api_cost_usd", 0.0)) > 0.0:
        return {
            "is_valid": False,
            "reason": "interim_receipt_invalid_lengths_or_cost",
            "collection_status": "IN_PROGRESS_HUMAN_LABELING",
            "anchor_passages_evaluated": len(human),
            "total_human_passage_labels": total_labels,
            "cohens_kappa": 0.0,
            "quadratic_weighted_kappa": 0.0,
            "kappa_ci95_low": 0.0,
            "kappa_ci95_high": 0.0,
        }
    ck = compute_cohens_kappa(human, grader) if human else 0.0
    qwk = compute_quadratic_weighted_kappa(human, grader) if human else 0.0
    eq_sha, exp_art_sha = compute_kappa_receipt_hashes(
        gt_data.get("evaluated_queries") or [], human, grader, ck, qwk
    )
    hashes_ok = receipt.get("evaluated_queries_sha256") == eq_sha and receipt.get("artifact_sha256") == exp_art_sha
    return {
        "is_valid": hashes_ok,
        "reason": "verified_in_progress_human_collection" if hashes_ok else "hash_tamper_detected",
        "collection_status": "IN_PROGRESS_HUMAN_LABELING",
        "anchor_passages_evaluated": len(human),
        "total_human_passage_labels": total_labels,
        "cohens_kappa": ck,
        "quadratic_weighted_kappa": qwk,
        "kappa_ci95_low": 0.0,
        "kappa_ci95_high": 0.0,
        "evaluated_queries_sha256": eq_sha,
        "artifact_sha256": exp_art_sha,
    }


def _verify_interim_or_final_kappa_receipt(
    gt_data: Mapping[str, Any],
    *,
    min_holdout_passages: int,
    min_total_human_labels: int,
    kappa_floor: float,
    ci95_lower_floor: float,
    expected_grader_sha256: str | None,
) -> dict[str, Any]:
    receipt = gt_data.get("kappa_calibration_receipt")
    if _is_interim_collection_receipt(receipt, min_total_human_labels):
        return _audit_interim_kappa_receipt(gt_data, receipt)  # type: ignore[arg-type]
    return verify_kappa_calibration_receipt(
        gt_data,
        min_anchor_passages=min_holdout_passages,
        min_total_human_labels=min_total_human_labels,
        kappa_floor=kappa_floor,
        ci95_lower_floor=ci95_lower_floor,
        expected_grader_sha256=expected_grader_sha256,
    )

_SYNTHETIC_PREFIXES = ("expert_pos_", "outside_pool_sample_", "synthetic_stub_")


def _extract_grade(cand: Mapping[str, Any]) -> int:
    if "grade" in cand and cand["grade"] is not None:
        return int(cand["grade"])
    mdl = cand.get("multi_dimensional_label") or {}
    ev = mdl.get("evidence_relevance") or {}
    if "grade" in ev:
        return int(ev["grade"])
    return int(cand.get("relevance_grade", 0))


def _scan_judged_candidates(evaluated_queries: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    grade_counts: dict[int, int] = {0: 0, 1: 0, 2: 0, 3: 0}
    total_candidates = 0
    unanswerable_queries = 0
    has_synthetic_ids = False
    for q in evaluated_queries:
        if not q.get("answerable", True):
            unanswerable_queries += 1
        for c in q.get("judged_candidates") or []:
            total_candidates += 1
            g = _extract_grade(c)
            grade_counts[g] = grade_counts.get(g, 0) + 1
            rec_id = str(c.get("record_id") or "")
            if rec_id.startswith(_SYNTHETIC_PREFIXES):
                has_synthetic_ids = True
    return {
        "total_candidates": total_candidates,
        "unanswerable_queries": unanswerable_queries,
        "grade_counts": grade_counts,
        "has_synthetic_ids": has_synthetic_ids,
    }


def _resolve_core_gov_mcp() -> Path:
    return Path(
        os.environ.get("CORE_GOVERNANCE_MCP_DIR")
        or (core_governance_mcp_dir())
    )


CORE_GOV_MCP = _resolve_core_gov_mcp()
DEFAULT_CROSS_PANEL_CEILING = 0.60
DEFAULT_MAX_RECORD_REUSE = 3


def _ensure_core_gov_on_path() -> Path:
    mcp_dir = _resolve_core_gov_mcp()
    mcp_str = str(mcp_dir)
    if sys.path[:1] != [mcp_str]:
        if mcp_str in sys.path:
            sys.path.remove(mcp_str)
        sys.path.insert(0, mcp_str)
    return mcp_dir


def _is_exempt_target_slot(item: Mapping[str, Any], rid: str, exempt_targets: bool) -> bool:
    if not exempt_targets or not bool(item.get("answerable", True)):
        return False
    target_rid = str(item.get("target_record_id") or "").strip()
    return bool(target_rid and rid == target_rid)


def _extract_non_exempt_panel_rows(
    queue: Sequence[Mapping[str, Any]],
    *,
    exempt_targets: bool,
    split_fn: Any,
) -> list[tuple[str, str, str, bool, float]]:
    rows: list[tuple[str, str, str, bool, float]] = []
    for item in queue:
        qid = str(item.get("qrel_id") or item.get("query_id") or "")
        relaxed = float(item.get("cross_panel_ceiling_relaxed_to") or 0.0)
        for c in item.get("candidates") or ():
            rid = str(c.get("record_id") or "")
            if _is_exempt_target_slot(item, rid, exempt_targets):
                continue
            core, _ = split_fn(str(c.get("core_statement") or ""))
            graded = c.get("relevance_label") not in (None, "")
            rows.append((qid, rid, core, graded, relaxed))
    return rows


def _prior_near_copy_matches(
    qid: str,
    core: str,
    graded: bool,
    relaxed: float,
    seen: Sequence[tuple[str, str, str, bool, float]],
    ceiling: float,
    jaccard_fn: Any,
) -> list[tuple[str, str, float, float]]:
    matches: list[tuple[str, str, float, float]] = []
    for prev_q, prev_r, prev_c, prev_g, prev_x in seen:
        if prev_q == qid or (graded and prev_g):
            continue
        eff = max(ceiling, relaxed, prev_x)
        sim = jaccard_fn(core, prev_c)
        if sim > eff + 1e-9:
            matches.append((prev_q, prev_r, sim, eff))
    return matches


def audit_cross_panel_repeats(
    queue: Sequence[Mapping[str, Any]],
    *,
    ceiling: float = DEFAULT_CROSS_PANEL_CEILING,
    max_record_reuse: int = DEFAULT_MAX_RECORD_REUSE,
    exempt_targets: bool = True,
) -> dict[str, Any]:
    """Count near-copy non-target passage appearances exceeding `max_record_reuse` across panels.

    Pairs where both passages already carry a human grade are exempt (already paid for). Answerable
    `target_record_id` slots are exempt when `exempt_targets=True`. A panel recording
    `cross_panel_ceiling_relaxed_to` is judged at that bounded, reported ceiling.
    """
    _ensure_core_gov_on_path()
    from qrels_rigor_engine import content_jaccard, split_core_and_footer  # noqa: E402

    rows = _extract_non_exempt_panel_rows(queue, exempt_targets=exempt_targets, split_fn=split_core_and_footer)
    seen: list[tuple[str, str, str, bool, float]] = []
    violations: list[dict[str, Any]] = []
    for qid, rid, core, graded, relaxed in rows:
        matches = _prior_near_copy_matches(qid, core, graded, relaxed, seen, ceiling, content_jaccard)
        seen.append((qid, rid, core, graded, relaxed))
        if len(matches) + 1 > max_record_reuse:
            first_q, first_r, sim, eff = matches[0]
            violations.append({
                "a": f"{first_q}:{first_r}",
                "b": f"{qid}:{rid}",
                "appearances": len(matches) + 1,
                "max_record_reuse": max_record_reuse,
                "jaccard": round(sim, 3),
                "ceiling": eff,
            })
    return {
        "ceiling": ceiling,
        "max_record_reuse": max_record_reuse,
        "exempt_targets": exempt_targets,
        "passages_checked": len(rows),
        "cross_panel_near_duplicate_pairs": len(violations),
        "sample_pairs": violations[:5],
    }


def assert_single_surface_queue(
    queue: Sequence[Mapping[str, Any]],
    expected_surface: str = "resume_graph_engine",
) -> dict[str, Any]:
    """Fail-closed surface guard ensuring a single-surface QRELS queue has 0 off-surface items."""
    target_surface = str(expected_surface or "").strip()
    if not target_surface:
        raise ValueError("expected_surface must be a non-empty string.")
    if not isinstance(queue, Sequence) or isinstance(queue, (str, bytes)) or len(queue) == 0:
        raise ValueError("QRELS_EMPTY_QUEUE: single-surface queue must be a non-empty sequence.")
    surface_counts: Counter[str] = Counter()
    offending: list[dict[str, str]] = []
    for idx, item in enumerate(queue):
        if not isinstance(item, Mapping):
            raise ValueError(f"QRELS_INVALID_QUEUE_ITEM: index {idx} is not a mapping.")
        qid = str(item.get("query_id") or item.get("qrel_id") or f"index_{idx}")
        surf = str(item.get("surface") or "").strip()
        surface_counts[surf or "<missing>"] += 1
        if surf != target_surface:
            offending.append({"query_id": qid, "surface": surf or "<missing>"})
    if offending:
        raise ValueError(
            f"QRELS_SURFACE_CONTAMINATION: expected 100% surface={target_surface!r}, "
            f"found {len(offending)} off-surface queries (counts={dict(surface_counts)}): {offending[:10]}"
        )
    return {
        "expected_surface": target_surface,
        "total_queries": len(queue),
        "surface_counts": dict(surface_counts),
        "offending_queries": [],
        "is_isolated": True,
    }


def _infer_expected_queue_surface(queue_path: Path, explicit_surface: str | None) -> str | None:
    if explicit_surface is not None and str(explicit_surface).strip():
        return str(explicit_surface).strip()
    qname = queue_path.name.lower()
    if qname.startswith("resume_"):
        return "resume_graph_engine"
    if qname.startswith("outreach_"):
        return "outreach_engine"
    return None


def audit_family_repeats(
    queue: Sequence[Mapping[str, Any]],
    *,
    max_per_family: int = DEFAULT_MAX_RECORD_REUSE,
    exempt_targets: bool = True,
) -> dict[str, Any]:
    """Count non-target outcome-and-evidence families exceeding `max_per_family`, ignoring graded-only slots."""
    _ensure_core_gov_on_path()
    from qrels_rigor_engine import passage_family_key  # noqa: E402

    families: dict[str, list[tuple[str, bool]]] = {}
    for item in queue:
        qid = str(item.get("qrel_id") or item.get("query_id") or "")
        for c in item.get("candidates") or ():
            rid = str(c.get("record_id") or "")
            if _is_exempt_target_slot(item, rid, exempt_targets):
                continue
            fam = passage_family_key(str(c.get("core_statement") or ""))
            if fam:
                graded = c.get("relevance_label") not in (None, "")
                families.setdefault(fam, []).append((qid, graded))
    over = []
    for fam, members in families.items():
        ungraded = [m for m in members if not m[1]]
        if len(members) > max_per_family and ungraded:
            over.append({"family": fam[:80], "count": len(members), "ungraded": len(ungraded)})
    return {
        "max_per_family": max_per_family,
        "exempt_targets": exempt_targets,
        "families": len(families),
        "families_over_cap": len(over),
        "sample": over[:5],
    }


def audit_qrels_coverage(
    partitions_path: Path,
    ground_truth_path: Path,
    candidate_pool_path: Path,
    *,
    receipt_output_path: Path | None = None,
    min_total_queries: int = 50,
    min_unanswerable_probes: int = 5,
    min_candidates_judged: int = 1000,
    kappa_floor: float = 0.80,
    min_total_human_labels: int = 0,
    min_holdout_passages: int = 20,
    ci95_lower_floor: float = 0.0,
    expected_grader_sha256: str | None = None,
    queue_path: Path | None = None,
    expected_queue_surface: str | None = None,
) -> dict[str, Any]:
    """Audit QRELS family leakage, 0-3 grade distribution, synthetic IDs, and SHA-256 Kappa receipt."""
    partitions_data = json.loads(partitions_path.read_text(encoding="utf-8"))
    gt_data = json.loads(ground_truth_path.read_text(encoding="utf-8"))
    pool_data = json.loads(candidate_pool_path.read_text(encoding="utf-8"))

    leakage = validate_zero_leakage_partitions(partitions_data)
    evaluated_queries = list(gt_data.get("evaluated_queries") or [])
    total_queries = len(evaluated_queries)
    scan = _scan_judged_candidates(evaluated_queries)
    grade_counts = scan["grade_counts"]
    denom = max(scan["total_candidates"], 1)
    kappa_audit = _verify_interim_or_final_kappa_receipt(
        gt_data,
        min_holdout_passages=min_holdout_passages,
        min_total_human_labels=min_total_human_labels,
        kappa_floor=kappa_floor,
        ci95_lower_floor=ci95_lower_floor,
        expected_grader_sha256=expected_grader_sha256,
    )

    dev_c = leakage["dev_topics_count"]
    cal_c = leakage["calibration_topics_count"]
    hold_c = leakage["final_holdout_topics_count"]
    dev_ub = calculate_one_sided_upper_error_bound(dev_c, 0.95)
    cal_ub = calculate_one_sided_upper_error_bound(cal_c, 0.95)
    hold_ub = calculate_one_sided_upper_error_bound(hold_c, 0.95)

    failures: list[str] = []
    cross_panel = None
    if queue_path is not None and queue_path.is_file():
        queue_data = json.loads(queue_path.read_text(encoding="utf-8"))
        cross_panel = audit_cross_panel_repeats(
            queue_data,
            max_record_reuse=DEFAULT_MAX_RECORD_REUSE,
            exempt_targets=True,
        )
        family = audit_family_repeats(
            queue_data,
            max_per_family=DEFAULT_MAX_RECORD_REUSE,
            exempt_targets=True,
        )
        cross_panel["family_repeat_audit"] = family
        eff_expected_surface = _infer_expected_queue_surface(queue_path, expected_queue_surface)
        if eff_expected_surface:
            try:
                cross_panel["surface_isolation"] = assert_single_surface_queue(
                    queue_data, expected_surface=eff_expected_surface
                )
            except ValueError as exc:
                failures.append(f"surface_isolation_violation:{exc}")
        _ensure_core_gov_on_path()
        from qrels_rigor_engine import verify_qrels_mutual_exclusivity  # noqa: E402

        try:
            me_audit = verify_qrels_mutual_exclusivity(
                queue_data,
                max_intra_panel_jaccard=0.28,
                max_cross_panel_passage_jaccard=DEFAULT_CROSS_PANEL_CEILING,
                max_record_reuse=DEFAULT_MAX_RECORD_REUSE,
                exempt_targets=True,
            )
            cross_panel["mutual_exclusivity"] = me_audit
        except ValueError as exc:
            failures.append(f"mutual_exclusivity_violation:{exc}")
        if family["families_over_cap"] > 0:
            failures.append(f"outcome_family_repeats:{family['families_over_cap']}")
        if cross_panel["cross_panel_near_duplicate_pairs"] > 0:
            failures.append(f"cross_panel_near_duplicate_passages:{cross_panel['cross_panel_near_duplicate_pairs']}")
    if leakage["has_leakage"]:
        failures.append("topic_or_query_partition_leakage")
    if scan["has_synthetic_ids"]:
        failures.append("synthetic_record_ids_detected")
    if total_queries < min_total_queries:
        failures.append(f"insufficient_queries:{total_queries}<{min_total_queries}")
    if scan["unanswerable_queries"] < min_unanswerable_probes:
        failures.append(f"insufficient_unanswerable_probes:{scan['unanswerable_queries']}<{min_unanswerable_probes}")
    if scan["total_candidates"] < min_candidates_judged:
        failures.append(f"insufficient_candidates:{scan['total_candidates']}<{min_candidates_judged}")
    if grade_counts.get(3, 0) <= 0:
        failures.append("missing_grade_3_authoritative")
    if grade_counts.get(1, 0) <= 0:
        failures.append("missing_grade_1_marginal")
    if not kappa_audit["is_valid"]:
        failures.append(f"kappa_receipt_invalid:{kappa_audit['reason']}")

    report: dict[str, Any] = {
        "audit_version": "3.0.0",
        "gate_status": "PASS" if not failures else "FAIL",
        "failures": failures,
        "corpus_digest": str(gt_data.get("corpus_digest") or pool_data.get("corpus_digest") or ""),
        "family_leakage_audit": leakage,
        "cross_panel_repeat_audit": cross_panel,
        "ground_truth_audit": {
            "total_queries": total_queries,
            "unanswerable_probes": scan["unanswerable_queries"],
            "total_candidates_judged": scan["total_candidates"],
            "has_synthetic_ids": scan["has_synthetic_ids"],
            "grade_distribution": {str(k): v for k, v in grade_counts.items()},
            "authoritative_grade_3_ratio": round(grade_counts.get(3, 0) / denom, 4),
            "relevant_grade_2_plus_ratio": round((grade_counts.get(3, 0) + grade_counts.get(2, 0)) / denom, 4),
            "marginal_grade_1_ratio": round(grade_counts.get(1, 0) / denom, 4),
            "irrelevant_grade_0_ratio": round(grade_counts.get(0, 0) / denom, 4),
        },
        "kappa_calibration_audit": kappa_audit,
        "statistical_uncertainty_quantification": {
            "dev_topic_clusters": dev_c,
            "calibration_topic_clusters": cal_c,
            "final_holdout_topic_clusters": hold_c,
            "dev_one_sided_95_upper_error_bound_pct": round(dev_ub * 100, 2),
            "calibration_one_sided_95_upper_error_bound_pct": round(cal_ub * 100, 2),
            "final_holdout_one_sided_95_upper_error_bound_pct": round(hold_ub * 100, 2),
        },
    }
    if receipt_output_path is not None:
        receipt_output_path.parent.mkdir(parents=True, exist_ok=True)
        receipt_output_path.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    return report


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Audit QRELS Coverage, Family Leakage, 0-3 Grades & Kappa Receipt")
    parser.add_argument("--partitions", type=Path, default=REPO_ROOT / "data/qrels/qrels_partitions.v1.json")
    parser.add_argument("--ground-truth", type=Path, default=REPO_ROOT / "data/qrels/qrels_independent_ground_truth.v1.json")
    parser.add_argument("--pool", "--candidate-pool", dest="pool", type=Path, default=REPO_ROOT / "data/qrels/qrels_authentic_candidate_pool.v1.json")
    parser.add_argument("--queue", type=Path, default=REPO_ROOT / "data/qrels/resume_hitl_qrels_queue.v1.json")
    parser.add_argument("--expected-surface", dest="expected_surface", type=str, default=None)
    parser.add_argument("--output", "--receipt", dest="receipt", type=Path, default=None)
    parser.add_argument("--min-queries", type=int, default=50)
    parser.add_argument("--min-candidates", type=int, default=1000)
    parser.add_argument("--strict-200", action="store_true", help="Enforce DIE 200-human-label, 60-holdout, CI95 >= 0.70, and frozen grader SHA-256")
    args = parser.parse_args(argv)
    expected_grader_sha = None
    if args.strict_200:
        from apps_eval.qrels.qrels_blind_grader import compute_grader_source_sha256

        expected_grader_sha = compute_grader_source_sha256()
    report = audit_qrels_coverage(
        args.partitions,
        args.ground_truth,
        args.pool,
        receipt_output_path=args.receipt,
        min_total_queries=args.min_queries,
        min_candidates_judged=args.min_candidates,
        min_total_human_labels=200 if args.strict_200 else 0,
        min_holdout_passages=60 if args.strict_200 else 20,
        ci95_lower_floor=0.70 if args.strict_200 else 0.0,
        expected_grader_sha256=expected_grader_sha,
        queue_path=args.queue,
        expected_queue_surface=args.expected_surface,
    )
    print(json.dumps(report, indent=2))
    return 0 if report["gate_status"] == "PASS" else 1


if __name__ == "__main__":
    raise SystemExit(main())
