"""Headless Claude CLI drafting transport: approved models only, keyless child env, no tools, receipts."""

from __future__ import annotations

import json
import os
import stat
import sys
import textwrap
from pathlib import Path

import pytest

from infrastructure.sdks_mcps import host_cli_drafting_transport as cct
from infrastructure.sdks_mcps.drafting_model_ssot import COMMERCIAL_LLM_KEY_NAMES, UnapprovedDraftingModelError

_FAKE = textwrap.dedent(
    """\
    #!{python}
    import json, os, sys
    args = sys.argv[1:]
    if args == ["--version"]:
        print("2.1.345 (Claude Code)")
        sys.exit(0)
    log = os.environ["FAKE_CLAUDE_LOG"]
    prompt = sys.stdin.read()
    leaked = sorted(k for k in os.environ if k in {keys!r})
    with open(log, "w", encoding="utf-8") as fh:
        json.dump({{"argv": args, "prompt": prompt, "leaked": leaked, "cwd": os.getcwd(),
                   "env_keys": sorted(os.environ)}}, fh)
    mode = os.environ.get("FAKE_CLAUDE_MODE", "ok")
    model = args[args.index("--model") + 1]
    reported = os.environ.get("FAKE_CLAUDE_REPORTED", model)
    if mode == "fail":
        print("boom", file=sys.stderr)
        sys.exit(3)
    if mode == "stray":
        open("stray.txt", "w").close()
    payload = {{"type": "result", "subtype": "success", "is_error": mode == "is_error",
               "result": "DRAFT:" + prompt, "session_id": "sess-1", "duration_ms": 1200,
               "usage": {{"input_tokens": 10, "output_tokens": 5}},
               "modelUsage": ({{}} if mode == "no_usage" else {{reported: {{"inputTokens": 10}}}})}}
    thinking = int(os.environ.get("FAKE_CLAUDE_THINKING", "0"))
    if thinking:
        # The real CLI bundles thinking inside output_tokens and reports it only as nested details.
        payload["usage"]["output_tokens"] += thinking
        if mode == "model_usage_thinking":
            payload["modelUsage"][reported]["thinkingTokens"] = thinking
        else:
            payload["usage"]["output_tokens_details"] = {{"thinking_tokens": thinking}}
    if "--json-schema" in args:
        payload["structured_output"] = {{"ok": True}}
    print(json.dumps(payload))
    """
)


@pytest.fixture()
def fake_claude(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    binary = tmp_path / "claude"
    binary.write_text(
        _FAKE.format(python=sys.executable, keys=sorted(COMMERCIAL_LLM_KEY_NAMES)), encoding="utf-8"
    )
    binary.chmod(binary.stat().st_mode | stat.S_IXUSR)
    log = tmp_path / "call.json"
    monkeypatch.setenv(cct.CLAUDE_CLI_ENV_VAR, str(binary))
    monkeypatch.setenv("FAKE_CLAUDE_LOG", str(log))
    for key in ("ANTHROPIC_API_KEY", "OPENAI_API_KEY", "GEMINI_API_KEY"):
        monkeypatch.setenv(key, "sk-test-not-real")
    cct._version_banner.cache_clear()
    return log


def test_run_claude_uses_approved_model_keyless_env_and_no_tools(fake_claude: Path) -> None:
    result = cct.run_claude("Write the summary.", model="claude-sonnet-5-5", effort="high", timeout_s=30)
    call = json.loads(fake_claude.read_text(encoding="utf-8"))
    assert call["leaked"] == []
    assert call["prompt"] == "Write the summary."
    argv = call["argv"]
    assert argv[argv.index("--model") + 1] == "claude-sonnet-5-5"
    assert argv[argv.index("--tools") + 1] == ""
    assert "--strict-mcp-config" in argv and "--no-session-persistence" in argv
    assert "--bare" not in argv
    assert argv[argv.index("--effort") + 1] == "high"
    assert result.response == "DRAFT:Write the summary."
    assert result.drafting_model_label == "Claude Sonnet 5.5"
    assert result.transport == "claude_cli"
    assert result.session_id == "sess-1"


def test_claude_child_gets_no_token_or_secret_but_keeps_its_sign_in_and_ca_settings(
    fake_claude: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    secrets = ("GITHUB_TOKEN", "HF_TOKEN", "AWS_SECRET_ACCESS_KEY", "APPS_RG_ROUTE_HMAC_KEY", "DB_PASSWORD", "ANTHROPIC_AUTH_TOKEN")
    for name in secrets:
        monkeypatch.setenv(name, "not-real")
    monkeypatch.setenv("CLAUDE_CODE_OAUTH_TOKEN", "not-real")
    monkeypatch.setenv("SSL_CERT_FILE", "/tmp/bundle.pem")
    monkeypatch.setenv("CURL_CA_BUNDLE", "/tmp/bundle.pem")

    cct.run_claude("x", model="claude-sonnet-5-5", timeout_s=30)

    keys = set(json.loads(fake_claude.read_text(encoding="utf-8"))["env_keys"])
    assert keys.isdisjoint(secrets)
    assert keys.isdisjoint(COMMERCIAL_LLM_KEY_NAMES)
    # Its own sign-in variable and the CA settings stay: Claude drafting works with them today.
    assert {"CLAUDE_CODE_OAUTH_TOKEN", "SSL_CERT_FILE", "CURL_CA_BUNDLE", "FAKE_CLAUDE_LOG"} <= keys


@pytest.mark.parametrize("model", ["claude-opus-5-5", "claude-opus-5-6", "claude-sonnet-5-6", "claude-haiku-5-5"])
def test_run_claude_returns_structured_output(fake_claude: Path, model: str) -> None:
    result = cct.run_claude("x", model=model, json_schema={"type": "object"}, timeout_s=30)
    assert result.structured_output == {"ok": True}


@pytest.mark.parametrize("model", ["claude-fable-5-2", "gemini-4-carbon-high", "claude-opus-4-7", "gpt-5.6-luna", ""])
def test_unapproved_model_fails_before_launch(fake_claude: Path, model: str) -> None:
    with pytest.raises(UnapprovedDraftingModelError):
        cct.run_claude("x", model=model, timeout_s=30)
    assert not fake_claude.exists()


def test_reported_model_mismatch_fails_closed(fake_claude: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("FAKE_CLAUDE_REPORTED", "claude-haiku-4-5-20251001")
    with pytest.raises(cct.ClaudeCliError, match="model mismatch"):
        cct.run_claude("x", model="claude-sonnet-5-5", timeout_s=30)


def test_reported_dated_model_id_is_accepted(fake_claude: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("FAKE_CLAUDE_REPORTED", "claude-haiku-4-5-20251001")
    result = cct.run_claude("x", model="claude-haiku-4-5", timeout_s=30)
    assert result.model_reported == "claude-haiku-4-5-20251001"


@pytest.mark.parametrize(
    ("mode", "match"),
    [("fail", "exit=3"), ("is_error", "error result"), ("no_usage", "missing receipt"), ("stray", "isolated cwd")],
)
def test_bad_cli_results_fail_closed(fake_claude: Path, monkeypatch: pytest.MonkeyPatch, mode: str, match: str) -> None:
    monkeypatch.setenv("FAKE_CLAUDE_MODE", mode)
    with pytest.raises(cct.ClaudeCliError, match=match):
        cct.run_claude("x", model="claude-sonnet-5-5", timeout_s=30)


def test_missing_binary_is_unavailable(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(cct.CLAUDE_CLI_ENV_VAR, raising=False)
    monkeypatch.setenv("PATH", "/nonexistent")
    ready, reason = cct.claude_cli_ready()
    assert not ready and cct.CLAUDE_CLI_ENV_VAR in reason
    with pytest.raises(cct.ClaudeCliUnavailable):
        cct.run_claude("x", model="claude-sonnet-5-5", timeout_s=30)


def test_non_claude_binary_is_rejected(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    impostor = tmp_path / "claude"
    impostor.write_text(f"#!{sys.executable}\nprint('agy 1.0')\n", encoding="utf-8")
    impostor.chmod(impostor.stat().st_mode | stat.S_IXUSR)
    cct._version_banner.cache_clear()
    monkeypatch.setenv(cct.CLAUDE_CLI_ENV_VAR, str(impostor))
    with pytest.raises(cct.ClaudeCliUnavailable, match="not the Claude Code CLI"):
        cct.resolve_claude_bin()


def test_transport_module_reads_no_provider_key() -> None:
    source = Path(cct.__file__).read_text(encoding="utf-8")
    assert not any(name in source for name in COMMERCIAL_LLM_KEY_NAMES)
    assert "--bare" not in source.replace('"--bare" is never used', "").replace("``--bare`` is never used", "")
    assert os.path.basename(cct.__file__) == "host_cli_drafting_transport.py"


@pytest.mark.parametrize("mode", ["ok", "model_usage_thinking"])
def test_run_claude_surfaces_bundled_thinking_tokens(
    fake_claude: Path, monkeypatch: pytest.MonkeyPatch, mode: str
) -> None:
    """The CLI counts hidden thinking inside output_tokens; the receipt must name it so output budgets
    count only visible draft text (the 12/14/2026 ibm_narrative block counted 4,368 tokens, mostly thinking)."""
    monkeypatch.setenv("FAKE_CLAUDE_MODE", mode)
    monkeypatch.setenv("FAKE_CLAUDE_THINKING", "3700")
    result = cct.run_claude("Write the narrative.", model="claude-sonnet-5-5", effort="high", timeout_s=30)
    assert result.usage["output_tokens"] == 3705
    assert result.usage["thinking_tokens"] == 3700


def test_run_claude_leaves_thinking_unset_when_the_cli_reports_none(fake_claude: Path) -> None:
    result = cct.run_claude("Write the summary.", model="claude-sonnet-5-5", timeout_s=30)
    assert "thinking_tokens" not in result.usage
