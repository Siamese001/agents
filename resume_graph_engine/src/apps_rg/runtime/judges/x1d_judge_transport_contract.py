"""X1D judge transport parity contract for the two proof judge slots (both on the keyless OpenAI CLI).

Audits that both proof judge slots receive the same grading objectives, user packet,
score normalization, and comparable token/JSON/system constraints.

Transport wiring audits (system/json/truncation/token parity) delegate to the
apps_rg X1D panel harness via :mod:`apps_rg.runtime.judges.x1d_panel_preflight`.
Legacy ``inspect.getsource`` checks are deprecated for provider transport profile fields.
"""

from __future__ import annotations

import inspect
import json
from dataclasses import dataclass
from typing import Any

from apps_rg.runtime.judges.executive_summary_x1d import (
    JUDGE_REQUIRED_FIELDS,
    JUDGE_RESPONSE_SCHEMA,
    PROVIDERS,
    _call_openai,
    _make_model_backed_output,
)
from apps_rg.runtime.section_judge_policy import (
    REQUIRED_JUDGE_PROVIDER_KEYS,
    get_section_judge_policy,
)
from apps_rg.runtime.section_model_limits import (
    SectionModelSSOTError,
    runtime_limit_int,
)

PROOF_JUDGE_PROVIDER_KEYS: tuple[str, ...] = REQUIRED_JUDGE_PROVIDER_KEYS

UNIFIED_MAX_OUTPUT_TOKENS_SSOT_PATH = "runtime_limits.judge.x1d_max_output_tokens"
UNIFIED_MAX_OUTPUT_TOKENS_DEFAULT = runtime_limit_int("judge.x1d_max_output_tokens")

GRADE_ONLY_OBJECTIVE_MARKERS: tuple[str, ...] = (
    "grade_only",
    "do not write replacement prose",
)
# The answer format every judge is asked for (Judge v3: a cold read, then quoted YES/NO checks).
VERDICT_FORMAT_MARKERS: tuple[str, ...] = ("cold_read_takeaway", "yes|no", "evidence_span")

PACKET_REQUIRED_TOP_LEVEL_KEYS: frozenset[str] = frozenset(
    {
        "judge_task",
        "section",
        "candidate_output",
        "proof_boundary",
        "deterministic_gate_summary",
    }
)

PROOF_BOUNDARY_REQUIRED_FLAGS: dict[str, bool] = {
    "jd_is_targeting_context_only": True,
    "briefing_is_targeting_context_only": True,
    "judges_must_not_rewrite": True,
}


@dataclass(frozen=True)
class TransportViolation:
    code: str
    detail: str
    path: str = ""


@dataclass(frozen=True)
class ProviderTransportProfile:
    provider_key: str
    max_output_tokens: int
    system_includes_score_schema: bool
    has_json_output_lock: bool
    temperature: float | None
    thinking_level: str | None
    checks_truncation_stop_reason: bool


def resolved_provider_max_output_tokens(provider_key: str, *, attempt: int = 1) -> int:
    """Resolved max output token budget for the proof judge panel."""
    from apps_rg.runtime.judges.executive_summary_x1d import _resolved_x1d_judge_max_output_tokens

    if provider_key in PROOF_JUDGE_PROVIDER_KEYS:
        return _resolved_x1d_judge_max_output_tokens(attempt=attempt)
    return 0


def build_provider_transport_profile(provider_key: str) -> ProviderTransportProfile:
    """Static profile from the judge caller's source (transport wiring SSOT for tests).

    Both judge slots call the same keyless OpenAI CLI judge (``_call_openai``), so they share one profile.
    """
    if provider_key not in PROOF_JUDGE_PROVIDER_KEYS:
        raise KeyError(provider_key)
    from apps_rg.runtime.judges.x1d_ide_cli import call_ide_cli_judge

    caller = inspect.getsource(_call_openai)
    src = inspect.getsource(call_ide_cli_judge) if "call_ide_cli_judge" in caller else ""
    return ProviderTransportProfile(
        provider_key=provider_key,
        max_output_tokens=resolved_provider_max_output_tokens(provider_key, attempt=1),
        system_includes_score_schema="V3_JUDGE_SYSTEM_PROMPT" in src and "build_section_v3_response_schema" in src,
        has_json_output_lock="json_schema=schema" in src,
        temperature=None,
        thinking_level=None,
        checks_truncation_stop_reason="finish_reason" in src,
    )


def audit_unified_token_budget_env() -> list[TransportViolation]:
    """All providers should resolve max tokens from one YAML runtime limit."""
    violations: list[TransportViolation] = []
    try:
        configured = runtime_limit_int("judge.x1d_max_output_tokens")
    except SectionModelSSOTError as exc:  # guardian: allow-broad-exception -- strict SSOT load surfaced as audit failure
        violations.append(
            TransportViolation(
                code="missing_unified_x1d_max_output_tokens_ssot",
                detail=f"{UNIFIED_MAX_OUTPUT_TOKENS_SSOT_PATH} unreadable: {exc}",
                path="apps_rg/config/provider_profiles.yaml",
            )
        )
        configured = 0
    if configured <= 0:
        violations.append(
            TransportViolation(
                code="invalid_unified_x1d_max_output_tokens_ssot",
                detail=f"{UNIFIED_MAX_OUTPUT_TOKENS_SSOT_PATH} must be positive; got {configured}",
                path="apps_rg/config/provider_profiles.yaml",
            )
        )
    budgets = {k: resolved_provider_max_output_tokens(k) for k in PROOF_JUDGE_PROVIDER_KEYS}
    min_b, max_b = min(budgets.values()), max(budgets.values())
    if max_b > min_b * 2:
        violations.append(
            TransportViolation(
                code="token_budget_spread_exceeds_2x",
                detail=f"provider max_output_tokens map: {budgets}",
                path="apps_rg/runtime/judges/executive_summary_x1d.py",
            )
        )
    return violations


def _core_preflight_codes(*codes: str) -> list[TransportViolation]:
    from apps_rg.runtime.judges.x1d_panel_preflight import audit_provider_transport_preflight_core

    allowed = frozenset(codes)
    return [v for v in audit_provider_transport_preflight_core() if v.code in allowed]


def audit_system_prompt_anchor_parity() -> list[TransportViolation]:
    """Both slots must send the shared judge system prompt with the section's verdict schema."""
    return _core_preflight_codes("system_missing_score_schema")


def audit_json_output_lock_all_providers() -> list[TransportViolation]:
    """Delegates to apps_rg panel transport preflight (replaces inspect.getsource)."""
    return _core_preflight_codes("json_output_lock_mismatch")


def audit_truncation_guard_all_providers() -> list[TransportViolation]:
    """Delegates to apps_rg panel transport preflight (replaces module-level string grep)."""
    return _core_preflight_codes("truncation_stop_reason")


def audit_packet_grade_only_objectives(packet: dict[str, Any]) -> list[TransportViolation]:
    """Judge packet must encode GRADE_ONLY objectives and proof boundary."""
    violations: list[TransportViolation] = []
    if str(packet.get("judge_task", "")).upper() != "GRADE_ONLY":
        violations.append(
            TransportViolation(
                code="packet_not_grade_only",
                detail=f"judge_task={packet.get('judge_task')!r}",
            )
        )
    missing = sorted(PACKET_REQUIRED_TOP_LEVEL_KEYS - set(packet.keys()))
    if missing:
        violations.append(
            TransportViolation(
                code="packet_missing_required_keys",
                detail=f"missing keys: {missing}",
            )
        )
    boundary = packet.get("proof_boundary") or {}
    for flag, expected in PROOF_BOUNDARY_REQUIRED_FLAGS.items():
        if boundary.get(flag) is not expected:
            violations.append(
                TransportViolation(
                    code="proof_boundary_flag_wrong",
                    detail=f"{flag} expected {expected} got {boundary.get(flag)!r}",
                )
            )
    return violations


def audit_rendered_user_prompt_objectives_and_schema(packet: dict[str, Any], prompt: str) -> list[TransportViolation]:
    """Rendered user prompt must enforce schema, GRADE_ONLY objectives, and blind exec-summary separation."""
    violations: list[TransportViolation] = []
    pl = prompt.lower()
    section = str(packet.get("section") or "executive_summary").strip()
    if "deterministic_gate_summary" in pl:
        violations.append(
            TransportViolation(
                code="prompt_leaks_deterministic_gate_summary",
                detail=f"{section} judge prompt must be blind to deterministic_gate_summary",
            )
        )
    if "score between 4.5 and 4.9" in pl or "score between **4.5 and 4.9**" in pl:
        violations.append(
            TransportViolation(
                code="prompt_contains_score_inflation_anchor",
                detail=f"{section} judge prompt must not contain a 4.5-4.9 score inflation anchor",
            )
        )
    for marker in VERDICT_FORMAT_MARKERS:
        if marker not in pl:
            violations.append(
                TransportViolation(
                    code="prompt_missing_verdict_format", detail=f"missing verdict format marker {marker!r}"
                )
            )
    for marker in GRADE_ONLY_OBJECTIVE_MARKERS:
        if marker not in pl:
            violations.append(
                TransportViolation(
                    code="prompt_missing_grade_only_marker",
                    detail=f"missing objective marker {marker!r}",
                )
            )
    return violations


def audit_judge_schema_covers_required_fields() -> list[TransportViolation]:
    """The judge response schema's required fields must cover JUDGE_REQUIRED_FIELDS."""
    required = set(JUDGE_RESPONSE_SCHEMA.get("required") or [])
    missing = [f for f in JUDGE_REQUIRED_FIELDS if f not in required]
    if missing:
        return [
            TransportViolation(
                code="judge_schema_missing_required_fields",
                detail=f"schema missing {missing}",
                path="apps_rg/runtime/judges/executive_summary_x1d.py",
            )
        ]
    return []


def audit_score_normalization_provider_neutral() -> list[TransportViolation]:
    """Same score/threshold/scale must produce identical pass math for all providers."""
    cases = (
        (4.2, 4.0, "0_to_5", False, True),
        (3.5, 4.0, "0_to_5", False, False),
        (0.85, 0.8, "0_to_1", False, True),
        (0.9, 0.8, "0_to_1", True, False),
    )
    gate_summary = {"x2_gate": {"pass": True, "detail": "ok"}}
    for raw_score, raw_threshold, scale, decisive, _expected_pass in cases:
        statuses: dict[str, bool] = {}
        for key in PROOF_JUDGE_PROVIDER_KEYS:
            body = {
                "score_scale": scale,
                "score": raw_score,
                "threshold": raw_threshold,
                "pass": raw_score >= raw_threshold,
                "decisive_failure": decisive,
                "findings": [],
                "cited_sentence_indexes": [],
                "remediation_suggestions": [],
            }
            out = _make_model_backed_output(
                key, "h", "m", body, deterministic_gate_summary=gate_summary
            )
            statuses[key] = out.pass_
        if len(set(statuses.values())) != 1:
            return [
                TransportViolation(
                    code="score_normalization_provider_divergence",
                    detail=f"case score={raw_score} thr={raw_threshold} scale={scale} decisive={decisive} -> {statuses}",
                )
            ]
    return []


def audit_policy_sections_proof_judge_roster() -> list[TransportViolation]:
    """Proof sections must use a non-empty CROSS-PROVIDER roster that excludes the generator family.

    Recalibrated 2026-07-01: Claude Sonnet 5 is the generator for Claude-primary lanes, so ``anthropic_claude``
    must NOT appear in any judge roster (a self-judge shares the generator's blind spots). Each roster
    must be a non-empty subset of the available proof providers (``PROOF_JUDGE_PROVIDER_KEYS``). Panel
    SIZE is per-section policy (the 3-provider panel was PROVIDER_MODEL-era and is no longer required).
    """
    violations: list[TransportViolation] = []
    available = frozenset(PROOF_JUDGE_PROVIDER_KEYS)
    for section in (
        "executive_summary",
        "headline",
        "unify_bullets",
        "ibm_bullets",
        "unify_narrative",
        "ibm_narrative",
    ):
        policy = get_section_judge_policy(section)
        if not policy.judge_required_for_proof:
            continue
        roster = frozenset(policy.required_judge_providers)
        if not roster:
            violations.append(
                TransportViolation(
                    code="section_judge_roster_empty",
                    detail=f"{section} requires proof judges but has an empty roster",
                    path="apps_rg/runtime/section_judge_policy.py",
                )
            )
            continue
        unknown = roster - available
        if unknown:
            violations.append(
                TransportViolation(
                    code="section_judge_roster_unknown_provider",
                    detail=f"{section} roster has unknown providers {sorted(unknown)}",
                    path="apps_rg/runtime/section_judge_policy.py",
                )
            )
        if "anthropic_claude" in roster:
            violations.append(
                TransportViolation(
                    code="section_judge_self_judge",
                    detail=f"{section} roster includes anthropic_claude — self-judge (Claude is the generator)",
                    path="apps_rg/runtime/section_judge_policy.py",
                )
            )
    return violations


def audit_providers_registry_complete() -> list[TransportViolation]:
    """PROVIDERS registry must define every required proof panel key.

    The registry is proof-only; selector providers have a separate registry.
    """
    reg = frozenset(PROVIDERS.keys())
    expected = frozenset(PROOF_JUDGE_PROVIDER_KEYS)
    missing = expected - reg
    if missing:
        return [
            TransportViolation(
                code="providers_registry_mismatch",
                detail=f"PROVIDERS missing required proof keys {sorted(missing)} from {sorted(expected)}",
                path="apps_rg/runtime/judges/executive_summary_x1d.py",
            )
        ]
    return []


def audit_openai_retry_system_escalation_only() -> list[TransportViolation]:
    """Document: the judge caller must not change its system prompt on attempt>=2 (parity risk)."""
    src = inspect.getsource(_call_openai)
    if "attempt >= 2" in src:
        return [
            TransportViolation(
                code="openai_retry_system_prompt_asymmetry",
                detail=(
                    "the judge caller escalates its system prompt on attempt>=2; "
                    "the panel path does not, so retry semantics would differ between the two paths."
                ),
                path="apps_rg/runtime/judges/executive_summary_x1d.py",
            )
        ]
    return []


def audit_x1d_judge_transport_parity(
    packet: dict[str, Any] | None = None,
    *,
    prompt: str | None = None,
) -> list[TransportViolation]:
    """Full transport parity audit (provider wiring + packet objectives)."""
    from apps_rg.runtime.judges.executive_summary_judge_packet import render_judge_prompt_from_packet
    from apps_rg.runtime.sections.executive_summary_x1d_judge_contract import (
        build_brown_brown_six_sentence_packet,
    )

    pkt = packet or build_brown_brown_six_sentence_packet()
    rendered = prompt or render_judge_prompt_from_packet(pkt)
    violations: list[TransportViolation] = []
    violations.extend(audit_unified_token_budget_env())
    violations.extend(audit_system_prompt_anchor_parity())
    violations.extend(audit_json_output_lock_all_providers())
    violations.extend(audit_truncation_guard_all_providers())
    violations.extend(audit_packet_grade_only_objectives(pkt))
    violations.extend(audit_rendered_user_prompt_objectives_and_schema(pkt, rendered))
    violations.extend(audit_judge_schema_covers_required_fields())
    violations.extend(audit_score_normalization_provider_neutral())
    violations.extend(audit_policy_sections_proof_judge_roster())
    violations.extend(audit_providers_registry_complete())
    violations.extend(audit_openai_retry_system_escalation_only())
    return violations


def assert_x1d_judge_transport_parity(
    packet: dict[str, Any] | None = None,
    *,
    prompt: str | None = None,
) -> None:
    violations = audit_x1d_judge_transport_parity(packet, prompt=prompt)
    if violations:
        lines = "\n".join(f"  [{v.code}] {v.detail}" for v in violations)
        raise AssertionError(f"X1D judge transport parity violations:\n{lines}")


__all__ = [
    "GRADE_ONLY_OBJECTIVE_MARKERS",
    "PROOF_BOUNDARY_REQUIRED_FLAGS",
    "PROOF_JUDGE_PROVIDER_KEYS",
    "ProviderTransportProfile",
    "TransportViolation",
    "UNIFIED_MAX_OUTPUT_TOKENS_DEFAULT",
    "UNIFIED_MAX_OUTPUT_TOKENS_SSOT_PATH",
    "assert_x1d_judge_transport_parity",
    "audit_json_output_lock_all_providers",
    "audit_judge_schema_covers_required_fields",
    "audit_packet_grade_only_objectives",
    "audit_policy_sections_proof_judge_roster",
    "audit_rendered_user_prompt_objectives_and_schema",
    "audit_score_normalization_provider_neutral",
    "audit_system_prompt_anchor_parity",
    "audit_truncation_guard_all_providers",
    "audit_unified_token_budget_env",
    "audit_x1d_judge_transport_parity",
    "build_provider_transport_profile",
    "resolved_provider_max_output_tokens",
]
