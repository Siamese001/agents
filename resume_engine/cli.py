"""Single unified CLI entrypoint for the governed resume pipeline.

Supports canonical subcommands:
  - run: Execute the canonical resume pipeline
  - eval: Re-evaluate an existing run without provider calls
  - show: Print an exact output artifact from a completed run
  - bootstrap: Materialize and index fact vectors
  - patch-run: Re-dispatch only failed lanes of an existing run
  - preflight: Validate provider API credentials and live readiness
  - models: Inspect resolved roles, model pins, and catalog digest
  - cache: Inspect application and semantic cache status
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path
from typing import Sequence

from resume_engine.cli_inspectors import (
    add_inspector_subparsers,
    build_run_flywheel_trace_kwargs,
    handle_cache as _handle_cache,
    handle_models as _handle_models,
    record_eval_flywheel_observation,
    terminate_cli_cleanly,
)

DEFAULT_TARGET_COMPANY = "Anthropic"
DEFAULT_TARGET_ROLE = "Manager of Applied AI Architecture, Partnerships"


def _whole_run_timeout_help() -> str:
    """``run --timeout`` help, stating the default the run really uses (read, never restated)."""
    from apps_rg.runtime.providers.wallclock_http_guard import (
        WHOLE_RUN_TIMEOUT_SSOT_PATH,
        configured_whole_run_timeout_s,
    )

    seconds = configured_whole_run_timeout_s()
    return (
        "Hard whole-run wall-clock timeout in seconds "
        f"(default: {seconds:g}s / {seconds / 60.0:g} minutes, from {WHOLE_RUN_TIMEOUT_SSOT_PATH})."
    )


def _build_parser(prog: str = "python -m resume_engine") -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog=prog,
        description=(
            "The single governed resume pipeline. Run the full live product flow, "
            "inspect a completed run, print artifacts, manage models, and verify preflight."
        ),
    )
    parser.add_argument("--version", action="version", version="resume_engine 1.0.0")
    parser.add_argument(
        "--l1-cognitive-treatment-arm",
        default="l1_v3_treatment",
        help="Apps RG-local experiment arm assignment.",
    )
    subparsers = parser.add_subparsers(dest="action", metavar="ACTION")

    # 1. run
    run_parser = subparsers.add_parser("run", help="run the canonical resume pipeline")
    run_parser.add_argument("--target-company", default=DEFAULT_TARGET_COMPANY)
    run_parser.add_argument("--target-role", default=DEFAULT_TARGET_ROLE)
    run_parser.add_argument(
        "--jd",
        default="",
        help="Optional JD file path or inline text. Defaults to canonical Anthropic JD.",
    )
    run_parser.add_argument(
        "--resume",
        default="",
        help="Optional base-resume JSON, Markdown, or text path. Defaults to canonical base resume.",
    )
    run_parser.add_argument(
        "--artifact-dir",
        default="",
        help="Optional fresh output directory beneath artifacts/apps_rg/runtime_proofs.",
    )
    run_parser.add_argument(
        "--briefing",
        default="",
        help="Optional briefing file path or inline text.",
    )
    run_parser.add_argument(
        "--json",
        action="store_true",
        default=False,
        help="Emit structured JSON output containing status, evaluation, and runtime details.",
    )
    run_parser.add_argument(
        "--no-cache",
        "--fresh",
        dest="no_cache",
        action="store_true",
        default=False,
        help="Bypass whole-run and section caches and force a fresh live generation run.",
    )
    run_parser.add_argument(
        "--timeout",
        type=float,
        default=None,
        help=_whole_run_timeout_help(),
    )
    run_parser.add_argument(
        "--refresh-research-brief",
        dest="refresh_research_brief",
        action="store_true",
        default=False,
        help="Write a fresh research brief for this job and replace its frozen brief.",
    )
    run_parser.add_argument(
        "--plan-only",
        dest="plan_only",
        action="store_true",
        default=False,
        help=(
            "Run the live pipeline through the pre-drafting plan check, write the plan and the "
            "check's receipt, and stop before any drafting (exit 0 pass, 10 plan check failed, "
            "11 plan could not be built, 12 setup failed, 13 a model call was blocked)."
        ),
    )
    run_parser.add_argument(
        "--forbid-model-calls",
        dest="forbid_model_calls",
        action="store_true",
        default=False,
        help="With --plan-only: block every model call, research stage included.",
    )

    freeze_parser = subparsers.add_parser(
        "freeze-research-brief",
        help=(
            "freeze a saved run's research brief and both of its judge verdicts for its job "
            "(no model call); later runs reuse it and skip retrieval and both judges"
        ),
    )
    freeze_parser.add_argument("--run-dir", required=True, help="Saved run directory.")
    freeze_parser.add_argument(
        "--replace",
        action="store_true",
        default=False,
        help="Replace the job's existing frozen brief.",
    )
    freeze_parser.add_argument(
        "--store-dir",
        default=None,
        help="Write the entry to this folder instead of the shared frozen-brief store.",
    )

    # 2. eval
    eval_parser = subparsers.add_parser(
        "eval", help="re-evaluate an existing run without a provider call"
    )
    eval_parser.add_argument(
        "--run-dir", required=True, help="Completed run directory."
    )
    eval_parser.add_argument(
        "--record-flywheel",
        action=argparse.BooleanOptionalAction,
        default=True,
        help="Record read-only evaluation observation into the EvalFlywheelEngine (default: true).",
    )
    eval_parser.add_argument(
        "--json",
        action="store_true",
        default=False,
        help="Emit pure structured JSON evaluation output.",
    )

    # 3. show
    show_parser = subparsers.add_parser(
        "show", help="print an exact output artifact from a completed run"
    )
    show_parser.add_argument(
        "--run-dir", required=True, help="Completed run directory."
    )
    show_parser.add_argument(
        "--artifact",
        required=True,
        choices=("resume", "email", "research", "summary", "evaluation"),
        help="Artifact to print exactly.",
    )

    # 4. bootstrap
    bootstrap_parser = subparsers.add_parser(
        "bootstrap", help="materialize and index fact vectors"
    )
    bootstrap_parser.add_argument(
        "bootstrap_args",
        nargs=argparse.REMAINDER,
        help="Arguments forwarded to fact_vectors_bootstrap CLI.",
    )

    # 5. patch-run
    patch_parser = subparsers.add_parser(
        "patch-run", help="re-dispatch only failed lanes of an existing run"
    )
    patch_parser.add_argument(
        "--run-dir",
        default="",
        help="Run directory to patch.",
    )
    patch_parser.add_argument(
        "patch_args",
        nargs=argparse.REMAINDER,
        help="Additional arguments forwarded to patch_run.",
    )

    # 6-9. preflight, models, cache, doctor
    add_inspector_subparsers(subparsers)

    return parser


def _normalize_argv(argv: Sequence[str] | None) -> list[str]:
    values = list(sys.argv[1:] if argv is None else argv)
    if not values:
        return ["run"]
    if values[0] in {"-h", "--help", "-v", "--version"}:
        return values

    if values[0] == "--patch-run" or values[0].startswith("--patch-run="):
        if values[0] == "--patch-run":
            target = values[1] if len(values) > 1 else ""
            remainder = values[2:] if len(values) > 2 else []
            return ["patch-run", "--run-dir", target, *remainder]
        target = values[0].split("=", 1)[1]
        return ["patch-run", "--run-dir", target, *values[1:]]

    known_actions = {
        "run",
        "eval",
        "show",
        "bootstrap",
        "patch-run",
        "preflight",
        "model-free-preflight",
        "models",
        "cache",
        "doctor",
        "freeze-research-brief",
    }
    if values[0] not in known_actions and values[0].startswith("-"):
        return ["run", *values]
    return values


def _enforce_gate_order(
    prog: str,
    args: argparse.Namespace,
    *,
    requires_preflight: bool = False,
) -> int | None:
    """Enforce mandatory gate order across all subcommands."""
    from apps_rg.runtime.env_bootstrap import (
        apply_route_signing_posture,
        bootstrap_apps_rg_env,
    )
    from apps_rg.runtime.live_judge_only_guard import assert_production_runtime

    bootstrap_apps_rg_env()
    if getattr(args, "action", "") in {"run", "patch-run", "eval"} or not getattr(args, "action", ""):
        os.environ.setdefault("APPS_RG_ROUTE_SIGNING_POSTURE", "ephemeral_dev")
    apply_route_signing_posture()

    if requires_preflight:
        assert_production_runtime(context=prog, args=args)
        from apps_rg.__main__ import _run_preflight

        json_out = getattr(args, "json", False)
        pf = _run_preflight(prog, json_out=json_out)
        if pf is not None:
            return pf
    return None


def _enforce_code_origin(action: str) -> int | None:
    """Refuse a provider run whose imported apps_rg code belongs to another checkout.

    Worktrees share the main checkout's .venv, whose editable finder maps apps_rg to main, so a
    worktree run silently executes main's code and data unless PYTHONPATH points at the worktree.
    """
    from apps_rg.runtime.cli_exit_codes import EXIT_CONFIG_ERROR
    from apps_rg.runtime.code_origin import ALLOW_FOREIGN_CODE_ROOT_ENV, detect_code_origin_mismatch

    if os.environ.get(ALLOW_FOREIGN_CODE_ROOT_ENV) == "1":
        return None
    mismatch = detect_code_origin_mismatch()
    if mismatch is None:
        return None
    print(f"[resume_engine] {action} refused: {mismatch.describe()}", file=sys.stderr, flush=True)
    print(f"[resume_engine] fix: {mismatch.remediation}", file=sys.stderr, flush=True)
    print(f"[resume_engine] override (intentional cross-checkout run): {ALLOW_FOREIGN_CODE_ROOT_ENV}=1", file=sys.stderr, flush=True)
    return EXIT_CONFIG_ERROR


def main(argv: list[str] | None = None, prog: str | None = None) -> int:
    """Sole public unified CLI entrypoint for resume_engine."""
    raw_argv = list(sys.argv[1:] if argv is None else argv)

    if prog is None:
        if len(sys.argv) > 0 and "resume_engine" in sys.argv[0]:
            prog = "python -m resume_engine"
        elif len(sys.argv) > 0 and "apps_rg" in sys.argv[0]:
            prog = "python -m apps_rg"
        elif len(sys.argv) > 0 and "resume_graph_engine" in sys.argv[0]:
            prog = "python -m resume_graph_engine"
        else:
            prog = "resume-engine"

    normalized = _normalize_argv(raw_argv)
    parser = _build_parser(prog=prog)
    args = parser.parse_args(normalized)

    action = getattr(args, "action", "") or "run"

    is_provider_action = action in {"run", "bootstrap", "patch-run", "preflight"}
    if action in {"run", "patch-run", "model-free-preflight"}:
        origin_rc = _enforce_code_origin(action)
        if origin_rc is not None:
            return origin_rc

    if action == "run" and getattr(args, "forbid_model_calls", False) and not getattr(args, "plan_only", False):
        parser.error("--forbid-model-calls needs --plan-only")
    if action == "run" and getattr(args, "plan_only", False):
        # Plan-only drafts and judges nothing, so the drafting/judging provider preflight is skipped;
        # the run's own e2e preflight and the model-call tripwire still apply.
        gate_rc = _enforce_gate_order(prog, args, requires_preflight=False)
        if gate_rc is not None:
            return gate_rc
        if getattr(args, "refresh_research_brief", False):
            from apps_research.engines.company_brief.frozen_brief import REFRESH_FROZEN_BRIEF_ENV

            os.environ[REFRESH_FROZEN_BRIEF_ENV] = "1"
        from apps_rg.runtime.plan_only.cli import run_plan_only

        return int(run_plan_only(args, prog=prog))

    gate_rc = _enforce_gate_order(prog, args, requires_preflight=is_provider_action)
    if gate_rc is not None:
        return gate_rc

    if action == "run":
        import time as _time

        from apps_rg.__main__ import (
            _print_json_result,
            _print_result,
            _run_product_from_cli,
        )

        if getattr(args, "refresh_research_brief", False):
            from apps_research.engines.company_brief.frozen_brief import REFRESH_FROZEN_BRIEF_ENV

            os.environ[REFRESH_FROZEN_BRIEF_ENV] = "1"
        _t0 = _time.perf_counter()
        result = _run_product_from_cli(args)
        _elapsed_ms = round((_time.perf_counter() - _t0) * 1000.0, 2)
        if getattr(args, "json", False):
            _print_json_result(result)
        else:
            _print_result(result)
        print(f"[resume_engine] run finished in {_elapsed_ms / 1000.0:.1f}s", file=sys.stderr, flush=True)
        from infrastructure.config.env_loader import get_env_str

        if ("pytest" not in sys.modules and not os.environ.get("PYTEST_CURRENT_TEST")) or get_env_str("AGENTS_TRACE_IN_PYTEST") == "1":
            try:
                from agents.observability.flywheel_sync_hook import sync_flywheel_after_run
                from agents.observability.trace_collector import emit_post_run_trace_safe

                emit_post_run_trace_safe(**build_run_flywheel_trace_kwargs(args, result, _elapsed_ms))
                sync_flywheel_after_run()
            except (ImportError, OSError, ValueError, RuntimeError):  # guardian: allow-silent-swallow -- observer-only trace hook must never fail resume run
                pass
        return 0 if result.get("status") == "SUCCESS" else 1

    if action == "eval":
        import time as _time

        from apps_rg.__main__ import _evaluate_product_run, _print_evaluation

        _t0 = _time.perf_counter()
        run_path = Path(args.run_dir).expanduser().resolve()
        report = _evaluate_product_run(run_path)
        _elapsed_ms = round((_time.perf_counter() - _t0) * 1000.0, 2)
        report["run_dir"] = str(run_path)
        if getattr(args, "json", False):
            print(json.dumps(report, indent=2, sort_keys=True))
        else:
            _print_evaluation(report)
        from infrastructure.config.env_loader import get_env_str

        if getattr(args, "record_flywheel", True) and (
            ("pytest" not in sys.modules and not os.environ.get("PYTEST_CURRENT_TEST"))
            or get_env_str("AGENTS_TRACE_IN_PYTEST") == "1"
        ):
            try:
                from agents.observability.flywheel_sync_hook import sync_flywheel_after_run
                from agents.observability.trace_collector import emit_post_run_trace_safe

                emit_post_run_trace_safe(**record_eval_flywheel_observation(run_path, report, _elapsed_ms))
                sync_flywheel_after_run()
            except (ImportError, OSError, ValueError, RuntimeError):  # guardian: allow-silent-swallow -- observer-only flywheel hook must never fail resume eval
                pass
        return 0 if report.get("status") == "PASS" else 1

    if action == "show":
        from apps_rg.__main__ import _read_product_artifact

        run_path = Path(args.run_dir).expanduser().resolve()
        content = _read_product_artifact(run_path, args.artifact)
        sys.stdout.write(content)
        return 0

    if action == "bootstrap":
        from apps_rg.runtime.fact_vectors_bootstrap import run_bootstrap_cli

        sub_args = getattr(args, "bootstrap_args", [])
        return int(run_bootstrap_cli(sub_args))

    if action == "patch-run":
        from apps_rg.runtime.orchestration.patch_run import main as patch_main

        run_dir = getattr(args, "run_dir", "")
        extra_args = list(getattr(args, "patch_args", []))
        call_args: list[str] = []
        if run_dir:
            call_args.append(run_dir)
        call_args.extend(extra_args)
        return patch_main(call_args)

    if action == "preflight":
        from apps_rg.__main__ import _LAST_IDE_CLI_PREFLIGHT_RECEIPT

        ide_receipt = _LAST_IDE_CLI_PREFLIGHT_RECEIPT or {}
        if getattr(args, "json", False):
            payload: dict[str, object] = {
                "status": "PASS",
                "message": "Preflight credentials and live readiness validated.",
            }
            if ide_receipt:
                payload["ide_cli"] = ide_receipt
            print(json.dumps(payload, indent=2))
        else:
            verified = ide_receipt.get("verified_models") or []
            if verified:
                print(
                    f"[{prog}] Preflight check PASSED. "
                    f"OpenAI CLI judge pins verified as approved OpenAI CLI models: {', '.join(str(m) for m in verified)}"
                )
            else:
                print(f"[{prog}] Preflight check PASSED.")
        return 0

    if action == "model-free-preflight":
        from apps_rg.runtime.model_free_preflight.cli import run as run_model_free_preflight

        return int(run_model_free_preflight(args))

    if action == "freeze-research-brief":
        from apps_rg.integrations.frozen_research_brief import freeze_research_brief_from_run_dir

        receipt = freeze_research_brief_from_run_dir(
            args.run_dir, replace=bool(args.replace), store_dir=args.store_dir
        )
        print(json.dumps(receipt, indent=2, sort_keys=True))
        return 0 if receipt.get("status") in {"FROZEN", "ALREADY_FROZEN", "REUSED"} else 1

    if action == "models":
        return _handle_models(args)

    if action == "cache":
        return _handle_cache(args)

    if action == "doctor":
        from apps_rg.runtime.doctor import run_doctor_cli

        sub_args: list[str] = []
        if getattr(args, "strict", False):
            sub_args.append("--strict")
        if getattr(args, "json", False):
            sub_args.append("--json")
        extra = getattr(args, "doctor_args", [])
        if extra:
            sub_args.extend(list(extra))
        return int(run_doctor_cli(sub_args))

    parser.error(f"unsupported action: {action!r}")
    return 2


if __name__ == "__main__":
    terminate_cli_cleanly(main())
