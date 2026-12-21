"""Section-tier proof judge model resolution (apps_rg only).

Judges resolve only to approved Codex models on the keyless Codex CLI: Slot 1 from judge_models per tier,
Slot 2 by writer maker (``ide_cli_judging.second_judge_by_writer_maker``), both aliasing the
``codex_judge_pairing`` block, with each slot's reasoning effort from that block (Slot 1 by tier, Slot 2 fixed).
The two slots are independent calls and may use the same model. A judge in the writer's family (anthropic) or a
Gemini model is refused, and only Claude-written work is judged.
"""

from __future__ import annotations

from dataclasses import dataclass
from functools import lru_cache
from typing import Mapping

from pathlib import Path

from apps_rg.runtime.model_capabilities import (
    ModelCapabilityError,
    assert_model_request_capabilities,
    try_model_capabilities,
)
from apps_rg.runtime.section_judge_policy import JudgeTier, get_section_judge_policy, normalize_section_id
from apps_rg.runtime.section_model_limits import runtime_limit_str

from apps_rg.config_root import get_provider_profiles_path

# Provider-profiles SSOT (apps_rg/config/provider_profiles.yaml). Resolved via apps_rg.config_root.
# The YAML ``judge_models`` block is the SSOT-of-record for per-tier judge models.
_PROVIDER_PROFILES_PATH = get_provider_profiles_path()


class SectionJudgeProfileSSOTError(RuntimeError):
    """Raised when apps_rg judge-model SSOT cannot be loaded."""


@lru_cache(maxsize=4)
def _yaml_judge_models_cached(path_str: str) -> dict:
    try:
        import yaml  # noqa: PLC0415

        data = yaml.safe_load(Path(path_str).read_text(encoding="utf-8"))
        jm = (data or {}).get("judge_models") or {}
    except ImportError as exc:  # guardian: allow-broad-exception -- strict SSOT load; caller must see the broken source
        raise SectionJudgeProfileSSOTError(f"Cannot load apps_rg judge-model SSOT: {path_str}") from exc
    except (AttributeError, OSError, TypeError, UnicodeError, ValueError, yaml.YAMLError) as exc:
        raise SectionJudgeProfileSSOTError(f"Cannot load apps_rg judge-model SSOT: {path_str}") from exc
    if not isinstance(jm, dict):
        raise SectionJudgeProfileSSOTError(f"Invalid judge_models block in {path_str}")
    return jm


def _yaml_judge_models() -> dict:
    """Per-tier judge models from provider_profiles.yaml ``judge_models``."""
    return _yaml_judge_models_cached(str(_PROVIDER_PROFILES_PATH))


def _tier_yaml_label(tier: JudgeTier) -> str:
    return "enhanced" if tier == JudgeTier.ENHANCED_REASONING else "standard"


def judge_tier_label(section_id: str) -> str:
    """The ``judge_models`` tier a section's judges resolve from (``standard`` for a section with no policy)."""
    try:
        return _tier_yaml_label(get_section_judge_policy(section_id).judge_tier)
    except KeyError:
        return "standard"


def openai_chat_completions_eligible(model_id: str) -> bool:
    """Return exact catalog eligibility for the OpenAI Chat Completions endpoint."""
    capabilities = try_model_capabilities(model_id)
    return bool(
        capabilities
        and capabilities.provider == "openai"
        and capabilities.supports_endpoint("chat_completions")
    )

_SUPPORTED_PROVIDER_KEYS = frozenset({"gemini_pro", "openai_chatgpt"})
_ENHANCED_PROFILE = {provider_key: {} for provider_key in _SUPPORTED_PROVIDER_KEYS}
_STANDARD_PROFILE = {provider_key: {} for provider_key in _SUPPORTED_PROVIDER_KEYS}


@dataclass(frozen=True)
class SectionJudgeModelResolution:
    provider_key: str
    section_id: str
    judge_tier: str
    model_requested: str
    model_actual: str
    model_source: str
    model_tier: str
    reasoning_effort: str | None = None
    blocked: bool = False
    block_reason: str | None = None
    advisory_only: bool = False
    proof_eligible_judge: bool = False
    fallback_used: bool = False


def is_forbidden_proof_judge_model(model_id: str) -> bool:
    capabilities = try_model_capabilities(model_id)
    return capabilities is None or not capabilities.proof_eligible


def _model_tier_label(tier: JudgeTier, model_id: str) -> str:
    if is_forbidden_proof_judge_model(model_id):
        return "advisory_weak"
    if tier == JudgeTier.ENHANCED_REASONING:
        return "enhanced_reasoning"
    if tier == JudgeTier.BULLET_REWRITE_QUALITY:
        return "bullet_rewrite_quality"
    if tier == JudgeTier.STANDARD_REASONING:
        return "standard_reasoning"
    return "advisory_taxonomy"


def _resolve_ide_cli_judge(
    sid: str,
    provider_key: str,
    policy,
    tier: JudgeTier,
    tier_label: str,
) -> "SectionJudgeModelResolution":
    """Resolve a proof judge for the Codex CLI transport (slot one: judge_models by tier; slot two: by writer maker)."""
    from apps_rg.runtime.judges.x1d_ide_cli import (
        JUDGE_CLI_TRANSPORT,
        IdeCliJudgeConfigError,
        first_judge_model,
        judge_slot_effort,
        second_judge_model,
    )
    from apps_rg.runtime.providers.ide_cli_generation import assert_codex_vendor_family_allowed
    from apps_rg.runtime.providers.provider_gateway import ProviderGatewayError

    def _blocked(model_id: str, source: str, reason: str, effort: str | None = None) -> "SectionJudgeModelResolution":
        return SectionJudgeModelResolution(
            provider_key=provider_key,
            section_id=sid,
            judge_tier=tier.value,
            model_requested=model_id,
            model_actual="",
            model_source=source,
            model_tier="blocked",
            reasoning_effort=effort,
            blocked=True,
            block_reason=reason,
            proof_eligible_judge=False,
        )

    if provider_key == "gemini_pro":
        try:
            model_id, source = first_judge_model(sid, tier_label)
        except IdeCliJudgeConfigError as exc:
            if "Missing judge_models." in str(exc):
                raise SectionJudgeProfileSSOTError(
                    f"Missing judge_models.{tier_label}.gemini_pro in {_PROVIDER_PROFILES_PATH}"
                ) from exc
            return _blocked("", "yaml_ide_cli_judging", str(exc))
    else:
        try:
            model_id, maker = second_judge_model(sid)
        except IdeCliJudgeConfigError as exc:
            return _blocked("", "yaml_ide_cli_judging", str(exc))
        source = f"yaml_ide_cli_judging:writer_maker={maker}"

    effort: str | None = judge_slot_effort(provider_key, tier_label)
    try:
        assert_codex_vendor_family_allowed(model_id, context=f"judge_profile:{sid}:{provider_key}")
    except ProviderGatewayError as exc:
        return _blocked(model_id, source, str(exc), effort)
    try:
        caps = try_model_capabilities(model_id)
        if caps is None:
            raise ModelCapabilityError(f"MODEL_CAPABILITY_NOT_REGISTERED: {model_id}")
        supported_efforts = tuple(caps.reasoning_efforts or ())
        if effort is None and supported_efforts:
            if "medium" in supported_efforts:
                effort = "medium"
            elif "high" in supported_efforts:
                effort = "high"
            elif "low" in supported_efforts:
                effort = "low"
        elif effort is not None and supported_efforts and effort not in supported_efforts:
            effort = supported_efforts[0]
        assert_model_request_capabilities(
            model_id,
            provider=caps.provider,
            endpoint=JUDGE_CLI_TRANSPORT,
            reasoning_effort=effort,
            structured_output_required=True,
            proof_required=policy.judge_required_for_proof,
        )
    except ModelCapabilityError as exc:
        return _blocked(model_id, source, str(exc), effort)
    return SectionJudgeModelResolution(
        provider_key=provider_key,
        section_id=sid,
        judge_tier=tier.value,
        model_requested=model_id,
        model_actual=model_id,
        model_source=source,
        model_tier=_model_tier_label(tier, model_id),
        reasoning_effort=effort,
        blocked=False,
        advisory_only=not policy.judge_required_for_proof,
        proof_eligible_judge=policy.judge_required_for_proof,
    )


def resolve_section_proof_judge_model(
    section_id: str,
    provider_key: str,
    environ: Mapping[str, str] | None = None,
) -> SectionJudgeModelResolution:
    """Resolve proof judge model for a section; fail closed on missing or weak tiers."""
    _ = environ
    sid = normalize_section_id(section_id)
    policy = get_section_judge_policy(sid)
    tier = policy.judge_tier
    if provider_key not in _SUPPORTED_PROVIDER_KEYS:
        return SectionJudgeModelResolution(
            provider_key=provider_key,
            section_id=sid,
            judge_tier=tier.value,
            model_requested="",
            model_actual="",
            model_source="unknown_provider",
            model_tier="unknown",
            blocked=True,
            block_reason=f"Unknown judge provider key: {provider_key}",
            proof_eligible_judge=False,
        )
    if provider_key not in policy.required_judge_providers:
        return SectionJudgeModelResolution(
            provider_key=provider_key,
            section_id=sid,
            judge_tier=tier.value,
            model_requested="",
            model_actual="",
            model_source="not_section_proof_provider",
            model_tier="advisory_or_blocked",
            blocked=True,
            block_reason=(
                f"Provider {provider_key} is not a proof judge for section={sid}; "
                "selector/advisory providers cannot satisfy X1D proof."
            ),
            advisory_only=True,
            proof_eligible_judge=False,
        )

    tier_label = _tier_yaml_label(tier)
    from apps_rg.runtime.judges.x1d_ide_cli import uses_ide_cli_judges

    if uses_ide_cli_judges():
        return _resolve_ide_cli_judge(sid, provider_key, policy, tier, tier_label)
    yaml_tier = _yaml_judge_models().get(tier_label) or {}
    yaml_model = yaml_tier.get(provider_key) if isinstance(yaml_tier, dict) else None
    if not yaml_model:
        raise SectionJudgeProfileSSOTError(
            f"Missing judge_models.{tier_label}.{provider_key} in {_PROVIDER_PROFILES_PATH}"
        )
    from apps_rg.runtime.model_registry import resolve, ModelResolutionError
    try:
        resolved = resolve(f"proof_judge.{tier_label}.{provider_key}")
        model_id = resolved.model
    except ModelResolutionError as exc:
        raise SectionJudgeProfileSSOTError(
            f"Missing judge_models.{tier_label}.{provider_key} in {_PROVIDER_PROFILES_PATH}"
        ) from exc
    source = "yaml_judge_models"

    reasoning_effort: str | None = None
    if provider_key == "gemini_pro":
        from apps_rg.runtime.judges.x1d_ide_cli import judge_slot_effort

        # Slot 1's effort is the pairing's tier effort (``codex_judge_pairing``), as on the Codex CLI path.
        reasoning_effort = (
            judge_slot_effort(provider_key, tier_label)
            or runtime_limit_str("judge.gemini_proof_thinking_level")
            or policy.judge_runtime_profile.gemini_thinking_level
        )
    elif provider_key == "openai_chatgpt":
        reasoning_effort = (
            runtime_limit_str("judge.openai_proof_reasoning_effort")
            or policy.judge_runtime_profile.gemini_thinking_level
        )

    provider, endpoint = {
        "gemini_pro": ("google_gemini", "gemini_generate_content_v1beta"),
        "openai_chatgpt": ("openai", "responses"),
    }[provider_key]
    from apps_rg.runtime.judges.x1d_ide_cli import JUDGE_CLI_TRANSPORT
    from apps_rg.runtime.providers.ide_cli_generation import assert_codex_vendor_family_allowed, model_vendor_family
    from apps_rg.runtime.providers.provider_gateway import ProviderGatewayError

    # Keyless: both slots carry a Codex pin; validate it against its own catalog entry (the Codex CLI endpoint)
    # instead of the retired keyed endpoints. A keyed judge call itself still fails closed (no commercial egress).
    if model_vendor_family(model_id) == "openai":
        provider, endpoint = ("openai", JUDGE_CLI_TRANSPORT)

    try:
        assert_codex_vendor_family_allowed(model_id, context=f"judge_profile:{sid}:{provider_key}")
        assert_model_request_capabilities(
            model_id,
            provider=provider,
            endpoint=endpoint,
            reasoning_effort=reasoning_effort,
            structured_output_required=True,
            proof_required=policy.judge_required_for_proof,
        )
    except (ModelCapabilityError, ProviderGatewayError) as exc:
        return SectionJudgeModelResolution(
            provider_key=provider_key,
            section_id=sid,
            judge_tier=tier.value,
            model_requested=model_id,
            model_actual="",
            model_source=source,
            model_tier="blocked",
            reasoning_effort=reasoning_effort,
            blocked=True,
            block_reason=str(exc),
            proof_eligible_judge=False,
        )

    return SectionJudgeModelResolution(
        provider_key=provider_key,
        section_id=sid,
        judge_tier=tier.value,
        model_requested=model_id,
        model_actual=model_id,
        model_source=source,
        model_tier=_model_tier_label(tier, model_id),
        reasoning_effort=reasoning_effort,
        blocked=False,
        advisory_only=not policy.judge_required_for_proof,
        proof_eligible_judge=policy.judge_required_for_proof,
    )


__all__ = [
    "SectionJudgeModelResolution",
    "SectionJudgeProfileSSOTError",
    "is_forbidden_proof_judge_model",
    "openai_chat_completions_eligible",
    "resolve_section_proof_judge_model",
]
