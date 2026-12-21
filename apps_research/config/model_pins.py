"""App-owned model pin resolvers for apps_research.

The provider and judge profiles are the routing source of truth. Downstream
consumers must use emitted observations from handoff receipts rather than
importing these requested pins.

Operator decision 12/18/2026: the research brief is drafting, so it is written by an approved Claude model on the
keyless headless Claude CLI (``claude_cli``). Both research judges run on the
keyless headless OpenAI CLI (``openai_cli``) and never share the writer's family:

* the apps_rg handoff judge (X2) uses Slot 1 of the shared OpenAI CLI judge pairing;
* the Judge v3 brief judge uses Slot 2: a separate, independent call (operator decision 12/20/2026: every
  judge role uses gpt-6.2-sol, so both slots may name the same model).

A judge row names a pairing role (``pairing_role``), never a model slug, so a
pairing swap in ``config/provider_profiles.yaml`` is one line and moves research
with every other subsystem. Reasoning efforts stay in the profile rows.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

from infrastructure.sdks_mcps.openai_cli_judge_pairing import (
    OpenAICliJudgePairing,
    load_openai_cli_judge_pairing,
)
from infrastructure.sdks_mcps.drafting_model_ssot import (
    UnapprovedDraftingModelError,
    UnapprovedJudgeModelError,
    approved_drafting_model_label,
    assert_openai_cli_judge_model,
    model_family,
)

_DOMAIN_CONTRACT_ROOT = Path(__file__).resolve().parent / "domain_contract"
COMPANY_BRIEF_PROVIDER_PROFILE_PATH = (
    _DOMAIN_CONTRACT_ROOT / "provider_profile.company_brief.v1.yaml"
)
COMPANY_BRIEF_JUDGE_PROFILE_PATH = (
    _DOMAIN_CONTRACT_ROOT / "judge_profile.company_brief.v1.yaml"
)

#: Provider and provider key of the brief writer: the keyless headless Claude CLI.
GENERATION_PROVIDER = "claude_cli"
#: Provider and provider key of every research judge: the keyless headless OpenAI CLI.
JUDGE_PROVIDER = "openai_cli"
#: Pairing roles a judge row may name: the two proof-judge slots (the selector is not a proof judge).
JUDGE_PAIRING_ROLES: frozenset[str] = frozenset({"slot1", "slot2"})
_EFFORTS: tuple[str, ...] = ("low", "medium", "high", "xhigh", "max")
#: Profile keys that would add a model the pins do not resolve (quota backups have no valid model left).
_RETIRED_KEYS: tuple[str, ...] = ("quota_failover_model", "quota_failover_pairing_role")


class AppsResearchModelPinError(RuntimeError):
    """Raised when an app-owned model-pin profile is unreadable or invalid."""


@dataclass(frozen=True)
class AppsResearchModelPin:
    role: str
    provider_key: str
    provider: str
    model: str
    reasoning_effort: str
    owner: str
    review_after: str
    pairing_role: str = ""


def effort_rank(effort: str) -> int:
    """Position of ``effort`` in the OpenAI CLI/Claude effort ladder (``-1`` when unknown)."""
    value = str(effort or "").strip().lower()
    return _EFFORTS.index(value) if value in _EFFORTS else -1


def _load_profile(path: Path) -> dict[str, Any]:
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    except (OSError, TypeError, UnicodeError, ValueError, yaml.YAMLError) as exc:
        raise AppsResearchModelPinError(
            f"Cannot load apps_research model-pin profile: {path}"
        ) from exc
    if not isinstance(data, dict):
        raise AppsResearchModelPinError(
            f"apps_research model-pin profile must be a mapping: {path}"
        )
    return data


def _load_pairing() -> OpenAICliJudgePairing:
    try:
        return load_openai_cli_judge_pairing()
    except UnapprovedJudgeModelError as exc:
        raise AppsResearchModelPinError(
            f"apps_research cannot resolve its judges from the OpenAI CLI judge pairing: {exc}"
        ) from exc


def _common_fields(*, role: str, row: Any, path: Path, provider: str) -> dict[str, str]:
    if not isinstance(row, dict):
        raise AppsResearchModelPinError(f"Missing model pin {role!r} in {path}")
    retired = sorted(key for key in _RETIRED_KEYS if key in row)
    if retired:
        raise AppsResearchModelPinError(
            f"Model pin {role!r} in {path} names a quota backup ({retired!r}); research has no valid "
            "backup model (the drafting writer has no fallback and the pairing's backup model is not a "
            "proof judge), so remove it"
        )
    values = {
        "provider_key": str(row.get("provider_key") or "").strip(),
        "provider": str(row.get("provider") or "").strip(),
        "owner": str(row.get("owner") or "").strip(),
        "review_after": str(row.get("review_after") or "").strip(),
    }
    missing = sorted(key for key, value in values.items() if not value)
    if missing:
        raise AppsResearchModelPinError(
            f"Model pin {role!r} is missing {missing!r} in {path}"
        )
    if (values["provider_key"], values["provider"]) != (provider, provider):
        raise AppsResearchModelPinError(
            f"apps_research {role} is restricted to provider/provider_key {provider}; got "
            f"{values['provider']!r} / {values['provider_key']!r}"
        )
    effort = str(row.get("reasoning_effort") or "").strip().lower()
    if effort not in _EFFORTS:
        raise AppsResearchModelPinError(
            f"apps_research {role} must pin an explicit reasoning_effort {list(_EFFORTS)!r}; got {effort!r}"
        )
    values["reasoning_effort"] = effort
    return values


def _drafting_pin(*, role: str, row: Any, path: Path) -> AppsResearchModelPin:
    values = _common_fields(role=role, row=row, path=path, provider=GENERATION_PROVIDER)
    if str(row.get("pairing_role") or "").strip():
        raise AppsResearchModelPinError(
            f"apps_research {role} drafts the brief, so it names an approved Claude model, not an OpenAI CLI "
            "pairing role"
        )
    model = str(row.get("model") or "").strip()
    try:
        approved_drafting_model_label(model)
    except UnapprovedDraftingModelError as exc:
        raise AppsResearchModelPinError(f"apps_research {role}: {exc}") from exc
    return AppsResearchModelPin(role=role, model=model, **values)


def _judge_pin(*, role: str, row: Any, path: Path, writer_family: str) -> AppsResearchModelPin:
    values = _common_fields(role=role, row=row, path=path, provider=JUDGE_PROVIDER)
    if str(row.get("model") or "").strip():
        raise AppsResearchModelPinError(
            f"Model pin {role!r} in {path} spells a model slug; name a pairing_role instead so the "
            "OpenAI CLI judge pairing stays the only judge model source"
        )
    pairing_role = str(row.get("pairing_role") or "").strip().lower()
    if pairing_role not in JUDGE_PAIRING_ROLES:
        raise AppsResearchModelPinError(
            f"apps_research {role} must name pairing_role {sorted(JUDGE_PAIRING_ROLES)!r}; "
            f"got {pairing_role!r} in {path}"
        )
    pairing = _load_pairing()
    slot_model = pairing.slot1().model if pairing_role == "slot1" else pairing.slot2().model
    try:
        # An approved OpenAI CLI model that never shares the brief writer's family (no self-grading).
        model = assert_openai_cli_judge_model(
            slot_model, writer_family=writer_family, context=f"apps_research.{role}"
        )
    except UnapprovedJudgeModelError as exc:
        raise AppsResearchModelPinError(str(exc)) from exc
    return AppsResearchModelPin(role=role, model=model, pairing_role=pairing_role, **values)


def company_brief_generation_pin() -> AppsResearchModelPin:
    """Resolve the sole executable company-brief synthesis (drafting) lane."""
    data = _load_profile(COMPANY_BRIEF_PROVIDER_PROFILE_PATH)
    lanes = data.get("approved_model_lanes")
    if not isinstance(lanes, dict) or set(lanes) != {"primary"}:
        raise AppsResearchModelPinError(
            "apps_research company-brief profile must define exactly one primary lane"
        )
    lane_selection = data.get("lane_selection")
    if not isinstance(lane_selection, dict) or lane_selection.get("strategy") != (
        "single_lane_fail_closed"
    ):
        raise AppsResearchModelPinError(
            "apps_research company-brief lane selection must be single_lane_fail_closed"
        )
    return _drafting_pin(
        role="company_brief_generation",
        row=lanes["primary"],
        path=COMPANY_BRIEF_PROVIDER_PROFILE_PATH,
    )


def _writer_family() -> str:
    family = model_family(company_brief_generation_pin().model)
    if not family:
        raise AppsResearchModelPinError("apps_research cannot tell the brief writer's model family")
    return family


def apps_rg_handoff_judge_pin() -> AppsResearchModelPin:
    """Resolve the apps_rg handoff (X2) judge from the app-owned judge profile."""
    data = _load_profile(COMPANY_BRIEF_JUDGE_PROFILE_PATH)
    pin = _judge_pin(
        role="apps_rg_handoff_judge",
        row=data.get("apps_rg_handoff_judge"),
        path=COMPANY_BRIEF_JUDGE_PROFILE_PATH,
        writer_family=_writer_family(),
    )
    if pin.reasoning_effort != "high":
        raise AppsResearchModelPinError(
            "apps_research apps_rg handoff judge must pin reasoning_effort=high"
        )
    return pin


def research_brief_judge_pin() -> AppsResearchModelPin:
    """Resolve the Judge v3 company/targeting brief judge (a different pairing slot from the handoff judge).

    Its ``reasoning_effort`` is the ceiling: each call uses its rubric profile's effort, and an effort
    above this pin fails closed.
    """
    data = _load_profile(COMPANY_BRIEF_JUDGE_PROFILE_PATH)
    pin = _judge_pin(
        role="research_brief_judge",
        row=data.get("research_brief_judge"),
        path=COMPANY_BRIEF_JUDGE_PROFILE_PATH,
        writer_family=_writer_family(),
    )
    if pin.pairing_role == apps_rg_handoff_judge_pin().pairing_role:
        raise AppsResearchModelPinError(
            "apps_research research brief judge and apps_rg handoff judge must name different pairing slots"
        )
    return pin


def active_model_manifest() -> tuple[AppsResearchModelPin, ...]:
    """Return requested apps_research pins; receipts remain observation authority."""
    return (
        company_brief_generation_pin(),
        apps_rg_handoff_judge_pin(),
        research_brief_judge_pin(),
    )


__all__ = [
    "COMPANY_BRIEF_JUDGE_PROFILE_PATH",
    "COMPANY_BRIEF_PROVIDER_PROFILE_PATH",
    "GENERATION_PROVIDER",
    "JUDGE_PAIRING_ROLES",
    "JUDGE_PROVIDER",
    "AppsResearchModelPin",
    "AppsResearchModelPinError",
    "active_model_manifest",
    "apps_rg_handoff_judge_pin",
    "company_brief_generation_pin",
    "effort_rank",
    "research_brief_judge_pin",
]
