"""Keyless OpenAI CLI judge transport: approved models only, keyless child env, no tools, checked receipts.

The ``codex`` binary is faked with a small Python script (no network, no sign-in, no model call). The fake
logs what it received (argv, stdin prompt, leaked key names, cwd) and plays back event streams shaped like
the ones codex-cli 0.154.0 printed in the 12/18/2026 live probes (0.177.3 prints the same shapes, 12/20).
"""

from __future__ import annotations

import json
import stat
import sys
import textwrap
import threading
import time
from pathlib import Path

import pytest

from infrastructure.runtime.call_deadline import call_deadline
from infrastructure.sdks_mcps import openai_cli_transport as cx
from infrastructure.sdks_mcps.drafting_model_ssot import (
    APPROVED_OPENAI_CLI_JUDGE_MODELS,
    COMMERCIAL_LLM_KEY_NAMES,
    UnapprovedJudgeModelError,
)

SCHEMA = {
    "type": "object",
    "properties": {"verdict": {"type": "string", "enum": ["pass", "fail"]}, "reason": {"type": "string"}},
    "required": ["verdict", "reason"],
    "additionalProperties": False,
}

_FAKE = textwrap.dedent(
    """\
    #!{python}
    import json, os, sys, time
    args = sys.argv[1:]
    # The transport gives the CLI only allowlisted variables, so the fake reads its controls from a file
    # beside itself (written by the test), never from the environment.
    here = os.path.dirname(os.path.abspath(sys.argv[0]))
    ctl_path = os.path.join(here, "fake_control.json")
    ctl = json.load(open(ctl_path, encoding="utf-8")) if os.path.exists(ctl_path) else {{}}
    if args == ["--version"]:
        with open(os.path.join(here, "version_env_keys.json"), "w", encoding="utf-8") as fh:
            json.dump(sorted(os.environ), fh)
        print("codex-cli 0.177.3")
        sys.exit(0)
    mode = ctl.get("FAKE_OPENAI_CLI_MODE", "ok")
    if mode == "slow_to_read":
        time.sleep(float(ctl["FAKE_OPENAI_CLI_SLEEP"]))
    prompt = sys.stdin.read()
    log = ctl["FAKE_OPENAI_CLI_LOG"]
    leaked = sorted(k for k in os.environ if k in {keys!r})
    with open(log, "a", encoding="utf-8") as fh:
        fh.write(json.dumps({{"event": "start", "t": time.time(), "argv": args, "prompt_len": len(prompt),
                             "prompt_head": prompt[:200], "leaked": leaked, "cwd": os.getcwd(),
                             "env_keys": sorted(os.environ)}}) + "\\n")
    def emit(obj):
        print(json.dumps(obj), flush=True)
    def fail(message, code=1):
        emit({{"type": "error", "message": message}})
        emit({{"type": "turn.failed", "error": {{"message": message}}}})
        sys.exit(code)
    if mode == "sleep":
        time.sleep(float(ctl.get("FAKE_OPENAI_CLI_SLEEP", "5")))
    if mode == "hang_first" and sum('"start"' in line for line in open(log, encoding="utf-8")) == 1:
        time.sleep(30)
    if mode == "crash":
        print("fatal: something broke", file=sys.stderr)
        sys.exit(2)
    if mode == "garbage":
        print("this is not json")
        sys.exit(0)
    if mode != "no_thread":
        emit({{"type": "thread.started", "thread_id": "thread-123"}})
    emit({{"type": "item.completed", "item": {{"id": "item_0", "type": "error",
          "message": "Configured value for `approval_policy` is disallowed by requirements"}}}})
    if mode == "unknown_model_warning":
        emit({{"type": "item.completed", "item": {{"id": "item_1", "type": "error",
              "message": "Model metadata for `x` not found. Defaulting to fallback metadata"}}}})
    emit({{"type": "turn.started"}})
    if mode == "model_unavailable":
        fail(json.dumps({{"type": "error", "status": 400, "error": {{"type": "invalid_request_error",
             "message": "The 'm' model is not supported when using Codex with a ChatGPT account.",
             "code": "model_not_found", "subreason": "model_not_in_accessible_catalog"}}}}))
    if mode == "usage_limit":
        fail("You've hit your usage limit. To get more access now, send a request to your admin")
    if mode == "rate_limit":
        fail("exceeded retry limit, last status: 429 Too Many Requests")
    if mode == "schema_rejected":
        fail(json.dumps({{"type": "error", "error": {{"message": "Invalid schema for response_format "
             "'openai_cli_output_schema'", "code": "invalid_json_schema"}}, "status": 400}}))
    if mode == "other_error":
        fail("stream disconnected before completion")
    if mode == "routing_fail":
        for i in range(1, 6):
            print(f"Reconnecting... {{i}}/5 (workspace routing discovery failed)", file=sys.stderr)
        fail("workspace routing discovery failed")
    if mode == "tool":
        emit({{"type": "item.started", "item": {{"id": "item_5", "type": "command_execution", "command": "ls"}}}})
        emit({{"type": "item.completed", "item": {{"id": "item_5", "type": "command_execution", "command": "ls"}}}})
    if mode == "file_change":
        emit({{"type": "item.completed", "item": {{"id": "item_6", "type": "file_change", "changes": []}}}})
    if mode == "reasoning":
        emit({{"type": "item.completed", "item": {{"id": "item_7", "type": "reasoning", "text": "thinking"}}}})
    if mode == "stray":
        open(".hidden_note", "w").close()
    answer = {{"bad_json": "not json",
              "schema_mismatch": '{{"verdict":"maybe","reason":"x"}}', "empty": "",
              "answer_env": ctl.get("FAKE_OPENAI_CLI_ANSWER", "")}}.get(mode)
    if answer is None:
        answer = '{{"verdict":"pass","reason":"states a size"}}' if "--output-schema" in args else "plain text"
    emit({{"type": "item.completed", "item": {{"id": "item_9", "type": "agent_message", "text": answer}}}})
    out = args[args.index("-o") + 1]
    if mode != "no_out_file":
        with open(out, "w", encoding="utf-8") as fh:
            fh.write(answer)
    usage = {{"input_tokens": 1659, "cached_input_tokens": 0, "cache_write_input_tokens": 0,
             "output_tokens": 0 if mode == "zero_output" else 32, "reasoning_output_tokens": 5}}
    emit({{"type": "turn.completed", "usage": usage}})
    with open(log, "a", encoding="utf-8") as fh:
        fh.write(json.dumps({{"event": "end", "t": time.time()}}) + "\\n")
    """
)


@pytest.fixture()
def fake_openai_cli(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    binary = tmp_path / "bin" / "codex"
    binary.parent.mkdir()
    binary.write_text(_FAKE.format(python=sys.executable, keys=sorted(COMMERCIAL_LLM_KEY_NAMES)), encoding="utf-8")
    binary.chmod(binary.stat().st_mode | stat.S_IXUSR)
    log = tmp_path / "calls.jsonl"
    monkeypatch.setenv(cx.OPENAI_CLI_ENV_VAR, str(binary))
    (binary.parent / "fake_control.json").write_text(json.dumps({"FAKE_OPENAI_CLI_LOG": str(log)}), encoding="utf-8")
    monkeypatch.delenv(cx.OPENAI_CLI_MAX_CONCURRENCY_ENV_VAR, raising=False)
    for key in COMMERCIAL_LLM_KEY_NAMES:
        monkeypatch.setenv(key, "sk-test-not-real")
    cx._version_banner.cache_clear()
    return log


def _fake_set(name: str, value: str) -> None:
    """Set one control of the fake CLI (it reads a file beside itself; the child gets no test variables)."""
    import os

    control = Path(os.environ[cx.OPENAI_CLI_ENV_VAR]).parent / "fake_control.json"
    data = json.loads(control.read_text(encoding="utf-8"))
    data[name] = value
    control.write_text(json.dumps(data), encoding="utf-8")


def _calls(log: Path) -> list[dict]:
    if not log.exists():
        return []
    return [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines() if line.strip()]


def _starts(log: Path) -> list[dict]:
    return [c for c in _calls(log) if c["event"] == "start"]


# --- happy path, argv shape, key stripping, stdin ------------------------------------------------------


def test_run_openai_cli_returns_a_checked_receipt(fake_openai_cli: Path) -> None:
    result = cx.run_openai_cli("Judge this claim.", "gpt-6.2-sol", json_schema=SCHEMA, effort="medium", timeout_s=30)
    assert isinstance(result, cx.OpenAICliResult)
    assert result.structured_output == {"verdict": "pass", "reason": "states a size"}
    assert result.status == "SUCCESS"
    assert result.model_requested == "gpt-6.2-sol"
    assert result.judge_model_label == "GPT-6.2 Sol"
    assert result.model_reported is None  # the OpenAI CLI does not report the served model
    assert result.effort == "medium"
    assert result.thread_id == "thread-123"
    assert result.transport == cx.TRANSPORT_ID == "openai_cli"
    assert result.usage["output_tokens"] == 32
    assert result.usage["total_tokens"] == 1659 + 32
    assert result.usage["thinking_tokens"] == 5
    assert any("approval_policy" in w for w in result.warnings)
    assert result.duration_seconds > 0


def test_argv_is_read_only_ephemeral_stdin_and_every_tool_is_off(fake_openai_cli: Path) -> None:
    cx.run_openai_cli("Judge this claim.", "gpt-6.2-sol", json_schema=SCHEMA, timeout_s=30)
    (call,) = _starts(fake_openai_cli)
    argv = call["argv"]
    assert argv[:3] == ["exec", "-m", "gpt-6.2-sol"]
    assert argv[-1] == "-", "the prompt must be read from stdin, not argv"
    assert f"model_reasoning_effort={cx.DEFAULT_OPENAI_CLI_EFFORT}" in argv
    assert argv[argv.index("-s") + 1] == "read-only"
    for flag in ("--skip-git-repo-check", "--ephemeral", "--json", "--ignore-user-config", "--ignore-rules"):
        assert flag in argv
    for feature in cx.DISABLED_FEATURES:
        assert any(argv[i] == "--disable" and argv[i + 1] == feature for i in range(len(argv) - 1))
    for kv in cx.CONFIG_OVERRIDES:
        assert any(argv[i] == "-c" and argv[i + 1] == kv for i in range(len(argv) - 1))
    assert "--output-schema" in argv and "-o" in argv
    workdir = argv[argv.index("-C") + 1]
    assert Path(call["cwd"]).resolve() == Path(workdir).resolve()
    assert not Path(workdir).exists(), "the temporary working directory is removed after the call"
    instructions = next(a for a in argv if a.startswith("model_instructions_file="))
    assert instructions.endswith('instructions.md"')
    assert call["prompt_head"] == "Judge this claim."
    assert "--dangerously-bypass-approvals-and-sandbox" not in argv


def test_build_openai_cli_argv_without_schema_omits_output_schema() -> None:
    argv = cx.build_openai_cli_argv(
        "/bin/codex", model="gpt-6.2-sol", effort="low", workdir="/w", output_file="/o", instructions_file="/i"
    )
    assert "--output-schema" not in argv
    assert argv[0] == "/bin/codex" and argv[-3:] == ["-C", "/w", "-"]
    start = argv.index(cx.HARDENING_ARGS[0])
    assert tuple(argv[start : start + len(cx.HARDENING_ARGS)]) == cx.HARDENING_ARGS


def test_every_commercial_key_is_stripped_from_the_child(fake_openai_cli: Path) -> None:
    cx.run_openai_cli("x", "gpt-6.2-sol", json_schema=SCHEMA, timeout_s=30)
    (call,) = _starts(fake_openai_cli)
    assert call["leaked"] == []


def test_long_prompt_travels_on_stdin_uncapped(fake_openai_cli: Path) -> None:
    prompt = "evidence " * 250_000  # ~2.25 MB, beyond macOS ARG_MAX
    cx.run_openai_cli(prompt, "gpt-6.2-sol", json_schema=SCHEMA, timeout_s=60)
    (call,) = _starts(fake_openai_cli)
    assert call["prompt_len"] == len(prompt)


def test_without_a_schema_the_raw_text_is_returned(fake_openai_cli: Path) -> None:
    result = cx.run_openai_cli("Say something.", "gpt-6.2-sol", timeout_s=30)
    assert result.response == "plain text"
    assert result.structured_output is None
    assert "--output-schema" not in _starts(fake_openai_cli)[0]["argv"]


def test_reasoning_items_are_not_tool_use(fake_openai_cli: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _fake_set("FAKE_OPENAI_CLI_MODE", "reasoning")
    result = cx.run_openai_cli("x", "gpt-6.2-sol", json_schema=SCHEMA, timeout_s=30)
    assert result.structured_output["verdict"] == "pass"
    assert "reasoning" in cx.ALLOWED_ITEM_TYPES


def test_last_agent_message_is_used_when_the_output_file_is_missing(
    fake_openai_cli: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _fake_set("FAKE_OPENAI_CLI_MODE", "no_out_file")
    result = cx.run_openai_cli("x", "gpt-6.2-sol", json_schema=SCHEMA, timeout_s=30)
    assert result.structured_output["verdict"] == "pass"


# --- refusals before launch ----------------------------------------------------------------------------


@pytest.mark.parametrize(
    "model", ["gpt-6.2-sol-high", "gpt-4o", "claude-sonnet-5-5", "gemini-4-carbon-medium", "", "  "]
)
def test_unapproved_model_is_refused_before_launch(fake_openai_cli: Path, model: str) -> None:
    with pytest.raises(UnapprovedJudgeModelError):
        cx.run_openai_cli("x", model, json_schema=SCHEMA, timeout_s=30)
    assert _starts(fake_openai_cli) == []


def test_every_approved_model_is_accepted_case_insensitively(fake_openai_cli: Path) -> None:
    for model in sorted(APPROVED_OPENAI_CLI_JUDGE_MODELS):
        assert cx.run_openai_cli("x", f" {model.upper()} ", json_schema=SCHEMA, timeout_s=30).model_requested == model
    assert [c["argv"][2] for c in _starts(fake_openai_cli)] == sorted(APPROVED_OPENAI_CLI_JUDGE_MODELS)


@pytest.mark.parametrize("effort", ["ultra", "minimal", "extreme"])
def test_unsupported_effort_is_refused_before_launch(fake_openai_cli: Path, effort: str) -> None:
    with pytest.raises(cx.OpenAICliTransportError, match="unsupported reasoning effort"):
        cx.run_openai_cli("x", "gpt-6.2-sol", json_schema=SCHEMA, effort=effort, timeout_s=30)
    assert _starts(fake_openai_cli) == []


def test_empty_prompt_is_refused(fake_openai_cli: Path) -> None:
    with pytest.raises(cx.OpenAICliTransportError, match="empty prompt"):
        cx.run_openai_cli("   ", "gpt-6.2-sol", timeout_s=30)
    assert _starts(fake_openai_cli) == []


def test_non_strict_schema_is_refused_before_launch(fake_openai_cli: Path) -> None:
    loose = {"type": "object", "properties": {"verdict": {"type": "string"}}, "required": []}
    with pytest.raises(cx.OpenAICliSchemaError, match="strict-mode"):
        cx.run_openai_cli("x", "gpt-6.2-sol", json_schema=loose, timeout_s=30)
    assert _starts(fake_openai_cli) == []


def test_strict_schema_problems_walks_nested_objects() -> None:
    assert cx.strict_schema_problems(SCHEMA) == []
    nested = {
        "type": "object",
        "properties": {
            "checks": {"type": "array", "items": {"type": "object", "properties": {"id": {"type": "string"}}}},
            "meta": {"anyOf": [{"type": "object", "properties": {}, "additionalProperties": False}, {"type": "null"}]},
        },
        "required": ["checks", "meta"],
        "additionalProperties": False,
    }
    problems = cx.strict_schema_problems(nested)
    assert any("$.properties.checks.items: additionalProperties" in p for p in problems)
    assert any("$.properties.checks.items: every property must be required" in p for p in problems)
    assert not any("meta" in p for p in problems)
    assert cx.strict_schema_problems({"type": "array"}) == ["$: the root schema must have type 'object'"]
    assert cx.strict_schema_problems([]) == ["$: schema node is not an object"]


def test_exhausted_call_budget_fails_before_launch(fake_openai_cli: Path) -> None:
    with call_deadline(0.0):
        with pytest.raises(cx.OpenAICliTimeoutError, match="no time left"):
            cx.run_openai_cli("x", "gpt-6.2-sol", json_schema=SCHEMA, timeout_s=30)
    assert _starts(fake_openai_cli) == []


# --- post-call checks ----------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("mode", "error", "match"),
    [
        ("tool", cx.OpenAICliToolUseError, "command_execution"),
        ("file_change", cx.OpenAICliToolUseError, "file_change"),
        ("stray", cx.OpenAICliStrayFileError, ".hidden_note"),
        ("bad_json", cx.OpenAICliOutputInvalidError, "not JSON"),
        ("schema_mismatch", cx.OpenAICliOutputInvalidError, "does not match the output schema"),
        ("empty", cx.OpenAICliOutputInvalidError, "no final message"),
        ("zero_output", cx.OpenAICliTransportError, "output token"),
        ("no_thread", cx.OpenAICliTransportError, "thread id"),
        ("unknown_model_warning", cx.OpenAICliModelUnavailableError, "does not know model"),
        ("garbage", cx.OpenAICliTransportError, "non-JSON line"),
    ],
)
def test_post_call_checks_fail_closed(
    fake_openai_cli: Path, monkeypatch: pytest.MonkeyPatch, mode: str, error: type, match: str
) -> None:
    _fake_set("FAKE_OPENAI_CLI_MODE", mode)
    with pytest.raises(error, match=match):
        cx.run_openai_cli("x", "gpt-6.2-sol", json_schema=SCHEMA, timeout_s=30)


# --- error mapping -------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("mode", "error"),
    [
        ("model_unavailable", cx.OpenAICliModelUnavailableError),
        ("usage_limit", cx.OpenAICliQuotaExhaustedError),
        ("rate_limit", cx.OpenAICliQuotaExhaustedError),
        ("schema_rejected", cx.OpenAICliSchemaError),
        ("other_error", cx.OpenAICliTransportError),
        ("crash", cx.OpenAICliTransportError),
    ],
)
def test_failed_calls_map_to_typed_errors(
    fake_openai_cli: Path, monkeypatch: pytest.MonkeyPatch, mode: str, error: type
) -> None:
    _fake_set("FAKE_OPENAI_CLI_MODE", mode)
    with pytest.raises(error) as excinfo:
        cx.run_openai_cli("x", "gpt-6.2-sol", json_schema=SCHEMA, timeout_s=30)
    if error is cx.OpenAICliTransportError:
        assert type(excinfo.value) is cx.OpenAICliTransportError
    assert "exit=" in str(excinfo.value)


def test_classify_and_quota_helpers() -> None:
    assert cx.classify_openai_cli_failure("subreason model_not_in_accessible_catalog") is cx.OpenAICliModelUnavailableError
    assert cx.classify_openai_cli_failure("Usage limit reached. You've reached your usage limit.") is cx.OpenAICliQuotaExhaustedError
    assert cx.classify_openai_cli_failure("Your workspace is out of credits.") is cx.OpenAICliQuotaExhaustedError
    assert cx.classify_openai_cli_failure("code: invalid_json_schema") is cx.OpenAICliSchemaError
    assert cx.classify_openai_cli_failure("stream disconnected") is cx.OpenAICliTransportError
    assert cx.is_openai_cli_quota_error(cx.OpenAICliQuotaExhaustedError("x"))
    assert cx.is_openai_cli_quota_error("status 429")
    assert not cx.is_openai_cli_quota_error("model_not_found")


def test_parse_openai_cli_events_separates_messages_warnings_tools_and_errors() -> None:
    stream = "\n".join(
        json.dumps(e)
        for e in [
            {"type": "thread.started", "thread_id": "t1"},
            {"type": "item.completed", "item": {"id": "a", "type": "error", "message": "warn"}},
            {"type": "item.started", "item": {"id": "b", "type": "mcp_tool_call"}},
            {"type": "item.completed", "item": {"id": "b", "type": "mcp_tool_call"}},
            {"type": "item.completed", "item": {"id": "c", "type": "agent_message", "text": "hi"}},
            {"type": "turn.completed", "usage": {"output_tokens": 3}},
        ]
    )
    parsed = cx.parse_openai_cli_events(stream)
    assert parsed["thread_id"] == "t1"
    assert parsed["warnings"] == ["warn"]
    assert parsed["tool_items"] == ["mcp_tool_call:b"]
    assert parsed["messages"] == ["hi"]
    assert parsed["usage"] == {"output_tokens": 3}
    assert parsed["errors"] == [] and parsed["turn_failed"] is False


# --- timeout, cancel, concurrency ----------------------------------------------------------------------


def test_timeout_kills_the_call(fake_openai_cli: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _fake_set("FAKE_OPENAI_CLI_MODE", "sleep")
    _fake_set("FAKE_OPENAI_CLI_SLEEP", "10")
    started = time.monotonic()
    with pytest.raises(cx.OpenAICliTimeoutError, match="timed out"):
        cx.run_openai_cli("x", "gpt-6.2-sol", json_schema=SCHEMA, timeout_s=1)
    assert time.monotonic() - started < 6
    assert not any(c["event"] == "end" for c in _calls(fake_openai_cli))


def test_a_long_prompt_reaches_a_cli_that_is_slow_to_read_it(fake_openai_cli: Path) -> None:
    """A prompt past the pipe buffer used to stay half sent, and the call hung until its budget ran out."""
    prompt = "Judge this draft. " * 12_000
    _fake_set("FAKE_OPENAI_CLI_MODE", "slow_to_read")
    _fake_set("FAKE_OPENAI_CLI_SLEEP", str(cx.CANCEL_POLL_INTERVAL_S * 3))
    result = cx.run_openai_cli(prompt, "gpt-6.2-sol", json_schema=SCHEMA, timeout_s=15)
    assert result.attempts == 1 and result.structured_output["verdict"] == "pass"
    assert [c["prompt_len"] for c in _starts(fake_openai_cli)] == [len(prompt)]


def test_a_hung_first_try_is_killed_and_the_call_is_made_once_more(
    fake_openai_cli: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setattr(cx, "OPENAI_CLI_STALL_LIMIT_S", 1.0)
    _fake_set("FAKE_OPENAI_CLI_MODE", "hang_first")
    started = time.monotonic()
    result = cx.run_openai_cli("x", "gpt-6.2-sol", json_schema=SCHEMA, timeout_s=20)
    assert time.monotonic() - started < 10
    assert result.attempts == 2 and result.structured_output["verdict"] == "pass"
    starts = _starts(fake_openai_cli)
    assert len(starts) == 2 and starts[0]["cwd"] != starts[1]["cwd"]  # the second try starts from a clean directory
    assert "no answer from the OpenAI CLI within 1s" in caplog.text


def test_a_call_that_hangs_twice_fails_within_its_budget(
    fake_openai_cli: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(cx, "OPENAI_CLI_STALL_LIMIT_S", 1.0)
    _fake_set("FAKE_OPENAI_CLI_MODE", "sleep")
    _fake_set("FAKE_OPENAI_CLI_SLEEP", "30")
    started = time.monotonic()
    with pytest.raises(cx.OpenAICliTimeoutError, match="timed out"):
        cx.run_openai_cli("x", "gpt-6.2-sol", json_schema=SCHEMA, timeout_s=3)
    assert time.monotonic() - started < 8
    assert len(_starts(fake_openai_cli)) == 2


@pytest.mark.parametrize(
    "mode",
    ["other_error", "usage_limit", "rate_limit", "routing_fail", "bad_json", "schema_mismatch", "empty", "tool", "crash"],
)
def test_a_try_that_returned_anything_is_never_repeated(
    fake_openai_cli: Path, monkeypatch: pytest.MonkeyPatch, mode: str
) -> None:
    """Only silence is retried. Repeating an answer the checks refused would be asking until one passes."""
    monkeypatch.setattr(cx, "OPENAI_CLI_STALL_LIMIT_S", 5.0)
    _fake_set("FAKE_OPENAI_CLI_MODE", mode)
    with pytest.raises(cx.OpenAICliTransportError):
        cx.run_openai_cli("x", "gpt-6.2-sol", json_schema=SCHEMA, timeout_s=20)
    assert len(_starts(fake_openai_cli)) == 1


@pytest.mark.parametrize(("effort", "timeout_s"), [("medium", 3), ("max", 6)])
def test_short_budgets_and_the_longest_efforts_get_one_full_try(
    fake_openai_cli: Path, monkeypatch: pytest.MonkeyPatch, effort: str, timeout_s: int
) -> None:
    monkeypatch.setattr(cx, "OPENAI_CLI_STALL_LIMIT_S", 2.0)
    _fake_set("FAKE_OPENAI_CLI_MODE", "sleep")
    _fake_set("FAKE_OPENAI_CLI_SLEEP", "30")
    with pytest.raises(cx.OpenAICliTimeoutError, match="timed out"):
        cx.run_openai_cli("x", "gpt-6.2-sol", json_schema=SCHEMA, effort=effort, timeout_s=timeout_s)
    assert len(_starts(fake_openai_cli)) == 1


def test_cancel_kills_an_in_flight_call(fake_openai_cli: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _fake_set("FAKE_OPENAI_CLI_MODE", "sleep")
    _fake_set("FAKE_OPENAI_CLI_SLEEP", "10")
    started = time.monotonic()
    with pytest.raises(cx.OpenAICliCancelledError, match="cancelled by caller"):
        cx.run_openai_cli(
            "x", "gpt-6.2-sol", json_schema=SCHEMA, timeout_s=30, should_cancel=lambda: time.monotonic() - started > 0.5
        )
    assert time.monotonic() - started < 6
    assert cx.CANCEL_POLL_INTERVAL_S <= 1.0


def test_cancel_before_dispatch_never_launches(fake_openai_cli: Path) -> None:
    with pytest.raises(cx.OpenAICliCancelledError, match="before dispatch"):
        cx.run_openai_cli("x", "gpt-6.2-sol", json_schema=SCHEMA, timeout_s=30, should_cancel=lambda: True)
    assert _starts(fake_openai_cli) == []


def test_concurrency_cap_limits_parallel_cli_processes(fake_openai_cli: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _fake_set("FAKE_OPENAI_CLI_MODE", "sleep")
    _fake_set("FAKE_OPENAI_CLI_SLEEP", "0.6")
    monkeypatch.setenv(cx.OPENAI_CLI_MAX_CONCURRENCY_ENV_VAR, "2")
    errors: list[BaseException] = []

    def _one() -> None:
        try:
            cx.run_openai_cli("x", "gpt-6.2-sol", json_schema=SCHEMA, timeout_s=60)
        except cx.OpenAICliTransportError as exc:  # recorded, asserted below
            errors.append(exc)

    threads = [threading.Thread(target=_one) for _ in range(5)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=60)
    assert errors == []
    events = sorted((c["t"], 1 if c["event"] == "start" else -1) for c in _calls(fake_openai_cli))
    running = peak = 0
    for _, delta in events:
        running += delta
        peak = max(peak, running)
    assert peak == 2
    assert len(_starts(fake_openai_cli)) == 5


def test_resolve_openai_cli_max_concurrency(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(cx.OPENAI_CLI_MAX_CONCURRENCY_ENV_VAR, raising=False)
    assert cx.resolve_openai_cli_max_concurrency() == cx.DEFAULT_OPENAI_CLI_MAX_CONCURRENCY == 4
    monkeypatch.setenv(cx.OPENAI_CLI_MAX_CONCURRENCY_ENV_VAR, "7")
    assert cx.resolve_openai_cli_max_concurrency() == 7
    monkeypatch.setenv(cx.OPENAI_CLI_MAX_CONCURRENCY_ENV_VAR, "not-a-number")
    assert cx.resolve_openai_cli_max_concurrency() == 4
    assert cx.resolve_openai_cli_max_concurrency(0) == 1


# --- binary resolution ---------------------------------------------------------------------------------


def test_missing_binary_is_unavailable(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(cx.OPENAI_CLI_ENV_VAR, raising=False)
    monkeypatch.setenv("PATH", "/nonexistent")
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setattr(cx, "CHATGPT_APP_OPENAI_CLI_BIN", str(tmp_path / "ChatGPT.app" / "codex"))
    assert cx.default_openai_cli_bin_candidates() == (str(tmp_path / "ChatGPT.app" / "codex"),)
    ready, reason = cx.openai_cli_ready()
    assert not ready and cx.OPENAI_CLI_ENV_VAR in reason
    with pytest.raises(cx.OpenAICliUnavailable):
        cx.run_openai_cli("x", "gpt-6.2-sol", timeout_s=30)


def test_chatgpt_app_bundled_cli_is_the_default(
    fake_openai_cli: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    app_bin = tmp_path / "ChatGPT.app" / "Contents" / "Resources" / "codex-cli" / "bin"
    app_bin.mkdir(parents=True)
    (app_bin / "codex").symlink_to(Path(str(fake_openai_cli.parent / "bin" / "codex")))
    monkeypatch.delenv(cx.OPENAI_CLI_ENV_VAR, raising=False)
    monkeypatch.setattr(cx, "CHATGPT_APP_OPENAI_CLI_BIN", str(app_bin / "codex"))
    monkeypatch.setenv("PATH", "/nonexistent")
    assert cx.default_openai_cli_bin_candidates() == (str(app_bin / "codex"),)
    # The symlink is followed: the version check and every call use the real file behind it.
    real = str((fake_openai_cli.parent / "bin" / "codex").resolve())
    assert cx.resolve_openai_cli_bin() == real
    assert cx.openai_cli_ready() == (True, "")


# The ChatGPT app's bin/codex, byte for byte as shipped (12/11/2026 build): a wrapper that execs the real CLI.
_CHATGPT_WRAPPER = (
    '#!/bin/sh\nset -eu\nentry="$0"\nwhile [ -L "$entry" ]; do\n'
    '  parent=$(CDPATH= cd -P -- "$(dirname -- "$entry")" && pwd)\n  entry=$(readlink "$entry")\n'
    '  case "$entry" in /*) ;; *) entry="$parent/$entry" ;; esac\ndone\n'
    'bin_dir=$(CDPATH= cd -P -- "$(dirname -- "$entry")" && pwd)\n'
    'exec "$bin_dir/../CodexCLI.app/Contents/MacOS/codex" "$@"\n'
)


def _chatgpt_app(tmp_path: Path, *, banner: str = "codex-cli 0.177.3", with_target: bool = True) -> tuple[Path, Path]:
    root = tmp_path / "ChatGPT.app" / "Contents" / "Resources" / "codex-cli"
    wrapper = root / "bin" / "codex"
    target = root / "CodexCLI.app" / "Contents" / "MacOS" / "codex"
    wrapper.parent.mkdir(parents=True)
    wrapper.write_text(_CHATGPT_WRAPPER, encoding="utf-8")
    wrapper.chmod(wrapper.stat().st_mode | stat.S_IXUSR)
    if with_target:
        target.parent.mkdir(parents=True)
        target.write_text(f"#!{sys.executable}\nprint({banner!r})\n", encoding="utf-8")
        target.chmod(target.stat().st_mode | stat.S_IXUSR)
    return wrapper, target


def test_the_chatgpt_wrapper_resolves_to_the_real_cli_and_its_identity_is_the_real_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import hashlib

    wrapper, target = _chatgpt_app(tmp_path)
    assert len(_CHATGPT_WRAPPER.encode("utf-8")) == 328, "same size as the shipped wrapper"
    monkeypatch.delenv(cx.OPENAI_CLI_ENV_VAR, raising=False)
    monkeypatch.setattr(cx, "CHATGPT_APP_OPENAI_CLI_BIN", str(wrapper))
    cx._version_banner.cache_clear()
    assert cx.resolve_openai_cli_executable(wrapper) == str(target.resolve())
    assert cx.resolve_openai_cli_bin() == str(target.resolve())
    ident = cx.openai_cli_identity()
    assert ident["entry_path"] == str(wrapper)
    assert ident["executable_path"] == str(target.resolve())
    assert ident["executable_sha256"] == hashlib.sha256(target.read_bytes()).hexdigest()
    assert ident["executable_sha256"] != hashlib.sha256(wrapper.read_bytes()).hexdigest()
    assert ident["version"] == "0.177.3"
    cx._version_banner.cache_clear()


def test_a_wrapper_whose_real_cli_is_old_or_missing_is_refused(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    wrapper, _ = _chatgpt_app(tmp_path / "old", banner="codex-cli 0.154.0")
    monkeypatch.setenv(cx.OPENAI_CLI_ENV_VAR, str(wrapper))
    cx._version_banner.cache_clear()
    with pytest.raises(cx.OpenAICliUnavailable, match="older than 0.177.3"):
        cx.resolve_openai_cli_bin()
    broken, _ = _chatgpt_app(tmp_path / "broken", with_target=False)
    monkeypatch.setenv(cx.OPENAI_CLI_ENV_VAR, str(broken))
    with pytest.raises(cx.OpenAICliUnavailable, match="not an executable file"):
        cx.resolve_openai_cli_bin()
    cx._version_banner.cache_clear()


def test_path_is_never_searched_for_the_cli(fake_openai_cli: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """PATH still resolves `codex` to the old 0.154.0 install, so neither the default nor a bare name uses it."""
    path_dir = tmp_path / "pathbin"
    path_dir.mkdir()
    (path_dir / "codex").symlink_to(fake_openai_cli.parent / "bin" / "codex")
    monkeypatch.setenv("PATH", str(path_dir))
    monkeypatch.delenv(cx.OPENAI_CLI_ENV_VAR, raising=False)
    monkeypatch.setattr(cx, "CHATGPT_APP_OPENAI_CLI_BIN", str(tmp_path / "no-app" / "codex"))
    assert cx.default_openai_cli_bin_candidates() == (str(tmp_path / "no-app" / "codex"),)
    assert cx.openai_cli_ready()[0] is False
    monkeypatch.setenv(cx.OPENAI_CLI_ENV_VAR, "codex")
    with pytest.raises(cx.OpenAICliUnavailable, match="not absolute"):
        cx.resolve_openai_cli_bin()


@pytest.mark.parametrize("banner", ["codex-cli 0.154.0", "codex-cli 0.177.2", "codex-cli"])
def test_openai_cli_older_than_the_floor_is_refused(
    banner: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A CLI whose catalog lacks the approved judge model (the old ~/.local/bin/codex 0.154.0) never judges."""
    old = tmp_path / "codex"
    old.write_text(f"#!{sys.executable}\nprint({banner!r})\n", encoding="utf-8")
    old.chmod(old.stat().st_mode | stat.S_IXUSR)
    cx._version_banner.cache_clear()
    monkeypatch.setenv(cx.OPENAI_CLI_ENV_VAR, str(old))
    ready, reason = cx.openai_cli_ready()
    assert not ready and ("older than 0.177.3" in reason or "does not report an OpenAI CLI version" in reason)
    with pytest.raises(cx.OpenAICliUnavailable):
        cx.run_openai_cli("x", "gpt-6.2-sol", timeout_s=30)
    cx._version_banner.cache_clear()


@pytest.mark.parametrize(
    "banner, version",
    [("codex-cli 0.177.3", (0, 177, 3)), ("codex-cli 1.2.10\n", (1, 2, 10)), ("2.1.345 (Claude Code)", None)],
)
def test_parse_openai_cli_version(banner: str, version: tuple[int, int, int] | None) -> None:
    assert cx.parse_openai_cli_version(banner) == version


def test_non_openai_cli_binary_is_rejected(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    impostor = tmp_path / "codex"
    impostor.write_text(f"#!{sys.executable}\nprint('2.1.345 (Claude Code)')\n", encoding="utf-8")
    impostor.chmod(impostor.stat().st_mode | stat.S_IXUSR)
    cx._version_banner.cache_clear()
    monkeypatch.setenv(cx.OPENAI_CLI_ENV_VAR, str(impostor))
    with pytest.raises(cx.OpenAICliUnavailable, match="not the OpenAI CLI"):
        cx.resolve_openai_cli_bin()


# --- static guarantees ---------------------------------------------------------------------------------


def test_transport_source_names_no_key_and_no_credential_file() -> None:
    source = Path(cx.__file__).read_text(encoding="utf-8")
    assert not any(name in source for name in COMMERCIAL_LLM_KEY_NAMES)
    assert "auth.json" not in source
    assert "--dangerously-bypass" not in source
    assert "danger-full-access" not in source and "workspace-write" not in source


def test_judge_instructions_forbid_tools() -> None:
    assert "Do not run commands" in cx.JUDGE_BASE_INSTRUCTIONS
    assert cx.OPENAI_CLI_EFFORTS == frozenset({"low", "medium", "high", "xhigh", "max"})


# --- re-export wrappers --------------------------------------------------------------------------------


def test_ops_scripts_wrapper_delegates_to_the_canonical_transport(fake_openai_cli: Path) -> None:
    from ops_scripts import openai_cli_transport as ops_t

    assert ops_t.OpenAICliResult is cx.OpenAICliResult and ops_t.OpenAICliTransportError is cx.OpenAICliTransportError
    assert ops_t.resolve_openai_cli_bin is cx.resolve_openai_cli_bin
    assert ops_t.strict_schema_problems is cx.strict_schema_problems
    assert ops_t.openai_cli_ready is cx.openai_cli_ready and ops_t.is_openai_cli_quota_error is cx.is_openai_cli_quota_error
    assert ops_t.resolve_openai_cli_max_concurrency is cx.resolve_openai_cli_max_concurrency
    result = ops_t.run_openai_cli("x", "gpt-6.2-sol", json_schema=SCHEMA, timeout_s=30)
    assert result.structured_output["verdict"] == "pass"
    with pytest.raises(ops_t.OpenAICliCancelledError):
        ops_t.run_openai_cli("x", "gpt-6.2-sol", json_schema=SCHEMA, timeout_s=30, should_cancel=lambda: True)
    assert len(_starts(fake_openai_cli)) == 1


def test_apps_rg_wrapper_honours_the_lane_cancel_event(fake_openai_cli: Path) -> None:
    from apps_rg.runtime.providers import openai_cli_transport as rg_t
    from apps_rg.runtime.providers.wallclock_http_guard import lane_cancellation_scope

    assert rg_t.OpenAICliResult is cx.OpenAICliResult and rg_t.OpenAICliQuotaExhaustedError is cx.OpenAICliQuotaExhaustedError
    assert rg_t.resolve_openai_cli_bin is cx.resolve_openai_cli_bin
    result = rg_t.run_openai_cli("x", "gpt-6.2-sol", json_schema=SCHEMA, timeout_s=30)
    assert result.model_requested == "gpt-6.2-sol"
    cancelled = threading.Event()
    cancelled.set()
    with lane_cancellation_scope(cancelled):
        with pytest.raises(rg_t.OpenAICliCancelledError):
            rg_t.run_openai_cli("x", "gpt-6.2-sol", json_schema=SCHEMA, timeout_s=30)
    assert len(_starts(fake_openai_cli)) == 1


# --- lenient schemas (run_openai_cli_structured) and quota cooldown -----------------------------------------

LENIENT = {
    "type": "object",
    "properties": {
        "verdict": {"type": "string", "enum": ["pass", "fail"]},
        "reason": {"type": "string", "minLength": 3},
        "note": {"type": "string"},
        "checks": {
            "type": "array",
            "items": {"type": "object", "properties": {"id": {"type": "string"}, "span": {"type": "string"}}, "required": ["id"]},
        },
    },
    "required": ["verdict", "reason"],
}


def test_to_strict_schema_closes_objects_and_makes_optional_properties_nullable() -> None:
    strict = cx.to_strict_schema(LENIENT)
    assert cx.strict_schema_problems(strict) == []
    assert strict["required"] == ["verdict", "reason", "note", "checks"]
    assert strict["properties"]["note"]["type"] == ["string", "null"]
    assert strict["properties"]["verdict"] == {"type": "string", "enum": ["pass", "fail"]}  # required: unchanged
    assert "minLength" not in strict["properties"]["reason"]  # validation-only keyword, enforced after the call
    item = strict["properties"]["checks"]["type"] and strict["properties"]["checks"]
    assert item["type"] == ["array", "null"]
    assert item["items"]["additionalProperties"] is False
    assert item["items"]["properties"]["span"]["type"] == ["string", "null"]
    assert LENIENT["required"] == ["verdict", "reason"]  # the caller's schema is not mutated


@pytest.mark.parametrize(
    "schema",
    [
        {"type": "object", "additionalProperties": {"type": "string"}},
        {"type": "object"},
        {"type": "array", "items": {"type": "string"}},
    ],
)
def test_to_strict_schema_refuses_shapes_strict_mode_cannot_express(schema: dict) -> None:
    with pytest.raises(cx.OpenAICliSchemaError):
        cx.to_strict_schema(schema)


def test_run_openai_cli_structured_sends_strict_schema_and_strips_forced_nulls(
    fake_openai_cli: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _fake_set("FAKE_OPENAI_CLI_MODE", "answer_env")
    _fake_set("FAKE_OPENAI_CLI_ANSWER",
        json.dumps({"verdict": "fail", "reason": "too vague", "note": None, "checks": [{"id": "a", "span": None}]}),
    )
    result = cx.run_openai_cli_structured("Judge.", model="gpt-6.2-sol", json_schema=LENIENT, effort="low", timeout_s=30)
    assert result.structured_output == {"verdict": "fail", "reason": "too vague", "checks": [{"id": "a"}]}
    assert json.loads(result.response) == result.structured_output
    (call,) = _starts(fake_openai_cli)
    sent = call["argv"][call["argv"].index("--output-schema") + 1]
    assert sent  # the strict copy went to the CLI, not the lenient original


def test_run_openai_cli_structured_enforces_dropped_keywords_after_the_call(
    fake_openai_cli: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _fake_set("FAKE_OPENAI_CLI_MODE", "answer_env")
    _fake_set("FAKE_OPENAI_CLI_ANSWER", json.dumps({"verdict": "pass", "reason": "ok", "note": None, "checks": None}))
    with pytest.raises(cx.OpenAICliOutputInvalidError, match="caller's schema"):
        cx.run_openai_cli_structured("Judge.", model="gpt-6.2-sol", json_schema=LENIENT, timeout_s=30)


def test_quota_cooldown_marks_and_expires() -> None:
    cx.clear_openai_cli_quota_cooldowns()
    assert not cx.is_openai_cli_model_quota_cooled_down("gpt-6.2-sol")
    cx.mark_openai_cli_model_quota_exhausted("GPT-6.2-Sol", "usage limit", ttl_s=60)
    assert cx.is_openai_cli_model_quota_cooled_down("gpt-6.2-sol")
    assert not cx.is_openai_cli_model_quota_cooled_down("gpt-5.6-luna")
    cx.clear_openai_cli_quota_cooldowns()
    cx.mark_openai_cli_model_quota_exhausted("gpt-6.2-sol", ttl_s=0)
    assert not cx.is_openai_cli_model_quota_cooled_down("gpt-6.2-sol")
    cx.clear_openai_cli_quota_cooldowns()
    assert not cx.is_openai_cli_model_quota_cooled_down("gpt-6.2-sol")


# --- child environment: an exact allowlist (12/21/2026) -------------------------------------------------------

_CA_OVERRIDES = ("SSL_CERT_FILE", "SSL_CERT_DIR", "CURL_CA_BUNDLE", "REQUESTS_CA_BUNDLE")
_TOKENS = ("GITHUB_TOKEN", "HF_TOKEN", "AWS_SECRET_ACCESS_KEY", "APPS_RG_ROUTE_HMAC_KEY", "SOME_SERVICE_PASSWORD")


def _poison_parent_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in (*_CA_OVERRIDES, *_TOKENS):
        monkeypatch.setenv(name, "/not/real" if name in _CA_OVERRIDES else "not-real")
    monkeypatch.setenv("UNRELATED_TOOL_SETTING", "1")


def test_child_env_allowlist_is_exactly_what_the_cli_needs() -> None:
    assert cx.OPENAI_CLI_CHILD_ENV_ALLOWLIST == (
        "HOME", "CODEX_HOME", "TMPDIR", "PATH", "USER", "LOGNAME", "LANG", "LC_ALL", "LC_CTYPE",
    )
    parent = {name: f"v-{name}" for name in cx.OPENAI_CLI_CHILD_ENV_ALLOWLIST}
    parent.update({name: "x" for name in (*_CA_OVERRIDES, *_TOKENS, *COMMERCIAL_LLM_KEY_NAMES, "UNRELATED_TOOL_SETTING")})
    parent["LC_ALL"] = ""  # an empty value is not passed on
    child = cx.openai_cli_child_env(parent)
    assert set(child) == set(cx.OPENAI_CLI_CHILD_ENV_ALLOWLIST) - {"LC_ALL"}
    assert all(child[name] == f"v-{name}" for name in child)


def test_ca_overrides_and_tokens_never_reach_the_cli(fake_openai_cli: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _poison_parent_env(monkeypatch)  # CODEX_HOME is the root conftest's synthetic enterprise sign-in

    cx.run_openai_cli("x", "gpt-6.2-sol", json_schema=SCHEMA, timeout_s=30)

    (call,) = _starts(fake_openai_cli)
    keys = set(call["env_keys"]) - {"__CF_USER_TEXT_ENCODING"}  # macOS may add its own locale marker
    assert keys <= set(cx.OPENAI_CLI_CHILD_ENV_ALLOWLIST)
    assert keys.isdisjoint((*_CA_OVERRIDES, *_TOKENS, *COMMERCIAL_LLM_KEY_NAMES, "UNRELATED_TOOL_SETTING"))
    assert "CODEX_HOME" in keys and "HOME" in keys


def test_version_check_spawn_gets_the_same_allowlisted_env(fake_openai_cli: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _poison_parent_env(monkeypatch)
    cx._version_banner.cache_clear()

    assert cx.openai_cli_ready()[0] is True

    import os

    version_env = Path(os.environ[cx.OPENAI_CLI_ENV_VAR]).parent / "version_env_keys.json"
    keys = set(json.loads(version_env.read_text(encoding="utf-8"))) - {"__CF_USER_TEXT_ENCODING"}
    assert keys <= set(cx.OPENAI_CLI_CHILD_ENV_ALLOWLIST)


def test_unreachable_backend_is_a_named_blocking_error(fake_openai_cli: Path) -> None:
    _fake_set("FAKE_OPENAI_CLI_MODE", "routing_fail")
    with pytest.raises(cx.OpenAICliBackendUnreachableError) as caught:
        cx.run_openai_cli("x", "gpt-6.2-sol", json_schema=SCHEMA, timeout_s=30)
    assert caught.value.code == "OPENAI_CLI_BACKEND_UNREACHABLE"
    assert str(caught.value).startswith("OPENAI_CLI_BACKEND_UNREACHABLE: ")
    assert "workspace routing discovery failed" in str(caught.value)


def test_every_transport_error_names_its_cause_code() -> None:
    codes = {cls.code for cls in (
        cx.OpenAICliTransportError, cx.OpenAICliUnavailable, cx.OpenAICliBackendUnreachableError,
        cx.OpenAICliModelUnavailableError, cx.OpenAICliQuotaExhaustedError, cx.OpenAICliTimeoutError,
        cx.OpenAICliCancelledError, cx.OpenAICliToolUseError, cx.OpenAICliStrayFileError,
        cx.OpenAICliSchemaError, cx.OpenAICliOutputInvalidError,
    )}
    assert len(codes) == 11 and all(code.startswith("OPENAI_CLI_") for code in codes)
    assert cx.classify_openai_cli_failure("Reconnecting... 5/5 (workspace routing discovery failed)") is (
        cx.OpenAICliBackendUnreachableError
    )
