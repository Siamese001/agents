"""Comprehensive End-to-End Live LLM Enforcement & Mock Elimination Test Suite."""

from __future__ import annotations

import os
import sys
from unittest import mock

import pytest

from agents.live_preflight import assert_engine_live_preflight, perform_live_preflight
import apps_lic.integrations.apps_research_bridge as prod_lic_bridge
from outreach_engine.tests.support.mock_apps_research_bridge import MockAppsResearchBridge
from apps_research.engines.research_retrieval_engine import InMemoryResearchStore
from apps_rg.l2_recipe.resume_generation_contract import MODE_STUB_RECEIPT
from apps_rg.runtime.judges.executive_summary_x1d import run_llm_judges
from apps_rg.runtime.live_judge_only_guard import (
    assert_production_cli_no_mock_judge_flags,
)
from apps_rg.runtime.providers.provider_run_mode import (
    AppsRgEnvelopeProviderResolutionError,
    classify_provider_run_mode,
)
from infrastructure.live_execution import (
    LiveExecutionError,
    api_key,
    key_fingerprint,
    reject_mock_environment,
    require_live_pipeline,
)
from infrastructure.sdks_mcps.drafting_model_ssot import CommercialLLMEgressBlocked


class TestWave1UnifiedCredentials:
    """Test Wave 1: Centralized credential resolution and mock environment detection."""

    def test_commercial_keys_are_never_resolved(self):
        env = {
            "OPENAI_API_KEY": "live-sample-openai-credential-12345",
            "ANTHROPIC_API_KEY": "live-sample-anthropic-credential-54321",
            "GOOGLE_API_KEY": "live-sample-google-credential-67890",
        }
        for provider in ("openai", "anthropic", "google", "gemini"):
            with pytest.raises(CommercialLLMEgressBlocked, match="FAIL_CLOSED_NO_COMMERCIAL_LLM"):
                api_key(provider, environ=env)

    def test_placeholder_credentials_also_fail_closed(self):
        for dummy in ("", "dummy", "fake", "placeholder", "sk-local-dev-key", "none", "null"):
            with pytest.raises(CommercialLLMEgressBlocked):
                api_key("openai", environ={"OPENAI_API_KEY": dummy})

    def test_rejects_mock_flags(self):
        for flag in ("APPS_RG_L2_FORCE_STUB", "APPS_RG_ALLOW_SINGLE_PATH_SELECTOR_BYPASS", "APPS_RG_MOCK_JUDGES"):
            with pytest.raises(LiveExecutionError, match="PROHIBITED_MOCK_ENV"):
                reject_mock_environment(environ={flag: "1"})

    def test_rejects_stub_provider_mode(self):
        with pytest.raises(LiveExecutionError, match="requests non-live execution"):
            reject_mock_environment(environ={"APPS_RG_L2_PROVIDER_MODE": "stub"})


class TestWave2ResumeEngineEnforcement:
    """Test Wave 2: Resume Graph Engine provider and judge live enforcement."""

    def test_classify_provider_forbids_cli_stub(self):
        with mock.patch("apps_rg.runtime.providers.provider_run_mode._pytest_active", return_value=False):
            with mock.patch("apps_rg.runtime.live_judge_only_guard.is_test_harness", return_value=False):
                with pytest.raises(AppsRgEnvelopeProviderResolutionError, match="cli_explicit_stub is forbidden"):
                    classify_provider_run_mode(cli_explicit_stub=True)

    def test_classify_provider_forbids_stub_contract(self):
        with mock.patch("apps_rg.runtime.providers.provider_run_mode._pytest_active", return_value=False):
            with mock.patch("apps_rg.runtime.live_judge_only_guard.is_test_harness", return_value=False):
                with pytest.raises(AppsRgEnvelopeProviderResolutionError, match="contract_mode='stub_receipt' is forbidden"):
                    classify_provider_run_mode(resume_artifact_contract_mode=MODE_STUB_RECEIPT)

    def test_run_llm_judges_forbids_mocked_in_production(self):
        with mock.patch("apps_rg.runtime.judges.executive_summary_x1d._is_test_environment", return_value=False):
            with pytest.raises(RuntimeError, match="MOCK_JUDGE_FORBIDDEN"):
                run_llm_judges(
                    resume_display_text="Candidate Profile Text",
                    claim_ledger=[],
                    mode="mocked",
                    judge_keys=["openai_chatgpt"],
                )

    def test_cli_flags_reject_mock_judges(self):
        with pytest.raises(SystemExit) as exc:
            assert_production_cli_no_mock_judge_flags(["python", "-m", "apps_rg", "--mock-judges"])
        assert exc.value.code == 2


class TestWave3ResearchEngineEnforcement:
    """Test Wave 3: Research Engine live embedding and source discovery."""

    def test_research_store_embeds_locally_without_a_commercial_key(self):
        store = InMemoryResearchStore()
        with mock.patch.dict(os.environ, {"PYTEST_CURRENT_TEST": "", "APPS_RG_TEST_HARNESS": ""}):
            with mock.patch("sys.modules", {k: v for k, v in sys.modules.items() if k != "pytest"}):
                with mock.patch(
                    "infrastructure.live_execution.api_key", side_effect=AssertionError("asked for an API key")
                ) as api_key:
                    vector = store._mock_embed("governed agentic platform")
                    repeat = InMemoryResearchStore()._mock_embed("governed agentic platform")
                    other = store._mock_embed("insurance underwriting analytics")
        api_key.assert_not_called()
        assert len(vector) == 1024
        assert sum(x * x for x in vector) == pytest.approx(1.0, abs=1e-6)
        assert vector == repeat
        assert vector != other


class TestWave4OutreachEngineEnforcement:
    """Test Wave 4: Outreach Engine live bridge and generation enforcement."""

    def test_mock_research_bridge_forbidden_in_production(self):
        with mock.patch.dict(os.environ, {"PYTEST_CURRENT_TEST": "", "APPS_RG_TEST_HARNESS": ""}):
            with mock.patch("sys.modules", {k: v for k, v in sys.modules.items() if k != "pytest"}):
                with pytest.raises(RuntimeError, match="MOCK_BRIDGE_FORBIDDEN"):
                    MockAppsResearchBridge()


class TestWave5UnifiedCLIPreflight:
    """Test Wave 5: Unified CLI preflight validation across all platforms."""

    def test_preflight_blocks_commercial_providers(self):
        env = {
            "OPENAI_API_KEY": "live-sample-openai-credential-99999",
            "ANTHROPIC_API_KEY": "live-sample-anthropic-credential-88888",
            "GOOGLE_API_KEY": "live-sample-google-credential-77777",
        }
        with mock.patch.dict(os.environ, env):
            for provider in ("openai", "anthropic", "google"):
                with pytest.raises(CommercialLLMEgressBlocked, match="FAIL_CLOSED_NO_COMMERCIAL_LLM"):
                    perform_live_preflight(providers=(provider,))
