"""Unit tests for Wave 4: Outreach Engine Live Bridge & Generation Enforcement."""

from __future__ import annotations

import os
import sys
from unittest import mock

import pytest

import apps_lic.integrations.apps_research_bridge as prod_lic_bridge
import apps_rg.integrations.apps_research_bridge as prod_rg_bridge
from outreach_engine.tests.support.mock_apps_research_bridge import MockAppsResearchBridge


def test_production_bridges_do_not_export_mock_classes():
    """Verify production research bridge modules expose zero Mock* symbols."""
    assert not hasattr(prod_lic_bridge, "MockAppsResearchBridge")
    assert not hasattr(prod_lic_bridge, "_CANONICAL_MOCK_BRIEF")
    assert not hasattr(prod_rg_bridge, "MockAppsResearchBridge")


def test_mock_apps_research_bridge_fails_in_production():
    """Verify quarantined test-support MockAppsResearchBridge still fails closed outside test harnesses."""
    with mock.patch.dict(os.environ, {"PYTEST_CURRENT_TEST": "", "APPS_RG_TEST_HARNESS": ""}):
        with mock.patch("sys.modules", {k: v for k, v in sys.modules.items() if k != "pytest"}):
            with pytest.raises(RuntimeError, match="MOCK_BRIDGE_FORBIDDEN"):
                MockAppsResearchBridge()
