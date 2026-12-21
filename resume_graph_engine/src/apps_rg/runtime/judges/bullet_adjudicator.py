"""Triggered bullet adjudicator (apps_rg-only; no apps_rg).

Design per the section-orchestration redesign (2026-06-06): bullet sections use a deterministic
hard validator + ONE batched composite LLM judge + an OPTIONAL adjudicator. The adjudicator is
NOT run on every bullet section — it escalates to the multi-provider panel ONLY when a borderline
condition makes a single-judge verdict risky.

Implemented triggers (all use data that already exists on the composite judge row + X2 gates):

  1. JUDGE_CONFIDENCE_LOW   — the composite judge's normalized_score sits within a narrow band
                               of its threshold (borderline pass or borderline fail). One judge's
                               opinion near the boundary is exactly where a second opinion helps.
  2. X2_PASS_JUDGE_RISK     — every hard X2 gate passed, the judge surfaced material risk, AND
                               the score is already borderline. Confident accepts stay fast-path;
                               adjudication is for uncertainty, not routine commentary.
  3. METRIC_BULLET_BORDERLINE (IBM) — a high-value metric-bearing bullet is present AND the judge
                               score is borderline. Metric bullets are the highest-cost place to
                               accept a wrong single-judge verdict.

  4. TOP_TWO_WITHIN_MARGIN  — the winning pool candidate and runner-up score are within a narrow
                               margin (< 0.05), indicating candidate ambiguity that warrants panel review.
  5. SELECTOR_LEFT_ALTERNATIVES_UNRANKED — the slot was filled without a selector verdict while other
                               candidates existed (the call failed or no CLI was signed in), so nothing
                               compared them. A single-candidate skip has no alternative and never fires.

This module makes the DECISION only. The lane performs the panel escalation when
``AdjudicatorDecision.should_escalate`` is True.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Mapping, Sequence

from apps_rg.runtime.contracts.selector_skip_contract import is_skipped_selection_row
from apps_rg.runtime.section_judge_policy import REQUIRED_JUDGE_PROVIDER_KEYS

# Default confidence band: scores within this fraction (relative to the threshold) on either side
# of the pass threshold are "borderline". E.g. threshold 4.0 on a 0-5 scale with band 0.10 ->
# borderline window [3.6, 4.4] (normalized). Tunable per call site.
DEFAULT_CONFIDENCE_BAND = 0.10
DEFAULT_SELECTOR_MARGIN_THRESHOLD = 0.05

# Trigger reason codes (stable strings for artifacts/tests).
TRIGGER_JUDGE_CONFIDENCE_LOW = "JUDGE_CONFIDENCE_LOW"
TRIGGER_X2_PASS_JUDGE_RISK = "X2_PASS_JUDGE_RISK"
TRIGGER_METRIC_BULLET_BORDERLINE = "METRIC_BULLET_BORDERLINE"
TRIGGER_TOP_TWO_WITHIN_MARGIN = "TOP_TWO_WITHIN_MARGIN"
TRIGGER_SELECTOR_LEFT_ALTERNATIVES_UNRANKED = "SELECTOR_LEFT_ALTERNATIVES_UNRANKED"

# The optional adjudicator panel. Reached ONLY when a trigger fires. Judge panel SSOT =
# section_judge_policy.REQUIRED_JUDGE_PROVIDER_KEYS (cross-provider slot1_judge + openai_chatgpt;
# anthropic_claude dropped as a self-judge since Claude is the generator). Sourced from the SSOT.
ADJUDICATOR_PANEL_PROVIDER_KEYS: tuple[str, ...] = REQUIRED_JUDGE_PROVIDER_KEYS


@dataclass(frozen=True)
class AdjudicatorDecision:
    """Result of evaluating whether to escalate a bullet section to the adjudicator panel."""

    should_escalate: bool
    triggers: tuple[str, ...] = ()
    detail: Mapping[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "should_escalate": self.should_escalate,
            "triggers": list(self.triggers),
            "detail": dict(self.detail),
        }


def _normalized_score_and_threshold(judge: Mapping[str, Any]) -> tuple[float | None, float | None]:
    ns = judge.get("normalized_score")
    nt = judge.get("normalized_threshold")
    if ns is None or nt is None:
        # Fall back to raw score/threshold (same scale assumption).
        ns = judge.get("score") if ns is None else ns
        nt = judge.get("threshold") if nt is None else nt
    try:
        ns_f = float(ns) if ns is not None else None
        nt_f = float(nt) if nt is not None else None
    except (TypeError, ValueError):
        return None, None
    return ns_f, nt_f


def _judge_is_model_backed(judge: Mapping[str, Any]) -> bool:
    return (
        str(judge.get("evaluator_mode") or "") == "MODEL_BACKED"
        and not bool(judge.get("advisory_only"))
    )


def _judge_flags_material_risk(judge: Mapping[str, Any]) -> bool:
    """True only for structured warning/failure evidence, not ordinary notes."""
    if judge.get("decisive_failure"):
        return True
    if judge.get("pass") is False:
        return True
    # Unsupported claims and explicit fail reasons are material by definition.
    for key in ("fail_reasons", "unsupported_claims"):
        val = judge.get(key)
        if isinstance(val, (list, tuple)) and len(val) > 0:
            return True
    for key in ("findings", "quality_flags"):
        values = judge.get(key)
        if not isinstance(values, (list, tuple)):
            continue
        for value in values:
            if not isinstance(value, Mapping):
                continue
            severity = str(value.get("severity") or "").strip().lower()
            if severity in {"warning", "warn", "failure", "fail", "error", "critical"}:
                return True
    return False


def _score_is_borderline(
    judge: Mapping[str, Any],
    *,
    confidence_band: float,
) -> tuple[bool, dict[str, Any]]:
    ns, nt = _normalized_score_and_threshold(judge)
    if ns is None or nt is None:
        return False, {"reason": "missing_score_or_threshold"}
    # Band is relative to threshold magnitude (so it scales with 0-1 vs 0-5 rubrics).
    window = abs(nt) * confidence_band if nt else confidence_band
    low = nt - window
    high = nt + window
    borderline = low <= ns <= high
    return borderline, {
        "normalized_score": ns,
        "normalized_threshold": nt,
        "window": window,
        "band_low": low,
        "band_high": high,
    }


def _bullet_has_high_value_metric(bullet: Mapping[str, Any]) -> bool:
    if bool(bullet.get("has_metric")):
        return True
    if str(bullet.get("metric_raw") or "").strip():
        return True
    moid = bullet.get("metric_outcome_id")
    return bool(str(moid or "").strip())


def _finite_float(val: Any) -> float | None:
    if val is None or isinstance(val, bool):
        return None
    try:
        f = float(val)
    except (TypeError, ValueError):
        return None
    import math
    return f if math.isfinite(f) else None


def _extract_selector_margin(row: Mapping[str, Any]) -> float | None:
    explicit = _finite_float(row.get("selection_margin"))
    if explicit is not None:
        return abs(explicit)
    score = _finite_float(row.get("score") if row.get("score") is not None else row.get("selector_score"))
    runner_up_raw = row.get("runner_up_score")
    if runner_up_raw is None and isinstance(row.get("runner_up"), Mapping):
        runner_up_raw = row["runner_up"].get("score")
    runner_up = _finite_float(runner_up_raw)
    if score is not None and runner_up is not None:
        return abs(score - runner_up)
    return None


def _top_row_by_slot(rows: Sequence[Mapping[str, Any]]) -> list[Mapping[str, Any]]:
    by_slot: dict[str, Mapping[str, Any]] = {}
    unslotted: list[Mapping[str, Any]] = []
    for row in rows:
        if not isinstance(row, Mapping):
            continue
        bid = str(row.get("bullet_id") or "").strip()
        if not bid:
            unslotted.append(row)
            continue
        existing = by_slot.get(bid)
        if existing is None or (_finite_float(row.get("score")) or -1.0) > (_finite_float(existing.get("score")) or -1.0):
            by_slot[bid] = row
    return [*by_slot.values(), *unslotted]


def evaluate_bullet_adjudicator_trigger(
    *,
    section_id: str,
    composite_judges: Sequence[Mapping[str, Any]],
    x2_failed_gate_ids: Sequence[str],
    bullets: Sequence[Mapping[str, Any]] | None = None,
    selector_selections: Sequence[Mapping[str, Any]] | None = None,
    confidence_band: float = DEFAULT_CONFIDENCE_BAND,
    selector_margin_threshold: float = DEFAULT_SELECTOR_MARGIN_THRESHOLD,
) -> AdjudicatorDecision:
    """Decide whether to escalate this bullet section to the multi-provider adjudicator panel.

    Args:
        section_id: e.g. "ibm_bullets" / "unify_bullets".
        composite_judges: the single-composite-judge X1D rows (already run).
        x2_failed_gate_ids: ids of failed hard X2 gates (empty => all hard gates passed).
        bullets: section bullets (for the IBM high-value-metric trigger or runner-up margin). Optional.
        selector_selections: optional pool selector rows carrying ``score`` and ``runner_up_score`` / ``selection_margin``.
        confidence_band: borderline window relative to the judge threshold.
        selector_margin_threshold: margin threshold (< 0.05) for TOP_TWO_WITHIN_MARGIN trigger.

    Returns:
        AdjudicatorDecision. ``should_escalate`` True means the lane SHOULD invoke the panel.
        Triggers are non-retry: they ask for a second opinion, not regeneration.
    """
    triggers: list[str] = []
    detail: dict[str, Any] = {"section_id": section_id}

    # Only the MODEL_BACKED composite rows are decision-relevant. Mocked/blocked rows are handled
    # by the existing X3 disposition path, not by adjudication.
    model_rows = [j for j in composite_judges if _judge_is_model_backed(j)]
    detail["model_backed_judge_count"] = len(model_rows)
    x2_all_pass = len(list(x2_failed_gate_ids)) == 0
    detail["x2_all_pass"] = x2_all_pass

    # Trigger 1: judge confidence low (borderline score on either side of threshold).
    borderline_any = False
    border_details: list[dict[str, Any]] = []
    for j in model_rows:
        bl, info = _score_is_borderline(j, confidence_band=confidence_band)
        info["provider_key"] = j.get("provider_key")
        border_details.append(info)
        if bl:
            borderline_any = True
    # Keep diagnostics for every final-quality judge.  Callers must use the
    # trigger itself, not list membership, to determine which judge was
    # actually borderline.
    detail["judge_score_diagnostics"] = border_details
    if borderline_any:
        triggers.append(TRIGGER_JUDGE_CONFIDENCE_LOW)

    # Trigger 2: hard validator passed, the judge flags material risk, and the score is already
    # borderline. A confident pass with ordinary findings remains the fast path.
    if x2_all_pass:
        risk_flagged = any(_judge_flags_material_risk(j) for j in model_rows)
        detail["x2_pass_judge_risk"] = risk_flagged
        if risk_flagged and borderline_any:
            triggers.append(TRIGGER_X2_PASS_JUDGE_RISK)

    # Trigger 3 (IBM): a high-value metric bullet is present AND the judge is borderline.
    if str(section_id).strip().lower() == "ibm_bullets" and bullets:
        has_metric_bullet = any(_bullet_has_high_value_metric(b) for b in bullets)
        detail["has_high_value_metric_bullet"] = has_metric_bullet
        if has_metric_bullet and borderline_any:
            triggers.append(TRIGGER_METRIC_BULLET_BORDERLINE)

    # Trigger 4: TOP_TWO_WITHIN_MARGIN (< 0.05 margin between winning pool candidate and runner-up).
    margin_candidates: list[Mapping[str, Any]] = []
    if selector_selections:
        margin_candidates.extend(_top_row_by_slot(selector_selections))
    if bullets:
        seen_bids = {str(r.get("bullet_id") or "").strip() for r in margin_candidates if isinstance(r, Mapping)}
        margin_candidates.extend(
            b for b in _top_row_by_slot(bullets)
            if not str(b.get("bullet_id") or "").strip() or str(b.get("bullet_id") or "").strip() not in seen_bids
        )

    # Trigger 5: the selector left other candidates unranked (its call failed or it was unavailable), so
    # nothing has compared this slot's text with them.
    unranked_slots = [
        str(row.get("bullet_id") or "")
        for row in margin_candidates
        if is_skipped_selection_row(row) and (_finite_float(row.get("unranked_alternative_paths")) or 0.0) > 0
    ]
    if unranked_slots:
        detail["unranked_alternative_slots"] = unranked_slots
        triggers.append(TRIGGER_SELECTOR_LEFT_ALTERNATIVES_UNRANKED)

    narrow_margin_slots: list[dict[str, Any]] = []
    for row in margin_candidates:
        if not isinstance(row, Mapping):
            continue
        margin = _extract_selector_margin(row)
        if margin is not None and margin < selector_margin_threshold:
            narrow_margin_slots.append(
                {
                    "bullet_id": str(row.get("bullet_id") or ""),
                    "margin": round(margin, 4),
                    "threshold": selector_margin_threshold,
                }
            )
    if narrow_margin_slots:
        detail["narrow_margin_slots"] = narrow_margin_slots
        triggers.append(TRIGGER_TOP_TWO_WITHIN_MARGIN)

    # De-dupe while preserving order.
    seen: set[str] = set()
    ordered_triggers = tuple(t for t in triggers if not (t in seen or seen.add(t)))
    return AdjudicatorDecision(
        should_escalate=bool(ordered_triggers),
        triggers=ordered_triggers,
        detail=detail,
    )


__all__ = [
    "ADJUDICATOR_PANEL_PROVIDER_KEYS",
    "AdjudicatorDecision",
    "DEFAULT_CONFIDENCE_BAND",
    "DEFAULT_SELECTOR_MARGIN_THRESHOLD",
    "TRIGGER_JUDGE_CONFIDENCE_LOW",
    "TRIGGER_METRIC_BULLET_BORDERLINE",
    "TRIGGER_SELECTOR_LEFT_ALTERNATIVES_UNRANKED",
    "TRIGGER_TOP_TWO_WITHIN_MARGIN",
    "TRIGGER_X2_PASS_JUDGE_RISK",
    "evaluate_bullet_adjudicator_trigger",
]
