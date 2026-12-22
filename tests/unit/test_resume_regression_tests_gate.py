"""Readiness stage 14 runs the resume contract tests for resume changes and never passes on nothing."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from tools import resume_regression_tests_gate as gate
from tools.change_lane_classifier import classify_paths
from tools.verify_main_readiness import READINESS_STAGE_BUDGETS_S

REPO_ROOT = Path(__file__).resolve().parents[2]
STAGE = "14. Resume Regression Tests"


def _write(root: Path, rel: str, body: str) -> str:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(body, encoding="utf-8")
    return rel


def test_every_listed_file_exists() -> None:
    assert [rel for rel in gate.TEST_FILES if not (REPO_ROOT / rel).is_file()] == []


def test_applies_to_engine_code_its_tests_and_the_gate_only() -> None:
    assert gate.applies(["resume_graph_engine/src/apps_rg/runtime/sections/ibm_narrative_pa.py"], REPO_ROOT)
    assert gate.applies([gate.TEST_FILES[0]], REPO_ROOT)
    assert gate.applies([gate.GATE], REPO_ROOT)
    assert not gate.applies(["outreach_engine/x.py"], REPO_ROOT)
    assert not gate.applies([], REPO_ROOT)


def test_every_lane_requires_the_stage_so_a_test_only_change_cannot_skip_it() -> None:
    lanes = json.loads((REPO_ROOT / "config/governance/risk_lanes_policy.json").read_text(encoding="utf-8"))["lanes"]
    assert {lane: STAGE in spec["readiness_stages"] for lane, spec in lanes.items()} == {"0": True, "1": True, "2": True}
    assert STAGE in classify_paths([gate.TEST_FILES[0]], repo_root=REPO_ROOT)["required_readiness_stages"]


def test_the_file_list_is_checker_locked() -> None:
    assert classify_paths([gate.GATE], repo_root=REPO_ROOT)["checker_lock"] is True


def test_file_caps_fit_inside_the_stage_budget() -> None:
    waves = -(-len(gate.TEST_FILES) // gate.MAX_WORKERS)
    assert waves * gate.FILE_TIMEOUT_S < READINESS_STAGE_BUDGETS_S[STAGE]


def test_unrelated_change_runs_nothing(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    monkeypatch.setattr(gate, "changed_paths", lambda root: ["outreach_engine/x.py"])
    monkeypatch.setattr(gate, "run_file", lambda root, rel: pytest.fail("ran a test file"))
    assert gate.main(["--repo-root", str(REPO_ROOT)]) == 0
    assert "NOT_APPLICABLE" in capsys.readouterr().out


def test_real_pytest_outcomes_decide_and_nothing_collected_or_missing_fails(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    green = _write(tmp_path, "test_green.py", "def test_ok():\n    assert True\n")
    red = _write(tmp_path, "test_red.py", "def test_bad():\n    assert 'planted' == 'defect'\n")
    empty = _write(tmp_path, "test_empty.py", "VALUE = 1\n")

    monkeypatch.setattr(gate, "TEST_FILES", (green,))
    assert gate.main(["--repo-root", str(tmp_path), "--all"]) == 0

    monkeypatch.setattr(gate, "TEST_FILES", (green, red, empty, "test_gone.py"))
    capsys.readouterr()
    assert gate.main(["--repo-root", str(tmp_path), "--all"]) == 1
    out = capsys.readouterr()
    assert "1/4 files green" in out.out
    assert "planted" in out.err
    assert "FAIL test_empty.py" in out.err and "pytest exit 5" in out.err
    assert "FAIL test_gone.py" in out.err and "missing" in out.err
