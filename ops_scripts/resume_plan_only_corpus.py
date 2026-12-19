#!/usr/bin/env python3
"""Run ``resume_engine run --plan-only`` over a corpus of job descriptions and summarize the plans.

Each job runs in its own process (this checkout's code first on the path) and stops right after the
pre-drafting plan check (``apps_rg.runtime.plan_only``). One row per job: plan check result, failing
gate ids, wall time, whether the research brief was reused or generated, and the model calls the
run made; then a JSON summary (also written to ``<out>/summary.json``).

    python ops_scripts/resume_plan_only_corpus.py --corpus jobs.json [--out DIR] [--forbid-model-calls]

The corpus is a JSON list (or ``{"jobs": [...]}``) of objects with ``slug``, ``jd`` (path),
``target_company``, ``target_role`` and optional ``briefing`` (path) and ``forbid_model_calls``;
relative paths resolve against the corpus file's folder.

Outputs stay in this checkout: the per-job logs and the summary under ``artifacts/plan_only_corpus/``
(gitignored), the plan-only run directories under
``resume_graph_engine/artifacts/apps_rg/plan_only/runtime_proofs/``. Neither is the saved-run root
nor the saved-runs archive, and the runner refuses an output folder inside the archive.
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Mapping, Sequence

REPO_ROOT = Path(__file__).resolve().parents[1]
RGE_ROOT = REPO_ROOT / "resume_graph_engine"
PLAN_ONLY_RUNS_ROOT = RGE_ROOT / "artifacts" / "apps_rg" / "plan_only" / "runtime_proofs"
DEFAULT_OUT_ROOT = REPO_ROOT / "artifacts" / "plan_only_corpus"
SAVED_RUNS_ARCHIVE_REL = Path("artifacts") / "archives" / "saved_runs"
RECEIPT_FILENAME = "plan_only_receipt.json"
SUMMARY_SCHEMA = "plan_only_corpus_summary.v1"
DEFAULT_RUN_TIMEOUT_S = 2400.0
# Headroom for process start-up and the pipeline's own shutdown over the run's wall-clock budget.
PROCESS_TIMEOUT_MARGIN_S = 300.0
EXIT_CODE_STATUS = {
    0: "PLAN_CHECK_PASS",
    10: "PLAN_CHECK_FAIL",
    11: "PLAN_BUILD_FAIL",
    12: "SETUP_FAIL",
    13: "MODEL_CALL_BLOCKED",
}
SETUP_FAIL = "SETUP_FAIL"
MAX_SETUP_RETRIES = 1


class CorpusError(ValueError):
    """The corpus file or the output folder is not usable."""


@dataclass(frozen=True)
class CorpusJob:
    slug: str
    jd: Path
    target_company: str
    target_role: str
    briefing: Path | None = None
    forbid_model_calls: bool = False


@dataclass
class JobOutcome:
    """What one plan-only run produced, as read from its receipt (or its process when none)."""

    job: CorpusJob
    exit_code: int
    wall_time_seconds: float
    receipt: dict[str, Any] = field(default_factory=dict)
    run_dir: str = ""
    log_path: str = ""
    attempts: int = 1
    error: str = ""


def _resolve(base: Path, value: str) -> Path:
    path = Path(value).expanduser()
    return path if path.is_absolute() else (base / path).resolve()


def load_corpus(path: Path) -> list[CorpusJob]:
    """Read and validate a corpus file; every job needs an existing JD (and briefing when given)."""
    corpus_path = Path(path).expanduser().resolve()
    try:
        raw = json.loads(corpus_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise CorpusError(f"corpus unreadable: {corpus_path}: {exc}") from exc
    rows = raw.get("jobs") if isinstance(raw, Mapping) else raw
    if not isinstance(rows, list) or not rows:
        raise CorpusError(f"corpus has no jobs: {corpus_path}")
    jobs: list[CorpusJob] = []
    seen: set[str] = set()
    for index, row in enumerate(rows):
        if not isinstance(row, Mapping):
            raise CorpusError(f"corpus job {index} is not an object")
        missing = [key for key in ("slug", "jd", "target_company", "target_role") if not str(row.get(key) or "").strip()]
        if missing:
            raise CorpusError(f"corpus job {index} lacks {', '.join(missing)}")
        slug = str(row["slug"]).strip()
        if slug in seen or not slug.replace("_", "").replace("-", "").isalnum():
            raise CorpusError(f"corpus job slug must be unique and [A-Za-z0-9_-]: {slug!r}")
        seen.add(slug)
        jd = _resolve(corpus_path.parent, str(row["jd"]))
        if not jd.is_file():
            raise CorpusError(f"corpus job {slug}: JD file not found: {jd}")
        briefing = None
        if str(row.get("briefing") or "").strip():
            briefing = _resolve(corpus_path.parent, str(row["briefing"]))
            if not briefing.is_file():
                raise CorpusError(f"corpus job {slug}: briefing file not found: {briefing}")
        jobs.append(
            CorpusJob(
                slug=slug,
                jd=jd,
                target_company=str(row["target_company"]).strip(),
                target_role=str(row["target_role"]).strip(),
                briefing=briefing,
                forbid_model_calls=bool(row.get("forbid_model_calls", False)),
            )
        )
    return jobs


def assert_outside_saved_runs_archive(out_dir: Path) -> None:
    """Refuse an output folder in any checkout's saved-runs archive."""
    resolved = Path(out_dir).expanduser().resolve()
    parts = resolved.parts
    archive = SAVED_RUNS_ARCHIVE_REL.parts
    for start in range(len(parts) - len(archive) + 1):
        if parts[start : start + len(archive)] == archive:
            raise CorpusError(f"the corpus runner never writes into the saved-runs archive: {resolved}")


def plan_only_argv(job: CorpusJob, *, run_dir: Path, timeout_s: float, forbid_model_calls: bool) -> list[str]:
    argv = [
        sys.executable,
        "-m",
        "resume_engine",
        "run",
        "--plan-only",
        "--target-company",
        job.target_company,
        "--target-role",
        job.target_role,
        "--jd",
        str(job.jd),
        "--artifact-dir",
        str(run_dir),
        "--timeout",
        f"{timeout_s:.0f}",
    ]
    if job.briefing is not None:
        argv += ["--briefing", str(job.briefing)]
    if forbid_model_calls or job.forbid_model_calls:
        argv.append("--forbid-model-calls")
    return argv


def checkout_env() -> dict[str, str]:
    """This checkout's packages first on the path, as ``.worktree_env`` sets them, for the child run."""
    env = dict(os.environ)
    paths = [str(RGE_ROOT / "src"), str(REPO_ROOT / "outreach_engine" / "src"), str(REPO_ROOT)]
    inherited = env.get("PYTHONPATH", "")
    env["PYTHONPATH"] = os.pathsep.join(paths + ([inherited] if inherited else []))
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    return env


def run_job_subprocess(
    job: CorpusJob,
    *,
    out_dir: Path,
    timeout_s: float,
    forbid_model_calls: bool,
) -> JobOutcome:
    """One plan-only run in its own process; the receipt in its run directory is the result."""
    run_dir = PLAN_ONLY_RUNS_ROOT / f"full_resume_{job.slug}_{uuid.uuid4().hex[:8]}"
    log_path = out_dir / f"{job.slug}.log"
    argv = plan_only_argv(job, run_dir=run_dir, timeout_s=timeout_s, forbid_model_calls=forbid_model_calls)
    started = time.perf_counter()
    error = ""
    with log_path.open("a", encoding="utf-8") as log:
        log.write(f"$ {' '.join(argv)}\n")
        log.flush()
        try:
            proc = subprocess.run(
                argv,
                cwd=str(REPO_ROOT),
                env=checkout_env(),
                stdout=log,
                stderr=subprocess.STDOUT,
                timeout=timeout_s + PROCESS_TIMEOUT_MARGIN_S,
                check=False,
                shell=False,
            )
            exit_code = int(proc.returncode)
        except subprocess.TimeoutExpired:
            exit_code = 12
            error = f"plan-only process exceeded {timeout_s + PROCESS_TIMEOUT_MARGIN_S:.0f}s and was stopped"
    wall = time.perf_counter() - started
    receipt: dict[str, Any] = {}
    receipt_path = run_dir / RECEIPT_FILENAME
    if receipt_path.is_file():
        try:
            receipt = json.loads(receipt_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            error = error or f"receipt unreadable: {exc}"
    elif not error:
        error = f"no plan-only receipt (process exit {exit_code}); see {log_path}"
    return JobOutcome(
        job=job,
        exit_code=exit_code,
        wall_time_seconds=wall,
        receipt=receipt,
        run_dir=str(run_dir),
        log_path=str(log_path),
        error=error,
    )


def outcome_status(outcome: JobOutcome) -> str:
    status = str(outcome.receipt.get("status") or "")
    return status or EXIT_CODE_STATUS.get(outcome.exit_code, SETUP_FAIL)


def outcome_row(outcome: JobOutcome) -> dict[str, Any]:
    """The summary row of one job."""
    receipt = outcome.receipt
    plan = receipt.get("plan") if isinstance(receipt.get("plan"), Mapping) else {}
    brief = receipt.get("research_brief") if isinstance(receipt.get("research_brief"), Mapping) else {}
    calls = receipt.get("model_calls") if isinstance(receipt.get("model_calls"), Mapping) else {}
    ledger = receipt.get("model_call_ledger") if isinstance(receipt.get("model_call_ledger"), Mapping) else {}
    brief_status = str(brief.get("status") or "")
    if brief_status == "REUSED":
        brief_label = "reused"
    elif brief_status == "GENERATED":
        brief_label = "generated" + ("" if brief.get("frozen") else " (not frozen)")
    else:
        brief_label = brief_status.lower() or "unknown"
    failures = [
        {
            "stage": row.get("stage"),
            "section": row.get("section"),
            "gate_ids": list(row.get("gate_ids") or []),
            "reasons": list(row.get("reasons") or [])[:3],
        }
        for row in plan.get("failures") or []
        if isinstance(row, Mapping)
    ]
    blocked = [
        {"kind": row.get("kind"), "phase": row.get("phase"), "target": row.get("target")}
        for row in ledger.get("attempts") or []
        if isinstance(row, Mapping) and row.get("blocked")
    ]
    return {
        "slug": outcome.job.slug,
        "target_company": outcome.job.target_company,
        "target_role": outcome.job.target_role,
        "status": outcome_status(outcome),
        "exit_code": outcome.exit_code,
        "plan_check_verdict": str(plan.get("plan_check_verdict") or ""),
        "allocation_plan_digest": str(plan.get("allocation_plan_digest") or ""),
        "failing_gate_ids": list(plan.get("failing_gate_ids") or []),
        "failures": failures,
        "plan_build_error": str(plan.get("build_error") or ""),
        "setup": dict(receipt.get("setup") or {}),
        "wall_time_seconds": round(outcome.wall_time_seconds, 1),
        "brief": brief_label,
        "brief_key": str(brief.get("key") or ""),
        "model_calls_research_stage": calls.get("research_stage"),
        "model_calls_outside_research": calls.get("before_check_outside_research"),
        "blocked_calls": blocked,
        "attempts": outcome.attempts,
        "run_dir": outcome.run_dir,
        "log_path": outcome.log_path,
        "error": outcome.error,
    }


def build_summary(outcomes: Sequence[JobOutcome], *, out_dir: Path, started_utc: str) -> dict[str, Any]:
    rows = [outcome_row(outcome) for outcome in outcomes]
    by_status: dict[str, int] = {}
    for row in rows:
        by_status[row["status"]] = by_status.get(row["status"], 0) + 1
    return {
        "schema_version": SUMMARY_SCHEMA,
        "started_utc": started_utc,
        "out_dir": str(out_dir),
        "job_count": len(rows),
        "plan_check_pass": by_status.get("PLAN_CHECK_PASS", 0),
        "by_status": dict(sorted(by_status.items())),
        "all_passed": bool(rows) and all(row["status"] == "PLAN_CHECK_PASS" for row in rows),
        "jobs": rows,
    }


def format_row(row: Mapping[str, Any]) -> str:
    gates = ",".join(row.get("failing_gate_ids") or []) or "-"
    calls = f"{row.get('model_calls_research_stage')}/{row.get('model_calls_outside_research')}"
    return (
        f"{row['slug']:<40} {row['status']:<18} gates={gates:<40} "
        f"time={row['wall_time_seconds']:>7.1f}s brief={row['brief']:<22} model_calls(research/other)={calls}"
    )


def run_corpus(
    jobs: Sequence[CorpusJob],
    *,
    out_dir: Path,
    run_job: Callable[[CorpusJob], JobOutcome],
    retry_setup_failures: int = 0,
    echo: Callable[[str], None] = print,
) -> dict[str, Any]:
    """Run every job in order (a setup failure is retried at most once when asked) and summarize."""
    assert_outside_saved_runs_archive(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    started_utc = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    retries = max(0, min(int(retry_setup_failures), MAX_SETUP_RETRIES))
    outcomes: list[JobOutcome] = []
    for index, job in enumerate(jobs, start=1):
        echo(f"[plan-only corpus] {index}/{len(jobs)} {job.slug}: running")
        outcome = run_job(job)
        attempt = 1
        while outcome_status(outcome) == SETUP_FAIL and attempt <= retries:
            attempt += 1
            echo(f"[plan-only corpus] {job.slug}: setup failure, retry {attempt - 1} of {retries}")
            outcome = run_job(job)
        outcome.attempts = attempt
        outcomes.append(outcome)
        echo(format_row(outcome_row(outcome)))
        summary = build_summary(outcomes, out_dir=out_dir, started_utc=started_utc)
        (out_dir / "summary.json").write_text(json.dumps(summary, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return build_summary(outcomes, out_dir=out_dir, started_utc=started_utc)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="resume_plan_only_corpus",
        description="Run resume_engine run --plan-only over a corpus of job descriptions and summarize.",
    )
    parser.add_argument("--corpus", required=True, help="Corpus JSON file (see the module docstring).")
    parser.add_argument("--out", default="", help="Output folder (default: artifacts/plan_only_corpus/<utc stamp>).")
    parser.add_argument("--only", action="append", default=[], help="Run only this slug (repeatable).")
    parser.add_argument("--forbid-model-calls", action="store_true", default=False, help="Block every model call in every job.")
    parser.add_argument("--timeout", type=float, default=DEFAULT_RUN_TIMEOUT_S, help="Per-job run wall-clock budget, seconds.")
    parser.add_argument(
        "--retry-setup-failures",
        type=int,
        default=0,
        choices=range(0, MAX_SETUP_RETRIES + 1),
        help="Retry a job that failed setup (for example brief generation) at most once.",
    )
    args = parser.parse_args(list(argv) if argv is not None else None)
    try:
        jobs = load_corpus(Path(args.corpus))
        if args.only:
            wanted = set(args.only)
            jobs = [job for job in jobs if job.slug in wanted]
            if not jobs:
                raise CorpusError(f"no corpus job matches --only {sorted(wanted)}")
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        out_dir = Path(args.out).expanduser().resolve() if args.out else DEFAULT_OUT_ROOT / stamp
        assert_outside_saved_runs_archive(out_dir)
    except CorpusError as exc:
        print(f"[plan-only corpus] {exc}", file=sys.stderr)
        return 2
    out_dir.mkdir(parents=True, exist_ok=True)
    summary = run_corpus(
        jobs,
        out_dir=out_dir,
        run_job=lambda job: run_job_subprocess(
            job, out_dir=out_dir, timeout_s=float(args.timeout), forbid_model_calls=bool(args.forbid_model_calls)
        ),
        retry_setup_failures=int(args.retry_setup_failures),
    )
    print(json.dumps(summary, indent=2, sort_keys=True))
    return 0 if summary["all_passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
