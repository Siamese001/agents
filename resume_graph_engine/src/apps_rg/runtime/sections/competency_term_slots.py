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

from apps_rg.runtime.contracts.prompt_validator_vocab_ssot import (
    COMPETENCIES_TERM_MAX_WORDS,
    COMPETENCIES_TERM_MIN_WORDS,
    COMPETENCY_MAX_CONTENT_WORD_REPEAT,
    COMPETENCY_TERM_EVIDENCE_RULE,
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


def competency_unit_skill_wording(row: Mapping[str, Any]) -> str:
    """The allocated skill's own graph wording, as the writer table and rewrite prompts show it."""
    return " ".join(str(row.get("skill_text") or row.get("skill_label") or "").split())[:240]


def allocated_competency_term_table(
    allocation_rows: list[Mapping[str, Any]],
    bundle_order: list[str] | None = None,
    evidence_text_by_id: Mapping[str, str] | None = None,
) -> str:
    """Prompt table for allocated-only competencies: one block per bundle, one row per term.

    Each row carries the exact unit, skill and fact ids, the skill's own graph wording and, when
    ``evidence_text_by_id`` (``competencies_cited_evidence_text_by_id``) is given, the row's verified
    root-claim text. Evidence renders only when ``competency_unit_evidence_text`` finds it inside the
    grounding gate's own evidence for that row's skill and fact ids, so the table never shows text
    the gate would not score (fail closed). The table overrides any free placement guidance.
    """
    from apps_rg.runtime.validators.competencies_x2 import competency_unit_evidence_text

    by_bundle: dict[str, list[Mapping[str, Any]]] = {}
    for row in allocation_rows:
        if isinstance(row, Mapping) and str(row.get("competency_bundle_id") or "").strip():
            by_bundle.setdefault(str(row["competency_bundle_id"]).strip(), []).append(row)
    order = [b for b in (bundle_order or []) if b in by_bundle] + sorted(b for b in by_bundle if b not in (bundle_order or []))
    total = sum(len(rows) for rows in by_bundle.values())
    lines = [
        f"ALLOCATED_TERM_TABLE (the competencies section is EXACTLY these {total} terms in {len(order)} categories; "
        "this table overrides any placement guidance above). For each competency_bundle_id below emit ONE category "
        f"containing exactly its rows. Phrase each row as one {COMPETENCIES_TERM_MIN_WORDS}-{COMPETENCIES_TERM_MAX_WORDS} "
        f"word executive capability noun phrase: {COMPETENCY_TERM_EVIDENCE_RULE}. Where a row shows verified evidence, "
        "prefer the evidence's resume-level wording over the skill's internal component names; do not add scope, "
        "scale, tools or domains the wording does not state; you may drop an industry or client qualifier the "
        "wording carries (e.g. 'for regulated financial services clients') when JD_TEXT does not name that "
        "industry; render internal state, rule or component names (ALL-CAPS states, CamelCase names, 'X is never "
        "Y' rules) as the plain capability they deliver, never as a quoted rule or slogan; "
        f"vary wording so no non-stopword repeats more than {COMPETENCY_MAX_CONTENT_WORD_REPEAT} times across the "
        "section; never add a term that is not a row below and never move a row to another category:",
    ]
    for bundle_id in order:
        lines.append(f"  competency_bundle_id={bundle_id}:")
        for row in sorted(by_bundle[bundle_id], key=lambda r: str(r.get("claim_unit_id") or "")):
            evidence = (
                competency_unit_evidence_text(row, evidence_text_by_id) if evidence_text_by_id else ""
            )
            lines.append(
                f'    - allocation_claim_unit_id="{row.get("claim_unit_id")}", '
                f'source_skill_ids=["{row.get("skill_id")}"], source_fact_id="{row.get("fact_id")}", '
                f'skill wording: "{competency_unit_skill_wording(row)}"'
                + (f', verified evidence: "{evidence}"' if evidence else "")
            )
    return "\n".join(lines)


# --- Bounded Skills rewrite -------------------------------------------------------------------
# The pre-judge X2 rewrite and the judge-guided voice repair reword only the allocated units that
# fail; every other unit is frozen verbatim. The model returns reworded text per unit id and the
# section is composed from frozen units plus returned text, so ids, categories and the allocation
# contract cannot drift (no regex edit of model prose anywhere on this path).

COMPETENCY_UNIT_REWRITE_SCHEMA = "competencies_unit_rewrite_request_v1"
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
    return sorted(
        {
            str(r.get("claim_unit_id") or "").strip()
            for r in allocation_rows or []
            if isinstance(r, Mapping)
            and str(r.get("competency_bundle_id") or "").strip()
            and str(r.get("claim_unit_id") or "").strip()
            and str(r.get("claim_unit_id") or "").strip() not in present
        }
    )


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


def competency_unit_rewrite_request(
    competencies: list[dict[str, Any]],
    *,
    allocation_rows: list[Mapping[str, Any]],
    unit_reasons: Mapping[str, list[str]],
    evidence_text_by_id: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    """Bounded Skills rewrite request: the units to reword with their evidence; every other unit frozen.

    A unit listed in ``unit_reasons`` is sent with its current wording, why it fails, its skill
    wording and its verified evidence (``competency_unit_evidence_text``: the text the writer table
    shows, always contained in the grounding gate's evidence for that unit). A listed allocation unit
    with no term in the section is sent with empty wording so the model can phrase it. Every other
    unit is frozen: shown read-only and kept verbatim by ``compose_competencies_from_unit_rewrites``.
    ``word_budgets`` gives, for each word over the repetition limit, how many more uses the reworded
    terms may spend once the frozen terms' uses are counted.
    """
    from apps_rg.runtime.sections.competencies_rigor import competency_content_word_counts, competency_overloaded_words
    from apps_rg.runtime.validators.competencies_x2 import (
        competency_unit_evidence_text,
        keyword_stuffing_overloaded_words,
        keyword_stuffing_word_counts,
    )

    row_by_uid = {
        str(r.get("claim_unit_id") or "").strip(): r
        for r in allocation_rows or []
        if isinstance(r, Mapping) and str(r.get("claim_unit_id") or "").strip()
    }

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
            "current_term": current,
            "failing_reasons": [str(r) for r in unit_reasons.get(uid) or []][:_MAX_REASONS_PER_UNIT],
            "skill_wording": competency_unit_skill_wording(row) if row is not None else "",
            "verified_evidence": (
                competency_unit_evidence_text(row, evidence_text_by_id)
                if row is not None and evidence_text_by_id
                else ""
            ),
            "source_skill_ids": skill_ids,
            "source_fact_id": fact_id,
        }

    frozen: list[dict[str, Any]] = []
    to_reword: list[dict[str, Any]] = []
    seen: set[str] = set()
    for cat in competencies or []:
        if not isinstance(cat, dict):
            continue
        bundle_id = str(cat.get("competency_bundle_id") or "").strip()
        for raw_t in cat.get("terms") or []:
            uid = _unit_id(raw_t)
            if not uid or uid in seen:
                continue
            seen.add(uid)
            phrase = _term_text(raw_t)
            if uid in unit_reasons:
                to_reword.append(_entry(uid, bundle_id, phrase, raw_t))
            else:
                frozen.append({"allocation_claim_unit_id": uid, "competency_bundle_id": bundle_id, "term": phrase})
    for uid in sorted(set(unit_reasons) - seen):
        row = row_by_uid.get(uid)
        if row is not None and str(row.get("competency_bundle_id") or "").strip():
            to_reword.append(_entry(uid, str(row.get("competency_bundle_id") or "").strip(), "", None))

    frozen_grid = [{"terms": [{"text": u["term"]} for u in frozen]}]
    frozen_content = competency_content_word_counts(frozen_grid)
    frozen_stuffing = keyword_stuffing_word_counts(frozen_grid)
    over = {w for w, _ in competency_overloaded_words(competencies)} | {
        w for w, _ in keyword_stuffing_overloaded_words(competencies)
    }
    word_budgets = {
        w: max(0, COMPETENCY_MAX_CONTENT_WORD_REPEAT - max(frozen_content.get(w, 0), frozen_stuffing.get(w, 0)))
        for w in sorted(over)
    }
    return {
        "schema_version": COMPETENCY_UNIT_REWRITE_SCHEMA,
        "term_word_range": [COMPETENCIES_TERM_MIN_WORDS, COMPETENCIES_TERM_MAX_WORDS],
        "max_word_repeat": COMPETENCY_MAX_CONTENT_WORD_REPEAT,
        "frozen_units": frozen,
        "units_to_reword": to_reword,
        "word_budgets": word_budgets,
    }


def compose_competencies_from_unit_rewrites(
    competencies: list[dict[str, Any]],
    request: Mapping[str, Any],
    reworded_terms: Any,
) -> tuple[list[dict[str, Any]], list[str]]:
    """Frozen units verbatim plus the model's text for the units it was asked to reword.

    Only entries whose ``allocation_claim_unit_id`` the request sent are applied (first entry per
    unit wins); the text replaces that unit's wording and nothing else (ids, category, order and
    every other unit are kept). A sent unit that had no term is added to its bundle's category,
    bound to the allocation's ids; with no such category it is skipped. Returns the composed
    section and the unit ids whose text changed.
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
    composed = copy.deepcopy([c for c in competencies or [] if isinstance(c, dict)])
    applied: list[str] = []
    placed: set[str] = set()
    for cat in composed:
        terms = cat.get("terms") or []
        for raw_t in terms:
            uid = _unit_id(raw_t)
            if uid in texts and uid not in placed:
                placed.add(uid)
                if _term_text(raw_t) != texts[uid]:
                    raw_t["term"] = texts[uid]
                    raw_t["text"] = texts[uid]
                    if "phrase" in raw_t:
                        raw_t["phrase"] = texts[uid]
                    applied.append(uid)
    for uid, text in texts.items():
        if uid in placed:
            continue
        unit = sent[uid]
        home = next(
            (c for c in composed if str(c.get("competency_bundle_id") or "").strip() == str(unit.get("competency_bundle_id") or "").strip()),
            None,
        )
        fact_id = str(unit.get("source_fact_id") or "").strip()
        if home is None or not fact_id:
            continue
        home.setdefault("terms", []).append(
            {
                "term": text,
                "text": text,
                "allocation_claim_unit_id": uid,
                "source_skill_ids": [str(s) for s in unit.get("source_skill_ids") or [] if str(s).strip()],
                "source_fact_id": fact_id,
                "source_fact_ids": [fact_id],
            }
        )
        if isinstance(home.get("source_fact_ids"), list) and fact_id not in home["source_fact_ids"]:
            home["source_fact_ids"].append(fact_id)
        placed.add(uid)
        applied.append(uid)
    for cat in composed:
        if isinstance(cat.get("skills"), list):
            cat["skills"] = [_term_text(t) if isinstance(t, Mapping) else str(t) for t in cat.get("terms") or []]
    return composed, applied


__all__ = [
    "COMPETENCY_UNIT_REWRITE_SCHEMA",
    "compose_competencies_from_unit_rewrites",
    "competency_missing_allocation_units",
    "competency_unit_rewrite_request",
    "competency_unit_skill_wording",
    "competency_units_named_in_text",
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
