"""Competencies term slots: every visible competency term is an allocated graph unit.

The whole-resume allocator assigns one slot per visible term, grouped by the role-adaptive
required competency bundles (``MIN_ITEMS_PER_CATEGORY`` slots per bundle; for an executive-level role
the seniority layout may leave some unfilled, see COMPETENCIES_SENIORITY_LAYOUT_EXECUTIVE). A slot accepts only
skills eligible for its bundle, so the section's categories and terms are allocation outputs;
the model phrases allocated units and never authors filler terms of its own.
"""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from typing import Any, Collection, Mapping

import yaml

from apps_rg.runtime.contracts.prompt_validator_vocab_ssot import (
    COMPETENCIES_TERM_MAX_WORDS,
    COMPETENCIES_TERM_MIN_WORDS,
    competencies_shape_rule,
    COMPETENCY_MAX_CONTENT_WORD_REPEAT,
    COMPETENCY_ECHO_RULE,
    COMPETENCY_INTERNAL_NAME_RULE,
    COMPETENCY_PLAIN_TERM_RULE,
    COMPETENCY_SIBLING_PHRASE_RULE,
    COMPETENCY_TERM_EVIDENCE_RULE,
    competency_term_repeats_heading,
    competency_signature_term_rule,
)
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


# Skills seniority layout. For a role at executive level (mandate_routing_engine.resolve_role_level:
# the role title names an executive rank) the Skills section shows executive capabilities. A
# category then holds at most COMPETENCY_HANDS_ON_TERMS_PER_EXECUTIVE_CATEGORY term whose skill the
# operator confirmed as hands-on, as proof of technical depth; its other slots go to the category's
# confirmed executive skills. A category with fewer executive skills than slots shrinks to those
# skills plus the one hands-on term rather than filling with more hands-on terms (the solver drops
# the slots it cannot fill; see allocation.solver COMPETENCIES_SENIORITY_LAYOUT_POLICY), but never
# below its category term floor (competency_category_term_floor_for_bundle): the fewest terms the
# competencies X2 accepts under the category's governed label. A category whose pool cannot reach
# that floor with one hands-on term is dropped whole. Untagged skills are neither capped nor
# preferred, and the layout does nothing when the pool carries no confirmed tag, so a graph without
# confirmed tags allocates exactly as before.
COMPETENCIES_SENIORITY_LAYOUT_EXECUTIVE = "executive_capabilities_one_hands_on_term_per_category_v1"
COMPETENCY_HANDS_ON_TERMS_PER_EXECUTIVE_CATEGORY = 1
# Slot-spec key: the category term floor a layout slot's category keeps (see above).
COMPETENCY_CATEGORY_TERM_FLOOR_KEY = "competency_category_term_floor"


def competencies_seniority_layout(mandate_route: Mapping[str, Any] | None) -> str:
    """The Skills seniority layout the mandate route's role level asks for ("" when none)."""
    from apps_rg.runtime.c0.mandate_routing_engine import ROLE_LEVEL_EXECUTIVE

    if not isinstance(mandate_route, Mapping):
        return ""
    level = str(mandate_route.get("role_level") or "").strip()
    return COMPETENCIES_SENIORITY_LAYOUT_EXECUTIVE if level == ROLE_LEVEL_EXECUTIVE else ""


def competency_category_term_floor_for_bundle(bundle_id: str, planned_terms: int) -> int:
    """Fewest terms the bundle's Skills category may show, at most its planned terms.

    The category carries its bundle's governed label (competency_capability_evidence
    .visible_graph_surface_taxonomy_for_bundle), and the competencies X2 holds that label to
    competencies_quality_x2.competency_category_term_floor: a generic taxonomy label such as
    "Technology Strategy & Innovation" needs GENERIC_CATEGORY_MIN_GRAPH_TERMS graph-backed terms
    (every allocated term is graph-backed), any other label one term.
    """
    from apps_rg.runtime.sections.competency_capability_evidence import (
        visible_graph_surface_taxonomy_for_bundle,
    )
    from apps_rg.runtime.validators.competencies_quality_x2 import competency_category_term_floor

    _taxonomy_id, label = visible_graph_surface_taxonomy_for_bundle(str(bundle_id or ""))
    return max(0, min(int(planned_terms), competency_category_term_floor(label)))


def competencies_allocation_category_floor_shortfalls(assignments: Any) -> list[dict[str, Any]]:
    """Allocated Skills categories holding fewer terms than the X2 floor of their governed label.

    In allocated-only mode a category shows exactly its allocated units, all graph-backed, so a
    category listed here fails x2_competencies_generic_category_blocked_without_graph whatever the
    writer phrases. The solver no longer plans one (allocation.solver
    COMPETENCIES_SENIORITY_LAYOUT_POLICY); a patch round refuses an allocation frozen before that rule,
    since it re-dispatches against the same allocation (orchestration.patch_run).
    """
    from apps_rg.runtime.sections.competency_capability_evidence import (
        visible_graph_surface_taxonomy_for_bundle,
    )
    from apps_rg.runtime.validators.competencies_quality_x2 import competency_category_term_floor

    counts: dict[str, int] = {}
    for row in assignments or ():
        if not isinstance(row, Mapping) or str(row.get("section_id") or "") != "competencies":
            continue
        bundle_id = str(row.get("competency_bundle_id") or "").strip()
        if bundle_id:
            counts[bundle_id] = counts.get(bundle_id, 0) + 1
    shortfalls: list[dict[str, Any]] = []
    for bundle_id in sorted(counts):
        _taxonomy_id, label = visible_graph_surface_taxonomy_for_bundle(bundle_id)
        floor = competency_category_term_floor(label)
        if counts[bundle_id] < floor:
            shortfalls.append(
                {"competency_bundle_id": bundle_id, "category_label": label, "terms": counts[bundle_id], "term_floor": floor}
            )
    return shortfalls


def competencies_term_slot_specs(
    section_plan: Mapping[str, Any] | None,
    mandate_route: Mapping[str, Any] | None = None,
) -> list[dict[str, Any]]:
    """One slot per visible Skills term, bundle-major; the route (or the plan's own) sets the layout.

    Under the seniority layout each slot also carries its category's term floor
    (COMPETENCY_CATEGORY_TERM_FLOOR_KEY), the fewest terms the solver may shrink the category to.
    """
    route = mandate_route
    if route is None and isinstance(section_plan, Mapping):
        route = section_plan.get("mandate_route")
    layout = competencies_seniority_layout(route if isinstance(route, Mapping) else None)
    bundles = competency_term_slot_bundles(section_plan)
    floors: dict[str, int] = {}
    if layout:
        planned: dict[str, int] = {}
        for bundle_id in bundles:
            planned[bundle_id] = planned.get(bundle_id, 0) + 1
        floors = {bundle_id: competency_category_term_floor_for_bundle(bundle_id, n) for bundle_id, n in planned.items()}
    return [
        {
            "slot_id": competencies_slot_id(index),
            "section_id": "competencies",
            "metric_required": False,
            "competency_bundle_id": bundle_id,
            **(
                {"competency_seniority_layout": layout, COMPETENCY_CATEGORY_TERM_FLOOR_KEY: floors[bundle_id]}
                if layout
                else {}
            ),
        }
        for index, bundle_id in enumerate(bundles, start=1)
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


@lru_cache(maxsize=1)
def _skill_engagement_counts() -> dict[str, int]:
    from apps_rg.runtime.sections.role_episode_bundle_registry import (
        ROLE_EPISODE_BUNDLE_DIR,
        get_all_role_episode_bundles,
    )

    counts: dict[str, int] = {}
    for path in sorted(ROLE_EPISODE_BUNDLE_DIR.glob("*_role_episode_bundles.json")):
        for bundle in get_all_role_episode_bundles(path):
            if not str(bundle.get("activation_status") or "").upper().startswith("ACTIVE"):
                continue
            for sid in {str(s).strip() for s in bundle.get("graph_skill_node_ids") or () if str(s).strip()}:
                counts[sid] = counts.get(sid, 0) + 1
    return counts


def skill_engagement_count(skill_id: str) -> int:
    """How many active role episodes exercise the skill (the graph's ``engagement_exercises_skill``
    edges come from the same bundle lists). A capability exercised across several engagements sits
    higher than a mechanism one engagement built."""
    return _skill_engagement_counts().get(str(skill_id or "").strip(), 0)


# A competencies candidate row whose skill has an operator-confirmed seniority tier carries the tier
# under this key ("executive" or "hands_on"; see fact_inventory.skills_graph.graph_builder
# .confirmed_skill_seniority). An untagged skill's row carries no key, so with no confirmed tags the
# rows, and the solver's picks, are the ones it produced before tags existed. Proposed tiers awaiting
# review are never read here.
COMPETENCY_SKILL_SENIORITY_KEY = "skill_seniority_tier"


@lru_cache(maxsize=1)
def _confirmed_skill_seniority_tiers() -> dict[str, str]:
    from apps_rg.fact_inventory.augmented_skills_graph import load_augmented_skills_graph
    from apps_rg.fact_inventory.skills_graph.graph_builder import confirmed_skill_seniority_tier
    from apps_rg.fact_inventory.skills_graph.promotions import build_skill_rows_by_id

    tiers: dict[str, str] = {}
    for skill_id, row in build_skill_rows_by_id(load_augmented_skills_graph()).items():
        tier = confirmed_skill_seniority_tier(row)
        if tier:
            tiers[str(skill_id)] = tier
    return tiers


def confirmed_skill_seniority_tier_for(skill_id: str) -> str:
    """Operator-confirmed seniority tier of a skill ("executive" or "hands_on"); empty when untagged."""
    return _confirmed_skill_seniority_tiers().get(str(skill_id or "").strip(), "")


@lru_cache(maxsize=64)
def _bundle_members_and_roots(bundle_id: str) -> tuple[frozenset[str], frozenset[str]]:
    from apps_rg.runtime.sections.competency_capability_registry import get_bundle_by_id

    record = get_bundle_by_id(bundle_id) or {}
    skills = frozenset(str(s).strip() for s in record.get("graph_skill_node_ids") or [] if str(s).strip())
    roots = frozenset(str(r).strip() for r in record.get("role_episode_bindings") or [] if str(r).strip())
    return skills, roots


def competency_skill_home_bundle(skill_id: str) -> str:
    """The category a skill belongs to first when its domain maps to several; "" when none is declared."""
    doc = _domain_map_doc()
    sid = str(skill_id or "").strip()
    home = (doc.get("skill_home_bundle") or {}).get(sid)
    return str(home or (doc.get("domain_home_bundle") or {}).get(_skill_domains().get(sid, "")) or "")


def competency_bundle_fit(bundle_id: str, skill_id: str, section_bundle_ids: Collection[str] = ()) -> int:
    """0 when a skill belongs to ``bundle_id`` itself (a member, or its domain maps there); 1 when
    it can fill the bundle only through the bundle's role-episode bindings (catch-all route), or
    when its declared home category is another one of ``section_bundle_ids``.

    A skill admitted only through a bound root belongs to another field (data cataloging reaching
    a cloud category through a cloud root), so it ranks after the bundle's own skills. So does a
    skill whose home category the section shows: a reuse or commercialization term filed under
    engineering leadership beside a productization category makes the two categories overlap."""
    sid = str(skill_id or "").strip()
    home = competency_skill_home_bundle(sid)
    if home and home != bundle_id and home in section_bundle_ids:
        return 1
    members, _roots = _bundle_members_and_roots(bundle_id)
    if sid in members:
        return 0
    domain_map, _catch_all, _required = _domain_bundle_map()
    domain = _skill_domains().get(sid, "")
    return 0 if domain in domain_map and bundle_id in domain_map[domain] else 1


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


# A word of a skill's wording names a theme (a mechanism) when at most this share of the graph's
# skills use it; a word many skills use names a field. On the graph's 246 skill rows the cut is 8:
# "escalation" (4 skills), "hitl" (2), "lineage" (5), "retrieval" (6) are themes; "data" (33),
# "runtime" (19), "risk" (18), "cloud" (25) are fields.
COMPETENCY_THEME_WORD_MAX_SKILL_SHARE = 0.03
COMPETENCY_THEME_WORD_MIN_SKILLS = 3


def _graph_skill_wording(row: Mapping[str, Any]) -> str:
    """A graph skill row's wording as a competencies candidate carries it: capability, phrases, snippets."""
    parts = [str(row.get("capability") or row.get("subpillar") or "")]
    parts.extend(str(p) for p in row.get("allowed_phrases") or () if str(p).strip())
    parts.extend(str(p) for p in row.get("source_snippets") or () if str(p).strip())
    return " | ".join(p for p in parts if p.strip())


@lru_cache(maxsize=1)
def _theme_word_limit_and_counts() -> tuple[int, dict[str, int]]:
    from math import ceil

    from apps_rg.fact_inventory.augmented_skills_graph import load_augmented_skills_graph

    rows = [r for r in load_augmented_skills_graph().get("skill_rows") or [] if isinstance(r, dict) and r.get("skill_id")]
    counts: dict[str, int] = {}
    for row in rows:
        for stem in _mechanism_stems(_graph_skill_wording(row)):
            counts[stem] = counts.get(stem, 0) + 1
    limit = max(COMPETENCY_THEME_WORD_MIN_SKILLS, ceil(COMPETENCY_THEME_WORD_MAX_SKILL_SHARE * len(rows)))
    return limit, counts


def competency_row_theme_words(row: Mapping[str, Any]) -> frozenset[str]:
    """Theme words of the skill wording a competencies row shows its writer.

    The writer phrases a term from that wording, so two terms whose wording shares a theme word tend
    to state the same theme ("risk-weighted routing with human review escalation", "confidence-based
    escalation"). Generic field words and words many graph skills use are not themes.
    """
    limit, counts = _theme_word_limit_and_counts()
    wording = competency_unit_skill_wording(row) or competency_row_mechanism_label(row)
    return frozenset(stem for stem in _mechanism_stems(wording) if counts.get(stem, 0) <= limit)


# Two Skills terms say the same thing when their skills' own evidence wording (``competency_meaning_texts``)
# has a BGE-M3 dense cosine of at least this floor. The theme cap above cannot see such a pair: the
# terms cite different facts and share only field words (runs ea8f794a4f80 and 53623f556818:
# "Automated release pipelines with code scanning" next to "DevSecOps security scanning within
# development pipelines", flagged by the judge both times). A theme may carry two terms because they
# state two mechanisms of it; two terms that mean the same thing are one term said twice, so the
# solver keeps one term per close-meaning pair (``solver.COMPETENCIES_MAX_TERMS_PER_MEANING``).
#
# The comparison reads only wording that reaches the page and belongs to the skill: the row's skill
# wording (``skill_text``: the capability label, allowed phrases and verified evidence snippets the
# writer table shows), less every segment that another skill of the pool opens the same way. Those
# segments are graph boilerplate ("<role> role episode skill: <label>.", "Archive-verified capability
# backed by <fact ids>.") or one evidence sentence several skills cite, and they say where evidence
# came from, not what the skill means. Graph descriptions are not read (many only name
# the skill, as the IBM pair's do), and neither is the row's role-episode claim: every skill of one role
# episode shows the same claim, so it would make any two of them look alike (median 0.895 for
# same-episode rows).
#
# Calibration on all 216 externally eligible graph skills as one pool (23,220 pairs; median 0.423,
# p95 0.553, p99 0.620, p99.9 0.721): eight pairs reach the floor, each two skills whose evidence
# states one capability (joint solution development twice, exotic options ~ multi-Greek hedging of
# exotic options, sandboxed execution ~ tool sandbox egress controls, capital modeling ~ derivatives
# pricing "and capital modeling", two reference-architecture skills, two hyperscaler co-sell skills,
# release pipelines ~ DevSecOps pipeline security 0.7735, agentic platform productization ~ reusable
# agentic platform architecture 0.7720). The closest pair below is 0.7658 (InsurTech IT enablement ~
# legacy cloud modernization). No pair whose skills both carry template wording reaches the floor
# (highest 0.7264). The margins are narrow (+0.0035 to the release pair, -0.0042 to the next pair),
# so a wording change in the graph can move a pair across; in the 69-skill pool of the three runs the
# release pair is the only picked pair at the floor and the next picked pair is 0.7403.
COMPETENCY_MEANING_SIMILARITY_FLOOR = 0.77
COMPETENCY_MEANING_SIMILARITY = "bge_m3_dense_cosine_vs_skill_own_evidence_wording"
COMPETENCY_MEANING_SHARED_OPENING_WORDS = 4
COMPETENCY_MEANING_NEIGHBORS_KEY = "competency_meaning_neighbor_skill_ids"
COMPETENCY_MEANING_SCHEMA_VERSION = "competencies_meaning_neighbors_v2"

_MEANING_SEGMENT_SEPARATOR = " | "


def _meaning_segment_opening(segment: str) -> str:
    import re

    return " ".join(re.findall(r"[a-z0-9]+", segment.lower())[:COMPETENCY_MEANING_SHARED_OPENING_WORDS])


def competency_meaning_texts(skill_texts: Mapping[str, str]) -> tuple[dict[str, str], int]:
    """Each skill's own evidence wording, the text two Skills terms are compared on.

    ``skill_texts`` maps the pool's skill ids to their row ``skill_text`` (segments joined by
    " | ": the capability label first, then allowed phrases and verified evidence snippets). The
    label always stays; any later segment whose first ``COMPETENCY_MEANING_SHARED_OPENING_WORDS``
    words another skill's later segment also opens with is left out, since text several skills
    carry tells nothing about what one of them means. Returns the texts (skills with no wording are
    left out) and how many segments were left out.
    """
    segments = {
        str(skill): [part.strip() for part in str(text or "").split(_MEANING_SEGMENT_SEPARATOR) if part.strip()]
        for skill, text in skill_texts.items()
    }
    owners: dict[str, set[str]] = {}
    for skill, parts in segments.items():
        for part in parts[1:]:
            owners.setdefault(_meaning_segment_opening(part), set()).add(skill)
    texts: dict[str, str] = {}
    dropped = 0
    for skill in sorted(segments):
        parts = segments[skill]
        if not parts:
            continue
        kept = [part for part in parts[1:] if len(owners[_meaning_segment_opening(part)]) < 2]
        dropped += len(parts) - 1 - len(kept)
        texts[skill] = _MEANING_SEGMENT_SEPARATOR.join([parts[0], *kept])
    return texts, dropped


def competency_meaning_neighbors(
    skill_vectors: Mapping[str, Any],
    *,
    floor: float = COMPETENCY_MEANING_SIMILARITY_FLOOR,
) -> tuple[dict[str, tuple[str, ...]], list[dict[str, Any]]]:
    """For each skill, the other skills whose wording means the same thing, and every such pair.

    ``skill_vectors`` maps skill ids to dense vectors of their own wording. Cosines are rounded to 6
    decimals before the comparison and skills are taken in id order, so the result does not depend on
    the order the vectors arrive in. Returns ``(neighbors, pairs)``: every skill of the input maps to
    a sorted tuple (empty when nothing is close); pairs are ``{"skill_ids": [a, b], "similarity": s}``
    sorted by similarity, then ids.
    """
    import numpy as np

    skills = sorted(str(skill) for skill in skill_vectors)
    neighbors: dict[str, list[str]] = {skill: [] for skill in skills}
    pairs: list[dict[str, Any]] = []
    if len(skills) > 1:
        matrix = np.array([[float(v) for v in skill_vectors[skill]] for skill in skills], dtype=np.float64)
        norms = np.linalg.norm(matrix, axis=1, keepdims=True)
        matrix = np.divide(matrix, norms, out=np.zeros_like(matrix), where=norms > 0.0)
        sims = matrix @ matrix.T
        for i, left in enumerate(skills):
            for j in range(i + 1, len(skills)):
                similarity = round(float(sims[i, j]), 6)
                if similarity >= float(floor):
                    right = skills[j]
                    neighbors[left].append(right)
                    neighbors[right].append(left)
                    pairs.append({"skill_ids": [left, right], "similarity": similarity})
    pairs.sort(key=lambda pair: (-pair["similarity"], pair["skill_ids"]))
    return {skill: tuple(sorted(close)) for skill, close in neighbors.items()}, pairs


def annotate_competency_meaning_neighbors(
    candidate_sets: Mapping[str, Any],
    slot_sections: Mapping[str, str],
    neighbors: Mapping[str, tuple[str, ...]],
) -> dict[str, list[dict[str, Any]]]:
    """Copy each skill's close-meaning skills onto every competencies candidate row.

    Every competencies row gets ``COMPETENCY_MEANING_NEIGHBORS_KEY`` (empty when its skill has no
    close neighbor or no wording), so the solver can tell an annotated pool from one the model never
    scored. Other sections are returned unchanged.
    """
    out: dict[str, list[dict[str, Any]]] = {}
    for slot_id, rows in candidate_sets.items():
        if slot_sections.get(slot_id) != "competencies":
            out[slot_id] = [dict(row) for row in rows]
            continue
        out[slot_id] = [
            {**dict(row), COMPETENCY_MEANING_NEIGHBORS_KEY: list(neighbors.get(str(row.get("skill_id") or ""), ()))}
            for row in rows
        ]
    return out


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


def competency_unit_skill_wording(row: Mapping[str, Any], detail_ownership: Mapping[str, Any] | None = None) -> str:
    """The allocated skill's own graph wording, as the writer table and rewrite prompts show it.

    With the competencies slice's ``detail_ownership`` payload, the details another section owns
    are left out before the wording is cut to length (``competencies_writer_text``).
    """
    from apps_rg.runtime.c0.allocation.detail_ownership import competencies_writer_text

    return competencies_writer_text(str(row.get("skill_text") or row.get("skill_label") or ""), detail_ownership)[:240]


def competency_unit_writer_evidence(
    row: Mapping[str, Any],
    evidence_text_by_id: Mapping[str, str] | None,
    detail_ownership: Mapping[str, Any] | None = None,
) -> str:
    """The verified evidence the writer is shown for one unit, without another section's details.

    ``competency_unit_evidence_text`` decides whether the gate holds the row's evidence; the shown
    text only drops words from it, so it stays inside what the grounding gate scores.
    """
    from apps_rg.runtime.c0.allocation.detail_ownership import competencies_writer_text
    from apps_rg.runtime.validators.competencies_x2 import competency_unit_evidence_text

    if not evidence_text_by_id:
        return ""
    return competencies_writer_text(competency_unit_evidence_text(row, evidence_text_by_id), detail_ownership)


def competency_signature_term_cap() -> int:
    """How many terms may name one rare signature term: the cap ``x2_overlap_engine`` enforces."""
    from apps_rg.runtime.quality.overlap_engine import max_signature_term_uses

    return max_signature_term_uses()


def competency_signature_terms_in(texts: list[str]) -> list[str]:
    """Rare signature terms the overlap engine counts in any of ``texts`` (sorted, de-duplicated)."""
    from apps_rg.runtime.quality.overlap_engine import default_signature_terms

    found: set[str] = set()
    for text in texts:
        if str(text or "").strip():
            found.update(default_signature_terms(str(text)))
    return sorted(found)


def allocated_competency_term_table(
    allocation_rows: list[Mapping[str, Any]],
    bundle_order: list[str] | None = None,
    evidence_text_by_id: Mapping[str, str] | None = None,
    detail_ownership: Mapping[str, Any] | None = None,
    category_headers: Mapping[str, str] | None = None,
    category_labels: Mapping[str, str] | None = None,
) -> str:
    """Prompt table for allocated-only competencies: one block per bundle, one row per term.

    Each row carries the exact unit, skill and fact ids, the skill's own graph wording and, when
    ``evidence_text_by_id`` (``competencies_cited_evidence_text_by_id``) is given, the row's verified
    root-claim text. Evidence renders only when ``competency_unit_evidence_text`` finds it inside the
    grounding gate's own evidence for that row's skill and fact ids, so the table never shows text
    the gate would not score (fail closed). With the slice's ``detail_ownership`` payload, both
    texts leave out every figure, count, zero outcome and team growth another section owns, so a
    term cannot echo another section's detail. Sibling rows often show the same evidence, so the
    header states the sibling-phrase rule (``COMPETENCY_SIBLING_PHRASE_RULE``, X2 gate
    ``x2_competencies_no_shared_qualifying_phrase``) and the overlap gate's one-rare-signature-term
    rule with the overlap policy's cap and names the signature terms the overlap engine finds in the rows. The table overrides any free
    placement guidance. The table states the one Skills shape rule (``competencies_shape_rule``) and,
    with ``category_labels`` (the bundle's governed taxonomy label) and ``category_headers``
    (``allocated_competency_category_headers``), the label and header each bundle's category carries,
    so no other prompt line restates counts or offers a label. A row whose skill name repeats a
    printed heading (``COMPETENCY_ECHO_RULE``) says so.
    """
    by_bundle: dict[str, list[Mapping[str, Any]]] = {}
    for row in allocation_rows:
        if isinstance(row, Mapping) and str(row.get("competency_bundle_id") or "").strip():
            by_bundle.setdefault(str(row["competency_bundle_id"]).strip(), []).append(row)
    order = [b for b in (bundle_order or []) if b in by_bundle] + sorted(b for b in by_bundle if b not in (bundle_order or []))
    evidence_by_uid = {
        str(row.get("claim_unit_id") or ""): competency_unit_writer_evidence(row, evidence_text_by_id, detail_ownership)
        for rows in by_bundle.values()
        for row in rows
    }
    signature_terms = competency_signature_terms_in(
        [competency_unit_skill_wording(row, detail_ownership) for rows in by_bundle.values() for row in rows]
        + [text for text in evidence_by_uid.values() if text]
    )
    signature_rule = competency_signature_term_rule(competency_signature_term_cap())
    if signature_terms:
        signature_rule += " (rare signature terms in these rows: " + ", ".join(signature_terms[:12]) + ")"
    # The executive seniority layout can plan a category with fewer than MIN_ITEMS_PER_CATEGORY terms;
    # such a category is complete as planned (the X2 floor follows the plan, competency_category_min_items).
    shape_rule = competencies_shape_rule({bundle_id: len(by_bundle[bundle_id]) for bundle_id in order})
    header_rule = (
        ' Set each category\'s "category_label" and "resume_display_label" to the values shown for its '
        'competency_bundle_id (its allocated skills back every area the header names); where no '
        'resume_display_label is shown, omit it.'
        if category_headers is not None or category_labels is not None
        else ""
    )
    lines = [
        f"ALLOCATED_TERM_TABLE (the competencies section is {shape_rule}; this table overrides any placement guidance "
        f"above).{header_rule} Phrase each row from its own wording: {COMPETENCY_TERM_EVIDENCE_RULE}. Where a row shows verified evidence, "
        "prefer the evidence's resume-level wording over the skill's internal component names; do not add scope, "
        "scale, tools or domains the wording does not state; you may drop an industry or client qualifier the "
        "wording carries (e.g. 'for regulated financial services clients') when JD_TEXT does not name that "
        f"industry; {COMPETENCY_PLAIN_TERM_RULE}; {COMPETENCY_INTERNAL_NAME_RULE}; {COMPETENCY_SIBLING_PHRASE_RULE}; {COMPETENCY_ECHO_RULE}; "
        f"vary wording so no non-stopword repeats more than {COMPETENCY_MAX_CONTENT_WORD_REPEAT} times across the "
        f"section; {signature_rule}; never add a term that is not a row below and never move a row to another "
        "category:",
    ]
    labels = {b: str((category_labels or {}).get(b) or "").strip() for b in order}
    headers = {b: str((category_headers or {}).get(b) or "").strip() for b in order}
    printed = [h for h in (headers[b] or labels[b] for b in order) if h]
    for bundle_id in order:
        label = labels[bundle_id]
        header = headers[bundle_id]
        notes = [f'category_label: "{label}"'] if label else []
        if header:
            notes.append(f'resume_display_label: "{header}"')
        header_note = f" ({', '.join(notes)})" if notes else ""
        lines.append(f"  competency_bundle_id={bundle_id}{header_note}:")
        for row in sorted(by_bundle[bundle_id], key=lambda r: str(r.get("claim_unit_id") or "")):
            evidence = evidence_by_uid.get(str(row.get("claim_unit_id") or ""), "")
            wording = competency_unit_skill_wording(row, detail_ownership)
            skill_name = wording.split(" | ")[0]
            echoed = next((h for h in printed if competency_term_repeats_heading(skill_name, h)), "")
            lines.append(
                f'    - allocation_claim_unit_id="{row.get("claim_unit_id")}", '
                f'source_skill_ids=["{row.get("skill_id")}"], source_fact_id="{row.get("fact_id")}", '
                f'skill wording: "{wording}"'
                + (f', verified evidence: "{evidence}"' if evidence else "")
                + (
                    f' (its name "{skill_name}" repeats the heading "{echoed}": do not use the name, write what the '
                    "rest of this row adds)"
                    if echoed
                    else ""
                )
            )
    return "\n".join(lines)


# --- Bounded Skills rewrite -------------------------------------------------------------------
# The pre-judge X2 rewrite and the judge-guided voice repair reword only the allocated units that
# fail (every unit when a failure is section-level); every other unit is frozen verbatim. Placement
# and membership are rebuilt from the allocation itself, the model returns reworded text per unit
# id, and the section is composed from frozen units plus returned text, so ids, categories and the
# allocation contract cannot drift (no regex edit of model prose anywhere on this path).

COMPETENCY_UNIT_REWRITE_SCHEMA = "competencies_unit_rewrite_request_v1"
COMPETENCY_MISSING_UNIT_REASON = "x2_competencies_all_terms_allocated: the section has no term for this allocated unit"
_MAX_REASONS_PER_UNIT = 6


def _unit_id(raw_t: Any) -> str:
    return str(raw_t.get("allocation_claim_unit_id") or "").strip() if isinstance(raw_t, Mapping) else ""


def _term_text(raw_t: Any) -> str:
    from apps_rg.runtime.sections.competencies_term_phrase import term_phrase

    return term_phrase(raw_t)


def competency_missing_allocation_units(
    competencies: list[dict[str, Any]],
    allocation_rows: list[Mapping[str, Any]],
) -> list[str]:
    """Bundle-bound allocation units that have no term in the section, in unit-id order."""
    present = {_unit_id(t) for c in competencies or [] if isinstance(c, dict) for t in c.get("terms") or []}
    return [
        str(u["allocation_claim_unit_id"])
        for u in _allocated_units(allocation_rows)
        if str(u["allocation_claim_unit_id"]) not in present
    ]


def competency_units_named_in_text(
    competencies: list[dict[str, Any]],
    texts: list[Any],
) -> dict[str, list[str]]:
    """Allocated units whose current wording a judge finding quotes, with the findings that quote it.

    Matching is case- and punctuation-insensitive containment of the whole term on word
    boundaries; judges quote terms verbatim inside their findings.
    """

    def _norm(value: Any) -> str:
        return " ".join("".join(ch if ch.isalnum() else " " for ch in str(value or "").lower()).split())

    normed = [(str(t), f" {_norm(t)} ") for t in texts or [] if _norm(t)]
    named: dict[str, list[str]] = {}
    for cat in competencies or []:
        if not isinstance(cat, dict):
            continue
        for raw_t in cat.get("terms") or []:
            uid = _unit_id(raw_t)
            phrase = _norm(_term_text(raw_t))
            if not uid or len(phrase.split()) < 2:
                continue
            hits = [orig[:280] for orig, low in normed if f" {phrase} " in low]
            if hits:
                named.setdefault(uid, []).extend(hits[:2])
    return named


def competency_judge_repair_reasons(
    competencies: list[dict[str, Any]],
    judge_rows: list[Mapping[str, Any]],
    *,
    findings: list[str],
    role_needs: list[Mapping[str, Any]],
) -> dict[str, list[str]]:
    """The allocated units a judge-driven rewrite may reword, in section order, each with its reasons.

    A unit opens when a failing judge quotes it. A finding that quotes no term (a missing need, a check that
    scores the whole section) opens exactly one unit, so no judge verdict ever sends the whole section back.
    """
    from apps_rg.runtime.contracts.prompt_validator_vocab_ssot import judge_quoted_failure_spans
    from apps_rg.runtime.quality.flagged_unit_repair import RepairUnit, repair_scope

    units = [
        RepairUnit(_unit_id(t), _term_text(t), tuple(str(f) for f in t.get("source_fact_ids") or []))
        for c in competencies or []
        if isinstance(c, dict)
        for t in c.get("terms") or []
        if _unit_id(t)
    ]
    rows = [dict(r) for r in judge_rows]
    named = competency_units_named_in_text(competencies, list(findings))
    reasons: dict[str, list[str]] = {uid: [f"judge finding: {hit}" for hit in hits] for uid, hits in named.items()}
    if not named or judge_quoted_failure_spans(rows):
        for uid, why in repair_scope(units, rows, role_needs=role_needs).reasons.items():
            if any(w not in " ".join(reasons.get(uid, [])) for w in why):
                reasons.setdefault(uid, []).extend(f"judge finding: {w}" for w in why)
    return {u.unit_id: reasons[u.unit_id] for u in units if u.unit_id in reasons}


def _allocated_units(allocation_rows: list[Mapping[str, Any]] | None) -> list[dict[str, Any]]:
    """Bundle-bound competencies allocation units in allocated order (``claim_unit_id`` order).

    The same units, in the same order, that ``assemble_allocated_only_competencies`` builds the
    first draft from; categories follow the order in which their bundles first appear.
    """
    units: list[dict[str, Any]] = []
    seen: set[str] = set()
    rows = sorted(
        (r for r in allocation_rows or [] if isinstance(r, Mapping)),
        key=lambda r: str(r.get("claim_unit_id") or ""),
    )
    for row in rows:
        uid = str(row.get("claim_unit_id") or "").strip()
        bundle_id = str(row.get("competency_bundle_id") or "").strip()
        if not uid or not bundle_id or uid in seen or str(row.get("section_id") or "competencies") != "competencies":
            continue
        seen.add(uid)
        skill_id = str(row.get("skill_id") or "").strip()
        units.append(
            {
                "allocation_claim_unit_id": uid,
                "competency_bundle_id": bundle_id,
                "source_skill_ids": [skill_id] if skill_id else [],
                "source_fact_id": str(row.get("fact_id") or "").strip(),
            }
        )
    return units


def _allocated_category_shell(bundle_id: str) -> dict[str, Any]:
    """A new category for ``bundle_id`` with its allocated taxonomy label, as the first draft builds it."""
    from apps_rg.runtime.sections.competency_capability_evidence import (
        visible_graph_surface_taxonomy_for_bundle,
    )

    taxonomy_id, taxonomy_label = visible_graph_surface_taxonomy_for_bundle(bundle_id)
    return {"category_id": taxonomy_id, "category_label": taxonomy_label, "competency_bundle_id": bundle_id}


def _allocated_term(unit: Mapping[str, Any], text: str) -> dict[str, Any]:
    """A term for an allocated unit that had none: the model's text, every id from the allocation."""
    skill_ids = [str(s) for s in unit.get("source_skill_ids") or [] if str(s).strip()]
    fact_id = str(unit.get("source_fact_id") or "").strip()
    term: dict[str, Any] = {
        "term": text,
        "text": text,
        "allocation_claim_unit_id": str(unit.get("allocation_claim_unit_id") or ""),
        "source_skill_ids": skill_ids,
        "graph_skill_node_ids": list(skill_ids),
    }
    if fact_id:
        term["source_fact_id"] = fact_id
        term["source_fact_ids"] = [fact_id]
    return term


def _empty_structure_receipt() -> dict[str, Any]:
    return {
        "moved": [],
        "dropped_terms": [],
        "dropped_categories": [],
        "created_categories": [],
        "reordered": False,
        "changed": False,
    }


def _bind_category_to_terms(category: dict[str, Any]) -> None:
    """Category-level unit, skill and fact ids derived from its terms (as the first draft sets them)."""
    terms = [t for t in category.get("terms") or [] if isinstance(t, Mapping)]
    category["allocation_claim_unit_ids"] = [_unit_id(t) for t in terms if _unit_id(t)]
    category["graph_skill_node_ids"] = sorted(
        {str(s) for t in terms for s in t.get("source_skill_ids") or [] if str(s).strip()}
    )
    category["source_fact_ids"] = sorted(
        {
            str(f)
            for t in terms
            for f in [t.get("source_fact_id"), *(t.get("source_fact_ids") or [])]
            if str(f or "").strip()
        }
    )


def _structure_section(
    competencies: list[dict[str, Any]],
    units: list[Mapping[str, Any]],
    new_terms: Mapping[str, dict[str, Any]] | None = None,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    import copy

    unit_by_id = {str(u["allocation_claim_unit_id"]): u for u in units}
    cats = [c for c in competencies or [] if isinstance(c, dict)]
    receipt = _empty_structure_receipt()

    def _bundle(cat: Mapping[str, Any]) -> str:
        return str(cat.get("competency_bundle_id") or "").strip()

    occurrences: dict[str, list[tuple[int, Any]]] = {}
    for ci, cat in enumerate(cats):
        for raw_t in cat.get("terms") or []:
            uid = _unit_id(raw_t)
            if uid in unit_by_id:
                occurrences.setdefault(uid, []).append((ci, raw_t))
                continue
            receipt["dropped_terms"].append(
                {
                    "term": _term_text(raw_t),
                    "allocation_claim_unit_id": uid,
                    "competency_bundle_id": _bundle(cat),
                    "reason": "id is not an allocated unit" if uid else "term has no allocation unit id",
                }
            )
    chosen: dict[str, Any] = {}
    for uid, occs in occurrences.items():
        home = str(unit_by_id[uid]["competency_bundle_id"])
        pick_ci, pick_t = next((o for o in occs if _bundle(cats[o[0]]) == home), occs[0])
        chosen[uid] = pick_t
        for ci, raw_t in occs:
            if raw_t is not pick_t:
                receipt["dropped_terms"].append(
                    {
                        "term": _term_text(raw_t),
                        "allocation_claim_unit_id": uid,
                        "competency_bundle_id": _bundle(cats[ci]),
                        "reason": "second occurrence of the unit",
                    }
                )
        if _bundle(cats[pick_ci]) != home:
            receipt["moved"].append(
                {"allocation_claim_unit_id": uid, "from_bundle": _bundle(cats[pick_ci]), "to_bundle": home}
            )
    for uid, term in (new_terms or {}).items():
        if uid in unit_by_id and uid not in chosen:
            chosen[uid] = term

    shells: dict[str, dict[str, Any]] = {}
    for cat in cats:
        if _bundle(cat) and _bundle(cat) not in shells:
            shells[_bundle(cat)] = cat
    out: list[dict[str, Any]] = []
    used: list[int] = []
    for bundle_id in dict.fromkeys(str(u["competency_bundle_id"]) for u in units):
        members = [
            str(u["allocation_claim_unit_id"])
            for u in units
            if str(u["competency_bundle_id"]) == bundle_id and str(u["allocation_claim_unit_id"]) in chosen
        ]
        if not members:
            continue
        source = shells.get(bundle_id)
        if source is None:
            category = _allocated_category_shell(bundle_id)
            receipt["created_categories"].append(
                {"competency_bundle_id": bundle_id, "category_label": str(category.get("category_label") or "")}
            )
        else:
            used.append(id(source))
            category = copy.deepcopy({k: v for k, v in source.items() if k != "terms"})
        before_ids = [_unit_id(t) for t in ((source or {}).get("terms") or [])]
        category["terms"] = [copy.deepcopy(chosen[uid]) for uid in members]
        if source is None or sorted(before_ids) != sorted(members):
            _bind_category_to_terms(category)
        elif before_ids != members:
            receipt["reordered"] = True
        if isinstance(category.get("skills"), list):
            category["skills"] = [_term_text(t) for t in category["terms"]]
        out.append(category)
    for cat in cats:
        if id(cat) not in used:
            receipt["dropped_categories"].append(
                {"competency_bundle_id": _bundle(cat), "category_label": str(cat.get("category_label") or "")}
            )
    if [id(c) for c in cats if id(c) in used] != used:
        receipt["reordered"] = True
    receipt["changed"] = bool(
        receipt["moved"] or receipt["dropped_terms"] or receipt["dropped_categories"] or receipt["created_categories"]
    )
    return out, receipt


def competency_allocation_structure(
    competencies: list[dict[str, Any]],
    allocation_rows: list[Mapping[str, Any]],
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Placement and membership rebuilt from the allocation; every kept term's text verbatim.

    Placement and membership are allocation facts, not prose, so the bounded rewrite never asks the
    model to fix them: one category per allocated bundle in allocated order (an existing category for
    the bundle keeps its label and metadata), each allocated unit exactly once in its bundle's
    category (the occurrence already there is kept, else the first), units in allocated order, and
    no term whose id is not an allocated unit (an extra term or a mis-copied id; the unit whose id was
    mis-copied is then simply missing). Units with no term stay absent; the rewrite request sends
    them. Returns the rebuilt section and a receipt of every moved or dropped term and every dropped
    or created category. With no bundle-bound allocation the section is returned unchanged.
    """
    import copy

    units = _allocated_units(allocation_rows)
    if not units:
        return [copy.deepcopy(c) for c in competencies or [] if isinstance(c, dict)], _empty_structure_receipt()
    return _structure_section(competencies, units)


def competency_unit_rewrite_request(
    competencies: list[dict[str, Any]],
    *,
    allocation_rows: list[Mapping[str, Any]],
    unit_reasons: Mapping[str, list[str]],
    evidence_text_by_id: Mapping[str, str] | None = None,
    detail_ownership: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Bounded Skills rewrite request: the units to reword with their evidence; every other unit frozen.

    The request is built on ``competency_allocation_structure`` of the section (its receipt is
    ``allocation_structure``), so placement and membership never depend on the model. A unit listed
    in ``unit_reasons`` is sent with its current wording, why it fails, its skill wording and its
    verified evidence (``competency_unit_writer_evidence``: the text the writer table shows, always
    contained in the grounding gate's evidence for that unit, without the details another section
    owns when ``detail_ownership`` is given). Every allocated unit with no term is
    sent with empty wording so the model can phrase it. Every other unit is frozen: shown read-only
    and kept verbatim by ``compose_competencies_from_unit_rewrites``. ``word_budgets`` gives, for each
    word over the repetition limit, how many more uses the reworded terms may spend once the frozen
    terms' uses are counted; ``signature_terms_in_frozen_units`` lists the rare signature terms the
    frozen terms already name (each may appear in at most ``max_signature_term_uses`` terms).
    """
    from apps_rg.runtime.sections.competencies_rigor import competency_content_word_counts, competency_overloaded_words
    from apps_rg.runtime.validators.competencies_x2 import (
        keyword_stuffing_overloaded_words,
        keyword_stuffing_word_counts,
    )

    units = _allocated_units(allocation_rows)
    structured, structure = competency_allocation_structure(competencies, allocation_rows)
    row_by_uid = {
        str(r.get("claim_unit_id") or "").strip(): r
        for r in allocation_rows or []
        if isinstance(r, Mapping) and str(r.get("claim_unit_id") or "").strip()
    }
    reasons: dict[str, list[str]] = {str(uid): list(rs or []) for uid, rs in unit_reasons.items()}

    from apps_rg.runtime.sections.competency_category_labels import printed_category_heading

    headings = {str(c.get("competency_bundle_id") or "").strip(): printed_category_heading(c) for c in structured}

    def _entry(uid: str, bundle_id: str, current: str, raw_t: Mapping[str, Any] | None) -> dict[str, Any]:
        row = row_by_uid.get(uid)
        skill_ids = [str(s) for s in ((raw_t or {}).get("source_skill_ids") or []) if str(s).strip()]
        fact_id = str((raw_t or {}).get("source_fact_id") or "").strip()
        if row is not None:
            skill_ids = skill_ids or [str(row.get("skill_id") or "")]
            fact_id = fact_id or str(row.get("fact_id") or "")
        return {
            "allocation_claim_unit_id": uid,
            "competency_bundle_id": bundle_id,
            "category_heading": headings.get(bundle_id, ""),
            "current_term": current,
            "failing_reasons": [str(r) for r in reasons.get(uid) or []][:_MAX_REASONS_PER_UNIT],
            "skill_wording": competency_unit_skill_wording(row, detail_ownership) if row is not None else "",
            "verified_evidence": (
                competency_unit_writer_evidence(row, evidence_text_by_id, detail_ownership) if row is not None else ""
            ),
            "source_skill_ids": skill_ids,
            "source_fact_id": fact_id,
        }

    frozen: list[dict[str, Any]] = []
    to_reword: list[dict[str, Any]] = []
    seen: set[str] = set()
    for cat in structured:
        bundle_id = str(cat.get("competency_bundle_id") or "").strip()
        for raw_t in cat.get("terms") or []:
            uid = _unit_id(raw_t)
            if not uid or uid in seen:
                continue
            seen.add(uid)
            phrase = _term_text(raw_t)
            if uid in reasons:
                to_reword.append(_entry(uid, bundle_id, phrase, raw_t))
            else:
                frozen.append({"allocation_claim_unit_id": uid, "competency_bundle_id": bundle_id, "term": phrase})
    for unit in units:
        uid = str(unit["allocation_claim_unit_id"])
        if uid not in seen:
            unit_why = reasons.setdefault(uid, [])
            if COMPETENCY_MISSING_UNIT_REASON not in unit_why:
                unit_why.insert(0, COMPETENCY_MISSING_UNIT_REASON)
            to_reword.append(_entry(uid, str(unit["competency_bundle_id"]), "", None))

    frozen_grid = [{"terms": [{"text": u["term"]} for u in frozen]}]
    frozen_content = competency_content_word_counts(frozen_grid)
    frozen_stuffing = keyword_stuffing_word_counts(frozen_grid)
    over = {w for w, _ in competency_overloaded_words(structured)} | {
        w for w, _ in keyword_stuffing_overloaded_words(structured)
    }
    word_budgets = {
        w: max(0, COMPETENCY_MAX_CONTENT_WORD_REPEAT - max(frozen_content.get(w, 0), frozen_stuffing.get(w, 0)))
        for w in sorted(over)
    }
    return {
        "schema_version": COMPETENCY_UNIT_REWRITE_SCHEMA,
        "term_word_range": [COMPETENCIES_TERM_MIN_WORDS, COMPETENCIES_TERM_MAX_WORDS],
        "max_word_repeat": COMPETENCY_MAX_CONTENT_WORD_REPEAT,
        "max_signature_term_uses": competency_signature_term_cap(),
        "allocated_units": units,
        "allocation_structure": structure,
        "frozen_units": frozen,
        "units_to_reword": to_reword,
        "category_headings": [h for h in headings.values() if h],
        "word_budgets": word_budgets,
        "signature_terms_in_frozen_units": competency_signature_terms_in([u["term"] for u in frozen]),
    }


def compose_competencies_from_unit_rewrites(
    competencies: list[dict[str, Any]],
    request: Mapping[str, Any],
    reworded_terms: Any,
) -> tuple[list[dict[str, Any]], list[str]]:
    """Frozen units verbatim plus the model's text for the units it was asked to reword.

    Only entries whose ``allocation_claim_unit_id`` the request sent are applied (first entry per
    unit wins), and only their text is taken. Placement and membership come from the request's
    allocated units (``competency_allocation_structure``): a sent unit that had no term is added to
    its allocated bundle's category, which is created with its allocated label when the section has
    none, bound to the allocation's ids. Returns the composed section and the unit ids whose text
    changed or was added.
    """
    import copy

    sent = {
        str(u.get("allocation_claim_unit_id") or "").strip(): u
        for u in request.get("units_to_reword") or []
        if isinstance(u, Mapping) and str(u.get("allocation_claim_unit_id") or "").strip()
    }
    texts: dict[str, str] = {}
    for entry in reworded_terms if isinstance(reworded_terms, list) else []:
        if not isinstance(entry, Mapping):
            continue
        uid = str(entry.get("allocation_claim_unit_id") or "").strip()
        text = " ".join(str(entry.get("term") or entry.get("text") or "").split())
        if uid in sent and text and uid not in texts:
            texts[uid] = text
    units = [
        dict(u)
        for u in request.get("allocated_units") or []
        if isinstance(u, Mapping)
        and str(u.get("allocation_claim_unit_id") or "").strip()
        and str(u.get("competency_bundle_id") or "").strip()
    ]
    if units:
        composed, _ = _structure_section(competencies, units)
    else:
        composed = copy.deepcopy([c for c in competencies or [] if isinstance(c, dict)])
    applied: list[str] = []
    present: set[str] = set()
    for cat in composed:
        for raw_t in cat.get("terms") or []:
            uid = _unit_id(raw_t)
            if not uid or uid in present:
                continue
            present.add(uid)
            if uid in texts and _term_text(raw_t) != texts[uid]:
                raw_t["term"] = texts[uid]
                raw_t["text"] = texts[uid]
                if "phrase" in raw_t:
                    raw_t["phrase"] = texts[uid]
                applied.append(uid)
        if isinstance(cat.get("skills"), list):
            cat["skills"] = [_term_text(t) if isinstance(t, Mapping) else str(t) for t in cat.get("terms") or []]
    unit_by_id = {str(u["allocation_claim_unit_id"]): u for u in units}
    new_terms: dict[str, dict[str, Any]] = {}
    for uid, text in texts.items():
        unit = unit_by_id.get(uid) or sent[uid]
        if uid not in present and str(unit.get("competency_bundle_id") or "").strip():
            new_terms[uid] = _allocated_term(unit, text)
    if new_terms and units:
        composed, _ = _structure_section(composed, units, new_terms)
    elif new_terms:
        for uid in sorted(new_terms):
            bundle_id = str(sent[uid].get("competency_bundle_id") or "").strip()
            home = next((c for c in composed if str(c.get("competency_bundle_id") or "").strip() == bundle_id), None)
            if home is None:
                home = _allocated_category_shell(bundle_id)
                composed.append(home)
            home.setdefault("terms", []).append(new_terms[uid])
            _bind_category_to_terms(home)
            if isinstance(home.get("skills"), list):
                home["skills"] = [_term_text(t) for t in home["terms"]]
    applied.extend(sorted(new_terms))
    return composed, applied


__all__ = [
    "COMPETENCY_SKILL_SENIORITY_KEY",
    "confirmed_skill_seniority_tier_for",
    "COMPETENCY_MEANING_NEIGHBORS_KEY",
    "COMPETENCY_MEANING_SCHEMA_VERSION",
    "COMPETENCY_MEANING_SHARED_OPENING_WORDS",
    "COMPETENCY_MEANING_SIMILARITY",
    "COMPETENCY_MEANING_SIMILARITY_FLOOR",
    "COMPETENCY_MISSING_UNIT_REASON",
    "COMPETENCY_UNIT_REWRITE_SCHEMA",
    "compose_competencies_from_unit_rewrites",
    "annotate_competency_meaning_neighbors",
    "competency_allocation_structure",
    "competency_meaning_neighbors",
    "competency_meaning_texts",
    "competency_missing_allocation_units",
    "competency_judge_repair_reasons",
    "competency_signature_term_cap",
    "competency_signature_terms_in",
    "competency_unit_rewrite_request",
    "competency_unit_skill_wording",
    "competency_units_named_in_text",
    "competency_row_mechanism_label",
    "competency_terms_restate_one_mechanism",
    "allocated_competency_term_table",
    "COMPETENCIES_SENIORITY_LAYOUT_EXECUTIVE",
    "COMPETENCIES_SLOT_PREFIX",
    "COMPETENCY_HANDS_ON_TERMS_PER_EXECUTIVE_CATEGORY",
    "COMPETENCY_TERMS_PER_CATEGORY",
    "competencies_seniority_layout",
    "competencies_slot_id",
    "competencies_term_slot_specs",
    "competency_bundle_eligible",
    "competency_term_slot_bundles",
    "mandate_signal_families",
]
