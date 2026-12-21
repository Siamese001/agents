"""Tests for OutreachModelRegistry SSOT and provider profiles configuration."""

from __future__ import annotations

import pytest

from apps_model_telemetry.pricing import get_model_pricing, price_usage
from apps_lic.runtime.model_registry import (
    OutreachModelPin,
    OutreachModelRegistry,
    OutreachModelRegistryError,
)
from infrastructure.sdks_mcps.openai_cli_judge_pairing import load_openai_cli_judge_pairing

PAIRING = load_openai_cli_judge_pairing()


def test_model_registry_load_profiles() -> None:
    OutreachModelRegistry.clear_cache()
    profiles = OutreachModelRegistry.get_profiles()
    assert isinstance(profiles, dict)
    assert profiles.get("provider_profile_registry_id") == "outreach_engine::provider_profiles::v1"
    assert "profiles" in profiles


def test_model_registry_role_lookups() -> None:
    OutreachModelRegistry.clear_cache()
    pin = OutreachModelRegistry.get_model_pin("executive_outreach_generator")
    assert isinstance(pin, OutreachModelPin)
    # Operator policy 12/13/2026: an approved Claude model drafts through the keyless Claude CLI, no backup lane.
    assert pin.provider == "anthropic"
    assert pin.model == "claude-sonnet-5-5"
    assert pin.transport == "claude_cli"
    assert pin.backup_provider == ""
    assert pin.backup_model == ""
    assert pin.reasoning_effort == "medium"
    assert pin.thinking_budget_tokens == 2048
    assert pin.proof_eligible is False

    # Convenience accessors
    assert OutreachModelRegistry.get_model_for_role("executive_outreach_generator") == "claude-sonnet-5-5"
    assert OutreachModelRegistry.get_provider_for_role("executive_outreach_generator") == "anthropic"
    assert OutreachModelRegistry.get_effort_for_role("executive_outreach_generator") == "medium"
    assert OutreachModelRegistry.get_thinking_budget_for_role("executive_outreach_generator") == 2048

    # apps_research owns and executes the research lanes, so outreach keeps no copy of their pins.
    for research_role in ("company_brief_generation", "handoff_judge"):
        with pytest.raises(OutreachModelRegistryError):
            OutreachModelRegistry.get_model_pin(research_role)
    # Every judge runs on the keyless OpenAI CLI with the model and effort of its shared-pairing role.
    assert OutreachModelRegistry.get_model_for_role("rubric_judge_panel") == PAIRING.slot1("standard").model
    assert OutreachModelRegistry.get_effort_for_role("rubric_judge_panel") == PAIRING.slot1("standard").effort
    assert OutreachModelRegistry.is_advisory_only_role("rubric_judge_panel") is True
    assert OutreachModelRegistry.is_proof_eligible_role("rubric_judge_panel") is False

    p_judge, s_judge = OutreachModelRegistry.get_x1d_proof_judge_pins()
    assert (p_judge.pairing_role, p_judge.judge_tier) == ("slot1", "enhanced")
    assert p_judge.model == PAIRING.slot1("enhanced").model
    assert p_judge.transport == "openai_cli"
    assert p_judge.proof_eligible is True
    assert p_judge.reasoning_effort == PAIRING.slot1("enhanced").effort
    assert p_judge.thinking_budget_tokens == 1024
    assert s_judge.pairing_role == "slot2"
    assert s_judge.model == PAIRING.slot2().model
    assert s_judge.transport == "openai_cli"
    assert s_judge.proof_eligible is True
    assert s_judge.reasoning_effort == PAIRING.slot2().effort
    assert s_judge.thinking_budget_tokens == 1024
    assert (p_judge.pairing_role, s_judge.pairing_role) == ("slot1", "slot2")


def _write_profiles(tmp_path, judge_row: str):
    import yaml

    from apps_lic.runtime import model_registry as mr

    base = yaml.safe_load(mr.OutreachModelRegistry._resolve_config_path().read_text(encoding="utf-8"))
    base["profiles"]["x1d_proof_judge_primary"] = yaml.safe_load(judge_row)
    path = tmp_path / "provider_profiles.yaml"
    path.write_text(yaml.safe_dump(base), encoding="utf-8")
    return path


@pytest.mark.parametrize(
    "judge_row",
    [
        # A judge profile may not spell a model next to its pairing role (two sources of truth).
        "{provider: openai, transport: openai_cli, pairing_role: slot1, judge_tier: enhanced, model: gpt-5.6-sol}",
        # Nor an effort: the pairing owns it.
        "{provider: openai, transport: openai_cli, pairing_role: slot1, judge_tier: enhanced, reasoning_effort: low}",
        # Slot 1 needs a judge tier; unknown roles and tiers fail closed.
        "{provider: openai, transport: openai_cli, pairing_role: slot1}",
        "{provider: openai, transport: openai_cli, pairing_role: slot3}",
        "{provider: openai, transport: openai_cli, pairing_role: slot2, judge_tier: enhanced}",
        # The declared provider must match the pairing model's family.
        "{provider: google, transport: openai_cli, pairing_role: slot2}",
        # A tier without a pairing role is meaningless.
        "{provider: openai, transport: openai_cli, model: gpt-5.6-sol, judge_tier: enhanced}",
    ],
)
def test_judge_profiles_resolve_only_through_the_openai_cli_pairing(tmp_path, judge_row: str) -> None:
    OutreachModelRegistry.clear_cache()
    path = _write_profiles(tmp_path, judge_row)
    with pytest.raises(OutreachModelRegistryError):
        OutreachModelRegistry.get_model_pin("x1d_proof_judge_primary", path)
    OutreachModelRegistry.clear_cache()


def test_model_registry_cross_family_orthogonality_and_pricing() -> None:
    OutreachModelRegistry.clear_cache()
    # Claude (anthropic) drafter -> both OpenAI CLI (openai) X1D judges are orthogonal
    assert OutreachModelRegistry.verify_cross_family_orthogonality(
        "anthropic", "x1d_proof_judge_primary"
    ) is True
    assert OutreachModelRegistry.verify_cross_family_orthogonality(
        "anthropic", "x1d_proof_judge_secondary"
    ) is True
    # Advisory selector is never eligible for X1D proof judging
    assert OutreachModelRegistry.verify_cross_family_orthogonality(
        "openai", "rubric_judge_panel"
    ) is False
    # A same-family (openai) writer is never orthogonal to the OpenAI CLI judges
    assert OutreachModelRegistry.verify_cross_family_orthogonality(
        "openai", "x1d_proof_judge_secondary"
    ) is False

    # Judge lanes are OpenAI CLI models priced as the keyless subscription CLI ($0.00 marginal cost, but priced:
    # an unpriced model would return None); a judge role resolves its price through the shared pairing.
    for role_or_model in (
        "rubric_judge_panel",
        "x1d_proof_judge_primary",
        "x1d_proof_judge_secondary",
        *PAIRING.judge_models(),
    ):
        pricing, version = get_model_pricing(role_or_model)
        assert pricing is not None, f"Missing pricing for {role_or_model}"
        assert version is not None
        cost, _, _ = price_usage(role_or_model, {"prompt_tokens": 1000, "output_tokens": 250})
        assert cost == 0.0


def test_model_registry_unregistered_role_fails_closed() -> None:
    OutreachModelRegistry.clear_cache()
    with pytest.raises(OutreachModelRegistryError):
        OutreachModelRegistry.get_model_pin("unregistered_speculative_role")

    # Fallback default value if provided
    assert OutreachModelRegistry.get_model_for_role("unregistered_role", default="safe-default") == "safe-default"


def test_model_registry_validation_and_active_models() -> None:
    OutreachModelRegistry.clear_cache()
    active = OutreachModelRegistry.list_active_models()
    assert "executive_outreach_generator" in active
    assert "recruiter_outreach_generator" in active
    assert "rubric_judge_panel" in active
    assert "x1d_proof_judge_primary" in active
    assert "x1d_proof_judge_secondary" in active

    assert OutreachModelRegistry.validate_model("claude-sonnet-5-5") is True
    # The registered judges and their quota backup are the pairing's models; Gemini is retired.
    for model in PAIRING.judge_models():
        assert OutreachModelRegistry.validate_model(model) is True
    assert OutreachModelRegistry.validate_model("gemini-4-carbon-medium") is False
    assert OutreachModelRegistry.validate_model("gemini-4-hydrogen-medium") is False
    assert OutreachModelRegistry.validate_model("gpt-5.6-sol-high") is False
    assert OutreachModelRegistry.validate_model("claude-sonnet-5-5-medium") is False
    assert OutreachModelRegistry.validate_model("unapproved_rogue_model_v9") is False


def test_model_registry_memoization() -> None:
    OutreachModelRegistry.clear_cache()
    doc1 = OutreachModelRegistry.get_profiles()
    doc2 = OutreachModelRegistry.get_profiles()
    assert doc1 is doc2  # Object identity via cached memory
