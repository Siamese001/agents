"""Sections drafted by Claude are judged only by agy, with cross-family orthogonality.

Operator policy (12/13/2026): Claude drafts, agy judges. For every apps_rg drafting section the writer
identity is an approved Claude model (maker ``anthropic``), Slot 1 resolves to Gemini 4 Carbon High,
Slot 2 to a Hydrogen agy model, quota backups stay on agy families, and no judge ever resolves to an
Anthropic or OpenAI model.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from apps_rg.runtime.judges import executive_summary_x1d as x
from apps_rg.runtime.judges import x1d_ide_cli as ide
from apps_rg.runtime.judges.section_judge_profile import resolve_section_proof_judge_model
from apps_rg.runtime.providers import ide_cli_generation as icg
from apps_rg.runtime.providers.agy_cli_transport import AgyResult
from apps_rg.runtime.providers.provider_gateway import ProviderGatewayError
from infrastructure.sdks_mcps.drafting_model_ssot import approved_drafting_model_label

# Slot 1 by judge tier: Carbon Medium for standard sections (operator decision 12/14/2026), Carbon High for the
# enhanced tier (executive summary, coherence review).
SLOT_ONE_BY_TIER = {"enhanced": "gemini-4-carbon-high", "standard": "gemini-4-carbon-medium"}
_NON_JUDGE_FAMILIES = {"anthropic", "openai"}


def _drafting_sections() -> list[str]:
    return sorted(icg.expected_models_by_section())


def _judged_sections() -> list[str]:
    """Drafting sections that carry a proof-judge policy (every one of them is judged on agy)."""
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
def agy_judges(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("APPS_RG_JUDGE_TRANSPORT", "ide_cli")
    monkeypatch.setenv("APPS_RG_GENERATION_TRANSPORT", "claude_cli")
    monkeypatch.setattr(ide, "ide_cli_unavailable_reason", lambda environ=None: "")


def test_every_drafting_section_has_an_approved_claude_writer() -> None:
    sections = _drafting_sections()
    assert len(sections) == 13
    for sid in sections:
        writer = ide.lane_writer_model(sid)
        assert writer == icg.expected_models_by_section()[sid]
        assert approved_drafting_model_label(writer).startswith("Claude ")
        assert ide.maker_of(writer) == "anthropic"


@pytest.mark.parametrize("section_id", _drafting_sections())
def test_claude_writer_gets_carbon_then_hydrogen(section_id: str) -> None:
    slot_one, source = ide.first_judge_model(section_id, _tier(section_id))
    slot_two, maker = ide.second_judge_model(section_id)
    assert slot_one == SLOT_ONE_BY_TIER[_tier(section_id)] and source == "yaml_judge_models"
    assert maker == "anthropic"
    assert ide._ide_family_token(slot_two) == "hydrogen"
    assert ide._slug_base(slot_one) != ide._slug_base(slot_two)
    for judge in (slot_one, slot_two):
        assert icg.model_vendor_family(judge) == "google_gemini"


@pytest.mark.parametrize("section_id", _judged_sections())
def test_judge_profile_resolution_and_quota_backups_stay_on_agy(agy_judges, section_id: str) -> None:
    one = resolve_section_proof_judge_model(section_id, "gemini_pro")
    two = resolve_section_proof_judge_model(section_id, "openai_chatgpt")
    assert not one.blocked and one.model_actual == SLOT_ONE_BY_TIER[_tier(section_id)]
    assert one.reasoning_effort == ("high" if _tier(section_id) == "enhanced" else "medium")
    assert not two.blocked and ide._ide_family_token(two.model_actual) == "hydrogen"
    assert "writer_maker=anthropic" in two.model_source
    for provider_key, primary in (("gemini_pro", one.model_actual), ("openai_chatgpt", two.model_actual)):
        backups = ide._governed_judge_quota_backups(section_id, provider_key, primary)
        assert backups, f"{section_id}/{provider_key} has no agy quota backup"
        for pin in backups:
            assert icg.model_vendor_family(pin) not in _NON_JUDGE_FAMILIES
            assert pin.startswith("gemini-")


def test_final_coherence_slot_one_backups_follow_the_enhanced_tier(agy_judges) -> None:
    """The whole-resume review is an enhanced-tier judge, so its Slot 1 quota backups match executive_summary's."""
    primary = SLOT_ONE_BY_TIER["enhanced"]
    coherence = ide._governed_judge_quota_backups("full_resume_coherence", "gemini_pro", primary)
    assert coherence == ide._governed_judge_quota_backups("executive_summary", "gemini_pro", primary)
    assert coherence != ide._governed_judge_quota_backups("headline", "gemini_pro", SLOT_ONE_BY_TIER["standard"])


def test_no_configured_judge_pin_is_claude_or_openai(agy_judges) -> None:
    pins = ide.pinned_ide_models_for_preflight({"APPS_RG_JUDGE_TRANSPORT": "ide_cli"})["judges"]
    assert set(SLOT_ONE_BY_TIER.values()) <= set(pins)
    assert all(icg.model_vendor_family(p) not in _NON_JUDGE_FAMILIES for p in pins)
    assert set(icg.agy_forbidden_vendor_families()) >= _NON_JUDGE_FAMILIES


@pytest.mark.parametrize("model", ["claude-sonnet-5-5", "claude-opus-5-5", "gpt-5.6-luna"])
def test_agy_guard_refuses_claude_and_openai_judges(model: str) -> None:
    with pytest.raises(ProviderGatewayError, match="forbidden vendor family"):
        icg.assert_agy_vendor_family_allowed(model, context="judge")
    # Drafting allows Claude but never OpenAI.
    if model.startswith("claude"):
        icg.assert_vendor_family_allowed(model, context="drafting")


def test_claude_judge_request_is_blocked_before_agy_runs(agy_judges, monkeypatch, tmp_path: Path) -> None:
    def _must_not_run(*_a, **_k):
        raise AssertionError("a Claude judge must never reach agy")

    monkeypatch.setattr(ide, "run_agy", _must_not_run)
    out = ide.call_ide_cli_judge(
        prompt="JUDGE",
        model="claude-opus-5-5",
        input_hash="h1",
        provider_key="gemini_pro",
        artifact_base=tmp_path,
        section_id="headline",
    )
    assert out.provider_blocked and out.provider_status == "BLOCKED_FORBIDDEN_VENDOR"


def test_enhanced_slot_one_call_runs_carbon_high_on_agy(agy_judges, monkeypatch, tmp_path: Path) -> None:
    calls: list[str] = []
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

    def fake(prompt, *, model, json_schema=None, effort=None, timeout_s=600, agy_bin=None):
        calls.append(model)
        return AgyResult(
            model_requested=model,
            model_reported=model,
            status="SUCCESS",
            response=json.dumps(verdict),
            structured_output=verdict,
            usage={"input_tokens": 10, "output_tokens": 5, "total_tokens": 15},
            duration_seconds=1.0,
            conversation_id="conv-judge-1",
        )

    monkeypatch.setattr(ide, "run_agy", fake)
    slot_one, _ = ide.first_judge_model("executive_summary", "enhanced")
    out = x._call_gemini(
        ide.IDE_CLI_SESSION_MARKER,
        "JUDGE PROMPT",
        slot_one,
        "h2",
        "gemini_pro",
        artifact_base=tmp_path,
        thinking_level="high",
        section_id="executive_summary",
    )
    assert calls == [SLOT_ONE_BY_TIER["enhanced"]]
    assert out.transport == "ide_cli" and not out.provider_blocked and out.model_name == SLOT_ONE_BY_TIER["enhanced"]
