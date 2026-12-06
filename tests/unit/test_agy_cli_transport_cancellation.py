"""run_agy cancellation: a cancelled lane must not keep its agy subprocess (and CLI slot) alive.

Uses a fake ``agy`` shell script that sleeps; no CLI, no network.
"""
from __future__ import annotations

import stat
import threading
import time
from pathlib import Path

import pytest

from infrastructure.sdks_mcps import agy_cli_transport as t


@pytest.fixture
def sleepy_agy(tmp_path: Path) -> str:
    script = tmp_path / "agy"
    script.write_text("#!/bin/sh\nsleep 30\n", encoding="utf-8")
    script.chmod(script.stat().st_mode | stat.S_IXUSR)
    return str(script)


def test_run_agy_kills_subprocess_when_should_cancel_flips(sleepy_agy: str) -> None:
    cancelled = threading.Event()
    threading.Timer(0.3, cancelled.set).start()
    t0 = time.monotonic()
    with pytest.raises(t.AgyCancelledError):
        t.run_agy("hi", model="m", timeout_s=30, _resolver=lambda _b=None: sleepy_agy, should_cancel=cancelled.is_set)
    assert time.monotonic() - t0 < 5.0


def test_run_agy_refuses_dispatch_when_already_cancelled(sleepy_agy: str) -> None:
    with pytest.raises(t.AgyCancelledError, match="before dispatch"):
        t.run_agy("hi", model="m", _resolver=lambda _b=None: sleepy_agy, should_cancel=lambda: True)


def test_cancellable_path_still_enforces_timeout(sleepy_agy: str) -> None:
    t0 = time.monotonic()
    with pytest.raises(t.AgyTransportError, match="timed out"):
        t.run_agy("hi", model="m", timeout_s=1, _resolver=lambda _b=None: sleepy_agy, should_cancel=lambda: False)
    assert time.monotonic() - t0 < 5.0


def test_cancelled_error_is_not_a_quota_error() -> None:
    assert not t.is_agy_quota_error(t.AgyCancelledError("agy cancelled by caller"))
