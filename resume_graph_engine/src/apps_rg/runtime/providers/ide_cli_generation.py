"""Keyless CLI generation transports for apps_rg: section drafting and OpenAI CLI reasoning roles, model-pinned, fail-closed.

Selected by ``ide_cli_generation.transport`` in ``provider_profiles.yaml`` (env ``APPS_RG_GENERATION_TRANSPORT`` overrides).

Operator policy (12/18/2026, models 12/20/2026): Claude models draft, OpenAI CLI models judge, select and review.

- ``claude_cli`` (product default): every section draft is written by an approved Claude model
  (``ide_cli_generation.drafting_models``, checked against ``drafting_model_ssot``) through the operator's
  signed-in headless Claude Code CLI (``infrastructure.sdks_mcps.host_cli_drafting_transport.run_claude``):
  provider keys stripped from the child env, no tools, no MCP servers, no session persistence. Non-drafting
  reasoning roles whose pins are listed in ``ide_models`` run on the keyless headless OpenAI CLI
  (``codex exec`` on the operator's ChatGPT sign-in, ``apps_rg.runtime.providers.openai_cli_transport``) with an
  approved OpenAI CLI model (``drafting_model_ssot.APPROVED_OPENAI_CLI_JUDGE_MODELS``); a drafting section never reaches it.
- ``ide_cli``: keyless generation for the ``ide_models`` pins only (OpenAI CLI), no Claude drafting.

No path calls a keyed commercial HTTP API. Unapproved models, a missing CLI, forbidden vendor families or
transport errors raise ``ProviderGatewayError`` so ``ExternalProvider.generate`` returns
``runtime_generation_status="BLOCKED"``.
"""
from __future__ import annotations

import json
import math
import re
import time
from datetime import datetime, timezone
from functools import lru_cache
from pathlib import Path
from typing import Any, Mapping

from apps_rg.config_root import get_provider_profiles_path
from apps_rg.runtime.providers.openai_cli_transport import (
    OPENAI_CLI_ENV_VAR,
    OpenAICliModelUnavailableError,
    OpenAICliTransportError,
    openai_cli_ready,
    is_openai_cli_model_quota_cooled_down,
    is_openai_cli_quota_failure,
    mark_openai_cli_model_quota_exhausted,
    run_openai_cli,
)
from apps_rg.runtime.providers.provider_gateway import ProviderGatewayError
from infrastructure.sdks_mcps import host_cli_drafting_transport as _cli_drafting
from infrastructure.sdks_mcps.drafting_model_ssot import (
    WRITER_MODEL_FAMILY,
    CommercialLLMEgressBlocked,
    UnapprovedDraftingModelError,
    UnapprovedJudgeModelError,
    approved_openai_cli_judge_model,
    approved_drafting_model_label,
    block_commercial_llm,
    model_family,
)

IDE_CLI_GENERATION_MARKER = "ide-cli-session"
GENERATION_TRANSPORT_ENV = "APPS_RG_GENERATION_TRANSPORT"
GENERATION_TIMEOUT_ENV = "APPS_RG_IDE_CLI_GENERATION_TIMEOUT_S"
DEFAULT_GENERATION_TIMEOUT_S = 300
DEFAULT_IDE_CLI_HIGH_TIMEOUT_S = 600.0
IDE_CLI_TIMEOUT_MIN_S = 30.0
IDE_CLI_TIMEOUT_MAX_S = 600.0
IDE_CLI_HIGH_TIMEOUT_MAX_S = 840.0
_DEFAULT_EXTERNAL_REQUEST_TIMEOUT_S = 180.0
CLI_DRAFTING_TRANSPORT = _cli_drafting.TRANSPORT_ID
_TRANSPORTS = frozenset({"external_api", "ide_cli", CLI_DRAFTING_TRANSPORT})
_KEYLESS_CLI_TRANSPORTS = frozenset({"ide_cli", CLI_DRAFTING_TRANSPORT})
_DRAFTING_EFFORTS = frozenset({"low", "medium", "high", "xhigh", "max"})
_DRAFTING_EFFORT_RANK = {"low": 1, "medium": 2, "high": 3, "xhigh": 4, "max": 5}


def _drafting_effort_floor(section_id: str | None) -> str | None:
    """The section's configured drafting effort (``effort_by_section``); a CLI call never runs below it."""
    if not section_id:
        return None
    from apps_rg.runtime.section_model_limits import SectionModelSSOTError, resolve_section_generation_effort

    try:
        floor = str(resolve_section_generation_effort(section_id) or "").strip().lower()
    except (SectionModelSSOTError, KeyError, ValueError):
        return None
    return floor if floor in _DRAFTING_EFFORTS else None


def _resolved_drafting_effort(requested: str | None, section_id: str | None) -> str | None:
    effort = requested if requested in _DRAFTING_EFFORTS else None
    floor = _drafting_effort_floor(section_id)
    if floor and (effort is None or _DRAFTING_EFFORT_RANK[effort] < _DRAFTING_EFFORT_RANK[floor]):
        return floor
    return effort
#: Vendor families every OpenAI CLI call (judges, selectors, reasoning reviewers) refuses whatever the config says:
#: the writer's family (no self-grading) and the refused Google family. Never ``openai``: every
#: approved OpenAI CLI model is an OpenAI model, so forbidding it would forbid every judge.
_DEFAULT_OPENAI_CLI_FORBIDDEN_FAMILIES = (WRITER_MODEL_FAMILY, "google_gemini")
#: The family of every OpenAI CLI judge, selector and reviewer; never a forbidden judge family.
_OPENAI_CLI_FAMILY = "openai"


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


def _family_list(raw: Any, default: tuple[str, ...]) -> tuple[str, ...]:
    if not isinstance(raw, list):
        return default
    return tuple(str(item).strip().lower() for item in raw if str(item).strip())


def forbidden_vendor_families() -> tuple[str, ...]:
    """Vendor families forbidden for section drafting (``ide_cli_generation.forbid_vendor_families``)."""
    cfg = _generation_cfg()
    if "forbid_vendor_families" in cfg:
        return _family_list(cfg.get("forbid_vendor_families"), ("openai",))
    return ("openai",)


def _judging_cfg() -> dict[str, Any]:
    path = get_provider_profiles_path()
    data = _profiles_cached(str(path), path.stat().st_mtime_ns)
    cfg = data.get("ide_cli_judging") or {}
    return cfg if isinstance(cfg, dict) else {}


def _canonical_family(name: str) -> str:
    """Normalise a configured family name: any Google family name (``drafting_model_ssot.model_family``) is
    the refused ``google_gemini`` family the provider profiles name."""
    low = str(name or "").strip().lower()
    return "google_gemini" if model_family(low) == "google" else low


def openai_cli_forbidden_vendor_families() -> tuple[str, ...]:
    """Vendor families no OpenAI CLI call may use: judges, selectors and reasoning reviewers never grade their writer.

    Read from ``ide_cli_judging.forbid_vendor_families``; the writer family (``anthropic``) and the refused
    ``google_gemini`` family are always included (fail closed even when the config is silent or malformed).
    ``openai`` is never included: it is the family of every OpenAI CLI model. An OpenAI CLI-written draft is refused by
    the writer-family check on the judge (``drafting_model_ssot.assert_openai_cli_judge_model``), not here.
    """
    configured = _family_list(_judging_cfg().get("forbid_vendor_families"), _DEFAULT_OPENAI_CLI_FORBIDDEN_FAMILIES)
    families = tuple(_canonical_family(f) for f in configured + _DEFAULT_OPENAI_CLI_FORBIDDEN_FAMILIES)
    return tuple(f for f in dict.fromkeys(families) if f and f != _OPENAI_CLI_FAMILY)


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
    """Vendor family of a model slug: ``anthropic``, ``openai``, ``google_gemini`` or the catalog provider.

    Name-based families come from ``drafting_model_ssot.model_family`` (every gpt/o-series/ChatGPT/OpenAI CLI label
    is ``openai``); ``google`` is reported as ``google_gemini``, the name the provider profiles use.
    """
    low = str(model or "").strip().lower()
    if not low:
        return ""
    family = model_family(low)
    if family:
        return _canonical_family(family)
    from apps_rg.runtime.model_capabilities import try_model_capabilities

    caps = try_model_capabilities(str(model or "").strip())
    if caps is not None and getattr(caps, "provider", None):
        return str(caps.provider).strip().lower()
    return ""


def _assert_family_not_in(model: str | None, forbidden: set[str], *, context: str) -> None:
    slug = str(model or "").strip()
    if not slug:
        return
    family = model_vendor_family(slug)
    if family and family in forbidden:
        where = f" ({context})" if context else ""
        raise ProviderGatewayError(
            f"Blocked forbidden vendor family {family!r} for model {slug!r}{where}"
        )


def assert_vendor_family_allowed(model: str | None, *, context: str = "") -> None:
    """Fail closed when a drafting model belongs to a forbidden vendor family."""
    _assert_family_not_in(model, set(forbidden_vendor_families()), context=context)


def assert_openai_cli_vendor_family_allowed(model: str | None, *, context: str = "") -> None:
    """Fail closed when an OpenAI CLI judge, selector or reviewer model is a Claude (writer) or Google model."""
    _assert_family_not_in(model, set(openai_cli_forbidden_vendor_families()), context=context)


def assert_openai_cli_reasoning_model(model: str | None, *, context: str = "") -> str:
    """Return the approved OpenAI CLI slug of a judge, selector or reviewer pin, or raise ``ProviderGatewayError``.

    The pin must be on ``drafting_model_ssot.APPROVED_OPENAI_CLI_JUDGE_MODELS`` and outside every forbidden family.
    """
    assert_openai_cli_vendor_family_allowed(model, context=context)
    try:
        return approved_openai_cli_judge_model(model)
    except UnapprovedJudgeModelError as exc:
        where = f" ({context})" if context else ""
        raise ProviderGatewayError(f"{exc}{where}") from exc


def is_openai_cli_reasoning_pin(model: str | None) -> bool:
    """True for a non-drafting OpenAI CLI reasoning pin (``ide_cli_generation.ide_models``, not a Claude drafting pin)."""
    slug = str(model or "").strip()
    return bool(slug) and slug in ide_cli_generation_models() and not is_cli_drafting_model(slug)


def assert_generation_model_allowed(model: str | None, *, section_id: str = "", context: str = "") -> None:
    """Vendor guard for one generation request (``ExternalProvider``).

    An OpenAI CLI reasoning pin (``is_openai_cli_reasoning_pin``) must be an approved OpenAI CLI model outside the writer's family
    and may never draft a section (``expected_models_by_section``); every other model goes through the drafting
    vendor guard (``assert_vendor_family_allowed``: OpenAI never drafts).
    """
    if is_openai_cli_reasoning_pin(model):
        sid = str(section_id or "").strip()
        if sid and sid in expected_models_by_section():
            where = f" ({context})" if context else ""
            raise ProviderGatewayError(
                f"Blocked OpenAI CLI reasoning pin {model!r} for drafting section {sid!r}: only an approved Claude "
                f"model drafts{where}"
            )
        assert_openai_cli_reasoning_model(model, context=context)
        return
    assert_vendor_family_allowed(model, context=context)


def block_keyed_llm(context: str) -> None:
    """Fail closed for any keyed commercial HTTP path (``FAIL_CLOSED_NO_COMMERCIAL_LLM``)."""
    try:
        block_commercial_llm(context)
    except CommercialLLMEgressBlocked as exc:
        raise ProviderGatewayError(f"{EXTERNAL_API_FORBIDDEN_MESSAGE}: {exc}") from exc


def high_reasoning_roles() -> frozenset[str]:
    path = get_provider_profiles_path()
    data = _profiles_cached(str(path), path.stat().st_mtime_ns)
    policy = data.get("cli_routing_policy") or {}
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


def cli_drafting_models() -> tuple[str, ...]:
    """Approved Claude drafting pins served by the headless Claude CLI (``ide_cli_generation.drafting_models``).

    A configured pin that is not on the operator's approved drafting list is dropped here, so it can
    never be routed to the Claude CLI (and fails closed downstream as an unknown pin).
    """
    raw = _generation_cfg().get("drafting_models") or []
    if not isinstance(raw, list):
        return ()
    out: list[str] = []
    for item in raw:
        slug = str(item).strip()
        if not slug:
            continue
        try:
            approved_drafting_model_label(slug)
        except UnapprovedDraftingModelError:
            continue
        out.append(slug)
    return tuple(out)


def is_cli_drafting_model(model: str | None) -> bool:
    return str(model or "").strip() in cli_drafting_models()


def uses_cli_drafting(
    environ: Mapping[str, str] | None = None,
    *,
    model: str | None = None,
) -> bool:
    """True when ``model`` is drafted through the headless Claude CLI under the active transport."""
    if generation_transport(environ) != CLI_DRAFTING_TRANSPORT:
        return False
    return model is None or is_cli_drafting_model(model)


def uses_ide_cli_generation(
    environ: Mapping[str, str] | None = None,
    *,
    model: str | None = None,
) -> bool:
    """True when generation is keyless CLI generation (Claude CLI drafting or OpenAI CLI reasoning pins).

    This stays the single "keyless CLI generation is active" predicate: the frozen single-draft bullet
    pool path and its deterministic selector passthrough depend on it.
    """
    transport = generation_transport(environ)
    if transport not in _KEYLESS_CLI_TRANSPORTS:
        return False
    if model is None:
        return True
    slug = str(model).strip()
    if slug in ide_cli_generation_models():
        return True
    return transport == CLI_DRAFTING_TRANSPORT and is_cli_drafting_model(slug)


def _resolved_openai_cli_bin(environ: Mapping[str, str] | None = None, openai_cli_bin: str | None = None) -> str | None:
    """Explicit OpenAI CLI path, else the ``ide_cli_generation.cli_env_var`` value (``OPENAI_CLI_BIN``).

    ``None`` lets ``resolve_openai_cli_bin`` pick the ChatGPT app's bundled CLI (``PATH`` is never searched) and refuse
    a CLI older than the approved model's catalog.
    """
    from apps_rg.runtime.env_bootstrap import get_env_str

    if openai_cli_bin:
        return str(openai_cli_bin)
    var = str(_generation_cfg().get("cli_env_var") or OPENAI_CLI_ENV_VAR)
    if environ is not None and var in environ:
        val = str(environ.get(var) or "").strip()
        return val or None
    val = str(get_env_str(var) or "").strip()
    return val or None


def _resolved_claude_bin(environ: Mapping[str, str] | None = None, claude_bin: str | None = None) -> str | None:
    from apps_rg.runtime.env_bootstrap import get_env_str

    if claude_bin:
        return str(claude_bin)
    var = str(_generation_cfg().get("drafting_cli_env_var") or _cli_drafting.CLAUDE_CLI_ENV_VAR)
    if environ is not None and var in environ:
        val = str(environ.get(var) or "").strip()
        return val or None
    val = str(get_env_str(var) or "").strip()
    return val or None


def cli_drafting_desktop_bundle_allowed() -> bool:
    """True when drafting may fall back to the Claude Code build bundled with the Claude desktop app."""
    return bool(_generation_cfg().get("allow_desktop_bundle", False))


def cli_drafting_unavailable_reason(
    environ: Mapping[str, str] | None = None,
    *,
    claude_bin: str | None = None,
) -> str:
    """Empty string when a genuine Claude Code CLI is configured for drafting; otherwise the reason."""
    ok, why = _cli_drafting.claude_cli_ready(
        _resolved_claude_bin(environ, claude_bin), allow_desktop_bundle=cli_drafting_desktop_bundle_allowed()
    )
    return "" if ok else why


def ide_cli_generation_unavailable_reason(
    environ: Mapping[str, str] | None = None,
    *,
    openai_cli_bin: str | None = None,
) -> str:
    """Empty string when the headless OpenAI CLI is configured and genuine; otherwise the reason.

    Claude drafting pins are checked by :func:`cli_drafting_unavailable_reason` instead.
    """
    ok, why = openai_cli_ready(_resolved_openai_cli_bin(environ, openai_cli_bin))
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
    cache_read = int(
        raw_usage.get("cached_input_tokens")  # OpenAI CLI ``turn.completed`` usage
        or raw_usage.get("cache_read_tokens")
        or raw_usage.get("cache_read_input_tokens")
        or 0
    )
    cache_write = int(raw_usage.get("cache_creation_input_tokens") or 0)
    thinking_tok = int(raw_usage.get("thinking_tokens") or 0)
    return {
        "input_tokens": in_tok,
        "output_tokens": out_tok,
        "total_tokens": total_tok,
        "thinking_tokens": thinking_tok,
        "cache_creation_input_tokens": cache_write,
        "cache_read_input_tokens": cache_read,
    }


def is_high_reasoning_ide_cli_request(
    *,
    section_id: str = "",
    model: str = "",
) -> bool:
    """Return True for high-reasoning CLI calls (a ``high_reasoning_roles`` role or the executive summary's writer pin)."""
    sid = str(section_id or "").strip()
    target = str(model or "").strip()
    if sid and sid in high_reasoning_roles():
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


def _openai_cli_generation_effort(
    effort: str | None,
    *,
    protect_high_reasoning: bool,
    downgrade_high_effort: bool,
) -> str | None:
    """Reasoning effort for one OpenAI CLI reasoning call (effort is an argument, never a slug suffix).

    A high-reasoning role never runs below ``medium`` and defaults to ``high``; a non-protected retry after a
    timeout (``downgrade_high_effort``) steps a high effort down to ``medium``. ``None`` lets the transport
    apply its default.
    """
    eff = effort if effort in _DRAFTING_EFFORTS else None
    if protect_high_reasoning:
        return "high" if eff in (None, "low") else eff
    if downgrade_high_effort and eff in {"high", "xhigh", "max"}:
        return "medium"
    return eff


def ide_cli_generation_quota_backups(section_id: str | None = None) -> tuple[str, ...]:
    """Configured OpenAI CLI quota backups for the non-drafting reasoning roles (forbidden families dropped).

    ``call_ide_cli_generation`` uses a backup only when it is a different model from the one that hit quota;
    with one approved model there is none, so a quota-exhausted call fails closed.
    """
    cfg = _generation_cfg()
    ordered: list[str] = []
    by_section = cfg.get("quota_backup_models_by_section") or {}
    if section_id and isinstance(by_section, Mapping):
        sec_raw = by_section.get(section_id) or []
        if isinstance(sec_raw, list):
            for item in sec_raw:
                s = str(item).strip()
                if s and s not in ordered and model_vendor_family(s) not in openai_cli_forbidden_vendor_families():
                    ordered.append(s)
    raw = cfg.get("quota_backup_models") or []
    if isinstance(raw, list):
        for item in raw:
            s = str(item).strip()
            if s and s not in ordered and model_vendor_family(s) not in openai_cli_forbidden_vendor_families():
                ordered.append(s)
    return tuple(ordered)


def _request_section_id(request: Mapping[str, Any]) -> str:
    attempt_ctx = request.get("_provider_attempt_context") if isinstance(request.get("_provider_attempt_context"), Mapping) else {}
    cache_seed = request.get("anthropic_cache_receipt_seed") if isinstance(request.get("anthropic_cache_receipt_seed"), Mapping) else {}
    return str(
        request.get("section_id")
        or attempt_ctx.get("section_id")
        or cache_seed.get("section_id")
        or ""
    ).strip()


def build_cli_drafting_prompt(
    *,
    system: Any,
    messages: Any,
    fallback_prompt: str = "",
) -> tuple[str, str]:
    """Split a provider request into ``(system_prompt, user_prompt)`` for the headless Claude CLI.

    The section's own system instructions replace the CLI's default agent system prompt, so the drafter
    sees only the governed prompt contract; the conversation goes on stdin.
    """
    sys_text = _flatten_content(system)
    turns: list[str] = []
    if isinstance(messages, list):
        for msg in messages:
            if not isinstance(msg, Mapping):
                continue
            role = str(msg.get("role") or "user").strip().lower()
            body_text = _flatten_content(msg.get("content"))
            if not body_text:
                continue
            if role == "system":
                sys_text = f"{sys_text}\n\n{body_text}".strip() if sys_text else body_text
                continue
            turns.append(body_text if role == "user" else f"[{role.upper()}]\n{body_text}")
    if not turns and fallback_prompt.strip():
        turns.append(fallback_prompt.strip())
    if not turns and sys_text and sys_text != "Return compact JSON only.":
        turns.append("Return the requested output now.")
    if not turns:
        raise ProviderGatewayError("CLI drafting received an empty prompt")
    directive = (
        "Return ONLY the requested output (raw JSON if JSON was requested, with no markdown code fences "
        "and no commentary)."
    )
    system_prompt = f"{sys_text}\n\n{directive}" if sys_text else directive
    return system_prompt, "\n\n".join(turns)


def call_cli_drafting_generation(
    *,
    request: Mapping[str, Any],
    body: Mapping[str, Any],
    environ: Mapping[str, str] | None = None,
    timeout_s: float | None = None,
    evidence: Any = None,
    claude_bin: str | None = None,
) -> dict[str, Any]:
    """Draft one section with an approved Claude model via the headless, keyless Claude CLI.

    Returns the same transport dict shape as the OpenAI CLI path, plus provenance: ``transport="claude_cli"``,
    ``drafting_model_label``, ``model_reported`` (what the CLI says ran) and the CLI ``session_id``.
    An unapproved model or a missing CLI raises ``ProviderGatewayError`` before any subprocess runs.
    """
    requested_model = str(body.get("model") or request.get("model") or "").strip()
    if not requested_model:
        raise ProviderGatewayError("CLI drafting requires a non-empty model slug")
    try:
        label = approved_drafting_model_label(requested_model)
    except UnapprovedDraftingModelError as exc:
        raise ProviderGatewayError(str(exc)) from exc
    if not is_cli_drafting_model(requested_model):
        raise ProviderGatewayError(
            f"model {requested_model!r} is not listed in ide_cli_generation.drafting_models"
        )
    assert_vendor_family_allowed(requested_model, context="cli_drafting.requested_model")
    section_id = _request_section_id(request)
    expected_map = expected_models_by_section()
    expected_model = (expected_map.get(section_id) if section_id else "") or requested_model
    effort = _resolved_drafting_effort(str(request.get("reasoning_effort") or "").strip().lower(), section_id)
    system_prompt, prompt = build_cli_drafting_prompt(
        system=body.get("system"),
        messages=body.get("messages"),
        fallback_prompt=str(request.get("prompt") or ""),
    )
    resolved_bin = _resolved_claude_bin(environ, claude_bin)
    reason = cli_drafting_unavailable_reason(environ, claude_bin=resolved_bin)
    if reason:
        raise ProviderGatewayError(f"Claude CLI drafting unavailable: {reason}")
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
                "transport": CLI_DRAFTING_TRANSPORT,
            }
        )
    try:
        res = _cli_drafting.run_claude(
            prompt,
            model=requested_model,
            effort=effort,
            system_prompt=system_prompt,
            timeout_s=effective_timeout,
            claude_bin=resolved_bin,
            allow_desktop_bundle=cli_drafting_desktop_bundle_allowed(),
        )
    except (_cli_drafting.ClaudeCliError, UnapprovedDraftingModelError) as exc:
        raise ProviderGatewayError(f"Claude CLI drafting failed: {exc}") from exc

    completed_after_s = round(time.monotonic() - t0, 4)
    text = _strip_outer_json_fence(str(res.response or ""))
    usage = _normalize_usage(res.usage)
    session_id = str(res.session_id or "")
    if evidence is not None:
        if hasattr(evidence, "mark_first_byte") and not getattr(evidence, "first_byte_received", False):
            evidence.mark_first_byte()
        if hasattr(evidence, "mark_sdk_response"):
            evidence.mark_sdk_response(observed_model=res.model_reported, provider_response_id=session_id)
        elif hasattr(evidence, "finish"):
            evidence.finish(observed_model=res.model_reported, provider_response_id=session_id)
    degraded_writer = bool(expected_model and requested_model != expected_model)
    degraded_writer_reason = (
        f"writer_override: expected={expected_model}, requested={requested_model}" if degraded_writer else None
    )
    provenance = {
        "transport": CLI_DRAFTING_TRANSPORT,
        "drafting_model_label": res.drafting_model_label or label,
        "model_requested": requested_model,
        "model_reported": res.model_reported,
        "session_id": res.session_id,
    }
    timing = {
        "started_at": started_wall,
        "first_byte_after_s": completed_after_s,
        "last_progress_after_s": completed_after_s,
        "completed_after_s": completed_after_s,
        "chunk_count": 1,
        "read_iterations": 1,
        "raw_output_chars": len(text),
        "stream": False,
        "transport": CLI_DRAFTING_TRANSPORT,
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
        # The approved pin that ran (verified against the CLI-reported model by run_claude).
        "model": requested_model,
        "expected_model": expected_model,
        "degraded_writer": degraded_writer,
        "degraded_writer_reason": degraded_writer_reason,
        "reasoning_effort": effort,
        "section_id": section_id or None,
        "conversation_id": res.session_id,
        "usage": usage,
        "transport_timing": timing,
        **provenance,
        "raw_response": {
            "id": res.session_id,
            "conversation_id": res.session_id,
            **provenance,
            "model": requested_model,
            "expected_model": expected_model,
            "degraded_writer": degraded_writer,
            "degraded_writer_reason": degraded_writer_reason,
            "reasoning_effort": effort,
            "usage": usage,
            "stop_reason": "end_turn",
            "stop_details": None,
            "stream": False,
            "transport_timing": timing,
            "content": [{"type": "text", "text": text}],
        },
    }


def call_ide_cli_generation(
    *,
    request: Mapping[str, Any],
    body: Mapping[str, Any],
    environ: Mapping[str, str] | None = None,
    timeout_s: float | None = None,
    evidence: Any = None,
    openai_cli_bin: str | None = None,
    downgrade_high_effort: bool = False,
) -> dict[str, Any]:
    """Execute one keyless CLI generation request and return the ExternalProvider transport dict.

    Approved Claude drafting pins go to the headless Claude CLI (``call_cli_drafting_generation``); OpenAI CLI
    reasoning pins go to ``codex exec``. Under ``claude_cli`` a drafting section never reaches the OpenAI CLI. A quota
    backup is tried only when it is a different model from the one that hit quota; otherwise the quota error
    fails closed (``ProviderGatewayError``).
    """
    requested_model = str(body.get("model") or request.get("model") or "").strip()
    if not requested_model:
        raise ProviderGatewayError("IDE CLI generation requires a non-empty model slug")
    if uses_cli_drafting(environ, model=requested_model):
        return call_cli_drafting_generation(
            request=request, body=body, environ=environ, timeout_s=timeout_s, evidence=evidence
        )
    section_id = _request_section_id(request)
    expected_map = expected_models_by_section()
    if generation_transport(environ) == CLI_DRAFTING_TRANSPORT and section_id and section_id in expected_map:
        raise ProviderGatewayError(
            f"section {section_id!r} must be drafted by an approved Claude model on the Claude CLI; "
            f"{requested_model!r} would draft on the OpenAI CLI"
        )
    assert_openai_cli_reasoning_model(requested_model, context="requested_model")
    primary_base = assert_openai_cli_reasoning_model(
        resolve_ide_cli_generation_slug(requested_model), context="resolved_slug"
    )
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
    cand_effort = _openai_cli_generation_effort(
        effort, protect_high_reasoning=protect_high_reasoning, downgrade_high_effort=downgrade_high_effort
    )
    candidates: list[tuple[str, str | None]] = [(primary_base, cand_effort)]
    for b_base in ide_cli_generation_quota_backups(section_id or None):
        if b_base not in approved_models:
            continue
        b_slug = assert_openai_cli_reasoning_model(b_base, context="quota_backup_model")
        if all(c[0] != b_slug for c in candidates):
            candidates.append((b_slug, cand_effort))
    ordered_candidates = [
        c for c in candidates if not is_openai_cli_model_quota_cooled_down(c[0])
    ] + [
        c for c in candidates if is_openai_cli_model_quota_cooled_down(c[0])
    ]
    cli_slug, active_eff = ordered_candidates[0]
    prompt = build_ide_cli_generation_prompt(
        system=body.get("system"),
        messages=body.get("messages"),
        fallback_prompt=str(request.get("prompt") or ""),
    )
    resolved_bin = _resolved_openai_cli_bin(environ, openai_cli_bin)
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
    last_exc: Exception | None = None
    for idx_c, (cand_slug, cand_eff) in enumerate(ordered_candidates):
        has_next = idx_c + 1 < len(ordered_candidates)
        try:
            res = run_openai_cli(
                prompt,
                cand_slug,
                effort=cand_eff,
                timeout_s=effective_timeout,
                openai_cli_bin=resolved_bin,
            )
            cli_slug = cand_slug
            active_eff = cand_eff
            break
        except UnapprovedJudgeModelError as exc:
            raise ProviderGatewayError(f"IDE CLI generation refused model {cand_slug!r}: {exc}") from exc
        except OpenAICliTransportError as exc:
            last_exc = exc
            if is_openai_cli_quota_failure(exc):
                mark_openai_cli_model_quota_exhausted(cand_slug, str(exc))
                if has_next:
                    continue
                break
            if has_next and isinstance(exc, OpenAICliModelUnavailableError):
                continue
            break
    if res is None:
        raise ProviderGatewayError(f"IDE CLI generation failed: {last_exc}") from last_exc

    # The OpenAI CLI never reports the served model: the receipt is the approved model that was requested.
    observed_model = str(res.model_requested or "").strip()
    assert_openai_cli_vendor_family_allowed(observed_model, context="observed_model")
    degraded_writer = bool(expected_model and observed_model and observed_model != expected_model)
    degraded_writer_reason = (
        f"quota_fallback: expected={expected_model}, observed={observed_model}, cli_slug={cli_slug}"
        if degraded_writer
        else None
    )

    completed_after_s = round(time.monotonic() - t0, 4)
    text = _strip_outer_json_fence(str(res.response or ""))
    usage = _normalize_usage(res.usage)
    thread_id = str(res.thread_id or "")
    if evidence is not None:
        if hasattr(evidence, "mark_first_byte") and not getattr(evidence, "first_byte_received", False):
            evidence.mark_first_byte()
        if hasattr(evidence, "mark_sdk_response"):
            evidence.mark_sdk_response(observed_model=observed_model, provider_response_id=thread_id)
        elif hasattr(evidence, "finish"):
            evidence.finish(observed_model=observed_model, provider_response_id=thread_id)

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
        "cli_transport": res.transport,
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
        "model": observed_model,
        "expected_model": expected_model,
        "degraded_writer": degraded_writer,
        "degraded_writer_reason": degraded_writer_reason,
        "reasoning_effort": res.effort or active_eff or effort,
        "section_id": section_id or None,
        "transport": "ide_cli",
        "cli_transport": res.transport,
        "model_requested": requested_model,
        "model_reported": res.model_reported,
        "thread_id": thread_id,
        "conversation_id": thread_id,
        "usage": usage,
        "transport_timing": timing,
        "raw_response": {
            "id": thread_id,
            "conversation_id": thread_id,
            "thread_id": thread_id,
            "transport": "ide_cli",
            "cli_transport": res.transport,
            "model": observed_model,
            "model_requested": requested_model,
            "model_reported": res.model_reported,
            "expected_model": expected_model,
            "degraded_writer": degraded_writer,
            "degraded_writer_reason": degraded_writer_reason,
            "reasoning_effort": res.effort or active_eff or effort,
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
    "CLI_DRAFTING_TRANSPORT",
    "COMMERCIAL_LLM_HOSTS",
    "EXTERNAL_API_FORBIDDEN_MESSAGE",
    "GENERATION_TIMEOUT_ENV",
    "GENERATION_TRANSPORT_ENV",
    "IDE_CLI_GENERATION_MARKER",
    "assert_external_api_allowed",
    "assert_generation_model_allowed",
    "assert_url_not_forbidden_commercial_llm",
    "assert_openai_cli_reasoning_model",
    "assert_openai_cli_vendor_family_allowed",
    "assert_vendor_family_allowed",
    "block_keyed_llm",
    "build_cli_drafting_prompt",
    "build_ide_cli_generation_prompt",
    "call_cli_drafting_generation",
    "call_ide_cli_generation",
    "cli_drafting_models",
    "cli_drafting_unavailable_reason",
    "openai_cli_forbidden_vendor_families",
    "expected_models_by_section",
    "external_api_forbidden",
    "forbidden_vendor_families",
    "generation_transport",
    "high_reasoning_roles",
    "ide_cli_generation_models",
    "ide_cli_generation_quota_backups",
    "ide_cli_generation_unavailable_reason",
    "is_cli_drafting_model",
    "is_openai_cli_reasoning_pin",
    "is_high_reasoning_ide_cli_request",
    "model_vendor_family",
    "resolve_ide_cli_generation_slug",
    "resolve_ide_cli_section_timeout_s",
    "uses_cli_drafting",
    "cli_drafting_desktop_bundle_allowed",
    "uses_ide_cli_generation",
]
