"""verify_main_readiness runs parallel-safe stages together and everything else strictly in order."""
from __future__ import annotations

import threading
import time
from pathlib import Path

import pytest

from tools import verify_main_readiness as vmr


def _fake_run_cmd(log: list[tuple[str, str]], fail: set[str] | None = None, delay: float = 0.15):
    state = {"active": 0, "peak": 0}
    lock = threading.Lock()

    def run_cmd(argv: list[str], cwd: Path, desc: str, timeout: int = 180, dry_run: bool = False) -> tuple[bool, str]:
        with lock:
            state["active"] += 1
            state["peak"] = max(state["peak"], state["active"])
            log.append(("start", desc))
        time.sleep(delay)
        with lock:
            state["active"] -= 1
            log.append(("end", desc))
        return desc not in (fail or set()), "out"

    return run_cmd, state


def _stages(names: list[str]) -> list[tuple[str, list[str], str, int]]:
    return [(n, ["x"], n, 30) for n in names]


def test_parallel_safe_stages_overlap_then_rest_run_sequentially(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    log: list[tuple[str, str]] = []
    run_cmd, state = _fake_run_cmd(log)
    monkeypatch.setattr(vmr, "run_cmd", run_cmd)
    monkeypatch.setattr(vmr, "PARALLEL_SAFE_STAGES", frozenset({"p1", "p2", "p3"}))
    categories: dict[str, tuple[bool, str]] = {}

    records = vmr._run_readiness_stages(_stages(["s1", "p1", "p2", "s2", "p3"]), tmp_path, categories, fail_fast=False, dry_run=False)

    assert state["peak"] == 3  # the three parallel-safe stages overlapped; sequential ones never did
    assert all(ok for ok, _ in categories.values()) and set(records) == {"s1", "s2", "p1", "p2", "p3"}
    starts = [d for kind, d in log if kind == "start"]
    assert starts[3:] == ["s1", "s2"]  # sequential tail keeps stage_defs order, after the parallel group
    last_parallel_end = max(i for i, (k, d) in enumerate(log) if k == "end" and d.startswith("p"))
    assert log.index(("start", "s1")) > last_parallel_end


def test_fail_fast_stays_strictly_sequential_and_halts(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    log: list[tuple[str, str]] = []
    run_cmd, state = _fake_run_cmd(log, fail={"p1"}, delay=0.02)
    monkeypatch.setattr(vmr, "run_cmd", run_cmd)
    monkeypatch.setattr(vmr, "PARALLEL_SAFE_STAGES", frozenset({"p1", "p2"}))
    categories: dict[str, tuple[bool, str]] = {}

    records = vmr._run_readiness_stages(_stages(["s1", "p1", "p2"]), tmp_path, categories, fail_fast=True, dry_run=False)

    assert state["peak"] == 1
    assert set(records) == {"s1", "p1"} and "p2" not in categories  # halted right after the first failure


def test_a_failure_inside_the_parallel_group_is_recorded_not_lost(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    log: list[tuple[str, str]] = []
    run_cmd, _ = _fake_run_cmd(log, fail={"p2"}, delay=0.02)
    monkeypatch.setattr(vmr, "run_cmd", run_cmd)
    monkeypatch.setattr(vmr, "PARALLEL_SAFE_STAGES", frozenset({"p1", "p2"}))
    categories: dict[str, tuple[bool, str]] = {}

    records = vmr._run_readiness_stages(_stages(["p1", "p2", "s1"]), tmp_path, categories, fail_fast=False, dry_run=False)

    assert categories["p2"][0] is False and records["p2"]["status"] == "FAIL"
    assert categories["p1"][0] is True and categories["s1"][0] is True  # later stages still ran


def test_configured_parallel_set_only_names_real_stages_and_never_stage_8() -> None:
    import re

    src = Path(vmr.__file__).read_text(encoding="utf-8")
    declared = set(re.findall(r'^\s+"(\d+\. [^"]+)",\s*\n\s+(?:\[|shield_cmd|tier1_argv)', src, flags=re.M))
    assert vmr.PARALLEL_SAFE_STAGES <= declared, vmr.PARALLEL_SAFE_STAGES - declared
    assert not any(n.startswith("8.") for n in vmr.PARALLEL_SAFE_STAGES)
