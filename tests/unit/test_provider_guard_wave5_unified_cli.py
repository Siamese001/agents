"""Unit tests for Wave 5: Unified CLI Preflight & Orchestration Hardening."""

from __future__ import annotations

import os
import sys
from unittest import mock

import pytest

from agents.live_preflight import (
    assert_engine_live_preflight,
    perform_live_preflight,
)
from infrastructure.live_execution import LiveExecutionError
from infrastructure.sdks_mcps.drafting_model_ssot import CommercialLLMEgressBlocked


def test_perform_live_preflight_rejects_mock_flag():
    """Verify live preflight fails closed when APPS_RG_L2_FORCE_STUB=1 is set."""
    with mock.patch.dict(os.environ, {"APPS_RG_L2_FORCE_STUB": "1"}):
        with pytest.raises(LiveExecutionError, match="PROHIBITED_MOCK_ENV"):
            perform_live_preflight(providers=("openai",))


def test_perform_live_preflight_rejects_missing_key():
    """Verify live preflight fails closed for a commercial provider when no key is set."""
    with mock.patch.dict(os.environ, {"OPENAI_API_KEY": ""}, clear=True):
        with pytest.raises(CommercialLLMEgressBlocked, match="FAIL_CLOSED_NO_COMMERCIAL_LLM"):
            perform_live_preflight(providers=("openai",))


def test_perform_live_preflight_blocks_commercial_provider_even_with_key():
    """Verify live preflight never resolves a commercial key, even when one is exported."""
    openai_key = "live-sample-openai-credential-54321"
    with mock.patch.dict(os.environ, {"OPENAI_API_KEY": openai_key, "APPS_RG_L2_FORCE_STUB": ""}):
        with pytest.raises(CommercialLLMEgressBlocked, match="FAIL_CLOSED_NO_COMMERCIAL_LLM"):
            perform_live_preflight(providers=("openai",))


def test_assert_engine_live_preflight_in_production():
    """Verify assert_engine_live_preflight raises in production when mock flags exist."""
    with mock.patch("agents.live_preflight._is_test_mode", return_value=False):
        with mock.patch.dict(os.environ, {"APPS_RG_L2_FORCE_STUB": "1"}):
            with pytest.raises(LiveExecutionError, match="PROHIBITED_MOCK_ENV"):
                assert_engine_live_preflight("agents resume", providers=("openai",))


def test_is_test_mode_rejects_apps_rg_test_harness_outside_pytest():
    """Verify APPS_RG_TEST_HARNESS does not enable test mode outside pytest."""
    from agents.live_preflight import _is_test_mode

    with mock.patch.dict(os.environ, {"PYTEST_CURRENT_TEST": "", "APPS_RG_TEST_HARNESS": "1"}):
        with mock.patch("sys.modules", {k: v for k, v in sys.modules.items() if k != "pytest"}):
            assert not _is_test_mode()


def test_apps_rg_cli_fails_closed_on_preflight_import_error():
    """Verify apps_rg CLI exits with code 2 if preflight import fails."""
    import sys
    from apps_rg.__main__ import main

    with mock.patch.dict(os.environ, {"OPENAI_API_KEY": "test-live-key-sample-12345"}):
        with mock.patch.dict(sys.modules, {"agents.live_preflight": None}):
            ret = main(["run"])
            assert ret == 2


def test_apps_lic_cli_fails_closed_on_preflight_import_error():
    """Verify apps_lic CLI exits with code 2 if preflight import fails."""
    import sys
    from apps_lic.__main__ import main

    with mock.patch.dict(os.environ, {"OPENAI_API_KEY": "test-live-key-sample-12345"}):
        with mock.patch.dict(sys.modules, {"agents.live_preflight": None}):
            ret = main(["run"])
            assert ret == 2
