"""Auto-synced standalone active-lease and background write-prefix boundary linters fallback."""

from __future__ import annotations

import fnmatch
import os
import time
from typing import Any, Mapping, Sequence

CORE_GOVERNANCE_LINTERS_SHA256 = "23527bed63d57237567ef76e6b0789204d8209bda9f5aeb3e9425f4e7e05c59f"

def _pid_is_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False

def check_file_lease_conflicts(
    target_paths: Sequence[str],
    active_leases: Sequence[Mapping[str, Any]],
    *,
    owner_id: str,
    now_ts: float | None = None,
) -> list[str]:
    """Interactive worktree boundary check: flag conflicts ONLY against live PID/TTL leases."""
    now = time.time() if now_ts is None else float(now_ts)
    norm_targets = [str(p).replace("\\", "/").lstrip("./") for p in target_paths if str(p).strip()]
    conflicts: list[str] = []
    for lease in active_leases:
        l_owner = str(lease.get("owner_id") or "").strip()
        if not l_owner or l_owner == owner_id:
            continue
        exp = float(lease.get("expires_at", 0.0))
        if exp > 0.0 and exp < now:
            continue
        pid = int(lease.get("pid", 0) or 0)
        if pid > 0 and not _pid_is_alive(pid):
            continue
        leased_globs = [str(g).replace("\\", "/").lstrip("./") for g in (lease.get("paths") or ()) if str(g).strip()]
        for tgt in norm_targets:
            for pat in leased_globs:
                if tgt == pat or tgt.startswith(f"{pat.rstrip('/')}/") or fnmatch.fnmatch(tgt, pat):
                    conflicts.append(f"Active lease conflict on '{tgt}' held by '{l_owner}' (pid={pid}, pattern='{pat}').")
                    break
    return conflicts

def check_background_write_prefixes(
    target_paths: Sequence[str],
    write_prefixes: Sequence[str],
) -> list[str]:
    """Background scheduled-task boundary check against coarse directory `write_prefixes` globs."""
    norm_prefixes = [str(p).replace("\\", "/").lstrip("./") for p in write_prefixes if str(p).strip()]
    if not norm_prefixes:
        return ["Background task omits required coarse write_prefixes declaration."]
    violations: list[str] = []
    for raw in target_paths:
        tgt = str(raw).replace("\\", "/").lstrip("./")
        if not tgt:
            continue
        allowed = any(
            tgt == pfx.rstrip("/")
            or tgt.startswith(f"{pfx.rstrip('/')}/")
            or fnmatch.fnmatch(tgt, pfx)
            for pfx in norm_prefixes
        )
        if not allowed:
            violations.append(f"Background write '{tgt}' outside allowed write_prefixes {norm_prefixes}.")
    return violations

def evaluate_write_boundaries(
    target_paths: Sequence[str],
    *,
    is_background_run: bool = False,
    active_leases: Sequence[Mapping[str, Any]] = (),
    owner_id: str = "interactive",
    write_prefixes: Sequence[str] = (),
    now_ts: float | None = None,
) -> list[str]:
    """Route interactive worktrees to live leases only; background runs to coarse `write_prefixes`."""
    if is_background_run:
        return check_background_write_prefixes(target_paths, write_prefixes)
    return check_file_lease_conflicts(target_paths, active_leases, owner_id=owner_id, now_ts=now_ts)
