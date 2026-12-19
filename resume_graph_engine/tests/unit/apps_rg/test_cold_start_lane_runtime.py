"""Cold start: a fresh checkout's first run builds its shared lane runtime before using it.

A fresh worktree has no C0.3 graph SQLite (gitignored, built from the tracked ledger) and
no BGE-M3 model in memory. Phase 1 must build/verify the projection before the
whole-resume allocation reads it, and the model's first load must never race across lane
threads. Fakes stand in for the projection builder and the model libraries: no real
artifact is built and no weights are loaded.
"""

from __future__ import annotations

import sys
import threading
import time
import types
from pathlib import Path
from typing import Any

import pytest

from apps_rg.fact_inventory.skills_graph.storage import default_graph_sqlite_path
from apps_rg.l2_recipe import section_generation_service as sgs
from apps_rg.l2_recipe.modular_lane_adapter import ModularLaneTargeting
from apps_rg.prerequisites.research_brief_usability import (
    RESEARCH_BRIEF_USABILITY_RECEIPT,
    ResearchBriefUnusableError,
)
from apps_rg.l2_recipe.modular_resume_generation import (
    ModularResumeInputPackage,
    ModularResumeProfile,
)
from apps_rg.runtime import bge_embedding, bge_multi_head
from apps_rg.runtime import c03_graph_sqlite_context
from apps_rg.runtime.c0.c03_errors import C03GraphProjectionUnavailableError
from apps_rg.runtime.orchestration import lane_runtime_prewarm
from apps_rg.runtime.runtime_proof_layout import MODULAR_R4_SECTIONS_ROOT_ENV
from tests.helpers.standalone_repo_view import materialize_standalone_repo_view
from tests.helpers.research_brief import USABLE_RESEARCH_BRIEF as _RESEARCH_BRIEF




class _StopAfterAllocation(Exception):
    """Ends Phase 1 at the allocation call; the lanes after it are out of scope here."""


def _run_phase1(repo: Path, *, briefing_text: str = _RESEARCH_BRIEF) -> None:
    art = repo / "cold_start_run"
    art.mkdir(parents=True, exist_ok=True)
    sgs.SectionGenerationService.execute_phase1_lanes(
        repo=repo,
        art=art,
        modular_root=art / "modular_r4",
        run_id="pytest_cold_start",
        input_package=ModularResumeInputPackage(repo_root=repo, briefing_text=briefing_text),
        profile=ModularResumeProfile(
            phase1_invoke_real_lanes=True,
            parallel_phase1_lanes=False,
            run_phase0_synthetic_assembly=False,
            validate_rg_output_fixture=False,
        ),
        lane_targeting=ModularLaneTargeting(),
        dispatch_fn=lambda **_kw: {"exit_status": "error", "fault": "must_not_dispatch"},
    )


@pytest.fixture
def cold_repo(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    """A repository view with no graph SQLite, and the pytest guard lifted for prewarm only."""
    # Phase 1 binds the sections root in the process env before the allocation and restores
    # it after dispatch; these runs stop at the allocation, so monkeypatch owns the restore.
    monkeypatch.setenv(MODULAR_R4_SECTIONS_ROOT_ENV, str(tmp_path / "unused_sections_root"))
    monkeypatch.delenv("APPS_RG_AUGMENTED_SKILLS_GRAPH_SQLITE_PATH", raising=False)
    monkeypatch.setenv("APPS_RG_GRAPH_SKILL_EMBEDDINGS_REQUIRED", "0")
    monkeypatch.setattr(lane_runtime_prewarm, "_pytest_guard_active", lambda _bypass: False)
    repo = materialize_standalone_repo_view(tmp_path)
    assert not default_graph_sqlite_path(repo).exists()
    return repo


def test_phase1_builds_graph_sqlite_and_warms_model_before_allocation(
    cold_repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    events: list[str] = []
    sqlite_path = default_graph_sqlite_path(cold_repo)

    def _fake_ensure(repo_root: Path, db_path: Path | None = None) -> Path:
        assert Path(repo_root).resolve() == cold_repo.resolve()
        path = default_graph_sqlite_path(Path(repo_root))
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"projection")
        events.append("ensure_sqlite")
        return path

    def _fake_allocation(**_kwargs: Any) -> dict[str, Any]:
        events.append(f"allocate(sqlite_exists={sqlite_path.is_file()})")
        raise _StopAfterAllocation

    monkeypatch.setattr(c03_graph_sqlite_context, "ensure_c03_graph_sqlite", _fake_ensure)
    monkeypatch.setattr(
        lane_runtime_prewarm,
        "warm_lane_embedding_models",
        lambda **_kw: events.append("warm_models") or {"warmed": True},
    )
    monkeypatch.setattr(sgs, "build_whole_resume_graph_allocation", _fake_allocation)

    with pytest.raises(_StopAfterAllocation):
        _run_phase1(cold_repo)

    assert events == ["ensure_sqlite", "warm_models", "allocate(sqlite_exists=True)"]


def test_phase1_stops_with_the_sqlite_reason_before_allocation(
    cold_repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    allocation_calls: list[str] = []

    def _failing_ensure(_repo_root: Path, db_path: Path | None = None) -> Path:
        raise C03GraphProjectionUnavailableError("ledger projection could not be materialized")

    monkeypatch.setattr(c03_graph_sqlite_context, "ensure_c03_graph_sqlite", _failing_ensure)
    monkeypatch.setattr(
        sgs,
        "build_whole_resume_graph_allocation",
        lambda **_kw: allocation_calls.append("allocate") or {},
    )

    with pytest.raises(C03GraphProjectionUnavailableError, match="could not be materialized"):
        _run_phase1(cold_repo)
    assert allocation_calls == []


@pytest.mark.parametrize("briefing_text", ["", "# Company briefing\n## Priorities\n- tbd\n"])
def test_phase1_stops_without_a_usable_research_brief_before_allocation(
    cold_repo: Path, monkeypatch: pytest.MonkeyPatch, briefing_text: str
) -> None:
    """B4 (ADV2-6): an empty or contentless brief fails closed with a receipt; no plan is built."""
    allocation_calls: list[str] = []

    def _fake_ensure(repo_root: Path, db_path: Path | None = None) -> Path:
        path = default_graph_sqlite_path(Path(repo_root))
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"projection")
        return path

    monkeypatch.setattr(c03_graph_sqlite_context, "ensure_c03_graph_sqlite", _fake_ensure)
    monkeypatch.setattr(lane_runtime_prewarm, "warm_lane_embedding_models", lambda **_kw: {"warmed": True})
    monkeypatch.setattr(
        sgs,
        "build_whole_resume_graph_allocation",
        lambda **_kw: allocation_calls.append("allocate") or {},
    )
    with pytest.raises(ResearchBriefUnusableError, match="stops before drafting"):
        _run_phase1(cold_repo, briefing_text=briefing_text)
    assert allocation_calls == []
    receipt_path = cold_repo / "cold_start_run" / "modular_r4" / "resume_graph_allocation" / RESEARCH_BRIEF_USABILITY_RECEIPT
    assert receipt_path.is_file()
    assert '"status": "FAIL"' in receipt_path.read_text(encoding="utf-8")


def test_prewarm_never_builds_the_projection_under_pytest(monkeypatch: pytest.MonkeyPatch) -> None:
    def _must_not_run(*_a: Any, **_k: Any) -> Path:
        raise AssertionError("pytest runs must not build the real graph SQLite")

    monkeypatch.setattr(c03_graph_sqlite_context, "ensure_c03_graph_sqlite", _must_not_run)
    assert lane_runtime_prewarm.prewarm_lane_runtime() == {
        "graph_sqlite": "",
        "embedding_models": {"warmed": False, "reason": "skipped_under_pytest"},
    }


def test_warm_lane_embedding_models_loads_both_resident_models_on_the_calling_thread(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    import apps_rg.runtime.embedding_settings as emb

    loaded_on: list[tuple[str, str]] = []
    settings = types.SimpleNamespace(
        embeddings_enabled=True,
        embedding_model_resolved=True,
        embedding_model_path=str(tmp_path),
        decisive_reason="explicit local BGE resolved",
    )
    monkeypatch.setattr(emb, "resolve_apps_rg_embedding_settings", lambda **_kw: settings)
    monkeypatch.setattr(
        bge_embedding,
        "get_bge_runtime_for_settings",
        lambda s, **_kw: loaded_on.append(("sentence_transformer", threading.current_thread().name)),
    )
    monkeypatch.setattr(
        bge_multi_head,
        "warm_resident_bge_m3_backbone",
        lambda path: loaded_on.append(("backbone", threading.current_thread().name)) or Path(path),
    )

    result = lane_runtime_prewarm.warm_lane_embedding_models(bypass_pytest_guard=True)

    here = threading.current_thread().name
    assert loaded_on == [("sentence_transformer", here), ("backbone", here)]
    assert result == {"warmed": True, "model_path": str(tmp_path), "backbone_dir": str(tmp_path)}


# --------------------------------------------------------------- single-flight model loads


class _LoadTracker:
    """Counts loads and the most loads ever in flight at once, across every fake loader."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.active = 0
        self.max_active = 0
        self.loads: list[str] = []

    def run(self, label: str) -> None:
        with self._lock:
            self.active += 1
            self.max_active = max(self.max_active, self.active)
            self.loads.append(label)
        time.sleep(0.05)  # long enough for every racing thread to arrive mid-load
        with self._lock:
            self.active -= 1


def _install_fake_model_libraries(monkeypatch: pytest.MonkeyPatch, tracker: _LoadTracker) -> None:
    class _FakeModel:
        def to(self, _device: str) -> "_FakeModel":
            return self

        def eval(self) -> None:
            return None

    class _AutoTokenizer:
        @staticmethod
        def from_pretrained(path: str, **_kw: Any) -> object:
            return object()

    class _AutoModel:
        @staticmethod
        def from_pretrained(path: str, **_kw: Any) -> _FakeModel:
            tracker.run(f"backbone:{Path(path).name}")
            return _FakeModel()

    class _SentenceTransformer:
        def __init__(self, path: str, **_kw: Any) -> None:
            tracker.run(f"sentence_transformer:{Path(path).name}")

    fake_torch = types.ModuleType("torch")
    fake_torch.float16 = "float16"  # type: ignore[attr-defined]
    fake_torch.float32 = "float32"  # type: ignore[attr-defined]
    fake_torch.backends = types.SimpleNamespace(  # type: ignore[attr-defined]
        mps=types.SimpleNamespace(is_available=lambda: False)
    )
    fake_torch.cuda = types.SimpleNamespace(is_available=lambda: False)  # type: ignore[attr-defined]
    fake_transformers = types.ModuleType("transformers")
    fake_transformers.AutoModel = _AutoModel  # type: ignore[attr-defined]
    fake_transformers.AutoTokenizer = _AutoTokenizer  # type: ignore[attr-defined]
    fake_sentence_transformers = types.ModuleType("sentence_transformers")
    fake_sentence_transformers.SentenceTransformer = _SentenceTransformer  # type: ignore[attr-defined]

    monkeypatch.setitem(sys.modules, "torch", fake_torch)
    monkeypatch.setitem(sys.modules, "transformers", fake_transformers)
    monkeypatch.setitem(sys.modules, "sentence_transformers", fake_sentence_transformers)
    monkeypatch.setattr(bge_multi_head, "_NEURAL_BACKBONE_CACHE", {})
    for name in ("HF_HUB_OFFLINE", "TRANSFORMERS_OFFLINE", "HF_DATASETS_OFFLINE"):
        monkeypatch.setenv(name, "1")


def _run_together(targets: list[Any]) -> list[Any]:
    barrier = threading.Barrier(len(targets))
    results: list[Any] = [None] * len(targets)
    errors: list[BaseException] = []

    def _worker(index: int, target: Any) -> None:
        barrier.wait()
        try:
            results[index] = target()
        except Exception as exc:  # guardian: allow-broad-exception -- worker failures are re-raised on the main thread below
            errors.append(exc)

    threads = [
        threading.Thread(target=_worker, args=(i, target), name=f"lane-{i}")
        for i, target in enumerate(targets)
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=30)
    if errors:
        raise errors[0]
    return results


def test_concurrent_backbone_loads_from_lane_threads_load_once(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    tracker = _LoadTracker()
    _install_fake_model_libraries(monkeypatch, tracker)
    model_dir = tmp_path / "bge-m3"
    model_dir.mkdir()

    bundles = _run_together(
        [lambda: bge_multi_head._get_resident_bge_m3_backbone(model_dir) for _ in range(8)]
    )

    assert tracker.loads == ["backbone:bge-m3"]
    assert tracker.max_active == 1
    assert all(bundle is bundles[0] for bundle in bundles)


def test_backbone_and_sentence_transformer_loads_never_overlap(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    tracker = _LoadTracker()
    _install_fake_model_libraries(monkeypatch, tracker)
    targets: list[Any] = []
    for i in range(4):
        backbone_dir = tmp_path / f"backbone_{i}"
        backbone_dir.mkdir()
        targets.append(lambda d=backbone_dir: bge_multi_head._get_resident_bge_m3_backbone(d))
        key = bge_embedding.BgeRuntimeKey(
            model_path=str(tmp_path / f"st_{i}"),
            device="cpu",
            dtype=bge_embedding.DEFAULT_DTYPE,
            backend=bge_embedding.DEFAULT_BACKEND,
        )
        targets.append(lambda k=key: bge_embedding.load_local_bge_model(k))

    _run_together(targets)

    assert len(tracker.loads) == 8
    assert tracker.max_active == 1
