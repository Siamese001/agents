"""Keyless invariant: Claude drafts on the headless Claude CLI, OpenAI CLI runs every other role, keyed HTTP fails closed."""
from __future__ import annotations

import json
import urllib.request
from types import SimpleNamespace

import pytest
import yaml

from apps_rg.config_root import get_models_registry_path, get_provider_profiles_path
from apps_rg.runtime import model_registry
from apps_rg.runtime.providers import ide_cli_generation as icg
from apps_rg.runtime.providers.openai_cli_transport import OpenAICliResult
from apps_rg.runtime.providers.external_provider import (
    ExternalProvider,
    urlopen_provider_request,
)
from apps_rg.runtime.providers.provider_gateway import ProviderGatewayError, ProviderProfile

# embedding.bge_m3 is a local embedding model, not a generative LLM; every other role must be keyless CLI.
_NON_APPS_RG_LLM_ROLE_PREFIXES = ("embedding.",)
# Drafting roles run on an approved Claude model through the headless Claude CLI; all others on the OpenAI CLI.
# The apps_research brief writer drafts on the Claude CLI too (its registry rows mirror apps_research's profiles).
_DRAFTING_ROLE_PREFIXES = ("generation.", "repair.executive_voice", "apps_research.company_brief")

# Keep the product fail-closed posture (the apps_rg unit conftest lifts it for legacy HTTP tests).
KEYLESS_PRODUCT_CONFIG = True


@pytest.fixture(autouse=True)
def _product_transport_config(monkeypatch):
    """Use the checked-in transport config, not the unit-harness external_api override."""
    monkeypatch.delenv("APPS_RG_GENERATION_TRANSPORT", raising=False)
    monkeypatch.delenv("APPS_RG_JUDGE_TRANSPORT", raising=False)


def _apps_rg_llm_roles() -> list[str]:
    return [
        role
        for role in model_registry.list_roles()
        if not role.startswith(_NON_APPS_RG_LLM_ROLE_PREFIXES)
    ]


def test_every_registry_llm_role_resolves_to_a_keyless_cli_model():
    ide_models = set(icg.ide_cli_generation_models())
    drafting_models = set(icg.cli_drafting_models())
    roles = _apps_rg_llm_roles()
    assert roles, "registry must define apps_rg LLM roles"
    offenders = {}
    for role in roles:
        resolved = model_registry.resolve(role)
        if role.startswith(_DRAFTING_ROLE_PREFIXES):
            ok = resolved.model in drafting_models and icg.uses_cli_drafting(model=resolved.model)
        else:
            ok = resolved.model in ide_models and icg.uses_ide_cli_generation(model=resolved.model)
        if not ok or not icg.uses_ide_cli_generation(model=resolved.model):
            offenders[role] = resolved.model
    assert offenders == {}, f"roles outside the keyless CLI pins: {offenders}"


def test_no_backup_roles_remain_in_registry():
    roles = model_registry.list_roles()
    assert not [r for r in roles if r.startswith(("generation_backup.", "selector_backup."))]


def test_narratives_pin_claude_sonnet_and_reviewer_judges_pin_openai_cli():
    from infrastructure.sdks_mcps.openai_cli_judge_pairing import load_openai_cli_judge_pairing

    for sid in ("slalom", "unify", "ibm", "insurtech", "ey"):
        resolved = model_registry.resolve(f"generation.{sid}_narrative")
        assert resolved.model == "claude-sonnet-5-6"
        assert resolved.provider == "external_claude"
    slot2 = load_openai_cli_judge_pairing().slot2().model
    for role in (
        "reasoning.l1_post_l2_reviewer",
        "proof_judge.enhanced.openai_chatgpt",
        "proof_judge.standard.openai_chatgpt",
    ):
        assert model_registry.resolve(role).model == slot2


def test_provider_profiles_and_registry_carry_no_commercial_model_pins():
    from infrastructure.sdks_mcps.drafting_model_ssot import APPROVED_OPENAI_CLI_JUDGE_MODELS

    registry_text = get_models_registry_path().read_text(encoding="utf-8")
    roles_block = registry_text.split("\nroles:\n", 1)[1].split("\nruntime_limits:\n", 1)[0]
    assert "gemini-" not in roles_block
    gpt_roles = {
        role: model_registry.resolve(role).model
        for role in model_registry.list_roles()
        if model_registry.resolve(role).model.startswith("gpt-")
    }
    # The only gpt ids are approved OpenAI CLI models, and they never draft.
    assert set(gpt_roles.values()) <= APPROVED_OPENAI_CLI_JUDGE_MODELS
    assert not [r for r in gpt_roles if r.startswith(_DRAFTING_ROLE_PREFIXES)], gpt_roles
    claude_roles = {
        role: model_registry.resolve(role).model
        for role in model_registry.list_roles()
        if model_registry.resolve(role).model.startswith("claude-")
    }
    assert claude_roles and all(r.startswith(_DRAFTING_ROLE_PREFIXES) for r in claude_roles), claude_roles
    assert set(claude_roles.values()) <= set(icg.cli_drafting_models())
    profiles = yaml.safe_load(get_provider_profiles_path().read_text(encoding="utf-8"))
    profiles_text = json.dumps(
        {k: v for k, v in profiles.items() if k != "runtime_limits"}, sort_keys=True
    )
    assert "gemini-" not in profiles_text
    # Claude ids appear only as drafting pins, never as judges, selectors or reasoning roles.
    for block in ("judge_models", "ide_cli_judging", "selector_models", "reasoning_models"):
        assert "claude-" not in json.dumps(profiles[block], sort_keys=True), block
    assert not [m for m in profiles["ide_cli_generation"]["ide_models"] if m.startswith("claude-")]
    assert set(profiles["ide_cli_generation"]["ide_models"]) <= APPROVED_OPENAI_CLI_JUDGE_MODELS
    gen = profiles["ide_cli_generation"]
    assert gen["forbid_external_api"] is True
    assert gen["transport"] == "claude_cli"
    assert "openai" in set(gen["forbid_vendor_families"])
    judging_forbidden = set(profiles["ide_cli_judging"]["forbid_vendor_families"])
    assert {"anthropic", "google_gemini"} <= judging_forbidden and "openai" not in judging_forbidden


def test_external_api_forbidden_by_product_config():
    assert icg.external_api_forbidden() is True
    with pytest.raises(ProviderGatewayError, match="FAIL_CLOSED: external API forbidden; use ide_cli"):
        icg.assert_external_api_allowed("unit")


@pytest.mark.parametrize(
    "url",
    [
        "https://api.openai.com/v1/responses",
        "https://api.anthropic.com/v1/messages",
        "https://generativelanguage.googleapis.com/v1beta/models/x:generateContent",
    ],
)
def test_http_chokepoint_refuses_commercial_llm_hosts(url, monkeypatch):
    opened: list[str] = []
    monkeypatch.setattr(
        urllib.request, "urlopen", lambda *a, **k: opened.append("called")
    )
    req = urllib.request.Request(url, data=b"{}", method="POST")
    with pytest.raises(ProviderGatewayError, match="FAIL_CLOSED"):
        urlopen_provider_request(req, timeout=5)
    assert opened == []


def _provider(profile: ProviderProfile, model: str) -> ExternalProvider:
    return ExternalProvider(
        provider_profile=profile,
        model=model,
        environ={"APPS_RG_GENERATION_TRANSPORT": "ide_cli", "OPENAI_CLI_BIN": "/fake/codex"},
    )


OPENAI_CLI_PIN = icg.ide_cli_generation_models()[0]


@pytest.mark.parametrize("profile", [ProviderProfile.EXTERNAL_OPENAI, ProviderProfile.EXTERNAL_CLAUDE])
def test_keyed_http_transport_does_not_exist_and_fails_closed(monkeypatch, profile):
    monkeypatch.setattr(
        urllib.request, "urlopen", lambda *a, **k: pytest.fail("HTTP must not be attempted")
    )
    prov = _provider(profile, OPENAI_CLI_PIN)
    assert not hasattr(prov, "_openai_responses_transport")
    assert not hasattr(prov, "_anthropic_messages_transport")
    with pytest.raises(ProviderGatewayError, match="FAIL_CLOSED_NO_COMMERCIAL_LLM"):
        prov._default_transport({"model": "not-an-ide-model", "prompt": "x"})


def _fake_openai_cli(monkeypatch) -> list[dict]:
    calls: list[dict] = []

    def fake(prompt, model, json_schema=None, effort=None, timeout_s=600, openai_cli_bin=None):
        calls.append({"prompt": prompt, "model": model, "effort": effort})
        return OpenAICliResult(
            model_requested=model,
            judge_model_label=model,
            effort=effort or "low",
            status="SUCCESS",
            response='{"ok": true}',
            structured_output=None,
            usage={"input_tokens": 10, "output_tokens": 5, "total_tokens": 15},
            thread_id="thread-keyless-001",
            duration_seconds=1.0,
        )

    monkeypatch.setattr(icg, "run_openai_cli", fake)
    monkeypatch.setattr(icg, "ide_cli_generation_unavailable_reason", lambda environ=None, openai_cli_bin=None: "")
    return calls


def test_openai_profile_with_ide_pin_routes_through_openai_cli_not_http(monkeypatch):
    """The routing hole: an external_openai profile must never reach api.openai.com."""
    calls = _fake_openai_cli(monkeypatch)
    monkeypatch.setattr(
        urllib.request, "urlopen", lambda *a, **k: pytest.fail("HTTP must not be attempted")
    )
    prov = _provider(ProviderProfile.EXTERNAL_OPENAI, OPENAI_CLI_PIN)
    compiled = SimpleNamespace(
        reasoning_effort="high",
        prompt_blocks=[
            SimpleNamespace(role="system", content="You review the plan."),
            SimpleNamespace(role="user", content="Write JSON."),
        ],
        section_id="reasoning.l1_post_l2_reviewer",
    )
    res = prov.generate(compiled, token_budget=900, timeout_seconds=60)
    assert res.runtime_generation_status == "REAL_LLM", res.exact_provider_error
    assert res.provider_response["transport_response"]["transport"] == "ide_cli"
    assert res.provider_response["transport_response"]["cli_transport"] == "openai_cli"
    assert calls and calls[0]["model"] == OPENAI_CLI_PIN
    assert "[USER]\nWrite JSON." in calls[0]["prompt"]


def test_non_ide_model_is_blocked_fail_closed_without_any_key(monkeypatch):
    monkeypatch.setattr(
        urllib.request, "urlopen", lambda *a, **k: pytest.fail("HTTP must not be attempted")
    )
    prov = ExternalProvider(
        provider_profile=ProviderProfile.EXTERNAL_CLAUDE,
        model="unlisted-model-9",
        environ={"APPS_RG_GENERATION_TRANSPORT": "ide_cli"},
    )
    compiled = SimpleNamespace(prompt_blocks=[SimpleNamespace(role="user", content="x")])
    res = prov.generate(compiled, token_budget=100, timeout_seconds=30)
    assert res.runtime_generation_status == "BLOCKED"
    assert res.provider_attempted is False
    assert "FAIL_CLOSED: external API forbidden; use ide_cli" in str(res.exact_provider_error)
    assert "FAIL_CLOSED_NO_COMMERCIAL_LLM" in str(res.exact_provider_error)


def test_openai_family_models_are_forbidden_vendors():
    with pytest.raises(ProviderGatewayError, match="forbidden vendor family 'openai'"):
        icg.assert_vendor_family_allowed("gpt-5.6-luna")


def test_anthropic_cache_live_probe_fails_closed():
    from apps_rg.runtime.providers.anthropic_cache_live_probe import run_live_cache_probe

    with pytest.raises(ProviderGatewayError, match="FAIL_CLOSED"):
        run_live_cache_probe(
            api_key="unused",
            model=OPENAI_CLI_PIN,
            opener=lambda *a, **k: pytest.fail("HTTP must not be attempted"),
        )


def test_doctor_reports_ide_cli_readiness_without_keys(monkeypatch):
    from apps_rg.runtime import doctor

    for var in ("OPENAI_API_KEY", "ANTHROPIC_API_KEY", "GEMINI_API_KEY", "GOOGLE_API_KEY"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.delenv("APPS_RG_GENERATION_TRANSPORT", raising=False)
    monkeypatch.setattr(icg, "cli_drafting_unavailable_reason", lambda environ=None, claude_bin=None: "")
    monkeypatch.setattr(icg, "ide_cli_generation_unavailable_reason", lambda environ=None, openai_cli_bin=None: "")
    check = doctor._check_ide_cli_generation()
    assert check.ok is True
    assert "fail-closed=on" in check.detail
    assert doctor._check_ide_cli_judging().ok is True

    monkeypatch.setattr(
        icg, "cli_drafting_unavailable_reason", lambda environ=None, claude_bin=None: "claude missing"
    )
    monkeypatch.setattr(
        icg, "ide_cli_generation_unavailable_reason", lambda environ=None, openai_cli_bin=None: "OpenAI CLI missing"
    )
    check = doctor._check_ide_cli_generation()
    assert check.ok is False and check.is_blocking
    assert "API key" in check.remediation and "claude missing" in check.detail
    judging = doctor._check_ide_cli_judging()
    assert judging.is_blocking and "OpenAI CLI missing" in judging.detail and "OPENAI_CLI_BIN" in judging.remediation
