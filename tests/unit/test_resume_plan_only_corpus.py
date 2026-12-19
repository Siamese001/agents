"""Unit tests for ops_scripts/resume_plan_only_corpus.py on a fixture corpus (no pipeline, no model)."""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path
from typing import Any

import pytest

from ops_scripts import resume_plan_only_corpus as corpus

_GATE = "x2_competencies_generic_category_blocked_without_graph"


def _fixture_corpus(tmp_path: Path) -> Path:
    for name in ("a_jd.txt", "b_jd.txt", "c_jd.txt", "b_brief.txt"):
        (tmp_path / name).write_text("Chief AI Officer. Lead enterprise AI.\n", encoding="utf-8")
    jobs = [
        {"slug": "job_a", "jd": "a_jd.txt", "target_company": "Alpha", "target_role": "CAIO"},
        {"slug": "job_b", "jd": "b_jd.txt", "briefing": "b_brief.txt", "target_company": "Beta", "target_role": "VP AI"},
        {"slug": "job_c", "jd": "c_jd.txt", "target_company": "Gamma", "target_role": "Head of AI"},
    ]
    path = tmp_path / "corpus.json"
    path.write_text(json.dumps({"jobs": jobs}), encoding="utf-8")
    return path


def _receipt(status: str, **extra: Any) -> dict[str, Any]:
    plan = {
        "allocation_plan_digest": extra.pop("digest", ""),
        "plan_check_verdict": extra.pop("verdict", ""),
        "failing_gate_ids": extra.pop("gates", []),
        "failures": extra.pop("failures", []),
        "build_error": "",
    }
    return {
        "status": status,
        "plan": plan,
        "research_brief": extra.pop("brief", {}),
        "model_calls": {"research_stage": extra.pop("research_calls", 0), "before_check_outside_research": 0},
        "model_call_ledger": {"attempts": extra.pop("attempts", [])},
        "setup": extra.pop("setup", {}),
    }


def test_load_corpus_resolves_paths_and_rejects_bad_rows(tmp_path: Path) -> None:
    jobs = corpus.load_corpus(_fixture_corpus(tmp_path))
    assert [job.slug for job in jobs] == ["job_a", "job_b", "job_c"]
    assert jobs[1].briefing == (tmp_path / "b_brief.txt").resolve()
    assert jobs[0].briefing is None
    bad = tmp_path / "bad.json"
    bad.write_text(json.dumps([{"slug": "x", "jd": "missing.txt", "target_company": "X", "target_role": "R"}]), encoding="utf-8")
    with pytest.raises(corpus.CorpusError, match="JD file not found"):
        corpus.load_corpus(bad)
    bad.write_text(json.dumps([{"slug": "x", "jd": "a_jd.txt"}]), encoding="utf-8")
    with pytest.raises(corpus.CorpusError, match="lacks target_company, target_role"):
        corpus.load_corpus(bad)


def test_run_corpus_summarizes_each_job_and_retries_setup_once(tmp_path: Path) -> None:
    jobs = corpus.load_corpus(_fixture_corpus(tmp_path))
    out_dir = tmp_path / "out"
    calls: list[str] = []
    receipts = {
        "job_a": [
            _receipt(
                "PLAN_CHECK_PASS",
                digest="d" * 64,
                verdict="PASS",
                brief={"status": "REUSED", "reused": True, "key": "k" * 64},
                research_calls=2,
            )
        ],
        "job_b": [
            _receipt(
                "PLAN_CHECK_FAIL",
                verdict="FAIL",
                gates=[_GATE],
                failures=[{"stage": "plan", "section": "competencies", "gate_ids": [_GATE], "reasons": ["thin"]}],
                brief={"status": "GENERATED", "reused": False, "frozen": True, "key": "g" * 64},
            )
        ],
        "job_c": [
            _receipt("SETUP_FAIL", setup={"fault": "APPS_RESEARCH_BLOCKED"}),
            _receipt("SETUP_FAIL", setup={"fault": "APPS_RESEARCH_BLOCKED"}),
            _receipt("PLAN_CHECK_PASS", verdict="PASS"),
        ],
    }

    def _run(job: Any) -> Any:
        calls.append(job.slug)
        receipt = receipts[job.slug].pop(0)
        code = {"PLAN_CHECK_PASS": 0, "PLAN_CHECK_FAIL": 10, "SETUP_FAIL": 12}[receipt["status"]]
        return corpus.JobOutcome(job=job, exit_code=code, wall_time_seconds=1.25, receipt=receipt)

    lines: list[str] = []
    summary = corpus.run_corpus(jobs, out_dir=out_dir, run_job=_run, retry_setup_failures=5, echo=lines.append)

    assert calls == ["job_a", "job_b", "job_c", "job_c"], "a setup failure is retried at most once"
    assert summary["job_count"] == 3
    assert summary["by_status"] == {"PLAN_CHECK_FAIL": 1, "PLAN_CHECK_PASS": 1, "SETUP_FAIL": 1}
    assert summary["all_passed"] is False
    rows = {row["slug"]: row for row in summary["jobs"]}
    assert rows["job_a"]["brief"] == "reused" and rows["job_a"]["model_calls_research_stage"] == 2
    assert rows["job_b"]["failing_gate_ids"] == [_GATE]
    assert rows["job_b"]["failures"][0]["section"] == "competencies"
    assert rows["job_b"]["brief"] == "generated"
    assert rows["job_c"]["status"] == "SETUP_FAIL" and rows["job_c"]["attempts"] == 2
    assert rows["job_c"]["setup"]["fault"] == "APPS_RESEARCH_BLOCKED"
    assert json.loads((out_dir / "summary.json").read_text(encoding="utf-8")) == summary
    assert sum(1 for line in lines if line.startswith("job_")) == 3, "one printed row per job"


def test_missing_receipt_falls_back_to_the_exit_status() -> None:
    job = corpus.CorpusJob(slug="j", jd=Path("/x"), target_company="C", target_role="R")
    assert corpus.outcome_status(corpus.JobOutcome(job=job, exit_code=10, wall_time_seconds=0.0)) == "PLAN_CHECK_FAIL"
    assert corpus.outcome_status(corpus.JobOutcome(job=job, exit_code=1, wall_time_seconds=0.0)) == "SETUP_FAIL"


def test_runner_never_writes_into_the_saved_runs_archive(tmp_path: Path) -> None:
    archive = tmp_path / "artifacts" / "archives" / "saved_runs" / "corpus"
    with pytest.raises(corpus.CorpusError, match="saved-runs archive"):
        corpus.assert_outside_saved_runs_archive(archive)
    with pytest.raises(corpus.CorpusError):
        corpus.run_corpus([], out_dir=archive, run_job=lambda job: pytest.fail("must not run"))
    assert not archive.exists()
    corpus.assert_outside_saved_runs_archive(tmp_path / "artifacts" / "plan_only_corpus")
    assert corpus.DEFAULT_OUT_ROOT.parts[-2:] == ("artifacts", "plan_only_corpus")
    assert "saved_runs" not in corpus.PLAN_ONLY_RUNS_ROOT.parts


def test_plan_only_argv_carries_the_job_and_the_plan_only_flags(tmp_path: Path) -> None:
    job = corpus.CorpusJob(slug="j", jd=tmp_path / "jd.txt", target_company="Co", target_role="Role", briefing=tmp_path / "b.md")
    argv = corpus.plan_only_argv(job, run_dir=tmp_path / "run", timeout_s=900, forbid_model_calls=True)
    assert argv[1:5] == ["-m", "resume_engine", "run", "--plan-only"]
    assert argv[argv.index("--briefing") + 1] == str(tmp_path / "b.md")
    assert argv[argv.index("--artifact-dir") + 1] == str(tmp_path / "run")
    assert "--forbid-model-calls" in argv and "--refresh-research-brief" not in argv


def test_exit_codes_map_to_the_plan_only_statuses() -> None:
    assert corpus.EXIT_CODE_STATUS == {
        0: "PLAN_CHECK_PASS",
        10: "PLAN_CHECK_FAIL",
        11: "PLAN_BUILD_FAIL",
        12: "SETUP_FAIL",
        13: "MODEL_CALL_BLOCKED",
    }
    assert corpus.SETUP_FAIL == "SETUP_FAIL" and corpus.MAX_SETUP_RETRIES == 1
    assert corpus.RECEIPT_FILENAME == "plan_only_receipt.json"
    assert corpus.PROCESS_TIMEOUT_MARGIN_S > 0 and corpus.DEFAULT_RUN_TIMEOUT_S >= 600


def test_summary_rows_and_printed_lines_name_the_failing_gates(tmp_path: Path) -> None:
    job = corpus.CorpusJob(slug="job_x", jd=tmp_path / "jd.txt", target_company="Co", target_role="Role")
    receipt = _receipt(
        "PLAN_CHECK_FAIL",
        verdict="FAIL",
        gates=[_GATE],
        brief={"status": "GENERATED", "frozen": False, "key": "k" * 64},
        attempts=[{"kind": "agy", "phase": "drafting", "target": "agy", "blocked": True}],
    )
    outcome = corpus.JobOutcome(job=job, exit_code=10, wall_time_seconds=12.34, receipt=receipt)
    row = corpus.outcome_row(outcome)
    assert row["status"] == "PLAN_CHECK_FAIL" and row["failing_gate_ids"] == [_GATE]
    assert row["brief"] == "generated (not frozen)" and row["wall_time_seconds"] == 12.3
    assert row["blocked_calls"] == [{"kind": "agy", "phase": "drafting", "target": "agy"}]
    line = corpus.format_row(row)
    assert line.startswith("job_x") and _GATE in line and "PLAN_CHECK_FAIL" in line
    summary = corpus.build_summary([outcome], out_dir=tmp_path, started_utc="2026-12-18T00:00:00Z")
    assert summary["schema_version"] == corpus.SUMMARY_SCHEMA
    assert summary["plan_check_pass"] == 0 and summary["all_passed"] is False and summary["jobs"] == [row]
    assert corpus.build_summary([], out_dir=tmp_path, started_utc="")["all_passed"] is False


def test_child_run_puts_this_checkout_first_on_the_path(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PYTHONPATH", "/inherited")
    env = corpus.checkout_env()
    paths = env["PYTHONPATH"].split(os.pathsep)
    assert paths[0] == str(corpus.RGE_ROOT / "src") and paths[-1] == "/inherited"
    assert str(corpus.REPO_ROOT) in paths and env["PYTHONDONTWRITEBYTECODE"] == "1"
    assert corpus.SAVED_RUNS_ARCHIVE_REL == Path("artifacts") / "archives" / "saved_runs"
    assert sys.executable  # the child runs on this interpreter (plan_only_argv argv[0])
