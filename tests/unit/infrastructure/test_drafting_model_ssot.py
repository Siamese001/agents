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
from infrastructure.sdks_mcps import agy_cli_transport
from infrastructure.sdks_mcps.client_wrappers import create_antigravity_agent_config
from infrastructure.sdks_mcps.drafting_model_ssot import (
    APPROVED_CLAUDE_DRAFTING_MODELS,
    COMMERCIAL_LLM_KEY_NAMES,
    FAIL_CLOSED_NO_COMMERCIAL_LLM,
    HOST_DRAFTING_HANDOFF,
    UNAPPROVED_DRAFTING_MODEL,
    CommercialLLMEgressBlocked,
    UnapprovedDraftingModelError,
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
    assert APPROVED_CLAUDE_DRAFTING_MODELS == frozenset({("Haiku", "4.5"), ("Sonnet", "5.5"), ("Opus", "5.5")})


@pytest.mark.parametrize(
    ("hint", "expected"),
    [
        ("Claude Opus 5.5", "Claude Opus 5.5"),
        ("Claude Sonnet 5.5", "Claude Sonnet 5.5"),
        ("Claude Haiku 4.5", "Claude Haiku 4.5"),
        ("claude-opus-5-5", "Claude Opus 5.5"),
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
        "claude-sonnet-4-5",
        "claude-haiku-5-5",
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
    for name in ("LOCAL_OPENAI_API_KEY", "HF_TOKEN", "GITHUB_TOKEN", "AGY_CLI_BIN", "", None, 7):
        assert not is_commercial_llm_key(name)
    env = {"OPENAI_API_KEY": "x", "ANTHROPIC_API_KEY": "y", "HF_TOKEN": "z", "AGY_CLI_BIN": "/bin/agy"}
    assert strip_commercial_llm_keys(env) == {"HF_TOKEN": "z", "AGY_CLI_BIN": "/bin/agy"}


def test_agy_transport_strips_every_commercial_key() -> None:
    assert set(agy_cli_transport.KEY_ENV_VARS) == set(COMMERCIAL_LLM_KEY_NAMES)


def test_live_execution_blocks_commercial_providers_and_keeps_keyless() -> None:
    for provider in ("openai", "anthropic", "gemini", "google", "mistral", "xai"):
        with pytest.raises(CommercialLLMEgressBlocked):
            live_execution.api_key(provider, environ={"OPENAI_API_KEY": "live-looking-value"})
    assert live_execution.api_key("litert") == "keyless-local"
    fps = live_execution.require_live_pipeline(["local_openai"], environ={})
    assert fps == {"local_openai": "keyless-local"}
    with pytest.raises(CommercialLLMEgressBlocked):
        live_execution.require_live_pipeline(["anthropic"], environ={})


def test_agent_config_never_resolves_env_keys() -> None:
    cfg = create_antigravity_agent_config(environ={"GEMINI_API_KEY": "g", "GOOGLE_API_KEY": "h"})
    assert cfg.api_key is None
    with pytest.raises(CommercialLLMEgressBlocked):
        create_antigravity_agent_config(api_key="explicit-commercial-key")


def test_load_agent_environment_skips_commercial_keys(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    home = tmp_path / "home"
    home.mkdir()
    repo = tmp_path / "repo"
    (repo / ".git").mkdir(parents=True)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setattr("infrastructure.config.env_loader.get_main_repo_root", lambda root=None: repo.resolve())
    keys = ("OPENAI_API_KEY", "ANTHROPIC_API_KEY", "GOOGLE_API_KEY", "WAVE1_SAMPLE_SETTING")
    for key in keys:
        monkeypatch.setenv(key, "isolate")
        monkeypatch.delenv(key)
    (repo / "env_agents").write_text(
        "OPENAI_API_KEY=repo-openai\nWAVE1_SAMPLE_SETTING=repo-setting\n", encoding="utf-8"
    )
    shared = home / ".config" / "ai_env" / "common.env"
    shared.parent.mkdir(parents=True)
    shared.write_text("ANTHROPIC_API_KEY=shared-anthropic\nGOOGLE_API_KEY=shared-google\n", encoding="utf-8")

    live_execution.load_agent_environment(repo_root=repo)
    assert os.environ["WAVE1_SAMPLE_SETTING"] == "repo-setting"
    for key in keys[:3]:
        assert key not in os.environ

    # The fallback parser (no python-dotenv) skips them as well.
    assert live_execution._manual_parse_env_file(repo / "env_agents", override=True) is True
    assert "OPENAI_API_KEY" not in os.environ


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
_REMAINING_ENGINE_KEY_READERS = {
    # Wave 2 (apps_rg host-chat drafting): keyed drafting transports.
    "resume_graph_engine/src/apps_rg/runtime/bindings/l2_envelope_adapter.py",
    "resume_graph_engine/src/apps_rg/runtime/providers/external_provider.py",
    "resume_graph_engine/src/apps_rg/runtime/sections/ExecutiveVoiceRepairAgent.py",
    # Wave 3 (apps_rg agy-only judge routing): keyed judge credential maps.
    "resume_graph_engine/src/apps_rg/runtime/judges/bullet_pool_claude_selector.py",
    "resume_graph_engine/src/apps_rg/runtime/judges/executive_summary_x1d.py",
}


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
