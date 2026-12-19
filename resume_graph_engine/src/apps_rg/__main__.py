"""The sole public Apps RG whole-resume command (run, eval, show)."""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
from pathlib import Path
from typing import Any, Sequence

from infrastructure.config.env_loader import snapshot_process_env

from apps_rg.runtime.bindings.l1_cognitive_treatment import L1_COGNITIVE_V3_CANDIDATE_ARM
from apps_rg.runtime.env_bootstrap import bootstrap_apps_rg_env
from apps_rg.runtime.live_judge_only_guard import assert_production_runtime
from apps_rg.runtime.runtime_boundary import RuntimeBoundaryViolation
from apps_rg.runtime.runtime_proof_layout import find_repo_root

DEFAULT_TARGET_COMPANY = "Anthropic"
DEFAULT_TARGET_ROLE = "Manager of Applied AI Architecture, Partnerships"
_PACKAGE_ROOT = Path(__file__).resolve().parent
_DEFAULT_JD_PATH = _PACKAGE_ROOT / "config" / "targeting" / "anthropic_manager_applied_ai_architecture_partnerships_jd.txt"
_DEFAULT_RESUME_PATH = _PACKAGE_ROOT / "resume" / "base" / "amit_ayer_base_resume_v1.json"

from apps_rg.runtime.orchestration.canonical_dispatch import (
    run_canonical_apps_rg_from_cli_primitives,
)
import hashlib

__all__ = [
    "_build_parser",
    "_has_valid_sealed_stage_ledger",
    "main",
    "run_canonical_apps_rg_from_cli_primitives",
]


def _has_valid_sealed_stage_ledger(artifact_dir: Path) -> bool:
    """Verify that e2e_stage_ledger_seal_receipt.json matches the sha256 of e2e_stage_ledger.json."""
    seal_path = Path(artifact_dir) / "e2e_stage_ledger_seal_receipt.json"
    if not seal_path.is_file():
        return False
    try:
        seal = json.loads(seal_path.read_text(encoding="utf-8"))
        ledger_ref = str(seal.get("ledger_ref") or "e2e_stage_ledger.json").strip()
        expected_digest = str(seal.get("ledger_sha256") or "").strip()
        ledger_path = Path(artifact_dir) / ledger_ref
        if not ledger_path.is_file() or not expected_digest:
            return False
        actual_digest = "sha256:" + hashlib.sha256(ledger_path.read_bytes()).hexdigest()
        return actual_digest == expected_digest
    except (OSError, json.JSONDecodeError, TypeError, ValueError):
        return False


def _add_run_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--target-company", default=DEFAULT_TARGET_COMPANY)
    parser.add_argument("--target-role", default=DEFAULT_TARGET_ROLE)
    parser.add_argument("--jd", default="", help="Optional JD file path or inline text. Defaults to the canonical Anthropic JD.")
    parser.add_argument("--resume", default="", help="Optional base-resume JSON, Markdown, or text path. Defaults to the canonical base resume.")
    parser.add_argument("--artifact-dir", default="", help="Optional fresh output directory beneath artifacts/apps_rg/runtime_proofs. The governed product run rejects any other destination.")
    parser.add_argument("--briefing", default="", help="Optional briefing file path or inline text.")
    parser.add_argument("--json", action="store_true", default=False, help="Emit structured JSON output containing status, evaluation, and runtime details.")
    parser.add_argument("--no-cache", "--fresh", dest="no_cache", action="store_true", default=False, help="Bypass whole-run and section caches and force a fresh live generation run.")


def _build_parser(prog: str = "python -m apps_rg") -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog=prog,
        description=(
            "The single governed resume pipeline. Run the full live product flow, "
            "inspect a completed run, or print an exact output artifact."
        ),
    )
    parser.add_argument(
        "--l1-cognitive-treatment-arm",
        default=L1_COGNITIVE_V3_CANDIDATE_ARM,
        help="Apps RG-local cognitive arm assignment (defaults to l1_cognitive_v3).",
    )
    subparsers = parser.add_subparsers(dest="action", metavar="ACTION")

    run = subparsers.add_parser("run", help="run the canonical resume pipeline")
    _add_run_arguments(run)

    evaluate = subparsers.add_parser("eval", help="re-evaluate an existing run without a provider call")
    evaluate.add_argument("--run-dir", required=True, help="Completed run directory.")

    show = subparsers.add_parser("show", help="print an exact output artifact from a completed run")
    show.add_argument("--run-dir", required=True, help="Completed run directory.")
    show.add_argument(
        "--artifact",
        required=True,
        choices=("resume", "email", "research", "summary", "evaluation"),
        help="Artifact to print exactly.",
    )
    return parser


def _normalize_argv(argv: Sequence[str] | None) -> list[str]:
    values = list(sys.argv[1:] if argv is None else argv)
    if not values:
        return ["run"]
    if values[0] in {"-h", "--help"}:
        return values
    actions = {"run", "eval", "show"}
    if values[0] not in actions and values[0].startswith("-"):
        return ["run", *values]
    return values


def _completed_run_path(result: dict[str, Any]) -> Path | None:
    raw = str(result.get("artifact_dir") or "").strip()
    if not raw:
        return None
    path = Path(raw).expanduser()
    return path if path.is_dir() else None


def _read_input_text(value: str, *, default_path: Path, label: str) -> str:
    """Resolve CLI-owned input into immutable text before governed product entry."""

    raw = str(value or "").strip()
    path = Path(raw).expanduser() if raw else default_path
    if path.is_file():
        try:
            return path.read_text(encoding="utf-8")
        except OSError as exc:
            raise ValueError(f"cannot read {label}: {type(exc).__name__}: {exc}") from exc
    if raw:
        return raw
    raise ValueError(f"default {label} is unavailable: {default_path}")


def _read_first_artifact(
    result: dict[str, Any],
    candidates: Sequence[str],
) -> tuple[str | None, str | None]:
    run_dir = _completed_run_path(result)
    if run_dir is None:
        return None, "run artifact directory is unavailable"
    for relative_path in candidates:
        path = run_dir / relative_path
        if not path.is_file():
            continue
        try:
            return path.read_text(encoding="utf-8"), None
        except OSError as exc:
            return None, f"cannot read {relative_path}: {type(exc).__name__}: {exc}"
    return None, f"required artifact was not written: {', '.join(candidates)}"


def _read_json_artifact(path: Path) -> dict[str, Any] | None:
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError, TypeError):
        return None
    return payload if isinstance(payload, dict) else None


def _x3_disposition(receipt: dict[str, Any] | None) -> str:
    """Read either the current whole-run receipt or the nested legacy receipt."""

    payload = (receipt or {}).get("payload")
    nested = payload if isinstance(payload, dict) else {}
    return str(
        (receipt or {}).get("x3_disposition")
        or (receipt or {}).get("disposition")
        or (receipt or {}).get("x3_code")
        or nested.get("x3_disposition")
        or nested.get("disposition")
        or nested.get("x3_code")
        or ""
    )


def _evaluate_product_run(run_dir: Path) -> dict[str, Any]:
    """Summarize real product evaluation receipts without another provider call."""

    completion_ref = "apps_rg_pipeline_completion_receipt.json"
    completion = _read_json_artifact(run_dir / completion_ref)
    if completion is None:
        completion_ref = "apps_rg_post_x3_completion_receipt.json"
        completion = _read_json_artifact(run_dir / completion_ref)
    authorization = _read_json_artifact(run_dir / "apps_rg_product_authorization_receipt.json")
    x3_ref = "x3_disposition_receipt.json"
    x3 = _read_json_artifact(run_dir / x3_ref)
    x3_disposition = _x3_disposition(x3)
    if not x3_disposition:
        x3_ref = "apps_rg_whole_run_exit_review_packet.json"
        x3 = _read_json_artifact(run_dir / x3_ref)
        x3_disposition = _x3_disposition(x3)

    env_payload = _read_json_artifact(run_dir / "runtime_identity_envelope.json") or {}
    expected_parent_run_id = str(
        (env_payload.get("payload") if isinstance(env_payload.get("payload"), dict) else {}).get("parent_run_id")
        or env_payload.get("parent_run_id")
        or (completion.get("parent_run_id") if completion else "")
        or (completion.get("run_id") if completion else "")
        or ""
    ).strip()

    eval_records, malformed_records, stale_records, non_passing_records = [], [], [], []
    invalid_tokens = {
        "FAIL", "BLOCKED", "ERROR", "UNKNOWN", "STALE", "INVALID",
        "UNSPECIFIED", "TIMEOUT", "CRASH", "PENDING", "EVALUATION_ERROR",
        "PRODUCT_FAIL", "EVALUATION_INVALID",
    }
    for path in sorted((run_dir / "apps_eval").glob("**/eval_record.json")):
        if not path.is_file():
            continue
        parsed = _read_json_artifact(path)
        if not isinstance(parsed, dict) or not parsed:
            malformed_records.append(str(path))
            continue
        eval_records.append(parsed)

        rec_stat, rec_verd, rec_disp = (str(parsed.get(k) or "").strip().upper() for k in ("status", "verdict", "disposition"))
        if not rec_verd:
            rec_verd = str(parsed.get("eval_verdict") or "").strip().upper()
        rec_parent = str(parsed.get("parent_run_id") or "").strip()
        if (
            "superseded_apps_eval_packages" in path.parts
            or any("STALE" in s for s in (rec_stat, rec_verd, rec_disp))
            or rec_disp.startswith("SUPERSEDED")
            or bool(expected_parent_run_id and rec_parent != expected_parent_run_id)
        ):
            stale_records.append(str(path))
            continue

        sc = parsed.get("scorecard") if isinstance(parsed.get("scorecard"), dict) else {}
        sc_verd, sc_stat = str(sc.get("verdict") or "").strip().upper(), str(sc.get("status") or "").strip().upper()
        has_negative = (
            any(t in invalid_tokens for t in (rec_stat, rec_verd, sc_verd, sc_stat))
            or any(bad in rec_stat or bad in rec_verd for bad in ("FAIL", "ERROR", "UNKNOWN", "STALE", "BLOCKED"))
        )
        release_blocked = parsed.get("release_blocked") is True or sc.get("release_blocked") is True
        judges = parsed.get("judges") if isinstance(parsed.get("judges"), list) else []
        judge_issue = any(
            isinstance(j, dict) and (
                j.get("pass") is False
                or j.get("decisive_failure") is True
                or str(j.get("provider_status") or j.get("status") or "").strip().upper() in invalid_tokens
                or any(bad in str(j.get("provider_status") or j.get("status") or "").strip().upper() for bad in ("FAIL", "ERROR", "UNKNOWN"))
            )
            for j in judges
        )
        has_positive = any(t in {"PASS", "SUCCESS"} for t in (rec_stat, rec_verd, sc_verd, sc_stat))
        if has_negative or release_blocked or judge_issue or not has_positive:
            non_passing_records.append(str(path))

    candidate_manifest_path = run_dir / "candidate_evaluation_manifest.v2.json"
    candidate_manifest_errors: list[str] = []
    if candidate_manifest_path.is_file():
        from apps_rg.runtime.evaluation_manifest import validate_candidate_evaluation_manifest
        _, candidate_manifest_errors = validate_candidate_evaluation_manifest(run_dir)

    l6_audit = _read_json_artifact(run_dir / "l6_evaluation_audit.v2.json")
    completed = bool(completion and (completion.get("pipeline_complete") or completion.get("completed")))
    authorized = bool(authorization and authorization.get("authorized"))

    saved_decision = None
    if isinstance(completion, dict):
        c_payload = completion.get("payload") if isinstance(completion.get("payload"), dict) else {}
        for candidate in (completion.get("evaluation_decision"), c_payload.get("evaluation_decision"), completion.get("apps_eval")):
            if isinstance(candidate, dict):
                saved_decision = candidate
                break

    evals_passed = bool(eval_records) and not malformed_records and not stale_records and not non_passing_records
    l6_pass = l6_audit.get("l6_integrity_status") == "PASS" if l6_audit else True
    manifest_pass = not candidate_manifest_errors

    if isinstance(saved_decision, dict):
        execution_status = str(saved_decision.get("execution_status") or ("PASS" if evals_passed else "ERROR"))
        package_integrity_status = str(
            saved_decision.get("package_integrity_status")
            or ("PASS" if evals_passed and not malformed_records else "INVALID")
        )
        evaluation_validity = (
            "INVALID"
            if (not manifest_pass or not evals_passed or malformed_records)
            else str(saved_decision.get("evaluation_validity") or "INVALID")
        )
        deterministic_product_status = str(saved_decision.get("deterministic_product_status") or ("PASS" if evals_passed else "FAIL"))
        if not evals_passed:
            deterministic_product_status = "FAIL"
        l6_integrity_status = str(saved_decision.get("l6_integrity_status") or ((l6_audit.get("l6_integrity_status") or "PASS") if l6_audit else "PASS"))
        evaluation_status = str(saved_decision.get("evaluation_status") or "PRODUCT_FAIL")
        if (candidate_manifest_errors or not evals_passed or malformed_records) and evaluation_status == "PASS":
            evaluation_status = "EVALUATION_INVALID" if evaluation_validity != "PASS" else "PRODUCT_FAIL"
    else:
        execution_status = "PASS" if evals_passed else "ERROR"
        package_integrity_status = "PASS" if (evals_passed and not malformed_records) else "INVALID"
        evaluation_validity = "PASS" if (manifest_pass and l6_pass and evals_passed) else "INVALID"
        deterministic_product_status = "PASS" if (evals_passed and x3_disposition == "X3D_ALLOW_FINISH") else "FAIL"
        l6_integrity_status = str((l6_audit.get("l6_integrity_status") or "PASS") if l6_audit else "PASS")
        evaluation_status = (
            "PASS"
            if (completed and authorized and evaluation_validity == "PASS" and deterministic_product_status == "PASS")
            else "EVALUATION_INVALID" if evaluation_validity != "PASS" else "PRODUCT_FAIL"
        )

    status = (
        "PASS"
        if (completed and authorized and x3_disposition == "X3D_ALLOW_FINISH" and evals_passed and evaluation_status == "PASS")
        else "BLOCKED"
    )

    from apps_rg.runtime.cli_exit_codes import exit_code_from_evaluation_decision
    exit_code = 0 if status == "PASS" else exit_code_from_evaluation_decision({
        "evaluation_status": evaluation_status,
        "execution_status": execution_status,
        "evaluation_validity": evaluation_validity,
        "deterministic_product_status": deterministic_product_status,
        "pipeline_complete": completed,
    })

    failure_reasons: list[str] = []
    if status != "PASS":
        if not completed:
            failure_reasons.append("pipeline_incomplete")
        if not authorized:
            failure_reasons.append("product_not_authorized")
        if x3_disposition and x3_disposition != "X3D_ALLOW_FINISH":
            failure_reasons.append(f"x3_disposition:{x3_disposition}")
        if evaluation_status and evaluation_status != "PASS":
            failure_reasons.append(f"evaluation_status:{evaluation_status}")
        if not eval_records:
            failure_reasons.append("missing_apps_eval_records")
        if malformed_records:
            failure_reasons.append(f"malformed_eval_records:{len(malformed_records)}")
        if stale_records:
            failure_reasons.append(f"stale_eval_records:{len(stale_records)}")
        if non_passing_records:
            failure_reasons.append(f"non_passing_eval_records:{len(non_passing_records)}")
        if candidate_manifest_errors:
            failure_reasons.extend(f"manifest:{e}" for e in candidate_manifest_errors[:3])
        final_res_doc = _read_json_artifact(run_dir / "FINAL_RESUME_OUTPUT.json") or {}
        for gid in (final_res_doc.get("failed_gate_ids") or [])[:5]:
            failure_reasons.append(f"final_resume_gate:{gid}")
        forensics_idx = _read_json_artifact(run_dir / "section_failure_forensics" / "index.json") or {}
        for art_item in forensics_idx.get("artifacts") or []:
            if isinstance(art_item, dict) and art_item.get("failure_type") == "independent_failure":
                sec_id = str(art_item.get("section_id") or "")
                sec_json = _read_json_artifact(run_dir / "section_failure_forensics" / f"{sec_id}.json") or {}
                sec_gates = [str(g) for g in (sec_json.get("failed_gate_ids") or []) if g]
                if sec_gates:
                    failure_reasons.extend(f"section:{sec_id}:{g}" for g in sec_gates[:3])
                elif sec_id:
                    failure_reasons.append(f"section_failed:{sec_id}")

    return {
        "schema_version": "apps_rg.public_cli_product_evaluation.v1",
        "status": status,
        "evaluation_status": evaluation_status,
        "execution_status": execution_status,
        "package_integrity_status": package_integrity_status,
        "evaluation_validity": evaluation_validity,
        "deterministic_product_status": deterministic_product_status,
        "l6_integrity_status": l6_integrity_status,
        "semantic_factuality_status": "PENDING_CALIBRATION",
        "quality_advisory_status": "PENDING_CALIBRATION",
        "pipeline_complete": completed,
        "product_authorized": authorized,
        "x3_disposition": x3_disposition,
        "exit_code": exit_code,
        "failure_reasons": failure_reasons,
        "candidate_manifest_errors": candidate_manifest_errors,
        "malformed_eval_records": malformed_records,
        "stale_eval_records": stale_records,
        "non_passing_eval_records": non_passing_records,
        "completion_receipt_ref": completion_ref if completion is not None else "",
        "x3_receipt_ref": x3_ref if x3 is not None else "",
        "apps_eval_record_count": len(eval_records),
        "apps_eval_records": eval_records,
    }


def _inline_evaluations(result: dict[str, Any]) -> dict[str, Any]:
    """Return full product evaluation evidence without issuing another provider call."""
    run_dir = _completed_run_path(result)
    if run_dir is None:
        return {"status": "UNAVAILABLE", "reason": "run artifact directory is unavailable"}
    return _evaluate_product_run(run_dir)


def _runtime_details(result: dict[str, Any]) -> dict[str, Any]:
    """Render the operational receipt without duplicating the full resume."""
    keys = (
        "pipeline", "command", "run_id", "status", "mode", "outcome_label",
        "failure_stage", "error", "repository", "target_company", "target_role",
        "inputs", "outputs", "provider_call_count", "providers", "stages",
        "delivery", "finished_at_utc",
    )
    return {key: result[key] for key in keys if key in result}


def _print_inline_run_outputs(result: dict[str, Any]) -> None:
    """Always print the product, evaluations, and execution receipt after ``run``."""
    run_dir = _completed_run_path(result)
    resume_status = (
        _read_json_artifact(run_dir / "FINAL_RESUME_OUTPUT.json") if run_dir is not None else None
    )
    if resume_status is not None and str(resume_status.get("status") or "") != "PASS":
        resume = None
        resume_error = (
            "no authorized final resume; "
            f"FINAL_RESUME_OUTPUT.status={resume_status.get('status')!r}"
        )
    else:
        resume, resume_error = _read_first_artifact(
            result,
            ("FINAL_RESUME_OUTPUT.txt", "outputs/resume.md", "resume.md"),
        )
    print("FULL_RESUME", flush=True)
    print("```markdown", flush=True)
    print(resume.rstrip() if resume is not None else f"UNAVAILABLE: {resume_error}", flush=True)
    print("```", flush=True)

    for title, val in (("EVALS", _inline_evaluations(result)), ("RUNTIME_DETAILS", _runtime_details(result))):
        print(f"{title}\n```json\n{json.dumps(val, ensure_ascii=False, indent=2, sort_keys=True)}\n```", flush=True)


def _print_json_result(result: dict[str, Any]) -> None:
    """Print clean machine-readable execution receipt for automated agents and CI/CD."""
    run_dir = _completed_run_path(result)
    resume_file = None
    if run_dir is not None:
        for candidate in ("FINAL_RESUME_OUTPUT.txt", "outputs/resume.md", "resume.md"):
            p = run_dir / candidate
            if p.is_file():
                resume_file = str(p)
                break

    success = result.get("status") == "SUCCESS"
    payload = {
        "status": result.get("status", "FAIL"),
        "mode": result.get("mode", "live"),
        "outcome": result.get("outcome_label", ""),
        "run_dir": str(result.get("artifact_dir") or ""),
        "exit_code": 0 if success else 1,
        "resume_artifact": resume_file,
        "evaluation": _inline_evaluations(result),
        "runtime_details": _runtime_details(result),
    }
    print(json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True), flush=True)


def _stage_duration_seconds(stage: dict[str, Any]) -> float | None:
    """Wall-clock seconds between a stage record's started/finished UTC timestamps, if both exist."""
    from datetime import datetime

    started, finished = stage.get("started_at_utc"), stage.get("finished_at_utc")
    if not (isinstance(started, str) and isinstance(finished, str)):
        return None
    try:
        delta = datetime.fromisoformat(finished) - datetime.fromisoformat(started)
    except ValueError:
        return None
    return max(0.0, delta.total_seconds())


def _print_result(result: dict[str, Any]) -> None:
    print(
        "APPS_RG "
        f"status={result.get('status', 'FAIL')} "
        f"mode={result.get('mode', '')} "
        f"outcome={result.get('outcome_label', '')} "
        f"run_dir={result.get('artifact_dir', '')}",
        flush=True,
    )
    repository = result.get("repository")
    if isinstance(repository, dict):
        print(
            "CODE "
            f"root={repository.get('repository_root', '')} "
            f"branch={repository.get('branch', '')} "
            f"commit={repository.get('commit_sha', '')} "
            f"on_local_main={repository.get('head_is_ancestor_of_local_main', False)} "
            f"dirty={repository.get('worktree_dirty', False)}",
            flush=True,
        )
    for stage in result.get("stages", []):
        if not isinstance(stage, dict):
            continue
        line = f"{stage.get('stage', '?')} {stage.get('status', '?')}"
        duration_s = _stage_duration_seconds(stage)
        if duration_s is not None:
            line += f" {duration_s:.1f}s"
        if stage.get("error"):
            line += f" {stage['error']}"
        print(line, flush=True)
    for name, provider in (result.get("providers") or {}).items():
        if not isinstance(provider, dict):
            continue
        print(
            f"PROVIDER {name} {provider.get('provider', '')} "
            f"{provider.get('observed_model', '')} {provider.get('status', '')}",
            flush=True,
        )
    evaluation = result.get("evaluation")
    if isinstance(evaluation, dict):
        print(
            f"EVALUATION {evaluation.get('verdict', '')} score={evaluation.get('score', '')}",
            flush=True,
        )
    if result.get("error"):
        print(f"APPS_RG_ERROR {result['error']}", file=sys.stderr, flush=True)
    _print_inline_run_outputs(result)


def _print_evaluation(report: dict[str, Any]) -> None:
    print(f"APPS_RG_EVAL status={report.get('status', 'FAIL')} run_dir={report.get('run_dir', '')}")
    print(json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True))


def _read_product_artifact(run_dir: Path, artifact: str) -> str:
    artifacts = {
        "resume": ("FINAL_RESUME_OUTPUT.txt", "outputs/resume.md", "resume.md"),
        "email": ("outputs/outreach_email.md", "outreach_email.md"),
        "research": (
            "research/delegated_briefing.txt",
            "research/delegated_briefing.json",
            "research.md",
        ),
        "summary": (
            "apps_rg_mandatory_output_commit_manifest.json",
            "run_manifest.json",
            "apps_rg_output_manifest.json",
            "apps_rg_e2e_terminal_manifest.json",
            "run_summary.json",
        ),
    }
    if artifact == "evaluation":
        return json.dumps(_evaluate_product_run(run_dir), ensure_ascii=False, indent=2, sort_keys=True)
    for candidate in artifacts[artifact]:
        path = run_dir / candidate
        if path.is_file():
            return path.read_text(encoding="utf-8")
    raise ValueError(f"artifact {artifact!r} was not written for {run_dir}")


def _dispatch_product_from_cli(args: argparse.Namespace) -> dict[str, Any]:
    """Read the CLI inputs and run the whole-run dispatch; returns its raw result (no evaluation)."""
    sys.stderr.write(
        f"[resume_engine] Target Company: {args.target_company} | Role: {args.target_role}\n"
    )
    sys.stderr.write("[resume_engine] Initializing inputs and governed pipeline...\n")
    sys.stderr.flush()
    jd_text = _read_input_text(args.jd, default_path=_DEFAULT_JD_PATH, label="job description")
    resume_text = _read_input_text(args.resume, default_path=_DEFAULT_RESUME_PATH, label="base resume")
    brief_text = ""
    if getattr(args, "briefing", ""):
        brief_path = Path(str(args.briefing).strip()).expanduser()
        if brief_path.is_file():
            brief_text = brief_path.read_text(encoding="utf-8")
        else:
            brief_text = str(args.briefing).strip()
    dispatch_kwargs: dict[str, Any] = {
        "target_company": args.target_company,
        "target_role": args.target_role,
        "jd": jd_text,
        "job_description_text": jd_text,
        "source_resume_text": resume_text,
        "artifact_dir": args.artifact_dir,
    }
    if brief_text:
        dispatch_kwargs["manual_brief"] = brief_text
    from apps_rg.runtime.env_bootstrap import temporary_env_override
    from apps_rg.runtime.providers.wallclock_http_guard import (
        SECTION_RUN_BUDGET_ENV,
        WHOLE_RUN_DEADLINE_ENV,
        resolve_section_run_timeout_s,
    )

    cache_env_updates: dict[str, str | None] = {}
    if getattr(args, "no_cache", False):
        cache_env_updates["APPS_RG_NO_CACHE"] = "1"
        cache_env_updates["APPS_RG_REQUIRE_FRESH_RUN"] = "1"
    from apps_rg.runtime.env_bootstrap import get_env_str

    cli_timeout = getattr(args, "timeout", None)
    env_timeout_raw = get_env_str("APPS_RG_WHOLE_RUN_TIMEOUT_SECONDS", "").strip()
    if cli_timeout is not None and float(cli_timeout) > 0:
        whole_timeout_s = float(cli_timeout)
    elif env_timeout_raw:
        whole_timeout_s = max(5.0, float(env_timeout_raw))
    else:
        whole_timeout_s = resolve_section_run_timeout_s()
    if not get_env_str(WHOLE_RUN_DEADLINE_ENV, "").strip():
        # Defer starting WHOLE_RUN_DEADLINE_ENV until after apps_research completes
        # so pre-U0 research latency never starves Phase 1 section generation.
        cache_env_updates[SECTION_RUN_BUDGET_ENV] = f"{whole_timeout_s:.6f}"
    with temporary_env_override(cache_env_updates):
        return dict(run_canonical_apps_rg_from_cli_primitives(**dispatch_kwargs))


def _run_product_from_cli(args: argparse.Namespace) -> dict[str, Any]:
    result = _dispatch_product_from_cli(args)
    sys.stderr.write("[resume_engine] Evaluating product output and receipts...\n")
    sys.stderr.flush()
    out = dict(result)
    product_evaluation = _inline_evaluations(out)
    # The post-X3 completion receipt, bound whole-run X3 result, and Apps Eval
    # record are the final product authority.  The dispatch return is an
    # intermediate transport summary and can retain an earlier advisory state
    # (for example, an L6 observation) after the final authority artifacts
    # have authorized the product.
    success = product_evaluation.get("status") == "PASS"
    if success:
        out["canonical_exit_status"] = out.get("exit_status")
        out["canonical_outcome_authorized"] = out.get("outcome_authorized")
        out["exit_status"] = "success"
        out["outcome_authorized"] = True
        out["pipeline_complete"] = True
        out["product_authorized"] = True
        out["authority_source"] = "post_x3_completion_and_apps_eval"
    out["status"] = "SUCCESS" if success else "BLOCKED"
    out["mode"] = "live"
    out["outcome_label"] = (
        "GOVERNED_PRODUCT_AUTHORIZED" if success else "GOVERNED_PRODUCT_NOT_AUTHORIZED"
    )
    return out


_LAST_IDE_CLI_PREFLIGHT_RECEIPT: dict[str, Any] | None = None


def _run_preflight(prog: str, json_out: bool = False) -> int | None:
    global _LAST_IDE_CLI_PREFLIGHT_RECEIPT
    _LAST_IDE_CLI_PREFLIGHT_RECEIPT = None
    try:
        from agents.live_preflight import _is_test_mode, assert_engine_live_preflight

        assert_engine_live_preflight(prog, providers=("ide_cli",))
        if not _is_test_mode():
            from apps_rg.runtime.judges.x1d_ide_cli import verify_ide_cli_preflight
            from apps_rg.runtime.providers.ide_cli_generation import (
                cli_drafting_unavailable_reason,
                uses_cli_drafting,
            )

            env = snapshot_process_env()
            receipt = dict(verify_ide_cli_preflight(env))
            if uses_cli_drafting(env):
                reason = cli_drafting_unavailable_reason(env)
                if reason:
                    raise RuntimeError(f"Claude CLI drafting preflight failed: {reason}")
                receipt["cli_drafting_ready"] = True
            _LAST_IDE_CLI_PREFLIGHT_RECEIPT = receipt
        return None
    except ImportError as err:
        if json_out:
            print(json.dumps({"status": "FAILED", "error": f"Preflight import failure: {err}"}, indent=2), flush=True)
        sys.stderr.write(f"[{prog}] FATAL: Preflight module import failed:\n{err}\n")
        return 2
    except Exception as exc:
        if json_out:
            print(json.dumps({"status": "FAILED", "error": str(exc)}, indent=2), flush=True)
        sys.stderr.write(f"[{prog}] Preflight Credential Failure:\n{exc}\n")
        return 2


def main(argv: list[str] | None = None, prog: str | None = None) -> int:
    """Run the sole supported resume workflow or its inspection actions.

    Deprecated: Prefer 'python -m resume_engine' or 'resume-engine'.
    Delegates to resume_engine.cli.main.
    """
    from resume_engine.cli import main as unified_main

    return unified_main(argv=argv, prog=prog or "python -m apps_rg")


if __name__ == "__main__":
    raise SystemExit(main())
