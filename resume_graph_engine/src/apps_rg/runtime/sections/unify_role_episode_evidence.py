"""Unify role episode bundle evidence — C0 consumption for unify_bullets and unify_narrative.

Proof authority is graph role episode bundles plus linked source facts, not flat skill
lists. Base resume and archive material are calibration/provenance only — never prose
hydration. Metrics require approved metric_outcome_ids.
"""
from __future__ import annotations

import re
from pathlib import Path
from typing import Any, Mapping

from apps_rg.fact_inventory.augmented_skills_graph import load_augmented_skills_graph
from apps_rg.runtime.sections.graph_evidence_contract import require_section_packet, require_selected_graph_evidence_plan
from apps_rg.runtime.sections.unify_graph_role_episode_registry import (
    APPROVED_METRIC_OUTCOME_IDS, BUNDLES_PATH as UNIFY_BUNDLES_PATH, UNIFY_EMPLOYER_ID,
    UNIFY_EMPLOYER_NODE_ID, assert_role_episode_bundle_id_present,
    get_bundle_by_id, get_bundles_for_section, load_bullet_slot_contract, validate_bundle,
)
from apps_rg.runtime.base_resume_employment import employment_time_window
from apps_rg.runtime.sections.role_episode_metric_registry import metric_outcome_nodes_from_path
from apps_rg.runtime.contracts.prompt_validator_vocab_ssot import (
    BULLET_PROOF_BUSINESS_OUTCOME,
    BULLET_PROOF_KIND_KEY,
    BULLET_PROOF_QUANTIFIED_METRIC,
    BULLET_SIBLING_FIGURES_KEY,
    METRIC_LABEL_PLAIN_RULE,
    bullet_business_outcome_proof_rule,
    BULLET_FINISHED_WORK_RULE,
    bullet_sibling_figures_rule,
    experience_bullet_mandatory_proof,
    slot_business_outcome,
    slot_own_intent,
    slot_own_signals,
)
from apps_rg.runtime.contracts.writer_limits_ssot import unify_fact_copy_rule, unify_fact_copy_slot_rule
from apps_rg.runtime.judges.intro_fact_packet import intro_writer_evidence_block

UNIFY_ROLE_EPISODE_EVIDENCE_MARKER = "UNIFY_ROLE_EPISODE_EVIDENCE_PACK"
# Unify's bullet slots (which bundle backs which base-resume bullet, and which slots keep their
# verified figure) are career data in unify_role_episode_bundles.json ``bullet_slot_contract``.
_SLOT_IDS, _SLOT_BUNDLE_MAP, _METRIC_PROTECTED_SLOT_IDS = load_bullet_slot_contract()
UNIFY_BULLET_SLOT_IDS: tuple[str, ...] = _SLOT_IDS
UNIFY_BULLET_SLOT_BUNDLE_MAP: dict[str, str] = dict(_SLOT_BUNDLE_MAP)
UNIFY_METRIC_PROTECTED_BULLET_SLOT_IDS: set[str] = set(_METRIC_PROTECTED_SLOT_IDS)


def active_unify_bullet_slot_ids(
    runtime_payload: Mapping[str, Any] | None,
) -> tuple[str, ...]:
    """Return exact allocated bul_unify_* slot IDs from the frozen plan/bundle map.

    Falls back to all 6 ``UNIFY_BULLET_SLOT_IDS`` only when no narrower slot
    allocation is present in ``selected_fact_plan`` or ``unify_bullet_slot_bundle_map_resolved``.
    """
    payload = runtime_payload if isinstance(runtime_payload, Mapping) else {}
    plan = payload.get("selected_fact_plan") if isinstance(payload.get("selected_fact_plan"), Mapping) else {}
    meta = payload.get("proof_pool_metadata") if isinstance(payload.get("proof_pool_metadata"), Mapping) else {}
    selected_graph = (
        meta.get("selected_graph_evidence_plan")
        if isinstance(meta.get("selected_graph_evidence_plan"), Mapping)
        else {}
    )

    found: list[str] = []
    for row in plan.get("allocation_assignments") or ():
        if not isinstance(row, Mapping):
            continue
        if str(row.get("section_id") or "").strip() not in ("", "unify_bullets"):
            continue
        cuid = str(row.get("claim_unit_id") or "").strip()
        slot = cuid.rsplit(":", 1)[-1] if ":" in cuid else cuid
        if slot in UNIFY_BULLET_SLOT_IDS and slot not in found:
            found.append(slot)
    if not found:
        for cand in (
            payload.get("unify_bullet_slot_bundle_map_resolved"),
            plan.get("unify_bullet_slot_bundle_map_resolved"),
            selected_graph.get("unify_bullet_slot_bundle_map_resolved"),
            meta.get("unify_bullet_slot_bundle_map_resolved"),
        ):
            if isinstance(cand, Mapping) and cand:
                ordered = [s for s in UNIFY_BULLET_SLOT_IDS if s in cand and str(cand.get(s) or "").strip()]
                if ordered:
                    found = ordered
                    break
    if not found:
        plan_slot_ids: list[str] = []
        for fact in plan.get("facts") or ():
            if not isinstance(fact, Mapping):
                continue
            fid = str(fact.get("fact_id") or "").strip()
            if fid in UNIFY_BULLET_SLOT_IDS and fid not in plan_slot_ids:
                plan_slot_ids.append(fid)
        if len(plan_slot_ids) >= 2:
            found = plan_slot_ids
    if not found:
        return UNIFY_BULLET_SLOT_IDS
    return tuple(s for s in UNIFY_BULLET_SLOT_IDS if s in found)

_BUNDLE_AXIS_TOKEN_BY_ID: dict[str, str] = {
    f"reb_unify_{axis}": axis for axis in (
        "agentic_platform_architecture", "dependency_graph_accelerator", "runtime_reliability_governance",
        "production_adoption_lifecycle", "distributed_ecosystem_engineering", "platform_commercialization_leadership",
        "partner_channel_cosell", "enterprise_adoption_revenue", "regulated_enterprise_ai_governance",
        "hyperscaler_joint_solution_architecture",
    )
}
_AXIS_DETECTION_TOKENS: dict[str, tuple[str, ...]] = {
    "agentic_platform_architecture": ("control plane", "multi-agent", "graphrag", "route-policy", "sandbox"),
    "dependency_graph_accelerator": ("dependency graph", "dependency chains", "blast-radius"),
    "runtime_reliability_governance": ("telemetry", "evaluation", "rollback", "observability"),
    "production_adoption_lifecycle": ("six months to three weeks", "lab-to-production", "lifecycle"),
    "distributed_ecosystem_engineering": ("databricks", "lakehouse", "vector", "high-availability", "distributed"),
    "platform_commercialization_leadership": ("$22m", "20%", "8 to 28", "ip-led", "commercialization"),
    "partner_channel_cosell": ("$3m", "30%", "co-sell", "channel program", "partner-derived"),
    "enterprise_adoption_revenue": ("$5m", "93%", "cfo", "consumption-based", "annual renewal"),
    "regulated_enterprise_ai_governance": ("35%", "40%", "regulatory findings", "regulatory submissions", "compliance checkpoints", "llm document intelligence"),
    "hyperscaler_joint_solution_architecture": ("joint solution roadmaps", "gsi", "executive pre-sales", "value propositions"),
}


def resolve_unify_bullet_slot_bundle_map(role_family_key: str = "", *, repo_root: Path | None = None) -> dict[str, str]:
    """JD-fit slot→bundle map for unify_bullets (fail closed; no static default fallback)."""
    from apps_rg.runtime.sections.jd_fit_bundle_selection import resolve_jd_fit_slot_bundle_map

    if not role_family_key:
        raise ValueError("unify_bullets: graph packet is mandatory; missing role_family_key")
    graph = load_augmented_skills_graph(repo_root=repo_root or _repo_root())
    return resolve_jd_fit_slot_bundle_map(
        role_family_key=role_family_key,
        default_map=UNIFY_BULLET_SLOT_BUNDLE_MAP,
        slot_ids=UNIFY_BULLET_SLOT_IDS,
        bundles_for_section=lambda sec: get_bundles_for_section(sec),
        section_id="unify_bullets",
        skill_index=_skill_rows_by_id(repo_root),
        graph=graph,
        protected_slots=UNIFY_METRIC_PROTECTED_BULLET_SLOT_IDS,
    )


def resolve_unify_bullet_slot_bundle_map_with_fallback(
    role_family_key: str = "",
    *,
    repo_root: Path | None = None,
) -> dict[str, str]:
    """Return the single runtime slot contract used by planning and prompt assembly.

    Some target profiles deliberately have no JD-fit override.  In that case
    the graph-authored canonical Unify slot map remains the contract; the
    fallback is not a heuristic and must be identical for every consumer.
    """
    resolved: dict[str, str]
    if role_family_key:
        try:
            resolved = resolve_unify_bullet_slot_bundle_map(
                role_family_key,
                repo_root=repo_root,
            )
        except ValueError:
            resolved = dict(UNIFY_BULLET_SLOT_BUNDLE_MAP)
    else:
        resolved = dict(UNIFY_BULLET_SLOT_BUNDLE_MAP)

    # A JD-fit profile may prioritize a bundle that is valid as internal
    # engineering context but explicitly prohibited from an external résumé
    # claim.  Retain every valid profile override, replacing only those
    # forbidden slots with their graph-authored externally eligible default.
    for slot_id, default_bundle_id in UNIFY_BULLET_SLOT_BUNDLE_MAP.items():
        bundle_id = str(resolved.get(slot_id) or "").strip()
        bundle = get_bundle_by_id(bundle_id) if bundle_id else None
        external_policy = str((bundle or {}).get("external_claim_policy") or "")
        activation_status = str((bundle or {}).get("activation_status") or "")
        if (
            not bundle
            or external_policy == "internal_only_not_external_claim"
            or activation_status == "ACTIVE_INTERNAL_ONLY"
        ):
            resolved[slot_id] = default_bundle_id

    expected_slots = set(UNIFY_BULLET_SLOT_BUNDLE_MAP)
    resolved_values = [str(resolved.get(slot_id) or "").strip() for slot_id in expected_slots]
    if (
        set(resolved) != expected_slots
        or any(not bundle_id for bundle_id in resolved_values)
        or len(set(resolved_values)) != len(resolved_values)
    ):
        return dict(UNIFY_BULLET_SLOT_BUNDLE_MAP)
    return {slot_id: str(resolved[slot_id]) for slot_id in UNIFY_BULLET_SLOT_IDS}

UNIFY_FORBIDDEN_C0_PROMPT_SUBSTRINGS: tuple[str, ...] = (
    "CANONICAL UNIFY FACTS",
    "rewrite from these",
    "archive_reference_only",
    "claim_text:",
    "Agentic AI platform architecture — one outcome spine",
)

_AUTHORITY_HEADER_LINES: tuple[str, ...] = (
    "proof_authority = graph_role_episode_bundles_plus_linked_source_facts",
    "base_resume_usage = calibration_only",
    "jd_usage = targeting_only",
    "archive_usage = provenance_only",
    "examples_usage = style_only",
    "flat_skill_list_graph_context = forbidden",
    (
        "Generate organically from Unify role episode bundles. "
        "Do not copy or paraphrase base/archive prose. Do not demote into generic consulting delivery."
    ),
)


def _repo_root() -> Path:
    return Path(__file__).resolve().parents[3]


def _skill_rows_by_id(repo_root: Path | None = None) -> dict[str, dict[str, Any]]:
    graph = load_augmented_skills_graph(repo_root=repo_root or _repo_root())
    out: dict[str, dict[str, Any]] = {}
    for row in graph.get("skill_rows") or []:
        if isinstance(row, dict):
            sid = str(row.get("skill_id") or "").strip()
            if sid:
                out[sid] = row
    return out


def _unify_metric_outcome_nodes() -> dict[str, dict[str, Any]]:
    return metric_outcome_nodes_from_path(UNIFY_BUNDLES_PATH)


def _bundle_allowed_metric_outcome_ids(bundle: dict[str, Any]) -> list[str]:
    return [str(x) for x in (bundle.get("linked_metric_outcome_ids") or []) if str(x).strip()]


def _metric_surface_tokens(metric_id: str) -> list[str]:
    """The metric's own wording for the writer's slot: its metric text and surface tokens.

    The node's ``claim_text`` is left out: it is a second full sentence for the same fact (run
    2186a600ca45's $5M slot showed "$5M ACV from CFO-aligned enterprise AI workflow adoption" next to
    "Drove enterprise AI adoption by aligning generative-AI workflows with CFO priorities, unlocking
    $5M ..."), and the writer stitched both into one bullet that said "CFO" and "workflows" twice and
    opened with that sentence's "unlocking". The metric gates still accept the claim text; this only
    narrows what the prompt shows.
    """
    node = _unify_metric_outcome_nodes().get(metric_id) or {}
    tokens: list[str] = []
    for raw in [node.get("metric"), *(node.get("surface_tokens") or [])]:
        text = str(raw or "").strip()
        if text and text not in tokens:
            tokens.append(text)
    return tokens[:5]


def _metric_option_label(metric_id: str) -> str:
    node = _unify_metric_outcome_nodes().get(metric_id) or {}
    metric = str(node.get("metric") or "").strip()
    tokens = _metric_surface_tokens(metric_id)
    if metric:
        return f"{metric_id} | metric: {metric} | surface_tokens: {tokens}"
    return metric_id


def load_unify_role_episode_bundles(path: Path = UNIFY_BUNDLES_PATH) -> list[dict[str, Any]]:
    from apps_rg.runtime.sections.unify_graph_role_episode_registry import get_all_bundles
    return get_all_bundles(path)


def external_eligible_unify_role_episode_bundles(section_id: str = "unify_bullets", path: Path = UNIFY_BUNDLES_PATH) -> list[dict[str, Any]]:
    return [b for b in get_bundles_for_section(section_id, path)
            if b.get("activation_status") == "ACTIVE_CONFIRMED" and b.get("external_claim_policy") != "internal_only_not_external_claim"]


def _mechanism_vocab_from_bundle(
    bundle: dict[str, Any],
    *,
    reserved_terms: set[str] | frozenset[str] = frozenset(),
) -> list[str]:
    tokens: list[str] = []
    reserved_low = {str(t).strip().lower() for t in (reserved_terms or ()) if str(t).strip()}
    for sig in (bundle.get("architecture_scope_signals") or []):
        s = str(sig).strip()
        if not s:
            continue
        for kw in (
            "deterministic routing", "multi-agent orchestration", "GraphRAG", "sandboxed execution", "policy gates",
            "replayable execution traces", "telemetry", "rollback controls", "evaluation gates", "dependency graph",
            "architecture visibility", "vector services", "API gateways", "Databricks", "Lakehouse", "high availability",
            "parallel decision workflows", "reusable platform services", "commercialization", "deterministic auditability",
            "cross-environment validation", "co-sell motions", "analytics framework", "consumption-based", "usage telemetry",
            "compliance checkpoints", "LLM document intelligence", "model-explainability", "solution roadmaps",
            "GSI partner enablement", "pre-sales solution architecture",
        ):
            if kw.lower() in reserved_low:
                continue
            if kw.lower() in s.lower() and kw not in tokens:
                tokens.append(kw)
    return tokens[:8]


def _scrub_reserved_terms_for_prompt(text: str, reserved_terms: set[str] | frozenset[str]) -> str:
    cleaned = str(text or "")
    for term in sorted(reserved_terms):
        if term == "graphrag":
            cleaned = re.sub(r"\bGraphRAG\b", "evidence-grounded retrieval", cleaned, flags=re.IGNORECASE)
    return cleaned


def build_unify_graph_traversal_sufficiency_receipt(
    *,
    section_id: str,
    target_role_profile: str,
    slot_bundle_map: dict[str, str],
    packet: dict[str, Any],
) -> dict[str, Any]:
    """Receipt proving Unify bullets traverse role roots -> skills -> metric outcomes."""
    bundles = [
        b for b in (packet.get("role_episode_bundles") or [])
        if isinstance(b, dict) and b.get("role_episode_bundle_id")
    ]
    bundle_by_id = {str(b["role_episode_bundle_id"]): b for b in bundles}
    eligible_ids = [str(b["role_episode_bundle_id"]) for b in bundles]
    selected_ids: list[str] = []
    active_slot_ids = tuple(s for s in UNIFY_BULLET_SLOT_IDS if s in slot_bundle_map) or UNIFY_BULLET_SLOT_IDS
    for slot_id in active_slot_ids:
        bid = str(slot_bundle_map.get(slot_id) or "").strip()
        if bid and bid not in selected_ids:
            selected_ids.append(bid)
    rejected_ids = [bid for bid in eligible_ids if bid not in selected_ids]
    unexplained_ids = [bid for bid in selected_ids if bid not in bundle_by_id]

    def _collect(ids: list[str], field: str) -> list[str]:
        out: list[str] = []
        seen: set[str] = set()
        for bid in ids:
            bundle = bundle_by_id.get(bid) or {}
            for raw in bundle.get(field) or []:
                item = str(raw).strip()
                if item and item not in seen:
                    seen.add(item)
                    out.append(item)
        return out

    selected_skill_ids = _collect(selected_ids, "graph_skill_node_ids")
    rejected_skill_ids = _collect(rejected_ids, "graph_skill_node_ids")
    selected_metric_ids = _collect(selected_ids, "linked_metric_outcome_ids")
    rejected_metric_ids = _collect(rejected_ids, "linked_metric_outcome_ids")
    def _axis_for_bundle(bundle_id: str) -> str:
        if bundle_id in _BUNDLE_AXIS_TOKEN_BY_ID:
            return _BUNDLE_AXIS_TOKEN_BY_ID[bundle_id]
        bundle = bundle_by_id.get(bundle_id) or {}
        return str(bundle.get("root_capability_node_id") or bundle_id.replace("reb_unify_", ""))

    selected_axes = [_axis_for_bundle(bid) for bid in selected_ids]
    # The visible Unify slots are deliberately bound to the runtime-resolved,
    # externally eligible bundle map.  Validate graph depth against that
    # immutable active slot contract (never unallocated slots with empty bundles)
    # instead of a stale 6-slot or role-family list.
    required_axes = [
        axis
        for slot_id in active_slot_ids
        if (axis := _axis_for_bundle(str(slot_bundle_map.get(slot_id) or "").strip()))
    ]
    missing_axes = [axis for axis in required_axes if axis not in selected_axes]

    return {
        "receipt_schema": "unify_graph_traversal_sufficiency_v1",
        "section_id": section_id,
        "target_role_profile": target_role_profile,
        "unify_bullet_slot_bundle_map_resolved": dict(slot_bundle_map),
        "selected_role_episode_bundle_ids": selected_ids,
        "rejected_sibling_role_episode_bundle_ids": rejected_ids,
        "selected_role_episode_root_count": len(selected_ids),
        "selected_unique_leaf_skill_count": len(selected_skill_ids),
        "selected_unique_metric_count": len(selected_metric_ids),
        "rejected_sibling_skill_count": len(rejected_skill_ids),
        "rejected_sibling_metric_count": len(rejected_metric_ids),
        "selected_leaf_skill_ids": selected_skill_ids,
        "rejected_sibling_skill_ids": rejected_skill_ids,
        "selected_metric_outcome_ids": selected_metric_ids,
        "rejected_sibling_metric_ids": rejected_metric_ids,
        "frontier_size_by_hop_depth": {
            "hop_0_role_episode_roots": len(selected_ids),
            "hop_1_graph_skill_nodes": len(selected_skill_ids),
            "hop_2_metric_outcome_nodes": len(selected_metric_ids),
            "rejected_hop_0_sibling_roots": len(rejected_ids),
            "rejected_hop_1_sibling_skill_nodes": len(rejected_skill_ids),
            "rejected_hop_2_sibling_metric_nodes": len(rejected_metric_ids),
        },
        "candidate_conservation": {
            "eligible_role_episode_root_count": len(eligible_ids),
            "selected_role_episode_root_count": len(selected_ids),
            "rejected_role_episode_root_count": len(rejected_ids),
            "unexplained_selected_role_episode_bundle_ids": unexplained_ids,
            "pass": not unexplained_ids and (set(selected_ids) | set(rejected_ids)) == set(eligible_ids),
        },
        "role_specific_axis_coverage": {
            "required_axes": required_axes,
            "selected_axes": selected_axes,
            "missing_axes": missing_axes,
        },
    }


def build_unify_role_episode_section_packet(
    section_id: str,
    *,
    repo_root: Path | None = None,
) -> dict[str, Any]:
    """Build machine-readable role episode packet for a Unify section."""
    bundles = get_bundles_for_section(section_id)
    skill_index = _skill_rows_by_id(repo_root)
    bundle_records: list[dict[str, Any]] = []
    for bundle in bundles:
        ok, violations = validate_bundle(bundle)
        if not ok:
            raise ValueError(
                f"Invalid Unify role episode bundle {bundle.get('role_episode_bundle_id')}: {violations}"
            )
        skill_nodes: list[dict[str, Any]] = []
        for sid in bundle.get("graph_skill_node_ids") or []:
            row = skill_index.get(str(sid))
            if row:
                skill_nodes.append(
                    {
                        "skill_id": sid,
                        "allowed_phrases": list(row.get("allowed_phrases") or [])[:6],
                        "activation_status": row.get("activation_status"),
                    }
                )
        bundle_records.append(
            {
                "role_episode_bundle_id": bundle["role_episode_bundle_id"],
                "employer": bundle["employer"],
                "employer_node_id": bundle["employer_node_id"],
                "title": bundle.get("title"),
                "time_window": employment_time_window(UNIFY_EMPLOYER_NODE_ID),
                "root_capability_node_id": bundle.get("root_capability_node_id"),
                "bundle_theme": bundle.get("bundle_theme"),
                "claim_text": bundle.get("claim_text"),
                "claim_action": bundle.get("claim_action"),
                "claim_scope": bundle.get("claim_scope"),
                "claim_outcome": bundle.get("claim_outcome"),
                "graph_skill_node_ids": list(bundle.get("graph_skill_node_ids") or []),
                "linked_source_fact_ids": list(bundle.get("linked_source_fact_ids") or []),
                "linked_metric_outcome_ids": list(bundle.get("linked_metric_outcome_ids") or []),
                "allowed_metric_outcome_ids": _bundle_allowed_metric_outcome_ids(bundle),
                "executive_scope_signals": list(bundle.get("executive_scope_signals") or []),
                "architecture_scope_signals": list(bundle.get("architecture_scope_signals") or []),
                "operating_context": bundle.get("operating_context"),
                "bullet_intent": bundle.get("bullet_intent"),
                "section_eligibility": list(bundle.get("section_eligibility") or []),
                "external_claim_policy": bundle.get("external_claim_policy"),
                "activation_status": bundle.get("activation_status"),
                "bound_skills": skill_nodes,
            }
        )
    return {
        "section_id": section_id,
        "employer": UNIFY_EMPLOYER_ID,
        "employer_node_id": UNIFY_EMPLOYER_NODE_ID,
        "time_window": employment_time_window(UNIFY_EMPLOYER_NODE_ID),
        "role_episode_bundles": bundle_records,
        "role_episode_bundle_ids": [b["role_episode_bundle_id"] for b in bundle_records],
        "consumption_mode": "role_episode_bundle_required",
        "flat_skill_only_forbidden": True,
        "approved_metric_outcome_ids": list(APPROVED_METRIC_OUTCOME_IDS),
    }


def attach_role_episode_bundles_to_proof_pool_metadata(
    meta: dict[str, Any],
    *,
    section_id: str,
    repo_root: Path | None = None,
) -> dict[str, Any]:
    """Merge Unify role episode bundle packet into proof_pool_metadata (unify_* sections only)."""
    if section_id not in ("unify_bullets", "unify_narrative"):
        return meta
    packet = build_unify_role_episode_section_packet(section_id, repo_root=repo_root)
    out = dict(meta)
    out["role_episode_bundle_consumption"] = True
    out["role_episode_bundle_consumption_mode"] = "role_episode_bundle_required"
    out["role_episode_bundles"] = packet["role_episode_bundles"]
    out["role_episode_bundle_ids"] = packet["role_episode_bundle_ids"]
    out["unify_role_episode_section_packet"] = packet
    out["graph_expansion_consumes_role_episode_bundles"] = True
    out["flat_skill_only_graph_context_forbidden"] = True
    out["approved_metric_outcome_ids"] = packet["approved_metric_outcome_ids"]
    if section_id == "unify_bullets":
        plan = out.get("selected_graph_evidence_plan") if isinstance(out.get("selected_graph_evidence_plan"), dict) else {}
        target_role_profile = str(plan.get("role_family_key") or plan.get("target_role_profile") or out.get("role_family_key") or out.get("target_role_profile") or "").strip()
        frozen_slot_map = plan.get("unify_bullet_slot_bundle_map_resolved") or out.get("unify_bullet_slot_bundle_map_resolved")
        if (
            isinstance(frozen_slot_map, dict)
            and frozen_slot_map
            and set(frozen_slot_map).issubset(set(UNIFY_BULLET_SLOT_IDS))
            and all(str(v or "").strip() for v in frozen_slot_map.values())
        ):
            slot_bundle_map = {
                s: str(frozen_slot_map[s]).strip()
                for s in UNIFY_BULLET_SLOT_IDS
                if s in frozen_slot_map
            }
        else:
            slot_bundle_map = resolve_unify_bullet_slot_bundle_map_with_fallback(target_role_profile, repo_root=repo_root)
        out["unify_bullet_slot_bundle_map_resolved"] = slot_bundle_map
        out["unify_graph_traversal_sufficiency_receipt"] = build_unify_graph_traversal_sufficiency_receipt(
            section_id=section_id, target_role_profile=target_role_profile or "DEFAULT", slot_bundle_map=slot_bundle_map, packet=packet,
        )
    return out


def is_flat_skill_only_graph_packet(packet: dict[str, Any]) -> bool:
    if not isinstance(packet, dict):
        return False
    if packet.get("role_episode_bundle_id") or packet.get("role_episode_bundle_ids"):
        return False
    if packet.get("role_episode_bundles"):
        return False
    nested = packet.get("unify_role_episode_section_packet") or {}
    if isinstance(nested, dict) and nested.get("role_episode_bundles"):
        return False
    if packet.get("graph_skill_node_ids") or packet.get("bound_skills"):
        return True
    return False


def assert_unify_role_episode_evidence_pack_has_no_forbidden_leaks(pack_text: str) -> None:
    blob = str(pack_text or "")
    hits = [s for s in UNIFY_FORBIDDEN_C0_PROMPT_SUBSTRINGS if s in blob]
    if hits:
        raise ValueError(
            f"Unify role episode evidence pack contains forbidden template leakage: {hits}"
        )


def format_unify_role_episode_evidence_pack(
    runtime_payload: dict[str, Any],
    *,
    section_id: str = "unify_bullets",
) -> str:
    """C0 body: Unify role episode bundles as proof authority (bullets slots or narrative list)."""
    plan = runtime_payload.get("selected_fact_plan") or {}
    selection_method = str(plan.get("selection_method") or "unify_role_episode_bundle")
    allowed_fact_ids_raw = list(runtime_payload.get("allowed_fact_ids") or [])

    if section_id == "unify_narrative":
        packet = build_unify_role_episode_section_packet(section_id)
        runtime_payload["unify_role_episode_section_packet"] = packet
        runtime_payload["role_episode_bundle_ids"] = packet["role_episode_bundle_ids"]
    else:
        packet = require_section_packet(
            runtime_payload,
            section_id=section_id,
            packet_key="unify_role_episode_section_packet",
        )
        runtime_payload["unify_role_episode_section_packet"] = packet
        runtime_payload["role_episode_bundle_ids"] = packet["role_episode_bundle_ids"]

    header_lines = [
        f"{UNIFY_ROLE_EPISODE_EVIDENCE_MARKER} "
        "(proof substrate — compose from role_episode_bundle_id + bound_skills + proof atoms):",
        *_AUTHORITY_HEADER_LINES,
        f"- selection_method: {selection_method}",
        "- Each bullet/narrative claim MUST cite role_episode_bundle_id in change_log.",
        "- skill_id alone is not proof; linked_source_fact_ids and approved metric_outcome_ids bind claims.",
        (
            "- metric_outcome_usage_contract: every bul_unify_* bullet MUST use its one "
            "slot-assigned metric_outcome_id and state in bullet_text what that node names, as the slot's own "
            "contract line says (a quantified metric's figure and what it measures as the bullet's result; any "
            "other in plain words as its delivery detail), set metric_raw to that ID, "
            "and record the same single ID in change_log.metric_outcome_ids[]. Do not emit another "
            "metric or outcome from the same bundle."
        ),
        f"- {unify_fact_copy_rule()}",
        "- Internal-only signals (identity controls, API gateways) are supporting context — not external metrics.",
    ]
    if allowed_fact_ids_raw:
        header_lines.append(
            "\nALLOWED_SOURCE_FACT_IDS (claim_ledger.source_fact_ids must cite only these IDs):"
        )
        for fid in sorted(str(x) for x in allowed_fact_ids_raw):
            header_lines.append(f"- {fid}")
    header = "\n".join(header_lines)

    if section_id == "unify_narrative" and (evidence := intro_writer_evidence_block(runtime_payload)):
        # The judges' own rows, word for word. Every other episode of the employer stays out: the writer could
        # build its sentence on work the judges were never shown.
        out = f"{header}\n\n{evidence}"
        assert_unify_role_episode_evidence_pack_has_no_forbidden_leaks(out)
        return out
    if section_id == "unify_narrative":
        blocks = [_format_narrative_bundle_block(b) for b in packet["role_episode_bundles"]]
        out = header + "\n\n" + "\n\n".join(blocks)
        assert_unify_role_episode_evidence_pack_has_no_forbidden_leaks(out)
        return out

    skill_index = _skill_rows_by_id()
    selected_graph_plan = require_selected_graph_evidence_plan(runtime_payload, section_id=section_id)
    _role_family_key = str(
        selected_graph_plan.get("role_family_key")
        or selected_graph_plan.get("target_role_profile")
        or ""
    ).strip()
    if not _role_family_key:
        raise ValueError(
            f"{section_id}: graph packet is mandatory; selected_graph_evidence_plan missing role_family_key"
        )
    graph_profile_keys = set(
        (load_augmented_skills_graph(repo_root=_repo_root()).get("role_family_projection_profiles") or {}).keys()
    )
    if _role_family_key not in graph_profile_keys:
        from apps_rg.fact_inventory.track_weighted_graph_expansion import (
            infer_projection_role_family_key,
        )

        inferred_role_family_key = infer_projection_role_family_key(
            target_role=str(runtime_payload.get("target_title") or runtime_payload.get("target_role") or ""),
            jd_text=str(runtime_payload.get("jd_text") or ""),
            briefing_text=str(runtime_payload.get("briefing") or runtime_payload.get("briefing_text") or ""),
        )
        if inferred_role_family_key in graph_profile_keys:
            _role_family_key = inferred_role_family_key
    meta = runtime_payload.get("proof_pool_metadata") if isinstance(runtime_payload.get("proof_pool_metadata"), dict) else {}
    frozen_candidates = (
        selected_graph_plan.get("unify_bullet_slot_bundle_map_resolved"),
        plan.get("unify_bullet_slot_bundle_map_resolved"),
        meta.get("unify_bullet_slot_bundle_map_resolved"),
    )
    frozen_map = next(
        (
            cand
            for cand in frozen_candidates
            if isinstance(cand, dict)
            and cand
            and set(cand).issubset(set(UNIFY_BULLET_SLOT_IDS))
            and all(str(v or "").strip() for v in cand.values())
        ),
        None,
    )
    if frozen_map is not None:
        slot_bundle_map = {
            s: str(frozen_map[s]).strip()
            for s in UNIFY_BULLET_SLOT_IDS
            if s in frozen_map
        }
    else:
        slot_bundle_map = resolve_unify_bullet_slot_bundle_map(_role_family_key)
    for fact in plan.get("facts") or []:
        if not isinstance(fact, dict):
            continue
        fid = str(fact.get("fact_id") or "").strip()
        reb_id = str(fact.get("role_episode_bundle_id") or "").strip()
        if fid in UNIFY_BULLET_SLOT_IDS and reb_id and get_bundle_by_id(reb_id):
            slot_bundle_map[fid] = reb_id
    runtime_payload["unify_bullet_slot_bundle_map_resolved"] = slot_bundle_map
    if isinstance(meta, dict):
        meta["unify_bullet_slot_bundle_map_resolved"] = slot_bundle_map
        meta["unify_graph_traversal_sufficiency_receipt"] = (
            build_unify_graph_traversal_sufficiency_receipt(
                section_id=section_id,
                target_role_profile=_role_family_key,
                slot_bundle_map=slot_bundle_map,
                packet=packet,
            )
        )
    slot_blocks: list[str] = []
    selected_metric_by_slot: dict[str, str] = {}
    fact_by_slot: dict[str, dict[str, Any]] = {}
    for fact in plan.get("facts") or []:
        if not isinstance(fact, dict):
            continue
        slot_id = str(fact.get("fact_id") or "").strip()
        fact_by_slot.setdefault(slot_id, fact)
        metric_ids = [str(mid).strip() for mid in (fact.get("metric_outcome_ids") or []) if str(mid).strip()]
        if slot_id in UNIFY_BULLET_SLOT_IDS and len(metric_ids) == 1:
            selected_metric_by_slot[slot_id] = metric_ids[0]
    active_slot_ids = tuple(s for s in UNIFY_BULLET_SLOT_IDS if s in slot_bundle_map) or UNIFY_BULLET_SLOT_IDS
    reserved_terms = {
        str(t).strip().lower()
        for t in (runtime_payload.get("prior_lane_reserved_signature_terms") or ())
        if str(t).strip()
    }
    reserved_terms.add("graphrag")
    for slot_id in active_slot_ids:
        bundle_id = slot_bundle_map.get(slot_id, "")
        bundle = get_bundle_by_id(bundle_id) if bundle_id else None
        if not bundle:
            slot_blocks.append(f"{slot_id} | ERROR: missing bundle {bundle_id}")
            continue
        vocab = _mechanism_vocab_from_bundle(bundle, reserved_terms=reserved_terms)
        selected_metric = selected_metric_by_slot.get(slot_id)
        bundle_metrics = _bundle_allowed_metric_outcome_ids(bundle)
        if selected_metric and selected_metric not in bundle_metrics:
            raise ValueError(
                f"{section_id}: {slot_id} selected metric {selected_metric} is not bound to {bundle_id}"
            )
        allowed_metrics = [selected_metric] if selected_metric else bundle_metrics
        _metric_nodes = _unify_metric_outcome_nodes()
        _selected_metric_text = str((_metric_nodes.get(allowed_metrics[0]) or {}).get("metric") or "") if len(allowed_metrics) == 1 else ""
        # The slot's one mandatory proof as the C0.3 allocation froze it on the plan fact (derived
        # the same way for a plan without it): the selected metric only when it is quantified,
        # otherwise the bundle's stated business or delivery result.
        _slot_fact = fact_by_slot.get(slot_id) or {}
        _proof_kind, _proof_text = experience_bullet_mandatory_proof(
            _slot_fact
            if BULLET_PROOF_KIND_KEY in _slot_fact
            else {"metric_text": _selected_metric_text, "root_claim_outcome": bundle.get("claim_outcome")}
        )
        _selected_is_quantified = _proof_kind == BULLET_PROOF_QUANTIFIED_METRIC
        _outcome_proof = _proof_text if _proof_kind == BULLET_PROOF_BUSINESS_OUTCOME else ""
        _metric_usage_note = (
            "  metric_outcome_usage_contract: use exactly the selected_metric_outcome_id for this "
            "bullet; state its quantified metric in bullet_text, the figure exactly and what it measures in plain "
            "words, as the result only of the work this metric's own line names with it: give any other work of the "
            "slot its own clause with no figure (', and <past-tense verb> ...'); record that one ID in "
            "change_log.metric_outcome_ids; set metric_raw to that one ID; do not emit any "
            "other metric/outcome from this bundle"
            + (
                " (exception for this commercialization bundle: you may also weave verified "
                "same-bundle team-scaling and IP-led revenue outcomes from executive_scope_signals "
                "alongside the allocated metric while keeping metric_raw and "
                "change_log.metric_outcome_ids bound to selected_metric_outcome_id)."
                if bundle_id == "reb_unify_platform_commercialization_leadership"
                else "."
            )
            if _selected_is_quantified
            else "  metric_outcome_usage_contract: use exactly the selected_metric_outcome_id for this "
            "bullet; it is the slot's mandatory_result below, an approved result with no figure; record that one ID in "
            "change_log.metric_outcome_ids; set metric_raw to that one ID; do not invent numbers."
            if _outcome_proof and _outcome_proof == str(_slot_fact.get("metric_raw") or _selected_metric_text)
            else "  metric_outcome_usage_contract: use exactly the selected_metric_outcome_id for this "
            f"bullet; {METRIC_LABEL_PLAIN_RULE}, as the bullet's delivery detail (what was built), "
            "never as its result: take the token that reads most naturally there, put its words in the clause that says what "
            "was built, and keep them out of the list of results, and state the slot's mandatory_result below; record that one ID in "
            "change_log.metric_outcome_ids; set metric_raw to that one ID; do not invent numbers."
            if _outcome_proof
            else "  metric_outcome_usage_contract: use exactly the selected_metric_outcome_id for this "
            f"bullet; {METRIC_LABEL_PLAIN_RULE}. "
            + BULLET_FINISHED_WORK_RULE
            + "; record that one ID in "
            "change_log.metric_outcome_ids; set metric_raw to that one ID; do not invent numbers."
        )
        lines = [
            f"{slot_id} | compose_one_bullet_from:",
            f"  role_episode_bundle_id: {bundle_id}",
            f"  employer: {bundle.get('employer')} | time_window: {employment_time_window(UNIFY_EMPLOYER_NODE_ID)}",
            f"  allowed_source_fact_ids: {list(bundle.get('linked_source_fact_ids') or []) + [slot_id]}",
            f"  selected_metric_outcome_id: {_metric_option_label(allowed_metrics[0]) if len(allowed_metrics) == 1 else ''}",
            f"  allowed_metric_outcome_ids: {[_metric_option_label(mid) for mid in allowed_metrics]}",
            _metric_usage_note,
            *([f"  {bullet_business_outcome_proof_rule(_outcome_proof)}"] if _outcome_proof else []),
            *([f"  {_copy_rule}"] if (_copy_rule := unify_fact_copy_slot_rule(str(_slot_fact.get("claim_text") or ""))) else []),
            *([f"  {_sibling_rule}"] if (_sibling_rule := bullet_sibling_figures_rule(_slot_fact.get(BULLET_SIBLING_FIGURES_KEY))) else []),
            "  metric_outcome_options:",
            *[f"    - {_metric_option_label(mid)}" for mid in allowed_metrics],
            f"  graph_business_outcome: {slot_business_outcome(plan, bundle_id, str(bundle.get('claim_outcome') or ''))}",
            "  executive_scope_signals:",
        ]
        for sig in slot_own_signals(plan, bundle_id, bundle.get("executive_scope_signals")):
            lines.append(f"    - {_scrub_reserved_terms_for_prompt(str(sig), reserved_terms)}")
        lines.append("  architecture_scope_signals:")
        for sig in slot_own_signals(plan, bundle_id, bundle.get("architecture_scope_signals")):
            lines.append(f"    - {_scrub_reserved_terms_for_prompt(str(sig), reserved_terms)}")
        lines.append(f"  operating_context: {_scrub_reserved_terms_for_prompt(str(bundle.get('operating_context') or ''), reserved_terms)}")
        lines.append(f"  bullet_intent: {slot_own_intent(plan, bundle_id, bundle.get('bullet_intent'))}")
        skill_ids = list(bundle.get("graph_skill_node_ids") or [])
        if skill_ids:
            lines.append("  bound_skills (graph authority — vocabulary anchors only):")
            for sid in skill_ids:
                sk = skill_index.get(sid) or {}
                phrases = ", ".join(
                    _scrub_reserved_terms_for_prompt(str(p), reserved_terms)
                    for p in list(sk.get("allowed_phrases") or [])[:5]
                )
                lines.append(f"    - {sid} | allowed_phrases: {phrases}")
        if vocab:
            lines.append("  proof_atoms (structured tokens only — no prose):")
            lines.append(f"    - mechanism_vocab: {vocab}")
        slot_blocks.append("\n".join(lines))

    out = header + "\n\n" + "\n\n".join(slot_blocks)
    assert_unify_role_episode_evidence_pack_has_no_forbidden_leaks(out)
    return out


def _format_narrative_bundle_block(bundle_record: dict[str, Any]) -> str:
    bid = bundle_record.get("role_episode_bundle_id", "")
    lines = [
        f"ROLE_EPISODE_BUNDLE {bid}:",
        f"  employer: {bundle_record.get('employer')} | time_window: {bundle_record.get('time_window') or employment_time_window(UNIFY_EMPLOYER_NODE_ID)}",
        f"  graph_skill_node_ids: {bundle_record.get('graph_skill_node_ids')}",
        f"  linked_source_fact_ids: {bundle_record.get('linked_source_fact_ids')}",
        f"  allowed_metric_outcome_ids: {[_metric_option_label(mid) for mid in (bundle_record.get('linked_metric_outcome_ids') or [])]}",
        f"  graph_business_outcome: {bundle_record.get('claim_outcome')}",
        f"  operating_context: {bundle_record.get('operating_context')}",
        f"  bullet_intent: {bundle_record.get('bullet_intent')}",
        "  Synthesize a value-outcome executive thesis from these bundles (what was built/commercialized and what business outcome it drove) — do not recap each bullet line.",
    ]
    bound = bundle_record.get("bound_skills") or []
    if bound:
        lines.append("  bound_skills (graph authority — vocabulary anchors only):")
        for sk in bound:
            if not isinstance(sk, dict):
                continue
            sid = str(sk.get("skill_id") or "")
            phrases = ", ".join(list(sk.get("allowed_phrases") or [])[:5])
            lines.append(f"    - {sid} | allowed_phrases: {phrases}")
    return "\n".join(lines)


def assert_unify_section_may_consume_graph_context(context: dict[str, Any]) -> None:
    assert_role_episode_bundle_id_present(context)
    if is_flat_skill_only_graph_packet(context):
        raise ValueError("Unify section graph context is flat skill-only; role_episode_bundle_id required.")


__all__ = [
    "UNIFY_BULLET_SLOT_BUNDLE_MAP", "UNIFY_BULLET_SLOT_IDS", "UNIFY_METRIC_PROTECTED_BULLET_SLOT_IDS",
    "UNIFY_ROLE_EPISODE_EVIDENCE_MARKER", "resolve_unify_bullet_slot_bundle_map_with_fallback",
    "assert_unify_role_episode_evidence_pack_has_no_forbidden_leaks", "assert_unify_section_may_consume_graph_context",
    "attach_role_episode_bundles_to_proof_pool_metadata", "build_unify_graph_traversal_sufficiency_receipt",
    "build_unify_role_episode_section_packet", "external_eligible_unify_role_episode_bundles",
    "load_unify_role_episode_bundles", "resolve_unify_bullet_slot_bundle_map",
    "format_unify_role_episode_evidence_pack", "is_flat_skill_only_graph_packet",
]
