"""W2 SSOT parity guard (plan apps-rg-config-ssot-consolidation): provider_profiles.yaml
``judge_models`` is the source-of-record for per-tier proof-judge models."""
from __future__ import annotations

from pathlib import Path

import yaml

from apps_rg.repository_layout import resolve_apps_rg_path
from infrastructure.sdks_mcps.openai_cli_judge_pairing import load_openai_cli_judge_pairing
from apps_rg.runtime.judges.section_judge_profile import (
    SectionJudgeProfileSSOTError,
    _ENHANCED_PROFILE,
    _STANDARD_PROFILE,
)

_YAML = resolve_apps_rg_path(
    Path(__file__).resolve().parents[3], "config", "provider_profiles.yaml"
)


def _judge_models() -> dict:
    data = yaml.safe_load(_YAML.read_text(encoding="utf-8"))
    return (data or {}).get("judge_models") or {}


def test_judge_models_block_present_and_complete():
    jm = _judge_models()
    assert set(jm) >= {"enhanced", "standard"}
    for tier in ("enhanced", "standard"):
        assert set(jm[tier]) == {"slot1_judge", "openai_chatgpt"}
        assert jm[tier]["slot1_judge"] == load_openai_cli_judge_pairing().slot1(tier).model
        assert jm[tier]["openai_chatgpt"] == load_openai_cli_judge_pairing().slot2().model


def test_code_profiles_do_not_carry_model_fallbacks():
    """Profiles can carry env metadata, but model IDs live in provider_profiles.yaml."""
    for profile in (*_ENHANCED_PROFILE.values(), *_STANDARD_PROFILE.values()):
        assert "profile_defaults" not in profile


def test_yaml_enhanced_covers_code_profile_providers():
    jm = _judge_models()["enhanced"]
    assert set(jm) >= set(_ENHANCED_PROFILE)


def test_yaml_standard_covers_code_profile_providers():
    jm = _judge_models()["standard"]
    assert set(jm) >= set(_STANDARD_PROFILE)


def test_resolver_sources_enhanced_gemini_from_yaml_when_env_absent(monkeypatch):
    # Under external_api (unit default) and ide_cli alike, Slot 1 sources directly from judge_models:
    # the executive summary is drafted by Claude, so the OpenAI CLI Slot 1 judge has no writer family to avoid.
    from apps_rg.runtime.judges.section_judge_profile import resolve_section_proof_judge_model

    res = resolve_section_proof_judge_model("executive_summary", "slot1_judge", environ={})
    assert res.model_actual == _judge_models()["enhanced"]["slot1_judge"]
    assert res.model_source == "yaml_judge_models"
    assert not res.blocked

    monkeypatch.setenv("APPS_RG_JUDGE_TRANSPORT", "ide_cli")
    exec_res = resolve_section_proof_judge_model("executive_summary", "slot1_judge", environ={})
    assert exec_res.model_actual == load_openai_cli_judge_pairing().slot1("enhanced").model
    assert exec_res.model_source == "yaml_judge_models"
    assert not exec_res.blocked

    nar_res = resolve_section_proof_judge_model("unify_narrative", "slot1_judge", environ={})
    assert nar_res.model_actual == _judge_models()["standard"]["slot1_judge"]
    assert nar_res.model_source == "yaml_judge_models"
    assert not nar_res.blocked


def test_resolver_rejects_anthropic_as_unknown_proof_provider():
    from apps_rg.runtime.judges.section_judge_profile import resolve_section_proof_judge_model

    res = resolve_section_proof_judge_model("unify_narrative", "anthropic_claude", environ={})
    assert res.model_actual == ""
    assert res.model_source == "unknown_provider"
    assert res.blocked
    assert res.proof_eligible_judge is False


def test_missing_judge_model_ssot_entry_fails_closed(monkeypatch):
    from apps_rg.runtime.judges import section_judge_profile as sjp

    monkeypatch.setattr(sjp, "_yaml_judge_models", lambda: {"enhanced": {}, "standard": {}})
    try:
        sjp.resolve_section_proof_judge_model("executive_summary", "openai_chatgpt", environ={})
    except SectionJudgeProfileSSOTError:
        return
    raise AssertionError("missing judge model SSOT entry did not fail closed")
