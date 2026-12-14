"""Competencies term slots: every visible competency term is an allocated graph unit.

The whole-resume allocator assigns one slot per visible term, grouped by the role-adaptive
required competency bundles (``MIN_ITEMS_PER_CATEGORY`` slots per bundle). A slot accepts only
skills eligible for its bundle, so the section's categories and terms are allocation outputs;
the model phrases allocated units and never authors filler terms of its own.
"""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from typing import Any, Mapping

import yaml

from apps_rg.runtime.sections.competencies_rigor import MIN_ITEMS_PER_CATEGORY

COMPETENCY_TERMS_PER_CATEGORY = MIN_ITEMS_PER_CATEGORY
COMPETENCIES_SLOT_PREFIX = "competencies:skill:"

_DOMAIN_MAP_PATH = Path(__file__).resolve().parents[2] / "config" / "competencies" / "skill_domain_bundle_map.yaml"


def competencies_slot_id(index: int) -> str:
    return f"{COMPETENCIES_SLOT_PREFIX}{index:02d}"


def competency_term_slot_bundles(section_plan: Mapping[str, Any] | None) -> list[str]:
    """Bundle id for each competencies slot, in slot order (bundle-major, 3 slots per bundle)."""
    from apps_rg.runtime.reasoning.competencies_graph_pool import required_competency_bundle_by_family

    plan = dict(section_plan) if isinstance(section_plan, Mapping) else {}
    bundles = list(required_competency_bundle_by_family(plan).values())
    return [bundle_id for bundle_id in bundles for _ in range(COMPETENCY_TERMS_PER_CATEGORY)]


def competencies_term_slot_specs(section_plan: Mapping[str, Any] | None) -> list[dict[str, Any]]:
    return [
        {
            "slot_id": competencies_slot_id(index),
            "section_id": "competencies",
            "metric_required": False,
            "competency_bundle_id": bundle_id,
        }
        for index, bundle_id in enumerate(competency_term_slot_bundles(section_plan), start=1)
    ]


@lru_cache(maxsize=1)
def _domain_map_doc() -> dict[str, Any]:
    return yaml.safe_load(_DOMAIN_MAP_PATH.read_text(encoding="utf-8")) or {}


def _required_signals(doc: Mapping[str, Any], key: str) -> dict[str, frozenset[str]]:
    return {str(name): frozenset(str(s) for s in signals or []) for name, signals in (doc.get(key) or {}).items()}


@lru_cache(maxsize=1)
def _domain_bundle_map() -> tuple[dict[str, frozenset[str]], frozenset[str], dict[str, frozenset[str]]]:
    """(domain_id -> eligible bundles, catch-all domains, domain_id -> required mandate signals)."""
    doc = _domain_map_doc()
    mapping = {
        str(domain): frozenset(str(b) for b in bundles or [])
        for domain, bundles in (doc.get("domain_bundles") or {}).items()
    }
    return mapping, frozenset(str(d) for d in doc.get("catch_all_domains") or []), _required_signals(doc, "domain_required_signals")


@lru_cache(maxsize=1)
def _pillar_required_signals() -> dict[str, frozenset[str]]:
    """pillar -> required mandate signals, for gated capability areas whose skills sit in any domain."""
    return _required_signals(_domain_map_doc(), "pillar_required_signals")


def mandate_signal_families(mandate_route: Mapping[str, Any] | None) -> frozenset[str] | None:
    """Domain signal families detected in the JD ("banking_mrm:8" -> "banking_mrm"); None if unknown."""
    if not isinstance(mandate_route, Mapping) or "detected_domain_signals" not in mandate_route:
        return None
    return frozenset(str(s).split(":", 1)[0].strip() for s in mandate_route.get("detected_domain_signals") or [] if str(s).strip())


@lru_cache(maxsize=1)
def _skill_domains() -> dict[str, str]:
    from apps_rg.fact_inventory.augmented_skills_graph import load_augmented_skills_graph

    return {
        str(row.get("skill_id") or ""): str(row.get("domain_id") or "")
        for row in load_augmented_skills_graph().get("skill_rows") or []
        if isinstance(row, dict) and row.get("skill_id")
    }


@lru_cache(maxsize=1)
def _skill_pillars() -> dict[str, str]:
    from apps_rg.fact_inventory.augmented_skills_graph import load_augmented_skills_graph

    return {
        str(row.get("skill_id") or ""): str(row.get("pillar") or "")
        for row in load_augmented_skills_graph().get("skill_rows") or []
        if isinstance(row, dict) and row.get("skill_id")
    }


@lru_cache(maxsize=1)
def _skill_career_tracks() -> dict[str, str]:
    from apps_rg.fact_inventory.augmented_skills_graph import load_augmented_skills_graph

    return {
        str(row.get("skill_id") or ""): str(row.get("career_track_id") or "")
        for row in load_augmented_skills_graph().get("skill_rows") or []
        if isinstance(row, dict) and row.get("skill_id")
    }


def skill_career_track_id(skill_id: str) -> str:
    """Graph career track of a skill (e.g. TRACK_GENAI_AGENTIC); empty when unknown."""
    return _skill_career_tracks().get(str(skill_id or "").strip(), "")


@lru_cache(maxsize=64)
def _bundle_members_and_roots(bundle_id: str) -> tuple[frozenset[str], frozenset[str]]:
    from apps_rg.runtime.sections.competency_capability_registry import get_bundle_by_id

    record = get_bundle_by_id(bundle_id) or {}
    skills = frozenset(str(s).strip() for s in record.get("graph_skill_node_ids") or [] if str(s).strip())
    roots = frozenset(str(r).strip() for r in record.get("role_episode_bindings") or [] if str(r).strip())
    return skills, roots


def competency_bundle_eligible(
    bundle_id: str,
    *,
    root_id: str,
    skill_id: str,
    skill_text: str = "",
    mandate_signals: frozenset[str] | None = None,
) -> bool:
    """Whether a (root, skill) candidate may fill a term slot of ``bundle_id``.

    Positive evidence: the skill is a bundle member, or its graph ``domain_id`` maps to the
    bundle in ``config/competencies/skill_domain_bundle_map.yaml``; a skill in a catch-all or
    unmapped domain qualifies only through the bundle's role-episode bindings. The existing
    category routing guards then veto placements the
    PA prompt already forbids (InsurTech/EY under partner architecture, actuarial or quant terms
    under AI bundles, cloud strategy or insurer security under engineering leadership, internal
    C03 skills anywhere).
    """
    from apps_rg.runtime.reasoning.competencies_graph_pool import (
        _ACTUARIAL_QUANT_FORBIDDEN_BUNDLES,
        is_actuarial_quant_risk_term,
        is_engineering_leadership_misrouted_cloud_security_term,
        is_forbidden_partner_root_id,
    )
    from apps_rg.runtime.sections.competency_capability_evidence import is_held_internal_competency_skill_id

    sid = str(skill_id or "").strip()
    rid = str(root_id or "").strip()
    if not sid or is_held_internal_competency_skill_id(sid):
        return False
    members, roots = _bundle_members_and_roots(bundle_id)
    domain_map, catch_all, required_signals = _domain_bundle_map()
    domain = _skill_domains().get(sid, "")
    if mandate_signals is not None and domain in required_signals and not (required_signals[domain] & mandate_signals):
        # The JD carries none of the mandate domains this skill's domain belongs to.
        return False
    pillar_required = _pillar_required_signals().get(_skill_pillars().get(sid, ""))
    if mandate_signals is not None and pillar_required is not None and not (pillar_required & mandate_signals):
        # Same gate for a gated capability pillar whose skill sits in a catch-all domain.
        return False
    if sid in members:
        positive = True
    elif domain in domain_map:
        positive = bundle_id in domain_map[domain]
    else:
        # Catch-all or unmapped domain: only the bundle's own role-episode bindings qualify.
        positive = (not domain or domain in catch_all) and rid in roots
    if not positive:
        return False
    term = {"text": skill_text, "source_skill_ids": [sid]}
    assignment = {"skill_id": sid, "root_id": rid}
    if bundle_id in {"ccb_partner_applied_ai_architecture", "ccb_partnerships_ecosystem_execution"} and is_forbidden_partner_root_id(rid):
        return False
    if bundle_id in _ACTUARIAL_QUANT_FORBIDDEN_BUNDLES and is_actuarial_quant_risk_term(term, assignment):
        return False
    if bundle_id == "ccb_engineering_leadership" and is_engineering_leadership_misrouted_cloud_security_term(term, assignment)[0]:
        return False
    return True


# Words that name a category's form or field rather than the mechanism a term describes; two terms
# sharing only these are not restatements of one another.
_GENERIC_TERM_WORDS = frozenset(
    {
        "agent", "agentic", "agents", "architecture", "based", "control", "controls", "delivery", "design",
        "engineering", "enterprise", "governance", "governed", "leadership", "management", "model", "models",
        "operating", "platform", "platforms", "production", "regulated", "scale", "strategy", "system", "systems",
        "with", "workflow", "workflows", "across", "from", "into", "through",
    }
)


def _mechanism_stems(label: str) -> frozenset[str]:
    import re

    words = re.findall(r"[a-z0-9]+", str(label or "").lower())
    return frozenset(
        w[:-1] if len(w) > 4 and w.endswith("s") else w
        for w in words
        if len(w) >= 4 and w not in _GENERIC_TERM_WORDS
    )


@lru_cache(maxsize=1)
def _skill_capabilities() -> dict[str, str]:
    from apps_rg.fact_inventory.augmented_skills_graph import load_augmented_skills_graph

    return {
        str(row.get("skill_id") or ""): str(row.get("capability") or row.get("subpillar") or "")
        for row in load_augmented_skills_graph().get("skill_rows") or []
        if isinstance(row, dict) and row.get("skill_id")
    }


def competency_row_mechanism_label(row: Mapping[str, Any]) -> str:
    """The wording a competencies candidate row states: its label, its skill text's first clause, or graph capability."""
    skill_id = str(row.get("skill_id") or "").strip()
    for text in (
        str(row.get("skill_label") or ""),
        str(row.get("skill_text") or "").split("|", 1)[0],
        _skill_capabilities().get(skill_id, ""),
    ):
        if text.strip():
            return text.strip()
    return skill_id.removeprefix("skill_")


def competency_terms_restate_one_mechanism(labels: list[str]) -> bool:
    """Whether a full category's terms (3+) all chain together through shared mechanism words.

    "Human override and escalation paths" / "Confidence based escalation" / "Human review freeze
    and resume" link through 'escalation' and 'human' into one cluster: the category spends every
    slot on one narrow mechanism. Terms linked only by generic field words do not count.
    """
    stems = [_mechanism_stems(label) for label in labels]
    if len(stems) < COMPETENCY_TERMS_PER_CATEGORY or not all(stems):
        return False
    reached, frontier = {0}, [0]
    while frontier:
        i = frontier.pop()
        for j in range(len(stems)):
            if j not in reached and stems[i] & stems[j]:
                reached.add(j)
                frontier.append(j)
    return len(reached) == len(stems)


def allocated_competency_term_table(
    allocation_rows: list[Mapping[str, Any]],
    bundle_order: list[str] | None = None,
) -> str:
    """Prompt table for allocated-only competencies: one block per bundle, one row per term.

    Each row carries the exact unit, skill and fact ids plus the skill's own graph wording, the
    only vocabulary the phrase may draw on. The table overrides any free placement guidance.
    """
    by_bundle: dict[str, list[Mapping[str, Any]]] = {}
    for row in allocation_rows:
        if isinstance(row, Mapping) and str(row.get("competency_bundle_id") or "").strip():
            by_bundle.setdefault(str(row["competency_bundle_id"]).strip(), []).append(row)
    order = [b for b in (bundle_order or []) if b in by_bundle] + sorted(b for b in by_bundle if b not in (bundle_order or []))
    total = sum(len(rows) for rows in by_bundle.values())
    lines = [
        f"ALLOCATED_TERM_TABLE (the competencies section is EXACTLY these {total} terms in {len(order)} categories; "
        "this table overrides any placement guidance above). For each competency_bundle_id below emit ONE category "
        "containing exactly its rows. Phrase each row as one 3-7 word executive capability noun phrase built ONLY "
        "from that row's skill wording and its cited fact; do not add scope, scale, tools or domains the wording "
        "does not state; you may drop an industry or client qualifier the wording carries (e.g. 'for regulated "
        "financial services clients') when JD_TEXT does not name that industry; render internal state, rule or "
        "component names (ALL-CAPS states, CamelCase names, 'X is never Y' rules) as the plain capability they "
        "deliver, never as a quoted rule or slogan; "
        "vary wording so no non-stopword repeats more than 3 times across the section; never add "
        "a term that is not a row below and never move a row to another category:",
    ]
    for bundle_id in order:
        lines.append(f"  competency_bundle_id={bundle_id}:")
        for row in sorted(by_bundle[bundle_id], key=lambda r: str(r.get("claim_unit_id") or "")):
            wording = " ".join(str(row.get("skill_text") or row.get("skill_label") or "").split())[:240]
            lines.append(
                f'    - allocation_claim_unit_id="{row.get("claim_unit_id")}", '
                f'source_skill_ids=["{row.get("skill_id")}"], source_fact_id="{row.get("fact_id")}", '
                f'skill wording: "{wording}"'
            )
    return "\n".join(lines)


__all__ = [
    "competency_row_mechanism_label",
    "competency_terms_restate_one_mechanism",
    "allocated_competency_term_table",
    "COMPETENCIES_SLOT_PREFIX",
    "COMPETENCY_TERMS_PER_CATEGORY",
    "competencies_slot_id",
    "competencies_term_slot_specs",
    "competency_bundle_eligible",
    "competency_term_slot_bundles",
    "mandate_signal_families",
]
