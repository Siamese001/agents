"""Graph node and edge builders, policy nodes, and external claim eligibility."""
from __future__ import annotations

from collections import Counter
from pathlib import Path
from typing import Any, Iterable, Mapping

from apps_rg.fact_inventory.track_weighted_graph_expansion import (
    ROLE_FAMILY_TRACK_WEIGHTS,
    SENIOR_ROLE_TAXONOMY_IDS,
    TAXONOMY_TO_PROJECTION_ROLE,
)
from .schema import CANONICAL_NODE_TYPES
from .constants import (
    BLOCKED_EXTERNAL_CLAIM_POLICIES,
    BLOCKED_SUPPORT_LEVELS,
    CONFIDENCE_GRADES,
    EXTERNAL_ACTIVE_STATUSES,
    FORBIDDEN_SKILL_NODE_IDS,
    NON_PROMOTE_ACTIVATION,
    OPERATOR_HOLD_MODES,
    POLICY_EDGE_SOURCE_KEYS,
    SKILL_SENIORITY_CONFIRMED_AT_FIELD,
    SKILL_SENIORITY_CONFIRMED_BY_FIELD,
    SKILL_SENIORITY_CONFIRMED_BY_OPERATOR,
    SKILL_SENIORITY_TIER_FIELD,
    SKILL_SENIORITY_TIERS,
    canonical_career_epoch_and_ordinal,
    project_registered_graph_node_type,
    skill_row_eligible_for_external_claim,
)
from .classification import (
    _is_skill_id,
    canonical_node_type,
    infer_node_type_from_id,
    resolve_node_type,
)
from .promotions import (
    build_skill_rows_by_id,
    confidence_grade_for_skill_row,
    derive_confidence_grade,
    load_candidate_fact_promotion_registry,
    resolve_confidence_grade,
)

def collect_high_and_exec_summary_counts(
    payload: dict[str, Any],
    *,
    repo_root: Path | None = None,
) -> dict[str, Any]:
    """Before/after style counts from merged skill rows (no SQLite required)."""
    registry = load_candidate_fact_promotion_registry(repo_root)
    track_high: Counter[str] = Counter()
    exec_allowed = 0
    high_total = 0
    genai_high_skills: list[str] = []
    for sid, row in build_skill_rows_by_id(payload).items():
        if sid in FORBIDDEN_SKILL_NODE_IDS:
            continue
        has_link = bool(row.get("fact_id_links"))
        grade = confidence_grade_for_skill_row(row, has_fact_link=has_link, candidate_registry=registry)
        if grade == "HIGH":
            high_total += 1
            epoch = str(row.get("career_epoch") or "")
            pillar = str(row.get("pillar") or "")
            if "agentic" in epoch or pillar == "pillar_agentic_ai_platforms":
                track_high["track_genai_agentic"] += 1
                genai_high_skills.append(sid)
            elif "partner" in pillar or "gtm" in pillar or "presales" in pillar:
                track_high["track_data_tech_cloud_ml"] += 1
            elif "actuarial" in pillar or "capital" in pillar or "derivatives" in pillar:
                track_high["track_actuarial_risk_derivatives"] += 1
            else:
                track_high["track_data_tech_cloud_ml"] += 1
        elig = _executive_summary_eligibility(
            {**row, "confidence_grade": grade},
            has_fact_link=has_link,
            candidate_registry=registry,
        )
        if elig.get("allowed") == 1:
            exec_allowed += 1
    return {
        "high_skill_count": high_total,
        "high_skills_by_track": dict(track_high),
        "executive_summary_allowed_count": exec_allowed,
        "track_genai_agentic_high_skills": sorted(genai_high_skills),
    }

def _confidence_from_skill_row(
    row: dict[str, Any] | None,
    *,
    has_fact_link: bool = False,
    candidate_registry: dict[str, dict[str, Any]] | None = None,
) -> str:
    if not row:
        return ""
    return confidence_grade_for_skill_row(
        row,
        has_fact_link=has_fact_link,
        candidate_registry=candidate_registry,
    )

def _confidence_from_node(
    node: dict[str, Any],
    *,
    skill_row: dict[str, Any] | None = None,
    has_fact_link: bool = False,
    candidate_registry: dict[str, dict[str, Any]] | None = None,
) -> str:
    if skill_row is not None:
        return confidence_grade_for_skill_row(
            skill_row,
            has_fact_link=has_fact_link,
            candidate_registry=candidate_registry,
        )
    preset = str(node.get("confidence_grade") or node.get("confidence") or "").strip().upper()
    if preset in CONFIDENCE_GRADES:
        return preset
    ntype = str(node.get("node_type") or "")
    if ntype in ("policy", "policy_rule"):
        return ""
    if ntype == "fact":
        return "HIGH"
    return ""

def _policy_rule_node_id(policy_key: str) -> str:
    key = str(policy_key or "").strip()
    if key.startswith("policy_rule_"):
        return key
    return f"policy_rule_{key}"

def _redirect_edge_source(src: str) -> str:
    s = str(src or "").strip()
    if s in POLICY_EDGE_SOURCE_KEYS:
        return _policy_rule_node_id(s)
    return s

def _dedupe_edge_rows(edge_by_id: dict[str, dict[str, Any]]) -> list[dict[str, Any]]:
    seen_triple: set[tuple[str, str, str]] = set()
    out: list[dict[str, Any]] = []
    for row in edge_by_id.values():
        triple = (
            str(row["source_node_id"]),
            str(row["target_node_id"]),
            str(row["edge_type"]),
        )
        if triple in seen_triple:
            continue
        seen_triple.add(triple)
        out.append(row)
    return out

def _extract_archived_node_ids(payload: Mapping[str, Any]) -> set[str]:
    raw = payload.get("_retired_archived_nodes") or []
    out: set[str] = set()
    if not isinstance(raw, list):
        return out
    for item in raw:
        if isinstance(item, str) and item.strip():
            out.add(item.strip())
        elif isinstance(item, Mapping):
            nid = str(item.get("node_id") or "").strip()
            if nid:
                out.add(nid)
    return out


def _ensure_policy_nodes(
    node_rows: dict[str, dict[str, Any]],
    payload: dict[str, Any],
    *,
    ts: str,
) -> None:
    archived_ids = _extract_archived_node_ids(payload)
    policies = payload.get("external_claim_policies") or {}
    seeds: list[tuple[str, str, str]] = [
        ("policy_external_claim_policy", "policy", "External claim policy anchor"),
        (
            "policy_executive_summary_high_confidence_only",
            "policy",
            "executive_summary: confidence_grade=HIGH + ACTIVE/ACTIVE_CONFIRMED + fact-backed skills only",
        ),
    ]
    if isinstance(policies, dict):
        for key, body in policies.items():
            if not isinstance(key, str) or not key.strip():
                continue
            desc = ""
            if isinstance(body, dict):
                desc = str(body.get("description") or key)
            seeds.append((_policy_rule_node_id(key), "policy_rule", desc or key))
    for nid, ntype, desc in seeds:
        if nid in node_rows or nid in archived_ids:
            continue
        node_rows[nid] = {
            "node_id": nid,
            "node_type": ntype,
            "label": nid,
            "description": desc,
            "activation_status": "ACTIVE",
            "support_level": "POLICY",
            "confidence": "",
            "external_eligible": 0,
            "career_epoch": "",
            "phase_ordinal": None,
            "source_authority": "augmented_skills_graph",
            "created_at": ts,
            "updated_at": ts,
        }

def _executive_summary_eligibility(
    skill_row: dict[str, Any],
    *,
    has_fact_link: bool = False,
    candidate_registry: dict[str, dict[str, Any]] | None = None,
) -> dict[str, Any]:
    sid = str(skill_row.get("skill_id") or "")
    grade = confidence_grade_for_skill_row(
        skill_row,
        has_fact_link=has_fact_link,
        candidate_registry=candidate_registry,
    )
    status = str(skill_row.get("activation_status") or "")
    support = str(skill_row.get("support_level") or "")
    has_links = has_fact_link or bool(skill_row.get("fact_id_links"))

    blocked_activation = status in NON_PROMOTE_ACTIVATION or status == "DRAFT"
    blocked_support = support in BLOCKED_SUPPORT_LEVELS

    if (
        grade == "HIGH"
        and status in EXTERNAL_ACTIVE_STATUSES
        and not blocked_activation
        and not blocked_support
        and has_links
        and skill_row_eligible_for_external_claim(skill_row)
    ):
        return {
            "node_id": sid,
            "section_id": "executive_summary",
            "allowed": 1,
            "claim_policy": "executive_summary_high_confidence_grade_fact_backed",
            "reason": "confidence_grade=HIGH with fact_id_links",
            "blocked_reason": "",
        }
    if not grade or grade not in CONFIDENCE_GRADES:
        return {
            "node_id": sid,
            "section_id": "executive_summary",
            "allowed": 0,
            "claim_policy": "executive_summary_missing_confidence_grade",
            "reason": "Missing confidence_grade (support_level is provenance only)",
            "blocked_reason": "missing_confidence_grade",
        }
    return {
        "node_id": sid,
        "section_id": "executive_summary",
        "allowed": 0,
        "claim_policy": f"executive_summary_blocked_{grade.lower()}",
        "reason": f"executive_summary requires confidence_grade=HIGH; got {grade}",
        "blocked_reason": f"blocked_{grade.lower()}",
    }

def collect_graph_counts(payload: dict[str, Any]) -> dict[str, Any]:
    nodes = [n for n in payload.get("graph_nodes") or [] if isinstance(n, dict)]
    edges = [e for e in payload.get("graph_edges") or [] if isinstance(e, dict)]
    skills = [r for r in payload.get("skill_rows") or [] if isinstance(r, dict)]
    pillars = sum(1 for n in nodes if str(n.get("node_type")) in ("pillar", "domain_pillar"))
    active = sum(1 for r in skills if str(r.get("activation_status")) in EXTERNAL_ACTIVE_STATUSES)
    draft = sum(1 for r in skills if str(r.get("activation_status")) == "DRAFT")
    bridges = sum(1 for e in edges if str(e.get("edge_type")) == "pillar_phase_bridge")
    grade_dist = Counter(str(r.get("confidence_grade") or derive_confidence_grade(r)).upper() for r in skills)
    return {
        "nodes": len(nodes),
        "edges": len(edges),
        "pillars": pillars,
        "skills": len(skills),
        "active_skills": active,
        "draft_skills": draft,
        "phase_bridges": bridges,
        "confidence_grade": dict(grade_dist),
    }

def _skill_external_eligible(
    skill_row: dict[str, Any],
    *,
    has_fact_link: bool,
) -> bool:
    if str(skill_row.get("skill_id") or "") in FORBIDDEN_SKILL_NODE_IDS:
        return False
    if str(skill_row.get("operator_hold_mode") or "").strip().upper() in OPERATOR_HOLD_MODES:
        return False
    if any(
        str(skill_row.get(k) or "").upper() == "BLOCKED"
        for k in ("confidence", "confidence_grade", "confidence_grade_derived", "activation_status", "support_level")
    ):
        return False
    status = str(skill_row.get("activation_status") or "")
    if status not in EXTERNAL_ACTIVE_STATUSES:
        return False
    if status in NON_PROMOTE_ACTIVATION:
        return False
    if not has_fact_link:
        return False
    return skill_row_eligible_for_external_claim(skill_row)

def confirmed_skill_seniority(skill_row: Mapping[str, Any] | None) -> dict[str, str]:
    """The operator-confirmed seniority tier of a skill row with its provenance.

    A tier counts only when the row carries all three provenance fields the studio's apply step
    writes: a known tier (``SKILL_SENIORITY_TIERS``), ``seniority_confirmed_by`` equal to
    ``"operator"`` and a non-empty ``seniority_confirmed_at``. Anything else (no tier, a proposed
    tier, a tier without provenance) yields empty strings, so graph building and selection treat
    the skill as untagged.
    """
    empty = {"tier": "", "confirmed_by": "", "confirmed_at": ""}
    if not isinstance(skill_row, Mapping):
        return empty
    tier = str(skill_row.get(SKILL_SENIORITY_TIER_FIELD) or "").strip()
    confirmed_by = str(skill_row.get(SKILL_SENIORITY_CONFIRMED_BY_FIELD) or "").strip()
    confirmed_at = str(skill_row.get(SKILL_SENIORITY_CONFIRMED_AT_FIELD) or "").strip()
    if tier not in SKILL_SENIORITY_TIERS or confirmed_by != SKILL_SENIORITY_CONFIRMED_BY_OPERATOR or not confirmed_at:
        return empty
    return {"tier": tier, "confirmed_by": confirmed_by, "confirmed_at": confirmed_at}


def confirmed_skill_seniority_tier(skill_row: Mapping[str, Any] | None) -> str:
    """The operator-confirmed seniority tier of a skill row, or "" when none is confirmed."""
    return confirmed_skill_seniority(skill_row)["tier"]


# Skills-section display name of a skill: an operator-approved plain-English name the Skills section
# shows instead of the skill's own label. A skill whose label spells a name coined inside the
# candidate's engine (``runtime/sections/competency_skill_clarity.py``) stays out of the Skills section
# unless the operator approves such a name. Like the seniority tier, the name counts only with the
# operator's provenance (``confirmed_skills_display_name``); the ledger carries none today. These field
# names live here, not in ``constants.py``: that module feeds the SQLite projection's scoring-code
# digest, and the projection does not read this field.
SKILLS_DISPLAY_NAME_FIELD = "skills_display_name"
SKILLS_DISPLAY_NAME_CONFIRMED_BY_FIELD = "skills_display_name_confirmed_by"
SKILLS_DISPLAY_NAME_CONFIRMED_AT_FIELD = "skills_display_name_confirmed_at"


def confirmed_skills_display_name(skill_row: Mapping[str, Any] | None) -> str:
    """The operator-approved Skills-section display name of a skill row, or "" when none is approved.

    A name counts only with the operator's provenance, the same contract as the seniority tier:
    ``skills_display_name_confirmed_by`` equal to ``"operator"`` and a non-empty
    ``skills_display_name_confirmed_at``. A proposed name, or one without provenance, is no name.
    """
    if not isinstance(skill_row, Mapping):
        return ""
    name = " ".join(str(skill_row.get(SKILLS_DISPLAY_NAME_FIELD) or "").split())
    confirmed_by = str(skill_row.get(SKILLS_DISPLAY_NAME_CONFIRMED_BY_FIELD) or "").strip()
    confirmed_at = str(skill_row.get(SKILLS_DISPLAY_NAME_CONFIRMED_AT_FIELD) or "").strip()
    if not name or confirmed_by != SKILL_SENIORITY_CONFIRMED_BY_OPERATOR or not confirmed_at:
        return ""
    return name


def _external_eligible_node(
    node: dict[str, Any],
    *,
    skill_row: dict[str, Any] | None = None,
    has_fact_link: bool = False,
) -> bool:
    nid = str(node.get("node_id") or "")
    if nid in FORBIDDEN_SKILL_NODE_IDS:
        return False
    ntype = str(node.get("node_type") or "")
    if ntype in ("policy", "policy_rule", "section", "concept", "graph_ref"):
        return False
    if skill_row is not None:
        return _skill_external_eligible(skill_row, has_fact_link=has_fact_link)
    policy = str(node.get("external_claim_policy") or "")
    if policy in (
        "pending_source_internal_only",
        "weak_snippet_internal_only",
        "repo_portfolio_not_resume_default",
        "skill_projection_not_proof",
        "internal_traversal_only",
    ):
        return False
    status = str(node.get("activation_status") or "")
    if status in NON_PROMOTE_ACTIVATION:
        return False
    if ntype == "fact":
        return True
    return False

def _parse_section_id(target: str) -> str:
    tgt = str(target or "").strip()
    if tgt.startswith("section_"):
        return tgt.removeprefix("section_")
    return tgt

def _ensure_fact_node(
    nodes: dict[str, dict[str, Any]],
    fact_id: str,
    *,
    ts: str,
    candidate_registry: dict[str, dict[str, Any]] | None = None,
) -> None:
    fid = str(fact_id or "").strip()
    if not fid or fid in nodes:
        return
    desc = "Atomic proof fact node (routing only; proof via SRFS/candidate ledger)"
    label = fid
    conf = "HIGH"
    act_status = "ACTIVE"
    support_lvl = "FACT_SUBSTRATE"
    epoch = ""
    ordinal = None
    if candidate_registry and fid in candidate_registry:
        cdata = candidate_registry[fid]
        if cdata.get("claim_text"):
            desc = str(cdata["claim_text"]).strip()
            label = desc[:60].strip() if len(desc) > 60 else desc
        if cdata.get("label"):
            label = str(cdata["label"]).strip()
        if cdata.get("candidate_confidence"):
            conf = str(cdata["candidate_confidence"]).strip()
        if cdata.get("epoch"):
            epoch = str(cdata["epoch"]).strip()
        if cdata.get("phase_ordinal") is not None:
            ordinal = cdata["phase_ordinal"]
        if cdata.get("support_level"):
            support_lvl = str(cdata["support_level"]).strip()
        if cdata.get("activation_status"):
            act_status = str(cdata["activation_status"]).strip()
    nodes[fid] = {
        "node_id": fid,
        "node_type": "fact",
        "label": label,
        "description": desc,
        "activation_status": act_status,
        "support_level": support_lvl,
        "confidence": conf,
        "external_eligible": 1 if act_status not in NON_PROMOTE_ACTIVATION else 0,
        "career_epoch": epoch,
        "phase_ordinal": ordinal,
        "source_authority": "augmented_skills_graph",
        "created_at": ts,
        "updated_at": ts,
    }

_SYNTHESIZED_ROLE_PILLAR_HINTS: dict[str, tuple[str, ...]] = {
    "DATA_ANALYTICS_LEADERSHIP": (
        "pillar_cloud_data_aws",
        "pillar_agentic_ai_platforms",
        "pillar_enterprise_portfolio_governance",
        "pillar_regulatory_governance",
        "pillar_executive_leadership",
    ),
    "HEALTHCARE_PAYER_DATA_AI": (
        "pillar_agentic_ai_platforms",
        "pillar_regulatory_governance",
        "pillar_actuarial_foundation",
        "pillar_cloud_data_aws",
        "pillar_enterprise_risk_controls",
    ),
    "PE_OPERATING_PARTNER_TRANSFORMATION": (
        "pillar_executive_leadership",
        "pillar_agentic_ai_platforms",
        "pillar_strategic_finance_saas",
        "pillar_revenue_commercialization",
        "pillar_cloud_data_aws",
    ),
}

_DEFAULT_PROJECTION_PILLAR_HINTS: tuple[str, ...] = (
    "pillar_agentic_ai_platforms",
    "pillar_cloud_data_aws",
    "pillar_regulatory_governance",
    "pillar_executive_leadership",
)


def _resolve_projection_pillar_hints(
    role_family_key: str,
    *,
    taxonomy: dict[str, Any],
) -> tuple[str, ...]:
    """Lightweight C0.3 pillar hint resolver for offline SQLite materialization."""
    projection_to_taxonomy = {v: k for k, v in TAXONOMY_TO_PROJECTION_ROLE.items()}
    tax_id = projection_to_taxonomy.get(role_family_key, role_family_key)
    for row in taxonomy.get("role_families") or []:
        if isinstance(row, dict) and str(row.get("id") or "") in (role_family_key, tax_id):
            raw = row.get("proposed_pillar_ids") or []
            resolved = tuple(str(p).strip() for p in raw if str(p).strip())
            if resolved:
                return resolved
    return _SYNTHESIZED_ROLE_PILLAR_HINTS.get(
        role_family_key,
        _SYNTHESIZED_ROLE_PILLAR_HINTS.get(tax_id, _DEFAULT_PROJECTION_PILLAR_HINTS),
    )


def process_edge_section_eligibility(
    *,
    et: str,
    src: str,
    tgt: str,
    eid: str,
    raw: dict[str, Any],
    skill_rows_by_id: dict[str, dict[str, Any]],
    upsert_fn: Any,
) -> None:
    from .topology_normalization import normalize_section_id
    if et == "skill_allowed_in_section":
        sec = normalize_section_id(_parse_section_id(tgt))
        row = skill_rows_by_id.get(src, {})
        if sec == "section_executive_summary" and row:
            link_n = sum(
                1
                for fid in row.get("fact_id_links") or []
                if str(fid).strip() and not _is_skill_id(str(fid))
            )
            sec_row = _executive_summary_eligibility(row, has_fact_link=link_n > 0)
            sec_row["section_id"] = normalize_section_id(sec_row["section_id"])
            upsert_fn(sec_row)
        else:
            blocked = str(row.get("activation_status") or "") in NON_PROMOTE_ACTIVATION
            upsert_fn(
                {
                    "node_id": src,
                    "section_id": sec,
                    "allowed": 0 if blocked else 1,
                    "claim_policy": str(raw.get("external_claim_policy") or "skill_projection_not_proof"),
                    "reason": str(raw.get("rationale") or "skill_allowed_in_section"),
                    "blocked_reason": "activation_blocked" if blocked else "",
                }
            )
    elif et == "pillar_section_eligibility":
        sec = normalize_section_id(_parse_section_id(tgt))
        pillar_allowed = 0 if sec == "section_executive_summary" else 1
        upsert_fn(
            {
                "node_id": src,
                "section_id": sec,
                "allowed": pillar_allowed,
                "claim_policy": str(raw.get("external_claim_policy") or "internal_traversal_only"),
                "reason": str(raw.get("rationale") or "pillar_section_eligibility"),
                "blocked_reason": "executive_summary_skills_high_only"
                if sec == "section_executive_summary"
                else "",
            }
        )
    elif et in (
        "projection_excludes_blocked_skill",
        "section_blocks_pending_source_skill",
        "section_blocks_skill_without_fact",
    ):
        sec = "section_executive_summary" if "executive" in eid else ""
        upsert_fn(
            {
                "node_id": src,
                "section_id": sec or "*",
                "allowed": 0,
                "claim_policy": str(raw.get("external_claim_policy") or "blocked"),
                "reason": str(raw.get("rationale") or et),
                "blocked_reason": et,
            }
        )


__all__ = [
    'collect_high_and_exec_summary_counts',
    '_confidence_from_skill_row',
    '_confidence_from_node',
    '_policy_rule_node_id',
    '_redirect_edge_source',
    '_dedupe_edge_rows',
    '_ensure_policy_nodes',
    '_executive_summary_eligibility',
    'collect_graph_counts',
    '_skill_external_eligible',
    '_external_eligible_node',
    'confirmed_skill_seniority',
    'confirmed_skill_seniority_tier',
    'confirmed_skills_display_name',
    'SKILLS_DISPLAY_NAME_FIELD',
    'SKILLS_DISPLAY_NAME_CONFIRMED_BY_FIELD',
    'SKILLS_DISPLAY_NAME_CONFIRMED_AT_FIELD',
    '_parse_section_id',
    '_ensure_fact_node',
    '_resolve_projection_pillar_hints',
    'process_edge_section_eligibility',
]
