#!/usr/bin/env python3
"""Fail-Closed QRELS Coverage, Zero-Leakage, 0-3 Grade & Hash-Bound Kappa Gate (DIE Parity)."""

from __future__ import annotations

import argparse
import json
import math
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
    compute_bootstrap_kappa_ci95,
    compute_cohens_kappa,
    compute_kappa_receipt_hashes,
    compute_quadratic_weighted_kappa,
    verify_kappa_calibration_receipt,
)
from apps_eval.qrels.trec_pooling import validate_zero_leakage_partitions  # noqa: E402


def _is_interim_collection_receipt(receipt: Any, min_total_human_labels: int) -> bool:
    if not isinstance(receipt, Mapping) or min_total_human_labels != 0:
        return False
    remaining = receipt.get("remaining_passage_labels_to_collect", 0)
    if isinstance(remaining, bool) or not isinstance(remaining, int):
        return False
    return receipt.get("collection_status") == "IN_PROGRESS_HUMAN_LABELING" and remaining > 0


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

LABEL_SHORTFALL_REASON = "insufficient_or_mismatched_anchor_grades"
LABEL_SHORTFALL_FAILURE = f"kappa_receipt_invalid:{LABEL_SHORTFALL_REASON}"
NOT_CHECKED_PREFIX = "not_checked:"
GATE_NOT_CHECKED = "NOT_CHECKED"
NOT_CHECKED_EXIT_CODE = 3
VALID_GRADES = (0, 1, 2, 3)
# Fewest anchors from which agreement below the floor is a defect instead of sampling noise. 20 is the
# anchor count at which the non-strict gate (`min_holdout_passages=20`) already issues an agreement
# verdict. From 20 anchors up, agreement is a failure when even the upper end of the deterministic 95%
# bootstrap interval of Cohen's kappa sits below the floor: more labels of the same quality cannot be
# expected to lift it. Every other below-floor reading is reported in `agreement_warning`.
MIN_ANCHORS_FOR_AGREEMENT_VERDICT = 20


def _parse_grade_list(raw: Any) -> tuple[list[int], bool]:
    """Return `(grades, well_formed)`; a grade is well formed only as a real integer (no bool, text or fraction)."""
    if raw is None:
        return [], True
    if not isinstance(raw, Sequence) or isinstance(raw, (str, bytes)):
        return [], False
    grades: list[int] = []
    for item in raw:
        if isinstance(item, bool) or not isinstance(item, int):
            return [], False
        grades.append(item)
    return grades, True


def _as_number(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value)


def _run_receipt_check_list(
    gt_data: Mapping[str, Any],
    *,
    kappa_floor: float,
    expected_grader_sha256: str | None,
    judge_agreement: bool,
) -> dict[str, Any]:
    """Run every receipt condition that does not need the full label count.

    The receipt verifier returns `insufficient_or_mismatched_anchor_grades` before it reaches any other
    condition, so a short pool used to hide them. This list is evaluated on whatever anchors exist and never
    looks at the required counts; `audit_qrels_coverage` classifies the shortfall only after it has run.

    `judge_agreement=False` (an interim in-progress receipt under the non-strict gate) reports low agreement
    as a warning only, because that gate explicitly defers the agreement verdict.
    """
    out: dict[str, Any] = {
        "receipt_present": False,
        "grades_well_formed": False,
        "failures": [],
        "agreement_warning": None,
        "anchors_have": 0,
        "labels_claimed": 0,
        "labels_have": 0,
        "cohens_kappa": 0.0,
        "quadratic_weighted_kappa": 0.0,
        "checks_run": [],
    }
    failures: list[str] = out["failures"]
    raw = gt_data.get("kappa_calibration_receipt")
    if not isinstance(raw, Mapping):
        return out
    receipt: Mapping[str, Any] = raw
    out["receipt_present"] = True

    human, human_ok = _parse_grade_list(receipt.get("human_gold_grades"))
    grader, grader_ok = _parse_grade_list(receipt.get("blind_grader_grades"))
    out["checks_run"].append("anchor_grades_are_integers")
    out["grades_well_formed"] = human_ok and grader_ok
    if not out["grades_well_formed"]:
        failures.append("kappa_receipt_anchor_grades_not_integers")
    out["anchors_have"] = len(human)

    out["checks_run"].append("anchor_grades_in_0_to_3")
    bad_human = sum(1 for g in human if g not in VALID_GRADES)
    bad_grader = sum(1 for g in grader if g not in VALID_GRADES)
    if bad_human or bad_grader:
        failures.append(f"kappa_receipt_grade_out_of_range:human={bad_human},grader={bad_grader}")

    out["checks_run"].append("anchor_grade_lengths_match")
    lengths_match = len(human) == len(grader)
    if out["grades_well_formed"] and not lengths_match:
        failures.append(f"kappa_receipt_anchor_grade_length_mismatch:{len(human)}!={len(grader)}")

    # Both producers write the total as the anchors plus, when a 70/30 split is recorded, the calibration share.
    out["checks_run"].append("label_total_matches_anchor_count")
    claimed_raw = receipt.get("total_human_passage_labels", len(human))
    split_raw = receipt.get("calibration_70pct_passages", 0)
    claimed_ok = isinstance(claimed_raw, int) and not isinstance(claimed_raw, bool) and claimed_raw >= 0
    split_ok = isinstance(split_raw, int) and not isinstance(split_raw, bool) and split_raw >= 0
    countable = len(human) + (split_raw if split_ok else 0)
    out["labels_claimed"] = claimed_raw if claimed_ok else 0
    if not claimed_ok or not split_ok:
        failures.append("kappa_receipt_label_total_not_a_count")
        out["labels_have"] = len(human)
    elif claimed_raw != countable:
        failures.append(f"kappa_receipt_label_total_mismatch:{claimed_raw}!={countable}")
        # Only the labels the receipt can account for are counted toward the requirement.
        out["labels_have"] = min(claimed_raw, countable)
    else:
        out["labels_have"] = claimed_raw

    out["checks_run"].append("zero_external_api_cost")
    cost = _as_number(receipt.get("external_api_cost_usd", 0.0))
    # Zero is the only accepted cost: a negative number or one that is not a number at all (NaN, infinity) is not zero.
    if cost is None or not math.isfinite(cost) or cost != 0.0:
        failures.append("kappa_receipt_nonzero_external_api_cost")

    out["checks_run"].append("grader_source_sha256")
    if expected_grader_sha256 is not None and str(receipt.get("grader_source_sha256") or "") != expected_grader_sha256:
        failures.append("kappa_receipt_grader_source_sha256_mismatch")

    # The judged-query digest needs no anchors at all, so it is verified even on an empty anchor list.
    out["checks_run"].append("evaluated_queries_sha256")
    evaluated_queries = gt_data.get("evaluated_queries") or []
    eq_sha, _ = compute_kappa_receipt_hashes(evaluated_queries, [], [], 0.0, 0.0)
    hash_tampered = receipt.get("evaluated_queries_sha256") != eq_sha

    comparable = out["grades_well_formed"] and lengths_match
    if comparable:
        ck = compute_cohens_kappa(human, grader) if human else 0.0
        qwk = compute_quadratic_weighted_kappa(human, grader) if human else 0.0
        out["cohens_kappa"], out["quadratic_weighted_kappa"] = ck, qwk
        out["checks_run"].append("artifact_sha256")
        _, art_sha = compute_kappa_receipt_hashes(evaluated_queries, human, grader, ck, qwk)
        hash_tampered = hash_tampered or receipt.get("artifact_sha256") != art_sha

        out["checks_run"].append("recorded_agreement_matches_recomputed")
        rec_ck = _as_number(receipt.get("cohens_kappa", 0.0))
        rec_qwk = _as_number(receipt.get("quadratic_weighted_kappa", 0.0))
        if rec_ck is None or rec_qwk is None or abs(rec_ck - ck) > 1e-4 or abs(rec_qwk - qwk) > 1e-4:
            failures.append(
                f"kappa_receipt_recorded_agreement_mismatch:recorded={receipt.get('cohens_kappa')}/"
                f"{receipt.get('quadratic_weighted_kappa')},recomputed={ck}/{qwk}"
            )

        out["checks_run"].append("agreement_on_existing_anchors")
        if human and not (bad_human or bad_grader) and (ck < kappa_floor or qwk < kappa_floor):
            _, ci_high = compute_bootstrap_kappa_ci95(human, grader, n_boot=500, seed=42)
            warning = {
                "anchors": len(human),
                "min_anchors_for_verdict": MIN_ANCHORS_FOR_AGREEMENT_VERDICT,
                "cohens_kappa": ck,
                "quadratic_weighted_kappa": qwk,
                "kappa_ci95_high": ci_high,
                "kappa_floor": kappa_floor,
            }
            decisive = len(human) >= MIN_ANCHORS_FOR_AGREEMENT_VERDICT and ci_high < kappa_floor
            if decisive and judge_agreement:
                failures.append(
                    f"kappa_receipt_agreement_below_floor:kappa={ck},qwk={qwk},ci95_high={ci_high},anchors={len(human)}"
                )
            else:
                if not judge_agreement:
                    warning["reason"] = "interim_collection_defers_the_agreement_verdict"
                elif len(human) < MIN_ANCHORS_FOR_AGREEMENT_VERDICT:
                    warning["reason"] = "too_few_anchors_for_a_verdict"
                else:
                    warning["reason"] = "within_sampling_noise_of_the_floor"
                out["agreement_warning"] = warning
    if hash_tampered:
        failures.append("kappa_receipt_hash_tamper_detected")
    return out


def _invalid_kappa_block(reason: str, checks: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "is_valid": False,
        "reason": reason,
        "anchor_passages_evaluated": int(checks.get("anchors_have") or 0),
        "total_human_passage_labels": int(checks.get("labels_have") or 0),
        "cohens_kappa": 0.0,
        "quadratic_weighted_kappa": 0.0,
        "kappa_ci95_low": 0.0,
        "kappa_ci95_high": 0.0,
    }


def _missing_input(name: str, path: Path, reason: str = "file_missing") -> dict[str, str]:
    return {"input": name, "path": str(path), "reason": reason}


def _not_checked_report(missing_inputs: list[dict[str, str]]) -> dict[str, Any]:
    """Report for a run whose required inputs are absent: nothing was audited, so nothing passes or fails."""
    return {
        "audit_version": "3.1.0",
        "gate_status": GATE_NOT_CHECKED,
        "failures": [f"{NOT_CHECKED_PREFIX}missing_input:{m['input']}" for m in missing_inputs],
        "missing_inputs": missing_inputs,
        "not_checked": [m["input"] for m in missing_inputs],
        "corpus_digest": "",
        "family_leakage_audit": None,
        "cross_panel_repeat_audit": None,
        "queue_checks": {"status": GATE_NOT_CHECKED, "reason": "required_inputs_missing"},
        "ground_truth_audit": None,
        "kappa_calibration_audit": _invalid_kappa_block("not_checked_missing_input", {}),
        "label_gap": {
            "is_label_shortfall": False,
            "is_only_failure": False,
            "labels_have": 0,
            "labels_need": 0,
            "anchors_have": 0,
            "anchors_need": 0,
            "label_dependent_failures": [],
            "other_failures": [],
            "agreement_warning": None,
        },
    }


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
    out_of_range = 0
    for q in evaluated_queries:
        if not q.get("answerable", True):
            unanswerable_queries += 1
        for c in q.get("judged_candidates") or []:
            total_candidates += 1
            g = _extract_grade(c)
            if g not in grade_counts:
                out_of_range += 1
                continue
            grade_counts[g] += 1
            rec_id = str(c.get("record_id") or "")
            if rec_id.startswith(_SYNTHETIC_PREFIXES):
                has_synthetic_ids = True
    return {
        "total_candidates": total_candidates,
        "unanswerable_queries": unanswerable_queries,
        "grade_counts": grade_counts,
        "has_synthetic_ids": has_synthetic_ids,
        "out_of_range_grades": out_of_range,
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


POOL_STALE_PREFIX = "candidate_pool_stale:"


def _query_record_pairs(rows: Any, *keys: str) -> set[tuple[str, str]]:
    """Every (query id, record id) listed under any of `keys`; a row that is not a mapping lists nothing."""
    return {
        (str(row.get("query_id") or ""), str(cand.get("record_id") or ""))
        for row in rows or ()
        if isinstance(row, Mapping)
        for key in keys
        for cand in row.get(key) or ()
        if isinstance(cand, Mapping)
    }


def audit_pool_coverage(
    pool_data: Any,
    *,
    evaluated_queries: Sequence[Mapping[str, Any]] = (),
    queue: Sequence[Mapping[str, Any]] = (),
) -> dict[str, Any]:
    """Tell whether the candidate pool on disk is the one the judged records and the label queue came from.

    The pool is a local, untracked file, so it can be older than the tracked files built from it. Records are
    compared instead of file digests, because rebuilding the same career graph changes its bytes. Judged records
    are copied from a question's `candidates`, so each one must be there. A queue page may also show a passage
    from `reserve_candidates`.
    """
    pool_queries = pool_data.get("queries") if isinstance(pool_data, Mapping) else None
    primary = _query_record_pairs(pool_queries, "candidates")
    pooled = primary | _query_record_pairs(pool_queries, "reserve_candidates")
    failures: list[str] = []
    report: dict[str, Any] = {"failures": failures, "pool_records": len(primary)}
    for name, wanted, available in (
        ("ground_truth_records", _query_record_pairs(evaluated_queries, "judged_candidates"), primary),
        ("queue_passages", _query_record_pairs(queue, "candidates"), pooled),
    ):
        missing = sorted(wanted - available)
        report[name] = {
            "checked": len(wanted),
            "missing": len(missing),
            "sample_missing": [f"{qid}:{rid}" for qid, rid in missing[:5]],
        }
        if missing:
            failures.append(f"{POOL_STALE_PREFIX}{name}_missing={len(missing)}/{len(wanted)}")
    return report


def _run_queue_checks(
    queue_path: Path | None,
    expected_queue_surface: str | None,
    pool_data: Any,
) -> tuple[dict[str, Any] | None, dict[str, Any], list[str], list[dict[str, str]]]:
    """Cross-panel, family, surface-isolation, mutual-exclusivity and pool-coverage checks over the label queue.

    Returns `(cross_panel, queue_checks, failures, missing_inputs)`. A queue the caller named but that is not
    on disk is `NOT_CHECKED` with a missing input; it never reads as a pass. `queue_path=None` is a caller that
    did not ask for queue checks, recorded as `NOT_REQUESTED`.
    """
    if queue_path is None:
        return None, {"status": "NOT_REQUESTED", "reason": "no_queue_path_supplied"}, [], []
    if not queue_path.is_file():
        missing = [_missing_input("queue", queue_path)]
        return None, {"status": GATE_NOT_CHECKED, "reason": "queue_file_missing", "path": str(queue_path)}, [], missing

    failures: list[str] = []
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
    ran = ["cross_panel_repeats", "family_repeats"]
    skipped: list[str] = []
    eff_expected_surface = _infer_expected_queue_surface(queue_path, expected_queue_surface)
    if eff_expected_surface:
        ran.append("surface_isolation")
        try:
            cross_panel["surface_isolation"] = assert_single_surface_queue(
                queue_data, expected_surface=eff_expected_surface
            )
        except ValueError as exc:
            failures.append(f"surface_isolation_violation:{exc}")
    else:
        # No surface could be named for this queue file, so isolation was not asserted; say so.
        skipped.append("surface_isolation")
        cross_panel["surface_isolation"] = {"status": GATE_NOT_CHECKED, "reason": "expected_surface_unknown"}
    _ensure_core_gov_on_path()
    from qrels_rigor_engine import verify_qrels_mutual_exclusivity  # noqa: E402

    ran.append("mutual_exclusivity")
    try:
        cross_panel["mutual_exclusivity"] = verify_qrels_mutual_exclusivity(
            queue_data,
            max_intra_panel_jaccard=0.28,
            max_cross_panel_passage_jaccard=DEFAULT_CROSS_PANEL_CEILING,
            max_record_reuse=DEFAULT_MAX_RECORD_REUSE,
            exempt_targets=True,
        )
    except ValueError as exc:
        failures.append(f"mutual_exclusivity_violation:{exc}")
    if family["families_over_cap"] > 0:
        failures.append(f"outcome_family_repeats:{family['families_over_cap']}")
    if cross_panel["cross_panel_near_duplicate_pairs"] > 0:
        failures.append(f"cross_panel_near_duplicate_passages:{cross_panel['cross_panel_near_duplicate_pairs']}")
    ran.append("pool_coverage")
    pool_coverage = audit_pool_coverage(pool_data, queue=queue_data)
    cross_panel["pool_coverage"] = pool_coverage["queue_passages"]
    failures.extend(pool_coverage["failures"])
    queue_checks = {"status": "CHECKED", "path": str(queue_path), "checks_run": ran, "checks_not_run": skipped}
    return cross_panel, queue_checks, failures, []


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
    """Audit QRELS family leakage, 0-3 grade distribution, synthetic IDs, and SHA-256 Kappa receipt.

    A pool that lacks a judged record, or a passage on the queue given in `queue_path`, fails as
    `candidate_pool_stale`: refresh it with `ops_scripts/build_qrels_benchmark.py --pools-only`.

    Order matters: every condition that does not need the full label count runs first (partitions, coverage,
    the whole receipt check list, the queue checks), and the label shortfall is classified last. `label_gap.
    is_only_failure` is therefore true only when the shortfall is the sole problem found.

    `gate_status` is `PASS`, `FAIL`, or `NOT_CHECKED` (a required input file is absent and nothing else
    failed). Absent inputs are listed in `missing_inputs` and as `not_checked:` entries in `failures`.
    """
    missing_inputs = [
        _missing_input(name, path)
        for name, path in (
            ("partitions", partitions_path),
            ("ground_truth", ground_truth_path),
            ("candidate_pool", candidate_pool_path),
        )
        if not path.is_file()
    ]
    if missing_inputs:
        report = _not_checked_report(missing_inputs)
        if receipt_output_path is not None:
            receipt_output_path.parent.mkdir(parents=True, exist_ok=True)
            receipt_output_path.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
        return report

    partitions_data = json.loads(partitions_path.read_text(encoding="utf-8"))
    gt_data = json.loads(ground_truth_path.read_text(encoding="utf-8"))
    pool_data = json.loads(candidate_pool_path.read_text(encoding="utf-8"))

    leakage = validate_zero_leakage_partitions(partitions_data)
    evaluated_queries = list(gt_data.get("evaluated_queries") or [])
    total_queries = len(evaluated_queries)
    scan = _scan_judged_candidates(evaluated_queries)
    grade_counts = scan["grade_counts"]
    denom = max(scan["total_candidates"], 1)

    dev_c = leakage["dev_topics_count"]
    cal_c = leakage["calibration_topics_count"]
    hold_c = leakage["final_holdout_topics_count"]
    dev_ub = calculate_one_sided_upper_error_bound(dev_c, 0.95)
    cal_ub = calculate_one_sided_upper_error_bound(cal_c, 0.95)
    hold_ub = calculate_one_sided_upper_error_bound(hold_c, 0.95)

    # 1. Queue checks (or the record that they could not run).
    failures: list[str] = []
    cross_panel, queue_checks, queue_failures, queue_missing = _run_queue_checks(
        queue_path, expected_queue_surface, pool_data
    )
    failures.extend(queue_failures)
    missing_inputs.extend(queue_missing)

    # 2. Partition and coverage conditions, and whether the pool is the one the judged records came from.
    pool_coverage = audit_pool_coverage(pool_data, evaluated_queries=evaluated_queries)
    failures.extend(pool_coverage["failures"])
    if leakage["has_leakage"]:
        failures.append("topic_or_query_partition_leakage")
    if scan["has_synthetic_ids"]:
        failures.append("synthetic_record_ids_detected")
    if scan["out_of_range_grades"] > 0:
        failures.append(f"judged_grade_out_of_range:{scan['out_of_range_grades']}")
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

    # 3. The receipt check list: everything that can be decided on the anchors that exist.
    interim = _is_interim_collection_receipt(gt_data.get("kappa_calibration_receipt"), min_total_human_labels)
    checks = _run_receipt_check_list(
        gt_data,
        kappa_floor=kappa_floor,
        expected_grader_sha256=expected_grader_sha256,
        judge_agreement=not interim,
    )
    failures.extend(checks["failures"])

    # 4. The receipt verifier's own verdict. Malformed grades would crash it, and they already failed above.
    if checks["receipt_present"] and not checks["grades_well_formed"]:
        kappa_audit = _invalid_kappa_block("anchor_grades_not_integers", checks)
    else:
        try:
            kappa_audit = _verify_interim_or_final_kappa_receipt(
                gt_data,
                min_holdout_passages=min_holdout_passages,
                min_total_human_labels=min_total_human_labels,
                kappa_floor=kappa_floor,
                ci95_lower_floor=ci95_lower_floor,
                expected_grader_sha256=expected_grader_sha256,
            )
        except (TypeError, ValueError):
            # A receipt field of the wrong type (a text total, a text cost) is a malformed receipt, not a crash.
            kappa_audit = _invalid_kappa_block("receipt_fields_malformed", checks)
    verifier_failure = f"kappa_receipt_invalid:{kappa_audit['reason']}"
    if not kappa_audit["is_valid"]:
        failures.append(verifier_failure)

    # 5. Last: is the label count short, and is that the only thing wrong? Counts come from the check list,
    # so a label total the receipt cannot account for does not count toward the requirement.
    counts_short = (
        checks["receipt_present"]
        and not interim
        and (checks["labels_have"] < min_total_human_labels or checks["anchors_have"] < min_holdout_passages)
    )
    if counts_short and LABEL_SHORTFALL_FAILURE not in failures:
        failures.append(LABEL_SHORTFALL_FAILURE)
    label_dependent = [f for f in failures if f == LABEL_SHORTFALL_FAILURE and counts_short]
    other_failures = [f for f in failures if f not in label_dependent]
    not_checked = [m["input"] for m in missing_inputs]
    failures.extend(f"{NOT_CHECKED_PREFIX}missing_input:{name}" for name in not_checked)
    label_gap = {
        "is_label_shortfall": bool(counts_short),
        "labels_have": int(checks["labels_have"]),
        "labels_claimed": int(checks["labels_claimed"]),
        "labels_need": int(min_total_human_labels),
        "anchors_have": int(checks["anchors_have"]),
        "anchors_need": int(min_holdout_passages),
        "label_dependent_failures": label_dependent,
        "other_failures": other_failures,
        # A shortfall beside an input that was never read is not provably the only problem.
        "is_only_failure": bool(label_dependent) and not other_failures and not not_checked,
        "agreement_warning": checks["agreement_warning"],
        "receipt_checks_run": checks["checks_run"],
    }

    if label_dependent or other_failures:
        gate_status = "FAIL"
    elif not_checked:
        gate_status = GATE_NOT_CHECKED
    else:
        gate_status = "PASS"

    report: dict[str, Any] = {
        "audit_version": "3.1.0",
        "gate_status": gate_status,
        "failures": failures,
        "missing_inputs": missing_inputs,
        "not_checked": not_checked,
        "corpus_digest": str(gt_data.get("corpus_digest") or pool_data.get("corpus_digest") or ""),
        "family_leakage_audit": leakage,
        "cross_panel_repeat_audit": cross_panel,
        "queue_checks": queue_checks,
        "ground_truth_audit": {
            "total_queries": total_queries,
            "unanswerable_probes": scan["unanswerable_queries"],
            "total_candidates_judged": scan["total_candidates"],
            "has_synthetic_ids": scan["has_synthetic_ids"],
            "out_of_range_grades": scan["out_of_range_grades"],
            "grade_distribution": {str(k): v for k, v in grade_counts.items()},
            "authoritative_grade_3_ratio": round(grade_counts.get(3, 0) / denom, 4),
            "relevant_grade_2_plus_ratio": round((grade_counts.get(3, 0) + grade_counts.get(2, 0)) / denom, 4),
            "marginal_grade_1_ratio": round(grade_counts.get(1, 0) / denom, 4),
            "irrelevant_grade_0_ratio": round(grade_counts.get(0, 0) / denom, 4),
            "pool_coverage": pool_coverage["ground_truth_records"],
        },
        "kappa_calibration_audit": kappa_audit,
        "label_gap": label_gap,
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
    if report["gate_status"] == "PASS":
        return 0
    # A run that could not read a required input exits with its own code, so callers can route it as blocked.
    return NOT_CHECKED_EXIT_CODE if report["gate_status"] == GATE_NOT_CHECKED else 1


if __name__ == "__main__":
    raise SystemExit(main())
