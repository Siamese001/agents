"""P1 model-pin ownership gates for apps_research.

The brief is drafting (an approved Claude model on the keyless Claude CLI); both research judges run on
the keyless OpenAI CLI, resolve their models from the shared OpenAI CLI judge pairing, never share the
writer's family, and are different models.
"""

from __future__ import annotations

import dataclasses
import json

import pytest
import yaml

import apps_research.config.model_pins as model_pins
from apps_research.config.model_pins import (
    COMPANY_BRIEF_JUDGE_PROFILE_PATH,
    COMPANY_BRIEF_PROVIDER_PROFILE_PATH,
    GENERATION_PROVIDER,
    JUDGE_PROVIDER,
    AppsResearchModelPinError,
    active_model_manifest,
    apps_rg_handoff_judge_pin,
    company_brief_generation_pin,
    effort_rank,
    research_brief_judge_pin,
)
from apps_rg.runtime.model_pin_ownership import MODEL_CATALOG_PATH
from infrastructure.sdks_mcps.openai_cli_judge_pairing import load_openai_cli_judge_pairing
from infrastructure.sdks_mcps.drafting_model_ssot import (
    APPROVED_OPENAI_CLI_JUDGE_MODELS,
    approved_drafting_model_label,
    model_family,
)


def _drift(monkeypatch: pytest.MonkeyPatch, path, mutate) -> None:
    """Serve a mutated copy of one profile through the pin loader."""
    original = model_pins._load_profile

    def drifted(p):
        payload = original(p)
        if p == path:
            mutate(payload)
        return payload

    monkeypatch.setattr(model_pins, "_load_profile", drifted)


def test_company_brief_has_one_executable_fail_closed_lane() -> None:
    profile = yaml.safe_load(
        COMPANY_BRIEF_PROVIDER_PROFILE_PATH.read_text(encoding="utf-8")
    )
    assert set(profile["approved_model_lanes"]) == {"primary"}
    assert profile["lane_selection"] == {
        "strategy": "single_lane_fail_closed",
        "executable_lane_count": 1,
    }
    assert profile["gateway"]["error_handling"]["on_provider_error"] == "fail_closed"
    assert "fallback_1" not in profile["approved_model_lanes"]
    assert "fallback_cascade" not in profile
    assert "quota_failover_model" not in profile["approved_model_lanes"]["primary"]


def test_provider_and_judge_profiles_are_the_only_requested_pin_sources() -> None:
    generation = company_brief_generation_pin()
    handoff = apps_rg_handoff_judge_pin()
    brief_judge = research_brief_judge_pin()
    pairing = load_openai_cli_judge_pairing()
    judge_profile = yaml.safe_load(
        COMPANY_BRIEF_JUDGE_PROFILE_PATH.read_text(encoding="utf-8")
    )

    assert generation.role == "company_brief_generation"
    assert generation.owner == "apps_research.company_brief"
    assert generation.model == "claude-sonnet-5-6"
    approved_drafting_model_label(generation.model)
    assert (generation.provider_key, generation.provider) == (GENERATION_PROVIDER, GENERATION_PROVIDER)
    assert GENERATION_PROVIDER == "claude_cli"
    assert generation.reasoning_effort == "medium"
    assert generation.pairing_role == ""

    assert handoff.role == "apps_rg_handoff_judge"
    assert (handoff.provider_key, handoff.provider) == (JUDGE_PROVIDER, JUDGE_PROVIDER)
    assert JUDGE_PROVIDER == "openai_cli"
    assert handoff.pairing_role == "slot1" == judge_profile["apps_rg_handoff_judge"]["pairing_role"]
    assert handoff.model == pairing.slot1().model
    assert handoff.reasoning_effort == "high"

    assert brief_judge.role == "research_brief_judge"
    assert brief_judge.owner == "apps_research.company_brief_judge_v3"
    assert (brief_judge.provider_key, brief_judge.provider) == (JUDGE_PROVIDER, JUDGE_PROVIDER)
    assert brief_judge.pairing_role == "slot2" == judge_profile["research_brief_judge"]["pairing_role"]
    assert brief_judge.model == pairing.slot2().model
    assert brief_judge.reasoning_effort == "high"

    # Judge rows name pairing roles, never model slugs.
    assert "model" not in judge_profile["apps_rg_handoff_judge"]
    assert "model" not in judge_profile["research_brief_judge"]
    assert active_model_manifest() == (generation, handoff, brief_judge)


def test_research_judges_never_share_the_writer_family_and_use_separate_slots() -> None:
    """Operator decision 12/20/2026: both research judges are the approved OpenAI CLI model, as two
    independent calls on separate pairing slots, never the Claude writer's family."""
    writer = model_family(company_brief_generation_pin().model)
    assert writer == "anthropic"
    judges = (apps_rg_handoff_judge_pin(), research_brief_judge_pin())
    for judge in judges:
        assert judge.model in APPROVED_OPENAI_CLI_JUDGE_MODELS
        assert model_family(judge.model) != writer
    assert (judges[0].pairing_role, judges[1].pairing_role) == ("slot1", "slot2")


def test_apps_research_rejects_external_claude_provider_drift(monkeypatch: pytest.MonkeyPatch) -> None:
    _drift(
        monkeypatch,
        COMPANY_BRIEF_PROVIDER_PROFILE_PATH,
        lambda p: p["approved_model_lanes"]["primary"].update(
            {"provider_key": "anthropic_claude", "provider": "external_claude"}
        ),
    )
    with pytest.raises(AppsResearchModelPinError, match="claude_cli"):
        company_brief_generation_pin()


def test_apps_research_rejects_a_gemini_or_openai_cli_writer(monkeypatch: pytest.MonkeyPatch) -> None:
    for slug in ("gemini-4-neon-medium", "gpt-5.6-terra"):
        _drift(
            monkeypatch,
            COMPANY_BRIEF_PROVIDER_PROFILE_PATH,
            lambda p, slug=slug: p["approved_model_lanes"]["primary"].update({"model": slug}),
        )
        with pytest.raises(AppsResearchModelPinError):
            company_brief_generation_pin()
        monkeypatch.undo()


def test_apps_research_rejects_a_quota_backup_model(monkeypatch: pytest.MonkeyPatch) -> None:
    _drift(
        monkeypatch,
        COMPANY_BRIEF_PROVIDER_PROFILE_PATH,
        lambda p: p["approved_model_lanes"]["primary"].update({"quota_failover_model": "claude-haiku-4-5"}),
    )
    with pytest.raises(AppsResearchModelPinError, match="quota backup"):
        company_brief_generation_pin()


def test_judge_rows_refuse_a_model_slug(monkeypatch: pytest.MonkeyPatch) -> None:
    _drift(
        monkeypatch,
        COMPANY_BRIEF_JUDGE_PROFILE_PATH,
        lambda p: p["apps_rg_handoff_judge"].update({"model": "gpt-5.6-sol"}),
    )
    with pytest.raises(AppsResearchModelPinError, match="pairing_role"):
        apps_rg_handoff_judge_pin()


@pytest.mark.parametrize(
    ("provider", "provider_key"),
    [("ide_cli", "ide_gemini_carbon"), ("claude_cli", "claude_cli"), ("openai_cli", "anthropic")],
)
def test_judge_rows_refuse_a_non_openai_cli_provider(
    monkeypatch: pytest.MonkeyPatch, provider: str, provider_key: str
) -> None:
    _drift(
        monkeypatch,
        COMPANY_BRIEF_JUDGE_PROFILE_PATH,
        lambda p: p["research_brief_judge"].update({"provider": provider, "provider_key": provider_key}),
    )
    with pytest.raises(AppsResearchModelPinError, match="openai_cli"):
        research_brief_judge_pin()


def test_judge_rows_refuse_an_unknown_pairing_role(monkeypatch: pytest.MonkeyPatch) -> None:
    _drift(
        monkeypatch,
        COMPANY_BRIEF_JUDGE_PROFILE_PATH,
        lambda p: p["research_brief_judge"].update({"pairing_role": "selector"}),
    )
    with pytest.raises(AppsResearchModelPinError, match="pairing_role"):
        research_brief_judge_pin()


@pytest.mark.parametrize("judge_model", ["claude-sonnet-5-5", "gemini-4-carbon-medium"])
def test_a_claude_or_gemini_research_judge_is_refused(monkeypatch: pytest.MonkeyPatch, judge_model: str) -> None:
    pairing = dataclasses.replace(load_openai_cli_judge_pairing(), slot1_model=judge_model)
    monkeypatch.setattr(model_pins, "_load_pairing", lambda: pairing)
    with pytest.raises(AppsResearchModelPinError):
        apps_rg_handoff_judge_pin()


def test_a_judge_sharing_the_writer_family_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(model_pins, "_writer_family", lambda: "openai")
    with pytest.raises(AppsResearchModelPinError, match="writer's family"):
        apps_rg_handoff_judge_pin()
    with pytest.raises(AppsResearchModelPinError, match="writer's family"):
        research_brief_judge_pin()


def test_two_research_judges_on_one_pairing_slot_are_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    _drift(
        monkeypatch,
        COMPANY_BRIEF_JUDGE_PROFILE_PATH,
        lambda p: p["research_brief_judge"].update({"pairing_role": "slot1"}),
    )
    with pytest.raises(AppsResearchModelPinError, match="different pairing slots"):
        research_brief_judge_pin()


def test_a_research_judge_on_the_writer_family_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    """A gpt/OpenAI CLI-written brief has no OpenAI CLI judge outside its family."""
    monkeypatch.setattr(model_pins, "_writer_family", lambda: "openai")
    with pytest.raises(AppsResearchModelPinError, match="writer's family"):
        research_brief_judge_pin()
    with pytest.raises(AppsResearchModelPinError, match="writer's family"):
        apps_rg_handoff_judge_pin()


def test_handoff_judge_must_pin_high_effort(monkeypatch: pytest.MonkeyPatch) -> None:
    _drift(
        monkeypatch,
        COMPANY_BRIEF_JUDGE_PROFILE_PATH,
        lambda p: p["apps_rg_handoff_judge"].update({"reasoning_effort": "medium"}),
    )
    with pytest.raises(AppsResearchModelPinError, match="reasoning_effort=high"):
        apps_rg_handoff_judge_pin()


def test_effort_rank_orders_the_ladder() -> None:
    assert effort_rank("low") < effort_rank("medium") < effort_rank("high") < effort_rank("xhigh")
    assert effort_rank("HIGH") == effort_rank("high")
    assert effort_rank("ultra") == -1


def test_apps_research_active_models_have_shared_capability_records() -> None:
    catalog = json.loads(MODEL_CATALOG_PATH.read_text(encoding="utf-8"))
    capability_models = catalog["models"]
    for pin in active_model_manifest():
        assert pin.model in capability_models
