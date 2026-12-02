"""apps_research — Autonomous Research Engine."""

from __future__ import annotations

import contextlib
import sys
from importlib import import_module

sys.dont_write_bytecode = True
with contextlib.suppress(ImportError):
    from infrastructure.runtime.bytecode_hygiene import reap_bootstrap_pycache

    reap_bootstrap_pycache(__file__)

__all__ = ["outputs", "reasoning", "services", "types", "integrations"]


def __getattr__(name: str):
    if name in __all__:
        return import_module(f"apps_research.{name}")
    raise AttributeError(f"module 'apps_research' has no attribute {name!r}")
