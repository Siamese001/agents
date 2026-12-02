"""apps-test-model: APP CONTRACT.

apps_research CLI handoff tests for apps_rg targeting briefs.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from pathlib import Path
from types import SimpleNamespace


@dataclass(frozen=True)
class _FakeRecord:
    run_id: str
    topic: str
    company_brief_text: str
    confidence_score: float = 0.91
    support_coverage: float = 0.88
    hop_terminal_error: str = ""
    fec_run_context: dict | None = None
    trace_id: str = ""


_VALID_APPS_RG_BRIEF = (
    "Anthropic - Manager Applied AI Architecture Partnerships targeting brief\n"
    "| Manager Applied AI Architecture Partnerships | band | Reports to Partnerships |\n\n"
    "## JD Complement\n"
    "- Company DNA centers on safe frontier AI deployment with partner-led enterprise adoption.\n"
    "- Operating model favors technical architecture depth paired with commercial ecosystem motion.\n\n"
    "## Company DNA & Operating Model\n"
    "- Company DNA emphasizes research-to-product translation for enterprise-grade AI systems.\n"
    "- Operating model blends platform, architecture, and leadership decision rights.\n\n"
    "## Company Strategy & Operating Pressure\n"
    "- Strategy pressure focuses on scaling trusted AI adoption through partner ecosystems.\n"
    "- Recent urgency centers on durable enterprise deployment patterns and platform governance.\n\n"
    "## Leadership & Stakeholder Map\n"
    "- Leadership stakeholders need partner architects who can translate roadmap into technical close.\n"
    "- Stakeholder map spans partnerships, platform, data, and customer architecture teams.\n\n"
    "## AI, Data, Platform, Architecture Signals\n"
    "- AI platform signal favors secure integration, evaluation loops, and data governance.\n"
    "- Architecture signal points to reusable patterns for enterprise deployment readiness.\n\n"
    "## Partnership / Ecosystem Motion\n"
    "- Co-sell motion depends on joint solution design, enablement, and technical close discipline.\n"
    "- Partner ecosystem signal includes GSI and ISV channels supporting adoption motion.\n\n"
    "## Recent Events & Urgency\n"
    "- Recent events create urgency for forward-looking enterprise AI operating models.\n"
    "- Urgency signal supports positioning around safe deployment and measurable partner adoption.\n\n"
    "## apps_rg Positioning Themes\n"
    "- Positioning should connect platform architecture, partner-led delivery, and leadership trust.\n"
    "- Themes should remain targeting context only and not become proof for resume claims.\n\n"
    "## apps_lic Outreach Angles\n"
    "- Outreach angle can emphasize ecosystem revenue, partner enablement, and adoption motion.\n"
    "- Outreach should mirror company strategy without copying job description responsibilities.\n\n"
    "## Do Not Use As Proof\n"
    "- This briefing is targeting context only and must not support candidate achievement claims.\n"
)


def _provider_evidence(pin, *, trace_id: str, suffix: str) -> dict:
    receipt = {
        "schema_version": "apps_research.provider_attempt_validation.v1",
        "gateway_id": "apps_research.provider_gateway_v1",
        "role": pin.role,
        "provider": pin.provider,
        "requested_model": pin.model,
        "observed_model": pin.model,
        "reasoning_effort": pin.reasoning_effort,
        "attempt_id": f"attempt-{suffix}",
        "logical_attempt_id": f"run:logical:{suffix}",
        "transport_attempt_id": f"run:logical:{suffix}:transport:1",
        "run_id": "run",
        "trace_id": trace_id,
        "request_digest": suffix * 64,
        "provider_response_id": f"response-{suffix}",
        "lifecycle": {
            "local_dispatch_started": True,
            "request_bytes_sent": True,
            "ide_cli_invoked": pin.provider == "ide_cli",
            "sdk_response_returned": False,
            "remote_outcome": "PROVIDER_RESPONDED",
        },
        "transport_response_received": True,
        "response_schema_valid": True,
        "model_pin_valid": True,
        "application_output_valid": True,
        "overall_success": True,
        "terminal_status": "SUCCESS",
        "validation_reason": "ALL_VALIDATIONS_PASSED",
        "usage": {},
    }
    event = {
        "schema_version": "apps.external_model_usage_event.v1",
        "gateway_id": "apps_research.provider_gateway_v1",
        "provider_role": pin.role,
        "provider": pin.provider,
        "requested_model": pin.model,
        "observed_model": pin.model,
        "request_digest": receipt["request_digest"],
        "outcome": "SUCCESS",
        "transport_response_received": True,
        "response_schema_valid": True,
        "model_pin_valid": True,
        "application_output_valid": True,
        "overall_success": True,
        "attempt_id": receipt["attempt_id"],
        "logical_attempt_id": receipt["logical_attempt_id"],
        "transport_attempt_id": receipt["transport_attempt_id"],
        "trace_id": trace_id,
    }
    event["event_digest"] = hashlib.sha256(
        json.dumps(event, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()
    receipt["ledger_event_digest"] = event["event_digest"]
    receipt["ledger_event"] = event
    return receipt


def _sidecar_for(brief: str, *, trace_id: str) -> dict:
    from apps_research.config.model_pins import (
        apps_rg_handoff_judge_pin,
        company_brief_generation_pin,
    )

    normalized = brief.strip()
    generation_pin = company_brief_generation_pin()
    judge_pin = apps_rg_handoff_judge_pin()
    x2_receipt = {
        "schema_version": "apps_research.apps_rg_handoff_x2_judge_receipt.v1",
        "gate_id": "X2_RESEARCH_SEMANTIC_GATE",
        "judge_name": judge_pin.provider_key,
        "judge_provider": judge_pin.provider,
        "judge_model_requested": judge_pin.model,
        "judge_model": judge_pin.model,
        "thinking_level": judge_pin.reasoning_effort,
        "model_observation_status": "OBSERVED_PROVIDER_RESPONSE",
        "threshold": 0.75,
        "model_backed": True,
        "status": "PASS",
        "score": 0.91,
        "verdict": "PASS",
        "provider_status": "MODEL_BACKED_PASS",
        "provider_evidence": _provider_evidence(
            judge_pin,
            trace_id=trace_id,
            suffix="b",
        ),
    }
    return {
        "brief_text_sha256": hashlib.sha256(normalized.encode("utf-8")).hexdigest(),
        "generation_provider": generation_pin.provider,
        "generation_model_requested": generation_pin.model,
        "generation_model": generation_pin.model,
        "generation_reasoning_effort": generation_pin.reasoning_effort,
        "generation_model_observation_status": "OBSERVED_PROVIDER_RESPONSE",
        "generation_provider_evidence": _provider_evidence(
            generation_pin,
            trace_id=trace_id,
            suffix="a",
        ),
        "provider_call_attempted": True,
        "handoff_eligible": True,
        "briefing_semantic_score": 0.91,
        "judge_name": judge_pin.provider_key,
        "judge_model": judge_pin.model,
        "semantic_gate_mode": "model_backed_llm_judge",
        "x2_judge_receipt": x2_receipt,
        "role_archetype": "partnerships",
        "required_sections_present": ["jd complement"],
        "missing_sections": [],
        "source_families_present": ["overview", "partner_ecosystem"],
        "source_families_missing": [],
        "signal_terms_present": ["company dna", "co-sell"],
        "signal_terms_missing": [],
        "source_register": [{"family": "partner_ecosystem", "has_content": True}],
    }


def test_apps_research_main_enforces_internal_library_boundary(capsys) -> None:
    from apps_research import __main__ as main_mod

    assert main_mod.main(["--target-company", "Anthropic"]) == 1
    captured = capsys.readouterr()
    assert "APPS_RG_CLI_VIOLATION" in captured.err
    assert "python -m apps_rg run" in captured.err


def test_shared_targeting_writer_persists_producer_owned_bundle(tmp_path: Path) -> None:
    from apps_research.integrations.apps_rg_handoff import (
        persist_apps_rg_targeting_brief_artifacts,
    )

    record = _FakeRecord(
        run_id="research-run-shared-writer",
        topic="Anthropic",
        company_brief_text=_VALID_APPS_RG_BRIEF,
        fec_run_context={
            "company_brief": {
                "apps_rg_targeting_brief_sidecar": _sidecar_for(
                    _VALID_APPS_RG_BRIEF,
                    trace_id="research-run-shared-writer",
                ),
            }
        },
    )

    bundle = persist_apps_rg_targeting_brief_artifacts(
        record=record,
        target_company="Anthropic",
        target_role="Manager of Applied AI Architecture, Partnerships",
        jd_text="Run-specific partnerships JD",
        runs_root=tmp_path / "runs",
    )

    assert bundle.briefing_path.is_file()
    assert bundle.company_brief_path.is_file()
    assert bundle.envelope_path.is_file()
    artifacts = {
        row["artifact_id"]: row
        for row in bundle.envelope["artifact_manifest"]["artifacts"]
    }
    assert artifacts["briefing_md"]["artifact_ref"] == str(bundle.briefing_path.resolve())
    assert artifacts["company_brief_json"]["artifact_ref"] == str(
        bundle.company_brief_path.resolve()
    )
    handoff_v2 = json.loads(
        (bundle.briefing_path.parent / "apps_research_apps_rg_handoff_v2.json").read_text(
            encoding="utf-8"
        )
    )
    assert set(handoff_v2["mandatory_gate_receipts"]) == {
        "G5",
        "G6",
        "G7",
        "G21",
        "G24",
        "G26",
    }
    assert handoff_v2["exit_authorization"]["x3_code"] == "X3D_ALLOW_FINISH"


def test_targeting_writer_fails_closed_without_targeting_markdown(tmp_path: Path) -> None:
    import pytest
    from apps_research.integrations.apps_rg_handoff import (
        persist_apps_rg_targeting_brief_artifacts,
    )

    record = _FakeRecord(
        run_id="research-empty-md",
        topic="Anthropic",
        company_brief_text="   ",
        fec_run_context={"company_brief": {"company": "Anthropic"}},
    )
    with pytest.raises((ValueError, RuntimeError)):
        persist_apps_rg_targeting_brief_artifacts(
            record=record,
            target_company="Anthropic",
            target_role="Partner Architect",
            jd_text="Partner architecture JD",
            runs_root=tmp_path / "runs",
        )


def test_targeting_writer_fails_closed_on_stub_targeting_markdown(tmp_path: Path) -> None:
    import pytest
    from apps_research.integrations.apps_rg_handoff import (
        persist_apps_rg_targeting_brief_artifacts,
    )

    stub_text = "## JD Complement\n- Placeholder stub response offline template for Anthropic."
    record = _FakeRecord(
        run_id="research-stub-md",
        topic="Anthropic",
        company_brief_text=stub_text,
        fec_run_context={
            "company_brief": {
                "company": "Anthropic",
                "apps_rg_targeting_brief_sidecar": _sidecar_for(
                    stub_text,
                    trace_id="research-stub-md",
                ),
            }
        },
    )
    with pytest.raises((ValueError, RuntimeError)):
        persist_apps_rg_targeting_brief_artifacts(
            record=record,
            target_company="Anthropic",
            target_role="Partner Architect",
            jd_text="Partner architecture JD",
            runs_root=tmp_path / "runs",
        )

