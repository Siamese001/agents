"""Root conftest ensuring repo root, apps_rg, outreach_engine, and test helpers are discoverable."""

from __future__ import annotations

import contextlib
import os
import sys
from collections.abc import Iterator
from pathlib import Path

import pytest

sys.dont_write_bytecode = True

_REPO_ROOT = Path(__file__).resolve().parent
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

with contextlib.suppress(ImportError):
    from infrastructure.runtime.bytecode_hygiene import reap_bootstrap_pycache

    reap_bootstrap_pycache(__file__)


def pytest_configure(config: object) -> None:
    """R-TRIAGE: make SIGUSR1 (sent by `run_bounded` on expiry) dump every thread stack to the real stderr.

    Global fd capture is already active here, so the handler gets a dup of the uncaptured stderr; a dump
    written into pytest's capture file would be lost when the parent kills the process group.
    """
    with contextlib.suppress(Exception):
        import faulthandler
        import os
        import signal

        sig = getattr(signal, "SIGUSR1", None)
        if sig is None:
            return
        capman = config.pluginmanager.getplugin("capturemanager")  # type: ignore[attr-defined]
        if capman is not None:
            capman.suspend_global_capture(in_=False)
        try:
            real_err = os.fdopen(os.dup(2), "w", buffering=1)
        finally:
            if capman is not None:
                capman.resume_global_capture()
        _STACK_DUMP_STREAMS.append(real_err)  # faulthandler needs the file object kept alive
        faulthandler.register(sig, file=real_err, all_threads=True, chain=False)


_STACK_DUMP_STREAMS: list[object] = []


def pytest_sessionstart(session: pytest.Session) -> None:
    """Let pytest's own cleanup delete the temp folders of earlier runs that were killed partway."""
    from infrastructure.runtime.pytest_temp_hygiene import release_dead_run_locks_once

    release_dead_run_locks_once(session.config)


def _synthetic_openai_cli_home(root: Path) -> Path:
    """A CLI home holding a synthetic sign-in file on an allowed enterprise account (no real token)."""
    import base64
    import json

    def _b64(obj: dict) -> str:
        return base64.urlsafe_b64encode(json.dumps(obj).encode("utf-8")).decode("ascii").rstrip("=")

    claims = {"email": "judge@slalom.com", "https://api.openai.com/auth": {"chatgpt_plan_type": "enterprise"}}
    token = f"{_b64({'alg': 'none'})}.{_b64(claims)}.synthetic-signature"
    home = root / "openai_cli_home"
    home.mkdir(parents=True, exist_ok=True)
    (home / "auth.json").write_text(json.dumps({"tokens": {"id_token": token}}), encoding="utf-8")
    return home


@pytest.fixture(scope="session")
def _openai_cli_home_for_tests(tmp_path_factory: pytest.TempPathFactory) -> Path:
    return _synthetic_openai_cli_home(tmp_path_factory.mktemp("openai_cli_sign_in"))


@pytest.fixture(autouse=True)
def _process_env_restored() -> Iterator[None]:
    """Give every test the environment the last one started with; first in, so last out."""
    from infrastructure.runtime.process_env_isolation import process_env_restored

    with process_env_restored():
        yield


@pytest.fixture(autouse=True)
def _never_read_the_real_openai_cli_sign_in(
    _process_env_restored: None, monkeypatch: pytest.MonkeyPatch, _openai_cli_home_for_tests: Path
) -> None:
    """Point the judge sign-in gate (and any CLI child) at a synthetic CLI home, never the operator's real one.

    Tests of the gate set CODEX_HOME to their own synthetic homes.
    """
    monkeypatch.setenv("CODEX_HOME", str(_openai_cli_home_for_tests))


@pytest.fixture(scope="session", autouse=True)
def _never_write_the_checkouts_vector_store(tmp_path_factory: pytest.TempPathFactory) -> Iterator[Path]:
    """Real section runs stage facts in the default vector store; give the session its own."""
    from infrastructure.runtime.vector_cache_isolation import isolated_vector_cache

    root = tmp_path_factory.mktemp("vector_cache")
    with isolated_vector_cache(os.environ, root):
        yield root


@pytest.fixture(autouse=True)
def _forget_the_store_path_a_test_run_exported(_never_write_the_checkouts_vector_store: Path) -> Iterator[None]:
    """The runtime exports CHROMA_PERSIST_DIR into its own process; do not carry that into the next test."""
    from infrastructure.runtime.vector_cache_isolation import isolated_vector_cache

    with isolated_vector_cache(os.environ, _never_write_the_checkouts_vector_store):
        yield


def pytest_sessionfinish(session: object, exitstatus: int) -> None:
    """Ensure pytest assertion-rewritten root conftest bytecode does not pollute repo root."""
    with contextlib.suppress(ImportError):
        from infrastructure.runtime.bytecode_hygiene import reap_bootstrap_pycache

        reap_bootstrap_pycache(__file__)

_RG_SRC = _REPO_ROOT / "resume_graph_engine" / "src"
if str(_RG_SRC) not in sys.path:
    sys.path.insert(0, str(_RG_SRC))

_OE_SRC = _REPO_ROOT / "outreach_engine" / "src"
if str(_OE_SRC) not in sys.path:
    sys.path.insert(0, str(_OE_SRC))

_RG_TESTS = str(_REPO_ROOT / "resume_graph_engine" / "tests")
try:
    import tests
    if hasattr(tests, "__path__") and _RG_TESTS not in tests.__path__:
        tests.__path__.append(_RG_TESTS)
except ImportError:
    pass
