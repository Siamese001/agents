"""IDE CLI generation transport for governed Gemini IDE section writers and selectors: keyless, model-pinned, fail-closed.

Selected by ``ide_cli_generation.transport`` in ``provider_profiles.yaml`` (env ``APPS_RG_GENERATION_TRANSPORT`` overrides).
When selected and the requested model is listed in ``ide_cli_generation.ide_models``, ``ExternalProvider`` invokes the
headless Antigravity CLI (``agy -p``) with API-key env vars stripped, session-only deny-all tool permissions, and
strict ``init.model == requested_model`` verification. Forbidden vendor families (Anthropic/Claude) or transport errors
raise ``ProviderGatewayError`` so ``ExternalProvider.generate`` returns ``runtime_generation_status="BLOCKED"``.
"""
from __future__ import annotations

import json
import math
import os
import re
import time
from datetime import datetime, timezone
from functools import lru_cache
from pathlib import Path
from typing import Any, Mapping

from apps_rg.config_root import get_provider_profiles_path
from apps_rg.runtime.providers.agy_cli_transport import (
    AGY_CLI_ENV_VAR,
    AgyTransportError,
    DEFAULT_MACOS_AGY_HELPER_PATHS,
    ide_cli_ready,
    is_agy_model_quota_cooled_down,
    is_agy_quota_error,
    mark_agy_model_quota_exhausted,
    run_agy,
)
from apps_rg.runtime.providers.provider_gateway import ProviderGatewayError

IDE_CLI_GENERATION_MARKER = "ide-cli-session"
GENERATION_TRANSPORT_ENV = "APPS_RG_GENERATION_TRANSPORT"
GENERATION_TIMEOUT_ENV = "APPS_RG_IDE_CLI_GENERATION_TIMEOUT_S"
DEFAULT_GENERATION_TIMEOUT_S = 300
DEFAULT_IDE_CLI_HIGH_TIMEOUT_S = 600.0
IDE_CLI_TIMEOUT_MIN_S = 30.0
IDE_CLI_TIMEOUT_MAX_S = 600.0
IDE_CLI_HIGH_TIMEOUT_MAX_S = 840.0
_DEFAULT_EXTERNAL_REQUEST_TIMEOUT_S = 180.0
_TRANSPORTS = frozenset({"external_api", "ide_cli"})


@lru_cache(maxsize=4)
def _profiles_cached(path_str: str, mtime_ns: int) -> dict[str, Any]:
    import yaml  # noqa: PLC0415

    _ = mtime_ns
    data = yaml.safe_load(Path(path_str).read_text(encoding="utf-8")) or {}
    if not isinstance(data, dict):
        raise ProviderGatewayError(f"provider profiles is not a mapping: {path_str}")
    return data


def _generation_cfg() -> dict[str, Any]:
    path = get_provider_profiles_path()
    data = _profiles_cached(str(path), path.stat().st_mtime_ns)
    cfg = data.get("ide_cli_generation") or {}
    return cfg if isinstance(cfg, dict) else {}


def generation_transport(environ: Mapping[str, str] | None = None) -> str:
    from apps_rg.runtime.env_bootstrap import get_env_str

    if environ is None:
        override = str(get_env_str(GENERATION_TRANSPORT_ENV) or "").strip().lower()
    elif GENERATION_TRANSPORT_ENV in environ:
        override = str(environ.get(GENERATION_TRANSPORT_ENV) or "").strip().lower()
    else:
        override = str(get_env_str(GENERATION_TRANSPORT_ENV) or "").strip().lower()
    value = override or str(_generation_cfg().get("transport") or "external_api").strip().lower()
    if value not in _TRANSPORTS:
        raise ProviderGatewayError(
            f"unknown generation transport {value!r}; expected one of {sorted(_TRANSPORTS)}"
        )
    return value


def ide_cli_generation_models() -> tuple[str, ...]:
    raw = _generation_cfg().get("ide_models") or []
    if not isinstance(raw, list):
        return ()
    return tuple(str(item).strip() for item in raw if str(item).strip())


def forbidden_vendor_families() -> tuple[str, ...]:
    cfg = _generation_cfg()
    if "forbid_vendor_families" in cfg:
        raw = cfg.get("forbid_vendor_families") or []
        if not isinstance(raw, list):
            return ("anthropic",)
        return tuple(str(item).strip().lower() for item in raw if str(item).strip())
    return ("anthropic",)


EXTERNAL_API_FORBIDDEN_MESSAGE = "FAIL_CLOSED: external API forbidden; use ide_cli"
COMMERCIAL_LLM_HOSTS: frozenset[str] = frozenset(
    {
        "api.openai.com",
        "api.anthropic.com",
        "generativelanguage.googleapis.com",
    }
)


def external_api_forbidden() -> bool:
    """True unless ``ide_cli_generation.forbid_external_api`` is explicitly ``false``.

    Fail-closed default: a missing key keeps keyed commercial HTTP transports disabled.
    """
    raw = _generation_cfg().get("forbid_external_api", True)
    if isinstance(raw, str):
        return raw.strip().lower() not in {"false", "0", "no", "off"}
    return bool(raw) if raw is not None else True


def assert_external_api_allowed(context: str = "") -> None:
    """Raise ``ProviderGatewayError`` before any keyed commercial LLM HTTP request is built."""
    if external_api_forbidden():
        where = f" ({context})" if context else ""
        raise ProviderGatewayError(f"{EXTERNAL_API_FORBIDDEN_MESSAGE}{where}")


def assert_url_not_forbidden_commercial_llm(url: str, *, context: str = "") -> None:
    """Defense in depth at the HTTP chokepoint: refuse commercial LLM hosts when forbidden."""
    from urllib.parse import urlparse

    try:
        host = str(urlparse(str(url or "")).hostname or "").lower()
    except ValueError:
        host = ""
    if host in COMMERCIAL_LLM_HOSTS:
        assert_external_api_allowed(context or host)


def model_vendor_family(model: str | None) -> str:
    low = str(model or "").strip().lower()
    if not low:
        return ""
    if low.startswith("claude") or "anthropic" in low:
        return "anthropic"
    if low.startswith(("gpt", "o1", "o3", "o4")):
        return "openai"
    if low.startswith("gemini"):
        return "google_gemini"
    from apps_rg.runtime.model_capabilities import try_model_capabilities

    caps = try_model_capabilities(str(model or "").strip())
    if caps is not None and getattr(caps, "provider", None):
        return str(caps.provider).strip().lower()
    return ""


def assert_vendor_family_allowed(model: str | None, *, context: str = "") -> None:
    slug = str(model or "").strip()
    if not slug:
        return
    family = model_vendor_family(slug)
    forbidden = set(forbidden_vendor_families())
    if family and family in forbidden:
        where = f" ({context})" if context else ""
        raise ProviderGatewayError(
            f"Blocked forbidden vendor family {family!r} for model {slug!r}{where}"
        )


def high_reasoning_roles() -> frozenset[str]:
    path = get_provider_profiles_path()
    data = _profiles_cached(str(path), path.stat().st_mtime_ns)
    policy = data.get("ide_carbon4_routing_policy") or {}
    raw = policy.get("high_reasoning_roles") if isinstance(policy, Mapping) else None
    if not isinstance(raw, list):
        return frozenset()
    return frozenset(str(item).strip() for item in raw if str(item).strip())


def expected_models_by_section() -> dict[str, str]:
    raw = _generation_cfg().get("expected_models_by_section") or {}
    out: dict[str, str] = {}
    if isinstance(raw, Mapping):
        for sec, mod in raw.items():
            s_sec = str(sec or "").strip()
            s_mod = str(mod or "").strip()
            if s_sec and s_mod:
                out[s_sec] = s_mod
    return out


def resolve_ide_cli_generation_slug(model: str) -> str:
    """Resolve a configured section model pin through `ide_cli_generation.model_map` (identity if unmapped)."""
    pin = str(model or "").strip()
    mapping = _generation_cfg().get("model_map") or {}
    if isinstance(mapping, Mapping) and pin in mapping and str(mapping[pin]).strip():
        return str(mapping[pin]).strip()
    return pin


def _strip_outer_json_fence(text: str) -> str:
    cleaned = (text or "").strip()
    if cleaned.startswith("```"):
        stripped = re.sub(r"^```(?:json)?\s*", "", cleaned)
        stripped = re.sub(r"\s*```$", "", stripped).strip()
        if stripped.startswith("{") and stripped.endswith("}"):
            return stripped
    return cleaned


def uses_ide_cli_generation(
    environ: Mapping[str, str] | None = None,
    *,
    model: str | None = None,
) -> bool:
    if generation_transport(environ) != "ide_cli":
        return False
    if model is None:
        return True
    return str(model).strip() in ide_cli_generation_models()


def _resolved_agy_bin(environ: Mapping[str, str] | None = None, agy_bin: str | None = None) -> str | None:
    from apps_rg.runtime.env_bootstrap import get_env_str

    if agy_bin:
        return str(agy_bin)
    var = str(_generation_cfg().get("cli_env_var") or AGY_CLI_ENV_VAR)
    if environ is not None and var in environ:
        val = str(environ.get(var) or "").strip()
        return val or None
    val = str(get_env_str(var) or "").strip()
    if val:
        return val
    for cand in DEFAULT_MACOS_AGY_HELPER_PATHS:
        if Path(cand).is_file() and os.access(cand, os.X_OK):
            return cand
    return None


def ide_cli_generation_unavailable_reason(
    environ: Mapping[str, str] | None = None,
    *,
    agy_bin: str | None = None,
) -> str:
    """Empty string when the headless CLI is configured and genuine; otherwise the reason."""
    ok, why = ide_cli_ready(_resolved_agy_bin(environ, agy_bin))
    return "" if ok else why


def _flatten_content(value: Any) -> str:
    if isinstance(value, str):
        return value.strip()
    if isinstance(value, list):
        parts: list[str] = []
        for block in value:
            if isinstance(block, str) and block.strip():
                parts.append(block.strip())
            elif isinstance(block, Mapping):
                text = str(block.get("text") or block.get("content") or "").strip()
                if text:
                    parts.append(text)
        return "\n\n".join(parts)
    if isinstance(value, Mapping):
        return str(value.get("text") or value.get("content") or "").strip()
    return ""


def build_ide_cli_generation_prompt(
    *,
    system: Any,
    messages: Any,
    fallback_prompt: str = "",
) -> str:
    sections: list[str] = []
    sys_text = _flatten_content(system)
    msg_sections: list[str] = []
    if isinstance(messages, list):
        for msg in messages:
            if not isinstance(msg, Mapping):
                continue
            role = str(msg.get("role") or "user").strip().upper()
            body = _flatten_content(msg.get("content"))
            if body:
                msg_sections.append(f"[{role}]\n{body}")
    if sys_text and (msg_sections or sys_text != "Return compact JSON only."):
        sections.append(f"[SYSTEM INSTRUCTIONS]\n{sys_text}")
    sections.extend(msg_sections)
    if not msg_sections and fallback_prompt.strip():
        sections.append(f"[USER]\n{fallback_prompt.strip()}")
    if not msg_sections and not fallback_prompt.strip() and sys_text in {"", "Return compact JSON only."}:
        raise ProviderGatewayError("IDE CLI generation received an empty prompt")
    top_directive = (
        "[EXECUTION ENVIRONMENT - TOOLS DISABLED]\n"
        "Tool calls and file reads are disabled (deny-all). Do NOT invoke read_file or any tool, "
        "even on files referenced in system or workspace rules. Answer directly in one response "
        "from the prompt payload below."
    )
    sections.insert(0, top_directive)
    sections.append(
        "Return ONLY the requested output (raw JSON if JSON was requested, with no markdown code fences "
        "and no commentary). Do not invoke any tools."
    )
    return "\n\n".join(sections)


def _normalize_usage(raw_usage: Mapping[str, Any]) -> dict[str, Any]:
    in_tok = int(raw_usage.get("input_tokens") or 0)
    out_tok = int(raw_usage.get("output_tokens") or 0)
    total_tok = int(raw_usage.get("total_tokens") or (in_tok + out_tok))
    cache_read = int(raw_usage.get("cache_read_tokens") or raw_usage.get("cache_read_input_tokens") or 0)
    thinking_tok = int(raw_usage.get("thinking_tokens") or 0)
    return {
        "input_tokens": in_tok,
        "output_tokens": out_tok,
        "total_tokens": total_tok,
        "thinking_tokens": thinking_tok,
        "cache_creation_input_tokens": 0,
        "cache_read_input_tokens": cache_read,
    }


def is_high_reasoning_ide_cli_request(
    *,
    section_id: str = "",
    model: str = "",
) -> bool:
    """Return True for high-reasoning IDE CLI calls (e.g. executive_summary / gemini-4-carbon-high)."""
    sid = str(section_id or "").strip()
    target = str(model or "").strip()
    if sid and sid in high_reasoning_roles():
        return True
    if target.endswith("-high"):
        return True
    expected_exec = expected_models_by_section().get("executive_summary")
    if expected_exec and target and resolve_ide_cli_generation_slug(target) == expected_exec:
        return True
    return False


def resolve_ide_cli_section_timeout_s(
    requested: Any = None,
    *,
    environ: Mapping[str, str] | None = None,
    protect_high: bool = False,
) -> float:
    """Resolve an IDE CLI section call's effective wall-clock budget (seconds).

    - Honors ``APPS_RG_IDE_CLI_GENERATION_TIMEOUT_S`` bounded to [30.0, 840.0]s.
    - When ``protect_high=True``, defaults to 600.0s (ignoring unconfigured or default 180s
      ``DEFAULT_EXTERNAL_PROVIDER_TIMEOUT_SECONDS`` request floors, while respecting explicit
      short test timeouts < 60s).
    - When ``protect_high=False``, honors explicit positive ``requested`` or defaults to
      ``DEFAULT_GENERATION_TIMEOUT_S`` (300.0s), bounded to [30.0, 600.0]s.
    """
    from apps_rg.runtime.env_bootstrap import get_env_str

    if environ is not None and GENERATION_TIMEOUT_ENV in environ:
        raw_env = str(environ.get(GENERATION_TIMEOUT_ENV) or "").strip()
    else:
        raw_env = str(get_env_str(GENERATION_TIMEOUT_ENV) or "").strip()
    if raw_env:
        try:
            env_val = float(raw_env)
        except (TypeError, ValueError):
            env_val = 0.0
        if math.isfinite(env_val) and env_val > 0:
            return max(IDE_CLI_TIMEOUT_MIN_S, min(env_val, IDE_CLI_HIGH_TIMEOUT_MAX_S))

    req_val: float | None = None
    if requested is not None:
        try:
            parsed = float(requested)
        except (TypeError, ValueError):
            parsed = 0.0
        if math.isfinite(parsed) and parsed > 0:
            req_val = parsed

    if protect_high:
        if req_val is not None and req_val < 60.0:
            return float(req_val)
        if (
            req_val is None
            or math.isclose(req_val, _DEFAULT_EXTERNAL_REQUEST_TIMEOUT_S, abs_tol=1e-6)
            or req_val < DEFAULT_IDE_CLI_HIGH_TIMEOUT_S
        ):
            return DEFAULT_IDE_CLI_HIGH_TIMEOUT_S
        return min(float(req_val), IDE_CLI_HIGH_TIMEOUT_MAX_S)

    if req_val is None:
        return float(DEFAULT_GENERATION_TIMEOUT_S)
    return max(IDE_CLI_TIMEOUT_MIN_S, min(float(req_val), IDE_CLI_TIMEOUT_MAX_S))


def _resolved_timeout_s(
    request_timeout_s: float | None,
    environ: Mapping[str, str] | None = None,
) -> int:
    from apps_rg.runtime.env_bootstrap import get_env_str, snapshot_process_env

    env = snapshot_process_env() if environ is None else environ
    raw = str(env.get(GENERATION_TIMEOUT_ENV) or get_env_str(GENERATION_TIMEOUT_ENV) or "").strip()
    if raw:
        try:
            env_val = float(raw)
        except (TypeError, ValueError):
            env_val = 0.0
        if math.isfinite(env_val) and env_val > 0:
            return int(max(IDE_CLI_TIMEOUT_MIN_S, min(env_val, IDE_CLI_HIGH_TIMEOUT_MAX_S)))
    if request_timeout_s is not None and request_timeout_s > 0:
        return max(10, int(request_timeout_s))
    return DEFAULT_GENERATION_TIMEOUT_S


def _step_generation_slug_for_effort(
    base_slug: str,
    effort: str | None,
    *,
    downgrade_high_effort: bool,
    approved_models: tuple[str, ...],
    protect_high_reasoning: bool = False,
) -> tuple[str, str | None]:
    from apps_rg.runtime.model_capabilities import try_model_capabilities

    caps = try_model_capabilities(base_slug)
    allowed_efforts = tuple((caps.reasoning_efforts or ()) if caps is not None else ())
    eff_out = effort if (not caps or not effort or effort in allowed_efforts) else None
    cli_slug = base_slug
    if protect_high_reasoning:
        if cli_slug.endswith("-high"):
            if eff_out == "medium" and not downgrade_high_effort:
                base_prefix = cli_slug[:-5]
                stepped_slug = f"{base_prefix}-medium"
                if stepped_slug in approved_models or any(m.startswith(base_prefix + "-") for m in approved_models):
                    cli_slug = stepped_slug
            elif eff_out in {None, "low"}:
                eff_out = "high" if (not allowed_efforts or "high" in allowed_efforts) else eff_out
        elif cli_slug.endswith("-medium") and eff_out == "low":
            eff_out = "medium" if (not allowed_efforts or "medium" in allowed_efforts) else eff_out
    else:
        if downgrade_high_effort and cli_slug.endswith("-high"):
            cli_slug = cli_slug[:-5] + "-medium"
        elif eff_out in {"low", "medium"} and cli_slug.endswith("-high"):
            base_prefix = cli_slug[:-5]
            stepped_slug = f"{base_prefix}-{eff_out}"
            if stepped_slug in approved_models or any(m.startswith(base_prefix + "-") for m in approved_models):
                cli_slug = stepped_slug
        elif eff_out == "low" and cli_slug.endswith("-medium"):
            base_prefix = cli_slug[:-7]
            stepped_slug = f"{base_prefix}-low"
            if stepped_slug in approved_models or any(m.startswith(base_prefix + "-") for m in approved_models):
                cli_slug = stepped_slug
    return cli_slug, eff_out


def ide_cli_generation_quota_backups(section_id: str | None = None) -> tuple[str, ...]:
    cfg = _generation_cfg()
    ordered: list[str] = []
    by_section = cfg.get("quota_backup_models_by_section") or {}
    if section_id and isinstance(by_section, Mapping):
        sec_raw = by_section.get(section_id) or []
        if isinstance(sec_raw, list):
            for item in sec_raw:
                s = str(item).strip()
                if s and s not in ordered and model_vendor_family(s) not in forbidden_vendor_families():
                    ordered.append(s)
    raw = cfg.get("quota_backup_models") or []
    if isinstance(raw, list):
        for item in raw:
            s = str(item).strip()
            if s and s not in ordered and model_vendor_family(s) not in forbidden_vendor_families():
                ordered.append(s)
    return tuple(ordered)


def call_ide_cli_generation(
    *,
    request: Mapping[str, Any],
    body: Mapping[str, Any],
    environ: Mapping[str, str] | None = None,
    timeout_s: float | None = None,
    evidence: Any = None,
    agy_bin: str | None = None,
    downgrade_high_effort: bool = False,
) -> dict[str, Any]:
    """Execute one generation request via `agy -p` and return the ExternalProvider transport dict."""
    requested_model = str(body.get("model") or request.get("model") or "").strip()
    if not requested_model:
        raise ProviderGatewayError("IDE CLI generation requires a non-empty model slug")
    assert_vendor_family_allowed(requested_model, context="requested_model")
    primary_base = resolve_ide_cli_generation_slug(requested_model)
    assert_vendor_family_allowed(primary_base, context="resolved_slug")
    attempt_ctx = request.get("_provider_attempt_context") if isinstance(request.get("_provider_attempt_context"), Mapping) else {}
    cache_seed = request.get("anthropic_cache_receipt_seed") if isinstance(request.get("anthropic_cache_receipt_seed"), Mapping) else {}
    section_id = str(
        request.get("section_id")
        or attempt_ctx.get("section_id")
        or cache_seed.get("section_id")
        or ""
    ).strip()
    expected_map = expected_models_by_section()
    expected_model = expected_map.get(section_id) if section_id else ""
    if not expected_model:
        expected_model = primary_base
    protected_roles = high_reasoning_roles()
    protect_high_reasoning = bool(
        (section_id and section_id in protected_roles)
        or (expected_map.get("executive_summary") and primary_base == expected_map.get("executive_summary"))
    )
    effort_raw = str(request.get("reasoning_effort") or "").strip().lower()
    effort = effort_raw if effort_raw in {"low", "medium", "high", "xhigh"} else None
    approved_models = ide_cli_generation_models()
    primary_slug, primary_eff = _step_generation_slug_for_effort(
        primary_base,
        effort,
        downgrade_high_effort=downgrade_high_effort,
        approved_models=approved_models,
        protect_high_reasoning=protect_high_reasoning,
    )
    candidates: list[tuple[str, str | None]] = [(primary_slug, primary_eff)]
    for b_base in ide_cli_generation_quota_backups(section_id or None):
        if b_base not in approved_models:
            continue
        assert_vendor_family_allowed(b_base, context="quota_backup_model")
        b_slug, b_eff = _step_generation_slug_for_effort(
            b_base,
            effort,
            downgrade_high_effort=downgrade_high_effort,
            approved_models=approved_models,
            protect_high_reasoning=protect_high_reasoning,
        )
        if all(c[0] != b_slug for c in candidates):
            candidates.append((b_slug, b_eff))
    ordered_candidates = [
        c for c in candidates if not is_agy_model_quota_cooled_down(c[0])
    ] + [
        c for c in candidates if is_agy_model_quota_cooled_down(c[0])
    ]
    cli_slug, active_eff = ordered_candidates[0]
    prompt = build_ide_cli_generation_prompt(
        system=body.get("system"),
        messages=body.get("messages"),
        fallback_prompt=str(request.get("prompt") or ""),
    )
    resolved_bin = _resolved_agy_bin(environ, agy_bin)
    effective_timeout = _resolved_timeout_s(timeout_s, environ)

    progress = request.get("progress_sink")
    progress = progress if isinstance(progress, dict) else None
    started_wall = datetime.now(timezone.utc).isoformat()
    t0 = time.monotonic()
    if progress is not None:
        progress.update(
            {
                "started_at": started_wall,
                "first_byte_after_s": None,
                "last_progress_after_s": None,
                "chunk_count": 0,
                "raw_output_chars": 0,
                "completed": False,
                "transport": "ide_cli",
            }
        )

    res = None
    last_exc: AgyTransportError | None = None
    for idx_c, (cand_slug, cand_eff) in enumerate(ordered_candidates):
        try:
            res = run_agy(
                prompt,
                model=cand_slug,
                effort=cand_eff,
                timeout_s=effective_timeout,
                agy_bin=resolved_bin,
            )
            cli_slug = cand_slug
            active_eff = cand_eff
            break
        except AgyTransportError as exc:
            last_exc = exc
            if is_agy_quota_error(exc) and idx_c + 1 < len(ordered_candidates):
                mark_agy_model_quota_exhausted(cand_slug, str(exc))
                continue
            break
    if res is None:
        raise ProviderGatewayError(f"IDE CLI generation failed: {last_exc}") from last_exc

    observed_model = str(res.model_reported or "").strip()
    assert_vendor_family_allowed(observed_model, context="observed_model")
    degraded_writer = bool(expected_model and observed_model and observed_model != expected_model)
    degraded_writer_reason = (
        f"quota_fallback: expected={expected_model}, observed={observed_model}, cli_slug={cli_slug}"
        if degraded_writer
        else None
    )

    completed_after_s = round(time.monotonic() - t0, 4)
    text = _strip_outer_json_fence(str(res.response or ""))
    usage = _normalize_usage(res.usage)
    if evidence is not None:
        if hasattr(evidence, "mark_first_byte") and not getattr(evidence, "first_byte_received", False):
            evidence.mark_first_byte()
        if hasattr(evidence, "mark_sdk_response"):
            evidence.mark_sdk_response(
                observed_model=res.model_reported,
                provider_response_id=str(res.conversation_id or ""),
            )
        elif hasattr(evidence, "finish"):
            evidence.finish(
                observed_model=res.model_reported,
                provider_response_id=str(res.conversation_id or ""),
            )

    timing = {
        "started_at": started_wall,
        "first_byte_after_s": completed_after_s,
        "last_progress_after_s": completed_after_s,
        "completed_after_s": completed_after_s,
        "chunk_count": 1,
        "read_iterations": 1,
        "raw_output_chars": len(text),
        "stream": False,
        "transport": "ide_cli",
        "cli_duration_seconds": res.duration_seconds,
        "queue_wait_seconds": res.queue_wait_seconds,
    }
    if progress is not None:
        progress.update(
            {
                "first_byte_after_s": completed_after_s,
                "last_progress_after_s": completed_after_s,
                "completed_after_s": completed_after_s,
                "chunk_count": 1,
                "raw_output_chars": len(text),
                "completed": True,
            }
        )
    return {
        "text": text,
        "model": res.model_reported,
        "expected_model": expected_model,
        "degraded_writer": degraded_writer,
        "degraded_writer_reason": degraded_writer_reason,
        "reasoning_effort": active_eff or effort,
        "section_id": section_id or None,
        "transport": "ide_cli",
        "conversation_id": res.conversation_id,
        "usage": usage,
        "transport_timing": timing,
        "raw_response": {
            "id": res.conversation_id,
            "conversation_id": res.conversation_id,
            "transport": "ide_cli",
            "model": res.model_reported,
            "model_requested": requested_model,
            "expected_model": expected_model,
            "degraded_writer": degraded_writer,
            "degraded_writer_reason": degraded_writer_reason,
            "reasoning_effort": active_eff or effort,
            "cli_slug": cli_slug,
            "usage": usage,
            "stop_reason": "end_turn",
            "stop_details": None,
            "stream": False,
            "transport_timing": timing,
            "content": [{"type": "text", "text": text}],
        },
    }


__all__ = [
    "COMMERCIAL_LLM_HOSTS",
    "EXTERNAL_API_FORBIDDEN_MESSAGE",
    "GENERATION_TIMEOUT_ENV",
    "GENERATION_TRANSPORT_ENV",
    "IDE_CLI_GENERATION_MARKER",
    "assert_external_api_allowed",
    "assert_url_not_forbidden_commercial_llm",
    "assert_vendor_family_allowed",
    "build_ide_cli_generation_prompt",
    "call_ide_cli_generation",
    "expected_models_by_section",
    "external_api_forbidden",
    "forbidden_vendor_families",
    "generation_transport",
    "high_reasoning_roles",
    "ide_cli_generation_models",
    "ide_cli_generation_quota_backups",
    "ide_cli_generation_unavailable_reason",
    "is_high_reasoning_ide_cli_request",
    "model_vendor_family",
    "resolve_ide_cli_generation_slug",
    "resolve_ide_cli_section_timeout_s",
    "uses_ide_cli_generation",
]
