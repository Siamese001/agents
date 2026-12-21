"""The OpenAI CLI judge pairing: one config place, approved models only, two independent slots, never the writer's family."""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

from infrastructure.sdks_mcps.openai_cli_judge_pairing import (
    OPENAI_CLI_JUDGE_PAIRING_KEY,
    default_provider_profiles_path,
    load_openai_cli_judge_pairing,
    parse_openai_cli_judge_pairing,
)
from infrastructure.sdks_mcps.drafting_model_ssot import (
    APPROVED_OPENAI_CLI_JUDGE_MODELS,
    UnapprovedJudgeModelError,
)

_REPO = Path(__file__).resolve().parents[3]
_MIRROR = _REPO / "resume_graph_engine" / "src" / "apps_rg" / "config" / "provider_profiles.yaml"


def _block(**overrides: object) -> dict:
    block = {
        "status": "approved",
        "slot1": {"model": "gpt-6.2-sol", "effort_by_tier": {"enhanced": "high", "standard": "high"}},
        "slot2": {"model": "gpt-6.2-sol", "effort": "medium"},
        "selector": {"model": "gpt-6.2-sol", "effort": "low"},
        "sign_in": {"allowed_plan_types": ["enterprise"], "allowed_email_domains": ["example.com"]},
    }
    block.update(overrides)
    return {OPENAI_CLI_JUDGE_PAIRING_KEY: block}


def test_live_pairing_is_the_operator_decision() -> None:
    """Operator decision 12/20/2026: every role on gpt-6.2-sol; Slot 1 high, Slot 2 medium, selector low."""
    pairing = load_openai_cli_judge_pairing()
    assert not pairing.provisional and pairing.status == "approved"
    assert {pairing.slot1_model, pairing.slot2_model, pairing.selector_model} == {"gpt-6.2-sol"}
    assert {pairing.slot1_model, pairing.slot2_model, pairing.selector_model} <= APPROVED_OPENAI_CLI_JUDGE_MODELS
    assert pairing.slot1("enhanced").effort == "high"
    assert pairing.slot1("standard").effort == "high"
    assert pairing.slot2().effort == "medium"
    assert pairing.selector().effort == "low"


def test_pairing_lives_in_one_place_and_every_apps_rg_judge_pin_aliases_it() -> None:
    """Every judge, selector, reviewer and backup pin in provider_profiles.yaml equals a pairing model, and
    the slugs are spelled only on the pairing block's three role anchors (the rest of the file aliases them)."""
    text = default_provider_profiles_path().read_text(encoding="utf-8")
    assert text == _MIRROR.read_text(encoding="utf-8"), "apps_rg mirror must stay byte-identical"
    block = text[text.index("openai_cli_judge_pairing:") : text.index("judge_models:")]
    for slug in APPROVED_OPENAI_CLI_JUDGE_MODELS:
        assert text.count(slug) == block.count(slug) <= 3, f"{slug} spelled outside the pairing block"
    doc = yaml.safe_load(text)
    pairing = parse_openai_cli_judge_pairing(doc)
    allowed = set(pairing.judge_models())
    judging = doc["ide_cli_judging"]
    pins = [
        *[pin for tier in doc["judge_models"].values() for pin in tier.values()],
        *judging["second_judge_by_writer_maker"].values(),
        *[p for lst in judging["quota_backup_second_judge_by_writer_maker"].values() for p in lst],
        *[p for lst in judging["quota_backup_first_judge_by_tier"].values() for p in lst],
        *doc["ide_cli_generation"]["ide_models"],
        *doc["ide_cli_generation"]["quota_backup_models"],
        *[row["model"] for row in doc["selector_models"].values()],
        *[row["model"] for row in doc["reasoning_models"].values()],
    ]
    assert pins and set(pins) <= allowed
    assert doc["judge_models"]["enhanced"] == {"slot1_judge": pairing.slot1_model, "openai_chatgpt": pairing.slot2_model}


@pytest.mark.parametrize(
    "overrides, match",
    [
        ({"slot2": {"model": "gpt-5.6-luna", "effort": "medium"}}, "not approved"),
        ({"slot1": {"model": "claude-opus-5-5", "effort_by_tier": {"enhanced": "high", "standard": "medium"}}}, "not approved"),
        ({"selector": {"model": "gemini-4-neon-medium", "effort": "low"}}, "not approved"),
        ({"selector": {"model": "gpt-5.6-terra", "effort": "low"}}, "not approved"),
        ({"slot2": {"model": "gpt-6.2-sol", "effort": "turbo"}}, "reasoning effort"),
        ({"slot1": {"model": "gpt-6.2-sol", "effort_by_tier": {"enhanced": "high"}}}, "effort_by_tier"),
        ({"selector": None}, "selector is missing"),
        ({"sign_in": None}, "sign_in is missing"),
        ({"sign_in": {"allowed_plan_types": ["enterprise"], "allowed_email_domains": []}}, "at least one"),
    ],
)
def test_bad_pairings_fail_closed(overrides: dict, match: str) -> None:
    with pytest.raises(UnapprovedJudgeModelError, match=match):
        parse_openai_cli_judge_pairing(_block(**overrides))


def test_missing_block_or_file_fails_closed(tmp_path: Path) -> None:
    with pytest.raises(UnapprovedJudgeModelError, match="no openai_cli_judge_pairing block"):
        parse_openai_cli_judge_pairing({})
    with pytest.raises(UnapprovedJudgeModelError, match="is missing"):
        load_openai_cli_judge_pairing(tmp_path / "nope.yaml")


def test_unknown_tier_has_no_slot1_effort() -> None:
    with pytest.raises(UnapprovedJudgeModelError, match="judge tier"):
        parse_openai_cli_judge_pairing(_block()).slot1("premium")
