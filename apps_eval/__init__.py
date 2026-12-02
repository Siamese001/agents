"""Deterministic evaluation harness for apps_rg and apps_lic."""

import contextlib
import sys

sys.dont_write_bytecode = True
with contextlib.suppress(ImportError):
    from infrastructure.runtime.bytecode_hygiene import reap_bootstrap_pycache

    reap_bootstrap_pycache(__file__)

from apps_eval.contracts import (
    CURRENT_EVAL_MANIFEST_SCHEMA_VERSION,
    CURRENT_EVAL_RECORD_SCHEMA_VERSION,
    CURRENT_EVAL_RUN_METADATA_SCHEMA_VERSION,
    CURRENT_FIXTURE_PROVENANCE_SCHEMA_VERSION,
    CURRENT_REGRESSION_FLYWHEEL_SCHEMA_VERSION,
    CURRENT_RELEASE_GATE_SCHEMA_VERSION,
    CURRENT_SCORER_VERSION,
    CURRENT_TREND_DASHBOARD_SCHEMA_VERSION,
    AppOutputSnapshot,
    CompletedEvalRecord,
    EvalFixture,
    EvalRequest,
    EvalScenario,
    EvalRunMetadata,
    FixtureProvenance,
    GraderFinding,
    L6EvalHandoff,
    RegressionSummary,
    RegressionFlywheelSummary,
    ReleaseGateDecision,
    Scorecard,
    TrendDashboardSummary,
    TrendSample,
    TrendSuiteSummary,
)

__all__ = [
    "AppOutputSnapshot",
    "CompletedEvalRecord",
    "CURRENT_EVAL_MANIFEST_SCHEMA_VERSION",
    "CURRENT_EVAL_RECORD_SCHEMA_VERSION",
    "CURRENT_EVAL_RUN_METADATA_SCHEMA_VERSION",
    "CURRENT_FIXTURE_PROVENANCE_SCHEMA_VERSION",
    "CURRENT_REGRESSION_FLYWHEEL_SCHEMA_VERSION",
    "CURRENT_RELEASE_GATE_SCHEMA_VERSION",
    "CURRENT_SCORER_VERSION",
    "CURRENT_TREND_DASHBOARD_SCHEMA_VERSION",
    "EvalFixture",
    "EvalRequest",
    "EvalScenario",
    "EvalRunMetadata",
    "FixtureProvenance",
    "GraderFinding",
    "L6EvalHandoff",
    "RegressionSummary",
    "RegressionFlywheelSummary",
    "ReleaseGateDecision",
    "Scorecard",
    "TrendDashboardSummary",
    "TrendSample",
    "TrendSuiteSummary",
]
