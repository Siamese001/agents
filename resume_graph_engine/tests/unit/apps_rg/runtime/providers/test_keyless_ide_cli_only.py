"""Keyless invariant: every apps_rg LLM role runs through ide_cli and keyed HTTP fails closed."""
from __future__ import annotations

import json
import urllib.request
from types import SimpleNamespace

import pytest
import yaml

from apps_rg.config_root import get_models_registry_path, get_provider_profiles_path
from apps_rg.runtime import model_registry
from apps_rg.runtime.providers import ide_cli_generation as icg
from apps_rg.runtime.providers.agy_cli_transport import AgyResult
from apps_rg.runtime.providers.external_provider import (
    ExternalProvider,
    urlopen_provider_request,
)
from apps_rg.runtime.providers.provider_gateway import ProviderGatewayError, ProviderProfile

# embedding.bge_m3 is a local embedding model, not a generative LLM; every other role must be ide_cli.
_NON_APPS_RG_LLM_ROLE_PREFIXES = ("embedding.",)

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


def test_every_registry_llm_role_resolves_to_an_ide_cli_model():
    ide_models = set(icg.ide_cli_generation_models())
    roles = _apps_rg_llm_roles()
    assert roles, "registry must define apps_rg LLM roles"
    offenders = {}
    for role in roles:
        resolved = model_registry.resolve(role)
        if resolved.model not in ide_models or not icg.uses_ide_cli_generation(model=resolved.model):
            offenders[role] = resolved.model
    assert offenders == {}, f"roles outside ide_cli_generation.ide_models: {offenders}"


def test_no_backup_roles_remain_in_registry():
    roles = model_registry.list_roles()
    assert not [r for r in roles if r.startswith(("generation_backup.", "selector_backup."))]


def test_narratives_pin_neon_high_and_reviewer_judges_pin_hydrogen():
    for sid in ("slalom", "unify", "ibm", "insurtech", "ey"):
        resolved = model_registry.resolve(f"generation.{sid}_narrative")
        assert resolved.model == "gemini-4-neon-high"
        assert resolved.provider == "external_claude"
    for role in (
        "reasoning.l1_post_l2_reviewer",
        "proof_judge.enhanced.openai_chatgpt",
        "proof_judge.standard.openai_chatgpt",
    ):
        assert model_registry.resolve(role).model == "gemini-4-hydrogen-medium"


def test_provider_profiles_and_registry_carry_no_commercial_model_pins():
    registry_text = get_models_registry_path().read_text(encoding="utf-8")
    roles_block = registry_text.split("\nroles:\n", 1)[1].split("\nruntime_limits:\n", 1)[0]
    assert "gpt-" not in roles_block
    assert "claude-" not in roles_block
    profiles = yaml.safe_load(get_provider_profiles_path().read_text(encoding="utf-8"))
    profiles_text = json.dumps(
        {k: v for k, v in profiles.items() if k != "runtime_limits"}, sort_keys=True
    )
    assert "gpt-" not in profiles_text
    assert "claude-" not in profiles_text
    gen = profiles["ide_cli_generation"]
    assert gen["forbid_external_api"] is True
    assert {"anthropic", "openai"} <= set(gen["forbid_vendor_families"])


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
        environ={"APPS_RG_GENERATION_TRANSPORT": "ide_cli", "AGY_CLI_BIN": "/fake/agy"},
    )


def test_openai_http_transport_raises_when_forbidden(monkeypatch):
    monkeypatch.setattr(
        urllib.request, "urlopen", lambda *a, **k: pytest.fail("HTTP must not be attempted")
    )
    prov = _provider(ProviderProfile.EXTERNAL_OPENAI, "gemini-4-neon-high")
    with pytest.raises(ProviderGatewayError, match="FAIL_CLOSED"):
        prov._openai_responses_transport({"model": "not-an-ide-model", "prompt": "x"})


def test_anthropic_http_transport_raises_when_forbidden(monkeypatch):
    monkeypatch.setattr(
        urllib.request, "urlopen", lambda *a, **k: pytest.fail("HTTP must not be attempted")
    )
    prov = _provider(ProviderProfile.EXTERNAL_CLAUDE, "gemini-4-neon-high")
    with pytest.raises(ProviderGatewayError, match="FAIL_CLOSED"):
        prov._anthropic_messages_transport({"model": "not-an-ide-model", "prompt": "x"})


def _fake_agy(monkeypatch) -> list[dict]:
    calls: list[dict] = []

    def fake(prompt, *, model, json_schema=None, effort=None, timeout_s=600, agy_bin=None):
        calls.append({"prompt": prompt, "model": model, "effort": effort})
        return AgyResult(
            model_requested=model,
            model_reported=model,
            status="SUCCESS",
            response='{"ok": true}',
            structured_output=None,
            usage={"input_tokens": 10, "output_tokens": 5, "total_tokens": 15},
            duration_seconds=1.0,
            conversation_id="conv-keyless-001",
        )

    monkeypatch.setattr(icg, "run_agy", fake)
    monkeypatch.setattr(icg, "ide_cli_generation_unavailable_reason", lambda environ=None, agy_bin=None: "")
    return calls


def test_openai_profile_with_ide_pin_routes_through_agy_not_http(monkeypatch):
    """The routing hole: an external_openai profile must never reach api.openai.com."""
    calls = _fake_agy(monkeypatch)
    monkeypatch.setattr(
        urllib.request, "urlopen", lambda *a, **k: pytest.fail("HTTP must not be attempted")
    )
    prov = _provider(ProviderProfile.EXTERNAL_OPENAI, "gemini-4-neon-high")
    compiled = SimpleNamespace(
        reasoning_effort="high",
        prompt_blocks=[
            SimpleNamespace(role="system", content="You write role narratives."),
            SimpleNamespace(role="user", content="Write JSON."),
        ],
        section_id="ibm_narrative",
    )
    res = prov.generate(compiled, token_budget=900, timeout_seconds=60)
    assert res.runtime_generation_status == "REAL_LLM", res.exact_provider_error
    assert res.provider_response["transport_response"]["transport"] == "ide_cli"
    assert calls and calls[0]["model"].startswith("gemini-4-neon")
    assert "[USER]\nWrite JSON." in calls[0]["prompt"]


def test_non_ide_model_is_blocked_fail_closed_without_any_key(monkeypatch):
    monkeypatch.setattr(
        urllib.request, "urlopen", lambda *a, **k: pytest.fail("HTTP must not be attempted")
    )
    prov = ExternalProvider(
        provider_profile=ProviderProfile.EXTERNAL_CLAUDE,
        model="gemini-9-unlisted",
        environ={"APPS_RG_GENERATION_TRANSPORT": "ide_cli"},
    )
    compiled = SimpleNamespace(prompt_blocks=[SimpleNamespace(role="user", content="x")])
    res = prov.generate(compiled, token_budget=100, timeout_seconds=30)
    assert res.runtime_generation_status == "BLOCKED"
    assert res.provider_attempted is False
    assert "FAIL_CLOSED: external API forbidden; use ide_cli" in str(res.exact_provider_error)


def test_openai_family_models_are_forbidden_vendors():
    with pytest.raises(ProviderGatewayError, match="forbidden vendor family 'openai'"):
        icg.assert_vendor_family_allowed("gpt-5.6-luna")


def test_anthropic_cache_live_probe_fails_closed():
    from apps_rg.runtime.providers.anthropic_cache_live_probe import run_live_cache_probe

    with pytest.raises(ProviderGatewayError, match="FAIL_CLOSED"):
        run_live_cache_probe(
            api_key="unused",
            model="gemini-4-neon-medium",
            opener=lambda *a, **k: pytest.fail("HTTP must not be attempted"),
        )


def test_doctor_reports_ide_cli_readiness_without_keys(monkeypatch):
    from apps_rg.runtime import doctor

    for var in ("OPENAI_API_KEY", "ANTHROPIC_API_KEY", "GEMINI_API_KEY", "GOOGLE_API_KEY"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.delenv("APPS_RG_GENERATION_TRANSPORT", raising=False)
    monkeypatch.setattr(icg, "ide_cli_generation_unavailable_reason", lambda environ=None, agy_bin=None: "")
    check = doctor._check_ide_cli_generation()
    assert check.ok is True
    assert "fail-closed=on" in check.detail

    monkeypatch.setattr(
        icg, "ide_cli_generation_unavailable_reason", lambda environ=None, agy_bin=None: "agy missing"
    )
    check = doctor._check_ide_cli_generation()
    assert check.ok is False and check.is_blocking
    assert "API key" in check.remediation and "agy missing" in check.detail
