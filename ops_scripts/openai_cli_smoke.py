#!/usr/bin/env python3
"""Live smoke for the keyless OpenAI CLI judge transport: one small schema-bound judge call per model.

Usage:
  .venv/bin/python ops_scripts/openai_cli_smoke.py --model <approved slug> [--model <approved slug> ...]
      [--effort low] [--timeout 180] [--json-out receipt.json]

Each call goes through ``infrastructure.sdks_mcps.openai_cli_transport.run_openai_cli``, which already fails
closed on a tool item, a file written into its working directory, a schema mismatch or zero output tokens.
The smoke also checks the verdict on a claim whose answer is known. It prints model, latency, token usage,
tool items and files written per model, and exits 1 when any check fails (2 on bad arguments).
"""
from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Callable, Sequence
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

_REPO_ROOT = str(Path(__file__).resolve().parents[1])
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)

from infrastructure.sdks_mcps.openai_cli_transport import (  # noqa: E402
    OPENAI_CLI_EFFORTS,
    DEFAULT_OPENAI_CLI_EFFORT,
    OpenAICliUnavailable,
    OpenAICliResult,
    OpenAICliStrayFileError,
    OpenAICliToolUseError,
    OpenAICliTransportError,
    openai_cli_identity,
    run_openai_cli,
)
from infrastructure.sdks_mcps.drafting_model_ssot import (  # noqa: E402
    APPROVED_OPENAI_CLI_JUDGE_MODELS,
    UnapprovedJudgeModelError,
)

SMOKE_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "verdict": {"type": "string", "enum": ["pass", "fail"]},
        "reason": {"type": "string"},
    },
    "required": ["verdict", "reason"],
    "additionalProperties": False,
}
SMOKE_PROMPT = (
    "You are a strict judge. Claim: the sentence \"Led a team of 12 engineers\" states a team size. "
    "Return verdict \"pass\" if the claim is true, otherwise \"fail\", and a one-sentence reason."
)
SMOKE_EXPECTED_VERDICT = "pass"

Runner = Callable[..., OpenAICliResult]


def smoke_one(
    model: str,
    *,
    effort: str = DEFAULT_OPENAI_CLI_EFFORT,
    timeout_s: int = 180,
    runner: Runner = run_openai_cli,
) -> dict[str, Any]:
    """Run one judge call and return its receipt; ``ok`` is False when any check failed."""
    record: dict[str, Any] = {
        "model": model,
        "effort": effort,
        "ok": False,
        "latency_s": None,
        "input_tokens": None,
        "cached_input_tokens": None,
        "output_tokens": None,
        "reasoning_output_tokens": None,
        "tool_items": None,
        "files_written": None,
        "verdict": None,
        "thread_id": None,
        "sign_in": {},
        "warnings": [],
        "error": None,
    }
    try:
        result = runner(SMOKE_PROMPT, model, json_schema=SMOKE_SCHEMA, effort=effort, timeout_s=timeout_s)
    except OpenAICliToolUseError as exc:
        record.update(error=f"{type(exc).__name__}: {exc}", tool_items="1+")
        return record
    except OpenAICliStrayFileError as exc:
        record.update(error=f"{type(exc).__name__}: {exc}", files_written="1+")
        return record
    except (OpenAICliTransportError, UnapprovedJudgeModelError) as exc:
        record["error"] = f"{type(exc).__name__}: {exc}"
        # A refused judge sign-in records only its plan type, domain, pass/fail and code.
        record["sign_in"] = dict(getattr(exc, "sign_in", {}) or {})
        return record
    usage = result.usage
    verdict = (result.structured_output or {}).get("verdict") if isinstance(result.structured_output, dict) else None
    record.update(
        latency_s=result.duration_seconds,
        input_tokens=usage.get("input_tokens"),
        cached_input_tokens=usage.get("cached_input_tokens"),
        output_tokens=usage.get("output_tokens"),
        reasoning_output_tokens=usage.get("reasoning_output_tokens"),
        tool_items=0,  # run_openai_cli raises OpenAICliToolUseError on any tool item
        files_written=0,  # run_openai_cli raises OpenAICliStrayFileError on any file in its working directory
        verdict=verdict,
        thread_id=result.thread_id,
        sign_in=dict(result.sign_in),
        warnings=list(result.warnings),
    )
    if verdict != SMOKE_EXPECTED_VERDICT:
        record["error"] = f"verdict {verdict!r} differs from the known answer {SMOKE_EXPECTED_VERDICT!r}"
        return record
    record["ok"] = True
    return record


def format_smoke_line(record: dict[str, Any]) -> str:
    """One human-readable line per model."""
    status = "PASS" if record.get("ok") else "FAIL"
    latency = record.get("latency_s")
    latency_txt = f"{latency:.2f}s" if isinstance(latency, (int, float)) else "n/a"
    line = (
        f"{status} model={record.get('model')} effort={record.get('effort')} latency={latency_txt} "
        f"input_tokens={record.get('input_tokens')} cached_input_tokens={record.get('cached_input_tokens')} "
        f"output_tokens={record.get('output_tokens')} tool_items={record.get('tool_items')} "
        f"files_written={record.get('files_written')} verdict={record.get('verdict')}"
    )
    if record.get("error"):
        line += f" error={record['error']}"
    return line


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Live smoke for the keyless OpenAI CLI judge transport.")
    parser.add_argument(
        "--model",
        action="append",
        required=True,
        help=f"approved OpenAI CLI judge model (repeatable): {', '.join(sorted(APPROVED_OPENAI_CLI_JUDGE_MODELS))}",
    )
    parser.add_argument("--effort", default=DEFAULT_OPENAI_CLI_EFFORT, choices=sorted(OPENAI_CLI_EFFORTS))
    parser.add_argument("--timeout", type=int, default=180, help="per-call timeout in seconds")
    parser.add_argument("--json-out", type=Path, default=None, help="also write the receipts to this JSON file")
    return parser


def main(argv: Sequence[str] | None = None, *, runner: Runner = run_openai_cli) -> int:
    args = build_parser().parse_args(argv)
    records = []
    for model in args.model:
        record = smoke_one(model, effort=args.effort, timeout_s=args.timeout, runner=runner)
        records.append(record)
        print(format_smoke_line(record), flush=True)
    failed = [r["model"] for r in records if not r["ok"]]
    print(f"SUMMARY: {len(records) - len(failed)}/{len(records)} passed" + (f"; failed: {failed}" if failed else ""))
    if args.json_out is not None:
        args.json_out.parent.mkdir(parents=True, exist_ok=True)
        receipt: dict[str, Any] = {"generated_at": datetime.now(timezone.utc).isoformat(), "records": records}
        if runner is run_openai_cli:
            # The CLI that ran: the real executable behind the ChatGPT app's wrapper (version and SHA-256).
            try:
                receipt["cli_identity"] = openai_cli_identity()
            except (OpenAICliUnavailable, OSError) as exc:
                receipt["cli_identity"] = {"error": f"{type(exc).__name__}: {exc}"}
        args.json_out.write_text(json.dumps(receipt, indent=2) + "\n", encoding="utf-8")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
