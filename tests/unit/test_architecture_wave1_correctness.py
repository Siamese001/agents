"""tests/unit/test_architecture_wave1_correctness.py

Wave 1 P0 Correctness & Safety Verification Test Suite:
Validates that:
1. Upstream Research lifecycle status is explicit (ENABLED, DISABLED, OPTIONAL) in agents/cli.py
2. E2E lifecycle summary manifest records all stages honestly without silent omission
3. Explicitly requested research fails closed if the decoupled internal engine is unavailable
4. CLI parser options expose governance controls
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from unittest.mock import patch

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
RG_SRC = REPO_ROOT / "resume_graph_engine" / "src"
OE_SRC = REPO_ROOT / "outreach_engine" / "src"

import agents.cli as agents_cli


def test_cli_parser_exposes_research_governance_flags():
    """Verify that agents e2e parser exposes --research-status and --with-research."""
    parser = agents_cli._build_parser()
    subparsers_actions = [
        action for action in parser._actions if isinstance(action, argparse._SubParsersAction)
    ]
    assert len(subparsers_actions) == 1
    e2e_parser = subparsers_actions[0].choices["e2e"]
    
    option_dests = [a.dest for a in e2e_parser._actions]
    assert "research_status" in option_dests
    assert "with_research" in option_dests
    assert "no_research" in option_dests


def test_run_e2e_research_default_enabled_and_opt_out_skip(tmp_path: Path):
    """Verify default e2e runs company_research enabled and skips only on explicit opt-out flags."""
    import hashlib
    from apps_rg.integrations.managed_research_delegation import ResumeBriefingReady

    parser = agents_cli._build_parser()
    live_dir = tmp_path / "default_live"
    brief_path = live_dir / "research" / "briefing.md"
    brief_path.parent.mkdir(parents=True, exist_ok=True)
    brief_text = "# Executive Briefing: Anthropic\n\n## Strategic Priorities\n- Safe scalable deployment\n"
    brief_path.write_text(brief_text, encoding="utf-8")
    mock_ready = ResumeBriefingReady(
        request_id="req-w1-default",
        run_id="run-w1-default",
        trace_id="tr-w1-default",
        briefing_text=brief_text,
        research_run_id="rrun-w1-default",
        research_evidence_count=2,
        confidence_score=0.92,
        research_artifact_dir=str(brief_path.parent),
        result_hash="hash-w1-default",
        evidence_lineage=(),
        apps_research_handoff_envelope={},
        dispatch_duration_ms=12.0,
        research_briefing_path=str(brief_path),
        brief_sha256="sha256:" + hashlib.sha256(brief_text.encode("utf-8")).hexdigest(),
    )

    def fake_outreach(argv, prog=None):
        _ = prog
        if "--artifact-dir" in argv:
            odir = Path(argv[argv.index("--artifact-dir") + 1])
            odir.mkdir(parents=True, exist_ok=True)
            (odir / "campaign_sequence.json").write_text(
                json.dumps({"touches": [{"channel": "inmail", "body": "Ok"}]}),
                encoding="utf-8",
            )
        return 0

    args = parser.parse_args(["e2e", "--skip-resume", "--demo", "--artifact-dir", str(live_dir)])
    with (
        patch("apps_rg.integrations.managed_research_delegation.dispatch_resume_research_briefing", return_value=mock_ready),
        patch("apps_lic.__main__.main", side_effect=fake_outreach),
    ):
        code = agents_cli.run_e2e(args)
        assert code == 0

    summary = json.loads((live_dir / "e2e_lifecycle_summary.json").read_text(encoding="utf-8"))
    stages = summary["stages"]
    assert stages["company_research"]["configured_status"] == "ENABLED"
    assert stages["company_research"]["status"] == "PASSED"
    assert stages["resume_tailoring"]["status"] == "SKIPPED"
    assert stages["executive_outreach"]["status"] == "PASSED"

    skip_dir = tmp_path / "explicit_no_research"
    skip_args = parser.parse_args(["e2e", "--no-research", "--skip-resume", "--demo", "--artifact-dir", str(skip_dir)])
    with patch("apps_lic.__main__.main", side_effect=fake_outreach):
        skip_code = agents_cli.run_e2e(skip_args)
        assert skip_code == 0

    skip_summary = json.loads((skip_dir / "e2e_lifecycle_summary.json").read_text(encoding="utf-8"))
    assert skip_summary["stages"]["company_research"]["configured_status"] == "DISABLED"
    assert skip_summary["stages"]["company_research"]["status"] == "SKIPPED"
    assert "--no-research" in skip_summary["stages"]["company_research"]["reason"]

    conflict_args = parser.parse_args(["e2e", "--no-research", "--with-research", "--skip-resume", "--artifact-dir", str(tmp_path / "conflict")])
    with pytest.raises(ValueError):
        agents_cli.run_e2e(conflict_args)


def test_run_e2e_with_research_fails_closed(tmp_path: Path):
    """Verify that if research is enabled, but internal apps_research fails/rejects, run_e2e fails closed."""
    parser = agents_cli._build_parser()
    args = parser.parse_args(
        [
            "e2e",
            "--with-research",
            "--skip-resume",
            "--company",
            "NonexistentUnavailableCorp999",
            "--role",
            "UnavailableRole999",
            "--artifact-dir",
            str(tmp_path),
        ]
    )

    code = agents_cli.run_e2e(args)
    assert code != 0
