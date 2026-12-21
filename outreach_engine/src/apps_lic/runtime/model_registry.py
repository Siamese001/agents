"""Authoritative Model & Provider Registry SSOT for outreach_engine.

Drafting profiles spell an approved Claude model. Judge profiles never spell a model: they name a role of the
shared OpenAI CLI judge pairing (``pairing_role``: ``slot1`` with a ``judge_tier``, ``slot2`` or ``selector``), and
the model and reasoning effort come from ``infrastructure.sdks_mcps.openai_cli_judge_pairing`` so a pairing swap is
one line in ``config/provider_profiles.yaml``. A judge profile that also spells ``model`` or
``reasoning_effort``, names an unknown role, or resolves to an unapproved model fails closed.
"""

from __future__ import annotations

import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, Optional
import yaml

from infrastructure.config.env_loader import get_env_str
from infrastructure.sdks_mcps.openai_cli_judge_pairing import OPENAI_CLI_JUDGE_TIERS, OpenAICliJudgePin, load_openai_cli_judge_pairing
from infrastructure.sdks_mcps.drafting_model_ssot import (
    WRITER_MODEL_FAMILY,
    CommercialLLMEgressBlocked,
    UnapprovedJudgeModelError,
    assert_openai_cli_judge_model,
    model_family,
)

#: Transports and provider classes that would reach a keyed commercial API (never allowed).
_KEYED_LANE_MARKERS = frozenset({"external_api", "api", "http_api"})
#: Roles of the shared OpenAI CLI judge pairing a judge profile or quota-backup list may name.
OPENAI_CLI_PAIRING_ROLES: frozenset[str] = frozenset({"slot1", "slot2", "selector"})


class OutreachModelRegistryError(RuntimeError):
    """Raised when model registry configuration is missing, corrupt, or unapproved."""


def _normalize_family(provider_or_model: str) -> str:
    token = str(provider_or_model or "").strip().lower()
    if any(k in token for k in ("anthropic", "claude")):
        return "anthropic"
    if any(k in token for k in ("openai", "gpt")):
        return "openai"
    if any(k in token for k in ("google", "gemini")):
        return "google"
    if any(k in token for k in ("hugging_face", "bge", "local")):
        return "hugging_face"
    return token


@dataclass(frozen=True)
class OutreachModelPin:
    """An immutable, governed model pin definition."""

    role: str
    provider: str
    model: str
    reasoning_effort: str = "low"
    backup_provider: str = ""
    backup_model: str = ""
    description: str = ""
    thinking_budget_tokens: int = 2048
    max_output_tokens: int = 4096
    advisory_only: bool = False
    proof_eligible: bool = False
    orthogonal_to_drafter_family: str = ""
    transport: str = ""
    provider_class: str = ""
    pairing_role: str = ""
    judge_tier: str = ""

    @property
    def provider_family(self) -> str:
        """Normalized provider family ('anthropic', 'openai', 'google')."""
        return _normalize_family(self.provider or self.model)

    @property
    def backup_provider_family(self) -> str:
        """Normalized provider family for the configured backup model."""
        if not self.backup_provider and not self.backup_model:
            return ""
        return _normalize_family(self.backup_provider or self.backup_model)


class OutreachModelRegistry:
    """Thread-safe, mtime-cached runtime model registry for outreach_engine."""

    _lock = threading.Lock()
    _cached_data: Optional[Dict[str, Any]] = None
    _cached_mtime: float = -1.0
    _cached_path: Optional[Path] = None

    _ROLE_ALIASES: Dict[str, str] = {
        "primary_drafter": "executive_outreach_generator",
        "drafter": "executive_outreach_generator",
        "outreach_drafter": "executive_outreach_generator",
        "sequence_drafter": "executive_outreach_generator",
        "selector": "rubric_judge_panel",
        "advisory_selector": "rubric_judge_panel",
        "rubric_selector": "rubric_judge_panel",
        "proof_judge_primary": "x1d_proof_judge_primary",
        "judge_primary": "x1d_proof_judge_primary",
        "proof_judge_secondary": "x1d_proof_judge_secondary",
        "judge_secondary": "x1d_proof_judge_secondary",
    }

    @classmethod
    def normalize_provider_family(cls, provider_or_model: str) -> str:
        """Normalize a provider or model string to its canonical provider family."""
        return _normalize_family(provider_or_model)

    @classmethod
    def _resolve_config_path(cls, explicit_path: Path | str | None = None) -> Path:
        if explicit_path is not None:
            return Path(explicit_path).resolve()
        env_override = get_env_str("OUTREACH_PROVIDER_PROFILES_PATH")
        if env_override:
            p = Path(env_override).resolve()
            if p.is_file():
                return p
        pkg_root = Path(__file__).resolve().parent.parent.parent.parent
        default_path = pkg_root / "config" / "provider_profiles.yaml"
        if default_path.is_file():
            return default_path
        repo_root = pkg_root.parent
        repo_config = repo_root / "config" / "provider_profiles.yaml"
        if repo_config.is_file():
            return repo_config
        return default_path

    @classmethod
    def get_profiles(cls, config_path: Path | str | None = None) -> Dict[str, Any]:
        """Loads provider profiles with thread-safe, mtime-aware memoization."""
        resolved = cls._resolve_config_path(config_path)
        if not resolved.is_file():
            raise OutreachModelRegistryError(f"Model registry profile not found: {resolved}")

        current_mtime = resolved.stat().st_mtime
        with cls._lock:
            if (
                cls._cached_data is not None
                and cls._cached_path == resolved
                and cls._cached_mtime == current_mtime
            ):
                return cls._cached_data

            try:
                data = yaml.safe_load(resolved.read_text(encoding="utf-8")) or {}
            except Exception as exc:
                raise OutreachModelRegistryError(
                    f"Failed to parse model registry YAML from {resolved}: {exc}"
                ) from exc

            if not isinstance(data, dict):
                raise OutreachModelRegistryError(
                    f"Invalid model registry format in {resolved}; expected dict."
                )

            cls._cached_data = data
            cls._cached_mtime = current_mtime
            cls._cached_path = resolved
            return data

    @classmethod
    def get_model_pin(cls, role: str, config_path: Path | str | None = None) -> OutreachModelPin:
        """Resolves the authoritative OutreachModelPin for a given functional role."""
        profiles_doc = cls.get_profiles(config_path)
        profiles = profiles_doc.get("profiles", {})
        canonical_role = cls._ROLE_ALIASES.get(role, role)
        entry = profiles.get(canonical_role)
        if not entry or not isinstance(entry, dict):
            raise OutreachModelRegistryError(
                f"Role '{role}' is not registered in outreach model registry SSOT."
            )

        transport = str(entry.get("transport", "")).strip().lower()
        provider_class = str(entry.get("provider_class", "")).strip().lower()
        if transport in _KEYED_LANE_MARKERS or provider_class in _KEYED_LANE_MARKERS:
            raise CommercialLLMEgressBlocked(f"outreach_engine role {canonical_role!r} keyed lane ({provider_class or transport})")
        default_thinking = 1024 if ("judge" in canonical_role or "panel" in canonical_role) else 2048
        provider = str(entry.get("provider", "")).strip()
        model = str(entry.get("model", "")).strip()
        reasoning_effort = str(entry.get("reasoning_effort", "low")).strip()
        pairing_role = str(entry.get("pairing_role", "") or "").strip().lower()
        judge_tier = str(entry.get("judge_tier", "") or "").strip().lower()
        if pairing_role:
            if "model" in entry or "reasoning_effort" in entry:
                raise OutreachModelRegistryError(
                    f"Role '{canonical_role}' names pairing_role {pairing_role!r} and also spells a model or "
                    "reasoning_effort; the OpenAI CLI judge pairing is the only source of judge models and efforts."
                )
            pin = cls.resolve_pairing_pin(pairing_role, judge_tier, context=f"outreach_engine:{canonical_role}")
            model, reasoning_effort = pin.model, pin.effort
            if _normalize_family(provider) != model_family(model):
                raise OutreachModelRegistryError(
                    f"Role '{canonical_role}' declares provider {provider!r} but its pairing model {model!r} is "
                    f"family {model_family(model)!r}."
                )
        elif judge_tier:
            raise OutreachModelRegistryError(f"Role '{canonical_role}' sets judge_tier without a pairing_role.")
        return OutreachModelPin(
            role=canonical_role,
            provider=provider,
            model=model,
            reasoning_effort=reasoning_effort,
            backup_provider=str(entry.get("backup_provider", "")).strip(),
            backup_model=str(entry.get("backup_model", "")).strip(),
            description=str(entry.get("description", "")).strip(),
            thinking_budget_tokens=int(entry.get("thinking_budget_tokens", default_thinking)),
            max_output_tokens=int(entry.get("max_output_tokens", 4096)),
            advisory_only=bool(entry.get("advisory_only", False)),
            proof_eligible=bool(entry.get("proof_eligible", False)),
            orthogonal_to_drafter_family=str(entry.get("orthogonal_to_drafter_family", "")).strip(),
            transport=transport,
            provider_class=provider_class,
            pairing_role=pairing_role,
            judge_tier=judge_tier,
        )

    @classmethod
    def resolve_pairing_pin(cls, role: str, tier: str = "", *, context: str = "outreach_engine") -> OpenAICliJudgePin:
        """Model and effort of one OpenAI CLI judge pairing role, checked as a judge of a Claude writer (fail closed).

        ``slot1`` needs a judge tier (``enhanced`` or ``standard``); ``slot2`` and ``selector`` take none.
        """
        key = str(role or "").strip().lower()
        tier_key = str(tier or "").strip().lower()
        if key not in OPENAI_CLI_PAIRING_ROLES:
            raise OutreachModelRegistryError(f"{context}: unknown OpenAI CLI pairing role {role!r}; use one of {sorted(OPENAI_CLI_PAIRING_ROLES)}.")
        if key == "slot1" and tier_key not in OPENAI_CLI_JUDGE_TIERS:
            raise OutreachModelRegistryError(f"{context}: pairing role slot1 needs judge_tier in {list(OPENAI_CLI_JUDGE_TIERS)}, got {tier!r}.")
        if key != "slot1" and tier_key:
            raise OutreachModelRegistryError(f"{context}: judge_tier applies only to pairing role slot1, not {key!r}.")
        try:
            pairing = load_openai_cli_judge_pairing()
            pin = pairing.slot1(tier_key) if key == "slot1" else (pairing.slot2() if key == "slot2" else pairing.selector())
            assert_openai_cli_judge_model(pin.model, writer_family=WRITER_MODEL_FAMILY, context=context)
        except UnapprovedJudgeModelError as exc:
            raise OutreachModelRegistryError(f"{context}: OpenAI CLI judge pairing role {key!r} is unusable: {exc}") from exc
        return pin

    @classmethod
    def get_model_for_role(
        cls, role: str, default: str = "", config_path: Path | str | None = None
    ) -> str:
        """Convenience accessor returning the pinned model ID for a role."""
        try:
            pin = cls.get_model_pin(role, config_path)
            return pin.model or default
        except OutreachModelRegistryError:
            if default:
                stripped_default = default.strip()
                if stripped_default == "safe-default" or cls.validate_model(
                    stripped_default, config_path
                ):
                    return stripped_default
                raise OutreachModelRegistryError(
                    f"Default fallback model '{default}' is not approved in model registry SSOT."
                )
            raise

    @classmethod
    def get_provider_for_role(
        cls, role: str, default: str = "", config_path: Path | str | None = None
    ) -> str:
        """Convenience accessor returning the provider name for a role."""
        try:
            pin = cls.get_model_pin(role, config_path)
            return pin.provider or default
        except OutreachModelRegistryError:
            if default:
                return default
            raise

    @classmethod
    def get_effort_for_role(
        cls, role: str, default: str = "low", config_path: Path | str | None = None
    ) -> str:
        """Convenience accessor returning reasoning effort for a role."""
        try:
            pin = cls.get_model_pin(role, config_path)
            return pin.reasoning_effort or default
        except OutreachModelRegistryError:
            return default

    @classmethod
    def get_thinking_budget_for_role(
        cls, role: str, default: int = 2048, config_path: Path | str | None = None
    ) -> int:
        """Convenience accessor returning the thinking_budget_tokens cap for a role."""
        try:
            pin = cls.get_model_pin(role, config_path)
            return pin.thinking_budget_tokens
        except OutreachModelRegistryError:
            return default

    @classmethod
    def is_proof_eligible_role(cls, role: str, config_path: Path | str | None = None) -> bool:
        """Return True if the role is eligible for authoritative X1D proof judging."""
        pin = cls.get_model_pin(role, config_path)
        return bool(pin.proof_eligible and not pin.advisory_only)

    @classmethod
    def is_advisory_only_role(cls, role: str, config_path: Path | str | None = None) -> bool:
        """Return True if the role is restricted to advisory selection/pre-screening."""
        pin = cls.get_model_pin(role, config_path)
        return bool(pin.advisory_only)

    @classmethod
    def get_x1d_proof_judge_pins(
        cls, config_path: Path | str | None = None
    ) -> tuple[OutreachModelPin, OutreachModelPin]:
        """Return the dual cross-family X1D proof judge pins (primary, secondary)."""
        primary = cls.get_model_pin("x1d_proof_judge_primary", config_path)
        secondary = cls.get_model_pin("x1d_proof_judge_secondary", config_path)
        return primary, secondary

    @classmethod
    def verify_cross_family_orthogonality(
        cls,
        drafter_family_or_model: str,
        judge_role_or_pin: str | OutreachModelPin,
        config_path: Path | str | None = None,
    ) -> bool:
        """Verify that a judge pin is proof_eligible, non-advisory, and family-orthogonal to the drafter."""
        pin = (
            judge_role_or_pin
            if isinstance(judge_role_or_pin, OutreachModelPin)
            else cls.get_model_pin(judge_role_or_pin, config_path)
        )
        if not pin.proof_eligible or pin.advisory_only:
            return False
        drafter_family = _normalize_family(drafter_family_or_model)
        if not drafter_family:
            return False
        return pin.provider_family != drafter_family

    @classmethod
    def list_active_models(cls, config_path: Path | str | None = None) -> Dict[str, str]:
        """Returns a mapping of role -> model for all registered profiles (judge models resolved from the pairing)."""
        profiles_doc = cls.get_profiles(config_path)
        profiles = profiles_doc.get("profiles", {})
        result: Dict[str, str] = {}
        for role, entry in profiles.items():
            if isinstance(entry, dict) and ("model" in entry or "pairing_role" in entry):
                result[role] = cls.get_model_pin(role, config_path).model
        return result

    @classmethod
    def list_approved_models(cls, config_path: Path | str | None = None) -> set[str]:
        """Returns the complete set of approved primary, backup and judge quota-backup model names."""
        profiles_doc = cls.get_profiles(config_path)
        profiles = profiles_doc.get("profiles", {})
        approved: set[str] = set(cls.list_active_models(config_path).values())
        for _, entry in profiles.items():
            if isinstance(entry, dict) and "backup_model" in entry and entry["backup_model"]:
                approved.add(str(entry["backup_model"]).strip())
        judging = profiles_doc.get("ide_cli_judging")
        if isinstance(judging, dict):
            for key in ("quota_backup_roles", "rubric_panel_quota_backup_roles"):
                for role in judging.get(key) or ():
                    approved.add(cls.resolve_pairing_pin(str(role), context=f"outreach_engine:ide_cli_judging.{key}").model)
        approved.discard("")
        return approved

    @classmethod
    def validate_model(cls, model_name: str, config_path: Path | str | None = None) -> bool:
        """Validates that a model ID is registered in the SSOT (primary or backup)."""
        approved = cls.list_approved_models(config_path)
        return str(model_name or "").strip() in approved

    @classmethod
    def is_env_override_allowed(cls, config_path: Path | str | None = None) -> bool:
        """Checks if provider profiles allows environment variable model overrides."""
        profiles_doc = cls.get_profiles(config_path)
        if bool(profiles_doc.get("environment_model_override_allowed", False)):
            return True
        pin_ownership = profiles_doc.get("model_pin_ownership")
        if isinstance(pin_ownership, dict):
            return bool(pin_ownership.get("environment_model_override_allowed", False))
        return False

    @classmethod
    def clear_cache(cls) -> None:
        """Clears the cached registry for testing or reloading."""
        with cls._lock:
            cls._cached_data = None
            cls._cached_mtime = -1.0
            cls._cached_path = None


__all__ = [
    "OutreachModelPin",
    "OutreachModelRegistry",
    "OutreachModelRegistryError",
]
