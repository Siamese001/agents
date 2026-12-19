"""Unit tests for ops_scripts/resume_plan_only_corpus.py on a fixture corpus (no pipeline, no model)."""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path
from typing import Any

import pytest

_PATH = Path(__file__).resolve().parents[2] / "ops_scripts" / "resume_plan_only_corpus.py"
_spec = importlib.util.spec_from_file_location("resume_plan_only_corpus", _PATH)
assert _spec and _spec.loader
corpus = importlib.util.module_from_spec(_spec)
sys.modules["resume_plan_only_corpus"] = corpus
_spec.loader.exec_module(corpus)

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
