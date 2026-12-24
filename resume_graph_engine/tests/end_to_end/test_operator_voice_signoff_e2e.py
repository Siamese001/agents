"""The voice sign-off command, run as the user runs it, on an invented saved run. No fakes, no model calls."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

from apps_rg.runtime.model_free_preflight.transport_guard import source_tree_stamp
from tests.helpers.voice_signoff_run import FLAGGED, OTHER_LINE, RUN_NAME, build_run, write_decisions

REPO_ROOT = Path(__file__).resolve().parents[3]


def _command(*args: object) -> subprocess.CompletedProcess[str]:
    argv = [sys.executable, str(REPO_ROOT / "ops_scripts" / "resume_voice_signoff.py"), *map(str, args)]
    return subprocess.run(argv, capture_output=True, text=True, encoding="utf-8", shell=False, timeout=120, cwd=REPO_ROOT, check=False)


def test_user_approves_the_flagged_line_and_a_changed_text_voids_it(tmp_path: Path) -> None:
    run = build_run(tmp_path)
    before = source_tree_stamp(run)
    shown = _command("--show", run)
    assert shown.returncode == 0, shown.stdout + shown.stderr
    assert FLAGGED in shown.stdout and OTHER_LINE not in shown.stdout
    assert sorted(p.name for p in tmp_path.iterdir()) == [RUN_NAME], "showing the lines writes nothing"

    decisions = write_decisions(tmp_path / "decisions.json", run, {FLAGGED: FLAGGED})
    applied = _command("--apply", run, "--decisions", decisions)
    assert applied.returncode == 0, applied.stdout + applied.stderr
    assert "cleared by the user" in applied.stdout and "not passed by the judges" in applied.stdout
    attempt = tmp_path / f"voice_signoff_{RUN_NAME}" / "attempt_1"
    result = json.loads((attempt / "voice_signoff_result.json").read_text(encoding="utf-8"))
    assert (result["status"], result["released"], result["judge_pass"]) == ("VOICE_CLEARED_BY_USER", True, False)
    assert [r["score"] for r in result["final_review"]] == [0.8, 0.8]
    assert result["judge_calls"] == []
    assert source_tree_stamp(run) == before, "the saved run is evidence and stays as it was"
    assert FLAGGED in (attempt / "resume.txt").read_text(encoding="utf-8")

    assert _command("--verify", attempt).returncode == 0
    text = attempt / "resume.txt"
    text.write_text(text.read_text(encoding="utf-8").replace("nine days", "ten days"), encoding="utf-8")
    voided = _command("--verify", attempt)
    assert voided.returncode == 2 and "VOID" in voided.stdout


def test_without_a_decision_nothing_is_released(tmp_path: Path) -> None:
    run = build_run(tmp_path)
    refused = _command("--apply", run)
    assert refused.returncode == 2 and "never makes a decision itself" in refused.stdout
    other = write_decisions(tmp_path / "decisions.json", run, {OTHER_LINE: OTHER_LINE})
    assert _command("--apply", run, "--decisions", other).returncode == 2
    assert not (tmp_path / f"voice_signoff_{RUN_NAME}").exists()


def test_a_no_on_facts_cannot_be_signed_off(tmp_path: Path) -> None:
    run = build_run(tmp_path, {"consistent_executive_voice": FLAGGED, "end_to_end_factual_consistency": OTHER_LINE})
    decisions = write_decisions(tmp_path / "decisions.json", run, {FLAGGED: FLAGGED})
    refused = _command("--apply", run, "--decisions", decisions)
    assert refused.returncode == 2 and "end_to_end_factual_consistency" in refused.stdout
