"""apps_rg environment bootstrap behavior."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from apps_rg.runtime.env_bootstrap import (
    APPS_RG_DOTENV_ENV_VAR,
    bootstrap_apps_rg_env,
)
import apps_rg.runtime.env_bootstrap as env_bootstrap
import apps_rg.runtime.judges.executive_summary_x1d as x1d
from infrastructure.sdks_mcps.drafting_model_ssot import CommercialLLMEgressBlocked


def _isolate_env(monkeypatch, *keys: str) -> None:
    """Unset ``keys`` and restore their original state at teardown (bootstrap writes os.environ directly)."""
    for key in keys:
        monkeypatch.setenv(key, "isolate")
        monkeypatch.delenv(key)


def _sandbox(tmp_path: Path, monkeypatch, shared_body: str | None, *keys: str) -> tuple[Path, Path]:
    """HOME and repo under ``tmp_path``; ``shared_body`` (when given) becomes the shared common.env."""
    home = tmp_path / "home"
    shared = home / ".config" / "ai_env" / "common.env"
    shared.parent.mkdir(parents=True)
    if shared_body is not None:
        shared.write_text(shared_body, encoding="utf-8")
    repo = tmp_path / "repo"
    repo.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setattr(env_bootstrap, "_BOOTSTRAPPED_STATE", {})
    monkeypatch.delenv(APPS_RG_DOTENV_ENV_VAR, raising=False)
    _isolate_env(monkeypatch, *keys)
    return shared, repo


def test_bootstrap_loads_shared_common_env(tmp_path: Path, monkeypatch) -> None:
    shared, repo = _sandbox(
        tmp_path, monkeypatch, "APPS_RG_SAMPLE_SETTING=shared-setting\nHF_TOKEN=shared-hf\n",
        "APPS_RG_SAMPLE_SETTING", "HF_TOKEN",
    )

    result = bootstrap_apps_rg_env(repo_root=repo)

    assert result.dotenv_path == str(shared)
    assert result.dotenv_path_existed is True
    assert result.dotenv_loaded is True
    assert result.dotenv_source == "home_ssot"
    assert os.environ["APPS_RG_SAMPLE_SETTING"] == "shared-setting"
    assert os.environ["HF_TOKEN"] == "shared-hf"


def test_bootstrap_ignores_repo_local_env_files(tmp_path: Path, monkeypatch) -> None:
    """Repo ``.env`` / ``env_agents`` are retired: only the shared common.env is read."""
    _shared, repo = _sandbox(
        tmp_path, monkeypatch, "GITHUB_TOKEN=shared-gh\n", "GITHUB_TOKEN", "APPS_RG_SAMPLE_SETTING"
    )
    (repo / ".env").write_text("GITHUB_TOKEN=repo-dotenv\nAPPS_RG_SAMPLE_SETTING=repo\n", encoding="utf-8")
    (repo / "env_agents").write_text("GITHUB_TOKEN=repo-agents\nAPPS_RG_SAMPLE_SETTING=repo\n", encoding="utf-8")
    (tmp_path / "env_agents").write_text("APPS_RG_SAMPLE_SETTING=parent\n", encoding="utf-8")

    result = bootstrap_apps_rg_env(repo_root=repo)

    assert result.dotenv_source == "home_ssot"
    assert os.environ["GITHUB_TOKEN"] == "shared-gh"
    assert "APPS_RG_SAMPLE_SETTING" not in os.environ


def test_bootstrap_never_loads_commercial_llm_keys(tmp_path: Path, monkeypatch) -> None:
    """Commercial provider keys in the shared file are skipped; other settings still load."""
    shared, repo = _sandbox(
        tmp_path,
        monkeypatch,
        "OPENAI_API_KEY=shared-openai\n"
        "ANTHROPIC_API_KEY=shared-anthropic\n"
        "GEMINI_API_KEY=shared-gemini\n"
        "APPS_RG_SAMPLE_SETTING=shared-setting\n",
        "OPENAI_API_KEY", "ANTHROPIC_API_KEY", "GEMINI_API_KEY", "APPS_RG_SAMPLE_SETTING",
    )

    result = bootstrap_apps_rg_env(repo_root=repo)

    assert result.dotenv_loaded is True
    assert os.environ["APPS_RG_SAMPLE_SETTING"] == "shared-setting"
    for key in ("OPENAI_API_KEY", "ANTHROPIC_API_KEY", "GEMINI_API_KEY"):
        assert key not in os.environ

    # The no-dotenv manual fallback parser skips them too.
    assert env_bootstrap._manual_load_env(shared, override=True) is True
    for key in ("OPENAI_API_KEY", "ANTHROPIC_API_KEY", "GEMINI_API_KEY"):
        assert key not in os.environ


def test_assert_live_credentials_present_blocks_commercial_providers() -> None:
    """Only the keyless OpenAI CLI (``ide_cli``) is a live provider; keyed providers and retired CLIs fail closed."""
    for provider in ("openai", "anthropic", "gemini", "google", "agy", "antigravity_ide"):
        with pytest.raises(CommercialLLMEgressBlocked, match="FAIL_CLOSED_NO_COMMERCIAL_LLM"):
            env_bootstrap.assert_live_credentials_present(providers=(provider,), environ={})


def test_bootstrap_apps_rg_env_preserves_shell_exports(tmp_path: Path, monkeypatch) -> None:
    _shared, repo = _sandbox(tmp_path, monkeypatch, "APPS_RG_SAMPLE_SETTING=shared-setting\n")
    monkeypatch.setenv("APPS_RG_SAMPLE_SETTING", "shell-setting")

    bootstrap_apps_rg_env(repo_root=repo)

    assert os.environ["APPS_RG_SAMPLE_SETTING"] == "shell-setting"


def test_apps_rg_dotenv_override_wins_over_shared_file(tmp_path: Path, monkeypatch) -> None:
    """$APPS_RG_DOTENV wins; the shared common.env still fills keys the override left unset."""
    _shared, repo = _sandbox(
        tmp_path, monkeypatch, "GITHUB_TOKEN=shared-gh\nHF_TOKEN=shared-hf\n", "GITHUB_TOKEN", "HF_TOKEN"
    )
    explicit = tmp_path / "explicit.env"
    explicit.write_text("GITHUB_TOKEN=explicit-gh\n", encoding="utf-8")
    monkeypatch.setenv(APPS_RG_DOTENV_ENV_VAR, str(explicit))

    result = bootstrap_apps_rg_env(repo_root=repo)

    assert result.dotenv_source == "env_override"
    assert result.dotenv_path == str(explicit)
    assert os.environ["GITHUB_TOKEN"] == "explicit-gh"
    assert os.environ["HF_TOKEN"] == "shared-hf"


def test_canonical_home_dotenv_prefers_central_then_fallback(tmp_path: Path, monkeypatch) -> None:
    shared, _repo = _sandbox(tmp_path, monkeypatch, None)
    fallback = tmp_path / "home" / "env" / "common.env"

    # Neither exists: report the central path (never a repo or ``~/env/.env`` file).
    assert env_bootstrap.canonical_home_dotenv() == shared
    fallback.parent.mkdir(parents=True)
    fallback.write_text("HF_TOKEN=fallback\n", encoding="utf-8")
    assert env_bootstrap.canonical_home_dotenv() == fallback
    shared.write_text("HF_TOKEN=central\n", encoding="utf-8")
    assert env_bootstrap.canonical_home_dotenv() == shared


def test_bootstrap_without_shared_file_loads_nothing(tmp_path: Path, monkeypatch) -> None:
    shared, repo = _sandbox(tmp_path, monkeypatch, None, "APPS_RG_SAMPLE_SETTING")
    (repo / ".env").write_text("APPS_RG_SAMPLE_SETTING=repo\n", encoding="utf-8")

    result = bootstrap_apps_rg_env(repo_root=repo)

    assert result.dotenv_source == "none"
    assert result.dotenv_path_existed is False
    assert result.dotenv_path == str(shared)
    assert "APPS_RG_SAMPLE_SETTING" not in os.environ


def test_apps_rg_cli_bootstraps_env_before_production_runtime_guard() -> None:
    """``python -m apps_rg`` delegates to ``resume_engine.cli``, which bootstraps before the guard."""
    cli_path = Path(env_bootstrap.__file__).resolve().parents[4] / "resume_engine" / "cli.py"
    src = cli_path.read_text(encoding="utf-8")

    assert src.index("bootstrap_apps_rg_env()") < src.index("assert_production_runtime(context=prog, args=args)")


def test_x1d_credential_resolver_bootstraps_process_env_but_never_reads_a_key(monkeypatch) -> None:
    """Judges are keyless: the resolver bootstraps the env, then returns no credential off agy."""
    monkeypatch.setenv("APPS_RG_JUDGE_TRANSPORT", "external_api")
    calls = {"count": 0}

    def _bootstrap(environ) -> None:
        calls["count"] += 1
        assert environ is os.environ
        monkeypatch.setenv("GOOGLE_API_KEY", "dotenv-google")

    monkeypatch.setattr(x1d, "bootstrap_process_env_if_needed", _bootstrap)

    key, consulted = x1d.resolve_x1d_provider_credentials("slot1_judge", os.environ)

    assert calls["count"] == 1
    assert key == ""
    assert consulted and consulted[0].startswith("FAIL_CLOSED_NO_COMMERCIAL_LLM")
    assert "dotenv-google" not in " ".join(consulted)


def test_x1d_credential_resolver_returns_agy_session_marker_under_ide_cli(monkeypatch) -> None:
    from apps_rg.runtime.judges import x1d_ide_cli

    monkeypatch.setenv("OPENAI_API_KEY", "process-openai")
    monkeypatch.setattr(x1d_ide_cli, "ide_cli_unavailable_reason", lambda environ=None: "")

    key, consulted = x1d.resolve_x1d_provider_credentials("openai_chatgpt", {"APPS_RG_JUDGE_TRANSPORT": "ide_cli"})

    assert key == x1d_ide_cli.IDE_CLI_SESSION_MARKER
    assert consulted == ["ide_cli"]
