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


def test_bootstrap_apps_rg_env_loads_explicit_repo_dotenv(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.delenv(APPS_RG_DOTENV_ENV_VAR, raising=False)
    (tmp_path / ".env").write_text(
        "APPS_RG_SAMPLE_SETTING=dotenv-setting\n"
        "HF_TOKEN=dotenv-hf\n",
        encoding="utf-8",
    )
    _isolate_env(monkeypatch, "APPS_RG_SAMPLE_SETTING", "HF_TOKEN")

    result = bootstrap_apps_rg_env(repo_root=tmp_path)

    assert result.dotenv_path_existed is True
    assert result.dotenv_loaded is True
    assert result.dotenv_source == "repo_root"
    assert os.environ["APPS_RG_SAMPLE_SETTING"] == "dotenv-setting"
    assert os.environ["HF_TOKEN"] == "dotenv-hf"


def test_bootstrap_never_loads_commercial_llm_keys(tmp_path: Path, monkeypatch) -> None:
    """Commercial provider keys in a .env file are skipped; other settings still load."""
    monkeypatch.delenv(APPS_RG_DOTENV_ENV_VAR, raising=False)
    monkeypatch.setattr(env_bootstrap, "_BOOTSTRAPPED_STATE", {})
    (tmp_path / ".env").write_text(
        "OPENAI_API_KEY=dotenv-openai\n"
        "ANTHROPIC_API_KEY=dotenv-anthropic\n"
        "GEMINI_API_KEY=dotenv-gemini\n"
        "APPS_RG_SAMPLE_SETTING=dotenv-setting\n",
        encoding="utf-8",
    )
    _isolate_env(monkeypatch, "OPENAI_API_KEY", "ANTHROPIC_API_KEY", "GEMINI_API_KEY", "APPS_RG_SAMPLE_SETTING")

    result = bootstrap_apps_rg_env(repo_root=tmp_path)

    assert result.dotenv_loaded is True
    assert os.environ["APPS_RG_SAMPLE_SETTING"] == "dotenv-setting"
    for key in ("OPENAI_API_KEY", "ANTHROPIC_API_KEY", "GEMINI_API_KEY"):
        assert key not in os.environ

    # The no-dotenv manual fallback parser skips them too.
    assert env_bootstrap._manual_load_env(tmp_path / ".env", override=True) is True
    for key in ("OPENAI_API_KEY", "ANTHROPIC_API_KEY", "GEMINI_API_KEY"):
        assert key not in os.environ


def test_assert_live_credentials_present_blocks_commercial_providers() -> None:
    """Only the keyless agy CLI is a live provider; keyed providers fail closed before any env read."""
    for provider in ("openai", "anthropic", "gemini", "google"):
        with pytest.raises(CommercialLLMEgressBlocked, match="FAIL_CLOSED_NO_COMMERCIAL_LLM"):
            env_bootstrap.assert_live_credentials_present(providers=(provider,), environ={})


def test_bootstrap_apps_rg_env_preserves_shell_exports(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.delenv(APPS_RG_DOTENV_ENV_VAR, raising=False)
    (tmp_path / ".env").write_text("APPS_RG_SAMPLE_SETTING=dotenv-setting\n", encoding="utf-8")
    monkeypatch.setenv("APPS_RG_SAMPLE_SETTING", "shell-setting")

    bootstrap_apps_rg_env(repo_root=tmp_path)

    assert os.environ["APPS_RG_SAMPLE_SETTING"] == "shell-setting"


def test_apps_rg_dotenv_override_wins_over_repo_root(tmp_path: Path, monkeypatch) -> None:
    """$APPS_RG_DOTENV (the cross-worktree SSOT) takes precedence over a worktree-local .env."""
    repo = tmp_path / "worktree"
    repo.mkdir()
    (repo / ".env").write_text("APPS_RG_SAMPLE_SETTING=repo-local\n", encoding="utf-8")
    ssot = tmp_path / "ssot.env"
    ssot.write_text("APPS_RG_SAMPLE_SETTING=ssot-setting\n", encoding="utf-8")
    monkeypatch.setenv(APPS_RG_DOTENV_ENV_VAR, str(ssot))
    _isolate_env(monkeypatch, "APPS_RG_SAMPLE_SETTING")

    result = bootstrap_apps_rg_env(repo_root=repo)

    assert result.dotenv_source == "env_override"
    assert result.dotenv_path == str(ssot)
    assert os.environ["APPS_RG_SAMPLE_SETTING"] == "ssot-setting"


def test_bootstrap_falls_back_to_home_ssot_when_worktree_blank(tmp_path: Path, monkeypatch) -> None:
    """A fresh worktree with no .env and no override still resolves the canonical home SSOT."""
    repo = tmp_path / "blank_worktree"
    repo.mkdir()  # no .env materialized (mirrors `git worktree add`)
    home_ssot = tmp_path / "home" / "env" / ".env"
    home_ssot.parent.mkdir(parents=True)
    home_ssot.write_text("APPS_RG_SAMPLE_SETTING=home-ssot\n", encoding="utf-8")
    monkeypatch.delenv(APPS_RG_DOTENV_ENV_VAR, raising=False)
    _isolate_env(monkeypatch, "APPS_RG_SAMPLE_SETTING")
    monkeypatch.setattr(env_bootstrap, "canonical_home_dotenv", lambda: home_ssot)

    result = bootstrap_apps_rg_env(repo_root=repo)

    assert result.dotenv_source == "home_ssot"
    assert os.environ["APPS_RG_SAMPLE_SETTING"] == "home-ssot"


def test_apps_rg_cli_bootstraps_env_before_production_runtime_guard() -> None:
    cli_path = Path(env_bootstrap.__file__).resolve().parents[1] / "__main__.py"
    src = cli_path.read_text(encoding="utf-8")

    assert src.index("bootstrap_apps_rg_env(repo_root=_repo_root)") < src.index(
        "assert_production_runtime(context=\"python -m apps_rg\", args=args)"
    )


def test_x1d_credential_resolver_bootstraps_process_env_but_never_reads_a_key(monkeypatch) -> None:
    """Judges are keyless: the resolver bootstraps the env, then returns no credential off agy."""
    monkeypatch.setenv("APPS_RG_JUDGE_TRANSPORT", "external_api")
    calls = {"count": 0}

    def _bootstrap(environ) -> None:
        calls["count"] += 1
        assert environ is os.environ
        monkeypatch.setenv("GOOGLE_API_KEY", "dotenv-google")

    monkeypatch.setattr(x1d, "bootstrap_process_env_if_needed", _bootstrap)

    key, consulted = x1d.resolve_x1d_provider_credentials("gemini_pro", os.environ)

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


def _shared_sandbox(tmp_path: Path, monkeypatch) -> tuple[Path, Path]:
    home = tmp_path / "home"
    shared = home / ".config" / "ai_env" / "common.env"
    shared.parent.mkdir(parents=True)
    shared.write_text("GITHUB_TOKEN=shared-gh\nHF_TOKEN=shared-hf\n", encoding="utf-8")
    repo = tmp_path / "repo"
    repo.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setattr("apps_rg.runtime.worktree_path_resolution.trusted_checkout_roots", lambda root: [])
    monkeypatch.setattr(env_bootstrap, "_BOOTSTRAPPED_STATE", {})
    monkeypatch.delenv(APPS_RG_DOTENV_ENV_VAR, raising=False)
    for key in ("GITHUB_TOKEN", "HF_TOKEN"):
        monkeypatch.delenv(key, raising=False)
    return shared, repo


def test_shared_common_env_fills_tokens_missing_from_env_agents(tmp_path: Path, monkeypatch) -> None:
    """Tokens only in the shared common.env resolve; repo env_agents wins on conflict."""
    shared, repo = _shared_sandbox(tmp_path, monkeypatch)
    (repo / "env_agents").write_text("GITHUB_TOKEN=repo-gh\n", encoding="utf-8")

    assert env_bootstrap.canonical_home_dotenv() == shared
    result = bootstrap_apps_rg_env(repo_root=repo)

    assert result.dotenv_source == "repo_root_agents"
    assert os.environ["GITHUB_TOKEN"] == "repo-gh"
    assert os.environ["HF_TOKEN"] == "shared-hf"


def test_shared_common_env_still_loads_after_explicit_override(tmp_path: Path, monkeypatch) -> None:
    """$APPS_RG_DOTENV stops repo candidates but the shared file still fills missing keys."""
    _shared, repo = _shared_sandbox(tmp_path, monkeypatch)
    explicit = tmp_path / "explicit.env"
    explicit.write_text("GITHUB_TOKEN=explicit-gh\n", encoding="utf-8")
    (repo / "env_agents").write_text("HF_TOKEN=repo-hf\n", encoding="utf-8")
    monkeypatch.setenv(APPS_RG_DOTENV_ENV_VAR, str(explicit))

    result = bootstrap_apps_rg_env(repo_root=repo)

    assert result.dotenv_source == "env_override"
    assert os.environ["GITHUB_TOKEN"] == "explicit-gh"
    assert os.environ["HF_TOKEN"] == "shared-hf"  # repo env_agents skipped, shared fallback used
