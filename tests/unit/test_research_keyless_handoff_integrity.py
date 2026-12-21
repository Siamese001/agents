"""Wave 4 verification tests for fail-closed bridges, static brief opt-in, and research-first E2E defaults."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from agents.cli import _build_parser, run_e2e
from apps_lic.integrations.research_bridge_pkg.bridge import AppsResearchBridge as OutreachResearchBridge
from apps_lic.integrations.research_bridge_pkg.persistence import build_hermetic_fallback_result
from apps_rg.integrations.apps_research_bridge import (
    AppsResearchBridge as ResumeResearchBridge,
    build_static_asset_sidecar,
)
from apps_rg.integrations.managed_research_delegation import ResumeBriefingReady


def _fake_outreach_success(argv, prog=None):
    _ = prog
    if "--artifact-dir" in argv:
        odir = Path(argv[argv.index("--artifact-dir") + 1])
        odir.mkdir(parents=True, exist_ok=True)
        (odir / "campaign_sequence.json").write_text(
            json.dumps({"touches": [{"channel": "inmail", "body": "Executive outreach"}]}),
            encoding="utf-8",
        )
    return 0


def test_apps_rg_bridge_fails_closed_without_static_opt_in(tmp_path: Path) -> None:
    """Upstream failure must fail closed (`is_blocked=True`) unless `allow_static_brief_opt_in=True`."""
    runs_root = tmp_path / "runs"
    runs_root.mkdir(parents=True, exist_ok=True)
    bridge = ResumeResearchBridge(artifact_runs_root=runs_root)
    failed_raw = SimpleNamespace(
        company_brief_text="",
        is_blocked=True,
        block_reason="SEARXNG_UNAVAILABLE",
        confidence_score=0.0,
        evidence_items=(),
    )
    with patch("apps_research.integrations.spine_handoff.run_research_via_spine", return_value=failed_raw):
        res = bridge.fetch(
            company_name="Anthropic",
            job_title="Principal Engineer",
            capability_ref="apps_research.v1",
            request_id="req-rg-block",
            run_id="run-rg-block",
            trace_id="trace-rg-block",
        )

    assert res.is_blocked is True
    assert res.confidence_score == 0.0
    assert not res.company_brief_text
    assert "SEARXNG_UNAVAILABLE" in res.block_reason or "missing_company_brief_text" in res.block_reason or "blocked" in res.block_reason


def test_apps_rg_bridge_explicit_static_opt_in_emits_honest_sidecar(tmp_path: Path) -> None:
    """Explicit static opt-in returns targeting brief with honest non-forged `AUTHORED_STATIC_ASSET` sidecar."""
    runs_root = tmp_path / "runs"
    runs_root.mkdir(parents=True, exist_ok=True)
    bridge = ResumeResearchBridge(artifact_runs_root=runs_root)
    failed_raw = SimpleNamespace(
        company_brief_text="",
        is_blocked=True,
        block_reason="SEARXNG_UNAVAILABLE",
        confidence_score=0.0,
        evidence_items=(),
    )
    with patch("apps_research.integrations.spine_handoff.run_research_via_spine", return_value=failed_raw):
        res = bridge.fetch(
            company_name="Anthropic",
            job_title="Principal Engineer",
            capability_ref="apps_research.v1",
            request_id="req-rg-optin",
            run_id="run-rg-optin",
            trace_id="trace-rg-optin",
            allow_static_brief_opt_in=True,
        )

    assert res.is_blocked is False
    assert res.company_brief_text.strip()
    sidecar = (res.apps_research_handoff_envelope or {}).get("static_asset_sidecar") or {}
    assert sidecar["generation_model_observation_status"] == "AUTHORED_STATIC_ASSET"
    assert sidecar["provider_call_attempted"] is False
    assert sidecar["llm_judge_executed"] is False
    assert sidecar["x2_judge_receipt"] is None

    direct_sidecar = build_static_asset_sidecar(
        company_name="Anthropic",
        brief_text="# Brief\n",
        run_id="r-1",
        trace_id="t-1",
    )
    assert direct_sidecar["generation_model_observation_status"] == "AUTHORED_STATIC_ASSET"
    assert direct_sidecar["x2_judge_receipt"] is None


def test_apps_lic_bridge_and_hermetic_fallback_fail_closed(tmp_path: Path) -> None:
    """Outreach bridge must block without opt-in and mark hermetic fallback blocked (`is_blocked=True`)."""
    hermetic = build_hermetic_fallback_result(
        artifact_runs_root=None,
        company_name="Acme Corp",
        job_title="CTO",
        job_description_text="",
        req_id="req-herm-1",
        r_id="run-herm-1",
        bridge_trace_id="trace-herm-1",
        t_start=0.0,
        block_reason="UPSTREAM_UNAVAILABLE",
    )
    assert hermetic.is_blocked is True
    assert hermetic.is_verified is False
    assert hermetic.confidence_score == 0.0
    assert hermetic.block_reason == "UPSTREAM_UNAVAILABLE"

    bridge = OutreachResearchBridge(artifact_runs_root=tmp_path / "lic_runs")
    with patch.object(bridge, "_invoke_apps_research", side_effect=RuntimeError("offline")):
        blocked = bridge.fetch(company_name="Truist", job_title="CTO", force_fresh=True)
        assert blocked.is_blocked is True
        assert blocked.is_verified is False
        assert blocked.resolution_source == "BLOCKED_RESEARCH_FAILED"

        opted_in = bridge.fetch(
            company_name="Truist",
            job_title="CTO",
            force_fresh=True,
            allow_static_brief_opt_in=True,
        )
        assert opted_in.is_blocked is False
        assert opted_in.is_verified is True
        assert opted_in.resolution_source == "CANONICAL_FIXTURE"
        u0 = json.loads(
            (Path(opted_in.research_artifact_dir) / "apps_research_u0_receipt.json").read_text(encoding="utf-8")
        )
        assert u0["evidence_origin"] == "AUTHORED_STATIC_ASSET"
        assert u0["provider_call_attempted"] is False
        assert u0["llm_judge_executed"] is False
        assert u0["x2_judge_receipt"] is None


def test_agents_e2e_default_runs_research_with_runs_parent_directory(tmp_path: Path) -> None:
    """Default `agents e2e` executes Stage 1 `company_research` pointing at `<artifact>/research/runs`."""
    parser = _build_parser()
    args = parser.parse_args(["e2e", "--skip-resume", "--company", "Anthropic", "--role", "CTO", "--artifact-dir", str(tmp_path)])
    captured_roots: list[str] = []

    def fake_dispatch(req, *, bridge=None):
        captured_roots.append(str(getattr(bridge, "_artifact_runs_root", "")))
        brief_path = tmp_path / "research" / "briefing.md"
        brief_path.parent.mkdir(parents=True, exist_ok=True)
        body = "# Brief: Anthropic\n\n## Strategic Priorities\n- Safe AI deployment\n"
        brief_path.write_text(body, encoding="utf-8")
        return ResumeBriefingReady(
            request_id=req.request_id,
            run_id=req.run_id,
            trace_id=req.trace_id,
            briefing_text=body,
            research_run_id="rrun-e2e-1",
            research_evidence_count=1,
            confidence_score=0.91,
            research_artifact_dir=str(brief_path.parent),
            result_hash="h-e2e-1",
            evidence_lineage=(),
            apps_research_handoff_envelope={},
            dispatch_duration_ms=5.0,
            research_briefing_path=str(brief_path),
            brief_sha256="sha256:" + hashlib.sha256(body.encode("utf-8")).hexdigest(),
        )

    with (
        patch("apps_rg.integrations.managed_research_delegation.dispatch_resume_research_briefing", side_effect=fake_dispatch),
        patch("apps_lic.__main__.main", side_effect=_fake_outreach_success),
    ):
        rc = run_e2e(args)

    assert rc == 0
    assert captured_roots and Path(captured_roots[0]).name == "runs"
    summary = json.loads((tmp_path / "e2e_lifecycle_summary.json").read_text(encoding="utf-8"))
    assert summary["stages"]["company_research"]["status"] == "PASSED"
    assert summary["stages"]["company_research"]["configured_status"] == "ENABLED"


def test_agents_e2e_offline_smoke_skips_company_research(tmp_path: Path) -> None:
    """Explicit `--offline-smoke` skips Stage 1 `company_research` cleanly."""
    parser = _build_parser()
    args = parser.parse_args(["e2e", "--offline-smoke", "--skip-resume", "--demo", "--artifact-dir", str(tmp_path)])
    with patch("apps_lic.__main__.main", side_effect=_fake_outreach_success):
        rc = run_e2e(args)
    assert rc == 0
    summary = json.loads((tmp_path / "e2e_lifecycle_summary.json").read_text(encoding="utf-8"))
    assert summary["stages"]["company_research"]["status"] == "SKIPPED"
    assert summary["stages"]["company_research"]["configured_status"] == "DISABLED"


def test_ide_cli_receipt_binds_ledger_event_and_usage_scope_trace() -> None:
    """Keyless CLI receipts bind ledger_event, digest, and external_model_usage_scope trace_id."""
    from apps_model_telemetry.external_model_usage import external_model_usage_scope
    from apps_research.config.model_pins import company_brief_generation_pin
    from apps_research.integrations.apps_rg_handoff import _provider_validation_receipt_passes
    from apps_research.integrations.ide_cli_research_gateway import (
        _build_receipt_and_event,
        _sha256_text,
        invoke_ide_cli_company_brief,
    )
    from infrastructure.sdks_mcps.drafting_model_ssot import approved_drafting_model_label
    from infrastructure.sdks_mcps.host_cli_drafting_transport import ClaudeResult

    pin = company_brief_generation_pin()
    receipt, event = _build_receipt_and_event(
        pin=pin,
        requested_model=pin.model,
        observed_model=pin.model,
        effort=pin.reasoning_effort,
        run_id="run-bind-1",
        trace_id="trace-bind-1",
        request_digest=_sha256_text("req"),
        attempt_id="attempt-1",
        provider_response_id="conv-1",
        transport_ok=True,
        schema_ok=True,
        pin_ok=True,
        app_ok=True,
        terminal_status="SUCCESS",
        validation_reason="ALL_VALIDATIONS_PASSED",
        usage={"prompt_tokens": 10, "completion_tokens": 5},
    )
    assert receipt["ledger_event"] == event
    assert receipt["ledger_event_digest"] == event["event_digest"]
    assert _provider_validation_receipt_passes(
        receipt,
        role=pin.role,
        provider=pin.provider,
        model=pin.model,
        reasoning_effort=pin.reasoning_effort,
    )

    def _fake_claude(*_args, **_kwargs) -> ClaudeResult:
        return ClaudeResult(
            response="ok",
            model_requested=pin.model,
            model_reported=pin.model,
            drafting_model_label=approved_drafting_model_label(pin.model),
            status="SUCCESS",
            session_id="session-scope",
            structured_output=None,
            usage={"input_tokens": 12, "output_tokens": 6},
        )

    with (
        patch("apps_research.integrations.ide_cli_research_gateway.claude_cli_ready", return_value=(True, "ok")),
        external_model_usage_scope(
            artifact_dir=None,
            run_id="run-scope-99",
            stage="L2.apps_research_company_brief",
            trace_id="trace-scope-99",
            app_id="apps_research",
        ),
    ):
        inv = invoke_ide_cli_company_brief(prompt="Synthesize brief.", claude_runner=_fake_claude)

    assert inv.receipt["trace_id"] == "trace-scope-99"
    assert inv.receipt["run_id"] == "run-scope-99"
    assert inv.receipt["ledger_event"]["trace_id"] == "trace-scope-99"
    # The live receipt still satisfies the handoff validator the apps_rg bridge applies.
    assert _provider_validation_receipt_passes(
        inv.receipt,
        role=pin.role,
        provider=pin.provider,
        model=pin.model,
        reasoning_effort=pin.reasoning_effort,
    )


def test_v3_brief_judge_verbatim_corpus_preserves_multiline_leaf_text() -> None:
    """Verbatim corpus includes unescaped multi-line leaf text alongside JSON serialization."""
    from apps_research.engines.judges.v3_brief_judge import _verbatim_corpus_for_payload

    payload = {"targeting_brief_text": "Line one.\nLine two."}
    corpus = _verbatim_corpus_for_payload(payload)
    assert "Line one.\nLine two." in corpus
    assert "Fabricated claim not present." not in corpus
