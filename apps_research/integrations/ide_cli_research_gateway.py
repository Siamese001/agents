"""Keyless Antigravity IDE CLI provider gateway for apps_research."""

from __future__ import annotations

import hashlib
import json
from infrastructure.config.env_loader import snapshot_process_env
import re
import subprocess
import time
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Final, Mapping, Sequence

from apps_research.config.model_pins import (
    AppsResearchModelPin,
    apps_rg_handoff_judge_pin,
    company_brief_generation_pin,
)
from infrastructure.runtime.call_deadline import remaining_call_budget
from infrastructure.types.research_handoff_contracts import RESEARCH_GATEWAY_TIMEOUT_S
from infrastructure.sdks_mcps.agy_cli_transport import (
    AgyQuotaExhaustedError,
    AgyTransportError,
    ide_cli_ready,
    is_agy_model_quota_cooled_down,
    is_agy_quota_error,
    mark_agy_model_quota_exhausted,
    resolve_agy_bin,
    run_agy,
)

GATEWAY_ID: Final[str] = "apps_research.provider_gateway_v1"
PROVIDER_RECEIPT_SCHEMA: Final[str] = "apps_research.provider_attempt_validation.v1"
USAGE_EVENT_SCHEMA: Final[str] = "apps.external_model_usage_event.v1"
DEFAULT_IDE_CLI_TIMEOUT_S: Final[float] = RESEARCH_GATEWAY_TIMEOUT_S
_MAX_IDE_CLI_TIMEOUT_S: Final[float] = 300.0
_DEADLINE_MARGIN_S: Final[float] = 2.0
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


@dataclass(frozen=True)
class GatewayInvocationResult:
    """Verified keyless IDE CLI provider result paired with sealed telemetry."""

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


def _build_prompt_from_inputs(
    *,
    prompt: str = "",
    system_prompt: str = "",
    user_prompt: str = "",
    messages: Sequence[Mapping[str, Any]] | None = None,
    body: Any = None,
) -> str:
    if isinstance(prompt, str) and prompt.strip():
        return prompt
    if messages:
        parts: list[str] = []
        for msg in messages:
            role = str(msg.get("role") or "user").strip().upper()
            content = msg.get("content")
            if isinstance(content, list):
                text_bits = [
                    str(item.get("text") or "")
                    for item in content
                    if isinstance(item, Mapping)
                ]
                body_text = "\n".join(b for b in text_bits if b).strip()
            else:
                body_text = str(content or "").strip()
            if body_text:
                parts.append(f"[{role}]\n{body_text}")
        if parts:
            return "\n\n".join(parts)
    if system_prompt or user_prompt:
        segs = [s for s in (f"[SYSTEM]\n{system_prompt}".strip() if system_prompt else "", f"[USER]\n{user_prompt}".strip() if user_prompt else "") if s]
        if segs:
            return "\n\n".join(segs)
    if body is not None:
        raw_body = body.decode("utf-8", errors="replace") if isinstance(body, (bytes, bytearray)) else str(body)
        try:
            parsed = json.loads(raw_body)
            if isinstance(parsed, Mapping):
                sys_parts = ((parsed.get("systemInstruction") or {}).get("parts") or [])
                sys_text = "\n".join(str(p.get("text") or "") for p in sys_parts if isinstance(p, Mapping)).strip()
                user_texts: list[str] = []
                for content_item in parsed.get("contents") or []:
                    if isinstance(content_item, Mapping):
                        for p in content_item.get("parts") or []:
                            if isinstance(p, Mapping) and str(p.get("text") or "").strip():
                                user_texts.append(str(p.get("text") or "").strip())
                joined = "\n\n".join(
                    s for s in (f"[SYSTEM]\n{sys_text}" if sys_text else "", "\n\n".join(user_texts)) if s
                ).strip()
                if joined:
                    return joined
        except (ValueError, TypeError, AttributeError):
            pass
        if raw_body.strip():
            return raw_body.strip()
    return ""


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
    usage = dict(raw_usage or {})
    prompt_tokens = int(
        usage.get("prompt_tokens")
        or usage.get("input_tokens")
        or usage.get("promptTokenCount")
        or 0
    )
    completion_tokens = int(
        usage.get("completion_tokens")
        or usage.get("output_tokens")
        or usage.get("candidatesTokenCount")
        or 0
    )
    thought_tokens = int(
        usage.get("thought_tokens")
        or usage.get("reasoning_tokens")
        or usage.get("thoughtsTokenCount")
        or 0
    )
    cached_tokens = int(
        usage.get("cached_tokens")
        or usage.get("cache_read_input_tokens")
        or usage.get("cachedContentTokenCount")
        or 0
    )
    total_tokens = int(
        usage.get("total_tokens")
        or usage.get("totalTokenCount")
        or (prompt_tokens + completion_tokens + thought_tokens)
    )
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
) -> tuple[dict[str, Any], dict[str, Any]]:
    overall_success = bool(transport_ok and schema_ok and pin_ok and app_ok and terminal_status == "SUCCESS")
    logical_attempt_id = f"{run_id}:logical:{pin.role}"
    transport_attempt_id = f"{logical_attempt_id}:transport:1"
    norm_usage = _normalize_usage(usage)
    receipt = {
        "schema_version": PROVIDER_RECEIPT_SCHEMA,
        "gateway_id": GATEWAY_ID,
        "role": pin.role,
        "provider": pin.provider,
        "provider_key": pin.provider_key,
        "requested_model": requested_model,
        "observed_model": observed_model,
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
            "request_bytes_sent": transport_ok or terminal_status != "IDE_CLI_UNAVAILABLE",
            "sdk_response_returned": False,
            "ide_cli_invoked": True,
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


def _invoke_ide_cli(
    *,
    pin: AppsResearchModelPin,
    prompt_text: str,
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
    agy_runner: Callable[..., Any] | None = None,
    allow_default_app_bundle: bool = True,
) -> GatewayInvocationResult:
    if pin.provider != "ide_cli":
        raise AppsResearchProviderGatewayError(
            f"Pin provider must be 'ide_cli'; got {pin.provider!r}"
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
    if not prompt_text.strip():
        receipt, event = _build_receipt_and_event(
            pin=pin,
            requested_model=pin.model,
            observed_model="",
            effort=effort,
            run_id=resolved_run_id,
            trace_id=resolved_trace_id,
            request_digest=_sha256_text(""),
            attempt_id=f"attempt-{uuid.uuid4().hex[:8]}",
            provider_response_id="",
            transport_ok=False,
            schema_ok=False,
            pin_ok=False,
            app_ok=False,
            terminal_status="EMPTY_PROMPT",
            validation_reason="EMPTY_PROMPT",
            usage={},
            error_detail="empty prompt rejected fail-closed",
        )
        _append_usage_event(event=event, ledger_path=ledger_path, artifact_dir=artifact_dir)
        raise AppsResearchProviderGatewayError("empty prompt rejected fail-closed", receipt=receipt)

    if expected_model and expected_model != pin.model:
        raise AppsResearchProviderGatewayError(
            f"Requested expected_model={expected_model!r} violates pin model={pin.model!r}"
        )

    configured_timeout = min(
        max(float(timeout_s if timeout_s is not None else DEFAULT_IDE_CLI_TIMEOUT_S), 1.0),
        _MAX_IDE_CLI_TIMEOUT_S,
    )
    # R-NEST: never outlive the caller's deadline (research boundary or bounded subprocess parent).
    bounded_timeout = max(1.0, remaining_call_budget(configured_timeout, margin_s=_DEADLINE_MARGIN_S))
    request_digest = _sha256_text(prompt_text)
    attempt_id = f"attempt-{uuid.uuid4().hex[:10]}"

    candidates: list[str] = []
    if not is_agy_model_quota_cooled_down(pin.model):
        candidates.append(pin.model)
    failover = str(pin.quota_failover_model or "").strip()
    if failover and failover != pin.model and not is_agy_model_quota_cooled_down(failover):
        candidates.append(failover)

    if not candidates:
        receipt, event = _build_receipt_and_event(
            pin=pin,
            requested_model=pin.model,
            observed_model="",
            effort=effort,
            run_id=resolved_run_id,
            trace_id=resolved_trace_id,
            request_digest=request_digest,
            attempt_id=attempt_id,
            provider_response_id="",
            transport_ok=False,
            schema_ok=False,
            pin_ok=False,
            app_ok=False,
            terminal_status="QUOTA_COOLDOWN",
            validation_reason="QUOTA_COOLDOWN",
            usage={},
            error_detail="primary and failover IDE models are in quota cooldown",
        )
        _append_usage_event(event=event, ledger_path=ledger_path, artifact_dir=artifact_dir)
        raise AppsResearchProviderGatewayError(
            "primary and failover IDE models are in quota cooldown",
            receipt=receipt,
        )

    resolved_agy_bin: str | None = None
    if agy_runner is None:
        ready_ok, ready_reason = ide_cli_ready(allow_default_app_bundle=allow_default_app_bundle)
        if not ready_ok:
            receipt, event = _build_receipt_and_event(
                pin=pin,
                requested_model=candidates[0],
                observed_model="",
                effort=effort,
                run_id=resolved_run_id,
                trace_id=resolved_trace_id,
                request_digest=request_digest,
                attempt_id=attempt_id,
                provider_response_id="",
                transport_ok=False,
                schema_ok=False,
                pin_ok=False,
                app_ok=False,
                terminal_status="IDE_CLI_UNAVAILABLE",
                validation_reason="IDE_CLI_UNAVAILABLE",
                usage={},
                error_detail=ready_reason,
            )
            _append_usage_event(event=event, ledger_path=ledger_path, artifact_dir=artifact_dir)
            raise AppsResearchProviderGatewayError(
                f"Antigravity IDE CLI unavailable: {ready_reason}",
                receipt=receipt,
            )
        try:
            resolved_agy_bin = resolve_agy_bin(None, allow_default_app_bundle=allow_default_app_bundle)
        except AgyTransportError:
            resolved_agy_bin = None

    runner = agy_runner or run_agy
    selected_model = candidates[0]
    agy_result: Any = None
    last_exc: Exception | None = None
    t0 = time.monotonic()

    for idx, candidate in enumerate(candidates):
        selected_model = candidate
        try:
            run_kwargs: dict[str, Any] = {
                "model": candidate,
                "json_schema": json_schema,
                "effort": effort,
                "timeout_s": bounded_timeout,
            }
            if agy_runner is None and resolved_agy_bin:
                run_kwargs["agy_bin"] = resolved_agy_bin
            agy_result = runner(prompt_text, **run_kwargs)
            last_exc = None
            break
        except (AgyQuotaExhaustedError, AgyTransportError, TimeoutError, subprocess.TimeoutExpired, OSError, ValueError) as exc:
            last_exc = exc
            if isinstance(exc, (TimeoutError, subprocess.TimeoutExpired)) or "timed out" in str(exc).lower():
                receipt, event = _build_receipt_and_event(
                    pin=pin,
                    requested_model=candidate,
                    observed_model="",
                    effort=effort,
                    run_id=resolved_run_id,
                    trace_id=resolved_trace_id,
                    request_digest=request_digest,
                    attempt_id=attempt_id,
                    provider_response_id="",
                    transport_ok=False,
                    schema_ok=False,
                    pin_ok=False,
                    app_ok=False,
                    terminal_status="TRANSPORT_TIMEOUT",
                    validation_reason="TRANSPORT_TIMEOUT",
                    usage={},
                    duration_seconds=time.monotonic() - t0,
                    error_detail=f"{type(exc).__name__}: {exc}",
                )
                _append_usage_event(event=event, ledger_path=ledger_path, artifact_dir=artifact_dir)
                raise AppsResearchProviderGatewayError(
                    f"IDE CLI transport timed out: {type(exc).__name__}: {_sanitize_error_text(exc)}",
                    receipt=receipt,
                ) from exc
            if is_agy_quota_error(exc):
                mark_agy_model_quota_exhausted(candidate, _sanitize_error_text(exc))
                if idx + 1 < len(candidates):
                    continue
            break

    if last_exc is not None or agy_result is None:
        reason = "QUOTA_EXHAUSTED" if (last_exc and is_agy_quota_error(last_exc)) else "TRANSPORT_ERROR"
        err_msg = f"{type(last_exc).__name__}: {last_exc}" if last_exc else "IDE CLI returned no result"
        receipt, event = _build_receipt_and_event(
            pin=pin,
            requested_model=selected_model,
            observed_model="",
            effort=effort,
            run_id=resolved_run_id,
            trace_id=resolved_trace_id,
            request_digest=request_digest,
            attempt_id=attempt_id,
            provider_response_id="",
            transport_ok=False,
            schema_ok=False,
            pin_ok=False,
            app_ok=False,
            terminal_status=reason,
            validation_reason=reason,
            usage={},
            duration_seconds=time.monotonic() - t0,
            error_detail=err_msg,
        )
        _append_usage_event(event=event, ledger_path=ledger_path, artifact_dir=artifact_dir)
        raise AppsResearchProviderGatewayError(
            f"IDE CLI invocation failed for model={selected_model}: {_sanitize_error_text(err_msg)}",
            receipt=receipt,
        ) from last_exc

    observed_model = str(getattr(agy_result, "model_reported", "") or "").strip()
    raw_usage = getattr(agy_result, "usage", {}) or {}
    response_id = str(getattr(agy_result, "conversation_id", "") or "").strip()
    duration_s = getattr(agy_result, "duration_seconds", None)
    if duration_s is None:
        duration_s = time.monotonic() - t0

    if not observed_model or observed_model != selected_model:
        receipt, event = _build_receipt_and_event(
            pin=pin,
            requested_model=selected_model,
            observed_model=observed_model,
            effort=effort,
            run_id=resolved_run_id,
            trace_id=resolved_trace_id,
            request_digest=request_digest,
            attempt_id=attempt_id,
            provider_response_id=response_id,
            transport_ok=True,
            schema_ok=False,
            pin_ok=False,
            app_ok=False,
            terminal_status="MODEL_PIN_MISMATCH",
            validation_reason="MODEL_PIN_MISMATCH",
            usage=raw_usage,
            duration_seconds=duration_s,
            error_detail=f"requested {selected_model!r}, observed {observed_model!r}",
        )
        _append_usage_event(event=event, ledger_path=ledger_path, artifact_dir=artifact_dir)
        raise AppsResearchProviderGatewayError(
            f"IDE CLI model pin mismatch: requested={selected_model!r} observed={observed_model!r}",
            receipt=receipt,
        )

    structured = getattr(agy_result, "structured_output", None)
    raw_text = str(getattr(agy_result, "response", "") or "")
    if not raw_text.strip() and structured is not None:
        raw_text = json.dumps(structured, sort_keys=True)
    if not raw_text.strip():
        receipt, event = _build_receipt_and_event(
            pin=pin,
            requested_model=selected_model,
            observed_model=observed_model,
            effort=effort,
            run_id=resolved_run_id,
            trace_id=resolved_trace_id,
            request_digest=request_digest,
            attempt_id=attempt_id,
            provider_response_id=response_id,
            transport_ok=True,
            schema_ok=False,
            pin_ok=True,
            app_ok=False,
            terminal_status="EMPTY_RESPONSE",
            validation_reason="EMPTY_RESPONSE",
            usage=raw_usage,
            duration_seconds=duration_s,
            error_detail="IDE CLI returned empty text response",
        )
        _append_usage_event(event=event, ledger_path=ledger_path, artifact_dir=artifact_dir)
        raise AppsResearchProviderGatewayError(
            f"IDE CLI returned empty response for model={selected_model}",
            receipt=receipt,
        )

    app_output: Any = raw_text
    if application_validator is not None:
        try:
            app_output = application_validator(raw_text)
        except Exception as exc:  # guardian: allow-broad-exception -- application validators may raise ValueError, GraderError, or domain errors
            receipt, event = _build_receipt_and_event(
                pin=pin,
                requested_model=selected_model,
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
                app_ok=False,
                terminal_status="APPLICATION_VALIDATION_FAILED",
                validation_reason="APPLICATION_VALIDATION_FAILED",
                usage=raw_usage,
                duration_seconds=duration_s,
                error_detail=f"{type(exc).__name__}: {exc}",
            )
            _append_usage_event(event=event, ledger_path=ledger_path, artifact_dir=artifact_dir)
            raise AppsResearchProviderGatewayError(
                f"IDE CLI output failed validation: {_sanitize_error_text(exc)}",
                receipt=receipt,
            ) from exc

    parsed_payload: Any = structured if structured is not None else (app_output if isinstance(app_output, (dict, list)) else None)
    if (expect_json or json_schema is not None) and parsed_payload is None:
        try:
            parsed_payload = _parse_json_candidate(raw_text)
        except (ValueError, TypeError) as exc:
            receipt, event = _build_receipt_and_event(
                pin=pin,
                requested_model=selected_model,
                observed_model=observed_model,
                effort=effort,
                run_id=resolved_run_id,
                trace_id=resolved_trace_id,
                request_digest=request_digest,
                attempt_id=attempt_id,
                provider_response_id=response_id,
                transport_ok=True,
                schema_ok=False,
                pin_ok=True,
                app_ok=False,
                terminal_status="INVALID_JSON",
                validation_reason="RESPONSE_SCHEMA_INVALID",
                usage=raw_usage,
                duration_seconds=duration_s,
                error_detail=f"invalid JSON output: {exc}",
            )
            _append_usage_event(event=event, ledger_path=ledger_path, artifact_dir=artifact_dir)
            raise AppsResearchProviderGatewayError(
                f"IDE CLI returned invalid JSON for model={selected_model}: {exc}",
                receipt=receipt,
            ) from exc

    receipt, event = _build_receipt_and_event(
        pin=pin,
        requested_model=selected_model,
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
    agy_runner: Callable[..., Any] | None = None,
    allow_default_app_bundle: bool = True,
) -> GatewayInvocationResult:
    """Invoke the pinned keyless IDE CLI model for apps_research synthesis."""
    _ = (max_output_tokens, max_completion_tokens)
    pin = company_brief_generation_pin()
    full_prompt = _build_prompt_from_inputs(
        prompt=prompt,
        system_prompt=system_prompt,
        user_prompt=user_prompt,
        messages=messages,
    )
    no_tools_guard = (
        "EXECUTION CONSTRAINT: Tool calling is disabled for this synthesis call. "
        "Do NOT call search_web or any other tool. Respond directly using ONLY "
        "the grounded research evidence and JD context already supplied below.\n\n"
    )
    if no_tools_guard.strip() not in full_prompt:
        full_prompt = no_tools_guard + full_prompt
    return _invoke_ide_cli(
        pin=pin,
        prompt_text=full_prompt,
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
        agy_runner=agy_runner,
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
    agy_runner: Callable[..., Any] | None = None,
    allow_default_app_bundle: bool = True,
    max_transport_attempts: int = 1,
    retry_backoff_base_seconds: float = 0.0,
    retry_backoff_max_seconds: float = 0.0,
) -> GatewayInvocationResult:
    """Invoke the pinned keyless IDE CLI judge model for apps_research X2/X3 gates."""
    _ = (max_output_tokens, max_transport_attempts, retry_backoff_base_seconds, retry_backoff_max_seconds)
    pin = apps_rg_handoff_judge_pin()
    effort = str(thinking_level or pin.reasoning_effort).strip() or pin.reasoning_effort
    full_prompt = _build_prompt_from_inputs(
        prompt=prompt,
        system_prompt=system_prompt,
        user_prompt=user_prompt,
        messages=messages,
        body=body,
    )
    no_tools_guard = (
        "EXECUTION CONSTRAINT: Tool calling is disabled for this evaluation call. "
        "Do NOT call search_web or any other tool. Return your judgment directly "
        "using ONLY the provided context below.\n\n"
    )
    if no_tools_guard.strip() not in full_prompt:
        full_prompt = no_tools_guard + full_prompt
    return _invoke_ide_cli(
        pin=pin,
        prompt_text=full_prompt,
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
        agy_runner=agy_runner,
        allow_default_app_bundle=allow_default_app_bundle,
    )


def is_retryable_ide_cli_transport_error(exc: BaseException) -> bool:
    """Return True only for pre-response transport/header/rate-limit errors."""
    if isinstance(exc, (TimeoutError, subprocess.TimeoutExpired)):
        return True
    receipt = getattr(exc, "receipt", None)
    if isinstance(receipt, Mapping):
        reason = str(receipt.get("validation_reason") or receipt.get("terminal_status") or "").upper()
        if reason in {"WAIT_RESPONSE_HEADERS", "TRANSPORT_TIMEOUT", "QUOTA_EXHAUSTED"}:
            return True
        if reason in {"RESPONSE_SCHEMA_VALIDATION", "RESPONSE_SCHEMA_INVALID", "MODEL_PIN_MISMATCH", "EMPTY_PROMPT"}:
            return False
    return is_agy_quota_error(exc)


def compute_ide_cli_retry_delay_seconds(
    *,
    transport_attempt: int,
    base_seconds: float = 0.5,
    max_seconds: float = 4.0,
    uniform: Callable[[float, float], float] | None = None,
) -> float:
    """Compute bounded exponential backoff with jitter for IDE CLI retries."""
    attempt = max(1, int(transport_attempt))
    delay = min(float(max_seconds), float(base_seconds) * (2 ** max(0, attempt - 1)))
    if uniform is not None:
        delay += float(uniform(0.0, min(0.25, float(base_seconds))))
    return min(float(max_seconds), max(0.0, delay))


__all__ = [
    "AppsResearchProviderGatewayError",
    "DEFAULT_IDE_CLI_TIMEOUT_S",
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
