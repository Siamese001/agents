"""Wave 3 guard: canned generator stub is gone and 5-5- model pins never bypass real transport."""
from __future__ import annotations

import importlib.util
from pathlib import Path
from types import SimpleNamespace

from apps_rg.runtime.providers import external_provider as ep
from apps_rg.runtime.providers.external_provider import ExternalProvider
from apps_rg.runtime.providers.provider_gateway import ProviderProfile


def test_inprocess_ide_provider_module_no_longer_exists():
    assert importlib.util.find_spec("apps_rg.runtime.providers.inprocess_ide_provider") is None
    providers_dir = Path(ep.__file__).resolve().parent
    assert not (providers_dir / "inprocess_ide_provider.py").exists()


def test_no_source_file_imports_inprocess_ide_provider_or_emits_msg_ide_id():
    src_root = Path(ep.__file__).resolve().parents[2]
    offenders: list[str] = []
    for py in src_root.rglob("*.py"):
        text = py.read_text(encoding="utf-8")
        if "inprocess_ide_provider" in text or "msg_ide_" in text or "_synthesize_executive_summary" in text:
            offenders.append(str(py))
    assert offenders == []


def test_claude_slug_under_external_api_fails_closed_never_http_never_canned_content(monkeypatch):
    """Keyed HTTP no longer exists: even with a key and the external_api override, nothing is called."""

    def fake_urlopen(*_a, **_k):
        raise AssertionError("no keyed HTTP request may be made")

    monkeypatch.setattr(ep.urllib.request, "urlopen", fake_urlopen)
    for model in ("claude-sonnet-5-5-high", "claude-sonnet-5-5"):
        prov = ExternalProvider(
            provider_profile=ProviderProfile.EXTERNAL_CLAUDE,
            model=model,
            environ={
                "APPS_RG_GENERATION_TRANSPORT": "external_api",
                "ANTHROPIC_API_KEY": "sk-ant-fake",
            },
        )
        res = prov.generate(
            SimpleNamespace(user_instruction="Generate executive summary JSON"),
            token_budget=600,
            timeout_seconds=15,
        )
        assert res.runtime_generation_status == "BLOCKED"
        assert res.provider_attempted is False
        assert res.raw_model_output == ""
        assert "FAIL_CLOSED_NO_COMMERCIAL_LLM" in (res.exact_provider_error or "")
        assert "sk-ant-fake" not in (res.exact_provider_error or "")


def test_drafting_pin_blocks_when_claude_cli_unconfigured(monkeypatch):
    from apps_rg.runtime.section_model_limits import resolve_section_generation_model
    from infrastructure.sdks_mcps import host_cli_drafting_transport as cli

    monkeypatch.setattr(cli, "_DEFAULT_CLAUDE_BIN_CANDIDATES", (), raising=False)
    monkeypatch.setattr(cli.shutil, "which", lambda *_a, **_k: None, raising=False)
    prov = ExternalProvider(
        provider_profile=ProviderProfile.EXTERNAL_CLAUDE,
        model=resolve_section_generation_model("executive_summary"),
        environ={"APPS_RG_GENERATION_TRANSPORT": "claude_cli", "CLAUDE_CLI_BIN": "/nonexistent/claude"},
    )
    compiled = SimpleNamespace(
        user_instruction="Generate executive summary JSON",
    )
    res = prov.generate(compiled, token_budget=600, timeout_seconds=15)
    assert res.runtime_generation_status == "BLOCKED"
    assert res.provider_attempted is False
    assert res.raw_model_output == ""
    assert "Claude CLI drafting session unavailable" in (res.exact_provider_error or "")


def test_openai_cli_pin_under_ide_cli_blocks_when_cli_unconfigured(monkeypatch):
    from apps_rg.runtime.providers.ide_cli_generation import ide_cli_generation_models
    from infrastructure.sdks_mcps import openai_cli_transport as shared_openai_cli

    # No OPENAI_CLI_BIN and no ChatGPT app bundle (PATH is never searched).
    monkeypatch.delenv("OPENAI_CLI_BIN", raising=False)
    monkeypatch.setattr(shared_openai_cli, "default_openai_cli_bin_candidates", lambda: ())
    prov = ExternalProvider(
        provider_profile=ProviderProfile.EXTERNAL_CLAUDE,
        model=ide_cli_generation_models()[0],
        environ={"APPS_RG_GENERATION_TRANSPORT": "ide_cli", "OPENAI_CLI_BIN": ""},
    )
    res = prov.generate(SimpleNamespace(user_instruction="Review JSON"), token_budget=600, timeout_seconds=15)
    assert res.runtime_generation_status == "BLOCKED"
    assert res.provider_attempted is False
    assert "IDE CLI generation session unavailable" in (res.exact_provider_error or "")
