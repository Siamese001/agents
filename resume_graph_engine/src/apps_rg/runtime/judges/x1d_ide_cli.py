"""Keyless OpenAI CLI transport for Clean-Slate Judge v3.

Policy (12/18/2026, models 12/20/2026): Claude models draft on the headless Claude CLI; every judge runs here
on the keyless headless OpenAI CLI (``codex exec`` on the operator's ChatGPT sign-in) with an approved OpenAI CLI
model (``drafting_model_ssot.APPROVED_OPENAI_CLI_JUDGE_MODELS``) and never a model of the writer's family
(``INV-CLAUDE-CLI-DRAFTING-OPENAI-CLI-JUDGING``). Only Claude-written work is judged: a gpt, o-series or
OpenAI CLI-written draft has no orthogonal judge and fails closed. Slot 1 (``judge_models.<tier>.slot1_judge``) and
Slot 2 (``ide_cli_judging.second_judge_by_writer_maker``) come from the ``openai_cli_judge_pairing`` block and are two
independent calls (separate ephemeral OpenAI CLI threads) that may use the same model. A quota backup is used only
when it is a different model from the one that hit quota; otherwise the judge blocks with
``BLOCKED_RATE_LIMIT``. No provider key is read.
"""
from __future__ import annotations

from functools import lru_cache
import hashlib
import json
from pathlib import Path
from typing import TYPE_CHECKING, Any, Mapping

from apps_rg.config_root import get_provider_profiles_path
from apps_rg.runtime.judges.v3_section_judge import V3_JUDGE_SYSTEM_PROMPT, build_section_v3_response_schema
from apps_rg.runtime.providers.openai_cli_transport import (
    OPENAI_CLI_ENV_VAR, OPENAI_CLI_EFFORTS, OpenAICliModelUnavailableError, OpenAICliResult, OpenAICliTimeoutError,
    OpenAICliTransportError, openai_cli_ready, is_openai_cli_model_quota_cooled_down, is_openai_cli_quota_failure,
    mark_openai_cli_model_quota_exhausted, resolve_openai_cli_bin, run_openai_cli_structured,
)
from infrastructure.sdks_mcps.openai_cli_judge_pairing import parse_openai_cli_judge_pairing
from infrastructure.sdks_mcps.drafting_model_ssot import (
    WRITER_MODEL_FAMILY, UnapprovedJudgeModelError, assert_openai_cli_judge_model, assert_openai_cli_judge_panel, model_family,
)
import yaml

if TYPE_CHECKING:
    from apps_rg.runtime.judges.executive_summary_x1d import JudgeOutput

IDE_CLI_SESSION_MARKER = "ide-cli-session"
JUDGE_TRANSPORT_ENV = "APPS_RG_JUDGE_TRANSPORT"
GENERATION_TRANSPORT_ENV = "APPS_RG_GENERATION_TRANSPORT"
JUDGE_TIMEOUT_ENV = "APPS_RG_IDE_CLI_JUDGE_TIMEOUT_S"
DEFAULT_JUDGE_TIMEOUT_S = 420
DEFAULT_COHERENCE_JUDGE_TIMEOUT_S = 480
_TRANSPORTS = frozenset({"external_api", "ide_cli"})
DEFAULT_WRITER_MAKER = WRITER_MODEL_FAMILY
#: Receipt label of the CLI every judge call runs on.
JUDGE_CLI_TRANSPORT = "openai_cli"


class IdeCliJudgeConfigError(RuntimeError):
    """Raised when IDE CLI judge configuration is missing or inconsistent (fail closed)."""


@lru_cache(maxsize=4)
def _profiles_cached(path_str: str, mtime_ns: int) -> dict[str, Any]:
    _ = mtime_ns
    data = yaml.safe_load(Path(path_str).read_text(encoding="utf-8")) or {}
    if not isinstance(data, dict):
        raise IdeCliJudgeConfigError(f"provider profiles is not a mapping: {path_str}")
    return data


def _profiles() -> dict[str, Any]:
    path = get_provider_profiles_path()
    return _profiles_cached(str(path), path.stat().st_mtime_ns)


def _judging_cfg() -> dict[str, Any]:
    cfg = _profiles().get("ide_cli_judging") or {}
    return cfg if isinstance(cfg, dict) else {}


def judge_transport(environ: Mapping[str, str] | None = None) -> str:
    from apps_rg.runtime.env_bootstrap import get_env_str
    override = str((environ.get(JUDGE_TRANSPORT_ENV) if (environ is not None and JUDGE_TRANSPORT_ENV in environ) else get_env_str(JUDGE_TRANSPORT_ENV)) or "").strip().lower()
    value = override or str(_judging_cfg().get("transport") or "external_api").strip().lower()
    if value not in _TRANSPORTS:
        raise IdeCliJudgeConfigError(f"unknown judge transport {value!r}; expected {sorted(_TRANSPORTS)}")
    return value


def uses_ide_cli_judges(environ: Mapping[str, str] | None = None) -> bool:
    return judge_transport(environ) == "ide_cli"


def _resolve_cli_bin_path(environ: Mapping[str, str], openai_cli_bin: str | None = None) -> str:
    """Explicit OpenAI CLI path or the ``cli_env_var`` value; empty lets ``resolve_openai_cli_bin`` pick the app CLI."""
    var = str(_judging_cfg().get("cli_env_var") or OPENAI_CLI_ENV_VAR)
    return str(openai_cli_bin or environ.get(var) or "").strip()


def ide_cli_unavailable_reason(environ: Mapping[str, str] | None = None) -> str:
    from apps_rg.runtime.env_bootstrap import snapshot_process_env
    env = snapshot_process_env() if environ is None else environ
    ok, why = openai_cli_ready(_resolve_cli_bin_path(env) or None)
    return "" if ok else why


def lane_writer_model(section_id: str) -> str | None:
    for profile in (_profiles().get("profiles") or {}).values():
        by_section = (profile or {}).get("model_by_section") or {}
        if section_id in by_section:
            return str(by_section[section_id])
    return None


def actual_lane_writer_model(section_id: str, environ: Mapping[str, str] | None = None) -> str | None:
    from apps_rg.runtime.env_bootstrap import snapshot_process_env

    raw_writer = lane_writer_model(section_id)
    if not raw_writer:
        return None
    env = snapshot_process_env() if environ is None else environ
    gen_cfg = _profiles().get("ide_cli_generation") or {}
    if isinstance(gen_cfg, Mapping):
        gen_override = str(env.get(GENERATION_TRANSPORT_ENV) or "").strip().lower()
        gen_transport = gen_override or str(gen_cfg.get("transport") or "external_api").strip().lower()
        if gen_transport in {"ide_cli", "claude_cli"}:
            model_map = gen_cfg.get("model_map") or {}
            if isinstance(model_map, Mapping) and raw_writer in model_map:
                return str(model_map[raw_writer])
    return raw_writer


def maker_of(model_id: str | None) -> str:
    """Vendor family of a writer model (``drafting_model_ssot.model_family``); unknown fails closed."""
    family = model_family(str(model_id or ""))
    if not family:
        raise IdeCliJudgeConfigError(f"cannot determine the maker of writer model {model_id!r}")
    return family


def _collides_with_writer(judge_slug: str | None, writer_slug: str | None) -> bool:
    """True when a judge is the writer's model or shares the writer's vendor family (no self-grading)."""
    if not judge_slug or not writer_slug:
        return False
    if _slug_base(judge_slug) == _slug_base(writer_slug):
        return True
    jf, wf = model_family(judge_slug), model_family(writer_slug)
    return bool(jf and wf and jf == wf)


def section_writer_family(section_id: str) -> str:
    """Family of the model that writes ``section_id`` (the actual CLI writer when it differs from the pin)."""
    writer = actual_lane_writer_model(section_id) or lane_writer_model(section_id)
    return maker_of(writer) if writer else DEFAULT_WRITER_MAKER


def _require_claude_writer(writer_family: str, section_id: str) -> None:
    """Only Claude-written work is judged: any other writer family has no orthogonal OpenAI CLI judge (fail closed)."""
    if writer_family != WRITER_MODEL_FAMILY:
        raise IdeCliJudgeConfigError(
            f"section {section_id!r} is written by a {writer_family!r} model; only Claude ({WRITER_MODEL_FAMILY}) "
            "work is judged, so it has no orthogonal OpenAI CLI judge"
        )


def _assert_judge_for_section(model: str, section_id: str, *, context: str) -> str:
    """Approved OpenAI CLI judge outside the writer's family; only Claude-written work is judged (fail closed)."""
    writer_family = section_writer_family(section_id)
    _require_claude_writer(writer_family, section_id)
    try:
        return assert_openai_cli_judge_model(model, writer_family=writer_family, context=context)
    except UnapprovedJudgeModelError as exc:
        raise IdeCliJudgeConfigError(str(exc)) from exc


def first_judge_model(section_id: str, tier_label: str) -> tuple[str, str]:
    """Slot 1 judge for the section's judge tier (``judge_models.<tier>.slot1_judge``, the pairing's Slot 1)."""
    jm = _profiles().get("judge_models") or {}
    tier_cfg = jm.get(tier_label) if isinstance(jm, Mapping) else {}
    default_model = str((tier_cfg or {}).get("slot1_judge") or "").strip() if isinstance(tier_cfg, Mapping) else ""
    if not default_model:
        raise IdeCliJudgeConfigError(f"Missing judge_models.{tier_label}.slot1_judge")
    model = _assert_judge_for_section(default_model, section_id, context=f"judge_models.{tier_label}.slot1_judge")
    return model, "yaml_judge_models"


def second_judge_model(section_id: str) -> tuple[str, str]:
    """Slot 2 judge by writer maker: a second, independent OpenAI CLI call that may use Slot 1's model."""
    writer = lane_writer_model(section_id)
    maker = maker_of(writer) if writer else DEFAULT_WRITER_MAKER
    _require_claude_writer(maker, section_id)
    mapping = _judging_cfg().get("second_judge_by_writer_maker") or {}
    model = mapping.get(maker) if isinstance(mapping, Mapping) else None
    if not model:
        raise IdeCliJudgeConfigError(f"ide_cli_judging.second_judge_by_writer_maker missing writer maker {maker!r} ({section_id})")
    model_str = _assert_judge_for_section(str(model).strip(), section_id, context=f"second_judge_by_writer_maker:{section_id}")
    return model_str, maker


def judge_slot_effort(provider_key: str, tier_label: str) -> str | None:
    """Reasoning effort of a judge slot from ``openai_cli_judge_pairing`` (Slot 1 by tier, Slot 2 fixed).

    ``None`` when the profiles carry no valid pairing block (the caller then applies the model's default).
    """
    try:
        pairing = parse_openai_cli_judge_pairing(_profiles(), source=str(get_provider_profiles_path()))
    except UnapprovedJudgeModelError:
        return None
    if provider_key == "slot1_judge":
        try:
            return pairing.slot1(tier_label).effort
        except UnapprovedJudgeModelError:
            return None
    return pairing.slot2().effort


def _timeout_s(section_id: str | None = None, reasoning_effort: str | None = None) -> int:
    from apps_rg.runtime.env_bootstrap import get_env_str
    raw = str(get_env_str(JUDGE_TIMEOUT_ENV) or "").strip()
    if raw.isdigit() and int(raw) > 0:
        return int(raw)
    cfg = _judging_cfg()
    eff = str(reasoning_effort or "").strip().lower()
    if section_id == "full_resume_coherence" or eff in {"high", "xhigh", "max"}:
        raw_coh = cfg.get("coherence_timeout_seconds")
        if isinstance(raw_coh, int) and raw_coh > 0:
            return raw_coh
        return DEFAULT_COHERENCE_JUDGE_TIMEOUT_S
    raw_std = cfg.get("timeout_seconds")
    if isinstance(raw_std, int) and raw_std > 0:
        return raw_std
    return DEFAULT_JUDGE_TIMEOUT_S


def _slug_base(slug: str) -> str:
    s = str(slug or "").strip()
    for suf in ("-low", "-medium", "-high", "-xhigh", "-max"):
        if s.endswith(suf):
            return s[: -len(suf)]
    return s


def _judge_effort(reasoning_effort: str | None) -> str | None:
    """A valid OpenAI CLI reasoning effort, else ``None`` (effort is an argument, never a slug suffix)."""
    eff = str(reasoning_effort or "").strip().lower()
    return eff if eff in OPENAI_CLI_EFFORTS else None


def _governed_judge_quota_backups(section_id: str, provider_key: str, primary_pin: str) -> list[str]:
    """Configured quota backups for one judge slot, each a DIFFERENT approved model from ``primary_pin``.

    A backup equal to the slot's own model is no backup (that model's quota is already spent), so with one
    approved model the list is empty and a quota-exhausted judge blocks instead of silently passing.
    """
    from apps_rg.runtime.model_capabilities import try_model_capabilities
    from apps_rg.runtime.judges.section_judge_profile import judge_tier_label

    cfg = _judging_cfg()
    writer_pin = lane_writer_model(section_id)
    actual_writer = actual_lane_writer_model(section_id) or ""
    if provider_key == "slot1_judge":
        raw_backups = list(((cfg.get("quota_backup_first_judge_by_tier") or {}).get(judge_tier_label(section_id))) or [])
    else:
        eff_maker = maker_of(actual_writer) if actual_writer else (maker_of(writer_pin) if writer_pin else DEFAULT_WRITER_MAKER)
        decl_maker = maker_of(writer_pin) if writer_pin else DEFAULT_WRITER_MAKER
        bmap = cfg.get("quota_backup_second_judge_by_writer_maker") or {}
        raw_backups = list((bmap.get(decl_maker) or [])) + [m for m in (bmap.get(eff_maker) or []) if m not in (bmap.get(decl_maker) or [])]
    primary = _slug_base(primary_pin).lower()
    valid: list[str] = []
    for item in raw_backups:
        b_pin = str(item or "").strip()
        if not b_pin or _slug_base(b_pin).lower() == primary or b_pin in valid:
            continue
        try:
            _assert_judge_for_section(b_pin, section_id, context=f"quota_backup:{section_id}:{provider_key}")
        except IdeCliJudgeConfigError:
            continue
        caps = try_model_capabilities(b_pin)
        if caps is not None and caps.proof_eligible and caps.supports_endpoint(JUDGE_CLI_TRANSPORT):
            valid.append(b_pin)
    return valid


def _blocked_output(x: Any, provider_key: str, input_hash: str, provider_status: str, status: str, error: str, model: str) -> JudgeOutput:
    blocked = x._make_blocked_output(provider_key, input_hash, provider_status, status, error, model_name=model)
    blocked.transport = "ide_cli"
    return blocked


def call_ide_cli_judge(*, prompt: str, model: str, input_hash: str, provider_key: str, artifact_base: Path | None = None, model_requested: str | None = None, judge_receipt: dict[str, Any] | None = None, reasoning_effort: str | None = None, attempt: int = 1, section_id: str | None = None, response_schema: dict[str, Any] | None = None, openai_cli_bin: str | None = None, candidate_text: str | None = None, source_text: str = "") -> JudgeOutput:
    """Execute one Judge v3 atomic binary evaluation via ``codex exec`` (fail-closed BLOCKED on error)."""
    from apps_rg.runtime.judges import executive_summary_x1d as x
    from apps_rg.runtime.providers.ide_cli_generation import assert_openai_cli_vendor_family_allowed
    from apps_rg.runtime.providers.provider_gateway import ProviderGatewayError

    sid = section_id or "executive_summary"
    try:
        assert_openai_cli_vendor_family_allowed(model, context=f"judge_requested:{sid}:{provider_key}")
        model = _assert_judge_for_section(model, sid, context=f"judge_requested:{sid}:{provider_key}")
    except (ProviderGatewayError, IdeCliJudgeConfigError) as exc:
        return _blocked_output(x, provider_key, input_hash, "BLOCKED_FORBIDDEN_VENDOR", "BLOCKED_FORBIDDEN_VENDOR", str(exc), model)
    full_prompt = f"{V3_JUDGE_SYSTEM_PROMPT}\n\n{prompt}\n"
    schema = response_schema or build_section_v3_response_schema(sid)
    norm_effort = _judge_effort(reasoning_effort)
    candidates: list[str] = [model]
    for b_pin in _governed_judge_quota_backups(sid, provider_key, model):
        if b_pin not in candidates:
            candidates.append(b_pin)
    ordered = [c for c in candidates if not is_openai_cli_model_quota_cooled_down(c)] + [c for c in candidates if is_openai_cli_model_quota_cooled_down(c)]
    req_path = x._artifact_path(provider_key, "provider_request", artifact_base=artifact_base)
    x._write_artifact(req_path, {"transport": "ide_cli", "cli_transport": JUDGE_CLI_TRANSPORT, "provider_key": provider_key, "section_id": sid, "resolved_model": ordered[0], "model_requested": model_requested or model, "reasoning_effort": norm_effort, "attempt": attempt, "input_hash": input_hash, "prompt_sha256": hashlib.sha256(full_prompt.encode("utf-8")).hexdigest(), "blind_to_deterministic_gates": True, "api_key_used": False})
    from apps_rg.runtime.env_bootstrap import snapshot_process_env
    effective_bin = _resolve_cli_bin_path(snapshot_process_env(), openai_cli_bin) or None
    res, last_exc, quota_exc = None, None, None
    prompt_sha256 = hashlib.sha256(full_prompt.encode("utf-8")).hexdigest()
    # A recovery round re-reads the first pass's draft; this very request, already answered, keeps its verdict.
    from apps_rg.runtime.quality.recovery_base import recovered_judge_answer
    kept = recovered_judge_answer(sid, provider_key=provider_key, prompt_sha256=prompt_sha256, model=model, reasoning_effort=norm_effort)
    if kept is not None:
        doc = kept[0]
        res = OpenAICliResult(model_requested=model, judge_model_label=model, effort=norm_effort, status="reused", response=json.dumps(doc["structured_output"]), structured_output=doc["structured_output"], thread_id=str(doc.get("thread_id") or ""))
        ordered = []
    for idx_c, cand in enumerate(ordered):
        has_next = idx_c + 1 < len(ordered)
        try:
            res = run_openai_cli_structured(
                full_prompt,
                model=cand,
                json_schema=schema,
                effort=norm_effort,
                timeout_s=_timeout_s(section_id=sid, reasoning_effort=norm_effort),
                openai_cli_bin=effective_bin,
            )
            break
        except UnapprovedJudgeModelError as exc:
            return _blocked_output(x, provider_key, input_hash, "BLOCKED_FORBIDDEN_VENDOR", "BLOCKED_FORBIDDEN_VENDOR", str(exc), cand)
        except OpenAICliTransportError as exc:
            last_exc = exc
            if is_openai_cli_quota_failure(exc):
                quota_exc = exc
                mark_openai_cli_model_quota_exhausted(cand, str(exc))
                if has_next:
                    continue
                break
            # A backup the installed CLI does not know is skipped, not fatal: the next candidate still gets
            # its call, and the block reports the real cause.
            if has_next and isinstance(exc, OpenAICliModelUnavailableError):
                continue
            break
    if res is None and quota_exc is not None and isinstance(last_exc, OpenAICliModelUnavailableError):
        last_exc = quota_exc
    if res is None:
        if last_exc is not None and is_openai_cli_quota_failure(last_exc):
            b_status = "BLOCKED_RATE_LIMIT"
        elif isinstance(last_exc, OpenAICliTimeoutError):
            b_status = "BLOCKED_TIMEOUT"
        else:
            b_status = "BLOCKED_PROVIDER_UNAVAILABLE"
        # The transport's code names the cause (OPENAI_CLI_BACKEND_UNREACHABLE, OPENAI_CLI_TIMEOUT ...); a blocked
        # call is reported by that code and never as a verdict.
        code = str(getattr(last_exc, "code", "") or "OPENAI_CLI_CALL_FAILED")
        return _blocked_output(x, provider_key, input_hash, "BLOCKED_PROVIDER_UNAVAILABLE", b_status, f"OpenAI CLI judge call failed [{code}]: {type(last_exc).__name__}: {last_exc}", model)
    # The OpenAI CLI never reports the served model: the receipt is the approved model that was requested.
    observed = str(res.model_requested or "").strip()
    try:
        assert_openai_cli_vendor_family_allowed(observed, context=f"judge_observed:{sid}:{provider_key}")
        observed = _assert_judge_for_section(observed, sid, context=f"judge_observed:{sid}:{provider_key}")
    except (ProviderGatewayError, IdeCliJudgeConfigError) as exc:
        return _blocked_output(x, provider_key, input_hash, "BLOCKED_FORBIDDEN_VENDOR", "BLOCKED_FORBIDDEN_VENDOR", str(exc), observed)
    raw_path = x._artifact_path(provider_key, "provider_response_raw", artifact_base=artifact_base)
    x._write_artifact(raw_path, {"transport": "ide_cli", "cli_transport": res.transport, "model_requested": observed, "model_reported": res.model_reported, "reasoning_effort": res.effort, "thread_id": res.thread_id, "conversation_id": res.thread_id, "usage": res.usage, "provider_key": provider_key, "prompt_sha256": prompt_sha256, **({"reused_from": kept[1]} if kept else {}), "structured_output": res.structured_output})
    text = json.dumps(res.structured_output) if isinstance(res.structured_output, dict) else res.response
    out = x._finish_judge_text_parse(provider_key=provider_key, input_hash=input_hash, model_name=observed, raw_path=raw_path, text=text, finish_reason=None, artifact_base=artifact_base, judge_receipt=judge_receipt, model_requested=model_requested or model, section_id=sid, candidate_text=candidate_text, source_text=source_text)
    out.transport = "ide_cli"
    out.provider_name = f"OpenAI CLI ({observed})"
    out.model_name = observed
    out.reasoning_effort = res.effort or reasoning_effort
    out.usage = dict(res.usage)
    out.conversation_id = res.thread_id
    return out


def pinned_ide_models_for_preflight(environ: Mapping[str, str] | None = None) -> dict[str, list[str]]:
    """Return pinned OpenAI CLI models grouped by role (`judges`, `generation`) active under current transport settings."""
    from apps_rg.runtime.env_bootstrap import snapshot_process_env
    env = snapshot_process_env() if environ is None else environ
    data = _profiles()
    out: dict[str, list[str]] = {"judges": [], "generation": []}
    if uses_ide_cli_judges(env):
        for tier_name in ("enhanced", "standard"):
            pin = str(((data.get("judge_models") or {}).get(tier_name) or {}).get("slot1_judge") or "").strip()
            if pin and pin not in out["judges"]:
                out["judges"].append(pin)
        for pin_val in (_judging_cfg().get("second_judge_by_writer_maker") or {}).values():
            pin = str(pin_val or "").strip()
            if pin and pin not in out["judges"]:
                out["judges"].append(pin)
    return out


def verify_ide_cli_preflight(environ: Mapping[str, str] | None = None, *, openai_cli_bin: str | None = None) -> dict[str, Any]:
    """Verify a genuine OpenAI CLI is configured and every active judge pin is an approved OpenAI CLI model.

    Never calls a model and never lists accounts: the OpenAI CLI has no model listing, so the pins are checked
    against ``APPROVED_OPENAI_CLI_JUDGE_MODELS`` and the writer family (``assert_openai_cli_judge_panel``) instead.
    """
    from apps_rg.runtime.env_bootstrap import snapshot_process_env
    env = snapshot_process_env() if environ is None else environ
    pins_by_role = pinned_ide_models_for_preflight(env)
    required = [p for role_pins in pins_by_role.values() for p in role_pins]
    if not required:
        return {"ide_cli_active": False, "pinned_models": {}, "verified_models": [], "available_count": 0}
    var = str(_judging_cfg().get("cli_env_var") or OPENAI_CLI_ENV_VAR)
    resolved_bin = _resolve_cli_bin_path(env, openai_cli_bin)
    ok, reason = openai_cli_ready(resolved_bin or None)
    if not ok:
        raise IdeCliJudgeConfigError(f"IDE CLI preflight failed: {reason}")
    try:
        verified = list(assert_openai_cli_judge_panel(required, writer_family=WRITER_MODEL_FAMILY, context="apps_rg judge preflight"))
    except UnapprovedJudgeModelError as exc:
        raise IdeCliJudgeConfigError(f"IDE CLI preflight: {exc}") from exc
    try:
        cli_bin = resolve_openai_cli_bin(resolved_bin or None)
    except OpenAICliTransportError:
        cli_bin = resolved_bin
    return {"ide_cli_active": True, "cli_transport": JUDGE_CLI_TRANSPORT, "cli_env_var": var, "cli_bin": cli_bin, "pinned_models": pins_by_role, "verified_models": verified, "available_count": len(dict.fromkeys(verified))}
