"""Stage 14 runs the final-review files and stage 15 runs the outreach folder as a group of its own.

Both joined on 12/25/2026, once their failing tests were fixed and the outreach folder was measured in the
stage's pool (178s for 39 files, under the 300s set for it).
"""

from __future__ import annotations

import os
import subprocess
import time
from pathlib import Path

import pytest

from tools import changed_path_tests_gate as gate
from tools import resume_regression_tests_gate as stage14
from tools import verify_main_readiness as readiness

REPO_ROOT = Path(__file__).resolve().parents[2]
FINAL_REVIEW_FILES = (
    "resume_graph_engine/tests/unit/apps_rg/runtime/test_operator_voice_signoff.py",
    "resume_graph_engine/tests/end_to_end/test_operator_voice_signoff_e2e.py",
)
GREEN = "def test_ok():\n    assert True\n"
RED = "def test_bad():\n    assert 'planted' == 'defect'\n"


def _write(root: Path, rel: str, body: str) -> str:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(body, encoding="utf-8")
    return rel


def _unruled(argv: list[str], *, profile: str, timeout: float, cwd: Path, env: dict[str, str] | None = None, write_root: Path | None = None) -> subprocess.CompletedProcess[str]:
    """A stand-in with the rule's interface and no rule: these tests are not about the network."""
    return subprocess.run(argv, cwd=cwd, env=env, capture_output=True, text=True, shell=False, timeout=timeout)


def _outreach() -> gate.Group:
    return next(group for group in gate.GROUPS if group.name == "outreach")


def _folder_group(floor: int = 1) -> gate.Group:
    return gate.Group(name="folder", own_prefixes=("folder_pkg/",), test_dir="tests/folder", min_test_files=floor)


# ------------------------------------------------------------------------------------- stage 14: the final-review files


def test_stage_14_runs_both_final_review_files() -> None:
    for rel in FINAL_REVIEW_FILES:
        assert rel in stage14.TEST_FILES
        assert (REPO_ROOT / rel).is_file()
    assert len(stage14.TEST_FILES) == len(set(stage14.TEST_FILES)) == 33


def test_a_change_to_a_final_review_file_alone_fires_stage_14() -> None:
    for rel in FINAL_REVIEW_FILES:
        assert stage14.applies([rel], REPO_ROOT)


def test_stage_14_with_the_added_files_still_fits_its_budget() -> None:
    waves = -(-len(stage14.TEST_FILES) // stage14.MAX_WORKERS)
    assert waves * stage14.FILE_TIMEOUT_S < readiness.READINESS_STAGE_BUDGETS_S["14. Resume Regression Tests"]


def test_the_stage_14_list_names_the_sign_off_only_by_its_two_test_paths() -> None:
    # The sign-off's own test lets a list of test files name these two paths and nothing else of the command.
    text = (REPO_ROOT / stage14.GATE).read_text(encoding="utf-8")
    for rel in FINAL_REVIEW_FILES:
        assert text.count(rel) == 1
        text = text.replace(rel, "")
    assert "operator_voice_signoff" not in text and "resume_voice_signoff" not in text


# ------------------------------------------------------------------------------------- stage 15: the outreach group


def test_the_outreach_group_is_the_whole_outreach_test_folder_and_no_auditor() -> None:
    group = _outreach()
    children, problems = gate.plan_children(REPO_ROOT, [group])
    assert problems == []
    assert {child.kind for child in children} == {"pytest"}
    on_disk = sorted(path.relative_to(REPO_ROOT).as_posix() for path in (REPO_ROOT / "outreach_engine/tests").rglob("test_*.py"))
    assert [child.rel_path for child in children] == on_disk
    assert len(on_disk) >= group.min_test_files == 39


def test_outreach_fires_on_its_own_folder_and_on_a_module_its_tests_import_directly() -> None:
    def names(paths: list[str]) -> list[str]:
        return [group.name for group in gate.fired_groups(paths, REPO_ROOT)]

    assert names(["outreach_engine/src/apps_lic/zz_new_module.py"]) == ["outreach"]
    assert names(["outreach_engine/tests/test_pattern_hardening_waves.py"]) == ["outreach"]
    # The file whose size check failed unseen: an outreach test imports it, so a change to it runs that test.
    assert "outreach" in names(["resume_engine/cli.py"])
    assert names(["docs/guide.md", "resume_graph_engine/tests/unit/apps_rg/test_zz_new.py"]) == []


def test_a_folder_only_group_runs_its_files_and_a_planted_failing_test_fails_the_stage(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _write(tmp_path, "tests/folder/test_green.py", GREEN)
    monkeypatch.setattr(gate, "GROUPS", (_folder_group(),))
    monkeypatch.setattr(gate, "run_ruled", _unruled)
    assert gate.main(["--repo-root", str(tmp_path), "--all"]) == 0
    assert "PASS: 1/1 checks green in group(s) folder" in capsys.readouterr().out

    _write(tmp_path, "tests/folder/test_red.py", RED)
    assert gate.main(["--repo-root", str(tmp_path), "--all"]) == 1
    out = capsys.readouterr()
    assert "FAIL folder: tests/folder/test_red.py" in out.err and "planted" in out.err
    assert "PASS:" not in out.out


def test_a_folder_only_group_below_its_floor_or_with_no_folder_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _write(tmp_path, "tests/folder/test_green.py", GREEN)
    monkeypatch.setattr(gate, "run_ruled", _unruled)
    monkeypatch.setattr(gate, "GROUPS", (_folder_group(floor=2),))
    assert gate.main(["--repo-root", str(tmp_path), "--all"]) == 1
    assert "holds 1 test file(s), fewer than the floor of 2" in capsys.readouterr().err

    (tmp_path / "tests/folder/test_green.py").unlink()
    monkeypatch.setattr(gate, "GROUPS", (_folder_group(floor=0),))
    assert gate.main(["--repo-root", str(tmp_path), "--all"]) == 1
    assert "PASS" not in capsys.readouterr().out


def test_a_group_naming_neither_an_auditor_nor_a_folder_fails(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    monkeypatch.setattr(gate, "GROUPS", (gate.Group(name="empty", own_prefixes=("x/",)),))
    monkeypatch.setattr(gate, "run_ruled", lambda *a, **k: pytest.fail("a child started"))
    assert gate.main(["--repo-root", str(tmp_path), "--all"]) == 1
    assert "empty: the group names neither an auditor nor a test folder" in capsys.readouterr().err


def test_the_groups_with_an_auditor_fit_the_ceiling_at_their_caps_and_outreach_is_held_by_the_ceiling() -> None:
    assert [group.name for group in gate.GROUPS] == [*gate.CAPPED_GROUPS, "outreach"]
    capped = [group for group in gate.GROUPS if group.name in gate.CAPPED_GROUPS]
    children, problems = gate.plan_children(REPO_ROOT, capped)
    assert problems == []
    waves = -(-len(children) // gate.MAX_WORKERS)
    assert waves * gate.FILE_TIMEOUT_S <= gate.STAGE_CEILING_S - gate.STAGE_MARGIN_S
    assert readiness.READINESS_STAGE_BUDGETS_S[gate.STAGE] == gate.STAGE_CEILING_S == 600


def test_an_outreach_file_that_would_start_past_the_ceiling_is_not_started_and_fails(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(gate, "run_ruled", lambda *a, **k: pytest.fail("a child started after the ceiling"))
    child = gate.Child("outreach", "outreach_engine/tests/test_validators.py", "pytest")
    result = gate.run_child(REPO_ROOT, child, dict(os.environ), deadline=time.monotonic() - 1)
    assert not result.ok and "stage ceiling" in result.detail


def test_every_outreach_child_goes_through_the_no_network_rule(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[tuple[str, str]] = []

    def recording(argv: list[str], *, profile: str, timeout: float, cwd: Path, env: dict[str, str] | None = None, write_root: Path | None = None) -> subprocess.CompletedProcess[str]:
        seen.append((argv[3], profile))
        return subprocess.CompletedProcess(argv, 0, "1 passed\n", "")

    monkeypatch.setattr(gate, "run_ruled", recording)
    assert gate.run_groups(REPO_ROOT, [_outreach()]) == 0
    assert len(seen) >= 39 and {profile for _, profile in seen} == {"no_network"}
    assert all(path.startswith("outreach_engine/tests/") for path, _ in seen)
