"""Detect when the imported ``apps_rg`` code belongs to a different checkout than the caller's.

Every git worktree symlinks the main checkout's ``.venv``, whose editable-install finder hard-maps
``apps_rg`` (and the other first-party packages) to the *main* checkout. A run launched from a
worktree therefore silently executes main's code against main's runtime data unless ``PYTHONPATH``
points at the worktree. This module names that mismatch so ``doctor`` and ``run`` can fail loudly.
"""

from __future__ import annotations

import subprocess
from dataclasses import dataclass
from pathlib import Path

ALLOW_FOREIGN_CODE_ROOT_ENV = "APPS_RG_ALLOW_FOREIGN_CODE_ROOT"
WORKTREE_ENV_FILE = ".worktree_env"


@dataclass(frozen=True)
class CodeOriginMismatch:
    """The imported code's checkout differs from the checkout the command was launched in."""

    code_checkout: Path
    caller_checkout: Path

    @property
    def remediation(self) -> str:
        env_file = self.caller_checkout / WORKTREE_ENV_FILE
        if env_file.is_file():
            return f"source {env_file}  (sets PYTHONPATH to this checkout), then re-run."
        return (
            f"export PYTHONPATH={self.caller_checkout}/resume_graph_engine/src:"
            f"{self.caller_checkout}/outreach_engine/src:{self.caller_checkout}  then re-run "
            f"(or: python tools/pr_governance.py bootstrap {self.caller_checkout})."
        )

    def describe(self) -> str:
        return (
            f"apps_rg is imported from {self.code_checkout} but the command runs in "
            f"{self.caller_checkout}; the run would execute the other checkout's code and data."
        )


def git_toplevel(path: Path) -> Path | None:
    """Return the git work-tree root containing ``path`` (None outside git or on git failure)."""
    try:
        completed = subprocess.run(
            ["git", "rev-parse", "--show-toplevel"],
            cwd=path,
            check=False,
            capture_output=True,
            text=True,
            timeout=30,
            shell=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    out = completed.stdout.strip()
    return Path(out).resolve() if completed.returncode == 0 and out else None


def imported_code_checkout() -> Path | None:
    """Return the checkout root that the imported ``apps_rg`` package lives in."""
    import apps_rg

    return git_toplevel(Path(apps_rg.__file__).resolve().parent)


def detect_code_origin_mismatch(cwd: Path | None = None) -> CodeOriginMismatch | None:
    """Return a mismatch when ``cwd``'s checkout differs from the imported code's checkout.

    Returns None when either side is not inside a git checkout (nothing to compare).
    """
    caller = git_toplevel(Path(cwd) if cwd is not None else Path.cwd())
    code = imported_code_checkout()
    if caller is None or code is None or caller == code:
        return None
    return CodeOriginMismatch(code_checkout=code, caller_checkout=caller)


__all__ = [
    "ALLOW_FOREIGN_CODE_ROOT_ENV",
    "CodeOriginMismatch",
    "WORKTREE_ENV_FILE",
    "detect_code_origin_mismatch",
    "git_toplevel",
    "imported_code_checkout",
]
