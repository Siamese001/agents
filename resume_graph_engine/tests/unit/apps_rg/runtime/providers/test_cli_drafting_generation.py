"""Section drafting runs on an approved Claude model through the keyless headless Claude CLI.

Operator policy (12/20/2026): Claude drafts, the OpenAI CLI judges. These tests drive ``ExternalProvider.generate``
(the apps_rg drafting seam) against a fixture ``claude`` executable and check that:

- the child receives an approved model id, the section's reasoning effort, no tools, no MCP servers,
  no session persistence and no provider key in its environment;
- the drafted text feeds the lane's existing JSON parser unchanged;
- provenance (transport, drafting model label, reported model, session id) reaches the receipt;
- an unapproved model or a missing binary fails closed before any subprocess runs;
- a drafting section can never fall through to the OpenAI CLI under the Claude CLI transport.
"""

from __future__ import annotations

import json
import stat
import sys
import textwrap
from pathlib import Path
from types import SimpleNamespace

import pytest

from apps_rg.runtime.providers import ide_cli_generation as icg
from apps_rg.runtime.providers.external_provider import ExternalProvider
from apps_rg.runtime.providers.provider_gateway import ProviderGatewayError, ProviderProfile
from infrastructure.sdks_mcps import host_cli_drafting_transport as cct
from infrastructure.sdks_mcps.drafting_model_ssot import COMMERCIAL_LLM_KEY_NAMES

# Keep the product fail-closed posture (no keyed HTTP bypass from the unit-test harness).
KEYLESS_PRODUCT_CONFIG = True

_FAKE = textwrap.dedent(
    """\
    #!{python}
    import json, os, sys
    args = sys.argv[1:]
    if args == ["--version"]:
        print("2.1.345 (Claude Code)")
        sys.exit(0)
    prompt = sys.stdin.read()
    leaked = sorted(k for k in os.environ if k in {keys!r})
    with open(os.environ["FAKE_CLAUDE_LOG"], "w", encoding="utf-8") as fh:
        json.dump({{"argv": args, "prompt": prompt, "leaked": leaked}}, fh)
    model = args[args.index("--model") + 1]
    payload = {{"type": "result", "subtype": "success", "is_error": False,
               "result": os.environ.get("FAKE_CLAUDE_RESULT", "{{}}"), "session_id": "sess-draft-1",
               "duration_ms": 900, "usage": {{"input_tokens": 40, "output_tokens": 12}},
               "modelUsage": {{model + "-20261201": {{"inputTokens": 40}}}}}}
    print(json.dumps(payload))
    """
)

_HEADLINE_JSON = {
    "headline_line": "Executive Partner | Insurance Platform Modernization | Hyperscaler Partner Ecosystem | Runtime Governance",
    "claim_ledger": [],
}
_EXEC_JSON = {"resume_display_text": "Leads regulated insurance platform programs end to end.", "claim_ledger": []}


@pytest.fixture()
def fake_claude(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    binary = tmp_path / "claude"
    binary.write_text(_FAKE.format(python=sys.executable, keys=sorted(COMMERCIAL_LLM_KEY_NAMES)), encoding="utf-8")
    binary.chmod(binary.stat().st_mode | stat.S_IXUSR)
    log = tmp_path / "call.json"
    monkeypatch.setenv("APPS_RG_GENERATION_TRANSPORT", "claude_cli")
    monkeypatch.setenv(cct.CLAUDE_CLI_ENV_VAR, str(binary))
    monkeypatch.setenv("FAKE_CLAUDE_LOG", str(log))
    for key in ("ANTHROPIC_API_KEY", "OPENAI_API_KEY", "GOOGLE_API_KEY"):
        monkeypatch.setenv(key, "sk-test-not-real")
    cct._version_banner.cache_clear()
    return log


def _prompt(section_id: str, effort: str) -> SimpleNamespace:
    return SimpleNamespace(
        prompt_blocks=(
            SimpleNamespace(role="system", content=f"You draft the {section_id} section. Return JSON."),
            SimpleNamespace(role="user", content=f"Facts for {section_id}: F1, F2."),
        ),
        reasoning_effort=effort,
        section_id=section_id,
    )


def _provider(model: str) -> ExternalProvider:
    return ExternalProvider(provider_profile=ProviderProfile.EXTERNAL_CLAUDE, model=model)


def test_profiles_pin_every_section_to_an_approved_claude_drafter(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("APPS_RG_GENERATION_TRANSPORT", raising=False)
    expected = icg.expected_models_by_section()
    opus_sections = {"executive_summary", "competencies"}
    assert {s for s, m in expected.items() if m == "claude-opus-5-6"} == opus_sections
    assert {m for s, m in expected.items() if s not in opus_sections} == {"claude-sonnet-5-6"}
    assert set(expected.values()) <= set(icg.cli_drafting_models())
    assert icg.generation_transport() == "claude_cli"
    # The single "keyless CLI generation active" predicate stays true, so the frozen single-draft
    # bullet pool path and its deterministic selector passthrough still hold.
    assert icg.uses_ide_cli_generation()
    from apps_rg.runtime.reasoning import employment_bullet_pool

    monkeypatch.delenv("APPS_RG_SELF_CONSISTENCY_PATHS", raising=False)
    assert employment_bullet_pool.ide_cli_frozen_single_draft_active(frozen_allocation_materialized=True)


def test_headline_draft_runs_keyless_on_claude_cli_and_feeds_lane_parser(
    fake_claude: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("FAKE_CLAUDE_RESULT", json.dumps(_HEADLINE_JSON))
    result = _provider("claude-sonnet-5-6").generate(_prompt("headline", "medium"), token_budget=900)

    call = json.loads(fake_claude.read_text(encoding="utf-8"))
    argv = call["argv"]
    assert call["leaked"] == []
    assert argv[argv.index("--model") + 1] == "claude-sonnet-5-6"
    # The section's configured effort is a floor, so a "medium" request still drafts at high.
    assert argv[argv.index("--effort") + 1] == "high"
    assert argv[argv.index("--tools") + 1] == ""
    assert "--strict-mcp-config" in argv and "--no-session-persistence" in argv and "--bare" not in argv
    assert "You draft the headline section" in argv[argv.index("--system-prompt") + 1]
    assert "Facts for headline" in call["prompt"]

    assert result.runtime_generation_status == "REAL_LLM"
    assert result.model == "claude-sonnet-5-6"
    transport = result.provider_response["transport_response"]
    assert transport["transport"] == "claude_cli"
    assert transport["drafting_model_label"] == "Claude Sonnet 5.6"
    assert transport["model_reported"] == "claude-sonnet-5-6-20261201"
    assert transport["session_id"] == "sess-draft-1"
    assert result.provider_response["degraded_writer"] is False

    from apps_rg.runtime.sections.headline_v2.prompt_and_generate import parse_model_json

    parsed, err = parse_model_json(result.raw_model_output)
    assert err == "" and parsed == _HEADLINE_JSON


def test_executive_summary_drafts_on_opus_with_high_effort(fake_claude: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("FAKE_CLAUDE_RESULT", "```json\n" + json.dumps(_EXEC_JSON) + "\n```")
    result = _provider("claude-opus-5-6").generate(_prompt("executive_summary", "high"), token_budget=4096)
    argv = json.loads(fake_claude.read_text(encoding="utf-8"))["argv"]
    assert argv[argv.index("--model") + 1] == "claude-opus-5-6"
    assert argv[argv.index("--effort") + 1] == "high"
    assert result.runtime_generation_status == "REAL_LLM"
    assert result.provider_response["transport_response"]["drafting_model_label"] == "Claude Opus 5.6"

    from apps_rg.runtime.sections.executive_summary_v2.prompt_and_generate import (
        parse_strict_json_without_mutation,
    )

    parsed, display, _ledger, err = parse_strict_json_without_mutation(result.raw_model_output)
    assert err == "" and parsed is not None
    assert display == _EXEC_JSON["resume_display_text"]


@pytest.mark.parametrize("model", ["claude-opus-4-7", "claude-fable-5-2", "gpt-5.6-luna"])
def test_unapproved_drafting_model_blocks_before_any_subprocess(fake_claude: Path, model: str) -> None:
    result = _provider(model).generate(_prompt("headline", "medium"), token_budget=900)
    assert result.runtime_generation_status == "BLOCKED"
    assert result.provider_attempted is False
    assert not fake_claude.exists()


def test_missing_claude_binary_blocks_before_any_subprocess(
    fake_claude: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(cct.CLAUDE_CLI_ENV_VAR, str(fake_claude.parent / "no-such-claude"))
    cct._version_banner.cache_clear()
    result = _provider("claude-sonnet-5-6").generate(_prompt("headline", "medium"), token_budget=900)
    assert result.runtime_generation_status == "BLOCKED"
    assert result.provider_attempted is False
    assert "Claude" in str(result.exact_provider_error)
    assert not fake_claude.exists()


def test_drafting_section_never_falls_through_to_openai_cli(fake_claude: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def _openai_cli_must_not_run(*_a, **_k):
        raise AssertionError("OpenAI CLI must never draft a section under claude_cli")

    monkeypatch.setattr(icg, "run_openai_cli", _openai_cli_must_not_run)
    with pytest.raises(ProviderGatewayError, match="must be drafted by an approved Claude model"):
        icg.call_ide_cli_generation(
            request={"section_id": "headline", "prompt": "x"},
            body={"model": icg.ide_cli_generation_models()[0], "messages": [{"role": "user", "content": "x"}]},
        )


def test_drafting_guard_rejects_unlisted_or_unapproved_pins(fake_claude: Path) -> None:
    with pytest.raises(ProviderGatewayError, match="UNAPPROVED_DRAFTING_MODEL"):
        icg.call_cli_drafting_generation(
            request={"section_id": "headline"},
            body={"model": "claude-opus-4-7", "messages": [{"role": "user", "content": "x"}]},
        )
    with pytest.raises(ProviderGatewayError, match="drafting_models"):
        icg.call_cli_drafting_generation(
            request={"section_id": "headline"},
            body={"model": "claude-haiku-4-5", "messages": [{"role": "user", "content": "x"}]},
        )
    assert not fake_claude.exists()


def test_keyed_default_transport_fails_closed_without_reading_keys(fake_claude: Path) -> None:
    provider = ExternalProvider(provider_profile=ProviderProfile.EXTERNAL_OPENAI, model="gpt-5.6-luna")
    with pytest.raises(ProviderGatewayError, match="FAIL_CLOSED_NO_COMMERCIAL_LLM"):
        provider._default_transport({"model": "gpt-5.6-luna", "prompt": "x"})
