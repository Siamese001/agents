"""SSOT parity + resolution tests for apps_rg section model identity."""

from __future__ import annotations

import pytest

import apps_rg.runtime.section_model_limits as sml
from infrastructure.sdks_mcps.openai_cli_judge_pairing import load_openai_cli_judge_pairing

_OPENAI_CLI_SELECTOR = load_openai_cli_judge_pairing().selector().model


def _yaml_data() -> dict:
    import yaml

    return yaml.safe_load(sml._PROVIDER_PROFILES_PATH.read_text(encoding="utf-8"))


def _yaml_claude_section_model(section_id: str) -> str:
    return _yaml_data()["profiles"]["external_claude_generator"]["model_by_section"][section_id]


def test_generation_profiles_have_no_default_model() -> None:
    profiles = _yaml_data()["profiles"]
    assert "default_model" not in profiles["external_claude_generator"]
    assert "default_model" not in profiles["external_openai_generator"]
    assert all(profile.get("provider_class") != "local_vllm" for profile in profiles.values())


def test_explicit_section_effort_map() -> None:
    expected = {
        "competencies": "medium",
        "slalom_bullets": "medium",
        "unify_bullets": "medium",
        "ibm_bullets": "medium",
        "insurtech_bullets": "medium",
        "headline": "medium",
        "executive_summary": "high",
        "slalom_narrative": "high",
        "unify_narrative": "high",
        "ibm_narrative": "high",
        "insurtech_narrative": "high",
    }
    assert {
        section_id: sml.resolve_section_generation_effort(section_id)
        for section_id in expected
    } == expected


def test_explicit_claude_section_pins() -> None:
    for section_id in (
        "slalom_bullets",
        "unify_bullets",
        "ibm_bullets",
        "insurtech_bullets",
        "ey_bullets",
        "headline",
    ):
        assert (
            sml.resolve_section_generation_model(section_id)
            == _yaml_claude_section_model(section_id)
            == "claude-sonnet-5-6"
        )
    for section_id in ("executive_summary", "competencies"):
        assert (
            sml.resolve_section_generation_model(section_id)
            == _yaml_claude_section_model(section_id)
            == "claude-opus-5-6"
        )


def test_narrative_sections_pin_keyless_claude_sonnet() -> None:
    assert "model_by_section" not in _yaml_data()["profiles"]["external_openai_generator"]
    for section_id in (
        "slalom_narrative",
        "unify_narrative",
        "ibm_narrative",
        "insurtech_narrative",
        "ey_narrative",
    ):
        assert (
            sml.resolve_section_generation_model(section_id)
            == _yaml_claude_section_model(section_id)
            == "claude-sonnet-5-6"
        )
        # The external_openai label owns no pins: it resolves the lane's keyless Claude CLI pin.
        assert sml.external_openai_generation_model(section_id=section_id) == "claude-sonnet-5-6"
        assert (
            sml.resolve_section_generation_effort(
                section_id, provider_profile="external_openai"
            )
            == "high"
        )


def test_missing_section_id_fails_closed() -> None:
    with pytest.raises(sml.SectionModelSSOTError):
        sml.resolve_section_generation_model(None)
    with pytest.raises(sml.SectionModelSSOTError):
        sml.external_claude_generation_model({})
    with pytest.raises(sml.SectionModelSSOTError):
        sml.external_openai_generation_model(section_id="unknown_section")
    with pytest.raises(sml.SectionModelSSOTError):
        sml.resolve_section_generation_effort(None)
    with pytest.raises(sml.SectionModelSSOTError):
        sml.resolve_section_generation_effort("unknown_section")


def test_env_override_is_ignored_for_explicit_section() -> None:
    env = {"APPS_RG_EXTERNAL_CLAUDE_MODEL": "claude-zzz-9"}
    assert sml.resolve_section_generation_model("competencies", env) == "claude-opus-5-6"


def test_openai_model_source_reports_only_configured_section() -> None:
    assert (
        sml.external_openai_generation_model_source("unify_narrative")
        == "apps_rg/config/provider_profiles.yaml:profiles.external_claude_generator.model_by_section.unify_narrative"
    )
    with pytest.raises(sml.SectionModelSSOTError):
        sml.external_openai_generation_model_source("unknown_section")


def test_anthropic_limit_preflight_keeps_keyless_ide_pins() -> None:
    """Keyless: no keyed backup pins exist, so a limit signal keeps every lane on its IDE pin."""
    env = {"APPS_RG_ANTHROPIC_LIMIT_PREFLIGHT": "credit balance too low"}
    openai = _yaml_data()["profiles"]["external_openai_generator"]
    assert "anthropic_limit_backup_model_by_section" not in openai
    assert "anthropic_limit_backup_effort_by_section" not in openai

    for section_id in ("competencies", "headline", "executive_summary"):
        assert sml.resolve_section_generation_model(
            section_id,
            env,
            provider_profile="external_openai",
        ) == _yaml_claude_section_model(section_id)
        assert sml.resolve_section_generation_effort(
            section_id,
            env,
            provider_profile="external_openai",
        ) == sml.resolve_section_generation_effort(section_id)


def test_selector_models_are_explicit_and_advisory() -> None:
    assert sml.resolve_selector_provider_model("competencies_graph_pool_selector") == (
        "anthropic_claude",
        _OPENAI_CLI_SELECTOR,
        "apps_rg/config/provider_profiles.yaml:selector_models.competencies_graph_pool_selector.model",
    )
    assert (
        sml.resolve_selector_reasoning_effort("competencies_graph_pool_selector")
        == "low"
    )
    assert sml.resolve_selector_provider_model("employment_bullet_pool_selector") == (
        "anthropic_claude",
        _OPENAI_CLI_SELECTOR,
        "apps_rg/config/provider_profiles.yaml:selector_models.employment_bullet_pool_selector.model",
    )
    assert sml.resolve_selector_reasoning_effort("employment_bullet_pool_selector") == "low"


def test_anthropic_limit_preflight_keeps_selector_on_ide_pin() -> None:
    env = {"APPS_RG_ANTHROPIC_LIMIT_PREFLIGHT": "credit balance too low"}
    selector = _yaml_data()["selector_models"]["employment_bullet_pool_selector"]
    assert "anthropic_limit_backup" not in selector

    provider, model, source = sml.resolve_selector_provider_model(
        "employment_bullet_pool_selector", env
    )

    assert (provider, model) == (selector["provider_key"], selector["model"])
    assert source.endswith("employment_bullet_pool_selector.model")
    assert (
        sml.resolve_selector_reasoning_effort(
            "employment_bullet_pool_selector", env
        )
        == selector["reasoning_effort"]
    )


def test_missing_yaml_fails_closed(monkeypatch, tmp_path) -> None:
    monkeypatch.setattr(sml, "_PROVIDER_PROFILES_PATH", tmp_path / "nope.yaml")
    with pytest.raises(sml.SectionModelSSOTError):
        sml.resolve_section_generation_model("competencies")


def test_malformed_yaml_fails_closed(monkeypatch, tmp_path) -> None:
    bad = tmp_path / "provider_profiles.yaml"
    bad.write_text("{ not: : valid yaml", encoding="utf-8")
    monkeypatch.setattr(sml, "_PROVIDER_PROFILES_PATH", bad)
    with pytest.raises(sml.SectionModelSSOTError):
        sml.resolve_section_generation_model("competencies")
