"""The testing gaps auditor must explain a non-zero exit and name every uncovered module."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from tools.testing_gaps_auditor import main, render_text_report, run_testing_gaps_audit


def _fixture_repo(root: Path) -> Path:
    """Smallest repo where all six pillars pass and two production modules have no test."""
    files = {
        "agents/covered.py": "def compute_answer(x: int) -> int:\n    return x + 1\n",
        "agents/untested_sub.py": "def orphan_helper(v: int) -> int:\n    return v * 2\n",
        "agents/another_untested.py": "def second_orphan(v: int) -> int:\n    return v * 3\n",
        "tests/unit/test_impl.py": (
            "from agents.covered import compute_answer\n\n\n"
            "def test_compute_answer() -> None:\n    assert compute_answer(4) == 5\n"
        ),
    }
    for rel, text in files.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    return root


def test_backlog_exit_code_matches_printed_verdict_and_lists_modules(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    repo = _fixture_repo(tmp_path)

    rc = main(["--repo-root", str(repo), "--include-uncovered-backlog"])
    out = capsys.readouterr().out

    assert rc == 1
    assert "6/6 pillars passing" in out, "fixture must reproduce the all-pillars-pass case"
    assert "[BACKLOG_ACTION_REQUIRED]" in out
    assert "Verdict: NOT CLEAN (exit code 1)" in out
    assert "Failing condition: uncovered-module backlog is 2" in out
    assert "--include-uncovered-backlog requires 0" in out
    assert "    - agents/another_untested.py" in out
    assert "    - agents/untested_sub.py" in out
    assert "agents/covered.py" not in out


def test_report_names_every_uncovered_module_and_failing_condition(tmp_path: Path) -> None:
    rep = run_testing_gaps_audit(_fixture_repo(tmp_path), include_uncovered_backlog=True)

    assert rep["is_clean"] is False
    assert rep["status"] == "BACKLOG_ACTION_REQUIRED"
    backlog = rep["uncovered_backlog"]
    assert backlog["blocks_exit_code"] is True
    assert backlog["uncovered_modules"] == ["agents/another_untested.py", "agents/untested_sub.py"]
    assert backlog["uncovered_modules_by_package"] == {
        "agents": ["agents/another_untested.py", "agents/untested_sub.py"]
    }
    assert len(backlog["uncovered_modules"]) == backlog["total_uncovered_modules"]
    assert len(rep["failing_conditions"]) == 1
    assert "uncovered-module backlog is 2" in rep["failing_conditions"][0]


def test_ungated_run_stays_clean_and_says_the_backlog_is_not_gated(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    repo = _fixture_repo(tmp_path)

    rc = main(["--repo-root", str(repo)])
    out = capsys.readouterr().out

    assert rc == 0
    assert "Verdict: CLEAN (exit code 0)" in out
    assert "Failing condition" not in out
    assert "2 uncovered module(s) are not gated in this run" in out

    rep = run_testing_gaps_audit(repo)
    assert rep["failing_conditions"] == []
    assert rep["uncovered_backlog"]["blocks_exit_code"] is False


def test_failed_pillar_is_named_as_the_failing_condition(tmp_path: Path) -> None:
    repo = _fixture_repo(tmp_path)
    (repo / "tests" / "unit" / "test_no_assert.py").write_text(
        "def test_nothing() -> None:\n    value = 1\n", encoding="utf-8"
    )

    rep = run_testing_gaps_audit(repo)
    text = render_text_report(rep)

    assert rep["status"] == "FAIL"
    assert "pillar_4_sync_async_assertion_strength is FAIL" in rep["failing_conditions"]
    assert "Failing condition: pillar_4_sync_async_assertion_strength is FAIL" in text
    assert "Verdict: NOT CLEAN (exit code 1)" in text


def test_json_output_carries_the_same_verdict(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    rc = main(["--repo-root", str(_fixture_repo(tmp_path)), "--include-uncovered-backlog", "--json"])
    payload = json.loads(capsys.readouterr().out)

    assert rc == 1
    assert payload["is_clean"] is False
    assert payload["failing_conditions"]
    assert payload["uncovered_backlog"]["uncovered_modules"] == [
        "agents/another_untested.py",
        "agents/untested_sub.py",
    ]
