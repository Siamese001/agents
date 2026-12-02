"""Tests for live apps_research services and type validation contracts."""

from __future__ import annotations

import sys
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

REPO_ROOT = Path(__file__).resolve().parents[4]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))


@pytest.mark.unit
class TestResearchServices:
    """Test live apps_research services."""

    @patch("apps_research.services.repo_signal_service.RepoSignalAdapter")
    def test_repo_signal_service_collect(self, mock_adapter: MagicMock) -> None:
        """Test RepoSignalService collect."""
        from apps_research.services.repo_signal_service import RepoSignalService

        mock_shared = MagicMock()
        mock_shared.captured_at = "2024-01-01"
        mock_shared.adg = {}
        mock_shared.tests = {}
        mock_shared.ci = {}
        mock_shared.governance = {}
        mock_shared.provenance = {}
        mock_shared.baseline = {}

        mock_adapter.return_value.collect.return_value = mock_shared

        service = RepoSignalService()
        snapshot = service.collect()
        assert snapshot.captured_at == "2024-01-01"


@pytest.mark.unit
class TestResearchTypesValidation:
    """Validators for SourceEntry and ResearchRequest contracts."""

    def test_source_entry_rejects_invalid_url_scheme(self) -> None:
        """SourceEntry.validate_url raises for ftp:// scheme."""
        from pydantic import ValidationError
        from apps_research.types.research_types import SourceEntry

        with pytest.raises(ValidationError, match="url scheme"):
            SourceEntry(source_id="abc123", title="Test", url="ftp://bad.example.com")

    def test_source_entry_accepts_https_url(self) -> None:
        """SourceEntry accepts https URL."""
        from apps_research.types.research_types import SourceEntry

        entry = SourceEntry(source_id="abc123", title="Test", url="https://example.com/page")
        assert entry.url == "https://example.com/page"

    def test_source_entry_accepts_empty_url(self) -> None:
        """SourceEntry allows empty url (optional field)."""
        from apps_research.types.research_types import SourceEntry

        entry = SourceEntry(source_id="abc123", title="Test", url="")
        assert entry.url == ""

    def test_request_trace_id_rejects_unsafe_chars(self) -> None:
        """validate_trace_id raises for spaces/special chars."""
        from pydantic import ValidationError
        from apps_research.types.research_types import ResearchRequest

        with pytest.raises(ValidationError, match="trace_id"):
            ResearchRequest(topic="AI safety", trace_id="bad id with spaces!")

    def test_request_trace_id_accepts_valid_id(self) -> None:
        """validate_trace_id accepts hex-like trace ID."""
        from apps_research.types.research_types import ResearchRequest

        req = ResearchRequest(topic="AI safety", trace_id="abc123def456")
        assert req.trace_id == "abc123def456"

    def test_request_comparison_subjects_filters_empty(self) -> None:
        """validate_comparison_subjects drops blank entries."""
        from apps_research.types.research_types import ResearchRequest

        req = ResearchRequest(topic="AI safety", comparison_subjects=["GPT-4", "  ", "Claude"])
        assert req.comparison_subjects == ["GPT-4", "Claude"]
