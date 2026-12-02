"""Sovereign Agentic Platform.

Unified package and entrypoint for Resume Graph Engine and Executive Outreach Engine.
"""

from __future__ import annotations

import contextlib
import sys

sys.dont_write_bytecode = True
with contextlib.suppress(ImportError):
    from infrastructure.runtime.bytecode_hygiene import reap_bootstrap_pycache

    reap_bootstrap_pycache(__file__)
__version__ = "1.0.0"
__all__ = ["__version__"]
