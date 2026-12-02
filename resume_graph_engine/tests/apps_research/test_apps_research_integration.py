"""End-to-End Integration Tests — apps_research config and trace contracts."""

from __future__ import annotations

from apps_research.config.agent_spec_config import load_research_specs


class TestAppsResearchIntegration:
    """Integration tests for apps_research."""

    def test_config_loading(self) -> None:
        """Test that config loads with lifecycle trace integration."""
        specs = load_research_specs()
        assert specs is not None
        assert specs.version == "1.0.0"
        assert len(specs.artifact_modes) > 0

    def test_config_has_trace_integration(self) -> None:
        """Verify config has lifecycle trace contract integration."""
        from apps_research.config import agent_spec_config

        assert hasattr(agent_spec_config.trace_contract, "_emit_applies_guardrail")
        assert hasattr(agent_spec_config, "ResearchAgentSpecs")
