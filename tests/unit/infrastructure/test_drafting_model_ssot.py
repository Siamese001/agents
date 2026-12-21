"""Unit tests for the shared host-drafting model SSOT and the no-commercial-LLM guard.

Hermetic: synthetic Claude Code transcripts in tmp_path, no network, no real provider keys.
"""

from __future__ import annotations

import ast
import json
import os
from pathlib import Path

import pytest

from infrastructure import live_execution
from infrastructure.sdks_mcps.drafting_model_ssot import (
    APPROVED_CLAUDE_DRAFTING_MODELS,
    APPROVED_OPENAI_CLI_JUDGE_MODELS,
    COMMERCIAL_LLM_KEY_NAMES,
    FAIL_CLOSED_NO_COMMERCIAL_LLM,
    HOST_DRAFTING_HANDOFF,
    UNAPPROVED_DRAFTING_MODEL,
    UNAPPROVED_JUDGE_MODEL,
    CommercialLLMEgressBlocked,
    UnapprovedDraftingModelError,
    UnapprovedJudgeModelError,
    approved_openai_cli_judge_model,
    approved_openai_cli_judge_model_label,
    approved_drafting_model_label,
    block_commercial_llm,
    is_commercial_llm_key,
    resolve_host_drafting_model,
    strip_commercial_llm_keys,
)

REPO_ROOT = Path(__file__).resolve().parents[3]


def _write_transcript(path: Path, entries: list[object]) -> Path:
    lines = [e if isinstance(e, str) else json.dumps(e) for e in entries]
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


def _assistant(model: str, **extra: object) -> dict[str, object]:
    return {"type": "assistant", "message": {"role": "assistant", "model": model, "content": []}, **extra}


# ---------------------------------------------------------------------------
# Approved models resolve
# ---------------------------------------------------------------------------


def test_approved_set_is_exactly_the_operator_allowlist() -> None:
    assert APPROVED_CLAUDE_DRAFTING_MODELS == frozenset(
        {("Haiku", "4.5"), ("Haiku", "5.5"), ("Sonnet", "5.5"), ("Sonnet", "5.6"), ("Opus", "5.5"), ("Opus", "5.6")}
    )


@pytest.mark.parametrize(
    ("hint", "expected"),
    [
        ("Claude Opus 5.5", "Claude Opus 5.5"),
        ("Claude Sonnet 5.5", "Claude Sonnet 5.5"),
        ("Claude Haiku 4.5", "Claude Haiku 4.5"),
        ("claude-opus-5-5", "Claude Opus 5.5"),
        ("claude-opus-5-6", "Claude Opus 5.6"),
        ("Claude Opus 5.6", "Claude Opus 5.6"),
        ("claude-sonnet-5-6", "Claude Sonnet 5.6"),
        ("Claude Sonnet 5.6", "Claude Sonnet 5.6"),
        ("claude-haiku-5-5", "Claude Haiku 5.5"),
        ("Claude Haiku 5.5", "Claude Haiku 5.5"),
        ("claude-sonnet-5-5", "Claude Sonnet 5.5"),
        ("claude-haiku-4-5", "Claude Haiku 4.5"),
        ("claude-haiku-4-5-20251001", "Claude Haiku 4.5"),
        ("claude-opus-5-5-20261101", "Claude Opus 5.5"),
        ("claude-opus-5-5[1m]", "Claude Opus 5.5"),
        ("claude-sonnet-5-5-20261101[1m]", "Claude Sonnet 5.5"),
        ("CLAUDE-OPUS-5-5", "Claude Opus 5.5"),
        ("  claude-opus-5-5  ", "Claude Opus 5.5"),
    ],
)
def test_approved_labels_and_model_ids_resolve(hint: str, expected: str) -> None:
    assert approved_drafting_model_label(hint) == expected
    assert resolve_host_drafting_model(hint) == expected


def test_transcript_latest_assistant_model_wins(tmp_path: Path) -> None:
    transcript = _write_transcript(
        tmp_path / "session.jsonl",
        [
            {"type": "user", "message": {"role": "user", "content": "draft"}},
            _assistant("claude-fable-5"),
            _assistant("claude-sonnet-5-5"),
            "not json at all",
            {"type": "user", "message": {"role": "user", "content": "again"}},
            _assistant("claude-opus-5-5"),
            # Subagent (sidechain) entries and synthetic placeholders never decide the host model.
            _assistant("gemini-4-argon-high", isSidechain=True),
            _assistant("<synthetic>"),
        ],
    )
    assert resolve_host_drafting_model(transcript) == "Claude Opus 5.5"
    assert resolve_host_drafting_model(str(transcript)) == "Claude Opus 5.5"


def test_transcript_haiku_session_resolves(tmp_path: Path) -> None:
    transcript = _write_transcript(tmp_path / "haiku.jsonl", [_assistant("claude-haiku-4-5-20251001")])
    assert resolve_host_drafting_model(transcript) == "Claude Haiku 4.5"


# ---------------------------------------------------------------------------
# Everything else fails closed
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "hint",
    [
        "claude-fable-5",
        "Claude Fable 5",
        "fable",
        "gemini-4-argon-high",
        "Gemini 4 Argon",
        "gpt-5",
        "Claude Opus 4.7",
        "claude-opus-4-7",
        "claude-opus-5-7",
        "claude-sonnet-4-5",
        "claude-sonnet-5-7",
        "claude-haiku-5-6",
        "claude-sonnet-5",
        "claude-3-haiku-20240307",
        "us.anthropic.claude-opus-5-5",
        "unknown",
        "",
        "   ",
    ],
)
def test_unapproved_or_unknown_models_fail_closed(hint: str) -> None:
    with pytest.raises(UnapprovedDraftingModelError) as excinfo:
        resolve_host_drafting_model(hint)
    assert excinfo.value.code == UNAPPROVED_DRAFTING_MODEL
    assert str(excinfo.value).startswith(f"{UNAPPROVED_DRAFTING_MODEL}:")


def test_none_and_non_string_fail_closed() -> None:
    with pytest.raises(UnapprovedDraftingModelError):
        resolve_host_drafting_model(None)
    with pytest.raises(UnapprovedDraftingModelError):
        approved_drafting_model_label(None)
    with pytest.raises(UnapprovedDraftingModelError):
        resolve_host_drafting_model(42)  # type: ignore[arg-type]


def test_missing_transcript_fails_closed(tmp_path: Path) -> None:
    missing = tmp_path / "nope.jsonl"
    with pytest.raises(UnapprovedDraftingModelError, match="does not exist"):
        resolve_host_drafting_model(missing)
    with pytest.raises(UnapprovedDraftingModelError, match="does not exist"):
        resolve_host_drafting_model(str(missing))


def test_empty_transcript_fails_closed(tmp_path: Path) -> None:
    empty = tmp_path / "empty.jsonl"
    empty.write_text("", encoding="utf-8")
    with pytest.raises(UnapprovedDraftingModelError, match="no assistant model entry"):
        resolve_host_drafting_model(empty)


def test_transcript_without_main_chat_assistant_fails_closed(tmp_path: Path) -> None:
    transcript = _write_transcript(
        tmp_path / "only_sidechain.jsonl",
        [
            {"type": "user", "message": {"role": "user", "content": "hi"}},
            _assistant("claude-opus-5-5", isSidechain=True),
            _assistant("<synthetic>"),
        ],
    )
    with pytest.raises(UnapprovedDraftingModelError, match="no assistant model entry"):
        resolve_host_drafting_model(transcript)


@pytest.mark.parametrize("latest", ["claude-fable-5", "gemini-4-carbon-medium", "claude-opus-4-7"])
def test_transcript_with_unapproved_latest_model_fails_closed(tmp_path: Path, latest: str) -> None:
    transcript = _write_transcript(
        tmp_path / "session.jsonl", [_assistant("claude-opus-5-5"), _assistant(latest)]
    )
    with pytest.raises(UnapprovedDraftingModelError) as excinfo:
        resolve_host_drafting_model(transcript)
    assert excinfo.value.observed == latest


def test_unreadable_transcript_fails_closed(tmp_path: Path) -> None:
    bad = tmp_path / "binary.jsonl"
    bad.write_bytes(b"\xff\xfe\x00not-utf8")
    with pytest.raises(UnapprovedDraftingModelError, match="unreadable"):
        resolve_host_drafting_model(bad)


# ---------------------------------------------------------------------------
# Approved OpenAI CLI judge models (12/20/2026: gpt-6.2-sol only; the 12/18 gpt-5.6 approvals are retired)
# ---------------------------------------------------------------------------


def test_openai_cli_judge_set_is_exactly_the_operator_allowlist() -> None:
    assert APPROVED_OPENAI_CLI_JUDGE_MODELS == frozenset({"gpt-6.2-sol"})


@pytest.mark.parametrize(
    ("hint", "slug", "label"),
    [
        ("gpt-6.2-sol", "gpt-6.2-sol", "GPT-6.2 Sol"),
        ("  GPT-6.2-SOL ", "gpt-6.2-sol", "GPT-6.2 Sol"),
    ],
)
def test_approved_openai_cli_judge_models_resolve(hint: str, slug: str, label: str) -> None:
    assert approved_openai_cli_judge_model(hint) == slug
    assert approved_openai_cli_judge_model_label(hint) == label


@pytest.mark.parametrize(
    "hint",
    [
        "gpt-6.2-sol-high",
        "gpt-5.6-sol",
        "gpt-5.6-luna",
        "gpt-5.6-terra",
        "gpt-6.2",
        "gpt-4o",
        "claude-opus-5-5",
        "gemini-4-carbon-medium",
        "",
        "  ",
        None,
        7,
    ],
)
def test_unapproved_openai_cli_judge_models_fail_closed(hint: object) -> None:
    with pytest.raises(UnapprovedJudgeModelError) as excinfo:
        approved_openai_cli_judge_model(hint)
    assert excinfo.value.code == UNAPPROVED_JUDGE_MODEL
    assert str(excinfo.value).startswith(f"{UNAPPROVED_JUDGE_MODEL}:")
    with pytest.raises(UnapprovedJudgeModelError):
        approved_openai_cli_judge_model_label(hint)


def test_openai_cli_judge_and_claude_drafting_lists_never_overlap() -> None:
    for slug in APPROVED_OPENAI_CLI_JUDGE_MODELS:
        with pytest.raises(UnapprovedDraftingModelError):
            approved_drafting_model_label(slug)
    for family, version in APPROVED_CLAUDE_DRAFTING_MODELS:
        with pytest.raises(UnapprovedJudgeModelError):
            approved_openai_cli_judge_model(f"claude-{family.lower()}-{version.replace('.', '-')}")


def test_openai_cli_judge_slugs_resolve_in_the_governance_model_registry() -> None:
    from tools.hitl_governance import load_approved_provider_models, validate_model_token_registry

    approved = load_approved_provider_models(REPO_ROOT)
    assert APPROVED_OPENAI_CLI_JUDGE_MODELS <= approved
    ok, unapproved, _ = validate_model_token_registry(" ".join(sorted(APPROVED_OPENAI_CLI_JUDGE_MODELS)), REPO_ROOT)
    assert ok and unapproved == []


# ---------------------------------------------------------------------------
# No-commercial-LLM guard
# ---------------------------------------------------------------------------


def test_block_commercial_llm_raises_with_code() -> None:
    with pytest.raises(CommercialLLMEgressBlocked) as excinfo:
        block_commercial_llm("unit-test egress")
    exc = excinfo.value
    assert exc.code == FAIL_CLOSED_NO_COMMERCIAL_LLM
    assert exc.operation == "unit-test egress"
    assert str(exc).startswith(f"{FAIL_CLOSED_NO_COMMERCIAL_LLM}: unit-test egress")
    assert HOST_DRAFTING_HANDOFF in str(exc)
    # Legacy callers that caught either credential error type still fail closed.
    assert isinstance(exc, ValueError) and isinstance(exc, RuntimeError)


def test_commercial_key_denylist_and_helpers() -> None:
    assert len(COMMERCIAL_LLM_KEY_NAMES) == 10
    for name in COMMERCIAL_LLM_KEY_NAMES:
        assert is_commercial_llm_key(name)
        assert is_commercial_llm_key(f" {name.lower()} ")
    for name in ("LOCAL_OPENAI_API_KEY", "HF_TOKEN", "GITHUB_TOKEN", "OPENAI_CLI_BIN", "", None, 7):
        assert not is_commercial_llm_key(name)
    env = {"OPENAI_API_KEY": "x", "ANTHROPIC_API_KEY": "y", "HF_TOKEN": "z", "OPENAI_CLI_BIN": "/bin/codex"}
    assert strip_commercial_llm_keys(env) == {"HF_TOKEN": "z", "OPENAI_CLI_BIN": "/bin/codex"}


def test_judging_transport_strips_every_commercial_key(monkeypatch: pytest.MonkeyPatch) -> None:
    """The OpenAI CLI child never sees a provider key, even when the parent environment holds every one."""
    from infrastructure.sdks_mcps import openai_cli_transport as cx

    for name in COMMERCIAL_LLM_KEY_NAMES:
        monkeypatch.setenv(name, "live-looking-value")
    seen: dict[str, str] = {}

    def _capture(argv, *, prompt, cwd, env, timeout_s, should_cancel):  # noqa: ANN001
        seen.update(env)
        raise OSError("stop after capturing the child environment")

    monkeypatch.setattr(cx, "_run_process", _capture)
    with pytest.raises(cx.OpenAICliTransportError, match="failed to start"):
        cx.run_openai_cli("Return {}.", sorted(APPROVED_OPENAI_CLI_JUDGE_MODELS)[0], _resolver=lambda _b: "/fake/codex")
    assert seen and not (set(seen) & set(COMMERCIAL_LLM_KEY_NAMES))


def test_live_execution_blocks_commercial_providers_and_keeps_keyless() -> None:
    for provider in ("openai", "anthropic", "gemini", "google", "mistral", "xai"):
        with pytest.raises(CommercialLLMEgressBlocked):
            live_execution.api_key(provider, environ={"OPENAI_API_KEY": "live-looking-value"})
    assert live_execution.api_key("litert") == "keyless-local"
    fps = live_execution.require_live_pipeline(["local_openai"], environ={})
    assert fps == {"local_openai": "keyless-local"}
    with pytest.raises(CommercialLLMEgressBlocked):
        live_execution.require_live_pipeline(["anthropic"], environ={})


@pytest.mark.parametrize("provider", ["agy", "antigravity_ide", "gemini"])
def test_live_pipeline_refuses_retired_agy_provider_names(provider: str) -> None:
    # agy and the Antigravity IDE are gone: their names are no longer aliases of the OpenAI CLI readiness
    # check, so asking for one fails closed instead of passing as a judge transport.
    with pytest.raises(CommercialLLMEgressBlocked):
        live_execution.require_live_pipeline([provider], environ={"OPENAI_CLI_BIN": "/mock/bin/codex"})


def test_load_agent_environment_skips_commercial_keys(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    home = tmp_path / "home"
    repo = tmp_path / "repo"
    (repo / ".git").mkdir(parents=True)
    monkeypatch.setenv("HOME", str(home))
    keys = ("OPENAI_API_KEY", "ANTHROPIC_API_KEY", "GOOGLE_API_KEY", "WAVE1_SAMPLE_SETTING")
    for key in keys:
        monkeypatch.setenv(key, "isolate")
        monkeypatch.delenv(key)
    shared = home / ".config" / "ai_env" / "common.env"
    shared.parent.mkdir(parents=True)
    shared.write_text(
        "OPENAI_API_KEY=shared-openai\nANTHROPIC_API_KEY=shared-anthropic\n"
        "GOOGLE_API_KEY=shared-google\nWAVE1_SAMPLE_SETTING=shared-setting\n",
        encoding="utf-8",
    )

    live_execution.load_agent_environment(repo_root=repo)
    assert os.environ["WAVE1_SAMPLE_SETTING"] == "shared-setting"
    for key in keys[:3]:
        assert key not in os.environ

    # The fallback parser (no python-dotenv) skips them as well.
    assert live_execution._manual_parse_env_file(shared, override=True) is True
    for key in keys[:3]:
        assert key not in os.environ


# ---------------------------------------------------------------------------
# Static scan: no production module spells a commercial key name
# ---------------------------------------------------------------------------

_PRODUCTION_ROOTS = (
    "infrastructure",
    "agents",
    "apps_research",
    "apps_eval",
    "apps_model_telemetry",
    "resume_engine",
    "scripts",
    "ops_scripts",
    "resume_graph_engine/src",
    "outreach_engine/src",
)

#: The SSOT denylist itself is the only permanent holder of the key names.
_SSOT_DENYLIST = "infrastructure/sdks_mcps/drafting_model_ssot.py"

#: Engine call sites that still read provider keys. Each later wave removes its entries; this
#: ratchet fails when a listed file is cleaned (drop it here) or a new reader appears.
_REMAINING_ENGINE_KEY_READERS: set[str] = set()
# Wave 2 (apps_rg Claude CLI drafting) removed the keyed drafting transports; Wave 3 (apps_rg
# agy-only judge routing) removed the keyed judge and selector credential maps. Keep this empty.


def _is_production_module(path: Path) -> bool:
    parts = set(path.parts)
    if parts & {"tests", "test", "fixtures", "__pycache__"}:
        return False
    return not (path.name.startswith("test_") or path.name == "conftest.py")


def _commercial_key_lines(tree: ast.AST) -> list[int]:
    lines: list[int] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            if is_commercial_llm_key(node.value):
                lines.append(node.lineno)
        elif isinstance(node, ast.JoinedStr):
            # Dynamically built key names such as f"{provider.upper()}_API_KEY".
            for part in node.values:
                if isinstance(part, ast.Constant) and isinstance(part.value, str) and part.value.endswith("_API_KEY"):
                    lines.append(node.lineno)
    return lines


def test_no_production_module_reads_a_commercial_key() -> None:
    offenders: dict[str, list[int]] = {}
    for root in _PRODUCTION_ROOTS:
        base = REPO_ROOT / root
        if not base.is_dir():
            continue
        for path in sorted(base.rglob("*.py")):
            rel = path.relative_to(REPO_ROOT)
            if not _is_production_module(rel):
                continue
            tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(rel))
            hits = _commercial_key_lines(tree)
            if hits:
                offenders[rel.as_posix()] = hits

    assert _SSOT_DENYLIST in offenders, "the SSOT denylist must hold the key names"
    offenders.pop(_SSOT_DENYLIST)
    assert set(offenders) == _REMAINING_ENGINE_KEY_READERS, (
        "Commercial key readers changed. New readers must route through block_commercial_llm; cleaned "
        f"files must leave _REMAINING_ENGINE_KEY_READERS. Found: {offenders}"
    )


# --- INV-CLAUDE-CLI-DRAFTING-OPENAI-CLI-JUDGING enforcer ---------------------------------------------------


def test_openai_cli_judge_panel_accepts_two_independent_slots_on_one_approved_model() -> None:
    """Operator decision 12/20/2026: both slots are independent calls and may use the same model."""
    from infrastructure.sdks_mcps.drafting_model_ssot import assert_openai_cli_judge_panel

    assert assert_openai_cli_judge_panel(["GPT-6.2-Sol", " gpt-6.2-sol "]) == ("gpt-6.2-sol", "gpt-6.2-sol")


@pytest.mark.parametrize(
    "panel, match",
    [
        (["gpt-6.2-sol", "gpt-5.6-luna"], "not approved"),
        (["gpt-6.2-sol", "claude-sonnet-5-5"], "not approved"),
        (["gemini-4-carbon-high", "gpt-6.2-sol"], "not approved"),
        (["gpt-6.2-sol-high"], "not approved"),
        ([], "empty judge panel"),
        ("gpt-6.2-sol", "sequence"),
    ],
)
def test_openai_cli_judge_panel_fails_closed(panel: object, match: str) -> None:
    from infrastructure.sdks_mcps.drafting_model_ssot import UnapprovedJudgeModelError, assert_openai_cli_judge_panel

    with pytest.raises(UnapprovedJudgeModelError, match=match):
        assert_openai_cli_judge_panel(panel)


def test_openai_cli_judge_never_shares_the_writer_family() -> None:
    from infrastructure.sdks_mcps.drafting_model_ssot import (
        UnapprovedJudgeModelError,
        assert_openai_cli_judge_model,
        model_family,
    )

    assert model_family("gpt-5.6-terra") == "openai"
    assert model_family("claude-opus-5-5") == "anthropic"
    assert model_family("gemini-4-carbon-high") == "google"
    assert assert_openai_cli_judge_model("gpt-6.2-sol") == "gpt-6.2-sol"
    with pytest.raises(UnapprovedJudgeModelError, match="writer's family"):
        assert_openai_cli_judge_model("gpt-6.2-sol", writer_family="openai")


@pytest.mark.parametrize(
    "writer",
    ["gpt-5.6-sol", "gpt-4o", "o4-mini", "codex", "codex-cli", "Codex (gpt-6.2-sol)", "OpenAI", "chatgpt", "openai_codex"],
)
def test_openai_cli_or_gpt_written_work_is_never_graded_by_a_openai_cli_judge(writer: str) -> None:
    """Any gpt model, approved or not, and any OpenAI CLI/OpenAI author label maps to the OpenAI CLI judge's family."""
    from infrastructure.sdks_mcps.drafting_model_ssot import (
        OPENAI_CLI_JUDGE_FAMILY,
        UnapprovedJudgeModelError,
        assert_openai_cli_judge_model,
        assert_openai_cli_judge_panel,
        model_family,
    )

    assert model_family(writer) == OPENAI_CLI_JUDGE_FAMILY
    with pytest.raises(UnapprovedJudgeModelError, match="writer's family"):
        assert_openai_cli_judge_model("gpt-6.2-sol", writer_family=writer)
    with pytest.raises(UnapprovedJudgeModelError, match="writer's family"):
        assert_openai_cli_judge_panel(["gpt-6.2-sol", "gpt-6.2-sol"], writer_family=writer)


def test_strip_secret_env_drops_every_credential_name_and_keeps_only_named_exceptions() -> None:
    from infrastructure.sdks_mcps.drafting_model_ssot import is_secret_env_name, strip_secret_env

    env = {
        "HOME": "/h", "PATH": "/bin", "SSL_CERT_FILE": "/b", "SSH_AUTH_SOCK": "/s",
        "GITHUB_TOKEN": "x", "HF_TOKEN": "x", "AWS_SECRET_ACCESS_KEY": "x", "APPS_RG_ROUTE_HMAC_KEY": "x",
        "DB_PASSWORD": "x", "OPENAI_API_KEY": "x", "CLAUDE_CODE_OAUTH_TOKEN": "x",
    }
    assert strip_secret_env(env) == {"HOME": "/h", "PATH": "/bin", "SSL_CERT_FILE": "/b", "SSH_AUTH_SOCK": "/s"}
    kept = strip_secret_env(env, keep=frozenset({"CLAUDE_CODE_OAUTH_TOKEN", "OPENAI_API_KEY"}))
    assert "CLAUDE_CODE_OAUTH_TOKEN" in kept and "OPENAI_API_KEY" not in kept  # a commercial key is never kept
    assert is_secret_env_name("HF_TOKEN") and not is_secret_env_name("SSH_AUTH_SOCK") and not is_secret_env_name(3)
