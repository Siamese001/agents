"""Zero-sprawl bytecode suppression for repository package entrypoints."""

from __future__ import annotations

import contextlib
import os
import sys
from pathlib import Path

sys.dont_write_bytecode = True
os.environ.setdefault("PYTHONDONTWRITEBYTECODE", "1")

__all__ = ["reap_bootstrap_pycache"]


def reap_bootstrap_pycache(module_file: str) -> None:
    """Disable bytecode generation and remove bootstrap `.pyc` written before module body ran."""
    sys.dont_write_bytecode = True
    os.environ.setdefault("PYTHONDONTWRITEBYTECODE", "1")
    mod_path = Path(module_file).resolve()
    pycache_dir = mod_path.parent / "__pycache__"
    if not pycache_dir.is_dir():
        return
    stem_prefix = f"{mod_path.stem}."
    with contextlib.suppress(OSError):
        for child in pycache_dir.iterdir():
            if child.is_file() and child.name.startswith(stem_prefix) and child.suffix == ".pyc":
                child.unlink()
        if not any(pycache_dir.iterdir()):
            pycache_dir.rmdir()
