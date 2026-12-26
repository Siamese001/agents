"""Unmocked regression tests for zero-sprawl bootstrap bytecode suppression."""

from __future__ import annotations

import os
from pathlib import Path
import subprocess
import sys

from infrastructure.runtime.bytecode_hygiene import reap_bootstrap_pycache
from tools.run_diff_scoped_eval_shield import PER_DOMAIN_SLA_SECONDS, WALL_BACKSTOP_SLA_MULTIPLE

_WORKTREE_ROOT = Path(__file__).resolve().parents[2]
# Hang guard for one whole shield call, taken from the shield's own policy numbers. The real budget is CPU time per
# domain, which the shield enforces itself: a domain over it makes the return code below fail.
_SHIELD_CALL_HANG_LIMIT_SECONDS = PER_DOMAIN_SLA_SECONDS * WALL_BACKSTOP_SLA_MULTIPLE


def test_reap_bootstrap_pycache_removes_only_matching_bootstrap_pyc(tmp_path: Path) -> None:
    pkg_dir = tmp_path / "sample_pkg"
    init_file = pkg_dir / "__init__.py"
    pycache = pkg_dir / "__pycache__"
    pycache.mkdir(parents=True)
    init_file.write_text("# sample\n", encoding="utf-8")
    boot_pyc = pycache / "__init__.cpython-312.pyc"
    boot_pyc.write_bytes(b"pyc")

    reap_bootstrap_pycache(str(init_file))
    assert not boot_pyc.exists()
    assert not pycache.exists()

    # Non-bootstrap .pyc files must remain untouched so planted-defect hygiene scans stay sensitive.
    pycache.mkdir(parents=True)
    boot_pyc.write_bytes(b"pyc")
    other_pyc = pycache / "worker.cpython-312.pyc"
    other_pyc.write_bytes(b"other")

    reap_bootstrap_pycache(str(init_file))
    assert not boot_pyc.exists()
    assert other_pyc.exists()
    assert pycache.is_dir()


def test_unflagged_python_cli_and_package_imports_leave_zero_pycache() -> None:
    clean_env = {k: v for k, v in os.environ.items() if k != "PYTHONDONTWRITEBYTECODE"}
    clean_env["PYTHONPATH"] = str(_WORKTREE_ROOT)

    code = (
        "import agents, apps_eval, apps_model_telemetry, apps_research, infrastructure, resume_engine, tools; "
        "from infrastructure.runtime.bytecode_hygiene import reap_bootstrap_pycache; "
        "assert reap_bootstrap_pycache is not None"
    )
    proc = subprocess.run(
        [sys.executable, "-c", code],
        cwd=_WORKTREE_ROOT,
        env=clean_env,
        capture_output=True,
        text=True,
        timeout=30,
        shell=False,
    )
    assert proc.returncode == 0, proc.stderr or proc.stdout

    shield_proc = subprocess.run(
        [
            sys.executable,
            str(_WORKTREE_ROOT / "tools" / "run_diff_scoped_eval_shield.py"),
            "--repo-root",
            str(_WORKTREE_ROOT),
            "--paths",
            "tools/__init__.py",
        ],
        cwd=_WORKTREE_ROOT,
        env=clean_env,
        capture_output=True,
        text=True,
        timeout=_SHIELD_CALL_HANG_LIMIT_SECONDS,
        shell=False,
    )
    assert shield_proc.returncode == 0, shield_proc.stderr or shield_proc.stdout

    skip_top = {".git", ".venv", "venv", "node_modules", ".worktrees"}
    leaked: list[str] = []
    for dirpath, dirnames, _ in os.walk(_WORKTREE_ROOT, followlinks=False):
        dirnames[:] = [d for d in dirnames if d not in skip_top]
        if os.path.basename(dirpath) == "__pycache__":
            leaked.append(str(Path(dirpath).relative_to(_WORKTREE_ROOT)))
    assert leaked == [], f"Unexpected __pycache__ directories created: {leaked}"
