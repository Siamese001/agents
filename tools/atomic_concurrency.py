"""Canonical atomic concurrency facade backed by tools._standalone_atomic_concurrency."""
from __future__ import annotations

from tools._standalone_atomic_concurrency import (
    CORE_GOVERNANCE_BUNDLE_SHA256,
    atomic_copy_file,
    atomic_write_bytes,
    atomic_write_json,
    atomic_write_text,
    default_mutex_path,
    exclusive_sentinel_lock,
    locked_read_modify_write_json,
)

__all__ = [
    "CORE_GOVERNANCE_BUNDLE_SHA256",
    "atomic_copy_file",
    "atomic_write_bytes",
    "atomic_write_json",
    "atomic_write_text",
    "default_mutex_path",
    "exclusive_sentinel_lock",
    "locked_read_modify_write_json",
]
