"""Section generation provider for apps_rg: keyless CLI transports only.

Operator policy (12/18/2026, models 12/20/2026): Claude models draft through the signed-in headless Claude
CLI; OpenAI CLI models judge, select and review through the keyless headless OpenAI CLI. ``ExternalProvider`` keeps its historical name and profile labels, but its default transport is
keyless CLI generation (``ide_cli_generation.call_ide_cli_generation``); every keyed commercial HTTP path
fails closed with ``FAIL_CLOSED_NO_COMMERCIAL_LLM`` and no provider key is ever read.
"""
from __future__ import annotations

from apps_rg.config.runtime_env import get_runtime_env_str, get_runtime_environ
import hashlib
import json
import os
import queue
import threading
import time
import urllib.request
from collections.abc import Callable
from datetime import datetime, timezone
from typing import Any, Mapping
from urllib.error import HTTPError

from apps_rg.runtime.env_bootstrap import bootstrap_process_env_if_needed
from apps_rg.runtime.model_capabilities import try_model_capabilities
from apps_rg.runtime.providers.provider_gateway import ProviderGatewayError, ProviderProfile
from apps_rg.runtime.providers.provider_attempt_spans import (
    build_provider_attempt_span, summarize_provider_attempt_spans,
)
from apps_rg.runtime.providers.provider_contract import ProviderResult
from apps_model_telemetry.execution_evidence import (
    provider_attempt,
)
from apps_model_telemetry.external_model_usage import (
    allocate_provider_logical_attempt, append_external_model_usage, current_external_model_usage_context,
)
ExternalTransport = Callable[[dict[str, Any]], dict[str, Any]]



def urlopen_provider_request(request: urllib.request.Request, *, timeout: float) -> Any:
    """Canonical provider HTTP dispatch with hard wall-clock body-read cap."""
    from apps_rg.runtime.providers.ide_cli_generation import (
        assert_url_not_forbidden_commercial_llm,
    )
    from apps_rg.runtime.providers.wallclock_http_guard import urlopen_with_wallclock_cap

    assert_url_not_forbidden_commercial_llm(
        str(getattr(request, "full_url", "") or ""), context="urlopen_provider_request"
    )
    return urlopen_with_wallclock_cap(request, timeout=timeout, opener=urllib.request.urlopen)


DEFAULT_EXTERNAL_PROVIDER_TIMEOUT_SECONDS = 180.0
ANTHROPIC_SYSTEM_ONLY_USER_PROMPT = "Return the requested JSON object now."
# Shared upper safety bound for ANY external section provider wall-clock budget.
# The competencies lane may opt into a longer-than-default budget, but it should
# fail closed in minutes, not sit on an API call for an evaluation-era 1000s.
DEFAULT_EXTERNAL_PROVIDER_TIMEOUT_MAX_SECONDS = 300.0


def anthropic_model_omits_temperature(model: Any) -> bool:
    """Return True for Anthropic models whose Messages API rejects temperature."""
    capabilities = try_model_capabilities(str(model or ""))
    return bool(
        capabilities
        and capabilities.provider == "anthropic"
        and capabilities.temperature_parameter == "omit"
    )


def anthropic_model_uses_adaptive_thinking(model: Any) -> bool:
    """Return True for Anthropic models that need adaptive thinking effort control."""
    capabilities = try_model_capabilities(str(model or ""))
    return bool(
        capabilities
        and capabilities.provider == "anthropic"
        and capabilities.thinking_mode == "adaptive"
    )


def apply_anthropic_temperature_capability(body: dict[str, Any]) -> dict[str, Any]:
    """Remove temperature from Anthropic payloads for models that reject it."""
    if anthropic_model_omits_temperature(body.get("model")):
        body.pop("temperature", None)
    return body


def apply_anthropic_adaptive_thinking_config(
    body: dict[str, Any],
    environ: Mapping[str, str] | None = None,
    *,
    effort: Any = None,
) -> dict[str, Any]:
    """Constrain Sonnet 5 adaptive thinking so compact JSON calls leave budget for text."""
    if not anthropic_model_uses_adaptive_thinking(body.get("model")):
        return body
    env = get_runtime_environ() if environ is None else environ
    resolved_effort = str(effort or env.get("APPS_RG_ANTHROPIC_EFFORT") or "low").strip().lower()
    if resolved_effort not in {"low", "medium", "high", "xhigh"}:
        resolved_effort = "low"
    body.setdefault("thinking", {"type": "adaptive", "display": "omitted"})
    output_config = body.get("output_config")
    if not isinstance(output_config, dict):
        output_config = {}
    if effort is None:
        output_config.setdefault("effort", resolved_effort)
    else:
        # The per-section provider-profile SSOT wins over payload-local or process-wide defaults.
        output_config["effort"] = resolved_effort
    body["output_config"] = output_config
    return body


def external_provider_timeout_max_s() -> float:
    """Shared ceiling (seconds) for external section provider wall-clock budgets.

    Defaults to ``DEFAULT_EXTERNAL_PROVIDER_TIMEOUT_MAX_SECONDS`` (300s); a
    malformed/empty env value falls back to that default rather than failing the
    run. Hard-bounded to [30, 300]s so neither a typo nor a hostile value can
    turn a section call into an extended hang.
    """
    raw = get_runtime_env_str("APPS_RG_EXTERNAL_PROVIDER_TIMEOUT_MAX_SECONDS", "").strip()
    if not raw:
        return DEFAULT_EXTERNAL_PROVIDER_TIMEOUT_MAX_SECONDS
    try:
        val = float(raw)
    except (TypeError, ValueError):
        return DEFAULT_EXTERNAL_PROVIDER_TIMEOUT_MAX_SECONDS
    if val <= 0:
        return DEFAULT_EXTERNAL_PROVIDER_TIMEOUT_MAX_SECONDS
    return max(30.0, min(val, 300.0))


def resolve_external_section_timeout_s(
    requested: Any,
    *,
    default: float = DEFAULT_EXTERNAL_PROVIDER_TIMEOUT_SECONDS,
) -> float:
    """Resolve an external section provider call's effective wall-clock budget (seconds).

    Centralized policy: an operator-set budget is honored up to the shared
    ``external_provider_timeout_max_s`` bound. Invalid / non-positive requests
    fall back to ``default``. Replaces the prior per-call
    ``_coerce_timeout_seconds`` that defaulted-but-never-bounded.
    """
    ceiling = external_provider_timeout_max_s()
    try:
        val = float(requested)
    except (TypeError, ValueError):
        val = float(default)
    if val <= 0:
        val = float(default)
    # Small positive budgets are honored verbatim; zero/negative already fell
    # back to ``default`` above.
    return min(val, ceiling)


def _prompt_text(compiled_prompt: Any) -> str:
    blocks = getattr(compiled_prompt, "prompt_blocks", ()) or ()
    if blocks:
        return "\n".join(f"{getattr(b, 'role', '?')}: {getattr(b, 'content', '')}" for b in blocks)
    return "\n".join(
        part
        for part in (
            str(getattr(compiled_prompt, "system_preamble", "") or ""),
            str(getattr(compiled_prompt, "user_instruction", "") or ""),
        )
        if part
    ).strip()


def _prompt_messages(compiled_prompt: Any) -> list[dict[str, str]]:
    blocks = getattr(compiled_prompt, "prompt_blocks", ()) or ()
    messages: list[dict[str, str]] = []
    for block in blocks:
        role = str(getattr(block, "role", "") or "").strip().lower()
        content = str(getattr(block, "content", "") or "")
        if not content:
            continue
        if role not in {"system", "user", "assistant"}:
            role = "user"
        messages.append({"role": role, "content": content})
    return messages


def _anthropic_system_and_messages(request: dict[str, Any]) -> tuple[str, list[dict[str, str]]]:
    raw_messages = request.get("messages")
    system_parts: list[str] = []
    messages: list[dict[str, str]] = []
    if isinstance(raw_messages, list):
        for item in raw_messages:
            if not isinstance(item, Mapping):
                continue
            role = str(item.get("role") or "").strip().lower()
            content = str(item.get("content") or "")
            if not content:
                continue
            if role == "system":
                system_parts.append(content)
            elif role in {"user", "assistant"}:
                messages.append({"role": role, "content": content})
            else:
                messages.append({"role": "user", "content": content})
    if not messages and system_parts:
        messages = [{"role": "user", "content": ANTHROPIC_SYSTEM_ONLY_USER_PROMPT}]
    elif not messages:
        messages = [{"role": "user", "content": str(request.get("prompt") or "")}]
    system = "\n\n".join(part for part in system_parts if part).strip()
    return system or "Return compact JSON only.", messages


def _validate_native_anthropic_payload(payload: Mapping[str, Any]) -> None:
    gateway_owned = {
        "model",
        "max_tokens",
        "temperature",
        "stream",
        "base_url",
        "timeout_seconds",
    }
    collisions = sorted(k for k in payload if str(k) in gateway_owned)
    if collisions:
        joined = ", ".join(collisions)
        raise ProviderGatewayError(f"Native Anthropic payload includes gateway-owned key(s): {joined}")


def _contains_anthropic_cache_control(value: Any) -> bool:
    """Return whether a native payload carries an Anthropic cache directive."""
    if isinstance(value, Mapping):
        if isinstance(value.get("cache_control"), Mapping):
            return True
        return any(_contains_anthropic_cache_control(item) for item in value.values())
    if isinstance(value, (list, tuple)):
        return any(_contains_anthropic_cache_control(item) for item in value)
    return False


def _anthropic_body_from_native_request(request: dict[str, Any], provider_model: str) -> dict[str, Any]:
    native = request.get("anthropic_payload")
    if not isinstance(native, Mapping):
        raise ProviderGatewayError("Native Anthropic payload must be a mapping")
    _validate_native_anthropic_payload(native)
    body = dict(native)
    body["model"] = str(request.get("model") or provider_model)
    body["max_tokens"] = int(request.get("max_tokens") or 900)
    body["temperature"] = float(request.get("temperature") or 0.0)
    body["stream"] = True
    if not isinstance(body.get("messages"), list):
        raise ProviderGatewayError("Native Anthropic payload requires a messages list")
    if not (isinstance(body.get("system"), (str, list))):
        raise ProviderGatewayError("Native Anthropic payload requires a string or block-list system field")
    return body


def _coerce_timeout_seconds(value: Any) -> float:
    try:
        timeout = float(value)
    except (TypeError, ValueError):
        return DEFAULT_EXTERNAL_PROVIDER_TIMEOUT_SECONDS
    if timeout <= 0:
        return DEFAULT_EXTERNAL_PROVIDER_TIMEOUT_SECONDS
    return timeout


def _format_timeout_seconds(value: float) -> str:
    return str(int(value)) if value.is_integer() else f"{value:.3f}".rstrip("0").rstrip(".")


class ExternalProvider:
    """External API provider wrapper; functional when supplied a transport."""

    def __init__(
        self,
        *,
        provider_profile: ProviderProfile = ProviderProfile.EXTERNAL_OPENAI,
        model: str = "",
        api_key_env_var: str | None = None,
        base_url: str | None = None,
        transport: ExternalTransport | None = None,
        supports_anthropic_prompt_caching: bool | None = None,
        environ: Mapping[str, str] | None = None,
    ) -> None:
        if provider_profile not in (
            ProviderProfile.EXTERNAL_CLAUDE,
            ProviderProfile.EXTERNAL_OPENAI,
            ProviderProfile.EXTERNAL_DEFAULT,
        ):
            raise ProviderGatewayError(f"ExternalProvider cannot serve profile={provider_profile.value}")
        self.provider_profile = provider_profile
        self.environ = get_runtime_environ() if environ is None else environ
        self._uses_process_environ = self.environ is get_runtime_environ()
        if not str(model or "").strip():
            raise ProviderGatewayError(
                f"ExternalProvider requires an explicit model for profile={provider_profile.value}; "
                "resolve the section pin before constructing the provider."
            )
        self.model = str(model).strip()
        # Accepted for call-site compatibility only: no provider key is ever read.
        _ = api_key_env_var
        self.base_url = base_url or ""
        self.transport = transport
        self._supports_anthropic_prompt_caching = supports_anthropic_prompt_caching

    def _default_transport(self, request: dict[str, Any]) -> dict[str, Any]:
        """Route every pin through a keyless CLI whatever the provider profile label.

        Approved Claude drafting pins go to the headless Claude CLI and OpenAI CLI reasoning pins to ``codex exec``.
        Any other model would need a keyed commercial HTTP API, which fails closed.
        """
        from apps_rg.runtime.providers.ide_cli_generation import block_keyed_llm, uses_ide_cli_generation

        target_model = str(request.get("model") or self.model)
        if not uses_ide_cli_generation(self.environ, model=target_model):
            block_keyed_llm(f"{self.provider_profile.value} keyed HTTP transport for model {target_model!r}")
        native_payload = request.get("anthropic_payload")
        if isinstance(native_payload, Mapping):
            body = _anthropic_body_from_native_request(request, self.model)
        else:
            system, messages = _anthropic_system_and_messages(request)
            body = {
                "model": target_model,
                "max_tokens": int(request.get("max_tokens") or 900),
                "system": system,
                "messages": messages,
            }
        return self._ide_cli_transport(request, body)

    def _native_anthropic_prompt_cache_capability(
        self,
        request: Mapping[str, Any],
    ) -> tuple[bool, str]:
        """Resolve whether cache directives may cross this provider boundary.

        The native Anthropic schema is intentionally not sent to an injected
        adapter or a non-Anthropic endpoint unless that adapter declares support.
        A normal direct Messages API request remains enabled by default.
        """
        if self.provider_profile != ProviderProfile.EXTERNAL_CLAUDE:
            return False, "provider_is_not_anthropic"
        if self._supports_anthropic_prompt_caching is not None:
            return (
                bool(self._supports_anthropic_prompt_caching),
                "explicit_adapter_capability",
            )
        if self.transport is not None:
            return False, "custom_transport_not_confirmed"
        # Keyless CLI transports take a flattened prompt: native cache directives never cross them.
        from apps_rg.runtime.providers.ide_cli_generation import uses_cli_drafting, uses_ide_cli_generation

        model = str(request.get("model") or self.model)
        if uses_cli_drafting(self.environ, model=model):
            return False, "claude_cli_transport"
        if uses_ide_cli_generation(self.environ, model=model):
            return False, "ide_cli_transport"
        return False, "no_keyless_transport"

    def _transport_attempt_evidence(
        self, request: Mapping[str, Any], *, transport_attempt: int
    ):
        context = request.get("_provider_attempt_context")
        context = context if isinstance(context, Mapping) else {}
        return provider_attempt(
            artifact_dir=str(context.get("artifact_dir") or "") or None,
            run_id=str(context.get("run_id") or ""),
            trace_id=str(context.get("trace_id") or ""),
            app_id=str(context.get("app_id") or "apps_rg"),
            stage=str(context.get("stage") or "L2.section_generation"),
            section_id=str(context.get("section_id") or ""),
            provider=self.provider_profile.value,
            requested_model=self.model,
            request_digest=str(context.get("request_digest") or ""),
            logical_attempt=int(context.get("logical_attempt") or 1),
            transport_attempt=transport_attempt,
        )

    def _ide_cli_transport(self, request: dict[str, Any], body: dict[str, Any]) -> dict[str, Any]:
        """Keyless generation: headless Claude CLI for drafting pins, headless OpenAI CLI for reasoning pins."""
        from apps_rg.runtime.providers.ide_cli_generation import (
            assert_generation_model_allowed,
            call_ide_cli_generation,
            is_high_reasoning_ide_cli_request,
            resolve_ide_cli_section_timeout_s,
        )

        target_model = str(body.get("model") or self.model)
        attempt_state = request.get("_provider_attempt_state")
        attempt_state = attempt_state if isinstance(attempt_state, dict) else {}
        attempt_ctx = (
            request.get("_provider_attempt_context")
            if isinstance(request.get("_provider_attempt_context"), Mapping)
            else {}
        )
        section_id = str(attempt_ctx.get("section_id") or request.get("section_id") or "").strip()
        assert_generation_model_allowed(target_model, section_id=section_id, context="_ide_cli_transport")
        protect_high = is_high_reasoning_ide_cli_request(
            section_id=section_id,
            model=target_model,
        )
        wall_budget = resolve_ide_cli_section_timeout_s(
            request.get("timeout_seconds"),
            environ=self.environ,
            protect_high=protect_high,
        )
        internal_budget = max(10.0, wall_budget - min(5.0, wall_budget * 0.1)) if wall_budget >= 12.0 else max(1.0, wall_budget * 0.9)
        t_start = time.monotonic()
        max_cli_attempts = 2
        last_exc: ProviderGatewayError | None = None
        for cli_attempt in range(1, max_cli_attempts + 1):
            remaining_s = (t_start + internal_budget) - time.monotonic()
            if protect_high:
                per_call_budget = min(600.0, remaining_s) if wall_budget <= 600.0 else remaining_s
                per_call_budget = max(min(10.0, wall_budget), per_call_budget)
            else:
                per_call_budget = min(140.0, remaining_s) if (internal_budget >= 220.0 and cli_attempt == 1) else max(30.0, remaining_s)
            try:
                with self._transport_attempt_evidence(request, transport_attempt=cli_attempt) as evidence:
                    attempt_state["last_transport_attempt"] = cli_attempt
                    attempt_state.setdefault("attempt_ids", []).append(evidence.attempt_id)
                    evidence.mark_local_dispatch_started()
                    return call_ide_cli_generation(
                        request=request,
                        body=body,
                        environ=self.environ,
                        timeout_s=per_call_budget,
                        evidence=evidence,
                        downgrade_high_effort=(cli_attempt > 1 and not protect_high),
                    )
            except ProviderGatewayError as exc:
                last_exc = exc
                rem_after = (t_start + internal_budget) - time.monotonic()
                if cli_attempt < max_cli_attempts and "timed out" in str(exc).lower() and rem_after >= 35.0:
                    continue
                raise
        assert last_exc is not None
        raise last_exc

    def _transport_with_wall_clock_timeout(
        self,
        transport: ExternalTransport,
        request: dict[str, Any],
        *,
        timeout_seconds: float,
    ) -> dict[str, Any]:
        # Optional global wall-clock floor (env). Workaround for a per-process download throttle
        # seen in the long-lived run where streamed generations trickle far slower than in a fresh
        # process; a larger budget lets them complete. Unset by default (no behavior change).
        _floor = float(get_runtime_env_str("APPS_RG_PROVIDER_WALLCLOCK_FLOOR_S") or 0.0)
        if _floor > float(timeout_seconds):
            capped_floor = min(_floor, external_provider_timeout_max_s())
            if capped_floor > float(timeout_seconds):
                timeout_seconds = capped_floor
        result_queue: queue.Queue[tuple[str, Any]] = queue.Queue(maxsize=1)

        def _runner() -> None:
            try:
                result_queue.put(("ok", transport(request)), block=False)
            except HTTPError as exc:
                result_queue.put(("http_error", exc), block=False)
            except (
                TimeoutError,
                OSError,
                json.JSONDecodeError,
                ValueError,
                TypeError,
                RuntimeError,
                LookupError,
                AttributeError,
                KeyError,
                ConnectionError,
                ProviderGatewayError,
            ) as exc:
                result_queue.put(("error", exc), block=False)

        worker = threading.Thread(
            target=_runner,
            name=f"apps-rg-{self.provider_profile.value}-provider-call",
            daemon=True,
        )
        worker.start()
        worker.join(timeout_seconds)
        if worker.is_alive():
            formatted = _format_timeout_seconds(timeout_seconds)
            raise TimeoutError(f"External provider wall-clock timeout after {formatted}s")
        try:
            kind, payload = result_queue.get_nowait()
        except queue.Empty as exc:
            raise TimeoutError("External provider returned without a transport result") from exc
        if kind == "http_error":
            raise payload
        if kind == "error":
            raise ProviderGatewayError(f"{type(payload).__name__}: {payload}") from payload
        return payload

    def generate(
        self,
        compiled_prompt: Any,
        *,
        token_budget: int,
        temperature: float = 0.7,
        timeout_seconds: int | float | None = None,
    ) -> ProviderResult:
        attempt_started_at_utc = datetime.now(timezone.utc).isoformat()
        usage_context = current_external_model_usage_context()
        logical_attempt = allocate_provider_logical_attempt()
        attempt_state: dict[str, Any] = {
            "last_transport_attempt": 0,
            "attempt_ids": [],
        }
        cache_transport_state: dict[str, Any] | None = None
        reasoning_effort = str(getattr(compiled_prompt, "reasoning_effort", None) or "").strip().lower()
        capabilities = try_model_capabilities(self.model)
        if reasoning_effort and capabilities and not capabilities.supports_reasoning_effort(
            reasoning_effort
        ):
            raise ProviderGatewayError(f"Invalid section generation reasoning effort: {reasoning_effort!r}")

        def _provider_response_with_attempt(
            payload: dict[str, Any] | None,
            *,
            provider_attempted: bool,
            provider_available: bool,
            runtime_generation_status: str,
            exact_provider_error: str | None,
            model: str | None = None,
        ) -> dict[str, Any]:
            response = dict(payload or {})
            if cache_transport_state is not None:
                response.setdefault(
                    "anthropic_prompt_cache_transport",
                    dict(cache_transport_state),
                )
            if reasoning_effort:
                response.setdefault("reasoning_effort", reasoning_effort)
            response.setdefault("attempt_started_at_utc", attempt_started_at_utc)
            response["attempt_completed_at_utc"] = datetime.now(timezone.utc).isoformat()
            transport_response = response.get("transport_response")
            nested_timing = (
                transport_response.get("transport_timing")
                if isinstance(transport_response, Mapping)
                else None
            )
            span = build_provider_attempt_span(
                attempt_kind="requested",
                attempt_index=logical_attempt,
                provider=self.provider_profile.value,
                model=str(model or self.model),
                provider_attempted=provider_attempted,
                provider_available=provider_available,
                runtime_generation_status=runtime_generation_status,
                started_at_utc=str(response.get("attempt_started_at_utc") or ""),
                completed_at_utc=str(response.get("attempt_completed_at_utc") or ""),
                exact_provider_error=exact_provider_error,
                timeout_seconds=provider_timeout_seconds,
                token_budget=int(token_budget),
                temperature=float(temperature),
                request_digest=str(response.get("request_digest") or ""),
                transport_progress=response.get("transport_progress")
                if isinstance(response.get("transport_progress"), Mapping)
                else None,
                transport_timing=response.get("transport_timing")
                if isinstance(response.get("transport_timing"), Mapping)
                else nested_timing,
            )
            response["provider_attempt_spans"] = [span]
            response["provider_attempt_timing_summary"] = summarize_provider_attempt_spans([span])
            response["logical_attempt"] = logical_attempt
            response["transport_attempt"] = int(
                attempt_state.get("last_transport_attempt") or 0
            )
            response["transport_attempt_ids"] = list(
                attempt_state.get("attempt_ids") or []
            )
            return response

        prompt = _prompt_text(compiled_prompt)
        messages = _prompt_messages(compiled_prompt)
        request_digest = hashlib.sha256(prompt.encode("utf-8")).hexdigest()

        def _record_usage(
            *,
            outcome: str,
            provider_status: str,
            raw_usage: Mapping[str, Any] | None = None,
            response_id: str | None = None,
            model_name: str | None = None,
        ) -> None:
            """Do not let observability storage alter the generation outcome."""
            try:
                append_external_model_usage(
                    provider=self.provider_profile.value,
                    model=str(model_name or self.model),
                    request_digest=request_digest,
                    outcome=outcome,
                    provider_status=provider_status,
                    usage=raw_usage,
                    response_id=response_id,
                    logical_attempt=logical_attempt,
                    transport_attempt=int(
                        attempt_state.get("last_transport_attempt") or 0
                    ),
                )
            except OSError:
                # A full or unavailable artifact volume must not turn a completed
                # model call into a different resume-generation outcome.
                return
        native_cache_seed: Mapping[str, Any] | None = None
        candidate_cache_seed = getattr(compiled_prompt, "anthropic_cache_receipt_seed", None)
        if isinstance(candidate_cache_seed, Mapping):
            native_cache_seed = dict(candidate_cache_seed)
        explicit_section_id = str(
            usage_context.get("section_id")
            or getattr(compiled_prompt, "section_id", None)
            or (native_cache_seed.get("section_id") if isinstance(native_cache_seed, Mapping) else None)
            or ""
        ).strip()
        from apps_rg.runtime.providers.ide_cli_generation import (
            CLI_DRAFTING_TRANSPORT,
            EXTERNAL_API_FORBIDDEN_MESSAGE,
            assert_generation_model_allowed,
            cli_drafting_unavailable_reason,
            expected_models_by_section,
            ide_cli_generation_unavailable_reason,
            is_high_reasoning_ide_cli_request,
            resolve_ide_cli_section_timeout_s,
            uses_cli_drafting,
            uses_ide_cli_generation,
        )
        from infrastructure.sdks_mcps.drafting_model_ssot import FAIL_CLOSED_NO_COMMERCIAL_LLM

        use_ide_cli = self.transport is None and uses_ide_cli_generation(
            self.environ, model=self.model
        )
        if use_ide_cli:
            provider_timeout_seconds = resolve_ide_cli_section_timeout_s(
                timeout_seconds,
                environ=self.environ,
                protect_high=is_high_reasoning_ide_cli_request(
                    section_id=explicit_section_id,
                    model=self.model,
                ),
            )
        else:
            # W1: resolve the effective wall-clock budget through the shared policy.
            provider_timeout_seconds = resolve_external_section_timeout_s(timeout_seconds)
        # W2: a caller-owned progress sink the streamed transport mutates in place, so a timeout
        # error can report how far the (now-abandoned) stream actually got.
        progress_sink: dict[str, Any] = {}
        request = {
            "provider_profile": self.provider_profile.value,
            "model": self.model,
            "prompt": prompt,
            "messages": messages,
            "max_tokens": int(token_budget),
            "temperature": float(temperature),
            "base_url": self.base_url,
            "timeout_seconds": provider_timeout_seconds,
            "progress_sink": progress_sink,
            "_provider_attempt_context": {
                **usage_context,
                "app_id": usage_context.get("app_id") or "apps_rg",
                "stage": usage_context.get("stage") or "L2.section_generation",
                "request_digest": request_digest,
                "logical_attempt": logical_attempt,
            },
            "_provider_attempt_state": attempt_state,
        }
        if reasoning_effort:
            request["reasoning_effort"] = reasoning_effort
        if explicit_section_id:
            request["section_id"] = explicit_section_id
        if self.provider_profile == ProviderProfile.EXTERNAL_CLAUDE:
            native_anthropic_payload = getattr(compiled_prompt, "anthropic_payload", None)
            if isinstance(native_anthropic_payload, Mapping):
                if _contains_anthropic_cache_control(native_anthropic_payload):
                    cache_supported, cache_reason = self._native_anthropic_prompt_cache_capability(
                        request
                    )
                    cache_transport_state = {
                        "cache_directives_requested": True,
                        "cache_directives_transmitted": cache_supported,
                        "capability_source": cache_reason,
                    }
                    if cache_supported:
                        request["anthropic_payload"] = dict(native_anthropic_payload)
                else:
                    request["anthropic_payload"] = dict(native_anthropic_payload)
        if self._uses_process_environ:
            bootstrap_process_env_if_needed(self.environ)

        try:
            assert_generation_model_allowed(
                self.model,
                section_id=explicit_section_id,
                context=f"provider={self.provider_profile.value}",
            )
        except ProviderGatewayError as exc:
            error = f"{type(exc).__name__}: {exc}"
            _record_usage(outcome="FORBIDDEN_VENDOR_FAMILY", provider_status="BLOCKED")
            return ProviderResult(
                provider_requested=self.provider_profile.value,
                provider_attempted=False,
                provider_available=False,
                exact_provider_error=error,
                runtime_generation_status="BLOCKED",
                model=self.model,
                raw_model_output="",
                provider_response=_provider_response_with_attempt(
                    {
                        "provider_profile": self.provider_profile.value,
                        "anthropic_cache_receipt_seed": native_cache_seed,
                    },
                    provider_attempted=False,
                    provider_available=False,
                    runtime_generation_status="BLOCKED",
                    exact_provider_error=error,
                ),
            )

        if use_ide_cli:
            drafting_on_cli = uses_cli_drafting(self.environ, model=self.model)
            cli_reason = (
                cli_drafting_unavailable_reason(self.environ)
                if drafting_on_cli
                else ide_cli_generation_unavailable_reason(self.environ)
            )
            if cli_reason:
                cli_name = "Claude CLI drafting" if drafting_on_cli else "IDE CLI generation"
                error = f"{cli_name} session unavailable: {cli_reason}"
                return ProviderResult(
                    provider_requested=self.provider_profile.value,
                    provider_attempted=False,
                    provider_available=False,
                    exact_provider_error=error,
                    runtime_generation_status="BLOCKED",
                    model=self.model,
                    raw_model_output="",
                    provider_response=_provider_response_with_attempt(
                        {
                            "provider_profile": self.provider_profile.value,
                            "transport": CLI_DRAFTING_TRANSPORT if drafting_on_cli else "ide_cli",
                            "anthropic_cache_receipt_seed": native_cache_seed,
                        },
                        provider_attempted=False,
                        provider_available=False,
                        runtime_generation_status="BLOCKED",
                        exact_provider_error=error,
                    ),
                )
        elif self.transport is None:
            error = (
                f"{EXTERNAL_API_FORBIDDEN_MESSAGE}: {FAIL_CLOSED_NO_COMMERCIAL_LLM} (model {self.model!r} is "
                "neither an approved Claude drafting pin nor an OpenAI CLI ide_models pin; no keyed API is called)"
            )
            _record_usage(outcome="FAIL_CLOSED_EXTERNAL_API", provider_status="BLOCKED")
            return ProviderResult(
                provider_requested=self.provider_profile.value,
                provider_attempted=False,
                provider_available=False,
                exact_provider_error=error,
                runtime_generation_status="BLOCKED",
                model=self.model,
                raw_model_output="",
                provider_response=_provider_response_with_attempt(
                    {
                        "provider_profile": self.provider_profile.value,
                        "anthropic_cache_receipt_seed": native_cache_seed,
                    },
                    provider_attempted=False,
                    provider_available=False,
                    runtime_generation_status="BLOCKED",
                    exact_provider_error=error,
                ),
            )
        transport = self.transport or self._default_transport
        try:
            if self.transport is None:
                response = self._transport_with_wall_clock_timeout(
                    transport,
                    request,
                    timeout_seconds=provider_timeout_seconds,
                )
            else:
                with self._transport_attempt_evidence(
                    request, transport_attempt=1
                ) as evidence:
                    attempt_state["last_transport_attempt"] = 1
                    attempt_state["attempt_ids"].append(evidence.attempt_id)
                    evidence.mark_local_dispatch_started()
                    transport_request = {
                        key: value
                        for key, value in request.items()
                        if not str(key).startswith("_")
                    }
                    response = self._transport_with_wall_clock_timeout(
                        transport,
                        transport_request,
                        timeout_seconds=provider_timeout_seconds,
                    )
                    raw_response = (
                        response.get("raw_response")
                        if isinstance(response.get("raw_response"), Mapping)
                        else {}
                    )
                    evidence.mark_sdk_response(
                        observed_model=str(response.get("model") or self.model),
                        provider_response_id=str(
                            raw_response.get("id")
                            or raw_response.get("response_id")
                            or ""
                        ),
                    )
        except HTTPError as exc:
            detail = exc.read().decode("utf-8", errors="replace")[:1000]
            error = f"External provider HTTP {exc.code}: {detail or exc.reason}"
            _record_usage(outcome=f"HTTP_{exc.code}", provider_status="BLOCKED")
            return ProviderResult(
                provider_requested=self.provider_profile.value,
                provider_attempted=True,
                provider_available=False,
                exact_provider_error=error,
                runtime_generation_status="BLOCKED",
                model=self.model,
                raw_model_output="",
                provider_response=_provider_response_with_attempt(
                    {"transport_progress": dict(progress_sink)} if progress_sink else {},
                    provider_attempted=True,
                    provider_available=False,
                    runtime_generation_status="BLOCKED",
                    exact_provider_error=error,
                ),
            )
        except (ProviderGatewayError, TimeoutError, OSError, json.JSONDecodeError) as exc:
            # Surface last-observed progress so a timeout reads as "slow, got N chars at +Ms",
            # not an opaque stall. progress_sink is populated in place by the streamed transport.
            prog = dict(progress_sink)
            progress_note = ""
            if prog:
                progress_note = (
                    f" [last_progress_after_s={prog.get('last_progress_after_s')}"
                    f", chars_received={prog.get('raw_output_chars')}"
                    f", chunk_count={prog.get('chunk_count')}]"
                )
            error = f"External provider call failed: {type(exc).__name__}: {exc}{progress_note}"
            _record_usage(outcome=type(exc).__name__.upper(), provider_status="BLOCKED")
            return ProviderResult(
                provider_requested=self.provider_profile.value,
                provider_attempted=True,
                provider_available=False,
                exact_provider_error=error,
                runtime_generation_status="BLOCKED",
                model=self.model,
                raw_model_output="",
                provider_response=_provider_response_with_attempt(
                    {"transport_progress": prog} if prog else {},
                    provider_attempted=True,
                    provider_available=False,
                    runtime_generation_status="BLOCKED",
                    exact_provider_error=error,
                ),
            )
        text = str(response.get("text") or response.get("content") or "")
        resolved_model = str(response.get("model") or self.model)
        try:
            assert_generation_model_allowed(resolved_model, section_id=explicit_section_id, context="observed_model")
        except ProviderGatewayError as exc:
            error = f"{type(exc).__name__}: {exc}"
            _record_usage(outcome="FORBIDDEN_VENDOR_FAMILY", provider_status="BLOCKED", model_name=resolved_model)
            return ProviderResult(
                provider_requested=self.provider_profile.value,
                provider_attempted=True,
                provider_available=False,
                exact_provider_error=error,
                runtime_generation_status="BLOCKED",
                model=resolved_model,
                raw_model_output="",
                provider_response=_provider_response_with_attempt(
                    {
                        "provider_profile": self.provider_profile.value,
                        "model": resolved_model,
                        "request_digest": request_digest,
                        "transport_response": response,
                    },
                    provider_attempted=True,
                    provider_available=False,
                    runtime_generation_status="BLOCKED",
                    exact_provider_error=error,
                    model=resolved_model,
                ),
            )
        section_id = str(request.get("section_id") or usage_context.get("section_id") or "").strip()
        expected_map = expected_models_by_section()
        expected_model = str(
            response.get("expected_model")
            or (expected_map.get(section_id) if section_id else "")
            or self.model
        )
        degraded_writer = bool(response.get("degraded_writer"))
        degraded_writer_reason = response.get("degraded_writer_reason")
        if (
            not degraded_writer
            and expected_model
            and resolved_model
            and resolved_model != expected_model
            and (self.provider_profile == ProviderProfile.EXTERNAL_CLAUDE or section_id in expected_map)
        ):
            degraded_writer = True
            degraded_writer_reason = f"observed_model_mismatch: expected={expected_model}, observed={resolved_model}"
        if not text.strip():
            raw_response = response.get("raw_response") if isinstance(response.get("raw_response"), Mapping) else {}
            usage = raw_response.get("usage") if isinstance(raw_response, Mapping) else {}
            _record_usage(
                outcome="EMPTY_RESPONSE",
                provider_status="BLOCKED",
                raw_usage=usage if isinstance(usage, Mapping) else None,
                response_id=str(raw_response.get("id") or raw_response.get("response_id") or ""),
                model_name=resolved_model,
            )
            output_details = usage.get("output_tokens_details") if isinstance(usage, Mapping) else None
            stop_reason = raw_response.get("stop_reason") if isinstance(raw_response, Mapping) else None
            detail_parts = []
            if stop_reason:
                detail_parts.append(f"stop_reason={stop_reason}")
            if isinstance(output_details, Mapping):
                detail_parts.append("output_tokens_details=" + json.dumps(dict(output_details), sort_keys=True, separators=(",", ":")))
            detail = f" ({'; '.join(detail_parts)})" if detail_parts else ""
            error = f"External provider returned empty text{detail}"
            return ProviderResult(
                provider_requested=self.provider_profile.value, provider_attempted=True,
                provider_available=False, exact_provider_error=error,
                runtime_generation_status="BLOCKED", model=resolved_model, raw_model_output="",
                provider_response=_provider_response_with_attempt(
                    {
                        "provider_profile": self.provider_profile.value, "model": resolved_model,
                        "expected_model": expected_model,
                        "degraded_writer": degraded_writer,
                        "degraded_writer_reason": degraded_writer_reason,
                        "request_digest": request_digest, "effective_timeout_seconds": provider_timeout_seconds,
                        "transport_timing": response.get("transport_timing"), "transport_response": response,
                        "anthropic_cache_receipt_seed": request.get("anthropic_cache_receipt_seed"),
                    },
                    provider_attempted=True, provider_available=False,
                    runtime_generation_status="BLOCKED", exact_provider_error=error, model=resolved_model,
                ),
            )
        raw_response = response.get("raw_response") if isinstance(response.get("raw_response"), Mapping) else {}
        raw_usage = raw_response.get("usage") if isinstance(raw_response, Mapping) else {}
        _record_usage(
            outcome="SUCCESS",
            provider_status="REAL_LLM",
            raw_usage=raw_usage if isinstance(raw_usage, Mapping) else None,
            response_id=str(raw_response.get("id") or raw_response.get("response_id") or ""),
            model_name=resolved_model,
        )
        return ProviderResult(
            provider_requested=self.provider_profile.value,
            provider_attempted=True,
            provider_available=True,
            exact_provider_error=None,
            runtime_generation_status="REAL_LLM",
            model=resolved_model,
            raw_model_output=text,
            provider_response=_provider_response_with_attempt(
                {
                    "provider_profile": self.provider_profile.value,
                    "model": resolved_model,
                    "expected_model": expected_model,
                    "degraded_writer": degraded_writer,
                    "degraded_writer_reason": degraded_writer_reason,
                    "request_digest": request_digest,
                    "effective_timeout_seconds": provider_timeout_seconds,
                    "transport_timing": response.get("transport_timing"),
                    "transport_response": response,
                    "anthropic_cache_receipt_seed": request.get("anthropic_cache_receipt_seed"),
                },
                provider_attempted=True,
                provider_available=True,
                runtime_generation_status="REAL_LLM",
                exact_provider_error=None,
                model=resolved_model,
            ),
        )


def build_external_system_instructions(system_text: str, *, identity: str = "") -> Any:
    """Wrap system prompts into Antigravity SDK TemplatedSystemInstructions or CustomSystemInstructions."""
    from tools.unified_agent_architecture import CustomSystemInstructions, TemplatedSystemInstructions

    if identity:
        return TemplatedSystemInstructions(identity=identity, guidelines=system_text)
    return CustomSystemInstructions(text=system_text)


__all__ = [
    "ExternalProvider", "ExternalTransport", "anthropic_model_omits_temperature",
    "anthropic_model_uses_adaptive_thinking", "apply_anthropic_adaptive_thinking_config",
    "apply_anthropic_temperature_capability", "build_external_system_instructions",
    "external_provider_timeout_max_s", "resolve_external_section_timeout_s",
]
