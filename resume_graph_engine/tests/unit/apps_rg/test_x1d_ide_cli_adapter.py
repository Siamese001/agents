"""IDE CLI judge adapter on the keyless OpenAI CLI: transport routing, writer-maker pairing, preflight, fail-closed."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from apps_rg.runtime.judges import executive_summary_x1d as x
from apps_rg.runtime.judges import x1d_ide_cli as ide
from apps_rg.runtime.judges.section_judge_profile import resolve_section_proof_judge_model
from apps_rg.runtime.providers.openai_cli_transport import (
    OpenAICliBackendUnreachableError,
    OpenAICliModelUnavailableError,
    OpenAICliQuotaExhaustedError,
    OpenAICliResult,
    OpenAICliTimeoutError,
    OpenAICliToolUseError,
    OpenAICliTransportError,
    clear_openai_cli_quota_cooldowns,
)
from apps_rg.runtime.section_judge_policy import get_section_judge_policy
from infrastructure.sdks_mcps.openai_cli_judge_pairing import load_openai_cli_judge_pairing

PAIRING = load_openai_cli_judge_pairing()
JUDGE_MODEL = PAIRING.slot2().model

GOOD_RESULT = {
    "score_scale": "0_to_5",
    "score": 4.6,
    "threshold": 4.0,
    "pass": True,
    "decisive_failure": False,
    "findings": ["Grounded in the allowed facts."],
    "cited_sentence_indexes": [1],
    "remediation_suggestions": [],
}


@pytest.fixture
def ide_on(monkeypatch):
    monkeypatch.setenv("APPS_RG_JUDGE_TRANSPORT", "ide_cli")
    monkeypatch.setattr(ide, "ide_cli_unavailable_reason", lambda environ=None: "")
    monkeypatch.setattr(
        "apps_rg.runtime.judges.executive_summary_x1d.ide_cli_unavailable_reason",
        ide.ide_cli_unavailable_reason,
        raising=False,
    )


@pytest.fixture(autouse=True)
def _fresh_quota_cooldowns():
    clear_openai_cli_quota_cooldowns()
    yield
    clear_openai_cli_quota_cooldowns()


def _fake_openai_cli(monkeypatch, *, structured=None, error=None, model_requested=None):
    """Replace the OpenAI CLI call; ``error`` is a ``OpenAICliTransportError`` instance or class to raise."""
    calls = []

    def fake(prompt, *, model, json_schema, effort=None, timeout_s=600, openai_cli_bin=None):
        calls.append({"prompt": prompt, "model": model, "schema": json_schema, "effort": effort})
        if error is not None:
            raise error
        payload = structured or GOOD_RESULT
        return OpenAICliResult(
            model_requested=model_requested or model,
            judge_model_label=model,
            effort=effort or "low",
            status="SUCCESS",
            response=json.dumps(payload),
            structured_output=payload,
            usage={"input_tokens": 100, "output_tokens": 50, "total_tokens": 150},
            thread_id="thread-123",
            duration_seconds=2.5,
        )

    monkeypatch.setattr(ide, "run_openai_cli_structured", fake)
    return calls


# --- transport selection & policy ------------------------------------------------------------------------------


def test_product_config_selects_ide_cli(monkeypatch):
    monkeypatch.delenv("APPS_RG_JUDGE_TRANSPORT", raising=False)
    assert ide.judge_transport() == "ide_cli"


def test_env_override_wins_and_unknown_value_fails_closed(monkeypatch):
    monkeypatch.setenv("APPS_RG_JUDGE_TRANSPORT", "external_api")
    assert ide.judge_transport() == "external_api"
    monkeypatch.setenv("APPS_RG_JUDGE_TRANSPORT", "carrier_pigeon")
    with pytest.raises(ide.IdeCliJudgeConfigError):
        ide.judge_transport()


def test_every_proof_lane_requires_dual_panel_under_ide_cli(ide_on):
    for lane in (
        "headline",
        "executive_summary",
        "competencies",
        "slalom_bullets",
        "unify_bullets",
        "ibm_bullets",
        "insurtech_bullets",
        "slalom_narrative",
        "unify_narrative",
        "ibm_narrative",
        "insurtech_narrative",
    ):
        policy = get_section_judge_policy(lane)
        assert policy.required_judge_providers == ("slot1_judge", "openai_chatgpt")


def test_credentials_return_session_marker_when_cli_ready(ide_on):
    key, why = x.resolve_x1d_provider_credentials("slot1_judge", {})
    assert key == ide.IDE_CLI_SESSION_MARKER and why == ["ide_cli"]


def test_credentials_empty_with_reason_when_cli_not_ready(monkeypatch):
    monkeypatch.setenv("APPS_RG_JUDGE_TRANSPORT", "ide_cli")
    monkeypatch.setattr(ide, "ide_cli_unavailable_reason", lambda environ=None: "OPENAI_CLI_BIN is not set")
    key, why = x.resolve_x1d_provider_credentials("openai_chatgpt", {})
    assert key == "" and "OPENAI_CLI_BIN" in why[0]


def test_api_keys_in_environment_are_ignored_under_ide_transport(ide_on):
    key, _ = x.resolve_x1d_provider_credentials("slot1_judge", {"GOOGLE_API_KEY": "real-looking-key"})
    assert key == ide.IDE_CLI_SESSION_MARKER


# --- writer-maker pairing --------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "lane",
    [
        "headline",
        "executive_summary",
        "competencies",
        "slalom_bullets",
        "unify_bullets",
        "ibm_bullets",
        "insurtech_bullets",
    ],
)
def test_anthropic_written_lanes_get_non_anthropic_second_judge(lane):
    """Claude drafts these lanes on the Claude CLI; Slot 2 is the pairing's approved OpenAI CLI judge."""
    model, maker = ide.second_judge_model(lane)
    writer = ide.actual_lane_writer_model(lane) or ide.lane_writer_model(lane)
    assert writer.startswith("claude-")
    assert maker == "anthropic"
    assert model == PAIRING.slot2().model and not model.startswith("claude")
    assert ide.maker_of(model) == "openai"
    assert not ide._collides_with_writer(model, writer)


@pytest.mark.parametrize(
    "lane",
    ["slalom_narrative", "unify_narrative", "ibm_narrative", "insurtech_narrative"],
)
def test_narrative_lanes_written_by_claude_get_openai_cli_second_judge(lane):
    """Narratives draft on Claude Sonnet 5.5 (headless Claude CLI); slot two is the pairing's OpenAI CLI judge."""
    model, maker = ide.second_judge_model(lane)
    writer = ide.actual_lane_writer_model(lane) or ide.lane_writer_model(lane)
    assert maker == "anthropic" and not model.startswith("claude")
    assert writer == "claude-sonnet-5-5"
    assert model == PAIRING.slot2().model
    assert not ide._collides_with_writer(model, writer)


def test_section_without_configured_writer_defaults_to_anthropic_maker():
    model, maker = ide.second_judge_model("full_resume_coherence")
    assert maker == "anthropic" and not model.startswith("claude")


def test_resolution_pins_slot_one_by_tier_and_slot_two_by_maker(ide_on):
    """Slot 1 (by tier) and Slot 2 (by writer maker) come from ``openai_cli_judge_pairing`` with the pairing's efforts.

    Both slots may name the same approved model: they are two independent calls (operator decision 12/20/2026).
    """
    one = resolve_section_proof_judge_model("executive_summary", "slot1_judge")
    two = resolve_section_proof_judge_model("executive_summary", "openai_chatgpt")
    exec_writer = ide.lane_writer_model("executive_summary") or ""
    assert exec_writer == "claude-opus-5-5"
    assert not one.blocked and one.model_actual == PAIRING.slot1("enhanced").model
    assert one.reasoning_effort == PAIRING.slot1("enhanced").effort == "high"
    assert one.model_source == "yaml_judge_models"
    assert not ide._collides_with_writer(one.model_actual, exec_writer)
    assert not two.blocked and two.model_actual == PAIRING.slot2().model
    assert two.reasoning_effort == PAIRING.slot2().effort == "medium"
    assert not ide._collides_with_writer(two.model_actual, exec_writer)
    assert "writer_maker=anthropic" in two.model_source
    nar_one = resolve_section_proof_judge_model("unify_narrative", "slot1_judge")
    nar = resolve_section_proof_judge_model("unify_narrative", "openai_chatgpt")
    nar_writer = ide.lane_writer_model("unify_narrative") or ""
    assert nar_writer == "claude-sonnet-5-5"
    assert not nar_one.blocked and nar_one.model_actual == PAIRING.slot1("standard").model
    assert nar_one.reasoning_effort == PAIRING.slot1("standard").effort
    assert nar_one.model_source == "yaml_judge_models"
    assert not nar.blocked and nar.model_actual != nar_writer
    assert not ide._collides_with_writer(nar.model_actual, nar_writer)
    assert "writer_maker=anthropic" in nar.model_source


def test_resolution_blocks_an_unregistered_second_judge(ide_on, monkeypatch):
    monkeypatch.setattr(ide, "second_judge_model", lambda sid: ("model-not-in-catalog", "anthropic"))
    monkeypatch.setattr("apps_rg.runtime.judges.x1d_ide_cli.second_judge_model", ide.second_judge_model)
    res = resolve_section_proof_judge_model("executive_summary", "openai_chatgpt")
    assert res.blocked and "MODEL_CAPABILITY_NOT_REGISTERED" in (res.block_reason or "")


# --- preflight (no model call, no model listing) --------------------------------------------------------------


def test_verify_ide_cli_preflight_checks_cli_and_approved_pins_without_a_model_call(monkeypatch):
    env = {
        "APPS_RG_JUDGE_TRANSPORT": "ide_cli",
        "APPS_RG_GENERATION_TRANSPORT": "ide_cli",
        "OPENAI_CLI_BIN": "/fake/codex",
    }
    seen = []
    monkeypatch.setattr(ide, "openai_cli_ready", lambda b=None: (seen.append(b) or (True, "")))
    monkeypatch.setattr(ide, "resolve_openai_cli_bin", lambda b=None: str(b))
    monkeypatch.setattr(ide, "run_openai_cli_structured", lambda *a, **k: pytest.fail("preflight must not call a model"))
    pins = ide.pinned_ide_models_for_preflight(env)
    assert pins["judges"] and set(pins["judges"]) <= set(PAIRING.judge_models())
    receipt = ide.verify_ide_cli_preflight(env)
    assert seen == ["/fake/codex"]
    assert receipt["ide_cli_active"] is True and receipt["cli_transport"] == "openai_cli"
    assert receipt["cli_env_var"] == "OPENAI_CLI_BIN" and receipt["cli_bin"] == "/fake/codex"
    assert set(receipt["verified_models"]) == set(pins["judges"])


def test_verify_ide_cli_preflight_fails_closed_when_cli_missing(monkeypatch):
    env = {"APPS_RG_JUDGE_TRANSPORT": "ide_cli", "OPENAI_CLI_BIN": "/missing/codex"}
    monkeypatch.setattr(ide, "openai_cli_ready", lambda b=None: (False, "OPENAI_CLI_BIN points at a missing file"))
    with pytest.raises(ide.IdeCliJudgeConfigError, match="IDE CLI preflight failed"):
        ide.verify_ide_cli_preflight(env)


def test_verify_ide_cli_preflight_fails_closed_on_an_unapproved_pin(monkeypatch):
    env = {"APPS_RG_JUDGE_TRANSPORT": "ide_cli", "OPENAI_CLI_BIN": "/fake/codex"}
    monkeypatch.setattr(ide, "openai_cli_ready", lambda b=None: (True, ""))
    monkeypatch.setattr(
        ide, "pinned_ide_models_for_preflight", lambda environ=None: {"judges": ["claude-sonnet-5-5"], "generation": []}
    )
    with pytest.raises(ide.IdeCliJudgeConfigError, match="IDE CLI preflight"):
        ide.verify_ide_cli_preflight(env)


# --- the call itself -------------------------------------------------------------------------------------------


def test_good_call_is_model_backed_with_real_receipt_fields(ide_on, monkeypatch, tmp_path: Path):
    calls = _fake_openai_cli(monkeypatch)
    out = x._call_openai(
        ide.IDE_CLI_SESSION_MARKER,
        "JUDGE PROMPT",
        JUDGE_MODEL,
        "hash1",
        "slot1_judge",
        artifact_base=tmp_path,
        reasoning_effort="high",
        section_id="executive_summary",
    )
    assert out.evaluator_mode == "MODEL_BACKED" and not out.provider_blocked
    assert out.transport == "ide_cli" and out.conversation_id == "thread-123"
    assert out.usage == {"input_tokens": 100, "output_tokens": 50, "total_tokens": 150}
    assert out.model_name == JUDGE_MODEL and out.score == 4.6 and out.reasoning_effort == "high"
    assert "OpenAI CLI" in out.provider_name and out.score != 4.85 and out.score != 4.80
    assert calls[0]["model"] == JUDGE_MODEL and "JUDGE PROMPT" in calls[0]["prompt"] and calls[0]["effort"] == "high"
    assert isinstance(calls[0]["schema"], dict) and calls[0]["schema"]
    assert any(p.name.startswith("x1d_slot1_judge_provider_request_") for p in tmp_path.iterdir())
    raw = json.loads(next(p for p in tmp_path.iterdir() if "provider_response_raw" in p.name).read_text(encoding="utf-8"))
    assert raw["conversation_id"] == "thread-123" and raw["cli_transport"] == "openai_cli"
    assert raw["model_requested"] == JUDGE_MODEL and raw["model_reported"] is None


def test_a_real_api_key_is_refused_and_never_reaches_http(ide_on, monkeypatch, tmp_path: Path):
    """Slot 1 has no keyed transport: anything but the CLI session marker is refused (no HTTP, no score)."""
    calls = _fake_openai_cli(monkeypatch)
    monkeypatch.setattr(x, "_judge_live_https_allowed_under_pytest", lambda: True)
    out = x._call_openai("real-api-key", "P", JUDGE_MODEL, "h", "slot1_judge", artifact_base=tmp_path, section_id="headline")
    assert out.provider_blocked and out.provider_status == "EXTERNAL_HTTP_DISABLED_USE_IDE_CLI"
    assert out.score is None and calls == []


def test_openai_slot_routes_to_ide_cli_too(ide_on, monkeypatch, tmp_path: Path):
    _fake_openai_cli(monkeypatch)
    out = x._call_openai(
        ide.IDE_CLI_SESSION_MARKER,
        "JUDGE PROMPT",
        JUDGE_MODEL,
        "hash2",
        "openai_chatgpt",
        artifact_base=tmp_path,
        section_id="executive_summary",
    )
    assert out.evaluator_mode == "MODEL_BACKED" and out.transport == "ide_cli" and out.model_name == JUDGE_MODEL


@pytest.mark.parametrize(
    "err",
    [
        OpenAICliTimeoutError("codex exec timed out after 300s"),
        OpenAICliToolUseError("OpenAI CLI ran a tool despite the read-only sandbox: shell"),
        OpenAICliModelUnavailableError("model is not available on this account"),
        OpenAICliTransportError("OpenAI CLI exit=1: boom"),
        OpenAICliBackendUnreachableError("OPENAI_CLI_BACKEND_UNREACHABLE: OpenAI CLI exit=1: workspace routing discovery failed"),
    ],
)
def test_every_transport_failure_is_blocked_never_a_score(ide_on, monkeypatch, tmp_path: Path, err):
    _fake_openai_cli(monkeypatch, error=err)
    out = x._call_openai(
        ide.IDE_CLI_SESSION_MARKER,
        "P",
        JUDGE_MODEL,
        "h",
        "slot1_judge",
        artifact_base=tmp_path,
        reasoning_effort="high",
        section_id="executive_summary",
    )
    assert out.provider_blocked and out.evaluator_mode == "BLOCKED_PROVIDER_UNAVAILABLE"
    assert out.score is None and out.pass_ is False and out.proof_eligible_judge is False
    assert "OpenAI CLI judge call failed" in (out.exact_provider_error or "")
    # The block names the transport's cause code; it never reads as a verdict.
    assert f"[{type(err).code}]" in (out.exact_provider_error or "")
    assert not x._is_retriable_judge_output(out) or isinstance(err, OpenAICliTimeoutError)


def test_timeout_block_is_retriable_but_a_tool_use_block_is_not(ide_on, monkeypatch, tmp_path: Path):
    _fake_openai_cli(monkeypatch, error=OpenAICliTimeoutError("codex exec timed out after 300s"))
    t = x._call_openai(ide.IDE_CLI_SESSION_MARKER, "P", JUDGE_MODEL, "h", "slot1_judge", artifact_base=tmp_path, reasoning_effort="high")
    assert t.provider_status == "BLOCKED_TIMEOUT" and x._is_retriable_judge_output(t)
    _fake_openai_cli(monkeypatch, error=OpenAICliToolUseError("OpenAI CLI ran a tool"))
    m = x._call_openai(ide.IDE_CLI_SESSION_MARKER, "P", JUDGE_MODEL, "h", "slot1_judge", artifact_base=tmp_path, reasoning_effort="high")
    assert not x._is_retriable_judge_output(m)


def test_quota_exhausted_judge_blocks_with_rate_limit_and_never_reuses_its_own_model(ide_on, monkeypatch, tmp_path: Path):
    """One approved model: a quota-exhausted judge blocks (``BLOCKED_RATE_LIMIT``), never silently passes."""
    calls = _fake_openai_cli(monkeypatch, error=OpenAICliQuotaExhaustedError("usage limit reached"))
    out = x._call_openai(
        ide.IDE_CLI_SESSION_MARKER, "P", JUDGE_MODEL, "h", "openai_chatgpt", artifact_base=tmp_path,
        section_id="executive_summary",
    )
    assert out.provider_blocked and out.provider_status == "BLOCKED_RATE_LIMIT"
    assert out.score is None and out.pass_ is False
    assert [c["model"] for c in calls] == [JUDGE_MODEL]


def test_unapproved_judge_model_is_blocked_before_any_call(ide_on, monkeypatch, tmp_path: Path):
    calls = _fake_openai_cli(monkeypatch)
    out = x._call_openai(
        ide.IDE_CLI_SESSION_MARKER, "P", "gpt-5.6-luna", "h", "slot1_judge", artifact_base=tmp_path,
        reasoning_effort="high", section_id="executive_summary",
    )
    assert out.provider_blocked and out.provider_status == "BLOCKED_FORBIDDEN_VENDOR" and calls == []


def test_claude_judge_is_blocked_before_any_call(ide_on, monkeypatch, tmp_path: Path):
    calls = _fake_openai_cli(monkeypatch)
    out = x._call_openai(
        ide.IDE_CLI_SESSION_MARKER, "P", "claude-sonnet-5-5", "h", "slot1_judge", artifact_base=tmp_path,
        reasoning_effort="high", section_id="executive_summary",
    )
    assert out.provider_blocked and out.provider_status == "BLOCKED_FORBIDDEN_VENDOR" and calls == []


@pytest.mark.parametrize("writer", ["gpt-6.2-sol", "gpt-5.6-luna", "o3-pro"])  # ssot: exempt(HARDCODED_MODEL_LITERAL)
def test_openai_cli_or_gpt_written_section_is_never_judged(ide_on, monkeypatch, tmp_path: Path, writer):
    """Only Claude work is judged: a gpt, o-series or OpenAI CLI-written draft has no orthogonal judge (fail closed)."""
    monkeypatch.setattr(ide, "lane_writer_model", lambda section_id: writer)
    monkeypatch.setattr(ide, "actual_lane_writer_model", lambda section_id, environ=None: writer)
    calls = _fake_openai_cli(monkeypatch)
    with pytest.raises(ide.IdeCliJudgeConfigError, match="only Claude"):
        ide.second_judge_model("executive_summary")
    with pytest.raises(ide.IdeCliJudgeConfigError, match="only Claude"):
        ide.first_judge_model("executive_summary", "enhanced")
    out = ide.call_ide_cli_judge(
        prompt="P", model=JUDGE_MODEL, input_hash="h", provider_key="openai_chatgpt", artifact_base=tmp_path,
        section_id="executive_summary",
    )
    assert out.provider_blocked and out.provider_status == "BLOCKED_FORBIDDEN_VENDOR"
    assert out.score is None and calls == []


def test_unparseable_response_is_blocked_with_parse_status(ide_on, monkeypatch, tmp_path: Path):
    def fake(prompt, *, model, json_schema, effort=None, timeout_s=600, openai_cli_bin=None):
        return OpenAICliResult(model, model, effort or "low", "SUCCESS", "not json at all", None, {"total_tokens": 5}, "t")

    monkeypatch.setattr(ide, "run_openai_cli_structured", fake)
    out = x._call_openai(ide.IDE_CLI_SESSION_MARKER, "P", JUDGE_MODEL, "h", "slot1_judge", artifact_base=tmp_path, reasoning_effort="high")
    assert out.provider_blocked and out.score is None and out.evaluator_mode.startswith("BLOCKED")


def test_call_ide_cli_judge_exposes_return_annotation_and_returns_judge_output(monkeypatch, tmp_path: Path) -> None:
    import inspect

    sig = inspect.signature(ide.call_ide_cli_judge)
    assert sig.return_annotation is not inspect.Signature.empty
    assert "JudgeOutput" in str(sig.return_annotation)

    _fake_openai_cli(monkeypatch)
    out = ide.call_ide_cli_judge(
        prompt="JUDGE PROMPT",
        model=JUDGE_MODEL,
        input_hash="hash_typed",
        provider_key="slot1_judge",
        artifact_base=tmp_path,
        section_id="executive_summary",
    )
    assert isinstance(out, x.JudgeOutput)
    assert out.evaluator_mode == "MODEL_BACKED"
