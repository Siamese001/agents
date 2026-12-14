"""Root conftest ensuring repo root, apps_rg, outreach_engine, and test helpers are discoverable."""

from __future__ import annotations

import contextlib
import sys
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


@pytest.fixture(autouse=True)
def _no_host_agy_account_pool(monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep tests off the agy builds installed on this machine: the agy account pool holds only the binary
    a test resolves itself (tests of the pool set AGY_ACCOUNT_BINS to their own fake builds)."""
    monkeypatch.setenv("AGY_ACCOUNT_BINS", "")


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
