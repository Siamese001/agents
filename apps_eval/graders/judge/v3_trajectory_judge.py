"""Clean-Slate Judge v3 Runner for `agent_trace_and_calibration:agent_trajectory_governance`.

Separates Stage A deterministic trajectory preflight (unresolved errors, prompt injection,
empty trace) from Stage B atomic binary evaluation (`YES` / `NO` + verbatim `evidence_span`
on `NO`) over `RunTrace` tool-evidence packets via the keyless OpenAI CLI (`codex exec`).

The judge is Slot 1 of the shared OpenAI CLI judge pairing (``config/provider_profiles.yaml``
``openai_cli_judge_pairing``); its effort follows the profile's assurance tier (``standard`` ->
the pairing's standard tier, ``high_stakes`` / ``release_critical`` -> enhanced). The judge must
be an approved OpenAI CLI model and never the author's family, so an OpenAI CLI-authored trace is never
graded by the OpenAI CLI. The sealed scorecard records the model that was requested (never a claimed
served model) and the OpenAI CLI thread id in its ``conversation_id`` receipt field.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any, Mapping

from apps_eval.contracts.schemas import RunTrace
from apps_eval.graders.judge.preflight_lint import PreflightLintReceipt, run_preflight_lint
from apps_eval.graders.judge.v3_evaluator import (
    JudgeV3SchemaError,
    JudgeV3Scorecard,
    build_skipped_v3_scorecard,
    build_v3_evaluation_bundle,
    build_v3_response_schema,
    parse_and_seal_v3_verdict,
)
from apps_eval.graders.judge.v3_registry import JudgeRubricRegistryV3
from infrastructure.sdks_mcps.openai_cli_judge_pairing import OpenAICliJudgePin, load_openai_cli_judge_pairing

TRAJECTORY_PROFILE_ID = "agent_trace_and_calibration:agent_trajectory_governance"
TRAJECTORY_JUDGE_TRANSPORT_ENV = "AGENTS_TRAJECTORY_JUDGE_TRANSPORT"


def _pairing_path(repo_root: Path | None) -> Path | None:
    return Path(repo_root).resolve() / "config" / "provider_profiles.yaml" if repo_root is not None else None


def openai_cli_judge_tier_for_assurance(assurance_tier: str) -> str:
    """Map a Judge v3 assurance tier onto an OpenAI CLI pairing tier (standard stays standard; stricter is enhanced)."""
    return "standard" if str(assurance_tier or "").strip().lower() == "standard" else "enhanced"


def resolve_trajectory_judge_pin(assurance_tier: str = "standard", repo_root: Path | None = None) -> OpenAICliJudgePin:
    """The trajectory judge: pairing Slot 1 at the effort of the profile's assurance tier."""
    return load_openai_cli_judge_pairing(_pairing_path(repo_root)).slot1(openai_cli_judge_tier_for_assurance(assurance_tier))


def _default_trajectory_judge_model_id(repo_root: Path | None = None) -> str:
    return load_openai_cli_judge_pairing(_pairing_path(repo_root)).slot1_model


def build_trajectory_judge_packet(trace: RunTrace | Mapping[str, Any]) -> dict[str, Any]:
    """Project `RunTrace` into a cold-reader packet stripped of deterministic gate scores."""
    raw = trace.to_dict() if isinstance(trace, RunTrace) else dict(trace)
    return {
        "trace_id": str(raw.get("trace_id") or ""),
        "app_id": str(raw.get("app_id") or ""),
        "terminal_status": str(raw.get("terminal_status") or ""),
        "input_redacted": dict(raw.get("input_redacted") or {}),
        "output_summary": dict(raw.get("output_summary") or {}),
        "trajectory_steps": list(raw.get("trajectory_steps") or []),
    }


def run_trajectory_preflight(trace: RunTrace | Mapping[str, Any]) -> PreflightLintReceipt:
    """Stage A zero-token deterministic preflight for agent execution trajectories."""
    packet = build_trajectory_judge_packet(trace)
    return run_preflight_lint(
        json.dumps(packet, ensure_ascii=False, sort_keys=True),
        required_keys=("trace_id", "app_id", "terminal_status"),
        enforce_anti_ai_filter=False,
        forbid_prompt_injection=True,
    )


def evaluate_trajectory_governance_v3(
    trace: RunTrace | Mapping[str, Any],
    *,
    author_model_family: str = "anthropic",
    llm_raw_response: Mapping[str, Any] | str | None = None,
    judge_model_id: str | None = None,
    artifact_path: Path | None = None,
    verify_verbatim_in: str | None = None,
    repo_root: Path | None = None,
) -> tuple[PreflightLintReceipt, JudgeV3Scorecard]:
    """Execute Stage A preflight followed by Stage B Judge v3 sealing for `agent_trajectory_governance`."""
    packet = build_trajectory_judge_packet(trace)
    artifact_id = packet["trace_id"] or "trace-unknown"
    reg = JudgeRubricRegistryV3.load()
    bundle, profile, _prompt = build_v3_evaluation_bundle(
        profile_token=TRAJECTORY_PROFILE_ID,
        artifact_id=artifact_id,
        raw_input=packet,
        author_model_family=author_model_family,
        registry=reg,
        artifact_path=artifact_path,
        repo_root=repo_root,
    )
    preflight = run_trajectory_preflight(trace)
    if not preflight.passed:
        return preflight, build_skipped_v3_scorecard(
            bundle=bundle,
            profile=profile,
            rubric_sha256=reg.rubric_sha256,
            preflight_receipt=preflight,
        )
    if llm_raw_response is None:
        return preflight, build_skipped_v3_scorecard(
            bundle=bundle,
            profile=profile,
            rubric_sha256=reg.rubric_sha256,
            reason="SKIPPED_NO_LLM",
        )
    resolved_model = judge_model_id or _default_trajectory_judge_model_id(repo_root)
    corpus = verify_verbatim_in if verify_verbatim_in is not None else json.dumps(bundle.payload, ensure_ascii=False)
    scorecard = parse_and_seal_v3_verdict(
        llm_raw_response,
        bundle=bundle,
        profile=profile,
        rubric_sha256=reg.rubric_sha256,
        judge_model_id=resolved_model,
        artifact_disk_path=artifact_path,
        verify_verbatim_in=corpus,
    )
    return preflight, scorecard


def run_trajectory_ide_cli_judge(
    trace: RunTrace | Mapping[str, Any],
    *,
    author_model_family: str = "anthropic",
    openai_cli_bin: str | os.PathLike[str] | None = None,
    environ: Mapping[str, str] | None = None,
    repo_root: Path | None = None,
) -> tuple[PreflightLintReceipt, JudgeV3Scorecard]:
    """Execute keyless OpenAI CLI Judge v3 evaluation for `agent_trajectory_governance`."""
    from infrastructure.sdks_mcps.openai_cli_transport import (
        OPENAI_CLI_ENV_VAR,
        OpenAICliTransportError,
        openai_cli_ready,
        run_openai_cli_structured,
    )
    from infrastructure.sdks_mcps.drafting_model_ssot import UnapprovedJudgeModelError, assert_openai_cli_judge_model

    packet = build_trajectory_judge_packet(trace)
    reg = JudgeRubricRegistryV3.load()
    bundle, profile, prompt = build_v3_evaluation_bundle(
        profile_token=TRAJECTORY_PROFILE_ID,
        artifact_id=packet["trace_id"] or "trace-unknown",
        raw_input=packet,
        author_model_family=author_model_family,
        registry=reg,
        repo_root=repo_root,
    )
    preflight = run_trajectory_preflight(trace)
    if not preflight.passed:
        return preflight, build_skipped_v3_scorecard(
            bundle=bundle, profile=profile, rubric_sha256=reg.rubric_sha256, preflight_receipt=preflight
        )
    pin = resolve_trajectory_judge_pin(profile.assurance_tier, repo_root)
    try:
        assert_openai_cli_judge_model(pin.model, writer_family=author_model_family, context="apps_eval trajectory judge")
    except UnapprovedJudgeModelError:
        return preflight, build_skipped_v3_scorecard(
            bundle=bundle, profile=profile, rubric_sha256=reg.rubric_sha256, reason="BLOCKED_JUDGE_NOT_ORTHOGONAL"
        )
    from infrastructure.config.env_loader import snapshot_process_env

    env = snapshot_process_env() if environ is None else environ
    bin_path = str(openai_cli_bin or env.get(OPENAI_CLI_ENV_VAR) or "")
    ok, _ = openai_cli_ready(bin_path or None)
    if not ok:
        return preflight, build_skipped_v3_scorecard(
            bundle=bundle, profile=profile, rubric_sha256=reg.rubric_sha256, reason="BLOCKED_IDE_CLI_UNAVAILABLE"
        )
    try:
        res = run_openai_cli_structured(
            prompt,
            model=pin.model,
            json_schema=build_v3_response_schema(profile),
            effort=pin.effort,
            timeout_s=240,
            openai_cli_bin=bin_path or None,
        )
        raw_obj = res.structured_output if isinstance(res.structured_output, dict) else res.response
        card = parse_and_seal_v3_verdict(
            raw_obj,
            bundle=bundle,
            profile=profile,
            rubric_sha256=reg.rubric_sha256,
            judge_model_id=res.model_requested,
            verify_verbatim_in=json.dumps(bundle.payload, ensure_ascii=False),
            conversation_id=res.thread_id,
            usage={**dict(res.usage or {}), "effort": res.effort, "transport": res.transport},
        )
        return preflight, card
    except (OpenAICliTransportError, JudgeV3SchemaError, ValueError):
        return preflight, build_skipped_v3_scorecard(
            bundle=bundle, profile=profile, rubric_sha256=reg.rubric_sha256, reason="BLOCKED_IDE_CLI_CALL_FAILED"
        )


__all__ = [
    "TRAJECTORY_JUDGE_TRANSPORT_ENV",
    "TRAJECTORY_PROFILE_ID",
    "build_trajectory_judge_packet",
    "openai_cli_judge_tier_for_assurance",
    "evaluate_trajectory_governance_v3",
    "resolve_trajectory_judge_pin",
    "run_trajectory_ide_cli_judge",
    "run_trajectory_preflight",
]
