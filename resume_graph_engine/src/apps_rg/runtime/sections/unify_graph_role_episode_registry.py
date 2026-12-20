"""Unify Role Episode Bundle registry — graph-backed, employer-bound bundles for unify lanes.

Loads unify_role_episode_bundles.json and exposes typed accessors plus guards. Enforces
the role_episode_bundle_id gating invariant: unify_bullets/unify_narrative may only consume
graph context when a role_episode_bundle_id is explicitly bound, not from flat skill lists.

Runtime status: ENABLED_WITH_ROLE_EPISODE_BUNDLE_GUARDS — graph_expansion consumes bundles only.
"""
from __future__ import annotations

from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from types import MappingProxyType
from typing import Any, Mapping

from apps_rg.runtime.sections.role_episode_bundle_registry import (
    get_all_role_episode_bundles,
    get_role_episode_bundle_by_id,
    get_role_episode_bundles_for_section,
    load_role_episode_bundle_doc,
    validate_role_episode_bundle_base,
)
from apps_rg.runtime.sections.role_episode_metric_registry import (
    approved_metric_outcome_ids_from_path,
)

BUNDLES_PATH: Path = (
    Path(__file__).resolve().parents[3]
    / "apps_rg"
    / "fact_inventory"
    / "unify_role_episode_bundles.json"
)

UNIFY_EMPLOYER_ID: str = "Unify"
UNIFY_EMPLOYER_NODE_ID: str = "employment_exp_unify_001"
# Employment dates are read from the base resume: base_resume_employment.employment_time_window.

# Accept either canonical short label or full firm label on bundle.employer.
_VALID_EMPLOYER_LABELS: frozenset[str] = frozenset({"Unify", "Unify Consulting"})

REQUIRED_BUNDLE_FIELDS: frozenset[str] = frozenset({
    "role_episode_bundle_id",
    "employer",
    "title",
    "employer_node_id",
    "executive_scope_signals",
    "architecture_scope_signals",
    "graph_skill_node_ids",
    "linked_source_fact_ids",
    "operating_context",
    "bullet_intent",
    "section_eligibility",
    "external_claim_policy",
    "activation_status",
})

# Metric approval is graph-native: presence in metric_outcome_nodes.
APPROVED_METRIC_OUTCOME_IDS: tuple[str, ...] = approved_metric_outcome_ids_from_path(BUNDLES_PATH)

VALID_ACTIVATION_STATUS: frozenset[str] = frozenset({
    "ACTIVE_CONFIRMED",
    "ACTIVE_INTERNAL_ONLY",
    "DRAFT",
    "BLOCKED_NO_SOURCE",
    "SUPPORTING_CONTEXT_ONLY",
})


def _load_bundles(path: Path = BUNDLES_PATH) -> dict[str, Any]:
    return load_role_episode_bundle_doc(path)


def get_all_bundles(path: Path = BUNDLES_PATH) -> list[dict[str, Any]]:
    return get_all_role_episode_bundles(path)


def get_bundle_by_id(bundle_id: str, path: Path = BUNDLES_PATH) -> dict[str, Any] | None:
    return get_role_episode_bundle_by_id(path, bundle_id)


def get_bundles_for_section(section_id: str, path: Path = BUNDLES_PATH) -> list[dict[str, Any]]:
    return get_role_episode_bundles_for_section(path, section_id)


def validate_bundle(bundle: dict[str, Any]) -> tuple[bool, list[str]]:
    """Validate a Unify role episode bundle against required schema and invariants."""
    violations = validate_role_episode_bundle_base(
        bundle,
        required_fields=REQUIRED_BUNDLE_FIELDS,
        employer_id=UNIFY_EMPLOYER_ID,
        employer_node_id=UNIFY_EMPLOYER_NODE_ID,
        valid_sections={
            "unify_bullets",
            "unify_narrative",
            "competencies",
            "headline",
            "executive_summary",
        },
        valid_employer_labels=_VALID_EMPLOYER_LABELS,
        shared_sections=(),
    )
    # Source fact lineage OR explicit internal-only classification with graph nodes.
    if not bundle.get("linked_source_fact_ids") and bundle.get("external_claim_policy") not in (
        "internal_only_not_external_claim",
    ):
        violations.append(
            "linked_source_fact_ids required unless external_claim_policy=internal_only_not_external_claim"
        )
    if not bundle.get("executive_scope_signals"):
        violations.append(
            "executive_scope_signals required: bundles must not be created from flat skill-only nodes"
        )
    if bundle.get("activation_status") not in VALID_ACTIVATION_STATUS:
        violations.append(f"Unknown activation_status: {bundle.get('activation_status')!r}")

    # Metric outcome ids must be present in metric_outcome_nodes.
    allowed = set(APPROVED_METRIC_OUTCOME_IDS)
    for mid in bundle.get("linked_metric_outcome_ids") or []:
        if str(mid) not in allowed:
            violations.append(f"Unapproved metric_outcome_id in bundle: {mid}")

    return len(violations) == 0, violations


@dataclass(frozen=True)
class MetricAnchorRule:
    """A verified figure a protected Unify slot must carry: any one needle, or all of them."""

    slot_id: str
    needles: tuple[str, ...]
    match_all: bool


@dataclass(frozen=True)
class UnifyBulletSlotContract:
    """Unify's bullet slot contract, read from ``bullet_slot_contract`` in its career data file."""

    slot_ids: tuple[str, ...]
    slot_bundle_map: Mapping[str, str]
    metric_protected_slot_ids: frozenset[str]
    protected_figure_slot_id: str
    metric_anchor_rules: tuple[MetricAnchorRule, ...]
    ledger_metric_anchor_slots: Mapping[str, str]
    numeric_tail_slot_ids: tuple[str, ...]
    narrative_priority_slot_ids: tuple[str, ...]
    narrative_base_proof_slot_ids: tuple[str, ...]

    def anchor_slot_for(self, needle: str) -> str:
        """The protected slot whose anchor rule names ``needle`` (case-insensitive); fails closed."""
        wanted = str(needle or "").strip().lower()
        for rule in self.metric_anchor_rules:
            if wanted in (n.lower() for n in rule.needles):
                return rule.slot_id
        raise ValueError(f"no Unify metric anchor rule names {needle!r}")

    def ledger_facts_for(self, slot_id: str) -> tuple[str, ...]:
        """Candidate ledger facts whose metric belongs on ``slot_id``."""
        return tuple(fact for fact, slot in self.ledger_metric_anchor_slots.items() if slot == slot_id)


def _slot_list(contract: Mapping[str, Any], key: str, problems: list[str]) -> tuple[str, ...]:
    raw = contract.get(key)
    if not isinstance(raw, list) or not raw:
        problems.append(f"{key} must be a non-empty list")
        return ()
    return tuple(str(slot).strip() for slot in raw)


@lru_cache(maxsize=None)
def load_unify_bullet_slot_contract(path: Path = BUNDLES_PATH) -> UnifyBulletSlotContract:
    """Read and validate Unify's bullet slot contract (fail closed on any inconsistency)."""
    doc = _load_bundles(path)
    contract = doc.get("bullet_slot_contract")
    if not isinstance(contract, dict):
        raise ValueError(f"{path.name}: bullet_slot_contract is missing")
    slot_map = contract.get("slot_bundle_map")
    if not isinstance(slot_map, dict) or not slot_map:
        raise ValueError(f"{path.name}: bullet_slot_contract.slot_bundle_map is missing or empty")
    resolved = {str(slot).strip(): str(bundle_id).strip() for slot, bundle_id in slot_map.items()}
    slots = set(resolved)
    bundle_ids = {str(b.get("role_episode_bundle_id") or "") for b in doc.get("bundles") or []}
    problems = [f"slot {slot!r} names unknown bundle {bid!r}" for slot, bid in resolved.items() if bid not in bundle_ids]
    if any(not slot for slot in resolved) or len(resolved) != len(slot_map):
        problems.append("slot ids must be non-empty and unique")
    if len(set(resolved.values())) != len(resolved):
        problems.append("each slot must name a distinct bundle")

    protected_raw = contract.get("metric_protected_slot_ids")
    if not isinstance(protected_raw, list):
        problems.append("metric_protected_slot_ids must be a list")
        protected_raw = []
    protected = frozenset(str(slot).strip() for slot in protected_raw)
    problems.extend(f"protected slot {slot!r} is not a slot" for slot in sorted(protected - slots))

    protected_figure_slot = str(contract.get("protected_figure_slot_id") or "").strip()
    if protected_figure_slot not in protected:
        problems.append(f"protected_figure_slot_id {protected_figure_slot!r} is not a metric-protected slot")

    rules: list[MetricAnchorRule] = []
    for raw_rule in contract.get("metric_anchor_rules") or []:
        slot_id = str((raw_rule or {}).get("slot_id") or "").strip()
        needles = tuple(str(n) for n in (raw_rule or {}).get("needles") or [] if str(n).strip())
        match = str((raw_rule or {}).get("match") or "")
        if slot_id not in protected:
            problems.append(f"metric anchor rule slot {slot_id!r} is not a metric-protected slot")
        if not needles or match not in ("any", "all"):
            problems.append(f"metric anchor rule for {slot_id!r} needs needles and match any|all")
        rules.append(MetricAnchorRule(slot_id=slot_id, needles=needles, match_all=match == "all"))
    problems.extend(
        f"metric-protected slot {slot!r} has no metric anchor rule"
        for slot in sorted(protected - {rule.slot_id for rule in rules})
    )

    ledger_raw = contract.get("ledger_metric_anchor_slots")
    ledger = (
        {str(f).strip(): str(s).strip() for f, s in ledger_raw.items()} if isinstance(ledger_raw, dict) else {}
    )
    problems.extend(
        f"ledger fact {fact!r} anchors to {slot!r}, not a metric-protected slot"
        for fact, slot in ledger.items()
        if slot not in protected
    )

    numeric_tail = _slot_list(contract, "numeric_tail_slot_ids", problems)
    narrative_priority = _slot_list(contract, "narrative_priority_slot_ids", problems)
    narrative_base = _slot_list(contract, "narrative_base_proof_slot_ids", problems)
    for key, values in (("numeric_tail_slot_ids", numeric_tail), ("narrative_base_proof_slot_ids", narrative_base)):
        problems.extend(f"{key} names {slot!r}, not a slot" for slot in values if slot not in slots)
    if narrative_priority and sorted(narrative_priority) != sorted(slots):
        problems.append("narrative_priority_slot_ids must order every slot exactly once")

    if problems:
        raise ValueError(f"{path.name}: invalid bullet_slot_contract: {'; '.join(problems)}")
    return UnifyBulletSlotContract(
        slot_ids=tuple(resolved),
        slot_bundle_map=MappingProxyType(dict(resolved)),
        metric_protected_slot_ids=protected,
        protected_figure_slot_id=protected_figure_slot,
        metric_anchor_rules=tuple(rules),
        ledger_metric_anchor_slots=MappingProxyType(ledger),
        numeric_tail_slot_ids=numeric_tail,
        narrative_priority_slot_ids=narrative_priority,
        narrative_base_proof_slot_ids=narrative_base,
    )


def load_bullet_slot_contract(
    path: Path = BUNDLES_PATH,
) -> tuple[tuple[str, ...], dict[str, str], frozenset[str]]:
    """Return ``(slot_ids, slot_bundle_map, metric_protected_slot_ids)`` from Unify's slot contract."""
    contract = load_unify_bullet_slot_contract(path)
    return contract.slot_ids, dict(contract.slot_bundle_map), contract.metric_protected_slot_ids


def assert_role_episode_bundle_id_present(context: dict[str, Any]) -> None:
    """Raise if Unify graph context lacks a role_episode_bundle_id binding."""
    rid = context.get("role_episode_bundle_id") or context.get("role_episode_bundle_ids")
    if not rid:
        raise ValueError(
            "Unify bullets/narrative graph context requires role_episode_bundle_id. "
            "Consuming flat skill lists without bundle binding is forbidden."
        )


__all__ = [
    "APPROVED_METRIC_OUTCOME_IDS",
    "BUNDLES_PATH",
    "REQUIRED_BUNDLE_FIELDS",
    "UNIFY_EMPLOYER_ID",
    "UNIFY_EMPLOYER_NODE_ID",
    "VALID_ACTIVATION_STATUS",
    "assert_role_episode_bundle_id_present",
    "get_all_bundles",
    "get_bundle_by_id",
    "get_bundles_for_section",
    "MetricAnchorRule",
    "UnifyBulletSlotContract",
    "load_bullet_slot_contract",
    "load_unify_bullet_slot_contract",
    "validate_bundle",
]
