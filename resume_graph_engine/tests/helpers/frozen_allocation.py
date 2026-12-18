"""A real frozen whole-resume allocation for tests that resolve lane proof pools.

A lane's proof pool binds only to the whole-resume allocation a full run froze; there is no
section-only fallback (an unbound lane stops with ``WholeResumeAllocationUnboundError``). A test
that resolves pools freezes one the way Phase 1 does, with the production builder and writer, and
binds it through the same environment variables Phase 1 sets.
"""

from __future__ import annotations

import atexit
import shutil
import tempfile
from pathlib import Path

import pytest

from apps_rg.runtime.c0.graph_skill_embedding_allocation import GRAPH_SKILL_EMBEDDING_ALLOWLISTS_ENV
from apps_rg.runtime.c0.resume_graph_allocation import (
    ALLOCATION_PLAN_ENV,
    ALLOCATION_USAGE_LEDGER_ENV,
    SECTION_EVIDENCE_CONTRACTS_ENV,
    SECTION_SOURCE_PLANS_ENV,
    build_whole_resume_graph_allocation,
    write_whole_resume_graph_allocation_bundle,
)

RGE_ROOT = Path(__file__).resolve().parents[2]

# The bundle files Phase 1 writes under ``<run>/modular_r4/resume_graph_allocation``.
FROZEN_ALLOCATION_FILES = (
    "resume_graph_allocation_plan.json",
    "resume_graph_usage_ledger.json",
    "section_final_graph_evidence_contracts.json",
    "c03_section_graph_plans.json",
)


def freeze_whole_resume_allocation(
    output_dir: Path,
    *,
    repo_root: Path = RGE_ROOT,
    target_role: str = "",
    jd_text: str = "",
    briefing_text: str = "",
) -> dict[str, str]:
    """Build and write a real whole-resume allocation bundle; return its file refs."""
    bundle = build_whole_resume_graph_allocation(
        repo_root=Path(repo_root),
        target_role=target_role,
        jd_text=jd_text,
        briefing_text=briefing_text,
    )
    return write_whole_resume_graph_allocation_bundle(bundle, output_dir=Path(output_dir))


_SHARED_BUNDLE: dict[str, Path] = {}


def shared_frozen_allocation_dir() -> Path:
    """One real bundle with default targeting per test process, for tests that only need a run
    that froze its allocation (built once, about four seconds; removed at interpreter exit)."""
    built = _SHARED_BUNDLE.get("dir")
    if built is None:
        scratch = Path(tempfile.mkdtemp(prefix="frozen_allocation_"))
        atexit.register(shutil.rmtree, scratch, True)
        refs = freeze_whole_resume_allocation(scratch / "resume_graph_allocation")
        built = Path(refs["allocation_plan"]).parent
        _SHARED_BUNDLE["dir"] = built
    return built


def seed_frozen_allocation(run_dir: Path, source_dir: Path | None = None) -> Path:
    """Copy a written bundle (default: the shared one) into a run directory, where Phase 1
    freezes it; return that dir."""
    source_dir = shared_frozen_allocation_dir() if source_dir is None else source_dir
    allocation_dir = Path(run_dir) / "modular_r4" / "resume_graph_allocation"
    allocation_dir.mkdir(parents=True, exist_ok=True)
    for name in FROZEN_ALLOCATION_FILES:
        shutil.copyfile(Path(source_dir) / name, allocation_dir / name)
    return allocation_dir


def bind_whole_resume_allocation(monkeypatch: pytest.MonkeyPatch, refs: dict[str, str]) -> None:
    """Bind a written bundle for the test, as Phase 1 binds it for the lanes it dispatches."""
    monkeypatch.setenv(ALLOCATION_PLAN_ENV, refs["allocation_plan"])
    monkeypatch.setenv(ALLOCATION_USAGE_LEDGER_ENV, refs["usage_ledger"])
    monkeypatch.setenv(SECTION_EVIDENCE_CONTRACTS_ENV, refs["section_final_evidence_contracts"])
    monkeypatch.setenv(SECTION_SOURCE_PLANS_ENV, refs["section_plans"])
    monkeypatch.delenv(GRAPH_SKILL_EMBEDDING_ALLOWLISTS_ENV, raising=False)


__all__ = [
    "FROZEN_ALLOCATION_FILES",
    "RGE_ROOT",
    "bind_whole_resume_allocation",
    "freeze_whole_resume_allocation",
    "seed_frozen_allocation",
    "shared_frozen_allocation_dir",
]
