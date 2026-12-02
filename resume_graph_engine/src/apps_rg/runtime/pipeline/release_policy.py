"""Release Policy Service.

Part of Sovereign Agentic Platform Monolith Decomposition (Wave 5).
Gates final document release based on evaluation verdicts and gate thresholds.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Mapping

from apps_rg.runtime.pipeline.evaluation import EvaluationReport


def evaluate_score_threshold_reports(
    evaluation_reports: Mapping[str, Any],
    *,
    min_average_score: float = 0.80,
    require_all_pass: bool = True,
) -> tuple[bool, tuple[str, ...], float]:
    """Shared threshold and pass-check evaluator for pipeline release gates."""
    if not evaluation_reports:
        return False, ("No evaluation reports provided.",), 0.0

    scores = [float(getattr(r, "score", 0.0)) for r in evaluation_reports.values()]
    avg_score = sum(scores) / len(scores)
    reasons: list[str] = []

    if avg_score < min_average_score:
        reasons.append(
            f"Average quality score {avg_score:.2f} is below release threshold {min_average_score:.2f}."
        )

    if require_all_pass:
        for sec_id, report in evaluation_reports.items():
            if not getattr(report, "passed", False):
                violations = getattr(report, "violations", ())
                reasons.append(f"Section '{sec_id}' failed quality evaluation: {', '.join(violations)}.")

    return len(reasons) == 0, tuple(reasons), avg_score


@dataclass(frozen=True, slots=True)
class ReleaseGateDecision:
    """Decision whether a generated document is certified for release."""

    approved: bool
    rejection_reasons: tuple[str, ...]
    min_score_required: float
    actual_average_score: float


class ReleasePolicy:
    """Policy governing certification of assembled artifacts for release."""

    def __init__(self, min_average_score: float = 0.80, require_all_pass: bool = True) -> None:
        self.min_average_score = min_average_score
        self.require_all_pass = require_all_pass

    def evaluate_release(
        self,
        evaluation_reports: Mapping[str, EvaluationReport],
    ) -> ReleaseGateDecision:
        """Evaluate whether document passes release criteria via shared orchestration evaluator."""
        approved, reasons, avg_score = evaluate_score_threshold_reports(
            evaluation_reports,
            min_average_score=self.min_average_score,
            require_all_pass=self.require_all_pass,
        )
        return ReleaseGateDecision(
            approved=approved,
            rejection_reasons=reasons,
            min_score_required=self.min_average_score,
            actual_average_score=avg_score,
        )
