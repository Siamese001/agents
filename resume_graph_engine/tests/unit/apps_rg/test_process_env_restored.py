"""One test's direct writes to os.environ never reach the next test."""

from __future__ import annotations

import os

import pytest

_NAME = "AGENTS_TEST_LEAKED_SETTING"


def test_direct_write_before_monkeypatch(monkeypatch: pytest.MonkeyPatch) -> None:
    # monkeypatch records the direct write as the value to put back, which is how the setting used to leak.
    os.environ[_NAME] = "1"
    monkeypatch.setenv(_NAME, "2")
    assert os.environ[_NAME] == "2"


def test_the_next_test_does_not_see_it() -> None:
    assert _NAME not in os.environ
