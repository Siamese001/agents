"""The Codex judge pairing: which approved Codex model fills each non-drafting role, at which effort.

Operator decision 12/20/2026 (D2): every role uses ``gpt-6.2-sol`` (Slot 1 high, Slot 2 medium, selectors
and backups low), on the ChatGPT app's bundled Codex CLI. The pairing is kept in ONE config place: the
``codex_judge_pairing`` block of ``config/provider_profiles.yaml`` (the apps_rg copy
``resume_graph_engine/src/apps_rg/config/provider_profiles.yaml`` is its byte-identical mirror). Every
apps_rg pin in that file aliases the block's YAML anchors, and every other subsystem (outreach, research,
eval, graph hygiene) reads its judge models through :func:`load_codex_judge_pairing`, so swapping a judge
is a one-line change to one role's anchor.

Roles:
  * ``slot1``: the first proof judge, effort by judge tier (``enhanced``: executive summary and the
    coherence review; ``standard``: every other section).
  * ``slot2``: the second proof judge: a second, independent call (it may use Slot 1's model).
  * ``selector``: selectors, quota backups and the other non-proof reasoning roles.

The block's ``sign_in`` entry lists the ChatGPT plan types and email domains whose sign-in may judge
(operator decision 12/20/2026: the Slalom enterprise sign-in only); ``openai_cli_sign_in_gate`` enforces it
before every judge call.

Every model must be on ``drafting_model_ssot.APPROVED_CODEX_JUDGE_MODELS`` and none may share the writer's
family (``assert_codex_judge_panel``); anything else fails closed with ``UnapprovedJudgeModelError``.
"""

from __future__ import annotations

from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Any, Mapping

from infrastructure.sdks_mcps.drafting_model_ssot import (
    UnapprovedJudgeModelError,
    approved_codex_judge_model,
    assert_codex_judge_panel,
)

__all__ = [
    "CODEX_JUDGE_PAIRING_KEY",
    "CODEX_JUDGE_TIERS",
    "CodexJudgePairing",
    "CodexJudgePin",
    "default_provider_profiles_path",
    "load_codex_judge_pairing",
    "parse_codex_judge_pairing",
]

CODEX_JUDGE_PAIRING_KEY = "codex_judge_pairing"
CODEX_JUDGE_TIERS: tuple[str, ...] = ("enhanced", "standard")
_EFFORTS = frozenset({"low", "medium", "high", "xhigh", "max"})
_REPO_ROOT = Path(__file__).resolve().parents[2]


@dataclass(frozen=True)
class CodexJudgePin:
    """One role's model and reasoning effort (effort is never a slug suffix)."""

    model: str
    effort: str


@dataclass(frozen=True)
class CodexJudgePairing:
    status: str
    slot1_model: str
    slot1_effort_by_tier: Mapping[str, str]
    slot2_model: str
    slot2_effort: str
    selector_model: str
    selector_effort: str
    sign_in_plan_types: tuple[str, ...]
    sign_in_email_domains: tuple[str, ...]

    @property
    def provisional(self) -> bool:
        return self.status != "approved"

    def slot1(self, tier: str = "standard") -> CodexJudgePin:
        key = str(tier or "standard").strip().lower()
        if key not in self.slot1_effort_by_tier:
            raise UnapprovedJudgeModelError(f"no Slot 1 effort for judge tier {tier!r}", observed=str(tier))
        return CodexJudgePin(self.slot1_model, self.slot1_effort_by_tier[key])

    def slot2(self) -> CodexJudgePin:
        return CodexJudgePin(self.slot2_model, self.slot2_effort)

    def selector(self) -> CodexJudgePin:
        return CodexJudgePin(self.selector_model, self.selector_effort)

    def judge_models(self) -> tuple[str, ...]:
        """Distinct models that can serve a judge, selector or backup role (Slot 1, Slot 2, selector)."""
        return tuple(dict.fromkeys((self.slot1_model, self.slot2_model, self.selector_model)))


def default_provider_profiles_path() -> Path:
    return _REPO_ROOT / "config" / "provider_profiles.yaml"


def _effort(raw: Any, where: str) -> str:
    value = str(raw or "").strip().lower()
    if value not in _EFFORTS:
        raise UnapprovedJudgeModelError(f"{where}: reasoning effort {raw!r} is not one of {sorted(_EFFORTS)}", observed=str(raw))
    return value


def _names(raw: Any, where: str) -> tuple[str, ...]:
    values = raw if isinstance(raw, (list, tuple)) else []
    names = tuple(dict.fromkeys(str(v).strip().lower() for v in values if str(v or "").strip()))
    if not names:
        raise UnapprovedJudgeModelError(f"{where} must list at least one value")
    return names


def parse_codex_judge_pairing(doc: Mapping[str, Any], *, source: str = "provider_profiles") -> CodexJudgePairing:
    """Validate a ``codex_judge_pairing`` block (fail closed on anything missing or unapproved)."""
    block = doc.get(CODEX_JUDGE_PAIRING_KEY) if isinstance(doc, Mapping) else None
    if not isinstance(block, Mapping):
        raise UnapprovedJudgeModelError(f"{source} has no {CODEX_JUDGE_PAIRING_KEY} block")

    def _role(name: str) -> Mapping[str, Any]:
        row = block.get(name)
        if not isinstance(row, Mapping):
            raise UnapprovedJudgeModelError(f"{source}: {CODEX_JUDGE_PAIRING_KEY}.{name} is missing")
        return row

    slot1, slot2, selector, sign_in = _role("slot1"), _role("slot2"), _role("selector"), _role("sign_in")
    raw_tiers = slot1.get("effort_by_tier")
    if not isinstance(raw_tiers, Mapping) or set(raw_tiers) != set(CODEX_JUDGE_TIERS):
        raise UnapprovedJudgeModelError(
            f"{source}: {CODEX_JUDGE_PAIRING_KEY}.slot1.effort_by_tier must name exactly {list(CODEX_JUDGE_TIERS)}"
        )
    pairing = CodexJudgePairing(
        status=str(block.get("status") or "provisional").strip().lower(),
        slot1_model=approved_codex_judge_model(slot1.get("model")),
        slot1_effort_by_tier={t: _effort(raw_tiers[t], f"slot1.effort_by_tier.{t}") for t in CODEX_JUDGE_TIERS},
        slot2_model=approved_codex_judge_model(slot2.get("model")),
        slot2_effort=_effort(slot2.get("effort"), "slot2.effort"),
        selector_model=approved_codex_judge_model(selector.get("model")),
        selector_effort=_effort(selector.get("effort"), "selector.effort"),
        sign_in_plan_types=_names(sign_in.get("allowed_plan_types"), f"{source}: sign_in.allowed_plan_types"),
        sign_in_email_domains=_names(sign_in.get("allowed_email_domains"), f"{source}: sign_in.allowed_email_domains"),
    )
    assert_codex_judge_panel(
        (pairing.slot1_model, pairing.slot2_model, pairing.selector_model),
        context=f"{source}:{CODEX_JUDGE_PAIRING_KEY}",
    )
    return pairing


@lru_cache(maxsize=4)
def _load_cached(path_str: str, mtime_ns: int) -> CodexJudgePairing:
    import yaml  # noqa: PLC0415

    _ = mtime_ns
    try:
        doc = yaml.safe_load(Path(path_str).read_text(encoding="utf-8")) or {}
    except (OSError, UnicodeError, yaml.YAMLError) as exc:
        raise UnapprovedJudgeModelError(f"cannot read the Codex judge pairing from {path_str}: {exc}") from exc
    return parse_codex_judge_pairing(doc, source=path_str)


def load_codex_judge_pairing(path: Path | str | None = None) -> CodexJudgePairing:
    """The pairing from ``config/provider_profiles.yaml`` (or ``path``), validated; cached by file mtime."""
    target = Path(path) if path is not None else default_provider_profiles_path()
    try:
        mtime = target.stat().st_mtime_ns
    except OSError as exc:
        raise UnapprovedJudgeModelError(f"Codex judge pairing file {str(target)!r} is missing") from exc
    return _load_cached(str(target), mtime)
