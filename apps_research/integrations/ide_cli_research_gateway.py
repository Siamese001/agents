"""Keyless CLI provider gateway for apps_research (Claude CLI drafts the brief, OpenAI CLI judges it).

Operator decision 12/18/2026: the research brief is drafting, so
:func:`invoke_ide_cli_company_brief` runs the pinned approved Claude model through the operator's
signed-in headless Claude CLI (``host_cli_drafting_transport.run_claude``). Judging is a non-drafting
role, so :func:`invoke_ide_cli_judge` runs the pinned OpenAI CLI judge through the headless OpenAI CLI
(``openai_cli_transport``). Both CLIs are keyless (provider keys are stripped from the child), run
without tools, and fail closed with a sealed receipt; there is no fallback model.

Model observation differs by CLI and every receipt says which applies:

* the Claude CLI reports the model that served the call; the gateway accepts it only when it is the
  pinned model (same approved label) and records the canonical pinned slug as ``observed_model``, with
  the CLI's raw report in ``observed_model_reported``;
* the OpenAI CLI never reports the served model (``OpenAICliResult.model_reported`` is always ``None``), so
  ``observed_model`` is the requested approved model and ``served_model_confirmed`` is ``False``.

The ``ide_cli`` names are historical and kept so every caller keeps importing.
"""

from __future__ import annotations

import hashlib
import json
import re
import subprocess
import time
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Final, Mapping, Sequence

from apps_research.config.model_pins import (
    GENERATION_PROVIDER,
    JUDGE_PROVIDER,
    AppsResearchModelPin,
    apps_rg_handoff_judge_pin,
    company_brief_generation_pin,
)
from infrastructure.config.env_loader import snapshot_process_env
from infrastructure.runtime.call_deadline import remaining_call_budget
from infrastructure.sdks_mcps.openai_cli_transport import (
    OpenAICliQuotaExhaustedError,
    OpenAICliTimeoutError,
    OpenAICliTransportError,
    openai_cli_ready,
    is_openai_cli_model_quota_cooled_down,
    is_openai_cli_quota_error,
    mark_openai_cli_model_quota_exhausted,
    run_openai_cli,
    run_openai_cli_structured,
)
from infrastructure.sdks_mcps.drafting_model_ssot import (
    UnapprovedDraftingModelError,
    UnapprovedJudgeModelError,
    approved_drafting_model_label,
)
from infrastructure.sdks_mcps.host_cli_drafting_transport import (
    ClaudeCliError,
    claude_cli_ready,
    run_claude,
)
from infrastructure.types.research_handoff_contracts import RESEARCH_GATEWAY_TIMEOUT_S

GATEWAY_ID: Final[str] = "apps_research.provider_gateway_v1"
PROVIDER_RECEIPT_SCHEMA: Final[str] = "apps_research.provider_attempt_validation.v1"
USAGE_EVENT_SCHEMA: Final[str] = "apps.external_model_usage_event.v1"
DEFAULT_IDE_CLI_TIMEOUT_S: Final[float] = RESEARCH_GATEWAY_TIMEOUT_S
_MAX_IDE_CLI_TIMEOUT_S: Final[float] = 300.0
_DEADLINE_MARGIN_S: Final[float] = 2.0
#: How the gateway knows the observed model, per CLI (stamped on every receipt).
CLAUDE_MODEL_OBSERVATION: Final[str] = "claude_cli_reported_model"
OPENAI_CLI_MODEL_OBSERVATION: Final[str] = "openai_cli_requested_model_served_model_unreported"
#: Appended to every drafting system prompt (the Claude CLI has no separate output-format switch).
DRAFTING_OUTPUT_DIRECTIVE: Final[str] = (
    "Return ONLY the requested output, with no preamble or commentary. When JSON is requested, return "
    "raw JSON with no markdown code fences."
)
_REDACTED: Final[str] = "[REDACTED]"
_SECRET_KEY_TOKENS: Final[tuple[str, ...]] = (
    "api_key",
    "apikey",
    "authorization",
    "token",
    "secret",
    "password",
    "bearer",
    "cookie",
    "set-cookie",
    "x-api-key",
    "x-goog-api-key",
)
_SECRET_VALUE_RE: Final[re.Pattern[str]] = re.compile(
    r"(?:sk-[A-Za-z0-9_\-]{6,}|AIza[A-Za-z0-9_\-]{6,}|Bearer\s+[A-Za-z0-9._\-]{6,})"
)
#: Errors a CLI runner raises for a failed call (typed transport errors, process and model-guard errors).
_CALL_ERRORS: Final[tuple[type[BaseException], ...]] = (
    ClaudeCliError,
    OpenAICliTransportError,
    UnapprovedDraftingModelError,
    UnapprovedJudgeModelError,
    TimeoutError,
    subprocess.TimeoutExpired,
    OSError,
    ValueError,
)


@dataclass(frozen=True)
class GatewayInvocationResult:
    """Verified keyless CLI provider result paired with sealed telemetry."""

    output: Any
    receipt: dict[str, Any]
    ledger_event: dict[str, Any]
    text: str = ""
    parsed: Any = None
    model: str = ""


class AppsResearchProviderGatewayError(RuntimeError):
    """Fail-closed gateway error carrying sanitized attempt receipt metadata."""

    def __init__(
        self,
        message: str,
        *,
        receipt: Mapping[str, Any] | None = None,
        cause: Exception | None = None,
    ) -> None:
        super().__init__(message)
        self.receipt: dict[str, Any] = dict(receipt or {})
        self.cause: Exception | None = cause

    @property
    def evidence(self) -> dict[str, Any]:
        return dict(self.receipt)


ProviderGatewayError = AppsResearchProviderGatewayError


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _sha256_json(payload: Any) -> str:
    encoded = json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str)
    return _sha256_text(encoded)


def _sanitize_error_text(text: Any) -> str:
    raw = str(text or "")
    scrubbed = _SECRET_VALUE_RE.sub(_REDACTED, raw)
    for k, val in snapshot_process_env().items():
        if val and any(tok in k.lower() for tok in _SECRET_KEY_TOKENS) and len(val) >= 6:
            scrubbed = scrubbed.replace(val, _REDACTED)
    return scrubbed[:400]


def redact_sensitive_mapping(payload: Any) -> Any:
    """Redact secret-bearing keys recursively without leaking credential substrings."""
    if isinstance(payload, Mapping):
        clean: dict[str, Any] = {}
        for k, v in payload.items():
            low = str(k).strip().lower()
            if any(tok in low for tok in _SECRET_KEY_TOKENS):
                clean[str(k)] = _REDACTED
            else:
                clean[str(k)] = redact_sensitive_mapping(v)
        return clean
    if isinstance(payload, list):
        return [redact_sensitive_mapping(v) for v in payload]
    if isinstance(payload, tuple):
        return [redact_sensitive_mapping(v) for v in payload]
    if isinstance(payload, str):
        return _SECRET_VALUE_RE.sub(_REDACTED, payload)
    return payload


def _message_text(content: Any) -> str:
    if isinstance(content, list):
        bits = [str(item.get("text") or "") for item in content if isinstance(item, Mapping)]
        return "\n".join(b for b in bits if b).strip()
    return str(content or "").strip()


def _body_parts(body: Any) -> tuple[str, str]:
    """Split a request body into ``(system, user)`` text.

    The apps_rg handoff judge (``apps_rg_handoff.py``) still builds its request body from
    ``systemInstruction`` and ``contents`` parts, so that shape is read here; any other body is
    treated as the user text.
    """
    raw_body = body.decode("utf-8", errors="replace") if isinstance(body, (bytes, bytearray)) else str(body)
    try:
        parsed = json.loads(raw_body)
    except (ValueError, TypeError):
        parsed = None
    if isinstance(parsed, Mapping):
        sys_parts = (parsed.get("systemInstruction") or {}).get("parts") or []
        sys_text = "\n".join(str(p.get("text") or "") for p in sys_parts if isinstance(p, Mapping)).strip()
        user_texts: list[str] = []
        for content_item in parsed.get("contents") or []:
            if isinstance(content_item, Mapping):
                for p in content_item.get("parts") or []:
                    if isinstance(p, Mapping) and str(p.get("text") or "").strip():
                        user_texts.append(str(p.get("text") or "").strip())
        if sys_text or user_texts:
            return sys_text, "\n\n".join(user_texts)
    return "", raw_body.strip()


def _prompt_parts(
    *,
    prompt: str = "",
    system_prompt: str = "",
    user_prompt: str = "",
    messages: Sequence[Mapping[str, Any]] | None = None,
    body: Any = None,
) -> tuple[str, str]:
    """Return ``(system, user)`` text from whichever input form the caller used."""
    if isinstance(prompt, str) and prompt.strip():
        return "", prompt
    if messages:
        sys_bits: list[str] = []
        turns: list[str] = []
        for msg in messages:
            role = str(msg.get("role") or "user").strip().lower()
            text = _message_text(msg.get("content"))
            if not text:
                continue
            if role == "system":
                sys_bits.append(text)
            else:
                turns.append(text if role == "user" else f"[{role.upper()}]\n{text}")
        if sys_bits or turns:
            return "\n\n".join(sys_bits), "\n\n".join(turns)
    if system_prompt or user_prompt:
        return str(system_prompt or "").strip(), str(user_prompt or "").strip()
    if body is not None:
        return _body_parts(body)
    return "", ""


def _combined_prompt(system: str, user: str) -> str:
    """One prompt text for a CLI that takes no separate system prompt (and for the request digest)."""
    if system and user:
        return f"[SYSTEM]\n{system}\n\n[USER]\n{user}"
    return system or user


def _json_schema(schema: Any) -> Any:
    """Lower-case upper-case ``type`` names (``OBJECT``, ``STRING``) so the schema is JSON Schema."""
    if isinstance(schema, list):
        return [_json_schema(item) for item in schema]
    if not isinstance(schema, Mapping):
        return schema
    out: dict[str, Any] = {}
    for key, value in schema.items():
        if key == "type" and isinstance(value, str):
            out[key] = value.lower()
        elif key == "type" and isinstance(value, list):
            out[key] = [str(v).lower() for v in value]
        else:
            out[key] = _json_schema(value)
    return out


def _parse_json_candidate(raw_text: str) -> Any:
    text = raw_text.strip()
    if text.startswith("```"):
        lines = text.splitlines()
        if lines and lines[0].startswith("```"):
            lines = lines[1:]
        if lines and lines[-1].strip() == "```":
            lines = lines[:-1]
        text = "\n".join(lines).strip()
    return json.loads(text)


def _normalize_usage(raw_usage: Mapping[str, Any] | None) -> dict[str, int]:
    """Usage from either CLI. Both count thinking tokens inside ``output_tokens``."""
    usage = dict(raw_usage or {})
    prompt_tokens = int(usage.get("prompt_tokens") or usage.get("input_tokens") or 0)
    completion_tokens = int(usage.get("completion_tokens") or usage.get("output_tokens") or 0)
    thought_tokens = int(usage.get("thinking_tokens") or usage.get("reasoning_tokens") or 0)
    cached_tokens = int(
        usage.get("cached_input_tokens")
        or usage.get("cache_read_input_tokens")
        or usage.get("cached_tokens")
        or 0
    )
    total_tokens = int(usage.get("total_tokens") or (prompt_tokens + completion_tokens))
    return {
        "prompt_tokens": max(0, prompt_tokens),
        "completion_tokens": max(0, completion_tokens),
        "thought_tokens": max(0, thought_tokens),
        "cached_tokens": max(0, cached_tokens),
        "total_tokens": max(0, total_tokens),
    }


def _append_usage_event(
    *,
    event: Mapping[str, Any],
    ledger_path: Path | None = None,
    artifact_dir: str | Path | None = None,
) -> None:
    targets: list[Path] = []
    if ledger_path is not None:
        targets.append(Path(ledger_path))
    if artifact_dir:
        targets.append(Path(artifact_dir) / "external_model_usage_ledger.jsonl")
    line = json.dumps(dict(event), sort_keys=True, separators=(",", ":")) + "\n"
    for target in targets:
        try:
            target.parent.mkdir(parents=True, exist_ok=True)
            with target.open("a", encoding="utf-8") as handle:
                handle.write(line)
        except OSError:
            pass


def _build_receipt_and_event(
    *,
    pin: AppsResearchModelPin,
    requested_model: str,
    observed_model: str,
    effort: str,
    run_id: str,
    trace_id: str,
    request_digest: str,
    attempt_id: str,
    provider_response_id: str,
    transport_ok: bool,
    schema_ok: bool,
    pin_ok: bool,
    app_ok: bool,
    terminal_status: str,
    validation_reason: str,
    usage: Mapping[str, Any],
    duration_seconds: float | None = None,
    error_detail: str = "",
    observed_model_reported: str = "",
) -> tuple[dict[str, Any], dict[str, Any]]:
    overall_success = bool(transport_ok and schema_ok and pin_ok and app_ok and terminal_status == "SUCCESS")
    logical_attempt_id = f"{run_id}:logical:{pin.role}"
    transport_attempt_id = f"{logical_attempt_id}:transport:1"
    norm_usage = _normalize_usage(usage)
    is_claude = pin.provider == GENERATION_PROVIDER
    receipt = {
        "schema_version": PROVIDER_RECEIPT_SCHEMA,
        "gateway_id": GATEWAY_ID,
        "role": pin.role,
        "provider": pin.provider,
        "provider_key": pin.provider_key,
        "transport": pin.provider,
        "requested_model": requested_model,
        "observed_model": observed_model,
        "observed_model_reported": observed_model_reported,
        "model_observation_source": CLAUDE_MODEL_OBSERVATION if is_claude else OPENAI_CLI_MODEL_OBSERVATION,
        "served_model_confirmed": bool(is_claude and observed_model and transport_ok and pin_ok),
        "reasoning_effort": effort,
        "attempt_id": attempt_id,
        "logical_attempt_id": logical_attempt_id,
        "transport_attempt_id": transport_attempt_id,
        "run_id": run_id,
        "trace_id": trace_id,
        "request_digest": request_digest,
        "provider_response_id": provider_response_id,
        "lifecycle": {
            "local_dispatch_started": True,
            "request_bytes_sent": transport_ok or terminal_status != "CLI_UNAVAILABLE",
            "sdk_response_returned": False,
            "cli_invoked": terminal_status not in {"CLI_UNAVAILABLE", "QUOTA_COOLDOWN", "EMPTY_PROMPT"},
            "remote_outcome": "PROVIDER_RESPONDED" if transport_ok else terminal_status,
        },
        "transport_response_received": transport_ok,
        "response_schema_valid": schema_ok,
        "model_pin_valid": pin_ok,
        "application_output_valid": app_ok,
        "overall_success": overall_success,
        "terminal_status": terminal_status,
        "validation_reason": validation_reason,
        "duration_seconds": duration_seconds,
        "usage": norm_usage,
        "error": _sanitize_error_text(error_detail) if error_detail else "",
        "recorded_at_utc": _utc_now(),
    }
    event_body = {
        "schema_version": USAGE_EVENT_SCHEMA,
        "gateway_id": GATEWAY_ID,
        "provider_role": pin.role,
        "provider": pin.provider,
        "requested_model": requested_model,
        "observed_model": observed_model,
        "request_digest": request_digest,
        "outcome": "SUCCESS" if overall_success else "FAIL",
        "provider_status": "VALIDATED_SUCCESS" if overall_success else terminal_status,
        "transport_response_received": transport_ok,
        "response_schema_valid": schema_ok,
        "model_pin_valid": pin_ok,
        "application_output_valid": app_ok,
        "overall_success": overall_success,
        "attempt_id": attempt_id,
        "logical_attempt_id": logical_attempt_id,
        "transport_attempt_id": transport_attempt_id,
        "run_id": run_id,
        "trace_id": trace_id,
        "usage": norm_usage,
        **norm_usage,
    }
    event = dict(event_body)
    event["event_digest"] = _sha256_json(event_body)
    receipt["ledger_event"] = event
    receipt["ledger_event_digest"] = event["event_digest"]
    return receipt, event


def _is_timeout(exc: BaseException) -> bool:
    return isinstance(exc, (TimeoutError, subprocess.TimeoutExpired, OpenAICliTimeoutError)) or (
        "timed out" in str(exc).lower()
    )


def _observe_claude(pin: AppsResearchModelPin, result: Any) -> tuple[str, str, str]:
    """``(observed_model, raw_reported, mismatch_detail)`` for a Claude CLI result."""
    reported = str(getattr(result, "model_reported", "") or "").strip()
    requested = str(getattr(result, "model_requested", "") or "").strip()
    try:
        same = bool(reported) and approved_drafting_model_label(reported) == approved_drafting_model_label(pin.model)
    except UnapprovedDraftingModelError:
        same = False
    if requested != pin.model or not same:
        return reported, reported, f"requested {pin.model!r}, CLI ran {requested!r} and reported {reported!r}"
    return pin.model, reported, ""


def _observe_openai_cli(pin: AppsResearchModelPin, result: Any) -> tuple[str, str, str]:
    """``(observed_model, raw_reported, mismatch_detail)`` for an OpenAI CLI result (no served-model report)."""
    requested = str(getattr(result, "model_requested", "") or "").strip()
    reported = getattr(result, "model_reported", None)
    reported_text = str(reported or "").strip()
    if requested != pin.model or (reported_text and reported_text != pin.model):
        return requested, reported_text, f"requested {pin.model!r}, CLI ran {requested!r} and reported {reported_text!r}"
    return requested, reported_text, ""


def _invoke_cli(
    *,
    pin: AppsResearchModelPin,
    system_text: str,
    user_text: str,
    run_id: str,
    trace_id: str,
    effort: str,
    json_schema: dict[str, Any] | None = None,
    expect_json: bool = False,
    application_validator: Callable[[Any], Any] | None = None,
    expected_model: str | None = None,
    timeout_s: float | None = None,
    ledger_path: Path | None = None,
    artifact_dir: str | Path | None = None,
    runner: Callable[..., Any] | None = None,
    allow_default_app_bundle: bool = True,
) -> GatewayInvocationResult:
    is_claude = pin.provider == GENERATION_PROVIDER
    if pin.provider not in {GENERATION_PROVIDER, JUDGE_PROVIDER}:
        raise AppsResearchProviderGatewayError(
            f"Pin provider must be {GENERATION_PROVIDER!r} or {JUDGE_PROVIDER!r}; got {pin.provider!r}"
        )
    scope_ctx: Mapping[str, str] = {}
    try:
        from apps_model_telemetry.external_model_usage import (  # noqa: PLC0415
            current_external_model_usage_context,
        )

        scope_ctx = current_external_model_usage_context() or {}
    except ImportError:
        scope_ctx = {}
    resolved_run_id = (
        str(run_id or "").strip()
        or str(scope_ctx.get("run_id") or "").strip()
        or f"run-{uuid.uuid4().hex[:12]}"
    )
    resolved_trace_id = (
        str(trace_id or "").strip()
        or str(scope_ctx.get("trace_id") or "").strip()
        or f"trace-{uuid.uuid4().hex[:12]}"
    )
    prompt_text = _combined_prompt(system_text, user_text)
    request_digest = _sha256_text(prompt_text)
    attempt_id = f"attempt-{uuid.uuid4().hex[:10]}"

    def _fail(
        status: str,
        message: str,
        *,
        reason: str | None = None,
        detail: str = "",
        observed: str = "",
        reported: str = "",
        response_id: str = "",
        usage: Mapping[str, Any] | None = None,
        transport_ok: bool = False,
        schema_ok: bool = False,
        pin_ok: bool = False,
        duration: float | None = None,
        cause: BaseException | None = None,
    ) -> AppsResearchProviderGatewayError:
        receipt, event = _build_receipt_and_event(
            pin=pin,
            requested_model=pin.model,
            observed_model=observed,
            effort=effort,
            run_id=resolved_run_id,
            trace_id=resolved_trace_id,
            request_digest=request_digest,
            attempt_id=attempt_id,
            provider_response_id=response_id,
            transport_ok=transport_ok,
            schema_ok=schema_ok,
            pin_ok=pin_ok,
            app_ok=False,
            terminal_status=status,
            validation_reason=reason or status,
            usage=usage or {},
            duration_seconds=duration,
            error_detail=detail or message,
            observed_model_reported=reported,
        )
        _append_usage_event(event=event, ledger_path=ledger_path, artifact_dir=artifact_dir)
        err = AppsResearchProviderGatewayError(message, receipt=receipt)
        err.__cause__ = cause
        return err

    if not prompt_text.strip():
        raise _fail("EMPTY_PROMPT", "empty prompt rejected fail-closed")
    if expected_model and expected_model != pin.model:
        raise AppsResearchProviderGatewayError(
            f"Requested expected_model={expected_model!r} violates pin model={pin.model!r}"
        )
    if not is_claude and is_openai_cli_model_quota_cooled_down(pin.model):
        raise _fail("QUOTA_COOLDOWN", f"OpenAI CLI judge model {pin.model} is in quota cooldown")

    configured_timeout = min(
        max(float(timeout_s if timeout_s is not None else DEFAULT_IDE_CLI_TIMEOUT_S), 1.0),
        _MAX_IDE_CLI_TIMEOUT_S,
    )
    # R-NEST: never outlive the caller's deadline (research boundary or bounded subprocess parent).
    bounded_timeout = max(1, int(remaining_call_budget(configured_timeout, margin_s=_DEADLINE_MARGIN_S)))
    schema = _json_schema(json_schema) if json_schema is not None else None

    call_kwargs: dict[str, Any] = {"model": pin.model, "effort": effort, "timeout_s": bounded_timeout}
    if runner is None:
        if is_claude:
            ready_ok, ready_reason = claude_cli_ready(allow_desktop_bundle=allow_default_app_bundle)
        else:
            ready_ok, ready_reason = openai_cli_ready()
        if not ready_ok:
            raise _fail("CLI_UNAVAILABLE", f"{pin.provider} unavailable: {ready_reason}", detail=ready_reason)
        # Each transport resolves (and re-verifies) its own binary when it runs.
        if is_claude:
            call_kwargs["allow_desktop_bundle"] = allow_default_app_bundle
            runner = run_claude
        else:
            runner = run_openai_cli_structured if schema is not None else run_openai_cli
    if is_claude:
        # The governed system prompt replaces the CLI's default coding-agent prompt, and the output
        # directive is always present, so even a prompt-only caller never drafts under Claude Code's own
        # instructions. The request travels on stdin (a system-only request sends its text there).
        stdin_text, governed_system = (user_text, system_text) if user_text.strip() else (system_text, "")
        call_kwargs["system_prompt"] = (
            f"{governed_system}\n\n{DRAFTING_OUTPUT_DIRECTIVE}" if governed_system else DRAFTING_OUTPUT_DIRECTIVE
        )
        call_kwargs["json_schema"] = schema
        call_input = stdin_text
    else:
        if schema is not None:
            call_kwargs["json_schema"] = schema
        call_input = prompt_text

    t0 = time.monotonic()
    try:
        result = runner(call_input, **call_kwargs)
    except _CALL_ERRORS as exc:
        detail = f"{type(exc).__name__}: {exc}"
        if _is_timeout(exc):
            raise _fail(
                "TRANSPORT_TIMEOUT",
                f"{pin.provider} transport timed out: {_sanitize_error_text(detail)}",
                detail=detail,
                duration=time.monotonic() - t0,
                cause=exc,
            ) from exc
        quota = isinstance(exc, OpenAICliQuotaExhaustedError) or is_openai_cli_quota_error(exc)
        if quota and not is_claude:
            mark_openai_cli_model_quota_exhausted(pin.model, _sanitize_error_text(exc))
        status = "QUOTA_EXHAUSTED" if quota else "TRANSPORT_ERROR"
        raise _fail(
            status,
            f"{pin.provider} invocation failed for model={pin.model}: {_sanitize_error_text(detail)}",
            detail=detail,
            duration=time.monotonic() - t0,
            cause=exc,
        ) from exc

    raw_usage = getattr(result, "usage", {}) or {}
    response_id = str(
        getattr(result, "session_id" if is_claude else "thread_id", "") or ""
    ).strip()
    duration_s = getattr(result, "duration_seconds", None)
    if duration_s is None:
        duration_s = time.monotonic() - t0
    observed_model, reported, mismatch = (_observe_claude if is_claude else _observe_openai_cli)(pin, result)
    common = {
        "observed": observed_model,
        "reported": reported,
        "response_id": response_id,
        "usage": raw_usage,
        "duration": duration_s,
    }
    if mismatch:
        raise _fail(
            "MODEL_PIN_MISMATCH",
            f"{pin.provider} model pin mismatch: {mismatch}",
            detail=mismatch,
            transport_ok=True,
            **common,
        )

    structured = getattr(result, "structured_output", None)
    raw_text = str(getattr(result, "response", "") or "")
    if not raw_text.strip() and structured is not None:
        raw_text = json.dumps(structured, sort_keys=True)
    if not raw_text.strip():
        raise _fail(
            "EMPTY_RESPONSE",
            f"{pin.provider} returned empty response for model={pin.model}",
            transport_ok=True,
            pin_ok=True,
            **common,
        )

    app_output: Any = raw_text
    if application_validator is not None:
        try:
            app_output = application_validator(raw_text)
        except Exception as exc:  # guardian: allow-broad-exception -- application validators may raise ValueError, GraderError, or domain errors
            raise _fail(
                "APPLICATION_VALIDATION_FAILED",
                f"{pin.provider} output failed validation: {_sanitize_error_text(exc)}",
                detail=f"{type(exc).__name__}: {exc}",
                transport_ok=True,
                schema_ok=True,
                pin_ok=True,
                cause=exc,
                **common,
            ) from exc

    parsed_payload: Any = (
        structured if structured is not None else (app_output if isinstance(app_output, (dict, list)) else None)
    )
    if (expect_json or json_schema is not None) and parsed_payload is None:
        try:
            parsed_payload = _parse_json_candidate(raw_text)
        except (ValueError, TypeError) as exc:
            raise _fail(
                "INVALID_JSON",
                f"{pin.provider} returned invalid JSON for model={pin.model}: {exc}",
                reason="RESPONSE_SCHEMA_INVALID",
                detail=f"invalid JSON output: {exc}",
                transport_ok=True,
                pin_ok=True,
                cause=exc,
                **common,
            ) from exc

    receipt, event = _build_receipt_and_event(
        pin=pin,
        requested_model=pin.model,
        observed_model=observed_model,
        effort=effort,
        run_id=resolved_run_id,
        trace_id=resolved_trace_id,
        request_digest=request_digest,
        attempt_id=attempt_id,
        provider_response_id=response_id,
        transport_ok=True,
        schema_ok=True,
        pin_ok=True,
        app_ok=True,
        terminal_status="SUCCESS",
        validation_reason="ALL_VALIDATIONS_PASSED",
        usage=raw_usage,
        duration_seconds=duration_s,
        observed_model_reported=reported,
    )
    _append_usage_event(event=event, ledger_path=ledger_path, artifact_dir=artifact_dir)
    return GatewayInvocationResult(
        output=app_output,
        receipt=receipt,
        ledger_event=event,
        text=raw_text,
        parsed=parsed_payload,
        model=observed_model,
    )


def invoke_ide_cli_company_brief(
    *,
    prompt: str = "",
    system_prompt: str = "",
    user_prompt: str = "",
    messages: Sequence[Mapping[str, Any]] | None = None,
    run_id: str = "",
    trace_id: str = "",
    json_schema: dict[str, Any] | None = None,
    json_mode: bool = False,
    max_output_tokens: int | None = None,
    max_completion_tokens: int | None = None,
    expected_model: str | None = None,
    timeout: float | None = None,
    timeout_s: float | None = None,
    application_validator: Callable[[Any], Any] | None = None,
    ledger_path: Path | None = None,
    artifact_dir: str | Path | None = None,
    claude_runner: Callable[..., Any] | None = None,
    allow_default_app_bundle: bool = True,
) -> GatewayInvocationResult:
    """Draft the research brief with the pinned Claude model on the keyless headless Claude CLI.

    System messages become the CLI's system prompt; the rest goes on stdin. The CLI has no output-token
    cap, so ``max_output_tokens`` / ``max_completion_tokens`` are accepted and not sent.
    """
    _ = (max_output_tokens, max_completion_tokens)
    pin = company_brief_generation_pin()
    system_text, user_text = _prompt_parts(
        prompt=prompt,
        system_prompt=system_prompt,
        user_prompt=user_prompt,
        messages=messages,
    )
    return _invoke_cli(
        pin=pin,
        system_text=system_text,
        user_text=user_text,
        run_id=run_id,
        trace_id=trace_id,
        effort=pin.reasoning_effort,
        json_schema=json_schema,
        expect_json=bool(json_mode or json_schema is not None),
        application_validator=application_validator,
        expected_model=expected_model,
        timeout_s=timeout_s if timeout_s is not None else timeout,
        ledger_path=ledger_path,
        artifact_dir=artifact_dir,
        runner=claude_runner,
        allow_default_app_bundle=allow_default_app_bundle,
    )


def invoke_ide_cli_judge(
    *,
    prompt: str = "",
    system_prompt: str = "",
    user_prompt: str = "",
    messages: Sequence[Mapping[str, Any]] | None = None,
    body: Any = None,
    run_id: str = "",
    trace_id: str = "",
    json_schema: dict[str, Any] | None = None,
    thinking_level: str | None = None,
    max_output_tokens: int | None = None,
    expected_model: str | None = None,
    timeout: float | None = None,
    timeout_s: float | None = None,
    application_validator: Callable[[Any], Any] | None = None,
    ledger_path: Path | None = None,
    artifact_dir: str | Path | None = None,
    openai_cli_runner: Callable[..., Any] | None = None,
    allow_default_app_bundle: bool = True,
    max_transport_attempts: int = 1,
    retry_backoff_base_seconds: float = 0.0,
    retry_backoff_max_seconds: float = 0.0,
) -> GatewayInvocationResult:
    """Run the pinned apps_rg handoff judge (OpenAI CLI) on the keyless headless OpenAI CLI.

    ``json_schema`` may use lower- or upper-case ``type`` names; it is sent as a strict copy and the
    answer is validated against it. One transport attempt per call: retries belong to the caller.
    """
    _ = (
        max_output_tokens,
        max_transport_attempts,
        retry_backoff_base_seconds,
        retry_backoff_max_seconds,
        allow_default_app_bundle,
    )
    pin = apps_rg_handoff_judge_pin()
    effort = str(thinking_level or pin.reasoning_effort).strip().lower() or pin.reasoning_effort
    system_text, user_text = _prompt_parts(
        prompt=prompt,
        system_prompt=system_prompt,
        user_prompt=user_prompt,
        messages=messages,
        body=body,
    )
    return _invoke_cli(
        pin=pin,
        system_text=system_text,
        user_text=user_text,
        run_id=run_id,
        trace_id=trace_id,
        effort=effort,
        json_schema=json_schema,
        expect_json=json_schema is not None,
        application_validator=application_validator,
        expected_model=expected_model,
        timeout_s=timeout_s if timeout_s is not None else timeout,
        ledger_path=ledger_path,
        artifact_dir=artifact_dir,
        runner=openai_cli_runner,
    )


def is_retryable_ide_cli_transport_error(exc: BaseException) -> bool:
    """Return True only for pre-response transport/timeout/rate-limit errors."""
    if isinstance(exc, (TimeoutError, subprocess.TimeoutExpired, OpenAICliTimeoutError)):
        return True
    receipt = getattr(exc, "receipt", None)
    if isinstance(receipt, Mapping):
        reason = str(receipt.get("validation_reason") or receipt.get("terminal_status") or "").upper()
        if reason in {"WAIT_RESPONSE_HEADERS", "TRANSPORT_TIMEOUT", "QUOTA_EXHAUSTED"}:
            return True
        if reason in {"RESPONSE_SCHEMA_VALIDATION", "RESPONSE_SCHEMA_INVALID", "MODEL_PIN_MISMATCH", "EMPTY_PROMPT"}:
            return False
    return is_openai_cli_quota_error(exc)


def compute_ide_cli_retry_delay_seconds(
    *,
    transport_attempt: int,
    base_seconds: float = 0.5,
    max_seconds: float = 4.0,
    uniform: Callable[[float, float], float] | None = None,
) -> float:
    """Compute bounded exponential backoff with jitter for CLI retries."""
    attempt = max(1, int(transport_attempt))
    delay = min(float(max_seconds), float(base_seconds) * (2 ** max(0, attempt - 1)))
    if uniform is not None:
        delay += float(uniform(0.0, min(0.25, float(base_seconds))))
    return min(float(max_seconds), max(0.0, delay))


__all__ = [
    "AppsResearchProviderGatewayError",
    "CLAUDE_MODEL_OBSERVATION",
    "OPENAI_CLI_MODEL_OBSERVATION",
    "DEFAULT_IDE_CLI_TIMEOUT_S",
    "DRAFTING_OUTPUT_DIRECTIVE",
    "GATEWAY_ID",
    "GatewayInvocationResult",
    "PROVIDER_RECEIPT_SCHEMA",
    "ProviderGatewayError",
    "USAGE_EVENT_SCHEMA",
    "compute_ide_cli_retry_delay_seconds",
    "invoke_ide_cli_company_brief",
    "invoke_ide_cli_judge",
    "is_retryable_ide_cli_transport_error",
    "redact_sensitive_mapping",
]
