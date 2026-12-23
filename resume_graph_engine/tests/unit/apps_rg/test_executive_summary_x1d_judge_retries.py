"""Bounded X1D judge retries and OpenAI empty-content (reasoning budget) handling."""

from __future__ import annotations

import json
from unittest.mock import patch

from tests.helpers import apps_rg_model_pins as pins

from apps_rg.runtime.judges.executive_summary_x1d import (
    JudgeOutput,
    _extract_json_from_text,
    _invoke_judge_with_bounded_retries,
    _is_retriable_judge_output,
    _resolved_openai_judge_max_completion_tokens,
)


def test_openai_completion_token_budget_escalates_on_retry() -> None:
    assert _resolved_openai_judge_max_completion_tokens(attempt=1) >= 4096
    assert _resolved_openai_judge_max_completion_tokens(attempt=2) >= _resolved_openai_judge_max_completion_tokens(
        attempt=1
    )


def test_is_retriable_parse_error() -> None:
    out = JudgeOutput(
        judge_id="x1d_openai_chatgpt_headline",
        provider_name="OpenAI",
        provider_key="openai_chatgpt",
        evaluator_mode="BLOCKED_RESPONSE_PARSE_ERROR",
        provider_status="BLOCKED_RESPONSE_PARSE_ERROR",
        model_name=pins.COMPETENCIES_SELECTOR_MODEL,
        provider_available=False,
        provider_blocked=True,
        exact_provider_error="Failed to extract JSON from openai_chatgpt response",
    )
    assert _is_retriable_judge_output(out) is True


def test_bounded_retries_stop_after_success() -> None:
    calls: list[int] = []

    def invoke(attempt: int) -> JudgeOutput:
        calls.append(attempt)
        if attempt < 2:
            return JudgeOutput(
                judge_id="x1d_openai",
                provider_name="OpenAI",
                provider_key="openai_chatgpt",
                evaluator_mode="BLOCKED_RESPONSE_PARSE_ERROR",
                provider_status="BLOCKED_RESPONSE_PARSE_ERROR",
                model_name=pins.COMPETENCIES_SELECTOR_MODEL,
                provider_available=False,
                provider_blocked=True,
                exact_provider_error="Failed to extract JSON from openai_chatgpt response",
            )
        return JudgeOutput(
            judge_id="x1d_openai",
            provider_name="OpenAI",
            provider_key="openai_chatgpt",
            evaluator_mode="MODEL_BACKED",
            provider_status="MODEL_BACKED_PASS",
            model_name=pins.COMPETENCIES_SELECTOR_MODEL,
            provider_available=True,
            provider_blocked=False,
            exact_provider_error=None,
            pass_=True,
        )

    with (
        patch.dict("os.environ", {"APPS_RG_X1D_JUDGE_MAX_ATTEMPTS": "3"}),
        patch("apps_rg.runtime.judges.executive_summary_x1d.time.sleep"),
    ):
        out = _invoke_judge_with_bounded_retries(invoke, provider_key="openai_chatgpt")
    assert out.pass_ is True
    assert calls == [1, 2]


def test_extract_json_from_markdown_fence() -> None:
    text = '```json\n{"score_scale":"0_to_5","score":4.0,"threshold":4.0,"pass":true,"decisive_failure":false,"findings":[],"cited_sentence_indexes":[],"remediation_suggestions":[]}\n```'
    parsed = _extract_json_from_text(text)
    assert parsed is not None
    assert parsed.get("score_scale") == "0_to_5"
