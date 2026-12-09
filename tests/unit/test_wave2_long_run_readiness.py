"""Unit tests for Wave 2 45-minute readiness wall-clock and solo post-pytest Stage 8 scheduling."""

from __future__ import annotations

import json
from pathlib import Path

from tools.pr_governance_core.lifecycle import DEFAULT_READINESS_WALL_CLOCK_SECONDS
from tools.verify_main_readiness import READINESS_STAGE_BUDGETS_S, READINESS_WALL_CLOCK_S, verify_main_readiness


def test_wave2_agents_readiness_wall_clock_and_solo_stage8_order(tmp_path: Path) -> None:
    # Pin reversal (timeout nesting repair): the promoter wall clock is derived from the stage table and must
    # cover every stage; the former 2700s literal undercut the 3330s stage sum, so the outer kill fired first.
    assert DEFAULT_READINESS_WALL_CLOCK_SECONDS == READINESS_WALL_CLOCK_S
    assert DEFAULT_READINESS_WALL_CLOCK_SECONDS >= sum(READINESS_STAGE_BUDGETS_S.values())

    repo = Path(__file__).resolve().parents[2]
    rc = verify_main_readiness(repo, branch="feat/wave2-agents-long-run-timeouts", dry_run=True, full=True)
    assert rc == 0

    preview = repo / "reports" / "readiness" / "local_main_readiness_feat_wave2_agents_long_run_timeouts_dry_run_preview.json"
    assert preview.is_file()
    doc = json.loads(preview.read_text(encoding="utf-8"))
    try:
        stages = doc["stages"]
        assert stages[-1]["stage_name"] == "8. Diff-Scoped Unmocked Domain Eval Shield"
        pytest_finishes = [
            s["finished_at_utc"]
            for s in stages[:-1]
            if s["stage_name"].startswith(("2.", "3.", "5."))
        ]
        assert len(pytest_finishes) == 3
        assert stages[-1]["started_at_utc"] >= max(pytest_finishes)
    finally:
        preview.unlink(missing_ok=True)
