"""Subprocess proof that bare Python resolves this standalone checkout first."""

from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys


_SUBSYSTEM_ROOT = Path(__file__).resolve().parents[3]
_PROBE = (
    "import apps_eval, apps_research, apps_rg, json; "
    "print(json.dumps([apps_rg.__file__, apps_research.__file__, apps_eval.__file__]))"
)


def _package_files(env: dict[str, str]) -> list[Path]:
    result = subprocess.run(
        [sys.executable, "-c", _PROBE],
        cwd=_SUBSYSTEM_ROOT,
        env=env,
        capture_output=True,
        text=True,
        check=False,
        timeout=60,
    )
    assert result.returncode == 0, result.stderr
    return [Path(value).resolve() for value in json.loads(result.stdout)]


def test_bare_python_imports_the_checkout_that_owns_the_environment() -> None:
    """A linked worktree borrows the primary checkout's environment, so bare python runs that checkout."""
    owner = Path(sys.prefix).resolve().parent
    if not (owner / "resume_graph_engine" / "src").is_dir():
        owner = _SUBSYSTEM_ROOT.parent
    env = {key: value for key, value in os.environ.items() if key not in {"PYTHONPATH", "PYTHONHOME"}}
    files = _package_files(env)
    assert all(path.is_relative_to(owner) for path in files), files


def test_worktree_python_path_imports_this_checkout() -> None:
    """The path line that .worktree_env exports puts this checkout ahead of the borrowed one."""
    root = _SUBSYSTEM_ROOT.parent
    env = {key: value for key, value in os.environ.items() if key != "PYTHONHOME"}
    env["PYTHONPATH"] = os.pathsep.join([str(_SUBSYSTEM_ROOT / "src"), str(root)])
    files = _package_files(env)
    assert all(path.is_relative_to(root) for path in files), files
    assert not any(".worktrees" in path.relative_to(root).parts for path in files), files
