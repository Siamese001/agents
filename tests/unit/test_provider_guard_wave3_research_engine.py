"""Unit tests for Wave 3: Research Engine Live Retrieval Enforcement."""

from __future__ import annotations

import os
import sys
from unittest import mock

import pytest

from apps_research.engines.research_retrieval_engine import InMemoryResearchStore


def test_in_memory_research_store_rejects_mock_embed_in_production() -> None:
    """Verify InMemoryResearchStore._mock_embed fails closed in production."""
    store = InMemoryResearchStore()
    with mock.patch.dict(os.environ, {"PYTEST_CURRENT_TEST": "", "APPS_RG_TEST_HARNESS": ""}):
        with mock.patch("sys.modules", {k: v for k, v in sys.modules.items() if k != "pytest"}):
            with mock.patch("infrastructure.live_execution.api_key", side_effect=Exception("Missing key")):
                with pytest.raises(RuntimeError, match="LIVE_EMBEDDING_REQUIRED"):
                    store._mock_embed("test research content")
