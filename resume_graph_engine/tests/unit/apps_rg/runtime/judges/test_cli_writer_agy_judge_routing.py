"""Sections drafted by Claude are judged only on the keyless OpenAI CLI, never by the writer's family.

Operator policy (12/18/2026, models 12/20/2026): Claude drafts, OpenAI CLI judges. For every apps_rg drafting
section the writer identity is an approved Claude model (maker ``anthropic``); Slot 1 and Slot 2 both resolve
from ``openai_cli_judge_pairing`` to approved OpenAI CLI models (two independent calls that may share the model), a
quota backup is never the slot's own model, and no judge ever resolves to an Anthropic or Gemini model.
(File name kept from the agy era; the routing it pins goes to the OpenAI CLI.)
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from apps_rg.runtime.judges import executive_summary_x1d as x
from apps_rg.runtime.judges import x1d_ide_cli as ide
from apps_rg.runtime.judges.section_judge_profile import resolve_section_proof_judge_model
from apps_rg.runtime.providers import ide_cli_generation as icg
from apps_rg.runtime.providers.openai_cli_transport import OpenAICliResult, clear_openai_cli_quota_cooldowns
from apps_rg.runtime.providers.provider_gateway import ProviderGatewayError
from infrastructure.sdks_mcps.openai_cli_judge_pairing import load_openai_cli_judge_pairing
from infrastructure.sdks_mcps.drafting_model_ssot import APPROVED_OPENAI_CLI_JUDGE_MODELS, approved_drafting_model_label

PAIRING = load_openai_cli_judge_pairing()
# Slot 1 by judge tier, Slot 2 fixed, all from the pairing SSOT (operator decision 12/20/2026).
SLOT_ONE_BY_TIER = {tier: PAIRING.slot1(tier).model for tier in ("enhanced", "standard")}
SLOT_ONE_EFFORT_BY_TIER = {tier: PAIRING.slot1(tier).effort for tier in ("enhanced", "standard")}
_NON_JUDGE_FAMILIES = {"anthropic", "google_gemini"}


def _drafting_sections() -> list[str]:
    return sorted(icg.expected_models_by_section())


def _judged_sections() -> list[str]:
    """Drafting sections that carry a proof-judge policy (every one of them is judged on the OpenAI CLI)."""
    from apps_rg.runtime.section_judge_policy import get_section_judge_policy

    judged = []
    for sid in _drafting_sections():
        try:
            get_section_judge_policy(sid)
        except KeyError:
            continue
        judged.append(sid)
    return judged


def _tier(section_id: str) -> str:
    from apps_rg.runtime.judges.section_judge_profile import judge_tier_label

    return judge_tier_label(section_id)


def test_judge_tier_follows_section_policy() -> None:
    """Only executive_summary and the final whole-resume review are enhanced-tier judges."""
    assert {sid for sid in _judged_sections() if _tier(sid) == "enhanced"} == {"executive_summary"}
    assert _tier("full_resume_coherence") == _tier("final_aggregate_resume") == "enhanced"


@pytest.fixture
def openai_cli_judges(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("APPS_RG_JUDGE_TRANSPORT", "ide_cli")
    monkeypatch.setenv("APPS_RG_GENERATION_TRANSPORT", "claude_cli")
    monkeypatch.setattr(ide, "ide_cli_unavailable_reason", lambda environ=None: "")
    clear_openai_cli_quota_cooldowns()
    yield
    clear_openai_cli_quota_cooldowns()


def test_every_drafting_section_has_an_approved_claude_writer() -> None:
    sections = _drafting_sections()
    assert len(sections) == 13
    for sid in sections:
        writer = ide.lane_writer_model(sid)
        assert writer == icg.expected_models_by_section()[sid]
        assert approved_drafting_model_label(writer).startswith("Claude ")
        assert ide.maker_of(writer) == "anthropic"


@pytest.mark.parametrize("section_id", _drafting_sections())
def test_claude_writer_gets_two_openai_cli_judge_slots(section_id: str) -> None:
    slot_one, source = ide.first_judge_model(section_id, _tier(section_id))
    slot_two, maker = ide.second_judge_model(section_id)
    assert slot_one == SLOT_ONE_BY_TIER[_tier(section_id)] and source == "yaml_judge_models"
    assert maker == "anthropic"
    assert slot_two == PAIRING.slot2().model
    for judge in (slot_one, slot_two):
        assert judge in APPROVED_OPENAI_CLI_JUDGE_MODELS
        assert icg.model_vendor_family(judge) == "openai"
        assert not ide._collides_with_writer(judge, ide.lane_writer_model(section_id))


@pytest.mark.parametrize("section_id", _judged_sections())
def test_judge_profile_resolution_and_quota_backups_stay_openai_cli(openai_cli_judges, section_id: str) -> None:
    one = resolve_section_proof_judge_model(section_id, "slot1_judge")
    two = resolve_section_proof_judge_model(section_id, "openai_chatgpt")
    assert not one.blocked and one.model_actual == SLOT_ONE_BY_TIER[_tier(section_id)]
    assert one.reasoning_effort == SLOT_ONE_EFFORT_BY_TIER[_tier(section_id)]
    assert not two.blocked and two.model_actual == PAIRING.slot2().model
    assert two.reasoning_effort == PAIRING.slot2().effort
    assert "writer_maker=anthropic" in two.model_source
    for provider_key, primary in (("slot1_judge", one.model_actual), ("openai_chatgpt", two.model_actual)):
        backups = ide._governed_judge_quota_backups(section_id, provider_key, primary)
        # A backup is never the slot's own model: with one approved model there is none, so quota blocks.
        assert primary not in backups
        for pin in backups:
            assert icg.model_vendor_family(pin) not in _NON_JUDGE_FAMILIES
            assert pin in APPROVED_OPENAI_CLI_JUDGE_MODELS


def test_final_coherence_slot_one_backups_follow_the_enhanced_tier(openai_cli_judges) -> None:
    """The whole-resume review is an enhanced-tier judge, so its Slot 1 quota backups match executive_summary's."""
    primary = SLOT_ONE_BY_TIER["enhanced"]
    coherence = ide._governed_judge_quota_backups("full_resume_coherence", "slot1_judge", primary)
    assert coherence == ide._governed_judge_quota_backups("executive_summary", "slot1_judge", primary)


def test_no_configured_judge_pin_is_claude_or_gemini(openai_cli_judges) -> None:
    pins = ide.pinned_ide_models_for_preflight({"APPS_RG_JUDGE_TRANSPORT": "ide_cli"})["judges"]
    assert set(SLOT_ONE_BY_TIER.values()) <= set(pins)
    assert all(icg.model_vendor_family(p) not in _NON_JUDGE_FAMILIES for p in pins)
    assert set(pins) <= APPROVED_OPENAI_CLI_JUDGE_MODELS
    # Gap #1: the OpenAI CLI guard forbids the writer's family and Gemini, never OpenAI (the judges' own family).
    assert set(icg.openai_cli_forbidden_vendor_families()) >= _NON_JUDGE_FAMILIES
    assert "openai" not in icg.openai_cli_forbidden_vendor_families()


@pytest.mark.parametrize("model", ["claude-sonnet-5-5", "claude-opus-5-5", "gemini-4-carbon-high"])
def test_openai_cli_guard_refuses_claude_and_gemini_judges(model: str) -> None:
    with pytest.raises(ProviderGatewayError, match="forbidden vendor family"):
        icg.assert_openai_cli_vendor_family_allowed(model, context="judge")
    # Drafting allows Claude but never OpenAI.
    if model.startswith("claude"):
        icg.assert_vendor_family_allowed(model, context="drafting")


def test_openai_cli_guard_allows_the_approved_openai_cli_judge_but_drafting_refuses_it() -> None:
    judge = PAIRING.slot2().model
    icg.assert_openai_cli_vendor_family_allowed(judge, context="judge")
    with pytest.raises(ProviderGatewayError, match="forbidden vendor family"):
        icg.assert_vendor_family_allowed(judge, context="drafting")


def test_claude_judge_request_is_blocked_before_openai_cli_runs(openai_cli_judges, monkeypatch, tmp_path: Path) -> None:
    def _must_not_run(*_a, **_k):
        raise AssertionError("a Claude judge must never reach the OpenAI CLI")

    monkeypatch.setattr(ide, "run_openai_cli_structured", _must_not_run)
    out = ide.call_ide_cli_judge(
        prompt="JUDGE",
        model="claude-opus-5-5",
        input_hash="h1",
        provider_key="slot1_judge",
        artifact_base=tmp_path,
        section_id="headline",
    )
    assert out.provider_blocked and out.provider_status == "BLOCKED_FORBIDDEN_VENDOR"


def test_enhanced_slot_one_call_runs_the_pairing_model_and_effort_on_openai_cli(openai_cli_judges, monkeypatch, tmp_path: Path) -> None:
    calls: list[tuple[str, str | None]] = []
    verdict = {
        "score_scale": "0_to_5",
        "score": 4.4,
        "threshold": 4.0,
        "pass": True,
        "decisive_failure": False,
        "findings": ["Grounded."],
        "cited_sentence_indexes": [1],
        "remediation_suggestions": [],
    }

    def fake(prompt, *, model, json_schema, effort=None, timeout_s=600, openai_cli_bin=None):
        calls.append((model, effort))
        return OpenAICliResult(
            model_requested=model,
            judge_model_label=model,
            effort=effort or "low",
            status="SUCCESS",
            response=json.dumps(verdict),
            structured_output=verdict,
            usage={"input_tokens": 10, "output_tokens": 5, "total_tokens": 15},
            thread_id="thread-judge-1",
            duration_seconds=1.0,
        )

    monkeypatch.setattr(ide, "run_openai_cli_structured", fake)
    slot_one, _ = ide.first_judge_model("executive_summary", "enhanced")
    out = x._call_openai(
        ide.IDE_CLI_SESSION_MARKER,
        "JUDGE PROMPT",
        slot_one,
        "h2",
        "slot1_judge",
        artifact_base=tmp_path,
        reasoning_effort=SLOT_ONE_EFFORT_BY_TIER["enhanced"],
        section_id="executive_summary",
    )
    assert calls == [(SLOT_ONE_BY_TIER["enhanced"], SLOT_ONE_EFFORT_BY_TIER["enhanced"])]
    assert out.transport == "ide_cli" and not out.provider_blocked and out.model_name == SLOT_ONE_BY_TIER["enhanced"]
    assert out.conversation_id == "thread-judge-1"
