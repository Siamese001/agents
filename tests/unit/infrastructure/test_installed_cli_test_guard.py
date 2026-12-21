"""Under pytest the model CLI transports never start a CLI installed on this machine.

The installed OpenAI CLI (judging) and Claude CLI (drafting) carry the operator's real sign-ins, so a test that
reached one made a live call: outreach and research tests that run the research pipeline reached the installed
Claude CLI. Each test below builds a fake CLI in a temporary folder and marks its real path as "installed"; any
process start is a failure.
"""

from __future__ import annotations

import os
import stat
import subprocess
from pathlib import Path

import pytest

from infrastructure.sdks_mcps import host_cli_drafting_transport as hc
from infrastructure.sdks_mcps import installed_cli_test_guard as guard
from infrastructure.sdks_mcps import openai_cli_transport as cx
from infrastructure.sdks_mcps.drafting_model_ssot import (
    APPROVED_DRAFTING_MODEL_LABELS,
    APPROVED_OPENAI_CLI_JUDGE_MODELS,
)

BANNER = "codex-cli 0.177.3"
REFUSED = "refused to start the installed OpenAI CLI under pytest"
CLAUDE_BANNER = "9.9.9 (Claude Code)"
CLAUDE_REFUSED = "refused to start the installed Claude CLI under pytest"


def _script(path: Path, body: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("#!/bin/sh\n" + body, encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    return path


def _no_process_may_start(monkeypatch: pytest.MonkeyPatch) -> None:
    def _forbidden(*args, **_kwargs):
        raise AssertionError(f"a process was started: {args[0] if args else '?'}")

    monkeypatch.setattr(subprocess, "run", _forbidden)
    monkeypatch.setattr(subprocess, "Popen", _forbidden)


@pytest.fixture
def installed_cli(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A stand-in for an installed OpenAI CLI: its real path is in the installed set."""
    build = _script(tmp_path / "installed" / "codex", f"echo '{BANNER}'\n")
    monkeypatch.setattr(cx, "installed_openai_cli_realpaths", lambda: frozenset({os.path.realpath(build)}))
    cx._version_banner.cache_clear()
    yield build
    cx._version_banner.cache_clear()


def test_resolution_refuses_an_installed_cli_without_starting_it(installed_cli, monkeypatch) -> None:
    _no_process_may_start(monkeypatch)
    with pytest.raises(cx.OpenAICliUnavailable, match=REFUSED):
        cx.resolve_openai_cli_bin(installed_cli)
    ready, reason = cx.openai_cli_ready(installed_cli)
    assert ready is False and REFUSED in reason
    assert "test_resolution_refuses_an_installed_cli" in reason
    returncode, banner = cx._version_banner(str(installed_cli))
    assert returncode == -1 and REFUSED in banner


def test_a_call_refuses_an_installed_cli_even_past_the_resolver(installed_cli, monkeypatch) -> None:
    _no_process_may_start(monkeypatch)
    model = sorted(APPROVED_OPENAI_CLI_JUDGE_MODELS)[0]
    with pytest.raises(cx.OpenAICliUnavailable, match=REFUSED):
        cx.run_openai_cli("ping", model, openai_cli_bin=installed_cli, _resolver=str)


def test_a_fake_cli_still_resolves(installed_cli, tmp_path) -> None:
    fake = _script(tmp_path / "fake" / "codex", f"echo '{BANNER}'\n")
    assert cx.resolve_openai_cli_bin(fake) == os.path.realpath(fake)


def test_a_wrapper_that_execs_an_installed_cli_is_refused(installed_cli, tmp_path, monkeypatch) -> None:
    """The ChatGPT app's wrapper shape resolves to the installed executable, which is then refused."""
    bin_dir = tmp_path / "wrapper" / "bin"
    rel = os.path.relpath(installed_cli, bin_dir)
    wrapper = _script(bin_dir / "codex", f'bin_dir="$(dirname "$0")"\nexec "$bin_dir/{rel}" "$@"\n')
    assert cx.resolve_openai_cli_executable(wrapper) == os.path.realpath(installed_cli)
    _no_process_may_start(monkeypatch)
    with pytest.raises(cx.OpenAICliUnavailable, match=REFUSED):
        cx.resolve_openai_cli_bin(wrapper)


def test_a_bare_name_is_matched_through_path(tmp_path, monkeypatch) -> None:
    build = _script(tmp_path / "codex", f"echo '{BANNER}'\n")
    monkeypatch.setenv("PATH", f"{tmp_path}{os.pathsep}{os.environ.get('PATH', '')}")
    installed = frozenset({os.path.realpath(build)})
    assert REFUSED in guard.installed_cli_refusal("codex", cli="OpenAI CLI", installed=installed)


def test_a_symlink_to_an_installed_cli_is_refused(installed_cli, tmp_path, monkeypatch) -> None:
    link = tmp_path / "links" / "codex"
    link.parent.mkdir()
    link.symlink_to(installed_cli)
    _no_process_may_start(monkeypatch)
    assert cx.openai_cli_ready(link)[0] is False


def test_outside_a_test_nothing_is_refused(installed_cli, monkeypatch) -> None:
    monkeypatch.delenv(guard.PYTEST_ENV_VAR)
    installed = frozenset({os.path.realpath(installed_cli)})
    assert guard.installed_cli_refusal(installed_cli, cli="OpenAI CLI", installed=installed) == ""


def test_the_installed_set_covers_this_machine_and_ignores_a_moved_home(tmp_path, monkeypatch) -> None:
    real_home = guard.account_home()
    monkeypatch.setenv("HOME", str(tmp_path))
    assert guard.account_home() == real_home
    installed = cx.installed_openai_cli_realpaths()
    for build in (Path(cx._CHATGPT_APP_OPENAI_CLI_BIN_AT_IMPORT), real_home / ".local" / "bin" / "codex"):
        if build.exists():
            assert os.path.realpath(build) in installed
            assert cx.resolve_openai_cli_executable(build) in installed


@pytest.fixture
def installed_claude(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A stand-in for an installed Claude CLI: its real path is in the installed set."""
    build = _script(tmp_path / "installed" / "claude", f"echo '{CLAUDE_BANNER}'\n")
    monkeypatch.setattr(hc, "installed_claude_cli_realpaths", lambda: frozenset({os.path.realpath(build)}))
    hc._version_banner.cache_clear()
    yield build
    hc._version_banner.cache_clear()


def test_claude_resolution_refuses_an_installed_cli_without_starting_it(installed_claude, monkeypatch) -> None:
    _no_process_may_start(monkeypatch)
    with pytest.raises(hc.ClaudeCliUnavailable, match=CLAUDE_REFUSED):
        hc.resolve_claude_bin(installed_claude)
    ready, reason = hc.claude_cli_ready(installed_claude)
    assert ready is False and CLAUDE_REFUSED in reason
    assert "test_claude_resolution_refuses_an_installed_cli" in reason


def test_a_claude_draft_refuses_an_installed_cli_even_past_the_resolver(installed_claude, monkeypatch) -> None:
    _no_process_may_start(monkeypatch)
    model = APPROVED_DRAFTING_MODEL_LABELS[0]
    with pytest.raises(hc.ClaudeCliUnavailable, match=CLAUDE_REFUSED):
        hc.run_claude("ping", model=model, claude_bin=installed_claude, _resolver=str)


def test_a_fake_claude_still_resolves(installed_claude, tmp_path) -> None:
    fake = _script(tmp_path / "fake" / "claude", f"echo '{CLAUDE_BANNER}'\n")
    assert hc.resolve_claude_bin(fake) == str(fake)


def test_the_installed_claude_set_covers_this_machine(tmp_path, monkeypatch) -> None:
    real_home = guard.account_home()
    monkeypatch.setenv("HOME", str(tmp_path))
    installed = hc.installed_claude_cli_realpaths()
    for build in (real_home / ".local" / "bin" / "claude", *map(Path, hc._DESKTOP_BUNDLES_AT_IMPORT)):
        if build.exists():
            assert os.path.realpath(build) in installed
