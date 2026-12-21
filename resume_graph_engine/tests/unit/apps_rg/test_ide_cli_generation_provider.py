"""Faked-CLI tests for the keyless generation provider: Claude CLI drafting pins, OpenAI CLI reasoning pins."""
from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from apps_rg.runtime.providers import ide_cli_generation as icg
from apps_rg.runtime.providers.openai_cli_transport import (
    OpenAICliUnavailable,
    OpenAICliModelUnavailableError,
    OpenAICliQuotaExhaustedError,
    OpenAICliResult,
    OpenAICliTimeoutError,
    OpenAICliToolUseError,
    OpenAICliTransportError,
    clear_openai_cli_quota_cooldowns,
)
from apps_rg.runtime.providers.external_provider import ExternalProvider
from apps_rg.runtime.providers.provider_gateway import ProviderGatewayError, ProviderProfile


#: The approved OpenAI CLI reasoning pin (``ide_cli_generation.ide_models``); never spelled in production code.
OPENAI_CLI_PIN = icg.ide_cli_generation_models()[0]
OPENAI_CLI_ENV = {"APPS_RG_GENERATION_TRANSPORT": "ide_cli", "OPENAI_CLI_BIN": "/fake/codex"}


@pytest.fixture
def ide_gen_env(monkeypatch):
    monkeypatch.setenv("APPS_RG_GENERATION_TRANSPORT", "ide_cli")
    monkeypatch.setattr(icg, "ide_cli_generation_unavailable_reason", lambda environ=None, openai_cli_bin=None: "")
    clear_openai_cli_quota_cooldowns()
    yield
    clear_openai_cli_quota_cooldowns()


def _fake_openai_cli_gen(monkeypatch, *, response_text=None, error=None, effort_sink=None):
    calls: list[dict] = []
    default_payload = json.dumps(
        {
            "executive_summary_sentences": [
                {"sentence_index": 1, "text": "Led 45 engineers delivering cloud AI modernization.", "source_fact_ids": ["bul_1"]}
            ],
            "claim_ledger": [{"sentence_index": 1, "source_fact_ids": ["bul_1"]}],
        }
    )

    def fake(prompt, model, json_schema=None, effort=None, timeout_s=600, openai_cli_bin=None):
        calls.append({"prompt": prompt, "model": model, "effort": effort, "timeout_s": timeout_s, "openai_cli_bin": openai_cli_bin})
        if effort_sink is not None:
            effort_sink.append(effort)
        if error is not None:
            raise error
        return OpenAICliResult(
            model_requested=model,
            judge_model_label=model,
            effort=effort or "low",
            status="SUCCESS",
            response=default_payload if response_text is None else response_text,
            structured_output=None,
            usage={
                "input_tokens": 12400,
                "cached_input_tokens": 8000,
                "output_tokens": 620,
                "thinking_tokens": 310,
                "total_tokens": 13020,
            },
            thread_id="thread-gen-001",
            duration_seconds=18.4,
        )

    monkeypatch.setattr(icg, "run_openai_cli", fake)
    return calls


def test_product_config_selects_claude_cli_for_drafting_pins_and_openai_cli_for_reasoning_pins(monkeypatch):
    monkeypatch.delenv("APPS_RG_GENERATION_TRANSPORT", raising=False)
    assert icg.generation_transport() == "claude_cli"
    assert icg.uses_ide_cli_generation(model="claude-sonnet-5-5") is True
    assert icg.uses_ide_cli_generation(model="claude-opus-5-5") is True
    assert icg.uses_cli_drafting(model="claude-sonnet-5-5") is True
    assert icg.uses_ide_cli_generation(model=OPENAI_CLI_PIN) is True
    assert icg.uses_cli_drafting(model=OPENAI_CLI_PIN) is False
    assert icg.is_openai_cli_reasoning_pin(OPENAI_CLI_PIN) is True
    assert icg.is_openai_cli_reasoning_pin("claude-sonnet-5-5") is False
    assert icg.uses_ide_cli_generation(model="claude-sonnet-5-5-high") is False
    assert icg.uses_ide_cli_generation(model="gpt-5.6-luna") is False


def test_unknown_generation_transport_fails_closed(monkeypatch):
    monkeypatch.setenv("APPS_RG_GENERATION_TRANSPORT", "smoke_signal")
    with pytest.raises(ProviderGatewayError, match="unknown generation transport"):
        icg.generation_transport()


def test_successful_ide_cli_generation_returns_keyed_response_shape_and_real_usage(ide_gen_env, monkeypatch):
    calls = _fake_openai_cli_gen(monkeypatch)
    prov = ExternalProvider(
        provider_profile=ProviderProfile.EXTERNAL_CLAUDE,
        model=OPENAI_CLI_PIN,
        environ=dict(OPENAI_CLI_ENV),
    )
    compiled = SimpleNamespace(
        reasoning_effort="high",
        prompt_blocks=[
            SimpleNamespace(role="system", content="You are a resume writer."),
            SimpleNamespace(role="user", content="Write JSON."),
        ],
        anthropic_payload={
            "system": [{"type": "text", "text": "You are a resume writer.", "cache_control": {"type": "ephemeral"}}],
            "messages": [{"role": "user", "content": "Write JSON."}],
        },
        anthropic_cache_receipt_seed={"section_id": "l1_post_l2_reviewer"},
    )
    res = prov.generate(compiled, token_budget=1800, timeout_seconds=120)
    expected_slug = icg.resolve_ide_cli_generation_slug(OPENAI_CLI_PIN)
    assert res.runtime_generation_status == "REAL_LLM"
    assert res.provider_attempted is True and res.provider_available is True
    assert res.exact_provider_error is None
    assert res.model == expected_slug
    # A reasoning role is not a drafting section, so the requested OpenAI CLI pin is the expected model.
    assert res.provider_response.get("expected_model") == expected_slug
    assert res.provider_response.get("degraded_writer") is False
    parsed = json.loads(res.raw_model_output)
    assert parsed["executive_summary_sentences"][0]["source_fact_ids"] == ["bul_1"]

    tr = res.provider_response["transport_response"]
    assert tr["transport"] == "ide_cli" and tr["cli_transport"] == "openai_cli"
    assert tr["conversation_id"] == "thread-gen-001"
    assert tr["raw_response"]["id"] == "thread-gen-001"
    assert tr["raw_response"]["model_requested"] == OPENAI_CLI_PIN
    assert tr["raw_response"]["model_reported"] is None
    assert tr["raw_response"]["cli_slug"] == expected_slug
    assert tr["raw_response"]["usage"]["input_tokens"] == 12400
    assert tr["raw_response"]["usage"]["output_tokens"] == 620
    assert tr["raw_response"]["usage"]["cache_read_input_tokens"] == 8000
    assert res.provider_response["anthropic_prompt_cache_transport"] == {
        "cache_directives_requested": True,
        "cache_directives_transmitted": False,
        "capability_source": "ide_cli_transport",
    }
    assert calls[0]["model"] == expected_slug and calls[0]["openai_cli_bin"] == "/fake/codex"
    assert "[SYSTEM INSTRUCTIONS]" in calls[0]["prompt"]
    assert "[USER]\nWrite JSON." in calls[0]["prompt"]


@pytest.mark.parametrize("section_id", ["executive_summary", "headline", "unify_narrative"])
def test_openai_cli_reasoning_pin_never_drafts_a_section(ide_gen_env, monkeypatch, section_id):
    """Only Claude drafts: OpenAI CLI-written work could not be judged by a different family, so it is refused."""
    calls = _fake_openai_cli_gen(monkeypatch)
    prov = ExternalProvider(provider_profile=ProviderProfile.EXTERNAL_CLAUDE, model=OPENAI_CLI_PIN, environ=dict(OPENAI_CLI_ENV))
    res = prov.generate(
        SimpleNamespace(user_instruction="Write it", section_id=section_id), token_budget=900, timeout_seconds=60
    )
    assert res.runtime_generation_status == "BLOCKED" and res.raw_model_output == ""
    assert "only an approved Claude model drafts" in (res.exact_provider_error or "")
    assert calls == []


def test_call_ide_cli_generation_refuses_drafting_section_on_openai_cli_under_claude_cli(monkeypatch):
    calls = _fake_openai_cli_gen(monkeypatch)
    with pytest.raises(ProviderGatewayError, match="would draft on the OpenAI CLI"):
        icg.call_ide_cli_generation(
            request={"section_id": "executive_summary"},
            body={"model": OPENAI_CLI_PIN, "messages": [{"role": "user", "content": "x"}]},
            environ={"APPS_RG_GENERATION_TRANSPORT": "claude_cli", "OPENAI_CLI_BIN": "/fake/codex"},
        )
    assert calls == []


def test_openai_cli_forbidden_families_never_include_openai_and_always_include_the_writer():
    """Gap #1: the OpenAI CLI guard forbids the writer's family (anthropic) and Gemini, never OpenAI itself."""
    fams = icg.openai_cli_forbidden_vendor_families()
    assert "openai" not in fams
    assert {"anthropic", "google_gemini"} <= set(fams)
    assert icg.assert_openai_cli_reasoning_model(OPENAI_CLI_PIN, context="t") == OPENAI_CLI_PIN
    for bad in ("claude-sonnet-5-5", "gemini-4-carbon-high"):
        with pytest.raises(ProviderGatewayError):
            icg.assert_openai_cli_vendor_family_allowed(bad, context="t")
    with pytest.raises(ProviderGatewayError):
        icg.assert_openai_cli_reasoning_model("gpt-5.6-luna", context="t")  # openai, but not an approved OpenAI CLI model
    # The drafting guard still forbids OpenAI: OpenAI CLI never drafts.
    assert "openai" in icg.forbidden_vendor_families()


def test_quota_exhausted_openai_cli_generation_with_one_model_fails_closed(ide_gen_env, monkeypatch):
    calls = _fake_openai_cli_gen(monkeypatch, error=OpenAICliQuotaExhaustedError("usage limit reached"))
    with pytest.raises(ProviderGatewayError, match="IDE CLI generation failed"):
        icg.call_ide_cli_generation(
            request={"section_id": "l1_post_l2_reviewer"},
            body={"model": OPENAI_CLI_PIN, "messages": [{"role": "user", "content": "x"}]},
            environ=dict(OPENAI_CLI_ENV),
        )
    assert [c["model"] for c in calls] == [OPENAI_CLI_PIN]


@pytest.mark.parametrize(
    "err",
    [
        OpenAICliModelUnavailableError("model is not available on this account"),
        OpenAICliToolUseError("OpenAI CLI ran a tool despite the read-only sandbox: shell"),
        OpenAICliTimeoutError("codex exec timed out after 300s"),
        OpenAICliUnavailable("OpenAI CLI is not signed in"),
        OpenAICliTransportError("OpenAI CLI exit=1: corrupt stream"),
    ],
)
def test_every_cli_error_becomes_blocked_provider_result(ide_gen_env, monkeypatch, err):
    _fake_openai_cli_gen(monkeypatch, error=err)
    prov = ExternalProvider(
        provider_profile=ProviderProfile.EXTERNAL_CLAUDE,
        model=OPENAI_CLI_PIN,
        environ=dict(OPENAI_CLI_ENV),
    )
    compiled = SimpleNamespace(
        user_instruction="Write bullets",
    )
    res = prov.generate(compiled, token_budget=900, timeout_seconds=60)
    assert res.runtime_generation_status == "BLOCKED"
    assert res.provider_attempted is True
    assert res.provider_available is False
    assert res.raw_model_output == ""
    assert "IDE CLI generation failed" in (res.exact_provider_error or "")


def test_empty_cli_text_becomes_blocked_provider_result(ide_gen_env, monkeypatch):
    _fake_openai_cli_gen(monkeypatch, response_text="   ")
    prov = ExternalProvider(
        provider_profile=ProviderProfile.EXTERNAL_CLAUDE,
        model=OPENAI_CLI_PIN,
        environ=dict(OPENAI_CLI_ENV),
    )
    compiled = SimpleNamespace(user_instruction="Write bullets")
    res = prov.generate(compiled, token_budget=900, timeout_seconds=60)
    assert res.runtime_generation_status == "BLOCKED"
    assert res.raw_model_output == ""
    assert "empty text" in (res.exact_provider_error or "")


def test_empty_compiled_prompt_fails_closed_before_cli(ide_gen_env, monkeypatch):
    calls = _fake_openai_cli_gen(monkeypatch)
    prov = ExternalProvider(
        provider_profile=ProviderProfile.EXTERNAL_CLAUDE,
        model=OPENAI_CLI_PIN,
        environ=dict(OPENAI_CLI_ENV),
    )
    res = prov.generate(SimpleNamespace(), token_budget=900, timeout_seconds=60)
    assert res.runtime_generation_status == "BLOCKED"
    assert "empty prompt" in (res.exact_provider_error or "")
    assert calls == []


def test_forbidden_claude_slug_blocks_before_cli(ide_gen_env, monkeypatch):
    calls = _fake_openai_cli_gen(monkeypatch)
    prov = ExternalProvider(
        provider_profile=ProviderProfile.EXTERNAL_CLAUDE,
        model="claude-sonnet-5-5-high",
        environ=dict(OPENAI_CLI_ENV),
    )
    res = prov.generate(SimpleNamespace(user_instruction="Write summary"), token_budget=900, timeout_seconds=60)
    assert res.runtime_generation_status == "BLOCKED"
    assert res.provider_attempted is False
    assert "fail_closed_no_commercial_llm" in (res.exact_provider_error or "").lower()
    assert calls == []


def test_resolve_ide_cli_section_timeout_s_and_protect_high_budget(monkeypatch):
    monkeypatch.delenv("APPS_RG_IDE_CLI_GENERATION_TIMEOUT_S", raising=False)
    assert icg.resolve_ide_cli_section_timeout_s(None, protect_high=False) == 300.0
    assert icg.resolve_ide_cli_section_timeout_s(120, protect_high=False) == 120.0
    assert icg.resolve_ide_cli_section_timeout_s(10, protect_high=False) == 30.0
    assert icg.resolve_ide_cli_section_timeout_s(900, protect_high=False) == 600.0

    # protect_high ignores unconfigured or 180s default floor, defaults to 600s, respects <60s test timeout
    assert icg.resolve_ide_cli_section_timeout_s(None, protect_high=True) == 600.0
    assert icg.resolve_ide_cli_section_timeout_s(180.0, protect_high=True) == 600.0
    assert icg.resolve_ide_cli_section_timeout_s(300.0, protect_high=True) == 600.0
    assert icg.resolve_ide_cli_section_timeout_s(45.0, protect_high=True) == 45.0
    assert icg.resolve_ide_cli_section_timeout_s(700.0, protect_high=True) == 700.0
    assert icg.resolve_ide_cli_section_timeout_s(9999.0, protect_high=True) == 840.0

    # APPS_RG_IDE_CLI_GENERATION_TIMEOUT_S override bounded [30.0, 840.0]
    assert icg.resolve_ide_cli_section_timeout_s(180, environ={"APPS_RG_IDE_CLI_GENERATION_TIMEOUT_S": "720"}, protect_high=True) == 720.0
    assert icg.resolve_ide_cli_section_timeout_s(180, environ={"APPS_RG_IDE_CLI_GENERATION_TIMEOUT_S": "5"}, protect_high=True) == 30.0
    assert icg.resolve_ide_cli_section_timeout_s(180, environ={"APPS_RG_IDE_CLI_GENERATION_TIMEOUT_S": "1200"}, protect_high=True) == 840.0


def test_protect_high_attempt1_not_chopped_to_140s_and_top_no_tools_banner(ide_gen_env, monkeypatch):
    monkeypatch.delenv("APPS_RG_IDE_CLI_GENERATION_TIMEOUT_S", raising=False)
    calls = _fake_openai_cli_gen(monkeypatch)
    role = "reasoning.l1_cognitive_planner"
    assert role in icg.high_reasoning_roles()
    prov = ExternalProvider(
        provider_profile=ProviderProfile.EXTERNAL_CLAUDE,
        model=OPENAI_CLI_PIN,
        environ=dict(OPENAI_CLI_ENV),
    )
    compiled = SimpleNamespace(
        reasoning_effort="high",
        section_id=role,
        prompt_blocks=[
            SimpleNamespace(role="system", content="Follow rules."),
            SimpleNamespace(role="user", content="Write JSON."),
        ],
    )
    res = prov.generate(compiled, token_budget=2500, timeout_seconds=180)
    assert res.runtime_generation_status == "REAL_LLM"
    assert res.provider_response["effective_timeout_seconds"] == 600.0
    assert calls[0]["timeout_s"] >= 590 and calls[0]["effort"] == "high"

    built = calls[0]["prompt"]
    sys_idx = built.index("[SYSTEM INSTRUCTIONS]")
    top_slice = built[:sys_idx]
    assert "deny-all" in top_slice.lower()
    assert "read_file" in top_slice
    assert "Do NOT invoke" in top_slice

    from pathlib import Path
    import yaml

    tpl_path = Path(__file__).resolve().parents[3] / "src/apps_rg/prompt_assembly/templates/executive_summary_v2.yaml"
    sys_prompt = str(yaml.safe_load(tpl_path.read_text(encoding="utf-8")).get("system_prompt") or "")
    assert "read_file" in sys_prompt[:300]
    assert "disabled" in sys_prompt[:300].lower()


def test_cli_drafting_preflight_falls_back_to_desktop_app_bundle(monkeypatch):
    """With no CLAUDE_CLI_BIN and no `claude` on PATH, drafting resolves the Claude desktop app's bundled CLI."""
    assert icg.cli_drafting_desktop_bundle_allowed() is True
    seen: list[dict] = []

    def fake_ready(claude_bin=None, *, allow_desktop_bundle=False):
        seen.append({"claude_bin": claude_bin, "allow_desktop_bundle": allow_desktop_bundle})
        return (True, "") if allow_desktop_bundle else (False, "Claude Code CLI not found")

    monkeypatch.setattr(icg._cli_drafting, "claude_cli_ready", fake_ready)
    assert icg.cli_drafting_unavailable_reason({}) == ""
    assert seen == [{"claude_bin": None, "allow_desktop_bundle": True}]


def test_cli_drafting_run_passes_desktop_bundle_permission(monkeypatch):
    """The drafting call itself carries the same desktop-bundle permission as the preflight."""
    calls: list[dict] = []

    def fake_run_claude(prompt, **kwargs):
        calls.append(kwargs)
        raise icg._cli_drafting.ClaudeCliError("stop after capturing kwargs")

    monkeypatch.setattr(icg._cli_drafting, "run_claude", fake_run_claude)
    monkeypatch.setattr(icg, "cli_drafting_unavailable_reason", lambda environ=None, claude_bin=None: "")
    with pytest.raises(ProviderGatewayError):
        icg.call_cli_drafting_generation(
            request={"prompt": "Draft the summary."},
            body={"model": "claude-sonnet-5-5", "messages": [{"role": "user", "content": "Draft the summary."}]},
            environ={},
        )
    assert calls and calls[0]["allow_desktop_bundle"] is True
