"""Restore os.environ after a block, for the test suites' conftest files."""

from __future__ import annotations

import contextlib
import os
from collections.abc import Iterator


@contextlib.contextmanager
def process_env_restored() -> Iterator[None]:
    """Undo every os.environ change made inside the block.

    The runtime bootstrap writes os.environ itself, and monkeypatch only undoes its own writes, so one test's
    path enforcement used to fail an unrelated later test. Enter it before monkeypatch is set up, so it also
    catches what monkeypatch puts back.
    """
    saved = dict(os.environ)
    try:
        yield
    finally:
        for name in set(os.environ) | set(saved):
            if name == "PYTEST_CURRENT_TEST":  # pytest's own marker for the running phase
                continue
            if name not in saved:
                del os.environ[name]
            elif os.environ.get(name) != saved[name]:
                os.environ[name] = saved[name]
