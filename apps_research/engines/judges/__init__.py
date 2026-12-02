"""apps_research.engines.judges — Deterministic preflight + Clean-Slate Judge v3."""

from __future__ import annotations

from apps_research.engines.judges.coverage_depth_judge import (
    GRADER_ID as coverage_depth_GRADER_ID,
    IS_CALIBRATED as coverage_depth_IS_CALIBRATED,
    IS_STUB as coverage_depth_IS_STUB,
    CoverageDepthJudge,
)
from apps_research.engines.judges.v3_brief_judge import (
    RESEARCH_JUDGE_TRANSPORT_ENV,
    evaluate_research_brief_v3,
    run_research_brief_ide_cli_judge,
    run_research_brief_preflight,
)

__all__ = [
    "CoverageDepthJudge",
    "RESEARCH_JUDGE_TRANSPORT_ENV",
    "coverage_depth_GRADER_ID",
    "coverage_depth_IS_CALIBRATED",
    "coverage_depth_IS_STUB",
    "evaluate_research_brief_v3",
    "run_research_brief_ide_cli_judge",
    "run_research_brief_preflight",
]
