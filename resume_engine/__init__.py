"""resume_engine package: single unified CLI entrypoint for the resume pipeline."""

from __future__ import annotations

import contextlib
import sys

sys.dont_write_bytecode = True
with contextlib.suppress(ImportError):
    from infrastructure.runtime.bytecode_hygiene import reap_bootstrap_pycache

    reap_bootstrap_pycache(__file__)

from resume_engine.cli import main

__all__ = ["main"]
