"""Test-double bridge for apps_rg research boundary (quarantined under tests/support/)."""

from __future__ import annotations

import hashlib
import os
import sys
import uuid
from pathlib import Path
from typing import Any

from apps_rg.integrations.apps_research_bridge import (
    AppsResearchBridge,
    EvidenceItem,
)


class MockAppsResearchBridge(AppsResearchBridge):
    """Test-only apps_research bridge double (strictly forbidden in production runtime)."""

    def __init__(
        self,
        *,
        is_blocked: bool = False,
        block_reason: str = "",
        is_stale: bool = False,
        evidence_items: list[EvidenceItem] | None = None,
        confidence_score: float = 0.85,
        company_brief_text: str = "",
        apps_research_handoff_envelope: dict[str, Any] | None = None,
        capability_ref: str = "apps_research.v1",
        artifact_runs_root: Path | None = None,
    ) -> None:
        if not (
            bool(os.environ.get("PYTEST_CURRENT_TEST", "").strip())
            or ("pytest" in sys.modules)
            or (os.environ.get("APPS_RG_TEST_HARNESS", "").strip() == "1")
        ):
            raise RuntimeError(
                "MOCK_BRIDGE_FORBIDDEN: MockAppsResearchBridge is strictly forbidden in production runtime. "
                "Use live AppsResearchBridge or supply an authorized briefing artifact."
            )
        super().__init__(
            capability_ref=capability_ref,
            artifact_runs_root=artifact_runs_root,
        )
        self._mock_blocked = is_blocked
        self._mock_block_reason = block_reason
        self._mock_stale = is_stale
        self._mock_evidence = evidence_items or [
            EvidenceItem(
                source_id="mock-ev-000",
                label="Mock company overview",
                uri="sha256:mockev000",
                source_type="company_brief",
                field_ref="company_brief",
                confidence=confidence_score,
            )
        ]
        self._mock_confidence = confidence_score
        self._mock_handoff_envelope = apps_research_handoff_envelope
        self._mock_brief = company_brief_text or (
            "Mock Co (MOCK) - SVP IT Strategy targeting brief\n"
            "| SVP IT Strategy | comp band | Reports to CIO (2026) |\n\n"
            "=== STRATEGIC MANDATE ===\n"
            "- Mid-cap insurer scaling distribution after carrier roll-ups\n"
            "- Role anchors platform consolidation across acquired books\n"
            "- 2025 cloud-core migration shifts spend to data services\n"
            "- Central tension: federated speed versus enterprise control\n\n"
            "=== LEADERSHIP ===\n"
            "- CEO drives acquisitive growth with disciplined integration\n"
            "- CIO mandate: unify policy systems onto one platform\n"
            "- CDO mandate: build governed shared data backbone\n\n"
            "=== TECH & AI PLATFORM ===\n"
            "- Mainframe-to-cloud core underway across business units\n"
            "- Integration debt from acquisitions slows new product launch\n"
            "- Peers investing in agentic underwriting assistance\n\n"
            "=== BUSINESS CONTEXT (JD alignment hooks) ===\n"
            "- Commercial lines: margin focus after rate hardening\n"
            "- Personal lines: retention pressure from direct carriers\n"
            "- Data priority: unify claims and policy for analytics\n"
            "- Culture: pragmatic, integration-heavy operating model\n\n"
            "=== EXEC SUMMARY FRAMING (not proof) ===\n"
            "- Deliver one platform that absorbs acquired books faster\n"
            "- Mirror CIO push for governed consolidation, not features\n"
            "- 12-month win: single rated quote path live in two units\n"
        )

    def _invoke_apps_research(self, **_kwargs: Any) -> Any:
        class _MockRaw:
            pass

        raw = _MockRaw()
        raw.is_blocked = self._mock_blocked
        raw.block_reason = self._mock_block_reason
        raw.is_stale = self._mock_stale
        raw.age_days = 0.0
        raw.evidence_items = list(self._mock_evidence)
        raw.confidence_score = self._mock_confidence
        raw.run_id = str(uuid.uuid4())
        raw.parent_run_id = str(_kwargs.get("run_id") or raw.run_id)
        raw.request_id = str(_kwargs.get("request_id") or raw.run_id)
        raw.trace_root = str(
            _kwargs.get("trace_root") or _kwargs.get("trace_id") or raw.run_id
        )
        raw.tenant_id = str(_kwargs.get("tenant_id") or "apps_research")
        raw.company_brief_text = self._mock_brief
        raw.support_coverage = self._mock_confidence
        self._mock_provider_trace_id = raw.trace_root
        self._mock_provider_run_id = raw.run_id
        raw.fec_run_context = {
            "company_brief": {
                "apps_rg_targeting_brief_sidecar": self._mock_sidecar(raw.company_brief_text),
            }
        }
        return raw

    def _mock_sidecar(self, brief_text: str) -> dict[str, Any]:
        if self._mock_handoff_envelope:
            upstream = self._mock_handoff_envelope.get("upstream_sidecar")
            if isinstance(upstream, dict):
                return upstream
        from apps_research.config.model_pins import (
            apps_rg_handoff_judge_pin,
            company_brief_generation_pin,
        )

        normalized = str(brief_text or "").strip()
        generation_pin = company_brief_generation_pin()
        judge_pin = apps_rg_handoff_judge_pin()
        trace_id = str(getattr(self, "_mock_provider_trace_id", "") or "mock-trace")
        run_id = str(getattr(self, "_mock_provider_run_id", "") or "mock-run")

        def provider_fixture(pin: Any, suffix: str) -> dict[str, Any]:
            return {
                "schema_version": "apps_research.provider_attempt_validation.v1",
                "gateway_id": "apps_research.provider_gateway_v1",
                "evidence_class": "TEST_FIXTURE",
                "role": pin.role,
                "provider": pin.provider,
                "requested_model": pin.model,
                "observed_model": pin.model,
                "reasoning_effort": pin.reasoning_effort,
                "attempt_id": f"mock-attempt-{suffix}",
                "logical_attempt_id": f"{run_id}:logical:{suffix}",
                "transport_attempt_id": f"{run_id}:logical:{suffix}:transport:1",
                "run_id": run_id,
                "trace_id": trace_id,
                "request_digest": suffix * 64,
                "provider_response_id": f"mock-response-{suffix}",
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
                "ledger_event_digest": suffix * 64,
                "usage": {},
            }

        generation_evidence = provider_fixture(generation_pin, "a")
        judge_evidence = provider_fixture(judge_pin, "b")
        return {
            "schema_version": "apps_research.apps_rg_targeting_brief_sidecar/v1",
            "company_name": "Mock Co",
            "generation_provider": generation_pin.provider,
            "generation_model_requested": generation_pin.model,
            "generation_model": generation_pin.model,
            "generation_reasoning_effort": generation_pin.reasoning_effort,
            "generation_model_observation_status": "OBSERVED_PROVIDER_RESPONSE",
            "generation_provider_evidence": generation_evidence,
            "provider_call_attempted": True,
            "generation_token_budget": 2048,
            "judge_name": judge_pin.provider_key,
            "judge_model": judge_pin.model,
            "briefing_semantic_score": 0.91,
            "semantic_gate_mode": "model_backed_llm_judge",
            "handoff_eligible": bool(normalized),
            "reason": "ok" if normalized else "missing_mock_brief",
            "x2_judge_receipt": {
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
                "provider_evidence": judge_evidence,
            },
            "role_archetype": "it_strategy",
            "required_sections_present": ["strategic mandate"],
            "missing_sections": [],
            "source_families_present": ["overview"],
            "source_families_missing": [],
            "signal_terms_present": ["platform"],
            "signal_terms_missing": [],
            "source_register": [{"family": "overview", "has_content": True}],
            "brief_text_sha256": hashlib.sha256(normalized.encode("utf-8")).hexdigest(),
        }


__all__ = ["MockAppsResearchBridge"]
