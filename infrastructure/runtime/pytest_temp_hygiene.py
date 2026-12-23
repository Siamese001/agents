"""Release temp-folder locks left by interrupted pytest runs, so pytest's own cleanup can delete the folders.

Every run keeps its files in ``pytest-of-<user>/pytest-N`` behind a ``.lock`` holding its process id. A run that is
killed never removes that lock, and pytest then skips the folder for three days. On 12/22/2026 such folders reached
64 GB. This module deletes nothing but the stale lock; pytest removes the folder when the current run ends.
"""

from __future__ import annotations

import contextlib
import getpass
import os
import re
import stat
import tempfile
import time
from pathlib import Path

__all__ = ["release_dead_run_locks", "release_dead_run_locks_once"]

# Long enough for a child process that outlived its killed run to finish with the folder.
QUIET_SECONDS = 3 * 60 * 60
# pytest deletes released folders as the run exits, so a backlog is spread over several runs.
MAX_RELEASED_PER_RUN = 3

_RUN_FOLDER = re.compile(r"(?:pytest-\d+|garbage-[0-9a-f-]{36})")
_already_ran = False


def _process_is_gone(pid: int) -> bool:
    """True only when the operating system confirms no such process exists."""
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return True
    except (OSError, OverflowError):
        return False
    return False


def _dead_run_lock(folder: Path) -> Path | None:
    """Return the folder's lock when its run is confirmed dead, else None."""
    lock = folder / ".lock"
    try:
        if not stat.S_ISDIR(folder.lstat().st_mode) or not stat.S_ISREG(lock.lstat().st_mode):
            return None
        pid = int(lock.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return lock if pid > 0 and _process_is_gone(pid) else None


def _last_activity(folder: Path) -> float:
    """Newest change to the folder or its direct children (xdist workers write one level down)."""
    newest = folder.lstat().st_mtime
    with os.scandir(folder) as children:
        for child in children:
            newest = max(newest, child.stat(follow_symlinks=False).st_mtime)
    return newest


def release_dead_run_locks(
    root: Path, *, quiet_seconds: float = QUIET_SECONDS, limit: int = MAX_RELEASED_PER_RUN
) -> list[Path]:
    """Remove the lock of up to `limit` folders, oldest first, whose run is dead and which have gone quiet."""
    try:
        if root.is_symlink():
            return []
        folders = [entry for entry in root.iterdir() if _RUN_FOLDER.fullmatch(entry.name)]
    except OSError:
        return []
    cutoff = time.time() - quiet_seconds
    stale: list[tuple[float, Path]] = []
    for folder in folders:
        lock = _dead_run_lock(folder)
        if lock is None:
            continue
        with contextlib.suppress(OSError):  # another run may be deleting this folder right now
            last = _last_activity(folder)
            if last < cutoff:
                stale.append((last, lock))
    released: list[Path] = []
    for _, lock in sorted(stale)[:limit]:
        with contextlib.suppress(OSError):
            lock.unlink()
            released.append(lock.parent)
    return released


def release_dead_run_locks_once(config: object) -> list[Path]:
    """Conftest entry point: once per process, in the main pytest process, and only for pytest's default folder."""
    global _already_ran
    if _already_ran or hasattr(config, "workerinput") or getattr(config.option, "basetemp", None):  # type: ignore[attr-defined]
        return []
    _already_ran = True
    try:
        user = getpass.getuser()
    except (ImportError, OSError, KeyError):
        return []
    temp_root = Path(os.environ.get("PYTEST_DEBUG_TEMPROOT") or tempfile.gettempdir()).resolve()
    return release_dead_run_locks(temp_root / f"pytest-of-{user}")
