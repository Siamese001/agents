"""Readiness stages import the reviewed checkout's code, not the root checkout's."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

from tools.verify_main_readiness import STAGE_SOURCE_ROOTS, stage_env


def _make_checkout(root: Path) -> Path:
    for rel in STAGE_SOURCE_ROOTS:
        (root / rel).mkdir(parents=True, exist_ok=True)
    return root


def test_stage_env_puts_reviewed_sources_first(tmp_path: Path) -> None:
    checkout = _make_checkout(tmp_path / "wt")
    env = stage_env(checkout, {"PYTHONPATH": "/root/resume_graph_engine/src"})
    parts = env["PYTHONPATH"].split(os.pathsep)
    assert parts[:3] == [str((checkout / rel).resolve()) for rel in STAGE_SOURCE_ROOTS]
    assert parts[-1] == "/root/resume_graph_engine/src"
    assert env["PYTHONDONTWRITEBYTECODE"] == "1"


def test_stage_env_does_not_duplicate_entries(tmp_path: Path) -> None:
    checkout = _make_checkout(tmp_path / "wt")
    lead = str((checkout / "resume_graph_engine/src").resolve())
    env = stage_env(checkout, {"PYTHONPATH": lead})
    assert env["PYTHONPATH"].split(os.pathsep).count(lead) == 1


def test_stage_env_skips_missing_source_roots(tmp_path: Path) -> None:
    env = stage_env(tmp_path, {})
    assert env["PYTHONPATH"].split(os.pathsep) == [str(tmp_path.resolve())]


def test_stage_child_imports_the_reviewed_package(tmp_path: Path) -> None:
    checkout = _make_checkout(tmp_path / "wt")
    pkg = checkout / "resume_graph_engine/src/apps_rg"
    pkg.mkdir(parents=True)
    (pkg / "__init__.py").write_text("WHERE = 'reviewed checkout'\n", encoding="utf-8")
    res = subprocess.run(
        [sys.executable, "-c", "import apps_rg; print(apps_rg.WHERE)"],
        shell=False,
        cwd=checkout,
        env=stage_env(checkout),
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert res.returncode == 0, res.stderr
    assert res.stdout.strip() == "reviewed checkout"
