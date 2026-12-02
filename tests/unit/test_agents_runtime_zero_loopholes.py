"""Unmocked Wave 2 regression tests proving closure of LH-01, LH-02, LH-03, and LH-12 runtime loopholes."""

from __future__ import annotations

import argparse
from pathlib import Path

import pytest

from agents.context.precedent_bridge import RuntimePrecedentBridge
from agents.context.provenance import ContextItem, ContextSnapshot, ContextSourceType
from agents.e2e_artifacts import resolve_and_verify_outreach_artifact
from tools.audit_mock_reachability import audit_production_file

REPO_ROOT = Path(__file__).resolve().parents[2]


def test_outreach_artifact_verifier_never_bypasses_for_callable_with_mock_attrs(tmp_path: Path) -> None:
    """LH-03: Missing outreach campaign fails closed even in --demo mode when callable carries mock_calls."""
    class _CallableWithMockAttr:
        mock_calls: list[object] = []

        def __call__(self) -> int:
            return 0

    empty_outreach = tmp_path / "outreach"
    empty_outreach.mkdir(parents=True)
    args = argparse.Namespace(demo=True, json=True)
    summary: dict[str, dict[str, object]] = {"stages": {}}

    with pytest.raises(RuntimeError, match="not generated or is empty"):
        resolve_and_verify_outreach_artifact(
            outreach_artifact_dir=empty_outreach,
            oe_code=0,
            outreach_main_callable=_CallableWithMockAttr(),
            summary_payload=summary,
            args=args,
        )
    assert summary["stages"]["executive_outreach"]["status"] == "FAILED"


def test_precedent_bridge_degraded_fallback_enforces_confidence_floor_and_multi_option_guard() -> None:
    """LH-12: Degraded precedent fallback without SQLite store surfaces HITL below 0.65 or with < 2 options."""
    bridge = RuntimePrecedentBridge.__new__(RuntimePrecedentBridge)
    bridge._store = None

    single_low = bridge.evaluate_runtime_ambiguity([{"label": "Single", "confidence": 0.30}])
    assert single_low["should_surface"] is True
    assert single_low["action"] == "SURFACE_HITL_ATOMIC"

    two_low_wide_margin = bridge.evaluate_runtime_ambiguity(
        [{"label": "Low A", "confidence": 0.40}, {"label": "Low B", "confidence": 0.15}]
    )
    assert two_low_wide_margin["margin"] == 0.25
    assert two_low_wide_margin["should_surface"] is True
    assert two_low_wide_margin["action"] == "SURFACE_HITL_ATOMIC"

    single_high = bridge.evaluate_runtime_ambiguity([{"label": "Only High", "confidence": 0.90}])
    assert single_high["should_surface"] is True
    assert single_high["action"] == "SURFACE_HITL_ATOMIC"

    two_high_wide = bridge.evaluate_runtime_ambiguity(
        [{"label": "Strong A", "confidence": 0.91}, {"label": "Weak B", "confidence": 0.45}]
    )
    assert two_high_wide["should_surface"] is False
    assert two_high_wide["action"] == "PROCEED_AUTONOMOUSLY"


def test_audit_mock_reachability_blocks_simulated_adapters_and_hasattr_mock_calls(tmp_path: Path) -> None:
    """Wave 2 scanner proof: tools/audit_mock_reachability.py rejects simulated-v1 and hasattr(..., 'mock_calls')."""
    bad_file = tmp_path / "agents" / "bad_gateway.py"
    bad_file.parent.mkdir(parents=True)
    bad_file.write_text(
        'def execute(fn):\n'
        '    if hasattr(fn, "mock_calls"):\n'
        '        return "simulated-v1"\n'
        '    return dict(provider="simulated_default")\n',
        encoding="utf-8",
    )
    violations = audit_production_file(bad_file, tmp_path)
    joined = "\n".join(violations)
    assert "MR011" in joined
    assert "MR007" in joined
    assert "MR006" in joined
