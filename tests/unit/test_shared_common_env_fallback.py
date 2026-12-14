"""Hermetic tests: ``load_agent_environment`` reads only the shared workstation ``common.env``.

The shared file (``~/.config/ai_env/common.env``, else ``~/env/common.env``) is the only env file
this repo reads; repo-local ``.env`` / ``env_agents`` files are ignored. The process env wins
unless ``override``. HOME is a temp dir; no network and no real tokens are touched.
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from infrastructure import live_execution
from infrastructure.live_execution import load_agent_environment, resolve_shared_env_file

_KEYS = ("GITHUB_TOKEN", "HF_TOKEN", "EMBEDDING_DEVICE")


@pytest.fixture()
def sandbox(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Path, Path]:
    home = tmp_path / "home"
    home.mkdir()
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / ".git").mkdir()
    monkeypatch.setenv("HOME", str(home))
    for key in _KEYS:
        monkeypatch.setenv(key, "isolate")
        monkeypatch.delenv(key)
    return home, repo


def _write(path: Path, body: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(body, encoding="utf-8")
    return path


def test_shared_file_supplies_every_setting(sandbox: tuple[Path, Path]) -> None:
    home, repo = sandbox
    _write(
        home / ".config" / "ai_env" / "common.env",
        "GITHUB_TOKEN=shared-gh\nHF_TOKEN=shared-hf\nEMBEDDING_DEVICE=mps\n",
    )

    load_agent_environment(repo_root=repo)

    assert os.environ["GITHUB_TOKEN"] == "shared-gh"
    assert os.environ["HF_TOKEN"] == "shared-hf"
    assert os.environ["EMBEDDING_DEVICE"] == "mps"


def test_repo_local_env_files_are_ignored(sandbox: tuple[Path, Path]) -> None:
    home, repo = sandbox
    _write(home / ".config" / "ai_env" / "common.env", "GITHUB_TOKEN=shared-gh\n")
    _write(repo / "env_agents", "GITHUB_TOKEN=repo-gh\nEMBEDDING_DEVICE=repo\n")
    _write(repo / ".env", "HF_TOKEN=repo-hf\nEMBEDDING_DEVICE=repo\n")

    load_agent_environment(repo_root=repo)

    assert os.environ["GITHUB_TOKEN"] == "shared-gh"
    assert "HF_TOKEN" not in os.environ
    assert "EMBEDDING_DEVICE" not in os.environ


def test_process_env_wins_over_shared_file(sandbox: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch) -> None:
    home, repo = sandbox
    _write(home / ".config" / "ai_env" / "common.env", "HF_TOKEN=shared-hf\n")
    monkeypatch.setenv("HF_TOKEN", "shell-hf")

    load_agent_environment(repo_root=repo)

    assert os.environ["HF_TOKEN"] == "shell-hf"


def test_override_true_lets_shared_file_win(sandbox: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch) -> None:
    home, repo = sandbox
    _write(home / ".config" / "ai_env" / "common.env", "HF_TOKEN=shared-hf\n")
    monkeypatch.setenv("HF_TOKEN", "shell-hf")

    load_agent_environment(repo_root=repo, override=True)

    assert os.environ["HF_TOKEN"] == "shared-hf"


def test_fallback_path_used_when_central_missing(sandbox: tuple[Path, Path]) -> None:
    home, repo = sandbox
    fallback = _write(home / "env" / "common.env", "HF_TOKEN=fallback-hf\n")

    assert resolve_shared_env_file() == fallback
    load_agent_environment(repo_root=repo)
    assert os.environ["HF_TOKEN"] == "fallback-hf"


def test_central_preferred_over_fallback(sandbox: tuple[Path, Path]) -> None:
    home, _repo = sandbox
    central = _write(home / ".config" / "ai_env" / "common.env", "HF_TOKEN=central\n")
    _write(home / "env" / "common.env", "HF_TOKEN=fallback\n")

    assert resolve_shared_env_file() == central


def test_no_shared_file_is_a_noop(sandbox: tuple[Path, Path]) -> None:
    _home, repo = sandbox
    _write(repo / "env_agents", "HF_TOKEN=repo-hf\n")
    assert resolve_shared_env_file() is None
    load_agent_environment(repo_root=repo)
    assert "HF_TOKEN" not in os.environ


def test_manual_parser_path_without_dotenv(sandbox: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch) -> None:
    home, repo = sandbox
    monkeypatch.setattr(live_execution, "dotenv_values", None)
    _write(home / ".config" / "ai_env" / "common.env", "GITHUB_TOKEN=shared-gh\nHF_TOKEN=shared-hf\n")

    load_agent_environment(repo_root=repo)

    assert os.environ["GITHUB_TOKEN"] == "shared-gh"
    assert os.environ["HF_TOKEN"] == "shared-hf"
