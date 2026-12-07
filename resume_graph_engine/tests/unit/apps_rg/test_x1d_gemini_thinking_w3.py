"""W3 controlled Gemini thinking-effort optimization tests."""

from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from apps_rg.runtime.judges import executive_summary_x1d as subject
from apps_rg.runtime.section_judge_policy import policy_matrix_export


def test_w3_gemini_thinking_level_is_mandatory() -> None:
    with pytest.raises(ValueError, match="thinking_level must be explicit"):
        subject._gemini_generation_config(thinking_level="", section_id="headline")


def test_w3_gemini_thinking_uses_source_controlled_tier_levels() -> None:
    # Tier levels were raised by the 09/16 judge red-team alignment (standard=medium, enhanced=high);
    # test_section_judge_policy and the red-team consistency suite pin the same SSOT values.
    standard = subject._gemini_generation_config(
        thinking_level="medium",
        section_id="headline",
    )
    enhanced = subject._gemini_generation_config(
        thinking_level="high",
        section_id="executive_summary",
    )

    assert standard["thinkingConfig"] == {"thinkingLevel": "medium"}
    assert enhanced["thinkingConfig"] == {"thinkingLevel": "high"}
    matrix = policy_matrix_export()
    assert matrix["headline"]["judge_runtime_profile"]["gemini_thinking_level"] == "medium"
    assert matrix["executive_summary"]["judge_runtime_profile"]["gemini_thinking_level"] == "high"


def test_w3_gemini_thinking_level_reaches_ide_cli_judge_and_external_http_is_blocked(
    monkeypatch,
    tmp_path: Path,
) -> None:
    # External Gemini HTTP was removed in the Judge v3 rebuild (11/24); the thinking level now travels
    # to the IDE CLI judge as reasoning_effort, and non-IDE keys are refused.
    seen: dict[str, object] = {}
    sentinel = MagicMock(provider_status="MODEL_BACKED_PASS")

    def _fake_ide_cli_judge(**kwargs: object) -> object:
        seen.update(kwargs)
        return sentinel

    monkeypatch.setattr(subject, "call_ide_cli_judge", _fake_ide_cli_judge)
    output = subject._call_gemini(
        subject.IDE_CLI_SESSION_MARKER,
        "Judge this compact resume output.",
        "gemini-4-carbon-medium",
        "input-hash",
        "gemini_pro",
        artifact_base=tmp_path,
        thinking_level="medium",
        section_id="headline",
    )
    assert output is sentinel
    assert seen["reasoning_effort"] == "medium"
    assert seen["section_id"] == "headline"

    monkeypatch.setattr(subject, "_judge_live_https_allowed_under_pytest", lambda: True)
    blocked = subject._call_gemini(
        "real-api-key",
        "Judge this compact resume output.",
        "gemini-4-carbon-medium",
        "input-hash",
        "gemini_pro",
        thinking_level="medium",
        section_id="headline",
    )
    assert blocked.provider_status == "EXTERNAL_HTTP_DISABLED_USE_IDE_CLI"
