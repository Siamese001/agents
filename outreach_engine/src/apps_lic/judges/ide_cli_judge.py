"""Keyless OpenAI CLI Judge v3 adapter for the Outreach Engine single-draft and multi-touch judges.

Enforces Clean-Slate Judge v3 across Outreach single-draft and multi-touch sequence judging:
1. Cold-read takeaway generated FIRST before atomic `YES` / `NO` checks.
2. Mandatory non-empty verbatim `evidence_span` on every `NO` check.
3. Mechanical `passed` (`all(critical == YES) and sum(passed_weights) >= pass_threshold`)
   and `normalized_unit_score` in `[0.0, 1.0]` (`None` when `llm_judge_executed=False`).
4. Claude drafts, OpenAI CLI judges (`INV-CLAUDE-CLI-DRAFTING-OPENAI-CLI-JUDGING`): every judge is an approved OpenAI CLI model
   taken from the shared judge pairing (through the outreach profiles' ``pairing_role``), never the writer's
   family. The two X1D judges are two independent calls (separate ephemeral OpenAI CLI threads) and may use the same
   approved model (operator decision 12/20/2026). Calls run on the keyless headless OpenAI CLI (``codex exec``)
   and fail closed to BLOCKED; the reasoning effort is the pairing's effort for the judge's slot and tier (a
   quota backup keeps it, and is used only when it is a different model from the slot's own).

Receipts record the requested model, effort, OpenAI CLI thread id, usage and transport ``openai_cli``. The OpenAI CLI
does not report the served model, so no receipt claims one.
"""
from __future__ import annotations

from dataclasses import dataclass, field
import json
import os
from pathlib import Path
import sys
from typing import Any, Mapping, Sequence

from apps_eval.graders.judge.v3_evaluator import (
    JudgeV3SchemaError,
    build_v3_response_schema,
    verify_verbatim_failure_span,
)
from apps_eval.graders.judge.v3_registry import JudgeProfileV3, JudgeRubricRegistryV3, render_v3_judge_visible_rubric
from apps_lic.runtime.model_registry import OutreachModelPin, OutreachModelRegistry, OutreachModelRegistryError
from infrastructure.sdks_mcps.openai_cli_transport import (
    OPENAI_CLI_ENV_VAR,
    TRANSPORT_ID as OPENAI_CLI_TRANSPORT_ID,
    OpenAICliOutputInvalidError,
    OpenAICliTransportError,
    openai_cli_ready,
    is_openai_cli_model_quota_cooled_down,
    is_openai_cli_quota_error,
    mark_openai_cli_model_quota_exhausted,
    run_openai_cli_structured,
)
from infrastructure.sdks_mcps.drafting_model_ssot import (
    WRITER_MODEL_FAMILY,
    CommercialLLMEgressBlocked,
    UnapprovedJudgeModelError,
    assert_openai_cli_judge_model,
    assert_openai_cli_judge_panel,
)

LIC_JUDGE_TRANSPORT_ENV = "APPS_LIC_JUDGE_TRANSPORT"
LIC_JUDGE_TIMEOUT_ENV = "APPS_LIC_IDE_CLI_JUDGE_TIMEOUT_S"
DEFAULT_LIC_JUDGE_TIMEOUT_S = 420
_VALID_TRANSPORTS = frozenset({"ide_cli", "deterministic"})
X1D_PRIMARY_ROLE = "x1d_proof_judge_primary"
X1D_SECONDARY_ROLE = "x1d_proof_judge_secondary"
RUBRIC_PANEL_ROLE = "rubric_judge_panel"


class LicIdeCliJudgeConfigError(RuntimeError):
    """Raised when Outreach OpenAI CLI judge configuration is missing or invalid (fail closed)."""


def _sequence_v3_profile() -> JudgeProfileV3:
    return JudgeRubricRegistryV3.load().get_profile("outreach_sequence:outreach_multi_touch_sequence")


def _single_draft_v3_profile() -> JudgeProfileV3:
    return JudgeRubricRegistryV3.load().get_profile("outreach_sequence:outreach_single_draft")


OUTREACH_X1D_JUDGE_SCHEMA: dict[str, Any] = build_v3_response_schema(_sequence_v3_profile())
OUTREACH_PANEL_JUDGE_SCHEMA: dict[str, Any] = build_v3_response_schema(_single_draft_v3_profile())


@dataclass(frozen=True)
class LicIdeCliJudgeResult:
    """Model-backed or fail-closed BLOCKED Judge v3 receipt from one keyless OpenAI CLI judge slot.

    ``slot_model`` is the pairing model configured for the slot; ``model_requested`` is the model sent on the
    call whose verdict this is (a quota backup after failover), or the slot model when no call ran.
    """

    slot: str
    slot_model: str
    model_requested: str
    effort: str
    provider_family: str
    transport: str = OPENAI_CLI_TRANSPORT_ID
    evaluator_mode: str = "MODEL_BACKED"
    llm_judge_executed: bool = True
    provider_blocked: bool = False
    score: float = 0.0
    normalized_unit_score: float | None = 0.0
    passed: bool = False
    dimension_scores: dict[str, float] = field(default_factory=dict)
    checks: dict[str, dict[str, Any]] = field(default_factory=dict)
    rationale: str = ""
    violations: tuple[str, ...] = ()
    thread_id: str | None = None
    usage: dict[str, Any] = field(default_factory=dict)
    exact_provider_error: str | None = None
    quota_failover_attempts: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return {
            "slot": self.slot,
            "slot_model": self.slot_model,
            "model_requested": self.model_requested,
            "effort": self.effort,
            "provider_family": self.provider_family,
            "transport": self.transport,
            "evaluator_mode": self.evaluator_mode,
            "llm_judge_executed": self.llm_judge_executed,
            "provider_blocked": self.provider_blocked,
            "score": round(float(self.score), 4),
            "normalized_unit_score": self.normalized_unit_score,
            "passed": self.passed,
            "dimension_scores": {k: round(float(v), 4) for k, v in self.dimension_scores.items()},
            "checks": dict(self.checks),
            "rationale": self.rationale,
            "violations": list(self.violations),
            "thread_id": self.thread_id,
            "usage": dict(self.usage),
            "exact_provider_error": self.exact_provider_error,
            "quota_failover_attempts": list(self.quota_failover_attempts),
        }


def _judging_cfg(config_path: Path | str | None = None) -> dict[str, Any]:
    cfg = OutreachModelRegistry.get_profiles(config_path).get("ide_cli_judging") or {}
    return dict(cfg) if isinstance(cfg, Mapping) else {}


def resolve_lic_judge_transport(
    explicit_transport: str | None = None,
    *,
    environ: Mapping[str, str] | None = None,
    config_path: Path | str | None = None,
) -> str:
    if explicit_transport is not None and str(explicit_transport).strip():
        val = str(explicit_transport).strip().lower()
    else:
        from infrastructure.config.env_loader import snapshot_process_env

        env = snapshot_process_env() if environ is None else environ
        env_val = str(env.get(LIC_JUDGE_TRANSPORT_ENV) or "").strip().lower()
        if env_val:
            val = env_val
        elif config_path is not None:
            val = str(_judging_cfg(config_path).get("transport") or "deterministic").strip().lower()
        else:
            in_pytest = bool(env.get("PYTEST_CURRENT_TEST") or "pytest" in sys.modules)
            cli_var = str(_judging_cfg(None).get("cli_env_var") or OPENAI_CLI_ENV_VAR)
            cli_bin = str(env.get(cli_var) or "").strip()
            if not in_pytest or (cli_bin and openai_cli_ready(cli_bin)[0]):
                val = str(_judging_cfg(None).get("transport") or "deterministic").strip().lower()
            else:
                val = "deterministic"
    if val == "external_api":
        raise CommercialLLMEgressBlocked("apps_lic judge transport external_api")
    if val not in _VALID_TRANSPORTS:
        raise LicIdeCliJudgeConfigError(f"Unknown Outreach judge transport {val!r}; expected {sorted(_VALID_TRANSPORTS)}")
    return val


def _writer_family(drafter_family: str) -> str:
    return OutreachModelRegistry.normalize_provider_family(drafter_family or WRITER_MODEL_FAMILY)


def assert_outreach_judge_models(models: Sequence[str], *, drafter_family: str = WRITER_MODEL_FAMILY) -> tuple[str, ...]:
    """Fail closed unless every judge is an approved OpenAI CLI model outside the drafter's family."""
    maker = _writer_family(drafter_family)
    try:
        return tuple(assert_openai_cli_judge_model(m, writer_family=maker, context="outreach_engine judge") for m in models)
    except UnapprovedJudgeModelError as exc:
        raise LicIdeCliJudgeConfigError(f"Outreach judge rejected: {exc}") from exc


def _judge_pin(role: str, config_path: Path | str | None) -> OutreachModelPin:
    try:
        pin = OutreachModelRegistry.get_model_pin(role, config_path)
    except OutreachModelRegistryError as exc:
        raise LicIdeCliJudgeConfigError(str(exc)) from exc
    if not pin.pairing_role:
        raise LicIdeCliJudgeConfigError(
            f"Outreach judge profile {role!r} must name an OpenAI CLI judge pairing_role, not a model slug."
        )
    return pin


def _quota_backup_models(key: str, config_path: Path | str | None) -> list[str]:
    roles = _judging_cfg(config_path).get(key) or []
    if not isinstance(roles, Sequence) or isinstance(roles, (str, bytes)):
        raise LicIdeCliJudgeConfigError(f"ide_cli_judging.{key} must be a list of OpenAI CLI pairing roles.")
    try:
        models = [OutreachModelRegistry.resolve_pairing_pin(str(r), context=f"ide_cli_judging.{key}").model for r in roles]
    except OutreachModelRegistryError as exc:
        raise LicIdeCliJudgeConfigError(str(exc)) from exc
    return list(dict.fromkeys(models))


def resolve_lic_ide_judge_slots(
    drafter_family: str = WRITER_MODEL_FAMILY,
    *,
    config_path: Path | str | None = None,
) -> tuple[OutreachModelPin, OutreachModelPin, list[str], list[str]]:
    """Primary and secondary X1D judge pins plus each slot's quota backups (fail closed).

    Only an approved Claude writer is judged. Both judges and every backup are approved OpenAI CLI models outside the
    writer's family; the two judges are independent calls and may share a model. A backup equal to the slot's own
    model is no backup (the same model's quota is already spent), so it is dropped.
    """
    maker = _writer_family(drafter_family)
    if maker != WRITER_MODEL_FAMILY:
        raise LicIdeCliJudgeConfigError(
            f"Only an approved Claude writer ({WRITER_MODEL_FAMILY}) is judged; writer family {maker!r} has no judge slots."
        )
    primary = _judge_pin(X1D_PRIMARY_ROLE, config_path)
    secondary = _judge_pin(X1D_SECONDARY_ROLE, config_path)
    backups = _quota_backup_models("quota_backup_roles", config_path)
    try:
        assert_openai_cli_judge_panel((primary.model, secondary.model), writer_family=maker, context="outreach X1D proof judges")
    except UnapprovedJudgeModelError as exc:
        raise LicIdeCliJudgeConfigError(f"Outreach X1D judges rejected: {exc}") from exc
    assert_outreach_judge_models(backups, drafter_family=maker)
    p_backups = [m for m in backups if m != primary.model]
    s_backups = [m for m in backups if m != secondary.model]
    return primary, secondary, p_backups, s_backups


def _score_v3_payload(
    parsed: Mapping[str, Any],
    profile: JudgeProfileV3,
    pass_threshold: float,
    *,
    candidate_text: str | None = None,
) -> tuple[float, bool, dict[str, float], dict[str, dict[str, Any]], str, tuple[str, ...]]:
    takeaway = str(parsed.get("cold_read_takeaway") or "").strip()
    if len(takeaway) < 5:
        raise JudgeV3SchemaError("Judge v3 response requires non-empty 'cold_read_takeaway' first.")
    raw_checks = parsed.get("checks")
    if not isinstance(raw_checks, Mapping):
        raise JudgeV3SchemaError("Judge v3 response missing 'checks' mapping.")
    dim_scores: dict[str, float] = {}
    sealed_checks: dict[str, dict[str, Any]] = {}
    viols: list[str] = []
    passed_w = 0.0
    crit_veto = False
    for spec in profile.checks:
        entry = raw_checks.get(spec.id)
        if not isinstance(entry, Mapping):
            raise JudgeV3SchemaError(f"Missing atomic check '{spec.id}'.")
        v = str(entry.get("verdict") or "").strip().upper()
        if v not in {"YES", "NO"}:
            raise JudgeV3SchemaError(f"Check '{spec.id}' verdict must be YES or NO.")
        span = str(entry.get("evidence_span") or "").strip()
        if v == "NO":
            if len(span) < 3:
                raise JudgeV3SchemaError(f"Check '{spec.id}' answered NO without verbatim evidence_span.")
            if candidate_text is not None and not verify_verbatim_failure_span(
                span,
                candidate_text=candidate_text,
                min_chars=3,
                require_substring_match=True,
            ):
                raise JudgeV3SchemaError(
                    f"Check '{spec.id}' failure evidence_span {span!r} not found verbatim in candidate text."
                )
            dim_scores[spec.id] = 0.0
            viols.append(f"{spec.id} [{spec.failure_tag}]: {span}")
            if spec.critical:
                crit_veto = True
        else:
            dim_scores[spec.id] = 1.0
            passed_w += spec.weight
        sealed_checks[spec.id] = {"verdict": v, "evidence_span": span, "critical": spec.critical, "weight": spec.weight}
    unit = round(min(1.0, max(0.0, passed_w)), 4)
    eff_th = max(float(pass_threshold), profile.pass_threshold)
    return unit, (not crit_veto and unit >= eff_th), dim_scores, sealed_checks, takeaway, tuple(viols)


def _judge_timeout_s(env: Mapping[str, str], config_path: Path | str | None) -> int:
    raw_t = str(env.get(LIC_JUDGE_TIMEOUT_ENV) or "").strip()
    if raw_t.isdigit() and int(raw_t) > 0:
        return int(raw_t)
    raw_cfg = _judging_cfg(config_path).get("timeout_seconds")
    return int(raw_cfg) if isinstance(raw_cfg, int) and raw_cfg > 0 else DEFAULT_LIC_JUDGE_TIMEOUT_S


def _run_with_failover(
    *,
    prompt: str,
    candidate_text: str,
    profile: JudgeProfileV3,
    pin: OutreachModelPin,
    backup_models: Sequence[str],
    slot: str,
    pass_threshold: float,
    drafter_family: str = WRITER_MODEL_FAMILY,
    openai_cli_bin: str | os.PathLike[str] | None = None,
    environ: Mapping[str, str] | None = None,
    config_path: Path | str | None = None,
) -> LicIdeCliJudgeResult:
    from infrastructure.config.env_loader import snapshot_process_env

    primary_model, *backups = assert_outreach_judge_models([pin.model, *backup_models], drafter_family=drafter_family)
    effort = pin.reasoning_effort
    family = OutreachModelRegistry.normalize_provider_family(primary_model)

    def _blocked(mode: str, model: str, rationale: str, violation: str, error: str, *, executed: bool = False, attempted: Sequence[str] = (), thread_id: str | None = None, usage: Mapping[str, Any] | None = None) -> LicIdeCliJudgeResult:
        return LicIdeCliJudgeResult(slot, primary_model, model, effort, family, evaluator_mode=mode, llm_judge_executed=executed, provider_blocked=True, normalized_unit_score=None, rationale=rationale, violations=(violation,), thread_id=thread_id, usage=dict(usage or {}), exact_provider_error=error, quota_failover_attempts=tuple(attempted))

    candidates = list(dict.fromkeys([primary_model, *backups]))

    env = snapshot_process_env() if environ is None else environ
    cli_var = str(_judging_cfg(config_path).get("cli_env_var") or OPENAI_CLI_ENV_VAR)
    bin_path = str(openai_cli_bin or env.get(cli_var) or "").strip()
    ok, why = openai_cli_ready(bin_path or None)
    if not ok:
        return _blocked("BLOCKED_PROVIDER_UNAVAILABLE", primary_model, f"OpenAI CLI judge unavailable: {why}", f"OPENAI_CLI_UNAVAILABLE:{why}", why)
    ordered = [m for m in candidates if not is_openai_cli_model_quota_cooled_down(m)] or list(candidates)
    attempted: list[str] = []
    last_err = ""
    timeout_s = _judge_timeout_s(env, config_path)
    schema = build_v3_response_schema(profile)

    for model_slug in ordered:
        attempted.append(model_slug)
        try:
            res = run_openai_cli_structured(prompt, model=model_slug, json_schema=schema, effort=effort, timeout_s=timeout_s, openai_cli_bin=bin_path or None)
        except OpenAICliOutputInvalidError as exc:
            return _blocked("BLOCKED_SCHEMA_INVALID", model_slug, f"Malformed Judge v3 output: {exc}", f"OPENAI_CLI_SCHEMA_INVALID:{str(exc)[:160]}", str(exc), executed=True, attempted=attempted)
        except OpenAICliTransportError as exc:
            last_err = str(exc)
            if is_openai_cli_quota_error(exc):
                mark_openai_cli_model_quota_exhausted(model_slug, last_err)
                continue
            return _blocked("BLOCKED_PROVIDER_UNAVAILABLE", model_slug, f"OpenAI CLI judge call failed: {last_err}", f"OPENAI_CLI_CALL_FAILED:{last_err[:160]}", last_err, attempted=attempted)
        usage = dict(res.usage)
        try:
            if not isinstance(res.structured_output, Mapping):
                raise JudgeV3SchemaError("OpenAI CLI judge answer is not a JSON object.")
            unit, passed_flag, dims, checks, takeaway, viols = _score_v3_payload(res.structured_output, profile, pass_threshold, candidate_text=candidate_text)
        except (ValueError, TypeError, JudgeV3SchemaError) as exc:
            return _blocked("BLOCKED_SCHEMA_INVALID", res.model_requested, f"Malformed Judge v3 output: {exc}", f"OPENAI_CLI_SCHEMA_INVALID:{exc}", str(exc), executed=True, attempted=attempted, thread_id=res.thread_id or None, usage=usage)
        return LicIdeCliJudgeResult(slot, primary_model, res.model_requested, res.effort, OutreachModelRegistry.normalize_provider_family(res.model_requested), transport=res.transport, evaluator_mode="MODEL_BACKED", llm_judge_executed=True, provider_blocked=False, score=unit, normalized_unit_score=unit, passed=passed_flag, dimension_scores=dims, checks=checks, rationale=takeaway, violations=viols, thread_id=res.thread_id or None, usage=usage, quota_failover_attempts=tuple(attempted))

    return _blocked("BLOCKED_QUOTA_EXHAUSTED", attempted[-1] if attempted else primary_model, f"All OpenAI CLI judge pins exhausted quota: {last_err}", f"OPENAI_CLI_QUOTA_EXHAUSTED:{last_err[:160]}", last_err or "quota exhausted", attempted=attempted)


def _sealed_prompt(profile: JudgeProfileV3, draft_part: Mapping[str, Any], source_part: Mapping[str, Any]) -> str:
    envelope_json = json.dumps({"candidate_draft_first": draft_part, "source_evidence_after_draft": source_part}, ensure_ascii=False)
    return f"{render_v3_judge_visible_rubric(profile)}\n\n<sealed_blind_evaluation_envelope order=\"draft_before_source\">\n{envelope_json}\n</sealed_blind_evaluation_envelope>\n"


def call_outreach_x1d_ide_cli_judge(*, packet_dict: Mapping[str, Any], rubric: Mapping[str, Any] | None = None, slot: str, drafter_family: str = WRITER_MODEL_FAMILY, pass_threshold: float = 0.85, openai_cli_bin: str | os.PathLike[str] | None = None, environ: Mapping[str, str] | None = None, config_path: Path | str | None = None) -> LicIdeCliJudgeResult:
    """One X1D proof-judge slot: its own independent OpenAI CLI call (a fresh ephemeral thread)."""
    _ = rubric
    primary, secondary, p_backups, s_backups = resolve_lic_ide_judge_slots(drafter_family=drafter_family, config_path=config_path)
    if slot == "primary":
        target, backups = primary, p_backups
    elif slot == "secondary":
        target, backups = secondary, s_backups
    else:
        raise LicIdeCliJudgeConfigError(f"Unknown Outreach X1D judge slot {slot!r}.")
    prof = _sequence_v3_profile()
    pkt = dict(packet_dict)
    draft_keys = ("candidate_output", "touches", "sequence", "drafts", "subject", "body")
    draft_part = {k: pkt[k] for k in draft_keys if k in pkt}
    source_part = {k: v for k, v in pkt.items() if k not in draft_part}
    draft_json = json.dumps(draft_part if draft_part else pkt, ensure_ascii=False)
    prompt = _sealed_prompt(prof, draft_part if draft_part else pkt, source_part if draft_part else {})
    return _run_with_failover(prompt=prompt, candidate_text=draft_json, profile=prof, pin=target, backup_models=backups, slot=slot, pass_threshold=pass_threshold, drafter_family=drafter_family, openai_cli_bin=openai_cli_bin, environ=environ, config_path=config_path)


def call_outreach_panel_ide_cli_judge(*, subject: str, body: str, channel: str, recipient_class: str, verified_facts: Sequence[str], company_name: str, opportunity_context: str = "", rubric: Mapping[str, Any] | None = None, pass_threshold: float = 0.80, drafter_family: str = WRITER_MODEL_FAMILY, openai_cli_bin: str | os.PathLike[str] | None = None, environ: Mapping[str, str] | None = None, config_path: Path | str | None = None) -> LicIdeCliJudgeResult:
    _ = rubric
    pin = _judge_pin(RUBRIC_PANEL_ROLE, config_path)
    backups = _quota_backup_models("rubric_panel_quota_backup_roles", config_path)
    assert_outreach_judge_models([pin.model, *backups], drafter_family=drafter_family)
    prof = _single_draft_v3_profile()
    draft_obj = {"channel": channel, "recipient_class": recipient_class, "company_name": company_name, "subject": subject, "body": body}
    draft_json = json.dumps(draft_obj, ensure_ascii=False)
    # The judge sees the same source evidence the drafter was given: verified candidate facts plus the
    # opportunity context (the sealed briefing only when it is verified), so briefing-grounded company
    # context is not mistaken for an unsupported extrapolation.
    source_evidence: dict[str, Any] = {"verified_facts": list(verified_facts)}
    if str(opportunity_context or "").strip():
        source_evidence["opportunity_context"] = str(opportunity_context).strip()
    prompt = _sealed_prompt(prof, draft_obj, source_evidence)
    return _run_with_failover(prompt=prompt, candidate_text=draft_json, profile=prof, pin=pin, backup_models=[m for m in backups if m != pin.model], slot="rubric_panel", pass_threshold=pass_threshold, drafter_family=drafter_family, openai_cli_bin=openai_cli_bin, environ=environ, config_path=config_path)
