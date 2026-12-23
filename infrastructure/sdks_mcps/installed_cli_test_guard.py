"""Under pytest, a model CLI installed on this machine is never started.

Two CLIs carry the operator's own sign-in: the OpenAI CLI that judges (a ChatGPT sign-in) and the Claude CLI
that drafts (a Claude subscription sign-in). Starting either from a test is a live model call (or a live account
probe) billed to that account. Tests drive the transports with fake CLIs (a script in a temporary folder, named
by ``openai_cli_bin=`` / ``OPENAI_CLI_BIN`` or ``claude_bin=`` / ``CLAUDE_CLI_BIN``); those keep working. Only a
binary whose real path is an installed CLI is refused, before any process starts, with an error that names the
test and the binary.

"Under pytest" is ``PYTEST_CURRENT_TEST`` in the environment: pytest sets it while a test runs, and a process a
test launches inherits it, so a CLI command a test runs is covered too.
"""

from __future__ import annotations

import os
import shutil
from pathlib import Path

try:  # POSIX: the account's home even when a test points HOME at a temporary folder
    import pwd
except ImportError:  # pragma: no cover - this repository runs on macOS
    pwd = None  # type: ignore[assignment]

PYTEST_ENV_VAR = "PYTEST_CURRENT_TEST"


def account_home() -> Path:
    """The signed-in account's home folder, from the user database rather than ``HOME``."""
    if pwd is not None:
        try:
            return Path(pwd.getpwuid(os.getuid()).pw_dir)
        except KeyError:  # guardian: allow-silent-swallow -- no user-database entry falls back to HOME below
            pass
    return Path.home()


def path_lookup_at_import(name: str) -> str:
    """``shutil.which(name)`` as the process started: a fake a test later puts on ``PATH`` is not "installed"."""
    return shutil.which(name) or ""


def installed_realpaths(candidates: tuple[str, ...]) -> frozenset[str]:
    """Real paths of the candidates that exist (symlinks to versioned releases resolve to the release)."""
    found: set[str] = set()
    for cand in candidates:
        if cand and os.path.exists(cand):
            found.add(os.path.realpath(cand))
    return frozenset(found)


def running_under_pytest() -> bool:
    return bool(os.environ.get(PYTEST_ENV_VAR))


def _binary_realpath(binary: str | os.PathLike[str]) -> str:
    text = os.fspath(binary)
    if text and os.sep not in text:
        text = shutil.which(text) or text  # a bare name runs whatever PATH finds
    return os.path.realpath(text) if text else ""


def installed_cli_refusal(binary: str | os.PathLike[str] | None, *, cli: str, installed: frozenset[str]) -> str:
    """Why ``binary`` must not start (empty when it may): it is an installed ``cli`` and a test is running."""
    if not binary or not running_under_pytest():
        return ""
    real = _binary_realpath(binary)
    if real not in installed:
        return ""
    test = os.environ.get(PYTEST_ENV_VAR, "").split(" (")[0]
    return (
        f"refused to start the installed {cli} under pytest ({os.fspath(binary)} -> {real}) in {test}: "
        f"it is signed in to a real account, so this would be a live call; give the test a fake {cli} "
        "binary or stub the transport"
    )
