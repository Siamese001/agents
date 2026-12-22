from __future__ import annotations

import urllib.request

import pytest

import apps_rg.runtime.judges.bullet_pool_claude_selector as subject
import apps_rg.runtime.judges.executive_summary_x1d as x1d
from apps_rg.runtime.providers.provider_gateway import ProviderGatewayError


def test_anthropic_pool_selector_is_refused_even_with_a_key_and_never_calls_http(
    monkeypatch,
    tmp_path,
) -> None:
    """Selectors run on the OpenAI CLI only: a Claude selector pin fails closed before any HTTP request is built."""
    monkeypatch.setenv("APPS_RG_ANTHROPIC_PROMPT_CACHE", "1")
    monkeypatch.setattr(x1d, "_judge_live_https_allowed_under_pytest", lambda: True)

    def _urlopen(*_a, **_k):
        raise AssertionError("a Claude selector must never reach the network")

    monkeypatch.setattr(urllib.request, "urlopen", _urlopen)

    with pytest.raises(ProviderGatewayError, match="forbidden vendor family 'anthropic'"):
        subject._call_anthropic_pool_selector(
            api_key="test-key",
            prompt="SELECTION_SCHEMA stable\n\nCANDIDATE POOL\npath_index=0 bullet text",
            model="claude-sonnet-5-5",
            reasoning_effort="high",
            input_hash="input-hash",
            model_source="unit",
            artifact_dir=tmp_path,
        )
    assert not (tmp_path / "bullet_pool_selector_cache_receipt.json").exists()


def test_anthropic_pool_selector_cache_flag_off_uses_plain_system() -> None:
    assert subject._selector_system_for_anthropic() == subject.POOL_SELECTOR_SYSTEM_PROMPT
